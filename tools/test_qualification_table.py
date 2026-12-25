#!/usr/bin/env python3
"""tools/qualification_table.py: the generated qualification table (docs/proposals/calibration-first-onboarding.md, Item 4.4).

Hermetic: it reads the committed evidence folders and the synthetic fixtures under tests/fixtures/calibration-evidence/;
every write goes to a temporary directory. Nothing here calls a provider, reads a credential or needs the network.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# the evidence check reads a pack's manifest from its pack roots (rule provenance-recorded); the kit fixture's pack lives here
os.environ["HOLDSHORT_CALIBRATION_PACK_ROOTS"] = str(Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "calibration" / "packs")

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "qualification_table.py"
TABLE = ROOT / "docs" / "evidence" / "qualification-table.md"
FIXTURES = ROOT / "tests" / "fixtures" / "calibration-evidence"


def sync_provenance(folder: Path) -> None:
    """The evidence check's tests keep a fixture's provenance record in step with an edit (rule i); the same here."""
    spec = importlib.util.spec_from_file_location("test_check_calibration_evidence", ROOT / "tools" / "test_check_calibration_evidence.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.sync_provenance(folder)
RUNS = ["docs/evidence/2026-10-17/claude-code-calibration", "docs/evidence/2026-10-17/claude-code-calibration-2",
        "docs/evidence/2026-10-18/claude-code-calibration-3"]
CATEGORY = {"pin": "pin-tests", "fix": "fix", "review": "review"}


def load_tool():
    spec = importlib.util.spec_from_file_location("qualification_table", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_tool(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, timeout=120, cwd=ROOT)


def rows(markdown: str) -> dict:
    """(host, profile, category) -> {column: cell}, from every host section's main table."""
    out, host, head = {}, None, None
    for line in markdown.splitlines():
        m = re.match(r"^## Host: (.+)$", line)
        if m:
            host, head = m.group(1), None
            continue
        if host is None or not line.startswith("| "):
            if not line.startswith("|"):
                head = None if not line.strip() else head
            continue
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if cells[0] == "profile":
            head = cells
            continue
        if head is None or set(line.replace("|", "").strip()) <= {"-", " "}:
            continue
        row = dict(zip(head, cells))
        out[(host, row["profile"], row["category"])] = row
    return out


def run_column(row: dict, n: int) -> str:
    return next(v for k, v in row.items() if k.startswith(f"run {n} "))


class Table(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = load_tool().generate()
        cls.rows = rows(cls.text)

    def test_one_row_per_profile_and_category_the_folders_hold(self):
        want = set()
        for rel in RUNS:
            scores = json.loads((ROOT / rel / "scores.json").read_text())
            for p, s in scores["profiles"].items():
                want |= {("claude-code", p, CATEGORY[c]) for c, e in s.items() if c in CATEGORY and e is not None}
        # run 4's T1 kit runs (calibration-5..8): three profiles, one category each, named by the protocol's case
        want |= {("claude-code", p, c) for p in ("haiku-high", "sonnet-high", "opus-high")
                 for c in ("build-core", "build-tests", "research-collect", "docs-mechanical")}
        self.assertEqual(set(self.rows), want)
        self.assertEqual(len(self.rows), 51)  # 12 profiles x 3 categories, 3 review-only profiles, 3 x 4 T1 categories

    def test_model_effort_and_config_as_the_protocols_name_them(self):
        row = self.rows[("claude-code", "opus-max", "review")]
        self.assertEqual((row["model"], row["effort"], row["config"]), ("opus", "max", "not named"))
        row = self.rows[("claude-code", "haiku-low", "pin-tests")]
        self.assertEqual((row["model"], row["effort"]), ("haiku", "low"))

    def test_run3_flagged_cells_read_two_prong_would_fail_and_do_not_count(self):
        for p in ("haiku-medium", "haiku-high"):
            row = self.rows[("claude-code", p, "review")]
            self.assertEqual(run_column(row, 3), "PASS (2-prong, would fail)")
            self.assertEqual((run_column(row, 1), run_column(row, 2)), ("FAIL", "FAIL"))
            self.assertEqual(row["passes"], "0 of 3")
            self.assertIn("run 3: 2-prong, would fail", row["caveats"])

    def test_runs_1_2_review_passes_read_unadjudicated_and_do_not_count(self):
        row = self.rows[("claude-code", "opus-high", "review")]
        self.assertEqual([run_column(row, n) for n in (1, 2, 3)], ["PASS (unadjudicated)", "PASS (unadjudicated)", "PASS"])
        self.assertEqual(row["passes"], "1 of 3")
        row = self.rows[("claude-code", "opus-max", "review")]
        self.assertEqual([run_column(row, n) for n in (1, 2, 3)], ["-", "PASS (unadjudicated)", "PASS"])
        self.assertEqual(row["passes"], "1 of 2")
        row = self.rows[("claude-code", "sonnet-low", "review")]
        self.assertEqual([run_column(row, n) for n in (1, 2, 3)], ["PASS (unadjudicated)", "PARTIAL", "PASS"])

    def test_supplementary_cells_are_caveated_and_do_not_count(self):
        row = self.rows[("claude-code", "haiku-high", "fix")]
        self.assertEqual(run_column(row, 3), "PASS (supplementary)")
        # run 4's stage 4a re-run (calibration-4) adds a counted PASS: the supplementary cell still does not count
        self.assertEqual(run_column(row, 4), "PASS")
        self.assertEqual((row["tier"], row["passes"]), ("not recorded, T3", "not recorded: 2 of 3; T3: 1 of 1"))
        row = self.rows[("claude-code", "haiku-low", "review")]
        self.assertEqual(run_column(row, 3), "PASS (supplementary)")
        self.assertEqual(row["passes"], "0 of 3")

    def test_pin_and_fix_cells_count_and_rest_on_no_adjudication(self):
        row = self.rows[("claude-code", "fable-medium", "pin-tests")]
        self.assertEqual([run_column(row, n) for n in (1, 2, 3)], ["PASS", "PASS", "FAIL"])
        # calibration-9 and -10 ran claude-fable-5-2 under the same profile key; the table does not split models
        self.assertEqual([run_column(row, n) for n in (9, 10)], ["PASS", "PASS"])
        self.assertEqual((row["tier"], row["passes"]), ("not recorded, T1", "not recorded: 2 of 3; T1: 2 of 2"))
        self.assertEqual(row["adjudication"], "mechanical")

    def test_no_count_pools_tiers_or_untiered_runs(self):
        """Every count, against the folders themselves: one per tier, and an untiered run only beside untiered runs."""
        tool = load_tool()
        for (host, profile, category), row in self.rows.items():
            tiers: dict = {}
            for rel in [p for p in tool.CHECK.discover()]:
                scores = json.loads((rel / "scores.json").read_text())
                mapping = {**tool.LEGACY_CATEGORY, **{k: v for k, v in (scores.get("category_mapping") or {}).items()
                                                      if isinstance(v, str)}}
                for case, cell in (scores["profiles"].get(profile) or {}).items():
                    if isinstance(cell, dict) and case in tool.CASES and mapping.get(case) == category:
                        tiers.setdefault(cell.get("tier") or "not recorded", []).append(cell)
            with self.subTest(profile=profile, category=category):
                self.assertEqual(sorted(row["tier"].split(", ")), sorted(tiers))
                if len(tiers) == 1:
                    self.assertNotIn(":", row["passes"])
                else:
                    counts = dict(part.split(": ") for part in row["passes"].split("; "))
                    self.assertEqual({t: int(n.split(" of ")[1]) for t, n in counts.items()},
                                     {t: len(cells) for t, cells in tiers.items()})

    def test_no_folder_writes_no_table(self):
        tool = load_tool()
        with tempfile.TemporaryDirectory() as td, mock.patch.object(tool.CHECK, "discover", return_value=[]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(tool.main(["--table", str(Path(td) / "t.md")]), 1)
            self.assertEqual(list(Path(td).iterdir()), [])
        self.assertIn("no calibration evidence folder", out.getvalue())

    def test_review_rows_name_the_schema_and_prongs_each_run_rests_on(self):
        row = self.rows[("claude-code", "fable-high", "review")]
        self.assertEqual(row["adjudication"], "run 1: none; run 2: none; run 3: schema 1, holds+reachable (missing forbidden); "
                                              "run 9: schema 1, holds+reachable+forbidden; run 10: schema 1, holds+reachable+forbidden; "
                                              "run 12: schema 1, holds+reachable+forbidden")
        # calibration-12 (the wire pack under G-3): fable-high's review PASS where calibration-10's on the same pack FAILed
        self.assertEqual([run_column(row, n) for n in (9, 10, 12)], ["PASS", "FAIL", "PASS"])

    def test_the_header_states_what_the_table_does_not_support(self):
        tool = load_tool()
        self.assertEqual(len(tool.DOES_NOT_SUPPORT), 4)
        for s in tool.DOES_NOT_SUPPORT:
            self.assertIn(f"- {s}", self.text)
        for words in ("No ordering between models", "No cross-host comparison outside the shared pack's cells",
                      "No claim about tiers it did not run", "No qualification: the host's rules qualify"):
            self.assertIn(words, self.text)
        head = self.text.split("## Host:", 1)[0]
        self.assertIn("## What this table does not support", head)

    def test_the_run_legend_names_each_run_id_and_the_limitations(self):
        for rid in ("wf_052c5f34-973", "wf_fe91e1d6-d78", "wf_4e9ef48d-066", "wf_dbe29a64-3b2"):
            self.assertIn(rid, self.text)
        self.assertIn("LIMIT docs/evidence/2026-10-18/claude-code-calibration-3 fewer-prong-pass-flagged", self.text)

    def test_generation_is_deterministic(self):
        self.assertEqual(load_tool().generate(), self.text)


class Docs(unittest.TestCase):
    def test_the_evidence_readme_says_what_the_table_supports_and_does_not(self):
        text = (ROOT / "docs" / "evidence" / "README.md").read_text(encoding="utf-8")
        section = text.split("## Qualification table", 1)[1].split("\n## ", 1)[0]
        for s in load_tool().DOES_NOT_SUPPORT:
            self.assertIn(s.split(":", 1)[0], section)
        for words in ("qualification_table.py --check", "PASS (2-prong, would fail)", "PASS (unadjudicated)", "supplementary", "not counted"):
            self.assertIn(words, section, words)


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_check_passes_on_the_committed_table(self):
        p = run_tool("--check")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(TABLE.read_text(encoding="utf-8"), load_tool().generate())

    def test_check_fails_on_an_edited_copy(self):
        copy = self.root / "table.md"
        text = TABLE.read_text(encoding="utf-8")
        for edited in (text.replace("PASS (2-prong, would fail)", "PASS", 1), text + "\n", text.replace("0 of 3", "1 of 3", 1)):
            copy.write_text(edited, encoding="utf-8")
            p = run_tool("--check", "--table", str(copy))
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("differs from the generated table", p.stdout)
        (self.root / "missing.md").unlink(missing_ok=True)
        p = run_tool("--check", "--table", str(self.root / "missing.md"))
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_write_produces_the_committed_bytes(self):
        out = self.root / "out.md"
        p = run_tool("--table", str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(out.read_bytes(), TABLE.read_bytes())

    def test_it_refuses_to_write_when_the_check_fails(self):
        out = self.root / "out.md"
        p = run_tool("--table", str(out), *RUNS, str(FIXTURES / "a-protocol-frozen" / "fixture-host-calibration-1"))
        self.assertEqual(p.returncode, 1)
        self.assertIn("FAIL tests/fixtures/calibration-evidence/a-protocol-frozen/fixture-host-calibration-1 protocol-frozen", p.stdout)
        self.assertIn("refused", p.stdout)
        self.assertFalse(out.exists())

    def test_it_refuses_a_run_held_in_two_folders(self):
        # N2: two copies of run 2 would be two "run 2" columns and a pass counted twice
        copies = [self.root / date / "claude-code-calibration-2" for date in ("2026-10-17", "2026-10-20")]
        for c in copies:
            shutil.copytree(ROOT / RUNS[1], c)
        out = self.root / "out.md"
        p = run_tool("--table", str(out), *map(str, copies))
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertEqual(len([ln for ln in p.stdout.splitlines() if ln.startswith("FAIL ") and " protocol-frozen: " in ln]), 4, p.stdout)
        self.assertIn("refused: the evidence check fails; nothing written", p.stdout)
        self.assertFalse(out.exists())

    def test_a_void_cells_value_that_is_not_an_object_holds_no_void_cell(self):
        # N3: the check does not read void_cells, so a number, a boolean or null there reaches the table, which renders
        # the folder as holding no void cell instead of raising
        want = load_tool().generate([FIXTURES / "pass" / "fixture-host-calibration-1"])
        for i, value in enumerate((7, True, None)):
            with self.subTest(value=value):
                folder = self.root / str(i) / "fixture-host-calibration-1"
                shutil.copytree(FIXTURES / "pass" / "fixture-host-calibration-1", folder)
                scores = json.loads((folder / "scores.json").read_text())
                scores["void_cells"] = value
                (folder / "scores.json").write_text(json.dumps(scores, indent=1) + "\n")
                out = self.root / f"out-{i}.md"
                p = run_tool("--table", str(out), str(folder))
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stderr)
                self.assertEqual(out.read_text(encoding="utf-8").replace(folder.as_posix(), "tests/fixtures/calibration-evidence/pass/fixture-host-calibration-1"), want)

    def test_a_kit_run_gets_its_own_host_section_and_counts_its_passes(self):
        out = self.root / "out.md"
        p = run_tool("--table", str(out), str(FIXTURES / "pass" / "fixture-host-calibration-1"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = rows(out.read_text(encoding="utf-8"))
        self.assertEqual(set(r), {("fixture-host", "alpha-low", "pin-tests"), ("fixture-host", "alpha-low", "fix"), ("fixture-host", "beta-max", "review")})
        review = r[("fixture-host", "beta-max", "review")]
        self.assertEqual((run_column(review, 1), review["passes"], review["tier"]), ("PASS", "1 of 1", "T1"))
        self.assertEqual(review["adjudication"], "run 1: schema 1, holds+reachable+forbidden")

    def test_each_run_is_labelled_by_its_folders_run_number_not_its_position(self):
        # F6: runs 1 and 3 alone are runs 1 and 3, not runs 1 and 2; a kit run in a -calibration-4 folder is run 4
        run3_id = json.loads((ROOT / RUNS[2] / "scores.json").read_text())["run_id"]
        text = load_tool().generate([ROOT / RUNS[0], ROOT / RUNS[2]])
        row = rows(text)[("claude-code", "haiku-medium", "review")]
        self.assertEqual([k for k in row if k.startswith("run ")], [f"run 1 ({json.loads((ROOT / RUNS[0] / 'scores.json').read_text())['run_id']})", f"run 3 ({run3_id})"])
        self.assertEqual(run_column(row, 3), "PASS (2-prong, would fail)")
        self.assertTrue(row["adjudication"].startswith("run 1: none; run 3: schema"), row["adjudication"])
        self.assertIn("run 3: 2-prong, would fail", row["caveats"])
        self.assertIn(f"| 3 | `{RUNS[2]}` | {run3_id} |", text)
        self.assertNotIn("run 2", text.split("## Host: claude-code", 1)[1])
        folder = self.root / "k" / "fixture-host-calibration-4"
        shutil.copytree(FIXTURES / "pass" / "fixture-host-calibration-1", folder)
        review = rows(load_tool().generate([folder]))[("fixture-host", "beta-max", "review")]
        self.assertEqual(run_column(review, 4), "PASS")
        self.assertEqual(review["adjudication"], "run 4: schema 1, holds+reachable+forbidden")
        tool = load_tool()  # a folder with no -<n> suffix is run 1 wherever it sorts; a name of another form keeps its position
        self.assertEqual([tool.run_number(Path(n), 5) for n in ("claude-code-calibration", "claude-code-calibration-7", "results")], [1, 7, 5])

    def test_a_bootstrap_judge_caveats_the_kit_runs_review_cells(self):
        folder = self.root / "b" / "fixture-host-calibration-1"
        shutil.copytree(FIXTURES / "pass" / "fixture-host-calibration-1", folder)
        proto = json.loads((folder / "protocol.json").read_text())
        proto["judging_profile"].update(qualification=None, limitation="judging profile not independently qualified, host-declared by the lead")
        (folder / "protocol.json").write_text(json.dumps(proto, indent=1) + "\n")
        sync_provenance(folder)
        out = self.root / "out.md"
        self.assertEqual(run_tool("--table", str(out), str(folder)).returncode, 0)
        review = rows(out.read_text(encoding="utf-8"))[("fixture-host", "beta-max", "review")]
        self.assertEqual((run_column(review, 1), review["passes"]), ("PASS (judge not qualified)", "0 of 1"))


    # FU-3: a gate cell (calibration run 4, K3) counts in the table under the category its task object names; the
    # check's rule e holds the mapping to the task objects, and a gate with no category is refused (host-policy-7 G2)
    def gate_folder(self, name: str, mapping=True) -> Path:
        folder = self.root / name / "fixture-host-calibration-1"
        shutil.copytree(FIXTURES / "pass" / "fixture-host-calibration-1", folder)
        obs = json.loads((folder / "observations.json").read_text())
        obs["alpha-low"]["gate"] = {"score": False, "tier": "T2", "category": "docs-mechanical", "gateExit": 1, "committed": True, "commits": 1}
        (folder / "observations.json").write_text(json.dumps(obs, indent=1) + "\n")
        sync_provenance(folder)
        scores = json.loads((folder / "scores.json").read_text())
        scores["profiles"]["alpha-low"]["gate"] = {"pass": False, "tier": "T2", "estimate": dict(scores["profiles"]["alpha-low"]["pin"]["estimate"]), "committed": True}
        if mapping:
            scores["category_mapping"]["gate"] = "docs-mechanical"
        (folder / "scores.json").write_text(json.dumps(scores, indent=1) + "\n")
        return folder

    def test_a_gate_cell_counts_under_its_category(self):
        folder = self.gate_folder("g")
        out = self.root / "out.md"
        p = run_tool("--table", str(out), str(folder))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = rows(out.read_text(encoding="utf-8"))
        self.assertEqual(set(r), {("fixture-host", "alpha-low", "pin-tests"), ("fixture-host", "alpha-low", "fix"),
                                  ("fixture-host", "alpha-low", "docs-mechanical"), ("fixture-host", "beta-max", "review")})
        gate = r[("fixture-host", "alpha-low", "docs-mechanical")]
        self.assertEqual((run_column(gate, 1), gate["passes"], gate["tier"], gate["adjudication"], gate["caveats"]), ("FAIL", "0 of 1", "T2", "mechanical", "-"))
        # the gate row follows the fixed three, and the pass fixture's rows are unchanged
        text = out.read_text(encoding="utf-8")
        self.assertLess(text.index("| alpha-low | alpha | low | not named | fix |"), text.index("| alpha-low | alpha | low | not named | docs-mechanical |"))
        base = rows(load_tool().generate([FIXTURES / "pass" / "fixture-host-calibration-1"]))
        self.assertEqual({k: v for k, v in r.items() if k[2] != "docs-mechanical"}, base)

    def test_a_gate_cell_with_no_category_is_refused(self):
        folder = self.gate_folder("n", mapping=False)
        # the check refuses it first (rule e), so the CLI writes nothing
        out = self.root / "out.md"
        p = run_tool("--table", str(out), str(folder))
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("pin-category-mapping: scores.json records no category_mapping.gate", p.stdout)
        self.assertFalse(out.exists())
        # and the table refuses it on its own, whatever reports it is handed
        tool = load_tool()
        with self.assertRaises(tool.Refused) as e:
            tool.generate(reports=[tool.CHECK.check_folder(folder)])
        self.assertIn("gate cell of alpha-low, but scores.json names no category_mapping.gate", str(e.exception))
        # the CLI says so and writes nothing, should a report reach it without the check's failure
        def accepted(folders):
            reports = [tool.CHECK.check_folder(f) for f in folders]
            for r in reports:
                r.failures.clear()
            return reports
        tool.CHECK.check_folders = accepted
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tool.main(["--table", str(out), str(folder)])
        self.assertEqual(code, 1)
        self.assertIn("qualification_table: refused: ", buf.getvalue())
        self.assertIn("nothing written", buf.getvalue())
        self.assertFalse(out.exists())


    # sr-policy-7 fix 1 (RP7-1): a gate PASS its observation does not give is refused by the check, so no PASS row
    def test_a_gate_pass_its_observation_does_not_give_is_refused(self):
        for name, gate in (("fail", {"score": False}), ("null-score", {"score": None}), ("null-gate", None)):
            with self.subTest(name):
                folder = self.gate_folder(name)
                obs = json.loads((folder / "observations.json").read_text())
                obs["alpha-low"]["gate"] = None if gate is None else {**obs["alpha-low"]["gate"], **gate}
                (folder / "observations.json").write_text(json.dumps(obs, indent=1) + "\n")
                sync_provenance(folder)
                scores = json.loads((folder / "scores.json").read_text())
                scores["profiles"]["alpha-low"]["gate"]["pass"] = True
                (folder / "scores.json").write_text(json.dumps(scores, indent=1) + "\n")
                out = self.root / f"{name}.md"
                p = run_tool("--table", str(out), str(folder))
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn("scores-derivable: gate:alpha-low", p.stdout)
                self.assertFalse(out.exists())

    # sr-policy-7 fix 2 (Codex review on 351ba8e, P2): a row is one case under one category, never two categories'
    # grades pooled; the same profile's gate is docs-mechanical in run 4 and build-core in run 5, so two rows of 1 of 1
    def kit_run(self, n: int, edit, under: str = "k") -> Path:
        folder = self.root / under / f"r{n}" / f"fixture-host-calibration-{n}"
        shutil.copytree(FIXTURES / "pass" / "fixture-host-calibration-1", folder)
        obs, scores, proto = (json.loads((folder / f).read_text()) for f in ("observations.json", "scores.json", "protocol.json"))
        edit(obs, scores)
        scores["run_id"] = proto["run_id"] = f"run-main-{n}"
        for f, doc in (("observations.json", obs), ("scores.json", scores), ("protocol.json", proto)):
            (folder / f).write_text(json.dumps(doc, indent=1) + "\n")
            sync_provenance(folder)
        return folder

    def test_a_case_whose_category_varies_between_runs_gets_one_row_per_category(self):
        def gate(category):
            def edit(obs, scores):
                obs["alpha-low"]["gate"] = {"score": True, "tier": "T1", "category": category, "gateExit": 0, "committed": True, "commits": 1}
                scores["profiles"]["alpha-low"]["gate"] = {"pass": True, "tier": "T1", "estimate": dict(scores["profiles"]["alpha-low"]["pin"]["estimate"]), "committed": True}
                scores["category_mapping"]["gate"] = category
            return edit

        def pin(category):
            def edit(obs, scores):
                if category is not None:
                    obs["alpha-low"]["pin"]["category"] = category
                    scores["category_mapping"]["pin"] = category
            return edit

        for name, case, four, five in (("gate", "gate", gate("docs-mechanical"), gate("build-core")),
                                       ("pin", "pin", pin(None), pin("build-core"))):
            with self.subTest(name):
                folders = [self.kit_run(4, four, name), self.kit_run(5, five, name)]
                out = self.root / f"{name}.md"
                p = run_tool("--table", str(out), *map(str, folders))
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                r = rows(out.read_text(encoding="utf-8"))
                self.assertFalse([k for k in r if " / " in k[2]], r.keys())
                first = "docs-mechanical" if case == "gate" else "pin-tests"
                a, b = r[("fixture-host", "alpha-low", first)], r[("fixture-host", "alpha-low", "build-core")]
                self.assertEqual((run_column(a, 4), run_column(a, 5), a["passes"]), ("PASS", "-", "1 of 1"))
                self.assertEqual((run_column(b, 4), run_column(b, 5), b["passes"]), ("-", "PASS", "1 of 1"))
                fix = r[("fixture-host", "alpha-low", "fix")]  # a case whose category holds is still one row
                self.assertEqual((run_column(fix, 4), run_column(fix, 5), fix["passes"]), ("PASS", "PASS", "2 of 2"))

if __name__ == "__main__":
    sys.exit(0 if unittest.main(verbosity=2, exit=False).result.wasSuccessful() else 1)
