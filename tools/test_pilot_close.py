#!/usr/bin/env python3
"""Tests for tools/pilot_close.py — synthetic ledgers, no network."""
from __future__ import annotations

import contextlib
import copy
import errno
import importlib.util
import json
import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pc", TOOLS / "pilot_close.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)

spec2 = importlib.util.spec_from_file_location("pr", TOOLS / "pilot_report.py")
pr = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(pr)

PRICES = json.loads((TOOLS / "prices-2.json").read_text(encoding="utf-8"))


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


def csv_of(sheet_doc: dict) -> bytes:
    """The CSV a committed sheet derives, as pilot_close writes it."""
    import csv
    import gen_live_fill_sheet as gf
    out = io.StringIO(newline="")
    w = csv.DictWriter(out, fieldnames=gf.CSV_FIELDS)
    w.writeheader()
    w.writerows(gf.csv_rows(sheet_doc))
    return out.getvalue().encode("utf-8")


def e(tid, pid, dec, in_t, out_t, cost):
    return {"ts": 0.0, "task_id": tid, "attempt_no": 1, "profile_id": pid,
            "input_tokens": in_t, "output_tokens": out_t, "cost_usd": cost,
            "decision": dec, "reason": "test"}


def entries_completed_one_task():
    # cloud-C 10k in / 1k out = $0.0015 per dispatch
    return [e("L-001", "cloud-C", "dispatched", 10_000, 1_000, 0.0015),
            e("L-001", "cloud-C", "dispatched", 10_000, 1_000, 0.0015)]


class PilotCloseSheetMode(unittest.TestCase):
    """Session-close --with-sheet: regenerate, tally, embed; idempotent."""

    def test_with_sheet_embeds_fill_status_and_is_idempotent(self):
        sheet = Path(self.td.name) / "sheet.json"
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = pr.load_jsonl(Path(self.td.name) / "led.jsonl")
        s1 = pc.build_sheet_section(entries, assign, sheet)
        self.assertEqual(s1["sheet_action"], "generated-skeleton")
        self.assertEqual(s1["ledger_lines_placed"], 2)
        self.assertEqual(s1["per_cell"]["B|T-01"]["recorded"], 2)
        self.assertTrue(s1["integrity_ok"])
        s2 = pc.build_sheet_section(entries, assign, sheet)
        self.assertEqual(s2["sheet_action"], "loaded-existing")
        self.assertEqual(s2["ledger_lines_placed"], 0)
        self.assertEqual(s2["observations_recorded"], s1["observations_recorded"])

    def test_with_sheet_discloses_unplaced_lines(self):
        entries = pr.load_jsonl(Path(self.td.name) / "led.jsonl") + [
            e("L-404", "cloud-C", "dispatched", 10_000, 1_000, 0.0015)]
        s = pc.build_sheet_section(entries, {}, Path(self.td.name) / "sheet2.json")
        self.assertEqual(len(s["ledger_lines_unplaced"]), 3)
        self.assertTrue(all(m["kind"] == "unassigned" for m in s["ledger_lines_unplaced"]))
        md = pc.embed_sheet_markdown(s)
        self.assertIn("Unplaced ledger lines", md)

    def test_existing_sheet_imports_appended_evidence(self):
        sheet = Path(self.td.name)/"append.json"
        assign = {"L-001":{"arm":"B","cell":"T-01"}}
        entries = entries_completed_one_task()
        first = pc.build_sheet_section(entries[:1],assign,sheet)
        second = pc.build_sheet_section(entries,assign,sheet)
        self.assertEqual(first["observations_recorded"],1)
        self.assertEqual(second["observations_recorded"],2)
        self.assertEqual(second["ledger_lines_placed"],1)
        self.assertEqual(second["ledger_lines_unplaced"],[])

    def test_markdown_renders_string_integrity_findings(self):
        sheet = Path(self.td.name)/"bad.json"
        sheet.write_text("{}",encoding="utf-8")
        summary = pc.build_sheet_section(entries_completed_one_task(),{},sheet)
        self.assertFalse(summary["integrity_ok"])
        self.assertIn("integrity violations",pc.embed_sheet_markdown(summary))

    def test_unplaced_findings_fail_session_close(self):
        root=Path(self.td.name); mapping=root/"map.json"
        mapping.write_text("{}",encoding="utf-8")
        rc=pc.main(["--ledger",str(root/"led.jsonl"),"--with-sheet","--sheet",str(root/"unplaced.json"),"--assignments",str(mapping)])
        self.assertEqual(rc,1)

    # GPT review of #203, same sink class as live_fill_tally: the sheet and its CSV were written to strict UTF-8. A task
    # id the dispatcher took from an ASCII locale's argv is a surrogate escape (\\udcXX in the ledger), the import
    # carried it into the sheet, and write_text raised after it had truncated the sheet. The str holds the escape
    # directly, so this fails in any locale.
    def test_with_sheet_keeps_a_surrogate_escaped_task_id(self):
        task = "t\udce9che-1"
        sheet = Path(self.td.name) / "surrogate.json"
        entries = [e(task, "cloud-C", "dispatched", 10_000, 1_000, 0.0015)]
        summary = pc.build_sheet_section(entries, {task: {"arm": "B", "cell": "T-01"}}, sheet)
        self.assertEqual(summary["ledger_lines_placed"], 1, summary)
        raw = sheet.read_bytes()
        cells = json.loads(raw.decode("utf-8"))["cells"]
        self.assertEqual([o["task_id"] for o in cells["B|T-01"]["observations"] if o.get("task_id")], [task])
        self.assertIn(b'"task_id": "t\\udce9che-1"', raw)
        self.assertIn("\u00a7".encode("utf-8"), raw)
        self.assertIn("t\\udce9che-1", sheet.with_suffix(".csv").read_bytes().decode("utf-8"))

    # The --markdown report on stdout: on an ASCII console (LC_ALL=C with PYTHONUTF8=0) its section sign and em dash
    # raised UnicodeEncodeError, and on a strict UTF-8 console so did a surrogate-escaped task id in the table
    def test_markdown_with_sheet_prints_on_ascii_and_utf8_consoles(self):
        task = "t\udce9che-1"
        root = Path(self.td.name)
        ledger, mapping = root / "surrogate.jsonl", root / "map.json"
        ledger.write_text(json.dumps(e(task, "cloud-C", "dispatched", 10_000, 1_000, 0.0015)) + "\n", encoding="utf-8")
        mapping.write_text(json.dumps({task: {"arm": "B", "cell": "T-01"}}), encoding="utf-8")
        for encoding in ("ascii", "utf-8"):
            with self.subTest(console=encoding):
                buf = io.BytesIO()
                console = io.TextIOWrapper(buf, encoding=encoding, errors="strict", newline="\n")
                with redirect_stdout(console), redirect_stderr(io.StringIO()):
                    rc = pc.main(["--ledger", str(ledger), "--markdown", "--with-sheet", "--sheet",
                                  str(root / f"md-{encoding}.json"), "--assignments", str(mapping)])
                    console.flush()
                out = buf.getvalue()
                self.assertEqual(rc, 0, out)
                self.assertIn(b"| t\\udce9che-1 | 1 |", out)
                heading = "**Live-fill sheet (\u00a78)** \u2014 0/20 cells filled, 1/80 observations recorded"
                self.assertIn(heading.encode(encoding, "backslashreplace"), out)

    # GPT review of #203, round 2: the sheet and its CSV were rewritten in place, so a write that failed part-way (a
    # full disk) left a truncated, half-written file where the evidence had been. Each now goes beside its file and
    # replaces it only once complete. A new file gets the default mode, as open() gives it.
    def test_with_sheet_failing_mid_write_leaves_sheet_and_csv_as_they_were(self):
        root = Path(self.td.name)
        sheet, csv_file = root / "atomic.json", root / "atomic.csv"
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        pc.build_sheet_section(entries[:1], assign, sheet)
        if os.name == "posix":
            umask = os.umask(0)
            os.umask(umask)
            for made in (sheet, csv_file):
                self.assertEqual(stat.S_IMODE(os.stat(made).st_mode), 0o666 & ~umask, made)
        old_sheet, old_csv = sheet.read_bytes(), csv_file.read_bytes()
        listing = sorted(p.name for p in root.iterdir())
        with self.subTest(failing="the sheet's write"):
            with disk_full_on_write(1), self.assertRaises(OSError):
                pc.build_sheet_section(entries, assign, sheet)
            self.assertEqual((sheet.read_bytes(), csv_file.read_bytes()), (old_sheet, old_csv))
            self.assertEqual(sorted(p.name for p in root.iterdir()), listing)
        with self.subTest(failing="the CSV's write"):
            with disk_full_on_write(2), self.assertRaises(OSError):
                pc.build_sheet_section(entries, assign, sheet)
            self.assertEqual(csv_file.read_bytes(), old_csv)
            self.assertEqual(sorted(p.name for p in root.iterdir()), listing)
            replaced = json.loads(sheet.read_text(encoding="utf-8"))      # the sheet's own write completed: whole
            self.assertEqual(len([o for o in replaced["cells"]["B|T-01"]["observations"] if o.get("task_id")]), 2)
        # GPT review of #203, round 3: a retry on the same ledger fills nothing new (every line is in the committed
        # sheet), and the CSV was written only with new lines, so the stale CSV stayed. It is now rebuilt from the
        # committed sheet whenever it is missing or differs from it.
        with self.subTest(retry="the same ledger, after the CSV's write failed"):
            summary = pc.build_sheet_section(entries, assign, sheet)
            self.assertEqual(summary["ledger_lines_placed"], 0)
            self.assertEqual(csv_file.read_bytes(), csv_of(json.loads(sheet.read_text(encoding="utf-8"))))
        with self.subTest(retry="the same ledger, with the CSV gone"):
            csv_file.unlink()
            pc.build_sheet_section(entries, assign, sheet)
            self.assertEqual(csv_file.read_bytes(), csv_of(json.loads(sheet.read_text(encoding="utf-8"))))
            self.assertEqual(sorted(p.name for p in root.iterdir()), listing)

    # GPT review of #203, round 3: a symlinked sheet was read through the link but replaced at the link itself, so the
    # real sheet kept the old evidence while the close reported success. The replace now goes to the file the link
    # resolves to, as the in-place write it replaced did.
    @NEEDS_SYMLINKS
    def test_with_sheet_through_a_symlinked_sheet_updates_the_real_sheet(self):
        root = Path(self.td.name)
        (root / "real").mkdir()
        target, alias = root / "real" / "sheet.json", root / "alias.json"
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        pc.build_sheet_section(entries[:1], assign, target)
        alias.symlink_to(target)
        summary = pc.build_sheet_section(entries, assign, alias)
        self.assertEqual(summary["ledger_lines_placed"], 1)
        self.assertTrue(alias.is_symlink(), "the alias must still be a link")
        self.assertEqual(alias.read_bytes(), target.read_bytes())
        committed = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len([o for o in committed["cells"]["B|T-01"]["observations"] if o.get("task_id")]), 2)
        self.assertEqual(sorted(p.name for p in (root / "real").iterdir()), ["sheet.csv", "sheet.json"])

    def _assert_refused_unchanged(self, sheet, entries, assign, refusal="are one file"):
        """The close raises before either write: every name in the sheet's folder keeps its bytes (or stays absent),
        a link stays the same link, and no temporary file is left."""
        def state():
            return {p.name: ("link", os.readlink(p)) if p.is_symlink() else ("file", p.read_bytes())
                    for p in sheet.parent.iterdir()}
        before = state()
        with self.assertRaisesRegex(OSError, refusal):
            pc.build_sheet_section(entries, assign, sheet)
        self.assertEqual(state(), before)

    # GPT review of #203, round 4 (F1): the CSV is written to the sheet's name with .csv, after the sheet. Where both
    # names reach one file, the CSV's replace put the CSV rendering over the committed sheet and the close reported
    # success; the next close could not parse the sheet. Each case is now refused before either write.
    @NEEDS_SYMLINKS
    def test_with_sheet_refuses_a_csv_linked_to_the_sheet(self):
        root = Path(self.td.name)
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        # The same ledger fills nothing new: the repair path rebuilt the CSV through the link (GPT's case). A new
        # line: the sheet's replace completed, then the CSV's went over it.
        for close, lines in (("no new line", entries[:1]), ("a new line", entries)):
            with self.subTest(close=close):
                sheet = root / f"linked-{len(lines)}.json"
                pc.build_sheet_section(entries[:1], assign, sheet)
                sheet.with_suffix(".csv").unlink()
                sheet.with_suffix(".csv").symlink_to(sheet.name)
                self._assert_refused_unchanged(sheet, lines, assign)
        # The link dangles (no sheet yet): only realpath sees that both names reach one path, as neither exists. The
        # generated skeleton was written there, then its CSV over it.
        with self.subTest(close="a new sheet"):
            (root / "fresh.csv").symlink_to("fresh.json")
            self._assert_refused_unchanged(root / "fresh.json", entries, assign)
        # A dangling link to the sheet's name in another case (GPT on d2ea8e0): on a case-insensitive filesystem
        # (macOS by default) "FOLD.JSON" is the sheet "fold.json", so the CSV's write would land on the sheet.
        with self.subTest(close="a new sheet, linked in another case"):
            (root / "fold.csv").symlink_to("FOLD.JSON")
            self._assert_refused_unchanged(root / "fold.json", entries, assign)

    # The same without a symlink. A sheet named *.csv is its own CSV name (with_suffix). A hard link was already refused
    # by replace_atomically's link-count rule at 17b4a0e; it now meets os.path.samefile first.
    def test_with_sheet_refuses_a_csv_that_is_the_sheet(self):
        import gen_live_fill_sheet as gf
        root = Path(self.td.name)
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        with self.subTest(sheet="named .csv, new"):
            self._assert_refused_unchanged(root / "new.csv", entries, assign)
        with self.subTest(sheet="named .csv, committed, no new line"):
            (root / "committed.csv").write_text(json.dumps(gf.build_sheet()), encoding="utf-8")
            self._assert_refused_unchanged(root / "committed.csv", [], assign)
        # GPT on d2ea8e0: a sheet named *.CSV and its CSV *.csv are one directory entry on a case-insensitive
        # filesystem (macOS by default, Windows), where neither realpath nor samefile can tell before either exists.
        # Names that fold together under Unicode case folding are refused on every filesystem: "\u017f" (long s)
        # folds to "s". A name the filesystem encoding cannot hold (an ASCII locale) is not tried.
        for name in ("upper.CSV", "mixed.Csv", "long-s.c\u017fv"):
            try:
                os.fsencode(name)
            except UnicodeEncodeError:
                continue
            with self.subTest(sheet=f"named {name}, new"):
                self._assert_refused_unchanged(root / name, entries, assign)
            with self.subTest(sheet=f"named {name}, committed, no new line"):
                committed = root / f"committed-{name}"
                committed.write_text(json.dumps(gf.build_sheet()), encoding="utf-8")
                self._assert_refused_unchanged(committed, [], assign)
        for close, lines in (("no new line", entries[:1]), ("a new line", entries)):
            with self.subTest(sheet="hard-linked", close=close):
                sheet = root / f"hard-{len(lines)}.json"
                pc.build_sheet_section(entries[:1], assign, sheet)
                sheet.with_suffix(".csv").unlink()
                os.link(sheet, sheet.with_suffix(".csv"))
                self._assert_refused_unchanged(sheet, lines, assign, refusal="are one file|hard links")

    # The same on a filesystem that really folds case (GPT on d2ea8e0, and the owner: a real case-insensitive
    # filesystem, not only folded names). Where the temporary directory folds case (macOS's APFS by default), "fold.CSV"
    # and its CSV "fold.csv" are one directory entry: the fixture first shows that, then that the close refuses before
    # either write, a new sheet and a committed one. Elsewhere it skips, or fails when HOLDSHORT_REQUIRE_CASEFOLD=1, as
    # the case-insensitive-fs CI job (macOS) sets it.
    def test_with_sheet_refuses_a_csv_the_filesystem_folds_into_the_sheet(self):
        import gen_live_fill_sheet as gf
        root = Path(self.td.name)
        probe = root / "probe.CSV"
        probe.write_bytes(b"probe")
        folds = (root / "probe.csv").is_file() and os.path.samefile(probe, root / "probe.csv")
        probe.unlink()
        if not folds:
            if os.environ.get("HOLDSHORT_REQUIRE_CASEFOLD") == "1":
                self.fail(f"HOLDSHORT_REQUIRE_CASEFOLD=1, but {root} does not fold case")
            self.skipTest(f"{root} does not fold case; the case-insensitive-fs CI job (macOS) runs this")
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        with self.subTest(sheet="new"):
            self._assert_refused_unchanged(root / "fold.CSV", entries, assign)
            self.assertFalse((root / "fold.csv").exists())  # nothing written under either spelling
        with self.subTest(sheet="committed, no new line"):
            sheet = root / "kept.CSV"
            sheet.write_text(json.dumps(gf.build_sheet()), encoding="utf-8")
            self.assertEqual((root / "kept.csv").read_bytes(), sheet.read_bytes())  # one entry under both names
            self._assert_refused_unchanged(sheet, [], assign)
            json.loads(sheet.read_text(encoding="utf-8"))  # still the sheet, not its CSV rendering

    # GPT review of #203, round 4 (F2): csv_rows renders slot, repeat and every EMPTY_OBS key of each observation, but
    # the tally took an empty observation without task_id, slot, repeat, ledger_line_no, gate_runner_route,
    # rejected_by, accounting_intact or drift_flag, and a recorded one without slot, gate_runner_route, rejected_by or
    # drift_flag (its fingerprint does not cover them). Rendering the CSV then raised KeyError: on a close that filled
    # nothing (the CSV repair), or after the sheet's replace had completed (a close that filled a line). The tally now
    # refuses an observation without one of them, so the close writes neither file and reports the violation.
    def test_with_sheet_refuses_an_observation_missing_a_rendered_field(self):
        import gen_live_fill_sheet as gf
        import live_fill_tally as lft
        root = Path(self.td.name)
        sheet, csv_file = root / "fields.json", root / "fields.csv"
        assign = {"L-001": {"arm": "B", "cell": "T-01"}}
        entries = entries_completed_one_task()
        pc.build_sheet_section(entries[:1], assign, sheet)          # B|T-01's first slot recorded, every other empty
        committed = json.loads(sheet.read_text(encoding="utf-8"))
        self.assertFalse(lft.empty_observation(committed["cells"]["B|T-01"]["observations"][0]))
        for field in ("slot", "repeat", *gf.EMPTY_OBS):                # the keys csv_rows reads of an observation
            for kind, cell in (("empty", "A|T-01"), ("recorded", "B|T-01")):
                for close, lines in (("no new line", entries[:1]), ("a new line", entries)):
                    with self.subTest(field=field, observation=kind, close=close):
                        doc = copy.deepcopy(committed)
                        del doc["cells"][cell]["observations"][0][field]
                        text = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
                        sheet.write_text(text, encoding="utf-8")
                        csv_file.unlink(missing_ok=True)
                        summary = pc.build_sheet_section(lines, assign, sheet)
                        self.assertFalse(summary["integrity_ok"])
                        self.assertIn(f"{cell}: observation lacks {field}, which its CSV row needs", summary["problems"])
                        self.assertEqual(summary["ledger_lines_placed"], 0)
                        self.assertEqual(sheet.read_text(encoding="utf-8"), text)
                        self.assertFalse(csv_file.exists())

    def setUp(self):
        import tempfile
        self.td = tempfile.TemporaryDirectory()
        led = Path(self.td.name) / "led.jsonl"
        led.write_text(chr(10).join(json.dumps(x) for x in entries_completed_one_task()),
                       encoding="utf-8")

    def tearDown(self):
        self.td.cleanup()


class PilotClose(unittest.TestCase):

    def _authority_fixture(self, directory):
        import live_dispatcher as ld
        ledger = Path(directory) / "ledger.jsonl"
        def send(*args):  # a mocked real send: a dry run would be reported apart from the pilot's spend
            return 10000, 1000
        send.max_tokens, send.count_tokens = 1000, lambda *args: 0
        dispatcher = ld.LiveDispatcher(PRICES, ledger, now_fn=lambda: 1000, dispatch_fn=send, confirm_egress=True)
        result = dispatcher.attempt("authority-task", "cloud-C", "synthetic", work_bound=.01,
                                    review_bound=.02, expected_in=10000, expected_out=1000)
        self.assertEqual(result.decision, "dispatched")
        return ledger

    def _close_cli(self, ledger, *extra):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            status = pc.main(["--ledger", str(ledger), *extra])
        return status, json.loads(output.getvalue())

    def test_a_dry_run_closes_as_simulated_with_no_spend(self):
        import live_dispatcher as ld
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "l.dry-run.jsonl"
            d = ld.LiveDispatcher(PRICES, ledger, now_fn=lambda: 1000)
            d.attempt("dry", "cloud-C", "synthetic", work_bound=.01, review_bound=.02, expected_in=10000, expected_out=1000)
            d.complete_verification("dry", evidence_ref="local-check")
            status, closure = self._close_cli(ledger)
        self.assertEqual(status, 0, closure["pilot_totals"]["problems"])
        self.assertEqual((closure["closures"][0]["disposition"], closure["closures"][0]["spend_usd"]), ("simulated", 0))
        totals = closure["pilot_totals"]
        self.assertEqual((totals["completed"], totals["dispatches"], totals["total_spend_usd"]), (0, 0, 0))
        self.assertEqual((totals["dry_run"], totals["simulated_cost_usd"]), (True, .0015))
        self.assertIn("Dry run: 1 simulated", pc.markdown(closure))

    def test_headroom_counts_simulated_cost_as_the_dispatcher_does(self):
        old_dry = dict(e("D", "cloud-C", "dispatched", 10_000, 1_000, 0.0015), reservation_id="r",
                       transport_started_at=None)
        reserved = dict(old_dry, decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None)
        closure = pc.close_ledger(PRICES, [reserved, old_dry, e("R", "cloud-C", "dispatched", 10_000, 1_000, 0.0015)])
        totals = closure["pilot_totals"]
        self.assertEqual((totals["total_spend_usd"], totals["simulated_cost_usd"]), (.0015, .0015))
        self.assertAlmostEqual(totals["headroom_usd"], totals["cap_pilot_usd"] - .003, places=6)

    def test_a_real_send_beside_a_dry_run_still_completes_its_task(self):
        dry = dict(e("T", "cloud-C", "dispatched", 10_000, 1_000, 0.0015), reservation_id="r", transport_started_at=None)
        reserved = dict(dry, decision="dispatch-reserved", input_tokens=None, output_tokens=None, cost_usd=None)
        real = e("T", "cloud-S", "dispatched", 1_000, 100, pc.pr.recompute_cost(PRICES, "cloud-S", 1_000, 100))
        for rows, disposition in (([reserved, dry], "simulated"), ([reserved, dry, real], "completed")):
            closure = pc.close_ledger(PRICES, rows)
            self.assertEqual(closure["closures"][0]["disposition"], disposition)
            self.assertEqual(closure["pilot_totals"]["completed"], int(disposition == "completed"))

    def test_cli_uses_authority_without_optional_store(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = self._authority_fixture(directory)
            authority = ledger.with_name(ledger.name + ".budget.sqlite3")
            before = (ledger.read_bytes(), authority.read_bytes())
            status, closed = self._close_cli(ledger)
            self.assertEqual(status, 0, closed["pilot_totals"]["problems"])
            self.assertEqual(closed["pilot_totals"]["accounting_source"], "sqlite-authority")
            self.assertEqual(closed["pilot_totals"]["total_spend_usd"], .0015)
            self.assertEqual(closed["closures"][0]["disposition"], "awaiting-verification")
            self.assertEqual(before, (ledger.read_bytes(), authority.read_bytes()))

    def test_cli_lagging_mirror_does_not_invent_sheet_source_records(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = self._authority_fixture(directory)
            ledger.write_text(ledger.read_text().splitlines()[0] + "\n", encoding="utf-8")
            mapping = Path(directory) / "assignments.json"
            mapping.write_text(json.dumps({"authority-task": {"arm": "B", "cell": "T-01"}}), encoding="utf-8")
            status, closed = self._close_cli(ledger, "--with-sheet", "--sheet", str(Path(directory) / "sheet.json"),
                                            "--assignments", str(mapping))
            self.assertEqual(status, 1)
            self.assertEqual(closed["pilot_totals"]["total_spend_usd"], .0015)
            self.assertFalse(closed["pilot_totals"]["total_spend_complete"])
            self.assertEqual(closed["live_fill_sheet"]["observations_recorded"], 0)
            self.assertTrue(any(finding["kind"] == "unknown-usage" for finding in
                                closed["live_fill_sheet"]["ledger_lines_unplaced"]))
            self.assertEqual(len(ledger.read_text().splitlines()), 1)

    def test_cli_missing_mirror_reports_known_authority_totals(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = self._authority_fixture(directory)
            ledger.unlink()
            status, closed = self._close_cli(ledger)
            self.assertEqual(status, 1)
            self.assertEqual(closed["pilot_totals"]["total_spend_usd"], .0015)
            self.assertFalse(closed["pilot_totals"]["total_spend_complete"])
            self.assertEqual(closed["pilot_totals"]["source_evidence"]["jsonl_events"], 0)
            self.assertFalse(ledger.exists())

    def test_cli_corrupt_authority_makes_headroom_and_completion_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = self._authority_fixture(directory)
            authority = ledger.with_name(ledger.name + ".budget.sqlite3")
            authority.write_bytes(b"synthetic corrupt authority")
            before = (ledger.read_bytes(), authority.read_bytes())
            status, closed = self._close_cli(ledger)
            self.assertEqual(status, 1)
            self.assertIsNone(closed["pilot_totals"]["headroom_usd"])
            self.assertIsNone(closed["pilot_totals"]["within_pilot_cap"])
            self.assertEqual(closed["closures"][0]["disposition"], "accounting-unverified")
            self.assertIn("headroom unknown", pc.markdown(closed))
            self.assertEqual(before, (ledger.read_bytes(), authority.read_bytes()))

    def test_unknown_spend_is_explicit_in_json_and_markdown(self):
        row = e("U", "cloud-C", "dispatch-error", None, None, None)
        row.update(reserved_cost_usd=.1, review_reserved_usd=.02, known_cost_usd=.001)
        closure = pc.close_ledger(PRICES, [row, e("U", "cloud-C", "blocked-uncertain", 0, 0, 0)])
        task = closure["closures"][0]
        self.assertEqual(task["disposition"], "usage-unknown")
        self.assertFalse(task["spend_complete"])
        self.assertIsNone(task["within_cost_cap"])
        self.assertIsNone(closure["pilot_totals"]["within_pilot_cap"])
        md = pc.markdown(closure)
        self.assertIn("known 0.001000; incomplete", md)
        self.assertIn("UNKNOWN", md)
        self.assertIn("reserved", md)

    def test_verified_task_stays_completed_after_refused_retry(self):
        rows = entries_completed_one_task()[:1]
        rows += [e("L-001", "cloud-C", "verification-complete", 0, 0, 0),
                 e("L-001", "cloud-C", "blocked-verified", 0, 0, 0)]
        closure = pc.close_ledger(PRICES, rows)
        self.assertEqual(closure["pilot_totals"]["completed"], 1)
        self.assertEqual(closure["closures"][0]["disposition"], "completed")

    def test_completed_task_closure(self):
        r = pc.close_ledger(PRICES, entries_completed_one_task())
        c = r["closures"][0]
        self.assertEqual(c["task_id"], "L-001")
        self.assertEqual(c["attempts"], 2)
        self.assertAlmostEqual(c["spend_usd"], 0.003, places=6)
        self.assertEqual(c["disposition"], "completed")
        self.assertTrue(c["within_attempt_cap"] and c["within_cost_cap"])
        self.assertFalse(c["accounting_gap"])

    def test_blocked_task_disposition(self):
        entries = [e("L-002", "cloud-C", "blocked-cost-cap", 0, 0, 0.0)]
        r = pc.close_ledger(PRICES, entries)
        self.assertEqual(r["closures"][0]["disposition"], "blocked:cap")
        self.assertEqual(r["pilot_totals"]["blocked"], 1)
        self.assertEqual(r["pilot_totals"]["completed"], 0)

    def test_mixed_outcome_task(self):
        entries = [e("L-003", "cloud-C", "dispatched", 10_000, 1_000, 0.0015),
                   e("L-003", "cloud-C", "blocked-gate4", 0, 0, 0.0)]
        r = pc.close_ledger(PRICES, entries)
        self.assertEqual(r["closures"][0]["disposition"], "blocked:gate")
        self.assertEqual(r["closures"][0]["attempts"], 1)

    def test_totals_math(self):
        entries = entries_completed_one_task()
        entries += [e("L-002", "cloud-C", "blocked-cost-cap", 0, 0, 0.0)]
        r = pc.close_ledger(PRICES, entries)
        p = r["pilot_totals"]
        self.assertEqual(p["tasks_closed"], 2)
        self.assertEqual(p["completed"], 1)
        self.assertEqual(p["blocked"], 1)
        self.assertEqual(p["dispatches"], 2)
        self.assertAlmostEqual(p["total_spend_usd"], 0.003, places=6)
        self.assertAlmostEqual(p["headroom_usd"], 19.997, places=6)
        self.assertTrue(p["within_pilot_cap"])

    def test_gap_ledger_flags_and_exit_code_1(self):
        # cost mismatch → accounting gap; closure still produced but flagged
        entries = [e("L-009", "cloud-C", "dispatched", 10_000, 1_000, 0.099)]  # wrong on purpose
        r = pc.close_ledger(PRICES, entries)
        self.assertTrue(r["closures"][0]["accounting_gap"])
        self.assertEqual(r["pilot_totals"]["accounting_status"], "GAPS_FOUND")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "l.jsonl"
            p.write_text("\n".join(json.dumps(x) for x in entries), encoding="utf-8")
            rc = pc.main(["--ledger", str(p)])
            self.assertEqual(rc, 1)

    def test_markdown_block_shape(self):
        r = pc.close_ledger(PRICES, entries_completed_one_task())
        md = pc.markdown(r)
        self.assertIn("| Task | Attempts | Spend (USD) | Reserved (USD) | Disposition | Caps OK |", md)
        self.assertIn("| L-001 | 2 | 0.003000", md)
        self.assertIn("Pilot totals", md)
        self.assertIn("No section-7 decision", md)

    def test_main_markdown_roundtrip_exit_0(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "l.jsonl"
            p.write_text("\n".join(json.dumps(x) for x in entries_completed_one_task()), encoding="utf-8")
            rc = pc.main(["--ledger", str(p), "--markdown"])
            self.assertEqual(rc, 0)

    def test_main_empty_ledger_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "empty.jsonl"
            p.write_text("", encoding="utf-8")
            self.assertEqual(pc.main(["--ledger", str(p)]), 2)

    def test_decision_neutrality_note(self):
        r = pc.close_ledger(PRICES, entries_completed_one_task())
        self.assertIn("No §7 decision", r["decision_note"])

    def test_an_input_that_cannot_be_read_ends_with_one_line_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            ledger, cut, sheet = Path(td) / "l.jsonl", Path(td) / "cut.json", Path(td) / "sheet.json"
            ledger.write_text("\n".join(json.dumps(x) for x in entries_completed_one_task()), encoding="utf-8")
            cut.write_text('{"revision": "prices-2", "mod', encoding="utf-8")
            for option, what in (("--prices", "price sheet"), ("--assignments", "assignments map"),
                                 ("--sheet", "live-fill sheet")):
                given = {"--ledger": str(ledger), "--sheet": str(sheet), "--assignments": str(Path(td) / "none"),
                         option: str(cut)}
                with self.subTest(option), mock.patch("sys.stderr", io.StringIO()) as said:
                    with self.assertRaises(SystemExit) as ended:
                        pc.main(["--with-sheet", *(x for pair in given.items() for x in pair)])
                    self.assertEqual(ended.exception.code, 2)
                    self.assertIn(f"pilot_close: {what} {cut} cannot be read", said.getvalue())
            self.assertEqual({p.name for p in Path(td).iterdir()}, {"l.jsonl", "cut.json"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
