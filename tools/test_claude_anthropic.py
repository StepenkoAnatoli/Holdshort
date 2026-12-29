#!/usr/bin/env python3
"""Claude profiles sent straight to Anthropic's API (hosts/claude-anthropic/), tested OFFLINE.

Nothing here reaches the network. The Anthropic API is a loopback mock (hosts/claude-anthropic/mock_anthropic.py on
127.0.0.1): the adapter's approved endpoint is patched to it for the test only, and the billing qualification is a
SYNTHETIC record written to a temporary folder. OpenRouter (the Grok path) is a recorder in place of its opener.
Keys are dummies set only in the test's own environment, and only their sha256 reaches the mock's record. Real mode's
per-user ledgers go to a temporary directory through TEST_STATE_ROOT, set in-process on the dispatcher's openrouter.py
only (subprocess cases start dispatch.py through LAUNCH); the Anthropic ledger follows it, and every test checks that
the user's real ~/.local/state/holdshort was not created.

  A1. one POST /v1/messages in tools/dispatch_adapter.py's shape (single user message, standard tier, global, no
      stream; no system, cache_control or thinking), x-api-key and anthropic-version headers, reserved then settled
      at tokens x the pinned price on an Anthropic-only ledger, logs redacted; key fallback Antropic_API
  A2. a reply from another model settles at the worst case and is not a success
  A3. cold-cache rule: any cache read or write in usage is refused, settled at the worst case
  A4. thinking: billed inside output_tokens (no undercount); output above max_tokens or thinking above output refuses
  A5. stop_reason refusal is not a success; HTTP errors and prompt tokens above the bound
  A6. refusals before any reservation or request: key, unqualified record, request fields, unmapped model, output
      above the qualified ceiling, policy price below the pinned rate, a foreign ledger, the stop-at
  A7. pinned prices: tools/prices-3.json by sha256, the owner's figures, Haiku's long-context tier
  A14. a connection that breaks after the request went out: sent once, never again, booked at the worst case
  A15. the cap with eight processes at once    A16. usage fields that are no count (missing, null, negative, text ...)
  A17. a redirect or a proxy never gets the key    A18. two calls at once in one process
  A19. replies that are no message of text    A20. smoke when the ledger breaks during the call, and its amounts
  A21. no input tokens reported    A22. any 2xx status
  C7. a brief routed between a Grok and a Claude FAKE profile by price; each dispatched in-process to its own
      transport (OpenRouter recorder vs the Anthropic mock), one ledger per account
  C8. dispatch.py --real refusals for Claude (provider, base URL, destination, key, unqualified, request params)
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
CLAUDE = ROOT / "hosts" / "claude-anthropic"


def _load_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


T = _load_path("holdshort_test_grok_openrouter_shared_ca", ROOT / "tools" / "test_grok_openrouter.py")
M = _load_path("holdshort_mock_anthropic_t", CLAUDE / "mock_anthropic.py")
DUMMY, Recorder = T.DUMMY, T.Recorder
ADUMMY = "test-dummy-anthropic-value-not-a-credential"
ALT_DUMMY = "test-dummy-alt-spelling-not-a-credential"
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
SPRICE = {"input-per-mtok": 2.0, "output-per-mtok": 10.0}
ANTHROPIC_BASE = "https://api.anthropic.com"
MODELS = {"cloud-S": "claude-sonnet-5-5", "cloud-C": "claude-haiku-5-5", "cloud-O": "claude-opus-5-5",
          "cloud-F": "claude-fable-5-1", "cloud-S56": "claude-sonnet-5-6", "cloud-O56": "claude-opus-5-6",
          "cloud-F52": "claude-fable-5-2"}
PRICE_MODELS = {"cloud-S": "Claude Sonnet 5.5", "cloud-C": "Claude Haiku 5.5", "cloud-O": "Claude Opus 5.5",
                "cloud-F": "Claude Fable 5.1", "cloud-S56": "Claude Sonnet 5.6", "cloud-O56": "Claude Opus 5.6",
                "cloud-F52": "Claude Fable 5.2"}


# The network guard (the coordinator on the port: a red run must never reach out). Installed in-process for every test
# here (Base) and first in every subprocess this file starts (LAUNCH): a TCP/UDP connect, socket.create_connection or
# a name lookup for anything but a loopback address raises NetworkBlocked, so no price fetch, request or DNS query
# can leave the machine; the loopback mock (127.0.0.1) still works. A proxy on 127.0.0.1 is loopback too and would send a
# request on to a real host, so the guard first drops every *_proxy variable (children inherit none), the system's proxy
# settings and an opener built with either; a test that sets its own proxy afterwards still has it.
GUARD = r"""
import ipaddress as _hs_ip, os as _hs_os, socket as _hs_socket, urllib.request as _hs_request

_hs_proxies = {n: _hs_os.environ.pop(n) for n in list(_hs_os.environ) if n.lower().endswith("_proxy")}
_hs_getproxies = _hs_request.getproxies
_hs_request.getproxies = _hs_request.getproxies_environment
_hs_request.install_opener(None)


class NetworkBlocked(OSError):
    pass


def _hs_loopback(host):
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host.lower() in ("localhost", "localhost."):
        return True
    try:
        return _hs_ip.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def _hs_host(address):
    return address[0] if isinstance(address, tuple) and address else address


def _hs_refuse(what):
    _hs_socket.NETWORK_GUARD_HITS.append(repr(what))
    raise NetworkBlocked(f"test network guard: no connection or lookup outside loopback ({what!r})")


_hs_real = (_hs_socket.socket.connect, _hs_socket.socket.connect_ex, _hs_socket.create_connection,
            _hs_socket.getaddrinfo)


def _hs_connect(self, address):
    if self.family in (_hs_socket.AF_INET, _hs_socket.AF_INET6) and not _hs_loopback(_hs_host(address)):
        _hs_refuse(address)
    return _hs_real[0](self, address)


def _hs_connect_ex(self, address):
    if self.family in (_hs_socket.AF_INET, _hs_socket.AF_INET6) and not _hs_loopback(_hs_host(address)):
        _hs_refuse(address)
    return _hs_real[1](self, address)


def _hs_create_connection(address, *a, **k):
    if not _hs_loopback(_hs_host(address)):
        _hs_refuse(address)
    return _hs_real[2](address, *a, **k)


def _hs_getaddrinfo(host, *a, **k):
    if host is not None and not _hs_loopback(host):
        _hs_refuse(host)
    return _hs_real[3](host, *a, **k)


def _hs_guard_off():
    (_hs_socket.socket.connect, _hs_socket.socket.connect_ex, _hs_socket.create_connection,
     _hs_socket.getaddrinfo) = _hs_real
    for n, v in _hs_proxies.items():
        _hs_os.environ.setdefault(n, v)  # a value set since then stays
    _hs_request.getproxies = _hs_getproxies
    _hs_request.install_opener(None)


_hs_socket.NETWORK_GUARD_HITS = []
_hs_socket.NetworkBlocked = NetworkBlocked
_hs_socket.socket.connect, _hs_socket.socket.connect_ex = _hs_connect, _hs_connect_ex
_hs_socket.create_connection, _hs_socket.getaddrinfo = _hs_create_connection, _hs_getaddrinfo
_hs_socket.network_guard_off = _hs_guard_off
"""


def network_guard_on():
    """Install GUARD in this process (idempotent per install); returns the function that removes it."""
    import socket
    if getattr(socket, "network_guard_off", None) is not None:
        socket.network_guard_off()
    exec(compile(GUARD, "<network guard>", "exec"), {})
    off = socket.network_guard_off

    def remove():
        off()
        socket.network_guard_off = None
    return remove


# dispatch.py main() in a fresh interpreter with TEST_STATE_ROOT set in-process on the dispatcher's openrouter.py only
# (as tools/test_grok_openrouter.py's launcher does): the Anthropic ledger must follow it
LAUNCH = GUARD + """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("grok_dispatch_launch_ca", sys.argv[1])
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
D._load("grok_openrouter", "openrouter.py").TEST_STATE_ROOT = Path(sys.argv[2])  # the dispatcher's only one
sys.exit(D.main(sys.argv[3:]))
"""


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def load_claude(name="claude_anthropic_t"):
    return _load_path(name, CLAUDE / "claude_anthropic.py")


def synthetic_qualification(directory: Path, endpoint: str, max_output=16000, ceiling=200000) -> Path:
    """An invented record for the loopback mock. It stands in for a host's reviewed one, so it cannot carry the text of
    a synthetic record (tools/qualify_billing.py synthetic), which billing_qualification.py refuses for a real send."""
    import importlib
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        bq = importlib.import_module("billing_qualification")
    finally:
        sys.path.remove(str(ROOT / "tools"))
    directory.mkdir(parents=True, exist_ok=True)
    price_bytes = (ROOT / "tools" / "prices-3.json").read_bytes()
    refs = []
    for kind in sorted(bq.EVIDENCE_KINDS):
        body = ("Unit-test fixture: no provider qualification or real ceiling established. " + kind).encode()
        (directory / (kind + ".txt")).write_bytes(body)
        refs.append({"kind": kind, "path": kind + ".txt", "sha256": hashlib.sha256(body).hexdigest()})
    now = time.time()
    record = {"schema_version": 1, "qualified": True, "qualification_scope": bq.QUALIFICATION_SCOPE,
              "final_bill_guaranteed": False, "endpoint": endpoint, "request_mode": bq.REQUEST_MODE,
              "price_revision": json.loads(price_bytes)["revision"], "price_sha256": hashlib.sha256(price_bytes).hexdigest(),
              "verified_at": now - 60, "expires_at": now + 3600, "evidence_refs": refs,
              "note": "unit-test fixture, never use for live dispatch", "profiles": {}}
    for pid, model in MODELS.items():
        record["profiles"][pid] = {"model_id": model, "price_model": PRICE_MODELS[pid], "input_token_ceiling": ceiling,
                                   "max_output_tokens": max_output, "bound_kind": "provider-enforced-token-ceiling",
                                   "evidence_refs": [dict(r) for r in refs]}
    path = directory / "synthetic-qualification.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


REAL_STATE = Path(os.path.expanduser("~")) / ".local" / "state" / "holdshort"


class Base(T.Base):
    def setUp(self):
        self.addCleanup(network_guard_on())  # before anything else
        super().setUp()
        self._real_state_existed = REAL_STATE.exists()
        self._aenv = {k: os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "Antropic_API")}
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        os.environ.pop("Antropic_API", None)

    def tearDown(self):
        if not self._real_state_existed:
            self.assertFalse(REAL_STATE.exists(), "a test created the user's real ~/.local/state/holdshort")
        for k, v in self._aenv.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class NetworkGuard(Base):
    def test_n1_no_connection_outside_loopback_in_process_or_in_a_launched_process(self):
        import socket
        import urllib.error
        import urllib.request
        for attempt in (lambda: socket.create_connection(("192.0.2.1", 443), timeout=2),
                        lambda: socket.getaddrinfo("openrouter.ai", 443),
                        lambda: socket.socket().connect(("8.8.8.8", 53)),
                        lambda: socket.socket().connect_ex(("192.0.2.1", 443))):
            with self.subTest(attempt=attempt):
                with self.assertRaises(socket.NetworkBlocked):
                    attempt()
        with self.assertRaises(urllib.error.URLError) as cm:  # what a transport's request meets
            urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=2)
        self.assertIsInstance(cm.exception.reason, socket.NetworkBlocked)
        # #188's real price fetch, unstubbed: refused by the guard, not by the network
        OR = T.load("grok_openrouter_n1", "openrouter.py")
        hits = len(socket.NETWORK_GUARD_HITS)
        with self.assertRaises(Exception):
            OR.live_prices(["x-ai/grok-4.20"])
        self.assertGreater(len(socket.NETWORK_GUARD_HITS), hits, "the price fetch did not meet the guard")
        with M.MockAnthropic([{"body": M.reply()}]) as mk:  # control: loopback still works
            with urllib.request.urlopen(urllib.request.Request(mk.endpoint + "/v1/messages", data=b"{}"), timeout=5) as r:
                self.assertEqual(r.status, 200)
        # every subprocess this file starts runs LAUNCH, which installs the guard first
        self.assertTrue(LAUNCH.startswith(GUARD))
        p = subprocess.run([sys.executable, "-c", GUARD + "\nimport socket\nsocket.create_connection(('192.0.2.1', 443), "
                            "timeout=2)\n"], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("NetworkBlocked: test network guard", p.stderr)


    def test_n2_a_proxy_from_the_environment_never_gets_a_request(self):
        # early break test of 2c62ef46: a proxy on 127.0.0.1 is loopback, so the guard let urlopen hand it a request for
        # a real host, and the proxy sent it on. GUARD drops the proxy settings, here and in every launched process.
        import socket
        import threading
        got, sink = [], socket.create_server(("127.0.0.1", 0))

        def serve():
            while True:
                try:
                    c, _ = sink.accept()
                except OSError:
                    return
                with c:
                    c.settimeout(2)
                    with contextlib.suppress(OSError):
                        got.append(c.recv(1000).split(b"\r\n")[0])
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(sink.close)
        proxy = f"http://127.0.0.1:{sink.getsockname()[1]}"
        env = {n: proxy for w in ("https_proxy", "http_proxy", "all_proxy") for n in (w, w.upper(), w.title())}
        fetch = ("import urllib.request\nfor u in ('https://openrouter.ai/api/v1/models', 'http://openrouter.ai/'):\n"
                 "    try:\n        urllib.request.urlopen(u, timeout=5)\n"
                 "    except OSError as exc:\n        print(type(getattr(exc, 'reason', exc)).__name__)\n")
        import io
        with mock.patch.dict(os.environ, env):
            self.assertEqual(os.environ["https_proxy"], proxy)  # control: set when the guard is installed
            off = network_guard_on()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                exec(fetch, {})
            self.assertEqual(out.getvalue().split(), ["NetworkBlocked"] * 2)
            self.assertEqual([n for n in os.environ if n.lower().endswith("_proxy")], [])  # nor for a child
            off()
            self.assertEqual(os.environ["https_proxy"], proxy)  # and given back
            network_guard_on()
        p = subprocess.run([sys.executable, "-c", GUARD + fetch], capture_output=True, text=True, timeout=60,
                           env={**os.environ, **env})
        self.assertEqual(p.stdout.split(), ["NetworkBlocked"] * 2, p.stderr)
        # the test that failed in every session with a proxy, in a process of its own
        p = subprocess.run([sys.executable, __file__, "NetworkGuard.test_n1_no_connection_outside_loopback_in_process_or_"
                            "in_a_launched_process"], capture_output=True, text=True, timeout=120, env={**os.environ, **env})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(got, [], "a request reached the proxy")


class ClaudeTransport(Base):
    def setUp(self):
        super().setUp()
        self.CA = load_claude()
        # the transport's private openrouter.py instance computes the state root: this user's one Anthropic ledger
        # lives under the test's temporary root, never in ~/.local/state (as openrouter.py's own tests do)
        self.CA.OR.TEST_STATE_ROOT = self.dir / "state-root"
        self.ledger, self.log = self.CA.spend_ledger_path(), self.dir / "anthropic-requests.jsonl"

    def body(self, **over):
        b = {"model": SONNET, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000}
        b.update(over)
        return b

    def run_chat(self, script, body=None, price=SPRICE, qual=None, **kw):
        with M.MockAnthropic(script) as mk, mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            q = qual if qual is not None else synthetic_qualification(self.dir / "qual", mk.endpoint)
            try:
                r = self.CA.chat(body or self.body(), price, ledger=self.ledger, request_log=self.log, label="t",
                                 qualification_path=q, **{"kind": "test", **kw})
            finally:
                self.requests = list(mk.requests)
        return r

    def worst(self, body=None, price=SPRICE):
        b = body or self.body()
        return self.CA.worst_case_micro(self.CA.prompt_tokens_estimate(b), b["max_tokens"], price)

    def assert_refused_before_anything(self, want, script=(), **kw):
        with self.assertRaises(self.CA.BudgetError) as cm:
            self.run_chat(list(script) or [{"body": M.reply()}], **kw)
        self.assertIn(want, str(cm.exception))
        self.assertEqual(self.requests, [], "a request reached the API")
        self.assertFalse(self.log.exists(), "a request was logged")
        self.assertNotIn(ADUMMY, str(cm.exception))
        return cm.exception

    def test_a1_one_messages_request_in_the_adapter_shape_settled_on_tokens(self):
        r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["status"], r["identity-ok"], r["contract-ok"], r["ok"]), (200, True, True, True))
        self.assertEqual((r["cost-micro"], r["prompt-tokens"], r["completion-tokens"]), (700 * 2 + 900 * 10, 700, 900))
        self.assertIn("tokens x pinned price", r["cost-source"])
        self.assertEqual(len(self.requests), 1)
        req = self.requests[0]
        self.assertEqual((req["path"], req["anthropic-version"], req["x-api-key-sha256"], req["authorization-present"]),
                         ("/v1/messages", "2023-06-01", sha(ADUMMY), False))
        self.assertEqual(req["body"], {"model": SONNET, "max_tokens": 4000, "messages": [{"role": "user", "content": "hi"}],
                                       "service_tier": "standard_only", "inference_geo": "global", "stream": False})
        entries = self.CA.read_ledger(self.ledger)
        self.assertEqual([(e["entry"], e.get("account")) for e in entries],
                         [("reserve", "anthropic-api"), ("settle", "anthropic-api")])
        self.assertEqual(entries[0]["worst-case-micro"], self.worst())
        logs = self.log.read_text() + self.ledger.read_text()
        self.assertNotIn(ADUMMY, logs)
        self.assertIn('"x-api-key": "[REDACTED]"', logs)
        self.assertEqual(self.CA.content_of(r["response"]), M.MOCK_TEXT)
        self.assertEqual((r["http-status"], r["response-headers"]),
                         (200, {"request-id": "req_mock_1", "anthropic-ratelimit-requests-remaining": "49"}))
        self.assertEqual(r["usage"]["cache_read_input_tokens"], 0)

    def test_a1b_the_owners_variable_name_is_the_fallback(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        os.environ["Antropic_API"] = ALT_DUMMY
        self.run_chat([{"body": M.reply()}])
        self.assertEqual(self.requests[0]["x-api-key-sha256"], sha(ALT_DUMMY))
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        self.run_chat([{"body": M.reply()}])
        self.assertEqual(self.requests[0]["x-api-key-sha256"], sha(ADUMMY))
        self.assertNotIn(ALT_DUMMY, self.log.read_text() + self.ledger.read_text())

    def test_a2_a_reply_from_another_model_settles_at_the_worst_case(self):
        r = self.run_chat([{"body": M.reply(model="claude-opus-5-5")}])
        self.assertEqual((r["ok"], r["identity-ok"], r["cost-micro"]), (False, False, self.worst()))
        self.assertIn("model identity", r["contract-violation"])

    def test_a3_any_cache_read_or_write_is_refused_and_settled_at_the_worst_case(self):
        for usage in ({"cache_read_input_tokens": 512}, {"cache_creation_input_tokens": 64},
                      {"cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 0}},
                      {"cache_creation": {"ephemeral_1h_input_tokens": 1}}, {"cache_read_input_tokens": None}):
            with self.subTest(usage=usage):
                r = self.run_chat([{"body": M.reply(**usage)}])
                self.assertFalse(r["ok"])
                self.assertEqual(r["cost-micro"], self.worst())
                self.assertRegex(r["contract-violation"], "cached-token|feature usage")
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["contract-ok"], False)
        r = self.run_chat([{"body": M.reply(cache_creation={"ephemeral_5m_input_tokens": 0})}])
        self.assertTrue(r["ok"], r["contract-violation"])

    def test_a4_thinking_is_billed_inside_output_and_cannot_pass_max_tokens(self):
        r = self.run_chat([{"body": M.reply(output_tokens=3000, output_tokens_details={"thinking_tokens": 2500})}])
        self.assertTrue(r["ok"])
        self.assertEqual((r["cost-micro"], r["reasoning-tokens"]), (700 * 2 + 3000 * 10, 2500))
        self.assertLessEqual(r["cost-micro"], r["worst-case-micro"])
        for usage in ({"output_tokens": 4001}, {"output_tokens": 100, "output_tokens_details": {"thinking_tokens": 101}}):
            with self.subTest(usage=usage):
                r = self.run_chat([{"body": M.reply(**usage)}])
                self.assertEqual((r["ok"], r["cost-micro"]), (False, self.worst()))

    def test_a5_refusal_http_errors_and_an_overlong_prompt_are_not_successes(self):
        r = self.run_chat([{"body": M.reply(stop_reason="refusal", output_tokens=20)}])
        self.assertEqual((r["ok"], r["stop-reason"], r["cost-micro"]), (False, "refusal", 700 * 2 + 20 * 10))
        # a refusal is the model's answer, not a contract violation: its true cost is known and booked, its raw
        # stop_reason kept, and it is never a success (dispatch.py classifies it content_filtered, final)
        self.assertEqual((r["contract-ok"], r["contract-violation"], r["cost-known"]), (True, None, True))
        self.assertFalse(self.CA.success(r))
        self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["stop-reason"], "refusal")
        r = self.run_chat([{"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}}])
        self.assertEqual((r["ok"], r["status"], r["cost-micro"]), (False, 529, self.worst()))
        self.assertEqual((r["http-status"], r["response-headers"]["request-id"]), (529, "req_mock_1"))
        est = self.CA.prompt_tokens_estimate(self.body())
        r = self.run_chat([{"body": M.reply(input_tokens=est + 1)}])
        self.assertFalse(r["ok"])
        self.assertIn("prompt upper bound", r["contract-violation"])
        self.assertEqual(r["cost-micro"], self.worst())

    def test_a5b_break_test_h1_http_client_errors_after_the_reservation_are_settled(self):
        # break test of #192, H-1: IncompleteRead, BadStatusLine and LineTooLong are not OSError; they escaped chat()
        # after reserve(), leaving the reservation unsettled and the child without a response
        import http.client

        class Stub:
            def __init__(self, exc):
                self.exc, self.calls = exc, 0

            def open(self, req, timeout=None):
                self.calls += 1
                exc = self.exc

                class R:
                    status, headers = 200, {}

                    def read(self, *a):
                        if exc is None:
                            return json.dumps(M.reply()).encode()
                        raise exc

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False
                return R()

        for exc in (http.client.IncompleteRead(b""), http.client.BadStatusLine("x"), http.client.LineTooLong("header"), None):
            with self.subTest(exc=type(exc).__name__):
                # the transport's opener (OPENER_FACTORY, as openrouter.py's): the adapter reads through it
                stub, real = Stub(exc), self.CA.OPENER_FACTORY
                self.CA.OPENER_FACTORY = lambda: stub
                try:
                    r = self.run_chat([{"body": M.reply()}])
                finally:
                    self.CA.OPENER_FACTORY = real
                self.assertEqual(stub.calls, 1)
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["entry"], "settle")
                if exc is None:  # control: the same stub with no error is an ordinary success
                    self.assertTrue(r["ok"])
                    continue
                self.assertEqual((r["ok"], r["cost-micro"]), (False, r["worst-case-micro"]))
                self.assertIn(type(exc).__name__, r["error"])

    def test_a5c_break_test_h2_a_malformed_key_is_refused_unechoed_before_anything_is_reserved(self):
        # break test of #192, H-2: http.client's "Invalid header value b'...'" carried the key into the ledger, the
        # request log and the result; a non-latin-1 key was settled at the worst case as "not valid JSON"
        for key in ("test-dummy-KEYMARK\nsecond", "test-dummy-KEYMARK\r\nx", "test-dummy-KEYMARK\u00e9", "a KEYMARK b"):  # (an environment value cannot hold NUL)
            with self.subTest(key=repr(key)):
                os.environ["ANTHROPIC_API_KEY"] = key
                exc = self.assert_refused_before_anything("malformed")
                self.assertNotIn("KEYMARK", str(exc))
                self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was written")
                self.assertIn("malformed", self.CA.preflight_problem(self.body()) or "")
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY  # control: a well-formed dummy key is sent
        self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])

    def test_a5d_break_test_h8_status_and_provider_are_what_was_observed(self):
        # break test of #192, H-8: status was 200 whenever a document existed and None on an HTTP error, and
        # provider-reported was a constant label; Anthropic's API reports no provider
        r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["status"], r["http-status"], r["provider-reported"], r["transport"]),
                         (200, 200, None, "api.anthropic.com"))
        r = self.run_chat([{"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}}])
        self.assertEqual((r["status"], r["http-status"], r["ok"]), (529, 529, False))

    def test_a5e_owner_decision_a_reply_cut_at_max_tokens_is_incomplete_but_settled_at_its_true_cost(self):
        # owner's decision (2026-12-06): stop_reason "max_tokens" is not a success; record and settle its true cost
        r = self.run_chat([{"body": M.reply(stop_reason="max_tokens", output_tokens=4000)}])
        self.assertEqual((r["ok"], r["contract-ok"], r["contract-violation"]), (False, True, None))
        self.assertIn("max_tokens", r["incomplete"])
        self.assertEqual(r["cost-micro"], 700 * 2 + 4000 * 10)
        self.assertLess(r["cost-micro"], r["worst-case-micro"])
        self.assertFalse(self.CA.success(r))
        settle = self.CA.read_ledger(self.ledger)[-1]
        self.assertEqual((settle["entry"], settle["cost-micro"]), ("settle", 700 * 2 + 4000 * 10))
        self.assertIn("max_tokens", settle["incomplete"])
        r = self.run_chat([{"body": M.reply()}])  # control: end_turn is complete
        self.assertEqual((r["ok"], r["incomplete"]), (True, None))
        self.assertTrue(self.CA.success(r))

    def test_a6_refusals_before_any_reservation_or_request(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        self.assert_refused_before_anything("ANTHROPIC_API_KEY (or Antropic_API) is not set")
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY
        tracked = ROOT / "tools" / "live_billing_qualification.json"
        self.assert_refused_before_anything("billing qualification is not established", qual=tracked)
        msgs = [{"role": "user", "content": "hi"}]
        for over, want in (
                ({"reasoning": {"effort": "low"}}, "unsupported request fields: reasoning"),
                ({"thinking": {"type": "enabled", "budget_tokens": 1024}}, "unsupported request fields: thinking"),
                ({"temperature": 0}, "unsupported request fields: temperature"),
                ({"system": "s"}, "unsupported request fields: system"),
                ({"cache_control": {"type": "ephemeral"}}, "unsupported request fields: cache_control"),
                ({"tools": []}, "unsupported request fields: tools"),
                ({"messages": [{"role": "system", "content": "s"}] + msgs}, "exactly one plain-text user message"),
                ({"messages": [{"role": "user", "content": [{"type": "text", "text": "hi",
                                                             "cache_control": {"type": "ephemeral"}}]}]},
                 "exactly one plain-text user message"),
                ({"model": "claude-sonnet-4-6"}, "no approved Anthropic profile mapping"),
                ({"model": "anthropic/claude-sonnet-5.5"}, "no approved Anthropic profile mapping"),
                ({"max_tokens": 16001}, "output ceiling lacks matching billing qualification")):
            with self.subTest(want=want):
                self.assert_refused_before_anything(want, body=self.body(**over))
        self.assert_refused_before_anything("below the pinned Anthropic rate",
                                            price={"input-per-mtok": 2.0, "output-per-mtok": 9.99})
        # an OpenRouter-account reservation (no "account") inside this user's Anthropic ledger: written with the
        # ledger's own primitives, since both transports' reserve() refuse to put it there
        OR = self.CA.OR
        self.CA.ensure_state_dir()   # else the lock makes the folders above the ledger with this process's umask
        with OR.locked(self.ledger):
            OR._append(self.ledger, OR._verify(self.ledger), {"entry": "reserve", "call-id": "or-1",
                                                              "worst-case-micro": 1000})
        self.assert_refused_before_anything("another account")
        for f in OR.ledger_files(self.ledger):
            f.unlink(missing_ok=True)
        x = self.CA.reserve(self.ledger, 44999000, 45, {})
        self.CA.settle(self.ledger, x, 44999000, {})
        for stop in (45.0, 500.0):
            self.assert_refused_before_anything("stop-at $45.00", stop_at=stop)

    def recorded(self, micro):
        """A fresh Anthropic ledger that holds `micro` microdollars."""
        self.CA.ensure_state_dir()
        for f in self.CA.ledger_files(self.ledger):
            f.unlink(missing_ok=True)
        self.CA.settle(self.ledger, self.CA.reserve(self.ledger, micro, 45, {}), micro, {})

    def test_l1_this_account_has_its_own_limits_and_openrouter_keeps_its(self):
        CA, OR, worst = self.CA, self.CA.OR, self.worst()
        self.assertEqual((CA.STOP_AT_USD, CA.HARD_CAP_USD, CA.STOP_AT_MICRO, CA.HARD_CAP_MICRO), (45, 50, 45_000_000, 50_000_000))
        self.assertEqual((OR.STOP_AT_USD, OR.HARD_CAP_USD, OR.STOP_AT_MICRO, OR.HARD_CAP_MICRO), (4.5, 5, 4_500_000, 5_000_000))
        for micro in (4_600_000, 45_000_000 - worst):      # past OpenRouter's limit, and exactly up to this one
            with self.subTest(sent_at=micro):
                self.recorded(micro)
                self.assertIsNone(CA.budget_problem(self.ledger, worst))
                self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])
        self.log.unlink()
        self.recorded(45_000_000 - worst + 1)
        raised = {"STOP_AT_USD": "900", "HARD_CAP_USD": "900", "HOLDSHORT_STOP_AT_USD": "900"}
        for stop in (45, 45.000001, 50, 1e9):
            with self.subTest(one_microdollar_more=stop), mock.patch.dict(os.environ, raised):
                self.assertIn("stop-at $45.00 (hard cap $50.00)", CA.budget_problem(self.ledger, worst, stop))
                self.assert_refused_before_anything("stop-at $45.00 (hard cap $50.00)", stop_at=stop)
                with self.assertRaisesRegex(CA.BudgetError, r"stop-at \$45\.00"):
                    CA.reserve(self.ledger, worst, stop, {})
        self.assertEqual(CA.stop_micro(0.0000019), 1)      # rounds down; a lower limit stays what it is
        # OpenRouter's edge, on its own ledger
        grok = OR.spend_ledger_path()
        OR.ensure_state_dir()
        OR.reserve(grok, 4_499_999, 1e9, {})
        self.assertIsNone(OR.budget_problem(grok, 1, 1e9))
        self.assertIn("stop-at $4.50 (hard cap $5.00)", OR.budget_problem(grok, 2, 1e9))
        OR.reserve(grok, 1, 1e9, {})
        with self.assertRaisesRegex(OR.BudgetError, r"stop-at \$4\.50"):
            OR.reserve(grok, 1, 1e9, {})

    def test_l2_no_claude_file_uses_a_limit_of_openrouters(self):
        import ast
        theirs = {"STOP_AT_USD", "HARD_CAP_USD", "STOP_AT_MICRO", "HARD_CAP_MICRO", "_stop_micro", "budget_problem", "reserve",
                  "settle", "chat"}
        for path in sorted((ROOT / "hosts" / "claude-anthropic").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Attribute) and node.attr in theirs:
                    owner = node.value.attr if isinstance(node.value, ast.Attribute) else getattr(node.value, "id", None)
                    self.assertNotEqual(owner, "OR", f"{path.name}:{node.lineno} uses openrouter.py's {node.attr}")

    def test_a6b_only_this_users_anthropic_ledger_is_written(self):
        # #188's openrouter.py reserve() and settle() accept only this user's OpenRouter ledger; the Claude transport
        # keeps its own account's ledger the same way: the OpenRouter ledger, another file or a symlink to the
        # Anthropic ledger is refused before anything is reserved, logged or sent
        grok = self.CA.OR.spend_ledger_path()
        link = self.dir / "link.jsonl"
        self.CA.ensure_state_dir()
        link.symlink_to(self.ledger)
        for led, want in ((grok, "real mode keeps one spend ledger per user"),
                          (self.dir / "other.jsonl", "real mode keeps one spend ledger per user"),
                          (link, "symlink")):
            with self.subTest(ledger=led.name):
                self.ledger = led
                self.assert_refused_before_anything(want)
                for f in self.CA.OR.ledger_files(grok) + [self.dir / "other.jsonl"]:
                    self.assertFalse(f.exists(), f"{f} was created")
        for bad in (self.dir / "other.jsonl", grok):
            with self.subTest(direct=bad.name):
                with self.assertRaises(self.CA.LedgerError):
                    self.CA.reserve(bad, 1000, 4.5, {})
                self.assertFalse(bad.exists())
        self.ledger = self.CA.spend_ledger_path()  # control: the Anthropic ledger itself
        self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])

    def test_a9_deadline_and_recheck_refuse_at_openrouters_points_and_send_nothing(self):
        # #188: openrouter.py chat() takes deadline_at and recheck and raises RecheckRefused before anything is sent
        # once the deadline has passed or the recheck fails; the Claude transport must refuse at the same points
        import inspect
        import time as _t
        inspect.signature(self.CA.chat).bind(self.body(), SPRICE, ledger=None, request_log=None, kind=None,
                                             label=None, stop_at=None, deadline_at=None, recheck=None)
        self.assertTrue(issubclass(self.CA.RecheckRefused, self.CA.BudgetError))
        self.assertIs(self.CA.RecheckRefused, self.CA.OR.RecheckRefused)
        # a deadline already passed: refused before anything is reserved, logged or sent
        with self.assertRaises(self.CA.RecheckRefused) as cm:
            self.run_chat([{"body": M.reply()}], deadline_at=_t.monotonic() - 1)
        self.assertIn("deadline had passed before preparing; nothing reserved or sent", str(cm.exception))
        self.assertEqual(self.requests, [])
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was written")
        # a recheck that fails after the reservation: nothing sent, the reservation released at 0
        for recheck, want in ((lambda: "Gate 3 failed at the real time", "Gate 3 failed at the real time; nothing sent"),
                              (lambda: 1 / 0, "recheck before sending failed (ZeroDivisionError"),
                              (lambda: 1, "returned something other than None or a reason"),
                              (lambda: "", "returned something other than None or a reason")):
            with self.subTest(want=want):
                with self.assertRaises(self.CA.RecheckRefused) as cm:
                    self.run_chat([{"body": M.reply()}], recheck=recheck)
                self.assertIn(want, str(cm.exception))
                self.assertEqual(self.requests, [], "a request was sent after a failed recheck")
                last = self.CA.read_ledger(self.ledger)[-1]
                self.assertEqual((last["entry"], last["cost-micro"], last["account"]), ("settle", 0, "anthropic-api"))
                self.assertEqual(self.CA.spent_micro(self.ledger), 0)
        seen = []
        r = self.run_chat([{"body": M.reply()}], recheck=lambda: seen.append(1))  # control: None passes
        self.assertEqual((r["ok"], seen, len(self.requests)), (True, [1], 1))

    def test_a9b_a_ledger_locked_past_the_deadline_refuses_with_nothing_reserved(self):
        import fcntl
        import time as _t
        self.CA.ensure_state_dir()
        fd = os.open(self.ledger.with_name(self.ledger.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            t0 = _t.monotonic()
            with self.assertRaises(self.CA.RecheckRefused) as cm:
                self.run_chat([{"body": M.reply()}], deadline_at=_t.monotonic() + 0.5)
            self.assertLess(_t.monotonic() - t0, 10)
        finally:
            os.close(fd)
        self.assertIn("past the call's deadline", str(cm.exception))
        self.assertEqual(self.requests, [])
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was written")

    def test_a9c_a_reply_dripped_past_the_deadline_ends_there_at_the_worst_case(self):
        # openrouter.py's one deadline for the whole call (coordinator's measured H10): a reply sent a byte at a time
        # never trips a per-read timeout, so the call's sockets are shut down at the deadline
        import socket
        import threading
        import time as _t
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        stop = threading.Event()

        def serve():
            conn, _ = srv.accept()
            try:
                conn.settimeout(5)
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100000\r\n\r\n{")
                while not stop.is_set():
                    conn.sendall(b" ")
                    _t.sleep(0.1)
            except OSError:
                pass
            finally:
                conn.close()
        th = threading.Thread(target=serve, daemon=True)
        th.start()
        endpoint = f"http://127.0.0.1:{srv.getsockname()[1]}"
        try:
            with mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", endpoint):
                q = synthetic_qualification(self.dir / "qual-drip", endpoint)
                t0 = _t.monotonic()
                r = self.CA.chat(self.body(), SPRICE, ledger=self.ledger, request_log=self.log, kind="test", label="t",
                                 qualification_path=q, deadline_at=_t.monotonic() + 1.5)
                took = _t.monotonic() - t0
        finally:
            stop.set()
            srv.close()
        self.assertLess(took, 8, "the dripped reply held the call past its deadline")
        self.assertEqual((r["ok"], r["cost-micro"], r["settled"]), (False, self.worst(), True))
        self.assertIn("deadline", r["error"])
        self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["entry"], "settle")

    def test_a10_settlement_is_never_below_what_the_reply_proves(self):
        # #188's rule for both providers: a refused or truncated reply still books its cost; a reply the adapter
        # refuses (another model, cache usage) books max(worst case, what its readable usage proves); a count above
        # MAX_TOKEN_COUNT proves nothing
        big = 100_000  # each proof above the worst case ($0.055), all of them within the stop-at
        cases = (
            ("another model, usage above the worst case", M.reply(model="claude-opus-5-5", input_tokens=big),
             big * 4 + 900 * 20),  # priced at the dearer of the requested and the reported model's pinned rates
            ("a cache read above the worst case", M.reply(cache_read_input_tokens=big), (700 + big) * 2 + 900 * 10),
            ("a cache write above the worst case", M.reply(cache_creation_input_tokens=big),
             (700 + 2 * big) * 2 + 900 * 10),
            ("another model, an implausible count", M.reply(model="claude-opus-5-5", input_tokens=10 ** 13), None),
            ("another model, usage below the worst case", M.reply(model="claude-opus-5-5"), None))
        for name, doc, proven in cases:
            with self.subTest(name):
                r = self.run_chat([{"body": doc}])
                self.assertEqual((r["ok"], r["identity-ok"], r["cost-known"], r["settled"]), (False, False, False, True))
                want = self.worst() if proven is None else proven
                self.assertEqual(r["cost-micro"], want)
                if proven is not None:
                    self.assertGreater(proven, self.worst())
                    self.assertIn("proves more than the worst case", r["cost-source"])
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], want)
        r = self.run_chat([{"body": M.reply(stop_reason="max_tokens", output_tokens=4000)}])
        self.assertEqual((r["cost-micro"], r["cost-known"]), (700 * 2 + 4000 * 10, True))
        r = self.run_chat([{"body": M.reply()}])  # control
        self.assertEqual((r["cost-known"], r["generation-id"], r["rejection"]), (True, "msg_mock", None))

    def test_a10b_explicit_rejections_and_a_failed_settlement(self):
        def err(etype):
            return {"type": "error", "error": {"type": etype, "message": "x"}}
        for status, body, want in ((429, err("rate_limit_error"), {"status": 429, "error-type": "rate_limit_error"}),
                                   (400, err("invalid_request_error"), {"status": 400,
                                                                        "error-type": "invalid_request_error"}),
                                   (529, err("overloaded_error"), None), (500, err("api_error"), None),
                                   (429, {"detail": "not an error object"}, None)):
            with self.subTest(status=status, body=body):
                r = self.run_chat([{"status": status, "body": body}])
                self.assertEqual((r["status"], r["rejection"], r["response"], r["cost-micro"], r["cost-known"]),
                                 (status, want, None, self.worst(), False))
        with mock.patch.object(self.CA, "settle", side_effect=OSError(28, "No space left on device")):
            r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["settled"], r["ok"], r["cost-known"]), (False, False, False))
        self.assertIn("settlement failed after the call", r["error"])
        self.assertEqual(self.CA.content_of(r["response"]), M.MOCK_TEXT, "the paid reply was lost")
        self.assertFalse(self.CA.success(r))

    def test_a9d_the_send_ignores_proxy_settings_and_refuses_redirects(self):
        # as openrouter.py's opener (and dispatch.py's mock send): never via a proxy from the environment, so the key
        # in x-api-key never transits one; redirects stay refused (the adapter's _NoRedirectHandler)
        import urllib.request
        keys = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
        with mock.patch.dict(os.environ, {k: "http://127.0.0.1:9" for k in keys}):
            opener = self.CA._opener()
        # ProxyHandler({}) replaces urllib's default one, which would read the environment; with no proxies it
        # registers no handler at all
        self.assertEqual([h.proxies for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)], [])
        self.assertTrue(any(isinstance(h, self.CA.DA._NoRedirectHandler) for h in opener.handlers))
        with mock.patch.dict(os.environ, {k: "http://127.0.0.1:9" for k in keys}):
            self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])  # reached the loopback mock, not the "proxy"
        self.assertEqual(len(self.requests), 1)

    def test_a10d_a_rejection_still_books_what_its_body_proves(self):
        # the coordinator's ruling (d): "rejected" for 400/401/402/403/404/413/429, and the ledger still books what the
        # reply proves. openrouter.py's settlement() books an HTTP error at the worst case, or at its readable usage
        # when that proves more (max(worst, proven)); the Claude transport does the same with an error body's usage
        def err(etype, **usage):
            body = {"type": "error", "error": {"type": etype, "message": "x"}}
            if usage:
                body["usage"] = usage
            return body
        big = 100_000  # proves 100,000 x $2/MTok = $0.20, above the worst case ($0.055)
        for status, etype in ((429, "rate_limit_error"), (413, "request_too_large")):
            for usage, want in (({"input_tokens": big, "output_tokens": 10}, big * 2 + 10 * 10),
                                ({"input_tokens": 5, "output_tokens": 1}, None), ({}, None)):
                with self.subTest(status=status, usage=usage):
                    r = self.run_chat([{"status": status, "body": err(etype, **usage)}])
                    self.assertEqual(r["rejection"], {"status": status, "error-type": etype})
                    booked = self.worst() if want is None else want
                    self.assertEqual((r["cost-micro"], r["cost-known"], r["ok"]), (booked, False, False))
                    self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], booked)
                    if want is not None:
                        self.assertGreater(want, self.worst())
                        self.assertIn("proves more than the worst case", r["cost-source"])
        # break test of 91900e9d: only the first ERROR_READ_BYTES of the body were read, so usage behind a long message
        # proved nothing. What is shown, and what counts as a rejection, is no more than before
        cut, proven = self.CA.OR.ERROR_READ_BYTES, 20 * 2 + 10_000 * 10
        for status, etype in ((500, "api_error"), (529, "overloaded_error"), (429, "rate_limit_error")):
            for chars in (13_000, 3_000_000):
                with self.subTest(long=chars, status=status):
                    body = err(etype, input_tokens=20, output_tokens=10_000)
                    body["error"]["message"] = "x" * chars
                    r = self.run_chat([{"status": status, "body": dict(body, id="msg_long", model=SONNET)}])
                    self.assertEqual((r["cost-micro"], r["cost-known"], r["ok"], r["settled"]), (proven, False, False, True))
                    self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], proven)
                    self.assertEqual((r["status"], r["rejection"], r["generation-id"], r["model-reported"]), (status, None, None, None))
        for size, want in ((cut - 1, {"status": 429, "error-type": "rate_limit_error"}), (cut, None)):
            with self.subTest(size=size):
                head = b'{"type":"error","error":{"type":"rate_limit_error","message":"'
                r = self.run_chat([{"status": 429, "raw": head + b"x" * (size - len(head) - 3) + b'"}}'}])
                self.assertEqual((r["rejection"], r["cost-micro"]), (want, self.worst()))
        with mock.patch.object(self.CA, "MAX_REPLY_BYTES", 20_000):  # no further than a reply is read
            body = err("api_error", input_tokens=20, output_tokens=10_000)
            body["error"]["message"] = "x" * 30_000
            self.assertEqual(self.run_chat([{"status": 500, "body": body}])["cost-micro"], self.worst())
        # every status the ruling names is "rejected" in dispatch.py's classification of a Claude decision's record
        D = T.load("grok_dispatch_ca_a10d", "dispatch.py")
        dec = {"profile-provider": "anthropic", "profile-model": SONNET}
        for status in (400, 401, 402, 403, 404, 413, 429):
            with self.subTest(classified=status):
                r = self.run_chat([{"status": status, "body": err("some_error")}])
                self.assertEqual(r["rejection"], {"status": status, "error-type": "some_error"})
                got = D.classify_real(r, dec)
                self.assertEqual((got[0], got[2]), ("rejected", str(status)))
        # openrouter.py's own rule, for the same shape of evidence (status 429, usage proving more than the worst case)
        OR = self.CA.OR
        price = {"input-per-mtok": 2.0, "output-per-mtok": 10.0}
        self.assertEqual(OR.settlement(429, {"usage": {"prompt_tokens": big, "completion_tokens": 10}}, price,
                                       self.worst(), 4000, False)[0], big * 2 + 10 * 10)
        self.assertEqual(OR.settlement(429, None, price, self.worst(), 4000, False)[0], self.worst())

    def test_a10e_a_reply_naming_a_member_twice_is_no_success_and_books_its_largest_usage(self):
        # independent review of b5dcb309, F1: the adapter's plain json.loads kept the last of two "usage" members, so a
        # reply settled at its smaller copy and counted as a success. openrouter.py decodes strictly and books the
        # highest readable copy (#188's R17-4); so must this transport
        head = (b'{"id":"msg_x","type":"message","role":"assistant","model":"claude-sonnet-5-5",'
                b'"content":[{"type":"text","text":"ok"}],')
        D = T.load("grok_dispatch_ca_a10e", "dispatch.py")
        dec = {"profile-provider": "anthropic", "profile-model": SONNET}
        proof = 150000 * 2 + 4000 * 10  # 340,000 micro, above the worst case
        cases = (("usage twice", b'"stop_reason":"end_turn","usage":{"input_tokens":150000,"output_tokens":4000},'
                                 b'"usage":{"input_tokens":1,"output_tokens":1}}', proof),
                 ("usage twice, larger copy last", b'"stop_reason":"end_turn","usage":{"input_tokens":1,"output_tokens":1},'
                                                   b'"usage":{"input_tokens":150000,"output_tokens":4000}}', proof),
                 ("a usage field twice", b'"stop_reason":"end_turn","usage":{"input_tokens":150000,"input_tokens":1,'
                                         b'"output_tokens":4000}}', proof),
                 ("usage twice, both small", b'"stop_reason":"end_turn","usage":{"input_tokens":3,"output_tokens":1},'
                                             b'"usage":{"input_tokens":1,"output_tokens":1}}', None),
                 ("stop_reason twice", b'"stop_reason":"max_tokens","stop_reason":"end_turn",'
                                       b'"usage":{"input_tokens":700,"output_tokens":900}}', None),
                 ("output_tokens twice", b'"stop_reason":"end_turn","usage":{"input_tokens":150000,"output_tokens":4000,'
                                         b'"output_tokens":1}}', proof),
                 ("cache_read_input_tokens twice", b'"stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":'
                                                   b'900,"cache_read_input_tokens":0,"cache_read_input_tokens":150000}}',
                  (700 + 150000) * 2 + 900 * 10),
                 ("cache_creation_input_tokens twice", b'"stop_reason":"end_turn","usage":{"input_tokens":700,'
                                                       b'"output_tokens":900,"cache_creation_input_tokens":150000,'
                                                       b'"cache_creation_input_tokens":0}}',
                  (700 + 2 * 150000) * 2 + 900 * 10),
                 ("content twice", b'"content":[{"type":"text","text":"other"}],"stop_reason":"end_turn",'
                                   b'"usage":{"input_tokens":700,"output_tokens":900}}', None),
                 ("model twice", b'"model":"claude-opus-5-5","stop_reason":"end_turn",'
                                 b'"usage":{"input_tokens":150000,"output_tokens":4000}}', 150000 * 4 + 4000 * 20),
                 ("id twice", b'"id":"msg_y","stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":900}}',
                  None),
                 ("a member twice inside a content block", b'"stop_reason":"end_turn","usage":{"input_tokens":700,'
                                                           b'"output_tokens":900},"z":[{"type":"text","type":"x"}]}', None),
                 ("a NaN", b'"stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":900},"x":NaN}', None),
                 ("an Infinity in usage", b'"stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":Infinity}}',
                  None))
        for name, tail, booked in cases:
            with self.subTest(name):
                r = self.run_chat([{"raw": head + tail}])
                self.assertEqual((r["ok"], r["cost-known"], r["response"]), (False, False, None))
                self.assertEqual(r["cost-micro"], self.worst() if booked is None else booked)
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], r["cost-micro"])
                self.assertIn("not strict JSON", r["error"])
                self.assertIsNone(D.classify_real(json.loads(json.dumps(r)), dec)[0], "a refused reply was classified")
        r = self.run_chat([{"raw": head + b'"stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":900}}'}])
        self.assertEqual((r["ok"], r["cost-micro"]), (True, 700 * 2 + 900 * 10))  # control: the same bytes, once each

    def test_a10f_a_refused_reply_is_read_member_by_member_for_its_usage(self):
        # second review of b5dcb309..39e95499, R2: the evidence was read with one plain json.loads of the whole body, so
        # a duplicate usage next to a 5000-digit integer, a \\xff byte in the text or a trailing "}" proved nothing and
        # booked the worst case. It is now read as openrouter.py reads evidence: the encoding json.loads would detect,
        # errors replaced, integers too long to be a measurement read as unknown, top-level members one at a time
        proof = 150000 * 2 + 4000 * 10  # 340,000 micro; the worst case is 55,215
        dup = b'"usage":{"input_tokens":150000,"output_tokens":4000},"usage":{"input_tokens":1,"output_tokens":1}'
        text = b'"content":[{"type":"text","text":"ok"}]'
        head = b'{"id":"msg_x","type":"message","role":"assistant","model":"claude-sonnet-5-5","stop_reason":"end_turn",'
        cases = (("a 5000-digit integer after the usage", head + text + b"," + dup + b',"n":' + b"1" * 5000 + b"}"),
                 ("a 5000-digit integer before the usage", head + b'"n":' + b"1" * 5000 + b"," + text + b"," + dup + b"}"),
                 ("a \\xff byte in the text", head + b'"content":[{"type":"text","text":"ok\xff"}],' + dup + b"}"),
                 ("a trailing brace", head + text + b"," + dup + b"}}"),
                 ("a duplicate usage alone", head + text + b"," + dup + b"}"),
                 ("all three at once", head + b'"content":[{"type":"text","text":"\xff"}],"n":' + b"9" * 5000 + b","
                  + dup + b"}}"))
        for name, raw in cases:
            with self.subTest(name):
                r = self.run_chat([{"raw": raw}])
                self.assertEqual((r["ok"], r["cost-known"], r["response"]), (False, False, None))
                self.assertEqual(r["cost-micro"], proof)
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], proof)
        # what comes before an unreadable member still counts; nothing after it is guessed
        r = self.run_chat([{"raw": head + text + b"," + dup + b',"x":[1,}'}])
        self.assertEqual(r["cost-micro"], proof)
        r = self.run_chat([{"raw": head + b'"x":[1,},' + dup + b"}"}])
        self.assertEqual(r["cost-micro"], self.worst())

    def test_a10h_a_refused_reply_books_the_cache_writes_its_breakdown_proves(self):
        # review of df02b82e: usage.cache_creation (the cache writes by lifetime) was ignored, so a refused reply that
        # gave the breakdown without the total, or with a smaller one, booked the worst case though it proved more.
        # The writes are the higher of the total and the sum of the parts, each part at its highest valid copy
        def raw(usage):
            return ('{"id":"msg_x","type":"message","role":"assistant","model":"claude-sonnet-5-5","content":[],'
                    '"stop_reason":"end_turn","usage":{"input_tokens":700,"output_tokens":900' + usage + "}}").encode()

        def cost(writes):
            return (700 + 2 * writes) * 2 + 900 * 10
        parts = ',"cache_creation":{"ephemeral_5m_input_tokens":%s,"ephemeral_1h_input_tokens":%s}'
        total = ',"cache_creation_input_tokens":%s'
        cases = (("one part, no total", ',"cache_creation":{"ephemeral_1h_input_tokens":50000}', 50000),
                 ("two parts, no total", parts % (20000, 30000), 50000),
                 ("a total of 0", total % 0 + parts % (0, 50000), 50000),
                 ("a total below the parts", parts % (20000, 30000) + total % 7, 50000),
                 ("a total above the parts", total % 50000 + parts % (1, 2), 50000),
                 ("each part's highest copy", parts % (20000, 1) + parts % (1, 30000), 50000),
                 ("a part named twice", ',"cache_creation":{"ephemeral_1h_input_tokens":50000,'
                                        '"ephemeral_1h_input_tokens":1}', 50000),
                 ("invalid parts beside a valid one", parts % ('"x"', 50000), 50000),
                 ("only invalid parts", parts % ("true", -5), None),
                 ("not an object", ',"cache_creation":[50000]', None))
        for name, usage, writes in cases:
            with self.subTest(name):
                r = self.run_chat([{"raw": raw(usage)}])
                want = self.worst() if writes is None else cost(writes)
                self.assertEqual((r["ok"], r["cost-known"], r["cost-micro"]), (False, False, want))
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], want)
        self.assertGreater(cost(50000), self.worst())
        # valid parts whose sum passes MAX_TOKEN_COUNT still prove that much; a part above it proves nothing
        top = self.CA.OR.MAX_TOKEN_COUNT
        for usage, want in ((parts % (top, top), top), (parts % (top + 1, 5), 5)):
            self.assertEqual(self.CA._usage_evidence(raw(usage))["usage"]["cache_creation_input_tokens"], want)

    def test_a10g_a_number_too_large_to_be_finite_is_no_reply(self):
        # second review, R3: strict_loads reads 1e400 as float("inf"), and the keep check's json.dumps allowed it, so the
        # reply was ok=True with an infinity in it, and dispatch.py's record (written with Infinity) then failed its
        # own strict read: the paid answer was lost. Such a reply is refused, and settled at max(worst, proven)
        D = T.load("grok_dispatch_ca_a10g", "dispatch.py")
        head = (b'{"id":"msg_x","type":"message","role":"assistant","model":"claude-sonnet-5-5",'
                b'"content":[{"type":"text","text":"ok"}],"stop_reason":"end_turn",')
        usage = b'"usage":{"input_tokens":150000,"output_tokens":4000}'
        for name, tail in (("1e400", b',"x":1e400}'), ("-1e400", b',"x":-1e400}'),
                           ("nested", b',"a":[{"b":{"c":1E400}}]}'), ("in a content block", b'}'),
                           ("as a usage count", None)):
            with self.subTest(name):
                if name == "in a content block":
                    raw = head.replace(b'"text":"ok"', b'"text":"ok","w":1e999') + usage + tail
                elif name == "as a usage count":
                    raw = head + b'"usage":{"input_tokens":150000,"output_tokens":4000,"cache_read_input_tokens":1e400}}'
                else:
                    raw = head + usage + tail
                r = self.run_chat([{"raw": raw}])
                self.assertEqual((r["ok"], r["response"], r["cost-known"]), (False, None, False))
                self.assertIn("not strict JSON", r["error"])
                self.assertEqual(r["cost-micro"], 150000 * 2 + 4000 * 10)  # the readable usage still proves its cost
                record = D._real_record_bytes(r)  # what the child writes: a strict record the parent can read back
                self.assertIsInstance(D._strict_json(record.decode("utf-8")), dict)
        r = self.run_chat([{"raw": head + b'"usage":{"input_tokens":700,"output_tokens":900},"x":1e300}'}])
        self.assertTrue(r["ok"])  # control: a large but finite number is a number

    def test_a10c_a_refused_reply_names_its_cause(self):
        # the coordinator's ruling (b): a reply the adapter refuses stays unresolved; its reason must say why, so a
        # person knows what to do
        for doc, want in ((M.reply(model="claude-opus-5-5"), "model reported 'claude-opus-5-5', requested 'claude-sonnet-5-5'"),
                          (M.reply(cache_read_input_tokens=512), "cache usage reported: 512 cache-read / 0 cache-write tokens"),
                          (M.reply(cache_creation_input_tokens=64), "cache usage reported: 0 cache-read / 64 cache-write tokens"),
                          (M.reply(cache_creation={"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 4}),
                           "cache usage reported: 0 cache-read / 7 cache-write tokens"),
                          (M.reply(cache_read_input_tokens=None), "cache usage reported: None cache-read / 0 cache-write")):
            with self.subTest(want=want):
                r = self.run_chat([{"body": doc}])
                self.assertFalse(r["ok"])
                self.assertIn(want, r["error"])
                self.assertIn(want, r["contract-violation"])
                self.assertIn(want, self.CA.read_ledger(self.ledger)[-1]["error"])

    def test_a11_a_missing_or_unusable_price_file_refuses_before_anything_is_booked(self):
        # the coordinator on the port: tools/prices-3.json missing, unreadable, garbage or without the model raised a
        # bare OSError (or KeyError) out of chat(); it must refuse with nothing reserved, logged or sent
        good = (ROOT / "tools" / "prices-3.json").read_bytes()
        doc = json.loads(good)
        no_model = dict(doc, profiles={k: v for k, v in doc["profiles"].items() if k != "cloud-S"})
        no_rate = dict(doc, profiles=dict(doc["profiles"], **{"cloud-S": {"model": "Claude Sonnet 5.5"}}))
        (self.dir / "a-directory").mkdir()
        cases = (("missing", self.dir / "nowhere.json", None, "tools/prices-3.json unreadable"),
                 ("unreadable", self.dir / "a-directory", None, "tools/prices-3.json unreadable"),
                 ("garbage", b"\x00not json{", True, "tools/prices-3.json is not a JSON price document"),
                 ("not an object", b"[1, 2]", True, "tools/prices-3.json is not a JSON price document"),
                 ("without the model", json.dumps(no_model).encode(), True, "is not priced in tools/prices-3.json"),
                 ("without its rates", json.dumps(no_rate).encode(), True, "is not priced in tools/prices-3.json"),
                 ("other bytes", b"{}", False, "not the pinned revision"))
        for name, src, pin, want in cases:
            with self.subTest(name):
                path = src
                if isinstance(src, bytes):
                    path = self.dir / f"prices-{name.replace(' ', '-')}.json"
                    path.write_bytes(src)
                sha = hashlib.sha256(path.read_bytes()).hexdigest() if pin else self.CA.PRICES_SHA256
                with mock.patch.object(self.CA, "PRICES_PATH", path), mock.patch.object(self.CA, "PRICES_SHA256", sha):
                    exc = self.assert_refused_before_anything(want)
                    self.assertNotIsInstance(exc, OSError)
                    self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "a reservation was booked")
                    # the parent's checks refuse the same way, never with a bare exception
                    self.assertIn(want, self.CA.snapshot_problem({SONNET: SPRICE}, SONNET) or "")
                    self.assertIn(want, self.CA.live_price_problem(SONNET, SPRICE) or "")
                    self.assertIn(want, self.CA.preflight_problem(self.body(), price=SPRICE) or "")
                    with self.assertRaises(self.CA.BudgetError):
                        self.CA.plan(SONNET, 512)
        self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])  # control: the pinned file

    def test_a11b_a_failure_pricing_a_reply_after_the_send_settles_at_the_worst_case(self):
        # nothing reads the price file after the send (the rates are read once, before the reservation); should
        # pricing the reply fail anyway, the call settles at the worst case, never with a bare exception
        real = self.CA.pinned_rates
        calls = []

        def flaky(model, tokens, prices=None):
            calls.append(tokens)
            if len(calls) > 1:  # the first call prices the reservation's tier; any later one is the reply's
                raise KeyError("input_rate_per_mtok")
            return real(model, tokens, prices)
        with mock.patch.object(self.CA, "pinned_rates", flaky):
            r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["ok"], r["cost-micro"], r["settled"], r["cost-known"]), (False, self.worst(), True, False))
        self.assertIn("pricing the reply failed", r["cost-source"])
        self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], self.worst())

    def expire(self, qual: Path):
        """Make the billing qualification lapse now (the adapter re-reads it before every real operation)."""
        doc = json.loads(qual.read_text())
        doc["expires_at"] = time.time() - 1
        qual.write_text(json.dumps(doc))

    def test_a12_a_qualification_that_lapses_before_the_connection_releases_and_sends_nothing(self):
        # independent review of b5dcb309, F2: the adapter re-validates the qualification inside complete(), before any
        # HTTP; its refusal there was booked at the worst case and left the dispatch unresolved. A lapse at any point
        # up to the connection releases the reservation (settled at 0) and raises RecheckRefused, nothing sent
        CA = self.CA
        real_reserve, real_write, real_post = CA.reserve, CA.OR._write_log, CA.DA._post
        for point in ("after the reservation", "after the pre-send log line", "in the recheck",
                      "after the adapter's own checks, as it builds the request"):
            with self.subTest(point):
                qual = synthetic_qualification(self.dir / f"qual-{point[:12].replace(' ', '-')}", "http://unused")
                patches, recheck = [], None
                if point == "after the reservation":
                    patches.append(mock.patch.object(CA, "reserve", lambda *a, **k: (real_reserve(*a, **k), self.expire(qual))[0]))
                elif point == "after the pre-send log line":
                    def write(fd, entry, _q=qual):
                        real_write(fd, entry)
                        if entry.get("method") == "POST":
                            self.expire(_q)
                    patches.append(mock.patch.object(CA.OR, "_write_log", write))
                elif point == "in the recheck":
                    recheck = lambda _q=qual: self.expire(_q)
                else:
                    patches.append(mock.patch.object(CA.DA, "_post", lambda *a, **k: (self.expire(qual), real_post(*a, **k))[1]))
                with contextlib.ExitStack() as stack:
                    for pt in patches:
                        stack.enter_context(pt)
                    with M.MockAnthropic([{"body": M.reply()}]) as mk, \
                            mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
                        doc = json.loads(qual.read_text())
                        doc["endpoint"] = mk.endpoint
                        qual.write_text(json.dumps(doc))
                        with self.assertRaises(CA.RecheckRefused) as cm:
                            CA.chat(self.body(), SPRICE, ledger=self.ledger, request_log=self.log, kind="test", label="t",
                                    qualification_path=qual, recheck=recheck)
                        self.assertEqual(mk.requests, [], "a request was sent after the qualification lapsed")
                self.assertIn("nothing sent", str(cm.exception))
                last = CA.read_ledger(self.ledger)[-1]
                self.assertEqual((last["entry"], last["cost-micro"]), ("settle", 0))
                self.assertEqual(CA.spent_micro(self.ledger), 0)

    def test_a12b_nothing_is_released_once_the_connection_may_have_carried_bytes(self):
        # the other side of F2: a lapse or a refusal after the connection was opened settles at the worst case, never 0
        CA = self.CA

        class Opened:
            def __init__(self, then):
                self.then, self.calls = then, 0

            def open(self, req, timeout=None):
                self.calls += 1
                self.then()
        qual_box = {}
        cases = (("the qualification lapses as the connection opens, then the connection drops",
                  lambda: (self.expire(qual_box["q"]), (_ for _ in ()).throw(ConnectionResetError(104, "reset")))),
                 ("an HTTP refusal after the send", lambda: (_ for _ in ()).throw(
                     __import__("urllib.error").error.HTTPError("http://x", 500, "x", {}, None))),
                 ("a timeout after the send", lambda: (_ for _ in ()).throw(TimeoutError("timed out"))))
        for name, then in cases:
            with self.subTest(name):
                stub = Opened(then)
                real = CA.OPENER_FACTORY
                CA.OPENER_FACTORY = lambda: stub
                try:
                    with M.MockAnthropic([]) as mk, mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
                        qual_box["q"] = synthetic_qualification(self.dir / f"qual-b-{stub.calls}-{len(name)}", mk.endpoint)
                        r = CA.chat(self.body(), SPRICE, ledger=self.ledger, request_log=self.log, kind="test",
                                    label="t", qualification_path=qual_box["q"])
                finally:
                    CA.OPENER_FACTORY = real
                self.assertEqual(stub.calls, 1)
                self.assertEqual((r["ok"], r["cost-micro"], r["settled"]), (False, self.worst(), True))
                self.assertEqual(CA.read_ledger(self.ledger)[-1]["cost-micro"], self.worst())

    # a long dummy key, built at run time (no key-shaped literal in the source): 100 visible ASCII characters
    LONG_KEY = "test-dummy-long-" + "".join("abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"[(i * 7 + 3) % 57]
                                            for i in range(84))

    def assert_no_key_window(self, key, texts, width=8):
        """No substring of the key of `width` or more characters (any case) appears in any of texts."""
        windows = {key[i:i + width].lower() for i in range(len(key) - width + 1)}
        for name, text in texts.items():
            low = text.lower()
            found = [w for w in windows if w in low]
            self.assertEqual(found[:3], [], f"{len(found)} {width}-character pieces of the key in {name}")

    def keyed(self, key, body=None, headers=None):
        """chat() with this key, answered by `body` with these response headers: (result, every file and the record)."""
        for f in [*self.CA.ledger_files(self.ledger), self.log]:
            f.unlink(missing_ok=True)
        payload = json.dumps(body if body is not None else M.reply()).encode()

        class Reply(io.BytesIO):
            status = 200

            def __init__(self):
                super().__init__(payload)
                self.headers = headers or {}

        class Opener:
            def open(self, req, timeout=None):
                return Reply()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}), mock.patch.object(self.CA, "OPENER_FACTORY", Opener):
            r = self.chat_at("http://127.0.0.1:9", "keyed")  # never connected: Opener answers
        return r, {"ledger": self.ledger.read_text(), "request log": self.log.read_text(), "record": json.dumps(r)}

    def test_a23_a_text_that_is_put_together_is_scrubbed_as_a_whole(self):
        # GPT review of 69e6a613, P1: the fixed start of a header's name was left out of the scrub, so a piece of the key
        # that began in it stayed. The same for a key that the text blocks of a reply give only together
        for start, shown in (("ratelimit-weekly-left", "anthropic-[REDACTED]"), ("limit-weekly", "anthropic-rate[REDACTED]-left"),
                             ("t-weekly-left", "anthropic-ratelimi[REDACTED]")):
            key = "test-dummy_" + start + "_" + self.LONG_KEY[16:]
            r, files = self.keyed(key, headers={"anthropic-ratelimit-weekly-left": "9", "request-id": "req_1"})
            self.assert_no_key_window(key, files)
            self.assertEqual(r["response-headers"], {shown: "9", "request-id": "req_1"})
        r, files = self.keyed(self.LONG_KEY, headers={"anthropic-ratelimit-tokens-remaining": "9"})
        self.assertEqual(r["response-headers"], {"anthropic-ratelimit-tokens-remaining": "9"})
        key, D = self.LONG_KEY, T.load("grok_dispatch_ca_a23", "dispatch.py")
        for parts in ((key[:50], key[50:]), ("a" + key[:7], *key[7:-1], key[-1] + "z"), (key, key[:9], key[9:].upper())):
            thinking = {"type": "thinking", "thinking": "t", "signature": "s"}
            r, files = self.keyed(key, {**M.reply(), "content": [thinking, *({"type": "text", "text": t} for t in parts)]})
            text = D.anthropic_view(r["response"])[1]
            self.assertEqual(text, re.sub(re.escape(key), "[REDACTED]", "".join(parts), flags=re.I))
            self.assertEqual((self.CA.content_of(r["response"]), r["response"]["content"][0], r["ok"]), (text, thinking, True))

    def test_a24_the_scrub_loses_no_member_and_changes_no_decision(self):
        # GPT review of 69e6a613, P2: two names that are equal after the scrub overwrote each other, and success, stop
        # reason and cost were read from the scrubbed reply
        key, D = self.LONG_KEY, T.load("grok_dispatch_ca_a24", "dispatch.py")
        dec = {"decision-sha256": "e" * 64, "task-id": "general-task", "profile-provider": "anthropic", "profile-model": SONNET}
        same = {key[:20]: 1, key[30:50]: {key[2:12]: 2, key[60:75]: 3, "[REDACTED]": 4}, "[REDACTED]": 5, "[REDACTED] (2)": 6}

        def leaves(x):
            return [n for v in x.values() for n in (leaves(v) if isinstance(v, dict) else [v])]
        r, files = self.keyed(key, {**M.reply(), **same, "more": same}, headers={f"anthropic-ratelimit-{key[:20]}": "1", f"anthropic-ratelimit-{key[30:50]}": "2"})
        self.assert_no_key_window(key, files)
        self.assertEqual(sorted(leaves({k: v for k, v in r["response"].items() if k not in M.reply()})), sorted([*range(1, 7)] * 2))
        self.assertEqual(sorted(r["response-headers"].values()), ["1", "2"])
        self.assertEqual((r["ok"], r["cost-known"], D.classify_real(r, dec)[0]), (True, True, "completed"))
        piece = key[16:56].lower()  # in 30,000 ways of upper and lower case: all one name after the scrub
        at = [i for i, c in enumerate(piece) if c.isalpha()][:15]
        many = {"".join(c.upper() if i in at and n >> at.index(i) & 1 else c for i, c in enumerate(piece)): n for n in range(30_000)}
        self.assertEqual(len(many), 30_000)
        t0 = time.monotonic()
        r, _ = self.keyed(key, {**M.reply(), "many": many})
        self.assertLess(time.monotonic() - t0, 10)  # nothing between the paid call and its settlement grows with the square
        self.assertEqual((len(r["response"]["many"]), sum(r["response"]["many"].values())), (len(many), sum(many.values())))
        plain, _ = self.keyed(ADUMMY)
        read = ("id", "type", "role", "model", "content", "stop_reason", "usage", "error", "message", "assistant", "end_turn",
                "input_tokens", "output_tokens", "text", "cache_creation_input_tokens", "cache_read_input_tokens", SONNET)
        for word in read:  # a key that holds a name or a value that a decision reads, and members that collide beside it
            for over, want in (({}, (True, "completed")), ({"error": {"type": "x"}}, (False, None)),
                               ({"stop_reason": "max_tokens"}, (False, "length"))):
                with self.subTest(word=word, over=over):
                    r, _ = self.keyed(f"test-dummy-{word}-{key[16:]}", {**M.reply(), **same, **over})
                    self.assertEqual((r["ok"], D.classify_real(r, dec)[0]), want)
                    self.assertEqual([r[k] for k in ("cost-micro", "cost-known", "prompt-tokens", "completion-tokens", "identity-ok")],
                                     [plain[k] for k in ("cost-micro", "cost-known", "prompt-tokens", "completion-tokens", "identity-ok")])
                    self.assertEqual({k: r["response"].get(k) for k in ("type", "role", "content", "usage")},
                                     {k: M.reply()[k] for k in ("type", "role", "content", "usage")})
        r, _ = self.keyed("error", {**M.reply(), "error": {"type": "x"}})  # shorter than any piece: the whole key is a member's name
        self.assertEqual((r["ok"], D.classify_real(r, dec)[0]), (False, None))

    def test_a13b_a_long_or_odd_stop_reason_is_bounded_and_never_a_success(self):
        for stop, shown in (("tool_use", "tool_use"), (None, None), ("s" * 5000, "s" * 200), (["end_turn"], "['end_turn']"),
                            (["x" * 5000], "['" + "x" * 198), (7, "7")):
            with self.subTest(str(stop)[:20]):
                r = self.run_chat([{"body": M.reply(stop_reason=stop)}])
                self.assertEqual((r["ok"], r["stop-reason"], r["cost-micro"], r["cost-known"]), (False, shown, 10400, True))
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["stop-reason"], shown)
                self.assertEqual(r["response"]["stop_reason"], stop)  # the record keeps the raw value
        # the reply's own fixed words are never taken for a piece of the key: a paid reply stays a success
        os.environ["ANTHROPIC_API_KEY"] = "dummy-end_turn-input_tokens-assistant-claude-sonnet-5-5"
        r = self.run_chat([{"body": M.reply()}])
        self.assertEqual((r["ok"], r["stop-reason"], r["cost-micro"], r["response"]["model"], r["response"]["role"]),
                         (True, "end_turn", 10400, SONNET, "assistant"))

    def test_a13_no_piece_of_the_key_reaches_a_file_however_the_reply_disguises_it(self):
        # final review, F1: _refusal_cause cut the reported model (200 characters) and a non-int count (repr()[:40])
        # before the scrub, so a reply carrying the key past a cut point left part of it in the error text, the ledger,
        # the request log and the child record. Every provider-derived text is scrubbed whole, then cut
        import contextlib
        import http.client
        import io
        key = self.LONG_KEY
        self.assertEqual(len(key), 100)
        os.environ["ANTHROPIC_API_KEY"] = key
        D = T.load("grok_dispatch_ca_a13", "dispatch.py")
        dec = {"decision-sha256": "e" * 64, "task-id": "general-task", "profile-provider": "anthropic",
               "profile-model": SONNET}
        esc = "\\u%04x" % ord(key[0]) + key[1:]  # the key's first character as a JSON escape: decoded, it is the key
        u = {"input_tokens": 700, "output_tokens": 900}
        head = '{"id":"msg_x","type":"message","role":"assistant","content":[{"type":"text","text":"ok"}],' \
               '"stop_reason":"end_turn",'

        def raw(**members):
            return (head + ",".join(f'"{k}":{v}' for k, v in members.items()) + "}").encode()
        cases = (
            ("the key past the model cut", raw(model=json.dumps("p" * 150 + key), usage=json.dumps(u))),
            ("the key as a cache count", raw(model=json.dumps(SONNET),
                                             usage=json.dumps(dict(u, cache_read_input_tokens=key)))),
            ("the key as a cache count, past the repr cut", raw(model=json.dumps(SONNET), usage=json.dumps(
                dict(u, cache_creation_input_tokens="q" * 20 + key)))),
            ("the key in a JSON escape", raw(model='"' + "p" * 150 + esc + '"', usage=json.dumps(u))),
            ("the key in upper case", raw(model=json.dumps("p" * 150 + key.upper()), usage=json.dumps(u))),
            ("the key straddling the id cut", raw(model=json.dumps("claude-opus-5-5"), id=json.dumps("i" * 180 + key),
                                                  usage=json.dumps(u))),
            ("a kept reply echoing the key", raw(model=json.dumps(SONNET), usage=json.dumps(u)).replace(
                b'"text":"ok"', ('"text":"' + key.swapcase() + " and " + key + '"').encode())),
            # review of df02b82e: a kept reply's metadata lost only the whole key, so a piece of it in the stop_reason
            # (or in a name inside usage, or any other member but the content) reached every file and the report
            *((f"a kept reply with {what}", raw(model=json.dumps(SONNET), usage=json.dumps(u)).replace(
                b'"stop_reason":"end_turn"', b'"stop_reason":' + json.dumps(stop).encode()))
              for what, stop in (("a piece as its stop_reason", key[3:63]),
                                 ("a piece in another case as its stop_reason", key[3:63].swapcase()),
                                 ("a piece past the stop_reason cut", "s" * 190 + key),
                                 ("a piece in a stop_reason that is a list", ["x", {key[5:40]: key[40:80]}]))),
            ("a piece as a name in usage.cache_creation", raw(model=json.dumps(SONNET), usage=json.dumps(
                dict(u, cache_creation={key[10:60]: 0})))),
            ("a piece as a name in usage.server_tool_use", raw(model=json.dumps(SONNET), usage=json.dumps(
                dict(u, server_tool_use={key[10:60]: 0})))),
            ("a piece in stop_sequence and in an unknown member", raw(
                model=json.dumps(SONNET), usage=json.dumps(u), stop_sequence=json.dumps(key[10:60]),
                **{key[50:90]: json.dumps([key[1:30]])})),
            ("a rejection naming a piece of it", None),
            ("a status line holding it, past the 4096 cut", "status"),
            ("a header holding it", "header"))
        for n, (name, body) in enumerate(cases):
            with self.subTest(name):
                for f in [*self.CA.ledger_files(self.ledger), self.log]:  # each case on fresh files
                    f.unlink(missing_ok=True)
                stub = None
                if body == "status":
                    class Bad:
                        def open(self, req, timeout=None):
                            raise http.client.BadStatusLine("x" * 4060 + key)  # the 4096 cut falls inside it
                    stub = Bad()
                elif body == "header":
                    payload = json.dumps(M.reply()).encode()

                    class R:
                        status, headers = 200, {"request-id": "req-" + key, "anthropic-ratelimit-x": key[5:70]}

                        def read(self, *a):
                            return payload

                        def __enter__(self):
                            return self

                        def __exit__(self, *a):
                            return False

                    class Hdr:
                        def open(self, req, timeout=None):
                            return R()
                    stub = Hdr()
                real = self.CA.OPENER_FACTORY
                if stub is not None:
                    self.CA.OPENER_FACTORY = lambda: stub
                try:
                    if body is None:
                        r = self.run_chat([{"status": 429, "body": {"type": "error",
                                                                    "error": {"type": key[3:63], "message": key}}}])
                    else:
                        r = self.run_chat([{"raw": body}] if isinstance(body, bytes) else [{"body": M.reply()}])
                finally:
                    self.CA.OPENER_FACTORY = real
                st = self.dir / f"report-{n}"
                priv = st / "dispatch-a13"
                priv.mkdir(parents=True, mode=0o700)
                (priv / "response.json").write_bytes(D._real_record_bytes(r))
                os.chmod(priv / "response.json", 0o600)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    D.report_real(SimpleNamespace(state_dir=st), 0, priv / "response.json", dec)
                files = {"ledger": self.ledger.read_text(), "request log": self.log.read_text(),
                         "classification": repr(D.classify_real(r, dec)),
                         "record": json.dumps(r), "record file": (priv / "response.json").read_text(),
                         "report": out.getvalue(),
                         **{f.name: f.read_text(errors="replace") for f in st.glob("response-content*")}}
                self.assert_no_key_window(key, files)
        os.environ["ANTHROPIC_API_KEY"] = ADUMMY

    def chat_at(self, endpoint, tag, **kw):
        """One chat() against a server of the test's own at endpoint (loopback)."""
        with mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", endpoint):
            q = synthetic_qualification(self.dir / f"qual-{tag}", endpoint)
            return self.CA.chat(self.body(), SPRICE, ledger=self.ledger, request_log=self.log, kind="test", label="t",
                                qualification_path=q, **kw)

    def test_a14_a_broken_connection_is_never_sent_twice_and_settles_at_the_worst_case(self):
        # the request went out and the connection broke: the call may have been billed, so it is never repeated, and it
        # is booked at the worst case. A real socket: urllib, http.client and the adapter are all in the path
        import socket
        import struct
        import threading
        head = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 500\r\n\r\n"
        cases = (("closed before any answer", b"", False), ("reset before any answer", b"", True),
                 ("closed inside the status line", b"HTTP/1.1 2", False), ("closed inside the headers", head[:40], False),
                 ("closed after the headers", head, False), ("closed inside the body", head + b'{"id":"msg_x"', False),
                 ("no HTTP at all", b"\x15\x03\x01\x00\x02\x02\x46", False),
                 ("silent until the deadline", None, False))
        for n, (name, answer, reset) in enumerate(cases):
            with self.subTest(name):
                srv = socket.socket()
                srv.bind(("127.0.0.1", 0))
                srv.listen(8)
                got, stop = [], threading.Event()

                def serve():
                    while True:
                        try:
                            conn, _ = srv.accept()
                        except OSError:
                            return
                        conn.settimeout(5)
                        data = b""
                        with contextlib.suppress(OSError):
                            while b"\r\n\r\n" not in data or not data.endswith(b"}"):
                                piece = conn.recv(65536)
                                if not piece:
                                    break
                                data += piece
                        got.append(data)
                        with contextlib.suppress(OSError):
                            if answer is None:
                                stop.wait(10)
                            else:
                                conn.sendall(answer)
                            if reset:
                                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                        conn.close()
                threading.Thread(target=serve, daemon=True).start()
                try:
                    kw = {"deadline_at": time.monotonic() + 1.5} if answer is None else {}
                    r = self.chat_at(f"http://127.0.0.1:{srv.getsockname()[1]}", f"cut-{n}", **kw)
                    time.sleep(0.2)  # a second attempt would arrive now
                finally:
                    stop.set()
                    srv.close()
                self.assertEqual(sum(d.startswith(b"POST /v1/messages ") for d in got), 1, "not sent exactly once")
                self.assertEqual(len(got), 1)
                self.assertEqual((r["ok"], r["cost-known"], r["settled"], r["cost-micro"]), (False, False, True, self.worst()))
                last = self.CA.read_ledger(self.ledger)[-2:]
                self.assertEqual([(e["entry"], e.get("cost-micro")) for e in last], [("reserve", None), ("settle", self.worst())])
                for text in (json.dumps(r), self.ledger.read_text(), self.log.read_text()):
                    self.assertNotIn(ADUMMY, text)

    def test_a15_the_cap_holds_with_several_processes_at_once(self):
        # eight processes, one Anthropic ledger, room for three worst cases: exactly three calls go out
        code = GUARD + """
import importlib.util, os, sys, time
from pathlib import Path
from unittest import mock
spec = importlib.util.spec_from_file_location("ca_child", sys.argv[1])
CA = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CA)
CA.OR.TEST_STATE_ROOT = Path(sys.argv[2])
body = {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000}
Path(sys.argv[3] + ".ready").touch()
while not os.path.exists(sys.argv[4]):
    time.sleep(0.005)
with mock.patch.object(CA.DA, "APPROVED_ENDPOINT", sys.argv[5]):
    try:
        r = CA.chat(body, {"input-per-mtok": 2.0, "output-per-mtok": 10.0}, ledger=CA.spend_ledger_path(),
                    request_log=Path(sys.argv[3] + ".log"), kind="test", label="t", stop_at=float(sys.argv[6]),
                    qualification_path=Path(sys.argv[7]))
        print("SENT", r["status"], r["cost-micro"])
    except CA.BudgetError as exc:
        print("REFUSED", exc)
"""
        n, fit, worst = 8, 3, self.worst()
        stop_at, go = (fit * worst + worst // 2) / 1e6, self.dir / "go"
        busy = {"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}}  # books the worst case
        with M.MockAnthropic([busy] * n) as mk:
            q = synthetic_qualification(self.dir / "qual-procs", mk.endpoint)
            procs = [subprocess.Popen([sys.executable, "-c", code, str(CLAUDE / "claude_anthropic.py"),
                                       str(self.dir / "state-root"), str(self.dir / f"child-{i}"), str(go), mk.endpoint,
                                       repr(stop_at), str(q)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for i in range(n)]
            try:
                end = time.monotonic() + 60
                while not all((self.dir / f"child-{i}.ready").exists() for i in range(n)):
                    self.assertLess(time.monotonic(), end, "the processes did not start")
                    self.assertTrue(all(p.poll() is None for p in procs), "a process ended early")
                    time.sleep(0.01)
                go.touch()
                out = [p.communicate(timeout=60) for p in procs]
            finally:
                for p in procs:
                    if p.poll() is None:
                        p.kill()
                        p.communicate()
            sent = len(mk.requests)
        texts = [o for o, _ in out]
        self.assertEqual([e for _, e in out], [""] * n)
        self.assertEqual((sum(x.startswith("SENT 529") for x in texts), sum(x.startswith("REFUSED") for x in texts), sent),
                         (fit, n - fit, fit), texts)
        entries = self.CA.read_ledger(self.ledger)  # reads and verifies the chain
        self.assertEqual(sorted(e["entry"] for e in entries), ["reserve"] * fit + ["settle"] * fit)
        self.assertEqual(self.CA.spent_micro(self.ledger), fit * worst)
        self.assertTrue(all("stop-at" in x for x in texts if x.startswith("REFUSED")), texts)

    def test_a16_a_usage_field_that_is_no_count_is_no_success_and_books_the_worst_case(self):
        missing = object()
        odd = (missing, None, -1, "700", 700.0, True, [700], {"n": 700})
        cases = [(f"{f} = {'missing' if v is missing else repr(v)}", f, v) for f in ("input_tokens", "output_tokens")
                 for v in odd]
        cases += [(f"{f} = {v!r}", f, v) for f in ("cache_read_input_tokens", "cache_creation_input_tokens")
                  for v in (None, -1, "0", 0.0, False, [], 1)]
        cases += [(f"usage = {'missing' if v is missing else repr(v)}", None, v) for v in (missing, None, [], "x", 7, {})]
        for name, field, value in cases:
            with self.subTest(name):
                doc = M.reply()
                where, key = (doc, "usage") if field is None else (doc["usage"], field)
                if value is missing:
                    where.pop(key)
                else:
                    where[key] = value
                r = self.run_chat([{"body": doc}])
                self.assertEqual(len(self.requests), 1)
                self.assertEqual((r["ok"], r["cost-known"], r["settled"], r["cost-micro"]), (False, False, True, self.worst()))
                self.assertFalse(self.CA.success(r))
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], self.worst())

    def test_a17_no_redirect_or_proxy_ever_gets_the_key(self):
        # a second loopback server stands for the other host: whatever the first answers, nothing reaches it
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        with M.MockAnthropic([]) as other:
            class Redirects(BaseHTTPRequestHandler):
                seen = []

                def log_message(self, *a):
                    pass

                def do_POST(self):
                    self.rfile.read(int(self.headers.get("content-length") or 0))
                    self.seen.append(self.path)
                    self.send_response(self.server.status)
                    self.send_header("Location", other.endpoint + "/v1/messages")
                    self.send_header("content-length", "0")
                    self.end_headers()
                do_GET = do_POST
            srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirects)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                for n, status in enumerate((301, 302, 303, 307, 308)):
                    with self.subTest(status=status):
                        srv.status, Redirects.seen[:] = status, []
                        r = self.chat_at(f"http://127.0.0.1:{srv.server_address[1]}", f"redirect-{n}")
                        self.assertEqual(Redirects.seen, ["/v1/messages"])
                        self.assertEqual((r["ok"], r["settled"], r["cost-micro"]), (False, True, self.worst()))
                        self.assertIn("redirect", r["error"])
                        self.assertEqual(other.requests, [], "the redirect was followed")
            finally:
                srv.shutdown()
                srv.server_close()
            env = {k: other.endpoint for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY",
                                               "all_proxy")}
            with mock.patch.dict(os.environ, env):
                for k in ("NO_PROXY", "no_proxy"):
                    os.environ.pop(k, None)
                self.assertTrue(self.run_chat([{"body": M.reply()}])["ok"])
            self.assertEqual(other.requests, [], "the request went through the proxy")

    def test_a18_two_calls_at_once_in_one_process_each_settle_their_own(self):
        # chat() puts its opener into the adapter for the call: a second call of the same process must not take its place
        import threading
        out, gate, real = {}, threading.Barrier(2), self.CA.DA._post

        def together(*a, **k):  # both calls have put their opener in place before either one uses it
            with contextlib.suppress(threading.BrokenBarrierError):
                gate.wait(1)
            return real(*a, **k)
        script = [{"body": M.reply(output_tokens=n)} for n in (100, 200)]
        with M.MockAnthropic(script) as mk, mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint), \
                mock.patch.object(self.CA.DA, "_post", together):
            q = synthetic_qualification(self.dir / "qual-two", mk.endpoint)

            def one(i):
                try:
                    out[i] = self.CA.chat(self.body(), SPRICE, ledger=self.ledger, request_log=self.dir / f"two-{i}.jsonl",
                                          kind="test", label=f"t{i}", qualification_path=q)
                except Exception as exc:  # noqa: BLE001 - shown by the assertion below
                    out[i] = exc
            threads = [threading.Thread(target=one, args=(i,)) for i in range(2)]
            [th.start() for th in threads]
            [th.join(30) for th in threads]
            self.assertEqual(len(mk.requests), 2)
        self.assertTrue(all(isinstance(r, dict) and r["ok"] for r in out.values()), out)
        self.assertEqual(sorted(r["cost-micro"] for r in out.values()), [700 * 2 + 100 * 10, 700 * 2 + 200 * 10])
        spent = 2 * 700 * 2 + 300 * 10
        self.assertEqual(self.CA.spent_micro(self.ledger), spent)
        # a call that cannot start before its deadline sends nothing and gives its reservation back
        self.assertTrue(self.CA._ADAPTER.acquire(timeout=5), "a call kept the adapter")
        try:
            with self.assertRaises(self.CA.RecheckRefused) as cm:
                self.run_chat([{"body": M.reply()}], deadline_at=time.monotonic() + 0.5)
        finally:
            self.CA._ADAPTER.release()
        self.assertIn("nothing sent", str(cm.exception))
        self.assertEqual((self.requests, self.CA.spent_micro(self.ledger)), ([], spent))
        self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], 0)

    def test_a19_a_reply_that_is_no_message_of_text_is_no_success_but_is_booked(self):
        # early break test of 2c62ef46: ok was true for these, so smoke exited 0. The same shapes as dispatch.py's
        # anthropic_view(), except that a reply without any text is no success of smoke either
        D = T.load("grok_dispatch_a19", "dispatch.py")
        text = {"type": "text", "text": "OK"}
        for name, over, whole, view in (
                ("control", {}, True, True),
                ("thinking and text", {"content": [{"type": "thinking", "thinking": "x", "signature": "y"}, text]}, True, True),
                ("an error member", {"error": {"type": "api_error"}}, False, False),
                ("an empty error member", {"error": None}, False, False),
                ("type error", {"type": "error"}, False, False),
                ("role user", {"role": "user"}, False, False),
                ("a tool call", {"content": [text, {"type": "tool_use", "id": "t", "name": "n", "input": {}}]}, False, False),
                ("an unknown block", {"content": [text, {"type": "new", "text": "x"}]}, False, False),
                ("text that is no string", {"content": [{"type": "text", "text": None}]}, False, False),
                ("string content", {"content": "OK"}, False, False),
                ("no content list", {"content": None}, False, False),
                ("empty content", {"content": []}, False, True),
                ("empty text", {"content": [{"type": "text", "text": ""}]}, False, True)):
            with self.subTest(name):
                r = self.run_chat([{"body": {**M.reply(), **over}}])
                self.assertEqual((r["ok"], self.CA.success(r)), (whole, whole))
                self.assertEqual(D.anthropic_view(r["response"]) is not None, view)
                self.assertEqual((r["settled"], r["cost-micro"]), (True, 700 * 2 + 900 * 10))

    smoke_out = None  # a test's own stdout for smoke()

    def smoke(self, *extra, script=None, during=None):
        """main() smoke on Haiku against the mock: (exit code, output, requests). during() runs while the call is out."""
        import io
        out = self.smoke_out or io.StringIO()
        with M.MockAnthropic(script or [{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=2, text="OK")}]) as mk, \
                mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / "qual-smoke", mk.endpoint)
            chat = self.CA.chat

            def then(*a, **k):
                r = chat(*a, **k)
                if during:
                    during()
                return r
            with mock.patch.object(self.CA, "chat", then), contextlib.redirect_stdout(out):
                rc = self.CA.main(["smoke", "--model", HAIKU, "--max-tokens", "512", "--request-log", str(self.log),
                                   "--qualification", str(qual), "--approved-worst-case-usd", "1", *extra])
            if self.smoke_out:
                out.flush()
                return rc, out.buffer.getvalue().decode(out.encoding), len(mk.requests)
            return rc, out.getvalue(), len(mk.requests)

    def test_a20_smoke_keeps_a_paid_result_when_the_ledger_breaks_and_says_what_is_wrong(self):
        rc, out, sent = self.smoke(during=lambda: self.ledger.write_text("not a ledger\n"))
        self.assertEqual(sent, 1)
        self.assertNotIn(rc, (0, 3))
        self.assertIn("content: OK", out)
        report = json.loads(out[:out.index("\ncontent:")].split("\n}\n", 1)[1])
        self.assertEqual((report["cost-micro"], report["ledger-after-micro"]), (3, "unreadable"))
        self.assertIn("STOP: the spend ledger cannot be read after the call", out)
        self.ledger.unlink()
        self.ledger.with_name(self.ledger.name + ".head").unlink(missing_ok=True)
        rc, out, _ = self.smoke(script=[{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=2, text="")}])
        self.assertEqual(rc, 5)
        self.assertIn("STOP: the call is not a success", out)
        # a console that cannot show the reply (a tester of 2e1d0e44): the STOP line and the exit code still come
        for encoding in ("ascii", "cp1252"):
            import io
            raw = io.BytesIO()
            with self.subTest(encoding=encoding), mock.patch.object(self, "smoke_out", io.TextIOWrapper(raw, encoding=encoding)):
                rc, out, sent = self.smoke(script=[{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=2, stop_reason="max_tokens",
                                                                   text="\u05d0\U0001f600")}])
                self.assertEqual((rc, sent), (4, 1))
                self.assertIn("content: \\u05d0\\U0001f600", out)
                self.assertIn("STOP: stop_reason 'max_tokens' is not end_turn", out)
        before = self.ledger.read_text()
        for flag in ("--stop-at", "--approved-worst-case-usd"):
            for bad in ("nan", "inf", "-inf", "1e999", "-1", "0"):
                with self.subTest(flag, value=bad):
                    rc, out, sent = self.smoke(f"{flag}={bad}")
                    self.assertEqual((rc, sent), (3, 0))
                    self.assertIn(f"REFUSED: {flag} must be a positive finite number", out)
        self.assertEqual(self.ledger.read_text(), before)

    def test_a21_no_input_tokens_for_a_prompt_that_was_sent_is_unknown_usage(self):
        for ot in (0, 900):
            with self.subTest(output_tokens=ot):
                r = self.run_chat([{"body": M.reply(input_tokens=0, output_tokens=ot)}])
                self.assertEqual((r["ok"], r["contract-ok"], r["cost-known"], r["settled"], r["cost-micro"]),
                                 (False, False, False, True, self.worst()))
                self.assertIn("reports no input tokens", r["contract-violation"])
                self.assertEqual(self.CA.read_ledger(self.ledger)[-1]["cost-micro"], self.worst())
        # nor is a reply that holds something and reports no output (a tester of 2e1d0e44)
        for content in ([{"type": "text", "text": "x"}], [{"type": "thinking", "thinking": "x", "signature": "y"}],
                        [{"type": "tool_use", "id": "t", "name": "n", "input": {}}], "x"):
            with self.subTest(content=content):
                r = self.run_chat([{"body": {**M.reply(input_tokens=700, output_tokens=0), "content": content}}])
                self.assertEqual((r["ok"], r["contract-ok"], r["cost-known"], r["cost-micro"]), (False, False, False, self.worst()))
                self.assertIn("reports no output tokens", r["contract-violation"])
        r = self.run_chat([{"body": M.reply(input_tokens=1, output_tokens=1)}])  # controls
        self.assertEqual((r["contract-ok"], r["cost-micro"]), (True, 12))
        r = self.run_chat([{"body": {**M.reply(input_tokens=1, output_tokens=0), "content": []}}])
        self.assertEqual((r["ok"], r["contract-ok"], r["cost-micro"]), (False, True, 2))

    def test_a22_a_refused_reply_with_any_2xx_status_books_what_it_proves(self):
        big = 100_000
        for status in (200, 201, 202, 299):
            with self.subTest(status=status):
                r = self.run_chat([{"status": status, "body": M.reply(model="claude-opus-5-5", input_tokens=big)}])
                self.assertEqual((r["ok"], r["status"], r["cost-known"]), (False, status, False))
                self.assertEqual(r["cost-micro"], big * 4 + 900 * 20)
                self.assertGreater(r["cost-micro"], self.worst())
        # a whole reply: no success, and since the review of 2026-12-24 (A11) not below the worst case, as in openrouter.py
        for status in (201, 202, 299):
            r = self.run_chat([{"status": status, "body": M.reply()}])
            self.assertEqual((r["ok"], r["cost-known"], r["cost-micro"]), (False, False, self.worst()))
            self.assertIn(f"HTTP {status} is not the 200", r["contract-violation"])
        r = self.run_chat([{"status": 200, "body": M.reply()}])
        self.assertEqual((r["ok"], r["cost-micro"]), (True, 700 * 2 + 900 * 10))

    def test_a11_a_ledger_that_cannot_be_read_refuses_with_nothing_sent(self):
        # an OSError is no BudgetError: the sending child died of it, and the task's outcome was unknown
        for name, broken in (("the lock", mock.patch.object(self.CA.OR, "_lock_fd", side_effect=PermissionError(13, "Permission denied"))),
                             ("the ledger", mock.patch.object(self.CA.OR, "_verify", side_effect=OSError(5, "Input/output error")))):
            with self.subTest(name), broken:
                with self.assertRaisesRegex(self.CA.LedgerError, "nothing reserved or sent"):
                    self.run_chat([{"body": M.reply()}])
                self.assertEqual(self.requests, [])

    def test_a2_the_policys_limits_hold_for_claude_too(self):
        policy = {"allowances": {"calls-used": 0, "calls-limit": 1, "cash-cap-per-task-usd": 4, "cash-remaining-usd": 4}}
        self.assertTrue(self.run_chat([{"body": M.reply()}], kind="dispatch", policy=policy)["ok"])
        with self.assertRaisesRegex(self.CA.BudgetError, "call slots exhausted: 0 used by the policy . 1"):
            self.run_chat([{"body": M.reply()}], kind="dispatch", policy=policy)
        with self.assertRaisesRegex(self.CA.BudgetError, "per-task cap"):
            self.CA.reserve(self.ledger, 5000, 4.5, {"kind": "dispatch", "label": "t"}, policy={"allowances": {
                **policy["allowances"], "calls-limit": 9, "cash-cap-per-task-usd": 0.004}})

    def test_a7b_the_later_models_are_added_and_nothing_older_changed(self):
        two, three = (json.loads((ROOT / "tools" / f"prices-{n}.json").read_text(encoding="utf-8")) for n in (2, 3))
        later = {"cloud-S56", "cloud-O56", "cloud-F52"}
        self.assertEqual((two["revision"], three["revision"]), ("prices-2", "prices-3"))
        self.assertEqual({k: v for k, v in three["profiles"].items() if k not in later}, two["profiles"])
        self.assertEqual(set(three["profiles"]) - set(two["profiles"]), later)
        self.assertEqual(self.CA.DA.MODEL_FOR_PROFILE, MODELS)   # cloud-F is Fable 5.1 as before
        self.assertEqual(self.CA.DA.PRICE_MODEL_FOR_PROFILE, PRICE_MODELS)
        self.assertEqual({p: three["profiles"][p]["model"] for p in MODELS}, PRICE_MODELS)
        qb = _load_path("qualify_billing_models", ROOT / "tools" / "qualify_billing.py")
        self.assertEqual((qb.MODELS, qb.PRICE_MODELS), (MODELS, PRICE_MODELS))
        # by its default the adapter reads prices-2.json: there a record of this host qualifies nothing
        q = synthetic_qualification(self.dir / "q3", self.CA.DA.APPROVED_ENDPOINT)
        with self.assertRaisesRegex(self.CA.DA.DispatchRefused, "does not match the current price configuration"):
            self.CA.DA.build_dispatch_fn(api_key="k", qualification_path=q)
        self.CA.DA.build_dispatch_fn(api_key="k", qualification_path=q, prices_path=self.CA.PRICES_PATH)

    def test_a7c_a_record_of_the_older_price_sheet_is_refused_before_anything(self):
        q = synthetic_qualification(self.dir / "old", "x")
        doc, raw = json.loads(q.read_text()), (ROOT / "tools" / "prices-2.json").read_bytes()
        with M.MockAnthropic([]) as mk:
            doc.update({"endpoint": mk.endpoint, "price_revision": "prices-2", "price_sha256": hashlib.sha256(raw).hexdigest()})
            for p in ("cloud-S56", "cloud-O56", "cloud-F52"):
                del doc["profiles"][p]
            q.write_text(json.dumps(doc))
            with mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
                self.assertIn("does not match the current price configuration", self.CA.preflight_problem(self.body(), q))
                self.assertIsNone(self.CA.max_tokens_cap(SONNET, q))

    def test_a7_prices_are_pinned_and_match_the_owners_figures(self):
        raw = (ROOT / "tools" / "prices-3.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), self.CA.PRICES_SHA256)
        owner = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.1, 0.5),
                 "claude-sonnet-5-6": (2.0, 10.0), "claude-opus-5-6": (4.0, 20.0), "claude-fable-5-2": (8.0, 40.0)}
        for model, (i, o) in owner.items():
            with self.subTest(model=model):
                self.assertEqual(self.CA.pinned_rates(model, 1000), {"input-per-mtok": i, "output-per-mtok": o})
        self.assertEqual(self.CA.pinned_rates(HAIKU, 100000), {"input-per-mtok": 0.1, "output-per-mtok": 0.5})
        self.assertEqual(self.CA.pinned_rates(HAIKU, 100001), {"input-per-mtok": 0.5, "output-per-mtok": 2.5})
        self.assertIsNone(self.CA.snapshot_problem({SONNET: SPRICE}, SONNET))
        self.assertIn("below the pinned", self.CA.snapshot_problem({SONNET: {"input-per-mtok": 1.0, "output-per-mtok": 10.0}}, SONNET))
        with mock.patch.object(self.CA, "PRICES_SHA256", "0" * 64):
            self.assertIn("not the pinned revision", self.CA.live_price_problem(SONNET, SPRICE))


    def test_a8_operator_cli_plans_offline_and_smoke_refuses_without_the_owners_terms(self):
        import contextlib
        import io

        def run(argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = self.CA.main(argv)
            return rc, out.getvalue()

        p = self.CA.plan(HAIKU, 512)
        self.assertEqual(p["worst-case-micro"], self.CA.worst_case_micro(p["prompt-upper-bound-tokens"], 512,
                                                                         {"input-per-mtok": 0.1, "output-per-mtok": 0.5}))
        rc, out = run(["plan", "--model", HAIKU, "--max-tokens", "512"])
        self.assertEqual(rc, 0)
        self.assertIn('"worst-case-usd"', out)
        self.CA.OR.TEST_STATE_ROOT = self.dir / "state-root"  # the per-user ledger lives here for this test
        canon = self.CA.spend_ledger_path()
        self.assertEqual(canon, self.dir / "state-root" / "holdshort" / "anthropic" / "spend.jsonl")
        common = ["smoke", "--model", HAIKU, "--max-tokens", "512", "--request-log", str(self.log)]
        with M.MockAnthropic([{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=2, text="OK")}]) as mk, \
                mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / "qual-cli", mk.endpoint)
            rc, out = run(["smoke", "--model", HAIKU, "--max-tokens", "512", "--request-log", str(ROOT / "inside.jsonl"),
                           "--qualification", str(qual), "--approved-worst-case-usd", "1"])
            self.assertEqual(rc, 3)
            self.assertIn("outside the repository", out)
            rc, out = run(common + ["--ledger", str(self.dir / "other.jsonl"), "--qualification", str(qual),
                                    "--approved-worst-case-usd", "1"])
            self.assertEqual(rc, 3)
            self.assertIn("real mode keeps one spend ledger per user", out)
            rc, out = run(common + ["--qualification", str(qual), "--approved-worst-case-usd", str(p["worst-case-usd"] / 2)])
            self.assertEqual(rc, 3)
            self.assertIn("below the computed", out)
            rc, out = run(common + ["--approved-worst-case-usd", "1",
                                    "--qualification", str(ROOT / "tools" / "live_billing_qualification.json")])
            self.assertEqual(rc, 3)
            self.assertIn("billing qualification is not established", out)
            self.assertEqual(mk.requests, [])
            rc, out = run(common + ["--ledger", str(canon), "--qualification", str(qual),
                                    "--approved-worst-case-usd", str(p["worst-case-usd"])])
            self.assertEqual((rc, len(mk.requests)), (0, 1))
        self.assertIn("content: OK", out)
        report = json.loads(out[:out.index("\ncontent:")].split("\n}\n", 1)[1])
        self.assertEqual((report["ledger-before-micro"], report["ledger-after-micro"]), (0, report["cost-micro"]))
        self.assertEqual(report["cost-micro"], 20 * 0.1 + 2 * 0.5)  # 2 + 1 microdollars
        self.assertEqual(report["response-headers"]["request-id"], "req_mock_1")
        with M.MockAnthropic([{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=512, stop_reason="max_tokens")}]) as mk, \
                mock.patch.object(self.CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / "qual-cli2", mk.endpoint)
            rc, out = run(common + ["--qualification", str(qual), "--approved-worst-case-usd", str(p["worst-case-usd"])])
        self.assertEqual(rc, 4)
        self.assertIn("STOP: stop_reason 'max_tokens' is not end_turn", out)
        self.assertNotIn(ADUMMY, out + self.log.read_text() + canon.read_text())
        self.assertEqual(len(self.CA.read_ledger(canon)), 4)
        self.assertFalse((ROOT / "inside.jsonl").exists())
        self.assertFalse((self.dir / "other.jsonl").exists())


class TransportInterface(Base):
    def test_d1_dispatch_loads_the_claude_transport_through_its_own_interface_check(self):
        # #188's NEEDS checks every sibling dispatch.py loads; the Claude transport gets an entry of its own (the
        # openrouter.py entry is not loosened), so a version without deadline_at and recheck is refused at load
        D = T.load("grok_dispatch_ca_d1", "dispatch.py")
        CA = D.transport_for("anthropic")
        self.assertIs(D.transport_for("xai"), D._load("grok_openrouter", "openrouter.py"))
        self.assertIs(CA, D._load("claude_anthropic", D.TRANSPORTS["anthropic"][1]))
        for provider in ("openai", None, "", "XAI", "Anthropic", 1, ["xai"]):
            with self.subTest(provider=provider):
                self.assertIsNone(D.transport_for(provider))
        needs = D.NEEDS[D.TRANSPORTS["anthropic"][1]]
        chat = needs["chat"][1]
        self.assertTrue(chat(CA.chat))

        def old_chat(body, price, *, ledger, request_log, kind, label, stop_at=4.5, qualification_path=None):
            return {}
        self.assertFalse(chat(old_chat), "a chat() without deadline_at and recheck passed the interface check")
        self.assertFalse(needs["RecheckRefused"][1](int))
        for name, (_, ok) in needs.items():
            with self.subTest(attr=name):
                self.assertTrue(ok(getattr(CA, name)), name)
        or_needs = D.NEEDS["openrouter.py"]
        self.assertNotIn("qualification_path", or_needs["chat"][0])
        self.assertIn("deadline_at=", or_needs["chat"][0])


CLAUDE_PROFILE = {"id": "claude-haiku-FAKE", "provider": "anthropic", "model": HAIKU,
                  # the full identity Gate 2 needs since #189 (gates.md Qualification item 1)
                  "harness": "FAKE-harness (loopback mock)", "revision": "FAKE-rev-1",
                  "config-revision": "FAKE-tools-output-config-1",
                  "qualified-identity": {"host-profile-id": "claude-haiku-FAKE", "harness": "FAKE-harness (loopback mock)",
                                         "provider": "anthropic", "model-id": HAIKU, "revision": "FAKE-rev-1",
                                         "config-revision": "FAKE-tools-output-config-1"},
                  "qualified-for": ["general-coding", "read-only"], "qualified-at": "2026-12-01", "expires": "2026-12-31",
                  "evidence": {"FAKE": "invented fingerprint for tests; no real qualification run"},
                  "tools": ["bash", "edit"], "vision": False, "headroom-tested": 100000}


class CrossProviderRouting(Base):
    def setUp(self):
        super().setUp()
        self.state_root = self.dir / "state-root"  # stands in for ~/.local/state
        self.ledger = None  # real mode: this user's one replay ledger
        self.br = T.load("grok_brief_route_ca", "brief_route.py")

    def policy(self, claude_price=(0.1, 0.5), destinations=("openrouter (transport)", "xai (provider)",
                                                             "anthropic (provider, direct API)")):
        p = self.real_policy()
        p["profiles"].append(json.loads(json.dumps(CLAUDE_PROFILE)))
        T.live_profile_dates(p, self._today)
        p["prices"][HAIKU] = {"input-per-mtok": claude_price[0], "output-per-mtok": claude_price[1]}
        p["profiles"][0]["request-params"] = {"temperature": 0}
        p["authorization"]["destinations"] = list(destinations)
        return p

    def test_c7_the_cheaper_eligible_profile_wins_across_providers(self):
        b = self.brief()
        cheap = self.br.decide(b, self.policy(claude_price=(0.1, 0.5)))
        self.assertEqual((cheap["route"], cheap["profile"], cheap["profile-provider"]), ("delegate", "claude-haiku-FAKE", "anthropic"))
        self.assertTrue(cheap["candidates"]["mock-grok-FAKE"]["eligible"])
        dear = self.br.decide(b, self.policy(claude_price=(2.0, 10.0)))
        self.assertEqual((dear["profile"], dear["profile-provider"]), ("mock-grok-FAKE", "xai"))
        self.assertTrue(dear["candidates"]["claude-haiku-FAKE"]["eligible"])
        unauth = self.br.decide(b, self.policy(destinations=("openrouter (transport)", "xai (provider)")))
        self.assertEqual(unauth["profile"], "mock-grok-FAKE")
        self.assertIn("destination 'anthropic' not covered", unauth["candidates"]["claude-haiku-FAKE"]["reason"])

    def dispatch(self, claude_price, tag, spend=None, claude_reply=None, expect_refusal=None):
        """One real dispatch in-process, as main() runs it (#188): verify, real_plan, the reservation under the pair's
        generation, issue, the child's send, then the parent's _complete (the outcome record and the report). The
        Grok transport is an OpenRouter recorder, the Claude transport the loopback mock."""
        import contextlib
        import io
        D = T.load(f"grok_dispatch_ca_{tag}", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root  # only the dispatcher's: the Anthropic ledger must follow it
        CA = D.transport_for("anthropic")
        grec = Recorder(payload=T.ok_payload(model="mock-grok-FAKE"))
        OR.OPENER_FACTORY = grec.factory
        bp = self.write(f"brief-{tag}.json", self.brief())
        pp = self.write(f"policy-{tag}.json", self.policy(claude_price=claude_price))
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        dp = self.write(f"decision-{tag}.json", dec)
        OR.live_prices = lambda ids: json.loads(pp.read_text())["prices"]
        claude = dec["profile-provider"] == "anthropic"
        with M.MockAnthropic([{"body": claude_reply or M.reply(model=HAIKU)}]) as mk, \
                mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            qual = synthetic_qualification(self.dir / f"qual-{tag}", mk.endpoint)
            args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE if claude else T.REAL_BASE,
                                   spend_ledger=spend, request_log=self.dir / f"req-{tag}.jsonl", policy=pp, brief=bp,
                                   decision=dp, ledger=self.ledger, state_dir=self.dir / f"state-{tag}",
                                   anthropic_qualification=qual)
            brief, given, why = D.verify(args)
            if expect_refusal:
                self.assertIn(expect_refusal, why or "")
                self.assertEqual((mk.requests, grec.calls), ([], []))
                return dec, None, None, None, grec, mk.requests
            self.assertIsNone(why)
            self.assertEqual(args.spend_ledger, self.state_root / "holdshort" / ("anthropic" if claude else "grok") / "spend.jsonl")
            body, price, why = D.real_plan(args, brief, given)
            self.assertIsNone(why)
            gen = D._reserve(args.ledger, given["decision-sha256"], given["task-id"], real=True)
            self.assertTrue(gen)
            issued = D.issue(args, given, body, price, generation=gen)
            self.child_rc = D.send_child(["--send-child", str(issued.auth)])
            out = json.loads((issued.auth.parent / "response.json").read_text())
            requests = list(mk.requests)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = D._complete(args, given, issued, self.child_rc)
            self.report = buf.getvalue()
        logs = args.request_log.read_text() + args.spend_ledger.read_text() + json.dumps(out) + self.report
        self.assertNotIn(DUMMY, logs)
        self.assertNotIn(ADUMMY, logs)
        return dec, body, rc, out, grec, requests

    def test_c7b_a_claude_decision_goes_straight_to_anthropic(self):
        dec, body, rc, out, grec, reqs = self.dispatch((0.1, 0.5), "claude")
        spend = self.state_root / "holdshort" / "anthropic" / "spend.jsonl"
        self.assertEqual(dec["profile"], "claude-haiku-FAKE")
        self.assertEqual((len(grec.calls), len(reqs)), (0, 1))
        sent = reqs[0]["body"]
        self.assertEqual(set(sent), {"model", "max_tokens", "messages", "service_tier", "inference_geo", "stream"})
        self.assertEqual([m["role"] for m in sent["messages"]], ["user"])  # no system prompt (cold-cache rule)
        self.assertIn("=== FILE: <relative path> ===", sent["messages"][0]["content"])
        self.assertIn("Source file fixtures/transactions.csv", sent["messages"][0]["content"])
        self.assertLessEqual(sent["max_tokens"], 16000)
        self.assertEqual(reqs[0]["x-api-key-sha256"], sha(ADUMMY))
        self.assertTrue(out["contract-ok"])
        self.assertEqual(out["cost-micro"], 700 * 0.1 + 900 * 0.5)  # 70 + 450 microdollars
        self.assertEqual({e.get("account") for e in load_claude("ca_c7b").read_ledger(spend)}, {"anthropic-api"})
        # the child's verdict and the parent's outcome record: completed, bound to the Claude decision
        self.assertEqual((self.child_rc, rc), (0, 0), self.report)
        self.assertIn("Response (REAL Anthropic API): HTTP 200", self.report)
        self.assertNotIn("OpenRouter", self.report)
        auth_ledger = self.state_root / "holdshort" / "grok" / "decisions-used.txt.auth"  # one replay pair per user
        outcomes = [ln.split() for ln in auth_ledger.read_text().splitlines() if ln.startswith("outcome ")]
        self.assertEqual([o[4] for o in outcomes], ["completed"])

    def test_c7h_a_reply_from_another_model_is_reported_by_name_and_stays_unresolved(self):
        D = T.load("grok_dispatch_ca_c7h", "dispatch.py")
        dec, body, rc, out, grec, reqs = self.dispatch((0.1, 0.5), "claude-other",
                                                        claude_reply=M.reply(model="claude-opus-5-5"))
        self.assertEqual((self.child_rc, rc, len(reqs)), (D.SEND_UNRESOLVED, D.UNVERIFIED_RC, 1))
        self.assertIn("model reported 'claude-opus-5-5', requested 'claude-haiku-5-5'", self.report)
        self.assertIn("outcome is unknown", self.report)

    def test_c9_a_decision_without_profile_provider_never_reaches_anthropic(self):
        # the coordinator's ruling (a): a decision without the field takes #188's OpenRouter branch; it can never reach
        # Anthropic's base URL, its key or its ledger
        D = T.load("grok_dispatch_ca_c9", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        OR.OPENER_FACTORY = Recorder(payload=T.ok_payload(model=HAIKU)).factory
        bp = self.write("brief-c9.json", self.brief())
        pp = self.write("policy-c9.json", self.policy(claude_price=(0.1, 0.5)))
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        self.assertEqual(dec["profile-provider"], "anthropic")
        bare = {k: v for k, v in dec.items() if k != "profile-provider"}
        self.assertEqual(D.bound_provider(bare), "xai")
        # as a decision file it does not even verify (it is not the fresh decision)
        args = SimpleNamespace(real_openrouter=True, base_url=T.REAL_BASE, spend_ledger=None, request_log=None, policy=pp,
                               brief=bp, decision=self.write("decision-c9.json", bare), ledger=None,
                               state_dir=self.dir / "state-c9", anthropic_qualification=None)
        self.assertIn("decision", D.verify(args)[2] or "")
        policy = json.loads(pp.read_text())
        anthropic_dir = self.state_root / "holdshort" / "anthropic"

        def provider_problem(base, spend=None, env=None):
            a = SimpleNamespace(base_url=base, spend_ledger=spend, request_log=None, ledger=None)
            with mock.patch.dict(os.environ, env or {}, clear=False):
                self.assertIsNone(D.real_paths_problem(a))
                return D.real_provider_problem(policy, bare, a), a
        why, _ = provider_problem(ANTHROPIC_BASE)
        self.assertEqual(why, "real mode for provider xai accepts only the base URL https://openrouter.ai/api/v1")
        os.environ.pop("OPENROUTER_API_KEY")  # only the Anthropic key (both spellings) is set: it is never consulted
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ADUMMY, "Antropic_API": ALT_DUMMY}):
            why, _ = provider_problem(T.REAL_BASE)
        self.assertEqual(why, "OPENROUTER_API_KEY is not set")
        os.environ["OPENROUTER_API_KEY"] = DUMMY
        p2 = dict(policy, authorization=dict(policy["authorization"],
                                             destinations=["openrouter (transport)", "xai (provider)"]))
        a = SimpleNamespace(base_url=T.REAL_BASE, spend_ledger=None, request_log=None, ledger=None)
        self.assertIsNone(D.real_paths_problem(a))
        os.environ.pop("OPENROUTER_API_KEY")
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ADUMMY}):
            self.assertEqual(D.real_provider_problem(p2, bare, a), "OPENROUTER_API_KEY is not set")
        os.environ["OPENROUTER_API_KEY"] = DUMMY
        anthropic_ledger = self.state_root / "holdshort" / "anthropic" / "spend.jsonl"
        a = SimpleNamespace(base_url=T.REAL_BASE, spend_ledger=anthropic_ledger, request_log=None, ledger=None)
        self.assertIsNone(D.real_paths_problem(a))
        self.assertIn("real mode keeps one spend ledger per user, at " + str(OR.spend_ledger_path()),
                      D.real_provider_problem(p2, bare, a))
        a = SimpleNamespace(base_url=T.REAL_BASE, spend_ledger=None, request_log=None, ledger=None)
        self.assertIsNone(D.real_paths_problem(a))
        self.assertIsNone(D.real_provider_problem(p2, bare, a))
        self.assertEqual(a.spend_ledger, OR.spend_ledger_path())
        # planned on OpenRouter's terms: a system message, OpenRouter's ledger; the Claude transport is never loaded
        a.policy_doc = p2
        body, _, _ = D.real_plan(a, json.loads(bp.read_text()), bare, live_check=False)
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertFalse(any(name == "claude_anthropic" for name, _ in D._MODULES), "the Claude transport was loaded")
        self.assertFalse(anthropic_dir.exists(), "the anthropic/ ledger directory was created")

    def test_c10_provider_names_as_gate_1_compares_them(self):
        # the coordinator: keep #188's behaviour for a Grok provider name Gate 1 accepts. brief_route's Gate 1 compares a
        # profile's provider with a destination's first word case-insensitively (str.lower(), no other normalisation),
        # so "XAI" is Grok there and goes through OpenRouter; " xai" is not accepted by Gate 1 at all. Only the exact
        # "anthropic" reaches the Claude transport: a look-alike is refused, never normalised
        D = T.load("grok_dispatch_ca_c10", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        base_dec = self.br.decide(self.brief(), self.policy(claude_price=(2.0, 10.0)))
        self.assertEqual(base_dec["profile-provider"], "xai")
        policy = self.policy(claude_price=(2.0, 10.0))
        for name in ("XAI", "Xai", "xAI"):
            with self.subTest(grok=name):
                dec = dict(base_dec, **{"profile-provider": name})
                self.assertEqual(D.bound_provider(dec), "xai")
                a = SimpleNamespace(base_url=T.REAL_BASE, spend_ledger=None, request_log=None, ledger=None,
                                    decision=None)
                self.assertIsNone(D.real_paths_problem(a))
                self.assertIsNone(D.real_provider_problem(policy, dec, a))
                self.assertEqual(a.spend_ledger, OR.spend_ledger_path())
                grok_rec = {"status": 200, "response": T.ok_payload(model="mock-grok-FAKE"), "error": None,
                            "identity-ok": True, "settled": True, "cost-micro": 1, "cost-usd": 1e-6, "cost-source": "s",
                            "cost-known": True, "rejection": None, "generation-id": "g", "model-reported": "mock-grok-FAKE",
                            "provider-reported": "xAI", "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": 0}
                self.assertEqual(D.classify_real(grok_rec, dec)[0], "completed")
                # Gate 1 accepts it as Grok
                p = self.policy(claude_price=(2.0, 10.0))
                p["profiles"][0]["provider"] = name
                p["profiles"][0]["qualified-identity"]["provider"] = name
                self.assertEqual(self.br.decide(self.brief(), p)["profile-provider"], name)
        for name in (" xai", "xai ", "Anthropic", "anthropic ", "ANTHROPIC", "\u0430nthropic", "anthrop\u0131c", None, "openai"):
            with self.subTest(refused=name):
                dec = dict(base_dec, **{"profile-provider": name})
                self.assertNotIn(D.bound_provider(dec), ("xai", "anthropic"))
                a = SimpleNamespace(base_url=ANTHROPIC_BASE, spend_ledger=None, request_log=None, ledger=None,
                                    decision=None)
                self.assertIsNone(D.real_paths_problem(a))
                self.assertIn("real mode has no transport for provider", D.real_provider_problem(policy, dec, a))
                self.assertIsNone(D.classify_real(self.rec_like_claude(), dec)[0])
        p = self.policy(claude_price=(2.0, 10.0))
        p["profiles"][0]["provider"] = " xai"
        p["profiles"][0]["qualified-identity"]["provider"] = " xai"
        self.assertNotEqual(self.br.decide(self.brief(), p).get("profile"), "mock-grok-FAKE",
                            "Gate 1 accepted ' xai' as Grok")

    def rec_like_claude(self):
        return {"status": 200, "response": M.reply(model=HAIKU), "error": None, "identity-ok": True, "settled": True,
                "contract-ok": True, "contract-violation": None, "cost-micro": 1, "cost-usd": 1e-6, "cost-source": "s",
                "cost-known": True, "rejection": None, "generation-id": "msg_mock", "model-reported": HAIKU,
                "provider-reported": None, "prompt-tokens": 1, "completion-tokens": 1, "reasoning-tokens": None}

    def test_c7c_a_grok_decision_still_goes_to_openrouter(self):
        dec, body, rc, out, grec, reqs = self.dispatch((2.0, 10.0), "grok")
        self.assertEqual((dec["profile"], self.child_rc, rc, len(grec.calls), len(reqs)), ("mock-grok-FAKE", 0, 0, 1, 0))
        sent = json.loads(grec.calls[0].data)
        self.assertEqual(sent["provider"], {"only": ["xai"], "allow_fallbacks": False})
        self.assertEqual([m["role"] for m in sent["messages"]], ["system", "user"])
        self.assertIn("Response (REAL OpenRouter)", self.report)
        self.assertNotIn("Anthropic", self.report)

    def test_c7e_break_test_h4_a_long_haiku_prompt_is_priced_at_its_tier_before_the_decision_is_used(self):
        # break test of #192, H-4: the parent's preflight compared the policy price with Haiku's base tier only, so a
        # prompt above 100,000 tokens passed the parent, consumed the decision, and was refused in the child
        for name in ("a.txt", "b.txt"):
            (self.ws / "fixtures" / name).write_text("lorem ipsum dolor sit amet\n" * 2200, encoding="utf-8")
        brief = self.brief(sources=["fixtures/a.txt", "fixtures/b.txt"], estimatedTokens=60000)

        def plan(tag, policy):
            D = T.load(f"grok_dispatch_ca_h4_{tag}", "dispatch.py")
            D.transport_for("xai").TEST_STATE_ROOT = self.state_root
            CA = D.transport_for("anthropic")
            bp, pp = self.write(f"brief-{tag}.json", brief), self.write(f"policy-{tag}.json", policy)
            dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
            self.assertEqual(dec["profile"], "claude-haiku-FAKE")
            dp = self.write(f"decision-{tag}.json", dec)
            with M.MockAnthropic([]) as mk, mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
                qual = synthetic_qualification(self.dir / f"qual-{tag}", mk.endpoint)
                args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE, spend_ledger=None, request_log=None,
                                       policy=pp, brief=bp, decision=dp, ledger=None, state_dir=self.dir / f"state-{tag}",
                                       anthropic_qualification=qual)
                brief_v, given, why = D.verify(args)
                self.assertIsNone(why)
                body, _, why = D.real_plan(args, brief_v, given, live_check=False)
                self.assertEqual(mk.requests, [])
            self.assertFalse(args.ledger.exists() and args.ledger.read_text().strip(), "the decision was consumed")
            return body, why

        def claude_only(price):  # the Claude profile and the lead Gate 5 compares against (#189)
            p = self.policy(claude_price=price)
            p["profiles"] = [pr for pr in p["profiles"] if pr["id"] in ("claude-haiku-FAKE", "lead-grok-FAKE")]
            return p
        body, why = plan("base-tier", claude_only((0.1, 0.5)))
        self.assertIn("below the pinned Anthropic rate", why or "", "the parent passed a request the child refuses")
        body, why = plan("long-tier", claude_only((0.5, 2.5)))  # control: priced at the long tier, the parent passes
        self.assertIsNone(why)
        self.assertGreater(load_claude("ca_h4").prompt_tokens_estimate(body), 100000)

    def test_c7f_break_test_h8_the_real_report_names_the_transport_used(self):
        # GPT review of e781db9 (nit) and break test H-8: report_real printed "Response (REAL OpenRouter)" for Claude.
        # Each provider's dispatch is reported under its own transport's name, never the other's
        for price, tag, want, other in (((0.1, 0.5), "h8-claude", "Response (REAL Anthropic API)", "OpenRouter"),
                                        ((2.0, 10.0), "h8-grok", "Response (REAL OpenRouter)", "Anthropic")):
            with self.subTest(tag=tag):
                self.state_root = self.dir / f"root-{tag}"
                _, _, rc, _, _, _ = self.dispatch(price, tag)
                self.assertEqual(rc, 0, self.report)
                self.assertIn(want, self.report)
                self.assertNotIn(other, self.report)

    def test_c7g_owner_decision_a_truncated_claude_dispatch_is_incomplete_and_exits_non_zero(self):
        # owner's decision (2026-12-06): in dispatch real mode a reply cut at max_tokens is incomplete: the child's
        # result and the parent's report say so, and the exit code is #188's INCOMPLETE; its true cost is settled
        D = T.load("grok_dispatch_ca_trunc", "dispatch.py")
        dec, body, rc, out, grec, reqs = self.dispatch(
            (0.1, 0.5), "claude-trunc", claude_reply=M.reply(model=HAIKU, stop_reason="max_tokens", output_tokens=900))
        self.assertEqual(dec["profile"], "claude-haiku-FAKE")
        self.assertEqual(len(reqs), 1)
        self.assertEqual((self.child_rc, rc), (D.RESPONSE_UNVERIFIED, D.INCOMPLETE_RC), self.report)
        self.assertIn("max_tokens", out["incomplete"])
        self.assertEqual(out["cost-micro"], 700 * 0.1 + 900 * 0.5)
        self.assertIn("INCOMPLETE", self.report)
        state = self.dir / "state-claude-trunc"
        self.assertFalse((state / "response-content.txt").exists(), "a truncated reply was filed as verified content")
        self.assertEqual((state / D.INCOMPLETE_CONTENT).read_text(), M.MOCK_TEXT)
        auth_ledger = self.state_root / "holdshort" / "grok" / "decisions-used.txt.auth"
        self.assertEqual([ln.split()[4] for ln in auth_ledger.read_text().splitlines() if ln.startswith("outcome ")],
                         ["length"])

    def test_c7d_one_ledger_per_account_and_a_cache_hit_is_not_a_success(self):
        orl = self.state_root / "holdshort" / "grok" / "spend.jsonl"
        anl = self.state_root / "holdshort" / "anthropic" / "spend.jsonl"
        self.dispatch((2.0, 10.0), "grok")
        # the other account's per-user ledger, or any other file, is refused for the decided provider
        self.dispatch((0.1, 0.5), "claude-into-openrouter", spend=orl, expect_refusal="real mode keeps one spend ledger per user")
        self.dispatch((0.1, 0.5), "claude-elsewhere", spend=self.dir / "x.jsonl",
                      expect_refusal=f"real mode keeps one spend ledger per user, at {anl}; ")
        dec, _, rc, out, _, reqs = self.dispatch((0.1, 0.5), "claude", spend=anl,
                                                 claude_reply=M.reply(model=HAIKU, cache_read_input_tokens=800))
        # a cache hit is refused by the adapter: not a success, settled at the worst case, the reply not kept, so its
        # outcome is unresolved (fail closed: no repair resends it) and the task id stays blocked
        D = T.load("grok_dispatch_ca_c7d", "dispatch.py")
        self.assertEqual((self.child_rc, rc, len(reqs), out["contract-ok"]), (D.SEND_UNRESOLVED, D.UNVERIFIED_RC, 1, False))
        self.assertEqual(out["cost-micro"], out["worst-case-micro"])
        self.assertIn("outcome is unknown", self.report)
        self.assertIn("cache usage reported: 800 cache-read / 0 cache-write tokens", self.report)
        self.dispatch((2.0, 10.0), "grok-into-anthropic", spend=anl, expect_refusal="real mode keeps one spend ledger per user")
        CA = load_claude("ca_c7d")
        self.assertEqual({e.get("account") for e in CA.read_ledger(anl)}, {"anthropic-api"})
        self.assertEqual({e.get("account") for e in CA.read_ledger(orl)}, {None})
        # one replay ledger for both providers: both decisions' reservations are in it
        import re
        used = (self.state_root / "holdshort" / "grok" / "decisions-used.txt").read_text().splitlines()
        self.assertEqual(len([ln for ln in used if re.fullmatch(r"[0-9a-f]{64} general-task", ln)]), 2)


class ClaudeOutcomes(Base):
    """classify_real() and report_real() take their branch from the provider the decision is bound to (its
    profile-provider), never from the reply's shape; stop_reason maps onto #188's outcome classes."""

    def setUp(self):
        super().setUp()
        self.D = T.load("grok_dispatch_ca_out", "dispatch.py")
        CA = self.D.transport_for("anthropic")
        CA.OR.TEST_STATE_ROOT = self.dir / "state-root"
        with M.MockAnthropic([{"body": M.reply(model=HAIKU, input_tokens=20, output_tokens=5)}]) as mk, \
                mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint):
            q = synthetic_qualification(self.dir / "qual-out", mk.endpoint)
            self.rec = CA.chat({"model": HAIKU, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 4000},
                               {"input-per-mtok": 0.1, "output-per-mtok": 0.5}, ledger=CA.spend_ledger_path(),
                               request_log=self.dir / "out-requests.jsonl", kind="test", label="t",
                               qualification_path=q)
        self.assertTrue(self.rec["ok"], self.rec)
        self.claude_dec = {"decision-sha256": "c" * 64, "task-id": "general-task", "profile": "claude-haiku-FAKE",
                           "profile-model": HAIKU, "profile-provider": "anthropic"}
        self.grok_dec = {"decision-sha256": "d" * 64, "task-id": "general-task", "profile": "mock-grok-FAKE",
                         "profile-model": "mock-grok-FAKE", "profile-provider": "xai"}
        self.grok_rec = {"status": 200, "response": T.ok_payload(model="mock-grok-FAKE"), "error": None,
                         "identity-ok": True, "settled": True, "cost-micro": 12300, "cost-usd": 0.0123,
                         "cost-source": "usage.cost", "cost-known": True, "rejection": None, "generation-id": "gen-test",
                         "model-reported": "mock-grok-FAKE", "provider-reported": "xAI", "prompt-tokens": 700,
                         "completion-tokens": 900, "reasoning-tokens": 400, "worst-case-usd": 0.05}

    def with_stop(self, stop, rec=None):
        r = json.loads(json.dumps(rec or self.rec))
        if stop is _MISSING:
            r["response"].pop("stop_reason")
        else:
            r["response"]["stop_reason"] = stop
        r["stop-reason"] = r["response"].get("stop_reason")
        return r

    def test_e1_stop_reason_maps_onto_the_outcome_classes(self):
        D = self.D
        cost = str(self.rec["cost-micro"])
        for stop, want in (("end_turn", ("completed", "200", "msg_mock", cost)),
                           ("max_tokens", ("length", "200", "msg_mock", cost)),
                           ("refusal", ("content_filtered", "200", "msg_mock", cost))):
            with self.subTest(stop=stop):
                cls, why, status, rid, c = D.classify_real(self.with_stop(stop), self.claude_dec)
                self.assertEqual((cls, status, rid, c), want, why)
        self.assertEqual(D.child_exit("length"), D.RESPONSE_UNVERIFIED)
        self.assertEqual(D.child_exit("content_filtered"), D.REJECTED_FINAL)
        # no new outcome class: refusal is content_filtered, the raw stop_reason stays in the record
        self.assertEqual(D.OUTCOME_CLASSES, ("closed", "completed", "unverified", "length", "rejected",
                                             "content_filtered", "unsettled"))

    def test_e2_any_other_stop_reason_is_what_openrouter_does_with_an_unknown_finish(self):
        D = self.D
        unknown_or = dict(self.grok_rec, response=dict(self.grok_rec["response"], choices=[
            {"message": {"content": "x"}, "finish_reason": "tool_calls"}]))
        want = D.classify_real(unknown_or, self.grok_dec)
        self.assertIsNone(want[0])
        self.assertEqual(want[2:], ("-", "-", "-"))
        for stop in ("tool_use", "pause_turn", "stop_sequence", None, _MISSING, "something_new", 5, ["end_turn"],
                     {"end_turn": 1}, "END_TURN", " end_turn", True):
            with self.subTest(stop=stop):
                got = D.classify_real(self.with_stop(stop), self.claude_dec)
                self.assertIsNone(got[0], got)
                self.assertEqual(got[2:], want[2:])
                self.assertIn("not a recognised completion", got[1])
                self.assertEqual(D.child_exit(got[0], got[2]), D.child_exit(want[0], want[2]))

    def test_e2b_a_reply_in_several_content_blocks(self):
        D = self.D
        text = lambda s: {"type": "text", "text": s}  # noqa: E731
        think = {"type": "thinking", "thinking": "hidden", "signature": "x"}
        for name, blocks, want in (
                ("text in two blocks", [text("a"), text("b\n")], "ab\n"),
                ("thinking before and between", [think, text("a"), think, text("b")], "ab"),
                ("redacted thinking", [{"type": "redacted_thinking", "data": "x"}, text("a")], "a"),
                ("a tool call among text", [text("a"), {"type": "tool_use", "id": "t", "name": "n", "input": {}}], None),
                ("a server tool result", [text("a"), {"type": "web_search_tool_result", "content": []}], None),
                ("an unknown block", [text("a"), {"type": "new_kind", "text": "b"}], None),
                ("text that is no string", [text("a"), {"type": "text", "text": None}], None),
                ("a block that is no object", [text("a"), "b"], None),
                ("content that is a string", "ab", None)):
            with self.subTest(name):
                r = json.loads(json.dumps(self.rec))
                r["response"]["content"] = blocks
                cls = D.classify_real(r, self.claude_dec)[0]
                self.assertEqual(cls, None if want is None else "completed")  # never a part of a reply as the whole
                if want is not None:
                    self.assertEqual(D.anthropic_view(r["response"]), ("end_turn", want))

    def test_e3_the_branch_is_the_decisions_provider_never_the_replys_shape(self):
        D = self.D
        # an Anthropic-shaped record under a Grok decision, and an OpenRouter-shaped one under a Claude decision
        self.assertIsNone(D.classify_real(self.rec, self.grok_dec)[0])
        self.assertIsNone(D.classify_real(self.grok_rec, self.claude_dec)[0])
        self.assertEqual(D.classify_real(self.grok_rec, self.grok_dec)[0], "completed")  # controls
        self.assertEqual(D.classify_real(self.rec, self.claude_dec)[0], "completed")
        # no decision, or one without the field: #188's OpenRouter branch, so an Anthropic reply is not recognised
        self.assertIsNone(D.classify_real(self.rec)[0])
        self.assertIsNone(D.classify_real(self.rec, {k: v for k, v in self.claude_dec.items()
                                                     if k != "profile-provider"})[0])
        self.assertEqual(D.classify_real(self.grok_rec)[0], "completed")
        for other in ("openai", None, "Anthropic", ""):
            with self.subTest(provider=other):
                self.assertIsNone(D.classify_real(self.rec, dict(self.claude_dec, **{"profile-provider": other}))[0])

    def test_e4_identity_contract_bookkeeping_and_rejections(self):
        D = self.D
        dec = self.claude_dec
        other = dict(self.rec, **{"model-reported": "claude-opus-5-5"})
        self.assertEqual(D.classify_real(other, dec)[0], "unverified")
        self.assertEqual(D.classify_real(dict(self.rec, **{"identity-ok": False}), dec)[0], "unverified")
        self.assertEqual(D.classify_real(dict(self.rec, **{"provider-reported": "xAI"}), dec)[0], "unverified")
        for over in ({"contract-ok": False}, {"contract-violation": "input tokens above the bound"},
                     {"contract-ok": None}):
            with self.subTest(over=over):
                self.assertIsNone(D.classify_real(dict(self.rec, **over), dec)[0])
        unsettled = dict(self.rec, settled=False)
        self.assertEqual(D.classify_real(unsettled, dec)[0::4], ("unsettled", "-"))
        self.assertEqual(D.classify_real(self.with_stop("max_tokens", unsettled), dec)[0::4], ("length", "-"))
        for stop in ("end_turn", "max_tokens", "refusal"):  # settled, and an error beside a whole reply: chat() writes no such record
            with self.subTest(error=stop):
                got = D.classify_real(dict(self.with_stop(stop), error="something"), dec)
                self.assertEqual((got[0], got[1]), (None, "a settled reply whose record notes an error"))
        for resp in ({**self.rec["response"], "error": {"type": "api_error"}},
                     {**self.rec["response"], "type": "error"}, {**self.rec["response"], "role": "user"},
                     {**self.rec["response"], "content": "text"},
                     {**self.rec["response"], "content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}]},
                     {**self.rec["response"], "content": [{"type": "text", "text": 5}]}):
            with self.subTest(resp=resp):
                self.assertIsNone(D.classify_real(dict(self.rec, response=resp), dec)[0])
        thinking = {**self.rec["response"], "content": [{"type": "thinking", "thinking": "...", "signature": "s"},
                                                        {"type": "text", "text": "OK"}]}
        self.assertEqual(D.classify_real(dict(self.rec, response=thinking), dec)[0], "completed")
        rej = dict(self.rec, status=429, response=None, error="refused: HTTP", settled=True, **{
            "rejection": {"status": 429, "error-type": "rate_limit_error"}, "identity-ok": False, "cost-known": False})
        self.assertEqual(D.classify_real(rej, dec)[:3], ("rejected", D.classify_real(rej, dec)[1], "429"))
        self.assertIsNone(D.classify_real(dict(rej, status=529, rejection=None), dec)[0])


    def report(self, rec, dec, tag):
        import contextlib
        import io
        st = self.dir / f"st-{tag}"
        priv = st / f"dispatch-{tag}"
        priv.mkdir(parents=True, mode=0o700)
        os.chmod(priv, 0o700)
        resp = priv / "response.json"
        resp.write_text(json.dumps(rec))
        os.chmod(resp, 0o600)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = self.D.report_real(SimpleNamespace(state_dir=st), 0, resp, dec)
        return rc, buf.getvalue(), st

    def test_e5_report_real_reads_the_record_by_the_decisions_provider(self):
        D = self.D
        rc, out, st = self.report(self.rec, self.claude_dec, "ok")
        self.assertEqual(rc, 0, out)
        self.assertIn("Response (REAL Anthropic API): HTTP 200", out)
        self.assertNotIn("OpenRouter", out)
        self.assertEqual((st / "response-content.txt").read_text(), M.MOCK_TEXT)
        self.assertTrue((st / "dispatch-ok" / "reply.txt.binding.json").exists(), "the verified reply was not published")
        rc, out, st = self.report(self.with_stop("max_tokens"), self.claude_dec, "len")
        self.assertEqual(rc, D.INCOMPLETE_RC, out)
        self.assertIn("INCOMPLETE", out)
        self.assertIn("stop_reason max_tokens", out)
        self.assertFalse((st / "response-content.txt").exists())
        self.assertEqual((st / D.INCOMPLETE_CONTENT).read_text(), M.MOCK_TEXT)
        for stop, want in (("refusal", "refused"), ("tool_use", "stop_reason 'tool_use' is not 'end_turn'"),
                           (None, "stop_reason None is not 'end_turn'")):
            with self.subTest(stop=stop):
                rc, out, st = self.report(self.with_stop(stop), self.claude_dec, f"s-{stop}")
                self.assertEqual(rc, D.UNVERIFIED_RC, out)
                self.assertIn(want, out)
                self.assertFalse((st / "response-content.txt").exists())
        # a record in the other provider's shape is never a success, whichever way round
        for rec, dec, tag in ((self.grok_rec, self.claude_dec, "x1"), (self.rec, self.grok_dec, "x2")):
            with self.subTest(tag=tag):
                rc, out, st = self.report(rec, dec, tag)
                self.assertEqual(rc, D.UNVERIFIED_RC, out)
                self.assertFalse((st / "response-content.txt").exists())
        rc, out, _ = self.report(self.grok_rec, self.grok_dec, "g")  # control: #188's report, unchanged
        self.assertEqual(rc, 0, out)
        self.assertIn("Response (REAL OpenRouter)", out)
        self.assertNotIn("Anthropic", out)
        rc, out, _ = self.report(dict(self.rec, **{"contract-ok": False, "contract-violation": "input tokens 9 above"}),
                                 self.claude_dec, "cv")
        self.assertEqual(rc, D.UNVERIFIED_RC, out)
        self.assertIn("Contract violation: input tokens 9 above", out)


# main() in a fresh interpreter, as LAUNCH, with every step after the checks marked in a file instead of taken: the
# live price fetch, the transport's opener and route.supervise (the only process start)
ORDER_LAUNCH = GUARD + """
import importlib.util, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("grok_dispatch_order", sys.argv[1])
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
OR = D._load("grok_openrouter", "openrouter.py")
OR.TEST_STATE_ROOT = Path(sys.argv[2])
marks = Path(sys.argv[3])


def mark(what):
    with open(marks, "a", encoding="utf-8") as fh:
        fh.write(what + "\\n")


def live_prices(ids):
    mark("price fetch")
    raise OSError("the order test fetches no price")


def opener():
    mark("opener")
    raise OSError("the order test opens no connection")


def supervise(command, task_id, state, timeout, repair_exit_codes=()):
    mark("supervise")
    return 3
OR.live_prices, OR.OPENER_FACTORY = live_prices, opener
D._load("grok_route", "route.py").supervise = supervise
sys.exit(D.main(sys.argv[4:]))
"""


class CheckOrder(Base):
    """The coordinator's ruling (e): the checks that moved after the decision's verification (destinations, key, spend
    ledger, request log) still come before any price fetch, reservation, file write or process, on the OpenRouter
    path too."""

    def setUp(self):
        super().setUp()
        self.br = T.load("grok_brief_route_order", "brief_route.py")
        self.root = self.dir / "state-root"
        self.grok, self.anth = self.root / "holdshort" / "grok", self.root / "holdshort" / "anthropic"

    def claude_policy(self):
        p = self.real_policy()
        claude = json.loads(json.dumps(CLAUDE_PROFILE))
        lead = next(pr for pr in p["profiles"] if pr["id"] == p["economics"]["lead-direct-profile"])
        p["profiles"] = [claude, lead]
        T.live_profile_dates(p, self._today)
        p["prices"] = {"fetched-at": p["prices"]["fetched-at"], HAIKU: {"input-per-mtok": 0.1, "output-per-mtok": 0.5},
                       lead["model"]: p["prices"][lead["model"]]}
        p["authorization"]["destinations"] = ["anthropic (provider)"]
        return p

    def run_main(self, policy, base, env_keys, extra=()):
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", policy)
        dp = self.write("decision.json", self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text())))
        env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "Antropic_API")}
        env.update(env_keys)
        marks = self.dir / "marks.txt"
        marks.unlink(missing_ok=True)
        cmd = [sys.executable, "-c", ORDER_LAUNCH, str(GROK / "dispatch.py"), str(self.root), str(marks), "--brief",
               str(bp), "--policy", str(pp), "--decision", str(dp), "--base-url", base, "--state-dir",
               str(self.dir / "state"), "--real", *extra]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        return p, marks

    def assert_nothing_after(self, p, marks, want, log=None):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED: " + want, p.stdout)
        self.assertIn("No request sent; no process started.", p.stdout)
        self.assertFalse(marks.exists(), f"a step after the checks ran: {marks.read_text() if marks.exists() else ''}")
        for d, names in ((self.grok, ("spend.jsonl", "spend.jsonl.head", "spend.jsonl.lock", "decisions-used.txt",
                                      "decisions-used.txt.auth", "decisions-used.txt.lock", "requests.jsonl")),
                         (self.anth, ("spend.jsonl", "spend.jsonl.head", "spend.jsonl.lock", "requests.jsonl"))):
            for name in names:
                self.assertFalse((d / name).exists(), f"{d / name} was written")
        if log is not None:
            self.assertFalse(log.exists(), f"the request log {log} was created")
        state = self.dir / "state"
        self.assertFalse(state.exists() and any(state.glob("dispatch-*")), "an authorization was issued")
        self.assertFalse((state / "watchdog-state.json").exists())

    def test_o1_openrouter_path_each_moved_check_refuses_before_anything(self):
        okey = {"OPENROUTER_API_KEY": DUMMY}
        nodest = self.real_policy()
        nodest["authorization"]["destinations"] = ["xai (provider)"]
        cases = (("destination missing", nodest, okey, (),
                  "real mode needs authorization destinations openrouter and xai; missing: openrouter", None),
                 ("key missing", self.real_policy(), {"ANTHROPIC_API_KEY": ADUMMY}, (), "OPENROUTER_API_KEY is not set",
                  None),
                 ("spend ledger of the other account", self.real_policy(), okey,
                  ("--spend-ledger", str(self.anth / "spend.jsonl")), "real mode keeps one spend ledger per user, at ",
                  None),
                 ("request log = the replay ledger", self.real_policy(), okey,
                  ("--request-log", str(self.grok / "decisions-used.txt")), "the request log", None),
                 ("request log = the other account's ledger", self.real_policy(), okey,
                  ("--request-log", str(self.anth / "spend.jsonl")), "the request log", None),
                 ("request log = a protected file under another name", self.real_policy(), okey,
                  ("--request-log", str(self.grok / "." / "spend.jsonl.head")), "the request log", None))
        for name, policy, keys, extra, want, log in cases:
            with self.subTest(name):
                p, marks = self.run_main(policy, T.REAL_BASE, keys, extra)
                self.assert_nothing_after(p, marks, want, log)
                self.assertNotIn(DUMMY, p.stdout + p.stderr)
        # control: with every check passing, the next step (the live price fetch) is reached and marked
        p, marks = self.run_main(self.real_policy(), T.REAL_BASE, okey)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertEqual(marks.read_text().split("\n")[0], "price fetch")

    def test_o2_claude_path_each_moved_check_refuses_before_anything(self):
        akey = {"ANTHROPIC_API_KEY": ADUMMY}
        cases = (("key missing", {"OPENROUTER_API_KEY": DUMMY}, (), "ANTHROPIC_API_KEY (or Antropic_API) is not set"),
                 ("spend ledger of the other account", akey, ("--spend-ledger", str(self.grok / "spend.jsonl")),
                  "real mode keeps one spend ledger per user, at "),
                 ("request log = the other account's ledger", akey, ("--request-log", str(self.grok / "spend.jsonl")),
                  "the request log"))
        for name, keys, extra, want in cases:
            with self.subTest(name):
                p, marks = self.run_main(self.claude_policy(), ANTHROPIC_BASE, keys, extra)
                self.assert_nothing_after(p, marks, want)
                self.assertNotIn(ADUMMY, p.stdout + p.stderr)


_MISSING = object()


class ClaudeRealDispatchRefusals(Base):
    DISPATCH = GROK / "dispatch.py"

    def setUp(self):
        super().setUp()
        self.br = T.load("grok_brief_route_ca8", "brief_route.py")
        self.state_root = self.dir / "state-root"
        base = self.state_root / "holdshort"
        self.ledger, self.spend = base / "grok" / "decisions-used.txt", base / "anthropic" / "spend.jsonl"
        self.log = base / "anthropic" / "requests.jsonl"

    def run_dispatch(self, policy, base=ANTHROPIC_BASE, akey=True, extra=(), okey=False):
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", policy)
        dp = self.write("decision.json", self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text())))
        env = {k: v for k, v in os.environ.items() if k not in ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "Antropic_API")}
        if akey:
            env["ANTHROPIC_API_KEY"] = ADUMMY
        if okey:
            env["OPENROUTER_API_KEY"] = DUMMY
        cmd = [sys.executable, "-c", LAUNCH, str(self.DISPATCH), str(self.state_root), "--brief", str(bp),
               "--policy", str(pp), "--decision", str(dp), "--base-url", base, "--state-dir", str(self.dir / "state"),
               "--real", *extra]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)

    def assert_refused(self, p, want):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        refused = [line for line in p.stdout.splitlines() if line.startswith("REFUSED: ")]
        self.assertEqual(len(refused), 1, p.stdout)
        self.assertIn(want, refused[0])
        self.assertFalse((self.dir / "state" / "watchdog-state.json").exists())
        self.assertFalse(self.log.exists(), "a request was logged")
        self.assertFalse(self.spend.exists() and self.spend.read_text().strip(), "spend was reserved")
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip(), "the decision was consumed")
        self.assertNotIn(ADUMMY, p.stdout + p.stderr)

    def claude_only(self, **profile_over):
        # the Claude profile is the only one that can be dispatched; #189's Gate 5 still needs the policy's lead
        # (lead-grok-FAKE, never dispatched) to compare against direct
        p = self.real_policy()
        claude = dict(json.loads(json.dumps(CLAUDE_PROFILE)), **profile_over)
        claude["qualified-identity"].update({"provider": claude["provider"], "model-id": claude["model"]})
        lead = next(pr for pr in p["profiles"] if pr["id"] == p["economics"]["lead-direct-profile"])
        p["profiles"] = [claude, lead]
        T.live_profile_dates(p, self._today)
        model = claude["model"]
        p["prices"] = {"fetched-at": p["prices"]["fetched-at"], model: {"input-per-mtok": 0.1, "output-per-mtok": 0.5},
                       lead["model"]: p["prices"][lead["model"]]}
        p["authorization"]["destinations"] = [f"{claude['provider']} (provider)"]
        return p

    def test_c8_unsupported_provider_wrong_base_url_and_missing_key(self):
        # a provider with no transport: refused once the decision is verified (at OpenRouter's base URL, the one #188's
        # first check admits for any decision not claiming "anthropic")
        self.assert_refused(self.run_dispatch(self.claude_only(provider="openai", model="openai/gpt-x"), base=T.REAL_BASE),
                            "real mode has no transport for provider 'openai'")
        self.assert_refused(self.run_dispatch(self.claude_only(provider="openai", model="openai/gpt-x")),
                            "real mode accepts only the base URL https://openrouter.ai/api/v1")
        self.assert_refused(self.run_dispatch(self.claude_only(), base=T.REAL_BASE),
                            "real mode for provider anthropic accepts only the base URL https://api.anthropic.com")
        for base in ("https://api.anthropic.com/v1", "http://api.anthropic.com", "https://api.anthropic.com//",
                     "https://api.anthropic.com.evil.example"):
            with self.subTest(base=base):
                self.assert_refused(self.run_dispatch(self.claude_only(), base=base),
                                    "real mode for provider anthropic accepts only the base URL https://api.anthropic.com")
        self.assert_refused(self.run_dispatch(self.claude_only(), akey=False), "ANTHROPIC_API_KEY (or Antropic_API) is not set")

    def test_c8e_the_policys_stop_at_is_held_to_the_limit_of_the_decisions_provider(self):
        def with_stop(policy, stop):
            policy["allowances"]["stop-at-usd"] = stop
            return policy
        for stop in (45.000001, 50, 0, -1, True, "45", None):
            with self.subTest(claude=stop):
                self.assert_refused(self.run_dispatch(with_stop(self.claude_only(), stop)), "real mode needs allowances.stop-at-usd in (0, 45.0]")
        # at the limit the next check is reached
        self.assert_refused(self.run_dispatch(with_stop(self.claude_only(), 45)), "billing qualification is not established")
        for stop in (4.500001, 45):
            with self.subTest(grok=stop):
                self.assert_refused(self.run_dispatch(with_stop(self.real_policy(), stop), base=T.REAL_BASE, okey=True),
                                    "real mode needs allowances.stop-at-usd in (0, 4.5]")

    def refused_line(self, p):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        return [line for line in p.stdout.splitlines() if line.startswith("REFUSED: ")][0]

    def test_c8d_a_grok_decision_is_bound_to_openrouter_and_its_ledger_with_188s_texts(self):
        # the provider is the decision's: a Grok decision may not use Anthropic's base URL or Anthropic's ledger. The
        # review of b5dcb309 (F3) and the coordinator: a Grok decision's refusals keep #188's exact texts
        p = self.real_policy()
        T.live_profile_dates(p, self._today)
        for base in (ANTHROPIC_BASE, "https://api.x.ai/v1", "http://openrouter.ai/api/v1", "https://openrouter.ai/api/v2",
                     "http://127.0.0.1:9"):
            with self.subTest(base=base):
                r = self.run_dispatch(p, base=base, okey=True)
                self.assertEqual(self.refused_line(r), "REFUSED: real mode accepts only the base URL "
                                                        "https://openrouter.ai/api/v1")
                self.assert_refused(r, "real mode accepts only the base URL")
        OR = T.load("grok_openrouter_c8d", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        grok_ledger = OR.spend_ledger_path()
        for given in (self.spend, self.dir / "x.jsonl"):  # the Anthropic ledger, or any other file
            with self.subTest(given=given.name):
                r = self.run_dispatch(p, base=T.REAL_BASE, okey=True, extra=("--spend-ledger", str(given)))
                self.assertEqual(self.refused_line(r), "REFUSED: " + OR.fixed_path_problem(given, grok_ledger,
                                                                                            "spend ledger"))
                self.assert_refused(r, "real mode keeps one spend ledger per user, at ")
        self.assertNotIn(DUMMY, self.run_dispatch(p, base=ANTHROPIC_BASE, okey=True).stdout)
        self.assertFalse((self.dir / "x.jsonl").exists())

    def test_c8e_a_claude_decisions_refusals_name_anthropics_url_and_ledger(self):
        p = self.claude_only()
        for base in (T.REAL_BASE, "https://api.anthropic.com/v1"):
            with self.subTest(base=base):
                self.assertEqual(self.refused_line(self.run_dispatch(p, base=base)),
                                 "REFUSED: real mode for provider anthropic accepts only the base URL "
                                 "https://api.anthropic.com")
        r = self.run_dispatch(p, extra=("--spend-ledger", str(self.dir / "x.jsonl")))
        self.assertIn("REFUSED: real mode keeps one spend ledger per user, at " + str(self.spend), self.refused_line(r))

    def test_c8f_the_claim_read_before_verification_never_blocks_or_decides(self):
        # _claimed_provider() only words the first refusals: a regular file read without blocking, up to
        # brief_route.DECISION_MAX_BYTES, parsed with plain json.loads. Anything that gives no plain string provider
        # is no claim (None): the first check then accepts either base URL, and the verified checks decide
        D = T.load("grok_dispatch_ca_c8f", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        fifo = self.dir / "decision.fifo"
        os.mkfifo(fifo)
        t0 = time.monotonic()
        self.assertIsNone(D._claimed_provider(SimpleNamespace(decision=fifo)))
        self.assertLess(time.monotonic() - t0, 5)
        f = self.dir / "claim.json"
        for content, want in ((b"", None), (b"[1]", None), (b"{", None), (b'{"profile-provider": 5}', None),
                              (b'{"profile-provider": null}', None), (b"\xff\xfe", None),
                              (json.dumps({"profile-provider": "anthropic"}).encode(), "anthropic"),
                              (json.dumps({"profile-provider": "xai"}).encode(), "xai"),
                              (json.dumps({"profile-provider": "XAI"}).encode(), "xai"),
                              (json.dumps({"route": "delegate"}).encode(), "xai")):  # #188's decision: no field
            with self.subTest(content=content[:40]):
                f.write_bytes(content)
                self.assertEqual(D._claimed_provider(SimpleNamespace(decision=f)), want)
        self.assertIsNone(D._claimed_provider(SimpleNamespace(decision=self.dir / "absent.json")))
        self.assertIsNone(D._claimed_provider(SimpleNamespace()))
        # no claim: either base URL passes the first check (the two-URL wording for any other); a claim keeps its own
        for content in (b"{", None):
            if content is None:
                arg = SimpleNamespace(decision=fifo)
            else:
                f.write_bytes(content)
                arg = SimpleNamespace(decision=f)
            for base in (T.REAL_BASE, T.REAL_BASE + "/", ANTHROPIC_BASE, ANTHROPIC_BASE + "/"):
                arg.base_url = base
                self.assertIsNone(D.real_base_problem(arg))
            arg.base_url = "https://api.x.ai/v1"
            self.assertEqual(D.real_base_problem(arg), "real mode accepts only the base URL https://openrouter.ai/api/v1 "
                                                       "(provider xai, through OpenRouter) or https://api.anthropic.com "
                                                       "(provider anthropic, direct)")
        f.write_bytes(json.dumps({"profile-provider": "xai"}).encode())
        self.assertEqual(D.real_base_problem(SimpleNamespace(decision=f, base_url=ANTHROPIC_BASE)),
                         "real mode accepts only the base URL https://openrouter.ai/api/v1")
        # a false claim changes only the wording: a Grok decision claiming anthropic is still refused at Anthropic's URL
        p = self.real_policy()
        T.live_profile_dates(p, self._today)
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", p)
        dec = self.br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE, spend_ledger=None, request_log=None,
                               policy=pp, brief=bp, decision=self.write("decision.json", dict(dec, **{
                                   "profile-provider": "anthropic"})), ledger=None, state_dir=self.dir / "state")
        OR.TEST_STATE_ROOT = self.state_root
        self.assertIn("decision", D.verify(args)[2])

    def test_c8g_a_claude_decision_over_1_mib_is_claimed_and_dispatchable(self):
        # second review of b5dcb309..39e95499, R1: the claim read 1 MiB + 1 bytes, so a valid Claude decision between
        # 1 MiB and brief_route.DECISION_MAX_BYTES read as 'xai', and no base URL passed both checks
        D = T.load("grok_dispatch_ca_c8g", "dispatch.py")
        OR = D._load("grok_openrouter", "openrouter.py")
        OR.TEST_STATE_ROOT = self.state_root
        br = D._load("grok_brief_route", "brief_route.py")
        p = self.claude_only()
        extra = json.loads(json.dumps(p["profiles"][0]))
        for i in range(6):  # each fails Gate 1 on its long provider name, which the decision quotes
            pr = json.loads(json.dumps(extra))
            pr["id"], pr["provider"] = f"padding-{i}", "p" * 90000
            pr["qualified-identity"]["host-profile-id"] = pr["id"]  # Gate 1 refuses it before its identity is read
            p["profiles"].append(pr)
        bp, pp = self.write("brief.json", self.brief()), self.write("policy.json", p)
        dec = br.decide(json.loads(bp.read_text()), json.loads(pp.read_text()))
        dp = self.write("decision.json", dec)
        size = dp.stat().st_size
        self.assertEqual((dec["route"], dec["profile-provider"]), ("delegate", "anthropic"))
        self.assertGreater(size, 1024 * 1024 + 1)
        self.assertLessEqual(size, br.DECISION_MAX_BYTES)
        args = SimpleNamespace(real_openrouter=True, base_url=ANTHROPIC_BASE, spend_ledger=None, request_log=None,
                               policy=pp, brief=bp, decision=dp, ledger=None, state_dir=self.dir / "state",
                               anthropic_qualification=None)
        self.assertEqual(D._claimed_provider(args), "anthropic")
        self.assertIsNone(D.real_base_problem(args))
        brief, given, why = D.verify(args)
        self.assertIsNone(why)
        self.assertEqual(args.spend_ledger, self.state_root / "holdshort" / "anthropic" / "spend.jsonl")
        # over the decision bound: no claim (either base URL passes the first check; brief_route refuses the file)
        big = self.dir / "too-big.json"
        big.write_bytes(json.dumps({"profile-provider": "anthropic", "pad": "x" * br.DECISION_MAX_BYTES}).encode())
        self.assertIsNone(D._claimed_provider(SimpleNamespace(decision=big)))

    def test_c8i_a_dispatch_refused_before_its_decision_is_verified_leaves_only_188s_empty_folder(self):
        # GPT review of 69e6a613: as in #188 (whose tests P4 and P6 rely on it) the private grok/ folder is made before the
        # decision is read; no file, and nothing of Anthropic's
        false = self.write("false.json", {"profile-provider": "anthropic", "route": "delegate"})
        for change, extra, want in (({"FAKE": True}, (), '"FAKE": false exactly'),
                                    ({}, ("--decision", str(false)), "decision hash does not match")):
            with self.subTest(want):
                self.assert_refused(self.run_dispatch({**self.claude_only(), **change}, extra=extra), want)
                self.assertEqual([p.relative_to(self.state_root).as_posix() for p in sorted(self.state_root.rglob("*"))],
                                 ["holdshort", "holdshort/grok"])
                self.assertEqual((self.state_root / "holdshort" / "grok").stat().st_mode & 0o777, 0o700)

    def test_c8b_the_unqualified_tracked_record_refuses_before_the_decision_is_used(self):
        self.assert_refused(self.run_dispatch(self.claude_only()),
                            "Anthropic dispatch adapter refused: live modeled-token billing qualification is not established")

    def test_c8c_claude_request_params_are_refused(self):
        # early break test of 2c62ef46: all but reasoning and temperature were dropped without a word, and the call sent
        for params, named in (({"reasoning": {"effort": "low"}}, "'reasoning'"), ({"temperature": 0}, "'temperature'"),
                              ({"thinking": {"type": "enabled"}, "system": "x", "cache_control": {"type": "ephemeral"}},
                               "'cache_control', 'system', 'thinking'"),
                              ({"a\nREFUSED: b": 1, "temperature": 0}, "'temperature', 1 other name (not shown)"), ([], "not an object"), (["x"], "not an object"),
                              ("", "not an object"), (None, "not an object"), (0, "not an object")):
            with self.subTest(params=params):
                self.assert_refused(self.run_dispatch(self.claude_only(**{"request-params": params})), named)
        # a key put where a name belongs is not printed, nor any piece of it (a tester of 2e1d0e44)
        for name in (ADUMMY, "sk-ant-" + "Zq" * 20, "x " + ADUMMY, "abcdefgh" * 6):
            p = self.run_dispatch(self.claude_only(**{"request-params": {name: 1}}))
            self.assert_refused(p, "1 other name (not shown)")
            self.assertFalse([name[i:i + 8] for i in range(len(name) - 7) if name[i:i + 8] in p.stdout + p.stderr])
        # control: an empty object asks for nothing; the next check answers
        self.assert_refused(self.run_dispatch(self.claude_only(**{"request-params": {}})), "billing qualification")

    def test_c8h_the_help_names_both_destinations(self):
        D = T.load("grok_dispatch_help", "dispatch.py")
        self.assertIn("to OpenRouter or Anthropic's API", " ".join(D._parser().format_help().split()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
