#!/usr/bin/env python3
"""Bound dispatcher for the Grok host adapter: one request to a LOOPBACK MOCK by default,
or, only with --real-openrouter (alias --real; see REAL mode below), one request to the transport of the provider the
decision is bound to: OpenRouter for Grok, Anthropic's API directly for Claude.

It refuses, before any request leaves and before any process starts, unless:
  * --base-url is plain http on 127.0.0.1 or [::1] (there is no default; without
    --real-openrouter no real xAI or OpenRouter URL is accepted);
  * the brief and policy load (same bounds as route.py) and, decided again now, give a
    route other than blocked (gates.md binding item 3: recheck immediately before dispatch);
  * the decision file equals that fresh decision, including its decision-sha256 over
    brief + policy + decision (a changed brief, policy or decision is refused);
  * Gates 1-5 walked again at the real time (not the brief's "now") still pass and pick the
    same profile (a passed deadline or an expired fingerprint is refused);
  * the decision hash is not already in the replay ledger (replay is refused; the hash is
    recorded before the send, so a failed send still consumes it). The mock takes the replay
    ledger from --ledger; real mode uses one per user (see REAL mode).
The send runs as a child under hosts/grok/route.py supervise() (tools/host_watchdog.py
--cleanup-on-exit) and ignores proxy settings. Exit 0 sent and verified, 3 refused (nothing sent), 4 reply unreadable or
not MOCK, 5 not verified, 6 refused by the budget (nothing sent; recorded by the child, not a child refusal), 7
INCOMPLETE, 8 no usable record, 9 a verified reply that could not be published (it stays in the private response.json;
see the comment above NO_RECORD_RC and the README's exit-code list).

The child (--send-child) trusts nothing it is handed. The parent writes the payload, the price
and a dispatch authorization into a fresh private directory (0700; files O_EXCL, 0600) and
issues the authorization in <ledger>.auth under a lock. The child accepts exactly
`--send-child <auth.json>`, opens everything without following symlinks, checks ownership and
modes, consumes the authorization once (single use, expiring), and then decides again itself,
at the real time and immediately before the send (Gates 1-5, same profile):
it reloads brief, policy and decision, re-verifies the binding, rebuilds the payload from them
and requires it to equal the authorized payload (sha256), and takes the price and stop-at from
the policy, never from an argument or a file it did not verify. A direct or replayed child
invocation therefore sends nothing.

REAL mode (off by default) needs --real-openrouter (alias --real) and a policy with "FAKE": false (exactly). The
transport is the one of the provider the decision is bound to: the decided profile's "provider" (the decision's
"profile-provider", bound by its hash and decided again in the child; bound_provider()), never anything read from a
reply (TRANSPORTS):
  * "xai": hosts/grok/openrouter.py, the exact base URL https://openrouter.ai/api/v1, authorization destinations
    openrouter AND xai, OPENROUTER_API_KEY in the environment;
  * "anthropic": hosts/claude-anthropic/claude_anthropic.py, straight to Anthropic's API (no OpenRouter hop), the exact
    base URL https://api.anthropic.com, destination anthropic, ANTHROPIC_API_KEY (or Antropic_API), and a
    host-reviewed billing qualification (--anthropic-qualification; tools/dispatch_adapter.py refuses without one, and
    the tracked record is unqualified). One user message and no system prompt, cache_control or other request field
    (CLAUDE.md's cold-cache rule); a reply reporting cache usage is refused. Tested offline only (a loopback mock): real
    mode for Claude is unproven live;
  * any other provider is refused.
Grok is any provider name brief_route's Gate 1 takes for xai (str.lower(): "XAI" too, as in #188); only the exact
"anthropic" reaches the Claude transport. The first check takes the base URL of the provider the --decision file
claims (OpenRouter's for any claimed provider but "anthropic", a Grok decision's refusal keeping #188's text; with no
readable string claim, either base URL); the decided provider's
base URL, destinations, key and spend ledger are checked again once the decision is verified, before any price fetch,
reservation, authorization or process.
Ledgers are this user's (break test of #187, BT4), in hosts/grok/openrouter.py state_dir()'s state root: one replay
ledger, <home>/.local/state/holdshort/grok/decisions-used.txt, for every provider, and one spend ledger per account
(the owner's decision: separate caps per account, no joint cap): grok/spend.jsonl for OpenRouter and
anthropic/spend.jsonl beside it for Anthropic, each holding only its own account's entries (directories 0700, files
0600). --spend-ledger and --ledger may be left out in real mode; when given they must name those same files (the spend
ledger: the decided provider's; the other account's is refused), and a symlink (given, or in the directory) is
refused, before any request or process, in the parent and again in the child. --request-log defaults to requests.jsonl
beside the spend ledger and may be any path (it carries no guarantee) but a protected state file (either account's
spend ledger files, the replay or authorization ledger).
It keeps every check above and adds the money check: max_tokens is set so the worst case
(conservative prompt estimate x input price + max_tokens x output price, at the dearest endpoint of the decided
provider's model; for Claude never below the pinned tools/prices-3.json rate at the prompt's tier, and never above the
billing qualification's max_output_tokens) stays within the decision's reservation, and the call is refused when that
worst case plus the spend ledger would pass the policy's stop-at (never above STOP_AT_USD / HARD_CAP_USD of
the decided provider's transport, per account). For OpenRouter the price snapshot must be fresh and a live price fetched
just before dispatch must not exceed it; for Claude the policy price must not be below the pinned rate, and the pinned
price file is re-read just before dispatch (offline, no fetch). Both transports take the
child's deadline and recheck and send nothing after either fails, and settle every reply at no less than what it
proves. A reply whose model (or, for OpenRouter, provider) is not the requested one is not a successful dispatch.
classify_real() and report_real() read a record by the decision's provider: for Claude, stop_reason end_turn is
"completed", max_tokens "length" (INCOMPLETE), refusal "content_filtered" (final), and any other stop_reason is
unresolved, as an unknown finish_reason is for OpenRouter. Keys from the environment only.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import decimal
import functools
import hashlib
import http.client
import io
import secrets
import stat
import importlib.util
import inspect
import ipaddress
import json
import math
import os
import re
import sys
import time
import types
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE_MAX_BYTES = 64 * 1024
MIN_COMPLETION_TOKENS = 2000
MOCK_TIMEOUT_S = 30
REFUSED = 3
PUBLISH_FAILED = 9  # a verified, settled reply whose bundle could not be published; the reply stays in response.json
AUTH_SCHEMA = "holdshort-grok-dispatch-auth/1"
AUTH_TTL_S = 600
REPLAY_LEDGER_NAME = "decisions-used.txt"  # real mode: in openrouter.state_dir(), with .lock, .auth, .auth.lock
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
OUTPUT_CONTRACT = (
    "Return every file you create in this exact form, one block per file:\n"
    "=== FILE: <relative path> ===\n<full file content>\n=== END FILE ===\n"
    "Use only these relative paths or directories: {effects}. Files outside them are discarded. "
    "Standard library only; the code must not use the network or credentials. "
    "After the blocks, add at most three lines of summary.")


O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
# Bounds on what dispatch reads back (GPT on 7e9564d): a ledger line is a 64-hex hash and its task id, or an
# "issued"/"consumed"/"outcome"/"committed" record, each at most 471 bytes (an outcome with #187's request id and
# cost). 16 MiB holds about 23,100 dispatches: each claims 726 bytes of the auth ledger (and at most 194 of the ledger).
# Past either bound the ledger is refused, never read on.
# The child records at most RESPONSE_MAX_BYTES of reply (send_child) and a refusal of at most REFUSAL_REASON_MAX
# characters, so the parent reads both back within explicit limits.
LEDGER_MAX_BYTES = 16 * 1024 * 1024
LEDGER_LINE_MAX = 1024
LOCK_ATTEMPTS = 8
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # brief_route.TASK_ID, a decision's task-id (q26 pins it)
# Capacity (GPT on 8734a32 and eb817e9; break test of 46fa979): every reservation is a durable line in the ledger,
# and each later writes at most one "issued", one "consumed", one "outcome" (OUTCOME_LINE_BYTES at most) and one
# "committed" line to the
# auth ledger. _reserve() matches, under both writer locks, each reservation to its issued record and each issued nonce
# to its consumed and outcome records, counts the bytes still owed (reserved but not issued: all three; issued but
# neither consumed nor resolved: consumed + outcome; consumed but unresolved: outcome) and admits a new one only if the
# auth ledger plus all of that plus its own lines stays within LEDGER_MAX_BYTES. An auth ledger with a record that
# matches nothing in the ledger is refused. So a dispatch once reserved never fails for room. A reservation that never
# completes (refused or interrupted after the reservation) keeps its claim: capacity is lost, never overcommitted.
# The two files are one pair, bound by a generation (GPT on 26570ad and cf46401: rotating either file between a
# reservation and its issuance let a decision be issued twice, or the auth ledger be overbooked): a new pair's files
# both begin with the same "generation <32 hex>" record, written with the files and their directory flushed. A
# reservation is admitted under that generation, and its issuance and consumption require the pair to still hold it,
# under both locks. Files of two generations, or one file without its partner, are refused (nothing reserved, issued
# or sent): a ledger is started afresh by moving both files aside together.
GENERATION_LINE_BYTES = len("generation ") + 32 + 1
# Real mode's format marker (GPT round 27 on #187, R27-F1): real mode writes this record in the ledger, right after its
# generation record, when it creates a pair (or finds one holding nothing but its generation records), and uses no
# pair without it. Pairs written before the "unsettled" class may record a verified reply whose settlement failed as
# "completed" (cost "-"), which would reset a task's repair count, and no reader can tell that line from a settled
# one: such a pair is refused in real mode, never reinterpreted (start a fresh pair). Mock mode neither writes nor
# needs it; a mock pair without it is unchanged.
REAL_FORMAT_RECORD = "format real-2"


def _mode_problem(pair, real: bool, path: Path):
    """Why a writer of this mode (real, or mock) may not write to this pair, or None (GPT round 28 on #187, R28-F1): the
    two modes never share a pair. Mixed-mode histories are not supported: a mock "completed" settles nothing, yet it
    would count as a completed dispatch in a real pair's job checks. Every writer checks it under both locks, before
    anything is appended."""
    if real and not pair.real_format:
        return (f"ledger pair {path.name} and {_auth_ledger(path).name} was not written by this real mode (it has no "
                f"{REAL_FORMAT_RECORD!r} record): it may predate the \"unsettled\" outcome class, whose earlier "
                "\"completed\" lines cannot be trusted to reset a task's repair count, or mock mode made it. Start a "
                "fresh ledger pair for real mode: stop every dispatcher using this one, move both files aside together "
                "and keep them as the record of its dispatches (spend stays in the spend ledger), and follow \"Real "
                f"mode's ledger pairs\" in hosts/grok/README.md first; {_holds(pair)}; no chat request sent; refusing")
    if not real and pair.real_format:
        return (f"ledger pair {path.name} and {_auth_ledger(path).name} is real mode's (it carries "
                f"{REAL_FORMAT_RECORD!r}): mock dispatch never writes to it, since mixed-mode histories are not "
                "supported (a mock completion settles nothing); use a separate ledger for mock dispatch (--ledger); "
                f"{_holds(pair)}; refusing")
    return None


def _holds(pair) -> str:
    """What a refused writer reports about the pair: how many reservations it held when this writer checked its mode,
    and that this writer appended nothing (the break test of 60e2917 on #187, F1: "nothing reserved" was printed beside
    a reservation). Scoped to that observation (GPT round 30, P3 2): another writer may append once the locks go."""
    n = len(pair.reserved)
    held = "no reservation" if n == 0 else f"{n} reservation{'' if n == 1 else 's'}"
    return f"at the mode check, the pair held {held}; this writer appended nothing"


ISSUED_LINE_BYTES = len("issued ") + 32 + 1 + 64 + 1 + 64 + 1  # nonce, decision hash, auth hash, newline
CONSUMED_LINE_BYTES = len("consumed ") + 32 + 1
RESPONSE_MAX_BYTES = 1024 * 1024
# A real-mode record holds a reply of up to openrouter.MAX_REPLY_BYTES (16 MiB) re-encoded with ensure_ascii: a raw
# non-ASCII character at most triples (UTF-8 2-4 bytes to a 6- or 12-byte escape) and a number such as 1e15 at most
# grows 4.5 times ("1000000000000000.0"); 6 times plus 1 MiB of record fields holds any reply the transport keeps. The
# child never writes more (_real_record_bytes) and the parent never reads more (the coordinator on 49553a3)
REAL_RECORD_MAX_BYTES = 6 * 16 * 1024 * 1024 + 1024 * 1024
# The terminal outcome of a dispatch: "outcome <nonce> <decision> <task id> <class> <http status> <response sha256>
# <response length> <request id> <cost>", one per nonce, appended under both locks and never removed. In mock mode the
# request id and cost are "-" (#187 adds them); a "closed" outcome has "-" for status, sha256 and length.
# #187 (real mode, the coordinator on 31ce96a): "rejected" is an explicit provider rejection (one of
# REJECTION_STATUSES, its whole error body an error object; openrouter._rejection), terminal like "unverified"; its
# status is that 4xx. The request id is the reply's generation id or "-"; the cost is the settled microdollars when
# complete usage proved it, else "-" (unknown: the spend ledger keeps the conservative settlement). Real records are
# bounded by REAL_RECORD_MAX_BYTES, mock responses by RESPONSE_MAX_BYTES.
# "content_filtered" (#187, the owner's decision of 2026-12-12): a complete, identity-verified 200 reply whose one choice
# finishes "content_filter" (OpenRouter's normalised finish, which also carries a model's refusal, message.refusal).
# It is final: the child exits REJECTED_FINAL (never repaired), and _job_problem refuses any further dispatch of its
# task id, whatever repair allowance is left; a retry needs a new task id. Real mode only (#185's mock set leaves the
# filter unresolved).
# "unsettled" (#187, GPT round 26 on #187, F1): a reply that would be "completed" (200, whole, verified, finishing
# "stop") whose local bookkeeping failed (bookkeeping_ok: not settled in the spend ledger, or an error noted in the
# record). Its cost is always "-" (the reservation stays at its worst case); the child exits REJECTED_FINAL (resolved,
# never repaired), and it never resets the repair count: only "completed" does. Real mode only.
OUTCOME_CLASSES = ("closed", "completed", "unverified", "length", "rejected", "content_filtered", "unsettled")
REJECTION_STATUSES = ("400", "401", "402", "403", "404", "413", "422", "429")  # openrouter.REJECTION_STATUSES
REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
COST_DIGITS = 16
OUTCOME_LINE_BYTES = (len("outcome ") + 32 + 1 + 64 + 1 + 128 + 1 + max(map(len, OUTCOME_CLASSES)) + 1 + 3 + 1 + 64 + 1
                      + len(str(REAL_RECORD_MAX_BYTES)) + 1 + 128 + 1 + COST_DIGITS + 1)
# An outcome counts only with its commit marker, "committed <nonce>", appended under the same locks after the outcome's
# own flush succeeded (GPT on 31ce96a, F1): a line whose flush failed can stay visible, and a later flush that
# succeeds proves nothing about it (on Linux a failed fsync can drop the dirty pages and report a later fsync clean:
# "fsyncgate"). So an outcome without its marker never releases a task, and is never completed later: its dispatch
# stays unresolved for manual recovery. A marker whose own flush fails can only be lost by a crash, which fails closed.
COMMITTED_LINE_BYTES = len("committed ") + 32 + 1
REPAIR_ALLOWANCE = 1  # host_watchdog.REPAIR_ALLOWANCE_DEFAULT, the allowance route.supervise runs under (a test pins it)
# Job identity and resolution (owner decisions 2026-12-08, after the double-send check of c5e4566: a policy edit gave the
# same job a new decision hash, and after a lost response the watchdog's repair sent it again). A ledger reservation is
# the decision hash and the decision's task id, written together under both locks before anything is issued. Within a
# pair a task id has at most one unresolved dispatch: it is admitted again only when every earlier dispatch of it has a
# valid terminal outcome record, and with a fresh decision (a new hash; hashes and nonces stay used for good). The
# outcomes that resolve a dispatch, and release its task id: "closed" (the authorization closed for good before any
# request: by the child that consumed it and refused, or by the parent for one no child consumed), "completed" (HTTP
# 200, the whole body, a valid chat completion that passes local verification), "unverified" (the same, failing local
# verification) and "length" (a valid completion cut at its token limit); in real mode also "rejected",
# "content_filtered" (#187; final: its task id is never admitted again) and "unsettled" (a verified reply whose
# settlement failed; never a new run). Anything else leaves the dispatch unresolved
# and its task id blocked: a lost connection, a timeout, a kill, a truncated or malformed body, a 200 carrying an error,
# any other status (502 and 504 included), an artifact that cannot be read, or a completion record that could not be
# written. Repairs: after "closed", "unverified" or "length" one more dispatch of the task may follow (REPAIR_ALLOWANCE,
# counted since the task's last "completed" outcome, whatever watchdog state directory asks); "completed" starts a new
# run. This guarantees client-side admission and replay safety within the authoritative ledger, not exactly-once
# execution at the provider.
REFUSAL_REASON_MAX = 4096
REFUSAL_MAX_BYTES = 64 * 1024


def _positive_int(value) -> bool:
    return type(value) is int and value > 0


def _exception_type(value) -> bool:
    return isinstance(value, type) and issubclass(value, Exception)


CALL_LAYERS_MAX = 64


def _call_layers(value):
    """Every object calling value goes through: value, then (in any order and nesting) a functools.partial's func,
    a __wrapped__ (functools.wraps), a bound method's __func__, a functools.partialmethod's func (also reached from
    the unbound method it creates, and from a __call__ that is one), and the __call__ its type defines in Python for any
    object that is not a class (a functools.partial subclass included: GPT on bde1039). A class is a layer but is
    not walked into. None for a cycle or more than CALL_LAYERS_MAX layers (GPT on 8734a32)."""
    # Depth-first with "active" (on the current path) and "done" (fully walked) sets (GPT on eb817e9): a layer
    # reached twice, such as a partial whose .func and .__wrapped__ are the same function, is walked once; only a
    # layer that reaches itself again while still active is a cycle. Every layer is kept alive in `layers`, so
    # its id() stays unique during the walk.
    layers, active, done = [], set(), set()

    def inner(v) -> list:
        found = []
        if isinstance(v, functools.partial):
            found.append(v.func)
        if inspect.ismethod(v):
            found.append(v.__func__)
        if inspect.getattr_static(v, "__wrapped__", None) is not None:
            found.append(getattr(v, "__wrapped__"))
        if isinstance(v, functools.partialmethod):
            found.append(v.func)
        # the unbound method functools makes for a partialmethod points back to it (named _partialmethod before 3.13,
        # __partialmethod__ from 3.13); before 3.13, inspect does not see through it (GPT on 6067c87)
        for marker in ("__partialmethod__", "_partialmethod"):
            pm = inspect.getattr_static(v, marker, None)
            if isinstance(pm, functools.partialmethod):
                found.append(pm.func)
        if not isinstance(v, type):
            call = inspect.getattr_static(type(v), "__call__", None)
            # a __call__ written in Python (or a class assigned as __call__); not a builtin slot such as
            # function.__call__ or functools.partial.__call__ (read statically, these are wrapper descriptors)
            if isinstance(call, functools.partialmethod):  # walk the function it invokes, not only its wrapper
                found.append(call.func)
            if call is not None and not isinstance(call, (types.WrapperDescriptorType, types.MethodWrapperType)):
                found.append(getattr(type(v), "__call__"))
        return [x for x in found if x is not None]

    def walk(v) -> bool:
        if id(v) in done:
            return True
        if id(v) in active or len(layers) >= CALL_LAYERS_MAX:  # a cycle, or too many layers
            return False
        active.add(id(v))
        layers.append(v)
        if not all(walk(x) for x in inner(v)):
            return False
        active.discard(id(v))
        done.add(id(v))
        return True
    return layers if walk(value) else None


def _synchronous(value) -> bool:
    """False unless calling value runs a synchronous function at every layer (GPT on 7e9564d, 8734a32 and bde1039):
    False for an async def, generator or async generator function at any layer _call_layers() finds, for a class at
    any layer (calling it constructs an instance: partial(cls), a wraps chain or a __call__ that reaches a class),
    and for layers that cycle or nest past CALL_LAYERS_MAX. A wrapper that hides an async function without
    __wrapped__ cannot be seen here; the siblings are trusted code of this checkout, and this check is for
    versions, not for disguise."""
    layers = _call_layers(value)
    if layers is None:
        return False
    return not any(isinstance(t, type) or inspect.iscoroutinefunction(t) or inspect.isgeneratorfunction(t)
                   or inspect.isasyncgenfunction(t) for t in layers)


def _accepts(*args, **kwargs):
    """A check that a value is a synchronous callable that takes the arguments dispatch.py passes it. A class is
    not accepted (GPT on eb817e9): calling it constructs an instance, and the helper contracts are functions whose
    results dispatch uses (a supervise class would make its "exit code" an object)."""
    def check(value) -> bool:
        if isinstance(value, type) or not callable(value) or not _synchronous(value):
            return False
        try:
            inspect.signature(value).bind(*args, **kwargs)
        except (TypeError, ValueError):  # ValueError: no signature to check
            return False
        return True
    return check


# What dispatch.py uses from each sibling, and how: a sibling of another version is refused at load, inside the
# refusal path, not met later as an AttributeError or a TypeError (H3 added br.DECISION_MAX_BYTES; GPT on bfd78ba
# and 9d89e01). This checks the interface, not the behaviour: a sibling is still trusted code of this checkout.
NEEDS = {
    "route.py": {"load_host_policy": ("a synchronous function of (path)", _accepts(None)),
                 "supervise": ("a synchronous function of (command, task_id, state, timeout, repair_exit_codes=)",
                               _accepts(None, None, None, None, repair_exit_codes=())),
                 "POLICY_MAX_BYTES": ("a positive int", _positive_int)},
    "brief_route.py": {"BriefError": ("an Exception subclass", _exception_type),
                       "BRIEF_MAX_BYTES": ("a positive int", _positive_int),
                       "DECISION_MAX_BYTES": ("a positive int", _positive_int),
                       "binding_hash": ("a synchronous function of (brief, policy, decision)", _accepts(None, None, None)),
                       "canonical": ("a synchronous function of (value)", _accepts(None)),
                       "decide": ("a synchronous function of (brief, policy) and of (brief, policy, now=)",
                                  lambda v: _accepts(None, None)(v) and _accepts(None, None, now=None)(v)),
                       "load_brief": ("a synchronous function of (path)", _accepts(None)),
                       "load_json_bounded": ("a synchronous function of (path, what, max_bytes)", _accepts(None, None, None)),
                       "NOTE": ("a non-empty string", lambda v: type(v) is str and v != ""),
                       "names_no_file": ("a synchronous function of (source)", _accepts(None)),
                       "source_label": ("a synchronous function of (source, number)", _accepts(None, None))},
}


def _positive_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _finite_positive_margin(value) -> bool:
    """An int, float or Decimal, finite and above zero: the margin feeds exact Fraction arithmetic, where infinity or
    NaN is unusable (GPT round 25 on #187, F6). The finiteness test comes first, so a Decimal NaN never reaches the
    comparison (which raises InvalidOperation)."""
    if type(value) is decimal.Decimal:
        return value.is_finite() and value > 0
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _str(value) -> bool:
    return type(value) is str and value != ""


# the transport: everything dispatch.py reads from it, in the shape it reads it. Without this entry a transport of
# another version was loaded unchecked and cached, and a missing CHAT_TIMEOUT_S was an AttributeError outside the
# refusal path (GPT round 24, F3)
NEEDS["openrouter.py"] = {
    "BudgetError": ("an Exception subclass", _exception_type),
    "RecheckRefused": ("an Exception subclass", _exception_type),
    "CHAT_TIMEOUT_S": ("a positive number", _positive_number),
    "STOP_AT_USD": ("a positive number", _positive_number),
    "MICRO": ("a positive int", _positive_int),
    "PRICE_MARGIN": ("a finite positive number", _finite_positive_margin),
    "EXPECTED_PROVIDER": ("a non-empty string", _str),
    "KEY_ENV": ("a non-empty string", _str),
    "OPENROUTER_BASE": ("a non-empty string", _str),
    "REQUEST_LOG_NAME": ("a non-empty string", _str),
    "budget_problem": ("a synchronous function of (ledger, worst, stop_at)", _accepts(None, None, None)),
    "chat": ("a synchronous function of (body, price, ledger=, request_log=, kind=, label=, stop_at=, deadline_at=, "
             "recheck=, policy=)", _accepts(None, None, ledger=None, request_log=None, kind=None, label=None, stop_at=None,
                                            deadline_at=None, recheck=None, policy=None)),
    "choice_error": ("a synchronous function of (reply)", _accepts(None)),
    "content_of": ("a synchronous function of (reply)", _accepts(None)),
    "fixed_path_problem": ("a synchronous function of (given, canonical, what)", _accepts(None, None, None)),
    "has_key": ("a synchronous function of ()", _accepts()),
    "ledger_files": ("a synchronous function of (ledger)", _accepts(None)),
    "live_price_problem": ("a synchronous function of (model, price)", _accepts(None, None)),
    "max_tokens_within": ("a synchronous function of (budget, prompt_est, price)", _accepts(None, None, None)),
    "own_file_problem": ("a synchronous function of (path)", _accepts(None)),
    "policy_problem": ("a synchronous function of (entries, worst, label, policy)", _accepts(None, None, None, None)),
    "prompt_tokens_estimate": ("a synchronous function of (body)", _accepts(None)),
    "provider_error": ("a synchronous function of (reply)", _accepts(None)),
    "read_ledger": ("a synchronous function of (ledger)", _accepts(None)),
    "snapshot_problem": ("a synchronous function of (prices, model)", _accepts(None, None)),
    "spend_ledger_problem": ("a synchronous function of (given)", _accepts(None)),
    "spent_usd": ("a synchronous function of (ledger)", _accepts(None)),
    "worst_case_micro": ("a synchronous function of (prompt_est, max_tokens, price)", _accepts(None, None, None)),
}


# Real mode's transports, by the provider the decision is bound to (the decided profile's "provider", brief_route's
# "profile-provider"): provider -> (module name, file relative to hosts/grok/, the name the report gives it). Any other
# provider is refused. Each is loaded only when a decision is bound to it, and checked against its own NEEDS entry.
CLAUDE_TRANSPORT = "../claude-anthropic/claude_anthropic.py"
CLAUDE_BASE = "https://api.anthropic.com"  # the Claude transport's BASE_URL (tools/profiles/anthropic.json's endpoint)
TRANSPORTS = {"xai": ("grok_openrouter", "openrouter.py", "OpenRouter"),
              "anthropic": ("claude_anthropic", CLAUDE_TRANSPORT, "Anthropic API")}

# the Claude transport (hosts/claude-anthropic/claude_anthropic.py): what dispatch.py reads from it, as for
# openrouter.py above, plus what it alone has (the billing qualification, the request contract, its account's ledger)
NEEDS[CLAUDE_TRANSPORT] = {
    "BudgetError": ("an Exception subclass", _exception_type),
    "LedgerError": ("an Exception subclass", _exception_type),
    "RecheckRefused": ("an Exception subclass", _exception_type),
    "CHAT_TIMEOUT_S": ("a positive number", _positive_number),
    "STOP_AT_USD": ("a positive number", _positive_number),
    "MICRO": ("a positive int", _positive_int),
    "PRICE_MARGIN": ("a finite positive number", _finite_positive_margin),
    "ACCOUNT": ("a non-empty string", _str),
    "BASE_URL": ("a non-empty string", _str),
    "KEY_ENV": ("a non-empty string", _str),
    "PROVIDER": ("a non-empty string", _str),
    "REQUEST_LOG_NAME": ("a non-empty string", _str),
    "DESTINATIONS": ("a non-empty tuple of non-empty strings",
                     lambda v: type(v) is tuple and len(v) > 0 and all(_str(d) for d in v)),
    "budget_problem": ("a synchronous function of (ledger, worst, stop_at)", _accepts(None, None, None)),
    "chat": ("a synchronous function of (body, price, ledger=, request_log=, kind=, label=, stop_at=, deadline_at=, "
             "recheck=, qualification_path=, beside=, policy=)",
             _accepts(None, None, ledger=None, request_log=None, kind=None, label=None, stop_at=None, deadline_at=None,
                      recheck=None, qualification_path=None, beside=None, policy=None)),
    "content_of": ("a synchronous function of (reply)", _accepts(None)),
    "fixed_path_problem": ("a synchronous function of (given, canonical, what)", _accepts(None, None, None)),
    "has_key": ("a synchronous function of ()", _accepts()),
    "ledger_account_problem": ("a synchronous function of (ledger)", _accepts(None)),
    "ledger_files": ("a synchronous function of (ledger)", _accepts(None)),
    "live_price_problem": ("a synchronous function of (model, price)", _accepts(None, None)),
    "max_tokens_cap": ("a synchronous function of (model, qualification_path)", _accepts(None, None)),
    "max_tokens_within": ("a synchronous function of (budget, prompt_est, price)", _accepts(None, None, None)),
    "own_file_problem": ("a synchronous function of (path)", _accepts(None)),
    "preflight_problem": ("a synchronous function of (body, qualification_path, price)", _accepts(None, None, None)),
    "policy_problem": ("a synchronous function of (entries, worst, label, policy)", _accepts(None, None, None, None)),
    "prompt_tokens_estimate": ("a synchronous function of (body)", _accepts(None)),
    "read_ledger": ("a synchronous function of (ledger)", _accepts(None)),
    "request_problem": ("a synchronous function of (body)", _accepts(None)),
    "snapshot_problem": ("a synchronous function of (prices, model)", _accepts(None, None)),
    "spend_ledger_path": ("a synchronous function of (beside=)", _accepts(beside=None)),
    "spend_ledger_problem": ("a synchronous function of (given, beside=)", _accepts(None, beside=None)),
    "spent_usd": ("a synchronous function of (ledger)", _accepts(None)),
    "success": ("a synchronous function of (record)", _accepts(None)),
    "worst_case_micro": ("a synchronous function of (prompt_est, max_tokens, price)", _accepts(None, None, None)),
}


_MODULES: dict = {}


def _load(name: str, file: str):
    """Load a sibling module once per (name, path): real mode and its tests share one loaded module of each sibling
    (#187: the transport's OPENER_FACTORY, a test's supervise), and a sibling at another path (#185's tests point HERE
    at a modified copy) is loaded afresh and checked. Any failure (ImportError, SyntaxError, an error or SystemExit raised while it runs,
    a module without what NEEDS lists, or with it in another shape) is an OSError, so the parent and the child refuse through their existing
    OSError paths instead of a traceback or a silent exit. KeyboardInterrupt is not caught: an interrupt stays one."""
    key = (name, str(HERE / file))
    if key in _MODULES:
        return _MODULES[key]
    try:
        spec = importlib.util.spec_from_file_location(name, HERE / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        unusable = [f"it lacks {attr}" if not hasattr(module, attr) else f"{attr} is not {want}"
                    for attr, (want, ok) in NEEDS.get(file, {}).items()
                    if not hasattr(module, attr) or not ok(getattr(module, attr))]
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - re-raised as the one type both callers handle
        raise OSError(f"cannot load {file}: {type(exc).__name__}: {exc}") from exc
    if unusable:
        raise OSError(f"cannot load {file}: {'; '.join(unusable)} (a version this dispatcher cannot use)")
    _MODULES[key] = module
    return module


def transport_for(provider):
    """The real-mode transport module for a decision's provider (TRANSPORTS), loaded and checked by _load (an OSError
    when it cannot be used), or None for any other provider (real mode then refuses). Exact: "XAI" is not "xai"."""
    entry = TRANSPORTS.get(provider) if type(provider) is str else None
    return _load(entry[0], entry[1]) if entry else None


def bound_provider(dec) -> object:
    """The provider a real dispatch is bound to: the decision's "profile-provider" (brief_route copies the decided
    profile's "provider"; the decision is bound by its hash and decided again in the child), never anything read from a
    reply. A decision without the field (#188's records and tests built before the binding) is OpenRouter's "xai";
    any other value, None included, has no transport and is refused (real_provider_problem) or left unresolved
    (classify_real)."""
    provider = dec["profile-provider"] if isinstance(dec, dict) and "profile-provider" in dec else "xai"
    # Grok as brief_route's Gate 1 compares a provider with a destination (str.lower(), nothing else): any name Gate 1
    # takes for xai ("XAI", "xAI") goes through OpenRouter, as in #188. No normalisation reaches the Claude transport:
    # only the exact "anthropic" does, and a look-alike ("Anthropic", "anthropic ", a homoglyph) has no transport
    if type(provider) is str and provider != "anthropic" and provider.lower() == "xai":
        return "xai"
    return provider


def _claimed_provider(args):
    """The provider the --decision file claims, read before it is verified, or None when it gives no claim. It says which
    base URL the first check asks for, and words that refusal and the spend ledger's as #188 did for a Grok decision.
    Not a second parser: a regular file read without blocking, up to brief_route.DECISION_MAX_BYTES (the largest
    decision decide() writes), and plain json.loads; a decision without the field is #188's (bound_provider()).
    Anything that does not give a plain string provider (a FIFO, a file too large, unreadable or not a JSON object, a
    provider that is not a string) is None, and the first check then accepts either base URL: the decision's provider is
    checked again once it is verified (real_provider_problem), so a false claim can bring a refusal forward and change its wording, and allows nothing."""
    path = getattr(args, "decision", None)
    if path is None:
        return None
    try:  # never blocking (a FIFO), a regular file only, bounded: the verified load comes later (brief_route)
        limit = _load("grok_brief_route", "brief_route.py").DECISION_MAX_BYTES
        fd = os.open(path, os.O_RDONLY | O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            chunks, size = [], 0
            while size <= limit:
                chunk = os.read(fd, min(1024 * 1024, limit + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
        finally:
            os.close(fd)
        if size > limit:
            return None
        dec = json.loads(b"".join(chunks).decode("utf-8"))
    except (OSError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(dec, dict):
        return None
    provider = bound_provider(dec)
    return provider if type(provider) is str else None


def shown(text) -> str:
    """brief-, policy- and reply-derived text printed on one line, controls escaped: the same escaping as
    brief_route.shown() and route.shown(), kept here so that printing a refusal never depends on loading a module
    (an error loading brief_route.py is itself what a refusal may have to report; break test of 993e637)."""
    return "".join("\\\\" if ch == "\\" else ch if ch.isprintable()
                   else ch.encode("unicode_escape", "backslashreplace").decode("ascii") for ch in str(text))


def loopback_problem(url: str):
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError as exc:
        return f"base URL is not a URL: {exc}"
    if u.scheme != "http":
        return "base URL must be plain http to a loopback mock (real endpoints are out of scope)"
    if u.username or u.password or u.query or u.fragment or u.path not in ("", "/"):
        return "base URL must be http://127.0.0.1:<port> with nothing else"
    try:
        ip = ipaddress.ip_address(u.hostname or "")
    except ValueError:
        return f"base URL host {u.hostname!r} is not a loopback IP literal (names are refused)"
    if not ip.is_loopback or str(ip) not in ("127.0.0.1", "::1"):
        return f"base URL host {u.hostname} is not 127.0.0.1 or ::1"
    if port is None:
        return "base URL needs an explicit port"
    return None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha(path: Path, what: str, limit: int) -> str:
    """sha256 of the regular file at path, read as brief_route and route.py read it: O_NONBLOCK (a FIFO swapped in
    does not block the open), the descriptor's own fstat(), and never more than limit + 1 bytes. Anything else is
    an OSError, which both callers turn into a refusal (GPT on 9d89e01: these reads were unbounded)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{what} is not a regular file: {path}")
        digest, left = hashlib.sha256(), limit + 1
        while left:
            chunk = os.read(fd, min(left, 1 << 16))
            if not chunk:
                break
            digest.update(chunk)
            left -= len(chunk)
        if not left:
            raise OSError(f"{what} exceeds {limit} bytes: {path}")
        return digest.hexdigest()
    finally:
        os.close(fd)


def _file_shas(args) -> tuple[str, str]:
    """The brief's and the policy's file hashes, each within its loader's bound."""
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    return (_file_sha(args.brief, "brief", br.BRIEF_MAX_BYTES),
            _file_sha(args.policy, "policy", route.POLICY_MAX_BYTES))


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _names_locked(path: Path, st) -> bool:
    try:
        now = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino)


def _incomplete_pair_problem(paths, missing, held) -> str:
    """The refusal for a pair with a file missing beside one that holds records: _flocked's under the locks, and the
    real preflight's by stat before any network call (the break test of 2f5da00 on #187, H2), in one wording."""
    return (f"ledger files {', '.join(map(str, paths))} are not a complete pair: {', '.join(map(str, missing))} does "
            f"not exist beside {', '.join(map(str, held))}, which holds records (the two files are created, kept and "
            "moved aside together); nothing created; refusing")


class _MissingLedgerFile(OSError):
    """_flocked(create=False) found a ledger file missing: an OSError (every caller refuses it as one) that
    _pair_mode_preflight can tell from the rest (the break test of 2f5da00 on #187, H1)."""


@contextlib.contextmanager
def _flocked(*paths: Path, create: bool = True):
    """Lock each ledger file and yield its verified descriptor (one path: the descriptor; several: a tuple in the order
    of paths). Scan and append through it, never by name (GPT on 8a875d0). create=False is the read-only mode: a missing
    file is an OSError, on every attempt, and no name is ever created (GPT on 5a92f77, F1: a read-only report recreated
    a pair moved aside for recovery)."""
    try:
        import fcntl
    except ImportError as exc:  # Windows: refused here, before the reservation and before the supervisor runs
        raise OSError("cross-process locking (fcntl.flock) is unavailable; refusing") from exc
    # So on Windows this dispatcher never reaches the supervisor's report or state writes; its preflight only takes
    # and releases the supervisor's lock.
    # The lock is on the ledger file itself, not on a separate "<ledger>.lock" (break test of 46fa979): a lock file
    # holds no data, so removing a "stale" one while it is held let a second dispatch lock a new file and reserve
    # the same hash. After the locks each path must still name its locked file (it may have been rotated between
    # the open and the flock); otherwise the locks are dropped and taken again on the files the paths now name.
    # Several files are locked in one order for every caller, by (device, inode), never by role: two dispatches whose
    # ledger and auth ledger are the same two files with the roles reversed (hard links) would otherwise each hold one
    # and wait forever for the other (GPT on 26570ad, 3). The same file under two of the names is refused before any
    # flock: a second open file description would wait forever for this process's own lock (GPT on 1d5ac28, F2).
    # A missing file is created only for a new pair: when every file that exists is empty. Beside a file that holds
    # records it is refused and left missing, before anything is created or validated (GPT on bd4bff0, F8): the pair
    # is incomplete, whatever its format.
    flags = os.O_RDWR | os.O_APPEND | O_NOFOLLOW | O_NONBLOCK
    for _ in range(LOCK_ATTEMPTS):
        fds, sts, locked, held = [], [], [], False
        try:
            slots, missing = [], []
            for path in paths:
                try:
                    fd = os.open(path, flags)
                except FileNotFoundError:
                    slots.append(None)
                    missing.append(path)
                    continue
                fds.append(fd)
                slots.append(fd)
                # each opened file is checked by its descriptor before any lock: a blocking flock on an unsafe file
                # another process holds would otherwise wait before the refusal (GPT on 2a5f51f, 1)
                prob = _ledger_file_problem(os.fstat(fd), path)
                if prob:
                    raise OSError(prob)
            if missing and not create:
                raise _MissingLedgerFile(f"ledger files {', '.join(map(str, missing))} do not exist; the read-only snapshot creates "
                              "nothing; refusing")
            if missing:
                held_records = [(path, fd) for path, fd in zip(paths, slots)
                                if fd is not None and os.fstat(fd).st_size]
                if held_records:
                    # the "missing" observation may predate another dispatch creating the whole pair (GPT on ee48513,
                    # F3): it is confirmed only under the populated files' locks (a writer holds them, and creates both
                    # names before it writes), with their names still theirs and the missing path still missing;
                    # otherwise this is a new snapshot, nothing created
                    for i in sorted((fds.index(fd) for _, fd in held_records),
                                    key=lambda i: (os.fstat(fds[i]).st_dev, os.fstat(fds[i]).st_ino)):
                        fcntl.flock(fds[i], fcntl.LOCK_EX)
                        locked.append(i)
                    if (not all(_names_locked(path, os.fstat(fd)) for path, fd in held_records)
                            or any(os.path.lexists(m) for m in missing)):
                        snapshot, snapshot_locked = fds[:], locked[:]
                        fds.clear()  # released here, so an error from it never releases them twice
                        locked.clear()
                        _release(fcntl, snapshot, snapshot_locked)
                        continue
                    raise OSError(_incomplete_pair_problem(paths, missing, [path for path, _ in held_records]))
                for i, path in enumerate(paths):
                    if slots[i] is None:
                        slots[i] = os.open(path, flags | os.O_CREAT, 0o600)
                        fds.append(slots[i])
            fds[:] = slots
            for path, fd in zip(paths, fds):
                st = os.fstat(fd)
                prob = _ledger_file_problem(st, path)
                if prob:
                    raise OSError(prob)
                if any((s.st_dev, s.st_ino) == (st.st_dev, st.st_ino) for s in sts):
                    raise OSError(f"ledger {path.name} is the same file as the ledger locked with it (another name for "
                                  "it); refusing")
                sts.append(st)
            for i in sorted(range(len(fds)), key=lambda i: (sts[i].st_dev, sts[i].st_ino)):
                fcntl.flock(fds[i], fcntl.LOCK_EX)
                locked.append(i)
            held = all(_names_locked(path, st) for path, st in zip(paths, sts))
            if held:
                yield fds[0] if len(fds) == 1 else tuple(fds)
        except BaseException:
            _release(fcntl, fds, locked, quiet=True)  # an error in flight is the one reported
            raise
        _release(fcntl, fds, locked)
        if held:
            return
    raise OSError(f"ledger {paths[0].name} kept being replaced while it was locked; refusing")


def _release(fcntl, fds: list, locked: list, quiet: bool = False) -> None:
    """Unlock and close every descriptor, each attempted whatever the others did, and never one twice: after a close
    error the number may already belong to another file (GPT on cf46401, 7: an EIO from the first close left the
    second open). The first error is raised afterwards, unless quiet (another error is already being reported). An
    interruption (any exception that is not an OSError) does not stop the others either: the first one is raised after
    every step was attempted, quiet or not (GPT on 2a5f51f, 3: one in the first unlock skipped every close, so a
    caller that caught it kept a locked descriptor)."""
    first, interrupted = None, None
    for i in reversed(locked):
        try:
            fcntl.flock(fds[i], fcntl.LOCK_UN)
        except OSError as exc:
            first = first or exc
        except BaseException as exc:
            interrupted = interrupted or exc
    for fd in fds:
        try:
            os.close(fd)
        except OSError as exc:
            first = first or exc
        except BaseException as exc:
            interrupted = interrupted or exc
    if interrupted is not None:
        raise interrupted
    if first is not None and not quiet:
        raise first


def _ledger_file_problem(st, path: Path):
    """Why a ledger (or auth ledger) file is not trusted, or None (break test of 46fa979, H5): it must be a regular
    file of this user that group and others cannot write, the same rule _read_private applies to the hand-off
    files. Another user who owns or can write it could truncate it (a replay) or plant records."""
    if not stat.S_ISREG(st.st_mode):
        return f"ledger {path.name} is not a regular file; refusing"
    if (hasattr(os, "getuid") and st.st_uid != os.getuid()) or st.st_mode & 0o022:
        return (f"ledger {path.name} is not this user's own file, or group or others can write it (owner uid "
                f"{st.st_uid}, mode {stat.S_IMODE(st.st_mode):o}); refusing")
    return None


def _ledger_entry(raw: bytes, path: Path) -> list[str]:
    if len(raw) > LEDGER_LINE_MAX:
        raise OSError(f"ledger {path.name} has a line longer than {LEDGER_LINE_MAX} bytes; refusing")
    try:
        return raw.decode("utf-8").split()
    except UnicodeDecodeError:
        raise OSError(f"ledger {path.name} is not valid UTF-8; refusing") from None


def _torn_line_problem(path: Path) -> str:
    """The refusal for a pair file whose last line has no newline: an interrupted write left it, and nothing is ever
    appended after it, so the pair is started afresh. It gives the steps the mode refusal gives (the break test of
    60e2917 on #187, R4: it said only "an interrupted write?")."""
    return (f"ledger {path.name} ends without a newline (an interrupted write?), so its pair is never appended to "
            "again. Start a fresh ledger pair: stop every dispatcher using this one, move both files aside together "
            "and keep them as the record of its dispatches (in real mode, spend stays in the spend ledger), and "
            "follow \"Real mode's ledger pairs\" in hosts/grok/README.md first; nothing appended; refusing")


def _ledger_scan(path: Path, visit=None, terminated: bool = False, fd: int | None = None, exact: bool = False) -> int:
    """Read the whole ledger in chunks and call visit(parts) for each non-blank entry; return its size in bytes
    (0 if it does not exist). Nothing is kept per line, so memory is bounded by the chunk and LEDGER_LINE_MAX, not
    by the ledger (GPT on 8734a32: blank lines were kept as empty entries). A regular file only (never through a
    symlink, O_NONBLOCK so a FIFO does not block the open), never past LEDGER_MAX_BYTES, no line over
    LEDGER_LINE_MAX, valid UTF-8 throughout. Anything else is an OSError, which every caller turns into a refusal.
    terminated=True also refuses a last line without its newline (GPT on eb817e9): an interrupted write leaves one,
    and the next append would join it to the new record.
    fd: a descriptor _flocked() verified and holds; the scan then reads it (from offset 0, os.pread) instead of
    opening the path, so it reads the locked file even if the path is renamed or replaced meanwhile (GPT on
    8a875d0). Without fd (verify()'s advisory check, outside the lock) the path is opened and read.
    exact=True (the pair's strict read, _read_pair) also refuses any line that is not exactly a record as this
    dispatcher writes it, its fields joined by single spaces: a blank line, spaces around or inside, a carriage return
    (GPT on cf46401, 8: blank lines were skipped before the validators saw them, so an extra one was admitted)."""
    own = fd is None
    if own:
        try:
            fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK)  # never through a symlink (OSError)
        except FileNotFoundError:
            return 0
    pending, total = b"", 0

    def entry(raw: bytes) -> None:
        parts = _ledger_entry(raw, path)
        if exact and (not parts or raw != " ".join(parts).encode("utf-8")):
            raise OSError(f"ledger {path.name} has a line this dispatcher did not write: {raw[:80]!r}; refusing")
        if parts and visit is not None:
            visit(parts)
    try:
        prob = _ledger_file_problem(os.fstat(fd), path)
        if prob:
            raise OSError(prob)
        while True:
            chunk = os.read(fd, 1 << 16) if own else os.pread(fd, 1 << 16, total)
            if not chunk:
                break
            total += len(chunk)
            if total > LEDGER_MAX_BYTES:
                raise OSError(f"ledger {path.name} exceeds {LEDGER_MAX_BYTES} bytes; refusing")
            start, data = 0, pending + chunk
            while True:
                end = data.find(b"\n", start)
                if end < 0:
                    break
                entry(data[start:end])
                start = end + 1
            pending = data[start:]
            if len(pending) > LEDGER_LINE_MAX:  # a line still growing past the bound: stop reading
                raise OSError(f"ledger {path.name} has a line longer than {LEDGER_LINE_MAX} bytes; refusing")
        if terminated and pending:
            raise OSError(_torn_line_problem(path))
        if pending:  # the end of the file is not a line of its own
            entry(pending)
    finally:
        if own:
            os.close(fd)
    return total


def _ledger_has(path: Path, h: str) -> bool:
    found = []
    _ledger_scan(path, lambda parts: found or (parts[:1] == [h] and found.append(True)))
    return bool(found)


def _append_line(path: Path, line: str, fd: int) -> None:
    """Append one line through fd, the descriptor _flocked() verified and holds (opened O_APPEND), never by name: the
    record goes to the locked file even if the path is renamed or replaced meanwhile (GPT on 8a875d0). Never takes
    the ledger past LEDGER_MAX_BYTES (it is then refused, not written), so a later read is never refused for an
    append this process made. A ledger whose last line has no newline is refused, not appended to: the new record
    would be joined to it (GPT on eb817e9)."""
    data = (line + "\n").encode("utf-8")
    st = os.fstat(fd)
    prob = _ledger_file_problem(st, path)
    if prob:
        raise OSError(prob)
    if st.st_size + len(data) > LEDGER_MAX_BYTES:
        raise OSError(f"ledger {path.name} is full ({st.st_size} bytes; the bound is {LEDGER_MAX_BYTES}); refusing")
    if st.st_size and os.pread(fd, 1, st.st_size - 1) != b"\n":
        raise OSError(_torn_line_problem(path))
    view = memoryview(data)
    while view:  # O_APPEND: each write goes to the end of the locked file
        view = view[os.write(fd, view):]
    os.fsync(fd)


def _auth_ledger(ledger: Path) -> Path:
    return ledger.with_name(ledger.name + ".auth")


def _attempt(step):
    """Run one cleanup step once: what it raised (an interruption too), or None; the caller raises what must not be
    swallowed after every cleanup was attempted (GPT on c5e4566, F6)."""
    try:
        step()
    except BaseException as exc:
        return exc
    return None


def _sync_dir(d: Path) -> None:
    """Flush a directory, so names created in it survive a lost machine (POSIX; Windows refuses earlier, at the
    lock)."""
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_dir_chain(d: Path) -> None:
    """Flush d, then publish each component of its real path in the directory holding it (GPT on bd4bff0, F3: with
    --state-dir run/new --ledger run/new/ledger.txt the dispatcher creates new, and a flush of new alone leaves the name
    new in run unpublished). Upward until a mount point, or a directory this process cannot write: no component in
    it, nor above it, was created by this dispatcher (it creates directories top-down, writable by their owner)."""
    cur = Path(os.path.realpath(d))
    _sync_dir(cur)
    while True:
        parent = cur.parent
        if parent == cur or os.path.ismount(cur) or not os.access(parent, os.W_OK):
            return
        _sync_dir(parent)
        cur = parent


def _read_pair(path: Path, ledger_fd: int, auth_fd: int):
    """Read the ledger pair through the descriptors _flocked() holds, strictly: None for a new pair (both files empty),
    else a namespace (generation, reserved, jobs, issued, consumed, outcomes, ledger_size, auth_size, real_format).
    Both files must begin with the same "generation <32 hex>" record (see Capacity); the ledger may then hold real
    mode's REAL_FORMAT_RECORD, once, as its second record (real_format); after it the ledger holds one reservation per
    line,
    "<64-hex decision hash> <task id>" (see Job identity), each decision reserved once, and the auth ledger only the
    records this dispatcher writes, in order: "issued <32 hex nonce> <64 hex decision> <64 hex auth.json sha256>" (a new
    nonce, a decision not issued before), "consumed <nonce>" (an issued nonce, neither consumed nor resolved) and
    "outcome ..." (see Job identity: an issued nonce not resolved before, its decision and task id as issued and
    reserved, a "closed" one before or without its consumption, any other only after it) and "committed <nonce>" (its
    outcome's commit marker, once, as the very next record after that outcome). Every issued decision must be
    reserved in the ledger. Anything else
    is an OSError: the pair is not one this dispatcher wrote, and nothing below could hold. Memory: one set entry per
    line of the 16 MiB files."""
    auth_path = _auth_ledger(path)
    issued, consumed, outcomes, issued_decisions, reserved, jobs, task_of = {}, set(), {}, set(), set(), {}, {}
    committed, previous = set(), []  # previous: the auth record read last
    agen, lgen, marked, ledger_records = [], [], [], []

    def generation(name, parts, box):
        if box:
            return False
        if len(parts) == 2 and parts[0] == "generation" and HEX32.fullmatch(parts[1]):
            box.append(parts[1])
            return True
        raise OSError(f"ledger {name} does not begin with its pair's generation record: {' '.join(parts)[:80]!r}; "
                      "refusing")

    def auth_entry(parts):
        last = previous[0] if previous else None
        previous[:] = [parts]
        if generation(auth_path.name, parts, agen):
            return
        if (len(parts) == 4 and parts[0] == "issued" and HEX32.fullmatch(parts[1]) and HEX64.fullmatch(parts[2])
                and HEX64.fullmatch(parts[3]) and parts[1] not in issued and parts[2] not in issued_decisions):
            issued[parts[1]] = (parts[2], parts[3])
            issued_decisions.add(parts[2])
        elif (len(parts) == 2 and parts[0] == "consumed" and parts[1] in issued and parts[1] not in consumed
              and parts[1] not in outcomes):
            consumed.add(parts[1])
        elif _outcome_ok(parts, issued, consumed, outcomes):
            outcomes[parts[1]] = types.SimpleNamespace(decision=parts[2], task=parts[3], cls=parts[4], status=parts[5],
                                                       sha256=parts[6], length=parts[7], request_id=parts[8],
                                                       cost=parts[9])
        elif (len(parts) == 2 and parts[0] == "committed" and parts[1] in outcomes and parts[1] not in committed
              and last is not None and last[:2] == ["outcome", parts[1]]):
            # the writer holds both locks across an outcome and its marker: a marker follows its own outcome at once,
            # never after another record (GPT on bd4bff0, F5)
            committed.add(parts[1])
        else:
            raise OSError(f"auth ledger {auth_path.name} has a record this dispatcher did not write (or wrote twice): "
                          f"{' '.join(parts)[:80]!r}; refusing")

    def ledger_entry(parts):
        # one reservation per line, a decision hash and its task id, each decision reserved once (GPT on 26570ad, 7)
        ledger_records.append(1)
        if generation(path.name, parts, lgen):
            return
        if " ".join(parts) == REAL_FORMAT_RECORD and len(ledger_records) == 2:  # right after the generation record
            marked.append(True)
            return
        if len(parts) != 2 or not HEX64.fullmatch(parts[0]) or not TASK_ID.fullmatch(parts[1]) or parts[0] in reserved:
            raise OSError(f"ledger {path.name} has a record this dispatcher did not write (or wrote twice): "
                          f"{' '.join(parts)[:80]!r}; refusing")
        reserved.add(parts[0])
        jobs.setdefault(parts[1], []).append(parts[0])
        task_of[parts[0]] = parts[1]
    if _legacy_pair(path, ledger_fd, auth_fd):
        raise OSError(f"ledger pair {path} and {auth_path} is in the format written before ledger generations "
                      "(legacy), which this dispatcher does not migrate: stop every dispatcher using it, then follow "
                      "\"Legacy and full ledgers\" in hosts/grok/README.md (offline); nothing reserved, issued or "
                      "sent; refusing")
    auth_size = _ledger_scan(auth_path, auth_entry, terminated=True, fd=auth_fd, exact=True)
    ledger_size = _ledger_scan(path, ledger_entry, terminated=True, fd=ledger_fd, exact=True)
    if not ledger_size and not auth_size:
        return None
    if not lgen or not agen:
        lone = (agen and not ledger_size and auth_size == GENERATION_LINE_BYTES) or \
               (lgen and not auth_size and ledger_size == GENERATION_LINE_BYTES)
        raise OSError(f"ledger {path.name} and {auth_path.name} are not a complete pair (one has no generation "
                      "record): the two files are created, kept and moved aside together"
                      + ("; one holds nothing but its generation record and the other is empty, which an interrupted "
                         "start of a new pair also leaves (see hosts/grok/README.md)" if lone else "") + "; refusing")
    if lgen[0] != agen[0]:
        raise OSError(f"ledger {path.name} and {auth_path.name} are not one pair (their generations differ): the two "
                      "files are created, kept and moved aside together; refusing")
    for o in outcomes.values():  # an outcome names the task its decision was reserved for, or the pair is contradictory
        if task_of.get(o.decision) != o.task:
            raise OSError(f"auth ledger {auth_path.name} records an outcome for task {o.task} whose decision "
                          f"{o.decision} is not reserved for it in {path.name}; refusing")
    if not issued_decisions <= reserved:
        raise OSError(f"auth ledger {auth_path.name} records issues for decisions that are not reserved in {path.name} "
                      "(was the ledger replaced without its .auth?); refusing")
    return types.SimpleNamespace(generation=lgen[0], reserved=reserved, jobs=jobs, issued=issued, consumed=consumed,
                                 outcomes=outcomes, committed=committed, ledger_size=ledger_size, auth_size=auth_size,
                                 real_format=bool(marked))


DECIMAL = re.compile(r"0|[1-9][0-9]{0,15}")
# The shortest body classify() accepts for each terminal class, so a recorded length below it cannot describe a real
# response (GPT on bd4bff0, F9: a "completed" record of 0 or 10 bytes was accepted). A test pins each to classify().
MIN_RESPONSE_BODIES = {
    "completed": {"mock": True, "choices": [{"message": {"content": ""}}]},
    "unverified": {"choices": [{"message": {"content": ""}}]},
    "length": {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
}
MIN_RESPONSE_BYTES = {cls: len(json.dumps(body, separators=(",", ":"))) for cls, body in MIN_RESPONSE_BODIES.items()}
# real mode's own class (#187): the shortest reply classify_real() takes as "content_filtered" (a test pins it); kept
# out of MIN_RESPONSE_BODIES, which #185 pins to the mock classify()
MIN_RESPONSE_BYTES["content_filtered"] = len(json.dumps(
    {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}, separators=(",", ":")))
# and "unsettled": the shortest reply classify_real() takes as a verified "stop" (GPT round 26 on #187, F1)
MIN_RESPONSE_BYTES["unsettled"] = len(json.dumps(
    {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]}, separators=(",", ":")))


def _outcome_ok(parts, issued, consumed, outcomes) -> bool:
    """Whether parts is an outcome record this dispatcher writes, for an issued nonce not resolved before (see Job
    identity and _outcome_line)."""
    if len(parts) != 10 or parts[0] != "outcome" or not HEX32.fullmatch(parts[1]) or parts[1] not in issued:
        return False
    nonce, decision, task, cls, status, digest, length, request_id, cost = parts[1:]
    if nonce in outcomes or issued[nonce][0] != decision or not TASK_ID.fullmatch(task) or cls not in OUTCOME_CLASSES:
        return False
    # mock mode records "- -"; real mode the generation id and the proven cost when it has them (#187)
    if not (request_id == "-" or REQUEST_ID.fullmatch(request_id)):
        return False
    if not (cost == "-" or (DECIMAL.fullmatch(cost) and len(cost) <= COST_DIGITS)):
        return False
    if cls == "closed":
        return (status, digest, length, request_id, cost) == ("-", "-", "-", "-", "-")
    if cls == "unsettled" and cost != "-":  # its settlement failed: never a proven cost (GPT round 26 on #187, F1)
        return False
    wanted = REJECTION_STATUSES if cls == "rejected" else ("200",)
    # a mock body is at most RESPONSE_MAX_BYTES and a real record at most REAL_RECORD_MAX_BYTES (#187): the outcome
    # line does not say which mode wrote it, so the larger bound holds both; a rejection's record has no minimum body
    return (nonce in consumed and status in wanted and HEX64.fullmatch(digest) is not None
            and DECIMAL.fullmatch(length) is not None
            and MIN_RESPONSE_BYTES.get(cls, 0) <= int(length) <= REAL_RECORD_MAX_BYTES)


def _outcome_line(nonce: str, decision: str, task: str, cls: str, status: str = "-", digest: str = "-",
                  length: str = "-", request_id: str = "-", cost: str = "-") -> str:
    return f"outcome {nonce} {decision} {task} {cls} {status} {digest} {length} {request_id} {cost}"


def _job_problem(pair, job: str, path: Path):
    """Why the task id job may not be admitted again in this pair (see Job identity and resolution), or None: an earlier
    dispatch of it without a terminal outcome, or a repair allowance already used since its last "completed" outcome
    (counted from the ledger, so a new watchdog state directory never restores it)."""
    nonce_of = {d: n for n, (d, _) in pair.issued.items()}
    since_completed = 0
    for d in pair.jobs.get(job, []):
        n = nonce_of.get(d)
        o = pair.outcomes.get(n) if n is not None and n in pair.committed else None
        if o is None:
            unknown = n is not None and n in pair.consumed
            state = ("reserved and never issued (another dispatch may be issuing it, or stopped there)" if n is None else
                     "recorded with an outcome whose commit marker is missing (its flush failed or was interrupted, so "
                     "the record is not known to be durable)" if n in pair.outcomes else
                     "issued and not yet used (a child may still send it)" if not unknown else
                     "used by a child, with no terminal outcome recorded: its request may have been sent (the outcome "
                     "is unknown)")
            return (("outcome unknown — job blocked: " if unknown else "job blocked: ")
                    + f"task {job} has an unresolved dispatch in ledger {path.name}: decision {d}"
                    + (f" (nonce {n})" if n is not None else "") + f" is {state}; a task id has at most one unresolved "
                    "dispatch, and is admitted again only after a terminal outcome is recorded; there is no automatic "
                    'reconcile (see "Recovering an unresolved dispatch" in hosts/grok/README.md)')
        if o.cls == "content_filtered":
            # final (the owner's decision of 2026-12-12): never admitted again, whatever allowance is left; a filtered
            # outcome never resets the repair count either
            return (f"task {job} ended with a content-filtered reply in ledger {path.name} (decision {d}): a "
                    "content-filtered outcome is final, and the task id is not dispatched again; a deliberate retry "
                    "needs a new task id (see hosts/grok/README.md)")
        # only a verified, settled success starts a new run: "unsettled" (its settlement failed) counts like any other
        # outcome that ended without one (GPT round 26 on #187, F1)
        since_completed = 0 if o.cls == "completed" else since_completed + 1
    if since_completed > REPAIR_ALLOWANCE:
        return (f"task {job} has used its repair allowance in ledger {path.name}: {since_completed} dispatches since "
                f"its last completed one ended without a verified response (the first and {REPAIR_ALLOWANCE} repair); a "
                "new watchdog state directory does not restore it (see hosts/grok/README.md)")
    return None


class _NotLegacy(Exception):
    """A record that the format before generations would not hold (see _legacy_pair)."""


def _legacy_pair(path: Path, ledger_fd: int, auth_fd: int) -> bool:
    """Whether the pair is one this dispatcher wrote before ledger generations (owner decision 2026-12-08: refused, not
    migrated; hosts/grok/README.md), validated whole (GPT on 31ce96a, F4: a valid first line made a damaged pair look
    intact): neither file begins with a generation record, not both are empty, and every record is one that format
    writes, in order and consistent: the ledger one bare 64-hex decision hash per line, each once; the auth ledger
    "issued <32 hex> <64 hex> <64 hex>" (a new nonce, a decision not issued before and reserved in the ledger) and
    "consumed <nonce>" (an issued, unconsumed nonce); every line ends with its newline. Read through the locked
    descriptors within the same bounds as _read_pair. Anything else is damaged or incomplete, refused as such."""
    first = []
    for fd in (ledger_fd, auth_fd):
        head = os.pread(fd, LEDGER_LINE_MAX + 1, 0)
        first.append(head.split(b"\n", 1)[0].decode("utf-8", "replace") if head else None)
    if first == [None, None] or any(f is not None and f.startswith("generation ") for f in first):
        return False
    reserved, issued, consumed, issued_decisions = set(), set(), set(), set()

    def led(parts):
        if len(parts) != 1 or not HEX64.fullmatch(parts[0]) or parts[0] in reserved:
            raise _NotLegacy
        reserved.add(parts[0])

    def auth(parts):
        if (len(parts) == 4 and parts[0] == "issued" and HEX32.fullmatch(parts[1]) and HEX64.fullmatch(parts[2])
                and HEX64.fullmatch(parts[3]) and parts[1] not in issued and parts[2] not in issued_decisions):
            issued.add(parts[1])
            issued_decisions.add(parts[2])
        elif len(parts) == 2 and parts[0] == "consumed" and parts[1] in issued and parts[1] not in consumed:
            consumed.add(parts[1])
        else:
            raise _NotLegacy
    try:
        _ledger_scan(path, led, terminated=True, fd=ledger_fd, exact=True)
        _ledger_scan(_auth_ledger(path), auth, terminated=True, fd=auth_fd, exact=True)
    except (_NotLegacy, OSError):
        return False
    return issued_decisions <= reserved


def _pair_mode_preflight(path: Path, real: bool):
    """Why _reserve would refuse this mode on the pair as observed now, read before any network call (the live price
    fetch included), or None (the break test of 60e2917 on #187, R2: a real dispatch on a mock pair fetched the live
    prices before its reservation refused). Read-only: it never creates a name. A file missing beside one that holds
    records is refused by stat, in _reserve's words (break test of 2f5da00, H2); a missing pair, an empty file beside a
    missing one, an empty pair, and a pair moved aside while it is read (H1) are left to _reserve, which decides under
    both locks.

    A snapshot, not a claim (GPT round 30, P3 1): it keeps the price fetch from a pair observed to be the other mode
    (or a half pair), not from one that becomes so after this read. That pair still gets the fetch, and _reserve
    refuses it under the locks before any authorization; main then says only that no chat request was sent. No lock is
    held across the network call. The check under the locks in every writer stays the guarantee."""
    auth_path = _auth_ledger(path)
    present = [p for p in (path, auth_path) if os.path.lexists(p)]
    if len(present) == 1:  # a half pair: _reserve always refuses it when the file it has holds records (H2)
        try:
            held = os.lstat(present[0])
        except FileNotFoundError:  # moved aside since: _reserve decides
            return None
        if not held.st_size:  # an empty file beside a missing one: _reserve makes the pair
            return None
        missing = [p for p in (path, auth_path) if p not in present]
        # the two lexists() results were taken apart: a dispatcher may have created and filled the whole pair between
        # them (Codex on 8a2da9c, P2). A writer creates both names before it writes a record, so a partner still
        # missing after the records were seen is a real half pair; one that has appeared is read under the locks below.
        if not any(os.path.lexists(p) for p in missing):
            # the held file is rechecked last, by identity and size: moved aside, or swapped for another file (an empty
            # one is a new pair to _reserve), since it was seen, the pair is left to _reserve (the break tests of
            # 0c40bf0 and 0f1d29b). A lock-free snapshot: an operator's move after this last check still meets the
            # refusal, which the README's steps (stop every dispatcher first) rule out, and nothing is sent either way
            try:
                again = os.lstat(present[0])
            except FileNotFoundError:
                return None
            if (again.st_dev, again.st_ino) != (held.st_dev, held.st_ino) or not again.st_size:
                return None
            return _incomplete_pair_problem((path, auth_path), missing, present)
    elif not present:
        return None
    try:
        with _flocked(path, auth_path, create=False) as (ledger_fd, auth_fd):
            pair = _read_pair(path, ledger_fd, auth_fd)
    except _MissingLedgerFile:  # moved aside since the lexists check (break test of 2f5da00, H1): _reserve decides
        return None
    if pair is None or (real and not pair.reserved and not pair.real_format):  # _reserve marks such a pair real
        return None
    return _mode_problem(pair, real, path)


def _reserve(path: Path, h: str, job: str, real: bool = False):
    """Atomically check and record the decision hash: the pair's generation (a str), or None when the decision was
    already used. Under both writer locks (taken together by _flocked, in (device, inode) order) it reads the pair
    (_read_pair; a new pair is created: both files begin with one new generation record, flushed with their
    directory and each directory on the way to it, GPT on cf46401, 4 and on bd4bff0, F3; a pair holding nothing but
    those records is flushed again, files and directories, before its first reservation, so a retry after a failed
    flush never skips it, GPT on c5e4566, F2), counts what
    earlier reservations still owe the auth ledger (see Capacity) and
    refuses (OSError) before recording anything when this dispatch would not fit: a full ledger refuses here, never
    after the hash is reserved or the child started. The generation returned is the one the issuance must find.
    job, the decision's task id, is reserved with the hash in one line; a task id with an earlier dispatch not known to
    have stopped before its request is refused (OSError) before anything is recorded (see Job identity).
    real (real mode): the pair must carry REAL_FORMAT_RECORD; a new pair, or one holding nothing but its generation
    records, gets it here, and any other pair without it is refused (OSError) before anything is recorded (GPT round 27
    on #187, R27-F1). Mock mode (real False, the default) refuses a pair that carries it (_mode_problem; GPT round 28
    on #187, R28-F1)."""
    auth_path = _auth_ledger(path)
    with _flocked(path, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(path, ledger_fd, auth_fd)
        if pair is None:
            gen = secrets.token_hex(16)
            _append_line(auth_path, f"generation {gen}", auth_fd)  # each flushed as it is written
            _append_line(path, f"generation {gen}", ledger_fd)
            if real:
                _append_line(path, REAL_FORMAT_RECORD, ledger_fd)
            _sync_dir_chain(path.parent)  # the pair's names, and the directories on the way to them
            pair = types.SimpleNamespace(generation=gen, reserved=set(), jobs={}, issued={}, consumed=set(),
                                         outcomes={}, committed=set(), auth_size=GENERATION_LINE_BYTES,
                                         ledger_size=GENERATION_LINE_BYTES + (len(REAL_FORMAT_RECORD) + 1 if real
                                                                              else 0),
                                         real_format=real)
        elif not pair.reserved:  # only the generation records: their flush may have failed (GPT on c5e4566, F2)
            if real and not pair.real_format:  # nothing recorded yet: real mode marks it as its own
                _append_line(path, REAL_FORMAT_RECORD, ledger_fd)
                pair.ledger_size += len(REAL_FORMAT_RECORD) + 1
                pair.real_format = True
            os.fsync(auth_fd)
            os.fsync(ledger_fd)
            _sync_dir_chain(path.parent)
        mode = _mode_problem(pair, real, path)
        if mode:
            raise OSError(mode)
        if h in pair.reserved:
            return None
        if not TASK_ID.fullmatch(job):
            raise OSError(f"task id {job[:140]!r} is not a valid task id; refusing")
        blocked = _job_problem(pair, job, path)
        if blocked:
            raise OSError(blocked)
        line = f"{h} {job}"
        unissued = len(pair.reserved - {d for d, _ in pair.issued.values()})
        unconsumed = len([n for n in pair.issued if n not in pair.consumed and n not in pair.outcomes])
        unresolved = len([n for n in pair.consumed if n not in pair.outcomes])
        uncommitted = len([n for n in pair.outcomes if n not in pair.committed])
        resolution = OUTCOME_LINE_BYTES + COMMITTED_LINE_BYTES
        owed = (unissued * (ISSUED_LINE_BYTES + CONSUMED_LINE_BYTES + resolution)
                + unconsumed * (CONSUMED_LINE_BYTES + resolution) + unresolved * resolution
                + uncommitted * COMMITTED_LINE_BYTES)
        own = ISSUED_LINE_BYTES + CONSUMED_LINE_BYTES + resolution
        if pair.ledger_size + len(line) + 1 > LEDGER_MAX_BYTES or \
                pair.auth_size + owed + own > LEDGER_MAX_BYTES:
            raise OSError(f"ledger {path.name} is full for new dispatches (ledger {pair.ledger_size} bytes; auth "
                          f"ledger {pair.auth_size} bytes plus {owed} owed to earlier reservations; the bound is "
                          f"{LEDGER_MAX_BYTES}): start a new ledger pair (move both files aside together)")
        _append_line(path, line, ledger_fd)
    return pair.generation


def real_timeout_problem(args):
    """A watchdog shorter than chat()'s own wait kills a paid call: its reply is lost and its reservation stays at the
    worst case (break test of #187, BT5). Real mode therefore needs --timeout >= CHAT_TIMEOUT_S + 30."""
    need = _load("grok_openrouter", "openrouter.py").CHAT_TIMEOUT_S + 30
    if args.timeout < need:
        return f"real mode needs --timeout of at least {need} s (chat waits up to {need - 30} s)"
    return None


def _file_id(path):
    """(device, inode) of an existing file, or None: two names with the same id are one file (a hard link)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _spend_ledger_paths(OR) -> dict:
    """{provider: this user's spend ledger for that provider's account}, computed only (nothing is created): the
    OpenRouter ledger in openrouter.state_dir() (grok/), the Anthropic one in anthropic/ beside it, under the same
    state root (claude_anthropic.state_dir(); real_spend_problem() checks the transport computes the same file)."""
    grok = OR.spend_ledger_path()
    return {"xai": grok, "anthropic": grok.parent.parent / "anthropic" / grok.name}


def real_paths_problem(args):
    """Point args at this user's one replay ledger, and check that a given --spend-ledger is one of this user's spend
    ledgers, or say why not (BT4).

    The replay ledger is one per user for every provider: a given --ledger must be that same file (resolved), not a
    symlink, and the existing ledger files must not be symlinks either. Without this, a second path was a second
    $4.50 and a second chance to send. The spend ledger is one per user and account (the owner's decision: separate
    caps per account, no joint cap): a given --spend-ledger must be one of those files; real_spend_problem() binds it
    to the decided provider's, once the decision is verified."""
    OR = _load("grok_openrouter", "openrouter.py")
    given = args.spend_ledger
    if given is not None:
        if Path(given).is_symlink():
            return f"spend ledger {given} is a symlink; real mode never uses a ledger through a symlink"
        try:
            canon = _spend_ledger_paths(OR)
        except OR.LedgerError as exc:
            return str(exc)
        if all(os.path.realpath(given) != os.path.realpath(c) for c in canon.values()):
            # worded for the provider the decision file claims: #188's text for a Grok decision; no claim: both files
            claimed = _claimed_provider(args)
            if claimed is None:
                return ("real mode keeps one spend ledger per user and account, at "
                        + " and ".join(f"{c} ({TRANSPORTS[p][2]})" for p, c in sorted(canon.items()))
                        + f"; {given} is another file (pass that path or leave the option out)")
            return OR.fixed_path_problem(given, canon["anthropic" if claimed == "anthropic" else "xai"], "spend ledger")
    try:
        used = OR.ensure_state_dir() / REPLAY_LEDGER_NAME
    except OR.LedgerError as exc:
        return str(exc)
    prob = OR.fixed_path_problem(args.ledger, used, "replay ledger")
    for f in (used, used.with_name(used.name + ".lock"), used.with_name(used.name + ".auth"),
              used.with_name(used.name + ".auth.lock")):
        prob = prob or OR.own_file_problem(f)
    if prob:
        return prob
    args.ledger = used
    return None


def real_spend_problem(args, provider: str, T):
    """Bind args.spend_ledger to this user's spend ledger for the decided provider's account (a given path must be
    that file: the other account's ledger is refused), default the request log beside it, and refuse a request log
    that is a protected state file, or say why not."""
    OR = _load("grok_openrouter", "openrouter.py")
    if provider == "xai":
        spend, prob = OR.spend_ledger_problem(args.spend_ledger)
    else:
        try:
            grok = OR.ensure_state_dir()
            want = _spend_ledger_paths(OR)[provider]
        except OR.LedgerError as exc:
            return str(exc)
        if T.spend_ledger_path(beside=grok) != want:  # fail closed: the transport computes another file
            return (f"the {provider} transport keeps its spend ledger at {T.spend_ledger_path(beside=grok)}, not "
                    f"{want}; refusing")
        spend, prob = T.spend_ledger_problem(args.spend_ledger, beside=grok)
    if prob:
        return prob
    used = args.ledger
    args.spend_ledger = spend
    if args.request_log is None:
        args.request_log = spend.parent / OR.REQUEST_LOG_NAME
    # the request log is appended to after the reservation; a protected state file there corrupts the ledger after a
    # paid call (GPT review of e0d53ff, M1). Compared resolved, so another spelling or a symlink is caught too, and by
    # file identity (device, inode), so a hard link elsewhere is caught as well (GPT review of 166d941, P2). Both
    # accounts' spend ledgers are protected, whichever provider this dispatch is bound to.
    protected = [f for led in _spend_ledger_paths(OR).values() for f in OR.ledger_files(led)]
    protected += [used, used.with_name(used.name + ".lock"), used.with_name(used.name + ".auth"),
                  used.with_name(used.name + ".auth.lock")]
    log_real, log_id = os.path.realpath(args.request_log), _file_id(args.request_log)
    if any(log_real == os.path.realpath(f) or (log_id is not None and log_id == _file_id(f)) for f in protected):
        return (f"the request log {args.request_log} is a protected state file (spend ledger, head, lock, replay or "
                "authorization ledger); give it a separate file")
    return OR.own_file_problem(Path(args.request_log))


def real_policy_problem(policy: dict, claimed=None):
    """Real mode's first look at the policy. The stop-at of a decision that claims Anthropic is looked at once the decision
    is verified, against the provider it is bound to, as every decision's is (stop_at_problem)."""
    if policy.get("FAKE") is not False:
        return 'real mode requires the policy to say "FAKE": false exactly (missing, null, true or a string is refused)'
    return None if claimed == "anthropic" else stop_at_problem(policy, _load("grok_openrouter", "openrouter.py"))


def stop_at_problem(policy: dict, T):
    """Why the policy's stop-at is no limit within that of the transport T's account, or None."""
    al = policy.get("allowances") if isinstance(policy.get("allowances"), dict) else {}
    stop = al.get("stop-at-usd")
    if not (isinstance(stop, (int, float)) and not isinstance(stop, bool) and 0 < stop <= T.STOP_AT_USD):
        return f"real mode needs allowances.stop-at-usd in (0, {T.STOP_AT_USD}]"
    return None


def real_base_problem(args) -> str | None:
    """Real mode's first check, before any file is written: the base URL is the one of the provider the decision file
    claims (exactly, or with one trailing slash), worded as #188 worded it for a Grok decision. Checked again once the
    decision is verified (real_provider_problem), against the provider it is bound to."""
    OR = _load("grok_openrouter", "openrouter.py")
    claimed = _claimed_provider(args)
    if claimed is None:  # no claim: either transport's base URL, as at b5dcb309; the verified checks decide
        if args.base_url not in [b + tail for b in (OR.OPENROUTER_BASE, CLAUDE_BASE) for tail in ("", "/")]:
            return (f"real mode accepts only the base URL {OR.OPENROUTER_BASE} (provider xai, through OpenRouter) or "
                    f"{CLAUDE_BASE} (provider anthropic, direct)")
        return None
    if claimed == "anthropic":
        if args.base_url not in (CLAUDE_BASE, CLAUDE_BASE + "/"):
            return f"real mode for provider anthropic accepts only the base URL {CLAUDE_BASE}"
        return None
    if args.base_url.rstrip("/") != OR.OPENROUTER_BASE or args.base_url not in (OR.OPENROUTER_BASE, OR.OPENROUTER_BASE + "/"):
        return f"real mode accepts only the base URL {OR.OPENROUTER_BASE}"
    return None


def real_provider_problem(policy: dict, dec: dict, args):
    """Real mode sends only for a decision bound to a provider with a transport (TRANSPORTS; the decision's
    profile-provider, never the reply), at that transport's base URL, to authorized destinations, with that transport's
    key present, and with the spend ledger of that provider's account (real_spend_problem)."""
    provider = bound_provider(dec)  # a decision without the field is #188's OpenRouter decision (never Anthropic's)
    try:
        T = transport_for(provider)
    except OSError as exc:
        return str(exc)
    if T is None:
        return f"real mode has no transport for provider {provider!r} (supported: {', '.join(sorted(TRANSPORTS))})"
    base = T.OPENROUTER_BASE if provider == "xai" else T.BASE_URL
    if provider != "xai" and base != CLAUDE_BASE:  # fail closed: real_base_problem() admitted CLAUDE_BASE
        return f"the {provider} transport's base URL {base} is not the one real mode accepts; refusing"
    if args.base_url not in (base, base + "/"):
        return f"real mode for provider {provider} accepts only the base URL {base}"
    auth = policy.get("authorization")
    dests = auth.get("destinations") if isinstance(auth, dict) else None
    firsts = {d.split()[0].lower() for d in dests if isinstance(d, str) and d.split()} if isinstance(dests, list) else set()
    need = ("openrouter", "xai") if provider == "xai" else tuple(T.DESTINATIONS)
    missing = [d for d in need if d not in firsts]
    if missing:
        return f"real mode needs authorization destinations {' and '.join(need)}; missing: {', '.join(missing)}"
    if not T.has_key():
        return f"{T.KEY_ENV} is not set"
    return real_spend_problem(args, provider, T)


WATCHDOG_STATE = "watchdog-state.json"


WATCHDOG_FILE = str(HERE.parents[1] / "tools" / "host_watchdog.py")
NEEDS[WATCHDOG_FILE] = {
    "_TaskLock": ("a class", lambda v: isinstance(v, type)),
    "load_state": ("a synchronous function of (path, task_id)", _accepts(None, None)),
    "timeout_problem": ("a synchronous function of (timeout)", _accepts(None)),
    "state_write_problem": ("a synchronous function of (path)", _accepts(None)),
    "supervisor_paths": ("a synchronous function of (state)", _accepts(None)),
    "state_name_problem": ("a synchronous function of (state)", _accepts(None)),
    "SIBLING_PREFIX": ("a str", lambda v: type(v) is str and v != ""),
    "SIBLING_SUFFIX": ("a str", lambda v: type(v) is str and v != ""),
    "SIBLING_HEX": ("an int", lambda v: type(v) is int and v > 0),
    "repair_exhausted": ("a synchronous function of (state, allowance)", _accepts(None, None)),
    "REPAIR_ALLOWANCE_DEFAULT": ("an int", lambda v: type(v) is int and v >= 0),
}


def _name_key(name: str) -> str:
    """A file name as a case-insensitive or normalising filesystem compares it: Unicode decomposition (NFD), then case
    folding."""
    return unicodedata.normalize("NFD", name).casefold()


def _same_dir(a: Path, b: Path) -> bool:
    """Whether a and b are one directory, or would be: while one is absent, they are where the names below their nearest
    common directory are the same. realpath alone tells apart two paths of one directory that no link joins (a bind
    mount, macOS's /System/Volumes/Data): a ledger under a --state-dir still to be made passed as elsewhere, and the
    reservation then wrote it where the supervisor keeps its state."""
    try:
        return os.path.samefile(a, b)
    except OSError:  # one is absent: compare where they would be
        a, b = Path(os.path.realpath(a)), Path(os.path.realpath(b))
    if _name_key(str(a)) == _name_key(str(b)):
        return True
    while _name_key(a.name) == _name_key(b.name) and a != a.parent and b != b.parent:
        a, b = a.parent, b.parent
        with contextlib.suppress(OSError):  # still absent: one directory further up
            return os.path.samefile(a, b)
    return False


def _one_place(a: Path, b: Path) -> bool:
    """Whether a and b can name the same file: the same existing file (os.path.samefile, so another name for it, such
    as a hard link, counts) or, when either is absent, the same directory and the same name under _name_key (a
    case-insensitive or normalising filesystem would make them one). Conservative: on a case-sensitive filesystem two
    names that differ only in case count too while either is absent."""
    if os.path.lexists(a) and os.path.lexists(b):
        try:
            return os.path.samefile(a, b)
        except OSError:  # a dangling link: compare the names
            pass
    return _same_dir(a.parent, b.parent) and _name_key(a.name) == _name_key(b.name)


def _ledger_clash(wd, state: Path, ledger: Path):
    """Why the replay ledger (or its auth ledger) is one of the supervisor's files for this state, or None (GPT on
    a723774, F2: a ledger naming the absent watchdog-state.json was created there by the reservation, and the
    watchdog then refused a "state" holding a decision hash, after the decision was burned). Compared with every path
    the watchdog creates or replaces (wd.supervisor_paths: the state, its lock, the default escalation packages) by
    _one_place, and with the names of its temporary files in the state's directory (exactly wd.SIBLING_PREFIX,
    wd.SIBLING_HEX hex digits, wd.SIBLING_SUFFIX, under _name_key)."""
    sibling = re.compile(re.escape(_name_key(wd.SIBLING_PREFIX)) + f"[0-9a-f]{{{wd.SIBLING_HEX}}}"
                         + re.escape(_name_key(wd.SIBLING_SUFFIX)))
    for led in (ledger, _auth_ledger(ledger)):
        for own in wd.supervisor_paths(state):
            if _one_place(led, own):
                return (f"the ledger file {led} is the supervisor's {own.name} in {state.parent} (the same file or the "
                        "same name); keep the ledger apart from the --state-dir's supervisor files")
        # exactly the supervisor's pattern (GPT on 26570ad, 9: any ".hs-...tmp" was refused, ".hs-ledger.tmp" too)
        if sibling.fullmatch(_name_key(led.name)) and _same_dir(led.parent, state.parent):
            return (f"the ledger file {led} is named like the supervisor's temporary files in {state.parent}; keep the "
                    "ledger apart from the --state-dir's supervisor files")
    return None


def _real_files_clash(wd, state: Path, paths):
    """Why one of real mode's own files (the spend ledger, its head and lock, the request log) is one of the
    supervisor's files for this state, or None: the same comparison _ledger_clash makes for the replay ledger (#185,
    GPT on a723774, F2), applied to the files real mode writes beside it (the coordinator on the merge of 26570ad: a
    request log named watchdog-state.json was appended to where the watchdog keeps its state). The temporary names are
    matched exactly as _ledger_clash matches them (wd.SIBLING_PREFIX, wd.SIBLING_HEX hex digits, wd.SIBLING_SUFFIX,
    under _name_key; #185, GPT on 26570ad, 9): a name only resembling them is real mode's to use."""
    sibling = re.compile(re.escape(_name_key(wd.SIBLING_PREFIX)) + f"[0-9a-f]{{{wd.SIBLING_HEX}}}"
                         + re.escape(_name_key(wd.SIBLING_SUFFIX)))
    for f in paths:
        f = Path(f)
        for own in wd.supervisor_paths(state):
            if _one_place(f, own):
                return (f"real mode's file {f} is the supervisor's {own.name} in {state.parent} (the same file or the "
                        "same name); keep the spend ledger and the request log apart from the --state-dir's supervisor "
                        "files")
        if sibling.fullmatch(_name_key(f.name)) and _same_dir(f.parent, state.parent):
            return (f"real mode's file {f} is named like the supervisor's temporary files in {state.parent}; keep the "
                    "spend ledger and the request log apart from the --state-dir's supervisor files")
    return None


def real_supervisor_problem(args):
    """_real_files_clash for this real dispatch's spend ledger files and request log, before the decision is used."""
    wd = _load("host_watchdog", WATCHDOG_FILE)
    OR = _load("grok_openrouter", "openrouter.py")
    return _real_files_clash(wd, args.state_dir / WATCHDOG_STATE,
                             [*OR.ledger_files(Path(args.spend_ledger)), Path(args.request_log)])


def supervisor_problem(state_dir: Path, task_id: str, timeout, ledger: Path | None = None):
    """Why the supervisor (tools/host_watchdog.py) would not start the child for this task in this state directory,
    or None. Checked before the decision is reserved, with the watchdog's own lock and state validation, so that a
    busy lock (another dispatch on the same --state-dir), a directory it cannot write, a state of another task, a
    stopped task or an interrupted attempt refuses with exit 3 and starts no process (break test of 46fa979, H4: the
    watchdog's own exit 3 came after the reservation and the issued authorization, under the code that means
    "refused, no process started"). The watchdog's other refusals before it launches are covered too (GPT on
    8a875d0), through its own predicates: a --timeout that is not a finite positive number (timeout_problem, given
    the value as the watchdog parses it: route.supervise passes str(timeout), read with float(); GPT on 7da420c, F2;
    it also refuses a timeout longer than host_execution.TIMEOUT_MAX_S, the longest wait the executor can make on
    every platform; GPT on d081534, F1) and a spent repair allowance with no repair pending (repair_exhausted, at the
    default allowance route.supervise uses). Its remaining ones cannot arise from what route.supervise passes: an
    empty --task-id (always "grok-dispatch-<task>"), --allowance, call or cash limits, gate/non-goal/high-risk flags
    (none passed), no command (always the child).

    The paths the watchdog creates or replaces before it launches, each checked here (GPT on 7da420c, F1: a random
    sibling was probed while the watchdog writes a fixed one):
    - the state directory: created (parents too), as the lock and save_state would create it, and probed with an
      exclusively created, uniquely named file that is removed (this dispatcher's dispatch-<nonce> directories go
      there too);
    - <state>.lock: taken and released with the watchdog's own _TaskLock, which creates it if absent and opens it
      without blocking and never through a link, refusing anything but a regular file (GPT on 1d5ac28, F3: a FIFO
      there blocked the open; GPT on a723774, F4: a dangling link there had its target created); it stays, empty, as
      the watchdog leaves it;
    - <state>: read with the watchdog's load_state, opened without blocking and refused unless a regular file (F3);
      replaced by save_state's rename (checked by state_write_problem: not a directory; in a sticky directory, owned
      as rename requires);
    - save_state's temporary file: a new, uniquely and shortly named (".hs-<16 hex>.tmp") owner-only sibling created
      exclusively (GPT on 1d5ac28, F1: the fixed <state>.tmp was opened with truncation, so a hard link there was
      written through; GPT on a723774, F1 and F3: mode and name length); state_write_problem creates one with the same
      function, flushes it and removes it. No existing file is opened for it, so nothing already in the directory can
      block it or be written through;
    - the directory opened read-only and flushed, as save_state flushes it on POSIX (state_write_problem; GPT on
      d081534, F2: a directory that opens can still refuse an fsync).
    state_write_problem runs under the lock, as the watchdog saves under it. Not checked, and why: the rename itself
    (performing it would replace the state); the I/O limits of the write itself (a full disk or quota, or an I/O
    error while it writes or flushes, can still fail the watchdog's save); the escalation package
    <state stem>.<status>.json, which the watchdog writes only when it stops a task (the stops it would make before a
    launch are refused above, and after a launch the send has happened).
    The lock is released before the reservation: a dispatch that takes it in between still makes this one's watchdog
    stop, after the reservation, and the paths can change in between. That race remains, as #187's
    supervisor_problem() states for the same check.

    ledger: the replay ledger. It and its auth ledger must not be any of those files (_ledger_clash; GPT on a723774,
    F2): the reservation would write a decision hash into a file the watchdog then reads or replaces."""
    if os.path.lexists(state_dir) and not state_dir.is_dir():
        return f"--state-dir {state_dir} exists and is not a directory"
    tools = str(HERE.parents[1] / "tools")
    sys.path.insert(0, tools)  # the watchdog imports its sibling modules from its own directory, as when it runs
    try:
        wd = _load("host_watchdog", WATCHDOG_FILE)
    finally:
        sys.path.remove(tools)
    try:  # the value as the watchdog reads it: route.supervise passes str(timeout), and its --timeout is float()
        shown_timeout = str(timeout)
        seen = float(shown_timeout)
    except (TypeError, ValueError):  # ValueError also for an int too long for str()
        shown_timeout, seen = "a value that is not a number", None
    prob = wd.timeout_problem(seen)
    if prob:
        if len(shown_timeout) > 40:
            shown_timeout = f"a number of {len(shown_timeout)} characters"
        return f"{prob} (got --timeout {shown_timeout}); the supervisor would refuse to run the child"
    named = wd.state_name_problem(state_dir / WATCHDOG_STATE)  # before anything is made (GPT on c5e4566, F4)
    if named:
        return f"{named}; the supervisor would refuse to run the child"
    if ledger is not None:
        clash = _ledger_clash(wd, state_dir / WATCHDOG_STATE, ledger)
        if clash:
            return clash
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        probe = state_dir / f".dispatch-write-check-{secrets.token_hex(8)}"
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
    except OSError as exc:
        return f"--state-dir {state_dir} is not writable ({exc.strerror or exc}); the supervisor could not keep its state"
    # the close and the removal each attempted once, whatever the other raised; an interruption is raised after both
    # (GPT on c5e4566, F6: a close reporting EIO skipped the removal and left the probe behind)
    closed, removed = _attempt(lambda: os.close(fd)), _attempt(lambda: os.unlink(probe))
    for exc in (closed, removed):
        if exc is not None and not isinstance(exc, OSError):
            raise exc
    if removed is not None:
        return f"{probe} was created by this check and cannot be removed ({removed.strerror or removed})"
    if closed is not None:
        return (f"--state-dir {state_dir} is not writable ({closed.strerror or closed}); the supervisor could not keep "
                "its state")
    lock = wd._TaskLock(state_dir / WATCHDOG_STATE)
    got = lock.acquire()
    if got != lock.OK:
        return (f"the supervisor lock in {state_dir} is held by another dispatch; wait for it or use another --state-dir"
                if got == lock.BUSY else f"the supervisor lock in {state_dir} cannot be taken ({lock.error})")
    try:
        # #187 (GPT on ee8183b): a regular temp file is only ever left by an interrupted save (the watchdog writes it
        # under this lock and renames it): remove it, so a read-only leftover neither burns the decision nor stops the
        # dispatch. Anything else there (a symlink, a FIFO) is left for state_write_problem to refuse
        tmp = state_dir / (WATCHDOG_STATE + ".tmp")
        if os.path.lexists(tmp) and stat.S_ISREG(os.lstat(tmp).st_mode):
            try:
                tmp.unlink()
            except OSError as exc:
                return f"{tmp} is left from an interrupted save and cannot be removed ({exc.strerror or exc})"
        state = wd.load_state(state_dir / WATCHDOG_STATE, f"grok-dispatch-{task_id}")
        cannot_save = wd.state_write_problem(state_dir / WATCHDOG_STATE)  # under the lock, as the watchdog saves
    except SystemExit as exc:
        return f"{exc} (use a separate --state-dir for each task)"
    finally:
        lock.release()
    if cannot_save:
        return f"the supervisor could not save its state before it starts the child: {cannot_save}"
    if state.get("terminal_reason"):
        return (f"the supervisor has stopped task {task_id} in {state_dir} ({state['terminal_reason']}); "
                "use a new --state-dir")
    if "in_flight" in state:
        return f"an earlier attempt for {task_id} in {state_dir} was interrupted; reconcile it or use a new --state-dir"
    if wd.repair_exhausted(state, wd.REPAIR_ALLOWANCE_DEFAULT):
        return (f"the supervisor's repair allowance for {task_id} in {state_dir} is spent (R01/R02/R03); "
                "use a new --state-dir")
    return None


def verify(args, child: bool = False) -> tuple[dict | None, dict | None, str | None]:
    """Return (brief, decision, None) when dispatch may proceed, else (None, None, reason).

    The child runs the same checks; for it the decision must already be recorded as used (by
    the parent that issued its authorization) instead of being unused.
    """
    route, br = _load("grok_route", "route.py"), _load("grok_brief_route", "brief_route.py")
    real = getattr(args, "real_openrouter", False)  # mock mode's callers (#185's tests) may not name it
    if real:
        prob = real_base_problem(args) or real_paths_problem(args)
        if prob:
            return None, None, prob
    else:
        prob = loopback_problem(args.base_url)
        if prob:
            return None, None, prob
        if args.ledger is None:
            return None, None, "the mock needs --ledger (the used decision hashes)"
    policy, err = route.load_host_policy(args.policy)
    if policy is None:
        return None, None, err
    if real:
        prob = real_policy_problem(policy, _claimed_provider(args))
        if prob:
            return None, None, prob
    try:
        brief = br.load_brief(args.brief)
    except br.BriefError as exc:
        return None, None, f"brief unusable (Gate 1): {exc}"
    try:
        given = br.load_json_bounded(args.decision, "decision", br.DECISION_MAX_BYTES)
    except br.BriefError as exc:
        return None, None, f"no valid decision: {exc}"
    fresh = br.decide(brief, policy)
    if fresh["route"] == "blocked":
        f = fresh["first-failing-gate"]
        return None, None, f"the current brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if given.get("route") == "blocked" or given.get("decision-sha256") != br.binding_hash(brief, policy, given):
        return None, None, "decision hash does not match the current brief, policy and decision (tampered, substituted or stale)"
    if br.canonical(given) != br.canonical(fresh):
        return None, None, "decision differs from a fresh decision on the current brief and policy (stale or tampered)"
    if given.get("human-gate") in ("review-before-dispatch", "approval-required"):
        return None, None, (f"HumanGate {given['human-gate']} was requested by the user: a human must approve "
                            "before dispatch, and this dispatcher has no approval step")
    # the brief's "now" keeps the decision deterministic; freshness and the deadline are judged at the real time
    real_now = datetime.datetime.now(datetime.timezone.utc)
    live = br.decide(brief, policy, now=real_now)
    stamp = real_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if live["route"] == "blocked":
        f = live["first-failing-gate"]
        return None, None, f"at the real time {stamp} the brief and policy decide blocked: Gate {f['gate']} ({f['name']}): {f['reason']}"
    if live["profile"] != given["profile"]:
        return None, None, f"at the real time {stamp} the decision would pick {live['profile']}, not {given['profile']} (stale)"
    if real:  # the transport, base URL, destinations, key and spend ledger of the provider this decision is bound to
        prob = real_provider_problem(policy, given, args) or stop_at_problem(policy, transport_for(bound_provider(given)))
        if prob:
            return None, None, prob
    try:
        used = _ledger_has(args.ledger, given["decision-sha256"])
    except (OSError, UnicodeError) as exc:
        return None, None, f"ledger unusable: {args.ledger}: {exc}"
    if used and not child:
        return None, None, f"decision {given['decision-sha256']} was already used (replay refused)"
    if child and not used:
        return None, None, "decision was not recorded by an issuing parent"
    args.policy_doc = policy
    return brief, given, None


def _file_meant(ws: Path, s: str) -> str | None:
    """The file of the workspace that a refused source seems to mean ("src/a.py ", "README.md section 3"), or None. For the
    message only."""
    names = (s.strip(), s.split()[0].rstrip(",:;")) if s.strip() else ()
    return next((n for n in names if n and n != s and os.path.isfile(ws / n)), None)


def source_attachments(brief: dict) -> list[tuple[str, str]]:
    """The text of each brief source but those declared as no file (brief_route.names_no_file). A ValueError names every
    other source that is missing, too large, outside the workspace, no regular file or not UTF-8 (such a source was left
    out without a word, and the prompt was paid; review of 2026-12-24, A4), or that holds a secret."""
    br = _load("grok_brief_route", "brief_route.py")
    ws = Path(brief["workspace"]).resolve()
    out, problems = [], []
    for n, s in enumerate(brief["sources"], 1):
        if br.names_no_file(s):
            continue
        name = br.source_label(s, n)
        try:
            if br.path_problem(brief["workspace"], s):
                problems.append(f"{name}: outside the workspace")
                continue
            p = ws / s
            if not os.path.lexists(p):
                meant = _file_meant(ws, s)
                problems.append(f"{name}: no such file" + (f"; name just the file {meant}" if meant and br.source_label(meant, n) == meant else ""))
            elif not p.resolve().is_relative_to(ws):
                problems.append(f"{name}: a link that leads outside the workspace")
            elif not p.is_file():
                problems.append(f"{name}: not a regular file")
            else:
                with open(p, "rb") as f:
                    data = f.read(SOURCE_MAX_BYTES + 1)
                if len(data) > SOURCE_MAX_BYTES:
                    problems.append(f"{name}: larger than {SOURCE_MAX_BYTES} bytes")
                    continue
                text = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()   # as read_text() read it
                found = br.secret_classes({"content": text})
                if found:
                    problems.append(f"{name} holds a secret-shaped value ({', '.join(found)}); not sent")
                else:
                    out.append((s, text))
        except UnicodeError:
            problems.append(f"{name}: not UTF-8 text")
        except (OSError, ValueError, RuntimeError) as exc:   # RuntimeError: a loop of links (Python before 3.13)
            problems.append(f"{name}: cannot be read ({type(exc).__name__})")
    if problems:
        what = ("source " + problems[0] if len(problems) == 1 else
                f"{len(problems)} of the brief's {len(brief['sources'])} sources cannot be sent: " + "; ".join(problems))
        raise ValueError(f"{what}. A source is a whole file of the workspace (no glob, folder, line range or anchor) or a URL; "
                         f'anything else begins with "{br.NOTE}" and is not sent')
    return out


def payload_for(brief: dict, dec: dict, real: bool = False, profile: dict | None = None) -> dict:
    checks = "\n".join(f"- {c['command']}  => {c['expect']}" for c in brief["acceptanceChecks"])
    user = f"{brief['objective']}\n\nAcceptance checks:\n{checks}"
    if brief.get("nonGoals"):
        user += "\n\nNon-goals:\n" + "\n".join(f"- {g}" for g in brief["nonGoals"])
    for name, text in source_attachments(brief):
        user += f"\n\nSource file {name}:\n```\n{text}\n```"
    system = (f"Holdshort-routed task {dec['task-id']} (decision {dec['decision-sha256']}). "
              "Work only inside the declared workspace.")
    if real:
        system += "\n" + OUTPUT_CONTRACT.format(effects=", ".join(brief["permittedEffects"]))
    if real and bound_provider(dec) == "anthropic":
        # no system prompt on a Claude call (CLAUDE.md cold-cache rule; the adapter's one request shape): the same text
        # leads the one user message
        messages = [{"role": "user", "content": system + "\n\n" + user}]
    else:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    body = {"model": dec["profile-model"], "messages": messages}
    if real:
        params = (profile or {}).get("request-params")
        if isinstance(params, dict):
            body.update({k: v for k, v in params.items() if k in ("reasoning", "temperature")})
    else:
        body["metadata"] = {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": dec["task-id"]}
    return body


def real_plan(args, brief: dict, dec: dict, live_check: bool = True):
    """(body, price, None) with max_tokens fitted to the reservation and the spend ledger, else (None, None, reason).
    The transport is the decision's provider's (bound_provider). For a Claude decision max_tokens is also kept within
    the billing qualification's output ceiling, and the request contract, the adapter's preflight (the key's shape,
    the pinned prices at the tier of this prompt's upper bound, the billing qualification) and the ledger's account are
    checked here, before the decision is used."""
    provider = bound_provider(dec)
    try:
        OR = transport_for(provider)
    except OSError as exc:
        return None, None, str(exc)
    if OR is None:
        return None, None, f"real mode has no transport for provider {provider!r}"
    claude = provider == "anthropic"
    qualification = getattr(args, "anthropic_qualification", None) if claude else None
    policy = args.policy_doc
    model = dec["profile-model"]
    profile = next((p for p in policy.get("profiles", []) if isinstance(p, dict) and p.get("id") == dec["profile"]), None)
    prices = policy.get("prices")
    price = prices.get(model) if isinstance(prices, dict) else None
    if profile is None or not isinstance(price, dict):
        return None, None, "no profile or price for the decided model"
    if claude and profile.get("request-params", {}) != {}:
        # never dropped without a word (early break test of 2c62ef46): the call has one shape, and carries none of them
        params = profile["request-params"]
        if isinstance(params, dict):  # only a plain name is shown: what else stands there could be a key
            plain = sorted(k for k in params if re.fullmatch(r"[a-z_]{1,24}", k))
            other = len(params) - len(plain)
            named = ", ".join([*map(repr, plain[:8]), *([f"{len(plain) - 8} more"] if len(plain) > 8 else []),
                               *([f"{other} other name{'s' * (other > 1)} (not shown)"] if other else [])])
        else:
            named = f"not an object but {type(params).__name__}"
        return None, None, (f"request-params of the Claude profile: {named}; a Claude call carries model, one user message "
                            "and max_tokens only, so none can be sent")
    prob = OR.snapshot_problem(prices, model)
    if prob:
        return None, None, prob
    try:
        body = payload_for(brief, dec, real=True, profile=profile)
        heat = body.get("temperature", 0)
        if isinstance(heat, bool) or not isinstance(heat, (int, float)) or not 0 <= heat <= 2:  # a NaN too
            return None, None, f"request-params temperature {str(heat)[:40]} is not a number from 0 to 2"
        json.dumps(body, allow_nan=False)  # nor a NaN or an infinity inside "reasoning"
        est = OR.prompt_tokens_estimate(body)
    except (OSError, ValueError) as exc:
        return None, None, str(exc)
    overhead = (policy.get("economics") or {}).get("delegate-overhead-usd", 0)
    from decimal import ROUND_FLOOR, Decimal
    reservation = int((Decimal(str(dec["all-in-bound-usd"])) - Decimal(str(overhead))).scaleb(6).to_integral_value(rounding=ROUND_FLOOR))
    try:
        body["max_tokens"] = OR.max_tokens_within(reservation, est, price)
        if claude:  # never above the billing qualification's output ceiling
            cap = OR.max_tokens_cap(model, qualification)
            if cap is not None:
                body["max_tokens"] = min(body["max_tokens"], cap)
        if body["max_tokens"] < MIN_COMPLETION_TOKENS:
            return None, None, (f"reservation ${reservation / OR.MICRO:.6f} leaves {body['max_tokens']} completion tokens "
                                f"after a {est}-token prompt upper bound (< {MIN_COMPLETION_TOKENS})")
        if claude:
            prob = (OR.request_problem(body) or OR.preflight_problem(body, qualification, price)
                    or OR.ledger_account_problem(args.spend_ledger))
            if prob:
                return None, None, prob
        worst = OR.worst_case_micro(est, body["max_tokens"], price)
        rsn = body.get("reasoning")
        rmt = rsn.get("max_tokens") if isinstance(rsn, dict) else None
        if rmt is not None and (isinstance(rmt, bool) or not isinstance(rmt, int) or not 0 < rmt < body["max_tokens"]):
            # the worst case covers max_tokens of output; a reasoning budget at or above it is not covered
            return None, None, (f"request-params reasoning.max_tokens {rmt!r} must be a positive integer below "
                                f"max_tokens {body['max_tokens']} (the worst case covers max_tokens only)")
        prob = OR.budget_problem(args.spend_ledger, worst, policy["allowances"]["stop-at-usd"])
        # a preview, as budget_problem is: chat() asks again under the lock of the reservation
        prob = prob or OR.policy_problem(OR.read_ledger(args.spend_ledger), worst, dec["task-id"], policy)
    except (OR.BudgetError, OSError) as exc:
        return None, None, str(exc)
    if prob:
        return None, None, prob
    if live_check:
        prob = OR.live_price_problem(model, price)
        if prob:
            return None, None, prob
    args.plan_note = (f"max_tokens {body['max_tokens']} (prompt upper bound {est}); worst case ${worst / OR.MICRO:.6f} "
                      f"(prices x{OR.PRICE_MARGIN}) within the reservation ${reservation / OR.MICRO:.6f}; spent so far "
                      f"${OR.spent_usd(args.spend_ledger):.6f}")
    return body, price, None


# ---- private hand-off between parent and child ---------------------------------------------

def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _read_private(path: Path, limit: int = 4 * 1024 * 1024) -> bytes:
    fd = os.open(path, os.O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise OSError(f"{path.name} is not a private regular file (0600, owned by this user)")
        chunks, left = [], limit + 1  # a read loop: one os.read() may return less than asked
        while left:
            chunk = os.read(fd, left)
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            raise OSError(f"{path.name} exceeds {limit} bytes")
        return data
    finally:
        os.close(fd)


def _private_dir_problem(d: Path):
    try:
        st = os.lstat(d)
    except OSError as exc:
        return f"authorization directory unusable: {exc}"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        return "authorization directory is not a private directory (0700, owned by this user, not a symlink)"
    return None


def issue(args, dec: dict, body: dict, price: dict | None = None, *, generation: str):
    """Create the private directory, the hashed hand-off files and an issued, single-use authorization.
    Called only after the decision hash was reserved in the ledger pair of this generation (_reserve's result).
    Returns the identity issued (auth: the auth.json path; ledger, generation, nonce, decision, auth_sha: exactly what
    _record_issued recorded), which the parent keeps for every later ledger lookup and write: it never reads that
    identity back from auth.json (GPT on 8a8320f, F2)."""
    brief_sha, policy_sha = _file_shas(args)  # first: a refused read leaves no private directory behind
    args.state_dir.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(16)
    priv = args.state_dir / f"dispatch-{nonce}"
    os.mkdir(priv, 0o700)
    os.chmod(priv, 0o700)
    payload_bytes = _canon(body)
    _write_private(priv / "payload.json", payload_bytes)
    doc = {"schema": AUTH_SCHEMA, "nonce": nonce, "mode": "real" if args.real_openrouter else "mock",
           "created-at": datetime.datetime.now(datetime.timezone.utc).timestamp(), "ttl-s": AUTH_TTL_S,
           "base-url": args.base_url, "brief": str(args.brief.resolve()), "policy": str(args.policy.resolve()),
           "decision": str(args.decision.resolve()), "ledger": str(args.ledger.resolve()),
           "brief-file-sha256": brief_sha, "policy-file-sha256": policy_sha,
           "decision-sha256": dec["decision-sha256"], "payload-sha256": _sha(payload_bytes),
           "ledger-generation": generation}
    if args.real_openrouter:
        price_bytes = _canon(price)
        _write_private(priv / "price.json", price_bytes)
        doc.update({"price-sha256": _sha(price_bytes), "spend-ledger": str(args.spend_ledger.resolve()),
                    "request-log": str(args.request_log.resolve()),
                    "stop-at-usd": args.policy_doc["allowances"]["stop-at-usd"], "max-tokens": body["max_tokens"]})
        if bound_provider(dec) == "anthropic":  # the billing qualification the child must use (None: the tracked one)
            qual = getattr(args, "anthropic_qualification", None)
            doc["anthropic-qualification"] = str(Path(qual).resolve()) if qual is not None else None
    auth_bytes = _canon(doc)
    _write_private(priv / "auth.json", auth_bytes)
    try:
        _record_issued(args.ledger, generation, nonce, dec["decision-sha256"], _sha(auth_bytes),
                       real=args.real_openrouter)
    except OSError:  # nothing was issued: leave no authorization files behind
        for name in ("auth.json", "payload.json"):
            with contextlib.suppress(OSError):
                (priv / name).unlink()
        with contextlib.suppress(OSError):
            priv.rmdir()
        raise
    return types.SimpleNamespace(auth=priv / "auth.json", ledger=args.ledger, generation=generation, nonce=nonce,
                                 decision=dec["decision-sha256"], auth_sha=_sha(auth_bytes))


def _record_issued(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str, real: bool = False) -> None:
    """Append the issued record under both locks, only if the pair still has the generation the decision was reserved
    under, the decision is reserved in it, and no authorization was issued for it yet: one issued authorization per
    decision and pair (GPT on 26570ad, 1; GPT on cf46401, 1 and 3: either file rotated between the reservation and
    the issuance let a decision be issued again, or overbooked the auth ledger). Otherwise nothing is issued."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation:
            raise OSError(f"ledger pair {ledger.name} changed since decision {decision} was reserved (another "
                          "generation); nothing issued; refusing")
        mode = _mode_problem(pair, real, ledger)  # real: this writer's mode (GPT round 28 on #187, R28-F1)
        if mode:
            raise OSError(mode)
        if decision not in pair.reserved:
            raise OSError(f"decision {decision} is not reserved in ledger {ledger.name}; nothing issued; refusing")
        if any(d == decision for d, _ in pair.issued.values()):
            raise OSError(f"decision {decision} already has an issued authorization (one per decision); refusing")
        _append_line(auth_path, f"issued {nonce} {decision} {auth_sha}", auth_fd)


def _consume(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str,
             appended: list | None = None, real: bool = False):
    """Record the authorization as consumed, under both locks, in the pair of the generation it was issued in: why the
    child must not send, or None. appended: receives True as soon as the consumed record is written and flushed, so a
    caller still knows it consumed when releasing the locks then raises (GPT on cf46401, 5)."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation:
            return "the ledger pair changed since this authorization was issued (another generation)"
        mode = _mode_problem(pair, real, ledger)  # real: the authorization's mode (GPT round 28 on #187, R28-F1)
        if mode:
            return mode
        if pair.issued.get(nonce) != (decision, auth_sha):
            return "authorization was not issued by a dispatching parent"
        if nonce in pair.consumed:
            return "authorization already used (single use)"
        if nonce in pair.outcomes:
            return "authorization closed (its dispatch stopped before any request)"
        _append_line(auth_path, f"consumed {nonce}", auth_fd)
        if appended is not None:
            appended.append(True)
    return None


def _ledger_state(ledger: Path, generation: str, nonce: str, task: str):
    """What the pair now holds for nonce and its task, read in one snapshot under both locks: a namespace (cls: the
    nonce's outcome class or None; committed; consumed; blocked: why the job checks (_job_problem) would refuse a fresh
    decision for task, or None), or None when the pair cannot be read or is no longer this generation's. The job checks
    are not the whole admission: a fresh decision's reservation still checks its room and the rest (GPT on ee48513,
    F2: a committed outcome does not by itself admit the task; the repair allowance may be used)."""
    auth_path = _auth_ledger(ledger)
    try:
        with _flocked(ledger, auth_path, create=False) as (ledger_fd, auth_fd):  # read-only: never creates a name
            pair = _read_pair(ledger, ledger_fd, auth_fd)
            if pair is None or pair.generation != generation:
                return None
            o = pair.outcomes.get(nonce)
            return types.SimpleNamespace(cls=o.cls if o else None, committed=nonce in pair.committed,
                                         consumed=nonce in pair.consumed, blocked=_job_problem(pair, task, ledger))
    except OSError:
        return None


def _recorded_report(rc: int, task: str, what: str, exc: Exception, st) -> str | None:
    """The report after recording what (the dispatch's outcome) failed partway with exc, from st, a _ledger_state read
    after the failure: what the ledger holds and what its job checks say, never what it should hold. None when the
    pair holds no committed outcome for it (the caller reports the dispatch as unresolved)."""
    if st is None:
        return (f"Supervised send failed: rc={rc}; {what} could not be recorded ({exc}), and the ledger cannot be read "
                f"again: whether task {task} is resolved is not known; check the ledger before any retry (see "
                "hosts/grok/README.md)")
    if not st.committed:
        return None
    how = ("" if st.cls != "closed" else
           " (closed before any request by the child that used the authorization)" if st.consumed else
           " (closed: no child used the authorization, no request sent)")
    admission = ("passes the ledger's job checks for a fresh decision (its reservation still checks the rest)"
                 if st.blocked is None else f"is not admitted again: {st.blocked}")
    return (f"Supervised send failed: rc={rc}; {what} was written but a flush or the lock release failed ({exc}): the "
            f"ledger now records it as {st.cls}{how}; task {task} {admission}; a crash may still remove that record's "
            "commit marker, which would block the task (check the ledger)")


def _record_outcome(ledger: Path, generation: str, nonce: str, decision: str, auth_sha: str, cls: str,
                    status: str = "-", digest: str = "-", length: str = "-", consumed_here: bool = False,
                    request_id: str = "-", cost: str = "-", real: bool = False) -> bool:
    """Append the dispatch's terminal outcome under both locks, flushed, then its commit marker once that flush
    succeeded (see Job identity and resolution, COMMITTED_LINE_BYTES): True when it is recorded and committed (now, or
    the same record before). An outcome found without its marker is never committed later: False. "closed" closes the
    authorization for good, so it can never be
    consumed: the child that consumed it (consumed_here) may close it when it refuses before sending; any other caller
    (the parent) only one that no child consumed, since a consuming child may have sent. Any other class needs the
    consumption. False when another outcome is recorded, a consuming child may have sent, or the pair no longer has the
    authorization; an OSError when the record cannot be written (the dispatch then stays unresolved)."""
    auth_path = _auth_ledger(ledger)
    with _flocked(ledger, auth_path) as (ledger_fd, auth_fd):
        pair = _read_pair(ledger, ledger_fd, auth_fd)
        if pair is None or pair.generation != generation or pair.issued.get(nonce) != (decision, auth_sha):
            return False
        mode = _mode_problem(pair, real, ledger)  # real: this writer's mode (GPT round 28 on #187, R28-F1)
        if mode:
            raise OSError(mode)
        if nonce in pair.outcomes:  # recorded before: it counts only if committed, and is never committed later
            o = pair.outcomes[nonce]
            return (nonce in pair.committed
                    and (o.cls, o.status, o.sha256, o.length, o.request_id, o.cost)
                    == (cls, status, digest, length, request_id, cost))
        if cls == "closed" and nonce in pair.consumed and not consumed_here:
            return False  # a child consumed it and may have sent
        if cls != "closed" and nonce not in pair.consumed:
            return False  # a response needs its consumption
        task = next(t for t, ds in pair.jobs.items() if decision in ds)  # the task it was reserved for
        _append_line(auth_path, _outcome_line(nonce, decision, task, cls, status, digest, length, request_id, cost),
                     auth_fd)
        # reached only when the outcome's own flush succeeded: its commit marker (see COMMITTED_LINE_BYTES)
        _append_line(auth_path, f"committed {nonce}", auth_fd)
    return True


def child_verify(auth_path: Path):
    """(args, brief, dec, body, price, None, consumed) when the child may send, else (None, None, None, None, None,
    reason, consumed) (#187: price, the price planned with the body). consumed is the identity of the authorization this child consumed (ledger, generation, nonce, decision,
    auth_sha: exactly what _consume recorded it under), or None when it consumed none. Only a child that did is the one
    that could have sent, so only its refusal may be reported as "no request sent" (break test of 46fa979: a second
    child refused at _consume wrote that record after the consuming child had sent), and every later step that names
    the authorization uses this identity, never a new read of auth.json (GPT on e7a606e, F1: a file replaced after the
    consumption named another dispatch's authorization, which the refusal then closed as its own)."""
    none = (None,) * 5
    consumed = None
    priv = auth_path.parent
    prob = _private_dir_problem(priv)
    if prob:
        return (*none, prob, consumed)
    try:
        auth_bytes = _read_private(auth_path, 64 * 1024)
        auth = json.loads(auth_bytes)
        if not isinstance(auth, dict) or auth.get("schema") != AUTH_SCHEMA or priv.name != f"dispatch-{auth.get('nonce')}":
            return (*none, "not a dispatch authorization for this directory", consumed)
        if auth.get("mode") not in ("mock", "real"):
            return (*none, "an authorization of an unknown mode", consumed)
        ledger = Path(auth["ledger"])
        identity = types.SimpleNamespace(ledger=ledger, generation=auth["ledger-generation"], nonce=auth["nonce"],
                                         decision=auth["decision-sha256"], auth_sha=_sha(auth_bytes),
                                         # #187: real mode's recheck takes the lifetime from here, never a new read
                                         created_at=auth.get("created-at"), ttl_s=auth.get("ttl-s"),
                                         real=auth["mode"] == "real")
        appended = []
        try:
            prob = _consume(identity.ledger, identity.generation, identity.nonce, identity.decision, identity.auth_sha,
                            appended, real=identity.real)
        except OSError as exc:
            if not appended:  # before the consumption: not this child's to report
                raise
            prob = f"the consumption was recorded, then releasing the ledger locks failed ({exc})"
        consumed = identity if appended else None
        if prob:
            return (*none, prob, consumed)
        age = datetime.datetime.now(datetime.timezone.utc).timestamp() - float(auth["created-at"])
        if not (0 <= age <= min(float(auth["ttl-s"]), AUTH_TTL_S)):
            return (*none, "authorization expired", consumed)
        real = auth["mode"] == "real"
        args = argparse.Namespace(real_openrouter=real, base_url=auth["base-url"], brief=Path(auth["brief"]),
                                  policy=Path(auth["policy"]), decision=Path(auth["decision"]), ledger=ledger,
                                  spend_ledger=Path(auth["spend-ledger"]) if real else None,
                                  request_log=Path(auth["request-log"]) if real else None,
                                  anthropic_qualification=Path(auth["anthropic-qualification"])
                                  if real and auth.get("anthropic-qualification") is not None else None)
        if _file_shas(args) != (auth["brief-file-sha256"], auth["policy-file-sha256"]):
            return (*none, "brief or policy changed after the parent verified them", consumed)
        # Gates 1-5 again at the real time, same profile, immediately before the send (gates.md binding item 3)
        brief, dec, why = verify(args, child=True)
        if why:
            return (*none, why, consumed)
        if dec["decision-sha256"] != auth["decision-sha256"]:
            return (*none, "decision differs from the authorized one", consumed)
        payload_bytes = _read_private(priv / "payload.json")
        if _sha(payload_bytes) != auth["payload-sha256"]:
            return (*none, "payload changed after authorization", consumed)
        price = None
        if real:
            body, price, why = real_plan(args, brief, dec, live_check=False)
            if why:
                return (*none, why, consumed)
            if body["max_tokens"] != auth["max-tokens"] or auth["stop-at-usd"] != args.policy_doc["allowances"]["stop-at-usd"]:
                return (*none, "max_tokens or stop-at differ from what the policy gives now", consumed)
            price_bytes = _read_private(priv / "price.json")
            if _sha(price_bytes) != auth["price-sha256"] or json.loads(price_bytes) != price:
                return (*none, "price file changed or differs from the policy price", consumed)
        else:
            body = payload_for(brief, dec)
        if _canon(body) != payload_bytes:
            return (*none, "payload differs from the one rebuilt from the verified brief, policy and decision", consumed)
        return args, brief, dec, body, price, None, consumed
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:  # nesting: GPT on 2a5f51f, 2
        return (*none, f"authorization unusable: {type(exc).__name__}: {exc}", consumed)


REFUSAL_FILE = "child-refusal.json"
# owner decision: a reply cut off at max_tokens (finish_reason "length") is not a success. Its cost is settled as
# reported; it is INCOMPLETE: the child exits INCOMPLETE_RC, the content goes to INCOMPLETE_CONTENT, nothing applies it
# (the same convention as #192's Claude transport)
INCOMPLETE_RC = 7
# The parent's exit codes, decided from the child's record, never taken from the watchdog: 0 sent and verified,
# 3 refused, 4 reply unreadable or not marked MOCK, 5 not verified (wrong identity, unknown finish, HTTP or transport
# error), 6 refused by the budget, 7 incomplete, 8 no usable record, 9 not published. The child itself exits 0
# whenever it has recorded an outcome, so a reply's verdict never spends a watchdog repair (GPT on 14e2e7f).
UNVERIFIED_RC = 5
BUDGET_RC = 6
NO_RECORD_RC = 8
INCOMPLETE_CONTENT = "response-content.INCOMPLETE.txt"


SUCCESS_FINISH = "stop"  # the only finish_reason that is a success; anything else is INCOMPLETE ("length") or UNVERIFIED


def choice_content(reply):
    """The string content of the reply's one choice's message object, whatever its finish_reason, or None."""
    if finish_reason(reply) is None:
        return None
    message = reply["choices"][0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, str) else None


def success_content(reply):
    """The content of a well-formed successful reply, or None: exactly one choice, finish_reason "stop", a message
    object and string content (an empty string counts). Anything else is never a success (GPT on 7316871)."""
    if finish_reason(reply) != SUCCESS_FINISH:
        return None
    message = reply["choices"][0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, str) else None


def finish_reason(reply):
    """The finish_reason of the reply's one choice. None when the reply does not have exactly one choice, the choice
    has none (missing, null or not a string), or the choice carries an error: such a reply is never a success."""
    if choice_error(reply):
        return None
    try:
        choices = reply["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            return None
        f = choices[0]["finish_reason"]
    except (KeyError, IndexError, TypeError):
        return None
    return f if isinstance(f, str) else None


def _transport_or_none():
    try:
        return _load("grok_openrouter", "openrouter.py")
    except OSError:
        return None


def choice_error(reply) -> bool:
    """True when any choice of the reply carries an "error" that is not null, even an empty one: the transport's own
    choice_error(), so this and the spend ledger's settlement read a reply the same way (GPT round 24, F1). Content
    beside an error is never a success nor INCOMPLETE (the coordinator on 5ae13ae). A transport that cannot be loaded
    makes every reply an error (fail closed)."""
    OR = _transport_or_none()
    return True if OR is None else OR.choice_error(reply)


def reply_error(reply) -> bool:
    """True when the reply carries an error object at the top level or on a choice, even an empty one: the transport's
    provider_error(), the predicate settlement() uses (GPT round 24, F1). Fail closed when it cannot be loaded."""
    OR = _transport_or_none()
    return True if OR is None else OR.provider_error(reply)


# The child's exit when it consumed its authorization, refused before any request and closed the authorization for
# good, under the pair lock: the only result that proves nothing was sent. The supervisor is opted in to it
# (route.supervise repair_exit_code, host_watchdog --repair-exit-code): only it makes the attempt repairable, and any
# other failure (a lost response, a kill, a crash, a failed close) is terminal (owner decision 2026-12-08, option c).
CLOSED_BEFORE_SEND = 6
RESPONSE_UNVERIFIED = 7  # a complete response that fails local verification, or one cut at its token limit
SEND_UNRESOLVED = 5  # anything else after the consumption: the request may have reached the endpoint
# #187 (real mode): an explicit provider rejection that a repair cannot fix. A repair resends the same request, so only
# a rate limit (429, transient by definition) may succeed on it; a bad, unauthorized, unpaid, forbidden or flagged, not
# found, too large or unprocessable request (400, 401, 402, 403, 404, 413, 422) would fail the same way, and a 400 or
# 403 can charge again for a generation that had started. Resolved (the task id is released) but terminal at the
# supervisor: not one of route.supervise's repair exits (the coordinator on the plan; a design choice for review)
# The same exit also ends, unrepaired, a real reply the supervisor would otherwise repair (length, unverified) when its
# settlement failed or its record notes an error: local bookkeeping never pays for a second send (GPT round 25 on
# #187, F2). The outcome keeps the reply's class; only the repair is withheld.
REJECTED_FINAL = 8
REPAIRABLE_REJECTIONS = ("429",)


def child_exit(cls, status: str = "-", repairable: bool = True) -> int:
    """The child's exit for an outcome class (see Job identity): 0 completed; 7 unverified, length or a repairable
    rejection (the supervisor's conditional repair); REJECTED_FINAL for any other rejection and for content_filtered
    (final); 5 when unresolved.
    repairable=False (a real reply whose settlement failed or whose record notes an error) turns the repair exit 7 into
    REJECTED_FINAL: resolved, never repaired (GPT round 25 on #187, F2)."""
    if cls == "completed":
        return 0
    if cls == "unsettled":
        return REJECTED_FINAL  # a verified reply whose settlement failed: resolved, never repaired (GPT r26, F1)
    if cls == "rejected":
        rc = RESPONSE_UNVERIFIED if status in REPAIRABLE_REJECTIONS else REJECTED_FINAL
    elif cls == "content_filtered":
        rc = REJECTED_FINAL  # final (the owner's decision of 2026-12-12): released, never repaired
    else:
        rc = RESPONSE_UNVERIFIED if cls in ("unverified", "length") else SEND_UNRESOLVED
    return REJECTED_FINAL if rc == RESPONSE_UNVERIFIED and not repairable else rc


def bookkeeping_ok(r) -> bool:
    """Whether a real record's local bookkeeping completed: the call settled in the spend ledger and, for a 200 reply,
    no error noted (a rejection's record always carries its HTTP error text, which is the rejection itself, not a
    bookkeeping failure). Only then may a reply's class be repaired (child_exit's repairable; GPT round 25 on #187,
    F2); a settlement that failed withholds the repair of a 429 as well."""
    return (isinstance(r, dict) and r.get("settled") is True
            and (r.get("status") != 200 or not r.get("error")))
META_FILE = "response-meta.json"
# The child's completion signal (GPT on 31ce96a, F2): written only after response.json, response-meta.json and their
# directory were all flushed, holding both files' sha256; the parent records an outcome only when it is there and
# matches. Files that look complete without it prove nothing about their publication.
EVIDENCE_FILE = "response-evidence.json"


def _strict_object(pairs):
    names = [k for k, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError("a JSON object with a member named twice")
    return dict(pairs)


def _strict_constant(name):
    raise ValueError(f"a bare {name}, which JSON does not have")


def _strict_float(text):
    value = float(text)
    if not math.isfinite(value):  # 1e999, as openrouter.py's strict_loads
        raise ValueError(f"a number out of range {text[:32]}")
    return value


def _strict_json(text: str):
    """json.loads, refusing what the standard does not allow or leaves ambiguous (GPT on bd4bff0, F2): NaN, Infinity
    and -Infinity, a number that Python can only read as one of them, and an object with two members of one name
    (Python keeps the last, so a duplicated finish_reason could hide an explicit null). A ValueError, as for any malformed body."""
    return json.loads(text, parse_constant=_strict_constant, parse_float=_strict_float,
                      object_pairs_hook=_strict_object)


def classify(meta: dict, data: bytes, model: str | None = None):
    """(class, reason): the terminal outcome class of a response (see Job identity and resolution), or None and why it
    leaves the dispatch unresolved. Mock mode recognises only a 200 chat completion; #187 classifies provider replies.
    Shared by the child (its exit code) and the parent (the outcome record), so both read the same evidence the same
    way. #187's mock guarantees kept on merging: a provider error anywhere in the reply (the top level, a choice, or
    finish_reason "error": also reply_error, the transport's provider_error; the coordinator on 5ae13ae) is never a
    terminal class, and a complete reply naming another model than the decision's (model) is "unverified", never
    "completed"."""
    if meta.get("error") is not None:
        return None, f"no complete response: {meta['error']}"
    status, declared = meta.get("status"), meta.get("content-length")
    if status != 200:
        return None, f"HTTP {status}: not a response this dispatcher can classify (mock mode recognises only 200)"
    if len(data) > RESPONSE_MAX_BYTES or meta.get("received") != len(data):
        return None, f"the response exceeds {RESPONSE_MAX_BYTES} bytes or was not read whole"
    lengths = meta.get("content-lengths", [declared] if declared is not None else [])
    if len(lengths) != 1 or lengths[0] != declared or meta.get("transfer-encoding"):
        return None, (f"an ambiguously framed response (Content-Length {lengths}, Transfer-Encoding "
                      f"{meta.get('transfer-encoding')}): exactly one length and no transfer coding are accepted")
    if declared is None or not DECIMAL.fullmatch(str(declared)) or int(declared) != len(data):
        return None, f"a truncated or unframed response ({len(data)} bytes of {declared})"
    try:
        reply = _strict_json(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # nesting past the decoder's limit is malformed too
        return None, "a malformed response body"
    if not isinstance(reply, dict) or "error" in reply or reply_error(reply):
        return None, "a 200 response carrying an error (its execution is not known to have ended)"
    choices = reply.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:  # exactly one choice (the coordinator on 31ce96a)
        return None, "not a chat completion with exactly one choice"
    choice = choices[0]
    if not isinstance(choice, dict) or "error" in choice:  # an error inside the choice is a provider error too
        return None, "a 200 response whose choice carries an error (its execution is not known to have ended)"
    message = choice.get("message")
    if not isinstance(message, dict) or "error" in message:  # an error in the message is a provider error too
        return None, "a choice whose message is missing or carries an error (GPT on bd4bff0, F1)"
    if message.get("role", "assistant") != "assistant":  # absent: the assistant's; any other role is not a reply
        return None, f"a message whose role is {str(message.get('role'))[:40]!r}, not the assistant's"
    try:
        content, finish = message["content"], choice.get("finish_reason", "stop")  # absent: as "stop"
    except (KeyError, TypeError, AttributeError):
        return None, "not a chat completion"
    if finish is None:  # an explicit null is not an absent field (GPT on 31ce96a, F3)
        return None, "a choice with an explicit null finish_reason"
    if not isinstance(content, str):
        return None, "not a chat completion"
    if finish == "error":
        return None, "a choice that ended in an error (finish_reason error)"
    if finish not in ("stop", "length"):
        return None, f"an unrecognised finish_reason {str(finish)[:40]!r}"
    if model is not None and reply.get("model") != model:
        return "unverified", "a complete response from another model than the decision's"
    if finish == "length":
        return "length", "a valid completion cut at its token limit"
    if reply.get("mock") is not True:
        return "unverified", "a complete response that fails local verification (not marked MOCK)"
    return "completed", "a complete response, marked MOCK"


def classify_real(r: dict, dec: dict | None = None):
    """(class, reason, status, request id, cost) for a real-mode record (#187; the coordinator on 31ce96a): the
    terminal outcome class of a provider reply, or None and why it leaves the dispatch unresolved. Shared by the child
    (its exit code) and the parent (the outcome record), and it mirrors report_real()'s verdict: "completed" exactly
    when report_real() reports a success.
    - completed: HTTP 200, the reply kept whole, no provider error (provider_error: top level, a choice, or
      finish_reason "error"), one choice finishing "stop" with string content, the decision's model and provider,
      settled in the spend ledger and no error in the record;
    - length: the same, finishing "length";
    - unverified: the same complete, error-free completion from another model or provider. A settlement that
      failed, or an error noted in the record, keeps the class of a length, unverified or content_filtered reply,
      with cost "-": local bookkeeping never makes a reply repairable;
    - unsettled: what would be completed, but its local bookkeeping failed (bookkeeping_ok: not settled, or an error
      noted in the record); its cost "-"; resolved, never repaired, and it never resets the repair count (GPT round 26
      on #187, F1: it was "completed", which did);
    - content_filtered: the same complete, error-free completion from the decision's model and provider, finishing
      "content_filter": final (the owner's decision of 2026-12-12; #185's mock set leaves the filter unresolved);
    - rejected: an explicit provider rejection, an HTTP status in openrouter.REJECTION_STATUSES whose whole error body
      is an error object (the record's "rejection");
    - None: anything else (a 200 carrying any provider error, 408, every 5xx, a truncated, malformed or dropped body, a
      timeout, a lost connection, an unrecognised finish or shape): the request may have run, and its end is unknown.
    The request id is the reply's generation id when it is a short plain token; the cost is the settled
    microdollars only when complete usage proved it (record "cost-known"), else "-": the spend ledger keeps the
    conservative settlement, and an error is never read as a cost of zero.
    The branch is the provider the decision is bound to (bound_provider: its profile-provider; no decision, or one
    without the field, is OpenRouter's), never the reply's shape: the rules above are OpenRouter's ("xai"), a Claude
    decision's record is classified by _classify_anthropic(), and any other provider leaves the dispatch unresolved. A
    reply in the other provider's shape is therefore not recognised, and unresolved."""
    provider = bound_provider(dec)
    if provider == "anthropic":
        return _classify_anthropic(r, dec)
    if provider != "xai":
        return None, f"no transport for provider {str(provider)[:40]!r}: the record cannot be classified", "-", "-", "-"
    if not isinstance(r, dict) or _record_problem(r) or "refused" in r:
        return None, "the record is not a reply record", "-", "-", "-"
    rid = r.get("generation-id")
    rid = rid if isinstance(rid, str) and REQUEST_ID.fullmatch(rid) else "-"
    micro = r.get("cost-micro")
    cost = (str(micro) if r.get("cost-known") is True and type(micro) is int and 0 <= micro < 10 ** COST_DIGITS
            else "-")
    status, resp, rej = r.get("status"), r.get("response"), r.get("rejection")
    if status != 200:
        if (resp is None and isinstance(rej, dict) and rej.get("status") == status
                and str(status) in REJECTION_STATUSES):
            etype = rej.get("error-type")
            return ("rejected", f"an explicit provider rejection (HTTP {status}"
                    + (f", {etype}" if isinstance(etype, str) else "") + ")", str(status), "-", "-")
        return None, f"HTTP {status}: not an explicit provider rejection with its whole error body", "-", "-", "-"
    if not isinstance(resp, dict):
        return None, f"no complete reply was kept ({r.get('error') or 'none recorded'})", "-", "-", "-"
    if reply_error(resp):
        return None, "a 200 reply carrying a provider error (its execution is not known to have ended)", "-", "-", "-"
    finish = finish_reason(resp)
    if finish not in (SUCCESS_FINISH, "length", "content_filter") or choice_content(resp) is None:
        return (None, f"not a recognised completion (finish_reason {str(finish)[:40]!r}, or not exactly one choice "
                "with a message of string content)", "-", "-", "-")
    OR = _transport_or_none()
    identity = r.get("identity-ok") is True and (dec is None or (
        r.get("model-reported") == dec.get("profile-model")
        and OR is not None and r.get("provider-reported") == OR.EXPECTED_PROVIDER))
    if not identity:
        return "unverified", "a complete reply from another model or provider", "200", rid, "-"
    if not bookkeeping_ok(r):
        # settlement is local bookkeeping after a complete, valid reply: its failure never makes the reply
        # repairable (a repair would pay for a second send; the child's exit withholds it, child_exit's repairable).
        # The class stays the reply's own, its cost unknown ("-"), and the reservation stays at its worst case;
        # report_real reports the failure (the coordinator on the plan)
        cost = "-"
    if finish == "content_filter":
        # final (the owner's decision of 2026-12-12; GPT's design answer, option A): a repair would resend the same
        # request, likely filtered again and charged again
        return "content_filtered", "a complete reply stopped by a content filter (final)", "200", rid, cost
    if finish == "length":
        return "length", "a valid completion cut at its token limit", "200", rid, cost
    if not bookkeeping_ok(r):
        return ("unsettled", "a complete, verified reply whose local settlement or record failed (its cost unknown)",
                "200", rid, "-")
    return "completed", "a complete, verified reply", "200", rid, cost


ANTHROPIC_STOPS = {"end_turn": "completed", "max_tokens": "length", "refusal": "content_filtered"}
ANTHROPIC_SKIPPED_BLOCKS = ("thinking", "redacted_thinking")  # adaptive thinking's blocks: billed as output, not text


def anthropic_view(reply):
    """(stop_reason, text) of a reply in the shape of Anthropic's Messages API, or None when it is not one: a JSON
    object of type "message" from the assistant, with no "error", whose content is a list of blocks, each a "text" block
    with string text (joined, in order, into text) or a thinking block (skipped). Any other block (tool_use, a server
    tool, an unknown type) or shape is not a recognised reply. stop_reason is the raw value (None when missing)."""
    if not isinstance(reply, dict) or "error" in reply or reply.get("type") != "message" \
            or reply.get("role") != "assistant":
        return None
    content = reply.get("content")
    if not isinstance(content, list):
        return None
    parts = []
    for block in content:
        if not isinstance(block, dict):
            return None
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif kind not in ANTHROPIC_SKIPPED_BLOCKS:
            return None
    return reply.get("stop_reason"), "".join(parts)


def _anthropic_text(reply) -> str:
    """The text blocks of any reply that has them, joined, for the readable copy of a reply that is not a success
    (never bound, never applied); "" otherwise."""
    content = reply.get("content") if isinstance(reply, dict) else None
    if not isinstance(content, list):
        return ""
    return "".join(b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text"
                   and isinstance(b.get("text"), str))


def _anthropic_identity(r: dict, dec: dict) -> bool:
    """The identity hosts/claude-anthropic/claude_anthropic.py's chat() checked (the adapter's model identity), and the
    record's and the reply's model against this decision; Anthropic's API reports no provider, so none may be
    reported."""
    if not isinstance(dec, dict):
        return False
    resp = r.get("response") if isinstance(r.get("response"), dict) else {}
    return (r.get("identity-ok") is True and r.get("model-reported") == dec.get("profile-model")
            and resp.get("model") == dec.get("profile-model") and r.get("provider-reported") is None)


def _classify_anthropic(r: dict, dec: dict):
    """classify_real() for a decision bound to "anthropic", on the same terms as OpenRouter's branch:
    - completed: HTTP 200, the reply kept whole within the request contract (the adapter's usage and identity checks,
      prompt tokens within the bound: "contract-ok", no "contract-violation"), a recognised Messages reply
      (anthropic_view) with stop_reason "end_turn", the decision's model, settled and no error in the record;
    - length: the same with stop_reason "max_tokens" (the owner's decision: incomplete, never a success);
    - content_filtered: the same with stop_reason "refusal" (final, as a filtered OpenRouter reply; the raw stop_reason
      stays in the record);
    - unverified: the same complete reply from another model (or one reporting a provider);
    - unsettled: what would be completed, its bookkeeping failed;
    - rejected: an explicit Anthropic rejection (the record's "rejection");
    - None: anything else, as OpenRouter's branch for an unknown finish_reason: any other stop_reason (tool_use,
      pause_turn, stop_sequence, null or missing, an unknown string, a non-string), an unrecognised shape, a reply
      outside the contract, an error, any other status."""
    if not isinstance(r, dict) or _record_problem(r) or "refused" in r:
        return None, "the record is not a reply record", "-", "-", "-"
    rid = r.get("generation-id")
    rid = rid if isinstance(rid, str) and REQUEST_ID.fullmatch(rid) else "-"
    micro = r.get("cost-micro")
    cost = (str(micro) if r.get("cost-known") is True and type(micro) is int and 0 <= micro < 10 ** COST_DIGITS
            else "-")
    status, resp, rej = r.get("status"), r.get("response"), r.get("rejection")
    if status != 200:
        if (resp is None and isinstance(rej, dict) and rej.get("status") == status
                and str(status) in REJECTION_STATUSES):
            etype = rej.get("error-type")
            return ("rejected", f"an explicit provider rejection (HTTP {status}"
                    + (f", {etype}" if isinstance(etype, str) else "") + ")", str(status), "-", "-")
        return None, f"HTTP {status}: not an explicit provider rejection with its whole error body", "-", "-", "-"
    if not isinstance(resp, dict):
        return None, f"no complete reply was kept ({r.get('error') or 'none recorded'})", "-", "-", "-"
    view = anthropic_view(resp)
    stop = view[0] if view is not None else None
    if view is None or type(stop) is not str or stop not in ANTHROPIC_STOPS:
        return (None, f"not a recognised completion (stop_reason {str(stop)[:40]!r}, or not an Anthropic message of "
                "text blocks)", "-", "-", "-")
    if r.get("contract-ok") is not True or r.get("contract-violation") is not None:
        return None, "a reply outside the request contract (its usage or bound is not what was reserved)", "-", "-", "-"
    if not _anthropic_identity(r, dec):
        return "unverified", "a complete reply from another model", "200", rid, "-"
    if not bookkeeping_ok(r):
        cost = "-"
    if r.get("settled") is True and r.get("error"):  # chat() notes an error beside a whole reply only when settling failed
        return None, "a settled reply whose record notes an error", "-", "-", "-"
    cls = ANTHROPIC_STOPS[stop]
    if cls == "content_filtered":
        return cls, "a complete reply the model refused (stop_reason refusal; final)", "200", rid, cost
    if cls == "length":
        return cls, "a valid completion cut at max_tokens (stop_reason max_tokens)", "200", rid, cost
    if not bookkeeping_ok(r):
        return ("unsettled", "a complete, verified reply whose local settlement or record failed (its cost unknown)",
                "200", rid, "-")
    return "completed", "a complete, verified reply", "200", rid, cost


def _close_consumed(consumed) -> bool:
    """Close the authorization this child consumed (child_verify's identity) for good, before any request (see Job
    identity): True when the "closed" outcome is recorded; False (the task id stays blocked) when it cannot be. Never a
    new read of auth.json, which may since name another dispatch's authorization (#185's F1 on e7a606e, in real
    mode)."""
    with contextlib.suppress(OSError):
        return _record_outcome(consumed.ledger, consumed.generation, consumed.nonce, consumed.decision,
                               consumed.auth_sha, "closed", consumed_here=True,
                               real=getattr(consumed, "real", False))  # #185's tests build a mock identity without it
    return False


def _report_refusal(priv: Path, why: str, consumed) -> None:
    """Tell the parent why the child refused: the supervisor passes on neither its exit code nor its output.
    Written only into a verified private directory, never over an existing file, and never as response.json:
    a concurrent child refused on the same authorization must not take the sending child's response file."""
    if _private_dir_problem(priv):
        return
    try:
        if len(why) > REFUSAL_REASON_MAX:  # the parent reads the record back within REFUSAL_MAX_BYTES
            why = why[:REFUSAL_REASON_MAX] + " [truncated]"
        # it names the authorization it is about (GPT on 8a8320f, F1: a note's meaning came only from where it sat)
        _write_private(priv / REFUSAL_FILE, json.dumps({"refused-in-child": why, "nonce": consumed.nonce,
                                                        "authorization-sha256": consumed.auth_sha}).encode("utf-8"))
    except OSError:
        pass


def _child_refusal(priv: Path, issued):
    """The child's refusal, only when no child sent (there is no response.json): (reason, bound), or None. bound: the
    note names this authorization (its nonce and digest, as issued), so it comes from the child that consumed it and
    refused before sending. A note naming another authorization is not this dispatch's and is ignored; one that cannot
    be read is reported, unbound (GPT on 8a8320f, F1: a note's meaning came only from where it sat)."""
    if (priv / "response.json").exists():
        return None
    if not os.path.lexists(priv / REFUSAL_FILE):
        return None
    try:
        r = json.loads(_read_private(priv / REFUSAL_FILE, REFUSAL_MAX_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError) as exc:  # a refusal record that cannot be read is still reported
        return f"its refusal record is unreadable: {exc}", False
    if not isinstance(r, dict) or (r.get("nonce"), r.get("authorization-sha256")) != (issued.nonce, issued.auth_sha):
        return None
    why = r.get("refused-in-child")
    return (why, True) if isinstance(why, str) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # never follow a redirect: the next hop would bypass loopback_problem()


def send_child(argv) -> int:
    if len(argv) != 2 or argv[0] != "--send-child":
        print("REFUSED in child: the child accepts exactly --send-child <auth.json> from a dispatching parent", file=sys.stderr)
        return REFUSED
    auth_path = Path(argv[1])
    started = time.monotonic()  # the chat deadline runs from here, preparation included (GPT round 14, F2)
    # child_verify() runs verify(child=True): Gates 1-5 again at the real time, same profile required, immediately
    # before the send (gates.md binding item 3), so time spent after the parent's check cannot carry a passed deadline
    # or an expired fingerprint through
    args, brief, dec, body, price, why, consumed = child_verify(auth_path)
    if why:
        closed = False
        if consumed is not None:  # a child that did not consume this authorization cannot speak for the one that did
            # the authorization it consumed, as consumed: never a new read of auth.json, which may since name another
            # dispatch (GPT on e7a606e, F1 and F2)
            closed = _close_consumed(consumed)  # unclosed: the task id stays blocked
            _report_refusal(auth_path.parent, why, consumed)  # first: the diagnostic below is best effort
        with contextlib.suppress(OSError, ValueError):  # a stderr that fails or is closed must not lose the record
            print(shown(f"REFUSED in child: {why}; nothing sent"), file=sys.stderr)
        return CLOSED_BEFORE_SEND if closed else REFUSED
    response = auth_path.parent / "response.json"
    if args.real_openrouter:
        provider = bound_provider(dec)
        try:
            OR = transport_for(provider)  # the decision's provider's transport, loaded and checked by child_verify
        except OSError:
            OR = None
        if OR is None:  # cannot happen after child_verify; fail closed, before any request
            closed = _close_consumed(consumed)
            _report_refusal(auth_path.parent, f"no usable transport for provider {provider!r}", consumed)
            return CLOSED_BEFORE_SEND if closed else REFUSED
        extra = {}
        if provider == "anthropic":
            # the billing qualification the parent planned with, and the state root of this dispatcher's openrouter.py
            # instance, so the Anthropic ledger is checked where the parent bound it
            extra = {"qualification_path": args.anthropic_qualification,
                     "beside": _load("grok_openrouter", "openrouter.py").state_dir()}

        def recheck():
            """The time-sensitive checks again, after chat()'s blocking steps and just before the send: Gates 1-5
            at the real time, the same decision, and the authorization's lifetime (GPT review round 14, F2)."""
            _, d, why = verify(args, child=True)
            if why:
                return why
            if d["decision-sha256"] != dec["decision-sha256"]:
                return "decision differs from the authorized one"
            # the consumed authorization's lifetime, as child_verify read it: never a new read of auth.json (#185's
            # F1 on e7a606e, in real mode)
            age = datetime.datetime.now(datetime.timezone.utc).timestamp() - float(consumed.created_at)
            if not (0 <= age <= min(float(consumed.ttl_s), AUTH_TTL_S)):
                return "authorization expired"
            return None
        try:
            r = OR.chat(body, price, ledger=args.spend_ledger, request_log=args.request_log, kind="dispatch",
                        label=dec["task-id"], stop_at=args.policy_doc["allowances"]["stop-at-usd"],
                        deadline_at=started + OR.CHAT_TIMEOUT_S, recheck=recheck, policy=args.policy_doc, **extra)
        except OR.RecheckRefused as exc:
            # a gate, the decision, the authorization's lifetime or the deadline failed after chat()'s waits: the same
            # child refusal as at child_verify, not a budget refusal (GPT round 15, N6). Nothing was sent: the
            # authorization is closed for good (#185's job identity), and the refusal reported
            closed = _close_consumed(consumed)
            _report_refusal(auth_path.parent, str(exc), consumed)
            with contextlib.suppress(OSError, ValueError):
                print(shown(f"REFUSED in child: {exc}"), file=sys.stderr)
            return CLOSED_BEFORE_SEND if closed else REFUSED
        except OR.BudgetError as exc:
            # refused before anything was reserved or sent: recorded for the parent, then closed for good
            try:
                _write_private(response, json.dumps({"refused": str(exc)}).encode())
            except OSError:
                pass
            return CLOSED_BEFORE_SEND if _close_consumed(consumed) else REFUSED
        # the evidence first, flushed with its directory, then its completion signal (the record's sha256), flushed
        # again: the parent records the outcome only from a signalled record (#185's job identity, EVIDENCE_FILE)
        record = _real_record_bytes(r)
        try:
            _write_private(response, record)
            _sync_dir(response.parent)
            _write_private(response.parent / EVIDENCE_FILE, json.dumps(_record_signal(record, consumed)).encode("utf-8"))
            _sync_dir(response.parent)
        except OSError:
            pass  # the completion point below decides, as it does for the parent
        # one completion point for the child and the parent, as in mock mode (#185 at ee48513, GPT on bd4bff0, F4): the
        # signal is there and matches the record, both decoded strictly; a failure after that point does not undo it,
        # and a failure before it, or a torn or ambiguous signal, never reaches it
        try:
            _, rec = _published_record(response.parent, consumed)
            if _record_problem(rec):
                return SEND_UNRESOLVED
            cls, _, status, _, _ = classify_real(rec, dec)
        except (OSError, ValueError, TypeError, RecursionError):
            return SEND_UNRESOLVED
        return child_exit(cls, status, repairable=bookkeeping_ok(rec))
    req = urllib.request.Request(args.base_url.rstrip("/") + "/v1/chat/completions", data=_canon(body),
                                 headers={"Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # never via a proxy
    meta = {"status": None, "content-length": None, "content-lengths": [], "transfer-encoding": [], "received": 0,
            "error": None}
    data = b""
    try:
        try:
            resp = opener.open(req, timeout=10)
        except urllib.error.HTTPError as exc:  # another status: its body is evidence too, never a known outcome
            resp = exc
        with resp:
            meta["status"], meta["content-length"] = resp.status, resp.headers.get("Content-Length")
            # every length and framing field, not one of them (GPT on bd4bff0, F7)
            meta["content-lengths"] = list(resp.headers.get_all("Content-Length") or [])
            meta["transfer-encoding"] = list(resp.headers.get_all("Transfer-Encoding") or [])
            data = resp.read(RESPONSE_MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:  # a lost connection, a timeout, a body cut short
        meta["error"] = f"{type(exc).__name__}: {exc}"[:REFUSAL_REASON_MAX]
    meta["received"], meta["sha256"] = len(data), _sha(data)
    cls, _ = classify(meta, data, dec["profile-model"])
    try:  # the evidence first, flushed with its directory, then its completion signal (Job identity, EVIDENCE_FILE)
        meta_bytes = json.dumps(meta).encode("utf-8")
        _write_private(auth_path.parent / "response.json", data)
        _write_private(auth_path.parent / META_FILE, meta_bytes)
        _sync_dir(auth_path.parent)
        _write_private(auth_path.parent / EVIDENCE_FILE, json.dumps(_evidence_signal(data, meta_bytes, consumed))
                       .encode("utf-8"))
        _sync_dir(auth_path.parent)
    except OSError:
        pass  # the completion point below decides, as it does for the parent
    # one completion point for the child and the parent (GPT on bd4bff0, F4): the completion signal is there and matches
    # both files, which were flushed with their directory before it was written; a failure after that point (the
    # signal's own flush, the final directory flush) does not undo it, and a failure before it, or a torn signal, never
    # reaches it. The exit follows the same evidence and classification the parent records.
    try:
        data, meta = _published_evidence(auth_path.parent, consumed)
        cls, _ = classify(meta, data)
    except (OSError, ValueError, TypeError, RecursionError):
        return SEND_UNRESOLVED
    return child_exit(cls)


def _real_record_bytes(r: dict) -> bytes:
    """The child's real-mode record, within REAL_RECORD_MAX_BYTES: a record that would be larger keeps every field
    but the reply, which is dropped whole (never cut) and named in the error, so the parent reports the settled call
    as not a success instead of reading an unbounded file (the coordinator on 49553a3)."""
    data = json.dumps(r).encode()
    if len(data) <= REAL_RECORD_MAX_BYTES:
        return data
    note = f"the reply was too large to record ({len(data)} bytes over the {REAL_RECORD_MAX_BYTES}-byte bound)"
    return json.dumps({**r, "response": None, "error": f"{r['error']}; {note}" if r.get("error") else note}).encode()


def _console_safe() -> None:
    """As route.py main(): a console that cannot encode a character (cp1252) gets its escape, never an error."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Dispatch one bound decision to a loopback MOCK endpoint (default) or, with "
                                             "--real-openrouter, to OpenRouter or Anthropic's API.")
    add = ap.add_argument
    add("--brief", type=Path, required=True)
    add("--policy", type=Path, required=True)
    add("--decision", type=Path, required=True)
    add("--base-url", required=True, help="http://127.0.0.1:<port> of hosts/grok/mock_xai.py (no default)")
    add("--ledger", type=Path,
        help="used decision hashes, one per line (required for the mock; real mode uses this user's one "
             "replay ledger, and a given path must be that file)")
    add("--state-dir", type=Path, required=True, help="watchdog state and the private hand-off directories")
    add("--timeout", type=int, default=None,
        help=f"watchdog seconds (default {MOCK_TIMEOUT_S} for the mock; real mode defaults to, and needs at least, "
             "openrouter.CHAT_TIMEOUT_S + 30)")
    add("--real-openrouter", "--real", dest="real_openrouter", action="store_true",
        help="REAL mode: one paid call, to OpenRouter (provider xai) or straight to Anthropic's API (provider "
             "anthropic), as the decision's profile is bound (off by default; see the module doc)")
    add("--spend-ledger", type=Path,
        help="real mode: this user's one spend ledger for the decided provider's account (the default; a given path "
             "must be that file)")
    add("--request-log", type=Path,
        help="real mode: redacted request log (JSON lines; default requests.jsonl beside the spend ledger)")
    add("--anthropic-qualification", type=Path, default=None,
        help="real mode, Claude profiles: the host-reviewed billing qualification record (default "
             "tools/live_billing_qualification.json, which is unqualified and refuses)")
    return ap


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    _console_safe()
    if argv[:1] == ["--send-child"]:
        return send_child(argv)
    ap = _parser()
    args = ap.parse_args(argv)
    if args.timeout is None and not args.real_openrouter:
        args.timeout = MOCK_TIMEOUT_S
    # an earlier success's files go before any check can refuse this attempt. They are hygiene, not the guarantee:
    # apply_files.py applies a reply only under the decision its binding names (GPT review of ee8183b)
    clear_problem = _clear_content(args.state_dir) if args.real_openrouter else None
    if clear_problem:
        print(shown(f"REFUSED: {clear_problem}"))
        print("No request sent; no process started.")
        return REFUSED

    planned = False
    try:
        brief = dec = None
        if args.timeout is None:  # real mode's default, inside the refusal path: loading the transport can fail (an
            # OSError, refused below), never a traceback (GPT round 24, F3)
            args.timeout = _load("grok_openrouter", "openrouter.py").CHAT_TIMEOUT_S + 30
        why = real_timeout_problem(args) if args.real_openrouter else None
        if why is None:
            brief, dec, why = verify(args)
        body = price = None
        if why is None and args.real_openrouter:  # before real_plan's live price fetch (break test of 60e2917, R2)
            why = _pair_mode_preflight(args.ledger, real=True)
        if why is None and args.real_openrouter:
            planned = True  # the live prices may be fetched from here on (GPT round 30 on #187, P3 1)
            body, price, why = real_plan(args, brief, dec)
        elif why is None:
            try:  # before the reservation, as real_plan: a refused source never burns the decision (break test, H4)
                body = payload_for(brief, dec)
            except ValueError as exc:  # a secret-shaped or non-UTF-8 source
                why = str(exc)
        if why is None:
            why = supervisor_problem(args.state_dir, dec["task-id"], args.timeout, ledger=args.ledger)
        if why is None and args.real_openrouter:  # real mode's own files too (the coordinator on the merge of 26570ad)
            why = real_supervisor_problem(args)
        generation = None
        if why is None:
            # real=True in real mode only: mock mode calls it as #185 did (its tests wrap _reserve with three arguments)
            generation = (_reserve(args.ledger, dec["decision-sha256"], dec["task-id"], real=True)
                          if args.real_openrouter else _reserve(args.ledger, dec["decision-sha256"], dec["task-id"]))
            if generation is None:
                why = f"decision {dec['decision-sha256']} was already used (replay refused)"
        if why is None:  # after the reservation: a failure here refuses and the hash stays used
            route = _load("grok_route", "route.py")
            # the body and price planned before the reservation (real or mock), under the pair's generation
            issued = issue(args, dec, body, price, generation=generation)
    except OSError as exc:
        why = f"{type(exc).__name__}: {exc}"
    if why is not None:
        print(shown(f"REFUSED: {why}"))
        # what holds: after real_plan the live prices may have been fetched (a pair that became the other mode after
        # the preflight, or any later refusal), so only the chat request is known unsent (GPT round 30, P3 1)
        print("No chat request sent (the live prices may have been fetched); no process started." if planned
              else "No request sent; no process started.")
        return REFUSED

    br = _load("grok_brief_route", "brief_route.py")
    named = [br.source_label(s, n) for n, s in enumerate(brief["sources"], 1) if br.names_no_file(s)]
    if named:
        print(shown(f"Sources that name no file, so the model does not get them: {'; '.join(named)}"))
    if not args.real_openrouter:
        mode = "MOCK only"
    elif bound_provider(dec) == "anthropic":
        mode = f"REAL, model {dec['profile-model']}, Anthropic's API directly (no OpenRouter hop); {args.plan_note}"
    else:
        mode = f"REAL, model {dec['profile-model']}, provider xAI only; {args.plan_note}"
    print(shown(f"Dispatching decision {dec['decision-sha256']} for {dec['task-id']} to {args.base_url} ({mode})"),
          flush=True)
    rc = route.supervise([sys.executable, str(Path(__file__).resolve()), "--send-child", str(issued.auth)],
                         f"grok-dispatch-{dec['task-id']}", args.state_dir / WATCHDOG_STATE, args.timeout,
                         repair_exit_codes=(CLOSED_BEFORE_SEND, RESPONSE_UNVERIFIED))
    return _complete(args, dec, issued, rc)


def _evidence_signal(data: bytes, meta_bytes: bytes, identity) -> dict:
    """The completion signal: both response files' sha256 and the authorization they answer (its nonce and digest), so
    another dispatch's genuine publication never verifies here (GPT on 8a8320f, F1)."""
    return {"response-sha256": _sha(data), "meta-sha256": _sha(meta_bytes), "nonce": identity.nonce,
            "authorization-sha256": identity.auth_sha}


def _published_evidence(priv: Path, identity):
    """(response bytes, metadata) when the child's evidence reached the completion point, else a ValueError or OSError:
    response.json and response-meta.json, and the completion signal holding both files' sha256 and naming identity,
    the authorization the reader holds (the child's consumed one, the parent's issued one; EVIDENCE_FILE). The one
    check the child (its exit) and the parent (the outcome record) both apply (GPT on bd4bff0, F4); a torn or missing
    signal, or one for another authorization, fails it."""
    data = _read_private(priv / "response.json", RESPONSE_MAX_BYTES + 1)
    meta_bytes = _read_private(priv / META_FILE, 64 * 1024)
    if not os.path.lexists(priv / EVIDENCE_FILE):
        raise ValueError("the child did not finish publishing it (no completion signal)")
    signal = _strict_json(_read_private(priv / EVIDENCE_FILE, 64 * 1024).decode("utf-8"))
    if signal != _evidence_signal(data, meta_bytes, identity):
        raise ValueError("the response files do not match the child's completion signal for this authorization")
    meta = _strict_json(meta_bytes.decode("utf-8"))
    if not isinstance(meta, dict) or meta.get("sha256") != _sha(data):
        raise ValueError("the response does not match its metadata")
    return data, meta


def _record_signal(raw: bytes, identity) -> dict:
    """Real mode's completion signal: the record's sha256 and the authorization it answers (its nonce and digest), as
    #185's _evidence_signal binds mock mode's (GPT on 8a8320f, F1): another dispatch's genuine record never verifies
    here."""
    return {"response-sha256": _sha(raw), "nonce": identity.nonce, "authorization-sha256": identity.auth_sha}


def _published_record(priv: Path, identity):
    """(record bytes, record) when the real child's record reached its completion point for identity, else a
    ValueError or OSError: response.json, and the completion signal holding its sha256 and naming identity, the
    authorization the reader holds (the child's consumed one, the parent's issued one; EVIDENCE_FILE), both decoded
    strictly. Real mode's _published_evidence(): the one check the child (its exit) and the parent (the outcome record)
    both apply (#185's F4 and, on 8a8320f, F1, in #187's real mode)."""
    raw = _read_private(priv / "response.json", REAL_RECORD_MAX_BYTES)
    if not os.path.lexists(priv / EVIDENCE_FILE):
        raise ValueError("the child did not finish publishing its record (no completion signal)")
    signal = _strict_json(_read_private(priv / EVIDENCE_FILE, 64 * 1024).decode("utf-8"))
    if signal != _record_signal(raw, identity):
        raise ValueError("the record does not match the child's completion signal for this authorization")
    r = _strict_json(raw.decode("utf-8"))
    if not isinstance(r, dict):
        raise ValueError("the record is not a JSON object")
    return raw, r


def _changed_since_issue(issued):
    """Why the hand-off's auth.json is no longer the authorization issued (removed, unreadable or other bytes), or None.
    The parent uses this only to notice a change: every ledger lookup and write uses the identity issued."""
    try:
        if _sha(_read_private(issued.auth, 64 * 1024)) == issued.auth_sha:
            return None
        return "its bytes are not the ones issued"
    except (OSError, ValueError) as exc:
        return f"it cannot be read: {exc}"


def _report_changed(rc: int, task: str, issued, why: str) -> int:
    """The report when the hand-off's auth.json changed after issuance (GPT on 8a8320f, F2): the ledger is read, under
    both locks, for the identity issued, and nothing is written. A committed closure is reported as such, with the
    child's refusal reason when it closed it; anything else stays as the ledger has it, fail-closed (q57)."""
    st = _ledger_state(issued.ledger, issued.generation, issued.nonce, task)
    note = (f"its authorization file changed after issuance ({why}); the ledger was read for the authorization issued, "
            "and nothing was written")
    if st is None:
        print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown (the authorization could not be read as "
                    f"issued: {why}), and the ledger cannot be read again: whether task {task} is resolved is not "
                    "known; check the ledger before any retry (see hosts/grok/README.md)"))
        return rc or SEND_UNRESOLVED
    if st.committed and st.cls == "closed" and st.consumed:
        refusal = _child_refusal(issued.auth.parent, issued)
        print(shown("REFUSED in the sending child, immediately before the send: "
                    + (refusal[0] if refusal is not None else "(it left no refusal note)")))
        print(shown(f"No request sent: the ledger records the authorization closed by the child that used it ({note})."))
        return REFUSED
    if st.committed:
        how = " (closed: no child used the authorization, no request sent)" if st.cls == "closed" else ""
        admission = ("passes the ledger's job checks for a fresh decision (its reservation still checks the rest)"
                     if st.blocked is None else f"is not admitted again: {st.blocked}")
        print(shown(f"Supervised send failed: rc={rc}; the ledger records this dispatch as {st.cls}{how} ({note}); "
                    f"task {task} {admission}"))
        return rc or SEND_UNRESOLVED
    # no committed outcome: none at all, or one written without its commit marker (its flush failed, so it is not
    # known to be durable and resolves nothing; GPT on 5a92f77, F3)
    held = ("the ledger holds no outcome for it" if st.cls is None else
            f"the ledger holds a {st.cls} outcome without its commit marker for it (its flush failed or was "
            "interrupted, so it is not known to be durable and resolves nothing)")
    print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown (the authorization could not be read as "
                f"issued: {why}): {held}, and nothing was written from the changed file; task {task} stays "
                "unresolved in this ledger pair" + (f": {st.blocked}" if st.blocked else "")
                + "; check the ledger before any retry (see hosts/grok/README.md)"))
    return rc or SEND_UNRESOLVED


def _complete(args, dec: dict, issued, rc: int) -> int:
    """After the supervised child: record the dispatch's terminal outcome when the evidence shows one, and report it
    (see Job identity and resolution). An authorization no child consumed is closed for good (nothing was or can be
    sent). Otherwise the child's response artifact is read back, checked against its metadata and classified as the
    child classified it; only a terminal class is recorded, under both locks. Anything else leaves the dispatch
    unresolved, and it is reported as an unknown outcome, never as nothing sent."""
    task, h = dec["task-id"], issued.decision
    # the identity issued, never read back from auth.json (GPT on 8a8320f, F2; on 2a5f51f, 2): the file is only
    # compared with it, and a change makes this a read-only report of what the ledger holds
    ledger, generation, nonce, auth_sha, auth = (issued.ledger, issued.generation, issued.nonce,
                                                 issued.auth_sha, issued.auth)
    changed = _changed_since_issue(issued)
    if changed is not None:
        return _report_changed(rc, task, issued, changed)
    try:
        closed = _record_outcome(ledger, generation, nonce, h, auth_sha, "closed", real=args.real_openrouter)
    except OSError as exc:
        # the closure failed partway (a write, a flush or the lock release): report what the ledger now holds, from
        # the same snapshot as the response path (GPT on ee48513, F1)
        st = _ledger_state(ledger, generation, nonce, task)
        report = _recorded_report(rc, task, "the authorization's closure", exc, st)
        if report is None:
            report = (f"Supervised send failed: rc={rc}; the authorization could not be closed ({exc}): "
                      + ("no child used it, so no request was sent" if not st.consumed else
                         "a child used it: its request may have reached the endpoint (the outcome is unknown)")
                      + f"; task {task} stays unresolved in this ledger pair"
                      + (f": {st.blocked}" if st.blocked else " (see hosts/grok/README.md)"))
        print(shown(report))
        return rc or SEND_UNRESOLVED
    refusal = _child_refusal(auth.parent, issued)
    if refusal is not None and (refusal[1] or closed):
        # "No request sent" rests on the note naming this authorization, or on the committed closure
        print(shown(f"REFUSED in the sending child, immediately before the send: {refusal[0]}"))
        print("No request sent (the decision hash stays recorded as used)." + (
            "" if closed else f" The authorization could not be closed, so task {task} stays unresolved in this "
                              "ledger pair."))
        return REFUSED
    if args.real_openrouter and (closed is False or os.path.lexists(auth.parent / "response.json")):
        # a consuming child left a record (a reply, or a budget refusal it closed), or none: report_real records the
        # outcome its record shows (#187), or reports an unknown one
        return report_real(args, rc, auth.parent / "response.json", dec, outcome=(generation, nonce, h, auth_sha))
    if closed:
        # a closure is committed only before any request: by the parent for an unconsumed authorization, or by the
        # consuming child when it refused before sending. The consumption tells them apart, also when that child
        # stopped before its refusal note (GPT on bd4bff0, F10)
        held = _ledger_state(ledger, generation, nonce, task)
        if held is not None and held.consumed:
            print(f"Supervised send failed: rc={rc}; the child that used the authorization closed it before sending "
                  "(it left no refusal note): no request sent")
        elif held is not None:
            print(f"Supervised send failed: rc={rc}; no child used the authorization, now closed: no request sent")
        else:
            print(f"Supervised send failed: rc={rc}; the authorization is closed, so no request was sent, but the "
                  "ledger cannot be read again to say which process closed it")
        return rc or SEND_UNRESOLVED
    try:
        data, meta = _published_evidence(auth.parent, issued)
        cls, why = classify(meta, data, dec["profile-model"])
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        cls, why = None, f"no readable response artifact ({exc})"
    if cls is not None:
        try:
            if not _record_outcome(ledger, generation, nonce, h, auth_sha, cls, "200", _sha(data),
                                   str(len(data))):
                cls, why = None, "the ledger holds another outcome for this authorization"
        except OSError as exc:
            # a write, flush or lock release failed partway: say what the ledger now holds and what its job checks
            # say, from one snapshot read again under its locks (GPT on bd4bff0, F6; on ee48513, F2)
            report = _recorded_report(rc, task, "its outcome", exc, _ledger_state(ledger, generation, nonce, task))
            if report is not None:
                print(shown(report))
                return rc or SEND_UNRESOLVED
            cls, why = None, f"its outcome could not be recorded ({exc})"
    if cls is None:
        print(shown(f"Supervised send failed: rc={rc}; the outcome is unknown ({why}): the request may have reached "
                    f"the endpoint. Task {task} stays unresolved in this ledger pair: no retry or repair is admitted "
                    "until its outcome is resolved (see hosts/grok/README.md)"))
        return rc or SEND_UNRESOLVED
    reply = _strict_json(data.decode("utf-8"))  # as classify() read it
    content = reply["choices"][0]["message"]["content"]
    if cls != "completed":
        # a terminal outcome that is not a success (#187: never shown as the MOCK response): unverified or cut short
        print(shown(f"NOT a successful dispatch: {why}; outcome {cls!r} recorded, the task released "
                    f"(content {len(content)} characters, never applied)"))
        return 4
    print(f"Response (MOCK): {shown(content)}")
    return 0

def _replace_private(out: Path, data: bytes) -> None:
    """A new private file renamed over the name: never written through a symlink or hard link (break test of 4addb7d)."""
    tmp = out.with_name(f".{out.name}.{secrets.token_hex(8)}")
    _write_private(tmp, data)
    try:
        os.replace(tmp, out)
    except OSError:
        os.unlink(tmp)
        raise


def _publish_bundle(priv: Path, dec: dict, data: bytes):
    """Publish a verified reply as an immutable bundle in its attempt's private directory: reply.txt and
    reply.txt.binding.json (decision hash, attempt nonce, brief hash, and the digest of exactly these bytes). Nothing
    is bound under a shared name, so concurrent reports cannot cross (GPT review of 7d7e519, P1).

    Both files are first written and synced under new private temporary names, then given their final names with
    link(), which never replaces an existing name, the binding last: a reader that finds the binding finds both files
    durable (GPT review of 11f931c, P1). Only names this call created are ever removed: a bundle already published
    for the attempt is left as it is, and this call fails (P2). Returns (reply path, None), or (None, why)."""
    reply, binding = priv / BUNDLE_REPLY, priv / (BUNDLE_REPLY + BINDING_SUFFIX)
    prob = _private_dir_problem(priv)
    if prob:
        return None, prob
    if os.path.lexists(reply) or os.path.lexists(binding):
        return None, "a bundle is already published for this attempt"
    doc = {"schema": BINDING_SCHEMA, "decision-sha256": dec["decision-sha256"],
           "attempt": priv.name.removeprefix("dispatch-"), "brief-sha256": dec.get("brief-sha256"),
           "content-sha256": hashlib.sha256(data).hexdigest()}
    import fcntl
    try:  # a lock that cannot be opened or taken is a publication failure like any other (GPT review of 9d61661, P2)
        lock_fd = os.open(priv / PUBLISH_LOCK, os.O_RDWR | os.O_CREAT | O_NOFOLLOW, 0o600)
    except OSError as exc:
        return None, f"{PUBLISH_LOCK} cannot be opened ({exc.strerror or exc})"
    try:
        # held from the first staged byte until the bundle is committed or withdrawn: apply_files.py takes this lock
        # shared and refuses while it is held, so no reader sees a publication that is unfinished or later rolled back
        # (GPT review of 10e5671, P1). The lock file is never removed or replaced. A publisher that dies releases it
        # when every descriptor of it is closed (a forked child holding one delays that); what it left is applicable
        # only if committed, see _publish_locked().
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        except OSError as exc:
            return None, f"{PUBLISH_LOCK} cannot be taken ({exc.strerror or exc})"
        return _publish_locked(priv, reply, binding, doc, data)
    finally:
        try:
            os.close(lock_fd)
        except OSError as exc:  # the outcome stands: a committed bundle stays committed, a failure keeps its exit-9
            # report naming the retained response (GPT review of a8fffac, P2); the close error is only a note
            _note(f"note: closing {priv / PUBLISH_LOCK} failed ({exc.strerror or exc})")


def _note(text: str) -> None:
    """A diagnostic that can never replace an outcome: one unbuffered write to fd 2, its failure ignored. Nothing is
    left buffered to fail again at interpreter shutdown, which would change the exit status (GPT review of 4f4a10d)."""
    try:
        os.write(2, (shown(text) + "\n").encode("utf-8", "backslashreplace"))
    except Exception:  # noqa: BLE001 - stderr closed, full, or anything else: the note is best effort
        pass


def _publish_locked(priv: Path, reply: Path, binding: Path, doc: dict, data: bytes):
    """Stage, link and sync the bundle; commit it by removing the reply's staged name last (GPT review of 9d61661, P1).

    Until that final unlink the reply has a second name, which apply_files.py refuses (it applies a single-linked
    reply only): a failure, a failed rollback or the publisher's death at any earlier point leaves nothing applicable,
    with no further filesystem change needed to keep it so. That unlink is the commit; nothing after it can turn the
    publication into a failure (a later directory sync is best effort: if the unlink were lost in a crash, the second
    name would come back and the bundle would be refused, never wrongly applied)."""
    created, staged = [], []  # names this call created: the only ones it may remove
    try:
        for final, blob in ((reply, data), (binding, json.dumps(doc, sort_keys=True).encode())):
            tmp = priv / f".{final.name}.{secrets.token_hex(8)}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600)
            created.append(tmp)
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            staged.append((tmp, final))
        for tmp, final in staged:  # reply first, then the binding
            os.link(tmp, final)
            created.append(final)
        reply_tmp, binding_tmp = staged[0][0], staged[1][0]
        os.unlink(binding_tmp)
        created.remove(binding_tmp)
        _fsync_dir(priv)  # both final names durable while the reply still has its staged second name
        os.unlink(reply_tmp)  # the commit: the reply now has one name
        created.remove(reply_tmp)
    except OSError as exc:
        why = f"{exc.strerror or exc}"
        if binding in created:  # withdraw the binding first; if it cannot be, leave everything else as it is
            try:
                binding.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc2:
                return None, (f"{why}; the bundle could not be withdrawn ({exc2.strerror or exc2}): {binding} and {reply} "
                              f"are left, and the reply keeps its staged second name, so apply_files.py refuses it")
            created.remove(binding)
        for path in reversed(created):
            with contextlib.suppress(OSError):
                path.unlink()
        return None, why
    with contextlib.suppress(OSError):  # after the commit: best effort, never a failure
        _fsync_dir(priv)
    return reply, None


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _content_file(out: Path, content: str):
    """Write reply content to a new private file renamed over out; out, or None when it could not be written (the
    content stays in the response record). A lone surrogate is replaced, never a crash (break test of bfc09fa)."""
    try:
        _replace_private(out, content.encode("utf-8", "replace"))
    except OSError as exc:
        print(shown(f"Response content not written ({exc.strerror or exc}); it is in the response file"))
        return None
    return out


CONTENT_FILES = ("response-content.txt", INCOMPLETE_CONTENT, "response-content.UNVERIFIED.txt")
BINDING_SUFFIX = ".binding.json"  # <reply>.binding.json: the decision, attempt, brief and digest of a success
BINDING_SCHEMA = "holdshort.grok.reply-binding.v2"
BUNDLE_REPLY = "reply.txt"  # in the attempt's private dispatch-<nonce>/ directory, beside the response record
PUBLISH_LOCK = "publish.lock"  # held exclusively while a bundle is published or withdrawn; apply_files.py takes it shared


def _clear_content(state_dir: Path):
    """Remove the reply content files: they belong to the last real dispatch only (break test of 3d215f8, H8). Run
    when a real dispatch starts, before its arguments are checked or anything can refuse it (GPT reviews of 2dcf97f
    and f99624a), and again in report_real(). unlink() removes a symlink itself, never its target, and never a
    directory (a directory is not content apply_files.py can read). Returns why a content file that is still there
    could not be removed, or None: the dispatch is then refused, and the message names the file."""
    stuck = []
    for name in (CONTENT_FILES[0] + BINDING_SUFFIX, *CONTENT_FILES):  # the binding first: never a binding without its file
        path = state_dir / name
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            if os.path.lexists(path) and not path.is_dir():
                stuck.append(f"{path} ({exc.strerror or exc})")
    if stuck:
        return (f"reply content from an earlier dispatch could not be removed: {'; '.join(stuck)}. It is not this "
                "dispatch's reply: do not apply it; remove it, or use another --state-dir")
    return None


def _num(v) -> bool:
    """A finite, non-negative number: json reads NaN and Infinity, and an int too large for a float overflows."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(v) and v >= 0
    except OverflowError:
        return False


def _int_or_none(v) -> bool:
    return v is None or (isinstance(v, int) and not isinstance(v, bool) and v >= 0)


def _str_or_none(v) -> bool:
    return v is None or isinstance(v, str)


RECORD_REQUIRED = {  # the fields report_real() indexes, of the type chat() writes
    "status": _int_or_none, "cost-usd": _num, "cost-source": lambda v: isinstance(v, str),
    "model-reported": _str_or_none, "provider-reported": _str_or_none, "prompt-tokens": _int_or_none,
    "completion-tokens": _int_or_none, "reasoning-tokens": _int_or_none,
    "settled": lambda v: isinstance(v, bool),  # chat() always writes it; absent is never taken as settled
}
RECORD_OPTIONAL = {  # read with .get(): absent is allowed (it never makes a success), a wrong type is not
    "identity-ok": lambda v: isinstance(v, bool), "error": _str_or_none, "worst-case-usd": _num,
    # #187's outcome fields (classify_real): absent is no rejection, no generation id, an unknown cost
    "cost-known": lambda v: isinstance(v, bool), "generation-id": _str_or_none,
    "rejection": lambda v: v is None or isinstance(v, dict),
}


def _record_problem(r: dict):
    """Why a real response record cannot be reported, or None: a budget refusal {"refused": <text>}, or a record with
    every field report_real() indexes, and every field it reads, of the type chat() writes (numbers finite)."""
    if "refused" in r:
        return None if isinstance(r["refused"], str) else "refused is not text"
    for key, ok in RECORD_REQUIRED.items():
        if key not in r:
            return f"{key} missing"
        if not ok(r[key]):
            return f"{key} has the wrong type"
    for key, ok in RECORD_OPTIONAL.items():
        if key in r and not ok(r[key]):
            return f"{key} has the wrong type"
    return None


def _unknown_outcome(dec: dict | None, why: str) -> None:
    task = dec.get("task-id") if isinstance(dec, dict) else None
    print(shown(f"The outcome is unknown ({why}): the request may have reached the endpoint. "
                + (f"Task {task} stays unresolved in this ledger pair: no retry or repair is admitted until its outcome "
                   "is resolved (see hosts/grok/README.md)" if task else "")))


def _not_durable(dec: dict | None, why: str, reported: bool) -> None:
    """Why a real dispatch is not reported as a success: its outcome is unknown, or (reported: why is
    _recorded_report's) recording it failed partway and the ledger, read again, says what it holds."""
    if reported:
        print(shown(why))
    else:
        _unknown_outcome(dec, why)


def report_real(args, rc: int, response: Path, dec: dict | None = None, outcome=None) -> int:
    """Report a real dispatch from the child's record. With outcome (generation, nonce, decision, auth sha256), the
    dispatch's terminal outcome is first recorded under the pair lock, from the persisted record and classify_real()
    (#185's job identity; #187 classifies provider replies), before anything is published; a record that shows no
    terminal outcome, or one that cannot be recorded, leaves the task unresolved and is reported as an unknown
    outcome."""
    # content files belong to the last real dispatch only: an earlier decision's response-content.txt must not sit
    # beside this one's failure, where apply_files.py would take it (break test of 3d215f8, H8)
    stuck = _clear_content(args.state_dir)  # already empty since the start of this dispatch; a new file is not ours
    if stuck:
        print(shown(stuck))
    try:
        # bounded, a private regular file only, never blocking: a record over the bound is no record, and the call it
        # describes stays as the spend ledger settled it (the coordinator on 49553a3)
        raw = _read_private(response, REAL_RECORD_MAX_BYTES)
        r = json.loads(raw.decode("utf-8"))
        if not isinstance(r, dict):
            raise ValueError("response file is not a JSON object")
    except (OSError, ValueError, RecursionError) as exc:  # RecursionError: nested too deep to decode
        print(f"Supervised real send failed: rc={rc}; no response ({type(exc).__name__}); see the spend ledger")
        if outcome is not None:
            _unknown_outcome(dec, "the child left no readable record")
        return NO_RECORD_RC
    prob = _record_problem(r)
    if not prob:
        try:  # as the child read it (#185's F2): a member named twice is a malformed record, never the last one
            _strict_json(raw.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            prob = str(exc)
    if prob:  # never a traceback after a paid call (GPT review of 2dcf97f, P2c)
        print(shown(f"Supervised real send failed: the response record is malformed ({prob}); see the spend ledger"))
        if outcome is not None:
            _unknown_outcome(dec, "the record is malformed")
        return NO_RECORD_RC
    if "refused" in r:
        print(shown(f"REFUSED in child (budget): {r['refused']}"))
        return BUDGET_RC
    unknown, reported, cls = None, False, None
    if outcome is not None:
        try:  # only a record at the child's completion point for this authorization is evidence (_published_record)
            # the identity issued (#185's issue() identity, carried by _complete), never read back from auth.json
            signalled, _ = _published_record(response.parent,
                                             types.SimpleNamespace(nonce=outcome[1], auth_sha=outcome[3]))
            if signalled != raw:
                raise ValueError("the record changed after it was read")
            cls, why, status, rid, cost = classify_real(r, dec)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            cls, why = None, f"no signalled record ({exc})"
        if cls is not None:
            generation, nonce, h, auth_sha = outcome
            try:
                if not _record_outcome(args.ledger, generation, nonce, h, auth_sha, cls, status, _sha(raw),
                                       str(len(raw)), request_id=rid, cost=cost, real=True):
                    unknown = "the ledger holds another outcome for this authorization"
            except OSError as exc:
                # what the ledger now holds and what its job checks say, from one snapshot read again under its
                # locks, never what it should hold: #185's _recorded_report (GPT on bd4bff0, F6; on ee48513, F2: a
                # committed outcome does not by itself admit the task, the repair allowance may be spent)
                task = dec.get("task-id") if isinstance(dec, dict) else None
                report = _recorded_report(rc, task, "its outcome", exc,
                                          _ledger_state(args.ledger, generation, nonce, task))
                reported, unknown = report is not None, report or f"its outcome could not be recorded ({exc})"
        else:
            unknown = why
    # the record is read as the provider the decision is bound to replies (bound_provider; classify_real's branch),
    # never by its shape: a reply in the other provider's shape is never a success nor INCOMPLETE
    provider = bound_provider(dec)
    claude = provider == "anthropic"
    settled = r["settled"]  # chat() keeps the reply when settling failed after the send (da52177); checked above
    if claude:
        resp = r.get("response")
        view = anthropic_view(resp)
        content = view[1] if view is not None else _anthropic_text(resp)  # any reply shape: the call is settled
        finish = view[0] if view is not None else None
        # an error in the record or in the reply, never a success nor INCOMPLETE (as below)
        errored = bool(r.get("error")) or (isinstance(resp, dict) and ("error" in resp or resp.get("type") == "error"))
        identity = _anthropic_identity(r, dec)
        in_contract = r.get("contract-ok") is True and r.get("contract-violation") is None
        cut = view is not None and finish == "max_tokens" and in_contract
        whole = view is not None and finish == "end_turn" and in_contract
        cut_note, success_finish, label = "stop_reason max_tokens", "end_turn", "Anthropic API"
    elif provider == "xai":
        content = _load("grok_openrouter", "openrouter.py").content_of(r.get("response"))
        content = content if isinstance(content, str) else ""  # any reply shape: the paid call is already settled
        finish = finish_reason(r.get("response"))
        # an error in the record, or an "error" object inside the reply itself, is never a success nor INCOMPLETE
        # (GPT review of 7d7e519)
        # an error object in the reply counts even when empty ({}), as it did in completion_problem() (GPT on 10e5671)
        # an error on a choice counts too (the coordinator on 5ae13ae)
        errored = bool(r.get("error")) or reply_error(r.get("response"))
        # the identity chat() checked, and the record's reported model and provider against this decision (GPT, 11f931c)
        identity = r.get("identity-ok") is True and (dec is None or (
            r["model-reported"] == dec.get("profile-model")
            and r["provider-reported"] == _load("grok_openrouter", "openrouter.py").EXPECTED_PROVIDER))
        cut = finish == "length" and choice_content(r.get("response")) is not None  # a cut-off reply still has text
        # a success needs the one choice to have finished with "stop": missing, null, non-string, unknown or several
        # choices is UNVERIFIED, never response-content.txt
        whole = success_content(r.get("response")) is not None
        cut_note, success_finish, label = "finish_reason length", SUCCESS_FINISH, "OpenRouter"
    else:  # no transport for this provider: nothing in the record can be a success (fail closed)
        content, finish, errored, identity, cut, whole = "", None, True, False, False, False
        cut_note, success_finish, label = "", SUCCESS_FINISH, f"provider {str(provider)[:40]!r}, no transport"
    if settled and not errored and r.get("status") == 200 and identity and cut:
        out = _content_file(args.state_dir / INCOMPLETE_CONTENT, content)
        print(shown(f"INCOMPLETE: the reply was cut off at max_tokens ({cut_note}); cost "
                    f"${r['cost-usd']:.6f} ({r['cost-source']}) settled; tokens {r['prompt-tokens']}+"
                    f"{r['completion-tokens']}; content {len(content)} chars -> {out} (never applied)"))
        if unknown is not None:
            _not_durable(dec, unknown, reported)
        return INCOMPLETE_RC
    # the record, not rc: one well-formed reply (OpenRouter: one choice, "stop", a message object, string content;
    # Anthropic: a message of text blocks, stop_reason end_turn, within the request contract), HTTP 200, the right
    # identity, and the call settled in the spend ledger
    ok = settled and not errored and r["status"] == 200 and identity and whole
    # never a success, nor a bundle apply_files.py could take, without the dispatch's durable outcome record: the task
    # stays blocked, and the reply stays in response.json for recovery by hand (#185's job identity)
    verified = ok
    ok = ok and unknown is None
    bundle = None
    if ok and dec is not None:
        bundle, why = _publish_bundle(response.parent, dec, content.encode("utf-8", "replace"))
        if why:  # never a success without a usable binding (GPT reviews of 7d7e519 and 849d164): its own code, 9
            print(shown(f"Supervised real send failed: the verified reply could not be published ({why}); the call is "
                        f"settled at ${r['cost-usd']:.6f} and the reply stays in {response}"))
            if unknown is not None:
                _not_durable(dec, unknown, reported)
            return PUBLISH_FAILED
    # a readable copy under the shared name; never bound, never applied (apply_files.py takes only the bundle)
    out = _content_file(args.state_dir / CONTENT_FILES[0 if ok else 2], content)
    named = (r["provider-reported"] or "not reported (the Anthropic API names none)") if claude else r["provider-reported"]
    print(shown(f"Response (REAL {label}): HTTP {r['status']}, model {r['model-reported']}, provider {named}, "
          f"identity {'ok' if r.get('identity-ok') else 'NOT the requested model/provider'}, tokens {r['prompt-tokens']}+"
          f"{r['completion-tokens']} (reasoning {r['reasoning-tokens']}), cost ${r['cost-usd']:.6f} ({r['cost-source']}); "
          f"content {len(content)} chars -> {out}"))
    if bundle is not None:
        print(shown(f"Apply with: apply_files.py --brief <brief> --decision <decision> --state-dir {args.state_dir} "
                    f"--attempt {bundle.parent.name.removeprefix('dispatch-')}"))
    if r.get("error"):
        print(shown(f"Error: {r['error']}"))
    if claude and r.get("contract-violation"):
        print(shown(f"Contract violation: {r['contract-violation']}"))
    if not ok:
        if verified:
            print("the reply is verified, but its outcome is not durably recorded: nothing is published")
        elif errored:
            print("the record or the reply carries an error")
        elif r.get("identity-ok") is True and not identity:
            print(shown(f"the reported model or provider is not this decision's ({r['model-reported']!r}, "
                        f"{r['provider-reported']!r})"))
        elif outcome is not None and cls == "content_filtered" and unknown is None:
            # final (the owner's decision of 2026-12-12), said only of a reply classify_real takes as content_filtered
            # whose outcome is durably recorded (GPT round 26 on #187, F4: the finish and identity alone were enough,
            # so an unrecognised or unrecorded reply was called final, then unknown)
            print(("the model refused the task (stop_reason refusal)" if claude else
                   "the reply was stopped by a content filter") + ": that outcome is final, and this task id is not "
                  "dispatched again (a deliberate retry needs a new task id)")
        elif claude and r.get("status") == 200 and r.get("identity-ok") is True and finish == "refusal":
            print("the model refused the task (stop_reason refusal): not a success")
        elif r.get("status") == 200 and r.get("identity-ok") is True and finish != success_finish:
            print(shown(f"stop_reason {repr(finish)[:200]} is not 'end_turn' (or the reply is not an Anthropic message of text "
                        "blocks)" if claude else
                        f"finish_reason {finish!r} is not 'stop' (or the reply does not have exactly one choice)"))
        elif r.get("status") == 200 and r.get("identity-ok") is True:
            print("the reply is outside the request contract" if claude else
                  "the reply's choice has no message object with string content")
        if not settled:
            print(shown(f"NOT an authorized successful dispatch; the call went out but was NOT settled: its reservation "
                        f"is kept at its worst case (${r.get('worst-case-usd', 0):.6f}); see the spend ledger."))
        else:
            # the ledger has settled the call (chat() settles every reply): say what it settled, and from what
            print(shown(f"NOT an authorized successful dispatch; the call is settled at ${r['cost-usd']:.6f} "
                        f"({r['cost-source']})."))
        if unknown is not None:
            _not_durable(dec, unknown, reported)
        return UNVERIFIED_RC
    if unknown is not None:  # a verified reply whose outcome could not be recorded: reported, the task stays blocked
        _not_durable(dec, unknown, reported)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        if sys.argv[1:2] == ["--send-child"]:   # the supervisor's: its parent says what is known
            raise
        with contextlib.suppress(OSError, ValueError):
            print("interrupted: no result is reported. Once \"Dispatching decision\" is printed the request may have been sent and paid "
                  "for, and the task id can stay blocked: see \"Recovering an unresolved dispatch\" in the README before you try again",
                  file=sys.stderr)
        raise SystemExit(128 + 2)   # as a shell reports a program that SIGINT ended
