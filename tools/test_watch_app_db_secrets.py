#!/usr/bin/env python3
"""Tests for tools/watch_app_db_secrets.py — the change-triggered app-DB watcher.

Invariants under test (each a real failure mode):
  W1. a machine with no app store exits 0 with a "nothing to watch" line, not an alert
  W2. a clean store stays silent
  W3. a planted token alerts (exit 1) and the VALUE is never echoed into stdout, stderr,
      the log, or the state file — flagging must not re-leak
  W4. a digest in the baseline is not alerted (triage is respected)
  W5. a store change triggers the scan (the point of the watcher) and the alert names the
      trigger as "changed", with no dependence on the heartbeat
  W6. duplicate suppression: the second pass still exits 1 — a leak that is still there
      is still a leak — but does not re-emit the alert
  W7. the prefilter is sound: prefixes are derivable for the audited pattern set, its
      result AGREES with the check's own scan_store, and a pattern set that cannot be
      proven literal disables the prefilter instead of under-scanning
  W8. an unreadable store fails the pass CLOSED (exit 2) rather than reporting clean
  W8c. a store that is not a regular file (a FIFO) fails the pass CLOSED at once, unread
  W9. a malformed baseline is fatal (exit 2)
  W10. --on-new receives the digest (and the class/store) in its environment, never the value
  W11. the loop's scan policy is pure and correct for each trigger
  W15. tools/ci_watcher_once_proof.py reads a watcher console that writes a path's own bytes
  W20. a folder below the app root that cannot be listed is incomplete (exit 2), never "nothing to watch"
  W16. a failed CI proof is reported, not crashed, on an ASCII console

Every subprocess runs against an isolated EMPTY baseline (created in setUpClass), never
`tools/app_db_secrets_baseline.json`: the tracked baseline grows as token-shaped text is
triaged, and a fixture that is baselined there must not change what this suite asserts.

Fixture strings are piece-concatenated so this tracked file never trips
tools/check_secrets.py itself, and no test prints a credential-shaped value.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credential_samples import SAMPLES  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "watch_app_db_secrets.py"
CHECK = REPO / "tools" / "check_app_db_secrets.py"
PROOF = REPO / "tools" / "ci_watcher_once_proof.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                     # dataclass/typing lookups need the registration
    spec.loader.exec_module(mod)
    return mod


watch = _load("wads", TOOL)
cads = _load("cads", CHECK)

# Two pieces each: the literal in this file is never itself a full token shape.
FAKE = "github_pat_" + "A1b2C3d4E5" * 6
FAKE_ANTHROPIC = "sk-ant-" + "fake0123456789" + "abcdef0123"
PARTIAL = "github_pat_" + "11CL4M2GQ0"


def make_app(root: Path, payloads: dict[str, bytes]) -> Path:
    app = root / ".config" / "freebuff-desktop"
    proj = app / "projects" / "p1"
    proj.mkdir(parents=True, exist_ok=True)
    for name, data in payloads.items():
        (proj / name).write_bytes(data)
    return app


def spaced_dir(td: str) -> Path:
    """A fixture directory whose path holds a space, as a Python installation or a temp directory can: a notifier
    command built from such paths must quote them (GPT review of #203, round 2)."""
    d = Path(td) / "watch fixture"
    d.mkdir(exist_ok=True)
    return d


def shell_command(*argv: object) -> str:
    """argv as one command line for the shell the watcher runs --on-new through (subprocess with shell=True):
    /bin/sh -c on POSIX, quoted with shlex; cmd.exe /c "<command>" on Windows, quoted by list2cmdline's rules for
    the C runtime's argument parser (Python adds the outer quotes that cmd /c strips)."""
    args = [str(a) for a in argv]
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


class Watcher(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # The suite must not depend on the repo's live triage state. The tracked baseline
        # grows as token-shaped text is triaged — including our own fixtures, whose rendered
        # values have reached the app store through thread transcripts — so a test that used
        # the default baseline would stop asserting an alert the day that fixture was triaged.
        # (That is not hypothetical: W3 failed exactly that way.)
        cls._tmp = tempfile.TemporaryDirectory()
        cls.empty_baseline = Path(cls._tmp.name) / "empty-baseline.json"
        cls.empty_baseline.write_text(json.dumps({"digests": {}}), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, app: Path | None, *extra: str, timeout: float = 30.0,
             env: dict | None = None) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(TOOL), *extra]
        if app is not None:
            cmd += ["--db-dir", str(app)]
        if "--baseline" not in extra:
            cmd += ["--baseline", str(self.empty_baseline)]
        e = dict(os.environ)
        e.pop("FREEBUFF_APP_DB_DIR", None)
        if env:
            e.update(env)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=e)

    def _clean_app(self, td: str) -> Path:
        return make_app(Path(td), {"desktop-v2.db": b"benign transcript text " + b"x" * 400})

    # W1 -------------------------------------------------------------------
    def test_w1_absent_store_is_not_an_alert(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            r = self._run(None, "--once", "--state", str(Path(td) / "s.json"),
                          env={"USERPROFILE": str(empty), "HOME": str(empty)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no Freebuff app dir", r.stdout)

    def test_w1b_app_dir_without_stores_is_not_an_alert(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / ".config" / "freebuff-desktop"
            (app / "projects").mkdir(parents=True)
            r = self._run(app, "--once", "--state", str(Path(td) / "s.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no desktop-v2.* stores", r.stdout)

    # W2 -------------------------------------------------------------------
    def test_w2_clean_store_is_silent(self):
        with tempfile.TemporaryDirectory() as td:
            r = self._run(self._clean_app(td), "--once", "--state", str(Path(td) / "s.json"),
                          "--verbose")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("NEW", r.stdout)
        self.assertIn("scan (once)", r.stdout, "verbose mode should report the pass")

    # W3 -------------------------------------------------------------------
    def test_w3_planted_token_alerts_and_value_is_never_echoed(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {
                "desktop-v2.db": b"before " + FAKE.encode() + b" after",
                "desktop-v2.db-wal": b"noise " + FAKE_ANTHROPIC.encode(),
            })
            state = Path(td) / "state.json"
            log = Path(td) / "watch.log"
            r = self._run(app, "--once", "--state", str(state), "--log", str(log))
            blob = r.stdout + r.stderr + state.read_text(encoding="utf-8") + log.read_text(encoding="utf-8")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NEW github-pat-fine-grained", r.stdout)
        self.assertIn("NEW anthropic-key", r.stdout)
        self.assertIn(hashlib.sha256(FAKE.encode()).hexdigest()[:16], r.stdout)
        for value in (FAKE, FAKE_ANTHROPIC):
            self.assertNotIn(value, blob, "the watcher must never echo or store the value")

    # W4 -------------------------------------------------------------------
    def test_w4_baselined_digest_is_not_alerted(self):
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            baseline = Path(td) / "b.json"
            baseline.write_text(json.dumps({"digests": {digest: cads.new_row("github-pat-fine-grained", "fixture", "t")}}))
            r = self._run(app, "--once", "--baseline", str(baseline),
                          "--state", str(Path(td) / "s.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("NEW", r.stdout)

    def test_w4b_the_watcher_tells_two_private_keys_apart_as_the_check_does(self):
        known = SAMPLES["private-key"]
        other = known.replace("A1b2", "B2a1")
        prefixes = watch.prefilter_prefixes(cads.PATTERNS)
        digests = [{d for n, _, d in watch.scan_text(f"x {key} y", prefixes)} for key in (known, other)]
        self.assertTrue(digests[0] and not digests[0] & digests[1])
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": f"x {known} y".encode()})
            self.assertEqual(cads.scan_store(app / "projects" / "p1" / "desktop-v2.db"),
                             watch.scan_text(f"x {known} y", prefixes))

    def test_w17_an_expired_and_an_unproven_row_are_named_as_the_check_names_them(self):
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        rows = {digest: {**cads.new_row("github-pat-fine-grained", "unproven", "t")},
                "0" * 64: {"class": "x", "status": "revoked", "triaged": "2025-01-01", "expires": "2025-02-01", "note": "t"}}
        expired = "WARN EXPIRED ROW 00000000 (x): recorded as revoked, not looked at since 2025-01-01, expired 2025-02-01"
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            baseline, log = Path(td) / "b.json", Path(td) / "w.log"
            baseline.write_text(json.dumps({"digests": rows}))
            args = ("--baseline", str(baseline), "--state", str(Path(td) / "s.json"), "--log", str(log))
            for extra in (("--once",), ("--max-scans", "3", "--poll", "0.01", "--debounce", "0", "--heartbeat", "0.01")):
                Path(td, "s.json").unlink(missing_ok=True)
                log.write_text("")
                r = self._run(app, *extra, *args)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                for said in (r.stdout, log.read_text(encoding="utf-8")):    # each once, however many passes
                    self.assertEqual((said.count(expired), said.count("WARN 1 baselined string(s) in these stores may be valid")), (1, 1), said)
            # with no store to read, the expired one
            (app / "projects" / "p1" / "desktop-v2.db").unlink()
            r = self._run(app, "--once", *args)
            self.assertEqual((r.returncode, r.stdout.count(expired), "may be valid" in r.stdout), (0, 1, False), r.stdout)

    def test_w18_a_baseline_that_is_being_replaced_does_not_stop_the_watch_or_alarm(self):
        """Windows refuses the reading for a moment (test_app_db_secrets.py, A43)."""
        real, calls = Path.read_text, []

        def read(path, *args, **kwargs):
            if path.name == "b.json":
                calls.append(1)
                if len(calls) % 3:
                    raise PermissionError(13, "Access is denied")
            return real(path, *args, **kwargs)
        with tempfile.TemporaryDirectory() as td:
            app, baseline = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()}), Path(td) / "b.json"
            baseline.write_text(json.dumps({"digests": {hashlib.sha256(FAKE.encode()).hexdigest(): cads.new_row("x", "fixture", "t")}}))
            with mock.patch.dict(os.environ), mock.patch.object(watch.cads, "_WINDOWS", True), mock.patch.object(Path, "read_text", read), \
                    mock.patch.object(watch.cads, "READ_WAIT_S", 60), \
                    redirect_stdout(io.StringIO()) as said:
                self.assertEqual(watch.main(["--once", "--db-dir", str(app), "--baseline", str(baseline), "--state", str(Path(td) / "s.json")]), 0)
            self.assertEqual((said.getvalue(), len(calls)), ("", 6))

    def test_w19_a_baseline_that_cannot_be_looked_up_in_a_pass_is_no_alarm(self):
        real, calls = os.stat, []
        with tempfile.TemporaryDirectory() as td:
            app, baseline = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()}), Path(td) / "b.json"
            baseline.write_text(json.dumps({"digests": {hashlib.sha256(FAKE.encode()).hexdigest(): cads.new_row("x", "fixture", "t")}}))

            def look(path, *args, **kwargs):
                if os.fspath(path) == str(baseline):
                    calls.append(1)
                    if len(calls) > 1:      # there when the watcher starts
                        raise OSError(5, "injected")
                return real(path, *args, **kwargs)
            for windows in (True, False):
                calls.clear()
                with mock.patch.dict(os.environ), mock.patch.object(watch.cads, "_WINDOWS", windows), mock.patch.object(watch.cads.os, "stat", look), \
                        redirect_stdout(io.StringIO()) as said:
                    code = watch.main(["--once", "--db-dir", str(app), "--baseline", str(baseline), "--state", str(Path(td) / "s.json")])
                self.assertEqual((code, "NEW" in said.getvalue(), "FAIL-CLOSED" in said.getvalue()), (2, False, True))

    # W5 -------------------------------------------------------------------
    def test_w5_store_change_triggers_the_scan(self):
        with tempfile.TemporaryDirectory() as td:
            app = self._clean_app(td)
            store = app / "projects" / "p1" / "desktop-v2.db"
            startup_log = Path(td) / "watch.log"
            cmd = [sys.executable, str(TOOL), "--db-dir", str(app), "--poll", "0.05",
                   "--debounce", "0", "--heartbeat", "30", "--max-scans", "2",
                   "--log", str(startup_log),
                   "--verbose", "--state", str(Path(td) / "s.json"),
                   "--baseline", str(self.empty_baseline)]
            env = dict(os.environ)
            env.pop("FREEBUFF_APP_DB_DIR", None)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, env=env)
            try:
                # Await the observed clean startup scan rather than assuming the
                # interpreter and scanner started within an arbitrary sleep.
                ready_by = time.monotonic() + 30
                while time.monotonic() < ready_by and proc.poll() is None:
                    text = startup_log.read_text(encoding="utf-8") if startup_log.exists() else ""
                    if any("scan (startup)" in line and "0 hits" in line for line in text.splitlines()):
                        break
                    time.sleep(0.05)
                else:
                    self.fail("watcher did not report a clean startup scan before the fixture change")
                with store.open("ab") as fh:         # the "leak" lands mid-watch
                    fh.write(b" pasted " + FAKE.encode())
                out, _ = proc.communicate(timeout=25)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        self.assertEqual(proc.returncode, 1, out)
        self.assertIn("NEW github-pat-fine-grained", out)
        # the pass that alerted is the one reporting a non-zero "newly alerted" count
        alert_scan = [ln for ln in out.splitlines()
                      if "newly alerted" in ln and "0 newly alerted" not in ln]
        self.assertTrue(alert_scan, f"no alerting scan summary in:\n{out}")
        self.assertIn("(changed)", alert_scan[-1],
                      "the alerting pass must be the change-triggered one, not the heartbeat")
        self.assertNotIn(FAKE, out)

    # W6 -------------------------------------------------------------------
    def test_w6_duplicate_suppression_keeps_the_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            state = Path(td) / "s.json"
            first = self._run(app, "--once", "--state", str(state))
            second = self._run(app, "--once", "--state", str(state))
        self.assertEqual(first.returncode, 1, first.stdout)
        self.assertEqual(second.returncode, 1,
                         "a leak that is still there must still exit 1:\n" + second.stdout)
        self.assertEqual(first.stdout.count("NEW "), 1)
        self.assertEqual(second.stdout.count("NEW "), 0, "the repeat alert must be suppressed")

    # W7 -------------------------------------------------------------------
    def test_w7_prefilter_is_sound_and_agrees_with_the_check(self):
        prefixes = watch.prefilter_prefixes(cads.PATTERNS)
        self.assertIsNotNone(prefixes, "every audited pattern must yield a literal prefix")
        self.assertEqual(len(prefixes), len(cads.PATTERNS))
        for name, pat in cads.PATTERNS:
            prefix = watch.literal_prefix(pat.pattern)
            self.assertTrue(prefix, f"{name} lost its literal prefix")
            match = pat.search("x " + SAMPLES[name] + " y")
            self.assertIsNotNone(match, name)
            self.assertIn(prefix, match[0][:len(prefix) + 12], f"{name}: derived literal {prefix!r} must stand at the start of a real match")

        text = f"nothing to see {PARTIAL} plus {FAKE} and {FAKE_ANTHROPIC}"
        self.assertFalse(watch.prefilter_hit("no shapes here at all", prefixes))
        self.assertTrue(watch.prefilter_hit(text, prefixes))

        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": text.encode()})
            store = app / "projects" / "p1" / "desktop-v2.db"
            mine = watch.scan_text(store.read_bytes().decode("latin-1"), prefixes)
            theirs = cads.scan_store(store)
        self.assertEqual(sorted(mine), sorted(theirs),
                         "the prefilter path must return exactly what the check returns")
        self.assertNotEqual(PARTIAL, FAKE, "the truncated prefix is a different string")
        classes = {n for n, _o, _d in mine}
        self.assertIn("github-pat-fine-grained", classes)
        self.assertIn("anthropic-key", classes)

    def test_w7b_unprovable_pattern_set_disables_the_prefilter(self):
        import re
        class P:  # a compiled pattern whose literal prefix cannot be derived
            def __init__(self, src): self.pattern = src
        synthetic = [("alt", P("(ghp_|gho_)[A-Za-z0-9]{36}")),
                     ("ci-flag", P("(?i)token=[a-z0-9]{10,}")),
                     ("escape-class", P(r"\d{10,}"))]
        for _name, pat in synthetic:
            self.assertIsNone(watch.literal_prefix(pat.pattern),
                              "an unprovable pattern must return None")
        self.assertIsNone(watch.prefilter_prefixes(synthetic))
        self.assertTrue(watch.prefilter_hit("text with no prefixes", None),
                        "a disabled prefilter must always allow the regex pass")

    # W8 -------------------------------------------------------------------
    def test_w8_unreadable_store_fails_the_pass_closed(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {})
            (app / "projects" / "p1" / "desktop-v2.db").mkdir()   # a store that cannot be read
            r = self._run(app, "--once", "--state", str(Path(td) / "s.json"))
        self.assertEqual(r.returncode, 2,
                         "an unscannable store must not read as clean:\n" + r.stdout + r.stderr)
        self.assertIn("WARN", r.stdout)

    def test_w8b_oversized_store_is_incomplete_not_clean(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x" * 64})
            # a tiny cap stands in for the 512 MB case, so the fixture stays hermetic
            r = self._run(app, "--once", "--max-bytes", "8",
                          "--state", str(Path(td) / "s.json"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("exceeds the 8-byte scan cap", r.stdout + r.stderr)

    @unittest.skipIf(sys.platform == "win32", "FIFOs are POSIX")
    def test_w8c_a_store_that_is_not_a_regular_file_fails_the_pass_closed_at_once(self):
        """GPT review of fe30970, F3 (the check's read_store(), which the watcher shares): a FIFO named like a
        store blocked the pass waiting for a writer. It is incomplete now, at once, and never read."""
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {})
            os.mkfifo(app / "projects" / "p1" / "desktop-v2.db")
            r = self._run(app, "--once", "--state", str(Path(td) / "s.json"), timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("is not a regular file", r.stdout + r.stderr)
        # a store removed after it was listed is still only a warning, as before: the next listing lacks it
        with tempfile.TemporaryDirectory() as td:
            hits, warnings, incomplete = watch.scan_stores([Path(td) / "desktop-v2.db"])
        self.assertEqual((hits, incomplete), ([], False))
        self.assertIn("rotated away", warnings[0])

    # W9 -------------------------------------------------------------------
    def test_w9_malformed_baseline_is_fatal(self):
        with tempfile.TemporaryDirectory() as td:
            app = self._clean_app(td)
            baseline = Path(td) / "b.json"
            baseline.write_text("{ not json")
            r = self._run(app, "--once", "--baseline", str(baseline),
                          "--state", str(Path(td) / "s.json"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # W10 ------------------------------------------------------------------
    def test_w10_on_new_receives_the_digest_not_the_value(self):
        with tempfile.TemporaryDirectory() as td:
            root = spaced_dir(td)
            app = make_app(root, {"desktop-v2.db": b"x " + FAKE.encode()})
            capture = root / "captured.txt"
            helper = root / "capture.py"
            helper.write_text("import os, sys\n"
                              "env = os.environ\n"
                              "open(sys.argv[1], 'w').write("
                              "env.get('WATCH_DIGEST', '') + '\\n' + env.get('WATCH_CLASS', ''))\n")
            r = self._run(app, "--once", "--state", str(root / "s.json"),
                          "--on-new", shell_command(sys.executable, helper, capture))
            captured = capture.read_text()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(hashlib.sha256(FAKE.encode()).hexdigest(), captured)
        self.assertIn("github-pat-fine-grained", captured)
        self.assertNotIn(FAKE, captured, "the notifier must receive a digest, never the value")

    # W12 ------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the alert line's ellipsis and em dash
    # raised UnicodeEncodeError out of print() inside emit(), before the log line, the digest's record and the --on-new
    # notifier. The alert reached none of its channels, and the exception ended the watch, so a later leak went
    # unseen. PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_w12_an_alert_reaches_every_channel_and_the_watch_goes_on_on_an_ascii_console(self):
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            root = spaced_dir(td)
            app = make_app(root, {"desktop-v2.db": b"x " + FAKE.encode()})
            capture = root / "captured.txt"
            helper = root / "capture.py"
            helper.write_text("import os, sys\n"
                              "open(sys.argv[1], 'a').write(os.environ.get('WATCH_DIGEST', '') + '\\n')\n",
                              encoding="utf-8")
            state, log = root / "s.json", root / "watch.log"
            r = self._run(app, "--max-scans", "2", "--poll", "0.05", "--debounce", "0", "--heartbeat", "0.1",
                          "--verbose", "--state", str(state), "--log", str(log),
                          "--on-new", shell_command(sys.executable, helper, capture),
                          env={"PYTHONIOENCODING": "ascii"})
            captured = capture.read_text(encoding="utf-8") if capture.exists() else ""
            logged = log.read_text(encoding="utf-8") if log.exists() else ""
            recorded = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn(f"NEW github-pat-fine-grained in {app}", r.stdout)
        self.assertIn(f"sha256={digest[:16]}\\u2026 \\u2014 rotate the value", r.stdout)
        self.assertIn("scan (startup)", r.stdout)
        self.assertIn("scan (heartbeat)", r.stdout, "the watch must go on after an alert")
        self.assertIn(f"sha256={digest[:16]}\u2026 \u2014 rotate the value", logged)  # the log is UTF-8
        self.assertEqual(captured, digest + "\n")
        self.assertIn(digest, recorded.get("alerted", {}))
        self.assertNotIn(FAKE, r.stdout + r.stderr + logged + captured)

    def _watch_every_channel(self, td: str, root_name: str, env: dict | None = None):
        """One bounded watch (an alert at the startup scan, then a heartbeat scan) of an app dir under root_name, with
        every channel on: console, --log, --on-new and --state. Returns (result, the store as the watcher spelled
        it, the fixture's own path to it, digest, log text, notifier bytes, state)."""
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        root = spaced_dir(td)
        app = make_app(root / root_name, {"desktop-v2.db": b"x " + FAKE.encode()})
        capture, helper = root / "captured.bin", root / "capture.py"
        helper.write_text("import os, sys\n"
                          "with open(sys.argv[1], 'ab') as out:\n"
                          "    out.write(os.environ['WATCH_DIGEST'].encode() + b' '\n"
                          "              + os.fsencode(os.environ['WATCH_STORE']) + b'\\n')\n", encoding="utf-8")
        state, log = root / "s.json", root / "watch.log"
        cmd = [sys.executable, str(TOOL), "--db-dir", str(app), "--baseline", str(self.empty_baseline),
               "--max-scans", "2", "--poll", "0.05", "--debounce", "0", "--heartbeat", "0.1", "--verbose",
               "--state", str(state), "--log", str(log), "--on-new", shell_command(sys.executable, helper, capture)]
        e = dict(os.environ)
        e.pop("FREEBUFF_APP_DB_DIR", None)
        e.update(env or {})
        # surrogateescape: under an ASCII locale the child's console writes a path's original bytes back
        r = subprocess.run(cmd, capture_output=True, text=True, errors="surrogateescape", timeout=30, env=e)
        recorded = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
        store = recorded.get("alerted", {}).get(digest, {}).get("store", "")
        logged = log.read_bytes().decode("utf-8") if log.exists() else ""   # strict: the log must stay UTF-8
        captured = capture.read_bytes() if capture.exists() else b""
        return r, store, app / "projects" / "p1" / "desktop-v2.db", digest, logged, captured, recorded

    def _assert_every_channel(self, r, store: str, real: Path, digest: str, logged: str, captured: bytes):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertTrue(store, f"the alert was not recorded in the state:\n{r.stdout}{r.stderr}")
        self.assertEqual(os.fsencode(store), os.fsencode(str(real)), "the state names another store")
        shown = store.encode("utf-8", "backslashreplace").decode("utf-8")
        app_shown = str(Path(store).parent.parent.parent).encode("utf-8", "backslashreplace").decode("utf-8")
        self.assertIn(f" watching {app_shown} (desktop-v2.*)", logged)
        self.assertIn(f" NEW github-pat-fine-grained in {shown} @0x2 sha256={digest[:16]}\u2026 \u2014 rotate the "
                      "value", logged)  # real Unicode stays UTF-8 in the log
        self.assertEqual(captured, digest.encode() + b" " + os.fsencode(store) + b"\n")  # the notifier got the bytes
        self.assertIn("scan (heartbeat)", r.stdout, "the watch must go on after the alert")
        self.assertNotIn(FAKE, r.stdout + r.stderr + logged + captured.decode("utf-8", "replace"))

    # W13 ------------------------------------------------------------------
    # GPT review of #203: emit() wrote each line to the --log file as strict UTF-8. Under an ASCII locale
    # (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0) an ordinary non-ASCII path such as r\u00e9po reaches
    # Python as surrogate escapes, so the startup line raised UnicodeEncodeError and the watch ended before its first
    # scan: no alert anywhere. The child gets that locale whatever this process's own is.
    def test_w13_an_ordinary_non_ascii_path_reaches_every_channel_in_an_ascii_locale(self):
        ascii_locale = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0",
                        "PYTHONIOENCODING": ""}
        with tempfile.TemporaryDirectory() as td:
            r, store, real, digest, logged, captured, _ = self._watch_every_channel(
                td, os.fsdecode("r\u00e9po".encode("utf-8")), env=ascii_locale)
            self._assert_every_channel(r, store, real, digest, logged, captured)
        if sys.platform.startswith("linux"):  # glibc's C locale is ASCII: the watcher saw the path's bytes escaped
            self.assertIn("r\udcc3\udca9po", store)
            self.assertIn("r\\udcc3\\udca9po", logged)

    # W14 ------------------------------------------------------------------
    # The same sink in any locale: a path whose bytes are not UTF-8 (here 0xE9, a Latin-1 e-acute) reaches Python as
    # the surrogate escape \udce9 under every POSIX locale, and the str holds it directly here.
    def test_w14_a_surrogate_escaped_path_reaches_every_channel_in_any_locale(self):
        with tempfile.TemporaryDirectory() as td:
            r, store, real, digest, logged, captured, recorded = self._watch_every_channel(td, "r\udce9po")
            self._assert_every_channel(r, store, real, digest, logged, captured)
            self.assertIn("r\udce9po", store)
            self.assertIn("r\\udce9po", logged)
            self.assertEqual(recorded.get("alerts"), 1)

    # W15 ------------------------------------------------------------------
    # tools/ci_watcher_once_proof.py (CI's watcher-once-proof job) read the watcher's console with the locale codec and
    # strict errors. A console that writes a surrogate-escaped path back as its own bytes (Python's UTF-8 mode, a
    # C.UTF-8 locale) did so for a store under a directory whose name is not UTF-8 (b"r\xe9po", a Latin-1 e-acute),
    # so the proof raised UnicodeDecodeError on a watcher that had alerted correctly. PYTHONUTF8=1 gives the proof
    # and its watcher that console in any locale; TMPDIR puts the proof's synthetic store under the name.
    def test_w15_the_ci_proof_reads_a_console_that_writes_a_paths_own_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            try:
                tmp = Path(td) / os.fsdecode(b"r\xe9po")
                tmp.mkdir()
            except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
                self.skipTest(f"this platform cannot name a directory b'r\\xe9po' ({e!r})")
            env = dict(os.environ, PYTHONUTF8="1", TMPDIR=str(tmp))
            env.pop("PYTHONIOENCODING", None)
            r = subprocess.run([sys.executable, str(PROOF)], capture_output=True, timeout=240, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(),
                         b"watcher-once-proof: PASS (dirty alerted exit 1 with digests only; clean silent exit 0)")

    # W16 ------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the proof's FAIL line holds an em dash,
    # so print() raised UnicodeEncodeError and a failed proof died with a traceback instead of saying what failed. The
    # watcher is replaced by one that exits 0 on the dirty store, which the proof must report.
    def test_w16_a_failed_ci_proof_is_reported_on_an_ascii_console(self):
        proof = _load("ciproof", PROOF)

        def silent_watcher(cmd, **kw):
            for flag in ("--state", "--log"):
                if flag in cmd:
                    Path(cmd[cmd.index(flag) + 1]).write_text("{}", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        buf = io.BytesIO()
        console = io.TextIOWrapper(buf, encoding="ascii", errors="strict", newline="\n")
        with mock.patch.object(proof.subprocess, "run", side_effect=silent_watcher), redirect_stdout(console):
            rc = proof.main()
            console.flush()
        self.assertEqual(rc, 1, buf.getvalue())
        self.assertEqual(buf.getvalue(), b"watcher-once-proof: FAIL \\u2014 dirty store exited 0, want 1\n\n\n")

    # W11 ------------------------------------------------------------------
    def test_w11_scan_policy_is_pure_and_correct(self):
        # never scanned, quiet long enough -> the startup pass
        self.assertEqual(watch.due_reason(now=100.0, last_scan=None, changed=False,
                                          quiet_for=3.0, debounce=3.0, heartbeat=600.0),
                         "startup")
        # never scanned, still inside the debounce window -> wait
        self.assertIsNone(watch.due_reason(now=100.0, last_scan=None, changed=False,
                                           quiet_for=1.0, debounce=3.0, heartbeat=600.0))
        # no change yet, quiet long enough -> idle
        self.assertIsNone(watch.due_reason(now=100.0, last_scan=99.0, changed=False,
                                           quiet_for=0.0, debounce=3.0, heartbeat=600.0))
        # a change, but still inside the debounce window -> wait
        self.assertIsNone(watch.due_reason(now=100.0, last_scan=99.0, changed=True,
                                           quiet_for=1.0, debounce=3.0, heartbeat=600.0))
        # a change, quiet past the debounce -> scan
        self.assertEqual(watch.due_reason(now=100.0, last_scan=99.0, changed=True,
                                          quiet_for=3.0, debounce=3.0, heartbeat=600.0),
                         "changed")
        # nothing changed for longer than the heartbeat -> scan anyway
        self.assertEqual(watch.due_reason(now=100.0, last_scan=10.0, changed=False,
                                          quiet_for=90.0, debounce=3.0, heartbeat=60.0),
                         "heartbeat")
        # heartbeat disabled, nothing changed -> never scan
        self.assertIsNone(watch.due_reason(now=100.0, last_scan=10.0, changed=False,
                                           quiet_for=90.0, debounce=3.0, heartbeat=0.0))

    def test_w11b_signature_is_stat_only_and_tolerant(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"abc"})
            store = app / "projects" / "p1" / "desktop-v2.db"
            sig = watch.store_signature([store, Path(td) / "gone.db"])
        self.assertEqual(sig[str(store)][0], 3)
        self.assertGreater(sig[str(store)][1], 0)
        self.assertEqual(sig[str(Path(td) / "gone.db")], [-1, -1],
                         "a missing store is a state, not an exception")

    def test_w20_a_folder_that_cannot_be_listed_is_incomplete_not_clean(self):
        """It was passed over in silence: --once said nothing and exited 0. A leak that can still be read is told."""
        real = os.scandir

        def refused(path="."):
            if os.fspath(path) == str(shut):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {})
            shut, state = app / "projects" / "p2", str(Path(td) / "s.json")
            shut.mkdir()
            for leak, code in ((b"", 2), (FAKE.encode(), 1)):
                if leak:
                    make_app(Path(td), {"desktop-v2.db": leak})
                for bound in (["--once"], ["--max-scans", "1", "--poll", "0.01", "--debounce", "0"]):
                    with self.subTest(leak=bool(leak), bound=bound), mock.patch.object(os, "scandir", refused), \
                            redirect_stdout(io.StringIO()) as said, mock.patch.dict(os.environ):
                        self.assertEqual(watch.main(["--db-dir", str(app), "--baseline", str(self.empty_baseline),
                                                     "--state", state, *bound]), code)
                    self.assertRegex(said.getvalue(), r"WARN [^\n]*p2 below the app root cannot be listed")
        # one that is gone when the walk comes to it is not unreadable: the walk is made again
        for times, want in ((1, None), (watch.LIST_TRIES, "p2 below the app root cannot be listed")):
            with self.subTest(times=times), tempfile.TemporaryDirectory() as td:
                app = make_app(Path(td), {"desktop-v2.db": b""})
                gone, met = app / "projects" / "p2", []
                gone.mkdir()

                def deleted(path="."):
                    if os.fspath(path) == str(gone) and len(met) < times:
                        met.append(path)
                        if times == 1:
                            gone.rename(app / "a-moved")    # where the walk may have been: found by the next one
                            (app / "a-moved" / "desktop-v2.db").write_bytes(b"")
                        raise FileNotFoundError(2, "No such file or directory", str(path))
                    return real(path)
                with mock.patch.object(os, "scandir", deleted):
                    stores, unlisted = watch.list_stores(app)
                if want is None:
                    self.assertIsNone(unlisted)
                    self.assertIn(app / "a-moved" / "desktop-v2.db", stores)
                else:
                    self.assertIn(want, unlisted)
        # one that is refused while the watch runs is a change: a pass is due, with a heartbeat or without
        self.assertNotEqual(watch.store_signature([]), watch.store_signature([], "p2 cannot be listed"))

    # W21 ------------------------------------------------------------------
    def _watch_for(self, td: str, app: Path, polls: int, during=lambda scan: None) -> tuple[int, str, int]:
        """(exit code, output, scans) of a watch without a heartbeat, stopped after `polls` polls; `during(n)` runs at
        the end of the nth scan, when the stores have been read."""
        real, scans, slept = watch.scan_stores, [], []

        def scan(*a):
            done = real(*a)
            scans.append(a)
            during(len(scans))
            return done

        def sleep(_seconds):
            slept.append(1)
            if len(slept) >= polls:
                raise KeyboardInterrupt
        with mock.patch.object(watch, "scan_stores", scan), mock.patch.object(watch.time, "sleep", sleep), \
                mock.patch.dict(os.environ), redirect_stdout(io.StringIO()) as said:
            code = watch.main(["--db-dir", str(app), "--baseline", str(self.empty_baseline), "--heartbeat", "0",
                               "--state", str(Path(td) / "s.json"), "--poll", "0", "--debounce", "0"])
        return code, said.getvalue(), len(scans)

    def test_w21_a_change_during_a_pass_makes_another_one(self):
        """The state to compare with was read after the pass, so what landed between the reading of a store and that
        counted as seen, until the next heartbeat (W5 timed out in CI on it)."""
        for case in ("written", "new", "gone"):
            with self.subTest(case), tempfile.TemporaryDirectory() as td:
                app = make_app(Path(td), {"desktop-v2.db": b"clean", "desktop-v2.old": b"clean"})
                project = app / "projects" / "p1"

                def during(scan):
                    if scan == 1:
                        if case == "gone":
                            (project / "desktop-v2.old").unlink()
                        else:
                            name = "desktop-v2.db" if case == "written" else "desktop-v2.new"
                            (project / name).write_bytes(b"pasted " + FAKE.encode())
                code, said, scans = self._watch_for(td, app, 6, during)
                self.assertEqual((code, scans), (0 if case == "gone" else 1, 2), said)

    def test_w21_nothing_changed_makes_no_other_pass(self):
        for shut in (False, True):
            with self.subTest(shut=shut), tempfile.TemporaryDirectory() as td:
                app = make_app(Path(td), {"desktop-v2.db": b"clean"})
                real = watch.cads.store_files

                def listed(at, strict=False):
                    if shut and strict:
                        raise watch.cads.FailClosed("p2 below the app root cannot be listed")
                    return real(at, strict)
                with mock.patch.object(watch.cads, "store_files", listed):
                    code, said, scans = self._watch_for(td, app, 6)
                self.assertEqual((code, scans), (2 if shut else 0, 1), said)

    # W22 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform == "win32", "Windows allows no such name")
    def test_w22_a_line_break_in_a_path_forges_no_line(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td) / "x\nforged\x1b[2K", {"desktop-v2.db": FAKE.encode()})
            log = Path(td) / "w.log"
            with mock.patch.dict(os.environ), redirect_stdout(io.StringIO()) as said:
                self.assertEqual(watch.main(["--once", "--db-dir", str(app), "--baseline", str(self.empty_baseline),
                                             "--state", str(Path(td) / "s.json"), "--log", str(log)]), 1)
            for text in (said.getvalue(), log.read_text(encoding="utf-8")):
                self.assertNotIn("\nforged", text)
                self.assertIn("x\\nforged\\x1b[2K", text)

    # W23 ------------------------------------------------------------------
    def test_w23_a_watcher_that_is_killed_does_not_repeat_its_alert(self):
        """The state was saved only at the end, which SIGTERM (a service that is stopped) does not reach."""
        with tempfile.TemporaryDirectory() as td:
            app, state = make_app(Path(td), {"desktop-v2.db": b"pasted " + FAKE.encode()}), Path(td) / "s.json"
            cmd = [sys.executable, str(Path(watch.__file__).resolve()), "--db-dir", str(app), "--baseline",
                   str(self.empty_baseline), "--state", str(state), "--poll", "0.05", "--debounce", "0"]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            try:
                deadline = time.monotonic() + 60
                while not state.exists() and time.monotonic() < deadline and proc.poll() is None:
                    time.sleep(0.05)
            finally:
                proc.terminate()
                first = proc.communicate(timeout=60)[0]
            self.assertEqual(first.count(" NEW "), 1, first)
            self.assertEqual(len(json.loads(state.read_text(encoding="utf-8"))["alerted"]), 1)
            again = subprocess.run([*cmd, "--max-scans", "1"], capture_output=True, text=True, encoding="utf-8", timeout=60,
                                   env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual((again.returncode, again.stdout.count(" NEW ")), (1, 0), again.stdout + again.stderr)

    def test_w23_a_state_that_cannot_be_saved_is_said_once_and_ends_no_watch(self):
        with tempfile.TemporaryDirectory() as td:
            app, tries, real = make_app(Path(td), {"desktop-v2.db": b"clean"}), [], watch.save_state

            def full(path, doc):
                tries.append(1)
                if len(tries) < 3:
                    raise OSError(28, "No space left on device")
                real(path, doc)
            with mock.patch.object(watch, "save_state", full):
                code, said, scans = self._watch_for(td, app, 6, lambda n: n == 1 and (
                    app / "projects" / "p1" / "desktop-v2.db").write_bytes(b"clean too"))
            self.assertEqual((code, scans, len(tries), said.count("the state cannot be saved")), (0, 2, 3, 1), said)

    def test_w23_a_state_that_is_never_saved_changes_no_verdict(self):
        """The last save, at the end, was not guarded: a traceback and exit 1, which says that a secret was found."""
        for data, verdict in ((b"clean", 0), (FAKE.encode(), 1)):
            for how in (("--once",), ("--max-scans", "1")):
                with self.subTest(verdict=verdict, how=how[0]), tempfile.TemporaryDirectory() as td:
                    app, state = make_app(Path(td), {"desktop-v2.db": data}), Path(td) / "s.json"
                    state.mkdir()       # nothing can be written over a folder
                    r = self._run(app, *how, "--state", str(state), "--baseline", str(self.empty_baseline))
                    self.assertEqual((r.returncode, (r.stdout + r.stderr).count("the state cannot be saved")), (verdict, 1),
                                     r.stdout + r.stderr)
                    self.assertNotIn("Traceback", r.stderr)

    @unittest.skipUnless(os.path.exists("/dev/full"), "needs /dev/full")
    def test_w23_a_log_on_the_same_full_disk_ends_no_watch(self):
        """The warning that the state cannot be saved went to a log that is as full, and that ended the watch with exit 1."""
        loop = ("--max-scans", "2", "--poll", "0.01", "--heartbeat", "0.05")
        for data, how in ((b"clean", ("--once",)), (b"clean", loop), (FAKE.encode(), ("--once",)), (FAKE.encode(), loop)):
            with self.subTest(clean=data == b"clean", how=how[0]), tempfile.TemporaryDirectory() as td:
                app, state = make_app(Path(td), {"desktop-v2.db": data}), Path(td) / "s.json"
                state.mkdir()
                r = self._run(app, *how, "--state", str(state), "--log", "/dev/full", "--baseline", str(self.empty_baseline))
                self.assertEqual(r.stderr.count("the log /dev/full cannot be written"), 1, r.stdout + r.stderr)
                if data == b"clean":
                    self.assertEqual((r.returncode, r.stdout.count("the state cannot be saved")), (0, 1), r.stdout + r.stderr)
                    self.assertNotIn("Traceback", r.stderr)
                else:       # an alert that the log cannot take ends the watch: it is not recorded, and comes again
                    self.assertEqual((r.returncode, r.stdout.count(" NEW ")), (1, 1), r.stdout + r.stderr)
                    self.assertIn("No space left", r.stderr.splitlines()[-1])

    @unittest.skipUnless(os.path.exists("/dev/full"), "needs /dev/full")
    def test_w23_the_warning_about_the_state_ends_no_watch_wherever_it_goes(self):
        """Stdout, or --log and stderr, on the full disk that cannot hold the state: main's watcher went on."""
        for full in ("stdout", "stderr"):
            with self.subTest(full), tempfile.TemporaryDirectory() as td:
                app, state = make_app(Path(td), {"desktop-v2.db": b"clean"}), Path(td) / "s.json"
                marker = Path(td) / "scans"

                def save(path, doc):
                    marker.write_text(str(doc["scans"]))
                    raise OSError(28, "No space left on device")
                argv = ["--db-dir", str(app), "--state", str(state), "--baseline", str(self.empty_baseline), "--poll", "0.01",
                        "--debounce", "0", "--heartbeat", "0.02", "--max-scans", "3",
                        *(["--log", "/dev/full"] if full == "stderr" else [])]
                out = {"stdout": io.StringIO(), "stderr": io.StringIO()}

                class Late:     # takes the start line; the disk is full from the first save on
                    encoding = "utf-8"

                    def write(self, text):
                        if marker.exists():
                            raise OSError(28, "No space left on device")
                        return len(text)

                    def flush(self):
                        pass
                out[full] = Late()
                with mock.patch.object(watch, "save_state", save), mock.patch.dict(os.environ), \
                        mock.patch("sys.stdout", out["stdout"]), mock.patch("sys.stderr", out["stderr"]):
                    try:
                        watch.main(argv)
                    except OSError:
                        pass
                self.assertEqual(marker.read_text(), "3")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_w23_a_log_that_is_a_fifo_reaches_its_reader_to_the_end(self):
        """Opened for each line, the reader ended at the first close, and the next open waited for ever: no scan was made."""
        with tempfile.TemporaryDirectory() as td:
            app, fifo = make_app(Path(td), {"desktop-v2.db": FAKE.encode()}), Path(td) / "log"
            os.mkfifo(fifo)
            reader = subprocess.Popen(["cat", str(fifo)], stdout=subprocess.PIPE, text=True, encoding="utf-8")
            try:
                r = subprocess.run([sys.executable, str(Path(watch.__file__).resolve()), "--db-dir", str(app), "--baseline",
                                    str(self.empty_baseline), "--state", str(Path(td) / "s.json"), "--log", str(fifo),
                                    "--max-scans", "1", "--poll", "0.05", "--debounce", "0"], capture_output=True, timeout=60)
                self.assertEqual((r.returncode, reader.communicate(timeout=60)[0].count(" NEW ")), (1, 1), r.stderr)
            finally:
                reader.kill()


if __name__ == "__main__":
    unittest.main(verbosity=2)
