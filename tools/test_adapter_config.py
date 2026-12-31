#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

sys_path = None
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import adapter_config


class TestAdapterConfig(unittest.TestCase):
    def test_load_anthropic(self):
        cfg = adapter_config.load(Path(__file__).resolve().parent / "profiles" / "anthropic.json")
        self.assertEqual(cfg["schema_version"], 1)
        self.assertEqual(cfg["provider"], "anthropic")
        self.assertIn("cloud-C", adapter_config.model_map(cfg))

    def test_missing_fields_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text(json.dumps({"provider": "x"}), encoding="utf-8")
            with self.assertRaises(adapter_config.AdapterConfigError):
                adapter_config.load(p)

    def test_profile_without_price_model_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            p.write_text(json.dumps({
                "schema_version": 1, "provider": "x", "approved_endpoint": "https://e",
                "auth_env_var": "K", "model_for_profile": {"a": "m"},
                "price_model_for_profile": {}
            }), encoding="utf-8")
            with self.assertRaises(adapter_config.AdapterConfigError):
                adapter_config.load(p)


    def test_malformed_values_and_duplicate_keys_refused(self):
        valid = dict(schema_version=1, provider="demo",
                     approved_endpoint="https://example.invalid", auth_env_var="DEMO_KEY",
                     model_for_profile={"a": "m"}, price_model_for_profile={"a": "p"},
                     note={"extra": 1})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            def load(value):
                p.write_text(value if isinstance(value, str) else json.dumps(value),
                             encoding="utf-8")
                return adapter_config.load(p)
            self.assertEqual(load(valid), valid)
            bad = [dict(valid, schema_version=True), dict(valid, schema_version=1.0)]
            for key in ("provider", "approved_endpoint", "auth_env_var"):
                for value in (" ", "", None, 1):
                    bad.append(dict(valid, **{key: value}))
            for key in ("model_for_profile", "price_model_for_profile"):
                for value in ({"a": None}, {"a": True}, {"a": " "}, {"a": "m", " ": "x"}):
                    bad.append(dict(valid, **{key: value}))
            bad.append(json.dumps(valid).replace('"extra": 1', '"extra": 1, "extra": 2'))
            bad.append(json.dumps(valid).replace('"provider": "demo"',
                                                 '"provider": "other", "provider": "demo"'))
            for value in bad:
                with self.subTest(value=value), self.assertRaises(adapter_config.AdapterConfigError):
                    load(value)

if __name__ == "__main__":
    unittest.main(verbosity=2)
