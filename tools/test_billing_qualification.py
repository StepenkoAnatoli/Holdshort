"""Invented local qualification records; these fixtures are not provider evidence."""
from copy import deepcopy
import hashlib
import json
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
import unittest.mock

import billing_qualification as bq
import qualify_billing as qb

MODELS = {"cloud-S": "claude-sonnet-5-5", "cloud-C": "claude-haiku-5-5",
          "cloud-O": "claude-opus-5-5", "cloud-F": "claude-fable-5-1"}
PRICE_MODELS = {"cloud-S": "Claude Sonnet 5.5", "cloud-C": "Claude Haiku 5.5",
                "cloud-O": "Claude Opus 5.5", "cloud-F": "Claude Fable 5.1"}
ENDPOINT = "https://api.anthropic.com"


def synthetic_fixture(directory):
    """Write invented artifacts only under a disposable folder. They stand in for a host's reviewed record so that the
    adapter's real path can be tested on fake transports, so they cannot carry the text of a synthetic record, which
    that path refuses."""
    root = Path(directory)
    price_path, record_path = root / "synthetic-prices.json", root / "synthetic-qualification.json"
    price_bytes = Path(__file__).with_name("prices-2.json").read_bytes()
    price_path.write_bytes(price_bytes)
    refs = []
    for kind in sorted(bq.EVIDENCE_KINDS):
        artifact = root / (kind + ".txt")
        body = ("Unit-test fixture: no provider qualification or real ceiling established. " + kind).encode()
        artifact.write_bytes(body)
        refs.append({"kind": kind, "path": artifact.name, "sha256": hashlib.sha256(body).hexdigest()})
    record = {"schema_version": 1, "qualified": True,
              "qualification_scope": bq.QUALIFICATION_SCOPE, "final_bill_guaranteed": False,
              "endpoint": ENDPOINT, "request_mode": bq.REQUEST_MODE,
              "price_revision": json.loads(price_bytes)["revision"],
              "price_sha256": hashlib.sha256(price_bytes).hexdigest(),
              "verified_at": 1000, "expires_at": 2000, "evidence_refs": refs,
              "note": "unit-test fixture, never use for live dispatch", "profiles": {}}
    for profile, model in MODELS.items():
        record["profiles"][profile] = {"model_id": model, "price_model": PRICE_MODELS[profile],
            "input_token_ceiling": 10000, "max_output_tokens": 4096,
            "bound_kind": "provider-enforced-token-ceiling", "evidence_refs": deepcopy(refs)}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    return record_path, price_path, record


class BillingQualification(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.record_path, self.price_path, self.record = synthetic_fixture(self.temp.name)

    def load(self, now=1500):
        return bq.load_qualification(self.record_path, self.price_path,
            endpoint=ENDPOINT, models=MODELS, price_models=PRICE_MODELS, now=now)

    def save(self, record):
        self.record_path.write_text(json.dumps(record), encoding="utf-8")

    def test_fresh_matching_synthetic_record(self):
        self.assertEqual(self.load(), self.record)
        self.assertFalse(self.load()["final_bill_guaranteed"])

    def test_default_record_remains_unqualified(self):
        with self.assertRaises(bq.BillingQualificationError):
            bq.load_qualification(Path(__file__).with_name("live_billing_qualification.json"),
                self.price_path, endpoint=ENDPOINT, models=MODELS, price_models=PRICE_MODELS)

    def test_configuration_and_scope_mismatches_refused(self):
        for field, value in (("qualified", False), ("qualified", 1), ("schema_version", True),
                             ("endpoint", "https://foreign.invalid"), ("request_mode", "tools"),
                             ("qualification_scope", "final-bill"), ("final_bill_guaranteed", True),
                             ("price_revision", "different"), ("price_sha256", "0" * 64)):
            with self.subTest(field=field, value=value):
                self.save(dict(self.record, **{field: value}))
                with self.assertRaises(bq.BillingQualificationError): self.load()

    def test_expiry_future_and_nonfinite_times_refused(self):
        for now in (999, 2000, float("nan"), float("inf"), True, -1):
            with self.subTest(now=now), self.assertRaises(bq.BillingQualificationError): self.load(now)
        for field in ("verified_at", "expires_at"):
            self.save(dict(self.record, **{field: None}))
            with self.assertRaises(bq.BillingQualificationError): self.load()

    def test_changed_price_bytes_refused(self):
        self.price_path.write_bytes(self.price_path.read_bytes() + b" ")
        with self.assertRaises(bq.BillingQualificationError): self.load()

    def test_artifact_integrity_presence_and_scope_required(self):
        ref = self.record["evidence_refs"][0]
        artifact = self.record_path.parent / ref["path"]
        artifact.write_text("changed private capture", encoding="utf-8")
        with self.assertRaises(bq.BillingQualificationError) as error: self.load()
        self.assertNotIn("private capture", str(error.exception))
        artifact.unlink()
        with self.assertRaises(bq.BillingQualificationError): self.load()

    def test_invalid_evidence_and_paths_fail_closed(self):
        for refs in ([], ["fixture://not-a-capture"], [{"kind": []}],
                     [dict(self.record["evidence_refs"][0], path="../outside.txt")],
                     [dict(self.record["evidence_refs"][0], path="https://example.invalid/data")],
                     self.record["evidence_refs"][:1]):
            self.save(dict(self.record, evidence_refs=refs))
            with self.assertRaises(bq.BillingQualificationError): self.load()

    def test_profile_identity_ceiling_and_evidence_required(self):
        for field, value in (("model_id", "different"), ("price_model", "different"),
                             ("input_token_ceiling", 0), ("input_token_ceiling", True),
                             ("max_output_tokens", 1.5), ("bound_kind", "estimate"),
                             ("evidence_refs", [])):
            record = deepcopy(self.record); record["profiles"]["cloud-C"][field] = value
            self.save(record)
            with self.subTest(field=field), self.assertRaises(bq.BillingQualificationError): self.load()

    def test_a_synthetic_record_cannot_qualify_a_real_send(self):
        """B7: `synthetic` wrote a record the real adapter accepted, and built the provider request from."""
        import dispatch_adapter as da
        out = Path(self.temp.name) / "synthetic"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(qb.main(["synthetic", str(out)]), 0)
            record, prices = out / "synthetic-qualification.json", out / "synthetic-prices.json"
            self.assertEqual(qb.main(["validate", str(record), "--prices", str(prices)]), 2)
        doc = json.loads(record.read_text(encoding="utf-8"))
        self.assertIs(doc["synthetic"], True)
        self.assertTrue(doc["endpoint"].endswith(".invalid"))
        with unittest.mock.patch.object(da, "_post", side_effect=AssertionError("a request was built")):
            with self.assertRaisesRegex(da.DispatchRefused, "does not match the supported request scope"):
                da.build_dispatch_fn(api_key="k", qualification_path=record, prices_path=prices)
            # as versions before the reserved endpoint wrote it: the approved endpoint, and no "synthetic" field
            old = {key: value for key, value in doc.items() if key != "synthetic"}
            old["endpoint"] = qb.ENDPOINT
            plain = dict(old, note="reviewed")
            for name, changed in (("older version", old), ("marked", dict(plain, synthetic=True)),
                                  ("marked oddly", dict(plain, synthetic="yes")), ("evidence alone", plain),
                                  ("note alone", dict(self.record, note=old["note"], verified_at=doc["verified_at"],
                                                      expires_at=doc["expires_at"]))):
                folder = Path(self.temp.name) if name == "note alone" else out
                target = folder / "changed.json"
                target.write_text(json.dumps(changed), encoding="utf-8")
                with self.subTest(name), self.assertRaisesRegex(da.DispatchRefused, "synthetic test record"):
                    da.build_dispatch_fn(api_key="k", qualification_path=target, prices_path=prices)

    def test_synthetic_evidence_is_recognised_when_rewrapped_or_reencoded(self):
        for body in (b"Synthetic\r\n  test only", "SYNTHETIC TEST ONLY: x".encode("utf-16"),
                     json.dumps({"captured": "SYNTHETIC\r\n\tTEST ONLY"}).encode()):
            record = deepcopy(self.record)
            (Path(self.temp.name) / "rate.txt").write_bytes(body)
            for refs in (record["evidence_refs"], *(p["evidence_refs"] for p in record["profiles"].values())):
                next(r for r in refs if r["kind"] == "rate")["sha256"] = hashlib.sha256(body).hexdigest()
            self.save(record)
            with self.subTest(body=body), self.assertRaisesRegex(bq.BillingQualificationError, "synthetic test record"):
                self.load()

    def test_a_synthetic_note_is_recognised_however_it_is_wrapped(self):
        for note in ("SYNTHETIC\nTEST ONLY", "synthetic\ttest only", "Reviewed.\r\nSynthetic\r\nTest\r\nOnly",
                     "SYNTHETIC\u00a0TEST\u2028ONLY", "SYNTHETIC \n\t TEST  ONLY", ["SYNTHETIC\nTEST ONLY"],
                     {"text": "SYNTHETIC\nTEST ONLY"}):
            self.save(dict(self.record, note=note))
            with self.subTest(note=note), self.assertRaisesRegex(bq.BillingQualificationError, "synthetic test record"):
                self.load()
        for note in ("Reviewed on 2 pages:\n\trates,\r\n\tlimits; no synthetic data. Test only cloud-C first.",
                     r"see C:\new\test only", "", None):
            self.save(dict(self.record, note=note))
            with self.subTest(note=note):
                self.assertEqual(self.load()["note"], note)
        self.save({key: value for key, value in self.record.items() if key != "note"})
        self.load()

    def test_evidence_that_turns_synthetic_stops_an_adapter_already_built(self):
        import dispatch_adapter as da
        sent = []
        with unittest.mock.patch.object(da, "_post", side_effect=lambda *a, **k: sent.append(a)):
            send = da.build_dispatch_fn(api_key="k", qualification_path=self.record_path, prices_path=self.price_path,
                                        now_fn=lambda: 1500)
            record = deepcopy(self.record)
            record["note"] = "SYNTHETIC TEST ONLY, never use for live dispatch"
            self.save(record)
            with self.assertRaisesRegex(da.DispatchRefused, "synthetic test record"):
                send("cloud-C", "x")
        self.assertEqual(sent, [])

    def test_arbitrary_record_shapes_refused(self):
        for record in (None, [], {}, True, {"qualified": True, "schema_version": []}):
            self.save(record)
            with self.assertRaises(bq.BillingQualificationError): self.load()


if __name__ == "__main__":
    unittest.main(verbosity=2)
