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
import hashlib
import json
import math
import sys
import tempfile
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
        doc["usage"].update(cost=0.0042, is_byok=False)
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


class ORFixture(Fixture):
    """Fixture with an OpenRouter price sheet and fake opener."""

    def __init__(self, tmp: Path, *, profiles=None, sheet=None, respond=None, headers=None, **kwargs):
        self._sheet = sheet or SHEET
        name = "tools/comparison/prices-openrouter-test.json"
        target = tmp / "root" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self._sheet), encoding="utf-8")

        def edit(doc):
            doc["price_sheets"][name] = {"revision": self._sheet["revision"],
                                         "sha256": cp.lf_sha256(target.read_bytes())}
            if kwargs.get("extra_edit"):
                kwargs["extra_edit"](doc)
        kwargs.pop("extra_edit", None)
        super().__init__(tmp, profiles=profiles if profiles is not None else [or_profile()], edit=edit, **kwargs)
        self.http["openrouter"] = HeaderHTTP(respond or (lambda body: or_doc(model=body["model"])), headers or {})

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
        for model in ("openai/gpt-6-luna:floor", "openai/gpt-6-luna:nitro", "gpt-6-luna", "~openai/gpt-latest",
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
                         "data_collection": "deny"}})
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
        self.assertEqual(result.usage_extra, {"cache_write_input_tokens": 8000, "provider_reported_cost_usd": 0.0042})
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
        self.assertEqual({c["provider_reported_cost_usd"] for c in cells}, {0.0042})
        self.assertEqual(len(fx.http["openrouter"].requests), 20)
        self.assertTrue(all(r["url"] == ct.OPENROUTER_ENDPOINT for r in fx.http["openrouter"].requests))

    def test_the_report_and_the_runner_price_long_context_writes_alike(self):
        sheet = copy.deepcopy(SHEET)
        sheet["profiles"]["or-luna"]["long_context"] = {"threshold_input_tokens": 271999, "input_rate_per_mtok": 0.2,
                                                       "output_rate_per_mtok": 0.75, "cache_write_rate_per_mtok": 0.25}
        usage = {"input_tokens": 300000, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 300000},
                 "output_tokens": 700, "output_tokens_details": {"reasoning_tokens": 300}, "total_tokens": 300700}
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
        self.assertTrue(cells[0]["reason"].startswith("the authorization no longer passed at the reservation: "),
                        cells[0]["reason"])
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
                  "data_collection_allowed": ["or-deepseek"]}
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
        doc = xai_endpoints_doc()
        row = op.row_from_endpoints(doc, "x-ai/grok-4.20", "xai")
        self.assertEqual((row["provider_slug"], row["provider_name"], row["endpoint_model"], row["service_tier"]),
                         ("xai", "xAI", "x-ai/grok-4.20-20260309", None))
        self.assertEqual((row["input_rate_per_mtok"], row["output_rate_per_mtok"], row["cache_write_rate_per_mtok"]),
                         (1.25, 2.5, 1.25))
        self.assertEqual(row["long_context"], {"threshold_input_tokens": 199999, "input_rate_per_mtok": 2.5,
                                               "output_rate_per_mtok": 5.0})
        self.assertEqual(row["sibling_endpoints"], ["xai/zdr"])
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

    def test_long_context_and_time_of_day_overrides(self):
        doc = endpoints_doc()
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [
            {"min_prompt_tokens": 272000, "prompt": "0.0000002", "completion": "0.00000075",
             "input_cache_write": "0.00000025"},
            {"utc_days": ["saturday"], "prompt": "0.00000005", "completion": "0.00000025"}]
        row = op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        self.assertEqual(row["long_context"], {"threshold_input_tokens": 271999, "input_rate_per_mtok": 0.2,
                                               "output_rate_per_mtok": 0.75, "cache_write_rate_per_mtok": 0.25})
        self.assertIn("worst case", row["price_overrides_note"])
        self.assertEqual(rn._reservation_usd(row, 300000, 0), 300000 * 0.25 / 1e6)  # long-context write rate
        self.assertEqual(rn._reservation_usd(row, 1000, 0), 1000 * 0.125 / 1e6)
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = [{"utc_days": ["monday"], "prompt": "0.000001"}]
        with self.assertRaisesRegex(op.PriceSheetError, "raises a rate"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")
        doc["data"]["endpoints"][2]["pricing"]["overrides"] = "x"
        with self.assertRaisesRegex(op.PriceSheetError, "overrides"):
            op.row_from_endpoints(doc, "openai/gpt-6-luna", "openai")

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
