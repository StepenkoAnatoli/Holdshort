#!/usr/bin/env python3
"""MOCK Anthropic Messages API on 127.0.0.1 for offline tests (stdlib only). Not Anthropic; bills nothing.

POST /v1/messages answers the next scripted reply (a JSON document, or "raw" bytes sent as they are, and a status)
and records every request: path,
method, the anthropic-version and content-type headers, the request body, and only a sha256 of the x-api-key
header (never its value).

In-process use (tests):
    with MockAnthropic([{"status": 200, "body": {...}}]) as mock:
        endpoint = mock.endpoint            # http://127.0.0.1:<port>
        ...
        mock.requests                       # what arrived
"""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOCK_TEXT = "MOCK Anthropic response from hosts/claude-anthropic/mock_anthropic.py. No real model was called."


def reply(model="claude-sonnet-5-5", input_tokens=700, output_tokens=900, stop_reason="end_turn", text=MOCK_TEXT, **usage):
    """A Messages API document shaped like Anthropic's, marked mock."""
    u = {"input_tokens": input_tokens, "output_tokens": output_tokens, "cache_creation_input_tokens": 0,
         "cache_read_input_tokens": 0, "service_tier": "standard"}
    u.update(usage)
    return {"id": "msg_mock", "type": "message", "role": "assistant", "model": model, "mock": True,
            "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "usage": u}


class MockAnthropic:
    def __init__(self, script):
        self.script, self.requests = list(script), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "holdshort-mock-anthropic/1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                key = self.headers.get("x-api-key")
                outer.requests.append({
                    "path": self.path, "method": "POST",
                    "anthropic-version": self.headers.get("anthropic-version"),
                    "content-type": self.headers.get("content-type"),
                    "x-api-key-sha256": hashlib.sha256(key.encode()).hexdigest() if key else None,
                    "authorization-present": self.headers.get("authorization") is not None,
                    "body": json.loads(raw or b"null")})
                step = outer.script.pop(0) if outer.script else {"status": 500, "body": {"error": "script empty"}}
                data = step["raw"] if "raw" in step else json.dumps(step["body"]).encode()  # raw: exact bytes
                self.send_response(step.get("status", 200))
                self.send_header("content-type", "application/json")
                self.send_header("request-id", f"req_mock_{len(outer.requests)}")
                self.send_header("anthropic-ratelimit-requests-remaining", "49")
                self.send_header("x-unrelated-header", "not recorded")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
        return False
