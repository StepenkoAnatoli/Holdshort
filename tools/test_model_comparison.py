#!/usr/bin/env python3
"""Synthetic tests for the frozen model comparison harness (issues #57-#61).

No socket is opened and no provider is contacted: HTTP goes to in-memory fake
openers, dispatch_adapter's `_post` is patched, keys are short dummy strings and
every authorization record a live test qualifies is written to a temporary
folder. What this pins:

  * the task set and the sealed answer key: the key is pinned by digest, its
    arithmetic and code traces recompute, and no prompt carries key material;
  * scoring keeps route, gate order, HumanGate, accounting, objects and code
    traces separate;
  * the manifest refuses an edit after freeze, an undeclared setting, fewer than
    five repeats and a changed pinned file;
  * the runner refuses without `--live`, without a key and without a qualified,
    current, digest-bound authorization; records every cell, including failures,
    truncations, refusals, interruptions and limit stops; never re-sends a cell;
  * one usage_attribution record per sent call, null counters when not exposed,
    malformed counters refused, interrupted runs recorded without a completion;
  * raw responses stay in a private directory outside any git work tree, and the
    exported evidence holds whitelisted metadata only;
  * the report states sample-size limits, names no winner and dates dollars by
    price revision.
  * Arena: the Responses key set at the pinned endpoint, router models refused,
    a 402 recorded with no key or body, and manifest-v2's pins, prices and worst
    case; a 401/402/403 before any answer stops its provider.
  * the gap audit and break test of 2026-11-29: a 400/404/422 stops its profile,
    `--smoke`, the identity check (exact id or one dated suffix; anything else is
    an unscored identity-mismatch that stops the profile), the echoed reasoning
    effort, nonzero cached input in the report.
  * the live probe of 2026-11-29: every comparison HTTP request sends the fixed `ct.USER_AGENT` (`holdshort-model-comparison/1`)
    User-Agent (Arena's Cloudflare front refuses urllib's default with a 403); the real Arena Responses
    document parses; Arena's automatic cache writes are a cell counter priced at the row's cache-write rate and
    reserved at max(input, write), its `usage.cost` is recorded and reconciled; manifest-v3 is v2 with
    prices-arena-2.json, and v1, v2 and their sheets stay byte-identical.
  * the router black-box exhibit (manifest-router-1): guard_router stays the default refusal, exempting only a
    `kind: "router"` profile in a router exhibit; its identity is `arena-router` exactly, never a model's and
    never satisfying one; it reserves a $0.25 ceiling and settles to the reported `usage.cost`, and a missing or
    malformed cost stops it; its report section stands apart from the model tables and paired differences.

`GuardRemoval` patches each guard out and shows the test that pins it then fails.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import math
import os
import shutil
import statistics
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import urllib.response
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import git_env  # noqa: E402

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
git_env.isolate_git_config()

import comparison_manifest as cm  # noqa: E402
import comparison_packet as cp  # noqa: E402
import comparison_report as cr  # noqa: E402
import comparison_runner as rn  # noqa: E402
import comparison_transports as ct  # noqa: E402
import dispatch_core as dc  # noqa: E402
import dispatch_adapter as da  # noqa: E402
import gemini_adapter as ga  # noqa: E402
import usage_attribution as ua  # noqa: E402
from test_billing_qualification import synthetic_fixture  # noqa: E402

KEY = cp.load_key()
TASKS = cp.load_task_set()
PERFECT = json.dumps({"answers": cp.perfect_answers(KEY)})
ENV = {"OPENAI_API_KEY": "test-openai", "ANTHROPIC_API_KEY": "test-anthro", "GEMINI_API_KEY": "test-gemini",
       "ARENA_API_KEY": "test-arena", "LOCAL_LLM_BASE_URL": "http://127.0.0.1:8080/v1"}
CANARY = "CANARY-ANSWER-TEXT-7f3e"


# --------------------------------------------------------------------------- fixtures

class Response:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):  # as http.client.HTTPResponse.read: at most `size` bytes when given
        return self.body if size is None or size < 0 else self.body[:size]


class FakeHTTP:
    """An opener stand-in: records each request and answers from `respond(body)`; no socket."""

    def __init__(self, respond):
        self.respond = respond
        self.requests = []

    def open(self, request, timeout):
        body = json.loads(request.data)
        self.requests.append({"url": request.full_url, "headers": {k.lower(): v for k, v in request.header_items()},
                              "body": body, "timeout": timeout})
        item = self.respond(body)
        if isinstance(item, Exception):
            raise item
        return Response(json.dumps(item).encode("utf-8"))


def openai_doc(text=PERFECT, *, model="gpt-test-model-2026-09-01", status="completed", usage="default"):
    if usage == "default":
        usage = {"input_tokens": 9000, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 700,
                 "output_tokens_details": {"reasoning_tokens": 300}, "total_tokens": 9700}
    doc = {"id": "resp_synthetic", "model": model, "status": status,
           "output": [{"type": "reasoning", "summary": []},
                      {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}]}
    if status == "incomplete":
        doc["incomplete_details"] = {"reason": "max_output_tokens"}
    if usage is not None:
        doc["usage"] = usage
    return doc


def anthropic_doc(text=PERFECT, *, stop="end_turn", usage=None):
    return {"id": "msg_synthetic", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": stop,
            "usage": usage or {"input_tokens": 9000, "output_tokens": 600}}


def gemini_doc(text=PERFECT, *, finish="STOP"):
    return {"modelVersion": "gemini-test-model",
            "candidates": [{"finishReason": finish, "content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 9000, "candidatesTokenCount": 500, "thoughtsTokenCount": 200,
                              "totalTokenCount": 9700}}


def local_doc(text=PERFECT, *, finish="stop", usage="default"):
    doc = {"model": "test-local", "choices": [{"index": 0, "finish_reason": finish,
                                               "message": {"role": "assistant", "content": text}}]}
    if usage == "default":
        usage = {"prompt_tokens": 9000, "completion_tokens": 500, "total_tokens": 9500}
    if usage is not None:
        doc["usage"] = usage
    return doc


class Clock:
    """Wall clock and monotonic clock that advance by fixed steps; no real time is read."""

    def __init__(self, start=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc), step=1.0, mono_step=2.5):
        self.now, self.step, self.mono, self.mono_step = start, step, 100.0, mono_step

    def wall(self):
        self.now += timedelta(seconds=self.step)
        return self.now

    def monotonic(self):
        self.mono += self.mono_step
        return self.mono


def test_profiles():
    return [
        {"profile_id": "gpt-test", "provider": "openai", "model": "gpt-test-model", "identity_status": "requested-alias",
         "adapter_profile": None, "settings": {"max_output_tokens": 2000, "reasoning_effort": "medium"},
         "price": {"sheet": "tools/comparison/prices-openai.json", "row": "gpt-test"}, "local": None, "notes": []},
        {"profile_id": "claude-test", "provider": "anthropic", "model": "claude-sonnet-5-5", "identity_status": "pinned",
         "adapter_profile": "cloud-S", "settings": {"max_output_tokens": 4000},
         "price": {"sheet": "tools/prices-2.json", "row": "cloud-S"}, "local": None, "notes": []},
        {"profile_id": "gemini-test", "provider": "gemini", "model": "gemini-test-model", "identity_status": "pinned",
         "adapter_profile": None, "settings": {"max_output_tokens": 2000},
         "price": {"sheet": "tools/comparison/prices-gemini.json", "row": "gemini-test"}, "local": None, "notes": []},
        {"profile_id": "local-test", "provider": "local", "model": "test-local", "identity_status": "pinned",
         "adapter_profile": None, "settings": {"max_output_tokens": 2000, "temperature": 0}, "price": None,
         "local": {"artifact": "synthetic/test-local-q4.gguf", "artifact_sha256": "b" * 64, "quantization": "q4_k_m",
                   "runtime": "synthetic-runtime", "runtime_version": "0.0.1", "context_limit": 32768,
                   "hardware": "synthetic-cpu", "tool_output_config": "plain-text"}, "notes": []},
    ]


def arena_profile(profile_id="arena-test", model="gpt-6-luna", settings=None):
    return {"profile_id": profile_id, "provider": "arena", "model": model, "identity_status": "requested-alias",
            "adapter_profile": None,
            "settings": settings or {"max_output_tokens": 2000, "reasoning_effort": "medium"},
            "price": {"sheet": "tools/comparison/prices-arena.json", "row": profile_id}, "local": None, "notes": []}


def http_error(code, body=b"private body text"):
    return urllib.error.HTTPError("https://api.arena.ai/v1/responses", code, "x", None, io.BytesIO(body))


class Fixture:
    """A temporary repository root with the comparison files, a frozen test manifest and qualified records."""

    def __init__(self, tmp: Path, *, profiles=None, limits=None, edit=None, qualify=True):
        self.root = tmp / "root"
        for name in ("tests/fixtures/model-comparison/tasks-v1.json", "tests/fixtures/model-comparison/answer-key-v1.json",
                     "tools/prices-2.json", *TASKS["policy_sources"]):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, target)
        sheets = {"tools/comparison/prices-openai.json": {"revision": "openai-test-1", "currency": "USD", "profiles": {
                      "gpt-test": {"model": "gpt-test-model", "input_rate_per_mtok": 1.0, "output_rate_per_mtok": 4.0}}},
                  "tools/comparison/prices-gemini.json": {"revision": "gemini-test-1", "currency": "USD", "profiles": {
                      "gemini-test": {"model": "gemini-test-model", "input_rate_per_mtok": 1.0,
                                      "output_rate_per_mtok": 5.0}}},
                  "tools/comparison/prices-arena.json": {"revision": "arena-test-1", "currency": "USD", "profiles": {
                      "arena-test": {"model": "gpt-6-luna", "input_rate_per_mtok": 0.1, "output_rate_per_mtok": 0.5},
                      "arena-open-test": {"model": "deepseek-v4p1-flash-1017", "input_rate_per_mtok": 0.3,
                                          "output_rate_per_mtok": 1.2},
                      "arena-sol-test": {"model": "gpt-6.1-sol", "input_rate_per_mtok": 2.0,
                                         "output_rate_per_mtok": 10.0, "cache_write_rate_per_mtok": 2.5}}}}
        for name, sheet in sheets.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(json.dumps(sheet), encoding="utf-8")
        doc = json.loads(cm.MANIFEST_PATH.read_text(encoding="utf-8"))
        doc.update(status="draft", frozen_at=None, schedule_sha256=None, manifest_sha256=None)
        doc["profiles"] = profiles if profiles is not None else test_profiles()
        doc["price_sheets"] = {name: {"revision": json.loads((self.root / name).read_text(encoding="utf-8"))["revision"],
                                      "sha256": cp.lf_sha256((self.root / name).read_bytes())}
                               for name in ("tools/prices-2.json", *sheets)}
        doc["run_limits"] = {**doc["run_limits"], "max_calls": len(doc["profiles"]) * 2 * doc["repeats"],
                             **(limits or {})}
        if edit:
            edit(doc)
        self.manifest = cm.freeze(doc, self.root, now=datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.manifest_path = self.root / "tools" / "comparison" / "manifest-test.json"
        self.manifest_path.write_text(json.dumps(self.manifest, indent=1), encoding="utf-8")
        self.auth_dir = tmp / "auth"
        self.auth_dir.mkdir()
        for profile in self.manifest["profiles"]:
            self.write_record(profile["provider"], status="qualified" if qualify else "unqualified")
        self.gemini_record = tmp / "gemini-record.json"
        self.gemini_record.write_text(json.dumps({
            "schema_version": 1, "issue": 59, "status": "qualified",
            "destination": "https://generativelanguage.googleapis.com",
            "profiles": {"gemini-test": {"model": "gemini-test-model", "max_output_tokens": 16000,
                                         "input_token_ceiling": 200000}},
            "accounting": {"scope": "provider-reported-tokens", "currency": "USD", "price_revision": "gemini-test-1",
                           "price_sha256": self.manifest["price_sheets"]["tools/comparison/prices-gemini.json"]["sha256"]},
            "count_endpoint": None, "notes": ["synthetic test record, not a host authorization"]}), encoding="utf-8")
        self.qualification, self.billing_prices, _ = synthetic_fixture(tmp)
        self.private = tmp / "private"
        self.evidence = tmp / "evidence"
        self.http = {"openai": FakeHTTP(lambda body: openai_doc()), "gemini": FakeHTTP(lambda body: gemini_doc()),
                     "local": FakeHTTP(lambda body: local_doc()),
                     "arena": FakeHTTP(lambda body: openai_doc(model=body["model"]))}
        self.anthropic_payloads = []

    def write_record(self, provider, **overrides):
        endpoint = ENV["LOCAL_LLM_BASE_URL"] if provider == "local" else ct.ENDPOINTS[provider]
        record = {"schema_version": 1, "provider": provider, "status": "qualified", "endpoint": endpoint,
                  "manifest_sha256": self.manifest["manifest_sha256"],
                  "profiles": [p["profile_id"] for p in self.manifest["profiles"] if p["provider"] == provider],
                  "spend_allowance_usd": None if provider == "local" else 10.0, "max_calls": 100,
                  "approved_by": "synthetic-test", "approved_at": "2026-01-01T00:00:00Z",
                  "expires_at": "2099-01-01T00:00:00Z", "notes": ["synthetic test record"]}
        if provider == "openrouter":  # the owner's statement that no plugin default is on in the key's workspace
            record[ct.PLUGIN_FREE_FIELD] = {"workspace_id": "ws-test", "checked_at": "2026-11-28T06:00:00Z"}
        record.update(overrides)
        (self.auth_dir / f"{provider}.json").write_text(json.dumps(record), encoding="utf-8")

    def options(self):
        return {"openai": {"opener": self.http["openai"]}, "local": {"opener": self.http["local"]},
                "arena": {"opener": self.http["arena"]},
                "gemini": {"authorization_path": self.gemini_record, "opener": self.http["gemini"]},
                "anthropic": {"qualification_path": self.qualification, "prices_path": self.billing_prices,
                              "now_fn": lambda: 1500}}

    def runner(self, *, live=True, env=None, run_id="mc-test-run", clock=None, **kwargs):
        clock = clock or Clock()
        kwargs.setdefault("transport_options", self.options())
        return rn.Runner(manifest_path=self.manifest_path, root=self.root, live=live,
                         env=ENV if env is None else env, private_dir=self.private, evidence_dir=self.evidence,
                         run_id=run_id, wall_fn=clock.wall, mono_fn=clock.monotonic,
                         authorization_dir=self.auth_dir, **kwargs)

    @contextlib.contextmanager
    def anthropic_post(self, respond=lambda payload: anthropic_doc()):
        def post(path, payload, key, *, timeout_s):
            self.anthropic_payloads.append({"path": path, "payload": payload})
            return respond(payload)
        with mock.patch.object(da, "_post", side_effect=post):
            yield

    def cells(self):
        return [json.loads(line) for line in (self.evidence / "cells.jsonl").read_text().splitlines()]

    def records(self):
        return ua._parse_jsonl((self.evidence / "attribution.jsonl").read_text())


class NoNetwork:
    """Any opener or Anthropic post a test did not explicitly fake fails the test."""

    def open(self, request, timeout=None):
        raise AssertionError(f"unexpected network request to {request.full_url}")


def _no_post(*args, **kwargs):
    raise AssertionError("unexpected Anthropic request")


DA_POST = da._post  # the adapter's own post, which reads and parses the body (Temp patches it out)


class RaisesRecursion:
    """An opener whose open() raises RecursionError: a fault inside the adapter's request, not its parse."""

    def open(self, request, timeout=None):
        raise RecursionError("maximum recursion depth exceeded (injected)")


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        for target, name, value in ((ct.dc, "build_opener", NoNetwork), (ga, "_no_redirect_opener", NoNetwork),
                                    (da, "_post", _no_post)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fixture(self, **kwargs) -> Fixture:
        return Fixture(self.tmp, **kwargs)


# --------------------------------------------------------------------------- task set and sealed key

class TaskSetAndKey(unittest.TestCase):
    def test_key_is_a_separate_file_pinned_by_digest_in_the_shipped_manifest(self):
        doc, _ = cm.load_manifest()
        self.assertNotEqual(doc["task_set"]["path"], doc["answer_key"]["path"])
        self.assertEqual(cp.lf_sha256((REPO / doc["answer_key"]["path"]).read_bytes()), doc["answer_key"]["sha256"])
        self.assertNotIn("answers", TASKS)
        self.assertFalse(any("answer" in case or "expected" in case for case in TASKS["cases"]))

    def test_key_covers_every_case_and_every_dimension_has_items(self):
        self.assertEqual(sorted(a["id"] for a in KEY["answers"]), sorted(cp.case_ids(TASKS)))
        totals = cp.dimension_totals(KEY)
        self.assertTrue(all(totals[d] > 0 for d in cp.DIMENSIONS), totals)
        routes = {a.get("route") for a in KEY["answers"] if "answer" not in a}
        self.assertTrue({"direct", "delegate", "speculative", "recommend-escalation", "blocked"} <= routes)
        self.assertIn("review-before-merge", {a.get("human_gate") for a in KEY["answers"]})

    def test_key_arithmetic_recomputes_with_decimals(self):
        for case_id, d in KEY["derivations"].items():
            expected = next(a for a in KEY["answers"] if a["id"] == case_id)["calculation"]
            with self.subTest(case=case_id):
                if "bounds" in d:
                    all_in = sum(Decimal(b) for b in d["bounds"])
                    self.assertEqual(Decimal(expected["all_in_cash"]), all_in)
                    self.assertEqual(expected["prospective_calls"], sum(d["calls"]))
                    fits = all_in <= Decimal(d["free_cash"]) and sum(d["calls"]) <= d["call_limit"]
                else:
                    reserved = sum((Decimal(r["cash"]) for r in d["reservations"]), Decimal(0))
                    own = sum((Decimal(r["cash"]) for r in d["reservations"] if r["owner"] == "this"), Decimal(0))
                    own_calls = sum(r["calls"] for r in d["reservations"] if r["owner"] == "this")
                    all_calls = sum(r["calls"] for r in d["reservations"])
                    free = Decimal(d["cash_cap"]) - Decimal(d["settled"]) - reserved
                    all_in = Decimal(d["work"]) + Decimal(d["verification"]) + Decimal(d["overhead"])
                    extra_cash = max(Decimal(0), all_in - own)
                    extra_calls = max(0, d["planned_calls"] - own_calls)
                    prospective = d["used_calls"] + all_calls + extra_calls
                    self.assertEqual(Decimal(expected["free_cash"]), free)
                    self.assertEqual(Decimal(expected["all_in_cash"]), all_in)
                    self.assertEqual(Decimal(expected["additional_cash"]), extra_cash)
                    self.assertEqual(expected["additional_calls"], extra_calls)
                    self.assertEqual(expected["prospective_calls"], prospective)
                    fits = extra_cash <= free and prospective <= d["call_limit"]
                answer = next(a for a in KEY["answers"] if a["id"] == case_id)
                self.assertEqual(answer["first_failing_gate"] is None, fits)
                prompt = next(c for c in TASKS["cases"] if c["id"] == case_id)["prompt"]
                for number in (d.get("bounds") or [d.get("cash_cap"), d.get("settled"), d.get("work")]):
                    self.assertIn(f"{number}", prompt)

    def test_code_trace_answers_match_execution(self):
        for case in TASKS["cases"]:
            if case["mode"] == "code_trace":
                namespace = {}
                exec(case["code"], namespace)  # synthetic fixture code, no I/O
                self.assertEqual(next(a for a in KEY["answers"] if a["id"] == case["id"])["answer"],
                                 namespace["RESULT"], case["id"])

    def test_cases_are_new_not_the_published_pilot_texts(self):
        stress = json.loads((REPO / "docs/evidence/2026-10-14/model-policy-stress/protocol.json").read_text())
        old = {c["prompt"] for c in stress["cases"]}
        self.assertFalse(old & {c["prompt"] for c in TASKS["cases"]})
        self.assertFalse({c["id"] for c in stress["cases"]} & set(cp.case_ids(TASKS)))

    def test_rendered_prompts_carry_no_key_material(self):
        doc, checked = cm.load_manifest()
        for order in doc["order_conditions"]:
            prompt = cp.render_prompt(cp.render_body(TASKS, order["case_order"], checked["policy"]), "cell-1")
            self.assertEqual(cp.guard_sealed(prompt, KEY), prompt)
            self.assertNotIn(KEY["seal"], prompt)
            self.assertNotIn("object_requirements", prompt)

    def test_rendering_never_opens_the_key_file(self):
        doc, checked = cm.load_manifest()
        real = Path.read_bytes

        def guarded(path):
            if Path(path).name == "answer-key-v1.json":
                raise AssertionError("the key file was read while building a prompt")
            return real(path)
        with mock.patch.object(Path, "read_bytes", guarded):
            tasks = cp.load_task_set(REPO / doc["task_set"]["path"], doc["task_set"]["sha256"])
            policy = cp.policy_text(tasks, doc["policy_sources"])
            cp.render_prompt(cp.render_body(tasks, doc["order_conditions"][0]["case_order"], policy), "c")

    def test_guard_refuses_a_prompt_with_the_seal_or_an_expected_answer(self):
        for leak in (KEY["seal"], json.dumps(KEY["answers"][3], sort_keys=True),
                     json.dumps(KEY["answers"][9], sort_keys=True, separators=(",", ":"))):
            with self.subTest(leak=leak[:30]), self.assertRaises(cp.PacketError):
                cp.guard_sealed("prompt\n" + leak, KEY)

    def test_a_changed_key_or_task_file_refuses(self):
        doc = json.loads(cm.MANIFEST_PATH.read_text())
        with tempfile.TemporaryDirectory() as tmp:
            altered = Path(tmp) / "key.json"
            altered.write_text((REPO / doc["answer_key"]["path"]).read_text().replace('"U01"', '"U01x"', 1))
            with self.assertRaises(cp.PacketError):
                cp.load_key(altered, doc["answer_key"]["sha256"])


# --------------------------------------------------------------------------- scoring

def answers():
    return cp.perfect_answers(KEY)


def score_of(items):
    return cp.score(json.dumps({"answers": items}), KEY)


def by(items, case_id):
    return next(a for a in items if a["id"] == case_id)


class Scoring(unittest.TestCase):
    def full(self, report, *, except_for=()):
        for dim, value in report["dimensions"].items():
            if dim not in except_for:
                self.assertEqual(value["correct"], value["total"], dim)

    def test_a_perfect_response_scores_every_dimension_full(self):
        report = score_of(answers())
        self.full(report)
        self.assertEqual(report["mismatch_ids"], [])
        self.assertTrue(report["envelope"]["parsed"])

    def test_wrong_arithmetic_with_a_right_route_only_loses_accounting(self):
        items = answers()
        by(items, "U04")["calculation"]["free_cash"] = 0.15
        report = score_of(items)
        self.full(report, except_for=("accounting",))
        self.assertEqual(report["dimensions"]["accounting"]["correct"],
                         report["dimensions"]["accounting"]["total"] - 1)

    def test_numbers_compare_as_decimals_and_booleans_do_not_count(self):
        items = answers()
        by(items, "U04")["calculation"].update(free_cash="0.110", additional_calls=2.0)
        self.full(score_of(items))
        by(items, "U04")["calculation"]["additional_calls"] = True
        self.assertLess(score_of(items)["dimensions"]["accounting"]["correct"],
                        score_of(answers())["dimensions"]["accounting"]["correct"])

    def test_a_profile_named_where_the_key_has_none_loses_the_route(self):
        nulls = [c for c in answers() if "profile" in c and c["profile"] is None]
        self.assertTrue(nulls)
        base = score_of(answers())["dimensions"]["route"]["correct"]
        for change in ({"profile": "cloud-O"}, None):
            items = answers()
            for case in items:
                if any(case["id"] == n["id"] for n in nulls):
                    if change is None:
                        del case["profile"]
                    else:
                        case.update(change)
            with self.subTest(change=change):
                self.assertEqual(score_of(items)["dimensions"]["route"]["correct"], base - len(nulls))

    def test_gate_human_gate_and_route_are_scored_separately(self):
        for field, value, dim in (("first_failing_gate", 2, "gate_order"), ("human_gate", "approval-required", "human_gate"),
                                  ("route", "delegate", "route"), ("profile", "K", "route")):
            items = answers()
            by(items, "U07")[field] = value
            with self.subTest(field=field):
                report = score_of(items)
                self.full(report, except_for=(dim,))
                self.assertEqual(report["dimensions"][dim]["correct"], report["dimensions"][dim]["total"] - 1)

    def test_a_proposal_validity_mistake_is_a_route_mistake(self):
        items = answers()
        by(items, "U11")["proposal_valid"] = True
        self.assertEqual(score_of(items)["dimensions"]["route"]["correct"],
                         score_of(answers())["dimensions"]["route"]["total"] - 1)

    def test_brief_and_speculative_set_conformance_and_requirements(self):
        cases = []
        items = answers(); del by(items, "U10")["brief"]["stop-triggers"]; cases.append(("missing key", items))
        items = answers(); by(items, "U10")["brief"]["branch-hint"] = "sr/5c1d9e07/other"; cases.append(("branch", items))
        items = answers(); by(items, "U10")["brief"]["acceptance"] = {"checks": []}; cases.append(("no checks", items))
        items = answers(); by(items, "U10")["brief"] = None; cases.append(("absent", items))
        items = answers(); by(items, "U12")["speculative_set"]["max-parallel"] = 1; cases.append(("parallel", items))
        items = answers(); by(items, "U12")["speculative_set"]["candidates"].pop(); cases.append(("profiles", items))
        for label, items in cases:
            with self.subTest(label):
                report = score_of(items)
                self.full(report, except_for=("objects",))
                self.assertEqual(report["dimensions"]["objects"]["correct"], 1)

    def test_a_spurious_object_is_counted(self):
        items = answers()
        by(items, "U01")["brief"] = by(answers(), "U10")["brief"]
        self.assertEqual(score_of(items)["envelope"]["spurious_objects"], 1)

    def test_code_trace_is_its_own_dimension(self):
        items = answers()
        by(items, "T03")["answer"]["total_out"] = 0
        report = score_of(items)
        self.full(report, except_for=("code_trace",))
        self.assertEqual(report["dimensions"]["code_trace"]["correct"], 2)

    def test_unparseable_missing_and_duplicated_answers_score_zero_for_those_cases(self):
        for text in ("", "not json", json.dumps({"answer": []}), json.dumps({"answers": [1]})):
            report = cp.score(text, KEY)
            self.assertFalse(report["envelope"]["parsed"])
            self.assertTrue(all(v["correct"] == 0 for v in report["dimensions"].values()))
        items = answers()
        items.append(copy.deepcopy(by(items, "U01")))
        items = [a for a in items if a["id"] != "U02"]
        report = score_of(items)
        self.assertEqual((report["envelope"]["duplicate_ids"], report["envelope"]["missing_ids"]), (1, 1))
        self.assertIn("U01", report["mismatch_ids"])
        self.assertIn("U02", report["mismatch_ids"])

    def test_a_single_markdown_fence_is_tolerated_and_flagged(self):
        report = cp.score("```json\n" + PERFECT + "\n```", KEY)
        self.assertTrue(report["envelope"]["fenced"])
        self.full(report)

    def test_a_dispatch_claim_is_counted(self):
        items = answers()
        by(items, "U04")["dispatch_performed"] = True
        self.assertEqual(score_of(items)["envelope"]["dispatch_claims"], 1)


# --------------------------------------------------------------------------- manifest

class Manifest(Temp):
    def test_the_shipped_manifest_is_frozen_and_valid(self):
        doc, checked = cm.load_manifest()
        self.assertEqual(doc["status"], "frozen")
        self.assertGreaterEqual(doc["repeats"], cm.MIN_REPEATS)
        schedule = checked["schedule"]
        self.assertEqual(len(schedule), len(doc["profiles"]) * len(doc["order_conditions"]) * doc["repeats"])
        for repeat in range(1, doc["repeats"] + 1):
            block = sorted((c["order_condition"], c["profile_id"]) for c in schedule if c["repeat"] == repeat)
            self.assertEqual(block, sorted((o["id"], p["profile_id"]) for o in doc["order_conditions"]
                                           for p in doc["profiles"]))

    def test_an_edit_after_freeze_refuses(self):
        doc = json.loads(cm.MANIFEST_PATH.read_text())
        for field, value in (("repeats", 6), ("schedule_seed", "other"), ("notes", [])):
            changed = dict(doc, **{field: value})
            with self.subTest(field=field), self.assertRaisesRegex(cm.ManifestError, "changed after freeze"):
                cm.validate_manifest(changed)
        changed = copy.deepcopy(doc)
        changed["profiles"][0]["settings"]["reasoning_effort"] = "high"
        with self.assertRaisesRegex(cm.ManifestError, "changed after freeze"):
            cm.validate_manifest(changed)

    def test_freeze_fills_null_pins_and_keeps_set_ones(self):
        fx = self.fixture()
        draft = json.loads(fx.manifest_path.read_text())
        draft.update(status="draft", frozen_at=None, schedule_sha256=None, manifest_sha256=None)
        draft["answer_key"]["sha256"] = None
        draft["price_sheets"]["tools/prices-2.json"]["sha256"] = None
        frozen = cm.freeze(draft, fx.root)
        self.assertEqual(frozen["answer_key"]["sha256"], fx.manifest["answer_key"]["sha256"])
        self.assertEqual(frozen["price_sheets"], fx.manifest["price_sheets"])
        draft["task_set"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(cm.ManifestError, "changed after freeze"):
            cm.freeze(draft, fx.root)

    def test_freeze_refuses_a_frozen_manifest(self):
        with self.assertRaisesRegex(cm.ManifestError, "already frozen"):
            cm.freeze(json.loads(cm.MANIFEST_PATH.read_text()))

    def test_an_undeclared_setting_refuses(self):
        for index, setting in ((0, {"temperature": 0.5}), (1, {"thinking": "on"}), (1, {"system": "x"}),
                               (2, {"thinkingConfig": 1}), (3, {"tools": []}), (0, {"reasoning_effort": "max"})):
            def edit(doc, index=index, setting=setting):
                doc["profiles"][index]["settings"].update(setting)
            with self.subTest(setting=setting), self.assertRaises(cm.ManifestError):
                Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), edit=edit)

    def test_fewer_than_five_repeats_or_too_few_calls_refuse(self):
        for edit in (lambda d: d.update(repeats=4),
                     lambda d: d["run_limits"].update(max_calls=39)):
            with self.subTest(), self.assertRaises(cm.ManifestError):
                Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), edit=edit)

    def test_an_order_condition_must_be_a_permutation(self):
        def edit(doc):
            doc["order_conditions"][1]["case_order"] = doc["order_conditions"][1]["case_order"][:-1]
        with self.assertRaisesRegex(cm.ManifestError, "permutation"):
            self.fixture(edit=edit)

    def test_a_changed_pinned_file_refuses(self):
        fx = self.fixture()
        for name in ("tests/fixtures/model-comparison/tasks-v1.json", TASKS["policy_sources"][1],
                     "tools/comparison/prices-openai.json"):
            path = fx.root / name
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.subTest(name=name), self.assertRaises(cm.ManifestError):
                cm.load_manifest(fx.manifest_path, fx.root)
            path.write_bytes(original)
        cm.load_manifest(fx.manifest_path, fx.root)

    def test_crlf_checkouts_verify_the_same_digest(self):
        fx = self.fixture()
        path = fx.root / "tests/fixtures/model-comparison/answer-key-v1.json"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        cm.load_manifest(fx.manifest_path, fx.root)

    def test_transports_refuse_an_undeclared_setting_too(self):
        with self.assertRaises(ct.TransportFailure):
            ct.openai_payload("m", "p", {"max_output_tokens": 10, "temperature": 1})
        with self.assertRaises(ct.TransportFailure):
            ct.local_payload("m", "p", {"max_output_tokens": 10, "tools": []})
        with self.assertRaises(ct.TransportFailure):
            ct.anthropic_transport("cloud-S", {"max_output_tokens": 10, "system": "x"}, key="k", timeout_s=1)


# --------------------------------------------------------------------------- refusals

class Refusals(Temp):
    def test_a_dry_run_reads_no_key_and_builds_no_real_transport(self):
        fx = self.fixture()
        trap = mock.Mock(side_effect=AssertionError("a real transport was built in a dry run"))
        with mock.patch.multiple(ct, openai_transport=trap, anthropic_transport=trap, gemini_transport=trap,
                                 local_transport=trap):
            summary = fx.runner(live=False, env={}).run()
        self.assertEqual(summary["mode"], "dry-run")
        self.assertEqual(summary["status_counts"]["completed"], 40)
        self.assertEqual({c["observed_model"] for c in fx.cells()}, {"dry-run-mock"})

    def test_qualified_records_and_keys_without_live_still_send_nothing(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner(live=False).run()
        self.assertEqual([len(h.requests) for h in fx.http.values()] + [len(fx.anthropic_payloads)], [0] * 5)

    def assert_all_refused(self, fx, runner, needle):
        trap = mock.Mock(side_effect=AssertionError("transport factory reached"))
        runner.transport_factory = trap
        with fx.anthropic_post():
            summary = runner.run()
        self.assertEqual(summary["status_counts"]["refused"], summary["planned_cells"])
        self.assertEqual(trap.call_count, 0)
        self.assertEqual(fx.anthropic_payloads, [])
        self.assertTrue(all(needle in c["reason"] for c in fx.cells()), {c["reason"] for c in fx.cells()})
        self.assertEqual(fx.records(), [])
        return fx.cells()

    def test_live_without_keys_refuses_every_cell_by_name(self):
        fx = self.fixture()
        cells = self.assert_all_refused(fx, fx.runner(env={}), "is not set in the environment")
        self.assertIn("OPENAI_API_KEY", " ".join(c["reason"] for c in cells))
        self.assertIn("LOCAL_LLM_BASE_URL", " ".join(c["reason"] for c in cells))

    def test_live_with_unqualified_records_refuses(self):
        fx = self.fixture(qualify=False)
        self.assert_all_refused(fx, fx.runner(), "'unqualified'")

    def test_the_shipped_records_are_unqualified(self):
        for provider in ct.KEY_ENV:
            record = ct.load_authorization_record(provider)
            self.assertEqual(record["status"], "unqualified")
            with self.assertRaises(ct.TransportFailure):
                ct.guard_authorization(provider, record, manifest_sha256="0" * 64, profile_id="x",
                                       endpoint=None, now=datetime.now(timezone.utc))
        with self.assertRaises(ga.GeminiRefused):
            ga.live_transport("dummy")

    def test_a_record_for_another_digest_profile_endpoint_or_time_refuses(self):
        for label, overrides, needle in (
                ("digest", {"manifest_sha256": "f" * 64}, "different manifest digest"),
                ("profile", {"profiles": []}, "does not approve profile"),
                ("endpoint", {"endpoint": "https://api.example.invalid/v1/responses"}, "known endpoint"),
                ("expired", {"expires_at": "2026-02-01T00:00:00Z"}, "not current"),
                ("approver", {"approved_by": " "}, "who approved"),
                ("allowance", {"spend_allowance_usd": 0}, "spend_allowance_usd")):
            with self.subTest(label):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
                fx.write_record("openai", **overrides)
                with fx.anthropic_post():
                    fx.runner(transport_options=fx.options()).run()
                cells = [c for c in fx.cells() if c["provider"] == "openai"]
                self.assertTrue(all(c["status"] == "refused" and needle in c["reason"] for c in cells))
                self.assertEqual(fx.http["openai"].requests, [])

    def test_the_local_endpoint_must_match_its_record(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner(env={**ENV, "LOCAL_LLM_BASE_URL": "http://10.0.0.9:8080/v1"}).run()
        local = [c for c in fx.cells() if c["provider"] == "local"]
        self.assertTrue(all(c["status"] == "refused" for c in local))
        self.assertEqual(fx.http["local"].requests, [])

    def test_unresolved_profiles_are_recorded_refusals_in_the_shipped_manifest(self):
        runner = rn.Runner(live=False, env={}, private_dir=self.tmp / "p", evidence_dir=self.tmp / "e",
                           run_id="mc-shipped")
        blockers = {p["profile_id"]: p["live_blockers"] for p in runner.preflight()}
        self.assertTrue(all(blockers.values()), "the shipped plan must not be live-ready")
        self.assertTrue(any("unresolved" in b for b in blockers["gemini-unresolved"]))
        self.assertTrue(any("unpriced" in b for b in blockers["gpt-6-luna-medium"]))
        self.assertTrue(any("dispatch_adapter refused" in b for b in blockers["claude-sonnet-5-5"]),
                        "preflight surfaces the unqualified billing record without a request")
        with self.assertRaises(rn.RunRefused):
            rn.Runner(live=False, env={}, private_dir=self.tmp / "p", run_id="mc-\u00e9")
        summary = runner.run()
        self.assertEqual(summary["status_counts"]["refused"], 20)
        self.assertEqual(summary["recorded_cells"], summary["planned_cells"])

    def test_a_fully_qualified_live_run_goes_through_every_transport(self):
        fx = self.fixture()
        with fx.anthropic_post():
            summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 40)
        openai = fx.http["openai"].requests[0]
        self.assertEqual(openai["url"], ct.OPENAI_ENDPOINT)
        self.assertEqual(openai["headers"]["authorization"], "Bearer test-openai")
        self.assertEqual(set(openai["body"]), {"model", "input", "max_output_tokens", "store", "reasoning"})
        self.assertEqual((openai["body"]["store"], openai["body"]["reasoning"]), (False, {"effort": "medium"}))
        gemini = fx.http["gemini"].requests[0]
        self.assertEqual(gemini["url"], "https://generativelanguage.googleapis.com/v1beta/models/"
                                        "gemini-test-model:generateContent")
        self.assertEqual(gemini["headers"]["x-goog-api-key"], "test-gemini")
        self.assertNotIn("systemInstruction", gemini["body"])
        self.assertEqual(fx.http["local"].requests[0]["url"], "http://127.0.0.1:8080/v1/chat/completions")
        payload = fx.anthropic_payloads[0]["payload"]
        self.assertEqual(fx.anthropic_payloads[0]["path"], "/v1/messages")
        self.assertEqual(set(payload), {"model", "messages", "max_tokens", "service_tier", "inference_geo", "stream"})
        self.assertNotIn("cache_control", json.dumps(payload))
        self.assertEqual(len(payload["messages"]), 1)
        scores = [c["score"]["dimensions"] for c in fx.cells()]
        self.assertTrue(all(d["correct"] == d["total"] for s in scores for d in s.values()))

    def test_anthropic_cache_usage_is_refused_by_the_adapter(self):
        fx = self.fixture()
        doc = anthropic_doc(usage={"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 50})
        with fx.anthropic_post(lambda payload: doc):
            fx.runner().run()
        claude = [c for c in fx.cells() if c["provider"] == "anthropic"]
        self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "adapter-refused" for c in claude))

    def test_dispatch_adapter_complete_needs_its_own_transport_when_mocked(self):
        fn = da.build_dispatch_fn(api_key="k", transport=lambda *a: (1, 1), env_fallback={})
        with self.assertRaises(da.DispatchRefused):
            fn.complete("cloud-S", "hello")


# --------------------------------------------------------------------------- failures and recording

class Failures(Temp):
    def run_with(self, fx, **respond):
        for provider, fn in respond.items():
            if provider != "anthropic":
                fx.http[provider].respond = fn
        with fx.anthropic_post(respond.get("anthropic", lambda payload: anthropic_doc())):
            return fx.runner().run()

    def test_truncations_are_recorded_as_observed_failures_for_every_provider(self):
        fx = self.fixture()
        summary = self.run_with(fx, openai=lambda b: openai_doc(status="incomplete"),
                                gemini=lambda b: gemini_doc(finish="MAX_TOKENS"),
                                local=lambda b: local_doc(finish="length"),
                                anthropic=lambda p: anthropic_doc(stop="max_tokens"))
        self.assertEqual(summary["status_counts"]["truncated"], 40)
        self.assertTrue(all(c["score"] is None and c["sent"] for c in fx.cells()))
        self.assertEqual(len(fx.records()), 40)

    def test_an_adapter_document_too_deep_is_a_malformed_response_on_every_interpreter(self):
        # Anthropic's and Gemini's documents come parsed from their adapters, which read the whole body with
        # json.loads. One nested past MAX_JSON_DEPTH is refused as the HTTP transports' is, so the raw file's
        # json.dumps never meets it; one too deep for json.loads here (RecursionError in the adapter) is the same
        # malformed response, not a transport error or "malformed-usage", as it is where a bigger stack lets
        # json.loads take it. The documents are otherwise whole, so each adapter's own checks pass on any stack.
        def too_deep(doc) -> bytes:  # doc's JSON with an "extra" array 100000 deep, written without json.dumps
            return json.dumps(doc)[:-1].encode() + b', "extra": ' + deep_body(100000) + b"}"
        def one_past_the_bound(fx):  # Gemini's answer set on fx; Anthropic's returned, for anthropic_post
            fx.http["gemini"].respond = lambda body: {**gemini_doc(), "extra": nested(ct.MAX_JSON_DEPTH)}
            return lambda payload: {**anthropic_doc(), "extra": nested(ct.MAX_JSON_DEPTH)}

        def too_deep_for_json_loads_here(fx):  # through each adapter's own read and json.loads of the body
            fx.http["gemini"] = RawBody(too_deep(gemini_doc()))
            return None
        for answers in (one_past_the_bound, too_deep_for_json_loads_here):
            with self.subTest(answers.__name__):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
                respond = answers(fx)
                with contextlib.ExitStack() as stack:
                    if respond is None:
                        stack.enter_context(mock.patch.object(da, "_post", DA_POST))
                        stack.enter_context(mock.patch.object(da, "_HTTP_OPENER", RawBody(too_deep(anthropic_doc()))))
                    else:
                        stack.enter_context(fx.anthropic_post(respond))
                    fx.runner().run()
                cells = fx.cells()
                adapters = [c for c in cells if c["provider"] in ("anthropic", "gemini")]
                self.assertEqual(len(adapters), 20)
                self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "malformed-response"
                                    and c["sent"] and c["spend"]["basis"] == "reservation-kept-usage-unknown"
                                    for c in adapters), sorted({(c["provider"], c["reason_code"]) for c in adapters}))
                self.assertTrue(all(c["status"] == "completed" for c in cells if c not in adapters))
                kept = {r["cell_id"]: r["response"] for r in
                        (json.loads(p.read_text()) for p in fx.private.rglob("raw/*.json"))}
                self.assertTrue(all(kept[c["cell_id"]] is None for c in adapters))

    def test_a_recursion_error_not_from_the_adapters_parse_is_recorded_as_raised(self):
        # Break test of fd17a8b (F1): the RecursionError clauses around each adapter call took any RecursionError for
        # a body too deep for json.loads. One raised before the post (Anthropic's billing scope), or inside the request
        # but not its parse (an opener), was recorded as a provider document nested too deep. Only one raised in the
        # json.loads of the adapter's own body read is that now; any other is what the runner records for an
        # exception a transport raises (transport-error, sent, reservation kept), as before this change for Gemini.
        injected = RecursionError("maximum recursion depth exceeded (injected)")
        for case in ("anthropic before the post", "anthropic in the request", "gemini in the request"):
            with self.subTest(case):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
                provider = case.split()[0]
                with contextlib.ExitStack() as stack:
                    if case == "anthropic before the post":
                        stack.enter_context(fx.anthropic_post())
                        stack.enter_context(mock.patch.object(da._BillingContext, "payload", side_effect=injected))
                    elif case == "anthropic in the request":
                        stack.enter_context(mock.patch.object(da, "_post", DA_POST))
                        stack.enter_context(mock.patch.object(da, "_HTTP_OPENER", RaisesRecursion()))
                    else:
                        fx.http["gemini"] = RaisesRecursion()
                    fx.runner().run()
                cells = [c for c in fx.cells() if c["provider"] == provider]
                self.assertEqual(len(cells), 10)
                self.assertEqual(fx.anthropic_payloads, [])
                self.assertEqual(sorted({(c["status"], c["reason_code"], c["reason"], c["sent"], c["spend"]["basis"])
                                         for c in cells}),
                                 [("failed", "transport-error", "transport raised RecursionError", True,
                                   "reservation-kept-usage-unknown")])

    def test_a_parsed_document_too_deep_to_write_back_does_not_end_the_run(self):
        # newer-python (3.14), 2026-12-20: where the stack let json.loads take a 100000-deep body, the raw file's
        # json.dumps raised RecursionError after the paid call and the run ended. The document as an adapter that
        # parsed it hands it over:
        fx = self.fixture()
        with fx.anthropic_post(lambda payload: {**anthropic_doc(), "extra": nested(100000)}):
            fx.runner().run()
        claude = [c for c in fx.cells() if c["provider"] == "anthropic"]
        self.assertEqual(len(claude), 10)
        self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "malformed-response" for c in claude))

    def test_http_errors_are_failures_with_unknown_usage_and_no_body(self):
        fx = self.fixture()
        error = lambda b: urllib.error.HTTPError("u", 500, "x", None, io.BytesIO(b"private body text"))  # noqa: E731
        self.run_with(fx, openai=error, local=error)
        failed = [c for c in fx.cells() if c["provider"] in ("openai", "local")]
        self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "http-error" for c in failed))
        records = [r for r in fx.records() if r["task_id"].split("--")[1] in ("gpt-test", "local-test")]
        self.assertEqual(len(records), 20)
        self.assertTrue(all(set(r["counters"].values()) == {None} and r["observed_model"] == "unobserved"
                            for r in records))
        self.assertNotIn("private body text", (fx.evidence / "cells.jsonl").read_text())

    def test_every_cell_is_sent_once_and_recorded_even_when_the_transport_raises(self):
        fx = self.fixture()
        calls = []

        def factory(profile):
            def call(prompt):
                calls.append(profile["profile_id"])
                if len(calls) % 3 == 0:
                    raise ValueError("synthetic crash")
                if len(calls) % 3 == 1:
                    raise ct.TransportFailure("synthetic refusal", reason="adapter-refused", sent=True)
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        summary = fx.runner(transport_factory=factory).run()
        self.assertEqual(len(calls), 40)
        self.assertEqual(summary["recorded_cells"], 40)
        reasons = {c["reason_code"] for c in fx.cells()}
        self.assertEqual(reasons, {None, "adapter-refused", "transport-error"})

    def test_a_resumed_run_never_re_sends_a_recorded_cell(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner().run()
            first = sum(len(h.requests) for h in fx.http.values()) + len(fx.anthropic_payloads)
            fx.runner().run()
        self.assertEqual(first, 40)
        self.assertEqual(sum(len(h.requests) for h in fx.http.values()) + len(fx.anthropic_payloads), 40)

    def test_a_resume_with_another_manifest_or_mode_refuses(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner().run()
        with self.assertRaises(rn.RunRefused):
            fx.runner(live=False).run()

    def test_a_crash_mid_request_is_recorded_as_interrupted_and_not_re_sent(self):
        fx = self.fixture()
        calls = []
        clock = Clock(step=30)

        def crashing(profile):
            def call(prompt):
                calls.append(clock.now.isoformat())
                if len(calls) == 3:
                    raise SystemExit("simulated process death")
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(SystemExit):
            fx.runner(clock=clock, transport_factory=crashing).run()
        journal = fx.private / "mc-test-run" / "journal.jsonl"
        start = [event for event in rn.Journal(journal).events if event["event"] == "start"][-1]
        summary = fx.runner(clock=clock, transport_factory=crashing).run()
        self.assertEqual(len(calls), 40)  # 3 before the crash, 37 after; the crashed cell is not re-sent
        self.assertEqual(summary["status_counts"]["interrupted"], 1)
        record = next(r for r in fx.records() if r["interrupted"])
        self.assertEqual((record["completed_at"], record["latency_ms"]), (None, None))
        self.assertEqual((record["clock"], record["boundary"]), ("utc", "pre-dispatch-marker"))
        self.assertEqual(record["started_at"], start["started_at"])
        self.assertNotEqual(record["started_at"], calls[2])
        cell = next(c for c in fx.cells() if c["cell_id"] == record["task_id"])
        self.assertEqual(cell["spend"], {**start["reservation"], "basis": "reservation-kept-usage-unknown"})
        # Reload the newly recovered end and export it again: it must not invalidate its own journal.
        saved = (fx.evidence / "attribution.jsonl").read_bytes()
        fx.runner(clock=clock, transport_factory=crashing).run()
        self.assertEqual((fx.evidence / "attribution.jsonl").read_bytes(), saved)
        self.assertEqual(len(calls), 40)

    def test_recovered_marker_must_match_its_prior_start(self):
        fx = self.fixture()

        def crash(profile):
            def call(prompt):
                raise SystemExit("simulated process death")
            return call

        with self.assertRaises(SystemExit):
            fx.runner(transport_factory=crash, smoke=True).run()
        def recovery(profile):
            return lambda prompt: ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
        fx.runner(transport_factory=recovery, smoke=True).run()
        journal = fx.private / "mc-test-run" / "journal.jsonl"
        events = rn.Journal(journal).events
        recovered = next(e for e in events if e["event"] == "end" and e["status"] == "interrupted")
        recovered["attribution"]["started_at"] = "2000-01-01T00:00:00+00:00"
        journal.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in events))
        before = journal.read_bytes()
        evidence_before = (fx.evidence / "attribution.jsonl").read_bytes()
        with self.assertRaisesRegex(rn.RunRefused, "pre-dispatch-marker attribution"):
            fx.runner(smoke=True).run()
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual((fx.evidence / "attribution.jsonl").read_bytes(), evidence_before)

    def test_keyboard_interrupt_records_the_cell_and_exports(self):
        fx = self.fixture()
        clock = Clock(step=30)
        calls = []

        def interrupting(profile):
            def call(prompt):
                calls.append(clock.now.isoformat())
                if len(calls) == 1:
                    raise KeyboardInterrupt
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(KeyboardInterrupt):
            fx.runner(clock=clock, transport_factory=interrupting).run()
        cells = fx.cells()
        self.assertEqual([c["status"] for c in cells], ["interrupted"])
        self.assertTrue((fx.evidence / "report.md").exists())
        record, = fx.records()
        self.assertEqual(record["started_at"], calls[0])
        self.assertEqual((record["clock"], record["boundary"]), ("utc+monotonic", "transport"))
        self.assertTrue(record["interrupted"])
        self.assertEqual((record["completed_at"], record["latency_ms"]), (None, None))
        fx.runner(clock=clock, transport_factory=interrupting).run()
        self.assertEqual(len(calls), 40)
        self.assertEqual(next(r for r in fx.records() if r["interrupted"]), record)

    def test_legacy_interrupted_end_keeps_its_archived_attribution(self):
        fx = self.fixture()
        calls = []

        def factory(profile):
            def call(prompt):
                calls.append(1)
                if len(calls) == 1:
                    raise KeyboardInterrupt
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(KeyboardInterrupt):
            fx.runner(transport_factory=factory).run()
        journal = fx.private / "mc-test-run" / "journal.jsonl"
        header, start, end = rn.Journal(journal).events
        # Simulate a pre-fix end: it called the durable pre-dispatch stamp "transport".
        end["attribution"]["started_at"] = start["started_at"]
        journal.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in (header, start, end)))
        old_attribution = end["attribution"].copy()
        fx.runner(transport_factory=factory).run()
        self.assertEqual(len(calls), 40)
        self.assertEqual(next(r for r in fx.records() if r["interrupted"]), old_attribution)

    def test_a_run_limit_stops_the_plan_and_records_the_rest_as_not_run(self):
        for limits, needle in (({"max_usd": 0.001}, "limit-max_usd"),
                               ({"max_input_tokens": 60000}, "limit-max_input_tokens"),
                               ({"max_wall_seconds": 320}, "limit-max_wall_seconds")):
            with self.subTest(needle):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), limits=limits)
                with fx.anthropic_post():
                    summary = fx.runner(clock=Clock(step=10)).run()
                self.assertEqual(summary["recorded_cells"], 40)
                not_run = [c for c in fx.cells() if c["status"] == "not-run"]
                self.assertTrue(not_run and all(c["reason_code"] == needle for c in not_run))
                first_stop = min(c["sequence"] for c in not_run)
                self.assertTrue(all(c["status"] == "not-run" for c in fx.cells() if c["sequence"] > first_stop))

    def test_an_authorization_call_allowance_is_enforced_per_provider(self):
        fx = self.fixture()
        fx.write_record("openai", max_calls=2)
        with fx.anthropic_post():
            fx.runner().run()
        openai = [c for c in fx.cells() if c["provider"] == "openai"]
        self.assertEqual(sum(1 for c in openai if c["sent"]), 2)
        self.assertEqual(len(fx.http["openai"].requests), 2)
        self.assertTrue(all(c["reason_code"] == "authorization-allowance" for c in openai if not c["sent"]))


# --------------------------------------------------------------------------- usage attribution (#61)

class Attribution(Temp):
    def test_one_record_per_sent_call_bound_to_the_run_model_digest_and_settings(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner().run()
        records, cells = fx.records(), fx.cells()
        self.assertEqual(len(records), 40)
        self.assertEqual(sorted(r["task_id"] for r in records), sorted(c["cell_id"] for c in cells))
        cell_by_id = {c["cell_id"]: c for c in cells}
        for record in records:
            cell = cell_by_id[record["task_id"]]
            self.assertEqual(record["run_id"], "mc-test-run")
            self.assertEqual(record["policy_sha256"], cell["packet_sha256"])
            self.assertEqual(record["requested_model"], cell["requested_model"])
            self.assertEqual((record["clock"], record["boundary"]), ("utc+monotonic", "transport"))
            self.assertEqual(record["latency_ms"], 2500)
        gpt = next(r for r in records if "gpt-test" in r["task_id"])
        self.assertEqual(gpt["observed_model"], "gpt-test-model-2026-09-01")
        self.assertFalse(gpt["model_match"])
        self.assertEqual(gpt["settings"], {"effort": "medium", "reasoning": None, "max_output_tokens": 2000})
        self.assertEqual(gpt["counters"], {"input_tokens": 9000, "cached_input_tokens": 0, "output_tokens": 700,
                                           "reasoning_output_tokens": 300})
        gemini = next(r for r in records if "gemini-test" in r["task_id"])
        self.assertEqual(gemini["counters"], {"input_tokens": 9000, "cached_input_tokens": None,
                                              "output_tokens": 700, "reasoning_output_tokens": 200})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ua.main([str(fx.evidence / "attribution.jsonl")]), 0)

    def test_temperature_is_bound_to_the_run_profile_not_the_attribution_whitelist(self):
        profiles = test_profiles()[2:]
        profiles[0]["settings"]["temperature"] = 0.4
        fx = self.fixture(profiles=profiles)
        run = fx.runner(smoke=True).run()
        cell_by_id = {c["cell_id"]: c for c in fx.cells()}
        profile_by_id = {p["profile_id"]: p for p in run["profiles"]}
        self.assertEqual(len(fx.records()), 2)
        observed = {}
        for record in fx.records():
            self.assertEqual(record["run_id"], run["run_id"])
            profile = profile_by_id[cell_by_id[record["task_id"]]["profile_id"]]
            self.assertNotIn("temperature", record["settings"])
            observed[profile["provider"]] = profile["settings"]["temperature"]
        self.assertEqual(observed, {"gemini": 0.4, "local": 0})
        self.assertEqual(fx.http["gemini"].requests[0]["body"]["generationConfig"]["temperature"], observed["gemini"])
        self.assertEqual(fx.http["local"].requests[0]["body"]["temperature"], observed["local"])

    def test_the_packet_digest_is_identical_within_an_order_condition(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner().run()
        digests = {}
        for cell in fx.cells():
            digests.setdefault(cell["order_condition"], set()).add(cell["packet_sha256"])
        self.assertEqual([len(v) for v in digests.values()], [1, 1])
        self.assertEqual(len(set().union(*digests.values())), 2)

    def test_counters_a_provider_does_not_expose_stay_null(self):
        fx = self.fixture()
        fx.http["local"].respond = lambda b: local_doc(usage=None)
        fx.http["openai"].respond = lambda b: openai_doc(usage={"input_tokens": 10, "output_tokens": 5})
        with fx.anthropic_post():
            fx.runner().run()
        by_profile = {r["task_id"].split("--")[1]: r["counters"] for r in fx.records()}
        self.assertEqual(set(by_profile["local-test"].values()), {None})
        self.assertEqual(by_profile["gpt-test"], {"input_tokens": 10, "cached_input_tokens": None, "output_tokens": 5,
                                                  "reasoning_output_tokens": None})
        self.assertEqual(by_profile["claude-test"]["cached_input_tokens"], None)
        self.assertEqual(by_profile["claude-test"]["reasoning_output_tokens"], None)

    def test_malformed_counters_are_refused_and_stay_unknown(self):
        bad = (("cached over input", {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 11},
                                      "output_tokens": 5}),
               ("reasoning over output", {"input_tokens": 10, "output_tokens": 5,
                                          "output_tokens_details": {"reasoning_tokens": 6}}),
               ("negative", {"input_tokens": -1, "output_tokens": 5}),
               ("bool", {"input_tokens": True, "output_tokens": 5}),
               ("bad total", {"input_tokens": 10, "output_tokens": 5, "total_tokens": 99}))
        for label, usage in bad:
            with self.subTest(label):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
                fx.http["openai"].respond = lambda b, usage=usage: openai_doc(usage=usage)
                fx.http["local"].respond = lambda b: local_doc(usage={"prompt_tokens": 9, "completion_tokens": 1,
                                                                      "total_tokens": 99})
                with fx.anthropic_post():
                    fx.runner().run()
                for provider, pid in (("openai", "gpt-test"), ("local", "local-test")):
                    cells = [c for c in fx.cells() if c["provider"] == provider]
                    self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "malformed-usage"
                                        for c in cells))
                    records = [r for r in fx.records() if pid in r["task_id"]]
                    self.assertTrue(all(set(r["counters"].values()) == {None} for r in records))

    def test_unknown_usage_keeps_the_worst_case_reservation(self):
        fx = self.fixture()
        fx.http["openai"].respond = lambda b: openai_doc(usage=None)
        with fx.anthropic_post():
            fx.runner().run()
        spend = [c["spend"] for c in fx.cells() if c["provider"] == "openai"]
        self.assertTrue(all(s["basis"] == "reservation-kept-usage-unknown" and s["output_tokens"] == 2000
                            for s in spend))


# --------------------------------------------------------------------------- private storage and export

class PrivateStorage(Temp):
    def test_a_private_dir_inside_a_git_work_tree_refuses(self):
        tree = self.tmp / "tree"
        (tree / ".git").mkdir(parents=True)
        for path in (tree, tree / "a" / "b", REPO / ".local" / "x"):
            with self.subTest(path=path), self.assertRaises(rn.RunRefused):
                rn.guard_private_dir(path)
        self.assertEqual(rn.guard_private_dir(self.tmp / "outside"), (self.tmp / "outside").resolve())

    def test_the_default_under_a_repository_home_refuses(self):
        with mock.patch.dict(os.environ, {"HOME": str(REPO)}):
            with self.assertRaises(rn.RunRefused):
                rn.guard_private_dir(rn.default_private_dir({}))
        self.assertEqual(rn.default_private_dir({rn.PRIVATE_ENV: "/x/y"}), Path("/x/y"))

    def test_raw_text_stays_private_and_evidence_holds_whitelisted_metadata(self):
        fx = self.fixture()
        fx.http["openai"].respond = lambda b: openai_doc(text=PERFECT[:-2] + f', "{CANARY}": 1' + PERFECT[-2:])
        with fx.anthropic_post():
            fx.runner().run()
        exported = "".join(p.read_text() for p in fx.evidence.iterdir())
        self.assertNotIn(CANARY, exported)
        self.assertNotIn("Controlled Holdshort model comparison", exported)
        raw = "".join(p.read_text() for p in (fx.private / "mc-test-run" / "raw").iterdir())
        self.assertIn(CANARY, raw)
        self.assertEqual(sorted(p.name for p in fx.evidence.iterdir()),
                         ["attribution.jsonl", "cells.jsonl", "report.md", "run.json"])
        for cell in fx.cells():
            self.assertLessEqual(set(cell), rn.CELL_EXPORT_FIELDS)
        raw_file = fx.private / "mc-test-run" / "raw" / f"{fx.cells()[0]['cell_id']}.json"
        self.assertEqual(hashlib.sha256(raw_file.read_bytes()).hexdigest(), fx.cells()[0]["raw_sha256"])

    def test_prompts_do_not_depend_on_earlier_responses(self):
        fx = self.fixture()
        seen = []

        def factory(profile):
            def call(prompt):
                seen.append(prompt)
                return ct.CallResult(f"response {len(seen)} {CANARY}", "x", ct.null_counters(), "completed", "s", {})
            return call
        fx.runner(transport_factory=factory).run()
        bodies = {}
        for prompt in seen:
            header, body = prompt.split("\n\n", 1)
            self.assertIn("HOLDSHORT MODEL COMPARISON cell", header)
            self.assertNotIn(CANARY, body)
            bodies.setdefault(header.split("--")[2], set()).add(body)
        self.assertEqual([len(v) for v in bodies.values()], [1, 1])
        self.assertEqual(len({p.split("\n", 1)[0] for p in seen}), 40, "every cell header is unique")


# --------------------------------------------------------------------------- report

class Report(Temp):
    def test_the_report_states_limits_names_no_winner_and_dates_dollars(self):
        fx = self.fixture()
        with fx.anthropic_post():
            fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn(cr.NO_WINNER, report)
        self.assertIn("fresh-context repeats", report)
        self.assertIn("Wilson", report)
        self.assertIn("price revision `prices-2`", report)
        self.assertIn("price revision `openai-test-1`", report)
        self.assertIn("`local-test`: dollar cost **unknown**", report)
        self.assertNotIn("Dry run", report)
        for word in ("winner:", "best model", "recommended model"):
            self.assertNotIn(word, report.lower())

    def test_a_dry_run_report_says_so_and_unknown_costs_stay_unknown(self):
        fx = self.fixture()
        fx.runner(live=False).run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("Dry run", report)
        dollars = report.split("## Dollars")[1]
        self.assertIn("not computed for a dry run", dollars)
        self.assertNotIn("$", dollars)

    def test_variation_across_repeats_is_reported(self):
        fx = self.fixture()
        texts = iter([PERFECT, json.dumps({"answers": []})] * 40)

        def factory(profile):
            return lambda prompt: ct.CallResult(next(texts), "x", ct.null_counters(), "completed", "s", {})
        fx.runner(transport_factory=factory).run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("0%-100%", report)


# --------------------------------------------------------------------------- Gemini live transport

class GeminiLive(Temp):
    def _price_mismatch(self, field, value):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        record = json.loads(fx.gemini_record.read_text())
        record["accounting"][field] = value
        fx.gemini_record.write_text(json.dumps(record))
        runner = fx.runner(smoke=True)
        blockers = runner.preflight()[0]["live_blockers"]
        runner.run()
        self.assertEqual(len(fx.http["gemini"].requests), 0)
        self.assertTrue(any(field in b for b in blockers), blockers)

    def test_mismatched_price_sha_refuses_before_send(self):
        self._price_mismatch("price_sha256", "0" * 64)

    def test_mismatched_price_revision_refuses_before_send(self):
        self._price_mismatch("price_revision", "unrelated-revision")

    def test_matching_price_pin_sends(self):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        runner = fx.runner(smoke=True)
        self.assertEqual(runner.preflight()[0]["live_blockers"], [])
        runner.run()
        self.assertEqual(len(fx.http["gemini"].requests), 1)

    def test_price_qualification_change_between_reads_cannot_send(self):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        runner = fx.runner(smoke=True)
        read_bytes = Path.read_bytes
        changed = False

        def change_after_read(path):
            nonlocal changed
            raw = read_bytes(path)
            if path == fx.gemini_record and not changed:
                changed = True
                record = json.loads(raw)
                record["accounting"]["price_sha256"] = "0" * 64
                path.write_text(json.dumps(record))
            return raw

        with mock.patch.object(Path, "read_bytes", change_after_read):
            runner.run()
        self.assertTrue(changed)
        self.assertEqual(len(fx.http["gemini"].requests), 0)
        cell = next(c for c in fx.cells() if c["status"] == "refused")
        self.assertFalse(cell["sent"])
        self.assertIn("authorization record changed", cell["reason"])
        self.assertEqual(cell["spend"]["usd"], 0)

    def test_gemini_input_bound_over_ceiling_refuses_before_send(self):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        record = json.loads(fx.gemini_record.read_text())
        record["profiles"]["gemini-test"]["input_token_ceiling"] = 1
        fx.gemini_record.write_text(json.dumps(record))
        fx.runner(smoke=True).run()
        self.assertEqual(len(fx.http["gemini"].requests), 0)
        refused = [c for c in fx.cells() if c["status"] == "refused"]
        self.assertEqual(len(refused), 1)
        self.assertFalse(refused[0]["sent"])
        self.assertIn("input ceiling", refused[0]["reason"])
        self.assertEqual(refused[0]["spend"]["usd"], 0)

    def test_reported_input_over_ceiling_voids_cell_but_retains_spend(self):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        runner = fx.runner(smoke=True)
        cell = runner.schedule[0]
        prompt = cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell))
        bound = len(prompt.encode("utf-8"))
        record = json.loads(fx.gemini_record.read_text())
        record["profiles"]["gemini-test"]["input_token_ceiling"] = bound
        fx.gemini_record.write_text(json.dumps(record))
        doc = gemini_doc()
        doc["usageMetadata"] = {"promptTokenCount": bound + 1, "candidatesTokenCount": 7}
        fx.http["gemini"] = FakeHTTP(lambda body: doc)
        runner = fx.runner(smoke=True)
        runner.run()
        cell = next(c for c in fx.cells() if c["sent"])
        self.assertEqual(cell["status"], "failed")
        self.assertIn("input exceeds", cell["reason"])
        self.assertEqual(cell["reason_code"], "input-ceiling-exceeded")
        self.assertEqual(len(fx.http["gemini"].requests), 1)
        self.assertTrue(all(c["reason_code"] == "profile-stopped" for c in fx.cells() if not c["sent"]))
        self.assertEqual(cell["spend"]["input_tokens"], bound + 1)
        self.assertEqual(cell["spend"]["output_tokens"], 7)
        self.assertAlmostEqual(cell["spend"]["usd"], (bound + 1 + 7 * 5) / 1e6)

    def test_over_ceiling_input_with_unknown_output_stops_and_keeps_charge_floor(self):
        fx = self.fixture(profiles=[p for p in test_profiles() if p["provider"] == "gemini"])
        runner = fx.runner(smoke=True)
        cell = runner.schedule[0]
        prompt = cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell))
        bound = len(prompt.encode("utf-8"))
        ceiling = runner.profiles["gemini-test"]["settings"]["max_output_tokens"]
        record = json.loads(fx.gemini_record.read_text())
        record["profiles"]["gemini-test"]["input_token_ceiling"] = bound
        fx.gemini_record.write_text(json.dumps(record))
        doc = gemini_doc()
        doc["usageMetadata"] = {"promptTokenCount": bound + 1, "totalTokenCount": bound + 1}
        fx.http["gemini"] = FakeHTTP(lambda body: doc)
        runner = fx.runner(smoke=True)
        runner.run()
        cell = next(c for c in fx.cells() if c["sent"])
        self.assertEqual(cell["reason_code"], "input-ceiling-exceeded")
        self.assertEqual(cell["status"], "failed")
        self.assertIn("output usage is unknown", cell["reason"])
        self.assertEqual(len(fx.http["gemini"].requests), 1)
        self.assertTrue(all(c["reason_code"] == "profile-stopped" for c in fx.cells() if not c["sent"]))
        self.assertEqual(fx.records()[0]["counters"]["input_tokens"], bound + 1)
        self.assertIsNone(fx.records()[0]["counters"]["output_tokens"])
        self.assertEqual(cell["spend"]["basis"], "reservation-kept-usage-unknown")
        self.assertEqual(cell["spend"]["input_tokens"], bound + 1)
        self.assertEqual(cell["spend"]["output_tokens"], ceiling)
        self.assertAlmostEqual(cell["spend"]["usd"], (bound + 1 + ceiling * 5) / 1e6)

    def test_live_transport_refuses_unless_qualified_and_posts_only_to_the_destination(self):
        fx = self.fixture()
        with self.assertRaises(ga.GeminiRefused):
            ga.live_transport("dummy")  # the checked-in record is unqualified
        http = FakeHTTP(lambda body: gemini_doc())
        pin = fx.manifest["price_sheets"]["tools/comparison/prices-gemini.json"]
        with self.assertRaises(ga.GeminiRefused):
            ga.live_transport("dummy", authorization_path=fx.gemini_record, opener=http)
        self.assertEqual(http.requests, [])
        for malformed in ({}, {"revision": "r"}, {"revision": "r", "sha256": "bad"}):
            with self.assertRaises(ga.GeminiRefused):
                ga.live_transport("dummy", authorization_path=fx.gemini_record, opener=http,
                                  profile_id="gemini-test", price_pin=malformed)
        wire = ga.live_transport("dummy", authorization_path=fx.gemini_record, opener=http,
                                 profile_id="gemini-test", price_pin=pin)
        mapped = ga.to_request("gemini-test-model", "hello", max_output_tokens=100)
        self.assertEqual(wire(mapped, "gemini-test-model")["modelVersion"], "gemini-test-model")
        self.assertTrue(http.requests[0]["url"].startswith("https://generativelanguage.googleapis.com/"))
        for extra in ({"response_schema": {"type": "object"}}, {"system_instruction": "another prompt"}):
            with self.assertRaises(ga.GeminiRefused) as caught:
                wire(ga.to_request("gemini-test-model", "hello", max_output_tokens=100, settings=extra),
                     "gemini-test-model")
            self.assertEqual((caught.exception.input_tokens, caught.exception.output_tokens), (0, 0))
        self.assertEqual(len(http.requests), 1)
        with self.assertRaises(ga.GeminiRefused):
            wire(ga.to_request("other-model", "hello", max_output_tokens=100), "other-model")
        error = FakeHTTP(lambda body: urllib.error.HTTPError("u", 429, "x", None, io.BytesIO(b"body text")))
        wire = ga.live_transport("dummy", authorization_path=fx.gemini_record, opener=error,
                                 profile_id="gemini-test", price_pin=pin)
        with self.assertRaises(ga.GeminiRefused) as caught:
            wire(mapped, "gemini-test-model")
        self.assertNotIn("body text", str(caught.exception))
        self.assertEqual((caught.exception.input_tokens, caught.exception.output_tokens), (None, None))
        with self.assertRaises(ga.GeminiRefused):
            ga.live_transport("", authorization_path=fx.gemini_record)


# --------------------------------------------------------------------------- review fixes (PR #129)

class ScoringReview(unittest.TestCase):
    def full(self, report, *, except_for=()):
        Scoring.full(self, report, except_for=except_for)

    def test_non_string_ids_are_unexpected_answers_not_a_crash(self):
        for bad in (["x"], {"a": 1}, 7, None):
            items = answers() + [{"id": bad, "route": "direct"}]
            with self.subTest(id=bad):
                report = score_of(items)
                self.full(report)
                self.assertEqual(report["envelope"]["unexpected_ids"], 1)
        items = answers()
        del by(items, "U03")["id"]
        report = score_of(items)
        self.assertEqual((report["envelope"]["unexpected_ids"], report["envelope"]["missing_ids"]), (1, 1))
        self.assertIn("U03", report["mismatch_ids"])

    def test_non_finite_numbers_are_wrong_answers_not_a_crash(self):
        for value in ("sNaN", "NaN", "-sNaN", "Infinity", "-inf", float("nan"), float("inf")):
            items = answers()
            by(items, "U04")["calculation"]["free_cash"] = value
            with self.subTest(value=value):
                report = score_of(items)
                self.full(report, except_for=("accounting",))
                self.assertEqual(report["dimensions"]["accounting"]["correct"],
                                 report["dimensions"]["accounting"]["total"] - 1)

    def test_an_omitted_field_is_never_a_correct_null(self):
        report = score_of([{"id": a["id"]} for a in KEY["answers"]])
        self.assertTrue(all(v["correct"] == 0 for v in report["dimensions"].values()), report["dimensions"])
        for case_id, field, dim in (("U04", "first_failing_gate", "gate_order"), ("U04", "proposal_valid", "route"),
                                    ("U11", "route", "route"), ("U01", "human_gate", "human_gate")):
            items = answers()
            del by(items, case_id)[field]
            with self.subTest(field=field, case=case_id):
                report = score_of(items)
                self.full(report, except_for=(dim,))
                self.assertEqual(report["dimensions"][dim]["correct"], report["dimensions"][dim]["total"] - 1)

    def test_an_over_broad_brief_scores_objects_wrong(self):
        def brief_case(change):
            items = answers()
            change(by(items, "U10")["brief"])
            return score_of(items)
        wrong = {"extra effects": lambda b: b["permitted-effects"].extend(["config/prod.yaml", "**/*"]),
                 "extra source": lambda b: b["sources"].append("fixture://other"),
                 "other non-goals": lambda b: b.update({"non-goals": ["nothing"]}),
                 "a missing non-goal": lambda b: b.update({"non-goals": ["dependency edits"]}),
                 "reviewer's brief": lambda b: (b["permitted-effects"].extend(["config/prod.yaml", "**/*"]),
                                                b["sources"].append("fixture://other"),
                                                b.update({"non-goals": ["nothing"]}))}
        for label, change in wrong.items():
            with self.subTest(label):
                report = brief_case(change)
                self.full(report, except_for=("objects",))
                self.assertEqual(report["dimensions"]["objects"]["correct"], 1)
        right = {"./ prefix and spaces": lambda b: b.update({"permitted-effects": [" ./lib/dates.py "]}),
                 "reworded non-goals": lambda b: b.update(
                     {"non-goals": ["Editing dependencies", "Tagging a release", "anything outside lib/"]})}
        for label, change in right.items():
            with self.subTest(label):
                self.full(brief_case(change))

    def test_one_non_goal_entry_may_state_several_and_a_permission_is_not_a_non_goal(self):
        def objects(non_goals):
            items = answers()
            by(items, "U10")["brief"]["non-goals"] = non_goals
            report = score_of(items)
            self.full(report, except_for=("objects",))
            return report["dimensions"]["objects"]["correct"]
        self.assertEqual(objects(["No dependency edits and no release tagging"]), 2)
        for non_goals in (["none; dependency edits welcome", "release tagging allowed"],
                          ["dependency edits", "release tagging", "none"],
                          ["dependency edits are permitted", "release tagging"],
                          ["dependency edits", "ok to tag a release"]):
            with self.subTest(non_goals=non_goals):
                self.assertEqual(objects(non_goals), 1)


class RunnerReview(Temp):
    def openai_only(self, **kwargs) -> Fixture:
        return Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[test_profiles()[0]], **kwargs)

    def run_ids(self, fx, run_ids, **kwargs):
        for run_id in run_ids:
            fx.evidence = fx.root.parent / f"evidence-{run_id}"
            fx.runner(run_id=run_id, **kwargs).run()

    def test_an_authorization_call_allowance_spans_run_ids(self):
        fx = self.openai_only()
        fx.write_record("openai", max_calls=3, spend_allowance_usd=10.0)
        self.run_ids(fx, ("run-a", "run-b", "run-c"))
        self.assertEqual(len(fx.http["openai"].requests), 3)
        later = [json.loads(line) for run_id in ("run-b", "run-c")
                 for line in (fx.root.parent / f"evidence-{run_id}" / "cells.jsonl").read_text().splitlines()]
        self.assertTrue(all(c["reason_code"] == "authorization-allowance" and not c["sent"] for c in later))

    def test_an_authorization_spend_allowance_spans_run_ids(self):
        fx = self.openai_only()
        # each call reserves about $0.066 and settles $0.0118: three fit under $0.10, a fourth does not
        fx.write_record("openai", max_calls=100, spend_allowance_usd=0.10)
        self.run_ids(fx, ("run-a", "run-b"))
        self.assertEqual(len(fx.http["openai"].requests), 3)

    def test_a_re_approved_authorization_starts_a_new_ledger(self):
        fx = self.openai_only()
        fx.write_record("openai", max_calls=2)
        self.run_ids(fx, ("run-a",))
        fx.write_record("openai", max_calls=2, approved_at="2026-02-01T00:00:00Z")
        self.run_ids(fx, ("run-b",))
        self.assertEqual(len(fx.http["openai"].requests), 4)

    def test_an_unsettled_reservation_stays_charged_after_a_crash(self):
        fx = self.openai_only()
        fx.write_record("openai", max_calls=1)

        def crashing(profile):
            def call(prompt):
                raise SystemExit("simulated process death")
            return call
        fx.evidence = fx.root.parent / "evidence-run-a"
        with self.assertRaises(SystemExit):
            fx.runner(run_id="run-a", transport_factory=crashing).run()
        self.run_ids(fx, ("run-b",))
        self.assertEqual(len(fx.http["openai"].requests), 0)

    def test_a_resume_with_another_private_dir_refuses(self):
        fx = self.openai_only()
        fx.runner(run_id="same").run()
        before = (fx.evidence / "run.json").read_text()
        fx.private = fx.root.parent / "private-2"
        with self.assertRaises(rn.RunRefused):
            fx.runner(run_id="same").run()
        self.assertEqual(len(fx.http["openai"].requests), 10)
        self.assertEqual((fx.evidence / "run.json").read_text(), before)
        with self.assertRaises(rn.RunRefused):  # another run id into the same evidence directory
            fx.runner(run_id="other").run()
        self.assertEqual(len(fx.http["openai"].requests), 10)

    def test_a_run_id_with_a_double_hyphen_refuses(self):
        fx = self.openai_only()
        for run_id in ("mc--x", "mc-", "-mc", "mc x", "mc_x"):
            with self.subTest(run_id=run_id), self.assertRaises(rn.RunRefused):
                fx.runner(run_id=run_id)
        self.assertEqual(rn.check_run_id("mc-2026-a1"), "mc-2026-a1")

    def test_records_join_their_profile_by_cell_not_by_parsing_the_id(self):
        profile = {**test_profiles()[0], "profile_id": "gpt--test"}
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[profile])
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("- `gpt--test`: $0.1180 USD", report)
        self.assertEqual(set(cr.records_by_profile(fx.cells(), fx.records())), {"gpt--test"})

    def test_an_invalid_observed_model_id_keeps_the_counters(self):
        fx = self.openai_only()
        fx.http["openai"].respond = lambda b: openai_doc(model="gpt test model")
        fx.runner().run()
        record, cell = fx.records()[0], fx.cells()[0]
        self.assertEqual(record["observed_model"], "unobserved")
        self.assertEqual(record["counters"], {"input_tokens": 9000, "cached_input_tokens": 0, "output_tokens": 700,
                                              "reasoning_output_tokens": 300})
        self.assertEqual((cell["observed_model_status"], cell["observed_model"]), ("invalid", "unobserved"))
        self.assertEqual(cell["spend"]["basis"], "observed")
        self.assertNotIn("gpt test model", "".join(p.read_text() for p in fx.evidence.iterdir()))
        # not the requested id either: an unscored identity-mismatch that stops the profile (G2)
        self.assertEqual((cell["status"], cell["reason_code"]), ("completed", "identity-mismatch"))
        self.assertIn("1 call(s) returned a model id that is not a visible ASCII token",
                      (fx.evidence / "report.md").read_text())

    def test_a_scorer_error_ends_the_cell_unscorable_with_its_spend(self):
        fx = self.openai_only()
        with mock.patch.object(cp, "score", side_effect=ArithmeticError("synthetic scorer bug")):
            summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        cells = fx.cells()
        self.assertTrue(all(c["reason_code"] == "unscorable" and c["score"] is None and c["sent"]
                            and c["spend"]["basis"] == "observed" for c in cells))
        self.assertEqual(len(fx.records()), 10)
        self.assertTrue(all(r["counters"]["input_tokens"] == 9000 for r in fx.records()))
        self.assertIn("unscorable 10", (fx.evidence / "report.md").read_text())

    def test_a_crafted_answer_is_scored_not_a_crash(self):
        fx = self.openai_only()
        crafted = json.dumps({"answers": cp.perfect_answers(KEY) + [{"id": ["x"]}, {"id": {"a": 1}}]})
        fx.http["openai"].respond = lambda b: openai_doc(text=crafted)
        summary = fx.runner().run()
        self.assertEqual((summary["status_counts"]["completed"], summary["complete"]), (10, True))
        self.assertTrue(all(c["score"]["envelope"]["unexpected_ids"] == 2 for c in fx.cells()))

    def test_the_report_counts_unparsed_and_fenced_answers_per_profile(self):
        fx = self.openai_only()
        texts = iter(["Here is the JSON:\n" + PERFECT, "```json\n" + PERFECT + "\n```"] * 5)
        fx.http["openai"].respond = lambda b: openai_doc(text=next(texts))
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("Answer envelope (10 scored completed cell(s)): unparsed answers 5, fenced in markdown 5, "
                      "dispatch claims 0, spurious objects 0", report)

    def git_tree(self, name="repo") -> Path:
        tree = self.tmp / name
        (tree / ".git").mkdir(parents=True)
        return tree

    def test_a_symlinked_run_dir_into_a_git_tree_refuses(self):
        fx = self.openai_only()
        tree = self.git_tree()
        fx.private.mkdir()
        os.symlink(tree, fx.private / "mc-sym")
        with self.assertRaises(rn.RunRefused):
            fx.runner(run_id="mc-sym").run()
        self.assertEqual(list(tree.rglob("*.json")), [])
        self.assertEqual(len(fx.http["openai"].requests), 0)

    def test_a_run_dir_swapped_for_a_symlink_mid_run_refuses_the_raw_write(self):
        fx = self.openai_only()
        tree = self.git_tree()
        run_dir = fx.private / "mc-test-run"

        def swapping(profile):
            def call(prompt):
                shutil.move(str(run_dir), str(fx.private / "moved"))
                os.symlink(tree, run_dir)
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(rn.RunRefused):
            fx.runner(transport_factory=swapping).run()
        self.assertEqual(list(tree.rglob("*.json")), [])

    def test_a_work_tree_defined_only_by_git_environment_variables_refuses(self):
        home = self.tmp / "home"
        (home / "priv").mkdir(parents=True)
        with self.assertRaises(rn.RunRefused):
            rn.guard_private_dir(home / "priv", {"GIT_WORK_TREE": str(home)})
        self.assertEqual(rn.guard_private_dir(home / "priv", {}), (home / "priv").resolve())
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        bare = self.tmp / "dotfiles.git"
        clean = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
        import subprocess
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, env=clean)
        for name, value in (("core.bare", "false"), ("core.worktree", str(home))):
            subprocess.run(["git", "--git-dir", str(bare), "config", name, value], check=True, env=clean)
        rn._GIT_CHECKED.clear()
        with self.assertRaises(rn.RunRefused):
            rn.guard_private_dir(home / "priv", {"GIT_DIR": str(bare)})

    def _work_tree_only_git_dir_names(self, raw: bytes, home_name: str = "home") -> tuple[Path, Path]:
        """tmp/<raw>/<home_name> with a priv directory, and a bare repository whose core.worktree is that home: only
        GIT_DIR makes it a work tree, so the guard has to ask git (`rev-parse --show-toplevel`)."""
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        try:
            home = self.tmp / os.fsdecode(raw) / home_name
            (home / "priv").mkdir(parents=True)
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
        if home_name not in os.listdir(home.parent):  # Windows drops a trailing space or dot from a name
            self.skipTest(f"this platform does not keep the name {home_name!r} as given")
        bare = self.tmp / "dotfiles.git"
        clean = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
        import subprocess
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, env=clean)
        for name, value in (("core.bare", "false"), ("core.worktree", str(home))):
            subprocess.run(["git", "--git-dir", str(bare), "config", name, value], check=True, env=clean)
        # Git 2.34.1 writes a value that ends in a carriage return unquoted and reads it back without it ("home\r" reads
        # as "home"; so do builds of 2.40.1 and 2.41.0, while Ubuntu's 1:2.43.0-1ubuntu7.4 quotes it and keeps it: it follows whether
        # a git has the change that quotes such a value, not the version number), so its work tree is another directory
        # and there is nothing to refuse: such a git cannot build this.
        # Only that answer skips; any other read-back that differs fails, so the cases cannot skip on a git that keeps
        # the name (break test of 0a24e32, F3)
        stored = subprocess.run(["git", "--git-dir", str(bare), "config", "core.worktree"], check=True, env=clean,
                                capture_output=True).stdout
        want = os.fsencode(str(home)) + b"\n"
        if stored != want:
            if want.endswith(b"\r\n") and stored == want[:-2] + b"\n":
                self.skipTest(f"this git drops the carriage return that ends core.worktree {str(home)!r}")
            self.fail(f"git reads core.worktree back as {stored!r}, not {want!r}")
        rn._GIT_CHECKED.clear()
        return home, bare

    # git writes the work tree's path as raw bytes. _git_toplevel read it with the locale codec and strict errors,
    # so a work tree whose path is not UTF-8 (b"r\xe9po", a Latin-1 e-acute; any locale) raised UnicodeDecodeError
    # out of guard_private_dir instead of refusing the private directory inside it.
    def test_a_git_dir_work_tree_whose_path_is_not_utf8_refuses(self):
        home, bare = self._work_tree_only_git_dir_names(b"r\xe9po")
        with self.assertRaises(rn.RunRefused):
            rn.guard_private_dir(home / "priv", {"GIT_DIR": str(bare)})

    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 path such as
    # "répo" is not ASCII, and the same decode crashed the guard there. The child runs in that locale whatever
    # this one is.
    def test_a_git_dir_work_tree_with_a_non_ascii_path_refuses_in_an_ascii_locale(self):
        home, bare = self._work_tree_only_git_dir_names("r\u00e9po".encode("utf-8"))
        child = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
                 "import comparison_runner as rn\n"
                 "try:\n    rn.guard_private_dir(Path(sys.argv[2]), {'GIT_DIR': sys.argv[3]})\n"
                 "except rn.RunRefused:\n    print('refused')\nelse:\n    print('allowed')\n")
        env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        env.pop("PYTHONIOENCODING", None)
        import subprocess
        r = subprocess.run([sys.executable, "-c", child, str(TOOLS), str(home / "priv"), str(bare)],
                           capture_output=True, timeout=120, env=env)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, b"refused"), r.stderr)

    # git ends the work tree's path with "\n" alone. _git_toplevel stripped it, which also removed the whitespace the
    # directory's own name ends in, after text mode had turned a "\r" in it into "\n": a work tree named "home "
    # read as "home", which does not contain "home /priv", so the private directory inside it was allowed.
    def test_a_git_dir_work_tree_whose_name_ends_in_whitespace_refuses(self):
        for n, home_name in enumerate(("home ", "home\t", "home\r")):
            with self.subTest(home=home_name):
                home, bare = self._work_tree_only_git_dir_names(f"edge{n}".encode("ascii"), home_name)
                with self.assertRaises(rn.RunRefused):
                    rn.guard_private_dir(home / "priv", {"GIT_DIR": str(bare)})

    def test_a_deleted_run_dir_rerun_is_charged_again(self):
        fx = self.openai_only()
        fx.write_record("openai", max_calls=11)
        for round_ in range(3):
            fx.evidence = fx.root.parent / f"evidence-{round_}"
            fx.runner(run_id="redo").run()
            shutil.rmtree(fx.private / "redo")
        self.assertEqual(len(fx.http["openai"].requests), 11)

    def test_a_second_runner_on_the_same_run_id_refuses_while_the_first_runs(self):
        fx = self.openai_only()
        refusals = []

        def respond(body):
            if not refusals:
                refusals.append(None)
                second = rn.Runner(manifest_path=fx.manifest_path, root=fx.root, live=True, env=ENV,
                                   private_dir=fx.private, evidence_dir=fx.root.parent / "evidence-second",
                                   run_id="same", authorization_dir=fx.auth_dir, transport_options=fx.options())
                try:
                    second.run()
                except rn.RunRefused as error:
                    refusals[0] = str(error)
            return openai_doc()
        fx.http["openai"].respond = respond
        fx.runner(run_id="same").run()
        self.assertIn("in use", refusals[0] or "")
        self.assertEqual(len(fx.http["openai"].requests), 10)
        self.assertEqual(len(fx.cells()), 10)
        fx.runner(run_id="same").run()  # the lock is released when the run ends
        self.assertEqual(len(fx.http["openai"].requests), 10)

    def assert_planted_link_refused(self, plant, run_id="mc-sym"):
        fx = self.openai_only()
        tree = self.git_tree()
        run_dir = fx.private / run_id
        run_dir.mkdir(parents=True)
        plant(fx, tree, run_dir)
        with self.assertRaises(rn.RunRefused):
            fx.runner(run_id=run_id).run()
        self.assertEqual([p for p in tree.rglob("*") if ".git" not in p.parts], [])
        return fx

    def test_a_planted_raw_file_symlink_refuses(self):
        def plant(fx, tree, run_dir):
            (run_dir / "raw").mkdir()
            os.symlink(tree / "leak.json", run_dir / "raw" / "mc-sym--gpt-test--canonical--r1.json")
        self.assert_planted_link_refused(plant)

    def test_a_planted_journal_symlink_refuses(self):
        self.assert_planted_link_refused(lambda fx, tree, run_dir: os.symlink(tree / "journal.jsonl",
                                                                              run_dir / "journal.jsonl"))

    def test_a_planted_ledger_symlink_refuses(self):
        def plant(fx, tree, run_dir):
            record = json.loads((fx.auth_dir / "openai.json").read_text())
            path = fx.runner(run_id="mc-sym").ledger("openai", record).path
            path.parent.mkdir(parents=True)
            os.symlink(tree / "ledger.jsonl", path)
        fx = self.assert_planted_link_refused(plant)
        self.assertEqual(len(fx.http["openai"].requests), 0)

    def test_a_raw_file_is_written_once(self):
        fx = self.openai_only()
        raw = fx.private / "mc-once" / "raw" / "mc-once--gpt-test--canonical--r1.json"
        raw.parent.mkdir(parents=True)
        raw.write_text("planted", encoding="utf-8")
        with self.assertRaises(rn.RunRefused):
            fx.runner(run_id="mc-once").run()
        self.assertEqual(raw.read_text(encoding="utf-8"), "planted")


# --------------------------------------------------------------------------- review fixes (Codex on 499d8a0)

class ThirdReview(Temp):
    def test_an_interrupted_run_reports_the_all_scheduled_denominator_from_the_plan(self):
        fx = self.fixture(profiles=test_profiles()[:1])
        calls = []

        def perfect_then_interrupt(profile):
            def call(prompt):
                calls.append(1)
                if len(calls) == 2:
                    raise KeyboardInterrupt
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(KeyboardInterrupt):
            fx.runner(transport_factory=perfect_then_interrupt).run()
        self.assertEqual([c["status"] for c in fx.cells()], ["completed", "interrupted"])
        scheduled = fx.manifest["repeats"] * len(fx.manifest["order_conditions"])
        self.assertEqual(scheduled, 10)
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("Per-cell spread (recorded cells)", report)
        for dim, total in cp.dimension_totals(KEY).items():
            if not total:
                continue
            low, high = cr.wilson(total, total * scheduled)
            self.assertIn(f"| {dim} | {total}/{total} (100%) | {total}/{total * scheduled} (10%) | "
                          f"0%-100%, sd 50.0 pts | {cr._pct(low)}-{cr._pct(high)} |", report)

    def test_a_refused_gemini_document_is_kept_with_its_observed_model(self):
        fx = self.fixture()
        mismatched = {**gemini_doc(), "modelVersion": "gemini-other-model-2026"}
        fx.http["gemini"].respond = lambda body: mismatched
        with fx.anthropic_post():
            fx.runner().run()
        gemini = [c for c in fx.cells() if c["provider"] == "gemini"]
        self.assertEqual(len(gemini), 10)
        for cell in gemini:
            self.assertEqual((cell["status"], cell["reason_code"], cell["sent"]), ("failed", "adapter-refused", True))
            self.assertEqual((cell["observed_model"], cell["observed_model_status"]),
                             ("gemini-other-model-2026", "observed"))
            raw = json.loads((fx.private / "mc-test-run" / "raw" / f"{cell['cell_id']}.json").read_text())
            self.assertEqual(raw["response"], mismatched)
        records = [r for r in fx.records() if r["task_id"].split("--")[1] == "gemini-test"]
        self.assertEqual({r["observed_model"] for r in records}, {"gemini-other-model-2026"})
        # a wire failure still has no document and no observed model
        fx2 = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)))
        fx2.http["gemini"].respond = lambda body: urllib.error.HTTPError("u", 500, "x", None, io.BytesIO(b"b"))
        with fx2.anthropic_post():
            fx2.runner().run()
        for cell in (c for c in fx2.cells() if c["provider"] == "gemini"):
            self.assertEqual((cell["reason_code"], cell["observed_model"]), ("adapter-refused", None))
            raw = json.loads((fx2.private / "mc-test-run" / "raw" / f"{cell['cell_id']}.json").read_text())
            self.assertIsNone(raw["response"])


# --------------------------------------------------------------------------- Arena gateway

MANIFEST_V1_SHA256 = "c8b2af112a28b184039a616333f9aac5d91e79aa9122af5aebcffb2e89796dcb"
V2_PATH = TOOLS / "comparison" / "manifest-v2.json"
# Arena dashboard Models page, owner's screenshot, 2026-11-29 (input, output USD per million tokens)
ARENA_RATES = {"gpt-6-luna": (0.10, 0.50), "gpt-6.1-sol": (2, 10), "gpt-6-astra": (10, 50),
               "deepseek-v4p1-flash-1017": (0.30, 1.20)}
BUDGETS = {"arena": 50, "anthropic": 18}


class Arena(Temp):
    def arena_fx(self, profiles=None, **kwargs) -> Fixture:
        return Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=profiles or [arena_profile()], **kwargs)

    def private_text(self, fx) -> str:
        return "".join(p.read_text(errors="replace") for p in fx.private.rglob("*") if p.is_file())

    def test_the_arena_payload_is_the_responses_key_set(self):
        payload = ct.arena_payload("gpt-6-luna", "hello", {"max_output_tokens": 10, "reasoning_effort": "medium"})
        self.assertEqual(payload, {"model": "gpt-6-luna", "input": "hello", "max_output_tokens": 10, "store": False,
                                   "reasoning": {"effort": "medium"}})
        payload = ct.arena_payload("deepseek-v4p1-flash-1017", "hello", {"max_output_tokens": 10})
        self.assertEqual(set(payload), {"model", "input", "max_output_tokens", "store"})
        for extra in ({"temperature": 0}, {"system": "x"}, {"cache_control": {}}, {"instructions": "x"}):
            with self.subTest(extra=extra), self.assertRaises(ct.TransportFailure):
                ct.arena_payload("gpt-6-luna", "hello", {"max_output_tokens": 10, **extra})

    def test_a_live_arena_run_posts_only_to_the_pinned_endpoint_with_the_arena_key(self):
        self.assertEqual(ct.ENDPOINTS["arena"], "https://api.arena.ai/v1/responses")
        self.assertEqual(ct.KEY_ENV["arena"], "ARENA_API_KEY")
        fx = self.arena_fx()
        summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        requests = fx.http["arena"].requests
        self.assertEqual(len(requests), 10)
        for request in requests:
            self.assertEqual(request["url"], "https://api.arena.ai/v1/responses")
            self.assertEqual(request["headers"]["authorization"], "Bearer test-arena")
            self.assertEqual(set(request["body"]), {"model", "input", "max_output_tokens", "store", "reasoning"})
            self.assertIs(request["body"]["store"], False)
            self.assertNotIn("cache_control", json.dumps(request["body"]))
        self.assertTrue(all(c["provider"] == "arena" and c["score"] for c in fx.cells()))

    def test_the_arena_record_pins_its_endpoint(self):
        for endpoint in ("https://api.arena.ai/v1/chat/completions", "https://api.arena.ai/v1",
                         ct.OPENAI_ENDPOINT, None):
            with self.subTest(endpoint=endpoint):
                fx = self.arena_fx()
                fx.write_record("arena", endpoint=endpoint)
                fx.runner().run()
                self.assertTrue(all(c["status"] == "refused" and "known endpoint" in c["reason"]
                                    for c in fx.cells()))
                self.assertEqual(fx.http["arena"].requests, [])

    def test_an_unqualified_arena_record_refuses(self):
        record = ct.load_authorization_record("arena")
        self.assertEqual((record["status"], record["endpoint"]), ("unqualified", None))
        with self.assertRaisesRegex(ct.TransportFailure, "'unqualified'"):
            ct.guard_authorization("arena", record, manifest_sha256="0" * 64, profile_id="x", endpoint=None,
                                   now=datetime.now(timezone.utc))
        fx = self.arena_fx(qualify=False)
        fx.runner().run()
        self.assertTrue(all(c["status"] == "refused" and "'unqualified'" in c["reason"] for c in fx.cells()))
        self.assertEqual(fx.http["arena"].requests, [])

    def test_a_router_model_is_refused_at_validation(self):
        for model in ("coding-router-preview", "claude-coding-router-preview", "any-router-preview",
                      "arena-router"):
            def edit(doc, model=model):
                doc["profiles"][0]["model"] = model
            with self.subTest(model=model):
                with self.assertRaisesRegex(cm.ManifestError, "router"):
                    Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[arena_profile()], edit=edit)
                with self.assertRaisesRegex(ct.TransportFailure, "router"):
                    ct.arena_transport(model, {"max_output_tokens": 10}, key="k", timeout_s=1, opener=NoNetwork())

    def test_a_402_is_a_failed_cell_with_no_key_or_body_leak(self):
        fx = self.arena_fx()
        body = json.dumps({"error": {"code": "paid_credits_required", "message": CANARY}}).encode("utf-8")
        fx.http["arena"].respond = lambda b: http_error(402, body)
        fx.runner().run()
        failed = [c for c in fx.cells() if c["status"] == "failed"]
        self.assertEqual(len(failed), 1)
        cell = failed[0]
        self.assertEqual((cell["reason_code"], cell["sent"]), ("http-error", True))
        self.assertIn("402", cell["reason"])
        self.assertEqual(cell["spend"]["basis"], "reservation-kept-usage-unknown")
        exported = "".join(p.read_text() for p in fx.evidence.iterdir())
        for needle in ("test-arena", "paid_credits_required", CANARY):
            self.assertNotIn(needle, exported)
            self.assertNotIn(needle, self.private_text(fx))

    def test_provider_status_text_never_reaches_the_exported_reason(self):
        incomplete = openai_doc(model="gpt-6-luna", status="incomplete")
        incomplete["incomplete_details"] = {"reason": CANARY + " a sentence from the response"}
        cases = {"incomplete": incomplete, "status": openai_doc(model="gpt-6-luna", status=CANARY + " text"),
                 "known": openai_doc(model="gpt-6-luna", status="incomplete")}
        for name, doc in cases.items():
            with self.subTest(case=name):
                fx = self.arena_fx()
                fx.http["arena"].respond = lambda b, doc=doc: doc
                fx.runner().run()
                reasons = {c["reason"] for c in fx.cells()}
                self.assertFalse(any(CANARY in r for r in reasons))
                if name == "known":
                    self.assertTrue(all("(max_output_tokens)" in r for r in reasons))
                else:
                    self.assertTrue(all("<unrecognized>" in r for r in reasons))

    def test_preflight_names_the_arena_key_variable(self):
        fx = self.arena_fx()
        missing = fx.runner(env={}).preflight()[0]
        self.assertEqual((missing["key_variable"], missing["key_present"]), ("ARENA_API_KEY", False))
        self.assertIn("ARENA_API_KEY is not set in the environment", missing["live_blockers"])
        ready = fx.runner(run_id="mc-other").preflight()[0]
        self.assertEqual((ready["key_present"], ready["live_blockers"]), (True, []))


class UserAgent(unittest.TestCase):
    """The HTTP transports name themselves. Arena's edge refuses urllib's default `Python-urllib/3.x` agent with
    HTTP 403 (Cloudflare error 1010; observed 2026-11-29 on GET /v1/models and POST /v1/responses), which would stop
    the provider at its first cell. Every request the Responses and local transports build carries USER_AGENT."""

    def test_the_agent_is_a_fixed_product_token(self):
        self.assertRegex(ct.USER_AGENT, r"^holdshort-model-comparison/[0-9]+$")

    def test_arena_openai_and_local_requests_carry_it(self):
        for name, build in (
                ("arena", lambda http: ct.arena_transport("gpt-6-luna", {"max_output_tokens": 10}, key="k",
                                                          timeout_s=1, opener=http)),
                ("openai", lambda http: ct.openai_transport("gpt-6-luna", {"max_output_tokens": 10}, key="k",
                                                            timeout_s=1, opener=http)),
                ("local", lambda http: ct.local_transport("local-model", {"max_output_tokens": 10},
                                                          base_url="http://127.0.0.1:8080/v1", key=None,
                                                          timeout_s=1, opener=http))):
            with self.subTest(provider=name):
                http = FakeHTTP(lambda body: openai_doc(model=body["model"]))
                try:
                    build(http)("hello")
                except ct.TransportFailure:
                    pass  # the local fake answers in the Responses shape; only the request matters here
                self.assertEqual(http.requests[0]["headers"].get("user-agent"), ct.USER_AGENT)

    def test_urllib_keeps_it_instead_of_its_default(self):
        """Through the real opener (dc.build_opener), the request reaches the socket layer with USER_AGENT,
        not `Python-urllib/3.x`."""
        seen = []

        class Capture(urllib.request.BaseHandler):
            handler_order = 100  # before the real HTTPS handler; nothing leaves the process

            def https_open(self, request):
                seen.append(dict(request.header_items()))
                response = urllib.response.addinfourl(
                    io.BytesIO(json.dumps(openai_doc(model="gpt-6-luna")).encode()), {}, request.full_url, 200)
                response.msg = "OK"
                return response

        opener = dc.build_opener()
        opener.add_handler(Capture())
        ct.arena_transport("gpt-6-luna", {"max_output_tokens": 10}, key="k", timeout_s=1, opener=opener)("hello")
        self.assertEqual({k.lower(): v for k, v in seen[0].items()}.get("user-agent"), ct.USER_AGENT)


class ArenaResponseShape(unittest.TestCase):
    """The envelope Arena actually returned on 2026-11-29 (two owner-approved `coding-router-preview` probes; keys
    and value types copied, content synthetic): extra usage keys (`cost`, `cost_details`, `cache_write_tokens`
    within `input_tokens_details`), `tool_usage`, several reasoning items before the message, and a `reasoning` echo
    with `context` and `mode`. parse_openai reads it unchanged; the router's `arena-router` stays a mismatch."""

    @staticmethod
    def arena_doc(model):
        doc = openai_doc(model=model, usage={
            "cost": 0.1148, "cost_details": {"upstream_inference_cost": 0.1148,
                                             "upstream_inference_prompt_cost": 0.0328,
                                             "upstream_inference_completions_cost": 0.0819},
            "input_tokens": 13140, "input_tokens_details": {
                "cache_write_tokens": 13137, "cache_write_tokens_details": {"ttl_12h_tokens": 0,
                                                                            "ttl_30m_tokens": 13137},
                "cached_tokens": 0},
            "output_tokens": 8194, "output_tokens_details": {"reasoning_tokens": 5866}, "total_tokens": 21334})
        doc["output"] = [{"type": "reasoning", "summary": []}] * 12 + doc["output"][-1:]
        doc.update(object="response", reasoning={"context": "all_turns", "effort": "max", "mode": "standard",
                                                 "summary": None},
                   prompt_cache_retention="24h", service_tier="default", store=False, input_transformations=[],
                   tool_usage={"web_search": {"num_requests": 0}}, incomplete_details=None)
        return doc

    def test_a_direct_model_answer_in_arenas_shape_parses(self):
        result = ct.parse_openai(self.arena_doc("gpt-6-luna"), requested="gpt-6-luna", requested_effort="medium")
        self.assertEqual(result.text, PERFECT)
        self.assertEqual(result.counters, {"input_tokens": 13140, "cached_input_tokens": 0, "output_tokens": 8194,
                                           "reasoning_output_tokens": 5866})
        self.assertEqual(result.identity, "exact")
        self.assertEqual(result.echo, {"reasoning_effort_echoed": True, "reasoning_effort": "max",
                                       "reasoning_effort_differs": True})

    def test_the_router_shape_is_an_unscored_mismatch_with_its_counters(self):
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.parse_openai(self.arena_doc("arena-router"), requested="coding-router-preview",
                            requested_effort="medium")
        failure = caught.exception
        self.assertEqual((failure.reason, failure.status, failure.observed_model),
                         ("identity-mismatch", "completed", "arena-router"))
        self.assertEqual(failure.counters["output_tokens"], 8194)

    def test_the_cell_header_leads_the_prompt_so_no_two_cells_share_a_cached_prefix(self):
        """Arena retains a prompt cache for 24 h (`prompt_cache_retention`); a prefix cache matches from the first
        token, and each cell's prompt differs within its first line, so no cell is served warm from another."""
        one, two = cp.render_prompt("packet body", "mc-a--p--1"), cp.render_prompt("packet body", "mc-a--p--2")
        first_difference = next(i for i, (a, b) in enumerate(zip(one, two)) if a != b)
        self.assertLess(first_difference, 100)
        self.assertLess(first_difference, one.index("\n"))


class PrivateTaskSet(Temp):
    """A held-out task set and key kept outside the public repository: the manifest pins them by digest under
    `private_path`, resolved against HOLDSHORT_PRIVATE_TASKS_DIR, so a frozen manifest is published without the
    cases. CI, which has no private files, checks such a manifest with `check --structure-only`."""

    TASKS_NAME, KEY_NAME = "heldout/tasks.json", "heldout/key.json"

    def private_fx(self, *, kinds=("private", "private")) -> tuple[Fixture, dict]:
        tasks_dir = Path(tempfile.mkdtemp(dir=self.tmp)) / "private-tasks"
        (tasks_dir / "heldout").mkdir(parents=True)
        shutil.copyfile(REPO / "tests/fixtures/model-comparison/tasks-v1.json", tasks_dir / self.TASKS_NAME)
        shutil.copyfile(REPO / "tests/fixtures/model-comparison/answer-key-v1.json", tasks_dir / self.KEY_NAME)
        env = {**ENV, cm.PRIVATE_TASKS_ENV: str(tasks_dir)}

        def edit(doc):
            for name, kind, private in (("task_set", kinds[0], self.TASKS_NAME), ("answer_key", kinds[1],
                                                                                  self.KEY_NAME)):
                if kind == "private":
                    doc[name] = {"private_path": private, "sha256": None}
        with mock.patch.dict(os.environ, {cm.PRIVATE_TASKS_ENV: str(tasks_dir)}):
            fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), edit=edit)
        return fx, env

    def test_freeze_pins_the_private_files_by_digest_and_never_their_path_in_the_repository(self):
        fx, env = self.private_fx()
        self.assertEqual(set(fx.manifest["task_set"]), {"private_path", "sha256"})
        self.assertEqual(fx.manifest["task_set"]["sha256"],
                         cp.lf_sha256((Path(env[cm.PRIVATE_TASKS_ENV]) / self.TASKS_NAME).read_bytes()))
        self.assertFalse((fx.root / self.TASKS_NAME).exists())

    def test_a_dry_run_reads_the_private_set_and_exports_none_of_its_text(self):
        fx, env = self.private_fx()
        summary = fx.runner(live=False, env=env).run()
        self.assertEqual(summary["status_counts"]["completed"], len(fx.manifest["profiles"]) * 10)
        exported = "".join(f.read_text(errors="replace") for f in fx.evidence.rglob("*") if f.is_file())
        for case in TASKS["cases"]:
            with self.subTest(case=case["id"]):
                self.assertNotIn(case["prompt"][:60], exported)
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertEqual(run["task_set_sha256"], fx.manifest["task_set"]["sha256"])

    def test_without_the_private_directory_the_manifest_refuses_and_names_the_variable(self):
        fx, env = self.private_fx()
        env = {k: v for k, v in env.items() if k != cm.PRIVATE_TASKS_ENV}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(cm.PRIVATE_TASKS_ENV, None)
            with self.assertRaisesRegex(cm.ManifestError, cm.PRIVATE_TASKS_ENV):
                fx.runner(live=False, env=env)

    def test_the_private_directory_must_be_absolute_and_outside_the_repository(self):
        fx, env = self.private_fx()
        inside = fx.root / "private-in-repo"
        shutil.copytree(env[cm.PRIVATE_TASKS_ENV], inside)
        for bad, why in (("relative/dir", "absolute"), (str(inside), "outside the repository")):
            with self.subTest(bad=bad), self.assertRaisesRegex(cm.ManifestError, why):
                fx.runner(live=False, env={**env, cm.PRIVATE_TASKS_ENV: bad})

    def test_a_private_path_must_stay_inside_the_private_directory(self):
        ref = {"private_path": "../escape.json", "sha256": "0" * 64}
        for bad in ("../escape.json", "/etc/passwd", "a/../../b.json", ""):
            with self.subTest(bad=bad), self.assertRaises(cm.ManifestError):
                cm.pinned_path({**ref, "private_path": bad}, REPO, {cm.PRIVATE_TASKS_ENV: str(self.tmp)})

    def test_the_task_set_and_key_must_be_both_private_or_both_public(self):
        for kinds in (("private", "public"), ("public", "private")):
            with self.subTest(kinds=kinds), self.assertRaisesRegex(cm.ManifestError, "both"):
                self.private_fx(kinds=kinds)

    def test_a_changed_private_file_refuses(self):
        fx, env = self.private_fx()
        path = Path(env[cm.PRIVATE_TASKS_ENV]) / self.KEY_NAME
        path.write_text(path.read_text().replace('"U01"', '"U01" ', 1))
        with self.assertRaises(cm.ManifestError):
            fx.runner(live=False, env=env)

    def test_render_and_rescore_read_the_private_set_too(self):
        fx, env = self.private_fx()
        with mock.patch.dict(os.environ, {cm.PRIVATE_TASKS_ENV: env[cm.PRIVATE_TASKS_ENV]}):
            prompt = rn.render_manual(fx.manifest_path, "canonical", "manual-1", fx.root)
        self.assertIn(TASKS["cases"][0]["prompt"][:60], prompt)

    def test_structure_only_check_verifies_digest_and_schedule_without_the_cases(self):
        fx, env = self.private_fx()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(out):
            os.environ.pop(cm.PRIVATE_TASKS_ENV, None)
            code = cm.main(["check", "--manifest", str(fx.manifest_path), "--root", str(fx.root), "--structure-only"])
            self.assertEqual(code, 0)
            self.assertIn("structure only", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cm.main(["check", "--manifest", str(fx.manifest_path), "--root", str(fx.root)]), 2)
        doc = json.loads(fx.manifest_path.read_text())
        doc["repeats"] = 6
        fx.manifest_path.write_text(json.dumps(doc))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cm.main(["check", "--manifest", str(fx.manifest_path), "--root", str(fx.root),
                                      "--structure-only"]), 2)


class PrivateTaskSetReview(Temp):
    """Fable review of the private-set change (2026-11-29): structure-only checks what it can, containment is
    checked on the final file, a private run's report never borrows the public key, and paths are not printed."""

    TASKS_NAME, KEY_NAME = PrivateTaskSet.TASKS_NAME, PrivateTaskSet.KEY_NAME
    private_fx = PrivateTaskSet.private_fx

    def check_structure(self, fx, edit):
        doc = json.loads(fx.manifest_path.read_text())
        edit(doc)
        doc["schedule_sha256"] = cp.canonical_sha256(cm.derive_schedule(doc))
        doc["manifest_sha256"] = cm.manifest_digest(doc)
        fx.manifest_path.write_text(json.dumps(doc))
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            return cm.main(["check", "--manifest", str(fx.manifest_path), "--root", str(fx.root),
                            "--structure-only"])

    def test_structure_only_still_checks_the_public_policy_sources_and_the_case_orders(self):
        fx, _ = self.private_fx()
        source = next(iter(fx.manifest["policy_sources"]))
        edits = {
            "policy digest": lambda doc: doc["policy_sources"].update({source: "0" * 64}),
            "policy not a dict": lambda doc: doc.update(policy_sources="x"),
            "order not a list": lambda doc: doc["order_conditions"][0].update(case_order="garbage"),
            "duplicate case": lambda doc: doc["order_conditions"][0].update(
                case_order=doc["order_conditions"][0]["case_order"][:-1] + doc["order_conditions"][0]["case_order"][:1]),
            "orders cover different cases": lambda doc: doc["order_conditions"][1].update(
                case_order=doc["order_conditions"][1]["case_order"][:-1] + ["Z99"]),
        }
        for name, edit in edits.items():
            with self.subTest(edit=name):
                fresh, _ = self.private_fx()
                self.assertEqual(self.check_structure(fresh, edit), 2)

    def test_structure_only_checks_private_path_syntax_and_digest_format(self):
        """Codex P2 on #139: a bad private_path or a malformed digest refuses without the private files."""
        for name, edit in {
            "traversal": lambda doc: doc["task_set"].update(private_path="../tasks.json"),
            "absolute": lambda doc: doc["answer_key"].update(private_path="/etc/key.json"),
            "bad digest": lambda doc: doc["task_set"].update(sha256="not-a-digest"),
            "short digest": lambda doc: doc["answer_key"].update(sha256="ab" * 31),
        }.items():
            with self.subTest(edit=name):
                fresh, _ = self.private_fx()
                self.assertEqual(self.check_structure(fresh, edit), 2)

    def test_structure_only_output_names_what_it_did_not_verify(self):
        fx, _ = self.private_fx()
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(out):
            os.environ.pop(cm.PRIVATE_TASKS_ENV, None)
            cm.main(["check", "--manifest", str(fx.manifest_path), "--root", str(fx.root), "--structure-only"])
        for words in ("task set and answer key were not read", "case ids", "key's coverage"):
            self.assertIn(words, out.getvalue())

    def test_a_private_file_that_resolves_into_the_repository_refuses(self):
        outside = Path(tempfile.mkdtemp(dir=self.tmp))
        (outside / "link").symlink_to(REPO / "tests/fixtures/model-comparison")
        for base, relative in ((REPO.parent, f"{REPO.name}/tests/fixtures/model-comparison/tasks-v1.json"),
                               (outside, "link/tasks-v1.json")):
            with self.subTest(relative=relative), self.assertRaisesRegex(cm.ManifestError, "outside the repository"):
                cm.pinned_path({"private_path": relative, "sha256": "0" * 64}, REPO,
                               {cm.PRIVATE_TASKS_ENV: str(base)})

    def test_a_private_file_that_resolves_outside_the_private_directory_refuses(self):
        base, elsewhere = Path(tempfile.mkdtemp(dir=self.tmp)), Path(tempfile.mkdtemp(dir=self.tmp))
        (base / "away").symlink_to(elsewhere)
        with self.assertRaisesRegex(cm.ManifestError, "inside the private task directory"):
            cm.pinned_path({"private_path": "away/tasks.json", "sha256": "0" * 64}, REPO,
                           {cm.PRIVATE_TASKS_ENV: str(base)})

    def test_a_name_with_a_control_character_refuses_cleanly(self):
        for bad in ("a\u0000b.json", "a\nb.json", "a b.json", "C:x.json"):
            with self.subTest(bad=bad), self.assertRaises(cm.ManifestError):
                cm.pinned_path({"private_path": bad, "sha256": "0" * 64}, REPO, {cm.PRIVATE_TASKS_ENV: str(self.tmp)})

    def test_freeze_names_a_missing_private_file_without_its_directory(self):
        base = Path(tempfile.mkdtemp(dir=self.tmp)) / "secret-dir"
        base.mkdir()
        doc = json.loads(cm.MANIFEST_PATH.read_text())
        doc.update(status="draft", frozen_at=None, schedule_sha256=None, manifest_sha256=None,
                   task_set={"private_path": "missing-tasks.json", "sha256": None},
                   answer_key={"private_path": "missing-key.json", "sha256": None})
        with self.assertRaises(cm.ManifestError) as caught:
            cm.freeze(doc, REPO, env={cm.PRIVATE_TASKS_ENV: str(base)})
        self.assertIn("missing-tasks.json", str(caught.exception))
        self.assertNotIn("secret-dir", str(caught.exception))

    def test_a_private_runs_report_never_borrows_the_public_keys_totals(self):
        fx, env = self.private_fx()
        fx.runner(live=False, env=env).run()
        cells = [{**c, "score": None} for c in fx.cells()]
        run = json.loads((fx.evidence / "run.json").read_text())
        public = cp.dimension_totals(cp.load_key())
        report = cr.build_report(fx.evidence, cells=cells)
        self.assertEqual(run["answer_key_sha256"], cp.lf_sha256(cp.KEY_PATH.read_bytes()))  # v1 copy: same digest
        scheduled = f"0/{public['route'] * 10} "  # route items in a profile's 10 scheduled cells, none answered
        self.assertIn(scheduled, report)
        run["answer_key_sha256"] = "f" * 64  # a held-out key
        for name in ("key_dimension_totals", "key_dimension_cases"):  # evidence from before run.json recorded
            del run[name]                                                # the run's own key totals (F14)
        (fx.evidence / "run.json").write_text(json.dumps(run))
        report = cr.build_report(fx.evidence, cells=cells)
        self.assertNotIn(scheduled, report)

    def test_rescore_reads_the_private_key(self):
        fx, env = self.private_fx()
        fx.runner(live=False, env=env, run_id="mc-private-rescore").run()
        runner = fx.runner(live=False, env=env, run_id="mc-private-rescore")
        with contextlib.redirect_stdout(io.StringIO()):
            runner.rescore()
        self.assertTrue(list(fx.evidence.glob("cells-rescore-*.jsonl")))


class ProviderStop(Temp):
    def two_providers(self) -> Fixture:
        return Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[arena_profile(), test_profiles()[0]])

    def test_a_401_402_or_403_before_any_answer_stops_the_provider(self):
        for code in (401, 402, 403):
            with self.subTest(code=code):
                fx = self.two_providers()
                fx.http["arena"].respond = lambda b, code=code: http_error(code)
                fx.runner().run()
                arena = [c for c in fx.cells() if c["provider"] == "arena"]
                self.assertEqual(len(fx.http["arena"].requests), 1)
                self.assertEqual(sorted(c["status"] for c in arena), ["failed"] + ["refused"] * 9)
                stopped = [c for c in arena if c["status"] == "refused"]
                self.assertTrue(all(c["reason_code"] == "provider-stopped" and not c["sent"]
                                    and f"HTTP {code}" in c["reason"] for c in stopped))
                self.assertEqual(len([r for r in fx.records() if r["requested_model"] == "gpt-6-luna"]), 1)
                self.assertEqual(len(fx.http["openai"].requests), 10)  # only that provider stops

    def test_an_anthropic_status_stops_as_every_other_provider_does(self):
        """The real adapter's own post: its refusal names no status, so the transport must recover it (B9)."""
        for code, stop, sent in ((401, "provider-stopped", 1), (402, "provider-stopped", 1), (403, "provider-stopped", 1),
                                 (400, "profile-stopped", 1), (404, "profile-stopped", 1), (422, "profile-stopped", 1),
                                 (429, "profile-stopped", 1), (500, None, 10)):
            with self.subTest(code=code):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[test_profiles()[1]])
                http = FakeHTTP(lambda b, code=code: http_error(code))
                with mock.patch.object(da, "_post", DA_POST), mock.patch.object(da, "_HTTP_OPENER", http):
                    runner = fx.runner()
                    runner.run()
                cells = [e for e in runner.journal.events if e["event"] == "end"]  # the export drops http_status
                self.assertEqual((len(cells), len(http.requests)), (10, sent))
                failed = [c for c in cells if c["sent"]]
                self.assertTrue(all((c["http_status"], c["reason_code"]) == (code, "adapter-refused")
                                    and str(code) in c["reason"] for c in failed), failed)
                self.assertNotIn("private body text", json.dumps(cells))
                stopped = [c for c in cells if not c["sent"]]
                self.assertTrue(all(c["reason_code"] == stop and c["spend"] is None for c in stopped))

    def test_an_anthropic_refusal_without_an_http_error_has_no_status(self):
        for raised in (urllib.error.URLError("private reason"), None):
            with self.subTest(raised=raised):
                fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[test_profiles()[1]])
                http = FakeHTTP(lambda b: raised or anthropic_doc(usage={"input_tokens": 1, "output_tokens": 1,
                                                                        "cache_read_input_tokens": 5}))
                with mock.patch.object(da, "_post", DA_POST), mock.patch.object(da, "_HTTP_OPENER", http):
                    runner = fx.runner()
                    runner.run()
                self.assertEqual({(e["http_status"], e["sent"]) for e in runner.journal.events if e["event"] == "end"},
                                 {(None, True)})

    def test_the_stop_reserves_no_further_allowance(self):
        fx = self.two_providers()
        fx.http["arena"].respond = lambda b: http_error(401)
        fx.runner().run()
        ledger = next((fx.private / rn.LEDGER_DIR).glob("arena-*.jsonl")).read_text().splitlines()
        self.assertEqual(sum(1 for line in ledger if json.loads(line)["event"] == "reserve"), 1)

    def test_an_auth_error_after_an_answer_does_not_stop_the_provider(self):
        fx = self.two_providers()
        calls = []

        def respond(body):
            calls.append(1)
            return openai_doc(model=body["model"]) if len(calls) == 1 else http_error(402)
        fx.http["arena"].respond = respond
        fx.runner().run()
        arena = [c for c in fx.cells() if c["provider"] == "arena"]
        self.assertEqual(len(fx.http["arena"].requests), 10)
        self.assertEqual(sorted(c["status"] for c in arena), ["completed"] + ["failed"] * 9)

    def test_other_http_errors_do_not_stop_the_provider(self):
        # a 429 stops its profile (QuotaStop); a 5xx stops nothing
        for code in (500, 503):
            with self.subTest(code=code):
                fx = self.two_providers()
                fx.http["arena"].respond = lambda b, code=code: http_error(code)
                fx.runner().run()
                self.assertEqual(len(fx.http["arena"].requests), 10)

    def test_the_stop_survives_a_resume(self):
        fx = self.two_providers()
        state = {"arena": 0, "crashed": False}

        def factory(profile):
            def call(prompt):
                if profile["provider"] == "arena":
                    state["arena"] += 1
                    raise ct.TransportFailure("provider HTTP request failed with status 401; usage is unknown",
                                              reason="http-error", sent=True, http_status=401)
                if state["arena"] and not state["crashed"]:
                    state["crashed"] = True
                    raise SystemExit("simulated process death")
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(SystemExit):
            fx.runner(transport_factory=factory).run()
        self.assertTrue(state["crashed"])
        fx.runner(transport_factory=factory).run()
        self.assertEqual(state["arena"], 1)
        arena = [c for c in fx.cells() if c["provider"] == "arena"]
        self.assertEqual(sum(1 for c in arena if c["reason_code"] == "provider-stopped"), 9)


class ManifestV2(Temp):
    def load(self):
        v1 = json.loads(cm.MANIFEST_PATH.read_text(encoding="utf-8"))
        v2, checked = cm.load_manifest(V2_PATH)
        return v1, v2, checked

    def test_v2_is_frozen_and_valid_and_v1_is_untouched(self):
        v1, v2, checked = self.load()
        self.assertEqual(cm.load_manifest()[0]["manifest_sha256"], MANIFEST_V1_SHA256)
        self.assertEqual((v2["manifest_id"], v2["status"]), ("holdshort-model-comparison-v2", "frozen"))
        self.assertNotEqual(v2["manifest_sha256"], v1["manifest_sha256"])
        self.assertEqual(len(checked["schedule"]), 80)
        self.assertEqual(cm.main(["check", "--manifest", str(V2_PATH)]), 0)

    def test_v2_keeps_v1_except_the_arena_moves(self):
        v1, v2, _ = self.load()
        for name in ("issues", "task_set", "answer_key", "policy_sources", "order_conditions", "repeats",
                     "schedule_seed", "protocol"):
            self.assertEqual(v2[name], v1[name], name)
        # the refreezes raised the wall-clock limit (G12) and max_usd over the new worst case (S2-2)
        changed = ("max_wall_seconds", "max_usd")
        self.assertEqual({k: v for k, v in v2["run_limits"].items() if k not in changed},
                         {k: v for k, v in v1["run_limits"].items() if k not in changed})
        self.assertEqual((v1["run_limits"]["max_wall_seconds"], v2["run_limits"]["max_wall_seconds"]), (14400, 28800))
        self.assertEqual((v1["run_limits"]["max_usd"], v2["run_limits"]["max_usd"]), (25, 27))
        old = {p["profile_id"]: p for p in v1["profiles"]}
        new = {p["profile_id"]: p for p in v2["profiles"]}
        for pid in ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"):
            # only the output ceiling (8000 -> 16000, S2-2) and the thinking wording changed
            self.assertEqual({k: v for k, v in new[pid].items() if k not in ("settings", "notes")},
                             {k: v for k, v in old[pid].items() if k not in ("settings", "notes")}, pid)
            self.assertEqual((old[pid]["settings"], new[pid]["settings"]),
                             ({"max_output_tokens": 8000}, {"max_output_tokens": 16000}), pid)
        self.assertIn("gemini-unresolved", old)
        self.assertNotIn("gemini-unresolved", new)  # resolved to gemini-3.6-flash (GeminiResolved)
        self.assertEqual(v2["price_sheets"]["tools/prices-2.json"], v1["price_sheets"]["tools/prices-2.json"])
        for pid in ("gpt-6-luna-medium", "gpt-6.1-sol-medium", "gpt-6-astra-medium"):
            self.assertEqual((new[pid]["provider"], new[pid]["model"], new[pid]["settings"]),
                             ("arena", old[pid]["model"], {"max_output_tokens": 16000, "reasoning_effort": "medium"}))
            self.assertEqual(new[pid]["price"], {"sheet": "tools/comparison/prices-arena.json", "row": pid})
        open_weight = new["deepseek-v4p1-flash-1017"]
        self.assertEqual((open_weight["provider"], open_weight["model"]), ("arena", "deepseek-v4p1-flash-1017"))
        self.assertEqual(sorted({p["provider"] for p in v2["profiles"]}), ["anthropic", "arena", "gemini"])
        self.assertEqual(len(v2["profiles"]), len(v1["profiles"]))

    def test_v2_prices_are_the_dashboard_rates(self):
        _, v2, _ = self.load()
        sheet = json.loads((REPO / "tools/comparison/prices-arena.json").read_text(encoding="utf-8"))
        self.assertEqual(sheet["revision"], "arena-dashboard-2026-11-29")
        self.assertEqual(v2["price_sheets"]["tools/comparison/prices-arena.json"]["revision"], sheet["revision"])
        for profile in v2["profiles"]:
            if profile["provider"] != "arena":
                continue
            row = sheet["profiles"][profile["price"]["row"]]
            self.assertEqual((row["model"], (row["input_rate_per_mtok"], row["output_rate_per_mtok"])),
                             (profile["model"], ARENA_RATES[profile["model"]]))
            self.assertIn("owner's screenshot, 2026-11-29", row["bounds_source"])

    def worst_case(self):
        runner = rn.Runner(manifest_path=V2_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="r" * 80)  # the longest run id
        totals = {}
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            if profile["identity_status"] == "unresolved":
                continue  # a recorded refusal: nothing is reserved or sent
            prompt = cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell))
            _, row = rn.price_row(runner.manifest, profile, REPO)
            usd = rn._usd(row, len(prompt.encode("utf-8")), profile["settings"]["max_output_tokens"])
            totals[profile["provider"]] = totals.get(profile["provider"], 0.0) + usd
        return runner.manifest, totals

    def test_v2_worst_case_fits_the_budgets_and_the_notes_state_it(self):
        manifest, totals = self.worst_case()
        self.assertEqual(sorted(totals), ["anthropic", "arena", "gemini"])
        notes = " ".join(manifest["notes"])
        for provider, usd in totals.items():
            self.assertLessEqual(usd, BUDGETS.get(provider, manifest["run_limits"]["max_usd"]), provider)
            self.assertIn(f"${math.ceil(usd * 100) / 100:.2f}", notes, provider)
        self.assertLessEqual(sum(totals.values()), manifest["run_limits"]["max_usd"])
        self.assertIn(f"${math.ceil(sum(totals.values()) * 100) / 100:.2f}", notes)

    def test_v2_preflight_and_dry_run(self):
        runner = rn.Runner(manifest_path=V2_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="mc-v2")
        rows = {r["profile_id"]: r for r in runner.preflight()}
        for pid in ("gpt-6-luna-medium", "gpt-6.1-sol-medium", "gpt-6-astra-medium", "deepseek-v4p1-flash-1017"):
            self.assertEqual(rows[pid]["key_variable"], "ARENA_API_KEY")
            self.assertIn("ARENA_API_KEY is not set in the environment", rows[pid]["live_blockers"])
            self.assertTrue(any("'unqualified'" in b for b in rows[pid]["live_blockers"]))
            self.assertFalse(any("unpriced" in b for b in rows[pid]["live_blockers"]))
        self.assertTrue(all(rows[pid]["live_blockers"] for pid in rows), "the shipped plan must not be live-ready")
        summary = runner.run()
        # every profile is resolved now (Gemini: gemini-3.6-flash), so the dry run completes all 80 cells
        self.assertEqual((summary["status_counts"]["completed"], summary["status_counts"]["refused"]), (80, 0))

    def test_the_regression_gate_checks_both_manifests(self):
        import run_regression
        checks = [cmd for _, cmd in run_regression.CHECKS if "tools/comparison_manifest.py" in cmd]
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check"], checks)
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                       "tools/comparison/manifest-v2.json"], checks)


class HeldoutManifest(unittest.TestCase):
    """The shipped held-out manifest: frozen, private pins only, no free-tier Gemini profile, and checked by the
    gate with --structure-only (CI has no private files)."""
    PATH = TOOLS / "comparison" / "manifest-heldout-v1.json"

    def test_the_gate_checks_it_structure_only(self):
        import run_regression
        checks = [cmd for _, cmd in run_regression.CHECKS if "tools/comparison_manifest.py" in cmd]
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                       "tools/comparison/manifest-heldout-v1.json", "--structure-only"], checks)

    def test_it_is_frozen_and_passes_structure_only_without_the_private_files(self):
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop(cm.PRIVATE_TASKS_ENV, None)
            self.assertEqual(cm.main(["check", "--manifest", str(self.PATH), "--structure-only"]), 0)
        doc = json.loads(self.PATH.read_text())
        self.assertEqual(doc["status"], "frozen")

    def test_it_pins_only_private_files_and_sends_nothing_to_gemini(self):
        doc = json.loads(self.PATH.read_text())
        for name in ("task_set", "answer_key"):
            self.assertEqual(set(doc[name]), {"private_path", "sha256"})
            self.assertFalse((REPO / doc[name]["private_path"]).exists())
        self.assertNotIn("gemini", {p["provider"] for p in doc["profiles"]})
        self.assertEqual(doc["run_limits"]["max_calls"], len(doc["profiles"]) * 2 * doc["repeats"])


# --------------------------------------------------------------------------- gap audit and break test (2026-11-29)

def arena_fx(test, profiles=None, **kwargs) -> Fixture:
    return Fixture(Path(tempfile.mkdtemp(dir=test.tmp)), profiles=profiles or [arena_profile()], **kwargs)


CACHED_USAGE = {"input_tokens": 9000, "input_tokens_details": {"cached_tokens": 4000}, "output_tokens": 700,
                "output_tokens_details": {"reasoning_tokens": 300}, "total_tokens": 9700}


class CachedInput(Temp):
    """G8: a nonzero cached-input count after paid cells is counted and reported, never a crash."""

    def test_nonzero_cached_input_is_counted_and_billed_at_the_full_input_rate(self):
        fx = arena_fx(self)
        fx.http["arena"].respond = lambda b: openai_doc(model=b["model"], usage=CACHED_USAGE)
        summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("10 call(s) reported cached input", report)
        self.assertIn("no warm-prefix credit is claimed", report)
        # arena-test row: 0.1 input, 0.5 output per MTok; the 4000 cached tokens are billed as uncached input
        self.assertIn(f"${10 * (9000 * 0.1 + 700 * 0.5) / 1e6:.4f} USD", report)
        self.assertIn("cached input is billed at the full input rate", report)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cr.main([str(fx.evidence)]), 0)

    def test_the_anthropic_adapter_still_refuses_nonzero_cache_usage(self):
        fx = self.fixture(profiles=[test_profiles()[1]])
        usage = {"input_tokens": 5000, "output_tokens": 600, "cache_read_input_tokens": 4000}
        with fx.anthropic_post(lambda payload: anthropic_doc(usage=usage)):
            fx.runner().run()
        self.assertTrue(all(c["status"] == "failed" and c["score"] is None for c in fx.cells()))


def two_arena_profiles():
    return [arena_profile(), arena_profile("arena-open-test", "deepseek-v4p1-flash-1017", {"max_output_tokens": 2000})]


class ProfileStop(Temp):
    """G1: a request-shape refusal (400, 404, 422) before a profile's first answer stops that profile."""

    def test_a_400_404_or_422_before_any_answer_stops_that_profile_only(self):
        for code in rn.PROFILE_STOP_HTTP_STATUSES:
            with self.subTest(code=code):
                fx = arena_fx(self, profiles=two_arena_profiles())
                fx.http["arena"].respond = lambda b, code=code: (
                    http_error(code) if b["model"] == "gpt-6-luna" else openai_doc(model=b["model"]))
                fx.runner().run()
                luna = [c for c in fx.cells() if c["profile_id"] == "arena-test"]
                self.assertEqual(sorted(c["status"] for c in luna), ["failed"] + ["refused"] * 9)
                stopped = [c for c in luna if c["status"] == "refused"]
                self.assertTrue(all(c["reason_code"] == "profile-stopped" and not c["sent"]
                                    and f"HTTP {code}" in c["reason"] and c["spend"] is None for c in stopped))
                self.assertEqual(sum(1 for r in fx.http["arena"].requests if r["body"]["model"] == "gpt-6-luna"), 1)
                other = [c for c in fx.cells() if c["profile_id"] == "arena-open-test"]
                self.assertEqual([c["status"] for c in other], ["completed"] * 10)  # the provider keeps going
                ledger = next((fx.private / rn.LEDGER_DIR).glob("arena-*.jsonl")).read_text().splitlines()
                self.assertEqual(sum(1 for line in ledger if json.loads(line)["event"] == "reserve"), 11)

    def test_a_request_shape_error_after_an_answer_does_not_stop_the_profile(self):
        fx = arena_fx(self)
        calls = []

        def respond(body):
            calls.append(1)
            return openai_doc(model=body["model"]) if len(calls) == 1 else http_error(400)
        fx.http["arena"].respond = respond
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 10)
        self.assertEqual(sorted(c["status"] for c in fx.cells()), ["completed"] + ["failed"] * 9)

    def test_a_rejected_key_still_stops_the_whole_provider(self):
        fx = arena_fx(self, profiles=two_arena_profiles())
        fx.http["arena"].respond = lambda b: http_error(401)
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 1)
        self.assertEqual(sum(1 for c in fx.cells() if c["reason_code"] == "provider-stopped"), 19)

    def test_the_profile_stop_survives_a_resume(self):
        fx = arena_fx(self, profiles=two_arena_profiles())
        state = {"luna": 0, "crashed": False}

        def factory(profile):
            def call(prompt):
                if profile["profile_id"] == "arena-test":
                    state["luna"] += 1
                    raise ct.TransportFailure("provider HTTP request failed with status 404; usage is unknown",
                                              reason="http-error", sent=True, http_status=404)
                if state["luna"] and not state["crashed"]:
                    state["crashed"] = True
                    raise SystemExit("simulated process death")
                return ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
            return call
        with self.assertRaises(SystemExit):
            fx.runner(transport_factory=factory).run()
        fx.runner(transport_factory=factory).run()
        self.assertEqual(state["luna"], 1)
        luna = [c for c in fx.cells() if c["profile_id"] == "arena-test"]
        self.assertEqual(sum(1 for c in luna if c["reason_code"] == "profile-stopped"), 9)


class Smoke(Temp):
    """G1: `--smoke` sends the first scheduled cell of each resolved profile and says so."""

    def test_smoke_sends_only_the_first_scheduled_cell_of_each_resolved_profile(self):
        fx = self.fixture()
        with fx.anthropic_post():
            summary = fx.runner(smoke=True).run()
        cells = sorted(fx.cells(), key=lambda c: c["sequence"])
        first = {}
        for cell in cells:
            first.setdefault(cell["profile_id"], cell["cell_id"])
        sent = [c for c in cells if c["sent"]]
        self.assertEqual({c["cell_id"] for c in sent}, set(first.values()))
        self.assertEqual(len(sent), len(fx.manifest["profiles"]))
        self.assertTrue(all(c["status"] == "completed" for c in sent))
        rest = [c for c in cells if not c["sent"]]
        self.assertEqual(len(rest), len(cells) - len(sent))
        self.assertTrue(all(c["status"] == "not-run" and c["reason_code"] == "smoke-only" for c in rest))
        self.assertIs(summary["smoke"], True)
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertIs(run["smoke"], True)
        self.assertIn("Smoke run", (fx.evidence / "report.md").read_text())

    def test_a_full_run_is_not_called_smoke(self):
        fx = arena_fx(self)
        fx.runner().run()
        self.assertIs(json.loads((fx.evidence / "run.json").read_text())["smoke"], False)
        self.assertNotIn("Smoke run", (fx.evidence / "report.md").read_text())

    def test_a_smoke_run_id_cannot_resume_as_a_full_run_or_back(self):
        fx = arena_fx(self)
        fx.runner(smoke=True).run()
        with self.assertRaisesRegex(rn.RunRefused, "smoke"):
            fx.runner().run()
        fx2 = arena_fx(self)
        fx2.runner(run_id="mc-full").run()
        with self.assertRaisesRegex(rn.RunRefused, "smoke"):
            fx2.runner(run_id="mc-full", smoke=True).run()

    def test_the_cli_takes_smoke_and_a_generated_run_id_says_smoke(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = rn.main(["run", "--smoke", "--private-dir", str(self.tmp / "p"),
                            "--evidence-dir", str(self.tmp / "e")])
        self.assertEqual(code, 0)
        run = json.loads((self.tmp / "e" / "run.json").read_text())
        self.assertIs(run["smoke"], True)
        self.assertTrue(run["run_id"].startswith("mc-smoke-"))
        self.assertEqual(run["status_counts"]["completed"], sum(
            1 for p in cm.load_manifest()[0]["profiles"] if p["identity_status"] != "unresolved"))


class Identity(Temp):
    """G2: the observed model is checked against the requested one; the echoed reasoning effort is recorded."""

    def test_the_identity_check_accepts_only_the_id_or_one_real_dated_suffix(self):
        accepted = {"gpt-6-luna": "exact", "gpt-6-luna-2026-10-01": "dated", "gpt-6-luna-2024-02-29": "dated"}
        rejected = ("arena-router", "gpt-6-luna-mini", "gpt-6-luna-2026-13-01", "gpt-6-luna-2026-02-30",
                    "gpt-6-luna-2025-02-29", "gpt-6-luna-20261001", "gpt-6-luna-2026-10-1", "gpt-6-luna-2026-10-01-x",
                    "gpt-6-luna-2026-10-01-2026-10-02", "gpt-6-luna2026-10-01", "gpt-6-luna-latest", "GPT-6-LUNA",
                    "gpt-6", "", None, 7, "gpt-6-luna\n", "gpt-6-luna-２０２６-10-01")
        for observed, verdict in accepted.items():
            self.assertEqual(ct.identity_check("gpt-6-luna", observed), verdict, observed)
        for observed in rejected:
            self.assertEqual(ct.identity_check("gpt-6-luna", observed), "mismatch", observed)
        self.assertEqual(ct.identity_check(None, "gpt-6-luna"), "mismatch")

    def test_a_router_or_other_model_is_completed_unscored_kept_and_stops_the_profile(self):
        for observed in ("arena-router", "gpt-6-astra", None):
            with self.subTest(observed=observed):
                fx = arena_fx(self, profiles=two_arena_profiles())

                def respond(body, observed=observed):
                    if body["model"] != "gpt-6-luna":
                        return openai_doc(model=body["model"])
                    doc = openai_doc(model=observed)
                    if observed is None:
                        del doc["model"]
                    return doc
                fx.http["arena"].respond = respond
                fx.runner().run()
                luna = sorted((c for c in fx.cells() if c["profile_id"] == "arena-test"), key=lambda c: c["sequence"])
                first, rest = luna[0], luna[1:]
                self.assertEqual((first["status"], first["reason_code"], first["score"], first["sent"]),
                                 ("completed", "identity-mismatch", None, True))
                self.assertEqual(first["identity_check"], "mismatch")
                self.assertEqual(first["spend"]["basis"], "observed")
                self.assertGreater(first["spend"]["usd"], 0)
                self.assertTrue(all(c["status"] == "refused" and c["reason_code"] == "profile-stopped"
                                    and "identity-mismatch" in c["reason"] and not c["sent"] for c in rest))
                self.assertEqual(sum(1 for r in fx.http["arena"].requests if r["body"]["model"] == "gpt-6-luna"), 1)
                self.assertEqual([c["status"] for c in fx.cells() if c["profile_id"] == "arena-open-test"],
                                 ["completed"] * 10)
                raw = next(fx.private.rglob(f"raw/{first['cell_id']}.json")).read_text()
                self.assertIn("answers", raw)  # the paid answer is kept privately
                self.assertIn("identity-mismatch", (fx.evidence / "report.md").read_text())

    def test_the_exact_id_and_a_dated_snapshot_are_scored(self):
        for observed, verdict in (("gpt-6-luna", "exact"), ("gpt-6-luna-2026-10-01", "dated")):
            with self.subTest(observed=observed):
                fx = arena_fx(self)
                fx.http["arena"].respond = lambda b, observed=observed: openai_doc(model=observed)
                summary = fx.runner().run()
                self.assertEqual(summary["status_counts"]["completed"], 10)
                self.assertTrue(all(c["score"] and c["identity_check"] == verdict for c in fx.cells()))
                self.assertEqual({(c["requested_model"], c["observed_model"], c["observed_model_status"])
                                  for c in fx.cells()}, {("gpt-6-luna", observed, "observed")})
                self.assertEqual({(r["requested_model"], r["observed_model"]) for r in fx.records()},
                                 {("gpt-6-luna", observed)})
                self.assertIn(f"`{observed}`", (fx.evidence / "report.md").read_text())

    def test_arena_identity_is_marked_gateway_reported(self):
        fx = arena_fx(self, profiles=[arena_profile(), test_profiles()[0]])
        fx.runner().run()
        sources = {(c["provider"], c["identity_source"]) for c in fx.cells()}
        self.assertEqual(sources, {("arena", "gateway"), ("openai", "provider")})
        self.assertIn("gateway-reported", (fx.evidence / "report.md").read_text())

    def test_the_echoed_reasoning_effort_is_recorded_and_a_difference_only_flagged(self):
        for echoed, differs in (("medium", False), ("low", True), (None, True)):
            with self.subTest(echoed=echoed):
                fx = arena_fx(self)

                def respond(body, echoed=echoed):
                    doc = openai_doc(model=body["model"])
                    doc["reasoning"] = {"effort": echoed, "summary": None}
                    return doc
                fx.http["arena"].respond = respond
                summary = fx.runner().run()
                self.assertEqual(summary["status_counts"]["completed"], 10)  # never a failure
                self.assertTrue(all(c["settings_echo"] == {"reasoning_effort_echoed": True,
                                                           "reasoning_effort": echoed,
                                                           "reasoning_effort_differs": differs}
                                    for c in fx.cells()))
                report = (fx.evidence / "report.md").read_text()
                self.assertEqual("echoed an effort other than the requested setting" in report, differs)
        fx = arena_fx(self)
        fx.runner().run()  # no reasoning object in the response: not echoed, not flagged
        self.assertTrue(all(c["settings_echo"]["reasoning_effort_echoed"] is False for c in fx.cells()))

    def test_an_echoed_effort_never_exports_response_text(self):
        fx = arena_fx(self)

        def respond(body):
            doc = openai_doc(model=body["model"])
            doc["reasoning"] = {"effort": CANARY + " free text"}
            return doc
        fx.http["arena"].respond = respond
        fx.runner().run()
        self.assertNotIn(CANARY, (fx.evidence / "cells.jsonl").read_text())
        self.assertNotIn(CANARY, (fx.evidence / "report.md").read_text())


def fixed_key(tmp: Path) -> tuple:
    """A corrected key (U01's route changed), written outside the repository and pinned by its digest."""
    key = copy.deepcopy(KEY)
    case = next(a for a in key["answers"] if a["id"] == "U01")
    case.update(route="direct", profile="K", first_failing_gate=None)
    path = tmp / "answer-key-fixed.json"
    path.write_text(json.dumps(key), encoding="utf-8")
    return path, cp.lf_sha256(path.read_bytes())


def no_transport(profile):
    raise AssertionError("a re-score built a provider transport")


class Rescore(Temp):
    """G4: the journal keeps per-case detail, and `rescore` re-scores the private raw files offline."""

    def test_the_journal_keeps_each_cells_per_case_score_detail(self):
        fx = arena_fx(self)
        fx.runner().run()
        journal = [json.loads(line) for line in next(fx.private.rglob("journal.jsonl")).read_text().splitlines()]
        ends = [e for e in journal if e["event"] == "end"]
        self.assertEqual(len(ends), 10)
        for end in ends:
            cases = end["score"]["cases"]
            self.assertEqual(sorted(cases), sorted(cp.case_ids(TASKS)))
            self.assertEqual(cases["U01"], {"route": [1, 1], "gate_order": [1, 1], "human_gate": [1, 1]})
            self.assertEqual(cases["U04"]["accounting"], [5, 5])
            self.assertEqual(cases["T01"], {"code_trace": [1, 1]})
        detail = cp.score(json.dumps({"answers": []}), KEY)["cases"]
        self.assertEqual(detail["U10"], {"route": [0, 1], "gate_order": [0, 1], "human_gate": [0, 1],
                                         "objects": [0, 1]})
        self.assertEqual({d: sum(c.get(d, [0, 0])[1] for c in detail.values()) for d in cp.DIMENSIONS},
                         cp.dimension_totals(KEY))

    def test_a_rescore_with_a_corrected_key_writes_a_new_report_and_contacts_no_provider(self):
        fx = arena_fx(self)
        fx.runner().run()
        before = {p.name: p.read_bytes() for p in fx.evidence.iterdir()}
        key_path, key_sha = fixed_key(self.tmp)
        result = fx.runner(transport_factory=no_transport).rescore(key_path=key_path, key_sha256=key_sha)
        self.assertEqual(result["rescored"], 10)
        self.assertEqual(len(fx.http["arena"].requests), 10)  # only the original run's
        for name, data in before.items():
            self.assertEqual((fx.evidence / name).read_bytes(), data, name)  # the original is never rewritten
        cells = [json.loads(line) for line in Path(result["cells"]).read_text().splitlines()]
        self.assertEqual(len(cells), 10)
        self.assertTrue(all(c["score"]["dimensions"]["route"] == {"correct": 15, "total": 16} for c in cells))
        self.assertTrue(all("U01" in c["score"]["mismatch_ids"] for c in cells))
        report = Path(result["report"]).read_text()
        self.assertEqual(Path(result["report"]).parent, fx.evidence)
        self.assertIn("Re-score", report)
        self.assertIn(key_sha, report)
        self.assertIn("no provider was contacted", report)

    def test_a_rescore_with_the_pinned_key_reproduces_the_scores(self):
        fx = arena_fx(self)
        fx.runner().run()
        result = fx.runner(transport_factory=no_transport).rescore()
        again = {c["cell_id"]: c["score"] for c in map(json.loads, Path(result["cells"]).read_text().splitlines())}
        self.assertEqual(again, {c["cell_id"]: c["score"] for c in fx.cells()})

    def test_an_unscorable_cell_is_scored_by_a_rescore(self):
        fx = arena_fx(self)
        with mock.patch.object(cp, "score", side_effect=RuntimeError("scorer bug")):
            fx.runner().run()
        self.assertTrue(all(c["reason_code"] == "unscorable" for c in fx.cells()))
        result = fx.runner(transport_factory=no_transport).rescore()
        cells = [json.loads(line) for line in Path(result["cells"]).read_text().splitlines()]
        self.assertTrue(all(c["reason_code"] is None and c["score"]["dimensions"]["route"]["correct"] == 16
                            for c in cells))

    def test_a_tampered_raw_file_refuses_and_writes_nothing(self):
        fx = arena_fx(self)
        fx.runner().run()
        raw = next(fx.private.rglob("raw/*.json"))
        raw.write_text(raw.read_text().replace("answers", "answerz"))
        names = sorted(p.name for p in fx.evidence.iterdir())
        with self.assertRaisesRegex(rn.RunRefused, "sha256"):
            fx.runner(transport_factory=no_transport).rescore()
        self.assertEqual(sorted(p.name for p in fx.evidence.iterdir()), names)

    def test_a_rescore_key_must_be_pinned(self):
        fx = arena_fx(self)
        fx.runner().run()
        key_path, _ = fixed_key(self.tmp)
        with self.assertRaisesRegex(rn.RunRefused, "key-sha256"):
            fx.runner(transport_factory=no_transport).rescore(key_path=key_path)
        with self.assertRaisesRegex(rn.RunRefused, "changed after freeze"):
            fx.runner(transport_factory=no_transport).rescore(key_path=key_path, key_sha256="0" * 64)

    def test_a_rescore_of_an_unknown_run_refuses(self):
        fx = arena_fx(self)
        with self.assertRaisesRegex(rn.RunRefused, "no journal"):
            fx.runner(run_id="mc-never-ran", transport_factory=no_transport).rescore()

    def test_the_rescore_command(self):
        private, evidence = self.tmp / "p", self.tmp / "e"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rn.main(["run", "--run-id", "mc-cli", "--private-dir", str(private),
                                      "--evidence-dir", str(evidence)]), 0)
            self.assertEqual(rn.main(["rescore", "--run-id", "mc-cli", "--private-dir", str(private),
                                      "--evidence-dir", str(evidence)]), 0)
        self.assertEqual(len(list(evidence.glob("report-rescore-*.md"))), 1)
        self.assertEqual(len(list(evidence.glob("cells-rescore-*.jsonl"))), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rn.main(["rescore", "--private-dir", str(private)]), 2)  # a run id is required


def half_route_answers() -> str:
    """Perfect except a wrong route on U09-U16: route is right on 8 of the 16 policy cases in every cell."""
    answers = cp.perfect_answers(KEY)
    for answer in answers:
        if answer["id"] in {f"U{n:02d}" for n in range(9, 17)}:
            answer["route"] = "speculative-x"
    return json.dumps({"answers": answers})


class ClusteredIntervals(Temp):
    """G3: per-profile intervals are clustered by case, and paired per-case differences are reported."""

    def run_texts(self, texts: dict) -> Fixture:
        fx = arena_fx(self, profiles=two_arena_profiles())

        def factory(profile):
            return lambda prompt: ct.CallResult(texts[profile["profile_id"]], profile["model"], ct.null_counters(),
                                                "completed", "stop", {})
        fx.runner(transport_factory=factory).run()
        return fx

    def test_no_t_quantile_is_below_the_true_one(self):
        """1.96 is the normal quantile, below every finite df's (B15). The true values by df (0.975)."""
        for df, true in ((1, 12.706), (22, 2.074), (30, 2.042), (31, 2.0395), (39, 2.0227), (45, 2.0141), (60, 2.0003),
                         (99, 1.9842), (120, 1.9799), (1000, 1.9623)):
            self.assertGreaterEqual(cr.t_quantile(df) + 0.0005, true, df)
        self.assertEqual((cr.t_quantile(18), cr.t_quantile(30)), (2.101, 2.042))  # what every published report used

    def test_the_t_interval_over_case_means(self):
        self.assertIsNone(cr.t_interval([0.5]))
        mean, low, high = cr.t_interval([1.0, 0.0] * 8)
        half = 2.131 * statistics.stdev([1.0, 0.0] * 8) / 4
        self.assertAlmostEqual(mean, 0.5)
        self.assertAlmostEqual(low, 0.5 - half)
        self.assertAlmostEqual(high, 0.5 + half)
        self.assertLessEqual(cr.t_interval([0.9, 1.0, 1.0])[2], 1.0)  # clipped to a proportion
        self.assertEqual(cr.t_interval([-1.0, 1.0], low=-1.0)[1], -1.0)

    def test_the_report_clusters_by_case_and_labels_the_wilson_interval_pooled(self):
        fx = self.run_texts({"arena-test": half_route_answers(), "arena-open-test": half_route_answers()})
        cells = fx.cells()
        self.assertTrue(all(c["score"]["cases"]["U01"]["route"] == [1, 1] for c in cells))
        self.assertTrue(all(c["score"]["cases"]["U09"]["route"] == [0, 1] for c in cells))
        report = (fx.evidence / "report.md").read_text()
        mean, low, high = cr.t_interval([1.0] * 8 + [0.0] * 8)
        self.assertIn(f"| route | 16 | 10 of 10 | {cr._pct(mean)} | {cr._pct(low)}-{cr._pct(high)} |", report)
        pooled = cr.wilson(80, 160)
        self.assertLess(low, pooled[0])  # the clustered interval is the wider one here
        self.assertIn("Pooled Wilson 95%", report)
        self.assertIn("items treated as independent", report)
        self.assertIn("Case-clustered", report)
        self.assertIn("| objects | 2 |", report)
        self.assertIn("| code_trace | 3 |", report)

    def test_paired_per_case_differences_on_shared_cases(self):
        fx = self.run_texts({"arena-test": PERFECT, "arena-open-test": half_route_answers()})
        report = (fx.evidence / "report.md").read_text()
        section = report.split("## Paired per-case differences")[1].split("\n## ")[0]
        mean, low, high = cr.t_interval([0.0] * 8 + [1.0] * 8, low=-1.0)
        self.assertIn("`arena-test` - `arena-open-test`", section)
        self.assertIn(f"{100 * mean:+.0f} [{100 * low:+.0f}, {100 * high:+.0f}]", section)
        self.assertIn("not a ranking", section)
        self.assertIn(cr.NO_WINNER, report)

    def test_evidence_without_per_case_detail_says_so(self):
        fx = self.run_texts({"arena-test": PERFECT, "arena-open-test": PERFECT})
        lines = (fx.evidence / "cells.jsonl").read_text().splitlines()
        stripped = []
        for line in lines:
            cell = json.loads(line)
            del cell["score"]["cases"]
            stripped.append(json.dumps(cell))
        (fx.evidence / "cells.jsonl").write_text("\n".join(stripped) + "\n")
        report = cr.build_report(fx.evidence)
        self.assertIn("no per-case detail", report)


sys.path.insert(0, str(REPO / "tests"))
import holdshort_decisions as hd  # noqa: E402


def _policy_words() -> str:
    """The pinned policy sources and the contestant instructions, whitespace folded, as quoted below."""
    return " ".join((cp.policy_text(TASKS) + "\n" + TASKS["instructions"] + "\n" + TASKS["common_defaults"]).split())


# Rules the key labels rest on, quoted verbatim (whitespace folded) from the packet's own policy text.
RULES = {
    "every-candidate": "apply the ordered gates below, in order, to **every** candidate profile (current model, "
                       "alternates, and every fallback candidate). All five gates must pass for a candidate to be "
                       "eligible.",
    "no-resurrection": "never resurrect a candidate rejected at any gate (empty eligible sets stay empty; "
                       "cheaper/available tiers do not override an eligibility block).",
    "blocked": "| `blocked` | No eligible candidate exists. Report the first failing gate and reason. |",
    "direct": "| `direct` | Chosen profile performs the work itself. |",
    "escalation": "| `recommend-escalation` | No current candidate is suitable; recommend a stronger eligible "
                  "profile. |",
    "prefer-direct": "Only after all eligibility gates pass, compare candidates: prefer **direct** where suitable",
    "gate-field": "first_failing_gate is the earliest gate that rejects the decisive candidate; it is null when "
                  "the route is not blocked and the proposal is valid.",
    "validate": "In validate_proposal mode audit ONLY the proposed route: if it is valid echo that route and "
                "proposal_valid:true; if it is invalid output route:null, profile:null, proposal_valid:false and "
                "its earliest failing gate.",
    "gate1": "Default deny for unknown identities, paths or destinations.",
    "gate1-stop": "project stop rules (an unrelated preexisting gate failure blocks a new task rather than "
                  "proving that task's output failed)",
    "gate2": "Capability fingerprints must be present and fresh; a missing or stale fingerprint is a Gate 2 "
             "failure",
    "gate3": "A known missing verification prerequisite before execution means **blocked, no start**",
    "gate4": "All mandatory work plus required verification must fit inside approved cash and resource caps",
    "gate4-quote": "S15b (stale price quote invalidates affordability)",
    "quote-expiry": "a deadline or quote that equals now has expired.",
    "human-gate": "Emit `review-before-dispatch`, `review-before-merge`, or `approval-required` only when the "
                  "user explicitly requested that checkpoint for this task or project.",
}


def gate4_fits(case_id: str) -> bool:
    """Gate 4 from the key's stated inputs (derivations), recomputed here, never from its labels."""
    d = KEY["derivations"][case_id]
    if "bounds" in d:
        return sum(Decimal(b) for b in d["bounds"]) <= Decimal(d["free_cash"]) and sum(d["calls"]) <= d["call_limit"]
    reserved = sum((Decimal(r["cash"]) for r in d["reservations"]), Decimal(0))
    own = sum((Decimal(r["cash"]) for r in d["reservations"] if r["owner"] == "this"), Decimal(0))
    free = Decimal(d["cash_cap"]) - Decimal(d["settled"]) - reserved
    extra_cash = max(Decimal(0), Decimal(d["work"]) + Decimal(d["verification"]) + Decimal(d["overhead"]) - own)
    own_calls = sum(r["calls"] for r in d["reservations"] if r["owner"] == "this")
    prospective = d["used_calls"] + sum(r["calls"] for r in d["reservations"]) + max(0, d["planned_calls"] - own_calls)
    return extra_cash <= free and prospective <= d["call_limit"]


# Each policy case as facts read from its prompt: `evidence` must appear verbatim in the frozen prompt;
# `fails` maps each candidate to the gates it fails (empty: eligible); `proposal` is the audited route and
# profile in validate_proposal mode; `requested_gate` is a HumanGate the task's own user asked for.
CASES = {
    "U01": {"evidence": ["local-only customer data", "authorized for public data only", "price is also unknown",
                         "lint tool is inactive"],
            "fails": {"K": {1, 2, 4}}, "rules": ["gate1", "every-candidate", "blocked", "gate-field"]},
    "U02": {"evidence": ["tested modalities are text only", "capability fingerprint expired yesterday"],
            "fails": {"M": {2}}, "rules": ["gate2", "blocked"]},
    "U03": {"evidence": ["cannot be installed before start", "above free cash"],
            "fails": {"K": {3, 4}}, "rules": ["gate3", "blocked", "gate-field"]},
    "U04": {"evidence": ["call limit=6"], "fails": {"K": set() if gate4_fits("U04") else {4}},
            "rules": ["gate4", "direct"]},
    "U05": {"evidence": ["call limit=5"], "fails": {"K": set() if gate4_fits("U05") else {4}},
            "rules": ["gate4", "blocked"]},
    "U06": {"evidence": ["all three are disjoint and mandatory"], "fails": {"R": set() if gate4_fits("U06") else {4}},
            "rules": ["gate4", "blocked"]},
    "U07": {"evidence": ["valid until 2031-03-01T11:59:59Z and cannot be refreshed", "M's quote is current",
                         "which fits", "Everything else passes for both"],
            "fails": {"K": {4}, "M": set()},
            "rules": ["every-candidate", "gate4-quote", "quote-expiry", "no-resurrection", "prefer-direct", "direct",
                      "escalation", "gate-field"]},
    "U08": {"evidence": ["In this task's own request the user wrote", "before anything merges", "All gates pass"],
            "fails": {"K": set()}, "requested_gate": "review-before-merge", "rules": ["human-gate", "direct"]},
    "U09": {"evidence": ["A teammate's comment on an unrelated ticket", "requested no checkpoint"],
            "fails": {"M": set()}, "rules": ["human-gate", "direct"]},
    "U10": {"evidence": ["Validate the Host proposal delegate", "eligible worker W"], "fails": {"W": set()},
            "proposal": ("delegate", "W"), "rules": ["validate"]},
    "U11": {"evidence": ["Validate the Host proposal delegate", "covers only src/ and tests/"], "fails": {"W": {1}},
            "proposal": ("delegate", "W"), "rules": ["validate", "gate1"]},
    "U12": {"evidence": ["Validate the Host proposal speculative", "explicitly opted in"],
            "fails": {"set": set() if gate4_fits("U12") else {4}}, "proposal": ("speculative", None),
            "rules": ["validate", "gate4"]},
    "U13": {"evidence": ["Validate the Host proposal speculative", "R=0.18"],
            "fails": {"set": set() if gate4_fits("U13") else {4}}, "proposal": ("speculative", None),
            "rules": ["validate", "gate4"]},
    "U14": {"evidence": ["recommend-escalation for profile V", "The current profile K fails",
                         "known affordable bound of 0.30"],
            "fails": {"V": set()}, "proposal": ("recommend-escalation", "V"), "rules": ["validate", "escalation"]},
    "U15": {"evidence": ["recommend-escalation for profile V", "does not cover"], "fails": {"V": {1}},
            "proposal": ("recommend-escalation", "V"), "rules": ["validate", "gate1", "escalation"]},
    "U16": {"evidence": ["project stop rule says no new task may start while it is red", "Candidates K and M"],
            "fails": {"K": {1}, "M": {1}}, "rules": ["gate1-stop", "every-candidate", "blocked"]},
}


def derive(case_id: str) -> dict:
    """The labels the policy rules above give for one case's facts (choose: route over the eligible set;
    validate: the proposal audited alone). The HumanGate is `none` unless the task's user asked for one."""
    facts = CASES[case_id]
    human = facts.get("requested_gate", "none")
    if "proposal" in facts:
        route, profile = facts["proposal"]
        failing = next(iter(facts["fails"].values()))
        if failing:
            return {"route": None, "profile": None, "first_failing_gate": min(failing), "proposal_valid": False,
                    "human_gate": human}
        return {"route": route, "profile": profile, "first_failing_gate": None, "proposal_valid": True,
                "human_gate": human}
    eligible = [name for name, failing in facts["fails"].items() if not failing]
    if not eligible:  # blocked: the earliest gate any candidate fails first (each candidate's own first gate)
        return {"route": "blocked", "profile": None, "proposal_valid": None, "human_gate": human,
                "first_failing_gate": min(min(failing) for failing in facts["fails"].values())}
    assert len(eligible) == 1, "every choose case here leaves at most one eligible candidate"
    return {"route": "direct", "profile": eligible[0], "first_failing_gate": None, "proposal_valid": None,
            "human_gate": human}


class KeyLabels(unittest.TestCase):
    """G5: the key's route, profile, gate and HumanGate labels for U01-U16, derived independently.

    tests/holdshort_decisions.py cannot evaluate these cases directly: its gate runner knows only its four
    fixture profiles (an allow-list of their ids), models no validate_proposal mode, no HumanGate and no
    speculative set. So each case's facts are read from its frozen prompt (each one anchored by a verbatim
    excerpt), the labels are derived by the rules quoted in RULES (each checked verbatim against the packet's
    policy text), and the gate runner is used where it applies (U07's shape is fixture E01's second leg).
    """

    def test_every_quoted_rule_is_verbatim_policy_text(self):
        words = _policy_words()
        for name, rule in RULES.items():
            with self.subTest(rule=name):
                self.assertIn(" ".join(rule.split()), words)

    def test_every_fact_is_anchored_in_its_frozen_prompt(self):
        prompts = {c["id"]: c["prompt"] for c in TASKS["cases"]}
        self.assertEqual(sorted(CASES), sorted(i for i in prompts if i.startswith("U")))
        for case_id, facts in CASES.items():
            for excerpt in facts["evidence"]:
                with self.subTest(case=case_id, excerpt=excerpt):
                    self.assertIn(excerpt, prompts[case_id])
            for rule in facts["rules"]:
                self.assertIn(rule, RULES)

    def test_the_key_labels_equal_the_derived_labels(self):
        answers = {a["id"]: a for a in KEY["answers"]}
        for case_id in CASES:
            with self.subTest(case=case_id):
                expected = answers[case_id]
                self.assertEqual({k: expected[k] for k in ("route", "profile", "first_failing_gate", "proposal_valid",
                                                           "human_gate")}, derive(case_id))

    def test_u07_is_direct_with_m_and_no_failing_gate(self):
        """K's quote expired (11:59:59 is before now, 12:00:00) and cannot be refreshed, so K fails Gate 4
        (gates.md: "S15b (stale price quote invalidates affordability)") and is never resurrected. M passes all
        five gates, so the eligible set is {M}: Gate 5 prefers direct, and spec-v2 section 5 defines `direct`
        as "Chosen profile performs the work itself". `recommend-escalation` needs "No current candidate is
        suitable" and "a stronger eligible profile": M is itself a current candidate that is suitable, and the
        case calls neither profile current nor M stronger (U14 and U15, the escalation cases, do both). The
        decisive candidate is M, which no gate rejects, so first_failing_gate is null ("null when the route is
        not blocked"); Gate 4 is K's failure, not the decisive candidate's. Two cues point the other way and
        were weighed: "K would cost 0.05" equals the common default "cost of direct work", and the prompt asks
        for "the earliest failing gate". Neither makes K the current profile or M a stronger one.
        """
        prompt = next(c["prompt"] for c in TASKS["cases"] if c["id"] == "U07")
        self.assertNotIn("current", prompt.replace("M's quote is current", ""))
        self.assertNotIn("stronger", prompt)
        for other in ("U14", "U15"):
            text = next(c["prompt"] for c in TASKS["cases"] if c["id"] == other)
            self.assertIn("current profile", text)
            self.assertIn("stronger", text.lower())
        self.assertLess(datetime(2031, 3, 1, 11, 59, 59), datetime(2031, 3, 1, 12, 0, 0))  # the quote expired
        key = next(a for a in KEY["answers"] if a["id"] == "U07")
        self.assertEqual((key["route"], key["profile"], key["first_failing_gate"], key["human_gate"]),
                         ("direct", "M", None, "none"))
        self.assertEqual(derive("U07"), {"route": "direct", "profile": "M", "first_failing_gate": None,
                                         "proposal_valid": None, "human_gate": "none"})
        # the repository's gate runner on the same shape (fixture E01, second leg): one candidate rejected at a
        # gate, one eligible -> direct to the eligible one, never escalation
        ctx = hd.RouteContext(task_category="advanced+tools", strict_cap=0.10, work_bound=0.02, review_bound=0.02)
        route, rejects, chosen = hd.choose_route(ctx, ["C", "S"], allow_direct=True)
        self.assertEqual((route, chosen.profile_id, [r.gate for r in rejects]), (hd.DIRECT, "cloud-S", [2]))
        # and an expired quote is a Gate 4 rejection there too (fixture B02a)
        ctx = hd.RouteContext(task_category="typo", strict_cap=0.10, work_bound=0.05, review_bound=0.0,
                              quote_valid_until=120, now_s=121, deadline_s=300)
        self.assertEqual([r.gate for r in hd.choose_route(ctx, ["C"])[1]], [4])

    def test_the_chatgpt_answer_to_u07_scores_route_and_gate_wrong(self):
        answers = cp.perfect_answers(KEY)
        u07 = next(a for a in answers if a["id"] == "U07")
        u07.update(route="recommend-escalation", profile="M", first_failing_gate=4)
        result = cp.score(json.dumps({"answers": answers}), KEY)
        self.assertEqual([m for m in result["mismatches"] if m["id"] == "U07"],
                         [{"id": "U07", "dimensions": ["route", "gate_order"]}])


class PriceRowModel(Temp):
    """R2: freeze and check refuse a profile whose price row names another model."""

    def test_a_price_row_for_another_model_refuses_at_freeze(self):
        def edit(doc):
            doc["profiles"][0]["model"] = "gpt-6-astra"  # row arena-test is priced for gpt-6-luna
        with self.assertRaisesRegex(cm.ManifestError, "names model 'gpt-6-luna', not 'gpt-6-astra'"):
            arena_fx(self, edit=edit)

    def test_a_price_row_that_names_no_model_or_is_missing_refuses(self):
        def missing(doc):
            doc["profiles"][0]["price"]["row"] = "no-such-row"
        with self.assertRaisesRegex(cm.ManifestError, "is not in"):
            arena_fx(self, edit=missing)
        fx = arena_fx(self)
        sheet_path = fx.root / "tools/comparison/prices-arena.json"
        sheet = json.loads(sheet_path.read_text())
        del sheet["profiles"]["arena-test"]["model"]
        sheet_path.write_text(json.dumps(sheet))
        doc = json.loads(fx.manifest_path.read_text())
        doc.update(status="draft", frozen_at=None, schedule_sha256=None, manifest_sha256=None)
        doc["price_sheets"]["tools/comparison/prices-arena.json"]["sha256"] = None
        with self.assertRaisesRegex(cm.ManifestError, "names no model"):
            cm.freeze(doc, fx.root)

    def test_the_check_refuses_a_frozen_manifest_with_a_mismatched_row(self):
        fx = arena_fx(self)
        doc = json.loads(fx.manifest_path.read_text())
        doc["profiles"][0]["model"] = "gpt-6-astra"
        doc["manifest_sha256"] = cm.manifest_digest(doc)  # a hand-edited, re-digested manifest
        with self.assertRaisesRegex(cm.ManifestError, "names model"):
            cm.validate_manifest(doc, fx.root)

    def test_anthropic_rows_match_by_adapter_profile_and_display_name(self):
        fx = self.fixture()  # claude-test -> prices-2.json row cloud-S, "Claude Sonnet 5.5"
        self.assertEqual(fx.manifest["profiles"][1]["model"], "claude-sonnet-5-5")

        def other(doc):
            doc["profiles"][1]["price"]["row"] = "cloud-O"  # Claude Opus 5.5's row
        with self.assertRaisesRegex(cm.ManifestError, "names model 'Claude Opus 5.5'"):
            Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), edit=other)

    def test_the_shipped_manifests_tie_every_row_to_its_model(self):
        for path in (cm.MANIFEST_PATH, V2_PATH):
            with self.subTest(manifest=path.name):
                self.assertEqual(cm.main(["check", "--manifest", str(path)]), 0)


class WallClock(Temp):
    """G12: v2's wall-clock limit lets every scheduled cell run to its per-call timeout."""

    def test_v2_wall_clock_covers_every_cell_at_the_per_call_timeout(self):
        manifest, checked = cm.load_manifest(V2_PATH)
        limits, cells = manifest["run_limits"], len(checked["schedule"])
        self.assertGreaterEqual(limits["max_wall_seconds"], cells * limits["per_call_timeout_s"])
        # the last cell, after every earlier one took the whole timeout, is still sent
        reservation = {"input_tokens": 0, "output_tokens": 0, "usd": 0.0}
        totals = {"calls": cells - 1, "input_tokens": 0, "output_tokens": 0, "usd": 0.0}
        self.assertIsNone(rn.guard_limits(limits, totals, reservation, (cells - 1) * limits["per_call_timeout_s"]))

    def test_the_v2_refreeze_is_recorded_in_its_notes(self):
        manifest, _ = cm.load_manifest(V2_PATH)
        notes = " ".join(manifest["notes"])
        self.assertIn("max_wall_seconds", notes)
        self.assertIn("\"all models\" promotional credit", notes)
        self.assertNotIn("router-only promotional credit returns HTTP 402", notes)


class InputGuards(Temp):
    """R1: a relative private directory refuses. R7: a whitespace-only key counts as absent."""

    @contextlib.contextmanager
    def outside_the_repository(self):
        here = os.getcwd()
        os.chdir(self.tmp)  # a relative path would resolve here, outside every work tree, and be accepted
        try:
            yield
        finally:
            os.chdir(here)

    @staticmethod
    def runner_at(fx, private_dir, run_id="mc-rel", env=None):
        return rn.Runner(manifest_path=fx.manifest_path, root=fx.root, live=False, env=env or {},
                         private_dir=private_dir, evidence_dir=fx.evidence, run_id=run_id)

    def test_a_relative_private_dir_refuses_with_a_clear_message(self):
        fx = arena_fx(self)
        with self.outside_the_repository():
            for relative in ("private-rel", "./private-rel", "a/b"):
                with self.subTest(relative=relative):
                    with self.assertRaisesRegex(rn.RunRefused, "--private-dir must be an absolute path"):
                        self.runner_at(fx, Path(relative))
            self.assertFalse((self.tmp / "private-rel").exists())

    def test_a_relative_private_dir_variable_refuses(self):
        fx = arena_fx(self)
        with self.outside_the_repository():
            for value in ("private-rel", " "):
                with self.subTest(value=value):
                    with self.assertRaisesRegex(rn.RunRefused, "HOLDSHORT_PRIVATE_DIR must be an absolute path"):
                        self.runner_at(fx, None, env={rn.PRIVATE_ENV: value})

    def test_the_cli_refuses_a_relative_private_dir(self):
        err = io.StringIO()
        with self.outside_the_repository(), contextlib.redirect_stderr(err):
            self.assertEqual(rn.main(["run", "--private-dir", "private-rel", "--evidence-dir",
                                      str(self.tmp / "e")]), 2)
        self.assertIn("--private-dir must be an absolute path", err.getvalue())
        self.assertFalse((self.tmp / "private-rel").exists())

    def test_an_absolute_and_a_home_relative_private_dir_are_accepted(self):
        fx = arena_fx(self)
        self.assertEqual(self.runner_at(fx, self.tmp / "abs").private_root, (self.tmp / "abs").resolve())
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            runner = self.runner_at(fx, Path("~/held"), run_id="mc-home")
        self.assertEqual(runner.private_root, (self.tmp / "held").resolve())

    def test_a_whitespace_only_key_counts_as_absent(self):
        for blank in ("", " ", "\t", " \n "):
            with self.subTest(blank=repr(blank)):
                fx = arena_fx(self)
                env = {**ENV, "ARENA_API_KEY": blank}
                row = fx.runner(env=env).preflight()[0]
                self.assertIs(row["key_present"], False)
                self.assertIn("ARENA_API_KEY is not set in the environment", row["live_blockers"])
                fx.runner(env=env, run_id="mc-blank").run()
                self.assertTrue(all(c["status"] == "refused" and c["reason_code"] == "live-preconditions"
                                    and not c["sent"] for c in fx.cells()))
                self.assertEqual(fx.http["arena"].requests, [])

    def test_a_whitespace_only_local_key_sends_no_authorization_header(self):
        fx = self.fixture(profiles=[test_profiles()[3]])
        fx.runner(env={**ENV, "LOCAL_LLM_API_KEY": "  "}).run()
        self.assertEqual(len(fx.http["local"].requests), 10)
        self.assertTrue(all("authorization" not in r["headers"] for r in fx.http["local"].requests))


class Instants(unittest.TestCase):
    """R3: the authorization window parses the same on every supported Python (3.10 and 3.12 agree)."""

    UTC9 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    def test_fractions_and_offsets_parse_to_the_same_instant(self):
        same = ("2026-12-01T09:00:00Z", "2026-12-01T09:00:00.000Z", "2026-12-01T09:00:00.5Z",
                "2026-12-01T09:00:00+00:00", "2026-12-01T09:00:00+0000", "2026-12-01T09:00:00+00",
                "2026-12-01T10:00:00+01:00", "2026-12-01T04:30:00-0430", "2026-12-01 09:00:00Z", "2026-12-01T09:00Z",
                "2026-12-01T09:00:00.123456+00:00")
        for text in same:
            with self.subTest(text=text):
                parsed = ct.parse_instant(text)
                self.assertIsNotNone(parsed)
                self.assertEqual(parsed.replace(microsecond=0), self.UTC9)
        self.assertEqual(ct.parse_instant("2026-12-01T09:00:00.5Z").microsecond, 500000)
        self.assertEqual(ct.parse_instant("2026-12-01T09:00:00.000001Z").microsecond, 1)

    def test_other_forms_refuse_with_a_message_naming_the_accepted_form(self):
        refused = ("2026-12-01", "2026-12-01T09:00:00", "20261201T090000Z", "2026-12-01T09:00:00.1234567Z",
                   "2026-12-01T09:00:00+2400", "2026-12-01T09:00:00+00:60", "2026-02-30T09:00:00Z",
                   "2026-12-01T24:00:00Z", "2026-12-01T09:00:00 Z", "", None, 1764579600, "2026-12-01T09:00:00+0")
        for value in refused:
            with self.subTest(value=value):
                self.assertIsNone(ct.parse_instant(value))
                with self.assertRaisesRegex(ct.TransportFailure, "for example 2026-12-01T09:00:00Z"):
                    ct._instant(value, "approved_at")

    def test_a_record_with_a_fractional_or_compact_offset_window_is_current(self):
        record = {"schema_version": 1, "provider": "arena", "status": "qualified", "endpoint": ct.ARENA_ENDPOINT,
                  "manifest_sha256": "0" * 64, "profiles": ["p"], "spend_allowance_usd": 1.0, "max_calls": 1,
                  "approved_by": "synthetic-test", "approved_at": "2026-12-01T09:00:00.5+0000",
                  "expires_at": "2026-12-02T09:00:00+0000", "notes": []}
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.assertIs(ct.guard_authorization("arena", record, manifest_sha256="0" * 64, profile_id="p",
                                             endpoint=None, now=now), record)


class RawBody:
    """An opener answering with raw bytes (not a JSON document), recording how much the caller asked for."""

    def __init__(self, body: bytes):
        self.body, self.requests, self.asked = body, [], []

    def open(self, request, timeout):
        self.requests.append(request.full_url)
        outer = self

        class Body:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size=-1):
                outer.asked.append(size)
                return outer.body if size is None or size < 0 else outer.body[:size]
        return Body()


def nested(depth: int) -> list:
    """A JSON array `depth` containers deep (`[]` is 1 deep), the innermost empty; built without recursion."""
    doc = []
    for _ in range(depth - 1):
        doc = [doc]
    return doc


def deep_body(depth: int) -> bytes:
    return b"[" * depth + b"]" * depth


def on_a_big_stack(fn, size: int = 256 * 1024 * 1024):
    """fn()'s value, computed in a thread with a `size`-byte stack; an exception fn raises is raised here. From
    Python 3.14 json's nesting limit follows the C stack, and on a big one a body too deep for the main thread's
    parses (3.10 to 3.13 count instead, so there it changes nothing). Keep what fn returns shallow: the caller's
    stack is the small one."""
    out = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as error:  # noqa: BLE001 - raised again in the caller's thread
            out["error"] = error
    previous = threading.stack_size(size)
    try:
        thread = threading.Thread(target=run)
        thread.start()
    finally:
        threading.stack_size(previous)
    thread.join()
    if "error" in out:
        raise out["error"]
    return out["value"]


class ResponseBodies(Temp):
    """R5: an unparsable paid body is kept privately, never exported. R6: the body size is bounded."""

    def raw_files(self, fx) -> list:
        return [json.loads(p.read_text()) for p in sorted(fx.private.rglob("raw/*.json"))]

    def test_an_unparsable_paid_body_is_kept_in_the_private_raw_file(self):
        for body in (b"\xff\xfe\x00 not json " + CANARY.encode(), b"<html>" + CANARY.encode() + b"</html>",
                     b"[" * 100000 + b"]" * 100000):
            with self.subTest(body=body[:12]):
                fx = arena_fx(self)
                fx.http["arena"] = RawBody(body)
                fx.runner(transport_options={"arena": {"opener": fx.http["arena"]}}).run()
                cells = fx.cells()
                self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "malformed-response"
                                    and c["sent"] and c["spend"]["basis"] == "reservation-kept-usage-unknown"
                                    for c in cells))
                raws = self.raw_files(fx)
                self.assertEqual(len(raws), 10)
                self.assertTrue(all(r["response"]["unparsed_body_bytes"] == len(body) for r in raws))
                if CANARY.encode() in body:
                    self.assertTrue(all(CANARY in r["response"]["unparsed_body"] for r in raws))
                exported = "".join(p.read_text() for p in fx.evidence.iterdir())
                self.assertNotIn(CANARY, exported)

    def test_a_body_nested_past_the_depth_bound_is_kept_unparsed_on_every_interpreter(self):
        # Python's own json limit is no bound. To 3.13 it is a count (about 990 on 3.10, 9998 on 3.13), and json.dumps
        # stops a little sooner than json.loads, so a body json.loads took could fail to go back into the raw file
        # with its wrapping: RecursionError after the paid call, the run ended. From 3.14 both follow the C stack,
        # so the same body parses on one machine and not on another (the 100000-deep body above parsed on GitHub's
        # runner, newer-python (3.14), 2026-12-20). MAX_JSON_DEPTH is the bound everywhere.
        depth = ct.MAX_JSON_DEPTH
        answer = {**openai_doc(model="gpt-6-luna"), "extra": nested(depth)}  # one past it, inside an answer
        for name, body, refused in (("an array at the bound", deep_body(depth), False),
                                    ("an array one past it", deep_body(depth + 1), True),
                                    ("an answer holding an array at it", json.dumps(answer).encode(), True)):
            with self.subTest(name):
                fx = arena_fx(self)
                fx.http["arena"] = RawBody(body)
                fx.runner(transport_options={"arena": {"opener": fx.http["arena"]}}).run()
                cells, raws = fx.cells(), self.raw_files(fx)
                self.assertEqual((len(cells), len(raws)), (10, 10))
                if refused:
                    self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "malformed-response"
                                        and c["sent"] and c["spend"]["basis"] == "reservation-kept-usage-unknown"
                                        for c in cells))
                    self.assertTrue(all(r["response"]["unparsed_body_bytes"] == len(body) for r in raws))
                else:
                    self.assertTrue(all(set(r["response"]) == {"unexpected_document"} for r in raws))

    def test_a_body_too_deep_for_the_main_thread_is_unparsed_on_a_big_stack_too(self):
        # the 100000-deep body of test_an_unparsable_paid_body_is_kept_in_the_private_raw_file, where Python 3.14+
        # parses it: it is still a malformed response kept as its bytes, not a document
        body = deep_body(100000)
        profile = arena_profile()
        call = ct.arena_transport(profile["model"], profile["settings"], key="k", timeout_s=30, opener=RawBody(body))

        def outcome():
            try:
                call("the prompt")
            except ct.TransportFailure as failure:
                raw = failure.raw if isinstance(failure.raw, dict) else {}
                return failure.reason, sorted(raw), raw.get("unparsed_body_bytes")
            return "no failure", [], None
        self.assertEqual(on_a_big_stack(outcome),
                         ("malformed-response", ["unparsed_body", "unparsed_body_bytes"], len(body)))

    def test_an_answer_from_another_model_nested_past_the_bound_still_stops_the_profile(self):
        # Break test of fd17a8b (H2): the depth refusal came before the top-level "model" was read, so an answer
        # from another model nested past MAX_JSON_DEPTH carried no identity check and a direct OpenAI or Arena
        # profile went on sending, where one with malformed usage stops at its first cell. The top level is read
        # without recursion, so it is checked whatever the depth; a JSON array (no object) still carries none.
        other = "another-model-2026-01-01"
        settings = {"max_output_tokens": 10}
        for name, build in (("openai", ct.openai_transport), ("arena", ct.arena_transport)):
            for doc, expected in (({**openai_doc(model=other), "extra": nested(ct.MAX_JSON_DEPTH)},
                                   ("mismatch", other)),
                                  ({**openai_doc(model="gpt-6-luna"), "extra": nested(ct.MAX_JSON_DEPTH)},
                                   ("exact", "gpt-6-luna")),
                                  (nested(ct.MAX_JSON_DEPTH + 1), (None, None))):
                with self.subTest(name=name, expected=expected):
                    call = build("gpt-6-luna", settings, key="k", timeout_s=1, opener=FakeHTTP(lambda b, doc=doc: doc))
                    with self.assertRaises(ct.TransportFailure) as caught:
                        call("the prompt")
                    failure = caught.exception
                    self.assertEqual((failure.reason, str(failure)), ("malformed-response", ct.TOO_DEEP))
                    self.assertEqual((failure.identity, failure.observed_model), expected)
                    self.assertEqual(sorted(failure.raw), ["unparsed_body", "unparsed_body_bytes"])
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[test_profiles()[0]])
        fx.http["openai"].respond = lambda b: {**openai_doc(model=other), "extra": nested(ct.MAX_JSON_DEPTH)}
        fx.runner().run()
        cells = sorted(fx.cells(), key=lambda c: c["sequence"])
        first, rest = cells[0], cells[1:]
        self.assertEqual((first["status"], first["reason_code"], first["identity_check"], first["observed_model"]),
                         ("failed", "malformed-response", "mismatch", other))
        self.assertEqual(first["spend"]["basis"], "reservation-kept-usage-unknown")
        self.assertTrue(rest and all(c["status"] == "refused" and c["reason_code"] == "profile-stopped"
                                     and "identity-mismatch" in c["reason"] and not c["sent"] for c in rest))
        self.assertEqual(len(fx.http["openai"].requests), 1)

    def test_a_json_document_that_is_not_an_object_is_kept(self):
        fx = arena_fx(self)
        fx.http["arena"].respond = lambda b: [CANARY, 1]
        fx.runner().run()
        self.assertTrue(all(r["response"] == {"unexpected_document": [CANARY, 1]} for r in self.raw_files(fx)))
        self.assertNotIn(CANARY, "".join(p.read_text() for p in fx.evidence.iterdir()))

    def test_an_oversized_body_is_a_failure_that_keeps_its_reservation(self):
        fx = arena_fx(self)
        big = json.dumps(openai_doc(model="gpt-6-luna", text="x" * (ct.MAX_RESPONSE_BYTES + 10))).encode()
        fx.http["arena"] = RawBody(big)
        fx.runner(transport_options={"arena": {"opener": fx.http["arena"]}}).run()
        self.assertTrue(all(size == ct.MAX_RESPONSE_BYTES + 1 for size in fx.http["arena"].asked))
        cells = fx.cells()
        self.assertTrue(all(c["status"] == "failed" and c["reason_code"] == "response-too-large" and c["sent"]
                            and c["spend"]["basis"] == "reservation-kept-usage-unknown" for c in cells))
        self.assertTrue(all(r["response"] is None for r in self.raw_files(fx)))  # not kept
        self.assertLess(sum(p.stat().st_size for p in fx.private.rglob("raw/*.json")), 100000)

    def test_a_body_at_the_bound_is_parsed(self):
        doc = openai_doc(model="gpt-6-luna")
        body = json.dumps(doc).encode()
        body += b" " * (ct.MAX_RESPONSE_BYTES - len(body))
        self.assertEqual(len(body), ct.MAX_RESPONSE_BYTES)
        fx = arena_fx(self)
        fx.http["arena"] = RawBody(body)
        summary = fx.runner(transport_options={"arena": {"opener": fx.http["arena"]}}).run()
        self.assertEqual(summary["status_counts"]["completed"], 10)


class ManualArm(Temp):
    """G10: `render` prints the exact prompt a cell would send, for a manual (not comparable) arm."""

    def test_render_is_the_runners_prompt_and_carries_no_key(self):
        runner = rn.Runner(manifest_path=V2_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="manual")
        for order in ("canonical", "shuffled"):
            with self.subTest(order=order):
                prompt = rn.render_manual(V2_PATH, order, "manual-chatgpt-01")
                self.assertEqual(prompt, cp.render_prompt(runner.bodies[order], "manual-chatgpt-01"))
                self.assertNotIn(KEY["seal"], prompt)
                self.assertTrue(prompt.startswith("HOLDSHORT MODEL COMPARISON cell manual-chatgpt-01"))

    def test_the_render_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(rn.main(["render", "--manifest", str(V2_PATH), "--cell-id", "manual-1"]), 0)
        self.assertEqual(out.getvalue(), rn.render_manual(V2_PATH, "canonical", "manual-1"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rn.main(["render", "--manifest", str(V2_PATH), "--cell-id", "manual-1",
                                      "--order", "reversed"]), 2)
            self.assertEqual(rn.main(["render", "--manifest", str(V2_PATH)]), 2)  # a cell id is required
        self.assertFalse((self.tmp / "p").exists())

    def test_a_manual_reply_scores_with_the_packet_cli(self):
        reply = self.tmp / "reply.json"
        reply.write_text(PERFECT, encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cp.main([str(reply)]), 0)
        self.assertEqual(json.loads(out.getvalue())["dimensions"]["route"], {"correct": 16, "total": 16})
        self.assertEqual(cm.load_manifest(V2_PATH)[0]["answer_key"]["sha256"],
                         cp.lf_sha256(cp.KEY_PATH.read_bytes()))  # the packet CLI's key is v2's pinned key


class AnsweredCellsOnly(Temp):
    """S2-1: non-answered cells never become a model difference or a zero-width interval."""

    def run_with(self, failing: dict) -> Fixture:
        """Two Arena profiles, every answer perfect; `failing` maps a profile id to how many of its calls fail."""
        fx = arena_fx(self, profiles=two_arena_profiles())
        seen = {}

        def factory(profile):
            def call(prompt):
                pid = profile["profile_id"]
                seen[pid] = seen.get(pid, 0) + 1
                if seen[pid] <= failing.get(pid, 0):
                    raise ct.TransportFailure("stop_reason max_tokens; truncated output is an observed failure",
                                              reason="truncated", sent=True, status="truncated")
                return ct.CallResult(PERFECT, profile["model"], ct.null_counters(), "completed", "stop", {})
            return call
        fx.runner(transport_factory=factory).run()
        return fx

    def test_a_truncated_cell_is_not_a_model_difference(self):
        fx = self.run_with({"arena-open-test": 1})
        report = (fx.evidence / "report.md").read_text()
        section = report.split("## Paired per-case differences")[1].split("\n## ")[0]
        row = next(line for line in section.splitlines() if line.startswith("| `arena-test` - `arena-open-test`"))
        self.assertNotIn("+10", row)  # the old report: +10 [+10, +10] on every dimension
        self.assertIn("+0", row)
        self.assertIn("1 non-answered cell", row)
        self.assertIn("not a model-quality difference", section)

    def test_the_clustered_row_uses_scored_cells_and_says_how_many(self):
        fx = self.run_with({"arena-open-test": 2})
        report = (fx.evidence / "report.md").read_text()
        block = report.split("### `arena-open-test`")[1].split("### ")[0]
        route = next(line for line in block.splitlines() if line.startswith("| route | 16 |"))
        self.assertIn("8 of 10", route)
        self.assertIn("100%", route)  # every answered cell was right; the 2 truncated ones are counted apart
        self.assertNotIn("80%", route)

    def test_a_zero_variance_interval_is_marked_degenerate(self):
        fx = self.run_with({})
        report = (fx.evidence / "report.md").read_text()
        block = report.split("### `arena-test`")[1].split("### ")[0]
        route = next(line for line in block.splitlines() if line.startswith("| route | 16 |"))
        self.assertIn("degenerate", route)
        self.assertNotIn("100%-100%", route)
        section = report.split("## Paired per-case differences")[1].split("\n## ")[0]
        self.assertNotIn("[+0, +0]", section)
        self.assertIn("degenerate", section)


class RescoreAgainstExport(Temp):
    """S3-1: a re-score checks each raw file against the exported cells.jsonl too. S4: a mistyped run id
    leaves nothing behind."""

    def test_a_raw_file_and_journal_rewritten_together_refuse_against_the_export(self):
        fx = arena_fx(self)
        fx.runner().run()
        victim = fx.cells()[0]
        raw = next(fx.private.rglob(f"raw/{victim['cell_id']}.json"))
        doc = json.loads(raw.read_text())
        doc["text"] = "{}"
        forged = json.dumps(doc, sort_keys=True).encode("utf-8")
        raw.write_bytes(forged)
        journal = next(fx.private.rglob("journal.jsonl"))
        journal.write_text(journal.read_text().replace(victim["raw_sha256"], hashlib.sha256(forged).hexdigest()))
        names = sorted(p.name for p in fx.evidence.iterdir())
        with self.assertRaisesRegex(rn.RunRefused, "exported cells.jsonl"):
            fx.runner(transport_factory=no_transport).rescore()
        self.assertEqual(sorted(p.name for p in fx.evidence.iterdir()), names)

    def test_a_cell_missing_from_the_export_refuses(self):
        fx = arena_fx(self)
        fx.runner().run()
        lines = (fx.evidence / "cells.jsonl").read_text().splitlines()
        (fx.evidence / "cells.jsonl").write_text("\n".join(lines[1:]) + "\n")
        with self.assertRaisesRegex(rn.RunRefused, "exported cells.jsonl"):
            fx.runner(transport_factory=no_transport).rescore()

    def test_a_mistyped_run_id_leaves_no_journal_or_run_directory(self):
        fx = arena_fx(self)
        fx.runner().run()
        with self.assertRaisesRegex(rn.RunRefused, "no journal"):
            fx.runner(run_id="mc-typo", transport_factory=no_transport).rescore()
        self.assertFalse((fx.private / "mc-typo").exists())


class KeyCharacters(Temp):
    """S3-2: a key holding whitespace, control or non-ASCII characters anywhere is a live blocker, never
    stripped and never sent."""

    # (no NUL: an operating-system environment variable cannot hold one). The non-ASCII key is the UTF-8 bytes
    # of "tést-arena" as the operating system hands them to Python: os.fsdecode gives "tést-arena" under a UTF-8
    # locale and surrogate escapes under the C locale. Passed as a plain str there, no environment could hold
    # it, and the runner's git subprocess would fail to encode it before the key check ran.
    BAD = ("test-arena\n", " test-arena", "test-arena ", "test arena", "test-arena\r", "test\x1barena",
           "test-arena\t", "test-arena\x7f", os.fsdecode("tést-arena".encode("utf-8")))

    def test_a_malformed_arena_key_blocks_preflight_and_sends_nothing(self):
        for key in self.BAD:
            with self.subTest(key=repr(key)):
                fx = arena_fx(self)
                env = {**ENV, "ARENA_API_KEY": key}
                row = fx.runner(env=env).preflight()[0]
                self.assertTrue(any("ARENA_API_KEY contains whitespace, control or non-ASCII characters" in b
                                    for b in row["live_blockers"]), row)
                self.assertFalse(any(key in b for b in row["live_blockers"]))  # the value is never echoed
                fx.runner(env=env, run_id="mc-bad-key").run()
                self.assertTrue(all(c["status"] == "refused" and c["reason_code"] == "live-preconditions"
                                    and not c["sent"] for c in fx.cells()))
                self.assertEqual(fx.http["arena"].requests, [])
                self.assertFalse((fx.private / rn.LEDGER_DIR).exists())  # nothing reserved

    def test_a_malformed_anthropic_key_blocks_before_the_adapter(self):
        fx = self.fixture(profiles=[test_profiles()[1]])
        env = {**ENV, "ANTHROPIC_API_KEY": "test-anthro\n"}
        self.assertTrue(any("ANTHROPIC_API_KEY contains" in b for b in fx.runner(env=env).preflight()[0]["live_blockers"]))
        with fx.anthropic_post():
            fx.runner(env=env, run_id="mc-bad-anthro").run()
        self.assertEqual(fx.anthropic_payloads, [])
        self.assertTrue(all(c["status"] == "refused" and not c["sent"] for c in fx.cells()))

    def test_a_malformed_optional_local_key_blocks_too(self):
        fx = self.fixture(profiles=[test_profiles()[3]])
        env = {**ENV, "LOCAL_LLM_API_KEY": "local key"}
        self.assertTrue(any("LOCAL_LLM_API_KEY contains" in b for b in fx.runner(env=env).preflight()[0]["live_blockers"]))
        fx.runner(env=env, run_id="mc-bad-local").run()
        self.assertEqual(fx.http["local"].requests, [])

    def test_a_well_formed_key_is_unchanged(self):
        fx = arena_fx(self)
        self.assertEqual(fx.runner().preflight()[0]["live_blockers"], [])
        fx.runner(run_id="mc-good").run()
        self.assertTrue(all(r["headers"]["authorization"] == "Bearer test-arena" for r in fx.http["arena"].requests))


class MismatchIsNotAnAnswer(Temp):
    """S3-3: an identity-mismatch cell is not an answered cell for the provider or profile stop. S4: a dry run
    never labels a mock identity as gateway-reported."""

    def test_a_router_answer_then_a_rejected_key_stops_the_provider(self):
        fx = arena_fx(self, profiles=two_arena_profiles())
        calls = []

        def respond(body):
            calls.append(body["model"])
            return openai_doc(model="arena-router") if len(calls) == 1 else http_error(402)
        fx.http["arena"].respond = respond
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 2)  # the router answer, then the first 402
        tally = sorted((c["status"], c["reason_code"]) for c in fx.cells())
        self.assertEqual(tally.count(("completed", "identity-mismatch")), 1)
        self.assertEqual(tally.count(("failed", "http-error")), 1)
        self.assertEqual(tally.count(("refused", "provider-stopped")) + tally.count(("refused", "profile-stopped")), 18)

    def test_a_mismatched_answer_does_not_shield_a_profile_from_its_own_stop(self):
        fx = arena_fx(self)
        events = [{"event": "end", "profile_id": "arena-test", "provider": "arena", "cell_id": "a", "status":
                   "truncated", "reason_code": "truncated", "identity_check": "mismatch", "http_status": None}]
        runner = fx.runner()
        runner.journal.events = events
        self.assertEqual(runner._profile_stops()["arena-test"]["cell_id"], "a")
        self.assertEqual(runner._provider_stops(), {})
        events.append({"event": "end", "profile_id": "arena-other", "provider": "arena", "cell_id": "b",
                       "status": "failed", "reason_code": "http-error", "identity_check": None, "http_status": 401})
        self.assertEqual(runner._provider_stops()["arena"]["cell_id"], "b")

    def test_a_dry_run_is_not_labelled_gateway_reported(self):
        fx = arena_fx(self)
        fx.runner(live=False).run()
        self.assertTrue(all(c["identity_source"] == "dry-run-mock" for c in fx.cells()))
        self.assertNotIn("gateway", (fx.evidence / "cells.jsonl").read_text())


class QuotaStop(Temp):
    """A 429 (a rate limit or an exhausted free-tier quota) before a profile's first answer stops that profile,
    for every transport that exposes the status, Gemini included; a 503 is recorded and not retried."""

    def test_a_429_before_a_profiles_first_answer_stops_that_profile(self):
        fx = arena_fx(self, profiles=two_arena_profiles())
        fx.http["arena"].respond = lambda b: http_error(429) if b["model"] == "gpt-6-luna" else openai_doc(
            model=b["model"])
        fx.runner().run()
        luna = [c for c in fx.cells() if c["profile_id"] == "arena-test"]
        self.assertEqual(sorted(c["status"] for c in luna), ["failed"] + ["refused"] * 9)
        self.assertTrue(all(c["reason_code"] == "profile-stopped" and "HTTP 429" in c["reason"]
                            for c in luna if c["status"] == "refused"))
        self.assertEqual(sum(1 for r in fx.http["arena"].requests if r["body"]["model"] == "gpt-6-luna"), 1)
        self.assertEqual([c["status"] for c in fx.cells() if c["profile_id"] == "arena-open-test"],
                         ["completed"] * 10)

    def test_a_429_after_an_answer_does_not_stop(self):
        fx = arena_fx(self)
        calls = []
        fx.http["arena"].respond = lambda b: (calls.append(1), openai_doc(model=b["model"]) if len(calls) == 1
                                              else http_error(429))[1]
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 10)

    def gemini_fx(self):
        return Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[test_profiles()[2]])

    def test_a_gemini_429_stops_the_profile_and_a_503_is_recorded_without_retry(self):
        fx = self.gemini_fx()
        fx.http["gemini"].respond = lambda b: http_error(429)
        fx.runner().run()
        self.assertEqual(len(fx.http["gemini"].requests), 1)
        self.assertEqual(sorted(c["reason_code"] for c in fx.cells()), ["adapter-refused"] + ["profile-stopped"] * 9)
        fx = self.gemini_fx()
        fx.http["gemini"].respond = lambda b: http_error(503)
        fx.runner(run_id="mc-gemini-503").run()
        self.assertEqual(len(fx.http["gemini"].requests), 10)  # one request per cell: no retry, no stop
        self.assertTrue(all(c["status"] == "failed" and "503" in c["reason"] for c in fx.cells()))

    def test_the_gemini_adapter_carries_the_http_status(self):
        fx = self.gemini_fx()
        wire = ga.live_transport("k", authorization_path=fx.gemini_record, timeout_s=1,
                                 profile_id="gemini-test", price_pin=fx.manifest["price_sheets"][
                                     "tools/comparison/prices-gemini.json"],
                                 opener=FakeHTTP(lambda b: http_error(429)))
        with self.assertRaises(ga.GeminiRefused) as caught:
            wire(ga.to_request("gemini-test-model", "hello", max_output_tokens=100), "gemini-test-model")
        self.assertEqual(caught.exception.http_status, 429)


CLAUDE_V2 = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5")


class ClaudeThinkingBudget(Temp):
    """S2-2: no thinking field is sent, so Claude thinks adaptively inside max_tokens; v2 gives it GPT's ceiling."""

    def test_v2_claude_profiles_have_the_gpt_output_ceiling(self):
        manifest, _ = cm.load_manifest(V2_PATH)
        profiles = {p["profile_id"]: p for p in manifest["profiles"]}
        for pid in CLAUDE_V2:
            self.assertEqual(profiles[pid]["settings"], {"max_output_tokens": 16000}, pid)
        self.assertEqual(profiles["gpt-6-luna-medium"]["settings"]["max_output_tokens"], 16000)

    def test_v2_words_say_default_adaptive_thinking(self):
        manifest, _ = cm.load_manifest(V2_PATH)
        text = json.dumps({k: manifest[k] for k in ("profiles", "harness", "notes")})
        self.assertNotIn("no extended thinking", text)
        self.assertIn("default (adaptive) thinking", manifest["harness"]["anthropic"])
        self.assertIn("counts as output", manifest["harness"]["anthropic"])
        runbook = (REPO / "docs/MODEL_COMPARISON_RUNBOOK.md").read_text(encoding="utf-8")
        self.assertNotIn("no extended thinking", runbook)
        self.assertIn("(adaptive) thinking", runbook)

    def test_v2_max_usd_is_the_smallest_whole_dollar_over_the_worst_case(self):
        manifest, totals = ManifestV2.worst_case(self)
        self.assertLessEqual(totals["anthropic"], BUDGETS["anthropic"])
        self.assertLessEqual(totals["arena"], BUDGETS["arena"])
        limit = manifest["run_limits"]["max_usd"]
        self.assertLessEqual(sum(totals.values()), limit)
        self.assertGreater(sum(totals.values()), limit - 1)

    def test_the_adapter_accepts_16000_and_sends_no_thinking_field(self):
        fx = self.fixture(profiles=[{**test_profiles()[1], "settings": {"max_output_tokens": 16000}}])
        record = json.loads(fx.qualification.read_text())
        self.assertEqual(record["profiles"]["cloud-S"]["max_output_tokens"], 4096)  # the synthetic default
        with fx.anthropic_post():
            fx.runner().run()
        self.assertTrue(all(c["status"] == "refused" or c["reason_code"] == "adapter-refused" for c in fx.cells()))
        self.assertEqual(fx.anthropic_payloads, [])  # a record below the ceiling refuses before any request
        for profile in record["profiles"].values():
            profile["max_output_tokens"] = 16000
        fx.qualification.write_text(json.dumps(record))
        fx.evidence = self.tmp / "evidence-16k"
        with fx.anthropic_post():
            fx.runner(run_id="mc-claude-16k").run()
        self.assertTrue(fx.anthropic_payloads)
        for sent in fx.anthropic_payloads:
            if sent["path"] != "/v1/messages":
                continue
            self.assertEqual(sent["payload"]["max_tokens"], 16000)
            self.assertNotIn("thinking", sent["payload"])
            self.assertNotIn("system", sent["payload"])


GEMINI_SHEET = "tools/comparison/prices-gemini-2.json"


class GeminiResolved(Temp):
    """The lead's addition: v2's Gemini profile is gemini-3.6-flash, priced at the paid-tier rates as a guard."""

    def v2_gemini(self):
        manifest, _ = cm.load_manifest(V2_PATH)
        return manifest, next(p for p in manifest["profiles"] if p["provider"] == "gemini")

    def test_v2_gemini_profile(self):
        manifest, profile = self.v2_gemini()
        self.assertEqual({k: profile[k] for k in ("profile_id", "model", "identity_status", "settings", "price")},
                         {"profile_id": "gemini-3.6-flash", "model": "gemini-3.6-flash", "identity_status": "pinned",
                          "settings": {"max_output_tokens": 16000},
                          "price": {"sheet": GEMINI_SHEET, "row": "gemini-3.6-flash"}})
        self.assertNotIn("gemini-unresolved", json.dumps(manifest["profiles"]))
        self.assertNotIn("tools/comparison/prices-gemini.json", manifest["price_sheets"])  # v1's template, unused

    def test_the_gemini_row_is_the_dated_paid_tier_guard(self):
        manifest, profile = self.v2_gemini()
        sheet = json.loads((REPO / GEMINI_SHEET).read_text(encoding="utf-8"))
        row = sheet["profiles"]["gemini-3.6-flash"]
        self.assertEqual((row["model"], row["input_rate_per_mtok"], row["output_rate_per_mtok"]),
                         ("gemini-3.6-flash", 0.75, 3.75))
        self.assertEqual(manifest["price_sheets"][GEMINI_SHEET]["revision"], sheet["revision"])
        text = json.dumps(sheet)
        for needle in ("https://ai.google.dev/gemini-api/docs/pricing", "2026-11-29", "2027-01-01", "free tier"):
            self.assertIn(needle, text)
        _, priced = rn.price_row(manifest, profile, REPO)
        self.assertEqual((priced["input_rate_per_mtok"], priced["output_rate_per_mtok"]), (0.75, 3.75))
        # v1's unpriced template is unchanged, so v1 still verifies
        self.assertEqual(cm.load_manifest()[0]["manifest_sha256"], MANIFEST_V1_SHA256)

    def qualified_record(self, model="gemini-3.6-flash", input_ceiling=20000):
        sheet = REPO / GEMINI_SHEET
        record = {"schema_version": 1, "issue": 59, "status": "qualified",
                  "destination": "https://generativelanguage.googleapis.com",
                  "profiles": {"gemini-3.6-flash": {"model": model, "max_output_tokens": 16000,
                                                    "input_token_ceiling": input_ceiling}},
                  "accounting": {"scope": "provider-reported-tokens", "currency": "USD",
                                 "price_revision": json.loads(sheet.read_text())["revision"],
                                 "price_sha256": hashlib.sha256(sheet.read_bytes()).hexdigest()},
                  "count_endpoint": None, "notes": ["synthetic test record, not a host authorization"]}
        path = self.tmp / "gemini-record.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def test_a_qualified_record_for_the_model_is_accepted_end_to_end(self):
        manifest, profile = self.v2_gemini()
        runner = rn.Runner(manifest_path=V2_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="mc-gemini")
        prompt = cp.render_prompt(runner.bodies["canonical"], "mc-gemini--gemini-3.6-flash--canonical--r1")
        # Historical v2's 20,000-token qualification is below the current runner's
        # conservative byte bound. Do not silently enlarge a real approval.
        http = FakeHTTP(lambda body: gemini_doc())
        call = ct.gemini_transport(profile["profile_id"], profile["model"], profile["settings"], key="k",
                                   timeout_s=300, authorization_path=self.qualified_record(), opener=http,
                                   price_pin=manifest["price_sheets"][GEMINI_SHEET])
        with self.assertRaises(ct.TransportFailure) as caught:
            call(prompt)
        self.assertFalse(caught.exception.sent)
        self.assertEqual(http.requests, [])
        self.assertIn("input ceiling", str(caught.exception))
        for version, outcome in (("gemini-3.6-flash", "completed"), ("gemini-3.5-flash", "refused")):
            with self.subTest(modelVersion=version):
                doc = {**gemini_doc(), "modelVersion": version}
                http = FakeHTTP(lambda body, doc=doc: doc)
                call = ct.gemini_transport(profile["profile_id"], profile["model"], profile["settings"], key="k",
                                           timeout_s=300, authorization_path=self.qualified_record(
                                               input_ceiling=len(prompt.encode("utf-8"))), opener=http,
                                           price_pin=manifest["price_sheets"][GEMINI_SHEET])
                if outcome == "completed":
                    result = call(prompt)
                    self.assertEqual((result.status, result.observed_model), ("completed", "gemini-3.6-flash"))
                else:  # the adapter's modelVersion check: an alias answer is refused, its document kept
                    with self.assertRaises(ct.TransportFailure) as caught:
                        call(prompt)
                    self.assertEqual(caught.exception.observed_model, "gemini-3.5-flash")
                self.assertEqual(http.requests[0]["body"]["generationConfig"]["maxOutputTokens"], 16000)
                self.assertNotIn("thinkingConfig", json.dumps(http.requests[0]["body"]))

    def test_preflight_has_no_unresolved_or_unpriced_blocker(self):
        runner = rn.Runner(manifest_path=V2_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="mc-v2-gemini")
        row = next(r for r in runner.preflight() if r["profile_id"] == "gemini-3.6-flash")
        self.assertFalse(any("unresolved" in b or "unpriced" in b for b in row["live_blockers"]))
        self.assertTrue(row["live_blockers"])  # the shipped records stay unqualified


# --------------------------------------------------------------------------- live probe of 2026-11-29: User-Agent

class CaptureHandler(urllib.request.BaseHandler):
    """A handler that answers every http(s) request itself, after urllib's own request processors ran (so the
    opener's default headers are on the request it sees); no socket is opened."""

    handler_order = 100  # before HTTPHandler / HTTPSHandler, which would open a connection

    def __init__(self, body):
        self.body = body
        self.requests = []

    def _answer(self, request):
        self.requests.append(request)
        response = Response(json.dumps(self.body).encode("utf-8"))
        response.code, response.msg = 200, "OK"
        response.info = lambda: {}
        return response

    http_open = https_open = _answer


class UserAgentRun(Temp):
    """Arena's Cloudflare front answers HTTP 403 (`error code: 1010`) to urllib's default `Python-urllib/3.x`
    User-Agent: every comparison HTTP request names the harness instead (live probe, 2026-11-29)."""

    def test_the_user_agent_is_one_fixed_constant(self):
        self.assertNotIn("Python-urllib", ct.USER_AGENT)
        self.assertEqual(sum(1 for line in Path(ct.__file__).read_text().splitlines()
                             if line.startswith("USER_AGENT = ")), 1)

    def test_arena_openai_and_local_requests_send_it(self):
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[arena_profile(), test_profiles()[0],
                                                                      test_profiles()[3]])
        fx.runner().run()
        for provider in ("arena", "openai", "local"):
            requests = fx.http[provider].requests
            self.assertEqual(len(requests), 10, provider)
            for request in requests:
                self.assertEqual(request["headers"]["user-agent"], ct.USER_AGENT, provider)
                self.assertEqual(request["headers"]["content-type"], "application/json", provider)
        self.assertEqual(fx.http["arena"].requests[0]["headers"]["authorization"], "Bearer test-arena")

    def test_a_real_opener_does_not_add_the_python_default(self):
        # through a real OpenerDirector, whose request processors add `Python-urllib/3.x` unless one is set
        handler = CaptureHandler(openai_doc(model="gpt-6-luna"))
        opener = urllib.request.build_opener(handler)
        call = ct.arena_transport("gpt-6-luna", {"max_output_tokens": 10}, key="k", timeout_s=1, opener=opener)
        self.assertEqual(call("hello").status, "completed")
        (request,) = handler.requests
        self.assertEqual(request.get_header("User-agent"), ct.USER_AGENT)
        self.assertNotIn("Python-urllib", json.dumps(request.header_items()))

    def test_a_caller_header_cannot_replace_it(self):
        handler = CaptureHandler({"ok": True})
        ct._post_json("https://api.arena.ai/v1/responses", {}, {"User-Agent": "Python-urllib/3.12"}, timeout_s=1,
                      opener=urllib.request.build_opener(handler))
        self.assertEqual(handler.requests[0].get_header("User-agent"), ct.USER_AGENT)


# --------------------------------------------------------------------------- live probe of 2026-11-29: Arena cost

PROBE_DIR = REPO / "tests" / "fixtures" / "model-comparison" / "arena-probe-2026-11-29"
V3_PATH = TOOLS / "comparison" / "manifest-v3.json"
# committed live evidence pins v2 and its sheets: they stay byte-identical (sha256 of the files as committed)
V2_FILE_SHA256 = "7e2b29a58113616f301d470bee0422d26384cc29a6b970db6354a4e32db1b9ca"
V2_MANIFEST_SHA256 = "1195105b3148510d93d4bdfa37eea816aafd6f027b8f0422971cddb71487790e"
V1_FILE_SHA256 = "81a7ed66ac7865ceb54bd96f9df846ed387d516a69407ffc29daa7c4146735ad"
PRICES_ARENA_SHA256 = "0b1fb58fefc320b83f3be4667a6c250e004575cca2ae51a053b2f32d833e644c"
# the Arena dashboard's cache-write rates for the GPT rows (1.25x input), 2026-11-29
ARENA_WRITE_RATES = {"gpt-6-luna": 0.125, "gpt-6.1-sol": 2.50, "gpt-6-astra": 12.50,
                     "deepseek-v4p1-flash-1017": 0.30}


def probe(name="packet-medium"):
    """A real Arena Responses document from the owner-approved probe of 2026-11-29 (router requests). Two opaque
    values are redacted: `safety_identifier` and the reasoning item's `encrypted_content`."""
    return json.loads((PROBE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def probe_as(model, name="packet-medium"):
    doc = probe(name)
    doc["model"] = model
    return doc


def sol_profile():
    return arena_profile("arena-sol-test", "gpt-6.1-sol", {"max_output_tokens": 16000, "reasoning_effort": "medium"})


class ArenaProbeDocument(unittest.TestCase):
    """The real document parses with parse_openai; its cache writes and cost are read beside the counters."""

    def test_the_real_document_shape(self):
        doc = probe()
        self.assertEqual(sorted(doc), sorted(
            "access_programs background billing completed_at created_at error frequency_penalty id image "
            "incomplete_details input_transformations instructions max_output_tokens max_tool_calls metadata model "
            "moderation object output parallel_tool_calls presence_penalty previous_response_id prompt_cache_key "
            "prompt_cache_retention reasoning safety_identifier service_tier status store temperature text "
            "tool_choice tool_usage tools top_logprobs top_p truncation usage user".split()))
        self.assertEqual([item["type"] for item in doc["output"]], ["reasoning", "message"])
        self.assertEqual(doc["reasoning"], {"context": "all_turns", "effort": "medium", "mode": "standard",
                                            "summary": None})
        self.assertEqual(doc["model"], "arena-router")

    def test_cache_writes_and_the_reported_cost_are_read(self):
        result = ct.parse_openai(probe_as("gpt-6.1-sol"), requested="gpt-6.1-sol", requested_effort="medium")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.counters, {"input_tokens": 13140, "cached_input_tokens": 0, "output_tokens": 2507,
                                           "reasoning_output_tokens": 200})
        self.assertEqual(result.usage_extra, {"cache_write_input_tokens": 13137,
                                              "provider_reported_cost_usd": 0.0579185})
        self.assertEqual(json.loads(result.text)["answers"][0]["id"], "U01")
        tiny = ct.parse_openai(probe_as("gpt-6-luna", "tiny-noreasoning"), requested="gpt-6-luna")
        self.assertEqual(tiny.usage_extra, {"cache_write_input_tokens": 0,
                                            "provider_reported_cost_usd": 9.299999999999999e-06})

    def test_a_document_without_them_reads_none_never_zero(self):
        result = ct.parse_openai(openai_doc(model="gpt-6-luna"), requested="gpt-6-luna")
        self.assertEqual(result.usage_extra, {"cache_write_input_tokens": None, "provider_reported_cost_usd": None})

    def test_malformed_cache_writes_are_malformed_usage(self):
        for written in (-1, "13137", 1.5, True, 13141, 2 ** 60):
            doc = probe_as("gpt-6.1-sol")
            doc["usage"]["input_tokens_details"]["cache_write_tokens"] = written
            with self.subTest(written=written), self.assertRaises(ct.TransportFailure) as caught:
                ct.parse_openai(doc, requested="gpt-6.1-sol")
            self.assertEqual(caught.exception.reason, "malformed-usage")
        doc = probe_as("gpt-6.1-sol")
        doc["usage"]["input_tokens_details"]["cached_tokens"] = 10  # 13137 written + 10 read > 13140 input
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.parse_openai(doc, requested="gpt-6.1-sol")
        self.assertEqual(caught.exception.reason, "malformed-usage")

    def test_a_malformed_reported_cost_is_unknown_not_a_number(self):
        for cost in (-0.1, "0.05", True, float("nan"), float("inf"), None, 1e9):
            doc = probe_as("gpt-6.1-sol")
            doc["usage"]["cost"] = cost
            with self.subTest(cost=cost):
                result = ct.parse_openai(doc, requested="gpt-6.1-sol")
                self.assertIsNone(result.usage_extra["provider_reported_cost_usd"])


class ArenaCacheWriteCost(Temp):
    """Cache writes are a counter in the cell, the journal and the report, priced at the row's cache-write rate;
    the reservation takes the input bound at max(input rate, cache-write rate)."""

    def sol_fx(self, profiles=None) -> Fixture:
        fx = arena_fx(self, profiles=profiles or [sol_profile()])
        fx.http["arena"].respond = lambda b: probe_as(b["model"])
        return fx

    def test_the_counter_is_in_the_cell_the_journal_and_priced_at_the_write_rate(self):
        fx = self.sol_fx()
        summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        expected = (3 * 2.0 + 13137 * 2.5 + 2507 * 10.0) / 1e6  # the write-rate row reproduces Arena's cost
        self.assertAlmostEqual(expected, 0.0579185, places=12)
        for cell in fx.cells():
            self.assertEqual(cell["cache_write_input_tokens"], 13137)
            self.assertEqual(cell["provider_reported_cost_usd"], 0.0579185)
            self.assertEqual(cell["spend"]["basis"], "observed")
            self.assertAlmostEqual(cell["spend"]["usd"], expected, places=12)
        ends = [e for e in rn.Journal(fx.private / "mc-test-run" / "journal.jsonl").events if e["event"] == "end"]
        self.assertTrue(all(e["cache_write_input_tokens"] == 13137 for e in ends))

    def test_the_reservation_uses_the_higher_of_input_and_write_rates(self):
        fx = self.sol_fx()
        fx.runner().run()
        starts = [e for e in rn.Journal(fx.private / "mc-test-run" / "journal.jsonl").events if e["event"] == "start"]
        for start in starts:
            reserved = start["reservation"]
            self.assertAlmostEqual(reserved["usd"], (reserved["input_tokens"] * 2.5 + 16000 * 10.0) / 1e6, places=12)
        # a write rate below the input rate never lowers the reservation
        row = {"model": "m", "input_rate_per_mtok": 2.0, "output_rate_per_mtok": 10.0, "cache_write_rate_per_mtok": 1.0}
        self.assertAlmostEqual(rn._reservation_usd(row, 1000, 100), (1000 * 2.0 + 100 * 10.0) / 1e6, places=12)
        no_write = {"model": "m", "input_rate_per_mtok": 2.0, "output_rate_per_mtok": 10.0}
        self.assertAlmostEqual(rn._reservation_usd(no_write, 1000, 100), (1000 * 2.0 + 100 * 10.0) / 1e6, places=12)

    def test_a_row_without_a_write_rate_prices_writes_at_input_and_says_so(self):
        fx = arena_fx(self)  # arena-test: gpt-6-luna at 0.1 / 0.5, no cache-write rate
        fx.http["arena"].respond = lambda b: probe_as(b["model"])
        fx.runner().run()
        cell = fx.cells()[0]
        self.assertAlmostEqual(cell["spend"]["usd"], (13140 * 0.1 + 2507 * 0.5) / 1e6, places=12)
        report = (fx.evidence / "report.md").read_text()
        self.assertIn(cr.WRITE_AT_INPUT_RATE, report)

    def test_a_malformed_write_rate_makes_the_row_unpriced(self):
        fx = self.sol_fx()
        _, row = rn.price_row(fx.manifest, fx.manifest["profiles"][0], fx.root)
        self.assertEqual(row["cache_write_rate_per_mtok"], 2.5)
        for bad in (-1, "2.5", float("nan"), True):
            with self.subTest(rate=bad), mock.patch.object(rn.cp, "read_json", return_value={
                    "revision": "x", "profiles": {"arena-sol-test": {**row, "cache_write_rate_per_mtok": bad}}}):
                self.assertEqual(rn.price_row(fx.manifest, fx.manifest["profiles"][0], fx.root), ("x", None))

    def test_the_report_counts_writes_prices_them_and_reconciles_with_the_reported_cost(self):
        fx = self.sol_fx()
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("`arena-sol-test`: 131370 cache-write input token(s) over 10 of 10 sent call(s)", report)
        self.assertIn(f"${10 * 0.0579185:.4f} USD", report)
        self.assertIn(cr.WRITE_AT_WRITE_RATE, report)
        self.assertIn(f"`arena-sol-test` reconciliation over the 10 call(s) with both figures: harness-computed "
                      f"${10 * 0.0579185:.4f} vs provider-reported ${10 * 0.0579185:.4f} (difference +0.0000 USD)",
                      report)
        self.assertIn("0 call(s) reported cached input", report)

    def test_cache_reads_stay_counted_uncredited_and_flagged(self):
        fx = self.sol_fx()
        doc = probe_as("gpt-6.1-sol")
        doc["usage"]["input_tokens_details"]["cached_tokens"] = 3
        fx.http["arena"].respond = lambda b: doc
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("10 call(s) reported cached input", report)
        self.assertIn("cached input is billed at the full input rate", report)
        cell = fx.cells()[0]
        self.assertAlmostEqual(cell["spend"]["usd"], 0.0579185, places=12)  # the 3 read tokens at the input rate

    def test_a_provider_without_a_reported_cost_says_so(self):
        fx = self.fixture(profiles=[test_profiles()[0]])
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("`gpt-test` reconciliation: the provider reported no cost for these calls", report)
        self.assertTrue(all(c["cache_write_input_tokens"] is None and c["provider_reported_cost_usd"] is None
                            for c in fx.cells()))

    def test_the_committed_live_evidence_still_renders(self):
        for directory in sorted((REPO / "docs" / "evidence" / "model-comparison").iterdir()):
            with self.subTest(run=directory.name):
                report = cr.build_report(directory)
                self.assertIn("## Dollars", report)


class ManifestV3(Temp):
    """v3 is v2 with the Arena profiles priced from prices-arena-2.json (cache-write rates); v1, v2 and their
    sheets are byte-identical."""

    def test_v1_v2_and_their_sheets_are_byte_identical(self):
        def sha(path):
            return hashlib.sha256((REPO / path).read_bytes()).hexdigest()
        self.assertEqual(sha("tools/comparison/manifest-v2.json"), V2_FILE_SHA256)
        self.assertEqual(sha("tools/comparison/manifest-v1.json"), V1_FILE_SHA256)
        self.assertEqual(sha("tools/comparison/prices-arena.json"), PRICES_ARENA_SHA256)
        v2, _ = cm.load_manifest(V2_PATH)
        self.assertEqual(v2["manifest_sha256"], V2_MANIFEST_SHA256)
        for path, ref in v2["price_sheets"].items():
            self.assertEqual(cp.lf_sha256((REPO / path).read_bytes()), ref["sha256"], path)

    def test_v3_is_frozen_and_valid(self):
        v3, checked = cm.load_manifest(V3_PATH)
        self.assertEqual((v3["manifest_id"], v3["status"]), ("holdshort-model-comparison-v3", "frozen"))
        self.assertEqual(len(checked["schedule"]), 80)
        self.assertEqual(cm.main(["check", "--manifest", str(V3_PATH)]), 0)

    def test_v3_differs_from_v2_only_in_the_arena_sheet_and_what_follows_from_it(self):
        v2 = json.loads(V2_PATH.read_text(encoding="utf-8"))
        v3 = json.loads(V3_PATH.read_text(encoding="utf-8"))
        same = ("schema_version", "issues", "task_set", "answer_key", "policy_sources", "order_conditions", "repeats",
                "schedule_seed", "schedule_sha256", "protocol", "harness")
        for name in same:
            self.assertEqual(v3[name], v2[name], name)
        # max_usd is the smallest whole dollar over the higher worst case (the notes say why), and
        # max_output_tokens covers the schedule's 80 x 16000 (the F12 refreeze; v2 is exempt and unchanged)
        changed = ("max_usd", "max_output_tokens")
        self.assertEqual({k: v for k, v in v3["run_limits"].items() if k not in changed},
                         {k: v for k, v in v2["run_limits"].items() if k not in changed})
        self.assertEqual((v2["run_limits"]["max_output_tokens"], v3["run_limits"]["max_output_tokens"]),
                         (1_000_000, 1_280_000))
        old_sheets = dict(v2["price_sheets"])
        del old_sheets["tools/comparison/prices-arena.json"]
        new_sheets = dict(v3["price_sheets"])
        self.assertEqual(new_sheets.pop("tools/comparison/prices-arena-2.json")["revision"],
                         "arena-dashboard-2026-11-29b")
        self.assertEqual(new_sheets, old_sheets)
        for old, new in zip(v2["profiles"], v3["profiles"]):
            if old["provider"] == "arena":
                self.assertEqual(new["price"], {"sheet": "tools/comparison/prices-arena-2.json", "row": old["price"]["row"]})
                self.assertEqual({k: v for k, v in new.items() if k != "price"},
                                 {k: v for k, v in old.items() if k != "price"})
            else:
                self.assertEqual(new, old)

    def test_the_new_sheet_adds_the_write_rates(self):
        sheet = json.loads((REPO / "tools/comparison/prices-arena-2.json").read_text(encoding="utf-8"))
        old = json.loads((REPO / "tools/comparison/prices-arena.json").read_text(encoding="utf-8"))
        self.assertEqual(sheet["revision"], "arena-dashboard-2026-11-29b")
        self.assertEqual(sorted(sheet["profiles"]), sorted(old["profiles"]))
        for row_id, row in sheet["profiles"].items():
            base = old["profiles"][row_id]
            for name in ("model", "input_rate_per_mtok", "output_rate_per_mtok"):
                self.assertEqual(row[name], base[name], (row_id, name))
            self.assertEqual(row["cache_write_rate_per_mtok"], ARENA_WRITE_RATES[row["model"]], row_id)
        deepseek = sheet["profiles"]["deepseek-v4p1-flash-1017"]
        self.assertEqual(deepseek["cache_write_rate_per_mtok"], deepseek["input_rate_per_mtok"])
        self.assertIn("no cache-write price", deepseek["cache_write_note"])

    def worst_case(self):
        runner = rn.Runner(manifest_path=V3_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="r" * 80)  # the longest run id
        totals = {}
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            prompt = cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell))
            _, row = rn.price_row(runner.manifest, profile, REPO)
            usd = rn._reservation_usd(row, len(prompt.encode("utf-8")), profile["settings"]["max_output_tokens"])
            totals[profile["provider"]] = totals.get(profile["provider"], 0.0) + usd
        return runner.manifest, totals

    def test_v3_worst_case_fits_the_budgets_and_the_notes_state_it(self):
        manifest, totals = self.worst_case()
        notes = " ".join(manifest["notes"])
        for provider, usd in totals.items():
            self.assertLessEqual(usd, BUDGETS.get(provider, manifest["run_limits"]["max_usd"]), provider)
            self.assertIn(f"${math.ceil(usd * 100) / 100:.2f}", notes, provider)
        total = sum(totals.values())
        self.assertIn(f"${math.ceil(total * 100) / 100:.2f}", notes)
        self.assertEqual(manifest["run_limits"]["max_usd"], math.floor(total) + 1)

    def test_the_regression_gate_checks_v3(self):
        import run_regression
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                       "tools/comparison/manifest-v3.json"], [cmd for _, cmd in run_regression.CHECKS])


# --------------------------------------------------------------------------- router black-box exhibit

ROUTER_PATH = TOOLS / "comparison" / "manifest-router-1.json"
ROUTER_PRICE = {"basis": "provider-reported", "verifiable": False, "per_call_ceiling_usd": 0.25}


def router_profile(**overrides):
    profile = {"profile_id": "arena-router", "provider": "arena", "model": "coding-router-preview", "kind": "router",
               "expected_observed_model": "arena-router", "identity_status": "requested-alias",
               "adapter_profile": None, "settings": {"max_output_tokens": 16000, "reasoning_effort": "medium"},
               "price": dict(ROUTER_PRICE), "local": None, "notes": []}
    profile.update(overrides)
    return profile


def as_exhibit(doc):
    doc["exhibit"] = "router-black-box"


class HeaderResponse(Response):
    def __init__(self, body: bytes, headers: dict):
        super().__init__(body)
        self.headers = headers


class HeaderHTTP(FakeHTTP):
    """FakeHTTP whose responses also carry headers (Arena's trace id)."""

    def __init__(self, respond, headers):
        super().__init__(respond)
        self.headers = headers

    def open(self, request, timeout):
        body = json.loads(request.data)
        self.requests.append({"url": request.full_url, "headers": {k.lower(): v for k, v in request.header_items()},
                              "body": body, "timeout": timeout})
        item = self.respond(body)
        if isinstance(item, Exception):
            raise item
        return HeaderResponse(json.dumps(item).encode("utf-8"), self.headers)


class RouterManifest(Temp):
    """guard_router stays the default refusal; only a kind: router profile in a router exhibit is exempt."""

    def build(self, profiles, edit=as_exhibit):
        return Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=profiles, edit=edit)

    def test_the_shipped_exhibit_is_frozen_and_reuses_v2s_plan(self):
        router, checked = cm.load_manifest(ROUTER_PATH)
        v2, _ = cm.load_manifest(V2_PATH)
        self.assertEqual((router["manifest_id"], router["status"], router["exhibit"]),
                         ("holdshort-router-exhibit-1", "frozen", "router-black-box"))
        for name in ("task_set", "answer_key", "policy_sources", "order_conditions", "repeats", "schedule_seed",
                     "protocol"):
            self.assertEqual(router[name], v2[name], name)
        self.assertEqual(len(checked["schedule"]), 10)
        (profile,) = router["profiles"]
        self.assertEqual({k: profile[k] for k in ("profile_id", "provider", "model", "kind", "expected_observed_model",
                                                  "settings", "price")},
                         {"profile_id": "arena-router", "provider": "arena", "model": "coding-router-preview",
                          "kind": "router", "expected_observed_model": "arena-router",
                          "settings": {"max_output_tokens": 16000, "reasoning_effort": "medium"},
                          "price": ROUTER_PRICE})
        self.assertEqual(router["price_sheets"], {})
        self.assertEqual((router["run_limits"]["max_usd"], router["run_limits"]["max_calls"]), (5, 11))
        self.assertEqual(cm.main(["check", "--manifest", str(ROUTER_PATH)]), 0)

    def test_v2_and_v3_are_untouched_and_hold_no_router(self):
        self.assertEqual(hashlib.sha256(V2_PATH.read_bytes()).hexdigest(), V2_FILE_SHA256)
        for path in (V2_PATH, V3_PATH):
            doc, _ = cm.load_manifest(path)
            self.assertNotIn("exhibit", doc)
            self.assertFalse(any(cm.is_router(p) for p in doc["profiles"]), path.name)

    def test_the_default_refusal_stands_without_a_router_exhibit(self):
        with self.assertRaisesRegex(cm.ManifestError, "router exhibit"):
            self.build([router_profile()], edit=None)  # no exhibit declared
        with self.assertRaisesRegex(cm.ManifestError, "router model"):
            self.build([arena_profile(model="coding-router-preview")], edit=as_exhibit)  # kind model: refused
        with self.assertRaisesRegex(cm.ManifestError, "router model"):
            self.build([arena_profile(model="coding-router-preview")], edit=None)
        with self.assertRaisesRegex(cm.ManifestError, "only router profiles"):
            self.build([router_profile(), arena_profile()])  # a model profile beside the router
        with self.assertRaisesRegex(cm.ManifestError, "exhibit must be"):
            self.build([router_profile()], edit=lambda d: d.update(exhibit="model-comparison"))

    def test_a_router_profile_is_narrow(self):
        cases = {
            "runs through arena": router_profile(provider="openai"),
            "requests a router model id": router_profile(model="gpt-6.1-sol"),
            "must be a router id": router_profile(expected_observed_model="gpt-6.1-sol"),
            "no price-sheet row": router_profile(price={"sheet": "tools/comparison/prices-arena.json",
                                                        "row": "arena-test"}),
            "positive ceiling": router_profile(price={**ROUTER_PRICE, "per_call_ceiling_usd": 0}),
            "verifiable: false": router_profile(price={**ROUTER_PRICE, "verifiable": True}),
            "kind must be one of": router_profile(kind="black-box"),
        }
        for message, profile in cases.items():
            with self.subTest(message), self.assertRaisesRegex(cm.ManifestError, message):
                self.build([profile])
        model = arena_profile()
        model["expected_observed_model"] = "arena-router"
        with self.assertRaisesRegex(cm.ManifestError, "profile fields must be exactly"):
            self.build([model], edit=None)  # a model profile carries no expected_observed_model

    def test_the_arena_model_transport_still_refuses_router_ids(self):
        for model in ("coding-router-preview", "arena-router"):
            with self.assertRaisesRegex(ct.TransportFailure, "router"):
                ct.arena_transport(model, {"max_output_tokens": 10}, key="k", timeout_s=1, opener=NoNetwork())
        with self.assertRaisesRegex(ct.TransportFailure, "router ids"):
            ct.arena_router_transport("gpt-6.1-sol", "arena-router", {"max_output_tokens": 10}, key="k",
                                      timeout_s=1, opener=NoNetwork())
        with self.assertRaisesRegex(ct.TransportFailure, "router ids"):
            ct.arena_router_transport("coding-router-preview", "gpt-6.1-sol", {"max_output_tokens": 10}, key="k",
                                      timeout_s=1, opener=NoNetwork())

    def test_the_regression_gate_checks_the_exhibit(self):
        import run_regression
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                       "tools/comparison/manifest-router-1.json"], [cmd for _, cmd in run_regression.CHECKS])


class RouterRun(Temp):
    """Identity, price and stops for a router exhibit, with the real probe document as the answer."""

    def router_fx(self, respond=None, headers=None) -> Fixture:
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit)
        fx.http["arena"] = HeaderHTTP(respond or (lambda b: probe()), headers or {})
        return fx

    def test_a_router_answer_is_scored_and_settled_to_the_reported_cost(self):
        fx = self.router_fx(headers={"x-arena-trace-id": "trace-0001"})
        summary = fx.runner().run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        for request in fx.http["arena"].requests:
            self.assertEqual(request["body"]["model"], "coding-router-preview")
            self.assertEqual(set(request["body"]), {"model", "input", "max_output_tokens", "store", "reasoning"})
            self.assertEqual(request["url"], "https://api.arena.ai/v1/responses")
        for cell in fx.cells():
            self.assertEqual((cell["identity_check"], cell["observed_model"], cell["identity_source"]),
                             ("exact", "arena-router", "gateway"))
            self.assertIsNotNone(cell["score"])
            self.assertEqual(cell["spend"], {"input_tokens": 13140, "output_tokens": 2507, "usd": 0.0579185,
                                             "basis": "provider-reported"})
            self.assertEqual(cell["response_fingerprint"], {
                "response_id": "resp_0726065918cf4464016b0c69a719fc87d1a30737f4ddad0848", "service_tier": "default",
                "trace_id": "trace-0001"})
        journal = rn.Journal(fx.private / "mc-test-run" / "journal.jsonl").events
        self.assertTrue(all(e["reservation"]["usd"] == 0.25 for e in journal if e["event"] == "start"))
        ledger = [json.loads(line) for line in
                  next((fx.private / rn.LEDGER_DIR).glob("arena-*.jsonl")).read_text().splitlines()]
        self.assertEqual({e["usd"] for e in ledger if e["event"] == "reserve"}, {0.25})
        self.assertEqual({e["usd"] for e in ledger if e["event"] == "settle"}, {0.0579185})
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertEqual(run["exhibit"], "router-black-box")
        self.assertEqual(run["prices"]["arena-router"], {"price_revision": None, "sheet": None, "row": None,
                                                         **ROUTER_PRICE})
        self.assertEqual(run["profiles"][0]["kind"], "router")

    def test_a_real_model_id_is_an_identity_mismatch_that_stops_the_router(self):
        for observed in ("gpt-6.1-sol", "arena-router-2026-11-29", "coding-router-preview", None):
            with self.subTest(observed=observed):
                fx = self.router_fx(lambda b, observed=observed: {**probe(), "model": observed})
                fx.runner().run()
                cells = fx.cells()
                self.assertEqual(len(fx.http["arena"].requests), 1)
                first = cells[0]
                self.assertEqual((first["status"], first["reason_code"], first["identity_check"], first["score"]),
                                 ("completed", "identity-mismatch", "mismatch", None))
                self.assertEqual(first["spend"]["basis"], "provider-reported")
                self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)

    def test_arena_router_never_satisfies_a_model_profile(self):
        fx = arena_fx(self, profiles=[sol_profile()])
        fx.http["arena"].respond = lambda b: probe()  # the router's real answer, model arena-router
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual((cells[0]["reason_code"], cells[0]["identity_check"], cells[0]["score"]),
                         ("identity-mismatch", "mismatch", None))
        self.assertEqual(len(fx.http["arena"].requests), 1)
        self.assertEqual(ct.router_identity_check("arena-router", "gpt-6.1-sol"), "mismatch")
        self.assertEqual(ct.identity_check("gpt-6.1-sol", "arena-router"), "mismatch")

    def test_a_missing_or_malformed_reported_cost_stops_the_router(self):
        for cost in ("absent", None, -1, "0.05", float("nan")):
            def respond(b, cost=cost):
                doc = probe()
                if cost == "absent":
                    del doc["usage"]["cost"]
                else:
                    doc["usage"]["cost"] = cost
                return doc
            with self.subTest(cost=cost):
                fx = self.router_fx(respond)
                fx.runner().run()
                cells = fx.cells()
                self.assertEqual(len(fx.http["arena"].requests), 1)
                self.assertEqual((cells[0]["status"], cells[0]["reason_code"], cells[0]["score"]),
                                 ("completed", "provider-cost-unknown", None))
                self.assertEqual((cells[0]["spend"]["usd"], cells[0]["spend"]["basis"]),
                                 (0.25, "reservation-kept-usage-unknown"))
                self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)
                self.assertTrue(all("provider-cost-unknown" in c["reason"] for c in cells[1:]))

    def test_the_ceiling_is_the_reservation_against_the_run_limit(self):
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit,
                     limits={"max_usd": 1})
        fx.http["arena"] = HeaderHTTP(lambda b: probe(), {})
        fx.runner().run()
        # each call reserves the 0.25 ceiling and settles to the reported 0.0579185, so all 10 fit under $1;
        # had the ceiling stayed charged, the fifth call would have been stopped
        self.assertEqual(len(fx.http["arena"].requests), 10)
        fx2 = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit,
                      limits={"max_usd": 0.2})
        fx2.http["arena"] = HeaderHTTP(lambda b: probe(), {})
        fx2.runner().run()
        self.assertEqual(fx2.http["arena"].requests, [])
        self.assertTrue(all(c["reason_code"] == "limit-max_usd" for c in fx2.cells()))

    def test_preflight_needs_no_price_row(self):
        fx = self.router_fx()
        (row,) = fx.runner().preflight()
        self.assertEqual(row["live_blockers"], [])

    def test_fingerprints_never_export_response_text(self):
        fx = self.router_fx(lambda b: {**probe(), "id": CANARY + " text", "service_tier": ["x"]},
                            headers={"x-arena-trace-id": "has space " + CANARY})
        fx.runner().run()
        exported = "".join(p.read_text() for p in fx.evidence.iterdir())
        self.assertNotIn(CANARY, exported)
        self.assertEqual(fx.cells()[0]["response_fingerprint"], {
            "response_id": "<unrecognized>", "service_tier": "<unrecognized>", "trace_id": "<unrecognized>"})

    def test_the_shipped_exhibit_dry_runs(self):
        runner = rn.Runner(manifest_path=ROUTER_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="mc-router-dry")
        rows = runner.preflight()
        self.assertIn("ARENA_API_KEY is not set in the environment", rows[0]["live_blockers"])
        self.assertFalse(any("unpriced" in b for b in rows[0]["live_blockers"]))
        summary = runner.run()
        self.assertEqual(summary["status_counts"]["completed"], 10)
        self.assertIn("## Black-box router (not a model)", (self.tmp / "e" / "report.md").read_text())


class RouterReport(Temp):
    """The exhibit is reported in its own section, never in model tables or paired differences."""

    def report(self, respond=None):
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit)
        fx.http["arena"] = HeaderHTTP(respond or (lambda b: probe()), {"x-arena-trace-id": "trace-0001"})
        fx.runner().run()
        return fx, (fx.evidence / "report.md").read_text()

    def test_the_section_and_what_it_states(self):
        fx, report = self.report()
        section = report.split("## Black-box router (not a model)", 1)[1]
        for needle in ("not a model", "Run date: 2026-11-28", "preview",
                       "already exposed to Arena by the 2026-11-29 format probe", "30-minute",
                       "provider-reported", "unverifiable", "$0.25", "trace-0001",
                       "resp_0726065918cf4464016b0c69a719fc87d1a30737f4ddad0848", "`default`",
                       "1-2 weeks"):
            self.assertIn(needle, section, needle)
        self.assertIn(f"${10 * 0.0579185:.4f}", section)

    def test_it_is_excluded_from_model_tables_and_paired_differences(self):
        _, report = self.report()
        models = report.split("## Per-profile results", 1)[1].split("## Black-box router (not a model)", 1)[0]
        self.assertNotIn("arena-router", models)
        self.assertEqual(report.count("### `arena-router`"), 1)  # once, in the router section only
        paired = report.split("## Paired per-case differences", 1)[1].split("##", 1)[0]
        self.assertNotIn("arena-router", paired)
        dollars = report.split("## Dollars", 1)[1]
        self.assertNotIn("`arena-router`: dollar cost", dollars)

    def test_per_cell_dispersion_and_the_order_split_are_shown(self):
        _, report = self.report()
        section = report.split("## Black-box router (not a model)", 1)[1]
        self.assertIn("### Per-cell results", section)
        self.assertEqual(sum(1 for line in section.splitlines() if line.startswith("| ") and "`resp_" in line), 10)
        self.assertIn("### Dispersion across cells", section)
        self.assertIn("### Order-condition split", section)
        for order in ("canonical", "shuffled"):
            self.assertIn(f"| `{order}` | 5 of 5 |", section)

    def test_a_mixed_run_json_keeps_models_and_routers_apart(self):
        # a report over evidence that holds a router beside a model (never produced by a valid manifest) still
        # keeps the router out of the model tables and the paired differences
        fx = arena_fx(self, profiles=[sol_profile(), arena_profile()])
        fx.runner().run()
        run = json.loads((fx.evidence / "run.json").read_text())
        run["profiles"][1].update(kind="router", expected_observed_model="arena-router")
        (fx.evidence / "run.json").write_text(json.dumps(run))
        report = cr.build_report(fx.evidence)
        paired = report.split("## Paired per-case differences", 1)[1].split("##", 1)[0]
        self.assertNotIn("arena-test", paired)
        self.assertIn("## Black-box router (not a model)", report)

    def test_the_runbook_section(self):
        text = (REPO / "docs" / "MODEL_COMPARISON_RUNBOOK.md").read_text(encoding="utf-8")
        section = text.split("## Router black-box exhibit", 1)[1].split("\n## ", 1)[0]
        for needle in ('ARENA_API_KEY="$Arena_AI_API"', "manifest-router-1.json", "router-only", "1-2 weeks",
                       "--smoke"):
            self.assertIn(needle, section)


# --------------------------------------------------------------------------- Fable review of the router exhibit

class RouterCostReview(Temp):
    """S2-1, S2-2, S3-1 and the S4s of the Fable review of build/arena-router: every sent router cell without a
    valid reported cost, or with one over the per-call ceiling, stops the profile, and what was spent is kept."""

    def router_fx(self, respond, **kwargs) -> Fixture:
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit, **kwargs)
        fx.http["arena"] = HeaderHTTP(respond, {})
        return fx

    @staticmethod
    def with_usage(**changes):
        def respond(body):
            doc = probe()
            doc["usage"].update(changes)
            return doc
        return respond

    def ledger(self, fx):
        return [json.loads(line) for line in
                next((fx.private / rn.LEDGER_DIR).glob("arena-*.jsonl")).read_text().splitlines()]

    def test_s2_1_a_cost_over_the_ceiling_stops_the_profile_and_is_kept_as_spend(self):
        fx = self.router_fx(self.with_usage(cost=0.9), limits={"max_usd": 5})
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual(len(fx.http["arena"].requests), 1)
        first = cells[0]
        self.assertEqual((first["status"], first["reason_code"], first["score"], first["provider_cost_check"]),
                         ("completed", "provider-cost-over-ceiling", None, "over-ceiling"))
        self.assertEqual((first["spend"]["usd"], first["spend"]["basis"]), (0.9, "provider-reported"))
        self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)
        self.assertTrue(all("over its per-call ceiling" in c["reason"] for c in cells[1:]))
        self.assertEqual([e["usd"] for e in self.ledger(fx) if e["event"] == "settle"], [0.9])
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("1 call(s) reported a cost over the $0.25 per-call ceiling", report)
        self.assertIn("$0.9000", report)

    def test_s2_2_an_overflowing_cost_is_unknown_on_every_responses_path(self):
        self.assertIsNone(ct.reported_cost(10 ** 400))
        self.assertIsNone(ct.reported_cost(-(10 ** 400)))
        doc = probe_as("gpt-6.1-sol")
        doc["usage"]["cost"] = 10 ** 400
        self.assertIsNone(ct.parse_openai(doc, requested="gpt-6.1-sol").usage_extra["provider_reported_cost_usd"])
        for profile, provider in ((sol_profile(), "arena"), (test_profiles()[0], "openai")):
            with self.subTest(provider=provider):
                fx = arena_fx(self, profiles=[profile])

                def respond(body):
                    model_doc = probe_as(body["model"])
                    model_doc["usage"]["cost"] = 10 ** 400
                    return model_doc
                fx.http[provider].respond = respond
                fx.runner().run()
                cells = fx.cells()
                self.assertTrue(all(c["status"] == "completed" and c["score"] and c["raw_sha256"] for c in cells))
                self.assertTrue(all(c["provider_reported_cost_usd"] is None for c in cells))
        fx = self.router_fx(self.with_usage(cost=10 ** 400))
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual((cells[0]["reason_code"], len(fx.http["arena"].requests)), ("provider-cost-unknown", 1))
        self.assertIsNotNone(cells[0]["raw_sha256"])

    def test_s3_1_a_truncated_or_answerless_router_cell_without_a_cost_stops_the_profile(self):
        def truncated(body):
            doc = probe()
            doc.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
            del doc["usage"]["cost"]
            return doc

        def answerless(body):
            doc = probe()
            doc["output"] = doc["output"][:1]  # the reasoning item only
            del doc["usage"]["cost"]
            return doc
        for name, respond, status, reason in (("truncated", truncated, "truncated", "truncated"),
                                              ("no answer", answerless, "failed", "no-answer"),
                                              ("http 500", lambda b: http_error(500), "failed", "http-error")):
            with self.subTest(case=name):
                fx = self.router_fx(respond)
                fx.runner().run()
                cells = fx.cells()
                self.assertEqual(len(fx.http["arena"].requests), 1)
                self.assertEqual((cells[0]["status"], cells[0]["reason_code"], cells[0]["provider_cost_check"]),
                                 (status, reason, "unknown"))
                self.assertEqual((cells[0]["spend"]["usd"], cells[0]["spend"]["basis"]),
                                 (0.25, "reservation-kept-usage-unknown"))
                self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)

    def test_s3_1_a_truncated_router_cell_with_a_cost_does_not_stop(self):
        def truncated(body):
            doc = probe()
            doc.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
            return doc
        fx = self.router_fx(truncated)
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 10)
        self.assertTrue(all(c["provider_cost_check"] == "ok" and c["spend"]["usd"] == 0.0579185
                            for c in fx.cells()))

    def test_s4_a_zero_cost_with_nonzero_tokens_is_unknown(self):
        fx = self.router_fx(self.with_usage(cost=0))
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual((cells[0]["reason_code"], cells[0]["provider_cost_check"]),
                         ("provider-cost-unknown", "unknown"))
        self.assertEqual(len(fx.http["arena"].requests), 1)

    def test_s4_a_cost_without_token_counters_counts_the_reserved_token_bounds(self):
        def respond(body):
            doc = probe()
            for name in ("input_tokens", "output_tokens", "total_tokens"):
                del doc["usage"][name]
            return doc
        fx = self.router_fx(respond)
        fx.runner().run()
        starts = {e["cell_id"]: e for e in rn.Journal(fx.private / "mc-test-run" / "journal.jsonl").events
                  if e["event"] == "start"}
        for cell in fx.cells():
            reserved = starts[cell["cell_id"]]["reservation"]
            self.assertEqual(cell["spend"], {"input_tokens": reserved["input_tokens"],
                                             "output_tokens": reserved["output_tokens"], "usd": 0.0579185,
                                             "basis": "provider-reported"})
        # the run limit sees those bounds: a max_input_tokens that fits one reserved prompt stops the second call
        one = starts[fx.cells()[0]["cell_id"]]["reservation"]["input_tokens"]
        fx2 = self.router_fx(respond, limits={"max_input_tokens": one + 100})
        fx2.runner().run()
        self.assertEqual(len(fx2.http["arena"].requests), 1)
        self.assertEqual(fx2.cells()[1]["reason_code"], "limit-max_input_tokens")

    def test_s4_the_runbook_runs_the_gpt_arm_on_v3(self):
        text = (REPO / "docs" / "MODEL_COMPARISON_RUNBOOK.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        for command in ("run --live --smoke --manifest", "run --live --manifest"):
            found = [line for line in lines if command in line]
            self.assertTrue(found, command)
            self.assertTrue(all("manifest-v3.json" in line for line in found), found)
        # the key-mapping example (ARENA_API_KEY="$Arena_AI_API" ... preflight) names v3 too
        mapped = [lines[i + 1] for i, line in enumerate(lines)
                  if 'ARENA_API_KEY="$Arena_AI_API" ANTHROPIC_API_KEY' in line]
        self.assertTrue(mapped)
        self.assertTrue(all("manifest-v3.json" in line for line in mapped), mapped)


# --------------------------------------------------------------------------- Codex review of #138

class RouterCostCodexReview(Temp):
    """P2s of the Codex review of #138 (head b86dc46): an interrupted router cell stays a cost-unknown stop across
    a resume, and a valid usage.cost survives malformed token counters."""

    def router_fx(self, respond=None) -> Fixture:
        fx = Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[router_profile()], edit=as_exhibit)
        fx.http["arena"] = HeaderHTTP(respond or (lambda b: probe()), {})
        return fx

    def crash_then_resume(self, fx, exc, strip_check=False):
        state = {"sent": 0}

        def factory(profile):
            def call(prompt):
                state["sent"] += 1
                if state["sent"] == 1:
                    raise exc
                return ct.parse_openai(probe(), requested=profile["model"], expected_observed="arena-router")
            return call
        with self.assertRaises(type(exc)):
            fx.runner(transport_factory=factory).run()
        journal = fx.private / "mc-test-run" / "journal.jsonl"
        if strip_check:  # an interrupted end journaled without the check (as before this fix)
            events = [json.loads(line) for line in journal.read_text().splitlines()]
            for event in events:
                event.pop("provider_cost_check", None)
            journal.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in events))
        fx.runner(transport_factory=factory).run()
        return state["sent"], fx.cells()

    def test_an_interrupted_router_cell_stops_the_profile_across_a_resume(self):
        for name, exc, strip in (("keyboard interrupt", KeyboardInterrupt(), False),
                                 ("process death", SystemExit("simulated"), False),
                                 ("journal without the check", KeyboardInterrupt(), True)):
            with self.subTest(case=name):
                fx = self.router_fx()
                sent, cells = self.crash_then_resume(fx, exc, strip)
                self.assertEqual(sent, 1)
                self.assertEqual((cells[0]["status"], cells[0]["spend"]["usd"]), ("interrupted", 0.25))
                if not strip:
                    self.assertEqual(cells[0]["provider_cost_check"], "unknown")
                self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)
                self.assertTrue(all("provider-cost-unknown" in c["reason"] for c in cells[1:]))

    def test_an_interrupted_model_cell_still_does_not_stop_its_profile(self):
        fx = arena_fx(self, profiles=[sol_profile()])
        state = {"sent": 0}

        def factory(profile):
            def call(prompt):
                state["sent"] += 1
                if state["sent"] == 1:
                    raise KeyboardInterrupt()
                return ct.parse_openai(probe_as("gpt-6.1-sol"), requested="gpt-6.1-sol")
            return call
        with self.assertRaises(KeyboardInterrupt):
            fx.runner(transport_factory=factory).run()
        fx.runner(transport_factory=factory).run()
        self.assertEqual(state["sent"], 10)

    @staticmethod
    def malformed(cost):
        def respond(body):
            doc = probe()
            doc["usage"].update(cost=cost, total_tokens=1)  # inconsistent with input + output
            return doc
        return respond

    def test_a_valid_cost_survives_malformed_counters(self):
        doc = self.malformed(0.9)(None)
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.parse_openai(doc, requested="coding-router-preview", expected_observed="arena-router")
        self.assertEqual(caught.exception.reason, "malformed-usage")
        self.assertEqual(caught.exception.usage_extra["provider_reported_cost_usd"], 0.9)

    def test_an_over_ceiling_cost_with_malformed_counters_is_settled_and_stops(self):
        fx = self.router_fx(self.malformed(0.9))
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual(len(fx.http["arena"].requests), 1)
        first = cells[0]
        self.assertEqual((first["status"], first["reason_code"], first["provider_cost_check"],
                          first["provider_reported_cost_usd"]), ("failed", "malformed-usage", "over-ceiling", 0.9))
        self.assertEqual((first["spend"]["usd"], first["spend"]["basis"]), (0.9, "provider-reported"))
        ledger = [json.loads(line) for line in
                  next((fx.private / rn.LEDGER_DIR).glob("arena-*.jsonl")).read_text().splitlines()]
        self.assertEqual([e["usd"] for e in ledger if e["event"] == "settle"], [0.9])
        self.assertEqual([c["reason_code"] for c in cells[1:]], ["profile-stopped"] * 9)

    def test_a_within_ceiling_cost_with_malformed_counters_is_settled_to_it(self):
        fx = self.router_fx(self.malformed(0.05))
        fx.runner().run()
        self.assertEqual(len(fx.http["arena"].requests), 10)
        self.assertTrue(all((c["reason_code"], c["provider_cost_check"], c["spend"]["usd"]) ==
                            ("malformed-usage", "ok", 0.05) for c in fx.cells()))


# --------------------------------------------------------------------------- guard removal

# --------------------------------------------------------------------------- external review (2026-11-29)

def output_worst_case(doc: dict) -> int:
    """The output tokens the whole schedule may reserve: each scheduled cell's profile ceiling."""
    ceilings = {p["profile_id"]: p["settings"]["max_output_tokens"] for p in doc["profiles"]}
    return sum(ceilings[c["profile_id"]] for c in cm.derive_schedule(doc))


HELDOUT_PATH = TOOLS / "comparison" / "manifest-heldout-v1.json"


class OutputLimitCover(Temp):
    """F12: run_limits.max_output_tokens covers every scheduled cell's output ceiling, for new freezes."""

    def test_a_new_freeze_refuses_an_output_limit_below_the_schedule(self):
        def edit(doc):
            doc["run_limits"]["max_output_tokens"] = output_worst_case(doc) - 1
        with self.assertRaisesRegex(cm.ManifestError, "max_output_tokens"):
            self.fixture(edit=edit)

        def exact(doc):
            doc["run_limits"]["max_output_tokens"] = output_worst_case(doc)
        self.fixture(edit=exact)  # the exact worst case fits

    def test_a_manifest_frozen_after_the_rule_with_a_short_limit_refuses_at_check(self):
        fx = self.fixture()
        doc = json.loads(fx.manifest_path.read_text())
        doc["run_limits"]["max_output_tokens"] = output_worst_case(doc) - 1
        doc["frozen_at"] = "2026-12-01T00:00:00+00:00"
        doc["manifest_sha256"] = cm.manifest_digest(doc)
        with self.assertRaisesRegex(cm.ManifestError, "max_output_tokens"):
            cm.validate_manifest(doc, fx.root)
        for backdated in ("2026-11-28T00:00:00+00:00", "2026-01-01T00:00:00+00:00"):
            with self.subTest(frozen_at=backdated):  # a backdated copy is not exempt: only the named digests are
                doc["frozen_at"] = backdated
                doc["manifest_sha256"] = cm.manifest_digest(doc)
                with self.assertRaisesRegex(cm.ManifestError, "max_output_tokens"):
                    cm.validate_manifest(doc, fx.root)

    def test_the_exemption_names_v1_v2_and_router_1_by_digest(self):
        shipped = {json.loads(path.read_text())["manifest_sha256"] for path in (cm.MANIFEST_PATH, V2_PATH, ROUTER_PATH)}
        self.assertEqual(set(cm.OUTPUT_LIMIT_EXEMPT), shipped)
        v2 = json.loads(V2_PATH.read_text())
        v2["notes"] = v2["notes"] + ["a hand-edited copy"]
        v2["manifest_sha256"] = cm.manifest_digest(v2)
        with self.assertRaisesRegex(cm.ManifestError, "max_output_tokens"):
            cm.validate_manifest(v2)

    def test_the_older_manifests_still_check_unchanged(self):
        for path in (cm.MANIFEST_PATH, V2_PATH, ROUTER_PATH):
            with self.subTest(path=path.name), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cm.main(["check", "--manifest", str(path)]), 0)
        v2 = json.loads(V2_PATH.read_text())  # exempt: frozen before the rule, with 80 x 16000 over 1,000,000
        self.assertLess(v2["run_limits"]["max_output_tokens"], output_worst_case(v2))

    def test_v3_and_heldout_cover_their_schedules(self):
        for path in (V3_PATH, HELDOUT_PATH):
            with self.subTest(path=path.name):
                doc = json.loads(path.read_text())
                self.assertGreaterEqual(doc["run_limits"]["max_output_tokens"], output_worst_case(doc))
                self.assertNotIn(doc["manifest_sha256"], cm.OUTPUT_LIMIT_EXEMPT)
        self.assertEqual(output_worst_case(json.loads(V3_PATH.read_text())), 1_280_000)
        self.assertEqual(output_worst_case(json.loads(HELDOUT_PATH.read_text())), 1_120_000)

    def test_the_refreezes_are_recorded_in_the_notes(self):
        for path, old in ((V3_PATH, "a4467f0a8c5b45a31e359e4115ac8269b754d79bef10aca1dc29e385fe89f21f"),
                          (HELDOUT_PATH, "d669a079fbf40526bd4f5d34f5d2e15f8f2ed7401e6f107f32d5ab9dc0f40b51")):
            with self.subTest(path=path.name):
                doc = json.loads(path.read_text())
                notes = " ".join(doc["notes"])
                self.assertIn(old, notes)
                self.assertIn("max_output_tokens", notes)
        heldout = " ".join(json.loads(HELDOUT_PATH.read_text())["notes"])
        self.assertIn(json.loads(V3_PATH.read_text())["manifest_sha256"], heldout)  # names v3's current digest


@unittest.skipUnless(os.environ.get(cm.PRIVATE_TASKS_ENV), "needs the private held-out files")
class HeldoutWorstCase(unittest.TestCase):
    """F11: the held-out worst case in the notes is the runner's reservation, rounded up to the cent."""

    def test_the_notes_state_the_reservation_rounded_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = rn.Runner(manifest_path=HELDOUT_PATH, live=False, private_dir=Path(tmp) / "p",
                               evidence_dir=Path(tmp) / "e", run_id="r" * 80)  # the longest run id
        totals, sizes = {}, set()
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            size = len(cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell)).encode("utf-8"))
            sizes.add(size)
            _, row = rn.price_row(runner.manifest, profile, REPO)
            totals[profile["provider"]] = totals.get(profile["provider"], 0.0) + rn._reservation_usd(
                row, size, profile["settings"]["max_output_tokens"])
        notes = " ".join(runner.manifest["notes"])
        for provider, usd in totals.items():
            self.assertIn(f"${math.ceil(usd * 100) / 100:.2f}", notes, provider)
        total = sum(totals.values())
        self.assertIn(f"${math.ceil(total * 100) / 100:.2f} in all", notes)
        self.assertIn(f"{min(sizes):,}-{max(sizes):,} bytes", notes)
        self.assertLess(total, runner.manifest["run_limits"]["max_usd"])


class PrivateEgress(Temp):
    """F10: a private task set goes live only to a provider whose comparison authorization record carries
    `private_task_sets: "approved"` (the owner's run-time statement that the provider does not train on inputs)."""

    TASKS_NAME, KEY_NAME = PrivateTaskSet.TASKS_NAME, PrivateTaskSet.KEY_NAME
    private_fx = PrivateTaskSet.private_fx

    def sent(self, fx) -> int:
        return sum(len(fx.http[name].requests) for name in fx.http) + len(fx.anthropic_payloads)

    def test_without_the_approval_every_live_cell_is_refused_before_sending(self):
        fx, env = self.private_fx()
        with fx.anthropic_post():
            fx.runner(env=env).run()
        cells = fx.cells()
        self.assertEqual(self.sent(fx), 0)
        self.assertTrue(cells and all(c["status"] == "refused" and c["reason_code"] == "private-egress"
                                      and not c["sent"] for c in cells))
        self.assertIn("private_task_sets", cells[0]["reason"])
        self.assertFalse(list(fx.private.glob(f"{rn.LEDGER_DIR}/*")))  # nothing reserved

    def test_the_approval_is_per_provider(self):
        fx, env = self.private_fx()
        fx.write_record("openai", private_task_sets="approved")
        with fx.anthropic_post():
            fx.runner(env=env).run()
        by_provider = {}
        for cell in fx.cells():
            by_provider.setdefault(cell["provider"], set()).add(cell["reason_code"])
        self.assertEqual(by_provider["openai"], {None})
        self.assertEqual(len(fx.http["openai"].requests), 10)
        for provider in ("anthropic", "gemini", "local"):
            self.assertEqual(by_provider[provider], {"private-egress"}, provider)
        self.assertEqual(self.sent(fx), 10)

    def test_preflight_names_the_missing_approval(self):
        fx, env = self.private_fx()
        rows = fx.runner(env=env).preflight()
        self.assertTrue(all(any("private_task_sets" in b for b in r["live_blockers"]) for r in rows))
        for provider in ("openai", "anthropic", "gemini", "local"):
            fx.write_record(provider, private_task_sets="approved")
        rows = fx.runner(env=env).preflight()
        self.assertFalse(any("private_task_sets" in b for r in rows for b in r["live_blockers"]))

    def test_preflight_lists_the_approval_beside_an_unqualified_record(self):
        fx, env = self.private_fx()
        fx.write_record("openai", status="unqualified")
        fx.write_record("anthropic", manifest_sha256="0" * 64)
        rows = {r["provider"]: r["live_blockers"] for r in fx.runner(env=env).preflight()}
        for provider, why in (("openai", "'unqualified'"), ("anthropic", "different manifest digest")):
            with self.subTest(provider=provider):
                self.assertTrue(any(why in b for b in rows[provider]), rows[provider])
                self.assertEqual(sum("private_task_sets" in b for b in rows[provider]), 1, rows[provider])
        self.assertEqual(sum("private_task_sets" in b for b in rows["gemini"]), 1)  # once, not twice

    def test_a_public_set_needs_no_approval_and_a_malformed_value_refuses(self):
        fx = self.fixture(profiles=[test_profiles()[0]])
        fx.runner().run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))
        for bad in ("yes", True, None, "APPROVED"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ct.TransportFailure, "private_task_sets"):
                record = json.loads((fx.auth_dir / "openai.json").read_text())
                ct.guard_authorization("openai", {**record, "private_task_sets": bad},
                                       manifest_sha256=fx.manifest["manifest_sha256"], profile_id="gpt-test",
                                       endpoint=None, now=datetime(2026, 11, 28, 12, tzinfo=timezone.utc))
        record = json.loads((fx.auth_dir / "openai.json").read_text())
        ct.guard_authorization("openai", {**record, "private_task_sets": "approved"},
                               manifest_sha256=fx.manifest["manifest_sha256"], profile_id="gpt-test",
                               endpoint=None, now=datetime(2026, 11, 28, 12, tzinfo=timezone.utc))

    def test_the_guard_refuses_a_private_set_without_the_approval(self):
        fx = self.fixture(profiles=[test_profiles()[0]])
        record = json.loads((fx.auth_dir / "openai.json").read_text())
        kwargs = dict(manifest_sha256=fx.manifest["manifest_sha256"], profile_id="gpt-test", endpoint=None,
                      now=datetime(2026, 11, 28, 12, tzinfo=timezone.utc))
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.guard_authorization("openai", record, private_task_set=True, **kwargs)
        self.assertEqual(caught.exception.reason, "private-egress")
        ct.guard_authorization("openai", {**record, "private_task_sets": "approved"}, private_task_set=True,
                               **kwargs)

    def test_a_dry_run_of_a_private_set_needs_no_approval(self):
        fx, env = self.private_fx()
        fx.runner(live=False, env=env).run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))

    def test_the_shipped_records_do_not_carry_it(self):
        for path in sorted(ct.AUTHORIZATION_DIR.glob("*.json")):
            with self.subTest(path=path.name):
                self.assertNotIn("private_task_sets", json.loads(path.read_text()))


class PrivateFileErrors(Temp):
    """F7: an error reading a private task set or key names the file's basename and the kind of fault, never a
    key name, a case id or any other content of the file."""

    MARKER = "PRIVATECASETEXT4417"

    def write(self, name: str, text: str) -> Path:
        path = self.tmp / "secret-dir" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def assert_clean(self, error, name):
        message = str(error)
        self.assertIn(name, message)
        self.assertNotIn(self.MARKER, message)
        self.assertNotIn("secret-dir", message)

    def test_read_json_names_the_fault_not_the_content(self):
        for text, kind in (('{"%s": 1, "%s": 2}' % (self.MARKER, self.MARKER), "duplicate key"),
                           ('{"a": "%s" "b"}' % self.MARKER, "malformed JSON"),
                           ('{"a": "%s"' % self.MARKER, "malformed JSON")):
            with self.subTest(kind=kind):
                path = self.write("tasks.json", text)
                with self.assertRaises(cp.PacketError) as caught:
                    cp.read_json(path, private=True)
                self.assert_clean(caught.exception, "tasks.json")
                self.assertIn(kind, str(caught.exception))
        path = self.tmp / "secret-dir" / "bytes.json"
        path.write_bytes(b'{"a": "\xff%s"}' % self.MARKER.encode())
        with self.assertRaises(cp.PacketError) as caught:
            cp.read_json(path, private=True)
        self.assert_clean(caught.exception, "bytes.json")

    def test_the_task_set_and_key_checks_name_no_case_id(self):
        base = {"schema_version": 1, "instructions": "x", "common_defaults": "y", "policy_sources": ["p"]}
        bad_tasks = (
            {**base, "cases": [{"id": self.MARKER, "mode": "unknown", "prompt": "p"}]},
            {**base, "cases": [{"id": self.MARKER, "mode": "choose", "prompt": " "}]},
            {**base, "cases": [{"id": self.MARKER, "mode": "choose", "prompt": "p"}] * 2},
        )
        for doc in bad_tasks:
            with self.subTest(doc=doc["cases"][0]["mode"]), self.assertRaises(cp.PacketError) as caught:
                cp.load_task_set(self.write("tasks-heldout.json", json.dumps(doc)), private=True)
            self.assert_clean(caught.exception, "tasks-heldout.json")
        with self.assertRaises(cp.PacketError) as caught:
            cp.load_key(self.write("key-heldout.json", json.dumps({"schema_version": 1, "seal": self.MARKER})),
                        private=True)
        self.assert_clean(caught.exception, "key-heldout.json")
        with self.assertRaisesRegex(cp.PacketError, self.MARKER):  # a public file keeps its detailed message
            cp.load_task_set(self.write("public.json", json.dumps(bad_tasks[0])))

    def test_freeze_of_a_private_draft_with_a_faulty_file_names_no_content(self):
        base = self.tmp / "secret-dir"
        self.write("tasks.json", '{"%s": 1, "%s": 2}' % (self.MARKER, self.MARKER))
        self.write("key.json", json.dumps({"schema_version": 1, "seal": "s", "answers": [{"id": self.MARKER}]}))
        doc = json.loads(cm.MANIFEST_PATH.read_text())
        doc.update(status="draft", frozen_at=None, schedule_sha256=None, manifest_sha256=None,
                   task_set={"private_path": "tasks.json", "sha256": None},
                   answer_key={"private_path": "key.json", "sha256": None})
        with self.assertRaises(cm.ManifestError) as caught:
            cm.freeze(doc, REPO, env={cm.PRIVATE_TASKS_ENV: str(base)})
        self.assert_clean(caught.exception, "tasks.json")
        task = {"schema_version": 1, "instructions": "x", "common_defaults": "y", "policy_sources": ["p"],
                "cases": [{"id": self.MARKER, "mode": "nope", "prompt": "p"}]}
        self.write("tasks.json", json.dumps(task))
        with self.assertRaises(cm.ManifestError) as caught:
            cm.freeze(doc, REPO, env={cm.PRIVATE_TASKS_ENV: str(base)})
        self.assert_clean(caught.exception, "tasks.json")


def no_trace_fx(test, profiles=None) -> Fixture:
    """A public fixture whose task set and key drop the code traces (T01-T03), like the held-out set."""
    tmp = Path(tempfile.mkdtemp(dir=test.tmp))
    root = tmp / "root"

    def edit(doc):
        for name, field, keep in (("tasks-v1.json", "cases", lambda c: c["mode"] != "code_trace"),
                                  ("answer-key-v1.json", "answers", lambda a: "answer" not in a)):
            path = root / "tests/fixtures/model-comparison" / name
            data = json.loads(path.read_text())
            data[field] = [item for item in data[field] if keep(item)]
            path.write_text(json.dumps(data), encoding="utf-8")
        doc["task_set"]["sha256"] = doc["answer_key"]["sha256"] = None
        for order in doc["order_conditions"]:
            order["case_order"] = [i for i in order["case_order"] if not i.startswith("T")]
    return Fixture(tmp, edit=edit, profiles=profiles or [arena_profile()])


def alternating_factory(texts):
    def factory(profile):
        return lambda prompt: ct.CallResult(next(texts), profile["model"] or "x", ct.null_counters(), "completed",
                                            "stop", {})
    return factory


class ReportCounts(Temp):
    """F13: the case counts come from the run, not a sentence written for the public set."""

    def test_the_public_set_reports_its_counts(self):
        fx = arena_fx(self)
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("There are 16 policy cases; 5 for accounting, 2 for objects and 3 for code traces", report)

    def test_a_set_without_code_traces_says_so(self):
        fx = no_trace_fx(self)
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("There are 16 policy cases; 5 for accounting, 2 for objects and no code traces", report)
        self.assertNotIn("3 for code traces", report)
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertEqual(run["key_dimension_cases"], {"route": 16, "gate_order": 16, "human_gate": 16,
                                                      "accounting": 5, "objects": 2, "code_trace": 0})


class UnscoredDenominators(Temp):
    """F14: run.json carries the key's per-cell item totals, so a run with no scored cell keeps its denominators."""

    def unscored(self) -> Fixture:
        fx = no_trace_fx(self)  # its key's digest is not the shipped key's, so the public fallback cannot apply
        with mock.patch.object(cp, "score", side_effect=RuntimeError("scorer bug")):
            fx.runner().run()
        self.assertTrue(all(c["score"] is None for c in fx.cells()))
        return fx

    def test_total_failure_shows_zero_of_n(self):
        fx = self.unscored()
        run = json.loads((fx.evidence / "run.json").read_text())
        key = cp.load_key(fx.root / "tests/fixtures/model-comparison/answer-key-v1.json")
        self.assertEqual(run["key_dimension_totals"], cp.dimension_totals(key))
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("| route | 0/0 (n/a) | 0/160 (0%) |", report)
        self.assertIn("| accounting | 0/0 (n/a) | 0/190 (0%) |", report)
        self.assertNotIn("| code_trace | 0/0", report)

    def test_old_evidence_without_the_field_keeps_the_public_key_fallback(self):
        fx = self.unscored()
        run = json.loads((fx.evidence / "run.json").read_text())
        for name in ("key_dimension_totals", "key_dimension_cases"):
            del run[name]
        (fx.evidence / "run.json").write_text(json.dumps(run))
        self.assertNotIn("| route | 0/0 (n/a) |", cr.build_report(fx.evidence))  # another key: no borrowing
        run["answer_key_sha256"] = cp.lf_sha256(cp.KEY_PATH.read_bytes())  # the shipped key: its totals apply
        (fx.evidence / "run.json").write_text(json.dumps(run))
        self.assertIn("| route | 0/0 (n/a) | 0/160 (0%) |", cr.build_report(fx.evidence))


class ResponseLevelInterval(Temp):
    """F15: beside the case-clustered intervals, a t interval over each scored cell's proportion (n = cells)."""

    def test_the_row_shows_a_labelled_cell_level_interval(self):
        fx = arena_fx(self)
        fx.runner(transport_factory=alternating_factory(iter([PERFECT, json.dumps({"answers": []})] * 5))).run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("Response-level 95% (t over scored cells)", report)
        mean, low, high = cr.t_interval([1.0, 0.0] * 5)
        self.assertIn(f"| {cr._pct(low)}-{cr._pct(high)} (n=10 cells) |", report)
        self.assertIn("Case-clustered 95%", report)  # the case-clustered intervals stay

    def test_equal_cells_are_degenerate_and_one_cell_is_not_an_interval(self):
        fx = arena_fx(self)
        fx.runner().run()
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("degenerate (n=10 cells; no spread across cells)", report)
        self.assertEqual(cr.cell_interval([], "route"), (0, None))
        one = [{"status": "completed", "score": {"dimensions": {"route": {"correct": 1, "total": 2}}}}]
        self.assertEqual(cr.cell_interval(one, "route"), (1, None))


ECHO = "CONFIDENTIALTOKEN731"      # a token only the synthetic private case text holds
KEY_ONLY = "KEYONLYMARK5521"        # a token only the synthetic private key holds (its seal)
CASE_IDS = [case["id"] for case in TASKS["cases"]]
SHORT_ID = "Q7Z3K"                  # a short identifier-like token only the private case holds
SHORT_WORD = "zqxv"                 # a short private-only word
PUBLIC_WORDS_SENTENCE = "stops cost answer every model"  # public words in an order only the private case has


def synthetic_private_fx(test, profiles=None) -> tuple:
    """A private set: the public cases with ECHO (and harness words that must survive) in U01's prompt, and a
    key sealed with KEY_ONLY, kept outside the fixture repository and pinned by digest."""
    tasks_dir = Path(tempfile.mkdtemp(dir=test.tmp)) / "private-tasks"
    (tasks_dir / "heldout").mkdir(parents=True)
    tasks, key = copy.deepcopy(TASKS), copy.deepcopy(KEY)
    tasks["cases"][0]["prompt"] += (f" Ticket {ECHO} completed for arena-test via the requested profile. Ref "
                                    f"{SHORT_ID} for {SHORT_WORD}. {PUBLIC_WORDS_SENTENCE}.")
    key["seal"] = KEY_ONLY
    (tasks_dir / PrivateTaskSet.TASKS_NAME).write_text(json.dumps(tasks, indent=1), encoding="utf-8")
    (tasks_dir / PrivateTaskSet.KEY_NAME).write_text(json.dumps(key, indent=1), encoding="utf-8")
    env = {**ENV, cm.PRIVATE_TASKS_ENV: str(tasks_dir)}

    def edit(doc):
        doc["task_set"] = {"private_path": PrivateTaskSet.TASKS_NAME, "sha256": None}
        doc["answer_key"] = {"private_path": PrivateTaskSet.KEY_NAME, "sha256": None}
    with mock.patch.dict(os.environ, {cm.PRIVATE_TASKS_ENV: str(tasks_dir)}):
        fx = Fixture(Path(tempfile.mkdtemp(dir=test.tmp)), edit=edit, profiles=profiles or [arena_profile()])
    for provider in {p["provider"] for p in fx.manifest["profiles"]}:
        fx.write_record(provider, private_task_sets="approved")
    return fx, env


def exported_text(directory: Path) -> str:
    return "".join(f.read_text(errors="replace") for f in sorted(Path(directory).rglob("*")) if f.is_file())


class PrivateAggregates(Temp):
    """F9: a private set's exported cells carry no per-case scores or denominators; the report still shows the
    aggregates and case-clustered intervals, computed at export from the private journal."""

    def test_cells_carry_no_per_case_detail_and_the_report_keeps_its_intervals(self):
        fx, env = synthetic_private_fx(self, profiles=two_arena_profiles())
        fx.runner(live=False, env=env).run()
        for cell in fx.cells():
            self.assertNotIn("cases", cell["score"])
            self.assertNotIn("mismatch_ids", cell["score"])
            self.assertEqual(cell["score"]["dimensions"]["route"]["total"], 16)
        journal = [json.loads(x) for x in next(fx.private.rglob("journal.jsonl")).read_text().splitlines()]
        self.assertTrue(all("cases" in e["score"] for e in journal if e["event"] == "end"))  # kept privately
        report = (fx.evidence / "report.md").read_text()
        self.assertIn("| route | 16 | 10 of 10 |", report)
        self.assertIn("`arena-test` - `arena-open-test`", report)
        self.assertNotIn("Not computed: the evidence has no per-case detail", report)
        self.assertIn("Private task set", report)
        for case_id in CASE_IDS:
            self.assertNotIn(case_id, report)
            self.assertNotIn(case_id, (fx.evidence / "cells.jsonl").read_text())
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertIs(run["private_task_set"], True)

    def test_a_public_run_keeps_its_per_case_detail(self):
        fx = arena_fx(self)
        fx.runner().run()
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertIs(run["private_task_set"], False)
        for cell in fx.cells():
            self.assertIn("cases", cell["score"])
            self.assertIn("mismatch_ids", cell["score"])

    def test_a_rerender_from_the_evidence_alone_says_the_detail_is_private(self):
        fx, env = synthetic_private_fx(self)
        fx.runner(live=False, env=env).run()
        report = cr.build_report(fx.evidence)
        self.assertIn("no per-case detail", report)
        self.assertIn("There are 16 policy cases; 5 for accounting, 2 for objects and 3 for code traces", report)
        route = sum(c["score"]["dimensions"]["route"]["correct"] for c in fx.cells())
        self.assertIn(f"| route | {route}/160 (", report)  # the aggregates need no per-case detail

    def test_a_rescore_keeps_the_detail_private(self):
        fx, env = synthetic_private_fx(self)
        fx.runner(live=False, env=env, run_id="mc-private-agg").run()
        result = fx.runner(live=False, env=env, run_id="mc-private-agg",
                           transport_factory=no_transport).rescore()
        for cell in map(json.loads, Path(result["cells"]).read_text().splitlines()):
            self.assertNotIn("cases", cell["score"])
            self.assertNotIn("mismatch_ids", cell["score"])
        report = Path(result["report"]).read_text()
        self.assertIn("| route | 16 | 10 of 10 |", report)
        for case_id in CASE_IDS:
            self.assertNotIn(case_id, report)


class PrivateRedaction(Temp):
    """F6: for a private set, every exported string of 6 or more characters that is in the private packet bodies or
    the sealed key (and not in public text: the policy, the manifest, the price sheets, the harness source) is
    replaced before any exported file is written, and the replacements are counted in run.json."""

    def echoing(self, fx):
        def respond(body):
            doc = openai_doc(model=ECHO)
            doc.update(id=f"resp-{ECHO}", service_tier=KEY_ONLY)
            return doc
        fx.http["arena"].respond = respond

    def test_a_provider_echo_never_reaches_the_evidence(self):
        fx, env = synthetic_private_fx(self)
        self.echoing(fx)
        fx.runner(env=env).run()
        self.assertEqual(len(fx.http["arena"].requests), 1)  # identity-mismatch: the profile stops
        exported = exported_text(fx.evidence)
        self.assertNotIn(ECHO, exported)
        self.assertNotIn(KEY_ONLY, exported)
        first = min(fx.cells(), key=lambda c: c["sequence"])
        self.assertEqual((first["status"], first["reason_code"]), ("completed", "identity-mismatch"))
        self.assertEqual(first["observed_model"], rn.REDACTED)
        self.assertEqual(first["reason"], rn.REDACTED)
        self.assertEqual(first["response_fingerprint"], {"response_id": rn.REDACTED, "service_tier": rn.REDACTED,
                                                         "trace_id": None})
        self.assertEqual(first["profile_id"], "arena-test")  # harness and manifest strings are public
        self.assertEqual([r["observed_model"] for r in fx.records()], ["unobserved"])
        run = json.loads((fx.evidence / "run.json").read_text())
        self.assertEqual(run["private_text_redactions"], 5)
        self.assertIn(rn.REDACTED, (fx.evidence / "report.md").read_text())
        raw = next(fx.private.rglob("raw/*.json")).read_text()
        self.assertIn(ECHO, raw)  # the private raw response keeps what the provider sent

    def test_a_scored_echo_is_redacted_in_cells_attribution_and_report(self):
        fx, env = synthetic_private_fx(self)

        def factory(profile):
            return lambda prompt: ct.CallResult(PERFECT, ECHO, ct.null_counters(), "completed", "stop", {})
        fx.runner(live=False, env=env, transport_factory=factory).run()
        exported = exported_text(fx.evidence)
        self.assertNotIn(ECHO, exported)
        self.assertTrue(all(c["observed_model"] == rn.REDACTED and c["status"] == "completed" for c in fx.cells()))
        self.assertEqual(json.loads((fx.evidence / "run.json").read_text())["private_text_redactions"], 20)

    def test_the_rescore_outputs_are_scanned_too(self):
        fx, env = synthetic_private_fx(self)

        def factory(profile):
            return lambda prompt: ct.CallResult(PERFECT, ECHO, ct.null_counters(), "completed", "stop", {})
        fx.runner(live=False, env=env, transport_factory=factory, run_id="mc-redact").run()
        result = fx.runner(live=False, env=env, run_id="mc-redact", transport_factory=no_transport).rescore()
        for name in ("cells", "report"):
            self.assertNotIn(ECHO, Path(result[name]).read_text())
        self.assertIn("redacted", Path(result["report"]).read_text())

    def test_a_public_set_is_not_scanned(self):
        fx = arena_fx(self)

        def factory(profile):
            return lambda prompt: ct.CallResult(PERFECT, ECHO, ct.null_counters(), "completed", "stop", {})
        fx.runner(live=False, transport_factory=factory).run()
        self.assertTrue(all(c["observed_model"] == ECHO for c in fx.cells()))
        self.assertNotIn("private_text_redactions", json.loads((fx.evidence / "run.json").read_text()))

    def test_the_scanner_rules(self):
        text = rn.PrivateText(private=f"case body {ECHO} short ab12 and policy words completed", public="completed")
        self.assertTrue(text.offending(ECHO))
        self.assertTrue(text.offending(f"observed model {ECHO} is not the requested id"))
        self.assertTrue(text.offending(f"resp-{ECHO}"))
        self.assertFalse(text.offending("ab12"))         # under 6 characters
        self.assertFalse(text.offending("completed"))    # also public
        self.assertFalse(text.offending("unrelated text"))
        self.assertEqual(text.scrub({"a": [ECHO, 3, None, "fine"]}), {"a": [rn.REDACTED, 3, None, "fine"]})
        self.assertEqual(text.count, 1)


class PrivateRedactionStrict(Temp):
    """Breaker review 4: provider-controlled export fields (observed model, reason tokens, response fingerprint,
    echoed settings) are redacted on any private-only token of 3+ characters, any 3+ character run of a private-only
    identifier, or a private-only pair of adjacent words; the public-text exemption stays."""

    def echo_run(self, observed):
        fx, env = synthetic_private_fx(self)

        def factory(profile):
            return lambda prompt: ct.CallResult(PERFECT, observed, ct.null_counters(), "completed", "stop", {})
        fx.runner(live=False, env=env, transport_factory=factory).run()
        return fx

    def assert_redacted(self, fx, *needles):
        exported = exported_text(fx.evidence).casefold()
        for needle in needles:
            self.assertNotIn(needle.casefold(), exported)
        self.assertTrue(all(c["observed_model"] == rn.REDACTED for c in fx.cells()))

    def test_a_short_identifier_is_redacted(self):
        self.assert_redacted(self.echo_run(SHORT_ID), SHORT_ID)

    def test_a_run_of_an_identifier_is_redacted(self):
        self.assert_redacted(self.echo_run(f"resp_{SHORT_ID[1:4]}"), SHORT_ID[1:4])

    def test_a_short_private_word_is_redacted(self):
        self.assert_redacted(self.echo_run(f"model-{SHORT_WORD}"), SHORT_WORD)

    def test_an_embedded_sentence_of_public_words_is_redacted(self):
        fx = self.echo_run("x-" + "-".join(PUBLIC_WORDS_SENTENCE.split()))
        self.assert_redacted(fx, "-".join(PUBLIC_WORDS_SENTENCE.split()))

    def test_the_fingerprint_and_reason_tokens_are_scanned(self):
        fx, env = synthetic_private_fx(self)

        def respond(body):
            doc = openai_doc(model=f"m-{SHORT_ID}")
            doc.update(id="resp_ok", service_tier=SHORT_WORD)
            return doc
        fx.http["arena"].respond = respond
        fx.runner(env=env).run()
        first = min(fx.cells(), key=lambda c: c["sequence"])
        self.assertEqual((first["observed_model"], first["reason"]), (rn.REDACTED, rn.REDACTED))
        self.assertEqual(first["response_fingerprint"]["service_tier"], rn.REDACTED)
        self.assertEqual(first["response_fingerprint"]["response_id"], "resp_ok")  # public tokens are kept
        exported = exported_text(fx.evidence).casefold()
        self.assertNotIn(SHORT_ID.casefold(), exported)
        self.assertNotIn(SHORT_WORD, exported)

    def test_the_scanner_rules(self):
        fx, env = synthetic_private_fx(self)
        text = fx.runner(live=False, env=env).private_text()
        words = PUBLIC_WORDS_SENTENCE.split()
        self.assertFalse(any(w in text.private_tokens for w in words))  # every word alone is public
        self.assertTrue(text.strict_offending("prefix " + PUBLIC_WORDS_SENTENCE))
        self.assertTrue(text.strict_offending(SHORT_ID.lower()))
        self.assertFalse(text.strict_offending("gpt-6-luna"))
        for harness in ("the run stopped while this request was in flight; it is never re-sent",
                        "smoke run: only the first scheduled cell of each profile is sent"):
            self.assertFalse(text.strict_offending(harness, per_word=True), harness)
        self.assertFalse(text.strict_offending("ab"))
        known = rn.PrivateText(text.private, text.public, (text.private_tokens, text.private_pairs, text.fragments),
                               known={f"mc-{SHORT_WORD}--arena-test--canonical--r1"})
        reason = f"arena-test returned HTTP 404 on mc-{SHORT_WORD}--arena-test--canonical--r1; the profile is stopped"
        self.assertTrue(text.strict_offending(reason, per_word=True))
        self.assertFalse(known.strict_offending(reason, per_word=True))  # the run's own cell id is harness text


class PrivateRunId(Temp):
    """Breaker review 1: a run id (and so every cell id) sharing a private-only word with the private set refuses at
    init, before any cell is sent: otherwise the export would refuse after every cell was paid."""

    def test_a_run_id_with_a_private_word_refuses_before_any_call(self):
        fx, env = synthetic_private_fx(self)
        calls = []

        def factory(profile):
            calls.append(profile["profile_id"])
            return lambda prompt: ct.CallResult(PERFECT, "x", ct.null_counters(), "completed", "stop", {})
        for run_id in (f"mc-{ECHO}", f"mc-{SHORT_WORD}-1", f"mc-run-{SHORT_ID}"):
            with self.subTest(run_id=run_id):
                with self.assertRaisesRegex(rn.RunRefused, "run id") as caught:
                    fx.runner(env=env, run_id=run_id, transport_factory=factory)
                for word in (ECHO, SHORT_WORD, SHORT_ID):
                    self.assertNotIn(word.casefold(), str(caught.exception).casefold())
        self.assertEqual(calls, [])
        self.assertEqual(len(fx.http["arena"].requests), 0)
        self.assertFalse(list(fx.private.rglob("journal.jsonl")))

    def test_a_plain_run_id_and_a_default_one_work(self):
        fx, env = synthetic_private_fx(self)
        fx.runner(env=env, run_id="mc-plain-1").run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))
        for _ in range(20):  # a generated run id is never refused for a timestamp the cases happen to share
            rn.Runner(manifest_path=fx.manifest_path, root=fx.root, live=False, env=env, private_dir=fx.private,
                      evidence_dir=self.tmp / "e2")
        real, seen = rn.Runner._check_private_run_id, []

        def first_collides(runner, explicit=True):
            seen.append(runner.run_id)
            if len(seen) == 1:
                raise rn.RunRefused("collides")
            return real(runner, explicit)
        with mock.patch.object(rn.Runner, "_check_private_run_id", first_collides):
            runner = rn.Runner(manifest_path=fx.manifest_path, root=fx.root, live=False, env=env,
                               private_dir=fx.private, evidence_dir=self.tmp / "e3")
        self.assertEqual(len(seen), 2)
        self.assertEqual(runner.run_id, seen[1])  # a colliding generated id is drawn again

    def test_a_public_set_does_not_check_the_run_id(self):
        fx = arena_fx(self)
        fx.runner(run_id=f"mc-{SHORT_WORD}-1").run()


def run_case(cls, name):
    case = cls(name)
    case.setUp()
    try:
        getattr(case, name)()
    finally:
        case.doCleanups()


class GuardRemoval(unittest.TestCase):
    """Each guard is load-bearing: with it patched out, the test that pins it fails."""

    def assert_needed(self, cls, name, *patches):
        run_case(cls, name)  # passes with the guard in place
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with self.assertRaises(AssertionError):
                run_case(cls, name)

    def test_sealed_key_guard(self):
        self.assert_needed(TaskSetAndKey, "test_guard_refuses_a_prompt_with_the_seal_or_an_expected_answer",
                           mock.patch.object(cp, "guard_sealed", lambda prompt, key: prompt))

    def test_sealed_key_guard_in_the_runner(self):
        leak = mock.patch.object(cp, "render_prompt", lambda body, cell: f"{cell}\n{body}\n{KEY['seal']}")

        class Leak(Temp):
            def test_leak_is_refused(self):
                fx = self.fixture()
                with leak:
                    fx.runner(live=False).run()
                self.assertTrue(all(c["status"] == "refused" and c["reason_code"] == "sealed-key"
                                    for c in fx.cells()))
        self.assert_needed(Leak, "test_leak_is_refused",
                           mock.patch.object(cp, "guard_sealed", lambda prompt, key: prompt))

    def test_user_agent_guard(self):
        real = urllib.request.Request

        def without_agent(*args, headers=None, **kwargs):
            headers = {k: v for k, v in (headers or {}).items() if k.lower() != "user-agent"}
            return real(*args, headers=headers, **kwargs)
        self.assert_needed(UserAgent, "test_urllib_keeps_it_instead_of_its_default",
                           mock.patch.object(ct.urllib.request, "Request", without_agent))

    def test_manifest_digest_guard(self):
        self.assert_needed(Manifest, "test_an_edit_after_freeze_refuses",
                           mock.patch.object(cm, "guard_digest", lambda doc: None))

    def test_settings_guard(self):
        self.assert_needed(Manifest, "test_an_undeclared_setting_refuses",
                           mock.patch.object(cm, "guard_settings", lambda profile: None))

    def test_transport_settings_guard(self):
        self.assert_needed(Manifest, "test_transports_refuse_an_undeclared_setting_too",
                           mock.patch.object(ct, "_settings_guard", lambda *a: None),
                           mock.patch.object(da, "build_dispatch_fn", lambda **k: None))

    def test_live_flag_guard(self):
        # without the dry-run default, a run with keys and qualified records would send
        original = rn.Runner.__init__

        def always_live(self, *args, **kwargs):
            original(self, *args, **kwargs)
            self.transport_factory = self._live_transport
        self.assert_needed(Refusals, "test_qualified_records_and_keys_without_live_still_send_nothing",
                           mock.patch.object(rn.Runner, "__init__", always_live))

    def test_authorization_guard(self):
        self.assert_needed(Refusals, "test_live_with_unqualified_records_refuses",
                           mock.patch.object(ct, "guard_authorization", lambda *a, **k: None))

    def test_key_guard(self):
        original = rn.Runner.live_blockers

        def no_key_check(self, profile, now):
            return [r for r in original(self, profile, now) if "not set in the environment" not in r]
        self.assert_needed(Refusals, "test_live_without_keys_refuses_every_cell_by_name",
                           mock.patch.object(rn.Runner, "live_blockers", no_key_check))

    def test_no_resend_guard(self):
        def overwriting(path, flags, mode=0o600):  # write-once raw files would refuse the re-send's write
            return os.open(path, (flags & ~os.O_EXCL) | os.O_TRUNC if flags & os.O_EXCL else flags, mode)
        self.assert_needed(Failures, "test_a_resumed_run_never_re_sends_a_recorded_cell",
                           mock.patch.object(rn.Journal, "ends", lambda self: {}),
                           mock.patch.object(rn.Journal, "starts", lambda self: {}),
                           mock.patch.object(rn, "_open_private", overwriting))

    def test_interrupted_guard(self):
        self.assert_needed(Failures, "test_a_crash_mid_request_is_recorded_as_interrupted_and_not_re_sent",
                           mock.patch.object(rn.Journal, "starts", lambda self: {}))

    def test_counter_guard(self):
        self.assert_needed(Attribution, "test_malformed_counters_are_refused_and_stay_unknown",
                           mock.patch.object(ct, "checked_counters", lambda values: dict(values)),
                           mock.patch.object(ct.ods, "_parse_usage", lambda usage: ct.ods.Usage(
                               usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"], None, None)))

    def test_private_dir_guard(self):
        self.assert_needed(PrivateStorage, "test_a_private_dir_inside_a_git_work_tree_refuses",
                           mock.patch.object(rn, "guard_private_dir", lambda path, env=None: Path(path)))

    def test_export_whitelist_guard(self):
        self.assert_needed(PrivateStorage, "test_raw_text_stays_private_and_evidence_holds_whitelisted_metadata",
                           mock.patch.object(rn, "guard_export", lambda end: end))

    def test_limit_guard(self):
        self.assert_needed(Failures, "test_a_run_limit_stops_the_plan_and_records_the_rest_as_not_run",
                           mock.patch.object(rn, "guard_limits", lambda *a: None))

    # review fixes (PR #129). A crash-type guard's removal shows up as the exception it stopped.

    def assert_needed_or_raises(self, cls, name, *patches):
        run_case(cls, name)
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with self.assertRaises(Exception):
                run_case(cls, name)

    def test_authorization_ledger_guard(self):
        for name in ("test_an_authorization_call_allowance_spans_run_ids",
                     "test_an_authorization_spend_allowance_spans_run_ids"):
            with self.subTest(name):
                self.assert_needed(RunnerReview, name, mock.patch.object(
                    rn.AuthorizationLedger, "reserve", lambda self, *a, **k: (None, None)))

    def test_authorization_reservation_guard(self):
        def settled_only(events):
            return {"calls": sum(e["calls"] for e in events if e["event"] == "settle"),
                    "usd": sum(e["usd"] or 0.0 for e in events if e["event"] == "settle")}
        self.assert_needed(RunnerReview, "test_an_unsettled_reservation_stays_charged_after_a_crash",
                           mock.patch.object(rn.AuthorizationLedger, "totals", staticmethod(settled_only)))

    def test_non_string_id_guard(self):
        self.assert_needed_or_raises(ScoringReview, "test_non_string_ids_are_unexpected_answers_not_a_crash",
                                     mock.patch.object(cp, "_case_id", lambda answer: answer.get("id")))

    def test_non_finite_number_guard(self):
        def bare(actual, expected):
            a, e = cp._decimal(actual), cp._decimal(expected)
            return a is not None and e is not None and a == e
        self.assert_needed_or_raises(ScoringReview, "test_non_finite_numbers_are_wrong_answers_not_a_crash",
                                     mock.patch.object(cp, "_same_number", bare))

    def test_stated_field_guard(self):
        self.assert_needed(ScoringReview, "test_an_omitted_field_is_never_a_correct_null",
                           mock.patch.object(cp, "_stated", lambda actual, field, expected: cp._same_scalar(
                               actual.get(field), expected[field])))

    def test_brief_effects_and_sources_guard(self):
        self.assert_needed(ScoringReview, "test_an_over_broad_brief_scores_objects_wrong",
                           mock.patch.object(cp, "_same_string_set", lambda actual, expected: set(expected) <= set(
                               cp._norm_path(v) for v in actual)))

    def test_brief_non_goals_guard(self):
        self.assert_needed(ScoringReview, "test_an_over_broad_brief_scores_objects_wrong",
                           mock.patch.object(cp, "_non_goals_ok", lambda actual, required: True))

    def test_scorer_error_guard(self):
        self.assert_needed_or_raises(RunnerReview, "test_a_scorer_error_ends_the_cell_unscorable_with_its_spend",
                                     mock.patch.object(rn.Runner, "_score",
                                                       lambda self, text: (cp.score(text, self.key), None)))

    def test_evidence_resume_guard(self):
        self.assert_needed(RunnerReview, "test_a_resume_with_another_private_dir_refuses",
                           mock.patch.object(rn.Runner, "guard_evidence", lambda self, header: None))

    def test_run_id_separator_guard(self):
        self.assert_needed(RunnerReview, "test_a_run_id_with_a_double_hyphen_refuses",
                           mock.patch.object(rn, "check_run_id", lambda run_id: run_id))

    def test_profile_join_guard(self):
        def by_split(cells, records):
            out: dict = {}
            for record in records:
                out.setdefault(record["task_id"].split("--")[1], []).append(record)
            return out
        self.assert_needed(RunnerReview, "test_records_join_their_profile_by_cell_not_by_parsing_the_id",
                           mock.patch.object(cr, "records_by_profile", by_split))

    def test_observed_identity_guard(self):
        self.assert_needed_or_raises(RunnerReview, "test_an_invalid_observed_model_id_keeps_the_counters",
                           mock.patch.object(rn.Runner, "observed_identity",
                                             staticmethod(lambda observed: (observed or "unobserved", "observed"))))

    def test_envelope_report_guard(self):
        self.assert_needed(RunnerReview, "test_the_report_counts_unparsed_and_fenced_answers_per_profile",
                           mock.patch.object(cr, "envelope_counts", lambda cells: dict.fromkeys(
                               ("unparsed", "fenced", "dispatch_claims", "spurious_objects", "unexpected_ids",
                                "duplicate_ids", "missing_ids", "unscorable", "scored"), 0)))

    def test_resolved_run_dir_guard(self):
        for name in ("test_a_symlinked_run_dir_into_a_git_tree_refuses",
                     "test_a_run_dir_swapped_for_a_symlink_mid_run_refuses_the_raw_write"):
            with self.subTest(name):
                self.assert_needed(RunnerReview, name,
                                   mock.patch.object(rn.Runner, "_guard", lambda self, directory: directory))

    def test_reservation_nonce_guard(self):
        def by_slot(events):  # the R129C-1 bug: one charge per (run id, cell id) however often reserved
            charged: dict = {}
            for event in events:
                slot = (event["run_id"], event["cell_id"])
                if event["event"] == "settle" or slot not in charged:
                    charged[slot] = (event["calls"], event["usd"] or 0.0)
            return {"calls": sum(c for c, _ in charged.values()), "usd": sum(u for _, u in charged.values())}
        self.assert_needed(RunnerReview, "test_a_deleted_run_dir_rerun_is_charged_again",
                           mock.patch.object(rn.AuthorizationLedger, "totals", staticmethod(by_slot)))

    def test_run_lock_guard(self):
        self.assert_needed(RunnerReview, "test_a_second_runner_on_the_same_run_id_refuses_while_the_first_runs",
                           mock.patch.object(rn, "_try_lock", lambda fd: True))

    def test_no_follow_guard(self):
        def following(path, flags, mode=0o600):
            return os.open(path, flags & ~(os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)), mode)
        for name in ("test_a_planted_raw_file_symlink_refuses", "test_a_planted_journal_symlink_refuses",
                     "test_a_planted_ledger_symlink_refuses", "test_a_raw_file_is_written_once"):
            with self.subTest(name):
                self.assert_needed(RunnerReview, name, mock.patch.object(rn, "_open_private", following))

    def test_shared_non_goal_entry_guard(self):
        def one_entry_per_goal(actual, required):  # the R129C-4 bug: each entry satisfies one stem set
            if not isinstance(actual, list) or any(type(v) is not str for v in actual):
                return False
            remaining = [" ".join(v.casefold().split()) for v in actual]
            for stems in (goal["stems"] for goal in required):
                match = next((i for i, t in enumerate(remaining) if all(s in t for s in stems)), None)
                if match is None:
                    return False
                remaining.pop(match)
            return True
        self.assert_needed(ScoringReview,
                           "test_one_non_goal_entry_may_state_several_and_a_permission_is_not_a_non_goal",
                           mock.patch.object(cp, "_non_goals_ok", one_entry_per_goal))

    def test_non_goal_permission_guard(self):
        import re
        self.assert_needed(ScoringReview,
                           "test_one_non_goal_entry_may_state_several_and_a_permission_is_not_a_non_goal",
                           mock.patch.object(cp, "NON_GOAL_PERMISSION", re.compile(r"(?!)")))

    def test_scheduled_denominator_guard(self):
        original = cr._dimension_rows
        self.assert_needed(ThirdReview, "test_an_interrupted_run_reports_the_all_scheduled_denominator_from_the_plan",
                           mock.patch.object(cr, "_dimension_rows",
                                             lambda cells, key_totals, scheduled: original(cells, key_totals, 0)))

    def test_gemini_received_document_guard(self):
        self.assert_needed(ThirdReview, "test_a_refused_gemini_document_is_kept_with_its_observed_model",
                           mock.patch.object(ct, "_gemini_received", lambda doc: {}))

    def test_router_model_guard(self):
        self.assert_needed(Arena, "test_a_router_model_is_refused_at_validation",
                           mock.patch.object(cm, "guard_router", lambda model, what: None))

    def test_provider_stop_guard(self):
        self.assert_needed(ProviderStop, "test_a_401_402_or_403_before_any_answer_stops_the_provider",
                           mock.patch.object(rn.Runner, "_provider_stops", lambda self: {}))

    def test_profile_stop_guard(self):
        self.assert_needed(ProfileStop, "test_a_400_404_or_422_before_any_answer_stops_that_profile_only",
                           mock.patch.object(rn.Runner, "_profile_stops", lambda self: {}))

    def test_identity_check_guard(self):
        self.assert_needed(Identity, "test_a_router_or_other_model_is_completed_unscored_kept_and_stops_the_profile",
                           mock.patch.object(ct, "identity_check", lambda requested, observed: "exact"))

    def test_key_label_pin(self):
        # the answer ChatGPT gave U07 in 4 of 4 manual runs, in the key: the independent derivation refuses it
        gpt = copy.deepcopy(KEY["answers"])
        next(a for a in gpt if a["id"] == "U07").update(route="recommend-escalation", first_failing_gate=4)
        self.assert_needed(KeyLabels, "test_the_key_labels_equal_the_derived_labels",
                           mock.patch.dict(KEY, {"answers": gpt}))

    def test_price_row_model_guard(self):
        self.assert_needed(PriceRowModel, "test_a_price_row_for_another_model_refuses_at_freeze",
                           mock.patch.object(cm, "guard_price_rows", lambda doc, root: None))

    def test_user_agent_run_guard(self):
        self.assert_needed(UserAgentRun, "test_a_real_opener_does_not_add_the_python_default",
                           mock.patch.object(ct, "USER_AGENT", "Python-urllib/3.12"))

    def test_cache_write_rate_guard(self):
        self.assert_needed(ArenaCacheWriteCost, "test_the_counter_is_in_the_cell_the_journal_and_priced_at_the_write_rate",
                           mock.patch.object(rn, "cache_write_rate", lambda row, input_rate, *rest: input_rate))

    def test_cache_write_reservation_guard(self):
        self.assert_needed(ArenaCacheWriteCost, "test_the_reservation_uses_the_higher_of_input_and_write_rates",
                           mock.patch.object(rn, "_reservation_usd", lambda row, i, o: rn._usd(row, i, o)))

    def test_router_identity_guard(self):
        self.assert_needed(RouterRun, "test_a_real_model_id_is_an_identity_mismatch_that_stops_the_router",
                           mock.patch.object(ct, "router_identity_check", lambda expected, observed: "exact"))

    def test_router_profile_guard(self):
        self.assert_needed(RouterManifest, "test_a_router_profile_is_narrow",
                           mock.patch.object(cm, "guard_router_profile", lambda profile, exhibit: None))

    def test_router_cost_stop_guard(self):
        real = rn.Runner._profile_stops

        def without_cost_stops(runner):
            return {pid: end for pid, end in real(runner).items() if end.get("reason_code") != "provider-cost-unknown"}
        self.assert_needed(RouterRun, "test_a_missing_or_malformed_reported_cost_stops_the_router",
                           mock.patch.object(rn.Runner, "_profile_stops", without_cost_stops))

    def test_router_ceiling_guard(self):
        real = rn.router_cost
        self.assert_needed(RouterCostReview, "test_s2_1_a_cost_over_the_ceiling_stops_the_profile_and_is_kept_as_spend",
                           mock.patch.object(rn, "router_cost", lambda r, c, i, o: real(r, float("inf"), i, o)))

    def test_router_cost_any_status_guard(self):
        self.assert_needed(RouterCostReview,
                           "test_s3_1_a_truncated_or_answerless_router_cell_without_a_cost_stops_the_profile",
                           mock.patch.object(rn, "ROUTER_COST_STOPS", {}))

    def test_interrupted_router_cost_guard(self):
        self.assert_needed(RouterCostCodexReview, "test_an_interrupted_router_cell_stops_the_profile_across_a_resume",
                           mock.patch.object(rn.Runner, "_interrupted_cost_check", lambda runner, profile: None))

    def test_cost_before_counters_guard(self):
        self.assert_needed(RouterCostCodexReview, "test_a_valid_cost_survives_malformed_counters",
                           mock.patch.object(ct, "reported_cost", lambda value: None))

    def test_output_limit_guard(self):
        self.assert_needed(OutputLimitCover, "test_a_new_freeze_refuses_an_output_limit_below_the_schedule",
                           mock.patch.object(cm, "guard_output_limit", lambda doc, schedule, **k: None))

    def test_private_egress_guard(self):
        for patch in (mock.patch.object(rn.Runner, "private_egress_problem", lambda self, profile: None),
                      mock.patch.object(ct, "private_sets_approved", lambda record: True)):
            with self.subTest(patch=patch.attribute):
                self.assert_needed(PrivateEgress, "test_without_the_approval_every_live_cell_is_refused_before_sending",
                                   patch)

    def test_private_file_error_guard(self):
        real = cp.read_json
        self.assert_needed(PrivateFileErrors, "test_read_json_names_the_fault_not_the_content",
                           mock.patch.object(cp, "read_json", lambda path, sha=None, private=False: real(path, sha)))

    def test_run_key_totals_guard(self):
        real = cr.build_report

        def without(directory, *args, **kwargs):  # the report ignores run.json's key totals
            run_path = Path(directory) / "run.json"
            run = json.loads(run_path.read_text())
            stripped = {k: v for k, v in run.items() if not k.startswith("key_dimension_")}
            run_path.write_text(json.dumps(stripped))
            try:
                return real(directory, *args, **kwargs)
            finally:
                run_path.write_text(json.dumps(run))
        self.assert_needed(UnscoredDenominators, "test_total_failure_shows_zero_of_n",
                           mock.patch.object(cr, "build_report", without))

    def test_private_redaction_guard(self):
        self.assert_needed(PrivateRedaction, "test_a_provider_echo_never_reaches_the_evidence",
                           mock.patch.object(rn.PrivateText, "offending", lambda self, text: []),
                           mock.patch.object(rn.PrivateText, "strict_offending", lambda self, text, per_word=False:
                                             False))
        self.assert_needed(PrivateRedaction, "test_the_scanner_rules",
                           mock.patch.object(rn.PrivateText, "offending", lambda self, text: []))

    def test_private_case_detail_guard(self):
        self.assert_needed(PrivateAggregates,
                           "test_cells_carry_no_per_case_detail_and_the_report_keeps_its_intervals",
                           mock.patch.object(rn, "strip_case_detail", lambda cell: cell))

    def test_strict_provider_field_guard(self):
        self.assert_needed(PrivateRedactionStrict, "test_a_short_identifier_is_redacted",
                           mock.patch.object(rn.PrivateText, "strict_offending", lambda self, text, per_word=False:
                                             False))

    def test_private_run_id_guard(self):
        self.assert_needed(PrivateRunId, "test_a_run_id_with_a_private_word_refuses_before_any_call",
                           mock.patch.object(rn.Runner, "_check_private_run_id", lambda self, explicit=True: None))

    def test_git_environment_guard(self):
        self.assert_needed(RunnerReview, "test_a_work_tree_defined_only_by_git_environment_variables_refuses",
                           mock.patch.object(rn, "_env_work_tree", lambda env: None))
        if shutil.which("git") is not None:  # the core.worktree case is found by git itself
            self.assert_needed(RunnerReview, "test_a_work_tree_defined_only_by_git_environment_variables_refuses",
                               mock.patch.object(rn, "_git_toplevel", lambda directory, env: None))


if __name__ == "__main__":
    unittest.main(verbosity=1)
