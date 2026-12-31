#!/usr/bin/env python3
"""Run a frozen model comparison: dry run by default, live only with `--live`.

    python tools/comparison_runner.py run                 # dry run: mock contestant, no key read
    python tools/comparison_runner.py preflight           # what a live run would refuse, and why
    python tools/comparison_runner.py run --live          # live: per-provider key + qualified records
    python tools/comparison_runner.py run --live --smoke  # live smoke: the first cell of each profile only
    python tools/comparison_runner.py rescore --run-id <id>  # re-score the private raw files; no provider call
    python tools/comparison_runner.py render --cell-id manual-1 [--order shuffled]  # one prompt, for a manual arm

The schedule comes from the frozen manifest (tools/comparison_manifest.py). Each
cell is one fresh-context request: a single user message holding the cell header
and the order condition's packet body, with nothing from any earlier response.
Rules this runner enforces:

  * **every cell is recorded** - completed, truncated, failed, refused (no request
    left), interrupted or not-run (a run limit stopped the plan). Nothing is
    skipped silently;
  * **no selective retries, no feedback** - a cell is sent at most once. A cell
    whose start was journaled without an end (a crash, an interrupt) is recorded
    as interrupted on the next invocation and never sent again;
  * **live egress** needs `--live`, the provider's key in its environment
    variable, a qualified comparison authorization bound to the manifest digest
    (and for Anthropic and Gemini their adapters' own qualification records), a
    resolved model and a price row (local profiles carry no price);
  * **run limits** (calls, input/output tokens, dollars, wall time) are checked
    against a worst-case reservation before each call (input bounded by the
    prompt's UTF-8 byte count, output by the declared ceiling, dollars by the
    pinned price row, the input at the higher of its input and cache-write
    rates, since Arena may write the whole prompt to its cache); a call whose
    usage stays unknown keeps its reservation;
  * **cache writes** (Arena's `cache_write_tokens`) are a cell counter,
    `cache_write_input_tokens`, priced at the row's `cache_write_rate_per_mtok`
    (at the input rate when the row has none); the provider's own `usage.cost`
    is recorded as `provider_reported_cost_usd` for the report's reconciliation;
  * **a rejected key stops its provider**: an HTTP 401, 402 or 403 before any
    cell of that provider was answered (completed or truncated) records the
    provider's remaining cells `refused` (`provider-stopped`), unsent and with no
    reservation, for the rest of the run id, resumes included. Every
    transport exposes the HTTP status (Anthropic's from the adapter's refusal);
  * **a model-specific refusal stops its profile**: an HTTP 400, 404 or 422 (a bad
    or unsupported model id, a malformed request) or a 429 (a rate limit or an
    exhausted quota) before any cell of that profile
    was answered records the profile's remaining cells `refused`
    (`profile-stopped`), unsent and with no reservation, for the rest of the run
    id, resumes included;
  * **a router exhibit** (a manifest with `exhibit: "router-black-box"`): its
    `kind: "router"` profile goes through `arena_router_transport`; each call
    reserves the declared `per_call_ceiling_usd` and settles to the
    provider-reported `usage.cost` (basis `provider-reported`, unverifiable).
    Every sent router cell, whatever its status, is checked: a missing,
    malformed or zero-for-nonzero-tokens cost (`provider-cost-unknown`) keeps
    the ceiling, and a cost over the ceiling (`provider-cost-over-ceiling`) is
    kept as spend; either stops the profile;
  * **smoke** (`--smoke`): only the first scheduled cell of each resolved profile
    is sent; every other cell is recorded `not-run` (`smoke-only`), and the run
    header, `run.json` and the report say "smoke";
  * **authorization allowances** (a record's `max_calls`, `spend_allowance_usd`)
    span every run id: a per-authorization ledger in the private root is
    reserved before each send and settled after it under the reservation's own
    nonce (AuthorizationLedger); one process per run id holds the journal's lock;
  * **one usage_attribution record per sent call** (tools/usage_attribution.py):
    run id, cell id, requested and observed model, the packet digest, settings,
    the `utc+monotonic` clock over the `transport` boundary, and the counters
    the provider exposed (null otherwise);
  * **raw responses stay private**: they go to `<private-dir>/<run-id>/raw/`,
    outside every git work tree, judged on the resolved path and again before
    each raw write, and never written through a symlink (refused otherwise; default
    `~/.holdshort-private/model-comparison`, or `HOLDSHORT_PRIVATE_DIR`). The
    evidence directory receives only whitelisted metadata: `run.json`,
    `cells.jsonl`, `attribution.jsonl` and `report.md`.

Clock: `started_at` is the UTC wall clock read immediately before the transport
is called; the duration is the `time.monotonic()` difference across that call,
and `completed_at = started_at + duration`. The interval covers request
serialization, network transfer, provider queueing and generation and response
parsing; it excludes prompt rendering, scoring and file writes. It is not a
provider-side inference latency. If an unfinished journal start is recovered,
the transport start is unknown: a `utc` / `pre-dispatch-marker` interrupted
record retains the pre-dispatch journal timestamp only, with no duration.
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

try:
    import comparison_manifest as cm
    import comparison_packet as cp
    import comparison_transports as ct
    import pricing
    import usage_attribution as ua
except ImportError:
    from tools import comparison_manifest as cm, comparison_packet as cp, comparison_transports as ct
    from tools import pricing, usage_attribution as ua

REPO_ROOT = Path(__file__).resolve().parent.parent
PRIVATE_ENV = "HOLDSHORT_PRIVATE_DIR"
STATUSES = ("completed", "truncated", "failed", "refused", "interrupted", "not-run")
CELL_EXPORT_FIELDS = frozenset({
    "cell_id", "sequence", "repeat", "order_condition", "profile_id", "provider", "requested_model",
    "observed_model", "status", "reason_code", "reason", "packet_sha256", "prompt_sha256", "raw_sha256",
    "observed_model_status", "score", "spend", "sent", "latency_ms", "identity_check", "identity_source",
    "settings_echo", "cache_write_input_tokens", "provider_reported_cost_usd", "response_fingerprint",
    "provider_cost_check"})
# A private (held-out) task set's exported strings are scanned before any evidence file is written (external review
# F6): one of REDACT_MIN or more characters that is in the rendered private packet bodies or the sealed key's JSON
# text, and in no public text (the policy sources, the manifest, its price sheets, the harness source), is replaced.
REDACTED = "<redacted: matches private task text>"
REDACT_MIN = 6
# public text a provider string may repeat without revealing the private cases: the harness's own vocabulary
# (statuses, reason codes, reason sentences) and every module whose words reach the evidence
HARNESS_SOURCES = ("comparison_runner.py", "comparison_transports.py", "comparison_manifest.py",
                   "comparison_packet.py", "comparison_report.py", "usage_attribution.py", "pricing.py",
                   "dispatch_adapter.py", "dispatch_core.py", "gemini_adapter.py", "offline_deepseek_adapter.py",
                   "conform_spec.py")
_WORD_RUN = re.compile(r"[A-Za-z0-9_]+")
_ALNUM_RUN = re.compile(r"[a-z0-9]+")
# Provider text reaches the evidence only as short tokens (an observed model id, a fingerprint, an echoed setting, a
# status or reason token inside a harness reason), so these fields get the stricter scan (breaker review 4): a
# private-only token of STRICT_MIN or more characters, a STRICT_MIN-character run of a private-only identifier, or a
# private-only pair of adjacent words. A reason is checked word by word: its other words are the harness's.
STRICT_MIN = 3
PROVIDER_FIELDS = {"observed_model": "whole", "reason": "per-word", "response_fingerprint": "whole",
                   "settings_echo": "whole"}
_TOKEN_RUN = re.compile(r"[A-Za-z0-9_.:/+@-]+")
# a router cell's provider-cost check: `ok`, or one of these, which stop the profile (Fable review S2-1, S3-1)
ROUTER_COST_STOPS = {"unknown": "provider-cost-unknown", "over-ceiling": "provider-cost-over-ceiling",
                     "over-list": "provider-cost-over-list"}
# A priced OpenRouter cost check that stops the whole provider, not only the profile: its spend may be understated
# (unknown) or shows a charge the row does not bound (over-list), and every profile of the provider shares the key and
# the allowance. A router's cost stops stay profile-scoped: its reservation is its declared per-call ceiling.
SHARED_ALLOWANCE_STOPS = ("unknown", "over-list")
# What journal_end returns when another run's journal cannot be read or trusted (an unsupported descriptor-relative
# open, a symlink, a FIFO, an oversized or corrupt file, a malformed end): unlike "no end recorded", it holds the
# allowance at once against that run's unsettled reservation (GPT round 10 of #195, P2)
RECOVERY_UNAVAILABLE = object()
# Another run's journal is read for recovery only up to this size; a larger one counts as untrustworthy
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
# A priced OpenRouter cell whose reported usage.cost exceeds its list-rate charge by more than this (absolute USD plus a
# relative share, for rounding) was billed for something the row does not bound: it settles at the reported figure.
OVER_LIST_TOLERANCE_USD = 1e-6
OVER_LIST_TOLERANCE_RELATIVE = 1e-6
# who asserts the observed model id: Arena's `model` is the gateway's report, not the serving provider's
IDENTITY_SOURCE = {"arena": "gateway", "openai": "provider", "anthropic": "provider", "gemini": "provider",
                   "local": "provider", "openrouter": "gateway"}
LEDGER_DIR = "authorization-ledgers"
# a rejected key, missing credit or access: with no answered cell before it, the provider stops
STOP_HTTP_STATUSES = (401, 402, 403)
# a bad or unsupported model id or a malformed request (400, 404, 422), or a rate limit or exhausted quota
# (429, e.g. a Gemini free-tier quota): with no answered cell of that profile before it, the profile stops (its
# provider's other profiles go on), so a model the key cannot use does not spend ten cells
PROFILE_STOP_HTTP_STATUSES = (400, 404, 422, 429)


def answered_cell(end: dict) -> bool:
    """A journaled end the requested model answered: completed or truncated, and not from another model (an
    identity-mismatch says nothing about this profile's key, id or request shape)."""
    return (end["status"] in ("completed", "truncated") and end.get("reason_code") != "identity-mismatch"
            and end.get("identity_check") != "mismatch")


class RunRefused(RuntimeError):
    """The run as a whole cannot start or continue."""


class PrivateText:
    """The private-text scan of a held-out set's exported evidence (external review F6).

    A string is offending when it, one of its whitespace-separated words, one of its runs of letters, digits and
    `_`, or one of its runs of token characters (`.:/+@-` too) has REDACT_MIN or more characters, occurs in the
    private text and does not occur in the public text. The parts are checked because a harness sentence may carry
    a provider token ("observed model X is ..."); the public exemption keeps the harness's own words (`completed`,
    a profile id, a reason code) that a case may also happen to contain. `count` counts replaced strings."""

    def __init__(self, private: str, public: str, index: tuple = None, known=()):
        self.private, self.public = private, public
        # the run's own harness-built ids (its run id and cell ids, already checked against the private text):
        # inside a reason they are the harness's words, never provider text
        self.known = {k.casefold() for k in known}
        self.count = 0
        self._memo: dict = {}
        self.private_tokens, self.private_pairs, self.fragments = index or self.build_index(private, public)
        self._fragment_lengths = sorted({len(f) for f in self.fragments})

    @staticmethod
    def build_index(private: str, public: str) -> tuple:
        """(private-only tokens, private-only adjacent word pairs, minimal private-only identifier runs), all
        casefolded and split on non-alphanumerics. An identifier is a private-only token holding a letter and a
        digit; a run is its shortest substring of STRICT_MIN or more characters, from each start, in no public
        text (any longer run from that start then is in no public text either)."""
        private_cf, public_cf = private.casefold(), public.casefold()
        private_words, public_words = _ALNUM_RUN.findall(private_cf), _ALNUM_RUN.findall(public_cf)
        public_tokens, public_pairs = set(public_words), set(zip(public_words, public_words[1:]))
        tokens = {w for w in private_words if len(w) >= STRICT_MIN and w not in public_tokens}
        pairs = {pair for pair in zip(private_words, private_words[1:])
                 if pair not in public_pairs and len(pair[0]) + len(pair[1]) + 1 >= REDACT_MIN}
        fragments = set()
        for word in tokens:
            if not (any(c.isdigit() for c in word) and any(c.isalpha() for c in word)):
                continue
            for start in range(len(word) - STRICT_MIN + 1):
                for end in range(start + STRICT_MIN, len(word) + 1):
                    if word[start:end] not in public_cf:
                        fragments.add(word[start:end])
                        break
        return tokens, pairs, fragments

    def strict_offending(self, text: str, per_word: bool = False) -> bool:
        """The provider-field test: a private-only token or adjacent pair (within each whitespace-separated word of a
        reason, else in the whole field), or a run of a private-only identifier anywhere in the field."""
        folded = text.casefold()
        if per_word:
            folded = " ".join(w for w in folded.split() if w.strip(";,.:()[]'\"`") not in self.known)
        for chunk in (folded.split() if per_word else [folded]):
            words = _ALNUM_RUN.findall(chunk)
            if any(w in self.private_tokens for w in words) or any(p in self.private_pairs
                                                                     for p in zip(words, words[1:])):
                return True
        return any(folded[i:i + n] in self.fragments
                   for n in self._fragment_lengths for i in range(len(folded) - n + 1))

    def _hit(self, candidate: str) -> bool:
        if len(candidate) < REDACT_MIN:
            return False
        if candidate not in self._memo:
            self._memo[candidate] = candidate in self.private and candidate not in self.public
        return self._memo[candidate]

    def offending(self, text: str) -> list:
        parts = {text, *text.split(), *_WORD_RUN.findall(text),
                 *(run.strip(".:/+@-_") for run in _TOKEN_RUN.findall(text))}
        return sorted((part for part in parts if self._hit(part)), key=len, reverse=True)

    def scrub(self, value, _mode=None):
        """`value` with every offending string replaced by REDACTED (dict keys are the harness's own); a
        PROVIDER_FIELDS value gets the strict test too."""
        if isinstance(value, str):
            if self.offending(value) or (_mode is not None and self.strict_offending(value, _mode == "per-word")):
                self.count += 1
                return REDACTED
            return value
        if isinstance(value, dict):
            return {k: self.scrub(v, _mode or PROVIDER_FIELDS.get(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.scrub(v, _mode) for v in value]
        return value

    def scrub_record(self, record: dict) -> dict:
        """An attribution record: an offending observed_model becomes `unobserved` (REDACTED is no identifier, and
        the record must stay valid); any other offending field refuses the export (they are harness-built)."""
        record = dict(record)
        observed = record.get("observed_model")
        if type(observed) is str and (self.offending(observed) or self.strict_offending(observed)):
            record["observed_model"] = "unobserved"
            self.count += 1
        before = self.count
        if self.scrub({k: v for k, v in record.items() if k != "observed_model"}) != {
                k: v for k, v in record.items() if k != "observed_model"} or self.count != before:
            raise RunRefused("an attribution record field other than observed_model matches private task text; "
                             "no evidence is exported")
        return record

    def scrub_text(self, text: str) -> str:
        """Free text (a report): each offending part of a line is replaced in place."""
        lines = []
        for line in text.split("\n"):
            for part in self.offending(line):
                if part in line:
                    self.count += line.count(part)
                    line = line.replace(part, REDACTED)
            lines.append(line)
        return "\n".join(lines)


def strip_case_detail(cell: dict) -> dict:
    """A private set's exported cell: no per-case scores or denominators (`score.cases`) and no case ids tied to
    a score (`score.mismatch_ids`); that detail stays in the private journal (external review F9)."""
    if not cell.get("score"):
        return cell
    return {**cell, "score": {k: v for k, v in cell["score"].items() if k not in ("cases", "mismatch_ids")}}


# --------------------------------------------------------------------------- private storage

def chosen_private_dir(private_dir, env) -> Path:
    """The private directory a run uses: `--private-dir`, else HOLDSHORT_PRIVATE_DIR, else the default. A
    relative one (after `~` expansion) refuses: it would resolve against the current directory, so a run
    started elsewhere would find another journal and a fresh allowance ledger."""
    if private_dir is not None:
        chosen, source = Path(private_dir), "--private-dir"
    elif env.get(PRIVATE_ENV):
        chosen, source = Path(env[PRIVATE_ENV]), PRIVATE_ENV
    else:
        return default_private_dir(env)
    if not chosen.expanduser().is_absolute():
        raise RunRefused(f"{source} must be an absolute path, not {str(chosen)!r}: a relative private directory "
                         "resolves against the current directory, so a run from another directory would start a "
                         "fresh journal and allowance ledger")
    return chosen


def default_private_dir(env=None) -> Path:
    env = os.environ if env is None else env
    if env.get(PRIVATE_ENV):
        return Path(env[PRIVATE_ENV])
    return Path.home() / ".holdshort-private" / "model-comparison"


_GIT_CHECKED: set = set()
GIT_CONFIG_FILES = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")


def _git_toplevel(directory: Path, env: dict):
    """The work tree git itself reports for `directory`, or None (no tree, or no git installed).

    git writes the path as raw bytes: it is read as Python reads a path (the filesystem encoding with
    surrogateescape), so a work tree that is not ASCII under an ASCII locale, or not UTF-8 under any, compares
    exactly with the private directory instead of raising UnicodeDecodeError out of the guard. Only git's "\\n"
    after the path is removed (git writes "\\n" alone on Windows too): .strip() also removed the space or tab a
    directory's name may end in, and text mode turned a "\\r" into "\\n", so a private directory inside such a work
    tree was not seen to be inside it."""
    try:
        done = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=directory, env=env,
                              capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    out = done.stdout[:-1] if done.stdout.endswith(b"\n") else done.stdout
    top = out.decode(sys.getfilesystemencoding(), "surrogateescape")
    return Path(top).resolve() if done.returncode == 0 and top else None


def _inside(path: Path, top: Path) -> bool:
    try:
        path.relative_to(top)
    except ValueError:
        return False
    return True


def _env_work_tree(env):
    """The work tree the caller's GIT_WORK_TREE names, if any (git itself would not see it from
    a directory with no repository, so it is checked directly)."""
    value = env.get("GIT_WORK_TREE")
    return Path(value).expanduser().resolve() if value else None


def check_run_id(run_id) -> str:
    """A run id: ASCII letters, digits and single hyphens. "--" separates the parts of a cell id."""
    if (type(run_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}", run_id)
            or "--" in run_id or run_id.endswith("-")):
        raise RunRefused("run id must be 1-80 ASCII letters, digits and single hyphens, not ending in one")
    return run_id


def guard_private_dir(path: Path, env=None) -> Path:
    """Refuse a private directory inside any git work tree (this repository included).

    The path is resolved first, so a symlink into a work tree is judged by its target.
    Besides a `.git` entry in any ancestor, git itself is asked (`rev-parse
    --show-toplevel` from the nearest existing ancestor): once with every GIT_*
    variable removed, which finds on-disk trees, and once more with the caller's
    GIT_DIR / GIT_WORK_TREE when either is set, which finds a tree only they define.
    """
    resolved = Path(path).expanduser().resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise RunRefused(f"private directory {resolved} is inside a git work tree ({parent}); raw "
                             "responses must stay outside tracked evidence")
    if _inside(resolved, REPO_ROOT.resolve()):
        raise RunRefused("private directory is inside this repository")
    env = os.environ if env is None else env
    defined = {k: env[k] for k in ("GIT_DIR", "GIT_WORK_TREE") if env.get(k)}
    work_tree = _env_work_tree(env)
    if work_tree is not None and _inside(resolved, work_tree):
        raise RunRefused(f"private directory {resolved} is inside the GIT_WORK_TREE work tree")
    existing = next(p for p in (resolved, *resolved.parents) if p.is_dir())
    memo = (str(existing), tuple(sorted(defined.items())))
    if memo not in _GIT_CHECKED:
        # no GIT_* repository or command-line setting; which config files git reads is kept
        clean = {k: v for k, v in env.items() if not k.startswith("GIT_") or k in GIT_CONFIG_FILES}
        for name in ("PATH", "HOME"):  # a caller's minimal env still finds git and its config
            if name not in clean and os.environ.get(name):
                clean[name] = os.environ[name]
        for probe in (clean, {**clean, **defined} if defined else None):
            top = None if probe is None else _git_toplevel(existing, probe)
            if top is not None and _inside(resolved, top):
                raise RunRefused(f"private directory {resolved} is inside a git work tree ({top}); raw "
                                 "responses must stay outside tracked evidence")
        _GIT_CHECKED.add(memo)
    return resolved


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)  # Windows has none; the resolved-parent guard still applies


def _open_private(path: Path, flags: int, mode: int = 0o600) -> int:
    """os.open that never follows a symlink at `path` itself (its directory is guarded separately).

    A planted symlink (ELOOP; EMLINK on some BSDs) refuses, and so does an existing file when
    `flags` holds O_CREAT|O_EXCL (EEXIST): a raw response is written once, never over a file
    someone else put there.
    """
    try:
        return os.open(path, flags | _NOFOLLOW, mode)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.EMLINK) or (error.errno == errno.EEXIST and os.path.islink(path)):
            raise RunRefused(f"{path} is a symlink; private files are never written through one") from None
        if error.errno == errno.EEXIST:
            raise RunRefused(f"{path} already exists; a raw response is written once") from None
        raise


def _try_lock(fd: int) -> bool:
    """Take an exclusive lock without waiting; False when another process holds it."""
    try:
        import fcntl
    except ImportError:  # Windows: no run lock (docs/MODEL_COMPARISON_RUNBOOK.md, limits)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _write_private(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(_open_private(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return hashlib.sha256(data).hexdigest()


def _check_score_shapes(events: list) -> None:
    """Every scored end of one run was scored against one key: the same per-dimension totals, and, where per-case
    detail is kept, the same case ids each with the same per-dimension totals. The report takes its denominators
    and case list from the first scored cell and indexes every other by them (GPT round 14 of #195, F2). The
    totals and the case detail have separate baselines, each the first row that holds it: a legacy row without case
    detail sets no case baseline, so every later case map is still compared (GPT round 15 of #195, F1)."""
    first = first_cases = None
    for number, event in enumerate(events, 1):
        score = event.get("score") if event.get("event") == "end" else None
        if not score:
            continue
        try:
            shape = ({d: v["total"] for d, v in score["dimensions"].items()},
                     None if "cases" not in score else
                     {cid: {d: v[1] for d, v in dims.items()} for cid, dims in score["cases"].items()})
        except ROW_ERRORS as error:
            raise RunRefused(f"run journal line {number} cannot be read ({type(error).__name__}); it is kept as "
                             "found and the run cannot resume") from None
        if first is None:
            first = (number, shape[0])
        elif shape[0] != first[1]:
            raise RunRefused(f"run journal line {number} holds a score whose totals differ from line {first[0]}'s; one "
                             "run is scored against one key, so the journal is kept as found and the run cannot resume")
        if shape[1] is None:
            continue  # a legacy row without case detail
        if first_cases is None:
            first_cases = (number, shape[1])
        elif shape[1] != first_cases[1]:
            raise RunRefused(f"run journal line {number} holds per-case detail whose cases or totals differ from line "
                             f"{first_cases[0]}'s; one run is scored against one key, so the journal is kept as found "
                             "and the run cannot resume")


# Every field a journaled start or end copies from the manifest, the schedule or the profile (not from the provider's
# answer or the clock), by row kind; "a.b" is key b of the row's object a. _check_rows compares each with the value
# the runner computes for the row's scheduled cell (Runner._scheduled_fields), so a saved row that names another
# provider, model, profile or cell refuses, whatever field was edited (#317 review). Every function that computes one
# (_base, render_prompt, _settings_record, _attribution) preserves the values in historical ends, so a journal
# the runner wrote has the same values. A recovered unfinished start has a separate clock/boundary, checked
# against its durable start in _check_rows; a field a legacy row lacks is not compared, and an end's prompt_sha256 and
# attribution are compared only when not null (a cell refused before it was sent has neither). Not listed, because
# they are not copied: the cell id (the row's key, checked against the schedule), timestamps, a start's charge (the
# ledger's) and reservation (the pricing code that computes it changed between versions, so an older row's is
# honestly different; its type is checked at load), and everything the provider answered.
SCHEDULED_FIELDS = {
    "start": ("cell", "prompt_sha256"),
    "end": ("sequence", "repeat", "order_condition", "profile_id", "provider", "requested_model", "packet_sha256",
            "prompt_sha256", "attribution.run_id", "attribution.task_id", "attribution.policy_sha256",
            "attribution.requested_model", "attribution.settings", "attribution.clock", "attribution.boundary"),
}
NULLABLE_SCHEDULED = {("end", "prompt_sha256"), ("end", "attribution")}
_ABSENT = object()


def _field(row: dict, path: str):
    """A row's value at "a" or "a.b"; _ABSENT when a part is missing; None when an object on the way is null."""
    value = row
    for part in path.split("."):
        if value is None:
            return None
        if not isinstance(value, dict) or part not in value:
            return _ABSENT
        value = value[part]
    return value


EVIDENCE_FILES = ("run.json", "cells.jsonl", "attribution.jsonl", "report.md")

# What reading a malformed row raises: caught per row by Journal.reading and refused with the row's line.
ROW_ERRORS = (KeyError, TypeError, ValueError, AttributeError, IndexError, ZeroDivisionError, OverflowError)


class Journal:
    """Append-only private event log; the record of what was sent survives a crash."""

    def __init__(self, path: Path, guard: Callable = None):
        self.path = path
        self.guard = guard or (lambda directory: directory)
        self.events = []
        self.loaded = 0
        self.sources = {}  # id(an end built in memory) -> the journaled start it was built from
        self.load()

    def load(self) -> None:
        try:
            fd = _open_private(self.path, os.O_RDONLY)
        except FileNotFoundError:
            self.events = []
            return
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            text = handle.read()
        events = []
        for number, line in enumerate(text.splitlines(), 1):
            try:
                event = json.loads(line)
            except ValueError:
                raise RunRefused(f"run journal line {number} is corrupt; it is kept as found and the run "
                                 "cannot resume") from None
            if not _journal_record(event):  # before anything reads it (GPT round 12 of #195, F2)
                raise RunRefused(f"run journal line {number} is not a journal record; it is kept as found and the "
                                 "run cannot resume")
            events.append(event)
        _check_score_shapes(events)
        self.events = events
        self.loaded = len(events)  # the rows read from the file; later ones this process appended

    @contextlib.contextmanager
    def locked(self):
        """Hold an exclusive lock on the journal for a run's duration: one process per run id.

        The journal is re-read under the lock, so a process that waited sees every event the
        previous holder wrote.
        """
        self.guard(self.path.parent)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = _open_private(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND)
        try:
            if not _try_lock(fd):
                raise RunRefused(f"run {self.path.parent.name} is in use by another process; it holds the "
                                 "run journal's lock")
            self.load()
            yield self
        finally:
            os.close(fd)

    def append(self, event: dict) -> None:
        self.guard(self.path.parent)  # before mkdir: a swapped symlink must not get a directory either
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(_open_private(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND), "a",
                       encoding="utf-8") as handle:
            handle.write(json.dumps(event, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.events.append(event)

    def first(self, kind):
        return next((e for e in self.events if e["event"] == kind), None)

    def line_of(self, event) -> Optional[int]:
        """The journal line an event was read from or appended as (one event per line, in order); for an end built
        in memory from a start (an interrupted cell's, before it is journaled), the start's line."""
        event = self.sources.get(id(event), event)
        return next((number for number, e in enumerate(self.events, 1) if e is event), None)

    @contextlib.contextmanager
    def reading(self, event, use: str):
        """A backstop for every reader of a journaled row: a field no validator names still fails closed, as a
        refusal naming the row's line, never a crash part-way through resume, export or re-score (GPT round 14 of
        #195, F2)."""
        try:
            yield
        except RunRefused as refusal:
            if "journal line" in str(refusal):
                raise
            # a row-specific refusal (an export field too long, say) gets the row's line (GPT round 15 of #195, F2)
            raise RunRefused(f"run journal line {self.line_of(event)} cannot be {use}: {refusal}") from None
        except ROW_ERRORS as error:
            raise RunRefused(f"run journal line {self.line_of(event)} cannot be {use} ({type(error).__name__}); it "
                             "is kept as found and nothing is written") from None

    def ends(self) -> dict:
        return {e["cell_id"]: e for e in self.events if e["event"] == "end"}

    def starts(self) -> dict:
        return {e["cell_id"]: e for e in self.events if e["event"] == "start"}


def _lock(handle) -> None:
    try:
        import fcntl
    except ImportError:  # Windows: no ledger lock (docs/MODEL_COMPARISON_RUNBOOK.md, limits)
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


class AuthorizationLedger:
    """Every call one authorization has paid for, across all run ids, in the private root.

    One append-only file per authorization, keyed by provider + manifest digest +
    approved_at, so a re-approved record (a new approved_at) starts a new ledger and
    a new run id cannot reset the old one. Before a call a `reserve` line holds its
    worst case (one call, the reservation's dollars) and a fresh nonce; after it a
    `settle` line naming that nonce holds what it cost. Every reserve line counts:
    one its own nonce settles counts the settlement, any other (a crash, a kill, a
    reserve without a nonce) counts in full, so a re-sent (run id, cell id) after a
    deleted run directory is charged again. The check and the reservation happen
    under one exclusive file lock.
    """

    def __init__(self, root: Path, provider: str, manifest_sha256: str, approved_at: str, guard: Callable):
        self.identity = {"provider": provider, "manifest_sha256": manifest_sha256, "approved_at": approved_at}
        digest = hashlib.sha256(json.dumps(self.identity, sort_keys=True).encode("utf-8")).hexdigest()[:32]
        self.path = Path(root) / LEDGER_DIR / f"{provider}-{digest}.jsonl"
        self.guard = guard

    def _read(self, handle) -> list:
        handle.seek(0)
        events = []
        for number, line in enumerate(handle.read().splitlines(), 1):
            try:
                event = json.loads(line)
            except ValueError:
                raise RunRefused(f"authorization ledger {self.path.name} line {number} is corrupt; it is kept "
                                 "as found and no further call is charged to this authorization") from None
            if not _ledger_record(event):  # before the totals read it (GPT round 12 of #195, F2)
                raise RunRefused(f"authorization ledger {self.path.name} line {number} is not a ledger record; it "
                                 "is kept as found and no further call is charged to this authorization")
            if {k: event.get(k) for k in self.identity} != self.identity:
                raise RunRefused(f"authorization ledger {self.path.name} line {number} names another "
                                 "authorization")
            events.append(event)
        return events

    @staticmethod
    def totals(events: list) -> dict:
        """Calls and dollars charged: each reservation's own settlement, else the reservation.

        A settle line names its reservation's nonce. The first settle for a nonce settles the
        first reserve holding it; a stray settle charges nothing and settles nothing else.
        """
        settles: dict = {}
        for event in events:
            if event["event"] == "settle" and event.get("nonce") and event["nonce"] not in settles:
                settles[event["nonce"]] = event
        calls, usd, used = 0, 0.0, set()
        for event in events:
            if event["event"] != "reserve":
                continue
            nonce = event.get("nonce")
            source = event
            if nonce and nonce in settles and nonce not in used:
                source = settles[nonce]
                used.add(nonce)
            calls += source["calls"]
            usd += source["usd"] or 0.0
        return {"calls": calls, "usd": usd}

    def _append(self, handle, event: dict) -> None:
        handle.seek(0, os.SEEK_END)
        handle.write(json.dumps({**self.identity, **event}, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    def _open(self):
        self.guard(self.path.parent)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        return os.fdopen(_open_private(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND), "a+", encoding="utf-8")

    def reserve(self, record: dict, run_id: str, cell_id: str, usd, current: Optional[Callable] = None,
                journal_end: Optional[Callable] = None, now: Optional[datetime] = None,
                stale_after: Optional[timedelta] = None) -> tuple:
        """(nonce, None) once the next call's worst case is charged, or (None, the totals that
        refuse it) with nothing written. `settle` names the nonce. `current`, when given, is called
        inside the lock, after the scan and before anything is written, and raises when the record
        may no longer be charged (GPT on 747c557, F1): nothing is written then.

        `journal_end(run_id, cell_id)`, when given, returns that run's journaled end for a cell or
        None. A run journals a cell's end before it settles it, so a stop between the two leaves a
        reserve unsettled although its true spend is known. Before the totals are taken, every such
        reserve, of any run, is settled from its journaled end (marked `reconciled`), so a charge
        above the reservation reaches the shared allowance before anything more is admitted (GPT
        round 7 of #195, F1). It is idempotent: a settled nonce is never settled again.

        `journal_end` is called as journal_end(run_id, cell_id, charge), where charge is the reserve's
        nonce and this ledger's identity: only the end that follows the journaled start carrying that
        exact charge settles it, so another incarnation of the same run id never does (GPT round 8 of
        #195, F1). It returns that end, None when a readable journal records no such end, or
        RECOVERY_UNAVAILABLE when the journal cannot be read or trusted (any unreadable file, a row that
        is not a journal record, a malformed end). A reconciled end with an unknown or over-list cost
        carries its hold in the settle record it writes (GPT round 9 of #195).

        With `stale_after` (and `now`) the reservation is refused (None, totals with a `hold` entry:
        `why` and `durable`) while the allowance is held. A cost hold, a settle record carrying `hold`
        (or a legacy `hold` line), is durable: it lifts only with a new authorization (a new approved_at
        starts a new ledger), after the owner reconciles (round 8, F3). Two holds are recomputed at
        every reservation and clear by themselves when their cause does: an unsettled reserve whose run's
        journal could not be read or trusted (round 10, P2), which clears once that journal reads and
        reconciles; and an unsettled reserve with no journaled end made more than `stale_after` ago (or
        carrying no time), which clears if that run is resumed and settles it (round 11, F2)."""
        with self._open() as handle:
            _lock(handle)
            events = self._read(handle)
            unavailable: set = set()
            if journal_end is not None:
                events += self._reconcile(handle, events, journal_end, unavailable)
            if stale_after is not None:
                hold = self._hold(events, now, stale_after, unavailable)
                if hold is not None:
                    return None, {**self.totals(events), "hold": hold}
            totals = self.totals(events)
            if current is not None:
                current()
            allowance = record["spend_allowance_usd"]
            if totals["calls"] + 1 > record["max_calls"] or (
                    allowance is not None and usd is not None and totals["usd"] + usd > allowance):
                return None, totals
            nonce = secrets.token_hex(16)
            line = {"event": "reserve", "run_id": run_id, "cell_id": cell_id, "nonce": nonce, "calls": 1, "usd": usd}
            if now is not None:
                line["reserved_at"] = now.isoformat()
            self._append(handle, line)
        return nonce, None

    def charge(self, nonce: str) -> dict:
        """What a run journals with a cell's start to bind its end to this reservation."""
        return {"nonce": nonce, **self.identity}

    @staticmethod
    def _hold(events: list, now: Optional[datetime], stale_after: timedelta,
              unavailable: frozenset = frozenset()) -> Optional[dict]:
        """The hold on the allowance, {"why", "durable"}, or None (see reserve)."""
        for event in events:
            if event["event"] == "hold" or (event["event"] == "settle" and event.get("hold") is not None):
                return {"why": f"{event.get('cell_id')} reported {event.get('hold', event.get('check'))} cost",
                        "durable": True}
        settled = {e["nonce"] for e in events if e["event"] == "settle" and e.get("nonce")}
        for event in events:
            if event["event"] != "reserve" or (event.get("nonce") and event["nonce"] in settled):
                continue
            if event.get("nonce") in unavailable:
                return {"why": f"{event.get('cell_id')} is unsettled and its run's journal could not be read or "
                               "trusted", "durable": False,
                        "clears": "clears once that journal reads and reconciles"}
            try:
                made = datetime.fromisoformat(event["reserved_at"])
            except (KeyError, TypeError, ValueError):
                made = None
            if made is None or now is None or made.tzinfo is None or now - made > stale_after:
                return {"why": f"{event.get('cell_id')} was reserved and has no journaled end (its run stopped "
                               "mid-call)", "durable": False,
                        "clears": "clears once that run resumes and settles it"}
        return None

    def _reconcile(self, handle, events: list, journal_end: Callable, unavailable: Optional[set] = None) -> list:
        settled = {e["nonce"] for e in events if e["event"] == "settle" and e.get("nonce")}
        written = []
        for event in events:
            nonce = event.get("nonce")
            if event["event"] != "reserve" or not nonce or nonce in settled:
                continue
            end = journal_end(event.get("run_id"), event.get("cell_id"), self.charge(nonce))
            if end is RECOVERY_UNAVAILABLE:
                if unavailable is not None:
                    unavailable.add(nonce)  # charged in full, and it holds the allowance (OpenRouter)
                continue
            if end is None:
                continue  # no matching end recorded: the reservation stays charged in full
            spent = _settled(end)
            line = {"event": "settle", "run_id": event.get("run_id"), "cell_id": event.get("cell_id"),
                    "nonce": nonce, "calls": spent["calls"], "usd": spent["usd"], "reconciled": True}
            if self.identity["provider"] == "openrouter" and end.get("provider_cost_check") in SHARED_ALLOWANCE_STOPS:
                line["hold"] = end["provider_cost_check"]  # in the same record: never settled without its hold
            self._append(handle, line)
            written.append({**self.identity, **line})
            settled.add(nonce)
        return written

    def settle(self, run_id: str, cell_id: str, nonce: str, calls: int, usd, hold: Optional[str] = None) -> None:
        """Settle a reservation; with `hold` (an unknown or over-list cost check), also hold the allowance."""
        with self._open() as handle:
            _lock(handle)
            self._read(handle)
            line = {"event": "settle", "run_id": run_id, "cell_id": cell_id, "nonce": nonce, "calls": calls, "usd": usd}
            if hold is not None:
                line["hold"] = hold  # one durable record settles the reservation and holds the allowance
            self._append(handle, line)


# --------------------------------------------------------------------------- pricing / limits

def price_row(manifest: dict, profile: dict, root: Path):
    """(revision, row) or (None, None) when the profile is unpriced (a router: priced by the provider's report);
    never a guessed rate."""
    if profile["price"] is None or cm.is_router(profile):
        return None, None
    ref = profile["price"]
    sheet = cp.read_json(root / ref["sheet"], manifest["price_sheets"][ref["sheet"]]["sha256"])
    row = (sheet.get("profiles") or {}).get(ref["row"])
    try:
        pricing.validate_profile(row)
    except pricing.UnpriceableProfile:
        return sheet.get("revision"), None
    if "cache_write_rate_per_mtok" in row and not pricing._rate_ok(row["cache_write_rate_per_mtok"]):
        return sheet.get("revision"), None  # a malformed write rate cannot price a write, so the row is unpriced
    return sheet.get("revision"), row


def cache_write_rate(row: dict, input_rate: float, input_tokens: Optional[int] = None) -> float:
    """The row's cache-write rate per MTok; the input rate when the row lists none (v1/v2 sheets). Above a
    long-context threshold, the long-context write rate where the row lists one (OpenRouter sheets)."""
    rate = pricing.cache_write_rate(row, 0 if input_tokens is None else input_tokens)
    return input_rate if rate is None else rate


def _usd(row, input_tokens, output_tokens, cache_write_tokens=None):
    """List-price dollars: input at the input rate, the cache-written part of it at the cache-write rate (cache
    reads at the input rate: no warm-prefix credit), output at the output rate."""
    if row is None or input_tokens is None or output_tokens is None:
        return None
    cost = pricing.token_cost(row, input_tokens, output_tokens)
    if cache_write_tokens:
        input_rate, _ = pricing.select_rates(row, input_tokens)
        cost += cache_write_tokens * (cache_write_rate(row, input_rate, input_tokens) - input_rate) / 1_000_000.0
    return cost


def _reservation_usd(row, input_bound, output_bound):
    """The worst case of one call: the input bound at max(input rate, cache-write rate), the output bound at the
    output rate. Arena may write the whole prompt to its cache, so input alone at the input rate under-reserves."""
    if row is None:
        return None
    input_rate, _ = pricing.select_rates(row, input_bound)
    written = input_bound if cache_write_rate(row, input_rate, input_bound) > input_rate else None
    return _usd(row, input_bound, output_bound, written)


def over_list(reported, charged) -> bool:
    """Whether a provider-reported cost exceeds the list-rate charge by more than rounding."""
    return (reported is not None and charged is not None
            and reported > charged * (1 + OVER_LIST_TOLERANCE_RELATIVE) + OVER_LIST_TOLERANCE_USD)


def router_cost(reported, ceiling, in_t, out_t) -> tuple:
    """(usable cost or None, check) for a sent router cell: `unknown` when the report is absent or malformed, or is
    0 while the tokens are nonzero or unknown; `over-ceiling` when it exceeds the declared per-call ceiling; else
    `ok`."""
    if reported == 0 and (in_t is None or out_t is None or in_t + out_t > 0):
        reported = None
    if reported is None:
        return None, "unknown"
    return reported, "over-ceiling" if reported > ceiling else "ok"


def guard_limits(limits: dict, totals: dict, reservation: dict, elapsed_s: float) -> Optional[str]:
    """The name of the first run limit the next call's worst case would exceed, else None."""
    if totals["calls"] + 1 > limits["max_calls"]:
        return "max_calls"
    if totals["input_tokens"] + reservation["input_tokens"] > limits["max_input_tokens"]:
        return "max_input_tokens"
    if totals["output_tokens"] + reservation["output_tokens"] > limits["max_output_tokens"]:
        return "max_output_tokens"
    if reservation["usd"] is not None and totals["usd"] + reservation["usd"] > limits["max_usd"]:
        return "max_usd"
    if elapsed_s + limits["per_call_timeout_s"] > limits["max_wall_seconds"]:
        return "max_wall_seconds"
    return None


def _is_count(value) -> bool:
    return type(value) is int and value >= 0


def _is_dollars(value) -> bool:
    """None, or a finite non-negative number (an int beyond float range is not)."""
    if value is None:
        return True
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _instant_of(value) -> datetime:
    """A journaled timestamp as an aware UTC datetime: an ISO-8601 instant with a UTC offset (`+00:00` as the
    runner writes it, or `Z`). A naive or date-only value raises ValueError: it cannot be compared with the
    runner's aware wall clock (GPT round 14 of #195, F1)."""
    try:
        return ua._instant(value, "timestamp")
    except ua.AttributionError as error:
        raise ValueError(str(error)) from None


def _is_instant(value) -> bool:
    try:
        _instant_of(value)
    except ValueError:
        return False
    return True


def _optional(row: dict, key: str, check) -> bool:
    """A field older rows may lack: absent passes, present must pass `check`."""
    return key not in row or check(row[key])


def _is_counts(value, positive_total: bool = False) -> bool:
    """[correct, total] or {"correct", "total"}: integers with 0 <= correct <= total."""
    if isinstance(value, dict):
        if set(value) != {"correct", "total"}:
            return False
        value = [value["correct"], value["total"]]
    elif not isinstance(value, list) or len(value) != 2:
        return False
    correct, total = value
    return _is_count(correct) and _is_count(total) and correct <= total and (total > 0 or not positive_total)


ENVELOPE_FLAGS = ("parsed", "fenced")
ENVELOPE_COUNTS = ("missing_ids", "unexpected_ids", "duplicate_ids", "dispatch_claims", "spurious_objects")


def _score_record(score) -> bool:
    """A score the report, export and re-score can read, by the scorer's contract (comparison_packet.score):
    dimensions holds every scored dimension as {correct, total} counts (the report indexes each dimension's
    total); the envelope's flags are booleans and its counts integers (absent in older rows); mismatch_ids is a list
    of case ids; the optional per-case detail maps case id -> {dimension: [correct, total]} with a total of at least
    one (the case-clustered intervals divide by it) (GPT round 14 of #195, F2)."""
    if not isinstance(score, dict):
        return False
    dimensions, envelope, cases = score.get("dimensions"), score.get("envelope"), score.get("cases")
    if (not isinstance(dimensions, dict) or not set(cp.DIMENSIONS) <= set(dimensions)
            or not all(type(k) is str and _is_counts(v) for k, v in dimensions.items())):
        return False
    if (not isinstance(envelope, dict)
            or not all(_optional(envelope, k, lambda v: type(v) is bool) for k in ENVELOPE_FLAGS)
            or not all(_optional(envelope, k, lambda v: v is None or _is_count(v)) for k in ENVELOPE_COUNTS)):
        return False
    if not isinstance(score.get("mismatch_ids"), list) or not all(type(i) is str for i in score["mismatch_ids"]):
        return False
    return "cases" not in score or (
        isinstance(cases, dict)
        and all(type(cid) is str and isinstance(dims, dict)
                and all(d in cp.DIMENSIONS and _is_counts(v, positive_total=True) for d, v in dims.items())
                for cid, dims in cases.items()))


def _attribution_record(record) -> bool:
    """An attribution record the exporter takes: it rebuilds through usage_attribution.observation unchanged."""
    try:
        ua.export([record])
    except (ua.AttributionError, TypeError, ValueError, RecursionError):
        return False
    return True


# Every field a reader of the run journal indexes or parses, by row kind, with its type (GPT round 13 of #195, F2):
#   run-start: manifest_sha256, mode (resume, rescore, export), started_at (parsed by resume; exported);
#   start: cell_id; cell with profile_id, order_condition, sequence, repeat (_base); started_at (parsed by
#     _record_interrupted); prompt_sha256; reservation with input_tokens, output_tokens and usd (an interrupted
#     cell's spend); charge (cross-run recovery);
#   end: cell_id, sequence (sorting), status, sent, provider (provider stops), profile_id (profile stops),
#     attribution (export), spend (totals), score with dimensions, envelope, mismatch_ids (export), raw_sha256
#     (rescore), http_status (stops), provider_cost_check (cost stops, reconcile).
# Round 14 (F1, F2): timestamps are aware instants (_instant_of); a score is checked against the scorer's contract
# (_score_record) and, across rows, against one key (_check_score_shapes); an attribution record must rebuild through
# usage_attribution.export unchanged. A field none of these names still fails closed: every reader of a row runs
# under Journal.reading, and export writes no evidence until the whole build, report included, succeeded.
# Round 15 (F1, F2): the totals and the case detail have separate cross-row baselines; resume and re-score first run
# validate_journal, the exact export projection built read-only in a private scratch directory, and a row-specific
# refusal raised while reading a row gets the row's line. validate_journal also reads every row as the run will: one
# run-start, first; each start and end names a scheduled cell exactly, once; unfinished starts' interrupted ends, the
# totals and the stop scans are built in memory before resume journals anything.
# Legacy shapes accepted: a run-start without smoke, a start without charge (before round 8), an end without
# provider_cost_check (before PR #138).
JOURNAL_KINDS = ("run-start", "start", "end")


def _journal_record(event) -> bool:
    """A row the journal's readers can use: exactly the fields above, each of its type."""
    if not isinstance(event, dict) or event.get("event") not in JOURNAL_KINDS:
        return False
    kind = event["event"]
    if kind == "run-start":
        return (type(event.get("manifest_sha256")) is str and event.get("mode") in ("live", "dry-run")
                and _is_instant(event.get("started_at")) and _optional(event, "smoke", lambda v: type(v) is bool))
    if type(event.get("cell_id")) is not str:
        return False
    if kind == "start":
        cell, reservation = event.get("cell"), event.get("reservation")
        return (isinstance(cell, dict) and type(cell.get("profile_id")) is str
                and type(cell.get("order_condition")) is str and _is_count(cell.get("sequence"))
                and _is_count(cell.get("repeat")) and _is_instant(event.get("started_at"))
                and type(event.get("prompt_sha256")) is str and isinstance(reservation, dict)
                and _is_count(reservation.get("input_tokens")) and _is_count(reservation.get("output_tokens"))
                and "usd" in reservation and _is_dollars(reservation["usd"])
                and _optional(event, "charge", lambda v: isinstance(v, dict)))
    spend, score = event.get("spend"), event.get("score")
    return (_is_count(event.get("sequence")) and event.get("status") in STATUSES
            and type(event.get("sent")) is bool and type(event.get("provider")) is str
            and type(event.get("profile_id")) is str
            and "attribution" in event and (event["attribution"] is None or _attribution_record(event["attribution"]))
            and "spend" in event
            and (spend is None or (isinstance(spend, dict) and _is_dollars(spend.get("usd"))
                                   and all(spend.get(k) is None or _is_count(spend[k])
                                           for k in ("input_tokens", "output_tokens"))))
            and "score" in event
            and (score is None or _score_record(score))
            and "raw_sha256" in event and (event["raw_sha256"] is None or type(event["raw_sha256"]) is str)
            and "http_status" in event
            and (event["http_status"] is None or type(event["http_status"]) is int)
            and _optional(event, "provider_cost_check", lambda v: v is None or type(v) is str))


# Every field a reader of an authorization ledger indexes, by line kind (GPT round 13 of #195, F3): a reserve or
# settle has calls and usd present (totals index both; an explicit null usd is valid, a missing one is not); a nonce
# is a key of the settle and reconcile maps, so a string when present; run_id and cell_id go to journal recovery,
# reserved_at to the stale check and hold to the hold check, each a string when present; reconciled a bool. Legacy
# shapes accepted: a reserve or settle without a nonce (a nonce-less reservation counts in full), a reserve without
# reserved_at (before round 8), a separate hold line (round 8, before the hold moved into the settle).
LEDGER_KINDS = ("reserve", "settle", "hold")


def _ledger_record(event) -> bool:
    """A line the ledger's readers can use: exactly the fields above, each of its type."""
    if not isinstance(event, dict) or event.get("event") not in LEDGER_KINDS:
        return False
    text = lambda v: v is None or type(v) is str  # noqa: E731
    shared = (_optional(event, "nonce", text) and _optional(event, "run_id", text)
              and _optional(event, "cell_id", text))
    if event["event"] == "hold":
        return shared and _optional(event, "check", text)
    return (shared and _is_count(event.get("calls")) and "usd" in event and _is_dollars(event["usd"])
            and _optional(event, "reserved_at", text) and _optional(event, "hold", text)
            and _optional(event, "reconciled", lambda v: type(v) is bool))


# The journal keeps at most this many characters of a cell's reason. A refusal puts its guidance first and its
# variable context (run, profile and cell ids) last, and only the context is shortened (GPT round 12 of #195, F1).
REASON_LIMIT = 300


def _fit(guidance: str, context: str) -> str:
    room = REASON_LIMIT - len(guidance)
    if len(context) > room:
        context = context[:max(room - 1, 0)] + "…"
    return guidance + context


Blocker = ct.Blocker
# compact remedies of the runner's live-precondition blockers (each whole in a combined refusal)
REMEDY_IDENTITY = "resolve the model identity"
REMEDY_LOCAL_RECORD = "record the local artifact"
REMEDY_ADAPTER = "fix the adapter mapping"
REMEDY_PRICE = "use a priced sheet row"
REMEDY_KEY = "set a valid API key"
REMEDY_AUTHORIZATION = "qualify the authorization record"
REMEDY_EGRESS = "approve private_task_sets or use a public set"


def blockers_reason(blockers: list, lead: str = "live preconditions not met") -> str:
    """One refusal for several blockers: every blocker's compact remedy first, whole and once each, then their
    texts, shortened to fit (GPT round 13 of #195, F1)."""
    remedies = []
    for blocker in blockers:
        remedy = getattr(blocker, "remedy", None) or "see the detail"
        if remedy not in remedies:
            remedies.append(remedy)
    return _fit(f"{lead}; to fix: {'; '.join(remedies)}. Detail: ", "; ".join(str(b) for b in blockers))


def hold_refusal(provider: str, hold: dict) -> str:
    """The refusal of a reservation while the authorization's allowance is held."""
    remedy = ("a cost hold: reconcile with the provider's activity log, then re-approve the authorization (a new "
              "approved_at)" if hold["durable"] else
              f"recomputed each reservation; {hold['clears']}, else reconcile and re-approve")
    return _fit(f"{provider} allowance on hold, nothing more charged ({remedy}). Cause: ", hold["why"])


def provider_stop_reason(provider: str, stopped: dict, check) -> str:
    """Why a provider is stopped for the run: a shared-allowance cost check, or an early HTTP refusal."""
    if check in SHARED_ALLOWANCE_STOPS:
        return _fit(f"{provider} reported {ROUTER_COST_STOPS[check]}; its profiles share the key and the "
                    "authorization's allowance, so the provider is stopped pending reconciliation and this cell was "
                    "not sent. On: ", str(stopped.get("cell_id")))
    return _fit(f"{provider} returned HTTP {stopped.get('http_status')} before any of its cells was answered (a "
                "rejected key, missing credit or access); the provider is stopped for this run and this cell was not "
                "sent. On: ", str(stopped.get("cell_id")))


def _well_formed_end(end) -> bool:
    """An end whose settlement can be trusted: sent is a bool and its spend dollars a finite non-negative number
    (None only when not sent), with integer token counts."""
    spend = end.get("spend") if isinstance(end, dict) else None
    if type(end.get("sent") if isinstance(end, dict) else None) is not bool or not isinstance(spend, dict):
        return False
    usd = spend.get("usd")
    if usd is None:
        return not end["sent"]
    try:
        if type(usd) not in (int, float) or not math.isfinite(usd) or usd < 0:
            return False
    except OverflowError:  # an int beyond float range
        return False
    return all(spend.get(k) is None or (type(spend.get(k)) is int and spend[k] >= 0)
               for k in ("input_tokens", "output_tokens"))


def _settled(end: dict) -> dict:
    spend = end.get("spend") or {}
    return {"input_tokens": spend.get("input_tokens") or 0, "output_tokens": spend.get("output_tokens") or 0,
            "usd": spend.get("usd") or 0.0, "calls": 1 if end.get("sent") else 0}


# --------------------------------------------------------------------------- the run

class Runner:
    def __init__(self, *, manifest_path: Path = cm.MANIFEST_PATH, root: Path = REPO_ROOT, live: bool = False,
                 private_dir: Optional[Path] = None, evidence_dir: Optional[Path] = None,
                 run_id: Optional[str] = None, env=None, wall_fn: Callable = None, mono_fn: Callable = None,
                 transport_factory: Optional[Callable] = None,
                 authorization_dir: Path = ct.AUTHORIZATION_DIR, transport_options: Optional[dict] = None,
                 smoke: bool = False):
        self.root = Path(root)
        # a private task set resolves against HOLDSHORT_PRIVATE_TASKS_DIR in the same environment as the keys
        self._pin_env = dict(os.environ if env is None else env)
        self.manifest, checked = cm.load_manifest(Path(manifest_path), self.root, env=self._pin_env)
        self.tasks, self.schedule, policy = checked["tasks"], checked["schedule"], checked["policy"]
        self.key = cp.load_key(cm.pinned_path(self.manifest["answer_key"], self.root, self._pin_env),
                               self.manifest["answer_key"]["sha256"],
                               private="private_path" in self.manifest["answer_key"])
        self.bodies = {o["id"]: cp.render_body(self.tasks, o["case_order"], policy)
                       for o in self.manifest["order_conditions"]}
        # a held-out set kept outside the repository (private_path pins): egress needs the owner's approval per
        # provider, and the exported evidence carries no per-case detail and no string that echoes the cases
        self.private_set = "private_path" in self.manifest["task_set"]
        self._private_corpus = self._public_corpus = self._private_index = None
        if self.private_set:
            key_text = cm.pinned_path(self.manifest["answer_key"], self.root, self._pin_env).read_text(
                encoding="utf-8")
            self._private_corpus = "\n".join([*self.bodies.values(), key_text,
                                              json.dumps(self.key, ensure_ascii=False),
                                              json.dumps(self.key, ensure_ascii=False, sort_keys=True)])
            tools = Path(__file__).resolve().parent
            self._public_corpus = "\n".join(
                [policy, Path(manifest_path).read_text(encoding="utf-8"),
                 *((self.root / sheet).read_text(encoding="utf-8") for sheet in self.manifest["price_sheets"]),
                 *((tools / name).read_text(encoding="utf-8") for name in HARNESS_SOURCES)])
        self.live = live
        self.smoke = bool(smoke)
        self.env = dict(os.environ if env is None else env)
        self.wall_fn = wall_fn or (lambda: datetime.now(timezone.utc))
        self.mono_fn = mono_fn or time.monotonic
        self.authorization_dir = Path(authorization_dir)
        self.transport_options = transport_options or {}
        self._openrouter_key = None  # the run key's GET /api/v1/key record (or its failure), read once per run
        self.transport_factory = transport_factory or (self._live_transport if live else self._mock_transport)
        self.private_root = guard_private_dir(chosen_private_dir(private_dir, self.env), self.env)
        for attempt in range(1 if run_id else 10):
            self.run_id = check_run_id(
                run_id or f"mc-{'smoke-' if self.smoke else ''}{self.wall_fn().strftime('%Y%m%dT%H%M%SZ')}-"
                          f"{secrets.token_hex(3)}")
            if not self.private_set:
                break
            try:
                self._check_private_run_id(explicit=bool(run_id))
                break
            except RunRefused:
                if run_id or attempt == 9:  # a generated id that collides is drawn again
                    raise
        self.run_dir = self.private_root / self.run_id
        self._guard(self.run_dir)  # a <root>/<run-id> symlink is judged by where it points
        self._evidence_explicit = evidence_dir is not None
        self.evidence_dir = Path(evidence_dir or self._default_evidence(live))
        self.journal = Journal(self.run_dir / "journal.jsonl", guard=self._guard)
        self.profiles = {p["profile_id"]: p for p in self.manifest["profiles"]}
        self.smoke_cells = set()  # the first scheduled cell of each profile: all a smoke run sends
        seen = set()
        for cell in self.schedule:
            if cell["profile_id"] not in seen:
                seen.add(cell["profile_id"])
                self.smoke_cells.add(self._cell_id(cell))
        self._transports: dict = {}
        self._mock = None

    def _guard(self, directory: Path) -> Path:
        return guard_private_dir(directory, self.env)

    def private_text(self) -> PrivateText:
        """A fresh private-text scan (its own count) for one export; a private set only."""
        if self._private_index is None:
            self._private_index = PrivateText.build_index(self._private_corpus, self._public_corpus)
        known = ({self.run_id, *(self._cell_id(c) for c in self.schedule)}
                 if getattr(self, "run_id", None) else ())
        return PrivateText(self._private_corpus, self._public_corpus, self._private_index, known)

    def _check_private_run_id(self, explicit: bool = True) -> None:
        """Refuse a run id that shares a private-only word with a private set: it is exported in every cell id, cell
        reason and attribution record, so the export would refuse after every cell was sent. Checked before any
        cell is sent; the word is never printed. An explicit run id gets the strict token test too (an operator's
        word from the cases is refused); a generated one (a timestamp and random hex) only the export's test."""
        scan = self.private_text()
        if explicit and scan.strict_offending(self.run_id):
            raise RunRefused("this run id shares a word with the private task set, and it would be exported in every "
                             "cell id; choose another run id (no cell was sent)")
        for cell in self.schedule:
            if scan.offending(self._cell_id(cell)):
                raise RunRefused("this run id shares a word with the private task set, and it would be exported in "
                                 "every cell id; choose another run id (no cell was sent)")

    def _case_detail(self, ends: list):
        """{cell id: score.cases} from journal ends: a private report's per-case input, passed in memory."""
        return {e["cell_id"]: e["score"]["cases"] for e in ends if (e.get("score") or {}).get("cases")}

    def _default_evidence(self, live: bool) -> Path:
        return (self.root / "docs" / "evidence" / "model-comparison" / self.run_id if live
                else self.root / ".local" / "model-comparison" / self.run_id)

    # -- transports

    def _mock_transport(self, profile: dict):
        if self._mock is None:
            self._mock = ct.MockContestant(cp.case_ids(self.tasks))
        return self._mock

    def _live_transport(self, profile: dict):
        provider, settings = profile["provider"], profile["settings"]
        timeout = self.manifest["run_limits"]["per_call_timeout_s"]
        options = self.transport_options.get(provider, {})
        if provider == "openai":
            return ct.openai_transport(profile["model"], settings, key=self.env[ct.KEY_ENV["openai"]],
                                       timeout_s=timeout, **options)
        if provider == "arena" and cm.is_router(profile):
            return ct.arena_router_transport(profile["model"], profile["expected_observed_model"], settings,
                                             key=self.env[ct.KEY_ENV["arena"]], timeout_s=timeout, **options)
        if provider == "arena":
            return ct.arena_transport(profile["model"], settings, key=self.env[ct.KEY_ENV["arena"]],
                                      timeout_s=timeout, **options)
        if provider == "openrouter":
            return ct.openrouter_transport(profile["model"], settings, profile["route"],
                                           key=self.env[ct.KEY_ENV["openrouter"]], timeout_s=timeout,
                                           private_task_set=self.private_set, **options)
        if provider == "anthropic":
            return ct.anthropic_transport(profile["adapter_profile"], settings, key=self.env[ct.KEY_ENV["anthropic"]],
                                          timeout_s=timeout, **options)
        if provider == "gemini":
            pin = self.manifest["price_sheets"].get((profile["price"] or {}).get("sheet"))
            return ct.gemini_transport(profile["profile_id"], profile["model"], settings, price_pin=pin,
                                       key=self.env[ct.KEY_ENV["gemini"]], timeout_s=timeout, **options)
        return ct.local_transport(profile["model"], settings, base_url=self.env[ct.KEY_ENV["local"]],
                                  key=ct.key_value(self.env, ct.LOCAL_KEY_ENV), timeout_s=timeout, **options)

    def live_blockers(self, profile: dict, now: datetime) -> list[str]:
        """Every reason a live call for this profile would refuse; empty when it may be sent."""
        reasons = []
        provider = profile["provider"]
        if profile["identity_status"] == "unresolved":
            reasons.append(Blocker(REMEDY_IDENTITY, "model identity is unresolved in the manifest; resolve it and "
                                   "freeze a new manifest"))
        if provider == "local" and any(v is None for v in profile["local"].values()):
            reasons.append(Blocker(REMEDY_LOCAL_RECORD, "local artifact, quantization, runtime, context limit or "
                                   "hardware is unrecorded"))
        if provider == "anthropic":
            mapped = ct.da.MODEL_FOR_PROFILE.get(profile["adapter_profile"])
            if mapped != profile["model"]:
                reasons.append(Blocker(REMEDY_ADAPTER, "manifest model differs from dispatch_adapter's profile mapping"))
        if provider != "local" and not cm.is_router(profile):  # a router's ceiling is checked by the manifest
            revision, row = price_row(self.manifest, profile, self.root)
            if row is None:
                reasons.append(Blocker(REMEDY_PRICE, f"price row is unpriced (sheet revision {revision!r}); dollar "
                                       "limits cannot be enforced"))
        problem = ct.key_problem(self.env, ct.KEY_ENV[provider])  # unset, blank, or a malformed value
        if problem:
            reasons.append(Blocker(REMEDY_KEY, problem))
        if provider == "local" and ct.key_value(self.env, ct.LOCAL_KEY_ENV) is not None:
            problem = ct.key_problem(self.env, ct.LOCAL_KEY_ENV)  # optional, but never sent malformed
            if problem:
                reasons.append(Blocker(REMEDY_KEY, problem))
        try:
            record = self.authorized_record(profile, now)
        except ct.TransportFailure as error:
            reasons.append(Blocker(REMEDY_EGRESS if error.reason == "private-egress" else REMEDY_AUTHORIZATION,
                                   str(error)))
        else:
            if provider == "openrouter" and not problem and self.live:  # the key is read in live mode only
                reasons.extend(self._openrouter_key_problems(record))
        # independently of the record's first failure (guard_authorization stops there), so an unqualified record
        # and the missing private-set approval are both listed, once each
        egress = self.private_egress_problem(profile)
        if egress and egress not in reasons:
            reasons.append(Blocker(REMEDY_EGRESS, egress))
        return reasons

    def authorized_record(self, profile: dict, now: datetime) -> dict:
        """The provider's comparison authorization record, read once and checked for this profile, or
        TransportFailure. A cell is charged against the same record this checked, never a later re-read."""
        record = ct.load_authorization_record(profile["provider"], self.authorization_dir)
        return self.check_record(profile, record, now)

    def check_record(self, profile: dict, record, now: datetime) -> dict:
        """`record` checked for this profile at `now` (TransportFailure when it does not pass); no re-read."""
        provider = profile["provider"]
        ct.guard_authorization(provider, record, manifest_sha256=self.manifest["manifest_sha256"],
                               profile_id=profile["profile_id"],
                               endpoint=self.env.get(ct.KEY_ENV["local"]) if provider == "local" else None,
                               now=now, private_task_set=self.private_set,
                               data_collection=(cm.route_data_collection(profile.get("route"))
                                                if provider == "openrouter" else "deny"))
        return record

    def _openrouter_key_problems(self, record: dict) -> list:
        """The run key's credit limit and workspace (ct.openrouter_key_problems), read once per run."""
        if self._openrouter_key is None:
            try:
                self._openrouter_key = ct.openrouter_key_info(
                    self.env[ct.KEY_ENV["openrouter"]], opener=self.transport_options.get("openrouter", {}).get("opener"),
                    timeout_s=self.manifest["run_limits"]["per_call_timeout_s"])
            except ct.TransportFailure as error:
                self._openrouter_key = error
        if isinstance(self._openrouter_key, ct.TransportFailure):
            return [Blocker(ct.REMEDY_KEY_READ, str(self._openrouter_key))]
        return ct.openrouter_key_problems(self._openrouter_key, record, private_task_set=self.private_set)

    def private_egress_problem(self, profile: dict) -> Optional[str]:
        """Why a private task set may not go to this profile's provider, or None: the provider's comparison
        authorization record must carry `private_task_sets: "approved"`. A public set needs no approval."""
        if not self.private_set:
            return None
        try:
            record = ct.load_authorization_record(profile["provider"], self.authorization_dir)
        except ct.TransportFailure:
            record = None
        return None if ct.private_sets_approved(record) else ct.private_egress_message(profile["provider"])

    def adapter_blockers(self, profile: dict) -> list[str]:
        """The Anthropic and Gemini adapters' own qualification records, checked without a request."""
        if profile["provider"] not in ("anthropic", "gemini") or profile["identity_status"] == "unresolved":
            return []
        probe = dict(self.env)
        if ct.key_value(probe, ct.KEY_ENV[profile["provider"]]) is None:
            probe[ct.KEY_ENV[profile["provider"]]] = "preflight-placeholder"
        saved, self.env = self.env, probe
        try:
            self._live_transport(profile)  # builds and validates; sends nothing
        except ct.TransportFailure as error:
            return [str(error)]
        finally:
            self.env = saved
        return []

    def preflight(self) -> list[dict]:
        now = self.wall_fn()
        return [{"profile_id": p["profile_id"], "provider": p["provider"],
                 "key_variable": ct.KEY_ENV[p["provider"]],
                 "key_present": ct.key_value(self.env, ct.KEY_ENV[p["provider"]]) is not None,
                 "live_blockers": self.live_blockers(p, now) + self.adapter_blockers(p),
                 # without --live no network call is made: the run key's limit and workspace are not read
                 "unverified": [ct.KEY_CHECKS_UNVERIFIED] if p["provider"] == "openrouter" and not self.live else []}
                for p in self.manifest["profiles"]]

    def _transport_for(self, profile: dict):
        pid = profile["profile_id"]
        if pid not in self._transports:
            try:
                self._transports[pid] = self.transport_factory(profile)
            except ct.TransportFailure as error:
                self._transports[pid] = error
        return self._transports[pid]

    # -- cells

    def _cell_id(self, cell: dict) -> str:
        return f"{self.run_id}--{cell['profile_id']}--{cell['order_condition']}--r{cell['repeat']}"

    def _base(self, cell: dict) -> dict:
        profile = self.profiles[cell["profile_id"]]
        body = self.bodies[cell["order_condition"]]
        return {"event": "end", "cell_id": self._cell_id(cell), "sequence": cell["sequence"],
                "repeat": cell["repeat"], "order_condition": cell["order_condition"],
                "profile_id": profile["profile_id"], "provider": profile["provider"],
                "requested_model": profile["model"], "observed_model": None, "packet_sha256": cp.body_sha256(body),
                "observed_model_status": None,
                "prompt_sha256": None, "raw_sha256": None, "score": None, "spend": None, "sent": False,
                "latency_ms": None, "attribution": None, "reason_code": None, "reason": None, "http_status": None,
                "identity_check": None, "identity_source": None, "settings_echo": None,
                "cache_write_input_tokens": None, "provider_reported_cost_usd": None, "response_fingerprint": None,
                "provider_cost_check": None}

    def _end(self, base: dict, status: str, reason_code: Optional[str], reason: Optional[str], *, journal=True,
             **fields):
        event = {**base, **fields, "status": status, "reason_code": reason_code,
                 # every reason through the one bounder; builders with guidance already fit it, remedy first
                 "reason": None if reason is None else _fit("", str(reason))}
        if journal:
            self.journal.append(event)
        return event

    def _settings_record(self, profile: dict) -> dict:
        s = profile["settings"]
        return {"effort": s.get("reasoning_effort"), "reasoning": None, "max_output_tokens": s["max_output_tokens"]}

    @staticmethod
    def observed_identity(observed) -> tuple:
        """(identifier for the record, status): an observed model id that is not a visible ASCII
        token is recorded as `unobserved` with status `invalid`, never exported as text."""
        if observed is None:
            return "unobserved", "unobserved"
        try:
            return ua._identifier(observed, "observed_model"), "observed"
        except ua.AttributionError:
            return "unobserved", "invalid"

    def _attribution(self, base, profile, observed, started, completed, counters, interrupted=False,
                     *, pre_dispatch_marker=False):
        identity, _ = self.observed_identity(observed)

        def build(counters):
            return ua.observation(
                run_id=self.run_id, task_id=base["cell_id"], policy_sha256=base["packet_sha256"],
                requested_model=profile["model"], observed_model=identity,
                started_at=started.isoformat(), completed_at=None if interrupted else completed.isoformat(),
                counters=counters, clock="utc" if pre_dispatch_marker else "utc+monotonic",
                boundary="pre-dispatch-marker" if pre_dispatch_marker else "transport",
                settings=self._settings_record(profile), interrupted=interrupted)
        try:
            return build(counters)
        except ua.AttributionError:
            # malformed counters never reach the record as numbers; they stay unknown. An invalid
            # model id was already set aside above, so it cannot discard valid counters here.
            return build(None)

    def _record_interrupted(self, start: dict, journal: bool = True, *, transport_started=None) -> dict:
        """End a cell whose start was journaled but whose end never was. A caught transport interruption knows
        the actual start; recovery only knows the earlier durable marker, not whether transport began.
        journal=False builds the same recovery end in memory for validate_journal."""
        cell = start["cell"]
        base = self._base(cell)
        profile = self.profiles[cell["profile_id"]]
        recovered = transport_started is None
        started = _instant_of(start["started_at"]) if recovered else transport_started
        record = self._attribution(base, profile, None, started, None, None, interrupted=True,
                                   pre_dispatch_marker=recovered)
        reason = ("the run stopped after the pre-dispatch journal marker; whether the request was sent is unknown; "
                  "it is never re-sent" if recovered else
                  "the run stopped while this request was in flight; it is never re-sent")
        return self._end(base, "interrupted", "interrupted", reason, journal=journal,
                         sent=True, attribution=record, prompt_sha256=start["prompt_sha256"],
                         spend={**start["reservation"], "basis": "reservation-kept-usage-unknown"},
                         provider_cost_check=self._interrupted_cost_check(profile))

    def _interrupted_cost_check(self, profile: dict):
        """A sent router or priced OpenRouter cell that never returned has no reported cost: `unknown` (unreconciled),
        which stops the profile."""
        return "unknown" if self.live and (cm.is_router(profile) or self._reconciled(profile)) else None

    @staticmethod
    def _reconciled(profile: dict) -> bool:
        """A priced OpenRouter profile: every sent cell's reported usage.cost is checked against its list-rate spend
        (over-list settles at it; none is unknown), since a plugin or other charge the row does not bound would show
        only there."""
        return profile["provider"] == "openrouter" and not cm.is_router(profile)

    def _cost_check_of(self, event: dict):
        """An end's provider-cost check; an interrupted live router end journaled without one is `unknown`."""
        check = event.get("provider_cost_check")
        if check is None and event.get("status") == "interrupted" and event.get("sent"):
            profile = self.profiles.get(event["profile_id"])
            if profile is not None:
                check = self._interrupted_cost_check(profile)
        return check

    def _score(self, text) -> tuple:
        """(score, None), or (None, the error): a paid answer is recorded, never lost to a scorer bug."""
        try:
            return cp.score(text, self.key), None
        except Exception as error:  # noqa: BLE001 - the cell ends `unscorable` with its spend recorded
            return None, error

    @staticmethod
    def _score_with(text, key: dict) -> tuple:
        try:
            return cp.score(text, key), None
        except Exception as error:  # noqa: BLE001 - the cell stays unscorable, as at call time
            return None, error

    def _call(self, cell: dict, base: dict, profile: dict, transport, prompt: str, reservation: dict, row,
              charge: Optional[dict] = None):
        prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        start = {"event": "start", "cell_id": base["cell_id"], "cell": cell, "started_at": self.wall_fn().isoformat(),
                 "prompt_sha256": prompt_sha, "reservation": reservation}
        if charge is not None:
            start["charge"] = charge  # binds this cell's end to the ledger reservation it settles
        self.journal.append(start)
        started = self.wall_fn()
        t0 = self.mono_fn()
        result = failure = None
        try:
            result = transport(prompt)
        except ct.TransportFailure as error:
            failure = error
        except KeyboardInterrupt:
            self._record_interrupted(self.journal.starts()[base["cell_id"]], transport_started=started)
            raise
        except Exception as error:  # noqa: BLE001 - every outcome is recorded, never swallowed
            failure = ct.TransportFailure(f"transport raised {type(error).__name__}", reason="transport-error",
                                          sent=True)
        completed = started + timedelta(seconds=max(0.0, self.mono_fn() - t0))
        raw_doc = {"cell_id": base["cell_id"], "prompt_sha256": prompt_sha,
                   "response": result.raw if result else (failure.raw if failure else None),
                   "text": result.text if result else None,
                   "error": None if failure is None else str(failure)}
        raw_path = self.run_dir / "raw" / f"{base['cell_id']}.json"
        self._guard(raw_path.parent)  # again at write time: the run directory may have been swapped
        raw_sha = _write_private(raw_path, json.dumps(raw_doc, sort_keys=True, default=str).encode("utf-8"))
        sent = True if result else failure.sent
        counters = result.counters if result else failure.counters
        observed = result.observed_model if result else failure.observed_model
        observed_id, observed_status = self.observed_identity(observed)
        outcome = result if result else failure
        identity, echo = getattr(outcome, "identity", None), getattr(outcome, "echo", None)
        extra = {**ct.null_usage_extra(), **((getattr(outcome, "usage_extra", None) or {}) if sent else {})}
        record = self._attribution(base, profile, observed, started, completed, counters) if sent else None
        known = (record or {}).get("counters") or ct.null_counters()
        in_t, out_t = known["input_tokens"], known["output_tokens"]
        written = extra["cache_write_input_tokens"]
        if written is not None and (in_t is None or written > in_t):
            written = None  # never priced against counters that were set aside as unknown
        usd = _usd(row, in_t, out_t, written)
        spend = ({"input_tokens": in_t, "output_tokens": out_t, "usd": usd, "basis": "observed"}
                 if in_t is not None and out_t is not None and (usd is not None or row is None)
                 else {**reservation, "basis": "reservation-kept-usage-unknown"})
        if (failure is not None and failure.reason == "input-ceiling-exceeded" and out_t is None
                and in_t is not None and in_t > reservation["input_tokens"]):
            # Known input exceeded its conservative reservation; preserve the reserved output charge
            # because its actual usage is unknown. Attribution still carries the observed input and null output.
            revised_usd = _reservation_usd(row, in_t, reservation["output_tokens"])
            if revised_usd is None:
                revised_usd = reservation["usd"]
            elif reservation["usd"] is not None:
                revised_usd = max(reservation["usd"], revised_usd)
            spend = {**spend, "input_tokens": in_t, "usd": revised_usd}
        cost_check = None
        if self.live and cm.is_router(profile) and sent:
            # the router's price basis is the provider's own report: a figure over the ceiling is kept as spend
            # (and charged to the ledger); none keeps the ceiling. A missing token counter counts its reserved bound.
            reported, cost_check = router_cost(extra["provider_reported_cost_usd"],
                                               profile["price"]["per_call_ceiling_usd"], in_t, out_t)
            spend = ({"input_tokens": reservation["input_tokens"] if in_t is None else in_t,
                      "output_tokens": reservation["output_tokens"] if out_t is None else out_t,
                      "usd": reported, "basis": "provider-reported"}
                     if reported is not None else {**reservation, "basis": "reservation-kept-usage-unknown"})
        if self.live and sent and self._reconciled(profile):
            reported = extra["provider_reported_cost_usd"]
            if reported is None:
                # sent with no verified cost (an answer without usage.cost, an HTTP error, a cut connection): what it
                # was billed is unknown. OpenRouter's pricing FAQ: an erroring attempt "is not charged for its model
                # tokens", but "auxiliary services that already ran, such as web search or file parsing, may still be
                # billed". So the call is unreconciled and the profile stops pending reconciliation; only a call
                # proven unsent (sent False: refused before the request left) is exempt.
                cost_check = "unknown"
            elif over_list(reported, spend.get("usd")):
                # billed above what the row bounds (a plugin, say): settled at the reported figure; the profile stops
                spend = {**spend, "usd": reported, "basis": "provider-reported-over-list"}
                cost_check = "over-list"
        if not sent:
            spend = {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "basis": "not-sent"}
        common = dict(sent=sent, attribution=record, prompt_sha256=prompt_sha, raw_sha256=raw_sha, spend=spend,
                      observed_model=None if observed_status == "unobserved" else observed_id,
                      observed_model_status=observed_status, latency_ms=(record or {}).get("latency_ms"),
                      http_status=None if failure is None else failure.http_status, identity_check=identity,
                      identity_source=None if not sent or observed is None else (
                          IDENTITY_SOURCE[profile["provider"]] if self.live else "dry-run-mock"),
                      settings_echo=echo, cache_write_input_tokens=written,
                      provider_reported_cost_usd=extra["provider_reported_cost_usd"],
                      response_fingerprint=getattr(outcome, "fingerprint", None) if sent else None,
                      provider_cost_check=cost_check)
        if result and cost_check == "over-list":
            return self._end(base, "completed", ROUTER_COST_STOPS[cost_check],
                             f"the provider-reported cost ${spend['usd']:.6f} is above the list-rate charge, so it is "
                             "settled at the reported figure; the answer is kept privately, not scored, and the "
                             "profile stops", score=None, **common)
        if result and cost_check == "unknown" and not cm.is_router(profile):
            return self._end(base, "completed", ROUTER_COST_STOPS[cost_check],
                             "the answer carries no valid provider-reported cost, so the call is unreconciled (its "
                             "spend is the list-rate figure); the answer is kept privately, not scored, and the "
                             "profile stops pending reconciliation", score=None, **common)
        if result and cost_check in ROUTER_COST_STOPS:
            return self._end(base, "completed", ROUTER_COST_STOPS[cost_check],
                             "the router's provider-reported cost is "
                             + ("missing, malformed, or 0 for nonzero tokens" if cost_check == "unknown" else
                                f"over its per-call ceiling of ${profile['price']['per_call_ceiling_usd']:.2f}")
                             + "; the answer is kept privately, not scored, and the profile stops",
                             score=None, **common)
        if result:
            scored, error = self._score(result.text)
            if error is not None:
                return self._end(base, "completed", "unscorable",
                                 f"the scorer raised {type(error).__name__}; the answer is kept privately",
                                 score=None, **common)
            return self._end(base, "completed", None, None, score=scored, **common)
        return self._end(base, failure.status, failure.reason, str(failure), **common)

    def guard_evidence(self, header) -> None:
        """Refuse to start over evidence this private directory has no journal for.

        Evidence without a journal means another private directory (or a deleted journal):
        starting afresh would re-send every cell and overwrite the exported record.
        """
        existing = self.evidence_dir / "run.json"
        if not existing.exists():
            return
        try:
            found = json.loads(existing.read_text(encoding="utf-8")).get("run_id")
        except (OSError, ValueError, AttributeError):
            found = None
        if header is None:
            raise RunRefused(f"{self.evidence_dir} already holds evidence for run {found!r} but this private "
                             f"directory has no journal for {self.run_id!r}; resume with the private directory "
                             "that holds it, or start a new run id with a new evidence directory")
        if found != self.run_id:
            raise RunRefused(f"{self.evidence_dir} holds evidence for run {found!r}, not {self.run_id!r}")

    def run(self) -> dict:
        with self.journal.locked():  # a second process on this run id refuses until this one ends
            return self._run_locked()

    def _run_locked(self) -> dict:
        header = self.journal.first("run-start")
        self.guard_evidence(header)
        if header is None:
            if self.journal.events:  # the runner writes its run-start first: these rows belong to no run
                raise RunRefused("run journal line 1 is not a run-start, and the journal has no run-start; it is kept "
                                 "as found and the run cannot resume")
            header = {"event": "run-start", "run_id": self.run_id, "mode": "live" if self.live else "dry-run",
                      "manifest_id": self.manifest["manifest_id"], "manifest_sha256": self.manifest["manifest_sha256"],
                      "smoke": self.smoke, "started_at": self.wall_fn().isoformat()}
            self.journal.append(header)
        else:
            self._check_run_start(header, "resume")
            self.validate_journal()  # before anything is sent, appended or written
        with self.journal.reading(header, "resumed"):
            run_start = _instant_of(header["started_at"])
        ends = self.journal.ends()
        for cell_id, start in self.journal.starts().items():
            if cell_id not in ends:
                with self.journal.reading(start, "resumed"):
                    ends[cell_id] = self._record_interrupted(start)
        totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0}
        for end in ends.values():
            with self.journal.reading(end, "resumed"):
                settled = _settled(end)
                for name in totals:
                    totals[name] += settled[name]
        self._provider_stops()  # every row a stop check reads, read once before any cell is sent
        self._profile_stops()
        try:
            self._run_cells(ends, totals, run_start)
        except KeyboardInterrupt:
            self.export()  # the interrupted cell is already journaled; the evidence says so
            raise
        return self.export()

    def _journal_end(self, run_id, cell_id, charge: dict):
        """The end a reservation's run journaled for its cell; None when that journal records no end after the start
        carrying `charge` (the reserve's nonce and the ledger's identity), so another incarnation of the run id never
        settles it; RECOVERY_UNAVAILABLE when the journal cannot be read or trusted (see _read_other_journal) or the
        end is malformed. Either way the reservation stays charged in full; an unavailable recovery also holds an
        OpenRouter allowance at once (GPT round 8 of #195, F1, F2; round 10, P2)."""
        if type(run_id) is not str or type(cell_id) is not str:
            return RECOVERY_UNAVAILABLE
        if run_id == self.run_id:
            events = self.journal.events
        else:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}", run_id):
                return RECOVERY_UNAVAILABLE
            try:
                events = self._read_other_journal(run_id)
            except Exception:  # noqa: BLE001 - an unreadable or untrustworthy journal settles nothing, and holds
                return RECOVERY_UNAVAILABLE
        if not all(_journal_record(event) for event in events):
            return RECOVERY_UNAVAILABLE  # a row that is not a journal record: the journal cannot be trusted
        started = False
        for event in events:
            if event.get("cell_id") != cell_id:
                continue
            if event.get("event") == "start":
                started = event.get("charge") == charge
            elif event.get("event") == "end" and started:
                return event if _well_formed_end(event) else RECOVERY_UNAVAILABLE
        return None

    def _read_other_journal(self, run_id: str) -> list:
        """Another run's journal events, read through descriptors: the guarded private root, then the run directory
        beneath it and the journal beneath that, each opened without following a symlink (so the file read is the
        one under the directory checked); it must be a regular file no larger than MAX_JOURNAL_BYTES, opened
        non-blocking so a FIFO is refused, not waited on. Raises on anything else (GPT round 9 of #195, P2)."""
        self._guard(self.private_root)
        flags = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
        root = os.open(self.private_root, flags)
        try:
            run = os.open(run_id, flags, dir_fd=root)
            try:
                fd = os.open("journal.jsonl", os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_CLOEXEC", 0), dir_fd=run)
            finally:
                os.close(run)
        finally:
            os.close(root)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JOURNAL_BYTES:
                raise ValueError("not a bounded regular journal")
            data = handle.read(MAX_JOURNAL_BYTES + 1)
        if len(data) > MAX_JOURNAL_BYTES:
            raise ValueError("journal exceeds its bound")
        return [json.loads(line) for line in data.decode("utf-8").splitlines()]

    def ledger(self, provider: str, record: dict) -> AuthorizationLedger:
        return AuthorizationLedger(self.private_root, provider, self.manifest["manifest_sha256"],
                                   record["approved_at"], self._guard)

    def _provider_stops(self) -> dict:
        """provider -> the journaled end that stopped it: a 401/402/403 before any answered cell of that
        provider in this run id. Read from the journal, so a resume keeps the stop."""
        stops, answered = {}, set()
        for event in self.journal.events:
            with self.journal.reading(event, "read for provider stops"):
                self._provider_stop_row(event, stops, answered)
        return stops

    def _provider_stop_row(self, event: dict, stops: dict, answered: set) -> None:
        if event["event"] == "end":
            provider = event["provider"]
            profile = self.profiles.get(event.get("profile_id"))
            if (provider not in stops and profile is not None and self._reconciled(profile)
                    and self._cost_check_of(event) in SHARED_ALLOWANCE_STOPS):
                # an unreconciled or over-list cost: the provider's other profiles share the key and the
                # authorization's allowance, which may be understated, so all of them stop (GPT round 7 of #195)
                stops[provider] = event
            elif answered_cell(event):
                answered.add(provider)
            elif (event.get("http_status") in STOP_HTTP_STATUSES and provider not in answered
                  and provider not in stops):
                stops[provider] = event

    def _profile_stops(self) -> dict:
        """profile id -> the journaled end that stopped it: an HTTP 400/404/422 before any answered cell of that
        profile, or an answer from another model (identity-mismatch) at any time. Read from the journal, so a
        resume keeps the stop."""
        stops, answered = {}, set()
        for event in self.journal.events:
            with self.journal.reading(event, "read for profile stops"):
                if event["event"] != "end" or event["profile_id"] in stops:
                    continue
                pid = event["profile_id"]
                if (event.get("identity_check") == "mismatch" or self._cost_check_of(event) in ROUTER_COST_STOPS
                        or event.get("reason_code") in ROUTER_COST_STOPS.values()
                        or (event["provider"] == "gemini" and event.get("reason_code") == "input-ceiling-exceeded")):
                    stops[pid] = event
                elif answered_cell(event):
                    answered.add(pid)
                elif event.get("http_status") in PROFILE_STOP_HTTP_STATUSES and pid not in answered:
                    stops[pid] = event
        return stops

    @staticmethod
    def _profile_stop_reason(profile_id: str, stopped: dict) -> str:
        if stopped.get("identity_check") == "mismatch":
            why = "answered as a model, or from an endpoint, other than the requested one (identity-mismatch)"
        elif stopped.get("reason_code") == "input-ceiling-exceeded":
            why = "reported input usage above the qualified ceiling (input-ceiling-exceeded)"
        elif stopped.get("provider_cost_check") == "over-list" or stopped.get("reason_code") == \
                "provider-cost-over-list":
            why = ("reported a cost above its list-rate charge, settled at the reported figure "
                   "(provider-cost-over-list)")
        elif stopped.get("provider_cost_check") == "over-ceiling" or stopped.get("reason_code") == \
                "provider-cost-over-ceiling":
            why = "reported a cost over its per-call ceiling (provider-cost-over-ceiling)"
        elif (stopped.get("provider_cost_check") == "unknown" or stopped.get("reason_code") == "provider-cost-unknown"
              or stopped.get("status") == "interrupted"):
            why = ("returned no valid provider-reported cost (a router's only price basis; for a priced OpenRouter "
                   "profile, an unreconciled call) (provider-cost-unknown)")
        else:
            why = (f"returned HTTP {stopped['http_status']} before any of its cells was answered (a bad or "
                   "unsupported model id, a malformed request, or a rate limit or exhausted quota)")
        return _fit(f"the profile is stopped for this run and this cell was not sent: it {why}. Profile, then cell: ",
                    f"{profile_id} on {stopped.get('cell_id')}")

    def _run_cells(self, ends, totals, run_start) -> None:
        stop = None
        for cell in self.schedule:
            cell_id = self._cell_id(cell)
            if cell_id in ends:
                continue
            base = self._base(cell)
            if stop is not None:
                self._end(base, "not-run", f"limit-{stop}", f"run limit {stop} stopped the plan before this cell")
                continue
            profile = self.profiles[cell["profile_id"]]
            now = self.wall_fn()
            if profile["identity_status"] == "unresolved":
                self._end(base, "refused", "unresolved-model", "model identity is unresolved in the manifest")
                continue
            stopped = self._provider_stops().get(profile["provider"])
            if stopped is not None:
                self._end(base, "refused", "provider-stopped",
                          provider_stop_reason(profile["provider"], stopped, self._cost_check_of(stopped)))
                continue
            profile_stop = self._profile_stops().get(profile["profile_id"])
            if profile_stop is not None:
                self._end(base, "refused", "profile-stopped", self._profile_stop_reason(profile["profile_id"],
                                                                                         profile_stop))
                continue
            if self.smoke and cell_id not in self.smoke_cells:
                self._end(base, "not-run", "smoke-only",
                          "smoke run: only the first scheduled cell of each profile is sent")
                continue
            if self.live:
                egress = self.private_egress_problem(profile)
                if egress:  # before every other live check: a held-out set never leaves without the approval
                    self._end(base, "refused", "private-egress", egress)
                    continue
                blockers = self.live_blockers(profile, now)
                if blockers:
                    self._end(base, "refused", "live-preconditions", blockers_reason(blockers))
                    continue
            transport = self._transport_for(profile)
            if isinstance(transport, ct.TransportFailure):
                self._end(base, "refused", transport.reason, str(transport))
                continue
            prompt = cp.render_prompt(self.bodies[cell["order_condition"]], cell_id)
            try:
                cp.guard_sealed(prompt, self.key)
            except cp.PacketError as error:
                self._end(base, "refused", "sealed-key", str(error))
                continue
            _, row = price_row(self.manifest, profile, self.root)
            in_bound = len(prompt.encode("utf-8"))
            out_bound = profile["settings"]["max_output_tokens"]
            reservation = {"input_tokens": in_bound, "output_tokens": out_bound,
                           "usd": (profile["price"]["per_call_ceiling_usd"] if cm.is_router(profile)
                                   else _reservation_usd(row, in_bound, out_bound))}
            elapsed = (now - run_start).total_seconds()
            stop = guard_limits(self.manifest["run_limits"], totals, reservation, elapsed)
            if stop is not None:
                self._end(base, "not-run", f"limit-{stop}", f"run limit {stop} stopped the plan before this cell")
                continue
            ledger = nonce = None
            if self.live:
                # the allowance spans every run id charged to this authorization, not this run alone. The record
                # charged is read and checked here again, against the clock read now, not at the cell's start: a
                # record changed or expired after the cell's checks is refused rather than charged and sent (GPT on
                # 64632e9, F1; on 90c911a, F1).
                try:
                    record = self.authorized_record(profile, self.wall_fn())
                except ct.TransportFailure as error:
                    self._end(base, "refused", "live-preconditions",
                              blockers_reason([Blocker(REMEDY_AUTHORIZATION, str(error))],
                                              lead="the authorization no longer passed at the reservation"))
                    continue
                # the run key's limit and workspace against the record charged (the key read is cached per run)
                key_problems = self._openrouter_key_problems(record) if profile["provider"] == "openrouter" else []
                if key_problems:
                    self._end(base, "refused", "live-preconditions",
                              blockers_reason(key_problems, lead="the authorization no longer passed at the reservation"))
                    continue
                ledger = self.ledger(profile["provider"], record)
                try:  # the same record, checked again inside the ledger lock: waiting for it can outlive the record
                    holds = profile["provider"] == "openrouter"
                    nonce, spent = ledger.reserve(
                        record, self.run_id, cell_id, reservation["usd"],
                        current=lambda: self.check_record(profile, record, self.wall_fn()),
                        journal_end=self._journal_end, now=self.wall_fn(),
                        stale_after=(timedelta(seconds=self.manifest["run_limits"]["per_call_timeout_s"] + 60)
                                     if holds else None))
                except ct.TransportFailure as error:
                    self._end(base, "refused", "live-preconditions",
                              blockers_reason([Blocker(REMEDY_AUTHORIZATION, str(error))],
                                              lead="the authorization no longer passed when the spend ledger was "
                                                   "locked"))
                    continue
                if spent is not None and spent.get("hold"):
                    self._end(base, "refused", "authorization-hold", hold_refusal(profile["provider"], spent["hold"]))
                    continue
                if spent is not None:
                    self._end(base, "refused", "authorization-allowance",
                              f"the {profile['provider']} authorization's call or spend allowance is exhausted "
                              f"({spent['calls']} calls, ${spent['usd']:.4f} charged across its runs)")
                    continue
            end = self._call(cell, base, profile, transport, prompt, reservation, row,
                             charge=ledger.charge(nonce) if ledger is not None else None)
            settled = _settled(end)
            if ledger is not None:
                check = end.get("provider_cost_check")
                ledger.settle(self.run_id, cell_id, nonce, settled["calls"], settled["usd"],
                              hold=check if check in SHARED_ALLOWANCE_STOPS and self._reconciled(profile) else None)
            for name in totals:
                totals[name] += settled[name]

    # -- re-score

    def _raw_text(self, end: dict):
        """The answer text of a journaled cell, from its private raw file, checked against the journaled sha256."""
        path = self.run_dir / "raw" / f"{end['cell_id']}.json"
        self._guard(path.parent)
        try:
            fd = _open_private(path, os.O_RDONLY)
        except FileNotFoundError:
            raise RunRefused(f"the raw response for {end['cell_id']} is missing; nothing is re-scored") from None
        with os.fdopen(fd, "rb") as handle:
            data = handle.read()
        if hashlib.sha256(data).hexdigest() != end["raw_sha256"]:
            raise RunRefused(f"the raw response for {end['cell_id']} does not match its journaled sha256; nothing "
                             "is re-scored")
        return json.loads(data.decode("utf-8")).get("text")

    def rescore(self, key_path: Optional[Path] = None, key_sha256: Optional[str] = None) -> dict:
        """Re-score every completed cell from its private raw file with the current scorer and a pinned key.

        The key defaults to the manifest's (path and sha256); another key needs its sha256. Writes
        `cells-rescore-<utc>.jsonl` and `report-rescore-<utc>.md` next to the original evidence, which is never
        rewritten. Builds no transport and contacts no provider. Cells recorded unscored on purpose
        (identity-mismatch) stay unscored; every raw file is checked against its journaled sha256 first.
        """
        private_key = False
        if key_path is None:
            key_path = cm.pinned_path(self.manifest["answer_key"], self.root, self._pin_env)
            key_sha256 = self.manifest["answer_key"]["sha256"]
            private_key = "private_path" in self.manifest["answer_key"]
        elif not key_sha256:
            raise RunRefused("a re-score key other than the manifest's needs --key-sha256: it is pinned by digest")
        try:
            key = cp.load_key(Path(key_path), key_sha256, private=private_key or self.private_set)
        except cp.PacketError as error:
            raise RunRefused(f"re-score key refused: {error}") from None
        if not self.journal.path.exists():  # before the lock, which would create an empty journal
            raise RunRefused(f"no journal for run {self.run_id!r} in this private directory; nothing to "
                             "re-score")
        with self.journal.locked():  # never while a run on this id is writing
            header = self.journal.first("run-start")
            self._check_run_start(header, "re-score", follow_mode=True)
            self.validate_journal()  # the journaled rows as exported, before any is re-scored
            if not self._evidence_explicit:
                self.evidence_dir = Path(self._default_evidence(header["mode"] == "live"))
            existing = self.evidence_dir / "run.json"
            try:
                found = json.loads(existing.read_text(encoding="utf-8")).get("run_id")
            except (OSError, ValueError, AttributeError):
                found = None
            if found != self.run_id:
                raise RunRefused(f"{self.evidence_dir} holds no exported evidence for {self.run_id!r}; a re-score "
                                 "writes next to it")
            try:
                lines = (self.evidence_dir / "cells.jsonl").read_text(encoding="utf-8").splitlines()
                exported = {c["cell_id"]: c.get("raw_sha256") for c in (json.loads(x) for x in lines if x.strip())}
            except (OSError, ValueError, KeyError, TypeError):
                raise RunRefused(f"{self.evidence_dir}/cells.jsonl is unreadable; nothing is re-scored") from None
            detail = None  # a private run's per-case detail, passed to the report in memory
            cells, rescored, journaled = [], 0, sorted(self.journal.ends().values(), key=lambda e: e["sequence"])
            for end in journaled:
                with self.journal.reading(end, "re-scored"):
                    if (end["status"] == "completed" and end.get("reason_code") in (None, "unscorable")
                            and end.get("raw_sha256")):
                        # the raw file must match the journal (checked in _raw_text) and the exported, committed
                        # cells.jsonl: a raw file and journal rewritten together still disagree with the export
                        if exported.get(end["cell_id"]) != end["raw_sha256"]:
                            raise RunRefused(f"the raw response for {end['cell_id']} does not match the raw_sha256 "
                                             "in the exported cells.jsonl (or the cell is not exported); nothing is "
                                             "re-scored")
                        scored, error = self._score_with(self._raw_text(end), key)
                        end = {**end, "score": scored, "reason_code": None if error is None else "unscorable",
                               "reason": None if error is None else
                               f"the scorer raised {type(error).__name__} on re-score; the answer is kept privately"}
                        rescored += 1
                    cells.append(guard_export(end))
                    if self.private_set and (end.get("score") or {}).get("cases"):
                        detail = detail or {}
                        detail[end["cell_id"]] = end["score"]["cases"]
        scan = None
        if self.private_set:
            scan = self.private_text()
            cells = scan.scrub([strip_case_detail(c) for c in cells])
        stamp = self.wall_fn().strftime("%Y%m%dT%H%M%SZ")
        cells_path = self.evidence_dir / f"cells-rescore-{stamp}.jsonl"
        report_path = self.evidence_dir / f"report-rescore-{stamp}.md"
        if cells_path.exists() or report_path.exists():
            raise RunRefused(f"a re-score stamped {stamp} already exists; it is never overwritten")
        shown = Path(key_path)
        with contextlib.suppress(ValueError):
            shown = shown.resolve().relative_to(self.root.resolve())
        note = (f"> **Re-score** at {self.wall_fn().isoformat()}: {rescored} completed cell(s) re-scored from their "
                f"private raw responses (each checked against its journaled sha256) with the current scorer and "
                f"the answer key `{shown.name}` (`{key_sha256}`). The original `report.md` and `cells.jsonl` are "
                "unchanged, and no provider was contacted. Cells recorded unscored on purpose "
                "(`identity-mismatch`) stay unscored."
                + (f" Private task set: {scan.count} exported string(s) that matched private task text were "
                   f"redacted (`{REDACTED}`)." if scan is not None else ""))
        body = "".join(json.dumps(c, sort_keys=True) + "\n" for c in cells)
        report = self._report(journaled, self.evidence_dir, cells=cells, note=note, case_detail=detail)
        if scan is not None:
            backstop = self.private_text()
            report = backstop.scrub_text(report)
            if backstop.count:
                report += f"\n> {backstop.count} further string(s) in this report were redacted.\n"
        cells_path.write_text(body, encoding="utf-8")
        report_path.write_text(report, encoding="utf-8")
        return {"run_id": self.run_id, "rescored": rescored, "key_sha256": key_sha256,
                "cells": str(cells_path), "report": str(report_path)}

    # -- export

    def export(self) -> dict:
        """Write the tracked-evidence projection: whitelisted metadata only.

        Every file is built, the report included, in a staging directory beside the evidence; the evidence directory
        is written only once the whole build succeeded, so a row no validator caught leaves no partial evidence (GPT
        round 14 of #195, F2)."""
        self._check_run_start(self.journal.first("run-start"), "export")
        self._check_rows("exported")  # the rows resume and re-score refuse, refused here too (#317 review)
        exported_at = self.wall_fn().isoformat()
        self.evidence_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{self.evidence_dir.name}.export-", dir=self.evidence_dir.parent))
        try:
            run = self._build_evidence(staging, exported_at)
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            for name in EVIDENCE_FILES:
                os.replace(staging / name, self.evidence_dir / name)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return run

    def validate_journal(self) -> None:
        """The read-only pass a resume and a re-score run first, before anything is sent, appended or written. It
        reads every row the way the run will (GPT round 15 of #195, F2):
        - each start and end names a cell of this run's schedule (its cell id, and a start's cell exactly as
          scheduled; an end's profile and sequence those of its cell), at most one start and one end per cell, so a
          cell is never re-sent because its rows name another;
        - each unfinished start's interrupted end is built in memory, as resume would journal it;
        - the totals and the provider and profile stop scans are read;
        - the exact export projection of the journal with those ends (each end's exported cell, its attribution
          rebuilt, the private scan, the report) is built in a private scratch directory that is then removed.
        A row the load checks did not catch refuses here with its line."""
        header = self.journal.first("run-start")
        if header is None:
            return
        self._check_rows()
        ends = self.journal.ends()
        try:
            for cell_id, start in self.journal.starts().items():
                if cell_id not in ends:
                    with self.journal.reading(start, "resumed"):
                        ends[cell_id] = self._record_interrupted(start, journal=False)
                        self.journal.sources[id(ends[cell_id])] = start
            for end in ends.values():
                with self.journal.reading(end, "resumed"):
                    _settled(end)
            self._provider_stops()
            self._profile_stops()
            self._guard(self.run_dir)
            scratch = Path(tempfile.mkdtemp(prefix=".validate-", dir=self.run_dir))
            try:
                self._build_evidence(scratch, header["started_at"], ends=list(ends.values()))
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
        finally:
            self.journal.sources.clear()

    def _check_run_start(self, header, use: str, follow_mode: bool = False) -> None:
        """The journal's identity, checked by resume, export and re-score through this one function (#317 review):
        a run-start whose run_id, manifest_id and manifest_sha256 are this runner's (every run-start the runner
        wrote carries all three), and, unless `follow_mode` (re-score, which sends nothing and takes the run's mode
        and smoke from the journal), the same mode and smoke setting (a run-start without smoke predates --smoke and
        is a full run)."""
        if header is None:
            raise RunRefused(f"no journal for run {self.run_id!r} in this private directory; nothing to {use}")
        if (header.get("run_id"), header.get("manifest_id"), header["manifest_sha256"]) != (
                self.run_id, self.manifest["manifest_id"], self.manifest["manifest_sha256"]):
            raise RunRefused(f"this run id was started with a different manifest digest, manifest id or run id; "
                             f"nothing to {use}: start a new run")
        if follow_mode:
            return
        if header["mode"] != ("live" if self.live else "dry-run"):
            raise RunRefused(f"this run id was started as a {header['mode']} run; a live run and a dry run never "
                             f"share a run id: nothing to {use}")
        if bool(header.get("smoke", False)) != self.smoke:
            raise RunRefused(f"this run id was started {'as' if header.get('smoke') else 'without'} --smoke; a "
                             "smoke run and a full run never share a run id: start a new run id")

    def _scheduled_fields(self, cell: dict) -> dict:
        """The value of every SCHEDULED_FIELDS path for a scheduled cell, computed as the runner computes it."""
        base, profile = self._base(cell), self.profiles[cell["profile_id"]]
        try:
            prompt = cp.render_prompt(self.bodies[cell["order_condition"]], base["cell_id"])
        except cp.PacketError:
            # a cell id longer than a prompt can carry (a legal manifest can schedule one): the runner refuses or
            # skips such a cell before it renders a prompt, so no row it writes holds a digest, and one that does
            # is refused (break test of #317 at ef33246, H1)
            prompt = None
        values = {"cell": cell, "prompt_sha256": prompt and hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                  "attribution.run_id": self.run_id, "attribution.task_id": base["cell_id"],
                  "attribution.policy_sha256": base["packet_sha256"], "attribution.requested_model": profile["model"],
                  "attribution.settings": self._settings_record(profile), "attribution.clock": "utc+monotonic",
                  "attribution.boundary": "transport"}
        values.update({k: base[k] for k in SCHEDULED_FIELDS["end"] if "." not in k and k != "prompt_sha256"})
        return values

    def _check_rows(self, use: str = "resumed") -> None:
        """One run-start, first; each start and end on a cell of this run's schedule, exactly, and once among the rows
        read from the file. Run by validate_journal and by export, so a saved row that names another cell never
        reaches the evidence. A second row this process appended itself is the runner's own re-send, which the
        no-resend guard stops and its tests pin; export does not refuse it, so that run's record is kept."""
        for number, event in enumerate(self.journal.events, 1):
            if (number == 1) != (event["event"] == "run-start"):
                raise RunRefused(f"run journal line {number} {'is not' if number == 1 else 'is a second'} run-start; "
                                 "the runner writes one, first, so the journal is kept as found and the run cannot "
                                 "resume")
        scheduled = {self._cell_id(cell): cell for cell in self.schedule}
        seen = set()
        starts = {}
        for index, event in enumerate(self.journal.events):
            if event["event"] == "run-start":
                continue
            with self.journal.reading(event, use):
                cell = scheduled.get(event["cell_id"])
                if cell is None:
                    raise RunRefused("its cell id is not a cell of this run's schedule")
                kind, expected = event["event"], self._scheduled_fields(cell)
                if kind == "start":
                    starts[event["cell_id"]] = event
                elif _field(event, "attribution.boundary") == "pre-dispatch-marker":
                    # An explicitly uncertain recovery end must name an earlier, durable journal start.
                    # Legacy transport ends (including interrupted ones) retain their original values.
                    start = starts.get(event["cell_id"])
                    if (start is None or event["status"] != "interrupted" or not event["sent"]
                            or _field(event, "attribution.started_at") != _instant_of(start["started_at"]).isoformat()):
                        raise RunRefused("its pre-dispatch-marker attribution is not an interrupted end for "
                                         "its prior journal start")
                    expected.update({"attribution.boundary": "pre-dispatch-marker", "attribution.clock": "utc"})
                for path in SCHEDULED_FIELDS[kind]:
                    value = _field(event, path)
                    if value is _ABSENT or (value is None and (kind, path.split(".")[0]) in NULLABLE_SCHEDULED):
                        continue  # a legacy row without it, or a cell refused before it was sent
                    if json.dumps(value, sort_keys=True) != json.dumps(expected[path], sort_keys=True):
                        raise RunRefused(f"its {path} is not the one the runner writes for the cell its cell id "
                                         "schedules")
                if (event["event"], event["cell_id"]) in seen and index < self.journal.loaded:
                    raise RunRefused(f"it is a second {event['event']} for its cell")
                seen.add((event["event"], event["cell_id"]))

    def _build_evidence(self, directory: Path, exported_at: str, ends: Optional[list] = None) -> dict:
        """Write run.json, cells.jsonl, attribution.jsonl and report.md into `directory`, from the journal's ends (or
        `ends`); returns the run record."""
        ends = sorted(self.journal.ends().values() if ends is None else ends, key=lambda e: e["sequence"])
        header = self.journal.first("run-start")
        cells, records = [], []
        for end in ends:
            with self.journal.reading(end, "exported"):
                cells.append(guard_export(end))
                if end["attribution"] is not None:
                    records.append(ua.export([end["attribution"]])[0])
        scan = detail = None
        if self.private_set:  # before any file is written: no per-case detail, no string echoing the cases
            scan = self.private_text()
            detail = self._case_detail(ends)
            cells = scan.scrub([strip_case_detail(c) for c in cells])
            records = [scan.scrub_record(r) for r in records]
        counts = {s: sum(1 for e in ends if e["status"] == s) for s in STATUSES}
        prices = {}
        for profile in self.manifest["profiles"]:
            revision, row = price_row(self.manifest, profile, self.root)
            prices[profile["profile_id"]] = {
                "price_revision": revision, "sheet": (profile["price"] or {}).get("sheet"), "row": row}
            if cm.is_router(profile):
                prices[profile["profile_id"]].update(
                    {k: profile["price"][k] for k in ("basis", "verifiable", "per_call_ceiling_usd")})
        run = {"schema_version": 1, "run_id": self.run_id, "mode": header["mode"],
               "smoke": bool(header.get("smoke", False)),
               "manifest_id": self.manifest["manifest_id"], "manifest_sha256": self.manifest["manifest_sha256"],
               "task_set_sha256": self.manifest["task_set"]["sha256"],
               "answer_key_sha256": self.manifest["answer_key"]["sha256"],
               "started_at": header["started_at"], "exported_at": exported_at,
               "planned_cells": len(self.schedule), "recorded_cells": len(ends),
               "complete": len(ends) == len(self.schedule), "status_counts": counts,
               "repeats": self.manifest["repeats"],
               # the key's aggregate shape, from the key the run started with: the report's denominators and case
               # counts when no cell was scored (a private key is never readable from the evidence)
               "key_dimension_totals": cp.dimension_totals(self.key),
               "key_dimension_cases": cp.dimension_case_counts(self.key),
               "order_conditions": [o["id"] for o in self.manifest["order_conditions"]],
               "profiles": [{**{k: p[k] for k in ("profile_id", "provider", "model", "identity_status", "settings",
                                                   "local")},
                             **({k: p[k] for k in ("kind", "expected_observed_model")} if cm.is_router(p) else {})}
                            for p in self.manifest["profiles"]],
               "exhibit": self.manifest.get("exhibit"),
               "prices": prices, "run_limits": self.manifest["run_limits"],
               "harness": self.manifest["harness"], "protocol": self.manifest["protocol"],
               "clock": "utc+monotonic", "boundary": "transport",
               "private_raw_responses": "kept outside the repository; only their sha256 is exported",
               "private_task_set": self.private_set}
        if scan is not None:
            run = scan.scrub(run)
            run["private_text_redactions"] = scan.count
        def write(name: str, text: str) -> None:
            (directory / name).write_text(text, encoding="utf-8")
        write("run.json", json.dumps(run, indent=1, sort_keys=True) + "\n")
        write("cells.jsonl", "".join(json.dumps(c, sort_keys=True) + "\n" for c in cells))
        write("attribution.jsonl", ua.to_jsonl(records))
        report = self._report(ends, directory, case_detail=detail)
        if scan is not None:  # a backstop: the report is built from scanned evidence and the harness's own text
            backstop = self.private_text()
            report = backstop.scrub_text(report)
            if backstop.count:
                run["private_text_redactions"] += backstop.count
                write("run.json", json.dumps(run, indent=1, sort_keys=True) + "\n")
                report = self.private_text().scrub_text(self._report(ends, directory, case_detail=detail))
        write("report.md", report)
        return run

    def _report(self, ends: list, directory: Path, **options) -> str:
        """The report for `directory`. A failure to build it is a refusal: it names the journal line of the first
        end whose cell alone fails it (a row no validator caught), else the run, and nothing is written."""
        try:
            import comparison_report as cr
        except ImportError:
            from tools import comparison_report as cr
        try:
            return cr.build_report(directory, **options)
        except ROW_ERRORS as error:
            cells = options.get("cells")
            for index, end in enumerate(ends):
                one = dict(options, cells=[cells[index] if cells is not None else guard_export(end)])
                with self.journal.reading(end, "reported"):
                    cr.build_report(directory, **one)
            raise RunRefused(f"the report cannot be built from this run's journal ({type(error).__name__}); it is "
                             "kept as found and nothing is written") from None


def render_manual(manifest_path: Path, order_id: str, cell_id: str, root: Path = REPO_ROOT) -> str:
    """The exact prompt a harness cell with this id and order condition would send, for a manual arm.

    Built as the runner builds it (cell header + the order condition's packet body) and passed through the
    sealed-key guard. No key is printed, nothing is sent and nothing is recorded.
    """
    manifest, checked = cm.load_manifest(Path(manifest_path), root)
    orders = {o["id"]: o for o in manifest["order_conditions"]}
    if order_id not in orders:
        raise RunRefused(f"order condition must be one of {sorted(orders)}")
    body = cp.render_body(checked["tasks"], orders[order_id]["case_order"], checked["policy"])
    prompt = cp.render_prompt(body, cell_id)
    key = cp.load_key(cm.pinned_path(manifest["answer_key"], root), manifest["answer_key"]["sha256"],
                      private="private_path" in manifest["answer_key"])
    return cp.guard_sealed(prompt, key)


def guard_export(end: dict) -> dict:
    """A cell's tracked projection: whitelisted fields, short strings, score counts only."""
    cell = {k: end.get(k) for k in CELL_EXPORT_FIELDS}
    cell["status"] = end["status"]
    for name, value in cell.items():
        if isinstance(value, str) and len(value) > 300:
            raise RunRefused(f"export field {name} is too long to be metadata")
    if cell["score"] is not None:
        score = cell["score"]
        cell["score"] = {"dimensions": score["dimensions"], "envelope": score["envelope"],
                         "mismatch_ids": score["mismatch_ids"]}
        if "cases" in score:  # per-case counts only, for the case-clustered intervals
            cell["score"]["cases"] = score["cases"]
    return cell


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Frozen model comparison runner (dry run unless --live)")
    parser.add_argument("command", choices=["run", "preflight", "rescore", "render"])
    parser.add_argument("--manifest", type=Path, default=cm.MANIFEST_PATH)
    parser.add_argument("--live", action="store_true", help="send real provider requests (needs keys and "
                        "qualified authorization records)")
    parser.add_argument("--private-dir", type=Path, default=None)
    parser.add_argument("--evidence-dir", type=Path, default=None)
    parser.add_argument("--run-id", default=None, help="resume this run id (never re-sends a recorded cell)")
    parser.add_argument("--smoke", action="store_true", help="send only the first scheduled cell of each resolved "
                        "profile; the evidence and report say smoke")
    parser.add_argument("--key", type=Path, default=None, help="rescore: an answer key other than the manifest's")
    parser.add_argument("--key-sha256", default=None, help="rescore: that key's sha256 (required with --key)")
    parser.add_argument("--order", default="canonical", help="render: the order condition (default canonical)")
    parser.add_argument("--cell-id", default=None, help="render: the cell id the prompt's header names")
    args = parser.parse_args(argv)
    if args.command == "render":
        try:
            sys.stdout.write(render_manual(args.manifest, args.order, args.cell_id or ""))
        except (RunRefused, cm.ManifestError, cp.PacketError) as error:
            print(f"comparison_runner: REFUSED - {error}", file=sys.stderr)
            return 2
        return 0
    if args.command == "rescore" and not args.run_id:
        print("comparison_runner: REFUSED - rescore needs --run-id", file=sys.stderr)
        return 2
    try:
        runner = Runner(manifest_path=args.manifest, live=args.live, private_dir=args.private_dir,
                        evidence_dir=args.evidence_dir, run_id=args.run_id, smoke=args.smoke)
        if args.command == "preflight":
            print(json.dumps(runner.preflight(), indent=1))
            return 0
        if args.command == "rescore":
            print(json.dumps(runner.rescore(key_path=args.key, key_sha256=args.key_sha256), indent=1))
            return 0
        summary = runner.run()
    except KeyboardInterrupt:
        print("comparison_runner: interrupted; the in-flight cell is recorded as interrupted", file=sys.stderr)
        return 130
    except (RunRefused, cm.ManifestError, cp.PacketError, ua.AttributionError) as error:
        print(f"comparison_runner: REFUSED - {error}", file=sys.stderr)
        return 2
    print(json.dumps({k: summary[k] for k in ("run_id", "mode", "smoke", "planned_cells", "recorded_cells",
                                              "complete", "status_counts")}, indent=1))
    print(f"evidence: {runner.evidence_dir}\nprivate raw responses: {runner.run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
