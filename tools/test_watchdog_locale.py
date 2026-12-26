#!/usr/bin/env python3
"""tools/host_watchdog.py and host_execution.py under other text encodings than UTF-8 (#214): what a command printed is
kept, and the paths the watchdog was given are printed as they are.

These tests were written in tools/test_host_watchdog.py. They are here because that file is one of the two whose injected
faults tools/fault_mutants.py inventories: it accepts only the forms those two use, and these tests use others (children
started under another locale, streams that are no console's)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_watchdog.py"
_spec = importlib.util.spec_from_file_location("hdw", TOOL)
wd = importlib.util.module_from_spec(_spec)
sys.modules["hdw"] = wd
_spec.loader.exec_module(wd)

# Child output and console lines under an ASCII locale --------------------------------------------------------------
# LC_ALL=C with Python's UTF-8 safeguards off makes the locale codec ASCII. host_execution decoded the kept output with
# that codec and errors="replace", so every non-ASCII character a command printed reached .stdout, .stderr, the state
# file's log_tail and the escalation package as U+FFFD; and host_watchdog's stderr lines (Python's backslashreplace)
# printed a path's surrogate escapes as \udcXX instead of the path's own bytes.
ASCII_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
UTF8_LOCALE = {"PYTHONUTF8": "1"}
PRINTS = ("import os; os.write(1, b'caf\\xc3\\xa9 \\xe2\\x80\\x94 \\xe6\\x97\\xa5 ok\\n'); "
          "os.write(2, b'err \\xc3\\xa9 \\xff \\xc3 end\\n')")
PROBE = ("import json, sys; sys.path.insert(0, sys.argv[1]); import host_execution as he; "
         "r = he.run([sys.executable, '-c', sys.argv[2]], 30); "
         "print(json.dumps({'rc': r.returncode, 'out': r.stdout, 'err': r.stderr}))")


# safe_print in a child: plain, non-ASCII, a surrogate-escaped path (b"\xff" is never valid, so every POSIX Python holds
# it as \udcff), plain; on stdout and stderr, both pipes (block-buffered, so an unflushed text layer shows as disorder)
SAFE_PRINT = ("import os, sys; sys.path.insert(0, sys.argv[1]); import host_watchdog as wd\n"
              "for f in (sys.stdout, sys.stderr):\n"
              "    for line in ('one', 'two \\N{EM DASH} \\N{CJK UNIFIED IDEOGRAPH-65E5}', 'path ' + os.fsdecode(b'st\\xff'), 'three'):\n"
              "        wd.safe_print(line, file=f)\n")


def report_suffix(folder: Path, stem: bytes) -> bytes:
    """What follows the state's stem in the name of its one default report: ".blocked.<16 hex>.json" (host_watchdog.py
    package_path: the hex names the state, so its value is not this file's business)."""
    found = [n for n in os.listdir(os.fsencode(folder)) if n.startswith(stem + b".blocked.")]
    if len(found) != 1 or not re.fullmatch(rb"\.blocked\.[0-9a-f]{16}\.json", found[0][len(stem):]):
        raise AssertionError(f"not one default report of {stem!r}: {found}")
    return found[0][len(stem):]


def in_locale(argv: list, settings: dict, **kw) -> subprocess.CompletedProcess:
    # PYTHONUNBUFFERED is kept: the order test (L4) must hold with the children's streams buffered and unbuffered
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LC_", "LANG", "PYTHON")) or k == "PYTHONUNBUFFERED"}
    env.update(settings)
    return subprocess.run(argv, capture_output=True, timeout=120, env=env, cwd=REPO, **kw)


@unittest.skipIf(sys.platform == "win32", "the C locale and its ASCII codec are POSIX's")
class AsciiLocale(unittest.TestCase):

    def probe(self, settings: dict) -> dict:
        done = in_locale([sys.executable, "-c", PROBE, str(REPO / "tools"), PRINTS], settings)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.decode("ascii").strip().splitlines()[-1])

    def argument(self, arg: bytes) -> str:
        """arg as a Python under the ASCII locale holds it in sys.argv."""
        done = in_locale([sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1]))", arg], ASCII_LOCALE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_l1_non_ascii_utf8_output_survives_into_stdout_and_stderr(self):
        r = self.probe(ASCII_LOCALE)
        self.assertEqual(r["rc"], 0)
        self.assertEqual(r["out"], "caf\u00e9 \u2014 \u65e5 ok\n")
        self.assertEqual(r["err"], "err \u00e9 \ufffd \ufffd end\n")

    def test_l2_invalid_bytes_are_replaced_and_a_utf8_locale_is_unchanged(self):
        expected = {"rc": 0, "out": b"caf\xc3\xa9 \xe2\x80\x94 \xe6\x97\xa5 ok\n".decode("utf-8", "replace"),
                    "err": b"err \xc3\xa9 \xff \xc3 end\n".decode("utf-8", "replace")}
        self.assertEqual(self.probe(UTF8_LOCALE), expected)  # what subprocess's text mode gives under UTF-8
        self.assertEqual(self.probe(ASCII_LOCALE), expected)

    def test_l3_the_watchdog_keeps_the_text_in_its_state_and_package_and_prints_what_it_was_given(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            name = b"st\xc3\xa9"  # a path whose bytes are not ASCII: under C it reaches Python as surrogate escapes
            child = [sys.executable, "-c", PRINTS + "; raise SystemExit(1)"]
            done = in_locale([sys.executable, str(TOOL), "--task-id", "t", "--state", bytes(root) + b"/" + name + b".json",
                              "--timeout", "30", "--allowance", "0", "--", *child], ASCII_LOCALE)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertNotIn(b"Traceback", done.stdout + done.stderr)
            # the path as given: its own bytes where Python holds it as surrogate escapes (Linux); on macOS, which
            # decodes the command line as UTF-8 whatever the locale, a real non-ASCII character, escaped like the rest
            shown = name if self.argument(name) != "st\u00e9" else b"st\\xe9"
            report = report_suffix(root, name)
            self.assertIn(b"package: " + bytes(root) + b"/" + shown + report, done.stderr)
            self.assertNotIn(b"\\udc", done.stderr)
            self.assertIn(b"blocked \\u2014 ", done.stderr)  # what an ASCII console cannot hold, escaped, not dropped
            state = json.loads(Path(os.fsdecode(bytes(root) + b"/" + name + b".json")).read_text(encoding="utf-8"))
            package = json.loads(Path(os.fsdecode(bytes(root) + b"/" + name + report)).read_text(encoding="utf-8"))
            for tail in (state["history"][0]["log_tail"], package["log_tail"]):
                self.assertIn("caf\u00e9 \u2014 \u65e5 ok\n", tail)
                self.assertIn("err \u00e9 \ufffd \ufffd end\n", tail)
            # and stdout: a completed task's non-ASCII id prints as its own bytes (Linux, as before); on macOS it is a
            # real character, escaped (before, it raised UnicodeEncodeError there after the task had run)
            done = in_locale([sys.executable, str(TOOL), "--task-id", b"caf\xc3\xa9", "--state", str(root / "s.json"),
                              "--timeout", "30", "--", sys.executable, "-c", "pass"], ASCII_LOCALE)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            shown = b"caf\xc3\xa9" if self.argument(b"caf\xc3\xa9") != "caf\u00e9" else b"caf\\xe9"
            self.assertIn(b"task " + shown + b" completed", done.stdout)
            self.assertEqual(done.stderr, b"")

    def test_l4_escaped_lines_keep_their_order_among_plain_ones_on_an_ascii_pipe(self):
        done = in_locale([sys.executable, "-c", SAFE_PRINT, str(REPO / "tools")], ASCII_LOCALE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        expected = b"one\ntwo \\u2014 \\u65e5\npath st\xff\nthree\n"
        self.assertEqual(done.stdout, expected)
        self.assertEqual(done.stderr, expected)

    def test_l5_a_utf8_console_gets_the_same_bytes_and_a_lone_surrogate_is_never_printable(self):
        # a UTF-8 console as en_US.UTF-8 gives one: strict stdout (C.UTF-8 alone gets surrogateescape from Python, and
        # not every machine has en_US.UTF-8); stderr keeps its fixed backslashreplace
        utf8 = {"LC_ALL": "C.UTF-8", "PYTHONUTF8": "0", "PYTHONIOENCODING": "utf-8:strict"}
        seen = in_locale([sys.executable, "-c", "import sys; print(sys.stdout.encoding, sys.stdout.errors, "
                          "sys.stderr.encoding, sys.stderr.errors)"], utf8)
        self.assertEqual(seen.stdout.split(), [b"utf-8", b"strict", b"utf-8", b"backslashreplace"], seen.stderr)
        done = in_locale([sys.executable, "-c", SAFE_PRINT, str(REPO / "tools")], utf8)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # the non-ASCII line exactly as print() wrote it before; the path as its own bytes, where stdout raised
        # UnicodeEncodeError (strict) and stderr printed \udcff (backslashreplace)
        expected = "one\ntwo \N{EM DASH} \N{CJK UNIFIED IDEOGRAPH-65E5}\n".encode("utf-8") + b"path st\xff\nthree\n"
        self.assertEqual(done.stdout, expected)
        self.assertEqual(done.stderr, expected)


    def test_l7_a_key_beside_kept_non_ascii_output_is_still_redacted(self):
        # what L1 keeps (a letter such as an e-acute, no longer U+FFFD) is a word character to the redaction's \b, so
        # an sk- key the command wrote right after one reached the state file and the package unredacted
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            key_bytes = b"sk-" + b"Q" * 30
            child = [sys.executable, "-c", "import os; os.write(1, b'cl\\xc3\\xa9' + b'sk-' + b'Q' * 30 + b'\\n'); "
                     "raise SystemExit(1)"]
            done = in_locale([sys.executable, str(TOOL), "--task-id", "t", "--state", str(root / "s.json"),
                              "--timeout", "30", "--allowance", "0", "--", *child], ASCII_LOCALE)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            for name in ("s.json", "s" + report_suffix(root, b"s").decode("ascii")):
                with self.subTest(file=name):
                    data = (root / name).read_bytes()
                    self.assertNotIn(key_bytes, data)
                    self.assertIn(b"[REDACTED-generic-sk-key]", data)
                    tail = json.loads(data.decode("utf-8"))
                    tail = tail["log_tail"] if "log_tail" in tail else tail["history"][0]["log_tail"]
                    self.assertIn("cl\N{LATIN SMALL LETTER E WITH ACUTE}[REDACTED-generic-sk-key]", tail)


class OtherEncodings(unittest.TestCase):
    """host_execution's promise beside L1: every encoding but ASCII decodes the kept output as before (T1)."""

    def test_l9_a_non_ascii_text_encoding_is_used_as_before(self):
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import host_execution as he
        finally:
            sys.path.pop(0)
        data = bytes(range(0x20, 0x7f)) + bytes(range(0x80, 0x100)) + "caf\N{LATIN SMALL LETTER E WITH ACUTE}".encode("utf-8")
        for encoding in ("cp1252", "latin-1", "shift_jis", "utf-8"):
            with self.subTest(encoding=encoding), patch.object(he, "_text_encoding", return_value=encoding):
                self.assertEqual(he._output_encoding(), encoding)
                self.assertEqual(he._decode(data), data.decode(encoding, "replace").replace("\r\n", "\n").replace("\r", "\n"))
        with patch.object(he, "_text_encoding", return_value="ANSI_X3.4-1968"):
            self.assertEqual(he._output_encoding(), "utf-8")

class ConsoleStreams(unittest.TestCase):
    """safe_print on streams that are not a console's: no bytes underneath, no encoding, or no stream at all."""

    def test_l6_a_stream_without_bytes_gets_escapes_and_nothing_raises(self):
        class AsciiWrapper:  # a text stream with an encoding and no .buffer, which raises on what it cannot hold
            encoding = "ascii"

            def __init__(self):
                self.parts = []

            def write(self, s):
                self.parts.append(s.encode("ascii").decode("ascii"))
                return len(s)

            def flush(self):
                pass

        wrapper = AsciiWrapper()
        wd.safe_print("a \N{EM DASH} b " + "st\udcff", file=wrapper)
        self.assertEqual("".join(wrapper.parts), "a \\u2014 b st\\udcff\n")
        plain = io.StringIO()  # no encoding: printed to as before
        wd.safe_print("a \N{EM DASH} b", file=plain)
        self.assertEqual(plain.getvalue(), "a \N{EM DASH} b\n")
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):  # pythonw
            wd.safe_print("a \N{EM DASH} b")
            wd.safe_print("a \N{EM DASH} b", file=sys.stderr)

    def test_l8_on_windows_a_lone_surrogate_is_escaped_not_written_as_a_byte(self):
        # Windows names files in UTF-16 (PEP 529: surrogatepass), so a lone U+DCFF in a name is a code unit of it, and
        # writing it as the byte 0xFF names another file. Branch only: os.name stands in for Windows, the stream for
        # its piped stderr (cp1252, backslashreplace); the real Windows console and argv are not modelled here.
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp1252", errors="backslashreplace")
        with patch.object(wd.os, "name", "nt"):
            wd.safe_print("package: st" + chr(0xDCFF) + ".blocked.json", file=stream)
        stream.flush()
        self.assertNotIn(b"st\xff.", buf.getvalue())
        self.assertIn(b"st\\udcff.blocked.json", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
