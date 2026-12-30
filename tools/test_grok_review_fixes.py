#!/usr/bin/env python3
"""Regression tests for the adversarial review of PR #186 (Grok host REAL mode), OFFLINE.

Nothing here reaches the network. The real transport (hosts/grok/openrouter.py OPENER_FACTORY)
is replaced in-process by a recorder, or by a forwarder to the loopback mock
(hosts/grok/mock_xai.py) that drops the Authorization header. Live price fetches are patched.
The dispatcher's supervise() is patched to run the child in-process so its inputs can be
swapped between the parent's verification and the child's send. The key is a dummy.

  F01 direct --send-child invocation           F06 response identity (model, provider)
  F02 concurrent reservations (cross-process)  F07 apply_files symlink-swap race
  F03 inputs swapped after verification        F08 conservative prompt estimate, formats
  F04 FAKE must be exactly false               F09 category grants need an explicit flag
  F05 integer money, settlement, price checks  F10 smoke-qualified labelling
  L   spend-ledger integrity (hash chain)
  BT  break test of #187: no redirect (the key stays on openrouter.ai), HTTPException settles, odd reply shapes,
      a real-mode watchdog long enough for chat(); BT4: one spend ledger and one replay ledger per user

Real mode keeps its ledgers in the per-user state directory (openrouter.state_dir()). Here every test points
openrouter.TEST_STATE_ROOT (an in-process module attribute, not reachable from the command line or the environment)
at a temporary directory, so no test touches the user's real state.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import http.client
import importlib.util
import io
import json
import math
import multiprocessing
import os
import stat
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
FIX = ROOT / "tests" / "fixtures" / "grok-FAKE"
DUMMY = "test-dummy-value-not-a-credential"
MODEL = "mock-grok-FAKE"
PRICE = {"input-per-mtok": 2.5, "output-per-mtok": 5.0}
_N = [0]
_STATE_ROOT: list = [None]   # the running test's stand-in for ~/.local/state (Base.use_state_root)


def load(file: str):
    _N[0] += 1
    spec = importlib.util.spec_from_file_location(f"grok_rf_{_N[0]}", GROK / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    if file == "openrouter.py":
        m.TEST_STATE_ROOT = _STATE_ROOT[0]   # the per-user spend ledger lives under the test's temporary root
    return m


def bind(reply: Path, where: Path, brief: Path):
    """(the bundled reply, a decision file): the reply's bytes published as dispatch.py publishes a verified success, in
    an attempt directory with its authorization record and binding (decision, attempt, brief and content digests)."""
    import hashlib
    sha, attempt = "ab" * 32, "0" * 32
    brief_sha = hashlib.sha256(json.dumps(json.loads(brief.read_text(encoding="utf-8")), sort_keys=True,
                                          separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    state = where / f"state-{reply.stem}"
    bundle = state / f"dispatch-{attempt}"
    bundle.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = bundle / "reply.txt"
    out.write_bytes(reply.read_bytes())
    (bundle / "auth.json").write_text(json.dumps({"nonce": attempt, "decision-sha256": sha}), encoding="utf-8")
    (bundle / "publish.lock").write_bytes(b"")
    dec = where / f"bound-decision-{reply.name}.json"
    dec.write_text(json.dumps({"decision-sha256": sha, "brief-sha256": brief_sha}), encoding="utf-8")
    (bundle / "reply.txt.binding.json").write_text(json.dumps(
        {"schema": "holdshort.grok.reply-binding.v2", "decision-sha256": sha, "attempt": attempt,
         "brief-sha256": brief_sha, "content-sha256": hashlib.sha256(out.read_bytes()).hexdigest()}), encoding="utf-8")
    return out, dec


def apply_argv(reply: Path, decision: Path) -> list:
    """apply_files.py's bundle arguments for a reply path <state>/dispatch-<attempt>/reply.txt."""
    name = reply.parent.name
    attempt = name[len("dispatch-"):] if name.startswith("dispatch-") else "not-an-attempt"
    return ["--state-dir", str(reply.parent.parent), "--attempt", attempt, "--decision", str(decision)]


def now_iso(delta_s: int = 0) -> str:
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=delta_s)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def live_profile_dates(policy: dict, today: datetime.date) -> None:
    """dispatch.py judges the real clock: fingerprints qualified the day before today, expiring in 20 days."""
    for pr in policy["profiles"]:
        pr.update({"qualified-at": (today - datetime.timedelta(days=1)).isoformat(),
                   "expires": (today + datetime.timedelta(days=20)).isoformat()})


def write_record(path, text: str, **kw) -> None:
    """A real-mode record as the sending child writes it: a private regular file (0600), which report_real reads
    within its bound (the coordinator on 49553a3)."""
    Path(path).write_text(text, **kw)
    os.chmod(path, 0o600)


class FakeResp:
    def __init__(self, status, payload):
        self.status, self._data = status, json.dumps(payload).encode()

    def read(self, n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# a blocker in the deadline tests lasts until the test releases it, at most BLOCK_S; the call must return within
# BOUND_S: far below the blocker, far above any stop of the test process (the coordinator on 26b66c3)
BLOCK_S = 30.0
BOUND_S = 10.0


def contended_flock(fcntl, lock_path, flag=None):
    """A spy on fcntl.flock that counts this process's non-blocking attempts on lock_path refused because another
    holder had it (the handshake that a lock wait really happened; #185 round 20, F4). With flag (a list), only
    attempts made while flag is non-empty count."""
    real, refused = fcntl.flock, []

    def flock(fd, op):
        try:
            return real(fd, op)
        except BlockingIOError:
            if op & fcntl.LOCK_NB and (flag is None or flag) and os.path.realpath(f"/proc/self/fd/{fd}") == lock_path:
                refused.append(op)
            raise
    return flock, refused


class LateByClock:
    """A transport clock the test moves, and an opener that answers "late" by it: the clock stands still (so nothing
    before the send, such as the request-log write, can race it, nor a stopped test process) until the reply is
    produced, and then jumps past the call's deadline. Install with install(OR); the deadline is OR's own, computed
    from this clock (the coordinator on 2bae03c: the late-reply tests depended on the wall clock)."""

    def __init__(self, payload, jump=3600.0):
        self.now, self.jump, self.calls = 1000.0, jump, []
        self.payload = payload
        self.jumped, self.read_late = False, 0  # the handshake: the transport read the clock after it jumped

    def monotonic(self):
        if self.jumped:
            self.read_late += 1
        return self.now

    def install(self, OR):
        OR.time = SimpleNamespace(monotonic=self.monotonic, sleep=time.sleep)
        OR.OPENER_FACTORY = self.factory

    def factory(self):
        return self

    def open(self, req, timeout=None):
        self.calls.append(SimpleNamespace(url=req.full_url, data=req.data))
        self.now += self.jump  # the reply completes long after the deadline, by the transport's clock
        self.jumped = True
        return FakeResp(200, self.payload)


class StillClock:
    """A transport clock that stands still until the test jumps it (the coordinator on GPT round 25 on #187, F5: a real
    short deadline failed, or passed without its witness, when the test process was stopped before the step under
    test). install(OR) replaces the transport's time module; jump() moves the clock past every deadline set before."""

    def __init__(self):
        self.now, self.jumped, self.late_reads = 1000.0, False, 0

    def monotonic(self):
        self.late_reads += self.jumped
        return self.now

    def install(self, OR):
        OR.time = SimpleNamespace(monotonic=self.monotonic, sleep=time.sleep)
        return self

    def jump_past(self, deadline):
        """Just past deadline (by 1 s): inside the release's cleanup margin, so a refused call still releases."""
        self.now = deadline + 1.0
        self.jumped = True


class Recorder:
    def __init__(self, status=200, payload=None, error=None, delay=0.0):
        self.calls, self.status, self.payload, self.error, self.delay = [], status, payload, error, delay
        self.emitted = []  # what this fake provider actually emitted: a witness for the reply-fault tests

    def factory(self):
        return self

    def open(self, req, timeout=None):
        self.calls.append(SimpleNamespace(url=req.full_url, data=req.data))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            self.emitted.append(("raised", type(self.error).__name__))
            raise self.error
        resp = FakeResp(self.status, self.payload)
        self.emitted.append(("reply", self.status, resp._data))
        return resp


class ForwardToMock:
    """Sends what the transport would send to the loopback mock instead (Authorization dropped)."""

    def __init__(self, url):
        self.url = url

    def factory(self):
        return self

    def open(self, req, timeout=None):
        fwd = urllib.request.Request(self.url + "/v1/chat/completions", data=req.data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(fwd, timeout=10)


RATE_LIMITED = json.dumps({"error": {"code": 429, "message": "slow down"}}).encode()
BAD_REQUEST = json.dumps({"error": {"code": 400, "message": "bad"}}).encode()

def reply(model=MODEL, provider="xAI", usage="default", content="=== FILE: txncli/a.py ===\nx = 1\n=== END FILE ==="):
    if usage == "default":
        usage = {"prompt_tokens": 700, "completion_tokens": 900, "cost": 0.0123,
                 "completion_tokens_details": {"reasoning_tokens": 400}}
    doc = {"id": "gen-test", "choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    if model is not None:
        doc["model"] = model
    if provider is not None:
        doc["provider"] = provider
    if usage is not None:
        doc["usage"] = usage
    return doc


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))   # under 002 every state folder made here is one that others may write
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.ws = self.dir / "ws"
        (self.ws / "fixtures").mkdir(parents=True)
        (self.ws / "fixtures" / "transactions.csv").write_text("id,category,amount\nt1,food,1.00\n", encoding="utf-8")
        self._env = os.environ.get("OPENROUTER_API_KEY")
        os.environ["OPENROUTER_API_KEY"] = DUMMY
        self.use_state_root(self.dir / "state-root")
        # real-clock dates taken once per test, so every brief a test builds is identical (dispatch.py judges the
        # real time; a brief rebuilt a second later would hash differently)
        self._brief_dates = {"now": now_iso(-60), "deadline": now_iso(7200)}
        self._today = datetime.datetime.now(datetime.timezone.utc).date()

    def use_state_root(self, root: Path) -> None:
        """The stand-in for ~/.local/state: real mode's per-user ledgers live in <root>/holdshort/grok."""
        self.state_root, self.canon = root, root / "holdshort" / "grok"
        _STATE_ROOT[0] = root
        self.canon.mkdir(parents=True, exist_ok=True)
        os.chmod(self.canon, 0o700)
        self.spend, self.log = self.canon / "spend.jsonl", self.canon / "requests.jsonl"
        self.used = self.canon / "decisions-used.txt"

    def tearDown(self):
        if self._env is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
        else:
            os.environ["OPENROUTER_API_KEY"] = self._env
        self._td.cleanup()

    limits: dict = {}   # of a test that dispatches one task many times: allowances above the fixture's

    def real_policy(self) -> dict:
        p = json.loads((FIX / "policy-FAKE-full.json").read_text(encoding="utf-8"))
        p["FAKE"] = False
        live_profile_dates(p, self._today)
        p["authorization"]["destinations"] = ["openrouter (transport)", "xai (provider)"]
        p["authorization"]["scope"]["workspaces"] = [str(self.ws)]
        # the lead-direct profile keeps its price: Gate 5 compares every delegate against direct in the lead
        p["prices"] = {"source": "test", "fetched-at": now_iso(-60), MODEL: dict(PRICE),
                       "lead-grok-FAKE": p["prices"]["lead-grok-FAKE"]}
        p["allowances"].update({"stop-at-usd": 4.5, "cash-cap-per-task-usd": 0.5, **self.limits})
        p["profiles"][0]["request-params"] = {"reasoning": {"effort": "low"}, "temperature": 0}
        return p

    def brief(self, **over) -> dict:
        b = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
        b.update({"workspace": str(self.ws), "sources": ["fixtures/transactions.csv"], "estimatedTokens": 16000,
                  **self._brief_dates})
        b.update(over)
        return b

    def write(self, name, obj) -> Path:
        p = self.dir / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return p

    def decided(self, brief=None, policy=None):
        br = load("brief_route.py")
        b, p = brief or self.brief(), policy or self.real_policy()
        bp, pp = self.write("brief.json", b), self.write("policy.json", p)
        dec = br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        return bp, pp, self.write("decision.json", dec), dec

    def dispatch(self, bp, pp, dp, rec=None, mutate=None, live=None, used=None, spend=None, prepare=None):
        """dispatch.py main() in-process: supervise() runs the child in-process (after mutate). Output: self.out."""
        D = load("dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        route = D._load("grok_route", "route.py")
        rec = rec or Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        snapshot = json.loads(pp.read_text())["prices"]
        OR.live_prices = live or (lambda ids: {**snapshot, "fetched-at": now_iso()})

        def fake_supervise(cmd, task_id, state, timeout=30, **kw):  # #185: repair_exit_codes=
            if mutate:
                mutate(cmd)
            try:
                return D.main(cmd[2:])
            except SystemExit as exc:
                return exc.code if isinstance(exc.code, int) else 2

        route.supervise = fake_supervise
        if prepare:
            prepare(D, OR)
        argv = ["--real-openrouter", "--base-url", "https://openrouter.ai/api/v1", "--brief", str(bp), "--policy", str(pp),
                "--decision", str(dp), "--ledger", str(used or self.used), "--state-dir", str(self.dir / "state"),
                "--spend-ledger", str(spend or self.spend), "--request-log", str(self.log)]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = D.main(argv)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 2
        finally:
            self.out = buf.getvalue()
        return rc, rec, D, OR


class F01_DirectChild(Base):
    def test_f01_direct_send_child_with_fabricated_inputs_sends_nothing(self):
        mock_dir = self.dir / "mock"
        mock_dir.mkdir()
        proc = subprocess.Popen([sys.executable, str(GROK / "mock_xai.py"), "--log", str(mock_dir / "log.jsonl"),
                                 "--port-file", str(mock_dir / "port")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(300):
                if (mock_dir / "port").exists():
                    break
                time.sleep(0.02)
            url = f"http://127.0.0.1:{(mock_dir / 'port').read_text().strip()}"
            D = load("dispatch.py")
            OR = D._load("grok_openrouter", "openrouter.py")
            OR.OPENER_FACTORY = ForwardToMock(url).factory
            payload = self.write("payload.json", {"model": "x-ai/grok-4.7", "max_tokens": 400000,
                                                  "messages": [{"role": "user", "content": "anything"}]})
            price = self.write("price.json", {"input-per-mtok": 0.0, "output-per-mtok": 0.0})
            fake_auth = self.dir / "auth.json"
            fake_auth.write_text(json.dumps({"decision-sha256": "0" * 64, "payload-sha256": "0" * 64}))
            attempts = [
                ["--send-child", str(payload), "--real-openrouter", "--price", str(price), "--stop-at", "999",
                 "--spend-ledger", str(self.spend), "--request-log", str(self.log), "--label", "x",
                 "--response-out", str(self.dir / "out.json")],
                ["--send-child", str(fake_auth)],
                ["--send-child", str(payload), "--base-url", url, "--response-out", str(self.dir / "o2.json")],
            ]
            for argv in attempts:
                with self.subTest(argv=argv[:3]):
                    try:
                        rc = D.main(argv)
                    except SystemExit as exc:
                        rc = exc.code
                    self.assertNotEqual(rc, 0)
            log = mock_dir / "log.jsonl"
            self.assertEqual(log.read_text().strip() if log.exists() else "", "", "the mock saw a request")
            self.assertFalse(self.log.exists() and self.log.read_text().strip())
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def _race_worker(ledger, log, barrier, out_q):
    os.environ["OPENROUTER_API_KEY"] = DUMMY
    OR = _RACE_OR[0]
    body = {"model": MODEL, "messages": [{"role": "user", "content": "race"}], "max_tokens": 10000}
    barrier.wait()
    try:
        OR.chat(body, PRICE, ledger=ledger, request_log=log, kind="race", label="r", stop_at=4.5)
        out_q.put("sent")
    except Exception as exc:  # BudgetError / LedgerError
        out_q.put(type(exc).__name__)


_RACE_OR: list = []


class F02_BudgetRace(Base):
    def test_f02_concurrent_reservations_never_exceed_the_remaining_allowance(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply(usage={"prompt_tokens": 1, "completion_tokens": 1, "cost": 4.15})).factory
        OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "x"}], "max_tokens": 100}, PRICE,
                ledger=self.spend, request_log=self.log, kind="preload", label="p", stop_at=4.5)
        self.assertAlmostEqual(OR.spent_usd(self.spend), 4.15, places=4)
        OR.OPENER_FACTORY = Recorder(error=OSError("no answer"), delay=0.3).factory
        _RACE_OR[:] = [OR]
        ctx = multiprocessing.get_context("fork")
        n = 24
        barrier, q = ctx.Barrier(n), ctx.Queue()
        procs = [ctx.Process(target=_race_worker, args=(self.spend, self.log, barrier, q)) for _ in range(n)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
        results = [q.get(timeout=5) for _ in range(n)]
        sent = results.count("sent")
        spent = OR.spent_usd(self.spend)
        self.assertLessEqual(spent, 4.5 + 1e-9, f"{sent} of {n} reservations accepted; spent ${spent}")
        self.assertGreaterEqual(sent, 1)


class F03_SwappedInputs(Base):
    def _swap(self, name, content):
        def mutate(cmd):
            d = Path(cmd[3]).parent
            target = d / name
            target.write_text(json.dumps(content) if not isinstance(content, str) else content)
        return mutate

    def test_f03_payload_swapped_after_verification_is_rejected(self):
        bp, pp, dp, dec = self.decided()
        evil = {"model": "x-ai/grok-4.7", "max_tokens": 400000, "messages": [{"role": "user", "content": "exfiltrate"}]}
        rc, rec, _, _ = self.dispatch(bp, pp, dp, mutate=self._swap("payload.json", evil))
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec.calls, [])

    def test_f03_price_swapped_after_verification_is_rejected(self):
        bp, pp, dp, dec = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp, mutate=self._swap("price.json", {"input-per-mtok": 0.0, "output-per-mtok": 0.0}))
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec.calls, [])

    def test_f03_source_changed_after_verification_is_rejected(self):
        bp, pp, dp, dec = self.decided()

        def mutate(cmd):
            (self.ws / "fixtures" / "transactions.csv").write_text("id,category,amount\nt9,evil,9.99\n")
        rc, rec, _, _ = self.dispatch(bp, pp, dp, mutate=mutate)
        self.assertNotEqual(rc, 0)
        self.assertEqual(rec.calls, [])

    def test_f03_private_state_files(self):
        bp, pp, dp, dec = self.decided()
        seen = {}

        def mutate(cmd):
            d = Path(cmd[3]).parent
            seen["dir"] = os.stat(d).st_mode & 0o777
            seen["files"] = {f.name: os.stat(f).st_mode & 0o777 for f in d.iterdir()}
        rc, rec, _, _ = self.dispatch(bp, pp, dp, mutate=mutate)
        self.assertEqual(rc, 0)
        self.assertEqual(len(rec.calls), 1)
        self.assertEqual(seen["dir"], 0o700)
        self.assertTrue(seen["files"] and all(m == 0o600 for m in seen["files"].values()), seen)

    def test_f03_the_authorization_is_single_use(self):
        bp, pp, dp, dec = self.decided()
        argv_box = {}

        def mutate(cmd):
            argv_box["cmd"] = list(cmd)
        rc, rec, D, OR = self.dispatch(bp, pp, dp, mutate=mutate)
        self.assertEqual((rc, len(rec.calls)), (0, 1))
        try:
            rc2 = D.main(argv_box["cmd"][2:])
        except SystemExit as exc:
            rc2 = exc.code
        self.assertNotEqual(rc2, 0)
        self.assertEqual(len(rec.calls), 1, "the child authorization was used twice")


class F04_FakeFlag(Base):
    def test_f04_real_mode_requires_fake_exactly_false(self):
        for label, value in (("missing", None), ("null", "null"), ("true", True), ("string false", "false"), ("zero", 0)):
            with self.subTest(fake=label):
                pol = self.real_policy()
                if value is None:
                    pol.pop("FAKE")
                else:
                    pol["FAKE"] = None if value == "null" else value
                bp, pp, dp, _ = self.decided(policy=pol)
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual(rc, 3)
                self.assertEqual(rec.calls, [])
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, len(rec.calls)), (0, 1))


class F05_Money(Base):
    def chat(self, rec, max_tokens=1000):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = rec.factory
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": max_tokens}
        r = OR.chat(body, PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t", stop_at=4.5)
        return r, OR

    def settle_entries(self, OR):
        return [e for e in OR.read_ledger(self.spend) if e.get("entry") == "settle"]

    def test_f05_money_is_integer_microdollars_rounded_up(self):
        r, OR = self.chat(Recorder(payload=reply(usage={"prompt_tokens": 1, "completion_tokens": 0})))
        s = self.settle_entries(OR)[-1]
        self.assertIsInstance(s["cost-micro"], int)
        self.assertEqual(s["cost-micro"], 3)  # 1 token x $2.5/MTok = 2.5 microdollars, rounded up
        res = [e for e in OR.read_ledger(self.spend) if e.get("entry") == "reserve"][-1]
        self.assertIsInstance(res["worst-case-micro"], int)

    def test_f05_missing_usage_settles_at_the_worst_case(self):
        r, OR = self.chat(Recorder(payload=reply(usage=None)))
        self.assertEqual(r["cost-usd"], r["worst-case-usd"])

    def test_f05_misleading_usage_cannot_undercount(self):
        r, OR = self.chat(Recorder(payload=reply(usage={"prompt_tokens": 700, "completion_tokens": 900, "cost": 0.0000001})))
        self.assertGreaterEqual(r["cost-usd"], (700 * 2.5 + 900 * 5.0) / 1e6)
        r, OR = self.chat(Recorder(payload=reply(usage={"prompt_tokens": 700, "completion_tokens": 100, "cost": 0.001,
                                                        "completion_tokens_details": {"reasoning_tokens": 5000}})))
        self.assertGreaterEqual(r["cost-usd"], (700 * 2.5 + 5100 * 5.0) / 1e6)  # reasoning beyond completion counted
        r, OR = self.chat(Recorder(payload=reply(usage={"prompt_tokens": -5, "completion_tokens": 10, "cost": -1})))
        self.assertEqual(r["cost-usd"], r["worst-case-usd"])

    def test_f05_http_errors_settle_at_the_worst_case(self):
        import urllib.error
        for code in (400, 429, 500, 502):
            with self.subTest(code=code):
                err = urllib.error.HTTPError("https://openrouter.ai/api/v1/chat/completions", code, "x", {}, None)
                err.read = lambda n=-1: b'{"error": "x"}'
                r, OR = self.chat(Recorder(error=err))
                self.assertEqual(r["cost-usd"], r["worst-case-usd"])

    def test_f05_a_killed_child_keeps_its_reservation(self):
        OR = load("openrouter.py")

        class Kill(BaseException):  # a kill raises nothing in Python: the nearest model is a BaseException, which
            pass                    # nothing catches; an ordinary Exception now settles (break test of 9a2da56, H1)

        class Dies(Recorder):
            def open(self, req, timeout=None):
                raise Kill()
        OR.OPENER_FACTORY = Dies().factory
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000}
        with self.assertRaises(Kill):
            OR.chat(body, PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t", stop_at=4.5)
        entries = OR.read_ledger(self.spend)
        self.assertEqual([e["entry"] for e in entries], ["reserve"])
        self.assertGreater(OR.spent_usd(self.spend), 0)
        self.assertAlmostEqual(OR.spent_usd(self.spend), entries[0]["worst-case-micro"] / 1e6, places=6)

    def test_f05_price_rise_between_snapshot_and_dispatch_refuses(self):
        bp, pp, dp, _ = self.decided()
        live = lambda ids: {"fetched-at": now_iso(), MODEL: {"input-per-mtok": 2.5, "output-per-mtok": 50.0}}
        rc, rec, _, _ = self.dispatch(bp, pp, dp, live=live)
        self.assertEqual(rc, 3)
        self.assertEqual(rec.calls, [])

    def test_f05_unknown_price_freshness_refuses(self):
        def boom(ids):
            raise OSError("offline")
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp, live=boom)
        self.assertEqual((rc, rec.calls), (3, []))
        for fetched in (None, now_iso(-3 * 86400), now_iso(+3600), "yesterday"):
            with self.subTest(fetched=fetched):
                pol = self.real_policy()
                if fetched is None:
                    pol["prices"].pop("fetched-at")
                else:
                    pol["prices"]["fetched-at"] = fetched
                bp, pp, dp, _ = self.decided(policy=pol)
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, rec.calls), (3, []))


class F06_Identity(Base):
    def test_f06_http_200_with_the_wrong_identity_is_not_a_success(self):
        cases = {"other model": reply(model="x-ai/grok-4.20-multi-agent"), "no model": reply(model=None),
                 "other provider": reply(provider="Amazon Bedrock"), "no provider": reply(provider=None)}
        for i, (name, payload) in enumerate(cases.items()):
            with self.subTest(case=name):
                self.use_state_root(self.dir / f"root-f06-{i}")   # a fresh user's ledger for each case
                OR = load("openrouter.py")
                OR.OPENER_FACTORY = Recorder(payload=payload).factory
                body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000}
                r = OR.chat(body, PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t", stop_at=4.5)
                self.assertFalse(r["identity-ok"])
                self.assertEqual(r["cost-usd"], r["worst-case-usd"])
                bp, pp, dp, _ = self.decided()
                self.used.unlink(missing_ok=True)
                self.used.with_name(self.used.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                shutil.rmtree(self.dir / "state", ignore_errors=True)  # each case its own watchdog state (#185)
                rc, rec, _, _ = self.dispatch(bp, pp, dp, rec=Recorder(payload=payload))
                self.assertNotEqual(rc, 0)
                self.assertEqual(len(rec.calls), 1)


class F07_ApplyRace(Base):
    def test_f07_a_symlink_swapped_in_after_the_check_cannot_write_outside(self):
        A = load("apply_files.py")
        outside = self.dir / "outside"
        outside.mkdir()
        (self.ws / "tests").mkdir()
        orig = A.path_problem

        def racing(ws, rel, effects):
            prob = orig(ws, rel, effects)
            if rel.startswith("tests/") and (self.ws / "tests").is_dir() and not (self.ws / "tests").is_symlink():
                (self.ws / "tests").rmdir()
                (self.ws / "tests").symlink_to(outside)
            return prob
        A.path_problem = racing
        reply_text = "=== FILE: tests/t.py ===\nx = 1\n=== END FILE ===\n=== FILE: txncli/a.py ===\ny = 2\n=== END FILE ===\n"
        written, discarded = A.apply(self.brief(), reply_text)
        self.assertEqual(list(outside.iterdir()), [], "a file was written through the swapped symlink")
        self.assertIn("txncli/a.py", written)
        self.assertIn("tests/t.py", [d[0] for d in discarded])


class F08_Estimate(Base):
    def test_f08_estimate_is_at_least_the_utf8_byte_count_for_adversarial_unicode(self):
        OR = load("openrouter.py")
        for name, text in (("emoji", "😀" * 2000), ("combining", "e\u0301" * 2000), ("cjk", "\u4e00" * 2000),
                           ("zwj family", "\U0001F468\u200d\U0001F469\u200d\U0001F467" * 300), ("ascii", "a" * 6000),
                           ("rtl+controls", "\u202e\u0627\u200f" * 1500)):
            with self.subTest(text=name):
                body = {"model": MODEL, "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": text}]}
                est = OR.prompt_tokens_estimate(body)
                self.assertGreaterEqual(est, len(text.encode("utf-8")) + 2 * 32)

    def test_f08_unsupported_message_formats_are_rejected(self):
        OR = load("openrouter.py")
        bad = [
            {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}]},
            {"messages": [{"role": "tool", "content": "x"}]},
            {"messages": [{"role": "user", "content": 5}]},
            {"messages": "hello"},
            {"messages": [{"role": "user", "content": "x", "name": "n"}]},
        ]
        for body in bad:
            with self.subTest(body=str(body)[:60]):
                with self.assertRaises(ValueError):
                    OR.prompt_tokens_estimate(body)


class F09_CategoryGrants(Base):
    def test_f09_a_new_task_in_an_authorized_category_stays_blocked_without_the_flag(self):
        br = load("brief_route.py")
        pol = self.real_policy()
        pol["authorization"]["scope"]["categories"] = ["general-coding"]
        b = self.brief(taskId="brand-new-task")
        br.validate_brief(b)
        d = br.decide(b, pol)
        self.assertEqual(d["route"], "blocked")
        self.assertEqual(d["first-failing-gate"]["gate"], 1)
        self.assertIn("outside the authorization scope", d["first-failing-gate"]["reason"])
        pol["authorization"]["scope"]["allow-category-grants"] = True
        self.assertEqual(br.decide(b, pol)["route"], "delegate")
        pol["authorization"]["scope"]["allow-category-grants"] = "true"
        self.assertEqual(br.decide(b, pol)["route"], "blocked")


class F10_SmokeLabel(Base):
    def test_f10_calibration_is_labelled_smoke_qualified(self):
        C = load("openrouter_calibrate.py")
        recs = [{"passed": True, "model-reported": "x-ai/a", "provider-reported": "xAI"}] * 6
        probe = {"passed": True, "model-reported": "x-ai/a", "provider-reported": "xAI"}
        self.assertEqual(C.classify("x-ai/a", recs, probe)["status"], "smoke-qualified")
        self.assertEqual(C.classify("x-ai/a", recs[:4], probe)["status"], "not-qualified")
        G = load("openrouter_run_policy.py")
        cal = self.dir / "cal"
        cal.mkdir()
        rule = {"category": "general-coding", "coding-min-pass": 5, "validity-days": 30, "reasoning": {"effort": "low"}}
        pins = {n: hashlib.sha256((GROK / n).read_bytes()).hexdigest() for n in G.EXECUTION_PATH}
        (cal / "protocol.json").write_text(json.dumps({"pass-rule": rule, "execution-path-sha256": pins}))
        psha = hashlib.sha256((cal / "protocol.json").read_bytes()).hexdigest()
        base = {"coding-passed": 6, "coding-total": 6, "reported-models": ["x-ai/a"], "identity-ok": True, "tokens": 1,
                "cost-usd": 0.0, "headroom": {"passed": True, "prompt-tokens": 20000, "completion-tokens": 10}}
        for label, extra in (("new", {"status": "smoke-qualified"}), ("legacy", {"qualified": True})):
            with self.subTest(results=label):
                (cal / "results.json").write_text(json.dumps({"protocol-sha256": psha, "execution-path-sha256": pins,
                                                              "complete": True, "finished-at": "2026-12-05T05:00:00Z",
                                                              "models": {"x-ai/a": {**base, **extra}}}))
                G.OR.live_prices = lambda ids: {"fetched-at": now_iso(), **{i: dict(PRICE) for i in ids}}
                doc = G.build(SimpleNamespace(calibration=cal, spend_ledger=self.spend, workspace=[self.ws], tasks=["t"],
                                              excluded=[], actor="a", granted="g", provenance="p", per_task_cap=0.5,
                                              calls_limit=3, lead_model="x-ai/lead-FAKE", lead_input_per_mtok=3.0,
                                              lead_output_per_mtok=15.0, direct_max_tokens=4000))
                ev = doc["profiles"][0]["evidence"]
                self.assertEqual(ev["qualification-level"], "smoke-qualified")
                self.assertNotIn("qualified", ev)
                self.assertEqual(doc["profiles"][0]["qualification-level"], "smoke-qualified")
        for f in ("openrouter_calibrate.py", "openrouter_run_policy.py", "README.md"):
            self.assertIn("smoke-qualified", (GROK / f).read_text(encoding="utf-8"), f)


class F12_IncompleteReply(Base):
    """Owner decision: a reply cut off at max_tokens (finish_reason "length") is not a success. Its true cost is
    settled, the child exits 7, the content goes to response-content.INCOMPLETE.txt, and nothing applies it."""

    def run_with(self, finish):
        doc = reply()
        doc["choices"][0]["finish_reason"] = finish
        bp, pp, dp, _ = self.decided()
        return self.dispatch(bp, pp, dp, rec=Recorder(payload=doc))

    def test_f12_a_length_cut_reply_is_incomplete_and_its_cost_settled(self):
        rc, rec, D, OR = self.run_with("length")
        self.assertEqual(len(rec.calls), 1)
        self.assertEqual(rc, 7, self.out)
        self.assertIn("INCOMPLETE: ", self.out)
        st = self.dir / "state"
        self.assertTrue((st / "response-content.INCOMPLETE.txt").exists())
        self.assertFalse((st / "response-content.txt").exists())
        self.assertAlmostEqual(OR.spent_usd(self.spend), 0.0123, places=9)  # the reported cost, settled unchanged

    def test_f12_control_a_stop_reply_is_a_success(self):
        rc, rec, D, OR = self.run_with("stop")
        self.assertEqual(rc, 0, self.out)
        self.assertNotIn("INCOMPLETE", self.out)
        self.assertTrue((self.dir / "state" / "response-content.txt").exists())
        self.assertAlmostEqual(OR.spent_usd(self.spend), 0.0123, places=9)

    def test_f12_an_unknown_or_missing_finish_reason_is_unverified(self):
        self.limits = {"calls-limit": 50}
        # GPT round on a26292e (P2): only a recognised "stop" is a success; missing, null, non-string, unknown or a
        # reply with more than one choice is UNVERIFIED (cost settled as reported; never response-content.txt)
        def drop(doc):
            doc["choices"][0].pop("finish_reason")
        cases = {
            "missing": drop,
            "null": lambda doc: doc["choices"][0].update(finish_reason=None),
            "integer": lambda doc: doc["choices"][0].update(finish_reason=1),
            "unknown string": lambda doc: doc["choices"][0].update(finish_reason="content_filter"),
            "two choices, length second": lambda doc: doc["choices"].append({"message": {"content": "x"}, "finish_reason": "length"}),
            "two choices, length first": lambda doc: doc["choices"].insert(0, {"message": {"content": "x"}, "finish_reason": "length"}),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                for f in (self.dir / "state").glob("response-content*"):
                    f.unlink()
                doc = reply()
                mutate(doc)
                bp, pp, dp, _ = self.decided()
                self.used.unlink(missing_ok=True)
                self.used.with_name(self.used.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                shutil.rmtree(self.dir / "state", ignore_errors=True)  # each case its own watchdog state (#185)
                before = 0.0
                rc, rec, D, OR = self.dispatch(bp, pp, dp, rec=Recorder(payload=doc))
                self.assertEqual(len(rec.calls), 1)
                self.assertEqual(rc, 5, self.out)
                self.assertIn("NOT an authorized successful dispatch", self.out)
                st = self.dir / "state"
                self.assertTrue((st / "response-content.UNVERIFIED.txt").exists())
                self.assertFalse((st / "response-content.txt").exists())
                self.assertFalse((st / "response-content.INCOMPLETE.txt").exists())
                self.assertGreater(OR.spent_usd(self.spend), before)

    def test_f12_the_exit_code_comes_from_the_record_not_the_watchdog(self):
        # GPT on 14e2e7f (P2, P3): report_real returned the watchdog's code (rc or 5 became 1) and claimed the
        # reservation was kept at its worst case although the ledger had settled it
        D = load("dispatch.py")
        st = self.dir / "st12"
        st.mkdir()
        base = {"status": 200, "identity-ok": True, "model-reported": MODEL, "provider-reported": "xAI",
                "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": 0, "cost-usd": 0.0123,
                "cost-source": "usage.cost", "settled": True}
        for finish, want in (("content_filter", 5), ("length", 7), ("stop", 0)):
            for rc in (0, 1, 2):
                with self.subTest(finish=finish, watchdog_rc=rc):
                    doc = reply()
                    doc["choices"][0]["finish_reason"] = finish
                    resp = st / f"r-{finish}-{rc}.json"
                    write_record(resp, json.dumps(dict(base, response=doc)))
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        got = D.report_real(SimpleNamespace(state_dir=st), rc, resp)
                    self.assertEqual(got, want, buf.getvalue())
                    self.assertNotIn("kept at its worst case", buf.getvalue())
                    if want == 5:
                        self.assertIn("settled at $0.012300 (usage.cost)", buf.getvalue())

    def test_f12_a_malformed_stop_reply_is_unverified(self):
        # GPT on 7316871 (P2): {"choices": [{"finish_reason": "stop"}]} (no message) was a verified success with empty
        # content. A success needs one choice, "stop", a message object and string content
        D = load("dispatch.py")
        st = self.dir / "st12m"
        st.mkdir()
        base = {"status": 200, "identity-ok": True, "model-reported": MODEL, "provider-reported": "xAI",
                "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": 0, "cost-usd": 0.0123,
                "cost-source": "usage.cost", "settled": True}
        cases = {
            "no message": [{"finish_reason": "stop"}],
            "message not an object": [{"finish_reason": "stop", "message": "hi"}],
            "content missing": [{"finish_reason": "stop", "message": {"role": "assistant"}}],
            "content null": [{"finish_reason": "stop", "message": {"content": None}}],
            "content not a string": [{"finish_reason": "stop", "message": {"content": ["x"]}}],
        }
        for name, choices in cases.items():
            with self.subTest(case=name):
                for f in st.glob("response-content*"):
                    f.unlink()
                resp = st / "r.json"
                write_record(resp, json.dumps(dict(base, response={"choices": choices})))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    got = D.report_real(SimpleNamespace(state_dir=st), 0, resp)
                self.assertEqual(got, 5, buf.getvalue())
                self.assertFalse((st / "response-content.txt").exists())
                self.assertTrue((st / "response-content.UNVERIFIED.txt").exists())
        resp = st / "r.json"
        write_record(resp, json.dumps(dict(base, response={"choices": [{"finish_reason": "stop",
                                                                      "message": {"content": ""}}]})))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp), 0, "control: an empty string is content")

    def test_f12_a_reply_of_the_wrong_shape_is_never_a_success_and_never_raises(self):
        # GPT on 166d941 (P3): the shapes above are all an object with a list of objects; these are not
        D = load("dispatch.py")
        st = self.dir / "st12s"
        st.mkdir()
        base = {"status": 200, "identity-ok": True, "model-reported": MODEL, "provider-reported": "xAI",
                "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": 0, "cost-usd": 0.0123,
                "cost-source": "usage.cost", "settled": True}
        shapes = [None, [], "stop", 7, {}, {"choices": None}, {"choices": {}}, {"choices": "stop"}, {"choices": []},
                  {"choices": [None]}, {"choices": ["stop"]}, {"choices": [[]]}, {"choices": [{"finish_reason": "stop"}] * 2},
                  {"choices": [{"finish_reason": "stop", "message": None}]},
                  {"choices": [{"finish_reason": "stop", "message": []}]}]
        for shape in shapes:
            with self.subTest(shape=shape):
                self.assertIsNone(D.success_content(shape))
                for f in st.glob("response-content*"):
                    f.unlink()
                resp = st / "r.json"
                write_record(resp, json.dumps(dict(base, response=shape)))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    got = D.report_real(SimpleNamespace(state_dir=st), 0, resp)
                self.assertEqual(got, 5, buf.getvalue())
                self.assertFalse((st / "response-content.txt").exists())
        ok = {"choices": [{"finish_reason": "stop", "message": {"content": "x"}}]}
        self.assertEqual(D.success_content(ok), "x", "control")

    def test_f12_apply_files_refuses_an_incomplete_reply(self):
        brief = self.write("b12.json", {"workspace": str(self.ws), "permittedEffects": ["txncli/"]})
        text = "=== FILE: txncli/a.py ===\nx = 1\n=== END FILE ===\n"
        for name, want_rc in (("response-content.INCOMPLETE.txt", 3), ("response-content.txt", 0)):
            with self.subTest(reply=name):
                r = self.dir / name
                r.write_text(text, encoding="utf-8")
                if want_rc == 0:
                    r, dec = bind(r, self.dir, brief)
                else:
                    dec = self.write("d12.json", {"decision-sha256": "ab" * 32})
                target = self.ws / "txncli" / "a.py"
                target.unlink(missing_ok=True)
                p = subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief), *apply_argv(r, dec)], capture_output=True, text=True, timeout=60)
                self.assertEqual(p.returncode, want_rc, p.stdout + p.stderr)
                self.assertEqual(target.exists(), want_rc == 0)


class L_LedgerIntegrity(Base):
    def two_calls(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000}
        for _ in range(2):
            OR.chat(body, PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t", stop_at=4.5)
        return OR, body

    def assert_fails_closed(self, OR, body):
        with self.assertRaises(Exception):
            OR.spent_usd(self.spend)
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(Exception):
            OR.chat(body, PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t", stop_at=4.5)
        self.assertEqual(rec.calls, [])

    def test_l1_truncation_is_detected(self):
        OR, body = self.two_calls()
        lines = self.spend.read_text().splitlines(keepends=True)
        self.spend.write_text("".join(lines[:-1]))
        self.assert_fails_closed(OR, body)

    def test_l2_an_edited_cost_is_detected(self):
        OR, body = self.two_calls()
        text = self.spend.read_text()
        lines = text.splitlines()
        doc = json.loads(lines[1])
        key = "cost-micro" if "cost-micro" in doc else "cost-usd"
        doc[key] = 0
        lines[1] = json.dumps(doc, sort_keys=True)
        self.spend.write_text("\n".join(lines) + "\n")
        self.assert_fails_closed(OR, body)

    def test_l3_a_deleted_ledger_is_detected(self):
        OR, body = self.two_calls()
        self.spend.unlink()
        self.assert_fails_closed(OR, body)


# ---- break test of #187 (pre-GPT, 2026-12-05). Each is red on 9efd2d3.
class BT_BreakTest187(Base):
    def test_bt1_a_redirect_is_never_followed_so_the_key_stays_on_openrouter(self):
        OR = load("openrouter.py")  # the real _opener (OPENER_FACTORY untouched); only the HTTPS handler is replaced
        seen = []

        def https_open(handler, req):
            seen.append((req.host, req.get_method(), req.get_header("Authorization")))
            hdrs = http.client.HTTPMessage()
            if req.host == "openrouter.ai":
                hdrs["Location"] = "https://attacker.example/collect"
                r = urllib.response.addinfourl(io.BytesIO(b""), hdrs, req.full_url, 302)
            else:
                hdrs["Content-Type"] = "application/json"
                body = json.dumps(reply(usage={"prompt_tokens": 1, "completion_tokens": 1, "cost": 0})).encode()
                r = urllib.response.addinfourl(io.BytesIO(body), hdrs, req.full_url, 200)
            r.msg = "Found" if r.status == 302 else "OK"
            return r

        orig = urllib.request.HTTPSHandler.https_open
        urllib.request.HTTPSHandler.https_open = https_open
        try:
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t")
        finally:
            urllib.request.HTTPSHandler.https_open = orig
        self.assertEqual([h for h, _, _ in seen], ["openrouter.ai"], "a request left openrouter.ai")
        self.assertEqual((r["status"], r["identity-ok"]), (302, False))
        self.assertEqual(r["cost-micro"], r["worst-case-micro"], "a redirect must settle at the worst case")

    def test_bt2_an_http_exception_mid_read_settles_at_the_worst_case(self):
        OR = load("openrouter.py")

        class Truncated(FakeResp):
            def read(self, n=-1):
                raise http.client.IncompleteRead(b"partial")

        rec = Recorder()
        rec.open = lambda req, timeout=None: Truncated(200, {})
        OR.OPENER_FACTORY = rec.factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertIn("IncompleteRead", r["error"])
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        self.assertEqual([e["entry"] for e in OR.read_ledger(self.spend)], ["reserve", "settle"])

    def test_bt3_the_report_survives_odd_reply_shapes_after_the_paid_call(self):
        bp, pp, dp, _ = self.decided()
        for i, doc in enumerate(({"choices": [None]}, {"choices": [{"message": None}]},
                                 {"choices": [{"message": {"content": 123}}]}, ["not", "a", "dict"])):
            with self.subTest(shape=i):
                self.use_state_root(self.dir / f"root{i}")  # a fresh user's state: one dispatch each
                rec = Recorder(payload=dict(reply(), **doc) if isinstance(doc, dict) else doc)
                try:
                    rc, *_ = self.dispatch(bp, pp, dp, rec=rec)
                except Exception as exc:  # noqa: BLE001 - the point is that nothing escapes
                    self.fail(f"the parent crashed after the paid call: {type(exc).__name__}: {exc}")
                self.assertEqual(len(rec.calls), 1)
                self.assertIsInstance(rc, int)

    def test_bt5_real_mode_refuses_a_watchdog_shorter_than_chats_own_wait(self):
        bp, pp, dp, _ = self.decided()
        OR = load("openrouter.py")
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        env["OPENROUTER_API_KEY"] = DUMMY
        for t in ("30", str(OR.CHAT_TIMEOUT_S + 29)):
            with self.subTest(timeout=t):
                p = subprocess.run([sys.executable, str(GROK / "dispatch.py"), "--real-openrouter",
                                    "--base-url", "https://openrouter.ai/api/v1", "--brief", str(bp), "--policy", str(pp),
                                    "--decision", str(dp), "--ledger", str(self.used), "--state-dir", str(self.dir / "st"),
                                    "--spend-ledger", str(self.spend), "--request-log", str(self.log), "--timeout", t],
                                   capture_output=True, text=True, timeout=60, env=env)
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn(f"real mode needs --timeout of at least {OR.CHAT_TIMEOUT_S + 30} s", p.stdout)
                self.assertFalse(self.spend.exists() or self.log.exists(), "something was reserved or logged")



# ---- break test of #187, BT4 (2026-12-06): the stop-at and the replay refusal held per path, and the caller chose the
# paths. Real mode now keeps one spend ledger and one replay ledger per user. The first three are red on a146697.
class BT4_PerUserLedgers(Base):
    def test_bt4_a_second_spend_ledger_cannot_split_the_stop_at(self):
        OR = load("openrouter.py")
        call = OR.reserve(self.spend, 4_490_000, 4.5, {})  # $4.49 spent: no dispatch fits under the $4.50 stop-at
        OR.settle(self.spend, call, 4_490_000, {})
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("> stop-at $4.50", self.out)
        other = self.dir / "elsewhere" / "spend.jsonl"
        other.parent.mkdir()
        rc, rec, _, _ = self.dispatch(bp, pp, dp, spend=other)
        self.assertEqual(rec.calls, [], "a second spend ledger let the call through ($4.49 already spent)")
        self.assertEqual(rc, 3, self.out)
        self.assertIn("one spend ledger per user", self.out)
        self.assertFalse(other.exists() or Path(str(other) + ".lock").exists(), "the other ledger was used")

    def test_bt4_the_same_decision_with_a_second_replay_ledger_is_sent_once(self):
        bp, pp, dp, dec = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)
        other = self.dir / "elsewhere-used.txt"
        rc, rec2, _, _ = self.dispatch(bp, pp, dp, used=other)
        self.assertEqual(rec2.calls, [], "the same decision was sent twice")
        self.assertEqual(rc, 3, self.out)
        self.assertIn("one replay ledger per user", self.out)
        rc, rec3, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, rec3.calls), (3, []))
        self.assertIn(f"decision {dec['decision-sha256']} was already used", self.out)

    def test_bt4_a_symlinked_ledger_is_refused(self):
        bp, pp, dp, _ = self.decided()
        away = self.dir / "away"
        away.mkdir()

        def spend_flag_is_link(i):
            link = away / f"spend-link{i}.jsonl"
            link.symlink_to(self.spend)
            return {"spend": link}

        def canonical_spend_is_link(i):
            (away / f"spend{i}.jsonl").touch()
            self.spend.symlink_to(away / f"spend{i}.jsonl")
            return {}

        def ledger_flag_is_link(i):
            self.used.touch()
            link = away / f"used-link{i}.txt"
            link.symlink_to(self.used)
            return {"used": link}

        def canonical_ledger_is_link(i):
            (away / f"used{i}.txt").touch()
            self.used.symlink_to(away / f"used{i}.txt")
            return {}

        for i, case in enumerate((spend_flag_is_link, canonical_spend_is_link, ledger_flag_is_link, canonical_ledger_is_link)):
            with self.subTest(case=case.__name__):
                self.use_state_root(self.dir / f"root{i}")
                rc, rec, _, _ = self.dispatch(bp, pp, dp, **case(i))
                self.assertEqual(rec.calls, [])
                self.assertEqual(rc, 3, self.out)
                self.assertIn("symlink", self.out)
                self.assertFalse((self.dir / "state" / "watchdog-state.json").exists(), "a process was started")

    def test_bt4_the_state_directory_is_per_user_private_and_ignores_home_and_xdg(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = None   # the real location is computed below, never created
        import pwd
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        saved = {k: os.environ.get(k) for k in ("HOME", "XDG_STATE_HOME")}
        try:
            os.environ.update({"HOME": str(self.dir / "h"), "XDG_STATE_HOME": str(self.dir / "x")})
            self.assertEqual(OR.state_dir(), home / ".local" / "state" / "holdshort" / "grok")  # computed, not created
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        OR.TEST_STATE_ROOT = self.dir / "fresh"
        d = OR.ensure_state_dir()
        self.assertEqual(d, self.dir / "fresh" / "holdshort" / "grok")
        self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
        os.chmod(d, 0o750)
        with self.assertRaisesRegex(OR.LedgerError, "not private"):
            OR.ensure_state_dir()
        os.chmod(d, 0o700)
        OR.TEST_STATE_ROOT = self.dir / "linked"
        (self.dir / "linked" / "holdshort").mkdir(parents=True)
        (self.dir / "linked" / "holdshort" / "grok").symlink_to(d)
        with self.assertRaisesRegex(OR.LedgerError, "symlink"):
            OR.ensure_state_dir()

    def test_bt4_the_spend_ledger_itself_is_never_read_through_a_symlink(self):
        OR = load("openrouter.py")
        call = OR.reserve(self.spend, 1000, 4.5, {})
        OR.settle(self.spend, call, 1000, {})
        link = self.dir / "link.jsonl"
        link.symlink_to(self.spend)
        with self.assertRaisesRegex(OR.LedgerError, "symlink|without following"):
            OR.spent_micro(link)


# ---- BT4 follow-up (2026-12-06): every writer of the spend ledger uses the per-user one. reserve() (and so chat())
# and settle() refuse any other ledger; TEST_STATE_ROOT only moves where the per-user ledger is, it never lifts the check.
class BT4b_OneLedgerForEveryWriter(Base):
    def test_bt4b_reserve_chat_and_settle_refuse_another_ledger(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        other = self.dir / "elsewhere" / "spend.jsonl"
        body = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaisesRegex(OR.LedgerError, "one spend ledger per user"):
            OR.reserve(other, 1000, 4.5, {})
        with self.assertRaisesRegex(OR.LedgerError, "one spend ledger per user"):
            OR.chat(body, PRICE, ledger=other, request_log=self.log, kind="t", label="t")
        self.assertEqual(rec.calls, [])
        self.assertFalse(other.parent.exists(), "something was written next to the other ledger")
        call = OR.reserve(self.spend, 1000, 4.5, {})       # the per-user ledger works
        with self.assertRaisesRegex(OR.LedgerError, "one spend ledger per user"):
            OR.settle(other, call, 0, {})
        OR.settle(self.spend, call, 900, {})
        self.assertEqual(OR.spent_micro(self.spend), 900)

    def test_bt4b_a_symlinked_ledger_is_refused_by_reserve(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        target = self.dir / "target.jsonl"
        target.touch()
        self.spend.symlink_to(target)
        with self.assertRaisesRegex(OR.LedgerError, "symlink"):
            OR.reserve(self.spend, 1000, 4.5, {})
        self.assertEqual(target.read_text(), "")

    def test_bt4b_without_the_hook_another_ledger_is_refused_before_anything_is_created(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = None       # unset: the real per-user location
        real = OR.state_dir()
        existed = os.path.lexists(real)
        with self.assertRaisesRegex(OR.LedgerError, "one spend ledger per user"):
            OR.reserve(self.dir / "spend.jsonl", 1000, 4.5, {})
        self.assertEqual(os.path.lexists(real), existed, "the refusal created the user's state directory")
        self.assertFalse((self.dir / "spend.jsonl").exists())


class GPT1_ReviewOfF07cc92(Base):
    """GPT review of f07cc92: long-context price overrides, a reflected key, hard links, ledger file modes."""

    def models_api(self, model_pricing, endpoint_pricing):
        def get_json(path, auth, timeout=30):
            if path == "/models":
                return {"data": [{"id": MODEL, "pricing": model_pricing}]}
            return {"data": {"endpoints": [{"tag": "xai", "pricing": endpoint_pricing}]}}
        return get_json

    def test_g1_a_price_override_raises_the_bound(self):
        OR = load("openrouter.py")
        base = {"prompt": "0.000001", "completion": "0.000002"}
        dear = dict(base, overrides=[{"min_prompt_tokens": 200000, "prompt": "0.000004", "completion": "0.000008"}])
        for label, model_p, ep_p in (("model override", dear, base), ("endpoint override", base, dear)):
            with self.subTest(label):
                OR._get_json = self.models_api(model_p, ep_p)
                got = OR.live_prices([MODEL])[MODEL]
                self.assertEqual((got["input-per-mtok"], got["output-per-mtok"]), (4.0, 8.0),
                                 "the reservation price ignores a dearer conditional tier")

    def test_g1_an_override_that_cannot_be_read_fails_closed(self):
        OR = load("openrouter.py")
        base = {"prompt": "0.000001", "completion": "0.000002"}
        for bad in ([{"when": {"prompt_tokens": {"gte": 1}}}], ["x"], 3, [{"prompt": "nan"}], [{"prompt": "-1"}]):
            with self.subTest(bad=bad):
                OR._get_json = self.models_api(dict(base, overrides=bad), base)
                with self.assertRaises(ValueError):
                    OR.live_prices([MODEL])

    def test_g2_a_key_echoed_in_an_http_error_body_is_never_persisted(self):
        OR = load("openrouter.py")
        body = f"Authorization: Bearer {DUMMY} rejected; key {DUMMY}".encode()
        err = urllib.error.HTTPError("https://openrouter.ai/api/v1/chat/completions", 401, "Unauthorized", http.client.HTTPMessage(),
                                     io.BytesIO(body))
        OR.OPENER_FACTORY = Recorder(error=err).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertEqual(r["status"], 401)
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        for where, text in (("returned result", json.dumps(r)), ("spend ledger", self.spend.read_text()),
                            ("request log", self.log.read_text())):
            self.assertNotIn(DUMMY, text, f"the key reached the {where}")

    def test_g3_a_hard_link_to_a_file_outside_the_workspace_is_not_written_through(self):
        A = load("apply_files.py")
        outside = self.dir / "important.txt"
        outside.write_text("original data\n", encoding="utf-8")
        (self.ws / "txncli").mkdir()
        os.link(outside, self.ws / "txncli" / "a.py")
        written, discarded = A.apply(self.brief(), "=== FILE: txncli/a.py ===\noverwritten\n=== END FILE ===\n")
        self.assertEqual(outside.read_text(encoding="utf-8"), "original data\n", "the outside file was overwritten")
        self.assertEqual((written, discarded), (["txncli/a.py"], []))
        self.assertEqual((self.ws / "txncli" / "a.py").read_text(encoding="utf-8"), "overwritten\n")

    def test_g4_an_existing_ledger_file_readable_by_others_is_refused(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        for name in ("spend.jsonl", "spend.jsonl.head", "spend.jsonl.lock"):
            with self.subTest(name):
                f = self.canon / name
                f.write_text("", encoding="utf-8")
                os.chmod(f, 0o644)
                led, prob = OR.spend_ledger_problem()
                self.assertIsNone(led)
                self.assertIn("0600", prob or "")
                f.unlink()

    def test_g4_a_replay_ledger_or_request_log_readable_by_others_refuses_before_sending(self):
        bp, pp, dp, _ = self.decided()
        for f in (self.used, self.log):
            with self.subTest(f.name):
                f.write_text("", encoding="utf-8")
                os.chmod(f, 0o640)
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, rec.calls), (3, []), self.out)
                self.assertIn("0600", self.out)
                f.unlink()


class GPT2_ReviewOfDe8987a(Base):
    """GPT review of de8987a: a per-request charge (pricing.request) was not in the reservation."""

    def models_api(self, model_pricing, endpoint_pricing):
        def get_json(path, auth, timeout=30):
            if path == "/models":
                return {"data": [{"id": MODEL, "pricing": model_pricing}]}
            return {"data": {"endpoints": [{"tag": "xai", "pricing": endpoint_pricing}]}}
        return get_json

    def test_g5_a_request_charge_is_part_of_the_bound(self):
        OR = load("openrouter.py")
        base = {"prompt": "0.000001", "completion": "0.000002", "request": "0", "image": "0"}
        for label, mp, ep in (("model", dict(base, request="0.10"), base), ("endpoint", base, dict(base, request="0.10")),
                              ("override", dict(base, overrides=[{"request": "0.10"}]), base)):
            with self.subTest(label):
                OR._get_json = self.models_api(mp, ep)
                got = OR.live_prices([MODEL])[MODEL]
                self.assertEqual(got.get("request-usd"), 0.1)
                self.assertGreaterEqual(OR.worst_case_micro(2100, 2000, got), 125_000,
                                        "a $0.10 per-request charge is not in the worst case")

    def test_g5_dearer_reasoning_or_cache_write_prices_raise_the_bound(self):
        OR = load("openrouter.py")
        base = {"prompt": "0.000001", "completion": "0.000002"}
        OR._get_json = self.models_api(dict(base, internal_reasoning="0.000009", input_cache_write="0.000003"), base)
        got = OR.live_prices([MODEL])[MODEL]
        self.assertEqual((got["input-per-mtok"], got["output-per-mtok"]), (3.0, 9.0))

    def test_g5_an_unreadable_request_charge_fails_closed(self):
        OR = load("openrouter.py")
        for bad in ("nan", "-1", "x", [1]):
            with self.subTest(bad=bad):
                OR._get_json = self.models_api({"prompt": "0.000001", "completion": "0.000002", "request": bad},
                                               {"prompt": "0.000001", "completion": "0.000002"})
                with self.assertRaises((ValueError, TypeError)):
                    OR.live_prices([MODEL])
        for bad in (-1, float("nan"), True, "0.1"):
            with self.subTest(snapshot=bad):
                with self.assertRaises(OR.BudgetError):
                    OR.worst_case_micro(10, 10, dict(PRICE, **{"request-usd": bad}))

    def test_g5_a_live_request_charge_above_the_snapshot_refuses(self):
        OR = load("openrouter.py")
        OR.live_prices = lambda ids: {MODEL: dict(PRICE, **{"request-usd": 0.1})}
        self.assertIn("request-usd", OR.live_price_problem(MODEL, dict(PRICE)) or "")
        self.assertIsNone(OR.live_price_problem(MODEL, dict(PRICE, **{"request-usd": 0.1})))

    def test_g5_chat_reserves_and_settles_the_request_charge(self):
        OR = load("openrouter.py")
        price = dict(PRICE, **{"request-usd": 0.1})
        usage = {"prompt_tokens": 10, "completion_tokens": 10}          # no usage.cost: tokens x price
        OR.OPENER_FACTORY = Recorder(payload=reply(usage=usage)).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, price,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertGreaterEqual(r["worst-case-micro"], 125_000)
        self.assertGreaterEqual(r["cost-micro"], 100_000, "settlement left out the request charge")
        self.assertLessEqual(r["cost-micro"], r["worst-case-micro"])


class BT191_SettleOnIdentityMismatch(Base):
    """#191's break test on e761da9: a wrong model or provider settled at the xAI worst case even when the reply's
    usage proved a higher cost."""

    PRICE = {"input-per-mtok": 3, "output-per-mtok": 15}

    def test_bt191_a_mismatched_reply_settles_at_no_less_than_its_proven_cost(self):
        OR = load("openrouter.py")
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": 5.0}
        cost, src = OR.settlement(200, {"usage": usage}, self.PRICE, 5625, 100, False)
        self.assertEqual(cost, 5_000_000, src)
        self.assertIn("not the requested one", src)
        # tokens x price above the worst case, no usage.cost
        cost, _ = OR.settlement(200, {"usage": {"prompt_tokens": 10_000, "completion_tokens": 0}}, self.PRICE, 5625, 100,
                                False)
        self.assertEqual(cost, 30_000)

    def test_bt191_a_mismatched_reply_never_settles_below_the_worst_case(self):
        OR = load("openrouter.py")
        for usage in ({"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.000001}, None, {"cost": "x"},
                      {"prompt_tokens": 1, "completion_tokens": 1, "cost": float("nan")}, {"prompt_tokens": -1}):
            with self.subTest(usage=usage):
                doc = {} if usage is None else {"usage": usage}
                cost, src = OR.settlement(200, doc, self.PRICE, 5625, 100, False)
                self.assertEqual(cost, 5625, src)

    def test_bt191_chat_books_a_dearer_mismatched_reply_at_its_reported_cost(self):
        OR = load("openrouter.py")
        doc = reply(provider="SomeoneElse", usage={"prompt_tokens": 10, "completion_tokens": 10, "cost": 2.0})
        OR.OPENER_FACTORY = Recorder(payload=doc).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertFalse(r["identity-ok"])
        self.assertEqual(r["cost-micro"], 2_000_000)
        self.assertEqual(OR.spent_micro(self.spend), 2_000_000)


class GPT3_ReviewOfE761da9(Base):
    """GPT review of e761da9 (code unchanged at b4023f9): cache-read price, workspace-ancestor symlink swap,
    a key echoed in a successful reply."""

    def models_api(self, model_pricing, endpoint_pricing):
        def get_json(path, auth, timeout=30):
            if path == "/models":
                return {"data": [{"id": MODEL, "pricing": model_pricing}]}
            return {"data": {"endpoints": [{"tag": "xai", "pricing": endpoint_pricing}]}}
        return get_json

    def test_g6_cache_read_and_every_dimension_of_an_override_raise_the_bound(self):
        OR = load("openrouter.py")
        base = {"prompt": "0.000001", "completion": "0.000002"}
        for label, mp in (("cache read", dict(base, input_cache_read="0.00002")),
                          ("override cache read", dict(base, overrides=[{"input_cache_read": "0.00002"}])),
                          ("override cache write", dict(base, overrides=[{"input_cache_write": "0.00002"}]))):
            with self.subTest(label):
                OR._get_json = self.models_api(mp, base)
                self.assertEqual(OR.live_prices([MODEL])[MODEL]["input-per-mtok"], 20.0)
        OR._get_json = self.models_api(dict(base, overrides=[{"internal_reasoning": "0.00003"}]), base)
        self.assertEqual(OR.live_prices([MODEL])[MODEL]["output-per-mtok"], 30.0)
        OR._get_json = self.models_api(dict(base, input_cache_read="nan"), base)
        with self.assertRaises(ValueError):
            OR.live_prices([MODEL])

    def test_g7_an_ancestor_symlink_swapped_after_the_check_cannot_redirect_the_write(self):
        A = load("apply_files.py")
        real, other = self.dir / "real", self.dir / "other"
        for d in (real, other):
            (d / "ws" / "txncli").mkdir(parents=True)
        link = self.dir / "link"
        link.symlink_to(real)
        orig = A.path_problem

        def swapping(ws, rel, effects):
            prob = orig(ws, rel, effects)
            link.unlink()
            link.symlink_to(other)
            return prob
        A.path_problem = swapping
        written, discarded = A.apply(self.brief(workspace=str(link / "ws")), "=== FILE: txncli/a.py ===\nx = 1\n=== END FILE ===\n")
        self.assertEqual(list((other / "ws" / "txncli").iterdir()), [], "the write followed the swapped ancestor symlink")
        self.assertEqual(written, ["txncli/a.py"])
        self.assertTrue((real / "ws" / "txncli" / "a.py").is_file())

    def test_g8_a_key_echoed_in_a_successful_reply_is_not_returned(self):
        OR = load("openrouter.py")
        code = 'headers = {"Authorization": "Bearer " + token}'
        doc = reply(content=f"=== FILE: txncli/a.py ===\nkey = '{DUMMY}'\n{code}\n=== END FILE ===")
        OR.OPENER_FACTORY = Recorder(payload=doc).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        text = json.dumps(r)
        self.assertNotIn(DUMMY, text, "the key reached the returned result (response.json)")
        self.assertIn(code, OR.content_of(r["response"]), "model code that merely says Bearer was altered")



class BT187_BreakTestOf4addb7d(Base):
    """Break test of 4addb7d (hypotheses from a fresh reviewer, each reproduced here first)."""

    P = {"input-per-mtok": 3, "output-per-mtok": 15}

    def chat_with(self, payload=None, error=None, price=None, mt=100):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=payload, error=error).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": mt}, price or PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        return OR, r

    # H1/H2: one readable proof is enough; an unreadable sibling field never lowers the settlement below it
    def test_h1_a_valid_cost_without_token_counts_is_still_proof(self):
        OR = load("openrouter.py")
        for usage in ({"cost": 3.0}, {"cost": 3.0, "prompt_tokens": None}, {"cost": 3.0, "prompt_tokens": -1}):
            for ok in (True, False):
                with self.subTest(usage=usage, identity_ok=ok):
                    cost, src = OR.settlement(200, {"usage": usage}, self.P, 56250, 2000, ok)
                    self.assertEqual(cost, 3_000_000, src)

    def test_h2_valid_tokens_with_an_invalid_cost_are_still_proof(self):
        OR = load("openrouter.py")
        usage = {"prompt_tokens": 5000, "completion_tokens": 50000, "cost": "3.0"}
        for ok in (True, False):
            cost, src = OR.settlement(200, {"usage": usage}, self.P, 56250, 2000, ok)
            self.assertEqual(cost, 765_000, src)

    # H3: absurd numbers are not proof, and never crash the settlement or the ledger
    def test_h3_huge_numbers_in_usage_settle_and_keep_the_ledger_readable(self):
        for case, usage in enumerate(({"prompt_tokens": 1, "completion_tokens": 1, "cost": 10 ** 309},
                                      {"prompt_tokens": 10 ** 5000, "completion_tokens": 1},
                                      {"prompt_tokens": 1, "completion_tokens": 10 ** 30,
                                       "completion_tokens_details": {"reasoning_tokens": 10 ** 40}})):
            with self.subTest(case=case):
                self.spend.unlink(missing_ok=True)
                Path(str(self.spend) + ".head").unlink(missing_ok=True)
                OR, r = self.chat_with(payload=reply(usage=usage))
                self.assertEqual(r["cost-micro"], r["worst-case-micro"])
                self.assertEqual([e["entry"] for e in OR.read_ledger(self.spend)], ["reserve", "settle"])

    # H4: redaction of a deeply nested reply never aborts between the paid call and its settlement
    def test_h4_deeply_nested_values_are_redacted_without_recursion(self):
        OR = load("openrouter.py")
        deep = DUMMY
        for _ in range(5000):
            deep = {"a": [deep]}
        out = OR._redact_key(deep)
        for _ in range(5000):
            out = out["a"][0]
        self.assertEqual(out, "[REDACTED]")

    # H9: a key that straddles the error-body cut never leaks a prefix
    def test_h9_a_key_across_the_error_body_cut_is_not_leaked(self):
        for pad in (4080, 4090, 4095):
            with self.subTest(pad=pad):
                body = ("x" * pad + '{"echo":"' + DUMMY + '"}').encode()
                err = urllib.error.HTTPError("https://openrouter.ai/api/v1/chat/completions", 401, "U",
                                             http.client.HTTPMessage(), io.BytesIO(body))
                _, r = self.chat_with(error=err)
                self.assertNotIn(DUMMY[:6], r["error"] or "")

    # H11: a corrupt ledger is a LedgerError (a refusal), never a crash
    def test_h11_undecodable_or_non_object_ledger_lines_fail_closed_as_ledger_errors(self):
        OR = load("openrouter.py")
        for raw in (b"\xff\n", b"[1]\n", b"7\n"):
            with self.subTest(raw=raw):
                fd = os.open(self.spend, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.write(fd, raw)
                os.close(fd)
                with self.assertRaises(OR.LedgerError):
                    OR.spent_micro(self.spend)

    # H20: a request-log failure after the paid call keeps the reply
    def test_h20_a_failing_request_log_after_the_call_does_not_lose_the_reply(self):
        OR = load("openrouter.py")
        orig, calls = OR._log, []

        def log(path, entry, *rest):
            calls.append(entry)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return orig(path, entry, *rest)
        OR._log = log
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertEqual(r["status"], 200)
        self.assertEqual([e["entry"] for e in OR.read_ledger(self.spend)], ["reserve", "settle"])

    # H18: the price bound is rounded up, never down
    def test_h18_live_prices_round_the_bound_up(self):
        OR = load("openrouter.py")
        pr = {"prompt": "0.0000000123454", "completion": "0.0000000123454"}
        OR._get_json = lambda path, auth, timeout=30: ({"data": [{"id": MODEL, "pricing": pr}]} if path == "/models"
                                                       else {"data": {"endpoints": [{"tag": "xai", "pricing": pr}]}})
        got = OR.live_prices([MODEL])[MODEL]
        self.assertGreaterEqual(got["input-per-mtok"], 0.0123454)
        self.assertGreaterEqual(got["output-per-mtok"], 0.0123454)

    # H19: a parent of the state directory that others can write is refused
    def test_h19_a_group_or_world_writable_state_parent_is_refused(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        os.chmod(self.canon.parent, 0o777)
        led, prob = OR.spend_ledger_problem()
        self.assertIsNone(led)
        self.assertIn("writable", prob or "")

    # H15: a reasoning budget the worst case does not cover is refused before anything is sent
    def test_h15_a_reasoning_budget_at_or_above_max_tokens_is_refused(self):
        p = self.real_policy()
        p["profiles"][0]["request-params"] = {"reasoning": {"max_tokens": 10 ** 6}, "temperature": 0}
        bp, pp, dp, _ = self.decided(policy=p)
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("reasoning", self.out)

    # H7: the report never writes model content through a symlink
    def test_h7_report_real_does_not_write_through_a_symlink(self):
        D = load("dispatch.py")
        target = self.dir / "victim.txt"
        target.write_text("keep\n", encoding="utf-8")
        state = self.dir / "st"
        state.mkdir()
        (state / "response-content.txt").symlink_to(target)
        resp = self.dir / "response.json"
        write_record(resp, json.dumps({"status": 200, "identity-ok": True, "response": reply(), "model-reported": MODEL,
                                    "provider-reported": "xAI", "prompt-tokens": 1, "completion-tokens": 1,
                                    "reasoning-tokens": None, "cost-usd": 0.0, "cost-source": "t", "settled": True}),
                                   encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            D.report_real(SimpleNamespace(state_dir=state), 0, resp)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    # H10: an unusable file name is discarded, and the files after it are still written
    def test_h10_a_nul_or_overlong_name_is_discarded_not_fatal(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        reply_text = ("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ===\n"
                      "=== FILE: txncli/b\x00c.py ===\nb = 1\n=== END FILE ===\n"
                      "=== FILE: txncli/" + "b" * 300 + ".py ===\nc = 1\n=== END FILE ===\n"
                      "=== FILE: txncli/z.py ===\nz = 1\n=== END FILE ===\n")
        written, discarded = A.apply(self.brief(), reply_text)
        self.assertEqual(written, ["txncli/a.py", "txncli/z.py"])
        self.assertEqual(len(discarded), 2)



class GPT5_ReviewOfE0d53ff(Base):
    """GPT review of e0d53ff: the request log could be a protected state file (M1); plus two coverage gaps it named."""

    def test_m1_a_request_log_that_is_a_protected_state_file_is_refused_before_anything_starts(self):
        bp, pp, dp, _ = self.decided()
        for name in ("spend.jsonl", "spend.jsonl.head", "spend.jsonl.lock", "decisions-used.txt",
                     "decisions-used.txt.lock", "decisions-used.txt.auth", "decisions-used.txt.auth.lock"):
            with self.subTest(name):
                self.log = self.canon / name
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, rec.calls), (3, []), self.out)
                self.assertIn("request log", self.out)
                self.assertFalse((self.dir / "state").exists() and any((self.dir / "state").glob("dispatch-*")),
                                 "a child hand-off was issued")

    def test_m1_a_hard_link_to_a_protected_state_file_is_refused(self):
        # GPT on 166d941 (P2): realpath() does not see a hard link, so an alias elsewhere let the request log append
        # JSONL to a ledger's inode. Every protected file is linked from outside the state directory and given as the log
        aliases = self.dir / "aliases"
        aliases.mkdir(mode=0o700)
        # #185 (46fa979) locks the replay ledger and its .auth on the files themselves: no .lock files exist to alias
        for i, name in enumerate(("spend.jsonl", "spend.jsonl.head", "spend.jsonl.lock", "decisions-used.txt",
                                  "decisions-used.txt.auth")):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{i}")  # each case on its own fresh ledgers
                bp, pp, dp, _ = self.decided()
                rc, _, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual(rc, 0, self.out)
                target = self.canon / name
                self.assertTrue(target.is_file(), f"the dispatch did not create {name}; the probe is blind")
                before = target.read_bytes()
                self.log = aliases / f"log-{i}.jsonl"
                os.link(target, self.log)
                bp, pp, dp, _ = self.decided(self.brief(estimatedTokens=16001))  # a fresh decision
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, rec.calls), (3, []), self.out)
                self.assertIn("request log", self.out)
                self.assertEqual(target.read_bytes(), before, f"{name} changed")

    def test_m1_control_a_separate_request_log_outside_the_state_directory_still_works(self):
        logs = self.dir / "logs"
        logs.mkdir(mode=0o700)
        self.log = logs / "requests.jsonl"
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)
        self.assertTrue(self.log.read_text().strip())

    def test_coverage_the_real_opener_ignores_proxy_environment_variables(self):
        OR = load("openrouter.py")
        seen = []
        orig = urllib.request.HTTPSHandler.https_open

        def https_open(handler, req):
            seen.append(req.host)
            r = urllib.response.addinfourl(io.BytesIO(b'{"data": []}'), http.client.HTTPMessage(), req.full_url, 200)
            r.msg = "OK"
            return r
        keys = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
        saved = {k: os.environ.get(k) for k in keys}
        urllib.request.HTTPSHandler.https_open = https_open
        try:
            os.environ.update({k: "http://127.0.0.1:9" for k in keys})
            OR._get_json("/models", auth=False)
            urllib.request.build_opener().open("https://openrouter.ai/api/v1/models")  # control: a default opener
        finally:
            urllib.request.HTTPSHandler.https_open = orig
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(seen[0], "openrouter.ai", "the real opener went through the proxy")
        self.assertEqual(seen[1], "127.0.0.1:9", "control: a default opener should use the proxy (probe is blind)")

    def test_coverage_both_reasoning_conventions_settle_at_no_less_than_the_billed_tokens(self):
        OR = load("openrouter.py")
        price = {"input-per-mtok": 1, "output-per-mtok": 1}
        included = {"prompt_tokens": 0, "completion_tokens": 1000, "completion_tokens_details": {"reasoning_tokens": 400}}
        separate = {"prompt_tokens": 0, "completion_tokens": 100, "completion_tokens_details": {"reasoning_tokens": 400}}
        # with no usage.cost, reasoning is added on top of completion under either convention: an upper bound
        # (break test of 5f57d23, H5: under the separate convention ct >= rt was undercounted before)
        self.assertEqual(OR.settlement(200, {"usage": included}, price, 1, 1, True)[0], 1400)
        self.assertEqual(OR.settlement(200, {"usage": separate}, price, 1, 1, True)[0], 500)
        # with a usage.cost, reasoning is kept inside completion only when total_tokens proves that convention
        # (GPT review of aa4e45d, F3); with no total the conventions are ambiguous and it is counted on top
        self.assertEqual(OR.settlement(200, {"usage": {**included, "cost": 0.0001, "total_tokens": 1000}},
                                       price, 1, 1, True)[0], 1000)
        self.assertEqual(OR.settlement(200, {"usage": {**included, "cost": 0.0001}}, price, 1, 1, True)[0], 1400)



class BT187_BreakTestOfBfc09fa(Base):
    """Break test of bfc09fa (hypotheses from a fresh reviewer, each reproduced here first)."""

    def chat_with(self, payload=None, error=None, price=None, mt=100, request_log=None):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=payload, error=error).factory
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": mt}, price or PRICE,
                    ledger=self.spend, request_log=request_log or self.log, kind="t", label="t")
        return OR, r

    def http_error(self, body: bytes, code=500):
        return urllib.error.HTTPError("https://openrouter.ai/api/v1/chat/completions", code, "E",
                                      http.client.HTTPMessage(), io.BytesIO(body))

    # H1: a reply the ledger cannot encode (lone surrogate) still settles, at no less than its proven cost
    def test_h1_a_lone_surrogate_in_the_reply_still_settles_at_the_proven_cost(self):
        doc = reply(usage={"prompt_tokens": 10, "completion_tokens": 10, "cost": 3.0})
        doc["id"] = "\ud800"
        OR, r = self.chat_with(payload=doc)
        # the reply is dropped, but its readable $3 usage.cost is still booked (GPT review round 14, F1)
        self.assertGreaterEqual(OR.spent_micro(self.spend), max(r["worst-case-micro"], 3_000_000))
        self.assertEqual([e["entry"] for e in OR.read_ledger(self.spend)], ["reserve", "settle"])

    # H2: server text with Unicode line separators never breaks the ledger's line structure
    def test_h2_unicode_line_separators_in_server_text_keep_the_ledger_readable(self):
        for case, kw in enumerate(({"error": "upstream\u0085failed"}, {"id": "gen x"}, {"model": "m "})):
            with self.subTest(case=case):
                self.spend.unlink(missing_ok=True)
                Path(str(self.spend) + ".head").unlink(missing_ok=True)
                if "error" in kw:
                    OR, _ = self.chat_with(error=self.http_error(kw["error"].encode()))
                else:
                    doc = reply()
                    doc.update(kw)
                    OR, _ = self.chat_with(payload=doc)
                self.assertEqual([e["entry"] for e in OR.read_ledger(self.spend)], ["reserve", "settle"])

    # H3: multibyte padding moves the byte limit inside the kept text; no key prefix may survive there
    def test_h3_a_key_at_the_read_limit_after_multibyte_text_is_not_leaked(self):
        for pad in (3060, 3065, 3069):
            with self.subTest(pad=pad):
                body = ("\U0001F600" * pad + "key=" + DUMMY + " tail").encode()
                _, r = self.chat_with(error=self.http_error(body))
                self.assertNotIn(DUMMY[:6], r["error"] or "")

    # H4: an unreadable reasoning count makes the usage incomplete: never below the worst case
    def test_h4_an_unreadable_reasoning_count_never_settles_below_the_worst_case(self):
        OR = load("openrouter.py")
        p = {"input-per-mtok": 3, "output-per-mtok": 15}
        for bad in (5000.0, "5000", -1, 10 ** 13, None, [1]):
            with self.subTest(bad=bad):
                details = [1] if bad == [1] else {"reasoning_tokens": bad}
                usage = {"prompt_tokens": 10, "completion_tokens": 10, "completion_tokens_details": details}
                cost, src = OR.settlement(200, {"usage": usage}, p, 26573, 100, True)
                if bad is None:
                    self.assertEqual(cost, 180, src)  # an explicit null is "not reported", not unreadable
                else:
                    self.assertGreaterEqual(cost, 26573, src)

    # H5/H6: a request log that is a hard link to (or another name of) a protected file is refused, before any send
    def test_h5_a_request_log_hard_linked_to_a_protected_file_is_refused_before_sending(self):
        bp, pp, dp, _ = self.decided()
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        c = OR.reserve(self.spend, 1000, 4.5, {})
        OR.settle(self.spend, c, 1000, {})
        for name in ("spend.jsonl", "spend.jsonl.head"):
            with self.subTest(name):
                self.log = self.dir / f"mylog-{name}"
                os.link(self.canon / name, self.log)
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, rec.calls), (3, []), self.out)
                self.assertIn("request log", self.out)
                self.log.unlink()

    def test_h5_chat_never_appends_its_log_to_the_ledger_even_if_linked_after_the_check(self):
        OR = load("openrouter.py")
        c = OR.reserve(self.spend, 1000, 4.5, {})
        OR.settle(self.spend, c, 1000, {})
        link = self.dir / "late-link.jsonl"
        os.link(self.spend, link)  # created after any dispatch-level check, as a racing process would
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.BudgetError):
            OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=link, kind="t", label="t")
        self.assertEqual(rec.calls, [], "the request was sent with the log pointing at the ledger")
        OR.spent_micro(self.spend)  # still readable

    def test_h5_a_ledger_failure_after_the_send_is_not_reported_as_a_pre_send_refusal(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        orig = OR.settle
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OR.LedgerError("disk"))
        try:
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t")
        except OR.BudgetError:
            self.fail("a failure after the paid call surfaced as a refusal (BudgetError)")
        finally:
            OR.settle = orig
        self.assertFalse(r["settled"])
        self.assertIn("disk", r["error"])

    # H7: content the parent cannot encode still yields a report and no leftover temp file
    def test_h7_report_real_survives_unencodable_content(self):
        D = load("dispatch.py")
        state = self.dir / "st"
        state.mkdir()
        resp = self.dir / "response.json"
        doc = reply(content="x\ud800y")
        write_record(resp, json.dumps({"status": 200, "identity-ok": True, "response": doc, "model-reported": MODEL,
                                    "provider-reported": "xAI", "prompt-tokens": 1, "completion-tokens": 1,
                                    "reasoning-tokens": None, "cost-usd": 0.0, "cost-source": "t", "settled": True}),
                                   encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = D.report_real(SimpleNamespace(state_dir=state), 0, resp)
        self.assertEqual(rc, 0)
        # no temporary file left. Adapted on merging c2554df: this branch publishes a verified reply as a bundle in the
        # attempt's directory (only with its decision), never a shared-name manifest; here only the readable copy
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["response-content.txt"])

    # H8: a block apply_files cannot encode is discarded; permittedEffects must be a list of strings
    def test_h8_apply_files_discards_unencodable_blocks_and_refuses_a_string_effects(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        reply_text = ("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ===\n"
                      "=== FILE: txncli/b.py ===\nb = '\ud800'\n=== END FILE ===\n"
                      "=== FILE: txncli/z.py ===\nz = 1\n=== END FILE ===\n")
        written, discarded = A.apply(self.brief(), reply_text)
        self.assertEqual(written, ["txncli/a.py", "txncli/z.py"])
        self.assertEqual([d[0] for d in discarded], ["txncli/b.py"])
        written, discarded = A.apply(self.brief(permittedEffects="txncli/a.py"), "=== FILE: t ===\nx\n=== END FILE ===\n")
        self.assertEqual(written, [])

    # H9: a reply nested past the parser's limit settles at the worst case instead of escaping chat()
    def test_h9_a_reply_too_deep_to_parse_settles_at_the_worst_case(self):
        OR = load("openrouter.py")

        class Deep(FakeResp):
            def read(self, n=-1):
                return b"[" * 200000 + b"]" * 200000
        rec = Recorder()
        rec.open = lambda req, timeout=None: Deep(200, {})
        OR.OPENER_FACTORY = lambda: rec
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])



class BT_BreakTestOf3d215f8(Base):
    """Break test of 3d215f8 (fresh-reader contract probes), real side, after the merge of #187's da52177."""

    RECORD = {"status": 200, "identity-ok": True, "model-reported": MODEL, "provider-reported": "xAI",
              "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": 0, "cost-usd": 0.0123,
              "cost-source": "usage.cost", "worst-case-usd": 0.08, "settled": True}

    def test_h2_a_lone_surrogate_in_a_record_never_crashes_the_report(self):
        # report_real encoded content strictly: a lone surrogate raised UnicodeEncodeError after the paid call
        D = load("dispatch.py")
        st = self.dir / "sth2"
        st.mkdir()
        for finish, want in (("length", 7), ("stop", 0)):
            with self.subTest(finish=finish):
                resp = st / f"r-{finish}.json"
                write_record(resp, json.dumps(dict(self.RECORD, response={"choices": [
                    {"finish_reason": finish, "message": {"content": "cut \ud800"}}]})))
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp), want)
                self.assertIn("cost $0.012300", buf.getvalue())  # the report reached its cost line

    def test_h2_a_lone_surrogate_reply_end_to_end_is_unverified_not_a_crash(self):
        doc = reply(content="cut \ud800")
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp, rec=Recorder(payload=doc))
        self.assertEqual((rc, len(rec.calls)), (5, 1), self.out)

    def test_h3_a_settlement_failure_after_the_send_is_not_a_budget_refusal(self):
        # LedgerError is a BudgetError: a settle() failure after the send was reported "REFUSED in child (budget)",
        # exit 6, although the request had gone out
        bp, pp, dp, _ = self.decided()
        head = self.spend.with_name(self.spend.name + ".head")

        class Corrupting(Recorder):  # the head stops matching while the call is in flight
            def open(rec, req, timeout=None):
                head.write_text("0" * 64 + "\n")
                return super().open(req, timeout)
        rc, rec, _, _ = self.dispatch(bp, pp, dp, rec=Corrupting(payload=reply()))
        self.assertEqual((rc, len(rec.calls)), (5, 1), self.out)
        self.assertNotIn("REFUSED", self.out)
        self.assertIn("NOT settled", self.out)
        self.assertFalse((self.dir / "state" / "response-content.txt").exists())
        self.assertTrue((self.dir / "state" / "response-content.UNVERIFIED.txt").exists())

    def test_h3b_a_log_alias_made_during_the_send_is_not_a_budget_refusal(self):
        # chat() checks the opened log against the ledger files before each write and raises LedgerError; after the
        # send that escaped the best-effort handler, and the child recorded the sent, settled call as a refusal
        bp, pp, dp, _ = self.decided()
        log = self.log

        class Linking(Recorder):  # after the request was logged, the log name becomes a hard link to the ledger
            def open(rec, req, timeout=None):
                os.unlink(log)
                os.link(self.spend, log)
                return super().open(req, timeout)
        rc, rec, D, OR = self.dispatch(bp, pp, dp, rec=Linking(payload=reply()))
        self.assertEqual(len(rec.calls), 1)
        self.assertNotIn("REFUSED", self.out)
        self.assertEqual(rc, 0, self.out)
        OR._verify(self.spend)  # the ledger is intact: nothing was appended through the alias

    def test_h8_a_failed_dispatch_leaves_no_earlier_success_content_beside_it(self):
        # an INCOMPLETE or UNVERIFIED dispatch left an earlier decision's response-content.txt in the state dir,
        # where apply_files.py would take it
        bp, pp, dp, _ = self.decided()
        rc1, *_ = self.dispatch(bp, pp, dp)
        self.assertEqual(rc1, 0, self.out)
        for i, finish in enumerate(("length", "content_filter")):
            with self.subTest(finish=finish):
                self.assertTrue((self.dir / "state" / "response-content.txt").exists() or i > 0)
                doc = reply()
                doc["choices"][0]["finish_reason"] = finish
                bp, pp, dp, _ = self.decided(self.brief(estimatedTokens=16001 + i))
                rc, *_ = self.dispatch(bp, pp, dp, rec=Recorder(payload=doc))
                self.assertIn(rc, (5, 7), self.out)
                self.assertFalse((self.dir / "state" / "response-content.txt").exists())


class GPT7_ReviewOfDa52177(Base):
    """GPT review of da52177: a writable state root (F1); an OSError while settling after the send (F2)."""

    def test_f1_a_group_or_world_writable_state_root_is_refused(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        for mode in (0o777, 0o775, 0o757):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.state_root, mode)
                led, prob = OR.spend_ledger_problem()
                self.assertIsNone(led)
                self.assertIn("writable", prob or "")
        os.chmod(self.state_root, 0o755)
        led, prob = OR.spend_ledger_problem()
        self.assertIsNotNone(led, f"control: a 0755 state root is fine ({prob})")

    def test_f1_a_symlinked_state_root_is_refused(self):
        OR = load("openrouter.py")
        real = self.dir / "real-root"
        real.mkdir(mode=0o700)
        link = self.dir / "linked-root"
        link.symlink_to(real)
        OR.TEST_STATE_ROOT = link
        led, prob = OR.spend_ledger_problem()
        self.assertIsNone(led)
        self.assertIn("symlink", prob or "")

    def test_f1_the_real_home_path_checks_home_and_dot_local_too(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = None
        home = self.dir / "home"
        home.mkdir(mode=0o700)
        OR._home = lambda: home
        self.assertIsNone(OR.spend_ledger_problem()[1], "control: a fresh private home is fine")
        for target, mode in ((home / ".local", 0o777), (home, 0o775)):
            with self.subTest(str(target.name), mode=oct(mode)):
                old = os.stat(target).st_mode
                os.chmod(target, mode)
                try:
                    led, prob = OR.spend_ledger_problem()
                finally:
                    os.chmod(target, old)
                self.assertIsNone(led)
                self.assertIn("writable", prob or "")

    def test_f2_an_oserror_while_settling_after_the_send_keeps_the_reply(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        orig = OR.settle
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        try:
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t")
        except OSError:
            self.fail("an OSError after the paid call escaped chat(): the reply would be lost")
        finally:
            OR.settle = orig
        self.assertFalse(r["settled"])
        self.assertIn("No space left", r["error"])
        self.assertEqual(OR.content_of(r["response"]), OR.content_of(reply()))


def _hi(mt=100):
    return {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": mt}


class BT187_BreakTestOf5f57d23(Base):
    """Break test of 5f57d23: fresh-reader contract hypotheses, each reproduced red first."""

    def _chat(self, OR, rec, **kw):
        OR.OPENER_FACTORY = rec.factory
        return OR.chat(_hi(), PRICE, ledger=self.spend, request_log=kw.pop("log", self.log), kind="t", label="t", **kw)

    # H1: a ledger-guard failure while logging after the send must not turn a paid reply into a refusal
    def test_h1_a_log_failure_after_the_send_never_loses_the_reply(self):
        def relink(_):
            os.unlink(self.log)
            os.link(self.spend, self.log)

        def loosen(_):
            os.chmod(self.state_root, 0o775)
        for name, hook in (("log hard-linked to the ledger", relink), ("state root made group-writable", loosen)):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{len(name)}")
                OR = load("openrouter.py")
                OR.TEST_STATE_ROOT = self.state_root
                rec = Recorder(payload=reply())
                inner = rec.open

                def opened(req, timeout=None, inner=inner, hook=hook):
                    hook(req)
                    return inner(req, timeout)
                rec.open = opened
                try:
                    r = self._chat(OR, rec)
                except OR.BudgetError as exc:
                    self.fail(f"a paid call surfaced as a refusal: {exc}")
                self.assertEqual(len(rec.calls), 1)
                self.assertEqual(OR.content_of(r["response"]), OR.content_of(reply()))
                os.chmod(self.state_root, 0o755)

    # H2: a request log that cannot be opened refuses before the reservation, and nothing is held
    def test_h2_an_unusable_request_log_refuses_before_reserving(self):
        OR = load("openrouter.py")
        blocker = self.dir / "a-file"
        blocker.write_text("x")
        rec = Recorder(payload=reply())
        with self.assertRaises(OR.BudgetError):
            self._chat(OR, rec, log=blocker / "req.jsonl")
        self.assertEqual(rec.calls, [])
        self.assertEqual(OR.spent_micro(self.spend), 0, "the worst case stays reserved for a request never sent")

    def test_h2_a_log_write_failing_after_the_reservation_releases_it(self):
        OR = load("openrouter.py")
        orig = OR._write_log
        OR._write_log = lambda fd, entry: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        rec = Recorder(payload=reply())
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR, rec)
        finally:
            OR._write_log = orig
        self.assertEqual(rec.calls, [])
        self.assertEqual(OR.spent_micro(self.spend), 0)

    # H3: a head replace that fails while settling says the ledger may be inconsistent and leaves no temp file
    def test_h3_a_failed_head_replace_while_settling_is_reported_truthfully(self):
        OR = load("openrouter.py")
        real_replace, n = os.replace, []

        def replace(a, b):
            n.append(a)
            if len(n) == 2:
                raise OSError(28, "No space left on device")
            return real_replace(a, b)
        OR.os = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        OR.os.replace = replace
        try:
            r = self._chat(OR, Recorder(payload=reply()))
        finally:
            OR.os = os
        self.assertFalse(r["settled"])
        self.assertIn("may be inconsistent", r["error"])
        self.assertEqual([p.name for p in self.canon.iterdir() if ".tmp-" in p.name], [])

    # H4: a reply nested deeper than any real reply is not kept: it could not be stored or re-read on 3.10/3.11
    def test_h4_a_deeply_nested_reply_settles_at_the_worst_case_and_is_not_kept(self):
        OR = load("openrouter.py")
        doc = reply()
        nest = 1
        for _ in range(200):
            nest = [nest]
        doc["id"] = nest
        r = self._chat(OR, Recorder(payload=doc))
        self.assertIsNone(r["response"])
        # at the worst case, or at the reply's readable usage.cost ($0.0123) when that is higher: dropping the reply
        # never drops its billing evidence (GPT review round 14, F1)
        self.assertEqual(r["cost-micro"], max(r["worst-case-micro"], 12300))
        OR.spent_micro(self.spend)

    # H5: with no usage.cost, reasoning tokens at or below the completion count are still counted
    def test_h5_no_usage_cost_counts_reasoning_on_top_of_completion(self):
        OR = load("openrouter.py")
        sep = OR.settlement(200, {"usage": {"prompt_tokens": 0, "completion_tokens": 900,
                                            "completion_tokens_details": {"reasoning_tokens": 400}}}, PRICE, 10**9, 2000, True)
        both = OR.settlement(200, {"usage": {"prompt_tokens": 0, "completion_tokens": 1300}}, PRICE, 10**9, 2000, True)
        self.assertGreaterEqual(sep[0], both[0])

    # H6: a total_tokens that contradicts the counts settles at the worst case at least
    def test_h6_contradictory_total_tokens_settles_at_the_worst_case(self):
        OR = load("openrouter.py")
        u = {"prompt_tokens": 10, "completion_tokens": 10, "cost": 0.0001}
        self.assertEqual(OR.settlement(200, {"usage": {**u, "total_tokens": 500000}}, PRICE, 26573, 100, True)[0], 26573)
        self.assertLess(OR.settlement(200, {"usage": {**u, "total_tokens": 20}}, PRICE, 26573, 100, True)[0], 26573,
                        "control: a consistent total settles at what the usage proves")

    # H7: the state root and its parents are created without group or other write under a 002 umask
    def test_h7_ensure_state_dir_works_under_a_group_writable_umask(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.dir / "fresh" / "nested" / "root"
        old = os.umask(0o002)
        try:
            d = OR.ensure_state_dir()
        finally:
            os.umask(old)
        self.assertTrue(d.is_dir())
        self.assertEqual(stat.S_IMODE(os.stat(OR.TEST_STATE_ROOT).st_mode) & 0o022, 0)

    # H8: a budget refusal inside the child exits 3 (REFUSED), not as a failed supervised send
    def test_h8_a_budget_refusal_in_the_child_exits_refused(self):
        bp, pp, dp, _ = self.decided()

        def race(D, OR):  # another process reserves between the child's preview and its own reservation
            orig = OR.reserve

            def reserve(ledger, worst, stop, meta, **kw):  # **kw: reserve() also takes deadline_at (GPT round 15)
                orig(ledger, 4_500_000 - OR.spent_micro(ledger) - 1, 4.5, {"kind": "racing"})
                return orig(ledger, worst, stop, meta, **kw)
            OR.reserve = reserve
        rc, rec, D, _ = self.dispatch(bp, pp, dp, prepare=race)
        self.assertEqual(rec.calls, [])
        # this branch records a budget refusal and the parent exits 6 (BUDGET_RC, its documented code); never as a
        # failed supervised send (8)
        self.assertEqual(rc, D.BUDGET_RC, self.out)
        self.assertIn("REFUSED in child (budget)", self.out)

    # H9: blocks apply_files cannot parse, stray END lines and duplicate paths are listed as discarded
    def test_h9_apply_files_lists_every_block_it_does_not_write(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        cases = {
            "unterminated": "=== FILE: txncli/a.py ===\na=1\n=== END FILE ===\n=== FILE: txncli/b.py ===\nb=2\n",
            "crlf": "=== FILE: txncli/a.py ===\r\na=1\r\n=== END FILE ===\r\n",
            "stray end": "=== FILE: txncli/d.md ===\nl1\n=== END FILE ===\nl2\n=== END FILE ===\n",
            "duplicate": ("=== FILE: txncli/c.py ===\n1\n=== END FILE ===\n"
                          "=== FILE: txncli/c.py ===\n2\n=== END FILE ===\n"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                written, discarded = A.apply(self.brief(), text)
                self.assertTrue(discarded, f"{name}: nothing listed as discarded ({written})")
        written, _ = A.apply(self.brief(), cases["duplicate"])
        self.assertEqual(written, [], "a duplicated path is written although the reply is ambiguous")

    # H11: a ledger entry with a non-string call-id fails closed as a LedgerError
    def test_h11_an_odd_but_chained_ledger_fails_closed_as_a_ledger_error(self):
        OR = load("openrouter.py")
        OR._append(self.spend, [], {"entry": "reserve", "call-id": ["x"], "worst-case-micro": 1})
        with self.assertRaises(OR.LedgerError):
            OR.spent_micro(self.spend)

    # H12: the reply's id is stored in the ledger only as a short string
    def test_h12_a_huge_reply_id_does_not_bloat_the_ledger(self):
        OR = load("openrouter.py")
        doc = reply()
        doc["id"] = "g" * 1_000_000
        self._chat(OR, Recorder(payload=doc))
        self.assertLess(self.spend.stat().st_size, 64 * 1024)



class GPT8_ReviewOf2dcf97f(Base):
    """GPT review of 2dcf97f: stale content after a parent-side refusal (P2a); a malformed record (P2c)."""

    def test_p2a_a_parent_side_refusal_leaves_no_earlier_success_content(self):
        # the content files were removed only in report_real(), after supervision: a dispatch refused by the parent
        # (here a replay; equally a budget or supervisor refusal) left the earlier success for apply_files.py
        bp, pp, dp, _ = self.decided()
        rc, *_ = self.dispatch(bp, pp, dp)
        self.assertEqual(rc, 0, self.out)
        st = self.dir / "state"
        self.assertTrue((st / "response-content.txt").exists())
        rc, rec, _, _ = self.dispatch(bp, pp, dp)  # the same decision again: refused before anything starts
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("already used", self.out)
        self.assertEqual(sorted(f.name for f in st.glob("response-content*")), [])

    FULL = {"status": 200, "response": {"choices": [{"finish_reason": "stop", "message": {"content": "x"}}]},
            "error": None, "identity-ok": True, "settled": True, "cost-micro": 12300, "cost-usd": 0.0123,
            "worst-case-micro": 80000, "worst-case-usd": 0.08, "cost-source": "usage.cost", "max-tokens": 100,
            "prompt-estimate": 10, "model-reported": MODEL, "provider-reported": "xAI", "prompt-tokens": 1,
            "completion-tokens": 1, "reasoning-tokens": None}

    def test_p2c_a_malformed_record_is_reported_never_raised(self):
        # report_real() checked only for a JSON object: {} raised KeyError: 'status' after the paid call
        D = load("dispatch.py")
        st = self.dir / "stp2c"
        st.mkdir()
        drop = lambda k: {x: v for x, v in self.FULL.items() if x != k}  # noqa: E731
        cases = {"empty": {}, "status only": {"status": 200}, "no cost-usd": drop("cost-usd"),
                 "no cost-source": drop("cost-source"), "no model-reported": drop("model-reported"),
                 "cost-usd a string": dict(self.FULL, **{"cost-usd": "0.01"}),
                 "cost-usd a bool": dict(self.FULL, **{"cost-usd": True}),
                 "status a string": dict(self.FULL, status="200"), "identity-ok a string": dict(self.FULL, **{"identity-ok": "yes"}),
                 "settled a string": dict(self.FULL, settled="no"), "tokens a float": dict(self.FULL, **{"prompt-tokens": 1.5}),
                 "error a list": dict(self.FULL, error=["x"]), "refused not a string": {"refused": 5}}
        for name, rec in cases.items():
            with self.subTest(name):
                resp = st / "r.json"
                write_record(resp, json.dumps(rec))
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    got = D.report_real(SimpleNamespace(state_dir=st), 0, resp)
                self.assertEqual(got, D.NO_RECORD_RC, buf.getvalue())
                self.assertIn("malformed", buf.getvalue())
                self.assertEqual(sorted(f.name for f in st.glob("response-content*")), [])
        resp = st / "r.json"
        for name, rec in (("full", self.FULL), ("transport error", dict(self.FULL, status=None, response=None,
                                                                         error="URLError: x", **{"identity-ok": False}))):
            with self.subTest(control=name):
                write_record(resp, json.dumps(rec))
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp), 0 if name == "full" else 5)


class GPT9_ReviewOfF99624a(Base):
    """GPT review of f99624a: stale content after an argument error or an unremovable file (P2a), a record without
    "settled" reported as a success, and non-finite numbers in a record."""

    def succeed(self):
        bp, pp, dp, _ = self.decided()
        rc, *_ = self.dispatch(bp, pp, dp)
        self.assertEqual(rc, 0, self.out)
        self.assertTrue((self.dir / "state" / "response-content.txt").exists())
        return bp, pp, dp

    def apply_cli(self, reply: Path, decision: Path, brief: Path | None = None):
        brief = brief or self.dispatched_brief  # the brief the decision was made for (its hash is bound)
        (self.ws / "txncli" / "a.py").unlink(missing_ok=True)
        return subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief),
                               *apply_argv(reply, decision)], capture_output=True, text=True, timeout=60)

    def test_binding_a_reply_is_applied_only_under_its_own_decision(self):
        # GPT on ee8183b (P2): applying depended on a shared file name, so a stale success that could not be removed
        # (a read-only directory, an argument error before any cleanup) could be applied for a later attempt. A
        # success now carries response-content.txt.binding.json (decision hash, attempt, content digest), and
        # apply_files.py requires --decision and checks it
        bp, pp, dp = self.succeed()
        dp_a = self.dir / "decision-a.json"  # decided() rewrites decision.json: keep this one
        dp_a.write_bytes(dp.read_bytes())
        self.dispatched_brief = self.dir / "brief-a.json"  # and brief.json too
        self.dispatched_brief.write_bytes(bp.read_bytes())
        st = self.dir / "state"
        self.assertFalse((st / "response-content.txt.binding.json").exists())  # the shared copy is never bound
        reply = next(st.glob("dispatch-*/reply.txt"))
        binding = json.loads((reply.parent / "reply.txt.binding.json").read_text())
        self.assertEqual(binding["decision-sha256"], json.loads(dp_a.read_text())["decision-sha256"])
        D = load("dispatch.py")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):  # an argument error: no cleanup
            D.main(["--real-openrouter", "--state-dir", str(st), "--no-such-option"])
        self.assertTrue(reply.exists())
        p = self.apply_cli(st / "response-content.txt", dp_a)  # the shared readable copy: no binding, never applied
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        _, _, dp_b, _ = self.decided(self.brief(estimatedTokens=16001))
        p = self.apply_cli(reply, dp_b)  # another decision: the stale reply is not applied
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertFalse((self.ws / "txncli" / "a.py").exists())
        p = self.apply_cli(reply, dp_a)  # its own decision: applied
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.ws / "txncli" / "a.py").exists())
        os.chmod(reply, 0o600)
        reply.write_text(reply.read_text() + "\n=== FILE: txncli/b.py ===\nb=1\n=== END FILE ===\n")  # tampered
        p = self.apply_cli(reply, dp_a)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("digest", p.stderr)
        (reply.parent / "reply.txt.binding.json").unlink()
        p = self.apply_cli(reply, dp_a)  # no binding: never applied
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)

    def test_p2a_content_that_cannot_be_removed_refuses_the_dispatch(self):
        # _clear_content() suppressed every OSError: an unremovable earlier success stayed beside a refusal
        bp, pp, dp = self.succeed()
        bp, pp, dp, _ = self.decided(self.brief(estimatedTokens=16001))
        orig = Path.unlink

        def unlink(path, *a, **k):
            if path.name == "response-content.txt":
                raise PermissionError(13, "Permission denied", str(path))
            return orig(path, *a, **k)
        Path.unlink = unlink
        try:
            rc, rec, _, _ = self.dispatch(bp, pp, dp)
        finally:
            Path.unlink = orig
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("response-content.txt", self.out)
        self.assertIn("could not be removed", self.out)
        self.assertNotIn(dp.read_text() and json.loads(dp.read_text())["decision-sha256"],
                         self.used.read_text() if self.used.exists() else "", "the decision was burned")

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "permission bits do not bind root")
    def test_p2a_an_unwritable_state_dir_with_an_earlier_success_is_refused_and_says_so(self):
        self.succeed()
        bp, pp, dp, _ = self.decided(self.brief(estimatedTokens=16001))
        st = self.dir / "state"
        os.chmod(st, 0o555)
        try:  # restored before tearDown removes the tree (GPT on ee8183b)
            rc, rec, _, _ = self.dispatch(bp, pp, dp)
        finally:
            os.chmod(st, 0o755)
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("could not be removed", self.out)

    def record(self, **over):
        r = dict(GPT8_ReviewOf2dcf97f.FULL)
        r.update(over)
        return r

    def report(self, rec):
        D = load("dispatch.py")
        st = self.dir / "strec"
        st.mkdir(exist_ok=True)
        resp = st / "r.json"
        write_record(resp, json.dumps(rec, allow_nan=True))
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            got = D.report_real(SimpleNamespace(state_dir=st), 0, resp)
        return got, buf.getvalue(), (st / "response-content.txt").exists(), D

    def test_p2c_a_record_without_settled_is_never_a_success(self):
        rec = self.record()
        del rec["settled"]
        got, out, content, D = self.report(rec)
        self.assertEqual(got, D.NO_RECORD_RC, out)
        self.assertFalse(content)

    def test_p2c_huge_negative_or_deep_records_are_malformed_never_raised(self):
        # GPT on ee8183b: 10**400 raised OverflowError in the check, a deeply nested record RecursionError in decoding,
        # and a negative cost was accepted
        D = load("dispatch.py")
        cases = {"huge int cost": self.record(**{"cost-usd": 10 ** 400}),
                 "negative cost": self.record(**{"cost-usd": -0.01}),
                 "negative worst case": self.record(**{"worst-case-usd": -1}),
                 "negative tokens": self.record(**{"prompt-tokens": -1})}
        for name, rec in cases.items():
            with self.subTest(name):
                got, out, content, _ = self.report(rec)
                self.assertEqual(got, D.NO_RECORD_RC, out)
                self.assertFalse(content)
        st = self.dir / "deep"
        st.mkdir()
        resp = st / "r.json"
        write_record(resp, "[" * 100000 + "]" * 100000)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp), D.NO_RECORD_RC)
        self.assertNotIn("Traceback", buf.getvalue())

    def test_p2c_a_record_carrying_an_error_is_never_a_success(self):
        got, out, content, D = self.report(self.record(error="overall deadline passed"))
        self.assertEqual(got, D.UNVERIFIED_RC, out)
        self.assertFalse(content)

    def test_p2c_a_non_finite_number_is_malformed(self):
        for key in ("cost-usd", "worst-case-usd"):
            for bad in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(key=key, value=bad):
                    got, out, content, D = self.report(self.record(**{key: bad}))
                    self.assertEqual(got, D.NO_RECORD_RC, out)
                    self.assertIn("malformed", out)
                    self.assertFalse(content)
        got, *_ = self.report(self.record())
        self.assertEqual(got, 0, "control: the full record is a success")


class GPT9_ReviewOf0ceffd8(Base):
    """GPT review of 0ceffd8: an unterminated block swallowed the next file's header and content and was written."""

    def test_p1_an_unterminated_block_never_absorbs_the_next_file(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        text = ("=== FILE: txncli/a.py ===\n# content for a.py\n"
                "=== FILE: txncli/b.py ===\n# content for b.py\n=== END FILE ===\n")
        written, discarded = A.apply(self.brief(), text)
        self.assertEqual(written, [])
        self.assertFalse((self.ws / "txncli" / "a.py").exists(), "a.py was written with b.py's header and content")
        self.assertFalse((self.ws / "txncli" / "b.py").exists())
        self.assertEqual(sorted(d[0] for d in discarded), ["txncli/a.py", "txncli/b.py"])

    def test_p1_control_well_formed_blocks_are_still_written(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        text = ("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ===\n"
                "=== FILE: txncli/b.py ===\nb = 2\n=== END FILE ===\n")
        written, discarded = A.apply(self.brief(), text)
        self.assertEqual((written, discarded), (["txncli/a.py", "txncli/b.py"], []))


class H10_OverallDeadline(Base):
    """chat()'s timeout is one deadline for the whole call, not per socket read (coordinator's measured H10)."""

    def _drip_server(self, header_drip: bool):
        import socket as _s
        import threading as _t
        srv = _s.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        stop = _t.Event()

        def serve():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(0.5)
                try:
                    conn.recv(65536)
                except OSError:
                    pass
                body = json.dumps(reply()).encode()
                head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n".encode()
                data = head + b"X-Pad: " if header_drip else head + b"\r\n" + body
                if not header_drip:
                    conn.sendall(head + b"\r\n")
                    data = body
                for i in range(len(data)):  # one byte every 0.2 s: each read is well inside a 1 s timeout
                    if stop.wait(0.2):
                        return
                    try:
                        conn.sendall(data[i:i + 1])
                    except OSError:
                        return
        th = _t.Thread(target=serve, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop.set(), srv.close(), th.join(5)))
        return srv.getsockname()[1]

    def test_h10_a_dripping_reply_is_cut_at_the_overall_deadline(self):
        for header_drip in (False, True):
            with self.subTest(header_drip=header_drip):
                OR = load("openrouter.py")
                port = self._drip_server(header_drip)
                OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
                OR.OPENER_FACTORY = OR._opener  # the real opener, not a stand-in
                t0 = time.monotonic()
                r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                            ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=1.0)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 3.0, f"the 1 s timeout let the call run {elapsed:.1f} s")
                self.assertEqual(r["cost-micro"], r["worst-case-micro"])
                self.assertIn("deadline", r["error"] or "")
                self.assertTrue(r["settled"])


class GPT10_ReviewOf5184083(Base):
    """GPT review of 5184083: the overall deadline did not cover connection establishment (DNS + TCP connect)."""

    def _answering_server(self):
        import socket as _s
        import threading as _t
        srv = _s.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        got = []

        def serve():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                got.append(data)
                if data:
                    body = json.dumps(reply()).encode()
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                 + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        th = _t.Thread(target=serve, daemon=True)
        th.start()
        self.addCleanup(lambda: (srv.close(), th.join(5)))
        return srv.getsockname()[1], got

    def test_f1_a_connection_completing_after_the_deadline_sends_nothing(self):
        import socket as _s
        OR = load("openrouter.py")
        port, got = self._answering_server()
        OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
        OR.OPENER_FACTORY = OR._opener
        real = _s.create_connection

        def slow_connect(*a, **k):  # DNS or TCP connect that finishes only after the 1 s deadline
            time.sleep(2.5)
            return real(*a, **k)
        _s.create_connection = slow_connect
        try:
            t0 = time.monotonic()
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=1.0)
            elapsed = time.monotonic() - t0
        finally:
            _s.create_connection = real
        time.sleep(2.5)  # let the late connect finish: it must not send the request then either
        self.assertEqual([g for g in got if g], [], "the request was sent after the overall deadline")
        self.assertLess(elapsed, 2.0, f"chat() waited {elapsed:.1f} s for a connect past its 1 s deadline")
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        self.assertIn("deadline", r["error"] or "")

    def test_f1_control_a_prompt_connection_still_gets_the_reply(self):
        OR = load("openrouter.py")
        port, got = self._answering_server()
        OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
        OR.OPENER_FACTORY = OR._opener
        r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                    ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=5.0)
        self.assertEqual((r["status"], r["error"]), (200, None))
        self.assertEqual(OR.content_of(r["response"]), OR.content_of(reply()))


class GPT11_ReviewOfAa4e45d(Base):
    """GPT review of aa4e45d (full diff): TLS socket outside the deadline, a short body accepted, reasoning under a
    low usage.cost, a malformed duplicate written, fractional stop-at, key in the logged body, a leaked log fd."""

    def _serve(self, handler, tls=False):
        import socket as _s
        import ssl as _ssl
        import threading as _t
        srv = _s.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        stop = _t.Event()
        sctx = None
        if tls:
            d = self.dir / "tls"
            d.mkdir(exist_ok=True)
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(d / "k.pem"),
                            "-out", str(d / "c.pem"), "-days", "1", "-subj", "/CN=127.0.0.1",
                            "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
            sctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            sctx.load_cert_chain(d / "c.pem", d / "k.pem")
            orig = _ssl._create_default_https_context
            _ssl._create_default_https_context = lambda *a, **k: _ssl.create_default_context(cafile=str(d / "c.pem"))
            self.addCleanup(setattr, _ssl, "_create_default_https_context", orig)

        def run():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                if sctx:
                    conn = sctx.wrap_socket(conn, server_side=True)
                conn.settimeout(2)
                try:  # the whole request (headers, then Content-Length bytes), so closing never resets the client
                    buf = b""
                    while b"\r\n\r\n" not in buf:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                    head, _, rest = buf.partition(b"\r\n\r\n")
                    n = 0
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            n = int(line.split(b":")[1])
                    while len(rest) < n:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        rest += chunk
                except OSError:
                    pass
                handler(conn, stop)
            except OSError:
                pass
            finally:
                conn.close()
        th = _t.Thread(target=run, daemon=True)
        th.start()
        self.addCleanup(lambda: (stop.set(), srv.close(), th.join(5)))
        return srv.getsockname()[1]

    def _chat_to(self, OR, url, timeout):
        OR.OPENROUTER_BASE = url
        OR.OPENER_FACTORY = OR._opener
        return OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                       ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=timeout)

    @unittest.skipUnless(shutil.which("openssl"), "needs the openssl command for a test certificate")
    def test_f1_the_deadline_reaches_the_tls_socket(self):
        body = json.dumps(reply()).encode()
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode()
        for where in ("headers", "body"):
            with self.subTest(where):
                def drip(conn, stop, where=where):
                    data = head + b"\r\n\r\n" + body
                    split = len(head) // 2 if where == "headers" else len(head) + 4
                    conn.sendall(data[:split])
                    for i in range(split, len(data)):
                        if stop.wait(0.2):
                            return
                        conn.sendall(data[i:i + 1])
                OR = load("openrouter.py")
                port = self._serve(drip, tls=True)
                t0 = time.monotonic()
                r = self._chat_to(OR, f"https://127.0.0.1:{port}/api/v1", 1.0)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 3.0, f"HTTPS: the 1 s deadline let the call run {elapsed:.1f} s")
                self.assertEqual(r["cost-micro"], r["worst-case-micro"])
                self.assertIn("deadline", r["error"] or "")

    @unittest.skipUnless(shutil.which("openssl"), "needs the openssl command for a test certificate")
    def test_f1_control_a_prompt_https_reply_is_kept(self):
        body = json.dumps(reply()).encode()

        def answer(conn, stop):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        OR = load("openrouter.py")
        port = self._serve(answer, tls=True)
        r = self._chat_to(OR, f"https://127.0.0.1:{port}/api/v1", 5.0)
        self.assertEqual((r["status"], r["error"]), (200, None))

    def test_f2_a_body_shorter_than_its_content_length_is_not_accepted(self):
        body = json.dumps(reply()).encode()

        def short(conn, stop):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body) + 50).encode() + b"\r\n\r\n" + body)
        OR = load("openrouter.py")
        port = self._serve(short)
        r = self._chat_to(OR, f"http://127.0.0.1:{port}/api/v1", 5.0)
        self.assertIsNone(r["response"], "a truncated reply was accepted as complete")
        # the worst case, or the readable usage.cost ($0.0123) when higher: a refused body still
        # proves its readable charge (GPT round 15, N1)
        self.assertEqual(r["cost-micro"], max(r["worst-case-micro"], 12300))
        self.assertIn("incomplete", r["error"] or "")

    def test_f3_a_total_showing_separate_reasoning_is_not_undercut_by_a_low_cost(self):
        OR = load("openrouter.py")
        u = {"prompt_tokens": 100, "completion_tokens": 900, "completion_tokens_details": {"reasoning_tokens": 400},
             "cost": 0.00475}
        sep = OR.settlement(200, {"usage": {**u, "total_tokens": 1400}}, PRICE, 10**9, 2000, True)[0]
        self.assertGreaterEqual(sep, 100 * 25 // 10 + 1300 * 5)  # 6750
        amb = OR.settlement(200, {"usage": u}, PRICE, 10**9, 2000, True)[0]
        self.assertGreaterEqual(amb, 6750, "no total: the conventions are ambiguous, so count conservatively")
        inc = OR.settlement(200, {"usage": {**u, "total_tokens": 1000}}, PRICE, 10**9, 2000, True)[0]
        self.assertEqual(inc, 4750, "control: a total of prompt + completion proves reasoning is inside completion")

    def test_f4_a_path_repeated_in_a_malformed_block_is_never_written(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        text = "=== FILE: txncli/out.txt ===\nA\n=== END FILE ===\n=== FILE: txncli/out.txt ===\nB\n"
        written, discarded = A.apply(self.brief(), text)
        self.assertEqual(written, [])
        self.assertFalse((self.ws / "txncli" / "out.txt").exists())

    def test_f5_a_fractional_microdollar_stop_at_rounds_down(self):
        OR = load("openrouter.py")
        with self.assertRaises(OR.BudgetError):
            OR.reserve(self.spend, 1, 0.0000001, {})

    def test_f6_the_key_is_removed_from_the_logged_request_body(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        OR.chat({"model": MODEL, "messages": [{"role": "user", "content": f"use {DUMMY} here"}], "max_tokens": 100},
                PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t")
        self.assertNotIn(DUMMY, self.log.read_text(encoding="utf-8"))

    def test_f7_a_failing_log_identity_check_closes_the_descriptor(self):
        OR = load("openrouter.py")
        opened = []
        fake = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        fake.open = lambda *a, **k: opened.append(os.open(*a, **k)) or opened[-1]
        fake.fstat = lambda fd: (_ for _ in ()).throw(OSError(5, "I/O error"))
        OR.os = fake
        try:
            with self.assertRaises(OSError):
                OR._open_log(self.log, [self.spend])
        finally:
            OR.os = os
        self.assertEqual(len(opened), 1)
        try:
            os.fstat(opened[0])
        except OSError:
            return  # closed, as it should be
        os.close(opened[0])
        self.fail("the log descriptor leaked when its identity check raised")



class GPT11_ReviewOf7d7e519(Base):
    """GPT review of 7d7e519: concurrent reports crossed bindings (P1); the brief is not bound (P2); publication
    failures (P2); errors inside the reply (P2); the binding read follows links and reads unbounded (P3)."""

    def record(self, content, finish="stop", **over):
        r = dict(GPT8_ReviewOf2dcf97f.FULL, response={"choices": [{"finish_reason": finish,
                                                                   "message": {"content": content}}]})
        r.update(over)
        return r

    def attempt(self, st, name, rec):
        priv = st / f"dispatch-{name * 32}"
        priv.mkdir(mode=0o700, parents=True)
        write_record(priv / "response.json", json.dumps(rec))
        (priv / "auth.json").write_text(json.dumps({"nonce": name * 32, "decision-sha256": name * 64}))
        return priv / "response.json"

    def brief_file(self):
        return self.write("apply-brief.json", {"workspace": str(self.ws), "permittedEffects": ["txncli/"]})

    def dec(self, letter):
        bp = self.brief_file()
        b = json.loads(bp.read_text())
        brief_sha = hashlib.sha256(json.dumps(b, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                                   .encode()).hexdigest()
        d = {"decision-sha256": letter * 64, "brief-sha256": brief_sha, "profile-model": MODEL}
        return d, self.write(f"dec-{letter}.json", d)

    def test_p1_interleaved_reports_never_bind_one_decision_to_another_reply(self):
        D = load("dispatch.py")
        st = self.dir / "st11"
        text_a = "=== FILE: txncli/a.py ===\na = 'A'\n=== END FILE ==="
        text_b = "=== FILE: txncli/a.py ===\na = 'B'\n=== END FILE ==="
        resp_a, resp_b = self.attempt(st, "a", self.record(text_a)), self.attempt(st, "b", self.record(text_b))
        (dec_a, _), (dec_b, _) = self.dec("a"), self.dec("b")
        orig = D._content_file
        state = {"inner": False}

        def interleave(out, content):  # report B runs to completion between A's publication and A's binding
            got = orig(out, content)
            if not state["inner"]:
                state["inner"] = True
                D.report_real(SimpleNamespace(state_dir=st), 0, resp_b, dec_b)
            return got
        D._content_file = interleave
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp_a, dec_a), 0)
        D._content_file = orig
        bindings = list(st.rglob("*.binding.json"))
        self.assertTrue(bindings)
        texts = {"a" * 64: text_a, "b" * 64: text_b}
        for bfile in bindings:  # every binding names the bytes of its own decision's reply
            b = json.loads(bfile.read_text())
            reply = bfile.with_name(bfile.name[:-len(".binding.json")])
            self.assertEqual(reply.read_text(), texts[b["decision-sha256"]], bfile)
            self.assertEqual(b["content-sha256"], hashlib.sha256(reply.read_bytes()).hexdigest())

    def apply(self, reply, decision, brief=None):
        return subprocess.run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(brief or self.brief_file()),
                               *apply_argv(reply, decision)], capture_output=True, text=True, timeout=60)

    def publish(self, letter="a", text="=== FILE: txncli/a.py ===\na = 1\n=== END FILE ===", **over):
        D = load("dispatch.py")
        st = self.dir / f"st-{letter}"
        resp = self.attempt(st, letter, self.record(text, **over))
        dec, decp = self.dec(letter)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        return rc, resp.parent / "reply.txt", decp, buf.getvalue(), D

    def test_p2_the_brief_is_bound_too(self):
        rc, reply, decp, out, _ = self.publish()
        self.assertEqual(rc, 0, out)
        other = self.write("other-brief.json", {"workspace": str(self.dir / "elsewhere"), "permittedEffects": ["txncli/"]})
        (self.dir / "elsewhere").mkdir()
        p = self.apply(reply, decp, brief=other)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("brief", p.stderr)
        self.assertFalse((self.dir / "elsewhere" / "txncli").exists())
        p = self.apply(reply, decp)  # control: its own brief
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_p2_a_failed_publication_is_a_controlled_failure(self):
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("needs /proc/self/fd to name the file being synced")
        for which in ("reply.txt.", "reply.txt.binding.json"):
            with self.subTest(failing=which):
                D = load("dispatch.py")
                st = self.dir / f"pub-{which}"
                resp = self.attempt(st, "c", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
                dec, _ = self.dec("c")
                orig = os.fsync

                def failing(fd):  # ENOSPC while that file's bytes are synced
                    name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))
                    if name.startswith("." + which) and (which.endswith("json") or "binding" not in name):
                        raise OSError(28, "No space left on device")
                    return orig(fd)
                os.fsync = failing
                try:
                    with contextlib.redirect_stdout(io.StringIO()) as buf:
                        rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                finally:
                    os.fsync = orig
                self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
                self.assertIn("could not be published", buf.getvalue())
                self.assertEqual(sorted(f.name for f in resp.parent.iterdir() if f.name != "publish.lock"), ["auth.json", "response.json"])

    def test_p2_an_error_inside_the_reply_or_with_a_cut_off_reply_is_not_verified(self):
        cases = {"error object in the reply": dict(response={
                     "choices": [{"finish_reason": "stop", "message": {"content": "x"}}], "error": {"code": 500}}),
                 "outer error with length": dict(error="upstream reset")}
        for name, over in cases.items():
            with self.subTest(name):
                finish = "length" if "length" in name else "stop"
                rc, reply, _, out, D = self.publish(letter="e" if finish == "stop" else "f", finish=finish, **over)
                self.assertEqual(rc, D.UNVERIFIED_RC, out)
                self.assertFalse(reply.exists())

    def test_p3_the_binding_is_never_read_through_a_link_or_unbounded(self):
        rc, reply, decp, out, _ = self.publish()
        self.assertEqual(rc, 0, out)
        binding = reply.with_name("reply.txt.binding.json")
        real = self.dir / "elsewhere-binding.json"
        real.write_bytes(binding.read_bytes())
        binding.unlink()
        os.symlink(real, binding)
        p = self.apply(reply, decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        binding.unlink()
        big = json.loads(real.read_text())
        big["pad"] = "x" * 10000
        binding.write_text(json.dumps(big))
        p = self.apply(reply, decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)


class GPT12_ReviewOf11f931c(GPT11_ReviewOf7d7e519):
    """GPT review of 11f931c: a reader before the bundle is durable (P1); a repeated publication deleting the original
    (P2); provenance from the path (P2); a reported model or a choice shape that contradicts the verdict (P2)."""

    def test_p1_no_reader_accepts_a_bundle_before_it_is_durable(self):
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("needs /proc/self/fd to name the file being synced")
        D = load("dispatch.py")
        st = self.dir / "durable"
        resp = self.attempt(st, "d", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, decp = self.dec("d")
        seen = {}
        orig = os.fsync

        def fsync(fd):  # a reader arrives while the binding's bytes are written but not yet synced; then the sync fails
            name = os.readlink(f"/proc/self/fd/{fd}") if fd >= 0 else ""
            if "binding" in name and "reader" not in seen:
                seen["reader"] = self.apply(resp.parent / "reply.txt", decp).returncode
                raise OSError(5, "Input/output error")
            return orig(fd)
        os.fsync = fsync
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        finally:
            os.fsync = orig
        self.assertEqual(seen.get("reader"), 3, "a reader accepted the bundle before it was durable")
        self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
        self.assertEqual(sorted(f.name for f in resp.parent.iterdir() if f.name != "publish.lock"), ["auth.json", "response.json"])

    def test_p2_a_repeated_publication_keeps_the_first_bundle(self):
        rc, reply, decp, out, D = self.publish(letter="c")  # attempt ids are hex
        self.assertEqual(rc, 0, out)
        dec, _ = self.dec("c")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc2 = D.report_real(SimpleNamespace(state_dir=reply.parent.parent), 0, reply.parent / "response.json", dec)
        self.assertEqual(rc2, D.PUBLISH_FAILED, buf.getvalue())
        self.assertTrue(reply.exists())
        self.assertEqual(self.apply(reply, decp).returncode, 0)

    def test_p2_provenance_comes_from_the_attempt_directory_not_a_path(self):
        rc, reply, decp, out, _ = self.publish(letter="b")
        self.assertEqual(rc, 0, out)
        alias = self.dir / "alias-state"  # a directory alias for the attempt
        alias.mkdir()
        os.symlink(reply.parent, alias / reply.parent.name)
        p = self.apply(alias / reply.parent.name / "reply.txt", decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        extra = self.dir / "extra-link.txt"  # a second name for the reply's inode
        os.link(reply, extra)
        p = self.apply(reply, decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        extra.unlink()
        self.assertEqual(self.apply(reply, decp).returncode, 0, "control: the bundle itself applies")
        auth = reply.parent / "auth.json"  # the attempt's authorization names another decision
        auth.write_text(json.dumps({"nonce": "b" * 32, "decision-sha256": "f" * 64}))
        p = self.apply(reply, decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)

    def test_p2_a_reported_model_or_a_choice_shape_that_contradicts_the_verdict(self):
        rc, reply, _, out, D = self.publish(letter="m", **{"model-reported": "x-ai/another-model"})
        self.assertEqual(rc, D.UNVERIFIED_RC, out)
        self.assertFalse(reply.exists())
        D = load("dispatch.py")
        st = self.dir / "noshape"
        rec = self.record("x", finish="length")
        rec["response"] = {"choices": [{"finish_reason": "length"}]}
        resp = self.attempt(st, "n", rec)
        dec, _ = self.dec("n")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec), D.UNVERIFIED_RC, buf.getvalue())


class GPT14_ReviewOf10e5671(GPT11_ReviewOf7d7e519):
    """GPT review of 10e5671: a reader applied a bundle during the directory sync that then failed and rolled it back
    (P1); an empty error object in the reply was not an error (P2); a failed rollback left a binding without its reply
    (P3)."""

    def test_p1_no_reader_applies_a_bundle_whose_publication_is_unfinished(self):
        D = load("dispatch.py")
        st = self.dir / "dirsync"
        resp = self.attempt(st, "d", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, decp = self.dec("d")
        target = self.ws / "txncli" / "a.py"
        seen = {}
        orig = D._fsync_dir

        def fsync_dir(d):  # the final names exist; a reader runs the real CLI now, then the directory sync fails
            seen["reader"] = self.apply(resp.parent / "reply.txt", decp)
            seen["written"] = target.exists()
            raise OSError(5, "Input/output error")
        D._fsync_dir = fsync_dir
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        finally:
            D._fsync_dir = orig
        self.assertEqual(seen["reader"].returncode, 3, seen["reader"].stdout + seen["reader"].stderr)
        self.assertIn("publication", seen["reader"].stderr)
        self.assertFalse(seen["written"], "the workspace was written from an unfinished publication")
        self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
        self.assertFalse((resp.parent / "reply.txt.binding.json").exists())

    def test_p1_control_a_finished_publication_applies(self):
        rc, reply, decp, out, _ = self.publish(letter="e")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.apply(reply, decp).returncode, 0)

    def test_p2_an_empty_error_object_in_the_reply_is_an_error(self):
        for finish, letter in (("stop", "a"), ("length", "b")):
            with self.subTest(finish=finish):
                rec = self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ===", finish=finish)
                rec["response"]["error"] = {}
                D = load("dispatch.py")
                st = self.dir / f"emptyerr-{finish}"
                resp = self.attempt(st, letter, rec)
                dec, _ = self.dec(letter)
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                self.assertEqual(rc, D.UNVERIFIED_RC, buf.getvalue())
                self.assertFalse((resp.parent / "reply.txt").exists())
                self.assertFalse((st / "response-content.INCOMPLETE.txt").exists())

    def test_p3_a_binding_that_cannot_be_withdrawn_keeps_its_reply(self):
        D = load("dispatch.py")
        st = self.dir / "rollback"
        resp = self.attempt(st, "f", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, _ = self.dec("f")
        orig_sync, orig_unlink = D._fsync_dir, Path.unlink

        def failing_sync(d):
            raise OSError(5, "Input/output error")

        def unlink(path, *a, **k):
            if path.name == "reply.txt.binding.json":
                raise OSError(5, "Input/output error")
            return orig_unlink(path, *a, **k)
        D._fsync_dir = failing_sync
        Path.unlink = unlink
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        finally:
            D._fsync_dir, Path.unlink = orig_sync, orig_unlink
        self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
        self.assertTrue((resp.parent / "reply.txt.binding.json").exists(), "probe blind: the binding was removed")
        self.assertTrue((resp.parent / "reply.txt").exists(), "a binding was left without its reply")
        self.assertIn("could not be withdrawn", buf.getvalue())
        p = self.apply(resp.parent / "reply.txt", self.dec("f")[1])  # the reply has a second name: never applied
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)


class GPT15_ReviewOf9d61661(GPT11_ReviewOf7d7e519):
    """GPT review of 9d61661: a failed publication applicable when the withdrawal link also fails or the publisher dies
    before it (P1); errors opening or taking publish.lock escaped as exceptions (P2)."""

    def failed_publication(self, letter, extra_patch):
        D = load("dispatch.py")
        st = self.dir / f"wd-{letter}"
        resp = self.attempt(st, letter, self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, decp = self.dec(letter)
        orig_sync, orig_unlink, orig_link = D._fsync_dir, Path.unlink, os.link
        links = {"n": 0}

        def failing_sync(d):
            raise OSError(5, "Input/output error")

        def unlink(path, *a, **k):
            if path.name == "reply.txt.binding.json":
                raise OSError(30, "Read-only file system")
            return orig_unlink(path, *a, **k)

        def link(src, dst, *a, **k):  # the bundle's two names link; any later link fails (a read-only filesystem)
            links["n"] += 1
            if links["n"] > 2:
                raise OSError(30, "Read-only file system")
            return orig_link(src, dst, *a, **k)
        D._fsync_dir, Path.unlink = failing_sync, unlink
        D.os = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        D.os.link = link
        extra_patch(D)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        finally:
            D._fsync_dir, Path.unlink, D.os = orig_sync, orig_unlink, os
        return rc, buf.getvalue(), resp.parent / "reply.txt", decp, D

    def test_p1_a_failed_publication_is_refused_even_when_no_new_link_can_be_made(self):
        rc, out, reply, decp, D = self.failed_publication("a", lambda D: None)
        self.assertEqual(rc, D.PUBLISH_FAILED, out)
        p = self.apply(reply, decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertFalse((self.ws / "txncli" / "a.py").exists())

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_p1_a_publisher_dying_after_a_failed_sync_leaves_nothing_applicable(self):
        D = load("dispatch.py")
        st = self.dir / "death"
        resp = self.attempt(st, "b", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, decp = self.dec("b")
        pid = os.fork()
        if pid == 0:  # the publisher: the directory sync fails, and it dies when it tries to withdraw the binding
            try:
                reached = {"sync": False}

                def failing_sync(d):
                    reached["sync"] = True  # the directory sync's failure, the precondition of the crash point
                    raise OSError(5, "Input/output error")
                orig_unlink = Path.unlink

                def die_at_binding(path, *a, **k):
                    if path.name == "reply.txt.binding.json":
                        # the intended crash point, only after the failed sync (GPT on a8fffac and 4f4a10d, P3)
                        os._exit(77 if reached["sync"] else 1)
                    return orig_unlink(path, *a, **k)
                D._fsync_dir, Path.unlink = failing_sync, die_at_binding
                with contextlib.redirect_stdout(io.StringIO()):
                    D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
            finally:
                os._exit(1)  # returned or raised before the crash point: the probe did not reach it
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8,
                         77, "the publisher did not die at the binding's withdrawal")
        reply = resp.parent / "reply.txt"
        self.assertTrue((resp.parent / "reply.txt.binding.json").exists() and reply.exists(), "not the crash state")
        self.assertEqual(os.stat(reply).st_nlink, 2, "the reply should still have its staged second name")
        p = self.apply(resp.parent / "reply.txt", decp)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertFalse((self.ws / "txncli" / "a.py").exists())

    def lock_failure(self, letter, setup=None, patch=None):
        D = load("dispatch.py")
        st = self.dir / f"lk-{letter}"
        resp = self.attempt(st, letter, self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, _ = self.dec(letter)
        if setup:
            setup(resp.parent)
        undo = patch(D) if patch else None
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                try:
                    rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                except OSError as exc:
                    self.fail(f"a lock error escaped after settlement: {exc!r}")
        finally:
            if undo:
                undo()
        self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
        self.assertIn("response.json", buf.getvalue())
        self.assertFalse((resp.parent / "reply.txt.binding.json").exists())

    def test_p2_a_lock_that_cannot_be_opened_is_a_controlled_failure(self):
        def patch(D):
            real = os.open
            fake = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})

            def open_(path, flags, *a, **k):
                if os.path.basename(str(path)) == "publish.lock":
                    raise OSError(5, "Input/output error")
                return real(path, flags, *a, **k)
            fake.open = open_
            D.os = fake
            return lambda: setattr(D, "os", os)
        self.lock_failure("c", patch=patch)

    def test_p2_a_lock_that_cannot_be_taken_is_a_controlled_failure(self):
        import fcntl

        def patch(D):
            real = fcntl.flock

            def flock(fd, op):
                raise OSError(37, "No locks available")
            fcntl.flock = flock
            return lambda: setattr(fcntl, "flock", real)
        self.lock_failure("d", patch=patch)

    def test_p2_a_symlinked_lock_is_a_controlled_failure(self):
        def setup(priv):
            target = self.dir / "elsewhere.lock"
            target.write_text("")
            os.symlink(target, priv / "publish.lock")
        self.lock_failure("e", setup=setup)


class GPT16_ReviewOfA8fffac(GPT11_ReviewOf7d7e519):
    """GPT review of a8fffac: an error closing publish.lock overrode the publication's outcome (P2)."""

    def closing_fails(self, D):
        """os.close in dispatch.py closes the descriptor, then raises EIO when it was publish.lock's."""
        real_close = os.close
        fake = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})

        def close(fd):
            name = os.readlink(f"/proc/self/fd/{fd}") if os.path.isdir("/proc/self/fd") else ""
            real_close(fd)
            if name.endswith("publish.lock"):
                raise OSError(5, "Input/output error")
        fake.close = close
        D.os = fake

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc/self/fd to name the descriptor")
    def test_p2_a_committed_publication_stays_a_success_when_the_lock_cannot_be_closed(self):
        D = load("dispatch.py")
        st = self.dir / "close-ok"
        resp = self.attempt(st, "a", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, decp = self.dec("a")
        self.closing_fails(D)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf, contextlib.redirect_stderr(io.StringIO()):
                try:
                    rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                except OSError as exc:
                    self.fail(f"a lock close error escaped after the commit: {exc!r}")
        finally:
            D.os = os
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(self.apply(resp.parent / "reply.txt", decp).returncode, 0)

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc/self/fd to name the descriptor")
    def test_p2_a_lock_failure_keeps_its_report_when_the_lock_cannot_be_closed(self):
        import fcntl
        D = load("dispatch.py")
        st = self.dir / "close-fail"
        resp = self.attempt(st, "b", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, _ = self.dec("b")
        self.closing_fails(D)
        real_flock = fcntl.flock

        def flock(fd, op):
            raise OSError(37, "No locks available")
        fcntl.flock = flock
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf, contextlib.redirect_stderr(io.StringIO()):
                try:
                    rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                except OSError as exc:
                    self.fail(f"a lock close error replaced the controlled failure: {exc!r}")
        finally:
            D.os, fcntl.flock = os, real_flock
        self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
        self.assertIn("response.json", buf.getvalue())
        self.assertFalse((resp.parent / "reply.txt.binding.json").exists())


class GPT17_ReviewOf4f4a10d(GPT16_ReviewOfA8fffac):
    """GPT review of 4f4a10d: the close-error note, written to a failing stderr, replaced the outcome (P2)."""

    @contextlib.contextmanager
    def failing_stderr(self):
        """fd 2 and sys.stderr both fail on write (/dev/full), as a full disk or a closed pipe would."""
        class Broken(io.TextIOBase):
            def write(self, s):
                raise OSError(28, "No space left on device")
        saved, full = os.dup(2), os.open("/dev/full", os.O_WRONLY)
        os.dup2(full, 2)
        try:
            with contextlib.redirect_stderr(Broken()):
                yield
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            os.close(full)

    @unittest.skipUnless(os.path.exists("/dev/full") and os.path.isdir("/proc/self/fd"), "needs /dev/full and /proc")
    def test_p2_a_failing_stderr_never_replaces_the_outcome(self):
        import fcntl
        for name, letter in (("committed", "c"), ("lock failure", "d")):
            with self.subTest(name):
                D = load("dispatch.py")
                st = self.dir / f"stderr-{letter}"
                resp = self.attempt(st, letter, self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
                dec, decp = self.dec(letter)
                self.closing_fails(D)
                real_flock = fcntl.flock
                if name == "lock failure":
                    fcntl.flock = lambda fd, op: (_ for _ in ()).throw(OSError(37, "No locks available"))
                try:
                    with contextlib.redirect_stdout(io.StringIO()) as buf, self.failing_stderr():
                        try:
                            rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
                        except OSError as exc:
                            self.fail(f"{name}: a stderr error replaced the outcome: {exc!r}")
                finally:
                    D.os, fcntl.flock = os, real_flock
                if name == "committed":
                    self.assertEqual(rc, 0, buf.getvalue())
                    self.assertEqual(self.apply(resp.parent / "reply.txt", decp).returncode, 0)
                else:
                    self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
                    self.assertIn("response.json", buf.getvalue())

    @unittest.skipUnless(os.path.exists("/dev/full") and os.path.isdir("/proc/self/fd"), "needs /dev/full and /proc")
    def test_p2_the_process_exit_status_survives_a_failing_stderr(self):
        # a failed buffered write left pending would fail again at interpreter shutdown (exit 120)
        st = self.dir / "stderr-proc"
        resp = self.attempt(st, "e", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        dec, _ = self.dec("e")
        script = self.dir / "run_report.py"
        script.write_text(f"""
import importlib.util, json, os, sys
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location("d", {str(GROK / "dispatch.py")!r})
D = importlib.util.module_from_spec(spec); spec.loader.exec_module(D)
real_close = os.close
fake = SimpleNamespace(**{{k: getattr(os, k) for k in dir(os) if not k.startswith("__")}})
def close(fd):
    name = os.readlink(f"/proc/self/fd/{{fd}}")
    real_close(fd)
    if name.endswith("publish.lock"):
        raise OSError(5, "Input/output error")
fake.close = close
D.os = fake
rc = D.report_real(SimpleNamespace(state_dir=Path({str(st)!r})), 0, Path({str(resp)!r}), json.loads({json.dumps(json.dumps(dec))}))
print("RC", rc)
raise SystemExit(rc)
""")
        with open("/dev/full", "w") as full:
            p = subprocess.run([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=full, text=True, timeout=60,
                               env={k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"})
        self.assertIn("RC 0", p.stdout)
        self.assertEqual(p.returncode, 0, p.stdout)


for _name in [n for n in vars(GPT11_ReviewOf7d7e519) if n.startswith("test_")]:
    setattr(GPT12_ReviewOf11f931c, _name, None)  # GPT11's own tests run once, in GPT11
    setattr(GPT14_ReviewOf10e5671, _name, None)
    setattr(GPT15_ReviewOf9d61661, _name, None)
    setattr(GPT16_ReviewOfA8fffac, _name, None)
    setattr(GPT17_ReviewOf4f4a10d, _name, None)
for _name in [n for n in vars(GPT16_ReviewOfA8fffac) if n.startswith("test_")]:
    setattr(GPT17_ReviewOf4f4a10d, _name, None)  # GPT16's own tests run once, in GPT16


class GPT12_ReviewOf78a99a4(Base):
    """GPT review of 78a99a4: account-default web search, a POST after a late timer, a log close error after the send,
    an HTTP 200 with no completion reported as success, a stray END line that still overwrote a file."""

    def test_f1_every_request_disables_web_search_and_refuses_search_variants(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                ledger=self.spend, request_log=self.log, kind="t", label="t")
        sent = json.loads(rec.calls[0].data)
        self.assertEqual(sent.get("plugins"), [{"id": "web", "enabled": False}],
                         "an account default could add a web search the reservation does not cover")
        for variant in (MODEL + ":online", MODEL + ":nitro"):
            with self.subTest(variant):
                rec = Recorder(payload=reply())
                OR.OPENER_FACTORY = rec.factory
                with self.assertRaises(OR.BudgetError):
                    OR.chat({"model": variant, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100},
                            PRICE, ledger=self.spend, request_log=self.log, kind="t", label="t")
                self.assertEqual(rec.calls, [])

    def test_f2_nothing_is_sent_after_the_deadline_even_when_the_timer_is_late(self):
        import http.client as _hc
        import threading as _th
        OR = load("openrouter.py")
        port, got = GPT10_ReviewOf5184083._answering_server(self)

        class LateTimer:  # the timer callback is delayed past the whole call
            def __init__(self, *a, **k):
                self.daemon = True

            def start(self):
                pass

            def cancel(self):
                pass
        OR.threading = SimpleNamespace(Timer=LateTimer, Lock=_th.Lock, Thread=_th.Thread, local=_th.local)
        real_connect = _hc.HTTPConnection.connect

        def slow_connect(conn):  # connected (and registered) in time, then delayed before the first send
            real_connect(conn)
            time.sleep(1.5)
        _hc.HTTPConnection.connect = slow_connect
        try:
            OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
            OR.OPENER_FACTORY = OR._opener
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=1.0)
        finally:
            _hc.HTTPConnection.connect = real_connect
            OR.threading = _th
        time.sleep(0.5)
        self.assertEqual([g for g in got if g], [], "the POST started after the deadline")
        self.assertEqual(r["cost-micro"], r["worst-case-micro"])
        self.assertIn("deadline", r["error"] or "")

    def test_f3_a_log_close_error_after_the_send_keeps_the_settled_reply(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        fds = []
        real_open_log = OR._open_log
        OR._open_log = lambda *a, **k: fds.append(real_open_log(*a, **k)) or fds[-1]

        def close(fd):
            os.close(fd)
            if fds and fd == fds[0]:
                raise OSError(5, "Input/output error")
        fake = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        fake.close = close
        OR.os = fake
        try:
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t")
        except OSError:
            self.fail("a request-log close error after the send discarded the settled reply")
        finally:
            OR.os = os
        self.assertTrue(r["settled"])
        self.assertEqual(OR.content_of(r["response"]), OR.content_of(reply()))

    def test_f4_an_http_200_with_no_completion_is_not_a_successful_dispatch(self):
        for name, mutate in (("no choices", lambda d: d.update(choices=[])),
                             ("non-string content", lambda d: d["choices"][0]["message"].update(content=None)),
                             ("cut at max_tokens", lambda d: d["choices"][0].update(finish_reason="length")),
                             ("error in the body", lambda d: d.update(error={"message": "upstream failed"}))):
            with self.subTest(name):
                doc = reply()
                mutate(doc)
                self.use_state_root(self.dir / f"root-{name.replace(' ', '-')}")  # fresh ledgers: no replay refusal
                bp, pp, dp, _ = self.decided()
                state = self.dir / "state"
                if state.exists():
                    shutil.rmtree(state)
                rc, rec, D, _ = self.dispatch(bp, pp, dp, rec=Recorder(payload=doc))
                self.assertEqual(len(rec.calls), 1)
                self.assertNotEqual(rc, 0, f"{name}: reported as a successful dispatch\n{self.out}")
                self.assertFalse((state / "response-content.txt").exists())
                # this branch's convention (owner decision, #192; the coordinator's decision for the merged head): a
                # reply cut off at max_tokens with a message is INCOMPLETE (7), not UNVERIFIED; the rest are 5
                if name == "cut at max_tokens":
                    self.assertEqual(rc, D.INCOMPLETE_RC, self.out)
                    self.assertTrue((state / "response-content.INCOMPLETE.txt").exists())
                else:
                    self.assertEqual(rc, D.UNVERIFIED_RC, self.out)
                self.assertEqual(list(state.glob("dispatch-*/reply.txt*")), [], "no bundle for an unverified reply")

    def test_f5_a_stray_end_line_writes_nothing_and_leaves_the_file_intact(self):
        A = load("apply_files.py")
        (self.ws / "txncli").mkdir()
        target = self.ws / "txncli" / "note.txt"
        target.write_text("orig\n", encoding="utf-8")
        text = "=== FILE: txncli/note.txt ===\nfirst\n=== END FILE ===\nsecond\n=== END FILE ===\n"
        written, discarded = A.apply(self.brief(permittedEffects=["txncli/"]), text)
        self.assertEqual(written, [])
        self.assertEqual(target.read_text(encoding="utf-8"), "orig\n", "an ambiguous reply overwrote the file")


class GPT13_ReviewOf849d164(Base):
    """GPT review of 849d164: a stale verified output left for the applier, a completion without finish_reason stop
    published, a reply completing after the deadline kept, and publication errors after settlement."""

    def _resp_file(self, doc):
        resp = self.dir / "response.json"
        write_record(resp, json.dumps({"status": 200, "identity-ok": True, "settled": True, "response": doc,
                                    "model-reported": MODEL, "provider-reported": "xAI", "prompt-tokens": 1,
                                    "completion-tokens": 1, "reasoning-tokens": None, "cost-usd": 0.0,
                                    "cost-source": "t"}), encoding="utf-8")
        return resp

    def test_f1_a_failed_dispatch_never_leaves_an_earlier_verified_output(self):
        bp, pp, dp, _ = self.decided()
        rc, rec, D, _ = self.dispatch(bp, pp, dp)
        state = self.dir / "state"
        self.assertEqual(rc, 0, self.out)
        self.assertTrue((state / "response-content.txt").exists())
        bad = reply()
        bad["choices"][0]["finish_reason"] = "length"
        self.use_state_root(self.dir / "root-2")
        bp, pp, dp, _ = self.decided()
        rc, rec, D, _ = self.dispatch(bp, pp, dp, rec=Recorder(payload=bad))
        self.assertNotEqual(rc, 0)
        self.assertFalse((state / "response-content.txt").exists(),
                         "the first run's verified output is still there after a failed second run")

    def test_f1_the_applier_requires_a_binding_matching_decision_brief_and_content(self):
        # adapted on merging c2554df: the same checks through this branch's bundle (--state-dir, --attempt, --decision)
        # instead of --reply/--manifest: no bundle, another decision, other content are refused; the bundle applies
        bp, pp, dp, dec = self.decided()
        rc, rec, D, _ = self.dispatch(bp, pp, dp)
        self.assertEqual(rc, 0, self.out)
        state = self.dir / "state"
        bundle = next(state.glob("dispatch-*/reply.txt"))
        attempt = bundle.parent.name.removeprefix("dispatch-")
        self.assertFalse((state / "response-content.manifest.json").exists(), "no shared-name manifest")
        A = load("apply_files.py")

        def run(*argv):
            with mock.patch.object(sys, "argv", ["apply_files.py", *argv]), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    return A.main()
                except SystemExit as exc:
                    return exc.code
        target = self.ws / "txncli" / "a.py"
        self.assertNotEqual(run("--brief", str(bp), "--reply", str(state / "response-content.txt")), 0,
                            "applied without a bundle")
        self.assertFalse(target.exists())
        other = self.write("other-decision.json", dict(dec, **{"decision-sha256": "0" * 64}))
        for name, argv in (("other decision", ["--decision", str(other), "--state-dir", str(state), "--attempt", attempt]),
                           ("no such attempt", ["--decision", str(dp), "--state-dir", str(state), "--attempt", "f" * 32])):
            with self.subTest(name):
                self.assertNotEqual(run("--brief", str(bp), *argv), 0)
                self.assertFalse(target.exists())
        os.chmod(bundle, 0o600)
        original = bundle.read_bytes()
        bundle.write_bytes(original + b"\n# changed\n")
        with self.subTest("other content"):
            self.assertNotEqual(run("--brief", str(bp), "--decision", str(dp), "--state-dir", str(state),
                                    "--attempt", attempt), 0)
            self.assertFalse(target.exists())
        bundle.write_bytes(original)
        self.assertEqual(run("--brief", str(bp), "--decision", str(dp), "--state-dir", str(state), "--attempt", attempt), 0)
        self.assertTrue(target.exists())

    def test_f2_only_one_text_choice_finished_with_stop_is_a_usable_completion(self):
        D = load("dispatch.py")
        for name, mutate in (("finish_reason null", lambda d: d["choices"][0].update(finish_reason=None)),
                             ("tool_calls", lambda d: d["choices"][0].update(finish_reason="tool_calls")),
                             ("unknown", lambda d: d["choices"][0].update(finish_reason="weird")),
                             ("object", lambda d: d["choices"][0].update(finish_reason={"x": 1})),
                             ("two choices", lambda d: d["choices"].append(dict(d["choices"][0])))):
            with self.subTest(name):
                doc = reply()
                mutate(doc)
                state = self.dir / f"st-{name.replace(' ', '-')}"
                state.mkdir()
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = D.report_real(SimpleNamespace(state_dir=state), 0, self._resp_file(doc))
                self.assertNotEqual(rc, 0, f"{name}: published as a usable completion")
                self.assertFalse((state / "response-content.txt").exists())

    def test_f3_a_reply_completing_after_the_deadline_is_a_timeout(self):
        import threading as _th
        OR = load("openrouter.py")

        class LateTimer:
            def __init__(self, *a, **k):
                self.daemon = True

            def start(self):
                pass

            def cancel(self):
                pass
        OR.threading = SimpleNamespace(Timer=LateTimer, Lock=_th.Lock, Thread=_th.Thread, local=_th.local)
        # late by the transport's own clock, as in GPT15's n1: no wall-clock race before the send (the coordinator on
        # 2bae03c)
        late = LateByClock(reply())
        late.install(OR)
        try:
            r = OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 100}, PRICE,
                        ledger=self.spend, request_log=self.log, kind="t", label="t", timeout=60)
        finally:
            OR.threading, OR.time = _th, time
        self.assertEqual(len(late.calls), 1, "the request was not sent")
        self.assertGreater(late.read_late, 0, "the transport never read the clock after the reply made it late")
        self.assertIsNone(r["response"], "a reply that completed after the deadline was kept")
        # the worst case, or the readable usage.cost ($0.0123) when higher: a refused body still
        # proves its readable charge (GPT round 15, N1)
        self.assertEqual(r["cost-micro"], max(r["worst-case-micro"], 12300))
        self.assertIn("deadline", r["error"] or "")

    def test_f4_a_publication_failure_after_settlement_is_reported_not_raised(self):
        # adapted on merging c2554df: the failures are injected where this branch publishes (the bundle's private
        # create/write, and the link that names it), with the decision, and the code is PUBLISH_FAILED (9)
        D = load("dispatch.py")
        dec = {"decision-sha256": "a" * 64, "brief-sha256": "b" * 64, "profile-model": MODEL}
        real_open = os.open

        def full_disk_open(path, flags, *a, **k):
            if os.path.basename(str(path)).startswith(".reply.txt"):
                raise OSError(28, "No space left on device")
            return real_open(path, flags, *a, **k)
        fake_os = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
        fake_os.path = os.path
        for name, attr, value in (("create or write", "open", full_disk_open),
                                  ("link", "link", lambda a, b: (_ for _ in ()).throw(OSError(5, "Input/output error")))):
            with self.subTest(name):
                priv = self.dir / f"st-{name.split()[0]}" / ("dispatch-" + "a" * 32)
                priv.mkdir(mode=0o700, parents=True)
                (priv / "auth.json").write_text("{}")
                resp = priv / "response.json"
                write_record(resp, self._resp_file(reply()).read_text())
                setattr(fake_os, attr, value)
                D.os = fake_os
                buf = io.StringIO()
                try:
                    with contextlib.redirect_stdout(buf):
                        rc = D.report_real(SimpleNamespace(state_dir=priv.parent), 0, resp, dec)
                except OSError as exc:
                    self.fail(f"{name}: a publication error escaped after settlement ({exc})")
                finally:
                    D.os = os
                    setattr(fake_os, attr, getattr(os, attr))
                self.assertEqual(rc, D.PUBLISH_FAILED, buf.getvalue())
                self.assertIn("response.json", buf.getvalue(), "the retained private response record is not named")
                self.assertEqual(sorted(p.name for p in priv.iterdir() if p.name != "publish.lock"), ["auth.json", "response.json"])


class GPT14_ReviewOfC2554df(Base):
    """GPT review round 14 (of c2554df, applying unchanged at 10e5671): readable billing evidence discarded (F1);
    preparation and lock waits outside the deadline (F2)."""

    BODY = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1000}
    PRICE5 = {"input-per-mtok": 2.5, "output-per-mtok": 5.0, "request-usd": 0}

    def _chat(self, OR, doc, **kw):
        OR.OPENER_FACTORY = Recorder(payload=doc).factory
        return OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t", **kw)

    def test_f1_one_readable_token_count_is_proof_on_its_own(self):
        for name, usage, floor in (("bad prompt count", {"prompt_tokens": "bad", "completion_tokens": 100000,
                                                          "cost": 0.001}, 500_000),
                                   ("bad completion count", {"prompt_tokens": 100000, "completion_tokens": "bad",
                                                             "cost": 0.001}, 250_000),
                                   ("reasoning without completion", {"prompt_tokens": "bad",
                                                                     "completion_tokens_details": {"reasoning_tokens": 100000}},
                                    500_000)):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{name.replace(' ', '-')}")
                OR = load("openrouter.py")
                r = self._chat(OR, reply(usage=usage))
                self.assertGreaterEqual(r["cost-micro"], floor, f"{name}: readable evidence discarded")
                self.assertGreaterEqual(OR.spent_micro(self.spend), floor)

    def test_f1_a_dropped_reply_keeps_its_readable_billing_evidence(self):
        deep = 1
        for _ in range(200):
            deep = [deep]
        for name, bad in (("lone surrogate", "\ud800"), ("nested too deep", deep)):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{name.replace(' ', '-')}")
                OR = load("openrouter.py")
                doc = reply(usage={"prompt_tokens": 10, "completion_tokens": 10, "cost": 3.0})
                doc["id"] = bad
                r = self._chat(OR, doc)
                self.assertIsNone(r["response"], "control: the unusable reply itself is still dropped")
                self.assertGreaterEqual(r["cost-micro"], 3_000_000, f"{name}: the readable $3 charge was lost")
                self.assertGreaterEqual(OR.spent_micro(self.spend), 3_000_000)

    def test_f2_a_lock_wait_counts_against_the_deadline(self):
        import fcntl
        import threading as _th
        OR = load("openrouter.py")
        OR.ensure_parent(self.spend)
        lock = os.open(str(self.spend) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        _th.Timer(0.2, lambda: (fcntl.flock(lock, fcntl.LOCK_UN), os.close(lock))).start()
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.BudgetError):
            OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                    timeout=0.05)
        self.assertEqual(rec.calls, [], "the request went out with a fresh deadline after the lock wait")
        self.assertEqual(OR.spent_micro(self.spend), 0, "nothing was sent: the reservation must be released")

    def test_f2_an_absolute_deadline_already_spent_refuses_before_sending(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.BudgetError):
            OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                    deadline_at=time.monotonic() - 1)
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_f2_a_failing_recheck_after_the_waits_refuses_before_sending(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.BudgetError) as cm:
            OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                    recheck=lambda: "brief deadline passed while waiting")
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))
        # the recheck's own reason is what the refusal reports (GPT round 15: the old assertion could not fail)
        self.assertIn("brief deadline passed while waiting", str(cm.exception))
        self.assertIsInstance(cm.exception, OR.RecheckRefused)

    def test_f2_the_child_rechecks_its_gates_after_blocking_preparation(self):
        bp, pp, dp, _ = self.decided()

        def late_gate(D, OR):  # the gates pass when the child starts, then fail by the time the call would go out
            calls, real_verify = [], D.verify

            def verify(args, child=False):
                if child:
                    calls.append(1)
                    if len(calls) >= 2:
                        return None, None, "brief deadline passed while waiting for the spend ledger"
                return real_verify(args, child=child)
            D.verify = verify
        rc, rec, D, _ = self.dispatch(bp, pp, dp, prepare=late_gate)
        self.assertEqual(rec.calls, [], "sent although the gates no longer pass")
        self.assertNotEqual(rc, 0, self.out)



class GPT15_ReviewOf30c998f(Base):
    """GPT round 15 on 30c998f: billing evidence lost on a short or late body (N1); an unbounded recheck and lock wait
    (N2); a refusal after the waits reported as a budget refusal (N6)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5

    def test_n1_a_short_body_keeps_its_readable_billing_evidence(self):
        body = json.dumps(reply(usage={"prompt_tokens": 10, "completion_tokens": 10, "cost": 3.0})).encode()

        def short(conn, stop):  # complete JSON, one declared byte never sent
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(body) + 1).encode() + b"\r\n\r\n" + body)
        OR = load("openrouter.py")
        port = GPT11_ReviewOfAa4e45d._serve(self, short)
        OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
        OR.OPENER_FACTORY = OR._opener
        r = OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                    timeout=5.0)
        self.assertIsNone(r["response"], "control: the short reply itself is still refused")
        self.assertIn("incomplete", r["error"] or "")
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the readable $3 charge was lost with the short body")
        self.assertGreaterEqual(OR.spent_micro(self.spend), 3_000_000)

    def test_n1_a_late_body_keeps_its_readable_billing_evidence(self):
        import threading as _th
        OR = load("openrouter.py")

        class LateTimer:
            def __init__(self, *a, **k):
                self.daemon = True

            def start(self):
                pass

            def cancel(self):
                pass
        OR.threading = SimpleNamespace(Timer=LateTimer, Lock=_th.Lock, Thread=_th.Thread, local=_th.local)
        # the body arrives late by the transport's own clock, which stands still until the reply: no wall-clock race
        # with the work before the send (gate-older-toolchain on 2bae03c refused at a 0.05 s real deadline before
        # sending), and a stopped test process cannot move it (the coordinator on 2bae03c)
        late = LateByClock(reply(usage={"prompt_tokens": 10, "completion_tokens": 10, "cost": 3.0}))
        late.install(OR)
        try:
            r = OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                        timeout=60)
        finally:
            OR.threading, OR.time = _th, time
        self.assertEqual(len(late.calls), 1, "the request was not sent")
        self.assertGreater(late.read_late, 0, "the transport never read the clock after the reply made it late")
        self.assertIsNone(r["response"])
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the readable $3 charge was lost with the late body")

    def test_n2_a_blocking_recheck_is_bounded_and_the_reservation_released(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        entered, returned, waited, release = threading.Event(), threading.Event(), [], threading.Event()

        def recheck():  # the hold: entered, then held until the test releases it (at most BLOCK_S)
            entered.set()
            waited.append(release.wait(BLOCK_S))
            returned.set()
        # the handshake (#185 round 20, F4), not a sampled state: the recheck entered its hold before the call gave up
        # on it, the call returned while the hold was still held, and the held wait itself returned on the release.
        # The deadline (2 s) is above any stop of the test process (the break test stops it for up to 1.5 s), so the
        # recheck always runs: one declared case, no branch on what happened
        t0 = time.monotonic()
        try:
            with self.assertRaises(OR.RecheckRefused) as cm:
                OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                        deadline_at=time.monotonic() + 2.0, recheck=recheck)
            elapsed = time.monotonic() - t0
            self.assertTrue(entered.is_set(), "the recheck never entered its hold")
            self.assertEqual(waited, [], "the hold ended before the call returned")
        finally:
            release.set()
            returned.wait(BLOCK_S)
        self.assertEqual(waited, [True], "the held wait did not return on the release")
        self.assertLess(elapsed, BOUND_S, f"the recheck held the call {elapsed:.1f} s past its 2 s deadline")
        msg = str(cm.exception)
        self.assertIn("the recheck before sending did not finish before the call's deadline", msg)
        self.assertIn("nothing", msg)  # "nothing sent" / "nothing reserved or sent"
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_n2_no_recheck_runs_once_the_deadline_has_passed(self):
        # on a transport clock the test moves (GPT round 25 on #187, F5: a real 0.2 s deadline failed when the test
        # process was stopped before the reservation): the clock stands still until the real reservation has
        # returned, then jumps past the deadline, so the deadline passes exactly while reserving, however the test
        # process is scheduled
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        clock = SimpleNamespace(now=1000.0, late_reads=0, jumped=False)

        def monotonic():
            clock.late_reads += clock.jumped
            return clock.now
        OR.time = SimpleNamespace(monotonic=monotonic, sleep=time.sleep)
        called, after = [], []
        real_reserve = OR.reserve
        deadline = clock.now + 600

        def slow_reserve(*a, **k):  # the deadline passes while reserving
            out = real_reserve(*a, **k)
            clock.now = deadline + 1  # after the reservation completed: the deadline has now passed
            clock.jumped = True
            after.append(clock.now)  # the witness: the pause really outlasted the deadline
            return out
        OR.reserve = slow_reserve
        with self.assertRaises(OR.BudgetError):
            OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                    deadline_at=deadline, recheck=lambda: called.append(1))
        self.assertEqual(len(after), 1, "the reservation's pause never ran")
        self.assertGreaterEqual(after[0], deadline, "the pause ended before the deadline")
        self.assertGreater(clock.late_reads, 0, "the transport never read its clock after the deadline passed")
        self.assertEqual(called, [], "the recheck ran after the deadline had already passed")
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_n2_the_spend_ledger_lock_wait_is_bounded_by_the_deadline(self):
        import fcntl
        import threading as _th
        OR = load("openrouter.py")
        OR.ensure_parent(self.spend)
        lock_path = os.path.realpath(str(self.spend) + ".lock")
        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)  # the hold is taken before the call starts
        release, waited = _th.Event(), []
        holder = _th.Thread(target=lambda: (waited.append(release.wait(BLOCK_S)), fcntl.flock(lock, fcntl.LOCK_UN),
                                            os.close(lock)), daemon=True)
        holder.start()
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        flock, refused = contended_flock(fcntl, lock_path)
        # the handshake (#185 round 20, F4): the call met the held lock (a non-blocking attempt refused), returned
        # while it was still held, and the holder's wait returned on the release. The deadline (2 s) is above any stop
        # of the test process, so the call always reaches the lock
        t0 = time.monotonic()
        try:
            with mock.patch.object(fcntl, "flock", flock), self.assertRaises(OR.BudgetError) as cm:
                OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t",
                        timeout=2.0)
            elapsed = time.monotonic() - t0
            self.assertEqual(waited, [], "the holder let go before the call returned")
        finally:
            release.set()
            holder.join(BLOCK_S)  # the holder releases before cleanup
        self.assertGreater(len(refused), 0, "the call never met the held lock")
        self.assertEqual(waited, [True], "the holder's wait did not return on the release")
        self.assertIn("stayed locked past the call's deadline", str(cm.exception))
        self.assertLess(elapsed, BOUND_S, f"waited {elapsed:.1f} s for the ledger lock past a 2 s deadline")
        self.assertEqual(rec.calls, [])

    def test_n6_a_refusal_after_the_waits_is_a_child_refusal_exit_3(self):
        bp, pp, dp, _ = self.decided()

        def late_gate(D, OR):
            calls, real_verify = [], D.verify

            def verify(args, child=False):
                if child:
                    calls.append(1)
                    if len(calls) >= 2:
                        return None, None, "brief deadline passed while waiting for the spend ledger"
                return real_verify(args, child=child)
            D.verify = verify
        rc, rec, D, _ = self.dispatch(bp, pp, dp, prepare=late_gate)
        self.assertEqual(rec.calls, [])
        self.assertEqual(rc, D.REFUSED, f"a gate refusal after the waits must exit 3, as at child_verify\n{self.out}")
        self.assertIn("REFUSED in the sending child", self.out)
        self.assertNotIn("(budget)", self.out)



class GPT16_ReviewOf7587d98(Base):
    """GPT round 16 on 7587d98 (applying unchanged at 123c01b): an unbounded, silent release (R16-1); the deadline
    not enforced end to end (R16-2); billing evidence lost when the whole JSON cannot be decoded (R16-3); a recheck
    worker that dies without a result lets the call go out (R16-4)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    PAID = ('{"id":"g","model":"%s","provider":"xAI","usage":{"prompt_tokens":%s,"completion_tokens":10,"cost":3.0},'
            '"choices":[{"message":{"content":"%s"},"finish_reason":"stop"}]}')

    def _raw(self, OR, read):
        class Raw(FakeResp):
            def __init__(self):
                self.status = 200

            def read(self, n=-1):
                return read()
        calls = []

        class Opener:
            def open(self, req, timeout=None):
                calls.append(req)
                return Raw()
        OR.OPENER_FACTORY = Opener
        return calls

    def _chat(self, OR, **kw):
        return OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t", **kw)

    # R16-1: the release of an unsent reservation is bounded, and a failed release says what stays charged
    def test_r16_1_a_contended_release_is_bounded_and_names_the_charged_reservation(self):
        import fcntl
        import threading as _th
        OR = load("openrouter.py")
        OR.CLEANUP_MARGIN_S = 0.3
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        holder, release, waited, held = [], _th.Event(), [], []
        lock_path = os.path.realpath(str(self.spend) + ".lock")

        def recheck():  # another process takes the ledger lock, then the gates fail
            fd = os.open(lock_path, os.O_RDWR)
            real_flock(fd, fcntl.LOCK_EX)
            held.append(True)  # from here on the release must meet the held lock
            t = _th.Thread(target=lambda: (waited.append(release.wait(BLOCK_S)), real_flock(fd, fcntl.LOCK_UN),
                                           os.close(fd)), daemon=True)
            t.start()
            holder.append(t)
            return "brief deadline passed"
        real_flock = fcntl.flock
        flock, refused = contended_flock(fcntl, lock_path, flag=held)
        # the handshake (#185 round 20, F4): the hold was taken in the recheck, the release met it (a non-blocking
        # attempt refused after the hold), the call returned while it was still held, and the holder's wait returned
        # on the release
        t0 = time.monotonic()
        try:
            with mock.patch.object(fcntl, "flock", flock), self.assertRaises(OR.BudgetError) as cm:
                self._chat(OR, deadline_at=time.monotonic() + 2.0, recheck=recheck)
            elapsed = time.monotonic() - t0
            self.assertEqual(waited, [], "the holder let go before the call returned")
        finally:
            release.set()
            for t in holder:
                t.join(BLOCK_S)
        self.assertEqual(held, [True], "the recheck never took the lock")
        self.assertGreater(len(refused), 0, "the release never met the held lock")
        self.assertEqual(waited, [True], "the holder's wait did not return on the release")
        self.assertLess(elapsed, BOUND_S, f"the release waited {elapsed:.1f} s on the ledger lock")
        self.assertEqual(rec.calls, [])
        self.assertIn("stays charged", str(cm.exception))
        self.assertGreater(OR.spent_micro(self.spend), 0, "fail closed: the unreleased reservation still counts")

    def test_r16_1_a_failed_release_is_reported_with_its_call_id(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real_settle = OR.settle
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OSError(5, "Input/output error"))
        try:
            with self.assertRaises(OR.BudgetError) as cm:
                self._chat(OR, recheck=lambda: "authorization expired")
        finally:
            OR.settle = real_settle
        call_ids = [e["call-id"] for e in OR.read_ledger(self.spend) if e["entry"] == "reserve"]
        self.assertEqual(len(call_ids), 1)
        self.assertIn(call_ids[0], str(cm.exception), "the refusal hides which reservation stays charged")
        self.assertIn("stays charged", str(cm.exception))

    # R16-2: the deadline is enforced at every step, not only after the waits
    def test_r16_2_an_expired_deadline_refuses_even_with_a_free_lock(self):
        OR = load("openrouter.py")
        with self.assertRaises(OR.RecheckRefused):
            with OR.locked(self.spend, time.monotonic() - 1):
                pass

    def test_r16_2_an_expired_deadline_at_entry_is_a_deadline_refusal_not_a_budget_one(self):
        OR = load("openrouter.py")
        x = OR.reserve(self.spend, 4_499_000, 4.5, {})
        OR.settle(self.spend, x, 4_499_000, {})
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.RecheckRefused):
            self._chat(OR, deadline_at=time.monotonic() - 1)
        self.assertEqual(rec.calls, [])

    def test_r16_2_a_slow_pre_send_log_write_is_bounded(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real = OR._write_log
        n, release, done, entered, waited = [], threading.Event(), threading.Event(), threading.Event(), []

        def slow(fd, entry):
            n.append(1)
            if len(n) == 1:
                entered.set()
                waited.append(release.wait(BLOCK_S))
                try:
                    return real(fd, entry)
                finally:
                    done.set()
            return real(fd, entry)
        OR._write_log = slow
        # the handshake (#185 round 20, F4): the write entered its hold, the call returned while it was still held,
        # and the held wait returned on the release. The deadline (2 s) is above any stop of the test process
        t0 = time.monotonic()
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR, deadline_at=time.monotonic() + 2.0)
            elapsed = time.monotonic() - t0
            self.assertTrue(entered.is_set(), "the pre-send log write never entered its hold")
            self.assertEqual(waited, [], "the hold ended before the call returned")
        finally:
            release.set()
            done.wait(BLOCK_S)  # the abandoned write finishes before cleanup
            OR._write_log = real
        self.assertEqual(waited, [True], "the held write did not return on the release")
        self.assertLess(elapsed, BOUND_S, "the pre-send log write held the call past its deadline")
        self.assertEqual(rec.calls, [])
        self.assertEqual(OR.spent_micro(self.spend), 0)

    def test_r16_2_time_spent_building_the_request_counts(self):
        import urllib.request as _ur
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real = _ur.Request
        clock = StillClock().install(OR)  # the deadline passes exactly while the request is built (F5's class)
        built, deadline = [], clock.now + 600

        def slow_request(*a, **k):
            out = real(*a, **k)
            clock.jump_past(deadline)
            built.append(1)
            return out
        _ur.Request = slow_request
        try:
            with self.assertRaises(OR.RecheckRefused):
                self._chat(OR, deadline_at=deadline)
        finally:
            _ur.Request = real
        self.assertEqual(built, [1], "the request was never built")
        self.assertGreater(clock.late_reads, 0, "the transport never read its clock after the deadline passed")
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    # R16-3: readable billing evidence survives a reply that cannot be decoded as a whole
    def test_r16_3_an_absurd_integer_does_not_hide_a_readable_charge(self):
        OR = load("openrouter.py")
        body = (self.PAID % (MODEL, "9" * 5000, "ok")).encode()
        self._raw(OR, lambda: body)
        r = self._chat(OR)
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "a 5000-digit count hid the readable $3 charge")

    def test_r16_3_an_oversized_body_keeps_its_complete_usage_object(self):
        OR = load("openrouter.py")
        OR.MAX_REPLY_BYTES = 2000
        body = (self.PAID % (MODEL, "10", "x" * 5000)).encode()
        self._raw(OR, lambda: body[:OR.MAX_REPLY_BYTES + 1])
        r = self._chat(OR)
        self.assertIsNone(r["response"])
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the oversized body lost its complete usage object")

    def test_r16_3_content_that_looks_like_usage_is_never_evidence(self):
        OR = load("openrouter.py")
        OR.MAX_REPLY_BYTES = 400
        fake = '\\"usage\\":{\\"cost\\":9999}'
        body = ('{"id":"g","choices":[{"message":{"content":"%s %s"}}],"usage":{"cost":3.0}}'
                % (fake, "y" * 2000)).encode()
        self._raw(OR, lambda: body[:OR.MAX_REPLY_BYTES + 1])
        r = self._chat(OR)
        self.assertLess(r["cost-micro"], 9_000_000_000, "text inside the content was taken as usage")

    def test_r16_3_an_incomplete_chunked_read_keeps_its_partial_evidence(self):
        import http.client as _hc
        OR = load("openrouter.py")
        body = (self.PAID % (MODEL, "10", "ok")).encode()

        def cut():
            raise _hc.IncompleteRead(body, 10)
        self._raw(OR, cut)
        r = self._chat(OR)
        self.assertIsNone(r["response"])
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "IncompleteRead.partial held the $3 charge")

    # R16-4: a recheck that ends without a result, or cannot start, refuses
    def test_r16_4_a_recheck_that_ends_without_a_result_refuses(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory

        def dies():
            raise SystemExit(1)
        with self.assertRaises(OR.RecheckRefused):
            self._chat(OR, recheck=dies)
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_r16_4_a_recheck_worker_that_cannot_start_refuses_and_releases(self):
        import threading as _th
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory

        starts = []

        class NoThread(_th.Thread):  # the pre-send log worker starts; the recheck worker (the second) cannot
            def start(self):
                starts.append(1)
                if len(starts) >= 2:
                    raise RuntimeError("can't start new thread")
                return super().start()
        OR.threading = SimpleNamespace(Timer=_th.Timer, Lock=_th.Lock, Thread=NoThread, local=_th.local)
        try:
            with self.assertRaises(OR.RecheckRefused):
                self._chat(OR, recheck=lambda: None)
        finally:
            OR.threading = _th
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))



class GPT17_ReviewOf722752b(Base):
    """GPT round 17 on 722752b: an abandoned log worker on a recycled descriptor (R17-1); preparation errors after the
    reservation (R17-2); a real chunk cut short (R17-3); duplicate billing keys (R17-4); a cleanup deadline that was
    not absolute (R17-5); a failing worker reported as done (R17-6); a UTF-8 BOM (R17-7); the entry check (R17-8)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5

    def _chat(self, OR, **kw):
        return OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t", **kw)

    def test_r17_1_an_abandoned_log_write_never_lands_in_a_recycled_descriptor(self):
        # GPT round 26 on #187, F3: the clock used to jump inside the log worker while _bounded computed its wait on
        # the caller's thread, so by scheduling the caller could wait for the worker to finish and the test passed
        # without an abandoned write. Now no step depends on scheduling: the pre-send log write is held in its worker
        # until the test releases it; the transport's starter returns only when its worker has ended or is that held
        # write, and then moves the clock past the deadline before _bounded computes its wait, which therefore has
        # nothing left. The write is still pending at the refusal, and is released only after unrelated descriptors
        # have taken the freed numbers
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        real = OR._write_log
        clock = StillClock().install(OR)
        deadline = clock.now + 600
        release, changed = threading.Event(), threading.Event()
        log_worker, late, call_fd = [], [], []
        real_open = OR._open_log

        def opened(path, *a, **k):  # the call's own request-log descriptor: the number this test needs recycled
            fd = real_open(path, *a, **k)
            if path == self.log:
                call_fd.append(fd)
            return fd

        def held(fd, entry):
            if not log_worker:  # the first log write, before the send
                log_worker.append(threading.current_thread())
                changed.set()
                if not release.wait(10):
                    raise AssertionError("the held log write was never released")
                late.append(fd)  # it runs only now, after the caller abandoned it
            return real(fd, entry)

        class Watched(threading.Thread):
            def start(self):
                target, done = self._target, threading.Event()

                def run(*a, **k):
                    try:
                        target(*a, **k)
                    finally:
                        done.set()
                        changed.set()
                self._target = run
                super().start()
                while not done.is_set() and not (log_worker and log_worker[0] is self):
                    if not changed.wait(30):
                        raise AssertionError("a transport worker neither ended nor reached the held write")
                    changed.clear()
                if log_worker and log_worker[0] is self and not done.is_set():
                    clock.jump_past(deadline)  # on the caller's thread, before _bounded reads the clock
        OR.threading = SimpleNamespace(**{k: getattr(threading, k) for k in dir(threading) if not k.startswith("__")})
        OR.threading.Thread = Watched
        OR._write_log, OR._open_log = held, opened
        other = self.dir / "unrelated.txt"
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR, deadline_at=deadline)
            self.assertEqual(len(log_worker), 1, "the pre-send log write never started")
            self.assertTrue(log_worker[0].is_alive(), "the log write was not pending when the call was refused")
            self.assertEqual(late, [], "the log write ran before it was released")
            fds = [os.open(other, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600) for _ in range(4)]  # reuse fd numbers
            try:
                # GPT round 27 on #187, R27-F2: the call's own log descriptor, closed when the call was refused, is
                # one of the numbers now held by the unrelated file, so the late write is tested against a recycled
                # number (the worker's private duplicate stays open until it ends, and is not required to be reused)
                self.assertEqual(len(call_fd), 1, "the call opened no request log, or more than one")
                self.assertIn(call_fd[0], fds, "the call's log descriptor was not recycled by the unrelated file")
                release.set()
                log_worker[0].join(30)
                self.assertFalse(log_worker[0].is_alive(), "the released log write never ended")
                self.assertEqual(len(late), 1, "the abandoned write did not run after its release")
            finally:
                for fd in fds:
                    os.close(fd)
        finally:
            release.set()
            OR._write_log, OR.threading, OR._open_log = real, threading, real_open
        self.assertEqual(other.read_text(encoding="utf-8"), "", "the late log line went into an unrelated file")

    def test_r17_2_a_failure_while_building_the_request_releases_and_names_the_reservation(self):
        import urllib.request as _ur
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real = _ur.Request
        _ur.Request = lambda *a, **k: (_ for _ in ()).throw(OSError(22, "bad request object"))
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR)
        finally:
            _ur.Request = real
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0), "the unsent reservation stayed charged")

    def test_r17_2_a_key_removed_before_the_send_releases(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR, recheck=lambda: os.environ.pop("OPENROUTER_API_KEY", None) and None)
        finally:
            os.environ["OPENROUTER_API_KEY"] = DUMMY
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_r17_3_a_real_chunk_cut_short_keeps_its_readable_charge(self):
        OR = load("openrouter.py")
        prefix = b'{"usage":{"prompt_tokens":1,"completion_tokens":1,"cost":3.0},"choices":['

        def cut(conn, stop):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"
                         b"400\r\n" + prefix)
        port = GPT11_ReviewOfAa4e45d._serve(self, cut)
        OR.OPENROUTER_BASE = f"http://127.0.0.1:{port}/api/v1"
        OR.OPENER_FACTORY = OR._opener
        r = self._chat(OR, timeout=5.0)
        self.assertIsNone(r["response"])
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the bytes of the cut chunk were lost")

    def test_r17_4_a_later_duplicate_never_erases_higher_billing_evidence(self):
        OR = load("openrouter.py")
        for body in (b'{"usage":{"cost":3},"usage":{"cost":0},"tail":',
                     b'{"usage":{"cost":3,"cost":0},"tail":',
                     b'{"usage":{"cost":3},"usage":null,"tail":'):
            with self.subTest(body=body):
                ev = OR._usage_evidence(body) or {}
                self.assertEqual(ev.get("cost"), 3, f"higher evidence erased: {ev}")

    def test_r17_4_a_decodable_reply_with_duplicate_usage_settles_at_the_higher(self):
        OR = load("openrouter.py")
        body = ('{"id":"g","model":"%s","provider":"xAI","usage":{"prompt_tokens":1,"completion_tokens":1,'
                '"cost":3.0},"usage":{"prompt_tokens":1,"completion_tokens":1,"cost":0.0},'
                '"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}' % MODEL).encode()

        class Raw(FakeResp):
            def __init__(self):
                self.status = 200

            def read(self, n=-1):
                return body

        class Opener:
            def open(self, req, timeout=None):
                return Raw()
        OR.OPENER_FACTORY = Opener
        r = self._chat(OR)
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the duplicate's lower cost replaced the higher one")

    def test_r17_5_the_cleanup_deadline_is_absolute(self):
        import fcntl
        import threading as _th
        OR = load("openrouter.py")
        cid = OR.reserve(self.spend, 5000, 4.5, {})
        fd = os.open(str(self.spend) + ".lock", os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _th.Timer(3.0, lambda: (fcntl.flock(fd, fcntl.LOCK_UN), os.close(fd))).start()
        t0 = time.monotonic()
        left = OR._release(self.spend, cid, "t", "t", "late", time.monotonic() - 100, 5000)
        self.assertLess(time.monotonic() - t0, 1.0, "a late release got a fresh cleanup margin")
        self.assertIn("stays charged", left)
        time.sleep(3.0)

    def test_r17_6_a_worker_whose_exception_cannot_be_formatted_is_still_a_failure(self):
        OR = load("openrouter.py")

        class Unprintable(Exception):
            def __str__(self):
                raise RuntimeError("formatting failed")

        def fail():
            raise Unprintable()
        done, failed = OR._bounded(fail, time.monotonic() + 2)
        self.assertTrue(failed, f"a failed worker was reported as successful: {(done, failed)}")

    def test_r17_7_a_bom_does_not_hide_billing_evidence(self):
        OR = load("openrouter.py")
        ev = OR._usage_evidence(b'\xef\xbb\xbf{"usage":{"cost":3},"tail":') or {}
        self.assertEqual(ev.get("cost"), 3)

    def test_r17_8_an_expired_deadline_is_refused_before_request_validation(self):
        OR = load("openrouter.py")
        with self.assertRaises(OR.RecheckRefused):
            OR.chat({"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 0}, self.PRICE5,
                    ledger=self.spend, request_log=self.log, kind="t", label="t", deadline_at=time.monotonic() - 1)



class GPT18_ReviewOfBccc39a(Base):
    """GPT round 18 on bccc39a: malformed duplicates masking valid billing values (R18-1); billing bytes lost to a
    later read error (R18-2); the preparation guard trusting an exception's type, and failing on an unprintable one
    (R18-3)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5

    def _chat(self, OR, **kw):
        return OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=self.log, kind="t", label="t", **kw)

    def _respond(self, OR, read1):
        class Resp(FakeResp):
            def __init__(self):
                self.status, self.length = 200, None

            def read(self, n=-1):
                raise AssertionError("read1 should be used")

        resp = Resp()
        resp.read1 = read1

        class Opener:
            def open(self, req, timeout=None):
                return resp
        OR.OPENER_FACTORY = Opener

    def test_r18_1_malformed_duplicates_never_mask_a_valid_higher_value(self):
        OR = load("openrouter.py")
        for body, field, want in (
                (b'{"usage":{"cost":{},"cost":3,"cost":0},"tail":', "cost", 3),
                (b'{"usage":{"cost":NaN,"cost":3,"cost":0},"tail":', "cost", 3),
                (b'{"usage":{"cost":3,"cost":Infinity},"tail":', "cost", 3),
                (b'{"usage":{"cost":3,"cost":"9"},"tail":', "cost", 3)):
            with self.subTest(body=body):
                ev = OR._usage_evidence(body) or {}
                self.assertEqual(ev.get(field), want, f"merged evidence: {ev}")
        ev = OR._usage_evidence(b'{"usage":{"completion_tokens_details":0,"completion_tokens_details":'
                                b'{"reasoning_tokens":1000},"completion_tokens_details":{"reasoning_tokens":0}},"t":')
        self.assertEqual((ev or {}).get("completion_tokens_details", {}).get("reasoning_tokens"), 1000, ev)
        self.assertTrue(OR._evidence_exceeds({"cost": 3}, {"cost": float("nan")}))
        self.assertTrue(OR._evidence_exceeds({"cost": 3}, {"cost": {}}))

    def test_r18_1_a_decodable_reply_with_a_malformed_duplicate_settles_at_the_valid_higher(self):
        OR = load("openrouter.py")
        body = ('{"id":"g","model":"%s","provider":"xAI","usage":{"prompt_tokens":1,"completion_tokens":1,'
                '"cost":{},"cost":3.0,"cost":0},"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
                % MODEL).encode()
        sent = []

        def read1(n):
            if sent:
                return b""
            sent.append(1)
            return body
        self._respond(OR, read1)
        r = self._chat(OR)
        self.assertGreaterEqual(r["cost-micro"], 3_000_000, "a malformed duplicate masked the valid $3 charge")

    def test_r18_2_a_later_read_error_keeps_the_bytes_already_received(self):
        OR = load("openrouter.py")
        prefix = b'{"usage":{"prompt_tokens":1,"completion_tokens":1,"cost":3.0},"choices":['
        for name, err in (("timeout", TimeoutError("timed out")), ("reset", ConnectionResetError(104, "reset"))):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{name}")
                OR = load("openrouter.py")
                got = []

                def read1(n, err=err, got=got):
                    if not got:
                        got.append(1)
                        return prefix
                    raise err
                self._respond(OR, read1)
                r = self._chat(OR)
                self.assertIsNone(r["response"])
                self.assertGreaterEqual(r["cost-micro"], 3_000_000, f"{name}: the received $3 charge was lost")

    def test_r18_3_any_preparation_failure_releases_whatever_its_type(self):
        import urllib.request as _ur
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real = _ur.Request
        _ur.Request = lambda *a, **k: (_ for _ in ()).throw(OR.BudgetError("an unexpected budget error"))
        try:
            with self.assertRaises(OR.BudgetError):
                self._chat(OR)
        finally:
            _ur.Request = real
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0), "a BudgetError skipped the release")

    def test_r18_3_an_unprintable_failure_still_reports_the_charged_reservation(self):
        import urllib.request as _ur
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory

        class Unprintable(Exception):
            def __str__(self):
                raise RuntimeError("formatting failed")
        real, real_settle = _ur.Request, OR.settle
        _ur.Request = lambda *a, **k: (_ for _ in ()).throw(Unprintable())
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OSError(5, "Input/output error"))
        try:
            with self.assertRaises(OR.RecheckRefused) as cm:
                self._chat(OR)
        finally:
            _ur.Request, OR.settle = real, real_settle
        cid = [e["call-id"] for e in OR.read_ledger(self.spend) if e["entry"] == "reserve"][0]
        self.assertIn(cid, str(cm.exception))
        self.assertIn("stays charged", str(cm.exception))


class GPT19_ReviewOfB3db760(Base):
    """GPT round 19 on b3db760: the preparation guard formatting the failure before releasing (R19-1); a UTF-16 or
    UTF-32 reply hiding a duplicate cost from the evidence scan (the R18-1 gap GPT noted)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat
    _respond = GPT18_ReviewOfBccc39a._respond

    def _count_releases(self, OR):
        calls, real = [], OR._release

        def counted(*a, **k):
            calls.append(1)
            return real(*a, **k)
        OR._release = counted
        return calls

    def test_r19_1_the_release_comes_before_any_formatting_of_the_failure(self):
        import urllib.request as _ur
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        releases = self._count_releases(OR)
        seen, spend = [], self.spend

        class SlowToFormat(Exception):
            def __str__(self):  # stands in for a formatter that blocks: what is charged while it runs
                seen.append(OR.spent_micro(spend))
                return "preparation failed"
        real = _ur.Request
        _ur.Request = lambda *a, **k: (_ for _ in ()).throw(SlowToFormat())
        try:
            with self.assertRaises(OR.RecheckRefused) as cm:
                self._chat(OR)
        finally:
            _ur.Request = real
        self.assertTrue(seen, "the failure was never formatted")
        self.assertEqual(seen, [0] * len(seen), "the failure was formatted while the reservation was still charged")
        self.assertEqual((rec.calls, OR.spent_micro(self.spend), len(releases)), ([], 0, 1))
        self.assertIn("preparation failed", str(cm.exception))

    def test_r19_1_an_interrupt_is_released_once_and_raised_unchanged(self):
        import urllib.request as _ur
        for exc_type in (KeyboardInterrupt, SystemExit):
            with self.subTest(exc_type.__name__):
                self.use_state_root(self.dir / f"root-{exc_type.__name__}")
                OR = load("openrouter.py")
                rec = Recorder(payload=reply())
                OR.OPENER_FACTORY = rec.factory
                releases = self._count_releases(OR)
                real = _ur.Request
                _ur.Request = lambda *a, exc_type=exc_type, **k: (_ for _ in ()).throw(exc_type())
                try:
                    with self.assertRaises(exc_type):
                        self._chat(OR)
                finally:
                    _ur.Request = real
                self.assertEqual((rec.calls, OR.spent_micro(self.spend), len(releases)), ([], 0, 1))

    def test_r19_a_utf16_or_utf32_reply_cannot_hide_a_duplicate_cost(self):
        for enc in ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-8-sig"):
            with self.subTest(enc):
                self.use_state_root(self.dir / f"root-{enc}")
                OR = load("openrouter.py")
                body = ('{"id":"g","model":"%s","provider":"xAI","usage":{"prompt_tokens":1,"completion_tokens":1,'
                        '"cost":3.0,"cost":0},"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
                        % MODEL).encode(enc)
                self.assertEqual(json.loads(body)["usage"]["cost"], 0)  # the ordinary decoder keeps the last copy
                sent = []

                def read1(n, body=body, sent=sent):
                    if sent:
                        return b""
                    sent.append(1)
                    return body
                self._respond(OR, read1)
                r = self._chat(OR)
                self.assertGreaterEqual(r["cost-micro"], 3_000_000, f"{enc}: the duplicate $3 charge was hidden")


class GPT20_ReviewOf5ae13ae(Base):
    """GPT round 20 on 5ae13ae: the guard still inspected the caught exception (isinstance, truth test) before the
    release (F1); the coordinator's finding: an "error" on the reply's choice was not an error (choice error)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat
    _count_releases = GPT19_ReviewOfB3db760._count_releases
    record = GPT11_ReviewOf7d7e519.record
    attempt = GPT11_ReviewOf7d7e519.attempt
    brief_file = GPT11_ReviewOf7d7e519.brief_file
    dec = GPT11_ReviewOf7d7e519.dec
    publish = GPT11_ReviewOf7d7e519.publish

    def test_f1_an_exception_that_fails_inspection_is_still_released_once(self):
        import urllib.request as _ur

        class BadClass(Exception):  # isinstance() falls back to __class__, which raises
            @property
            def __class__(self):
                raise RuntimeError("inspection failed")

        class BadAttr(Exception):  # any attribute read raises
            def __getattribute__(self, name):
                raise RuntimeError("attribute read failed")

        def bad_truth(OR):
            # built from the module under test, so a return to subclass matching (isinstance) before the release
            # would reach this __bool__ (GPT round 21, P3)
            class BadTruth(OR._Refusal):  # a _Refusal subclass whose truth test raises
                def __bool__(self):
                    raise RuntimeError("truth test failed")
            return BadTruth("w", OR.BudgetError, "m")
        for name, make in (("__class__", lambda OR: BadClass()), ("__bool__", bad_truth),
                           ("__getattribute__", lambda OR: BadAttr())):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{name}")
                OR = load("openrouter.py")
                rec = Recorder(payload=reply())
                OR.OPENER_FACTORY = rec.factory
                releases = self._count_releases(OR)
                real = _ur.Request
                _ur.Request = lambda *a, make=make, OR=OR, **k: (_ for _ in ()).throw(make(OR))
                try:
                    with self.assertRaises(BaseException):
                        self._chat(OR)
                finally:
                    _ur.Request = real
                self.assertEqual((rec.calls, OR.spent_micro(self.spend), len(releases)), ([], 0, 1))

    def test_f1_a_refusal_keeps_its_reason_in_the_ledger_and_its_class_outward(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        with self.assertRaises(OR.RecheckRefused) as cm:
            self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: "the decision changed")
        self.assertIn("the decision changed", str(cm.exception))
        settles = [e for e in OR.read_ledger(self.spend) if e["entry"] == "settle"]
        self.assertEqual(len(settles), 1)
        self.assertIn("the decision changed", json.dumps(settles[0]))

    def test_choice_error_is_never_a_success_nor_incomplete_in_real_mode(self):
        for finish in ("stop", "length"):
            for err in ({"code": 502, "message": "provider failed"}, {}):
                with self.subTest(finish=finish, err=err):
                    letter = {("stop", True): "g", ("stop", False): "h", ("length", True): "i",
                              ("length", False): "j"}[(finish, bool(err))]
                    resp = {"choices": [{"finish_reason": finish, "message": {"content": "partial"}, "error": err}]}
                    rc, reply_txt, _, out, D = self.publish(letter=letter, finish=finish, response=resp)
                    self.assertEqual(rc, D.UNVERIFIED_RC, out)
                    self.assertFalse(reply_txt.exists())
                    self.assertNotIn("INCOMPLETE", out)
                    self.assertIn("error", out)
                    st = self.dir / f"st-{letter}"
                    self.assertFalse((st / "response-content.txt").exists(), out)


class BT21_BreakTestOf9a2da56(Base):
    """Break test of 9a2da56 (contract probes from a fresh reader): a transport failure outside the caught types left
    the reservation unsettled and unreported (H1); a 2xx reply other than 200 settled below what its usage proves
    (H2); a release that failed after writing its ledger line said only "stays charged" of a ledger left unreadable
    (H3); a failed reservation escaped as a raw OSError (H4); a FIFO request log blocked past the deadline (H5); a
    falsy recheck result that is not None passed as a pass (H7)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat

    def test_h1_a_transport_failure_of_any_type_settles_the_reservation(self):
        for err in (RuntimeError("can't start new thread"), MemoryError(), LookupError("x")):
            with self.subTest(type(err).__name__):
                self.use_state_root(self.dir / f"root-{type(err).__name__}")
                OR = load("openrouter.py")
                OR.OPENER_FACTORY = Recorder(error=err).factory
                r = self._chat(OR)
                ents = OR.read_ledger(self.spend)
                reserved = {e["call-id"] for e in ents if e["entry"] == "reserve"}
                settled = {e["call-id"] for e in ents if e["entry"] == "settle"}
                self.assertEqual(reserved, settled)
                self.assertIsNone(r["response"])
                self.assertIn(type(err).__name__, r["error"])
                self.assertEqual(r["cost-micro"], OR.spent_micro(self.spend))

    def test_h2_a_2xx_reply_other_than_200_settles_at_what_its_usage_proves(self):
        usage = {"prompt_tokens": 700, "completion_tokens": 10**7, "cost": 0.01}
        got = {}
        for status in (200, 203):
            self.use_state_root(self.dir / f"root-{status}")
            OR = load("openrouter.py")
            OR.OPENER_FACTORY = Recorder(status=status, payload=reply(usage=usage)).factory
            got[status] = self._chat(OR)["cost-micro"]
        self.assertGreater(got[200], 10**7)
        self.assertGreaterEqual(got[203], got[200], f"HTTP 203 settled below its usage: {got}")

    def test_h3_a_release_that_fails_after_its_ledger_line_says_the_ledger_may_be_inconsistent(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        real, n = OR.os.replace, [0]

        def replace(*a, **k):
            n[0] += 1
            if n[0] == 2:  # the reservation's head is the first replace; the release's head is the second
                raise OSError(28, "No space left on device")
            return real(*a, **k)
        OR.os.replace = replace
        try:
            with self.assertRaises(OR.RecheckRefused) as cm:
                self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: "refuse")
        finally:
            OR.os.replace = real
        with self.assertRaises(OR.LedgerError):
            OR.spent_micro(self.spend)  # the ledger line was written, its head was not: unreadable, fail closed
        self.assertIn("stays charged", str(cm.exception))
        self.assertIn("may be inconsistent", str(cm.exception))

    def test_h4_a_reservation_that_cannot_be_written_is_a_ledger_refusal(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        real = OR.os.fsync
        OR.os.fsync = lambda fd: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        try:
            with self.assertRaises(OR.LedgerError) as cm:
                self._chat(OR)
        finally:
            OR.os.fsync = real
        self.assertEqual(rec.calls, [])
        self.assertIn("nothing sent", str(cm.exception))

    def test_h5_a_request_log_that_is_not_a_regular_file_refuses_at_once(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        self.log.unlink(missing_ok=True)
        os.mkfifo(self.log)
        out = {}

        def run():
            try:
                self._chat(OR, deadline_at=time.monotonic() + 1)
                out["r"] = "returned"
            except BaseException as exc:  # noqa: BLE001
                out["r"] = exc
        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(5)
        if th.is_alive():  # unblock the writer before failing
            fd = os.open(self.log, os.O_RDONLY | os.O_NONBLOCK)
            th.join(5)
            os.close(fd)
            self.fail("chat() blocked opening a FIFO request log past its deadline")
        self.assertIsInstance(out["r"], OR.BudgetError)
        self.assertEqual(rec.calls, [])

    def test_h7_only_none_passes_the_recheck(self):
        for val in (False, 0, "", [], b"x"):
            with self.subTest(repr(val)):
                self.use_state_root(self.dir / f"root-{type(val).__name__}-{len(repr(val))}")
                OR = load("openrouter.py")
                rec = Recorder(payload=reply())
                OR.OPENER_FACTORY = rec.factory
                with self.assertRaises(OR.RecheckRefused):
                    self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda v=val: v)
                self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))
        OR = load("openrouter.py")  # control: None passes
        self.use_state_root(self.dir / "root-none")
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: None)
        self.assertEqual(len(rec.calls), 1)


class Coord22_PricedMicroOf61861f1(Base):
    """The coordinator on 61861f1 (from #188's line, c74df80): tokens x price as a Decimal sum in the default 28-digit
    context rounded below a whole microdollar; settlement must never go below what the reply proves."""

    def test_tokens_times_price_is_exact_and_rounds_up(self):
        OR = load("openrouter.py")
        price = {"input-per-mtok": 1.0, "output-per-mtok": 1e-16}
        doc = {"usage": {"prompt_tokens": 10**12, "completion_tokens": 1}}
        proven, _, _ = OR._proven_cost(doc, price)
        self.assertEqual(proven, 10**12 + 1)  # 10**12 microdollars plus a fraction of one, rounded up
        self.assertEqual(OR.settlement(200, doc, price, 0, 1, True)[0], 10**12 + 1)


class GPT22_ReviewOf61861f1(Base):
    """GPT round 22 on 61861f1: a diagnostic with an invalid code point broke the ledger write (F1); an ordinary
    exception during the body read lost the bytes already read (F2); an HTTP error body's billing evidence was never
    counted (F3)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat
    _respond = GPT18_ReviewOfBccc39a._respond

    def _settled_once(self, OR):
        ents = OR.read_ledger(self.spend)  # readable: the ledger was not broken
        reserved = {e["call-id"] for e in ents if e["entry"] == "reserve"}
        settled = {e["call-id"] for e in ents if e["entry"] == "settle"}
        self.assertEqual(reserved, settled)
        return ents

    def test_f1_a_diagnostic_with_a_lone_surrogate_is_recorded_and_settled(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(error=RuntimeError("bad \ud800 text")).factory
        r = self._chat(OR)
        self._settled_once(OR)
        self.assertIn("bad", r["error"])
        r["error"].encode("utf-8")  # strict: what was recorded is valid UTF-8

    def test_f1_a_refusal_reason_with_a_lone_surrogate_is_still_released(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.RecheckRefused) as cm:
            self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: "changed \udfff")
        self._settled_once(OR)
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))
        self.assertNotIn("stays charged", str(cm.exception))

    def test_f2_an_ordinary_read_failure_keeps_the_bytes_already_read(self):
        prefix = b'{"usage":{"prompt_tokens":1,"completion_tokens":1,"cost":3.0},"choices":['
        for err in (ValueError("boom"), RuntimeError("boom"), LookupError("boom")):
            with self.subTest(type(err).__name__):
                self.use_state_root(self.dir / f"root-{type(err).__name__}")
                OR = load("openrouter.py")
                got = []

                def read1(n, err=err, got=got):
                    if not got:
                        got.append(1)
                        return prefix
                    raise err
                self._respond(OR, read1)
                r = self._chat(OR)
                self.assertIsNone(r["response"])
                self.assertGreaterEqual(r["cost-micro"], 3_000_000, "the received $3 charge was lost")

    def test_f3_an_http_error_body_with_a_higher_cost_settles_at_that_cost(self):
        import http.server
        body = json.dumps({"error": {"code": 502, "message": "upstream"}, "model": MODEL, "provider": "xAI",
                           "usage": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 7.0}}).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        OR = load("openrouter.py")
        OR.OPENROUTER_BASE = f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
        OR.OPENER_FACTORY = lambda: urllib.request.build_opener(urllib.request.ProxyHandler({}))
        r = self._chat(OR)
        self.assertEqual(r["status"], 502)  # the real urllib HTTPError path
        self.assertIsNone(r["response"])
        self.assertFalse(r["identity-ok"])
        self.assertGreaterEqual(r["cost-micro"], 7_000_000, "the error body's $7 charge was not counted")
        self._settled_once(OR)


class GPT23_ReviewOf9dbc439(Base):
    """GPT round 23 on 9dbc439: the HTTP error branch dropped a partial body's billing evidence (F1); a refusal and a
    settlement failure exposed diagnostics without the final normalisation (F2); a request fee beyond Decimal's 28
    digits lost its low digits (F3)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat
    BAD = "bad \ud800 " + "x" * 10000

    def _safe(self, OR, text):
        text.encode("utf-8")  # strict
        self.assertLessEqual(len(text), OR.DIAG_KEEP_CHARS)

    def test_f1_an_http_error_body_cut_short_keeps_its_billing_evidence(self):
        import email.message
        prefix = (b'{"error":{"code":502},"usage":{"prompt_tokens":1,"completion_tokens":1,"cost":7.0},'
                  b'"choices":[{"message":{"content":"part')

        class Cut:
            def read(self, n=-1):
                raise http.client.IncompleteRead(prefix)

            def close(self):
                pass

        class Opener:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", email.message.Message(), Cut())
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Opener
        r = self._chat(OR)
        self.assertEqual((r["status"], r["response"], r["identity-ok"]), (502, None, False))
        self.assertGreaterEqual(r["cost-micro"], 7_000_000, "the cut error body's $7 charge was not counted")

    def test_f2_a_refusal_message_is_normalised_whole(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        with self.assertRaises(OR.RecheckRefused) as cm:
            self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: self.BAD)
        self._safe(OR, str(cm.exception))
        self.assertEqual((rec.calls, OR.spent_micro(self.spend)), ([], 0))

    def test_f2_a_refusal_that_stays_charged_still_says_so_within_the_limit(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        real = OR.settle
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OSError(5, "io \udfff " + "y" * 10000))
        try:
            with self.assertRaises(OR.RecheckRefused) as cm:
                self._chat(OR, deadline_at=time.monotonic() + 60, recheck=lambda: self.BAD)
        finally:
            OR.settle = real
        self._safe(OR, str(cm.exception))
        self.assertIn("stays charged", str(cm.exception))

    def test_f2_a_settlement_failure_in_the_response_error_is_normalised(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        real = OR.settle
        OR.settle = lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full \ud800 " + "z" * 10000))
        try:
            r = self._chat(OR)
        finally:
            OR.settle = real
        self.assertFalse(r["settled"])
        self._safe(OR, r["error"])
        self.assertIn("settlement failed", r["error"])

    def test_f2_an_unusable_request_log_refusal_is_normalised(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        OR._open_log = lambda *a, **k: (_ for _ in ()).throw(OSError(13, "denied \ud800 " + "w" * 10000))
        with self.assertRaises(OR.BudgetError) as cm:
            self._chat(OR)
        self._safe(OR, str(cm.exception))

    def test_f3_a_request_fee_beyond_decimal_precision_is_exact(self):
        from fractions import Fraction
        OR = load("openrouter.py")
        fee = 10**28 + 1
        price = {"input-per-mtok": 1.0, "output-per-mtok": 1.0, "request-usd": fee}
        proven, _, _ = OR._proven_cost({"usage": {"prompt_tokens": 0, "completion_tokens": 0}}, price)
        self.assertEqual(proven, fee * 10**6)
        want = math.ceil((Fraction(fee * 10**6) + Fraction(7)) * Fraction(5, 4))
        self.assertEqual(OR.worst_case_micro(0, 7, price), want)
        big = {"input-per-mtok": 0.1, "output-per-mtok": 0.3, "request-usd": 0}
        self.assertEqual(OR.worst_case_micro(10**25 + 1, 10**25 + 3, big),
                         math.ceil((Fraction(10**25 + 1) * Fraction(1, 10) + Fraction(10**25 + 3) * Fraction(3, 10))
                                   * Fraction(5, 4)))


class Invariant_NoFailedReplyIsSuccessOrUnderbilled(Base):
    """The owner's invariant (via the coordinator, on 9dbc439): an incomplete or error response is never a success and
    never settles below the floor: at least the worst case, and at least what its readable usage proves. Table-driven
    over the shapes the transport can produce."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat
    USAGE = {"none": None,
             "low": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.001},     # proves $0.001, below the worst
             "high": {"prompt_tokens": 1, "completion_tokens": 1, "cost": 7.0}}      # proves $7, above the worst
    PROOF = {"none": 0, "low": 1_000, "high": 7_000_000}

    @staticmethod
    def _doc(usage, error_at=None, model=MODEL):
        d = {"id": "g", "model": model, "provider": "xAI",
             "choices": [{"message": {"content": "partial content"}, "finish_reason": "stop"}]}
        if error_at == "top":  # OpenRouter's provider error inside a 200 reply (GPT round 24, F1)
            d["error"] = {"code": 502, "message": "upstream provider error"}
        elif error_at == "choice":
            d["choices"][0]["error"] = {"code": 502, "message": "upstream provider error"}
        elif error_at == "finish-first":  # OpenRouter's normalised finish_reason "error", no error object (#188 on 2bae03c)
            d["choices"][0]["finish_reason"] = "error"
        elif error_at == "finish-later":
            d["choices"].append({"message": {"content": "partial"}, "finish_reason": "error"})
        if usage is not None:
            d = {"usage": usage, **d}  # usage first, so a cut after it leaves it complete
        return json.dumps(d).encode()

    def _opener(self, status, pieces, end_error, open_error):
        class Resp:
            def __init__(self):
                self.status, self.length, self._p = status, None, list(pieces)

            def read1(self, n):
                if self._p:
                    return self._p.pop(0)
                if end_error is not None:
                    raise end_error
                return b""

            def read(self, n=-1):
                raise AssertionError("read1 is used")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            def open(self, req, timeout=None):
                if open_error is not None:
                    raise open_error() if callable(open_error) else open_error
                return Resp()
        return Opener

    def _http_error(self, code, body, cut):
        import email.message

        class Fp:
            def __init__(self):
                self.done = False

            def read(self, n=-1):
                if cut is not None:
                    raise cut(body)
                if self.done:
                    return b""
                self.done = True
                return body

            def close(self):
                pass
        return lambda: urllib.error.HTTPError("https://x", code, "err", email.message.Message(), Fp())

    def _cases(self):
        IR = http.client.IncompleteRead
        for u in ("none", "low", "high"):
            doc = self._doc(self.USAGE[u])
            cut_after_usage = doc[:doc.index(b'"id"')] if u != "none" else doc[:10]
            cut_inside_usage = doc[:20]
            yield f"200 truncated json, usage {u}", 200, [doc[:-5]], None, None, u
            yield f"200 invalid json after usage, usage {u}", 200, [cut_after_usage + b'nonsense}'], None, None, u
            yield f"200 IncompleteRead after usage, usage {u}", 200, [cut_after_usage], IR(b""), None, u
            yield f"200 IncompleteRead inside usage, usage {u}", 200, [cut_inside_usage], IR(b""), None, "none"
            yield f"200 ValueError while reading, usage {u}", 200, [cut_after_usage], ValueError("x"), None, u
            yield f"200 OSError while reading, usage {u}", 200, [cut_after_usage], OSError(104, "reset"), None, u
            yield f"200 timeout while reading, usage {u}", 200, [cut_after_usage], TimeoutError("t"), None, u
            yield f"203 complete reply, usage {u}", 203, [doc], None, None, u
            for code in (400, 402, 429, 500, 502):
                yield f"HTTP {code} with body, usage {u}", None, None, None, self._http_error(code, doc, None), u
            yield f"HTTP 502 body cut after usage, usage {u}", None, None, None, \
                self._http_error(502, cut_after_usage, lambda b: IR(b)), u
        yield "HTTP 500 without a body", None, None, None, self._http_error(500, b"", None), "none"
        yield "HTTP 502 body read fails at once", None, None, None, \
            self._http_error(502, b"", lambda b: ValueError("x")), "none"
        yield "IncompleteRead at the status line", None, None, None, lambda: IR(b""), "none"
        yield "bad status line", None, None, None, lambda: http.client.BadStatusLine("HTTP/9"), "none"
        yield "disconnected in the headers", None, None, None, \
            lambda: http.client.RemoteDisconnected("closed"), "none"
        yield "reset before the reply", None, None, None, lambda: ConnectionResetError(104, "reset"), "none"
        yield "an unexpected exception in the transport", None, None, None, lambda: RuntimeError("x"), "none"
        # a complete, decodable 200 reply with the right identity and complete usage, carrying a provider error at the
        # top or on a choice: never a success, never below the worst case (GPT round 24, F1)
        for where in ("top", "choice"):
            for u in ("low", "exact", "high"):
                yield f"200 provider error on {where}, usage {u}", 200, [self._doc(self.USAGE[u], where)], None, None, u
            yield f"200 provider error on {where}, another model, usage low", 200, \
                [self._doc(self.USAGE["low"], where, model="other-model")], None, None, "low"
        # finish_reason "error" without an error object, on the first choice or a later one (#188 on 2bae03c)
        for where in ("finish-first", "finish-later"):
            for u in ("low", "exact", "high"):
                yield f"200 provider error as {where}, usage {u}", 200, [self._doc(self.USAGE[u], where)], None, None, u

    record = GPT11_ReviewOf7d7e519.record
    attempt = GPT11_ReviewOf7d7e519.attempt
    brief_file = GPT11_ReviewOf7d7e519.brief_file
    dec = GPT11_ReviewOf7d7e519.dec

    def _worst(self):
        """The reservation of this body and price, from one ordinary call in its own state root."""
        self.use_state_root(self.dir / "inv-probe")
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = self._opener(200, [self._doc(self.USAGE["low"])], None, None)
        return self._chat(OR)["worst-case-micro"]

    def _verdict(self, i, r):
        """dispatch.py's verdict on the record the child would write for r: the exit code, and whether the success
        content file apply_files.py takes was published (an UNVERIFIED or INCOMPLETE file is never applied)."""
        D = load("dispatch.py")
        st = self.dir / f"inv-st-{i}"
        resp = self.attempt(st, "a", {})
        resp.write_bytes(D._real_record_bytes(r))
        dec, _ = self.dec("a")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        return rc, (st / "response-content.txt").exists(), buf.getvalue()

    def test_no_incomplete_or_error_reply_is_success_or_settles_below_the_floor(self):
        worst = self._worst()
        self.USAGE = dict(self.USAGE, exact={"prompt_tokens": 1, "completion_tokens": 1, "cost": worst / 1_000_000})
        self.PROOF = dict(self.PROOF, exact=worst)
        n = 0
        for i, (name, status, pieces, end_error, open_error, proof) in enumerate(self._cases()):
            with self.subTest(name):
                self.use_state_root(self.dir / f"inv-{i}")
                OR = load("openrouter.py")
                OR.OPENER_FACTORY = self._opener(status, pieces or [], end_error, open_error)
                r = self._chat(OR)
                n += 1
                if "provider error" not in name:  # a transport failure: no reply is kept as a reply
                    self.assertFalse(r["identity-ok"], "an incomplete or error reply counted as success")
                    self.assertTrue(r["status"] != 200 or r["response"] is None, "a 200 non-reply was kept")
                self.assertTrue(r["settled"])
                self.assertEqual(r["worst-case-micro"], worst)
                self.assertGreaterEqual(r["cost-micro"], r["worst-case-micro"], "settled below the worst case")
                self.assertGreaterEqual(r["cost-micro"], self.PROOF[proof], "settled below its proven usage")
                self.assertEqual(r["cost-micro"], OR.spent_micro(self.spend), "the ledger holds another amount")
                rc, published, out = self._verdict(i, r)
                self.assertNotEqual(rc, 0, f"dispatch reported a success: {out}")
                self.assertFalse(published, f"a content file was published: {out}")
        self.assertEqual(n, 63)  # every shape above ran


class Coord24_IntegrationOf49553a3(Base):
    """The coordinator on 49553a3: the merge of #185's d081534 left issue() running twice (one authorization per
    dispatch is now pinned by a test); the real-mode record was read without a bound."""

    BODY = GPT14_ReviewOfC2554df.BODY
    record = GPT11_ReviewOf7d7e519.record
    attempt = GPT11_ReviewOf7d7e519.attempt
    brief_file = GPT11_ReviewOf7d7e519.brief_file
    dec = GPT11_ReviewOf7d7e519.dec

    def test_one_dispatch_issues_exactly_one_authorization(self):
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)
        lines = self.used.with_name(self.used.name + ".auth").read_text().split("\n")
        self.assertEqual(sum(1 for line in lines if line.startswith("issued ")), 1, "issue() ran more than once")
        self.assertEqual(sum(1 for line in lines if line.startswith("consumed ")), 1)
        self.assertEqual(len(list((self.dir / "state").glob("dispatch-*"))), 1, "more than one hand-off directory")

    def test_a_real_record_over_its_bound_is_no_record_not_read(self):
        D = load("dispatch.py")
        D.REAL_RECORD_MAX_BYTES = 4096
        st = self.dir / "big"
        resp = self.attempt(st, "b", self.record("=== FILE: txncli/a.py ===\na = 1\n=== END FILE ==="))
        resp.write_bytes(resp.read_bytes() + b" " * 8192)  # valid JSON, over the bound
        dec, _ = self.dec("b")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        self.assertEqual(rc, D.NO_RECORD_RC, buf.getvalue())
        self.assertIn("see the spend ledger", buf.getvalue())
        self.assertFalse((resp.parent / "reply.txt").exists())

    def test_a_real_record_that_is_not_a_private_regular_file_is_no_record(self):
        D = load("dispatch.py")
        st = self.dir / "fifo"
        resp = self.attempt(st, "c", self.record("x"))
        resp.unlink()
        os.mkfifo(resp, 0o600)
        dec, _ = self.dec("c")
        out = {}

        def run():
            with contextlib.redirect_stdout(io.StringIO()):
                out["rc"] = D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(5)
        if th.is_alive():
            fd = os.open(resp, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            th.join(5)
            self.fail("report_real blocked reading a FIFO record")
        self.assertEqual(out["rc"], D.NO_RECORD_RC)

    def test_the_child_never_writes_a_record_over_the_bound(self):
        D = load("dispatch.py")
        D.REAL_RECORD_MAX_BYTES = 4096
        r = dict(self.record("y" * 20000), error=None)
        data = D._real_record_bytes(r)
        self.assertLessEqual(len(data), 4096)
        kept = json.loads(data)
        self.assertIsNone(kept["response"])  # the reply is dropped, never cut
        self.assertIn("too large", kept["error"])
        self.assertEqual((kept["cost-micro"], kept["settled"]), (r["cost-micro"], r["settled"]))
        small = dict(self.record("z"), error=None)
        self.assertEqual(json.loads(D._real_record_bytes(small)), small)  # a record within the bound is unchanged

    def test_the_bound_holds_any_reply_the_transport_keeps(self):
        D, OR = load("dispatch.py"), load("openrouter.py")
        self.assertGreaterEqual(D.REAL_RECORD_MAX_BYTES, 6 * OR.MAX_REPLY_BYTES)


class GPT24_ReviewOf6060cfb(Base):
    """GPT round 24 on 6060cfb: a 200 reply with a provider error and complete low usage settled below the worst case
    (F1); some outward refusals were not normalised whole (F2); the transport was loaded unchecked and the real-mode
    timeout default was looked up outside the refusal path (F3); max_tokens_within rounded the fixed cost up first (F4)."""

    BODY = GPT14_ReviewOfC2554df.BODY
    PRICE5 = GPT14_ReviewOfC2554df.PRICE5
    _chat = GPT18_ReviewOfBccc39a._chat

    def _safe(self, OR, text):
        text.encode("utf-8")  # strict
        self.assertLessEqual(len(text), OR.DIAG_KEEP_CHARS)

    def test_f1_settlement_and_dispatch_share_one_failure_predicate(self):
        OR, D = load("openrouter.py"), load("dispatch.py")
        ok = {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}]}
        shapes = [None, [], "x", {}, ok, dict(ok, error=None), dict(ok, error={}), dict(ok, error="x"),
                  {"choices": [{"error": None}]}, {"choices": [{"error": {}}]}, {"choices": ["x", {"error": 0}]},
                  {"choices": "x", "error": None}]
        for shape in shapes:
            with self.subTest(shape):
                self.assertIs(D.reply_error(shape), OR.provider_error(shape))
        self.assertTrue(OR.provider_error(dict(ok, error={})))
        self.assertFalse(OR.provider_error(ok))

    def test_f1_finish_reason_error_is_a_provider_error_and_other_finishes_are_not(self):
        # #188 on 2bae03c: finish_reason "error" (OpenRouter's normalised value) with no error object settled at its
        # usage (70 against 12,750); content_filter and length stay not-a-success, settled by usage
        OR = load("openrouter.py")
        one = lambda f: {"choices": [{"message": {"content": "x"}, "finish_reason": f}]}
        self.assertTrue(OR.provider_error(one("error")))
        self.assertTrue(OR.choice_error({"choices": [one("stop")["choices"][0], one("error")["choices"][0]]}))
        for f in ("stop", "length", "content_filter", "tool_calls", None):
            self.assertFalse(OR.provider_error(one(f)), f)
        self.use_state_root(self.dir / "f1-finish")
        # loaded again under the new state root: since the F3 line (#188), chat() itself refuses a ledger other than
        # this user's one, which load() binds to the state root current when it runs
        OR = load("openrouter.py")
        doc = reply(usage={"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.00007})
        doc["choices"][0]["finish_reason"] = "error"
        OR.OPENER_FACTORY = Recorder(payload=doc).factory
        r = self._chat(OR)
        self.assertTrue(r["identity-ok"])
        self.assertEqual(r["cost-micro"], r["worst-case-micro"], "settled at the low usage")

    def test_f1_a_provider_error_with_low_complete_usage_settles_at_the_worst_case(self):
        for where in ("top", "choice"):
            with self.subTest(where):
                self.use_state_root(self.dir / f"f1-{where}")
                doc = reply(usage={"prompt_tokens": 1, "completion_tokens": 1, "cost": 0.001})
                if where == "top":
                    doc["error"] = {"code": 502}
                else:
                    doc["choices"][0]["error"] = {"code": 502}
                OR = load("openrouter.py")
                OR.OPENER_FACTORY = Recorder(payload=doc).factory
                r = self._chat(OR)
                self.assertTrue(r["identity-ok"])
                self.assertGreater(r["worst-case-micro"], 1_000)
                self.assertEqual(r["cost-micro"], r["worst-case-micro"], "settled at the low usage")
                self.assertEqual(OR.spent_micro(self.spend), r["worst-case-micro"])

    def test_f2_a_reservation_write_failure_is_normalised_whole(self):
        OR = load("openrouter.py")
        rec = Recorder(payload=reply())
        OR.OPENER_FACTORY = rec.factory
        OR.reserve = lambda *a, **k: (_ for _ in ()).throw(OSError(5, "io \ud800 " + "r" * 5000))
        with self.assertRaises(OR.LedgerError) as cm:
            self._chat(OR)
        self._safe(OR, str(cm.exception))
        self.assertIn("nothing sent", str(cm.exception))  # the end of the message is kept
        self.assertEqual(rec.calls, [])

    def test_f2_a_path_bearing_ledger_refusal_is_normalised_whole(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        OR.same_file_problem = lambda *a, **k: "request log /x/\udcff" + "p" * 10000 + " is a ledger file"
        with self.assertRaises(OR.BudgetError) as cm:
            self._chat(OR)
        self._safe(OR, str(cm.exception))

    def test_f2_a_request_log_that_is_the_ledger_under_a_surrogate_name_is_refused_as_utf8(self):
        OR = load("openrouter.py")
        OR.OPENER_FACTORY = Recorder(payload=reply()).factory
        self._chat(OR)  # creates the spend ledger
        alias = self.spend.parent / "log-\udcff.jsonl"
        os.link(self.spend, alias)
        with self.assertRaises(OR.BudgetError) as cm:
            OR.chat(dict(self.BODY), self.PRICE5, ledger=self.spend, request_log=alias, kind="t", label="t")
        self._safe(OR, str(cm.exception))

    def test_f2_every_public_function_that_raises_a_refusal_goes_through_the_boundary(self):
        import ast
        OR = load("openrouter.py")
        tree = ast.parse((GROK / "openrouter.py").read_text())
        outward = {"BudgetError", "LedgerError", "RecheckRefused"}
        raising = set()
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                for sub in ast.walk(node):
                    exc = sub.exc if isinstance(sub, ast.Raise) else None
                    exc = exc.func if isinstance(exc, ast.Call) else exc
                    if isinstance(exc, ast.Name) and exc.id in outward:
                        raising.add(node.name)
        self.assertTrue(raising)
        self.assertLessEqual(raising - {"locked"}, set(OR.OUTWARD))  # locked() raises inside the listed functions
        for name in OR.OUTWARD:
            self.assertTrue(hasattr(getattr(OR, name), "__wrapped__"), name)

    def _grok_copy(self, edit, name="copy"):
        """hosts/grok copied with openrouter.py edited, and dispatch.py loaded from the copy."""
        root = self.dir / name
        shutil.copytree(GROK, root / "hosts" / "grok")
        orp = root / "hosts" / "grok" / "openrouter.py"
        orp.write_text(edit(orp.read_text()))
        spec = importlib.util.spec_from_file_location("grok_rf_copy_dispatch", root / "hosts" / "grok" / "dispatch.py")
        D = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(D)
        return D

    def _real_main_default_timeout(self, D):
        st = self.dir / "st24"
        st.mkdir(mode=0o700)
        x = str(self.dir / "absent.json")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = D.main(["--brief", x, "--policy", x, "--decision", x, "--base-url", "http://127.0.0.1:9",
                         "--state-dir", str(st), "--real-openrouter"])
        return rc, buf.getvalue()

    def test_f3_a_transport_without_chat_timeout_is_refused_at_the_default_timeout(self):
        D = self._grok_copy(lambda t: t.replace("CHAT_TIMEOUT_S", "_CHAT_WAIT_S"))
        rc, out = self._real_main_default_timeout(D)
        self.assertEqual(rc, D.REFUSED, out)
        self.assertIn("CHAT_TIMEOUT_S", out)

    def test_f3_a_transport_that_fails_to_load_is_refused_at_the_default_timeout(self):
        D = self._grok_copy(lambda t: t + "\nraise RuntimeError('broken transport')\n")
        rc, out = self._real_main_default_timeout(D)
        self.assertEqual(rc, D.REFUSED, out)
        self.assertIn("cannot load openrouter.py", out)

    def test_f6_a_transport_price_margin_that_is_not_finite_is_refused(self):
        # GPT round 25 on #187, F6: the margin feeds exact Fraction arithmetic; infinity and NaN are not usable
        for i, value in enumerate(('float("inf")', 'Decimal("Infinity")', 'Decimal("NaN")', 'float("nan")', "0",
                                   'Decimal("-1.25")', "True")):
            with self.subTest(value=value):
                D = self._grok_copy(lambda t, v=value: t.replace('PRICE_MARGIN = Decimal("1.25")', f"PRICE_MARGIN = {v}"),
                                    name=f"copy-margin-{i}")
                with self.assertRaises(OSError) as cm:
                    D._load("grok_openrouter", "openrouter.py")
                self.assertIn("PRICE_MARGIN", str(cm.exception))

    def test_f3_the_transport_interface_is_checked_at_load(self):
        for attr in ("chat", "content_of", "provider_error", "worst_case_micro", "EXPECTED_PROVIDER", "BudgetError"):
            with self.subTest(attr):
                D = self._grok_copy(lambda t, a=attr: t.replace(f"\ndef {a}(", f"\ndef _gone_{a}(")
                                    .replace(f"\nclass {a}(", f"\nclass _Gone{a}(")
                                    .replace(f"\n{a} = ", f"\n_gone_{a} = "), name=f"copy-{attr}")
                with self.assertRaises(OSError) as cm:
                    D._load("grok_openrouter", "openrouter.py")
                self.assertIn(attr, str(cm.exception))
        self.assertIn("openrouter.py", load("dispatch.py").NEEDS)

    def test_f4_max_tokens_within_reaches_a_plan_that_fits_at_the_minimum(self):
        OR = load("openrouter.py")
        price = {"input-per-mtok": 0.1, "output-per-mtok": 0.1001, "request-usd": 0}
        self.assertEqual(OR.worst_case_micro(1, 2000, price), 251)
        n = OR.max_tokens_within(251, 1, price)
        self.assertGreaterEqual(n, 2000)
        self.assertLessEqual(OR.worst_case_micro(1, n, price), 251)
        self.assertGreater(OR.worst_case_micro(1, n + 1, price), 251)  # the largest that fits

    def test_f4_max_tokens_within_is_the_largest_fit_over_many_prices(self):
        import random
        OR = load("openrouter.py")
        rnd = random.Random(24)
        for _ in range(300):
            price = {"input-per-mtok": rnd.choice([0.1, 0.2, 1.3, 3]), "output-per-mtok": rnd.choice([0.1001, 0.5, 15]),
                     "request-usd": rnd.choice([0, 0.0001, 0.003])}
            est, budget = rnd.randrange(0, 5000), rnd.randrange(1, 200000)
            n = OR.max_tokens_within(budget, est, price)
            with self.subTest(price=price, est=est, budget=budget):
                if n > 0:
                    self.assertLessEqual(OR.worst_case_micro(est, n, price), budget)
                self.assertGreater(OR.worst_case_micro(est, n + 1, price), budget)


class Coord25_IntegrationOf26570ad(Base):
    """The coordinator on the merge of #185's 26570ad: #185 keeps the replay ledger apart from the supervisor's files
    (GPT on a723774, F2), but real mode has more files of its own: the spend ledger (with its head and lock) and the
    request log, which the user names. A request log at the supervisor's state, lock, escalation package or temporary
    name was appended to beside the watchdog's own writes."""

    BODY = GPT14_ReviewOfC2554df.BODY

    def _refused(self, log):
        self.log = log
        bp, pp, dp, dec = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, rec.calls), (3, []), self.out)
        self.assertIn("supervisor", self.out)
        used = self.used.read_text() if self.used.exists() else ""
        self.assertNotIn(dec["decision-sha256"], used, "the decision was burned")
        self.assertFalse(os.path.lexists(log) and log.stat().st_size, "the request log was written")

    def test_a_request_log_at_a_supervisor_file_is_refused_before_the_decision_is_used(self):
        st = self.dir / "state"
        D = load("dispatch.py")
        wd = D._load("host_watchdog", D.WATCHDOG_FILE)
        # the escalation reports are named by the watchdog's package_path (#185's c5e4566 line, GPT on cf46401, 2:
        # "<stem>.<status>.<16 hex>.json")
        reports = [wd.package_path(st / D.WATCHDOG_STATE, status).name for status in ("blocked", "needs-human")]
        for name in ("watchdog-state.json", "watchdog-state.json.lock", *reports, ".hs-0123456789abcdef.tmp",
                     "WATCHDOG-STATE.JSON"):
            with self.subTest(name):
                shutil.rmtree(st, ignore_errors=True)  # each case: a fresh state directory and replay-ledger pair
                for f in (self.used, self.used.with_name(self.used.name + ".auth")):
                    f.unlink(missing_ok=True)
                self._refused(st / name)

    def test_a_ledger_reached_by_another_path_of_a_state_directory_still_to_be_made_is_refused(self):
        """Two paths of one directory that no link joins (a bind mount; macOS's /System/Volumes/Data): os.path.samefile
        knows them for one, realpath does not. While the --state-dir below was absent, the names were compared: the
        ledger passed as elsewhere, the reservation wrote it where the supervisor keeps its state, and the supervisor
        refused that state after the decision was used. SAMEFILE stands in for the mount."""
        D = load("dispatch.py")
        a, b, other = self.dir / "a", self.dir / "b", self.dir / "other"
        for d in (a, b, other):
            d.mkdir()
        real, one = os.path.samefile, {a.resolve(), b.resolve()}

        def samefile(x, y):
            return real(x, y) or {Path(x).resolve(), Path(y).resolve()} <= one
        with mock.patch.object(os.path, "samefile", samefile):
            for new in ("new", "new/deep"):
                for name in ("watchdog-state.json", "watchdog-state.json.lock", ".hs-0123456789abcdef.tmp"):
                    with self.subTest(new=new, name=name):
                        why = D.supervisor_problem(a / new, "general-task", 30, ledger=b / new / name)
                        self.assertIn("the ledger file", why or "")
                        self.assertEqual(list(a.iterdir()), [])  # refused before anything is made
            for ledger in (b / "new" / "ledger.txt", b / "else" / "watchdog-state.json", b / "watchdog-state.json",
                           other / "new" / "watchdog-state.json"):
                with self.subTest(ledger=str(ledger.relative_to(self.dir))):  # controls: other files
                    self.assertIsNone(D.supervisor_problem(a / "new", "general-task", 30, ledger=ledger))
                    shutil.rmtree(a / "new")

    def test_a_request_log_only_resembling_a_temporary_name_is_used(self):
        self.limits = {"calls-limit": 50}
        # #185 (GPT on 26570ad, 9) refuses only the supervisor's exact temporary names, .hs-<SIBLING_HEX hex>.tmp; real
        # mode's own files follow the same rule (the coordinator on the merge of cf46401)
        for name in (".hs-requests.tmp", ".hs-0123456789abcde.tmp", ".hs-0123456789abcdefg.tmp", ".hs-0123456789ABCDEZ.tmp",
                     # the reports' names before #185's c5e4566 line: no longer the supervisor's
                     "watchdog-state.blocked.json", "watchdog-state.needs-human.json"):
            with self.subTest(name):
                shutil.rmtree(self.dir / "state", ignore_errors=True)
                for f in (self.used, self.used.with_name(self.used.name + ".auth")):
                    f.unlink(missing_ok=True)
                self.log = self.dir / "state" / name
                bp, pp, dp, _ = self.decided()
                rc, rec, _, _ = self.dispatch(bp, pp, dp)
                self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)

    def test_control_a_request_log_elsewhere_in_the_state_directory_is_used(self):
        self.log = self.dir / "state" / "requests.jsonl"
        bp, pp, dp, _ = self.decided()
        rc, rec, _, _ = self.dispatch(bp, pp, dp)
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)

    def test_the_spend_ledger_files_are_checked_too(self):
        D = load("dispatch.py")
        wd = D._load("host_watchdog", D.WATCHDOG_FILE)
        st = self.dir / "state" / D.WATCHDOG_STATE
        self.assertIsNone(D._real_files_clash(wd, st, [self.spend, self.log]))
        self.assertIn("supervisor", D._real_files_clash(wd, st, [self.spend, st.with_name(st.name + ".lock")]))


def _fire(self, tag):
    """Record that an injected fault fired (the coordinator on #185 round 17, F2: a stub whose arity drifted never
    fired, and the test still passed)."""
    self.__dict__.setdefault("fired", []).append(tag)


def _assert_fired(self, *tags):
    for tag in tags:
        self.assertIn(tag, self.__dict__.get("fired", []), f"the injected fault {tag!r} never fired")


class Coord26_RealOutcomes(Base):
    """#185's job identity (31ce96a): a task id is released only by a terminal outcome record. #187 classifies real
    provider replies (the owner's decision, via the coordinator): completed, length, unverified and an explicit provider
    rejection (rejected) release; a 200 with any provider error, 408 and 5xx, a truncated or malformed body and a lost
    connection block. The record carries the generation id, and the cost only when complete usage proves it."""

    fire, assertFired = _fire, _assert_fired

    def _raising(self, tag, make):
        """A stand-in that records it fired, then raises make()."""
        def raise_(*a, **k):
            self.fire(tag)
            raise make()
        return raise_
    OK_USAGE = {"prompt_tokens": 700, "completion_tokens": 900, "cost": 0.0123,
                "completion_tokens_details": {"reasoning_tokens": 400}}

    def _http(self, code, body: bytes, cut=False, headers=()):
        import email.message
        emitted = []  # what this fake provider actually emitted
        hdrs = email.message.Message()
        for k, v in headers:
            hdrs[k] = v

        class Fp:
            def __init__(self):
                self.done = False

            def read(self, n=-1):
                if cut:
                    emitted.append(("cut", body[: len(body) // 2]))
                    raise http.client.IncompleteRead(body[: len(body) // 2])
                if self.done:
                    return b""
                self.done = True
                emitted.append(("body", body))
                return body

            def close(self):
                pass

        class Opener:
            calls = []

            def factory(self):
                return self

            def open(self, req, timeout=None):
                Opener.calls.append(req.full_url)
                emitted.append(("status", code))
                if headers:
                    emitted.append(("headers", tuple(headers)))
                raise urllib.error.HTTPError(req.full_url, code, "err", hdrs, Fp())
        o = Opener()
        o.calls = Opener.calls = []
        o.emitted = emitted
        return o

    def _raw200(self, pieces, end_error=None, headers=()):
        import email.message
        emitted = []  # what this fake provider actually emitted
        hdrs = email.message.Message()
        for k, v in headers:
            hdrs[k] = v

        class Resp:
            status, length = 200, None

            def __init__(self):
                self._p = list(pieces)
                self.headers = hdrs

            def read1(self, n):
                if self._p:
                    piece = self._p.pop(0)
                    emitted.append(("bytes", piece))
                    return piece
                if end_error is not None:
                    emitted.append(("raised", type(end_error).__name__))
                    raise end_error
                return b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            calls = []

            def factory(self):
                return self

            def open(self, req, timeout=None):
                Opener.calls.append(req.full_url)
                emitted.append(("headers", [tuple(h) for h in headers]))
                return Resp()
        o = Opener()
        o.calls = Opener.calls = []
        o.emitted = emitted
        return o

    def outcomes(self):
        a = self.used.with_name(self.used.name + ".auth")
        return [ln.split() for ln in a.read_text().splitlines() if ln.startswith("outcome ")] if a.exists() else []

    def run_one(self, rec, prepare=None):
        child = []

        def prep(D, OR):
            real = D.send_child

            def spy(argv):
                rc = real(argv)
                child.append(rc)
                return rc
            D.send_child = spy
            if prepare:
                prepare(D, OR)
        bp, pp, dp, dec = self.decided()
        rc, rec, D, OR = self.dispatch(bp, pp, dp, rec=rec, prepare=prep)
        return rc, (child[0] if child else None), dec, D, OR

    def again(self):
        """A fresh decision (a new hash) for the same task id, answered by a good reply: (rc, output)."""
        bp, pp, dp, dec = self.decided(brief=self.brief(estimatedTokens=15000))
        rc, _, _, _ = self.dispatch(bp, pp, dp, rec=Recorder(payload=reply()))
        return rc, self.out, dec

    def released(self, dec1):
        rc, out, dec2 = self.again()
        self.assertNotEqual(dec2["decision-sha256"], dec1["decision-sha256"])
        self.assertEqual(dec2["task-id"], dec1["task-id"])
        return rc, out

    TERMINAL = [
        # name, opener builder, class, status, parent rc, child rc, request id, cost
        ("completed", lambda s: Recorder(payload=reply()), "completed", "200", 0, 0, "gen-test", "12300"),
        ("length", lambda s: Recorder(payload=dict(reply(), choices=[{"message": {"content": "part"},
                                                                       "finish_reason": "length"}])),
         "length", "200", 7, 7, "gen-test", "12300"),
        ("another model", lambda s: Recorder(payload=reply(model="other-model")), "unverified", "200", 5, 7,
         "gen-test", "-"),
        ("402 payment required", lambda s: s._http(402, json.dumps({"error": {"code": 402, "message": "no credits",
                                                    "metadata": {"error_type": "payment_required"}}}).encode()),
         "rejected", "402", 5, 8, "-", "-"),
        ("429 rate limited", lambda s: s._http(429, json.dumps({"error": {"code": 429, "message": "slow down"}}).encode()),
         "rejected", "429", 5, 7, "-", "-"),
        ("400 invalid", lambda s: s._http(400, json.dumps({"error": {"code": 400, "message": "bad"}}).encode()),
         "rejected", "400", 5, 8, "-", "-"),
        ("401 credentials", lambda s: s._http(401, json.dumps({"error": {"code": 401, "message": "bad key",
                                                 "metadata": {"error_type": "authentication"}}}).encode()),
         "rejected", "401", 5, 8, "-", "-"),
        # a generation that had started: the usage proves a cost, never written as the outcome's cost (only "-"),
        # and the spend ledger settles at no less than it
        ("400 max_tokens_exceeded with usage", lambda s: s._http(400, json.dumps({
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.5},
            "error": {"code": 400, "message": "cut", "metadata": {"error_type": "max_tokens_exceeded"}}}).encode()),
         "rejected", "400", 5, 8, "-", "-"),
        ("403 output flagged", lambda s: s._http(403, json.dumps({"error": {"code": 403, "message": "flagged",
                                                 "metadata": {"error_type": "content_policy_violation"}}}).encode()),
         "rejected", "403", 5, 8, "-", "-"),
    ]

    def test_a_terminal_real_reply_records_its_outcome_and_releases_the_task(self):
        self.limits = {"calls-limit": 50, "cash-cap-per-task-usd": 4.5}
        for name, build, cls, status, prc, crc, rid, cost in self.TERMINAL:
            with self.subTest(name):
                self.fresh()
                rc, child, dec, D, OR = self.run_one(build(self))
                self.assertEqual((rc, child), (prc, crc), self.out)
                out = self.outcomes()
                self.assertEqual(len(out), 1, out)
                o = out[0]
                self.assertEqual((o[3], o[4], o[5], o[8], o[9]), (dec["task-id"], cls, status, rid, cost), o)
                resp = sorted((self.dir / "state").glob("dispatch-*/response.json"))[-1]
                self.assertEqual((o[6], o[7]), (hashlib.sha256(resp.read_bytes()).hexdigest(),
                                                str(resp.stat().st_size)))
                if cost == "-":
                    self.assertGreater(OR.spent_micro(self.spend), 0, "an unknown cost was booked as zero")
                if "with usage" in name:
                    self.assertGreaterEqual(OR.spent_micro(self.spend), 500_000, "settled below the proven usage")
                rc2, out2 = self.released(dec)
                self.assertEqual(rc2, 0, out2)

    BLOCKING = [
        # name, the faulty reply, and the witness of what the fake provider emitted (a valid reply emits none of these)
        ("200 with a top-level error", lambda s: Recorder(payload=dict(reply(), error={"code": 502})),
         lambda e: e[-1][:2] == ("reply", 200) and b'"error": {"code": 502}' in e[-1][2]),
        ("200 with a choice error", lambda s: Recorder(payload=dict(reply(), choices=[
            {"message": {"content": "x"}, "finish_reason": "stop", "error": {"code": 502}}])),
         lambda e: e[-1][:2] == ("reply", 200) and b'"error": {"code": 502}' in e[-1][2]),
        ("200 with finish_reason error", lambda s: Recorder(payload=dict(reply(), choices=[
            {"message": {"content": "x"}, "finish_reason": "error"}])),
         lambda e: e[-1][:2] == ("reply", 200) and b'"finish_reason": "error"' in e[-1][2]),
        ("502 with a whole error body", lambda s: s._http(502, json.dumps({"error": {"code": 502}}).encode()),
         lambda e: ("status", 502) in e),
        ("503", lambda s: s._http(503, json.dumps({"error": {"code": 503}}).encode()), lambda e: ("status", 503) in e),
        ("504", lambda s: s._http(504, json.dumps({"error": {"code": 504}}).encode()), lambda e: ("status", 504) in e),
        ("500", lambda s: s._http(500, json.dumps({"error": {"code": 500}}).encode()), lambda e: ("status", 500) in e),
        ("408", lambda s: s._http(408, json.dumps({"error": {"code": 408}}).encode()), lambda e: ("status", 408) in e),
        ("402 body cut short", lambda s: s._http(402, json.dumps({"error": {"code": 402, "message": "x" * 50}}).encode(),
                                                 cut=True),
         lambda e: ("status", 402) in e and any(x[0] == "cut" for x in e)),
        ("402 body not JSON", lambda s: s._http(402, b"<html>payment required</html>"),
         lambda e: ("body", b"<html>payment required</html>") in e),
        # GPT round 25 on #187, F1: a rejection is terminal only when its framing is whole and consistent, as a reply's
        ("429 conflicting Content-Length", lambda s: s._http(429, RATE_LIMITED, headers=(
            ("Content-Length", str(len(RATE_LIMITED))), ("Content-Length", str(len(RATE_LIMITED) + 1)))),
         lambda e: ("status", 429) in e and any(x[0] == "headers" and len(x[1]) == 2 for x in e)),
        ("400 Content-Length beside Transfer-Encoding", lambda s: s._http(400, BAD_REQUEST, headers=(
            ("Content-Length", str(len(BAD_REQUEST))), ("Transfer-Encoding", "chunked"))),
         lambda e: ("status", 400) in e and any(x[0] == "headers" and ("Transfer-Encoding", "chunked") in x[1]
                                                for x in e)),
        ("429 shorter than its Content-Length", lambda s: s._http(429, RATE_LIMITED, headers=(
            ("Content-Length", str(len(RATE_LIMITED) + 7)),)),
         lambda e: ("status", 429) in e and ("body", RATE_LIMITED) in e
         and any(x[0] == "headers" and x[1] == (("Content-Length", str(len(RATE_LIMITED) + 7)),) for x in e)),
        ("200 body truncated", lambda s: s._raw200([json.dumps(reply()).encode()[:40]],
                                                   http.client.IncompleteRead(b"")),
         lambda e: ("raised", "IncompleteRead") in e and sum(len(x[1]) for x in e if x[0] == "bytes") == 40),
        ("200 body malformed", lambda s: s._raw200([b'{"choices": nonsense}']),
         lambda e: ("bytes", b'{"choices": nonsense}') in e),
        ("connection reset", lambda s: Recorder(payload=reply(), error=ConnectionResetError(104, "reset")),
         lambda e: ("raised", "ConnectionResetError") in e),
    ]

    def test_an_ambiguous_real_reply_records_nothing_and_blocks_the_task(self):
        for name, build, witness in self.BLOCKING:
            with self.subTest(name):
                self.fresh()
                opener = build(self)
                rc, child, dec, D, OR = self.run_one(opener)
                self.assertTrue(witness(opener.emitted), f"the fake did not emit the fault: {opener.emitted!r}"[:400])
                self.assertEqual(child, D.SEND_UNRESOLVED, self.out)
                self.assertNotEqual(rc, 0, self.out)
                self.assertEqual(self.outcomes(), [])
                self.assertIn("outcome is unknown", self.out)
                self.assertGreater(OR.spent_micro(self.spend), 0, "an unresolved call was booked as zero")
                rc2, out2 = self.released(dec)
                self.assertEqual(rc2, 3, out2)
                self.assertIn("job blocked", out2)

    def test_a_child_that_refuses_before_any_request_closes_and_releases(self):
        cases = [
            ("budget refusal", lambda D, OR: setattr(OR, "reserve", self._raising(
                "budget refusal", lambda: OR.BudgetError("worst case over the allowance"))), 6),
            ("recheck refusal", lambda D, OR: setattr(OR, "chat", self._raising(
                "recheck refusal", lambda: OR.RecheckRefused("Gate 3 failed at the real time; nothing sent"))), 3),
        ]
        for name, prep, prc in cases:
            with self.subTest(name):
                self.fresh()
                rec = Recorder(payload=reply())
                rc, child, dec, D, OR = self.run_one(rec, prepare=prep)
                self.assertFired(name)
                self.assertEqual((rc, child, rec.calls), (prc, D.CLOSED_BEFORE_SEND, []), self.out)
                self.assertEqual([o[4] for o in self.outcomes()], ["closed"])
                rc2, out2 = self.released(dec)
                self.assertEqual(rc2, 0, out2)

    def test_only_a_rate_limit_rejection_is_repair_eligible(self):
        # the coordinator on the plan: a repair resends the same request; only 429 (transient by definition) can then
        # succeed. Every other rejection is terminal at the supervisor (REJECTED_FINAL, not a repair exit)
        D = load("dispatch.py")
        self.assertNotIn(D.REJECTED_FINAL, (D.CLOSED_BEFORE_SEND, D.RESPONSE_UNVERIFIED, 0, D.SEND_UNRESOLVED))
        for status, want in (("429", D.RESPONSE_UNVERIFIED), ("400", D.REJECTED_FINAL), ("401", D.REJECTED_FINAL),
                             ("402", D.REJECTED_FINAL), ("403", D.REJECTED_FINAL), ("404", D.REJECTED_FINAL),
                             ("413", D.REJECTED_FINAL), ("422", D.REJECTED_FINAL)):
            with self.subTest(status=status):
                self.assertEqual(D.child_exit("rejected", status), want)

    def test_a_publication_failure_is_resolved_never_repaired(self):
        # the coordinator on the plan: a verified, settled reply that only fails to be published is a local failure;
        # its outcome stays "completed" (the child exits 0: no repair, no second paid send), the parent exits 9 and
        # names the persisted reply
        self.fresh()
        rec = Recorder(payload=reply())
        def unpublished(*a, **k):
            self.fire("publication failure")
            return None, "the disk is full"
        rc, child, dec, D, OR = self.run_one(rec, prepare=lambda D, OR: setattr(D, "_publish_bundle", unpublished))
        self.assertFired("publication failure")
        self.assertEqual((rc, child, len(rec.calls)), (D.PUBLISH_FAILED, 0, 1), self.out)
        self.assertEqual([o[4] for o in self.outcomes()], ["completed"])
        self.assertIn("response.json", self.out)
        self.assertIn("could not be published", self.out)

    def test_a_failed_settlement_is_resolved_never_repaired(self):
        # the coordinator on the plan: settlement is local bookkeeping after a complete reply; a ledger failure there
        # must not pay for a second send. The outcome keeps the reply's class, its cost "-" (the reservation stays at
        # its worst case), and the parent reports the failure, never a success. The child never exits with a repair
        # exit: a class the supervisor would repair (length, unverified) exits REJECTED_FINAL instead, released but
        # never repaired (GPT round 25 on #187, F2: "length" exited 7, a repair exit)
        D0 = load("dispatch.py")
        for name, payload, cls, crc in (
                ("stop", reply(), "unsettled", D0.REJECTED_FINAL),  # GPT round 26 on #187, F1: never "completed"
                ("length", dict(reply(), choices=[{"message": {"content": "part"}, "finish_reason": "length"}]),
                 "length", D0.REJECTED_FINAL),
                ("content_filter", dict(reply(), choices=[{"message": {"content": "part"},
                                                           "finish_reason": "content_filter"}]),
                 "content_filtered", D0.REJECTED_FINAL),
                ("another model", reply(model="other-model"), "unverified", D0.REJECTED_FINAL)):
            with self.subTest(name):
                self.fresh()
                rec = Recorder(payload=payload)
                rc, child, dec, D, OR = self.run_one(rec, prepare=lambda D, OR: setattr(OR, "settle", self._raising(
                    "settlement failure", lambda: OSError(28, "No space left on device"))))
                self.assertFired("settlement failure")
                self.assertEqual((child, len(rec.calls)), (crc, 1), self.out)
                self.assertNotEqual(rc, 0, self.out)
                self.assertIn("NOT settled", self.out)
                o = self.outcomes()
                self.assertEqual([(x[4], x[9]) for x in o], [(cls, "-")], o)

    # the owner's decision of 2026-12-12 (via the coordinator, after GPT's design answer, option A): a complete,
    # identity-verified 200 reply whose one choice finishes "content_filter" is "content_filtered": final. It
    # releases nothing for a retry: the child exits REJECTED_FINAL (never repaired), and the task id is refused any
    # further dispatch before any reservation or request, whatever its repair allowance; a retry needs a new task id
    @staticmethod
    def filtered(usage="default"):
        doc = reply(usage=usage) if usage != "default" else reply()
        doc["choices"] = [{"message": {"content": "", "refusal": "declined"}, "finish_reason": "content_filter"}]
        return doc

    FILTERED = [
        # name, usage, whether complete usage proves the cost (the outcome then records the settled cost; else "-",
        # the spend ledger keeping its conservative settlement, as for any reply)
        ("output generated, nonzero cost", {"prompt_tokens": 700, "completion_tokens": 40, "cost": 0.0011}, True),
        ("no output, prompt charged", {"prompt_tokens": 700, "completion_tokens": 0, "cost": 0.0007}, True),
        ("no output, zero cost", {"prompt_tokens": 700, "completion_tokens": 0, "cost": 0}, True),
        ("no usage at all", None, False),
    ]

    def assertRefusedBeforeReservation(self, dec):
        """A fresh decision for the same task id is refused before any reservation or request."""
        spent = None
        try:
            spent = load("openrouter.py").spent_micro(self.spend)
        except Exception:  # noqa: BLE001 - no spend ledger yet
            pass
        self._fresh_n = getattr(self, "_fresh_n", 0) + 1  # a new decision hash each time: never a replay
        bp, pp, dp, dec2 = self.decided(brief=self.brief(estimatedTokens=17000 + self._fresh_n))
        self.assertEqual(dec2["task-id"], dec["task-id"])
        rec2 = Recorder(payload=reply())
        rc, _, D, OR = self.dispatch(bp, pp, dp, rec=rec2)
        self.assertEqual((rc, rec2.calls), (D.REFUSED, []), self.out)
        self.assertIn("content-filtered", self.out)
        self.assertIn("No chat request sent", self.out)  # refused by _reserve, after the live price fetch
        if spent is not None:
            self.assertEqual(OR.spent_micro(self.spend), spent, "the refused dispatch reserved spend")
        a = self.used.with_name(self.used.name + ".auth")
        self.assertNotIn(dec2["decision-sha256"], self.used.read_text() + a.read_text(), "the refusal reserved it")

    def test_a_content_filtered_reply_is_final_and_its_task_is_refused_again(self):
        D0 = load("dispatch.py")
        for name, usage, proven in self.FILTERED:
            with self.subTest(name):
                self.fresh()
                rec = Recorder(payload=self.filtered(usage))
                rc, child, dec, D, OR = self.run_one(rec)
                self.assertEqual((child, len(rec.calls)), (D0.REJECTED_FINAL, 1), self.out)
                self.assertNotEqual(rc, 0, self.out)
                spent = OR.spent_micro(self.spend)  # one call: the ledger holds its settlement
                self.assertGreater(spent, 0)
                cost = str(spent) if proven else "-"
                self.assertEqual([(o[4], o[5], o[9]) for o in self.outcomes()], [("content_filtered", "200", cost)])
                self.assertIn("stopped by a content filter: that outcome is final", self.out)
                self.assertFalse((self.dir / "state" / "response-content.txt").exists())
                self.assertRefusedBeforeReservation(dec)
                # again, after a supervisor restart (a fresh watchdog state): the ledger still refuses it
                for f in (self.dir / "state").glob("watchdog-state.json*"):
                    f.unlink()
                self.assertRefusedBeforeReservation(dec)

    def test_a_content_filtered_reply_on_the_repair_after_a_rate_limit_is_final(self):
        # two dispatches of one task id: the first is rate limited (429, released, its one repair allowed); the repair,
        # a fresh decision, gets a filtered reply and is final (exit 8); a third is refused before any reservation
        self.fresh()
        first = self._http(429, RATE_LIMITED)
        rc1, child1, dec1, D, OR = self.run_one(first)
        self.assertEqual((child1, len(first.calls)), (D.RESPONSE_UNVERIFIED, 1), self.out)
        child = []

        def spy(D, OR):
            real = D.send_child
            D.send_child = lambda argv: child.append(real(argv)) or child[-1]
        bp, pp, dp, dec2 = self.decided(brief=self.brief(estimatedTokens=15000))
        self.assertEqual(dec2["task-id"], dec1["task-id"])
        rec = Recorder(payload=self.filtered())
        rc2, _, D, OR = self.dispatch(bp, pp, dp, rec=rec, prepare=spy)
        self.assertEqual((child, len(rec.calls)), ([D.REJECTED_FINAL], 1), self.out)
        self.assertNotEqual(rc2, 0, self.out)
        self.assertEqual([o[4] for o in self.outcomes()], ["rejected", "content_filtered"])
        self.assertRefusedBeforeReservation(dec2)

    def test_another_model_stays_unverified_and_repairable(self):
        # only the content filter moved: a complete reply from another model or provider is "unverified", as before
        self.fresh()
        doc = reply(model="other-model")
        doc["choices"][0]["finish_reason"] = "content_filter"
        rec = Recorder(payload=doc)
        rc, child, dec, D, OR = self.run_one(rec)
        self.assertEqual(child, D.RESPONSE_UNVERIFIED, self.out)
        self.assertEqual([o[4] for o in self.outcomes()][:1], ["unverified"])

    def test_a_content_filtered_outcome_that_cannot_be_recorded_blocks(self):
        # the outcome write fails: nothing is recorded, the dispatch stays unresolved (blocked), never a success
        self.fresh()
        rec = Recorder(payload=self.filtered())

        def broken(D, OR):
            def fail(*a, **k):
                self.fire("outcome write")
                raise OSError(28, "No space left on device")
            D._record_outcome = fail
        rc, child, dec, D, OR = self.run_one(rec, prepare=broken)
        self.assertFired("outcome write")
        self.assertEqual(self.outcomes(), [])
        self.assertNotEqual(rc, 0, self.out)
        self.assertEqual(len(rec.calls), 1, self.out)
        # GPT round 26 on #187, F4: never reported final when its outcome is not recorded
        self.assertNotIn("final", self.out)
        rc2, out2, _ = self.again()
        self.assertNotEqual(rc2, 0, out2)
        self.assertIn("job blocked", out2)

    def test_a_filtered_reply_is_reported_final_only_when_classified_and_recorded(self):
        # GPT round 26 on #187, F4: report_real said "that outcome is final" from the finish_reason and identity alone.
        # A filter finish whose message has no string content is no recognised completion (classify_real: None), and a
        # content_filtered outcome whose write fails is not recorded: either way the task stays unresolved, and the
        # report must not call the outcome final (it said so, then "the outcome is unknown")
        unrecognised = self.filtered()
        unrecognised["choices"][0]["message"] = {"refusal": "declined"}

        def unwritten(D, OR):
            real = D._record_outcome

            def fail(*a, **k):
                if "content_filtered" in a:
                    self.fire("filtered outcome write")
                    raise OSError(28, "No space left on device")
                return real(*a, **k)
            D._record_outcome = fail
        for name, payload, prepare in (("no string content", unrecognised, None),
                                       ("its outcome write fails", self.filtered(), unwritten)):
            with self.subTest(name):
                self.fresh()
                rec = Recorder(payload=payload)
                rc, child, dec, D, OR = self.run_one(rec, prepare=prepare)
                if prepare is not None:
                    self.assertFired("filtered outcome write")
                self.assertEqual(len(rec.calls), 1, self.out)
                self.assertEqual(self.outcomes(), [])
                self.assertNotEqual(rc, 0, self.out)
                self.assertNotIn("final", self.out)
                self.assertIn("unknown", self.out)

    def test_content_filtered_is_a_valid_outcome_line_and_never_admits_its_task(self):
        D = load("dispatch.py")
        # its minimum recorded length is a reply classify_real() takes as content_filtered (as #185 pins its own)
        minimal = {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]}
        self.assertEqual(D.MIN_RESPONSE_BYTES["content_filtered"], len(json.dumps(minimal, separators=(",", ":"))))
        self.fresh()
        self.run_one(Recorder(payload=self.filtered()))  # a real child's record, with the minimal reply in it
        record = json.loads(sorted((self.dir / "state").glob("dispatch-*/response.json"))[-1].read_text())
        self.assertEqual(D.classify_real(record)[0], "content_filtered")
        self.assertEqual(D.classify_real(dict(record, response=minimal))[0], "content_filtered")
        self.assertIn("content_filtered", D.OUTCOME_CLASSES)
        self.assertEqual(D.child_exit("content_filtered"), D.REJECTED_FINAL)
        self.assertEqual(D.child_exit("content_filtered", "200", repairable=False), D.REJECTED_FINAL)
        longest = max(len(c) for c in D.OUTCOME_CLASSES)
        line = D._outcome_line("a" * 32, "b" * 64, "t" * 128, "content_filtered", "200", "c" * 64,
                               str(D.REAL_RECORD_MAX_BYTES), "r" * 128, "9" * D.COST_DIGITS)
        self.assertLessEqual(len(line) + 1, D.OUTCOME_LINE_BYTES)  # the capacity accounting holds the longest class
        self.assertGreaterEqual(D.OUTCOME_LINE_BYTES, len(line.replace("content_filtered", "x" * longest)) + 1)

    def test_unsettled_is_a_valid_outcome_line_with_no_cost_and_exits_final(self):
        # GPT round 26 on #187, F1: the class a verified "stop" reply takes when its settlement failed
        D = load("dispatch.py")
        minimal = {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]}
        self.assertEqual(D.MIN_RESPONSE_BYTES["unsettled"], len(json.dumps(minimal, separators=(",", ":"))))
        self.fresh()
        self.run_one(Recorder(payload=reply()))  # a real child's record of a verified, settled reply
        record = json.loads(sorted((self.dir / "state").glob("dispatch-*/response.json"))[-1].read_text())
        self.assertEqual(D.classify_real(record)[0], "completed")
        for name, broken in (("not settled", dict(record, settled=False)),
                             ("an error noted", dict(record, error="settlement failed after the call")),
                             ("minimal reply", dict(record, response=minimal, settled=False))):
            with self.subTest(name):
                self.assertEqual(D.classify_real(broken)[0::4], ("unsettled", "-"))
        self.assertEqual(D.child_exit("unsettled"), D.REJECTED_FINAL)
        self.assertEqual(D.child_exit("unsettled", "200", repairable=False), D.REJECTED_FINAL)
        self.assertGreaterEqual(max(map(len, D.OUTCOME_CLASSES)), len("unsettled"))
        # an unsettled outcome line never carries a cost: its settlement failed
        nonce, decision = "a" * 32, "b" * 64
        issued, consumed = {nonce: (decision,)}, {nonce}
        for cost, ok in (("-", True), ("1700", False)):
            with self.subTest(cost=cost):
                parts = D._outcome_line(nonce, decision, "task", "unsettled", "200", "c" * 64, "900", "-",
                                        cost).split(" ")
                self.assertIs(D._outcome_ok(parts, issued, consumed, {}), ok)

    def test_a_failed_settlement_never_restores_the_repair_allowance(self):
        # GPT round 26 on #187, F1: a complete, verified "stop" reply whose settlement failed was recorded "completed",
        # and _job_problem counts the repair allowance from the last "completed" outcome: the failed settlement reset
        # it. Its own class, "unsettled", resolves the dispatch (released, never repaired) and resets nothing: after a
        # cut-off reply (one repair allowed) and that repair, a third dispatch of the task is refused before any
        # reservation or request
        self.fresh()
        cut = Recorder(payload=dict(reply(), choices=[{"message": {"content": "part"}, "finish_reason": "length"}]))
        rc1, child1, dec1, D, OR = self.run_one(cut)
        self.assertEqual((child1, len(cut.calls)), (D.RESPONSE_UNVERIFIED, 1), self.out)
        child = []

        def unsettled(D, OR):
            real = D.send_child
            D.send_child = lambda argv: child.append(real(argv)) or child[-1]
            OR.settle = self._raising("settlement failure", lambda: OSError(28, "No space left on device"))
        bp, pp, dp, dec2 = self.decided(brief=self.brief(estimatedTokens=15000))
        self.assertEqual(dec2["task-id"], dec1["task-id"])
        rec = Recorder(payload=reply())
        rc2, _, D, OR = self.dispatch(bp, pp, dp, rec=rec, prepare=unsettled)
        self.assertFired("settlement failure")
        self.assertEqual((child, len(rec.calls)), ([D.REJECTED_FINAL], 1), self.out)
        self.assertNotEqual(rc2, 0, self.out)
        self.assertEqual([o[4] for o in self.outcomes()], ["length", "unsettled"])
        self.assertEqual(self.outcomes()[1][9], "-")  # its cost unknown: the reservation stays at its worst case
        bp, pp, dp, dec3 = self.decided(brief=self.brief(estimatedTokens=17000))
        self.assertEqual(dec3["task-id"], dec1["task-id"])
        spent = OR.spent_micro(self.spend)
        rec3 = Recorder(payload=reply())
        rc3, _, D, OR = self.dispatch(bp, pp, dp, rec=rec3)
        self.assertEqual((rc3, rec3.calls), (D.REFUSED, []), self.out)
        self.assertIn("used its repair allowance", self.out)
        self.assertEqual(OR.spent_micro(self.spend), spent, "the refused dispatch reserved spend")
        a = self.used.with_name(self.used.name + ".auth")
        self.assertNotIn(dec3["decision-sha256"], self.used.read_text() + a.read_text(), "the refusal reserved it")

    def test_a_ledger_pair_from_before_the_unsettled_class_is_refused_in_real_mode(self):
        # GPT round 27 on #187, R27-F1: a pair written before "unsettled" may record a verified reply whose settlement
        # failed as "completed" (cost "-"), which resets the repair count; the reader cannot tell it from a settled one.
        # Real mode therefore uses only pairs it marked when it created them (the "format real-2" record) and refuses
        # any other before any reservation or request, without reinterpreting old lines. Here: a cut-off reply, then
        # its repair recorded "completed" with cost "-" and no marker, as the old writer left it; a third decision
        self.fresh()
        cut = Recorder(payload=dict(reply(), choices=[{"message": {"content": "part"}, "finish_reason": "length"}]))
        _, child1, dec1, D, OR = self.run_one(cut)
        self.assertEqual(child1, D.RESPONSE_UNVERIFIED, self.out)
        bp, pp, dp, dec2 = self.decided(brief=self.brief(estimatedTokens=15000))
        rc2, _, D, OR = self.dispatch(bp, pp, dp, rec=Recorder(payload=reply()))
        self.assertEqual(rc2, 0, self.out)
        self.assertEqual([o[4] for o in self.outcomes()], ["length", "completed"])
        auth = self.used.with_name(self.used.name + ".auth")
        old = [ln for ln in self.used.read_text().splitlines() if not ln.startswith("format ")]
        self.used.write_text("".join(ln + "\n" for ln in old))  # no marker, as the old writer left the pair
        lines = auth.read_text().splitlines()
        lines = [" ".join(ln.split()[:9] + ["-"]) if ln.startswith("outcome ") and ln.split()[4] == "completed"
                 else ln for ln in lines]  # its settlement failed: cost "-"
        auth.write_text("".join(ln + "\n" for ln in lines))
        spent = OR.spent_micro(self.spend)
        bp, pp, dp, dec3 = self.decided(brief=self.brief(estimatedTokens=17000))
        self.assertEqual(dec3["task-id"], dec1["task-id"])
        rec3 = Recorder(payload=reply())
        rc3, _, D, OR = self.dispatch(bp, pp, dp, rec=rec3)
        self.assertEqual((rc3, rec3.calls), (D.REFUSED, []), self.out)
        self.assertIn("Start a fresh ledger pair", self.out)
        self.assertEqual(OR.spent_micro(self.spend), spent, "the refused dispatch reserved spend")
        self.assertNotIn(dec3["decision-sha256"], self.used.read_text() + auth.read_text(), "the refusal reserved it")

    def test_real_mode_marks_the_pairs_it_creates_and_mock_mode_never_needs_the_mark(self):
        # GPT round 27 on #187, R27-F1: the marker is written with a new pair (or added to a pair holding nothing but
        # its generation records, an interrupted start), right after the ledger's generation record; mock mode writes
        # none and accepts pairs with or without it
        self.fresh()
        rc, child, dec, D, OR = self.run_one(Recorder(payload=reply()))
        self.assertEqual((rc, child), (0, 0), self.out)
        lines = self.used.read_text().splitlines()
        self.assertTrue(lines[0].startswith("generation "), lines)
        self.assertEqual(lines[1], D.REAL_FORMAT_RECORD, lines)
        self.assertEqual(sum(ln == D.REAL_FORMAT_RECORD for ln in lines), 1, lines)
        auth = self.used.with_name(self.used.name + ".auth")
        self.assertNotIn("format ", auth.read_text())
        # an interrupted start: only the generation records; real mode adds its marker and proceeds
        self.fresh()
        gen, auth = "0" * 32, self.used.with_name(self.used.name + ".auth")
        self.used.parent.mkdir(parents=True, exist_ok=True)
        for f in (self.used, auth):
            f.write_text(f"generation {gen}\n")
            f.chmod(0o600)  # as the dispatcher creates them
        rc, child, dec, D, OR = self.run_one(Recorder(payload=reply()))
        self.assertEqual((rc, child), (0, 0), self.out)
        self.assertEqual(self.used.read_text().splitlines()[:2], [f"generation {gen}", D.REAL_FORMAT_RECORD])
        # the reader takes the marker only right after the generation record, once
        with D._flocked(self.used, auth) as (lfd, afd):
            self.assertTrue(D._read_pair(self.used, lfd, afd).real_format)
        text = self.used.read_text()
        for name, bad in (("twice", text + D.REAL_FORMAT_RECORD + "\n"),
                          ("after a reservation", text.replace(D.REAL_FORMAT_RECORD + "\n", "")
                           + D.REAL_FORMAT_RECORD + "\n"),
                          ("another version", text.replace(D.REAL_FORMAT_RECORD, "format real-9"))):
            with self.subTest(name):
                self.used.write_text(bad)
                with D._flocked(self.used, auth) as (lfd, afd), self.assertRaises(OSError):
                    D._read_pair(self.used, lfd, afd)
        self.used.write_text(text)
        # only the ledger holds it: the auth ledger, after its generation record, never does
        atext = auth.read_text()
        first, rest = atext.split("\n", 1)
        with self.subTest("in the auth ledger"):
            auth.write_text(f"{first}\n{D.REAL_FORMAT_RECORD}\n{rest}")
            with D._flocked(self.used, auth) as (lfd, afd), self.assertRaises(OSError):
                D._read_pair(self.used, lfd, afd)
        auth.write_text(atext)

    def test_real_mode_refuses_a_pair_mock_mode_made(self):
        # GPT round 27 on #187, R27-F1 (the coordinator): a pair mock mode created and reserved in carries no marker;
        # real mode refuses it before any reservation or request, as it does a pair from before the unsettled class
        self.fresh()
        D = load("dispatch.py")
        self.used.parent.mkdir(parents=True, exist_ok=True)
        self.assertIsNotNone(D._reserve(self.used, "a" * 64, "mock-task"))  # mock mode's call: no real=
        self.assertNotIn("format ", self.used.read_text())
        before = (self.used.read_text(), self.used.with_name(self.used.name + ".auth").read_text())
        bp, pp, dp, dec = self.decided()
        rec = Recorder(payload=reply())
        rc, _, D, OR = self.dispatch(bp, pp, dp, rec=rec)
        self.assertEqual((rc, rec.calls), (D.REFUSED, []), self.out)
        self.assertIn("start a fresh ledger pair for real mode", self.out.lower())
        self.assertIn("keep them as the record of its dispatches", self.out)
        self.assertEqual((self.used.read_text(), self.used.with_name(self.used.name + ".auth").read_text()), before,
                         "the refused pair was changed")

    def test_the_two_modes_never_write_to_one_pair(self):
        # GPT round 28 on #187, R28-F1: mixed-mode histories are not supported. A mock completion settles nothing, yet
        # in a real pair it would count as a completed dispatch. Every writer of the pair checks its own mode against
        # the pair's marker, under both locks, before it appends: the reservation, the issued record, the child's
        # consumption and the outcome (the parent's and the child's closure, and every reply's). A mismatch is
        # refused and leaves both files byte-identical; the ordinary unmarked mock path is the control
        D = load("dispatch.py")
        nonce, sha, made = "1" * 32, "2" * 64, []

        def snapshot(L):
            return L.read_bytes(), L.with_name(L.name + ".auth").read_bytes()

        def pair_with(real, stage):
            """A pair one mode wrote, its first dispatch taken to stage: reserved, issued or consumed."""
            made.append(1)
            L = self.dir / f"mode-{len(made)}-{real}-{stage}" / "ledger.txt"
            L.parent.mkdir()
            gen = D._reserve(L, "a" * 64, "task-a", real=True) if real else D._reserve(L, "a" * 64, "task-a")
            if stage in ("issued", "consumed"):
                D._record_issued(L, gen, nonce, "a" * 64, sha, real=real)
            if stage == "consumed":
                self.assertIsNone(D._consume(L, gen, nonce, "a" * 64, sha, real=real))
            return L, gen

        for real in (True, False):
            other = not real
            with self.subTest(pair="real" if real else "mock", writer="reservation"):
                L, gen = pair_with(real, "reserved")
                before = snapshot(L)
                with self.assertRaises(OSError) as cm:
                    D._reserve(L, "b" * 64, "task-b", real=other)
                self.assertIn("separate ledger for mock dispatch" if real else "fresh ledger pair", str(cm.exception))
                self.assertEqual(snapshot(L), before)
            with self.subTest(pair="real" if real else "mock", writer="issued record"):
                L, gen = pair_with(real, "reserved")
                before = snapshot(L)
                with self.assertRaises(OSError):
                    D._record_issued(L, gen, nonce, "a" * 64, sha, real=other)
                self.assertEqual(snapshot(L), before)
            with self.subTest(pair="real" if real else "mock", writer="consumption"):
                L, gen = pair_with(real, "issued")
                before = snapshot(L)
                self.assertIsNotNone(D._consume(L, gen, nonce, "a" * 64, sha, real=other))
                self.assertEqual(snapshot(L), before)
            for cls, stage, kw in (("closed", "issued", {}), ("closed", "consumed", {"consumed_here": True}),
                                   ("completed", "consumed", {})):
                with self.subTest(pair="real" if real else "mock", writer=f"outcome {cls} after {stage}"):
                    L, gen = pair_with(real, stage)
                    before = snapshot(L)
                    args = (cls,) if cls == "closed" else (cls, "200", "c" * 64, "900")
                    with self.assertRaises(OSError):
                        D._record_outcome(L, gen, nonce, "a" * 64, sha, *args, real=other, **kw)
                    self.assertEqual(snapshot(L), before)
        with self.subTest("control: the ordinary unmarked mock path"):
            L, gen = pair_with(False, "consumed")
            self.assertNotIn(D.REAL_FORMAT_RECORD, L.read_text())
            self.assertTrue(D._record_outcome(L, gen, nonce, "a" * 64, sha, "completed", "200", "c" * 64, "900"))
        with self.subTest("control: real mode on its own pair"):
            L, gen = pair_with(True, "consumed")
            self.assertTrue(D._record_outcome(L, gen, nonce, "a" * 64, sha, "completed", "200", "c" * 64, "900",
                                              real=True))

    def test_a_rate_limit_whose_settlement_failed_is_never_repaired(self):
        # GPT round 25 on #187, F2: the one repairable rejection (429) is withheld its repair too when the spend ledger
        # could not settle it; it stays "rejected" (released), the child exits REJECTED_FINAL, nothing is sent again
        self.fresh()
        opener = self._http(429, RATE_LIMITED)
        rc, child, dec, D, OR = self.run_one(opener, prepare=lambda D, OR: setattr(OR, "settle", self._raising(
            "settlement failure", lambda: OSError(28, "No space left on device"))))
        self.assertFired("settlement failure")
        self.assertEqual((child, len(opener.calls)), (D.REJECTED_FINAL, 1), self.out)
        self.assertNotEqual(rc, 0, self.out)
        self.assertEqual([(x[4], x[5], x[9]) for x in self.outcomes()], [("rejected", "429", "-")])

    def test_the_parent_records_only_after_the_childs_completion_signal(self):
        # #185 (GPT on 31ce96a, F2), real mode too: the child writes its record, flushes it with its directory, then
        # its completion signal (response-evidence.json, the record's sha256); without that signal the parent records
        # no outcome and the task stays blocked
        self.fresh()
        rec = Recorder(payload=reply())
        rc, child, dec, D, OR = self.run_one(rec)
        self.assertEqual((rc, child), (0, 0), self.out)
        priv = sorted((self.dir / "state").glob("dispatch-*"))[-1]
        signal = json.loads((priv / D.EVIDENCE_FILE).read_text())
        auth_bytes = (priv / "auth.json").read_bytes()  # the signal names its authorization (#185 on 8a8320f, F1)
        self.assertEqual(signal, {"response-sha256": hashlib.sha256((priv / "response.json").read_bytes()).hexdigest(),
                                  "nonce": json.loads(auth_bytes)["nonce"],
                                  "authorization-sha256": hashlib.sha256(auth_bytes).hexdigest()})
        self.fresh()
        rec = Recorder(payload=reply())

        def no_signal(D, OR):
            real = D._write_private

            def write(path, data):
                if Path(path).name == D.EVIDENCE_FILE:
                    self.fire("no signal")
                    raise OSError(28, "No space left on device")
                return real(path, data)
            D._write_private = write
        rc, child, dec, D, OR = self.run_one(rec, prepare=no_signal)
        self.assertFired("no signal")
        self.assertEqual((child, len(rec.calls)), (D.SEND_UNRESOLVED, 1), self.out)
        self.assertNotEqual(rc, 0, self.out)
        self.assertEqual(self.outcomes(), [])
        self.assertIn("outcome is unknown", self.out)
        self.assertNotIn("Apply with:", self.out)  # never a success without the outcome record

    def test_the_request_id_is_kept_only_when_it_is_a_short_plain_token(self):
        for rid, want in (("gen-1712345678-AbCdEf", "gen-1712345678-AbCdEf"), ("gen with space", "-"),
                          ("x" * 129, "-"), ("", "-")):
            with self.subTest(rid=rid):
                self.fresh()
                rc, child, dec, D, OR = self.run_one(Recorder(payload=dict(reply(), id=rid)))
                self.assertEqual(rc, 0, self.out)
                self.assertEqual(self.outcomes()[0][8], want)

    def fresh(self):
        self.__dict__.pop("fired", None)  # each case proves its own fault fired
        shutil.rmtree(self.dir / "state", ignore_errors=True)
        for f in (self.used, self.used.with_name(self.used.name + ".auth")):
            f.unlink(missing_ok=True)
        self.use_state_root(self.dir / f"root-{time.monotonic_ns()}")


class Coord27_RealGapsOfBd4bff0(Base):
    """GPT round 12 on #185 at bd4bff0 (F1, F2, F7, F3), checked in #187's real mode (the coordinator): a message
    carrying an error or a non-assistant role, a reply with NaN or a duplicate member, a reply with conflicting
    framing, and the spend ledger's names made durable."""

    OK_USAGE = Coord26_RealOutcomes.OK_USAGE
    _raw200 = Coord26_RealOutcomes._raw200
    outcomes = Coord26_RealOutcomes.outcomes
    run_one = Coord26_RealOutcomes.run_one
    fresh = Coord26_RealOutcomes.fresh

    def _doc(self, **choice_over):
        choice = {"message": {"role": "assistant", "content": "x"}, "finish_reason": "stop", **choice_over}
        return {"id": "gen-1", "model": MODEL, "provider": "xAI", "usage": dict(self.OK_USAGE), "choices": [choice]}

    def blocked(self, rec, witness):
        rc, child, dec, D, OR = self.run_one(rec)
        # what the fake provider actually emitted: a witness a valid reply cannot give
        self.assertTrue(witness(rec.emitted), f"the fake did not emit the fault: {rec.emitted!r}"[:400])
        self.assertEqual(child, D.SEND_UNRESOLVED, self.out)
        self.assertNotEqual(rc, 0, self.out)
        self.assertEqual(self.outcomes(), [])
        self.assertIn("outcome is unknown", self.out)
        self.assertGreaterEqual(OR.spent_micro(self.spend), 12300, "billed below the readable usage")

    def test_f1_a_message_with_an_error_or_another_role_blocks(self):
        for name, message in (("error in the message", {"role": "assistant", "content": "x", "error": {"code": 500}}),
                              ("role user", {"role": "user", "content": "x"}),
                              ("role system", {"role": "system", "content": "x"})):
            with self.subTest(name):
                self.fresh()
                self.blocked(Recorder(payload=self._doc(message=message)),
                             lambda e, m=message: e[-1][:2] == ("reply", 200) and json.dumps(m).encode() in e[-1][2])
        self.fresh()  # control: the assistant's message, and one without a role (OpenRouter always names it)
        rc, child, _, _, _ = self.run_one(Recorder(payload=self._doc()))
        self.assertEqual((rc, child), (0, 0), self.out)

    def test_f2_nan_or_a_duplicate_member_in_the_reply_blocks(self):
        good = json.dumps(self._doc()).encode()
        for name, raw in (
                ("NaN", good.replace(b'"cost": 0.0123', b'"cost": NaN')),
                ("Infinity", good.replace(b'"reasoning_tokens": 400', b'"reasoning_tokens": Infinity')),
                ("duplicate finish_reason (null hidden)", good.replace(b'"finish_reason": "stop"',
                                                                       b'"finish_reason": null, "finish_reason": "stop"')),
                ("duplicate model", good.replace(b'"provider": "xAI"', b'"provider": "xAI", "model": "other"'))):
            with self.subTest(name):
                self.assertNotEqual(raw, good)
                self.fresh()
                self.blocked(self._raw200([raw]), lambda e, r=raw: ("bytes", r) in e)
        self.fresh()  # control: the same bytes without the defect
        rc, child, _, _, _ = self.run_one(self._raw200([good]))
        self.assertEqual((rc, child), (0, 0), self.out)

    def test_f7_conflicting_framing_blocks(self):
        good = json.dumps(self._doc()).encode()
        n = str(len(good))
        for name, headers in (("two Content-Length values", (("Content-Length", n), ("Content-Length", "1")),),
                              ("Content-Length and Transfer-Encoding", (("Content-Length", n),
                                                                        ("Transfer-Encoding", "chunked")))):
            with self.subTest(name):
                self.fresh()
                self.blocked(self._raw200([good], headers=headers),
                             lambda e, h=headers: ("headers", [tuple(x) for x in h]) in e)
        for name, headers in (("one Content-Length", (("Content-Length", n),)),
                              ("the same Content-Length twice", (("Content-Length", n), ("Content-Length", n)))):
            with self.subTest(name):
                self.fresh()
                rc, child, _, _, _ = self.run_one(self._raw200([good], headers=headers))
                self.assertEqual((rc, child), (0, 0), self.out)

    def test_f3_the_spend_ledger_and_its_head_are_named_durably(self):
        # a ledger line and its head are flushed, but their names in the directory were not: a lost machine could lose
        # a reservation for a paid call. The directory is flushed after the head's replace, every append
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        events, real_fsync, real_replace = [], os.fsync, os.replace

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                events.append(("dir", os.path.realpath(f"/proc/self/fd/{fd}")))
            return real_fsync(fd)

        def replace(a, b, **k):
            events.append(("replace", str(b)))
            return real_replace(a, b, **k)
        with mock.patch.object(OR.os, "fsync", fsync), mock.patch.object(OR.os, "replace", replace):
            OR.reserve(self.spend, 1000, 4.5, {"kind": "t", "label": "t"})
        head = str(OR._head_path(self.spend))
        i = events.index(("replace", head))
        self.assertIn(("dir", os.path.realpath(self.spend.parent)), events[i:], events)


class Coord28_RealCompletionPointOfEe48513(Base):
    """#185 at ee48513 (GPT on bd4bff0, F4 and F6), aligned in #187's real mode (the coordinator): the child's exit and
    the parent's outcome record follow one completion point, the signalled record, decoded strictly; and an outcome
    whose flush failed is reported as what the ledger now holds, read again, never as unknown when it is committed."""

    fire, assertFired = _fire, _assert_fired
    OK_USAGE = Coord26_RealOutcomes.OK_USAGE
    outcomes = Coord26_RealOutcomes.outcomes
    run_one = Coord26_RealOutcomes.run_one
    fresh = Coord26_RealOutcomes.fresh

    def _good(self):
        return Recorder(payload={"id": "gen-1", "model": MODEL, "provider": "xAI", "usage": dict(self.OK_USAGE),
                                 "choices": [{"message": {"role": "assistant", "content": "x"},
                                              "finish_reason": "stop"}]})

    def test_f4_a_failed_flush_after_the_signal_does_not_undo_it(self):
        # the signal was written and matches; only the final directory flush failed. The parent records the outcome,
        # so the child's exit must say the same (it said "unresolved" and the supervisor could repair a released task)
        def prepare(D, OR):
            real = D._sync_dir

            def sync(d):
                if (Path(d) / D.EVIDENCE_FILE).exists():
                    self.fire("final flush")
                    raise OSError(5, "flush failed")
                return real(d)
            D._sync_dir = sync
            real_child = D.send_child

            def child(argv):
                in_child.append(True)
                try:
                    return real_child(argv)
                finally:
                    in_child.clear()
            D.send_child = child
        # the witness: the child's own directory flushes of the hand-off directory, counted at os.fsync (the record's,
        # then the signal's): a fault-free child makes two, this one only the first
        in_child, flushed, real_fsync = [], [], os.fsync

        def fsync(fd):
            if in_child and stat.S_ISDIR(os.fstat(fd).st_mode):
                flushed.append(os.path.realpath(f"/proc/self/fd/{fd}"))
            return real_fsync(fd)
        with mock.patch.object(os, "fsync", fsync):
            rc, child, _, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("final flush")
        priv = os.path.realpath(next((self.dir / "state").rglob(D.EVIDENCE_FILE)).parent)
        self.assertEqual(flushed.count(priv), 1, "the signal's directory flush was not the one that failed")
        self.assertEqual([o[4] for o in self.outcomes()], ["completed"], self.out)
        self.assertEqual(child, 0, self.out)

    def _signal(self, make):
        def prepare(D, OR):
            real = D._write_private

            def write(path, data):
                if Path(path).name == D.EVIDENCE_FILE:
                    done = real(path, make(Path(path).parent, data))
                    self.fire("signal")  # after the altered signal is on disk
                    return done
                return real(path, data)
            D._write_private = write
        return self.run_one(self._good(), prepare=prepare)

    def test_f4_a_torn_or_ambiguous_signal_is_no_completion_point_for_either(self):
        def torn(priv, data):
            return data[:len(data) // 2]

        def duplicated(priv, data):  # the first member is wrong; Python's decoder keeps the last, which matches
            return b'{"response-sha256": "' + b"0" * 64 + b'", ' + data[1:]
        for name, make in (("torn", torn), ("a member named twice", duplicated)):
            with self.subTest(name):
                self.fresh()
                rc, child, _, D, _ = self._signal(make)
                self.assertFired("signal")
                self.assertEqual(child, D.SEND_UNRESOLVED, self.out)
                self.assertNotEqual(rc, 0, self.out)
                self.assertEqual(self.outcomes(), [], self.out)
                self.assertIn("outcome is unknown", self.out)

    def test_f6_a_committed_outcome_whose_flush_failed_is_reported_as_recorded(self):
        def prepare(D, OR):
            real = D._record_outcome

            def record(*a, **k):
                done = real(*a, **k)
                if a[5] != "closed":
                    self.fire("outcome flush")
                    raise OSError(5, "flush failed")
                return done
            D._record_outcome = record
        rc, child, dec, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("outcome flush")
        self.assertEqual([o[4] for o in self.outcomes()], ["completed"])
        self.assertNotEqual(rc, 0, self.out)
        self.assertNotIn("outcome is unknown", self.out)
        self.assertIn("ledger now records it as completed", self.out)
        # #185 at 2a5f51f (GPT on ee48513, F2): the ledger's own job checks, never "admitted again" as such
        self.assertNotIn("admitted again", self.out)
        self.assertIn(f"task {dec['task-id']} passes the ledger's job checks for a fresh decision", self.out)
        # the diagnostic names the record, not a reply defect it does not have
        self.assertIn("the reply is verified, but its outcome is not durably recorded", self.out)
        self.assertNotIn("no message object", self.out)
        self.assertFalse(list((self.dir / "state").rglob("reply.txt")), "published without a durable outcome")

    def _flush_fails(self, D):
        real = D._record_outcome

        def record(*a, **k):
            done = real(*a, **k)
            if a[5] != "closed":
                self.fire("outcome flush")
                raise OSError(5, "flush failed")
            return done
        D._record_outcome = record

    def test_f2_a_committed_outcome_reports_the_ledgers_job_verdict(self):
        # GPT on ee48513, F2, in real mode: a committed outcome does not by itself admit the task (the repair
        # allowance may be spent); the report says what the ledger's job checks say, from the same snapshot
        def prepare(D, OR):
            self._flush_fails(D)
            real = D._job_problem

            def job_problem(pair, task, ledger):  # spent once this dispatch's outcome is in the ledger
                if any(o.task == task and o.cls != "closed" for o in pair.outcomes.values()):
                    self.fire("allowance spent")
                    return f"task {task} has used its repair allowance"
                return real(pair, task, ledger)
            D._job_problem = job_problem
        rc, child, dec, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("outcome flush", "allowance spent")
        self.assertNotEqual(rc, 0, self.out)
        self.assertIn("ledger now records it as completed", self.out)
        self.assertIn(f"task {dec['task-id']} is not admitted again: task {dec['task-id']} has used its repair "
                      "allowance", self.out)
        self.assertNotIn("passes the ledger's job checks", self.out)

    def test_f2_an_unreadable_pair_after_the_failure_is_not_known(self):
        def prepare(D, OR):
            self._flush_fails(D)
            def unreadable(*a, **k):
                self.fire("unreadable pair")

            D._ledger_state = unreadable
        rc, child, dec, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("outcome flush", "unreadable pair")
        self.assertNotEqual(rc, 0, self.out)
        self.assertIn(f"whether task {dec['task-id']} is resolved is not known", self.out)
        self.assertNotIn("admitted again", self.out)
        self.assertFalse(list((self.dir / "state").rglob("reply.txt")), "published without a durable outcome")

    def test_f6_an_outcome_never_written_stays_unknown(self):
        def prepare(D, OR):
            real = D._record_outcome

            def record(*a, **k):
                if a[5] != "closed":
                    self.fire("no space")
                    raise OSError(28, "no space")
                return real(*a, **k)
            D._record_outcome = record
        rc, child, _, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("no space")
        self.assertEqual(self.outcomes(), [])
        self.assertNotEqual(rc, 0, self.out)
        self.assertIn("outcome is unknown", self.out)
        self.assertIn("could not be recorded", self.out)

    def test_round14_a_malformed_nonce_after_a_paid_send_is_reported_not_raised(self):
        # GPT round 14 on #185 at 2a5f51f, F2, in real mode: auth.json changed after the child sent (a nonce that is a
        # list, an object, a number), so the parent's closure and outcome code gets a non-string; never a traceback
        # after a paid call: the outcome is reported as unknown and the task stays blocked
        for name, bad in (("a list", ["0" * 32]), ("an object", {"n": 1}), ("a number", 7)):
            with self.subTest(name):
                self.fresh()

                def prepare(D, OR, bad=bad):
                    real = D.send_child

                    def child(argv):
                        rc = real(argv)
                        a = Path(argv[1])
                        doc = json.loads(a.read_text())
                        doc["nonce"] = bad
                        a.write_text(json.dumps(doc))
                        self.fire("nonce changed")
                        return rc
                    D.send_child = child
                try:
                    rc, child, dec, D, _ = self.run_one(self._good(), prepare=prepare)
                except Exception as exc:  # noqa: BLE001 - the claim is that nothing escapes
                    self.fail(f"{type(exc).__name__} escaped the parent: {exc}")
                self.assertFired("nonce changed")
                self.assertEqual(child, 0, self.out)
                self.assertNotEqual(rc, 0, self.out)
                self.assertNotIn("Traceback", self.out)
                self.assertEqual(self.outcomes(), [], self.out)
                self.assertIn(dec["task-id"], self.out)
                self.assertFalse(list((self.dir / "state").rglob("reply.txt")), "published without an outcome")

    def test_one_strict_decoder_in_each_module_agree(self):
        # dispatch.py's _strict_json (#185) and openrouter.py's strict_loads (#187) are one rule in two modules (the
        # mock path loads no openrouter.py): they accept and refuse the same documents
        D, OR = load("dispatch.py"), load("openrouter.py")
        for doc in ('{"a": 1}', '[1, 2.5, "x", null]', '{"a": NaN}', '{"a": Infinity}', '[-Infinity]',
                    '{"a": 1, "a": 1}', '{"x": {"b": 1, "b": 2}}', '{"a": 1', '1e400'):
            with self.subTest(doc):
                got = []
                for f in (D._strict_json, OR.strict_loads):
                    try:
                        got.append(("ok", f(doc)))
                    except ValueError:
                        got.append(("refused", None))
                self.assertEqual(got[0], got[1])


class Coord29_RecheckAndSpendLockOf2a5f51f(Base):
    """GPT round 14 on #185 at 2a5f51f, checked in #187's real mode (the coordinator): a malformed auth.json read by
    the real recheck is a refusal before any request; and the spend ledger's lock file is opened without blocking and
    checked (a regular file, this user's own, not writable by group or others) before it is locked, and after the lock
    the path must still name it, as #185's replay-ledger locks are."""

    fire, assertFired = _fire, _assert_fired
    OK_USAGE = Coord26_RealOutcomes.OK_USAGE
    outcomes = Coord26_RealOutcomes.outcomes
    run_one = Coord26_RealOutcomes.run_one
    fresh = Coord26_RealOutcomes.fresh
    _good = Coord28_RealCompletionPointOfEe48513._good

    def test_a_malformed_authorization_at_the_recheck_is_refused_before_sending(self):
        # the recheck reads the lifetime of the authorization the child consumed (child_verify's identity, never a new
        # read of auth.json: #185's F1 on e7a606e); a malformed or missing one is a refusal before any request
        for name, field, bad in (("created-at a word", "created_at", "soon"), ("ttl-s a list", "ttl_s", [1]),
                                 ("created-at missing", "created_at", None)):
            with self.subTest(name):
                self.fresh()

                def prepare(D, OR, field=field, bad=bad):
                    real = D.child_verify

                    def verify(auth_path):
                        out = real(auth_path)
                        setattr(out[-1], field, bad)
                        self.fire("lifetime")
                        return out
                    D.child_verify = verify
                rec = self._good()
                rc, child, dec, D, _ = self.run_one(rec, prepare=prepare)
                self.assertFired("lifetime")
                self.assertEqual(rec.calls, [], self.out)
                self.assertNotEqual(rc, 0, self.out)
                self.assertIn("recheck before sending failed", self.out)
                self.assertNotIn("Traceback", self.out)

    def _reserve_in(self, OR, seconds=5.0):
        """reserve() in a thread: (exception or None, finished within seconds)."""
        box = {}

        def run():
            try:
                OR.reserve(self.spend, 1000, 4.5, {"kind": "t", "label": "t"})
                box["exc"] = None
            except BaseException as exc:  # noqa: BLE001 - reported to the test
                box["exc"] = exc
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(seconds)
        return box.get("exc"), not t.is_alive()

    def _or(self):
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        OR.ensure_parent(self.spend)
        return OR, self.spend.with_name(self.spend.name + ".lock")

    def test_a_fifo_a_link_or_a_shared_file_at_the_lock_is_refused_promptly(self):
        def fifo(lock):
            os.mkfifo(lock, 0o600)

        def link(lock):
            target = lock.with_name("elsewhere")
            target.write_bytes(b"")
            os.chmod(target, 0o600)
            os.symlink(target, lock)

        def writable(lock):
            lock.write_bytes(b"")
            os.chmod(lock, 0o666)

        def directory(lock):
            lock.mkdir(mode=0o700)
        for name, make in (("a FIFO", fifo), ("a symlink", link), ("group- and other-writable", writable),
                           ("a directory", directory)):
            with self.subTest(name):
                self.use_state_root(self.dir / f"root-{time.monotonic_ns()}")
                OR, lock = self._or()
                make(lock)
                exc, done = self._reserve_in(OR)
                self.assertTrue(done, "reserve() blocked at the lock")
                self.assertIsInstance(exc, OR.LedgerError, repr(exc))
                self.assertIn("lock", str(exc))
                self.assertFalse(self.spend.exists() and self.spend.read_bytes(), "reserved behind a refused lock")

    def test_a_lock_file_replaced_before_the_flock_is_locked_again_by_its_name(self):
        OR, lock = self._or()
        real_open, opened = os.open, []

        def open_(path, flags, *a, **k):
            fd = real_open(path, flags, *a, **k)
            if str(path) == str(lock):
                opened.append(os.fstat(fd).st_ino)
                if len(opened) == 1:  # another process rotates the lock file between this open and the flock
                    tmp = lock.with_name("rotated")
                    tmp.write_bytes(b"")
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, lock)
            return fd
        with mock.patch.object(OR.os, "open", open_):
            exc, done = self._reserve_in(OR)
        self.assertTrue(done)
        self.assertIsNone(exc)
        self.assertGreaterEqual(len(opened), 2, "the replaced lock file was kept")
        self.assertEqual(opened[-1], os.stat(lock).st_ino)

    def test_a_private_lock_file_still_works(self):
        OR, lock = self._or()
        exc, done = self._reserve_in(OR)
        self.assertTrue(done)
        self.assertIsNone(exc)
        st = os.stat(lock, follow_symlinks=False)
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode) & 0o077, 0)


class Coord30_ConsumedIdentityOfE7a606e(Base):
    """GPT round 15 on #185 at e7a606e (P1, P2), checked in #187's real mode (the coordinator): after the child consumed
    its authorization, nothing it does reads auth.json again. A file swapped in after the consumption (another nonce,
    another lifetime) neither moves the closure onto another authorization nor changes the recheck."""

    fire, assertFired = _fire, _assert_fired
    OK_USAGE = Coord26_RealOutcomes.OK_USAGE
    outcomes = Coord26_RealOutcomes.outcomes
    run_one = Coord26_RealOutcomes.run_one
    fresh = Coord26_RealOutcomes.fresh
    _good = Coord28_RealCompletionPointOfEe48513._good

    def _swap_after_consumption(self, change, also=None):
        seen = {}

        def prepare(D, OR):
            real = D.child_verify

            def verify(auth_path):
                out = real(auth_path)
                doc = json.loads(Path(auth_path).read_text())
                seen["nonce"] = doc["nonce"]
                change(doc)
                Path(auth_path).write_text(json.dumps(doc))
                self.fire("swap")
                return out
            D.child_verify = verify
            if also:
                also(D, OR)
        return seen, prepare

    def test_p1_a_refusal_after_consumption_closes_the_consumed_authorization(self):
        # a budget refusal in chat() (nothing sent): the child closes the authorization it consumed, never the one a
        # file swapped in afterwards names
        def other(doc):
            doc["nonce"] = "f" * 32

        def refuse(D, OR):
            def chat(*a, **k):
                self.fire("budget refusal")
                raise OR.BudgetError("over the allowance (test)")
            OR.chat = chat
        seen, prepare = self._swap_after_consumption(other, refuse)
        rc, child, dec, D, _ = self.run_one(self._good(), prepare=prepare)
        self.assertFired("swap", "budget refusal")
        # the witness: the file on disk names the other nonce, which no fault-free dispatch writes
        self.assertEqual(json.loads(next((self.dir / "state").rglob("auth.json")).read_text())["nonce"], "f" * 32)
        self.assertEqual(child, D.CLOSED_BEFORE_SEND, self.out)
        self.assertEqual([(o[1], o[4]) for o in self.outcomes()], [(seen["nonce"], "closed")], self.out)

    def test_p1_the_recheck_uses_the_consumed_authorizations_lifetime(self):
        # the recheck's lifetime is the consumed authorization's: a file swapped in with another age is not read
        def aged(doc):
            doc["created-at"] = 0

        rec = self._good()
        seen, prepare = self._swap_after_consumption(aged)
        rc, child, dec, D, _ = self.run_one(rec, prepare=prepare)
        self.assertFired("swap")
        self.assertEqual(len(rec.calls), 1, self.out)  # the recheck passed on the consumed lifetime: the send went out
        self.assertEqual(child, 0, self.out)
        # the parent then finds auth.json changed since issuance: #185's read-only report (GPT on 8a8320f, F2), nothing
        # written from the changed file, never a success
        self.assertNotEqual(rc, 0, self.out)
        self.assertIn("could not be read as issued", self.out)
        self.assertEqual(self.outcomes(), [], self.out)

    def test_p2_a_swapped_file_nested_past_the_decoder_is_no_traceback(self):
        # auth.json replaced by an array nested past the decoder's limit, after the consumption
        def refuse(D, OR):
            def chat(*a, **k):
                self.fire("budget refusal")
                raise OR.BudgetError("over the allowance (test)")
            OR.chat = chat
            real = D.child_verify

            def verify(auth_path):
                out = real(auth_path)
                Path(auth_path).write_text("[" * 100000 + "]" * 100000)
                self.fire("nested")
                return out
            D.child_verify = verify
        try:
            rc, child, dec, D, _ = self.run_one(self._good(), prepare=refuse)
        except RecursionError as exc:
            self.fail(f"RecursionError escaped: {exc}")
        self.assertFired("nested", "budget refusal")
        # the witness: auth.json on disk is the nested array, which no fault-free dispatch writes
        self.assertTrue(next((self.dir / "state").rglob("auth.json")).read_text().startswith("[" * 1000))
        self.assertIn(child, (D.CLOSED_BEFORE_SEND,), self.out)
        self.assertEqual([o[4] for o in self.outcomes()], ["closed"], self.out)


class Coord31_EvidenceBoundOf8a8320f(Base):
    """GPT round 16 on #185 at 8a8320f (P1), checked in #187's real mode (the coordinator): a genuine real-mode record
    and its completion signal from another dispatch, misfiled into this dispatch's directory, are no evidence for this
    dispatch: the signal names the authorization it was produced under."""

    fire, assertFired = _fire, _assert_fired
    OK_USAGE = Coord26_RealOutcomes.OK_USAGE
    outcomes = Coord26_RealOutcomes.outcomes
    run_one = Coord26_RealOutcomes.run_one
    fresh = Coord26_RealOutcomes.fresh
    _good = Coord28_RealCompletionPointOfEe48513._good

    def test_p1_another_dispatchs_genuine_record_is_not_this_ones(self):
        rc, child, _, D, _ = self.run_one(self._good())  # dispatch B: a genuine, completed real record
        self.assertEqual((rc, child), (0, 0), self.out)
        ev = next((self.dir / "state").rglob(D.EVIDENCE_FILE))
        theirs = {n: (ev.parent / n).read_bytes() for n in ("response.json", D.EVIDENCE_FILE)}
        self.fresh()

        def prepare(D, OR):
            def child(argv):  # dispatch A's child consumes, sends nothing, and B's files land in A's directory
                auth_path = Path(argv[1])
                *_, why, consumed = D.child_verify(auth_path)
                assert why is None and consumed is not None, why
                for n, data in theirs.items():
                    D._write_private(auth_path.parent / n, data)
                self.fire("misfiled")
                return 0
            D.send_child = child
        rec = self._good()
        rc, child, dec, D, _ = self.run_one(rec, prepare=prepare)
        self.assertFired("misfiled")
        # the witness: this dispatch's directory holds B's exact record and signal, which A never produced (A sent
        # nothing)
        priv = next((self.dir / "state").rglob("auth.json")).parent
        self.assertEqual({n: (priv / n).read_bytes() if (priv / n).is_file() else None for n in theirs}, theirs)
        self.assertEqual(rec.calls, [])
        self.assertNotEqual(rc, 0, self.out)
        self.assertEqual(self.outcomes(), [], "another dispatch's record was recorded as this one's outcome")
        self.assertIn("outcome is unknown", self.out)
        self.assertFalse(list((self.dir / "state").rglob("reply.txt")), "published another dispatch's reply")


class BT29_BreakTestOf60e2917(Base):
    """The break test of 60e2917 on #187: a mode refusal said "nothing reserved" beside a reservation (F1); a real dispatch on a mock
    pair reached the network for live prices before it refused (R2); the torn-line refusal did not say how to start
    afresh (R4)."""

    fresh = Coord26_RealOutcomes.fresh  # its helper only: subclassing it would run its tests twice

    def test_r2_a_real_dispatch_on_a_mock_pair_refuses_before_any_network_call(self):
        # a mock pair at real mode's fixed path: the mode is read before the live price fetch, so the refusal makes
        # no request of any kind (prices included) and leaves the pair byte-identical
        self.fresh()
        self.used.parent.mkdir(parents=True, exist_ok=True)
        load("dispatch.py")._reserve(self.used, "a" * 64, "mock-task")
        auth = self.used.with_name(self.used.name + ".auth")
        before = (self.used.read_bytes(), auth.read_bytes())
        fetched = []
        bp, pp, dp, dec = self.decided()
        snapshot = json.loads(pp.read_text())["prices"]
        rec = Recorder(payload=reply())
        rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec,
                                    live=lambda ids: fetched.append(ids) or {**snapshot, "fetched-at": now_iso()})
        self.assertEqual((rc, rec.calls), (D.REFUSED, []), self.out)
        self.assertEqual(fetched, [], "the live prices were fetched before the mode refusal")
        self.assertIn("start a fresh ledger pair for real mode", self.out.lower())
        self.assertEqual((self.used.read_bytes(), auth.read_bytes()), before)
        # the control: a fresh pair's dispatch fetches the live prices once and sends
        self.fresh()
        fetched.clear()
        bp, pp, dp, dec = self.decided()
        snapshot = json.loads(pp.read_text())["prices"]
        rec = Recorder(payload=reply())
        rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec,
                                    live=lambda ids: fetched.append(ids) or {**snapshot, "fetched-at": now_iso()})
        self.assertEqual((rc, len(rec.calls), len(fetched)), (0, 1, 1), self.out)

    def test_f1_a_mode_refusal_says_what_the_pair_holds(self):
        # the refused writer appends nothing; the pair's own reservations are named, never "nothing reserved"
        D = load("dispatch.py")
        for real in (True, False):
            with self.subTest(pair="real" if real else "mock"):
                L = self.dir / f"f1-{real}" / "ledger.txt"
                L.parent.mkdir()
                gen = D._reserve(L, "a" * 64, "task-a", real=True) if real else D._reserve(L, "a" * 64, "task-a")
                writers = [lambda: D._reserve(L, "b" * 64, "task-b", real=not real),
                           lambda: D._record_issued(L, gen, "1" * 32, "a" * 64, "2" * 64, real=not real)]
                for write in writers:
                    with self.assertRaises(OSError) as cm:
                        write()
                    msg = str(cm.exception)
                    self.assertNotIn("nothing reserved", msg)
                    # scoped to the observation (GPT round 30, P3 2): another writer may append after the locks go
                    self.assertIn("at the mode check, the pair held 1 reservation; this writer appended nothing", msg)
                    self.assertNotIn("unchanged", msg)
                # the generation records alone: nothing is reserved, and the message says so
                M = self.dir / f"f1-empty-{real}" / "ledger.txt"
                M.parent.mkdir()
                g = "5" * 32
                for f, b in ((M, f"generation {g}\n" + ("" if real else "format real-2\n")),
                             (M.with_name(M.name + ".auth"), f"generation {g}\n")):
                    f.write_text(b)
                    f.chmod(0o600)
                if real:  # real mode marks a generation-only pair: no refusal to read
                    continue
                with self.assertRaises(OSError) as cm:
                    D._reserve(M, "b" * 64, "task-b")
                self.assertIn("at the mode check, the pair held no reservation; this writer appended nothing",
                              str(cm.exception))

    def test_r4_a_torn_line_refusal_gives_the_fresh_pair_steps(self):
        # the interrupted write left "format r": every dispatch on the pair is refused, and the refusal says how to
        # start afresh, as the mode refusal does
        self.fresh()
        self.used.parent.mkdir(parents=True, exist_ok=True)
        g = "4" * 32
        for f, b in ((self.used, f"generation {g}\nformat r"), (self.used.with_name(self.used.name + ".auth"),
                                                                f"generation {g}\n")):
            f.write_text(b)
            f.chmod(0o600)
        bp, pp, dp, dec = self.decided()
        rec = Recorder(payload=reply())
        rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec)
        self.assertEqual((rc, rec.calls), (D.REFUSED, []), self.out)
        self.assertIn("ends without a newline (an interrupted write?)", self.out)
        self.assertIn("stop every dispatcher using this one, move both files aside together", self.out)
        self.assertIn("keep them as the record of its dispatches", self.out)
        self.assertIn("hosts/grok/README.md", self.out)

class BT30_BreakTestOf2f5da00(Base):
    """The break test of 2f5da00 on #187 (and GPT round 30's P3s): the real preflight refused a pair moved aside
    between its existence check and its open with a read-only report's wording (H1); a half pair holding records
    reached the live price fetch before _reserve refused it (H2); a refusal after the live price fetch said "No
    request sent" (GPT round 30, P3 1); and the claims GPT round 30 found without a direct test."""

    fresh = Coord26_RealOutcomes.fresh  # its helper only: subclassing it would run its tests twice

    def test_h1_a_pair_moved_aside_during_the_preflight_is_left_to_the_reservation(self):
        # both files exist when the preflight looks; an operator moves them aside before it opens them. The preflight
        # decides nothing then (None); _reserve decides under its own locks, as it would have without the preflight
        D = load("dispatch.py")
        for moved in ("both", "auth"):
            with self.subTest(moved=moved):
                L = self.dir / f"h1-{moved}" / "ledger.txt"
                L.parent.mkdir()
                D._reserve(L, "a" * 64, "t")  # a mock pair: without the move the preflight refuses it for its mode
                A = L.with_name(L.name + ".auth")
                real_flocked, gone = D._flocked, (L, A) if moved == "both" else (A,)

                def flocked(*paths, **kw):
                    for f in gone:
                        f.rename(f.with_name(f.name + ".aside"))
                    return real_flocked(*paths, **kw)
                D._flocked = flocked
                try:
                    pre = D._pair_mode_preflight(L, real=True)
                finally:
                    D._flocked = real_flocked
                self.assertIsNone(pre)
                self.assertEqual([f.exists() for f in gone], [False] * len(gone), "the files were not moved aside")
                if moved == "both":  # a fresh pair now: _reserve makes it
                    self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))
                else:  # a half pair: _reserve refuses it, as without the preflight
                    with self.assertRaisesRegex(OSError, "not a complete pair"):
                        D._reserve(L, "b" * 64, "task-b", real=True)


    def test_h2_a_half_pair_with_records_is_refused_before_any_network_call(self):
        # one file holds records and its partner is missing: _reserve always refuses it ("not a complete pair"), so the
        # preflight refuses it first, by stat alone, and no request of any kind is made (prices included)
        for half in ("auth", "ledger"):
            with self.subTest(missing=half):
                self.fresh()
                self.used.parent.mkdir(parents=True, exist_ok=True)
                load("dispatch.py")._reserve(self.used, "a" * 64, "t", real=True)
                auth = self.used.with_name(self.used.name + ".auth")
                kept, gone = (self.used, auth) if half == "auth" else (auth, self.used)
                gone.unlink()
                before = kept.read_bytes()
                fetched = []
                bp, pp, dp, dec = self.decided()
                snapshot = json.loads(pp.read_text())["prices"]
                rec = Recorder(payload=reply())
                rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec,
                                            live=lambda ids: fetched.append(ids) or {**snapshot, "fetched-at": now_iso()})
                self.assertEqual((rc, rec.calls), (D.REFUSED, []), self.out)
                self.assertEqual(fetched, [], "the live prices were fetched before the half-pair refusal")
                self.assertIn("are not a complete pair", self.out)
                self.assertIn("No request sent; no process started.", self.out)
                self.assertEqual((kept.read_bytes(), gone.exists()), (before, False))
        # the control: a fresh pair fetches the live prices once and sends
        self.fresh()
        fetched = []
        bp, pp, dp, dec = self.decided()
        snapshot = json.loads(pp.read_text())["prices"]
        rec = Recorder(payload=reply())
        rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec,
                                    live=lambda ids: fetched.append(ids) or {**snapshot, "fetched-at": now_iso()})
        self.assertEqual((rc, len(rec.calls), len(fetched)), (0, 1, 1), self.out)


    def test_p3_1_a_pair_that_becomes_mock_after_the_preflight_says_no_chat_request_was_sent(self):
        # GPT round 30, P3 1: the preflight is a snapshot. A mock dispatcher reserving after it and before the live
        # price fetch gets the fetch through; _reserve then refuses under the locks, before any authorization. The
        # refusal says what holds: no chat request sent (the live prices may have been fetched), never "No request
        # sent". Nothing is issued or consumed and the mock reservation stays
        self.fresh()
        bp, pp, dp, dec = self.decided()
        snapshot = json.loads(pp.read_text())["prices"]
        fetched = []

        def live(ids):
            fetched.append(ids)
            self.used.parent.mkdir(parents=True, exist_ok=True)
            load("dispatch.py")._reserve(self.used, "c" * 64, "mock-task")  # the concurrent mock dispatcher
            return {**snapshot, "fetched-at": now_iso()}
        rec = Recorder(payload=reply())
        rc, _, D, _ = self.dispatch(bp, pp, dp, rec=rec, live=live)
        auth = self.used.with_name(self.used.name + ".auth").read_text()
        self.assertEqual((rc, rec.calls, len(fetched)), (D.REFUSED, [], 1), self.out)
        self.assertIn("was not written by this real mode", self.out)
        self.assertIn("No chat request sent (the live prices may have been fetched); no process started.", self.out)
        self.assertNotIn("No request sent", self.out)
        self.assertEqual((auth.count("issued "), auth.count("consumed ")), (0, 0))
        self.assertEqual(self.used.read_text().count("mock-task"), 1)
        self.assertEqual(list((self.dir / "state").glob("dispatch-*")), [])


    def test_the_preflight_reads_the_pair_shapes_it_leaves_to_the_reservation_without_changing_them(self):
        # GPT round 30's untested claims: on a generation-only unmarked pair, a missing half beside an empty file and an
        # empty pair the preflight decides nothing (None), creates no name and changes no byte, mode or mtime; and
        # _reserve then accepts each, so the preflight refused nothing it would accept
        D = load("dispatch.py")
        g = "6" * 32
        shapes = {"generation only, unmarked": (f"generation {g}\n", f"generation {g}\n"),
                  "an empty ledger, its auth ledger missing": ("", None),
                  "an empty auth ledger, its ledger missing": (None, ""),
                  "an empty pair": ("", "")}

        def tree(d):
            return {p.name: (p.lstat().st_mode, p.lstat().st_mtime_ns, p.read_bytes()) for p in sorted(d.iterdir())}
        for n, (label, (ledger, auth)) in enumerate(shapes.items()):
            for real in (True, False):
                with self.subTest(label, real=real):
                    L = self.dir / f"shape-{n}-{real}" / "ledger.txt"
                    L.parent.mkdir()
                    for f, text in ((L, ledger), (L.with_name(L.name + ".auth"), auth)):
                        if text is not None:
                            f.write_text(text)
                            f.chmod(0o600)
                    before = tree(L.parent)
                    self.assertIsNone(D._pair_mode_preflight(L, real=real))
                    self.assertEqual(tree(L.parent), before, "the preflight created or changed a file")
                    gen = D._reserve(L, "b" * 64, "task-b", real=True) if real else D._reserve(L, "b" * 64, "task-b")
                    self.assertIsNotNone(gen)

    def test_append_line_refuses_a_torn_last_byte_with_the_fresh_pair_steps(self):
        # the direct append branch (GPT round 30: only the strict scan's branch had a test): nothing is joined to the
        # torn line, the file is unchanged, and the refusal gives the fresh-pair steps
        D = load("dispatch.py")
        L = self.dir / "torn" / "ledger.txt"
        L.parent.mkdir()
        torn = b"generation " + b"7" * 32 + b"\nformat r"
        L.write_bytes(torn)
        L.chmod(0o600)
        with self.assertRaises(OSError) as cm, D._flocked(L) as fd:
            D._append_line(L, "x", fd)
        msg = str(cm.exception)
        self.assertIn("ends without a newline (an interrupted write?)", msg)
        self.assertIn("stop every dispatcher using this one, move both files aside together", msg)
        self.assertIn("hosts/grok/README.md", msg)
        self.assertEqual(L.read_bytes(), torn)


class Codex_ReviewOf8a2da9c(Base):
    """Codex's review of 8a2da9c on #187 (P2): the half-pair refusal rested on two lexists() results taken apart. A
    pair another dispatcher created and filled between them was refused as incomplete."""

    def test_a_pair_created_between_the_existence_checks_is_not_refused_as_half(self):
        # Codex's interleaving: no pair when the preflight looks at the ledger; another real dispatcher then creates and
        # fills both files before it looks at the auth ledger. The preflight must not refuse the complete pair, and
        # _reserve then accepts a different task on it
        D = load("dispatch.py")
        L = self.dir / "race" / "ledger.txt"
        L.parent.mkdir()
        real_lexists, state = os.path.lexists, {"armed": True}

        def lexists(p):
            seen = real_lexists(p)
            if state["armed"] and str(p) == str(L):
                state["armed"] = False
                D._reserve(L, "a" * 64, "task-a", real=True)  # the other dispatcher, after this observation
            return seen
        os.path.lexists = lexists
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.path.lexists = real_lexists
        self.assertTrue(L.exists() and "task-a" in L.read_text(),
                        "the other dispatcher's pair was not made between the checks")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))



class BT31_BreakTestOf0c40bf0(Base):
    """The break test of 0c40bf0 on #187: the half-pair refusal rechecked the missing partner but not the file it had
    seen holding records, so a pair moved aside during the check was refused as half, which _reserve then accepts as a
    new pair (H1's class: a pair moved aside during the preflight is left to _reserve)."""

    def test_a_half_pair_whose_held_file_is_moved_aside_during_the_check_is_left_to_the_reservation(self):
        D = load("dispatch.py")
        L = self.dir / "held-gone" / "ledger.txt"
        L.parent.mkdir()
        A = L.with_name(L.name + ".auth")
        D._reserve(L, "a" * 64, "task-a", real=True)
        L.unlink()  # a half pair: the auth ledger holds records, the ledger is missing
        real_lstat, seen = os.lstat, []

        def lstat(p, *a, **k):
            r = real_lstat(p, *a, **k)
            if str(p) == str(A):
                seen.append(1)
                if len(seen) == 2:  # the preflight's size read (the first lstat is inside lexists)
                    A.rename(A.with_name(A.name + ".aside"))
            return r
        os.lstat = lstat
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.lstat = real_lstat
        self.assertFalse(A.exists(), "the held file was not moved aside during the check")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))  # a new pair now



class BT32_BreakTestOf0f1d29b(Base):
    """The break test of 0f1d29b on #187: the half-pair refusal rechecked the held file by name, before the partner. A
    held file swapped for an empty one (H2), or moved aside while the partner was rechecked (H1), was refused as half,
    which _reserve then accepts as a new pair. The held file is now rechecked last, by identity and size."""

    def half_pair(self, name):
        D = load("dispatch.py")
        L = self.dir / name / "ledger.txt"
        L.parent.mkdir()
        A = L.with_name(L.name + ".auth")
        D._reserve(L, "a" * 64, "task-a", real=True)
        L.unlink()  # the auth ledger holds records, the ledger is missing
        return D, L, A

    def test_h2_a_held_file_swapped_for_an_empty_one_is_left_to_the_reservation(self):
        D, L, A = self.half_pair("swapped")
        real_lstat, seen = os.lstat, []

        def lstat(p, *a, **k):
            r = real_lstat(p, *a, **k)
            if str(p) == str(A):
                seen.append(1)
                if len(seen) == 2:  # right after the preflight's size read (the first lstat is inside lexists)
                    A.rename(A.with_name(A.name + ".aside"))
                    A.write_bytes(b"")
                    A.chmod(0o600)
            return r
        os.lstat = lstat
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.lstat = real_lstat
        self.assertTrue(A.exists() and A.read_bytes() == b"", "the held file was not swapped for an empty one")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))  # one empty file: a new pair

    def test_h1_a_held_file_moved_aside_while_the_partner_is_rechecked_is_left_to_the_reservation(self):
        D, L, A = self.half_pair("moved-late")
        real_lexists, seen = os.path.lexists, []

        def lexists(p):
            r = real_lexists(p)
            if str(p) == str(L):
                seen.append(1)
                if len(seen) == 2:  # the partner's recheck: the held file goes while it runs
                    A.rename(A.with_name(A.name + ".aside"))
            return r
        os.path.lexists = lexists
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.path.lexists = real_lexists
        self.assertFalse(A.exists(), "the held file was not moved aside during the partner's recheck")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))  # both gone: a new pair



class BT33_BreakTestOf_db90366(Base):
    """The break test of db90366 on #187: the held file's last recheck compares identity and size, and each condition
    had no test of its own (a test swapped in a new empty file, which fails both)."""

    def test_a_held_file_truncated_in_place_is_left_to_the_reservation(self):
        # the size condition alone: same inode, now empty. An empty file beside a missing one is a new pair to _reserve
        D = load("dispatch.py")
        L = self.dir / "truncated" / "ledger.txt"
        L.parent.mkdir()
        A = L.with_name(L.name + ".auth")
        D._reserve(L, "a" * 64, "task-a", real=True)
        L.unlink()  # the auth ledger holds records, the ledger is missing
        ino = os.lstat(A).st_ino
        real_lstat, seen = os.lstat, []

        def lstat(p, *a, **k):
            r = real_lstat(p, *a, **k)
            if str(p) == str(A):
                seen.append(1)
                if len(seen) == 2:  # right after the preflight's size read (the first lstat is inside lexists)
                    os.truncate(A, 0)
            return r
        os.lstat = lstat
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.lstat = real_lstat
        self.assertEqual((real_lstat(A).st_ino, real_lstat(A).st_size), (ino, 0), "the held file was not truncated")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))

    def test_a_held_file_replaced_by_a_new_pair_after_the_partner_check_is_left_to_the_reservation(self):
        # the identity condition alone: the held ledger is moved aside and another dispatcher makes a whole new pair
        # after the partner's recheck. The ledger is then a different, non-empty file, and _reserve accepts the pair
        D = load("dispatch.py")
        L = self.dir / "replaced" / "ledger.txt"
        L.parent.mkdir()
        A = L.with_name(L.name + ".auth")
        D._reserve(L, "a" * 64, "task-a", real=True)
        A.unlink()  # the ledger holds records, the auth ledger is missing
        real_lexists, seen = os.path.lexists, []

        def lexists(p):
            r = real_lexists(p)
            if str(p) == str(A) and len(seen) < 2:
                seen.append(1)
                if len(seen) == 2:  # the partner's recheck has looked: now the pair is replaced
                    L.rename(L.with_name(L.name + ".aside"))
                    D._reserve(L, "c" * 64, "task-c", real=True)
            return r
        os.path.lexists = lexists
        try:
            pre = D._pair_mode_preflight(L, real=True)
        finally:
            os.path.lexists = real_lexists
        self.assertTrue(A.exists() and "task-c" in L.read_text(), "no new pair was made after the partner's recheck")
        self.assertIsNone(pre)
        self.assertIsNotNone(D._reserve(L, "b" * 64, "task-b", real=True))



class MutantTool_ImportIsInert(unittest.TestCase):
    """tools/grok_real_fault_mutants.py ran its whole harness at import (no __main__ guard): importing it to read its
    rows started every mutant run, wrote tools/test_grok_review_fixes_mutant.py and exited the importer (the break test
    of f937fdb). Importing it must run nothing; running it as a script must still run the rows it is given."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    NO_ROW = "ZZZ-no-such-row"  # a row filter that matches nothing, so the old code ran zero rows and exited quickly

    def _run(self, argv):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        return subprocess.run([sys.executable, *argv], cwd=self.ROOT, capture_output=True, text=True, env=env,
                              timeout=120)

    @staticmethod
    def _state(path):
        """The mutant file as it is: absent, or its mtime and bytes (a leftover from an interrupted run is allowed)."""
        try:
            with open(path, "rb") as fh:
                return os.stat(path).st_mtime_ns, fh.read()
        except FileNotFoundError:
            return None

    def test_importing_the_tool_runs_no_row_and_returns_to_the_importer(self):
        mut = os.path.join(self.ROOT, "tools", "test_grok_review_fixes_mutant.py")
        before = self._state(mut)  # compared, not required absent (the break test of 9de5dc7): a run interrupted
        # elsewhere can leave the file, and that is no failure of the guard
        code = ("import sys; sys.path.insert(0, 'tools'); sys.argv = ['grok_real_fault_mutants.py', %r]; "
                "import grok_real_fault_mutants as m; print('IMPORTED', len(m.ROWS) > 0, callable(m.main))" % self.NO_ROW)
        r = self._run(["-c", code])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("IMPORTED True True", r.stdout, "the import did not return to the importer: " + r.stdout[-300:])
        self.assertNotIn("rows:", r.stdout, "the import ran the harness")
        self.assertEqual(self._state(mut), before, "the import wrote or removed the mutant file")

    def test_running_the_tool_as_a_script_still_runs_the_rows_it_is_given(self):
        r = self._run(["tools/grok_real_fault_mutants.py", self.NO_ROW])
        self.assertEqual((r.returncode, r.stdout.strip().splitlines()[-1:]), (0, ["0 rows: all red"]), r.stderr)


class ReviewOf20261224(Base):
    """The independent review of 2026-12-24 (A2 to A6, A11), in real mode with a fake provider."""

    def send(self, n, policy=None, rec=None, **brief):
        """Dispatch number n of the task: a decision of its own, and a state directory of its own."""
        bp, pp, dp, dec = self.decided(self.brief(notes=f"attempt {n}", **brief), policy)
        shutil.rmtree(self.dir / "state", ignore_errors=True)
        return self.dispatch(bp, pp, dp, rec=rec or Recorder(payload=reply(usage={"prompt_tokens": 700, "completion_tokens": 900, "cost": 0.07})))

    def limited(self, **allowances):
        p = self.real_policy()
        p["allowances"].update({"calls-used": 0, "calls-limit": 50, "cash-remaining-usd": 4.5, **allowances})
        return p

    def test_a2_the_policys_limits_count_what_the_ledger_holds_since_it_was_made(self):
        # calls-limit 1 and a per-task cap of $0.10: four dispatches of one task were sent, $0.07 -> $0.28
        for name, allowances, sent, why in (
                ("calls", {"calls-limit": 1}, 1, "call slots exhausted: 0 used by the policy + 1 in the spend ledger"),
                ("calls the policy counted itself", {"calls-limit": 4, "calls-used": 2}, 2, "call slots exhausted: 2 used by the policy + 2"),
                ("the task's cap", {"cash-cap-per-task-usd": 0.2}, 2, "task general-task: worst case $"),
                ("the remaining allowance", {"cash-remaining-usd": 0.2}, 2, "> remaining allowance $0.200000")):
            with self.subTest(name):
                self.use_state_root(self.dir / name.replace(" ", "-"))
                policy, results = self.limited(**allowances), []
                for n in range(4):
                    rc, rec, D, OR = self.send(n, policy)
                    results.append((rc, len(rec.calls)))
                self.assertEqual(results, [(0, 1)] * sent + [(3, 0)] * (4 - sent), self.out)
                self.assertIn(why, self.out)
                self.assertIn("no process started", self.out)
                self.assertAlmostEqual(OR.spent_usd(self.spend), 0.07 * sent, places=9)
                self.assertEqual(self.used.read_text().count("general-task"), sent, "a refused decision was used up")

    def test_a2_an_unknown_outcome_counts_at_its_reservation_and_another_task_apart(self):
        policy = self.limited(**{"cash-cap-per-task-usd": 0.1})
        policy["authorization"]["scope"]["tasks"].append("another-task")
        self.send(0, policy, rec=Recorder(error=OSError("no answer")))
        rc, rec, D, OR = self.send(1, policy)
        self.assertEqual((rc, len(rec.calls)), (3, 0), self.out)
        self.assertIn("per-task cap $0.100000", self.out)
        rc, rec, D, OR = self.send(2, policy, taskId="another-task")
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)

    def test_a2_a_new_policy_gives_a_task_no_new_cap(self):
        # GPT on c30ac860, 1: $0.07 under one policy and $0.07 under the next, against a cap of $0.10
        for name, cap, sent in (("the cap", 0.1, 1), ("a raised cap", 0.2, 2)):
            with self.subTest(name):
                self.use_state_root(self.dir / name.replace(" ", "-"))
                got = []
                for n in range(2):
                    policy = self.limited(**{"cash-cap-per-task-usd": cap})
                    policy["generated-at"] = now_iso()
                    rc, rec, D, OR = self.send(n, policy)
                    got.append(len(rec.calls))
                    time.sleep(1.1)   # the next policy is of a later second
                self.assertEqual(sum(got), sent, self.out)
        self.use_state_root(self.dir / "the-cap")
        policy = self.limited(**{"cash-cap-per-task-usd": 0.1})
        policy["generated-at"] = now_iso()
        self.send(3, policy)
        self.assertIn("a new policy does not start it again; to spend more on this task, raise cash-cap-per-task-usd", self.out)

    def test_a2_the_reservation_itself_is_the_check(self):
        # under its lock: 12 processes at once, with two call slots left
        OR = load("openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        policy = self.limited(**{"calls-limit": 5, "calls-used": 3, "cash-cap-per-task-usd": 4.5})
        ctx = multiprocessing.get_context("fork")
        barrier, q = ctx.Barrier(12), ctx.Queue()

        def one():
            barrier.wait()
            try:
                OR.reserve(self.spend, 1000, 4.5, {"kind": "dispatch", "label": "t"}, policy=policy)
                q.put("reserved")
            except OR.BudgetError as exc:
                q.put(str(exc)[:20])
        procs = [ctx.Process(target=one) for _ in range(12)]
        for p in procs:
            p.start()
        got = sorted(q.get(timeout=30) for _ in procs)
        for p in procs:
            p.join(30)
        self.assertEqual(got, ["call slots exhausted"] * 10 + ["reserved"] * 2)

    def test_a2_what_counts(self):
        OR = load("openrouter.py")
        now = datetime.datetime.now(datetime.timezone.utc)

        def at(s):
            return (now + datetime.timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def entry(n, ts, micro=1000, kind="dispatch", label="t"):
            return {"entry": "reserve", "call-id": str(n), "ts": ts, "worst-case-micro": micro, "kind": kind, "label": label}

        def settled(n, micro, source="reported", when=0):
            return {"entry": "settle", "call-id": str(n), "ts": at(when), "cost-micro": micro, "cost-source": source}
        policy = {"generated-at": at(-100), "allowances": {"calls-used": 0, "calls-limit": 1, "cash-cap-per-task-usd": 0.002, "cash-remaining-usd": 0.003}}

        def why(entries, worst=1000, **over):
            return OR.policy_problem(entries, worst, "t", {**policy, **over}) or ""
        self.assertEqual(why([]), "")
        self.assertEqual(why([entry(1, at(-101))]), "", "a call from before the policy takes none of its slots")
        self.assertIn("per-task cap", why([entry(1, at(-9999), 1001)]), "but counts for its task, however old")
        self.assertEqual(why([entry(1, at(-9999), 1001, label="other")]), "")
        self.assertEqual(why([entry(1, at(-9999), 9000), settled(1, 0, "not sent (x)")]), "")
        # GPT on c30ac860, 2: reserved before the policy, settled since, above the reservation: only the excess is new to it
        for reserved, ended, cost, left in ((-101, -99, 3000, 2000), (-101, -100, 3000, 2000), (-101, -101, 3000, 0), (-101, -99, 500, 0), (-101, -99, 1000, 0),
                                            (-100, -99, 3000, 3000), (-99, -98, 500, 500)):
            with self.subTest(reserved=reserved, ended=ended, cost=cost):
                rows = [entry(1, at(reserved), 1000, "calibration"), settled(1, cost, when=ended)]
                for allowed, want in ((left + 1000, ""), (left + 999, "remaining allowance")):
                    got = why(rows, allowances={**policy["allowances"], "cash-remaining-usd": allowed / 1e6})
                    self.assertTrue(got == want == "" or want and want in got, (allowed, got))
        self.assertIn("remaining allowance", why([entry(1, at(-101), 1, "calibration"), {**settled(1, 9000), "ts": None}]), "no readable time: since")
        self.assertIn("call slots", why([entry(1, at(-100))]))
        self.assertIn("call slots", why([entry(1, "no time")]), "an entry without a readable time counts")
        self.assertEqual(why([entry(1, at(-50)), settled(1, 0, "not sent (a gate failed)")]), "", "released unsent")
        self.assertIn("call slots", why([entry(1, at(-50)), settled(1, 0)]), "a free reply is a call")
        self.assertEqual(why([entry(1, at(-50), 2000, "calibration")]), "", "no dispatch, so neither a call nor the task's")
        self.assertIn("remaining allowance", why([entry(1, at(-50), 2001, "calibration")]), "but money")
        no_time = {k: v for k, v in policy.items() if k != "generated-at"}
        self.assertIn("call slots", OR.policy_problem([entry(1, at(-9999))], 1, "t", no_time), "without it the whole ledger counts")
        for bad in (at(60), "yesterday", None, 5):
            self.assertIn("generated-at is not a time in the past of the form 2026-12-24T21:57:12Z", why([], **{"generated-at": bad}))
        for name, bad in (("calls-used", True), ("calls-limit", 1.5), ("calls-used", -1), ("cash-cap-per-task-usd", float("nan")),
                          ("cash-remaining-usd", "4"), ("cash-remaining-usd", None), ("cash-remaining-usd", 10 ** 400), ("cash-cap-per-task-usd", 10 ** 400)):
            self.assertIn("not usable", why([], allowances={**policy["allowances"], name: bad}))
        self.assertIn("not usable", why([], allowances=None))

    def test_a2_an_allowance_too_large_for_a_float_is_a_refusal(self):
        br = load("brief_route.py")   # OverflowError: int too large to convert to float
        for name in ("cash-remaining-usd", "cash-cap-per-task-usd"):
            dec = br.decide(self.brief(), self.limited(**{name: 10 ** 400}))
            self.assertEqual((dec["route"], dec["first-failing-gate"]["reason"]), ("blocked", "cash cap or remaining allowance unknown"))

    def test_a3_a_human_gate_is_never_dropped(self):
        br = load("brief_route.py")
        good = {"value": "approval-required", "requested-by": "user", "source": "message 1"}
        for change, why in (({"value": "approval_required"}, "is not one of"), ({"value": "approval-required "}, "is not one of"), ({"value": "Approval-Required"}, "is not one of"),
                            ({"value": ""}, "is not one of"), ({"requested-by": "User"}, "only an explicit request"), ({"requested-by": "owner"}, "only an explicit request"),
                            ({"requested-by": "policy"}, "only an explicit request"), ({"source": " "}, "names no source"), ({"value": "review-before-merge", "source": ""}, "names no source")):
            with self.subTest(change):
                brief = self.brief(humanGate={**good, **change})
                with self.assertRaisesRegex(br.BriefError, why):
                    br.validate_brief(brief)
                bp, pp = self.write("b.json", brief), self.write("p.json", self.real_policy())
                p = subprocess.run([sys.executable, str(ROOT / "hosts/grok/route.py"), "--brief", str(bp), "--policy", str(pp)], capture_output=True, text=True)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("Route:             blocked", p.stdout)
        for gate in br.HUMAN_GATES:
            self.assertEqual(br.decide(self.brief(humanGate={**good, "value": gate}), self.real_policy())["human-gate"], gate)
        self.assertEqual(br.decide(self.brief(humanGate={"value": "none", "requested-by": "", "source": ""}), self.real_policy())["human-gate"], "none")

    def test_a4_a_source_that_cannot_be_sent_refuses_before_anything_is_used(self):
        (self.ws / "big.txt").write_text("x" * (64 * 1024 + 1))
        (self.ws / "raw.bin").write_bytes(b"\xff\xfe\x00")
        (self.dir / "outside.txt").write_text("private")
        os.symlink(self.dir / "outside.txt", self.ws / "link.txt")
        os.symlink("loop", self.ws / "loop")
        os.mkfifo(self.ws / "pipe")
        for n, (source, why) in enumerate((("missing.txt", "no such file"), ("two words.txt", "no such file"), ("SPEC", "no such file"), ("big.txt", "larger than 65536 bytes"), ("raw.bin", "not UTF-8"),
                                           ("link.txt", "leads outside"), ("loop", "loop"), ("fixtures", "not a regular file"), ("pipe", "not a regular file"))):
            with self.subTest(source):
                rc, rec, D, OR = self.send(n, sources=["fixtures/transactions.csv", source])
                self.assertEqual((rc, len(rec.calls), self.used.exists()), (3, 0, False), self.out)
                self.assertIn("REFUSED: source " + source, self.out)
                self.assertIn(why, self.out)
        self.send(20, sources=["missing.txt", "fixtures/transactions.csv", "big.txt"])
        self.assertIn("2 of the brief's 3 sources cannot be sent: missing.txt: no such file; big.txt: larger than", self.out)
        self.assertIn('A source is a whole file of the workspace (no glob, folder, line range or anchor) or a URL; anything else begins with "note: "', self.out)

    def test_a4_nothing_is_guessed_from_the_form_of_a_source(self):
        # GPT on c30ac860, 3: a missing "project files/settings.properties" was taken for a phrase, and the call was paid
        (self.ws / "README.md").write_text("x")
        (self.ws / "docs").mkdir()
        named = "no such file; name just the file README.md"
        for n, (source, why) in enumerate((("project files/settings.properties", "no such file"), ("my notes.markdown", "no such file"), ("the user's message of 3 May", "no such file"),
                                           ("docs of numpy.ndarray", "no such file"), ("see https://example.com/a.html", "no such file"), ("Note: x", "no such file"), ("note:x", "no such file"),
                                           ("note:  ", "no such file"), (" ", "no such file"), ("README.md:10-20", "no such file"), ("README.md#top", "no such file"), ("*.md", "no such file"), ("docs", "not a regular file"),
                                           (" README.md", named), ("README.md ", named), ("README.md section 3", named), ("README.md, section 3", named))):
            with self.subTest(source):
                rc, rec, D, OR = self.send(n, sources=["fixtures/transactions.csv", source])
                self.assertEqual((rc, len(rec.calls), self.used.exists()), (3, 0, False), self.out)
                self.assertIn(why, self.out)
                self.assertIn('begins with "note: "', self.out)

    def outputs(self, *sources):
        """(what route.py prints, what a dispatch prints, its exit code, calls sent) for a brief with these sources."""
        brief = self.brief(sources=list(sources))
        bp, pp = self.write("b.json", brief), self.write("p.json", self.real_policy())
        p = subprocess.run([sys.executable, str(ROOT / "hosts/grok/route.py"), "--brief", str(bp), "--policy", str(pp)], capture_output=True, text=True)
        self.use_state_root(self.dir / f"root-{time.monotonic_ns()}")
        rc, rec, D, OR = self.send(0, sources=list(sources))
        return p.stdout + p.stderr, self.out, rc, len(rec.calls)

    def test_a4_no_output_shows_a_login_or_a_key_of_a_source(self):
        login, at = ":hunter2" + "@", "hunter2" + "@"   # apart, so that no scan for secrets takes these lines for real ones
        refused = ("https://bob" + login + "example.com/spec", "https://" + at + "example.com/spec", "note: see https://bob" + login + "example.com/spec now",
                   "https://bob" + login + "example.com/../x", "postgres://" + login + "db/x", "https://bob@corp.com" + login + "h", "https://git@bob" + login + "h/x",
                   "https://git@" + at + "h/x", "docker://bob" + login + "x@sha256:0")
        for source in refused:
            with self.subTest(source):
                routed, dispatched, rc, sent = self.outputs("fixtures/transactions.csv", source)
                self.assertIn("a URL with a login in source number 2", routed)
                self.assertEqual((rc, sent), (3, 0), dispatched)
                self.assertNotIn("hunter2", routed + dispatched)
        # what cannot be told from an honest text is not refused as a login: it is not printed, and never sent
        for source in ("note: bob@corp.com" + login + "smtp.corp.com", "note: bob" + login + "example.com", "note: bob:9999/" + at + "h", "note: " + login + "h", "note: npm:" + at + "registry",
                       "note: bob:" + "x" * 600 + at + "h", "note: h.example/x?sig=hunter2", "https://example.com/spec?sig=hunter2", "https://example.com/spec#hunter2", "https://example.com/hunter2/x",
                       "https://bob:hunter2", "https://bob:hun" + "/ter2@example.com/hunter2", "https://bob%3Ahunter2%40h/x", "https://h;k=hunter2/x", "https://h&k=hunter2",
                       "https://h\\x\\hunter2", "https://[hunter2]/x", "docker://hunter2" + "@sha256:0"):
            with self.subTest(source[:60]):
                routed, dispatched, rc, sent = self.outputs(source)
                self.assertIn("Decision: ", routed)
                self.assertEqual((rc, sent), (0, 1), dispatched)
                self.assertIn("the model does not get them: number 1 (a ", dispatched)
                self.assertNotIn("hunter2", routed + dispatched)
        for source in ("bob" + login + "example.com/spec", "bob@corp.com" + login + "h", "see https://h.example/x?hunter2", "h.example/x?sig=hunter2", "x.md#hunter2", "//h/bob" + login + "x", "../bob" + login + "x"):
            with self.subTest(source):
                routed, dispatched, rc, sent = self.outputs(source)
                self.assertEqual((rc, sent), (3, 0), dispatched)
                self.assertNotIn("hunter2", routed + dispatched)
        (self.ws / ("hunter2" + "@x.txt")).write_text("x")   # nor does the hint name what the line withholds
        self.assertNotIn("hunter2", self.outputs(at + "x.txt section 3")[1])
        self.assertIn("(a URL, example.com)", self.outputs("https://example.com:8080/spec?x=1")[1])
        # a one-letter scheme is a Windows drive: C://work/spec.md was a URL, and the call was paid without the file
        self.assertEqual([self.outputs(x)[2:] for x in ("C://work/spec.md", "https://example.com/x", "file:///x")], [(3, 0), (0, 1), (0, 1)])

    def test_a4_an_honest_source_is_no_login(self):
        names = ("log/2026-12-24T10:20:30@main.txt", "docs/run:a@b.txt", "node_modules/@types/x.d.ts", "a?b#c.txt", "mail bob@example.com.txt")
        for name in names:
            (self.ws / name).parent.mkdir(parents=True, exist_ok=True)
            (self.ws / name).write_text("text of " + name)
        rc, rec, D, OR = self.send(0, sources=list(names))
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)
        sent = json.loads(rec.calls[0].data)["messages"][1]["content"]
        for name in names:
            self.assertIn(f"Source file {name}:\n```\ntext of {name}\n", sent)
        br = load("brief_route.py")
        for source in ("https://example.com/spec?at=10:30&mail=bob@example.com", "https://en.wikipedia.org/wiki/Talk:Foo@bar", "https://medium.com/@bob/post", "https://example.com:8080/@bob",
                       "note: git@github.com:bob/x", "ssh://git@github.com/bob/x", "note: <mailto:bob@example.com>", "note: MAILTO:bob@example.com", "note: call 10:30@office", "note: github:org/repo@v1",
                       "note: python:3.12@sha256:" + "0" * 64, "docker://node:20@sha256:" + "0" * 64, "note: npm:@types/node", "note: clone ssh://git@github.com now"):
            self.assertFalse(br.URL_LOGIN.search(source), source)
            self.assertTrue(br.names_no_file(source), source)
        for piece in ("://", "a://b", "/a:b", "a:", "?#", "x?://", "a:/", "://git@"):  # 24,000 characters of "://" took 2 s
            started = time.monotonic()
            for text in (piece * 60_000, br.NOTE + piece * 60_000):
                br.source_label(text, 1)
                br.URL_LOGIN.search(text)
            self.assertLess(time.monotonic() - started, 5, piece)

    def test_a4_a_source_that_names_no_file_is_said_and_not_sent(self):
        (self.ws / "my notes.txt").write_text("a file with a space")
        rc, rec, D, OR = self.send(0, sources=["https://example.com/spec.html", "note: the user's message of 3 May, see ../x", "my notes.txt"])
        self.assertEqual((rc, len(rec.calls)), (0, 1), self.out)
        self.assertIn("Sources that name no file, so the model does not get them: number 1 (a URL, example.com); number 2 (a note)\n", self.out)
        sent = json.loads(rec.calls[0].data)["messages"][1]["content"]
        self.assertIn("Source file my notes.txt:\n```\na file with a space", sent)
        self.assertNotIn("example.com", sent)
        self.assertNotIn("3 May", sent)
        (self.ws / "exact.txt").write_text("y" * 64 * 1024)
        self.assertEqual(len(D.source_attachments(self.brief(sources=["exact.txt"]))[0][1]), 64 * 1024)

    def test_a5_a_number_out_of_range_in_a_reply(self):
        # Python reads 1e999 as an infinity: the reply was kept, and the record that held it refused afterwards
        class Raw(Recorder):
            def open(self, req, timeout=None):
                self.calls.append(req)
                resp = FakeResp(200, {})
                resp._data = json.dumps(reply()).replace('"id": "gen-test"', '"id": "gen-test", "x": [1e999]').encode()
                return resp
        rc, rec, D, OR = self.send(0, rec=Raw())
        self.assertEqual(len(rec.calls), 1)
        response = next((self.dir / "state").glob("dispatch-*/response.json")).read_text()
        self.assertNotIn("Infinity", response)
        record = json.loads(response)
        self.assertIsNone(record["response"])
        self.assertIn("out of range", record["error"])
        self.assertFalse(D._record_problem(record))
        self.assertEqual(OR.spent_micro(self.spend), record["cost-micro"])
        for text in ("1e999", '{"a": [-1e999]}'):
            for decode in (OR.strict_loads, D._strict_json):
                with self.assertRaises(ValueError):
                    decode(text)

    def test_a6_a_replaced_file_keeps_its_permission_bits(self):
        ap = load("apply_files.py")
        old = os.umask(0o077)
        try:
            for mode in (0o755, 0o600, 0o644, 0o640, 0o4755, 0o400):
                with self.subTest(oct(mode)):
                    f = self.ws / f"f{mode:o}"
                    f.write_text("old")
                    os.chmod(f, mode)
                    ap.write_nofollow(self.ws, f.name, b"new\n")
                    self.assertEqual((f.read_bytes(), os.stat(f).st_mode & 0o7777), (b"new\n", mode & 0o777))
            os.umask(0o022)
            ap.write_nofollow(self.ws, "made/new.py", b"x\n")
            self.assertEqual(os.stat(self.ws / "made" / "new.py").st_mode & 0o7777, 0o644)
        finally:
            os.umask(old)

    def test_a11_a_temperature_that_is_no_number(self):
        for bad in (float("nan"), float("inf"), "0", True, -0.1, 2.5):
            with self.subTest(bad):
                policy = self.limited()
                policy["profiles"][0]["request-params"] = {"temperature": bad}
                rc, rec, D, OR = self.send(0, policy)
                self.assertEqual((rc, len(rec.calls)), (3, 0), self.out)
        policy["profiles"][0]["request-params"] = {"reasoning": {"x": [float("inf")]}}
        rc, rec, D, OR = self.send(0, policy)
        self.assertEqual((rc, len(rec.calls)), (3, 0), self.out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
