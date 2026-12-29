#!/usr/bin/env python3
"""Tests for tools/validate_skills.py: a broken skill never validates, with or without --strict; an ordinary one does."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("vs", TOOLS / "validate_skills.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)

GOOD = "---\nname: demo\ndescription: A demo.\n---\n# Demo\n"


def described(value: str) -> str:
    return GOOD.replace("A demo.", value)


def with_fields(lines: str) -> str:
    return GOOD.replace("---\n# Demo", lines + "\n---\n# Demo")


class ValidateSkills(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "repo"
        self.skill = self.root / "skills" / "demo"
        self.skill.mkdir(parents=True)

    def run_main(self, *flags) -> tuple:
        out = io.StringIO()
        with mock.patch.multiple(vs, ROOT=self.root, SKILLS_DIR=self.root / "skills"), \
                mock.patch.object(sys, "argv", ["validate_skills.py", *flags]), contextlib.redirect_stdout(out):
            return vs.main(), out.getvalue()

    def check(self, text: str) -> tuple:
        (self.skill / "SKILL.md").write_text(text, encoding="utf-8")
        plain, strict = self.run_main(), self.run_main("--strict")
        self.assertEqual(plain[0], strict[0], strict[1])
        return strict

    def test_ordinary_skills_pass(self):
        (self.skill / "references").mkdir()
        (self.skill / "references" / "a b.md").write_text("[up](../SKILL.md#demo)\n", encoding="utf-8")
        for text in (GOOD, described('"Use when: asked"  # note'), described("'it''s: fine'"), described("a # comment"),
                     described("|\n  Use when:\n    - asked"), described(">-\n  folded\n  text"),
                     described("one\n  two"), described("x:y http://a.b/c#d"),
                     described("2026-01-01 release notes"), with_fields("metadata:\n  version: 1.2.3\n  com.x/y.z: a"),
                     described(r'"a \"b\" \\d \n c"'), GOOD + "[note]: this is prose\n",
                     with_fields('license: MIT\ncompatibility: any host\nallowed-tools: Read, Grep\nmetadata:\n'
                                 '  version: "1.0"\n  changelog: |\n    - v1.0: first\n\n    - more: here'),
                     with_fields("# a comment\n\nhost-field: 5"),
                     GOOD + "[a](references/a%20b.md) [b](<references/a b.md> \"title\") [c](#demo) [d][x]\n\n"
                            "[x]: references/a%20b.md\n[^1]: a footnote\n"):
            with self.subTest(text=text):
                rc, out = self.check(text)
                self.assertEqual(rc, 0, out)

    def test_broken_frontmatter_never_validates(self):
        broken = {
            "empty string": described('""'), "blank string": described('"  "'), "null": described("null"),
            "only a comment": described("# later"), "no value": described(""), "a number": described("5"),
            "an empty block": described("|"), "a long block": described("|\n  " + "x" * 1025),
            "a long folded value": described("x" * 1000 + "\n  " + "y" * 100),
            "nested mapping in a plain value": described("use when: asked"), "trailing colon": described("use when:"),
            "unclosed quote": described('"A demo'), "text after a quote": described('"A" demo'),
            "unknown escape": described(r'"match \d+"'), "comment then more": described("hello # c\n  more"),
            "control character": described("a\x07b"), "flow list": described("[a, b]"), "anchor": described("*demo"), "list item": described("- a"),
            "mapping as description": described("\n  a: b"), "duplicate key": with_fields("description: again"),
            "no space after a colon": with_fields("license:MIT"), "tab indent": described("a\n\tb"),
            "bad name": GOOD.replace("name: demo", "name: Demo"), "another name": GOOD.replace("name: demo", "name: other"),
            "name with a newline": GOOD.replace("name: demo", 'name: "demo\\n"'),
            "empty compatibility": with_fields("compatibility:"), "empty license": with_fields("license: ''"),
            "tools as a list": with_fields("allowed-tools:\n  - Read"), "scalar metadata": with_fields("metadata: x"),
            "a date": described("2026-01-01"), "unquoted version": with_fields("metadata:\n  version: 1.0"),
            "deep metadata": with_fields("metadata:\n  a:\n    b: c"),
            "no frontmatter": "# Demo\n", "unterminated": GOOD.replace("---\n# Demo", "# Demo"),
            "no instructions": GOOD.replace("# Demo\n", "\n"),
        }
        for name, text in broken.items():
            with self.subTest(name):
                rc, out = self.check(text)
                self.assertEqual(rc, 1, out)
                self.assertIn("FAILED", out)

    def test_escapes_are_decoded_and_checked(self):
        for raw, value in ((r"\x41\u00e9\U0001F600", "A\u00e9\U0001F600"), (r"\\x4 \\U", r"\x4 \U"),
                           (r"\U0010FFFF", "\U0010FFFF"), (r"\0\a\e\N\_\L\P\/\"", "\0\a\x1b\x85\xa0\u2028\u2029/\"")):
            self.assertEqual(vs._scalar(f'"{raw}"'), value)
        for raw in (r"\UFFFFFFFF", r"\U00110000", r"\uD800", r"\U0000DFFF", r"\uD83D\uDE00", r"\x4", r"\u12G4", r"\U0001F60",
                    r"\q", r"\'", r"\\\d"):
            with self.subTest(raw=raw):
                rc, out = self.check(described(f'"A demo {raw}."'))
                self.assertEqual(rc, 1, out)
        # the length limit counts characters, not their escapes
        self.assertEqual(self.check(described('"' + r"\u0041" * 1024 + '"'))[0], 0)
        self.assertEqual(self.check(described('"' + r"\u0041" * 1025 + '"'))[0], 1)

    def test_the_flow_form_is_named_as_a_limit(self):
        for text in (with_fields("metadata: {author: example}"), with_fields("metadata:\n  {author: example}"),
                     with_fields("metadata: {\n  author: example}"), with_fields("allowed-tools: [Read]")):
            with self.subTest(text=text):
                rc, out = self.check(text)
                self.assertEqual(rc, 1, out)
                self.assertIn("block form", out)
                self.assertNotIn("malformed", out)

    def test_broken_references_never_validate(self):
        (self.root.parent / "outside.md").write_text("x", encoding="utf-8")
        for link in ("[a](no.md)", '[a](no.md "title")', "[a](<no such.md>)", "![a](no.png)", "[a][b]\n\n[b]: no.md",
                     "[a](no.md#part)", "[a](../../../outside.md)", f"[a]({self.root.parent.as_posix()}/outside.md)"):
            with self.subTest(link=link):
                rc, out = self.check(GOOD + link + "\n")
                self.assertEqual(rc, 1, out)

    def test_an_unreadable_or_missing_file_fails(self):
        (self.skill / "SKILL.md").write_bytes(b"---\nname: demo\ndescription: \xff\n---\n# x\n")
        self.assertEqual(self.run_main("--strict")[0], 1)
        (self.skill / "SKILL.md").unlink()
        self.assertEqual(self.run_main("--strict")[0], 1)

    def test_nothing_to_check_is_not_a_pass(self):
        self.skill.rmdir()
        self.assertEqual(self.run_main("--strict")[0], 1)
        (self.root / "skills").rmdir()
        self.assertEqual(self.run_main("--strict")[0], 1)

    def test_the_pinned_defect_excuses_one_exact_file_only(self):
        canonical = (TOOLS.parent / "skills" / "holdshort" / "SKILL.md").read_text(encoding="utf-8")
        text = canonical.split("---\n", 2)
        text = "---\n" + text[1] + "---\n# no links\n"
        self.skill.rename(self.skill.with_name("holdshort"))
        self.skill = self.skill.with_name("holdshort")
        digest = vs.hashlib.sha256(text.encode("utf-8")).hexdigest()
        rc, out = self.check(text)
        self.assertEqual(rc, 1, out)
        self.assertIn("quote the value", out)
        with mock.patch.dict(vs.PINNED_DEFECTS, {digest: "known"}):
            rc, out = self.check(text)
            self.assertEqual((rc, "NOTE: known defect of a pinned file: holdshort: known" in out), (0, True), out)
            self.assertEqual(self.check(text + "edited\n")[0], 1)
            (self.skill / "SKILL.md").write_text(text, encoding="utf-8")
            errors: list = []
            with mock.patch.multiple(vs, ROOT=self.root, SKILLS_DIR=self.root / "skills"):
                vs.check_skill_dir(self.skill, errors)
            self.assertEqual(errors, ["holdshort: known"])  # a caller that takes no notes is told

    def test_a_list_is_said_to_be_unsupported_not_malformed(self):
        for lines in ("allowed-tools:\n  - Read\n  - Bash", "allowed-tools:\n- Read", "metadata:\n  - a"):
            with self.subTest(lines):
                rc, out = self.check(f"---\nname: {self.skill.name}\ndescription: A skill.\n{lines}\n---\nText.\n")
                self.assertEqual(rc, 1, out)
                self.assertIn("unsupported frontmatter: YAML's list form", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
