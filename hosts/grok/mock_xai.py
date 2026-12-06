#!/usr/bin/env python3
"""MOCK xAI chat-completions endpoint for tests (stdlib only). Not xAI. Binds loopback only.

Speaks a minimal OpenAI-compatible shape: POST /v1/chat/completions returns a canned
completion whose content and "mock" field say MOCK. Every request it receives with
GET, POST, PUT, PATCH, DELETE, HEAD or OPTIONS, on any path, is appended to --log as one
JSON line (method, path, body; the Authorization header is never recorded, only whether
one was sent). Methods other than POST and GET are answered 405. A method outside that
list is answered 501 by http.server and is not logged. --host binds 127.0.0.1 (default)
or ::1, nothing else.

    python3 hosts/grok/mock_xai.py --log /tmp/mock.jsonl --port-file /tmp/mock.port
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MOCK_CONTENT = "MOCK xAI response from hosts/grok/mock_xai.py. No real model was called."
MAX_BODY = 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "holdshort-mock-xai/1"
    log_path: Path
    lock = threading.Lock()

    def log_message(self, *args):  # keep stderr quiet; the JSONL log is the record
        pass

    def _record(self, body: bytes) -> None:
        try:
            parsed = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeError, ValueError):
            parsed = {"unparsed-bytes": len(body)}
        entry = {"ts": time.time(), "method": self.command, "path": self.path,
                 "authorization-header-sent": "Authorization" in self.headers, "body": parsed}
        with self.lock, open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _reply(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> bytes:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        return self.rfile.read(min(max(n, 0), MAX_BODY)) if n else b""

    def do_POST(self):
        body = self._body()
        self._record(body)
        if self.path.rstrip("/") != "/v1/chat/completions":
            return self._reply(404, {"error": "MOCK: unknown path", "mock": True})
        try:
            req = json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            return self._reply(400, {"error": "MOCK: body is not JSON", "mock": True})
        self._reply(200, {
            "id": "mock-chatcmpl-0", "object": "chat.completion", "created": int(time.time()),
            "model": req.get("model") if isinstance(req, dict) else None, "mock": True,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": MOCK_CONTENT}}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })

    def do_GET(self):
        self._record(b"")
        self._reply(404, {"error": "MOCK: only POST /v1/chat/completions", "mock": True})

    def _not_allowed(self):
        self._record(self._body())
        data = json.dumps({"error": "MOCK: method not allowed", "mock": True}).encode("utf-8")
        self.send_response(405)
        self.send_header("Allow", "POST")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":  # a HEAD reply carries no body
            self.wfile.write(data)

    do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _not_allowed


class Server6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", type=Path, required=True, help="JSONL file; every request is appended")
    ap.add_argument("--port", type=int, default=0, help="0 picks a free port")
    ap.add_argument("--host", choices=("127.0.0.1", "::1"), default="127.0.0.1", help="loopback address to bind")
    ap.add_argument("--port-file", type=Path, help="write the bound port here once listening")
    args = ap.parse_args(argv)
    args.log.touch()
    Handler.log_path = args.log
    server = (Server6 if args.host == "::1" else ThreadingHTTPServer)((args.host, args.port), Handler)
    port = server.server_address[1]
    if args.port_file:
        tmp = args.port_file.with_suffix(".tmp")
        tmp.write_text(str(port))
        tmp.replace(args.port_file)
    shown = "[::1]" if args.host == "::1" else args.host
    print(f"MOCK xAI listening on http://{shown}:{port} (log {args.log})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
