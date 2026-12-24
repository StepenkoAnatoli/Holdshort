#!/usr/bin/env python3
"""Build an OpenRouter price sheet for the model comparison from the public endpoints API.

`GET https://openrouter.ai/api/v1/models/<model id>/endpoints` is public and free
(no key is sent). For each profile row it names a model and the first-party base
provider slug its manifest route pins (`openai`, `deepseek`, `xai`), and this module
keeps exactly that provider's **standard** endpoint:

  * the endpoint whose `tag` is the slug and whose `service_tier` is null; tier
    endpoints (`openai/flex`, `openai/fast`, `.../ultrafast`) are never priced
    and never served, since a base slug does not match them;
  * refused when no such endpoint exists, or when another non-tier endpoint
    shares the slug (`openai/eu`, `deepseek/fp8`, `xai/zdr`): a base slug would
    route to it too. Such a sibling is accepted only when one row prices it as
    well: the same provider and endpoint name, unquantized, and a `pricing`
    object equal to the standard endpoint's (overrides included; compared
    type-strictly, so false is not 0 and 0 is not 0.0). Accepted
    siblings are listed in the row's `sibling_endpoints`;
  * the slug is the maker's (`comparison_manifest.openrouter_maker_slug`): the
    model's namespace, except `x-ai`, whose endpoints are tagged `xai`; `xai` is
    reserved for that and refused as a model namespace;
  * refused when the endpoint reports a quantization (fp8, fp4, int8, ...);
  * a `min_prompt_tokens` price override becomes the row's `long_context`; it
    must restate a listed cache-write price (with none listed, its write rate is
    its input rate);
  * any other override prices a time-of-day window (`utc_days`, `utc_start`,
    `utc_end`). The row's rates are the dearest of the base and every window,
    rate by rate, so the row is the worst case at any hour and is what the
    runner reserves and prices; no credit is claimed for a cheaper window. When
    a window raises a rate, the listed base is kept as `listed_base` and the
    row's `price_overrides_note` says so. Any window refuses together with a
    long-context override (how the two combine is not listed, and a window below
    the base can exceed the long-context rate); a window that raises a rate
    refuses when the endpoint lists a cache-write price it does not restate.
    With no cache-write price listed, a window's write rate is the one it
    restates, else its input rate, and the row takes the dearest of them;
  * refused when the pricing, a window or a long-context override lists any
    field other than the modeled rates (`prompt`, `completion`,
    `input_cache_write`, `input_cache_read`), its own conditions and a
    recognized additive fee (`request`, `image`, `image_output`, `audio`,
    `input_audio_cache`, `internal_reasoning`, `web_search`) at zero: the row
    prices no such fee, and an unknown key refuses whatever its value. A
    nonzero `web_search` price refuses too: the request disables the web plugin
    per request, but an administrator-enforced plugin default ("Prevent
    overrides") blocks that, so the row cannot rely on it (fail closed);
  * refused when a listed cache-read rate exceeds the lowest input rate the row
    charges at any prompt length (cache reads are charged at the input rate);
  * refused when the listing names another model, the endpoint carries a
    discount (the list rate would not be the billed rate), a rate is not a
    non-negative decimal, or the endpoint's `name` is not
    `<provider_name> | <dated model id>` in the model's namespace.

Rates are converted from USD per token to USD per million tokens. The cache-write
rate is the endpoint's `input_cache_write`; with none listed it is the input rate
(as for Arena's DeepSeek row), and the row says so. Cache reads get no credit,
so their price is not kept. Each row records the sha256 of the document it was
read from.

Usage (writes the sheet; review it, then freeze a manifest that pins it):

    python3 tools/openrouter_prices.py --revision openrouter-endpoints-YYYY-MM-DD \\
        --row gpt-6-luna-medium=openai/gpt-6-luna@openai ... --out tools/comparison/prices-openrouter.json

Before a live run, re-read a pinned sheet and check that it still bounds every
rate (writes nothing; exit 0 only when every row is within its pinned rates):

    python3 tools/openrouter_prices.py --check tools/comparison/prices-openrouter.json

A row is within when the re-read endpoint is the same (slug, provider, dated
model, quantization) and, at every prompt length, its input, output and
cache-write rates (the dearest window, long context included) are at or below
the pinned row's, as `pricing.select_rates` and `pricing.cache_write_rate`
apply them. A re-read rate below the pinned one is within: the pinned row then
overstates that cost, and the check prints by how much. A rate above it, or a
changed endpoint, fails: that needs a new sheet revision and a new manifest.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional


def _doc() -> str:
    """This module's docstring, also when python -OO has stripped it. Never raises.

    globals().get, not __doc__: cProfile and trace run this file without that global, and
    the bare name then finds the builtins' own docstring. compile(optimize=0), not
    ast.parse: from Python 3.14 ast.parse follows -OO and drops the docstring as well."""
    doc = globals().get("__doc__")
    if doc is None:
        try:
            doc = ast.get_docstring(compile(
                Path(__file__).read_text(encoding="utf-8"), __file__, "exec",
                ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0), clean=False)
        except Exception:  # whatever is wrong with __file__, a help text must never stop a tool
            pass
    return doc or "No help text.\n\nPython -OO stripped it, and the source could not be read."


try:
    import comparison_manifest as cm
    import comparison_transports as ct
    import pricing
except ImportError:
    from tools import comparison_manifest as cm, comparison_transports as ct, pricing

ENDPOINTS_URL = "https://openrouter.ai/api/v1/models/{model}/endpoints"
MAX_BYTES = 4 * 1024 * 1024
RATE = re.compile(r"[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?")
# the quantization an unquantized first-party endpoint reports ("unknown": the maker does not label its own weights)
UNQUANTIZED = (None, "unknown", "bf16", "fp16", "fp32")


class PriceSheetError(ValueError):
    """The endpoints listing cannot price the requested row."""


def _same_json(a, b) -> bool:
    """JSON equality that keeps types apart, recursively: false is not 0, true is not 1, and 0 is not 0.0 (Python's
    == equates each pair), so a sibling equal to the standard endpoint carries only values its checks have seen."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_json(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_json(x, y) for x, y in zip(a, b))
    return a == b


def _per_mtok(value, what: str) -> float:
    if type(value) is not str or not RATE.fullmatch(value):
        raise PriceSheetError(f"{what} rate {value!r} is not a non-negative decimal string")
    try:
        rate = Decimal(value) * 1_000_000
    except InvalidOperation:
        raise PriceSheetError(f"{what} rate {value!r} is not a non-negative decimal string") from None
    # rounded to 9 places: the per-token strings are exact decimals, so this only drops float noise
    return float(round(rate, 9))


def row_from_endpoints(doc, model: str, slug: str) -> dict:
    """The price row of `slug`'s standard endpoint for `model`, from one endpoints document."""
    match = cm.OPENROUTER_MODEL.fullmatch(model) if type(model) is str else None
    if match is None:
        raise PriceSheetError(f"model id {model!r} is not a namespaced OpenRouter id without a routing variant")
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, dict) or data.get("id") != model or not isinstance(data.get("endpoints"), list):
        raise PriceSheetError(f"the endpoints listing names model {data.get('id') if isinstance(data, dict) else None!r}, "
                              f"not {model!r}")
    rows = [e for e in data["endpoints"] if isinstance(e, dict)]
    standard = [e for e in rows if e.get("tag") == slug and e.get("service_tier") is None]
    siblings = [e for e in rows if type(e.get("tag")) is str and e["tag"].startswith(slug + "/")
                and e.get("service_tier") is None]
    maker = cm.openrouter_maker_slug(match.group(1))
    if maker is None:
        raise PriceSheetError(f"{model}: {match.group(1)!r} is a reserved provider slug alias, not a model namespace")
    if slug != maker:
        raise PriceSheetError(f"{model}: slug {slug!r} is not {maker!r}, the provider slug of the model's maker")
    if not standard:
        raise PriceSheetError(f"{model} has no standard endpoint tagged {slug!r}")
    if len(standard) > 1:
        raise PriceSheetError(f"{model} has more than one standard endpoint tagged {slug!r}; one row cannot price both")
    endpoint = standard[0]
    for sibling in siblings:
        if (sibling.get("provider_name") != endpoint.get("provider_name") or sibling.get("name") != endpoint.get("name")
                or sibling.get("quantization") not in UNQUANTIZED or not isinstance(sibling.get("pricing"), dict)
                or not _same_json(sibling["pricing"], endpoint.get("pricing"))):
            raise PriceSheetError(f"{model} has more than one non-tier endpoint under {slug!r} ({sibling['tag']!r} "
                                  "differs in provider, model, quantization or pricing); the base slug would route to "
                                  "each of them, so one row cannot price them")
    provider = endpoint.get("provider_name")
    if type(provider) is not str or not cm.OPENROUTER_PROVIDER_NAME.fullmatch(provider):
        raise PriceSheetError(f"{model}: provider_name is not a short display name")
    name = endpoint.get("name")
    prefix = f"{provider} | "
    dated = name[len(prefix):] if type(name) is str and name.startswith(prefix) else None
    if dated is None or not cm.OPENROUTER_MODEL.fullmatch(dated) or not dated.startswith(match.group(1) + "/"):
        raise PriceSheetError(f"{model}: endpoint name is not '<provider_name> | <model id>' in {match.group(1)!r}")
    pricing = endpoint.get("pricing")
    if not isinstance(pricing, dict):
        raise PriceSheetError(f"{model}: the endpoint lists no pricing")
    discount = pricing.get("discount")
    if discount is not None and (type(discount) not in (int, float) or discount != 0):
        raise PriceSheetError(f"{model}: the endpoint lists a discount; the list rate would not be the billed rate")
    quantization = endpoint.get("quantization")
    if quantization not in UNQUANTIZED:
        raise PriceSheetError(f"{model}: the {slug!r} endpoint reports quantization {quantization!r}; a comparison "
                              "profile never runs on a quantized host")
    _only_modeled(pricing, {"discount", "overrides"}, model, "the endpoint's pricing")
    row = {"model": model, "provider_slug": slug, "provider_name": provider, "endpoint_model": dated,
           "service_tier": None, "quantization": quantization,
           "input_rate_per_mtok": _per_mtok(pricing.get("prompt"), "input"),
           "output_rate_per_mtok": _per_mtok(pricing.get("completion"), "output")}
    write = pricing.get("input_cache_write")
    if write is None:
        row["cache_write_rate_per_mtok"] = row["input_rate_per_mtok"]
        row["cache_write_note"] = ("The endpoint lists no cache-write price, so cache-write tokens are priced at the "
                                   "input rate; a listed write price would be a new revision.")
    else:
        row["cache_write_rate_per_mtok"] = _per_mtok(write, "cache-write")
    _apply_overrides(row, pricing.get("overrides"), model)
    _check_cache_reads(row, pricing, model)
    if siblings:
        row["sibling_endpoints"] = sorted(e["tag"] for e in siblings)
        row["sibling_endpoints_note"] = ("The base slug also routes to these endpoints of the same provider; each lists "
                                         "the same model, no quantization and pricing equal to this row's endpoint.")
    return row


# The rates this reader models.
MODELED_RATES = {"prompt", "completion", "input_cache_write", "input_cache_read"}
# Additive per-unit fees OpenRouter lists beside the token rates (per request, image, generated image, audio, cached
# audio input, reasoning token, web search). The row prices none of them, so each is accepted only at zero. Any other
# key, and any condition other than an override's own (utc_days, utc_start, utc_end; min_prompt_tokens), refuses
# whatever its value: zero can be a meaningful condition. A nonzero web_search price refuses too: every request
# disables the documented plugin ids (`{"id": "web", "enabled": false}`, OpenRouter's per-request disable of a default
# plugin), but an administrator-enforced default ("Prevent overrides") cannot be overridden by a request, so a search
# the request did not ask for could still be billed. The row fails closed; the owner's plugin statement, the run key's
# credit limit and the runner's reported-cost checks cover the rest (comparison_transports, comparison_runner).
ADDITIVE_FEES = {"request", "image", "image_output", "audio", "input_audio_cache", "internal_reasoning", "web_search"}


def _is_zero_rate(value) -> bool:
    return type(value) is str and RATE.fullmatch(value) is not None and Decimal(value) == 0


def _only_modeled(prices: dict, structural: set, model: str, what: str) -> None:
    for key, value in prices.items():
        if key in MODELED_RATES or key in structural:
            continue
        if key in ADDITIVE_FEES:
            if not _is_zero_rate(value):
                raise PriceSheetError(f"{model}: {what} lists a {key!r} fee of {value!r}; the row does not price that "
                                      "fee, so only a zero rate is accepted for it")
            continue
        raise PriceSheetError(f"{model}: {what} lists {key!r} = {value!r}, a price or condition this reader does not "
                              "know; it is refused whatever its value")


def _check_cache_reads(row: dict, prices: dict, model: str) -> None:
    """Cache reads get no credit: the runner charges them at the input rate. That bounds them only if no listed read
    rate (base, any window, long context) exceeds the lowest input rate the row charges at any prompt length."""
    lowest = row["input_rate_per_mtok"]
    if "long_context" in row:
        lowest = min(lowest, row["long_context"]["input_rate_per_mtok"])
    sources = [prices, *(prices.get("overrides") or [])]
    for source in sources:
        if source.get("input_cache_read") is None:
            continue
        read = _per_mtok(source["input_cache_read"], "cache-read")
        if read > lowest:
            raise PriceSheetError(f"{model}: a cache-read rate of {read:g} per Mtok exceeds the row's lowest input rate "
                                  f"({lowest:g}); cache reads are charged at the input rate, which would not bound it")


# The conditions of a time-of-day price window, as OpenRouter lists them (`utc_start`/`utc_end` are HHMM in UTC)
WINDOW_KEYS = {"utc_days", "utc_start", "utc_end"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _window_ok(override: dict) -> bool:
    """A time-of-day window names at least one condition, and each condition it names can be read."""
    named = WINDOW_KEYS & set(override)
    if not named:
        return False
    days = override.get("utc_days", list(WEEKDAYS))
    if not isinstance(days, list) or not days or any(d not in WEEKDAYS for d in days):
        return False
    for key in ("utc_start", "utc_end"):
        value = override.get(key, 0)
        if type(value) is not int or not 0 <= value <= 2400 or value % 100 >= 60:
            return False
    return True


def _apply_overrides(row: dict, overrides, model: str) -> None:
    """Price overrides (`pricing.overrides`). One with `min_prompt_tokens` is long-context pricing: it becomes the
    row's `long_context` (pricing.select_rates applies it above the threshold), its write rate included. Any other is
    a time-of-day window: the row's rates become the dearest of the base and every window, rate by rate, so the row is
    the worst case at any hour, which is what the runner reserves and prices. An override that cannot be read refuses;
    so does any window, a lowering one too, when the endpoint also lists long-context pricing (how a window and a long
    prompt combine is not listed), and a window that raises a rate when the endpoint lists a cache-write price the
    window does not restate."""
    if overrides is None or overrides == []:
        return
    if not isinstance(overrides, list) or not all(isinstance(o, dict) for o in overrides):
        raise PriceSheetError(f"{model}: pricing.overrides is not a list of objects")
    base = {"prompt": row["input_rate_per_mtok"], "completion": row["output_rate_per_mtok"],
            "input_cache_write": row["cache_write_rate_per_mtok"]}
    write_listed = "cache_write_note" not in row
    dearest = dict(base)
    windows = raising = 0
    for override in overrides:
        rates = {k: _per_mtok(override[k], f"override {k}") for k in base if k in override}
        if "min_prompt_tokens" in override:
            threshold = override["min_prompt_tokens"]
            if (type(threshold) is not int or threshold <= 0 or "long_context" in row
                    or not {"prompt", "completion"} <= set(rates) or WINDOW_KEYS & set(override)):
                raise PriceSheetError(f"{model}: a long-context override is malformed or repeated")
            _only_modeled(override, {"min_prompt_tokens"}, model, "a long-context override")
            row["long_context"] = {"threshold_input_tokens": threshold - 1,
                                   "input_rate_per_mtok": rates["prompt"],
                                   "output_rate_per_mtok": rates["completion"]}
            if "input_cache_write" in rates:
                row["long_context"]["cache_write_rate_per_mtok"] = rates["input_cache_write"]
            elif write_listed:
                raise PriceSheetError(f"{model}: a long-context override does not restate the listed cache-write "
                                      "price, so its write rate above the threshold is not known")
            else:  # an unlisted write price follows the input rate, above the threshold too
                row["long_context"]["cache_write_rate_per_mtok"] = rates["prompt"]
            continue
        if not _window_ok(override):
            raise PriceSheetError(f"{model}: a price override is neither long-context pricing nor a readable "
                                  "time-of-day window")
        _only_modeled(override, WINDOW_KEYS, model, "a time-of-day window")
        windows += 1
        charged = dict(rates)
        if not write_listed and "input_cache_write" not in charged:
            # an unlisted write price follows the input rate, in a window too
            charged["input_cache_write"] = charged.get("prompt", base["prompt"])
        if not any(rate > base[k] for k, rate in charged.items()):
            continue
        raising += 1
        if write_listed and "input_cache_write" not in rates:
            raise PriceSheetError(f"{model}: a time-of-day window raises a rate but does not restate the listed "
                                  "cache-write price, so that window's write rate is not known")
        for k, rate in charged.items():
            dearest[k] = max(dearest[k], rate)
    if windows and "long_context" in row:
        # which applies to a long prompt inside a window is not listed; a window below the base can still exceed the
        # long-context rate, so no row bounds every prompt length
        raise PriceSheetError(f"{model}: the endpoint lists a time-of-day window and long-context pricing; how the two "
                              "combine is not listed, so no row is the worst case")
    if not windows:
        return
    if raising:
        row["listed_base"] = {"input_rate_per_mtok": base["prompt"], "output_rate_per_mtok": base["completion"],
                              "cache_write_rate_per_mtok": base["input_cache_write"]}
        row["input_rate_per_mtok"] = dearest["prompt"]
        row["output_rate_per_mtok"] = dearest["completion"]
        row["cache_write_rate_per_mtok"] = dearest["input_cache_write"]
        row["price_overrides_note"] = (
            f"The endpoint lists {windows} time-of-day price window(s); {raising} raise a rate above the listed base "
            f"(kept as listed_base). The rates here are the dearest window's, rate by rate: the worst case at any "
            "hour, which is what is reserved and priced (no credit is claimed for a cheaper window).")
    else:
        row["price_overrides_note"] = (f"The endpoint lists {windows} time-of-day price override(s), each at or below "
                                       "the base rates; the base rates are the worst case and are what is reserved "
                                       "and priced (no credit is claimed for a cheaper window).")


def fetch(model: str, *, opener=None, timeout_s: float = 30) -> bytes:
    """The endpoints document for one model, as bytes. Public: no key is sent."""
    request = urllib.request.Request(ENDPOINTS_URL.format(model=model), method="GET",
                                     headers={"user-agent": ct.USER_AGENT, "accept": "application/json"})
    http = opener or urllib.request.build_opener()
    with http.open(request, timeout=timeout_s) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise PriceSheetError(f"the endpoints listing for {model} exceeds {MAX_BYTES} bytes")
    return body


def build_sheet(rows: Iterable[tuple], *, revision: str, fetched_at: str, opener=None) -> dict:
    """A price sheet: `rows` is (row id, model id, provider slug) per profile row."""
    profiles = {}
    for row_id, model, slug in rows:
        if cm.OPENROUTER_MODEL.fullmatch(model) is None:
            raise PriceSheetError(f"model id {model!r} is not a namespaced OpenRouter id without a routing variant")
        body = fetch(model, opener=opener)
        try:
            doc = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError):
            raise PriceSheetError(f"the endpoints listing for {model} is not JSON") from None
        row = row_from_endpoints(doc, model, slug)
        row["source_sha256"] = hashlib.sha256(body).hexdigest()
        row["bounds_source"] = (f"GET {ENDPOINTS_URL.format(model=model)} at {fetched_at}: the {slug!r} endpoint at the "
                                "standard tier; cache-read price omitted (no cache-read credit claimed)")
        profiles[row_id] = row
    return {"_comment": "OpenRouter list rates, USD per million tokens, read from the public endpoints API by "
                        "tools/openrouter_prices.py. Re-read them before a live run; a changed rate is a new revision "
                        "and a new manifest.",
            "revision": revision, "currency": "USD",
            "source": f"https://openrouter.ai/api/v1/models/<id>/endpoints, fetched {fetched_at}",
            "profiles": profiles}


IDENTITY_FIELDS = ("model", "provider_slug", "provider_name", "endpoint_model", "service_tier", "quantization")


def _rates_at(row: dict, in_toks: int) -> tuple:
    """(input, output, cache write) per Mtok at a prompt of `in_toks`, as the runner prices it."""
    return (*pricing.select_rates(row, in_toks), pricing.cache_write_rate(row, in_toks))


def compare_row(pinned: dict, current: dict) -> tuple:
    """(status, lines): `within` when `current` (a fresh read) is the same endpoint and no rate at any prompt length
    exceeds `pinned`'s; `exceeds` or `changed` otherwise. Rates are piecewise constant in the prompt length with steps
    only at a long-context threshold, so comparing them at 0 and just past each threshold either row lists covers every
    length."""
    lines = []
    changed = [f for f in IDENTITY_FIELDS if pinned.get(f) != current.get(f)]
    if changed:
        return "changed", [f"{f}: pinned {pinned.get(f)!r}, now {current.get(f)!r}" for f in changed]
    pricing.validate_profile(pinned)
    pricing.validate_profile(current)
    lengths = {0}
    for row in (pinned, current):
        if isinstance(row.get("long_context"), dict):
            lengths.add(row["long_context"]["threshold_input_tokens"] + 1)
    status = "within"
    for n in sorted(lengths):
        was, now = _rates_at(pinned, n), _rates_at(current, n)
        for name, a, b in zip(("input", "output", "cache write"), was, now):
            if a is None or b is None:
                if a is not b:
                    status = "exceeds"
                    lines.append(f"{name} at {n}+ prompt tokens: now {b!r}, pinned {a!r} (one row lists no rate)")
            elif b > a:
                status = "exceeds"
                lines.append(f"{name} at {n}+ prompt tokens: now {b:g} > pinned {a:g} per Mtok")
            elif b < a:
                lines.append(f"{name} at {n}+ prompt tokens: now {b:g} < pinned {a:g} per Mtok (pinned overstates)")
    return status, lines


def check_sheet(path: Path, *, opener=None, out=sys.stdout) -> int:
    """Re-read every row of a pinned sheet and print whether it still bounds the endpoint's rates. 0: all within."""
    sheet = json.loads(path.read_text(encoding="utf-8"))
    profiles = sheet.get("profiles") if isinstance(sheet, dict) else None
    if not isinstance(profiles, dict) or not profiles:
        raise PriceSheetError(f"{path} lists no profiles")
    failed = 0
    for row_id, pinned in profiles.items():
        model, slug = pinned.get("model"), pinned.get("provider_slug")
        if type(model) is not str or type(slug) is not str or cm.OPENROUTER_MODEL.fullmatch(model) is None:
            raise PriceSheetError(f"{path}: row {row_id!r} names no OpenRouter model and slug")
        try:
            doc = json.loads(fetch(model, opener=opener).decode("utf-8"))
        except (ValueError, UnicodeError):
            raise PriceSheetError(f"the endpoints listing for {model} is not JSON") from None
        try:
            current = row_from_endpoints(doc, model, slug)
        except PriceSheetError as error:
            status, lines = "refused", [str(error)]
        else:
            status, lines = compare_row(pinned, current)
            dear = (f"now {current['input_rate_per_mtok']:g}/{current['output_rate_per_mtok']:g}/"
                    f"{current['cache_write_rate_per_mtok']:g}, pinned {pinned['input_rate_per_mtok']:g}/"
                    f"{pinned['output_rate_per_mtok']:g}/{pinned['cache_write_rate_per_mtok']:g} per Mtok "
                    "(in/out/write, short prompt, dearest window)")
            lines.insert(0, dear)
            if "listed_base" in current:
                b = current["listed_base"]
                lines.insert(1, f"listed base {b['input_rate_per_mtok']:g}/{b['output_rate_per_mtok']:g}/"
                                f"{b['cache_write_rate_per_mtok']:g}; {current['price_overrides_note']}")
        failed += status != "within"
        print(f"{row_id}: {status}", file=out)
        for line in lines:
            print(f"  {line}", file=out)
    print(f"{len(profiles) - failed} of {len(profiles)} row(s) within the pinned rates of {path}", file=out)
    return 0 if failed == 0 else 1


def _row_arg(value: str) -> tuple:
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._:-]{0,99})=([^@\s]+)@([a-z0-9-]+)", value)
    if match is None:
        raise argparse.ArgumentTypeError("a row is ROW_ID=MODEL_ID@PROVIDER_SLUG")
    return match.groups()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=_doc().splitlines()[0])
    parser.add_argument("--check", type=Path, help="re-read a pinned sheet and check that it bounds every rate")
    parser.add_argument("--revision")
    parser.add_argument("--row", action="append", type=_row_arg)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.check is not None:
        if args.revision or args.row or args.out:
            parser.error("--check takes no --revision, --row or --out")
        try:
            return check_sheet(args.check)
        except (PriceSheetError, pricing.UnpriceableProfile, OSError, ValueError) as error:
            print(f"refused: {error}", file=sys.stderr)
            return 1
    if not (args.revision and args.row and args.out):
        parser.error("building a sheet needs --revision, at least one --row and --out")
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        sheet = build_sheet(args.row, revision=args.revision, fetched_at=fetched_at)
    except (PriceSheetError, OSError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    args.out.write_text(json.dumps(sheet, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out} ({len(sheet['profiles'])} rows, revision {args.revision})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
