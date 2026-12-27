#!/usr/bin/env python3
"""tools/check_calibration_evidence.py: the calibration evidence check (docs/proposals/calibration-first-onboarding.md,
Item 4.3).

Hermetic: the kit-run folders are built from the kit's own synthetic fixture (tests/fixtures/calibration/: its journal,
run file, manifest and grades) through the kit's observations.py, and each failing folder under
tests/fixtures/calibration-evidence/ is one edit of the passing one; the committed fixtures are regenerated here and must
match byte for byte. Nothing here calls a provider, reads a credential or needs the network.

usage: test_check_calibration_evidence.py            run the tests
       test_check_calibration_evidence.py --write-fixtures   rewrite tests/fixtures/calibration-evidence/ from the kit
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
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

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "tools" / "check_calibration_evidence.py"
KIT = ROOT / "tools" / "calibration"
KIT_FIX = ROOT / "tests" / "fixtures" / "calibration"
FIXTURES = ROOT / "tests" / "fixtures" / "calibration-evidence"
FOLDER = "fixture-host-calibration-1"

RULES = ("protocol-frozen", "prongs-declared", "scores-derivable", "fewer-prong-pass-flagged", "pin-category-mapping",
         "judging-profile-named", "relayed-chat-statement", "no-secrets-or-bodies", "provenance-recorded")
# one failing fixture per rule: its directory name and the rule it must fail, and nothing else
FAILING = {
    "a-protocol-frozen": "protocol-frozen",
    "b-prongs-declared": "prongs-declared",
    "c-scores-derivable": "scores-derivable",
    "d-fewer-prong-pass-flagged": "fewer-prong-pass-flagged",
    "e-pin-category-mapping": "pin-category-mapping",
    "f-judging-profile-named": "judging-profile-named",
    "g-relayed-chat-statement": "relayed-chat-statement",
    "h-no-secrets-or-bodies": "no-secrets-or-bodies",
    "i-provenance-recorded": "provenance-recorded",
}


def load_check():
    spec = importlib.util.spec_from_file_location("check_calibration_evidence", CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_table():
    spec = importlib.util.spec_from_file_location("qualification_table", CHECK.with_name("qualification_table.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, doc) -> None:
    # the kit's own form (observations.py): indent 1, UTF-8, one trailing LF
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def two_prong_run(tmp: Path) -> tuple[Path, Path]:
    """The kit fixture's protocol and run file under a two-prong classification: the protocol declares holds and
    reachable, and the lens records carry no forbidden field (the run-3 shape, G-2)."""
    protocol = read(KIT_FIX / "protocol.json")
    protocol["classification"]["prongs"] = ["holds", "reachable"]
    run = read(KIT_FIX / "run.json")
    for adj in run["result"]["adjudications"]:
        for lens in adj["lenses"]:
            lens.pop("forbidden", None)
    write(tmp / "protocol-2.json", protocol)
    write(tmp / "run-2.json", run)
    return tmp / "protocol-2.json", tmp / "run-2.json"


def build_kit_folder(out: Path, protocol: Path | None = None, run: Path | None = None, manifest: Path | None = None) -> Path:
    """One kit-run evidence folder: observations.py over the kit fixture, plus the frozen protocol it was built under."""
    protocol = protocol or KIT_FIX / "protocol.json"
    cmd = [sys.executable, str(KIT / "observations.py"), str(KIT_FIX / "journal.jsonl"), str(run or KIT_FIX / "run.json"),
           str(manifest or KIT_FIX / "manifest.json"), str(KIT_FIX / "grades"), str(out), "--protocol", str(protocol)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError(f"observations.py exit {p.returncode}: {p.stderr}")
    shutil.copy(protocol, out / "protocol.json")
    # rule i: the provenance record of the same run (every kit run but run 4's five carries one)
    p = subprocess.run([sys.executable, str(KIT / "provenance.py"), str(run or KIT_FIX / "run.json"), str(KIT_FIX / "journal.jsonl"),
                        str(KIT_FIX / "grades"), str(out), "--run-id", read(protocol)["run_id"]], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError(f"provenance.py exit {p.returncode}: {p.stderr}")
    return out


def edit_json(folder: Path, name: str, fn) -> None:
    doc = read(folder / name)
    fn(doc)
    write(folder / name, doc)
    if name in ("observations.json", "protocol.json", "adjudication.json"):
        sync_provenance(folder)


def sync_provenance(folder: Path) -> None:
    """Keep a fixture folder's provenance record in step with an edit made to test another rule (the run it records is
    the edited one): the protocol's run id, one agent per observed cell and grader usage, three lenses per adjudicated
    cluster, a grade per pin, fix or gate cell. Provenance tests edit provenance.json itself and are not synced."""
    path = folder / "provenance.json"
    if not path.exists():
        return
    doc = read(path)
    try:
        protocol, obs = read(folder / "protocol.json"), read(folder / "observations.json")
    except (OSError, ValueError):
        return
    if isinstance(protocol, dict) and isinstance(protocol.get("run_id"), str):
        doc["run_id"] = protocol["run_id"]
    if not isinstance(obs, dict):
        return
    try:
        adjudication = read(folder / "adjudication.json")
    except (OSError, ValueError):
        adjudication = {}
    judge = next((a["model"] for a in doc["agents"] if a["label"].split(":")[0] in ("grade", "cluster", "lens")), "judge")
    agents = [a for a in doc["agents"] if a["label"].startswith("cluster:")]
    clusters = [c.get("id") for c in (adjudication.get("clusters") or []) if isinstance(c, dict)] if isinstance(adjudication, dict) else []
    agents += [{"label": f"lens:{c}:{lens}", "model": judge, "state": "done", "tokens": None, "durationMs": None, "attempt": 1}
               for c in clusters for lens in ("reproduce", "reachability", "refute")]
    grades = {}
    for profile, o in obs.items():
        if not isinstance(o, dict):
            continue
        for kind, u in (o.get("usage") or {}).items() if isinstance(o.get("usage"), dict) else ():
            if isinstance(u, dict) and isinstance(u.get("label"), str) and u.get("run") in (None, doc["run_id"]):
                agents.append({"label": u["label"], "model": u.get("model"), "state": u.get("state") or "done",
                               "tokens": u.get("tokens"), "durationMs": u.get("ms"), "attempt": 1})
        for case in ("pin", "fix", "gate"):
            t = o.get(case)
            if isinstance(t, dict):
                old = doc["grades"].get(f"{case}-{profile}") or {}
                grades[f"{case}-{profile}"] = {"sha256": old.get("sha256", "0" * 64), "PASS": t.get("score"),
                                               "linksIntact": old.get("linksIntact")}
    doc["agents"] = sorted(agents, key=lambda a: a["label"])
    doc["grades"] = grades
    write(path, doc)


# host-policy-7 (calibration run 4, the lead's FU-1 and FU-2): a task object's category, a gate cell, and a run with no
# review case. The categories the check accepts are the host policy's (hosts/claude-code/host-policy.json), the ones
# hosts/claude-code/route.mjs rate counts under.
def set_category(folder: Path, case: str, category, mapping=True) -> None:
    """Write category on every case task object in observations.json and, unless mapping is False, into
    scores.json category_mapping (mapping may also be a value of its own)."""
    def obs(o):
        for v in o.values():
            if isinstance(v.get(case), dict):
                v[case]["category"] = category
    edit_json(folder, "observations.json", obs)
    if mapping is not False:
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update({case: category if mapping is True else mapping}))


def add_gate(folder: Path, category="docs-mechanical", mapping=True, carried=True) -> None:
    """A graded gate cell for alpha-low, as the kit writes one (K3): the gate task object in observations.json, its
    scores.json cell, and its category_mapping entry. carried False leaves the task object without a category; mapping
    False leaves category_mapping without a gate entry, and any other value is written in place of category."""
    def obs(o):
        o["alpha-low"]["gate"] = {"score": True, "tier": "T1", **({"category": category} if carried else {}), "gateExit": 0,
                                  "invariantsIntact": {"data/ledger.txt": True}, "requiredPresent": {"out/summary.md": True},
                                  "committed": True, "commits": 1}
    edit_json(folder, "observations.json", obs)

    def scores(s):
        s["profiles"]["alpha-low"]["gate"] = {"pass": True, "tier": "T1", "estimate": dict(s["profiles"]["alpha-low"]["pin"]["estimate"]), "committed": True}
        if mapping is not False:
            s["category_mapping"]["gate"] = category if mapping is True else mapping
    edit_json(folder, "scores.json", scores)


def drop_review(folder: Path, judging_profile=None) -> None:
    """The passing folder as a run with no review case: the protocol's review case and review-only profile gone, no
    review cell in observations.json or scores.json, and judging_profile set (null by default)."""
    def proto(p):
        p["cases"] = [c for c in p["cases"] if c.get("id") != "review"]
        p["review_only_profiles"] = []
        p["judging_profile"] = judging_profile
    edit_json(folder, "protocol.json", proto)

    def obs(o):
        o.pop("beta-max", None)
        for v in o.values():
            v["review"] = None
            v["review-grade"] = None
    edit_json(folder, "observations.json", obs)

    def scores(s):
        s["profiles"].pop("beta-max", None)
        for v in s["profiles"].values():
            v.pop("review", None)
        s["totals"]["cells"].pop("review", None)
        s["category_mapping"].pop("review", None)
    edit_json(folder, "scores.json", scores)


def build_fixtures(dest: Path) -> None:
    """Every fixture folder: pass/, and one per rule a-i, each the passing folder with one edit (d: the passing folder
    built under two prongs, with the kit's would-fail flag taken away)."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (dest / "pass" / FOLDER).mkdir(parents=True)
        build_kit_folder(dest / "pass" / FOLDER)
        for name in FAILING:
            shutil.copytree(dest / "pass" / FOLDER, dest / name / FOLDER)
        f = lambda name: dest / name / FOLDER  # noqa: E731
        edit_json(f("a-protocol-frozen"), "protocol.json", lambda p: p.update(run_id=None))
        edit_json(f("b-prongs-declared"), "protocol.json", lambda p: p["classification"].update(prongs=["holds", "reachable"]))
        edit_json(f("c-scores-derivable"), "scores.json", lambda s: s["profiles"]["alpha-low"]["pin"].update({"pass": False}))
        # d: built under two prongs, where the kit flags the PASS; the flag and the three-prong count are then removed
        shutil.rmtree(f("d-fewer-prong-pass-flagged"))
        protocol2, run2 = two_prong_run(tmp)
        f("d-fewer-prong-pass-flagged").mkdir(parents=True)
        build_kit_folder(f("d-fewer-prong-pass-flagged"), protocol2, run2)

        def unflag(s):
            review = s["profiles"]["beta-max"]["review"]
            review["would_fail_under_three_prong"] = False
            for k in ("three_prong_false_blocking", "three_prong_note"):
                review.pop(k, None)
            s["totals"]["cells"]["review"] = "1 of 1 PASS"
        edit_json(f("d-fewer-prong-pass-flagged"), "scores.json", unflag)
        edit_json(f("e-pin-category-mapping"), "scores.json", lambda s: s["category_mapping"].update(pin="build-tests"))
        edit_json(f("f-judging-profile-named"), "protocol.json", lambda p: p["judging_profile"].update(qualification=None, limitation=None))
        edit_json(f("g-relayed-chat-statement"), "protocol.json", lambda p: p["relayed_operator_text"].update(statement=""))
        (f("h-no-secrets-or-bodies") / "journal.jsonl").write_text('{"type": "launched"}\n', encoding="utf-8", newline="\n")
        # i: a kit run that is not one of run 4's five, without its provenance record
        (f("i-provenance-recorded") / "provenance.json").unlink()


def tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def run_check(*folders: Path, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), *map(str, folders)], capture_output=True, text=True, timeout=120, cwd=cwd)


def lines(out: str, kind: str) -> list[str]:
    return [ln for ln in out.splitlines() if ln.startswith(kind + " ")]


def rule_of(line: str) -> str:
    # "FAIL <folder> <rule>: <text>"
    return line.split(" ", 2)[2].split(":", 1)[0]


class Fixtures(unittest.TestCase):
    def test_the_committed_fixtures_are_the_kit_built_ones(self):
        with tempfile.TemporaryDirectory() as d:
            build_fixtures(Path(d))
            self.assertEqual(sorted(tree(FIXTURES)), sorted(tree(Path(d))), "rerun with --write-fixtures")
            self.assertEqual(tree(FIXTURES), tree(Path(d)), "rerun with --write-fixtures")

    def test_one_failing_fixture_per_rule(self):
        self.assertEqual(sorted(FAILING.values()), sorted(RULES))
        self.assertEqual(sorted(p.name for p in FIXTURES.iterdir() if p.is_dir()), sorted(["pass", *FAILING]))


class KitRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def copy_pass(self, name: str = "x") -> Path:
        out = self.root / name / FOLDER
        shutil.copytree(FIXTURES / "pass" / FOLDER, out)
        return out

    def assert_fails_only(self, folder: Path, rule: str) -> list[str]:
        p = run_check(folder)
        fails = lines(p.stdout, "FAIL")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(fails, p.stdout)
        self.assertEqual({rule_of(ln) for ln in fails}, {rule}, p.stdout)
        self.assertEqual(lines(p.stdout, "LIMIT"), [], p.stdout)
        return fails

    def test_the_passing_folder_passes_with_no_limitation(self):
        p = run_check(FIXTURES / "pass" / FOLDER)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(lines(p.stdout, "FAIL") + lines(p.stdout, "LIMIT"), [], p.stdout)

    def test_each_failing_fixture_fails_its_rule_and_nothing_else(self):
        for name, rule in FAILING.items():
            with self.subTest(name):
                fails = self.assert_fails_only(FIXTURES / name / FOLDER, rule)
                folder = (FIXTURES / name / FOLDER).relative_to(ROOT).as_posix()
                for ln in fails:
                    self.assertTrue(ln.startswith(f"FAIL {folder} {rule}: "), ln)

    def test_a_key_shaped_string_fails_the_secrets_rule(self):
        folder = self.copy_pass()
        key = "sk-" + "ant-" + "a1B2c3D4" * 4  # written by concatenation: no literal for check_secrets to find here
        (folder / "notes.md").write_text(f"left behind: {key}\n", encoding="utf-8")
        fails = self.assert_fails_only(folder, "no-secrets-or-bodies")
        self.assertIn("notes.md", fails[0])
        self.assertNotIn(key, "\n".join(fails))  # the hit names the file and the pattern, never the value

    def test_a_folder_that_cannot_be_listed_fails(self):
        # it was passed over: what it holds was neither scanned nor, below docs/evidence, found
        check = load_check()
        folder, root = self.copy_pass(), self.root / "all"
        (folder / "shut").mkdir()
        day = root / "docs" / "evidence" / "2026-01-01"
        (day / "claude-code-calibration-4").mkdir(parents=True)

        def refused(real):
            def listing(path="."):
                if os.fspath(path) in (str(folder / "shut"), str(day)):
                    raise PermissionError(13, "Permission denied", os.fspath(path))
                return real(path)
            return listing
        with mock.patch.object(os, "scandir", refused(os.scandir)), mock.patch.object(os, "listdir", refused(os.listdir)):
            fails = check.check_folder(folder).failures
            found = check.discover(root)
            unread = check.check_folder(day).failures
        self.assertEqual([rule for rule, _ in fails], ["no-secrets-or-bodies"], fails)
        self.assertRegex(fails[0][1], "shut cannot be listed .Permission denied.: what it holds was not scanned")
        self.assertIn(day, found)
        self.assertTrue(any("cannot be listed" in text for _, text in unread), unread)

    def test_what_cannot_be_entered_fails_its_own_folder_and_no_other(self):
        """Break test of 4928ed5b: is_file() raised PermissionError for a day of mode 000, and no folder's verdict was
        printed. Each case beside a run with a real failure; the mock refuses to list, to enter and to open."""
        check, table = load_check(), load_table()
        for case in ("day", "folder", "inside", "loop"):
            root = self.root / case
            ev = root / "docs" / "evidence"
            broken = ev / "2026-01-01" / "fixture-host-calibration-2"
            broken.mkdir(parents=True)
            shut = {"day": ev / "2026-01-02", "folder": ev / "2026-01-02" / FOLDER, "loop": ev / "2026-01-02",
                    "inside": ev / "2026-01-02" / FOLDER / "shut"}[case]
            if case == "loop":
                try:
                    shut.symlink_to(shut)
                except OSError as e:    # Windows without the right to make one
                    self.skipTest(f"no link can be made here: {e}")
            else:
                shutil.copytree(FIXTURES / "pass" / FOLDER, ev / "2026-01-02" / FOLDER)
                shut.mkdir(exist_ok=True)
                (shut / "note.md").write_text("x\n", encoding="utf-8")

            def refused(real, itself):
                def call(path=".", *a, **k):
                    at = os.fspath(path) if not isinstance(path, int) else ""
                    if at.startswith(str(shut) + os.sep) or (itself and at == str(shut)):
                        raise PermissionError(13, "Permission denied", at)
                    return real(path, *a, **k)
                return call
            out = io.StringIO()
            with self.subTest(case), contextlib.ExitStack() as on:
                if case != "loop":
                    for name, itself in (("stat", False), ("lstat", False), ("open", True), ("scandir", True), ("listdir", True)):
                        on.enter_context(mock.patch.object(os, name, refused(getattr(os, name), itself)))
                on.enter_context(contextlib.redirect_stdout(out))
                find = check.discover
                on.enter_context(mock.patch.object(check, "discover", lambda: find(root)))
                on.enter_context(mock.patch.object(table.CHECK, "discover", lambda: find(root)))
                self.assertEqual(check.main([]), 1)
                self.assertIn(f"FAIL {broken.as_posix()} protocol-frozen: protocol.json is missing", out.getvalue())
                self.assertRegex(out.getvalue(), rf"FAIL [^\n]*{re.escape(shut.name)}[^\n]*cannot be ")
                self.assertRegex(out.getvalue().splitlines()[-1], r"^check_calibration_evidence: \d folder.s., \d+ failure")
                self.assertEqual(table.main(["--check"]), 1)
                self.assertIn("qualification_table: refused: the evidence check fails", out.getvalue())

    @unittest.skipIf(sys.platform == "win32", "Windows allows no such name")
    def test_a_line_break_in_a_path_forges_no_line(self):
        check, out = load_check(), io.StringIO()
        folder = self.root / "x\nFAIL forged\x1b[2K" / FOLDER
        folder.mkdir(parents=True)
        with contextlib.redirect_stdout(out):
            self.assertEqual(check.main([str(folder)]), 1)
        self.assertNotIn("\nFAIL forged", out.getvalue())
        self.assertIn("x\\nFAIL forged\\x1b[2K", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(load_table().main([str(folder)]), 1)
        self.assertNotIn("\nFAIL forged", out.getvalue())
        self.assertIn("x\\nFAIL forged\\x1b[2K", out.getvalue())

    @unittest.skipUnless(sys.platform.startswith("linux"), "names of any bytes, and an ASCII C locale")
    def test_a_name_the_locale_cannot_decode_loses_no_line_and_forges_none(self):
        """A strict stdout raised UnicodeEncodeError; under LC_ALL=C the bytes of U+2028 and U+0085 went out as they are.
        The bytes of any other character still do."""
        folder = self.copy_pass()
        key = "sk-" + "ant-" + "a1B2c3D4" * 4
        for name in (b"a\xe9.md", "b\u2028FAIL.md".encode(), "c\x85FAIL.md".encode(), b"d\x85FAIL.md", "e\u00e9.md".encode()):
            (Path(os.fsdecode(os.fsencode(folder) + b"/" + name))).write_text(key, encoding="utf-8")
        ascii_locale = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
        for extra in ({"PYTHONIOENCODING": "utf-8:strict"}, ascii_locale, {**ascii_locale, "PYTHONIOENCODING": "utf-8:strict"}):
            for tool in (CHECK, CHECK.with_name("qualification_table.py")):
                with self.subTest(tool=tool.name, **extra):
                    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
                    p = subprocess.run([sys.executable, str(tool), str(folder)], capture_output=True, env={**env, **extra}, timeout=120)
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertEqual(p.stderr, b"")
                    self.assertEqual(sum(ln.startswith(b"FAIL ") for ln in p.stdout.split(b"\n")), 5, p.stdout)
                    for raw in (b"\xe2\x80\xa8", b"\xc2\x85", b"d\x85"):
                        self.assertNotIn(raw, p.stdout)
                    if extra is ascii_locale:
                        self.assertIn("e\u00e9.md".encode(), p.stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"), "names of any bytes, and an ASCII C locale")
    def test_a_name_in_another_script_stays_readable_in_an_ascii_locale(self):
        """Review of e89dd88e: each byte 0x80-0x9F of a Cyrillic or Persian name was escaped, though it is part of a letter."""
        hello, persian = "\u041f\u0440\u0438\u0432\u0435\u0442".encode(), "\u067e\u0631\u0648\u0646\u062f\u0647".encode()
        cases = ((hello, hello), (persian, persian), ("\u00c0".encode(), "\u00c0".encode()),
                 ("\U0001f600".encode(), "\U0001f600".encode()),
                 (hello + "\u2028".encode() + persian, hello + b"\\udce2\\udc80\\udca8" + persian),
                 (hello + b"\xc2\x85" + hello, hello + b"\\udcc2\\udc85" + hello),
                 (hello + b"\xd1", hello + b"\xd1"),                   # cut off after a lead byte
                 (b"a\xf0\x9f\x98", b"a\xf0\\udc9f\\udc98"),          # and within a character of four
                 (hello + b"\x85x", hello + b"\\udc85x"), (b"r\xe9po", b"r\xe9po"))
        env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
        env.update({"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"})
        for name, want in cases:
            home = Path(os.fsdecode(os.fsencode(self.root) + b"/" + name))
            store = home / ".config" / "freebuff-desktop" / "projects" / "p1"
            store.mkdir(parents=True)
            (store / "desktop-v2.db").write_text("ghp_" + "a1B2c3D4e5" * 4, encoding="utf-8")
            app, state = store.parent.parent, self.root / "s.json"
            state.unlink(missing_ok=True)
            for tool, args in (("check_calibration_evidence.py", [home]), ("qualification_table.py", [home]),
                               ("watch_app_db_secrets.py", ["--max-scans", "1", "--debounce", "0", "--db-dir", app, "--state", state,
                                                             "--baseline", self.root / "none.json"])):
                with self.subTest(tool=tool, name=name):
                    p = subprocess.run([sys.executable, str(ROOT / "tools" / tool), *map(str, args)], capture_output=True, env=env, timeout=120)
                    self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                    self.assertIn(b"/" + want + (b"/.config/freebuff-desktop (desktop" if "watch" in tool else b" "), p.stdout)

    def test_a_binary_file_is_not_scanned_as_text(self):
        # an image's bytes are not UTF-8: scanned as text it would fail closed as unscannable
        folder = self.copy_pass()
        (folder / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)))
        p = run_check(folder)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(lines(p.stdout, "FAIL"), [], p.stdout)

    def test_prompt_bodies_and_transcripts_fail_the_secrets_rule(self):
        # F5: the names in any case (a case-insensitive filesystem holds them under the same name)
        for i, name in enumerate(("grader.prompt.md", "transcript-1.txt", "journal.jsonl", "Review.PROMPT.md", "Transcript.txt", "JOURNAL.JSONL")):
            with self.subTest(name):
                folder = self.copy_pass(str(i))  # numbered: there journal.jsonl and JOURNAL.JSONL would be one folder
                (folder / name).write_text("text\n", encoding="utf-8")
                fails = self.assert_fails_only(folder, "no-secrets-or-bodies")
                self.assertIn(name, fails[0])

    def test_a_two_prong_run_that_flags_but_counts_the_pass_fails_the_flag_rule(self):
        protocol2, run2 = two_prong_run(self.root)
        folder = self.root / "two" / FOLDER
        folder.mkdir(parents=True)
        build_kit_folder(folder, protocol2, run2)
        self.assertEqual(run_check(folder).returncode, 0)  # as the kit builds it: flagged, and the count excludes it
        edit_json(folder, "scores.json", lambda s: s["totals"]["cells"].update(review="1 of 1 PASS"))
        fails = self.assert_fails_only(folder, "fewer-prong-pass-flagged")
        self.assertIn("1 of 1 PASS", fails[0])

    def test_declared_prongs_must_equal_the_lens_schema_even_when_the_folder_agrees_with_itself(self):
        folder = self.copy_pass()
        two = ["holds", "reachable"]
        edit_json(folder, "protocol.json", lambda p: p["classification"].update(prongs=two))
        edit_json(folder, "adjudication.json", lambda a: a.update({"declared-prongs": two}))
        edit_json(folder, "scores.json", lambda s: s["adjudication_schema"].update(prongs_in_classification=two))
        fails = self.assert_fails_only(folder, "prongs-declared")
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("lens schema carries holds, reachable, forbidden", fails[0])

    def test_a_flag_on_a_review_that_passes_on_every_prong_fails_the_flag_rule(self):
        folder = self.copy_pass()
        edit_json(folder, "scores.json", lambda s: s["profiles"]["beta-max"]["review"].update(would_fail_under_three_prong=True))
        fails = self.assert_fails_only(folder, "fewer-prong-pass-flagged")
        # the guard's own message: the stated-count check fires under the same rule and would mask its removal
        self.assertIn("review:beta-max carries would_fail_under_three_prong: true, yet it passes under all three prongs", "\n".join(fails))

    def test_a_flag_on_a_review_that_is_not_a_pass_fails_the_flag_rule(self):
        folder = self.copy_pass()
        edit_json(folder, "scores.json", lambda s: s["profiles"]["beta-max"]["review"].update(result="FAIL", would_fail_under_three_prong=True, **{"pass": False}))
        fails = [ln for ln in lines(run_check(folder).stdout, "FAIL") if rule_of(ln) == "fewer-prong-pass-flagged"]
        self.assertIn("review:beta-max carries would_fail_under_three_prong: true on a 'FAIL', not a PASS", "\n".join(fails))

    def test_declared_prongs_must_be_a_list_of_the_classifications_prongs(self):
        for bad in (["holds", "bogus"], [], "holds"):
            with self.subTest(bad):
                folder = self.copy_pass("p" + str(len(str(bad))))
                edit_json(folder, "protocol.json", lambda p, bad=bad: p["classification"].update(prongs=bad))
                fails = self.assert_fails_only(folder, "prongs-declared")
                self.assertIn(f"classification.prongs {bad!r} is not a list of the classification's prongs", "\n".join(fails))

    def test_a_review_result_the_declared_prongs_do_not_give_fails_derivable(self):
        folder = self.copy_pass()
        # one lens fewer voting on all three prongs: C-1 is not real, so R-3 blocks and the review is not a PASS
        edit_json(folder, "adjudication.json", lambda a: a["clusters"][0]["lenses"][1].update(forbidden=False))
        fails = self.assert_fails_only(folder, "scores-derivable")
        self.assertIn("review:beta-max", "\n".join(fails))

    # ---- FU-1: rule e reads the task object's category (pin, fix, gate) where the host policy defines it ----
    def assert_passes(self, folder: Path) -> None:
        p = run_check(folder)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(lines(p.stdout, "FAIL") + lines(p.stdout, "LIMIT"), [], p.stdout)

    def test_fu1_a_pin_cell_whose_task_object_carries_a_policy_category_passes(self):
        for category in ("build-tests", "build-core", "pin-tests"):
            with self.subTest(category):
                folder = self.copy_pass(f"p-{category}")
                set_category(folder, "pin", category)
                self.assert_passes(folder)

    def test_fu1_fix_and_gate_cells_whose_task_objects_carry_a_policy_category_pass(self):
        folder = self.copy_pass("fix")
        set_category(folder, "fix", "build-core")
        self.assert_passes(folder)
        for category in ("docs-mechanical", "build-tests"):
            with self.subTest(category):
                folder = self.copy_pass(f"gate-{category}")
                add_gate(folder, category)
                self.assert_passes(folder)

    def test_fu1_a_category_the_host_policy_does_not_define_fails_rule_e(self):
        for case in ("pin", "fix", "gate"):
            with self.subTest(case):
                folder = self.copy_pass(f"u-{case}")
                add_gate(folder) if case == "gate" else None
                set_category(folder, case, "astrology")
                fails = self.assert_fails_only(folder, "pin-category-mapping")
                self.assertIn(f"category_mapping.{case} is 'astrology', which the host policy (hosts/claude-code/host-policy.json) does not define", "\n".join(fails))

    def test_fu1_a_mapping_its_task_objects_do_not_carry_fails_rule_e(self):
        # the protocol's label is not the mapping: the e fixture's build-tests mapping over pin-tests task objects
        fails = self.assert_fails_only(FIXTURES / "e-pin-category-mapping" / FOLDER, "pin-category-mapping")
        self.assertIn("category_mapping.pin is 'build-tests', but the pin task object of alpha-low in observations.json carries 'pin-tests'", "\n".join(fails))
        for case, mapped, carried in (("fix", "build-core", "fix"), ("gate", "docs-mechanical", "build-core"), ("pin", "pin-tests", "build-tests")):
            with self.subTest(case):
                folder = self.copy_pass(f"d-{case}")
                if case == "gate":
                    add_gate(folder, carried, mapping=mapped)
                else:
                    set_category(folder, case, carried, mapping=mapped)
                fails = self.assert_fails_only(folder, "pin-category-mapping")
                self.assertIn(f"category_mapping.{case} is {mapped!r}, but the {case} task object of alpha-low in observations.json carries {carried!r}", "\n".join(fails))

    def test_fu1_a_policy_category_no_task_object_carries_fails_rule_e(self):
        # a mapping away from the fixed one stands on the task objects, never on the label alone
        folder = self.copy_pass("bare-fix")
        edit_json(folder, "observations.json", lambda o: o["alpha-low"]["fix"].pop("category"))
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(fix="build-core"))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.fix is 'build-core', but the fix task object of alpha-low in observations.json carries no category", "\n".join(fails))
        folder = self.copy_pass("bare-gate")
        add_gate(folder, carried=False)
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.gate is 'docs-mechanical', but the gate task object of alpha-low in observations.json carries no category", "\n".join(fails))

    def test_fu1_a_gate_cell_with_no_category_mapping_fails_rule_e(self):
        folder = self.copy_pass("nogate")
        add_gate(folder, mapping=False)
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("scores.json records no category_mapping.gate: a gate case has no fixed mapping, so it names its category", "\n".join(fails))

    def test_fu1_a_mapping_that_is_not_a_name_fails_rule_e(self):
        for case, value in (("fix", 7), ("gate", None), ("pin", ["build-tests"])):
            with self.subTest(case):
                folder = self.copy_pass(f"n-{case}")
                if case == "gate":
                    add_gate(folder, mapping=value)
                else:
                    edit_json(folder, "scores.json", lambda s, c=case, v=value: s["category_mapping"].update({c: v}))
                fails = self.assert_fails_only(folder, "pin-category-mapping")
                self.assertIn(f"category_mapping.{case} is {value!r}, not a category name", "\n".join(fails))

    def test_fu1_a_host_policy_that_cannot_be_read_fails_rule_e_instead_of_accepting_or_refusing_the_category(self):
        check = load_check()
        folder = self.copy_pass("policy")
        set_category(folder, "pin", "build-tests")
        check.POLICY = self.root / "missing" / "host-policy.json"
        r = check.check_folder(folder)
        self.assertEqual(r.failures, [("pin-category-mapping", f"the host policy ({check.POLICY.as_posix()}) cannot be read (FileNotFoundError), so a task object's category cannot be checked")])
        check.POLICY = self.root / "flat.json"
        check.POLICY.write_text('{"categories": ["build-tests"]}', encoding="utf-8")
        r = check.check_folder(folder)
        self.assertEqual(r.failures, [("pin-category-mapping", f"the host policy ({check.POLICY.as_posix()}) has no categories object, so a task object's category cannot be checked")])
        # the fixed mapping needs no policy
        r = check.check_folder(self.copy_pass("fixed"))
        self.assertEqual(r.failures, [])

    # ---- sr-policy-7 fix 1 (RP7-1): a gate cell is derived from its observation, as pin and fix are ----
    def test_rp7_1_a_gate_score_its_observation_does_not_give_fails_derivable(self):
        cases = (
            ("obs FAIL", {"score": False}, "gate:alpha-low scores pass True; observations.json gives False"),
            ("obs ungraded", {"score": None, "ungraded": "no grade file gate-alpha-low.json"}, "gate:alpha-low scores pass True; observations.json gives False"),
            ("obs null", None, "gate:alpha-low is in scores.json only"),
            ("obs not an object", True, "gate:alpha-low in observations.json is not an object"),
        )
        for name, gate, message in cases:
            with self.subTest(name):
                folder = self.copy_pass(name.replace(" ", "-"))
                add_gate(folder)
                edit_json(folder, "observations.json", lambda o, g=gate: o["alpha-low"].update(
                    gate=None if g is None else g if not isinstance(g, dict) else {**o["alpha-low"]["gate"], **g}))
                fails = self.assert_fails_only(folder, "scores-derivable")
                self.assertIn(message, "\n".join(fails))
        # a gate observation that scores.json does not grade, and a scores cell that is not an object
        folder = self.copy_pass("obs-only")
        add_gate(folder)
        edit_json(folder, "scores.json", lambda s: s["profiles"]["alpha-low"].pop("gate"))
        fails = [ln for ln in lines(run_check(folder).stdout, "FAIL") if rule_of(ln) == "scores-derivable"]
        self.assertIn("gate:alpha-low is in observations.json only", "\n".join(fails))
        # the consistent FAIL passes
        folder = self.copy_pass("both-fail")
        add_gate(folder)
        edit_json(folder, "observations.json", lambda o: o["alpha-low"]["gate"].update(score=False))
        edit_json(folder, "scores.json", lambda s: s["profiles"]["alpha-low"]["gate"].update({"pass": False}))
        self.assert_passes(folder)

    # ---- RP7-2: a kit manifest that names no pin or fix category keeps the fixed mapping (observations.py writes null) ----
    def test_rp7_2_a_manifest_with_no_pin_or_fix_category_passes_rule_e_under_the_fixed_mapping(self):
        for case in ("fix", "pin", "review"):
            with self.subTest(case):
                m = read(KIT_FIX / "manifest.json")
                del m["cases"][case]["category"]
                write(self.root / f"manifest-{case}.json", m)
                folder = build_kit_folder(self.root / f"nocat-{case}" / FOLDER, manifest=self.root / f"manifest-{case}.json")
                self.assertIsNone(read(folder / "scores.json")["category_mapping"][case])
                self.assert_passes(folder)
        # null with a task object that carries a category is the disagreement it always was
        folder = self.copy_pass("null-carried")
        set_category(folder, "fix", "build-core", mapping=None)
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.fix is None, but the fix task object of alpha-low in observations.json carries 'build-core'", "\n".join(fails))

    # ---- outside-scope note: rule e holds category_mapping.review as it holds the others ----
    def test_rp7_review_mapping_is_checked_like_the_others(self):
        # the kit writes the review's category on review-grade ('review' in the fixture); a mapping it does not carry fails
        folder = self.copy_pass("banana")
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="banana"))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 'banana', but the review task object of beta-max in observations.json carries 'review'", "\n".join(fails))
        bare = lambda o: [v["review-grade"].pop("category", None) for v in o.values() if isinstance(v.get("review-grade"), dict)]  # noqa: E731
        folder = self.copy_pass("banana-bare")
        edit_json(folder, "observations.json", bare)
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="banana"))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 'banana', which the host policy (hosts/claude-code/host-policy.json) does not define", "\n".join(fails))
        folder = self.copy_pass("review-bare")
        edit_json(folder, "observations.json", bare)
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="build-core"))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 'build-core', but the review task object of beta-max in observations.json carries no category", "\n".join(fails))
        folder = self.copy_pass("review-carried")
        set_category(folder, "review-grade", "build-core", mapping=False)
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="build-core"))
        self.assert_passes(folder)
        folder = self.copy_pass("review-7")
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review=7))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 7, not a category name", "\n".join(fails))

    # sr-policy-7 fix 2 (Codex review on 351ba8e, P2): the review's category is resolved as route.mjs rate resolves it,
    # review-grade's first and the candidate's review object's when review-grade carries none
    def test_the_review_category_is_resolved_with_the_routers_precedence(self):
        def on_review(category, grade_too):
            def obs(o):
                for v in o.values():
                    if isinstance(v.get("review-grade"), dict):
                        if not grade_too:
                            v["review-grade"].pop("category", None)
                        v["review"] = {**(v["review"] if isinstance(v.get("review"), dict) else {}), "category": category}
            return obs
        # review-grade carries none, so rate counts the review object's build-core: the fixed mapping is not it
        folder = self.copy_pass("review-fallback")
        edit_json(folder, "observations.json", on_review("build-core", grade_too=False))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 'review', but the review task object of beta-max in observations.json carries 'build-core'", "\n".join(fails))
        # the mapping that names it passes, as rate counts it
        folder = self.copy_pass("review-fallback-mapped")
        edit_json(folder, "observations.json", on_review("build-core", grade_too=False))
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="build-core"))
        self.assert_passes(folder)
        # review-grade's category wins when both carry one, as in rate
        folder = self.copy_pass("review-both")
        edit_json(folder, "observations.json", on_review("build-core", grade_too=True))
        self.assert_passes(folder)
        folder = self.copy_pass("review-both-mapped")
        edit_json(folder, "observations.json", on_review("build-core", grade_too=True))
        edit_json(folder, "scores.json", lambda s: s["category_mapping"].update(review="build-core"))
        fails = self.assert_fails_only(folder, "pin-category-mapping")
        self.assertIn("category_mapping.review is 'build-core', but the review task object of beta-max in observations.json carries 'review'", "\n".join(fails))

    # ---- FU-2: rule f accepts judging_profile: null for a run with no review case ----
    def test_fu2_a_null_judging_profile_passes_when_the_run_has_no_review_case(self):
        folder = self.copy_pass("noreview")
        drop_review(folder)
        self.assert_passes(folder)

    def test_fu2_a_null_judging_profile_fails_rule_f_when_there_is_a_review_case(self):
        folder = self.copy_pass("nullwithreview")
        edit_json(folder, "protocol.json", lambda p: p.update(judging_profile=None))
        fails = self.assert_fails_only(folder, "judging-profile-named")
        self.assertIn("judging_profile is null, but the protocol has a review case: its grader, clustering and lenses need one (Item 3.3)", "\n".join(fails))
        # a review cell graded in scores.json is a review case too, whatever the protocol's case list says
        folder = self.copy_pass("nullwithcell")
        edit_json(folder, "protocol.json", lambda p: p.update(judging_profile=None, cases=[c for c in p["cases"] if c.get("id") != "review"]))
        fails = [ln for ln in lines(run_check(folder).stdout, "FAIL") if rule_of(ln) == "judging-profile-named"]
        self.assertIn("judging_profile is null, but scores.json grades a review cell (beta-max): its grader, clustering and lenses need one (Item 3.3)", "\n".join(fails))

    def test_fu2_an_absent_judging_profile_still_fails_rule_f_without_a_review_case(self):
        folder = self.copy_pass("absent")
        drop_review(folder)
        edit_json(folder, "protocol.json", lambda p: p.pop("judging_profile"))
        fails = self.assert_fails_only(folder, "judging-profile-named")
        self.assertIn("the protocol names no judging_profile", "\n".join(fails))

    def test_the_bootstrap_judge_passes_with_its_limitation(self):
        folder = self.copy_pass()
        line = "judging profile not independently qualified, host-declared by the lead"
        edit_json(folder, "protocol.json", lambda p: p["judging_profile"].update(qualification=None, limitation=line))
        p = run_check(folder)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual([rule_of(ln) for ln in lines(p.stdout, "LIMIT")], ["judging-profile-named"])
        self.assertIn(line, p.stdout)
        edit_json(folder, "protocol.json", lambda p: p["judging_profile"].update(limitation="judged by the lead"))
        self.assert_fails_only(folder, "judging-profile-named")

    def test_relayed_text_is_verbatim_text_or_null_with_the_statement(self):
        folder = self.copy_pass()
        edit_json(folder, "protocol.json", lambda p: p["relayed_operator_text"].update(
            text="focus on the router for now", statement="the harness relays this operator text into every worker; the candidate preamble reconciles it"))
        self.assertEqual(run_check(folder).returncode, 0)
        for bad in ({"text": ""}, {"text": 7}, {"statement": None}, {"statement": "  "}):  # a {{placeholder}} is rule a's
            with self.subTest(bad):
                edit_json(folder, "protocol.json", lambda p, bad=bad: p["relayed_operator_text"].update(bad))
                self.assert_fails_only(folder, "relayed-chat-statement")
                edit_json(folder, "protocol.json", lambda p: p.update(relayed_operator_text=read(FIXTURES / "pass" / FOLDER / "protocol.json")["relayed_operator_text"]))
        edit_json(folder, "protocol.json", lambda p: p.pop("relayed_operator_text"))
        self.assert_fails_only(folder, "relayed-chat-statement")  # still a kit run: the other kit keys are there

    def test_the_judging_profile_names_its_key_model_and_effort(self):
        for k in ("key", "model", "effort"):
            with self.subTest(k):
                folder = self.copy_pass("j-" + k)
                edit_json(folder, "protocol.json", lambda p, k=k: p["judging_profile"].update({k: ""}))
                fails = self.assert_fails_only(folder, "judging-profile-named")
                self.assertIn(f"judging_profile.{k} not named", "\n".join(fails))

    def test_a_missing_judging_profile_in_a_kit_run_fails_its_rule(self):
        folder = self.copy_pass()
        edit_json(folder, "protocol.json", lambda p: p.pop("judging_profile"))
        self.assert_fails_only(folder, "judging-profile-named")

    def test_protocol_freeze_failures(self):
        cases = [
            (lambda p: p.update(status="draft"), "status"),
            (lambda p: p.update(schema_version=0), "schema_version"),
            (lambda p: p.update(frozen_at="{{ISO-8601 UTC time of the freeze commit}}"), "placeholder"),
            (lambda p: p.update(frozen_at=None), "frozen_at is not recorded"),
            (lambda p: p["accounting"]["rates_per_mtok"].update({"{{model alias}}": {}}), "placeholder"),
            (lambda p: p.update(run_id="run-other"), "run-other"),
        ]
        for fn, needle in cases:
            with self.subTest(needle):
                folder = self.copy_pass(f"f{cases.index((fn, needle))}")  # no space: a line's folder is one word
                edit_json(folder, "protocol.json", fn)
                fails = self.assert_fails_only(folder, "protocol-frozen")
                self.assertIn(needle, "\n".join(fails))
        folder = self.copy_pass("complete")
        edit_json(folder, "protocol.json", lambda p: p.update(status="run complete; results in observations.json, scores.json, results-table.md and clusters.md; see amendments"))
        self.assertEqual(run_check(folder).returncode, 0)

    def test_status_is_one_of_the_templates_two_values_exactly(self):
        # F4: the template offers "frozen" and one run-complete line; a status that only begins like one is neither
        template = read(KIT / "protocol.template.json")["status"].strip("{}")
        frozen, complete = template.split(" | ")
        for status in (frozen, complete):
            with self.subTest(status):
                folder = self.copy_pass("ok" + str(len(status)))
                edit_json(folder, "protocol.json", lambda p, status=status: p.update(status=status))
                self.assertEqual(run_check(folder).returncode, 0)
        for i, status in enumerate(("run complete; but never frozen", "run complete", "frozen ", "Frozen", complete + " and more")):
            with self.subTest(status):
                folder = self.copy_pass(f"st{i}")
                edit_json(folder, "protocol.json", lambda p, status=status: p.update(status=status))
                fails = self.assert_fails_only(folder, "protocol-frozen")
                self.assertIn(f"status {status!r} is not one of the template's two values", fails[0])

    def test_scores_that_disagree_with_the_records_fail(self):
        cases = [
            ("scores.json", lambda s: s["profiles"]["beta-max"]["review"].update(result="PARTIAL", **{"pass": False}), "scores-derivable"),
            ("scores.json", lambda s: s["profiles"].pop("alpha-low"), "scores-derivable"),
            ("observations.json", lambda o: o["alpha-low"]["fix"].update(score=False), "scores-derivable"),
            ("scores.json", lambda s: s["adjudication_schema"].update(prongs_in_lens_schema=["holds"]), "prongs-declared"),
            ("adjudication.json", lambda a: a.update({"declared-prongs": ["holds", "reachable"]}), "prongs-declared"),
            ("scores.json", lambda s: s.pop("category_mapping"), "pin-category-mapping"),
        ]
        for i, (name, fn, rule) in enumerate(cases):
            with self.subTest(i=i, rule=rule):
                folder = self.copy_pass(f"s{i}")
                edit_json(folder, name, fn)
                self.assert_fails_only(folder, rule)

    def test_each_kit_guard_fails_with_its_own_message(self):
        # one edit per guard, asserting that guard's own line: a sibling under the same rule cannot mask its removal
        def others(fn):
            return lambda o: [fn(x) for x in o["beta-max"]["review-grade"]["others"]]
        cases = [
            ("scores.json", lambda s: s.pop("adjudication_schema"), "prongs-declared", "scores.json carries no adjudication_schema"),
            ("scores.json", lambda s: s["adjudication_schema"].update(prongs_in_classification=["holds"]), "prongs-declared",
             "scores.json adjudication_schema.prongs_in_classification ['holds'] is not the protocol's"),
            ("observations.json", lambda o: o.update({"alpha-low": "PASS"}), "scores-derivable", "observations.json is not the flat profile map the kit writes"),
            ("observations.json", lambda o: o["alpha-low"].pop("pin"), "scores-derivable", "pin:alpha-low is in scores.json only"),
            ("observations.json", lambda o: o["beta-max"].pop("review-grade"), "scores-derivable", "review:beta-max is in scores.json only"),
            ("observations.json", others(lambda x: x.update(cluster="C-99")), "scores-derivable", "review:beta-max names cluster 'C-99', which adjudication.json does not hold"),
        ]
        for i, (name, fn, rule, needle) in enumerate(cases):
            with self.subTest(needle):
                folder = self.copy_pass(f"g{i}")
                edit_json(folder, name, fn)
                fails = [ln for ln in lines(run_check(folder).stdout, "FAIL") if rule_of(ln) == rule]
                self.assertIn(needle, "\n".join(fails))

    def test_a_stated_count_not_in_the_builders_form_fails_the_flag_rule(self):
        protocol2, run2 = two_prong_run(self.root)
        folder = self.root / "two" / FOLDER
        folder.mkdir(parents=True)
        build_kit_folder(folder, protocol2, run2)
        edit_json(folder, "scores.json", lambda s: s["totals"]["cells"].update(review="most of them"))
        fails = self.assert_fails_only(folder, "fewer-prong-pass-flagged")
        self.assertIn("totals.cells.review 'most of them' is not in the builder's form", "\n".join(fails))

    def test_a_text_file_that_cannot_be_decoded_fails_the_secrets_rule(self):
        folder = self.copy_pass()
        (folder / "notes.txt").write_bytes(b"caf\xe9 \xff\xfe\xfd\n")  # neither UTF-8 nor UTF-16: scanned, it fails closed
        fails = self.assert_fails_only(folder, "no-secrets-or-bodies")
        self.assertIn("notes.txt: could not be scanned", fails[0])

    def test_a_missing_or_unreadable_file_fails_by_name(self):
        for name, rule in (("protocol.json", "protocol-frozen"), ("scores.json", "scores-derivable"),
                           ("observations.json", "scores-derivable"), ("adjudication.json", "prongs-declared")):
            with self.subTest(name):
                folder = self.copy_pass("m-" + name)
                (folder / name).unlink()
                p = run_check(folder)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn(f"{rule}: {name}", p.stdout)
                folder = self.copy_pass("u-" + name)
                (folder / name).write_text("{not json", encoding="utf-8")
                p = run_check(folder)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn(f"{rule}: {name}", p.stdout)
        p = run_check(self.root / "nowhere")
        self.assertEqual(p.returncode, 1)
        self.assertIn("not a directory", p.stdout)

    def test_output_is_one_line_per_failure_and_a_summary(self):
        # the failing folder as another run, the host's run 2: two folders of one run would also fail as one run held twice (N2)
        second = self.root / "fixture-host-calibration-2"
        shutil.copytree(FIXTURES / "a-protocol-frozen" / FOLDER, second)
        edit_json(second, "scores.json", lambda s: s.update(run_id="run-main-2"))
        p = run_check(FIXTURES / "pass" / FOLDER, second)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(lines(p.stdout, "FAIL")), 1, p.stdout)
        self.assertRegex(p.stdout.splitlines()[-1], r"^check_calibration_evidence: 2 folder\(s\), 1 failure\(s\), 0 limitation\(s\)$")


RUN1 = "docs/evidence/2026-10-17/claude-code-calibration"
RUN2 = "docs/evidence/2026-10-17/claude-code-calibration-2"
RUN3 = "docs/evidence/2026-10-18/claude-code-calibration-3"
PRONGS3 = ("holds", "reachable", "forbidden")
PIN_LIMIT = ("pin-category-mapping: legacy run: scores.json records no category_mapping; the protocol labels the pin case build-tests; "
             "the table reads it as pin-tests under the host's rule 4 (run 3 amendment A-2)")
JUDGE_LIMIT = ("judging-profile-named: legacy run: no judging_profile; the grader opus-high is named in protocol.json cases[review].grading; "
               "its qualification is not recorded")
# the brief's C1: what each legacy folder cannot answer, recorded as a named limitation and never as a pass
LEGACY_LIMITS = [
    f"LIMIT {RUN1} prongs-declared: legacy run: no adjudication record (scores.json has no adjudication_schema, the folder no adjudication.json); no prongs declared",
    f"LIMIT {RUN1} fewer-prong-pass-flagged: legacy run: no adjudication record; its 8 review PASSes are unadjudicated and excluded from the table's pass count",
    f"LIMIT {RUN1} {PIN_LIMIT}",
    f"LIMIT {RUN1} {JUDGE_LIMIT}",
    f"LIMIT {RUN1} relayed-chat-statement: legacy run: no relayed_operator_text; whether the harness relayed operator text into workers is not recorded",
    f"LIMIT {RUN2} prongs-declared: legacy run: no adjudication record (scores.json has no adjudication_schema, the folder no adjudication.json); no prongs declared",
    f"LIMIT {RUN2} fewer-prong-pass-flagged: legacy run: no adjudication record; its 9 review PASSes are unadjudicated and excluded from the table's pass count",
    f"LIMIT {RUN2} {PIN_LIMIT}",
    f"LIMIT {RUN2} {JUDGE_LIMIT}",
    f"LIMIT {RUN2} relayed-chat-statement: legacy run: no relayed_operator_text; whether the harness relayed operator text into workers is not recorded",
    f"LIMIT {RUN3} prongs-declared: legacy run: the lens schema carried holds, reachable; the classification declares holds, reachable, forbidden; "
    "missing forbidden (scores.json adjudication_schema)",
    f"LIMIT {RUN3} fewer-prong-pass-flagged: legacy run: the lens records carry no forbidden field, so which review PASSes hold only by the missing prong "
    "is the run's own reading (flagged: haiku-medium, haiku-high), not a recorded vote; the flags and the stated count are checked, the reading is not",
    f"LIMIT {RUN3} {JUDGE_LIMIT}",
    f"LIMIT {RUN3} relayed-chat-statement: legacy run: no relayed_operator_text before the launch; the relayed text is recorded after the run in amendment A-1",
]


PROVENANCE = KIT / "provenance.py"
CAL10 = ROOT / "docs" / "evidence" / "2026-11-30" / "claude-code-calibration-10"


class Provenance(unittest.TestCase):
    """Rule i (provenance-recorded) and the kit's provenance.py (GPT review of #156): every agent's resolved model and each
    mechanical grade's link check, recorded beside observations.json and checked against it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def built(self, *extra: str) -> subprocess.CompletedProcess:
        out = self.root / "fixture" / FOLDER
        if not out.exists():
            shutil.copytree(FIXTURES / "pass" / FOLDER, out)
        run_id = read(out / "protocol.json")["run_id"]
        return subprocess.run([sys.executable, str(PROVENANCE), str(KIT_FIX / "run.json"), str(KIT_FIX / "journal.jsonl"),
                               str(KIT_FIX / "grades"), str(out), "--run-id", run_id, *extra], capture_output=True, text=True, timeout=60)

    def test_the_fixture_record_is_the_builders_and_no_freeze_date_exempts_a_run_without_one(self):
        p = self.built()
        self.assertEqual(p.returncode, 0, p.stderr)
        out = self.root / "fixture" / FOLDER
        self.assertEqual(read(out / "provenance.json"), read(FIXTURES / "pass" / FOLDER / "provenance.json"))
        self.assertEqual(read(out / "provenance.json")["run_id_source"], "run file")  # the kit fixture's run file carries its runId
        (out / "provenance.json").unlink()
        for frozen in ("2026-01-01T00:00:00Z", "2020-01-01T00:00:00Z"):  # an early or backdated freeze exempts nothing
            edit_json(out, "protocol.json", lambda pr: pr.update(frozen_at=frozen))
            c = run_check(out)
            self.assertIn("provenance.json is missing", c.stdout, frozen)
        for bad in ("30 Nov 2026", "2026-99-99T99:99:99Z", "2026-02-30T00:00:00Z", "2026-11-30T25:00:00Z", "2026-11-30T21:00:10+00:00"):
            edit_json(out, "protocol.json", lambda pr: pr.update(frozen_at=bad))
            self.assertIn("is not an ISO-8601 UTC time", run_check(out).stdout, bad)

    def test_a_manifest_hash_the_pack_does_not_have_fails_and_never_waives_the_links(self):
        out = self.root / "hash" / CAL10.name
        shutil.copytree(CAL10, out)
        protocol = read(out / "protocol.json")
        protocol["subject_pack"]["manifest_sha256"] = "0" * 64
        write(out / "protocol.json", protocol)  # written directly: the record is not synced to the edit
        p = run_check(out)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("hashes to the protocol's manifest_sha256", p.stdout)
        self.assertIn("provenance-recorded", {rule_of(ln) for ln in lines(p.stdout, "FAIL")})

    def test_a_pack_updated_after_the_run_is_read_at_the_protocols_revision(self):
        protocol = read(CAL10 / "protocol.json")
        have = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{protocol['revision']}^{{commit}}"], capture_output=True)
        if have.returncode != 0:
            self.skipTest("this checkout does not hold the protocol's revision (a shallow clone)")
        check = load_check()
        kit = self.root / "kit"
        rel = Path("subject-pack") / protocol["subject_pack"]["kind"] / protocol["subject_pack"]["pack"] / "manifest.json"
        (kit / rel).parent.mkdir(parents=True)
        manifest = read(KIT / rel)
        manifest["pack_version"] = "2"  # the pack as a later commit might leave it: another hash in this tree
        write(kit / rel, manifest)
        check.KIT = kit
        r = check.Report(CAL10)
        r.protocol = protocol
        self.assertEqual(check.manifest_links(r), (["node_modules"], None))
        r.protocol = {**protocol, "revision": "0" * 40}  # no copy hashes to the protocol's: a failure, not a waiver
        links, why = check.manifest_links(r)
        self.assertIsNone(links)
        self.assertIn("hashes to the protocol's manifest_sha256", why)

    def test_the_manifest_is_chosen_by_its_hash_and_an_unreadable_revision_is_never_a_waiver(self):
        check = load_check()
        protocol = read(CAL10 / "protocol.json")
        rel = "tools/calibration/subject-pack/host/moonaliza-t1-u1-wire/manifest.json"
        r = check.Report(CAL10)
        # the tree's copy matches: it is read, whatever the revision holds or whether it can be read at all
        for revision in (protocol["revision"], "0" * 40, "not-a-commit"):
            r.protocol = {**protocol, "revision": revision}
            self.assertEqual(check.manifest_links(r), (["node_modules"], None), revision)
        older = [c for c in subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H", "--", rel], capture_output=True, text=True).stdout.split()
                 if check.text_hash(subprocess.run(["git", "-C", str(ROOT), "show", f"{c}:{rel}"], capture_output=True).stdout) != protocol["subject_pack"]["manifest_sha256"]]
        if older:  # a revision whose copy differs: the tree's matching copy is still the one read
            r.protocol = {**protocol, "revision": older[0]}
            self.assertEqual(check.manifest_links(r), (["node_modules"], None))
        # a pack in no root: a revision this checkout cannot read fails; a commit that holds no such file declares none
        gone = {**protocol["subject_pack"], "pack": "no-such-pack"}
        for revision in ("0" * 40, "not-a-commit"):
            r.protocol = {**protocol, "subject_pack": gone, "revision": revision}
            links, why = check.manifest_links(r)
            self.assertIsNone(links)
            self.assertTrue(why, revision)
        have = subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{protocol['revision']}^{{commit}}"], capture_output=True)
        if have.returncode == 0:
            r.protocol = {**protocol, "subject_pack": gone}
            self.assertEqual(check.manifest_links(r), (None, None))

    def test_text_hash_reads_crlf_and_cr_as_lf(self):
        """The source hash convention (GPT review of #156): a manifest checked out with CRLF or CR line ends hashes as LF."""
        check = load_check()
        lf = b'{\n  "pack": "x",\n  "links": ["node_modules"]\n}\n'
        crlf, cr = lf.replace(b"\n", b"\r\n"), lf.replace(b"\n", b"\r")
        self.assertEqual(check.text_hash(lf), hashlib.sha256(lf).hexdigest())
        self.assertEqual(check.text_hash(crlf), check.text_hash(lf))
        self.assertEqual(check.text_hash(cr), check.text_hash(lf))
        self.assertEqual(check.text_hash(lf.replace(b"\n", b"\r\n", 1)), check.text_hash(lf), "mixed line ends")
        self.assertNotEqual(hashlib.sha256(crlf).hexdigest(), check.text_hash(crlf), "the raw CRLF bytes hash differently")
        self.assertNotEqual(check.text_hash(lf + b"\n"), check.text_hash(lf), "only line ends are normalised")
        # the real wire-pack manifest, rewritten with CRLF, still hashes to the protocol's manifest_sha256
        protocol = read(CAL10 / "protocol.json")
        raw = (KIT / "subject-pack" / protocol["subject_pack"]["kind"] / protocol["subject_pack"]["pack"] / "manifest.json").read_bytes()
        self.assertEqual(check.text_hash(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")), protocol["subject_pack"]["manifest_sha256"])

    def test_a_git_timeout_in_manifest_at_revision_is_unknown_never_absent(self):
        """GPT review of #156: a git call that times out reads as "unknown" (a FAIL for a pack in no root), not a crash."""
        check = load_check()
        protocol = read(CAL10 / "protocol.json")
        rel = "tools/calibration/subject-pack/host/no-such-pack/manifest.json"
        real = subprocess.run
        for slow in ("cat-file", "show", "ls-tree"):
            with self.subTest(slow):
                def fake(cmd, *a, **kw):
                    if cmd[:1] == ["git"] and slow in cmd:
                        self.assertEqual(kw.get("timeout"), check.GIT_TIMEOUT_SECONDS)
                        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
                    return real(cmd, *a, **kw)
                with mock.patch.object(check.subprocess, "run", fake):
                    state, raw, why = check.manifest_at_revision(rel, protocol["revision"])
                have = real(["git", "-C", str(ROOT), "cat-file", "-e", f"{protocol['revision']}^{{commit}}"], capture_output=True)
                if have.returncode != 0 and slow != "cat-file":
                    self.assertEqual(state, "unknown")  # a shallow clone never reaches the later calls
                    continue
                self.assertEqual((state, raw), ("unknown", None))
                self.assertIn("timed out after 60 s", why)
                self.assertIn(f"git {slow}", why)
        # and manifest_links turns it into a FAIL with the reason, never a waiver
        gone = {**protocol["subject_pack"], "pack": "no-such-pack"}
        r = check.Report(CAL10)
        r.protocol = {**protocol, "subject_pack": gone}
        def fake(cmd, *a, **kw):
            if cmd[:1] == ["git"]:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
            return real(cmd, *a, **kw)
        with mock.patch.object(check.subprocess, "run", fake):
            links, why = check.manifest_links(r)
        self.assertIsNone(links)
        self.assertIn("timed out", why)

    def test_a_revision_missing_from_a_shallow_clone_still_fails_and_says_what_to_fetch(self):
        """Break test F2 (2026-12-01): a --depth 1 clone lacks a frozen run's revision, and the gate failed with no remedy.
        It still fails ("unknown", never a waiver); in a shallow clone the reason names the fetch, and in a full clone that
        lacks the revision the reason is unchanged."""
        check = load_check()
        with tempfile.TemporaryDirectory() as tmp:
            src, shallow = Path(tmp) / "src", Path(tmp) / "shallow"
            src.mkdir()
            def git(*args, cwd=src):
                return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()
            git("init", "-q")
            for n in ("1", "2"):
                (src / "f").write_text(n)
                git("add", "f")
                git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", n)
            first = git("rev-parse", "HEAD~1")
            subprocess.run(["git", "clone", "-q", "--depth", "1", src.as_uri(), str(shallow)], check=True, capture_output=True)
            self.assertEqual(git("rev-parse", "--is-shallow-repository", cwd=shallow), "true")
            rel = "tools/calibration/subject-pack/host/x/manifest.json"
            missing = f"the protocol's revision {first} is not a commit this checkout holds"
            with mock.patch.object(check, "ROOT", shallow):
                state, raw, why = check.manifest_at_revision(rel, first)
            self.assertEqual((state, raw), ("unknown", None))
            self.assertTrue(why.startswith(missing + "; this checkout is a shallow clone"), why)
            self.assertIn("`git fetch --unshallow origin`", why)
            with mock.patch.object(check, "ROOT", src):
                self.assertEqual(check.manifest_at_revision(rel, "0" * 40),
                                 ("unknown", None, f"the protocol's revision {'0' * 40} is not a commit this checkout holds"))
                self.assertEqual(check.manifest_at_revision(rel, first), ("absent", None, None), "a full clone reads the revision")

    def test_the_fixture_pack_root_holds_the_kit_fixture_manifest(self):
        self.assertEqual((KIT_FIX / "packs" / "shared" / "fixture-pack" / "manifest.json").read_bytes(), (KIT_FIX / "manifest.json").read_bytes())
        self.assertEqual(read(KIT_FIX / "protocol.json")["subject_pack"]["manifest_sha256"], load_check().text_hash((KIT_FIX / "manifest.json").read_bytes()))

    def test_run_4s_five_runs_are_exempt_by_run_id(self):
        check = load_check()
        self.assertEqual(sorted(check.PRE_PROVENANCE_RUN_IDS), sorted(read(f / "protocol.json")["run_id"] for f in
                         sorted((ROOT / "docs" / "evidence" / "2026-11-29").glob("claude-code-calibration-*"))))

    def test_the_builder_refuses_a_run_id_the_run_file_contradicts_and_a_run_file_without_one(self):
        doc = read(KIT_FIX / "run.json")
        own = self.root / "run.json"
        write(own, {**doc, "runId": "wf_own"})
        out = self.root / "o"
        p = subprocess.run([sys.executable, str(PROVENANCE), str(own), str(KIT_FIX / "journal.jsonl"), str(KIT_FIX / "grades"), str(out),
                            "--run-id", "wf_other"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("is not the run file's runId", p.stderr)
        bare = self.root / "bare.json"
        write(bare, {k: v for k, v in doc.items() if k != "runId"})
        p = subprocess.run([sys.executable, str(PROVENANCE), str(bare), str(KIT_FIX / "journal.jsonl"), str(KIT_FIX / "grades"), str(out)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--run-id", p.stderr)

    def test_the_real_calibration_10_record_passes_and_each_tampering_fails(self):
        self.assertEqual(run_check(CAL10).returncode, 0)
        lens = lambda d: next(a for a in d["agents"] if a["label"].startswith("lens:"))  # noqa: E731
        cand = lambda d: next(a for a in d["agents"] if a["label"].startswith("pin:"))  # noqa: E731
        tamper = {
            "a lens on another model": lambda d: lens(d).update(model="claude-sonnet-5-5"),
            "a candidate on another model": lambda d: cand(d).update(model="claude-fable-5-1"),
            "a lens missing": lambda d: d["agents"].remove(lens(d)),
            "a link not intact": lambda d: d["grades"]["fix-fable-high"].update(linksIntact={"node_modules": False}),
            "no seal": lambda d: d.update(seal=None),
            "another run": lambda d: d.update(run_id="wf_other"),
            "a grade result changed": lambda d: d["grades"]["pin-fable-medium"].update(PASS=False),
            "a link check removed": lambda d: d["grades"]["fix-fable-high"].update(linksIntact=None),
            "a link check dropped": lambda d: d["grades"]["pin-fable-xhigh"].pop("linksIntact"),
            "the seal and every link check removed": lambda d: [d.update(seal=None)] + [g.update(linksIntact=None) for g in d["grades"].values()],
        }
        for name, edit in tamper.items():
            with self.subTest(name):
                out = self.root / name.replace(" ", "-") / CAL10.name
                shutil.copytree(CAL10, out)
                edit_json(out, "provenance.json", edit)
                p = run_check(out)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertEqual({rule_of(ln) for ln in lines(p.stdout, "FAIL")}, {"provenance-recorded"}, p.stdout)
        out = self.root / "missing" / CAL10.name
        shutil.copytree(CAL10, out)
        (out / "provenance.json").unlink()
        p = run_check(out)
        self.assertIn("provenance.json is missing", p.stdout)


class PackRoots(unittest.TestCase):
    """--user-checkout (GPT review of b8a9f7b, F3): under the pre-commit gate the check runs in a checkout of the commit,
    so a relative HOLDSHORT_CALIBRATION_PACK_ROOTS entry is taken from the user's checkout, as when the gate ran there,
    and one inside it is read at the same path in the checkout that holds the commit too. The manifest is still the copy
    whose hash the protocol records."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.user, self.tree, self.outside = base / "user", base / "tree", base / "outside"
        for d in (self.user, self.tree, self.outside):
            d.mkdir()
        self.check = load_check()
        self.check.ROOT = self.tree

    def tearDown(self):
        self.tmp.cleanup()

    def roots(self, *entries: str, checkout=None) -> list[Path]:
        self.check.USER_CHECKOUT = checkout
        with mock.patch.dict(os.environ, {"HOLDSHORT_CALIBRATION_PACK_ROOTS": os.pathsep.join(entries)}):
            return self.check.pack_roots()[1:]

    def candidates(self, *entries: str, checkout=None) -> list[Path]:
        self.check.USER_CHECKOUT = checkout
        with mock.patch.dict(os.environ, {"HOLDSHORT_CALIBRATION_PACK_ROOTS": os.pathsep.join(entries)}):
            return [path for path, _ in self.check.manifest_candidates("host", "p")[1:]]

    def test_relative_and_inside_entries_are_read_in_both_checkouts_and_outside_ones_as_given(self):
        kit = self.check.pack_roots()[0]
        self.assertEqual(kit, KIT / "subject-pack")
        self.assertEqual(self.roots("packs", checkout=self.user), [self.user / "packs"])
        self.assertEqual(self.roots("packs", str(self.outside), checkout=self.user),
                         [self.user / "packs", self.outside])
        self.assertEqual(self.roots("packs"), [Path("packs")], "without --user-checkout, as before")
        tail = Path("host") / "p" / "manifest.json"
        for root in (self.tree / "packs", self.user / "a" / "packs", self.outside / "packs"):
            (root / tail).parent.mkdir(parents=True)
            (root / tail).write_text("{}\n", encoding="utf-8")
        self.assertEqual(self.candidates("packs", checkout=self.user),
                         [self.tree / "packs" / tail, self.user / "packs" / tail])
        self.assertEqual(self.candidates(str(self.user / "a" / "packs"), checkout=self.user),
                         [self.user / "a" / "packs" / tail], "the commit holds none there: the working tree's")
        self.assertEqual(self.candidates(str(self.outside / "packs"), checkout=self.user),
                         [self.outside / "packs" / tail])
        self.assertEqual(self.candidates("packs"), [Path("packs") / tail], "without --user-checkout, as before")

    def test_the_commit_s_links_are_followed_as_the_filesystem_follows_them(self):
        """GPT review of c96bda5, F1: `link/../packs` is the parent of where a link leads, not `packs`. Break test
        of a03f4bb, H2: through a link the commit holds, which a checkout with core.symlinks=false holds as a file
        of its target's text, the copy cannot be read, and the link's target is not shown; through a link of the
        checkout's own it is looked up, `..` after it."""
        tail = Path("host") / "p" / "manifest.json"
        (self.tree / "sub" / "deep").mkdir(parents=True)
        os.symlink(Path("sub") / "deep", self.tree / "link")
        for root, text in ((self.tree / "sub" / "packs", "the commit's, by its link\n"),
                           (self.tree / "packs", "the commit's, by the name alone\n")):
            (root / tail).parent.mkdir(parents=True)
            (root / tail).write_text(text, encoding="utf-8")
        up = str(Path("link") / ".." / "packs")
        self.check.USER_CHECKOUT = self.user
        with mock.patch.dict(os.environ, {"HOLDSHORT_CALIBRATION_PACK_ROOTS": up}):
            where, found = self.check.manifest_candidates("host", "p")[1]
        self.assertEqual(where, self.tree / "link")
        self.assertIn(f"not modeled: {self.user / 'link'} is a link in the commit", found)
        self.assertNotIn(str(Path("sub") / "deep"), found)
        os.unlink(self.tree / "link")
        os.symlink(Path("sub") / "deep", self.user / "link")      # the checkout's own: the commit holds none
        self.assertEqual(self.candidates(up, checkout=self.user)[0], self.tree / "sub" / "packs" / tail)

    def manifest_at(self, root: Path, raw: bytes) -> None:
        where = root / "packs" / "host" / "p" / "manifest.json"
        where.parent.mkdir(parents=True)
        where.write_bytes(raw)

    def links(self, sha: str):
        report = self.check.Report(Path(self.tmp.name))
        report.protocol = {"subject_pack": {"kind": "host", "pack": "p", "manifest_sha256": sha}, "revision": "0" * 40}
        self.check.USER_CHECKOUT = self.user
        with mock.patch.dict(os.environ, {"HOLDSHORT_CALIBRATION_PACK_ROOTS": "packs"}):
            return self.check.manifest_links(report)

    def test_the_copy_that_matches_is_used_wherever_it_is_and_a_mismatch_alone_fails(self):
        good = b'{"checkout": {"links": ["b", "a"]}}\n'
        bad = b'{"checkout": {"links": ["z"]}}\n'
        sha = self.check.text_hash(good)
        self.manifest_at(self.tree, good)    # the commit's copy matches, the working tree's does not
        self.manifest_at(self.user, bad)
        self.assertEqual(self.links(sha), (["a", "b"], None))
        shutil.rmtree(self.tree / "packs")   # only the working tree's copy, and it does not match
        links, why = self.links(sha)
        self.assertIsNone(links)
        self.assertIn("no copy of the pack's manifest here hashes", why)
        shutil.rmtree(self.user / "packs")
        self.manifest_at(self.user, good)    # the working tree's copy matches, the commit has none
        self.assertEqual(self.links(sha), (["a", "b"], None))

    def test_a_copy_that_is_there_but_cannot_be_read_is_not_absence(self):
        """GPT review of 21880ae, F4: "no links declared" needs the pack to be in no root. A copy of the manifest
        that is there but cannot be read (a loop, a link that leads nowhere, a directory), in the commit or in the
        working tree, is not absence: with no copy matching, the check fails, naming it. A matching copy elsewhere
        is still used. Break test of a03f4bb, H2: a link the commit holds there is refused as one, before its
        target is read."""
        good = b'{"checkout": {"links": ["a"]}}\n'
        sha = self.check.text_hash(good)
        where = Path("packs") / "host" / "p" / "manifest.json"
        absent = mock.patch.object(self.check, "manifest_at_revision", return_value=("absent", None, None))
        with absent:
            self.assertEqual(self.links(sha), (None, None), "precondition: nothing anywhere is absence")
        held = f"not readable (not modeled: {self.user / where} is a link in the commit"
        for label, make, says, commit_says in (
                ("a loop", lambda f: os.symlink("manifest.json", f), "not readable", held),
                ("a link that leads nowhere", lambda f: os.symlink("nowhere", f), "a link that leads nowhere", held),
                ("a directory", lambda f: f.mkdir(), "a directory", "a directory")):
            for side in (self.tree, self.user):
                with self.subTest(copy=label, side=side.name):
                    (side / where).parent.mkdir(parents=True)
                    make(side / where)
                    try:
                        with absent:
                            links, why = self.links(sha)
                        self.assertIsNone(links)
                        self.assertIn("cannot be read", why)
                        self.assertIn(commit_says if side == self.tree else says, why)
                        other = self.user if side == self.tree else self.tree
                        (other / where).parent.mkdir(parents=True)
                        (other / where).write_bytes(good)
                        with absent:
                            self.assertEqual(self.links(sha), (["a"], None), "a matching copy is used")
                    finally:
                        shutil.rmtree(self.tree / "packs", ignore_errors=True)
                        shutil.rmtree(self.user / "packs", ignore_errors=True)

    def test_the_option_needs_an_absolute_directory_and_does_not_outlive_its_call(self):
        for bad in ([], ["relative"], [str(self.user / "missing")]):
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(self.check.main(["--user-checkout", *bad]), 2, bad)
            self.assertIn("--user-checkout needs an absolute path to a directory", out.getvalue())
        self.check.USER_CHECKOUT = self.user
        with mock.patch.object(self.check, "check_folders", return_value=[]) as folders, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.check.main([str(self.outside)])
        folders.assert_called_once_with([self.outside])
        self.assertIsNone(self.check.USER_CHECKOUT)


class LegacyRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def copy_run(self, rel: str) -> Path:
        self.n = getattr(self, "n", 0) + 1  # one fresh copy per call, so a failed subtest leaves no folder in the way
        out = self.root / str(self.n) / Path(rel).name
        shutil.copytree(ROOT / rel, out)  # a copy: the evidence folders themselves are never edited
        return out

    def fails(self, folder: Path) -> list[str]:
        p = run_check(folder)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        return lines(p.stdout, "FAIL")

    def test_the_real_folders_pass_with_exactly_these_limitations(self):
        """The three legacy runs carry exactly LEGACY_LIMITS; run 4's five kit runs (4a re-run, T1), the Fable
        re-calibration's two (calibration-9 and -10) and the first Fable review run (calibration-12) pass with none."""
        p = run_check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(lines(p.stdout, "FAIL"), [])
        self.assertEqual(lines(p.stdout, "LIMIT"), LEGACY_LIMITS)
        self.assertEqual(p.stdout.splitlines()[-1], f"check_calibration_evidence: 11 folder(s), 0 failure(s), {len(LEGACY_LIMITS)} limitation(s)")

    def test_the_report_classifies_each_real_folder(self):
        check = load_check()
        r1, r2, r3 = (check.check_folder(ROOT / rel) for rel in (RUN1, RUN2, RUN3))
        self.assertEqual((r1.kind, r2.kind, r3.kind), ("legacy", "legacy", "legacy"))
        self.assertEqual(r1.unadjudicated, ["sonnet-low", "sonnet-medium", "opus-medium", "opus-high", "opus-xhigh", "fable-medium", "fable-high", "fable-xhigh"])
        self.assertEqual(len(r2.unadjudicated), 9)
        self.assertEqual((r3.unadjudicated, r3.flagged, r3.review_prongs), ([], ["haiku-medium", "haiku-high"], ["holds", "reachable"]))
        self.assertEqual((r1.review_prongs, r2.review_prongs), (None, None))

    def test_a_score_the_observations_do_not_support_fails(self):
        cases = [
            (RUN1, "scores.json", lambda s: s["profiles"]["haiku-medium"]["review"].update({"pass": True}), "review:haiku-medium"),
            (RUN1, "scores.json", lambda s: s["profiles"]["sonnet-low"]["pin"].update({"pass": False}), "pin:sonnet-low"),
            (RUN2, "scores.json", lambda s: s["profiles"]["sonnet-low"]["review"].update(result="PASS", **{"pass": True}), "review:sonnet-low"),
            (RUN2, "observations.json", lambda o: o["profiles"]["opus-high"]["fix"]["grade"].update(guardRed=False), "fix:opus-high"),
            (RUN3, "scores.json", lambda s: s["profiles"]["fable-medium"]["pin"].update({"pass": True}), "pin:fable-medium"),
            # one lens of C-4 no longer holds: C-4 is not real, so haiku-high's R-2 blocks and its review is no PASS
            (RUN3, "adjudication.json", lambda a: next(x for x in a["adjudications"] if x["cluster"]["id"] == "C-4")["lenses"][1].update(holds=False), "review:haiku-high"),
        ]
        for rel, name, fn, cell in cases:
            with self.subTest(cell):
                folder = self.copy_run(rel)
                edit_json(folder, name, fn)
                fails = self.fails(folder)
                self.assertIn("scores-derivable", {rule_of(ln) for ln in fails}, fails)
                self.assertTrue(any(cell in ln for ln in fails), fails)
                shutil.rmtree(folder)

    def test_a_pass_rule_the_check_does_not_encode_fails(self):
        folder = self.copy_run(RUN2)
        edit_json(folder, "protocol.json", lambda p: p["cases"][0].update(pass_rule=p["cases"][0]["pass_rule"] + " AND the tests are fast"))
        fails = self.fails(folder)
        self.assertEqual({rule_of(ln) for ln in fails}, {"scores-derivable"})
        self.assertIn("pin pass rule", fails[0])

    def test_an_encoded_pass_rule_for_another_case_fails(self):
        # run 2's pin rule text stated as its fix rule: the rule is encoded, but for the pin case
        folder = self.copy_run(RUN2)
        edit_json(folder, "protocol.json", lambda p: next(c for c in p["cases"] if c["id"] == "fix").update(
            pass_rule=next(c for c in p["cases"] if c["id"] == "pin")["pass_rule"]))
        fails = self.fails(folder)
        self.assertIn("legacy run: the fix pass rule (sha256", "\n".join(fails))

    def test_a_legacy_profile_on_one_side_only_fails(self):
        cases = [
            ("scores.json", lambda s: s["profiles"].pop("haiku-low"), "profile haiku-low is in observations.json only"),
            ("observations.json", lambda o: o["profiles"].pop("haiku-low"), "profile haiku-low is in scores.json only"),
        ]
        for name, fn, needle in cases:
            with self.subTest(needle):
                folder = self.copy_run(RUN1)
                edit_json(folder, name, fn)
                fails = self.fails(folder)
                self.assertEqual({rule_of(ln) for ln in fails}, {"scores-derivable"}, fails)
                self.assertIn(needle, "\n".join(fails))

    def test_a_scored_case_with_no_encoded_pass_rule_fails(self):
        # F1: a folder that drops the kit keys is a legacy run; a case it scores under no encoded rule is refused, never
        # skipped, so a folder cannot pass by dropping its own pass rules
        kit = self.root / "kit" / FOLDER
        shutil.copytree(FIXTURES / "pass" / FOLDER, kit)

        def strip(p):
            for k in ("judging_profile", "relayed_operator_text", "classification", "cases"):
                p.pop(k, None)
        edit_json(kit, "protocol.json", strip)
        # C-1 no longer real: under any rule beta-max's review would not be a PASS, while scores.json still says PASS
        edit_json(kit, "adjudication.json", lambda a: [ln.update(holds=False) for c in a["clusters"] for ln in c["lenses"]])
        fails = [ln for ln in self.fails(kit) if rule_of(ln) == "scores-derivable"]
        for case in ("pin", "fix", "review"):
            self.assertTrue(any(f"no encoded pass rule for the {case} case" in ln for ln in fails), fails)
        cases = [
            (RUN1, lambda p: p.pop("cases"), ("pin", "fix", "review")),
            (RUN2, lambda p: next(c for c in p["cases"] if c["id"] == "fix").update(id="fix-renamed"), ("fix",)),
        ]
        for rel, fn, want in cases:
            with self.subTest(rel=rel, want=want):
                folder = self.copy_run(rel)
                edit_json(folder, "protocol.json", fn)
                fails = self.fails(folder)
                self.assertEqual({rule_of(ln) for ln in fails}, {"scores-derivable"}, fails)
                self.assertEqual(sorted(ln.split("no encoded pass rule for the ", 1)[1].split(" ", 1)[0] for ln in fails), sorted(want), fails)

    def test_a_case_stated_twice_fails(self):
        # two encoded rules for one case: neither is chosen silently
        folder = self.copy_run(RUN2)
        run1_pin = next(c for c in read(ROOT / RUN1 / "protocol.json")["cases"] if c["id"] == "pin")
        edit_json(folder, "protocol.json", lambda p: p["cases"].append(run1_pin))
        fails = self.fails(folder)
        self.assertEqual({rule_of(ln) for ln in fails}, {"scores-derivable"}, fails)
        self.assertIn("states the pin case 2 times", "\n".join(fails))

    def test_run3_flags_and_count_must_agree(self):
        cases = [
            (lambda s: s["profiles"]["haiku-medium"]["review"].update(would_fail_under_three_prong=False), "15 of 15 PASS"),  # the count still says 13
            (lambda s: s["profiles"]["sonnet-high"]["review"].update(would_fail_under_three_prong=True),
             "review:sonnet-high is flagged would-fail, yet none of its S1-S3 other findings"),  # it has no blocking other to fall
            (lambda s: s["totals"]["cells"].update(review="15 of 15 PASS"), "15 of 15 PASS"),
            (lambda s: s["profiles"]["fable-medium"]["pin"].update(would_fail_under_three_prong=True) or
             s["profiles"]["haiku-low"]["review"].update(result="FAIL", would_fail_under_three_prong=True),
             "review:haiku-low carries would_fail_under_three_prong: true on a 'FAIL', not a PASS"),
            (lambda s: s["profiles"]["fable-medium"]["pin"].update(would_fail_under_three_prong=True),
             "pin:fable-medium carries would_fail_under_three_prong: the flag belongs to review cells only"),
            (lambda s: s["profiles"]["fable-medium"]["fix"].update(would_fail_under_three_prong=True),
             "fix:fable-medium carries would_fail_under_three_prong: the flag belongs to review cells only"),
            (lambda s: s["profiles"]["haiku-medium"]["review"].update(three_prong_false_blocking=0),
             "review:haiku-medium three_prong_false_blocking 0 is not between 1 and its"),
            (lambda s: s["profiles"]["haiku-medium"]["review"].update(three_prong_false_blocking=99),
             "review:haiku-medium three_prong_false_blocking 99 is not between 1 and its"),
            (lambda s: s["profiles"]["haiku-medium"]["review"].update(three_prong_false_blocking="2"),
             "review:haiku-medium three_prong_false_blocking '2' is not between 1 and its"),
            # the lens schema declared complete: no prong is missing, so no PASS can hold only by a missing one
            (lambda s: s["adjudication_schema"].update(prongs_in_lens_schema=["holds", "reachable", "forbidden"], missing_prong=[]),
             "review:haiku-medium carries would_fail_under_three_prong: true, yet no prong is missing from the lens schema"),
        ]
        for i, (fn, needle) in enumerate(cases):
            with self.subTest(i):
                folder = self.copy_run(RUN3)
                edit_json(folder, "scores.json", fn)
                fails = [ln for ln in self.fails(folder) if rule_of(ln) == "fewer-prong-pass-flagged"]
                self.assertTrue(fails)
                self.assertIn(needle, "\n".join(fails))
                shutil.rmtree(folder)

    def test_run3_schema_contradictions_fail_prongs_declared(self):
        cases = [
            ("scores.json", lambda s: s["adjudication_schema"].update(missing_prong="reachable")),
            ("scores.json", lambda s: s["adjudication_schema"].update(prongs_in_lens_schema=["holds", "reachable", "forbidden"])),
            ("adjudication.json", lambda a: a.update(lens_schema_prongs=["holds"])),
            ("adjudication.json", lambda a: a["adjudications"][0]["lenses"][0].update(forbidden=True)),
        ]
        for i, (name, fn) in enumerate(cases):
            with self.subTest(i):
                folder = self.copy_run(RUN3)
                edit_json(folder, name, fn)
                self.assertIn("prongs-declared", {rule_of(ln) for ln in self.fails(folder)})
                shutil.rmtree(folder)
        folder = self.copy_run(RUN3)
        (folder / "adjudication.json").unlink()
        self.assertIn("prongs-declared", {rule_of(ln) for ln in self.fails(folder)})

    def test_a_review_rule_that_ignores_a_declared_adjudication_record_fails(self):
        # N1: runs 1-2's review rules count the grader's falseBlocking; a folder that also declares an adjudication_schema
        # and adjudication.json must not have its review PASSes counted as resting on a record the rule never applied
        def declare(s):
            s["adjudication_schema"] = {"prongs_in_lens_schema": list(PRONGS3), "prongs_in_classification": list(PRONGS3), "missing_prong": []}

        def record(folder: Path) -> None:
            write(folder / "adjudication.json", {"clusters": [{"id": "C-9", "lenses": [dict(holds=False, reachable="no", forbidden=False)] * 3}]})

        def blocking_other(profile):
            # an S2 finding in C-9: false blocking under the record (no lens reads it real), so under it the review FAILs
            return lambda o: o["profiles"][profile]["review"]["grade"].setdefault("others", []).append(
                {"id": "R-9", "severity": "S2", "classification": "false", "cluster": "C-9"})
        cases = [(RUN2, "sonnet-high", True), (RUN2, "sonnet-high", False), (RUN1, "sonnet-low", True)]
        for rel, profile, add in cases:
            with self.subTest(rel=rel, added_finding=add):
                folder = self.copy_run(rel)
                edit_json(folder, "scores.json", declare)
                record(folder)
                if add:
                    edit_json(folder, "observations.json", blocking_other(profile))
                fails = self.fails(folder)
                self.assertEqual({rule_of(ln) for ln in fails}, {"scores-derivable"}, fails)
                self.assertEqual(len(fails), 1, fails)
                self.assertIn("scores.json declares an adjudication_schema, yet the review pass rule (sha256 ", fails[0])
                self.assertIn("does not apply the adjudication record; only run 3's adjudicated rule rests a review grade on one", fails[0])
                table = subprocess.run([sys.executable, str(ROOT / "tools" / "qualification_table.py"), "--table", str(self.root / "t.md"), str(folder)],
                                       capture_output=True, text=True, timeout=120)
                self.assertEqual(table.returncode, 1, table.stdout)
                self.assertIn("refused: the evidence check fails; nothing written", table.stdout)
                self.assertFalse((self.root / "t.md").exists())

    def test_each_legacy_guard_fails_with_its_own_message(self):
        # one edit per guard, asserting that guard's own line: a sibling under the same rule cannot mask its removal
        def lens(fn):
            return lambda a: fn(a["adjudications"][0]["lenses"][0])
        def run3_others(fn):
            return lambda o: [fn(x) for x in o["haiku-medium"]["review-grade"]["others"]]
        cases = [
            (RUN3, "scores.json", lambda s: s.pop("adjudication_schema"), "prongs-declared",
             "legacy run: adjudication.json is present but scores.json declares no adjudication_schema"),
            (RUN3, "scores.json", lambda s: s["adjudication_schema"].update(prongs_in_lens_schema=[]), "prongs-declared",
             "legacy run: scores.json adjudication_schema does not declare both prong sets"),
            (RUN3, "adjudication.json", lens(lambda x: x.pop("reachable")), "prongs-declared",
             "legacy run: the lens records carry ['holds'], not the declared lens schema"),
            (RUN3, "observations.json", run3_others(lambda x: x.update(cluster="C-99")), "scores-derivable",
             "review:haiku-medium names cluster 'C-99', which adjudication.json does not hold"),
            (RUN1, "observations.json", lambda o: o["profiles"].update({"haiku-low": "PASS"}), "scores-derivable",
             "legacy run: observations.json is neither the nested profile map of runs 1-2 nor the flat map of run 3"),
            (RUN1, "observations.json", lambda o: o["profiles"]["haiku-low"].pop("pin"), "scores-derivable",
             "pin:haiku-low is in scores.json only"),
            (RUN1, "scores.json", lambda s: s["profiles"]["sonnet-low"]["review"].update(would_fail_under_three_prong=True), "fewer-prong-pass-flagged",
             "review:sonnet-low carries would_fail_under_three_prong with no adjudication record behind it"),
        ]
        for rel, name, fn, rule, needle in cases:
            with self.subTest(needle):
                folder = self.copy_run(rel)
                edit_json(folder, name, fn)
                fails = [ln for ln in self.fails(folder) if rule_of(ln) == rule]
                self.assertIn(needle, "\n".join(fails))
                shutil.rmtree(folder)
        for text, needle in (("[]", "adjudication.json is not an object"), ("{not json", "adjudication.json is unreadable or not JSON")):
            with self.subTest(needle):
                folder = self.copy_run(RUN3)
                (folder / "adjudication.json").write_text(text, encoding="utf-8")
                fails = [ln for ln in self.fails(folder) if rule_of(ln) == "prongs-declared"]
                self.assertIn(needle, "\n".join(fails))

    def test_one_run_is_one_folder_across_the_folders_checked(self):
        # N2: a run copied into a second docs/evidence/<date>/ folder, or a second folder for a host's run number, would be
        # counted twice by the table; each folder of the pair fails protocol-frozen, naming the other
        run_id = read(ROOT / RUN2 / "protocol.json")["run_id"]

        def place(date: str, name: str, new_id: str | None = None) -> Path:
            out = self.root / "ev" / date / name
            shutil.copytree(ROOT / RUN2, out)
            if new_id:
                for f in ("protocol.json", "scores.json"):
                    edit_json(out, f, lambda d: d.update(run_id=new_id))
            return out
        same_id = f"run_id {run_id!r} is also the run id of "
        same_number = "claude-code run 2 is also the folder "
        # the copies that carry another run id carry a real legacy id (runs 1 and 3), since N4 refuses any other id on a
        # folder without the kit's keys; a copy alone must still pass
        run1_id = read(ROOT / RUN1 / "protocol.json")["run_id"]
        run3_id = read(ROOT / RUN3 / "protocol.json")["run_id"]
        cases = [
            ("a copy under a second date", ("2026-10-17", "claude-code-calibration-2", None), ("2026-10-20", "claude-code-calibration-2", None), (same_id, same_number)),
            ("the same run id under another number", ("2026-10-17", "claude-code-calibration-2", None), ("2026-10-17", "claude-code-calibration-5", None), (same_id,)),
            ("the same number under another run id", ("2026-10-17", "claude-code-calibration-2", None), ("2026-10-20", "claude-code-calibration-2", run3_id), (same_number,)),
            # no suffix is run 1, as -calibration-1 is
            ("run 1 in both name forms", ("2026-10-17", "claude-code-calibration", run1_id), ("2026-10-20", "claude-code-calibration-1", run3_id),
             ("claude-code run 1 is also the folder ",)),
        ]
        for i, (what, a, b, needles) in enumerate(cases):
            with self.subTest(what):
                if (self.root / "ev").exists():
                    shutil.rmtree(self.root / "ev")
                first, second = place(*a), place(*b)
                p = run_check(first, second)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                fails = lines(p.stdout, "FAIL")
                self.assertEqual({rule_of(ln) for ln in fails}, {"protocol-frozen"}, fails)
                # the copies carry made-up run ids, so each also fails N4's closed legacy class; this test counts the
                # duplicate rule's lines only
                dup = [ln for ln in fails if "one run is one evidence folder" in ln]
                self.assertEqual(len(dup), 2 * len(needles), fails)
                for folder, other in ((first, second), (second, first)):
                    mine = [ln for ln in dup if ln.split(" ", 2)[1] == folder.as_posix()]
                    self.assertEqual(sorted(ln.split(": ", 1)[1].split(other.as_posix(), 1)[0] for ln in mine), sorted(needles), mine)
                # each folder alone passes: the refusal is the pair's
                for folder in (first, second):
                    self.assertEqual(run_check(folder).returncode, 0)
        p = run_check()  # the real folders: three runs, three ids, three numbers
        self.assertEqual(lines(p.stdout, "FAIL"), [])

    def test_a_legacy_run_that_names_no_grader_says_so(self):
        folder = self.copy_run(RUN1)
        edit_json(folder, "protocol.json", lambda p: next(c for c in p["cases"] if c["id"] == "review").update(grading="a person"))
        p = run_check(folder)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("judging-profile-named: legacy run: no judging_profile and no grader named in protocol.json cases[review].grading", p.stdout)

    def test_a_legacy_run_id_must_agree_and_exist(self):
        folder = self.copy_run(RUN1)
        edit_json(folder, "scores.json", lambda s: s.update(run_id="wf_other"))
        self.assertEqual({rule_of(ln) for ln in self.fails(folder)}, {"protocol-frozen"})
        edit_json(folder, "protocol.json", lambda p: p.pop("run_id"))
        self.assertIn("run_id", "\n".join(self.fails(folder)))

    def test_a_folder_without_kit_keys_that_is_not_one_of_runs_1_3_is_refused(self):
        # N4 (re-review 2): the legacy class is runs 1-3 by run id; any other folder without the kit's keys is a new run
        # written in the old form, and a new run is a kit run
        folder = self.copy_run(RUN2)
        edit_json(folder, "protocol.json", lambda p: p.update(run_id="wf_newrun00-000"))
        edit_json(folder, "scores.json", lambda s: s.update(run_id="wf_newrun00-000"))
        fails = self.fails(folder)
        self.assertEqual({rule_of(ln) for ln in fails}, {"protocol-frozen"}, fails)
        self.assertIn("a new run is a kit run", "\n".join(fails))
        self.assertIn("wf_newrun00-000", "\n".join(fails))

    def test_a_legacy_run_carries_no_kit_rule_it_cannot_answer_as_a_failure(self):
        # a legacy run is never refused for lacking kit keys: it has no judging_profile, relayed text or prongs
        p = run_check(ROOT / RUN1)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual({rule_of(ln) for ln in lines(p.stdout, "LIMIT")},
                         {"prongs-declared", "fewer-prong-pass-flagged", "pin-category-mapping", "judging-profile-named", "relayed-chat-statement"})


SAMPLE_PROFILES = {"alpha-low", "beta-max", "haiku-medium"}  # the shapes once each; the rest repeat them


def nodes(v, at=()):
    """Every path in a JSON document; under a profile map, only the sampled profiles' subtrees."""
    yield at
    if isinstance(v, dict):
        items = v.items()
        if at and at[-1] == "profiles" or (not at and all(isinstance(x, dict) and ("pin" in x or "review-grade" in x) for x in v.values()) and v):
            items = [(k, x) for k, x in items if k in SAMPLE_PROFILES]
        for k, x in items:
            yield from nodes(x, at + (k,))
    elif isinstance(v, list):
        for i, x in enumerate(v[:2]):
            yield from nodes(x, at + (i,))


SCALARS = [7, True, None]  # N3: a number, a boolean and null where an object or a list belongs


def wrong_shapes(v) -> list:
    if isinstance(v, dict):
        return ["x", ["x"], *SCALARS]
    if isinstance(v, list):
        return ["x", {"x": 1}, *SCALARS]
    # a leaf keeps one: every scalar in place of every leaf was swept once, green, and would cost the gate about 20 s more
    return [{"x": 1}]


def replaced(doc, path, value):
    doc = copy.deepcopy(doc)
    if not path:
        return value
    node = doc
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    return doc


class Shapes(unittest.TestCase):
    """C2: a malformed value is a FAIL line under the rule that reads it, never a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_reviewed_shapes_fail_their_rule_without_a_traceback(self):
        pass_ = FIXTURES / "pass" / FOLDER
        cases = [
            # the review's five shapes
            (pass_, "scores.json", lambda s: s["profiles"]["beta-max"].update(review="PASS"), "scores-derivable",
             "review:beta-max in scores.json is not an object"),
            (pass_, "scores.json", lambda s: s["profiles"]["alpha-low"].update(pin="PASS"), "scores-derivable",
             "pin:alpha-low in scores.json is not an object"),
            (pass_, "observations.json", lambda o: o["beta-max"]["review-grade"].update(others=["x"]), "scores-derivable",
             "review:beta-max: observations.json review-grade.others[0] is not an object"),
            (pass_, "protocol.json", lambda p: p.update(classification=["holds"]), "prongs-declared",
             "classification is not an object (list); its prongs cannot be read"),
            (ROOT / RUN3, "scores.json", lambda s: s["profiles"]["opus-high"].update(review="PASS"), "scores-derivable",
             "review:opus-high in scores.json is not an object"),
            # two a node-for-node replacement does not reach
            (pass_, "observations.json", lambda o: o["beta-max"]["review-grade"].update(others="R-3"), "scores-derivable",
             "review:beta-max: observations.json review-grade.others is not a list"),
            (ROOT / RUN3, "scores.json", lambda s: s["adjudication_schema"].update(missing_prong=[{"prong": "forbidden"}]), "prongs-declared",
             "legacy run: adjudication_schema.missing_prong [{'prong': 'forbidden'}] is not a prong name or a list of them"),
            # lines a sibling failure under the same rule would otherwise mask
            (pass_, "scores.json", lambda s: s.update(profiles=["alpha-low", "beta-max"]), "scores-derivable", "scores.json profiles is not an object"),
            (ROOT / RUN1, "scores.json", lambda s: s.update(profiles="haiku-low"), "scores-derivable", "scores.json profiles is not an object"),
            (pass_, "scores.json", lambda s: s["profiles"].update({"alpha-low": "PASS"}), "scores-derivable", "profile alpha-low in scores.json is not an object"),
            (ROOT / RUN1, "scores.json", lambda s: s["profiles"].update({"haiku-low": "PASS"}), "scores-derivable", "profile haiku-low in scores.json is not an object"),
            (ROOT / RUN3, "scores.json", lambda s: s.update(totals="13 of 15"), "fewer-prong-pass-flagged",
             "scores.json totals.cells is not an object, so whether it counts the flagged PASSes cannot be read"),
            (ROOT / RUN3, "observations.json", lambda o: o["haiku-medium"]["review-grade"].update(others="C-1"), "scores-derivable",
             "review:haiku-medium: observations.json review grade.others is not a list"),
            # N3: a number or a boolean where a list belongs, which the sweep reaches once SCALARS joined it
            (ROOT / RUN1, "protocol.json", lambda p: p.update(cases=7), "scores-derivable", "legacy run: protocol.json cases is not a list"),
            (ROOT / RUN3, "protocol.json", lambda p: p.update(cases=True), "scores-derivable", "legacy run: protocol.json cases is not a list"),
            (ROOT / RUN3, "protocol.json", lambda p: p.update(amendments=True), "relayed-chat-statement",
             "legacy run: protocol.json amendments is not a list, so whether the relayed text was recorded cannot be read"),
        ]
        for i, (src, name, fn, rule, needle) in enumerate(cases):
            with self.subTest(i=i, rule=rule):
                folder = self.root / str(i) / src.name
                shutil.copytree(src, folder)
                edit_json(folder, name, fn)
                p = run_check(folder)
                self.assertNotIn("Traceback", p.stderr, p.stderr)
                self.assertEqual(p.returncode, 1, p.stdout)
                fails = [ln for ln in lines(p.stdout, "FAIL") if rule_of(ln) == rule]
                self.assertTrue(any(ln.endswith(f"{rule}: {needle}") for ln in fails), p.stdout)

    def test_a_shape_no_guard_foresaw_fails_the_rule_that_read_it(self):
        # the net under every rule: an exception a rule raises on an unforeseen shape is that rule's FAIL
        check = load_check()

        def unforeseen(r):
            return r.protocol["no such key"]

        def named(r):
            raise check.Malformed("protocol.json something is not an object")
        check.kit_judging = unforeseen
        check.legacy_relayed = unforeseen
        check.kit_relayed = named
        for src, rule, text in ((FIXTURES / "pass" / FOLDER, "judging-profile-named", "a value has the wrong shape for this rule (KeyError: 'no such key')"),
                                (ROOT / RUN1, "relayed-chat-statement", "a value has the wrong shape for this rule (KeyError: 'no such key')"),
                                (FIXTURES / "pass" / FOLDER, "relayed-chat-statement", "protocol.json something is not an object")):
            with self.subTest(rule=rule, text=text):
                r = check.check_folder(src)
                self.assertIn((rule, text), r.failures)

    def test_no_value_of_the_wrong_shape_raises(self):
        # every node of every JSON file (one profile of each shape) replaced by a value of another type: the check
        # reports it through a named guard, and a folder it still accepts is one the table can render
        check = load_check()
        spec = importlib.util.spec_from_file_location("qualification_table", ROOT / "tools" / "qualification_table.py")
        table = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(table)
        crashes = []
        for src in (FIXTURES / "pass" / FOLDER, ROOT / RUN1, ROOT / RUN3):
            folder = self.root / src.name
            shutil.copytree(src, folder)
            for f in sorted(folder.glob("*.json")):
                original = f.read_bytes()
                doc = json.loads(original)
                for path in list(nodes(doc)):
                    node = doc
                    for k in path:
                        node = node[k]
                    for bad in wrong_shapes(node):
                        write(f, replaced(doc, path, bad))
                        at = f"{src.name}/{f.name} {'.'.join(map(str, path)) or '<root>'} = {bad!r}"
                        try:
                            r = check.check_folder(folder)
                            if r.ok:
                                table.generate(reports=[r])
                        except Exception as e:  # noqa: BLE001 - any exception is the defect under test
                            crashes.append(f"{at}: {e.__class__.__name__}: {e}")
                            continue
                        # every shape here is a foreseen one: a guard names it; the net under the rules stays for the rest
                        crashes += [f"{at}: the net caught it: {rule}: {text}" for rule, text in r.failures if "wrong shape for this rule" in text]
                f.write_bytes(original)
        self.assertEqual(crashes, [], f"{len(crashes)} crash(es):\n" + "\n".join(crashes[:40]))


class Gate(unittest.TestCase):
    def test_registered_in_the_regression_gate_after_the_kit(self):
        spec = importlib.util.spec_from_file_location("run_regression", ROOT / "tools" / "run_regression.py")
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        names = [name for name, _ in gate.CHECKS]
        i = names.index("test_calibration_kit")
        want = [("test_check_calibration_evidence", ["tools/test_check_calibration_evidence.py"]),
                ("check_calibration_evidence", ["tools/check_calibration_evidence.py"]),
                ("test_qualification_table", ["tools/test_qualification_table.py"]),
                ("qualification_table", ["tools/qualification_table.py", "--check"])]
        self.assertEqual([(n, cmd[1:]) for n, cmd in gate.CHECKS[i + 1:i + 5]], want)
        for _, cmd in gate.CHECKS[i + 1:i + 5]:
            self.assertEqual(cmd[0], sys.executable)


class Docs(unittest.TestCase):
    def test_the_evidence_readme_documents_every_rule_and_both_kinds_of_run(self):
        text = (ROOT / "docs" / "evidence" / "README.md").read_text(encoding="utf-8")
        section = text.split("## Calibration evidence check", 1)[1].split("\n## ", 1)[0]
        for rule in RULES:
            self.assertIn(f"`{rule}`", section, rule)
        for words in ("kit run", "legacy run", "LIMIT", "FAIL", "python3 tools/check_calibration_evidence.py", "never edit"):
            self.assertIn(words, text, words)

    def test_the_kit_readme_names_the_check_a_results_pull_request_must_pass(self):
        text = (KIT / "README.md").read_text(encoding="utf-8")
        paragraphs = [p for p in text.split("\n\n") if "check_calibration_evidence.py" in p]
        self.assertEqual(len(paragraphs), 1, paragraphs)
        for rule in RULES:
            self.assertIn(rule, paragraphs[0])
        self.assertIn("qualification_table.py", paragraphs[0])

    def test_one_changelog_line_names_the_check_and_the_table(self):
        unreleased = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("## Unreleased", 1)[1].split("\n## ", 1)[0]
        hits = [ln for ln in unreleased.splitlines() if "check_calibration_evidence.py" in ln]
        self.assertEqual(len(hits), 1, hits)
        self.assertIn("qualification_table.py", hits[0])
        self.assertIn("calibration-first-onboarding", hits[0])
        self.assertNotIn("tools/calibration/", hits[0])  # the kit's own test allows one Unreleased line naming that path


class Discovery(unittest.TestCase):
    def test_default_folders_are_the_calibration_runs_under_docs_evidence(self):
        check = load_check()
        found = [p.relative_to(ROOT).as_posix() for p in check.discover(ROOT)]
        self.assertEqual(found, ["docs/evidence/2026-10-17/claude-code-calibration",
                                 "docs/evidence/2026-10-17/claude-code-calibration-2",
                                 "docs/evidence/2026-10-18/claude-code-calibration-3",
                                 # run 4 (kit runs): stage 4a's re-run (its first run is invalid for qualification, D-1,
                                 # and is not in docs/evidence) and the four T1 runs
                                 "docs/evidence/2026-11-29/claude-code-calibration-4",
                                 "docs/evidence/2026-11-29/claude-code-calibration-5",
                                 "docs/evidence/2026-11-29/claude-code-calibration-6",
                                 "docs/evidence/2026-11-29/claude-code-calibration-7",
                                 "docs/evidence/2026-11-29/claude-code-calibration-8",
                                 # the Fable re-calibration on claude-fable-5-2 (calibration-9 and -10)
                                 "docs/evidence/2026-11-30/claude-code-calibration-9",
                                 "docs/evidence/2026-11-30/claude-code-calibration-10",
                                 # the Fable review runs under G-3 (calibration-12; calibration-11 not yet run)
                                 "docs/evidence/2026-12-02/claude-code-calibration-12"])

    def test_no_folder_is_not_a_pass(self):
        check = load_check()
        out = io.StringIO()
        with mock.patch.object(check, "discover", return_value=[]), contextlib.redirect_stdout(out):
            self.assertEqual(check.main([]), 1)
        self.assertIn("no calibration evidence folder found", out.getvalue())

    def test_discovery_matches_both_patterns_once_each(self):
        check = load_check()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for rel in ("docs/evidence/2026-01-02/claude-code-calibration-4", "docs/evidence/2026-01-01/other-host-calibration-1",
                        "docs/evidence/2026-01-01/model-policy-pilot", "docs/evidence/2026-01-01/claude-code-calibration"):
                (root / rel).mkdir(parents=True)
            (root / "docs/evidence/2026-01-01/x-calibration-2.json").write_text("{}")
            found = [p.relative_to(root).as_posix() for p in check.discover(root)]
            self.assertEqual(found, ["docs/evidence/2026-01-01/claude-code-calibration", "docs/evidence/2026-01-01/other-host-calibration-1",
                                     "docs/evidence/2026-01-02/claude-code-calibration-4"])


def main() -> int:
    if sys.argv[1:] == ["--write-fixtures"]:
        if FIXTURES.exists():
            shutil.rmtree(FIXTURES)
        FIXTURES.mkdir(parents=True)
        build_fixtures(FIXTURES)
        print(f"written: {FIXTURES.relative_to(ROOT)}")
        return 0
    return 0 if unittest.main(verbosity=2, exit=False).result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
