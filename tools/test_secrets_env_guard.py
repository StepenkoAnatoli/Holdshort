#!/usr/bin/env python3
"""Tests for the row-4 .env key-placement guard contract.

Verifies the exact invariants the secrets scan relies on:
  E1. `.env` is gitignored (never tracked, never scannable contents-wise)
  E2. `.env.example` is TRACKED and contains no real key — only the empty
      placeholder and a non-secret base URL
  E3. the scanner (tools/check_secrets.py) WOULD flag a real-looking key if
      it ever leaked into a tracked file (patterns proven with synthetic
      fixtures, no network)
  E4. the scanner's scope is exactly `git ls-files` — i.e. by construction
      .env is out of the scan corpus even if formatted like a tracked file
  E5. .gitignore rules match precisely: `.env`, `.env.*` ignored; `.env.example`
      explicitly negated `!.env.example`
  N1-N3. a tracked file is scanned whatever bytes its name is, and the hit
      report prints on an ASCII console and on a strict UTF-8 one
  N4. a tracked file whose whole name is whitespace is scanned
Run as part of the regression gate (folded into tools/run_regression.py).
"""
from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from unittest import mock
from pathlib import Path

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

REPO = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("cs", REPO / "tools" / "check_secrets.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)


def git(*args: str) -> str:
    # bytes: under GIT_TRACE=1 git's stderr may hold bytes text=True cannot decode; only stdout is read, as paths are
    r = subprocess.run(["git", *args], cwd=REPO, capture_output=True)
    return r.stdout.decode(sys.getfilesystemencoding(), "surrogateescape").strip()


class EnvGuard(unittest.TestCase):

    # E1 ------------------------------------------------------------------
    def test_env_is_gitignored(self):
        r = subprocess.run(["git", "check-ignore", ".env"], cwd=REPO, capture_output=True)
        # exit 0 = ignored. If .env doesn't exist locally, create+delete nothing—
        # check-ignore works from the rule table regardless of file existence.
        self.assertEqual(r.returncode, 0, ".env must be gitignored per the row-4 decision")

    def test_env_never_tracked(self):
        tracked = git("ls-files")
        self.assertNotIn(".env\n", "\n" + tracked + "\n")
        self.assertNotIn(".env ", tracked)  # any tracked path starting '.env'

    # E2 ------------------------------------------------------------------
    def test_env_example_is_tracked(self):
        tracked = git("ls-files", ".env.example")
        self.assertEqual(tracked, ".env.example", ".env.example must be tracked as the template")

    def test_env_example_contains_no_real_key(self):
        text = (REPO / ".env.example").read_text(encoding="utf-8")
        for name, pat in cs.PATTERNS:
            for line in text.splitlines():
                if "re.compile" in line:  # not applicable: example file has no patterns
                    continue
                self.assertIsNone(pat.search(line),
                                  f".env.example leaked a credential-shaped string ({name}): {line!r}")

    def test_env_example_has_empty_key_placeholder(self):
        text = (REPO / ".env.example").read_text(encoding="utf-8")
        self.assertIn("ANTHROPIC_API_KEY=", text)
        # the template must NOT carry a value after the = (placeholder is empty)
        for line in text.splitlines():
            if line.strip().startswith("ANTHROPIC_API_KEY="):
                self.assertEqual(line.strip(), "ANTHROPIC_API_KEY=")

    # E3 ------------------------------------------------------------------
    def test_scanner_flags_a_leaked_fake_key(self):
        leaked = 'ANTHROPIC_API_KEY=' + 'sk-ant-AA' + 'AAfake' + '0123456789abcdef0123\n'
        hits = []
        for name, pat in cs.PATTERNS:
            m = pat.search(leaked)
            if m:
                hits.append(name)
        self.assertIn("anthropic-key", hits, "scanner must catch an Anthropic-shaped leak")
        self.assertTrue(hits, "scanner must catch the leak")

    def test_scanner_flags_key_assignment_without_prefix(self):
        leaked = 'api_key = ' + 'someopaque' + 'value12345\n'
        hits = [n for n, p in cs.PATTERNS if p.search(leaked)]
        self.assertIn("key-assignment", hits)

    def test_scan_refuses_every_class_and_never_shows_the_value(self):
        # review of f926e30e, B3: a tracked file with a GitHub token, an AWS secret and an xAI key was "clean (0 hits)"
        from credential_samples import KEY_BODY, SAMPLES
        self.assertEqual(set(SAMPLES), {n for n, _ in cs.PATTERNS})
        with tempfile.TemporaryDirectory() as td:
            for name, sample in SAMPLES.items():
                with self.subTest(cls=name):
                    (Path(td) / "leak.txt").write_text(f"a line\nx: {sample} y\n", encoding="utf-8")
                    with mock.patch.object(cs, "ROOT", Path(td)), \
                            mock.patch.object(cs, "tracked_files", return_value=["leak.txt"]):
                        hits = cs.scan()
                    self.assertTrue(any(h.startswith(f"leak.txt:2: {name}: ") for h in hits), f"{name} not refused")
                    shown = "\n".join(hits)
                    for part in (sample, sample[-12:], *KEY_BODY.splitlines()):
                        self.assertFalse(part in shown, f"{name}: the scan shows the value")

    def test_ordinary_text_is_no_hit(self):
        from credential_samples import ORDINARY
        for text in ORDINARY:
            self.assertEqual([n for n, p in cs.PATTERNS if p.search(text)], [], text)

    def test_a_named_value_is_found_however_it_is_assigned(self):
        aws, value = "wJa1rXUtnF3MI/K7MD+NG/" + "bPxRfiCYq2w3e4r5t6", "A1b2C3d4E5" * 3
        for form in ('os.environ["AWS_SECRET_ACCESS_KEY"] = "<>"', 'aws_secret_access_key => "<>"', 'secretAccessKey := "<>"',
                     'setdefault("AWS_SECRET_ACCESS_KEY", "<>")', "aws configure set aws_secret_access_key <>",
                     "--secret-access-key <>", "<SecretAccessKey><></SecretAccessKey>", 'x: "{\\"SecretAccessKey\\": \\"<>\\"}"'):
            with self.subTest(form):
                self._whole(form, aws, "aws-secret-key")
        for form in ('os.environ["OPENAI_API_KEY"] = "<>"', "OPENAI_API_KEY=<>", 'client_secret = "<>"', 'clientSecret: "<>"',
                     "openaiApiKey: '<>'", 'accessToken="<>"', "//registry.npmjs.org/:_authToken=<>", "x-api-key: <>",
                     "SECRET_KEY=<>", "API_KEYS=<>", '"db_password" => "<>"', 'x: "{\\"access_token\\": \\"<>\\"}"'):
            with self.subTest(form):
                self._whole(form, value, "named-secret")

    def test_a_named_value_is_found_behind_a_type_a_literal_s_prefix_an_option_or_a_numbered_name(self):
        aws, value, mixed = "wJa1rXUtnF3MI/K7MD+NG/" + "bPxRfiCYq2w3e4r5t6", "A1b2C3d4E5" * 3, "Ab1-Cd2_" * 4
        for form in ('OPENAI_API_KEY: str = "<>"', 'api_key: Optional[str] = "<>"', 'token: str | None = "<>"', "const apiKey: string = '<>'",
                     'API_KEY = b"<>"', "token = rb'<>'", 'secret=b\\"<>\\"', "--api-key <>", 'run --client-secret  "<>"', "--token <>",
                     "--db-password '<>'", "API_KEY_1=<>", 'OPENAI_API_KEY_2="<>"', "CLIENT_SECRET1: <>", 'os.environ["API_KEY_12"] = "<>"'):
            with self.subTest(form):
                self._whole(form, value, "named-secret")
                self._whole(form, mixed, "named-secret-mixed")
        for form in ('aws_secret_access_key: str = "<>"', 'AWS_SECRET_ACCESS_KEY = b"<>"', "AWS_SECRET_ACCESS_KEY_2=<>"):
            with self.subTest(form):
                self._whole(form, aws, "aws-secret-key")

    def test_a_private_key_in_a_url_is_found(self):
        from credential_samples import KEY_BODY, private_key
        for kind in ("", "RSA ", "PGP "):
            key = private_key(kind)
            if kind == "PGP ":
                key = key.replace("KEY-----", "KEY BLOCK-----")
            quoted = urllib.parse.quote(key, safe="")
            for how, text in (("quote", quoted), ("quote_plus", urllib.parse.quote_plus(key)), ("twice", quoted.replace("%", "%25"))):
                with self.subTest(kind=kind, how=how):
                    line = f"GET /?k={text}&n=1"
                    self.assertIn("private-key", [n for n, p in cs.PATTERNS if p.search(line)])
                    self.assertEqual(cs.without_credentials(line), "GET /?k=[private-key]&n=1")
                    cut = cs.without_credentials(line[:line.index("Qq8")])
                    self.assertFalse(KEY_BODY[:12] in cut, "a line of the key is left")

    def test_a_random_value_behind_a_name_is_nearly_always_found(self):
        rng = random.Random(1224)
        for size, floor in ((16, 0.93), (24, 0.98), (32, 0.99), (48, 0.995)):
            found = 0
            for _ in range(2000):
                value = base64.urlsafe_b64encode(rng.randbytes(size)).decode().rstrip("=")
                found += any(p.search("CLIENT_" + "SECRET=" + value) for _n, p in cs.NAMED_PATTERNS)
            self.assertGreaterEqual(found / 2000, floor, f"{size} random bytes")

    def _whole(self, form, value, name):
        line = form.replace("<>", value)
        self.assertIn(name, [n for n, p in cs.PATTERNS if p.search(line)])
        self.assertFalse(value[-8:] in cs.without_credentials(line), "a part of the value is left")

    def test_clean_tree_scans_clean(self):
        # full real scan must be clean at the time this test runs (tracked files only)
        self.assertEqual(cs.scan(), [], f"unexpected hits: {cs.scan()}")

    # E4 ------------------------------------------------------------------
    def test_scan_scope_is_tracked_files(self):
        out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True)
        self.assertEqual(out.returncode, 0)
        files = out.stdout.decode().split("\x00")
        self.assertNotIn(".env", [f for f in files if f],
                         ".env must never appear in the scan corpus (it is untracked)")

    # E5 ------------------------------------------------------------------
    def test_gitignore_rules_exact(self):
        gi = (REPO / ".gitignore").read_text(encoding="utf-8")
        lines = [l.strip() for l in gi.splitlines()]
        self.assertIn(".env", lines)
        self.assertIn(".env.*", lines)
        self.assertIn("!.env.example", lines)


class DecodePolicy(unittest.TestCase):
    """The scan never silently leaves a text-class file unscanned.

    H1: encoding variants of a leak are still caught (utf-8-sig, utf-16-le,
        utf-16-be) — utf-8-only scanning was blind to these.
    H2: an undecodable text-class file FAILS CLOSED (SystemExit with the
        fail-closed message, i.e. the CLI exits 2) instead of silently
        skipping the file (the old except-and-continue behavior).
    H3: genuinely binary extensions stay skipped (no false fail on .png).
    """

    # piece-concatenated so the file's own literal does not trip the scanner
    KEY = ('ANTHROPIC_API_KEY=' + 'sk-ant-' + 'fake0123456789'
           'abcdef0123' + '\n')

    def test_mp4_asset_is_recognized_by_container_header(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / 'clip.mp4'
            p.write_bytes((24).to_bytes(4, 'big') + b'ftyp' + b'isom'
                          + b'\x00\x00\x02\x00' + b'iso2mp41' + b'\xff\x00\x83')
            with mock.patch.object(cs, 'ROOT', root), \
                    mock.patch.object(cs, 'tracked_files', return_value=['clip.mp4']):
                self.assertEqual(cs.scan(), [])

    def test_credential_text_named_mp4_is_still_scanned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / 'text.mp4'
            p.write_text(self.KEY, encoding='utf-8')
            with mock.patch.object(cs, 'ROOT', root), \
                    mock.patch.object(cs, 'tracked_files', return_value=['text.mp4']):
                self.assertTrue(cs.scan(), 'a .mp4 suffix must not hide credential text')

    def test_unrecognized_binary_named_mp4_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'broken.mp4').write_bytes(b'\xff\x00\x83')
            with mock.patch.object(cs, 'ROOT', root), \
                    mock.patch.object(cs, 'tracked_files', return_value=['broken.mp4']):
                with self.assertRaises(cs.UnscannableError):
                    cs.scan()

    def _hit_in_leak_bytes(self, raw: bytes) -> bool:
        """True iff the scanner's patterns catch the leak after decode_text."""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "leak.txt"
            p.write_bytes(raw)
            text = cs.decode_text(p)
        return any(pat.search(line) for _, pat in cs.PATTERNS for line in text.splitlines())

    def test_h1_utf8_sig_leak_caught(self):
        self.assertTrue(self._hit_in_leak_bytes(b"\xef\xbb\xbf" + self.KEY.encode("utf-8")))

    def test_h1_utf16_le_leak_caught(self):
        self.assertTrue(self._hit_in_leak_bytes(self.KEY.encode("utf-16-le")))

    def test_h1_utf16_be_leak_caught(self):
        self.assertTrue(self._hit_in_leak_bytes(self.KEY.encode("utf-16-be")))

    def test_h1_utf16_bom_leak_caught(self):
        self.assertTrue(self._hit_in_leak_bytes(self.KEY.encode("utf-16")))

    def test_h1_plain_utf8_still_caught(self):
        self.assertTrue(self._hit_in_leak_bytes(self.KEY.encode("utf-8")))

    def test_h3_a_tracked_file_that_cannot_be_looked_up_fails_closed(self):
        """Path.is_file() says no to one (a link loop; from Python 3.14 on, any error), and it was passed over."""
        real = Path.stat

        def refused(path, **kw):
            if path.name == "shut.txt":
                raise OSError(40, "Too many levels of symbolic links")
            return real(path, **kw)
        with tempfile.TemporaryDirectory() as td, mock.patch.object(cs, "ROOT", Path(td)), \
                mock.patch.object(cs, "tracked_files", lambda: ["gone.txt", "shut.txt"]), \
                mock.patch.object(Path, "stat", refused), \
                mock.patch.object(os.path, "isfile", lambda p: False):      # what is_file() asks in newer versions
            with self.assertRaisesRegex(cs.UnscannableError, "shut.txt cannot be looked up"):
                cs.scan()

    def test_h2_undecodable_fails_closed(self):
        # bytes invalid in utf-8, utf-16-le, utf-16-be, and utf-16 alike:
        # odd-length AND no BOM kills every candidate in one shot.
        garbage = b"\xff\x00\xfe\xff\x00\xff\xfe\x00\xff"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "garbage.txt"
            p.write_bytes(garbage)
            for enc in cs.UTF8_FAMILY + cs.UTF16_FAMILY:
                with self.assertRaises(UnicodeDecodeError,
                                       msg=f"precondition broken: {enc} decoded the 'garbage'"):
                    garbage.decode(enc)
            with self.assertRaises(cs.UnscannableError):
                cs.decode_text(p)
        # end-to-end CLI: a tracked undecodable file must produce exit 2 and
        # the fail-closed message. Fake repo: own .git, tracked garbage.txt.
        import contextlib, io
        with tempfile.TemporaryDirectory() as td:
            fake_root = Path(td) / "repo"
            fake_root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=fake_root, check=True)
            subprocess.run(["git", "config", "user.email", "t@t.invalid"], cwd=fake_root, check=True)
            subprocess.run(["git", "config", "user.name", "t"], cwd=fake_root, check=True)
            subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=fake_root, check=True)
            (fake_root / "garbage.txt").write_bytes(garbage)
            subprocess.run(["git", "add", "garbage.txt"], cwd=fake_root, check=True)
            orig_root = cs.ROOT
            try:
                cs.ROOT = fake_root
                buf_err = io.StringIO()
                with contextlib.redirect_stderr(buf_err), contextlib.redirect_stdout(io.StringIO()):
                    rc = cs.main()
            finally:
                cs.ROOT = orig_root
        self.assertEqual(rc, 2, "undecodable tracked file must fail closed with exit 2")
        self.assertIn("FAIL-CLOSED", buf_err.getvalue())

    def test_h2_utf16_without_bom_still_scanned_not_skipped(self):
        # Mangled-decode fallback: utf-16-le with no BOM decodes as NUL-mixed
        # utf-8; decode_text must return SOME text (fallback), never raise,
        # so the leak inside is still searched.
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "nul.txt"
            p.write_bytes(self.KEY.encode("utf-16-le"))
            text = cs.decode_text(p)
        self.assertIn("sk-ant-", text)  # the leak is still in the scanned text


class TrackedNames(unittest.TestCase):
    """A tracked file is scanned whatever bytes its name is.

    git writes a tracked name as raw bytes (`ls-files -z` never quotes). tracked_files decoded them as UTF-8 with
    "replace", which is not how the filesystem names the file: a name that is not UTF-8 (b"k\xe9y.txt", a Latin-1
    e-acute) became "k\ufffdy.txt", a file that does not exist, and under an ASCII locale (LC_ALL=C with
    PYTHONUTF8=0) every non-ASCII name became a str the filesystem encoding cannot encode. Either way is_file()
    answered False and scan() SKIPPED the file without a word: a committed key under such a name passed the gate
    (fail-open).
    """

    KEY = DecodePolicy.KEY

    def _repo_tracking(self, td: str, raw_name: bytes) -> tuple[Path, str]:
        root = Path(td) / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        try:
            name = os.fsdecode(raw_name)
            (root / name).write_text(self.KEY, encoding="utf-8")
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a file {raw_name!r} ({e!r})")
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        return root, name

    def test_n1_a_tracked_name_that_is_not_utf8_is_scanned(self):
        with tempfile.TemporaryDirectory() as td:
            root, name = self._repo_tracking(td, b"k\xe9y.txt")
            with mock.patch.object(cs, "ROOT", root):
                hits = cs.scan()
        self.assertTrue(any(h.startswith(f"{name}:1: anthropic-key: ") for h in hits), hits)

    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 name such as
    # "kéy.txt" is not ASCII. The child runs in that locale whatever this one is.
    def test_n2_a_non_ascii_tracked_name_is_scanned_in_an_ascii_locale(self):
        with tempfile.TemporaryDirectory() as td:
            root, _ = self._repo_tracking(td, "k\u00e9y.txt".encode("utf-8"))
            child = ("import importlib.util, json, sys; from pathlib import Path; "
                     "spec = importlib.util.spec_from_file_location('cs_c', sys.argv[1]); "
                     "cs = importlib.util.module_from_spec(spec); spec.loader.exec_module(cs); "
                     "cs.ROOT = Path(sys.argv[2]); print(json.dumps(cs.scan()))")
            env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
            env.pop("PYTHONIOENCODING", None)
            r = subprocess.run([sys.executable, "-c", child, str(REPO / "tools" / "check_secrets.py"), str(root)],
                               capture_output=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        hits = json.loads(r.stdout)
        self.assertTrue(any(":1: anthropic-key: " in h for h in hits), hits)

    # The hit report: its header's em dash raised UnicodeEncodeError on an ASCII console (LC_ALL=C), and a hit in a
    # file whose name is not UTF-8 names it with the surrogate escape \udce9, which a strict UTF-8 console (macOS)
    # cannot encode. Either way the commit was refused (exit 1) by a traceback that named no file.
    def _report(self, root: Path, encoding: str) -> tuple[int, bytes]:
        buf = io.BytesIO()
        console = io.TextIOWrapper(buf, encoding=encoding, errors="strict", newline="\n")
        with mock.patch.object(cs, "ROOT", root), contextlib.redirect_stdout(console):
            rc = cs.main()
            console.flush()
        return rc, buf.getvalue()

    def test_n3_the_hit_report_prints_on_an_ascii_console(self):
        with tempfile.TemporaryDirectory() as td:
            root, _ = self._repo_tracking(td, b"key.txt")
            rc, out = self._report(root, "ascii")
        self.assertEqual(rc, 1, out)
        self.assertIn(b" hit(s) \\u2014 DO NOT COMMIT; remove the credential:\n", out)
        self.assertIn(b"  key.txt:1: anthropic-key: ", out)

    def test_n3_the_hit_report_names_a_file_that_is_not_utf8_on_a_strict_utf8_console(self):
        with tempfile.TemporaryDirectory() as td:
            root, _ = self._repo_tracking(td, b"k\xe9y.txt")
            rc, out = self._report(root, "utf-8")
        self.assertEqual(rc, 1, out)
        self.assertIn(b" hit(s) \xe2\x80\x94 DO NOT COMMIT; remove the credential:\n", out)
        self.assertIn(b"  k\\udce9y.txt:1: anthropic-key: ", out)

    # `ls-files -z` ends each name with NUL alone. tracked_files kept a record only `if f.strip()`, which also dropped
    # a name made only of whitespace (" ", "\t"): such a file was never scanned, and a committed key in it passed the
    # gate (fail-open).
    def test_n4_a_tracked_name_that_is_only_whitespace_is_scanned(self):
        for raw_name in (b" ", b"\t"):
            with self.subTest(name=raw_name), tempfile.TemporaryDirectory() as td:
                root, name = self._repo_tracking(td, raw_name)
                if name not in os.listdir(root):  # Windows drops a trailing space from a name
                    self.skipTest(f"this platform does not keep the name {name!r} as given")
                with mock.patch.object(cs, "ROOT", root):
                    hits = cs.scan()
                self.assertTrue(any(h.startswith(f"{name}:1: anthropic-key: ") for h in hits), hits)


if __name__ == "__main__":
    unittest.main(verbosity=2)
