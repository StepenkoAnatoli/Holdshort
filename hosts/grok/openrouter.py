#!/usr/bin/env python3
"""OpenRouter transport, live prices and the spend ledger for the Grok host adapter's REAL mode.

Real mode is off by default (hosts/grok/dispatch.py needs --real-openrouter). The only real host
accepted anywhere is OPENROUTER_BASE. The key is read from the OPENROUTER_API_KEY environment
variable inside this process only; it is never printed, logged, written or put in argv or a URL.
Request logs carry a redacted Authorization marker, never the value.

Money is integer microdollars (1 USD = 1_000_000), computed with Decimal and rounded UP.
A price "per MTok" in USD is numerically microdollars per token.

Spend ledger (JSON lines, hash-chained): every entry carries seq, prev (the previous entry's
hash) and hash (sha256 of the canonical entry without it); <ledger>.head records the last seq and
hash, so truncation, edits, reordering or deletion are detected and every reader fails closed.
Reserve-check-append is one transaction under an exclusive fcntl.flock on <ledger>.lock; with no
flock the module refuses (fail closed). A reservation is written before each real call at its
worst case (prompt upper bound x input price + max_tokens x output price, both x PRICE_MARGIN)
and settled after. An unsettled reservation counts at its worst case forever (a killed child can
only over-count). Settlement never undercounts: missing, malformed or contradictory usage, any
HTTP error, a transport error, or a reply whose model or provider is not the requested one
settles at the worst case; otherwise the cost is the larger of the reported usage.cost and
tokens x the bound price (reasoning tokens beyond completion_tokens are added).
HARD_CAP_USD and STOP_AT_USD are ceilings no policy or argument can raise, and they bound the spend recorded in ONE
ledger: this user's spend_ledger_path(). reserve() (and so chat()) and settle() refuse any other path or a symlink
before anything is created or sent (break test of #187, BT4), so every writer (dispatch.py --real-openrouter,
openrouter_calibrate.py) spends against the same per-user ledger. Readers (spent_micro, read_ledger) accept a path.
Another OS user has their own ledger, and deleting the ledger with its .head resets it; the OpenRouter key's own
limit stays the external backstop.

Per-user state directory: state_dir() is <home>/.local/state/holdshort/grok, where <home> is this user's home from
the password database (pwd), not $HOME or $XDG_STATE_HOME, so a changed environment cannot give the same user a
second ledger. ensure_state_dir() creates it 0700 and refuses it when it is a symlink, not owned by this user or open
to group or others. Ledger files are created 0600 and never opened through a symlink. TEST_STATE_ROOT replaces
<home>/.local/state for the offline tests; it is a module attribute set in-process, with no flag or variable for it,
and it only moves the per-user location (the one-ledger check still applies under it).
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import http.client
import json
import math
import os
import stat
import urllib.error
import urllib.request
import uuid
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
MICRO = 1_000_000
HARD_CAP_USD = 5.00
STOP_AT_USD = 4.50
HARD_CAP_MICRO = 5_000_000
STOP_AT_MICRO = 4_500_000
# GPT review of 974a6b3: the largest settlement the ledger records (about $9.0e9, exact in any JSON reader and as a
# float). A reply that proves more was used settles here: far above any stop, so no later reservation passes, while
# every ledger amount and sum stays within a float's dollar range and json's integer digit limit
SETTLE_CEILING_MICRO = 2 ** 53 - 1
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


class LedgerError(BudgetError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: urllib would resend the Authorization header (the key) to the new host, and
    that host's reply would settle the call. The 30x surfaces as an HTTPError instead (settled at the worst case)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())  # never via a proxy or a redirect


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
        eps = _get_json(f"/models/{mid}/endpoints", auth=False)["data"]["endpoints"]
        xai = [e for e in eps if str(e.get("tag", "")).split("/")[0] in PROVIDER_ONLY]
        if not xai:
            raise ValueError(f"model {mid} has no xAI endpoint")
        max_in = max(float(e["pricing"]["prompt"]) for e in xai) * 1e6
        max_out = max(float(e["pricing"]["completion"]) for e in xai) * 1e6
        out[mid] = {
            "input-per-mtok": round(max(listed_in, max_in), 6),
            "output-per-mtok": round(max(listed_out, max_out), 6),
            "listed-input-per-mtok": round(listed_in, 6),
            "listed-output-per-mtok": round(listed_out, 6),
            "xai-endpoints": sorted(str(e.get("tag")) for e in xai),
            "long-context-override": p.get("overrides"),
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
    return None


def _ceil(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_CEILING))


def worst_case_micro(prompt_est: int, max_tokens: int, price: dict) -> int:
    return _ceil((Decimal(prompt_est) * _rate(price, "input-per-mtok") + Decimal(max_tokens) * _rate(price, "output-per-mtok"))
                 * PRICE_MARGIN)


def max_tokens_within(budget_micro: int, prompt_est: int, price: dict) -> int:
    left = Decimal(budget_micro) - Decimal(_ceil(Decimal(prompt_est) * _rate(price, "input-per-mtok") * PRICE_MARGIN))
    if left <= 0:
        return 0
    n = int((left / (_rate(price, "output-per-mtok") * PRICE_MARGIN)).to_integral_value(rounding=ROUND_FLOOR))
    while n > 0 and worst_case_micro(prompt_est, n, price) > budget_micro:
        n -= 1
    return n


def usd_to_micro(usd) -> int:
    return _ceil(Decimal(str(usd)) * MICRO)


def micro_to_usd(m: int) -> float:
    """Dollars for display; never raises (GPT review of 974a6b3: an amount beyond a float raised OverflowError). Every
    amount the ledger holds is finite here: a reservation is at most the stop and a settlement at most
    SETTLE_CEILING_MICRO. Only a worst case refused before it is reserved can be inf, in the refusal's text."""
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
    return None


def ensure_state_dir() -> Path:
    """Create state_dir() (0700) if needed and check it: a real directory, owned by this user, private."""
    d = state_dir()
    try:
        d.parent.parent.mkdir(parents=True, exist_ok=True)
        for p, private in ((d.parent, False), (d, True)):
            try:
                os.mkdir(p, 0o700)
                os.chmod(p, 0o700)
            except FileExistsError:
                pass
            prob = _own_dir_problem(p, private)
            if prob:
                raise LedgerError(f"per-user state directory unusable: {prob}; real mode fails closed")
    except OSError as exc:
        raise LedgerError(f"per-user state directory {d} unusable: {exc}; real mode fails closed") from exc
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
    """Why an existing per-user ledger file is unusable (a symlink, not a regular file, another owner), or None."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return f"{path} is a symlink; real mode never uses a ledger through a symlink"
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return f"{path} is not a regular file owned by this user"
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
        raise LedgerError(f"{path} cannot be opened without following a symlink ({exc.strerror})") from exc
    with os.fdopen(fd, "rb") as fh:
        return fh.read().decode("utf-8")


# ---- hash-chained ledger ----------------------------------------------------------------------

def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _head_path(ledger: Path) -> Path:
    return ledger.with_name(ledger.name + ".head")


@contextlib.contextmanager
def locked(ledger: Path):
    try:
        import fcntl
    except ImportError as exc:
        raise LedgerError("cross-process locking (fcntl.flock) is unavailable; real mode fails closed") from exc
    ensure_parent(ledger)
    fd = os.open(ledger.with_name(ledger.name + ".lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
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
    for i, line in enumerate(text.splitlines()):
        try:
            e = json.loads(line)
        except ValueError as exc:
            raise LedgerError(f"spend ledger line {i + 1} is not JSON") from exc
        body = {k: v for k, v in e.items() if k != "hash"}
        if e.get("seq") != i or e.get("prev") != prev or e.get("hash") != hashlib.sha256(_canon(body)).hexdigest():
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
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"seq": entry["seq"], "hash": entry["hash"]}))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, head)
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
    return min(usd_to_micro(stop_at_usd), STOP_AT_MICRO, HARD_CAP_MICRO)


def budget_problem(ledger: Path, worst_micro: int, stop_at_usd: float = STOP_AT_USD):
    """A preview only; reserve() is the atomic check."""
    stop, spent = _stop_micro(stop_at_usd), spent_micro(ledger)
    if spent + worst_micro > stop:
        return (f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > stop-at "
                f"${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
    return None


def reserve(ledger: Path, worst_micro: int, stop_at_usd: float, meta: dict) -> str:
    """Atomically check the budget and append a reservation. Raises BudgetError / LedgerError."""
    if not _micro(worst_micro, positive=True):
        raise BudgetError("worst case must be a positive integer of microdollars")
    _require_user_ledger(ledger)
    with locked(ledger):
        entries = _verify(ledger)
        stop, spent = _stop_micro(stop_at_usd), _spent(entries)
        if spent + worst_micro > stop:
            raise BudgetError(f"worst case ${micro_to_usd(worst_micro):.6f} + spent ${micro_to_usd(spent):.6f} > "
                              f"stop-at ${micro_to_usd(stop):.2f} (hard cap ${HARD_CAP_USD:.2f})")
        call_id = uuid.uuid4().hex
        _append(ledger, entries, {**meta, "entry": "reserve", "call-id": call_id, "ts": now_iso(),
                                  "worst-case-micro": worst_micro, "spent-before-micro": spent})
        return call_id


def settle(ledger: Path, call_id: str, cost_micro: int, meta: dict) -> dict:
    if not _micro(cost_micro):
        # a negative or non-integer settlement would lower the recorded spend and let later calls reserve more
        raise LedgerError("settlement cost must be a non-negative integer of microdollars (never a bool or float)")
    _require_user_ledger(ledger)
    with locked(ledger):
        entries = _verify(ledger)
        return _append(ledger, entries, {**meta, "entry": "settle", "call-id": call_id, "ts": now_iso(),
                                         "cost-micro": cost_micro})


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _counter(v):
    """A reported token count fit for the ledger, the run records and their totals: an int (not a bool) from 0 to
    2**53 - 1 (exact in any JSON reader), else None (unknown). GPT review of f7126b3: a string, list, negative, float
    or bool count reached the token totals unchecked (a TypeError stopped the run before its results were written)."""
    return v if _count(v) is not None and v < 2 ** 53 else None


def _reported(v):
    """A reported name (model, provider, generation id) fit for the ledger and the run records: text, its lone
    surrogates escaped (the ledger is UTF-8; one stopped the run there), at most 200 characters (the ledger is read on
    every call); None when it is not text. The identity check reads the response's own value."""
    return v.encode("utf-8", "backslashreplace").decode("utf-8")[:200] if isinstance(v, str) else None


def _usd(v):
    """v as a finite non-negative float when it is a number (not a bool) within float range, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:   # an int too large for a float: math.isfinite raised here (GPT review of f7126b3)
        return None
    return f if math.isfinite(f) and f >= 0 else None


def settlement(status, parsed, price: dict, worst_micro: int, max_tokens: int, identity_ok: bool):
    """(cost_micro, source): never below what the reply proves was used, up to SETTLE_CEILING_MICRO; unknown =>
    worst case. GPT review of 974a6b3: a settlement beyond a float's dollar range (or, on Python 3.11 and later, with
    more digits than json writes) was recorded or failed to be, and stopped the run before results.json; one above
    the ceiling is settled at the ceiling, which already stops every later reservation."""
    cost, source = _settlement(status, parsed, price, worst_micro, identity_ok)
    if cost > SETTLE_CEILING_MICRO:
        return SETTLE_CEILING_MICRO, source + "; above the ceiling, settled at the ceiling"
    return cost, source


def _settlement(status, parsed, price: dict, worst_micro: int, identity_ok: bool):
    if status != 200 or not isinstance(parsed, dict):
        return worst_micro, f"HTTP {status} or unreadable reply: kept at worst case"
    if not identity_ok:
        return worst_micro, "model or provider is not the requested one: kept at worst case"
    usage = parsed.get("usage")
    if not isinstance(usage, dict):
        return worst_micro, "usage missing: kept at worst case"
    pt, ct = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
    rt = _count((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) if isinstance(
        usage.get("completion_tokens_details") or {}, dict) else None
    if pt is None or ct is None:
        return worst_micro, "usage token counts missing or invalid: kept at worst case"
    out_tokens = ct + rt if rt is not None and rt > ct else ct
    # exact integer arithmetic (the Decimal product of a count with about a million digits, possible when Python's
    # int digit limit is off, overflowed: GPT review of 974a6b3); the same ceiling of the exact sum as before
    (a, b), (c, d) = _rate(price, "input-per-mtok").as_integer_ratio(), _rate(price, "output-per-mtok").as_integer_ratio()
    computed = -(-(pt * a * d + out_tokens * c * b) // (b * d))
    rep = usage.get("cost")
    if rep is not None and _usd(rep) is None:
        return worst_micro, "usage.cost invalid: kept at worst case"
    reported = usd_to_micro(rep) if rep is not None else None
    if reported is None:
        return computed, "tokens x bound price (no usage.cost)"
    if reported >= computed:
        return reported, "usage.cost"
    return computed, "tokens x bound price (usage.cost was lower)"


def chat(body: dict, price: dict, *, ledger: Path, request_log: Path, kind: str, label: str,
         stop_at: float = STOP_AT_USD, timeout: float = CHAT_TIMEOUT_S, expected_provider: str = EXPECTED_PROVIDER) -> dict:
    """One real POST /chat/completions with an atomic reservation, settlement and a redacted request log.

    body must carry model, plain-text messages and max_tokens. Raises BudgetError (or LedgerError)
    before sending when the worst case would pass stop_at or the ledger is not intact.
    """
    if not has_key():
        raise BudgetError(f"{KEY_ENV} is not set")
    body = dict(body)
    body["usage"] = {"include": True}
    body["provider"] = {"only": PROVIDER_ONLY, "allow_fallbacks": False}
    mt = body.get("max_tokens")
    if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
        raise BudgetError("max_tokens must be a positive integer")
    try:
        est = prompt_tokens_estimate(body)
    except ValueError as exc:
        raise BudgetError(f"unsupported request: {exc}") from exc
    worst = worst_case_micro(est, mt, price)
    call_id = reserve(ledger, worst, stop_at, {"kind": kind, "label": label, "model-requested": body["model"],
                                               "prompt-estimate": est, "max-tokens": mt})
    _log(request_log, {"ts": now_iso(), "call-id": call_id, "method": "POST", "url": OPENROUTER_BASE + "/chat/completions",
                       "headers": {"Authorization": "Bearer [REDACTED]", "Content-Type": "application/json"}, "body": body})
    req = urllib.request.Request(OPENROUTER_BASE + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + os.environ[KEY_ENV].strip()}, method="POST")
    status, parsed, error = None, None, None
    try:
        with OPENER_FACTORY().open(req, timeout=timeout) as resp:
            status = resp.status
            parsed = json.loads(resp.read(16 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            error = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            error = f"HTTP {exc.code}"
    except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
        # IncompleteRead, BadStatusLine are not OSError; a body nested too deep to parse raises RecursionError (GPT
        # review of f7126b3: it stopped the run)
        error = f"{type(exc).__name__}: {exc}"
    p = parsed if isinstance(parsed, dict) else {}
    identity_ok = status == 200 and p.get("model") == body["model"] and p.get("provider") == expected_provider
    cost, source = settlement(status, parsed, price, worst, mt, identity_ok)
    usage = p.get("usage") if isinstance(p.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    # GPT review of f7126b3: what the provider reports is checked before the ledger and the run records hold it
    # (_counter, _reported); the private request log keeps the response's metadata as sent (response-meta)
    meta = {"kind": kind, "label": label, "model-requested": body["model"], "model-reported": _reported(p.get("model")),
            "provider-reported": _reported(p.get("provider")), "generation-id": _reported(p.get("id")),
            "http-status": status, "identity-ok": identity_ok, "prompt-tokens": _counter(usage.get("prompt_tokens")),
            "completion-tokens": _counter(usage.get("completion_tokens")),
            "reasoning-tokens": _counter(details.get("reasoning_tokens")),
            "cost-source": source, "worst-case-micro": worst, "error": (error or "")[:500] or None}
    settle(ledger, call_id, cost, meta)
    _log(request_log, {"ts": now_iso(), "call-id": call_id, "response-status": status, "identity-ok": identity_ok,
                       "model-reported": meta["model-reported"], "provider-reported": meta["provider-reported"],
                       "usage": usage or None, "error": meta["error"],
                       "response-meta": {k: p[k] for k in ("id", "model", "provider", "usage") if k in p}})
    return {"status": status, "response": parsed, "error": error, "identity-ok": identity_ok, "cost-micro": cost,
            "cost-usd": micro_to_usd(cost), "worst-case-micro": worst, "worst-case-usd": micro_to_usd(worst),
            "cost-source": source, "max-tokens": mt, "prompt-estimate": est,
            **{k: meta[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                    "reasoning-tokens")}}


def _log(path: Path, entry: dict) -> None:
    ensure_parent(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def content_of(response: dict | None) -> str:
    try:
        return response["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        return ""
