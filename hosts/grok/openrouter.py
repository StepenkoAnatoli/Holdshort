#!/usr/bin/env python3
"""OpenRouter transport, live prices and the spend ledger for the Grok host adapter's REAL mode.

Real mode is off by default (hosts/grok/dispatch.py needs --real-openrouter). The only real host
accepted anywhere is OPENROUTER_BASE. The key is read from the OPENROUTER_API_KEY environment
variable inside this process only; it is never printed, logged, written or put in argv or a URL.
Request logs carry a redacted Authorization marker, never the value; HTTP error text is redacted (the key and any
bearer token) before it is logged, settled or returned.

Money is integer microdollars (1 USD = 1_000_000), computed with Decimal (a settlement's tokens x price
exactly, in integers) and rounded UP.
A price "per MTok" in USD is numerically microdollars per token.

Spend ledger (JSON lines, hash-chained): every entry carries seq, prev (the previous entry's
hash) and hash (sha256 of the canonical entry without it); <ledger>.head records the last seq and
hash, so truncation, edits, reordering or deletion are detected and every reader fails closed.
Reserve-check-append is one transaction under an exclusive fcntl.flock on <ledger>.lock; with no
flock the module refuses (fail closed). A reservation is written before each real call at its
worst case (prompt upper bound x input price + max_tokens x output price, both x PRICE_MARGIN)
and settled after. The bound price is the dearest of the listed price, every xAI endpoint's price and every
conditional tier (pricing overrides: long-context or time-of-day), whatever the tier's condition, input_cache_write
counting as input and internal_reasoning as output; a fixed per-request charge ("request-usd" from pricing.request)
is added to the worst case and to the token-priced settlement. A price field or override that cannot be read refuses. An unsettled reservation counts at its worst case forever (a killed child can
only over-count). Settlement never undercounts: missing, malformed or contradictory usage, any
HTTP error, a transport error, or a reply whose model or provider is not the requested one
settles at the worst case, or at what its readable usage proves when that is more; otherwise the cost is the larger of the reported usage.cost and
tokens x the bound price (reasoning tokens beyond completion_tokens are added).
HARD_CAP_USD and STOP_AT_USD are ceilings no policy or argument can raise. They bound every reservation in ONE
ledger; the recorded spend can still pass them by one call when a reply proves more than its worst case (the
max_tokens/reasoning risk in the README), and then every later reservation is refused. The ledger functions take a path, so they hold for a user only when every real call uses that user's one
ledger: this user's spend_ledger_path(). chat(), reserve() and settle() refuse any other path or a symlink
before anything is created or sent (break test of #187, BT4), so every writer (dispatch.py --real-openrouter,
openrouter_calibrate.py) spends against the same per-user ledger. Readers (spent_micro, read_ledger) accept a path.
Another OS user has their own ledger, and deleting the ledger with its .head resets it; the OpenRouter key's own
limit stays the external backstop.

Per-user state directory: state_dir() is <home>/.local/state/holdshort/grok, where <home> is this user's home from
the password database (pwd), not $HOME or $XDG_STATE_HOME, so a changed environment cannot give the same user a
second ledger. ensure_state_dir() creates it 0700 and refuses it when it is a symlink, not owned by this user or open
to group or others. Ledger files are created 0600 and never opened through a symlink; an existing one open to group
or others is refused. TEST_STATE_ROOT replaces
<home>/.local/state for the offline tests; it is a module attribute set in-process, with no flag or variable for it,
and it only moves the per-user location (the one-ledger check still applies under it).
"""
from __future__ import annotations

import contextlib
import datetime
import functools
import hashlib
import http.client
import json
import math
import os
import re
import socket
import stat
import threading
import time
import urllib.error
import urllib.request
import uuid
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from fractions import Fraction
from pathlib import Path

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
MICRO = 1_000_000
HARD_CAP_USD = 5.00
STOP_AT_USD = 4.50
HARD_CAP_MICRO = 5_000_000
STOP_AT_MICRO = 4_500_000
PRICE_MARGIN = Decimal("1.25")       # worst cases assume prices up to 25% above the bound
PRICE_MAX_AGE_S = 24 * 3600          # a price snapshot older than this cannot bound a call
CHAT_TIMEOUT_S = 300                 # how long chat() waits for a reply (dispatch.py's watchdog must allow more)
PROMPT_OVERHEAD_TOKENS = 2048        # provider-side system prompt and framing (grok-4.7 adds ~1000)
PER_MESSAGE_TOKENS = 32
KEY_ENV = "OPENROUTER_API_KEY"
PROVIDER_ONLY = ["xai"]              # xAI's own endpoints; no fallback to other providers (e.g. Bedrock)
EXPECTED_PROVIDER = "xAI"            # the provider name OpenRouter reports for those endpoints
ROLES = ("system", "user", "assistant")
GENESIS = "0" * 64
SPEND_LEDGER_NAME = "spend.jsonl"     # in state_dir(); with .head and .lock beside it
REQUEST_LOG_NAME = "requests.jsonl"   # the default request log in state_dir()
TEST_STATE_ROOT = None                # tests only (in-process): replaces <home>/.local/state; nothing else should


class BudgetError(Exception):
    pass


class RecheckRefused(BudgetError):
    """Refused before sending because a time-sensitive check failed after chat()'s waits (a gate, the decision, the
    authorization's lifetime) or the call's deadline ran out: nothing sent, the reservation released. Not a budget
    refusal: dispatch reports it as a child refusal (exit 3), as child_verify does (GPT round 15, N6)."""


class LedgerError(BudgetError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: urllib would resend the Authorization header (the key) to the new host, and
    that host's reply would settle the call. The 30x surfaces as an HTTPError instead (settled at the worst case)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_CALL = threading.local()  # .deadline: the _Deadline of the chat() call running in this thread, or None


class _Deadline:
    """One chat() call's overall deadline. Registration and expiry take the same lock, so a socket is either shut down
    by expire() or registered after it and shut down at once; it is never left open past the deadline."""

    def __init__(self, seconds: float, at: float | None = None):
        self.at = time.monotonic() + seconds if at is None else at  # an absolute deadline (GPT round 16, R16-2)
        self.lock = threading.Lock()
        self.sockets = []  # duplicates of each connection's descriptor (see register)
        self.expired = False

    def expire(self):
        with self.lock:
            self.expired = True
            socks = list(self.sockets)
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def register(self, sock) -> bool:
        """Track sock through a duplicate of its descriptor: HTTPSConnection wraps the TCP socket for TLS, which detaches
        the original object (its fileno becomes -1), and shutdown() acts on the connection, not the descriptor, so
        the duplicate still ends a blocked TLS handshake, send or read (GPT review of aa4e45d, F1)."""
        with self.lock:
            if not self.expired and time.monotonic() < self.at:
                self.sockets.append(sock.dup())
                return True
            self.expired = True
        try:
            sock.close()
        except OSError:
            pass
        return False

    def close(self):
        with self.lock:
            self.expired = True  # nothing registers after the call
            socks, self.sockets = self.sockets, []
        for sock in socks:
            try:
                sock.close()
            except OSError:
                pass


def _deadline_connect(create, call: _Deadline, args, kwargs):
    """create(*args, **kwargs) (DNS lookup plus TCP connect) bounded by the call's deadline. It runs in a worker
    thread; when the deadline passes first, the worker is abandoned and a socket it returns later is closed unused,
    so no request is ever sent on it (GPT review of 5184083)."""
    remaining = call.at - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("overall deadline passed before connecting")
    box, lock = {}, threading.Lock()

    def work():
        try:
            sock = create(*args, **kwargs)
        except BaseException as exc:
            with lock:
                box["error"] = exc
            return
        with lock:
            if box.get("abandoned"):
                try:
                    sock.close()
                except OSError:
                    pass
                return
            box["sock"] = sock
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(remaining)
    with lock:
        if "sock" not in box and "error" not in box:
            box["abandoned"] = True
            raise TimeoutError("overall deadline passed while connecting")
    if "error" in box:
        raise box["error"]
    if not call.register(box["sock"]):
        raise TimeoutError("overall deadline passed while connecting")
    return box["sock"]


class _Tracked:
    """A connection that records its socket for chat()'s overall deadline. urllib's timeout applies to each socket
    operation, so a reply dripped a byte at a time never times out; at the deadline chat() shuts these sockets down,
    which ends any blocked read (coordinator's measured H10)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        create = self._create_connection

        def tracked(*ca, **ck):
            call = getattr(_CALL, "deadline", None)
            if call is None:
                return create(*ca, **ck)
            return _deadline_connect(create, call, ca, ck)
        self._create_connection = tracked

    # the timer only interrupts I/O in progress, and its callback can run late: the absolute deadline is also
    # checked after connecting (TCP, and TLS for HTTPS) and before every send (GPT review of 78a99a4, F2)
    def connect(self):
        why = _deadline_problem()
        if why:
            raise TimeoutError(why)
        super().connect()
        why = _deadline_problem()
        if why:
            self.close()
            raise TimeoutError(why)

    def send(self, data):
        why = _deadline_problem()
        if why:
            self.close()
            raise TimeoutError(why)
        return super().send(data)


def _deadline_problem():
    call = getattr(_CALL, "deadline", None)
    if call is not None and (call.expired or time.monotonic() >= call.at):
        return "overall deadline passed before sending"
    return None


class _HTTPConnection(_Tracked, http.client.HTTPConnection):
    pass


class _HTTPSConnection(_Tracked, http.client.HTTPSConnection):
    pass


_TRACKED = {http.client.HTTPConnection: _HTTPConnection, http.client.HTTPSConnection: _HTTPSConnection}


class _TrackedOpen:
    """Swaps in the tracked connection class at do_open; http_open/https_open stay urllib's own."""

    def do_open(self, http_class, req, **kw):
        return super().do_open(_TRACKED.get(http_class, http_class), req, **kw)


class _HTTPHandler(_TrackedOpen, urllib.request.HTTPHandler):
    pass


class _HTTPSHandler(_TrackedOpen, urllib.request.HTTPSHandler):
    pass


def _opener():
    # never via a proxy or a redirect; every connection is tracked for chat()'s overall deadline
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), _HTTPHandler(), _HTTPSHandler())


OPENER_FACTORY = _opener  # tests replace this; nothing else should


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s) -> datetime.datetime | None:
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def has_key() -> bool:
    return bool(os.environ.get(KEY_ENV, "").strip())


def _get_json(path: str, auth: bool, timeout: float = 30):
    headers = {"Authorization": "Bearer " + os.environ[KEY_ENV].strip()} if auth else {}
    req = urllib.request.Request(OPENROUTER_BASE + path, headers=headers)
    with OPENER_FACTORY().open(req, timeout=timeout) as resp:
        return json.loads(resp.read(8 * 1024 * 1024))


def key_status() -> dict:
    """Limit and usage numbers of the key (GET /key). Nothing else is returned."""
    d = _get_json("/key", auth=True).get("data", {})
    return {k: d.get(k) for k in ("limit", "limit_remaining", "usage", "usage_daily", "usage_weekly", "usage_monthly", "limit_reset")}


def _usd(pricing: dict, key: str) -> float:
    """One OpenRouter price field as a finite non-negative float; a missing field is 0 (ValueError otherwise)."""
    v = pricing.get(key) if isinstance(pricing, dict) else None
    if v is None:
        return 0.0
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ValueError(f"price {key} {v!r} is not a number")
    f = float(v)
    if not math.isfinite(f) or f < 0:
        raise ValueError(f"price {key} {v!r} is not a finite non-negative price")
    return f


def _bound_rates(pricing: dict) -> tuple[list[float], list[float], list[float]]:
    """(input, output, per-request) USD prices of one pricing object, every tier and dimension a text call can incur.

    Input: prompt, input_cache_read and input_cache_write (a cached token can be billed at either cache rate, which
    may exceed the prompt rate; GPT review of e761da9). Output: completion and internal_reasoning. Per request: request (a fixed charge per call; GPT review of de8987a). Text-only calls send no
    image and use no web search, so those dimensions cannot be charged (validate_messages refuses non-text content)."""
    ins = [_usd(pricing, "prompt"), _usd(pricing, "input_cache_read"), _usd(pricing, "input_cache_write")]
    outs = [_usd(pricing, "completion"), _usd(pricing, "internal_reasoning")]
    reqs = [_usd(pricing, "request")]
    oi, oo, orq = _override_rates(pricing)
    return ins + oi, outs + oo, reqs + orq


def _override_rates(pricing: dict) -> tuple[list[float], list[float], list[float]]:
    """Every conditional tier's per-token prompt and completion price and per-request price (GPT review F1).

    OpenRouter can charge a dearer tier above a prompt-token threshold or at certain UTC times. The bound takes the
    dearest tier whatever its condition, so the reservation covers it. An override that cannot be read fails closed."""
    ov = pricing.get("overrides") if isinstance(pricing, dict) else None
    if ov is None or ov == [] or ov == {}:
        return [], [], []
    ins, outs, reqs = [], [], []
    for o in (ov if isinstance(ov, list) else [ov]):
        found = False
        for key, acc in (("prompt", ins), ("input_cache_read", ins), ("input_cache_write", ins), ("completion", outs),
                         ("internal_reasoning", outs), ("request", reqs)):
            if isinstance(o, dict) and key in o:
                v = float(o[key])
                if not math.isfinite(v) or v < 0:
                    raise ValueError(f"price override {key} {o[key]!r} is not a finite non-negative price")
                acc.append(v)
                found = True
        if not found:
            raise ValueError("a price override names no price this bound reads; the bound cannot be established")
    return ins, outs, reqs


def _ceil6(x: float) -> float:
    """x rounded UP to 6 decimals: the bound is never below the listed price (break test of 4addb7d)."""
    return float(Decimal(repr(x)).quantize(Decimal("0.000001"), rounding=ROUND_CEILING))


def live_prices(model_ids: list[str]) -> dict:
    """Per-model USD per MTok from GET /models (no key), plus the highest xAI-endpoint price as the bound."""
    out = {"source": OPENROUTER_BASE + "/models and /models/<id>/endpoints", "fetched-at": now_iso()}
    models = {m["id"]: m for m in _get_json("/models", auth=False)["data"]}
    for mid in model_ids:
        m = models.get(mid)
        if m is None:
            raise ValueError(f"model {mid} not listed by OpenRouter")
        p = m["pricing"]
        listed_in, listed_out = float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6
        all_in, all_out, all_req = _bound_rates(p)
        eps = _get_json(f"/models/{mid}/endpoints", auth=False)["data"]["endpoints"]
        xai = [e for e in eps if str(e.get("tag", "")).split("/")[0] in PROVIDER_ONLY]
        if not xai:
            raise ValueError(f"model {mid} has no xAI endpoint")
        for e in xai:
            ei, eo, er = _bound_rates(e["pricing"])
            all_in, all_out, all_req = all_in + ei, all_out + eo, all_req + er
        max_in = max([float(e["pricing"]["prompt"]) for e in xai] + all_in) * 1e6
        max_out = max([float(e["pricing"]["completion"]) for e in xai] + all_out) * 1e6
        out[mid] = {
            "input-per-mtok": _ceil6(max(listed_in, max_in)),
            "output-per-mtok": _ceil6(max(listed_out, max_out)),
            "request-usd": max(all_req),
            "listed-input-per-mtok": round(listed_in, 6),
            "listed-output-per-mtok": round(listed_out, 6),
            "xai-endpoints": sorted(str(e.get("tag")) for e in xai),
            "long-context-override": p.get("overrides"),   # already in the bound above (dearest tier)
        }
    return out


# ---- prices and money -------------------------------------------------------------------------

def _rate(price: dict, key: str) -> Decimal:
    v = price.get(key) if isinstance(price, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise BudgetError(f"price {key} unknown or not positive")
    return Decimal(str(v))


def snapshot_problem(prices: dict, model: str, now: datetime.datetime | None = None):
    """Why a policy price snapshot cannot bound a call now, or None."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if not isinstance(prices, dict):
        return "no price snapshot"
    t = parse_utc(prices.get("fetched-at"))
    if t is None:
        return "price freshness cannot be established (fetched-at missing or unparseable)"
    if t > now + datetime.timedelta(minutes=5):
        return "price freshness cannot be established (fetched-at is in the future)"
    if (now - t).total_seconds() > PRICE_MAX_AGE_S:
        return f"price snapshot older than {PRICE_MAX_AGE_S // 3600} h (fetched-at {prices['fetched-at']})"
    try:
        _rate(prices.get(model), "input-per-mtok"), _rate(prices.get(model), "output-per-mtok")
        _request_micro(prices.get(model))
    except BudgetError as exc:
        return f"{model}: {exc}"
    return None


def live_price_problem(model: str, snapshot_price: dict):
    """Fetch the live bound price; refuse when it cannot be fetched or exceeds the snapshot."""
    try:
        live = live_prices([model])[model]
    except Exception as exc:  # any failure: freshness cannot be established
        return f"price freshness cannot be established: live price fetch failed ({type(exc).__name__})"
    for k in ("input-per-mtok", "output-per-mtok"):
        try:
            if _rate(live, k) > _rate(snapshot_price, k):
                return f"live {k} {live[k]} exceeds the policy snapshot {snapshot_price[k]} (price changed; regenerate the policy)"
        except BudgetError as exc:
            return f"live price unusable: {exc}"
    try:
        if _request_micro(live) > _request_micro(snapshot_price):
            return (f"live request-usd {live.get('request-usd')} exceeds the policy snapshot "
                    f"{snapshot_price.get('request-usd', 0)} (price changed; regenerate the policy)")
    except BudgetError as exc:
        return f"live price unusable: {exc}"
    return None


def _ceil(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_CEILING))


def _request_micro(price: dict) -> Fraction:
    """The fixed per-request charge in microdollars ("request-usd"; absent means 0, never a bool or a string), exact:
    the fee's own decimal value as a Fraction, scaled in integers. Decimal arithmetic rounds to 28 digits, so a fee of
    10**28 + 1 lost its low digit (GPT round 23, F3)."""
    v = price.get("request-usd", 0) if isinstance(price, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        raise BudgetError("price request-usd unknown or negative")
    return Fraction(Decimal(str(v))) * MICRO


def worst_case_micro(prompt_est: int, max_tokens: int, price: dict) -> int:
    """The reservation, exactly: every product and sum in Fractions (a Decimal context rounds past 28 digits, GPT
    round 23, F3), rounded up once at the end."""
    return math.ceil((prompt_est * Fraction(_rate(price, "input-per-mtok"))
                      + max_tokens * Fraction(_rate(price, "output-per-mtok")) + _request_micro(price))
                     * Fraction(PRICE_MARGIN))


def max_tokens_within(budget_micro: int, prompt_est: int, price: dict) -> int:
    """The largest max_tokens whose worst case fits budget_micro, exactly. worst_case_micro(n) is ceil((fixed + n x
    output price) x margin), and budget_micro is an integer, so it fits exactly when (fixed + n x output price) x
    margin <= budget_micro: n = floor((budget / margin - fixed) / output price), with the fixed cost (prompt and
    request fee) subtracted exactly, never rounded up first (GPT round 24, F4: 1,998 where 2,000 fitted)."""
    fixed = prompt_est * Fraction(_rate(price, "input-per-mtok")) + _request_micro(price)
    room = Fraction(budget_micro) / Fraction(PRICE_MARGIN) - fixed
    if room <= 0:
        return 0
    n = math.floor(room / Fraction(_rate(price, "output-per-mtok")))
    while n > 0 and worst_case_micro(prompt_est, n, price) > budget_micro:  # never taken: exact above; a guard only
        n -= 1
    return max(n, 0)


def usd_to_micro(usd) -> int:
    return _ceil(Decimal(str(usd)) * MICRO)


def micro_to_usd(m: int) -> float:
    """Dollars for display; never raises (GPT review of 974a6b3: an amount beyond a float raised OverflowError). Every
    amount the ledger holds is finite here: a reservation is at most the stop, and a settlement is what a bounded
    reply proves (counts up to MAX_TOKEN_COUNT at a price whose worst case fitted the stop). Only a worst case refused
    before it is reserved can be inf, in the refusal's text."""
    try:
        return m / MICRO
    except OverflowError:
        return math.inf


# ---- prompt upper bound -----------------------------------------------------------------------

def validate_messages(body: dict) -> list[dict]:
    msgs = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(msgs, list) or not msgs:
        raise ValueError("messages must be a non-empty list")
    for m in msgs:
        if not isinstance(m, dict) or set(m) != {"role", "content"}:
            raise ValueError("each message must have exactly role and content")
        if m["role"] not in ROLES:
            raise ValueError(f"unsupported role {m['role']!r}")
        if not isinstance(m["content"], str):
            raise ValueError("only plain-text string content is supported (no parts, images or tools)")
    return msgs


def prompt_tokens_estimate(body: dict) -> int:
    """An upper bound: byte-level BPE never needs more than one token per UTF-8 byte, plus framing."""
    msgs = validate_messages(body)
    n = sum(len(m["role"].encode("utf-8")) + len(m["content"].encode("utf-8")) for m in msgs)
    return n + PER_MESSAGE_TOKENS * len(msgs) + PROMPT_OVERHEAD_TOKENS


# ---- per-user state directory -----------------------------------------------------------------

def _home() -> Path:
    try:
        import pwd
        home = pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError) as exc:
        raise LedgerError("the per-user state directory needs this user's home directory from the password "
                          "database, and there is none; real mode fails closed") from exc
    if not home or not os.path.isabs(home):
        raise LedgerError(f"this user's home directory {home!r} is not an absolute path; real mode fails closed")
    return Path(home)


def state_dir() -> Path:
    """Where this user's real-mode ledgers live (computed only; ensure_state_dir() creates and checks it)."""
    base = Path(TEST_STATE_ROOT) if TEST_STATE_ROOT is not None else _home() / ".local" / "state"
    return base / "holdshort" / "grok"


def spend_ledger_path() -> Path:
    return state_dir() / SPEND_LEDGER_NAME


def _own_dir_problem(d: Path, private: bool):
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode):
        return f"{d} is a symlink"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return f"{d} is not a directory owned by this user"
    if private and stat.S_IMODE(st.st_mode) & 0o077:
        return f"{d} is not private (mode {stat.S_IMODE(st.st_mode):o}; chmod 700 it)"
    if stat.S_IMODE(st.st_mode) & 0o022:
        # another user who can write here can rename the ledger directory away and reset the recorded spend
        return f"{d} is writable by group or others (mode {stat.S_IMODE(st.st_mode):o}; chmod go-w it)"
    return None


def _fsync_dir(path: Path) -> None:
    """Flush a directory, so the names created or replaced in it survive a lost machine (POSIX; Windows opens no
    directory for reading, and its rename is not flushed this way)."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdirs_private(path: Path) -> None:
    """mkdir -p, each directory it creates 0700 whatever the umask: a 002 umask would otherwise make a fresh state root
    group-writable and the ancestor check would then refuse it on every run (break test of 5f57d23, H7)."""
    missing = []
    while not os.path.lexists(path):
        missing.append(path)
        path = path.parent
    for p in reversed(missing):
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            continue
        os.chmod(p, 0o700)
        _fsync_dir(p.parent)  # the new name, durable in its parent (F3)


def ensure_state_dir() -> Path:
    """Create state_dir() (0700) if needed and check it: a real directory, owned by this user, private."""
    d = state_dir()
    try:
        _mkdirs_private(d.parent.parent)
        # whoever can write to a directory can rename what is in it: every directory the ledger hangs from must be
        # this user's and not writable by group or others, or another user could move holdshort/ away and start a
        # fresh ledger (GPT review of da52177, F1). The state root (~/.local/state) and ~/.local are checked without
        # following a symlink; the home directory itself is checked through it (a symlinked home is common).
        ancestors = [d.parent.parent] if TEST_STATE_ROOT is not None else [d.parent.parent.parent, d.parent.parent]
        if TEST_STATE_ROOT is None:
            st = os.stat(d.parent.parent.parent.parent)
            if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o022:
                raise LedgerError(f"home directory {d.parent.parent.parent.parent} is not this user's or is writable by "
                                  "group or others; real mode fails closed")
        for p in ancestors:
            prob = _own_dir_problem(p, False)
            if prob:
                raise LedgerError(f"per-user state directory unusable: {prob}; real mode fails closed")
        for p, private in ((d.parent, False), (d, True)):
            try:
                os.mkdir(p, 0o700)
                os.chmod(p, 0o700)
                _fsync_dir(p.parent)  # the new name, durable in its parent (F3)
            except FileExistsError:
                pass
            prob = _own_dir_problem(p, private)
            if prob:
                raise LedgerError(f"per-user state directory unusable: {prob}; real mode fails closed")
    except OSError as exc:
        raise LedgerError(_diag(f"per-user state directory {d} unusable: {exc}; real mode fails closed")) from exc
    return d


def ensure_parent(path: Path) -> None:
    """Create the directory a ledger or log file lives in. This user's state directory is made only by
    ensure_state_dir() (0700, owner and symlink checks), whichever ledger code runs first; any other
    directory (a test's or an explicit path) is created 0700 too."""
    if os.path.abspath(path.parent) == os.path.abspath(state_dir()):
        ensure_state_dir()
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)


def own_file_problem(path: Path):
    """Why an existing per-user ledger file is unusable (a symlink, not a regular file, another owner, or readable or
    writable by group or others: GPT review F4), or None."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return f"{path} is a symlink; real mode never uses a ledger through a symlink"
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return f"{path} is not a regular file owned by this user"
    if stat.S_IMODE(st.st_mode) & 0o077:
        return (f"{path} is mode {stat.S_IMODE(st.st_mode):04o}; a ledger or log file must be 0600 "
                "(chmod 600 it, or remove it if it is not the real ledger)")
    return None


def fixed_path_problem(given, canonical: Path, what: str):
    """None when `given` is None or names the canonical file itself (not through a symlink), else why not."""
    if given is None:
        return None
    given = Path(given)
    if given.is_symlink():
        return f"{what} {given} is a symlink; real mode never uses a ledger through a symlink"
    if os.path.realpath(given) != os.path.realpath(canonical):
        return (f"real mode keeps one {what} per user, at {canonical}; {given} is another file "
                "(pass that path or leave the option out)")
    return None


def spend_ledger_problem(given=None):
    """(path, None) with this user's one spend ledger (given must be it, or None), else (None, reason).

    A given path is compared before anything is created, so refusing another path never touches the state."""
    try:
        led = spend_ledger_path()
        prob = fixed_path_problem(given, led, "spend ledger")
        if prob:
            return None, prob
        ensure_state_dir()
    except LedgerError as exc:
        return None, str(exc)
    for f in (led, _head_path(led), led.with_name(led.name + ".lock")):
        prob = prob or own_file_problem(f)
    return (None, prob) if prob else (led, None)


def _require_user_ledger(ledger: Path) -> None:
    """Every write goes to this user's one spend ledger (break test BT4): another path or a symlink is refused
    before anything is created or sent. TEST_STATE_ROOT moves where that ledger is; it never lifts the check."""
    _, prob = spend_ledger_problem(ledger)
    if prob:
        raise LedgerError(prob)


def _read_nofollow(path: Path) -> str | None:
    """The file's text, None when it does not exist; never through a symlink (LedgerError)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LedgerError(_diag(f"{path} cannot be opened without following a symlink ({exc.strerror})")) from exc
    with os.fdopen(fd, "rb") as fh:
        data = fh.read()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise LedgerError(f"{path} is not UTF-8 text; real mode fails closed") from exc


# ---- hash-chained ledger ----------------------------------------------------------------------

def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _head_path(ledger: Path) -> Path:
    return ledger.with_name(ledger.name + ".head")


LOCK_ATTEMPTS = 8  # the lock file replaced between its open and its flock: taken again on the file its name now names


def _lock_file_problem(st, path: Path):
    """Why the spend ledger's lock file is not trusted, or None: a regular file of this user that group and others
    cannot write (#185's _ledger_file_problem, for the replay ledgers)."""
    if not stat.S_ISREG(st.st_mode):
        return f"spend ledger lock {path} is not a regular file"
    if (hasattr(os, "getuid") and st.st_uid != os.getuid()) or st.st_mode & 0o022:
        return (f"spend ledger lock {path} is not this user's own file, or group or others can write it (owner uid "
                f"{st.st_uid}, mode {stat.S_IMODE(st.st_mode):o})")
    return None


def _lock_fd(path: Path, fcntl, deadline_at):
    """The lock file's descriptor, locked: opened without following a link or blocking (a FIFO), checked before any
    flock, and after the flock still the file the name names (else taken again), as #185's _flocked does for the
    replay ledgers (GPT round 14 on #185 at 2a5f51f, F1, in real mode)."""
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for _ in range(LOCK_ATTEMPTS):
        try:
            fd = os.open(path, flags, 0o600)
        except OSError as exc:
            raise LedgerError(_diag(f"spend ledger lock {path} cannot be opened ({exc.strerror or exc}): a link, a "
                                    "directory or an unreadable file; real mode fails closed")) from exc
        try:
            prob = _lock_file_problem(os.fstat(fd), path)
            if prob:
                raise LedgerError(_diag(f"{prob}; real mode fails closed"))
            if deadline_at is None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                if time.monotonic() >= deadline_at:  # a free lock past the deadline is not taken either (GPT round 16)
                    raise RecheckRefused("the call's deadline had passed before the spend ledger was locked; nothing "
                                         "reserved or sent")
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline_at:
                            raise RecheckRefused("the spend ledger stayed locked past the call's deadline; nothing "
                                                 "reserved or sent") from None
                        time.sleep(0.02)
            st = os.fstat(fd)
            try:
                now = os.stat(path, follow_symlinks=False)
            except FileNotFoundError:
                now = None
            if now is not None and (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino):
                return fd
        except BaseException:
            os.close(fd)  # closing drops any flock taken on it
            raise
        os.close(fd)
    raise LedgerError(_diag(f"spend ledger lock {path} kept being replaced while it was locked ({LOCK_ATTEMPTS} "
                            "attempts); real mode fails closed"))


@contextlib.contextmanager
def locked(ledger: Path, deadline_at: float | None = None):
    """The ledger's exclusive lock. With deadline_at (time.monotonic()), the wait for it ends there: a call never waits
    for the lock past its deadline (GPT round 15, N2); it raises RecheckRefused (nothing reserved or sent)."""
    try:
        import fcntl
    except ImportError as exc:
        raise LedgerError("cross-process locking (fcntl.flock) is unavailable; real mode fails closed") from exc
    ensure_parent(ledger)
    fd = _lock_fd(ledger.with_name(ledger.name + ".lock"), fcntl, deadline_at)
    try:
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _micro(v, *, positive: bool = False) -> bool:
    """A microdollar amount: an exact int (never a bool), non-negative (positive for a reservation). Review 5 N-03."""
    return type(v) is int and (v > 0 if positive else v >= 0)


def _verify(ledger: Path) -> list[dict]:
    head = _head_path(ledger)
    text = _read_nofollow(ledger)
    if text is None:
        if os.path.lexists(head):
            raise LedgerError(f"spend ledger {ledger} is missing but its head exists (deleted?)")
        return []
    entries, prev = [], GENESIS
    lines = text.split("\n")  # only "\n" ends an entry: str.splitlines() also splits on U+0085/U+2028/U+2029,
    if lines and lines[-1] == "":  # which json.dumps(ensure_ascii=False) writes raw (break test of bfc09fa, H2)
        lines.pop()
    for i, line in enumerate(lines):
        try:
            e = json.loads(line)
            if not isinstance(e, dict):
                raise LedgerError(f"spend ledger line {i + 1} is not a JSON object")
            body = {k: v for k, v in e.items() if k != "hash"}
            digest = hashlib.sha256(_canon(body)).hexdigest()
        except (ValueError, RecursionError, TypeError) as exc:  # every reader fails closed as a LedgerError
            raise LedgerError(f"spend ledger line {i + 1} is not readable JSON") from exc
        if e.get("seq") != i or e.get("prev") != prev or e.get("hash") != digest:
            raise LedgerError(f"spend ledger chain broken at line {i + 1} (edited, reordered or inserted)")
        prev = e["hash"]
        entries.append(e)
    try:
        raw = _read_nofollow(head)  # a symlinked head raises LedgerError: fail closed
        if raw is None:
            raise ValueError("missing")
        h = json.loads(raw)
        if not isinstance(h, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        if not entries:
            return entries
        raise LedgerError("spend ledger head missing or unreadable") from exc
    if h.get("seq") != len(entries) - 1 or h.get("hash") != (entries[-1]["hash"] if entries else GENESIS):
        raise LedgerError("spend ledger does not match its head (truncated or rolled back)")
    reserved, settled = set(), set()
    for e in entries:
        if not isinstance(e.get("call-id"), str):  # an unhashable call-id must not escape as a TypeError (bt 5f57d23 H11)
            raise LedgerError("spend ledger entry without a string call-id")
        if e.get("entry") == "reserve":
            if not _micro(e.get("worst-case-micro"), positive=True) or e.get("call-id") in reserved:
                raise LedgerError("malformed reservation in the spend ledger")
            reserved.add(e["call-id"])
        elif e.get("entry") == "settle":
            if e.get("call-id") not in reserved or e["call-id"] in settled or not _micro(e.get("cost-micro")):
                raise LedgerError("settlement without a reservation, settled twice, or malformed")
            settled.add(e["call-id"])
        else:
            raise LedgerError("unknown spend ledger entry")
    return entries


def _append(ledger: Path, entries: list[dict], entry: dict) -> dict:
    entry = dict(entry, seq=len(entries), prev=entries[-1]["hash"] if entries else GENESIS)
    entry["hash"] = hashlib.sha256(_canon(entry)).hexdigest()
    fd = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    head = _head_path(ledger)
    tmp = head.with_name(head.name + f".tmp-{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": entry["seq"], "hash": entry["hash"]}))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, head)
        # the ledger's and its head's names, made durable with their directory: a crash must not lose a reservation
        # for a paid call (GPT round 12 on #185 at bd4bff0, F3, in real mode)
        _fsync_dir(ledger.parent)
    except BaseException:
        try:  # no stray temp file; the ledger line is written but the head is not, so every reader now fails closed
            os.unlink(tmp)
        except OSError:
            pass
        raise
    entries.append(entry)
    return entry


def _spent(entries: list[dict]) -> int:
    worst = {e["call-id"]: e["worst-case-micro"] for e in entries if e["entry"] == "reserve"}
    cost = {e["call-id"]: e["cost-micro"] for e in entries if e["entry"] == "settle"}
    return sum(cost.get(k, w) for k, w in worst.items())


def read_ledger(ledger: Path) -> list[dict]:
    with locked(ledger):
        return _verify(ledger)


def spent_micro(ledger: Path) -> int:
    with locked(ledger):
        return _spent(_verify(ledger))


def spent_usd(ledger: Path) -> float:
    return micro_to_usd(spent_micro(ledger))


def _stop_micro(stop_at_usd) -> int:
    # a limit rounds down (charges and reservations round up): a stop-at of $0.0000001 allows nothing (GPT on aa4e45d F5)
    stop = int((Decimal(str(stop_at_usd)) * MICRO).to_integral_value(rounding=ROUND_FLOOR))
    return min(stop, STOP_AT_MICRO, HARD_CAP_MICRO)


def _limit_micro(usd) -> int | None:
    """A limit of the policy's in microdollars, rounded down, or None when it is no finite amount."""
    try:
        if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0:
            return None
    except OverflowError:  # an integer too large for a float
        return None
    return int((Decimal(str(usd)) * MICRO).to_integral_value(rounding=ROUND_FLOOR))


def policy_problem(entries: list[dict], worst_micro: int, label: str, policy: dict):
    """Why this call would pass a limit of the policy's allowances, or None. Nothing counted them: with calls-limit 1 and a
    per-task cap of $0.10, four dispatches of one task were all sent, for $0.28 (review of 2026-12-24, A2). A call without a
    settlement counts at its reservation, one that was released unsent not at all.
    - cash-cap-per-task-usd: every dispatch of this task in the ledger, however old. A new policy gives a task no new cap
      (GPT on c30ac860, 1).
    - calls-used and cash-remaining-usd are the policy's numbers of the moment it was made (its generated-at). Added to them:
      the dispatches, and the money of every entry, reserved since then; and of a call reserved before and settled since, what
      it cost above its reservation, which is all that the policy's number held of it (GPT on c30ac860, 2). An entry of that
      very second counts as since. A policy without generated-at counts the whole ledger."""
    al = policy.get("allowances")
    al = al if isinstance(al, dict) else {}
    used, limit = al.get("calls-used"), al.get("calls-limit")
    cap, left = _limit_micro(al.get("cash-cap-per-task-usd")), _limit_micro(al.get("cash-remaining-usd"))
    if type(used) is not int or type(limit) is not int or used < 0 or cap is None or left is None:
        return "the policy's allowances (calls-used, calls-limit, cash-cap-per-task-usd, cash-remaining-usd) are not usable"
    since = None
    if "generated-at" in policy:
        since = parse_utc(policy["generated-at"])
        if since is None or since > datetime.datetime.now(datetime.timezone.utc):
            return ("the policy's generated-at is not a time in the past of the form 2026-12-24T21:57:12Z, so what was spent since "
                    "then is unknown")

    def before(e) -> bool:
        at = parse_utc(e.get("ts"))
        return since is not None and at is not None and at < since
    end = {e["call-id"]: e for e in entries if e["entry"] == "settle"}
    calls = task = total = 0
    for e in entries:
        if e["entry"] != "reserve":
            continue
        done, held = end.get(e["call-id"]), e["worst-case-micro"]
        micro = held if done is None else done["cost-micro"]
        old = before(e)
        total += micro if not old else max(0, micro - held) if done is not None and not before(done) else 0
        if e.get("kind") == "dispatch" and not (micro == 0 and str(done.get("cost-source")).startswith("not sent (")):
            calls += not old
            task += micro if e.get("label") == label else 0
    if used + calls + 1 > limit:
        return f"call slots exhausted: {used} used by the policy + {calls} in the spend ledger since it was made + 1 > {limit}"
    if task + worst_micro > cap:
        return (f"task {label}: worst case ${micro_to_usd(worst_micro):.6f} + ${micro_to_usd(task):.6f} spent or reserved for it "
                f"so far > per-task cap ${micro_to_usd(cap):.6f} (a new policy does not start it again; to spend more on this task, "
                "raise cash-cap-per-task-usd)")
    if total + worst_micro > left:
        return (f"worst case ${micro_to_usd(worst_micro):.6f} + ${micro_to_usd(total):.6f} spent or reserved since the policy was "
                f"made > remaining allowance ${micro_to_usd(left):.6f}")
    return None


def budget_problem(ledger: Path, worst_micro: int, stop_at_usd: float = STOP_AT_USD):
    """A preview only; reserve() is the atomic check."""
    stop, spent = _stop_micro(stop_at_usd), spent_micro(ledger)
    if spent + worst_micro > stop:
        return (f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > stop-at "
                f"${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
    return None


def reserve(ledger: Path, worst_micro: int, stop_at_usd: float, meta: dict, deadline_at: float | None = None,
            policy: dict | None = None) -> str:
    """Atomically check the budget, and with a policy its allowances (policy_problem, for meta's label), and append a
    reservation. Raises BudgetError / LedgerError (RecheckRefused when the lock is not free before deadline_at)."""
    if not _micro(worst_micro, positive=True):
        raise BudgetError("worst case must be a positive integer of microdollars")
    _require_user_ledger(ledger)
    with locked(ledger, deadline_at):
        entries = _verify(ledger)
        stop, spent = _stop_micro(stop_at_usd), _spent(entries)
        if spent + worst_micro > stop:
            raise BudgetError(f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > "
                              f"stop-at ${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
        prob = None if policy is None else policy_problem(entries, worst_micro, meta["label"], policy)
        if prob:
            raise BudgetError(prob)
        call_id = uuid.uuid4().hex
        _append(ledger, entries, {**meta, "entry": "reserve", "call-id": call_id, "ts": now_iso(),
                                  "worst-case-micro": worst_micro, "spent-before-micro": spent})
        return call_id


def settle(ledger: Path, call_id: str, cost_micro: int, meta: dict, deadline_at: float | None = None) -> dict:
    if not _micro(cost_micro):
        # a negative or non-integer settlement would lower the recorded spend and let later calls reserve more
        raise LedgerError("settlement cost must be a non-negative integer of microdollars (never a bool or float)")
    _require_user_ledger(ledger)
    with locked(ledger, deadline_at):
        entries = _verify(ledger)
        return _append(ledger, entries, {**meta, "entry": "settle", "call-id": call_id, "ts": now_iso(),
                                         "cost-micro": cost_micro})


MAX_TOKEN_COUNT = 10 ** 12   # a usage count above this is not a measurement; it proves nothing
MAX_COST_USD = 10 ** 6       # a usage.cost above this is not a measurement either


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_TOKEN_COUNT else None


def _reported_micro(rep):
    """usage.cost as microdollars, or None when it is not a finite, non-negative, plausible number."""
    if isinstance(rep, bool) or not isinstance(rep, (int, float)):
        return None
    try:
        f = float(rep)
    except OverflowError:
        return None
    if not math.isfinite(f) or f < 0 or f > MAX_COST_USD:
        return None
    return usd_to_micro(rep)


def _priced_micro(prompt_tokens: int, output_tokens: int, price: dict) -> int:
    """prompt_tokens x input price + output_tokens x output price + the per-request charge, in microdollars, rounded
    up: computed exactly in integers from each Decimal's integer ratio. GPT review of 974a6b3: the Decimal product
    overflowed for an absurd count; and in the default 28-digit context a Decimal sum can round down past a whole
    microdollar (10**12 tokens at $1/MTok plus 1 token at $1e-16/MTok gave 10**12, not 10**12 + 1)."""
    (a, b), (c, d), (e, f) = (_rate(price, "input-per-mtok").as_integer_ratio(),
                              _rate(price, "output-per-mtok").as_integer_ratio(), _request_micro(price).as_integer_ratio())
    return -(-(prompt_tokens * a * d * f + output_tokens * c * b * f + e * b * d) // (b * d * f))


def _proven_cost(parsed: dict, price: dict):
    """(cost_micro or None, source, complete): what the reply's usage proves.

    Each readable proof counts on its own: a valid usage.cost proves a cost even when the token counts are missing,
    and valid token counts prove one even when usage.cost is unreadable (break test of 4addb7d, H1/H2). complete is
    False when any field present was unreadable; settlement then never goes below the worst case."""
    usage = parsed.get("usage")
    if not isinstance(usage, dict):
        return None, "usage missing", False
    pt, ct = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
    details = usage.get("completion_tokens_details")
    raw_rt = details.get("reasoning_tokens") if isinstance(details, dict) else None
    rt = _count(raw_rt)
    # a details block or reasoning count that is present but unreadable makes the usage incomplete (break test, H4)
    details_bad = (details is not None and not isinstance(details, dict)) or (raw_rt is not None and rt is None)
    rep = usage.get("cost")
    reported = _reported_micro(rep) if rep is not None else None
    cost_bad = rep is not None and reported is None
    computed = None
    if pt is not None and ct is not None:
        # reasoning is counted inside completion_tokens only when a total_tokens of exactly prompt + completion proves
        # that convention; otherwise (no total, or a total that includes reasoning) it is counted on top, an upper
        # bound under either convention, even when a lower usage.cost is reported (break test of 5f57d23 H5; GPT
        # review of aa4e45d F3)
        inclusive = usage.get("total_tokens") is not None and _count(usage.get("total_tokens")) == pt + ct
        if rt is not None and (rt > ct or not inclusive):
            out_tokens = ct + rt
        else:
            out_tokens = ct
        computed = _priced_micro(pt, out_tokens, price)
        # a total_tokens that matches neither convention contradicts the counts: usage incomplete (H6)
        raw_total = usage.get("total_tokens")
        if raw_total is not None and _count(raw_total) not in (pt + ct, pt + ct + (rt or 0)):
            details_bad = True
    elif pt is not None or ct is not None or rt is not None:
        # one count unreadable or missing: every count that is readable still proves its own part (prompt alone,
        # completion plus reasoning, or reasoning alone). The usage stays incomplete, so settlement is the larger of
        # this and the worst case (GPT review round 14, F1)
        out_tokens = (ct or 0) + (rt or 0)
        computed = _priced_micro(pt or 0, out_tokens, price)
    if computed is None and reported is None:
        why = "usage.cost invalid" if cost_bad else "usage token counts missing or invalid"
        return None, why, False
    complete = pt is not None and ct is not None and not cost_bad and not details_bad
    if reported is None:
        src = "tokens x bound price (no usage.cost)" if not cost_bad else "tokens x bound price (usage.cost invalid)"
        return computed, src, complete
    if computed is None:
        return reported, "usage.cost (token counts missing or invalid)", False
    if pt is None or ct is None:
        return max(reported, computed), "usage.cost or the readable token counts, whichever is higher", False
    if reported >= computed:
        return reported, "usage.cost", complete
    return computed, "tokens x bound price (usage.cost was lower)", complete


PROVIDER_ERROR_FINISH = "error"  # OpenRouter's normalised finish_reason for a provider failure


def choice_error(reply) -> bool:
    """True when any choice of the reply carries an "error" that is not null, even an empty one, or finishes with
    finish_reason "error" (OpenRouter's normalised value for a provider failure, with or without an error object;
    #188 on 2bae03c), or its message carries an "error" or a role other than "assistant" (_message_problem). OpenRouter reports a provider failure inside a 200 reply this way, next to partial content (the
    coordinator on 5ae13ae). Other finishes that are not "stop" ("length", "content_filter") are not provider errors:
    never a success, but settled by their usage."""
    choices = reply.get("choices") if isinstance(reply, dict) else None
    return isinstance(choices, list) and any(
        isinstance(c, dict) and (c.get("error") is not None or c.get("finish_reason") == PROVIDER_ERROR_FINISH
                                 or _message_problem(c.get("message")))
        for c in choices)


def _message_problem(message) -> bool:
    """A choice's message that carries an "error" (even empty), or names a role other than "assistant": a provider
    error as well (GPT round 12 on #185 at bd4bff0, F1, in real mode). A message without a role is not refused."""
    return isinstance(message, dict) and ("error" in message
                                          or ("role" in message and message["role"] != "assistant"))


def provider_error(reply) -> bool:
    """True when the reply carries an error object at the top level or on a choice, even an empty one. The one
    predicate for "this reply failed": settlement() books such a reply at no less than the worst case, and
    dispatch.py's reply_error() is this function, so the two can never disagree (GPT round 24, F1)."""
    return (isinstance(reply, dict) and reply.get("error") is not None) or choice_error(reply)


def settlement(status, parsed, price: dict, worst_micro: int, max_tokens: int, identity_ok: bool):
    """(cost_micro, source): never below what the reply proves was used; unknown => worst case.

    A reply from another model or provider, one whose usage is only partly readable, or one that carries a provider
    error (provider_error(): at the top level or on a choice, GPT round 24, F1) is never booked below the worst case,
    nor below what its readable usage proves (break tests of e761da9 via #191 and of 4addb7d)."""
    if status != 200 or not isinstance(parsed, dict):
        # urllib passes every 2xx: a 2xx other than 200 is never a success, but the usage it carries still proves
        # cost, so it settles at max(worst case, that proof) (break test of 9a2da56, H2)
        proven = _proven_cost(parsed, price)[0] if isinstance(parsed, dict) else None
        if proven is not None and proven > worst_micro:
            return proven, f"HTTP {status}: its readable usage proves more than the worst case"
        return worst_micro, f"HTTP {status} or unreadable reply: kept at worst case"
    proven, why, complete = _proven_cost(parsed, price)
    failed = provider_error(parsed)
    if identity_ok and complete and not failed:
        return proven, why
    label = ("model or provider is not the requested one" if not identity_ok
             else "the reply carries a provider error" if failed else why)
    if proven is not None and proven > worst_micro:
        return proven, f"{label}: {why}, above the worst case"
    return worst_micro, f"{label}: kept at worst case"


def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = CHAT_TIMEOUT_S, expected_provider: str = EXPECTED_PROVIDER,
         deadline_at: float | None = None, recheck=None, policy: dict | None = None) -> dict:
    """One real POST /chat/completions with an atomic reservation, settlement and a redacted request log.

    body must carry model, plain-text messages and max_tokens. Raises BudgetError (or LedgerError)
    before sending when the worst case would pass stop_at or an allowance of policy (policy_problem, with label as the
    task), or the ledger is not intact.
    """
    # one absolute deadline (time.monotonic()) for everything from here: the log open, the spend-ledger lock wait,
    # the reservation and the network call. A caller that started earlier (dispatch's child) passes its own start's
    # deadline, so preparation time counts too and the paid call can never outlast the watchdog (GPT round 14, F2)
    if deadline_at is None:
        deadline_at = time.monotonic() + timeout
    if time.monotonic() >= deadline_at:  # a deadline refusal before anything else is looked at (GPT round 17, R17-8)
        raise RecheckRefused("the call's deadline had passed before preparing; nothing reserved or sent")
    if not has_key():
        raise BudgetError(f"{KEY_ENV} is not set")
    body = dict(body)
    if not isinstance(body.get("model"), str) or ":" in body["model"]:
        # a variant suffix (":online" turns on web search; others change routing or pricing) is outside the reservation
        raise BudgetError(f"model {body.get('model')!r} is a variant (':' suffix) or not a string; only a plain model "
                          "slug is sent")
    body["usage"] = {"include": True}
    body["provider"] = {"only": PROVIDER_ONLY, "allow_fallbacks": False}
    # an account or organization can enable web search by default for every request; it would add a search charge
    # the reservation does not cover, so every request turns it off (GPT review of 78a99a4, F1). An admin's
    # "Prevent overrides" setting would defeat this; the README says so.
    body["plugins"] = [{"id": "web", "enabled": False}]
    mt = body.get("max_tokens")
    if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
        raise BudgetError("max_tokens must be a positive integer")
    try:
        est = prompt_tokens_estimate(body)
    except ValueError as exc:
        raise BudgetError(_diag(f"unsupported request: {exc}")) from exc
    worst = worst_case_micro(est, mt, price)
    if time.monotonic() >= deadline_at:  # and again before the log or the budget is looked at (R16-2)
        raise RecheckRefused("the call's deadline had passed before preparing; nothing reserved or sent")
    _require_user_ledger(ledger)   # before the request log is opened: a refused ledger creates nothing (BT4)
    protected = ledger_files(ledger)
    # the log is opened and checked before anything is reserved, and both log lines go to this one checked
    # descriptor: a log that cannot be opened refuses with nothing held, and a path swapped or a directory loosened
    # during the call cannot fail the second line (break test of 5f57d23, H1/H2)
    try:
        prob = same_file_problem(request_log, protected)
        if prob:
            raise LedgerError(prob)
        log_fd = _open_log(request_log, protected)
    except OSError as exc:
        raise BudgetError(_diag(f"request log {request_log} unusable ({_exc_text(exc)}); nothing sent")) from exc
    try:
        return _chat_logged(body, price, ledger, log_fd, kind, label, stop_at, timeout, expected_provider, est, mt, worst,
                            deadline_at, recheck, policy)
    finally:
        try:  # a close error never replaces the result or the primary exception (GPT review of 78a99a4, F3)
            os.close(log_fd)
        except OSError:
            pass


CLEANUP_MARGIN_S = 15.0  # how long past the call's deadline a release may wait for the ledger: inside the 30 s margin
                         # between CHAT_TIMEOUT_S and the dispatch watchdog (GPT round 16, R16-1)


def _release(ledger, call_id, kind, label, why, deadline_at: float, worst: int) -> str:
    """Nothing was sent: settle the reservation at 0, waiting for the ledger at most CLEANUP_MARGIN_S past the call's
    deadline. Returns "" when released; otherwise what stays charged, for the refusal to report (fail closed: the
    reservation keeps counting at its worst case, and the refusal names it)."""
    try:
        # an absolute ceiling: a release that starts late gets no fresh margin; past it, the refusal says what stays
        # charged at once (GPT round 17, R17-5)
        settle(ledger, call_id, 0, {"kind": kind, "label": label, "cost-source": f"not sent ({_diag(why)})"},
               deadline_at=deadline_at + CLEANUP_MARGIN_S)
        return ""
    except Exception as exc:  # noqa: BLE001 - any failure leaves the reservation charged; say so, never hide it
        # the release may have failed after its ledger line was written: then the ledger no longer reads back
        # (fail closed) and says so on every later read; this refusal says it may (break test of 9a2da56, H3)
        return (f"; the reservation {call_id} stays charged at its worst case ${micro_to_usd(worst):.6f} "
                f"(release failed: {_exc_text(exc)}); if the release was partly written, the spend ledger may be "
                "inconsistent, and real mode refuses until it is repaired")


class _Refusal(Exception):
    """A refusal inside _prepare_send(): why (for the ledger), the class to raise, and its message. The caller
    releases the reservation and raises cls(message + what the release left)."""

    def __init__(self, why: str, cls, message: str):
        super().__init__(message)
        self.why, self.cls, self.message = why, cls, message


DIAG_KEEP_CHARS = 4096


def _diag_join(head, tail) -> str:
    """head + tail as one diagnostic within DIAG_KEEP_CHARS, the tail (what stays charged) kept: the tail is bounded
    to half the limit and the head cut to the rest (GPT round 23, F2)."""
    t = _diag(tail)[:DIAG_KEEP_CHARS // 2]
    return _diag(head)[:DIAG_KEEP_CHARS - len(t)] + t


def _diag(text) -> str:
    """A diagnostic as valid UTF-8 text, at most DIAG_KEEP_CHARS characters: a lone surrogate or other code point that
    cannot be encoded becomes its backslash escape, so the ledger (UTF-8, ensure_ascii=False) can always store it
    (GPT round 22, F1). Never raises."""
    try:
        if type(text) is not str:
            text = str(text)
        return text.encode("utf-8", "backslashreplace").decode("utf-8")[:DIAG_KEEP_CHARS]
    except BaseException:  # noqa: BLE001
        return "(a diagnostic that cannot be shown)"


def _outward_text(text) -> str:
    """A refusal's whole message as it leaves this module: valid UTF-8 (a lone surrogate, as in a filesystem path,
    becomes its backslash escape) and at most DIAG_KEEP_CHARS characters, both ends kept: the start says what was
    refused and the end what stays charged or that nothing was sent (GPT round 24, F2). Never raises."""
    try:
        s = text if type(text) is str else str(text)
        s = s.encode("utf-8", "backslashreplace").decode("utf-8")
    except BaseException:  # noqa: BLE001
        return "(a refusal that cannot be shown)"
    if len(s) <= DIAG_KEEP_CHARS:
        return s
    half = DIAG_KEEP_CHARS // 2
    return s[:DIAG_KEEP_CHARS - half] + s[-half:]


def _outward(fn):
    """The one outward boundary: a BudgetError (LedgerError, RecheckRefused) raised by fn, from any raise site, leaves
    with its message normalised whole by _outward_text(); its type, attributes and cause are unchanged. Applied to every
    public function below (OUTWARD), so a new raise site cannot bypass it (GPT round 24, F2)."""
    @functools.wraps(fn)
    def outward(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BudgetError as exc:
            try:
                exc.args = (_outward_text(exc.args[0] if len(exc.args) == 1 else exc),)
            except BaseException:  # noqa: BLE001 - an exception whose args cannot be set keeps its own
                pass
            raise
    return outward


def _exc_text(exc) -> str:
    """type: message, or the type alone when the message itself cannot be formatted (GPT round 18, R18-3)."""
    try:
        return _diag(f"{type(exc).__name__}: {exc}")
    except BaseException:  # noqa: BLE001
        try:
            return _diag(str(type(exc).__name__))
        except BaseException:  # noqa: BLE001 - even the type's name can be a property that fails (GPT round 20, F1)
            return "an exception that cannot be described"


def _chat_logged(body, price, ledger, log_fd, kind, label, stop_at, timeout, expected_provider, est, mt, worst,
                 deadline_at, recheck, policy) -> dict:
    try:
        call_id = reserve(ledger, worst, stop_at, {"kind": kind, "label": label, "model-requested": body["model"],
                                                   "prompt-estimate": est, "max-tokens": mt}, deadline_at=deadline_at,
                          policy=policy)
    except OSError as exc:  # a reservation that cannot be written is a ledger refusal, not a crash (break test of
        # 9a2da56, H4); if part of it was written the ledger no longer reads back, and every later call refuses
        raise LedgerError(f"the reservation could not be written ({_exc_text(exc)}); nothing sent; the spend ledger "
                          "may be inconsistent") from exc
    # one guard over everything between the reservation and the send: any failure before the request can go out
    # releases the reservation, or names it as still charged (GPT round 17, R17-2). This guard alone releases:
    # _prepare_send() never settles, it only reports a refusal (_Refusal) or fails, so a failure of any type, a
    # BudgetError included, is released exactly once here (GPT round 18, R18-3). The release comes first: nothing of
    # the failure is formatted before it, so a formatter that blocks cannot hold the reservation (GPT round 19, R19-1),
    # and nothing of the exception's own code runs before it either: type() and `is` call no method of the exception,
    # and the reason is read only from an exact _Refusal, whose attributes are this module's own strings (GPT round
    # 20, F1). A subclass or anything else is released as a plain preparation failure
    try:
        req, timeout, call, timer = _prepare_send(body, ledger, log_fd, kind, label, timeout, worst, deadline_at,
                                                  recheck, call_id)
    except BaseException as exc:
        _CALL.deadline = None
        kind_of = type(exc)
        refusal = exc if kind_of is _Refusal else None
        left = _release(ledger, call_id, kind, label,
                        refusal.why if refusal is not None else "preparing the request failed", deadline_at, worst)
        if not issubclass(kind_of, Exception):
            raise
        # the whole outward message is normalised after assembly; the recheck's own reason is part of it (GPT round 23,
        # F2)
        if refusal is not None:
            raise refusal.cls(_diag_join(refusal.message, left)) from exc
        raise RecheckRefused(_diag_join(f"preparing the request failed ({_exc_text(exc)}); nothing sent", left)) from exc
    return _send(body, price, ledger, log_fd, kind, label, timeout, expected_provider, est, mt, worst, call_id,
                 req, call, timer)


def _prepare_send(body, ledger, log_fd, kind, label, timeout, worst, deadline_at, recheck, call_id):
    """Everything after the reservation and before the POST: the pre-send log line, the recheck, the request and the
    call's deadline timer. Returns (request, timeout, deadline, timer). It never releases the reservation: a refusal
    raises _Refusal, and the caller's one guard releases (GPT round 18, R18-3)."""
    entry = {"ts": now_iso(), "call-id": call_id, "method": "POST", "url": OPENROUTER_BASE + "/chat/completions",
             "headers": {"Authorization": "Bearer [REDACTED]", "Content-Type": "application/json"},
             "body": _redact_key(body)}  # a key the caller put in the prompt is not logged (F6)
    # the pre-send log line is written by a worker joined only until the deadline: a blocked write can never hold
    # the reservation past it (GPT round 16, R16-2). Nothing is sent until the line is written. The worker writes
    # through its own duplicate of the descriptor and closes it: when it is abandoned and the call's descriptor is
    # closed, a late line still goes to the request log, never to a file that reused the number (GPT round 17, R17-1)
    wfd = os.dup(log_fd)

    def write():
        try:
            _write_log(wfd, entry)
        finally:
            os.close(wfd)
    done, failed = _bounded(write, deadline_at, not_started=lambda: os.close(wfd))
    if failed or not done:
        why = ("request log write failed" if failed else "the request log write did not finish before the call's "
               "deadline")
        if failed:
            raise _Refusal(why, BudgetError, f"{why} ({failed}); nothing sent")
        raise _Refusal(why, RecheckRefused, f"{why}; nothing sent")
    # after the blocking steps (lock wait, log write): the time-sensitive checks again, then the time left. A wait
    # that carried the call past a gate, the authorization's lifetime or the deadline sends nothing (GPT round 14, F2)
    # the deadline is checked before the recheck, and the recheck itself runs in a worker joined only for the time
    # left: a slow or blocked recheck can never hold the call past its deadline (GPT round 15, N2)
    why = None
    if deadline_at - time.monotonic() <= 0:
        why = "the call's deadline passed before sending (time spent preparing or waiting for the spend ledger)"
    elif recheck is not None:
        # only an explicit result passes: a worker that ends without one (SystemExit), fails, or cannot even start
        # refuses (GPT round 16, R16-4)
        result = {}

        def run():
            result["why"] = recheck()
        done, failed = _bounded(run, deadline_at)
        if failed:
            why = f"recheck before sending failed ({failed})"
        elif not done:
            why = "the recheck before sending did not finish before the call's deadline"
        elif "why" not in result:
            why = "the recheck before sending ended without a result"
        elif result["why"] is not None and (type(result["why"]) is not str or not result["why"]):
            # only None passes, and only a plain non-empty str is a reason: a falsy result was taken as a pass, and a
            # str subclass could run its own formatting before the release (break test of 9a2da56, H7)
            why = "the recheck before sending returned something other than None or a reason"
        else:
            why = result["why"]
    req = None
    if not why:
        req = urllib.request.Request(OPENROUTER_BASE + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + os.environ[KEY_ENV].strip()}, method="POST")
    # the last check, after the request is built: the network gets the absolute deadline, never a fresh relative one
    remaining = deadline_at - time.monotonic()
    if not why and remaining <= 0:
        why = "the call's deadline passed before sending (time spent preparing or waiting for the spend ledger)"
    if why:
        raise _Refusal(why, RecheckRefused, f"{why}; nothing sent")
    # one deadline for the whole call: at the deadline the call's sockets are shut down, so a reply dripped slowly
    # enough to reset every per-read timeout still ends there, settled at the worst case (coordinator's measured H10)
    # (connection set-up included: GPT review of 5184083)
    call = _Deadline(remaining, at=deadline_at)
    timer = threading.Timer(max(0.0, deadline_at - time.monotonic()), call.expire)
    timer.daemon = True
    _CALL.deadline = call
    timer.start()
    return req, min(timeout, remaining), call, timer


def _send(body, price, ledger, log_fd, kind, label, timeout, expected_provider, est, mt, worst, call_id, req, call,
          timer) -> dict:
    status, parsed, error, evidence, dup_evidence, rejection = None, None, None, None, None, None
    try:
        with OPENER_FACTORY().open(req, timeout=timeout) as resp:
            status = resp.status
            data, read_error = _read_body(resp, MAX_REPLY_BYTES + 1)
            # the usage numbers first, from whatever JSON arrived: a reply refused below (late, oversized, shorter
            # than its Content-Length, cut short) is not kept, but its readable billing evidence still counts (GPT
            # round 15, N1). When the whole document cannot be decoded (an absurd integer, a body cut inside a later
            # field), the top-level "usage" object alone is read structurally (GPT round 16, R16-3)
            try:
                # strictly: a NaN or Infinity, or a duplicate member anywhere, is a malformed reply; its usage is still
                # read structurally below, never below any readable copy (GPT round 12 on #185, F2, in real mode)
                candidate, decode_error = strict_loads(data), None
            except (ValueError, RecursionError) as exc:
                candidate, decode_error = None, exc
            evidence = _billing_evidence(candidate) if candidate is not None else _usage_evidence(data)
            # a decodable reply with duplicate usage keys keeps only the last; every readable copy is evidence, so
            # the conservative merge of all of them counts too (GPT round 17, R17-4)
            merged = _usage_evidence(data) if candidate is not None else None
            if merged and _evidence_exceeds(merged, evidence):
                dup_evidence = merged
            if isinstance(read_error, http.client.IncompleteRead):
                raise ValueError(f"incomplete reply: the body was cut short ({read_error!r})")
            if read_error is not None:  # the evidence above is kept; the error itself is reported as before (R18-2)
                raise read_error
            if time.monotonic() > call.at:
                # complete only after the deadline (a late timer callback did not interrupt it): a timeout, not a
                # reply (GPT review of 849d164, F3)
                raise TimeoutError("overall deadline passed before the reply was complete")
            if len(data) > MAX_REPLY_BYTES:
                raise ValueError(f"reply larger than {MAX_REPLY_BYTES} bytes")
            # read(n) returns a short prefix at an early EOF without raising: a body shorter than its Content-Length
            # is a transport failure, never a complete reply (GPT review of aa4e45d, F2)
            left = getattr(resp, "length", None)
            if isinstance(left, int) and not isinstance(left, bool) and left > 0:
                raise ValueError(f"incomplete reply: {left} bytes of the declared Content-Length never arrived")
            framing = _framing_problem(getattr(resp, "headers", None))
            if framing:  # the evidence above is kept; the reply is not
                raise ValueError(f"contradictory framing: {framing}")
            if decode_error is not None:
                raise decode_error
            parsed = candidate
    except urllib.error.HTTPError as exc:
        status = exc.code
        # through the same partial-read helper as a reply: an error body cut short (IncompleteRead) or failing after
        # some bytes keeps what arrived, so its billing evidence still counts (GPT round 23, F1)
        try:
            raw, raw_error = _read_body(exc, ERROR_READ_BYTES)
        except Exception as read_exc:  # noqa: BLE001
            raw, raw_error = b"", read_exc
        # an explicit provider rejection: the whole error body, decoded as an error object (the coordinator on
        # 31ce96a); anything less is not evidence that the request ended
        try:
            # whole and consistently framed, as a reply must be (GPT round 25 on #187, F1): contradictory framing or a
            # body shorter than its Content-Length is no evidence that the request ended. The usage read below counts
            # either way
            whole = _error_body_problem(exc, raw) is None
            rejection = _rejection(exc.code, raw, raw_error) if whole else None
        except Exception:  # noqa: BLE001
            rejection = None
        try:
            # read past the cut, redact, then cut: a key straddling the cut never leaks a prefix (break test of 4addb7d)
            error = _error_text(exc, raw) if raw else f"HTTP {exc.code}"
        except Exception:  # noqa: BLE001
            error = f"HTTP {exc.code}"
        # an error reply is never a success, but the usage it carries still proves cost: its top-level usage, read
        # structurally from the bounded body, settles the call at max(worst case, that proof) (GPT round 22, F3)
        try:
            evidence = _usage_evidence(raw) if raw else None
        except Exception:  # noqa: BLE001
            evidence = None
    except Exception as exc:  # noqa: BLE001 - a transport failure of any type (a thread that cannot start, memory)
        # settles below like any other error: the reservation is never left unsettled and unreported (break test of
        # 9a2da56, H1)
        error = _exc_text(exc)
    finally:
        timer.cancel()
        _CALL.deadline = None
        call_expired = call.expired or time.monotonic() >= call.at
        call.close()
    if call_expired:
        rejection = None  # the call did not end inside its deadline: nothing about it is known to have ended
    if call_expired and (parsed is None or error):
        parsed = None
        error = f"overall deadline of {timeout:g} s passed before the reply was complete" + (f" ({error})" if error else "")
    error = _diag(_redact(error)) if error is not None else None  # valid UTF-8, bounded (GPT round 22, F1)
    if parsed is not None:
        try:
            # serialised exactly as the ledger serialises it: a 4300+ digit integer (3.11+) or a lone surrogate (it
            # passes ensure_ascii=True but not a UTF-8 encode) must not reach settle() (break test of bfc09fa, H1)
            json.dumps(parsed, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError) as exc:
            parsed, error = None, f"reply cannot be re-serialised ({type(exc).__name__})"
    if parsed is not None and _depth_over(parsed, MAX_REPLY_DEPTH):
        # far deeper than any real reply: on 3.10/3.11 it could pass the check above and still fail a later, deeper
        # json.dumps (settle, response.json) or every later ledger read (break test of 5f57d23, H4)
        parsed, error = None, f"reply nested deeper than {MAX_REPLY_DEPTH} levels"
    parsed = _redact_key(parsed)  # a reply echoing the key never reaches response.json (GPT review of e761da9)
    p = parsed if isinstance(parsed, dict) else {}
    identity_ok = status == 200 and p.get("model") == body["model"] and p.get("provider") == expected_provider
    # a reply dropped above (unencodable, too deep) is not kept, but the usage it carried was readable: it is still
    # proof of cost. With no usable reply the identity is not ok, so settlement is max(worst case, that proof)
    # (GPT review round 14, F1)
    billed = parsed if parsed is not None else ({"usage": evidence} if evidence else None)
    cost, source = settlement(status, billed, price, worst, mt, identity_ok)
    if dup_evidence:  # duplicate usage keys: never below what any readable copy proves (GPT round 17, R17-4)
        dup_cost, _ = settlement(status, {"usage": dup_evidence}, price, worst, mt, False)
        if dup_cost > cost:
            cost, source = dup_cost, "duplicate usage keys: the highest readable copy, at least the worst case"
    # the cost is known only when complete usage on a kept reply with the right identity and no provider error proves
    # it, and it is what was settled; anything else is unknown, and the spend ledger keeps the conservative settlement
    # (the coordinator on 31ce96a: never read an error as proof of a cost)
    cost_known = False
    if status == 200 and identity_ok and isinstance(parsed, dict) and not dup_evidence and not provider_error(parsed):
        proven, _, complete = _proven_cost(parsed, price)
        cost_known = complete and proven == cost
    usage = p.get("usage") if isinstance(p.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    meta = {"kind": kind, "label": label, "model-requested": body["model"], "model-reported": _reported(p.get("model")),
            "provider-reported": _reported(p.get("provider")), "generation-id": _reported(p.get("id")),
            "http-status": status,
            "identity-ok": identity_ok, "prompt-tokens": _count(usage.get("prompt_tokens")),
            "completion-tokens": _count(usage.get("completion_tokens")),
            "reasoning-tokens": _count(details.get("reasoning_tokens")),
            "cost-source": source, "worst-case-micro": worst, "error": (error or "")[:500] or None}
    settled = True
    try:
        settle(ledger, call_id, cost, meta)
    except (LedgerError, OSError, RecursionError) as exc:  # a full disk must not lose a paid reply (GPT on da52177, F2)
        # the request has gone out: this is not a refusal. The reply is kept. If the failure came after the ledger line
        # was written (the head update), the ledger may be inconsistent and every later reader fails closed until it is
        # repaired by hand; otherwise the reservation stays at its worst case (break test of 5f57d23, H3)
        settled = False
        error = f"{error}; " if error else ""
        # the settlement's own message joins the call's error last, so the response error is normalised again whole,
        # the settlement notice kept (GPT round 23, F2)
        error = _diag_join(_redact(error), "settlement failed after the call (the reservation stays at its worst case; "
                           f"the ledger may be inconsistent and then fails closed): {_redact(_exc_text(exc))}")
    try:  # best effort: a failing log line must not lose the paid reply (break tests of 4addb7d H20 and 5f57d23 H1)
        _write_log(log_fd, {"ts": now_iso(), "call-id": call_id, "response-status": status, "identity-ok": identity_ok,
                            "model-reported": meta["model-reported"], "provider-reported": meta["provider-reported"],
                            "usage": usage or None, "error": meta["error"],
                            "response-meta": {k: p[k] for k in ("id", "model", "provider", "usage") if k in p}})
    except Exception:
        pass
    return {"status": status, "response": parsed, "error": error, "identity-ok": identity_ok, "settled": settled,
            "cost-micro": cost,
            "cost-usd": micro_to_usd(cost), "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst),
            "cost-source": source, "max-tokens": mt, "prompt-estimate": est,
            "cost-known": bool(cost_known and settled), "rejection": rejection,
            **{k: meta[k] for k in ("model-reported", "provider-reported", "generation-id", "prompt-tokens",
                                    "completion-tokens", "reasoning-tokens")}}


ERROR_KEEP_CHARS = 4096
ERROR_READ_BYTES = 4096 + 8192


def _no_duplicates(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("a duplicate object member")
    return obj


def _no_constant(name):
    raise ValueError(f"a non-JSON constant {name}")


def _finite(text):
    # 1e999 is JSON, and Python reads it as an infinity: the paid reply was kept, its record refused, and the task's outcome
    # left unknown (review of 2026-12-24, A5)
    v = float(text)
    if not math.isfinite(v):
        raise ValueError(f"a number out of range {text[:32]}")
    return v


def strict_loads(data):
    """json.loads, refusing what JSON does not allow and Python's decoder accepts: NaN, Infinity and -Infinity (a number too
    large for a float would be read as one), and a
    duplicate member in any object (the decoder keeps the last one silently, so a contradictory reply could lose an
    explicit null; GPT round 12 on #185 at bd4bff0, F2). A ValueError, like any other malformed document."""
    return json.loads(data, object_pairs_hook=_no_duplicates, parse_constant=_no_constant, parse_float=_finite)


def _framing_problem(headers):
    """Why a reply's framing contradicts itself, or None: two different Content-Length values, or a Content-Length
    beside a Transfer-Encoding (GPT round 12 on #185, F7, in real mode). http.client reads only the first value."""
    get_all = getattr(headers, "get_all", None)
    if get_all is None:
        return None
    lengths = {str(v).strip() for v in (get_all("Content-Length") or [])}
    if len(lengths) > 1:
        return f"conflicting Content-Length values {sorted(lengths)}"
    if lengths and get_all("Transfer-Encoding"):
        return "a Content-Length beside a Transfer-Encoding"
    return None


def _error_body_problem(exc, raw: bytes):
    """Why an HTTP error body is not a whole, consistently framed document, or None: the reply's own framing rule
    (_framing_problem), declared bytes still unread on the response, or a single Content-Length other than the bytes
    read (GPT round 25 on #187, F1)."""
    headers = getattr(exc, "headers", None)
    framing = _framing_problem(headers)
    if framing:
        return f"contradictory framing: {framing}"
    left = getattr(getattr(exc, "fp", None), "length", None)
    if isinstance(left, int) and not isinstance(left, bool) and left > 0:
        return f"{left} bytes of the declared Content-Length never arrived"
    get_all = getattr(headers, "get_all", None)
    declared = list(get_all("Content-Length") or []) if get_all is not None else []
    if declared:
        text = str(declared[0]).strip()
        if not text.isdigit() or int(text) != len(raw):
            return f"Content-Length {text[:32]!r} for {len(raw)} bytes read"
    return None


REJECTION_STATUSES = (400, 401, 402, 403, 404, 413, 422, 429)  # OpenRouter's explicit refusals (errors-and-debugging)
ERROR_TYPE_CHARS = 64


def _rejection(status: int, raw: bytes, read_error) -> dict | None:
    """An explicit provider rejection, or None: a status in REJECTION_STATUSES whose error body was read whole (no read
    error, under ERROR_READ_BYTES) and decodes as a JSON object with an "error" object. OpenRouter documents these
    statuses as the request's end (bad request, credentials, credits, forbidden or flagged, not found, too large,
    unprocessable, rate limited); a 400 or 403 can also end a generation that had started, so a rejection says the
    request ended, never that nothing was spent (the coordinator on 31ce96a). 408 and every 5xx are not rejections."""
    if status not in REJECTION_STATUSES or read_error is not None or not raw or len(raw) >= ERROR_READ_BYTES:
        return None
    try:
        doc = strict_loads(raw)
    except (ValueError, RecursionError):
        return None
    err = doc.get("error") if isinstance(doc, dict) else None
    if not isinstance(err, dict):
        return None
    meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
    etype = meta.get("error_type")
    return {"status": status,
            "error-type": etype if isinstance(etype, str) and 0 < len(etype) <= ERROR_TYPE_CHARS else None}


def _error_text(exc, raw: bytes | None = None) -> str:
    """The HTTP error body, redacted, at most ERROR_KEEP_CHARS characters. It is read past the cut and redacted before
    cutting; when the read itself hit its byte limit (multibyte text can make that limit fall inside the kept
    characters), a partial key at the end of what was read is removed too (break tests of 4addb7d H9, bfc09fa H3)."""
    if raw is None:
        raw = exc.read(ERROR_READ_BYTES)
    text = _redact(raw.decode("utf-8", "replace"))
    key = os.environ.get(KEY_ENV, "").strip()
    if key and len(raw) >= ERROR_READ_BYTES:
        for k in range(len(key) - 1, 0, -1):
            if text.endswith(key[:k]):
                text = text[:-k] + "[REDACTED]"
                break
    return text[:ERROR_KEEP_CHARS]


def _redact(text: str | None) -> str | None:
    """Error text with the key and any bearer token removed (GPT review F2: a reply can echo the request)."""
    if text is None:
        return None
    key = os.environ.get(KEY_ENV, "").strip()
    if key:
        text = text.replace(key, "[REDACTED]")
    return re.sub(r"(?i)(bearer\s+)(?!\[REDACTED\])\S+", r"\1[REDACTED]", text)


def _redact_key(obj):
    """obj with every occurrence of the exact key removed from its strings. Only the key itself: a successful reply is
    model output, and text that merely says "Bearer" (code that builds a header) must stay as written. Iterative, so
    no nesting depth can raise RecursionError between the paid call and its settlement (break test of 4addb7d)."""
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        return obj

    def leaf(v):
        return v.replace(key, "[REDACTED]") if isinstance(v, str) else v
    if not isinstance(obj, (dict, list)):
        return leaf(obj)
    root = {} if isinstance(obj, dict) else []
    stack = [(obj, root)]
    while stack:
        src, dst = stack.pop()
        for k, v in (src.items() if isinstance(src, dict) else enumerate(src)):
            if isinstance(v, (dict, list)):
                nv = {} if isinstance(v, dict) else []
                stack.append((v, nv))
            else:
                nv = leaf(v)
            if isinstance(dst, dict):
                dst[leaf(k)] = nv
            else:
                dst.append(nv)
    return root


def ledger_files(ledger: Path) -> list[Path]:
    return [ledger, _head_path(ledger), ledger.with_name(ledger.name + ".lock")]


def same_file_problem(path: Path, protected: list) -> str | None:
    """Why path is the same file (device and inode) as one of the protected files, or None. Names alone are not
    identity: a hard link or another spelling of a ledger file has a different name (break test of bfc09fa, H5)."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return _same_inode_problem(st, path, protected)


def _same_inode_problem(st, path, protected) -> str | None:
    for p in protected:
        try:
            q = os.stat(p)
        except FileNotFoundError:
            continue
        if (st.st_dev, st.st_ino) == (q.st_dev, q.st_ino):
            return f"the request log {path} is the same file as {p}; give it a separate file"
    return None


def _open_log(path: Path, protected: list | None = None) -> int:
    """An O_APPEND descriptor for the request log, never through a symlink, checked on the open file itself (so a
    link made after any earlier check is caught too). Raises LedgerError or OSError."""
    ensure_parent(path)
    # O_NONBLOCK: a FIFO opened for writing would otherwise block until a reader appears, past any deadline; with it
    # the open fails at once (ENXIO) or succeeds, and anything but a regular file is refused (break test of 9a2da56, H5)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | nonblock, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise LedgerError(f"request log {path} is not a regular file")
        if nonblock:
            os.set_blocking(fd, True)
        prob = _same_inode_problem(st, path, protected) if protected else None
        if prob:
            raise LedgerError(prob)
    except BaseException:  # the descriptor is closed on every failure before chat() owns it (GPT on aa4e45d, F7)
        os.close(fd)
        raise
    return fd


def _write_log(fd: int, entry: dict) -> None:
    data = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
    while data:
        data = data[os.write(fd, data):]


def _log(path: Path, entry: dict, protected: list | None = None) -> None:
    fd = _open_log(path, protected)
    try:
        _write_log(fd, entry)
    finally:
        os.close(fd)


MAX_REPLY_DEPTH = 64
MAX_REPLY_BYTES = 16 * 1024 * 1024


def _depth_over(obj, limit: int) -> bool:
    """True when obj nests containers deeper than limit (iterative: no recursion limit is involved)."""
    stack = [(obj, 1)]
    while stack:
        o, d = stack.pop()
        if isinstance(o, (dict, list)):
            if d > limit:
                return True
            stack.extend((v, d + 1) for v in (o.values() if isinstance(o, dict) else o))
    return False


def _bounded(fn, deadline_at: float, not_started=None):
    """Run fn in a daemon worker joined only until deadline_at. (finished, failure): finished is False when the worker
    did not end in time; failure names an exception fn raised, or a worker that could not start (then not_started()
    runs, for cleanup). A worker left running is abandoned (its result is never used). Success is recorded only
    after fn returns: a failure whose message cannot even be formatted is still a failure (GPT round 17, R17-6)."""
    box = {"failed": "the worker ended without finishing"}

    def run():
        try:
            fn()
            box["failed"] = None
        except BaseException as exc:  # noqa: BLE001 - SystemExit included: reported, never taken as success
            try:
                box["failed"] = _diag(f"{type(exc).__name__}: {exc}")
            except BaseException:  # noqa: BLE001
                box["failed"] = type(exc).__name__
        finally:
            box["ended"] = True
    try:
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
    except Exception as exc:  # noqa: BLE001 - no worker: nothing ran
        if not_started is not None:
            not_started()
        return False, f"could not start a worker ({type(exc).__name__}: {exc})"
    worker.join(max(0.0, deadline_at - time.monotonic()))
    if worker.is_alive() or not box.get("ended"):
        return False, None
    return True, box["failed"]


def _read_body(resp, limit: int):
    """(bytes, error): up to `limit` bytes of the reply, read piece by piece, so a chunked body cut inside a chunk keeps
    what arrived (one large read() can drop the bytes of the chunk it was in: GPT round 17, R17-3). error is the
    IncompleteRead when the body was cut short, else None."""
    read1 = getattr(resp, "read1", None)
    if read1 is None:
        try:
            return resp.read(limit), None
        except http.client.IncompleteRead as exc:
            return bytes(exc.partial or b"")[:limit], exc
        except Exception as exc:  # noqa: BLE001 - any failure: reported by the caller (GPT round 22, F2)
            return b"", exc
    pieces, total = [], 0
    try:
        while total < limit:
            piece = read1(min(65536, limit - total))
            if not piece:
                break
            pieces.append(piece)
            total += len(piece)
    except http.client.IncompleteRead as exc:
        pieces.append(bytes(exc.partial or b""))
        return b"".join(pieces)[:limit], exc
    except Exception as exc:  # noqa: BLE001 - a timeout, a reset or any other failure after bytes arrived: keep them
        # (R18-2; GPT round 22, F2: the caller's catch is broad, so this one is too)
        return b"".join(pieces)[:limit], exc
    return b"".join(pieces), None


_COST_AND_COUNTS = ("cost", "prompt_tokens", "completion_tokens", "total_tokens")


class _Pairs(list):
    """A JSON object as all its (key, value) pairs in order, duplicates kept, for the evidence parser."""


def _valid_billing(field: str, v) -> bool:
    """A value that can prove a charge: a finite cost within MAX_COST_USD, or a whole-number count within
    MAX_TOKEN_COUNT. An object, a string, NaN, an infinity or an absurd number proves nothing (GPT round 18, R18-1)."""
    if field == "cost":
        return _reported_micro(v) is not None
    return _count(v) is not None


def _schema_usage(pairs) -> dict:
    """The billing fields of one usage object, duplicates merged by the schema: for each field the largest valid value;
    an invalid duplicate (wrong type, NaN, infinite, absurd) is ignored and never masks a valid one; the details field
    counts only as an object (GPT round 18, R18-1)."""
    out, details = {}, {}
    for k, v in pairs if isinstance(pairs, _Pairs) else ():
        if k in _COST_AND_COUNTS and _valid_billing(k, v):
            out[k] = max(out[k], v) if k in out else v
        elif k == "completion_tokens_details" and isinstance(v, _Pairs):
            for k2, v2 in v:
                if k2 == "reasoning_tokens" and _valid_billing(k2, v2):
                    details[k2] = max(details[k2], v2) if k2 in details else v2
    if details:
        out["completion_tokens_details"] = details
    return out


def _merge_usage(a: dict, b: dict) -> dict:
    """Two clean usage evidences merged: the larger valid value of each field."""
    out = dict(a)
    for k in _COST_AND_COUNTS:
        if k in b:
            out[k] = max(out[k], b[k]) if k in out else b[k]
    ra = a.get("completion_tokens_details", {}).get("reasoning_tokens")
    rb = b.get("completion_tokens_details", {}).get("reasoning_tokens")
    if ra is not None or rb is not None:
        out["completion_tokens_details"] = {"reasoning_tokens": max(x for x in (ra, rb) if x is not None)}
    return out


def _evidence_exceeds(a, b) -> bool:
    """True when the clean evidence a holds a valid value larger than b's valid value for the same field, or b has no
    valid value there (b may hold anything: a last-wins reading of the reply)."""
    if not isinstance(a, dict):
        return False
    b = b if isinstance(b, dict) else {}
    for k in _COST_AND_COUNTS:
        if k in a and (not _valid_billing(k, b.get(k)) or a[k] > b[k]):
            return True
    ra = a.get("completion_tokens_details", {}).get("reasoning_tokens")
    bd = b.get("completion_tokens_details")
    rb = bd.get("reasoning_tokens") if isinstance(bd, dict) else None
    return ra is not None and (not _valid_billing("reasoning_tokens", rb) or ra > rb)


def _bounded_int(text: str):
    """JSON integers for evidence only: a literal too long to be a measurement is unknown (None), never an error."""
    return int(text) if len(text) <= 30 else None


def _usage_evidence(data: bytes):
    """The billing evidence in a reply that cannot be decoded as a whole: the top-level "usage" object, read value by
    value at the top level only (text inside other fields, such as the content, is never mistaken for it), with
    absurd integers read as unknown. Stops at the first value that cannot be read; returns None when no top-level
    usage object was read in full."""
    # the encoding json.loads(bytes) itself detects: UTF-8 with or without a BOM (R17-7), UTF-16 or UTF-32, so a reply
    # the ordinary decoder reads is never one this scan cannot (GPT round 19)
    text = data.decode(json.detect_encoding(data), errors="replace")
    # every pair kept (duplicates too) and merged by the billing schema; every top-level "usage" copy counts (R17-4,
    # R18-1). NaN and the infinities decode to None: they prove nothing
    dec = json.JSONDecoder(parse_int=_bounded_int, parse_constant=lambda _c: None, object_pairs_hook=_Pairs)
    usage, i, n = None, 0, len(text)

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
            if key == "usage" and isinstance(value, _Pairs):
                one = _schema_usage(value)
                usage = one if usage is None else _merge_usage(usage, one)
            i = ws(i)
            if i < n and text[i] == ",":
                i += 1
                continue
            break
    except (ValueError, RecursionError):
        pass
    return usage or None


def _billing_evidence(parsed):
    """The reply's usage numbers alone (scalars, one level of completion_tokens_details): small, shallow and
    serialisable whatever else the reply holds, so they survive when the reply itself must be dropped."""
    usage = parsed.get("usage") if isinstance(parsed, dict) else None
    if not isinstance(usage, dict):
        return None

    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else ("unreadable" if v is not None else None)
    out = {k: num(usage.get(k)) for k in ("prompt_tokens", "completion_tokens", "total_tokens", "cost")}
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        out["completion_tokens_details"] = {"reasoning_tokens": num(details.get("reasoning_tokens"))}
    elif details is not None:
        out["completion_tokens_details"] = "unreadable"
    try:
        json.dumps(out)
    except (ValueError, OverflowError):
        return None
    return {k: v for k, v in out.items() if v is not None}


def _reported(v):
    """A reported name (model, provider, generation id) fit for the ledger and the run records: text, its lone
    surrogates escaped (the ledger is UTF-8), at most 200 characters, so a huge id never bloats the ledger (break
    test of 5f57d23, H12); None when it is not text. The identity check reads the response's own value."""
    return v.encode("utf-8", "backslashreplace").decode("utf-8")[:200] if isinstance(v, str) else None


def content_of(response: dict | None) -> str:
    try:
        return response["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        return ""


# every public function that can raise a BudgetError: its refusals leave through _outward() (GPT round 24, F2). locked()
# is a context manager whose errors are raised inside the public functions that use it, which are listed here.
OUTWARD = ("budget_problem", "chat", "ensure_parent", "ensure_state_dir", "fixed_path_problem", "live_price_problem",
           "live_prices", "max_tokens_within", "own_file_problem", "prompt_tokens_estimate", "read_ledger", "reserve",
           "same_file_problem", "settle", "snapshot_problem", "spend_ledger_path", "spend_ledger_problem", "spent_micro",
           "spent_usd", "state_dir", "worst_case_micro")
for _name in OUTWARD:
    globals()[_name] = _outward(globals()[_name])
del _name
