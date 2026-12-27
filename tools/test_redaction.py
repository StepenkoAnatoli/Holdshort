#!/usr/bin/env python3
"""Tests for tools/redaction.py — the pre-write transcript redaction layer.

Fixture discipline (learned the hard way, see app_db_secrets_baseline.json):
credential-shaped fixture values are built by CONCATENATION so no literal
token shape exists in this source file, and no assertion message ever prints
a fixture value — only classes and digests — so a failing run cannot leak
token-shaped text into a thread transcript (and from there into the app's
desktop-v2.db stores).
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import redaction  # noqa: E402
import check_secrets as cs  # noqa: E402
import check_app_db_secrets as appdb  # noqa: E402
from credential_samples import KEY_BODY, MIXED, ORDINARY, SAMPLES, private_key  # noqa: E402

REPO_ROOT = TOOLS.parent

def scanner_hits(text: str) -> list:
    """(class) for anything either audited scanner would still flag."""
    hits = []
    for name, pat in cs.PATTERNS + appdb.PATTERNS:
        if pat.search(text):
            hits.append(name)
    return hits


def digest16(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


class Coverage(unittest.TestCase):
    def test_every_class_has_a_sample(self):
        self.assertEqual(set(SAMPLES), {n for n, _ in redaction.PATTERNS})

    def test_sample_really_matches_its_class(self):
        by_name = dict(redaction.PATTERNS)
        for name, sample in SAMPLES.items():
            self.assertIsNotNone(by_name[name].search(sample), name)

    def test_redacted_output_defeats_every_scanner(self):
        # THE invariant: anything the gate would flag is stripped before write.
        for name, sample in SAMPLES.items():
            out, findings = redaction.redact_text(sample)
            self.assertTrue(findings, name)
            left = scanner_hits(out)
            self.assertEqual(left, [], f"{name}: {left} shapes survived redaction")

    def test_value_never_reaches_output(self):
        for name, sample in SAMPLES.items():
            out, findings = redaction.redact_text(sample)
            self.assertFalse(sample in out,
                             f"{name} value leaked (sha256={digest16(sample)}...)")
            self.assertEqual(len(findings), 1, name)
            self.assertEqual(findings[0]["class"], name)
            # by the whole of it where what the pattern matches can be the same for two
            whole = name in ("private-key", "github-app-jwt")
            match = dict(redaction.PATTERNS)[name].search(sample)
            matched = sample if whole else sample[match.start():] if name in cs._ASSIGNED else match[0]
            self.assertEqual(findings[0]["digest"], hashlib.sha256(matched.encode("utf-8")).hexdigest(), name)
            self.assertIn(digest16(matched), out)  # triage handle is kept

    def test_idempotent(self):
        for name, sample in SAMPLES.items():
            once, _ = redaction.redact_text(sample)
            twice, f2 = redaction.redact_text(once)
            self.assertEqual(once, twice, name)
            self.assertEqual(f2, [], name)

    def test_clean_text_unchanged(self):
        text = "route delegate; acceptance checks pass; spend $0.04"
        out, findings = redaction.redact_text(text)
        self.assertEqual(out, text)
        self.assertEqual(findings, [])

    def test_mixed_line_keeps_context(self):
        sample = SAMPLES["github-pat-classic"]
        out, findings = redaction.redact_text("pushed with " + sample + " in env")
        self.assertTrue(out.startswith("pushed with "), out[:20])
        self.assertTrue(out.endswith(" in env"), out[-20:])
        self.assertEqual(len(findings), 1)
        self.assertFalse(sample in out, "value leaked")

    def test_overlapping_classes_prefer_specific(self):
        for name in ("anthropic-key", "openai-style-key"):
            _out, findings = redaction.redact_text(SAMPLES[name])
            self.assertEqual(findings[0]["class"], name)

    def test_bytes_roundtrip(self):
        sample = SAMPLES["github-oauth"]
        raw = b"ledger note: " + sample.encode() + b" end"
        out, findings = redaction.redact_bytes(raw)
        self.assertFalse(sample.encode() in out, "value leaked")
        self.assertEqual(len(findings), 1)

    def test_bytes_have_the_digest_of_the_store_check(self):
        """Review follow-up of #348: read as latin-1, a value was written as UTF-8 again for its digest, and the second byte
        of a character such as U+00E0 was white space, so the character was cut and what stood behind it stayed."""
        key = private_key("RSA ").replace(KEY_BODY, "Comment: caf\u00e9 \u00e0 la carte\n\n" + KEY_BODY)
        for encoding in ("utf-8", "latin-1"):       # latin-1: bytes that are no UTF-8
            data = f"\u00e0 {key} \u00e0".encode(encoding)
            out, findings = redaction.redact_bytes(data)
            stored = [hashlib.sha256(what.encode("latin-1")).hexdigest()
                      for _, _, what in cs.credential_matches(data.decode("latin-1"), appdb.PATTERNS)]
            self.assertEqual([f["digest"] for f in findings], stored)
            self.assertTrue(out.startswith("\u00e0 [".encode(encoding)) and out.endswith("] \u00e0".encode(encoding)))
        word = "Tr0ub4dorAnd3"
        out, _ = redaction.redact_bytes(f"password={word}\u00e0!tail next \u2019".encode())
        self.assertRegex(out.decode(), r"^\[REDACTED:key-assignment:sha256=[0-9a-f]{16}\] next \u2019\Z")
        raw = bytes(range(1, 256))      # any byte passes as it was
        self.assertEqual(redaction.redact_bytes(raw), (raw, []))

    def test_white_space_of_latin_1_hides_no_value_in_bytes(self):
        """Break test of c081a1c0, B1: 0xA0 and 0x85 are no characters in UTF-8, so a name and its value were not one."""
        value = MIXED * 5       # 40 characters
        spaces = [bytes([b]) for b in range(256) if chr(b).isspace()]
        self.assertTrue({b"\x85", b"\xa0"} <= set(spaces))
        for form in (b"aws_secret_access_key =%b", b"CLIENT_SECRET=%b", b"pass" + b"word:%b", b"Authorization: Bearer%b"):
            for space in spaces:
                for before, after in ((b"caf\xe9\n", b"\nd\xe9j\xe0 vu"), (b"", b""), ("caf\u00e9 \u00e0\n".encode(), b"\ncaf\xe9"),
                                      (b"\xe9 ", b"\x85plain text"), ("\u00e9 ".encode(), b"\xa0plain text"),
                                      (b"caf\xe9 \xc3\n", "\n\u00e0 \u2019 \U0001f511".encode())):
                    with self.subTest(form=form[:9], space=space, before=before):
                        out, findings = redaction.redact_bytes(before + form % space + value.encode() + after)
                        self.assertFalse(MIXED.encode() in out, "the value is left")
                        self.assertEqual(len(findings), 1)
                        self.assertTrue(out.startswith(before) and out.endswith(after), "a byte outside the value changed")

    def test_a_value_beside_white_space_of_latin_1_has_the_digest_of_its_bytes(self):
        # review of e31541e7: the digest was that of the text the value was found in
        for space in (b"\x85", b"\xa0"):
            value = b'pass' + b'word="' + MIXED.encode() * 2 + space + b'tail'
            _, findings = redaction.redact_bytes(b"\xe9 " + value + b'" \xc2\x85\xc2\xa0')
            self.assertEqual([f["digest"] for f in findings], [hashlib.sha256(value).hexdigest()])

    def test_white_space_a_text_holds_itself_is_not_taken_for_latin_1(self):
        # review of 888a3fcc: with all of these in the text, a no-break space in the value was hashed as the byte 0xA0
        spaces = "".join(c for c in map(chr, range(0x80, 0x3001)) if c.isspace())
        value = "pass" + f'word="{MIXED * 2}\u00a0tail'
        for other in (b"", b"\x85 \xa0 "):
            _, findings = redaction.redact_bytes(other + f'{spaces} {value}"'.encode())
            self.assertEqual([f["digest"] for f in findings], [hashlib.sha256(value.encode()).hexdigest()])

    def test_no_character_is_cut_where_latin_1_reads_white_space(self):
        # the second byte of U+00E0 is 0xA0, that of U+2005 is 0x80 and its third 0x85
        for char in "\u00e0\u0105\u2005\u2020\U0001f4a0":
            for text in (f"pass" f"word={MIXED * 3}{char} {char}", f"{char} CLIENT_SECRET={MIXED * 3}{char}x end {char}"):
                with self.subTest(char=ascii(char)):
                    out, _ = redaction.redact_bytes(text.encode())
                    self.assertFalse(MIXED in out.decode(), "the value is left")     # decode(): no part of a character
                    self.assertTrue(out.endswith(char.encode()))

    def test_a_digest_is_the_store_check_s_whatever_characters_stand_in_and_around_a_key(self):
        """GPT review of 57752452: a no-break space is white space in the text, and two other characters in the store."""
        rng = random.Random(350)
        odd = "\u00a0\u0085\u2028\u3000\u00e0\u00e9\u2019\u00d7\U0001f511\u1680\ufeff"
        with tempfile.TemporaryDirectory() as td:
            store = Path(td) / "desktop-v2.db"
            for name, _ in appdb.PATTERNS:
                for n in range(60 if name == "private-key" else 12):
                    key = SAMPLES[name]
                    if name == "private-key":
                        key = key.replace("\n", rng.choice(("\n", "\r\n", "\\n", "%0A")))[:rng.choice((None, None, 60, 120, 200))]
                        for _ in range(rng.randrange(4)):      # behind its header
                            at = rng.randrange(31, len(key))
                            key = key[:at] + rng.choice(odd) + key[at:]
                    data = f"{rng.choice(odd)}{rng.choice(('', ' ', 'x '))}{key}{rng.choice(('', ' '))}{rng.choice(odd)} end".encode()
                    if n % 4 == 3:
                        data = b"\xff " + data + b" \xe0"       # bytes that are no UTF-8
                    store.write_bytes(data)
                    there = [(cls, digest) for cls, _, digest in appdb.scan_store(store)]
                    for found in (redaction.redact_bytes(data)[1], *([redaction.redact_text(data.decode())[1]] if n % 4 != 3 else [])):
                        with self.subTest(cls=name, n=n):
                            self.assertEqual([(f["class"], f["digest"]) for f in found], there[:1])

    def test_utf16_logs_redacted_with_and_without_bom(self):
        sample = SAMPLES["github-oauth"]
        for encoding, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")):
            for prefix in (b"", bom):
                raw = prefix + ("note " + sample + " end").encode(encoding)
                out, findings = redaction.redact_bytes(raw)
                decoded = out[len(prefix):].decode(encoding)
                self.assertFalse(sample in decoded, "credential shape survived UTF-16 filtering")
                self.assertTrue(out.startswith(prefix))
                self.assertEqual(len(findings), 1)

    def test_ambiguous_bytes_refused_without_output(self):
        result = subprocess.run([sys.executable, "tools/redaction.py", "--quiet"],
                                cwd=REPO_ROOT, input=b"\x00oddx", capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")

    def test_json_recursion(self):
        doc = {"reason": "via " + SAMPLES["generic-sk-key"], "n": 3,
               "nested": [{"k": SAMPLES["key-assignment"]}], "none": None, "ok": True}
        out, findings = redaction.redact_obj(doc)
        self.assertEqual(len(findings), 2)
        dumped = json.dumps(out)
        self.assertFalse(SAMPLES["generic-sk-key"] in dumped, "value leaked")
        self.assertFalse(SAMPLES["key-assignment"] in dumped, "value leaked")
        self.assertEqual(out["n"], 3)
        self.assertIsNone(out["none"])
        self.assertTrue(out["ok"])
        self.assertEqual(scanner_hits(dumped), [])

    def test_dict_keys_redacted_too(self):
        sample = SAMPLES["github-pat-classic"]
        out, findings = redaction.redact_obj({sample: "v"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(scanner_hits(json.dumps(out)), [])


class NothingIsLeft(unittest.TestCase):
    """Review of f926e30e, B3: a pattern's match can end before its credential does, and what stood after it stayed
    behind the marker."""

    def _only(self, text: str, left: str) -> None:
        out, findings = redaction.redact_text(text)
        shape = redaction.MARKER.format(cls=findings[0]["class"], digest=findings[0]["digest"][:16])
        # the texts hold a credential's shape: a message names the class, never the text
        self.assertTrue(out == left.replace("<>", shape), f"{findings[0]['class']}: not whole, or more than it")
        self.assertEqual(len(findings), 1)

    def test_every_sample_goes_whole_and_its_surroundings_stay(self):
        for name, sample in SAMPLES.items():
            with self.subTest(cls=name):
                self._only("see " + sample + " then", "see " + ("aws_" if name == "aws-secret-key" else
                                                             "CLIENT" if name.startswith("named-secret") else "") + "<> then")

    def test_a_value_goes_on_past_what_its_pattern_takes(self):
        aws = "wJa1rXUtnF3MI/K7MD+NG/" + "bPxRfiCYq2w3e4r5t6"      # 13 characters, then "/": 27 of 40 stayed
        word = "Tr0ub4dorAnd3" + "!x$y,z(1)"
        for text, left in (
                ("secret = " + aws + "\nnext", "<>\nnext"),
                ('{"token": "' + aws + '", "n": 1}', '{"<>", "n": 1}'),
                ("password=" + word + " next", "<> next"),
                ('password: "' + "Tr0ub4dorAnd3" + ' with \\" and spaces", next', '<>", next'),
                ("password='" + "Tr0ub4dorAnd3" + ' "quoted"' + "' next", "<>' next"),
                ("password='" + "Tr0ub4dorAnd3" + "!x next", "<> next"),                # never closed
                ("curl -H 'Authoriz" + "ation: Bearer " + MIXED * 2 + "+/x==' url", "curl -H '<>' url"),
                ("password: '" + "Tr0ub4dorAnd3''x9' next", "<>' next"),                  # YAML's quote
                ("password='" + "Tr0ub4dorAnd3'\\''x9' next", "<>' next"),                 # the shell's
                (json.dumps({"a": json.dumps({"my_token": MIXED * 3, "n": 1})}), '{"a": "{\\"my<>\\", \\"n\\": 1}"}'),
                (json.dumps("x\n" + SAMPLES["google-auth-key"]), '"x\\n<>"'),
                ("ghp_" + MIXED * 9 + ", next", "<>, next"),
                ("ghs_" + MIXED * 4 + "_" + MIXED + ".", "<>."),
                ("https://x/?key=" + SAMPLES["google-api-key"] + "&n=1", "https://x/?key=<>&n=1")):
            with self.subTest(shape=left):
                self._only(text, left)

    def test_a_private_key_goes_with_its_body(self):
        whole = private_key("OPENSSH ")
        for label, text, left in (
                ("block", "a\n" + whole + "\nb", "a\n<>\nb"),
                ("in JSON", json.dumps({"k": whole, "n": 1}), '{"k": "<>", "n": 1}'),
                ("CRLF", "a\r\n" + private_key("", "\r\n") + "\r\nb", "a\r\n<>\r\nb"),
                ("quoted", private_key("EC ", "\n> ") + "\nb", "<>\nb"),
                ("two", private_key() + "\n" + private_key("RSA ") + "\nb", None),
                ("cut off", whole[:whole.index("-----END")].rstrip() + "\n\n## b", "<>\n\n## b"),
                ("numbered, cut off", "".join(f"{n:6}\t{x}\n" for n, x in enumerate(whole.splitlines()[:5], 1)) + "b", "     1\t<>\nb"),
                ("logged, cut off", "".join(f"2026-12-25 INFO {x}\n" for x in whole.splitlines()[:4]) + "b", "2026-12-25 INFO <>\nb"),
                ("short lines, cut off", whole.split("\n")[0] + "\n" + "\n".join([MIXED * 3] * 4), "<>"),
                ("cut off in JSON", json.dumps(whole[:120]), '"<>"'),
                ("cut off in its first line", whole[:whole.index(KEY_BODY) + 12], "<>"),
                ("encrypted, cut off", whole.replace(KEY_BODY, "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES,00\n\n" + KEY_BODY)
                 .split("-----END")[0].rstrip(), "<>")):
            with self.subTest(label):
                out, _ = redaction.redact_text(text)
                for line in KEY_BODY.splitlines():
                    self.assertFalse(line[:12] in out, "a line of the key is left")
                if left is not None:
                    self._only(text, left)

    def test_a_quoted_header_takes_no_ordinary_lines_with_it(self):
        header = private_key("RSA ").split("\n")[0]
        end = header.replace("BEGIN", "END")
        for count in (1, 3, 9, 30, 1000):       # 1000: within 64 KiB
            log = [f"2026-12-25 10:00:{n % 60:02} INFO request {n} served in 12 ms" for n in range(count)]
            log[count // 2] += " at " + "0123456789abcdef" * 4       # a digest is no key text
            for label, lines, keys in (("a key after it", [f'looks for "{header}"', *log, private_key("RSA "), "last"], 2),
                                       ("its END quoted", [header, *log, end, "last"], 1)):
                with self.subTest(label, count=count):
                    out, findings = redaction.redact_text("\n".join(lines))
                    self.assertEqual(len(findings), keys)
                    self.assertEqual([x for x in (*log, "last") if x not in out], [])
                    self.assertFalse(KEY_BODY.splitlines()[0] in out, "a line of the key is left")

    def test_a_quoted_header_takes_no_line_that_looks_a_little_like_a_key(self):
        header = private_key("RSA ").split("\n")[0]
        path = "/home/user/Holdshort/hosts/claude/fixtures/golden/case7"
        for line in (path, '"integrity": "sha512-' + MIXED * 8 + '=="', "h1:" + MIXED * 5 + "=", "0123456789ABCDEF" * 4):
            log = [f"2026-12-25 INFO request {n} served" for n in range(3)] + ["INFO read " + line, "INFO reply 0 sent"]
            with self.subTest(line=line[:12]):
                out, _ = redaction.redact_text("\n".join([f'looks for "{header}"', *log]))
                self.assertEqual([x for x in log if x not in out], [])
        # between a quoted header and a quoted END, 33 ordinary lines before the first such line
        log = [f"2026-12-25 INFO request {n} served" for n in range(33)] + ["INFO read " + path]
        out, _ = redaction.redact_text("\n".join([header, *log, header.replace("BEGIN", "END")]))
        self.assertEqual([x for x in log if x not in out], [])

    def test_a_key_cut_off_in_a_docker_log_goes(self):
        lines = private_key("RSA ").split("\n")[:4] + ["after 1", "after 2", "after 3"]
        for fields in ([], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC," + "0A" * 16, ""], ["Version: 1", "Comment: x", ""], [""],
                       ["Charset: utf-8", "MessageID: x1", ""]):
            for wrap in ('{{"log":"{}\\n","stream":"stdout","time":"2026-12-25T10:00:00Z"}}', 'key += "{}\\n"', "INFO {}\\n"):
                with self.subTest(fields=len(fields), wrap=wrap[:6]):
                    out, _ = redaction.redact_text("\n".join(map(wrap.format, [lines[0], *fields, *lines[1:]])))
                    self.assertFalse(MIXED in out, "a line of the key is left")
                    # the first line after it can lose its last word: it stands where the key's last line would
                    self.assertEqual([x for x in ("after", *lines[5:]) if x not in out], [])

    def test_the_short_last_line_of_a_cut_off_key_goes_with_the_others(self):
        """Its place is behind the end of the line before it, whatever that line ends in, or in that line itself."""
        head, last = private_key("RSA ").split("\n")[0], "Yy7" * 8
        lines = [head, MIXED * 6 + "Zz9/", MIXED * 6 + "Xx8+", last]
        for label, wrap, newline in (
                ("shell", "{}\\", "\n"), ("colours", "\x1b[32m{}\x1b[0m", "\n"), ("CSV", '"{}";1', "\n"),
                ("log", "2026-12-25 INFO {} (stdout)", "\n"), ("spaces", "{}", " "), ("CR", "{}", "\r"),
                ("URL", "{}", "%0A"), ("table", "| {} |", "\n\n"), ("strings", '"{}"', ", ")):
            for end in (last, last[:9]):
                with self.subTest(label, end=len(end)):
                    out, _ = redaction.redact_text(newline.join(map(wrap.format, [*lines[:3], end])))
                    self.assertFalse(end in out or MIXED in out, "a line of the key is left")
        for newline in ("\n", "\r\n"):         # a record of a log for each line
            out, _ = redaction.redact_text(newline.join('app 1 | {"log":"' + x + '\\n","s":1}' for x in [*lines, "after 1", "after 2"]))
            self.assertFalse(last in out or MIXED in out, "a line of the key is left")
            self.assertIn("after 2", out)
        for label, text in (("URL", "%0A".join(lines).replace("/", "%2F").replace("+", "%2B")),
                            ("JSON", json.dumps("\n".join(lines)).replace("/", "\\/")),
                            ("fields in a table", "\n\n".join(f"| {x} |" for x in [head, "Version: 1", "", *lines[1:]]))):
            with self.subTest(label):
                out, _ = redaction.redact_text(text)
                self.assertFalse(last in out or MIXED in out, "a line of the key is left")

    def test_a_cut_off_key_wrapped_short_goes_behind_a_prefix_and_however_often_it_is_escaped(self):
        head, tail = private_key("RSA ").split("\n")[0], "Yy7" * 3
        for width in (16, 20, 24, 32, 39):
            # another line each time: no two lines of a key are the same
            key = base64.b64encode(random.Random(width).randbytes(3 * width)).decode().replace("=", "A")
            body = [key[n:n + width] for n in range(0, 4 * width, width)]
            for how, wrap in (("log", "2026-12-27 10:00:00 app | {}"), ("grep", "k.pem:12:{}"), ("quoted", '  "{}",'), ("shell", "+ {} \\"),
                              ("docker", '{{"log":"{}\\n","stream":"stdout","time":"2026-12-27T10:00:00Z"}}'), ("plain", "{}")):
                for fields in ([], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC," + "0A" * 16, ""]):
                    for newline in ("\n", "\r\n", "\\n", "\\\\n", "\\\\\\\\n", "\\r\\n", "\\u000a", "%0A", "%250D%250A"):
                        if how == "docker" and newline[0] in "\\%":
                            continue
                        with self.subTest(width=width, how=how, fields=len(fields), newline=newline):
                            lines = ["before", *map(wrap.format, [head, *fields, *body, tail])]
                            for text in (newline.join(lines), newline.join(lines[:-1])):
                                out, _ = redaction.redact_text(text)
                                self.assertFalse(any(x in out for x in (*body, tail)), "a line of the key is left")
                                self.assertIn("before", out)

    def test_the_last_line_of_a_cut_off_key_goes_at_the_end_of_a_json_string(self):
        """Break test of c081a1c0, B2: it stayed behind a prefix where a break was `\\u000a` or a slash `\\/`; so did the lines
        of a key wrapped short whose breaks are bare CR."""
        head, rng = private_key("RSA ").split("\n")[0], random.Random(2)
        for width in (20, 32, 64, 70):
            for size in (3, 9, width - 1):
                key = base64.b64encode(rng.randbytes(4 * width)).decode()[:3 * width + size]
                lines = [key[n:n + width] for n in range(0, len(key), width)]
                for prefix in ("log | ", "2026-12-27T10:00:00Z app: ", "> ", ""):
                    text = json.dumps("\n".join(prefix + x for x in [head, *lines]))
                    for how, value in (("n", text), ("u000a", text.replace("\\n", "\\u000a")), ("slash", text.replace("/", "\\/")),
                                       ("CR", text.replace("\\n", "\\r")), ("u000d", text.replace("\\n", "\\u000d")), ("twice", json.dumps(text))):
                        with self.subTest(width=width, size=size, prefix=prefix, how=how):
                            out, _ = redaction.redact_text('{"k":' + value + ',"n":"after"}')
                            left = [x for x in lines if prefix + x.replace("/", "\\/" if how == "slash" else "/") in out or len(x) > 9 and x in out]
                            self.assertEqual(len(left), 0)
                            if size < 10:       # a longer one takes the next word too, as before
                                self.assertTrue(out.endswith('"n":"after"}'))
        # the place under the last line is the "n" of a break: "nthe" is no last line
        for size in (8, 9, 10):
            text = json.dumps("\n".join([*("app[12]: " + x for x in (head, MIXED * 6, MIXED * 6)), "-" * size, "the end"]))
            self.assertTrue(redaction.redact_text(text)[0].endswith('the end"'), size)
        body = [MIXED * 3 + x for x in ("Aa1b", "Bb2c", "Cc3d", "Dd4e")]
        for prefix in ("", "log | "):
            out, _ = redaction.redact_text("\r".join(prefix + x for x in [head, *body, "after 1", "after 2"]))
            self.assertFalse(MIXED in out, "a line of the key is left")
            self.assertIn("after 2", out)

    def test_a_header_that_stands_before_the_lines_of_its_key_does_not_hide_them(self):
        key = base64.b64encode(random.Random(1).randbytes(96)).decode()
        lines = [f"app[1]: key: {private_key().splitlines()[0]}", *(f"app[1]: {key[n:n + 32]}" for n in range(0, 128, 32)), "app[1]: done 1"]
        out, _ = redaction.redact_text("\n".join(lines))
        self.assertFalse(any(key[n:n + 32] in out for n in range(0, 128, 32)), "a line of the key is left")
        self.assertIn("app[1]: done 1", out)

    def test_a_key_wrapped_short_goes_behind_a_prefix_of_any_length(self):
        # review of a4fcd551: a bound of 512 characters cut the run that crossed it
        key = base64.b64encode(random.Random(2).randbytes(96)).decode()
        body = [key[n:n + 32] for n in range(0, 128, 32)]
        for size in (20, 380, 490, 500, 511, 2_000, 10_000):
            with self.subTest(size=size):
                out, _ = redaction.redact_text("\n".join([private_key().splitlines()[0], *("." * size + x for x in body), "end 1"]))
                self.assertFalse(any(x in out for x in body), "a line of the key is left")
                self.assertIn("end 1", out)

    def test_a_line_of_a_key_that_crosses_the_window_goes(self):
        # review of 13880340: _KEY_MAX cut the line that crossed it
        for size, count in ((10_000, 7), (33_000, 2), (60_000, 2)):
            with self.subTest(size=size):
                out, _ = redaction.redact_text("\n".join([private_key().splitlines()[0], *["." * size + "Ab1Cd2Ef" * 3] * count, "end 1"]))
                self.assertFalse("Ab1Cd2Ef" in out, "a line of the key is left")
                self.assertIn("end 1", out)

    def test_a_key_wrapped_at_16_goes_though_its_first_lines_hold_no_digit(self):
        body = ["AbCdEfGhIjKlMnOp", "QrStUvWxYzAbCdEf", "A1b2C3d4E5F6g7H8", "GhIjKlMnOpQrStUv"]
        out, _ = redaction.redact_text("\n".join("log | " + x for x in [private_key().splitlines()[0], *body, "end 1"]))
        self.assertFalse(any(x in out for x in body), "a line of the key is left")
        self.assertIn("log | end 1", out)

    def test_the_lines_after_a_quoted_header_stay_though_they_hold_a_name_or_an_id(self):
        header = private_key("RSA ").split("\n")[0]
        for log in (["INFO read msg01A9bC8dE7fG6hI5jK4 done", "INFO sent 200", "INFO closed"],
                    ["at loadPrivateKeyFromPEM2(x)", "at createServerWithKey(y)", "at main(z)"],
                    ["commit 9ecb6f74f1812a2bd8c18ac258558bed2a79de7e", "commit 3bd41d508a1540fa9495f41ca4697d7d0bd0e84e"]):
            text = "\n".join([f'WARN the pattern looks for "{header}" here', *log])
            with self.subTest(log=log[0][:12]):
                self.assertEqual([x for x in log if x not in redaction.redact_text(text)[0]], [])

    def test_a_quoted_header_takes_no_line_of_a_log_that_holds_a_value_a_path_or_a_name(self):
        """Break test of c081a1c0, F1: hundreds of them went where they had one length."""
        header, rng = private_key("RSA ").split("\n")[0], random.Random(3)
        def b64(size): return base64.b64encode(rng.randbytes(size)).decode()[:size]
        def word(size): return "".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=size))
        shapes = {"value": lambda n: f"INFO {n % 60:02} session={b64(24)}", "value, text": lambda n: f"INFO session={b64(24)} served",
                  "named": lambda n: f"INFO id:{b64(24)}", "under it": lambda n: f"log | session={b64(24)}",
                  "path": lambda n: f"INFO open /srv/app{n % 10}/src/{word(6).title()}/{word(8)}/x{n % 10}",
                  "class": lambda n: f"  at {word(4)}{word(7).title()}{word(6).title()}{n % 10}"}
        for name, line in shapes.items():
            for before in (f'WARN looks for "{header}" here', f"INFO pattern {header}", f"log | {header}", f"WARN header {header} seen"):
                for count in (2, 10, 300):
                    log = [*(line(n) for n in range(count)), "end of log"]
                    out = redaction.redact_text("\n".join([before, *log]))[0].split("\n")
                    with self.subTest(name, count=count):
                        self.assertEqual(sum(x not in out for x in log), 0)

    def test_no_line_of_a_cut_off_key_stays_whatever_its_letters_and_what_stands_around_it(self):
        """Review of e31541e7: a line stayed where most of its letters were small ones, or a word stood before it. A run against
        c081a1c0 found the others."""
        head, wide = private_key("RSA ").split("\n")[0], "Gh1Jk2Mn" * 8
        small = ["bbxot3Kc" + "bltt7aik", "tEyXdtoU" + "YqnViy3m", "FdLRlhdd" + "1r98hnke"]
        long, last = ["aS9QC/z6zE8kK94S" + "PVQGYtRMULkyRVr1", "i6opzNSv4ck/CZj2" + "WjLbVy4f5Da9QZs2", "utxs73bC0dE1fG2h" + "I3jK4lM5nO6pQ7r8"], "Yy7" * 3
        for name, before, prefix, after, lines in (
                ("small letters", "log | ", "log | ", "", small), ("a word before the last", "log | ", "log | ", "", [wide, wide, "key " + last]),
                ("and nothing before the others", "", "", "", [wide, wide, "key " + last]), ("and more behind it", "> ", "> ", '",', [wide, wide, "key " + last]),
                ("a tag", "", "", "<br>", [wide, wide, last]), ("another end of the header", 'x "', "log | ", " |", [*long, last]),
                # review of 888a3fcc: two lines that look like names, and a last one that does not
                ("names", "log | ", "log | ", "", ["bbxotKcb" + "lttaik73", "tEyXdtoU" + "yqnViy33", "Ab1Cd2Ef"]),
                ("a path", "log | ", "log | ", "", ["abc/dtoU" + "yqnViy33", "abc/Kcbl" + "ttaik73A", "Ab1Cd2Ef"]),
                ("a name before all", "line=", "line=", "", [*long, last]), ("one line and a short one", "", "app 1 | ", "", [long[0], long[1][:17]])):
            for newline in ("\n", "\r\n", "\r", "%0A", "\\u000a", "\\\\n"):
                text = newline.join([before + head + (" here" if name.startswith("another") else after), *(prefix + x + after for x in lines)])
                for how in (text, '{"k":"' + text + '"}'):
                    with self.subTest(name, newline=newline, json=how != text):
                        out, _ = redaction.redact_text(how)
                        self.assertFalse(any(x.removeprefix("key ") in out for x in lines), "a line of the key is left")

    def test_the_last_line_of_a_cut_off_key_goes_whatever_ends_the_lines(self):
        """Break test of 83bd842c: it stayed where lines end in CR CR LF (CRLF written again as text on Windows), CR CR or LF CR."""
        head, rng = private_key("RSA ").split("\n")[0], random.Random(6)
        def b64(size): return base64.b64encode(rng.randbytes(size)).decode()[:size]
        breaks = ["\n", "\r\n", "\r", "\r\r\n", "\r\r", "\n\r", "\r\n\r", "\n\n", "\r\n\r\n", "\u2028", "\x85", "\x0b", "\x0c"]
        mixed = [lambda n, a=a, b=b: a if n < 2 else b for a in breaks for b in breaks]     # and the header's line ends in another
        for prefix, after in (("app-1  | ", ""), ("", ""), ("> ", '",'), ("", "<br>"), ('"', '"')):
            for width in (24, 64):
                for size in (8, 26 if width > 26 else 20):
                    lines = [prefix + x + after for x in (head, b64(width), b64(width), b64(size - 2) + "A1")]
                    last = lines[-1][len(prefix):len(prefix) + size]
                    for number, brk in enumerate(mixed):
                        text = "".join(x + brk(n) for n, x in enumerate(lines[:-1])) + lines[-1]
                        for how, value in (("raw", text), ("JSON", json.dumps({"k": text})), ("twice", json.dumps(json.dumps({"k": text}))),
                                           ("more", text + brk(3) + prefix + "after 1" + brk(4) + prefix + "after 2")):
                            with self.subTest(prefix=prefix, after=after, width=width, size=size, breaks=number, how=how):
                                out, _ = redaction.redact_text(value)
                                self.assertFalse(last in out, "the last line is left")
                                self.assertTrue(how != "more" or out.endswith("after 2"))
                                if width == 64 and size == 26:
                                    self.assertFalse(last.encode() in redaction.redact_bytes(b"caf\xe9 " + value.encode())[0], "the last line is left")

    def test_a_key_wrapped_short_goes_behind_a_quote_and_fields(self):
        head = private_key("RSA ").split("\n")[0]
        lines = ["Qzru73gD" + "CzbZhaLU", "vfcxJlrX" + "xifVgYvp", "heb3CWWD" + "SgyiPAQU", "P1Av++fV" + "rI2EYCG0", "Yy7Zz9"]
        for fields in ([], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC," + "0A" * 16, ""]):
            for after in ("", '"', "<br>", " |"):
                text = "\n".join(x + after for x in [head, *fields, *lines])
                for value in (text, json.dumps(text), json.dumps({"k": "see " + text, "n": 1})):
                    with self.subTest(fields=len(fields), after=after, json=value != text):
                        self.assertFalse(any(x in redaction.redact_text(value)[0] for x in lines), "a line of the key is left")

    def test_the_last_line_of_a_key_goes_where_escaped_and_real_breaks_are_mixed(self):
        # review of e3675fe7: the line before the last was taken to begin at the header, a real break behind it
        head, lines, last = private_key("RSA ").split("\n")[0], ["Ab1Cd2Ef" * 8, "Gh3Ij4Kl" * 8], "Mn5Op6Qr"
        for after in (" |", '",', "</td>", ""):
            for escaped in ("\\n", "\\r\\n", "\\\\n"):
                for real in ("\n", "\r\n"):
                    for breaks in ((escaped, escaped, real), (real, escaped, real), (escaped, real, real), (real, real, escaped), (escaped, real, escaped)):
                        text = "".join(x + after + brk for x, brk in zip([head, *lines], breaks)) + last + after
                        with self.subTest(after=after, breaks=breaks):
                            self.assertFalse(last in redaction.redact_text(text)[0] or last.encode() in redaction.redact_bytes(text.encode())[0], "the last line is left")

    def test_the_last_line_of_a_cut_off_key_goes_behind_a_line_that_holds_a_field_and_key_text(self):
        # review of a488ebe4: the search ended at the field
        head, long, last = private_key("RSA ").split("\n")[0], ["Ab1Cd2Ef" * 8, "Gh3Ij4Kl" * 8, "Uv5Wx6Yz" * 8], "Mn5Op6Qr"
        for field in ("Comment: ", "Version: ", "Hash: "):
            for at in range(3):
                body = [field * (n == at) + x for n, x in enumerate(long)]
                for prefix, after in (("", ""), ("log | ", ""), ("log | ", " |"), ('\\"', "")):
                    for newline in ("\n", "\r\n", "\r\r\n", "\\n"):
                        with self.subTest(field=field, at=at, prefix=prefix, after=after, newline=newline):
                            out, _ = redaction.redact_text(newline.join(prefix + x + after for x in [head, *body, last]))
                            self.assertFalse(last in out or any(x in out for x in long), "a line of the key is left")
        for newline in ("\n", "\r\n", "\r", "\\n"):       # and behind a line that holds nothing but fields
            for prefix, after in (("", ""), ("log | ", ""), ("log | ", " |"), ("<td>", "</td>"), ("", '\\",')):
                text = newline.join(prefix + x + after for x in [head, *long, "Comment: x", "Version: 1", last])
                self.assertFalse(last in redaction.redact_text(text)[0], "a line of the key is left")

    def test_the_lines_of_a_log_after_a_key_wrapped_short_stay(self):
        # review of e3675fe7: a shorter word in the next line was taken for the key's last one, whatever stood before it
        head, lines = private_key("RSA ").split("\n")[0], ["Qzru73gD" + "CzbZhaLU", "vfcxJlrX" + "xifVgYvp", "heb3CWWD" + "SgyiPAQU"]
        for log in ("status OK", "GET /health", "took 12ms", "wrote /var/log/App1", "at 10:00:00Z", "It is done, says X1"):
            out, _ = redaction.redact_text("\n".join("log | " + x for x in [head, *lines, log, "end"]))
            self.assertTrue(out.endswith(f"\nlog | {log}\nlog | end"), log)

    def test_an_escaped_key_ends_where_it_ends(self):
        key = private_key("RSA ")
        for deep in range(4):
            text = json.dumps({"k": key + "\n", "n": "after"})
            for _ in range(deep):
                text = json.dumps(text)
            out, findings = redaction.redact_text(text)
            self.assertEqual(len(findings), 1)
            self.assertFalse(MIXED in out or "END" in out, "a part of the key is left")
            self.assertIn("after", out)
            cut, _ = redaction.redact_text(text[:text.index("Qq8+")] + '" after')
            self.assertFalse(MIXED in cut, "a line of the key is left")

    def test_a_path_in_a_record_after_a_quoted_header_takes_no_other_line_of_it(self):
        log = [f"request {n} served" for n in range(30)]
        for first in ("home/User1/project/src/components/Buttons/index", MIXED * 6 + "Zz9/"):
            record = json.dumps({"path": first, "out": "\n".join(log)})
            out, _ = redaction.redact_text("saw " + private_key().split("\n")[0] + "\n" + record + "\nlast")
            self.assertEqual([x for x in (*log[2:], "last") if x not in out], [])

    def test_a_whole_key_goes_however_its_lines_are_wrapped(self):
        body = "\n".join([MIXED * 6 + "Zz9/"] * 12 + ["Qq8+" * 5 + "=="])
        enc = "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC," + "0A" * 16 + "\n\n"
        keys = {"RSA": private_key("RSA ").replace(KEY_BODY, body), "encrypted": private_key("RSA ").replace(KEY_BODY, enc + body),
                "small": private_key().replace(KEY_BODY, MIXED * 6 + "Zz9/"),
                "wrapped at 32": private_key().replace(KEY_BODY, "\n".join([MIXED * 3 + "Zz"] * 20)),
                "PGP": private_key("PGP ").replace("KEY-----", "KEY BLOCK-----").replace(
                    KEY_BODY, "Version: 1\nComment: x\n\n" + body[:-2] + "\n=Ab9/")}
        wraps = {"log": "2026-12-25 10:00:00 INFO {}", "syslog": "Dec 25 10:00:00 host app[12]: {}", "grep": "key.pem:12:{}",
                 "cat -n": "    12\t{}", "docker": '{{"log":"{}\\n","stream":"stdout","time":"2026-12-25T10:00:00Z"}}',
                 "pod": "[pod/" + "a-long-name-" * 8 + "] 2026-12-25T10:00:00Z stdout F {}", "br": "{}<br>", "span": "<span>{}</span>",
                 "echo": 'echo "{}" >> k.pem', "csv": '7,"{}",x', "join": '    "{}\\n" + // part', "add": 'key += "{}\\n"', "diff": "+{}",
                 "record": '{{\n "a": 1,\n "b": 2,\n "c": 3,\n "d": 4,\n "text": "{}",\n "e": 5,\n "f": 6,\n "g": 7\n}}'}
        for kind, key in keys.items():
            for how, wrap in wraps.items():
                for newline in ("\n", "\r\n", "\\n", "\\r\\n"):
                    with self.subTest(kind=kind, how=how, newline=newline):
                        text = newline.join(wrap.format(x) for x in ["before", *key.split("\n"), "after"])
                        out, findings = redaction.redact_text(text)
                        self.assertEqual(len(findings), 1)
                        self.assertFalse(any(x in out for x in (MIXED, "Qq8+", "Ab9/", "ENCRYPTED")), "a part of the key is left")
                        self.assertIn("before", out)
                        self.assertIn("after", out)

    def test_matches_that_overlap_are_one(self):
        # the second begins inside the first and ends after it
        text = "token=" + MIXED + "xx;" + SAMPLES["github-pat-classic"] + " b"
        self._only(text, "<> b")

    def test_a_value_beside_its_key_in_an_object(self):
        word = "Tr0ub4dorAnd3" + "!x"
        out, findings = redaction.redact_obj({"password": word, "n": [{"client_secret": MIXED * 3}],
                                              "token": "short", "tokens": MIXED * 3, "note": "password rules"})
        self.assertEqual([f["class"] for f in findings], ["key-assignment", "named-secret"])
        self.assertTrue(out["password"].startswith("[REDACTED:") and out["n"][0]["client_secret"].startswith("[REDACTED:"))
        self.assertEqual((out["token"], out["note"]), ("short", "password rules"))
        self.assertTrue(out["tokens"] == MIXED * 3)
        self.assertEqual(scanner_hits(json.dumps(out)), [])

    def test_a_named_value_goes_whole_though_a_part_of_it_is_a_credential_too(self):
        # GPT review of 3436ef8e, 2
        aws, word = SAMPLES["aws-access-key-id"], "hunter2-Longvalue99-Qz"
        for value in (f"{word} {aws}", f"{aws} {word}"):
            out, findings = redaction.redact_obj({"password": value, "n": {"client_secret": value + MIXED * 2}})
            self.assertFalse(any(x in json.dumps(out) for x in (word, aws, MIXED)), "a part of the value is left")
            self.assertIn("key-assignment", [f["class"] for f in findings])
            self.assertIn("aws-access-key-id", [f["class"] for f in findings])
        for value in (SAMPLES["private-key"] + " " + word, f"x {word} {aws}", f"\u00e9 {word} {aws}"):
            self.assertRegex(redaction.redact_obj({"password": value})[0]["password"], r"^\[REDACTED:[^\]]*\]\Z")
        # a value that is one credential keeps its class, and one that no key names keeps the rest
        self.assertIn("[REDACTED:aws-access-key-id:", redaction.redact_obj({"password": aws})[0]["password"])
        self.assertTrue(redaction.redact_obj({"note": f"{word} {aws}"})[0]["note"].startswith(word + " [REDACTED:"))

    def test_ordinary_text_stays(self):
        for text in ORDINARY:
            with self.subTest(text=text):
                self.assertEqual(redaction.redact_text(text), (text, []))

    def test_time_is_linear(self):
        head = "-----BEGIN " + "PRIVATE " + "KEY-----\n"
        began = time.monotonic()
        for text in (head + "1" * 60_000, head + "1" * 60_000 + "!", head + "+" * 60_000 + "-----", (head + "A" * 50 + "\n") * 5_000,
                     # GPT review of 3436ef8e, 3: _KEY_LINES reads each of these in one way only
                     head + "A" * 16 * 4_000 + "-", head + ("A" * 15 + "/") * 4_000 + ".", head + ("A" * 16 + "+") * 4_000 + "_",
                     head + ("A" * 16 + "\n") * 4_000 + "-", head + "x " * 30_000 + head.replace("BEGIN", "END"),
                     # a long run of what begins an escape, and of lines wrapped short
                     head + "\\" * 200_000, head + "%25" * 60_000, head + "\\\\n" * 50_000, "app | " + head + ("app | " + MIXED * 3 + "\n") * 4_000):
            redaction.redact_text(text)
        self.assertLess(time.monotonic() - began, 3)        # 23 s for the first of them, once
        # GPT review of 57752452: many runs in a line behind a header, in one line, in eight, behind many headers
        run, end = "AbCdEfGhIjKlMnOp!", "\nlog | "
        for text in (head + end + run * 20_000, (head + end + run * 4_000 + "\n") * 5, head + end + run * 3_000 + end + run * 20_000, head + (end + run * 2_500) * 8, head + end + "Ab1!" * 80_000,
                     ("log | " + head + (end + run * 4) * 8 + "\n") * 600, (head + end + run * 30 + "\n") * 600,
                     head + (("\\\\n") + "log | " + run * 2_500) * 8,
                     # break test of c081a1c0: what stands before a header, and lines that break at CR
                     "1" * 200_000 + head + "1" * 200_000 + "\n" + run, ("9" * 50 + head[:-1]) * 4_000, (head + "log | " + MIXED * 3 + "\r") * 4_000,
                     "=" * 100_000 + head + "=" * 100_000 + run, head + ("log | " + MIXED * 8 + "\r") * 5_000):
            began = time.monotonic()
            redaction.redact_text(text)
            self.assertLess(time.monotonic() - began, 3)        # 0.1 s; 4 s for the first at 8,000 runs, once
        # review of e31541e7: what stands behind a header in its line; 11 s for the first
        for text in (head[:-1] + " " * 40_000 + "!\nlog | " + MIXED * 3, (head[:-1] + " " * 400 + "!\nlog | " + MIXED * 3 + "\n") * 400,
                     head[:-1] + "\\ r" * 40_000 + "!\nlog | " + MIXED * 3 + " \\" * 40_000 + "!", head + MIXED * 8 + "\n" + "a" * 60_000 + "\\" * 60_000 + "!",
                     head + ("log | " + "Ab1Cd2Ef" * 3 + "!") * 8_000 + "\nlog | " + "Ab1Cd2Ef!" * 25_000,
                     head + ("log | " + "a" * 60_000 + "Ab" * 8 + "+!\n") * 3, head + ("log | " + "aB" * 30_000 + "+!\n") * 3,
                     *(head + MIXED * 8 + x * 60_000 + end + MIXED * 8 for x in ("\r", "\\r", "\\\\r", "%0D", "\n\r", "\r\r\n", "\\r\\n", "\u2028", "\r\\r", "\\u000d")
                       for end in ("", "!", "\\")),
                     head + "Comment: x\n" * 20_000, head + ("Hash: " + MIXED * 8 + "\n") * 5_000, (head + "Version: 1\n" * 20) * 1_000,
                     head + "Comment: " * 20_000 + "\n" + MIXED * 3, head + ("log | Comment: " + MIXED * 3 + "\n") * 5_000 + "Mn5Op6Qr",
                     head + "x " * 40_000 + MIXED * 8 + "\n" + "x " * 80_000):
            began = time.monotonic()
            redaction.redact_text(text)
            self.assertLess(time.monotonic() - began, 3)
        # review of b24d3e09: many runs in a line, each refused for one reason and only the last a key's; 2.6 s for 1,000 names
        name, path, key = "bbxotKcblttaik73!", "abc/dtoUyqnViy33!", MIXED * 3
        for label, first, second, third in (
                ("names", name, name, "X" + name), ("names to the end", name, name, name), ("paths", path, path, "X" + path[1:]), ("paths to the end", path, path, path),
                ("values", "id=" + key + "!", "id=" + key + "!", "id=" + key + "!"), ("no random run", "ABCDEFGHIJKLMNOP!", "ABCDEFGHIJKLMNOP!", "ABCDEFGHIJKLMNOP!"),
                ("too short", "Ab1Cd2E!", "Ab1Cd2E!", "Ab1Cd2E!"), ("alone", key + "!", "?" * len(key) + "!", key + "!")):
            for more in (1, 8):
                n = 60_000 // (1 + more) // len(first)      # the last line begins within _KEY_MAX
                lines = [first * n, *[second * n] * more, third * n]
                lines = [x + "?" * (len(lines[0]) - len(x)) + "??" + key for x in lines]
                with self.subTest(label, lines=len(lines)):
                    began = time.monotonic()
                    redaction.redact_text(head + "".join("log | " + x + "\n" for x in lines))
                    self.assertLess(time.monotonic() - began, 3)
        for unit in (head, head + "+" * 200, "token='" + "a" * 12 + " ", "ghp_" + "a" * 36 + "+", "a_secret=" + "a" * 30, "token: str | ", "--api-key ",
                     "--a-b-c-d-", "token_1", 'token=b"', "8Q~", "aB18Q~", "1:AA", "12345678:AA", "SG.", "-----BEGIN%20", "A%20", "%25", "\\"):
            text = unit * (400_000 // len(unit))
            began = time.monotonic()
            redaction.redact_text(text)
            # 0.1 s; 6 s where each match read on to the end of the run they share
            self.assertLess(time.monotonic() - began, 3)


class CLI(unittest.TestCase):
    def _run(self, args, input_bytes: bytes):
        return subprocess.run([sys.executable, "tools/redaction.py"] + args,
                              cwd=REPO_ROOT, input=input_bytes,
                              capture_output=True, timeout=60)

    def test_stdin_roundtrip_redacts(self):
        sample = SAMPLES["anthropic-key"]
        r = self._run(["--quiet"], b"note " + sample.encode() + b" end")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(sample.encode() in r.stdout, "value leaked")
        self.assertTrue(r.stdout.startswith(b"note "))
        self.assertTrue(r.stdout.endswith(b" end"))

    def test_fail_on_hit_gates(self):
        sample = SAMPLES["github-refresh"]
        r1 = self._run(["--fail-on-hit", "--quiet"], b"clean text")
        self.assertEqual(r1.returncode, 0)
        r2 = self._run(["--fail-on-hit", "--quiet"], sample.encode())
        self.assertEqual(r2.returncode, 1)
        self.assertFalse(sample.encode() in r2.stdout, "value leaked")

    def test_summary_reports_digests_not_values(self):
        sample = SAMPLES["github-pat-classic"]
        r = self._run([], b"x " + sample.encode() + b" y")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(sample.encode() in r.stderr, "value leaked to summary")
        self.assertIn(b"sha256=", r.stderr)

    def test_clean_run_is_silent_on_stderr(self):
        r = self._run([], b"nothing to see")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stderr, b"")


class WriterIntegration(unittest.TestCase):
    """The repo's transcript-bound writers must pass through the layer."""

    def test_task_state_is_redacted(self):
        import task_persistence as tp
        token = SAMPLES["anthropic-key"]
        with tempfile.TemporaryDirectory() as td:
            store = tp.TaskStateStore(Path(td))
            store.save({"task_id": "T-1", "attempts": 1, "spent": 0.0,
                        "started": 1.0, "repairs": 1, "last_profile": token})
            raw = (Path(td) / "T-1.json").read_text(encoding="utf-8")
            self.assertFalse(token in raw, "value leaked")
            self.assertEqual(scanner_hits(raw), [])
            self.assertIn("[REDACTED:", raw)

    def test_ledger_line_is_redacted(self):
        import live_dispatcher as ld
        token = SAMPLES["github-pat-classic"]
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            prices = {"pilot_caps": {
                "max_attempts_per_task": 4,
                "max_cost_per_task_usd": 1.0,
                "max_cost_per_pilot_usd": 20.0,
                "max_elapsed_seconds_per_task": 300,
                "same_profile_repairs_allowed_per_task": 1,
            }}
            d = ld.LiveDispatcher(prices, ledger)
            d._reject({"task_id": "T-2", "attempts": 0}, "profile-a",
                      "blocked", "reason with " + token)
            raw = ledger.read_text(encoding="utf-8")
            self.assertFalse(token in raw, "value leaked")
            self.assertEqual(scanner_hits(raw), [])
            self.assertIn("[REDACTED:", raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
