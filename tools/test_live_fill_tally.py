"""Local synthetic evidence validation and sampling tests; no provider calls."""
import contextlib
import copy
import csv
import errno
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

import gen_live_fill_sheet as gen
import live_fill_tally as tally
import pilot_report as report


@contextlib.contextmanager
def disk_full_on_write(nth: int = 1, keep: int = 64):
    """Files open as usual, but the nth text-mode file opened for writing puts down only its first `keep` characters,
    flushes them and raises ENOSPC: an offline stand-in for a disk that fills part-way through a write."""
    real_open = io.open
    opened = [0]

    class Failing:
        def __init__(self, fh):
            self._fh = fh

        def write(self, text):
            self._fh.write(text[:keep])
            self._fh.flush()
            raise OSError(errno.ENOSPC, "No space left on device (injected)")

        def __getattr__(self, name):
            return getattr(self._fh, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

    def failing_open(file, mode="r", *args, **kwargs):
        fh = real_open(file, mode, *args, **kwargs)
        if any(m in mode for m in "wax") and "b" not in mode:
            opened[0] += 1
            if opened[0] == nth:
                return Failing(fh)
        return fh

    with mock.patch("builtins.open", failing_open), mock.patch("io.open", failing_open):
        yield


def _can_symlink() -> bool:
    """Whether this host makes a file symlink: Windows needs a privilege (or Developer Mode) for one."""
    with tempfile.TemporaryDirectory() as d:
        try:
            os.symlink(os.path.join(d, "target"), os.path.join(d, "link"))
        except (OSError, NotImplementedError):
            return False
        return os.path.islink(os.path.join(d, "link"))


NEEDS_SYMLINKS = unittest.skipUnless(_can_symlink(), "this host cannot make a symlink (Windows without the privilege "
                                                     "or Developer Mode)")


PRICES = tally.load_prices()


def entry(task="live-1", ts=100, **changes):
    result = {"task_id": task, "ts": ts, "profile_id": "cloud-C",
              "input_tokens": 1000, "output_tokens": 100,
              "cost_usd": report.recompute_cost(PRICES, "cloud-C", 1000, 100),
              "decision": "dispatched", "reason": "synthetic"}
    result.update(changes)
    return result


class LiveFill(unittest.TestCase):
    def sheet(self):
        return gen.build_sheet()

    def assignments(self):
        return {task: {"arm": "B", "cell": "T-01"} for task in ("live-1", "live-2")}

    def test_capacity_meets_ratified_target_and_repeats(self):
        sheet = self.sheet()
        self.assertEqual(len(sheet["cells"]), 20)
        self.assertEqual(len(gen.csv_rows(sheet)), 80)
        for arm in sheet["arms"]:
            self.assertEqual(sum(len(c["observations"]) for c in sheet["cells"].values() if c["arm"] == arm), 20)
        for cell in sheet["cells"].values():
            self.assertEqual([o["repeat"] for o in cell["observations"]], [1, 2, 1, 2])
            self.assertEqual(cell["planned_observations"], 4)
        self.assertTrue(tally.tally_summary(sheet)["integrity_ok"])

    def test_a_dry_run_is_never_an_observation(self):
        dry = entry(decision="simulated", dry_run=True, reservation_id="r", transport_started_at=None)
        reserved = entry(decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None,
                         reservation_id="r")
        unmarked = {**dry, "decision": "dispatched"}
        del unmarked["dry_run"]  # as versions before the marker wrote it
        for row in (dry, unmarked, entry(decision="blocked-gate4", dry_run=True, input_tokens=0, output_tokens=0,
                                         cost_usd=0)):
            with self.subTest(row=row["decision"]):
                sheet = self.sheet()
                rows = [row] if row["decision"] == "blocked-gate4" else [reserved, row]
                findings = tally.import_from_ledger(sheet, rows, self.assignments(), PRICES)
                self.assertEqual([f["kind"] for f in findings], ["dry-run"])
                self.assertEqual(tally.tally_summary(sheet, PRICES)["observations_recorded"], 0)
                # not assigned: a warm-up in an older pilot ledger must not fail every close
                self.assertEqual(tally.import_from_ledger(self.sheet(), rows, {}, PRICES), [])

    def assert_recorded_once(self, sheet, ledger, assignments, count):
        self.assertEqual(tally.import_from_ledger(sheet, ledger, assignments), [])
        sheet = json.loads(json.dumps(sheet))
        self.assertEqual(tally.check_integrity(sheet), [])
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], count)
        before = copy.deepcopy(sheet)
        self.assertEqual(tally.import_from_ledger(sheet, ledger, assignments), [])
        self.assertEqual(sheet, before)

    def test_a_send_recorded_before_transport_times_existed_is_an_observation(self):
        reserved = entry(decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None, reservation_id="r")
        for name, sent in (("neither field", entry(reservation_id="r")),
                           ("a null finish only", entry(reservation_id="r", transport_finished_at=None))):
            for stray in (False, True):  # an empty slot that holds a null of its own must not pass it on
                with self.subTest(name, stray=stray):
                    self.assertNotIn("transport_started_at", sent)
                    sheet = self.sheet()
                    if stray:
                        for cell in sheet["cells"].values():
                            for obs in cell["observations"]:
                                obs.update(transport_started_at=None, transport_finished_at=None)
                    self.assert_recorded_once(sheet, [reserved, sent], self.assignments(), 1)

    def test_the_frozen_schedule_takes_sends_recorded_before_transport_times_existed(self):
        plan, rows = self.frozen_rows()
        ledger = []
        for n, row in enumerate(rows[:3]):
            self.assertNotIn("transport_started_at", row)
            ledger += [{**row, "decision": "dispatch-reserved", "input_tokens": None, "output_tokens": None,
                        "cost_usd": None, "reservation_id": f"r{n}"}, {**row, "reservation_id": f"r{n}"}]
        self.assert_recorded_once(self.sheet(), ledger, plan["assignments"], 3)

    def test_only_a_real_work_send_stands_in_for_a_dry_run(self):
        reserved = entry(decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None, reservation_id="r")
        dry = entry(reservation_id="r", transport_started_at=None)  # as main wrote it
        nothing = dict(input_tokens=0, output_tokens=0, cost_usd=0)
        for other, kinds in ((entry(decision="verification-complete", **nothing), ["dry-run"]),
                             (entry(decision="task-abandoned", **nothing), ["dry-run"]),
                             (entry(decision="blocked-uncertain", **nothing), ["dry-run"]),
                             (entry(purpose="verification", ts=101), ["dry-run"]),
                             (entry(ts=101), [])):
            with self.subTest(other=other["decision"], purpose=other.get("purpose")):
                sheet = self.sheet()
                findings = tally.import_from_ledger(sheet, [reserved, dry, other], self.assignments(), PRICES)
                self.assertEqual([f["kind"] for f in findings], kinds)
                self.assertEqual(tally.tally_summary(sheet, PRICES)["observations_recorded"], int(not kinds))

    def test_a_dry_run_neither_starts_nor_disturbs_the_frozen_schedule(self):
        plan, rows = self.frozen_rows()

        def dry_run(task):
            return [entry(task, ts=1, decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None,
                          reservation_id="w"), entry(task, ts=1, reservation_id="w", transport_started_at=None)]
        first = rows[0]["task_id"]
        verified = entry(first, ts=2, decision="verification-complete", input_tokens=0, output_tokens=0, cost_usd=0)
        for name, ledger, kinds, placed in (
                ("a warm-up of its own, then trial 1", dry_run("dryrun-1") + [rows[0]], [], 1),
                ("trial 1 dry, then real", dry_run(first) + [rows[0]], [], 1),
                ("trial 1 only dry", dry_run(first) + [verified], ["dry-run"], 0),
                ("trial 1 only dry, trial 2 sent", dry_run(first) + [verified, rows[1]], ["schedule-drift"], 0)):
            with self.subTest(name):
                sheet = self.sheet()
                findings = tally.import_from_ledger(sheet, ledger, plan["assignments"])
                self.assertEqual([f["kind"] for f in findings], kinds, findings)
                self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], placed)
                self.assertFalse(any("remove its assignment" in f["detail"] for f in findings))

    def test_csv_headers_are_unique_and_preserve_planned_task(self):
        self.assertEqual(len(gen.CSV_FIELDS), len(set(gen.CSV_FIELDS)))
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=gen.CSV_FIELDS)
        writer.writeheader(); writer.writerows(gen.csv_rows(self.sheet()))
        row = next(csv.DictReader(io.StringIO(stream.getvalue())))
        self.assertEqual(row["planned_task_id"], "T-01")
        self.assertEqual(row["task_id"], "")

    def test_null_measurements_cannot_complete_a_sheet(self):
        sheet = self.sheet()
        for cell in sheet["cells"].values():
            cell["filled"] = True
            for obs in cell["observations"]:
                obs.update({field: None for field in tally.MEASURED_REQUIRED})
                obs["accounting_intact"] = None
        summary = tally.tally_summary(sheet)
        self.assertFalse(summary["integrity_ok"])
        self.assertEqual(summary["observations_recorded"], 0)

    def test_corrupt_cost_and_usage_do_not_consume_slots(self):
        for change in ({"cost_usd": 999}, {"cost_usd": float("nan")},
                       {"input_tokens": 1000.9}, {"output_tokens": True},
                       {"ts": None}, {"profile_id": None}):
            with self.subTest(change=change):
                sheet = self.sheet(); before = copy.deepcopy(sheet)
                findings = tally.import_from_ledger(sheet, [entry(**change)], self.assignments())
                self.assertTrue(findings)
                self.assertEqual(sheet, before)

    def test_partial_and_complete_fill_require_valid_observations(self):
        sheet = self.sheet()
        entries = [entry(ts=100), entry(ts=101), entry("live-2", 102), entry("live-2", 103)]
        self.assertEqual(tally.import_from_ledger(sheet, entries[:2], self.assignments()), [])
        cell = sheet["cells"]["B|T-01"]
        self.assertFalse(cell["filled"])
        self.assertEqual(tally.import_from_ledger(sheet, entries, self.assignments()), [])
        self.assertTrue(cell["filled"])
        summary = tally.tally_summary(sheet)
        self.assertTrue(summary["integrity_ok"])
        self.assertEqual(summary["observations_recorded"], 4)
        self.assertEqual(cell["observations"][1]["inter_observation_interval_s"], 1)
        self.assertEqual(cell["observations"][1]["latency_s"], tally.UNKNOWN_LATENCY)

    def test_reimport_is_idempotent_even_with_empty_slots(self):
        sheet = self.sheet(); entries = [entry(), entry(ts=101)]
        self.assertEqual(tally.import_from_ledger(sheet, entries, self.assignments()), [])
        before = copy.deepcopy(sheet)
        self.assertEqual(tally.import_from_ledger(sheet, entries, self.assignments()), [])
        self.assertEqual(sheet, before)

    def frozen_rows(self):
        plan = tally.frozen_evaluation_plan()
        rows = []
        for trial in plan["trials"]:
            profile = "cloud-S" if trial["arm"] == "A" else "cloud-C"
            row = entry(trial["task_id"], 100 + trial["schedule_index"], profile_id=profile,
                        cost_usd=report.recompute_cost(PRICES, profile, 1000, 100))
            rows.append(row)
        return plan, rows

    def test_frozen_plan_counts_fixture_repeats_with_unique_execution_ids(self):
        plan, rows = self.frozen_rows()
        sheet = self.sheet()
        self.assertEqual(tally.import_from_ledger(sheet, rows[:37], plan["assignments"]), [])
        self.assertEqual(tally.import_from_ledger(sheet, rows, plan["assignments"]), [])
        summary = tally.tally_summary(sheet)
        self.assertEqual(summary["per_arm"], {arm: 20 for arm in "ABCD"})
        self.assertEqual(summary["cells_filled"], 20)
        self.assertTrue(summary["evaluation_plan_bound"])
        self.assertEqual(summary["live_model_qualification"], "pending")
        self.assertTrue(summary["integrity_ok"], summary["problems"])
        before = copy.deepcopy(sheet)
        self.assertEqual(tally.import_from_ledger(sheet, rows, plan["assignments"]), [])
        self.assertEqual(sheet, before)

    def test_frozen_plan_rejects_assignment_split_and_execution_order_drift(self):
        plan, rows = self.frozen_rows()
        mapping = copy.deepcopy(plan["assignments"])
        mapping[rows[0]["task_id"]]["split"] = "invented"
        findings = tally.import_from_ledger(self.sheet(), rows, mapping)
        self.assertEqual(findings[0]["kind"], "invalid-plan")
        sheet = self.sheet()
        findings = tally.import_from_ledger(sheet, [rows[1], rows[0]], plan["assignments"])
        self.assertEqual(findings[0]["kind"], "schedule-drift")
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 0)

    def test_frozen_plan_malformed_metadata_produces_findings_without_crash(self):
        plan, rows = self.frozen_rows()
        sheet = self.sheet()
        sheet["cells"]["A|T-01"]["observations"] = None
        before = copy.deepcopy(sheet)
        findings = tally.import_from_ledger(sheet, rows, plan["assignments"])
        self.assertEqual(findings[0]["kind"], "invalid-sheet")
        self.assertEqual(sheet, before)
        sheet = self.sheet()
        self.assertEqual(tally.import_from_ledger(sheet, rows[:1], plan["assignments"]), [])
        obs = next(obs for cell in sheet["cells"].values() for obs in cell["observations"] if obs["task_id"])
        obs["fixture_id"] = []
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_frozen_assignment_map_rejects_coerced_numeric_metadata(self):
        plan, rows = self.frozen_rows()
        for field, value in (("schedule_index", True), ("schedule_index", 1.0),
                             ("repeat", float(plan["assignments"][rows[0]["task_id"]]["repeat"]))):
            with self.subTest(field=field, value=value):
                mapping = copy.deepcopy(plan["assignments"])
                mapping[rows[0]["task_id"]][field] = value
                sheet = self.sheet(); before = copy.deepcopy(sheet)
                findings = tally.import_from_ledger(sheet, rows[:1], mapping)
                self.assertEqual(findings[0]["kind"], "invalid-plan")
                self.assertEqual(sheet, before)

    def test_frozen_observations_reject_coerced_numeric_metadata(self):
        plan, rows = self.frozen_rows()
        for field, value in (("schedule_index", True), ("schedule_index", 1.0),
                             ("assignment_slot", True), ("assignment_slot", 1.0)):
            with self.subTest(field=field, value=value):
                sheet = self.sheet()
                self.assertEqual(tally.import_from_ledger(sheet, rows[:1], plan["assignments"]), [])
                self.assertTrue(tally.tally_summary(sheet)["integrity_ok"])
                obs = next(obs for cell in sheet["cells"].values()
                           for obs in cell["observations"] if obs["task_id"])
                obs[field] = value
                self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_sheet_repeats_metadata_requires_an_integer(self):
        sheet = self.sheet()
        sheet["repeats_per_task"] = float(sheet["repeats_per_task"])
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_frozen_plan_does_not_count_a_repair_as_another_repeat(self):
        plan, rows = self.frozen_rows()
        sheet = self.sheet()
        findings = tally.import_from_ledger(sheet, [rows[0], dict(rows[0], ts=200)], plan["assignments"])
        self.assertEqual(findings[0]["kind"], "duplicate-trial-work")
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 1)

    def test_verification_and_terminal_refusals_do_not_fill_trials(self):
        sheet = self.sheet()
        rows = [entry(), entry(ts=101, purpose="verification"),
                entry(ts=102, decision="blocked-verified", input_tokens=0, output_tokens=0, cost_usd=0)]
        self.assertEqual(tally.import_from_ledger(sheet, rows, self.assignments()), [])
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 1)

    def test_reconciliation_preserves_execution_time_and_real_duration(self):
        sheet = self.sheet()
        pending = entry(ts=100, decision="dispatch-reserved", input_tokens=None, output_tokens=None,
                        cost_usd=None, reservation_id="r", reserved_cost_usd=.1)
        failed = entry(ts=105, decision="dispatch-error", input_tokens=None, output_tokens=None,
                       cost_usd=None, reservation_id="r", reserved_cost_usd=.1,
                       transport_started_at=100, transport_finished_at=105)
        receipt = entry(ts=3700, decision="dispatch-reconciled", reservation_id="r")
        self.assertEqual(tally.import_from_ledger(sheet, [pending, failed, receipt], self.assignments()), [])
        obs = sheet["cells"]["B|T-01"]["observations"][0]
        self.assertEqual(obs["ts"], 105)
        self.assertEqual(obs["source_event_ts"], 3700)
        self.assertEqual(obs["latency_s"], 5)
        self.assertTrue(tally.tally_summary(sheet)["integrity_ok"])

    def test_changed_source_or_assignment_is_reported_and_preserved(self):
        for changed, assignments in ([entry(ts=101)], self.assignments()), ([entry()], {"live-1": {"arm": "C", "cell": "T-01"}}):
            sheet = self.sheet(); tally.import_from_ledger(sheet, [entry()], self.assignments())
            before = copy.deepcopy(sheet)
            findings = tally.import_from_ledger(sheet, changed, assignments)
            self.assertEqual([f["kind"] for f in findings], ["changed-evidence"])
            self.assertEqual(sheet, before)

    def test_repeats_cannot_exceed_plan(self):
        sheet = self.sheet()
        findings = tally.import_from_ledger(sheet, [entry(ts=i) for i in (100, 101, 102)], self.assignments())
        self.assertEqual([f["kind"] for f in findings], ["over-repeat-limit"])
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 2)

    def test_unknown_usage_is_not_a_measured_trial(self):
        sheet = self.sheet()
        findings = tally.import_from_ledger(sheet, [entry(input_tokens=None, cost_usd=None)], self.assignments())
        self.assertEqual([f["kind"] for f in findings], ["unknown-usage"])
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 0)

    def test_accounting_true_does_not_bypass_rate_check(self):
        sheet = self.sheet(); tally.import_from_ledger(sheet, [entry()], self.assignments())
        sheet["cells"]["B|T-01"]["observations"][0]["cost_usd"] = 999
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_duplicate_source_evidence_cannot_complete_sheet(self):
        sheet = self.sheet(); tally.import_from_ledger(sheet, [entry()], self.assignments())
        obs = copy.deepcopy(sheet["cells"]["B|T-01"]["observations"][0])
        for cell in sheet["cells"].values():
            cell["filled"] = True
            cell["observations"] = [copy.deepcopy(obs) for _ in cell["observations"]]
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_interleaved_task_repeats_are_labeled_correctly(self):
        sheet = self.sheet(); entries = [entry("live-1",100),entry("live-2",101),entry("live-1",102),entry("live-2",103)]
        self.assertEqual(tally.import_from_ledger(sheet, entries, self.assignments()), [])
        obs = sheet["cells"]["B|T-01"]["observations"]
        self.assertEqual([(o["task_id"],o["repeat"],o["assignment_slot"]) for o in obs],
                         [("live-1",1,1),("live-2",1,2),("live-1",2,1),("live-2",2,2)])
        self.assertTrue(tally.tally_summary(sheet)["integrity_ok"])

    def test_fixed_arm_requires_its_planned_profile(self):
        sheet = self.sheet(); findings = tally.import_from_ledger(sheet, [entry()], {"live-1":{"arm":"A","cell":"T-01"}})
        self.assertEqual([f["kind"] for f in findings], ["wrong-arm-profile"])
        self.assertEqual(tally.tally_summary(sheet)["observations_recorded"], 0)

    def test_changed_measured_fields_require_new_source_evidence(self):
        sheet = self.sheet(); tally.import_from_ledger(sheet,[entry()],self.assignments())
        obs = sheet["cells"]["B|T-01"]["observations"][0]
        obs["input_tokens"] = 2000
        obs["cost_usd"] = report.recompute_cost(PRICES,"cloud-C",2000,100)
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_malformed_top_level_has_a_diagnostic_summary(self):
        for sheet in (None, [], {}, {"cells":[]}):
            with self.subTest(sheet=sheet):
                self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_missing_source_evidence_is_disclosed_and_preserved(self):
        sheet=self.sheet(); entries=[entry(),entry(ts=101)]
        tally.import_from_ledger(sheet,entries,self.assignments()); before=copy.deepcopy(sheet)
        findings=tally.import_from_ledger(sheet,entries[:1],self.assignments())
        self.assertEqual([f["kind"] for f in findings],["missing-source-evidence"])
        self.assertEqual(sheet,before)

    def test_sampling_metadata_cannot_weaken_ratified_plan(self):
        for mutate in (lambda s:s.update(observations_per_arm_target=1),
                       lambda s:s['cells']['B|T-01'].update(planned_profile='cloud-S'),
                       lambda s:s['cells']['B|T-01'].pop('task_id')):
            sheet=self.sheet(); mutate(sheet)
            self.assertFalse(tally.tally_summary(sheet)['integrity_ok'])

    def test_insufficient_legacy_capacity_is_not_validated(self):
        sheet = self.sheet()
        for cell in sheet["cells"].values():
            cell["observations"] = cell["observations"][:2]
        self.assertFalse(tally.tally_summary(sheet)["integrity_ok"])

    def test_cli_import_findings_fail_in_full_and_gate_modes(self):
        for mode in ("full", "gate"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root = Path(folder); sheet = root / "sheet.json"; ledger = root / "ledger.jsonl"; mapping = root / "map.json"
                sheet.write_text(json.dumps(self.sheet()), encoding="utf-8")
                ledger.write_text(json.dumps(entry(cost_usd=999)) + "\n", encoding="utf-8")
                mapping.write_text(json.dumps(self.assignments()), encoding="utf-8")
                self.assertEqual(tally.main(["--sheet", str(sheet), "--import", str(ledger), "--assignments", str(mapping), "--mode", mode]), 1)

    def _main_on_ascii_console(self, argv):
        buf = io.BytesIO()
        console = io.TextIOWrapper(buf, encoding="ascii", errors="strict", newline="\n")
        with contextlib.redirect_stdout(console):
            rc = tally.main(argv)
            console.flush()
        return rc, buf.getvalue()

    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0; the gate runs this tool there as
    # live_fill_sheet_integrity): the gate-mode PASS line's em dash and the tally's middle dot raised
    # UnicodeEncodeError out of print(), so a missing sheet failed the gate and a tally never returned its code
    def test_a_sheet_that_is_there_but_is_no_file_fails_the_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            sheet = Path(folder) / "sheet.json"
            sheet.mkdir()
            rc, out = self._main_on_ascii_console(["--sheet", str(sheet), "--mode", "gate"])
            self.assertEqual((rc, b"PASS" in out), (2, False), out)
    def test_cli_prints_on_an_ascii_console(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rc, out = self._main_on_ascii_console(["--sheet", str(root / "absent.json"), "--mode", "gate"])
            self.assertEqual(rc, 0, out)
            self.assertEqual(out, b"live_fill_tally(gate): no sheet present \\u2014 no live session state to audit; PASS\n")
            sheet = root / "sheet.json"
            sheet.write_text(json.dumps(self.sheet()), encoding="utf-8")
            rc, out = self._main_on_ascii_console(["--sheet", str(sheet)])
            self.assertEqual(rc, 0, out)
            self.assertIn(b"\ncells filled: 0/20 \\xb7 observations recorded: 0/80\n", out)

    # GPT review of #203, same sink class: the sheet was written with ensure_ascii=False to strict UTF-8. A task id the
    # dispatcher took from an ASCII locale's argv is a surrogate escape, stored in the ledger as the JSON escape \\udcXX;
    # --import carried it into the sheet, and write_text raised after it had truncated the sheet to nothing. The str
    # holds the escape directly (here \\udce9, a Latin-1 e-acute's byte), so this fails in any locale.
    def test_cli_import_keeps_the_sheet_for_a_surrogate_escaped_task_id(self):
        task = "t\udce9che-1"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); sheet = root / "sheet.json"; ledger = root / "ledger.jsonl"; mapping = root / "map.json"
            sheet.write_text(json.dumps(self.sheet(), ensure_ascii=False), encoding="utf-8")
            ledger.write_text(json.dumps(entry(task)) + "\n", encoding="utf-8")
            mapping.write_text(json.dumps({task: {"arm": "B", "cell": "T-01"}}), encoding="utf-8")
            argv = ["--sheet", str(sheet), "--import", str(ledger), "--assignments", str(mapping)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tally.main(argv), 0)
            raw = sheet.read_bytes()
            written = json.loads(raw.decode("utf-8"))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tally.main(argv), 0)          # a re-import finds the identical evidence
            self.assertEqual(sheet.read_bytes(), raw)
        recorded = [o for o in written["cells"]["B|T-01"]["observations"] if not tally.empty_observation(o)]
        self.assertEqual([o["task_id"] for o in recorded], [task])
        self.assertIn(b'"task_id": "t\\udce9che-1"', raw)      # the JSON escape: it reloads to the same str
        self.assertIn("\u00a7".encode("utf-8"), raw)              # real Unicode stays UTF-8

    # GPT review of #203, round 2: --import rewrote the sheet in place, so a write that failed part-way (a full disk)
    # left a truncated, half-written sheet where the evidence had been. The write now goes beside the sheet and
    # replaces it only once complete; the sheet keeps its permission bits.
    def test_cli_import_failing_mid_write_leaves_the_sheet_as_it_was(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); sheet = root / "sheet.json"; ledger = root / "ledger.jsonl"; mapping = root / "map.json"
            sheet.write_text(json.dumps(self.sheet()), encoding="utf-8")
            mapping.write_text(json.dumps(self.assignments()), encoding="utf-8")
            argv = ["--sheet", str(sheet), "--import", str(ledger), "--assignments", str(mapping)]
            ledger.write_text(json.dumps(entry()) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tally.main(argv), 0)
            if os.name == "posix":
                os.chmod(sheet, 0o640)
            before, listing = sheet.read_bytes(), sorted(p.name for p in root.iterdir())
            ledger.write_text(json.dumps(entry()) + "\n" + json.dumps(entry(ts=101)) + "\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), disk_full_on_write():
                with self.assertRaises(OSError):
                    tally.main(argv)
            self.assertEqual(sheet.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in root.iterdir()), listing)      # no temporary file left behind
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tally.main(argv), 0)                               # a write that completes replaces it
            after = json.loads(sheet.read_text(encoding="utf-8"))
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(sheet).st_mode), 0o640)
        self.assertEqual(tally.tally_summary(after)["observations_recorded"], 2)

    def _import_twice(self, sheet_arg: Path, root: Path):
        """One import (a line) into the sheet named by sheet_arg, then a second (a further line)."""
        ledger, mapping = root / "ledger.jsonl", root / "map.json"
        mapping.write_text(json.dumps(self.assignments()), encoding="utf-8")
        argv = ["--sheet", str(sheet_arg), "--import", str(ledger), "--assignments", str(mapping)]
        for lines in ([entry()], [entry(), entry(ts=101)]):
            ledger.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tally.main(argv), 0)

    # GPT review of #203, round 3: replace_atomically read a symlinked sheet through the link but renamed the new
    # sheet over the link itself, so the link became a separate file and every reader of the real sheet kept the old
    # evidence while the import reported success. The replace now goes to the file the link resolves to, as the
    # in-place write it replaced did, and the link is left as it was.
    @NEEDS_SYMLINKS
    def test_cli_import_through_a_symlinked_sheet_updates_the_real_sheet(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "real").mkdir()
            target, alias = root / "real" / "sheet.json", root / "alias.json"
            target.write_text(json.dumps(self.sheet()), encoding="utf-8")
            alias.symlink_to(target)
            link = os.readlink(alias)       # as the OS spells it (on Windows it may carry a \\?\ prefix)
            self._import_twice(alias, root)
            self.assertTrue(alias.is_symlink(), "the alias must still be a link")
            self.assertEqual(os.readlink(alias), link)
            self.assertTrue(os.path.samefile(alias, target))
            self.assertEqual(alias.read_bytes(), target.read_bytes())
            recorded = tally.tally_summary(json.loads(target.read_text(encoding="utf-8")))["observations_recorded"]
            self.assertEqual(sorted(p.name for p in (root / "real").iterdir()), ["sheet.json"])  # no temporary file
        self.assertEqual(recorded, 2)

    # A hard-linked sheet has no one real file: a replace would give one name the new sheet and leave the other with
    # the old one, which an in-place write never did. It is refused before anything is written.
    def test_cli_import_refuses_a_hard_linked_sheet_and_leaves_both_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sheet, other = root / "sheet.json", root / "other-name.json"
            sheet.write_text(json.dumps(self.sheet()), encoding="utf-8")
            os.link(sheet, other)
            before = sheet.read_bytes()
            ledger, mapping = root / "ledger.jsonl", root / "map.json"
            ledger.write_text(json.dumps(entry()) + "\n", encoding="utf-8")
            mapping.write_text(json.dumps(self.assignments()), encoding="utf-8")
            listing = sorted(p.name for p in root.iterdir())
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(OSError, "2 hard links"):
                tally.main(["--sheet", str(sheet), "--import", str(ledger), "--assignments", str(mapping)])
            self.assertEqual((sheet.read_bytes(), other.read_bytes()), (before, before))
            self.assertEqual(sorted(p.name for p in root.iterdir()), listing)

    # GPT review of #203, round 4 (F2): csv_rows reads these keys of every observation, empty or recorded, and the
    # tally took some observations without them, so pilot_close raised KeyError rendering the CSV of a sheet the tally
    # had accepted. The tally now refuses an observation that lacks one. Observations holding only these keys render,
    # so the list covers every key csv_rows reads of an observation.
    def test_the_tally_requires_every_field_the_csv_renders(self):
        sheet = self.sheet()
        self.assertEqual(tally.import_from_ledger(sheet, [entry()], self.assignments()), [])
        self.assertTrue(tally.tally_summary(sheet)["integrity_ok"])
        stripped = copy.deepcopy(sheet)
        for cell in stripped["cells"].values():
            cell["observations"] = [{k: o[k] for k in gen.OBS_RENDERED_FIELDS} for o in cell["observations"]]
        self.assertEqual(len(gen.csv_rows(stripped)), 80)
        for field in gen.OBS_RENDERED_FIELDS:
            for kind, cell_id in (("empty", "A|T-01"), ("recorded", "B|T-01")):
                with self.subTest(field=field, observation=kind):
                    broken = copy.deepcopy(sheet)
                    del broken["cells"][cell_id]["observations"][0][field]
                    self.assertIn(f"{cell_id}: observation lacks {field}, which its CSV row needs",
                                  tally.check_integrity(broken, PRICES))

    # The generator wrote its empty skeleton over whatever was there, so running it again lost a recorded sheet.
    def test_the_generator_never_replaces_a_sheet_that_is_not_empty(self):
        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return gen.main(["--out-dir", str(d), *args]), err.getvalue()
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            both = (d / "live_fill_sheet.json", d / "live_fill_sheet.csv")
            self.assertEqual(run()[0], 0)
            empty = [p.read_bytes() for p in both]
            self.assertEqual(run()[0], 0, "over the empty skeleton it still runs")
            for filled in both:
                with self.subTest(filled=filled.name):
                    recorded = filled.read_bytes().replace(b"not_measured", b"1.5", 1)
                    filled.write_bytes(recorded)
                    other = both[1 - both.index(filled)]
                    other.unlink()
                    code, err = run()
                    self.assertEqual(code, 1)
                    self.assertIn(filled.name, err)
                    self.assertEqual(filled.read_bytes(), recorded)
                    self.assertFalse(other.exists(), "neither file is written")
                    self.assertEqual(run("--force")[0], 0)
                    self.assertEqual([p.read_bytes() for p in both], empty)

    # The files were looked at, then written: an import between the two lost what it had recorded.
    def test_an_import_while_the_generator_runs_loses_nothing(self):
        real_read = Path.read_bytes
        for there, csv_there in ((True, True), (False, True), (False, False)):  # which empty skeletons are there
            with self.subTest(there=there, csv_there=csv_there), tempfile.TemporaryDirectory() as td:
                sheet = Path(td, "live_fill_sheet.json")
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(gen.main(["--out-dir", td]), 0)
                    recorded = sheet.read_bytes().replace(b"not_measured", b"1.5", 1)
                    if not there:
                        sheet.unlink()
                    if not csv_there:
                        Path(td, "live_fill_sheet.csv").unlink()

                    def fill():
                        Path(td, "new").write_bytes(recorded)
                        os.replace(Path(td, "new"), sheet)

                    def read(path):  # the last look, before anything is written
                        data = real_read(path)
                        if there and path.name.endswith(".csv"):
                            fill()
                        return data

                    lexists = os.path.lexists

                    def look(path):
                        found = lexists(path)
                        if not there and str(path).endswith(".csv"):
                            fill()
                        return found
                    with mock.patch.object(Path, "read_bytes", read), mock.patch.object(gen.os.path, "lexists", look):
                        code = gen.main(["--out-dir", td])
                self.assertEqual(sheet.read_bytes(), recorded)
                self.assertEqual(code, 1, out.getvalue())
                self.assertIn("nothing written", out.getvalue())

    # A second run found the first one's half-written file and refused it as one that may hold observations.
    def test_a_half_written_skeleton_is_waited_for_and_a_failed_one_named(self):
        with tempfile.TemporaryDirectory() as td:
            sheet, out = Path(td, "live_fill_sheet.json"), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(gen.main(["--out-dir", td]), 0)
                whole = sheet.read_bytes()
                sheet.write_bytes(whole[:100])
                with mock.patch.object(gen.time, "sleep", lambda _s: sheet.write_bytes(whole)):
                    self.assertEqual(gen.main(["--out-dir", td]), 0, out.getvalue())
                sheet.write_bytes(whole[:100])
                with mock.patch.object(gen.time, "sleep"):
                    self.assertEqual(gen.main(["--out-dir", td]), 1)
                self.assertEqual(sheet.read_bytes(), whole[:100])
                recorded, real = whole.replace(b"not_measured", b"1.5", 1), open

                class Full:  # the disk fills part-way
                    def __init__(self, f):
                        self.f = f

                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        self.f.close()
                        if replaced:  # another process puts its own file there, as an import does
                            Path(td, "new").write_bytes(recorded)
                            os.replace(Path(td, "new"), sheet)

                    def write(self, data):
                        self.f.write(data[:100])
                        raise OSError(errno.ENOSPC, "No space left on device (injected)")
                # The failed file was deleted by its path, whatever was there by then.
                for replaced in (False, True):
                    sheet.unlink()
                    with mock.patch.object(gen, "open", lambda path, mode: Full(real(path, mode)), create=True):
                        self.assertEqual(gen.main(["--out-dir", td]), 1)
                    self.assertEqual(sheet.read_bytes(), recorded if replaced else whole[:100])
                    said = out.getvalue().splitlines()[-1]
                    self.assertIn(ascii(str(sheet)), said)
                    self.assertIn("unfinished skeleton", said)

    # The policy lives in four call sites through three copies (each secret check stays self-contained): they must
    # stay one implementation.
    def test_the_atomic_replace_copies_are_one_implementation(self):
        import inspect
        import check_app_db_secrets
        import check_credential_hygiene
        own = inspect.getsource(tally.replace_atomically)
        for module in (check_app_db_secrets, check_credential_hygiene):
            with self.subTest(module=module.__name__):
                copy_ = inspect.getsource(module._replace_atomically).replace("def _replace_atomically(",
                                                                              "def replace_atomically(", 1)
                self.assertEqual(copy_, own)

    def test_an_import_whose_input_cannot_be_read_ends_with_one_line(self):
        with tempfile.TemporaryDirectory() as td, mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(gen.main(["--out-dir", td]), 0)
            sheet, ledger, cut = Path(td) / "live_fill_sheet.json", Path(td) / "l.jsonl", Path(td) / "cut.json"
            ledger.write_text("", encoding="utf-8")
            cut.write_text('{"L-001": ', encoding="utf-8")
            before = sheet.read_bytes()
            for what, at, given in (("ledger", Path(td) / "none.jsonl", {"--import": Path(td) / "none.jsonl"}),
                                    ("assignments map", cut, {}), ("sheet", cut, {"--sheet": cut})):
                args = {"--sheet": sheet, "--import": ledger, "--assignments": cut, **given}
                with self.subTest(what), mock.patch("sys.stderr", io.StringIO()) as said:
                    self.assertEqual(tally.main([str(x) for pair in args.items() for x in pair]), 2)
                    self.assertIn(f"{what} {at} cannot be read", said.getvalue())
            self.assertEqual(sheet.read_bytes(), before)
            sheet.write_text("{}", encoding="utf-8")    # an invalid sheet is said first, with its own exit code
            for given in ({}, {"--import": Path(td) / "none.jsonl"}):
                args = {"--sheet": sheet, "--import": ledger, "--assignments": cut, **given}
                with self.subTest("invalid", **{k[2:]: v for k, v in given.items()}), mock.patch("sys.stderr", io.StringIO()) as said:
                    self.assertEqual(tally.main([str(x) for pair in args.items() for x in pair]), 1)
                    self.assertIn("existing sheet is invalid", said.getvalue())

    def test_a_forced_write_that_fails_says_so(self):
        with tempfile.TemporaryDirectory() as td, mock.patch("sys.stderr", io.StringIO()) as said:
            (Path(td) / "live_fill_sheet.csv").mkdir()
            self.assertEqual(gen.main(["--force", "--out-dir", td]), 1)
            self.assertIn("live_fill_sheet: FAILED", said.getvalue())
            self.assertIn("run it again with --force", said.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
