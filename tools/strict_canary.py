#!/usr/bin/env python3
"""Strict-mode canary — self-prove the stale-base refusal, the way the onboarding
proof self-proves the hook path.

Why this exists
---------------
Layer 3 of the protection stack is server-side: branch protection on `main`
requires the `regression-gate` check *and* strict mode, so a pull request whose
base moved after its check ran must re-run the gate before it can merge. That
property was proved once by hand on 2026-10-11 — marker `edc782f`, refusal,
refresh `35d36ca`, revert `ef2aff1`, recorded in docs/PROJECT_COMPLETION.md §6b
— and nothing has re-proved it since. A protection setting is configuration: it
can be switched off, and a switch verified only in prose is a switch nobody is
watching.

What one run does
-----------------
Everything happens on a throwaway branch and pull request. At the end, on every
path, the probe closes its own pull request and deletes the branch while it can
show the branch is still its own (step 6); otherwise it leaves the branch for
manual cleanup and reports it:

1. Build a disposable marker commit on an older commit of `main` and create the
   throwaway branch at it. The head is then *behind* `main` while still carrying
   a commit `main` lacks — a plain ancestor head cannot be used, because GitHub
   refuses to open a pull request with no commits between base and head.
   The branch name must be free first (a branch already there exits 3 and is
   left untouched). The marker commit is made with the git data API before the
   ref, with a nonce only this invocation knows, so its sha is this run's own;
   the ref is created at it and read until it is seen there. The compare below
   names that commit rather than the branch. The older commit is one with the
   tip's .github/workflows; when none has them (after a merge that changed
   them), the marker commit carries the tip's, because GitHub refuses a job's
   token a branch whose workflow files differ from main's.
2. Put a green `regression-gate` check run on that head SHA. This precondition
   is what makes the probe mean anything: the refusal must not be explainable as
   "the required check never reported". The check run is created through the API
   by this tool rather than by CI — events authored by `GITHUB_TOKEN` do not
   start workflow runs, so CI cannot be relied on here — and its output text says
   plainly that it is synthetic and not gate evidence. The read-back polls the
   commit's `regression-gate` runs (every page, filter=all) until the run with
   the id the POST returned is listed green on that head; another green run of
   the same name does not count.
3. Assert the head really is behind `main` (compare API) and that GitHub reports
   the pull request as `behind` (the stale state itself).
4. Attempt the merge. Strict mode must refuse it — HTTP 405, the status the
   2026-10-11 test observed, with the message that names the required check
   (MERGE_REFUSED_MESSAGE). A 405 for any other reason proves nothing (exit 1).
5. Positive control: `update-branch` (the remedy used that day), a fresh green
   check on the new head, and then assert the pull request leaves `behind` and
   becomes mergeable (`clean`, or `unstable` when some non-required check is
   pending — GitHub says `blocked`, not `unstable`, when a required check is the
   obstacle). That separates "staleness was refused" from "this token cannot
   merge anything", which is the failure mode that would make a refusal
   meaningless.
6. Close this run's pull request, then delete the branch, under one ownership
   rule: the branch is deleted only when a fresh read shows it at the head this
   run expects to own (the marker commit, then the head update-branch was seen
   to move it to) and no open pull request other than this run's own heads it,
   since deleting a branch closes the pull requests it heads. When a create's
   outcome is unknown (a lost response, a 5xx, or a pull request answer with no
   usable number), the object is looked up instead of created again: the
   branch is this run's only at its marker commit; the pull request only when
   exactly one is open with this run's head ref, head commit, base, title and a
   positive number. A not-found or empty answer from those lookups counts as
   absent only after re-reads until --timeout; even then absence is not
   proven (GitHub's reads lag its writes). The closed listing is read
   only when the open listing is read and is empty; an open listing that
   cannot be read, is malformed, or holds only pull requests that are not
   this run's leaves cleanup unresolved without it. The closed listing is
   read once (with the usual read retries, not re-read until --timeout):
   merged evidence for this run's pull request there is PROTECTION
   REGRESSED (exit 1, with the revert instruction), one cleanly closed pull
   request of this run needs no closing, and one shown there but not
   settled is unresolved. If the closed
   listing shows none or cannot be read, a 2xx create leaves cleanup
   unresolved (the pull request exists), while a create with no answer at all
   is reported as "absence not proven" and the branch delete is left to the
   ownership rule above. Otherwise, whenever ownership is uncertain (another
   commit at the name, a failed or malformed answer, more than one match,
   someone else's pull request on the branch), the branch is not deleted and
   cleanup is reported as unresolved, for manual cleanup; this run's own identified pull
   request is still closed, and a pull request it cannot identify is not
   touched. The doubt is sticky: no later read can authorise the delete. After update-branch the new head is owned only when
   it is that update (a merge of main's tip, or a commit main contains, onto
   the previous owned head). Remaining limits: a read followed by a delete is
   not atomic, so a change to the ref between them cannot be excluded; the
   open-PR listing can lag or change after it is read; and a change by someone
   else during update-branch with the same shape as the update is not told
   apart from it. Synthetic check runs
   cannot be deleted; they stay on the throwaway commits, which no branch
   reaches once it is deleted.

The probe never merges on purpose: every path stops at the merge being
*attempted*. A 2xx from that attempt is treated as a protection regression — the
run fails loudly, names the pull request, and warns that the marker file may now
be on `main`. So is this run's pull request found merged after its create
answer was lost, though this run sent no merge. The marker is one inert line, so the blast radius is a revertible
commit and the failure itself is the alarm.

Stopped runs
------------
SIGTERM, SIGINT and, where they exist, SIGHUP and SIGBREAK end the probe and
then clean up as step 6 says, without its long waits: a cancelled GitHub Actions
job is given about 10 seconds. The run has no verdict and exits 1. Later signals
do not stop that cleanup. One that comes when the probe is over changes no step,
but the run never exits 0. A write whose answer the signal cut off counts as one
whose answer was lost. A runner signals the step's shell, which passes nothing
on, so there the tool must be started with `exec` for this to work.

A run killed outright (SIGKILL, a lost runner) cleans up nothing. For that:

    python tools/strict_canary.py --list-leftovers   # reads only
    python tools/strict_canary.py --sweep RUN_ID     # that one run's

--sweep closes the pull request and deletes the branch of the one run it names,
canary/strict-probe-RUN_ID, under step 6's rules, and only when the branch is at
that run's marker commit or an update-branch merge of it. A marker commit is known
by its message (the run, a nonce), its one parent, a commit of main, and its
change: the marker file alone, to the text for that run and nonce, and at most
the workflow files, to those of one of main's last 200 commits. A leftover older
than that, or than an edit of that text in this tool, is yours to remove. A pull
request whose branch is gone is closed under the same rule. RUN_ID must not be
a run still in progress. There is no way to sweep every leftover, and an
ordinary run sweeps none and does not look for any: a leftover kept on purpose
stays until someone names it.

Exit status
-----------
0  every assertion held — Layer 3 is live.
1  the probe ran and the verdict is not PASS: a refusal with an unexpected
   status, a state that never becomes `behind`, a merge that succeeds, or a
   cleanup that fails. An inconclusive canary must never read as a passing one.
   A run stopped by a signal is exit 1 too, clean or not.
   A cleanup failure is exit 1 even when the probe itself stopped with exit 3:
   a throwaway head with a green check may be left behind, which needs a person.
2  misconfiguration — no token at all, a --timeout or --poll-interval that is
   not finite and positive (it could not bound a wait), a GITHUB_RUN_ID or
   GITHUB_RUN_ATTEMPT that is not a positive integer, a token that is not visible
   ASCII, an --api-root that is not an http(s) URL with a host, a --repo that is
   not owner/name, or a --run-id that is not a plain ASCII label. Nothing is
   called.
3  the throwaway branch's name is already taken (it is left untouched), or
   the environment refuses a step the probe needs (token scopes, or a repository
   policy such as `can_approve_pull_request_reviews=false`, which blocks
   `GITHUB_TOKEN` from opening pull requests even with `pull-requests: write`).
   That is a configuration gap to close, not a protection verdict, and it is
   reported as such rather than as a pass or as a regression.
   Also exit 3, with nothing written: no commit within STALE_BASE_SCAN on main's
   first-parent line can be the base: it must differ from the tip in a file
   other than the workflow files, or the head would hold all of main's content,
   and have the tip's marker file, or the head would conflict with main. A later
   commit on main that changes a file other than those ends it (see _pick_base).
   With the marker file on main it is exit 1 instead: a canary pull request was
   merged there. A marker kept on main on purpose does not fail every run: once a
   later commit changes another file, a base with the same marker exists.
   Also exit 3, with nothing written: GitHub answers 404 for the workflow files of
   a commit whose tree has them (see _workflows).
   Also exit 3: GitHub refuses the token the tip's workflow files on the marker
   commit, which it carries only when no base has them (_overlay_base).
   Also exit 3: GitHub itself did not answer a read. Every GET the probe makes
   is retried on a 5xx or a transport failure (no HTTP response at all), up to
   READ_ATTEMPTS tries with READ_RETRY_DELAYS seconds between them; when the last
   try fails too, the run stops as CANNOT PROBE (GitHub unavailable), because an
   outage says nothing about branch protection (run 48322412573 ended with exit
   1 on one `GET commits/<sha>/check-runs -> HTTP 500`). Writes are never
   retried, and the merge attempt keeps its own rules: a 2xx is a regression and
   only HTTP 405 naming the required check is the refusal. Three kinds of read are retried but never exit
   3: cleanup's lookups (one that never answers is a cleanup failure, exit 1,
   and the branch is left in place, with one exception: after a pull request
   create that got no answer at all and an empty open listing, a closed
   listing that cannot be read (no answer, an error status such as 403, 404 or
   502, or a malformed one) is reported as "absence not proven" and the branch
   delete is left to the ownership checks, as step 6 says), the reads that only gather evidence of
   update-branch's provenance (one that never answers leaves ownership
   unresolved) and the diagnostic check-runs listing added to a failed positive
   control (one that never answers is said so; the verdict stays).

--sweep exits 0 when nothing of that run is left, 1 when something is and was
not removed, 3 when GitHub did not say. --list-leftovers exits 0 when the list
was read, whatever it holds, and 3 otherwise.

Token
-----
`GH_TOKEN` (or `GITHUB_TOKEN`), needing `contents: write` (throwaway branch
refs), `pull-requests: write` (open, close, update-branch) and `checks: write`
(the synthetic green check). In CI that is the workflow's own `github.token`,
unless the repository forbids Actions-created pull requests — then a dedicated
token (`CANARY_TOKEN`) is the alternative to opening that repository setting.

Usage:
    GH_TOKEN=... python tools/strict_canary.py --repo owner/name
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.github.com"
DEFAULT_REPO = "StepenkoAnatoli/Holdshort"

#: Disposable marker written on the throwaway branch. Its appearance on `main`
#: is the visible trace of a protection regression, so keep the path clearly
#: canary-owned.
MARKER_PATH = "canary/strict-probe.md"
WORKFLOWS_PATH = ".github/workflows"
BRANCH_PREFIX = "canary/strict-probe-"

#: How far behind `main` the throwaway head is cut from, where that commit
#: qualifies (see _pick_base): a couple of commits back makes the staleness
#: unambiguous in the log. Where it does not, another commit is looked for.
STALE_BASE_DEPTH = 2
#: How far back main's first-parent line the base may go to find a commit whose
#: .github/workflows are main's tip's and whose content is not: a job's
#: GITHUB_TOKEN cannot create a branch whose workflow files differ from main's
#: (that needs the `workflows` permission, which such a token never has), so a
#: workflow change within STALE_BASE_DEPTH would otherwise block every run (#293
#: on main, 2026-12-21). The same bound holds for a base to overlay them on.
STALE_BASE_SCAN = 20
# How far back --sweep looks on main for the workflow files a leftover marker commit carries.
SWEEP_MAIN_SCAN = 200

#: Must equal the branch-protection required context, which is also the CI job's
#: check-run name. Nothing here pins that name again — if it drifts, step 3's
#: `behind` assertion stops holding and the canary fails loudly.
CHECK_NAME = "regression-gate"

#: The stale state GitHub reports under strict mode, and the states that mean
#: staleness is no longer holding the merge up. `unstable` is legitimate here:
#: GitHub uses it for "mergeable, but some non-required check is pending or
#: failing" — it reports `blocked`, not `unstable`, when a *required* check is the
#: obstacle, so it cannot be read as strict mode still refusing.
STATE_BEHIND = "behind"
#: The head conflicts with its base. It hides whether the head would be `behind`.
STATE_DIRTY = "dirty"
STATE_CLEAN = "clean"
STATE_UNSTABLE = "unstable"
STATE_MERGEABLE = (STATE_CLEAN, STATE_UNSTABLE)

#: The refusal status observed on 2026-10-11 (PR #21's record). 401/403 mean the
#: token cannot merge at all, which makes any refusal meaningless — an
#: inconclusive probe, not a pass.
MERGE_REFUSED_STATUS = 405
#: What GitHub says with it when strict mode refuses a head whose required check is
#: green (every live run read so far; the final period is not compared). A 405 also
#: answers a merge method the repository forbids, a base that just moved, a conflict
#: or another rule, and none of those shows that staleness was refused.
MERGE_REFUSED_MESSAGE = f'Required status check "{CHECK_NAME}" is expected'

#: The read-back lists the head's `regression-gate` runs page by page to find the
#: one the probe created (filter=all: not only the latest run of the name). A
#: head carries a handful at most; the page cap only bounds a listing that never
#: ends.
CHECK_RUN_PAGE_SIZE = 100
CHECK_RUN_MAX_PAGES = 10

#: Reads (GET) only: how many times one is tried when GitHub answers 5xx or no
#: HTTP response arrives, and the seconds slept before each retry. A poll's
#: deadline is checked between reads, not between tries, so the delays count
#: as time waited and a read still being retried at the deadline can overrun it
#: by at most their sum (17 s) plus the tries themselves (each under the client's
#: 30 s socket timeout per blocking operation). Nothing that writes comes here.
READ_ATTEMPTS = 4
READ_RETRY_DELAYS = (2.0, 5.0, 10.0)
assert len(READ_RETRY_DELAYS) == READ_ATTEMPTS - 1

SYNTHETIC_DISCLOSURE = (
    "Synthetic check run created by tools/strict_canary.py. It is NOT gate "
    "evidence: it exists so this throwaway head carries a green required check, "
    "which is what makes the merge refusal attributable to strict mode instead "
    "of to a check that never reported."
)


class Interrupted(BaseException):
    """A signal asked the run to stop. Not an Exception, so that no handler of ordinary failures takes it."""


#: What asks a run to stop. SIGKILL cannot be handled. Windows has no SIGHUP, and others no SIGBREAK.
STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK")
                     if hasattr(signal, name))


class TransportError(RuntimeError):
    """The request produced no usable HTTP response. `status` is the status
    line that did arrive when only the body was lost (for example 201 and then
    IncompleteRead), else None: a 2xx there shows the request took effect."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class ProbeError(RuntimeError):
    """The probe cannot reach a verdict (or reached the wrong one)."""


class EnvironmentBlocked(ProbeError):
    """A step the probe needs was refused for configuration reasons — token scopes
    or a repository policy — rather than by branch protection. Kept distinct so
    the run reports "cannot probe" instead of "protection regressed" or a plain
    failure: the remedy is configuration, and calling it anything else would
    either hide a real gap or cry wolf."""


class GitHubUnavailable(EnvironmentBlocked):
    """A probe read still failed with a 5xx, or with no HTTP response, after
    every retry, so the probe has no verdict and exits 3 (cannot probe) — unless
    cleanup then fails too, which makes it exit 1. No answer can mean a GitHub
    outage (run again later) or a misconfiguration that fails every run, such
    as a name that does not resolve or a TLS failure (check --api-root and the
    runner's network). Cleanup lookups, provenance reads and the diagnostic
    check-runs listing never raise this."""


def _state_text(raw) -> str:
    """A mergeable_state as text. GitHub sends a non-empty string, kept as is.
    A missing value (None) or an empty string reads as "unknown"; anything else
    (a number, a boolean, a list, an object) is shown by its repr, so that it can
    never equal an accepted state, be unhashable in a set lookup, or break a
    join."""
    if isinstance(raw, str) and raw:
        return raw
    return "unknown" if raw in (None, "") else repr(raw)


def _is_server_error(status: int) -> bool:
    return 500 <= status <= 599


def _decode(raw: bytes):
    """Parse a response body. List endpoints are legitimate (the commits listing
    is an array), so an array must survive decoding rather than collapse to {}.
    A body that cannot be decoded is unavailable: {} . That includes valid JSON
    nested past Python's recursion limit, which raises RecursionError, not
    ValueError (GPT review of #202 at ad8e97d)."""
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}


def _check_runs(payload) -> list[dict]:
    """The object entries of a check-runs listing. A listing whose `check_runs`
    is not an array, and any entry that is not an object, count as nothing
    listed: a malformed body must not raise past the probe's verdict."""
    runs = _field(payload, "check_runs")
    if not isinstance(runs, list):
        return []
    return [run for run in runs if isinstance(run, dict)]


_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def is_commit_id(value) -> bool:
    """A full commit id: 40 lowercase hex digits (SHA-1) or 64 (SHA-256). An id
    read from an answer is checked before it is compared or built into a URL;
    anything else (a non-ASCII string among them, which http.client cannot
    encode into a request line) is not a commit id."""
    return isinstance(value, str) and _COMMIT_ID.fullmatch(value) is not None


def positive_int(value) -> bool:
    """A usable pull request number: a positive int (not a bool)."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def default_run_id(environ=os.environ) -> str:
    """The label for this run's throwaway branch and pull request.

    In Actions it is `<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>`, so a re-run attempt
    of the same workflow run gets its own branch and a branch an earlier attempt
    left behind cannot make it fail with 422 (owner decision on break-test H6,
    2026-12-08). Both must be positive integers in ASCII digits; anything else
    raises ValueError (the CLI exits 2). A missing or empty GITHUB_RUN_ATTEMPT
    is attempt 1 (a local run that sets only the run id; Actions sets both).
    Without GITHUB_RUN_ID the label is the UTC time to the second plus a random
    8-hex suffix, so two runs in the same second never share it (GPT review of
    9cbfa8c, F1), and GITHUB_RUN_ATTEMPT is not used. An explicit --run-id is
    used as given; the probe still refuses a name that is already taken."""
    run_id = environ.get("GITHUB_RUN_ID")
    if not run_id:
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(4)
    attempt = environ.get("GITHUB_RUN_ATTEMPT") or "1"
    for name, value in (("GITHUB_RUN_ID", run_id), ("GITHUB_RUN_ATTEMPT", attempt)):
        if not (value.isascii() and value.isdigit() and int(value) > 0):
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return f"{run_id}-{attempt}"


def polling_error(poll_timeout, poll_interval) -> str | None:
    """Why these polling arguments cannot bound a wait, or None. Every wait
    ends at a deadline of now + poll_timeout, so both must be finite and
    positive: an infinite or NaN timeout never reaches its deadline, and a zero
    or negative interval spins. No floor or ceiling is imposed beyond that: a
    very small interval or a very large timeout is the operator's choice
    (owner decision on break-test H5, 2026-12-08)."""
    for name, value in (("timeout", poll_timeout), ("poll interval", poll_interval)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"the {name} must be a number, got {value!r}"
        if not math.isfinite(value) or value <= 0:
            return f"the {name} must be finite and positive, got {value!r}"
    return None


#: owner/name as GitHub allows them: an owner of letters, digits, hyphens and
#: underscores (an Enterprise Managed User is `handle_shortcode`); a name of
#: letters, digits, '.', '_' and '-' (never "." or "..").
_REPO_RE = re.compile(r"[A-Za-z0-9_-]+/(?!\.\.?$)[A-Za-z0-9._-]+")


#: --api-root, as an allowlist: http or https (any letter case); a host that is
#: an ASCII DNS name (IDNA names in their xn-- form, at most 253 characters, no
#: trailing dot), a canonical dotted IPv4 address or a bracketed IPv6 literal;
#: an optional port from 1 to 65535; an optional path of RFC 3986 path
#: characters or %XX escapes (GHES's /api/v3), with no segment that is empty
#: or, once decoded, "." or "..", or that decodes to a separator, a '%' or a
#: control character, and at most one trailing '/'. Nothing else: no
#: userinfo, query, fragment, whitespace or non-ASCII. Each piece that urllib,
#: http.client, the resolver or a proxy would reject, re-encode or read
#: differently was a way for a bad root to end as a traceback, as "GitHub
#: unavailable", or at an address other than the one written, instead of exit 2.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_API_ROOT_RE = re.compile(
    r"(?i:https?)://"
    r"(?P<host>\[(?P<ipv6>[0-9A-Fa-f:.]+)\]|" + _LABEL + r"(?:\." + _LABEL + r")*)"
    r"(?::(?P<port>[0-9]{1,5}))?"
    r"(?P<path>(?:/(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})*)*)"
)
#: A last host label that inet_aton (which getaddrinfo falls back to) reads as
#: a number: decimal, octal or 0x hex. Such a host is an IPv4 address in some
#: legacy form (1.2.3 is 1.2.0.3, 012.1.1.1 is 10.1.1.1, 123 is 0.0.0.123) and
#: must be the canonical dotted quad. The same test as WHATWG's "ends in a number".
_NUMERIC_LABEL_RE = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")
_DOT_SEGMENTS = frozenset({".", ".."})


def _host_ok(match) -> bool:
    if match.group("ipv6") is not None:
        try:
            ipaddress.IPv6Address(match.group("ipv6"))
        except ValueError:
            return False
        return True
    host = match.group("host")
    if _NUMERIC_LABEL_RE.fullmatch(host.rsplit(".", 1)[-1]):
        try:
            return str(ipaddress.IPv4Address(host)) == host
        except ValueError:
            return False
    return len(host) <= 253


def _segment_ok(segment: str) -> bool:
    """A path segment is judged by what a server sees after percent-decoding:
    it must be non-empty, valid UTF-8, not "." or "..", and hold no separator
    ('/' or '\\'), no '%' (a second round of decoding) and no control
    character. So caf%C3%A9 passes, while prefix%2f.. or %252e%252e does not."""
    try:
        decoded = urllib.parse.unquote_to_bytes(segment).decode("utf-8")
    except UnicodeDecodeError:
        return False
    return bool(decoded) and decoded not in _DOT_SEGMENTS and not any(
        ch in "/\\%" or ord(ch) < 0x20 or 0x7f <= ord(ch) < 0xa0 for ch in decoded
    )


def _path_ok(path: str) -> bool:
    if path in ("", "/"):
        return True
    return all(_segment_ok(segment) for segment in path[1:].removesuffix("/").split("/"))


#: --run-id names the throwaway branch canary/strict-probe-<id> and goes into
#: request paths unquoted, so it is held to characters that need no quoting in
#: a URL and are valid in a git ref: ASCII letters, digits, '.', '_' and '-',
#: not starting with '.' or '-', with no '..' and not ending in '.' or '.lock'
#: (git check-ref-format refuses a component that ends in either).
_RUN_ID_RE = re.compile(r"(?!.*\.\.)(?!.*\.lock$)(?!.*\.$)[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")


def run_id_error(run_id) -> str | None:
    """Why --run-id cannot label this run's branch, or None. Never raises and
    never echoes the value. Without this, a non-ASCII id made http.client raise
    UnicodeEncodeError after the branch was created (a traceback, no verdict,
    the branch left behind), a '#' or '%2F' made the reads and the cleanup
    DELETE name another branch than the one created, and an empty id skipped
    the GITHUB_RUN_ATTEMPT check and raised ValueError."""
    if type(run_id) is str and run_id.isascii() and _RUN_ID_RE.fullmatch(run_id):
        return None
    return ("--run-id must be 1 to 64 ASCII letters, digits, '.', '_' or '-', not "
            "starting with '.' or '-', with no '..' and not ending in '.' or '.lock'; "
            "the value given is not shown")


def target_error(repo, api_root) -> str | None:
    """Why --repo or --api-root cannot name a GitHub API target, or None. Never
    raises, and never echoes the rejected value: a mistyped argument can hold a
    token (a user part, ?access_token=, a pasted secret), and the message goes
    to the job log. Without this check, an --api-root with no scheme raised
    ValueError from urllib (a traceback, no verdict), and a --repo with a space
    or control character raised http.client.InvalidURL, which as a transport
    failure was retried four times and reported as GitHub unavailable (exit 3)
    — a fault of the input, the same on every run."""
    if type(repo) is not str or not _REPO_RE.fullmatch(repo):
        return ("--repo must be owner/name (an owner of letters, digits, '-' and '_'; "
                "a name of letters, digits, '.', '-' and '_'); the value given is not shown")
    # isascii() first: the scheme is matched case-insensitively, and Unicode
    # case folding would let 'httpſ' (U+017F, long s) match 'https'.
    match = (_API_ROOT_RE.fullmatch(api_root)
             if type(api_root) is str and api_root.isascii() else None)
    ok = (match is not None and _host_ok(match) and _path_ok(match.group("path"))
          and (match.group("port") is None or 1 <= int(match.group("port")) <= 65535))
    if ok:
        return None
    return (
        "--api-root must be http(s)://host[:port][/path]: an ASCII host name (xn-- for "
        "IDNA, no trailing dot), a dotted IPv4 address or a [IPv6] literal; a port from 1 "
        "to 65535; an ASCII path (%XX escapes allowed) with no empty, '.' or '..' "
        "segment and no %-escaped separator, '%' or control character; no user, query or "
        "fragment. The value given is not shown"
    )


def _field(payload, key: str, default=None):
    """Read `key` from a JSON object; arrays and error bodies simply yield the
    default, so callers never assume the shape they hoped for."""
    return payload.get(key, default) if isinstance(payload, dict) else default


class _NoWriteRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect for a read only. urllib re-sends a POST that got a
    301, 302 or 303 as a GET with no body, and the GET's 2xx was then taken as
    the create's: a branch reported created that was never made, and a
    cleanup DELETE that failed for a branch that did not exist. A write that is
    redirected now comes back as its own 3xx status, which no write accepts.
    The write is refused before urllib reads the Location header, so a
    malformed one (which raises ValueError while it is parsed) cannot stop a
    write's verdict or the cleanup that follows."""

    def http_error_302(self, req, fp, code, msg, headers):
        if req.get_method() not in ("GET", "HEAD"):
            return None
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() not in ("GET", "HEAD"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(request, timeout):
    """The default opener: urllib's, with redirects followed for reads only."""
    return urllib.request.build_opener(_NoWriteRedirects).open(request, timeout=timeout)


#: A token as it can go into an Authorization header: visible ASCII only. A
#: newline (a secret pasted with one) or a non-Latin-1 character made
#: http.client raise before any call, with no verdict, and a newline put the
#: whole token into the traceback.
_TOKEN_RE = re.compile(r"[\x21-\x7e]+")


class GitHub:
    """Minimal REST client. HTTP statuses are returned, never raised, so the
    probe can assert a refusal instead of catching an exception to see one."""

    def __init__(self, token: str, *, api_root: str = API_ROOT, timeout: float = 30.0, opener=None):
        if not token:
            raise ValueError("a token is required")
        self._token = token
        self._api_root = api_root.rstrip("/")
        self._timeout = timeout
        self._opener = opener or _open

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self._api_root + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self._token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "holdshort-strict-canary")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener(request, timeout=self._timeout) as response:
                status = response.status
                try:
                    raw = response.read()
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    # The status arrived and the body did not: keep the status,
                    # since a 2xx shows a write took effect.
                    raise TransportError(
                        f"{method} {path}: HTTP {status}, then {type(exc).__name__}: {exc}",
                        status=status,
                    ) from exc
                return status, _decode(raw)
        except TransportError:
            raise
        except urllib.error.HTTPError as exc:
            # The status was received; an error body that cannot be read is
            # decoded as empty rather than losing the status.
            try:
                raw = exc.read()
            except (OSError, http.client.HTTPException):
                raw = b""
            return exc.code, _decode(raw)
        except urllib.error.URLError as exc:
            raise TransportError(f"{method} {path}: {exc.reason}") from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:
            # urllib wraps only failures while sending the request; waiting for
            # or reading the response raises TimeoutError, RemoteDisconnected,
            # a reset or IncompleteRead as they are, and a malformed redirect
            # Location on a read raises ValueError. They are transport failures
            # too, so the probe still reaches a verdict and cleanup goes on.
            raise TransportError(f"{method} {path}: {type(exc).__name__}: {exc}") from exc


def marker_text(run_id: str, nonce: str = "") -> str:
    return (
        "Disposable marker for the strict-mode canary.\n"
        "\n"
        f"Written by tools/strict_canary.py (run {run_id}"
        f"{', nonce ' + nonce if nonce else ''}) on a throwaway branch that\n"
        "the probe deletes before it exits when it can show the branch is\n"
        "still its own; otherwise it leaves it for manual cleanup and says so.\n"
        "See it on `main` and the branch\n"
        "protection that requires a green `regression-gate` check in strict mode has\n"
        "regressed: a stale base was allowed to merge.\n"
    )


def marker_message(run_id: str, nonce: str) -> str:
    return f"canary: disposable strict-mode probe marker (run {run_id}, nonce {nonce})"


def pr_title(run_id: str) -> str:
    return f"[canary] strict-mode stale-base refusal probe ({run_id}) — throwaway, auto-closed"


def pr_body(run_id: str, branch: str, head: str, base: str, overlay: bool = False) -> str:
    return (
        "**Throwaway. Opened, probed, and closed automatically by `tools/strict_canary.py`.**\n"
        "\n"
        f"Run `{run_id}` — branch `{branch}`, head `{head[:7]}`, cut from `{base[:7]}` on `main`"
        + (f",\nwith `main`'s current `{WORKFLOWS_PATH}` over it" if overlay else "") + ".\n"
        "\n"
        "It exists to prove Layer 3 of the protection stack is still live: with a green\n"
        "`regression-gate` check sitting on a head that is *behind* `main`, the merge API\n"
        "must refuse; after `update-branch` the same pull request must become mergeable.\n"
        "The probe then closes this pull request, and deletes the branch only when it\n"
        "can show the branch is still its own; otherwise it leaves the branch for\n"
        "manual cleanup and says so.\n"
        "\n"
        "Nothing here asks anyone to merge it, and the green check on its head is\n"
        "synthetic (the probe places it deliberately) — not a gate result.\n"
    )


class StrictCanary:
    """One probe run. `api` is any object with `call(method, path, body)` ->
    `(status, payload)`, which is what the tests substitute."""

    def __init__(
        self,
        api,
        repo: str = DEFAULT_REPO,
        *,
        run_id: str | None = None,
        poll_timeout: float = 240.0,
        poll_interval: float = 5.0,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ):
        problem = polling_error(poll_timeout, poll_interval)
        if problem:
            raise ValueError(problem)
        self.api = api
        self.repo = repo
        self.run_id = run_id or default_run_id()
        self.branch = f"{BRANCH_PREFIX}{self.run_id}"
        # Only this invocation knows it: it makes the marker commit's sha this
        # run's own, the evidence cleanup needs after a lost create.
        self.nonce = secrets.token_hex(8)
        self.poll_timeout = poll_timeout
        self.poll_interval = poll_interval
        self._sleep = sleep
        self._monotonic = monotonic

        self.steps: list[str] = []
        self.cleanup: list[str] = []
        self.failure: str | None = None
        self.merged = False
        self.merge_unknown = False  # the merge attempt got a 5xx or no answer
        self.merged_unsent = False  # merged, though this run sent no merge request
        self.check_attempted = False  # a synthetic green check may be on the head
        self.cleanup_failed = False
        self.pr: int | None = None
        # The create answered 2xx (a status line, at least) but gave no usable
        # number: a pull request exists, so not finding it is not absence.
        self.pr_created_unnumbered = False
        self.pr_url: str | None = None
        self.head: str | None = None
        # Tree entries that put the tip's workflow files on the marker commit; empty when the base has them.
        self.workflow_overlay: list[dict] = []
        self.tree_cache: dict[str, dict] = {}
        self.closed_lookup = "the closed listing not read"  # how _closed_pr_found's read went, for the report
        self.branch_created = False  # this run created the ref, once
        # The head this run expects its branch to point at: the marker commit
        # once the ref is created, then the head update-branch was seen to move
        # it to. A delete needs a fresh read at exactly this head.
        self.owned_head: str | None = None
        # Set while update-branch may be moving the branch: (main's tip before it). Where a signal ended the wait for
        # the new head, cleanup judges the head it finds as _refresh would have.
        self.refresh_pending: tuple[str | None] | None = None
        # Sticky: once any step leaves ownership in doubt, no later read can
        # authorise a delete. Separate from cleanup_failed (a failed close of
        # this run's own, identified pull request is not an ownership doubt).
        self.ownership_unresolved = False
        self.ownership_reason: str | None = None
        # Set when a create's outcome is unknown (its response was lost in
        # transit, or a 5xx came back): cleanup then looks the object up.
        self.branch_create_unknown: str | None = None  # the base it was created from
        self.pr_create_unknown = False
        self.blocked = False
        self.unavailable = False  # blocked because GitHub did not answer a read
        self.probing = True  # a stop signal ends the probe; once False, it only shortens the cleanup
        self.stopped_by: str | None = None  # the first stop signal's name

    # ---------------------------------------------------------------- plumbing

    @property
    def ok(self) -> bool:
        return self.failure is None

    def _step(self, name: str, detail: str = "") -> None:
        self.steps.append(f"{name}: {detail}" if detail else name)

    def _require(self, condition: bool, message: str) -> None:
        if not condition:
            raise ProbeError(message)

    def _pause(self, deadline: float) -> None:
        """Sleep one poll interval, but never past the deadline."""
        self._sleep(max(0.0, min(self.poll_interval, deadline - self._monotonic(), 1.0 if self.stopped_by else math.inf)))

    def _retrying_get(self, path: str) -> tuple[int, object]:
        """GET `path`, trying again after a 5xx or a transport failure, at most
        READ_ATTEMPTS times in all. Returns the first answer that is not a 5xx;
        once the tries run out, returns the last 5xx or re-raises the last
        TransportError. Only reads come through here: a GET changes nothing, so
        asking again is safe, which is not true of any write."""
        for attempt in range(READ_ATTEMPTS):
            if attempt:
                self._sleep(min(READ_RETRY_DELAYS[attempt - 1], 1.0) if self.stopped_by
                            else READ_RETRY_DELAYS[attempt - 1])
            try:
                status, payload = self.api.call("GET", path)
            except TransportError:
                if attempt == READ_ATTEMPTS - 1:
                    raise
                continue
            if not _is_server_error(status) or attempt == READ_ATTEMPTS - 1:
                return status, payload
        raise AssertionError("unreachable")  # pragma: no cover

    def _get(self, path: str, what: str) -> tuple[int, object]:
        """A probe read: retried as _retrying_get does, and when GitHub still has
        not answered, GitHubUnavailable (exit 3) instead of a failed assertion
        (exit 1). Any other status is returned for the caller to judge."""
        try:
            status, payload = self._retrying_get(path)
        except TransportError as exc:
            raise GitHubUnavailable(self._unavailable(what, str(exc))) from exc
        if _is_server_error(status):
            raise GitHubUnavailable(self._unavailable(what, f"HTTP {status}"))
        return status, payload

    @staticmethod
    def _unavailable(what: str, last: str) -> str:
        # "No answer" is all that was observed: a 5xx or no HTTP response. A
        # GitHub outage looks like that, and so does a name that does not
        # resolve, a TLS failure or a wrong --api-root, which no later run fixes.
        return (
            f"GitHub unavailable: GET {what} failed on all {READ_ATTEMPTS} tries (last: {last}); "
            "no answer from GitHub is not a protection verdict — if GitHub was having an outage, "
            "run the canary again; if every run fails this way (a name that does not resolve, a "
            "TLS or connection failure), check --api-root and the runner's network instead"
        )

    def _wait_state(self, accept: set[str], what: str) -> tuple[str, object]:
        """Poll the pull request until its mergeable_state is in `accept` or
        poll_timeout passes; return that state and the payload it came in, so
        the caller judges both from the one read rather than reading again."""
        deadline = self._monotonic() + self.poll_timeout
        seen: list[str] = []
        while True:
            try:
                status, pr = self._get(f"/repos/{self.repo}/pulls/{self.pr}", f"pulls/{self.pr}")
            except GitHubUnavailable as exc:
                # The wait had no verdict yet, but what it saw is evidence (a
                # head that kept reporting `clean` while waiting for `behind`
                # is what strict mode switched off looks like): say so.
                raise GitHubUnavailable(
                    f"{exc} — while waiting for the {what} to report "
                    f"{' or '.join(sorted(accept))}; mergeable_state seen before that: "
                    f"{', '.join(seen) if seen else 'none'}"
                ) from exc
            self._require(status == 200, f"GET pulls/{self.pr} -> HTTP {status}")
            last = _state_text(_field(pr, "mergeable_state"))
            seen.append(last)
            if last in accept or self._monotonic() >= deadline:
                return last, pr
            self._pause(deadline)

    # ------------------------------------------------------------------ probe

    def stop(self, signum: int, _frame=None) -> None:
        """The handler of a stop signal: the first one ends the probe, and run() then cleans up; any other, and one
        that comes during cleanup, only keeps that cleanup from waiting long."""
        if self.stopped_by is None:
            self.stopped_by = signal.Signals(signum).name
            if self.probing:
                raise Interrupted(self.stopped_by)

    def run(self) -> int:
        try:
            try:
                self._probe()
            finally:
                self.probing = False  # from here a signal raises nothing, so nothing cuts the cleanup short
        except Interrupted as exc:
            self._fail(f"stopped by {exc} before a verdict")
        except EnvironmentBlocked as exc:
            self.blocked = True
            self.unavailable = isinstance(exc, GitHubUnavailable)
            self._fail(str(exc))
        except (ProbeError, TransportError) as exc:
            self._fail(str(exc))
        finally:
            self._cleanup()
        return self.verdict()

    def verdict(self) -> int:
        """The run's exit code. A run told to stop never passes, not even one whose probe was done by then."""
        if self.ok and self.stopped_by:
            self._fail(f"stopped by {self.stopped_by} after the probe, before the run ended")
        if self.ok:
            return 0
        # A failed cleanup outranks "cannot probe": something may be left behind.
        return 3 if self.cannot_probe else 1

    @property
    def cannot_probe(self) -> bool:
        return self.blocked and not self.cleanup_failed

    def _fail(self, message: str) -> None:
        if self.failure is None:
            self.failure = message
        else:
            self.failure = f"{self.failure} | additionally: {message}"

    def _probe(self) -> None:
        tip, base = self._pick_base()
        self._check_branch_free()
        self._create_marker_commit(base)
        self._create_branch()
        self._wait_marker_on_branch()
        self._assert_behind(tip)
        self._synthetic_green_check(self.head, "pre-merge")
        self._open_pr(base)
        state, _ = self._wait_state({STATE_BEHIND}, "stale head")
        if state == STATE_DIRTY:
            raise ProbeError(
                f"the throwaway head conflicts with main (last state {state!r}), so strict mode was not tested"
                + (f": the marker commit carries main's {WORKFLOWS_PATH} over {base[:7]}, which conflicts when a "
                   "workflow file was moved elsewhere since then, or when main changes those files again during the run"
                   if self.workflow_overlay else "")
                + self._main_moved_note(tip)
            )
        self._require(
            state == STATE_BEHIND,
            f"head never reported {STATE_BEHIND!r} (last state {state!r}): either strict mode is "
            "off, or protection is blocking this pull request for some other reason"
            + ("" if state == STATE_BEHIND else self._main_moved_note(tip)),
        )
        self._step("stale-state", f"mergeable_state={STATE_BEHIND!r}")
        self._attempt_merge()
        new_head = self._refresh()
        self._synthetic_green_check(new_head, "post-refresh")
        # The verdict comes from the last poll's own payload: no further
        # required read stands between a failed positive control and its FAIL,
        # and the diagnostic listing is read only once that failure is known.
        state, pr = self._wait_state(set(STATE_MERGEABLE), "refreshed head")
        mergeable = _field(pr, "mergeable")
        if not (state in STATE_MERGEABLE and mergeable is not False):
            raise ProbeError(
                f"after refresh the pull request reports {state!r} (mergeable={mergeable!r}), not "
                f"{' or '.join(STATE_MERGEABLE)}: the refusal cannot be attributed to staleness "
                f"rather than to a blanket block — {self._pending_work()}"
                + (self._main_moved_note(tip) if state == STATE_BEHIND else "")
            )
        self._step("refreshed-state", f"mergeable_state={state!r}, mergeable={mergeable!r}")

    def _main_moved_note(self, tip: str) -> str:
        """For a failure already found: that main moved since the base was picked, "" when it did not or cannot be
        read. It only adds to the message. A run in which main came back to the base's content cannot show `behind`,
        but GitHub may have reported the head as not behind while main still had more, which is what a strict mode
        that is off looks like: so the failure stands, and the next run tells the two apart."""
        now = self._main_tip()
        if now is None or now == tip:
            return ""
        return (f". Main moved from {tip[:7]} to {now[:7]} during the run: if it now has no content this head lacks, "
                "that alone can explain the state. Run again; a second failure with main still is not explained by it")

    def _pending_work(self) -> str:
        """What the refreshed head is actually waiting on. Without this a failed
        positive control says only which state came back, and the operator cannot
        tell a pending non-required check from a genuine block."""
        bits = []
        # Only detail for a failure already found: a read that cannot be made
        # is said so here and must not replace that verdict with exit 3.
        try:
            status, runs = self._retrying_get(f"/repos/{self.repo}/commits/{self.head}/check-runs")
        except TransportError as exc:
            return f"check-runs lookup failed: {exc}"
        if status == 200 and isinstance(runs, dict):
            entries = [
                f"{run.get('name')}={run.get('status')}/{run.get('conclusion')}"
                for run in _check_runs(runs)
            ]
            bits.append("checks on head: " + (", ".join(entries) if entries else "none"))
        else:
            bits.append(f"check-runs lookup -> HTTP {status}")
        return "; ".join(bits)

    def _pick_base(self) -> tuple[str, str]:
        status, tip_payload = self._get(f"/repos/{self.repo}/commits/main", "commits/main")
        self._require(status == 200, f"GET commits/main -> HTTP {status}")
        # An id that is not a commit id counts as missing: it fails the probe's
        # own check (exit 1) instead of raising on `[:7]` with no verdict, or
        # going into a request path where it fails as a transport error that is
        # retried and reported as GitHub unavailable (exit 3).
        tip = _field(tip_payload, "sha")
        self._require(is_commit_id(tip), "commits/main returned no commit id")

        # Main's own earlier states are its first-parent line: GitHub's commit listing is by date, so a merged
        # branch's commits sit among them. A base qualifies when its workflow files are the tip's (a branch whose
        # .github/workflows differ from main's is refused to a job's token, STALE_BASE_SCAN) and its tree is not
        # the tip's: a merge whose branch already held main changes no file, and a head cut from that branch is
        # behind main by a commit but by no content, which GitHub does not report as `behind` (run 50849202747).
        # Its marker file must be the tip's as well (_marker).
        # The first such base at least STALE_BASE_DEPTH back is taken, else the deepest one nearer the tip. When
        # none has the tip's workflow files, _overlay_base looks for one the marker commit can carry them over.
        tip_tree, sha = self._tree_and_first_parent(tip)
        self._require(sha is not None, f"main history is too short to cut a stale base ({STALE_BASE_DEPTH} back)")
        tip_workflows = self._workflows(tip, tip_tree)
        nearer = None
        others = []  # (sha, depth, tree) of the commits whose workflow files are not the tip's
        marker_differs = False  # a commit was passed over for its marker file
        depth = 0
        while sha is not None and depth < STALE_BASE_SCAN:
            depth += 1
            self._require(sha != tip, "picked base equals main's tip, so the head could not be stale")
            tree, parent = self._tree_and_first_parent(sha)
            if tree != tip_tree:
                if self._workflows(sha, tree) != tip_workflows:
                    others.append((sha, depth, tree))
                elif self._marker(tree) != self._marker(tip_tree):
                    marker_differs = True
                elif depth >= STALE_BASE_DEPTH:
                    return self._picked(tip, sha, depth)
                else:
                    nearer = (sha, depth)
            sha = parent
        if nearer is None and others:
            nearer = self._overlay_base(tip_tree, others)
            marker_differs = marker_differs or any(self._marker(o[2]) != self._marker(tip_tree) for o in others)
        if nearer is not None:
            return self._picked(tip, *nearer)
        if self._marker(tip_tree) is not None:
            # Not "cannot probe": the marker reaches main when a canary pull request is merged, and the run that did
            # it may have got no clear answer. This is the run that has to say so. A marker kept on main on purpose
            # ends here only until a later commit changes another file: that commit's parent has the same marker, so
            # it can be the base and the run probes as usual.
            raise ProbeError(
                f"PROTECTION REGRESSED, now or when it was merged: {MARKER_PATH} is on main ({tip[:7]}). Only a merged "
                "canary pull request puts it there, and strict mode should have refused that. Revert that merge, then "
                f"run again. None of the {depth} commits behind main's tip can be the base. If the file was put on main "
                "on purpose, run again once main has a later commit that changes another file"
            )
        raise EnvironmentBlocked(
            f"cannot probe: none of the {depth} commits on main's first-parent line behind its tip {tip[:7]} "
            f"can be the base. A base differs from the tip in a file other than {WORKFLOWS_PATH} (a head with all of "
            f"main's content is not reported as `behind`) and has the tip's {MARKER_PATH} (the marker conflicts with "
            "main otherwise)" + ("; at least one was passed over for its marker file" if marker_differs else "")
            + ". Run again once main has a later commit that changes a file other than those"
        )

    def _picked(self, tip: str, base: str, depth: int) -> tuple[str, str]:
        self._step("base-picked", f"main {tip[:7]}, stale base {base[:7]} ({depth} back on main's first-parent "
                                  f"line, the tip's workflow files{' overlaid' if self.workflow_overlay else ''})")
        return tip, base

    def _overlay_base(self, tip_tree: str, others: list) -> tuple[str, int] | None:
        """The base to take when no commit has the tip's workflow files: the marker commit then carries the tip's
        over it. It must differ from the tip in something else, or the head would hold all of main's content. Same
        depth order as _pick_base; None when no commit differs that way."""
        tip_rest, tip_workflows = self._split_tree(tip_tree)
        nearer = None
        for sha, depth, tree in others:
            if self._split_tree(tree)[0] != tip_rest and self._marker(tree) == self._marker(tip_tree):
                nearer = (sha, depth)
                if depth >= STALE_BASE_DEPTH:
                    break
        if nearer is not None:
            # A null sha removes the path: the tip has no workflow files and the base does.
            self.workflow_overlay = [{"path": WORKFLOWS_PATH, "mode": "040000", "type": "tree", "sha": tip_workflows}]
        return nearer

    def _split_tree(self, tree: str) -> tuple[dict, str | None]:
        """A root tree as (everything but the workflow files, the workflow files' tree id or None)."""
        rest = self._tree_entries(tree)
        github = rest.get(".github")
        if github is None or github[0] != "040000":
            return rest, None
        del rest[".github"]
        inner = self._tree_entries(github[1])
        workflows = inner.pop("workflows", None)
        rest.update({f".github/{name}": entry for name, entry in inner.items()})
        return rest, workflows[1] if workflows else None

    def _marker(self, tree: str) -> tuple | None:
        """The marker file's (mode, blob id) in a root tree, None when it has none. A base must have the tip's: the
        marker commit writes that file, so where main changed it after the base (a canary pull request merged by a
        regression, then its revert) the head conflicts with main and is never `behind`."""
        folder, name = MARKER_PATH.split("/")
        entry = self._tree_entries(tree).get(folder)
        return self._tree_entries(entry[1]).get(name) if entry and entry[0] == "040000" else None

    def _tree_entries(self, tree: str) -> dict:
        """A tree's entries as name -> (mode, id), read once: a tree id names one content."""
        if tree in self.tree_cache:
            return dict(self.tree_cache[tree])
        status, payload = self._get(f"/repos/{self.repo}/git/trees/{tree}", f"git/trees/{tree[:7]}")
        self._require(status == 200, f"GET git/trees/{tree[:7]} -> HTTP {status}")
        entries = _field(payload, "tree")
        # A partial or malformed listing must not count as a difference from the tip.
        self._require(isinstance(entries, list) and not _field(payload, "truncated"),
                      f"git/trees/{tree[:7]} carried no full entry list")
        found = {}
        for entry in entries:
            name, sha = _field(entry, "path"), _field(entry, "sha")
            self._require(isinstance(name, str) and is_commit_id(sha), f"git/trees/{tree[:7]} carried a malformed entry")
            found[name] = (_field(entry, "mode"), sha)
        self.tree_cache[tree] = found
        return dict(found)

    def _tree_and_first_parent(self, sha: str) -> tuple[str, str | None]:
        status, commit = self._get(f"/repos/{self.repo}/git/commits/{sha}", f"git/commits/{sha[:7]}")
        self._require(status == 200, f"GET git/commits/{sha[:7]} -> HTTP {status}")
        tree = _field(_field(commit, "tree", {}) or {}, "sha")
        self._require(is_commit_id(tree), f"git/commits/{sha[:7]} carried no tree id")
        # Checked on the raw value: GitHub sends "parents": [] for a root commit, so an answer without the key
        # is malformed, not the end of main's history (which would end the walk and exit 3 as "none qualifies").
        parents = _field(commit, "parents")
        self._require(isinstance(parents, list), f"git/commits/{sha[:7]} carried no parent list")
        if not parents:
            return tree, None
        parent = _field(parents[0], "sha")
        self._require(is_commit_id(parent), "history entry carried no commit id")
        return tree, parent

    def _workflows(self, sha: str, tree: str) -> tuple:
        """A commit's .github/workflows as (name, blob sha) pairs, () when it has none. GitHub answers 404 both for a
        path the commit does not have and for a commit it does not find, so a 404 counts as "none" only when the
        commit's own tree has none; otherwise the question is unanswered and the run cannot probe."""
        status, listing = self._get(f"/repos/{self.repo}/contents/.github/workflows?ref={sha}",
                                    f"contents/.github/workflows@{sha[:7]}")
        if status == 404:
            if self._split_tree(tree)[1] is None:
                return ()
            raise EnvironmentBlocked(
                f"cannot probe: GitHub answered 404 for {WORKFLOWS_PATH} at {sha[:7]} "
                f"({_field(listing, 'message')!r}), but that commit's tree has it. Run again"
            )
        self._require(status == 200 and isinstance(listing, list),
                      f"GET contents/.github/workflows@{sha[:7]} -> HTTP {status}")
        return tuple(sorted((str(_field(e, "name")), str(_field(e, "sha"))) for e in listing))

    def _check_branch_free(self) -> None:
        """The name must not be taken before anything is written: a branch
        already there is not this run's, so the probe stops (exit 3) and leaves
        it untouched."""
        status, ref = self._get(f"/repos/{self.repo}/git/ref/heads/{self.branch}",
                                f"git/ref/heads/{self.branch}")
        if status == 200:
            seen = _field(_field(ref, "object", {}) or {}, "sha")
            raise EnvironmentBlocked(
                f"cannot probe: branch {self.branch} already exists (at "
                f"{str(seen)[:7] if seen else 'unknown'}); it was left untouched. Use another "
                "--run-id, or delete it by hand if it is a canary branch left behind"
            )
        self._require(status == 404, f"GET git/ref/heads/{self.branch} -> HTTP {status}")
        self._step("branch-free", self.branch)

    def _create_branch(self) -> None:
        # Unknown until an answer settles it: a lost answer, a 5xx or a signal that cuts the call off leaves it so,
        # and cleanup then looks for the branch.
        self.branch_create_unknown = self.head
        status, payload = self.api.call(
            "POST",
            f"/repos/{self.repo}/git/refs",
            {"ref": f"refs/heads/{self.branch}", "sha": self.head},
        )
        if 200 <= status < 300:
            self.owned_head = self.head
            self.branch_created = True
        if status < 500:
            self.branch_create_unknown = None
        self._require_overlay_allowed("the throwaway branch", status, payload)
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot create the throwaway branch (HTTP {status}: {_field(payload, 'message')!r}): the "
                "token needs `contents: write`, and the `workflows` permission if the branch's workflow files "
                "differ from main's"
            )
        self._require(200 <= status < 300, f"POST git/refs -> HTTP {status}: {payload}")
        self._step("branch-created", self.branch)

    def _create_marker_commit(self, base: str) -> None:
        """Build the marker commit on the base before any ref points at it. Its
        message and file carry this invocation's nonce, so its sha is this
        run's own. Nothing references it until the branch is created, so a
        lost answer here leaves only an unreachable object."""
        status, commit = self._get(f"/repos/{self.repo}/git/commits/{base}", f"git/commits/{base[:7]}")
        self._require(status == 200, f"GET git/commits/{base[:7]} -> HTTP {status}")
        base_tree = _field(_field(commit, "tree", {}) or {}, "sha")
        self._require(isinstance(base_tree, str) and bool(base_tree), f"base commit {base[:7]} carried no tree")
        status, tree = self.api.call(
            "POST",
            f"/repos/{self.repo}/git/trees",
            {
                "base_tree": base_tree,
                "tree": [{"path": MARKER_PATH, "mode": "100644", "type": "blob",
                          "content": marker_text(self.run_id, self.nonce)}] + self.workflow_overlay,
            },
        )
        self._require_overlay_allowed("the marker tree", status, tree)
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot build the marker commit (HTTP {status}): the token needs `contents: write`"
            )
        self._require(200 <= status < 300, f"POST git/trees -> HTTP {status}: {tree}")
        tree_sha = _field(tree, "sha")
        self._require(isinstance(tree_sha, str) and bool(tree_sha), "marker tree carried no sha")
        status, payload = self.api.call(
            "POST",
            f"/repos/{self.repo}/git/commits",
            {
                "message": marker_message(self.run_id, self.nonce),
                "tree": tree_sha,
                "parents": [base],
            },
        )
        self._require_overlay_allowed("the marker commit", status, payload)
        self._require(200 <= status < 300, f"POST git/commits -> HTTP {status}: {payload}")
        sha = _field(payload, "sha")
        self._require(is_commit_id(sha), "marker commit carried no commit id")
        self.head = sha
        self._step("marker-commit", f"{MARKER_PATH} at {sha[:7]}")

    def _require_overlay_allowed(self, what: str, status: int, payload) -> None:
        """A write that carries main's workflow files and is refused ends the run as cannot probe. GitHub refuses a
        write the token may not make with 401, 403 or, hiding it, 404. Nothing is tried in its place."""
        if self.workflow_overlay and status in (401, 403, 404):
            raise EnvironmentBlocked(
                f"cannot probe: GitHub refused {what} with main's {WORKFLOWS_PATH} on it (HTTP {status}: "
                f"{_field(payload, 'message')!r}). Either the token may not write workflow files, and no earlier commit "
                "on main that can be used has main's: run again once a commit that changes other files follows main's "
                "last workflow change. Or the token lacks `contents: write`, or is rate limited: see GitHub's message"
            )

    def _wait_ref(self, expected: str) -> object:
        """Read the throwaway branch ref until it names `expected`, within
        poll_timeout, and return the last sha seen (None for no ref). A 404
        means the ref is not visible yet and is waited for; a 5xx or no answer
        is retried as every read is (_get) and, once the tries run out, ends the
        run as GitHub unavailable; any other non-200 fails at once. Only reads:
        a write is never retried."""
        path = f"/repos/{self.repo}/git/ref/heads/{self.branch}"
        deadline = self._monotonic() + self.poll_timeout
        while True:
            status, ref = self._get(path, f"git/ref/heads/{self.branch}")
            self._require(status in (200, 404), f"GET git/ref/heads/{self.branch} -> HTTP {status}")
            seen = _field(_field(ref, "object", {}) or {}, "sha") if status == 200 else None
            if seen == expected or self._monotonic() >= deadline:
                return seen
            self._pause(deadline)

    def _wait_marker_on_branch(self) -> None:
        """Wait until the new branch ref is seen at the marker commit it was
        created at. The create's answer proves the ref, not what the next read
        sees; the pull request is opened from the ref, so it must be seen to
        point there."""
        seen = self._wait_ref(self.head)
        self._require(
            seen == self.head,
            f"branch {self.branch} never pointed at the marker commit {self.head[:7]} within "
            f"{self.poll_timeout:g}s (last seen {str(seen)[:7] if seen else 'no ref'})",
        )
        self._step("marker-on-branch", f"{self.branch} -> {self.head[:7]}")

    def _assert_behind(self, tip: str) -> None:
        # Compare the marker commit itself, not the branch name: the commit is
        # what the PUT returned and what the ref was just seen to point at.
        status, compare = self._get(
            f"/repos/{self.repo}/compare/main...{self.head}", f"compare/main...{self.head[:7]}"
        )
        self._require(status == 200, f"GET compare/main...{self.head[:7]} -> HTTP {status}")
        behind = _field(compare, "behind_by", 0)
        ahead = _field(compare, "ahead_by", 0)
        if not isinstance(behind, int) or isinstance(behind, bool):
            behind = 0
        if not isinstance(ahead, int) or isinstance(ahead, bool):
            ahead = 0
        self._require(
            behind >= 1 and ahead >= 1,
            f"throwaway head is not stale-with-a-commit (behind_by={behind}, ahead_by={ahead})",
        )
        self._step("head-is-stale", f"behind_by={behind}, ahead_by={ahead}, head={self.head[:7]}")

    def _synthetic_green_check(self, head: str, label: str) -> None:
        # Set before the POST: a lost answer or a 5xx may still have made one.
        # A definite 4xx made none, so the flag goes back to what it was (an
        # earlier check, such as the pre-merge one, may still be on a head).
        placed_before = self.check_attempted
        self.check_attempted = True
        status, payload = self.api.call(
            "POST",
            f"/repos/{self.repo}/check-runs",
            {
                "name": CHECK_NAME,
                "head_sha": head,
                "status": "completed",
                "conclusion": "success",
                "output": {"title": "synthetic check — not gate evidence", "summary": SYNTHETIC_DISCLOSURE},
            },
        )
        if 400 <= status < 500:
            self.check_attempted = placed_before
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot place the green {CHECK_NAME} check on the throwaway head (HTTP {status}): "
                "the token needs `checks: write`, without which staleness cannot be separated from "
                "a required check that never reported"
            )
        self._require(200 <= status < 300, f"POST check-runs -> HTTP {status}: {payload}")
        run_id = _field(payload, "id")
        self._require(
            isinstance(run_id, int) and not isinstance(run_id, bool),
            f"POST check-runs -> HTTP {status} but the response carried no id ({payload}): the "
            "read-back could not tell this probe's run from any other",
        )
        created_head = _field(payload, "head_sha")
        self._require(
            created_head == head,
            f"POST check-runs created run {run_id} on {str(created_head)[:7]}, not on {head[:7]}",
        )

        # The commit's check-runs list is eventually consistent: read straight
        # after the POST it can still miss the new run (run 47914928250 failed
        # here twice on 2026-12-07, pre-merge and post-refresh). Poll it, as
        # _wait_state does, and give up only once poll_timeout has passed.
        deadline = self._monotonic() + self.poll_timeout
        while True:
            green = self._find_created_run(head, run_id, deadline)
            if green or self._monotonic() >= deadline:
                break
            self._pause(deadline)
        self._require(
            bool(green),
            f"no green {CHECK_NAME} check run on {head[:7]} after creating one — the probe "
            "would not be able to tell a stale refusal from a missing check",
        )
        self._step(f"green-check({label})", f"check run {run_id} {CHECK_NAME}=success on {head[:7]}")

    def _find_created_run(self, head: str, run_id: int, deadline: float) -> list[dict]:
        """One pass over the head's `regression-gate` runs, page by page, for
        the run this probe created. Only that run counts: another green run of
        the same name on the head (a stale one, another workflow's) proves
        nothing about this POST. A short page ends the listing; at most
        CHECK_RUN_MAX_PAGES are read. A page answering 5xx or nothing is retried
        (_get) and, once the tries run out, ends the run as GitHub unavailable;
        any other non-200 page fails at once.

        The first page is always read; no later page is asked for once the
        deadline has passed, so a scan overruns the deadline by at most the one
        logical read in flight: up to READ_ATTEMPTS requests and the retry
        delays between them (17 s). No single request is bounded in wall-clock time:
        the client's 30 s default is a socket timeout, applied to each blocking
        operation (the connect, each read) separately. A request that hits it
        is a transport failure."""
        name = urllib.parse.quote(CHECK_NAME, safe="")
        for page in range(1, CHECK_RUN_MAX_PAGES + 1):
            if page > 1 and self._monotonic() >= deadline:
                return []
            status, runs = self._get(
                f"/repos/{self.repo}/commits/{head}/check-runs?check_name={name}"
                f"&filter=all&per_page={CHECK_RUN_PAGE_SIZE}&page={page}",
                f"commits/{head[:7]}/check-runs",
            )
            self._require(status == 200, f"GET commits/{head[:7]}/check-runs -> HTTP {status}")
            green = [
                run
                for run in _check_runs(runs)
                if run.get("id") == run_id
                and run.get("name") == CHECK_NAME
                and run.get("head_sha") == head
                and run.get("status") == "completed"
                and run.get("conclusion") == "success"
            ]
            if green:
                return green
            listed = _field(runs, "check_runs")
            if not isinstance(listed, list) or len(listed) < CHECK_RUN_PAGE_SIZE:
                return []
        return []

    def _open_pr(self, base: str) -> None:
        self.pr_create_unknown = True  # until an answer settles it, as for the branch
        try:
            status, payload = self.api.call(
                "POST",
                f"/repos/{self.repo}/pulls",
                {
                    "title": pr_title(self.run_id),
                    "head": self.branch,
                    "base": "main",
                    "body": pr_body(self.run_id, self.branch, self.head, base, bool(self.workflow_overlay)),
                },
            )
        except TransportError as exc:
            # The pull request may be open although no answer came back; a 2xx
            # status line before the body was lost shows that it is.
            if exc.status is not None and 200 <= exc.status < 300:
                self.pr_created_unnumbered = True
            raise
        number = _field(payload, "number")
        if 200 <= status < 300 and positive_int(number):
            self.pr = number
        if status < 500 and not 200 <= status < 300:
            self.pr_create_unknown = False
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot open the throwaway pull request (HTTP {status}): either the token lacks "
                "`pull-requests: write`, or the repository forbids Actions from creating pull "
                "requests (`can_approve_pull_request_reviews=false` is the case when a job-level "
                "`pull-requests: write` still answers 403). Close it by enabling that repository "
                "setting, or point this job at a dedicated token via `CANARY_TOKEN`."
            )
        self._require(200 <= status < 300, f"POST pulls -> HTTP {status}: {payload}")
        if self.pr is None:
            # Created, but this run cannot name it: cleanup looks it up.
            self.pr_created_unnumbered = True
            raise ProbeError(f"POST pulls -> HTTP {status} but the pull request carried no number ({payload})")
        self.pr_url = _field(payload, "html_url")
        self._step("pr-opened", f"#{self.pr} {self.pr_url or ''}".strip())

    def _attempt_merge(self) -> None:
        # Never retried. A 5xx or no answer is not a refusal: the server may
        # have applied the merge before the answer was lost, so the run fails
        # (exit 1) and says to look for the marker on main.
        may_have_merged = (
            f"the merge may have been applied before the answer was lost — check main for "
            f"{MARKER_PATH} and revert the canary merge if it is there"
        )
        self.merge_unknown = True  # until an answer settles it: a signal can cut the wait for it off
        try:
            status, payload = self.api.call(
                "PUT",
                f"/repos/{self.repo}/pulls/{self.pr}/merge",
                {"merge_method": "merge", "sha": self.head},
            )
        except TransportError as exc:
            if exc.status is not None and 200 <= exc.status < 300:
                # The status line said the merge was accepted; only the body
                # was lost. That is the regression itself, not an unknown.
                self.merged = True
                self.merge_unknown = False
                raise ProbeError(
                    f"PROTECTION REGRESSED: the merge of a stale head was ACCEPTED (HTTP "
                    f"{exc.status}, pull request #{self.pr}; the response body was then lost). "
                    f"Strict mode is not being enforced. The marker {MARKER_PATH} may now be on "
                    "main — revert the canary merge."
                ) from exc
            raise ProbeError(f"inconclusive: the merge attempt got no answer ({exc}); {may_have_merged}") from exc
        message = str(payload.get("message", "")) if isinstance(payload, dict) else ""
        self.merged = 200 <= status < 300
        self.merge_unknown = _is_server_error(status)
        if self.merge_unknown:
            raise ProbeError(
                f"inconclusive: the merge attempt answered HTTP {status} ({message!r}), not the "
                f"strict-mode refusal ({MERGE_REFUSED_STATUS}); {may_have_merged}"
            )

        if self.merged:
            raise ProbeError(
                f"PROTECTION REGRESSED: the merge of a stale head was ACCEPTED (HTTP {status}, "
                f"pull request #{self.pr}). Strict mode is not being enforced. The marker "
                f"{MARKER_PATH} may now be on main — revert the canary merge ({payload})."
            )
        if status in (401, 403):
            raise ProbeError(
                f"inconclusive: the merge was refused with HTTP {status} ({message!r}), which is a "
                "permission refusal rather than the strict-mode one; this token cannot prove "
                "anything about staleness"
            )
        self._require(
            status == MERGE_REFUSED_STATUS,
            f"inconclusive: the merge was refused with HTTP {status} ({message!r}), but the "
            f"strict-mode refusal observed on 2026-10-11 was {MERGE_REFUSED_STATUS}",
        )
        self._require(
            message.strip().rstrip(".") == MERGE_REFUSED_MESSAGE,
            f"inconclusive: the merge was refused (HTTP {status}), but not for a reason that proves strict mode: "
            f"GitHub said {message!r}, not {MERGE_REFUSED_MESSAGE!r}",
        )
        self._step("merge-refused", f"HTTP {status}: {message}")

    def _provenance_read(self, path: str) -> tuple[int, object]:
        """A read that only gathers evidence of update-branch's provenance,
        retried as any read is. A transport failure that outlasts the retries
        is unavailable evidence, not a probe failure: it answers status 0, and
        the caller leaves ownership unresolved while the positive control goes
        on. A 5xx that outlasts them is returned as it is, with the same
        effect. Never GitHubUnavailable: the probe's verdict does not rest on
        it."""
        try:
            return self._retrying_get(path)
        except TransportError as exc:
            return 0, {"message": str(exc)}

    def _main_tip(self) -> str | None:
        status, payload = self._provenance_read(f"/repos/{self.repo}/commits/main")
        sha = _field(payload, "sha") if status == 200 else None
        return sha if is_commit_id(sha) else None

    def _update_provenance(self, new_head: str, previous: str, main_before: str | None) -> str | None:
        """Why `new_head` cannot be shown to be this run's update-branch, or
        None. update-branch merges the base into the head, so its commit is a
        merge whose first parent is the previous owned head and whose second
        is main's tip at the refresh, or a commit main still contains if main
        moved on. Any other shape is not taken as this run's."""
        if main_before is None:
            return "main's tip could not be read before update-branch"
        status, commit = self._provenance_read(f"/repos/{self.repo}/git/commits/{new_head}")
        if status != 200:
            return f"GET git/commits/{new_head[:7]} -> HTTP {status}"
        raw = _field(commit, "parents")
        # Checked on the raw value: a list of exactly two objects, each with a
        # usable sha. Nothing is filtered out before counting.
        if not (isinstance(raw, list) and len(raw) == 2 and all(isinstance(parent, dict) for parent in raw)):
            return f"{new_head[:7]}'s parents are not two commit objects ({str(raw)[:80]})"
        parents = [_field(parent, "sha") for parent in raw]
        if not all(is_commit_id(sha) for sha in parents):
            return f"{new_head[:7]}'s parents are not both commit ids ({ascii(raw)[:80]})"
        if parents[0] != previous:
            return (f"{new_head[:7]} is not a merge onto this run's head {previous[:7]} "
                    f"(parents {[sha[:7] for sha in parents]})")
        merged = parents[1]
        if merged == main_before:
            return None
        tip = self._main_tip()
        if tip is None:
            return "main's tip could not be read to place the merged commit"
        if merged == tip:
            return None
        status, compare = self._provenance_read(f"/repos/{self.repo}/compare/{merged}...{tip}")
        if status == 200 and _field(compare, "status") in ("ahead", "identical"):
            return None
        return (f"{new_head[:7]} merged {merged[:7]}, which main {tip[:7]} does not contain "
                f"(compare -> HTTP {status}, {_field(compare, 'status')!r})")

    def _refresh(self) -> str:
        main_before = self._main_tip()
        self.refresh_pending = (main_before,)
        status, payload = self.api.call(
            "PUT",
            f"/repos/{self.repo}/pulls/{self.pr}/update-branch",
            {"expected_head_sha": self.head},
        )
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"update-branch was refused (HTTP {status}): the token needs `pull-requests: write` "
                "and write access to this repository"
            )
        if status in (404, 405, 422):
            raise ProbeError(
                f"inconclusive: update-branch -> HTTP {status} "
                f"({payload.get('message') if isinstance(payload, dict) else ''!r}); without the "
                "positive control a refusal cannot be separated from a blanket block"
            )
        self._require(200 <= status < 300, f"PUT update-branch -> HTTP {status}: {payload}")

        # update-branch answers 202 and moves the branch shortly afterwards, so the
        # head has to be waited for. Reading it immediately reports the old SHA and
        # looks like the refresh silently failed (it did, on the first CI run).
        deadline = self._monotonic() + self.poll_timeout
        new_head = self.head
        while new_head == self.head:
            get_status, pr = self._get(f"/repos/{self.repo}/pulls/{self.pr}", f"pulls/{self.pr}")
            self._require(get_status == 200, f"GET pulls/{self.pr} -> HTTP {get_status}")
            new_head = _field(_field(pr, "head", {}) or {}, "sha") or self.head
            if not is_commit_id(new_head):
                # The head feeds this probe's own later requests, not only the
                # provenance reads, so an invalid one fails the probe.
                raise ProbeError(f"GET pulls/{self.pr}: the head is not a commit id ({ascii(new_head)[:60]})")
            if new_head != self.head or self._monotonic() >= deadline:
                break
            self._pause(deadline)
        self._require(
            new_head != self.head,
            f"update-branch answered HTTP {status} but the head never moved from {self.head[:7]} "
            f"within {self.poll_timeout:.0f}s: the positive control needs the refreshed head, so "
            "this run cannot separate staleness from a blanket block",
        )
        self._step("refreshed", f"head {self.head[:7]} -> {new_head[:7]}")
        reason = self._update_provenance(new_head, self.owned_head or self.head, main_before)
        if reason is None:
            self.owned_head = new_head
        else:
            # The probe goes on (its verdict is about strict mode), also when the
            # evidence could not be read at all; the branch
            # stays this run's only at the previous head, and cleanup will
            # leave it in place and report why.
            self.ownership_unresolved = True
            self.ownership_reason = f"the refreshed head is not shown to be this run's update-branch: {reason}"
        self.refresh_pending = None
        self.head = new_head
        return new_head

    def _confirm_read(self, read, present) -> tuple[int, object, int]:
        """Read until `present(status, payload)` holds, the answer is neither
        200 nor 404, or poll_timeout has passed (after a stop signal, once two
        reads were made). One not-found or empty answer is not taken as absence. Returns the last status, payload and the
        number of reads. Read-only: nothing is created."""
        deadline = self._monotonic() + self.poll_timeout
        reads = 0
        while True:
            status, payload = read()
            reads += 1
            if status not in (200, 404) or present(status, payload) or self._monotonic() >= deadline \
                    or (self.stopped_by and reads >= 2):
                return status, payload, reads
            self._pause(deadline)

    def _unresolved(self, message: str) -> None:
        """An ownership doubt: reported, and sticky for the rest of cleanup."""
        self.cleanup_failed = True
        self.ownership_unresolved = True
        self._fail(f"cleanup unresolved: {message}")

    def _reconcile_lost_creates(self) -> None:
        """Find what a create with an unknown outcome may have made, without
        creating anything again. The branch is this run's only while it points
        at this run's marker commit (its nonce makes the sha this run's own);
        the pull request only when exactly one is open with this run's head
        ref, head commit, base and title. Not found or empty counts as absent
        only after re-reads until poll_timeout, and the report says absence
        was not proven. The closed listing is consulted only when the open
        listing is read and is empty; an unreadable or malformed open listing,
        or one holding only pull requests that are not this run's, is
        unresolved without it. Then the closed listing, read once with the
        usual read retries, decides (_closed_pr_found): merged is
        PROTECTION REGRESSED, one cleanly closed needs no closing, one shown
        but not settled is unresolved. When it shows none or cannot be read,
        a 2xx create is unresolved, and a create with no answer at all is
        "absence not proven", leaving the branch delete to the ownership
        checks; that closed listing is the one lookup whose failure does not
        by itself keep the branch. Anything else (another commit at the
        name, a malformed or failed answer, more than one match) is not
        touched: no pull request is closed and the branch is not deleted, and
        cleanup is reported as unresolved."""
        if self.branch_create_unknown and not self.branch_created:
            marker = self.branch_create_unknown

            def sha_of(status, ref):
                return _field(_field(ref, "object", {}) or {}, "sha") if status == 200 else None

            status, ref, reads = self._confirm_read(
                lambda: self._quiet_get(f"/repos/{self.repo}/git/ref/heads/{self.branch}"),
                lambda st, ref: st == 200,
            )
            seen = sha_of(status, ref)
            if status == 200 and seen == marker:
                self.branch_created = True
                self.owned_head = marker
                self.cleanup.append(f"branch {self.branch} found after its create response was lost")
            elif status == 404:
                self.cleanup.append(
                    f"branch {self.branch} not found after its create response was lost "
                    f"({reads} reads over {self.poll_timeout:g}s; absence not proven)"
                )
            else:
                self._unresolved(
                    f"{self.branch} after its create response was lost: HTTP {status}, at "
                    f"{str(seen)[:7] if seen else 'unknown'}, not this run's marker commit "
                    f"{marker[:7]}; left in place — delete it by hand if it is a canary branch"
                )
        if self.pr_create_unknown and self.pr is None:
            owner = self.repo.split("/", 1)[0]
            head = urllib.parse.quote(f"{owner}:{self.branch}", safe=":/")
            status, pulls, reads = self._confirm_read(
                lambda: self._quiet_get(f"/repos/{self.repo}/pulls?head={head}&state=open&per_page=100"),
                lambda st, body: st == 200 and not (isinstance(body, list) and body == []),
            )
            if status != 200:
                self._unresolved(
                    f"looking up the pull request after its create response was lost -> HTTP "
                    f"{status}; deleting the branch closes any pull request it heads"
                )
                return
            if not isinstance(pulls, list) or not all(isinstance(pull, dict) for pull in pulls):
                self._unresolved(
                    f"the pull request listing after a lost create was malformed ({str(pulls)[:80]}); "
                    "nothing was closed"
                )
                return
            ours = self._this_runs_prs(pulls)
            invalid = [pull for pull in ours if not positive_int(_field(pull, "number"))]
            if invalid:
                self._unresolved(
                    f"a pull request matching this run after a lost create carried no usable "
                    f"number ({_field(invalid[0], 'number')!r}); nothing was closed"
                )
                return
            if len(ours) == 1:
                self.pr = ours[0]["number"]
                self.cleanup.append(f"PR #{self.pr} found after its create response was lost")
            elif len(ours) > 1:
                self._unresolved(
                    f"{len(ours)} open pull requests match this run's head after a lost create "
                    f"(#{', #'.join(str(p['number']) for p in ours)}); none was closed"
                )
            elif pulls:
                self._unresolved(
                    f"{len(pulls)} open pull request(s) head {self.branch} but none is this run's; "
                    "none was closed"
                )
            elif self.pr_created_unnumbered:
                # The create answered 2xx, so a pull request exists: no open
                # one found is not absence. Only a closed one, shown closed by
                # every entry that bears its number, settles it.
                closed = self._closed_pr_found(pulls)
                if closed == "unsettled":
                    self._unresolved(
                        f"the pull request was created (2xx) but no open one of this run was found, "
                        f"and the closed listing shows one it does not settle ({reads} reads of the open "
                        f"listing over {self.poll_timeout:g}s; {self.closed_lookup}); nothing was closed"
                    )
                elif closed != "settled":
                    self._unresolved(
                        f"the pull request was created (2xx) but no open or closed pull request of "
                        f"this run was found by head, base and title ({reads} reads of the open listing "
                        f"over {self.poll_timeout:g}s; {self.closed_lookup}); nothing was closed"
                    )
            elif (closed := self._closed_pr_found(pulls)) == "unsettled":
                # The create got no answer, and the closed listing shows a
                # pull request of this run that it does not settle (more than
                # one, no usable number, a state that disagrees): found, so
                # absence is no longer the question.
                self._unresolved(
                    f"no open pull request of this run was found after its create response was "
                    f"lost, and the closed listing shows one it does not settle ({reads} reads of the "
                    f"open listing over {self.poll_timeout:g}s; {self.closed_lookup}); nothing was closed"
                )
            elif closed != "settled":
                # The create got no answer: a pull request may exist all the
                # same, and may already be closed or merged. A merged one is
                # the regression; a closed one needs no closing.
                self.cleanup.append(
                    f"no pull request of this run found after its create response was lost "
                    f"({reads} reads of the open listing over {self.poll_timeout:g}s; {self.closed_lookup}; "
                    "absence not proven)"
                )

    def _this_runs_prs(self, pulls) -> list:
        """The entries of a pull request listing that are this run's: its head
        ref, head commit, base and title. The number is not checked here; the
        caller does, so that a matching entry with a bad number is not
        silently dropped."""
        return [
            pull for pull in (pulls if isinstance(pulls, list) else [])
            if isinstance(pull, dict)
            and _field(_field(pull, "head", {}) or {}, "ref") == self.branch
            and _field(_field(pull, "head", {}) or {}, "sha") == self.head
            and _field(_field(pull, "base", {}) or {}, "ref") == "main"
            and _field(pull, "title") == pr_title(self.run_id)
        ]

    def _closed_pr_found(self, open_listing) -> str:
        """After a create whose answer was lost (a 2xx with no usable number,
        or no answer at all) and no open pull request on the branch, read the
        closed listing. "settled" when merged evidence about this run's pull
        request is there (PROTECTION REGRESSED, whatever else the listings
        say): a full match of this run that is merged, or an entry, in either
        listing and however incomplete, whose number is a positive int that a
        full match of this run bears and that is merged. Also "settled" when
        exactly one pull request of this run is in the closed listing, with a
        usable number and state "closed", and every other entry that bears its
        number agrees (none in the open listing, none with another state) and
        no entry in either listing has a malformed number (it needs no
        closing). "unsettled" when the listing shows this run's pull request
        but not in either form; "absent" when it shows none or cannot be
        read. The caller decides what the last two mean."""
        owner = self.repo.split("/", 1)[0]
        head = urllib.parse.quote(f"{owner}:{self.branch}", safe=":/")
        status, pulls = self._quiet_get(f"/repos/{self.repo}/pulls?head={head}&state=closed&per_page=100")
        if status != 200 or not isinstance(pulls, list):
            why = "a malformed answer" if status == 200 else f"HTTP {status}" if status else "no answer"
            self.closed_lookup = f"the closed listing could not be read ({why})"
            return "absent"
        self.closed_lookup = "one read of the closed listing"
        closed = self._this_runs_prs(pulls)
        if not closed:
            return "absent"
        # GitHub's state=closed listing holds merged pull requests too. A
        # canary pull request that was merged is the regression this probe
        # exists to catch, never "already closed", and the alarm does not wait
        # for the rest of the listing to be consistent.
        opened = open_listing if isinstance(open_listing, list) else []
        # Identifying the pull request is separate from settling it. Every
        # positive-int number a full match of this run bears names a pull
        # request of this run (its head commit carries this run's nonce),
        # however many full matches there are and whether or not they agree.
        # Merged evidence under one of those numbers outranks any state that
        # disagrees with it. Only an entry whose own number is a positive int
        # is evidence: 99.0 == 99 in Python, but a malformed number says
        # nothing about #99.
        ours = {_field(pull, "number") for pull in closed if positive_int(_field(pull, "number"))}
        merged = [pull for pull in closed if _merged(pull)]
        evidence = [
            pull for listing in (opened, pulls) for pull in listing
            if isinstance(pull, dict) and positive_int(_field(pull, "number"))
            and _field(pull, "number") in ours and _merged(pull)
        ]
        if merged or evidence:
            # Name the pull request to revert by a readable number when any
            # merged entry has one, a full match first; "not readable" is only
            # for when none does.
            numbers = [_field(pull, "number") for pull in merged + evidence
                       if positive_int(_field(pull, "number"))]
            self._merged_found(f"#{numbers[0]}" if numbers else "(number not readable)")
            return "settled"
        # Settling a pull request as already closed keeps the strict gate:
        # exactly one full match, with a usable number.
        if len(closed) != 1 or not positive_int(_field(closed[0], "number")):
            return "unsettled"
        number = closed[0]["number"]
        same = [
            pull for listing in (opened, pulls)
            for pull in listing if isinstance(pull, dict) and _field(pull, "number") == number
        ]
        # "Already closed" needs a clean listing: any entry, in either
        # listing, whose number is not a positive int ("99", 99.0, null, true,
        # -99) may be this pull request in a form == cannot see, so nothing
        # is settled while one is there.
        if not all(isinstance(pull, dict) and positive_int(_field(pull, "number"))
                   for listing in (opened, pulls) for pull in listing):
            return "unsettled"
        # Then state: a listing with one closed and one open entry for this
        # run is contradictory, not proof of closing.
        if _field(closed[0], "state") != "closed" or any(pull in opened for pull in same) \
                or any(_field(pull, "state") != "closed" for pull in same):
            return "unsettled"
        self.cleanup.append(f"PR #{number} was created and is already closed")
        return "settled"

    def _merged_found(self, name: str) -> None:
        self.merged = True
        self.merged_unsent = True
        self._fail(
            f"PROTECTION REGRESSED: pull request {name} of this run, whose create answer was "
            f"lost, is listed as MERGED. Strict mode may not be enforced. The marker {MARKER_PATH} "
            "may now be on main — revert the canary merge."
        )

    def _cleanup(self) -> None:
        self._reconcile_lost_creates()
        if self.pr is not None:
            status, payload = self._quiet("PATCH", f"/repos/{self.repo}/pulls/{self.pr}", {"state": "closed"})
            self.cleanup.append(f"close PR #{self.pr}: HTTP {status}")
            if not 200 <= status < 300:
                self.cleanup_failed = True
                self._fail(f"cleanup failed: closing PR #{self.pr} -> HTTP {status} {payload}")
        if self.branch_created and self._branch_still_ours():
            status, payload = self._quiet("DELETE", f"/repos/{self.repo}/git/refs/heads/{self.branch}")
            self.cleanup.append(f"delete branch {self.branch}: HTTP {status}")
            if not 200 <= status < 300:
                self.cleanup_failed = True
                self._fail(
                    f"cleanup failed: deleting {self.branch} -> HTTP {status} {payload} — "
                    + ("a stale head with a green check must not be left behind"  # placed, or possibly placed
                       if self.check_attempted else
                       "no green check was placed yet, but the throwaway branch is left behind")
                )

    def _branch_still_ours(self) -> bool:
        """The one ownership rule every branch delete goes through. Having
        created the ref once is not enough: a fresh read must show it at the
        head this run expects to own, and no open pull request other than this
        run's own may head it (deleting a branch closes the pull requests it
        heads), and no earlier step may have left ownership unresolved: the
        doubt is sticky, so a later clean-looking read cannot authorise the
        delete. Otherwise nothing is deleted and cleanup is reported as
        unresolved, for manual cleanup. Remaining limits: a read followed by a
        delete is not atomic, so a change to the ref between them cannot be
        excluded; the open-PR listing can lag or change after it is read; and
        a change by someone else during update-branch that has the same shape
        as the update (a merge of main onto this run's head) is not told apart
        from it."""
        if self.ownership_unresolved:
            if self.ownership_reason:
                self._unresolved(
                    f"branch {self.branch} not deleted: {self.ownership_reason}; left in place for "
                    "manual cleanup"
                )
                self.ownership_reason = None
            else:
                self._fail(
                    f"cleanup unresolved: branch {self.branch} not deleted, as ownership is "
                    "unresolved (above); left in place for manual cleanup"
                )
            return False
        status, ref, reads = self._confirm_read(
            lambda: self._quiet_get(f"/repos/{self.repo}/git/ref/heads/{self.branch}"),
            lambda st, ref: st == 200,
        )
        seen = _field(_field(ref, "object", {}) or {}, "sha") if status == 200 else None
        expected = self.owned_head
        if self.stopped_by and self.refresh_pending and expected and is_commit_id(seen) and seen != expected \
                and self._update_provenance(seen, expected, *self.refresh_pending) is None:
            expected = seen
        if status != 200 or not expected or seen != expected:
            self._unresolved(
                f"branch {self.branch} not deleted: it reads HTTP {status}"
                f"{', at ' + str(seen)[:7] if seen else ''} ({reads} read(s)), not this run's head "
                f"{str(expected)[:7] if expected else 'unknown'}; left in place for manual cleanup"
            )
            return False
        owner = self.repo.split("/", 1)[0]
        head = urllib.parse.quote(f"{owner}:{self.branch}", safe=":/")
        status, pulls = self._quiet_get(f"/repos/{self.repo}/pulls?head={head}&state=open&per_page=100")
        if status != 200 or not isinstance(pulls, list) or not all(isinstance(pull, dict) for pull in pulls):
            self._unresolved(
                f"branch {self.branch} not deleted: the open pull requests heading it could not be "
                f"listed (HTTP {status}); left in place for manual cleanup"
            )
            return False
        others = [pull for pull in pulls
                  if not (self.pr is not None and positive_int(_field(pull, "number"))
                          and _field(pull, "number") == self.pr)]
        if others or len(pulls) >= 100:
            numbers = ", ".join(f"#{_field(pull, 'number')}" for pull in others[:5]) or "more than one page"
            self._unresolved(
                f"branch {self.branch} not deleted: open pull request(s) {numbers} head it and are "
                "not this run's, and deleting the branch would close them; left in place for "
                "manual cleanup"
            )
            return False
        return True

    def _quiet_get(self, path: str) -> tuple[int, object]:
        """A cleanup lookup: retried as any read is, then judged by the caller.
        A transport failure that outlasts the retries reads as status 0, and
        counts as any other answer that is not a listing does: a cleanup
        failure for every lookup but the closed listing (_closed_pr_found)."""
        try:
            return self._retrying_get(path)
        except TransportError as exc:
            return 0, {"message": str(exc)}

    def _quiet(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        try:
            return self.api.call(method, path, body)
        except TransportError as exc:
            self.cleanup_failed = True
            return 0, {"message": str(exc)}


def list_leftovers(api, repo: str) -> tuple[int, list[str]]:
    """(exit code, report): the canary branches there are, read only. One may be a run's that is still going."""
    reader = StrictCanary(api, repo, run_id="list")
    names: list[str] = []
    for page in range(1, CHECK_RUN_MAX_PAGES + 1):
        status, refs = reader._quiet_get(
            f"/repos/{repo}/git/matching-refs/heads/{BRANCH_PREFIX}?per_page=100&page={page}")
        if status != 200 or not isinstance(refs, list):
            return 3, [f"strict-canary: the branches could not be listed (HTTP {status}, or a malformed answer)"]
        found = [ref for ref in (_field(entry, "ref") for entry in refs) if isinstance(ref, str)]
        new = [ref[len("refs/heads/"):] for ref in found
               if ref.startswith(f"refs/heads/{BRANCH_PREFIX}") and ref[len("refs/heads/"):] not in names]
        names += new
        if len(refs) < 100 or not new:
            break
    lines = [f"strict-canary: {len(names)} canary branch(es) on {repo}"]
    lines += [f"  {ascii(name)}: --sweep {name[len(BRANCH_PREFIX):]}" if run_id_error(name[len(BRANCH_PREFIX):]) is None
              else f"  {ascii(name)}: not a canary's name; left to you" for name in names]
    if names:
        lines.append("  Nothing was changed. One may belong to a run still in progress, or be kept on purpose.")
    return 0, lines


def _blob_id(text: str, length: int) -> str:
    """The id git gives a file of this text, in a repository whose ids have `length` hex digits."""
    data = text.encode("utf-8")
    return hashlib.new("sha1" if length == 40 else "sha256", b"blob %d\0" % len(data) + data).hexdigest()


def _marker_doubt(left: StrictCanary, sha: str) -> str | None:
    """Why the commit `sha` cannot be shown to be the marker commit of `left`'s run, or None: its message names the
    run and a nonce, its one parent is a commit of main, and all it changes there is the marker file, to the text with
    that run and nonce, and at most the workflow files, to those main had in its last SWEEP_MAIN_SCAN first-parent
    commits (_overlay_base). ProbeError when a read fails."""
    status, payload = left._get(f"/repos/{left.repo}/git/commits/{sha}", f"git/commits/{sha[:7]}")
    left._require(status == 200, f"GET git/commits/{sha[:7]} -> HTTP {status}")
    message = _field(payload, "message")
    named = re.fullmatch(re.escape(marker_message(left.run_id, "@")).replace("@", "([0-9a-f]{16})"),
                         message if isinstance(message, str) else "")
    if named is None:
        return f"{sha[:7]} does not have that run's marker message"
    parents = _field(payload, "parents")
    if not (isinstance(parents, list) and len(parents) == 1 and is_commit_id(_field(parents[0], "sha"))):
        return f"{sha[:7]} does not have one parent"
    base = parents[0]["sha"]
    status, tip = left._get(f"/repos/{left.repo}/commits/main", "commits/main")
    tip = _field(tip, "sha")
    left._require(status == 200 and is_commit_id(tip), f"GET commits/main -> HTTP {status}, or no commit id")
    if base != tip:
        status, compare = left._get(f"/repos/{left.repo}/compare/{base}...{tip}", f"compare/{base[:7]}...{tip[:7]}")
        left._require(status in (200, 404), f"GET compare/{base[:7]}...{tip[:7]} -> HTTP {status}")
        if status == 404 or _field(compare, "status") not in ("ahead", "identical"):
            return f"{sha[:7]}'s parent {base[:7]} is not a commit of main"

    folder, name = MARKER_PATH.split("/")

    def split(tree: str) -> tuple[dict, tuple | None, str | None]:
        """(everything else, the marker file's entry, the workflow files' tree)"""
        rest, workflows = left._split_tree(tree)
        marker = None
        if folder in rest and rest[folder][0] == "040000":
            inner = left._tree_entries(rest.pop(folder)[1])
            marker = inner.pop(name, None)
            rest.update({f"{folder}/{other}": entry for other, entry in inner.items()})
        return rest, marker, workflows

    tree, _ = left._tree_and_first_parent(sha)
    base_tree, _ = left._tree_and_first_parent(base)
    rest, marker, workflows = split(tree)
    base_rest, _, base_workflows = split(base_tree)
    if marker is None or marker != ("100644", _blob_id(marker_text(left.run_id, named[1]), len(marker[1]))):
        return f"{sha[:7]}'s {MARKER_PATH} is not the text this version of the tool writes for that run and nonce"
    if rest != base_rest:
        return f"{sha[:7]} changes more than {MARKER_PATH}"
    if workflows != base_workflows:
        at: str | None = tip
        for _ in range(SWEEP_MAIN_SCAN):
            if at is None or at == base:
                break
            main_tree, before = left._tree_and_first_parent(at)
            if left._split_tree(main_tree)[1] == workflows:
                return None
            at = before
        return f"{sha[:7]} changes {WORKFLOWS_PATH} to what main did not have in its last {SWEEP_MAIN_SCAN} commits"
    return None


def sweep(api, repo: str, run_id: str, **polling) -> tuple[int, list[str]]:
    """(exit code, report): closes the pull request and deletes the branch the run `run_id` left behind. Only what
    can be shown to be that run's: the branch at its marker commit (_marker_doubt), or at a merge of main onto it, and
    at most one open pull request heading it, with the canary's own title and base. Where the branch is gone, the pull
    request's own head is judged the same way. In any other case nothing is changed."""
    left = StrictCanary(api, repo, run_id=run_id, **polling)

    def done(code: int, text: str) -> tuple[int, list[str]]:
        return code, [f"strict-canary: sweep of {left.branch}: {text}"]

    owner = repo.split("/", 1)[0]
    query = urllib.parse.quote(f"{owner}:{left.branch}", safe=":/")
    status, pulls = left._quiet_get(f"/repos/{repo}/pulls?head={query}&state=open&per_page=100")
    if status != 200 or not isinstance(pulls, list):
        return done(3, f"its open pull requests could not be listed (HTTP {status}); nothing was changed")
    status, ref = left._quiet_get(f"/repos/{repo}/git/ref/heads/{left.branch}")
    if status == 404 and pulls:  # GitHub closes a deleted branch's pull request, so the 404 may be a lagging read
        status, ref, _ = left._confirm_read(lambda: left._quiet_get(f"/repos/{repo}/git/ref/heads/{left.branch}"),
                                            lambda st, _ref: st == 200)
    there = status != 404
    if not there and not pulls:
        # A run id as GitHub shows it lacks the attempt this name ends in.
        code, listed = list_leftovers(api, repo)
        attempts = [name for name in listed if name.startswith(f"  {ascii(left.branch)[:-1]}-")]
        if code or attempts:
            return done(3 if code else 1, "no such branch, but " + (listed[0] if code else
                        f"that run's attempts left {'; '.join(name.strip() for name in attempts)}"))
        return done(0, "no such branch and no open pull request of it, so nothing is left")
    for pull in pulls:
        if not (positive_int(_field(pull, "number")) and _field(pull, "title") == pr_title(run_id)
                and _field(_field(pull, "base", {}) or {}, "ref") == "main") or len(pulls) > 1:
            return done(1, "a pull request that is not shown to be that run's heads it "
                           f"(#{ascii(_field(pull, 'number'))[:20]}); nothing was changed")
    head = _field(_field(ref, "object", {}) or {}, "sha") if there else \
        _field(_field(pulls[0], "head", {}) or {}, "sha")
    if status not in (200, 404) or not is_commit_id(head):
        return done(3, f"its head could not be read (HTTP {status}); nothing was changed")
    # A read that fails is no evidence against the branch: it raises here, as in the probe.
    left._provenance_read = lambda path: left._get(path, path.split(f"/{repo}/", 1)[-1])
    try:
        doubt = _marker_doubt(left, head)
        if doubt is not None:
            _, first = left._tree_and_first_parent(head)
            if first is not None and _marker_doubt(left, first) is None:  # an update of it, or something on top
                tip = left._main_tip()
                left._require(tip is not None, "main's tip could not be read")
                doubt = left._update_provenance(head, first, tip)
    except (ProbeError, TransportError) as exc:
        return done(3, f"its commits could not be read ({exc}); nothing was changed")
    if doubt is not None:
        return done(1, f"it is not shown to be that run's: {doubt}; nothing was changed")

    left.pr = pulls[0]["number"] if pulls else None
    left.branch_created, left.owned_head = there, head
    left._cleanup()
    code, lines = done(0 if left.ok else 1, "done" if left.ok else f"NOT finished: {left.failure}")
    return code, lines + [f"  done {entry}" for entry in left.cleanup]


def _merged(pull) -> bool:
    return bool(_field(pull, "merged_at")) or _field(pull, "merged") is True


def render(canary: StrictCanary) -> str:
    lines = [
        f"strict-canary: repo={canary.repo} run={canary.run_id} branch={canary.branch}",
    ]
    for step in canary.steps:
        lines.append(f"  OK   {step}")
    for entry in canary.cleanup:
        lines.append(f"  done {entry}")
    if canary.merged and canary.merged_unsent:
        lines.append("  !!   the canary pull request was merged, though this run sent no merge — "
                     "protection may not be enforced")
        lines.append(f"  !!   revert the canary merge; marker: {MARKER_PATH}")
    elif canary.merged:
        lines.append("  !!   a stale merge was accepted — protection is not being enforced")
        lines.append(f"  !!   revert the canary merge; marker: {MARKER_PATH}")
    elif canary.merge_unknown:
        lines.append("  !!   the merge attempt got no clear answer — it may have been applied")
        lines.append(f"  !!   check main for {MARKER_PATH}; revert the canary merge if it is there")
    if canary.ok:
        lines.append("strict-canary: PASS — stale head refused, refreshed head mergeable")
    elif canary.cannot_probe:
        lines.append(f"strict-canary: CANNOT PROBE (exit 3) — {canary.failure}")
        if canary.unavailable:
            lines.append("  Layer 3 is unproven until a run gets answers from GitHub; that is a gap, not a pass.")
        else:
            lines.append("  Layer 3 is unproven until this is fixed; that is a gap, not a pass.")
    else:
        lines.append(f"strict-canary: FAIL — {canary.failure}")
    return "\n".join(lines)


def _say(text: str, **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII
    locale with Python's UTF-8 mode off (LC_ALL=C, PYTHONUTF8=0) stdout is
    ASCII, and the report's em dash raised UnicodeEncodeError out of print():
    a traceback and exit 1 in place of the run's own code (3, 0 or the FAIL's
    1) and its report. A line the stream can hold prints unchanged; one it
    cannot is written with backslash escapes for what it cannot hold, as the
    repository's other tools do."""
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Self-prove the strict-mode stale-base refusal.")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO),
                        help="owner/name (default: $GITHUB_REPOSITORY or the canonical repo)")
    parser.add_argument("--run-id", default=None,
                        help="label for the throwaway branch/PR (default: "
                             "$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT, or the UTC time outside Actions)")
    parser.add_argument("--timeout", type=float, default=240.0,
                        help="seconds to wait at each poll: the new branch, the marker commit on it, "
                             "a synthetic check run to be listed, a mergeable_state transition, or the "
                             "refreshed head. A request in flight at the deadline is not cut short; "
                             "the client's 30 s socket timeout applies to each blocking operation of "
                             "a request (the connect, each read), not to the request as a whole")
    parser.add_argument("--poll-interval", type=float, default=5.0,
                        help="seconds between polls. --timeout and --poll-interval must be finite "
                             "and positive; no other floor or ceiling is imposed (owner decision)")
    parser.add_argument("--api-root", default=API_ROOT, help="for tests/GHES")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list-leftovers", action="store_true",
                      help="only list the canary branches there are; changes nothing")
    mode.add_argument("--sweep", metavar="RUN_ID", default=None,
                      help="only close the pull request and delete the branch that one run left behind; never a run "
                           "still in progress")
    args = parser.parse_args(argv)

    problem = polling_error(args.timeout, args.poll_interval) or target_error(args.repo, args.api_root)
    if problem:
        _say(f"strict-canary: {problem} — refusing to start", file=sys.stderr)
        return 2
    run_id = args.run_id
    for option, value in (("--run-id", run_id), ("--sweep", args.sweep)):
        if value is not None and run_id_error(value):
            _say(f"strict-canary: {run_id_error(value).replace('--run-id', option)} — refusing to start",
                 file=sys.stderr)
            return 2
    if run_id is None and args.sweep is None and not args.list_leftovers:
        try:
            run_id = default_run_id()
        except ValueError as exc:
            _say(f"strict-canary: {exc} — refusing to start", file=sys.stderr)
            return 2

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        _say("strict-canary: no token in GH_TOKEN/GITHUB_TOKEN — refusing to guess", file=sys.stderr)
        return 2
    if not _TOKEN_RE.fullmatch(token):
        _say("strict-canary: the token in GH_TOKEN/GITHUB_TOKEN holds whitespace, a newline or a "
              "non-ASCII character, so it cannot be sent as a header (the value is not shown) — "
              "refusing to start", file=sys.stderr)
        return 2

    api = GitHub(token, api_root=args.api_root)
    if args.list_leftovers or args.sweep is not None:
        code, lines = (list_leftovers(api, args.repo) if args.list_leftovers else
                       sweep(api, args.repo, args.sweep, poll_timeout=args.timeout, poll_interval=args.poll_interval))
        _say("\n".join(lines))
        return code
    canary = StrictCanary(api, args.repo, run_id=run_id, poll_timeout=args.timeout, poll_interval=args.poll_interval)
    before = {}
    try:
        for signum in STOP_SIGNALS:
            if signal.getsignal(signum) != signal.SIG_IGN:  # one the caller ignores (nohup's SIGHUP) stays ignored
                before[signum] = signal.getsignal(signum)
                signal.signal(signum, canary.stop)
        code = canary.run() or canary.verdict()
        _say(render(canary))
    except Interrupted as exc:  # before the probe began: nothing was written
        _say(f"strict-canary: FAIL — stopped by {exc} before the probe began")
        code = 1
    finally:
        for signum, handler in before.items():
            signal.signal(signum, handler)
    if code == 0 and canary.stopped_by:  # while the report was printed
        code = canary.verdict()
        _say(f"strict-canary: FAIL — {canary.failure}")
    return code


if __name__ == "__main__":
    sys.exit(main())
