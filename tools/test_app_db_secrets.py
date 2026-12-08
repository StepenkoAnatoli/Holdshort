#!/usr/bin/env python3
"""Tests for tools/check_app_db_secrets.py — the pre-commit app-DB scan.

Invariants under test (each one is a real failure mode, not decoration):
  A1. a machine without the app store exits 0 with SKIP (CI runners, fresh clones)
  A2. a clean store passes
  A3. a planted credential-shaped string REFUSES the run (exit 1) and the value
      itself is never echoed into stdout/stderr (triaging must not re-leak)
  A4. a digest recorded in the baseline stops blocking (pre-triaged residue)
  A5. --update-baseline records digests (and only digests) so the next run is clean
  A6. the hook's `export HOME=<repo root>` cannot mask a real store: USERPROFILE
      wins, so a decoy app dir under HOME must not shadow the real one
  A7. an unreadable store fails CLOSED (exit 2), never "clean"
  A8. a malformed baseline fails CLOSED (exit 2) instead of silently disabling
      the allowlist
  A9. truncated token prefixes (the harmless `github_pat_` + 11 chars that a
      diagnostic once echoed) do NOT trip the scan — precision matters

Run as part of the regression gate (tools/run_regression.py). Fixture strings
are piece-concatenated so this tracked file never trips tools/check_secrets.py
itself, and no test ever prints a credential-shaped value.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check_app_db_secrets.py"
spec = importlib.util.spec_from_file_location("cads", TOOL)
cads = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cads)

# Two pieces, so the literal in this file is never itself a full token shape.
FAKE = "github_pat_" + "A1b2C3d4E5" * 6
PARTIAL = "github_pat_" + "11CL4M2GQ0"          # 11 chars after prefix: sub-threshold
FAKE_ANTHROPIC = "sk-ant-" + "fake0123456789" + "abcdef0123"


def make_app(root: Path, payloads: dict[str, bytes]) -> Path:
    """A minimal app-store fixture where the tool expects it:
    <root>/.config/freebuff-desktop/projects/p1/<name>."""
    app = root / ".config" / "freebuff-desktop"
    proj = app / "projects" / "p1"
    proj.mkdir(parents=True, exist_ok=True)
    for name, data in payloads.items():
        (proj / name).write_bytes(data)
    return app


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


class AppDbSecrets(unittest.TestCase):

    def _env(self, **overrides) -> dict:
        env = dict(os.environ)
        env.pop("FREEBUFF_APP_DB_DIR", None)
        env.update(overrides)
        return env

    def _run(self, app_dir: Path | None, baseline: Path, *extra: str,
             env: dict | None = None) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(TOOL), "--baseline", str(baseline), *extra]
        if app_dir is not None:
            cmd += ["--db-dir", str(app_dir)]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                              env=env or self._env())

    # A1 -------------------------------------------------------------------
    def test_a1_absent_store_skips(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            r = self._run(None, Path(td) / "b.json",
                          env=self._env(USERPROFILE=str(empty), HOME=str(empty)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SKIP", r.stdout)

    # A2 -------------------------------------------------------------------
    def test_a2_clean_store_passes(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"benign transcript text " + b"x" * 200})
            r = self._run(app, Path(td) / "b.json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("clean (0 new hits", r.stdout)

    # A3 -------------------------------------------------------------------
    def test_a3_planted_token_refused_and_value_not_echoed(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {
                "desktop-v2.db": b"before " + FAKE.encode() + b" after",
                "desktop-v2.db-wal": b"noise " + FAKE_ANTHROPIC.encode(),
            })
            r = self._run(app, Path(td) / "b.json")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("NEW token-shaped hit", r.stdout)
        self.assertIn("github-pat-fine-grained", r.stdout)
        self.assertIn("anthropic-key", r.stdout)
        for out in (r.stdout, r.stderr):
            self.assertNotIn(FAKE, out, "the scan must never echo the value")
            self.assertNotIn(FAKE_ANTHROPIC, out, "the scan must never echo the value")

    # A4 -------------------------------------------------------------------
    def test_a4_baselined_digest_stops_blocking(self):
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            baseline = Path(td) / "b.json"
            baseline.write_text(json.dumps({"digests": {digest: "pre-existing (triaged)"}}),
                                encoding="utf-8")
            r = self._run(app, baseline)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 baselined", r.stdout)

    # A5 -------------------------------------------------------------------
    def test_a5_update_baseline_records_digest_only(self):
        digest = hashlib.sha256(FAKE.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            baseline = Path(td) / "b.json"
            first = self._run(app, baseline)
            self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
            upd = self._run(app, baseline, "--update-baseline", "--note", "unit-test triage")
            self.assertEqual(upd.returncode, 0, upd.stdout + upd.stderr)
            again = self._run(app, baseline)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
            doc = json.loads(baseline.read_text(encoding="utf-8"))
        self.assertIn(digest, doc["digests"])
        self.assertNotIn(FAKE, json.dumps(doc), "baseline must hold digests, never values")

    # A6 -------------------------------------------------------------------
    def test_a6_home_override_cannot_shadow_real_store(self):
        with tempfile.TemporaryDirectory() as td:
            real_parent = Path(td) / "real-user"
            decoy_parent = Path(td) / "hook-home"
            real_app = make_app(real_parent, {"desktop-v2.db": b"x " + FAKE.encode()})
            make_app(decoy_parent, {"desktop-v2.db": b"harmless decoy"})
            # The hook exports HOME=<repo root>; a decoy store lives there and
            # the real one is reachable only via USERPROFILE.
            r = self._run(None, Path(td) / "b.json",
                          env=self._env(USERPROFILE=str(real_parent), HOME=str(decoy_parent)))
        self.assertEqual(r.returncode, 1,
                         "USERPROFILE must win over HOME, else the hook run skips the real store")
        self.assertIn(str(real_app), r.stdout)

    # A7 -------------------------------------------------------------------
    def test_a7_unreadable_store_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {})
            (app / "projects" / "p1" / "desktop-v2.db").mkdir()  # unreadable as a file
            r = self._run(app, Path(td) / "b.json")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # A8 -------------------------------------------------------------------
    def test_a8_malformed_baseline_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"harmless"})
            baseline = Path(td) / "b.json"
            baseline.write_text("{ this is not json", encoding="utf-8")
            r = self._run(app, baseline)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("FAIL-CLOSED", r.stderr)

    # A9 -------------------------------------------------------------------
    def test_a9_truncated_prefix_is_not_a_hit(self):
        for name, pat in cads.PATTERNS:
            self.assertIsNone(pat.search(PARTIAL),
                              f"{name} must not fire on a truncated prefix")
        hits = [n for n, p in cads.PATTERNS if p.search(FAKE)]
        self.assertIn("github-pat-fine-grained", hits)

    def test_a9b_reused_check_secrets_patterns_still_present(self):
        names = [n for n, _ in cads.PATTERNS]
        for expected in ("anthropic-key", "openai-style-key", "generic-sk-key"):
            self.assertIn(expected, names)
        self.assertIn("github-oauth", names)

    # A10 ------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the SKIP and hit headers' em dashes raised
    # UnicodeEncodeError out of print(). A machine with no app failed the gate (exit 1 instead of the SKIP's 0), and a
    # planted token exited 1 with no hit named. PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_a10_skip_and_hits_print_on_an_ascii_console(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            skip = self._run(None, Path(td) / "b.json",
                             env=self._env(USERPROFILE=str(empty), HOME=str(empty), PYTHONIOENCODING="ascii"))
            app = make_app(Path(td), {"desktop-v2.db": b"before " + FAKE.encode() + b" after"})
            hit = self._run(app, Path(td) / "b.json", env=self._env(PYTHONIOENCODING="ascii"))
        self.assertEqual(skip.returncode, 0, skip.stdout + skip.stderr)
        self.assertIn("app_db_secrets: SKIP \\u2014 no Freebuff app dir on this machine", skip.stdout)
        self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)
        self.assertIn("app_db_secrets: 1 NEW token-shaped hit(s) \\u2014 DO NOT COMMIT", hit.stdout)
        self.assertIn(": github-pat-fine-grained @0x7 sha256=", hit.stdout)
        self.assertNotIn(FAKE, hit.stdout + hit.stderr)


    # A11 ------------------------------------------------------------------
    # GPT review of #203, round 2 (the same in-place write as the live-fill sheet): --update-baseline rewrote the
    # baseline in place, so a write that failed part-way left a truncated triage record, and every later run then
    # failed closed on it until it was restored from git. It now goes beside the baseline and replaces it once whole.
    def test_a11_a_failed_baseline_write_leaves_the_baseline_as_it_was(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "baseline.json"
            cads.save_baseline(path, {"0" * 64: "class=x; triaged"}, "first")
            before, listing = path.read_bytes(), sorted(os.listdir(td))
            with disk_full_on_write(), self.assertRaises(OSError):
                cads.save_baseline(path, {"0" * 64: "class=x; triaged", "second": "class=y"}, "second")
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(os.listdir(td)), listing)
            self.assertEqual(cads.load_baseline(path), {"0" * 64: "class=x; triaged"})

    # A12 ------------------------------------------------------------------
    # GPT review of #203, round 3: a symlinked baseline was read through the link but replaced at the link itself, so
    # the real baseline kept the old triage record while --update-baseline reported success. The replace now goes to
    # the file the link resolves to, as the in-place write it replaced did, and the link is left as it was.
    @NEEDS_SYMLINKS
    def test_a12_a_baseline_update_through_a_symlink_updates_the_real_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "real").mkdir()
            target, alias = Path(td) / "real" / "baseline.json", Path(td) / "alias.json"
            cads.save_baseline(target, {"0" * 64: "class=x; triaged"}, "first")
            alias.symlink_to(target)
            cads.save_baseline(alias, {"0" * 64: "class=x; triaged", "second": "class=y"}, "second")
            self.assertTrue(alias.is_symlink(), "the alias must still be a link")
            self.assertEqual(alias.read_bytes(), target.read_bytes())
            self.assertEqual(cads.load_baseline(target), {"0" * 64: "class=x; triaged", "second": "class=y"})
            self.assertEqual(os.listdir(Path(td) / "real"), ["baseline.json"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
