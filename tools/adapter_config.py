"""Unified adapter profile configuration loader.

Provider facts use this common schema. Each adapter still enforces its own
endpoint authorization, payload rules, and qualification before transport.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict


REQUIRED_TOP = {"schema_version", "provider", "approved_endpoint", "auth_env_var",
                "model_for_profile", "price_model_for_profile"}


class AdapterConfigError(ValueError):
    pass


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise AdapterConfigError("duplicate adapter config key")
        result[key] = value
    return result


def _nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def load(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, UnicodeError) as exc:
        raise AdapterConfigError(f"cannot read adapter config: {exc}") from None
    if not isinstance(data, dict):
        raise AdapterConfigError("adapter config must be an object")
    missing = REQUIRED_TOP - set(data)
    if missing:
        raise AdapterConfigError(f"missing required fields: {sorted(missing)}")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise AdapterConfigError("schema_version must be 1")
    if not isinstance(data["model_for_profile"], dict) or not data["model_for_profile"]:
        raise AdapterConfigError("model_for_profile must be a nonempty object")
    if not isinstance(data["price_model_for_profile"], dict):
        raise AdapterConfigError("price_model_for_profile must be an object")
    for key in ("provider", "approved_endpoint", "auth_env_var"):
        if not _nonblank(data[key]):
            raise AdapterConfigError(f"invalid {key}")
    for key in ("model_for_profile", "price_model_for_profile"):
        if not all(_nonblank(k) and _nonblank(v) for k, v in data[key].items()):
            raise AdapterConfigError(f"invalid {key}")
    # every mapped profile must have a price model
    for pid in data["model_for_profile"]:
        if pid not in data["price_model_for_profile"]:
            raise AdapterConfigError(f"profile {pid!r} lacks a price_model_for_profile entry")
    return data


def model_map(cfg: Dict[str, Any]) -> Dict[str, str]:
    return dict(cfg["model_for_profile"])


def price_model_map(cfg: Dict[str, Any]) -> Dict[str, str]:
    return dict(cfg["price_model_for_profile"])
