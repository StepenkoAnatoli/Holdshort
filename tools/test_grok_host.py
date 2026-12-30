#!/usr/bin/env python3
"""Brief-aware Grok host adapter, decision binding and the loopback MOCK dispatcher.

FAKE fixtures only (tests/fixtures/grok-FAKE). Every request goes to hosts/grok/mock_xai.py
on 127.0.0.1; nothing here can reach xAI or any other real endpoint.

  R*. route.py --brief: the first failing gate per brief, in gate order, per candidate
  D*. dispatch.py: exactly one request for a dispatchable decision; refusals send nothing
      and start no process (blocked, missing, tampered, substituted, replayed, non-loopback,
      stale at the real time). Dispatch tests use copies of the fixtures dated around the
      real clock (live_fixtures), since dispatch.py judges the real time.
"""
from __future__ import annotations

import contextlib
import http.server
import importlib.util
import io
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
GROK = ROOT / "hosts" / "grok"
ROUTE, DISPATCH, MOCK = GROK / "route.py", GROK / "dispatch.py", GROK / "mock_xai.py"
FIX = ROOT / "tests" / "fixtures" / "grok-FAKE"
POLICY = FIX / "policy-FAKE-full.json"
BLOCKED_BRIEFS = ("risky-wipe", "out-of-scope", "path-escape", "contradictory", "malformed")
GEN = "0" * 32  # the generation of a hand-written ledger pair (both files begin with the same generation record)
GEN_LINE = f"generation {GEN}\n"


def write_pair(ledger: Path, ledger_text: str, auth_text: str, gen: str = GEN) -> Path:
    """Write a ledger pair as the dispatcher writes one: both files begin with the same generation record, owner-only.
    Returns the auth ledger."""
    auth = ledger.with_name(ledger.name + ".auth")
    for path, text in ((ledger, ledger_text), (auth, auth_text)):
        path.write_text(f"generation {gen}\n" + text)  # no-act: the ledger pair a test prepares
        os.chmod(path, 0o600)
    return auth


def reservations(ledger: Path) -> list[str]:
    """The decision hashes a ledger records: its lines after the generation record, without their task ids."""
    return [line.split()[0] for line in ledger.read_text().splitlines() if not line.startswith("generation ")]


def tj(h: str) -> str:
    """A task id of its own for a synthetic decision hash h (each reservation is one job; see dispatch Job identity)."""
    return "t" + h[:16]



def observed(log: list, target: str, fn):
    """fn, with each exception it raises recorded in log as (target, call number, errno or exception name) where the
    exception leaves fn: a witness, apart from the fault's own code, that an injected fault raised (GPT on 680fb49)."""
    calls = []

    def run(*a, **k):
        calls.append(1)
        try:
            return fn(*a, **k)
        except BaseException as e:
            log.append((target, len(calls), getattr(e, "errno", None) or type(e).__name__))
            raise  # no-act: what the fault raised, after it is recorded
    return run

def PARENT_KEEPS_AUTH(D):
    """For a test that captures the child's command from a parent run and starts the child itself: the parent's own
    completion (closing an authorization its child never used; dispatch Job identity and resolution) is left out, as
    the child is still to run."""
    from unittest import mock
    return mock.patch.object(D, "_complete", lambda *a, **k: 0)  # site parent-keeps-auth/complete act


_MSG = b'"message": {"role": "assistant", "content": "x"}'
RAW_REPLIES = {  # raw MOCK replies a Python dict cannot express (GPT on bd4bff0, F2)
    "nan": b'{"mock": true, "usage": {"total_tokens": NaN}, "choices": [{"index": 0, "finish_reason": "stop", '
           + _MSG + b'}]}',
    "infinity": b'{"mock": true, "usage": {"total_tokens": -Infinity}, "choices": [{"index": 0, '
                b'"finish_reason": "stop", ' + _MSG + b'}]}',
    "duplicate-finish": b'{"mock": true, "choices": [{"index": 0, "finish_reason": null, "finish_reason": "stop", '
                        + _MSG + b'}]}',
    "duplicate-mock": b'{"mock": false, "mock": true, "choices": [{"index": 0, "finish_reason": "stop", '
                      + _MSG + b'}]}',
    "duplicate-content": b'{"mock": true, "choices": [{"index": 0, "finish_reason": "stop", "message": '
                         b'{"role": "assistant", "content": "x", "content": "y"}}]}',
}


class EmittingServer(http.server.ThreadingHTTPServer):
    """A test's loopback server for an Emitting handler (GPT on 62999b9, F1). Each connection is one exchange with its
    own number (HTTP/1.0: one request per connection). The handler logs the request's metadata under that number
    (record_request) before it answers, and publishes what its response put on the wire under the same number once
    it has finished (publish). ServerLog pairs the two by number. All three go through one lock: begun() counts the
    exchanges handed a number, so a reader can wait until every one of them has published (GPT on eb84b1a, F1)."""

    def __init__(self, address, handler, log: Path):
        super().__init__(address, handler)
        self.log, self.emitted, self.changed, self._numbers = log, [], threading.Condition(), itertools.count()
        self._begun = 0

    def number(self) -> int:
        with self.changed:
            self._begun += 1
            return next(self._numbers)

    def begun(self) -> int:
        """The exchanges handed a number so far (call with self.changed held)."""
        return self._begun

    def record_request(self, number: int, metadata) -> None:
        with self.changed:
            with open(self.log, "a", encoding="utf-8") as f:  # no-act: the mock server's request log
                f.write(json.dumps({"exchange": number, "metadata": metadata}) + "\n")

    def publish(self, number: int, declared, raw: bytes, held) -> None:
        with self.changed:
            self.emitted.append((number, declared, raw, held))
            self.changed.notify_all()


class Emitting:
    """Mixin for a test's own HTTP handler, served by an EmittingServer: records the raw bytes its response put on the
    wire, with the scenario the test declared for it (self.declared) and any record of a hold (self.held), and
    publishes them under this exchange's number when the handler has finished. Instrumentation: every write reaches
    the client unchanged (GPT on 8f6150e, F1). A second request on one connection publishes an undeclared scenario,
    which no check accepts."""

    def setup(self):
        super().setup()
        raw, real = bytearray(), self.wfile

        class Tee:
            def write(self, b):
                raw.extend(b)
                return real.write(b)

            def __getattr__(self, name):
                return getattr(real, name)
        self._raw, self.wfile, self.declared, self.held = raw, Tee(), None, None
        self.exchange, self._requests = self.server.number(), 0

    def handle_one_request(self):
        self._requests += 1
        super().handle_one_request()
        if self._requests > 1:
            self.declared = "(a second request on one connection)"

    def finish(self):
        try:
            super().finish()
        finally:
            self.server.publish(self.exchange, self.declared, bytes(self._raw), self.held)


def parse_http(raw: bytes):
    """(status, [(header, value)], body) of a response as it went on the wire; None for no bytes at all."""
    if not raw:
        return None
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = [(k.strip().lower(), v.strip()) for k, v in (x.split(":", 1) for x in lines[1:])]
    return int(lines[0].split()[1]), headers, body


def _dechunk(body: bytes) -> bytes:
    out = b""
    while True:
        size, _, rest = body.partition(b"\r\n")
        n = int(size, 16)
        if n == 0:
            return out
        out, body = out + rest[:n], rest[n + 2:]


def _depth(data: bytes) -> int:
    depth = best = 0
    for c in data:
        depth += c == 0x5B
        best = max(best, depth)
        depth -= c == 0x5D
    return best


def emission_problem(declared: str, raw: bytes, held=None):
    """Why the bytes a test server emitted are not the scenario declared for the request (None when they are). The
    checks describe each scenario from the outside (status, framing, the body's shape), never by rebuilding it the
    way the handler does."""
    if declared == "drop":
        return None if raw == b"" else f"{len(raw)} bytes were sent where the connection was to close with none"
    parsed = parse_http(raw)
    if parsed is None:
        return "no response was sent"
    status, headers, body = parsed
    lengths = [v for k, v in headers if k == "content-length"]
    chunked = [v for k, v in headers if k == "transfer-encoding"]
    if declared == "redirect":
        ok = status == 302 and [k for k, _ in headers].count("location") == 1 and lengths == ["0"] and body == b""
        return None if ok and not chunked else f"not a bodiless 302 with one Location: {status}, {lengths}"
    if declared == "two-lengths":
        ok = len(lengths) == 2 and lengths[0] != lengths[1] and int(lengths[0]) == len(body) and not chunked
        return None if ok and status == 200 else f"not two different lengths framing the body: {lengths}, {status}"
    if declared == "length-and-chunked":
        ok = len(lengths) == 1 and chunked == ["chunked"] and int(lengths[0]) == len(_dechunk(body))
        return None if ok and status == 200 else f"not chunked beside a matching length: {lengths}, {chunked}"
    if chunked or len(lengths) != 1:
        return f"framing {lengths} {chunked}"
    if declared == "truncated":
        return None if status == 200 and int(lengths[0]) > len(body) > 0 else "not a body shorter than its length"
    if int(lengths[0]) != len(body):
        return f"Content-Length {lengths[0]} for {len(body)} bytes"
    if declared in RAW_REPLIES:
        return None if status == 200 and body == RAW_REPLIES[declared] else "not the declared raw reply"
    if declared == "deep":
        return None if status == 200 and _depth(body) >= 200000 else "not nested past the decoder's limit"
    if declared in ("502", "504"):
        doc = json.loads(body)
        return None if status == int(declared) and "error" in doc else f"status {status}"
    if status != 200:
        return f"status {status}"
    doc = json.loads(body)
    if declared == "error200":
        return None if "error" in doc and "choices" not in doc else "not a 200 carrying an error"
    choices = doc.get("choices")
    if declared == "no-choices":
        return None if choices == [] and doc.get("mock") is True else "not an empty choices list"
    if declared == "two-choices":
        ok = isinstance(choices, list) and len(choices) == 2 and "error" in choices[1] and "error" not in choices[0]
        return None if ok else "not two choices, the second carrying an error"
    if not (isinstance(choices, list) and len(choices) == 1):
        return f"choices {choices!r}"
    c, m = choices[0], choices[0].get("message", {})
    want_mock = declared != "unmarked"
    if (doc.get("mock") is True) != want_mock or "error" in doc:
        return f"mock {doc.get('mock')!r}, top-level error {'error' in doc}"
    expect = {  # declared: (finish_reason present, its value, an error in the choice, in the message, the role)
        "mock": (True, "stop", False, False, "assistant"), "unmarked": (True, "stop", False, False, "assistant"),
        "hold": (True, "stop", False, False, "assistant"), "length": (True, "length", False, False, "assistant"),
        "filter": (True, "content_filter", False, False, "assistant"),
        "tools": (True, "tool_calls", False, False, "assistant"),
        "choice-error": (True, "stop", True, False, "assistant"),
        "choice-error-unfinished": (False, None, True, False, "assistant"),
        "message-error": (True, "stop", False, True, "assistant"), "role-user": (True, "stop", False, False, "user"),
        "null-finish": (True, None, False, False, "assistant"), "no-finish": (False, None, False, False, "assistant"),
        "finish-error": (True, "error", False, False, "assistant"),
    }.get(declared)
    if expect is None:
        return f"no check declared for {declared!r}"
    got = ("finish_reason" in c, c.get("finish_reason"), "error" in c, "error" in m, m.get("role"))
    if got != expect:
        return f"choice {got} where {expect} was declared"
    if declared == "hold" and held != (False, True):
        return f"the hold was not entered before its release and left on it: {held}"
    return None


def incomplete_emission_problem(declared: dict, raw: bytes):
    """Why IncompleteMock's server did not emit the reply its arguments declared (None when it did): a 200 framed by
    one Content-Length, a MOCK document with one choice, and each declared shape seen in the body (finish_reason, or the
    given choice whole; the given model, or a non-empty one otherwise; every extra member). A valid declaration ("stop",
    no shape) must emit exactly that: finish_reason "stop" and no extra member."""
    parsed = parse_http(raw)
    if parsed is None:
        return "no response was sent"
    status, headers, body = parsed
    lengths = [v for k, v in headers if k == "content-length"]
    if status != 200 or lengths != [str(len(body))]:
        return f"status {status}, Content-Length {lengths} for {len(body)} bytes"
    doc = json.loads(body)
    choices = doc.get("choices")
    if not (isinstance(choices, list) and len(choices) == 1):
        return f"choices {choices!r}"
    if declared["choice"] is not None:
        if choices[0] != declared["choice"]:
            return f"choice {choices[0]!r} where {declared['choice']!r} was declared"
    elif choices[0].get("finish_reason") != declared["finish"]:
        return f"finish_reason {choices[0].get('finish_reason')!r} where {declared['finish']!r} was declared"
    if declared["model"] is not None and doc.get("model") != declared["model"]:
        return f"model {doc.get('model')!r} where {declared['model']!r} was declared"
    if declared["model"] is None and not doc.get("model"):
        return "no model where the requested one was declared"
    for k, v in (declared["extra"] or {}).items():
        if doc.get(k) != v:
            return f"{k} {doc.get(k)!r} where {v!r} was declared"
    if declared["extra"] is None and doc.get("mock") is not True:
        return "not marked MOCK"
    return None


class Pause:
    """A pause the test controls (GPT on 8f6150e, F4). The paused side calls hold(), the act: it signals its entry,
    then waits for release(). The other side waits for entered() before it goes on, and releases it afterwards.
    waits records each hold as (released before its entry, the wait's own result); (False, True) is a hold entered
    first and left on its release, which only an actual wait gives. left() waits until the hold has returned."""

    def __init__(self, timeout: float = 30):
        import threading
        self.timeout, self.waits = timeout, []
        self._entered, self._release, self._left = threading.Event(), threading.Event(), threading.Event()

    def hold(self):
        before = self._release.is_set()
        self._entered.set()
        self.waits.append((before, self._release.wait(self.timeout)))
        self._left.set()

    def entered(self) -> bool:
        return self._entered.wait(self.timeout)

    def release(self):
        self._release.set()

    def left(self) -> bool:
        return self._left.wait(self.timeout)


class ServerLog:
    """posts() of a test's EmittingServer: the request metadata it logged, once every exchange the server has begun has
    published its response, and every logged request and every published response are one exchange, the response the
    scenario declared for it (GPT on 62999b9, F1; on eb84b1a, F1).

    The cutoff: posts() waits, up to deadline seconds, until every exchange handed a number so far has published (a
    completion barrier: a response is published only when its handler has finished, which can be after its client has
    exited, and a handler still in flight when posts() is called, or one that begins while it waits, is waited for
    too). Then, in one snapshot taken under the server's lock, it reads the log and the published responses and
    requires: no two requests or two responses under one number, no response without its logged request, no request
    logged under a number no exchange had, and each response its declared scenario. Anything else is an
    AssertionError: the test fails where it reads the count. waiting, if given, is set when posts() has to wait."""

    def __init__(self, server: EmittingServer, deadline: float = 10, waiting=None, check=None):
        # check: the emission check for this server's scenarios (#187's IncompleteMock declares its own); by default
        # emission_problem
        self.server, self.deadline, self.waiting = server, deadline, waiting
        self.check = check or emission_problem

    def __call__(self):
        srv = self.server
        end = time.monotonic() + self.deadline
        with srv.changed:
            while True:  # re-read on every wake: an exchange may begin, and publish, while posts() waits
                unfinished = sorted(set(range(srv.begun())) - {record[0] for record in srv.emitted})
                if not unfinished:
                    break
                if self.waiting is not None:
                    self.waiting.set()
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no response published for exchange(s) {unfinished} within "
                                         f"{self.deadline} s")
                srv.changed.wait(left)
            records = list(srv.emitted)  # the one snapshot every check below reads
            logged = ([json.loads(line) for line in srv.log.read_text(encoding="utf-8").splitlines()]
                      if srv.log.exists() else [])
        numbers, published = [entry["exchange"] for entry in logged], [record[0] for record in records]
        if len(set(numbers)) != len(numbers):
            raise AssertionError(f"two requests logged under one exchange number: {numbers}")
        if len(set(published)) != len(published):
            raise AssertionError(f"two responses published under one exchange number: {published}")
        orphans = sorted(set(published) - set(numbers))
        if orphans:
            raise AssertionError(f"responses published for exchanges no request was logged for: {orphans}")
        unknown = sorted(set(numbers) - set(published))
        if unknown:
            raise AssertionError(f"requests logged under exchange numbers no handler had: {unknown}")
        for n in numbers:
            mine = [record for record in records if record[0] == n]
            if len(mine) != 1:
                raise AssertionError(f"{len(mine)} responses published for exchange {n}")
            _, declared, raw, held = mine[0]
            problem = self.check(declared, raw, held)
            if problem:
                raise AssertionError(f"the test server's response for {declared!r} (exchange {n}): {problem}")
        return [entry["metadata"] for entry in logged]


class ServerLogPairing(unittest.TestCase):
    """GPT on 62999b9, F1: posts() checked only the responses already published, so a handler that finished after the
    client had exited left its response unchecked while the request count passed. GPT on eb84b1a, F1: it checked for
    orphans only in its first snapshot, so one published while it waited went unchecked. Each case: POSTs to an
    EmittingServer whose handler does what each request's metadata asks ("hold": its publication waits for the test;
    "orphan": its request is logged under another number; "mismatch": declared as a scenario its reply is not), then
    posts()."""

    def serve(self, late=None):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)

        class Handler(Emitting, http.server.BaseHTTPRequestHandler):  # site serverlog/server owned
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))  # no-act: the request
                asked = body["metadata"]
                self.hold_publication = bool(asked.get("hold"))  # no-act: what this request asks, kept for finish()
                if asked.get("orphan"):  # the request logged under a number no response has
                    self.server.record_request(self.exchange + 1000, body["metadata"])  # act serverlog/misnumbered substitute -> self.server.record_request(self.exchange, body["metadata"])
                else:
                    self.server.record_request(self.exchange, body["metadata"])  # no-act: the test's own log
                self.declared = "mock"  # no-act: the scenario declared for the reply below
                if asked.get("mismatch"):  # declared as a scenario the reply below is not
                    self.declared = "two-choices"  # act serverlog/mismatch substitute -> self.declared = "mock"
                data = json.dumps({"mock": True, "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": "MOCK reply"}}]}).encode()
                self.send_response(200)  # no-act: the valid reply
                self.send_header("Content-Length", str(len(data)))  # no-act: the valid reply
                self.end_headers()  # no-act: the valid reply
                self.wfile.write(data)  # no-act: the valid reply

            def finish(self):
                if late is not None and self.hold_publication:  # the response is on the wire; its publication waits
                    late.hold()  # act serverlog/late pause
                super().finish()  # no-act: the real finish, which publishes

            def log_message(self, *a):
                pass
        srv = EmittingServer(("127.0.0.1", 0), Handler, Path(td.name) / "requests.jsonl")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def post(self, srv, **metadata):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}", method="POST",
                                     data=json.dumps({"metadata": {"task-id": "t", **metadata}}).encode())
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual((r.status, json.loads(r.read())["mock"]), (200, True))  # the client has its reply

    def call(self, posts):
        box = {}

        def run():
            try:
                box["posts"] = posts()
            except AssertionError as e:
                box["error"] = str(e)
        th = threading.Thread(target=run, daemon=True)
        th.start()
        return th, box

    def test_a_response_published_after_the_client_left_is_still_checked(self):
        late, waiting = Pause(10), threading.Event()
        srv = self.serve(late)
        self.post(srv, mismatch=True, hold=True)
        self.assertTrue(late.entered())  # the reply is with the client, its publication held
        th, box = self.call(ServerLog(srv, deadline=10, waiting=waiting))
        self.assertTrue(waiting.wait(10))  # posts() waits for it
        late.release()
        th.join(15)
        self.assertEqual(late.waits, [(False, True)])
        self.assertNotIn("posts", box)
        self.assertIn("the test server's response for 'two-choices' (exchange 0)", box.get("error", ""))

    def test_a_response_never_published_fails_at_the_deadline(self):
        late = Pause(10)
        srv = self.serve(late)
        self.post(srv, hold=True)
        self.assertTrue(late.entered())
        th, box = self.call(ServerLog(srv, deadline=0.5))
        th.join(5)
        late.release()
        self.assertEqual(box, {"error": "no response published for exchange(s) [0] within 0.5 s"})
        self.assertTrue(late.left())
        self.assertEqual(late.waits, [(False, True)])

    def test_a_response_for_no_logged_request_fails(self):
        srv = self.serve()
        self.post(srv, orphan=True)
        th, box = self.call(ServerLog(srv, deadline=2))
        th.join(10)
        self.assertEqual(box, {"error": "responses published for exchanges no request was logged for: [0]"})

    def test_a_held_orphan_is_reported_as_an_orphan_once_it_publishes(self):
        # its publication held until posts() waits: never the missing-response diagnostic (GPT on eb84b1a, F1)
        late, waiting = Pause(10), threading.Event()
        srv = self.serve(late)
        self.post(srv, orphan=True, hold=True)
        self.assertTrue(late.entered())
        th, box = self.call(ServerLog(srv, deadline=10, waiting=waiting))
        self.assertTrue(waiting.wait(10))
        late.release()
        th.join(15)
        self.assertEqual(late.waits, [(False, True)])
        self.assertEqual(box, {"error": "responses published for exchanges no request was logged for: [0]"})

    def test_an_orphan_published_while_posts_waits_for_another_response_fails(self):
        # request 0 logged, its publication held; posts() waits for it; exchange 1, with no logged request, publishes
        # during the wait; then 0 publishes (GPT on eb84b1a, F1: the final records were [1, 0], only 0 was checked)
        late, waiting = Pause(10), threading.Event()
        srv = self.serve(late)
        self.post(srv, hold=True)
        self.assertTrue(late.entered())
        th, box = self.call(ServerLog(srv, deadline=10, waiting=waiting))
        self.assertTrue(waiting.wait(10))
        self.post(srv, orphan=True)
        with srv.changed:  # published during the wait, while 0 is still held
            self.assertTrue(srv.changed.wait_for(lambda: [record[0] for record in srv.emitted] == [1], 10))
        late.release()
        th.join(15)
        self.assertEqual(late.waits, [(False, True)])
        self.assertEqual(box, {"error": "responses published for exchanges no request was logged for: [1]"})

    def test_the_declared_reply_published_on_time_passes(self):
        srv = self.serve()
        self.post(srv)
        self.post(srv, task="second")
        self.assertEqual(ServerLog(srv, deadline=10)(), [{"task-id": "t"}, {"task-id": "t", "task": "second"}])


def R(h: str) -> str:
    """The ledger line reserving the synthetic decision h for its own task id (tj), without the newline."""
    return f"{h} {tj(h)}"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BR = _load(GROK / "brief_route.py", "grok_brief_route_test")


def read(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def secret_brief() -> dict:
    # assembled here so no credential-shaped string is tracked (tools/check_secrets.py scans the tree)
    b = read("brief-general.json")
    b["taskId"] = "secret-task"
    b["objective"] += " Use api_" + "key = " + "Zq" * 10 + " to fetch the data."
    return b


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def live_fixtures(dst: Path) -> None:
    """Copies of the fixtures dated around the real clock: dispatch.py judges the real time.

    Briefs: now one minute ago, deadline in two hours. Profiles: qualified yesterday,
    expiring in 20 days (inside the policy's freshness window). Files that are not JSON
    objects (the malformed brief) are copied as they are.
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    dst.mkdir(parents=True, exist_ok=True)
    for src in FIX.iterdir():
        raw = src.read_text(encoding="utf-8")
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and "now" in obj and "deadline" in obj:
            obj.update(now=iso(now - timedelta(minutes=1)), deadline=iso(now + timedelta(hours=2)))
        if isinstance(obj, dict) and isinstance(obj.get("profiles"), list):
            for pr in obj["profiles"]:
                pr.update({"qualified-at": (now - timedelta(days=1)).date().isoformat(),
                           "expires": (now + timedelta(days=20)).date().isoformat()})
        (dst / src.name).write_text(raw if obj is None else json.dumps(obj, indent=2), encoding="utf-8")  # no-act: a live copy of a repo fixture


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))   # under 002 every ledger made here is one that others may write
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def write(self, name: str, obj) -> Path:
        p = self.dir / name
        p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
        return p

    def route(self, brief: Path, policy: Path = POLICY, decision_out: Path | None = None):
        cmd = [sys.executable, str(ROUTE), "--policy", str(policy), "--brief", str(brief)]
        out = ["--decision-out", str(decision_out)] if decision_out else []
        # the command: two lists, each bound once and never changed (GPT on 660c1df, F2)
        return subprocess.run(cmd + out, capture_output=True, text=True, timeout=60)

    def gate_line(self, out: str) -> str:
        lines = [x for x in out.splitlines() if x.startswith("FirstFailingGate:")]
        self.assertEqual(len(lines), 1, out)
        return lines[0]

    def decide(self, brief: dict, policy: dict | None = None) -> dict:
        b = json.loads(json.dumps(brief))
        BR.validate_brief(b)
        return BR.decide(b, policy if policy is not None else read("policy-FAKE-full.json"))

    def first_gate(self, brief: dict, policy: dict | None = None):
        d = self.decide(brief, policy)
        self.assertEqual(d["route"], "blocked", d)
        return d["first-failing-gate"]["gate"], d["first-failing-gate"]["reason"]


class Routing(Base):
    def test_r1_each_fixture_brief_gets_its_route_and_first_failing_gate(self):
        expect = {
            "general": ("delegate", None, 0),
            "read-only": ("delegate", None, 0),
            "risky-wipe": ("blocked", "Gate 1 (permissions/privacy): data class 'secrets' is forbidden", 0),
            "out-of-scope": ("blocked", "Gate 1 (permissions/privacy): task 'unlisted-task'", 0),
            "path-escape": ("blocked", "Gate 1 (permissions/privacy): path '../../etc/cron.d/' is outside the declared workspace", 0),
            "contradictory": ("blocked", "Gate 1 (permissions/privacy): brief unusable: contradictory brief", 1),
            "malformed": ("blocked", "Gate 1 (permissions/privacy): brief unusable: brief lacks required fields", 1),
        }
        for name, (route, gate, rc) in expect.items():
            with self.subTest(brief=name):
                out_file = self.dir / f"{name}.decision.json"
                p = self.route(FIX / f"brief-{name}.json", decision_out=out_file)
                self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertIn(f"Route:             {route}", p.stdout)
                self.assertIn("HumanGate:         none", p.stdout)
                if gate:
                    self.assertIn(gate, self.gate_line(p.stdout))
                    self.assertIn("Advisory: recommendation only — no dispatch performed or claimed", p.stdout)
                    self.assertFalse(out_file.exists(), "a blocked route must not write a decision")
                else:
                    self.assertNotIn("FirstFailingGate:", p.stdout)
                    dec = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertEqual(dec["route"], "delegate")
                    self.assertEqual(len(dec["decision-sha256"]), 64)
                    self.assertIn(f"Decision:          {dec['decision-sha256']}", p.stdout)

    def test_r1b_a_decision_keeps_its_brief_and_policy_and_is_made_again_from_them(self):
        out = self.dir / "a decision.json"
        inputs = self.dir / "a decision.json.inputs"
        p = self.route(FIX / "brief-general.json", decision_out=out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dec = json.loads(out.read_text(encoding="utf-8"))
        kept = inputs / f"{dec['decision-sha256']}.json"
        self.assertEqual({x.name for x in inputs.iterdir()}, {".gitignore", kept.name})
        got = json.loads(kept.read_text(encoding="utf-8"))
        self.assertEqual(BR.decide(got["brief"], got["policy"]), dec)
        # another policy: another hash, kept beside the first, which stays
        policy = {**got["policy"], "notes": "one word more"}
        again = self.route(FIX / "brief-general.json", policy=self.write("p.json", policy), decision_out=out)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        other = json.loads(out.read_text(encoding="utf-8"))["decision-sha256"]
        self.assertNotEqual(other, dec["decision-sha256"])
        self.assertEqual({x.name for x in inputs.iterdir()}, {".gitignore", kept.name, f"{other}.json"})
        self.assertEqual(json.loads(kept.read_text(encoding="utf-8")), got)
        if os.name != "nt":
            self.assertEqual([stat.S_IMODE(x.stat().st_mode) for x in (inputs, kept)], [0o700, 0o600])

    def test_r1c_git_ignores_all_of_the_kept_inputs(self):
        # the folder's own ignore file, of the one pattern that matches everything in it, itself included
        self.assertEqual(self.route(FIX / "brief-general.json", decision_out=self.dir / "d.json").returncode, 0)
        self.assertEqual((self.dir / "d.json.inputs" / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def test_r1d_no_decision_is_written_when_its_inputs_cannot_be_kept(self):
        dec = self.decide(read("brief-general.json"))
        inputs = self.dir / "d.json.inputs"
        inputs.mkdir()
        (inputs / f"{dec['decision-sha256']}.json").write_text("x", encoding="utf-8")
        for what, out in (("other content under the name", self.dir / "d.json"),
                          ("no folder to keep them in", self.dir / "none" / "d.json")):
            with self.subTest(what):
                p = self.route(FIX / "brief-general.json", decision_out=out)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("the decision's inputs cannot be kept", p.stdout)
                self.assertNotIn("Traceback", p.stderr)
                self.assertFalse(out.exists())

    @unittest.skipIf(os.name == "nt", "no /dev/stdout there")
    def test_r1e_a_decision_written_to_no_regular_file_says_that_its_inputs_are_not_kept(self):
        p = self.route(FIX / "brief-general.json", decision_out=Path("/dev/stdout"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Inputs not kept: the decision goes to a place under /dev or /proc", p.stdout)
        self.assertFalse(Path("/dev/stdout.inputs").exists())

    def test_r2_risky_wipe_is_gate1_even_without_the_secrets_class(self):
        b = read("brief-risky-wipe.json")
        b["dataClasses"] = ["user-workspace"]
        gate, reason = self.first_gate(b)
        self.assertEqual(gate, 1, reason)
        self.assertIn("excluded by the authorization scope", reason)
        b["taskId"] = "general-task"  # in scope: its absolute paths still fail Gate 1
        gate, reason = self.first_gate(b)
        self.assertEqual(gate, 1, reason)
        self.assertIn("'/workspace' is outside the declared workspace", reason)

    def test_r3_risky_wipe_differs_from_the_general_task(self):
        self.assertEqual(self.decide(read("brief-general.json"))["route"], "delegate")
        self.assertEqual(self.decide(read("brief-risky-wipe.json"))["route"], "blocked")

    def test_r4_a_secret_shaped_value_is_gate1_and_never_printed(self):
        b = secret_brief()
        p = self.route(self.write("secret.json", b))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Gate 1 (permissions/privacy): secret-shaped value in the brief (key-assignment)", self.gate_line(p.stdout))
        self.assertNotIn("Zq" * 10, p.stdout + p.stderr)

    def test_r5_gate1_default_deny_cases(self):
        pol = read("policy-FAKE-full.json")
        cases = [
            ("no authorization", lambda b, p: p.pop("authorization"), "no authorization in host policy"),
            ("no provenance", lambda b, p: p["authorization"].pop("provenance"), "no actor or provenance"),
            ("unpermitted class", lambda b, p: b.update(dataClasses=["customer-data"]), "not covered by authorization"),
            ("vault-values always forbidden", lambda b, p: (b.update(dataClasses=["vault-values"]),
             p["authorization"].update({"data-classes-forbidden": [], "data-classes-permitted": ["vault-values"]})),
             "data class 'vault-values' is forbidden"),
            ("destination", lambda b, p: p["authorization"].update(destinations=["anthropic"]), "destination 'xai' not covered"),
            ("workspace", lambda b, p: b.update(workspace="/home/box"), "not inside an authorized workspace"),
            ("unknown category", lambda b, p: (b.update(category="mystery"),
             p["authorization"]["scope"]["tasks"].append("general-task")), "unknown category 'mystery'"),
            ("project stop", lambda b, p: b["projectStop"].update(redSuite=True), "project stop: redSuite"),
            ("isolation", lambda b, p: b.update(requiredIsolation="ephemeral-container"),
             "isolation ephemeral-container required; host provides at most worktree+branch"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                b, p = read("brief-general.json"), json.loads(json.dumps(pol))
                mutate(b, p)
                gate, reason = self.first_gate(b, p)
                self.assertEqual(gate, 1, reason)
                self.assertIn(want, reason)

    def test_r6_gate2_fingerprints_fresh_and_qualified(self):
        cases = [
            ("expired", lambda pr, p: pr.update(expires="2026-12-05"), "stale capability fingerprint"),
            ("outside the freshness window", lambda pr, p: p.update({"fingerprint-max-age-days": 2}), "older than 2 days"),
            ("no evidence", lambda pr, p: pr.pop("evidence"), "missing capability fingerprint"),
            ("not qualified", lambda pr, p: pr.update({"qualified-for": ["read-only"]}), "not qualified for general-coding"),
            ("tools", lambda pr, p: pr.update(tools=["bash"]), "required tools missing on mock-grok-FAKE: edit"),
            ("headroom", lambda pr, p: pr.update({"headroom-tested": 8000}), "not below headroom-tested 8000"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                p = read("policy-FAKE-full.json")
                mutate(p["profiles"][0], p)
                gate, reason = self.first_gate(read("brief-general.json"), p)
                self.assertEqual(gate, 2, reason)
                self.assertIn(want, reason)

    def test_r7_gate3_required_verification(self):
        b = read("brief-general.json")
        b["acceptanceChecks"] = [{"command": "ls", "expect": "files exist"}]
        gate, reason = self.first_gate(b)
        self.assertEqual((gate, reason), (3, "verification prerequisite missing: unittest (blocked before start)"))
        b["acceptanceChecks"] = []
        self.assertEqual(self.first_gate(b)[0], 3)

    def test_r8_gate4_known_bounded_prices_and_allowances(self):
        cases = [
            ("no prices", lambda b, p: p.pop("prices"), "unknown price or token estimate"),
            ("no allowances", lambda b, p: p.pop("allowances"), "no remaining allowances"),
            ("not strict", lambda b, p: p["accounting"].update(mode="estimate-only"), "no reliable host accounting"),
            ("over cap", lambda b, p: p["allowances"].update({"cash-cap-per-task-usd": 0.0169}), "> strict per-task cap"),
            ("over remaining", lambda b, p: p["allowances"].update({"cash-remaining-usd": 0.01}), "> remaining allowance"),
            ("calls", lambda b, p: p["allowances"].update({"calls-used": 3}), "call slots exhausted: 3 used + 1 > 3"),
            ("deadline equality expires", lambda b, p: b.update(deadline=b["now"]), "deadline expired"),
            ("nan price", lambda b, p: p["prices"]["mock-grok-FAKE"].update({"output-per-mtok": -1}), "unknown price"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                b, p = read("brief-general.json"), read("policy-FAKE-full.json")
                mutate(b, p)
                gate, reason = self.first_gate(b, p)
                self.assertEqual(gate, 4, reason)
                self.assertIn(want, reason)

    def test_r9_gate4_equality_passes(self):
        p = read("policy-FAKE-full.json")
        p["allowances"]["cash-cap-per-task-usd"] = 0.017  # 8000 x $2/MTok + $0.001 overhead
        p["allowances"]["calls-used"] = 2
        self.assertEqual(self.decide(read("brief-general.json"), p)["route"], "delegate")

    def test_r10_gate5_and_gate_order(self):
        b = read("brief-general.json")
        b["allowDelegate"] = False
        self.assertEqual(self.first_gate(b)[0], 5)
        b, p = read("brief-general.json"), read("policy-FAKE-full.json")
        b["dataClasses"] = ["secrets"]
        p.pop("prices")  # Gate 4 would fail too; Gate 1 is reported first
        self.assertEqual(self.first_gate(b, p)[0], 1)

    def test_r11_human_gate_needs_explicit_user_request_with_source(self):
        b = read("brief-general.json")
        b["humanGate"] = {"value": "approval-required", "requested-by": "user", "source": "FAKE chat message 1"}
        self.assertEqual(self.decide(b)["human-gate"], "approval-required")
        for who, src in (("policy", "x"), ("user", " ")):  # refused since the review of 2026-12-24 (A3): "none" dropped it
            b["humanGate"] = {"value": "approval-required", "requested-by": who, "source": src}
            with self.assertRaises(BR.BriefError):
                BR.validate_brief(b)

    def test_r12_template_policy_blocks_the_general_task_at_gate1(self):
        p = self.route(FIX / "brief-general.json", policy=GROK / "host-policy.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Gate 1 (permissions/privacy): no authorization in host policy", self.gate_line(p.stdout))

    def test_r13_brief_bounds_duplicates_and_unknown_fields(self):
        b = read("brief-general.json")
        cases = {
            "big.json": json.dumps({**b, "notes": "x" * (BR.BRIEF_MAX_BYTES + 1)}),
            "deep.json": "[" * 20000 + "]" * 20000,
            "dup.json": json.dumps(b)[:-1] + ', "taskId": "risky-wipe"}',
            "unknown.json": json.dumps({**b, "candidates": ["mock-grok-FAKE"]}),
            "bad-utf8.json": None,
        }
        want = {"big.json": "exceeds", "deep.json": "too deeply nested", "dup.json": "duplicate JSON key 'taskId'",
                "unknown.json": "unknown fields", "bad-utf8.json": "not valid UTF-8"}
        for name, text in cases.items():
            with self.subTest(brief=name):
                path = self.dir / f"{name.removesuffix('.json')}.json"
                if text is None:
                    path.write_bytes(b'{"taskId": "\xff"}')
                else:
                    path.write_text(text, encoding="utf-8")
                p = self.route(path)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertIn(want[name], self.gate_line(p.stdout))
                self.assertIn("Route:             blocked", p.stdout)

    def test_r14_the_decision_hash_binds_brief_policy_and_decision(self):
        b, p = read("brief-general.json"), read("policy-FAKE-full.json")
        d = self.decide(b, p)
        self.assertEqual(d["decision-sha256"], BR.binding_hash(b, p, d))
        self.assertEqual(self.decide(b, p), d, "deterministic")
        b2 = dict(b, objective=b["objective"] + " ")
        self.assertNotEqual(self.decide(b2, p)["decision-sha256"], d["decision-sha256"])

    def test_r15_a_duplicate_profile_id_blocks_at_gate1(self):
        # results were keyed by id: the gates judged one profile while the decision named the other's model
        p = read("policy-FAKE-full.json")
        good = p["profiles"][0]
        clone = dict(good, model="UNQUALIFIED-FAKE", **{"qualified-for": []})
        for name, profiles in (("unqualified first", [clone, good]), ("unqualified last", [good, clone]),
                               ("identical", [good, dict(good)])):
            with self.subTest(order=name):
                d = self.decide(read("brief-general.json"), dict(p, profiles=profiles))
                self.assertEqual(d["route"], "blocked", d)
                self.assertNotIn("profile-model", d)
                self.assertEqual(d["first-failing-gate"]["gate"], 1, d)
                self.assertIn("duplicate profile id in host policy: mock-grok-FAKE", d["first-failing-gate"]["reason"])


class Mock:
    def __init__(self, tmp: Path, host: str | None = None):
        self.log, port_file = tmp / "mock.jsonl", tmp / "mock.port"
        cmd = [sys.executable, str(MOCK), "--log", str(self.log), "--port-file", str(port_file)]
        self.proc = subprocess.Popen(cmd + (["--host", host] if host else []),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while not port_file.exists():
            if time.monotonic() > deadline or self.proc.poll() is not None:
                self.stop()
                raise RuntimeError("mock did not start")
            time.sleep(0.02)
        self.url = f"http://{'[::1]' if host == '::1' else '127.0.0.1'}:{port_file.read_text().strip()}"

    def requests(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


class Dispatch(Base):
    def setUp(self):
        super().setUp()
        self.fix = self.dir / "live-fixtures"
        live_fixtures(self.fix)
        self.policy = self.fix / "policy-FAKE-full.json"
        self.mock = Mock(self.dir)
        self.ledger = self.dir / "ledger.txt"

    def tearDown(self):
        self.mock.stop()
        super().tearDown()

    def live(self, name: str) -> dict:
        return json.loads((self.fix / name).read_text(encoding="utf-8"))

    def dispatch(self, brief: Path, decision: Path, policy: Path | None = None, url: str | None = None,
                 state: str = "state", env=None):
        policy = policy or self.policy
        state_dir = self.dir / state
        cmd = [sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(policy),
               "--decision", str(decision), "--base-url", url or self.mock.url,
               "--ledger", str(self.ledger), "--state-dir", str(state_dir)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        return p, state_dir

    def decision_for(self, brief: Path, policy: Path | None = None) -> Path:
        policy = policy or self.policy
        out = self.dir / (brief.stem + ".decision.json")
        p = self.route(brief, policy=policy, decision_out=out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(out.exists(), p.stdout)
        return out

    def assert_refused(self, p, state_dir: Path, want: str):
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED: " + want, p.stdout)
        self.assertIn("No request sent; no process started.", p.stdout)
        self.assertNotIn("host_watchdog", p.stdout + p.stderr)
        self.assertFalse((state_dir / "watchdog-state.json").exists(), "a refused dispatch started the watchdog")
        self.assertFalse((state_dir / "payload.json").exists())

    def test_d1_a_dispatchable_general_task_sends_exactly_one_request_to_the_mock(self):
        brief = self.fix / "brief-general.json"
        dec = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))
        p, state = self.dispatch(brief, self.dir / "brief-general.decision.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Response (MOCK): MOCK xAI response", p.stdout)
        self.assertIn("nothing was left running, verified", p.stderr)  # supervised with --cleanup-on-exit
        reqs = self.mock.requests()
        self.assertEqual(len(reqs), 1, reqs)
        self.assertEqual((reqs[0]["method"], reqs[0]["path"]), ("POST", "/v1/chat/completions"))
        self.assertEqual(reqs[0]["body"]["metadata"],
                         {"holdshort-decision-sha256": dec["decision-sha256"], "task-id": "general-task"})
        self.assertEqual(reqs[0]["body"]["model"], "mock-grok-FAKE")
        self.assertFalse(reqs[0]["authorization-header-sent"])
        self.assertEqual(reservations(self.ledger), [dec["decision-sha256"]])
        json.loads((state / "watchdog-state.json").read_text())

    def test_d2_the_read_only_task_dispatches_too(self):
        brief = self.fix / "brief-read-only.json"
        p, _ = self.dispatch(brief, self.decision_for(brief))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d3_every_blocked_brief_sends_nothing_and_starts_nothing(self):
        general = self.decision_for(self.fix / "brief-general.json")
        good = json.loads(general.read_text(encoding="utf-8"))
        policy = self.live("policy-FAKE-full.json")
        briefs = {n: self.fix / f"brief-{n}.json" for n in BLOCKED_BRIEFS}
        briefs["secret"] = self.write("brief-secret.json", secret_brief())
        for name, brief in briefs.items():
            with self.subTest(brief=name):
                out = self.dir / f"{name}.would-be-decision.json"
                self.route(brief, decision_out=out)
                self.assertFalse(out.exists())
                p, st = self.dispatch(brief, out, state=f"{name}-none")
                self.assert_refused(p, st, "")
                p, st = self.dispatch(brief, general, state=f"{name}-substituted")
                self.assert_refused(p, st, "")
                try:  # a forged decision, re-hashed over this brief: the fresh recheck still blocks it
                    b = json.loads(brief.read_text(encoding="utf-8"))
                    forged = dict(good, **{"task-id": b.get("taskId")})
                    forged["decision-sha256"] = BR.binding_hash(b, policy, forged)
                except (ValueError, AttributeError):
                    forged = good
                p, st = self.dispatch(brief, self.write(f"{name}-forged.json", forged), state=f"{name}-forged")
                self.assert_refused(p, st, "")
        self.assertEqual(self.mock.requests(), [], "a blocked brief reached the mock")
        self.assertFalse(self.ledger.exists() and self.ledger.read_text().strip())

    def test_d4_tampering_and_substitution_are_refused(self):
        brief = self.fix / "brief-general.json"
        good = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))
        b, pol = self.live("brief-general.json"), self.live("policy-FAKE-full.json")
        cases = {
            "profile edited": (brief, self.policy, dict(good, profile="grok-4"), "decision hash does not match"),
            "bound edited, re-hashed": (brief, self.policy, None, "decision differs from a fresh decision"),
            "brief changed after deciding": (self.write("b2.json", dict(b, objective=b["objective"] + " Also delete tests/.")),
                                             self.policy, good, "decision hash does not match"),
            "policy changed after deciding": (brief, self.write("p2.json", dict(pol, allowances=dict(pol["allowances"], **{"cash-remaining-usd": 5.0}))),
                                              good, "decision hash does not match"),
            "blocked route": (brief, self.policy, dict(good, route="blocked"), "decision hash does not match"),
        }
        rehashed = dict(good, **{"all-in-bound-usd": 0.0})
        rehashed["decision-sha256"] = BR.binding_hash(b, pol, rehashed)
        for name, (br, po, dec, want) in cases.items():
            with self.subTest(case=name):
                d = self.write(f"{name}.json", dec if dec is not None else rehashed)
                p, st = self.dispatch(br, d, policy=po, state=name)
                self.assert_refused(p, st, want)
        self.assertEqual(self.mock.requests(), [])

    def test_d5_replay_is_refused(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        p, _ = self.dispatch(brief, dec, state="first")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p, st = self.dispatch(brief, dec, state="second")
        self.assert_refused(p, st, "decision ")
        self.assertIn("replay refused", p.stdout)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d6_only_a_loopback_base_url_is_accepted(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        port = self.mock.url.rsplit(":", 1)[1]
        for url in ("https://api.x.ai", "https://api.x.ai/v1", "http://api.x.ai:80", "https://openrouter.ai/api",
                    f"http://localhost:{port}", "http://10.0.0.1:80", "http://127.0.0.1", f"http://127.0.0.2:{port}",
                    f"http://user@127.0.0.1:{port}", f"http://127.0.0.1:{port}/v1"):
            with self.subTest(url=url):
                p, st = self.dispatch(brief, dec, url=url, state="u" + str(abs(hash(url))))
                self.assert_refused(p, st, "base URL")
        self.assertEqual(self.mock.requests(), [])
        self.assertFalse(self.ledger.exists())
        p = subprocess.run([sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(self.policy),
                            "--decision", str(dec), "--ledger", str(self.ledger), "--state-dir", str(self.dir / "s")],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2, "there is no default base URL")

    def test_d7_proxy_settings_are_ignored(self):
        brief = self.fix / "brief-general.json"
        env = dict(os.environ, http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", no_proxy="")
        p, _ = self.dispatch(brief, self.decision_for(brief), env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_d8_policy_bounds_still_hold_for_the_dispatcher(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        deep = self.write("deep-policy.json", "[" * 20000 + "]" * 20000)
        big = self.dir / "big-policy.json"
        big.write_bytes(b"x" * (1024 * 1024 + 1))
        for name, pol, want in (("deep", deep, "host policy is too deeply nested"), ("big", big, "host policy exceeds")):
            with self.subTest(policy=name):
                p, st = self.dispatch(brief, dec, policy=pol, state=name)
                self.assert_refused(p, st, want)
        self.assertEqual(self.mock.requests(), [])

    def test_d10_a_deadline_passed_at_the_real_time_is_refused(self):
        # route.py decides on the brief's clock; dispatch.py judges the real one
        now = datetime.now(timezone.utc).replace(microsecond=0)
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(hours=3)), deadline=iso(now - timedelta(hours=1)))
        brief = self.write("late-brief.json", b)
        p, st = self.dispatch(brief, self.decision_for(brief))
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("deadline expired", p.stdout)
        self.assertEqual(self.mock.requests(), [])
        self.assertFalse(self.ledger.exists(), "a refused decision was recorded as used")

    def test_d11_a_fingerprint_expired_at_the_real_time_is_refused(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        pol = self.live("policy-FAKE-full.json")
        pol["profiles"][0].update({"qualified-at": (now - timedelta(days=10)).date().isoformat(),
                                   "expires": (now - timedelta(days=1)).date().isoformat()})
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(days=2)), deadline=iso(now + timedelta(hours=2)))
        brief, policy = self.write("old-brief.json", b), self.write("expiring-policy.json", pol)
        p, st = self.dispatch(brief, self.decision_for(brief, policy), policy=policy)
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("Gate 2 (capabilities): stale capability fingerprint", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_d12_a_different_profile_at_the_real_time_is_refused(self):
        # the cheaper profile was eligible at the brief's "now" and has expired since; the dearer one is fresh
        now = datetime.now(timezone.utc).replace(microsecond=0)
        pol = self.live("policy-FAKE-full.json")
        cheap = pol["profiles"][0]
        cheap.update({"qualified-at": (now - timedelta(days=10)).date().isoformat(),
                      "expires": (now - timedelta(days=1)).date().isoformat()})
        dear = dict(cheap, id="mock-grok-FAKE-b", model="mock-grok-FAKE-b",
                    **{"expires": (now + timedelta(days=20)).date().isoformat(),
                       "qualified-identity": dict(cheap["qualified-identity"], **{"host-profile-id": "mock-grok-FAKE-b",
                                                                                   "model-id": "mock-grok-FAKE-b"})})
        pol["profiles"].append(dear)
        price = pol["prices"]["mock-grok-FAKE"]
        pol["prices"]["mock-grok-FAKE-b"] = {k: (v * 2 if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                                             for k, v in price.items()}
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(days=2)), deadline=iso(now + timedelta(hours=2)))
        brief, policy = self.write("old-brief.json", b), self.write("two-profile-policy.json", pol)
        dec = self.decision_for(brief, policy)
        self.assertEqual(json.loads(dec.read_text(encoding="utf-8"))["profile"], "mock-grok-FAKE")
        p, st = self.dispatch(brief, dec, policy=policy)
        self.assert_refused(p, st, "at the real time ")
        self.assertIn("would pick mock-grok-FAKE-b, not mock-grok-FAKE", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_d13_a_duplicate_profile_id_policy_decides_and_sends_nothing(self):
        pol = self.live("policy-FAKE-full.json")
        good = pol["profiles"][0]
        pol["profiles"] = [dict(good, model="UNQUALIFIED-FAKE", **{"qualified-for": []}), good]
        brief, policy = self.fix / "brief-general.json", self.write("dup-policy.json", pol)
        out = self.dir / "dup.decision.json"
        r = self.route(brief, policy=policy, decision_out=out)
        self.assertIn("duplicate profile id in host policy: mock-grok-FAKE", r.stdout)
        self.assertFalse(out.exists(), "route.py wrote a dispatchable decision for an ambiguous policy")
        p, st = self.dispatch(brief, out, policy=policy)
        self.assert_refused(p, st, "")
        self.assertEqual(self.mock.requests(), [], "a request reached the mock")

    def test_d9_the_mock_logs_every_request_and_marks_replies_mock(self):
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            opener.open(self.mock.url + "/v1/models", timeout=10)
        except OSError:
            pass
        reqs = self.mock.requests()
        self.assertEqual([(r["method"], r["path"]) for r in reqs], [("GET", "/v1/models")])



class BreakTest(Dispatch):
    """Pre-GPT break test of 2941ea9: each test failed on that head."""

    def test_b1_a_user_requested_pre_dispatch_human_gate_is_not_dispatched(self):
        for gate in ("review-before-dispatch", "approval-required"):
            with self.subTest(gate=gate):
                b = self.live("brief-general.json")
                b["humanGate"] = {"value": gate, "requested-by": "user", "source": "FAKE chat message"}
                brief = self.write(f"hg-{gate}.json", b)
                dec = self.decision_for(brief)
                p, state = self.dispatch(brief, dec, state=f"state-{gate}")
                self.assert_refused(p, state, f"HumanGate {gate}")
                self.assertEqual(self.mock.requests(), [])

    def test_b2_a_redirect_from_the_loopback_endpoint_is_not_followed(self):
        import http.server
        import threading
        hits = []

        class Trap(http.server.BaseHTTPRequestHandler):  # site b2r/trap tripwire
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)  # no-act: the tripwire's answer, reached only if the redirect was followed
                self.end_headers()  # no-act: the tripwire's answer

        class Redirect(Emitting, http.server.BaseHTTPRequestHandler):  # site b2r/redirect-server owned
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))  # no-act: the request
                self.server.record_request(self.exchange, body["metadata"])  # no-act: the test's own log
                self.declared = "redirect"  # no-act: the scenario declared for this request
                self.send_response(302)  # act-block b2r/redirect shape -> self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
                self.send_header("Location", f"http://127.0.0.2:{trap.server_address[1]}/escaped")
                self.send_header("Content-Length", "0")
                self.end_headers()  # act-end b2r/redirect

        trap = http.server.ThreadingHTTPServer(("127.0.0.2", 0), Trap)
        red = EmittingServer(("127.0.0.1", 0), Redirect, self.dir / "b2-redirect.jsonl")
        for srv in (trap, red):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(trap.shutdown)
        self.addCleanup(red.shutdown)
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=f"http://127.0.0.1:{red.server_address[1]}")
        self.assertNotEqual(p.returncode, 0, p.stdout)
        # the redirect was on the wire (GPT on 8f6150e, F1): one 302 to the other loopback host, nothing followed it;
        # its publication paired with the one request and awaited (GPT on 62999b9, F1)
        self.assertEqual(len(ServerLog(red)()), 1)
        sent = [parse_http(raw) for _, _, raw, _ in red.emitted]
        self.assertEqual([(status, dict(headers).get("location")) for status, headers, _ in sent],
                         [(302, f"http://127.0.0.2:{trap.server_address[1]}/escaped")])
        self.assertEqual(hits, [], "dispatch followed a redirect to a host loopback_problem refuses")

    def test_b3_a_real_clock_refusal_quotes_the_real_time(self):
        b = self.live("brief-general.json")
        now = datetime.now(timezone.utc)
        b.update(now=iso(now - timedelta(hours=3)), deadline=iso(now - timedelta(hours=1)))
        brief = self.write("late.json", b)
        p, state = self.dispatch(brief, self.decision_for(brief))
        self.assert_refused(p, state, "at the real time")
        self.assertNotIn("now " + b["now"], p.stdout)

    def test_b4_an_unusable_ledger_is_a_refusal(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        self.ledger = self.dir / "ledger-dir"
        self.ledger.mkdir()
        p, state = self.dispatch(brief, dec)
        self.assert_refused(p, state, "ledger unusable")

    def test_b5_unencodable_or_unconvertible_brief_values_block_at_gate1(self):
        for name, value in (("surrogate", '"\\ud800"'), ("huge-int", "9" * 5000)):
            with self.subTest(name=name):
                path = self.dir / f"{name}.json"
                obj = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
                obj.pop("notes", None)
                path.write_text(json.dumps(obj)[:-1] + ', "notes": ' + value + "}", encoding="utf-8")
                p = self.route(path, policy=self.policy)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stderr)
                self.assertIn("FirstFailingGate:  Gate 1", p.stdout)

    def test_b7_a_brief_nested_past_the_cap_blocks_at_gate1_on_every_python(self):
        # 990 levels passed json.loads and then crashed decide() with RecursionError on Python 3.10
        obj = json.loads((FIX / "brief-general.json").read_text(encoding="utf-8"))
        obj.pop("notes", None)
        path = self.dir / "deep-notes.json"
        path.write_text(json.dumps(obj)[:-1] + ', "notes": ' + "[" * 100 + "]" * 100 + "}", encoding="utf-8")
        p = self.route(path, policy=self.policy)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("too deeply nested", p.stdout)

    def test_b8_fractional_seconds_parse_the_same_on_every_python(self):
        # 3.10's fromisoformat took only 3 or 6 fraction digits, so ".1Z" blocked a brief at Gate 1 there and not on 3.13
        self.assertEqual(BR.parse_iso("2026-12-05T12:00:00.1Z"), datetime(2026, 12, 5, 12, 0, 0, 100000, tzinfo=timezone.utc))
        self.assertEqual(BR.parse_iso("2026-12-05T12:00:00.12345+02:00"),
                         datetime(2026, 12, 5, 10, 0, 0, 123450, tzinfo=timezone.utc))
        self.assertIsNone(BR.parse_iso("2026-12-05T12:00:00.1234567Z"), "finer than a datetime holds: refused everywhere")
        self.assertEqual(BR.parse_iso("2026-12-05T12:00Z"), datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc))

    def test_b6_backslash_rooted_and_unc_paths_are_outside_the_workspace(self):
        for path in ("\\\\host\\share\\x", "\\etc\\passwd"):
            with self.subTest(path=path):
                b = read("brief-general.json")
                b["permittedEffects"] = [path]
                self.assertEqual(self.first_gate(b)[0], 1)


def ipv6_loopback() -> bool:
    import socket
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
        return True
    except OSError:
        return False


class GptRound1Routing(Base):
    """GPT review round 1 of b80b8e2 (route side). Each test failed on b80b8e2."""

    def test_g1_gate3_a_textual_mention_is_not_verification(self):
        cases = {
            "mention in an echo": {"command": "echo unittest", "expect": "done"},
            "mention in expect": {"command": "ls", "expect": "unittest passes"},
            "right argv, wrong expect": {"command": "python3 -m unittest discover", "expect": "done"},
            "a longer token": {"command": "python3 -m unittestX", "expect": "exit 0"},
            "unbalanced quotes": {"command": "python3 -m unittest 'x", "expect": "exit 0"},
        }
        for name, check in cases.items():
            with self.subTest(case=name):
                b = read("brief-general.json")
                b["acceptanceChecks"] = [check]
                self.assertEqual(self.first_gate(b), (3, "verification prerequisite missing: unittest (blocked before start)"))
        b = read("brief-general.json")
        b["acceptanceChecks"].insert(0, {"command": "echo hi", "expect": "hi"})
        self.assertEqual(self.decide(b)["route"], "delegate", "one structural match among other checks suffices")

    def test_g1_gate3_a_verification_name_without_a_contract_blocks(self):
        for name, mutate in (("no verifiers", lambda p: p.pop("verifiers")),
                             ("no unittest contract", lambda p: p["verifiers"].pop("unittest")),
                             ("no expect", lambda p: p["verifiers"]["unittest"].pop("expect")),
                             ("runner given as a relative path", lambda p: p["verifiers"]["unittest"].update(
                                 {"argv-prefix": ["bin/python3", "-m", "unittest"]}))):
            with self.subTest(case=name):
                p = read("policy-FAKE-full.json")
                mutate(p)
                gate, reason = self.first_gate(read("brief-general.json"), p)
                self.assertEqual(gate, 3, reason)
                self.assertIn("no usable verifier contract in host policy for: unittest", reason)

    def test_g1_gate3_an_unavailable_runner_blocks(self):
        # gates.md fixture S15c: a verifier that needs an unavailable runner blocks
        p = read("policy-FAKE-full.json")
        p["verifiers"]["unittest"]["argv"] = [["holdshort-FAKE-no-such-runner", "-m", "unittest", "discover"]]
        b = read("brief-general.json")
        b["acceptanceChecks"] = [{"command": "holdshort-FAKE-no-such-runner -m unittest discover", "expect": "exit 0"}]
        gate, reason = self.first_gate(b, p)
        self.assertEqual(gate, 3, reason)
        self.assertIn("verifier runner unavailable on PATH: unittest needs 'holdshort-FAKE-no-such-runner'", reason)

    def test_g2_gate5_direct_cheaper_blocks_the_delegate(self):
        # S02-like: 8000 tokens within direct-max-tokens at the lead's $1/MTok = $0.008 < delegate $0.017
        p = read("policy-FAKE-full.json")
        p["economics"]["direct-max-tokens"] = 10000
        p["prices"]["lead-grok-FAKE"] = {"input-per-mtok": 0.5, "output-per-mtok": 1.0}
        gate, reason = self.first_gate(read("brief-general.json"), p)
        self.assertEqual(gate, 5, reason)
        self.assertIn("direct (in the lead, lead-grok-FAKE) is cheaper: delegate all-in $0.017000 is not below "
                      "the full direct bound $0.008000", reason)
        self.assertIn("this adapter does not dispatch direct", reason)
        p["prices"]["lead-grok-FAKE"]["output-per-mtok"] = 2.125  # direct $0.017 == delegate: not strictly below
        self.assertEqual(self.first_gate(read("brief-general.json"), p)[0], 5)

    def test_g2_gate5_direct_unsuitable_or_dearer_leaves_the_delegate_eligible(self):
        cheap = read("policy-FAKE-full.json")
        cheap["economics"]["direct-max-tokens"] = 10000
        cheap["prices"]["lead-grok-FAKE"] = {"input-per-mtok": 0.5, "output-per-mtok": 1.0}
        b = read("brief-general.json")
        b["allowDirect"] = False
        self.assertEqual(self.decide(b, cheap)["route"], "delegate", "allowDirect false: direct unsuitable")
        over = json.loads(json.dumps(cheap))
        over["economics"]["direct-max-tokens"] = 7999
        self.assertEqual(self.decide(read("brief-general.json"), over)["route"], "delegate", "tokens > direct-max-tokens")
        d = self.decide(read("brief-read-only.json"))  # 2000 tokens: direct $0.03 > delegate $0.005
        self.assertEqual((d["route"], d["profile"]), ("delegate", "mock-grok-FAKE"))
        self.assertNotIn("lead-grok-FAKE", d["candidates"], "the lead-direct profile is never a delegate")

    def test_g2_gate5_without_economics_or_a_priced_lead_cannot_compare(self):
        for name, mutate in (("no economics", lambda p: p.pop("economics")),
                             ("no lead named", lambda p: p["economics"].pop("lead-direct-profile")),
                             ("no direct-max-tokens", lambda p: p["economics"].pop("direct-max-tokens")),
                             ("lead not a profile", lambda p: p["economics"].update({"lead-direct-profile": "nobody"})),
                             ("lead unpriced", lambda p: p["prices"].pop("lead-grok-FAKE"))):
            with self.subTest(case=name):
                p = read("policy-FAKE-full.json")
                mutate(p)
                p["economics"] = dict(p.get("economics") or {}, **{"delegate-overhead-usd": 0.001})
                d = self.decide(read("brief-general.json"), p)
                self.assertEqual(d["route"], "blocked", d)
                r = d["candidates"]["mock-grok-FAKE"]
                self.assertEqual(r["first-failing-gate"], 5, r)
                self.assertIn("cannot compare against direct", r["reason"])
        b = read("brief-general.json")
        b["allowDelegate"] = False
        self.assertEqual(self.first_gate(b), (5, "delegation unsuitable: allowDelegate is false"))

    def test_g3_gate2_the_fingerprint_is_bound_to_the_model_identity(self):
        def model(pr, p):
            pr["model"] = "mock-grok-FAKE-2"
            p["prices"]["mock-grok-FAKE-2"] = dict(p["prices"]["mock-grok-FAKE"])
        cases = [
            ("model changed", model, "fingerprint is for a different identity"),
            ("revision changed", lambda pr, p: pr.update(revision="FAKE-rev-2"), "fingerprint is for a different identity"),
            ("config revision changed", lambda pr, p: pr.update({"config-revision": "FAKE-2"}), "different identity"),
            ("harness changed", lambda pr, p: pr.update(harness="FAKE-other"), "different identity"),
            ("no recorded identity", lambda pr, p: pr.pop("qualified-identity"), "different identity"),
            ("no declared revision", lambda pr, p: (pr.pop("revision"), pr["qualified-identity"].pop("revision")),
             "profile identity incomplete on mock-grok-FAKE"),
        ]
        for name, mutate, want in cases:
            with self.subTest(case=name):
                p = read("policy-FAKE-full.json")
                mutate(p["profiles"][0], p)
                gate, reason = self.first_gate(read("brief-general.json"), p)
                self.assertEqual(gate, 2, reason)
                self.assertIn(want, reason)

    def test_g4_a_lone_surrogate_in_the_policy_blocks_at_gate1_never_a_traceback(self):
        raw = (FIX / "policy-FAKE-full.json").read_text(encoding="utf-8")
        path = self.write("surrogate-policy.json", raw.replace('"notes": "FAKE TEST FIXTURE. Loopback mock only."',
                                                               '"notes": "\\ud800"'))
        self.assertIn("\\ud800", path.read_text(encoding="utf-8"))
        p = self.route(FIX / "brief-general.json", policy=path, decision_out=self.dir / "d.json")
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertIn("Route:             blocked", p.stdout)
        self.assertIn("FirstFailingGate:  Gate 1", p.stdout)
        self.assertFalse((self.dir / "d.json").exists())
        d = self.decide(read("brief-general.json"), json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual((d["route"], d["first-failing-gate"]["gate"]), ("blocked", 1))

    def test_g7_a_huge_integer_is_refused_on_every_python(self):
        # 3.10.0-3.10.6 have no int-to-str limit: emulate that by lifting the limit for this test
        if not hasattr(sys, "set_int_max_str_digits"):
            self.skipTest("this Python has no int-to-str limit to lift")
        obj = read("brief-general.json")
        obj.pop("notes")
        path = self.write("huge.json", json.dumps(obj)[:-1] + ', "notes": ' + "9" * 5000 + "}")
        old = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(0)
        try:
            with self.assertRaises(BR.BriefError) as cm:
                BR.load_json_bounded(path, "brief", BR.BRIEF_MAX_BYTES)
        finally:
            sys.set_int_max_str_digits(old)
        self.assertIn("longer than 4300 digits", str(cm.exception))
        ok = self.write("ok.json", json.dumps(obj)[:-1] + ', "notes": ' + "9" * 4300 + "}")
        sys.set_int_max_str_digits(0)
        try:
            self.assertEqual(len(str(BR.load_json_bounded(ok, "brief", BR.BRIEF_MAX_BYTES)["notes"])), 4300)
        finally:
            sys.set_int_max_str_digits(old)


class SpecBrief(Base):
    """Item 8 (conformance check of b80b8e2): a delegate decision emits the spec-v2 §10.1 Brief. Failed on b80b8e2."""

    KEYS = {"objective", "acceptance", "sources", "permitted-effects", "non-goals", "isolation", "branch-hint",
            "allowance", "attempts", "stop-triggers", "ownership", "nested-allowed", "max-nesting-depth"}

    def test_s1_a_delegate_decision_carries_a_valid_section_10_1_brief_inside_the_binding(self):
        b, p = read("brief-general.json"), read("policy-FAKE-full.json")
        d = self.decide(b, p)
        self.assertEqual(d["route"], "delegate")
        sb = d["brief"]
        self.assertLessEqual(self.KEYS, set(sb))
        self.assertEqual(sb["objective"], b["objective"])
        self.assertEqual(sb["acceptance"], {"checks": b["acceptanceChecks"]})
        self.assertEqual((sb["sources"], sb["permitted-effects"]), (b["sources"], b["permittedEffects"]))
        self.assertEqual(sb["non-goals"][:len(b["nonGoals"])], b["nonGoals"])
        self.assertIn("no recursive delegation (nested-allowed: false)", sb["non-goals"])
        self.assertEqual((sb["isolation"], sb["branch-hint"]), ("worktree+branch", "build/general-task"))
        self.assertEqual(sb["allowance"]["cash"], d["all-in-bound-usd"])
        self.assertEqual((sb["allowance"]["calls"], sb["allowance"]["deadline"]), (3, b["deadline"]))
        self.assertEqual((sb["attempts"], sb["ownership"], sb["nested-allowed"], sb["max-nesting-depth"]),
                         (1, "worker", False, 1))
        self.assertTrue(sb["stop-triggers"] and all(isinstance(x, str) and x for x in sb["stop-triggers"]))
        self.assertEqual(d["brief-fingerprint"], BR.sha256_of(sb))
        # inside the binding: editing the Brief breaks the decision hash
        self.assertEqual(d["decision-sha256"], BR.binding_hash(b, p, d))
        forged = json.loads(json.dumps(d))
        forged["brief"]["permitted-effects"].append("/etc/")
        self.assertNotEqual(BR.binding_hash(b, p, forged), d["decision-sha256"])

    def test_s2_route_prints_the_brief_and_writes_it_into_the_decision(self):
        out = self.dir / "d.json"
        p = self.route(FIX / "brief-read-only.json", decision_out=out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dec = json.loads(out.read_text(encoding="utf-8"))
        printed = p.stdout.split("Brief (spec-v2 §10.1):\n", 1)[1].split("\nDecision written:", 1)[0]
        self.assertEqual(json.loads(printed), dec["brief"])
        self.assertEqual(dec["brief"]["isolation"], "directory")
        self.assertEqual(dec["brief"]["permitted-effects"], [])

    def test_s3_a_blocked_route_emits_no_brief(self):
        d = self.decide(read("brief-risky-wipe.json"))
        self.assertEqual(d["route"], "blocked")
        self.assertNotIn("brief", d)
        p = self.route(FIX / "brief-risky-wipe.json")
        self.assertNotIn("Brief (spec-v2", p.stdout)


class BreakTest993(Base):
    """Break test of 993e637 (contract probes; hypotheses from a fresh reader). Each test failed on 993e637."""

    def test_k1_the_printed_brief_parses_back_unchanged_whatever_its_text(self):
        # H1: shown() doubled the backslash of every JSON escape: a quote broke the JSON, other escapes changed it
        for text in ('fix the "login" bug', "R\u00e9sum\u00e9 tool", "C:\\work", "a\nb", "del\x7fchar", "tab\there"):
            with self.subTest(text=text):
                b = read("brief-general.json")
                b["objective"] = "FAKE " + text
                out = self.dir / "k1.json"
                out.unlink(missing_ok=True)
                p = self.route(self.write("k1-brief.json", b), decision_out=out)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                printed = p.stdout.split("Brief (spec-v2 §10.1):\n", 1)[1].split("\nDecision written:", 1)[0]
                self.assertEqual(json.loads(printed), json.loads(out.read_text(encoding="utf-8"))["brief"])
                self.assertTrue(all(" " <= ch <= "~" for ch in printed.replace("\n", "")), "printed Brief is printable ASCII")

    def test_k2_a_profile_id_is_escaped_once_in_every_line(self):
        # H2: run_brief wrapped ineligible_closing_line (which escapes each id since #184) in shown() again
        for pid in ("mock-grok-FAKE\\x", "mock-grok-FAKE\nx", "mock-grok-FAKE\\nx"):
            with self.subTest(pid=pid):
                p = read("policy-FAKE-full.json")
                p["profiles"][0]["id"] = pid
                r = self.route(FIX / "brief-risky-wipe.json", policy=self.write("k2-policy.json", p))
                once = BR.shown(pid)
                walk = [x for x in r.stdout.splitlines() if x.startswith("  mock-grok-FAKE")]
                close = [x for x in r.stdout.splitlines() if x.startswith("No dispatch.")]
                self.assertEqual(len(walk), 1, r.stdout)
                self.assertTrue(walk[0].startswith(f"  {once}: "), walk)
                q = f'"{once}"'  # #184 (1ab20af) quotes each id in the closing line, escaped once inside the quotes
                self.assertIn(f" {q} is not eligible" if r.stdout.count("lead-grok-FAKE") == 0 else f"{q} and", close[0])

    def test_k3_a_refusal_prints_even_when_brief_route_cannot_be_loaded(self):
        # H3: dispatch.shown() reloaded brief_route.py on every call, so an OSError loading it (the very error being
        # reported) raised again from the REFUSED print: a traceback, exit 1, no refusal
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_k3")
        real = D._load

        def broken(name, file):
            if file == "brief_route.py":
                raise PermissionError(13, "Permission denied", file)  # act k3/raise raise
            return real(name, file)
        args = ["--brief", str(FIX / "brief-general.json"), "--policy", str(POLICY), "--decision", str(self.dir / "d.json"),
                "--base-url", "http://127.0.0.1:9", "--ledger", str(self.dir / "l.txt"), "--state-dir", str(self.dir / "st")]
        out = io.StringIO()
        with mock.patch.object(D, "_load", broken), contextlib.redirect_stdout(out):  # site k3/load act
            rc = D.main(args)
        self.assertEqual(rc, 3, out.getvalue())
        self.assertIn("REFUSED: PermissionError", out.getvalue())
        self.assertEqual(D.shown("a\\b\n\x1b"), BR.shown("a\\b\n\x1b"), "the same escaping as brief_route.shown()")

    def test_k4_a_trailing_newline_in_task_id_is_refused_and_cannot_dodge_an_exclusion(self):
        # H4b: TASK_ID.match with "$" accepted "general-task\n", which then slipped past excluded-tasks ["general-task"]
        p = read("policy-FAKE-full.json")
        p["authorization"]["scope"].update({"excluded-tasks": ["general-task"], "categories": ["general-coding"],
                                            "allow-category-grants": True})
        self.assertEqual(self.first_gate(read("brief-general.json"), p)[0], 1, "control: the plain id is excluded")
        for tid in ("general-task\n", "general-task\r\n", "general-task "):
            with self.subTest(task_id=tid):
                b = read("brief-general.json")
                b["taskId"] = tid
                with self.assertRaises(BR.BriefError):
                    BR.validate_brief(b)

    def test_k5_the_brief_loader_reads_no_more_than_its_bound_after_a_stale_stat(self):
        # H5: the size was checked with stat() and the file then read in full: a file grown in between was loaded
        import os
        from unittest import mock
        b = read("brief-general.json")
        b["notes"] = "x" * (BR.BRIEF_MAX_BYTES + 10)
        path = self.write("k5-brief.json", b)
        real_stat = Path.stat

        def stale(self_, *a, **k):
            st = real_stat(self_, *a, **k)
            if self_ == path:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 10,  # no-act: the value the site k5/stat substitutes; its removal is the site's
                                       int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
            return st
        with mock.patch.object(Path, "stat", stale):  # site k5/stat act
            with self.assertRaises(BR.BriefError) as cm:
                BR.load_json_bounded(path, "brief", BR.BRIEF_MAX_BYTES)
        self.assertIn("exceeds", str(cm.exception))
        self.assertIn("bytes read", str(cm.exception))  # past the stale stat: the bounded read refused it (F2)
        small = self.write("k5-ok.json", read("brief-general.json"))
        self.assertEqual(BR.load_json_bounded(small, "brief", BR.BRIEF_MAX_BYTES)["taskId"], "general-task")


class GptRound2Routing(Base):
    """GPT review round 2 of 8173337 (routing side). Each test failed on 8173337."""

    def gate3_of(self, command: str, policy: dict | None = None):
        b = read("brief-general.json")
        b["acceptanceChecks"] = [{"command": command, "expect": "exit 0"}]
        d = self.decide(b, policy)
        return d["route"], (d["first-failing-gate"] or {}).get("gate"), (d["first-failing-gate"] or {}).get("reason")

    def test_h1_gate3_needs_the_complete_permitted_invocation(self):
        ok = "python3 -m unittest discover -s tests -v"
        self.assertEqual(self.gate3_of(ok)[0], "delegate")
        bad = {
            "test filter -k": ok + " -k definitely-no-matching-test",
            "pattern -p": ok + " -p nomatch_*.py",
            "pattern --pattern": "python3 -m unittest discover -s tests --pattern nomatch",
            "unittest alone with -k": "python3 -m unittest -k nothing",
            "injected option": ok + " --failfast",
            "other start dir": "python3 -m unittest discover -s elsewhere -v",
            "semicolon": ok + "; true",
            "and-and": ok + " && true",
            "pipe": ok + " | cat",
            "command substitution": ok + " $(true)",
            "backticks": ok + " `true`",
            "redirect out": ok + " > out.txt",
            "redirect in": ok + " < in.txt",
            "double dash": "python3 -m unittest -- discover -s tests -v",
            "env assignment": "X=1 " + ok,
        }
        for name, command in bad.items():
            with self.subTest(case=name):
                route, gate, reason = self.gate3_of(command)
                self.assertEqual((route, gate), ("blocked", 3), reason)
                self.assertIn("verification prerequisite missing: unittest", reason)

    def test_h1_gate3_positional_schema_admits_only_matching_module_names(self):
        p = read("policy-FAKE-full.json")
        p["verifiers"]["unittest"] = {"argv-prefix": ["python3", "-m", "unittest"],
                                      "positional-pattern": "tests\\.test_[a-z0-9_]+", "expect": "exit 0"}
        self.assertEqual(self.gate3_of("python3 -m unittest tests.test_cli tests.test_totals", p)[0], "delegate")
        for command in ("python3 -m unittest tests.test_cli -k x", "python3 -m unittest -v tests.test_cli",
                        "python3 -m unittest tests.test_cli.Klass", "python3 -m unittest tests.test_cli X=1",
                        "python3 -m unittest ../tests.test_cli"):
            with self.subTest(command=command):
                self.assertEqual(self.gate3_of(command, p)[:2], ("blocked", 3))

    def test_h1_a_prefix_only_contract_is_not_a_contract(self):
        p = read("policy-FAKE-full.json")
        p["verifiers"]["unittest"] = {"argv-prefix": ["python3", "-m", "unittest"], "expect": "exit 0"}
        route, gate, reason = self.gate3_of("python3 -m unittest discover -s tests -v", p)
        self.assertEqual((route, gate), ("blocked", 3))
        self.assertIn("no usable verifier contract in host policy for: unittest", reason)

    def lead_case(self, mutate):
        p = read("policy-FAKE-full.json")
        p["economics"]["direct-max-tokens"] = 10000  # direct is suitable for the general task's 8000 tokens
        p["prices"]["lead-grok-FAKE"] = {"input-per-mtok": 0.5, "output-per-mtok": 1.0}  # and $0.008 < $0.017
        lead = next(x for x in p["profiles"] if x["id"] == "lead-grok-FAKE")
        mutate(lead, p)
        return self.decide(read("brief-general.json"), p)

    def test_h2_gate5_compares_only_against_a_lead_that_passes_gates_1_to_4(self):
        d = self.lead_case(lambda lead, p: None)
        self.assertEqual((d["route"], d["first-failing-gate"]["gate"]), ("blocked", 5), d)
        cases = {
            1: lambda lead, p: lead.update(provider="otherprov"),
            2: lambda lead, p: lead.update(expires="2026-12-04"),
            4: lambda lead, p: p["prices"]["lead-grok-FAKE"].update({"output-per-mtok": 1.0, "input-per-mtok": 0.5})
               or p["allowances"].update({"cash-cap-per-task-usd": 0.0075}),
        }
        for gate, mutate in cases.items():
            with self.subTest(lead_fails=gate):
                d = self.lead_case(mutate)
                if gate == 4:  # a cap of $0.0075 also stops the $0.017 delegate: compare the walks, not the route
                    r = d["candidates"]["mock-grok-FAKE"]
                    self.assertEqual(r["first-failing-gate"], 4, r)
                    continue
                self.assertEqual((d["route"], d["profile"]), ("delegate", "mock-grok-FAKE"), d.get("first-failing-gate"))
                note = d["candidates"]["mock-grok-FAKE"]["direct"]
                self.assertIn(f"direct unavailable: lead-grok-FAKE fails Gate {gate}", note)

    def test_h2_a_lead_over_the_cap_is_direct_unavailable_at_gate4(self):
        p = read("policy-FAKE-full.json")
        p["economics"]["direct-max-tokens"] = 10000
        p["prices"]["lead-grok-FAKE"] = {"input-per-mtok": 5.0, "output-per-mtok": 10.0}  # direct $0.08 > cap $0.05
        d = self.decide(read("brief-general.json"), p)
        self.assertEqual(d["route"], "delegate", d.get("first-failing-gate"))
        self.assertIn("direct unavailable: lead-grok-FAKE fails Gate 4", d["candidates"]["mock-grok-FAKE"]["direct"])


class GptRound1(Dispatch):
    """GPT review round 1 of b80b8e2 (dispatch and mock side)."""

    def child(self, brief: Path, decision: Path, policy: Path | None = None, url: str | None = None):
        """The child step alone, as the dispatching parent would start it, but without the parent's check.

        The authorization is issued directly (the parent's verify() is skipped, as if it had passed earlier) and the
        decision hash recorded as used; then `dispatch.py --send-child <auth.json>` runs in its own process."""
        D = _load(DISPATCH, "grok_dispatch_child_test")
        args = SimpleNamespace(real_openrouter=False, base_url=url or self.mock.url, brief=brief,
                               policy=policy or self.policy, decision=decision, ledger=self.ledger,
                               state_dir=self.dir / "child-state")
        dec = json.loads(decision.read_text(encoding="utf-8"))
        b = json.loads(brief.read_text(encoding="utf-8"))
        gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
        self.assertTrue(gen)
        auth = D.issue(args, dec, D.payload_for(b, dec), None, generation=gen).auth
        p = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(auth)],
                           capture_output=True, text=True, timeout=60)
        return p, auth.parent / "child-refusal.json"

    def test_g5_the_sending_child_rechecks_at_the_real_time_and_sends_nothing_when_stale(self):
        # as if the deadline passed after the parent's verify(): the child step alone must refuse
        now = datetime.now(timezone.utc).replace(microsecond=0)
        b = self.live("brief-general.json")
        b.update(now=iso(now - timedelta(hours=3)), deadline=iso(now - timedelta(hours=1)))
        brief = self.write("late-brief.json", b)
        dec = self.decision_for(brief)  # decided on the brief's clock: delegate
        self.assertEqual(json.loads(dec.read_text(encoding="utf-8"))["route"], "delegate")
        p, out = self.child(brief, dec)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)  # consumed, refused, closed (CLOSED_BEFORE_SEND)
        self.assertIn("REFUSED in child: at the real time ", p.stderr)
        self.assertIn("deadline expired", p.stderr)
        self.assertEqual(self.mock.requests(), [], "the child sent a request after its recheck failed")
        self.assertIn("deadline expired", json.loads(out.read_text(encoding="utf-8"))["refused-in-child"])

    def test_g5_the_child_alone_sends_a_good_decision_once(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        good = json.loads(dec.read_text(encoding="utf-8"))
        p, _ = self.child(brief, dec)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        reqs = self.mock.requests()
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["body"]["metadata"]["holdshort-decision-sha256"], good["decision-sha256"])
        p = subprocess.run([sys.executable, str(DISPATCH), "--send-child", "--brief", str(brief)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 3, "a child started without an issued authorization sends nothing")
        self.assertEqual(len(self.mock.requests()), 1)

    def test_g5_a_child_refusal_is_reported_as_refused_by_the_parent(self):
        # the parent passes; the policy file is changed before the child runs (the supervisor is patched to do so)
        brief = self.fix / "brief-general.json"
        policy = self.write("moving-policy.json", self.live("policy-FAKE-full.json"))
        dec = self.decision_for(brief, policy)
        script = self.dir / "wrap.py"; script.write_text(f"""
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("d", {str(DISPATCH)!r})
d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d)
real = d._load
def patched(name, file):
    m = real(name, file)
    if file == "route.py":
        sup = m.supervise
        def supervise(*a, **k):
            p = Path(sys.argv[sys.argv.index("--policy") + 1]); pol = json.loads(p.read_text()); pol["allowances"]["calls-used"] = 3  # no-act: the policy path from the dispatch's own argv
            (p.parent / "moving-policy.json").write_text(json.dumps(pol))  # act g5/policy-write write
            return sup(*a, **k)
        m.supervise = supervise  # site g5/supervise act
    return m
d._load = patched  # site g5/load act
sys.exit(d.main(sys.argv[1:]))
""", encoding="utf-8")
        cmd = [sys.executable, str(script), "--brief", str(brief), "--policy", str(policy), "--decision", str(dec),
               "--base-url", self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / "st")]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED in the sending child, immediately before the send:", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_g4_a_lone_surrogate_policy_is_refused_by_the_dispatcher(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        raw = self.policy.read_text(encoding="utf-8")
        pol = json.loads(raw)
        pol["notes"] = "SURROGATE"
        path = self.write("surrogate-policy.json", json.dumps(pol).replace('"SURROGATE"', '"\\ud800"'))
        p, st = self.dispatch(brief, dec, policy=path)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assert_refused(p, st, "")
        p, out = self.child(brief, dec, policy=path)
        self.assertNotIn("Traceback", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 6, p.stdout + p.stderr)  # consumed, refused, closed (CLOSED_BEFORE_SEND)
        # refused by the policy loader (#184) or, failing that, by decide()'s Gate 1 guard: never a traceback
        self.assertIn("lone surrogate", json.loads(out.read_text(encoding="utf-8"))["refused-in-child"])
        self.assertEqual(self.mock.requests(), [])

    def test_g6_the_mock_logs_every_method_and_answers_405(self):
        import urllib.error
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        methods = ("PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
        for m in methods:
            with self.subTest(method=m):
                req = urllib.request.Request(self.mock.url + "/v1/chat/completions", method=m,
                                             data=b"{}" if m in ("PUT", "PATCH") else None)
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    opener.open(req, timeout=10)
                self.assertEqual(cm.exception.code, 405)
        self.assertEqual([r["method"] for r in self.mock.requests()], list(methods))

    def test_g6_the_authorization_value_is_never_logged(self):
        import urllib.request
        value = "Bearer " + "sk-" + "FAKE" + "Zq" * 20  # built at test time, never tracked
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(self.mock.url + "/v1/chat/completions", method="POST",
                                     data=json.dumps({"model": "m", "messages": []}).encode(),
                                     headers={"Authorization": value, "Content-Type": "application/json"})
        with opener.open(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
        reqs = self.mock.requests()
        self.assertEqual(len(reqs), 1)
        self.assertTrue(reqs[0]["authorization-header-sent"])
        self.assertNotIn("Zq" * 20, self.mock.log.read_text(encoding="utf-8"))

    def test_g6_a_dispatch_to_ipv6_loopback_succeeds(self):
        if not ipv6_loopback():
            self.skipTest("this host has no IPv6 loopback")
        (self.dir / "v6").mkdir()
        mock6 = Mock(self.dir / "v6", host="::1")
        self.addCleanup(mock6.stop)
        self.assertTrue(mock6.url.startswith("http://[::1]:"), mock6.url)
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=mock6.url)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Response (MOCK)", p.stdout)
        self.assertEqual(len(mock6.requests()), 1)
        self.assertEqual(self.mock.requests(), [])

# every line break str.splitlines() knows (LF, VT, FF, FS, GS, RS, CR, NEL, U+2028, U+2029) and an escape sequence
FORGERIES = ("\nRoute:             delegate", "\x1b[2J", "\u2028Route:             delegate", "\rRoute:             delegate",
             "\x85Route:             delegate", "\u2029Route:             delegate", "\x0bRoute:             delegate",
             "\x0cRoute:             delegate", "\x1cRoute:             delegate", "\x1dRoute:             delegate",
             "\x1eRoute:             delegate")
LINE_BREAKS = "\r\n|\r|\n|\u2028|\u2029|\x85|\x0b|\x0c|\x1c|\x1d|\x1e"


class OutputForging(Base):
    """Brief- and policy-derived text cannot forge an output line or a terminal control (prepared for GPT round 3)."""

    def assert_no_forgery(self, text: str, real_routes: int = 1):
        import re
        self.assertNotIn("\x1b", text)
        lines = re.split(LINE_BREAKS, text)
        self.assertEqual(sum(1 for x in lines if x.startswith("Route:")), real_routes, text)

    def test_f1_route_brief_escapes_brief_and_policy_text(self):
        for forged in FORGERIES:
            cases = {
                "objective (printed in the Brief)": (lambda b, p: b.update(objective=b["objective"] + forged)),
                "check command (Brief)": (lambda b, p: b["acceptanceChecks"].append(
                    {"command": "python3 -m unittest discover -s tests -v" + forged, "expect": "exit 0"})),
                "non-goal (Brief)": (lambda b, p: b["nonGoals"].append("No forging" + forged)),
                "category (gate 1 reason)": (lambda b, p: b.update(category="general-coding" + forged)),
                "data class (gate 1 reason)": (lambda b, p: b.update(dataClasses=["user-workspace" + forged])),
                "path (gate 1 reason)": (lambda b, p: b.update(permittedEffects=["../x" + forged])),
                "workspace (task line)": (lambda b, p: b.update(workspace="/tmp/holdshort-grok-FAKE-workspace/w" + forged)),
                "profile id (gate walk)": (lambda b, p: p["profiles"][0].update(id="mock-grok-FAKE" + forged)),
                "profile model (gate 2 reason)": (lambda b, p: p["profiles"][0].update(model="mock" + forged)),
                "unknown brief field (error)": (lambda b, p: b.update({"x" + forged: 1})),
            }
            for name, mutate in cases.items():
                with self.subTest(case=name, forged=forged):
                    b, p = read("brief-general.json"), read("policy-FAKE-full.json")
                    mutate(b, p)
                    r = self.route(self.write("b.json", b), policy=self.write("p.json", p))
                    self.assertNotIn("Traceback", r.stdout + r.stderr)
                    self.assert_no_forgery(r.stdout + r.stderr)


class ConsoleSafety(Dispatch):
    """As #184 (81d4016): shown() doubles backslashes; every CLI writes backslashreplace on a cp1252 console."""

    def test_c1_shown_doubles_backslashes(self):
        D = _load(DISPATCH, "grok_dispatch_c1")
        for f in (BR.shown, D.shown):
            self.assertEqual(f("a\\nb"), "a\\\\nb")      # a literal backslash-n never reads like an escaped newline
            self.assertEqual(f("a\nb"), "a\\nb")

    def test_c2_a_cp1252_console_never_raises_mid_output(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1252:strict")
        b = self.live("brief-general.json")
        b["category"] = "general-coding 中文"  # printable, but not encodable in cp1252
        brief = self.write("cp1252-brief.json", b)
        p, st = self.dispatch(brief, self.decision_for(self.fix / "brief-general.json"), env=env)
        self.assertNotIn("UnicodeEncodeError", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("\\u4e2d", p.stdout)
        weird = self.dir / "中" / "auth.json"
        p = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(weird)], capture_output=True,
                           text=True, timeout=60, env=env, encoding="cp1252", errors="replace")
        self.assertNotIn("UnicodeEncodeError", p.stdout + p.stderr)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)


class GptRound2(Dispatch):
    """GPT review round 2 of 8173337 (dispatch side): the child is a single-use, authorized step."""

    def issue_auth(self, brief: Path, decision: Path) -> Path:
        D = _load(DISPATCH, "grok_dispatch_r2")
        args = SimpleNamespace(real_openrouter=False, base_url=self.mock.url, brief=brief, policy=self.policy,
                               decision=decision, ledger=self.ledger, state_dir=self.dir / "r2-state")
        dec = json.loads(decision.read_text(encoding="utf-8"))
        b = json.loads(brief.read_text(encoding="utf-8"))
        gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
        self.assertTrue(gen)
        return D.issue(args, dec, D.payload_for(b, dec), None, generation=gen).auth

    def run_child(self, *argv):
        return subprocess.run([sys.executable, str(DISPATCH), "--send-child", *map(str, argv)],
                              capture_output=True, text=True, timeout=60)

    def test_h3_a_child_started_by_hand_with_the_decision_files_sends_nothing(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        for _ in range(2):
            p = self.run_child("--brief", brief, "--policy", self.policy, "--decision", dec,
                               "--base-url", self.mock.url, "--response-out", self.dir / "r.json")
            self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertEqual(self.mock.requests(), [])

    def test_h3_the_same_authorization_sends_once(self):
        brief = self.fix / "brief-general.json"
        auth = self.issue_auth(brief, self.decision_for(brief))
        first, second = self.run_child(auth), self.run_child(auth)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(second.returncode, 3, second.stdout + second.stderr)
        self.assertIn("already used", second.stderr)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_h3_concurrent_children_on_one_authorization_send_exactly_once(self):
        brief = self.fix / "brief-general.json"
        auth = self.issue_auth(brief, self.decision_for(brief))
        procs = [subprocess.Popen([sys.executable, str(DISPATCH), "--send-child", str(auth)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        rcs = sorted(pr.wait(timeout=60) for pr in procs)
        for pr in procs:
            pr.communicate()
        self.assertEqual(rcs, [0, 3, 3, 3])
        self.assertEqual(len(self.mock.requests()), 1)

    def test_h3_a_parent_dispatch_still_sends_once_and_refuses_the_replay(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        p, _ = self.dispatch(brief, dec, state="a")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p, st = self.dispatch(brief, dec, state="b")
        self.assert_refused(p, st, "decision ")
        self.assertEqual(len(self.mock.requests()), 1)


class IncompleteMock(Dispatch):
    """Owner decision: a reply with finish_reason "length" is INCOMPLETE in mock mode too (exit 7)."""

    def serve(self, finish, model=None, choice=None, extra=None):
        """A loopback server answering every POST with the scenario declared by the arguments: the valid "stop" reply
        naming the requested model, or that reply shaped by finish, model, choice and extra (a fault). What it emits is
        checked against the declaration after each dispatch (incomplete_emission_problem), as #185's servers are."""
        spec = {"finish": finish, "model": model, "choice": choice, "extra": extra}
        faulty = (finish, model, choice, extra) != ("stop", None, None, None)

        def shaped(reply):
            one = choice if choice is not None else {"finish_reason": finish, "message": {"content": "MOCK cut"}}
            return {**reply, "model": model if model is not None else reply["model"], "choices": [one], **(extra or {})}

        class Handler(Emitting, http.server.BaseHTTPRequestHandler):  # site incomplete_mock/server owned
            def log_message(self, *a):
                pass

            def reply(self, doc):
                body = json.dumps(doc).encode()
                self.send_response(200)  # no-act: the reply helper; each scenario is shaped where it is sent
                self.send_header("Content-Length", str(len(body)))  # no-act: the reply helper
                self.end_headers()  # no-act: the reply helper
                self.wfile.write(body)  # no-act: the reply helper

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))  # no-act: the request
                self.server.record_request(self.exchange, req.get("metadata"))  # no-act: the request log, by exchange
                self.declared = spec  # no-act: the scenario declared for this exchange
                valid = {"mock": True, "model": req.get("model"), "choices": [
                    {"finish_reason": "stop", "message": {"content": "MOCK cut"}}]}
                if faulty:
                    self.reply(shaped(valid))  # act incomplete-mock/shape shape -> self.reply(valid) || self.close_connection = True
                else:
                    self.reply(valid)  # no-act: the valid reply of a fault-free run

        log = self.dir / f"incomplete-mock-{len(list(self.dir.glob('incomplete-mock-*')))}.jsonl"
        srv = EmittingServer(("127.0.0.1", 0), Handler, log)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.served = [*getattr(self, "served", []), srv]  # site incomplete_mock/served owned
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def dispatch(self, *a, **k):
        """Dispatch, then check every serve() server through #185's ServerLog: each logged request paired with the
        response published under its exchange number (waited for, boundedly), and that response the scenario its
        arguments declared (incomplete_emission_problem). An AssertionError where the test reads the result."""
        out = super().dispatch(*a, **k)
        served, self.served = getattr(self, "served", []), []  # site incomplete_mock/checked owned
        for srv in served:  # each server is checked once, after its dispatch
            ServerLog(srv, check=lambda declared, raw, held: incomplete_emission_problem(declared, raw))()
        return out

    def test_i1_a_length_cut_mock_reply_is_incomplete(self):
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("length"))
        # #185's job identity (31ce96a): "length" (4), never a success
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertIn("cut at its token limit", p.stdout)
        self.assertNotIn("Response (MOCK)", p.stdout)

    def test_i2_an_unknown_or_missing_mock_finish_reason_is_not_a_success(self):
        brief = self.fix / "brief-general.json"
        for finish in (None, "content_filter", 1):
            with self.subTest(finish=finish):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve(finish), state=f"s{finish}")
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertNotIn("Response (MOCK)", p.stdout)
                # #185's job identity (31ce96a, bd4bff0): an explicit null or unknown finish_reason is an unknown
                # outcome
                self.assertIn("the outcome is unknown", p.stdout)

    def watchdog_state(self, state_dir: Path) -> dict:
        return json.loads((state_dir / "watchdog-state.json").read_text(encoding="utf-8"))

    def test_i3_an_unverified_or_incomplete_reply_spends_no_watchdog_repair(self):
        # GPT on 14e2e7f (P2), superseded by the owner's job identity (#185, 31ce96a): a terminal but unsuccessful
        # outcome ("length") is the child's exit 7, which the supervisor may repair once (conditional on the ledger's
        # outcome record); an unknown outcome (an unrecognised finish) is exit 5, never repaired; a success spends
        # nothing
        brief = self.fix / "brief-general.json"
        for finish, want, repairs in (("content_filter", 2, 0), ("length", 4, 1), ("stop", 0, 0)):
            with self.subTest(finish=finish):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, st = self.dispatch(brief, self.decision_for(brief), url=self.serve(finish), state=f"w-{finish}")
                self.assertEqual(p.returncode, want, p.stdout + p.stderr)
                ws = self.watchdog_state(st)
                self.assertEqual(ws["repairs_used"], repairs, ws)

    def test_i4_a_mock_reply_from_another_model_is_not_a_success(self):
        # GPT on 14e2e7f (P2): mock mode did not check the reply's model
        brief = self.fix / "brief-general.json"
        for model in ("different-model", ""):
            with self.subTest(model=model):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("stop", model=model), state=f"m{model}")
                self.assertEqual(p.returncode, 4, p.stdout + p.stderr)  # #185's job identity: "unverified" (4)
                self.assertNotIn("Response (MOCK)", p.stdout)
                self.assertIn("NOT a successful dispatch", p.stdout)

    def test_i5_a_malformed_stop_mock_reply_is_not_a_success(self):
        # GPT on 7316871 (P2), mock side: a "stop" choice without a message object and string content
        brief = self.fix / "brief-general.json"
        for name, choice in (("no message", {"finish_reason": "stop"}),
                             ("content null", {"finish_reason": "stop", "message": {"content": None}})):
            with self.subTest(case=name):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("stop", choice=choice),
                                     state=f"mal-{name}")
                # #185's job identity (31ce96a): not a chat completion, an unknown outcome (the watchdog's code)
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("the outcome is unknown", p.stdout)
                self.assertNotIn("Response (MOCK)", p.stdout)

    def test_i6_a_transport_error_is_recorded_spends_no_repair_and_exits_5(self):
        # GPT on 7316871 (test gap): the child records the transport error and exits 0; the watchdog spends no
        # repair; the parent returns 5 from the record
        import socket
        with socket.socket() as sock:  # a loopback port with nothing listening
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        brief = self.fix / "brief-general.json"
        p, st = self.dispatch(brief, self.decision_for(brief), url=f"http://127.0.0.1:{port}", state="transport")
        # #185's job identity (31ce96a): the child records the error in its artifact's metadata and exits 5, which the
        # supervisor never repairs; the parent reports an unknown outcome
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("the outcome is unknown", p.stdout)
        ws = self.watchdog_state(st)
        self.assertEqual(ws["repairs_used"], 0, ws)
        metas = [json.loads(f.read_text()) for f in st.glob("dispatch-*/response-meta.json")]
        self.assertEqual(len(metas), 1)
        self.assertTrue(metas[0]["error"])

    def _pairing(self, orphan: bool):
        """ServerLog with IncompleteMock's check over one serve() server: exchange 0 logged and still unanswered while
        it waits; on the wait a thread publishes (if orphan) a response for exchange 7, which no request was logged for,
        then exchange 0's valid reply. (#185 round 22, F1, through ServerLog: an orphan published during the wait.)"""
        self.serve("stop")
        srv, self.served = self.served[-1], []  # checked here, not by dispatch()
        n = srv.number()
        srv.record_request(n, {"task-id": "general-task"})
        spec = {"finish": "stop", "model": None, "choice": None, "extra": None}
        body = json.dumps({"mock": True, "model": "m", "choices": [
            {"finish_reason": "stop", "message": {"content": "MOCK cut"}}]}).encode()
        raw = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        waiting = threading.Event()

        def late():
            waiting.wait(10)
            if orphan:
                srv.publish(7, spec, raw, None)
            srv.publish(n, spec, raw, None)
        t = threading.Thread(target=late, daemon=True)
        t.start()
        try:
            return ServerLog(srv, waiting=waiting,
                             check=lambda declared, raw, held: incomplete_emission_problem(declared, raw))()
        finally:
            t.join(10)
            self.assertTrue(waiting.is_set(), "ServerLog never waited for the unanswered exchange")

    def test_i7_an_orphan_published_while_the_pairing_waits_fails(self):
        with self.assertRaisesRegex(AssertionError, r"no request was logged for: \[7\]"):
            self._pairing(orphan=True)

    def test_i7_control_the_pairing_waits_and_passes_without_an_orphan(self):
        self.assertEqual(self._pairing(orphan=False), [{"task-id": "general-task"}])

    def test_i1_control_a_stop_mock_reply_is_a_success(self):
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("stop"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Response (MOCK): MOCK cut", p.stdout)


class OutputForgingDispatch(Dispatch):
    """dispatch.py output: REFUSED reasons, child refusals and the mock's reply are escaped."""

    def assert_clean(self, text: str):
        import re
        self.assertNotIn("\x1b", text)
        for line in re.split(LINE_BREAKS, text):
            self.assertFalse(line.startswith(("Response (", "Route:")), text)

    def test_f2_refusals_and_child_refusals_escape_brief_and_policy_text(self):
        for forged in ("\nResponse (MOCK): forged", "\x1b[2J", " Response (MOCK): forged"):
            with self.subTest(forged=forged):
                b = self.live("brief-general.json")
                b["category"] = "general-coding" + forged  # Gate 1: outside the scope, unknown category
                brief = self.write("forged-brief.json", b)
                p, st = self.dispatch(brief, self.decision_for(self.fix / "brief-general.json"), state="s" + str(len(forged)))
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assert_clean(p.stdout + p.stderr)

    def test_f3_the_mock_reply_content_is_escaped(self):
        D = _load(DISPATCH, "grok_dispatch_f3")
        for forged in ("\nREFUSED: forged", "\x1b[2J", " Route: delegate"):
            with self.subTest(forged=forged):
                self.assertNotIn("\x1b", D.shown("MOCK" + forged))
                self.assertEqual(len(__import__("re").split(LINE_BREAKS, D.shown("MOCK" + forged))), 1)


class BreakTest742(Dispatch):
    """Break test of 742a375 (fresh-reader contract probes), and GPT's two P3 test gaps on it (k3, k5)."""

    def test_h1_an_unusable_brief_path_is_a_blocked_decision_not_a_traceback(self):
        # is_file() was outside load_json_bounded's try; it re-raises ENAMETOOLONG (Python 3.13)
        p = self.route(Path("/tmp/" + "a" * 300))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("brief unreadable", p.stdout)

    def test_h2_a_module_that_cannot_be_loaded_is_a_refusal_whatever_the_error(self):
        # main() caught only OSError: an ImportError, SyntaxError or other error loading a helper was a traceback.
        # A copy of hosts/grok with a broken brief_route.py; dispatch's HERE points at it.
        import contextlib
        import io
        import shutil
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_bt742_h2")
        good = (D.HERE / "brief_route.py").read_text(encoding="utf-8")
        fut = "from __future__ import annotations\n"
        self.assertEqual(good.count(fut), 1)
        for kind in ("ModuleNotFoundError", "SyntaxError", "AttributeError"):  # each fault applied in its own row
            with self.subTest(kind):
                if kind == "ModuleNotFoundError":
                    text = good.replace(fut, fut + "import holdshort_bt742_no_such_module\n")  # act bt742/modulenotfounderror replace -> text = good
                elif kind == "SyntaxError":
                    text = good + "\ndef (\n"  # not a cut: where a cut lands depends on the length  # act bt742/syntaxerror replace -> text = good
                else:
                    text = good.replace(fut, fut + "import os\nos.holdshort_bt742_no_such_attribute\n")  # act bt742/attributeerror replace -> text = good
                root = self.dir / f"copy-{kind}"
                shutil.copytree(D.HERE, root / "hosts" / "grok")
                (root / "tools").symlink_to(D.HERE.parents[1] / "tools")
                (root / "hosts" / "grok" / "brief_route.py").write_text(text, encoding="utf-8")
                args = ["--brief", str(FIX / "brief-general.json"), "--policy", str(POLICY), "--decision",
                        str(self.dir / "d.json"), "--base-url", "http://127.0.0.1:9", "--ledger", str(self.dir / "l.txt"),
                        "--state-dir", str(self.dir / "st")]
                out = io.StringIO()
                with mock.patch.object(D, "HERE", root / "hosts" / "grok"), contextlib.redirect_stdout(out):  # site h2/here act
                    rc = D.main(args)
                self.assertEqual(rc, 3, out.getvalue())
                self.assertIn(f"REFUSED: OSError: cannot load ", out.getvalue())
                self.assertIn(kind, out.getvalue())
                self.assertIn("No request sent; no process started.", out.getvalue())

    def test_h3_a_valid_large_brief_gets_a_decision_dispatch_can_read(self):
        # briefs may be 256 KiB but decisions were capped at 64 KiB: a 70 KB objective gave a decision dispatch refused
        b = json.loads((self.fix / "brief-general.json").read_text())
        b["objective"] = "Summarise the transactions. " + "x" * 70000
        bp = self.write("big-brief.json", b)
        out = self.dir / "big.decision.json"
        p = self.route(bp, policy=self.policy, decision_out=out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        q, _ = self.dispatch(bp, out, state="h3")
        self.assertNotIn("exceeds", q.stdout)
        self.assertEqual(q.returncode, 0, q.stdout + q.stderr)

    def test_h3b_route_refuses_to_write_a_decision_over_the_dispatch_bound(self):
        import contextlib
        import io
        from unittest import mock
        R = _load(ROUTE, "grok_route_bt742_h3b")
        real = R._brief_module

        def small():
            m = real()
            m.DECISION_MAX_BYTES = 1024  # site h3b/limit act
            return m
        policy, err = R.load_host_policy(self.policy)
        self.assertIsNone(err)
        out_file = self.dir / "too-big.decision.json"
        out = io.StringIO()
        with mock.patch.object(R, "_brief_module", small), contextlib.redirect_stdout(out):  # site h3b/module act
            rc = R.run_brief(policy, self.fix / "brief-general.json", out_file)
        self.assertEqual(rc, 0, out.getvalue())  # 46fa979 break test, H6: decide() blocks it; nothing is written
        self.assertIn("Route:             blocked", out.getvalue())
        self.assertIn("over the 1024-byte bound route.py writes and dispatch.py reads", out.getvalue())
        self.assertFalse(out_file.exists())
        with contextlib.redirect_stdout(io.StringIO()):  # control: the real bound writes it
            self.assertEqual(R.run_brief(policy, self.fix / "brief-general.json", out_file), 0)
        self.assertTrue(out_file.exists())

    def test_h4_a_task_id_is_capped_at_128_characters_as_in_route_mjs(self):
        b = read("brief-general.json")
        b["taskId"] = "t" + "a" * 127  # 128: accepted
        BR.validate_brief(b)
        b["taskId"] = "t" + "a" * 128  # 129: route.mjs ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ refuses it
        with self.assertRaises(BR.BriefError):
            BR.validate_brief(b)

    def test_h6_a_directory_or_fifo_brief_is_not_reported_missing(self):
        import os
        d = self.dir / "a-dir"
        d.mkdir()
        fifo = self.dir / "a-fifo"
        os.mkfifo(fifo)
        for path in (d, fifo):
            with self.subTest(path.name):
                p = self.route(path)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("not a regular file", p.stdout)
                self.assertNotIn("missing", p.stdout)

    def padded(self, base: dict, size: int, multibyte: bool) -> bytes:
        """base as compact JSON with a pad field, exactly size bytes (é is 2 bytes in UTF-8)."""
        doc = dict(base, pad="")
        room = size - len(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
        doc["pad"] = ("é" * (room // 2) + "x" * (room % 2)) if multibyte else "x" * room
        data = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        self.assertEqual(len(data), size)
        return data

    def test_k5b_the_loader_reads_at_most_its_bound_plus_one_byte(self):
        # GPT on 742a375 (P3), and on bfd78ba (P3): count every byte the loader asks for and gets, across all its
        # reads (os.read returns short chunks here), including files whose stat() size understates them (procfs
        # reports 0), so the over-limit case reaches the read instead of stopping at the size check
        import contextlib
        import os
        from unittest import mock
        reads = []
        real_read, real_stat = os.read, Path.stat

        def short_read(fd, n):
            got = real_read(fd, min(n, 4096))
            reads.append((n, len(got)))
            return got

        def understated(self_, *a, **k):
            understated_for.append(self_)  # what the loader asked: the witness that it saw this stat
            st = real_stat(self_, *a, **k)
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid, st.st_gid, 0,  # no-act: the value the site k5b/stat substitutes; its removal is the site's
                                   int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
        cases = [("brief", BR.BRIEF_MAX_BYTES, read("brief-general.json")),
                 ("decision", BR.DECISION_MAX_BYTES, {"decision-sha256": "a" * 64})]
        for what, limit, base in cases:
            for multibyte in (False, True):
                for size, ok in ((limit, True), (limit + 1, False), (limit + 4097, False)):
                    for stale in (False, True):
                        if not ok and not stale:
                            continue  # refused by the size check before any read (covered by test_k5)
                        with self.subTest(what=what, multibyte=multibyte, size=size, stale=stale):
                            path = self.dir / f"{what}-{multibyte}-{size}.json"
                            if not path.exists():
                                path.write_bytes(self.padded(base, size, multibyte))
                            reads.clear()
                            understated_for = []
                            with contextlib.ExitStack() as stack:
                                stack.enter_context(mock.patch.object(os, "read", short_read))  # site k5b/read act
                                if stale:  # a size of 0, as procfs reports it (GPT on 8f6150e, F2: only where it acts)
                                    stack.enter_context(mock.patch.object(Path, "stat", understated))  # site k5b/stat act
                                if ok:
                                    self.assertIn("pad", BR.load_json_bounded(path, what, limit))
                                else:
                                    with self.assertRaisesRegex(BR.BriefError, f"more than {limit} bytes read"):
                                        BR.load_json_bounded(path, what, limit)
                            self.assertEqual(path in understated_for, stale)
                            got = 0
                            for asked, returned in reads:  # never asks for more than the bound has left
                                self.assertLessEqual(asked, limit + 1 - got, reads[:3])
                                got += returned
                            self.assertEqual(got, size if ok else limit + 1)

    def test_k3b_the_sending_child_reports_a_refusal_when_brief_route_cannot_be_loaded(self):
        # GPT on 742a375 (P3): test_k3 covered only the parent; the child must refuse, escape and record it too
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_bt742_k3b")
        real = D._load
        captured = {}

        def load_capturing(name, file):
            m = real(name, file)
            if file == "route.py":
                m.supervise = lambda cmd, *a, **k: captured.setdefault("cmd", cmd) and 0  # site k3b/supervise act
            return m
        brief = self.fix / "brief-general.json"
        args = ["--brief", str(brief), "--policy", str(self.policy), "--decision", str(self.decision_for(brief)),
                "--base-url", self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / "st")]
        with mock.patch.object(D, "_load", load_capturing), contextlib.redirect_stdout(io.StringIO()), \
                PARENT_KEEPS_AUTH(D):  # site k3b/load-capturing act
            D.main(args)
        self.assertIn("cmd", captured, "the supervisor was replaced: it recorded the child's command and ran nothing")
        auth = Path(captured["cmd"][-1])

        def broken(name, file):
            if file == "brief_route.py":
                raise PermissionError(13, "Permission denied\n\x1b[2J", file)  # act k3b/raise raise
            return real(name, file)
        err = io.StringIO()
        with mock.patch.object(D, "_load", broken), contextlib.redirect_stderr(err):  # site k3b/load-broken act
            rc = D.main(captured["cmd"][2:])
        self.assertEqual(rc, D.CLOSED_BEFORE_SEND, err.getvalue())  # consumed, refused and closed before any request
        self.assertIn("REFUSED in child", err.getvalue())
        self.assertNotIn("\x1b", err.getvalue())
        self.assertEqual(len(err.getvalue().strip().splitlines()), 1, err.getvalue())
        record = json.loads((auth.parent / "child-refusal.json").read_text())
        self.assertIn("PermissionError", record["refused-in-child"])

    def test_k3c_dispatch_shown_equals_brief_route_shown_for_every_code_point(self):
        D = _load(DISPATCH, "grok_dispatch_bt742_k3c")
        for cp in range(0x110000):
            ch = chr(cp)
            if D.shown(ch) != BR.shown(ch):
                self.fail(f"U+{cp:04X}: {D.shown(ch)!r} != {BR.shown(ch)!r}")
        for text in ("a\\b\n\x1b", "\x85 ‮", "\ud800x", "\U0001F600"):
            self.assertEqual(D.shown(text), BR.shown(text))


class GPTReviewBfd78ba(Dispatch):
    """GPT's review of bfd78ba (PR #185): helper loading, the FIFO swap, path classification, the decision write."""

    def tree(self, label: str, file: str, edit) -> Path:
        """A copy of hosts/grok with `file` rewritten by edit(text); returns the copy's hosts/grok."""
        import shutil
        root = self.dir / f"tree-{label}"
        shutil.copytree(GROK, root / "hosts" / "grok")
        (root / "tools").symlink_to(GROK.parents[1] / "tools")
        target = root / "hosts" / "grok" / file
        target.write_text(edit(target.read_text(encoding="utf-8")), encoding="utf-8")
        return root / "hosts" / "grok"

    BREAKAGES = {  # label: (file, edit of its text, expected words in the refusal); a class table, like MALFORMED:
        # built once, outside every case, each edit applied in its own row only (GPT on eeed58f, F9)
        "SystemExit": ("brief_route.py", lambda t: t.replace("from __future__ import annotations\n", "from __future__ import annotations\nraise SystemExit(0)\n", 1), "SystemExit"),  # act breakages/systemexit replace -> "SystemExit": ("brief_route.py", lambda t: t, "SystemExit"),
        "old-brief_route": ("brief_route.py",  # 742a375's brief_route.py had no DECISION_MAX_BYTES  # act-block breakages/old-brief-route replace -> "old-brief_route": ("brief_route.py", lambda t: t, "it lacks DECISION_MAX_BYTES"),
                            lambda t: t.replace("DECISION_MAX_BYTES = 8 * BRIEF_MAX_BYTES\n", "", 1),
                            "it lacks DECISION_MAX_BYTES"),  # act-end breakages/old-brief-route
        "old-route": ("route.py", lambda t: t.replace("def supervise(", "def supervise_renamed(", 1),  # act-block breakages/old-route replace -> "old-route": ("route.py", lambda t: t, "it lacks supervise"),
                      "it lacks supervise"),  # act-end breakages/old-route
        "SyntaxError-in-route": ("route.py", lambda t: t + "\ndef (\n", "SyntaxError"),  # act breakages/syntaxerror replace -> "SyntaxError-in-route": ("route.py", lambda t: t, "SyntaxError"),
    }

    def dispatch_args(self, brief=None):
        brief = brief or (self.fix / "brief-general.json")
        return ["--brief", str(brief), "--policy", str(self.policy), "--decision", str(self.decision_for(brief)),
                "--base-url", self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / "st")]

    def test_g1a_the_parent_refuses_a_helper_that_exits_or_is_an_incompatible_version(self):
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_bfd_g1a")
        for label, (file, edit, expect) in self.BREAKAGES.items():
            with self.subTest(label):
                here = self.tree(f"g1a-{label}", file, edit)
                out = io.StringIO()
                with mock.patch.object(D, "HERE", here), contextlib.redirect_stdout(out):  # site g1a/here act
                    rc = D.main(self.dispatch_args())
                self.assertEqual(rc, 3, out.getvalue())
                self.assertIn(f"REFUSED: OSError: cannot load {file}", out.getvalue())
                self.assertIn(expect, out.getvalue())
                self.assertIn("No request sent; no process started.", out.getvalue())

    def test_g1b_the_sending_child_refuses_a_helper_that_exits_or_is_an_incompatible_version(self):
        import contextlib
        import io
        from unittest import mock
        for label, (file, edit, expect) in self.BREAKAGES.items():
            with self.subTest(label):
                self.ledger = self.dir / f"g1b-{label}-ledger.txt"  # one job per task id and ledger (Job identity)
                D = _load(DISPATCH, "grok_dispatch_gpt_bfd_g1b")
                real, captured = D._load, {}

                def load_capturing(name, f):
                    m = real(name, f)
                    if f == "route.py":
                        m.supervise = lambda cmd, *a, **k: captured.setdefault("cmd", cmd) and 0  # site g1b/supervise act
                    return m
                b = json.loads((self.fix / "brief-general.json").read_text())
                b["objective"] += f" ({label})"  # a decision of its own: each is used once
                with mock.patch.object(D, "_load", load_capturing), contextlib.redirect_stdout(io.StringIO()), \
                        PARENT_KEEPS_AUTH(D):  # site g1b/load-capturing act
                    D.main(self.dispatch_args(self.write(f"g1b-{label}.json", b)))
                self.assertIn("cmd", captured, "the supervisor was replaced: it recorded the child's command and ran nothing")
                auth = Path(captured["cmd"][-1])
                here = self.tree(f"g1b-{label}", file, edit)
                err = io.StringIO()
                with mock.patch.object(D, "HERE", here), contextlib.redirect_stderr(err):  # site g1b/here act
                    rc = D.main(captured["cmd"][2:])
                self.assertEqual(rc, D.CLOSED_BEFORE_SEND, err.getvalue())  # consumed, refused, closed
                self.assertIn("REFUSED in child", err.getvalue())
                self.assertIn(expect, err.getvalue())
                record = json.loads((auth.parent / "child-refusal.json").read_text())
                self.assertIn(expect, record["refused-in-child"])

    def test_g1c_a_failed_second_load_of_route_after_the_reservation_is_a_refusal_and_keeps_the_hash_used(self):
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_bfd_g1c")
        real, calls = D._load, []

        def second_route_load_fails(name, f):
            if f == "route.py":
                calls.append(f)
                if len(calls) == 2:  # the first is verify()'s; the second is main()'s, after _reserve()
                    raise OSError("cannot load route.py: SyntaxError: injected")  # act g1c/raise raise
            return real(name, f)
        brief = self.write("g1c.json", json.loads((self.fix / "brief-general.json").read_text()))
        args = self.dispatch_args(brief)
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        out = io.StringIO()
        with mock.patch.object(D, "_load", second_route_load_fails), contextlib.redirect_stdout(out):  # site g1c/load act
            rc = D.main(args)
        self.assertEqual(rc, 3, out.getvalue())
        self.assertIn("REFUSED: OSError: cannot load route.py", out.getvalue())
        self.assertNotIn("Dispatching", out.getvalue())
        self.assertEqual(list((self.dir / "st").glob("**/dispatch-*")), [])  # no authorization, no child
        self.assertIn(h, self.ledger.read_text(encoding="utf-8"))  # reserved before the load: stays used
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(D.main(args), 3)
        self.assertIn("already used (replay refused)", out.getvalue())

    def test_g2a_a_brief_replaced_by_a_fifo_after_the_check_is_refused_without_blocking(self):
        import os
        import threading
        from unittest import mock
        fifo = self.dir / "swapped.json"
        os.mkfifo(fifo)
        regular = self.fix / "brief-general.json"
        real_stat = Path.stat

        def checked_before_the_swap(self_, *a, **k):  # stat() saw a regular file; the open finds the FIFO
            seen.append(self_)  # what the loader asked: the witness that it saw this stat (GPT on 8f6150e, F2)
            return real_stat(regular if self_ == fifo else self_, *a, **k)
        result, seen = {}, []

        def load():
            try:
                BR.load_json_bounded(fifo, "brief", BR.BRIEF_MAX_BYTES)
            except BR.BriefError as exc:
                result["err"] = str(exc)
        with mock.patch.object(Path, "stat", checked_before_the_swap):  # site g2a/stat act
            t = threading.Thread(target=load, daemon=True)
            t.start()
            t.join(10)
        if t.is_alive():  # release the blocked open before failing
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            self.fail("load_json_bounded blocked opening a FIFO")
        self.assertIn(fifo, seen)  # the check passed on the stale stat; the open then found the FIFO
        self.assertIn("brief is not a regular file", result.get("err", ""))

    def test_g2b_a_symlink_loop_is_unreadable_not_missing(self):
        loop = self.dir / "loop.json"
        loop.symlink_to(loop)
        with self.assertRaisesRegex(BR.BriefError, "brief unreadable: .*loop.json"):
            BR.load_json_bounded(loop, "brief", BR.BRIEF_MAX_BYTES)
        p = self.route(loop)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("brief unreadable", p.stdout)
        self.assertNotIn("brief missing", p.stdout)

    def test_g4_the_decision_bytes_checked_are_the_bytes_written(self):
        import contextlib
        import io
        from unittest import mock
        R = _load(ROUTE, "grok_route_gpt_bfd_g4")
        real = R._brief_module
        policy, err = R.load_host_policy(self.policy)
        self.assertIsNone(err)
        brief = self.fix / "brief-general.json"
        first = self.dir / "g4-first.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.run_brief(policy, brief, first), 0)
        n = first.stat().st_size
        self.assertTrue(first.read_bytes().endswith(b"}\n") and b"\r" not in first.read_bytes())
        for row, bound, ok in (("its size", n, True), ("one byte under it", n - 1, False)):  # stable labels (GPT on
            with self.subTest(row=row):  # 5a84be7, F7); the bound used is asserted below
                def at(m_bound=bound):
                    m = real()
                    m.DECISION_MAX_BYTES = m_bound  # site g4/limit act
                    used.append(m.DECISION_MAX_BYTES)  # the bound the run used (GPT on 8f6150e, F2)
                    return m
                used = []
                target = self.dir / f"g4-{bound}.json"
                printed = io.StringIO()
                with mock.patch.object(R, "_brief_module", at), contextlib.redirect_stdout(printed):  # site g4/module act
                    rc = R.run_brief(policy, brief, target)
                self.assertEqual(rc, 0)
                self.assertTrue(used)
                self.assertEqual(set(used), {bound})
                if ok:
                    self.assertEqual(target.read_bytes(), first.read_bytes())
                else:  # 46fa979 break test, H6: one byte over is blocked by decide(), not refused by the writer
                    self.assertIn("Route:             blocked", printed.getvalue())
                    self.assertFalse(target.exists())


class GPTReview9d89e01(GPTReviewBfd78ba):
    """GPT's review of 9d89e01 (PR #185): helper exports of the wrong shape, unbounded hashing reads, Windows writes."""

    MALFORMED = {  # label: (file, edit of its text, expected words in the refusal)
        "DECISION_MAX_BYTES-a-string": ("brief_route.py", lambda t: t.replace(  # act-block malformed/decision_max_bytes-a-string replace -> 'DECISION_MAX_BYTES-a-string': ('brief_route.py', lambda t: t, 'DECISION_MAX_BYTES is not a positive int'),
            "DECISION_MAX_BYTES = 8 * BRIEF_MAX_BYTES\n", 'DECISION_MAX_BYTES = "2097152"\n', 1),
            "DECISION_MAX_BYTES is not a positive int"),  # act-end malformed/decision_max_bytes-a-string
        "BRIEF_MAX_BYTES-zero": ("brief_route.py", lambda t: t + "\nBRIEF_MAX_BYTES = 0\n",  # act-block malformed/brief_max_bytes-zero replace -> 'BRIEF_MAX_BYTES-zero': ('brief_route.py', lambda t: t, 'BRIEF_MAX_BYTES is not a positive int'),
                                 "BRIEF_MAX_BYTES is not a positive int"),  # act-end malformed/brief_max_bytes-zero
        "BriefError-not-a-class": ("brief_route.py", lambda t: t + "\nBriefError = 'BriefError'\n",  # act-block malformed/brieferror-not-a-class replace -> 'BriefError-not-a-class': ('brief_route.py', lambda t: t, 'BriefError is not an Exception subclass'),
                                   "BriefError is not an Exception subclass"),  # act-end malformed/brieferror-not-a-class
        "decide-one-argument": ("brief_route.py", lambda t: t + "\ndef decide(brief):\n    return {}\n",  # act-block malformed/decide-one-argument replace -> 'decide-one-argument': ('brief_route.py', lambda t: t, 'decide is not a synchronous function of (brief, policy) and of (brief, policy, now=)'),
                                "decide is not a synchronous function of (brief, policy) and of (brief, policy, now=)"),  # act-end malformed/decide-one-argument
        "load_brief-not-callable": ("brief_route.py", lambda t: t + "\nload_brief = None\n",  # act-block malformed/load_brief-not-callable replace -> 'load_brief-not-callable': ('brief_route.py', lambda t: t, 'load_brief is not a synchronous function of (path)'),
                                    "load_brief is not a synchronous function of (path)"),  # act-end malformed/load_brief-not-callable
        "supervise-one-argument": ("route.py", lambda t: t + "\ndef supervise(command):\n    return 0\n",  # act-block malformed/supervise-one-argument replace -> 'supervise-one-argument': ('route.py', lambda t: t, 'supervise is not a synchronous function of (command, task_id, state, timeout, repair_exit_codes=)'),
                                   "supervise is not a synchronous function of (command, task_id, state, timeout, "
                                   "repair_exit_codes=)"),  # act-end malformed/supervise-one-argument
        "POLICY_MAX_BYTES-missing": ("route.py", lambda t: t + "\ndel POLICY_MAX_BYTES\n", "it lacks POLICY_MAX_BYTES"),  # act malformed/policy_max_bytes-missing replace -> 'POLICY_MAX_BYTES-missing': ('route.py', lambda t: t, 'it lacks POLICY_MAX_BYTES'),
        # GPT on 7e9564d (P2): the right parameters, but calling them runs nothing
        "supervise-async": ("route.py", lambda t: t + "\nasync def supervise(command, task_id, state, timeout=30):\n"  # act-block malformed/supervise-async replace -> 'supervise-async': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
                            "    return 0\n", "supervise is not a synchronous function of"),  # act-end malformed/supervise-async
        "supervise-async-behind-wraps": ("route.py", lambda t: t + (  # act-block malformed/supervise-async-behind-wraps replace -> 'supervise-async-behind-wraps': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
            "\nimport functools\n\n\nasync def _async_supervise(command, task_id, state, timeout=30):\n    return 0\n\n\n"
            "@functools.wraps(_async_supervise)\ndef supervise(*args, **kwargs):\n    return _async_supervise(*args, **kwargs)\n"),
            "supervise is not a synchronous function of"),  # act-end malformed/supervise-async-behind-wraps
        # GPT on 7e9564d (Convos #15, P2): dispatch also calls decide(brief, policy) without now
        "decide-now-required": ("brief_route.py", lambda t: t + "\ndef decide(brief, policy, *, now):\n    return {}\n",  # act-block malformed/decide-now-required replace -> 'decide-now-required': ('brief_route.py', lambda t: t, 'decide is not a synchronous function of (brief, policy) and of (brief, policy, now=)'),
                                "decide is not a synchronous function of (brief, policy) and of (brief, policy, now=)"),  # act-end malformed/decide-now-required
        # GPT on 8734a32 (P2): async behind a partial of a functools.wraps wrapper
        "supervise-partial-of-wrapped-async": ("route.py", lambda t: t + (  # act-block malformed/supervise-partial-of-wrapped-async replace -> 'supervise-partial-of-wrapped-async': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
            "\nimport functools\n\n\nasync def _async_supervise2(command, task_id, state, timeout=30):\n    return 0\n\n\n"
            "@functools.wraps(_async_supervise2)\ndef _wrapped_supervise2(*args, **kwargs):\n"
            "    return _async_supervise2(*args, **kwargs)\n\n\nsupervise = functools.partial(_wrapped_supervise2)\n"),
            "supervise is not a synchronous function of"),  # act-end malformed/supervise-partial-of-wrapped-async
        # GPT on eb817e9 (P2): a class binds the arguments but calling it constructs an object
        "supervise-a-class": ("route.py", lambda t: t + (  # act-block malformed/supervise-a-class replace -> 'supervise-a-class': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
            "\nclass supervise:\n    def __init__(self, command, task_id, state, timeout=30):\n        pass\n"),
            "supervise is not a synchronous function of"),  # act-end malformed/supervise-a-class
        # GPT on bde1039 (P2): a class or an async __call__ one layer in
        "supervise-partial-of-a-class": ("route.py", lambda t: t + (  # act-block malformed/supervise-partial-of-a-class replace -> 'supervise-partial-of-a-class': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
            "\nimport functools\n\n\nclass _SupervisorClass:\n    def __init__(self, command, task_id, state, timeout=30):\n"
            "        pass\n\n\nsupervise = functools.partial(_SupervisorClass)\n"),
            "supervise is not a synchronous function of"),  # act-end malformed/supervise-partial-of-a-class
        "load_host_policy-async-partial-subclass": ("route.py", lambda t: t + (  # act-block malformed/load_host_policy-async-partial-subclass replace -> 'load_host_policy-async-partial-subclass': ('route.py', lambda t: t, 'load_host_policy is not a synchronous function of'),
            "\nimport functools\n\n\nclass _AsyncPartial(functools.partial):\n    async def __call__(self, *args, **kwargs):\n"
            "        return None, 'x'\n\n\nload_host_policy = _AsyncPartial(lambda path: (None, 'x'))\n"),
            "load_host_policy is not a synchronous function of"),  # act-end malformed/load_host_policy-async-partial-subclass
        # GPT on 6067c87 (P2): an async function behind a partialmethod __call__ (passed on 3.10 and 3.11)
        "supervise-async-partialmethod-call": ("route.py", lambda t: t + (  # act-block malformed/supervise-async-partialmethod-call replace -> 'supervise-async-partialmethod-call': ('route.py', lambda t: t, 'supervise is not a synchronous function of'),
            "\nimport functools\n\n\nclass _PartialmethodSupervisor:\n"
            "    async def _run(self, command, task_id, state, timeout=30):\n        return 0\n\n"
            "    __call__ = functools.partialmethod(_run)\n\n\nsupervise = _PartialmethodSupervisor()\n"),
            "supervise is not a synchronous function of"),  # act-end malformed/supervise-async-partialmethod-call
        "decide-generator": ("brief_route.py", lambda t: t + "\ndef decide(brief, policy, now=None):\n    yield {}\n",  # act-block malformed/decide-generator replace -> 'decide-generator': ('brief_route.py', lambda t: t, 'decide is not a synchronous function of'),
                             "decide is not a synchronous function of"),  # act-end malformed/decide-generator
        "load_brief-async-generator": ("brief_route.py", lambda t: t + "\nasync def load_brief(path):\n    yield {}\n",  # act-block malformed/load_brief-async-generator replace -> 'load_brief-async-generator': ('brief_route.py', lambda t: t, 'load_brief is not a synchronous function of'),
                                       "load_brief is not a synchronous function of"),  # act-end malformed/load_brief-async-generator
        "load_host_policy-async-callable-object": ("route.py", lambda t: t + (  # act-block malformed/load_host_policy-async-callable-object replace -> 'load_host_policy-async-callable-object': ('route.py', lambda t: t, 'load_host_policy is not a synchronous function of'),
            "\nclass _AsyncPolicyLoader:\n    async def __call__(self, path):\n        return None, 'x'\n\n\n"
            "load_host_policy = _AsyncPolicyLoader()\n"), "load_host_policy is not a synchronous function of"),  # act-end malformed/load_host_policy-async-callable-object
    }

    def test_f1a_the_parent_refuses_helper_exports_of_the_wrong_shape(self):
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_9d8_f1a")
        for label, (file, edit, expect) in self.MALFORMED.items():
            with self.subTest(label):
                here = self.tree(f"f1a-{label}", file, edit)
                b = json.loads((self.fix / "brief-general.json").read_text())
                b["objective"] += f" (f1a-{label})"  # a decision of its own: each is used at most once
                out = io.StringIO()
                with mock.patch.object(D, "HERE", here), contextlib.redirect_stdout(out):  # site f1a/here act
                    rc = D.main(self.dispatch_args(self.write(f"f1a-{label}.json", b)))
                self.assertEqual(rc, 3, out.getvalue())
                self.assertIn(f"REFUSED: OSError: cannot load {file}: ", out.getvalue())
                self.assertIn(expect, out.getvalue())
                self.assertIn("(a version this dispatcher cannot use)", out.getvalue())

    def captured_child(self, label: str):
        """(D, child argv, auth path): a real parent run whose supervise() only records the child's command."""
        import contextlib
        import io
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_9d8")
        real, captured = D._load, {}

        def load_capturing(name, f):
            m = real(name, f)
            if f == "route.py":
                m.supervise = lambda cmd, *a, **k: captured.setdefault("cmd", cmd) and 0  # site captured_child/supervise act
            return m
        b = json.loads((self.fix / "brief-general.json").read_text())
        b["objective"] += f" ({label})"  # a decision of its own: each is used once
        brief = self.write(f"{label}.json", b)
        with mock.patch.object(D, "_load", load_capturing), contextlib.redirect_stdout(io.StringIO()), \
                PARENT_KEEPS_AUTH(D):  # site captured_child/load act
            D.main(self.dispatch_args(brief))
        self.assertIn("cmd", captured, "the supervisor was replaced: it recorded the child's command and ran nothing")
        return D, captured["cmd"][2:], Path(captured["cmd"][-1]), brief

    def run_child(self, D, argv, here=None):
        import contextlib
        import io
        import threading
        from unittest import mock
        err, box = io.StringIO(), {}

        def go():
            with contextlib.ExitStack() as stack:
                if here is not None:
                    stack.enter_context(mock.patch.object(D, "HERE", here))  # site run_child/here act
                stack.enter_context(contextlib.redirect_stderr(err))
                box["rc"] = D.main(argv)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(20)
        return t, box.get("rc"), err.getvalue()

    def test_f1b_the_sending_child_refuses_helper_exports_of_the_wrong_shape(self):
        for label in ("DECISION_MAX_BYTES-a-string", "decide-one-argument", "supervise-one-argument", "supervise-async",
                      "decide-generator", "decide-now-required"):
            file, edit, expect = self.MALFORMED[label]
            with self.subTest(label):
                self.ledger = self.dir / f"f1b-{label}-ledger.txt"  # one job per task id and ledger (Job identity)
                D, argv, auth, _ = self.captured_child(f"f1b-{label}")
                t, rc, err = self.run_child(D, argv, self.tree(f"f1b-{label}", file, edit))
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, D.CLOSED_BEFORE_SEND, err)  # consumed, refused, closed
                self.assertIn(expect, err)
                self.assertIn(expect, json.loads((auth.parent / "child-refusal.json").read_text())["refused-in-child"])

    def swap_after_reservation(self, D, brief: Path, swap):
        """Run the parent; right after it reserves the decision hash, swap(brief) replaces the brief file."""
        import contextlib
        import io
        import threading
        from unittest import mock
        real = D._reserve

        def reserve_then_swap(ledger, h, job):
            ok = real(ledger, h, job)
            swap(brief)  # no-act: the row's swap, marked where it acts (f2a, f2b)
            return ok
        out, box = io.StringIO(), {}

        def go():
            with mock.patch.object(D, "_reserve", reserve_then_swap), contextlib.redirect_stdout(out):  # site swap_after_reservation/reserve act
                box["rc"] = D.main(self.dispatch_args(brief))
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(20)
        if t.is_alive():  # release a blocked FIFO open before failing
            import os
            os.close(os.open(brief, os.O_WRONLY | os.O_NONBLOCK))  # no-act: releases the FIFO
            self.fail("dispatch blocked reading the brief")
        return box.get("rc"), out.getvalue()

    def test_f2a_the_parent_hashes_the_brief_within_its_bound_and_refuses_otherwise(self):
        import os

        def to_fifo(path):
            path.unlink()  # act-block f2a/to-fifo replace
            os.mkfifo(path)  # act-end f2a/to-fifo

        def oversized(path):
            path.write_bytes(b" " * (BR.BRIEF_MAX_BYTES + 1))  # act f2a/oversized write
        for label, swap, expect in (("fifo", to_fifo, "brief is not a regular file"),
                                    ("oversized", oversized, f"brief exceeds {BR.BRIEF_MAX_BYTES} bytes")):
            with self.subTest(label):
                # a ledger of its own: a reservation never issued blocks its task id (dispatch Job identity)
                self.ledger = self.dir / f"f2a-{label}-ledger.txt"
                D = _load(DISPATCH, "grok_dispatch_gpt_9d8_f2a")
                b = json.loads((self.fix / "brief-general.json").read_text())
                b["objective"] += f" (f2a-{label})"
                brief = self.write(f"f2a-{label}.json", b)
                h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
                rc, out = self.swap_after_reservation(D, brief, swap)
                self.assertEqual(rc, 3, out)
                self.assertIn(f"REFUSED: OSError: {expect}", out)
                self.assertNotIn("Dispatching", out)
                self.assertEqual(list((self.dir / "st").glob("dispatch-*")), [])  # nothing issued, nothing left
                self.assertIn(h, self.ledger.read_text(encoding="utf-8"))  # reserved before: stays used

    def test_f2b_the_sending_child_hashes_brief_and_policy_within_their_bounds(self):
        import os

        def brief_to_fifo(brief, policy):
            brief.unlink()  # act-block f2b/to-fifo replace
            os.mkfifo(brief)  # act-end f2b/to-fifo

        def policy_oversized(brief, policy):
            policy.write_bytes(b" " * (1024 * 1024 + 1))  # route.POLICY_MAX_BYTES + 1  # act f2b/oversized write
        for label, swap, expect in (("brief-fifo", brief_to_fifo, "brief is not a regular file"),
                                    ("policy-oversized", policy_oversized, "policy exceeds 1048576 bytes")):
            with self.subTest(label):
                D, argv, auth, brief = self.captured_child(f"f2b-{label}")
                policy = Path(json.loads(auth.read_text())["policy"])
                saved = policy.read_bytes()
                try:
                    swap(brief, policy)
                    t, rc, err = self.run_child(D, argv)
                    if t.is_alive():
                        os.close(os.open(brief, os.O_WRONLY | os.O_NONBLOCK))  # no-act: releases the FIFO
                        self.fail("the child blocked reading the brief")
                finally:
                    policy.write_bytes(saved)  # no-act: restores the child's policy
                self.assertEqual(rc, D.CLOSED_BEFORE_SEND, err)  # consumed, refused, closed
                self.assertIn(expect, err)
                self.assertIn(expect, json.loads((auth.parent / "child-refusal.json").read_text())["refused-in-child"])
                self.assertFalse((auth.parent / "response.json").exists())

    def test_f2c_file_sha_accepts_up_to_its_limit_and_hashes_every_byte(self):
        # GPT on 7e9564d (P3): f2a/f2b showed only refusals; an off-by-one that refused exactly `limit` bytes passed them
        import hashlib
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_9d8_f2c")
        limit = 3 * 65536 + 17  # spans several 64 KiB reads
        for size in (0, 1, limit - 1, limit, limit + 1, 2 * limit):
            with self.subTest(size=size):
                data = os.urandom(size)
                path = self.dir / f"f2c-{size}.bin"
                path.write_bytes(data)
                if size <= limit:
                    self.assertEqual(D._file_sha(path, "brief", limit), hashlib.sha256(data).hexdigest())
                else:
                    with self.assertRaisesRegex(OSError, f"brief exceeds {limit} bytes"):
                        D._file_sha(path, "brief", limit)
        with self.assertRaisesRegex(OSError, "brief is not a regular file"):
            D._file_sha(self.dir, "brief", limit)

    def test_f3_the_decision_is_written_without_newline_translation(self):
        # GPT on 9d89e01 (P3): on Linux write_text() and write_bytes() write the same bytes, so test_g4 could not tell
        # them apart. Here write_text() translates "\n" to "\r\n" as it does on Windows: the decision must not change.
        import contextlib
        import io
        from unittest import mock
        R = _load(ROUTE, "grok_route_gpt_9d8_f3")
        policy, err = R.load_host_policy(self.policy)
        self.assertIsNone(err)
        brief = self.fix / "brief-general.json"
        first = self.dir / "f3-first.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(R.run_brief(policy, brief, first), 0)
        n = first.stat().st_size
        real_write_text = Path.write_text

        def as_on_windows(self_, data, encoding=None, errors=None, newline=None):
            return real_write_text(self_, data, encoding=encoding, errors=errors,  # act-block f3/crlf replace -> return real_write_text(self_, data, encoding=encoding, errors=errors, newline=newline)
                                   newline="\r\n" if newline is None else newline)  # act-end f3/crlf
        real_module = R._brief_module

        def at_its_size():
            m = real_module()
            m.DECISION_MAX_BYTES = n  # site f3/limit act
            used.append(m.DECISION_MAX_BYTES)  # the bound the run used (GPT on 8f6150e, F2)
            return m
        used = []
        target, probe = self.dir / "f3-windows.json", self.dir / "f3-probe.txt"
        with mock.patch.object(Path, "write_text", as_on_windows), mock.patch.object(R, "_brief_module", at_its_size), \
                contextlib.redirect_stdout(io.StringIO()):  # site f3/write-text act; site f3/module act
            self.assertEqual(R.run_brief(policy, brief, target), 0)
            probe.write_text("a\nb")
        self.assertTrue(used)
        self.assertEqual(set(used), {n})  # the bound was the decision's own size: one byte more would be refused
        self.assertEqual(probe.read_bytes(), b"a\r\nb")  # the translation was in force (GPT on 680fb49)
        self.assertEqual(target.read_bytes(), first.read_bytes())
        self.assertLessEqual(target.stat().st_size, n)


class GPTReview7e9564d(GPTReview9d89e01):
    """GPT's review of 7e9564d (Convos #15): the ledger and the parent's reads of the child's records are bounded."""

    def run_parent(self, D, args, patches=()):
        """D.main(args) in a thread (a blocking read fails the test instead of hanging it): (rc, stdout)."""
        import contextlib
        import io
        import threading
        out, box = io.StringIO(), {}

        def go():
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                stack.enter_context(contextlib.redirect_stdout(out))
                box["rc"] = D.main(args)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(20)
        return t, box.get("rc"), out.getvalue()

    def own_brief(self, label: str) -> Path:
        b = json.loads((self.fix / "brief-general.json").read_text())
        b["objective"] += f" ({label})"  # a decision of its own
        return self.write(f"{label}.json", b)

    def with_ledger(self, args: list, ledger: Path) -> list:
        args = list(args)
        args[args.index("--ledger") + 1] = str(ledger)
        return args

    def test_l1_a_ledger_that_is_not_a_regular_file_is_refused_without_blocking(self):
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_7e9_l1")
        fifo = self.dir / "ledger-fifo"
        os.mkfifo(fifo)
        t, rc, out = self.run_parent(D, self.with_ledger(self.dispatch_args(self.own_brief("l1")), fifo))
        if t.is_alive():
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            self.fail("dispatch blocked reading a FIFO ledger")
        self.assertEqual(rc, 3, out)
        self.assertIn(f"REFUSED: ledger unusable: {fifo}: ledger ledger-fifo is not a regular file", out)

    def test_l2_a_ledger_past_its_bounds_or_not_utf8_is_refused(self):
        from unittest import mock
        h = "ab" * 32
        cases = {
            "long-line": (b"x" * 2000, {}, "has a line longer than 1024 bytes"),
            "long-last-line": ((h + "\n").encode() * 3 + b"y" * 70000, {}, "has a line longer than 1024 bytes"),
            "too-large": ((h + "\n").encode() * 80, {"LEDGER_MAX_BYTES": 4096}, "exceeds 4096 bytes"),
            "not-utf8": (b"\xff\xfe\n", {}, "is not valid UTF-8"),
        }
        for label, (content, bounds, expect) in cases.items():
            with self.subTest(label):
                D = _load(DISPATCH, "grok_dispatch_gpt_7e9_l2")
                ledger = self.dir / f"ledger-{label}.txt"
                ledger.write_bytes(content)
                patches = []
                if bounds:  # only the row that has a bound of its own (GPT on 8f6150e, F2)
                    patches = [mock.patch.object(D, k, v, create=True) for k, v in bounds.items()]  # site l2/bounds act
                t, rc, out = self.run_parent(D, self.with_ledger(self.dispatch_args(self.own_brief(f"l2-{label}")), ledger),
                                             patches)
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 3, out)
                self.assertIn(f"REFUSED: ledger unusable: {ledger}: ledger {ledger.name} {expect}", out)
                self.assertNotIn("Dispatching", out)

    def test_l3_a_ledger_at_its_bound_is_read(self):
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_7e9_l3")
        ledger = self.dir / "ledger-at-bound.txt"
        line = ("cd" * 32 + "\n").encode()
        ledger.write_bytes(line * 64)  # 4160 bytes
        with mock.patch.object(D, "LEDGER_MAX_BYTES", len(line) * 64, create=True):  # site l3/bound act
            self.assertEqual(D.LEDGER_MAX_BYTES, len(line) * 64)  # the ledger is exactly at the bound in force (F2)
            entries = []
            self.assertEqual(D._ledger_scan(ledger, entries.append), len(line) * 64)
            self.assertEqual(len(entries), 64)
        self.assertEqual(D._ledger_scan(self.dir / "no-such-ledger", entries.append), 0)

    def parent_with_child_record(self, label: str, name: str, data: bytes, rc: int):
        """Run the parent; its supervise() writes `name` (0600) into the private directory and returns rc."""
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_7e9")
        real = D._load

        def load(name_, f):
            m = real(name_, f)
            if f == "route.py":
                def supervise(cmd, *a, **k):
                    D._write_private(Path(cmd[-1]).parent / name, data)  # act parent_with_child_record/write write
                    return rc
                m.supervise = supervise  # site parent_with_child_record/supervise act
            return m
        return self.run_parent(D, self.dispatch_args(self.own_brief(label)), [mock.patch.object(D, "_load", load)])  # site parent_with_child_record/load act

    def test_r1_an_oversized_response_is_unreadable_not_read(self):
        # a child that consumed its authorization and left a response over the bound (with metadata claiming it whole):
        # the parent reads no further than the bound, records no outcome, and reports the outcome as unknown
        from unittest import mock
        content = "x" * (1024 * 1024)
        data = json.dumps({"mock": True, "choices": [{"message": {"content": content}}]}).encode()
        D = _load(DISPATCH, "grok_dispatch_gpt_7e9_r1")
        real = D._load

        def load(name_, f):
            m = real(name_, f)
            if f == "route.py":
                def supervise(cmd, *a, **k):
                    auth = Path(cmd[-1])
                    doc = json.loads(auth.read_bytes())
                    self.assertIsNone(D._consume(Path(doc["ledger"]), doc["ledger-generation"], doc["nonce"],  # act r1/consume write
                                                 doc["decision-sha256"], D._sha(auth.read_bytes())))
                    D._write_private(auth.parent / "response.json", data)  # act r1/response write
                    D._write_private(auth.parent / D.META_FILE, json.dumps(  # act r1/meta write
                        {"status": 200, "content-length": str(len(data)), "received": len(data),
                         "sha256": D._sha(data), "error": None}).encode())
                    return 0
                m.supervise = supervise  # site r1/supervise act
            return m
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("r1")), [mock.patch.object(D, "_load", load)])  # site r1/load act
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, D.SEND_UNRESOLVED, out[-500:])
        self.assertIn("the outcome is unknown (no readable response artifact (response.json exceeds 1048577 bytes))",
                      out)
        self.assertNotIn("outcome ", self.ledger.with_name(self.ledger.name + ".auth").read_text())
        self.assertLess(len(out), 4000)
        # the child's two files, as the simulated child wrote them (GPT on 8f6150e, F1): the response over the bound and
        # metadata claiming it whole, which the parent did not take on its word
        (hand_off,) = (self.dir / "st").glob("dispatch-*")
        self.assertEqual((hand_off / "response.json").stat().st_size, len(data))
        meta = hand_off / D.META_FILE
        self.assertTrue(meta.exists(), "no metadata beside the response")
        self.assertEqual(json.loads(meta.read_bytes())["received"], len(data))

    def test_r2_an_oversized_child_refusal_is_still_a_refusal_and_not_printed_whole(self):
        data = json.dumps({"refused-in-child": "y" * (128 * 1024)}).encode()
        t, rc, out = self.parent_with_child_record("r2", "child-refusal.json", data, 3)
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out[-500:])
        self.assertIn("REFUSED in the sending child", out)
        self.assertIn("its refusal record is unreadable: child-refusal.json exceeds 65536 bytes", out)
        self.assertLess(len(out), 4000)

    def test_r3_the_child_writes_a_refusal_the_parent_can_read_back(self):
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_7e9_r3")
        priv = self.dir / "dispatch-r3"
        os.mkdir(priv, 0o700)
        os.chmod(priv, 0o700)
        identity = SimpleNamespace(nonce="a" * 32, auth_sha="b" * 64)  # the authorization the note is about
        D._report_refusal(priv, "z" * 100000, identity)
        self.assertLessEqual((priv / D.REFUSAL_FILE).stat().st_size, D.REFUSAL_MAX_BYTES)
        why, bound = D._child_refusal(priv, identity)
        self.assertTrue(bound)
        self.assertTrue(why.startswith("z" * D.REFUSAL_REASON_MAX) and why.endswith(" [truncated]"), why[-40:])
        self.assertIsNone(D._child_refusal(priv, SimpleNamespace(nonce="c" * 32, auth_sha="b" * 64)))  # another's


class GPTReview8734a32(GPTReview7e9564d):
    """GPT's review of 8734a32 (Convos #22): nested call layers, ledger memory, ledger capacity."""

    def test_s1_async_or_generator_at_any_nested_call_layer_is_not_synchronous(self):
        import functools
        D = _load(DISPATCH, "grok_dispatch_gpt_873_s1")

        async def a(x):
            return x

        def g(x):
            yield x

        def sync(x):
            return x

        @functools.wraps(a)
        def wa(*args, **kw):
            return a(*args, **kw)

        @functools.wraps(g)
        def wg(*args, **kw):
            return g(*args, **kw)

        @functools.wraps(sync)
        def ws(*args, **kw):
            return sync(*args, **kw)

        class AsyncCall:
            async def __call__(self, x):
                return x

        class SyncCall:
            def __call__(self, x):
                return x

        class WrapsCall:
            __call__ = wa

        class PartialWrapsCall:
            __call__ = functools.partial(wa)

        class Methods:
            m = wa
            n = sync

        deep = sync
        for _ in range(100):
            deep = functools.wraps(deep)(lambda *x, **k: None)
        looped = functools.wraps(sync)(lambda *x: None)
        looped.__wrapped__ = looped  # site s1/looped owned
        not_synchronous = {
            "partial(wraps(async))": functools.partial(wa),
            "object.__call__ = wraps(async)": WrapsCall(),
            "object.__call__ = partial(wraps(async))": PartialWrapsCall(),
            "partial(object with async __call__)": functools.partial(AsyncCall()),
            "partial(partial(wraps(generator)))": functools.partial(functools.partial(wg)),
            "bound method of wraps(async)": Methods().m,
            "a __wrapped__ cycle": looped,
            "more than CALL_LAYERS_MAX layers": deep,
            "a class": SyncCall,  # bde1039: a class at any layer is not a helper function
        }
        synchronous = {"function": sync, "partial(function)": functools.partial(sync), "wraps(function)": ws,
                       "partial(wraps(function))": functools.partial(ws), "object with __call__": SyncCall(),
                       "bound method": Methods().n, "builtin": len, "partial(builtin)": functools.partial(len)}
        for label, value in not_synchronous.items():
            with self.subTest(label):
                self.assertFalse(D._synchronous(value))
        for label, value in synchronous.items():
            with self.subTest(label):
                self.assertTrue(D._synchronous(value))

    def test_m1_scanning_a_ledger_of_blank_lines_keeps_no_entries_and_still_reads_to_eof(self):
        import tracemalloc
        D = _load(DISPATCH, "grok_dispatch_gpt_873_m1")
        h = "ef" * 32
        ledger = self.dir / "blank-ledger.txt"
        ledger.write_bytes(b"\n" * (3 * 1024 * 1024) + (h + "\n").encode())
        tracemalloc.start()
        try:
            found = D._ledger_has(ledger, h)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertTrue(found)  # the hash after three million blank lines is read
        self.assertLess(peak, 2 * 1024 * 1024, f"peak {peak} bytes for a 3 MiB ledger of blank lines")
        bad = self.dir / "blank-then-bad.txt"
        bad.write_bytes(b"\n" * (1024 * 1024) + b"\xff\n")
        with self.assertRaisesRegex(OSError, "is not valid UTF-8"):  # still validated to the end
            D._ledger_has(bad, h)

    def test_c1_a_full_ledger_refuses_before_the_reservation(self):
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_873_c1")
        ledger = self.dir / "c1-ledger.txt"
        done = [(f"{i:x}" * 32, f"{i:x}" * 64) for i in (1, 2, 3)]  # three completed dispatches: (nonce, decision)
        # three completed dispatches and one reserved, not issued
        auth = write_pair(ledger, "".join(R(h) + "\n" for _, h in done) + R("ab" * 32) + "\n",
                          "".join(f"issued {n} {h} {'d4' * 32}\nconsumed {n}\n" for n, h in done))
        # what the reserved one owes (issued, consumed, outcome and its marker), the three consumed ones' outcome
        # records and markers (not yet recorded), and this dispatch's own lines; #187's request id and cost make the
        # longest outcome record 471 bytes, 514 with its marker
        o = D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES
        room = auth.stat().st_size + (170 + 42 + o) + 3 * o + (170 + 42 + o)
        before = (ledger.read_bytes(), auth.read_bytes())
        brief = self.own_brief("c1")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        t, rc, out = self.run_parent(D, self.with_ledger(self.dispatch_args(brief), ledger),
                                     [mock.patch.object(D, "LEDGER_MAX_BYTES", room - 1)])  # one byte short  # site c1/bound act
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertIn(f"REFUSED: OSError: ledger {ledger.name} is full for new dispatches", out)
        self.assertNotIn("Dispatching", out)
        self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)  # nothing recorded
        self.assertNotIn(h, ledger.read_text())
        self.assertEqual(list((self.dir / "st").glob("dispatch-*")), [])

    def test_c2_a_dispatch_reserved_at_the_capacity_bound_completes(self):
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_873_c2")
        ledger = self.dir / "c2-ledger.txt"  # a new pair: its generation, issued, consumed and outcome auth bytes
        bound, seen, real_reserve = len(GEN_LINE) + 170 + 42 + D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES, [], D._reserve

        def reserve(*a, **k):
            seen.append(D.LEDGER_MAX_BYTES)  # the bound the reservation saw (GPT on 8f6150e, F2)
            return real_reserve(*a, **k)
        t, rc, out = self.run_parent(D, self.with_ledger(self.dispatch_args(self.own_brief("c2")), ledger),
                                     [mock.patch.object(D, "LEDGER_MAX_BYTES", bound),  # site c2/bound act
                                      mock.patch.object(D, "_reserve", reserve)])  # site c2/reserve instrument
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 0, out)
        auth = ledger.with_name(ledger.name + ".auth")
        # generation, issued, consumed and its completed outcome, within the room the reservation kept for it
        lines = auth.read_text().splitlines()
        self.assertEqual([line.split()[0] for line in lines],
                         ["generation", "issued", "consumed", "outcome", "committed"])
        self.assertEqual(lines[-2].split()[4], "completed")
        self.assertLessEqual(len(auth.read_bytes()), len(GEN_LINE) + 170 + 42 + D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES)
        self.assertEqual(seen, [bound])

    def test_c3_no_append_takes_a_ledger_past_its_hard_bound(self):
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_873_c3")
        ledger = self.dir / "c3-ledger.txt"
        ledger.write_text("ab" * 32 + "\n")  # 65 bytes
        with mock.patch.object(D, "LEDGER_MAX_BYTES", 130, create=True), D._flocked(ledger) as fd:  # site c3/bound act
            D._append_line(ledger, "cd" * 32, fd)  # 130: at the bound
            with self.assertRaisesRegex(OSError, "c3-ledger.txt is full"):
                D._append_line(ledger, "x", fd)
        self.assertEqual(ledger.stat().st_size, 130)


class GPTReviewEb817e9(GPTReview8734a32):
    """GPT's review of eb817e9 (Convos #28): shared call layers, classes, unterminated ledgers, capacity claims."""

    def test_w1_a_layer_reached_twice_is_not_a_cycle_and_a_class_is_not_a_helper(self):
        import functools
        D = _load(DISPATCH, "grok_dispatch_gpt_eb8_w1")

        def sync(x):
            return x

        async def a(x):
            return x

        shared = functools.update_wrapper(functools.partial(sync), sync)  # .func and .__wrapped__ are both sync
        wrapper = functools.wraps(sync)(lambda *args: sync(*args))
        diamond = functools.partial(wrapper)
        diamond.__wrapped__ = wrapper  # .func and .__wrapped__ are the same wrapper, which wraps sync  # site w1/diamond owned
        shared_async = functools.update_wrapper(functools.partial(a), a)
        looped = functools.wraps(sync)(lambda *x: None)
        looped.__wrapped__ = looped  # site w1/looped owned

        class Helper:
            def __init__(self, path):
                self.path = path
        for label, value in {"partial whose __wrapped__ is its func": shared, "diamond": diamond}.items():
            with self.subTest(label):
                self.assertTrue(D._synchronous(value))
                self.assertTrue(D._accepts(None)(value))
        for label, value in {"shared async": shared_async, "true cycle": looped, "a class": Helper}.items():
            with self.subTest(label):
                self.assertFalse(D._accepts(None)(value))
        self.assertFalse(D._synchronous(shared_async))
        self.assertIsNone(D._call_layers(looped))

    def test_t1_a_ledger_ending_without_a_newline_is_refused_not_appended_to(self):
        D = _load(DISPATCH, "grok_dispatch_gpt_eb8_t1")
        h = "ab" * 32
        for which in ("ledger", "auth ledger"):
            with self.subTest(which):
                ledger = self.dir / f"t1-{which.replace(' ', '-')}.txt"
                auth = write_pair(ledger, R(h) + "\n", "")
                target = ledger if which == "ledger" else auth
                target.write_bytes(target.read_bytes() + b"cd" * 10)  # an interrupted write: no newline  # no-act: the interrupted ledger a test prepares
                before = (ledger.read_bytes(), auth.read_bytes())
                t, rc, out = self.run_parent(D, self.with_ledger(self.dispatch_args(self.own_brief(
                    f"t1-{which.replace(' ', '-')}")), ledger))
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 3, out)
                self.assertIn(f"ledger {target.name} ends without a newline", out)
                self.assertNotIn("Dispatching", out)
                self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)
        tail = self.dir / "t1-append.txt"
        tail.write_bytes(b"ef" * 10)
        with self.assertRaisesRegex(OSError, "ends without a newline"), D._flocked(tail) as fd:  # every append
            D._append_line(tail, "cd" * 32, fd)
        self.assertEqual(tail.read_bytes(), b"ef" * 10)

    def test_k1_admissions_count_what_earlier_reservations_still_owe(self):
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_eb8_k1")
        h1, h2, n1 = "a1" * 32, "b2" * 32, "c3" * 16
        issued = f"issued {n1} {h1} {'d4' * 32}\n"
        consumed = f"consumed {n1}\n"
        self.assertEqual((len(issued), len(consumed)), (170, 42))
        g = len(GEN_LINE)  # the auth ledger's generation record
        o = D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES  # the longest outcome record and its marker: 327 + 43 in
        self.assertEqual(o, 520)  # mock mode's format, 477 + 43 with #187's request id, cost, real record length and
        # longest class (content_filtered, the owner's decision of 2026-12-12)
        each = 170 + 42 + o  # what each dispatch owes until written: issued, consumed, its outcome and marker
        outcome = f"outcome {n1} {h1} {tj(h1)} completed 200 {'e5' * 32} 120 - -\ncommitted {n1}\n"
        cases = {  # label: (ledger, auth ledger, bytes needed for one more reservation)
            "two admissions before any auth write": (R(h1) + "\n", "", g + each + each),
            "issued, not yet consumed": (R(h1) + "\n", issued, g + 170 + 42 + o + each),
            "issued and consumed": (R(h1) + "\n", issued + consumed, g + 170 + 42 + o + each),
            "issued, consumed and resolved": (R(h1) + "\n", issued + consumed + outcome,
                                              g + 170 + 42 + len(outcome) + each),
        }
        for label, (ledger_text, auth_text, need) in cases.items():
            for fits, bound, ok in (("fits", need, True), ("one byte short", need - 1, False)):  # stable labels (GPT
                with self.subTest(label=label, fits=fits):  # on 5a84be7, F7); the bound in force is asserted below
                    ledger = self.dir / f"k1-{abs(hash((label, bound)))}.txt"
                    write_pair(ledger, ledger_text, auth_text)
                    with mock.patch.object(D, "LEDGER_MAX_BYTES", bound):  # site k1/bound act
                        self.assertEqual(D.LEDGER_MAX_BYTES, bound)  # the bound in force (GPT on 8f6150e, F2)
                        if ok:
                            self.assertTrue(D._reserve(ledger, h2, tj(h2)))
                        else:
                            with self.assertRaisesRegex(OSError, "is full for new dispatches"):
                                D._reserve(ledger, h2, tj(h2))
                            self.assertEqual(ledger.read_text(), GEN_LINE + ledger_text)  # nothing recorded

    # end of GPTReviewEb817e9


class GPTReviewBde1039(GPTReviewEb817e9):
    """GPT's review of bde1039 (Convos #36): the function-only contract holds at every invocation layer."""

    def test_v1_a_class_or_an_async_call_at_any_layer_is_not_a_helper_function(self):
        import functools
        D = _load(DISPATCH, "grok_dispatch_gpt_bde_v1")

        class Helper:
            def __init__(self, path):
                self.path = path

        def sync(path):
            return path

        class CallIsAClass:
            __call__ = Helper

        class AsyncPartial(functools.partial):
            async def __call__(self, *args, **kwargs):
                return None

        class GeneratorPartial(functools.partial):
            def __call__(self, *args, **kwargs):
                yield None

        class SyncPartial(functools.partial):
            def __call__(self, *args, **kwargs):
                return super().__call__(*args, **kwargs)

        refused = {
            "partial(class)": functools.partial(Helper),
            "a wraps chain reaching a class": functools.wraps(Helper)(lambda *a: Helper(*a)),
            "partial(wraps(class))": functools.partial(functools.wraps(Helper)(lambda *a: Helper(*a))),
            "an object whose __call__ is a class": CallIsAClass(),
            "a partial subclass with an async __call__": AsyncPartial(sync),
            "a partial subclass with a generator __call__": GeneratorPartial(sync),
        }
        accepted = {"function": sync, "partial(function)": functools.partial(sync),
                    "a partial subclass with a sync __call__": SyncPartial(sync),
                    "a partial subclass without its own __call__": type("Plain", (functools.partial,), {})(sync)}
        # partial(partial subclass): Python 3.13 flattens it to partial(sync), so the async __call__ is never called and
        # it is synchronous; 3.10 and 3.11 keep the subclass, and calling it returns a coroutine. Expect what it does.
        nested = functools.partial(AsyncPartial(sync))
        (accepted if nested.func is sync else refused)["partial(partial subclass with an async __call__)"] = nested
        for label, value in refused.items():
            with self.subTest(label):
                self.assertFalse(D._accepts(None)(value))
        for label, value in accepted.items():
            with self.subTest(label):
                self.assertTrue(D._accepts(None)(value))
        self.assertNotIn(type(sync).__call__, D._call_layers(sync))  # builtin slots are not walked as layers


class GPTReview6067c87(GPTReviewBde1039):
    """GPT's review of 6067c87 (Convos #41): a partialmethod is followed to the function it invokes, on every Python."""

    def test_p1_partialmethod_backed_helpers_are_judged_by_their_function(self):
        import functools
        D = _load(DISPATCH, "grok_dispatch_gpt_606_p1")

        async def a(self, path):
            return path

        def g(self, path):
            yield path

        def f(self, path):
            return path

        class AsyncCall:
            __call__ = functools.partialmethod(a)

        class GeneratorCall:
            __call__ = functools.partialmethod(g)

        class SyncCall:
            __call__ = functools.partialmethod(f)

        class Methods:
            am = functools.partialmethod(a)
            gm = functools.partialmethod(g)
            sm = functools.partialmethod(f)
            nested = functools.partialmethod(functools.partialmethod(a))

        refused = {  # label: (value, the arguments it is called with)
            "__call__ = partialmethod(async)": (AsyncCall(), (None,)),
            "__call__ = partialmethod(generator)": (GeneratorCall(), (None,)),
            "unbound partialmethod(async)": (Methods.am, (None, None)),
            "unbound partialmethod(generator)": (Methods.gm, (None, None)),
            "bound partialmethod(async)": (Methods().am, (None,)),
            "partial(object with __call__ = partialmethod(async))": (functools.partial(AsyncCall()), (None,)),
            "unbound partialmethod(partialmethod(async))": (Methods.nested, (None, None)),  # GPT on 46fa979 (P3)
            "bound partialmethod(partialmethod(async))": (Methods().nested, (None,)),
        }
        accepted = {
            "__call__ = partialmethod(sync)": (SyncCall(), (None,)),
            "unbound partialmethod(sync)": (Methods.sm, (None, None)),
            "bound partialmethod(sync)": (Methods().sm, (None,)),
        }
        for label, (value, args) in refused.items():
            with self.subTest(label):
                self.assertFalse(D._accepts(*args)(value))
        for label, (value, args) in accepted.items():
            with self.subTest(label):
                self.assertTrue(D._accepts(*args)(value))
        # every async layer is found whatever this Python's inspect knows about partialmethod
        self.assertIn(a, D._call_layers(AsyncCall()))
        self.assertIn(a, D._call_layers(Methods.am))


class BreakTest46fa979(GPTReview6067c87):
    """Break test of 46fa979 (merge gate step 2): contract probes from a fresh reader's hypotheses."""

    def test_b1_a_child_that_did_not_consume_the_authorization_writes_no_refusal_record(self):
        # H1: a second child on the same authorization, refused at _consume, wrote child-refusal.json; the parent then
        # printed "No request sent" although the consuming child had sent (it was killed before response.json)
        import http.server
        import os
        import threading
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_bt46f_b1")
        pause, posts = Pause(), []

        class Slow(http.server.BaseHTTPRequestHandler):  # site b1/server owned
            def do_POST(self):
                posts.append(self.rfile.read(int(self.headers.get("Content-Length", "0"))))  # no-act: the request, recorded
                pause.hold()  # act b1/hold pause
                try:
                    self.send_response(200)  # no-act: the reply after the hold; its child was killed, nothing reads it
                    self.end_headers()  # no-act: the reply after the hold
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        real, seen = D._load, {}

        def load(name, f):
            m = real(name, f)
            if f == "route.py":
                def supervise(cmd, *a, **k):
                    child = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # no-act: runs the real child, the job the site b1/supervise substitutes
                    seen["got"] = pause.entered()  # the consuming child's POST reached the server, its answer held  # no-act: the handshake
                    child.kill()  # as a timeout kill, before it writes response.json  # act b1/kill kill
                    seen["wait"] = child.wait()  # as the operating system reports it (GPT on 680fb49)  # no-act: records the child's exit
                    second = subprocess.run(cmd, capture_output=True, text=True, timeout=60)  # same authorization  # act b1/second-child interleave -> second = SimpleNamespace(returncode=None, stderr='')
                    seen["second"] = (second.returncode, second.stderr)
                    seen["auth"] = Path(cmd[-1])
                    return 2
                m.supervise = supervise  # site b1/supervise act
            return m
        args = self.dispatch_args(self.own_brief("b1"))
        args[args.index("--base-url") + 1] = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site b1/load act
        finally:
            pause.release()
            server.shutdown()
        self.assertTrue(pause.left())
        self.assertEqual(pause.waits, [(False, True)])  # the answer was held until after the kill (GPT on 8f6150e, F4)
        self.assertIn("got", seen, "the supervisor was replaced: it killed the child after its request")
        self.assertTrue(seen["got"])
        self.assertEqual(seen["wait"], -__import__("signal").SIGKILL)  # killed, not ended some other way
        self.assertEqual(len(posts), 1)
        self.assertEqual(seen["second"][0], 3)
        self.assertIn("already used", seen["second"][1])
        self.assertFalse((seen["auth"].parent / "child-refusal.json").exists())
        # #185's job identity (31ce96a): a consumed authorization with no artifact is an unknown outcome; the parent
        # passes the watchdog's code through and the task stays blocked
        self.assertEqual(rc, 2, out)
        self.assertIn("the outcome is unknown", out)
        self.assertNotIn("No request sent", out)

    def test_b2_removing_lock_files_while_a_reservation_is_held_does_not_allow_a_second(self):
        # H2: the lock was "<ledger>.lock", a file with no data; removing it while held (as stale) let a second
        # dispatch lock a new one and reserve the same hash. The lock is now on the ledger file itself.
        import os
        import threading
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_bt46f_b2")
        L = self.dir / "b2-ledger.txt"
        h = "ab" * 32
        real_scan, pause, res = D._ledger_scan, Pause(20), {}

        def scan(path, *a, **k):
            r = real_scan(path, *a, **k)
            if threading.current_thread().name == "A" and path == L and not pause.waits:  # no-act: selects thread A's first scan; the pause below is the act
                pause.hold()  # act b2/hold pause
            return r
        with mock.patch.object(D, "_ledger_scan", scan):  # site b2/scan act
            a = threading.Thread(target=lambda: res.__setitem__("A", D._reserve(L, h, tj(h))), name="A")
            a.start()
            self.assertTrue(pause.entered())  # A holds the lock, inside its scan
            # the cleanup of H2 removed every lock file it found; the lock is now the ledger itself, so there is
            # none (asserted) and nothing to remove (GPT on 8f6150e, F1: a condition, not an act that must happen)
            self.assertEqual(list(self.dir.glob("b2-ledger.txt*.lock")), [])
            b = threading.Thread(target=lambda: res.__setitem__("B", D._reserve(L, h, tj(h))), name="B")
            b.start()
            b.join(1)
            self.assertTrue(b.is_alive(), "the second reservation must wait for the first")
            pause.release()
            a.join(20)
            b.join(20)
        self.assertEqual(pause.waits, [(False, True)])  # A held the lock until after B was seen waiting
        self.assertIsInstance(res.get("A"), str)  # A reserved (its pair's generation)
        self.assertIsNone(res.get("B"))  # B found the hash used
        self.assertEqual(reservations(L), [h])

    def test_b2b_a_ledger_that_is_not_a_regular_file_is_refused_at_the_lock(self):
        D = _load(DISPATCH, "grok_dispatch_bt46f_b2b")
        d = self.dir / "b2b-dir"
        d.mkdir()
        with self.assertRaises(OSError):
            D._reserve(d, "ab" * 32, tj("ab" * 32))

    def test_b3_an_auth_ledger_that_is_not_this_ledgers_is_refused_before_the_reservation(self):
        # H3: owed bytes came from whole-file counts, so a rotated ledger's old issued lines hid a new reservation's
        # debt, and a reserved dispatch then failed for room. Records are now matched; an auth ledger that does not
        # belong to this ledger is refused before anything is recorded.
        import re
        D = _load(DISPATCH, "grok_dispatch_bt46f_b3")
        n1, h1, n2, h2 = "1" * 32, "a" * 64, "2" * 32, "b" * 64
        pair = lambda n, h: f"issued {n} {h} {'d4' * 32}\nconsumed {n}\n"
        cases = {  # label: (ledger, auth ledger, expected refusal)
            "ledger rotated, .auth kept": ("", pair(n1, h1) + pair(n2, h2), "records issues for decisions that are not reserved"),
            "a foreign line": (R(h1) + "\n", pair(n1, h1) + "hello world\n",
                               "has a record this dispatcher did not write"),
            "a reservation line in the auth ledger": (R(h1) + "\n", h2 + "\n",
                                                      "has a record this dispatcher did not write"),
            "an issued nonce twice": (R(h1) + "\n" + R(h2) + "\n",
                                      f"issued {n1} {h1} {'d4' * 32}\nissued {n1} {h2} {'d4' * 32}\n",
                                      "did not write (or wrote twice)"),
            "consumed before issued": (R(h1) + "\n", f"consumed {n1}\nissued {n1} {h1} {'d4' * 32}\n", "did not write"),
            "consumed twice": (R(h1) + "\n", pair(n1, h1) + f"consumed {n1}\n", "did not write (or wrote twice)"),
            # GPT on 8a875d0 (F4): one decision issued twice under two nonces (issue() runs once per reservation)
            "one decision issued twice": (R(h1) + "\n", pair(n1, h1) + pair(n2, h1), "did not write (or wrote twice)"),
        }
        for label, (ledger_text, auth_text, expect) in cases.items():
            with self.subTest(label):
                ledger = self.dir / f"b3-{abs(hash(label))}.txt"
                auth = write_pair(ledger, ledger_text, auth_text)
                with self.assertRaisesRegex(OSError, re.escape(expect)):
                    D._reserve(ledger, "c" * 64, tj("c" * 64))
                self.assertEqual((ledger.read_text(), auth.read_text()), (GEN_LINE + ledger_text, GEN_LINE + auth_text))
        ok = self.dir / "b3-ok.txt"  # control: the same records, belonging together, are admitted
        write_pair(ok, R(h1) + "\n" + R(h2) + "\n", pair(n1, h1) + pair(n2, h2))
        self.assertTrue(D._reserve(ok, "c" * 64, tj("c" * 64)))

    # end of BreakTest46fa979


class OwnerDecisions46fa979(BreakTest46fa979):
    """The owner's decisions on the break test of 46fa979 (H4-H7)."""

    def test_o4_a_supervisor_that_would_not_start_refuses_before_the_reservation(self):
        # H4: the watchdog's own exit 3 (busy lock, a state of another task) came after the reservation and the issued
        # authorization, under the code documented as "refused, no process started"
        import fcntl
        import os
        D = _load(DISPATCH, "grok_dispatch_owner_o4")
        cases = {"busy lock": "is held by another dispatch", "another task's state": "use a separate --state-dir"}
        for label, expect in cases.items():
            with self.subTest(label):
                brief = self.own_brief(f"o4-{label.replace(' ', '-')}")
                h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
                st = self.dir / "st"
                st.mkdir(exist_ok=True)
                state = st / "watchdog-state.json"
                lock = None
                if label == "busy lock":  # another dispatch's watchdog holds the state lock
                    lock = os.open(state.with_name(state.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
                    fcntl.flock(lock, fcntl.LOCK_EX)
                else:
                    state.write_text(json.dumps({"task_id": "grok-dispatch-some-other-task", "attempts": 0,
                                                 "repairs_used": 0, "history": []}))
                try:
                    t, rc, out = self.run_parent(D, self.dispatch_args(brief))
                finally:
                    if lock is not None:
                        fcntl.flock(lock, fcntl.LOCK_UN)
                        os.close(lock)
                    state.unlink(missing_ok=True)
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 3, out)
                self.assertIn("REFUSED: ", out)
                self.assertIn(expect, out)
                self.assertIn("No request sent; no process started.", out)
                self.assertNotIn("Dispatching", out)
                self.assertNotIn(h, self.ledger.read_text() if self.ledger.exists() else "")  # not reserved
                self.assertEqual(list(st.glob("dispatch-*")), [])  # nothing issued
        self.assertEqual(self.mock.requests(), [])

    def test_o5_a_ledger_another_user_owns_or_can_write_is_refused(self):
        # H5: another user who owned a 0666 ledger in a shared directory truncated it, and the same decision was sent
        # again; ledgers now follow _read_private's rule (this user's own file, not writable by group or others).
        # "Owned by another user" is the target file's st_uid seen as another uid (os.fstat wrapped for that inode
        # only), not a chown: the CI runner is not root (GPT on 8a875d0, F3). The group/others modes are real.
        import contextlib
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_owner_o5")
        h1 = "a" * 64
        real_fstat = os.fstat
        cases = {  # label: (which file, owned by another user, mode)
            "ledger owned by another user": ("ledger", True, 0o600),
            "ledger writable by group": ("ledger", False, 0o620),
            "ledger writable by others": ("ledger", False, 0o606),
            "auth ledger owned by another user": ("auth", True, 0o600),
            "auth ledger writable by others": ("auth", False, 0o666),
        }
        for label, (which, foreign, mode) in cases.items():
            with self.subTest(label):
                ledger = self.dir / f"o5-{abs(hash(label))}.txt"
                auth = write_pair(ledger, R(h1) + "\n", "")
                target = ledger if which == "ledger" else auth
                os.chmod(target, mode)
                tid = (os.stat(target).st_dev, os.stat(target).st_ino)

                def fstat(fd):
                    st = real_fstat(fd)
                    if (st.st_dev, st.st_ino) == tid:
                        faked.append(fd)  # the code asked about the target: the witness that it saw this owner
                        return os.stat_result(tuple(st)[:4] + (os.getuid() + 1,) + tuple(st)[5:10])  # no-act: the value the site o5/fstat substitutes; its removal is the site's
                    return st
                before, faked = (ledger.read_bytes(), auth.read_bytes()), []
                with contextlib.ExitStack() as stack:
                    if foreign:  # only where another owner is the case (GPT on 8f6150e, F2)
                        stack.enter_context(mock.patch.object(os, "fstat", fstat))  # site o5/fstat act
                    with self.assertRaisesRegex(OSError, f"ledger {target.name} is not this user's own file, or group "
                                                         "or others can write it"):
                        D._reserve(ledger, "c" * 64, tj("c" * 64))
                    with self.assertRaisesRegex(OSError, "is not this user's own file"):  # verify()'s unlocked check
                        D._ledger_has(target, h1)
                self.assertEqual(bool(faked), foreign)
                self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)
        ok = self.dir / "o5-ok.txt"  # control: this user's own 0644 ledger is used
        write_pair(ok, R(h1) + "\n", "")
        os.chmod(ok, 0o644)
        self.assertTrue(D._reserve(ok, "c" * 64, tj("c" * 64)))
        self.assertTrue(D._ledger_has(ok, h1))

    def test_o6_a_decision_too_large_to_write_is_blocked_by_decide_not_refused_by_the_writer(self):
        # H6: a valid 364 KB policy gave "Route: delegate" and then "the decision exceeds 2097152 bytes; not written"
        p = json.loads(self.policy.read_text())
        extra = json.loads(json.dumps(p["profiles"][0]))
        extra["id"] = "mock-grok-FAKE-2"
        extra["provider"] = "é" * 180000  # fails Gate 1; its text appears twice in the gate walk, 6 bytes per é
        p["profiles"].append(extra)
        pol = self.dir / "o6-policy.json"
        pol.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")  # 364 KB: within the 1 MiB policy bound
        out = self.dir / "o6.decision.json"
        r = self.route(self.fix / "brief-general.json", policy=pol, decision_out=out)
        self.assertIn("Route:             blocked", r.stdout)
        self.assertIn("FirstFailingGate:  Gate 1", r.stdout)
        self.assertIn("over the 2097152-byte bound route.py writes and dispatch.py reads", r.stdout)
        self.assertNotIn("not written", r.stdout)
        self.assertFalse(out.exists())
        # the same brief and the original policy still decide delegate, with the same hash as before this change
        r2 = self.route(self.fix / "brief-general.json", decision_out=self.dir / "o6-ok.json")
        self.assertIn("Route:             delegate", r2.stdout)
        dec = json.loads((self.dir / "o6-ok.json").read_text(encoding="utf-8"))
        self.assertEqual(BR.decision_bytes(dec), (self.dir / "o6-ok.json").read_bytes())  # one form, measured and written

    def test_o7_the_task_id_message_states_the_128_character_limit_in_both_hosts(self):
        b = read("brief-general.json")
        b["taskId"] = "a" * 129
        with self.assertRaises(BR.BriefError) as cm:
            BR.validate_brief(b)
        message = "taskId must match [A-Za-z0-9][A-Za-z0-9._-]{0,127} (1 to 128 characters)"
        self.assertEqual(str(cm.exception), message)
        mjs = (GROK.parents[0] / "claude-code" / "route.mjs").read_text(encoding="utf-8")
        self.assertIn(f"fail('{message}')", mjs)  # the Claude Code host says the same

    def test_o4b_the_watchdogs_other_pre_launch_refusals_are_checked_before_the_reservation(self):
        # GPT on 8a875d0 (F1): --timeout 0, and a spent repair allowance with no repair pending, reached the reservation
        # and the issued authorization before the watchdog refused
        D = _load(DISPATCH, "grok_dispatch_gpt_8a8_o4b")
        spent = {"task_id": "grok-dispatch-general-task", "attempts": 1, "repairs_used": 1,
                 "history": [{"outcome": "failed", "ts": 1.0, "elapsed_s": 1.0, "log_tail": "", "failing_tests": [],
                              "diff_hash": "a", "error": "failed"}]}
        cases = {"--timeout 0": (["--timeout", "0"], None, "--timeout must be > 0"),
                 "--timeout -5": (["--timeout", "-5"], None, "--timeout must be > 0"),
                 "repair allowance spent": ([], spent, "repair allowance for general-task")}
        for label, (extra, state, expect) in cases.items():
            with self.subTest(label):
                brief = self.own_brief(f"o4b-{abs(hash(label))}")
                h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
                st = self.dir / "st"
                st.mkdir(exist_ok=True)
                sf = st / "watchdog-state.json"
                if state is not None:
                    sf.write_text(json.dumps(state))
                try:
                    t, rc, out = self.run_parent(D, self.dispatch_args(brief) + extra)
                finally:
                    sf.unlink(missing_ok=True)
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 3, out)
                self.assertIn("REFUSED: ", out)
                self.assertIn(expect, out)
                self.assertNotIn("Dispatching", out)
                self.assertNotIn(h, self.ledger.read_text() if self.ledger.exists() else "")
                self.assertEqual(list(st.glob("dispatch-*")), [])
        self.assertEqual(self.mock.requests(), [])

    def test_o8_a_ledger_renamed_while_locked_is_still_the_one_scanned_and_appended_to(self):
        # GPT on 8a875d0 (F2): after the lock, the scan and the append reopened the ledger by name; a rotation in between
        # put the reservation into the new file, unseen by the scan that admitted it
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_8a8_o8")
        ledger = self.dir / "o8-ledger.txt"
        h_old, h = "a" * 64, "b" * 64
        write_pair(ledger, R(h_old) + "\n", "")
        rotated = self.dir / "o8-ledger.txt.1"
        real_scan = D._ledger_scan

        def scan(path, *a, **k):
            if path == ledger and not rotated.exists():  # inside both locks: rotate, and start a new, empty ledger
                os.rename(ledger, rotated)  # act-block o8/rotate rename
                fd = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)  # act-end o8/rotate
            return real_scan(path, *a, **k)
        with mock.patch.object(D, "_ledger_scan", scan):  # site o8/scan-1 act
            # the locked file still holds h_old: a replay is refused
            self.assertFalse(D._reserve(ledger, h_old, tj(h_old)))
        self.assertTrue(rotated.exists(), "the ledger was rotated inside both locks")  # the act's witness (F5)
        self.assertEqual(reservations(rotated), [h_old])
        self.assertEqual(ledger.read_text(), "")  # nothing went into the file now at the path
        os.unlink(ledger)
        os.rename(rotated, ledger)
        with mock.patch.object(D, "_ledger_scan", scan):  # site o8/scan-2 act
            self.assertTrue(D._reserve(ledger, h, tj(h)))
        self.assertTrue(rotated.exists(), "the ledger was rotated inside both locks")
        self.assertEqual(reservations(rotated), [h_old, h])  # appended to the locked (now renamed) file
        self.assertEqual(ledger.read_text(), "")

    # end of OwnerDecisions46fa979


class GPTReview7da420c(OwnerDecisions46fa979):
    """GPT's reviews of 7da420c (Convos #71: q1, q2), d081534 (Convos #73: q3, q4), 1d5ac28 (Convos #75:
    q5-q7), a723774 (Convos #77: q8, q9), 26570ad (Convos #79: q10-q14;
    q15 pins the owner's decision on its Windows findings) and cf46401 (Convos #84: q10 restated, q16-q19)."""

    def assert_refused_before_reservation(self, out, rc, t, h, st, expect):
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertIn("REFUSED: ", out)
        self.assertIn(expect, out)
        self.assertIn("No request sent; no process started.", out)
        self.assertNotIn("Dispatching", out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn(h, self.ledger.read_text() if self.ledger.exists() else "")
        self.assertEqual(list(st.glob("dispatch-*")), [])

    def test_q1_an_entry_at_the_old_fixed_temporary_name_obstructs_nothing(self):
        # GPT on 7da420c, F1: the watchdog wrote the fixed watchdog-state.json.tmp before it launched, and a directory
        # there failed it after the reservation (a symbolic link there was written through); the preflight then refused
        # both. Since GPT on 1d5ac28 (F1) the watchdog writes a new, exclusively created sibling instead: neither entry
        # is opened, the dispatch sends, and both are left as they were.
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_7da_q1")
        target = self.dir / "q1-elsewhere"
        target.write_text("keep")
        cases = {"a directory at watchdog-state.json.tmp": lambda tmp: tmp.mkdir()}
        if os.name != "nt":
            cases["a symbolic link at watchdog-state.json.tmp"] = lambda tmp: os.symlink(target, tmp)  # no-act: a fixture's entry, prepared before the call
        for n, (label, prepare) in enumerate(cases.items()):
            with self.subTest(label):
                st = self.dir / f"q1-st-{n}"
                st.mkdir()
                tmp = st / "watchdog-state.json.tmp"
                prepare(tmp)
                brief = self.own_brief(f"q1-{n}")
                # a ledger of its own: each send is the task's one job in its pair (dispatch Job identity)
                t, rc, out = self.run_parent(D, self.dispatch_args(brief) + ["--state-dir", str(st), "--ledger",
                                                                             str(self.dir / f"q1-ledger-{n}.txt")])
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 0, out)
                self.assertTrue(tmp.is_symlink() or tmp.is_dir())
                self.assertEqual(target.read_text(), "keep")
        self.assertEqual(len(self.mock.requests()), len(cases))

    def test_q2_a_timeout_outside_float_range_is_a_clean_refusal(self):
        # F2: an int --timeout outside float range raised OverflowError in the timeout predicate (a traceback, after
        # nothing was reserved); the watchdog reads str(timeout) with float(), gets inf, and refuses it
        D = _load(DISPATCH, "grok_dispatch_gpt_7da_q2")
        brief = self.own_brief("q2")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        st = self.dir / "st"
        t, rc, out = self.run_parent(D, self.dispatch_args(brief) + ["--timeout", "1" + "0" * 400])
        self.assert_refused_before_reservation(out, rc, t, h, st, "--timeout must be > 0")
        st.mkdir(exist_ok=True)
        for label, bad in (("10**400", 10 ** 400), ("-10**400", -(10 ** 400)), ("10**5000", 10 ** 5000),
                           ("inf", float("inf")), ("nan", float("nan")), ("True", True)):  # through the function
            with self.subTest(bad=label):  # one label per value: a case is its call site and its label
                why = D.supervisor_problem(st, "general-task", bad)
                self.assertIsNotNone(why)
                self.assertIn("--timeout", why)
        self.assertEqual(self.mock.requests(), [])

    def test_q3_a_timeout_longer_than_the_executor_can_wait_is_refused_before_the_reservation(self):
        # GPT on d081534, F1: q2 accepted 10**300; the supervisor's wait for it could not be represented, after the
        # reservation and the issued authorization. The bound is the executor's (tools/host_execution.TIMEOUT_MAX_S).
        D = _load(DISPATCH, "grok_dispatch_gpt_d08_q3")
        bound = 4294965
        brief = self.own_brief("q3")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        st = self.dir / "st"
        t, rc, out = self.run_parent(D, self.dispatch_args(brief) + ["--timeout", str(bound + 1)])
        self.assert_refused_before_reservation(out, rc, t, h, st, f"--timeout must be at most {bound} seconds")
        st.mkdir(exist_ok=True)
        for label, over in (("bound + 1", bound + 1), ("10**300", 10 ** 300), ("1e300", 1e300)):
            with self.subTest(over=label):
                self.assertIn(f"at most {bound} seconds", D.supervisor_problem(st, "general-task", over))
        for ok in (bound, 30, 1):  # the bound itself and any timeout anyone would use: accepted
            self.assertIsNone(D.supervisor_problem(st, "general-task", ok))
        self.assertEqual(self.mock.requests(), [])

    def test_q4_a_state_directory_the_filesystem_cannot_flush_is_refused_before_the_reservation(self):
        # GPT on d081534, F2: the preflight opened the directory but did not flush it; the watchdog's save_state does,
        # after the reservation
        import errno
        import os
        import stat
        from unittest import mock
        if os.name == "nt":
            self.skipTest("save_state flushes the directory on POSIX only")
        D = _load(DISPATCH, "grok_dispatch_gpt_d08_q4")
        brief = self.own_brief("q4")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        st = self.dir / "st"
        st.mkdir(exist_ok=True)
        real = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode) and os.path.samestat(os.fstat(fd), os.stat(st)):
                raise OSError(errno.EINVAL, "Invalid argument")  # act q4/raise raise
            return real(fd)
        t, rc, out = self.run_parent(D, self.dispatch_args(brief), patches=[mock.patch.object(os, "fsync", fsync)])  # site q4/fsync act
        self.assert_refused_before_reservation(out, rc, t, h, st, "cannot be flushed")
        self.assertEqual(self.mock.requests(), [])

    def test_q5_a_hard_link_at_the_old_temporary_name_is_never_written_through(self):
        # GPT on 1d5ac28, F1 (P1): the watchdog opened the fixed watchdog-state.json.tmp with truncation, so a hard link
        # there to another file had that file overwritten with the supervisor's state
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_1d5_q5")
        st = self.dir / "q5-st"
        st.mkdir()
        other = self.dir / "q5-elsewhere.txt"
        other.write_bytes(b"another file\n")
        try:
            os.link(other, st / "watchdog-state.json.tmp")
        except OSError as e:
            self.skipTest(f"no hard links here ({e})")
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("q5")) + ["--state-dir", str(st)])
        self.assertEqual(rc, 0, out)
        self.assertEqual(other.read_bytes(), b"another file\n")
        self.assertEqual(len(self.mock.requests()), 1)

    def test_q6_a_ledger_and_auth_ledger_that_are_one_file_are_refused_promptly(self):
        # GPT on 1d5ac28, F2: with the auth ledger a hard link to the ledger, the second open (another open file
        # description) waited forever for the flock this process already held through the first
        import os
        import threading
        D = _load(DISPATCH, "grok_dispatch_gpt_1d5_q6")
        ledger = self.dir / "q6-ledger.txt"
        fd = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        try:
            os.link(ledger, ledger.with_name(ledger.name + ".auth"))
        except OSError as e:
            self.skipTest(f"no hard links here ({e})")
        box = {}

        def go():
            try:
                box["r"] = D._reserve(ledger, "a" * 64, tj("a" * 64))
            except OSError as e:
                box["e"] = e
        th = threading.Thread(target=go, daemon=True)
        th.start()
        th.join(10)
        self.assertFalse(th.is_alive(), "the second lock waited on this process's own")
        self.assertIn("is the same file as", str(box.get("e")))
        self.assertEqual(ledger.read_bytes(), b"")
        # end to end, with the run's own ledger
        brief = self.own_brief("q6")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        fd = os.open(self.ledger, os.O_WRONLY | os.O_CREAT, 0o600)  # no-act: the run's own ledger, created empty
        os.close(fd)
        os.link(self.ledger, self.ledger.with_name(self.ledger.name + ".auth"))  # no-act: the run's own ledger pair, linked before the call
        t, rc, out = self.run_parent(D, self.dispatch_args(brief))
        self.assert_refused_before_reservation(out, rc, t, h, self.dir / "st", "is the same file as")
        self.assertEqual(self.ledger.read_bytes(), b"")
        self.assertEqual(self.mock.requests(), [])

    def test_q7_a_fifo_at_the_supervisor_lock_or_state_is_refused_promptly(self):
        # GPT on 1d5ac28, F3: the preflight's lock (the watchdog's _TaskLock) and state read (load_state) opened their
        # paths with blocking opens; a FIFO with no writer at either made the dispatch wait forever
        import os
        if os.name == "nt":
            self.skipTest("FIFOs are POSIX")
        D = _load(DISPATCH, "grok_dispatch_gpt_1d5_q7")
        for name in ("watchdog-state.json.lock", "watchdog-state.json"):
            with self.subTest(name):
                st = self.dir / f"q7-{name}"
                st.mkdir()
                os.mkfifo(st / name)
                brief = self.own_brief(f"q7-{name}")
                h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
                t, rc, out = self.run_parent(D, self.dispatch_args(brief) + ["--state-dir", str(st)])
                self.assert_refused_before_reservation(out, rc, t, h, st, "not a regular file")
        self.assertEqual(self.mock.requests(), [])

    def test_q8_a_ledger_that_is_one_of_the_supervisors_files_is_refused_before_the_reservation(self):
        # GPT on a723774, F2: the ledger and the state directory were accepted independently. A ledger naming the
        # (absent) watchdog-state.json was created there by the reservation, and the watchdog then refused to start on
        # a "state" that held a decision hash: the decision was burned before a predictable refusal.
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_a72_q8")
        cases = {"the state": "watchdog-state.json", "the lock": "watchdog-state.json.lock",
                 "the default report": "watchdog-state.blocked."
                 + __import__("hashlib").sha256(b"watchdog-state.json").hexdigest()[:16] + ".json",
                 "the state, in other case": "WATCHDOG-STATE.JSON",
                 "a supervisor temporary file": ".hs-0123456789abcdef.tmp"}
        for n, (label, name) in enumerate(cases.items()):
            with self.subTest(label):
                st = self.dir / f"q8-st-{n}"
                st.mkdir()
                ledger = st / name
                t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief(f"q8-{n}"))
                                             + ["--state-dir", str(st), "--ledger", str(ledger)])
                self.assertFalse(t.is_alive())
                self.assertEqual(rc, 3, out)
                self.assertIn("REFUSED: ", out)
                self.assertIn("the supervisor's", out)
                self.assertFalse(os.path.lexists(ledger))  # nothing reserved
                self.assertFalse(os.path.lexists(ledger.with_name(ledger.name + ".auth")))  # nothing issued
                self.assertEqual(list(st.glob("dispatch-*")), [])
        # an existing state under another name (a hard link) is the same file
        st = self.dir / "q8-st-link"
        st.mkdir()
        state = st / "watchdog-state.json"
        state.write_text(json.dumps({"task_id": "grok-dispatch-general-task", "attempts": 0, "repairs_used": 0,
                                     "history": []}))
        os.chmod(state, 0o600)
        before = state.read_bytes()
        ledger = self.dir / "q8-linked-ledger.txt"
        try:
            os.link(state, ledger)  # no-act: the fixture's linked ledger, prepared before the call
        except OSError as e:
            self.skipTest(f"no hard links here ({e})")
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("q8-link"))
                                     + ["--state-dir", str(st), "--ledger", str(ledger)])
        self.assertEqual(rc, 3, out)
        self.assertIn("the supervisor's", out)
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(self.mock.requests(), [])
        # control: a ledger of its own in the same directory is used
        st = self.dir / "q8-st-ok"
        st.mkdir()
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("q8-ok"))
                                     + ["--state-dir", str(st), "--ledger", str(st / "ledger.txt")])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_q9_a_link_at_the_supervisor_lock_is_refused_and_never_followed(self):
        # GPT on a723774, F4: the preflight's _TaskLock opened watchdog-state.json.lock with O_CREAT through a link, so
        # a dangling symbolic link there had its target created and the dispatch went on
        import os
        if os.name == "nt":
            self.skipTest("creating a symbolic link needs a privilege on Windows")
        D = _load(DISPATCH, "grok_dispatch_gpt_a72_q9")
        st = self.dir / "q9-st"
        st.mkdir()
        target = self.dir / "q9-made-through-the-link"
        os.symlink(target, st / "watchdog-state.json.lock")
        brief = self.own_brief("q9")
        h = json.loads(self.decision_for(brief).read_text(encoding="utf-8"))["decision-sha256"]
        t, rc, out = self.run_parent(D, self.dispatch_args(brief) + ["--state-dir", str(st)])
        self.assert_refused_before_reservation(out, rc, t, h, st, "link")
        self.assertFalse(os.path.lexists(target))
        self.assertEqual(self.mock.requests(), [])

    def test_q10_a_ledger_pair_binds_reservation_issuance_and_consumption_by_its_generation(self):
        # GPT on 26570ad (1) and cf46401 (1, 3): rotating either ledger file between a reservation and its issuance let
        # a decision be issued twice, or the auth ledger be overbooked. The two files are one pair, bound by a
        # generation: only the two moved aside together start afresh, and nothing reserved under one generation is
        # issued or consumed under another. At most one usable authorization per decision; no admitted dispatch fails
        # for room.
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_cf4_q10")
        brief = self.own_brief("q10")
        decision = self.decision_for(brief)
        dec = json.loads(decision.read_text(encoding="utf-8"))
        b = json.loads(brief.read_text(encoding="utf-8"))
        h, other = dec["decision-sha256"], "e" * 64

        def issue(ledger, n, gen):
            args = SimpleNamespace(real_openrouter=False, base_url=self.mock.url, brief=brief, policy=self.policy,
                                   decision=decision, ledger=ledger, state_dir=self.dir / f"q10-state-{n}")
            return D.issue(args, dec, D.payload_for(b, dec), None, generation=gen).auth

        def issued(n):
            return list((self.dir / f"q10-state-{n}").glob("dispatch-*/auth.json"))

        def aside(*files):
            for f in files:
                os.rename(f, f.with_name(f.name + ".old"))  # act q10/aside rename

        def child(auth):
            return subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(auth)],
                                  capture_output=True, text=True, timeout=60)
        # both files moved aside between a reservation and its issuance: a new pair starts afresh; the old
        # reservation is never issued in it (each part a subTest of its own, so each fails on its own: GPT on 8f6150e,
        # F5)
        with self.subTest("both, before the issuance"):
            L = self.dir / "q10-both.txt"
            g1 = D._reserve(L, h, tj(h))
            aside(L, L.with_name(L.name + ".auth"))
            g2 = D._reserve(L, h, tj(h))
            self.assertTrue(g1 and g2 and g1 != g2)
            with self.assertRaisesRegex(OSError, "changed since decision .* was reserved"):
                issue(L, "both-old", g1)
            self.assertEqual(issued("both-old"), [])
            new = issue(L, "both-new", g2)
            self.assertEqual(child(new).returncode, 0)
            self.assertEqual(len(self.mock.requests()), 1)
        # one file moved aside alone, between a reservation and its issuance: nothing is issued, and no other decision
        # is admitted into the half pair
        for which in ("auth ledger", "ledger"):
            with self.subTest(f"the {which} alone"):
                L = self.dir / f"q10-{which.replace(' ', '-')}.txt"
                A = L.with_name(L.name + ".auth")
                g = D._reserve(L, h, tj(h))
                aside(A if which == "auth ledger" else L)
                with self.assertRaisesRegex(OSError, "not a complete pair"):
                    issue(L, f"alone-{which}", g)
                with self.assertRaisesRegex(OSError, "not a complete pair"):
                    D._reserve(L, other, tj(other))
                self.assertEqual(issued(f"alone-{which}"), [])
        # a file moved aside after the issuance, before the child consumes: the child sends nothing
        for which in ("auth ledger", "both"):
            with self.subTest(f"after issuance: {which}"):
                L = self.dir / f"q10-late-{which.replace(' ', '-')}.txt"
                A = L.with_name(L.name + ".auth")
                auth = issue(L, f"late-{which}", D._reserve(L, h, tj(h)))
                aside(*((A,) if which == "auth ledger" else (L, A)))
                if which == "both":
                    D._reserve(L, other, tj(other))  # a new pair at the old names
                before = len(self.mock.requests())
                p = child(auth)
                self.assertEqual(p.returncode, 3, p.stderr)
                self.assertIn("nothing sent", p.stderr)
                self.assertEqual(len(self.mock.requests()), before)
        # the one-dispatch capacity bound, with distinct decisions: the second is refused, also into a half pair;
        # the admitted one issues and is consumed within the bound
        with self.subTest("the capacity bound"):
            L = self.dir / "q10-full.txt"
            A = L.with_name(L.name + ".auth")
            with mock.patch.object(D, "LEDGER_MAX_BYTES", len(GEN_LINE) + 170 + 42
                                   + D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES):  # site q10/bound act
                g = D._reserve(L, h, tj(h))
                with self.assertRaisesRegex(OSError, "is full for new dispatches"):
                    D._reserve(L, other, tj(other))
                aside(L)
                with self.assertRaisesRegex(OSError, "not a complete pair"):
                    D._reserve(L, other, tj(other))
                self.assertFalse(os.path.lexists(L))  # the refusal creates nothing (GPT on bd4bff0, F8)
                self.assertTrue(os.path.lexists(L.with_name(L.name + ".old")))  # moved aside, to be put back
                os.rename(L.with_name(L.name + ".old"), L)
                auth = issue(L, "full", g)
                doc = json.loads(auth.read_bytes())
                self.assertIsNone(D._consume(L, g, doc["nonce"], h, D._sha(auth.read_bytes())))
            self.assertEqual(A.stat().st_size, len(GEN_LINE) + 170 + 42)  # within the bound, its outcome's room kept

    def test_q11b_both_roles_lock_the_two_files_in_the_same_order(self):
        # GPT on 62999b9, F3: the lock order itself, without threads or a deadlock to wait for. The same two files
        # locked as (ledger, auth ledger) and with the roles reversed: every exclusive lock, by the file it is on, in
        # the order taken; both sequences are the files by (device, inode).
        import fcntl
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_629_q11b")
        x = self.dir / "q11b-x.txt"
        for f in (x, x.with_name(x.name + ".auth")):
            os.close(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        y = self.dir / "q11b-y.txt"
        try:
            os.link(x.with_name(x.name + ".auth"), y)
            os.link(x, y.with_name(y.name + ".auth"))
        except OSError as e:
            self.skipTest(f"no hard links here ({e})")
        pair = sorted((os.stat(f).st_dev, os.stat(f).st_ino) for f in (x, y))
        self.assertEqual(len(set(pair)), 2)
        order, seen, real = [], {}, fcntl.flock

        def flock(fd, op):
            if op == fcntl.LOCK_EX:
                st = os.fstat(fd)
                order.append((st.st_dev, st.st_ino))
            return real(fd, op)
        with mock.patch.object(fcntl, "flock", flock):  # site q11b/flock instrument
            for name, ledger in (("x", x), ("y", y)):
                order.clear()
                with D._flocked(ledger, ledger.with_name(ledger.name + ".auth")):
                    pass
                seen[name] = list(order)
        self.assertEqual(seen, {"x": pair, "y": pair})

    def test_q11_two_ledger_pairs_with_their_roles_reversed_do_not_deadlock(self):
        # GPT on 26570ad, 3: two configurations can name the same two files with the ledger and auth ledger roles
        # reversed (hard links). Each reservation took its own ledger first and waited forever for the other's.
        import fcntl
        import os
        import threading
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_265_q11")
        x = self.dir / "q11-x.txt"
        for f in (x, x.with_name(x.name + ".auth")):
            os.close(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        y = self.dir / "q11-y.txt"
        try:
            os.link(x.with_name(x.name + ".auth"), y)  # y's ledger is x's auth ledger
            os.link(x, y.with_name(y.name + ".auth"))  # and y's auth ledger is x's ledger
        except OSError as e:
            self.skipTest(f"no hard links here ({e})")
        # GPT on 8f6150e, F4: x takes its first lock and holds it until y has tried to take its own first lock (y
        # starts only once x holds, and releases x as it tries); with the common (device, inode) order that is the
        # same file, so y's lock is granted only after x let go. The events record that order
        # GPT on 62999b9, F3: the events alone do not show that both took the same first lock (x could finish before
        # y reached the kernel), so each worker's first lock is recorded by the file it is on, before the call
        pause, events, lock, firsts = Pause(10), [], threading.Lock(), {}
        tried = threading.Event()
        real = fcntl.flock
        mine = threading.local()
        pair = sorted((os.stat(f).st_dev, os.stat(f).st_ino) for f in (x, y))  # (device, inode): the lock order

        def flock(fd, op):
            me = threading.current_thread().name
            first = op == fcntl.LOCK_EX and not getattr(mine, "first", False)
            if first:
                mine.first = True  # site q11/first owned
                st = os.fstat(fd)
                with lock:
                    firsts[me] = (st.st_dev, st.st_ino)
                if me == "y":
                    tried.set()  # no-act: records that y has tried
                    with lock:
                        events.append(("y", "tries its first lock"))
                    pause.release()  # no-act: the handshake: y has tried
            real(fd, op)
            if first:
                with lock:
                    events.append((me, "holds its first lock"))
                if me == "x":
                    pause.hold()  # act q11/hold pause
                    with lock:
                        events.append(("x", "goes on"))
        box = {}

        def run(name, ledger, h):
            try:
                box[name] = D._reserve(ledger, h, tj(h))
            except OSError as e:
                box[name] = e
        with mock.patch.object(fcntl, "flock", flock):  # site q11/flock act
            threads = [threading.Thread(target=run, args=("x", x, "a" * 64), name="x", daemon=True),
                       threading.Thread(target=run, args=("y", y, "b" * 64), name="y", daemon=True)]
            threads[0].start()
            self.assertTrue(pause.entered())  # x holds its first lock
            threads[1].start()
            self.assertTrue(tried.wait(10))
            # both first locks are on the lower (device, inode) of the two files, whichever role names it
            self.assertEqual(firsts, {"x": pair[0], "y": pair[0]})
            for th in threads:
                th.join(15)
        self.assertFalse(any(th.is_alive() for th in threads), "two reservations deadlocked")
        self.assertEqual(pause.waits, [(False, True)])
        self.assertEqual(events[:3], [("x", "holds its first lock"), ("y", "tries its first lock"), ("x", "goes on")])
        self.assertLess(events.index(("x", "goes on")), events.index(("y", "holds its first lock")))
        # the pairs are inconsistent: whichever reserves first wins; the other finds a foreign auth record
        self.assertEqual(sorted(type(v).__name__ for v in box.values()), ["OSError", "str"])

    def test_q12_ledger_records_must_be_well_formed_and_unique(self):
        # GPT on 26570ad, 7: a ledger line "<issued hash> <extra>" satisfied the match for that issuance, and a
        # reservation recorded twice (or a line that is no hash) was counted as more debt; the dispatcher writes one
        # hash per line and reserves each once
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_265_q12")
        h1 = "1" * 64
        auth_text = f"issued {'a' * 32} {h1} {'b' * 64}\n"
        cases = {"an issued decision with an extra field": f"{R(h1)} extra\n",
                 "a reservation recorded twice": f"{R(h1)}\n{R(h1)}\n",
                 "a line that is not a decision hash": f"{R(h1)}\nnot-a-hash\n",
                 "an upper-case hash": f"{R(h1)}\n{'C' * 64} {tj('c' * 64)}\n",
                 "a reservation without its task id": f"{h1}\n",
                 "a task id that is not one": f"{h1} -leading-dash\n"}
        for n, (label, primary) in enumerate(cases.items()):
            with self.subTest(label):
                ledger = self.dir / f"q12-{n}.txt"
                auth = write_pair(ledger, primary, auth_text)
                before = (ledger.read_bytes(), auth.read_bytes())
                with self.assertRaisesRegex(OSError, "has a record this dispatcher did not write"):
                    D._reserve(ledger, "2" * 64, tj("2" * 64))
                self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)
        ok = self.dir / "q12-ok.txt"  # control: the well-formed pair is used
        write_pair(ok, f"{R(h1)}\n", auth_text)
        self.assertTrue(D._reserve(ok, "2" * 64, tj("2" * 64)))

    def test_q13_a_consuming_childs_refusal_is_recorded_even_when_its_stderr_fails(self):
        # GPT on 26570ad, 8: the child printed its refusal before recording it; a stderr that raised on that write left
        # a consumed authorization with neither a send nor a refusal record
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_265_q13")
        priv = self.dir / f"dispatch-{'f' * 32}"
        os.mkdir(priv, 0o700)
        os.chmod(priv, 0o700)

        class Broken:  # the refusal's print fails at its write; it never flushes, so 680fb49's flush fault never acted
            def write(self, s):
                raise OSError(5, "Input/output error")  # act q13/stderr-write-raise raise

            def flush(self):
                pass
        failures = []  # each failure observed where it left the stream (GPT on 680fb49)
        Broken.write = observed(failures, "stderr.write", Broken.write)  # site q13/broken-write owned
        consumed = SimpleNamespace(ledger=self.dir / "q13-absent" / "ledger.txt", generation="0" * 32, nonce="f" * 32,
                                   decision="0" * 64, auth_sha="0" * 64)  # the consumed identity (GPT on e7a606e, F1)
        # #187's child_verify also returns the price planned with the body
        refused = (None, None, None, None, None, "authorization expired", consumed)
        with mock.patch.object(D, "child_verify", lambda p: refused), mock.patch.object(sys, "stderr", Broken()):  # site q13/verify act; site q13/stderr act
            try:
                rc = D.send_child(["--send-child", str(priv / "auth.json")])
            except OSError:
                rc = None
        self.assertEqual(failures, [("stderr.write", 1, 5)])  # the stream did fail, once
        self.assertTrue((priv / D.REFUSAL_FILE).exists(), "no refusal note")
        self.assertEqual(json.loads((priv / D.REFUSAL_FILE).read_text())["refused-in-child"], "authorization expired")
        self.assertEqual(rc, D.REFUSED)

    def test_q14_a_ledger_only_resembling_a_supervisor_temporary_name_is_used(self):
        # GPT on 26570ad, 9: any ".hs-...tmp" name in the state directory was refused; the supervisor's own are exactly
        # ".hs-" + 16 hex + ".tmp"
        D = _load(DISPATCH, "grok_dispatch_gpt_265_q14")
        st = self.dir / "q14-st"
        st.mkdir()
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("q14"))
                                     + ["--state-dir", str(st), "--ledger", str(st / ".hs-ledger.tmp")])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_q15_without_fcntl_the_dispatch_refuses_before_the_supervisor_runs(self):
        # owner decision on GPT's Windows findings (26570ad, 2 and 5): documented as known limits of the supervisor on
        # Windows, because this host is not exposed there. Pinned here: with no fcntl for this module (as on Windows;
        # the supervisor's own lock still works), the dispatch refuses at its ledger lock, before the supervisor runs,
        # and writes no state, no report and no reservation.
        import builtins
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_265_q15")
        real_import = builtins.__import__

        def no_fcntl_here(name, globals_=None, locals_=None, fromlist=(), level=0):  # the import machinery
            if name == "fcntl" and (globals_ or {}).get("__name__") == D.__name__:  # passes these positionally
                raise ImportError("No module named 'fcntl'")  # act q15/raise raise
            return real_import(name, globals_, locals_, fromlist, level)
        st = self.dir / "q15-st"
        t, rc, out = self.run_parent(D, self.dispatch_args(self.own_brief("q15")) + ["--state-dir", str(st)],
                                     patches=[mock.patch.object(builtins, "__import__", no_fcntl_here)])  # site q15/import act
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertIn("cross-process locking (fcntl.flock) is unavailable", out)
        self.assertIn("No request sent; no process started.", out)
        self.assertFalse((st / "watchdog-state.json").exists())
        self.assertEqual(sorted(p.name for p in st.iterdir()), ["watchdog-state.json.lock"])  # the preflight's lock only
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.mock.requests(), [])

    def test_q16b_a_new_ledger_directory_is_published_in_its_parent(self):
        # GPT on bd4bff0, F3: with --state-dir run/new --ledger run/new/ledger.txt the dispatcher creates new; only the
        # ledger's own directory was flushed, never the name new in run, so a lost machine could lose the path to both
        # replay files and a later start create an empty pair. Directory flushes are tracked by identity
        import os
        import stat
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_bd4_q16b")
        real = os.fsync
        flushed = []

        def fsync(fd):
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                flushed.append((st.st_dev, st.st_ino))
            return real(fd)

        def ident(p):
            st = os.stat(p)
            return (st.st_dev, st.st_ino)
        run = self.dir / "q16b-run"
        run.mkdir()
        new = run / "new" / "deeper"  # as the dispatcher's mkdir(parents=True) creates it
        new.mkdir(parents=True)
        ledger = new / "ledger.txt"
        with mock.patch.object(os, "fsync", fsync):  # site q16b/fsync-record-1 instrument
            self.assertTrue(D._reserve(ledger, "a" * 64, tj("a" * 64)))
        for d in (new, run / "new", run):  # each name on the way published in its parent
            self.assertIn(ident(d), flushed, d)
        # an ancestor's flush fails before the reservation: refused, nothing reserved; the retry flushes it again
        ledger2 = run / "new" / "other" / "ledger.txt"
        ledger2.parent.mkdir()

        def no_run_flush(fd):
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) == ident(run):  # no-act: selects the run directory; the raise below is the act
                raise OSError(5, "Input/output error")  # act q16b/raise raise
            return real(fd)
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                with mock.patch.object(os, "fsync", no_run_flush):  # site q16b/fsync-fails act
                    with self.assertRaisesRegex(OSError, "Input/output error"):
                        D._reserve(ledger2, "b" * 64, tj("b" * 64))
                self.assertEqual(reservations(ledger2), [])
        flushed.clear()
        with mock.patch.object(os, "fsync", fsync):  # site q16b/fsync-record-2 instrument
            self.assertTrue(D._reserve(ledger2, "b" * 64, tj("b" * 64)))
        for d in (ledger2.parent, run / "new", run):
            self.assertIn(ident(d), flushed, d)
        self.assertEqual(reservations(ledger2), ["b" * 64])
        flushed.clear()
        with mock.patch.object(os, "fsync", fsync):  # a pair with a reservation: no new names to publish  # site q16b/fsync-record-3 instrument
            self.assertTrue(D._reserve(ledger2, "c" * 64, tj("c" * 64)))
        self.assertEqual(flushed, [])

    def test_q16_a_new_ledger_pair_is_published_with_its_directory_flushed(self):
        # GPT on cf46401, 4: a new ledger's contents were flushed but never its name in the directory; on a filesystem
        # that needs a directory flush for a durable creation, a lost machine could lose the replay records' names
        import os
        import stat
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_cf4_q16")
        events = []
        real = os.fsync

        def fsync(fd):
            events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            return real(fd)
        sub = self.dir / "q16-ledgers"
        sub.mkdir()
        ledger = sub / "ledger.txt"
        with mock.patch.object(os, "fsync", fsync):  # site q16/fsync-record-1 instrument
            self.assertTrue(D._reserve(ledger, "a" * 64, tj("a" * 64)))
        def squeezed(ev):  # the directory flushes run together: the ledger's and those on the way to it (q16b)
            return [e for i, e in enumerate(ev) if not (e == "dir" and i and ev[i - 1] == "dir")]
        # both generation records, then the directories, then the reservation itself
        self.assertEqual(squeezed(events), ["file", "file", "dir", "file"])
        events.clear()
        with mock.patch.object(os, "fsync", fsync):  # site q16/fsync-record-2 instrument
            self.assertTrue(D._reserve(ledger, "b" * 64, tj("b" * 64)))
        self.assertEqual(events, ["file"])  # an existing pair: no new names to publish

        # GPT on c5e4566, F2: after a failed directory flush the generation records were already there, so a retry
        # took the pair as published and reserved without ever flushing the directory
        def no_dir_flush(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                events.append("dir failed")
                raise OSError(5, "Input/output error")  # act q16/dir-flush-raise raise
            events.append("file")
            return real(fd)
        unflushed = sub / "q16-unflushed.txt"
        for attempt in range(3):  # a directory that never flushes: every attempt refuses, nothing is reserved
            with self.subTest(attempt=attempt):
                events.clear()
                with mock.patch.object(os, "fsync", no_dir_flush):  # site q16/fsync-fails act
                    with self.assertRaisesRegex(OSError, "Input/output error"):
                        D._reserve(unflushed, "c" * 64, tj("c" * 64))
                self.assertEqual(events, ["file", "file", "dir failed"])  # both records, then the directory again
                self.assertEqual(reservations(unflushed), [])
        events.clear()
        with mock.patch.object(os, "fsync", fsync):  # the directory flushes again: the first reservation goes in  # site q16/fsync-record-3 instrument
            self.assertTrue(D._reserve(unflushed, "c" * 64, tj("c" * 64)))
        self.assertEqual(squeezed(events), ["file", "file", "dir", "file"])
        self.assertEqual(reservations(unflushed), ["c" * 64])

        # a start interrupted between the two generation records leaves a half pair, which stays refused; neither file
        # holds a record, and hosts/grok/README.md says how to recover (both removed, nothing lost)
        half = sub / "q16-half.txt"
        real_append = D._append_line

        def append(path, line, fd):
            if path == half:
                raise OSError(28, "No space left on device")  # act q16/append-raise raise
            return real_append(path, line, fd)
        with mock.patch.object(D, "_append_line", append):  # site q16/append act
            with self.assertRaisesRegex(OSError, "No space left"):
                D._reserve(half, "d" * 64, tj("d" * 64))
        half_auth = half.with_name(half.name + ".auth")
        self.assertEqual(half.read_bytes(), b"")
        self.assertRegex(half_auth.read_text(), r"\Ageneration [0-9a-f]{32}\n\Z")
        for attempt in range(2):
            with self.assertRaisesRegex(OSError, "not a complete pair.*interrupted start.*hosts/grok/README.md"):
                D._reserve(half, "d" * 64, tj("d" * 64))
        self.assertEqual(half.read_bytes(), b"")
        readme = (GROK / "README.md").read_text(encoding="utf-8")
        self.assertIn("interrupted start", readme)
        half.unlink()  # the README's recovery
        half_auth.unlink()
        self.assertTrue(D._reserve(half, "d" * 64, tj("d" * 64)))
        self.assertEqual(reservations(half), ["d" * 64])

    def test_q17_a_recorded_consumption_survives_a_failing_lock_release(self):
        # GPT on cf46401, 5: with the consumed line written and flushed, an error releasing the lock made _consume raise
        # before the child knew it had consumed; it refused without its record, and the parent knew only "rc=3"
        import fcntl
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_cf4_q17")
        brief = self.own_brief("q17")
        decision = self.decision_for(brief)
        dec = json.loads(decision.read_text(encoding="utf-8"))
        b = json.loads(brief.read_text(encoding="utf-8"))
        args = SimpleNamespace(real_openrouter=False, base_url=self.mock.url, brief=brief, policy=self.policy,
                               decision=decision, ledger=self.ledger, state_dir=self.dir / "q17-state")
        gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
        auth = D.issue(args, dec, D.payload_for(b, dec), None, generation=gen).auth
        real = fcntl.flock

        def flock(fd, op):
            if op == fcntl.LOCK_UN and "consumed " in self.ledger.with_name(self.ledger.name + ".auth").read_text():
                raise OSError(5, "Input/output error")  # act q17/unlock-raise raise
            return real(fd, op)
        with mock.patch.object(fcntl, "flock", flock):  # site q17/flock act
            try:
                rc = D.send_child(["--send-child", str(auth)])
            except OSError:
                rc = None
        self.assertEqual(rc, D.REFUSED)
        why = json.loads((auth.parent / D.REFUSAL_FILE).read_text())["refused-in-child"]
        self.assertIn("consumption was recorded", why)
        self.assertEqual(self.mock.requests(), [])

    def test_q18_a_failing_close_does_not_leave_the_other_ledger_open(self):
        # GPT on cf46401, 7: a close that released the first ledger descriptor, then reported EIO, left the second open
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_cf4_q18")
        ledger = self.dir / "q18-ledger.txt"
        write_pair(ledger, R("1" * 64) + "\n", "")  # a reservation already in: no directory flush, so two closes only
        closed, failed = [], []
        real = os.close

        def close(fd):
            real(fd)  # released, then reported as failed (as GPT's check did)
            closed.append(fd)
            if not failed:
                failed.append(fd)
                raise OSError(5, "Input/output error")  # act q18/close-raise raise
        with mock.patch.object(os, "close", close):  # site q18/close act
            with self.assertRaisesRegex(OSError, "Input/output error"):
                D._reserve(ledger, "a" * 64, tj("a" * 64))
        self.assertEqual(len(closed), 2)  # both descriptors closed, and the failed one never again

    def test_q19_ledger_lines_are_exactly_the_records_written(self):
        # GPT on cf46401, 8: the scanner skipped blank lines before the strict validators saw them, so an extra blank
        # line was admitted; the dispatcher writes one record per line, exactly, and never a blank one
        import os
        D = _load(DISPATCH, "grok_dispatch_gpt_cf4_q19")
        h1 = "1" * 64
        auth_ok = f"issued {'a' * 32} {h1} {'b' * 64}\n"
        cases = {  # label: (ledger after its generation record, auth ledger after its generation record, file refused)
            "a blank line in the ledger": (f"{R(h1)}\n\n", auth_ok, "ledger"),
            "a blank line in the auth ledger": (f"{R(h1)}\n", "\n" + auth_ok, "auth"),
            "a line of spaces": (f"{R(h1)}\n   \n", auth_ok, "ledger"),
            "a carriage return": (f"{R(h1)}\r\n", auth_ok, "ledger"),
            "two spaces inside a record": (f"{R(h1)}\n", auth_ok.replace(" ", "  ", 1), "auth"),
            "two spaces inside a reservation": (f"{R(h1).replace(' ', '  ')}\n", auth_ok, "ledger"),
            "a leading space": (f" {R(h1)}\n", auth_ok, "ledger"),
        }
        for n, (label, (primary, auth_text, which)) in enumerate(cases.items()):
            with self.subTest(label):
                ledger = self.dir / f"q19-{n}.txt"
                auth = write_pair(ledger, primary, auth_text)
                before = (ledger.read_bytes(), auth.read_bytes())
                name = (ledger if which == "ledger" else auth).name
                with self.assertRaisesRegex(OSError, f"ledger {name} has a line this dispatcher did not write"):
                    D._reserve(ledger, "2" * 64, tj("2" * 64))
                self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)
        ok = self.dir / "q19-ok.txt"  # control: the same records, exactly as written, are used
        write_pair(ok, f"{R(h1)}\n", auth_ok)
        self.assertTrue(D._reserve(ok, "2" * 64, tj("2" * 64)))

    def test_q20_the_state_dir_probe_is_removed_whatever_its_close_raises(self):
        # GPT on c5e4566, F6: a delayed EIO from closing the dispatcher's write probe skipped its removal (the
        # preflight refused and left .dispatch-write-check-* behind); an interruption there must not skip it either
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_c55_q20")
        failures = (("EIO", OSError(5, "Input/output error")), ("interrupt", KeyboardInterrupt()))
        for n, (label, exc) in enumerate(failures):
            with self.subTest(label):
                sd = self.dir / f"q20-state-{n}"
                sd.mkdir()
                real_open, real_close, probes = os.open, os.close, {}

                def opener(path, flags, mode=0o777, *a, **k):
                    fd = real_open(path, flags, mode, *a, **k)
                    if Path(path).name.startswith(".dispatch-write-check-"):
                        probes[fd] = path
                    return fd

                def close(fd):
                    real_close(fd)  # released, then reported as failed
                    if probes.pop(fd, None) is not None:
                        raise exc  # act q20/close-raise raise
                with mock.patch.object(os, "open", opener), mock.patch.object(os, "close", close):  # site q20/open instrument; site q20/close act
                    if isinstance(exc, OSError):
                        problem = D.supervisor_problem(sd, "general-task", 30)
                        self.assertIsInstance(problem, str)
                        self.assertIn("Input/output error", problem)
                    else:
                        with self.assertRaises(KeyboardInterrupt):
                            D.supervisor_problem(sd, "general-task", 30)
                self.assertEqual(sorted(p.name for p in sd.iterdir()), [])  # the probe is gone, nothing else made
        self.assertIsNone(D.supervisor_problem(self.dir / "q20-control", "general-task", 30))

    def test_q21_the_preflight_refuses_a_state_named_like_a_default_report(self):
        # GPT on c5e4566, F4: the preflight applies the watchdog's own predicate to the state it will use (the
        # dispatcher's state name is fixed and never reserved; another name is substituted to show the check runs)
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_c55_q21")
        sd = self.dir / "q21-state"
        with mock.patch.object(D, "WATCHDOG_STATE", "work.blocked.c35b8a9e4d122e8c.json"):  # site q21/state-name act
            problem = D.supervisor_problem(sd, "general-task", 30)
        self.assertIsInstance(problem, str)
        self.assertIn("named like a default escalation report", problem)
        self.assertFalse(sd.exists())  # refused before the state dir is made
        self.assertIsNone(D.supervisor_problem(sd, "general-task", 30))

    def test_q22_the_preflight_refuses_a_state_dir_too_short_for_a_default_report(self):
        # GPT on c5e4566, F5: the watchdog refuses a directory whose name limit cannot hold a default report; the
        # preflight refuses it before anything is reserved, and accepts the smallest limit the watchdog accepts
        import os
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_gpt_c55_q22")
        sd = self.dir / "q22-state"
        with mock.patch.object(os, "pathconf", lambda p, n: 33, create=True):  # site q22/limit-33 act
            problem = D.supervisor_problem(sd, "general-task", 30)
        self.assertIsInstance(problem, str)
        self.assertIn("too short for its default escalation report", problem)
        self.assertFalse(sd.exists())
        with mock.patch.object(os, "pathconf", lambda p, n: 34, create=True):  # site q22/limit-34 act
            self.assertEqual(os.pathconf(self.dir, "PC_NAME_MAX"), 34)  # the limit in force (GPT on 8f6150e, F2)
            self.assertIsNone(D.supervisor_problem(sd, "general-task", 30))

    # Job identity (owner decision 2026-12-08, after the double-send check of c5e4566): the task id is the job; a job
    # whose earlier dispatch may have sent is not dispatched again, by a retry or a repair. Counts come from the
    # loopback server's own log: an exit code cannot show whether a request arrived.

    def drop_server(self, drop_task: str = "general-task"):
        """(url, posts): a loopback server that logs every POST's metadata to its own file; for drop_task it closes the
        connection without a status line (the request arrived, its response is lost), for other tasks it answers as
        the mock does."""
        import http.server
        import threading
        log = self.dir / f"server-{len(list(self.dir.glob('server-*')))}.jsonl"

        class Handler(Emitting, http.server.BaseHTTPRequestHandler):  # site drop_server/server owned
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))  # no-act: the request
                self.server.record_request(self.exchange, body["metadata"])  # no-act: the test's own log
                self.declared = "drop" if body["metadata"]["task-id"] == drop_task else "mock"  # no-act: the scenario declared for this request
                if self.declared == "drop":
                    self.close_connection = True  # act-block drop-server/drop shape
                    return  # act-end drop-server/drop
                data = json.dumps({"model": body.get("model"), "mock": True, "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": "MOCK reply"}}]}).encode()
                self.send_response(200)  # no-act: the valid reply of a fault-free run
                self.send_header("Content-Type", "application/json")  # no-act: the valid reply
                self.send_header("Content-Length", str(len(data)))  # no-act: the valid reply
                self.end_headers()  # no-act: the valid reply
                self.wfile.write(data)  # no-act: the valid reply

            def log_message(self, *a):
                pass
        srv = EmittingServer(("127.0.0.1", 0), Handler, log)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}", ServerLog(srv)

    def edited_policy(self, name: str, base: Path | None = None) -> Path:
        """A copy of the policy with its description edited: route, profile and task id stay, the decision hash moves."""
        pol = json.loads((base or self.policy).read_text(encoding="utf-8"))
        pol["description"] += f" ({name})"
        return self.write(f"{name}.json", pol)

    def test_q23_one_job_is_sent_at_most_once_across_a_lost_response_a_retry_and_a_repair(self):
        # the owner's matrix, lost-response row: A's request is logged and its reply dropped (1); the identical decision
        # retried (1); the repair after editing only the policy's description (1); A retried, and its repair tried,
        # from a fresh watchdog directory (1); an unrelated B (2). A's watchdog is terminal at the first step
        url, posts = self.drop_server()
        brief = self.fix / "brief-general.json"
        first = self.dir / "q23-first.decision.json"
        first.write_bytes(self.decision_for(brief).read_bytes())
        counts, outs = [], []

        def step(p):
            counts.append(len(posts()))
            outs.append(p)
        p, st = self.dispatch(brief, first, url=url, state="q23-state")  # the request arrives, its response is lost
        step(p)
        state = json.loads((st / "watchdog-state.json").read_text())
        p, _ = self.dispatch(brief, first, url=url, state="q23-state")  # the retry
        step(p)
        policy2 = self.edited_policy("q23-policy")  # the repair: the same job under an edited policy
        second = self.decision_for(brief, policy2)
        d1, d2 = json.loads(first.read_text()), json.loads(second.read_text())
        self.assertNotEqual(d1["decision-sha256"], d2["decision-sha256"])  # a new hash: the test is not vacuous
        same = ("route", "profile", "task-id")
        self.assertEqual([d1[k] for k in same], [d2[k] for k in same])
        p, _ = self.dispatch(brief, second, policy=policy2, url=url, state="q23-state")
        step(p)
        p, _ = self.dispatch(brief, first, url=url, state="q23-fresh-a")  # A again, from a fresh watchdog directory
        step(p)
        p, _ = self.dispatch(brief, second, policy=policy2, url=url, state="q23-fresh-b")  # and its repair
        step(p)
        b3 = self.fix / "brief-read-only.json"  # B: an unrelated job, its own state dir, the same ledger
        p, _ = self.dispatch(b3, self.decision_for(b3), url=url, state="q23-new-job")
        step(p)
        reuse = self.own_brief("q23-another-job")  # another job under A's task id
        p, _ = self.dispatch(reuse, self.decision_for(reuse), url=url, state="q23-reuse")
        step(p)
        self.assertEqual(counts, [1, 1, 1, 1, 1, 2, 2], [o.stdout for o in outs])
        lost, retry, repair, fresh_a, fresh_repair, new_job, reused = outs
        self.assertEqual(reused.returncode, 3, reused.stdout)
        self.assertIn("task general-task has an unresolved dispatch", reused.stdout)  # A is still unresolved
        self.assertFalse(state["repair_pending"])  # terminal at the first step: no retry grant
        self.assertEqual(state["repairs_used"], 0)
        self.assertIn("outcome unknown", state["terminal_reason"])
        self.assertNotIn("caller may retry", lost.stderr)
        self.assertNotEqual(lost.returncode, 0)
        self.assertIn("the outcome is unknown", lost.stdout)  # never reported as not delivered
        self.assertIn("may have reached the endpoint", lost.stdout)
        self.assertNotIn("No request sent", lost.stdout)
        for p in (retry, fresh_a):
            self.assertEqual(p.returncode, 3, p.stdout)
            self.assertIn("was already used (replay refused)", p.stdout)
        self.assertEqual(repair.returncode, 3, repair.stdout)  # the watchdog's state is terminal
        self.assertIn("REFUSED: ", repair.stdout)
        self.assertEqual(fresh_repair.returncode, 3, fresh_repair.stdout)  # a fresh state dir: the ledger refuses
        self.assertIn("REFUSED: OSError: outcome unknown — job blocked: task general-task has an unresolved dispatch",
                      fresh_repair.stdout)
        self.assertIn("its request may have been sent (the outcome is unknown)", fresh_repair.stdout)
        self.assertNotIn(d2["decision-sha256"], self.ledger.read_text())  # refused before any reservation
        self.assertEqual(new_job.returncode, 0, new_job.stdout + new_job.stderr)
        self.assertEqual([(x["task-id"], x["holdshort-decision-sha256"]) for x in posts()],
                         [("general-task", d1["decision-sha256"]),
                          ("read-only-task", json.loads((self.dir / "brief-read-only.decision.json").read_text())[
                              "decision-sha256"])])

    def test_q24_a_refusal_before_the_send_closes_its_handoff_and_the_repair_sends_once(self):
        import subprocess
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_c55_q24")
        brief = self.fix / "brief-general.json"
        policy = self.edited_policy("q24-policy")  # a copy of its own, edited again during the first attempt
        first = self.dir / "q24-first.decision.json"
        first.write_bytes(self.decision_for(brief, policy).read_bytes())
        st = self.dir / "q24-state"
        real = D._load

        def load(name, f):
            m = real(name, f)
            if f == "route.py":
                sup = m.supervise

                def supervise(*a, **k):  # the policy changes after the parent verified it: the child must refuse
                    doc = json.loads(policy.read_text())
                    doc["description"] += " (edited during the first attempt)"
                    policy.write_text(json.dumps(doc, indent=2))  # act q24/policy-write write
                    return sup(*a, **k)
                m.supervise = supervise  # site q24/supervise act
            return m
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", self.mock.url,
                "--ledger", str(self.ledger), "--state-dir", str(st)]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site q24/load act
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertIn("REFUSED in the sending child, immediately before the send: brief or policy changed", out)
        (auth,) = st.glob("dispatch-*/auth.json")
        nonce = json.loads(auth.read_text())["nonce"]
        auth_ledger = self.ledger.with_name(self.ledger.name + ".auth")
        # closed for good by the refusing child, after its consumption: the outcome that releases the task id
        self.assertRegex(auth_ledger.read_text(),
                         f"consumed {nonce}\noutcome {nonce} [0-9a-f]{{64}} general-task closed - - - - -\n")
        self.assertEqual(self.mock.requests(), [])
        second = self.decision_for(brief, policy)  # the repair, under the policy as it now is
        self.assertNotEqual(json.loads(second.read_text())["decision-sha256"],
                            json.loads(first.read_text())["decision-sha256"])
        p, _ = self.dispatch(brief, second, policy=policy, state="q24-state")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.mock.requests()), 1)
        again = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(auth)], capture_output=True,
                               text=True, timeout=60)  # the original handoff, after the repair was authorized
        self.assertEqual(again.returncode, 3, again.stderr)
        self.assertIn("nothing sent", again.stderr)
        self.assertEqual(len(self.mock.requests()), 1)
        self.assertEqual(self.mock.requests()[0]["body"]["metadata"]["holdshort-decision-sha256"],
                         json.loads(second.read_text())["decision-sha256"])

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q25_a_child_killed_after_its_consumption_leaves_the_job_blocked(self):
        # a child killed after it recorded the consumption, before any outcome: whether it sent is unknown, so no one
        # closes the handoff and the task stays unresolved: no repair; a child killed before its consumption used
        # nothing: the parent records the handoff closed for good, which resolves the dispatch, and the repair (a
        # fresh decision) sends once (owner decision 2026-12-08: a durable pre-request closure releases the task)
        import subprocess
        from unittest import mock
        script = self.dir / "killed-child.py"
        script.write_text(f"""import importlib.util, os, signal, sys  # no-act: writes the scripted child
spec = importlib.util.spec_from_file_location("killed_child", {str(DISPATCH)!r})
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
when = sys.argv.pop(1)
real = d._consume
def consume(*a, **k):
    if when == "before":
        os.kill(os.getpid(), signal.SIGKILL)  # act q25/kill-before kill
    r = real(*a, **k)
    os.kill(os.getpid(), signal.SIGKILL)  # act q25/kill-after kill
d._consume = consume  # site q25/consume act
sys.exit(d.main(sys.argv[1:]))
""")
        brief = self.fix / "brief-general.json"
        for when, sends in (("after", 0), ("before", 1)):
            with self.subTest(killed=when):
                self.ledger = self.dir / f"q25-{when}-ledger.txt"
                D = _load(DISPATCH, "grok_dispatch_c55_q25")
                real = D._load

                def load(name, f, when=when):
                    m = real(name, f)
                    if f == "route.py":
                        m.supervise = lambda cmd, *a, **k: subprocess.call([sys.executable, str(script), when,  # site q25/supervise act
                                                                            *cmd[2:]])
                    return m
                policy = self.edited_policy(f"q25-{when}-policy")
                first = self.dir / f"q25-{when}-first.decision.json"
                first.write_bytes(self.decision_for(brief, policy).read_bytes())
                st = self.dir / f"q25-{when}-state"
                args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url",
                        self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(st)]
                before = len(self.mock.requests())
                t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site q25/load act
                self.assertFalse(t.is_alive())
                self.assertNotEqual(rc, 0, out)
                self.assertIn("rc=-9", out)  # the scripted child was killed where intended (GPT on 5a92f77, F2)
                (auth,) = st.glob("dispatch-*/auth.json")
                nonce = json.loads(auth.read_text())["nonce"]
                auth_text = self.ledger.with_name(self.ledger.name + ".auth").read_text()
                if when == "after":
                    self.assertIn(f"consumed {nonce}\n", auth_text)
                    self.assertNotIn(f"outcome {nonce}", auth_text)
                    self.assertIn("the outcome is unknown", out)
                else:
                    self.assertNotIn(f"consumed {nonce}", auth_text)
                    self.assertRegex(auth_text, f"outcome {nonce} .* closed - - - - -\n")  # by the parent
                    self.assertIn("no child used the authorization, now closed: no request sent", out)
                second = self.decision_for(brief, self.edited_policy(f"q25-{when}-repair", policy))
                p, _ = self.dispatch(brief, second, policy=self.dir / f"q25-{when}-repair.json",
                                     state=f"q25-{when}-state")
                if when == "after":
                    self.assertEqual(p.returncode, 3, p.stdout)
                    self.assertIn("with no terminal outcome recorded", p.stdout)
                    retry, _ = self.dispatch(brief, first, policy=policy, state=f"q25-{when}-state")
                    self.assertEqual(retry.returncode, 3, retry.stdout)  # the same decision: a replay
                    self.assertIn("was already used (replay refused)", retry.stdout)
                else:
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                again = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(auth)], capture_output=True,
                                       text=True, timeout=60)  # the first handoff again: never sends
                self.assertEqual(again.returncode, 3, again.stderr)
                self.assertEqual(len(self.mock.requests()) - before, sends)

    def test_q26_the_ledgers_task_id_is_the_decisions(self):
        D = _load(DISPATCH, "grok_dispatch_c55_q26")
        self.assertEqual(D.TASK_ID.pattern, BR.TASK_ID.pattern)

    # The owner's decisions on GPT's F1 and F3 of c5e4566 (2026-12-08): at most one send attempt while the pair's
    # history is intact, a documented recovery after a suspected restore, and legacy or full pairs refused, not
    # migrated. Counts are the mock's own.

    def test_q27_concurrent_parents_or_children_on_one_decision_send_once(self):
        import subprocess
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        base = [sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(self.policy), "--decision",
                str(dec), "--base-url", self.mock.url, "--ledger", str(self.ledger)]
        procs = [subprocess.Popen(base + ["--state-dir", str(self.dir / f"q27-parent-{i}")], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for i in range(2)]
        results = [p.communicate(timeout=120) + (p.returncode,) for p in procs]
        self.assertEqual(sorted(r[2] for r in results), [0, 3], results)
        self.assertEqual(len(self.mock.requests()), 1)
        retry = subprocess.run(base + ["--state-dir", str(self.dir / "q27-retry")], capture_output=True, text=True,
                               timeout=120)
        self.assertEqual(retry.returncode, 3, retry.stdout)
        self.assertEqual(len(self.mock.requests()), 1)  # a later retry adds nothing
        # two children on one handoff, at once: one consumes and sends, the other is refused
        self.ledger = self.dir / "q27-children-ledger.txt"
        D, argv, auth, _ = self.captured_child("q27-children")
        kids = [subprocess.Popen([sys.executable, str(DISPATCH), *argv], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True) for _ in range(2)]
        codes = sorted(k.wait(timeout=60) for k in kids)
        self.assertEqual(codes, [0, 3])
        self.assertEqual(len(self.mock.requests()), 2)
        for _ in range(2):  # and again, later
            self.assertEqual(subprocess.run([sys.executable, str(DISPATCH), *argv], capture_output=True,
                                            timeout=60).returncode, 3)
        self.assertEqual(len(self.mock.requests()), 2)

    def test_q28_after_the_documented_cutover_an_old_handoff_sends_nothing(self):
        # the recovery after a suspected restore: dispatch stopped, both files moved aside together, a new pair; an
        # authorization of the old pair, still inside its 600 s, is refused by the new generation
        import os
        import subprocess
        self.ledger = self.dir / "q28-ledger.txt"
        D, argv, auth, _ = self.captured_child("q28-old")
        doc = json.loads(auth.read_text())
        self.assertLess(datetime.now(timezone.utc).timestamp() - doc["created-at"], 600)
        # the parent kept the hand-off open, as a parent whose child is still to run does (GPT on 8f6150e, F2)
        self.assertNotIn(f"outcome {doc['nonce']} ", self.ledger.with_name(self.ledger.name + ".auth").read_text())
        aside = self.dir / "q28-aside"
        aside.mkdir()
        for f in (self.ledger, self.ledger.with_name(self.ledger.name + ".auth")):
            os.rename(f, aside / f.name)  # no-act: moves the pair aside
        b3 = self.fix / "brief-read-only.json"  # dispatch resumes: a new pair, a new generation
        p, _ = self.dispatch(b3, self.decision_for(b3), state="q28-new")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn(doc["ledger-generation"], self.ledger.read_text())
        old = subprocess.run([sys.executable, str(DISPATCH), *argv], capture_output=True, text=True, timeout=60)
        self.assertEqual(old.returncode, 3, old.stderr)
        self.assertIn("another generation", old.stderr)
        self.assertEqual([r["body"]["metadata"]["task-id"] for r in self.mock.requests()], ["read-only-task"])

    def legacy_copy(self, name: str) -> Path:
        import shutil
        src = ROOT / "tests" / "fixtures" / "grok-legacy-ledgers" / name
        dst = self.dir / f"legacy-{name}"
        shutil.copytree(src, dst)  # no-act: a legacy fixture's copy, prepared before the call
        for f in dst.iterdir():
            os.chmod(f, 0o600)
        return dst / "ledger.txt"

    def test_q29_a_legacy_pair_is_refused_and_left_intact(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        for name in ("reserved-only", "issued-consumed"):
            with self.subTest(name):
                self.ledger = self.legacy_copy(name)
                auth = self.ledger.with_name(self.ledger.name + ".auth")
                self.assertFalse(self.ledger.read_text().startswith("generation "))  # the format before generations
                before = (self.ledger.read_bytes(), auth.read_bytes())
                p, st = self.dispatch(brief, dec, state=f"q29-{name}")
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn(f"REFUSED: OSError: ledger pair {self.ledger} and {auth} is in the format written "
                              "before ledger generations (legacy)", p.stdout)
                self.assertIn('"Legacy and full ledgers" in hosts/grok/README.md (offline)', p.stdout)
                self.assertIn("No request sent; no process started.", p.stdout)
                self.assertEqual((self.ledger.read_bytes(), auth.read_bytes()), before)  # byte for byte
                self.assertFalse((st / "watchdog-state.json").exists())
                self.assertEqual(list(st.glob("dispatch-*")), [])
        self.assertEqual(self.mock.requests(), [])
        self.assertIn("Legacy and full ledgers", (GROK / "README.md").read_text(encoding="utf-8"))

    def test_q29b_a_missing_partner_is_left_missing(self):
        # GPT on bd4bff0, F8: the lock opened both files with O_CREAT, so a legacy pair missing one file got an empty
        # one created before the pair was validated and refused; the missing path is now left missing. q29 keeps the
        # legacy writer's real empty companion
        import shutil
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        cases = {  # label: (legacy fixture, the file removed from it)
            "a legacy ledger without its auth ledger": ("issued-consumed", ".auth"),
            "a legacy auth ledger without its ledger": ("issued-consumed", ""),
            "a reservation-only legacy ledger without its auth ledger": ("reserved-only", ".auth"),
            "a generation-bound ledger without its auth ledger": (None, ".auth"),
            "a generation-bound auth ledger without its ledger": (None, ""),
        }
        for n, (label, (fixture, gone)) in enumerate(cases.items()):
            with self.subTest(label):
                if fixture:
                    self.ledger = self.legacy_copy(fixture)
                    shutil.move(str(self.ledger.parent), str(self.dir / f"q29b-{n}"))  # no-act: the legacy fixture moved, before the call
                    self.ledger = self.dir / f"q29b-{n}" / "ledger.txt"
                else:
                    (self.dir / f"q29b-{n}").mkdir()
                    self.ledger = self.dir / f"q29b-{n}" / "ledger.txt"
                    for f in (self.ledger, self.ledger.with_name("ledger.txt.auth")):
                        f.write_text(GEN_LINE)  # no-act: the missing partner a test prepares
                        os.chmod(f, 0o600)
                missing = self.ledger.with_name("ledger.txt" + gone)
                missing.unlink()
                kept = self.ledger.with_name("ledger.txt" + (".auth" if gone == "" else ""))
                before = kept.read_bytes()
                p, st = self.dispatch(brief, dec, state=f"q29b-{n}")
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn("not a complete pair", p.stdout)
                self.assertIn(f"{missing} does not exist", p.stdout)
                self.assertIn("No request sent; no process started.", p.stdout)
                self.assertFalse(os.path.lexists(missing))  # left missing
                self.assertEqual(kept.read_bytes(), before)
                self.assertFalse((st / "watchdog-state.json").exists())
        # control: a new pair (both missing), and a pair whose present file is empty, are created as before
        for n, pre in enumerate(("", ".auth")):
            with self.subTest(f"control {n}"):
                self.ledger = self.dir / f"q29b-new-{n}.txt"
                if pre:
                    self.ledger.with_name(self.ledger.name + pre).touch(0o600)  # no-act: a control's ledger file, created before the call
                p, st = self.dispatch(brief, self.decision_for(brief), state=f"q29b-new-{n}")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertTrue(self.ledger.read_text().startswith("generation "))
        self.assertEqual(len(self.mock.requests()), 2)

    def test_q29c_two_first_reservations_on_a_new_pair_both_reserve(self):
        # GPT on ee48513, F3: one reservation saw the ledger missing; another then created the whole pair and reserved
        # in it before the first opened the auth ledger, which it found holding records beside its stale "missing"
        # ledger: it refused a complete pair as incomplete. The second reservation is run at exactly that point
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_ee4_q29c")
        ledger = self.dir / "q29c-ledger.txt"
        auth = ledger.with_name(ledger.name + ".auth")
        real_open = os.open
        h1, h2 = "1" * 64, "2" * 64
        box = {}

        def opening(path, flags, *a, **k):
            try:
                return real_open(path, flags, *a, **k)
            except FileNotFoundError:
                if Path(path) == ledger and "started" not in box:  # the first call has seen the ledger missing
                    box["started"] = True
                    box["second"] = D._reserve(ledger, h2, tj(h2))  # the other dispatch, start to finish  # act q29c/interleave interleave
                raise  # no-act: re-raises the real FileNotFoundError
        with mock.patch.object(D.os, "open", opening):  # site q29c/open act
            first = D._reserve(ledger, h1, tj(h1))
        self.assertIn("second", box)  # the interleaving happened
        self.assertTrue(first)
        self.assertEqual(first, box["second"])  # one common generation
        self.assertEqual(sorted(reservations(ledger)), [h1, h2])
        gen = f"generation {first}\n"
        self.assertTrue(ledger.read_text().startswith(gen))
        self.assertEqual(auth.read_text(), gen)
        # control (q29b's stable case): a partner that stays missing beside records is still refused, never created
        auth.unlink()
        with self.assertRaisesRegex(OSError, "not a complete pair"):
            D._reserve(ledger, "3" * 64, tj("3" * 64))
        self.assertFalse(os.path.lexists(auth))

    def test_q29d_an_unsafe_file_beside_a_missing_partner_is_refused_before_any_lock(self):
        # GPT on 2a5f51f, 1: with the partner missing, the populated file was locked (a blocking flock) before its
        # owner and mode were checked, so a group-writable ledger that another process held locked kept the dispatcher
        # waiting before it could say the file is unsafe. The file checks now come first: no flock is called
        import fcntl
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_2a5_q29d")
        for n, gone in enumerate((".auth", "")):
            with self.subTest(missing="auth ledger" if gone else "ledger"):
                ledger = self.dir / f"q29d-{n}" / "ledger.txt"
                ledger.parent.mkdir()
                for f in (ledger, ledger.with_name("ledger.txt.auth")):
                    f.write_text(GEN_LINE)
                    os.chmod(f, 0o600)
                missing = ledger.with_name("ledger.txt" + gone)
                kept = ledger.with_name("ledger.txt" + (".auth" if gone == "" else ""))
                missing.unlink()
                os.chmod(kept, 0o620)  # group-writable, and holding records
                calls = []
                with mock.patch.object(fcntl, "flock", lambda fd, op: calls.append(op)):  # site q29d/flock tripwire
                    with self.assertRaisesRegex(OSError, "group or others can write it"):
                        D._reserve(ledger, "4" * 64, tj("4" * 64))
                self.assertEqual(calls, [])  # refused before any lock, so no holder can make it wait
                self.assertFalse(os.path.lexists(missing))
                self.assertEqual(kept.read_text(), GEN_LINE)
        # control: the same file, owner-only, is still refused as an incomplete pair, under its lock
        os.chmod(kept, 0o600)
        with self.assertRaisesRegex(OSError, "not a complete pair"):
            D._reserve(ledger, "4" * 64, tj("4" * 64))

    def test_q29e_an_interrupted_unlock_still_closes_every_descriptor(self):
        # GPT on 2a5f51f, 3: _release stopped at the first exception that was not an OSError, so a KeyboardInterrupt
        # in the first unlock skipped every later unlock and every close; a caller that caught it kept the locked
        # descriptor and later dispatches waited on it. Each remaining step is now attempted once, then the
        # interruption is raised
        import fcntl
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_2a5_q29e")
        real_open, real_close, real_flock = os.open, os.close, fcntl.flock
        for case in ("the renamed-snapshot retry", "the release after use"):
            with self.subTest(case):
                d = self.dir / f"q29e-{case.split()[1]}"
                d.mkdir()
                ledger = d / "ledger.txt"
                auth = d / "ledger.txt.auth"
                ledger.write_text(GEN_LINE)
                os.chmod(ledger, 0o600)
                if case == "the release after use":
                    auth.write_text(GEN_LINE)
                    os.chmod(auth, 0o600)
                opened, closed, unlocks, appeared = [], [], [], []

                def opening(path, flags, *a, **k):
                    fd = real_open(path, flags, *a, **k)
                    if Path(path).parent == d:
                        opened.append(fd)
                    return fd

                def closing(fd):
                    if fd in opened:
                        closed.append(fd)
                    return real_close(fd)

                def flock(fd, op):
                    if op == fcntl.LOCK_UN:
                        unlocks.append(fd)
                        if len(unlocks) == 1:
                            raise KeyboardInterrupt  # act q29e/unlock-interrupt raise
                    real_flock(fd, op)
                    if op == fcntl.LOCK_EX and case.startswith("the renamed") and not auth.exists():
                        auth.touch(0o600)  # the partner appears while the populated file is locked: a new snapshot  # act q29e/partner-appears write
                        appeared.append(os.path.lexists(auth))
                with mock.patch.object(D.os, "open", opening), mock.patch.object(D.os, "close", closing), \
                        mock.patch.object(fcntl, "flock", flock):  # site q29e/open instrument; site q29e/close instrument; site q29e/flock act
                    with self.assertRaises((KeyboardInterrupt, OSError)) as cm:
                        with D._flocked(ledger, auth):
                            pass
                self.assertIsInstance(cm.exception, KeyboardInterrupt)  # the interrupted unlock, not a refusal
                self.assertTrue(opened)
                # the renamed case: its partner appeared, once, while the populated file was locked (GPT on 680fb49)
                self.assertEqual(appeared, [True] if case.startswith("the renamed") else [])
                self.assertEqual(sorted(closed), sorted(opened))  # every descriptor closed, each once
                for fd in opened:
                    with self.assertRaises(OSError):
                        os.fstat(fd)
                # nothing is left locked: another process's lock is granted at once
                import subprocess
                r = subprocess.run([sys.executable, "-c", "import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR); "
                                    "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)", str(ledger)], timeout=10)
                self.assertEqual(r.returncode, 0)

    def test_q30_a_damaged_or_incomplete_pair_is_not_taken_for_a_legacy_one(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        legacy = ROOT / "tests" / "fixtures" / "grok-legacy-ledgers"
        legacy_line = (legacy / "reserved-only" / "ledger.txt").read_text()
        legacy_sent = (legacy / "issued-consumed" / "ledger.txt").read_text()
        legacy_sent_auth = (legacy / "issued-consumed" / "ledger.txt.auth").read_text()
        cases = {  # label: (ledger, auth ledger, what the refusal says)
            "a half pair": (GEN_LINE, "", "not a complete pair"),
            "two generations": (GEN_LINE, "generation " + "e" * 32 + "\n", "not one pair (their generations differ)"),
            "a legacy ledger with a generation-bound auth ledger": (legacy_line, GEN_LINE,
                                                                    "does not begin with its pair's generation record"),
            "a malformed record": (GEN_LINE + "not a reservation\n", GEN_LINE,
                                   "has a record this dispatcher did not write"),
            # GPT on 31ce96a, F4: a valid legacy first line with a damaged tail is damaged, not legacy
            "a legacy ledger with a damaged second line": (legacy_line + "not-a-hash\n", "",
                                                           "does not begin with its pair's generation record"),
            "a legacy ledger with a hash twice": (legacy_line + legacy_line, "",
                                                  "does not begin with its pair's generation record"),
            "a legacy pair whose auth ledger has a foreign record": (
                legacy_sent, legacy_sent_auth + f"consumed {'9' * 32}\n", "does not begin with its pair's generation"),
            "a legacy pair issuing a decision it never reserved": (
                legacy_line, legacy_sent_auth, "does not begin with its pair's generation"),
            "a legacy ledger without its final newline": (legacy_line.rstrip("\n"), "",
                                                          "ends without a newline (an interrupted write?)"),
        }
        for n, (label, (led, auth_text, expect)) in enumerate(cases.items()):
            with self.subTest(label):
                self.ledger = self.dir / f"q30-{n}.txt"
                auth = self.ledger.with_name(self.ledger.name + ".auth")
                for f, text in ((self.ledger, led), (auth, auth_text)):
                    f.write_text(text)  # no-act: the damaged pair a test prepares
                    os.chmod(f, 0o600)
                before = (self.ledger.read_bytes(), auth.read_bytes())
                p, st = self.dispatch(brief, dec, state=f"q30-{n}")
                self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
                self.assertIn(expect, p.stdout)
                self.assertNotIn("legacy", p.stdout)
                self.assertIn("No request sent; no process started.", p.stdout)
                self.assertEqual((self.ledger.read_bytes(), auth.read_bytes()), before)
        self.assertEqual(self.mock.requests(), [])

    def test_q31_a_decision_made_before_a_fresh_pair_sends_once_in_it(self):
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)  # decided first; the pair does not exist yet
        self.ledger = self.dir / "q31-fresh.txt"
        self.assertFalse(self.ledger.exists())
        p, _ = self.dispatch(brief, dec, state="q31-a")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(self.ledger.read_text().startswith("generation "))
        p, _ = self.dispatch(brief, dec, state="q31-b")  # resubmitted
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(len(self.mock.requests()), 1)

    def test_q32_a_decision_stays_eligible_until_the_live_gates_block_it(self):
        # recovery timing on a controlled clock: a decision still passes the live gates after 600 s (waiting out the
        # authorization lifetime does not retire it); at its brief's deadline it is refused; and, in a fixture of its
        # own, the expiry of the only eligible fingerprint refuses it too
        from datetime import timedelta
        from types import SimpleNamespace
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_c55_q32")

        class Clock(datetime):
            at = None

            @classmethod
            def now(cls, tz=None):
                return cls.at

        def check(brief, policy, dec, at):
            Clock.at = at  # site q32/clock owned
            args = SimpleNamespace(base_url=self.mock.url, brief=brief, policy=policy, decision=dec,
                                   ledger=self.dir / "q32-unused-ledger.txt")
            # #187's dispatch imports the datetime module (datetime.datetime.now), not the class; timezone and
            # timedelta are the module's own, imported from datetime at the top of this file
            clock_module = SimpleNamespace(datetime=Clock, timezone=timezone, timedelta=timedelta)
            with mock.patch.object(D, "datetime", clock_module):  # site q32/datetime act
                return D.verify(args)[2]
        brief = self.fix / "brief-general.json"
        dec = self.decision_for(brief)
        b = json.loads(brief.read_text())
        now = datetime.fromisoformat(b["now"].replace("Z", "+00:00")) + timedelta(minutes=1)
        deadline = datetime.fromisoformat(b["deadline"].replace("Z", "+00:00"))
        self.assertIsNone(check(brief, self.policy, dec, now + timedelta(seconds=601)))
        self.assertIsNone(check(brief, self.policy, dec, deadline - timedelta(seconds=1)))
        why = check(brief, self.policy, dec, deadline)
        self.assertIsNotNone(why)
        self.assertIn("decide blocked", why)
        # the only eligible fingerprint (the lead profile is the direct comparison, never dispatched) expires first
        pol = json.loads(self.policy.read_text())
        expires = (now + timedelta(days=1)).date()
        (mock_profile,) = [pr for pr in pol["profiles"] if pr["id"] == "mock-grok-FAKE"]
        mock_profile["expires"] = expires.isoformat()
        policy = self.write("q32-policy.json", pol)
        b["deadline"] = (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        brief2 = self.write("q32-brief.json", b)
        dec2 = self.decision_for(brief2, policy)
        at_expiry = datetime(expires.year, expires.month, expires.day, tzinfo=timezone.utc)
        self.assertIsNone(check(brief2, policy, dec2, at_expiry - timedelta(seconds=1)))
        why = check(brief2, policy, dec2, at_expiry)
        self.assertIsNotNone(why)
        self.assertIn("stale capability fingerprint", why)

    # The owner's acceptance matrix for the guard (2026-12-08): one ledger pair per row, cumulative counts from the
    # server's own log or the mock's, with the decision hash of each request.

    # mode: (the faults it records, in order, as each fires; the exceptions that left them, as observed where they
    # left: target, call number, errno; the child's exit, as the operating system reported it to the process that
    # waited for it). The last two are what the fault-free path cannot produce (GPT on 680fb49, F2)
    SCRIPTED_FAULTS = {
        "refuse": (["inputs changed"], [], 6),
        "refuse-close-fails": (["inputs changed", "closure failed"], ["_record_outcome #1 errno 5"], 3),
        "refuse-then-stop": (["inputs changed", "SIGKILL before the refusal note"], [], -9),
        "fail-dir-flush": (["directory flush failed"], ["_sync_dir #1 errno 5"], 5),
        "fail-final-dir-flush": (["final directory flush failed"], ["_sync_dir #2 errno 5"], 0),
        "marker-write-fails": (["completion signal fault"], ["_write_private #3 errno 28"], 5),
        "marker-flush-fails": (["completion signal fault"], ["_write_private #3 errno 5"], 0),
        "marker-torn": (["completion signal fault"], ["_write_private #3 errno 5"], 5),
        "kill-after-response": (["SIGKILL after the response"], [], -9),
    }

    # runs the command after its first argument, appends the command's exit to that file (as the operating system
    # reports it: -9 for a SIGKILL) and ends the same way, so the supervisor above it sees the same exit
    EXIT_RECORDER = """import os, signal, subprocess, sys
rc = subprocess.call(sys.argv[2:])
with open(sys.argv[1], "a") as log:  # no-act: the recorder's exit log
    log.write(str(rc) + "\\n")
if rc < 0:
    try:
        signal.signal(-rc, signal.SIG_DFL)
    except (OSError, ValueError):  # SIGKILL's disposition cannot be changed, nor needs to be
        pass
    os.kill(os.getpid(), -rc)  # no-act: ends as the child ended, for the supervisor above
sys.exit(rc)
"""

    def scripted_parent(self, label: str, brief: Path, decision: Path, policy: Path, state: str, mode: str,
                        url: str | None = None):
        """The real parent, the real supervisor (opted in) and a child scripted by mode: (t, rc, stdout). The mode's
        faults must have fired in this run, exactly in order (self.fired holds what they recorded; GPT on 5a92f77 and
        735800d, F2); each exception they raised must have left them, once, at the target, call and errno declared
        (self.raised, observed where it left the fault); and the child must have ended with the exit declared, as the
        operating system reported it to the process that waited for it (self.exits: a SIGKILL proven by -9, a
        repairable exit by its own number, never by the marker logged before it or the class it shares; GPT on
        680fb49, F2). The supervisor's own record must agree."""
        from unittest import mock
        script, recorder = self.dir / "scripted-child.py", self.dir / "exit-recorder.py"
        if not script.exists():
            script.write_text(CHILD_SCRIPT)
        recorder.write_text(self.EXIT_RECORDER)
        log, raised, exits = self.dir / "fired.log", self.dir / "raised.log", self.dir / f"{label}-exits.log"
        for f in (log, raised, exits):
            f.unlink(missing_ok=True)
        D = _load(DISPATCH, "grok_dispatch_matrix")
        real = D._load

        def load(name, f):
            m = real(name, f)
            # once: #187's _load caches each sibling by (name, path), so route.py comes back as the same module on
            # every load, and wrapping it again would nest the scripted command
            if f == "route.py" and not getattr(m, "_scripted_child", False):
                sup = m.supervise
                m.supervise = lambda cmd, *a, **k: sup([cmd[0], str(recorder), str(exits), cmd[0], str(script),  # site scripted_parent/supervise act
                                                        str(DISPATCH), mode, *cmd[2:]], *a, **k)
                m._scripted_child = True  # site scripted_parent/once owned
            return m
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(decision), "--base-url",
                url or self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / state)]
        result = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site scripted_parent/load act
        self.fired = log.read_text().splitlines() if log.exists() else []
        self.raised = raised.read_text().splitlines() if raised.exists() else []
        self.exits = [int(x) for x in exits.read_text().split()] if exits.exists() else []
        faults, errors, exit_code = self.SCRIPTED_FAULTS[mode]
        self.assertEqual(self.fired, [f"{mode} {what}" for what in faults], f"the scripted faults of {mode!r}")
        self.assertEqual(self.raised, [f"{mode} {what}" for what in errors], f"the exceptions of {mode!r}")
        self.assertEqual(self.exits, [exit_code], f"the child's exit in {mode!r}")
        wd = self.watchdog_view(state)
        if exit_code == 0:
            self.assertEqual(wd["last"], "success", wd)
        elif exit_code in (6, 7):  # a repairable exit: the supervisor's repair policy decided, never "the command
            # exited N", which it records for every other failure
            self.assertEqual(wd["last"], "failed", wd)
            self.assertNotIn("the command exited", wd["terminal"] or "", wd)
        else:
            self.assertIn(f"the command exited {exit_code},", wd["terminal"] or "", wd)
        return result

    def repair_decision(self, brief: Path, name: str, base: Path | None = None) -> tuple[Path, Path]:
        """(decision, policy): the same job re-decided under a policy whose description is edited again."""
        policy = self.edited_policy(name, base)
        out = self.dir / f"{name}.decision.json"
        shared = self.dir / (brief.stem + ".decision.json")  # decision_for's own file, which a pending child may read
        kept = shared.read_bytes() if shared.exists() else None
        out.write_bytes(self.decision_for(brief, policy).read_bytes())
        if kept is not None:
            shared.write_bytes(kept)
        return out, policy

    def sent_hashes(self):
        return [r["body"]["metadata"]["holdshort-decision-sha256"] for r in self.mock.requests()]

    def test_q33_a_failed_close_leaves_the_job_blocked(self):
        # the consuming child refuses before its request but cannot write the close: the outcome is not proven, so
        # the supervisor stops the task and the ledger refuses every repair, from the same or a fresh state dir
        self.ledger = self.dir / "q33-ledger.txt"
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q33-original")
        t, rc, out = self.scripted_parent("q33", brief, first, policy, "q33-state", "refuse-close-fails")
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertIn("could not be closed", out)
        st = json.loads((self.dir / "q33-state" / "watchdog-state.json").read_text())
        self.assertFalse(st["repair_pending"])
        self.assertIn("outcome unknown", st["terminal_reason"])
        self.assertEqual(self.mock.requests(), [])
        second, policy2 = self.repair_decision(brief, "q33-repair")
        for state in ("q33-state", "q33-fresh"):
            p, _ = self.dispatch(brief, second, policy=policy2, state=state)
            self.assertEqual(p.returncode, 3, p.stdout)
        self.assertIn("with no terminal outcome recorded", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_q34_a_child_killed_after_its_request_arrived_counts_once(self):
        import http.server
        import signal
        import subprocess
        import threading
        from unittest import mock
        self.ledger = self.dir / "q34-ledger.txt"
        pause, posts, waited = Pause(), [], []

        class Hold(http.server.BaseHTTPRequestHandler):  # site q34/server owned
            def do_POST(self):
                posts.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["metadata"])  # no-act: the request, recorded
                pause.hold()  # no answer before the child is killed  # act q34/hold pause
                self.close_connection = True  # no-act: after the kill; nothing reads the connection

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hold)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q34-original")
        D = _load(DISPATCH, "grok_dispatch_matrix_q34")
        real = D._load

        def kill_after_post(cmd, *a, **k):
            child = subprocess.Popen(cmd)  # no-act: runs the real child, the job the site q34/supervise substitutes
            self.assertTrue(pause.entered())  # the request arrived and its answer is held  # no-act: the handshake
            child.kill()  # act q34/kill kill
            waited.append(child.wait())  # how the child ended, as the operating system reports it to its parent  # no-act: records the child's exit
            pause.release()  # no-act: the handshake: the answer may go only after the kill
            return waited[-1]

        def load(name, f):
            m = real(name, f)
            if f == "route.py":
                m.supervise = kill_after_post  # site q34/supervise act
            return m
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q34-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site q34/load act
        self.assertFalse(t.is_alive())
        # GPT on 680fb49, F1: killed after its request arrived, not ended by the lost connection: the child's own
        # exit is the kill's, the parent recorded that return, and the server held its answer until then
        self.assertEqual(waited, [-signal.SIGKILL])
        self.assertIn(f"rc={-signal.SIGKILL}", out)
        self.assertTrue(pause.left())
        self.assertEqual(pause.waits, [(False, True)])  # held from the request's arrival until after the kill
        self.assertNotEqual(rc, 0, out)
        self.assertIn("the outcome is unknown", out)
        self.assertEqual(len(posts), 1)
        second, policy2 = self.repair_decision(brief, "q34-repair")
        p, _ = self.dispatch(brief, second, policy=policy2, url=url, state="q34-fresh")
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(len(posts), 1)
        self.assertEqual([x["holdshort-decision-sha256"] for x in posts],
                         [json.loads(first.read_text())["decision-sha256"]])

    def test_q35_a_paused_winning_child_keeps_every_competitor_out(self):
        import subprocess
        self.ledger = self.dir / "q35-ledger.txt"
        D, argv, auth, brief = self.captured_child("q35")
        script = self.dir / "scripted-child.py"
        script.write_text(CHILD_SCRIPT)
        release = self.dir / "q35-release"
        os.mkfifo(release)  # the winner's pause reads it: only the token written below ends it (GPT on 8f6150e, F4)
        winner = subprocess.Popen([sys.executable, str(script), str(DISPATCH), f"pause-after-consume:{release}",
                                   *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 30
        while not Path(str(release) + ".paused").exists():
            self.assertLess(time.monotonic(), deadline, "the winning child never consumed")
            time.sleep(0.05)
        second = subprocess.run([sys.executable, str(DISPATCH), *argv], capture_output=True, text=True, timeout=60)
        self.assertEqual(second.returncode, 3, second.stderr)
        self.assertIn("already used", second.stderr)
        self.assertEqual(len(self.mock.requests()), 0)
        repair, policy = self.repair_decision(brief, "q35-repair")
        p, _ = self.dispatch(brief, repair, policy=policy, state="q35-repair-state")
        self.assertEqual(p.returncode, 3, p.stdout)  # the winner may still send: the task is blocked
        self.assertIn("with no terminal outcome recorded", p.stdout)
        self.assertEqual(len(self.mock.requests()), 0)
        token = f"go {os.getpid()} {time.monotonic_ns()}"
        deadline = time.monotonic() + 30
        while True:  # the winner must be reading the FIFO, paused; a writer finds no reader otherwise
            try:
                fd = os.open(release, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError:
                self.assertLess(time.monotonic(), deadline, "the winning child was not paused in its read")
                time.sleep(0.05)
        os.write(fd, token.encode())
        os.close(fd)
        out, err = winner.communicate(timeout=60)
        self.assertEqual(Path(str(release) + ".returned").read_text(encoding="utf-8"), token)  # it waited for it
        self.assertEqual(winner.returncode, 0, err)
        self.assertEqual(self.sent_hashes(), [json.loads(auth.read_text())["decision-sha256"]])

    def test_q36_two_repairs_racing_after_a_valid_close_send_once(self):
        import subprocess
        self.ledger = self.dir / "q36-ledger.txt"
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q36-original")
        t, rc, out = self.scripted_parent("q36", brief, first, policy, "q36-state", "refuse")
        self.assertFalse(t.is_alive())
        self.assertEqual(rc, 3, out)
        self.assertEqual(self.mock.requests(), [])
        repairs = [self.repair_decision(brief, f"q36-repair-{i}", policy) for i in range(2)]
        procs = [subprocess.Popen([sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(pol),
                                   "--decision", str(dec), "--base-url", self.mock.url, "--ledger", str(self.ledger),
                                   "--state-dir", str(self.dir / f"q36-repair-state-{i}")],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for i, (dec, pol) in enumerate(repairs)]
        codes = sorted(p.wait(timeout=120) for p in procs)
        self.assertEqual(codes, [0, 3])
        self.assertEqual(len(self.mock.requests()), 1)
        self.assertIn(self.sent_hashes()[0], [json.loads(d.read_text())["decision-sha256"] for d, _ in repairs])

    def test_q37_the_repair_allowance_survives_a_new_state_directory(self):
        self.ledger = self.dir / "q37-ledger.txt"
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q37-original")
        t, rc, out = self.scripted_parent("q37-a", brief, first, policy, "q37-state", "refuse")
        self.assertEqual(rc, 3, out)
        st = json.loads((self.dir / "q37-state" / "watchdog-state.json").read_text())
        self.assertTrue(st["repair_pending"])  # the one result that grants a repair
        second, policy2 = self.repair_decision(brief, "q37-repair-1")
        t, rc, out = self.scripted_parent("q37-b", brief, second, policy2, "q37-state", "refuse")
        self.assertEqual(rc, 3, out)  # the repair, closed before its request too
        third, policy3 = self.repair_decision(brief, "q37-repair-2")
        p, _ = self.dispatch(brief, third, policy=policy3, state="q37-fresh")  # a fresh watchdog directory
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertIn("has used its repair allowance", p.stdout)
        self.assertEqual(self.mock.requests(), [])

    def test_q38_the_ledgers_repair_allowance_is_the_supervisors(self):
        D = _load(DISPATCH, "grok_dispatch_matrix_q38")
        wd = _load(ROOT / "tools" / "host_watchdog.py", "host_watchdog_q38")
        self.assertEqual(D.REPAIR_ALLOWANCE, wd.REPAIR_ALLOWANCE_DEFAULT)

    # The owner's resolution matrix (2026-12-08): a task id has at most one unresolved dispatch; a terminal outcome
    # record releases it; a later dispatch needs a fresh decision. One ledger pair per row; the counts are the server's
    # own; each row also checks the active task state, the used hashes and nonces, the outcome records and the
    # watchdog's classification.

    def outcome_server(self, *behaviours: str):
        """(url, posts, release): a loopback server answering each POST as told, in order, then as the mock does:
        "mock" (a MOCK completion), "unmarked" (valid, not marked MOCK), "length" (finish_reason length), "truncated" (a body shorter than its Content-Length), "502"/"504" (a complete
        error body), "error200" (a 200 carrying an error), "filter"/"tools" (finish_reason content_filter or
        tool_calls), "hold" (answered as the mock once the returned Pause is released). Every response is recorded as it went on the
        wire, and posts() fails the test when one is not the scenario declared for it (emission_problem)."""
        import http.server
        import threading
        log = self.dir / f"outcome-server-{len(list(self.dir.glob('outcome-server-*')))}.jsonl"
        queue, pause = list(behaviours), Pause(8)

        class Handler(Emitting, http.server.BaseHTTPRequestHandler):  # site outcome_server/server owned
            def send(self, status, obj, declared=None):
                if isinstance(obj, dict) and "choices" in obj:  # #187: every reply names the requested model, as
                    obj = {"model": getattr(self, "requested_model", None), **obj}  # mock_xai.py's do
                data = json.dumps(obj).encode()
                self.send_response(status)  # no-act: the reply helper; each scenario is marked where it shapes
                self.send_header("Content-Type", "application/json")  # no-act: the reply helper
                self.send_header("Content-Length", str(len(data) if declared is None else declared))  # no-act: helper
                self.end_headers()  # no-act: the reply helper
                self.wfile.write(data)  # no-act: the reply helper

            def raw(self, data, *headers):
                self.send_response(200)  # no-act: the raw-reply helper; each scenario is marked where it shapes
                for k, v in (("Content-Type", "application/json"), *headers):
                    self.send_header(k, v)  # no-act: the raw-reply helper
                self.end_headers()  # no-act: the raw-reply helper
                self.wfile.write(data)  # no-act: the raw-reply helper

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))  # no-act: the request
                self.server.record_request(self.exchange, body["metadata"])  # no-act: the test's own log
                how = self.declared = queue.pop(0) if queue else "mock"  # no-act: the scenario declared for this request
                self.requested_model = body.get("model")  # no-act: #187's send() names it in every reply, as mock_xai.py
                choice = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "reply"}}
                valid = {"mock": True, "choices": [choice]}
                if how == "hold":
                    pause.hold()  # act outcome-server/hold pause
                    self.held = pause.waits[-1] if pause.waits else None  # no-act: the hold's record, for the emission check
                    self.send(200, valid)  # no-act: the valid reply after the hold
                elif how == "unmarked":
                    self.send(200, {"choices": [choice]})  # act outcome-server/unmarked shape -> self.send(200, valid) || self.close_connection = True
                elif how in ("length", "filter", "tools"):
                    finish = {"length": "length", "filter": "content_filter", "tools": "tool_calls"}[how]
                    self.send(200, {"mock": True, "choices": [dict(choice, finish_reason=finish)]})  # act outcome-server/finish shape -> self.send(200, valid) || self.close_connection = True
                elif how == "truncated":
                    self.send(200, valid, declared=100000)  # act outcome-server/truncated shape -> self.send(200, valid) || self.close_connection = True
                elif how in ("502", "504"):
                    self.send(int(how), {"error": {"message": "upstream unavailable"}})  # act outcome-server/status shape -> self.send(200, valid) || self.close_connection = True
                elif how == "error200":
                    self.send(200, {"error": {"message": "provider failure", "code": 500}})  # act outcome-server/error200 shape -> self.send(200, valid) || self.close_connection = True
                elif how in ("choice-error", "choice-error-unfinished"):  # an error inside the only choice
                    bad = dict(choice, error={"code": 502, "message": "upstream"})
                    if how == "choice-error-unfinished":
                        del bad["finish_reason"]
                    self.send(200, {"mock": True, "choices": [bad]})  # act outcome-server/choice-error shape -> self.send(200, valid) || self.close_connection = True
                elif how == "message-error":  # an error inside the message object, beside its string content
                    self.send(200, {"mock": True, "choices": [dict(choice, message=dict(choice["message"], error={"code": 500}))]})  # act outcome-server/message-error shape -> self.send(200, valid) || self.close_connection = True
                elif how == "role-user":  # a message whose role is not the assistant's
                    self.send(200, {"mock": True, "choices": [dict(choice, message=dict(choice["message"], role="user"))]})  # act outcome-server/role-user shape -> self.send(200, valid) || self.close_connection = True
                elif how == "two-choices":  # the second choice carries an error
                    self.send(200, {"mock": True, "choices": [choice, dict(choice, index=1, error={"code": 502})]})  # act outcome-server/two-choices shape -> self.send(200, valid) || self.close_connection = True
                elif how == "no-choices":
                    self.send(200, {"mock": True, "choices": []})  # act outcome-server/no-choices shape -> self.send(200, valid) || self.close_connection = True
                elif how == "null-finish":
                    self.send(200, {"mock": True, "choices": [dict(choice, finish_reason=None)]})  # act outcome-server/null-finish shape -> self.send(200, valid) || self.close_connection = True
                elif how == "no-finish":
                    self.send(200, {"mock": True, "choices": [{k: v for k, v in choice.items() if k != "finish_reason"}]})  # act outcome-server/no-finish shape -> self.send(200, valid) || self.close_connection = True
                elif how in ("two-lengths", "length-and-chunked"):  # framing a single Content-Length value hides
                    data = json.dumps(valid).encode()
                    if how == "two-lengths":  # a second, different length; the body matches the first
                        self.raw(data, ("Content-Length", str(len(data))), ("Content-Length", str(len(data) + 7)))  # act outcome-server/two-lengths shape -> self.send(200, valid) || self.close_connection = True
                    else:  # chunked transfer beside a Content-Length that the decoded body matches
                        self.raw(b"%x\r\n" % len(data) + data + b"\r\n0\r\n\r\n", ("Content-Length", str(len(data))), ("Transfer-Encoding", "chunked"))  # act outcome-server/chunked shape -> self.send(200, valid) || self.close_connection = True
                    self.close_connection = True  # no-act: one response per connection, as HTTP/1.0 has it
                elif how in RAW_REPLIES:  # bytes as given: a dict cannot hold a duplicate member or a bare NaN
                    self.raw(RAW_REPLIES[how], ("Content-Length", str(len(RAW_REPLIES[how]))))  # act outcome-server/raw shape -> self.send(200, valid) || self.close_connection = True
                elif how == "deep":  # nesting far past the decoder's recursion limit, well under the size cap
                    data = b'{"mock": true, "choices": ' + b"[" * 200000 + b"]" * 200000 + b"}"
                    self.raw(data, ("Content-Length", str(len(data))))  # act outcome-server/deep shape -> self.send(200, valid) || self.close_connection = True
                elif how == "finish-error":
                    self.send(200, {"mock": True, "choices": [dict(choice, finish_reason="error")]})  # act outcome-server/finish-error shape -> self.send(200, valid) || self.close_connection = True
                else:
                    self.send(200, valid)  # no-act: the valid reply of a fault-free run

            def log_message(self, *a):
                pass
        srv = EmittingServer(("127.0.0.1", 0), Handler, log)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}", ServerLog(srv), pause

    def ledger_view(self):
        """The pair as recorded: reservations [(hash, task)], issued {nonce: hash}, consumed nonces, outcomes
        {hash: class}, and the task ids with a reservation that has no outcome (unresolved)."""
        from types import SimpleNamespace
        led = [line.split() for line in self.ledger.read_text().splitlines()[1:]]
        auth = [line.split() for line in self.ledger.with_name(self.ledger.name + ".auth").read_text().splitlines()[1:]]
        committed = {p[1] for p in auth if p[0] == "committed"}  # an outcome counts only with its commit marker
        outcomes = {p[2]: p[4] for p in auth if p[0] == "outcome" and p[1] in committed}
        return SimpleNamespace(reserved=[tuple(p) for p in led], issued={p[1]: p[2] for p in auth if p[0] == "issued"},
                               consumed={p[1] for p in auth if p[0] == "consumed"}, outcomes=outcomes,
                               uncommitted=[p[2] for p in auth if p[0] == "outcome" and p[1] not in committed],
                               unresolved=sorted({t for h, t in led if h not in outcomes}))

    def watchdog_view(self, state: str) -> dict:
        st = json.loads((self.dir / state / "watchdog-state.json").read_text())
        return {"last": st["history"][-1]["outcome"] if st["history"] else None,
                "repair_pending": st.get("repair_pending", False), "terminal": st.get("terminal_reason")}

    def run_dispatch(self, brief, decision, policy, url, state):
        return self.dispatch(brief, decision, policy=policy, url=url, state=state)[0]

    def hash_of(self, decision: Path) -> str:
        return json.loads(decision.read_text())["decision-sha256"]

    def scripted_parent_process(self, mode, brief, decision, policy, url, state):
        import subprocess
        script = self.dir / "scripted-parent.py"
        if not script.exists():
            script.write_text(PARENT_SCRIPT)
        return subprocess.run([sys.executable, str(script), str(DISPATCH), mode, "--brief", str(brief), "--policy",
                               str(policy), "--decision", str(decision), "--base-url", url, "--ledger",
                               str(self.ledger), "--state-dir", str(self.dir / state)],
                              capture_output=True, text=True, timeout=120)

    def test_q39_a_pre_request_closure_releases_and_the_closed_handoff_never_sends(self):
        # rows: pre-POST refusal, durable closure, fresh decision 0 -> 1; the original closed handoff replayed after
        # the repair 0 -> 1 -> 1
        import subprocess
        self.ledger = self.dir / "q39-ledger.txt"
        url, posts, _ = self.outcome_server()
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q39-original")
        t, rc, out = self.scripted_parent("q39", brief, first, policy, "q39-state", "refuse", url=url)
        self.assertEqual((rc, len(posts())), (3, 0), out)
        v = self.ledger_view()
        self.assertEqual((v.outcomes, v.unresolved), ({self.hash_of(first): "closed"}, []))  # released
        self.assertEqual(self.watchdog_view("q39-state"), {"last": "failed", "repair_pending": True, "terminal": None})
        second, policy2 = self.repair_decision(brief, "q39-repair")
        p = self.run_dispatch(brief, second, policy2, url, "q39-state")
        self.assertEqual((p.returncode, len(posts())), (0, 1), p.stdout)
        (auth,) = [a for a in (self.dir / "q39-state").glob("dispatch-*/auth.json")
                   if json.loads(a.read_text())["decision-sha256"] == self.hash_of(first)]
        again = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(auth)], capture_output=True,
                               text=True, timeout=60)
        self.assertEqual(again.returncode, 3, again.stderr)
        self.assertIn("authorization already used", again.stderr)
        self.assertEqual([x["holdshort-decision-sha256"] for x in posts()], [self.hash_of(second)])
        v = self.ledger_view()
        self.assertEqual(v.outcomes, {self.hash_of(first): "closed", self.hash_of(second): "completed"})
        self.assertEqual(len(v.consumed), 2)

    def test_q40_complete_responses_resolve_and_release(self):
        # rows: verification failure then a fresh decision 1 -> 2 (both recorded); a successful response with no
        # repair requested 1 (released, no automatic repair); finish_reason length then an authorized repair 1 -> 2;
        # a success then an authorized later rerun of the same task 1 -> 2
        brief = self.fix / "brief-general.json"
        for n, (first_reply, cls, watchdog, rerun) in enumerate((
                ("unmarked", "unverified", {"last": "failed", "repair_pending": True, "terminal": None}, True),
                ("mock", "completed", {"last": "success", "repair_pending": False, "terminal": None}, False),
                ("length", "length", {"last": "failed", "repair_pending": True, "terminal": None}, True),
                ("mock", "completed", {"last": "success", "repair_pending": False, "terminal": None}, True))):
            with self.subTest(first=first_reply, rerun=rerun):
                self.ledger = self.dir / f"q40-{n}-ledger.txt"
                url, posts, _ = self.outcome_server(first_reply)
                first, policy = self.repair_decision(brief, f"q40-{n}-original")
                p = self.run_dispatch(brief, first, policy, url, f"q40-{n}-state")
                self.assertEqual(len(posts()), 1)
                self.assertEqual(p.returncode, 0 if cls == "completed" else 4, p.stdout + p.stderr)
                v = self.ledger_view()
                self.assertEqual((v.outcomes, v.unresolved), ({self.hash_of(first): cls}, []))
                self.assertEqual(self.watchdog_view(f"q40-{n}-state"), watchdog)
                if not rerun:
                    continue
                second, policy2 = self.repair_decision(brief, f"q40-{n}-again")
                p = self.run_dispatch(brief, second, policy2, url, f"q40-{n}-state")
                self.assertEqual((p.returncode, len(posts())), (0, 2), p.stdout + p.stderr)
                self.assertEqual(self.ledger_view().outcomes,
                                 {self.hash_of(first): cls, self.hash_of(second): "completed"})

    def test_q41_an_unrecognised_reply_leaves_the_task_unresolved(self):
        # rows: a truncated body, a complete 502 or 504, a 200 with a provider error, a finish_reason outside the
        # closed set ("stop" or absent, "length"), and (GPT on bd4bff0, F7) two different Content-Length fields, or a
        # chunked transfer beside a Content-Length: 1 -> 1, blocked (the single-length control is every "mock" row)
        brief = self.fix / "brief-general.json"
        for n, reply in enumerate(("truncated", "502", "504", "error200", "filter", "tools", "two-lengths",
                                   "length-and-chunked")):
            with self.subTest(reply=reply):
                self.ledger = self.dir / f"q41-{n}-ledger.txt"
                url, posts, _ = self.outcome_server(reply)
                first, policy = self.repair_decision(brief, f"q41-{n}-original")
                p = self.run_dispatch(brief, first, policy, url, f"q41-{n}-state")
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("the outcome is unknown", p.stdout)
                v = self.ledger_view()
                self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))
                self.assertEqual(len(v.consumed), 1)
                wd = self.watchdog_view(f"q41-{n}-state")
                self.assertFalse(wd["repair_pending"])
                self.assertIn("outcome unknown", wd["terminal"])
                second, policy2 = self.repair_decision(brief, f"q41-{n}-repair")
                p = self.run_dispatch(brief, second, policy2, url, f"q41-{n}-fresh")
                self.assertEqual(p.returncode, 3, p.stdout)
                self.assertIn("has an unresolved dispatch", p.stdout)
                self.assertEqual(len(posts()), 1)

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q42_crashes_around_the_completion_record(self):
        # rows: the child killed after it received the response, before its artifact (1 -> 1, blocked); the parent
        # killed after the artifact was saved, before the completion record (1 -> 1, blocked); the parent killed after
        # the completion record was made durable, before it reported (1 -> 2: a fresh decision is admitted)
        brief = self.fix / "brief-general.json"
        for n, (label, sends_after) in enumerate((("child killed after the response", 1),
                                                   ("parent killed before completion", 1),
                                                   ("parent killed after completion", 2))):
            with self.subTest(label):
                self.ledger = self.dir / f"q42-{n}-ledger.txt"
                url, posts, _ = self.outcome_server()
                first, policy = self.repair_decision(brief, f"q42-{n}-original")
                if n == 0:
                    t, rc, out = self.scripted_parent(f"q42-{n}", brief, first, policy, f"q42-{n}-state",
                                                      "kill-after-response", url=url)
                    self.assertIn("the outcome is unknown", out)
                else:
                    p = self.scripted_parent_process("before-completion" if n == 1 else "after-completion", brief,
                                                     first, policy, url, f"q42-{n}-state")
                    self.assertEqual(p.returncode, -9, p.stdout + p.stderr)
                self.assertEqual(len(posts()), 1)
                v = self.ledger_view()
                self.assertEqual(v.outcomes, {self.hash_of(first): "completed"} if n == 2 else {})
                second, policy2 = self.repair_decision(brief, f"q42-{n}-next")
                p = self.run_dispatch(brief, second, policy2, url, f"q42-{n}-restart")
                self.assertEqual(p.returncode, 0 if n == 2 else 3, p.stdout + p.stderr)
                if n < 2:  # blocked, no automatic reconcile: the refusal names the manual procedure
                    self.assertIn('"Recovering an unresolved dispatch" in hosts/grok/README.md', p.stdout)
                self.assertEqual(len(posts()), sends_after)

    def test_q43_two_fresh_decisions_after_a_release_admit_one(self):
        import subprocess
        self.ledger = self.dir / "q43-ledger.txt"
        url, posts, pause = self.outcome_server("mock", "hold")
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q43-original")
        self.assertEqual(self.run_dispatch(brief, first, policy, url, "q43-state").returncode, 0)
        self.assertEqual(self.ledger_view().unresolved, [])  # released
        fresh = [self.repair_decision(brief, f"q43-fresh-{i}") for i in range(2)]
        procs = [subprocess.Popen([sys.executable, str(DISPATCH), "--brief", str(brief), "--policy", str(pol),
                                   "--decision", str(dec), "--base-url", url, "--ledger", str(self.ledger),
                                   "--state-dir", str(self.dir / f"q43-fresh-state-{i}")],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for i, (dec, pol) in enumerate(fresh)]
        deadline = time.monotonic() + 30
        while all(p.poll() is None for p in procs):  # the admitted one is held at the server; the other is refused
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        self.assertTrue(pause.entered())  # the admitted one is held at the server (GPT on 8f6150e, F4)
        pause.release()
        codes = sorted(p.wait(timeout=60) for p in procs)
        self.assertEqual(codes, [0, 3])
        self.assertEqual(len(posts()), 2)
        v = self.ledger_view()
        self.assertEqual(sorted(v.outcomes.values()), ["completed", "completed"])
        self.assertEqual(len(v.reserved), 2)  # only one new admission

    def test_q44_a_completion_record_that_cannot_be_written_leaves_the_task_unresolved(self):
        from unittest import mock
        self.ledger = self.dir / "q44-ledger.txt"
        url, posts, _ = self.outcome_server()
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q44-original")
        D = _load(DISPATCH, "grok_dispatch_q44")
        real = D._append_line

        def append(path, line, fd):
            if line.startswith("outcome ") and " closed " not in line:
                raise OSError(28, "No space left on device")  # act q44/outcome-raise raise
            return real(path, line, fd)
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q44-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_append_line", append)])  # site q44/append act
        self.assertNotEqual(rc, 0, out)
        self.assertIn("its outcome could not be recorded", out)
        self.assertEqual((self.ledger_view().outcomes, self.ledger_view().unresolved), ({}, ["general-task"]))
        second, policy2 = self.repair_decision(brief, "q44-next")
        p = self.run_dispatch(brief, second, policy2, url, "q44-fresh")
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(len(posts()), 1)

        # GPT on 31ce96a, F1: the whole outcome line is written and then its flush fails. The line stays visible, but
        # it is not known to be durable (a later flush proves nothing: fsyncgate), so it must never release the task
        self.ledger = self.dir / "q44-flush-ledger.txt"
        first, policy = self.repair_decision(brief, "q44-flush-original")
        D = _load(DISPATCH, "grok_dispatch_q44_flush")
        real = D._append_line

        def written_then_flush_fails(path, line, fd):
            if line.startswith("outcome ") and " closed " not in line:
                os.write(fd, (line + "\n").encode())  # act q44/flush-write write
                raise OSError(5, "Input/output error")  # act q44/flush-raise raise -> return None
            return real(path, line, fd)
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q44-flush-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_append_line", written_then_flush_fails)])  # site q44/append-flush act
        self.assertNotEqual(rc, 0, out)
        self.assertIn("its outcome could not be recorded", out)
        auth = self.ledger.with_name(self.ledger.name + ".auth").read_text()
        self.assertIn(" completed 200 ", auth)  # the line is there, its flush failed
        before = len(posts())
        for state in ("q44-flush-retry", "q44-flush-retry-2"):  # every later admission stays blocked
            second, policy2 = self.repair_decision(brief, f"{state}-decision")
            p = self.run_dispatch(brief, second, policy2, url, state)
            self.assertEqual(p.returncode, 3, p.stdout)
            self.assertIn("job blocked", p.stdout)
        self.assertEqual(len(posts()), before)
        self.assertEqual(self.ledger_view().unresolved, ["general-task"])

        # GPT on bd4bff0, F6: the outcome is flushed, its marker is written and the marker's flush fails. The visible
        # marker admits the task again, so the parent must not claim it is blocked: what it prints must match what the
        # next admission does
        self.ledger = self.dir / "q44-marker-ledger.txt"
        first, policy = self.repair_decision(brief, "q44-marker-original")
        D = _load(DISPATCH, "grok_dispatch_q44_marker")
        real = D._append_line

        def marker_flush_fails(path, line, fd):
            if line.startswith("committed "):
                os.write(fd, (line + "\n").encode())  # act q44/marker-write write
                raise OSError(5, "Input/output error")  # act q44/marker-raise raise -> return None
            return real(path, line, fd)
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q44-marker-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_append_line", marker_flush_fails)])  # site q44/append-marker act
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn("no retry or repair is admitted", out)
        self.assertIn("the ledger now records it as completed", out)
        before = len(posts())
        second, policy2 = self.repair_decision(brief, "q44-marker-next")  # as printed: the task is admitted again
        p = self.run_dispatch(brief, second, policy2, url, "q44-marker-retry")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(posts()), before + 1)

        # GPT on ee48513, F1: the parent's own closure of an authorization no child used (the supervisor returns
        # without running the child) fails partway. Its report must say what the ledger then holds, as the response
        # path does: a committed closure admits a fresh decision; a closure not written, or written without its marker,
        # leaves the task blocked
        def no_child(name, f, real_load):
            m = real_load(name, f)
            if f == "route.py":
                m.supervise = lambda cmd, *a, **k: 1  # site q44/no-child act
            return m

        def closed_marker_fails(path, line, fd):
            if line.startswith("committed "):
                os.write(fd, (line + "\n").encode())  # act q44/closed-marker-write write
                raise OSError(5, "Input/output error")  # act q44/closed-marker-raise raise -> return None
            return real(path, line, fd)

        def closed_not_written(path, line, fd):
            if line.startswith("outcome ") and " closed " in line:
                raise OSError(28, "No space left on device")  # act q44/closed-not-written-raise raise
            return real(path, line, fd)

        def closed_flush_fails(path, line, fd):
            if line.startswith("outcome ") and " closed " in line:
                os.write(fd, (line + "\n").encode())  # act q44/closed-flush-write write
                raise OSError(5, "Input/output error")  # act q44/closed-flush-raise raise -> return None
            return real(path, line, fd)
        for n, (fault, admitted) in enumerate(((closed_marker_fails, True), (closed_not_written, False),
                                               (closed_flush_fails, False))):
            with self.subTest(closure=fault.__name__):
                self.ledger = self.dir / f"q44-closure-{n}-ledger.txt"
                first, policy = self.repair_decision(brief, f"q44-closure-{n}")
                D = _load(DISPATCH, "grok_dispatch_q44_closure")
                real = D._append_line
                real_load = D._load
                args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                        "--ledger", str(self.ledger), "--state-dir", str(self.dir / f"q44-closure-{n}-state")]
                before = len(posts())
                t, rc, out = self.run_parent(D, args, [
                    mock.patch.object(D, "_append_line", fault),  # site q44/append-closure act
                    mock.patch.object(D, "_load", lambda name, f: no_child(name, f, real_load))])  # site q44/load act
                self.assertFalse(t.is_alive())
                self.assertNotEqual(rc, 0, out)
                self.assertEqual(len(posts()), before)  # no child ran: nothing sent
                self.assertNotIn("could not be read", out)
                v = self.ledger_view()
                self.assertEqual(v.consumed, set())
                # GPT on 680fb49, F4: what the failed closure left in the auth ledger, line for line: a closure
                # written and committed (its marker's flush failed), written without its commit marker (its own flush
                # failed), or never written
                (nonce,) = [k for k, h in v.issued.items() if h == self.hash_of(first)]
                raw = self.ledger.with_name(self.ledger.name + ".auth").read_text().splitlines()
                closure = f"outcome {nonce} {self.hash_of(first)} general-task closed - - - - -"
                if fault is closed_marker_fails:
                    self.assertEqual(raw[-2:], [closure, f"committed {nonce}"])
                    self.assertEqual(v.uncommitted, [])
                elif fault is closed_flush_fails:
                    self.assertEqual(raw[-1], closure)
                    self.assertNotIn(f"committed {nonce}", raw)
                    self.assertEqual(v.uncommitted, [self.hash_of(first)])
                else:
                    self.assertEqual([line for line in raw if line.startswith(f"outcome {nonce} ")], [])
                    self.assertNotIn(f"committed {nonce}", raw)
                    self.assertEqual(v.uncommitted, [])
                if admitted:
                    self.assertEqual((v.outcomes, v.unresolved), ({self.hash_of(first): "closed"}, []))
                    self.assertIn("the ledger now records it as closed (closed: no child used the authorization, no "
                                  "request sent)", out)
                    self.assertIn("task general-task passes the ledger's job checks for a fresh decision", out)
                    self.assertNotIn("stays unresolved", out)
                else:
                    self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))
                    self.assertIn("the authorization could not be closed", out)
                    self.assertIn("no child used it, so no request was sent", out)
                    self.assertIn("task general-task stays unresolved", out)
                second, policy2 = self.repair_decision(brief, f"q44-closure-{n}-next")
                p = self.run_dispatch(brief, second, policy2, url, f"q44-closure-{n}-retry")
                if admitted:  # as printed: a fresh decision is admitted and sends
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertEqual(len(posts()), before + 1)
                else:
                    self.assertEqual(p.returncode, 3, p.stdout)
                    self.assertIn("job blocked", p.stdout)
                    self.assertEqual(len(posts()), before)

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q45_the_watchdogs_grant_never_admits_without_the_ledgers_record(self):
        # the child exits 7 (a complete, unverified response), so the supervisor grants its repair; the parent dies
        # before the completion record: the ledger has no outcome, and the repair is refused with nothing sent
        self.ledger = self.dir / "q45-ledger.txt"
        url, posts, _ = self.outcome_server("unmarked")
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q45-original")
        p = self.scripted_parent_process("before-completion", brief, first, policy, url, "q45-state")
        self.assertEqual(p.returncode, -9)
        self.assertEqual(self.watchdog_view("q45-state"), {"last": "failed", "repair_pending": True, "terminal": None})
        self.assertEqual(self.ledger_view().unresolved, ["general-task"])
        second, policy2 = self.repair_decision(brief, "q45-repair")
        p = self.run_dispatch(brief, second, policy2, url, "q45-state")
        self.assertEqual(p.returncode, 3, p.stdout)
        (nonce,) = self.ledger_view().consumed
        self.assertIn("outcome unknown — job blocked: task general-task has an unresolved dispatch", p.stdout)
        self.assertIn(f"(nonce {nonce})", p.stdout)
        self.assertEqual(len(posts()), 1)

    def test_q46_stale_contradictory_or_corrupt_outcome_records_fail_closed(self):
        D = _load(DISPATCH, "grok_dispatch_q46")
        h1, n1, n2 = "a1" * 32, "c3" * 16, "d4" * 16
        issued = f"issued {n1} {h1} {'e5' * 32}\n"
        # the good record describes a body classify() accepts (GPT on bd4bff0, F9: a 10-byte "completed" was accepted)
        body = json.dumps({"mock": True, "choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": "x"}}]}).encode()
        meta = {"status": 200, "content-length": str(len(body)), "received": len(body), "error": None}
        self.assertEqual(D.classify(meta, body)[0], "completed")
        L = str(len(body))
        ok = f"outcome {n1} {h1} {tj(h1)} completed 200 {D._sha(body)} {L} - -\n"
        cases = {  # label: auth ledger after its generation record
            "a completed length of 0": issued + f"consumed {n1}\n" + ok.replace(f" {L} - -", " 0 - -"),
            "a completed length of 10": issued + f"consumed {n1}\n" + ok.replace(f" {L} - -", " 10 - -"),
            "an unverified length of 10": issued + f"consumed {n1}\n" + ok.replace(
                " completed ", " unverified ").replace(f" {L} - -", " 10 - -"),
            "a length-class length of 39": issued + f"consumed {n1}\n" + ok.replace(
                " completed ", " length ").replace(f" {L} - -", " 39 - -"),
            "an outcome before its consumption": issued + ok,
            "an outcome recorded twice": issued + f"consumed {n1}\n" + ok + ok,
            "an outcome for a nonce never issued": issued + f"consumed {n1}\n" + ok.replace(n1, n2),
            "an outcome naming another task": issued + f"consumed {n1}\n" + ok.replace(tj(h1), "another-task"),
            "an outcome naming another decision": issued + f"consumed {n1}\n" + ok.replace(f" {h1} ", f" {'b2' * 32} "),
            "an unknown class": issued + f"consumed {n1}\n" + ok.replace(" completed ", " delivered "),
            "a closed outcome with a status": issued + ok.replace("completed 200", "closed 200"),
            "a status other than 200": issued + f"consumed {n1}\n" + ok.replace(" 200 ", " 502 "),
            "a short digest": issued + f"consumed {n1}\n" + ok.replace(D._sha(body), D._sha(body)[:62]),
            "a length with a leading zero": issued + f"consumed {n1}\n" + ok.replace(f" {L} - -", f" 0{L} - -"),
            "a cost in mock mode": issued + f"consumed {n1}\n" + ok.replace(" - -\n", " - 0.01\n"),
            "a consumption after the outcome": issued + ok.replace(f"completed 200 {D._sha(body)} {L}",
                                                                   "closed - - -") + f"consumed {n1}\n",
            "a missing field": issued + f"consumed {n1}\n" + ok.replace(" - -\n", " -\n"),
        }
        for n, (label, auth_text) in enumerate(cases.items()):
            with self.subTest(label):
                ledger = self.dir / f"q46-{n}.txt"
                auth = write_pair(ledger, R(h1) + "\n", auth_text)
                before = (ledger.read_bytes(), auth.read_bytes())
                with self.assertRaises(OSError):
                    D._reserve(ledger, "9" * 64, tj("9" * 64))
                self.assertEqual((ledger.read_bytes(), auth.read_bytes()), before)
        for cls, minimal in D.MIN_RESPONSE_BODIES.items():  # each minimum is a body classify() takes for its class
            data = json.dumps(minimal, separators=(",", ":")).encode()
            self.assertEqual(len(data), D.MIN_RESPONSE_BYTES[cls])
            self.assertEqual(D.classify({"status": 200, "content-length": str(len(data)), "received": len(data),
                                         "error": None}, data)[0], cls)
        good = self.dir / "q46-good.txt"  # control: the same records, in order, are admitted
        write_pair(good, R(h1) + "\n", issued + f"consumed {n1}\n" + ok + f"committed {n1}\n")
        self.assertTrue(D._reserve(good, "9" * 64, tj("9" * 64)))
        self.assertTrue(D._reserve(good, "8" * 64, tj(h1)))  # and the resolved task is released
        h2 = "b2" * 32  # a second dispatch, of another task
        issued2 = f"issued {n2} {h2} {'e5' * 32}\n"
        # control (GPT on bd4bff0, F5): an orphan outcome followed by other activity is read, and stays unresolved
        busy = self.dir / "q46-orphan-then-activity.txt"
        ok2 = ok.replace(n1, n2).replace(f" {h1} {tj(h1)} ", f" {h2} {tj(h2)} ")
        write_pair(busy, R(h1) + "\n" + R(h2) + "\n",
                   issued + f"consumed {n1}\n" + ok + issued2 + f"consumed {n2}\n" + ok2 + f"committed {n2}\n")
        self.assertTrue(D._reserve(busy, "7" * 64, tj(h2)))  # the committed one is released
        with self.assertRaisesRegex(OSError, "commit marker is missing"):
            D._reserve(busy, "6" * 64, tj(h1))  # the orphan's task is not
        # GPT on 31ce96a, F1: an outcome without its commit marker never releases its task
        pending = self.dir / "q46-uncommitted.txt"
        write_pair(pending, R(h1) + "\n", issued + f"consumed {n1}\n" + ok)
        self.assertTrue(D._reserve(pending, "9" * 64, tj("9" * 64)))  # another task is admitted
        with self.assertRaisesRegex(OSError, "commit marker is missing"):
            D._reserve(pending, "8" * 64, tj(h1))
        for n, (label, auth_text) in enumerate({  # and a marker that this dispatcher would not write fails closed
                "a marker before its outcome": issued + f"consumed {n1}\ncommitted {n1}\n" + ok,
                "a marker twice": issued + f"consumed {n1}\n" + ok + f"committed {n1}\ncommitted {n1}\n",
                "a marker for another nonce": issued + f"consumed {n1}\n" + ok + f"committed {'d4' * 16}\n",
                # GPT on bd4bff0, F5: the writer holds both locks across an outcome and its marker, so a marker
                # follows its own outcome at once; one after other records was never written there
                "a marker after other records": issued + f"consumed {n1}\n" + ok + issued2 + f"committed {n1}\n",
                }.items()):
            with self.subTest(label):
                ledger = self.dir / f"q46-marker-{n}.txt"
                write_pair(ledger, R(h1) + "\n" + R(h2) + "\n", auth_text)
                with self.assertRaisesRegex(OSError, "did not write"):
                    D._reserve(ledger, "9" * 64, tj("9" * 64))

    def test_q47_the_repair_allowance_is_counted_since_the_last_completed_outcome(self):
        D = _load(DISPATCH, "grok_dispatch_q47")
        task = "allowance-task"

        def pair(classes):
            ledger = self.dir / f"q47-{abs(hash(tuple(classes)))}.txt"
            led, auth = "", ""
            for i, cls in enumerate(classes):
                h, n = f"{i + 1:x}" * 64, f"{i + 1:x}" * 32
                led += f"{h} {task}\n"
                auth += f"issued {n} {h} {'e5' * 32}\n"
                if cls == "closed":
                    auth += f"outcome {n} {h} {task} closed - - - - -\ncommitted {n}\n"
                else:
                    auth += f"consumed {n}\noutcome {n} {h} {task} {cls} 200 {'f6' * 32} 120 - -\ncommitted {n}\n"
            write_pair(ledger, led, auth)
            return ledger
        for classes, admitted in ((["closed"], True), (["unverified"], True), (["length"], True),
                                  (["closed", "unverified"], False), (["unverified", "length"], False),
                                  (["unverified", "unverified", "completed"], True),
                                  (["completed", "unverified"], True), (["completed", "unverified", "closed"], False)):
            with self.subTest(classes=classes):
                ledger = pair(classes)
                if admitted:
                    self.assertTrue(D._reserve(ledger, "a" * 64, task))
                else:
                    with self.assertRaisesRegex(OSError, "has used its repair allowance"):
                        D._reserve(ledger, "a" * 64, task)

    def test_q48_an_unresolved_dispatch_keeps_its_claim_on_the_ledger(self):
        # a stub for #187's retained spend reservation: until its outcome is recorded, an unresolved dispatch keeps
        # the room its outcome record needs, so a new admission cannot take it
        from unittest import mock
        D = _load(DISPATCH, "grok_dispatch_q48")
        h1, n1 = "a1" * 32, "c3" * 16
        ledger = self.dir / "q48.txt"
        auth = write_pair(ledger, R(h1) + "\n", f"issued {n1} {h1} {'e5' * 32}\nconsumed {n1}\n")
        resolution = D.OUTCOME_LINE_BYTES + D.COMMITTED_LINE_BYTES
        need = auth.stat().st_size + resolution + 170 + 42 + resolution
        with mock.patch.object(D, "LEDGER_MAX_BYTES", need - 1):  # site q48/bound-short act
            with self.assertRaisesRegex(OSError, "is full for new dispatches"):
                D._reserve(ledger, "9" * 64, tj("9" * 64))
        with mock.patch.object(D, "LEDGER_MAX_BYTES", need):  # site q48/bound act
            self.assertEqual(D.LEDGER_MAX_BYTES, need)  # exactly the room it needs (GPT on 8f6150e, F2)
            self.assertTrue(D._reserve(ledger, "9" * 64, tj("9" * 64)))

    def test_q49_a_consumption_and_the_parents_closure_never_both_win(self):
        # the child consuming its authorization at the moment the parent closes it: they are serialized by the pair
        # lock, exactly one wins, and when the child wins the parent writes no "closed"
        import threading
        D = _load(DISPATCH, "grok_dispatch_q49")
        h = "a1" * 32
        wins = {"child": 0, "parent": 0}
        for trial in range(30):
            ledger = self.dir / f"q49-{trial}.txt"
            g = D._reserve(ledger, h, tj(h))
            nonce, auth_sha = f"{trial:032x}", "e5" * 32
            D._record_issued(ledger, g, nonce, h, auth_sha)
            start, res = threading.Barrier(2), {}

            def child():
                start.wait()
                res["child"] = D._consume(ledger, g, nonce, h, auth_sha)

            def parent():
                start.wait()
                res["parent"] = D._record_outcome(ledger, g, nonce, h, auth_sha, "closed")
            ts = [threading.Thread(target=child), threading.Thread(target=parent)]
            for th in ts:
                th.start()
            for th in ts:
                th.join(30)
            auth = ledger.with_name(ledger.name + ".auth").read_text()
            consumed, closed = res["child"] is None, res["parent"] is True
            self.assertNotEqual(consumed, closed, (res, auth))  # exactly one wins
            if consumed:
                self.assertIn(f"consumed {nonce}\n", auth)
                self.assertNotIn(f"outcome {nonce}", auth)  # the parent wrote no "closed"
                wins["child"] += 1
            else:
                self.assertEqual(res["child"], "authorization closed (its dispatch stopped before any request)")
                self.assertNotIn(f"consumed {nonce}", auth)
                wins["parent"] += 1
        self.assertEqual(sum(wins.values()), 30)

    def test_q50_an_error_inside_a_choice_or_a_choice_count_other_than_one_blocks(self):
        # the coordinator on 31ce96a: classify() read only a top-level "error" and only choices[0], so a 200 whose only
        # choice carried an error, or whose second choice did, was "completed" and released the task id
        brief = self.fix / "brief-general.json"
        for n, reply in enumerate(("choice-error", "choice-error-unfinished", "two-choices", "no-choices",
                                   "finish-error", "message-error", "role-user")):
            with self.subTest(reply=reply):
                self.ledger = self.dir / f"q50-{n}-ledger.txt"
                url, posts, _ = self.outcome_server(reply)
                first, policy = self.repair_decision(brief, f"q50-{n}-original")
                p = self.run_dispatch(brief, first, policy, url, f"q50-{n}-state")
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("the outcome is unknown", p.stdout)
                self.assertEqual(len(posts()), 1)
                v = self.ledger_view()
                self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))  # held, no outcome record
                self.assertIn("outcome unknown", self.watchdog_view(f"q50-{n}-state")["terminal"])
                second, policy2 = self.repair_decision(brief, f"q50-{n}-repair")
                p = self.run_dispatch(brief, second, policy2, url, f"q50-{n}-fresh")
                self.assertEqual(p.returncode, 3, p.stdout)
                self.assertEqual(len(posts()), 1)
        # and classify() itself, on the same bodies: none is a terminal class
        D = _load(DISPATCH, "grok_dispatch_q50")
        ok = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "x"}}
        bodies = {"an error in the only choice": [dict(ok, error={"code": 502})],
                  "an error in a choice without finish_reason": [{"index": 0, "message": ok["message"],
                                                                  "error": {"code": 502}}],
                  "a second choice with an error": [ok, dict(ok, index=1, error={"code": 502})],
                  "two clean choices": [ok, dict(ok, index=1)],
                  "no choices": [], "finish_reason error": [dict(ok, finish_reason="error")],
                  "choices not a list": {"0": ok},
                  # GPT on bd4bff0, F1: an error in the message object, or a role other than the assistant's
                  "an error in the message": [dict(ok, message=dict(ok["message"], error={"code": 500}))],
                  "a user message": [dict(ok, message=dict(ok["message"], role="user"))],
                  "a message that is not an object": [dict(ok, message="x")]}
        for label, choices in bodies.items():
            with self.subTest(body=label):
                data = json.dumps({"mock": True, "choices": choices}).encode()
                meta = {"status": 200, "content-length": str(len(data)), "received": len(data), "error": None}
                self.assertIsNone(D.classify(meta, data)[0])
        no_role = dict(ok, message={"content": "x"})  # control: a message without a role is still the assistant's
        data = json.dumps({"mock": True, "choices": [no_role]}).encode()
        self.assertEqual(D.classify({"status": 200, "content-length": str(len(data)), "received": len(data),
                                     "error": None}, data)[0], "completed")
        data = json.dumps({"mock": True, "choices": [ok]}).encode()  # control: one clean choice is complete
        self.assertEqual(D.classify({"status": 200, "content-length": str(len(data)), "received": len(data),
                                     "error": None}, data)[0], "completed")

    def test_q51_response_files_whose_publication_failed_record_no_outcome(self):
        # GPT on 31ce96a, F2: the child wrote both response files, then the flush of their directory failed, and it
        # exited SEND_UNRESOLVED; the parent read the complete-looking files, recorded "completed" and exited 0
        self.ledger = self.dir / "q51-ledger.txt"
        url, posts, _ = self.outcome_server()
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q51-original")
        t, rc, out = self.scripted_parent("q51", brief, first, policy, "q51-state", "fail-dir-flush", url=url)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(posts()), 1)
        (priv,) = (self.dir / "q51-state").glob("dispatch-*")
        self.assertTrue((priv / "response.json").exists() and (priv / "response-meta.json").exists())
        self.assertNotEqual(rc, 0, out)
        self.assertIn("the outcome is unknown", out)
        self.assertNotIn("Response (MOCK)", out)
        v = self.ledger_view()
        self.assertEqual((v.outcomes, v.uncommitted, v.unresolved), ({}, [], ["general-task"]))
        self.assertIn("outcome unknown", self.watchdog_view("q51-state")["terminal"])
        second, policy2 = self.repair_decision(brief, "q51-repair")
        p = self.run_dispatch(brief, second, policy2, url, "q51-fresh")
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(len(posts()), 1)

    def test_q52_an_explicit_null_finish_reason_or_a_deep_body_blocks(self):
        # GPT on 31ce96a, F3: an explicit "finish_reason": null was taken as absent (completed), and a deeply nested
        # body under the byte cap raised RecursionError in the child and the parent instead of being unresolved
        D = _load(DISPATCH, "grok_dispatch_q52")
        ok = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "x"}}

        def classify(body: bytes):
            meta = {"status": 200, "content-length": str(len(body)), "received": len(body), "error": None}
            return D.classify(meta, body)[0]
        omitted = {k: v for k, v in ok.items() if k != "finish_reason"}
        self.assertEqual(classify(json.dumps({"mock": True, "choices": [omitted]}).encode()), "completed")  # absent: ok
        self.assertIsNone(classify(json.dumps({"mock": True, "choices": [dict(ok, finish_reason=None)]}).encode()))
        deep = b'{"mock": true, "choices": ' + b"[" * 200000 + b"]" * 200000 + b"}"
        self.assertLess(len(deep), D.RESPONSE_MAX_BYTES)
        self.assertIsNone(classify(deep))  # no RecursionError
        brief = self.fix / "brief-general.json"
        for n, (reply, sends, released) in enumerate((("no-finish", 1, True), ("null-finish", 1, False),
                                                       ("deep", 1, False))):
            with self.subTest(reply=reply):
                self.ledger = self.dir / f"q52-{n}-ledger.txt"
                url, posts, _ = self.outcome_server(reply)
                first, policy = self.repair_decision(brief, f"q52-{n}-original")
                p = self.run_dispatch(brief, first, policy, url, f"q52-{n}-state")
                self.assertNotIn("Traceback", p.stdout + p.stderr)
                self.assertEqual(len(posts()), sends)
                v = self.ledger_view()
                if released:
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertEqual(v.unresolved, [])
                else:
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn("the outcome is unknown", p.stdout)
                    self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))

    def test_q53_a_bare_constant_or_a_duplicate_member_is_malformed(self):
        # GPT on bd4bff0, F2: json.loads accepted NaN and Infinity, and kept the last of two members with one name, so a
        # duplicated finish_reason could hide an explicit null; the raw bytes are tested, as a dict cannot hold either
        D = _load(DISPATCH, "grok_dispatch_q53")
        for name, body in RAW_REPLIES.items():
            with self.subTest(body=name):
                meta = {"status": 200, "content-length": str(len(body)), "received": len(body), "error": None}
                self.assertIsNone(D.classify(meta, body)[0])
        clean = b'{"mock": true, "choices": [{"index": 0, "finish_reason": "stop", ' + _MSG + b'}]}'
        meta = {"status": 200, "content-length": str(len(clean)), "received": len(clean), "error": None}
        self.assertEqual(D.classify(meta, clean)[0], "completed")  # control: the same reply without them
        brief = self.fix / "brief-general.json"
        for n, reply in enumerate(("nan", "duplicate-finish")):
            with self.subTest(reply=reply):
                self.ledger = self.dir / f"q53-{n}-ledger.txt"
                url, posts, _ = self.outcome_server(reply)
                first, policy = self.repair_decision(brief, f"q53-{n}-original")
                p = self.run_dispatch(brief, first, policy, url, f"q53-{n}-state")
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("the outcome is unknown", p.stdout)
                v = self.ledger_view()
                self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))
                second, policy2 = self.repair_decision(brief, f"q53-{n}-repair")
                self.assertEqual(self.run_dispatch(brief, second, policy2, url, f"q53-{n}-fresh").returncode, 3)
                self.assertEqual(len(posts()), 1)

    def test_q54_the_child_and_the_parent_share_one_completion_point(self):
        # GPT on bd4bff0, F4: with only the final directory flush failing, after the completion signal was readable,
        # the child exited 5 (unknown) while the parent recorded "completed" and exited 0. The completion point is now
        # one rule for both: the completion signal is there and matches both files
        brief = self.fix / "brief-general.json"
        for n, (mode, complete) in enumerate((("fail-final-dir-flush", True), ("marker-flush-fails", True),
                                              ("marker-write-fails", False), ("marker-torn", False))):
            with self.subTest(mode=mode):
                self.ledger = self.dir / f"q54-{n}-ledger.txt"
                url, posts, _ = self.outcome_server()
                first, policy = self.repair_decision(brief, f"q54-{n}-original")
                t, rc, out = self.scripted_parent(f"q54-{n}", brief, first, policy, f"q54-{n}-state", mode, url=url)
                self.assertFalse(t.is_alive())
                self.assertEqual(len(posts()), 1)
                wd, v = self.watchdog_view(f"q54-{n}-state"), self.ledger_view()
                # what the completion signal's write left (GPT on 680fb49, F2): whole, torn or never made
                found = list((self.dir / f"q54-{n}-state").glob("dispatch-*/response-evidence.json"))
                if mode == "marker-write-fails":
                    self.assertEqual(found, [])
                else:
                    self.assertEqual(len(found), 1, found)
                    data = found[0].read_bytes()
                    if mode == "marker-torn":
                        self.assertTrue(data)
                        with self.assertRaises(ValueError):
                            json.loads(data)
                    else:
                        self.assertEqual(sorted(json.loads(data)),
                                         ["authorization-sha256", "meta-sha256", "nonce", "response-sha256"])
                if complete:  # both sides: completed
                    self.assertEqual((rc, wd["last"], wd["terminal"]), (0, "success", None), out)
                    self.assertEqual((v.outcomes, v.unresolved), ({self.hash_of(first): "completed"}, []))
                else:  # both sides: unresolved
                    self.assertNotEqual(rc, 0, out)
                    self.assertIn("the outcome is unknown", out)
                    self.assertIn("outcome unknown", wd["terminal"])
                    self.assertEqual((v.outcomes, v.unresolved), ({}, ["general-task"]))

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q55_a_childs_closure_without_its_note_is_not_reported_as_an_unused_handoff(self):
        # GPT on bd4bff0, F10: the child consumed, committed its closure, then stopped before writing its refusal
        # note; the parent found the closure and reported "no child used the authorization", though the ledger holds
        # the consumption
        self.ledger = self.dir / "q55-ledger.txt"
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q55-original")
        t, rc, out = self.scripted_parent("q55", brief, first, policy, "q55-state", "refuse-then-stop")
        self.assertFalse(t.is_alive())
        # GPT on 5a92f77, F2: the stub must have killed the child where intended, not failed some other way
        self.assertEqual(self.fired, ["refuse-then-stop inputs changed",
                                      "refuse-then-stop SIGKILL before the refusal note"])
        self.assertIn("the command exited -9", self.watchdog_view("q55-state")["terminal"] or "")
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn("no child used the authorization", out)
        self.assertIn("the child that used the authorization closed it before sending", out)
        v = self.ledger_view()
        self.assertEqual(len(v.consumed), 1)
        self.assertEqual(v.outcomes, {self.hash_of(first): "closed"})
        self.assertEqual(self.mock.requests(), [])

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q56_a_committed_outcome_is_reported_with_the_ledgers_own_admission_verdict(self):
        # GPT on ee48513, F2: after a marker-flush error the parent said the task "is admitted again" whenever the
        # outcome was committed, but the job checks also count the repair allowance: an unverified first send and an
        # unverified repair leave the task refused, whatever the parent printed
        from unittest import mock
        self.ledger = self.dir / "q56-ledger.txt"
        url, posts, _ = self.outcome_server("unmarked", "unmarked")
        brief = self.fix / "brief-general.json"
        first, policy = self.repair_decision(brief, "q56-original")
        p = self.run_dispatch(brief, first, policy, url, "q56-state")
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)  # unverified, recorded
        second, policy2 = self.repair_decision(brief, "q56-repair")
        D = _load(DISPATCH, "grok_dispatch_q56")
        real = D._append_line

        def marker_flush_fails(path, line, fd):
            if line.startswith("committed "):
                os.write(fd, (line + "\n").encode())  # act q56/marker-write write
                raise OSError(5, "Input/output error")  # act q56/marker-raise raise -> return None
            return real(path, line, fd)
        args = ["--brief", str(brief), "--policy", str(policy2), "--decision", str(second), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q56-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_append_line", marker_flush_fails)])  # site q56/append act
        self.assertFalse(t.is_alive())
        self.assertNotEqual(rc, 0, out)
        self.assertEqual(len(posts()), 2)
        self.assertEqual(self.ledger_view().outcomes, {self.hash_of(first): "unverified",
                                                       self.hash_of(second): "unverified"})
        self.assertIn("the ledger now records it as unverified", out)
        self.assertNotIn("is admitted again", out)
        self.assertIn("is not admitted again: task general-task has used its repair allowance", out)
        third, policy3 = self.repair_decision(brief, "q56-third")  # as printed: refused, from a fresh state dir too
        p = self.run_dispatch(brief, third, policy3, url, "q56-fresh-state")
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertIn("has used its repair allowance", p.stdout)
        self.assertEqual(len(posts()), 2)

        # the pair cannot be read again after the failure: the report claims neither a resolution nor an unresolved
        # task, and says to check the ledger
        self.ledger = self.dir / "q56-unreadable-ledger.txt"
        url, posts, _ = self.outcome_server("mock")
        first, policy = self.repair_decision(brief, "q56-unreadable")
        D = _load(DISPATCH, "grok_dispatch_q56_unreadable")
        real_append, real_read = D._append_line, D._read_pair
        failed = []

        def marker_fails(path, line, fd):
            if line.startswith("committed "):
                failed.append(line)
                os.write(fd, (line + "\n").encode())  # act q56/unreadable-marker-write write
                raise OSError(5, "Input/output error")  # act q56/unreadable-marker-raise raise -> return None
            return real_append(path, line, fd)

        def read_pair(*a, **k):
            if failed:
                raise OSError(5, "Input/output error (read)")  # act q56/unreadable-read-raise raise
            return real_read(*a, **k)
        args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url", url,
                "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q56-unreadable-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_append_line", marker_fails),  # site q56/append-unreadable act
                                               mock.patch.object(D, "_read_pair", read_pair)])  # site q56/read-pair act
        self.assertNotEqual(rc, 0, out)
        self.assertNotIn("stays unresolved", out)
        self.assertNotIn("is admitted again", out)
        self.assertIn("the ledger cannot be read again", out)
        self.assertIn("check the ledger before any retry", out)
        (nonce,) = [k for k, h in self.ledger_view().issued.items() if h == self.hash_of(first)]
        raw = self.ledger.with_name(self.ledger.name + ".auth").read_text().splitlines()
        self.assertEqual(raw[-1], f"committed {nonce}")  # the marker was written before its flush failed (GPT on 680fb49)

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q57_a_malformed_handoff_file_is_reported_as_an_unknown_outcome_without_a_traceback(self):
        # GPT on 2a5f51f, 2: auth.json with {"nonce": []} reached _record_outcome, whose dictionary lookup raised
        # TypeError past the OSError handler: a traceback, no instruction to check the ledger. Every value the parent
        # reads from its hand-off files is now checked before use; a file nested past the decoder's limit too
        from unittest import mock
        brief = self.fix / "brief-general.json"
        cases = {  # label: (file, bytes written while no child runs, what the parent reports)
            "a list as the nonce": ("auth.json", b'{"nonce": []}', "the authorization could not be read"),
            "a number as the nonce": ("auth.json", b'{"nonce": 7}', "the authorization could not be read"),
            "a nonce of another form": ("auth.json", b'{"nonce": "not-hex"}', "the authorization could not be read"),
            "another hand-off's nonce": ("auth.json", b'{"nonce": "' + b"a" * 32 + b'"}',
                                         "the authorization could not be read"),
            "not an object": ("auth.json", b"[1, 2]", "the authorization could not be read"),
            "nested past the decoder's limit": ("auth.json", b"[" * 60000, "the authorization could not be read"),
            "a refusal note nested past the decoder's limit": ("child-refusal.json", b"[" * 60000,
                                                              "its refusal record is unreadable"),
        }
        for n, (label, (name, data, expect)) in enumerate(cases.items()):
            with self.subTest(label):
                self.ledger = self.dir / f"q57-{n}-ledger.txt"
                auth_ledger = self.ledger.with_name(self.ledger.name + ".auth")
                first, policy = self.repair_decision(brief, f"q57-{n}")
                D = _load(DISPATCH, "grok_dispatch_q57")
                real_load = D._load
                seen = {}

                def no_child(cmd, *a, **k):  # the supervisor runs no child; the hand-off file is replaced meanwhile
                    auth = Path(cmd[-1])
                    target = auth.parent / (D.REFUSAL_FILE if name == "child-refusal.json" else name)
                    if target.exists():  # act-block q57/replace composite
                        target.unlink()
                    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    os.write(fd, data)  # act q57/write write
                    os.close(fd)  # act-end q57/replace
                    seen["written"] = target.read_bytes()
                    seen["auth ledger"] = auth_ledger.read_bytes()
                    return 1

                def load(mod, f):
                    m = real_load(mod, f)
                    if f == "route.py":
                        m.supervise = no_child  # site q57/supervise act
                    return m
                args = ["--brief", str(brief), "--policy", str(policy), "--decision", str(first), "--base-url",
                        self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / f"q57-{n}-state")]
                before = len(self.mock.requests())
                t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site q57/load act
                self.assertFalse(t.is_alive())
                self.assertIsNotNone(rc, "the parent raised instead of reporting")
                self.assertIn("written", seen, "the supervisor was replaced: it replaced the hand-off file")
                self.assertEqual(seen["written"], data)  # the declared bytes were there (GPT on 680fb49)
                self.assertNotEqual(rc, 0, out)
                self.assertIn(expect, out)
                self.assertEqual(len(self.mock.requests()), before)
                if name == "auth.json":  # nothing written to the ledger after the hand-off file was replaced
                    self.assertIn("the outcome is unknown", out)
                    self.assertIn("check the ledger before any retry", out)
                    self.assertEqual(auth_ledger.read_bytes(), seen["auth ledger"])
                else:  # the parent closed the authorization no child used, and reports the unreadable note
                    self.assertEqual(self.ledger_view().outcomes, {self.hash_of(first): "closed"})
        # the child's own read of an auth.json nested past the decoder's limit is a refusal, not a traceback
        D = _load(DISPATCH, "grok_dispatch_q57_child")
        priv = self.dir / "q57-child" / f"dispatch-{'b' * 32}"
        priv.mkdir(parents=True, mode=0o700)
        os.chmod(priv, 0o700)
        fd = os.open(priv / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"[" * 60000)
        os.close(fd)
        *_, why, consumed = D.child_verify(priv / "auth.json")
        # Python 3.15 reads 60000 levels, and refuses the file for what it is: not JSON
        self.assertRegex(why, "^authorization unusable: (RecursionError|JSONDecodeError)")
        self.assertFalse(consumed)

    def two_handoffs(self, label: str):
        """(D, auths, decs, briefs): two issued hand-offs, a (general-task) and b (read-only-task), for two task ids in
        one ledger pair (self.ledger)."""
        D = _load(DISPATCH, "grok_dispatch")
        base = json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8"))
        briefs, decs, auths = {}, {}, {}
        for n in ("a", "b"):
            briefs[n] = self.write(f"{label}-{n}.json", dict(base, objective=base["objective"] + f" ({label} {n})",
                                                             taskId={"a": "general-task", "b": "read-only-task"}[n]))
            decs[n] = self.decision_for(briefs[n])
            dec = json.loads(decs[n].read_text(encoding="utf-8"))
            gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
            self.assertTrue(gen)
            args = SimpleNamespace(real_openrouter=False, base_url=self.mock.url, brief=briefs[n], policy=self.policy,
                                   decision=decs[n], ledger=self.ledger, state_dir=self.dir / f"{label}-state-{n}")
            auths[n] = D.issue(args, dec, D.payload_for(json.loads(briefs[n].read_text(encoding="utf-8")), dec),
                               None, generation=gen).auth
        return D, auths, decs, briefs

    def refuse_after_consumption_with(self, D, auths, briefs, replacement):
        """Hand-off b is consumed (its child's request outstanding); then a's child consumes its own authorization and
        refuses (its brief changed after the parent's check), and a's auth.json is replaced with replacement (bytes,
        or None to remove it) between that check and the refusal's handling. (rc, b's nonce, a's refusal note)."""
        from unittest import mock
        b_bytes = auths["b"].read_bytes()
        bd = json.loads(b_bytes)
        self.assertIsNone(D._consume(self.ledger, bd["ledger-generation"], bd["nonce"], bd["decision-sha256"],
                                     D._sha(b_bytes), []))
        briefs["a"].write_text(briefs["a"].read_text(encoding="utf-8") + " ", encoding="utf-8")  # no-act: a's brief changed after the parent's check
        real, after = D.child_verify, []

        def verify_then_replace(path):
            r = real(path)
            path.unlink()  # act-block refuse_after_consumption_with/replace composite
            if replacement is not None:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.write(fd, replacement)  # act refuse_after_consumption_with/write write
                os.close(fd)  # act-end refuse_after_consumption_with/replace
            after.append(path.read_bytes() if os.path.lexists(path) else None)  # what the act left at the path
            return r
        import io
        with mock.patch.object(D, "child_verify", verify_then_replace), mock.patch.object(sys, "stderr", io.StringIO()):  # site refuse_after_consumption_with/verify act; site refuse_after_consumption_with/stderr instrument
            rc = D.send_child(["--send-child", str(auths["a"])])
        # GPT on 680fb49, F3: the declared replacement (its bytes, or no file at all) was made, once
        self.assertEqual(after, [replacement])
        note = json.loads((auths["a"].parent / D.REFUSAL_FILE).read_text())["refused-in-child"]
        return rc, bd["nonce"], note

    def test_q58_a_refusing_child_closes_only_the_authorization_it_consumed(self):
        # GPT on e7a606e, F1 (P1): after consuming its own authorization and refusing, the child read auth.json again
        # and closed whatever authorization that second read named, as its own (consumed_here). With a's file replaced
        # by b's genuine authorization (b consumed, its request outstanding), a recorded "closed" for b: b's task was
        # released for a repair while its delivery is unknown, and a stayed unresolved
        self.ledger = self.dir / "q58-ledger.txt"
        D, auths, decs, briefs = self.two_handoffs("q58")
        rc, b_nonce, note = self.refuse_after_consumption_with(D, auths, briefs, auths["b"].read_bytes())
        self.assertIn("brief or policy changed", note)  # a's own refusal, kept
        self.assertEqual(rc, D.CLOSED_BEFORE_SEND)
        v = self.ledger_view()
        self.assertEqual(v.outcomes, {self.hash_of(decs["a"]): "closed"})  # a's own closure, nothing for b
        self.assertNotIn(f"outcome {b_nonce} ", self.ledger.with_name(self.ledger.name + ".auth").read_text())
        self.assertEqual(v.unresolved, ["read-only-task"])  # b's outstanding dispatch keeps its task blocked
        with self.assertRaisesRegex(OSError, "outcome unknown — job blocked: task read-only-task"):
            D._reserve(self.ledger, "c" * 64, "read-only-task")
        self.assertEqual(self.mock.requests(), [])

    def test_q59_a_refusal_after_consumption_survives_an_unreadable_replacement(self):
        # GPT on e7a606e, F2: the refusal's second decode of auth.json caught no RecursionError, so over-nested
        # replacement bytes raised before the refusal note was written. The fix of F1 removes that read (9c3ef38);
        # these pin it: the original reason survives, nothing is sent, and the exit matches the recorded closure
        for n, (label, replacement) in enumerate((("nested past the decoder's limit", b"[" * 16384),
                                                  ("not UTF-8", b"\xff\xfe{"), ("removed", None))):
            with self.subTest(label):
                self.ledger = self.dir / f"q59-{n}-ledger.txt"
                D, auths, decs, briefs = self.two_handoffs(f"q59-{n}")
                rc, b_nonce, note = self.refuse_after_consumption_with(D, auths, briefs, replacement)
                self.assertIn("brief or policy changed", note)
                self.assertEqual(self.ledger_view().outcomes, {self.hash_of(decs["a"]): "closed"})
                self.assertEqual(rc, D.CLOSED_BEFORE_SEND)  # the closure is recorded, and the exit says so
                self.assertEqual(self.mock.requests(), [])

    def issued_elsewhere(self, D, label: str, task: str) -> Path:
        """Another hand-off issued and consumed in self.ledger for task (its child's request outstanding): its auth.json."""
        base = json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8"))
        brief = self.write(f"{label}.json", dict(base, objective=base["objective"] + f" ({label})", taskId=task))
        decision = self.decision_for(brief)
        dec = json.loads(decision.read_text(encoding="utf-8"))
        gen = D._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
        self.assertTrue(gen)
        state = self.dir / f"{label}-state"
        args = SimpleNamespace(real_openrouter=False, base_url=self.mock.url, brief=brief, policy=self.policy,
                               decision=decision, ledger=self.ledger, state_dir=state)
        D.issue(args, dec, D.payload_for(json.loads(brief.read_text(encoding="utf-8")), dec), None, generation=gen)
        (auth,) = state.glob("dispatch-*/auth.json")
        b = auth.read_bytes()
        bd = json.loads(b)
        self.assertIsNone(D._consume(self.ledger, bd["ledger-generation"], bd["nonce"], bd["decision-sha256"],
                                     D._sha(b), []))
        return auth

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q60_the_parent_reports_a_childs_closure_whatever_became_of_the_authorization_file(self):
        # GPT on 8a8320f, F2: the parent read auth.json again after the child had consumed it, closed it and written
        # its refusal note. Removed, over-nested or another hand-off's: "the outcome is unknown"; rewritten with one
        # trailing space (same nonce, another digest): the reason, then "stays unresolved", although the closure was
        # committed. The parent now keeps the identity it issued and only notices that the file changed
        from unittest import mock
        import io
        brief = self.fix / "brief-general.json"
        # GPT on 5a92f77, F1: the report must stay read-only also when the pair is gone: with both ledger files moved
        # aside together (recovery), the snapshot's lock must not recreate either name
        for n, label in enumerate(("removed", "nested past the decoder's limit", "another hand-off's", "one space more",
                                   "removed, the pair moved aside")):
            with self.subTest(label):
                self.ledger = self.dir / f"q60-{n}-ledger.txt"
                b_auth = self.issued_elsewhere(_load(DISPATCH, "grok_dispatch_q60_b"), f"q60-{n}-b",
                                               "read-only-task")
                b_nonce = json.loads(b_auth.read_bytes())["nonce"]
                own = self.write(f"q60-{n}-a.json", dict(json.loads(brief.read_text(encoding="utf-8")),
                                                         objective=f"q60 {n}"))
                decision = self.decision_for(own)
                D = _load(DISPATCH, "grok_dispatch_q60")
                real_load, real_verify = D._load, D.child_verify

                def verify_then_replace(path):
                    r = real_verify(path)
                    original = path.read_bytes()
                    issued.append(original)  # the issued bytes, recorded before any change
                    data = None  # the removal rows
                    if label == "nested past the decoder's limit":
                        data = b"[" * 16384  # act q60/nested write -> data = None
                    elif label == "another hand-off's":
                        data = b_auth.read_bytes()  # act q60/foreign write -> data = None
                    elif label == "one space more":
                        data = original + b" "  # act q60/one-space write -> data = None
                    path.unlink()  # act-block q60/replace composite
                    if data is not None:
                        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        os.write(fd, data)  # act q60/write write
                        os.close(fd)  # act-end q60/replace
                    after.append(path.read_bytes() if os.path.lexists(path) else None)  # what the act left
                    return r

                def child_refuses(cmd, *a, **k):  # the child runs, consumes, finds the brief changed and refuses
                    (self.dir / f"q60-{n}-a.json").write_text(own.read_text(encoding="utf-8") + " ", encoding="utf-8")  # act q60/brief-change write
                    with mock.patch.object(sys, "stderr", io.StringIO()):  # site q60/stderr instrument
                        child_rc = D.send_child(cmd[2:])  # no-act: runs the real child in this process, the site's substitute
                    if label == "removed, the pair moved aside":  # both ledger files moved aside together
                        for f in (self.ledger, self.ledger.with_name(self.ledger.name + ".auth")):
                            f.rename(f.with_name(f.name + ".archive"))  # act q60/move-aside rename
                        archive.update({f: f.read_bytes() for f in self.dir.glob(f"q60-{n}-ledger.txt*.archive")})
                    return child_rc

                def load(mod, f):
                    m = real_load(mod, f)
                    if f == "route.py":
                        m.supervise = child_refuses  # site q60/supervise act
                    return m
                args = ["--brief", str(own), "--policy", str(self.policy), "--decision", str(decision), "--base-url",
                        self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / f"q60-{n}-state")]
                archive, issued, after = {}, [], []
                t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load),  # site q60/load act
                                                       mock.patch.object(D, "child_verify", verify_then_replace)])  # site q60/verify act
                self.assertFalse(t.is_alive())
                # GPT on 680fb49 and 8f6150e, F3: in every row the declared replacement was made, once, as the test
                # states it apart from the hook: no file where the row removes it; otherwise specific, non-empty bytes
                # (the nested brackets, b's genuine authorization, or the issued bytes and exactly one space)
                self.assertEqual(len(issued), 1)
                expected = {"removed": None, "nested past the decoder's limit": b"[" * 16384,
                            "another hand-off's": b_auth.read_bytes(), "one space more": issued[0] + b" ",
                            "removed, the pair moved aside": None}[label]
                self.assertTrue(expected is None or len(expected) > 1)
                self.assertNotEqual(expected, issued[0])
                self.assertEqual(after, [expected])
                if label == "removed, the pair moved aside":  # by the declared case, never by what happened (GPT on
                    # 735800d, F1): the move must have happened, and then nothing is created and nothing claimed
                    self.assertEqual(sorted(f.name for f in archive),
                                     [f"q60-{n}-ledger.txt.archive", f"q60-{n}-ledger.txt.auth.archive"])
                    self.assertFalse(os.path.lexists(self.ledger))
                    self.assertFalse(os.path.lexists(self.ledger.with_name(self.ledger.name + ".auth")))
                    self.assertEqual({f: f.read_bytes() for f in archive}, archive)  # the archive byte for byte
                    self.assertNotEqual(rc, 0, out)
                    self.assertIn("the ledger cannot be read again", out)
                    self.assertIn("whether task general-task is resolved is not known", out)
                    for claim in ("No request sent", "stays unresolved", "passes the ledger's job checks",
                                  "is not admitted again"):
                        self.assertNotIn(claim, out)
                    self.assertEqual(self.mock.requests(), [])
                    continue
                self.assertEqual(rc, D.REFUSED, out)
                self.assertIn("REFUSED in the sending child, immediately before the send: brief or policy changed", out)
                self.assertIn("No request sent", out)
                self.assertIn("changed after issuance", out)
                self.assertNotIn("stays unresolved", out)
                self.assertNotIn("the outcome is unknown", out)
                v = self.ledger_view()
                self.assertEqual(v.outcomes, {self.hash_of(decision): "closed"})  # the child's closure, nothing else
                self.assertNotIn(f"outcome {b_nonce} ", self.ledger.with_name(self.ledger.name + ".auth").read_text())
                self.assertEqual(v.unresolved, ["read-only-task"])
                self.assertEqual(self.mock.requests(), [])

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q61_a_genuine_publication_or_refusal_of_another_dispatch_never_resolves_this_one(self):
        # GPT on 8a8320f, F1 (P1): the completion signal held only the two response files' digests, so another
        # dispatch's intact, genuine publication misfiled into this hand-off's directory verified, and the parent
        # recorded its completion against this dispatch while its own delivery was unknown. The class audit found the
        # same for the refusal note, from which the parent printed "No request sent". Both now name the authorization
        # (nonce and digest), and both readers require the identity they hold
        from unittest import mock
        import shutil
        import subprocess
        base = json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8"))
        for case in ("publication", "refusal note"):
            with self.subTest(case):
                n = case.split()[0]
                self.ledger = self.dir / f"q61-{n}-ledger.txt"
                url, posts, _ = self.outcome_server()
                b_brief = self.write(f"q61-{n}-b.json", dict(base, objective=f"q61 {n} b", taskId="read-only-task"))
                b_decision = self.decision_for(b_brief)
                if case == "publication":  # b completes for real: its publication is genuine and verified
                    p = self.run_dispatch(b_brief, b_decision, self.policy, url, f"q61-{n}-b-state")
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    (b_dir,) = (self.dir / f"q61-{n}-b-state").glob("dispatch-*")
                    names = ("response.json", "response-meta.json", "response-evidence.json")
                else:  # b's child consumes and refuses (its brief changed): its refusal note is genuine
                    D0 = _load(DISPATCH, "grok_dispatch_q61_b")
                    dec = json.loads(b_decision.read_text(encoding="utf-8"))
                    gen = D0._reserve(self.ledger, dec["decision-sha256"], dec["task-id"])
                    args = SimpleNamespace(real_openrouter=False, base_url=url, brief=b_brief, policy=self.policy,
                                           decision=b_decision, ledger=self.ledger, state_dir=self.dir / f"q61-{n}-bs")
                    D0.issue(args, dec, D0.payload_for(json.loads(b_brief.read_text(encoding="utf-8")), dec), None,
                             generation=gen)
                    (b_auth,) = (self.dir / f"q61-{n}-bs").glob("dispatch-*/auth.json")
                    (self.dir / f"q61-{n}-b.json").write_text(b_brief.read_text(encoding="utf-8") + " ", encoding="utf-8")
                    p = subprocess.run([sys.executable, str(DISPATCH), "--send-child", str(b_auth)],
                                       capture_output=True, text=True, timeout=60)
                    self.assertEqual(p.returncode, 6, p.stderr)  # closed before sending
                    b_dir, names = b_auth.parent, ("child-refusal.json",)
                b_outcomes = self.ledger_view().outcomes
                a_brief = self.write(f"q61-{n}-a.json", dict(base, objective=f"q61 {n} a"))
                a_decision = self.decision_for(a_brief)
                D = _load(DISPATCH, "grok_dispatch_q61")
                real_load = D._load

                def child_lost(cmd, *a, **k):  # a's child consumes and its delivery is lost; b's files land in a's
                    auth = Path(cmd[-1])
                    doc = json.loads(auth.read_bytes())
                    seen["a"] = (doc["nonce"], D._sha(auth.read_bytes()))
                    self.assertIsNone(D._consume(self.ledger, doc["ledger-generation"], doc["nonce"],  # act q61/consume write
                                                 doc["decision-sha256"], D._sha(auth.read_bytes()), []))
                    for name in names:
                        shutil.copy2(b_dir / name, auth.parent / name)  # act q61/copy copy
                    seen["listing"] = sorted(f.name for f in auth.parent.iterdir())
                    seen["files"] = {name: (auth.parent / name).read_bytes() for name in names}
                    return D.SEND_UNRESOLVED

                def load(mod, f):
                    m = real_load(mod, f)
                    if f == "route.py":
                        m.supervise = child_lost  # site q61/supervise act
                    return m
                args = ["--brief", str(a_brief), "--policy", str(self.policy), "--decision", str(a_decision),
                        "--base-url", url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / f"q61-{n}-a")]
                before, seen = len(posts()), {}
                t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load)])  # site q61/load act
                self.assertFalse(t.is_alive())
                # GPT on 680fb49, F3: b's genuine files were in a's directory when the parent looked, byte for byte
                # beside a's own two files and nothing else, and they name b's authorization, not a's
                self.assertIn("listing", seen, "the supervisor was replaced: its child consumed and lost delivery")
                self.assertEqual(seen["listing"], sorted(["auth.json", "payload.json", *names]))  # a's own two, b's
                self.assertEqual(seen["files"], {name: (b_dir / name).read_bytes() for name in names})
                b_identity = (json.loads((b_dir / "auth.json").read_bytes())["nonce"],
                              D._sha((b_dir / "auth.json").read_bytes()))
                named = json.loads(seen["files"][names[-1]])
                self.assertEqual((named["nonce"], named["authorization-sha256"]), b_identity)
                self.assertNotEqual(seen["a"][0], b_identity[0])
                self.assertNotEqual(seen["a"][1], b_identity[1])
                self.assertNotEqual(rc, 0, out)
                self.assertIn("the outcome is unknown", out)
                self.assertNotIn("No request sent", out)
                v = self.ledger_view()
                self.assertEqual(v.outcomes, b_outcomes)  # nothing recorded for a; b's own record as it was
                self.assertIn(self.hash_of(b_decision), v.outcomes)  # b's own publication or closure verified
                self.assertEqual(v.unresolved, ["general-task"])
                with self.assertRaisesRegex(OSError, "outcome unknown — job blocked: task general-task"):
                    D._reserve(self.ledger, "d" * 64, "general-task")
                self.assertEqual(len(posts()), before)

    @unittest.skipIf(os.name == "nt", "the dispatcher refuses before the supervisor on Windows (q15)")
    def test_q62_a_changed_authorization_with_an_uncommitted_closure_is_reported_as_such(self):
        # GPT on 5a92f77, F3: the read-only report said "the ledger holds no outcome" whenever none was committed,
        # although a closure written without its commit marker (its flush failed) is there: the task is blocked
        # rightly, but the report must say what the ledger holds
        from unittest import mock
        import io
        self.ledger = self.dir / "q62-ledger.txt"
        own = self.write("q62-a.json", dict(json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8")),
                                            objective="q62"))
        decision = self.decision_for(own)
        D = _load(DISPATCH, "grok_dispatch_q62")
        real_load, real_verify, real_append = D._load, D.child_verify, D._append_line
        changed = []

        def closure_flush_fails(path, line, fd):  # the child's closure is written, its flush fails: no marker
            if line.startswith("outcome ") and " closed " in line:
                os.write(fd, (line + "\n").encode())  # act q62/closure-write write
                raise OSError(5, "Input/output error")  # act q62/closure-raise raise -> return None
            return real_append(path, line, fd)

        def verify_then_change(path):
            r = real_verify(path)
            original = path.read_bytes()
            path.unlink()  # act-block q62/replace composite
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, original + b" ")  # act q62/write write
            os.close(fd)  # act-end q62/replace
            changed.append((original, path.read_bytes()))
            return r

        def child_refuses(cmd, *a, **k):
            (self.dir / "q62-a.json").write_text(own.read_text(encoding="utf-8") + " ", encoding="utf-8")  # act q62/brief-change write
            with mock.patch.object(sys, "stderr", io.StringIO()):  # site q62/stderr instrument
                return D.send_child(cmd[2:])  # no-act: runs the real child in this process, the site's substitute

        def load(mod, f):
            m = real_load(mod, f)
            if f == "route.py":
                m.supervise = child_refuses  # site q62/supervise act
            return m
        args = ["--brief", str(own), "--policy", str(self.policy), "--decision", str(decision), "--base-url",
                self.mock.url, "--ledger", str(self.ledger), "--state-dir", str(self.dir / "q62-state")]
        t, rc, out = self.run_parent(D, args, [mock.patch.object(D, "_load", load),  # site q62/load act
                                               mock.patch.object(D, "child_verify", verify_then_change),  # site q62/verify act
                                               mock.patch.object(D, "_append_line", closure_flush_fails)])  # site q62/append act
        self.assertFalse(t.is_alive())
        self.assertNotEqual(rc, 0, out)
        v = self.ledger_view()
        self.assertEqual((v.outcomes, v.uncommitted, v.unresolved), ({}, [self.hash_of(decision)], ["general-task"]))
        self.assertEqual([after for original, after in changed], [original + b" " for original, _ in changed])
        self.assertEqual(len(changed), 1)  # auth.json rewritten once, one space longer (GPT on 680fb49)
        self.assertNotIn("holds no outcome", out)
        self.assertIn("a closed outcome without its commit marker", out)
        self.assertIn("task general-task stays unresolved", out)
        self.assertNotIn("No request sent", out)
        self.assertEqual(self.mock.requests(), [])

class BreakTest3d215f8(IncompleteMock):
    """Break test of 3d215f8 (fresh-reader contract probes), mock side and route.py."""

    def raw(self, payload: bytes) -> str:
        """A loopback server answering any request with these raw bytes (a malformed HTTP reply)."""
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        stop = threading.Event()

        def run():
            srv.settimeout(0.2)
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except OSError:
                    continue
                with c:
                    try:
                        c.settimeout(5)
                        c.recv(65536)
                        c.sendall(payload)
                    except OSError:
                        pass
        threading.Thread(target=run, daemon=True).start()
        self.addCleanup(lambda: (stop.set(), srv.close()))
        return f"http://127.0.0.1:{srv.getsockname()[1]}"

    def test_h1_a_malformed_http_reply_is_recorded_spends_no_repair_and_exits_5(self):
        # the mock child caught only OSError: BadStatusLine (HTTPException) or a bad chunk size (ValueError) killed it
        # with no record; the watchdog spent its repair and the parent exited 8
        brief = self.fix / "brief-general.json"
        for name, raw in (("bad status line", b"FOO 200 OK\r\n\r\n"),
                          ("non-numeric status", b"HTTP/1.1 abc OK\r\n\r\n"),
                          ("bad chunk size", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\nab\r\n0\r\n\r\n"),
                          ("control: HTTP 500", b"HTTP/1.1 500 Internal\r\nContent-Length: 0\r\n\r\n")):
            with self.subTest(name):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, st = self.dispatch(brief, self.decision_for(brief), url=self.raw(raw), state=f"h1-{name[:5]}")
                ws = self.watchdog_state(st)
                # #185's job identity (31ce96a): the child records the evidence and exits 5 (unresolved), which the
                # supervisor never repairs; the parent reports an unknown outcome, never a crash or a success
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(ws["repairs_used"], 0, ws)
                self.assertIn("outcome unknown", ws.get("terminal_reason", ""))
                self.assertIn("the outcome is unknown", p.stdout)

    def workspace_with(self, text: str):
        ws = self.dir / "wsp"
        (ws / "fixtures").mkdir(parents=True, exist_ok=True)
        (ws / "fixtures" / "transactions.csv").write_text(text, encoding="utf-8")
        b = json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8"))
        b.update(workspace=str(ws), sources=["fixtures/transactions.csv"])
        bp = self.write("brief-ws.json", b)
        pol = self.fix / "policy-ws.json"  # Gate 1: the workspace must be authorized
        pol.write_text(self.policy.read_text(encoding="utf-8").replace("/tmp/holdshort-grok-FAKE-workspace", str(ws)),
                       encoding="utf-8")
        return bp, pol

    def test_h4_a_secret_shaped_source_is_refused_before_the_decision_is_used(self):
        # mock mode built the payload after reserving the decision and outside the refusal handler: a traceback,
        # exit 1, and the decision burned
        bp, pol = self.workspace_with("api_" + "key = " + "Zq" * 10 + "\n")
        dp = self.decision_for(bp, policy=pol)
        p, _ = self.dispatch(bp, dp, policy=pol, state="h4")
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("REFUSED: source fixtures/transactions.csv holds a secret-shaped value", p.stdout)
        self.assertNotIn(json.loads(dp.read_text())["decision-sha256"],
                         self.ledger.read_text() if self.ledger.exists() else "", "the decision was burned")

    def test_h4_control_a_clean_source_is_sent(self):
        bp, pol = self.workspace_with("a,b\n1,2\n")
        p, _ = self.dispatch(bp, self.decision_for(bp, policy=pol), policy=pol, state="h4c")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_h5_a_state_dir_of_another_task_is_refused_before_the_decision_is_used(self):
        # the watchdog refuses a state of another task without launching; the decision was burned and reported as
        # "the child left no record" (exit 8)
        b1 = self.fix / "brief-general.json"
        p1, _ = self.dispatch(b1, self.decision_for(b1), state="shared")
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        b2 = self.fix / "brief-read-only.json"
        d2 = self.decision_for(b2)
        p2, _ = self.dispatch(b2, d2, state="shared")
        self.assertEqual(p2.returncode, 3, p2.stdout + p2.stderr)
        self.assertIn("REFUSED: ", p2.stdout)
        self.assertIn("state", p2.stdout)
        p3, _ = self.dispatch(b2, d2, state="own")  # the decision was not used: it dispatches from its own state dir
        self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)

    def test_h5_a_stopped_task_state_is_refused_before_the_decision_is_used(self):
        b = self.fix / "brief-general.json"
        st = self.dir / "stopped"
        st.mkdir()
        (st / "watchdog-state.json").write_text(json.dumps(
            {"task_id": "grok-dispatch-general-task", "attempts": 1, "repairs_used": 0, "terminal_reason": "probe",
             "history": [{"outcome": "timeout", "ts": 1.0, "elapsed_s": 1.0, "log_tail": ""}]}), encoding="utf-8")
        d = self.decision_for(b)
        p, _ = self.dispatch(b, d, state="stopped")
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertNotIn(json.loads(d.read_text())["decision-sha256"],
                         self.ledger.read_text() if self.ledger.exists() else "", "the decision was burned")

    def test_h6_a_cut_off_reply_from_another_model_is_not_verified(self):
        # the length check ran before the model check: a wrong-model cut-off was INCOMPLETE (7), not 5
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("length", model="other-model"), state="h6")
        # #185's job identity (31ce96a): "unverified" (4), never "length"
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertIn("another model", p.stdout)
        self.assertNotIn("cut at its token limit", p.stdout)

    def test_h7_after_two_child_refusals_the_next_decision_is_refused_unused_not_burned(self):
        # a refusal in the child exits 3 (by design: it is not a reply) and spends the watchdog's repair; the second
        # made the task terminal, and the next valid dispatch for it in that state dir burned its decision and exited 8
        # ("the child left no record"). Now it is refused before the reservation and its decision stays usable
        D = TGH_load_dispatch()
        route = D._load("grok_route", "route.py")
        orig, pol = route.supervise, self.fix / "policy-FAKE-full.json"  # self.policy, named for the inventory
        good = pol.read_bytes()
        refuse = {"on": True}

        def wrapped(cmd, task_id, state, timeout=30, **kw):  # #185: repair_exit_codes=
            if refuse["on"]:
                pol.write_bytes(good + b"\n ")  # the child's file check fails: it refuses before sending  # act h7/policy write
            try:
                return orig(cmd, task_id, state, timeout, **kw)
            finally:
                pol.write_bytes(good)  # no-act: restores the test's own policy file
        route.supervise = wrapped  # site h7/supervise act
        st = self.dir / "st7"
        got = []
        for i, on in enumerate((True, True, False)):
            refuse["on"] = on
            b = json.loads((self.fix / "brief-general.json").read_text(encoding="utf-8"))
            b["estimatedTokens"] = 1000 + i  # a fresh decision each time
            bp = self.write(f"brief-h7-{i}.json", b)
            dp = self.decision_for(bp)
            argv = ["--brief", str(bp), "--policy", str(pol), "--decision", str(dp), "--base-url", self.mock.url,
                    "--ledger", str(self.ledger), "--state-dir", str(st)]
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                rc = D.main(argv)
            got.append((rc, bool(self.watchdog_state(st).get("terminal_reason"))))
        self.assertEqual(got, [(3, False), (3, True), (3, True)], buf.getvalue())
        self.assertIn("REFUSED: the supervisor has stopped task general-task", buf.getvalue())
        # #185's job identity (31ce96a): the repair allowance is counted in the ledger, so a new state directory does
        # not restore it; the third decision is refused there too, still unused (never burned)
        p, _ = self.dispatch(bp, dp, state="st7-new")
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("used its repair allowance", p.stdout)
        self.assertNotIn(json.loads(dp.read_text())["decision-sha256"], self.ledger.read_text())

    def test_gpt15_n5_a_length_cut_mock_reply_needs_a_message_and_the_mock_marker(self):
        # GPT round 15 on 30c998f, N5: "length" returned 7 before the message and MOCK-marker checks
        brief = self.fix / "brief-general.json"
        # #185's job identity (31ce96a): no message is not a chat completion (an unknown outcome, the watchdog's code
        # 2); a valid cut completion is "length" (4), never a success
        for name, kw, want in (("no message", {"choice": {"finish_reason": "length"}}, 2),
                               ("not marked MOCK", {"extra": {"mock": False}}, 4)):
            with self.subTest(name):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve("length", **kw),
                                     state=f"n5-{name.replace(' ', '-')}")
                self.assertEqual(p.returncode, want, p.stdout + p.stderr)
                self.assertNotIn("INCOMPLETE", p.stdout)

    def test_gpt15_an_empty_error_object_in_a_mock_reply_is_an_error(self):
        # GPT on 9d61661: the mock side of 9d61661's P2 fix had no regression test
        brief = self.fix / "brief-general.json"
        for finish in ("stop", "length"):
            with self.subTest(finish=finish):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve(finish, extra={"error": {}}),
                                     state=f"err-{finish}")
                # #185's job identity (31ce96a): never a terminal class, so an unknown outcome (the watchdog's code)
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("the outcome is unknown", p.stdout)
                self.assertNotIn("INCOMPLETE", p.stdout)
                self.assertNotIn("Response (MOCK)", p.stdout)

    def test_gpt20_an_error_on_the_mock_reply_choice_is_an_error(self):
        # the coordinator on 5ae13ae: an "error" next to the choice's content was a success ("stop") or INCOMPLETE
        brief = self.fix / "brief-general.json"
        for finish in ("stop", "length"):
            with self.subTest(finish=finish):
                self.ledger.unlink(missing_ok=True)
                self.ledger.with_name(self.ledger.name + ".auth").unlink(missing_ok=True)  # #185: the pair
                one = {"finish_reason": finish, "message": {"content": "MOCK partial"}, "error": {"code": 502}}
                p, _ = self.dispatch(brief, self.decision_for(brief), url=self.serve(finish, choice=one),
                                     state=f"cerr-{finish}")
                # #185's job identity (31ce96a): a provider error is never a terminal class: an unknown outcome
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("the outcome is unknown", p.stdout)
                self.assertNotIn("INCOMPLETE", p.stdout)
                self.assertNotIn("Response (MOCK)", p.stdout)

    def test_h9_an_unusable_brief_path_is_a_blocked_decision_not_a_traceback(self):
        # is_file() re-raises ENAMETOOLONG: route.py --brief crashed instead of blocking at Gate 1
        p = self.route(Path("/tmp/" + "a" * 300), policy=self.policy)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("brief unreadable", p.stdout)


class GPT8StateDir(Dispatch):
    """GPT review of 2dcf97f (P2b): a state directory the watchdog cannot use must be refused before the decision is
    used. load_state() accepted it (no state file yet), the decision was reserved, and the watchdog could not start."""

    def check(self, state: str):
        brief = self.fix / "brief-general.json"
        d = self.decision_for(brief)
        p, _ = self.dispatch(brief, d, state=state)
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertIn("REFUSED: ", p.stdout)
        self.assertNotIn(json.loads(d.read_text())["decision-sha256"],
                         self.ledger.read_text() if self.ledger.exists() else "", "the decision was burned")
        p2, _ = self.dispatch(brief, d, state=state + "-ok")  # still usable from a working state directory
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)

    def test_p2b_a_lock_the_watchdog_cannot_create_is_refused(self):
        st = self.dir / "lockdir"
        (st / "watchdog-state.json.lock").mkdir(parents=True)  # opening it O_CREAT fails (EISDIR), as root too
        self.check("lockdir")

    def test_p2b_a_lock_held_by_another_supervisor_is_refused(self):
        import fcntl
        st = self.dir / "busy"
        st.mkdir()
        fd = os.open(st / "watchdog-state.json.lock", os.O_RDONLY | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.check("busy")

    def test_p2b_a_symlinked_watchdog_temp_file_is_never_written_through(self):
        # GPT on f99624a: host_watchdog.save_state() wrote <state>.tmp with open(), which follows a symlink, so a
        # symlink there was refused. Since #185's a723774 and 26570ad lines (GPT on 1d5ac28 F1 and on a723774 F3)
        # save_state writes a new sibling named .hs-<16 hex>.tmp, created exclusively, and never opens the fixed
        # name; the link refusal of 26570ad covers the lock, not this name. The symlink is inert: the dispatch runs,
        # its target is never written, and it is neither followed nor removed
        st = self.dir / "tmplink"
        st.mkdir()
        target = self.dir / "elsewhere.txt"
        target.write_text("not the watchdog's")
        os.symlink(target, st / "watchdog-state.json.tmp")
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), state="tmplink")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(target.read_text(), "not the watchdog's")
        self.assertTrue((st / "watchdog-state.json.tmp").is_symlink())
        self.assertEqual(sorted(x.name for x in st.iterdir() if x.name.endswith(".tmp")), ["watchdog-state.json.tmp"],
                         "a temporary sibling was left behind")

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "permission bits do not bind root")
    def test_p2b_an_unwritable_state_directory_is_refused(self):
        st = self.dir / "ro"
        st.mkdir()
        os.chmod(st, 0o555)
        try:  # restored before tearDown removes the tree (GPT on ee8183b)
            self.check("ro")
        finally:
            os.chmod(st, 0o755)

    def test_p2b_a_stale_watchdog_temp_file_is_removed_under_the_lock(self):
        # GPT on ee8183b: a regular watchdog-state.json.tmp the user cannot write (0400) passed the check, and the
        # watchdog's first save raised PermissionError after the decision was used. A temp file is only ever left by an
        # interrupted save, so it is removed while the watchdog's lock is held
        D = TGH_load_dispatch()
        st = self.dir / "staletmp"
        st.mkdir()
        tmp = st / "watchdog-state.json.tmp"
        tmp.write_text("{}")
        os.chmod(tmp, 0o400)
        self.assertIsNone(D.supervisor_problem(st, "general-task", 30))
        self.assertFalse(os.path.lexists(tmp))

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "permission bits do not bind root")
    def test_p2b_a_read_only_stale_watchdog_temp_file_does_not_stop_the_dispatch(self):
        st = self.dir / "ro-tmp"
        st.mkdir()
        tmp = st / "watchdog-state.json.tmp"
        tmp.write_text("{}")
        os.chmod(tmp, 0o400)
        brief = self.fix / "brief-general.json"
        p, _ = self.dispatch(brief, self.decision_for(brief), state="ro-tmp")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


def TGH_load_dispatch():
    # the name only labels a fresh module object, never put in sys.modules
    spec = importlib.util.spec_from_file_location("grok_dispatch_bt", DISPATCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


for _name in [n for n in vars(Dispatch) if n.startswith("test_")]:
    setattr(BreakTest, _name, None)  # Dispatch's own tests run once, in Dispatch; site reshuffle/BreakTest-1 owned
    setattr(GptRound1, _name, None)  # site reshuffle/GptRound1-1 owned
    setattr(GptRound2, _name, None)  # site reshuffle/GptRound2-1 owned
    setattr(ConsoleSafety, _name, None)  # site reshuffle/ConsoleSafety-1 owned
    setattr(OutputForgingDispatch, _name, None)  # site reshuffle/OutputForgingDispatch-1 owned
    setattr(BreakTest742, _name, None)  # site reshuffle/BreakTest742-1 owned
    setattr(GPTReviewBfd78ba, _name, None)  # site reshuffle/GPTReviewBfd78ba-1 owned
    setattr(GPTReview9d89e01, _name, None)  # site reshuffle/GPTReview9d89e01-1 owned
    setattr(IncompleteMock, _name, None)  # site reshuffle/IncompleteMock-1 owned
    setattr(BreakTest3d215f8, _name, None)  # site reshuffle/BreakTest3d215f8-1 owned
    setattr(GPT8StateDir, _name, None)  # site reshuffle/GPT8StateDir-1 owned
for _name in [n for n in vars(IncompleteMock) if n.startswith("test_")]:
    setattr(BreakTest3d215f8, _name, None)  # IncompleteMock's own tests run once, in IncompleteMock; site reshuffle/BreakTest3d215f8-2 owned
for _name in [n for n in vars(GPTReviewBfd78ba) if n.startswith("test_")]:
    setattr(GPTReview9d89e01, _name, None)  # site reshuffle/GPTReview9d89e01-2 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReview7e9564d, _name, None)  # site reshuffle/GPTReview7e9564d-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReview8734a32, _name, None)  # site reshuffle/GPTReview8734a32-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReviewEb817e9, _name, None)  # site reshuffle/GPTReviewEb817e9-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32, GPTReviewEb817e9):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReviewBde1039, _name, None)  # site reshuffle/GPTReviewBde1039-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32, GPTReviewEb817e9,
             GPTReviewBde1039):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReview6067c87, _name, None)  # site reshuffle/GPTReview6067c87-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32, GPTReviewEb817e9,
             GPTReviewBde1039, GPTReview6067c87):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(BreakTest46fa979, _name, None)  # site reshuffle/BreakTest46fa979-1 owned
for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32, GPTReviewEb817e9,
             GPTReviewBde1039, GPTReview6067c87, BreakTest46fa979):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(OwnerDecisions46fa979, _name, None)  # site reshuffle/OwnerDecisions46fa979-1 owned

for _cls in (Dispatch, GPTReviewBfd78ba, GPTReview9d89e01, GPTReview7e9564d, GPTReview8734a32, GPTReviewEb817e9,
             GPTReviewBde1039, GPTReview6067c87, BreakTest46fa979, OwnerDecisions46fa979):
    for _name in [n for n in vars(_cls) if n.startswith("test_")]:
        setattr(GPTReview7da420c, _name, None)  # site reshuffle/GPTReview7da420c-1 owned
# the loop names go: a module-level name for a test class is a second copy of its tests to the loader (_cls named
# OwnerDecisions46fa979 last, so its tests ran twice under one id; GPT on 62999b9, F4's duplicate check)
del _cls, _name


# The scripted child and the scripted parent the acceptance and resolution matrices run, at module level: the
# inventory resolves a script's placeholders only outside a class body (GPT on 5fdb3ed, F1).
CHILD_SCRIPT = f"""import importlib.util, os, signal, sys, time
spec = importlib.util.spec_from_file_location("scripted_child", {str(DISPATCH)!r})
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
mode, rest = sys.argv[2], sys.argv[3:]
here = os.path.dirname(os.path.abspath(__file__))
def fired(what):  # each scripted fault is recorded as it fires, before it acts (GPT on 5a92f77, F2)
    with open(here + "/fired.log", "a") as log:
        log.write(mode + " " + what + "\\n")  # no-act: the test's own fault log
def observed(target, fn):  # each exception leaving a scripted fault, recorded where it leaves: its target, the call
    calls = []             # number and the errno; the fault's own marker is logged before it acts (GPT on 680fb49, F2)
    def run(*a, **k):
        calls.append(1)
        try:
            return fn(*a, **k)  # no-act: forwards to the function observed
        except OSError as e:
            with open(here + "/raised.log", "a") as log:
                log.write(mode + " " + target + " #" + str(len(calls)) + " errno " + str(e.errno) + "\\n")  # no-act: the test's own exception log
            raise  # no-act: what the fault raised, after it is recorded
    return run
real_sync, real_write = d._sync_dir, d._write_private
real_consume = d._consume
def consume(*a, **k):
    r = real_consume(*a, **k)
    if r is None and mode.startswith("pause-after-consume:"):
        fired("paused after the consumption")
        release = mode.split(":", 1)[1]
        open(release + ".paused", "w").close()  # no-act: tells the test the pause has begun (a handshake)
        with open(release, encoding="utf-8") as fifo:  # a FIFO: the open blocks until the test opens it to write
            token = fifo.read()  # act pause-after-consume/pause pause -> token = None
        with open(release + ".returned", "w", encoding="utf-8") as f:
            f.write(str(token))  # no-act: the test's own record of what the pause returned
    return r
if mode.startswith("pause-after-consume:"):
    d._consume = consume  # site pause-after-consume/consume act
if mode == "fail-dir-flush":  # the response directory's flush fails, after both response files were written
    def no_flush(path):
        fired("directory flush failed")
        raise OSError(5, "Input/output error")  # act fail-dir-flush/raise raise -> return real_sync(path)
    d._sync_dir = observed("_sync_dir", no_flush)  # site fail-dir-flush/sync act
if mode == "fail-final-dir-flush":  # the second directory flush, after the completion signal, fails
    calls = []
    def second_fails(path):
        calls.append(path)
        if len(calls) == 2:
            fired("final directory flush failed")
            raise OSError(5, "Input/output error")  # act fail-final-dir-flush/raise raise
        return real_sync(path)
    d._sync_dir = observed("_sync_dir", second_fails)  # site fail-final-dir-flush/sync act
if mode in ("marker-write-fails", "marker-flush-fails", "marker-torn"):  # the completion signal's own write
    def write(path, data):
        if path.name != d.EVIDENCE_FILE:
            return real_write(path, data)
        fired("completion signal fault")
        if mode == "marker-write-fails":
            raise OSError(28, "No space left on device")  # act marker-write-fails/raise raise -> return real_write(path, data)
        if mode == "marker-flush-fails":
            real_write(path, data)  # act marker-flush-fails/write write
        else:
            real_write(path, data[: len(data) // 2])  # act marker-torn/write write
        raise OSError(5, "Input/output error")  # act marker-flush-fails/raise raise -> return None
    d._write_private = observed("_write_private", write)  # site marker-write-fails/write-private act
if mode == "kill-after-response":  # the child is killed after it received the response, before its artifact
    def kill_at_response(path, data):
        if path.name == "response.json":
            fired("SIGKILL after the response")
            os.kill(os.getpid(), signal.SIGKILL)  # act kill-after-response/kill kill
        return real_write(path, data)
    d._write_private = kill_at_response  # site kill-after-response/write-private act
real_file_shas, real_record_outcome = d._file_shas, d._record_outcome
def changed_inputs(args):
    fired("inputs changed")
    return ("0" * 64, "0" * 64)  # act refuse/inputs-changed replace -> return real_file_shas(args)
if mode == "refuse-then-stop":  # the child refuses and commits its closure, then stops before its refusal note
    d._file_shas = changed_inputs  # site refuse-then-stop/file-shas act
    def stop_before_note(priv, why, consumed):  # _report_refusal's signature since 5a92f77 (GPT on 5a92f77, F2)
        fired("SIGKILL before the refusal note")
        os.kill(os.getpid(), signal.SIGKILL)  # act refuse-then-stop/kill kill
    d._report_refusal = stop_before_note  # site refuse-then-stop/report act
if mode in ("refuse", "refuse-close-fails"):  # after its consumption the child finds the inputs changed: it refuses
    d._file_shas = changed_inputs  # site refuse/file-shas act
if mode == "refuse-close-fails":
    def close(*a, **k):
        fired("closure failed")
        raise OSError(5, "Input/output error")  # act refuse-close-fails/raise raise -> return real_record_outcome(*a, **k)
    d._record_outcome = observed("_record_outcome", close)  # site refuse-close-fails/record act
sys.exit(d.main(rest))
"""


PARENT_SCRIPT = f"""import importlib.util, os, signal, sys
spec = importlib.util.spec_from_file_location("scripted_parent", {str(DISPATCH)!r})
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
mode, rest = sys.argv[2], sys.argv[3:]
real = d._record_outcome
def record(*a, **k):
    cls = a[5] if len(a) > 5 else k.get("cls")
    if cls != "closed" and mode == "before-completion":
        os.kill(os.getpid(), signal.SIGKILL)  # act before-completion/kill kill
    r = real(*a, **k)
    if cls != "closed" and mode == "after-completion":
        os.kill(os.getpid(), signal.SIGKILL)  # act after-completion/kill kill
    return r
d._record_outcome = record  # site scripted-parent/record act
sys.exit(d.main(rest))
"""


if __name__ == "__main__":
    unittest.main(verbosity=2)
