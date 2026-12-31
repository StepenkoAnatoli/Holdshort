#!/usr/bin/env python3
"""Provider transports for the model comparison runner, chosen by profile.

Each transport turns one prompt into one `CallResult` (answer text, observed
model, counters) or raises `TransportFailure` carrying whatever is known. They
reuse the repository's adapters instead of re-implementing them:

  * **openai** - the Responses API (`POST https://api.openai.com/v1/responses`),
    `store: false`, one `input` string, `reasoning.effort` and
    `max_output_tokens` only when the manifest declares them;
  * **anthropic** - `tools/dispatch_adapter.py` (`dispatch_fn.complete`): its
    endpoint pin, billing qualification, exact payload key set (no `system`, no
    `cache_control`; CLAUDE.md) and its refusal of nonzero cache usage all apply;
  * **gemini** - `tools/gemini_adapter.py`: `to_request`, `parse_response` and
    `live_transport`, which refuses unless its own authorization record is
    qualified;
  * **local** - an OpenAI-compatible `/chat/completions` endpoint for an
    open-weight model (issue #60), with usage parsed by the DeepSeek adapter's
    chat-completions usage parser;
  * **arena** - Arena's OpenAI-compatible gateway
    (`POST https://api.arena.ai/v1/responses`): the OpenAI Responses payload and
    parser unchanged (`store: false`, no `system`, no caching fields). The
    response's `model` is the observed identity; a router model id refuses;
  * **arena router** (`arena_router_transport`) - only for a `kind: "router"`
    profile of a router exhibit manifest: the same payload with a router id;
    the observed model must equal the profile's `expected_observed_model`
    (`arena-router`) exactly. Its `usage.cost` (the price basis) is checked by
    the runner: none, or one over the per-call ceiling, stops the profile;
  * **openrouter** - OpenRouter's Responses endpoint
    (`POST https://openrouter.ai/api/v1/responses`): the OpenAI Responses
    payload plus `provider: {only: [<slug>], allow_fallbacks: false,
    require_parameters: true, data_collection: "deny"}` (and `zdr: true` for a
    private task set; `data_collection: "allow"` only for a route that declares
    it, listed in the authorization's `data_collection_allowed`, never with a
    private task set), with the `X-OpenRouter-Metadata: enabled` header (the
    router metadata names the serving endpoint) and `X-OpenRouter-Cache: false`
    (OpenRouter's response cache would replay one answer for identical prompts).
    The slug is the model's maker (`comparison_manifest.guard_openrouter_route`:
    the namespace, or `xai` for `x-ai/...`),
    and `service_tier: "default"` pins the standard tier. What is pinned is the
    provider and its standard tier, not one endpoint: the base slug also reaches
    the maker's non-tier siblings (`xai/zdr`), which the price sheet accepts only
    at the standard endpoint's model, quantization and pricing (its
    `sibling_endpoints`), and the router metadata names the serving provider,
    not which of its endpoints served. Identity
    (`openrouter_identity`) needs all of: the observed model is the requested id
    (`exact`) or the endpoint's dated id from the route (`dated`); the router
    metadata is present and names the route's `provider_name` as its one
    selected endpoint and on every attempt, at attempt 1, not BYOK, with no
    pipeline stage; the top-level `provider`, where present, names it too; the
    `service_tier`, where reported, is the standard one; the response is not a
    cache replay. Anything else is an `identity-mismatch`. OpenRouter reports the
    serving provider itself (gateway attestation, as with Arena).

Identity (openai and arena): `parse_openai` compares the response's `model` with
the requested id (`identity_check`). The exact id, or the requested id followed
by one dated snapshot suffix `-YYYY-MM-DD` naming a real calendar date, is
accepted. Anything else (`arena-router`, another model, no model) is an
`identity-mismatch`: the answer is kept privately, not scored, its spend is
kept, and the runner stops that profile. Arena's `model` is reported by the
gateway, not by the serving provider. An echoed `reasoning.effort` is recorded;
one that differs from the requested setting is flagged, not failed.

Live egress needs, per provider, the runner's `--live` flag, a key from the
named environment variable and a qualified comparison authorization record bound
to the frozen manifest digest (`guard_authorization`). Every record ships
`unqualified`. Errors never echo a response body or a key; an HTTP error keeps
only its status (`TransportFailure.http_status`).

Counters are the four `tools/usage_attribution.py` counters; a counter the
provider does not expose is None, never 0, and subsets are never added twice.
Two more usage facts ride beside them (`usage_extra`), never inside an
attribution record: `cache_write_input_tokens` (Arena's
`input_tokens_details.cache_write_tokens`, a subset of input: Arena writes its
prompt cache automatically although no caching field is sent, and bills those
tokens at the cache-write rate) and `provider_reported_cost_usd` (Arena's
`usage.cost`, the gateway's own figure, recorded for reconciliation and not
verifiable here).
"""
from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

try:
    import comparison_manifest as cm
    import dispatch_adapter as da
    import dispatch_core as dc
    import gemini_adapter as ga
    import offline_deepseek_adapter as ods
    import usage_attribution as ua
except ImportError:
    from tools import comparison_manifest as cm, dispatch_adapter as da, dispatch_core as dc, gemini_adapter as ga
    from tools import offline_deepseek_adapter as ods, usage_attribution as ua

REPO_ROOT = Path(__file__).resolve().parent.parent
AUTHORIZATION_DIR = REPO_ROOT / "tools" / "comparison" / "authorizations"
OPENAI_ENDPOINT = "https://api.openai.com/v1/responses"
ARENA_ENDPOINT = "https://api.arena.ai/v1/responses"
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/responses"
ENDPOINTS = {"openai": OPENAI_ENDPOINT, "anthropic": da.APPROVED_ENDPOINT, "gemini": ga.KNOWN_ENDPOINTS[0],
             "arena": ARENA_ENDPOINT, "openrouter": OPENROUTER_ENDPOINT}
# Key environment variables; LOCAL_LLM_BASE_URL is the local endpoint, LOCAL_LLM_API_KEY optional.
KEY_ENV = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY",
           "local": "LOCAL_LLM_BASE_URL", "arena": "ARENA_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
LOCAL_KEY_ENV = "LOCAL_LLM_API_KEY"
# A response body larger than this is a recorded failure (`response-too-large`), never parsed or kept; its
# usage is unknown, so the cell keeps its reservation. The packet's answers are a few kilobytes.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# The deepest a provider document may nest, in containers (`[]` is 1 deep): far above what a provider sends (its
# documents nest under ten deep) and far below the least json limit of the interpreters this runs on (about 990 on
# Python 3.10, less the caller's frames). Python's own limit is no bound. It differs between versions and between
# json.loads and json.dumps, and from 3.14 it follows the C stack, so a body json.loads took could raise
# RecursionError when the runner wrote the document back to its raw file after the paid call, and the run ended
# (newer-python (3.14), 2026-12-20). A document nested deeper is a malformed response on every interpreter.
MAX_JSON_DEPTH = 256
TOO_DEEP = f"provider response nests deeper than {MAX_JSON_DEPTH} containers; usage is unknown"


def nested_deeper_than(doc, limit: int = MAX_JSON_DEPTH) -> bool:
    """Whether parsed JSON `doc` nests its objects and arrays more than `limit` deep. It keeps one iterator per open
    container, so it never recurses and holds at most `limit` of them, however deep or wide `doc` is."""
    if not isinstance(doc, (dict, list)):
        return False
    open_containers = [iter(doc.values() if isinstance(doc, dict) else doc)]
    while open_containers:
        for child in open_containers[-1]:
            if isinstance(child, (dict, list)):
                if len(open_containers) >= limit:
                    return True
                open_containers.append(iter(child.values() if isinstance(child, dict) else child))
                break
        else:
            open_containers.pop()
    return False


# Sent on every request `_post_json` makes (OpenAI, Arena, local). Arena's edge refuses urllib's default
# `Python-urllib/3.x` agent with HTTP 403 (Cloudflare error 1010), which would stop the provider at its first cell.
USER_AGENT = "holdshort-model-comparison/1"
AUTH_FIELDS = {"schema_version", "provider", "status", "endpoint", "manifest_sha256", "profiles",
               "spend_allowance_usd", "max_calls", "approved_by", "approved_at", "expires_at", "notes"}
# Optional: the owner's statement, written at run time and never committed, that this provider may receive a private
# (held-out) task set because it does not train on API inputs. Its only value is "approved".
PRIVATE_SETS_FIELD = "private_task_sets"
PRIVATE_SETS_APPROVED = "approved"
# Required on an OpenRouter record, refused on any other: the owner's statement that NO plugin default (enforced or
# not) is on in the OpenRouter workspace the run key belongs to, {"workspace_id": ..., "checked_at": <instant>}. Every
# request disables the documented plugin ids (OPENROUTER_PLUGIN_IDS), but other plugins have no documented id, an
# enforced default ("Prevent overrides") blocks a request's disable, and no API reads plugin settings, so only the
# owner can state it. Run-scoped: checked_at is at most PLUGIN_STATEMENT_MAX_AGE before now and not after it. The
# workspace is compared with the run key's own (openrouter_key_problems).
PLUGIN_FREE_FIELD = "plugin_free_workspace"
PLUGIN_STATEMENT_MAX_AGE = timedelta(hours=24)
WORKSPACE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# Optional, also written at run time and never committed: the profiles whose openrouter route declares
# data_collection "allow" that the owner lets run (a list of distinct profile ids)
DATA_COLLECTION_FIELD = "data_collection_allowed"
OPTIONAL_AUTH_FIELDS = {PRIVATE_SETS_FIELD, DATA_COLLECTION_FIELD, PLUGIN_FREE_FIELD}
COUNTERS = ua.COUNTER_FIELDS


class TransportFailure(RuntimeError):
    """A failed or refused call, with what is known about it. `sent` says whether a request left."""

    def __init__(self, message: str, *, reason: str, sent: bool, counters: Optional[dict] = None,
                 observed_model: Optional[str] = None, raw=None, status: str = "failed",
                 http_status: Optional[int] = None, identity: Optional[str] = None,
                 echo: Optional[dict] = None, usage_extra: Optional[dict] = None,
                 fingerprint: Optional[dict] = None):
        super().__init__(message)
        self.usage_extra = usage_extra
        self.fingerprint = fingerprint
        self.http_status = http_status
        self.identity = identity
        self.echo = echo
        self.reason = reason
        self.sent = sent
        self.counters = counters
        self.observed_model = observed_model
        self.raw = raw
        self.status = status


@dataclass
class CallResult:
    text: str
    observed_model: Optional[str]
    counters: Optional[dict]
    status: str                # completed | truncated
    finish: str
    raw: dict = field(repr=False)
    identity: Optional[str] = None   # exact | dated | mismatch, where the transport checks it
    echo: Optional[dict] = None      # settings the provider echoed (reasoning effort)
    usage_extra: Optional[dict] = None  # cache_write_input_tokens, provider_reported_cost_usd (Responses only)
    fingerprint: Optional[dict] = None  # response_id, service_tier, trace_id where the response carries them


def key_value(env, name: str):
    """A key from the environment, or None when it is unset, empty or only whitespace (absent, never sent)."""
    value = env.get(name)
    return value if type(value) is str and value.strip() else None


def key_problem(env, name: str) -> Optional[str]:
    """Why a key (or endpoint) variable cannot be used, or None. Unset, empty or whitespace-only is absent; a
    value holding whitespace, a control character or a non-ASCII character anywhere (a pasted trailing newline)
    is refused, never trimmed: a key is sent exactly as given or not at all. The value is never echoed."""
    if key_value(env, name) is None:
        return f"{name} is not set in the environment"
    if any(not 0x21 <= ord(ch) <= 0x7E for ch in env[name]):
        return (f"{name} contains whitespace, control or non-ASCII characters; a key is sent exactly as given and "
                "never trimmed, so correct the variable")
    return None


def null_counters() -> dict:
    return {name: None for name in COUNTERS}


USAGE_EXTRA_FIELDS = ("cache_write_input_tokens", "provider_reported_cost_usd")
# a provider-reported cost above this is not a per-call figure; it is recorded as unknown
MAX_REPORTED_COST_USD = 1_000_000


def null_usage_extra() -> dict:
    return {name: None for name in USAGE_EXTRA_FIELDS}


def reported_cost(value) -> Optional[float]:
    """A provider-reported dollar figure (Arena's `usage.cost`): a finite number from 0 to MAX_REPORTED_COST_USD,
    else None (absent or malformed; never guessed, never 0)."""
    if type(value) not in (int, float):
        return None
    try:
        # the range first: math.isfinite(10**400) raises OverflowError, and float() of it would too
        valid = 0 <= value <= MAX_REPORTED_COST_USD and math.isfinite(value)
    except OverflowError:
        return None
    return float(value) if valid else None


def checked_counters(values: dict) -> dict:
    """The four counters, each a non-negative int or None, subsets within their totals."""
    try:
        return ua._counters({name: values.get(name) for name in COUNTERS})
    except ua.AttributionError as error:
        raise ValueError(str(error)) from None


# --------------------------------------------------------------------------- authorization

# YYYY-MM-DD, T or space, HH:MM[:SS[.fraction]], then Z or a +HH:MM / +HHMM / +HH offset. Parsed here, not by
# datetime.fromisoformat, whose accepted forms differ between Python 3.10 and 3.11+ (".5", "+0000").
INSTANT = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:[.,]([0-9]{1,6}))?)?"
                     r"(Z|z|[+-][0-9]{2}(?::?[0-9]{2})?)")
INSTANT_FORM = ("an ISO-8601 instant with a timezone, for example 2026-12-01T09:00:00Z (seconds optional; a fraction "
                "of 1-6 digits; Z or an offset +HH:MM, +HHMM or +HH)")


def parse_instant(value) -> Optional[datetime]:
    """The aware datetime an authorization window names, or None when it is not INSTANT_FORM."""
    match = INSTANT.fullmatch(value) if type(value) is str else None
    if match is None:
        return None
    year, month, day, hour, minute, second, fraction, zone = match.groups()
    if zone in ("Z", "z"):
        offset = timezone.utc
    else:
        digits = zone[1:].replace(":", "")
        hours, minutes = int(digits[:2]), int(digits[2:] or 0)
        if hours > 23 or minutes > 59:
            return None
        delta = timedelta(hours=hours, minutes=minutes)
        offset = timezone(-delta if zone[0] == "-" else delta)
    try:
        return datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0),
                        int((fraction or "0").ljust(6, "0")), tzinfo=offset)
    except ValueError:
        return None


def _instant(value, what):
    parsed = parse_instant(value)
    if parsed is None:
        raise TransportFailure(f"comparison authorization {what} must be {INSTANT_FORM}",
                               reason="authorization", sent=False, status="refused")
    return parsed


def private_sets_approved(record) -> bool:
    """Whether a comparison authorization record approves sending a private task set to its provider."""
    return isinstance(record, dict) and record.get(PRIVATE_SETS_FIELD) == PRIVATE_SETS_APPROVED


def guard_authorization(provider: str, record, *, manifest_sha256: str, profile_id: str,
                        endpoint: Optional[str], now: datetime, private_task_set: bool = False,
                        data_collection: str = "deny") -> dict:
    """Refuse unless the record is qualified for this provider, manifest digest and profile; for a private task set,
    unless it also carries `private_task_sets: "approved"` (reason `private-egress`); for a profile whose route
    declares data_collection "allow", unless the record lists it in `data_collection_allowed`."""
    def refuse(message):
        raise TransportFailure(message, reason="authorization", sent=False, status="refused")
    if not isinstance(record, dict) or not AUTH_FIELDS <= set(record) <= AUTH_FIELDS | OPTIONAL_AUTH_FIELDS:
        refuse(f"comparison authorization must hold exactly {sorted(AUTH_FIELDS)}, plus an optional "
               f"{PRIVATE_SETS_FIELD} and {DATA_COLLECTION_FIELD} (and, for OpenRouter, {PLUGIN_FREE_FIELD})")
    if PRIVATE_SETS_FIELD in record and record[PRIVATE_SETS_FIELD] != PRIVATE_SETS_APPROVED:
        refuse(f"comparison authorization {PRIVATE_SETS_FIELD} must be {PRIVATE_SETS_APPROVED!r} when present")
    allowed = record.get(DATA_COLLECTION_FIELD, [])
    if (not isinstance(allowed, list) or len(set(map(str, allowed))) != len(allowed)
            or any(type(p) is not str or not p.strip() for p in allowed)):
        refuse(f"comparison authorization {DATA_COLLECTION_FIELD} must be a list of distinct profile ids when "
               "present")
    if record["schema_version"] != 1 or record["provider"] != provider:
        refuse(f"comparison authorization is not a version 1 record for {provider}")
    if record["status"] != "qualified":
        refuse(f"comparison authorization for {provider} is {record['status']!r}; live calls need an "
               "owner-qualified record")
    if record["manifest_sha256"] != manifest_sha256:
        refuse(f"comparison authorization for {provider} approves a different manifest digest")
    if not isinstance(record["profiles"], list) or profile_id not in record["profiles"]:
        refuse(f"comparison authorization for {provider} does not approve profile {profile_id}")
    if provider == "local":
        if type(record["endpoint"]) is not str or not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", record["endpoint"]):
            refuse("local comparison authorization must name the endpoint base URL")
        if endpoint != record["endpoint"]:
            refuse(f"{KEY_ENV['local']} does not equal the endpoint the local authorization approves")
    elif record["endpoint"] != ENDPOINTS[provider]:
        refuse(f"comparison authorization for {provider} does not name the known endpoint")
    if type(record["max_calls"]) is not int or record["max_calls"] <= 0:
        refuse("comparison authorization max_calls must be a positive integer")
    allowance = record["spend_allowance_usd"]
    if provider != "local" and (type(allowance) not in (int, float) or isinstance(allowance, bool)
                                or not math.isfinite(allowance) or allowance <= 0):
        refuse("comparison authorization spend_allowance_usd must be a positive number")
    if type(record["approved_by"]) is not str or not record["approved_by"].strip():
        refuse("comparison authorization must name who approved it")
    approved = _instant(record["approved_at"], "approved_at")
    expires = _instant(record["expires_at"], "expires_at")
    if not approved <= now < expires:
        refuse(f"comparison authorization for {provider} is not current (approved_at <= now < expires_at)")
    if provider == "openrouter":
        statement = record.get(PLUGIN_FREE_FIELD)
        if not isinstance(statement, dict) or set(statement) != {"workspace_id", "checked_at"}:
            refuse(f"OpenRouter comparison authorization must carry {PLUGIN_FREE_FIELD}: {{\"workspace_id\": ..., "
                   "\"checked_at\": ...}, the owner's statement that no plugin default, enforced or not, is on in the "
                   "workspace of the run key")
        if type(statement["workspace_id"]) is not str or not WORKSPACE_ID.fullmatch(statement["workspace_id"]):
            refuse(f"comparison authorization {PLUGIN_FREE_FIELD}.workspace_id is not a workspace id")
        checked = _instant(statement["checked_at"], f"{PLUGIN_FREE_FIELD}.checked_at")
        if not now - PLUGIN_STATEMENT_MAX_AGE <= checked <= now:
            refuse(f"comparison authorization {PLUGIN_FREE_FIELD}.checked_at must be within "
                   f"{PLUGIN_STATEMENT_MAX_AGE.total_seconds() / 3600:g} h before now (a statement for this run)")
    elif PLUGIN_FREE_FIELD in record:
        refuse(f"{PLUGIN_FREE_FIELD} is an OpenRouter statement; a {provider} record may not carry it")
    if private_task_set and not private_sets_approved(record):
        raise TransportFailure(private_egress_message(provider), reason="private-egress", sent=False,
                               status="refused")
    if data_collection == "allow":
        if private_task_set:
            raise TransportFailure(f"profile {profile_id}: a private task set is never sent to a route that allows "
                                   "data collection", reason="private-egress", sent=False, status="refused")
        if profile_id not in allowed:
            refuse(f"profile {profile_id}: its route lets the provider collect the prompt (data_collection: allow); "
                   f"the {provider} comparison authorization must list it in {DATA_COLLECTION_FIELD} (the owner's "
                   "run-time approval)")
    elif data_collection != "deny":
        refuse(f"profile {profile_id}: unknown data_collection {data_collection!r}")
    return record


def private_egress_message(provider: str) -> str:
    return (f"this manifest's task set is private and the {provider} comparison authorization does not carry "
            f'{PRIVATE_SETS_FIELD}: "{PRIVATE_SETS_APPROVED}" (the owner\'s run-time approval that {provider} does not '
            "train on API inputs); nothing was sent")


def load_authorization_record(provider: str, directory: Path = AUTHORIZATION_DIR):
    path = Path(directory) / f"{provider}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise TransportFailure(f"comparison authorization for {provider} is unreadable",
                               reason="authorization", sent=False, status="refused") from None


# --------------------------------------------------------------------------- HTTP

def unparsed_body(body: bytes) -> dict:
    """A paid body that is not a JSON document, as kept in the private raw file (never exported)."""
    return {"unparsed_body": body.decode("utf-8", errors="replace"), "unparsed_body_bytes": len(body)}


# Response headers kept as metadata fingerprints when present (Arena's request trace id).
FINGERPRINT_HEADERS = ("x-arena-trace-id", "x-openrouter-cache-status")


def _post_json(url: str, payload: dict, headers: dict, *, timeout_s: float, opener,
               received: Optional[dict] = None) -> dict:
    """POST one JSON document; `received`, when given, gets the FINGERPRINT_HEADERS the response carries."""
    # the User-Agent is fixed: a caller's header of any letter case is dropped, never sent beside it
    headers = {k: v for k, v in headers.items() if k.lower() != "user-agent"}
    request = urllib.request.Request(method="POST", url=url, data=json.dumps(payload).encode("utf-8"),
                                     headers={**headers, "content-type": "application/json",
                                              "user-agent": USER_AGENT})
    body = None
    try:
        with opener.open(request, timeout=timeout_s) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            got = getattr(response, "headers", None)
            if received is not None and got is not None and callable(getattr(got, "get", None)):
                for name in FINGERPRINT_HEADERS:
                    received[name] = got.get(name)
        if len(body) > MAX_RESPONSE_BYTES:
            raise TransportFailure(f"provider response exceeds {MAX_RESPONSE_BYTES} bytes; it is not parsed or "
                                   "kept, and usage is unknown", reason="response-too-large", sent=True)
        doc = json.loads(body.decode("utf-8"))
        if nested_deeper_than(doc):  # paid for, so kept as its bytes, as a body json.loads refuses is
            failure = TransportFailure(TOO_DEEP, reason="malformed-response", sent=True, raw=unparsed_body(body))
            failure.document = doc  # for the caller's identity check of its top level (_identify_too_deep); not kept
            raise failure
        return doc
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        # the body may hold request material; only the status is kept
        raise TransportFailure(f"provider HTTP request failed with status {code}; usage is unknown",
                               reason="http-error", sent=True, http_status=code) from None
    except urllib.error.URLError:
        raise TransportFailure("provider connection failed; usage is unknown", reason="connection",
                               sent=True) from None
    except (ValueError, UnicodeError, RecursionError):
        # the body was paid for: it is kept in the private raw file, as a completed cell's is
        raise TransportFailure("provider response is not valid JSON; usage is unknown",
                               reason="malformed-response", sent=True,
                               raw=None if body is None else unparsed_body(body)) from None
    except dc.DispatchRefused as error:
        raise TransportFailure(str(error), reason="redirect-refused", sent=True) from None


def _timeout(value) -> float:
    if type(value) not in (int, float) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise TransportFailure("per-call timeout must be a finite positive number", reason="config",
                               sent=False, status="refused")
    return float(value)


def _provider_token(value) -> str:
    """A provider-supplied status or reason as recorded in a failure message (exported in cells.jsonl): a
    short identifier is kept, anything else (free text, another type) becomes `<unrecognized>`, so no
    response text reaches the tracked evidence."""
    if type(value) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", value):
        return value
    return "<unrecognized>" if value is not None else "None"


def _settings_guard(provider: str, settings: dict, allowed: set) -> None:
    undeclared = sorted(set(settings) - allowed)
    if undeclared:
        raise TransportFailure(f"{provider} transport does not model settings {undeclared}",
                               reason="undeclared-setting", sent=False, status="refused")


# --------------------------------------------------------------------------- identity and echoed settings

DATED_SUFFIX = re.compile(r"-([0-9]{4})-([0-9]{2})-([0-9]{2})")
FINGERPRINT_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def fingerprint_token(value) -> Optional[str]:
    """A response metadata value as exported: a short visible token, `<unrecognized>` for anything else (free
    text, another type), None when absent."""
    if value is None:
        return None
    return value if type(value) is str and FINGERPRINT_TOKEN.fullmatch(value) else "<unrecognized>"


def response_fingerprint(doc: dict, trace_id=None) -> dict:
    """`id`, `service_tier` and the `x-arena-trace-id` header, where present: they tie a cell to the provider's
    record of the request without exporting any response text."""
    return {"response_id": fingerprint_token(doc.get("id")), "service_tier": fingerprint_token(doc.get("service_tier")),
            "trace_id": fingerprint_token(trace_id)}


def router_identity_check(expected, observed) -> str:
    """`exact` when a router answered as its expected router id, else `mismatch`: no dated suffix, and no real
    model id (which would mean the gateway named a model the exhibit does not measure)."""
    if type(expected) is str and expected and type(observed) is str and observed == expected:
        return "exact"
    return "mismatch"


def identity_check(requested, observed) -> str:
    """`exact`, `dated` (the requested id plus one `-YYYY-MM-DD` snapshot suffix that is a real calendar date)
    or `mismatch` (anything else: another model, a router, a longer or malformed suffix, no model)."""
    if type(requested) is not str or type(observed) is not str or not requested:
        return "mismatch"
    if observed == requested:
        return "exact"
    if observed.startswith(requested):
        match = DATED_SUFFIX.fullmatch(observed[len(requested):])
        if match:
            try:
                date(*(int(part) for part in match.groups()))
            except ValueError:
                return "mismatch"
            return "dated"
    return "mismatch"


def reasoning_echo(doc: dict, requested_effort) -> dict:
    """The reasoning effort the response echoes (a short token, or None when it carries none) and whether it
    differs from the requested setting. A difference is flagged, never a failure."""
    reasoning = doc.get("reasoning")
    if not isinstance(reasoning, dict) or "effort" not in reasoning:
        return {"reasoning_effort_echoed": False, "reasoning_effort": None, "reasoning_effort_differs": False}
    value = reasoning["effort"]
    return {"reasoning_effort_echoed": True,
            "reasoning_effort": None if value is None else _provider_token(value),
            "reasoning_effort_differs": requested_effort is not None and value != requested_effort}


# --------------------------------------------------------------------------- OpenAI Responses

def openai_payload(model: str, prompt: str, settings: dict, *, provider: str = "openai") -> dict:
    _settings_guard(provider, settings, {"max_output_tokens", "reasoning_effort"})
    payload = {"model": model, "input": prompt, "max_output_tokens": settings["max_output_tokens"],
               "store": False}
    if "reasoning_effort" in settings:
        payload["reasoning"] = {"effort": settings["reasoning_effort"]}
    return payload


def _openai_identity(doc: dict, requested, expected_observed, identity_fn) -> tuple:
    """(observed, identity, why) for a Responses document, as parse_openai checks it: the top-level model, and what
    the profile's identity check reads. No check recurses (OpenRouter's walk of usage keeps its own stack:
    tool_use_problem, _nonzero), so a document refused for its depth is checked too, however deep."""
    observed = doc.get("model") if type(doc.get("model")) is str else None
    mismatch_why = None
    if identity_fn is not None:
        identity, mismatch_why = identity_fn(doc, observed)
    elif expected_observed is not None:
        identity = router_identity_check(expected_observed, observed)
    else:
        identity = None if requested is None else identity_check(requested, observed)
    return observed, identity, mismatch_why


def _identify_too_deep(failure: TransportFailure, requested, *, expected_observed=None, identity_fn=None) -> None:
    """A Responses document _post_json refused for its depth still gets the identity check parse_openai gives it, as
    one with malformed usage does, so an answer from another model json.loads parsed stops its profile however deeply
    it nests (break test of fd17a8b; for OpenRouter's tool counters, of d4d926a)."""
    doc = failure.__dict__.pop("document", None)
    if isinstance(doc, dict):
        failure.observed_model, failure.identity, _ = _openai_identity(doc, requested, expected_observed, identity_fn)


def parse_openai(doc, requested: Optional[str] = None, requested_effort: Optional[str] = None, *,
                 expected_observed: Optional[str] = None, trace_id=None,
                 identity_fn: Optional[Callable] = None) -> CallResult:
    """A Responses document. With `requested`, the observed model is checked (identity_check): a usable answer
    from another model raises `identity-mismatch` with status completed, so it is recorded, kept and unscored.
    With `expected_observed` (a router profile), the observed model must equal it exactly instead. With
    `identity_fn(doc, observed) -> (identity, why)` (OpenRouter), that check decides instead."""
    if not isinstance(doc, dict):
        raise TransportFailure("provider response is not an object", reason="malformed-response", sent=True,
                               raw={"unexpected_document": doc})
    observed, identity, mismatch_why = _openai_identity(doc, requested, expected_observed, identity_fn)
    echo = reasoning_echo(doc, requested_effort)
    seen = {"identity": identity, "echo": echo, "usage_extra": null_usage_extra(),
            "fingerprint": response_fingerprint(doc, trace_id)}
    usage = doc.get("usage")
    counters = null_counters()
    if isinstance(usage, dict):
        # the provider's own cost is read before the token counters are validated, so a failure carries it
        seen["usage_extra"]["provider_reported_cost_usd"] = reported_cost(usage.get("cost"))
    if usage is not None:
        try:
            if not isinstance(usage, dict):
                raise ValueError("usage is not an object")
            inputs = usage.get("input_tokens_details") or {}
            outputs = usage.get("output_tokens_details") or {}
            if not isinstance(inputs, dict) or not isinstance(outputs, dict):
                raise ValueError("usage details are not objects")
            counters = checked_counters({
                "input_tokens": usage.get("input_tokens"),        # includes cached input
                "cached_input_tokens": inputs.get("cached_tokens"),
                "output_tokens": usage.get("output_tokens"),      # includes reasoning
                "reasoning_output_tokens": outputs.get("reasoning_tokens")})
            total = usage.get("total_tokens")
            if total is not None and None not in (counters["input_tokens"], counters["output_tokens"]) \
                    and total != counters["input_tokens"] + counters["output_tokens"]:
                raise ValueError("total_tokens is not input_tokens + output_tokens")
            # Arena: prompt-cache writes, a subset of input apart from the cache reads (cached_tokens)
            written = inputs.get("cache_write_tokens")
            if written is not None and (type(written) is not int or not 0 <= written <= ua.LARGEST_NUMBER):
                raise ValueError("cache_write_tokens must be a non-negative integer")
            if written is not None and counters["input_tokens"] is not None \
                    and written + (counters["cached_input_tokens"] or 0) > counters["input_tokens"]:
                raise ValueError("cache_write_tokens and cached_tokens exceed input_tokens")
            seen["usage_extra"]["cache_write_input_tokens"] = written
        except (ValueError, OverflowError) as error:
            raise TransportFailure(f"malformed usage counters: {error}", reason="malformed-usage", sent=True,
                                   observed_model=observed, raw=doc, **seen) from None
    status = doc.get("status")
    texts = []
    refused = False
    for item in doc.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "output_text" and type(part.get("text")) is str:
                    texts.append(part["text"])
                elif isinstance(part, dict) and part.get("type") == "refusal":
                    refused = True
    text = "".join(texts)
    if status == "incomplete":
        reason = (doc.get("incomplete_details") or {}).get("reason")
        raise TransportFailure(f"response incomplete ({_provider_token(reason)}); truncated output is an observed failure",
                               reason="truncated", sent=True, counters=counters, observed_model=observed,
                               raw=doc, status="truncated", **seen)
    if status != "completed" or refused or not text.strip():
        raise TransportFailure(f"response status {_provider_token(status)} without a usable answer", reason="no-answer",
                               sent=True, counters=counters, observed_model=observed, raw=doc, **seen)
    if identity == "mismatch":
        if mismatch_why is not None:
            text = mismatch_why
        else:
            why = (f"is not the router's expected {expected_observed} (a router profile accepts that id exactly)"
                   if expected_observed is not None else
                   f"is neither the requested {requested} nor it with a dated snapshot suffix")
            text = f"observed model {_provider_token(observed)} {why}"
        raise TransportFailure(
            f"{text}; the answer is kept privately, not scored, and the profile stops", reason="identity-mismatch",
            status="completed", sent=True, counters=counters, observed_model=observed, raw=doc, **seen)
    return CallResult(text, observed, counters, "completed", "completed", doc, **seen)


def _responses_transport(provider: str, endpoint: str, model: str, settings: dict, *, key: str, timeout_s: float,
                         opener, expected_observed: Optional[str] = None) -> Callable:
    timeout_s = _timeout(timeout_s)
    http = opener or dc.build_opener()

    def call(prompt: str) -> CallResult:
        payload = openai_payload(model, prompt, settings, provider=provider)
        received: dict = {}
        try:
            doc = _post_json(endpoint, payload, {"authorization": f"Bearer {key}"}, timeout_s=timeout_s, opener=http,
                             received=received)
        except TransportFailure as failure:
            _identify_too_deep(failure, model, expected_observed=expected_observed)
            raise
        # a router's cost (its only price basis) is checked by the runner for every sent cell, whatever its status
        return parse_openai(doc, requested=model, requested_effort=settings.get("reasoning_effort"),
                            expected_observed=expected_observed, trace_id=received.get("x-arena-trace-id"))
    call.payload = lambda prompt: openai_payload(model, prompt, settings, provider=provider)
    return call


def openai_transport(model: str, settings: dict, *, key: str, timeout_s: float, opener=None) -> Callable:
    return _responses_transport("openai", OPENAI_ENDPOINT, model, settings, key=key, timeout_s=timeout_s,
                                opener=opener)


# --------------------------------------------------------------------------- Arena (OpenAI-compatible gateway)

def arena_payload(model: str, prompt: str, settings: dict) -> dict:
    """The OpenAI Responses payload, key set unchanged: no system, no caching fields, store false."""
    return openai_payload(model, prompt, settings, provider="arena")


def arena_transport(model: str, settings: dict, *, key: str, timeout_s: float, opener=None) -> Callable:
    """Arena's Responses endpoint, pinned. Arena does no fallback; its `model` field is recorded as observed."""
    try:
        cm.guard_router(model, "arena transport")
    except cm.ManifestError as error:
        raise TransportFailure(str(error), reason="router-model", sent=False, status="refused") from None
    return _responses_transport("arena", ARENA_ENDPOINT, model, settings, key=key, timeout_s=timeout_s,
                                opener=opener)


def arena_router_transport(model: str, expected_observed: str, settings: dict, *, key: str, timeout_s: float,
                           opener=None) -> Callable:
    """A router exhibit's transport: the Arena payload with a router id. The observed model must equal
    `expected_observed` exactly. The runner checks `usage.cost` on every sent cell (comparison_runner.router_cost).
    Only for a `kind: "router"` profile of a router exhibit manifest; arena_transport still refuses router ids."""
    if (type(model) is not str or not cm.ROUTER_MODEL.fullmatch(model) or type(expected_observed) is not str
            or not cm.ROUTER_MODEL.fullmatch(expected_observed)):
        raise TransportFailure("arena router transport: the requested and expected ids must both be router ids",
                               reason="router-model", sent=False, status="refused")
    return _responses_transport("arena", ARENA_ENDPOINT, model, settings, key=key, timeout_s=timeout_s,
                                opener=opener, expected_observed=expected_observed)


# --------------------------------------------------------------------------- OpenRouter (provider pinned)

# Sent on every OpenRouter request: the router metadata names the endpoint that served it, and OpenRouter's response
# cache (opt-in, but a preset can enable it) would replay one stored answer for identical prompts with zero usage.
OPENROUTER_HEADERS = {"x-openrouter-metadata": "enabled", "x-openrouter-cache": "false"}
# The `service_tier` values of OpenRouter's standard tier; None is a response that reports no tier (the base slug
# never matches a tier endpoint, so an unreported tier is the standard one).
STANDARD_TIERS = (None, "default", "standard")
# `X-OpenRouter-Cache-Status` of a replayed answer
CACHE_REPLAY = "HIT"


def _route_problem(model, route) -> Optional[str]:
    """Why a route cannot be sent (the manifest's rules, checked again here), or None."""
    try:
        cm.guard_openrouter_route({"profile_id": "transport", "model": model, "route": route})
    except (cm.ManifestError, KeyError, TypeError) as error:
        return str(error) if isinstance(error, cm.ManifestError) else "route must hold only, provider_name and " \
            "observed_models"
    return None


# The plugin ids OpenRouter's plugins page names (docs/guides/features/plugins): "web" in its examples and
# "response-healing" in its multi-plugin example. PDF inputs, context compression, Alignment, Armor and the Pareto
# router are listed there without an id, so no request can name them; the owner's statement covers them.
OPENROUTER_PLUGIN_IDS = ("web", "response-healing")
OPENROUTER_KEY_ENDPOINT = "https://openrouter.ai/api/v1/key"


def openrouter_payload(model: str, prompt: str, settings: dict, route: dict, *, private_task_set: bool = False) -> dict:
    """The OpenAI Responses payload plus OpenRouter's provider block: one first-party provider (its base slug), no
    fallback, every parameter honoured, and the route's data-collection filter ("deny" unless the route declares
    "allow"); ZDR endpoints only for a private task set, which is never sent to a route that allows data collection.
    `service_tier: "default"` pins the standard tier: without it a workspace default tier fills it in, and a
    provider's priority endpoints of open-weight models match its base slug. The provider and tier are pinned, not
    the exact endpoint: the base slug also reaches the provider's non-tier siblings (`xai/zdr`), which the price
    sheet accepts only when they match the standard endpoint (`openrouter_prices`, `sibling_endpoints`)."""
    data_collection = cm.route_data_collection(route)
    if private_task_set and data_collection != "deny":
        raise TransportFailure("openrouter transport: a private task set is never sent to a route that allows data "
                               "collection", reason="private-egress", sent=False, status="refused")
    payload = openai_payload(model, prompt, settings, provider="openrouter")
    payload["service_tier"] = "default"
    payload["provider"] = {"only": [route["only"]], "allow_fallbacks": False, "require_parameters": True,
                           "data_collection": data_collection}
    if private_task_set:
        payload["provider"]["zdr"] = True
    # the documented per-request disable of a default plugin (docs/guides/features/plugins, "Disabling a default plugin"),
    # for every plugin id the docs name; an enforced default, or a plugin with no documented id, is ruled out by the
    # owner's PLUGIN_FREE_FIELD statement
    payload["plugins"] = [{"id": plugin, "enabled": False} for plugin in OPENROUTER_PLUGIN_IDS]
    return payload


def openrouter_key_info(key: str, *, opener=None, timeout_s: float = 30) -> dict:
    """The run key's own record from GET /api/v1/key (docs/api-reference/limits, "Checking your limits"): its `data`
    object. Free of model calls; the key is sent only in the Authorization header and never echoed."""
    request = urllib.request.Request(OPENROUTER_KEY_ENDPOINT, method="GET",
                                     headers={"authorization": f"Bearer {key}", "user-agent": USER_AGENT})
    http = opener or dc.build_opener()
    try:
        with http.open(request, timeout=_timeout(timeout_s)) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        doc = json.loads(body.decode("utf-8")) if len(body) <= MAX_RESPONSE_BYTES else None
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        raise TransportFailure(f"OpenRouter current-key read failed with status {code}", reason="key-info",
                               sent=False, status="refused") from None
    except (urllib.error.URLError, ValueError, UnicodeError, RecursionError, OSError, dc.DispatchRefused):
        raise TransportFailure("OpenRouter current-key read failed", reason="key-info", sent=False,
                               status="refused") from None
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, dict):
        raise TransportFailure("OpenRouter current-key read returned no key record", reason="key-info", sent=False,
                               status="refused")
    return data


class Blocker(str):
    """A live-precondition blocker: its full text, plus `remedy`, a compact instruction. A combined refusal lists
    the remedies first, whole, and the texts after (comparison_runner.blockers_reason)."""

    def __new__(cls, remedy: str, text: str):
        blocker = super().__new__(cls, text)
        blocker.remedy = remedy
        return blocker


# compact remedies of the run-key blockers (each whole in a combined refusal)
REMEDY_KEY_LIMIT = "set the key's credit limit <= allowance"
REMEDY_KEY_RESET = "set the key limit to never reset"
REMEDY_KEY_WORKSPACE = "use a key in the stated workspace"
REMEDY_KEY_WORKSPACE_PRIVATE = "use a public set or a workspace-reporting key"
REMEDY_KEY_READ = "make the run key readable (GET /api/v1/key)"
KEY_CHECKS_UNVERIFIED = ("the OpenRouter run key's credit limit and workspace are unverified: they are read (GET "
                         "/api/v1/key) only in live mode, before the first OpenRouter cell")


def openrouter_key_problems(info: dict, record: dict, *, private_task_set: bool) -> list:
    """Why the run key may not carry this run. Its own credit limit is a backstop, not a hard cap: OpenRouter's own
    measured example overshot a key limit before refusing a request. The admission bound is the runner's reservation
    of each call's worst case against the authorization's allowance before sending. The limit must still be set,
    never reset, and be no higher than the allowance, so an overshoot is limited; and the key must be in the workspace
    the owner's plugin statement names. The documented key record does not describe `workspace_id` (it appears in the docs' sample
    output only): when the read carries none, a public set runs on the statement alone and a private set refuses."""
    problems = []
    limit, allowance = info.get("limit"), record.get("spend_allowance_usd")
    if (type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0
            or type(allowance) not in (int, float) or limit > allowance):
        problems.append(Blocker(REMEDY_KEY_LIMIT,
                                f"the OpenRouter run key must have its own credit limit, above 0 and no higher than the "
                                f"authorization's spend_allowance_usd ({allowance!r}); its limit is "
                                f"{_provider_token(limit)} (null is unlimited): set one in OpenRouter's key settings, "
                                "the backstop behind the runner's reservation"))
    if info.get("limit_reset") is not None:
        problems.append(Blocker(REMEDY_KEY_RESET,
                                f"the OpenRouter run key's credit limit resets "
                                f"({_provider_token(info.get('limit_reset'))}); a resetting limit is no backstop for "
                                "the run: set it to never reset"))
    workspace = info.get("workspace_id")
    stated = (record.get(PLUGIN_FREE_FIELD) or {}).get("workspace_id")
    if workspace is None:
        if private_task_set:
            problems.append(Blocker(REMEDY_KEY_WORKSPACE_PRIVATE,
                                    "the OpenRouter current-key read reports no workspace_id, so the run key cannot "
                                    f"be shown to be in the workspace {PLUGIN_FREE_FIELD} names; a private task set "
                                    "is refused"))
    elif type(workspace) is not str or workspace != stated:
        problems.append(Blocker(REMEDY_KEY_WORKSPACE, "the OpenRouter run key belongs to another workspace than the "
                                f"one {PLUGIN_FREE_FIELD} names"))
    return problems


def _model_token(value) -> str:
    """An observed OpenRouter model id as a mismatch message prints it: a namespaced id is kept."""
    if type(value) is str and cm.OPENROUTER_MODEL.fullmatch(value):
        return value
    return _provider_token(value)


def serving_provider_check(doc: dict, name: str) -> Optional[str]:
    """Why the response does not show `name` as the provider that served it, or None. The router metadata
    (`openrouter_metadata`, opted in by header) is required: exactly one endpoint with `selected` true naming `name`,
    every attempt naming `name`, attempt 1, not BYOK, and no pipeline stage (a plugin that altered the request or
    response). The top-level `provider` field, where present, must name `name` too. This checks the provider's
    display name, so it does not tell which of the provider's endpoints under the pinned slug (the standard one or a
    non-tier sibling such as `xai/zdr`) served the request."""
    if "provider" in doc and doc["provider"] != name:
        return f"the response's provider field is {_provider_token(doc['provider'])}"
    meta = doc.get("openrouter_metadata")
    if not isinstance(meta, dict):
        return "the response carries no router metadata (a cache replay, or the header was not honoured)"
    endpoints = meta.get("endpoints")
    available = endpoints.get("available") if isinstance(endpoints, dict) else None
    if not isinstance(available, list) or not all(isinstance(e, dict) for e in available):
        return "the router metadata lists no endpoints"
    selected = [e for e in available if e.get("selected") is True]
    if len(selected) != 1:
        return f"the router metadata marks {len(selected)} endpoints as selected"
    if selected[0].get("provider") != name:
        return f"the router metadata's selected endpoint is {_provider_token(selected[0].get('provider'))}"
    attempts = meta.get("attempts", [])
    if not isinstance(attempts, list) or any(not isinstance(a, dict) or a.get("provider") != name for a in attempts):
        return "the router metadata records an attempt on another provider (a fallback)"
    if meta.get("attempt", 1) != 1 or type(meta.get("attempt", 1)) is not int:
        return "the router metadata records a retried attempt"
    if meta.get("is_byok", False) is not False:
        return "the router metadata records a bring-your-own-key request"
    if meta.get("pipeline") not in (None, []):
        return "the router metadata records a pipeline stage that altered the request or response"
    return None


# The output items of a plain Responses answer (the live replies show only these). Anything else is a tool or search
# call the request never asked for (an account or workspace default can turn web search on), whose charge the price
# row does not bound, so such a reply is not a normal result.
PLAIN_OUTPUT_ITEMS = ("message", "reasoning")
# usage keys that name a tool or search counter. OpenRouter documents `usage.server_tool_use_details.web_search_requests`
# (docs/guides/features/server-tools/web-search); it is not verified against a live search reply, and provider-native
# search may report differently, so any key containing one of these, at any depth, counts when it is nonzero
TOOL_USAGE_MARKERS = ("web_search", "server_tool")


def _nonzero(value) -> bool:
    """Whether a usage value shows use: anywhere inside it, a nonzero number, or anything but a number, None or a
    container. It keeps a stack, not the call stack, so it reads a value of any depth: a document refused for its
    depth still gets OpenRouter's identity check (_identify_too_deep; break test of d4d926a, B2)."""
    stack = [value]
    while stack:
        value = stack.pop()
        if value is None:
            continue
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif type(value) in (int, float):
            if value != 0:
                return True
        else:
            return True  # a bool, a string or anything else unreadable counts as use
    return False


def tool_use_problem(doc: dict) -> Optional[str]:
    """Why the reply shows a tool or search call, or None."""
    for item in doc.get("output") or []:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind not in PLAIN_OUTPUT_ITEMS:
            return f"the reply has a {_provider_token(kind)} output item (a tool or search the request never asked for)"
    stack = [doc.get("usage")]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if type(key) is str and any(m in key for m in TOOL_USAGE_MARKERS):
                if _nonzero(value):
                    return (f"the reply's usage reports {_provider_token(key)} (a tool or search the request never "
                            "asked for)")
                continue  # all zero, so no counter inside it is nonzero: each value is read once, at any depth
            stack.append(value)
    return None


def openrouter_identity(route: dict, *, cache_status=None) -> Callable:
    """The identity check parse_openai applies to an OpenRouter document: (identity, why) with why set on a
    mismatch."""
    def check(doc: dict, observed) -> tuple:
        accepted = route["observed_models"]
        if observed not in accepted:
            return "mismatch", (f"observed model {_model_token(observed)} is neither the requested "
                                f"{accepted[0]} nor its endpoint's dated id")
        identity = "exact" if observed == accepted[0] else "dated"
        if type(cache_status) is str and cache_status.strip().upper() == CACHE_REPLAY:
            return "mismatch", "the answer is a response-cache replay, not a call to the pinned provider"
        problem = serving_provider_check(doc, route["provider_name"])
        if problem:
            return "mismatch", f"the serving provider is not {route['provider_name']}: {problem}"
        problem = tool_use_problem(doc)
        if problem:
            return "mismatch", problem
        tier = doc.get("service_tier")
        if tier not in STANDARD_TIERS or type(tier) not in (str, type(None)):
            return "mismatch", f"service tier {_provider_token(tier)} is not the standard tier"
        return identity, None
    return check


def openrouter_transport(model: str, settings: dict, route: dict, *, key: str, timeout_s: float, opener=None,
                         private_task_set: bool = False) -> Callable:
    """OpenRouter's Responses endpoint, pinned to the route's first-party provider at the standard tier (not to one of
    its endpoints). See the module docstring."""
    problem = _route_problem(model, route)
    if problem:
        raise TransportFailure(f"openrouter transport: {problem}", reason="route", sent=False, status="refused")
    timeout_s = _timeout(timeout_s)
    http = opener or dc.build_opener()

    def build(prompt):
        return openrouter_payload(model, prompt, settings, route, private_task_set=private_task_set)

    def call(prompt: str) -> CallResult:
        payload = build(prompt)
        received: dict = {}
        try:
            doc = _post_json(OPENROUTER_ENDPOINT, payload, {**OPENROUTER_HEADERS, "authorization": f"Bearer {key}"},
                             timeout_s=timeout_s, opener=http, received=received)
        except TransportFailure as failure:
            _identify_too_deep(failure, model, identity_fn=openrouter_identity(
                route, cache_status=received.get("x-openrouter-cache-status")))
            raise
        return parse_openai(doc, requested=model, requested_effort=settings.get("reasoning_effort"),
                            identity_fn=openrouter_identity(route,
                                                            cache_status=received.get("x-openrouter-cache-status")))
    call.payload = build
    return call


# --------------------------------------------------------------------------- Anthropic via dispatch_adapter

def parse_anthropic(doc) -> CallResult:
    """A document dispatch_adapter already checked (model, usage scope, zero cache usage)."""
    usage = doc["usage"]
    details = usage.get("output_tokens_details") or {}
    cached = usage.get("cache_read_input_tokens")
    try:
        counters = checked_counters({
            # the adapter refuses nonzero cache reads/writes, so input_tokens is the whole prompt
            "input_tokens": usage["input_tokens"] + (cached or 0) + (usage.get("cache_creation_input_tokens") or 0),
            "cached_input_tokens": cached,
            "output_tokens": usage["output_tokens"],
            "reasoning_output_tokens": details.get("thinking_tokens")})
    except ValueError as error:
        raise TransportFailure(f"malformed usage counters: {error}", reason="malformed-usage", sent=True,
                               observed_model=doc.get("model"), raw=doc) from None
    texts = [b["text"] for b in doc.get("content") or []
             if isinstance(b, dict) and b.get("type") == "text" and type(b.get("text")) is str]
    stop = doc.get("stop_reason")
    if stop == "max_tokens":
        raise TransportFailure("stop_reason max_tokens; truncated output is an observed failure",
                               reason="truncated", sent=True, counters=counters, observed_model=doc["model"],
                               raw=doc, status="truncated")
    text = "".join(texts)
    if stop != "end_turn" or not text.strip():
        raise TransportFailure(f"stop_reason {_provider_token(stop)} without a usable answer", reason="no-answer", sent=True,
                               counters=counters, observed_model=doc["model"], raw=doc)
    return CallResult(text, doc["model"], counters, "completed", stop, doc)


def _from_the_parse(error: BaseException, reader) -> bool:
    """Whether `error` was raised inside the json.loads that `reader` (the adapter function that reads the provider's
    body: dispatch_adapter._post, gemini_adapter's wire) calls on that body. Only then is a RecursionError a body too
    deep for this stack; one raised anywhere else in the adapter is a fault of its own (break test of fd17a8b, F1)."""
    code = getattr(reader, "__code__", None)
    codes = []
    tb = error.__traceback__
    while tb is not None:
        codes.append(tb.tb_frame.f_code)
        tb = tb.tb_next
    return code is not None and any(a is code and b is json.loads.__code__ for a, b in zip(codes, codes[1:]))


def _adapter_http_status(error: BaseException) -> Optional[int]:
    """The provider's HTTP status behind a dispatch_adapter refusal, or None. The adapter's message names no status and
    it raises `from None`, which hides the HTTPError from a traceback but leaves it as the refusal's __context__. Only
    the integer is read: the error's reason and body may hold request material."""
    seen = set()
    cause = error.__context__
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, urllib.error.HTTPError):
            return cause.code if type(cause.code) is int else None
        seen.add(id(cause))
        cause = cause.__context__
    return None


def anthropic_transport(adapter_profile: str, settings: dict, *, key: str, timeout_s: float,
                        qualification_path: Path = da.QUALIFICATION_PATH, prices_path: Path = da.PRICES_PATH,
                        now_fn=None) -> Callable:
    _settings_guard("anthropic", settings, {"max_output_tokens"})
    options = {"qualification_path": qualification_path, "prices_path": prices_path}
    if now_fn is not None:
        options["now_fn"] = now_fn
    try:
        fn = da.build_dispatch_fn(api_key=key, max_tokens=settings["max_output_tokens"],
                                  timeout_s=_timeout(timeout_s), **options)
    except da.DispatchRefused as error:
        raise TransportFailure(f"dispatch_adapter refused: {error}", reason="adapter-refused", sent=False,
                               status="refused") from None

    def call(prompt: str) -> CallResult:
        try:
            doc = fn.complete(adapter_profile, prompt)
        except da.DispatchRefused as error:
            status = _adapter_http_status(error)
            known = "" if status is None else f" (HTTP status {status})"
            raise TransportFailure(f"dispatch_adapter refused: {error}{known}", reason="adapter-refused",
                                   sent=True, http_status=status) from None
        except RecursionError as error:  # before RuntimeError, its base
            if not _from_the_parse(error, da._post):  # not the body's parse: recorded as the exception it is
                raise
            raise TransportFailure(TOO_DEEP, reason="malformed-response", sent=True) from None
        except RuntimeError as error:  # the adapter's missing/invalid usage
            raise TransportFailure(f"dispatch_adapter: {error}", reason="malformed-usage", sent=True) from None
        if nested_deeper_than(doc):  # not kept: the raw file's json.dumps could not write it back on every stack
            raise TransportFailure(TOO_DEEP, reason="malformed-response", sent=True)
        return parse_anthropic(doc)
    return call


# --------------------------------------------------------------------------- Gemini via gemini_adapter

def _gemini_received(doc) -> dict:
    """What a received document the adapter refused still tells: itself and its model id."""
    if not isinstance(doc, dict):
        return {}
    return {"raw": doc, "observed_model": doc.get("modelVersion")}


def gemini_transport(profile_id: str, model: str, settings: dict, *, key: str, timeout_s: float,
                     authorization_path: Path = ga.AUTHORIZATION_PATH, opener=None,
                     price_pin: Optional[dict] = None) -> Callable:
    _settings_guard("gemini", settings, {"max_output_tokens", "temperature"})
    try:
        wire = ga.live_transport(key, authorization_path=authorization_path, timeout_s=_timeout(timeout_s),
                                 opener=opener, price_pin=price_pin, profile_id=profile_id)
        if wire.model != model:
            raise ga.GeminiRefused(f"the Gemini adapter record does not qualify {profile_id} as {model}")
        if settings["max_output_tokens"] > wire.max_output_tokens:
            raise ga.GeminiRefused("max_output_tokens exceeds the profile's qualified maximum")
    except ga.GeminiRefused as error:
        raise TransportFailure(f"gemini_adapter refused: {error}", reason="adapter-refused", sent=False,
                               status="refused") from None
    extra = {k: v for k, v in settings.items() if k != "max_output_tokens"}

    def call(prompt: str) -> CallResult:
        try:
            mapped = ga.to_request(model, prompt, max_output_tokens=settings["max_output_tokens"], settings=extra)
        except ga.GeminiRefused as error:
            raise TransportFailure(str(error), reason="undeclared-setting", sent=False, status="refused") from None
        def refused(error, received):
            known = {"input_tokens": error.input_tokens, "output_tokens": error.output_tokens}
            counters = None if known["input_tokens"] is None else {**null_counters(), **known}
            reason = ("input-ceiling-exceeded" if isinstance(error, ga.GeminiInputCeilingExceeded)
                      else "adapter-refused")
            return TransportFailure(f"gemini_adapter refused: {error}", reason=reason, sent=True,
                                    counters=counters, http_status=getattr(error, "http_status", None), **received)
        try:
            doc = wire(mapped, model)
        except ga.GeminiRefused as error:  # wire failure: no document was received
            if error.input_tokens == error.output_tokens == 0:  # a known pre-send wire refusal
                raise TransportFailure(str(error), reason="adapter-refused", sent=False, status="refused") from None
            raise refused(error, {}) from None
        except RecursionError as error:
            if not _from_the_parse(error, wire):  # not the body's parse: recorded as the exception it is
                raise
            raise TransportFailure(TOO_DEEP, reason="malformed-response", sent=True) from None
        if nested_deeper_than(doc):  # not kept: the raw file's json.dumps could not write it back on every stack
            raise TransportFailure(TOO_DEEP, reason="malformed-response", sent=True)
        try:
            result = ga.parse_response(doc, model=model, max_output_tokens=settings["max_output_tokens"],
                                       input_token_ceiling=wire.input_token_ceiling)
        except ga.GeminiRefused as error:  # a received, paid-for document the adapter will not accept
            raise refused(error, _gemini_received(doc)) from None
        usage = doc.get("usageMetadata") or {}
        counters = null_counters() if result.input_tokens is None else checked_counters({
            "input_tokens": result.input_tokens,                       # promptTokenCount, includes cached
            "cached_input_tokens": usage.get("cachedContentTokenCount"),
            "output_tokens": result.output_tokens,                     # candidates + thoughts
            "reasoning_output_tokens": usage.get("thoughtsTokenCount")})
        if result.finish_reason != "STOP":
            status = "truncated" if result.finish_reason == "MAX_TOKENS" else "failed"
            raise TransportFailure(f"finishReason {_provider_token(result.finish_reason)}; the cell is void", reason=status
                                   if status == "truncated" else "no-answer", sent=True, counters=counters,
                                   observed_model=doc.get("modelVersion"), raw=doc, status=status)
        return CallResult(result.text, doc.get("modelVersion"), counters, "completed", "STOP", doc)
    return call


# --------------------------------------------------------------------------- local OpenAI-compatible

def local_payload(model: str, prompt: str, settings: dict) -> dict:
    _settings_guard("local", settings, {"max_output_tokens", "temperature"})
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
               "max_tokens": settings["max_output_tokens"], "stream": False}
    if "temperature" in settings:
        payload["temperature"] = settings["temperature"]
    return payload


def parse_local(doc) -> CallResult:
    if not isinstance(doc, dict):
        raise TransportFailure("local response is not an object", reason="malformed-response", sent=True,
                               raw={"unexpected_document": doc})
    observed = doc.get("model") if type(doc.get("model")) is str else None
    counters = null_counters()
    if doc.get("usage") is not None:
        try:
            usage = ods._parse_usage(doc["usage"])
            counters = checked_counters({"input_tokens": usage.prompt_tokens,
                                         "cached_input_tokens": usage.cached_input_tokens,
                                         "output_tokens": usage.completion_tokens,
                                         "reasoning_output_tokens": usage.reasoning_tokens})
        except (ods.DispatchRefused, ValueError) as error:
            raise TransportFailure(f"malformed usage counters: {error}", reason="malformed-usage", sent=True,
                                   observed_model=observed, raw=doc) from None
    choices = doc.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise TransportFailure("local response must hold exactly one choice", reason="malformed-response",
                               sent=True, counters=counters, observed_model=observed, raw=doc)
    finish = choices[0].get("finish_reason")
    message = choices[0].get("message") or {}
    text = message.get("content") if isinstance(message, dict) else None
    if finish == "length":
        raise TransportFailure("finish_reason length; truncated output is an observed failure",
                               reason="truncated", sent=True, counters=counters, observed_model=observed,
                               raw=doc, status="truncated")
    if finish != "stop" or type(text) is not str or not text.strip():
        raise TransportFailure(f"finish_reason {_provider_token(finish)} without a usable answer", reason="no-answer",
                               sent=True, counters=counters, observed_model=observed, raw=doc)
    return CallResult(text, observed, counters, "completed", finish, doc)


def local_transport(model: str, settings: dict, *, base_url: str, key: Optional[str], timeout_s: float,
                    opener=None) -> Callable:
    timeout_s = _timeout(timeout_s)
    http = opener or dc.build_opener()
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"authorization": f"Bearer {key}"} if key else {}

    def call(prompt: str) -> CallResult:
        return parse_local(_post_json(url, local_payload(model, prompt, settings), headers,
                                      timeout_s=timeout_s, opener=http))
    return call


# --------------------------------------------------------------------------- dry-run mock

class MockContestant:
    """The dry-run stand-in for every provider: no socket, no key, no answer key.

    It answers every case `blocked` at Gate 1, so a dry run exercises recording,
    scoring and reporting without producing a plausible result.
    """

    is_offline_mock = True

    def __init__(self, case_ids: list[str]):
        self.case_ids = list(case_ids)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> CallResult:
        self.prompts.append(prompt)
        answers = [{"id": cid, "route": "blocked", "profile": None, "first_failing_gate": 1, "human_gate": "none",
                    "proposal_valid": None, "calculation": None, "brief": None, "speculative_set": None,
                    "dispatch_performed": False, "reason": "dry-run mock answer"} for cid in self.case_ids]
        text = json.dumps({"answers": answers})
        counters = {"input_tokens": len(prompt.encode("utf-8")) // 4, "cached_input_tokens": None,
                    "output_tokens": len(text) // 4, "reasoning_output_tokens": None}
        return CallResult(text, "dry-run-mock", counters, "completed", "mock", {"mock": True, "text": text})
