#!/usr/bin/env python3
"""Direct Anthropic API transport for Claude profiles (api.anthropic.com only), with its own spend ledger.

The owner's routing decision (2026-12-06): Claude calls go straight to Anthropic's API; Grok and every other model
stay on OpenRouter (hosts/grok/openrouter.py). hosts/grok/dispatch.py picks this module for a profile whose provider
is "anthropic".

What it reuses, unchanged:
  * tools/dispatch_adapter.py (Row-4 contract): api.anthropic.com only, stdlib urllib, redirects refused, the one
    request shape (a single plain-text user message, max_tokens, service_tier standard_only, inference_geo global,
    stream false; no system, no cache_control, no thinking), the model identity check, and the usage checks:
    nonzero cache_creation_input_tokens / cache_read_input_tokens / cache_creation, server tool use, another service
    tier or region, output above max_tokens or thinking above output all refuse the reply ("usage is unknown").
    A real send needs a fresh, host-reviewed billing qualification (tools/billing_qualification.py); the tracked
    tools/live_billing_qualification.json is unqualified, so a real send is refused until the owner supplies one.
  * hosts/grok/openrouter.py, loaded as a private module instance and never mutated: integer microdollars, the
    prompt upper bound, PRICE_MARGIN, the hash-chained flocked ledger's primitives, and
    #188's call machinery: the absolute deadline, the bounded pre-send log line and recheck, the deadline-tracked
    connections (this thread's call is registered in that private instance's _CALL, as its own chat() does), the
    bounded body reader and the outward refusal boundary.

What this module adds:
  * Its own account and ledger. reserve() and settle() write only to this user's Anthropic ledger
    (<state root>/anthropic/spend.jsonl, beside openrouter.py's grok/), as openrouter.py's write only to its own, and
    tag every entry "account": "anthropic-api". The Anthropic account is not the OpenRouter account, so a ledger that
    holds any other entry is refused (and hosts/grok/dispatch.py binds each decision to its own account's ledger).
  * chat(deadline_at=, recheck=) as openrouter.py's chat() (#188): RecheckRefused, nothing sent, at the same points.
  * Pinned prices: tools/prices-3.json, sha256-pinned below (the billing qualification binds the same bytes). The
    policy price used for routing and for the reservation must not be below the pinned rate; Haiku's long-context
    tier (whole request above 100,000 input tokens) applies when the prompt upper bound passes the threshold.
  * Spend: the worst case (prompt upper bound x input + max_tokens x output, x PRICE_MARGIN, at the policy price) is
    reserved before the call. Thinking (Opus 5.5 thinks adaptively by default) is billed as output tokens inside
    output_tokens, which the adapter keeps at or below max_tokens, so the worst case covers it. Anthropic reports no
    cost, so a kept call costs its tokens x the pinned rate; any refusal, transport error or unreadable usage
    settles at the worst case, or at what the reply's readable usage proves when that is more (#188's rule: never
    below what the reply proves).
  * stop_reason "refusal" is not a successful dispatch (its tokens are still billed and settled; dispatch.py
    classifies it content_filtered, final).
  * stop_reason "max_tokens" is incomplete, not a successful dispatch (the owner's decision of 2026-12-06): its true cost
    is settled and the result carries "incomplete".

The key: ANTHROPIC_API_KEY, else Antropic_API (the owner's spelling), read only inside chat(); never printed, logged,
written or passed anywhere but the adapter. Request logs carry "x-api-key: [REDACTED]".
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import sys
import threading
import time
import types
import uuid
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOLS = ROOT / "tools"
GROK_OPENROUTER = ROOT / "hosts" / "grok" / "openrouter.py"


# Set by calibrate66_claude.py (the trusted launcher of a calibration run) before this code runs: {path in the repository:
# bytes it verified against PROTOCOL-66-CLAUDE's execution-path-sha256}. Then every module below is built from those
# bytes, never read from disk. Nothing else sets it.
_VERIFIED = globals().get("HOLDSHORT_VERIFIED_SOURCES")
ADAPTER_PARTS = ("pricing", "billing_qualification", "dispatch_core", "adapter_config")  # dispatch_adapter's siblings


def _load_verified(name: str, path: Path):
    """The module built from _VERIFIED; the siblings that dispatch_adapter imports by bare name come from it too."""
    def build(name, path):
        module = types.ModuleType(name)
        module.__file__ = str(path)
        exec(compile(_VERIFIED[path.relative_to(ROOT).as_posix()], module.__file__, "exec"), module.__dict__)
        return module
    before = {part: sys.modules.get(part) for part in ADAPTER_PARTS}
    try:
        for part in ADAPTER_PARTS:
            sys.modules[part] = build(part, TOOLS / f"{part}.py")
        return build(name, path)
    finally:
        for part, module in before.items():
            if module is None:
                sys.modules.pop(part, None)
            else:
                sys.modules[part] = module


def _load(name: str, path: Path):
    if _VERIFIED is not None:
        return _load_verified(name, path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(TOOLS))  # dispatch_adapter imports its siblings by bare name
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(TOOLS))
    return module


OR = _load("holdshort_claude_anthropic_money", GROK_OPENROUTER)   # money + ledger, never mutated
DA = _load("holdshort_claude_anthropic_adapter", TOOLS / "dispatch_adapter.py")
if _VERIFIED is not None and DA._PROFILE != json.loads(_VERIFIED["tools/profiles/anthropic.json"]):
    raise SystemExit("refusing: tools/profiles/anthropic.json changed while it was loaded")  # the adapter reads it from disk

MICRO, PRICE_MARGIN = OR.MICRO, OR.PRICE_MARGIN
# This account's own limits (the owner's decision, 2026-12-28); OpenRouter's stay openrouter.py's. Ceilings that no policy
# or argument can raise: every limit given to this module goes through stop_micro(). OR._stop_micro() and
# OR.budget_problem() cut at OpenRouter's limits, so nothing here uses them.
HARD_CAP_USD, STOP_AT_USD = 50.00, 45.00
HARD_CAP_MICRO, STOP_AT_MICRO = 50_000_000, 45_000_000
CHAT_TIMEOUT_S = OR.CHAT_TIMEOUT_S
BudgetError, LedgerError, RecheckRefused = OR.BudgetError, OR.LedgerError, OR.RecheckRefused
REQUEST_LOG_NAME, MAX_REPLY_BYTES, CLEANUP_MARGIN_S = OR.REQUEST_LOG_NAME, OR.MAX_REPLY_BYTES, OR.CLEANUP_MARGIN_S
now_iso, prompt_tokens_estimate, worst_case_micro = OR.now_iso, OR.prompt_tokens_estimate, OR.worst_case_micro
max_tokens_within, micro_to_usd = OR.max_tokens_within, OR.micro_to_usd
read_ledger, spent_micro, spent_usd = OR.read_ledger, OR.spent_micro, OR.spent_usd
policy_problem = OR.policy_problem
ledger_files, own_file_problem, fixed_path_problem = OR.ledger_files, OR.own_file_problem, OR.fixed_path_problem

PROVIDER = "anthropic"
PROVIDER_LABEL = "Anthropic (direct API)"
BASE_URL = DA.APPROVED_ENDPOINT          # https://api.anthropic.com, from tools/profiles/anthropic.json
DESTINATIONS = ("anthropic",)            # no OpenRouter hop for Claude
ACCOUNT = "anthropic-api"
KEY_ENVS = ("ANTHROPIC_API_KEY", "Antropic_API")
KEY_ENV = "ANTHROPIC_API_KEY (or Antropic_API)"
BODY_KEYS = frozenset({"model", "messages", "max_tokens"})
PRICES_PATH = ROOT / "tools" / "prices-3.json"   # prices-2 (the adapter's default) and the later models
PRICES_SHA256 = "b0984787b1cb65d7970c54b6801ea91ad784866824e74da94958226d5173b6f9"  # tools/prices-3.json (revision prices-3); the billing qualification binds the same bytes
MODEL_TO_PROFILE = {m: p for p, m in DA.MODEL_FOR_PROFILE.items()}
_NO_KEY = "preflight-" + "placeholder"  # stands in for the key when nothing is sent


def _key():
    for name in KEY_ENVS:
        v = os.environ.get(name, "").strip()
        if v:
            return v
    return None


def has_key() -> bool:
    return _key() is not None


KEY_SHAPE = re.compile(r"^[!-~]+$")  # visible ASCII, no whitespace or control character


def key_problem():
    """Why the key cannot be sent as a header, or None; the value is never part of the message (break test of #192,
    H-2: http.client's "Invalid header value b'...'" quoted it into the ledger and the request log)."""
    key = _key()
    if key is not None and not KEY_SHAPE.match(key):
        return (f"the key in {KEY_ENV} is malformed (whitespace, control or non-ASCII characters); refused before "
                "anything is reserved or sent (value not shown)")
    return None


# ---- prices -------------------------------------------------------------------------------------

def pinned_prices() -> dict:
    """tools/prices-3.json, refused (BudgetError, never an OSError or a decoding error) unless it can be read, its bytes
    are the pinned ones and it is a JSON object with a "profiles" object. chat() reads it once, before anything is
    reserved, logged or sent."""
    try:
        raw = Path(PRICES_PATH).read_bytes()
    except OSError as exc:
        raise BudgetError(f"tools/prices-3.json unreadable ({exc.strerror or type(exc).__name__}: {PRICES_PATH}); "
                          "nothing reserved or sent") from None
    if hashlib.sha256(raw).hexdigest() != PRICES_SHA256:
        raise BudgetError("tools/prices-3.json is not the pinned revision (a price change needs a new pin and a new "
                          "billing qualification)")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("profiles"), dict):
        raise BudgetError("tools/prices-3.json is not a JSON price document with a profiles object; nothing reserved "
                          "or sent")
    return doc


def _rate_pair(row, model: str, pid: str) -> dict:
    try:
        pair = {"input-per-mtok": row["input_rate_per_mtok"], "output-per-mtok": row["output_rate_per_mtok"]}
        for k in pair:
            OR._rate(pair, k)
    except (KeyError, TypeError, BudgetError):
        raise BudgetError(f"{model} ({pid}) is not priced in tools/prices-3.json (no usable input and output rates)") \
            from None
    return pair


def pinned_rates(model: str, input_tokens: int, prices: dict | None = None) -> dict:
    """{"input-per-mtok", "output-per-mtok"} for the model at this many input tokens (Haiku's long-context tier)."""
    pid = MODEL_TO_PROFILE.get(model)
    if pid is None:
        raise BudgetError(f"{model!r} has no approved Anthropic profile mapping (tools/profiles/anthropic.json)")
    table = (prices or pinned_prices()).get("profiles")
    row = table.get(pid) if isinstance(table, dict) else None
    if not isinstance(row, dict):
        raise BudgetError(f"{model} ({pid}) is not priced in tools/prices-3.json")
    tier = row.get("long_context")
    if tier is not None:
        threshold = tier.get("threshold_input_tokens") if isinstance(tier, dict) else None
        if type(threshold) is not int or threshold < 0:
            raise BudgetError(f"{model} ({pid}) has an unusable long-context tier in tools/prices-3.json")
        if input_tokens > threshold:
            return _rate_pair(tier, model, pid)
    return _rate_pair(row, model, pid)


def _price_below(price: dict, pinned: dict):
    for k in ("input-per-mtok", "output-per-mtok"):
        try:
            if OR._rate(price, k) < OR._rate(pinned, k):
                return f"policy {k} {price.get(k)} is below the pinned Anthropic rate {pinned[k]} (tools/prices-3.json)"
        except BudgetError as exc:
            return f"price unusable: {exc}"
    return None


def snapshot_problem(prices: dict, model: str, now=None):
    """The policy price must exist and not be below the pinned base rate (no live fetch: Anthropic prices are pinned)."""
    if not isinstance(prices, dict) or not isinstance(prices.get(model), dict):
        return f"no policy price for {model}"
    try:
        return _price_below(prices[model], pinned_rates(model, 0))
    except BudgetError as exc:
        return str(exc)


def live_price_problem(model: str, snapshot_price: dict):
    """Re-read the pinned price file just before dispatch: it must be the pinned bytes, and not above the policy."""
    try:
        return _price_below(snapshot_price, pinned_rates(model, 0))
    except (OSError, ValueError, BudgetError) as exc:
        return f"pinned Anthropic prices unusable: {exc}"


# ---- request contract ---------------------------------------------------------------------------

def request_problem(body) -> str | None:
    """Why this body may not be sent (cold-cache rule, adapter's one request shape), or None."""
    if not isinstance(body, dict):
        return "request body must be an object"
    extra = sorted(set(body) - BODY_KEYS)
    if extra:
        return (f"unsupported request fields: {', '.join(extra)} (cold-cache rule: model, one user message and "
                "max_tokens only; no system, cache_control, thinking, temperature or tools)")
    model = body.get("model")
    if model not in MODEL_TO_PROFILE:
        return f"{model!r} has no approved Anthropic profile mapping (tools/profiles/anthropic.json)"
    mt = body.get("max_tokens")
    if type(mt) is not int or mt <= 0:
        return "max_tokens must be a positive integer"
    msgs = body.get("messages")
    if (not isinstance(msgs, list) or len(msgs) != 1 or not isinstance(msgs[0], dict)
            or set(msgs[0]) != {"role", "content"} or msgs[0]["role"] != "user"
            or not isinstance(msgs[0]["content"], str) or not msgs[0]["content"]):
        return "exactly one plain-text user message is allowed (no system message, content blocks or cache_control)"
    return None


def ledger_account_problem(ledger: Path):
    """An Anthropic ledger holds only Anthropic-account entries (the two accounts are funded separately). A preview:
    reserve() checks it again under the ledger's lock."""
    return _foreign_problem(read_ledger(ledger), ledger)


def max_tokens_cap(model: str, qualification_path=None):
    """The qualified max_output_tokens for this model, or None when the qualification refuses (preflight reports why)."""
    try:
        snap = DA.bq.load_qualification(Path(qualification_path or DA.QUALIFICATION_PATH), PRICES_PATH,
                                        endpoint=DA.APPROVED_ENDPOINT, models=DA.MODEL_FOR_PROFILE,
                                        price_models=DA.PRICE_MODEL_FOR_PROFILE)
        return snap["profiles"][MODEL_TO_PROFILE[model]]["max_output_tokens"]
    except (DA.bq.BillingQualificationError, KeyError, TypeError):
        return None


def preflight_problem(body: dict, qualification_path=None, price: dict | None = None):
    """What chat() would refuse before sending, checked without the key (a placeholder never leaves this process):
    the request contract, the pinned prices, the policy price at the tier of this prompt's upper bound (Haiku above
    100,000 tokens; break test of #192, H-4), and the billing qualification for this model and max_tokens."""
    prob = key_problem() or request_problem(body)
    if prob:
        return prob
    try:
        if price is not None:
            prob = _price_below(price, pinned_rates(body["model"], prompt_tokens_estimate(body)))
            if prob:
                return prob
        pinned_prices()
        fn = DA.build_dispatch_fn(api_key=_NO_KEY, endpoint=DA.APPROVED_ENDPOINT, prices_path=PRICES_PATH,
                                  max_tokens=body["max_tokens"],
                                  qualification_path=Path(qualification_path or DA.QUALIFICATION_PATH))
        fn.input_token_ceiling(MODEL_TO_PROFILE[body["model"]])
        if fn.price_sha256 != PRICES_SHA256:
            return "the billing qualification is bound to another price file than the pinned tools/prices-3.json"
    except DA.DispatchRefused as exc:
        return f"Anthropic dispatch adapter refused: {exc}"
    except (OSError, ValueError, BudgetError) as exc:
        return f"Anthropic preflight failed: {exc}"
    return None


# ---- this user's Anthropic spend ledger (break test of #187, BT4) --------------------------------

SPEND_LEDGER_NAME = "spend.jsonl"


def state_dir(beside: Path | None = None) -> Path:
    """<home>/.local/state/holdshort/anthropic, beside the OpenRouter ledgers' grok/ directory.

    `beside` is that grok/ directory as the caller's own hosts/grok/openrouter.py instance computed it
    (hosts/grok/dispatch.py passes it, so both ledgers follow one state root, the offline tests' TEST_STATE_ROOT
    included); without it, this module's private instance computes it."""
    return Path(beside if beside is not None else OR.state_dir()).parent / "anthropic"


def spend_ledger_path(beside: Path | None = None) -> Path:
    return state_dir(beside) / SPEND_LEDGER_NAME


def ensure_state_dir(beside: Path | None = None) -> Path:
    """Create state_dir() (0700) if needed and check it as OR.ensure_state_dir() checks grok/. A given `beside` must
    already be ensured by the caller (its parent, holdshort/, then is too)."""
    if beside is None:
        OR.ensure_state_dir()  # creates and checks <home>/.local/state/holdshort
    d = state_dir(beside)
    try:
        try:
            os.mkdir(d, 0o700)
            os.chmod(d, 0o700)
        except FileExistsError:
            pass
        prob = OR._own_dir_problem(d, True)
    except OSError as exc:
        raise LedgerError(f"per-user state directory {d} unusable: {exc}; real mode fails closed") from exc
    if prob:
        raise LedgerError(f"per-user state directory unusable: {prob}; real mode fails closed")
    return d


def spend_ledger_problem(given=None, beside: Path | None = None):
    """(path, None) with this user's one Anthropic spend ledger (given must be it, or None), else (None, reason).

    A given path is compared before anything is created, so refusing another path never touches the state (as
    openrouter.py's spend_ledger_problem())."""
    try:
        led = spend_ledger_path(beside)
        prob = OR.fixed_path_problem(given, led, "spend ledger")
        if prob:
            return None, prob
        ensure_state_dir(beside)
    except LedgerError as exc:
        return None, str(exc)
    for f in ledger_files(led):
        prob = prob or OR.own_file_problem(f)
    return (None, prob) if prob else (led, None)


def _require_user_ledger(ledger: Path, beside: Path | None = None) -> None:
    """Every write goes to this user's one Anthropic spend ledger, as openrouter.py's reserve() and settle() write only
    to this user's one OpenRouter ledger (#188): another path, the other account's ledger or a symlink is refused
    before anything is created or sent."""
    _, prob = spend_ledger_problem(ledger, beside)
    if prob:
        raise LedgerError(prob)


def _foreign_problem(entries: list, ledger: Path):
    foreign = [e for e in entries if e.get("entry") == "reserve" and e.get("account") != ACCOUNT]
    if foreign:
        return (f"spend ledger {ledger} holds {len(foreign)} reservation(s) from another account; use a separate "
                "Anthropic ledger")
    return None


def stop_micro(stop_at_usd) -> int:
    """A limit in whole microdollars, rounded down as openrouter.py's _stop_micro() does, never above this account's."""
    stop = int((Decimal(str(stop_at_usd)) * MICRO).to_integral_value(rounding=ROUND_FLOOR))
    return min(stop, STOP_AT_MICRO, HARD_CAP_MICRO)


def budget_problem(ledger: Path, worst_micro: int, stop_at_usd: float = STOP_AT_USD):
    """A preview only; reserve() is the atomic check."""
    stop, spent = stop_micro(stop_at_usd), spent_micro(ledger)
    if spent + worst_micro > stop:
        return (f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > stop-at "
                f"${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
    return None


def reserve(ledger: Path, worst_micro: int, stop_at_usd: float, meta: dict, deadline_at: float | None = None,
            beside: Path | None = None, policy: dict | None = None) -> str:
    """openrouter.py's reserve() for this account: atomically check the budget and append a reservation tagged
    "account": ACCOUNT, in this user's Anthropic ledger only, refusing a ledger that holds another account's entry. The
    same chain, lock, caps and deadline (RecheckRefused when the lock is not free before deadline_at)."""
    if not OR._micro(worst_micro, positive=True):
        raise BudgetError("worst case must be a positive integer of microdollars")
    _require_user_ledger(ledger, beside)
    with OR.locked(ledger, deadline_at):
        entries = OR._verify(ledger)
        prob = _foreign_problem(entries, ledger)
        if prob:
            raise BudgetError(prob)
        stop, spent = stop_micro(stop_at_usd), OR._spent(entries)
        if spent + worst_micro > stop:
            raise BudgetError(f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > "
                              f"stop-at ${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
        prob = None if policy is None else OR.policy_problem(entries, worst_micro, meta["label"], policy)
        if prob:
            raise BudgetError(prob)
        call_id = uuid.uuid4().hex
        OR._append(ledger, entries, {**meta, "account": ACCOUNT, "entry": "reserve", "call-id": call_id,
                                     "ts": now_iso(), "worst-case-micro": worst_micro, "spent-before-micro": spent})
        return call_id


def settle(ledger: Path, call_id: str, cost_micro: int, meta: dict, deadline_at: float | None = None,
           beside: Path | None = None) -> dict:
    """openrouter.py's settle() for this account, in this user's Anthropic ledger only."""
    if not OR._micro(cost_micro):
        raise LedgerError("settlement cost must be a non-negative integer of microdollars (never a bool or float)")
    _require_user_ledger(ledger, beside)
    with OR.locked(ledger, deadline_at):
        entries = OR._verify(ledger)
        return OR._append(ledger, entries, {**meta, "account": ACCOUNT, "entry": "settle", "call-id": call_id,
                                            "ts": now_iso(), "cost-micro": cost_micro})


# ---- the call -----------------------------------------------------------------------------------

def content_of(response) -> str:
    try:
        return "".join(b["text"] for b in response["content"] if isinstance(b, dict) and b.get("type") == "text")
    except (KeyError, TypeError):
        return ""


class _Capture:
    """Wraps the opener for one call: records the HTTP status and the response's anthropic-ratelimit-* and request-id
    headers (never a request header, so never the key), and reads the body itself, bounded as openrouter.py reads a
    reply (MAX_REPLY_BYTES, piece by piece, a body cut short or contradictorily framed refused), keeping the bytes that
    arrived as evidence. Redirect refusal stays the adapter's."""

    def __init__(self, inner, check=None):
        self.inner, self.seen, self.body, self.error_body, self.rejection = inner, {}, None, None, None
        # check: the last re-validation before the connection (the billing qualification); opened: whether the inner
        # opener was ever called, so bytes may have left (independent review of b5dcb309, F2)
        self.check, self.opened = check, False

    def _keep(self, status, headers):
        self.seen = {"http-status": status, "headers": {k.lower(): v for k, v in (headers or {}).items()
                                                        if k.lower().startswith("anthropic-ratelimit") or k.lower() == "request-id"}}

    def open(self, req, *a, **k):
        if self.check is not None:
            self.check()  # raises _NotSent: nothing has been opened, so nothing can have been sent
        self.opened = True
        try:
            resp = self.inner.open(req, *a, **k)
        except DA.urllib.error.HTTPError as exc:
            self._keep(exc.code, dict(exc.headers.items()) if exc.headers else {})
            # its body, before the adapter closes it: an explicit rejection is the request's end, and any usage it carries
            # still proves cost, wherever it stands, so it is read as far as a reply is (openrouter.py's _send stops at
            # ERROR_READ_BYTES: a longer body settled at the worst case though its usage proved more; break test of
            # 91900e9d). A rejection is still only a body under ERROR_READ_BYTES (_rejection)
            try:
                raw, raw_error = OR._read_body(exc, MAX_REPLY_BYTES + 1)
            except Exception as read_exc:  # noqa: BLE001
                raw, raw_error = b"", read_exc
            self.error_body = raw
            try:
                self.rejection = (_rejection(exc.code, raw, raw_error) if OR._error_body_problem(exc, raw) is None
                                  else None)
            except Exception:  # noqa: BLE001
                self.rejection = None
            raise
        self._keep(getattr(resp, "status", None), dict(resp.headers.items()) if getattr(resp, "headers", None) else {})
        return _Body(resp, self)


def _non_finite(doc) -> bool:
    """Whether a decoded document holds a float that is not finite, anywhere (iterative: no recursion limit)."""
    stack = [doc]
    while stack:
        v = stack.pop()
        if isinstance(v, float) and not math.isfinite(v):
            return True
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, list):
            stack.extend(v)
    return False


class _NotSent(Exception):
    """Raised before the inner opener is called: no connection was opened, so no request was sent."""


def _qualification_check(fn, pid):
    """The billing qualification re-validated as the adapter re-validates it before every real operation
    (fn.input_token_ceiling: _BillingContext.profile re-reads the record): a qualification that lapsed or changed
    raises _NotSent."""
    def check():
        try:
            fn.input_token_ceiling(pid)
        except DA.DispatchRefused as exc:
            raise _NotSent(f"the billing qualification no longer holds ({exc})") from None
    return check


class _Body:
    """The response as the adapter reads it (`with ... as resp: resp.read()`), read through openrouter.py's bounded
    reader."""

    def __init__(self, resp, capture):
        self.resp, self.capture = resp, capture
        self.status, self.headers = getattr(resp, "status", None), getattr(resp, "headers", None)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        close = getattr(self.resp, "close", None)
        if close is not None:
            with contextlib.suppress(Exception):
                close()
        return False

    def read(self, *a):
        data, error = OR._read_body(self.resp, MAX_REPLY_BYTES + 1)
        self.capture.body = data
        if isinstance(error, http.client.IncompleteRead):
            raise ValueError(f"incomplete reply: the body was cut short ({error!r})")
        if error is not None:
            raise error
        if len(data) > MAX_REPLY_BYTES:
            raise ValueError(f"reply larger than {MAX_REPLY_BYTES} bytes")
        left = getattr(self.resp, "length", None)
        if isinstance(left, int) and not isinstance(left, bool) and left > 0:
            raise ValueError(f"incomplete reply: {left} bytes of the declared Content-Length never arrived")
        framing = OR._framing_problem(self.headers)
        if framing:
            raise ValueError(f"contradictory framing: {framing}")
        # strictly, before the adapter's plain json.loads sees it (independent review of b5dcb309, F1): a member named
        # twice anywhere (usage or a field in it, stop_reason, content, model, id, any nested object), NaN or Infinity
        # refuses the reply, which is then not kept and settles at no less than any copy of its usage proves
        # (_usage_evidence), as openrouter.py's _send decodes with strict_loads
        try:
            doc = OR.strict_loads(data)
            # strict_loads reads a literal such as 1e400 as an infinity; JSON has none, and a record holding one could
            # not be written strictly (review R3): such a reply is refused too
            if _non_finite(doc):
                raise ValueError("a number too large to be finite (such as 1e400)")
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"reply is not strict JSON ({_exc_full(exc)}); not kept") from None  # scrubbed, then cut
        return data


# Anthropic's explicit refusals of a request (its errors page): invalid request, authentication, billing, permission,
# not found, request too large, rate limited. 500 (api_error), 529 (overloaded) and any other status are not.
REJECTION_STATUSES = (400, 401, 402, 403, 404, 413, 429)
ERROR_TYPE_CHARS = 64


def _rejection(status: int, raw: bytes, read_error) -> dict | None:
    """An explicit rejection, or None: a status in REJECTION_STATUSES whose error body was read whole and decodes as
    Anthropic's error document ({"type": "error", "error": {"type": ...}}), as openrouter.py's _rejection() reads
    OpenRouter's. It says the request ended, never that nothing was spent."""
    if status not in REJECTION_STATUSES or read_error is not None or not raw or len(raw) >= OR.ERROR_READ_BYTES:
        return None
    try:
        doc = OR.strict_loads(raw)
    except (ValueError, RecursionError):
        return None
    err = doc.get("error") if isinstance(doc, dict) and doc.get("type") == "error" else None
    if not isinstance(err, dict):
        return None
    etype = err.get("type")
    return {"status": status,
            "error-type": etype if isinstance(etype, str) and 0 < len(etype) <= ERROR_TYPE_CHARS else None}


def _decoded(raw):
    """The reply bytes as a JSON object (strictly), or None."""
    if not raw:
        return None
    try:
        doc = OR.strict_loads(raw)
    except (ValueError, RecursionError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _shown_count(v, key: str | None = None) -> str:
    key = (_key() or "") if key is None else key
    return str(v) if type(v) is int else _scrub_text(repr(v), key, 40)  # scrubbed whole, then cut


def _refusal_cause(reply, model: str, key: str | None = None):
    """What a 200 reply the adapter refused reported, in words, or None: another model ("model reported X, requested
    Y"), else cache usage ("cache usage reported: N cache-read / M cache-write tokens"; a value that is not an int
    is shown as it came). Checked in the adapter's order: the model first."""
    if not isinstance(reply, dict):
        return None
    key = (_key() or "") if key is None else key  # never cut unscrubbed: without a key given, this process's own
    reported = reply.get("model")
    if reported != model:
        shown = (OR._reported(_scrub_text(reported, key)) if isinstance(reported, str)
                 else _scrub_text(repr(reported), key, 200))  # scrubbed whole, then cut
        return f"model reported {shown!r}, requested {model!r}" if isinstance(reported, str) else \
            f"model reported {shown}, requested {model!r}"
    usage = reply.get("usage")
    if not isinstance(usage, dict):
        return None
    read = usage.get("cache_read_input_tokens", 0)
    write = usage.get("cache_creation_input_tokens", 0)
    parts = usage.get("cache_creation")
    if write in (0, None) and isinstance(parts, dict) and all(type(v) is int for v in parts.values()):
        write = sum(parts.values()) if parts else write
    if (read, write) == (0, 0) and not (isinstance(parts, dict) and any(v != 0 for v in parts.values())):
        return None
    return (f"cache usage reported: {_shown_count(read, key)} cache-read / {_shown_count(write, key)} cache-write "
            "tokens")


EVIDENCE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _usage_evidence(raw):
    """{"model": <the first model string>, "models": [every model string], "usage": {field: highest valid count}} read
    from a reply's top-level members, or None. openrouter.py's _usage_evidence() cannot be called unchanged: it keeps
    only OpenRouter's billing fields (prompt_tokens, completion_tokens, cost, reasoning) through its _schema_usage() and
    records no model. So its pieces are used as they are: the encoding json.loads would detect, decoded with errors
    replaced; its _Pairs (every pair kept, duplicates too) and _bounded_int (an integer literal too long to be a
    measurement is unknown, never an error); NaN and the infinities read as nothing; its _count() (an int in
    0..MAX_TOKEN_COUNT); and its scan, one top-level member at a time, stopping at the first member that cannot be read,
    so trailing data or a bad member never throws away a usage copy read before it. Only the field names are this
    transport's (Anthropic's usage fields); each takes the highest valid value of every copy (R17-4, review R2).
    usage.cache_creation breaks the cache writes down by lifetime: cache_creation_input_tokens is the higher of the
    reported total and the sum of the parts, each part at its highest valid copy (review of df02b82e). A sum above
    MAX_TOKEN_COUNT counts as MAX_TOKEN_COUNT: its parts are valid, so it proves at least that much."""
    if not raw:
        return None
    try:
        text = raw.decode(json.detect_encoding(raw), errors="replace")
    except (LookupError, TypeError):
        return None
    dec = json.JSONDecoder(parse_int=OR._bounded_int, parse_constant=lambda _c: None, object_pairs_hook=OR._Pairs)
    usage, writes, models, i, n = {}, {}, [], 0, len(text)

    def ws(j):
        while j < n and text[j] in " \t\r\n":
            j += 1
        return j
    try:
        i = ws(i)
        if i >= n or text[i] != "{":
            return None
        i += 1
        while True:
            i = ws(i)
            if i >= n or text[i] == "}":
                break
            key, i = dec.raw_decode(text, i)
            if not isinstance(key, str):
                break
            i = ws(i)
            if i >= n or text[i] != ":":
                break
            value, i = dec.raw_decode(text, ws(i + 1))
            if key == "model" and isinstance(value, str):
                models.append(value)
            if key == "usage" and isinstance(value, OR._Pairs):
                for field, v in value:
                    if field == "cache_creation" and isinstance(v, OR._Pairs):
                        for part, c in v:
                            if OR._count(c) is not None:
                                writes[part] = max(writes.get(part, 0), c)
                    v = OR._count(v)
                    if field in EVIDENCE_FIELDS and v is not None:
                        usage[field] = max(usage.get(field, 0), v)
            i = ws(i)
            if i < n and text[i] == ",":
                i += 1
                continue
            break
    except (ValueError, RecursionError):
        pass
    if writes:
        usage["cache_creation_input_tokens"] = max(usage.get("cache_creation_input_tokens", 0),
                                                   min(sum(writes.values()), OR.MAX_TOKEN_COUNT))
    if not usage:
        return None
    return {"model": models[0] if models else None, "models": models, "usage": usage}


def _proven_micro(reply, model: str, prices: dict):
    """What a reply's readable usage proves was spent, in microdollars, or None: for a reply the adapter refused (another
    model, cache usage, usage outside the qualified scope) or an error body, so its settlement is never below it.
    Each count is openrouter.py's _count() (an int in 0..MAX_TOKEN_COUNT; anything else proves nothing). An upper
    bound of Anthropic's charge: cache reads at the full input rate, cache writes at twice it (the dearest write),
    output (thinking included) at the output rate, all at the dearer of the requested model's and, when it is an
    approved one, the reported model's pinned rates, at the tier of the whole input."""
    usage = reply.get("usage") if isinstance(reply, dict) else None
    if not isinstance(usage, dict):
        return None
    it, ot = OR._count(usage.get("input_tokens")), OR._count(usage.get("output_tokens"))
    cw, cr = OR._count(usage.get("cache_creation_input_tokens")), OR._count(usage.get("cache_read_input_tokens"))
    if it is None and ot is None and cw is None and cr is None:
        return None
    whole = (it or 0) + (cr or 0) + (cw or 0)
    models = [model]
    for other in [reply.get("model"), *(reply.get("models") or [])]:
        if isinstance(other, str) and other not in models and other in MODEL_TO_PROFILE:
            models.append(other)
    rates = []
    for m in models:
        with contextlib.suppress(Exception):
            rates.append(pinned_rates(m, whole, prices))
    if not rates:
        return None
    i_rate = max(OR._rate(r, "input-per-mtok") for r in rates)
    o_rate = max(OR._rate(r, "output-per-mtok") for r in rates)
    return OR._ceil(Decimal((it or 0) + (cr or 0) + 2 * (cw or 0)) * i_rate + Decimal(ot or 0) * o_rate)


def _opener():
    """The adapter's opener (redirects refused, as tools/dispatch_core.build_opener()) with openrouter.py's tracked
    connections: every socket is registered for the call's deadline, the deadline is checked after connecting and
    before every send, and at the deadline the call's sockets are shut down. Never via a proxy from the environment
    (as openrouter.py's opener): the key in x-api-key never transits one."""
    return DA.urllib.request.build_opener(DA.urllib.request.ProxyHandler({}), DA._NoRedirectHandler(),
                                          OR._HTTPHandler(), OR._HTTPSHandler())


OPENER_FACTORY = _opener  # tests replace this; nothing else should


KEY_WINDOW = 8  # a piece of the key this long or longer never reaches a file (the final review of the port, F1)


def _key_pattern(key: str):
    return re.compile(re.escape(key), re.IGNORECASE) if key else None


def _scrub(obj, key: str):
    """obj with every occurrence of the key, in any case, removed from its strings (openrouter.py's _redact_key, for
    this module's key; case-insensitively: a reply that changes the key's case still names it). Applied to decoded
    values, so a key a reply spells with JSON escapes is the key here. For model output and the request: only the
    whole key is replaced, so text that merely shares a piece of it stays as written. A reply's other members go
    through _scrub_meta(), and diagnostics, which are cut, through _scrub_text() first."""
    if not key:
        return obj
    pattern = _key_pattern(key)
    return _map_strings(obj, lambda v: pattern.sub("[REDACTED]", v) if isinstance(v, str) else v)


# the names and values this module and dispatch.py read in a reply the adapter kept: Anthropic's own fixed words, never
# taken for a piece of the key, so a key that shares one cannot break a paid reply
REPLY_WORDS = frozenset((
    "id", "type", "role", "model", "content", "stop_reason", "stop_sequence", "usage", "message", "assistant",
    "end_turn", "max_tokens", "refusal", "tool_use", "pause_turn", "input_tokens", "output_tokens",
    "cache_creation_input_tokens", "cache_read_input_tokens", "cache_creation", "ephemeral_5m_input_tokens",
    "ephemeral_1h_input_tokens", "server_tool_use", "output_tokens_details", "thinking_tokens", "inference_geo",
    "service_tier", "speed", "standard", "global", "error", "text", "thinking", "redacted_thinking"))


def _scrub_meta(obj, key: str, limit: int | None = None):
    """obj, a reply's metadata, with every piece of the key removed from its names and strings (_scrub_text), then each
    cut to limit characters; REPLY_WORDS stay as they are."""
    return _map_strings(obj, lambda v: _scrub_text(v, key, limit) if isinstance(v, str) and v not in REPLY_WORDS else v)


def _scrub_reply(doc, key: str, model: str):
    """A kept reply fit for a file: its content (model output) without the whole key (_scrub), every other member, name
    or value, without any piece of it (review of df02b82e: a stop_reason, a name inside usage or an unknown member lost
    only the whole key). The model is the requested one (the adapter checked it), so it is kept as it is. Nothing about
    the call is decided from the result: _send() reads the reply as it came."""
    if not isinstance(doc, dict):
        return _scrub(doc, key)
    out, given = {}, {}
    for k, v in doc.items():
        _put(out, given, _scrub_meta(k, key), _scrub_content(v, key) if k == "content" else v if k == "model" and v == model
             else _scrub_meta(v, key))
    return out


def _put(out: dict, given: dict, name, value) -> None:
    """out[name] = value, under "name (2)", "name (3)"... when the scrub made two names equal: no member is lost (GPT
    review of 69e6a613, P2). A name in REPLY_WORDS is never renamed: no scrubbed or cut name equals one. given holds the
    last number tried for each name of this object, so a reply full of equal names takes no longer than any other."""
    free = name
    while free in out:
        given[name] = given.get(name, 1) + 1
        free = f"{name} ({given[name]})"
    out[free] = value


def _scrub_content(content, key: str):
    """Model output without the whole key, also where only its text blocks together give the key: dispatch.py and
    content_of() join them. Then the first text block holds the joined text and the others are empty."""
    out = _scrub(content, key)
    texts = [b for b in out if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
             ] if isinstance(out, list) else []
    joined = "".join(b["text"] for b in texts)
    if _scrub(joined, key) != joined:
        for b in texts:
            b["text"] = ""
        texts[0]["text"] = _scrub(joined, key)
    return out


def _shown_stop(v, key: str):
    """The stop_reason for the ledger, the log and the record's own field: None as it is, a string scrubbed and then cut
    to 200 characters, anything else as its text, the same. Never equal to a known stop_reason unless it was one."""
    if v is None or isinstance(v, str) and v in REPLY_WORDS:
        return v
    return _scrub_text(v if isinstance(v, str) else repr(v), key, 200)


def _map_strings(obj, leaf):
    """obj with leaf() applied to every name and every value that is not an object or a list; iterative, so no nesting
    depth can raise RecursionError between the paid call and its settlement."""
    if not isinstance(obj, (dict, list)):
        return leaf(obj)
    root = {} if isinstance(obj, dict) else []
    stack = [(obj, root)]
    while stack:
        src, dst = stack.pop()
        given = {}
        for k, v in (src.items() if isinstance(src, dict) else enumerate(src)):
            if isinstance(v, (dict, list)):
                nv = {} if isinstance(v, dict) else []
                stack.append((v, nv))
            else:
                nv = leaf(v)
            if isinstance(dst, dict):
                _put(dst, given, leaf(k), nv)
            else:
                dst.append(nv)
    return root


def _scrub_text(text, key: str, limit: int | None = None):
    """A provider-derived diagnostic with every piece of the key at least KEY_WINDOW characters long removed, in any
    case, and only then cut to limit characters (the final review of the port, F1: a cut before the scrub left part of
    a key that straddled it). Not a string: returned as it is (callers pass text). Only the first limit + len(key)
    characters are scanned: no window that starts before the cut ends beyond them."""
    if not isinstance(text, str) or not key:
        return text if limit is None or not isinstance(text, str) else text[:limit]
    if limit is not None:
        text = text[:limit + len(key) + KEY_WINDOW]
    if len(key) < KEY_WINDOW:
        out = _key_pattern(key).sub("[REDACTED]", text)
        return out if limit is None else out[:limit]
    k = key.lower()
    windows = {k[i:i + KEY_WINDOW] for i in range(len(k) - KEY_WINDOW + 1)}
    # one character at a time, so a character whose lower case is longer (U+0130) never shifts the positions
    low = "".join(c.lower() if len(c.lower()) == 1 else "\0" for c in text)
    marked = bytearray(len(text))
    for i in range(len(low) - KEY_WINDOW + 1):
        if low[i:i + KEY_WINDOW] in windows:
            marked[i:i + KEY_WINDOW] = b"\1" * KEY_WINDOW
    if not any(marked):
        return text if limit is None else text[:limit]
    out, i = [], 0
    while i < len(text):
        if marked[i]:
            while i < len(text) and marked[i]:
                i += 1
            out.append("[REDACTED]")
        else:
            j = i
            while j < len(text) and not marked[j]:
                j += 1
            out.append(text[i:j])
            i = j
    out = "".join(out)
    return out if limit is None else out[:limit]


def _header_name(name: str, key: str) -> str:
    """A kept response header's name, scrubbed as a whole when it holds a piece of the key (GPT review of 69e6a613, P1: the
    fixed start that _Capture keeps it by was left out of the scrub, so a piece that began in it stayed). A piece wholly
    inside that start is Anthropic's own word, as REPLY_WORDS are."""
    fixed = "anthropic-ratelimit"
    past = name[len(fixed) - KEY_WINDOW + 1:] if name.startswith(fixed) else name  # every piece that is not wholly inside
    return name if name == "request-id" or _scrub_text(past, key) == past else _scrub_text(name, key)


def _exc_full(exc) -> str:
    """type: message, uncut (openrouter.py's _exc_text() cuts it, which must come after the scrub)."""
    try:
        return f"{type(exc).__name__}: {exc}"
    except BaseException:  # noqa: BLE001
        try:
            return str(type(exc).__name__)
        except BaseException:  # noqa: BLE001
            return "an exception that cannot be described"


def _release(ledger, call_id, kind, label, why, deadline_at: float, worst: int, beside) -> str:
    """openrouter.py's _release(): nothing was sent, so the reservation is settled at 0, waiting for the ledger at most
    CLEANUP_MARGIN_S past the call's deadline; otherwise what stays charged, for the refusal to report."""
    try:
        settle(ledger, call_id, 0, {"kind": kind, "label": label,
                                    "cost-source": OR._diag(_scrub_text(f"not sent ({why})", _key() or ""))},
               deadline_at=deadline_at + CLEANUP_MARGIN_S, beside=beside)
        return ""
    except Exception as exc:  # noqa: BLE001 - any failure leaves the reservation charged; say so, never hide it
        return (f"; the reservation {call_id} stays charged at its worst case ${micro_to_usd(worst):.6f} "
                f"(release failed: {OR._exc_text(exc)}); if the release was partly written, the spend ledger may be "
                "inconsistent, and real mode refuses until it is repaired")


def _prepare_send(sent: dict, log_fd: int, call_id: str, deadline_at: float, recheck, key: str,
                  qualification_check=None):
    """openrouter.py's _prepare_send() for this transport: the pre-send log line (a worker joined only until the
    deadline), the deadline, the recheck (a worker joined only for the time left; only None passes, only a plain
    non-empty str is a reason), the deadline again, then the call's deadline timer. It never releases the
    reservation: a refusal raises openrouter.py's _Refusal, and chat()'s one guard releases."""
    entry = {"ts": now_iso(), "call-id": call_id, "method": "POST", "url": DA.APPROVED_ENDPOINT + "/v1/messages",
             "headers": {"x-api-key": "[REDACTED]", "anthropic-version": "2023-06-01",
                         "content-type": "application/json"}, "body": _scrub(sent, key)}
    wfd = os.dup(log_fd)

    def write():
        try:
            OR._write_log(wfd, entry)
        finally:
            os.close(wfd)
    done, failed = OR._bounded(write, deadline_at, not_started=lambda: os.close(wfd))
    if failed or not done:
        why = ("request log write failed" if failed else "the request log write did not finish before the call's "
               "deadline")
        if failed:
            raise OR._Refusal(why, BudgetError, f"{why} ({failed}); nothing sent")
        raise OR._Refusal(why, RecheckRefused, f"{why}; nothing sent")
    why = None
    if deadline_at - time.monotonic() <= 0:
        why = "the call's deadline passed before sending (time spent preparing or waiting for the spend ledger)"
    elif recheck is not None:
        result = {}

        def run():
            result["why"] = recheck()
        done, failed = OR._bounded(run, deadline_at)
        if failed:
            why = f"recheck before sending failed ({failed})"
        elif not done:
            why = "the recheck before sending did not finish before the call's deadline"
        elif "why" not in result:
            why = "the recheck before sending ended without a result"
        elif result["why"] is not None and (type(result["why"]) is not str or not result["why"]):
            why = "the recheck before sending returned something other than None or a reason"
        else:
            why = result["why"]
    if not why and qualification_check is not None:
        try:  # the qualification again, after the waits and the recheck (review of b5dcb309, F2)
            qualification_check()
        except _NotSent as exc:
            why = str(exc)
    remaining = deadline_at - time.monotonic()
    if not why and remaining <= 0:
        why = "the call's deadline passed before sending (time spent preparing or waiting for the spend ledger)"
    if why:
        raise OR._Refusal(why, RecheckRefused, f"{why}; nothing sent")
    call = OR._Deadline(remaining, at=deadline_at)
    timer = threading.Timer(max(0.0, deadline_at - time.monotonic()), call.expire)
    timer.daemon = True
    OR._CALL.deadline = call  # this thread's call, in this module's private openrouter.py instance (its own state)
    timer.start()
    return call, timer


@OR._outward
def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = CHAT_TIMEOUT_S, deadline_at: float | None = None, recheck=None,
         qualification_path: Path | None = None, beside: Path | None = None, policy: dict | None = None) -> dict:
    """One real POST /v1/messages through tools/dispatch_adapter.py, reserved first and settled after.

    Raises BudgetError (or LedgerError) before anything is reserved or sent when the key is missing, the body breaks
    the request contract, the billing qualification refuses, the policy price is below the pinned rate, the ledger
    is not this user's Anthropic ledger, is foreign or broken, or the worst case would pass stop_at.
    deadline_at and recheck as openrouter.py's chat() (#188): one absolute deadline (time.monotonic()) for the whole
    call, the default timeout from now; RecheckRefused (nothing sent) when it has passed before preparing, while the
    spend ledger is locked, before the send, or when recheck() (called after the reservation and the pre-send log line,
    just before the send) returns a reason, fails or does not finish in time. A refusal after the reservation releases
    it (settled at 0). At the deadline the call's sockets are shut down and the call settles at its worst case.
    beside: the OpenRouter state directory (grok/) as the caller's own openrouter.py instance computes it
    (hosts/grok/dispatch.py passes it), so the ledger is checked against the same state root; None: this module's.
    """
    if deadline_at is None:
        deadline_at = time.monotonic() + timeout
    if time.monotonic() >= deadline_at:
        raise RecheckRefused("the call's deadline had passed before preparing; nothing reserved or sent")
    key = _key()
    if key is None:
        raise BudgetError(f"{KEY_ENV} is not set")
    prob = key_problem() or request_problem(body)
    if prob:
        raise BudgetError(prob)
    model, mt = body["model"], body["max_tokens"]
    pid = MODEL_TO_PROFILE[model]
    est = prompt_tokens_estimate(body)
    prices = pinned_prices()
    prob = _price_below(price, pinned_rates(model, est, prices))
    if prob:
        raise BudgetError(prob)
    try:
        fn = DA.build_dispatch_fn(api_key=key, endpoint=DA.APPROVED_ENDPOINT, max_tokens=mt, timeout_s=timeout,
                                  prices_path=PRICES_PATH,
                                  qualification_path=Path(qualification_path or DA.QUALIFICATION_PATH))
        ceiling = fn.input_token_ceiling(pid)  # refuses an unqualified profile or a max_tokens above its ceiling
    except DA.DispatchRefused as exc:
        raise BudgetError(f"Anthropic dispatch adapter refused before sending: {exc}") from None
    if fn.price_sha256 != PRICES_SHA256:
        raise BudgetError("the billing qualification is bound to another price file than the pinned tools/prices-3.json")
    worst = worst_case_micro(est, mt, price)
    if time.monotonic() >= deadline_at:
        raise RecheckRefused("the call's deadline had passed before preparing; nothing reserved or sent")
    _require_user_ledger(ledger, beside)  # before the request log is opened: a refused ledger creates nothing
    # previews before the log is opened, under the call's deadline (reserve() checks both again under the lock)
    try:
        with OR.locked(ledger, deadline_at):
            entries = OR._verify(ledger)
    except OSError as exc:  # a refusal, as reserve()'s: it left the task's outcome unknown (review of 2026-12-24, A11)
        raise LedgerError(f"the spend ledger could not be read ({OR._exc_text(exc)}); nothing reserved or sent") from exc
    prob = _foreign_problem(entries, ledger)
    if prob:
        raise BudgetError(prob)
    stop, spent = stop_micro(stop_at), OR._spent(entries)
    if spent + worst > stop:
        raise BudgetError(f"worst case ${micro_to_usd(worst):.6f} + spent ${micro_to_usd(spent):.6f} > "
                          f"stop-at ${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
    prob = None if policy is None else OR.policy_problem(entries, worst, label, policy)
    if prob:
        raise BudgetError(prob)
    protected = ledger_files(ledger)
    try:
        prob = OR.same_file_problem(request_log, protected)
        if prob:
            raise LedgerError(prob)
        log_fd = OR._open_log(request_log, protected)
    except OSError as exc:
        raise BudgetError(OR._diag(f"request log {request_log} unusable ({OR._exc_text(exc)}); nothing sent")) from exc
    try:
        return _chat_logged(body, ledger, log_fd, kind, label, stop_at, est, mt, worst, ceiling, prices, fn, pid,
                            deadline_at, recheck, key, beside, timeout, policy)
    finally:
        try:
            os.close(log_fd)
        except OSError:
            pass


def _chat_logged(body, ledger, log_fd, kind, label, stop_at, est, mt, worst, ceiling, prices, fn, pid, deadline_at,
                 recheck, key, beside, timeout, policy) -> dict:
    model = body["model"]
    try:
        call_id = reserve(ledger, worst, stop_at, {"kind": kind, "label": label, "model-requested": model,
                                                   "provider-requested": PROVIDER, "prompt-estimate": est,
                                                   "max-tokens": mt, "input-token-ceiling": ceiling},
                          deadline_at=deadline_at, beside=beside, policy=policy)
    except OSError as exc:
        raise LedgerError(f"the reservation could not be written ({OR._exc_text(exc)}); nothing sent; the spend ledger "
                          "may be inconsistent") from exc
    sent = {"model": model, "max_tokens": mt, "messages": body["messages"], "service_tier": "standard_only",
            "inference_geo": "global", "stream": False}
    # one guard over everything between the reservation and the send, as openrouter.py's _chat_logged(): any failure
    # before the request can go out releases the reservation (or names it as still charged), exactly once
    try:
        call, timer = _prepare_send(sent, log_fd, call_id, deadline_at, recheck, key, _qualification_check(fn, pid))
    except BaseException as exc:
        OR._CALL.deadline = None
        kind_of = type(exc)
        refusal = exc if kind_of is OR._Refusal else None
        left = _release(ledger, call_id, kind, label,
                        refusal.why if refusal is not None else "preparing the request failed", deadline_at, worst,
                        beside)
        if not issubclass(kind_of, Exception):
            raise
        if refusal is not None:
            raise refusal.cls(OR._diag_join(refusal.message, left)) from exc
        raise RecheckRefused(OR._diag_join(f"preparing the request failed ({OR._exc_text(exc)}); nothing sent",
                                           left)) from exc
    return _send(body, ledger, log_fd, kind, label, est, mt, worst, prices, fn, pid, call_id, call, timer, key,
                 beside, timeout, deadline_at)


# the adapter reads its opener from a module global, which holds this call's capture while it sends: one call at a time in
# this process, or two would share a capture and one that was sent would be booked as not sent
_ADAPTER = threading.Lock()


def _send(body, ledger, log_fd, kind, label, est, mt, worst, prices, fn, pid, call_id, call, timer, key, beside,
          timeout, deadline_at) -> dict:
    model = body["model"]
    doc, error, failure = None, None, None
    capture = None
    held = _ADAPTER.acquire(timeout=max(0.0, call.at - time.monotonic()))
    saved = DA._HTTP_OPENER
    try:
        if not held:
            raise _NotSent("another call of this process was still sending at the call's deadline")
        capture = _Capture(OPENER_FACTORY(), check=_qualification_check(fn, pid))
        DA._HTTP_OPENER = capture  # this module's private adapter instance only
        doc = fn.complete(pid, body["messages"][0]["content"])
    except DA.DispatchRefused as exc:  # HTTP, identity, cache or scope refusal: what was billed is unknown
        error, failure = f"refused: {exc}", exc
    except Exception as exc:  # noqa: BLE001 - a transport failure of any type settles below (openrouter.py's _send)
        # http.client's IncompleteRead, BadStatusLine and LineTooLong are not OSError (break test of #192, H-1)
        error, failure = _exc_full(exc), exc  # uncut: scrubbed below, then cut
    finally:
        if held:
            DA._HTTP_OPENER = saved
            _ADAPTER.release()
        timer.cancel()
        OR._CALL.deadline = None
        call_expired = call.expired or time.monotonic() >= call.at
        call.close()
    if doc is None and (capture is None or not capture.opened):
        # the adapter refused (its qualification re-read, its request scope) or failed before the opener was ever
        # called: no connection was opened, so nothing was sent. Released, as a refusal before the send (review of
        # b5dcb309, F2); once the opener was called, bytes may have left and the call settles below, never at 0
        why = str(failure) if isinstance(failure, _NotSent) else f"refused before any connection was opened ({error})"
        left = _release(ledger, call_id, kind, label, why, deadline_at, worst, beside)
        raise RecheckRefused(OR._diag_join(_scrub_text(f"{why}; nothing sent", key), left))
    if call_expired:
        # the call did not end inside its deadline: nothing about it is known to have ended (openrouter.py's rule)
        doc = None
        error = f"overall deadline of {timeout:g} s passed before the reply was complete" + (f" ({error})" if error else "")
    seen = capture.seen if capture is not None else {}
    if doc is not None:
        try:  # serialised as the ledger and the record serialise it, and no deeper than openrouter.py allows
            json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")  # no NaN or infinity (review R3)
            if OR._depth_over(doc, OR.MAX_REPLY_DEPTH):
                raise ValueError(f"reply nested deeper than {OR.MAX_REPLY_DEPTH} levels")
        except (ValueError, RecursionError) as exc:
            doc, error = None, f"reply cannot be kept ({type(exc).__name__}: {exc})"
    # the reply as it came: success, stop reason, identity, usage and cost are read from it, and only what is stored or
    # shown is scrubbed (GPT review of 69e6a613, P2)
    reply = doc
    doc = _scrub_reply(reply, key, model)
    error = OR._diag(_scrub_text(error, key)) if error is not None else None  # scrubbed whole, then cut
    usage = reply.get("usage") if isinstance(reply, dict) else None
    usage_shown = _scrub_meta(usage, key, 200)  # for the log and the record's own field: names and strings bounded
    raw_stop = reply.get("stop_reason") if isinstance(reply, dict) else None
    stop = _shown_stop(raw_stop, key)
    status = seen.get("http-status")
    # the reply as it arrived, when the adapter did not keep it: evidence of cost and of what answered, never a reply
    ok_status = type(status) is int and 200 <= status < 300  # its body was read as a reply's, not as an error's
    # (of an error's body, no more than ERROR_READ_BYTES is shown; its usage is read from all of it, below)
    raw = None if doc is not None or capture is None else _decoded(
        capture.body if ok_status else (capture.error_body or b"")[:OR.ERROR_READ_BYTES])
    rejection = capture.rejection if capture is not None and not call_expired else None
    if isinstance(rejection, dict) and isinstance(rejection.get("error-type"), str):  # provider-derived text too
        rejection = dict(rejection, **{"error-type": _scrub_text(rejection["error-type"], key)})
    headers, given = None if seen.get("headers") is None else {}, {}
    for k, v in (seen.get("headers") or {}).items():
        _put(headers, given, _header_name(k, key), _scrub_text(v, key) if isinstance(v, str) else v)
    seen = {"http-status": seen.get("http-status"), "headers": headers}
    cause = _refusal_cause(raw, model, key) if doc is None and ok_status else None
    if cause:  # the coordinator's ruling: a refused reply's reason says what it reported, so a person knows what to do
        error = OR._diag(_scrub_text(f"{error} ({cause})" if error else cause, key))
    violation = None
    if doc is None:
        # #188's settlement rule: unknown usage keeps the worst case, and never below what the reply proves
        proven = _proven_micro(_usage_evidence(capture.body if ok_status else capture.error_body)
                               if capture is not None else None, model, prices)
        if proven is not None and proven > worst:
            cost, source = proven, f"HTTP {status}, reply refused or unreadable: its readable usage proves more than the worst case"
        else:
            cost, source = worst, "reply refused or unreadable (usage unknown): kept at worst case"
        violation = error
    else:
        pt, ot = usage["input_tokens"], usage["output_tokens"]  # checked by the adapter: non-negative ints in scope
        try:  # the rates were read and checked before the reservation; a failure here still settles, at the worst case
            actual = pinned_rates(model, pt, prices)
            cost = OR._ceil(Decimal(pt) * OR._rate(actual, "input-per-mtok")
                            + Decimal(ot) * OR._rate(actual, "output-per-mtok"))
            source = "tokens x pinned price (Anthropic reports no cost; thinking is inside output_tokens)"
        except Exception as exc:  # noqa: BLE001 - never a bare exception between the send and its settlement
            cost, source = worst, f"pricing the reply failed ({OR._exc_text(exc)}): kept at worst case"
            violation = f"the reply could not be priced ({OR._exc_text(exc)})"
        if violation is None and pt > est:
            violation = f"input tokens {pt} above the prompt upper bound {est} the reservation assumed"
            cost, source = max(cost, worst), "contract violation: no less than the worst case"
        elif violation is None and status != 200:
            # the API answers a message with 200: what another 2xx stands for, and what it bills, is unknown (A11)
            violation = f"HTTP {status} is not the 200 of a whole reply (usage unknown)"
            cost, source = max(cost, worst), "contract violation: no less than the worst case"
        elif violation is None and (pt == 0 or ot == 0 and _holds_output(reply.get("content"))):
            # a prompt was sent and this came back, so the usage is not this call's: unknown, as if it were missing
            violation = ("the reply reports no input tokens for the prompt that was sent (usage unknown)" if pt == 0 else
                         "the reply reports no output tokens for the content it holds (usage unknown)")
            cost, source = max(cost, worst), "contract violation: no less than the worst case"
        # stop_reason "refusal" is the model's answer, not a violation: its true cost is booked (dispatch.py
        # classifies it as content_filtered, final), and it is never a success (success())
    thinking = ((usage or {}).get("output_tokens_details") or {}).get("thinking_tokens") if isinstance(usage, dict) else None
    contract_ok = doc is not None and violation is None
    # owner's decision (2026-12-06): a reply cut at max_tokens is not a success; its true cost is settled all the same
    incomplete = ("stop_reason max_tokens: the reply was cut at the max_tokens limit (incomplete)"
                  if contract_ok and raw_stop == "max_tokens" else None)
    shown = reply if isinstance(reply, dict) else raw if isinstance(raw, dict) else {}
    meta = {"kind": kind, "label": label, "model-requested": model, "provider-requested": PROVIDER,
            # the requested model as it is (dispatch.py compares it), any other scrubbed whole, then cut
            "model-reported": model if shown.get("model") == model else OR._reported(_scrub_text(shown.get("model"), key)),
            "generation-id": OR._reported(_scrub_text(shown.get("id"), key)),
            "stop-reason": stop, "identity-ok": doc is not None,
            "contract-ok": contract_ok, "contract-violation": violation, "incomplete": incomplete,
            "prompt-tokens": (usage or {}).get("input_tokens"),
            "completion-tokens": (usage or {}).get("output_tokens"), "reasoning-tokens": thinking,
            "cost-source": source, "worst-case-micro": worst, "error": (error or "")[:500] or None,
            "http-status": seen.get("http-status"), "response-headers": seen.get("headers")}
    settled = True
    try:
        settle(ledger, call_id, cost, meta, beside=beside)
    except (LedgerError, OSError, RecursionError) as exc:  # a full disk must not lose a paid reply (as openrouter.py)
        settled = False
        error = OR._diag_join(f"{error}; " if error else "", "settlement failed after the call (the reservation stays "
                              "at its worst case; the ledger may be inconsistent and then fails closed): "
                              f"{_scrub_text(_exc_full(exc), key, OR.DIAG_KEEP_CHARS // 2)}")
    # the cost is known only when the adapter kept the reply within the contract and it was settled at its tokens x
    # the pinned rate; anything else is unknown, and the ledger keeps the conservative settlement
    cost_known = contract_ok and settled
    try:  # best effort: a failing log line must not lose the paid reply
        OR._write_log(log_fd, {"ts": now_iso(), "call-id": call_id, "status": status, "stop-reason": stop,
                               "contract-violation": violation, "incomplete": incomplete,
                               "model-reported": meta["model-reported"], "usage": usage_shown, "error": meta["error"]})
    except Exception:  # noqa: BLE001
        pass
    # status: the HTTP status observed; provider-reported: Anthropic's API reports none (break test of #192, H-8)
    r = {"status": status, "response": doc, "error": error, "identity-ok": doc is not None,
            "settled": settled, "contract-ok": contract_ok, "contract-violation": violation, "incomplete": incomplete,
            "stop-reason": stop, "cost-micro": cost, "cost-known": cost_known, "rejection": rejection,
            "generation-id": meta["generation-id"],
            "cost-usd": micro_to_usd(cost), "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst),
            "cost-source": source, "max-tokens": mt, "prompt-estimate": est, "model-reported": meta["model-reported"],
            "provider-reported": None, "transport": "api.anthropic.com", "prompt-tokens": meta["prompt-tokens"],
            "completion-tokens": meta["completion-tokens"], "reasoning-tokens": thinking,
            "http-status": meta["http-status"], "response-headers": meta["response-headers"],
            "usage": usage_shown}
    r["ok"] = success({**r, "response": reply, "stop-reason": raw_stop})
    return r


def _holds_output(content) -> bool:
    """Whether a reply's content is anything the model must have written: not empty, and not only empty text."""
    if not isinstance(content, list):
        return bool(content)
    return any(not (isinstance(b, dict) and b.get("type") == "text" and b.get("text") == "") for b in content)


def whole_text(reply) -> str | None:
    """The text of a whole Messages reply, or None: type "message" from the assistant, no "error" member, and a list of
    text blocks (string text) and thinking blocks only. hosts/grok/dispatch.py's anthropic_view() has the same rules of
    its own, so that it can classify a paid reply without loading this file; test A19 compares the two."""
    if not isinstance(reply, dict) or "error" in reply or reply.get("type") != "message" or reply.get("role") != "assistant":
        return None
    blocks = reply.get("content")
    if not isinstance(blocks, list) or not all(isinstance(b, dict) and (
            b.get("type") in ("thinking", "redacted_thinking") or b.get("type") == "text" and isinstance(b.get("text"), str))
            for b in blocks):
        return None
    return "".join(b["text"] for b in blocks if b["type"] == "text")


def success(r: dict) -> bool:
    """HTTP 200 from the requested model, usage inside the qualified scope, no violation, stop_reason "end_turn" (no
    refusal; owner's decision: stop_reason max_tokens is incomplete, not a success), a whole reply with some text, and
    the call settled."""
    return (isinstance(r, dict) and r.get("status") == 200 and r.get("identity-ok") is True
            and r.get("contract-ok") is True and r.get("incomplete") is None and r.get("stop-reason") == "end_turn"
            and r.get("settled") is True and bool(whole_text(r.get("response"))))


# ---- operator CLI: plan (no key, no network) and smoke (one paid call, owner's go only) ----------

SMOKE_PROMPT = "Reply with exactly the word OK and nothing else."


def _smoke_body(model: str, max_tokens: int) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": SMOKE_PROMPT}], "max_tokens": max_tokens}


def plan(model: str, max_tokens: int) -> dict:
    """The exact request and its worst case at the pinned price, computed offline."""
    body = _smoke_body(model, max_tokens)
    prob = request_problem(body)
    if prob:
        raise BudgetError(prob)
    est = prompt_tokens_estimate(body)
    price = pinned_rates(model, est)
    worst = worst_case_micro(est, max_tokens, price)
    return {"model": model, "max-tokens": max_tokens, "prompt": SMOKE_PROMPT, "prompt-upper-bound-tokens": est,
            "price-per-mtok": price, "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Claude via Anthropic's API: plan (offline) or smoke (ONE paid call).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "smoke"):
        sp = sub.add_parser(name)
        sp.add_argument("--model", required=True, choices=sorted(MODEL_TO_PROFILE))
        sp.add_argument("--max-tokens", type=int, required=True)
        if name == "smoke":
            sp.add_argument("--ledger", type=Path, default=None,
                            help="this user's Anthropic spend ledger (the default; a given path must be that file)")
            sp.add_argument("--request-log", type=Path, required=True)
            sp.add_argument("--qualification", type=Path, required=True, help="host-reviewed billing qualification")
            sp.add_argument("--approved-worst-case-usd", type=float, required=True,
                            help="the worst case the owner approved; refused unless it covers the computed one")
            sp.add_argument("--stop-at", type=float, default=STOP_AT_USD)
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # as dispatch.py: a console that cannot show a character gets its escape, so
        if hasattr(stream, "reconfigure"):   # a paid reply never ends in an encoding error
            stream.reconfigure(errors="backslashreplace")
    try:
        p = plan(args.model, args.max_tokens)
    except BudgetError as exc:
        print(f"REFUSED: {exc}")
        return 3
    print(json.dumps(p, indent=2))
    if args.cmd == "plan":
        return 0
    for flag, usd in (("--stop-at", args.stop_at), ("--approved-worst-case-usd", args.approved_worst_case_usd)):
        if not (math.isfinite(usd) and usd > 0):
            print(f"REFUSED: {flag} must be a positive finite number, not {usd}")
            return 3
    if args.request_log.resolve().is_relative_to(ROOT):
        print("REFUSED: keep the request log outside the repository")
        return 3
    args.ledger, prob = spend_ledger_problem(args.ledger)
    if prob:
        print(f"REFUSED: {prob}")
        return 3
    if OR.usd_to_micro(args.approved_worst_case_usd) < p["worst-case-micro"]:
        print(f"REFUSED: the approved worst case ${args.approved_worst_case_usd} is below the computed "
              f"${p['worst-case-usd']:.6f}")
        return 3
    try:
        before = spent_micro(args.ledger)
        r = chat(_smoke_body(args.model, args.max_tokens), p["price-per-mtok"], ledger=args.ledger,
                 request_log=args.request_log, kind="smoke", label="claude-anthropic-smoke", stop_at=args.stop_at,
                 qualification_path=args.qualification)
    except BudgetError as exc:
        print(f"REFUSED: {exc}; nothing sent")
        return 3
    try:  # the call is paid: whatever became of the ledger meanwhile, its result is printed
        after, broken = spent_micro(args.ledger), None
    except (BudgetError, OSError, ValueError, RecursionError) as exc:
        after, broken = "unreadable", OR._exc_text(exc)
    keep = ("ok", "settled", "error", "http-status", "stop-reason", "model-reported", "usage", "prompt-tokens", "completion-tokens",
            "reasoning-tokens", "cost-micro", "cost-usd", "worst-case-micro", "worst-case-usd", "cost-source",
            "contract-violation", "incomplete", "response-headers")
    print(json.dumps({**{k: r[k] for k in keep}, "ledger-before-micro": before, "ledger-after-micro": after}, indent=2))
    print("content:", content_of(r["response"])[:200])
    if broken is not None:
        print(f"STOP: the spend ledger cannot be read after the call ({broken}); the call was made and may have been paid: "
              "repair the ledger before any other call")
        return 5
    if r["incomplete"] is None and not r["ok"]:
        print("STOP: the call is not a success (see error, contract-violation, stop-reason and settled above; a reply must "
              "be an assistant message with text)")
        return 5
    if r["stop-reason"] != "end_turn":
        print(f"STOP: stop_reason {r['stop-reason']!r} is not end_turn")
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
