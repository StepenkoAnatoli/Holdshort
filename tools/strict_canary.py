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
Everything happens on a throwaway branch and pull request that are deleted at
the end, on every path:

1. Branch off an older commit of `main` and add a disposable marker commit. The
   head is then *behind* `main` while still carrying a commit `main` lacks — a
   plain ancestor head cannot be used, because GitHub refuses to open a pull
   request with no commits between base and head.
   The new branch ref is read until it is seen at the base before the marker
   is written on it, and again until it names the marker commit; the compare
   below names that commit rather than the branch.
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
   2026-10-11 test observed.
5. Positive control: `update-branch` (the remedy used that day), a fresh green
   check on the new head, and then assert the pull request leaves `behind` and
   becomes mergeable (`clean`, or `unstable` when some non-required check is
   pending — GitHub says `blocked`, not `unstable`, when a required check is the
   obstacle). That separates "staleness was refused" from "this token cannot
   merge anything", which is the failure mode that would make a refusal
   meaningless.
6. Close the pull request and delete the branch. When a create's response was
   lost (a transport failure, or a 5xx), the object is looked up instead of
   created again: the branch by its exact ref, deleted only while it points at
   the base this run created it from; the pull request by head, closed only
   when its head, base and title are this run's. Anything else at those names
   is left in place and reported. Synthetic check runs cannot be deleted; they
   stay on the throwaway commits, which no branch reaches once it is deleted.

The probe never merges on purpose: every path stops at the merge being
*attempted*. A 2xx from that attempt is treated as a protection regression — the
run fails loudly, names the pull request, and warns that the marker file may now
be on `main`. The marker is one inert line, so the blast radius is a revertible
commit and the failure itself is the alarm.

Exit status
-----------
0  every assertion held — Layer 3 is live.
1  the probe ran and the verdict is not PASS: a refusal with an unexpected
   status, a state that never becomes `behind`, a merge that succeeds, or a
   cleanup that fails. An inconclusive canary must never read as a passing one.
   A cleanup failure is exit 1 even when the probe itself stopped with exit 3:
   a throwaway head with a green check may be left behind, which needs a person.
2  misconfiguration — no token at all, a --timeout or --poll-interval that is
   not finite and positive (it could not bound a wait), a GITHUB_RUN_ID or
   GITHUB_RUN_ATTEMPT that is not a positive integer, a token that is not visible
   ASCII, an --api-root that is not
   an http(s) URL with a host, a --repo that is not owner/name, or a --run-id
   that is not a plain ASCII label. Nothing is
   called.
3  the environment refuses a step the probe needs (token scopes, or a repository
   policy such as `can_approve_pull_request_reviews=false`, which blocks
   `GITHUB_TOKEN` from opening pull requests even with `pull-requests: write`).
   That is a configuration gap to close, not a protection verdict, and it is
   reported as such rather than as a pass or as a regression.
   Also exit 3: GitHub itself did not answer a read. Every GET the probe makes
   is retried on a 5xx or a transport failure (no HTTP response at all), up to
   READ_ATTEMPTS tries with READ_RETRY_DELAYS seconds between them; when the last
   try fails too, the run stops as CANNOT PROBE (GitHub unavailable), because an
   outage says nothing about branch protection (run 48322412573 ended with exit
   1 on one `GET commits/<sha>/check-runs -> HTTP 500`). Writes are never
   retried, and the merge attempt keeps its own rules: a 2xx is a regression and
   only HTTP 405 is the refusal. Two kinds of read are retried but never exit 3:
   cleanup's lookups after a lost create (one that never answers is a cleanup
   failure, exit 1) and the diagnostic check-runs listing added to a failed
   positive control (one that never answers is said so; the verdict stays).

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
import base64
import http.client
import ipaddress
import json
import math
import os
import re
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

#: How far behind `main` the throwaway head is cut from. Any ancestor works;
#: going a couple of commits back makes the staleness unambiguous in the log.
STALE_BASE_DEPTH = 2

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
STATE_CLEAN = "clean"
STATE_UNSTABLE = "unstable"
STATE_MERGEABLE = (STATE_CLEAN, STATE_UNSTABLE)

#: The refusal status observed on 2026-10-11 (PR #21's record). 401/403 mean the
#: token cannot merge at all, which makes any refusal meaningless — an
#: inconclusive probe, not a pass.
MERGE_REFUSED_STATUS = 405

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
    runner's network). Cleanup lookups and the diagnostic check-runs listing
    never raise this."""


#: A commit id as GitHub sends it: 40 hex digits (SHA-1) or 64 (SHA-256).
_SHA_RE = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")


def _sha(raw) -> str | None:
    """A commit SHA from a payload, or None. GitHub sends 40 or 64 hex digits;
    anything else counts as missing, so a malformed value fails the probe's own
    check (exit 1) instead of raising on `[:7]` with no verdict, or going into
    a request path where a space or non-ASCII character fails as a transport
    error that is retried and reported as GitHub unavailable (exit 3)."""
    return raw if type(raw) is str and _SHA_RE.fullmatch(raw) else None


def _pr_number_ok(raw) -> bool:
    """A pull request number as GitHub sends it: a positive int (not a bool).
    It goes into request paths, where anything else (a non-ASCII string, a
    '/') made http.client raise with no verdict, or named another resource."""
    return type(raw) is int and raw > 0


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
    is an array), so an array must survive decoding rather than collapse to {}. """
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: a body nested deeper than the parser's limit. It is
        # not a ValueError, and it escaped run() with no verdict — on a merge
        # 2xx that meant no PROTECTION REGRESSED report at all.
        return {}


def _check_runs(payload) -> list[dict]:
    """The object entries of a check-runs listing. A listing whose `check_runs`
    is not an array, and any entry that is not an object, count as nothing
    listed: a malformed body must not raise past the probe's verdict."""
    runs = _field(payload, "check_runs")
    if not isinstance(runs, list):
        return []
    return [run for run in runs if isinstance(run, dict)]


def default_run_id(environ=os.environ) -> str:
    """The label for this run's throwaway branch and pull request.

    In Actions it is `<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>`, so a re-run attempt
    of the same workflow run gets its own branch and a branch an earlier attempt
    left behind cannot make it fail with 422 (owner decision on break-test H6,
    2026-12-08). Both must be positive integers in ASCII digits; anything else
    raises ValueError (the CLI exits 2). A missing or empty GITHUB_RUN_ATTEMPT
    is attempt 1 (a local run that sets only the run id; Actions sets both).
    Without GITHUB_RUN_ID the label is the UTC time to the second, and
    GITHUB_RUN_ATTEMPT is not used."""
    run_id = environ.get("GITHUB_RUN_ID")
    if not run_id:
        return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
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


def marker_text(run_id: str) -> str:
    return (
        "Disposable marker for the strict-mode canary.\n"
        "\n"
        f"Written by tools/strict_canary.py (run {run_id}) on a throwaway branch that\n"
        "the probe deletes before it exits. See it on `main` and the branch\n"
        "protection that requires a green `regression-gate` check in strict mode has\n"
        "regressed: a stale base was allowed to merge.\n"
    )


def pr_title(run_id: str) -> str:
    return f"[canary] strict-mode stale-base refusal probe ({run_id}) — throwaway, auto-closed"


def pr_body(run_id: str, branch: str, head: str, base: str) -> str:
    return (
        "**Throwaway. Opened, probed, and closed automatically by `tools/strict_canary.py`.**\n"
        "\n"
        f"Run `{run_id}` — branch `{branch}`, head `{head[:7]}`, cut from `{base[:7]}` on `main`.\n"
        "\n"
        "It exists to prove Layer 3 of the protection stack is still live: with a green\n"
        "`regression-gate` check sitting on a head that is *behind* `main`, the merge API\n"
        "must refuse; after `update-branch` the same pull request must become mergeable.\n"
        "The probe then closes this pull request and deletes the branch.\n"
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
        self.branch = f"canary/strict-probe-{self.run_id}"
        self.poll_timeout = poll_timeout
        self.poll_interval = poll_interval
        self._sleep = sleep
        self._monotonic = monotonic

        self.steps: list[str] = []
        self.cleanup: list[str] = []
        self.failure: str | None = None
        self.merged = False
        self.merge_unknown = False  # the merge attempt got a 5xx or no answer
        self.check_attempted = False  # a synthetic green check may be on the head
        self.cleanup_failed = False
        self.pr: int | None = None
        self.pr_created_unnumbered = False
        self.pr_url: str | None = None
        self.head: str | None = None
        self.branch_created = False
        # Set when a create's outcome is unknown (its response was lost in
        # transit, or a 5xx came back): cleanup then looks the object up.
        self.branch_create_unknown: str | None = None  # the base it was created from
        self.pr_create_unknown = False
        self.blocked = False
        self.unavailable = False  # blocked because GitHub did not answer a read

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
        self._sleep(max(0.0, min(self.poll_interval, deadline - self._monotonic())))

    def _retrying_get(self, path: str) -> tuple[int, object]:
        """GET `path`, trying again after a 5xx or a transport failure, at most
        READ_ATTEMPTS times in all. Returns the first answer that is not a 5xx;
        once the tries run out, returns the last 5xx or re-raises the last
        TransportError. Only reads come through here: a GET changes nothing, so
        asking again is safe, which is not true of any write."""
        for attempt in range(READ_ATTEMPTS):
            if attempt:
                self._sleep(READ_RETRY_DELAYS[attempt - 1])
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

    def run(self) -> int:
        try:
            self._probe()
        except EnvironmentBlocked as exc:
            self.blocked = True
            self.unavailable = isinstance(exc, GitHubUnavailable)
            self._fail(str(exc))
        except (ProbeError, TransportError) as exc:
            self._fail(str(exc))
        finally:
            self._cleanup()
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
        self._create_branch(base)
        self._wait_branch_visible(base)
        self._create_marker_commit()
        self._wait_marker_on_branch()
        self._assert_behind(tip)
        self._synthetic_green_check(self.head, "pre-merge")
        self._open_pr(base)
        state, _ = self._wait_state({STATE_BEHIND}, "stale head")
        self._require(
            state == STATE_BEHIND,
            f"head never reported {STATE_BEHIND!r} (last state {state!r}): either strict mode is "
            "off, or protection is blocking this pull request for some other reason",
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
            )
        self._step("refreshed-state", f"mergeable_state={state!r}, mergeable={mergeable!r}")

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
        tip = _sha(_field(tip_payload, "sha"))
        self._require(bool(tip), "commits/main returned no sha")

        status, listing = self._get(
            f"/repos/{self.repo}/commits?sha=main&per_page={STALE_BASE_DEPTH + 1}", "commits?sha=main"
        )
        self._require(status == 200, f"GET commits?sha=main -> HTTP {status}")
        self._require(
            isinstance(listing, list) and len(listing) > STALE_BASE_DEPTH,
            f"main history is too short to cut a stale base ({STALE_BASE_DEPTH} back)",
        )
        base = _sha(_field(listing[STALE_BASE_DEPTH], "sha"))
        self._require(bool(base), "history entry carried no sha")
        self._require(base != tip, "picked base equals main's tip, so the head could not be stale")
        self._step("base-picked", f"main {tip[:7]}, stale base {base[:7]}")
        return tip, base

    def _create_branch(self, base: str) -> None:
        try:
            status, payload = self.api.call(
                "POST",
                f"/repos/{self.repo}/git/refs",
                {"ref": f"refs/heads/{self.branch}", "sha": base},
            )
        except TransportError:
            # The branch may exist although no answer came back.
            self.branch_create_unknown = base
            raise
        if status >= 500:
            self.branch_create_unknown = base
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot create the throwaway branch (HTTP {status}): the token needs "
                "`contents: write`"
            )
        self._require(200 <= status < 300, f"POST git/refs -> HTTP {status}: {payload}")
        self.branch_created = True
        self._step("branch-created", self.branch)

    def _create_marker_commit(self) -> None:
        content = base64.b64encode(marker_text(self.run_id).encode("utf-8")).decode("ascii")
        status, payload = self.api.call(
            "PUT",
            f"/repos/{self.repo}/contents/{MARKER_PATH}",
            {
                "message": f"canary: disposable strict-mode probe marker (run {self.run_id})",
                "branch": self.branch,
                "content": content,
            },
        )
        self._require(200 <= status < 300, f"PUT contents/{MARKER_PATH} -> HTTP {status}: {payload}")
        sha = _sha(_field(_field(payload, "commit", {}) or {}, "sha"))
        self._require(bool(sha), "marker commit carried no sha")
        self.head = sha
        self._step("marker-commit", f"{MARKER_PATH} at {sha[:7]}")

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

    def _wait_branch_visible(self, base: str) -> None:
        """The marker PUT resolves the branch by name, so a ref that was created
        but is not visible yet would fail that write. Wait for the ref to be
        seen at the base it was created from before writing on it."""
        seen = self._wait_ref(base)
        self._require(
            seen == base,
            f"branch {self.branch} never resolved to the base {base[:7]} within "
            f"{self.poll_timeout:g}s after it was created (last seen "
            f"{str(seen)[:7] if seen else 'no ref'}); the marker was not written",
        )
        self._step("branch-visible", f"{self.branch} -> {base[:7]}")

    def _wait_marker_on_branch(self) -> None:
        """Wait until the throwaway branch ref names the marker commit. The
        contents PUT answers with the commit, which proves the commit, not what
        the next read of the ref sees; the pull request is opened from the ref,
        so it must be seen to point there."""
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
        try:
            status, payload = self.api.call(
                "POST",
                f"/repos/{self.repo}/pulls",
                {
                    "title": pr_title(self.run_id),
                    "head": self.branch,
                    "base": "main",
                    "body": pr_body(self.run_id, self.branch, self.head, base),
                },
            )
        except TransportError as exc:
            # The pull request may be open although no answer came back; a 2xx
            # status line before the body was lost shows that it is.
            self.pr_create_unknown = True
            if exc.status is not None and 200 <= exc.status < 300:
                self.pr_created_unnumbered = True
            raise
        if status >= 500:
            self.pr_create_unknown = True
        if status in (401, 403):
            raise EnvironmentBlocked(
                f"cannot open the throwaway pull request (HTTP {status}): either the token lacks "
                "`pull-requests: write`, or the repository forbids Actions from creating pull "
                "requests (`can_approve_pull_request_reviews=false` is the case when a job-level "
                "`pull-requests: write` still answers 403). Close it by enabling that repository "
                "setting, or point this job at a dedicated token via `CANARY_TOKEN`."
            )
        self._require(200 <= status < 300, f"POST pulls -> HTTP {status}: {payload}")
        number = _field(payload, "number")
        self.pr_url = _field(payload, "html_url")
        if not _pr_number_ok(number):
            # Created, but by no number this run can use in a path: find it
            # in cleanup the way a lost create is found, by head, base and title.
            self.pr_create_unknown = True
            self.pr_created_unnumbered = True
            raise ProbeError("the pull request create answered with no valid number")
        self.pr = number
        self._step("pr-opened", f"#{self.pr} {self.pr_url or ''}".strip())

    def _attempt_merge(self) -> None:
        # Never retried. A 5xx or no answer is not a refusal: the server may
        # have applied the merge before the answer was lost, so the run fails
        # (exit 1) and says to look for the marker on main.
        may_have_merged = (
            f"the merge may have been applied before the answer was lost — check main for "
            f"{MARKER_PATH} and revert the canary merge if it is there"
        )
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
                raise ProbeError(
                    f"PROTECTION REGRESSED: the merge of a stale head was ACCEPTED (HTTP "
                    f"{exc.status}, pull request #{self.pr}; the response body was then lost). "
                    f"Strict mode is not being enforced. The marker {MARKER_PATH} may now be on "
                    "main — revert the canary merge."
                ) from exc
            self.merge_unknown = True
            raise ProbeError(f"inconclusive: the merge attempt got no answer ({exc}); {may_have_merged}") from exc
        message = str(payload.get("message", "")) if isinstance(payload, dict) else ""
        if _is_server_error(status):
            self.merge_unknown = True
            raise ProbeError(
                f"inconclusive: the merge attempt answered HTTP {status} ({message!r}), not the "
                f"strict-mode refusal ({MERGE_REFUSED_STATUS}); {may_have_merged}"
            )

        if 200 <= status < 300:
            self.merged = True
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
        self._step("merge-refused", f"HTTP {status}: {message}")

    def _refresh(self) -> str:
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
            new_head = _sha(_field(_field(pr, "head", {}) or {}, "sha")) or self.head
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
        self.head = new_head
        return new_head

    def _reconcile_lost_creates(self) -> None:
        """Find what a create whose response was lost may have made. Nothing is
        created again. The branch name is unique to this run, so the branch is
        taken as this run's only while it still points at the base it was
        created from (the marker is written only after a successful create);
        the pull request only when it is open with this run's head, base and
        title. Anything else at those names is left in place and reported."""
        if self.branch_create_unknown and not self.branch_created:
            status, ref = self._quiet_get(f"/repos/{self.repo}/git/ref/heads/{self.branch}")
            seen = _field(_field(ref, "object", {}) or {}, "sha") if status == 200 else None
            if status == 200 and seen == self.branch_create_unknown:
                self.branch_created = True
                self.cleanup.append(f"branch {self.branch} found after its create response was lost")
            elif status == 404:
                self.cleanup.append(f"branch {self.branch} not found after its create response was lost")
            else:
                self.cleanup_failed = True
                self._fail(
                    f"cleanup failed: {self.branch} could not be attributed after its create "
                    f"response was lost (HTTP {status}, at {str(seen)[:7] if seen else 'unknown'}, "
                    f"created from {self.branch_create_unknown[:7]}); left in place — delete it "
                    "by hand if it is a canary branch"
                )
        if self.pr_create_unknown and self.pr is None:
            owner = self.repo.split("/", 1)[0]
            head = urllib.parse.quote(f"{owner}:{self.branch}", safe=":/")
            status, pulls = self._quiet_get(f"/repos/{self.repo}/pulls?head={head}&state=open&per_page=100")
            listed = status == 200 and isinstance(pulls, list)
            ours = self._this_runs_prs(pulls) if listed else []
            if len(ours) == 1:
                self.pr = ours[0]["number"]
                self.cleanup.append(f"PR #{self.pr} found after its create response was lost")
            elif listed and not ours and self.pr_created_unnumbered and self._closed_pr_found(pulls):
                pass
            elif listed and self.pr_created_unnumbered:
                # The create answered 2xx, so a pull request exists: not
                # finding it is not "none of this run's".
                self.cleanup_failed = True
                self._fail(
                    f"cleanup failed: the pull request was created (2xx) but not found by head, "
                    f"base and title ({len(ours)} matching); deleting the branch closes any pull "
                    "request it heads"
                )
            elif listed:
                self.cleanup.append(
                    f"no pull request of this run found after its create response was lost "
                    f"({len(ours)} matching)"
                )
            else:
                # A non-200, or a 200 that is not a list: the lookup did not
                # establish whether the pull request exists.
                self.cleanup_failed = True
                answer = f"HTTP {status}" if status != 200 else f"HTTP 200 with a {type(pulls).__name__}, not a list"
                self._fail(
                    f"cleanup failed: looking up the pull request after its create response was "
                    f"lost -> {answer}; deleting the branch closes any pull request it heads"
                )

    def _this_runs_prs(self, pulls) -> list:
        return [
            pull for pull in (pulls if isinstance(pulls, list) else [])
            if isinstance(pull, dict)
            and _field(_field(pull, "head", {}) or {}, "ref") == self.branch
            and _field(_field(pull, "base", {}) or {}, "ref") == "main"
            and _field(pull, "title") == pr_title(self.run_id)
            and _pr_number_ok(_field(pull, "number"))
        ]

    def _closed_pr_found(self, open_listing) -> bool:
        """After a 2xx create with no usable number and no open match: True if
        exactly one pull request of this run is listed that itself says it is
        closed, so it needs no closing. Anything else (none, several, or one
        whose state is not "closed") leaves the failure to the caller. Only
        called when the open listing had no match at all, so several open
        matches are never overridden by a closed one."""
        owner = self.repo.split("/", 1)[0]
        head = urllib.parse.quote(f"{owner}:{self.branch}", safe=":/")
        status, pulls = self._quiet_get(f"/repos/{self.repo}/pulls?head={head}&state=closed&per_page=100")
        # Uniqueness first, then state: a listing with one closed and one open
        # entry for this run is contradictory, not proof of closing.
        closed = self._this_runs_prs(pulls) if status == 200 else []
        if len(closed) != 1 or _field(closed[0], "state") != "closed":
            return False
        # Every other entry that carries the candidate's number, in either
        # listing and however incomplete, must agree that it is closed: one in
        # the open listing, or one in the closed listing with another state,
        # is contradictory evidence.
        number = closed[0]["number"]
        same = [
            pull for listing in (open_listing, pulls) if isinstance(listing, list)
            for pull in listing if isinstance(pull, dict) and _field(pull, "number") == number
        ]
        if any(pull in (open_listing if isinstance(open_listing, list) else []) for pull in same) \
                or any(_field(pull, "state") != "closed" for pull in same):
            return False
        self.cleanup.append(f"PR #{closed[0]['number']} was created and is already closed")
        return True

    def _cleanup(self) -> None:
        self._reconcile_lost_creates()
        if self.pr is not None:
            status, payload = self._quiet("PATCH", f"/repos/{self.repo}/pulls/{self.pr}", {"state": "closed"})
            self.cleanup.append(f"close PR #{self.pr}: HTTP {status}")
            if not 200 <= status < 300:
                self.cleanup_failed = True
                self._fail(f"cleanup failed: closing PR #{self.pr} -> HTTP {status} {payload}")
        if self.branch_created:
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

    def _quiet_get(self, path: str) -> tuple[int, object]:
        """A cleanup lookup: retried as any read is, then judged by the caller
        (an unanswered lookup is a cleanup failure, since something may be left
        behind). A transport failure that outlasts the retries reads as status 0."""
        try:
            return self._retrying_get(path)
        except TransportError as exc:
            self.cleanup_failed = True
            return 0, {"message": str(exc)}

    def _quiet(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        try:
            return self.api.call(method, path, body)
        except TransportError as exc:
            self.cleanup_failed = True
            return 0, {"message": str(exc)}


def render(canary: StrictCanary) -> str:
    lines = [
        f"strict-canary: repo={canary.repo} run={canary.run_id} branch={canary.branch}",
    ]
    for step in canary.steps:
        lines.append(f"  OK   {step}")
    for entry in canary.cleanup:
        lines.append(f"  done {entry}")
    if canary.merged:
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
    args = parser.parse_args(argv)

    problem = polling_error(args.timeout, args.poll_interval) or target_error(args.repo, args.api_root)
    if problem:
        print(f"strict-canary: {problem} — refusing to start", file=sys.stderr)
        return 2
    run_id = args.run_id
    if run_id is not None and run_id_error(run_id):
        print(f"strict-canary: {run_id_error(run_id)} — refusing to start", file=sys.stderr)
        return 2
    if run_id is None:
        try:
            run_id = default_run_id()
        except ValueError as exc:
            print(f"strict-canary: {exc} — refusing to start", file=sys.stderr)
            return 2

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("strict-canary: no token in GH_TOKEN/GITHUB_TOKEN — refusing to guess", file=sys.stderr)
        return 2
    if not _TOKEN_RE.fullmatch(token):
        print("strict-canary: the token in GH_TOKEN/GITHUB_TOKEN holds whitespace, a newline or a "
              "non-ASCII character, so it cannot be sent as a header (the value is not shown) — "
              "refusing to start", file=sys.stderr)
        return 2

    canary = StrictCanary(
        GitHub(token, api_root=args.api_root),
        args.repo,
        run_id=run_id,
        poll_timeout=args.timeout,
        poll_interval=args.poll_interval,
    )
    code = canary.run()
    print(render(canary))
    return code


if __name__ == "__main__":
    sys.exit(main())
