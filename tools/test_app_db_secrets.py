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
  A10. --committed-tree scans the commit, never the machine: <tree>/.config/freebuff-desktop
       always (a token there refuses; none there is SKIP), whatever FREEBUFF_APP_DB_DIR,
       USERPROFILE and HOME name; it takes no --db-dir, and only an absolute directory
  A11. --user-checkout DIR: DIR is HOME, and a relative FREEBUFF_APP_DB_DIR is
       taken from DIR, while the check runs elsewhere; only an absolute directory
  A12. --committed-tree TREE --user-checkout CHECKOUT (GPT review of b8a9f7b, F1): an app
       root FREEBUFF_APP_DB_DIR names inside CHECKOUT, relatively or not, is read at the same
       path in TREE, whatever the working tree holds there: a store with a token refuses,
       the commit holding that path as a file fails CLOSED, and a root outside CHECKOUT is
       the machine run's alone
  A13. (GPT review of c96bda5, F4 and F1) an app root FREEBUFF_APP_DB_DIR names that the commit
       holds as a link that leads nowhere, or reaches through one, fails CLOSED: it is not
       "absent"; and `link/../app` is looked up through a link of the checkout's own, `..` after
       it, while through a link the commit holds it fails CLOSED (break test of a03f4bb, H2)
  A14. (GPT review of 21880ae, F5) the default app root that is there but is not a directory
       (a file, a link that leads nowhere, a loop) fails CLOSED, in the commit and on the
       machine; nothing there is SKIP
  A15. (GPT review of 21880ae, F3) each store is decided on its own: a store the commit changes
       below an app root it does not change (a link to a file the commit holds) is scanned in
       the commit
  A16. (GPT's invariant on 21880ae: discovery completeness) a directory below the app root
       that cannot be listed, or whose entries cannot be looked up, fails CLOSED, on the
       machine and in the commit: Path.rglob() passed over it, and its stores went unscanned
       (non-root only: root reads every directory)
  A17. (GPT review of 25a0222, F1) a store the commit does not change is left to the run on
       the user's checkout only where that run's own scan reads it: where the commit makes
       another default app root the first directory (USERPROFILE's root becomes a file), or
       FREEBUFF_APP_DB_DIR names another root, the checkout's own store at the default root
       is scanned in the commit; where that run reads it, it is left to that run
  A18. (GPT review of 25a0222, F2) the machine's walk fails CLOSED where the type of an entry
       below the app root cannot be told (DirEntry.is_dir() fails): os.walk() took it for a
       file and never descended, so a store below it went unscanned
  A19. (GPT review of fe30970, F3) a store that is not a regular file (a FIFO, a link to a
       device, a directory) fails CLOSED without waiting: a FIFO with no writer blocked the
       check, and a device was read as a store. A regular store is read, also through a link
  A20. (GPT review of 8d198f8, F1, same class) a store below a directory whose name is no
       UTF-8 is reported, its name shown escaped, where the output is strict UTF-8: printing it
       stopped the check with a traceback (only macOS, whose APFS takes no such name, skips it)
  A21. (break test of 51ce402, H1) a store the commit holds is not triaged by the baseline:
       every hit in it is new (a token triaged at rest in the machine's own store passed as
       clean in the commit), and --update-baseline does not record it; a store the commit does
       not change is still read against the baseline
  A22. (GPT review of 7133cc0, R20-F1) the machine's walk and the commit's walk take a name for a store alike,
       as Path.rglob() does on the platform: natively, on every CI platform, and with Windows' case rule
       simulated, where the commit's walk passed over a DESKTOP-V2.DB that the machine's walk took for a store
  A23. (GPT review of 0298984, R21-F1) a lookup user_checkout.locate() refuses as one it does not model (Windows: a
       verbatim name, a reparse point outside the checkout) is never left to the run on the user's checkout, with
       no entry of the commit on the way or one: at the root FREEBUFF_APP_DB_DIR names, at the default root, and at
       a store that run's scan reads too (a link on the machine into the checkout), the commit's run fails CLOSED,
       where it read SKIP over a store the commit holds. The refusal is injected, on every platform; A24 makes it
       natively on Windows
  A25. (GPT review of 0298984, R21-F2) the machine's walk and the commit's walk descend alike into a junction
       outside the checkout, as Path.rglob() does on Windows (DirEntry.is_dir(follow_symlinks=False) is true for
       one): a store the commit holds below a junction into the checkout is scanned in the commit, where the
       commit's walk took the junction for a link and the run read SKIP. A real junction on Windows, with
       Path.rglob() as the oracle; elsewhere one simulated (a link to a directory the machine's walk and
       user_checkout take for a junction)
  A26. (GPT review of ec2a8f0, R22-F2) a junction that leads back to a directory above it fails CLOSED in both
       walks the first time it is met, naming the cycle, where each went on round it until the system (or
       locate()'s MAX_LINKS) refused a lookup through too many links, 40 levels down here, and failed closed
       there with a message that named neither; two junctions to one directory that is not above them are each
       walked (no directory is skipped for having been seen elsewhere). Real junctions on Windows, with
       Path.rglob() as the oracle for the aliases; elsewhere simulated, as in A25
  A27. (break test of 08f6ac5, H1) an app root the commit holds under another case (`Data/app` where
       FREEBUFF_APP_DB_DIR names `data/app`) fails CLOSED: the commit is looked up by exact name, and with the checkout
       on a file system that matches names without regard to case the run read SKIP over a store the commit holds
  A28. (break test of a03f4bb, H2) an app root or a store the commit holds as a link, or reaches through one, fails
       CLOSED in the commit's run, even where the link resolves to a store of the commit's own, and the link's
       target is never shown: a checkout with core.symlinks=false holds the link as a file of its target's text. A
       link the commit holds below an app root whose name is no store's is not read, as Path.rglob() does not read
       it, and a link of the checkout's own is still followed
  A33. (review of f926e30e, B14) an expired row is named on every run and refuses nothing, a new string is refused as
       before
  A34. (same) a row that is not whole (no expiry, a text as rows were, a note that names a digest) fails CLOSED
  A36. (test of 17a97f39, F5) --update-baseline changes no row that is there; --row triages the one it names
  A37. (GPT review of 3436ef8e) a row passes one private key or app token, not every one with the same header
  A38. (same) an expired row is named where there is no store to read too
  A35. (same) the tracked baseline is whole
  A41. (follow-up of #348) a commit id beside a quoted header does not change the digest of the header's row
  A42. (same) two --update-baseline runs at the same time keep each other's rows
  A44. (review of 13880340) a baseline that cannot be looked up fails CLOSED, and an update loses none of its rows
  A43. (Windows CI on a4fcd551) a baseline that Windows refuses for a moment is tried again, then fails CLOSED
  A45. (Codex on a1dcdc69) the lock of the baseline is open to everyone who may write beside it
  A29. (break test of 43b032e, H2) --committed-tree's help names the refusal of a link the commit holds, where it
       still said links were followed "wherever they lead"

Run as part of the regression gate (tools/run_regression.py). Fixture strings
are piece-concatenated so this tracked file never trips tools/check_secrets.py
itself, and no test ever prints a credential-shaped value.
"""
from __future__ import annotations

import contextlib
import datetime
import errno
import fnmatch
import hashlib
import importlib.util
import io
import json
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check_app_db_secrets.py"
spec = importlib.util.spec_from_file_location("cads", TOOL)
cads = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cads)
from credential_samples import private_key  # noqa: E402  (tools/ is on the path: the check puts it there)

# Two pieces, so the literal in this file is never itself a full token shape.
FAKE = "github_pat_" + "A1b2C3d4E5" * 6
PARTIAL = "github_pat_" + "11CL4M2GQ0"          # 11 chars after prefix: sub-threshold
FAKE_ANTHROPIC = "sk-ant-" + "fake0123456789" + "abcdef0123"
ROW = {"class": "x", "status": "fixture", "triaged": "2026-01-01", "expires": "2027-01-01", "note": "triaged"}


def apfs_refused(e: OSError) -> bool:
    """Whether `e` is macOS's refusal of a name that is no UTF-8, which APFS does not take (EILSEQ, "Illegal byte
    sequence", as macOS CI shows it): the one failure the tests that make such names allow, and then only for a
    name that is no UTF-8. Anything else, on any system, is raised by the caller."""
    if sys.platform != "darwin" or e.errno != errno.EILSEQ or e.filename is None:
        return False
    try:
        os.fsencode(e.filename).decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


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
             env: dict | None = None, encoding: str | None = None) -> subprocess.CompletedProcess:
        """`encoding`: the output's, where the test sets the check's (PYTHONIOENCODING); else the locale's, as the
        check writes it."""
        cmd = [sys.executable, str(TOOL), "--baseline", str(baseline), *extra]
        if app_dir is not None:
            cmd += ["--db-dir", str(app_dir)]
        return subprocess.run(cmd, capture_output=True, text=True, encoding=encoding, timeout=120,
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
            baseline.write_text(json.dumps({"digests": {digest: cads.new_row("github-pat-fine-grained", "fixture", "t")}}),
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
        self.assertEqual({k: doc["digests"][digest][k] for k in ("class", "status", "note")},
                         {"class": "github-pat-fine-grained", "status": "unproven", "note": "unit-test triage"})
        self.assertIn("WARNING — 1 baselined string(s) in these stores may be valid credentials", again.stdout)

    # A33 (review of f926e30e, B14) ----------------------------------------
    def _on(self, day: str, app: Path, baseline: Path, *extra: str) -> tuple[int, str]:
        """The check as run on `day`: no test here depends on today's date."""
        out = io.StringIO()
        with mock.patch.object(cads, "_today", return_value=datetime.date.fromisoformat(day)), \
                mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
            code = cads.run(cads.parse_args(["--baseline", str(baseline), "--db-dir", str(app), *extra]))
        return code, out.getvalue()

    def test_a33_an_expired_row_is_named_on_every_run_and_refuses_nothing(self):
        digest, other = (hashlib.sha256(v.encode()).hexdigest() for v in (FAKE, FAKE_ANTHROPIC))
        row = {**ROW, "class": "github-pat-fine-grained", "status": "unproven", "expires": "2026-03-01"}
        named = f"EXPIRED ROW {digest[:8]} (github-pat-fine-grained): not proven revoked since 2026-01-01, expired " \
                "2026-03-01; triage it"
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode()})
            baseline = Path(td) / "b.json"
            gone = {"0" * 64: {**ROW, "note": "its text is gone"}}
            baseline.write_text(json.dumps({"digests": {digest: row, **gone}}), encoding="utf-8")
            for day, late in (("2026-03-01", False), ("2026-03-02", True), ("2026-03-03", True)):
                code, said = self._on(day, app, baseline)
                self.assertEqual((code, named in said), (0, late), said)
                self.assertIn("1 baselined string(s) in these stores may be valid credentials", said)
                self.assertNotIn("EXPIRED ROW 00000000", said)
            self.assertIn("EXPIRED ROW 00000000 (x): recorded as fixture, not looked at since 2026-01-01",
                          self._on("2027-01-02", app, baseline)[1])
            # a new string is refused as before, beside the warning
            make_app(Path(td), {"desktop-v2.db-wal": b"y " + FAKE_ANTHROPIC.encode()})
            code, said = self._on("2026-03-02", app, baseline)
            self.assertEqual((code, named in said, f"sha256={other[:16]}" in said), (1, True, True), said)
            (app / "projects" / "p1" / "desktop-v2.db-wal").unlink()

    def test_a37_a_row_passes_one_key_not_every_key_of_its_kind(self):
        """GPT review of 3436ef8e, 1: the pattern matches a private key's header, or an app token up to its JWT's header,
        and the digest was of the match: the same for two credentials."""
        body = "\n".join(["A1b2C3d4E5" * 6 + "Zz9/"] * 3 + ["Qq8+" * 5 + "=="])
        one = private_key("RSA ")
        jwt = "ghs_" + "123456_" + "eyJ" + "A1b2C3d4E5" * 3 + ".eyJ" + "Zz9y" * 9 + "."
        header = one.split("\n")[0]
        pairs = {"another body": (one, one.replace("A1b2", "B2a1")), "the last line only": (one, one.replace("Qq8+", "Qq9+")),
                 "JSON-escaped": tuple(json.dumps(k) for k in (one, one.replace("A1b2", "B2a1"))),
                 "cut off": tuple(k[:120] for k in (one, one.replace("A1b2", "B2a1"))),
                 "a header alone, then a key": (f"looks for {header}.", one),
                 "a header alone, then a short-wrapped key": (f"see {header}.", "\n".join([header] + ["A1b2C3d4E5" * 3] * 4)),
                 "a header alone, then key text apart from it": (f"looks for {header}.", header + "\nx y z\n" * 9 + body),
                 "an app token's signature": (jwt + "Sig1" * 9, jwt + "Sig2" * 9)}
        self.assertIn(body, one, "precondition")
        for label, (known, other) in pairs.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as td:
                app = make_app(Path(td), {"desktop-v2.db": f"x {known} y".encode()})
                store, baseline = app / "projects" / "p1" / "desktop-v2.db", Path(td) / "b.json"
                self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--note", "one")[0], 0)
                self.assertEqual(self._on("2026-05-01", app, baseline)[0], 0, "the string that was triaged")
                store.write_bytes(f"x {other} y".encode())
                self.assertEqual(self._on("2026-05-01", app, baseline)[0], 1, "another one")
        # a header alone stands for itself, wherever it is quoted
        for text in (f"looks for {header}.", f"a pattern: `{header}`, no key", header + "\nnext",
                     f"looks for {header}.\n a\n b\n c\n see /home/user/projects/holdshort/tools/checksecretsandmore/abc 1"):
            self.assertEqual([what for _, _, what in cads.cs.credential_matches(text, cads.PATTERNS)], [header])

        # and a cut-off key is the same key whatever stands after it
        cut = one[:one.rindex("Qq8+")].rsplit("\n", 1)[0]
        self.assertEqual(*({w for _, _, w in cads.cs.credential_matches(cut + after, cads.PATTERNS)} for after in ("\nnext", "\nother")))
        def what(text):
            return [w for _, _, w in cads.cs.credential_matches(text, cads.PATTERNS) if w.startswith("-----")]

        # and ordinary text near them changes neither
        for after in (" message toolu_01A9bC8dE7fG6hI5jK4lM3nO: tests ran", "\nmessage 01A9bC8dE7fG6hI5jK4lM3nO: tests ran",
                      "\ncommit " + "0123456789abcdef" * 4, "\nid 123e4567-e89b-12d3-a456-426614174000", " see docs/ARCHITECTURE.md",
                      "\nread skills/holdshort/SKILL.md", " as requestTimeoutMs is unchecked", "\nloadPrivateKeyFromPEM(path)",
                      "\nPKCS8EncodedKeySpec(x)", "\nsrc/components/Button2/index.ts", "\\ttoolu_01A9bC8dE7fG6hI5jK4lM3nO",
                      "\n20261225T100000Z INFO", "\nsee /home/user/Holdshort/tools/checkSecrets/andTheWatcher.py"):
            with self.subTest(after=after[:20]):
                self.assertEqual(what(f"the pattern looks for {header}. done" + after), [header])
                if len(after) < 60:     # a longer path takes the lines before it along
                    self.assertEqual(what(cut + "\n--" + after), what(cut))
        # but a line of a key does, however it is wrapped
        for wrap, newline in (("{}", "\n"), ("{}", "\r\n"), ("INFO {}", "\n"), ("k.pem-{}", "\n"), ("-{}", "\n"), ("{}\\", "\n"),
                              ('"{}";1', "\n"), ('{{"log":"{}\\n","stream":"stdout"}}', "\n"), ("{}<br>", ""), ("{}", "%0A"),
                              ("{}", "\\n"), ("{}", "\\\\n"), ("app_{}", "\n\n\n")):
            for width in (64, 70, 76):
                for fields in ([], ["Version: 1", ""]):
                    with self.subTest(wrap=wrap, width=width, fields=len(fields)):
                        got = [what(newline.join(map(wrap.format, [header, *fields, (x * 10)[:width]])))[0]
                               for x in ("A1b2C3d4E5F6", "A1b2C3d4E5F7")]
                        self.assertEqual(len({header, *got}), 3)
                        # and so does a whole key, behind a prefix or not
                        lines = [[wrap.format(x) for x in [header, *fields, (y * 10)[:width], "Zz9=", header.replace("BEGIN", "END")]]
                                 for y in ("A1b2C3d4E5F6", "A1b2C3d4E5F7")]
                        self.assertEqual(len({header, *(what(newline.join(x))[0] for x in lines)}), 3)
        # a whole key is told by all of it, its last line too, however its "/" is written
        for newline in ("\n", "\r\n", "\\n", "\\\\n", "%0A", "\n> "):
            for slash in ("/", "\\/", "%2F", "\\u002f"):
                with self.subTest(newline=newline, slash=slash):
                    keys = [newline.join([header, "", "aB1/" * 16, x, "=Ab9", header.replace("BEGIN", "END")]).replace("/", slash)
                            for x in ("Qq8", "Qq9")]
                    for again in (lambda x: x, lambda x: json.dumps(x)[1:-1], lambda x: x.replace("%", "%25")):
                        self.assertEqual(len({header, *(what(again(x))[0] for x in keys)}), 3)
        # a line of 40 or more directly behind the header, of letters only too (GPT review of 9ecb6f74)
        for width in (40, 64, 70, 76):
            for count in (1, 2):
                for newline in ("\n", "\r\n", "\\n", "\\r\\n"):
                    for some in ("aBcDeFgHiJkL", "abcdefghijkl", "ABCDEFGHIJKL"):
                        with self.subTest(width=width, count=count, newline=newline, some=some):
                            got = [what(newline.join([header] + [(x * 10)[:width]] * count))[0] for x in (some, some[::-1])]
                            self.assertEqual(len({header, *got}), 3)
        for after in ("internationalizationOfPrivateKeys is", "9ecb6f74f1812a2bd8c18ac258558bed2a79de7e", "9ECB6F74" * 8):
            for newline in ("\n", " ", "\\n"):
                self.assertEqual(what(header + newline + after), [header])
        # and 16 characters directly behind the header
        self.assertEqual(len({header, *(what(header + "\n" + x)[0] for x in ("A1b2C3d4E5F6G7h8", "A1b2C3d4E5F6G7h9"))}), 3)
        # what stands near a key wrapped short does not hide it
        near = "\nopen home/user/project1/src/components/Buttons/x.py"
        self.assertEqual(len({what("\n".join([header] + [x * 3] * 9) + near)[0] for x in ("A1b2C3d4", "A1b2C3d5")}), 2)
        # in linear time: a store is one text, and its records can hold megabytes in a line
        start = time.monotonic()
        what('"text":"' + header + ' ok","data":"' + "aB1caB1caB1caB1c_" * 250000)
        self.assertLess(time.monotonic() - start, 10)

    def test_a39_a_quoted_header_s_row_passes_beside_another_column(self):
        """A column stands directly behind the one before it in an SQLite page."""
        import sqlite3
        header = private_key("RSA ").split("\n")[0]
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b""})
            store, baseline = app / "projects" / "p1" / "desktop-v2.db", Path(td) / "b.json"
            for n, ident in enumerate(("toolu_01A9bC8dE7fG6hI5jK4lM3nO", "01Zz8yX7wV6uT5sR4qP3oN2m", "msg_01B2c3D4e5F6g7H8i9J0")):
                store.unlink()
                with contextlib.closing(sqlite3.connect(store)) as db:
                    db.execute("create table m (said text, id text)")
                    db.execute("insert into m values (?, ?)", (f"looks for {header}. done", ident))
                    db.commit()
                if not n:
                    self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--note", "one")[0], 0)
                self.assertEqual(self._on("2026-05-01", app, baseline)[0], 0, ident)

    def test_a41_a_commit_id_beside_a_quoted_header_does_not_change_its_row(self):
        """SQLite writes the length of a column, which can be a letter, right before it."""
        header = private_key("RSA ").split("\n")[0]
        commit = "9ecb6f74f1812a2bd8c18ac258558bed2a79de7e"
        for near in (commit, "M" + commit, commit + "Zq", "aM" + commit.upper(), "M" + commit * 2):
            for between in ("\n", " done. ", " a\n b\n"):
                self.assertEqual([w for _, _, w in cads.cs.credential_matches(header + between + near + "\x01", cads.PATTERNS)], [header])
        # key text that begins as a commit id does is key text
        self.assertNotEqual(cads.cs.credential_matches(header + "\n" + commit + "Zq9/" * 6, cads.PATTERNS)[0][2], header)

    def test_a42_two_baseline_updates_at_the_same_time_keep_each_other_s_rows(self):
        """Each reads the baseline, scans and writes it: the one that wrote last dropped the other's rows."""
        values = ["ghp_" + f"{n:04}" * 9 for n in range(6)]
        with tempfile.TemporaryDirectory() as td:
            baseline, runs = Path(td) / "b.json", []
            for n, value in enumerate(values):
                app = make_app(Path(td) / str(n), {"desktop-v2.db": value.encode()})
                runs.append(subprocess.Popen([sys.executable, str(TOOL), "--db-dir", str(app), "--baseline", str(baseline),
                                              "--update-baseline", "--note", "one"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
            for run in runs:
                said = run.communicate(timeout=60)[0]
                self.assertEqual(run.returncode, 0, said)
            self.assertEqual(set(cads.load_baseline(baseline)), {hashlib.sha256(v.encode()).hexdigest() for v in values})
            # and without a race: a row that another run wrote during this one's scan stays
            app, late = make_app(Path(td) / "late", {"desktop-v2.db": FAKE.encode()}), hashlib.sha256(b"late").hexdigest()
            real = cads.scan_store

            def scan(store):
                cads.save_baseline(baseline, {**cads.load_baseline(baseline), late: ROW})
                return real(store)
            with mock.patch.object(cads, "scan_store", scan):
                self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--note", "two")[0], 0)
            self.assertLessEqual({late, hashlib.sha256(FAKE.encode()).hexdigest()}, set(cads.load_baseline(baseline)))
            # a run that cannot have the baseline to itself says so, and writes nothing
            before = baseline.read_bytes()
            with cads._baseline_lock(baseline), mock.patch.object(cads, "LOCK_WAIT_S", 0.1), \
                    contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--row", late[:8])[0], 2)
            self.assertIn("still locked by another run", said.getvalue())
            self.assertEqual(baseline.read_bytes(), before)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_a45_the_baseline_s_lock_is_open_to_all_who_may_write_beside_it(self):
        """Codex on a1dcdc69: it was made 0644 and opened to write, so after one run by root nobody else could update."""
        with tempfile.TemporaryDirectory() as td:
            umask = os.umask(0o022)
            try:
                for mode, want in ((0o2775, 0o664), (0o755, 0o644)):
                    folder = Path(td) / f"{mode:o}"
                    folder.mkdir()
                    folder.chmod(mode)
                    with cads._baseline_lock(folder / "b.json"):
                        pass
                    self.assertEqual((folder / ".b.json.lock").stat().st_mode & 0o777, want)
            finally:
                os.umask(umask)
            real, baseline = os.open, folder / "b.json"

            def read_only(path, flags, *a, **kw):   # as root's lock is to another account
                if flags & os.O_RDWR and not flags & os.O_CREAT:
                    raise PermissionError(13, "Permission denied", str(path))
                return real(path, flags, *a, **kw)
            with mock.patch.object(os, "open", read_only), mock.patch.object(cads, "LOCK_WAIT_S", 0.1), \
                    cads._baseline_lock(baseline), self.assertRaisesRegex(cads.FailClosed, "still locked"):
                with cads._baseline_lock(baseline):
                    pass
            lock = folder / ".b.json.lock"
            for make in (lambda: lock.symlink_to(folder / "elsewhere"), lambda: os.mkfifo(lock)):
                lock.unlink()
                make()
                with self.assertRaisesRegex(cads.FailClosed, "cannot be opened"), cads._baseline_lock(baseline):
                    pass
            self.assertFalse((folder / "elsewhere").exists())

    def test_a43_a_baseline_that_windows_holds_for_a_moment_is_tried_again(self):
        """Windows CI on a4fcd551: os.replace() is refused while another run reads the baseline, which takes no lock, and
        the reading while it is replaced. Simulated here; test_a42 meets it on Windows."""
        real_replace, real_read = os.replace, Path.read_text

        def refusing(real, times, calls):
            def act(*args, **kwargs):
                calls.append(1)
                if len(calls) <= times:
                    raise PermissionError(13, "Access is denied")
                return real(*args, **kwargs)
            return act
        with tempfile.TemporaryDirectory() as td:
            app, baseline = make_app(Path(td), {"desktop-v2.db": FAKE.encode()}), Path(td) / "b.json"
            cads.save_baseline(baseline, {"0" * 64: ROW})
            update = ("--update-baseline", "--note", "one")
            # the wait counts from the first try, and one on a slow disk took longer than 0.3 s (Windows CI on c081a1c0): a
            # try that is to work has a minute, though it ends at the third
            for times, code, wait_s in ((2, 0, 60), (10 ** 6, 2, 0.3)):
                for what, real in (("replace", real_replace), ("read", real_read)):
                    before, calls = baseline.read_bytes(), []
                    patch = mock.patch.object(*((cads.os, "replace") if what == "replace" else (Path, "read_text")), refusing(real, times, calls))
                    with self.subTest(what=what, times=times), mock.patch.object(cads, "_WINDOWS", True), patch, \
                            mock.patch.object(cads, "READ_WAIT_S", wait_s), mock.patch.object(cads, "REPLACE_WAIT_S", wait_s), \
                            contextlib.redirect_stderr(io.StringIO()) as said:
                        self.assertEqual(self._on("2026-05-01", app, baseline, *update)[0], code)
                    self.assertGreaterEqual(len(calls), 1 if code else 3)
                    if code:
                        self.assertRegex(said.getvalue(), r"\Aapp_db_secrets: FAIL-CLOSED [^\n]*Access is denied[^\n]*\n\Z")
                        self.assertEqual(baseline.read_bytes(), before)
                    self.assertEqual([p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")], [])
            # elsewhere it is no moment that passes: tried once, as before
            for patch, error in ((mock.patch.object(cads.os, "replace", refusing(real_replace, 1, calls := [])), PermissionError),
                                 (mock.patch.object(Path, "read_text", refusing(real_read, 1, reads := [])), cads.FailClosed)):
                with mock.patch.object(cads, "_WINDOWS", False), patch, self.assertRaises(error):
                    cads.save_baseline(baseline, {}) if error is PermissionError else cads.load_baseline(baseline)
            self.assertEqual((len(calls), len(reads)), (1, 1))
            with mock.patch.object(cads, "_WINDOWS", True):     # nothing there, or no file, is no baseline, at once
                self.assertEqual((cads.load_baseline(Path(td) / "none"), cads.load_baseline(Path(td))), ({}, {}))

    def test_a44_a_baseline_that_cannot_be_looked_up_is_not_an_absent_one(self):
        """Review of 13880340: on Windows any failure to look read as no baseline, and an update then wrote one without the
        rows there were."""
        def gone(code, winerror=None):
            e = OSError(code, "injected")
            if winerror is not None:
                e.winerror = winerror
            return e
        real = os.stat
        with tempfile.TemporaryDirectory() as td, mock.patch.object(cads, "READ_WAIT_S", 0.1):
            app, baseline = make_app(Path(td), {"desktop-v2.db": FAKE.encode()}), Path(td) / "b.json"
            args = cads.parse_args(["--baseline", str(baseline), "--update-baseline", "--note", "one"])
            for windows in (True, False):
                for error, absent in ((gone(errno.ENOENT), True), (gone(errno.ENOENT, 2), True), (gone(errno.ENOENT, 3), True),
                                      (gone(errno.ENOTDIR), True), (gone(errno.ENOENT, 53), False), (gone(errno.ENOENT, 67), False),
                                      (gone(errno.EIO), False), (gone(errno.EACCES), False), (gone(errno.ELOOP), False),
                                      (gone(errno.EINVAL), False)):
                    baseline.unlink(missing_ok=True)
                    cads.save_baseline(baseline, {"0" * 64: ROW})
                    before = baseline.read_bytes()

                    def look(path, *a, **k):
                        if os.fspath(path) == str(baseline):
                            raise error
                        return real(path, *a, **k)
                    with self.subTest(error=error.errno, winerror=getattr(error, "winerror", None), windows=windows), \
                            mock.patch.object(cads, "_WINDOWS", windows):
                        with mock.patch.object(cads.os, "stat", look):
                            if absent:
                                self.assertEqual(cads.load_baseline(baseline), {})
                                continue
                            with self.assertRaises(cads.FailClosed):
                                cads.load_baseline(baseline)
                            with self.assertRaises(cads.FailClosed):
                                cads.record(args, [("x", "1" * 64)])
                            with contextlib.redirect_stderr(io.StringIO()):
                                self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--row", "0" * 8)[0], 2)
                        self.assertEqual(baseline.read_bytes(), before, "a row is lost")
            with mock.patch.object(cads, "_WINDOWS", False):        # and with no injection: nothing there, and a file above it
                self.assertEqual((cads.load_baseline(Path(td) / "none"), cads.load_baseline(baseline / "b.json")), ({}, {}))

    def test_a40_a_quoted_header_and_a_quoted_end_line_are_no_key(self):
        """They stand in two records, and what is written between them is no part of a credential."""
        import sqlite3
        header = private_key("RSA ").split("\n")[0]
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b""})
            store, baseline = app / "projects" / "p1" / "desktop-v2.db", Path(td) / "b.json"
            store.unlink()
            with contextlib.closing(sqlite3.connect(store)) as db:
                db.execute("create table m (said text, id text)")
                add = "insert into m values (?, ?)"
                db.execute(add, (f"up to {header.replace('BEGIN', 'END')}. done", "toolu_01A9bC8dE7fG6hI5jK4lM3nO"))    # a page is filled from its end
                db.executemany(add, [(f"request {n} served\nin 12 ms", "toolu_01Zz8yX7wV6uT5sR4qP3oN2m") for n in range(20)])
                db.execute(add, (f"looks for {header}. done", "toolu_01B2c3D4e5F6g7H8i9J0k1L2"))
                db.commit()
                data = store.read_bytes()
                self.assertLess(data.index(header.encode()), data.index(b"-----END"), "precondition")
                self.assertEqual(self._on("2026-05-01", app, baseline, "--update-baseline", "--note", "one")[0], 0)
                db.execute("update m set said = replace(said, '12 ms', '47 ms') where rowid = 9")
                db.commit()
                self.assertNotEqual(store.read_bytes(), data, "precondition")
                self.assertEqual(self._on("2026-05-01", app, baseline)[0], 0)

    def test_a38_an_expired_row_is_named_where_there_is_no_store_to_read(self):
        """GPT review of 3436ef8e, 4: every early return was silent."""
        row = {**ROW, "status": "unproven", "expires": "2026-03-01"}
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            baseline, empty, tree = tmp / "b.json", tmp / "app", tmp / "tree"
            baseline.write_text(json.dumps({"digests": {"0" * 64: row}}), encoding="utf-8")
            empty.mkdir()
            tree.mkdir()
            home = {"HOME": str(tmp / "nobody")}
            for label, args in {"no app directory": [], "no store in it": ["--db-dir", str(empty)],
                                "a commit without one": ["--committed-tree", str(tree)]}.items():
                out = io.StringIO()
                with self.subTest(label), mock.patch.dict(os.environ, home), contextlib.redirect_stdout(out), \
                        mock.patch.object(cads, "_today", return_value=datetime.date(2026, 3, 2)):
                    for name in ("USERPROFILE", "FREEBUFF_APP_DB_DIR"):
                        os.environ.pop(name, None)
                    code = cads.run(cads.parse_args(["--baseline", str(baseline), *args]))
                    self.assertEqual((code, out.getvalue().count("EXPIRED ROW 00000000")), (0, 1), out.getvalue())
                    self.assertIn("SKIP", out.getvalue())

    def test_a36_triage_changes_only_the_row_it_names(self):
        digest, other = (hashlib.sha256(v.encode()).hexdigest() for v in (FAKE, FAKE_ANTHROPIC))
        late = {**ROW, "class": "github-pat-fine-grained", "status": "unproven", "expires": "2026-03-01", "note": "seen"}
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"x " + FAKE.encode() + b" " + FAKE_ANTHROPIC.encode()})
            baseline = Path(td) / "b.json"
            baseline.write_text(json.dumps({"digests": {digest: late}}), encoding="utf-8")
            rows = lambda: json.loads(baseline.read_text(encoding="utf-8"))["digests"]  # noqa: E731
            # in bulk: a row for the string that has none, and nothing else, expired or not
            code, said = self._on("2026-05-01", app, baseline, "--update-baseline", "--status", "fixture", "--note", "ours")
            self.assertEqual((code, rows()[digest], rows()[other]["status"]), (0, late, "fixture"), said)
            self.assertIn("1 string(s) that have a row already were left as they were", said)
            # by name: new dates, and the status and the note only where given
            code, said = self._on("2026-05-02", app, baseline, "--update-baseline", "--row", digest[:8])
            self.assertEqual((code, rows()[digest]), (0, {**late, "triaged": "2026-05-02", "expires": "2026-07-31"}), said)
            self.assertIn(f"row {digest[:8]} (github-pat-fine-grained) triaged: unproven until 2026-07-31", said)
            before = rows()
            code, said = self._on("2026-05-03", app, baseline, "--update-baseline", "--row", digest[:12], "--status",
                                  "revoked", "--note", "revoked in May")
            self.assertEqual((code, rows()[digest]["status"], rows()[digest]["note"]), (0, "revoked", "revoked in May"))
            self.assertEqual(rows()[other], before[other])
            before = baseline.read_bytes()
            for named in ("f" * 8, digest[:7], ""):
                with contextlib.redirect_stderr(io.StringIO()):
                    code, _ = self._on("2026-05-03", app, baseline, "--update-baseline", "--row", digest[:8], "--row", named)
                self.assertEqual((code, baseline.read_bytes()), (2, before), named)

    def test_a34_a_row_that_is_not_whole_fails_closed(self):
        good = {**ROW, "status": "unproven", "expires": "2026-03-01"}
        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td), {"desktop-v2.db": b"harmless"})
            baseline = Path(td) / "b.json"
            for label, digest, row in (
                    ("a text, the form it had", "0" * 64, "class=x; triaged"), ("no expiry", "0" * 64,
                    {k: v for k, v in good.items() if k != "expires"}), ("a status of its own", "0" * 64,
                    {**good, "status": "fine"}), ("too long", "0" * 64, {**good, "expires": "2026-04-02"}),
                    ("no date", "0" * 64, {**good, "expires": "never"}),
                    ("a date that sorts late", "0" * 64, {**good, "expires": "20260301"}),
                    ("a week date", "0" * 64, {**good, "expires": "2026-W09-7"}), ("a short key", "0" * 63, good),
                    ("a note that names a digest", "0" * 64, {**good, "note": "not the live token (" + "7e" * 4 + ")"})):
                with self.subTest(label):
                    baseline.write_text(json.dumps({"digests": {digest: row}}), encoding="utf-8")
                    r = self._run(app, baseline)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertIn("FAIL-CLOSED", r.stderr)
                    if "note" in label:
                        self.assertIn("row 00000000: a note must not", r.stderr)
            baseline.write_text(json.dumps({"digests": {}}), encoding="utf-8")
            r = self._run(app, baseline, "--update-baseline", "--note", "the live one is " + "7e" * 4)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("it may name a digest", r.stderr)

    def test_a35_the_tracked_baseline_is_whole(self):
        rows = cads.load_baseline(cads.BASELINE_DEFAULT)
        self.assertEqual({r["class"] for r in rows.values()} - {n for n, _ in cads.PATTERNS}, set())
        text = cads.BASELINE_DEFAULT.read_text(encoding="utf-8")
        self.assertNotIn("live gh token", text)

    # A6 -------------------------------------------------------------------
    def test_a6_home_override_cannot_shadow_real_store(self):
        with tempfile.TemporaryDirectory() as td:
            real_parent = Path(td) / "real-user"
            decoy_parent = Path(td) / "hook-home"
            real_app = make_app(real_parent, {"desktop-v2.db": b"x " + FAKE.encode()})
            make_app(decoy_parent, {"desktop-v2.db": b"harmless decoy"})
            # The hook sets HOME=<the gate's checkout>; a decoy store lives there and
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
    def test_a10_committed_tree_scans_only_the_tree(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            machine = make_app(tmp / "machine", {"desktop-v2.db": b"x " + FAKE.encode()})
            # the words as written, on a UTF-8 console in any locale (main's A30 has them on an ASCII one)
            env = self._env(FREEBUFF_APP_DB_DIR=str(machine), USERPROFILE=str(tmp / "machine"),
                            HOME=str(tmp / "machine"), PYTHONIOENCODING="utf-8")
            tree = tmp / "tree"
            tree.mkdir()
            skip = self._run(None, tmp / "b.json", "--committed-tree", str(tree), env=env, encoding="utf-8")
            self.assertEqual(skip.returncode, 0, skip.stdout + skip.stderr)
            self.assertIn(f"SKIP — the commit in {tree} holds no desktop-v2.* store", skip.stdout)
            make_app(tree, {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()})
            hit = self._run(None, tmp / "b.json", "--committed-tree", str(tree), env=env, encoding="utf-8")
            self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)
            self.assertIn(str(tree), hit.stdout)
            self.assertIn("anthropic-key", hit.stdout)
            self.assertNotIn("github-pat", hit.stdout, "the machine's store is not read")
            refused = self._run(None, tmp / "b.json", "--committed-tree", str(tree), "--db-dir", str(machine),
                                env=env, encoding="utf-8")
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
            relative = subprocess.run([sys.executable, str(TOOL), "--committed-tree", "tree"], cwd=tmp,
                                      capture_output=True, text=True, timeout=120, env=env, encoding="utf-8")
            self.assertEqual(relative.returncode, 2, relative.stdout + relative.stderr)

    @unittest.skipIf(sys.platform == "win32", "Windows allows no such name")
    def test_a46_a_line_break_in_a_path_forges_no_line(self):
        with tempfile.TemporaryDirectory() as td:
            tree = Path(td) / "x\napp_db_secrets: clean\x1b[2K"
            tree.mkdir()
            (Path(td) / "home").mkdir()
            env = self._env(HOME=str(Path(td) / "home"), USERPROFILE=str(Path(td) / "home"), PYTHONIOENCODING="utf-8")
            for leak, code in (({}, 0), ({"desktop-v2.db": b"y"}, 0), ({"desktop-v2.db": b"y " + FAKE.encode()}, 1)):
                app = make_app(tree, leak)
                for args in (["--committed-tree", str(tree)], ["--db-dir", str(app)]):
                    with self.subTest(leak=leak, args=args[0]):
                        r = self._run(None, Path(td) / "b.json", *args, env=env, encoding="utf-8")
                        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                        self.assertNotIn("\napp_db_secrets: clean\x1b", r.stdout)
                        self.assertIn("x\\napp_db_secrets: clean\\x1b[2K", r.stdout)
            r = self._run(None, tree / "none" / "..", "--row", "0" * 8, "--status", "public", "--note", "n", env=env,
                          encoding="utf-8")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertNotIn("\napp_db_secrets: clean", r.stderr)

    # A11 ------------------------------------------------------------------
    def test_a11_user_checkout_is_home_and_relative_paths_come_from_it(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            checkout, elsewhere = tmp / "checkout", tmp / "elsewhere"
            elsewhere.mkdir()
            make_app(checkout, {"desktop-v2.db": b"x " + FAKE.encode()})
            env = self._env(HOME=str(elsewhere))
            env.pop("USERPROFILE", None)

            def run(*extra, environ=env):
                return subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), *extra],
                                      cwd=elsewhere, capture_output=True, text=True, timeout=120, env=environ)

            self.assertEqual(run().returncode, 0, "precondition: HOME alone holds no store")
            home = run("--user-checkout", str(checkout))
            self.assertEqual(home.returncode, 1, home.stdout + home.stderr)
            relative = run("--user-checkout", str(checkout),
                           environ={**env, "FREEBUFF_APP_DB_DIR": ".config/freebuff-desktop"})
            self.assertEqual(relative.returncode, 1, relative.stdout + relative.stderr)
            self.assertIn(str(checkout / ".config" / "freebuff-desktop"), relative.stdout)
            refused = run("--user-checkout", "checkout")
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)


    # A12 ------------------------------------------------------------------
    def test_a12_an_app_root_named_in_the_checkout_is_read_in_the_commit(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (checkout, tree, machine):
                d.mkdir()
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)

            def committed(app_dir: str):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120,
                    env={**env, "FREEBUFF_APP_DB_DIR": app_dir})

            for spelled in ("data/app", str(checkout / "data" / "app")):
                with self.subTest(app_dir=spelled):
                    # the working tree's copy is clean; only the commit's holds a token
                    clean_store = checkout / "data" / "app" / "projects" / "p1"
                    clean_store.mkdir(parents=True, exist_ok=True)
                    (clean_store / "desktop-v2.db").write_bytes(b"nothing here")
                    store = tree / "data" / "app" / "projects" / "p1"
                    store.mkdir(parents=True)
                    (store / "desktop-v2.db").write_bytes(b"y " + FAKE_ANTHROPIC.encode())
                    hit = committed(spelled)
                    self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)
                    self.assertIn("anthropic-key", hit.stdout)
                    shutil.rmtree(tree / "data")
                    (tree / "data").mkdir()
                    (tree / "data" / "app").write_text("a file where the app root is named\n", encoding="utf-8")
                    bad = committed(spelled)
                    self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
                    self.assertIn("FREEBUFF_APP_DB_DIR names data/app, which in the commit is a file, not a "
                                  "directory", bad.stdout + bad.stderr)
                    shutil.rmtree(tree / "data")
                    none = committed(spelled)
                    self.assertEqual(none.returncode, 0, none.stdout + none.stderr)
                    self.assertIn("SKIP", none.stdout)
            # outside the checkout: the machine's, not read here, even holding a token
            make_app(machine, {"desktop-v2.db": b"x " + FAKE.encode()})
            outside = committed(str(machine / ".config" / "freebuff-desktop"))
            self.assertEqual(outside.returncode, 0, outside.stdout + outside.stderr)
            self.assertNotIn("github-pat", outside.stdout)

    def test_a13_an_app_root_that_is_there_but_no_directory_is_refused(self):
        """GPT review of c96bda5, F4: FREEBUFF_APP_DB_DIR naming, in the commit, a link that leads nowhere (or a
        path through one) is not "absent": the machine's run refuses it, and so does the commit's. And F1: the
        root is looked up through links, `..` after them. Break test of a03f4bb, H2: a link the commit holds is
        refused wherever the lookup meets it (a checkout with core.symlinks=false holds it as a file of its
        target's text), so these name it, never its target, and `link/../app` through the commit's link fails
        closed, where through a link of the checkout's own it is still looked up, `..` after it."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, machine = tmp / "checkout", tmp / "machine"
            (checkout / "data" / "app").mkdir(parents=True)       # the working tree's: a clean directory
            machine.mkdir()
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)

            def committed(tree: Path, app_dir: str = "data/app"):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120,
                    env={**env, "FREEBUFF_APP_DB_DIR": app_dir})

            for n, (label, make, link) in enumerate((
                    ("a link that leads nowhere", lambda t: os.symlink("nowhere-a13", t / "data" / "app"),
                     Path("data") / "app"),
                    ("a path through one", lambda t: (os.rmdir(t / "data"), os.symlink("nowhere-a13", t / "data")),
                     Path("data")))):
                with self.subTest(app_root=label):
                    tree = tmp / f"tree-{n}"
                    (tree / "data").mkdir(parents=True)
                    make(tree)
                    done = committed(tree)
                    said = done.stdout + done.stderr
                    self.assertEqual(done.returncode, 2, said)
                    self.assertIn("FREEBUFF_APP_DB_DIR names data/app, which in the commit is not readable (not "
                                  f"modeled: {checkout / link} is a link in the commit", said)
                    self.assertNotIn("nowhere-a13", said)
            tree = tmp / "tree-links"
            (tree / "sub" / "deep").mkdir(parents=True)
            os.symlink(Path("sub") / "deep", tree / "link")
            make_app(tree / "sub" / "app", {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()})
            (tree / "app").write_text("the name without the link\n", encoding="utf-8")
            up = str(Path("link") / ".." / "app")
            hit = committed(tree, up)
            os.unlink(tree / "link")                    # the same link, the checkout's own: the commit holds none
            os.symlink(Path("sub") / "deep", checkout / "link")
            own = committed(tree, up)
            if sys.platform == "win32":
                # Windows takes `..` by name before any lookup (GetFullPathNameW; user_checkout.locate(), Windows
                # mode): `link/../app` is `app` whatever `link` is, the file the commit holds there (the Windows CI
                # job, 27d563d).
                for done in (hit, own):
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn("which in the commit is a file, not a directory", done.stdout + done.stderr)
            else:
                said = hit.stdout + hit.stderr
                self.assertEqual(hit.returncode, 2, said)
                self.assertIn(f"not modeled: {checkout / 'link'} is a link in the commit", said)
                self.assertNotIn("anthropic-key", said)
                self.assertNotIn(str(Path("sub") / "deep"), said)
                self.assertEqual(own.returncode, 1, own.stdout + own.stderr)
                self.assertIn("anthropic-key", own.stdout)

    def test_a14_a_default_app_root_that_is_there_but_no_directory_is_refused(self):
        """GPT review of 21880ae, F5: the default <home>/.config/freebuff-desktop that is a file, a link that leads
        nowhere, or a loop is not "absent", in the commit or on the machine: whether it holds a store cannot be
        told. Nothing there at all is still SKIP. Break test of a03f4bb, H2: a link the commit holds there, one
        that leads nowhere or a loop, is refused as a link of the commit's, before its target is read (a checkout
        with core.symlinks=false holds it as a file of its target's text); the machine's is still followed."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, machine = tmp / "checkout", tmp / "machine"
            (checkout / ".config").mkdir(parents=True)
            machine.mkdir()
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)

            def run(*extra):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            empty = tmp / "tree-none"
            empty.mkdir()
            held = f"not readable (not modeled: {checkout / '.config' / 'freebuff-desktop'} is a link in the commit"
            makes = (("a file", lambda f: f.write_text("not a directory\n", encoding="utf-8"), "a file", "a file"),
                     ("a link that leads nowhere", lambda f: os.symlink("nowhere", f), held,
                      "a link that leads nowhere"),
                     ("a loop", lambda f: os.symlink("freebuff-desktop", f), held, "not readable"))
            for n, (label, make, commit_says, says) in enumerate(makes):
                with self.subTest(commit=label):
                    tree = tmp / f"tree-{n}"
                    (tree / ".config").mkdir(parents=True)
                    make(tree / ".config" / "freebuff-desktop")
                    done = run("--committed-tree", str(tree))
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(f"the app root .config/freebuff-desktop in the commit is {commit_says}", done.stderr)
                    self.assertEqual(run().returncode, 0, "the working tree has none: nothing on the machine")
                with self.subTest(machine=label):
                    make(checkout / ".config" / "freebuff-desktop")
                    try:
                        done = run()
                        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                        self.assertIn(f"is {says}", done.stderr)
                        self.assertIn("not a directory", done.stderr)
                        left = run("--committed-tree", str(empty))
                        self.assertEqual(left.returncode, 0, "the checkout's own, not the commit's: the run on "
                                         "the user's checkout judges it\n" + left.stdout + left.stderr)
                    finally:
                        os.unlink(checkout / ".config" / "freebuff-desktop")
            nothing = run("--committed-tree", str(empty))
            self.assertEqual(nothing.returncode, 0, nothing.stdout + nothing.stderr)
            self.assertIn("SKIP", nothing.stdout)
            self.assertIn("SKIP", run().stdout)

    def test_a15_each_store_is_decided_on_its_own(self):
        """GPT review of 21880ae, F3: an app root the commit does not change (the checkout's own directory) can
        hold a store the commit changes (a link to a file the commit holds, staged otherwise than the working
        tree has it): that store is scanned in the commit, whatever its root."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (tree / "data", checkout / "data", machine):
                d.mkdir(parents=True)
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)
            app = make_app(checkout, {})
            os.symlink(Path("..", "..", "..", "..", "data", "app.db"), app / "projects" / "p1" / "desktop-v2.db")
            (checkout / "data" / "app.db").write_bytes(b"nothing here")
            (tree / "data" / "app.db").write_bytes(b"y " + FAKE_ANTHROPIC.encode())

            def run(*extra):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            hit = run("--committed-tree", str(tree))
            self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)
            self.assertIn(str(tree / "data" / "app.db"), hit.stdout)
            self.assertEqual(run().returncode, 0, "the working tree's copy is clean")
            (tree / "data" / "app.db").write_bytes(b"nothing here")
            same = run("--committed-tree", str(tree))
            self.assertEqual(same.returncode, 0, same.stdout + same.stderr)

    @unittest.skipIf(sys.platform == "win32" or os.geteuid() == 0,
                     "root reads every directory; Windows has no POSIX modes (CI's non-root steps run this)")
    def test_a16_a_directory_below_the_app_root_that_cannot_be_listed_fails_closed(self):
        """Discovery completeness (GPT's invariant on 21880ae): a store below a directory the check cannot list
        (mode 000), or whose entries it cannot look up (mode 444), is neither found nor known to be absent. The
        machine's run walked with Path.rglob(), which passes over both, and reported the app clean or SKIP; the
        committed run passed over the second."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, machine = tmp / "checkout", tmp / "machine"
            machine.mkdir()
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)
            app = make_app(checkout, {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()})
            empty = tmp / "tree"
            empty.mkdir()

            def run(*extra):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            self.assertEqual(run().returncode, 1, "precondition: the machine's run finds the store")
            try:
                for mode in (0o000, 0o444):
                    with self.subTest(mode=oct(mode)):
                        os.chmod(app / "projects", mode)
                        done = run()
                        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                        self.assertIn("cannot be listed", done.stderr)
                        done = run("--committed-tree", str(empty))
                        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                        self.assertIn("cannot be", done.stderr)
            finally:
                os.chmod(app / "projects", 0o755)

    # A17 ------------------------------------------------------------------
    def test_a17_a_store_is_left_to_the_machine_only_where_its_scan_reads_it(self):
        """GPT review of 25a0222, F1: the commit's run skipped every store the commit does not change, as the
        machine's. The machine's run reads one app root: USERPROFILE's, where the working tree has it. The commit
        holds that path as a file, so in the commit the default <checkout>/.config/freebuff-desktop is the first
        directory, and the checkout's own store there (a token, unchanged by the commit) was read by neither."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (tree, machine, checkout / "profile" / ".config" / "freebuff-desktop"):
                d.mkdir(parents=True)
            env = self._env(HOME=str(machine), USERPROFILE="profile")
            store = make_app(checkout, {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()}) / "projects" / "p1"
            store = store / "desktop-v2.db"
            (tree / "profile").write_text("not a directory\n", encoding="utf-8")

            def run(*extra, env=env):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            mine = run()
            self.assertEqual(mine.returncode, 0, "precondition: the machine's run reads USERPROFILE's root alone\n"
                             + mine.stdout + mine.stderr)
            hit = run("--committed-tree", str(tree))
            self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)
            self.assertIn(f"{store} (not the commit's", hit.stdout)
            self.assertIn(f"--db-dir {str(checkout / '.config' / 'freebuff-desktop')!r} --update-baseline", hit.stdout)
            self.assertNotIn("take the store out of the commit", hit.stdout)
            # FREEBUFF_APP_DB_DIR names another root: the default one is read in the commit, its store too
            other = tmp / "other-app"
            other.mkdir()
            named = {**env, "FREEBUFF_APP_DB_DIR": str(other)}
            self.assertEqual(run(env=named).returncode, 0, "precondition: the machine's run reads the named root")
            bare = tmp / "bare"
            bare.mkdir()
            also = run("--committed-tree", str(bare), env=named)
            self.assertEqual(also.returncode, 1, also.stdout + also.stderr)
            # where the machine's run reads it, it is left to that run
            shutil.rmtree(checkout / "profile")
            self.assertEqual(run().returncode, 1, "precondition: the machine's run reads the default root")
            left = run("--committed-tree", str(tree))
            self.assertEqual(left.returncode, 0, left.stdout + left.stderr)
            self.assertIn("SKIP", left.stdout)

    # A18 ------------------------------------------------------------------
    def test_a18_an_entry_whose_type_cannot_be_told_fails_closed(self):
        """GPT review of 25a0222, F2: where readdir() gives no type (DT_UNKNOWN), DirEntry.is_dir() looks the
        entry up and can fail (EIO, EACCES). os.walk() took such an entry for a file, so a store below it went
        unscanned and the run read SKIP or clean. The failure is simulated: the walk's own os.scandir() entries
        fail is_dir() for one directory."""
        real = os.scandir

        class Entry:
            def __init__(self, entry):
                self._entry, self.name, self.path = entry, entry.name, entry.path

            def is_dir(self, follow_symlinks=True):
                if self.name == "projects":
                    raise OSError(errno.EIO, os.strerror(errno.EIO), self.path)
                return self._entry.is_dir(follow_symlinks=follow_symlinks)

            def __getattr__(self, name):
                return getattr(self._entry, name)

        class Listing:
            def __init__(self, path):
                self._listing = real(path)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._listing.close()

            def __iter__(self):
                return self

            def __next__(self):
                return Entry(next(self._listing))

            def close(self):
                self._listing.close()

        with tempfile.TemporaryDirectory() as td:
            app = make_app(Path(td).resolve(), {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()})
            self.assertEqual(len(cads.store_files(app, strict=True)), 1, "precondition: the store is found")
            if sys.platform != "win32":     # the walk finds what Path.rglob() finds: not below a link to a directory
                aside = make_app(Path(td).resolve() / "aside", {"desktop-v2.db": b"z"})
                os.symlink(aside / "projects", app / "linked")
                (app / "projects" / "desktop-v2.wal").write_bytes(b"w")
                self.assertEqual(cads.store_files(app, strict=True), cads.store_files(app))
                self.assertEqual(len(cads.store_files(app, strict=True)), 2)
            with mock.patch.object(os, "scandir", Listing):
                with self.assertRaises(cads.FailClosed) as told:
                    cads.store_files(app, strict=True)
                self.assertIn("cannot be looked up", str(told.exception))
                said = io.StringIO()
                with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stderr(said):
                    done = cads.run(cads.parse_args(["--baseline", str(Path(td) / "b.json"), "--db-dir", str(app)]))
                self.assertEqual(done, 2, said.getvalue())
                self.assertIn("FAIL-CLOSED", said.getvalue())

    # A19 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform == "win32", "FIFOs and device files are POSIX")
    def test_a19_a_store_that_is_not_a_regular_file_fails_closed_without_waiting(self):
        """GPT review of fe30970, F3: a store was read with read_bytes() after its size was checked, whatever it was.
        A FIFO named like a store blocked the check, and so the gate, waiting for a writer that never came; a link
        to a device was read as an empty store. Each fails closed now, at once (the run is given 60 seconds); a
        regular store is still read, also through a link."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            app = make_app(tmp, {})
            store = app / "projects" / "p1" / "desktop-v2.db"

            def run():
                return subprocess.run([sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--db-dir",
                                       str(app)], capture_output=True, text=True, timeout=60, env=self._env())

            for label, make in (("a FIFO", lambda: os.mkfifo(store)),
                                ("a link to a device", lambda: os.symlink(os.devnull, store)),
                                ("a directory", lambda: store.mkdir())):
                with self.subTest(label):
                    make()
                    try:
                        done = run()
                    finally:
                        if store.is_dir() and not store.is_symlink():
                            store.rmdir()
                        else:
                            store.unlink()
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn("is not a regular file", done.stderr)
            (tmp / "real.db").write_bytes(b"y " + FAKE_ANTHROPIC.encode())
            os.symlink(tmp / "real.db", store)
            found = run()
            self.assertEqual(found.returncode, 1, found.stdout + found.stderr)
            # a store over the size is refused before it is read, by the open file's size
            with self.assertRaises(cads.StoreTooBig) as big:
                cads.read_store(store, 8)
            self.assertIn(f"is {len(FAKE_ANTHROPIC) + 2} bytes (> 8)", str(big.exception))
            # read no further than the size allowed, whatever the open file's size said when it was checked
            small = os.stat(tmp / "real.db")
            shown = os.stat_result((small.st_mode, *small[1:6], 1, *small[7:]))
            with mock.patch.object(cads.os, "fstat", return_value=shown):
                with self.assertRaises(cads.StoreTooBig) as grew:
                    cads.read_store(store, 8)
            self.assertIn("grew past 8 bytes", str(grew.exception))
            self.assertEqual(cads.read_store(store, 64), b"y " + FAKE_ANTHROPIC.encode())


    # A21 ------------------------------------------------------------------
    def test_a21_a_store_the_commit_holds_is_not_triaged_by_the_baseline(self):
        """Break test of 51ce402, H1: the baseline is keyed by a string's digest, and it triages the string at rest
        in the machine's own store. A store the commit holds with that string passed as clean, where the credential
        check keeps the commit's findings apart (`commit:`). Every hit in a store the commit changes is new, and
        --update-baseline does not record it; a store the commit does not change is still read against it."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (checkout, machine):
                d.mkdir()
            baseline = tmp / "b.json"
            triaged = {hashlib.sha256(s.encode()).hexdigest(): {**ROW, "status": "revoked"}
                       for s in (FAKE, FAKE_ANTHROPIC)}
            baseline.write_text(json.dumps({"note": "t", "digests": triaged}), encoding="utf-8")
            env = self._env(HOME=str(checkout))
            env.pop("USERPROFILE", None)
            store = make_app(tree, {"desktop-v2.db": b"x " + FAKE.encode()}) / "projects" / "p1" / "desktop-v2.db"

            def run(*extra, env=env):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(baseline), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            held = run("--committed-tree", str(tree))
            self.assertEqual(held.returncode, 1, held.stdout + held.stderr)
            self.assertIn(f"{store}: github-pat", held.stdout)
            self.assertIn("take the store out of the commit", held.stdout)
            self.assertNotIn(FAKE, held.stdout + held.stderr)
            update = run("--committed-tree", str(tree), "--update-baseline", "--note", "n")
            self.assertEqual(update.returncode, 1, update.stdout + update.stderr)
            self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["digests"], triaged)
            # the machine's own store, read here as the run on the user's checkout does not read it (A17), is triaged
            bare = tmp / "bare"
            bare.mkdir()
            other = tmp / "other-app"
            other.mkdir()
            make_app(checkout, {"desktop-v2.db": b"y " + FAKE_ANTHROPIC.encode()})
            named = {**env, "FREEBUFF_APP_DB_DIR": str(other)}
            self.assertEqual(run(env=named).returncode, 0, "precondition: the machine's run reads the named root")
            machines = run("--committed-tree", str(bare), env=named)
            self.assertEqual(machines.returncode, 0, machines.stdout + machines.stderr)
            self.assertIn("is clean (1 store(s))", machines.stdout)
            baseline.write_text(json.dumps({"note": "t", "digests": {}}), encoding="utf-8")
            untriaged = run("--committed-tree", str(bare), env=named)
            self.assertEqual(untriaged.returncode, 1, untriaged.stdout + untriaged.stderr)
            self.assertIn("(not the commit's", untriaged.stdout)


    # A20 ------------------------------------------------------------------
    def test_a20_a_name_that_is_no_text_is_shown_not_fatal(self):
        """GPT review of 8d198f8, F1 (same class): a name is bytes, and one that is no UTF-8 reaches Python as
        os.fsdecode()'s surrogates. Where the output is strict UTF-8 (a UTF-8 locale; PYTHONIOENCODING=utf-8 here),
        printing it stopped the check with a traceback. It is shown escaped, and the hit is reported, on the machine
        and in the commit."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            # what os.fsdecode() gives for b"p\xff" on POSIX; on Windows (UTF-16 names) a lone surrogate is a name too
            name = "p\udcff"
            try:
                for root in (tmp / "machine", tmp / "tree"):
                    (root / ".config" / "freebuff-desktop" / "projects" / name).mkdir(parents=True)
            except OSError as e:     # a filesystem that takes only UTF-8 names (APFS)
                if not apfs_refused(e):
                    raise
                self.skipTest(f"this filesystem refuses a name that is no UTF-8 ({e})")
            for root in (tmp / "machine", tmp / "tree"):
                (root / ".config" / "freebuff-desktop" / "projects" / name / "desktop-v2.db").write_bytes(
                    b"x " + FAKE_ANTHROPIC.encode())
            env = self._env(PYTHONIOENCODING="utf-8", USERPROFILE=str(tmp / "machine"), HOME=str(tmp / "machine"))
            for label, extra in (("the machine", ()), ("the commit", ("--committed-tree", str(tmp / "tree")))):
                with self.subTest(label):
                    done = self._run(None, tmp / "b.json", *extra, env=env, encoding="utf-8")
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertIn("p\\udcff", done.stdout)
                    self.assertIn("anthropic-key", done.stdout)
                    self.assertNotIn("Traceback", done.stderr)

    # A22 ------------------------------------------------------------------
    def test_a22_the_machine_and_the_commit_take_a_store_name_alike(self):
        """GPT review of 7133cc0, R20-F1: the machine's walk (store_files(strict=True)) matched a name with
        fnmatch.fnmatch(), which folds case on Windows, and the commit's walk (user_checkout.files_below()) with
        fnmatch.fnmatchcase(), which never does. A DESKTOP-V2.DB the commit held went unscanned on Windows, where the
        machine's walk took the same name for a store. Both walks now match as Path.rglob() does on the platform
        (user_checkout.name_matches()). Natively, on every CI platform, the two walks and Path.rglob() find the same
        names. With Windows' case rule simulated (user_checkout.NAMES_FOLD_CASE, and fnmatch's os.path.normcase()
        taken from ntpath, as on Windows, which the machine's walk used before), so do the two walks, and the commit's
        run scans the store. Each name is in a directory of its own, for file systems that fold case."""
        uc = cads.user_checkout
        names = ("desktop-v2.db", "Desktop-V2.db", "DESKTOP-V2.DB-wal", "desktop-v2", "other.db")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            checkout.mkdir()
            for root in (tree, machine):
                for i, name in enumerate(names):
                    project = root / ".config" / "freebuff-desktop" / "projects" / f"p{i}"
                    project.mkdir(parents=True)
                    (project / name).write_bytes(b"x " + FAKE.encode())
            mine = machine / ".config" / "freebuff-desktop"
            held = checkout / ".config" / "freebuff-desktop"

            def found(paths, base):
                return sorted(Path(p).relative_to(base).as_posix() for p in paths)

            def walks():
                return (found(cads.store_files(mine, strict=True), mine),
                        found(uc.files_below(held, checkout, tree, cads.STORE_GLOB), held))

            folds = sys.platform == "win32"
            native = [f"projects/p{i}/{n}" for i, n in enumerate(names)
                      if (n.lower() if folds else n).startswith("desktop-v2.")]
            machine_walk, commit_walk = walks()
            self.assertEqual(found(cads.store_files(mine), mine), native, "Path.rglob() on this platform")
            self.assertEqual(machine_walk, native)
            self.assertEqual(commit_walk, machine_walk)
            folded = [f"projects/p{i}/{n}" for i, n in enumerate(names) if n.lower().startswith("desktop-v2.")]
            with mock.patch.object(uc, "NAMES_FOLD_CASE", True, create=True), \
                    mock.patch.object(fnmatch, "os", types.SimpleNamespace(path=ntpath)):
                machine_walk, commit_walk = walks()
                self.assertEqual(machine_walk, folded, "Windows' case rule, on the machine")
                self.assertEqual(commit_walk, machine_walk, "Windows' case rule, in the commit")
                stores = cads.committed_stores(tree, checkout, [(held, None)], set())
                self.assertEqual(found((path for path, _, _ in stores), tree / ".config" / "freebuff-desktop"),
                                 folded)
                self.assertTrue(all(changed for _, changed, _ in stores), "every store is the commit's")
                upper = tree / ".config" / "freebuff-desktop" / "projects" / "p1" / "Desktop-V2.db"
                self.assertEqual(len(cads.scan_store(upper)), 1, "the token in it is found")
            # the matcher itself, against pathlib's own rule for each flavour
            for name in (*names, "desktop-v2.", "xdesktop-v2.db", ".desktop-v2.db", "DESKTOP-V2.db.bak"):
                for fold, flavour in ((True, PureWindowsPath), (False, PurePosixPath)):
                    with self.subTest(name=name, fold=fold), mock.patch.object(uc, "NAMES_FOLD_CASE", fold):
                        self.assertEqual(uc.name_matches(name, cads.STORE_GLOB),
                                         flavour(name).match(cads.STORE_GLOB))
            self.assertEqual(uc.NAMES_FOLD_CASE, os.path.normcase("Aa") != "Aa")

    # A23 ------------------------------------------------------------------
    def test_a23_a_lookup_not_modeled_is_never_left_to_the_user_checkout_run(self):
        """GPT review of 0298984, R21-F1: on Windows locate() refuses a lookup it does not model as an "error" whose
        message begins with NOT_MODELED, often with no entry of the commit on the way (used_commit False), and
        user_checkout.changes() took that for a location the commit does not change. committed_app_dirs() skipped
        the root, and committed_stores() left a store to the run on the user's checkout where that run's scan reads
        the same name, so the commit's run read SKIP over a store the commit holds. What lies past a refused lookup
        is not known: it counts as a change, and the run fails closed. The refusal is injected at
        user_checkout.locate(), the seam both walks call (no other platform refuses a lookup): at the root
        FREEBUFF_APP_DB_DIR names, at the default root, and at a store that is a link on the machine into the
        checkout, whose target Windows refuses only when the link is followed (a device path, `\\\\.\\`; the
        walk's own lookup of the link, not followed, passes). The same run without the refusal finds the token the
        commit holds, so the refusal is what decides; A24 makes one natively on Windows."""
        uc = cads.user_checkout
        real = uc.locate
        token = b"y " + FAKE_ANTHROPIC.encode()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()

            def store(root: Path, data: bytes) -> Path:
                (root / "projects" / "p1").mkdir(parents=True, exist_ok=True)
                (root / "projects" / "p1" / "desktop-v2.db").write_bytes(data)
                return root / "projects" / "p1" / "desktop-v2.db"

            for n, label in enumerate(("the root FREEBUFF_APP_DB_DIR names", "the default root",
                                       "a store on the machine that leads into the checkout")):
                checkout, tree, machine = tmp / f"checkout-{n}", tmp / f"tree-{n}", tmp / f"machine-{n}"
                for d in (checkout, tree, machine):
                    d.mkdir()
                followed_only = False
                if n == 0:
                    app_dir, refused = "data/app", checkout / "data" / "app"
                    store(tree / "data" / "app", token)
                elif n == 1:
                    app_dir, refused = None, checkout / ".config" / "freebuff-desktop"
                    store(tree / ".config" / "freebuff-desktop", token)
                else:
                    app_dir, followed_only = str(machine / "app"), True
                    refused = store(machine / "app", b"")
                    refused.unlink()
                    os.symlink(checkout / "x.db", refused)
                    (checkout / "x.db").write_bytes(b"clean")       # the working tree's copy
                    (tree / "x.db").write_bytes(token)              # the commit's
                asked: list[bool] = []

                def locate(location, where, held, follow=True, refused=refused, followed_only=followed_only,
                           asked=asked):
                    if Path(uc.raw_path(location, where)) == refused and (follow or not followed_only):
                        asked.append(follow)
                        return uc.Location("error", refused, "machine",
                                           error=f"{uc.NOT_MODELED}: a refusal this test injects")
                    return real(location, where, held, follow)

                def committed(refusing: bool) -> tuple[int, str]:
                    said = io.StringIO()
                    with mock.patch.dict(os.environ, {"HOME": str(tmp / "caller-home")}), \
                            contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), \
                            mock.patch.object(uc, "locate", locate if refusing else real):
                        for name in ("USERPROFILE", "FREEBUFF_APP_DB_DIR"):
                            os.environ.pop(name, None)
                        if app_dir is not None:
                            os.environ["FREEBUFF_APP_DB_DIR"] = app_dir
                        done = cads.run(cads.parse_args(["--baseline", str(tmp / "b.json"), "--user-checkout",
                                                         str(checkout), "--committed-tree", str(tree)]))
                    return done, said.getvalue()

                with self.subTest(refused=label):
                    done, said = committed(refusing=False)
                    self.assertEqual(done, 1, said)                      # control: the commit's token is found
                    self.assertIn("anthropic-key", said)
                    done, said = committed(refusing=True)
                    self.assertTrue(asked, "precondition: the lookup was refused")
                    self.assertEqual(done, 2, said)
                    self.assertIn("FAIL-CLOSED", said)
                    self.assertIn(f"not readable ({uc.NOT_MODELED}: a refusal this test injects)", said)

    # A24 ------------------------------------------------------------------
    @unittest.skipIf(sys.platform != "win32", "verbatim and device paths (\\\\?\\, \\\\.\\) are Windows' alone")
    def test_a24_a_verbatim_app_root_fails_closed_on_windows(self):
        """GPT review of 0298984, R21-F1, natively: FREEBUFF_APP_DB_DIR naming the checkout's data/app as a verbatim
        (`\\\\?\\`) or device (`\\\\.\\`) path is a lookup locate() refuses, with no entry of the commit
        on the way: the commit's run read SKIP over the commit's store there. It fails closed; the same root named
        plainly finds the token."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for d in (checkout, machine):
                d.mkdir()
            (tree / "data" / "app" / "projects" / "p1").mkdir(parents=True)
            (tree / "data" / "app" / "projects" / "p1" / "desktop-v2.db").write_bytes(b"y " + FAKE_ANTHROPIC.encode())
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)

            def committed(app_dir: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120,
                    env={**env, "FREEBUFF_APP_DB_DIR": app_dir})

            plain = str(checkout / "data" / "app")
            found = committed(plain)
            self.assertEqual(found.returncode, 1, found.stdout + found.stderr)     # control
            self.assertIn("anthropic-key", found.stdout)
            for form in ("\\\\?\\", "\\\\.\\"):
                with self.subTest(form=form):
                    refused = committed(form + plain)
                    self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                    self.assertIn(cads.user_checkout.NOT_MODELED, refused.stderr)

    # A25 ------------------------------------------------------------------
    def test_a25_the_machine_and_the_commit_descend_alike_into_a_junction(self):
        """GPT review of 0298984, R21-F2: on Windows DirEntry.is_dir(follow_symlinks=False) is true for a junction
        (Python's lstat() takes one for a directory), so Path.rglob() and the machine's walk (store_files(strict=True))
        descend into one, where the commit's walk (user_checkout.files_below()) took a junction outside the checkout
        for a link and did not. Below an app root on the machine, a junction into the checkout leads to what the
        commit holds there: the commit's store went unscanned, the run on the user's checkout read the working
        tree's copy, and the commit's run read SKIP. On Windows the junction is real and Path.rglob() is the oracle;
        elsewhere a link to a directory stands in for one, taken for a junction by the machine's walk (its
        DirEntry.is_dir(follow_symlinks=False)) and by user_checkout (_reparse()), the two places that tell."""
        uc = cads.user_checkout
        windows = sys.platform == "win32"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            for root, data in ((checkout, b"clean"), (tree, b"y " + FAKE_ANTHROPIC.encode())):
                (root / "data" / "projects" / "p1").mkdir(parents=True)
                (root / "data" / "projects" / "p1" / "desktop-v2.db").write_bytes(data)
            app = machine / "app"
            app.mkdir(parents=True)
            (app / "desktop-v2.db").write_bytes(b"the machine's own")
            junction = app / "linked"
            if windows:
                import _winapi
                _winapi.CreateJunction(str(checkout / "data"), str(junction))
            else:
                os.symlink(checkout / "data", junction)
            stand_in = os.lstat(junction)
            real_scandir, real_reparse = os.scandir, uc._reparse

            class Entry:
                def __init__(self, entry):
                    self._entry, self.name, self.path = entry, entry.name, entry.path

                def is_dir(self, follow_symlinks=True):
                    if not follow_symlinks and Path(self.path) == junction:
                        return True
                    return self._entry.is_dir(follow_symlinks=follow_symlinks)

                def __getattr__(self, name):
                    return getattr(self._entry, name)

            @contextlib.contextmanager
            def listed(path):
                with real_scandir(path) as entries:
                    yield (Entry(e) for e in entries)

            def reparse(st):
                if (st.st_dev, st.st_ino) == (stand_in.st_dev, stand_in.st_ino) and stat.S_ISLNK(st.st_mode):
                    return "junction"
                return real_reparse(st)

            with contextlib.ExitStack() as simulated:
                if not windows:
                    simulated.enter_context(mock.patch.object(os, "scandir", listed))
                    simulated.enter_context(mock.patch.object(uc, "_reparse", reparse))
                self.assertEqual(uc._reparse(os.lstat(junction)), "junction", "precondition: taken for a junction")
                machine_walk = sorted(p.relative_to(app).as_posix() for p in cads.store_files(app, strict=True))
                commit_walk = sorted(p.relative_to(app).as_posix() for p in uc.files_below(app, checkout, tree,
                                                                                         cads.STORE_GLOB))
                self.assertEqual(machine_walk, ["desktop-v2.db", "linked/projects/p1/desktop-v2.db"])
                if windows:
                    self.assertEqual(sorted(p.relative_to(app).as_posix() for p in app.rglob(cads.STORE_GLOB)),
                                     machine_walk, "Path.rglob() on Windows")
                self.assertEqual(commit_walk, machine_walk)
                stores = cads.committed_stores(tree, checkout, [(app, None)], {str(p) for p in
                                                                             cads.store_files(app, strict=True)})
                self.assertEqual([path for path, _, _ in stores], [tree / "data" / "projects" / "p1" / "desktop-v2.db"])
                self.assertTrue(all(changed for _, changed, _ in stores), "the store is the commit's")
                said = io.StringIO()
                with mock.patch.dict(os.environ, {"HOME": str(tmp / "caller-home"), "FREEBUFF_APP_DB_DIR": str(app)}), \
                        contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    os.environ.pop("USERPROFILE", None)
                    done = cads.run(cads.parse_args(["--baseline", str(tmp / "b.json"), "--user-checkout",
                                                     str(checkout), "--committed-tree", str(tree)]))
                self.assertEqual(done, 1, said.getvalue())
                self.assertIn("anthropic-key", said.getvalue())

    # A26 ------------------------------------------------------------------
    def test_a26_a_junction_cycle_fails_closed_and_aliases_are_each_walked(self):
        """GPT review of ec2a8f0, R22-F2: both walks descend into a junction (A25), and neither kept the directories
        above the one it lists, so a junction that leads back to one of them was walked round and round: the
        machine's walk (store_files(strict=True)) until the system refused a lookup through too many links, the
        commit's (user_checkout.files_below()) until locate() met MAX_LINKS. Both walks stop at their first
        failure, so they did fail closed, but only at the system's limit (40 levels down on Linux), with a
        message that named neither the junction nor the cycle, and how deep that is depends on the system. A
        directory whose identity (device, inode) is that of one above it now fails closed in both walks, the
        first time it is met. A directory reached by
        two junctions that is not above them is walked under each: only the walk's own ancestry counts, so no
        store is skipped for having been seen under another name. Real junctions on Windows, with Path.rglob() as
        the oracle for the aliases; elsewhere links to directories taken for junctions, as in A25. Each walk is
        stopped after LIMIT listings, so a walk that does not end fails the test rather than hanging it."""
        uc = cads.user_checkout
        windows = sys.platform == "win32"
        limit = 200
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, tree, machine = tmp / "checkout", tmp / "tree", tmp / "machine"
            app, shared = machine / "app", machine / "shared"
            for d in (checkout, tree, app, shared):
                d.mkdir(parents=True)
            (app / "desktop-v2.db").write_bytes(b"the machine's own")
            (shared / "desktop-v2.db").write_bytes(b"shared")
            junctions: set[tuple[int, int]] = set()

            def junction(at: Path, to: Path) -> None:
                if windows:
                    import _winapi
                    _winapi.CreateJunction(str(to), str(at))
                else:
                    os.symlink(to, at)
                st = os.lstat(at)
                junctions.add((st.st_dev, st.st_ino))

            real_scandir, real_reparse, real_listing = os.scandir, uc._reparse, uc.listing
            listings = {"machine": 0, "commit": 0}

            def taken_for_junction(st) -> bool:
                return (st.st_dev, st.st_ino) in junctions and stat.S_ISLNK(st.st_mode)

            class Entry:
                def __init__(self, entry):
                    self._entry, self.name, self.path = entry, entry.name, entry.path

                def is_dir(self, follow_symlinks=True):
                    if not follow_symlinks and taken_for_junction(os.lstat(self.path)):
                        return True
                    return self._entry.is_dir(follow_symlinks=follow_symlinks)

                def __getattr__(self, name):
                    return getattr(self._entry, name)

            class Listing:
                """os.scandir()'s iterator, counted: a context manager and an iterator, as the real one is (Path.walk()
                on Python 3.12, which Path.rglob() calls on Windows, iterates it as well as entering it)."""
                def __init__(self, entries):
                    self._entries = entries

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    self._entries.close()

                def __iter__(self):
                    return self

                def __next__(self):
                    entry = next(self._entries)
                    return entry if windows else Entry(entry)

                def close(self):
                    self._entries.close()

            def counted_scandir(path):
                listings["machine"] += 1
                if listings["machine"] > limit:
                    raise AssertionError(f"the machine's walk did not stop: {limit} listings")
                return Listing(real_scandir(path))

            def counted_listing(location, checkout, tree):
                listings["commit"] += 1
                if listings["commit"] > limit:
                    raise AssertionError(f"the commit's walk did not stop: {limit} listings")
                return real_listing(location, checkout, tree)

            def reparse(st):
                return "junction" if taken_for_junction(st) else real_reparse(st)

            def walks() -> tuple[list[str], list[str]]:
                listings.update(machine=0, commit=0)
                machine_walk = sorted(p.relative_to(app).as_posix() for p in cads.store_files(app, strict=True))
                commit_walk = sorted(p.relative_to(app).as_posix() for p in uc.files_below(app, checkout, tree,
                                                                                         cads.STORE_GLOB))
                return machine_walk, commit_walk

            junction(app / "one", shared)
            junction(app / "two", shared)
            with contextlib.ExitStack() as simulated:
                simulated.enter_context(mock.patch.object(os, "scandir", counted_scandir))
                simulated.enter_context(mock.patch.object(uc, "listing", counted_listing))
                if not windows:
                    simulated.enter_context(mock.patch.object(uc, "_reparse", reparse))
                self.assertEqual(uc._reparse(os.lstat(app / "one")), "junction", "precondition: taken for a junction")

                # aliases: the directory both junctions name is walked under each
                machine_walk, commit_walk = walks()
                self.assertEqual(machine_walk, ["desktop-v2.db", "one/desktop-v2.db", "two/desktop-v2.db"])
                self.assertEqual(commit_walk, machine_walk)
                if windows:
                    self.assertEqual(sorted(p.relative_to(app).as_posix() for p in app.rglob(cads.STORE_GLOB)),
                                     machine_walk, "Path.rglob() on Windows")

                # a cycle: two junctions back to the root
                junction(app / "back", app)
                junction(app / "again", app)
                self.assertEqual(uc._reparse(os.lstat(app / "back")), "junction", "precondition: taken for a junction")
                listings.update(machine=0, commit=0)
                with self.assertRaises(cads.FailClosed) as machine_refused:
                    cads.store_files(app, strict=True)
                self.assertIn("leads back to", str(machine_refused.exception))
                self.assertLessEqual(listings["machine"], 6, "fails closed the first time it meets the cycle")
                with self.assertRaises(OSError) as commit_refused:
                    uc.files_below(app, checkout, tree, cads.STORE_GLOB)
                self.assertEqual(commit_refused.exception.errno, errno.ELOOP)
                self.assertIn("leads back to", str(commit_refused.exception))
                self.assertLessEqual(listings["commit"], 6, "fails closed the first time it meets the cycle")

                said = io.StringIO()
                with mock.patch.dict(os.environ, {"HOME": str(tmp / "caller-home"), "FREEBUFF_APP_DB_DIR": str(app)}), \
                        contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    os.environ.pop("USERPROFILE", None)
                    listings.update(machine=0, commit=0)
                    done = cads.run(cads.parse_args(["--baseline", str(tmp / "b.json"), "--user-checkout",
                                                     str(checkout), "--committed-tree", str(tree)]))
                self.assertEqual(done, 2, said.getvalue())
                self.assertIn("FAIL-CLOSED", said.getvalue())
                self.assertIn("leads back to", said.getvalue())

    # A27 ------------------------------------------------------------------
    def test_a27_an_app_root_the_commit_holds_under_another_case_fails_closed(self):
        """Break test of 08f6ac5, H1: user_checkout looks the commit up by exact name. Where the checkout's file
        system matches names without regard to case, `data/app` there is the commit's `Data/app`, and the commit's
        run read SKIP ("no app root") over the store it holds. Which file system folds which names is not modeled,
        so the lookup is refused and the run fails closed; the exact name is scanned (control)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, machine = tmp / "checkout", tmp / "machine"
            for d in (checkout, machine):
                d.mkdir()
            env = self._env(HOME=str(machine), FREEBUFF_APP_DB_DIR="data/app")
            env.pop("USERPROFILE", None)

            def committed(held: str) -> subprocess.CompletedProcess:
                # One tree per run, named apart from `held`: where the temporary directory's file system matches
                # names without regard to case (Windows, macOS), `tree-data` and `tree-Data` are one directory.
                tree = tmp / ("tree-exact" if held == "data" else "tree-other")
                store = tree / held / "app" / "projects" / "p1"
                store.mkdir(parents=True)
                (store / "desktop-v2.db").write_bytes(b"y " + FAKE_ANTHROPIC.encode())
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout",
                     str(checkout), "--committed-tree", str(tree)],
                    cwd=machine, capture_output=True, text=True, timeout=120, env=env)

            hit = committed("data")
            self.assertEqual(hit.returncode, 1, hit.stdout + hit.stderr)        # control: the store is scanned
            self.assertNotIn(FAKE_ANTHROPIC, hit.stdout + hit.stderr)
            refused = committed("Data")
            said = refused.stdout + refused.stderr
            self.assertEqual(refused.returncode, 2, said)
            self.assertIn("FAIL-CLOSED", said)
            self.assertIn("not modeled: the commit holds 'Data' in", said)
            self.assertNotIn(FAKE_ANTHROPIC, said)

    # A28 ------------------------------------------------------------------
    def test_a28_an_app_store_link_the_commit_holds_is_refused(self):
        """Break test of a03f4bb, H2: a checkout with core.symlinks=false holds a link the commit holds as a file
        of the link's target text, so what the hook's checkout holds at an app root or a store the commit holds as
        a link, or reaches through one, cannot be told. The commit's run fails closed there, where it followed the
        link: even one that resolves to a store of the commit's own, read through it, and never shows the target.
        A link the commit holds below an app root under a name that is no store's is not read, as Path.rglob()
        does not read it, and a link of the checkout's own is still followed (the run on the user's checkout reads
        the store it leads to)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            checkout, machine = tmp / "checkout", tmp / "machine"
            for d in (checkout, machine):
                d.mkdir()
            env = self._env(HOME=str(machine))
            env.pop("USERPROFILE", None)

            def run(*extra, **more):
                return subprocess.run(
                    [sys.executable, str(TOOL), "--baseline", str(tmp / "b.json"), "--user-checkout", str(checkout),
                     *extra], cwd=machine, capture_output=True, text=True, timeout=120, env={**env, **more})

            def store(at: Path, data: bytes) -> None:
                at.parent.mkdir(parents=True, exist_ok=True)
                at.write_bytes(data)

            leak = b"x " + FAKE.encode()
            p1 = Path(".config") / "freebuff-desktop" / "projects" / "p1"
            cases = (
                # (label, app root FREEBUFF_APP_DB_DIR names or None, the link the commit holds, its target, a store
                # the target leads to, the message's start)
                ("the default root, resolving", None, Path(".config") / "freebuff-desktop", "real-a28",
                 Path(".config") / "real-a28" / "projects" / "p1" / "desktop-v2.db",
                 "the app root .config/freebuff-desktop in the commit is not readable (not modeled: "),
                ("a root FREEBUFF_APP_DB_DIR names, resolving", "data/app", Path("data") / "app", "real-a28",
                 Path("data") / "real-a28" / "projects" / "p1" / "desktop-v2.db",
                 "FREEBUFF_APP_DB_DIR names data/app, which in the commit is not readable (not modeled: "),
                ("a link on the way to the default root", None, Path(".config"), "conf-a28",
                 Path("conf-a28") / "freebuff-desktop" / "projects" / "p1" / "desktop-v2.db",
                 "the app root .config/freebuff-desktop in the commit is not readable (not modeled: "),
                ("a store, resolving", None, p1 / "desktop-v2.db", str(Path("..") / ".." / ".." / "real-a28.db"),
                 Path(".config") / "real-a28.db",
                 f"{p1.as_posix()}/desktop-v2.db in the commit is not readable (not modeled: "),
                ("a store, leading nowhere", None, p1 / "desktop-v2.db", "nowhere-a28", None,
                 f"{p1.as_posix()}/desktop-v2.db in the commit is not readable (not modeled: "),
            )
            for n, (label, root, link, target, leads, says) in enumerate(cases):
                with self.subTest(link=label):
                    tree = tmp / f"tree-{n}"
                    (tree / link).parent.mkdir(parents=True, exist_ok=True)
                    if leads is not None:
                        store(tree / leads, leak)
                    os.symlink(target, tree / link, target_is_directory=link.name != "desktop-v2.db")
                    more = {} if root is None else {"FREEBUFF_APP_DB_DIR": root}
                    done = run("--committed-tree", str(tree), **more)
                    said = done.stdout + done.stderr
                    self.assertEqual(done.returncode, 2, said)
                    self.assertIn("FAIL-CLOSED", said)
                    self.assertIn(says, said)
                    self.assertIn(f"{checkout / link} is a link in the commit", said)
                    for hidden in ("real-a28", "conf-a28", "nowhere-a28", "github-pat", FAKE):
                        self.assertNotIn(hidden, said)
            with self.subTest(link="no store's name, below an app root"):
                tree = tmp / "tree-beside"
                store(tree / p1 / "desktop-v2.db", b"nothing here")
                os.symlink("nowhere-a28", tree / p1 / "notes-a28")
                os.symlink("p1", tree / p1.parent / "p2", target_is_directory=True)
                done = run("--committed-tree", str(tree))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("is clean (1 store(s))", done.stdout)
            with self.subTest(link="the checkout's own"):
                elsewhere = tmp / "elsewhere-a28"
                store(elsewhere / "projects" / "p1" / "desktop-v2.db", leak)
                (checkout / ".config").mkdir()
                os.symlink(elsewhere, checkout / ".config" / "freebuff-desktop", target_is_directory=True)
                empty = tmp / "tree-none"
                empty.mkdir()
                mine = run()
                self.assertEqual(mine.returncode, 1, mine.stdout + mine.stderr)
                self.assertIn("github-pat", mine.stdout)
                self.assertNotIn(FAKE, mine.stdout + mine.stderr)
                left = run("--committed-tree", str(empty))
                self.assertEqual(left.returncode, 0, "the checkout's own, read by the run on the user's checkout\n"
                                 + left.stdout + left.stderr)


    def test_a29_the_help_names_the_refusal_of_the_commit_s_links(self):
        """Break test of 43b032e, H2: since a03f4bb's H2 a link the commit holds is refused wherever the lookup
        meets it (A28), but --committed-tree's help still said the commit was looked up "links followed, wherever
        they lead". It names the refusal."""
        out = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "COLUMNS": "100"})
        self.assertEqual(out.returncode, 0, out.stderr)
        text = " ".join(out.stdout.split())
        self.assertNotIn("wherever they lead", text)
        self.assertIn("a link the commit holds, wherever the lookup meets it, fails closed, its target unread; "
                      "other links followed", text)

    # A30 ------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the SKIP and hit headers' em dashes raised
    # UnicodeEncodeError out of print(). A machine with no app failed the gate (exit 1 instead of the SKIP's 0), and a
    # planted token exited 1 with no hit named. PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_a30_skip_and_hits_print_on_an_ascii_console(self):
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


    # A31 ------------------------------------------------------------------
    # GPT review of #203, round 2 (the same in-place write as the live-fill sheet): --update-baseline rewrote the
    # baseline in place, so a write that failed part-way left a truncated triage record, and every later run then
    # failed closed on it until it was restored from git. It now goes beside the baseline and replaces it once whole.
    def test_a31_a_failed_baseline_write_leaves_the_baseline_as_it_was(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "baseline.json"
            cads.save_baseline(path, {"0" * 64: ROW})
            before, listing = path.read_bytes(), sorted(os.listdir(td))
            with disk_full_on_write(), self.assertRaises(OSError):
                cads.save_baseline(path, {"0" * 64: ROW, "1" * 64: ROW})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(sorted(os.listdir(td)), listing)
            self.assertEqual(cads.load_baseline(path), {"0" * 64: ROW})

    # A32 ------------------------------------------------------------------
    # GPT review of #203, round 3: a symlinked baseline was read through the link but replaced at the link itself, so
    # the real baseline kept the old triage record while --update-baseline reported success. The replace now goes to
    # the file the link resolves to, as the in-place write it replaced did, and the link is left as it was.
    @NEEDS_SYMLINKS
    def test_a32_a_baseline_update_through_a_symlink_updates_the_real_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "real").mkdir()
            target, alias = Path(td) / "real" / "baseline.json", Path(td) / "alias.json"
            cads.save_baseline(target, {"0" * 64: ROW})
            alias.symlink_to(target)
            cads.save_baseline(alias, {"0" * 64: ROW, "1" * 64: ROW})
            self.assertTrue(alias.is_symlink(), "the alias must still be a link")
            self.assertEqual(alias.read_bytes(), target.read_bytes())
            self.assertEqual(cads.load_baseline(target), {"0" * 64: ROW, "1" * 64: ROW})
            self.assertEqual(os.listdir(Path(td) / "real"), ["baseline.json"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
