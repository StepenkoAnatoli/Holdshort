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
    object equal to the standard endpoint's (overrides included). Accepted
    siblings are listed in the row's `sibling_endpoints`;
  * the slug is the maker's (`comparison_manifest.openrouter_maker_slug`): the
    model's namespace, except `x-ai`, whose endpoints are tagged `xai`; `xai` is
    reserved for that and refused as a model namespace;
  * refused when the endpoint reports a quantization (fp8, fp4, int8, ...);
  * a `min_prompt_tokens` price override becomes the row's `long_context`; any
    other override (time of day) may only lower a rate, so the base row stays the
    worst case, and the row notes it; an override above the base refuses;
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
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

try:
    import comparison_manifest as cm
    import comparison_transports as ct
except ImportError:
    from tools import comparison_manifest as cm, comparison_transports as ct

ENDPOINTS_URL = "https://openrouter.ai/api/v1/models/{model}/endpoints"
MAX_BYTES = 4 * 1024 * 1024
RATE = re.compile(r"[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?")
# the quantization an unquantized first-party endpoint reports ("unknown": the maker does not label its own weights)
UNQUANTIZED = (None, "unknown", "bf16", "fp16", "fp32")


class PriceSheetError(ValueError):
    """The endpoints listing cannot price the requested row."""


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
                or sibling["pricing"] != endpoint.get("pricing")):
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
    if siblings:
        row["sibling_endpoints"] = sorted(e["tag"] for e in siblings)
        row["sibling_endpoints_note"] = ("The base slug also routes to these endpoints of the same provider; each lists "
                                         "the same model, no quantization and pricing equal to this row's endpoint.")
    return row


def _apply_overrides(row: dict, overrides, model: str) -> None:
    """Price overrides (`pricing.overrides`). One with `min_prompt_tokens` is long-context pricing: it becomes the
    row's `long_context` (pricing.select_rates applies it above the threshold), its write rate included. Any other
    (time of day, weekdays) may only lower a rate: the base row is then the worst case, which is what the runner
    reserves, and the row says so. An override that raises a rate, or that cannot be read, refuses."""
    if overrides is None or overrides == []:
        return
    if not isinstance(overrides, list) or not all(isinstance(o, dict) for o in overrides):
        raise PriceSheetError(f"{model}: pricing.overrides is not a list of objects")
    base = {"prompt": row["input_rate_per_mtok"], "completion": row["output_rate_per_mtok"],
            "input_cache_write": row["cache_write_rate_per_mtok"]}
    lowered = 0
    for override in overrides:
        rates = {k: _per_mtok(override[k], f"override {k}") for k in base if k in override}
        if "min_prompt_tokens" in override:
            threshold = override["min_prompt_tokens"]
            if (type(threshold) is not int or threshold <= 0 or "long_context" in row
                    or not {"prompt", "completion"} <= set(rates)):
                raise PriceSheetError(f"{model}: a long-context override is malformed or repeated")
            row["long_context"] = {"threshold_input_tokens": threshold - 1,
                                   "input_rate_per_mtok": rates["prompt"],
                                   "output_rate_per_mtok": rates["completion"]}
            if "input_cache_write" in rates:
                row["long_context"]["cache_write_rate_per_mtok"] = rates["input_cache_write"]
            continue
        if any(rate > base[k] for k, rate in rates.items()):
            raise PriceSheetError(f"{model}: a price override raises a rate above the base row; the base row would not "
                                  "be the worst case")
        lowered += 1
    if lowered:
        row["price_overrides_note"] = (f"The endpoint lists {lowered} time-of-day price override(s), each at or below "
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


def _row_arg(value: str) -> tuple:
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._:-]{0,99})=([^@\s]+)@([a-z0-9-]+)", value)
    if match is None:
        raise argparse.ArgumentTypeError("a row is ROW_ID=MODEL_ID@PROVIDER_SLUG")
    return match.groups()


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--revision", required=True)
    parser.add_argument("--row", action="append", type=_row_arg, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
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
