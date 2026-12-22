#!/usr/bin/env python3
"""Synthetic tests for the OpenRouter provider of the model comparison harness.

No socket is opened and no provider is contacted: every HTTP request goes to an
in-memory fake opener, keys are short dummy strings, and the authorization
records a live test qualifies are written to a temporary folder. What this pins:

  * the manifest: an `openrouter` profile names a namespaced model (no `:` routing
    variant) and a `route` block whose provider slug is the maker's own (first
    party: `openai` for GPT, `deepseek` for DeepSeek, `xai` for `x-ai/...`), a
    base slug with no variant, region or tier; its price row names the same slug,
    provider and dated endpoint model;
  * the request: the pinned provider, the OpenAI Responses key set plus
    `provider: {only: [slug], allow_fallbacks: false, require_parameters: true,
    data_collection: "deny"}` (and `zdr: true` for a private task set), the
    router-metadata header on and OpenRouter's response cache off;
  * the identity check: the observed model must be the requested id or the
    endpoint's dated id, and the serving provider (the response's `provider`
    field and the router metadata's selected endpoint, each where present, at
    least one present, every attempt included) must be the pinned one; a non-
    standard service tier or a cache replay is a mismatch too; a mismatch is an
    unscored identity-mismatch that stops the profile;
  * the price sheet built from `GET /api/v1/models/<id>/endpoints`;
  * manifest-v4: GPT on `openai` and DeepSeek on `deepseek`, its worst case
    computed with comparison_runner._reservation_usd, the held-out condition.

`OpenRouterGuardRemoval` patches each guard out and shows the test pinning it fails.
"""
from __future__ import annotations

import contextlib
import copy
from datetime import datetime, timezone
import hashlib
import io
import json
import os
import random
import shutil
import math
import sys
import tempfile
import threading
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import test_model_comparison as base  # noqa: E402  (its fixtures; importing it isolates git config)
from test_model_comparison import (ENV, PERFECT, Fixture, HeaderHTTP, Temp, http_error, openai_doc,  # noqa: E402
                                   run_case)

import comparison_manifest as cm  # noqa: E402
import comparison_packet as cp  # noqa: E402
import comparison_runner as rn  # noqa: E402
import comparison_transports as ct  # noqa: E402
import openrouter_prices as op  # noqa: E402

V3_PATH = TOOLS / "comparison" / "manifest-v3.json"
V4_PATH = TOOLS / "comparison" / "manifest-v4.json"
V5_PATH = TOOLS / "comparison" / "manifest-v5.json"
V6_PATH = TOOLS / "comparison" / "manifest-v6.json"
V7_PATH = TOOLS / "comparison" / "manifest-v7.json"
SHEET_PATH = TOOLS / "comparison" / "prices-openrouter.json"
OR_ENV = {**ENV, "OPENROUTER_API_KEY": "test-openrouter"}

LUNA_ROUTE = {"only": "openai", "provider_name": "OpenAI",
              "observed_models": ["openai/gpt-6-luna", "openai/gpt-6-luna-20260922"]}
DEEPSEEK_ROUTE = {"only": "deepseek", "provider_name": "DeepSeek",
                  "observed_models": ["deepseek/deepseek-v4.1-flash-1017", "deepseek/deepseek-v4.1-flash-20261017"]}


GROK_ROUTE = {"only": "xai", "provider_name": "xAI",
              "observed_models": ["x-ai/grok-4.20", "x-ai/grok-4.20-20260309"]}


def or_profile(profile_id="or-luna", model="openai/gpt-6-luna", route=None, settings=None, row=None):
    return {"profile_id": profile_id, "provider": "openrouter", "model": model, "identity_status": "requested-alias",
            "adapter_profile": None, "route": copy.deepcopy(route or LUNA_ROUTE),
            "settings": settings or {"max_output_tokens": 2000, "reasoning_effort": "medium"},
            "price": {"sheet": "tools/comparison/prices-openrouter-test.json", "row": row or profile_id},
            "local": None, "notes": []}


def deepseek_profile():
    return or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", DEEPSEEK_ROUTE,
                      settings={"max_output_tokens": 2000})


def grok_profile(route=None):
    return or_profile("or-grok", "x-ai/grok-4.20", route or GROK_ROUTE, settings={"max_output_tokens": 2000})


SHEET = {"revision": "openrouter-test-1", "currency": "USD", "profiles": {
    "or-grok": {"model": "x-ai/grok-4.20", "provider_slug": "xai", "provider_name": "xAI",
                "endpoint_model": "x-ai/grok-4.20-20260309", "service_tier": None, "quantization": "unknown",
                "input_rate_per_mtok": 1.25, "output_rate_per_mtok": 2.5, "cache_write_rate_per_mtok": 1.25,
                "long_context": {"threshold_input_tokens": 199999, "input_rate_per_mtok": 2.5,
                                 "output_rate_per_mtok": 5.0}},
    "or-luna": {"model": "openai/gpt-6-luna", "provider_slug": "openai", "provider_name": "OpenAI",
                "endpoint_model": "openai/gpt-6-luna-20260922", "service_tier": None,
                "input_rate_per_mtok": 0.1, "output_rate_per_mtok": 0.5, "cache_write_rate_per_mtok": 0.125},
    "or-deepseek": {"model": "deepseek/deepseek-v4.1-flash-1017", "provider_slug": "deepseek",
                    "provider_name": "DeepSeek", "endpoint_model": "deepseek/deepseek-v4.1-flash-20261017",
                    "service_tier": None, "input_rate_per_mtok": 0.3, "output_rate_per_mtok": 1.2,
                    "cache_write_rate_per_mtok": 0.3}}}


def or_doc(text=PERFECT, *, model="openai/gpt-6-luna", provider="OpenAI", selected="OpenAI", tier="default",
           attempts=None, usage="default", status="completed"):
    """An OpenRouter Responses document: the OpenAI shape plus `provider`, `service_tier`, router metadata and
    usage.cost. `provider`, `selected` or `tier` None leaves that field out."""
    doc = openai_doc(text, model=model, status=status, usage=usage)
    doc["id"] = "gen-1794950717-synthetic"
    if usage == "default":
        doc["usage"].update(cost=0.001, is_byok=False)
    if provider is not None:
        doc["provider"] = provider
    if tier is not None:
        doc["service_tier"] = tier
    if selected is not None:
        doc["openrouter_metadata"] = {
            "requested": model, "strategy": "direct", "attempt": 1, "is_byok": False,
            "endpoints": {"total": 1, "available": [{"provider": selected, "model": model, "selected": True}]},
            "attempts": attempts if attempts is not None else [{"provider": selected, "model": model, "status": 200}]}
    return doc


# GET /api/v1/key for the run key, as the limits page documents it: a credit limit at the authorization's allowance
# ($10), no reset, and the workspace the owner's plugin statement names
KEY_INFO = {"data": {"label": "comparison-run", "limit": 10.0, "limit_remaining": 10.0, "limit_reset": None,
                     "include_byok_in_limit": False, "usage": 0, "is_free_tier": False, "workspace_id": "ws-test"}}


class ORHTTP(HeaderHTTP):
    """HeaderHTTP that also answers OpenRouter's current-key read (kept apart from the model requests)."""

    def __init__(self, respond, headers, key_info=None):
        super().__init__(respond, headers)
        self.key_info = copy.deepcopy(KEY_INFO) if key_info is None else key_info
        self.key_reads = []

    def open(self, request, timeout):
        if request.full_url == ct.OPENROUTER_KEY_ENDPOINT:
            self.key_reads.append({"method": request.get_method(), "data": request.data,
                                   "headers": {k.lower(): v for k, v in request.header_items()}})
            if isinstance(self.key_info, Exception):
                raise self.key_info
            return base.HeaderResponse(json.dumps(self.key_info).encode("utf-8"), {})
        return super().open(request, timeout)


class ORFixture(Fixture):
    """Fixture with an OpenRouter price sheet and fake opener."""

    def __init__(self, tmp: Path, *, profiles=None, sheet=None, respond=None, headers=None, key_info=None, **kwargs):
        self._sheet = sheet or SHEET
        name = "tools/comparison/prices-openrouter-test.json"
        target = tmp / "root" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self._sheet), encoding="utf-8")

        extra_edit = kwargs.pop("extra_edit", None)  # popped first: the closure below must still see it

        def edit(doc):
            doc["price_sheets"][name] = {"revision": self._sheet["revision"],
                                         "sha256": cp.lf_sha256(target.read_bytes())}
            if extra_edit:
                extra_edit(doc)
        super().__init__(tmp, profiles=profiles if profiles is not None else [or_profile()], edit=edit, **kwargs)
        self.http["openrouter"] = ORHTTP(respond or (lambda body: or_doc(model=body["model"])), headers or {},
                                         key_info)

    def options(self):
        return {**super().options(), "openrouter": {"opener": self.http["openrouter"]}}

    def runner(self, **kwargs):
        kwargs.setdefault("env", OR_ENV)
        return super().runner(**kwargs)


def build(test, **kwargs) -> ORFixture:
    return ORFixture(Path(tempfile.mkdtemp(dir=test.tmp)), **kwargs)


# --------------------------------------------------------------------------- manifest

class OpenRouterManifest(Temp):
    def refuses(self, profile, pattern):
        with self.assertRaisesRegex(cm.ManifestError, pattern):
            build(self, profiles=[profile])

    def test_a_first_party_route_freezes(self):
        fx = build(self, profiles=[or_profile(), deepseek_profile()])
        self.assertEqual([p["route"]["only"] for p in fx.manifest["profiles"]], ["openai", "deepseek"])

    def test_the_slug_must_be_the_models_own_namespace(self):
        self.refuses(or_profile(route={**LUNA_ROUTE, "only": "azure"}), "namespace")
        self.refuses(or_profile(route={**DEEPSEEK_ROUTE}, model="deepseek/deepseek-v4.1-flash-1017",
                                settings={"max_output_tokens": 2000}, row="or-luna"), "price row")

    def test_xai_models_pin_the_xai_slug(self):
        """xAI's models are `x-ai/...` and its own endpoints are tagged `xai`: that pair, and only that pair."""
        fx = build(self, profiles=[grok_profile(), or_profile()])
        self.assertEqual([p["route"]["only"] for p in fx.manifest["profiles"]], ["xai", "openai"])
        self.refuses(grok_profile({**GROK_ROUTE, "only": "x-ai"}), "provider slug of the maker of namespace 'x-ai'")
        self.refuses(grok_profile({**GROK_ROUTE, "only": "azure"}), "'xai', the provider slug of the maker")
        self.refuses(or_profile(route={**LUNA_ROUTE, "only": "xai"}), "the model's namespace 'openai'")
        for observed in (["x-ai/grok-4.20", "xai/grok-4.20-20260309"], ["x-ai/grok-4.20", "openai/grok-4.20"]):
            self.refuses(grok_profile({**GROK_ROUTE, "observed_models": observed}), "observed_models")
        for field, value in (("provider_slug", "x-ai"), ("provider_name", "xAI Corp"),
                             ("endpoint_model", "xai/grok-4.20-20260309")):
            sheet = copy.deepcopy(SHEET)
            sheet["profiles"]["or-grok"][field] = value
            with self.assertRaisesRegex(cm.ManifestError, "price row"):
                build(self, profiles=[grok_profile()], sheet=sheet)
        self.assertEqual(cm.openrouter_maker_slug("x-ai"), "xai")
        self.assertEqual([cm.openrouter_maker_slug(n) for n in ("openai", "deepseek")], ["openai", "deepseek"])
        self.assertIsNone(cm.openrouter_maker_slug("xai"))

    def test_a_reserved_slug_alias_is_no_model_namespace(self):
        """`xai` is the slug of `x-ai/...` only: a model id in the `xai` namespace refuses, at its own slug or any
        other, so the alias cannot pin a model the maker map does not name (GPT review of #194, F1)."""
        for slug in ("xai", "x-ai"):
            route = {"only": slug, "provider_name": "xAI", "observed_models": ["xai/grok-4.20"]}
            self.refuses(or_profile("or-grok", "xai/grok-4.20", route, settings={"max_output_tokens": 2000}),
                         "reserved")

    def test_a_variant_region_or_tier_slug_refuses(self):
        for slug in ("openai/flex", "openai/fast", "deepseek/fp8", "google-vertex/global", "OpenAI", ""):
            self.refuses(or_profile(route={**LUNA_ROUTE, "only": slug}), "base provider slug")

    def test_a_routing_variant_or_bare_model_id_refuses(self):
        for model in ("openai/gpt-6-luna:floor", "openai/gpt-6-luna:nitro", "openai/gpt-6-luna:online",
                      "x-ai/grok-4.20:online", "gpt-6-luna", "~openai/gpt-latest",
                      "openai/", "openai/gpt-6-luna/extra"):
            route = {**LUNA_ROUTE, "observed_models": [model]}
            self.refuses(or_profile(model=model, route=route), "namespaced model")
        route = {**LUNA_ROUTE, "only": "openrouter", "observed_models": ["openrouter/auto"]}
        self.refuses(or_profile(model="openrouter/auto", route=route), "router")

    def test_the_route_block_is_required_and_exact(self):
        profile = or_profile()
        del profile["route"]
        self.refuses(profile, "profile fields")
        self.refuses(or_profile(route={**LUNA_ROUTE, "zdr": True}), "route must hold exactly")
        arena = base.arena_profile()
        arena["route"] = copy.deepcopy(LUNA_ROUTE)
        with self.assertRaisesRegex(cm.ManifestError, "profile fields"):
            base.Fixture(Path(tempfile.mkdtemp(dir=self.tmp)), profiles=[arena])

    def test_data_collection_is_an_optional_route_field_deny_or_allow(self):
        settings = {"max_output_tokens": 2000}
        model = "deepseek/deepseek-v4.1-flash-1017"
        for value in ("deny", "allow"):
            fx = build(self, profiles=[or_profile("or-deepseek", model, {**DEEPSEEK_ROUTE, "data_collection": value},
                                                  settings=settings)])
            self.assertEqual(fx.manifest["profiles"][0]["route"]["data_collection"], value)
        for value in ("Allow", "", None, True, "zdr"):
            self.refuses(or_profile("or-deepseek", model, {**DEEPSEEK_ROUTE, "data_collection": value},
                                    settings=settings), "data_collection")
        self.assertEqual(cm.route_data_collection(DEEPSEEK_ROUTE), "deny")
        self.assertEqual(cm.route_data_collection({**DEEPSEEK_ROUTE, "data_collection": "allow"}), "allow")
        self.assertEqual(cm.route_data_collection({**DEEPSEEK_ROUTE, "data_collection": "bogus"}), "deny")

    def test_observed_models_start_with_the_requested_id_and_stay_in_its_namespace(self):
        self.refuses(or_profile(route={**LUNA_ROUTE, "observed_models": ["openai/gpt-6-luna-20260922"]}),
                     "observed_models")
        self.refuses(or_profile(route={**LUNA_ROUTE, "observed_models": ["openai/gpt-6-luna", "azure/gpt-6-luna"]}),
                     "observed_models")
        self.refuses(or_profile(route={**LUNA_ROUTE, "observed_models": ["openai/gpt-6-luna", "openai/gpt-6-luna"]}),
                     "observed_models")
        self.refuses(or_profile(route={**LUNA_ROUTE, "observed_models": ["openai/gpt-6-luna", "openai/gpt-6-sol"]}),
                     "price row")  # an id the listing does not name as the endpoint's model
        self.refuses(or_profile(route={**LUNA_ROUTE, "observed_models": ["openai/gpt-6-luna"]}), "price row")
        self.refuses(or_profile(route={**LUNA_ROUTE, "provider_name": "Open\nAI"}), "provider_name")

    def test_the_price_row_names_the_same_route(self):
        for field, value in (("provider_slug", "azure"), ("provider_name", "Azure"),
                             ("endpoint_model", "openai/gpt-6-luna-20990101"), ("service_tier", "flex"),
                             ("quantization", "fp8")):
            sheet = copy.deepcopy(SHEET)
            sheet["profiles"]["or-luna"][field] = value
            with self.assertRaisesRegex(cm.ManifestError, "price row"):
                build(self, sheet=sheet)


# --------------------------------------------------------------------------- request

class OpenRouterRequest(Temp):
    def call(self, respond=None, *, private=False, headers=None, settings=None, route=None, model="openai/gpt-6-luna"):
        http = HeaderHTTP(respond or (lambda body: or_doc(model=body["model"])), headers or {})
        transport = ct.openrouter_transport(model, settings or {"max_output_tokens": 2000, "reasoning_effort": "low"},
                                            route or LUNA_ROUTE, key="test-openrouter", timeout_s=30, opener=http,
                                            private_task_set=private)
        return transport, http

    def test_an_answer_from_another_model_nested_past_the_bound_is_a_mismatch(self):
        # Break test of fd17a8b (H2): a document refused for its depth still carries its top level's identity check
        other = {**or_doc(model="openai/gpt-6-sol"), "extra": base.nested(ct.MAX_JSON_DEPTH)}
        same = {**or_doc(model="openai/gpt-6-luna"), "extra": base.nested(ct.MAX_JSON_DEPTH)}
        for doc, identity in ((other, "mismatch"), (same, "exact")):
            with self.subTest(identity=identity):
                transport, _ = self.call(respond=lambda body, doc=doc: doc)
                with self.assertRaises(ct.TransportFailure) as caught:
                    transport("p")
                self.assertEqual((caught.exception.reason, str(caught.exception), caught.exception.identity),
                                 ("malformed-response", ct.TOO_DEEP, identity))

    def test_a_tool_counter_nested_past_the_bound_keeps_the_body_and_its_identity_check(self):
        # Break test of d4d926a (B2): the identity check a document refused for its depth still gets walked a usage
        # counter with a recursive helper, so one nested past about 335 containers (3.10) or 500 (3.15) raised
        # RecursionError out of the transport: the cell was a transport error and its paid body was lost. 700 deep
        # still parses through json.loads on every interpreter; the walk keeps its own stack now.
        for leaf, identity in (([], "exact"), ([1], "mismatch")):
            for key in ("server_tool_use", "web_search_requests"):
                with self.subTest(key=key, identity=identity):
                    counter = leaf
                    for _ in range(699):
                        counter = [counter]
                    doc = or_doc()
                    doc["usage"][key] = counter
                    transport, _ = self.call(respond=lambda body, doc=doc: doc)
                    with self.assertRaises(ct.TransportFailure) as caught:
                        transport("p")
                    failure = caught.exception
                    self.assertEqual((failure.reason, str(failure), failure.identity),
                                     ("malformed-response", ct.TOO_DEEP, identity))
                    self.assertEqual(sorted(failure.raw), ["unparsed_body", "unparsed_body_bytes"])

    def test_the_usage_walk_answers_as_before_on_shallow_documents(self):
        # Break test of d4d926a (B2): _nonzero and tool_use_problem keep their own stack now. On documents within the
        # bound they answer exactly as the recursive versions did (kept below as they were on d4d926a).
        def old_nonzero(value) -> bool:
            if value is None:
                return False
            if isinstance(value, dict):
                return any(old_nonzero(v) for v in value.values())
            if isinstance(value, list):
                return any(old_nonzero(v) for v in value)
            if type(value) in (int, float):
                return value != 0
            return True

        def old_tool_use_problem(doc):
            for item in doc.get("output") or []:
                kind = item.get("type") if isinstance(item, dict) else None
                if kind not in ct.PLAIN_OUTPUT_ITEMS:
                    return (f"the reply has a {ct._provider_token(kind)} output item (a tool or search the request "
                            "never asked for)")
            stack = [doc.get("usage")]
            while stack:
                node = stack.pop()
                if not isinstance(node, dict):
                    continue
                for key, value in node.items():
                    if type(key) is str and any(m in key for m in ct.TOOL_USAGE_MARKERS) and old_nonzero(value):
                        return (f"the reply's usage reports {ct._provider_token(key)} (a tool or search the request "
                                "never asked for)")
                    stack.append(value)
            return None

        rng = random.Random(291)
        leaves = (None, 0, 0.0, -0.0, 1, -3, 2.5, float("nan"), True, False, "", "x", "0", [], {})
        keys = ("a", "b", "server_tool_use", "server_tool_use_details", "web_search_requests", "tool_calls")

        def value(depth):
            if depth == 0 or rng.random() < 0.3:
                return copy.deepcopy(rng.choice(leaves))
            if rng.random() < 0.4:
                return [value(depth - 1) for _ in range(rng.randrange(4))]
            return {rng.choice(keys): value(depth - 1) for _ in range(rng.randrange(5))}
        for _ in range(3000):
            usage = value(rng.randrange(1, 8))
            output = [rng.choice(({"type": "message"}, {"type": "reasoning"}, {"type": "web_search_call"}, "x"))
                      for _ in range(rng.randrange(3) * (rng.random() < 0.3))]
            doc = {"usage": usage, "output": output}
            self.assertEqual(ct._nonzero(usage), old_nonzero(usage), usage)
            self.assertEqual(ct.tool_use_problem(doc), old_tool_use_problem(doc), doc)

    def test_every_identity_check_of_a_document_refused_for_its_depth_walks_it_without_recursion(self):
        # Break test of d4d926a (B2): each HTTP transport whose document refused for its depth still gets an identity
        # check (_identify_too_deep), with a value 20000 containers deep under each key that check reads: the top level
        # of the document, its usage, and OpenRouter's router metadata. No recursive walk reaches that on any
        # interpreter. json.loads cannot take such a body on every one, so the transports' own json.loads is given
        # the document instead; the rest of the call is the transports' own.
        def chain(depth, leaf):
            value = leaf
            for _ in range(depth - 1):
                value = [value]
            return value
        zero, one = chain(20000, []), chain(20000, [1])
        marked = 0  # a chain of tool counters: a walk that started again at each of them would be quadratic
        for _ in range(2000):
            marked = {"server_tool_use": marked}
        markers = ("server_tool_use", "server_tool_use_details", "web_search_requests")
        luna = {"max_output_tokens": 10}
        transports = (
            ("openai", base.openai_doc(model="gpt-6-luna"), lambda http: ct.openai_transport(
                "gpt-6-luna", luna, key="k", timeout_s=1, opener=http)),
            ("arena", base.openai_doc(model="gpt-6-luna"), lambda http: ct.arena_transport(
                "gpt-6-luna", luna, key="k", timeout_s=1, opener=http)),
            ("arena-router", base.probe_as("arena-router"), lambda http: ct.arena_router_transport(
                "coding-router-preview", "arena-router", {"max_output_tokens": 16000, "reasoning_effort": "medium"},
                key="k", timeout_s=1, opener=http)),
            ("openrouter", or_doc(), lambda http: ct.openrouter_transport(
                "openai/gpt-6-luna", {"max_output_tokens": 2000, "reasoning_effort": "low"}, LUNA_ROUTE, key="k",
                timeout_s=1, opener=http)))

        def cases(name, doc):
            # (where, the answer, whether the check must find a mismatch there)
            for key in set(doc) | {"model", "provider", "output", "usage", "service_tier", "openrouter_metadata"}:
                for deep in (zero, one):
                    yield key, {**doc, key: deep}, key == "model"
            for key in set(doc.get("usage") or {}) | set(markers):
                for deep in (zero, one, marked):
                    yield (f"usage.{key}", {**doc, "usage": {**(doc.get("usage") or {}), key: deep}},
                           name == "openrouter" and key in markers and deep is one)
            meta = doc.get("openrouter_metadata")
            if isinstance(meta, dict):
                for key in set(meta) | {"endpoints", "attempts", "attempt", "is_byok", "pipeline"}:
                    for deep in (zero, one):
                        yield f"openrouter_metadata.{key}", {**doc, "openrouter_metadata": {**meta, key: deep}}, False
                yield "openrouter_metadata.endpoints.available", {
                    **doc, "openrouter_metadata": {**meta, "endpoints": {**meta["endpoints"], "available": one}}}, False
        count = 0
        for name, doc, build in transports:
            for where, answer, mismatch in cases(name, doc):
                count += 1
                with self.subTest(name=name, where=where):
                    loads = types.SimpleNamespace(dumps=json.dumps, loads=lambda text, answer=answer: answer)
                    with mock.patch.object(ct, "json", loads), \
                            mock.patch.object(ct, "_nonzero", wraps=ct._nonzero) as walk, \
                            self.assertRaises(ct.TransportFailure) as caught:
                        build(base.RawBody(b"{}"))("p")
                    failure = caught.exception
                    self.assertEqual((failure.reason, str(failure)), ("malformed-response", ct.TOO_DEEP))
                    self.assertEqual(sorted(failure.raw), ["unparsed_body", "unparsed_body_bytes"])
                    self.assertIn(failure.identity, ("exact", "dated", "mismatch"))
                    if mismatch:
                        self.assertEqual(failure.identity, "mismatch")
                    elif name != "openrouter":  # these read only the top-level model
                        self.assertEqual(failure.identity, "exact")
                    self.assertLessEqual(walk.call_count, len(markers) + 1)
        self.assertGreater(count, 100)

    def test_the_request_is_pinned(self):
        transport, http = self.call()
        result = transport("prompt text")
        self.assertEqual(result.identity, "exact")
        request = http.requests[0]
        self.assertEqual(request["url"], "https://openrouter.ai/api/v1/responses")
        self.assertEqual(request["body"], {
            "model": "openai/gpt-6-luna", "input": "prompt text", "max_output_tokens": 2000, "store": False,
            "reasoning": {"effort": "low"}, "service_tier": "default",
            "provider": {"only": ["openai"], "allow_fallbacks": False, "require_parameters": True,
                         "data_collection": "deny"},
            "plugins": [{"id": "web", "enabled": False}, {"id": "response-healing", "enabled": False}]})
        headers = request["headers"]
        self.assertEqual(headers["authorization"], "Bearer test-openrouter")
        self.assertEqual(headers.get("x-openrouter-metadata"), "enabled")
        self.assertEqual(headers.get("x-openrouter-cache"), "false")
        self.assertEqual(headers["user-agent"], ct.USER_AGENT)
        self.assertNotIn("http-referer", headers)
        self.assertNotIn("x-title", headers)
        self.assertNotIn("x-openrouter-title", headers)

    def test_a_private_task_set_adds_zdr(self):
        transport, http = self.call(private=True)
        transport("prompt text")
        self.assertEqual(http.requests[0]["body"]["provider"], {
            "only": ["openai"], "allow_fallbacks": False, "require_parameters": True, "data_collection": "deny",
            "zdr": True})

    def test_deepseek_is_pinned_to_deepseek(self):
        transport, http = self.call(model="deepseek/deepseek-v4.1-flash-1017", route=DEEPSEEK_ROUTE,
                                    settings={"max_output_tokens": 2000},
                                    respond=lambda body: or_doc(model=body["model"], provider="DeepSeek",
                                                                selected="DeepSeek"))
        self.assertEqual(transport("p").identity, "exact")
        body = http.requests[0]["body"]
        self.assertEqual(body["provider"]["only"], ["deepseek"])
        self.assertNotIn("reasoning", body)

    def test_grok_is_pinned_to_xai(self):
        transport, http = self.call(model="x-ai/grok-4.20", route=GROK_ROUTE, settings={"max_output_tokens": 2000},
                                    respond=lambda body: or_doc(model="x-ai/grok-4.20-20260309", provider="xAI",
                                                                selected="xAI"))
        self.assertEqual(transport("p").identity, "dated")
        self.assertEqual(http.requests[0]["body"]["provider"]["only"], ["xai"])
        for route in ({**GROK_ROUTE, "only": "x-ai"}, {**GROK_ROUTE, "only": "xai/zdr"}):
            with self.assertRaises(ct.TransportFailure) as caught:
                ct.openrouter_transport("x-ai/grok-4.20", {"max_output_tokens": 10}, route, key="k", timeout_s=5,
                                        opener=base.NoNetwork())
            self.assertEqual(caught.exception.reason, "route")
        # the reserved alias as a model namespace (GPT review of #194, F1): refused before anything is sent
        route = {"only": "xai", "provider_name": "xAI", "observed_models": ["xai/grok-4.20"]}
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.openrouter_transport("xai/grok-4.20", {"max_output_tokens": 10}, route, key="k", timeout_s=5,
                                    opener=base.NoNetwork())
        self.assertEqual(caught.exception.reason, "route")
        self.assertIn("reserved", str(caught.exception))

    def test_no_setting_can_request_web_search(self):
        """The body is a fixed key set: plugins, tools or web search as a setting refuse before sending. This does not
        rule out an account or workspace default, so the price reader still refuses a nonzero web_search price."""
        self.assertFalse(hasattr(op, "NEVER_REQUESTED"))
        self.assertIn("web_search", op.ADDITIVE_FEES)
        transport, http = self.call()
        transport("prompt text")
        body = http.requests[0]["body"]
        self.assertFalse({"tools", "web_search_options", "tool_choice"} & set(body))
        # the documented per-request disable of a default plugin, for each documented plugin id, on every request
        self.assertEqual(body["plugins"], [{"id": "web", "enabled": False}, {"id": "response-healing", "enabled": False}])
        self.assertEqual(ct.OPENROUTER_PLUGIN_IDS, ("web", "response-healing"))
        for extra in ({"plugins": [{"id": "web"}]}, {"tools": [{"type": "web_search"}]},
                      {"web_search_options": {}}):
            with self.assertRaises(ct.TransportFailure, msg=str(extra)) as caught:
                ct.openrouter_transport("openai/gpt-6-luna", {"max_output_tokens": 2000, **extra}, LUNA_ROUTE,
                                        key="k", timeout_s=5, opener=base.NoNetwork())("p")
            self.assertFalse(caught.exception.sent, msg=str(extra))

    def test_an_undeclared_setting_or_bad_route_refuses_before_sending(self):
        with self.assertRaises(ct.TransportFailure) as caught:
            self.call(settings={"max_output_tokens": 2000, "temperature": 0})[0]("p")
        self.assertEqual((caught.exception.reason, caught.exception.sent), ("undeclared-setting", False))
        for route in ({**LUNA_ROUTE, "only": "azure"}, {**LUNA_ROUTE, "only": "openai/flex"}, None):
            with self.assertRaises(ct.TransportFailure) as caught:
                ct.openrouter_transport("openai/gpt-6-luna", {"max_output_tokens": 10}, route or {}, key="k",
                                        timeout_s=5, opener=base.NoNetwork())
            self.assertEqual(caught.exception.reason, "route")

    def test_usage_cost_and_cache_writes_are_recorded(self):
        doc = or_doc()
        doc["usage"]["input_tokens_details"]["cache_write_tokens"] = 8000
        transport, _ = self.call(lambda body: doc)
        result = transport("p")
        self.assertEqual(result.usage_extra, {"cache_write_input_tokens": 8000, "provider_reported_cost_usd": 0.001})
        self.assertEqual(result.fingerprint["response_id"], "gen-1794950717-synthetic")
        self.assertEqual(result.fingerprint["service_tier"], "default")


# --------------------------------------------------------------------------- identity

class OpenRouterIdentity(Temp):
    def identity(self, doc, headers=None):
        http = HeaderHTTP(lambda body: doc, headers or {})
        transport = ct.openrouter_transport("openai/gpt-6-luna", {"max_output_tokens": 2000}, LUNA_ROUTE,
                                            key="k", timeout_s=5, opener=http)
        try:
            return transport("p").identity, None
        except ct.TransportFailure as failure:
            return failure.identity, failure

    def assert_mismatch(self, doc, headers=None, words=""):
        identity, failure = self.identity(doc, headers)
        self.assertEqual(identity, "mismatch")
        self.assertEqual((failure.reason, failure.status, failure.sent), ("identity-mismatch", "completed", True))
        self.assertIsNotNone(failure.counters)
        self.assertIn(words, str(failure))

    def test_the_requested_id_or_the_endpoint_dated_id_answers(self):
        self.assertEqual(self.identity(or_doc())[0], "exact")
        self.assertEqual(self.identity(or_doc(model="openai/gpt-6-luna-20260922"))[0], "dated")

    def test_a_mismatch_message_names_the_observed_model(self):
        _, failure = self.identity(or_doc(model="openai/gpt-6.1-sol"))
        self.assertIn("observed model openai/gpt-6.1-sol is neither", str(failure))

    def test_another_model_or_an_unlisted_snapshot_is_a_mismatch(self):
        for model in ("openai/gpt-6.1-sol", "openai/gpt-6-luna-20990101", "gpt-6-luna", "openai/gpt-6-luna:floor",
                      None):
            self.assert_mismatch(or_doc(model=model), words="observed model")

    def test_the_router_metadata_is_required_and_the_provider_field_optional(self):
        self.assertEqual(self.identity(or_doc(provider=None))[0], "exact")
        self.assert_mismatch(or_doc(selected=None), words="no router metadata")

    def test_no_provider_report_is_a_mismatch(self):
        self.assert_mismatch(or_doc(provider=None, selected=None), words="serving provider")

    def test_malformed_metadata_is_a_mismatch_not_a_crash(self):
        for endpoints in ([{"provider": "OpenAI", "selected": True}], "x", True, 3, None):
            doc = or_doc()
            doc["openrouter_metadata"]["endpoints"] = endpoints
            self.assert_mismatch(doc, words="lists no endpoints")

    def test_a_selected_endpoint_of_another_provider_is_a_mismatch_even_with_clean_attempts(self):
        doc = or_doc(provider=None, attempts=[{"provider": "OpenAI", "model": "openai/gpt-6-luna", "status": 200}])
        doc["openrouter_metadata"]["endpoints"]["available"][0]["provider"] = "Azure"
        self.assert_mismatch(doc, words="selected endpoint is Azure")
        doc = or_doc()
        doc["openrouter_metadata"]["endpoints"]["available"][0]["selected"] = 1
        self.assert_mismatch(doc, words="0 endpoints as selected")

    def test_a_pipeline_stage_byok_or_retry_is_a_mismatch(self):
        for field, value, words in (("pipeline", [{"type": "context_compression"}], "pipeline"),
                                    ("is_byok", True, "bring-your-own-key"), ("attempt", 2, "retried"),
                                    ("attempt", True, "retried")):
            doc = or_doc()
            doc["openrouter_metadata"][field] = value
            self.assert_mismatch(doc, words=words)
        doc = or_doc()
        doc["openrouter_metadata"]["pipeline"] = []
        self.assertEqual(self.identity(doc)[0], "exact")

    def test_another_provider_is_a_mismatch(self):
        self.assert_mismatch(or_doc(provider="Azure", selected=None), words="serving provider")
        self.assert_mismatch(or_doc(provider=None, selected="Azure"), words="serving provider")
        self.assert_mismatch(or_doc(provider="OpenAI", selected="Azure"), words="serving provider")
        self.assert_mismatch(or_doc(provider="openai"), words="serving provider")  # a slug is not the name

    def test_a_fallback_attempt_or_a_second_selected_endpoint_is_a_mismatch(self):
        attempts = [{"provider": "Azure", "model": "openai/gpt-6-luna", "status": 429},
                    {"provider": "OpenAI", "model": "openai/gpt-6-luna", "status": 200}]
        self.assert_mismatch(or_doc(attempts=attempts), words="serving provider")
        doc = or_doc()
        doc["openrouter_metadata"]["endpoints"]["available"].append(
            {"provider": "OpenAI", "model": "openai/gpt-6-luna", "selected": True})
        self.assert_mismatch(doc, words="serving provider")
        doc = or_doc()
        doc["openrouter_metadata"]["endpoints"]["available"][0]["selected"] = False
        self.assert_mismatch(doc, words="serving provider")
        doc = or_doc(provider=None)
        doc["openrouter_metadata"] = "not an object"
        self.assert_mismatch(doc, words="serving provider")

    def test_a_non_standard_tier_is_a_mismatch(self):
        for tier in ("flex", "priority", "fast", "ultrafast", 7):
            self.assert_mismatch(or_doc(tier=tier), words="service tier")
        self.assertEqual(self.identity(or_doc(tier="standard"))[0], "exact")
        self.assertEqual(self.identity(or_doc(tier=None))[0], "exact")

    def test_a_cache_replay_is_a_mismatch(self):
        for status in ("HIT", "hit", "HIT ", " Hit"):
            self.assert_mismatch(or_doc(), headers={"x-openrouter-cache-status": status}, words="cache")
        self.assertEqual(self.identity(or_doc(), headers={"x-openrouter-cache-status": "MISS"})[0], "exact")

    def test_a_search_or_tool_use_in_the_reply_is_a_mismatch(self):
        """The request never asks for search, but an account or workspace default can turn it on, and the price row
        does not bound its charge. A reply that shows a tool or search is not a normal result: an output item other
        than a message or reasoning (the live replies show only those two), or a nonzero web-search or server-tool
        counter in usage (OpenRouter documents usage.server_tool_use_details.web_search_requests; not verified against
        a live search reply, so any usage key naming web_search or server_tool counts), stops the profile unscored."""
        def with_item(kind):
            doc = or_doc()
            doc["output"].insert(0, {"type": kind, "id": "ws_1", "status": "completed"})
            return doc
        for kind in ("web_search_call", "function_call", "file_search_call", "mcp_call", None):
            self.assert_mismatch(with_item(kind), words="output item")
        for usage in ({"server_tool_use_details": {"web_search_requests": 2, "tool_calls_requested": 2,
                                                   "tool_calls_executed": 2}},  # the documented shape
                      {"server_tool_use_details": {"tool_calls_executed": 1}},
                      {"server_tool_use": {"web_search_requests": 1}}, {"web_search_requests": 2},
                      {"tool_usage": {"web_search": 1}}, {"server_tool_use": {"web_search_requests": True}},
                      {"server_tool_use": "x"}):
            doc = or_doc()
            doc["usage"].update(usage)
            self.assert_mismatch(doc, words="usage")
        for usage in ({"server_tool_use": {"web_search_requests": 0}}, {"web_search_requests": 0}, {"server_tool_use": {}},
                      {"server_tool_use": None}):
            doc = or_doc()
            doc["usage"].update(usage)
            self.assertEqual(self.identity(doc)[0], "exact", msg=str(usage))
        doc = or_doc()
        doc["output"].insert(0, {"type": "reasoning", "id": "rs_1", "summary": []})
        self.assertEqual(self.identity(doc)[0], "exact")

    def test_a_failed_answer_still_carries_the_identity(self):
        identity, failure = self.identity(or_doc(provider="Azure", selected=None, status="incomplete"))
        self.assertEqual((failure.reason, identity), ("truncated", "mismatch"))


# --------------------------------------------------------------------------- runner

class OpenRouterRun(Temp):
    def test_a_live_run_completes_every_cell_with_gateway_identity(self):
        fx = build(self, profiles=[or_profile(), deepseek_profile()],
                   respond=lambda body: or_doc(model=body["model"],
                                               provider="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI",
                                               selected="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI"))
        fx.runner().run()
        cells = fx.cells()
        self.assertEqual(len(cells), 20)
        self.assertTrue(all(c["status"] == "completed" and c["reason_code"] is None for c in cells), cells[0])
        self.assertEqual({c["identity_source"] for c in cells}, {"gateway"})
        self.assertEqual({c["identity_check"] for c in cells}, {"exact"})
        self.assertEqual({c["provider_reported_cost_usd"] for c in cells}, {0.001})
        self.assertEqual(len(fx.http["openrouter"].requests), 20)
        self.assertTrue(all(r["url"] == ct.OPENROUTER_ENDPOINT for r in fx.http["openrouter"].requests))

    def test_an_answer_with_a_tool_counter_nested_past_the_bound_is_kept_with_its_identity(self):
        # Break test of d4d926a (B2): through the runner, the cell of an answer whose tool counter nests 700 deep was
        # "transport raised RecursionError" with no raw file. It is a malformed response now, sent, its reservation
        # kept, its paid body in the private raw file, and its identity checked; the profile stops at it.
        def respond(body):
            doc = or_doc(model=body["model"])
            doc["usage"]["server_tool_use"] = base.nested(700)
            return doc
        fx = build(self, profiles=[or_profile()], respond=respond)
        fx.runner().run()
        cells = sorted(fx.cells(), key=lambda c: c["sequence"])
        first, rest = cells[0], cells[1:]
        self.assertEqual((first["status"], first["reason_code"], first["reason"], first["sent"]),
                         ("failed", "malformed-response", ct.TOO_DEEP, True))
        self.assertEqual(first["spend"]["basis"], "reservation-kept-usage-unknown")
        self.assertEqual((first["identity_check"], first["observed_model"]), ("exact", "openai/gpt-6-luna"))
        raws = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(fx.private.rglob("raw/*.json"))]
        self.assertEqual([sorted(r["response"]) for r in raws], [["unparsed_body", "unparsed_body_bytes"]])
        self.assertTrue(rest and all(c["status"] == "refused" and not c["sent"] for c in rest))
        self.assertEqual(len(fx.http["openrouter"].requests), 1)

    def test_a_reported_cost_above_the_list_charge_settles_at_it_and_stops_the_profile(self):
        """A charge the row does not bound (a plugin an administrator enforces, say) shows as usage.cost above the
        list-rate charge: the ledger settles at the reported figure and the profile stops (GPT round 4 of #195)."""
        def respond(body):
            doc = or_doc(model=body["model"])
            doc["usage"]["cost"] = 0.00825  # list: 9000 x 0.1 + 700 x 0.5 per Mtok = $0.00125; plus $0.007 of search
            return doc
        fx = build(self, profiles=[or_profile()], respond=respond)
        fx.runner().run()
        cells = fx.cells()
        sent = [c for c in cells if c["sent"]]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["spend"]["usd"], 0.00825)
        self.assertEqual(sent[0]["spend"]["basis"], "provider-reported-over-list")
        self.assertEqual(sent[0]["provider_cost_check"], "over-list")
        self.assertEqual(sent[0]["reason_code"], "provider-cost-over-list")
        self.assertIsNone(sent[0]["score"])
        refused = [c for c in cells if not c["sent"]]
        self.assertTrue(refused and all(c["reason_code"] == "provider-stopped" for c in refused))
        self.assertIn("provider-cost-over-list", refused[0]["reason"])  # stopped at provider scope (round 7)

    def test_a_reported_cost_within_rounding_of_the_list_charge_is_ordinary(self):
        def respond(body):
            doc = or_doc(model=body["model"])
            doc["usage"]["cost"] = 0.00125 + 5e-7  # within the tolerance of the $0.00125 list charge
            return doc
        fx = build(self, profiles=[or_profile()], respond=respond)
        fx.runner().run()
        cells = fx.cells()
        self.assertTrue(all(c["status"] == "completed" and c["reason_code"] is None for c in cells), cells[0])
        self.assertEqual({c["spend"]["basis"] for c in cells}, {"observed"})
        self.assertEqual({c["provider_cost_check"] for c in cells}, {None})

    def test_a_live_openrouter_cell_needs_the_plugin_statement(self):
        """The owner states that no plugin default (enforced or not) is on in the run key's workspace: the request
        disables only the documented plugin ids, and no API reads the settings (GPT round 5 of #195)."""
        fx = build(self, profiles=[or_profile()])
        record = json.loads((fx.auth_dir / "openrouter.json").read_text(encoding="utf-8"))
        del record[ct.PLUGIN_FREE_FIELD]
        (fx.auth_dir / "openrouter.json").write_text(json.dumps(record), encoding="utf-8")
        fx.runner().run()
        cells = fx.cells()
        self.assertFalse(any(c["sent"] for c in cells))
        self.assertIn(ct.PLUGIN_FREE_FIELD, cells[0]["reason"])

    def test_the_plugin_statement_names_a_workspace_and_is_run_scoped(self):
        fx = build(self, profiles=[or_profile()])
        record = json.loads((fx.auth_dir / "openrouter.json").read_text(encoding="utf-8"))
        now = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
        kwargs = dict(manifest_sha256=fx.manifest["manifest_sha256"], profile_id="or-luna", endpoint=None, now=now)
        field = ct.PLUGIN_FREE_FIELD

        def statement(**change):
            return {**record, field: {"workspace_id": "ws-test", "checked_at": "2026-11-28T06:00:00Z", **change}}
        ct.guard_authorization("openrouter", statement(), **kwargs)
        ct.guard_authorization("openrouter", statement(checked_at="2026-11-27T12:00:00Z"), **kwargs)  # 24 h exactly
        ct.guard_authorization("openrouter", statement(checked_at="2026-11-28T12:00:00Z"), **kwargs)  # = now
        missing = {k: v for k, v in record.items() if k != field}
        for bad in (missing, {**record, field: None}, {**record, field: "2026-11-28T06:00:00Z"},
                    {**record, field: {"workspace_id": "ws-test"}},
                    {**record, field: {"workspace_id": "ws-test", "checked_at": "2026-11-28T06:00:00Z", "x": 1}},
                    statement(workspace_id=""), statement(workspace_id=7), statement(workspace_id="ws test\n"),
                    statement(checked_at="2026-11-27T11:59:59Z"),   # more than 24 h before now
                    statement(checked_at="2026-11-28T12:00:01Z"),   # after now
                    statement(checked_at="yesterday"), statement(checked_at=None)):
            with self.assertRaises(ct.TransportFailure, msg=str(bad.get(field, "missing"))) as caught:
                ct.guard_authorization("openrouter", bad, **kwargs)
            self.assertEqual(caught.exception.reason, "authorization")
            self.assertIn(field, str(caught.exception))
        # the statement is OpenRouter's alone: another provider's record may not carry it
        other = {**statement(), "provider": "openai", "endpoint": ct.ENDPOINTS["openai"]}
        with self.assertRaisesRegex(ct.TransportFailure, field):
            ct.guard_authorization("openai", other, **kwargs)
        self.assertFalse(hasattr(ct, "ENFORCED_PLUGINS_FIELD"))

    def test_the_run_key_is_read_once_with_no_body_and_binds_the_run(self):
        fx = build(self, profiles=[or_profile(), deepseek_profile()],
                   respond=lambda body: or_doc(model=body["model"],
                                               provider="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI",
                                               selected="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI"))
        fx.runner().run()
        reads = fx.http["openrouter"].key_reads
        self.assertEqual(len(reads), 1)
        self.assertEqual((reads[0]["method"], reads[0]["data"]), ("GET", None))
        self.assertEqual(reads[0]["headers"]["authorization"], "Bearer test-openrouter")
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))

    def test_the_run_key_must_carry_a_credit_limit_within_the_allowance_in_the_stated_workspace(self):
        """The provider-side credit limit is a backstop (GPT rounds 5-6 of #195): the run key's own limit must be set,
        never reset, be no higher than the authorization's spend allowance ($10 here), and the key must belong to the
        workspace the plugin statement names when the key read reports one."""
        def with_(**change):
            info = copy.deepcopy(KEY_INFO)
            info["data"].update(change)
            return info
        no_workspace = copy.deepcopy(KEY_INFO)
        del no_workspace["data"]["workspace_id"]
        cases = [
            (with_(limit=None, limit_remaining=None), "credit limit"),
            (with_(limit=25.0), "credit limit"),
            (with_(limit=0), "credit limit"),
            (with_(limit=True), "credit limit"),
            (with_(limit_reset="daily"), "resets"),
            (with_(workspace_id="ws-other"), "workspace"),
            (with_(workspace_id=7), "workspace"),
            ({"data": "x"}, "current-key"),
            ({"nope": {}}, "current-key"),
            (http_error(401), "current-key"),
        ]
        for info, words in cases:
            with self.subTest(words=words, info=str(info)[:80]):
                fx = build(self, profiles=[or_profile()], key_info=info)
                fx.runner().run()
                cells = fx.cells()
                self.assertFalse(any(c["sent"] for c in cells))
                self.assertEqual(cells[0]["reason_code"], "live-preconditions")
                self.assertIn(words, cells[0]["reason"])
                self.assertNotIn("test-openrouter", json.dumps(cells))
        fx = build(self, profiles=[or_profile()], key_info=with_(limit=10.0, limit_remaining=3.0))
        fx.runner().run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))
        # a key read that reports no workspace: a public set runs (the limit is stated), a private set refuses
        fx = build(self, profiles=[or_profile()], key_info=no_workspace)
        fx.runner().run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))

    def test_the_key_is_checked_against_the_record_charged_at_the_reservation(self):
        """#196 charges a cell against the record read and checked again at the reservation; the run key's limit and
        workspace are checked against that same record, so an allowance lowered below the key's limit after the
        cell's checks refuses rather than leaving the provider-side cap above it (merge of #196 into #195)."""
        fx = build(self, profiles=[or_profile()])
        runner = fx.runner()
        real = runner.authorized_record
        calls = {"n": 0}

        def authorized_record(profile, now):
            record = real(profile, now)
            calls["n"] += 1
            return {**record, "spend_allowance_usd": 5.0} if calls["n"] == 2 else record  # 2nd read: the reservation
        runner.authorized_record = authorized_record
        runner.run()
        cells = fx.cells()
        self.assertFalse(cells[0]["sent"])
        self.assertEqual(cells[0]["reason_code"], "live-preconditions")
        self.assertIn("no longer passed at the reservation", cells[0]["reason"])
        self.assertIn("credit limit", cells[0]["reason"])
        self.assertEqual(len(fx.http["openrouter"].key_reads), 1)  # the key read is cached for the run

    def test_a_key_read_without_a_workspace_refuses_a_private_set(self):
        no_workspace = copy.deepcopy(KEY_INFO)
        del no_workspace["data"]["workspace_id"]
        problems = ct.openrouter_key_problems(no_workspace["data"], {"spend_allowance_usd": 10.0,
                                                                     ct.PLUGIN_FREE_FIELD: {"workspace_id": "ws-test"}},
                                              private_task_set=True)
        self.assertTrue(any("workspace" in p for p in problems), problems)
        self.assertEqual(ct.openrouter_key_problems(no_workspace["data"], {"spend_allowance_usd": 10.0,
                                                                           ct.PLUGIN_FREE_FIELD: {"workspace_id":
                                                                                                  "ws-test"}},
                                                    private_task_set=False), [])

    # -- the shared allowance (GPT round 7 of #195)

    @staticmethod
    def over_list(body):
        doc = or_doc(model=body["model"], provider="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI",
                     selected="DeepSeek" if body["model"].startswith("deepseek") else "OpenAI")
        doc["usage"]["cost"] = 0.5  # far above any reservation: a charge the row does not bound
        return doc

    def ledger_events(self, fx):
        files = list((fx.private / rn.LEDGER_DIR).glob("openrouter-*.jsonl"))
        self.assertEqual(len(files), 1, files)
        return [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]

    def test_a_charge_journaled_but_not_settled_is_reconciled_before_the_next_admission(self):
        """The end is journaled before the ledger settles it. A stop between the two left the shared ledger at the
        smaller reservation; the next reservation against the authorization, from any run, now settles it from the
        journaled end first (GPT round 7 of #195, F1)."""
        fx = build(self, profiles=[or_profile()], respond=self.over_list)
        with mock.patch.object(rn.AuthorizationLedger, "settle", side_effect=SystemExit("killed between writes")):
            with self.assertRaises(SystemExit):
                fx.runner(run_id="mc-run-a").run()
        events = self.ledger_events(fx)
        self.assertEqual([e["event"] for e in events], ["reserve"])
        reserved = events[0]["usd"]
        self.assertLess(reserved, 0.5)
        self.assertLess(rn.AuthorizationLedger.totals(events)["usd"], 0.5)  # understated before reconciliation
        # another run against the same authorization: its first reservation reconciles run a's cell first, and the
        # over-list charge also puts a hold on the allowance (GPT round 8 of #195, F3), so nothing of run b is sent
        fx.http["openrouter"].respond = lambda body: or_doc(model=body["model"])
        fx.runner(run_id="mc-run-b").run()
        events = self.ledger_events(fx)
        settles = [e for e in events if e["event"] == "settle" and e["run_id"] == "mc-run-a"]
        self.assertEqual(len(settles), 1)
        self.assertEqual((settles[0]["usd"], settles[0]["nonce"]), (0.5, events[0]["nonce"]))
        self.assertTrue(settles[0].get("reconciled"))
        self.assertEqual([e["event"] for e in events], ["reserve", "settle"])
        self.assertEqual(settles[0]["hold"], "over-list")  # the hold is in the settle record (round 9)
        self.assertFalse(any(c["sent"] for c in fx.cells()))
        # idempotent: a second reconciliation writes nothing more for run a
        fx.evidence = fx.evidence.parent / "evidence-c"  # a third run needs evidence of its own
        fx.runner(run_id="mc-run-c").run()
        self.assertEqual(len([e for e in self.ledger_events(fx)
                              if e["event"] == "settle" and e["run_id"] == "mc-run-a"]), 1)

    def crash_mid_call(self, fx, run_id, **kwargs):
        """A run killed while its first call is in flight: the reserve and the journaled start exist, no end."""
        def factory(profile):
            def call(prompt):
                raise SystemExit("killed mid-call")
            return call
        with self.assertRaises(SystemExit):
            fx.runner(run_id=run_id, transport_factory=factory, **kwargs).run()

    def test_a_reservation_is_settled_only_from_the_end_of_the_start_that_carries_its_charge(self):
        """The ledger's reserve is bound to the journaled start by its nonce and the authorization's identity. A later
        incarnation of the same run id (its directory removed and the run started again) has other starts, so its
        ends never settle the old reservation, which stays charged in full (GPT round 8 of #195, F1)."""
        fx = build(self, profiles=[or_profile()])
        self.crash_mid_call(fx, "mc-run-a")
        old = self.ledger_events(fx)
        self.assertEqual([e["event"] for e in old], ["reserve"])
        start = next(e for e in rn.Journal(fx.private / "mc-run-a" / "journal.jsonl").events if e["event"] == "start")
        self.assertEqual(start["charge"], {"nonce": old[0]["nonce"], "provider": "openrouter",
                                           "manifest_sha256": fx.manifest["manifest_sha256"],
                                           "approved_at": "2026-01-01T00:00:00Z"})
        shutil.rmtree(fx.private / "mc-run-a")
        fx.runner(run_id="mc-run-a").run()  # the same run id again: same cell ids, new starts
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))
        events = self.ledger_events(fx)
        self.assertFalse([e for e in events if e.get("nonce") == old[0]["nonce"] and e["event"] == "settle"])
        totals = rn.AuthorizationLedger.totals(events)
        self.assertEqual(totals["calls"], 11)  # the old reservation still counts in full
        new = sum(e["usd"] for e in events if e["event"] == "settle")
        self.assertAlmostEqual(totals["usd"], old[0]["usd"] + new, places=12)

    def test_an_untrustworthy_journal_never_settles_a_reservation(self):
        """Another run's journal is read only through its guarded, non-symlinked run directory, without following a
        symlinked file, and only a well-formed end settles; anything else leaves the reservation charged in full
        (GPT round 8 of #195, F2)."""
        def tampered(fx):
            path = fx.private / "mc-run-a" / "journal.jsonl"
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            for event in events:
                if event["event"] == "end":
                    event["spend"]["usd"] = "0.5"
            path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

        def symlinked_dir(fx):
            moved = fx.private.parent / "elsewhere-run-a"
            shutil.move(str(fx.private / "mc-run-a"), str(moved))
            os.symlink(moved, fx.private / "mc-run-a")

        def symlinked_file(fx):
            path = fx.private / "mc-run-a" / "journal.jsonl"
            moved = fx.private.parent / "elsewhere-journal.jsonl"
            shutil.move(str(path), str(moved))
            os.symlink(moved, path)

        def garbage(fx):
            (fx.private / "mc-run-a" / "journal.jsonl").write_text("{not json\n", encoding="utf-8")

        for name, spoil in (("tampered spend", tampered), ("symlinked run directory", symlinked_dir),
                            ("symlinked journal", symlinked_file), ("corrupt journal", garbage)):
            with self.subTest(case=name):
                fx = build(self, profiles=[or_profile()])
                with mock.patch.object(rn.AuthorizationLedger, "settle", side_effect=SystemExit("killed")):
                    with self.assertRaises(SystemExit):
                        fx.runner(run_id="mc-run-a").run()
                nonce = self.ledger_events(fx)[0]["nonce"]
                spoil(fx)
                fx.runner(run_id="mc-run-b").run()
                self.assertFalse([e for e in self.ledger_events(fx) if e.get("nonce") == nonce and e["event"] != "reserve"])
                # recovery unavailable: the unsettled reservation holds the allowance at once (round 10, P2)
                self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in fx.cells()), fx.cells()[0])

    def test_an_unresolved_cost_holds_the_shared_allowance_for_every_run(self):
        """An unknown or over-list cost puts a hold line in the authorization's ledger; every later reservation, from
        any run, refuses until the owner reconciles and re-approves the authorization (a new approved_at, so a new
        ledger). A reserve whose run stopped mid-call with no end holds once it is older than the call timeout;
        younger, it may be a call still in flight elsewhere (GPT round 8 of #195, F3)."""
        def no_cost(body):
            doc = or_doc(model=body["model"])
            del doc["usage"]["cost"]
            return doc
        for respond, check in ((no_cost, "unknown"), (self.over_list, "over-list")):
            with self.subTest(check=check):
                fx = build(self, profiles=[or_profile()], respond=respond)
                fx.runner(run_id="mc-run-a").run()
                holds = [e for e in self.ledger_events(fx) if e["event"] == "settle" and e.get("hold")]
                self.assertEqual([(h["run_id"], h["hold"]) for h in holds], [("mc-run-a", check)])
                fx.http["openrouter"].respond = lambda body: or_doc(model=body["model"])
                sent_before = len(fx.http["openrouter"].requests)
                fx.evidence = fx.evidence.parent / f"evidence-b-{check}"
                fx.runner(run_id="mc-run-b").run()
                cells = fx.cells()
                self.assertEqual(len(fx.http["openrouter"].requests), sent_before)
                self.assertTrue(all(not c["sent"] and c["reason_code"] == "authorization-hold" for c in cells), cells[0])
                self.assertIn("hold", cells[0]["reason"])
                self.assertIn("approved_at", cells[0]["reason"])
        # a run killed mid-call: no end, so no hold at once; once older than the call timeout, a hold
        fx = build(self, profiles=[or_profile()])
        self.crash_mid_call(fx, "mc-run-a")
        fx.evidence = fx.evidence.parent / "evidence-young"
        fx.runner(run_id="mc-run-b").run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()))
        fx.evidence = fx.evidence.parent / "evidence-old"
        later = base.Clock(start=datetime(2026, 11, 28, 18, tzinfo=timezone.utc))
        fx.runner(run_id="mc-run-c", clock=later).run()
        cells = fx.cells()
        self.assertTrue(all(not c["sent"] and c["reason_code"] == "authorization-hold" for c in cells), cells[0])
        self.assertIn("no journaled end", cells[0]["reason"])

    def test_the_hold_is_in_the_settle_record_itself(self):
        """The cost hold is part of the one durable record that settles the reservation, so no stop can leave the
        reservation settled without its hold (GPT round 9 of #195, P2)."""
        def no_cost(body):
            doc = or_doc(model=body["model"])
            del doc["usage"]["cost"]
            return doc
        real = rn.AuthorizationLedger._append

        def append_then_die(ledger, handle, event):
            real(ledger, handle, event)
            if event["event"] == "settle":
                raise SystemExit("killed just after the settle line")
        fx = build(self, profiles=[or_profile()], respond=no_cost)
        with mock.patch.object(rn.AuthorizationLedger, "_append", append_then_die):
            with self.assertRaises(SystemExit):
                fx.runner(run_id="mc-run-a").run()
        settle = [e for e in self.ledger_events(fx) if e["event"] == "settle"]
        self.assertEqual(len(settle), 1)
        self.assertEqual(settle[0].get("hold"), "unknown")
        fx.http["openrouter"].respond = lambda body: or_doc(model=body["model"])
        sent = len(fx.http["openrouter"].requests)
        fx.runner(run_id="mc-run-b").run()
        self.assertEqual(len(fx.http["openrouter"].requests), sent)
        self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in fx.cells()))

    def test_an_oversized_or_irregular_journal_never_settles_a_reservation(self):
        """Another run's journal is opened by descriptor beneath the private root, must be a regular file and is read
        only up to a bound; past it, or not a regular file, it counts as no end (GPT round 9 of #195, P2)."""
        def oversized(fx):
            path = fx.private / "mc-run-a" / "journal.jsonl"
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"event": "note", "pad": "x" * (rn.MAX_JOURNAL_BYTES + 1)}) + "\n")

        def fifo(fx):
            path = fx.private / "mc-run-a" / "journal.jsonl"
            path.unlink()
            os.mkfifo(path)  # an open for reading would block for a writer; it must be refused, not waited on

        cases = [("oversized", oversized)] + ([("fifo", fifo)] if hasattr(os, "mkfifo") else [])
        for name, spoil in cases:
            with self.subTest(case=name), mock.patch.object(rn, "MAX_JOURNAL_BYTES", 4096):
                fx = build(self, profiles=[or_profile()])
                with mock.patch.object(rn.AuthorizationLedger, "settle", side_effect=SystemExit("killed")):
                    with self.assertRaises(SystemExit):
                        fx.runner(run_id="mc-run-a").run()
                nonce = self.ledger_events(fx)[0]["nonce"]
                spoil(fx)
                # under a deadline: a reader that waited on the FIFO would hang the suite, not fail it (round 10, P3)
                done = threading.Event()
                errors = []

                def run_b():
                    try:
                        fx.runner(run_id="mc-run-b").run()
                    except BaseException as error:  # noqa: BLE001 - re-raised below in the test thread
                        errors.append(error)
                    finally:
                        done.set()
                threading.Thread(target=run_b, daemon=True).start()
                self.assertTrue(done.wait(30), "the recovery read blocked on the journal")
                if errors:
                    raise errors[0]
                self.assertFalse([e for e in self.ledger_events(fx) if e.get("nonce") == nonce and e["event"] != "reserve"])
                self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in fx.cells()), fx.cells()[0])

    def test_an_unreadable_journal_holds_the_allowance_at_once(self):
        """Recovery unavailable is not "no end recorded": when another run's journal cannot be read (descriptor-relative
        opens unsupported, as on Windows, or an untrustworthy journal), its unsettled reservation holds admission at
        once, not only after it ages out, since that run may have journaled an unknown or over-list cost (GPT round
        10 of #195, P2)."""
        def no_cost(body):
            doc = or_doc(model=body["model"])
            del doc["usage"]["cost"]
            return doc
        real_open = os.open

        def no_dir_fd(path, flags, *args, dir_fd=None, **kwargs):
            if dir_fd is not None:
                raise NotImplementedError("dir_fd unavailable on this platform")
            return real_open(path, flags, *args, **kwargs)
        fx = build(self, profiles=[or_profile()], respond=no_cost)
        with mock.patch.object(rn.AuthorizationLedger, "settle", side_effect=SystemExit("killed")):
            with self.assertRaises(SystemExit):
                fx.runner(run_id="mc-run-a").run()  # run a journaled an unknown cost, then stopped before settling
        fx.http["openrouter"].respond = lambda body: or_doc(model=body["model"])
        sent = len(fx.http["openrouter"].requests)
        with mock.patch.object(rn.os, "open", no_dir_fd):
            fx.runner(run_id="mc-run-b").run()  # at once: the reserve is young
        cells = fx.cells()
        self.assertEqual(len(fx.http["openrouter"].requests), sent)
        self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in cells), cells[0])
        self.assertIn("could not be read", cells[0]["reason"])

    def test_a_journal_row_that_is_not_a_record_makes_recovery_unavailable(self):
        """A readable journal with a matching start and then a row that is not a journal record (not an object, or an
        object without a string event, or a start or end without a string cell id) is not "no end recorded": recovery
        is unavailable and the young reservation holds at once (GPT round 11 of #195, F1)."""
        real = rn.Runner._read_other_journal
        bad_rows = [None, [], ["end"], "end", 3, 2.5, True, {}, {"cell_id": "x"}, {"event": 7},
                    {"event": "end"}, {"event": "end", "cell_id": 7}, {"event": "start", "cell_id": None}]
        for bad in bad_rows:
            with self.subTest(row=repr(bad)):
                fx = build(self, profiles=[or_profile()])
                self.crash_mid_call(fx, "mc-run-a")  # a matching start is journaled; no end
                sent = len(fx.http["openrouter"].requests)

                def read(runner, run_id, bad=bad):
                    return real(runner, run_id) + [copy.deepcopy(bad)]
                with mock.patch.object(rn.Runner, "_read_other_journal", read):
                    fx.runner(run_id="mc-run-b").run()  # the reserve is young
                cells = fx.cells()
                self.assertEqual(len(fx.http["openrouter"].requests), sent)
                self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in cells), cells[0])
                self.assertIn("could not be read", cells[0]["reason"])

    def test_an_unreadable_journal_hold_is_told_apart_from_a_cost_hold(self):
        """A hold from an unreadable journal is recomputed at each reservation and clears once the journal can be read;
        only a cost hold (an unknown or over-list cost in a settle record) needs a re-approval. The refusal says which
        (GPT round 11 of #195, F2)."""
        fx = build(self, profiles=[or_profile()])
        with mock.patch.object(rn.AuthorizationLedger, "settle", side_effect=SystemExit("killed")):
            with self.assertRaises(SystemExit):
                fx.runner(run_id="mc-run-a").run()  # an ordinary end journaled, never settled

        def unreadable(runner, run_id):
            raise OSError("transient")
        with mock.patch.object(rn.Runner, "_read_other_journal", unreadable):
            fx.runner(run_id="mc-run-b").run()
        held = fx.cells()[0]
        self.assertEqual(held["reason_code"], "authorization-hold")
        self.assertIn("clears once", held["reason"])
        self.assertNotIn("re-approve", held["reason"].split("clears once")[0])
        fx.evidence = fx.evidence.parent / "evidence-c"
        fx.runner(run_id="mc-run-c").run()  # readable again: run a is reconciled and nothing is held
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()), fx.cells()[0])
        # a cost hold names the re-approval
        def no_cost(body):
            doc = or_doc(model=body["model"])
            del doc["usage"]["cost"]
            return doc
        fx = build(self, profiles=[or_profile()], respond=no_cost)
        fx.runner(run_id="mc-run-a").run()
        fx.http["openrouter"].respond = lambda body: or_doc(model=body["model"])
        fx.evidence = fx.evidence.parent / "evidence-b2"
        fx.runner(run_id="mc-run-b").run()
        held = fx.cells()[0]
        self.assertEqual(held["reason_code"], "authorization-hold")
        self.assertIn("re-approve", held["reason"])
        self.assertNotIn("clears once", held["reason"])

    LONG_RUN = "r" + "1" * 79                 # the longest valid run id (80 characters)
    LONG_PROFILE = "p" + "2" * 99              # the longest valid profile id (100 characters)

    def test_a_refusal_keeps_its_whole_remedy_at_the_longest_ids(self):
        """Every refusal that goes through the 300-character cap keeps its guidance whole: the variable context
        (run, profile and cell ids) is what gets shortened (GPT round 12 of #195, F1)."""
        cell = f"{self.LONG_RUN}--{self.LONG_PROFILE}--canonical--r10"
        holds = [{"why": f"{cell} reported unknown cost", "durable": True},
                 {"why": f"{cell} is unsettled and its run's journal could not be read or trusted", "durable": False,
                  "clears": "clears once that journal reads and reconciles"},
                 {"why": f"{cell} was reserved and has no journaled end (its run stopped mid-call)", "durable": False,
                  "clears": "clears once that run resumes and settles it"}]
        for hold in holds:
            text = rn.hold_refusal("openrouter", hold)
            self.assertLessEqual(len(text), rn.REASON_LIMIT)
            remedy = ("reconcile with the provider's activity log, then re-approve the authorization (a new "
                      "approved_at)" if hold["durable"] else f"{hold['clears']}, else reconcile and re-approve")
            self.assertIn(remedy, text)
        for check in ("unknown", "over-list"):
            text = rn.provider_stop_reason("openrouter", {"cell_id": cell, "provider_cost_check": check}, check)
            self.assertLessEqual(len(text), rn.REASON_LIMIT)
            self.assertIn("stopped pending reconciliation and this cell was not sent", text)
            self.assertIn(rn.ROUTER_COST_STOPS[check], text)
        text = rn.provider_stop_reason("openrouter", {"cell_id": cell, "http_status": 402}, None)
        self.assertLessEqual(len(text), rn.REASON_LIMIT)
        self.assertIn("the provider is stopped for this run and this cell was not sent", text)
        for stopped in ({"identity_check": "mismatch"}, {"provider_cost_check": "over-list"},
                        {"provider_cost_check": "over-ceiling"}, {"provider_cost_check": "unknown"},
                        {"http_status": 404}):
            text = rn.Runner._profile_stop_reason(self.LONG_PROFILE, {**stopped, "cell_id": cell})
            self.assertLessEqual(len(text), rn.REASON_LIMIT)
            self.assertIn("the profile is stopped for this run and this cell was not sent", text)

    def test_a_hold_refused_at_the_longest_ids_keeps_its_remedy(self):
        """The same, through a run: an unreadable journal's hold with an 80-character run id and a 100-character
        profile id (GPT round 12 of #195, F1)."""
        fx = build(self, profiles=[or_profile(self.LONG_PROFILE, row="or-luna")])
        self.crash_mid_call(fx, self.LONG_RUN)

        def unreadable(runner, run_id):
            raise OSError("transient")
        with mock.patch.object(rn.Runner, "_read_other_journal", unreadable):
            fx.runner(run_id="r" + "2" * 79).run()
        reason = fx.cells()[0]["reason"]
        self.assertIn("clears once that journal reads and reconciles, else reconcile and re-approve", reason)

    def test_a_row_that_is_not_a_journal_record_refuses_the_resume_with_its_line(self):
        """This run's own journal is validated row by row when it is loaded, so a resume over a row that is not a
        journal record refuses with the line number instead of failing on it later (GPT round 12 of #195, F2)."""
        for bad in (None, [], "x", 3, {}, {"event": 7}, {"event": "end"}, {"event": "start", "cell_id": "c"},
                    {"event": "end", "cell_id": "c", "sequence": 1, "spend": {"usd": "0.5"}},
                    {"event": "end", "cell_id": "c", "sequence": "1", "spend": None},
                    {"event": "run-start", "mode": "live"}):
            with self.subTest(row=repr(bad)):
                fx = build(self, profiles=[or_profile()])
                fx.runner(live=False).run()
                path = fx.private / "mc-test-run" / "journal.jsonl"
                lines = path.read_text(encoding="utf-8").splitlines()
                lines.insert(1, json.dumps(bad))
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                with self.assertRaisesRegex(rn.RunRefused, "journal line 2"):
                    fx.runner(live=False).run()

    def test_a_ledger_line_that_is_not_a_ledger_record_refuses_with_its_line(self):
        """The authorization ledger is validated the same way: a line that is not a ledger record refuses the
        reservation with its line number rather than failing inside the totals (GPT round 12 of #195, F2)."""
        for bad in (None, [], "x", {"event": 7}, {"event": "reserve", "calls": "1", "usd": 0.1},
                    {"event": "settle", "calls": 1, "usd": "0.5"}, {"event": "settle", "calls": 1, "usd": float("inf")}):
            with self.subTest(row=repr(bad)):
                fx = build(self, profiles=[or_profile()])
                fx.runner(run_id="mc-run-a").run()
                files = list((fx.private / rn.LEDGER_DIR).glob("openrouter-*.jsonl"))
                first = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
                identity = {k: first[k] for k in ("provider", "manifest_sha256", "approved_at")}
                row = {**identity, **bad} if isinstance(bad, dict) else bad
                with open(files[0], "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row) + "\n")
                count = len(files[0].read_text(encoding="utf-8").splitlines())
                fx.evidence = fx.evidence.parent / "evidence-b"
                with self.assertRaisesRegex(rn.RunRefused, f"line {count}"):
                    fx.runner(run_id="mc-run-b").run()

    # -- round 13 of #195: remedy-first combined refusals; validators derived from the readers

    def test_simultaneous_key_blockers_keep_every_remedy_whole(self):
        """GPT's repro: a finite credit limit of 2 against an allowance of 1, and a monthly reset, plus a key from
        another workspace, at the longest ids. The combined live-preconditions refusal lists every blocker's compact
        remedy first, whole, and fits 300 characters (GPT round 13 of #195, F1)."""
        info = {"data": {**KEY_INFO["data"], "limit": 2.0, "limit_reset": "monthly", "workspace_id": "ws-other"}}
        fx = build(self, profiles=[or_profile(self.LONG_PROFILE, row="or-luna")], key_info=info)
        fx.write_record("openrouter", spend_allowance_usd=1.0)
        fx.runner(run_id=self.LONG_RUN).run()
        reason = fx.cells()[0]["reason"]
        self.assertEqual(fx.cells()[0]["reason_code"], "live-preconditions")
        self.assertLessEqual(len(reason), rn.REASON_LIMIT)
        for remedy in (ct.REMEDY_KEY_LIMIT, ct.REMEDY_KEY_RESET, ct.REMEDY_KEY_WORKSPACE):
            self.assertIn(remedy, reason)
        self.assertLess(reason.index(ct.REMEDY_KEY_RESET), reason.index("Detail:"))

    def test_every_live_blocker_has_a_compact_remedy_and_all_fit_together(self):
        """Every blocker live_blockers can raise carries a compact remedy. The largest set that can occur together for
        each provider, and each recheck at the reservation, fits with every remedy whole (F1, as a class)."""
        remedies = {name: r for name, r in {**vars(rn), **vars(ct)}.items() if name.startswith("REMEDY_")}
        self.assertEqual(set(remedies), {
            "REMEDY_IDENTITY", "REMEDY_LOCAL_RECORD", "REMEDY_ADAPTER", "REMEDY_PRICE", "REMEDY_KEY",
            "REMEDY_AUTHORIZATION", "REMEDY_EGRESS", "REMEDY_KEY_LIMIT", "REMEDY_KEY_RESET", "REMEDY_KEY_WORKSPACE",
            "REMEDY_KEY_WORKSPACE_PRIVATE", "REMEDY_KEY_READ"})
        worst = {  # what live_blockers can raise together for one profile (identity is checked before it in a run)
            "openrouter": ["REMEDY_IDENTITY", "REMEDY_PRICE", "REMEDY_KEY_LIMIT", "REMEDY_KEY_RESET",
                           "REMEDY_KEY_WORKSPACE_PRIVATE", "REMEDY_EGRESS"],
            "openrouter, no key": ["REMEDY_IDENTITY", "REMEDY_PRICE", "REMEDY_KEY", "REMEDY_AUTHORIZATION",
                                   "REMEDY_EGRESS"],
            "local": ["REMEDY_IDENTITY", "REMEDY_LOCAL_RECORD", "REMEDY_KEY", "REMEDY_AUTHORIZATION", "REMEDY_EGRESS"],
            "anthropic": ["REMEDY_IDENTITY", "REMEDY_ADAPTER", "REMEDY_PRICE", "REMEDY_KEY", "REMEDY_AUTHORIZATION",
                          "REMEDY_EGRESS"],
        }
        rechecks = {  # the reservation's recheck: the authorization, or the key against the charged record
            "the authorization no longer passed at the reservation": [
                "REMEDY_KEY_LIMIT", "REMEDY_KEY_RESET", "REMEDY_KEY_WORKSPACE_PRIVATE"],
            "the authorization no longer passed when the spend ledger was locked": ["REMEDY_AUTHORIZATION"],
        }
        cases = [(name, "live preconditions not met") for name in worst] + [(lead, lead) for lead in rechecks]
        for case, lead in cases:
            names = worst.get(case) or rechecks[case]
            with self.subTest(case=case):
                text = rn.blockers_reason([rn.Blocker(remedies[n], "x" * 200) for n in names], lead=lead)
                self.assertLessEqual(len(text), rn.REASON_LIMIT)
                self.assertTrue(text.startswith(lead))
                for n in names:
                    self.assertIn(remedies[n], text)

    def test_the_reservation_recheck_refusals_are_remedy_first(self):
        """The reservation's recheck (key against the charged record) and the ledger-lock recheck refuse remedy first
        at the longest ids (F1)."""
        fx = build(self, profiles=[or_profile(self.LONG_PROFILE, row="or-luna")])
        runner = fx.runner(run_id=self.LONG_RUN)
        real = runner.authorized_record
        calls = {"n": 0}

        def authorized_record(profile, now):
            record = real(profile, now)
            calls["n"] += 1
            return {**record, "spend_allowance_usd": 5.0} if calls["n"] == 2 else record
        runner.authorized_record = authorized_record
        runner.run()
        reason = fx.cells()[0]["reason"]
        self.assertLessEqual(len(reason), rn.REASON_LIMIT)
        self.assertTrue(reason.startswith("the authorization no longer passed at the reservation"))
        self.assertIn(ct.REMEDY_KEY_LIMIT, reason)
        fx = build(self, profiles=[or_profile(self.LONG_PROFILE, row="or-luna")])
        runner = fx.runner(run_id=self.LONG_RUN)
        real_check = runner.check_record
        seen = {"n": 0}

        def check_record(profile, record, now):
            seen["n"] += 1
            if seen["n"] >= 3:  # the cell's checks, the reservation's read, then the lock
                raise ct.TransportFailure("comparison authorization for openrouter is not current " + "y" * 300,
                                          reason="authorization", sent=False, status="refused")
            return real_check(profile, record, now)
        runner.check_record = check_record
        runner.run()
        reason = fx.cells()[0]["reason"]
        self.assertLessEqual(len(reason), rn.REASON_LIMIT)
        self.assertTrue(reason.startswith("the authorization no longer passed when the spend ledger was locked"))
        self.assertIn(rn.REMEDY_AUTHORIZATION, reason)

    def journal_with(self, change):
        """A dry run's real journal with one row changed; returns (path, the 1-based line changed)."""
        fx = build(self, profiles=[or_profile()])
        fx.runner(live=False).run()
        path = fx.private / "mc-test-run" / "journal.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        index = change(rows)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return fx, index + 1

    def test_every_field_a_journal_reader_uses_is_checked_at_load(self):
        """For each journal row the runner writes, every field a reader indexes or parses is required with its type
        (timestamps parseable), so a missing or mistyped field refuses at load with its line number, never a
        traceback downstream (GPT round 13 of #195, F2, as a class)."""
        fields = {
            "run-start": {"manifest_sha256": 7, "mode": 7, "started_at": "yesterday"},
            "start": {"cell_id": 7, "cell": [], "cell.profile_id": 7, "cell.order_condition": 7, "cell.sequence": "1",
                      "cell.repeat": "1", "started_at": "yesterday", "prompt_sha256": 7, "reservation": [],
                      "reservation.input_tokens": "1", "reservation.output_tokens": "1", "reservation.usd": "x",
                      "charge": []},
            "end": {"cell_id": 7, "sequence": "1", "status": "lost", "sent": 1, "provider": 7, "profile_id": 7,
                    "attribution": [], "spend": [], "score": [], "raw_sha256": 7, "http_status": "500",
                    "provider_cost_check": 7},
        }
        optional = {"start": {"charge"}, "end": {"provider_cost_check"}}
        for kind, wrong in fields.items():
            for field, bad in wrong.items():
                for variant in ("missing", "wrong type"):
                    if variant == "missing" and field in optional.get(kind, ()):
                        continue  # a legacy row without it is accepted (below)
                    with self.subTest(kind=kind, field=field, variant=variant):
                        def change(rows, kind=kind, field=field, bad=bad, variant=variant):
                            index = next(i for i, r in enumerate(rows) if r["event"] == kind)
                            target, key = rows[index], field
                            if "." in field:
                                outer, key = field.split(".")
                                target = target[outer]
                            if variant == "missing":
                                target.pop(key, None)
                            else:
                                target[key] = bad
                            return index
                        fx, line = self.journal_with(change)
                        with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} "):
                            fx.runner(live=False).run()
        # genuine older shapes are accepted: a start without charge, an end without provider_cost_check, a run-start
        # without smoke
        def legacy(rows):
            for row in rows:
                row.pop("charge", None)
                if row["event"] == "end":
                    row.pop("provider_cost_check", None)
                if row["event"] == "run-start":
                    row.pop("smoke", None)
            return 0
        fx, _ = self.journal_with(legacy)
        fx.runner(live=False).run()

    def first_completed_end(self, rows) -> int:
        return next(i for i, r in enumerate(rows) if r["event"] == "end" and r["status"] == "completed" and r["score"])

    def test_a_naive_or_date_only_timestamp_refuses_at_load(self):
        """A run-start or start timestamp must be an aware instant: a date-only or naive one parses but cannot be
        compared with the aware wall clock, so it refuses at load with its line, before resume or attribution reads it
        (GPT round 14 of #195, F1). GPT's repro: a date-only run-start with an unfinished scheduled cell."""
        for kind in ("run-start", "start"):
            for value in ("2026-12-16", "2026-11-28T12:00:01", "2026-11-28T12:00:01.500000", "yesterday"):
                with self.subTest(kind=kind, value=value):
                    def change(rows, kind=kind, value=value):
                        index = next(i for i, r in enumerate(rows) if r["event"] == kind)
                        rows[index]["started_at"] = value
                        last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
                        del rows[last_start + 1:]  # that cell is unfinished: a resume reads its start
                        return index
                    fx, line = self.journal_with(change)
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} "):
                        fx.runner(live=False).run()
        # an aware instant in either form a writer used (`+00:00`, or `Z`) is accepted and resumes
        def zulu(rows):
            for row in rows:
                if row["event"] in ("run-start", "start"):
                    row["started_at"] = row["started_at"].replace("+00:00", "Z")
            last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
            del rows[last_start + 1:]
            return 0
        fx, _ = self.journal_with(zulu)
        fx.runner(live=False).run()
        self.assertEqual(fx.cells()[-1]["status"], "interrupted")

    NESTED = {
        "score.dimensions": [], "score.dimensions.route": 7, "score.dimensions.route.total": "1",
        "score.dimensions.route.correct": -1, "score.dimensions.code_trace": {"correct": 2, "total": 1},
        "score.envelope": [], "score.envelope.parsed": "yes", "score.envelope.fenced": 1,
        "score.envelope.missing_ids": "0", "score.envelope.dispatch_claims": 1.5, "score.mismatch_ids": "c",
        "score.cases": [], "score.cases.*": [], "score.cases.*.route": [1], "score.cases.*.gate_order": [0, 0],
        "score.cases.*.frobnicate": [0, 1],
        "attribution.run_id": 7, "attribution.started_at": "2026-11-28", "attribution.completed_at": "later",
        "attribution.counters": [], "attribution.counters.input_tokens": "1", "attribution.latency_ms": -5,
        "attribution.model_match": "no", "attribution.settings": 7, "attribution.schema_version": 99,
    }

    def nested_change(self, path: str, variant: str):
        def change(rows):
            index = self.first_completed_end(rows)
            parts = path.split(".")
            target = rows[index]
            for part in parts[:-1]:
                target = target[next(iter(target)) if part == "*" else part]
            key = next(iter(target)) if parts[-1] == "*" else parts[-1]
            if variant == "missing":
                target.pop(key)
            else:
                target[key] = self.NESTED[path]
            return index
        return change

    def test_nested_score_and_attribution_fields_refuse_at_load(self):
        """The score and attribution of a completed end are checked against their producers' contracts at load:
        every dimension's counts (GPT's repro: score.dimensions.route.total deleted), the envelope's flags and counts,
        the per-case detail when present, and an attribution record the exporter rebuilds unchanged. A missing or
        wrong-typed nested field refuses resume, export and re-score with its line, before anything is written (GPT
        round 14 of #195, F2)."""
        optional = {"score.envelope.parsed", "score.envelope.fenced", "score.envelope.missing_ids",
                    "score.envelope.dispatch_claims", "score.cases"}
        for path in self.NESTED:
            for variant in ("missing", "wrong type"):
                if variant == "missing" and (path in optional or path.startswith("score.cases.*.")
                                             or path == "score.dimensions.code_trace"):
                    continue  # older rows lack these, or the scorer omits them (accepted below)
                with self.subTest(path=path, variant=variant):
                    fx, line = self.journal_with(self.nested_change(path, variant))
                    before = sorted(p.name for p in fx.evidence.iterdir())
                    for action in ("run", "export", "rescore"):
                        # a per-case or totals change also differs from every other row: either line is named
                        with self.assertRaisesRegex(rn.RunRefused, rf"journal line {line} |from line {line}'s"):
                            getattr(fx.runner(live=False), action)()
                    self.assertEqual(sorted(p.name for p in fx.evidence.iterdir()), before)
        # older and sparser genuine shapes are accepted: no per-case detail, an envelope without counts, a case
        # scored on fewer dimensions
        def legacy(rows):
            for row in rows:
                if row["event"] == "end" and row.get("score"):
                    row["score"].pop("cases", None)
                    for name in rn.ENVELOPE_COUNTS:
                        row["score"]["envelope"].pop(name, None)
            return 0
        fx, _ = self.journal_with(legacy)
        fx.runner(live=False).run()
        fx.runner(live=False).rescore()

    def test_a_row_no_validator_names_fails_closed_with_its_line_and_writes_nothing(self):
        """The backstop, with the load check switched off to stand for a field nobody listed: every reader of a row in
        resume, export and re-score turns a KeyError, TypeError or ValueError into a refusal naming the row's line,
        and export builds every file, the report included, before writing any (GPT round 14 of #195, F2)."""
        from unittest import mock
        cases = {"score.dimensions.route.total": "missing", "attribution.counters": "wrong type",
                 "score.cases.*.route": "wrong type"}
        for path, variant in cases.items():
            with self.subTest(path=path):
                fx, line = self.journal_with(self.nested_change(path, variant))
                with mock.patch.object(rn, "_journal_record", lambda event: True), \
                        mock.patch.object(rn, "_check_score_shapes", lambda events: None):
                    fx.evidence = fx.evidence.parent / f"evidence-{path}"
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} "):
                        fx.runner(live=False).export()
                    self.assertFalse(fx.evidence.exists() and any(fx.evidence.iterdir()))
                    self.assertEqual([p.name for p in fx.evidence.parent.iterdir() if ".export-" in p.name], [])
        # a naive start read by resume, and an end without its provider read by the stop checks
        for kind, field, value in (("start", "started_at", "2026-11-28"), ("end", "provider", None)):
            with self.subTest(kind=kind, field=field):
                def change(rows, kind=kind, field=field, value=value):
                    last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
                    del rows[last_start + 1:]
                    index = max(i for i, r in enumerate(rows) if r["event"] == kind)  # the unfinished start
                    if value is None:
                        rows[index].pop(field)
                    else:
                        rows[index][field] = value
                    return index
                fx, line = self.journal_with(change)
                fx.evidence = fx.evidence.parent / f"evidence-{kind}"
                with mock.patch.object(rn, "_journal_record", lambda event: True):
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} "):
                        fx.runner(live=False).run()
                self.assertFalse(fx.evidence.exists())

    def test_a_rescore_with_a_row_no_validator_names_writes_nothing(self):
        """Re-score builds its report before writing either file; a kept score (an identity-mismatch end is never
        re-scored) that the report cannot read refuses with its line and leaves no re-score file."""
        from unittest import mock
        change = self.nested_change("score.dimensions.route.total", "missing")

        def kept(rows):
            index = change(rows)
            rows[index]["reason_code"] = "identity-mismatch"
            return index
        fx, line = self.journal_with(kept)
        before = sorted(p.name for p in fx.evidence.iterdir())
        with mock.patch.object(rn, "_journal_record", lambda event: True), \
                mock.patch.object(rn, "_check_score_shapes", lambda events: None):
            with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} cannot be reported"):
                fx.runner(live=False).rescore()
        self.assertEqual(sorted(p.name for p in fx.evidence.iterdir()), before)

    def two_profile_journal(self, change):
        """A dry run's real journal over two profiles with rows changed; returns (fixture, the changed lines)."""
        fx = build(self, profiles=[or_profile(), deepseek_profile()])
        fx.runner(live=False).run()
        path = fx.private / "mc-test-run" / "journal.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        lines = change(rows)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return fx, lines

    def snapshot(self, fx) -> dict:
        """The bytes of every file under the evidence directory and the run's private directory."""
        out = {}
        for top in (fx.evidence, fx.private / "mc-test-run"):
            for path in sorted(top.rglob("*")) if top.exists() else ():
                if path.is_file():
                    out[str(path)] = path.read_bytes()
        return out

    def test_a_legacy_row_without_case_detail_sets_no_case_baseline(self):
        """GPT's mixed legacy/current fixture: the earliest scored end has no case detail (legacy), the next keeps
        its full case map, and a scored end of the other profile lacks one case (aggregate totals unchanged). The case
        detail has its own baseline, the first row that holds one, so the disagreeing row refuses at load with both
        lines, for resume, export and re-score, and nothing is written (GPT round 15 of #195, F1)."""
        def change(rows):
            scored = [i for i, r in enumerate(rows) if r["event"] == "end" and r.get("score")]
            first, second = scored[0], scored[1]
            other = next(i for i in scored if i > second and rows[i]["profile_id"] != rows[second]["profile_id"])
            rows[first]["score"].pop("cases")
            cases = rows[other]["score"]["cases"]
            cases.pop(next(cid for cid, dims in cases.items() if "route" in dims))
            return second + 1, other + 1
        fx, (baseline, line) = self.two_profile_journal(change)
        before = self.snapshot(fx)
        for action in ("run", "export", "rescore"):
            with self.subTest(action=action):
                with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} holds per-case detail .* line "
                                                           f"{baseline}'s"):
                    getattr(fx.runner(live=False), action)()
                self.assertEqual(self.snapshot(fx), before)

        # mixed legacy and current rows that agree are accepted: run, export and re-score of retained scores
        def mixed(rows):
            scored = [i for i, r in enumerate(rows) if r["event"] == "end" and r.get("score")]
            for i in scored[::2]:
                rows[i]["score"].pop("cases")
            return 0, 0
        fx, _ = self.two_profile_journal(mixed)
        fx.runner(live=False).run()
        fx.runner(live=False).export()
        fx.runner(live=False).rescore()

    def test_a_row_the_export_or_report_cannot_take_refuses_before_resume_advances(self):
        """Unmocked rows the load checks pass but the export projection or the report cannot take: a 301-character
        reason (guard_export refuses it) and a settings_echo without reasoning_effort (the report reads it). A
        resume runs the export projection first, read-only, so it refuses with the row's line before any cell is
        sent or any line appended; export and re-score refuse with the line and leave every evidence byte as it was
        (GPT round 15 of #195, F2)."""
        from unittest import mock
        edits = {"reason": ("x" * 301, "reason is too long"),
                 "settings_echo": ({"reasoning_effort_echoed": True}, r"cannot be reported \(KeyError\)")}
        for field, (value, why) in edits.items():
            with self.subTest(field=field):
                def change(rows, field=field, value=value):
                    index = self.first_completed_end(rows)
                    rows[index][field] = value
                    last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
                    del rows[last_start + 1:]  # later cells are still scheduled, and this one is unfinished
                    return index
                fx, line = self.journal_with(change)
                before = self.snapshot(fx)
                with mock.patch.object(rn.Runner, "_transport_for", side_effect=AssertionError("a cell was sent")):
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} .*{why}"):
                        fx.runner(live=False).run()
                self.assertEqual(self.snapshot(fx), before)  # no journal line appended, no raw file, no evidence
                for action in ("export", "rescore"):
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} .*{why}"):
                        getattr(fx.runner(live=False), action)()
                    self.assertEqual(self.snapshot(fx), before)
        # the nullable and legacy shapes these readers take are accepted: a null reason and settings_echo, an echo
        # that carries its effort
        def nullable(rows):
            for row in rows:
                if row["event"] == "end":
                    row["reason"] = None
                    row["settings_echo"] = None
            index = self.first_completed_end(rows)
            rows[index]["settings_echo"] = {"reasoning_effort_echoed": True, "reasoning_effort": "medium"}
            last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
            del rows[last_start + 1:]
            return 0
        fx, _ = self.journal_with(nullable)
        fx.runner(live=False).run()
        self.assertIn("Echoed reasoning effort: `medium`", (fx.evidence / "report.md").read_text(encoding="utf-8"))

    def test_every_start_and_end_names_its_scheduled_cell_once(self):
        """Every start and end a resume reads names a cell of the run's schedule, a start's cell exactly as scheduled
        and an end's profile and sequence those of its cell, once each, and the journal has one run-start, first. A
        hand-edited row that breaks this refuses with its line before any cell is sent or any line appended (a start
        renamed away from its cell would otherwise have that cell re-sent), and the same for export and re-score
        where they read the row (#195 follow-up: every row the runner reads back)."""
        from unittest import mock

        def unfinished(rows):
            last_start = max(i for i, r in enumerate(rows) if r["event"] == "start")
            del rows[last_start + 1:]
            return last_start

        def start_renamed(rows):
            index = unfinished(rows)
            rows[index]["cell_id"] += "-x"
            return index

        def start_other_cell(rows):
            index = unfinished(rows)
            rows[index]["cell"]["repeat"] += 1
            return index

        def end_other_profile(rows):
            unfinished(rows)
            index = self.first_completed_end(rows)
            rows[index]["profile_id"] = "or-elsewhere"
            return index

        def end_other_sequence(rows):  # the #317 review's repro: a valid integer, its cell id left alone
            unfinished(rows)
            index = self.first_completed_end(rows)
            rows[index]["sequence"] = 7
            return index

        def end_twice(rows):
            unfinished(rows)
            rows.append(copy.deepcopy(rows[self.first_completed_end(rows)]))
            return len(rows) - 1

        def start_twice(rows):
            index = unfinished(rows)
            rows.append(copy.deepcopy(rows[index]))
            return len(rows) - 1

        def second_run_start(rows):
            unfinished(rows)
            rows.append(copy.deepcopy(rows[0]))
            return len(rows) - 1

        def no_run_start(rows):
            unfinished(rows)
            del rows[0]
            return 0

        cases = {"start renamed": (start_renamed, "not a cell of this run's schedule"),
                 "start of another cell": (start_other_cell, "its cell is not the one the runner writes"),
                 "end of another profile": (end_other_profile, "its profile_id is not the one the runner writes"),
                 "end of another sequence": (end_other_sequence, "its sequence is not the one the runner writes"),
                 "end twice": (end_twice, "second end"), "start twice": (start_twice, "second start"),
                 "second run-start": (second_run_start, "is a second run-start"),
                 "no run-start": (no_run_start, "is not a run-start")}
        for name, (change, why) in cases.items():
            with self.subTest(case=name):
                fx, line = self.journal_with(change)
                if name == "no run-start":  # else the evidence guard refuses first (it finds this run's evidence)
                    fx.evidence = fx.evidence.parent / "evidence-fresh"
                before = self.snapshot(fx)
                with mock.patch.object(rn.Runner, "_transport_for", side_effect=AssertionError("a cell was sent")):
                    with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} .*{why}"):
                        fx.runner(live=False).run()
                self.assertEqual(self.snapshot(fx), before)  # no line appended, no raw file, no evidence
                if name != "no run-start":  # re-score and export refuse a journal with no run-start in their words
                    for action in ("rescore", "export"):
                        with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} .*{why}"):
                            getattr(fx.runner(live=False), action)()
                        self.assertEqual(self.snapshot(fx), before)
                else:
                    with self.assertRaisesRegex(rn.RunRefused, "nothing to export"):
                        fx.runner(live=False).export()
                    self.assertEqual(self.snapshot(fx), before)
        # the runner's own journal, interrupted mid-run, still resumes: its unfinished cell is recorded interrupted
        fx, _ = self.journal_with(unfinished)
        fx.runner(live=False).run()
        self.assertEqual([c["status"] for c in fx.cells()].count("interrupted"), 1)

    def test_resume_export_and_rescore_check_the_run_start_alike(self):
        """Resume, export and re-score check the journal's identity through one function: the run-start's run_id,
        manifest_id and manifest digest must be this runner's, and resume and export also need its mode and smoke
        setting; re-score takes those from the journal (it sends nothing). Each refusal is in words, before anything
        is written (#317 review: a journal of another manifest exported with this one's metadata)."""
        cases = {"manifest_sha256": ("0" * 64, "different manifest digest"),
                 "manifest_id": ("another-manifest", "different manifest digest"),
                 "run_id": ("mc-another-run", "different manifest digest"),
                 "mode": ("live", "started as a live run"), "smoke": (True, "started as --smoke")}
        follows = {"mode", "smoke"}  # re-score follows the journal's mode and smoke
        for field, (value, why) in cases.items():
            for action in ("run", "export", "rescore"):
                with self.subTest(field=field, action=action):
                    def change(rows, field=field, value=value):
                        rows[0][field] = value
                        return 0
                    fx, _ = self.journal_with(change)
                    before = self.snapshot(fx)
                    if action == "rescore" and field in follows:
                        fx.runner(live=False).rescore()  # writes its own re-score files beside the evidence
                        continue
                    with self.assertRaisesRegex(rn.RunRefused, why):
                        getattr(fx.runner(live=False), action)()
                    self.assertEqual(self.snapshot(fx), before)
        # a run-start without run_id or manifest_id was never written by the runner: refused like a mismatch
        for field in ("run_id", "manifest_id"):
            with self.subTest(missing=field):
                fx, _ = self.journal_with(lambda rows, field=field: rows[0].pop(field) and 0)
                with self.assertRaisesRegex(rn.RunRefused, "different manifest digest"):
                    fx.runner(live=False).export()
        # a legacy run-start without smoke (before --smoke) is a full run: it resumes, exports and re-scores
        fx, _ = self.journal_with(lambda rows: rows[0].pop("smoke") and 0)
        fx.runner(live=False).run()
        fx.runner(live=False).export()
        fx.runner(live=False).rescore()

    # Fields of a journaled attribution record that are the provider's answer or the clock, or that
    # usage_attribution.export itself checks (schema_version); every other record field is copied and listed.
    ANSWERED_ATTRIBUTION = {"observed_model", "model_match", "started_at", "completed_at", "latency_ms", "interrupted",
                            "counters", "schema_version"}
    # _base fields that are not copied from the manifest, schedule or profile: the row kind, the cell id (the key,
    # checked against the schedule) and sent (the call's outcome).
    UNCOPIED_BASE = {"event", "cell_id", "sent"}

    def test_the_scheduled_field_table_names_every_copied_field(self):
        """SCHEDULED_FIELDS lists every field a start or end copies: every non-null field of the runner's _base end
        (the copied ones) plus the prompt digest, every attribution record field that is not the answer, and the
        start's cell and prompt digest. A field added to _base or to the attribution record without an entry fails
        here (#317 review: one table, not one field at a time)."""
        fx = build(self, profiles=[or_profile(), deepseek_profile()])
        runner = fx.runner(live=False)
        base = runner._base(runner.schedule[0])
        copied = {k for k, v in base.items() if v is not None} - self.UNCOPIED_BASE
        end = set(rn.SCHEDULED_FIELDS["end"])
        self.assertEqual({k for k in end if "." not in k}, copied | {"prompt_sha256"})
        self.assertEqual({k.split(".", 1)[1] for k in end if k.startswith("attribution.")},
                         set(rn.ua.RECORD_FIELDS) - self.ANSWERED_ATTRIBUTION)
        self.assertEqual(set(rn.SCHEDULED_FIELDS["start"]), {"cell", "prompt_sha256"})
        for cell in runner.schedule:  # every path has a computed value for every scheduled cell
            values = runner._scheduled_fields(cell)
            self.assertTrue(all(path in values for kind in rn.SCHEDULED_FIELDS.values() for path in kind))

    @staticmethod
    def another(value):
        """A different value of the same JSON type."""
        if isinstance(value, bool):
            return not value
        if isinstance(value, int):
            return value + 1
        if isinstance(value, str):  # a hex digest stays hex
            return value[:-1] + ("b" if value[-1:] != "b" else "c")
        if isinstance(value, dict):  # one of its values changed, its keys kept
            key = next(k for k, v in value.items() if isinstance(v, (int, str)) and not isinstance(v, bool))
            return {**value, key: OpenRouterRun.another(value[key])}
        raise AssertionError(f"no other value for {value!r}")

    def test_every_scheduled_field_edited_in_a_saved_row_refuses_everywhere(self):
        """Generated from SCHEDULED_FIELDS: each field, edited in a start and in an end of a real dry-run journal
        across two profiles on two providers, refuses resume, export and re-score in words with its line, every byte
        unchanged (#317 review: an end's provider changed to the other profile's passed and was exported). The
        runner's own journal still resumes, exports and re-scores."""
        from unittest import mock
        for kind, paths in rn.SCHEDULED_FIELDS.items():
            for path in paths:
                for action in ("run", "export", "rescore"):
                    with self.subTest(kind=kind, field=path, action=action):
                        def change(rows, kind=kind, path=path):
                            index = (next(i for i, r in enumerate(rows) if r["event"] == "start") if kind == "start"
                                     else self.first_completed_end(rows))
                            target, key = rows[index], path
                            if "." in path:
                                outer, key = path.split(".")
                                target = target[outer]
                            if path == "provider":  # the review's repro: the other profile's provider
                                target[key] = "anthropic"
                            elif path in ("attribution.clock", "attribution.boundary"):  # another allowed value
                                allowed = rn.ua.CLOCKS if key == "clock" else rn.ua.BOUNDARIES
                                target[key] = next(v for v in allowed if v != target[key])
                            else:
                                target[key] = self.another(target[key])
                            return index
                        fx, line = self.two_profile_journal(lambda rows: change(rows) + 1)
                        before = self.snapshot2(fx)
                        with mock.patch.object(rn.Runner, "_transport_for",
                                               side_effect=AssertionError("a cell was sent")):
                            with self.assertRaisesRegex(rn.RunRefused, f"journal line {line} .*its {path} is not"):
                                getattr(fx.runner(live=False), action)()
                        self.assertEqual(self.snapshot2(fx), before)
        fx, _ = self.two_profile_journal(lambda rows: (0, 0))
        fx.runner(live=False).run()
        fx.runner(live=False).export()
        fx.runner(live=False).rescore()

    def snapshot2(self, fx) -> dict:
        out = {}
        for top in (fx.evidence, fx.private):
            for path in sorted(top.rglob("*")) if top.exists() else ():
                if path.is_file():
                    out[str(path)] = path.read_bytes()
        return out

    def test_a_refused_cell_whose_id_is_too_long_to_render_still_exports(self):
        """A legal manifest can schedule a cell id over render_prompt's 200 characters (an 80-character run id, a
        100-character profile id, longer order ids). The runner refuses such a cell before rendering anything (here
        an unresolved profile), so its rows hold no prompt digest; the scheduled-field check must not render it
        either. The run, its export and a re-score succeed, as on main (break test of #317 at ef33246, H1)."""
        def longer_orders(doc):
            for order in doc["order_conditions"]:
                order["id"] = (order["id"] + "-order-condition-x")[:40]
        long = {**or_profile(profile_id="p" * 100, row="or-luna"), "identity_status": "unresolved", "model": None}
        fx = build(self, profiles=[or_profile(), long], extra_edit=longer_orders)
        run_id = "r" * 80
        runner = fx.runner(live=False, run_id=run_id)
        self.assertGreater(max(len(runner._cell_id(c)) for c in runner.schedule), 200)
        runner.run()
        self.assertEqual({c["status"] for c in fx.cells()}, {"completed", "refused"})
        fx.runner(live=False, run_id=run_id).export()
        fx.runner(live=False, run_id=run_id).rescore()
        # a saved row of such a cell that claims a prompt digest was never written by the runner: refused
        path = fx.private / run_id / "journal.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        index = next(i for i, r in enumerate(rows) if r.get("profile_id") == "p" * 100)
        rows[index]["prompt_sha256"] = "0" * 64
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        with self.assertRaisesRegex(rn.RunRefused, f"journal line {index + 1} .*its prompt_sha256 is not"):
            fx.runner(live=False, run_id=run_id).export()

    def test_every_field_a_ledger_reader_uses_is_checked(self):
        """For each ledger line, every field a reader indexes is required with its type: a reserve or settle has
        calls and usd present (an explicit null usd is valid, a missing one is not), a nonce is a string when
        present, reserved_at and hold are strings when present; a legacy nonce-less reserve and a legacy hold line
        are accepted (GPT round 13 of #195, F3, as a class)."""
        bad_lines = [
            {"event": "reserve", "calls": 1}, {"event": "reserve", "usd": 0.1}, {"event": "settle", "calls": 1},
            {"event": "reserve", "calls": 1, "usd": 0.1, "nonce": 7},
            {"event": "settle", "calls": 1, "usd": 0.1, "nonce": ["n"]},
            {"event": "reserve", "calls": 1, "usd": 0.1, "nonce": "n", "reserved_at": 7},
            {"event": "settle", "calls": 1, "usd": 0.1, "nonce": "n", "hold": 7},
            {"event": "reserve", "calls": 1, "usd": 0.1, "nonce": "n", "run_id": 7},
            {"event": "settle", "calls": 1, "usd": 0.1, "nonce": "n", "cell_id": []},
            {"event": "hold", "check": 7}, {"event": "frobnicate"},
        ]
        for bad in bad_lines:
            with self.subTest(line=repr(bad)):
                fx = build(self, profiles=[or_profile()])
                fx.runner(run_id="mc-run-a").run()
                files = list((fx.private / rn.LEDGER_DIR).glob("openrouter-*.jsonl"))
                first = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
                identity = {k: first[k] for k in ("provider", "manifest_sha256", "approved_at")}
                with open(files[0], "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({**identity, **bad}) + "\n")
                count = len(files[0].read_text(encoding="utf-8").splitlines())
                fx.evidence = fx.evidence.parent / "evidence-b"
                with self.assertRaisesRegex(rn.RunRefused, f"line {count} "):
                    fx.runner(run_id="mc-run-b").run()
        # legacy lines are accepted (they hold the allowance, as documented, but never fail the read)
        fx = build(self, profiles=[or_profile()])
        fx.runner(run_id="mc-run-a").run()
        files = list((fx.private / rn.LEDGER_DIR).glob("openrouter-*.jsonl"))
        first = json.loads(files[0].read_text(encoding="utf-8").splitlines()[0])
        identity = {k: first[k] for k in ("provider", "manifest_sha256", "approved_at")}
        with open(files[0], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({**identity, "event": "reserve", "run_id": "mc-old", "cell_id": "c", "calls": 1,
                                     "usd": None}) + "\n")
            handle.write(json.dumps({**identity, "event": "hold", "run_id": "mc-old", "cell_id": "c", "nonce": "n",
                                     "check": "unknown"}) + "\n")
        fx.evidence = fx.evidence.parent / "evidence-legacy"
        fx.runner(run_id="mc-run-b").run()
        self.assertTrue(all(c["reason_code"] == "authorization-hold" for c in fx.cells()))

    def test_a_journaled_number_beyond_float_range_is_malformed(self):
        """math.isfinite raises OverflowError on a huge integer; the validator calls such an end malformed (GPT round 9
        of #195, P3)."""
        for usd in (10 ** 400, -(10 ** 400)):
            self.assertFalse(rn._well_formed_end({"sent": True, "spend": {"usd": usd}}))
        self.assertTrue(rn._well_formed_end({"sent": True, "spend": {"usd": 0.5, "input_tokens": 3}}))

    def test_an_unreconciled_or_over_list_cost_stops_every_profile_on_the_authorization(self):
        """Profiles on one provider share its key and its authorization's allowance: an unknown or over-list cost
        stops all of them pending reconciliation, not just the one that incurred it (GPT round 7 of #195, F2)."""
        def no_cost(body):
            doc = self.over_list(body)
            del doc["usage"]["cost"]
            return doc
        for respond, check in ((no_cost, "unknown"), (self.over_list, "over-list")):
            with self.subTest(check=check):
                fx = build(self, profiles=[or_profile(), deepseek_profile()], respond=respond)
                fx.runner().run()
                cells = sorted(fx.cells(), key=lambda c: c["sequence"])
                first = next(i for i, c in enumerate(cells) if c["provider_cost_check"] == check)
                self.assertEqual([c["sent"] for c in cells[:first + 1]], [True] * (first + 1))
                rest = cells[first + 1:]
                self.assertEqual({c["profile_id"] for c in rest}, {"or-luna", "or-deepseek"})
                self.assertTrue(all(not c["sent"] and c["reason_code"] == "provider-stopped" for c in rest), rest[0])
                self.assertIn(rn.ROUTER_COST_STOPS[check], rest[0]["reason"])

    # -- unknown cost (GPT round 5 of #195, F3)

    def or_crash_then_resume(self, exc):
        fx = build(self, profiles=[or_profile()])
        state = {"sent": 0}

        def factory(profile):
            real = ct.openrouter_transport(profile["model"], profile["settings"], profile["route"],
                                           key="test-openrouter", timeout_s=30, opener=fx.http["openrouter"])

            def call(prompt):
                state["sent"] += 1
                if state["sent"] == 1:
                    raise exc
                return real(prompt)
            return call
        with self.assertRaises(type(exc)):
            fx.runner(transport_factory=factory).run()
        fx.runner(transport_factory=factory).run()
        return state["sent"], fx.cells()

    def test_an_interrupted_priced_openrouter_cell_is_unreconciled_and_stops_the_profile(self):
        sent, cells = self.or_crash_then_resume(KeyboardInterrupt())
        self.assertEqual(sent, 1)
        self.assertEqual(cells[0]["status"], "interrupted")
        self.assertEqual(cells[0]["provider_cost_check"], "unknown")
        self.assertEqual(cells[0]["spend"]["basis"], "reservation-kept-usage-unknown")
        self.assertTrue(cells[1:] and all(c["reason_code"] == "provider-stopped" for c in cells[1:]))
        self.assertTrue(all("provider-cost-unknown" in c["reason"] for c in cells[1:]))

    def test_an_answer_without_a_reported_cost_is_unreconciled_and_stops_the_profile(self):
        def respond(body):
            doc = or_doc(model=body["model"])
            del doc["usage"]["cost"]
            return doc
        fx = build(self, profiles=[or_profile()], respond=respond)
        fx.runner().run()
        cells = fx.cells()
        sent = [c for c in cells if c["sent"]]
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["provider_cost_check"], sent[0]["reason_code"], sent[0]["score"]),
                         ("unknown", "provider-cost-unknown", None))
        self.assertTrue(all(c["reason_code"] == "provider-stopped" for c in cells if not c["sent"]))

    def test_a_connection_lost_after_sending_is_unreconciled_and_stops_the_profile(self):
        import urllib.error
        fx = build(self, profiles=[or_profile()], respond=lambda body: urllib.error.URLError("reset"))
        fx.runner().run()
        cells = fx.cells()
        sent = [c for c in cells if c["sent"]]
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["reason_code"], sent[0]["provider_cost_check"]), ("connection", "unknown"))
        self.assertTrue(all(c["reason_code"] == "provider-stopped" for c in cells if not c["sent"]))

    def test_an_http_error_answer_without_a_cost_is_unreconciled_and_stops_the_profile(self):
        """An HTTP status means the request was sent. OpenRouter's pricing FAQ: an erroring attempt "is not charged for
        its model tokens", but "auxiliary services that already ran, such as web search or file parsing, may still be
        billed". So a sent call with no verified cost is unreconciled and stops the profile (GPT round 6 of #195)."""
        for status in (500, 503, 429):
            with self.subTest(status=status):
                fx = build(self, profiles=[or_profile()], respond=lambda body, status=status: http_error(status))
                fx.runner().run()
                cells = fx.cells()
                sent = [c for c in cells if c["sent"]]
                self.assertEqual(len(sent), 1)
                self.assertEqual((sent[0]["reason_code"], sent[0]["provider_cost_check"]), ("http-error", "unknown"))
                self.assertTrue(all(c["reason_code"] == "provider-stopped" and "provider-cost-unknown" in c["reason"]
                                    for c in cells if not c["sent"]))

    def test_a_call_refused_before_sending_is_not_an_unknown_cost(self):
        fx = build(self, profiles=[or_profile()], key_info={"data": {**KEY_INFO["data"], "limit": None}})
        fx.runner().run()
        cells = fx.cells()
        self.assertFalse(any(c["sent"] for c in cells))
        self.assertEqual({c["provider_cost_check"] for c in cells}, {None})
        self.assertEqual({c["reason_code"] for c in cells}, {"live-preconditions"})

    def test_a_non_live_preflight_reads_no_key_and_says_the_key_checks_are_unverified(self):
        """Preflight without --live opens no connection: the run key's limit and workspace are reported unverified,
        and are read only in live mode (GPT round 6 of #195)."""
        fx = build(self, profiles=[or_profile()])
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network")), \
                mock.patch("socket.create_connection", side_effect=AssertionError("network")):
            rows = fx.runner(live=False).preflight()
        self.assertEqual(fx.http["openrouter"].key_reads, [])
        self.assertEqual(rows[0]["unverified"], [ct.KEY_CHECKS_UNVERIFIED])
        self.assertFalse(any("credit limit" in b for b in rows[0]["live_blockers"]))
        rows = fx.runner(live=True).preflight()
        self.assertEqual(len(fx.http["openrouter"].key_reads), 1)
        self.assertEqual(rows[0]["unverified"], [])

    def test_the_key_limit_is_called_a_backstop_not_a_hard_cap(self):
        """OpenRouter's own measured example overshot a key limit before refusing; the runner's reservation is the
        admission bound and the key limit a backstop (GPT round 6 of #195)."""
        problems = ct.openrouter_key_problems({**KEY_INFO["data"], "limit": None, "limit_reset": "daily"},
                                              {"spend_allowance_usd": 10.0,
                                               ct.PLUGIN_FREE_FIELD: {"workspace_id": "ws-test"}},
                                              private_task_set=False)
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("backstop" in p and "hard cap" not in p for p in problems), problems)

    def test_the_report_and_the_runner_price_long_context_writes_alike(self):
        sheet = copy.deepcopy(SHEET)
        sheet["profiles"]["or-luna"]["long_context"] = {"threshold_input_tokens": 271999, "input_rate_per_mtok": 0.2,
                                                       "output_rate_per_mtok": 0.75, "cache_write_rate_per_mtok": 0.25}
        usage = {"input_tokens": 300000, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 300000},
                 "output_tokens": 700, "output_tokens_details": {"reasoning_tokens": 300}, "total_tokens": 300700,
                 "cost": 0.07}  # below the list charge; a priced OpenRouter answer with no cost is unreconciled
        fx = build(self, sheet=sheet, limits={"max_input_tokens": 10_000_000, "max_usd": 1000},
                   respond=lambda body: or_doc(model=body["model"], usage=usage))
        fx.runner().run()
        cells = fx.cells()
        per_cell = (300000 * 0.25 + 700 * 0.75) / 1e6
        self.assertTrue(all(abs(c["spend"]["usd"] - per_cell) < 1e-12 for c in cells), cells[0]["spend"])
        report = (fx.evidence / "report.md").read_text(encoding="utf-8")
        self.assertIn(f"- `or-luna`: ${len(cells) * per_cell:.4f} USD", report)

    def test_the_key_is_required(self):
        fx = build(self)
        fx.runner(env=ENV).run()
        self.assertTrue(all(c["status"] == "refused" for c in fx.cells()))
        self.assertEqual(fx.http["openrouter"].requests, [])

    def test_the_authorization_names_the_openrouter_endpoint(self):
        fx = build(self)
        fx.write_record("openrouter", endpoint="https://api.openai.com/v1/responses")
        fx.runner().run()
        self.assertTrue(all(c["status"] == "refused" for c in fx.cells()))
        self.assertEqual(fx.http["openrouter"].requests, [])

    def test_a_provider_mismatch_stops_the_profile(self):
        fx = build(self, profiles=[or_profile(), deepseek_profile()],
                   respond=lambda body: or_doc(model=body["model"], provider="Azure", selected=None))
        fx.runner().run()
        cells = fx.cells()
        sent = [c for c in cells if c["sent"]]
        self.assertEqual(len(sent), 2)  # the first cell of each profile, then each stops
        self.assertTrue(all(c["reason_code"] == "identity-mismatch" and c["score"] is None for c in sent))
        self.assertTrue(all(c["status"] == "refused" for c in cells if not c["sent"]))
        self.assertIn("or from an endpoint, other than", " ".join(c["reason"] or "" for c in cells if not c["sent"]))

    def test_a_402_before_any_answer_stops_the_provider(self):
        fx = build(self, profiles=[or_profile(), deepseek_profile()], respond=lambda body: http_error(402))
        fx.runner().run()
        self.assertEqual(len(fx.http["openrouter"].requests), 1)

    def test_a_route_that_allows_data_collection_needs_the_owners_listing(self):
        """DeepSeek's own API retains prompts, so under data_collection "deny" OpenRouter has no first-party endpoint
        (HTTP 404). A route may declare "allow"; the authorization must then list the profile."""
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        profile = or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", allow,
                             settings={"max_output_tokens": 2000})
        respond = lambda body: or_doc(model=body["model"], provider="DeepSeek", selected="DeepSeek")  # noqa: E731
        fx = build(self, profiles=[profile], respond=respond)
        fx.runner().run()  # the default record does not list it: refused, nothing sent
        self.assertTrue(all(c["status"] == "refused" for c in fx.cells()))
        self.assertIn("data_collection_allowed", " ".join(c["reason"] or "" for c in fx.cells()))
        self.assertEqual(fx.http["openrouter"].requests, [])
        fx = build(self, profiles=[profile], respond=respond)
        fx.write_record("openrouter", data_collection_allowed=["or-deepseek"])
        fx.runner().run()
        self.assertTrue(all(c["status"] == "completed" for c in fx.cells()), fx.cells()[0])
        self.assertEqual({r["body"]["provider"]["data_collection"] for r in fx.http["openrouter"].requests}, {"allow"})
        # listing a profile approves nothing for a profile whose route denies: it still sends "deny"
        fx = build(self, profiles=[deepseek_profile()], respond=respond)
        fx.write_record("openrouter", data_collection_allowed=["or-deepseek"])
        fx.runner().run()
        self.assertEqual({r["body"]["provider"]["data_collection"] for r in fx.http["openrouter"].requests}, {"deny"})

    def test_the_data_collection_listing_is_checked(self):
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        profile = or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", allow,
                             settings={"max_output_tokens": 2000})
        for bad in ("or-deepseek", ["or-deepseek", "or-deepseek"], [1], [""], {"or-deepseek": True}):
            fx = build(self, profiles=[profile])
            fx.write_record("openrouter", data_collection_allowed=bad)
            fx.runner().run()
            self.assertTrue(all(c["status"] == "refused" for c in fx.cells()), bad)
            self.assertEqual(fx.http["openrouter"].requests, [], bad)

    def test_the_record_charged_is_the_record_checked(self):
        """GPT on 64632e9, F1: the reservation re-read the authorization without checking it again, so a record
        changed after the cell's checks was charged and the cell sent. The record the reservation charges is now
        checked first; a changed record refuses the cell and nothing is sent."""
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        profile = or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", allow,
                             settings={"max_output_tokens": 2000})
        respond = lambda body: or_doc(model=body["model"], provider="DeepSeek", selected="DeepSeek")  # noqa: E731
        for change in ({}, {"status": "unqualified"}, {"data_collection_allowed": ["another-profile"]}):
            fx = build(self, profiles=[profile], respond=respond)
            fx.write_record("openrouter", data_collection_allowed=["or-deepseek"])
            runner = fx.runner()
            transport_for = runner._transport_for

            def checked_then_changed(p, change=change, fx=fx, transport_for=transport_for):
                fx.write_record("openrouter", **change)  # after the cell's checks, before its reservation
                return transport_for(p)

            runner._transport_for = checked_then_changed
            runner.run()
            self.assertEqual(fx.http["openrouter"].requests, [], change)
            self.assertTrue(all(c["status"] == "refused" and not c["sent"] for c in fx.cells()), change)
            self.assertIn("authorization", " ".join(c["reason"] or "" for c in fx.cells()), change)

    def test_a_record_that_expires_before_the_reservation_is_not_charged(self):
        """GPT on 90c911a, F1: the reservation's check reused the time taken at the cell's start, so a record that
        expired while the cell was prepared was still charged and the cell sent. The reservation now checks the
        record against the clock read at that moment: one unsent refusal, no reservation, no request."""
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        profile = or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", allow,
                             settings={"max_output_tokens": 2000})
        respond = lambda body: or_doc(model=body["model"], provider="DeepSeek", selected="DeepSeek")  # noqa: E731
        fx = build(self, profiles=[profile], respond=respond)
        clock = base.Clock()
        expires = clock.now + timedelta(minutes=30)
        fx.write_record("openrouter", data_collection_allowed=["or-deepseek"],
                        expires_at=expires.strftime("%Y-%m-%dT%H:%M:%SZ"))
        runner = fx.runner(clock=clock)
        transport_for = runner._transport_for

        def checked_then_late(p):
            clock.now = expires + timedelta(minutes=1)  # the cell's checks passed; preparing it outlived the record
            return transport_for(p)

        runner._transport_for = checked_then_late
        runner.run()
        self.assertEqual(fx.http["openrouter"].requests, [])
        cells = fx.cells()
        self.assertTrue(all(c["status"] == "refused" and not c["sent"] for c in cells), cells)
        self.assertIn("not current", " ".join(c["reason"] or "" for c in cells))
        # the file did not change, only the clock moved: the reason says the check failed, not that it changed
        # remedy first since round 13 of #195: "<lead>; to fix: <remedy>. Detail: <the check that failed>"
        self.assertTrue(cells[0]["reason"].startswith("the authorization no longer passed at the reservation; to fix: "
                                                      "qualify the authorization record. Detail: "), cells[0]["reason"])
        self.assertIn("is not current", cells[0]["reason"])
        ledgers = list((fx.private / "authorization-ledgers").glob("*.jsonl"))
        reserved = [line for path in ledgers for line in path.read_text(encoding="utf-8").splitlines()
                    if '"reserve"' in line]
        self.assertEqual(reserved, [])

    def test_a_record_that_expires_while_the_ledger_is_awaited_is_not_charged(self):
        """GPT on 747c557, F1: the record was checked before reserve() opened and locked the spend ledger, so a record
        that expired while the ledger was awaited was still charged and the cell sent. The record is now checked
        against the clock again inside the ledger lock, after the scan and before the reservation is written. The
        clock moves while the lock is awaited, so a check moved back between opening and locking fails this test
        (GPT on 1d5fa9b, P3)."""
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        profile = or_profile("or-deepseek", "deepseek/deepseek-v4.1-flash-1017", allow,
                             settings={"max_output_tokens": 2000})
        respond = lambda body: or_doc(model=body["model"], provider="DeepSeek", selected="DeepSeek")  # noqa: E731
        fx = build(self, profiles=[profile], respond=respond)
        clock = base.Clock()
        expires = clock.now + timedelta(minutes=30)
        fx.write_record("openrouter", data_collection_allowed=["or-deepseek"],
                        expires_at=expires.strftime("%Y-%m-%dT%H:%M:%SZ"))
        runner = fx.runner(clock=clock)
        real_lock = rn._lock

        def slow_lock(handle):  # every check before the lock passed; the lock is awaited past the expiry
            clock.now = expires + timedelta(minutes=1)  # the clock moves only once the ledger is opened and
            return real_lock(handle)  # its lock requested, so a check made before the lock still passes (GPT, P3)

        with mock.patch.object(rn, "_lock", slow_lock):
            runner.run()
        self.assertEqual(fx.http["openrouter"].requests, [])
        cells = fx.cells()
        self.assertTrue(all(c["status"] == "refused" and not c["sent"] for c in cells), cells)
        self.assertIn("not current", " ".join(c["reason"] or "" for c in cells))
        ledgers = list((fx.private / "authorization-ledgers").glob("*.jsonl"))
        reserved = [line for path in ledgers for line in path.read_text(encoding="utf-8").splitlines()
                    if '"reserve"' in line]
        self.assertEqual(reserved, [])

    def test_a_private_set_is_never_sent_to_a_route_that_allows_collection(self):
        allow = {**DEEPSEEK_ROUTE, "data_collection": "allow"}
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.openrouter_payload("deepseek/deepseek-v4.1-flash-1017", "p", {"max_output_tokens": 10}, allow,
                                  private_task_set=True)
        self.assertEqual((caught.exception.reason, caught.exception.sent), ("private-egress", False))
        record = {"schema_version": 1, "provider": "openrouter", "status": "qualified",
                  "endpoint": ct.ENDPOINTS["openrouter"], "manifest_sha256": "a" * 64, "profiles": ["or-deepseek"],
                  "spend_allowance_usd": 1.0, "max_calls": 1, "approved_by": "t", "approved_at": "2026-01-01T00:00:00Z",
                  "expires_at": "2099-01-01T00:00:00Z", "notes": [], "private_task_sets": "approved",
                  "data_collection_allowed": ["or-deepseek"],
                  # #195's plugin statement, required on every OpenRouter record (within 24 h of the test clock)
                  ct.PLUGIN_FREE_FIELD: {"workspace_id": "ws-test", "checked_at": "2026-11-28T06:00:00Z"}}
        with self.assertRaises(ct.TransportFailure) as caught:
            ct.guard_authorization("openrouter", record, manifest_sha256="a" * 64, profile_id="or-deepseek",
                                   endpoint=None, now=base.Clock().wall(), private_task_set=True,
                                   data_collection="allow")
        self.assertEqual(caught.exception.reason, "private-egress")
        self.assertIs(ct.guard_authorization("openrouter", record, manifest_sha256="a" * 64, profile_id="or-deepseek",
                                             endpoint=None, now=base.Clock().wall(), data_collection="allow"), record)

    def test_the_runner_sends_zdr_for_a_private_set(self):
        fx = build(self)
        runner = fx.runner()
        runner.private_set = True
        runner._live_transport(runner.profiles["or-luna"])("p")
        self.assertIs(fx.http["openrouter"].requests[-1]["body"]["provider"].get("zdr"), True)
        public = fx.runner(run_id="mc-test-run-2")
        public._live_transport(public.profiles["or-luna"])("p")
        self.assertNotIn("zdr", fx.http["openrouter"].requests[-1]["body"]["provider"])

    def test_a_private_set_is_refused_without_the_private_approval(self):
        fx = build(self)
        runner = fx.runner()
        runner.private_set = True
        self.assertTrue(any("private_task_sets" in r for r in runner.live_blockers(
            runner.profiles["or-luna"], base.Clock().wall())))


# --------------------------------------------------------------------------- price sheet

def endpoint(tag, provider, dated, *, prompt="0.0000001", completion="0.0000005", write="0.000000125", tier=None,
             discount=0, quantization="unknown"):
    return {"name": f"{provider} | {dated}", "model_id": dated.rsplit("-", 1)[0], "tag": tag, "provider_name": provider,
            "service_tier": tier, "quantization": quantization, "status": 0,
            "pricing": {"prompt": prompt, "completion": completion, "input_cache_read": "0.00000001",
                        "input_cache_write": write, "discount": discount}}


def endpoints_doc(model="openai/gpt-6-luna", dated="openai/gpt-6-luna-20260922", extra=()):
    rows = [endpoint("openai/flex", "OpenAI", dated, prompt="0.00000005", tier="flex"),
            endpoint("azure", "Azure", dated),
            endpoint("openai", "OpenAI", dated),
            endpoint("openai/fast", "OpenAI", dated, prompt="0.0000002", tier="priority"), *extra]
    return {"data": {"id": model, "name": "OpenAI: GPT-6 Luna", "endpoints": rows}}


DEEPSEEK_MODEL = "deepseek/deepseek-v4.1-flash-1017"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday"]
DEEPSEEK_WINDOWS = [  # GET /api/v1/models/deepseek/deepseek-v4.1-flash-1017/endpoints, the `deepseek` endpoint, 2026-12-06
    {"utc_days": ["saturday", "sunday"], "prompt": "0.00000015", "completion": "0.0000006",
     "input_cache_read": "0.000000003"},
    {"utc_start": 0, "utc_end": 100, "utc_days": WEEKDAYS, "prompt": "0.00000015", "completion": "0.0000006",
     "input_cache_read": "0.000000003"},
    {"utc_start": 100, "utc_end": 400, "utc_days": WEEKDAYS, "prompt": "0.0000003", "completion": "0.0000012",
     "input_cache_read": "0.000000006"},
    {"utc_start": 400, "utc_end": 600, "utc_days": WEEKDAYS, "prompt": "0.00000015", "completion": "0.0000006",
     "input_cache_read": "0.000000003"},
    {"utc_start": 600, "utc_end": 1000, "utc_days": WEEKDAYS, "prompt": "0.0000003", "completion": "0.0000012",
     "input_cache_read": "0.000000006"},
    {"utc_start": 1000, "utc_end": 0, "utc_days": WEEKDAYS, "prompt": "0.00000015", "completion": "0.0000006",
     "input_cache_read": "0.000000003"}]


def deepseek_endpoints_doc(windows=None):
    """DeepSeek's own endpoint as listed on 2026-12-06 (base $0.15/$0.60, no cache-write price), beside a quantized
    third-party host the base slug never reaches."""
    dated = "deepseek/deepseek-v4.1-flash-20261017"
    own = {"name": f"DeepSeek | {dated}", "tag": "deepseek", "provider_name": "DeepSeek", "service_tier": None,
           "quantization": "unknown",
           "pricing": {"prompt": "0.00000015", "completion": "0.0000006", "input_cache_read": "0.000000003",
                       "discount": 0, "overrides": copy.deepcopy(DEEPSEEK_WINDOWS if windows is None else windows)}}
    host = endpoint("cohere/fp8", "Cohere", dated, prompt="0.000000045", completion="0.00000027", quantization="fp8")
    return {"data": {"id": DEEPSEEK_MODEL, "name": "DeepSeek: V4.1 Flash", "endpoints": [host, own]}}


def xai_endpoints_doc():
    """The shape of `GET /api/v1/models/x-ai/grok-4.20/endpoints` as read on 2026-12-06: the standard `xai` endpoint, its
    `xai/zdr` sibling at the same pricing, and two priority tiers; no cache-write price is listed."""
    def xai(tag, tier, prompt, completion, long_prompt, long_completion):
        return {"name": "xAI | x-ai/grok-4.20-20260309", "tag": tag, "provider_name": "xAI", "service_tier": tier,
                "quantization": "unknown",
                "pricing": {"prompt": prompt, "completion": completion, "web_search": "0.005",
                            "input_cache_read": "0.0000002", "discount": 0,
                            "overrides": [{"min_prompt_tokens": 200000, "prompt": long_prompt,
                                           "completion": long_completion}]}}
    standard = ("0.00000125", "0.0000025", "0.0000025", "0.000005")
    priority = ("0.0000025", "0.000005", "0.000005", "0.00001")
    rows = [xai("xai/zdr", None, *standard), xai("xai", None, *standard),
            xai("xai/zdr/priority", "priority", *priority), xai("xai/priority", "priority", *priority)]
    return {"data": {"id": "x-ai/grok-4.20", "name": "xAI: Grok 4.20", "endpoints": rows}}


class PriceSheet(unittest.TestCase):
    def test_the_standard_first_party_endpoint_is_priced(self):
        row = op.row_from_endpoints(endpoints_doc(), "openai/gpt-6-luna", "openai")
        self.assertEqual(row["model"], "openai/gpt-6-luna")
        self.assertEqual((row["provider_slug"], row["provider_name"], row["endpoint_model"], row["service_tier"]),
                         ("openai", "OpenAI", "openai/gpt-6-luna-20260922", None))
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"], row["cache_write_rate_per_mtok"]),
                         (0.1, 0.5, 0.125))

    def test_no_write_price_is_priced_at_the_input_rate(self):
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"]["input_cache_write"] = None
        row = op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        self.assertEqual(row["cache_write_rate_per_mtok"], row["input_rate_per_mtok"])
        self.assertIn("no cache-write price", row["cache_write_note"])

    def test_refusals(self):
        cases = [
            (endpoints_doc(model="openai/gpt-6.1-sol"), "openai/gpt-6-luna", "openai", "names model"),
            (endpoints_doc(), "openai/gpt-6-luna", "deepseek", "provider slug of the model's maker"),
            (endpoints_doc(model="deepseek/x"), "deepseek/x", "deepseek", "no standard"),
            (endpoints_doc(extra=[endpoint("openai/eu", "OpenAI", "openai/gpt-6-luna-20260922",
                                           prompt="0.00000011")]),
             "openai/gpt-6-luna", "openai", "more than one"),
            (endpoints_doc(extra=[endpoint("openai", "OpenAI", "openai/gpt-6-luna-20260922")]),
             "openai/gpt-6-luna", "openai", "more than one"),
        ]
        for doc, model, slug, words in cases:
            with self.assertRaisesRegex(op.PriceSheetError, words):
                op.row_from_endpoints(doc, model, slug)
        for change, words in ((("pricing", "discount", 0.5), "discount"), (("pricing", "prompt", "-1"), "rate"),
                              (("pricing", "completion", "abc"), "rate"), (("name", None, "OpenAI"), "name"),
                              (("name", None, "OpenAI | azure/gpt-6-luna"), "name"),
                              (("provider_name", None, "Open\nAI"), "provider_name")):
            doc = endpoints_doc()
            target = doc["data"]["endpoints"][2]
            key, sub, value = change
            if sub is None:
                target[key] = value
            else:
                target[key][sub] = value
            with self.assertRaisesRegex(op.PriceSheetError, words):
                op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")

    def test_xai_is_priced_from_its_own_endpoint_with_its_identical_zdr_sibling(self):
        """The listing as read lists a nonzero web_search price. The request disables the web plugin, but an
        administrator-enforced default blocks that per-request disable, so the row cannot bound it and the listing
        refuses (GPT rounds 3-4 of #195); Grok stays unpriceable until the owner decides otherwise. The rest of the shape is checked on a copy whose
        web_search price is zero (synthetic: it does not claim xAI lists that)."""
        with self.assertRaisesRegex(op.PriceSheetError, "'web_search' fee of '0.005'"):
            op.row_from_endpoints(xai_endpoints_doc(), "x-ai/grok-4.20", "xai")
        doc = xai_endpoints_doc()
        for e in doc["data"]["endpoints"]:
            e["pricing"]["web_search"] = "0"
        row = op.row_from_endpoints(doc, "x-ai/grok-4.20", "xai")
        self.assertEqual((row["provider_slug"], row["provider_name"], row["endpoint_model"], row["service_tier"]),
                         ("xai", "xAI", "x-ai/grok-4.20-20260309", None))
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"], row["cache_write_rate_per_mtok"]),
                         (1.25, 2.5, 1.25))
        # no write price is listed, so the long-context write rate is its input rate (GPT round 1 of #195, F1)
        self.assertEqual(row["long_context"], {"threshold_input_tokens": 199999, "input_rate_per_mtok": 2.5,
                                               "output_rate_per_mtok": 5.0, "cache_write_rate_per_mtok": 2.5})
        self.assertEqual(row["sibling_endpoints"], ["xai/zdr"])
        self.assertNotIn("unrequested_prices_note", row)
        with self.assertRaisesRegex(op.PriceSheetError, "provider slug of the model's maker"):
            op.row_from_endpoints(doc, "x-ai/grok-4.20", "x-ai")

    def test_a_reserved_slug_alias_prices_no_model_namespace(self):
        """A listing for `xai/grok-4.20` priced at `xai` refuses: `xai` is reserved for `x-ai/...` (GPT review of #194,
        F1). The fixture is synthetic; it does not claim OpenRouter serves such an id."""
        doc = xai_endpoints_doc()
        doc["data"]["id"] = "xai/grok-4.20"
        for endpoint in doc["data"]["endpoints"]:
            endpoint["name"] = "xAI | xai/grok-4.20-20260309"
        with self.assertRaisesRegex(op.PriceSheetError, "reserved"):
            op.row_from_endpoints(doc, "xai/grok-4.20", "xai")

    def test_a_sibling_is_accepted_only_when_one_row_prices_it(self):
        row = op.row_from_endpoints(endpoints_doc(extra=[endpoint("openai/eu", "OpenAI", "openai/gpt-6-luna-20260922")]),
                                    "openai/gpt-6-luna", "openai")
        self.assertEqual(row["sibling_endpoints"], ["openai/eu"])
        self.assertNotIn("sibling_endpoints", op.row_from_endpoints(endpoints_doc(), "openai/gpt-6-luna", "openai"))
        changes = (("provider_name", "xAI EU"), ("name", "xAI | x-ai/grok-4.20-20991231"), ("quantization", "fp8"),
                   ("pricing", "prompt", "0.0000013"), ("pricing", "discount", 0.1),
                   ("pricing", "overrides", []), ("pricing", None))
        for change in changes:
            doc = xai_endpoints_doc()
            sibling = next(e for e in doc["data"]["endpoints"] if e["tag"] == "xai/zdr")
            if len(change) == 3:
                sibling[change[0]][change[1]] = change[2]
            else:
                sibling[change[0]] = change[1]
            with self.assertRaisesRegex(op.PriceSheetError, "more than one non-tier endpoint", msg=str(change)):
                op.row_from_endpoints(doc, "x-ai/grok-4.20", "xai")

    def test_a_sibling_matches_only_with_the_same_json_types(self):
        """Sibling pricing is compared type-strictly and recursively: JSON false is not 0, true is not 1, and 0 is not
        0.0, so a sibling cannot carry a value the standard endpoint's checks never saw (GPT round 3 of #195)."""
        window = {"utc_start": 0, "utc_end": 100, "utc_days": ["monday"], "prompt": "0.0000001"}
        cases = [  # (standard pricing change, sibling pricing change)
            (lambda p: None, lambda p: p.update(discount=False)),
            (lambda p: None, lambda p: p.update(discount=0.0)),
            (lambda p: p.update(overrides=[dict(window)]), lambda p: p.update(overrides=[{**window, "utc_start": False}])),
            (lambda p: p.update(overrides=[{**window, "utc_end": 1}]),
             lambda p: p.update(overrides=[{**window, "utc_end": True}])),
            (lambda p: p.update(overrides=[dict(window)]), lambda p: p.update(overrides=[{**window, "utc_end": 100.0}])),
        ]
        for standard_change, sibling_change in cases:
            doc = endpoints_doc(extra=[endpoint("openai/eu", "OpenAI", "openai/gpt-6-luna-20260922")])
            standard_change(doc["data"]["endpoints"][2]["pricing"])
            sibling = doc["data"]["endpoints"][-1]
            sibling["pricing"] = copy.deepcopy(doc["data"]["endpoints"][2]["pricing"])
            sibling_change(sibling["pricing"])
            self.assertEqual(sibling["pricing"], doc["data"]["endpoints"][2]["pricing"])  # equal to Python's ==
            with self.assertRaisesRegex(op.PriceSheetError, "more than one non-tier endpoint"):
                op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        doc = endpoints_doc(extra=[endpoint("openai/eu", "OpenAI", "openai/gpt-6-luna-20260922")])
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [dict(window)]
        doc["data"]["endpoints"][-1]["pricing"]["overrides"] = [dict(window)]
        self.assertEqual(op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")["sibling_endpoints"], ["openai/eu"])

    def test_long_context_and_time_of_day_overrides(self):
        doc = endpoints_doc()
        long_context = {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
                        "input_cache_write": "0.00000025"}
        # beside a window, even a lowering one, it refuses (GPT round 2 of #195, F1)
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [
            long_context, {"utc_days": ["saturday"], "prompt": "0.00000005", "completion": "0.00000025"}]
        with self.assertRaisesRegex(op.PriceSheetError, "how the two combine is not listed"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [long_context]
        row = op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        self.assertEqual(row["long_context"], {"threshold_input_tokens": 271999, "input_rate_per_mtok": 0.2,
                                               "output_rate_per_mtok": 0.75, "cache_write_rate_per_mtok": 0.25})
        self.assertNotIn("price_overrides_note", row)
        self.assertEqual(rn._reservation_usd(row, 300000, 0), 300000 * 0.25 / 1e6)  # long-context write rate
        self.assertEqual(rn._reservation_usd(row, 1000, 0), 1000 * 0.125 / 1e6)
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [{"utc_days": ["monday"], "prompt": "0.000001"}]
        with self.assertRaisesRegex(op.PriceSheetError, "does not restate the listed cache-write price"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = "x"
        with self.assertRaisesRegex(op.PriceSheetError, "overrides"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")

    def test_a_window_above_the_base_is_priced_at_the_dearest_window(self):
        """DeepSeek's listing on 2026-12-06: base $0.15/$0.60, two weekday windows at $0.30/$1.20, no write price."""
        row = op.row_from_endpoints(deepseek_endpoints_doc(), DEEPSEEK_MODEL, "deepseek")
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"], row["cache_write_rate_per_mtok"]),
                         (0.3, 1.2, 0.3))
        self.assertEqual(row["listed_base"], {"input_rate_per_mtok": 0.15, "output_rate_per_mtok": 0.6,
                                              "cache_write_rate_per_mtok": 0.15})
        self.assertIn("6 time-of-day price window(s); 2 raise a rate", row["price_overrides_note"])
        self.assertNotIn("long_context", row)
        self.assertEqual(rn._reservation_usd(row, 1_000_000, 1_000_000), 0.3 + 1.2)
        # rate by rate: one window raises only the input, another only the output
        doc = deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "prompt": "0.0000004", "completion": "0.0000006"},
                                              {"utc_start": 100, "utc_end": 400, "prompt": "0.00000015",
                                               "completion": "0.000002"}])
        row = op.row_from_endpoints(doc, DEEPSEEK_MODEL, "deepseek")
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"], row["cache_write_rate_per_mtok"]),
                         (0.4, 2.0, 0.4))
        # windows at or below the base keep the base, as before
        doc = deepseek_endpoints_doc(windows=[{"utc_days": ["sunday"], "prompt": "0.0000001", "completion": "0.0000006"}])
        row = op.row_from_endpoints(doc, DEEPSEEK_MODEL, "deepseek")
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"]), (0.15, 0.6))
        self.assertNotIn("listed_base", row)
        self.assertIn("each at or below the base rates", row["price_overrides_note"])

    def test_a_raising_window_with_a_listed_write_price_must_restate_it(self):
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [
            {"utc_days": ["monday"], "prompt": "0.0000002", "input_cache_write": "0.0000003"}]
        row = op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        self.assertEqual((row["input_rate_per_mtok"], row["cache_write_rate_per_mtok"]), (0.2, 0.3))
        self.assertEqual(row["listed_base"]["cache_write_rate_per_mtok"], 0.125)

    def test_unreadable_or_uncombinable_windows_refuse(self):
        cases = [
            ([{"prompt": "0.0000003"}], "neither long-context pricing nor a readable"),
            ([{"utc_days": ["funday"], "prompt": "0.0000003"}], "readable"),
            ([{"utc_days": [], "prompt": "0.0000003"}], "readable"),
            ([{"utc_days": "monday", "prompt": "0.0000003"}], "readable"),
            ([{"utc_start": 2500, "prompt": "0.0000003"}], "readable"),
            ([{"utc_start": 175, "prompt": "0.0000003"}], "readable"),
            ([{"utc_end": True, "prompt": "0.0000003"}], "readable"),
            ([{"utc_days": ["monday"], "prompt": "-1"}], "rate"),
            ([{"min_prompt_tokens": 100000, "utc_days": ["monday"], "prompt": "0.0000003", "completion": "0.000002"}],
             "long-context override is malformed"),
            ([{"min_prompt_tokens": 100000, "prompt": "0.0000003", "completion": "0.000002"},
              {"utc_days": ["monday"], "prompt": "0.0000003"}], "how the two combine is not listed"),
        ]
        for windows, words in cases:
            with self.assertRaisesRegex(op.PriceSheetError, words, msg=str(windows)):
                op.row_from_endpoints(deepseek_endpoints_doc(windows=windows), DEEPSEEK_MODEL, "deepseek")

    def test_any_time_of_day_window_beside_long_context_pricing_refuses(self):
        """Which applies to a long prompt inside a window (the window, the long-context tier, or neither) is not listed,
        so no row bounds every prompt length: any window beside a long-context override refuses, a lowering one too
        (GPT round 2 of #195, F1). A window below the base can still exceed the long-context rate."""
        long_context = {"min_prompt_tokens": 100000, "prompt": "0.0000002", "completion": "0.0000008"}
        cases = [
            [{**long_context, "prompt": "0.0000003", "completion": "0.000002"},
             {"utc_days": ["monday"], "prompt": "0.0000001"}],                      # a window that only lowers
            [long_context, {"utc_days": ["monday"], "prompt": "0.00000014"}],        # below the base, above nothing
            [{**long_context, "prompt": "0.0000001"},                                 # a declining tier ...
             {"utc_start": 100, "utc_end": 400, "prompt": "0.00000012"}],           # ... below a lowering window
            [{"utc_days": ["sunday"], "completion": "0.0000005"}, long_context],     # listed in either order
        ]
        for windows in cases:
            with self.assertRaisesRegex(op.PriceSheetError, "how the two combine is not listed", msg=str(windows)):
                op.row_from_endpoints(deepseek_endpoints_doc(windows=windows), DEEPSEEK_MODEL, "deepseek")
        # each alone is still priced: the pinned DeepSeek shape (windows only) and a long-context override only
        self.assertNotIn("long_context", op.row_from_endpoints(deepseek_endpoints_doc(), DEEPSEEK_MODEL, "deepseek"))
        row = op.row_from_endpoints(deepseek_endpoints_doc(windows=[long_context]), DEEPSEEK_MODEL, "deepseek")
        self.assertEqual(row["long_context"]["threshold_input_tokens"], 99999)

    def test_with_no_listed_write_price_a_window_write_rate_above_its_input_is_kept(self):
        """No base write price: a window's explicit write rate counts, and an unlisted one follows that window's input
        rate; the row's write rate is the dearest of them (GPT round 1, F1)."""
        cases = [  # (windows, expected row write rate)
            ([{"utc_days": ["monday"], "prompt": "0.0000003", "completion": "0.0000012",
               "input_cache_write": "0.0000005"}], 0.5),
            ([{"utc_days": ["monday"], "input_cache_write": "0.0000004"}], 0.4),  # raises only the write rate
            ([{"utc_days": ["monday"], "prompt": "0.0000003", "input_cache_write": "0.0000002"},
              {"utc_days": ["tuesday"], "prompt": "0.0000002"}], 0.2),
            ([*copy.deepcopy(DEEPSEEK_WINDOWS), {"utc_days": ["sunday"], "input_cache_write": "0.0000007"}], 0.7),
        ]
        for windows, write in cases:
            row = op.row_from_endpoints(deepseek_endpoints_doc(windows=windows), DEEPSEEK_MODEL, "deepseek")
            self.assertEqual(row["cache_write_rate_per_mtok"], write, msg=str(windows))
            self.assertEqual(row["listed_base"]["cache_write_rate_per_mtok"], 0.15)
        pinned = json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"]["deepseek-v4.1-flash-1017"]
        status, lines = op.compare_row(pinned, op.row_from_endpoints(deepseek_endpoints_doc(windows=cases[0][0]),
                                                                     DEEPSEEK_MODEL, "deepseek"))
        self.assertEqual(status, "exceeds")
        self.assertIn("cache write at 0+ prompt tokens: now 0.5 > pinned 0.3 per Mtok", lines)

    def test_with_no_listed_write_price_a_long_context_write_follows_its_input_rate(self):
        """An unlisted write price follows the input rate above a long-context threshold too, and a listed one must be
        restated by the long-context override (its write rate there is otherwise not known)."""
        row = op.row_from_endpoints(deepseek_endpoints_doc(windows=[
            {"min_prompt_tokens": 100000, "prompt": "0.0000003", "completion": "0.000002"}]), DEEPSEEK_MODEL, "deepseek")
        self.assertEqual(row["long_context"]["cache_write_rate_per_mtok"], 0.3)
        self.assertEqual(rn.pricing.cache_write_rate(row, 200000), 0.3)
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [
            {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075"}]
        with self.assertRaisesRegex(op.PriceSheetError, "does not restate the listed cache-write price"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")

    def test_billable_fields_the_reader_does_not_model_refuse(self):
        """A price or condition the reader does not model refuses unless it is a zero rate; a cache-read rate above the
        lowest input rate the row charges refuses, since cache reads are charged at the input rate (GPT round 1, F2)."""
        def luna(change):
            doc = endpoints_doc()
            change(doc["data"]["endpoints"][2]["pricing"])
            return doc

        refused = [
            (luna(lambda p: p.update(request="0.001")), "openai", "'request'"),
            (luna(lambda p: p.update(web_search="0.01")), "openai", "'web_search'"),
            (luna(lambda p: p.update(internal_reasoning="0.000001")), "openai", "'internal_reasoning'"),
            (luna(lambda p: p.update(image="0.0001")), "openai", "'image'"),
            (luna(lambda p: p.update(tiers=[])), "openai", "'tiers'"),
            (luna(lambda p: p.update(request=0)), "openai", "'request'"),  # not a decimal string
            (luna(lambda p: p.update(input_cache_read="0.0000002")), "openai", "cache-read"),
            (luna(lambda p: p.update(input_cache_read="abc")), "openai", "rate"),
            (luna(lambda p: p.update(overrides=[
                {"min_prompt_tokens": 272000, "max_prompt_tokens": 500000, "prompt": "0.0000002",
                 "completion": "0.00000075", "input_cache_write": "0.00000025"}])), "openai", "'max_prompt_tokens'"),
            (luna(lambda p: p.update(overrides=[
                {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
                 "input_cache_write": "0.00000025", "request": "0.01"}])), "openai", "'request'"),
            (luna(lambda p: p.update(overrides=[  # a long-context read above the short-prompt input rate
                {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
                 "input_cache_write": "0.00000025", "input_cache_read": "0.00000015"}])), "openai", "cache-read"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "prompt": "0.0000003", "request": "0.001"}]),
             "deepseek", "'request'"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "region": "eu", "prompt": "0.0000001"}]),
             "deepseek", "'region'"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "min_completion_tokens": 1000,
                                              "prompt": "0.0000001"}]), "deepseek", "'min_completion_tokens'"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "prompt": "0.0000001",
                                              "input_cache_read": "0.0000004"}]), "deepseek", "cache-read"),
        ]
        for doc, slug, words in refused:
            model = DEEPSEEK_MODEL if slug == "deepseek" else "openai/gpt-6-luna"
            with self.assertRaisesRegex(op.PriceSheetError, words, msg=words):
                op.row_from_endpoints(doc, model, slug)

    def test_only_recognized_additive_fees_are_exempt_at_zero(self):
        """A zero value exempts only a recognized additive fee (request, image, image_output, audio, input_audio_cache,
        internal_reasoning); an unknown or condition-like key refuses whatever its value, since zero can be a
        meaningful condition (GPT round 2 of #195, F2)."""
        def luna(change):
            doc = endpoints_doc()
            change(doc["data"]["endpoints"][2]["pricing"])
            return doc
        lc = {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
              "input_cache_write": "0.00000025"}
        refused = [
            (luna(lambda p: p.update(max_prompt_tokens="0")), "openai", "'max_prompt_tokens'"),
            (luna(lambda p: p.update(foo="0")), "openai", "'foo'"),
            (luna(lambda p: p.update(min_completion_tokens="0.0")), "openai", "'min_completion_tokens'"),
            (luna(lambda p: p.update(overrides=[{**lc, "max_prompt_tokens": "0"}])), "openai", "'max_prompt_tokens'"),
            (luna(lambda p: p.update(overrides=[{**lc, "region": "0"}])), "openai", "'region'"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "prompt": "0.0000001", "utc_tz": "0"}]),
             "deepseek", "'utc_tz'"),
            (deepseek_endpoints_doc(windows=[{"utc_days": ["monday"], "prompt": "0.0000001", "user_tier": "0"}]),
             "deepseek", "'user_tier'"),
            (luna(lambda p: p.update(request="0.001")), "openai", "'request'"),  # a known fee, nonzero
        ]
        for doc, slug, words in refused:
            model = DEEPSEEK_MODEL if slug == "deepseek" else "openai/gpt-6-luna"
            with self.assertRaisesRegex(op.PriceSheetError, words, msg=words):
                op.row_from_endpoints(doc, model, slug)
        fees = {k: "0" for k in ("request", "image", "image_output", "audio", "input_audio_cache",
                                 "internal_reasoning", "web_search")}
        self.assertEqual(set(fees), op.ADDITIVE_FEES)
        row = op.row_from_endpoints(luna(lambda p: p.update(fees, overrides=[{**lc, **fees}])), "openai/gpt-6-luna",
                                    "openai")
        self.assertEqual(row["input_rate_per_mtok"], 0.1)

    def test_every_shape_the_pinned_sheet_uses_is_accepted(self):
        """The pinned rows' shapes: OpenAI's standard endpoint (prompt, completion, cache read and write, discount, a
        long-context override restating every rate) and DeepSeek's (no write price, time-of-day windows with a cache
        read), with zero-rated fields the reader does not model."""
        zeros = {"request": "0", "image": "0", "web_search": "0", "internal_reasoning": "0", "audio": "0.0"}
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"].update(zeros, overrides=[
            {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
             "input_cache_read": "0.00000002", "input_cache_write": "0.00000025", **zeros}])
        row = op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        self.assertNotIn("unrequested_prices_note", row)
        pinned = json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"]
        self.assertEqual(op.compare_row(pinned["gpt-6-luna-medium"], row), ("within", []))
        windows = [{**w, **zeros} for w in DEEPSEEK_WINDOWS]
        doc = deepseek_endpoints_doc(windows=windows)
        doc["data"]["endpoints"][1]["pricing"].update(zeros)
        row = op.row_from_endpoints(doc, DEEPSEEK_MODEL, "deepseek")
        self.assertEqual(op.compare_row(pinned["deepseek-v4.1-flash-1017"], row), ("within", []))
        self.assertEqual(op.compare_row(pinned["deepseek-v4.1-flash-1017"],
                                        op.row_from_endpoints(deepseek_endpoints_doc(), DEEPSEEK_MODEL, "deepseek")),
                         ("within", []))

    def test_an_invalid_pinned_write_rate_is_never_within(self):
        """A pinned write rate that is not a finite non-negative number refuses rather than bounding (GPT round 1,
        F3)."""
        sheet = json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"]
        current = op.row_from_endpoints(deepseek_endpoints_doc(), DEEPSEEK_MODEL, "deepseek")
        for bad in (float("nan"), float("inf"), -1.0, "0.3", True, None):
            pinned = {**sheet["deepseek-v4.1-flash-1017"], "cache_write_rate_per_mtok": bad}
            with self.assertRaises(rn.pricing.UnpriceableProfile, msg=repr(bad)):
                op.compare_row(pinned, current)
        luna = sheet["gpt-6-luna-medium"]
        for bad in (float("nan"), float("inf"), -1.0, "0.25", False, None):
            pinned = copy.deepcopy(luna)
            pinned["long_context"]["cache_write_rate_per_mtok"] = bad
            with self.assertRaises(rn.pricing.UnpriceableProfile, msg=repr(bad)):
                op.compare_row(pinned, copy.deepcopy(luna))

    def test_the_report_prices_long_context_writes_as_the_runner_does(self):
        row = json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"]["gpt-6.1-sol-medium"]
        self.assertEqual(rn._usd(row, 300000, 0, 300000), 1.5)
        self.assertEqual(rn._usd(row, 1000, 0, 1000), 1000 * 2.5 / 1e6)
        self.assertEqual(rn.pricing.cache_write_rate(row, 300000), 5.0)
        self.assertEqual(rn.pricing.cache_write_rate(row, 1000), 2.5)

    def test_a_quantized_endpoint_or_a_bool_discount_refuses(self):
        for quantization in ("fp4", "fp8", "int8", "mxfp4"):
            doc = endpoints_doc()
            doc["data"]["endpoints"][2]["quantization"] = quantization
            with self.assertRaisesRegex(op.PriceSheetError, "quantiz"):
                op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"]["discount"] = False
        with self.assertRaisesRegex(op.PriceSheetError, "discount"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")

    def test_build_sheet_fetches_each_model_once_with_no_key(self):
        calls = []

        class Opener:
            def open(self, request, timeout):
                calls.append((request.full_url, dict(request.header_items())))
                return base.Response(json.dumps(endpoints_doc()).encode("utf-8"))
        sheet = op.build_sheet([("gpt-6-luna-medium", "openai/gpt-6-luna", "openai")], opener=Opener(),
                               revision="openrouter-endpoints-test", fetched_at="2026-11-30T01:13:11Z")
        self.assertEqual([u for u, _ in calls], ["https://openrouter.ai/api/v1/models/openai/gpt-6-luna/endpoints"])
        self.assertFalse(any(k.lower() == "authorization" for k in calls[0][1]))
        self.assertEqual(sheet["revision"], "openrouter-endpoints-test")
        row = sheet["profiles"]["gpt-6-luna-medium"]
        self.assertEqual(row["source_sha256"], hashlib.sha256(json.dumps(endpoints_doc()).encode("utf-8")).hexdigest())
        with self.assertRaisesRegex(op.PriceSheetError, "model id"):
            op.build_sheet([("x", "openai/gpt-6-luna:floor", "openai")], opener=Opener(), revision="r",
                           fetched_at="2026-11-30T01:13:11Z")
        for model in ("openai/gpt-6-luna:online", "x-ai/grok-4.20:online"):  # a variant that turns search on
            with self.assertRaisesRegex(op.PriceSheetError, "model id"):
                op.build_sheet([("x", model, "xai" if model.startswith("x-ai") else "openai")], opener=Opener(),
                               revision="r", fetched_at="2026-11-30T01:13:11Z")

    def test_the_committed_sheet(self):
        sheet = json.loads(SHEET_PATH.read_text(encoding="utf-8"))
        self.assertEqual(sheet["revision"], "openrouter-endpoints-2026-11-30")
        rates = {row_id: (r["model"], r["provider_slug"], r["provider_name"], r["service_tier"],
                          r["input_rate_per_mtok"], r["output_rate_per_mtok"], r["cache_write_rate_per_mtok"])
                 for row_id, r in sheet["profiles"].items()}
        self.assertEqual(rates, {
            "gpt-6-luna-medium": ("openai/gpt-6-luna", "openai", "OpenAI", None, 0.1, 0.5, 0.125),
            "gpt-6.1-sol-medium": ("openai/gpt-6.1-sol", "openai", "OpenAI", None, 2.0, 10.0, 2.5),
            "gpt-6-astra-medium": ("openai/gpt-6-astra", "openai", "OpenAI", None, 10.0, 50.0, 12.5),
            "deepseek-v4.1-flash-1017": ("deepseek/deepseek-v4.1-flash-1017", "deepseek", "DeepSeek", None,
                                         0.3, 1.2, 0.3)})
        for row in sheet["profiles"].values():
            self.assertRegex(row["source_sha256"], r"^[0-9a-f]{64}$")
            self.assertEqual(row["quantization"], "unknown")
        for row_id in ("gpt-6-luna-medium", "gpt-6.1-sol-medium", "gpt-6-astra-medium"):
            row = sheet["profiles"][row_id]
            self.assertEqual(row["long_context"]["threshold_input_tokens"], 271999)
            self.assertEqual(row["long_context"]["input_rate_per_mtok"], 2 * row["input_rate_per_mtok"])
        self.assertIn("time-of-day", sheet["profiles"]["deepseek-v4.1-flash-1017"]["price_overrides_note"])


# --------------------------------------------------------------------------- re-read check

class PriceCheck(Temp):
    def pinned(self):
        return json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"]

    def test_the_live_deepseek_tiers_stay_within_the_pinned_row(self):
        """The 2026-12-06 listing (base $0.15/$0.60, dearest window $0.30/$1.20) against the row pinned on 2026-11-30
        ($0.30/$1.20): no tier exceeds it."""
        current = op.row_from_endpoints(deepseek_endpoints_doc(), DEEPSEEK_MODEL, "deepseek")
        self.assertEqual(op.compare_row(self.pinned()["deepseek-v4.1-flash-1017"], current), ("within", []))

    def test_a_dearer_window_exceeds_and_a_cheaper_one_is_within(self):
        pinned = self.pinned()["deepseek-v4.1-flash-1017"]
        windows = copy.deepcopy(DEEPSEEK_WINDOWS)
        windows[2]["completion"] = "0.0000014"
        status, lines = op.compare_row(pinned, op.row_from_endpoints(deepseek_endpoints_doc(windows), DEEPSEEK_MODEL,
                                                                     "deepseek"))
        self.assertEqual(status, "exceeds")
        self.assertEqual(lines, ["output at 0+ prompt tokens: now 1.4 > pinned 1.2 per Mtok"])
        windows = [w for w in DEEPSEEK_WINDOWS if w["prompt"] == "0.00000015"]
        status, lines = op.compare_row(pinned, op.row_from_endpoints(deepseek_endpoints_doc(windows), DEEPSEEK_MODEL,
                                                                     "deepseek"))
        self.assertEqual(status, "within")
        self.assertIn("output at 0+ prompt tokens: now 0.6 < pinned 1.2 per Mtok (pinned overstates)", lines)

    def test_long_context_is_compared_at_every_prompt_length(self):
        pinned = self.pinned()["gpt-6.1-sol-medium"]
        current = copy.deepcopy(pinned)
        self.assertEqual(op.compare_row(pinned, current), ("within", []))
        current["long_context"]["threshold_input_tokens"] = 199999  # long-context rates now start earlier
        status, lines = op.compare_row(pinned, current)
        self.assertEqual(status, "exceeds")
        self.assertTrue(all(line.startswith(("input at 200000+", "output at 200000+", "cache write at 200000+"))
                            for line in lines), lines)
        current = copy.deepcopy(pinned)
        del current["long_context"]
        self.assertEqual(op.compare_row(pinned, current)[0], "within")
        status, lines = op.compare_row(current, pinned)
        self.assertEqual(status, "exceeds")
        self.assertIn("input at 272000+ prompt tokens: now 4 > pinned 2 per Mtok", lines)

    def test_a_changed_endpoint_is_not_within(self):
        pinned = self.pinned()["deepseek-v4.1-flash-1017"]
        for field, value in (("endpoint_model", "deepseek/deepseek-v4.1-flash-20261201"), ("provider_name", "Deep"),
                             ("quantization", "fp8"), ("service_tier", "flex")):
            current = {**pinned, field: value}
            status, lines = op.compare_row(pinned, current)
            self.assertEqual(status, "changed")
            self.assertTrue(lines[0].startswith(field))

    def test_check_reads_each_row_with_no_key_and_exits_by_the_worst_row(self):
        calls = []
        docs = {"deepseek/deepseek-v4.1-flash-1017": deepseek_endpoints_doc(), "openai/gpt-6-luna": endpoints_doc()}

        class Opener:
            def open(self, request, timeout):
                calls.append((request.full_url, dict(request.header_items())))
                model = request.full_url.split("/models/", 1)[1].rsplit("/endpoints", 1)[0]
                return base.Response(json.dumps(docs[model]).encode("utf-8"))
        sheet = {"profiles": {k: v for k, v in self.pinned().items()
                              if k in ("deepseek-v4.1-flash-1017", "gpt-6-luna-medium")}}
        path = self.tmp / "sheet.json"
        path.write_text(json.dumps(sheet), encoding="utf-8")
        out = io.StringIO()
        code = op.check_sheet(path, opener=Opener(), out=out)
        text = out.getvalue()
        self.assertFalse(any(k.lower() == "authorization" for _, headers in calls for k in headers))
        self.assertEqual(len(calls), 2)
        # the synthetic luna listing has no long-context override, and its pinned row does: within
        self.assertEqual(code, 0, text)
        self.assertIn("deepseek-v4.1-flash-1017: within", text)
        self.assertIn("listed base 0.15/0.6/0.15", text)
        self.assertIn("2 of 2 row(s) within", text)
        docs["deepseek/deepseek-v4.1-flash-1017"]["data"]["endpoints"][1]["pricing"]["overrides"][2]["prompt"] = \
            "0.0000005"
        out = io.StringIO()
        self.assertEqual(op.check_sheet(path, opener=Opener(), out=out), 1)
        self.assertIn("deepseek-v4.1-flash-1017: exceeds", out.getvalue())
        docs["deepseek/deepseek-v4.1-flash-1017"]["data"]["endpoints"][1]["quantization"] = "fp8"
        out = io.StringIO()
        self.assertEqual(op.check_sheet(path, opener=Opener(), out=out), 1)
        self.assertIn("deepseek-v4.1-flash-1017: refused", out.getvalue())

    def test_check_takes_no_build_arguments(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in (["--check", "x.json", "--out", "y.json"], ["--revision", "r"], []):
                with self.assertRaises(SystemExit):
                    op.main(argv)
        missing = self.tmp / "missing.json"
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(op.main(["--check", str(missing)]), 1)
        self.assertIn("refused", err.getvalue())


# --------------------------------------------------------------------------- manifest-v4

class ManifestV5(Temp):
    def test_v5_is_deepseek_alone_with_data_collection_allowed(self):
        v5, checked = cm.load_manifest(V5_PATH)
        self.assertEqual((v5["manifest_id"], v5["status"]), ("holdshort-model-comparison-v5", "frozen"))
        self.assertEqual(len(checked["schedule"]), 10)
        self.assertEqual([p["profile_id"] for p in v5["profiles"]], ["deepseek-v4.1-flash-1017"])
        self.assertEqual(v5["profiles"][0]["route"], {**DEEPSEEK_ROUTE, "data_collection": "allow"})
        v4 = json.loads(V4_PATH.read_text(encoding="utf-8"))
        for field in ("task_set", "answer_key", "policy_sources", "order_conditions", "repeats", "schedule_seed",
                      "protocol", "price_sheets"):
            self.assertEqual(v5[field], v4[field], field)
        self.assertEqual(v4["profiles"][3]["route"], DEEPSEEK_ROUTE)  # v4 is unchanged: deny
        worst = sum(rn._reservation_usd(json.loads(SHEET_PATH.read_text(encoding="utf-8"))["profiles"][
            "deepseek-v4.1-flash-1017"], cell_input, 16000) for cell_input in [cp_len(v5)] * 10)
        self.assertLess(worst, v5["run_limits"]["max_usd"])
        self.assertEqual(cm.main(["check", "--manifest", str(V5_PATH)]), 0)


class ManifestV6(Temp):
    # The only top-level, harness and profile fields v6 may change from v5; everything else must be equal.
    V6_TOP_CHANGES = ("manifest_id", "frozen_at", "schedule_sha256", "manifest_sha256", "notes")
    V6_PROFILE_CHANGES = ("profile_id", "settings", "notes")

    def test_v6_is_frozen_and_valid(self):
        v6, checked = cm.load_manifest(V6_PATH)
        self.assertEqual((v6["manifest_id"], v6["status"]), ("holdshort-model-comparison-v6", "frozen"))
        self.assertEqual(len(checked["schedule"]), 10)
        self.assertEqual(cm.main(["check", "--manifest", str(V6_PATH)]), 0)

    def test_v6_is_v5_with_deepseek_at_medium_effort(self):
        v5 = json.loads(V5_PATH.read_text(encoding="utf-8"))
        v6 = json.loads(V6_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(v6["profiles"]), 1)
        profile = v6["profiles"][0]
        self.assertEqual(profile["profile_id"], "deepseek-v4.1-flash-1017-medium")
        self.assertEqual(profile["settings"], {"max_output_tokens": 16000, "reasoning_effort": "medium"})
        self.assertEqual(profile["route"], {**DEEPSEEK_ROUTE, "data_collection": "allow"})
        self.assertEqual(profile["price"]["row"], "deepseek-v4.1-flash-1017")
        self.assertNotIn("reasoning_effort", v5["profiles"][0]["settings"])  # v5 is unchanged: model default
        self.assertIn("medium effort", v6["harness"]["reasoning_controls"])

        def normalized(doc):
            doc = copy.deepcopy(doc)
            for name in self.V6_TOP_CHANGES:
                doc.pop(name)
            doc["harness"].pop("reasoning_controls")
            for p in doc["profiles"]:
                for name in self.V6_PROFILE_CHANGES:
                    p.pop(name)
            return doc
        # every other field, top-level, harness and profile, is v5's (issues, schema_version, provider, model,
        # identity_status, adapter_profile, route, price, local, protocol, run limits, pins ...)
        self.assertEqual(normalized(v6), normalized(v5))

    def worst_case(self):
        runner = rn.Runner(manifest_path=V6_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="r" * 80)  # the longest run id
        usd, input_bytes, output_tokens = 0.0, 0, 0
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            prompt_bytes = len(cp.render_prompt(runner.bodies[cell["order_condition"]],
                                                runner._cell_id(cell)).encode("utf-8"))
            _, row = rn.price_row(runner.manifest, profile, REPO)
            usd += rn._reservation_usd(row, prompt_bytes, profile["settings"]["max_output_tokens"])
            input_bytes += prompt_bytes
            output_tokens += profile["settings"]["max_output_tokens"]
        return runner.manifest, usd, input_bytes, output_tokens

    def test_v6_worst_case_fits_every_limit_and_the_notes_state_it(self):
        manifest, usd, input_bytes, output_tokens = self.worst_case()
        limits = manifest["run_limits"]
        self.assertEqual(len(manifest["profiles"]) * 10, limits["max_calls"])
        self.assertLessEqual(usd, limits["max_usd"])
        self.assertLessEqual(input_bytes, limits["max_input_tokens"])  # a UTF-8 byte bounds a token
        self.assertLessEqual(output_tokens, limits["max_output_tokens"])
        notes = " ".join(manifest["notes"])
        self.assertIn(f"deepseek-v4.1-flash-1017-medium ${math.ceil(usd * 100) / 100:.2f}", notes)
        self.assertIn(f"at most {input_bytes:,} UTF-8 bytes", notes)
        self.assertNotIn("$18.87", notes)  # v4's four-profile budget is not v6's


class ManifestV7(Temp):
    # The only fields v7 may change from v6; everything else must be equal.
    V7_TOP_CHANGES = ("manifest_id", "frozen_at", "schedule_sha256", "manifest_sha256", "notes")
    V7_PROFILE_CHANGES = ("profile_id", "settings", "notes")

    def test_v7_is_frozen_and_valid(self):
        v7, checked = cm.load_manifest(V7_PATH)
        self.assertEqual((v7["manifest_id"], v7["status"]), ("holdshort-model-comparison-v7", "frozen"))
        self.assertEqual(len(checked["schedule"]), 10)
        self.assertEqual(cm.main(["check", "--manifest", str(V7_PATH)]), 0)

    def test_v7_is_v6_with_a_32000_token_cap(self):
        v6 = json.loads(V6_PATH.read_text(encoding="utf-8"))
        v7 = json.loads(V7_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(v7["profiles"]), 1)
        profile = v7["profiles"][0]
        self.assertEqual(profile["profile_id"], "deepseek-v4.1-flash-1017-medium-32k")
        self.assertEqual(profile["settings"], {"max_output_tokens": 32000, "reasoning_effort": "medium"})
        self.assertEqual(profile["route"], {**DEEPSEEK_ROUTE, "data_collection": "allow"})
        self.assertEqual(profile["price"]["row"], "deepseek-v4.1-flash-1017")
        self.assertEqual(v6["profiles"][0]["settings"]["max_output_tokens"], 16000)  # v6 is unchanged
        self.assertEqual(v7["run_limits"]["max_output_tokens"], 320000)

        def normalized(doc):
            doc = copy.deepcopy(doc)
            for name in self.V7_TOP_CHANGES:
                doc.pop(name)
            doc["run_limits"].pop("max_output_tokens")
            for p in doc["profiles"]:
                for name in self.V7_PROFILE_CHANGES:
                    p.pop(name)
            return doc
        # every other field (issues, harness, route, price, protocol, the other run limits, pins ...) is v6's
        self.assertEqual(normalized(v7), normalized(v6))

    def worst_case(self):
        runner = rn.Runner(manifest_path=V7_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="r" * 80)  # the longest run id
        usd, input_bytes, output_tokens = 0.0, 0, 0
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            prompt_bytes = len(cp.render_prompt(runner.bodies[cell["order_condition"]],
                                                runner._cell_id(cell)).encode("utf-8"))
            _, row = rn.price_row(runner.manifest, profile, REPO)
            usd += rn._reservation_usd(row, prompt_bytes, profile["settings"]["max_output_tokens"])
            input_bytes += prompt_bytes
            output_tokens += profile["settings"]["max_output_tokens"]
        return runner.manifest, len(runner.schedule), usd, input_bytes, output_tokens

    def test_v7_worst_case_fits_every_limit_and_the_notes_state_it(self):
        manifest, cells, usd, input_bytes, output_tokens = self.worst_case()
        limits = manifest["run_limits"]
        self.assertEqual(cells, limits["max_calls"])
        self.assertLessEqual(usd, limits["max_usd"])
        self.assertLessEqual(input_bytes, limits["max_input_tokens"])  # a UTF-8 byte bounds a token
        self.assertLessEqual(output_tokens, limits["max_output_tokens"])
        notes = " ".join(manifest["notes"])
        self.assertIn(f"deepseek-v4.1-flash-1017-medium-32k ${math.ceil(usd * 100) / 100:.2f}", notes)
        self.assertIn(f"at most {input_bytes:,} UTF-8 bytes", notes)
        self.assertIn(f"{cells} x 32,000 output tokens equal max_output_tokens {limits['max_output_tokens']:,}", notes)


def cp_len(manifest) -> int:
    """A generous prompt-size bound for the worst-case check: the longest rendered packet's characters."""
    checked = cm.load_manifest(V5_PATH)[1]
    return max(len(cp.render_body(checked["tasks"], o["case_order"], checked["policy"]))
               for o in manifest["order_conditions"]) + 4096


class ManifestV4(Temp):
    def test_v4_is_frozen_and_valid(self):
        v4, checked = cm.load_manifest(V4_PATH)
        self.assertEqual((v4["manifest_id"], v4["status"]), ("holdshort-model-comparison-v4", "frozen"))
        self.assertEqual(len(checked["schedule"]), 40)
        self.assertEqual(cm.main(["check", "--manifest", str(V4_PATH)]), 0)

    def test_v4_profiles_are_first_party_on_openrouter(self):
        v4 = json.loads(V4_PATH.read_text(encoding="utf-8"))
        routes = {p["profile_id"]: (p["provider"], p["model"], p["route"]["only"], p["route"]["provider_name"],
                                    p["settings"]) for p in v4["profiles"]}
        medium = {"max_output_tokens": 16000, "reasoning_effort": "medium"}
        self.assertEqual(routes, {
            "gpt-6-luna-medium": ("openrouter", "openai/gpt-6-luna", "openai", "OpenAI", medium),
            "gpt-6.1-sol-medium": ("openrouter", "openai/gpt-6.1-sol", "openai", "OpenAI", medium),
            "gpt-6-astra-medium": ("openrouter", "openai/gpt-6-astra", "openai", "OpenAI", medium),
            "deepseek-v4.1-flash-1017": ("openrouter", "deepseek/deepseek-v4.1-flash-1017", "deepseek", "DeepSeek",
                                         {"max_output_tokens": 16000})})
        self.assertEqual(set(v4["price_sheets"]), {"tools/comparison/prices-openrouter.json"})

    def test_v4_keeps_v3s_plan(self):
        v3 = json.loads(V3_PATH.read_text(encoding="utf-8"))
        v4 = json.loads(V4_PATH.read_text(encoding="utf-8"))
        for name in ("schema_version", "issues", "task_set", "answer_key", "policy_sources", "order_conditions",
                     "repeats", "schedule_seed", "protocol"):
            self.assertEqual(v4[name], v3[name], name)
        self.assertEqual({k: v for k, v in v4["run_limits"].items() if k in ("max_wall_seconds", "per_call_timeout_s")},
                         {k: v for k, v in v3["run_limits"].items() if k in ("max_wall_seconds", "per_call_timeout_s")})
        self.assertEqual(v4["run_limits"]["max_calls"], 40)
        self.assertEqual(v4["run_limits"]["max_output_tokens"], 40 * 16000)

    def worst_case(self):
        runner = rn.Runner(manifest_path=V4_PATH, live=False, env={}, private_dir=self.tmp / "p",
                           evidence_dir=self.tmp / "e", run_id="r" * 80)  # the longest run id
        totals = {}
        for cell in runner.schedule:
            profile = runner.profiles[cell["profile_id"]]
            prompt = cp.render_prompt(runner.bodies[cell["order_condition"]], runner._cell_id(cell))
            _, row = rn.price_row(runner.manifest, profile, REPO)
            usd = rn._reservation_usd(row, len(prompt.encode("utf-8")), profile["settings"]["max_output_tokens"])
            totals[profile["profile_id"]] = totals.get(profile["profile_id"], 0.0) + usd
        return runner.manifest, totals

    def test_v4_worst_case_fits_and_the_notes_state_it(self):
        manifest, totals = self.worst_case()
        notes = " ".join(manifest["notes"])
        for profile_id, usd in totals.items():
            self.assertIn(f"{profile_id} ${math.ceil(usd * 100) / 100:.2f}", notes, profile_id)
        total = sum(totals.values())
        self.assertIn(f"${math.ceil(total * 100) / 100:.2f} in all", notes)
        self.assertLessEqual(total, 25)  # the owner's OpenRouter credit (about $25)
        self.assertEqual(manifest["run_limits"]["max_usd"], math.floor(total) + 1)

    def test_v4_notes_the_heldout_condition(self):
        notes = " ".join(json.loads(V4_PATH.read_text(encoding="utf-8"))["notes"])
        self.assertIn('private_task_sets: "approved"', notes)
        self.assertIn("zdr", notes)
        self.assertIn('data_collection: "deny"', notes)

    def test_the_regression_gate_checks_v4_and_these_tests(self):
        import run_regression
        commands = [cmd for _, cmd in run_regression.CHECKS]
        self.assertIn([sys.executable, "tools/comparison_manifest.py", "check", "--manifest",
                       "tools/comparison/manifest-v4.json"], commands)
        self.assertIn([sys.executable, "tools/test_openrouter_comparison.py"], commands)

    def test_the_shipped_authorization_is_unqualified(self):
        record = json.loads((TOOLS / "comparison" / "authorizations" / "openrouter.json").read_text(encoding="utf-8"))
        self.assertEqual((record["provider"], record["status"], record["manifest_sha256"]),
                         ("openrouter", "unqualified", None))
        self.assertNotIn(ct.PRIVATE_SETS_FIELD, record)
        self.assertIn(ct.OPENROUTER_ENDPOINT, " ".join(record["notes"]))


# --------------------------------------------------------------------------- guard removal

class OpenRouterGuardRemoval(unittest.TestCase):
    """Each guard is load-bearing: with it patched out, the test that pins it fails."""

    def assert_needed(self, cls, name, *patches):
        run_case(cls, name)
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with self.assertRaises(AssertionError):
                run_case(cls, name)

    def test_first_party_route_guard(self):
        self.assert_needed(OpenRouterManifest, "test_the_slug_must_be_the_models_own_namespace",
                           mock.patch.object(cm, "guard_openrouter_route", lambda profile: None))

    def test_serving_provider_guard(self):
        self.assert_needed(OpenRouterIdentity, "test_another_provider_is_a_mismatch",
                           mock.patch.object(ct, "serving_provider_check", lambda doc, name: None))

    def test_service_tier_guard(self):
        self.assert_needed(OpenRouterIdentity, "test_a_non_standard_tier_is_a_mismatch",
                           mock.patch.object(ct, "STANDARD_TIERS", (None, "default", "standard", "flex", "priority",
                                                                    "fast", "ultrafast", 7)))

    def test_cache_guard(self):
        self.assert_needed(OpenRouterIdentity, "test_a_cache_replay_is_a_mismatch",
                           mock.patch.object(ct, "CACHE_REPLAY", "never"))
        self.assert_needed(OpenRouterRequest, "test_the_request_is_pinned",
                           mock.patch.object(ct, "OPENROUTER_HEADERS", {"x-openrouter-metadata": "enabled"}))

    def test_fallback_guard(self):
        real = ct.openrouter_payload

        def loose(*args, **kwargs):
            payload = real(*args, **kwargs)
            payload["provider"]["allow_fallbacks"] = True
            return payload
        self.assert_needed(OpenRouterRequest, "test_the_request_is_pinned",
                           mock.patch.object(ct, "openrouter_payload", loose))

    def test_selected_endpoint_guard(self):
        real = ct.serving_provider_check

        def without_selected(doc, name):
            doc = json.loads(json.dumps(doc))
            for e in ((doc.get("openrouter_metadata") or {}).get("endpoints") or {}).get("available") or []:
                if isinstance(e, dict) and e.get("selected") is True:
                    e["provider"] = name
            return real(doc, name)
        self.assert_needed(OpenRouterIdentity,
                           "test_a_selected_endpoint_of_another_provider_is_a_mismatch_even_with_clean_attempts",
                           mock.patch.object(ct, "serving_provider_check", without_selected))

    def test_runner_zdr_guard(self):
        real = ct.openrouter_transport

        def public(*args, private_task_set=False, **kwargs):
            return real(*args, private_task_set=False, **kwargs)
        self.assert_needed(OpenRouterRun, "test_the_runner_sends_zdr_for_a_private_set",
                           mock.patch.object(ct, "openrouter_transport", public))

    def test_standard_tier_pin_guard(self):
        real = ct.openrouter_payload

        def unpinned(*args, **kwargs):
            payload = real(*args, **kwargs)
            payload.pop("service_tier")
            return payload
        self.assert_needed(OpenRouterRequest, "test_the_request_is_pinned",
                           mock.patch.object(ct, "openrouter_payload", unpinned))

    def test_metadata_required_guard(self):
        real = ct.serving_provider_check

        def metadata_optional(doc, name):
            return None if "openrouter_metadata" not in doc else real(doc, name)
        self.assert_needed(OpenRouterIdentity, "test_the_router_metadata_is_required_and_the_provider_field_optional",
                           mock.patch.object(ct, "serving_provider_check", metadata_optional))

    def test_price_row_route_guard(self):
        self.assert_needed(OpenRouterManifest, "test_the_price_row_names_the_same_route",
                           mock.patch.object(cm, "guard_openrouter_price_row", lambda profile, row: None))


if __name__ == "__main__":
    unittest.main()
