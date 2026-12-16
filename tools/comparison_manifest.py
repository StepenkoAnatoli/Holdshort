#!/usr/bin/env python3
"""Trial manifest for the frozen model comparison (issues #57-#61).

A manifest is declared and frozen **before any run**. It names the task set and
the sealed answer key by sha256, pins every policy source and price sheet, and
declares the profiles with their requested settings, the repeat count, the order
conditions, the derived schedule and the run limits. `validate_manifest()`
refuses, naming the field, when:

  * the manifest changed after freeze (`manifest_sha256` is the canonical hash of
    everything else), or a pinned file (task set, key, policy source, price
    sheet) changed;
  * a profile declares a setting its provider transport does not model (an
    undeclared setting is never dropped or passed through);
  * a profile names a router model (`arena-router`, or an id ending in
    `router-preview`): a router hides which model served the request, so its
    identity is unobservable. The one exemption is a `kind: "router"` profile
    in a manifest that declares itself a router exhibit (`exhibit:
    "router-black-box"`, every profile a router): a black-box exhibit, never a
    comparison profile. Its observed model must equal its
    `expected_observed_model` (itself a router id, so no real model id can
    satisfy it), its price is the provider-reported cost (unverifiable, no
    sheet row) under a declared per-call ceiling;
  * fewer than five fresh-context repeats are declared, an order condition is
    not a permutation of the task set, or the schedule differs from the one the
    seed derives;
  * the call limit cannot cover the schedule (there are no retries, so the plan
    needs exactly one call per cell), or `run_limits.max_output_tokens` is below
    the sum of every scheduled cell's `max_output_tokens` (the plan would stop on
    `limit-max_output_tokens` before its last cells). The output rule applies to
    every manifest except v1, v2 and router-1, which back committed evidence and
    are exempt by their digests (`OUTPUT_LIMIT_EXEMPT`);
  * a resolved, priced profile's price row is missing, names no model, or names
    another model than the profile (a row priced for another model would reserve
    the wrong worst case). An Anthropic row is the profile's `adapter_profile`
    row of `prices-2.json`, whose `model` is a display name ("Claude Sonnet
    5.5"), compared folded to the id form (`claude-sonnet-5-5`);
  * an `openrouter` profile names a model that is not a namespaced id
    (`openai/gpt-6-luna`; no `:` routing variant such as `:floor` or `:nitro`), or
    its `route` block does not pin the model's own maker: `route.only` must be a
    base provider slug (no variant, region or tier segment, so `openai/flex`,
    `openai/fast` and `deepseek/fp8` refuse) equal to the model's namespace (GPT
    on `openai`, DeepSeek on `deepseek`; never a reseller or quantized host);
    `route.observed_models` lists the requested id first and then at most the
    endpoint's dated id, all in that namespace; the price row must name the same
    slug and provider name at the standard tier, and its `endpoint_model` is
    the only id the route accepts besides the requested one.

`freeze` fills `frozen_at`, `schedule_sha256` and `manifest_sha256` on a draft
whose digest is still null; a frozen manifest is never refrozen in place: a
changed plan is a new manifest file with a new id, and the per-provider
authorization records bind the digest they approve.

No network, no provider call.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import comparison_packet as cp
except ImportError:
    from tools import comparison_packet as cp

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "tools" / "comparison" / "manifest-v1.json"
MIN_REPEATS = 5
PROVIDERS = ("openai", "anthropic", "gemini", "local", "arena", "openrouter")
# The settings each transport maps onto its request. Anything else refuses here and
# again in the transport, so a setting cannot ride along undeclared.
ALLOWED_SETTINGS = {
    "openai": {"max_output_tokens", "reasoning_effort"},
    "arena": {"max_output_tokens", "reasoning_effort"},  # the OpenAI Responses payload at api.arena.ai
    "openrouter": {"max_output_tokens", "reasoning_effort"},  # the same payload at openrouter.ai, provider pinned
    "anthropic": {"max_output_tokens"},       # dispatch_adapter's qualified plain-text scope: no thinking
                                              # field (the model's default adaptive thinking counts as
                                              # output), no system prompt, no cache_control (CLAUDE.md)
    "gemini": {"max_output_tokens", "temperature"},
    "local": {"max_output_tokens", "temperature"},
}
REASONING_EFFORTS = ("low", "medium", "high")
IDENTITY_STATUSES = ("requested-alias", "pinned", "unresolved")
LOCAL_FIELDS = ("artifact", "artifact_sha256", "quantization", "runtime", "runtime_version",
                "context_limit", "hardware", "tool_output_config")
LIMIT_FIELDS = ("max_calls", "max_input_tokens", "max_output_tokens", "max_usd", "max_wall_seconds",
                "per_call_timeout_s")
TOP_FIELDS = {"schema_version", "manifest_id", "issues", "status", "frozen_at", "task_set", "answer_key",
              "policy_sources", "order_conditions", "repeats", "schedule_seed", "schedule_sha256",
              "run_limits", "price_sheets", "profiles", "protocol", "harness", "notes", "manifest_sha256"}
OPTIONAL_TOP_FIELDS = {"exhibit"}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
# Router models answer as `arena-router` and hide which model served the request.
ROUTER_MODEL = re.compile(r"arena-router|.*router-preview")
# A manifest that declares itself a router exhibit holds only `kind: "router"` profiles: a black box measured
# on its own, excluded from model tables and model-versus-model differences.
ROUTER_EXHIBIT = "router-black-box"
PROFILE_KINDS = ("model", "router")
ROUTER_PRICE_FIELDS = {"basis", "verifiable", "per_call_ceiling_usd"}
# OpenRouter: a model id is `<maker>/<model>`; a `:` suffix is a routing variant (`:floor`, `:nitro`, `:free`) that
# changes which endpoints may serve, so it refuses. A base provider slug has no `/` segment: OpenRouter matches a
# base slug to the provider's variants and regions but never to its tier endpoints (flex, fast, priority).
OPENROUTER_MODEL = re.compile(r"([a-z0-9][a-z0-9-]{0,39})/([A-Za-z0-9][A-Za-z0-9._-]{0,99})")
OPENROUTER_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
OPENROUTER_PROVIDER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
ROUTE_FIELDS = {"only", "provider_name", "observed_models"}
# Optional route field: whether the pinned provider may collect (retain or train on) the prompt. Absent means "deny",
# OpenRouter's data_collection filter. "allow" is a per-profile exception for a maker whose own API retains prompts
# (DeepSeek: under "deny" OpenRouter has no first-party endpoint to route to, HTTP 404). The comparison
# authorization must also list the profile in `data_collection_allowed`, and a private task set refuses it.
OPTIONAL_ROUTE_FIELDS = {"data_collection"}
DATA_COLLECTION_VALUES = ("deny", "allow")
# OpenRouter's own routers (openrouter/auto, openrouter/pareto, ...) choose the model: refused like arena-router
OPENROUTER_ROUTER_NAMESPACES = ("openrouter",)
# A maker whose OpenRouter provider slug is not its model namespace. The first-party rule is unchanged: the route
# pins this exact slug for this namespace and no other. xAI lists its models as `x-ai/...` and its own endpoints as
# `xai` (`GET /api/v1/models/x-ai/grok-4.20/endpoints`, read 2026-12-06: tags `xai`, `xai/zdr` and two priority
# tiers, every endpoint named `xAI | x-ai/grok-4.20-20260309`). Every other namespace is its own slug. A mapped slug
# that is not itself a key is reserved: it is no model namespace, so `xai/...` refuses at any slug.
OPENROUTER_MAKER_SLUGS = {"x-ai": "xai"}
MAX_OBSERVED_MODELS = 2


# run_limits.max_output_tokens must cover the schedule's output ceilings (external review F12, 2026-11-29). The
# manifests frozen before the rule, which back committed evidence and are never refrozen, are exempt by their
# manifest_sha256, by name: v2 (80 x 16000 against 1,000,000) needs it; v1 and router-1 are listed with it. A
# changed copy has another digest, so it is checked; a draft (freeze) has none.
OUTPUT_LIMIT_EXEMPT = {
    "c8b2af112a28b184039a616333f9aac5d91e79aa9122af5aebcffb2e89796dcb": "manifest-v1.json",
    "1195105b3148510d93d4bdfa37eea816aafd6f027b8f0422971cddb71487790e": "manifest-v2.json",
    "64bcc71737e7849a52b8954703144dd8344f63e70a0c56a01f7bb4a0368fd5ea": "manifest-router-1.json",
}


class ManifestError(ValueError):
    """The manifest is malformed, unfrozen or changed after freeze."""


def _refuse(message: str):
    raise ManifestError(message)


def manifest_digest(doc: dict) -> str:
    return cp.canonical_sha256({k: v for k, v in doc.items() if k != "manifest_sha256"})


def derive_schedule(doc: dict) -> list[dict]:
    """One cell per (repeat, order condition, profile); each repeat block in a seeded order.

    Every repeat is a fresh-context, single-request cell; the seed fixes the
    interleaving so order effects are declared, not chosen after the fact.
    """
    cells = []
    sequence = 0
    for repeat in range(1, doc["repeats"] + 1):
        block = [(o["id"], p["profile_id"]) for o in doc["order_conditions"] for p in doc["profiles"]]
        random.Random(f"{doc['schedule_seed']}:{repeat}").shuffle(block)
        for order_id, profile_id in block:
            sequence += 1
            cells.append({"sequence": sequence, "repeat": repeat, "order_condition": order_id,
                          "profile_id": profile_id})
    return cells


def guard_digest(doc: dict) -> None:
    """Refuse a manifest edited after freeze."""
    if doc.get("manifest_sha256") is None:
        _refuse("manifest is not frozen: run `python tools/comparison_manifest.py freeze` first")
    if manifest_digest(doc) != doc["manifest_sha256"]:
        _refuse("manifest changed after freeze (manifest_sha256 mismatch); a changed plan is a new "
                "manifest with a new id")


def guard_router(model, what: str) -> None:
    """Refuse a router model id: the model that answers is not observable, so it is no comparison profile."""
    if type(model) is str and ROUTER_MODEL.fullmatch(model):
        _refuse(f"{what}: {model} is a router model; it hides which model served the request, so its "
                "identity is unobservable and it cannot be a comparison profile")


def is_router(profile) -> bool:
    return isinstance(profile, dict) and profile.get("kind") == "router"


def guard_router_profile(profile: dict, exhibit) -> None:
    """A `kind: "router"` profile is exempt from guard_router only here: in a router exhibit, through Arena, with
    a router id requested and a router id expected back, priced by the provider's report under a ceiling."""
    pid = profile["profile_id"]
    if exhibit != ROUTER_EXHIBIT:
        _refuse(f"profile {pid}: a router profile is allowed only in a manifest that declares itself a router "
                f"exhibit (exhibit {ROUTER_EXHIBIT!r}); it is never a comparison profile")
    if profile["provider"] != "arena":
        _refuse(f"profile {pid}: a router profile runs through arena")
    if type(profile["model"]) is not str or not ROUTER_MODEL.fullmatch(profile["model"]):
        _refuse(f"profile {pid}: a router profile requests a router model id")
    expected = profile["expected_observed_model"]
    if type(expected) is not str or not TOKEN.fullmatch(expected) or not ROUTER_MODEL.fullmatch(expected):
        _refuse(f"profile {pid}: expected_observed_model must be a router id (such as arena-router), so that no "
                "model's id can satisfy the router's identity check")
    price = profile["price"]
    ceiling = price.get("per_call_ceiling_usd") if isinstance(price, dict) else None
    if (not isinstance(price, dict) or set(price) != ROUTER_PRICE_FIELDS or price["basis"] != "provider-reported"
            or price["verifiable"] is not False or type(ceiling) not in (int, float) or not 0 < ceiling <= 100):
        _refuse(f"profile {pid}: a router profile's price is exactly {{basis: provider-reported, verifiable: false, "
                "per_call_ceiling_usd: a positive ceiling}}, with no price-sheet row (the serving model is unknown)")


def guard_output_limit(doc: dict, schedule: list, *, require_frozen: bool) -> None:
    """Refuse run_limits.max_output_tokens below the sum of every scheduled cell's output ceiling (each cell
    reserves its profile's max_output_tokens), for every manifest but the exempt digests (checked by guard_digest
    first, so the digest is the manifest's own)."""
    if require_frozen and doc.get("manifest_sha256") in OUTPUT_LIMIT_EXEMPT:
        return
    ceilings = {p["profile_id"]: p["settings"]["max_output_tokens"] for p in doc["profiles"]}
    worst = sum(ceilings[cell["profile_id"]] for cell in schedule)
    if doc["run_limits"]["max_output_tokens"] < worst:
        _refuse(f"run_limits.max_output_tokens {doc['run_limits']['max_output_tokens']} cannot cover the schedule's "
                f"output ceilings ({worst} tokens: each cell reserves its profile's max_output_tokens), so the plan "
                "would stop on limit-max_output_tokens before its last cells")


def guard_settings(profile: dict) -> None:
    """Refuse any setting the provider's transport does not model."""
    provider = profile["provider"]
    settings = profile.get("settings")
    if not isinstance(settings, dict):
        _refuse(f"profile {profile['profile_id']}: settings must be an object")
    undeclared = sorted(set(settings) - ALLOWED_SETTINGS[provider])
    if undeclared:
        _refuse(f"profile {profile['profile_id']}: settings {undeclared} are not modeled by the "
                f"{provider} transport; an undeclared setting is never sent or dropped silently")
    ceiling = settings.get("max_output_tokens")
    if type(ceiling) is not int or ceiling <= 0:
        _refuse(f"profile {profile['profile_id']}: max_output_tokens must be a positive integer")
    if "reasoning_effort" in settings and settings["reasoning_effort"] not in REASONING_EFFORTS:
        _refuse(f"profile {profile['profile_id']}: reasoning_effort must be one of {list(REASONING_EFFORTS)}")
    if "temperature" in settings:
        t = settings["temperature"]
        if type(t) not in (int, float) or not 0 <= t <= 2:
            _refuse(f"profile {profile['profile_id']}: temperature must be a number from 0 to 2")


def _folded_name(name: str) -> str:
    """A display name as an id: lower case, runs of spaces and dots as one hyphen ("Claude Sonnet 5.5")."""
    return re.sub(r"[\s.]+", "-", name.strip().lower())


def guard_price_rows(doc: dict, root: Path) -> None:
    """Refuse a resolved, priced profile whose price row is missing, names no model or another model."""
    for profile in doc["profiles"]:
        ref, pid = profile["price"], profile["profile_id"]
        if ref is None or profile["identity_status"] == "unresolved" or is_router(profile):
            continue
        try:
            sheet = cp.read_json(root / ref["sheet"], doc["price_sheets"][ref["sheet"]]["sha256"])
        except cp.PacketError as error:
            _refuse(str(error))
        row = (sheet.get("profiles") or {}).get(ref["row"]) if isinstance(sheet, dict) else None
        if not isinstance(row, dict):
            _refuse(f"profile {pid}: price row {ref['row']!r} is not in {ref['sheet']}")
        named = row.get("model")
        if type(named) is not str or not named.strip():
            _refuse(f"profile {pid}: price row {ref['row']!r} names no model, so it cannot be tied to the profile")
        if named == profile["model"]:
            if profile["provider"] == "openrouter":
                guard_openrouter_price_row(profile, row)
            continue
        if (profile["provider"] == "anthropic" and ref["row"] == profile["adapter_profile"] and " " in named
                and _folded_name(named) == profile["model"]):
            continue
        _refuse(f"profile {pid}: price row {ref['row']!r} names model {named!r}, not {profile['model']!r}; a row "
                "priced for another model would reserve the wrong worst case")


def openrouter_maker_slug(namespace: str) -> Optional[str]:
    """The base provider slug of the maker of a model in `namespace`: the namespace itself, unless the maker is listed
    under another slug (OPENROUTER_MAKER_SLUGS). None for a reserved alias (a mapped slug that is not itself a mapped
    namespace, such as `xai`): it is no model namespace, and callers refuse it."""
    if namespace in OPENROUTER_MAKER_SLUGS:
        return OPENROUTER_MAKER_SLUGS[namespace]
    return None if namespace in OPENROUTER_MAKER_SLUGS.values() else namespace


def guard_openrouter_route(profile: dict) -> None:
    """An openrouter profile pins the model's own maker at its base slug, and lists the ids it may answer as."""
    pid, route, model = profile["profile_id"], profile["route"], profile["model"]
    match = OPENROUTER_MODEL.fullmatch(model) if type(model) is str else None
    if match is None:
        _refuse(f"profile {pid}: an openrouter model must be a namespaced model id such as openai/gpt-6-luna, "
                "with no ':' routing variant")
    if match.group(1) in OPENROUTER_ROUTER_NAMESPACES:
        _refuse(f"profile {pid}: {model} is an OpenRouter router; it hides which model served the request")
    if not isinstance(route, dict) or not ROUTE_FIELDS <= set(route) <= ROUTE_FIELDS | OPTIONAL_ROUTE_FIELDS:
        _refuse(f"profile {pid}: route must hold exactly {sorted(ROUTE_FIELDS)}, plus an optional "
                f"{sorted(OPTIONAL_ROUTE_FIELDS)}")
    if "data_collection" in route and route["data_collection"] not in DATA_COLLECTION_VALUES:
        _refuse(f"profile {pid}: route.data_collection must be one of {list(DATA_COLLECTION_VALUES)} when present "
                "(absent means deny)")
    slug = route["only"]
    if type(slug) is not str or not OPENROUTER_SLUG.fullmatch(slug):
        _refuse(f"profile {pid}: route.only must be a base provider slug (lower case, no variant, region or tier "
                "segment such as openai/flex or deepseek/fp8)")
    namespace = match.group(1)
    maker = openrouter_maker_slug(namespace)
    if maker is None:
        _refuse(f"profile {pid}: {namespace!r} is a reserved provider slug alias, not a model namespace; it pins only "
                f"the namespace {next(k for k, v in OPENROUTER_MAKER_SLUGS.items() if v == namespace)!r}")
    if slug != maker:
        named = f"the model's namespace {namespace!r}" if maker == namespace else \
            f"{maker!r}, the provider slug of the maker of namespace {namespace!r}"
        _refuse(f"profile {pid}: route.only {slug!r} is not {named}; only the model's maker serves a comparison "
                "profile (no reseller, cloud or quantized host)")
    name = route["provider_name"]
    if type(name) is not str or not OPENROUTER_PROVIDER_NAME.fullmatch(name):
        _refuse(f"profile {pid}: route.provider_name must be the provider's display name as OpenRouter reports it")
    observed = route["observed_models"]
    if (not isinstance(observed, list) or not 1 <= len(observed) <= MAX_OBSERVED_MODELS or observed[0] != model
            or len(set(map(str, observed))) != len(observed)
            or any(type(o) is not str or not OPENROUTER_MODEL.fullmatch(o) or not o.startswith(namespace + "/")
                   for o in observed[1:])):
        _refuse(f"profile {pid}: route.observed_models must list the requested id first, then at most the "
                "endpoint's dated id in the same namespace, with no repeats")


def route_data_collection(route) -> str:
    """The route's OpenRouter data_collection filter: "deny" unless the route declares "allow"."""
    value = route.get("data_collection", "deny") if isinstance(route, dict) else "deny"
    return value if value in DATA_COLLECTION_VALUES else "deny"


def guard_openrouter_price_row(profile: dict, row: dict) -> None:
    """The row was read from the endpoint the route pins: the same slug and provider, at the standard tier; the ids
    the route accepts are the requested one and, besides it, exactly the endpoint model the listing names."""
    route, pid = profile["route"], profile["profile_id"]
    endpoint_model = row.get("endpoint_model")
    accepted = [profile["model"]] + ([endpoint_model] if endpoint_model != profile["model"] else [])
    if (row.get("provider_slug") != route["only"] or row.get("provider_name") != route["provider_name"]
            or row.get("service_tier") is not None or "service_tier" not in row
            or type(endpoint_model) is not str or route["observed_models"] != accepted
            or row.get("quantization") not in (None, "unknown", "bf16", "fp16", "fp32")):
        _refuse(f"profile {pid}: price row {profile['price']['row']!r} was not read from the endpoint the route pins "
                "(provider_slug, provider_name, endpoint_model and a null service_tier must match the route, and the "
                "endpoint must not be quantized)")


def _profile(profile, sheets: dict, exhibit=None) -> None:
    if not isinstance(profile, dict):
        _refuse("each profile must be an object")
    expected = {"profile_id", "provider", "model", "identity_status", "adapter_profile", "settings", "price",
                "local", "notes"}
    if "kind" in profile:
        if profile["kind"] not in PROFILE_KINDS:
            _refuse(f"profile kind must be one of {list(PROFILE_KINDS)}")
        expected = expected | {"kind"} | ({"expected_observed_model"} if profile["kind"] == "router" else set())
    if profile.get("provider") == "openrouter":
        expected = expected | {"route"}
    if set(profile) != expected:
        _refuse(f"profile fields must be exactly {sorted(expected)}")
    pid = profile["profile_id"]
    if type(pid) is not str or not TOKEN.fullmatch(pid):
        _refuse("profile_id must be a short visible token")
    if profile["provider"] not in PROVIDERS:
        _refuse(f"profile {pid}: provider must be one of {list(PROVIDERS)}")
    if profile["identity_status"] not in IDENTITY_STATUSES:
        _refuse(f"profile {pid}: identity_status must be one of {list(IDENTITY_STATUSES)}")
    if profile["identity_status"] == "unresolved":
        if profile["model"] is not None:
            _refuse(f"profile {pid}: an unresolved profile names no model")
    elif profile["provider"] == "openrouter":
        guard_openrouter_route(profile)
    elif type(profile["model"]) is not str or not TOKEN.fullmatch(profile["model"]):
        _refuse(f"profile {pid}: model must be a short visible token")
    if is_router(profile):
        guard_router_profile(profile, exhibit)
    else:
        guard_router(profile["model"], f"profile {pid}")
    if (exhibit == ROUTER_EXHIBIT) != is_router(profile):
        _refuse(f"profile {pid}: a router exhibit holds only router profiles, and a router profile only a router "
                "exhibit")
    if profile["provider"] == "anthropic":
        if type(profile["adapter_profile"]) is not str:
            _refuse(f"profile {pid}: an anthropic profile names its dispatch_adapter profile")
    elif profile["adapter_profile"] is not None:
        _refuse(f"profile {pid}: only anthropic profiles name an adapter_profile")
    guard_settings(profile)
    price = profile["price"]
    if profile["provider"] == "local":
        if price is not None:
            _refuse(f"profile {pid}: a local profile has no price row; local execution is not zero cost, "
                    "its dollar figure stays unknown")
        local = profile["local"]
        if not isinstance(local, dict) or set(local) != set(LOCAL_FIELDS):
            _refuse(f"profile {pid}: local must hold exactly {list(LOCAL_FIELDS)}")
        if profile["identity_status"] != "unresolved" and any(local[f] is None for f in LOCAL_FIELDS):
            _refuse(f"profile {pid}: a resolved local profile records every artifact/runtime/hardware field")
    else:
        if profile["local"] is not None:
            _refuse(f"profile {pid}: only local profiles carry a local block")
        if not is_router(profile) and (not isinstance(price, dict) or set(price) != {"sheet", "row"}
                                       or price["sheet"] not in sheets):
            _refuse(f"profile {pid}: price must name a pinned sheet and its row")
    if not isinstance(profile["notes"], list) or any(type(n) is not str for n in profile["notes"]):
        _refuse(f"profile {pid}: notes must be a list of strings")


PRIVATE_TASKS_ENV = "HOLDSHORT_PRIVATE_TASKS_DIR"
PLAIN_NAME = re.compile(r"[A-Za-z0-9._-]{1,128}")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def pinned_path(ref: dict, root: Path, env=None) -> Path:
    """Where a pinned task set or key lives. `path` is relative to the repository root. `private_path` is
    relative to the private task directory named by HOLDSHORT_PRIVATE_TASKS_DIR: an absolute directory outside
    the repository, so a held-out set's manifest can be published with its digests and without its cases."""
    if "path" in ref:
        return Path(root) / ref["path"]
    env = os.environ if env is None else env
    relative = ref.get("private_path")
    _check_private_relative(relative)
    base = env.get(PRIVATE_TASKS_ENV)
    if type(base) is not str or not base.strip():
        _refuse(f"this manifest's task set is private: set {PRIVATE_TASKS_ENV} to the absolute path of the private "
                "task directory")
    if not Path(base).is_absolute():
        _refuse(f"{PRIVATE_TASKS_ENV} must be an absolute path")
    resolved = Path(base).resolve()
    target = (resolved / relative).resolve()  # links followed: the file actually read
    for checked in (resolved, target):
        for repository in {Path(root).resolve(), REPO_ROOT.resolve()}:
            if checked == repository or repository in checked.parents:
                _refuse(f"{PRIVATE_TASKS_ENV} and every private file must be outside the repository, or the "
                        "held-out cases would be in it")
    if resolved not in target.parents:
        _refuse("a private file must resolve inside the private task directory")
    return target


def _check_private_relative(relative) -> None:
    """The syntax of a private_path, checked with or without the private files (structure-only included)."""
    if type(relative) is not str or not all(PLAIN_NAME.fullmatch(part) and part not in (".", "..")
                                             for part in relative.split("/")):
        _refuse("private_path must be a relative path of plain names (letters, digits, '.', '_', '-') inside the "
                "private task directory")


def _pin_kind(ref) -> str:
    if isinstance(ref, dict) and set(ref) == {"path", "sha256"}:
        return "public"
    if isinstance(ref, dict) and set(ref) == {"private_path", "sha256"}:
        return "private"
    return "invalid"


def _structure_only_pins(doc: dict, root: Path) -> None:
    """What `check --structure-only` can still verify without the cases: the public policy sources against their
    pinned digests, and that every order condition is a list of distinct case ids covering the same cases."""
    sources = doc["policy_sources"]
    if not isinstance(sources, dict) or not sources:
        _refuse("policy_sources must be an object of source paths and digests")
    try:
        cp.policy_text({"policy_sources": list(sources)}, sources, root)
    except cp.PacketError as error:
        _refuse(str(error))
    cases = None
    for order in doc["order_conditions"] if isinstance(doc["order_conditions"], list) else []:
        ids = order.get("case_order") if isinstance(order, dict) else None
        if (not isinstance(ids, list) or not ids or len(set(map(str, ids))) != len(ids)
                or not all(type(i) is str and TOKEN.fullmatch(i) for i in ids)):
            _refuse("each order condition's case_order must be a list of distinct case ids")
        if cases is not None and set(ids) != cases:
            _refuse("every order condition must cover the same cases")
        cases = set(ids)


def validate_manifest(doc, root: Path = REPO_ROOT, *, require_frozen: bool = True, env=None,
                      content: bool = True) -> dict:
    """Validate a manifest; returns {"tasks", "schedule"} for the runner. Refuses on any drift.

    `content=False` (`check --structure-only`) checks everything but the task set and key themselves: fields, the
    digest, profiles, price sheets, limits and the schedule. It is for a private set where the files are absent;
    the runner always loads the content."""
    if not isinstance(doc, dict) or not TOP_FIELDS <= set(doc) <= TOP_FIELDS | OPTIONAL_TOP_FIELDS:
        _refuse(f"manifest fields must be exactly {sorted(TOP_FIELDS)}, plus an optional exhibit")
    if "exhibit" in doc and doc["exhibit"] != ROUTER_EXHIBIT:
        _refuse(f"exhibit must be {ROUTER_EXHIBIT!r} when present")
    if doc["schema_version"] != 1 or type(doc["schema_version"]) is not int:
        _refuse("schema_version must be 1")
    if type(doc["manifest_id"]) is not str or not TOKEN.fullmatch(doc["manifest_id"]):
        _refuse("manifest_id must be a short visible token")
    if require_frozen:
        guard_digest(doc)
        if doc["status"] != "frozen" or not isinstance(doc["frozen_at"], str):
            _refuse("manifest status must be frozen with a frozen_at instant")
    kinds = {name: _pin_kind(doc[name]) for name in ("task_set", "answer_key")}
    for name, kind in kinds.items():
        if kind == "invalid":
            _refuse(f"{name} must hold exactly path (or private_path) and sha256")
    if kinds["task_set"] != kinds["answer_key"]:
        _refuse("the task set and the answer key must both be private or both be in the repository")
    location = "path" if kinds["task_set"] == "public" else "private_path"
    for name in ("task_set", "answer_key"):
        if location == "private_path":
            _check_private_relative(doc[name]["private_path"])
        if type(doc[name]["sha256"]) is not str or not SHA256_HEX.fullmatch(doc[name]["sha256"]):
            _refuse(f"{name}.sha256 must be a 64-character lowercase hex digest")
    if doc["task_set"][location] == doc["answer_key"][location]:
        _refuse("the answer key must be a separate file from the task set")
    tasks = policy = None
    if not content:
        _structure_only_pins(doc, root)
    if content:
        try:
            private = location == "private_path"  # its errors name the file and the fault, never its content
            tasks = cp.load_task_set(pinned_path(doc["task_set"], root, env), doc["task_set"]["sha256"],
                                     private=private)
            key = cp.load_key(pinned_path(doc["answer_key"], root, env), doc["answer_key"]["sha256"],
                              private=private)
            if sorted(doc["policy_sources"]) != sorted(tasks["policy_sources"]):
                _refuse("policy_sources must pin exactly the task set's policy sources")
            policy = cp.policy_text(tasks, doc["policy_sources"], root)
        except cp.PacketError as error:
            _refuse(str(error))
        if sorted(a["id"] for a in key["answers"]) != sorted(cp.case_ids(tasks)):
            _refuse("the answer key and the task set cover different case ids")
    if type(doc["repeats"]) is not int or doc["repeats"] < MIN_REPEATS:
        _refuse(f"repeats must be an integer of at least {MIN_REPEATS} fresh-context repeats per model")
    orders = doc["order_conditions"]
    if not isinstance(orders, list) or not orders:
        _refuse("declare at least one order condition")
    seen = set()
    for order in orders:
        if not isinstance(order, dict) or set(order) != {"id", "case_order", "description"}:
            _refuse("each order condition holds exactly id, case_order and description")
        if type(order["id"]) is not str or not TOKEN.fullmatch(order["id"]) or order["id"] in seen:
            _refuse("order condition ids must be distinct short tokens")
        seen.add(order["id"])
        if not content:
            continue
        try:
            cp.render_body(tasks, order["case_order"], policy)
        except cp.PacketError as error:
            _refuse(f"order condition {order['id']}: {error}")
    if type(doc["schedule_seed"]) is not str or not doc["schedule_seed"]:
        _refuse("schedule_seed must be a non-empty string")
    if not isinstance(doc["price_sheets"], dict):
        _refuse("price_sheets must be an object")
    for path, ref in doc["price_sheets"].items():
        if not isinstance(ref, dict) or set(ref) != {"revision", "sha256"}:
            _refuse(f"price sheet {path} must hold exactly revision and sha256")
        try:
            sheet = cp.read_json(root / path, ref["sha256"])
        except cp.PacketError as error:
            _refuse(str(error))
        if sheet.get("revision") != ref["revision"]:
            _refuse(f"price sheet {path} revision differs from the manifest")
    profiles = doc["profiles"]
    if not isinstance(profiles, list) or not profiles:
        _refuse("declare at least one profile")
    for profile in profiles:
        _profile(profile, doc["price_sheets"], doc.get("exhibit"))
    ids = [p["profile_id"] for p in profiles]
    if len(set(ids)) != len(ids):
        _refuse("profile ids must be distinct")
    guard_price_rows(doc, root)
    limits = doc["run_limits"]
    if not isinstance(limits, dict) or set(limits) != set(LIMIT_FIELDS):
        _refuse(f"run_limits must hold exactly {list(LIMIT_FIELDS)}")
    for name in LIMIT_FIELDS:
        value = limits[name]
        if type(value) not in (int, float) or isinstance(value, bool) or not value > 0:
            _refuse(f"run_limits.{name} must be a positive number")
    schedule = derive_schedule(doc)
    if limits["max_calls"] < len(schedule):
        _refuse(f"run_limits.max_calls {limits['max_calls']} cannot cover the {len(schedule)} scheduled cells "
                "(one call per cell; there are no retries)")
    guard_output_limit(doc, schedule, require_frozen=require_frozen)
    if require_frozen and cp.canonical_sha256(schedule) != doc["schedule_sha256"]:
        _refuse("the derived schedule differs from schedule_sha256")
    protocol = doc["protocol"]
    if (not isinstance(protocol, dict) or protocol.get("feedback") != "none"
            or protocol.get("retries") != "none" or protocol.get("fresh_context") is not True):
        _refuse("protocol must declare feedback none, retries none and fresh_context true")
    return {"tasks": tasks, "schedule": schedule, "policy": policy}


def load_manifest(path: Path = MANIFEST_PATH, root: Path = REPO_ROOT, *, env=None,
                  content: bool = True) -> tuple[dict, dict]:
    try:
        doc = cp.read_json(path)
    except cp.PacketError as error:
        raise ManifestError(str(error)) from None
    return doc, validate_manifest(doc, root, env=env, content=content)


def _fill_pins(doc: dict, root: Path, env=None) -> dict:
    """A draft's null pins take the current files' digests; a pin already set is checked, never replaced."""
    doc = copy.deepcopy(doc)
    try:
        for name in ("task_set", "answer_key"):
            if _pin_kind(doc.get(name)) != "invalid" and doc[name].get("sha256") is None:
                doc[name]["sha256"] = cp.lf_sha256(pinned_path(doc[name], root, env).read_bytes())
        if isinstance(doc.get("policy_sources"), dict):
            for source, digest in list(doc["policy_sources"].items()):
                if digest is None:
                    doc["policy_sources"][source] = cp.lf_sha256((root / source).read_bytes())
        if isinstance(doc.get("price_sheets"), dict):
            for sheet, ref in doc["price_sheets"].items():
                if isinstance(ref, dict) and ref.get("sha256") is None:
                    ref["sha256"] = cp.lf_sha256((root / sheet).read_bytes())
    except OSError as error:
        # the name only: a private file's directory is not printed
        _refuse(f"a pinned file is unreadable: {Path(str(error.filename)).name}")
    return doc


def freeze(doc: dict, root: Path = REPO_ROOT, now=None, env=None) -> dict:
    """Freeze a draft: refuses a manifest that already carries a digest.

    Null pins (task set, key, policy sources, price sheets) are filled from the
    current files first, so preparing a new manifest needs no hand-computed digest.
    """
    if doc.get("manifest_sha256") is not None:
        _refuse("manifest is already frozen; a changed plan is a new manifest file with a new id")
    doc = _fill_pins(doc, root, env)
    validate_manifest(doc, root, require_frozen=False, env=env)
    frozen = copy.deepcopy(doc)
    frozen["status"] = "frozen"
    frozen["frozen_at"] = (now or datetime.now(timezone.utc)).isoformat()
    frozen["schedule_sha256"] = cp.canonical_sha256(derive_schedule(frozen))
    frozen["manifest_sha256"] = manifest_digest(frozen)
    validate_manifest(frozen, root, env=env)
    return frozen


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate, freeze or print a comparison trial manifest")
    parser.add_argument("command", choices=["check", "freeze", "schedule"])
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--structure-only", action="store_true",
                        help="check: skip the task set and key (a private set whose files are absent); everything "
                             "else, the digest and the schedule included, is still checked")
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            doc = cp.read_json(args.manifest)
            frozen = freeze(doc, args.root)
            args.manifest.write_text(json.dumps(frozen, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"frozen {frozen['manifest_id']}: manifest_sha256 {frozen['manifest_sha256']}")
            return 0
        if args.structure_only and args.command != "check":
            _refuse("--structure-only applies to check only")
        doc, checked = load_manifest(args.manifest, args.root, content=not args.structure_only)
        if args.command == "schedule":
            print(json.dumps(checked["schedule"], indent=1))
            return 0
        print(f"manifest {doc['manifest_id']} OK: {len(doc['profiles'])} profiles, {doc['repeats']} repeats, "
              f"{len(doc['order_conditions'])} order conditions, {len(checked['schedule'])} cells, "
              f"manifest_sha256 {doc['manifest_sha256']}"
              + ("; structure only: the task set and answer key were not read, so their pinned digests, the case "
                 "ids in each order condition and the key's coverage were not verified (the policy sources, the "
                 "schedule and the manifest digest were)" if args.structure_only else ""))
        return 0
    except (ManifestError, cp.PacketError) as error:
        print(f"comparison_manifest: REFUSED - {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
