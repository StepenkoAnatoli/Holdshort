import io
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock
if __package__:
    from .review_evidence import CHECKS,gaps,main,who
else:
    from review_evidence import CHECKS,gaps,main,who

TOOL = Path(__file__).resolve().parent / "review_evidence.py"
PIN = "a"*40
# The one line the command line writes when the report could not be written; %s is why
LOST_LINE = rb"\Areview_evidence: the report was not written \(%s[^\n]*\); the exit status is the result\r?\n\Z"


def good_rows():
    return [dict(sha=PIN,check=k,reviewer=k,passed=True,evidence="test log") for k in CHECKS]


def with_row(rows, check, **fields):
    """rows with the row for `check` changed; a field set to ... is removed."""
    out = []
    for r in rows:
        if r["check"]==check:
            r = {k:v for k,v in dict(r,**fields).items() if v is not ...}
        out.append(r)
    return out


class Record(unittest.TestCase):
    def test_missing_and_stale(self):
        pin="a"*40
        rows=[dict(sha=pin,check=k,reviewer=k,passed=True,evidence="test log") for k in CHECKS]
        self.assertEqual(gaps(pin,pin,rows),[])
        self.assertEqual(gaps(pin,"b"*40,rows),["SUPERSEDED"])
        self.assertEqual(gaps(pin,"b"*40,rows[1:]),["SUPERSEDED"])  # only SUPERSEDED, not the stale rows' gaps too
        self.assertTrue(gaps(pin,pin,rows[1:]))
        with self.assertRaises(ValueError):
            gaps(pin,pin,rows+rows)
        for k,v in [("passed",1),("sha","b"*40),("reviewer","independent"),("evidence"," ")]:
            self.assertTrue(gaps(pin,pin,[dict(rows[0],**{k:v})]+rows[1:]))

    def test_each_gap_is_named(self):
        # Exact lists, so a regression that drops one rule cannot pass through another rule's gap.
        pin="a"*40
        rows=[dict(sha=pin,check=k,reviewer=k,passed=True,evidence="test log") for k in CHECKS]
        for k in CHECKS:
            self.assertEqual(gaps(pin,pin,[r for r in rows if r["check"]!=k]),["missing "+k])
        for k,v,want in [("passed",1,"correctness failed or stale"),("sha","b"*40,"correctness failed or stale"),
                         ("reviewer","independent","independent reviewer reused"),
                         ("evidence"," ","correctness missing evidence")]+[
                         ("reviewer",v,"correctness missing reviewer") for v in (None,""," ",5)]+[
                         # a value that is not a string, even one holding a string, is missing (Codex P3 on 8330d35:
                         # isinstance(..., (str, list)) passed every test, and ["x"] read as present)
                         (k,v,"correctness missing "+k) for k in ("reviewer","evidence")
                         for v in (["x"],["x","y"],{"x":"y"},[["x"]],True,5,1.5,None)]+[
                         # only invisible characters is no name and no evidence (break test of 13a1c36)
                         (k,v,"correctness missing "+k) for k in ("reviewer","evidence")
                         for v in ("\u200b","\u3164","\u00ad\u2060","\ufeff \u200b","\u0000","\u0007\t","\ufff9",
                                   # characters the Unicode Standard describes as blank (break test of ca59bef)
                                   "\u2800","\u2800 \U0001d159","\U00013441","\U00013442","\U00016fe4",
                                   # private-use, surrogate and unassigned code points (break test of ca59bef: the
                                   # README did not list them)
                                   "\ue000","\U0010fffd","\ud800","\U0001fffe")]:
            self.assertEqual(gaps(pin,pin,[dict(rows[0],**{k:v})]+rows[1:]),[want])
        with self.assertRaises(ValueError):
            gaps(pin,pin,rows+[dict(rows[0],check="style")])
        for bad in ("A"*40,"a"*7,"a"*40+"\n","","a"*41,"g"*40,"a"*64," "+"a"*40,None):
            with self.assertRaises(ValueError):
                gaps(bad,bad,rows)
            with self.assertRaises(ValueError):  # the same commit spelled otherwise is not SUPERSEDED
                gaps(pin,bad,rows)
            with self.assertRaises(ValueError):  # a malformed PIN is refused on its own (Codex on 7237b79, P3)
                gaps(bad,pin,rows)

    def test_every_row_is_checked(self):
        # Each rule on each check's row, not only the first, so no row can be skipped.
        for k in CHECKS:
            for fields,want in [(dict(passed=False),k+" failed or stale"),
                                (dict(sha="b"*40),k+" failed or stale"),
                                (dict(evidence=" "),k+" missing evidence"),
                                (dict(evidence=...),k+" missing evidence"),
                                (dict(reviewer=None),k+" missing reviewer"),
                                (dict(reviewer=...),k+" missing reviewer")]:
                with self.subTest(check=k,fields=fields):
                    self.assertEqual(gaps(PIN,PIN,with_row(good_rows(),k,**fields)),[want])

    def test_one_row_reports_every_problem(self):
        # A stale row is still checked for missing fields, and every missing field is named.
        rows = with_row(good_rows(),"coverage",sha=...,passed=...,evidence=...,reviewer=...)
        self.assertEqual(gaps(PIN,PIN,rows),
                         ["coverage failed or stale","coverage missing evidence","coverage missing reviewer"])

    def test_gaps_keep_their_order(self):
        # Row gaps in row order, then missing checks, then reuse: a re-sort would change this.
        rows = with_row([r for r in good_rows() if r["check"]!="documentation"],"verification",passed=False)
        rows = with_row(rows,"coverage",reviewer="independent")
        self.assertEqual(gaps(PIN,PIN,rows),
                         ["verification failed or stale","missing documentation","independent reviewer reused"])

    def test_each_field_rows_and_missing_checks_keep_their_rule_and_order(self):
        # GPT's review of 4dbfe5b: five changes to gaps() passed every test. A missing sha read as PIN, a missing
        # passed read as true, rows checked in reverse, missing checks named in reverse, and duplicate or unknown
        # checks let through when LIVE differs: each case below fails one of them.
        for field in ("sha","passed"):
            with self.subTest(missing=field):
                self.assertEqual(gaps(PIN,PIN,with_row(good_rows(),"coverage",**{field:...})),
                                 ["coverage failed or stale"])
        rows = with_row(with_row(good_rows(),"correctness",passed=False),"verification",sha="b"*40)
        self.assertEqual(gaps(PIN,PIN,rows),["correctness failed or stale","verification failed or stale"])
        self.assertEqual(gaps(PIN,PIN,rows[::-1]),["verification failed or stale","correctness failed or stale"])
        rows = [r for r in good_rows() if r["check"] not in ("coverage","verification")]
        self.assertEqual(gaps(PIN,PIN,rows),["missing coverage","missing verification"])
        self.assertEqual(gaps(PIN,PIN,rows[::-1]),["missing coverage","missing verification"])  # in CHECKS order
        # in CHECKS order, not sorted: sorted(CHECKS) passed every test (GPT on 8330d35)
        rows = [r for r in good_rows() if r["check"] not in ("verification","independent")]
        self.assertEqual(gaps(PIN,PIN,rows),["missing verification","missing independent"])
        # a check given twice is refused even when the two rows differ: refusing only a repeated row passed every
        # test (Codex P3 on e300c0f)
        for label,rows in [("duplicate",good_rows()+good_rows()[:1]),
                           ("duplicate, other fields",good_rows()+[dict(good_rows()[0],evidence="a different log")]),
                           ("unknown",good_rows()+[dict(good_rows()[0],check="style")])]:
            for live in (PIN,"b"*40):
                with self.subTest(rows=label,superseded=live!=PIN):
                    with self.assertRaisesRegex(ValueError,"Duplicate or unknown check"):
                        gaps(PIN,live,rows)

    def test_a_row_is_pinned_only_by_pin_itself(self):
        # An abbreviated SHA that PIN starts with, one that differs from PIN only in its last character, or PIN in
        # uppercase, is stale:
        # a rule that took a prefix of PIN, or its first 39 characters, as pinned passed every test (break test of
        # 54cc902, still so on 4af12f1).
        pin = "0123456789abcdef0123456789abcdef01234567"
        rows = [dict(r,sha=pin) for r in good_rows()]
        for sha in (pin[:7],pin[:12],pin[:39],pin[:39]+"8",pin.upper()):
            with self.subTest(sha=sha):
                self.assertEqual(gaps(pin,pin,with_row(rows,"coverage",sha=sha)),["coverage failed or stale"])

    def test_a_reviewer_reused_on_a_failed_or_stale_row_is_still_reused(self):
        # GPT on 03787e5: comparing the independent reviewer only with rows that passed passed every test. Reuse is
        # found whatever either row's result, and named after the row's own gaps.
        for fields in (dict(passed=False),dict(sha="b"*40)):
            with self.subTest(other=fields):
                rows = with_row(good_rows(),"coverage",reviewer="independent",**fields)
                self.assertEqual(gaps(PIN,PIN,rows),["coverage failed or stale","independent reviewer reused"])
            with self.subTest(independent=fields):
                rows = with_row(with_row(good_rows(),"coverage",reviewer="independent"),"independent",**fields)
                self.assertEqual(gaps(PIN,PIN,rows),["independent failed or stale","independent reviewer reused"])

    def test_reuse_is_found_on_any_other_check(self):
        for k in CHECKS[:-1]:
            with self.subTest(check=k):
                self.assertEqual(gaps(PIN,PIN,with_row(good_rows(),k,reviewer="independent")),
                                 ["independent reviewer reused"])
        # alongside another gap too
        rows = with_row(with_row(good_rows(),"documentation",reviewer="independent"),"coverage",passed=False)
        self.assertEqual(gaps(PIN,PIN,rows),["coverage failed or stale","independent reviewer reused"])

    def test_reviewer_spelled_otherwise_is_the_same_reviewer(self):
        # Case, spacing and Unicode compatibility or composed forms do not make a second reviewer; another name does.
        rows=[dict(r,reviewer="rev "+r["check"]) for r in good_rows()]
        def pair(other,same):
            return [dict(r,reviewer=other) if r["check"]=="coverage" else dict(r,reviewer=same)
                    if r["check"]=="independent" else r for r in rows]
        for other,same in [("rev correctness","REV Correctness"),("rev correctness"," rev correctness\t"),
                           ("rev correctness","rev  correctness"),("rev correctness","\uff52\uff45\uff56 correctness"),
                           # only what shows counts (break test of 99bf8e1): a space inside the name, marks a space kept
                           # apart (canonical order once it is gone), a control character, and a format character that
                           # is not default-ignorable (interlinear annotation anchor)
                           ("Claude Code","ClaudeCode"),("GPT 5","GPT5"),("a\u0323\u0301","a\u0301 \u0323"),
                           ("alice","al\u0000ice\u001f"),("alice","\ufff9alice\ufffb"),
                           # what shows is dropped again after D146: U+00A8 decomposes to a space and a mark, and NFKD
                           # then puts the marks that space kept apart back in canonical order
                           ("a\u00a8","a\u0308"),("a\u0301\u00a8\u0323","a\u0323\u0301\u0308"),
                           ("Zo\u00eb","zoe\u0308"),("Stra\u00dfe","STRASSE"),
                           # D146's steps: a letter with no case of its own until NFKD (bold A), a casefold whose output
                           # needs normalizing again (Greek iota, F2 of d77090e), and a title case that composes otherwise
                           # unless decomposed (NFD) before the casefold (break test of 13a1c36)
                           ("\U0001d400lice","alice"),("\u0390","\u0399\u0308\u0301"),("\u1fb7","\u0391\u0342\u0345"),
                           # the Unicode Standard's own example for D146's second cycle: square MHz is "MHz" only after
                           # NFKD, and must be case folded again
                           ("\u3392","MHZ"),
                           # and folded, not lowered: lunate sigma is final sigma after NFKD, which lower() keeps and
                           # casefold makes sigma (break test of 99bf8e1)
                           ("\u03f2","\u03a3"),
                           # invisible characters (Unicode's default-ignorable code points): a zero-width space, a
                           # byte order mark, a soft hyphen, a word joiner, a variation selector, a Hangul filler
                           ("alice","alice\u200b"),("alice","\ufeffal\u00adice"),("alice","a\u2060lice\ufe0f"),
                           ("alice","al\u3164ice"),
                           # characters the Unicode Standard describes as blank: a braille cell with no dots, a null
                           # notehead, the Egyptian full and half blank, the Khitan filler (break test of ca59bef)
                           ("alice","alice\u2800"),("alice","al\U0001d159ice"),("alice","\U00013441alice"),
                           ("alice","ali\U00013442ce"),("alice","a\U00016fe4lice"),
                           # joiners, variation selectors and tags are default-ignorable, so two emoji sequences that
                           # differ only in them are one name: a family with and without joiners, two subdivision flags
                           ("\U0001f468\u200d\U0001f469\u200d\U0001f467","\U0001f468\U0001f469\U0001f467"),
                           ("\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
                            "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"),
                           # dropped, so a combining mark after one is on the letter before it (break test of 13a1c36)
                           ("Zo\u00eb","Zoe\u200b\u0308"),
                           # a combining grapheme joiner blocks canonical reordering: two orders of the same marks
                           ("a\u0323\u0301","a\u0301\u034f\u0323"),
                           # and with U+0345 behind one, which casefold makes a starter: only ordering U+03B9 as U+0345
                           # after the drop puts it back behind the other marks (break test of ca59bef)
                           ("\u1fb7","\u03b1\u0345\u034f\u0342"),("\u1fb7","\u03b1\u0345\u200b\u0342"),
                           # D145's reason for NFD before the first casefold: U+0345 out of canonical order casefolds to
                           # a starter that no later normalization moves back
                           ("\u1fb7","\u03b1\u0345\u0342"),
                           # a compatibility form's space is dropped as a written one is: U+00A8 is a space and a
                           # diaeresis (Codex on 8684351); and a capital iota is one too (Codex on 01eb47c)
                           ("\u03b1\u0345\u00a8","\u03b1\u0345 \u0308"),("\u03b1\u0345\u00a8","\u03b1\u0345\u0308"),
                           ("\u03b1\u0345\u00a8","\u0391\u0399\u00a8"),("\u03b1\u0308\u03b9","\u03b1\u03b9\u0308")]:
            with self.subTest(other=other,same=same):
                self.assertEqual(gaps(PIN,PIN,pair(other,same)),["independent reviewer reused"])
        # punctuation shows, so it makes another name (mutant of ca59bef: punctuation dropped); and iota moves only
        # across marks of a nonzero combining class, so with an enclosing circle (class 0) before or after it the two
        # orders are two names, as the README now says (break test of a6a16fb: it said "the marks around it")
        for other,same in [("Zo\u00eb","Zo\u00e9"),("rev correctness","rev correctness 2"),
                           ("rev correctness","rev-correctness"),("\u03b1\u20dd\u03b9","\u03b1\u03b9\u20dd")]:
            with self.subTest(other=other,same=same):
                self.assertEqual(gaps(PIN,PIN,pair(other,same)),[])
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("nonzero combining class",readme)
        self.assertIn("`\\u03b1\\u20dd\\u03b9` and `\\u03b1\\u03b9\\u20dd` are two names",readme)

    def test_a_spelling_and_its_normal_forms_are_one_reviewer(self):
        # Every string of up to three of these characters against its NFC, NFD, NFKC and NFKD, its casefold, upper and
        # lower case and its D146 form, and with a space, a zero-width space or a combining grapheme joiner put in at
        # each position. "\u03b1\u0345\u00a8" and its NFKD were two reviewers (Codex on 8684351), and so were it and
        # its upper case (Codex on 01eb47c).
        import itertools
        import unicodedata
        chars = ["a","\u03b1","\u0391","\u03b9","\u0399","\u0345","\u0308","\u0342","\u0301","\u0323","\u00a8",
                 "\u1fb7","\u1fbe","\u0390"," ","\u200b","\u034f","\u00b4","\u1fc1","\u037a","\u1fbd","\u1fb3"]
        n = unicodedata.normalize
        def spellings(x):
            yield from (n(form,x) for form in ("NFC","NFD","NFKC","NFKD"))
            yield from (x.casefold(),x.upper(),x.lower(),n("NFKD",n("NFKD",n("NFD",x).casefold()).casefold()))
            for i in range(len(x)+1):
                for c in (" ","\u200b","\u034f"):
                    yield x[:i]+c+x[i:]
        split = []
        for k in (1,2,3):
            for t in itertools.product(chars,repeat=k):
                x = "".join(t)
                split += [(x,y) for y in spellings(x) if who({"reviewer":y})!=who({"reviewer":x})]
        self.assertEqual(split[:5],[])

    def test_every_default_ignorable_code_point_range_is_dropped(self):
        # Default_Ignorable_Code_Point from Unicode 17.0's DerivedCoreProperties.txt (the same in 15.1 and 16.0), adjacent
        # ranges merged. Every code point of each range, unassigned ones within it included, written into a reused
        # reviewer's name, is still the same reviewer. U+2065 is unassigned (Cn), so no category rule finds it (Codex on
        # 80a8792); a table of its ends alone could leave out the inside of a range (break test of 13a1c36).
        ranges = [(0x00AD,0x00AD),(0x034F,0x034F),(0x061C,0x061C),(0x115F,0x1160),(0x17B4,0x17B5),(0x180B,0x180F),
                  (0x200B,0x200F),(0x202A,0x202E),(0x2060,0x206F),(0x3164,0x3164),(0xFE00,0xFE0F),(0xFEFF,0xFEFF),
                  (0xFFA0,0xFFA0),(0xFFF0,0xFFF8),(0x1BCA0,0x1BCA3),(0x1D173,0x1D17A),(0xE0000,0xE0FFF)]
        rows = good_rows()
        for c in sorted({c for a,b in ranges for c in range(a,b+1)}):
            with self.subTest(code_point="U+%04X" % c):
                same = with_row(with_row(rows,"coverage",reviewer="alice"),"independent",reviewer="al"+chr(c)+"ice"+chr(c))
                self.assertEqual(gaps(PIN,PIN,same),["independent reviewer reused"])

    def test_the_readme_names_the_unicode_that_compares_reviewers(self):
        # Case and compatibility forms come from the running Python's Unicode database: U+A7F2 (modifier letter capital
        # C, Unicode 14.0) is C on Python 3.11 and later and is not matched on 3.10 (break test of 13a1c36).
        import unicodedata
        self.assertIn("unicodedata.unidata_version",TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))
        newer = tuple(map(int,unicodedata.unidata_version.split(".")))>=(14,0,0)
        rows = with_row(with_row(good_rows(),"coverage",reviewer="Codex"),"independent",reviewer="\ua7f2odex")
        self.assertEqual(gaps(PIN,PIN,rows),["independent reviewer reused"] if newer else [])
        # What shows comes from it too: U+1E290 (a Toto letter, Unicode 14.0) is unassigned on Python 3.10, so a
        # reviewer of only that letter is missing there and a name on 3.11 and later (break test of ca59bef).
        self.assertIn("U+1E290",TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))
        rows = with_row(good_rows(),"coverage",reviewer="\U0001e290")
        self.assertEqual(gaps(PIN,PIN,rows),[] if newer else ["coverage missing reviewer"])

    def test_input_that_is_not_an_array_of_check_objects_is_refused(self):
        for rows in ({},"",None,5,{"check":"coverage"},["correctness"],[None],[{}],[{"reviewer":"x"}]):
            with self.subTest(rows=rows):
                with self.assertRaises(ValueError):
                    gaps(PIN,PIN,rows)
                with self.assertRaises(ValueError):  # refused, not SUPERSEDED, when LIVE differs
                    gaps(PIN,"b"*40,rows)


class Stdin(io.StringIO):
    def __init__(self, text, tty=False):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


class ClosedPipe(io.StringIO):
    def write(self, s):
        raise BrokenPipeError(32, "Broken pipe")


class DeadPipe(ClosedPipe):
    """A pipe whose reader is gone, with what could not be written still held: flushing it fails too."""
    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


def full_pipe():
    """A pipe whose write end is non-blocking (O_NONBLOCK) and full: (read end, write end, bytes it holds)."""
    read, write = os.pipe()
    return read, write, fill(write)


def fill(write):
    """Make the pipe `write` non-blocking and fill it: how many bytes were written."""
    os.set_blocking(write,False)
    held = 0
    for size in (65536,1):
        try:
            while True:
                held += os.write(write,b"x"*size)
        except BlockingIOError:
            pass
    return held


def drain_after(tool, read, data):
    """Give the process `tool` `data` on stdin and let it end on its own, with nothing reading the pipe `read`: the tool
    never waits for room (GPT on ee3ce15: the pipe was drained after a second whether or not the tool had ended). Then
    read the pipe to its end: (what was read, its stderr if piped). A tool still running after a minute is killed and
    fails the test."""
    tool.stdin.write(data)
    tool.stdin.close()
    try:
        tool.wait(timeout=60)
    except subprocess.TimeoutExpired:
        tool.kill()
        tool.wait(timeout=60)
        os.close(read)
        raise AssertionError("the tool waited for room on the pipe instead of ending")
    chunks = []
    with open(read,"rb",buffering=0) as pipe:
        while True:
            chunk = pipe.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
    err = b"" if tool.stderr is None else tool.stderr.read()
    if tool.stderr is not None:
        tool.stderr.close()
    return b"".join(chunks), err


class Cli(unittest.TestCase):
    def run_main(self, argv, rows, stdout=None):
        stdout = io.StringIO() if stdout is None else stdout
        return main(argv,Stdin(json.dumps(rows)),stdout), stdout

    def test_exit_status_and_report(self):
        code, out = self.run_main([PIN,PIN],good_rows())
        self.assertEqual((code,json.loads(out.getvalue())),(0,{"gaps":[]}))
        code, out = self.run_main([PIN,PIN],good_rows()[1:])
        self.assertEqual((code,json.loads(out.getvalue())),(2,{"gaps":["missing correctness"]}))
        code, out = self.run_main([PIN,"b"*40],good_rows())
        self.assertEqual((code,json.loads(out.getvalue())),(2,{"gaps":["SUPERSEDED"]}))

    def test_a_live_sha_that_sorts_before_pin_is_superseded(self):
        # Every mismatched head had PIN "a"*40 and LIVE "b"*40, so `live>pin` for `live!=pin` passed every test and
        # read rows pinned to "b"*40 with LIVE "a"*40 as clean (Codex P3 on d187b1c). SUPERSEDED is the only gap in
        # both orders, here and through the command line.
        for pin,live in [("b"*40,"a"*40),("a"*40,"b"*40)]:
            rows = [dict(r,sha=pin) for r in good_rows()]
            with self.subTest(pin=pin[0],live=live[0]):
                self.assertEqual(gaps(pin,live,rows),["SUPERSEDED"])
                code, out = self.run_main([pin,live],rows)
                self.assertEqual((code,json.loads(out.getvalue())),(2,{"gaps":["SUPERSEDED"]}))
                done = subprocess.run([sys.executable,str(TOOL),pin,live],input=json.dumps(rows).encode(),
                                      capture_output=True)
                self.assertEqual((done.returncode,json.loads(done.stdout)),(2,{"gaps":["SUPERSEDED"]}))

    def test_a_full_sha_with_digits_is_read(self):
        # Codex P3 on ee3ce15: every SHA that passed was letters only, so a pattern of [a-f]{40} passed every test.
        pin = "0123456789abcdef0123456789abcdef01234567"
        rows = [dict(r,sha=pin) for r in good_rows()]
        self.assertEqual(gaps(pin,pin,rows),[])
        self.assertEqual(gaps(pin,"9"*40,rows),["SUPERSEDED"])
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for live,want,line in [(pin,0,b'{"gaps": []}'),("9"*40,2,b'{"gaps": ["SUPERSEDED"]}')]:
            with self.subTest(live=live):
                done = subprocess.run([sys.executable,str(TOOL),pin,live],input=json.dumps(rows).encode(),
                                      capture_output=True,env=base)
                self.assertEqual((done.returncode,done.stdout.strip(),done.stderr),(want,line,b""))

    def test_the_report_is_the_same_bytes_where_stdout_ends_a_line_in_crlf(self):
        # Windows' stdout does; here the interpreter's own is made to before the tool starts. A launcher's own stream
        # keeps its line ends.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for own,end in (("",b"\n"),("sys.stdout=open(1,'w',newline='\\r\\n',closefd=False);",b"\r\n")):
            for env in (base,dict(base,PYTHONUNBUFFERED="1")):
                with self.subTest(own=own,unbuffered="PYTHONUNBUFFERED" in env):
                    call = ("import runpy,sys;sys.stdout.reconfigure(newline='\\r\\n');"+own+
                            "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
                    done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=json.dumps(good_rows()).encode(),
                                          capture_output=True,env=env)
                    self.assertEqual((done.returncode,done.stdout,done.stderr),(0,b'{"gaps": []}'+end,b""))

    def test_wrong_argument_count_is_refused(self):
        for argv in ([],[PIN],[PIN,PIN,"checks.json"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as stop:
                self.run_main(argv,good_rows())
            self.assertIn("usage:",str(stop.exception.code))  # a message, so exit status 1

    def test_terminal_on_stdin_is_refused_not_awaited(self):
        with self.assertRaises(SystemExit) as stop:
            main([PIN,PIN],Stdin("",tty=True),io.StringIO())
        self.assertIn("pipe the rows on stdin",str(stop.exception.code))

    def test_a_closed_output_keeps_the_exit_status(self):
        # A reader that went away (the write raises OSError) and a stream already closed (it raises ValueError).
        def closed():
            out = io.StringIO()
            out.close()
            return out
        for output in (ClosedPipe,closed):
            for rows,live,want in [(good_rows(),PIN,0),(good_rows()[1:],PIN,2),(good_rows(),"b"*40,2)]:
                with self.subTest(output=output.__name__,want=want,live=live):
                    self.assertEqual(self.run_main([PIN,live],rows,output())[0],want)

    def test_a_failed_stdout_is_taken_out_of_sys_stdout_if_it_cannot_be_flushed(self):
        # The interpreter's final flush of sys.stdout would fail again on what could not be written and turn the
        # exit into 120; it skips None. Taken out, the stream is closed. A failed stream that can still be flushed
        # holds nothing for that flush to fail on and stays, as does a stream that is not sys.stdout, or one that
        # took the report (GPT on 8330d35: each stream taken out was kept open in a list for as long as the caller ran).
        for output,taken in [(DeadPipe(),True),(ClosedPipe(),False),(io.StringIO(),False)]:
            with self.subTest(output=type(output).__name__), mock.patch.object(sys,"stdout",output):
                self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),output),0)
                self.assertIs(sys.stdout,None if taken else output)
                self.assertEqual(output.closed,taken)
        with mock.patch.object(sys,"stdout",io.StringIO()) as kept:
            self.assertEqual(self.run_main([PIN,PIN],good_rows(),DeadPipe())[0],0)
            self.assertIs(sys.stdout,kept)
        # sys.stderr goes with it when the two are one stream, which the final flush would also fail on (Codex on
        # 8684351); a sys.stderr of its own is left alone
        for shared in (True,False):
            output, other = DeadPipe(), io.StringIO()
            with self.subTest(shared=shared), mock.patch.object(sys,"stdout",output), \
                    mock.patch.object(sys,"stderr",output if shared else other):
                self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),output),0)
                self.assertEqual((sys.stdout,sys.stderr),(None,None if shared else other))

    def test_a_refusal_keeps_exit_status_1_with_stdout_detached(self):
        # A refusal writes nothing to stdout, but the interpreter's final flush of a detached sys.stdout still failed and
        # turned exit 1 into 120 (Codex on d6db205): wrong argument count, not JSON, not an array, NaN.
        call = ("import runpy,sys;_kept=sys.stdout.detach();sys.argv=sys.argv[1:];"
                "runpy.run_path(sys.argv[0],run_name='__main__')")
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for argv,data in [([PIN],b"[]"),([PIN,PIN],b"not json"),([PIN,PIN],b"{}"),([PIN,PIN],b"[NaN]")]:
                with self.subTest(stdout=buffering,argv=len(argv),data=data):
                    done = subprocess.run([sys.executable,"-c",call,str(TOOL),*argv],input=data,capture_output=True,env=env)
                    self.assertEqual((done.returncode,done.stdout),(1,b""))
                    self.assertTrue(done.stderr.strip())
                    self.assertNotIn(b"detached",done.stderr)

    @unittest.skipIf(os.name=="nt","RLIMIT_NOFILE and a pipe whose reader is gone are POSIX")
    def test_main_in_another_program_keeps_the_exit_status_with_no_descriptor_left(self):
        # The tool imported and main() called by another program, with no descriptor left (RLIMIT_NOFILE 3) and a
        # pipe whose reader is gone: that program's exit status is main()'s, not 120, and nothing goes to stderr. Also
        # with None as stdout, which print() reads as sys.stdout: main() did not take it out, and the exit was 120
        # (break test of 4bfc168).
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want,given in [(good_rows(),0,"sys.stdout"),(good_rows()[1:],2,"sys.stdout"),
                                    (good_rows(),0,"None"),(good_rows()[1:],2,"None")]:
                call = ("import resource,sys;sys.path.insert(0,sys.argv[1]);import review_evidence;"
                        "resource.setrlimit(resource.RLIMIT_NOFILE,(3,3));"
                        "sys.exit(review_evidence.main(sys.argv[2:],sys.stdin,"+given+"))")
                with self.subTest(stdout=buffering,want=want,given=given):
                    read, write = os.pipe()
                    os.close(read)
                    try:
                        done = subprocess.run([sys.executable,"-c",call,str(TOOL.parent),PIN,PIN],
                                              input=json.dumps(rows).encode(),stdout=write,stderr=subprocess.PIPE,env=env)
                    finally:
                        os.close(write)
                    self.assertEqual((done.returncode,done.stderr),(want,b""))

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_main_in_another_program_takes_out_a_stderr_over_the_same_buffer(self):
        # Another program that calls main() with sys.stdout (or None), its sys.stderr another object over sys.stdout's
        # buffer (sys.stdout.buffer set as sys.stderr, or a text stream over it), stdout on a pipe whose reader is gone:
        # the report stayed in the one buffer, main() took out only sys.stdout, and the final flush of sys.stderr
        # failed on the report and turned the exit into 120, where the README has main() take out sys.stderr with
        # sys.stdout when the two are one stream, also two objects over one buffer (break test of 9c3779d). The
        # reverse too: sys.stdout over sys.stderr's buffer, with stderr on that pipe. And a codecs writer over it,
        # which keeps the buffer as .stream and has no .buffer, so it stayed and exited 120 (break test of 5ecca54).
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for alias,fd in [("sys.stderr=sys.stdout.buffer","stdout"),
                             ("_kept=sys.stderr=io.TextIOWrapper(sys.stdout.buffer)","stdout"),
                             ("_kept=sys.stdout=io.TextIOWrapper(sys.stderr.buffer)","stderr"),
                             ("_kept=sys.stderr=codecs.getwriter('utf-8')(sys.stdout.buffer)","stdout"),
                             ("_kept=sys.stdout=codecs.getwriter('utf-8')(sys.stderr.buffer)","stderr")]:
                for given in ("sys.stdout","None"):
                    for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                        with self.subTest(stdout=buffering,alias=alias,given=given,want=want):
                            read, write = os.pipe()
                            os.close(read)
                            streams = dict(stdout=write,stderr=subprocess.DEVNULL) if fd=="stdout" else dict(
                                stdout=subprocess.DEVNULL,stderr=write)
                            call = ("import codecs,io,sys;sys.path.insert(0,sys.argv[1]);import review_evidence;"
                                    +alias+";sys.exit(review_evidence.main(sys.argv[2:],sys.stdin,"+given+"))")
                            try:
                                done = subprocess.run([sys.executable,"-c",call,str(TOOL.parent),PIN,PIN],
                                                      input=json.dumps(rows).encode(),env=env,**streams)
                            finally:
                                os.close(write)
                            self.assertEqual(done.returncode,want)
        # In this process: a sys.stderr over the failed buffer goes with sys.stdout, a codecs writer over it too, and
        # a writer two layers over it; one over the same buffer that can still be flushed (stdout took only bytes, so
        # nothing was written, and that sys.stdout stays too), one over a buffer of its own, and one whose .buffer
        # cannot be read, stay.
        class Gone(io.RawIOBase):
            broken = True
            def writable(self):
                return True
            def write(self, data):
                if self.broken:
                    raise BrokenPipeError(32,"Broken pipe")
                return len(data)
        gone, apart = Gone(), Gone()
        shared = io.BufferedWriter(gone)
        out, err, own = io.TextIOWrapper(shared), io.TextIOWrapper(shared), io.TextIOWrapper(io.BufferedWriter(apart))
        own.write("the caller's own, not flushed")
        import codecs
        writer = codecs.getwriter("utf-8")(shared)
        class Through:  # a writer two layers over the shared buffer: its .stream is a text stream over it
            def __init__(self, inner):
                self.stream = inner
            def write(self, text):
                return self.stream.write(text)
            def flush(self):
                self.stream.flush()
        class Unreadable(io.TextIOBase):  # its .buffer raises: the walk stops there, and the result stays 0
            @property
            def buffer(self):
                raise io.UnsupportedOperation("no buffer")
        through, unreadable = Through(err), Unreadable()
        try:
            for label,stdout,stderr,want in [("shared",out,err,None),("codecs writer",out,writer,None),
                                             ("two layers",out,through,None),("unreadable",out,unreadable,unreadable),
                                             ("its own",out,own,own)]:
                with self.subTest(stderr=label), \
                        mock.patch.object(sys,"stdout",stdout), mock.patch.object(sys,"stderr",stderr):
                    self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),None),0)
                    self.assertEqual((sys.stdout,sys.stderr),(None,want))
            binary = io.BytesIO()
            text = io.TextIOWrapper(binary)
            with mock.patch.object(sys,"stdout",binary), mock.patch.object(sys,"stderr",text):
                self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),binary),0)
                self.assertEqual((sys.stdout,sys.stderr),(binary,text))
        finally:
            gone.broken = apart.broken = False
            for stream in (out,err,own):
                stream.close()
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("(and `sys.stderr` with it when the two are one stream, also two objects over one buffer)",readme)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_main_in_another_program_keeps_the_exit_status_with_a_sys_stdout_of_its_own(self):
        # Another program that set sys.stdout to a stream of its own over descriptor 1 (a text stream over
        # sys.stdout.buffer, or os.fdopen(1, "w")) and kept no other reference to it, stdout and stderr on one pipe
        # whose reader is gone (2>&1): main() set sys.stdout to None, which finalized the stream at once; its close()
        # failed on the report, Python 3.13 and later log that to sys.stderr (3.10 to 3.12 in development mode, -X
        # dev), and the final flush of sys.stderr then failed on the message: exit 120 (break test of 7e5f599).
        # Buffered only: an unbuffered sys.stderr keeps nothing for the final flush to fail on.
        base = {k:v for k,v in os.environ.items() if k not in ("PYTHONUNBUFFERED","PYTHONDEVMODE")}
        for opts in ([],["-X","dev"]):
            for alias in ("sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding='utf-8')",
                          "sys.stdout=os.fdopen(1,'w')"):
                for given in ("sys.stdout","None"):
                    for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                        with self.subTest(opts=opts,alias=alias,given=given,want=want):
                            read, write = os.pipe()
                            os.close(read)
                            call = ("import io,os,sys;sys.path.insert(0,sys.argv[1]);import review_evidence;"+alias+
                                    ";sys.exit(review_evidence.main(sys.argv[2:],sys.stdin,"+given+"))")
                            try:
                                done = subprocess.run([sys.executable,*opts,"-c",call,str(TOOL.parent),PIN,PIN],
                                                      input=json.dumps(rows).encode(),stdout=write,stderr=write,
                                                      env=base)
                            finally:
                                os.close(write)
                            self.assertEqual(done.returncode,want)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_main_in_another_program_keeps_no_stream_open_behind_it(self):
        # GPT on 8330d35: main() kept each stream it took out open in a list, its descriptor too, for as long as the
        # caller ran (os.fstat() still saw the descriptor after main() returned). A failed sys.stdout that cannot be
        # flushed (buffered, the report still held) is closed with its descriptor, which it owns; one that can be
        # flushed (unbuffered, nothing held) stays the caller's sys.stdout. main() keeps a reference to neither.
        import gc
        import weakref
        saved = sys.stdout
        for label,make,taken in [("buffered",lambda fd: os.fdopen(fd,"w"),True),
                                 ("unbuffered",lambda fd: io.TextIOWrapper(io.FileIO(fd,"w"),write_through=True),
                                  False)]:
            with self.subTest(stdout=label):
                read, write = os.pipe()
                os.close(read)
                stream = make(write)
                ref = weakref.ref(stream)
                sys.stdout = stream
                try:
                    self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows()[1:])),None),2)
                    self.assertIs(sys.stdout,None if taken else stream)
                finally:
                    sys.stdout = saved
                self.assertEqual(stream.closed,taken)
                if taken:
                    with self.assertRaises(OSError):
                        os.fstat(write)
                else:
                    stream.close()  # the caller's own, to close
                del stream
                gc.collect()
                self.assertIsNone(ref())
                with self.assertRaises(OSError):
                    os.fstat(write)

    def test_a_stdout_that_takes_only_bytes_keeps_the_exit_status(self):
        # print() of the report to a binary stream raised TypeError, which nothing caught: io.BytesIO given to main(),
        # or sys.stdout.buffer set as sys.stdout by a launcher, exited 1 with a traceback and nothing on stdout, which
        # the README reads as refused input, for clean and gapped rows alike (break test of b4806a8).
        for rows,live,want in [(good_rows(),PIN,0),(good_rows()[1:],PIN,2),(good_rows(),"b"*40,2)]:
            with self.subTest(want=want,live=live):
                self.assertEqual(self.run_main([PIN,live],rows,io.BytesIO())[0],want)
        with mock.patch.object(sys,"stdout",io.BytesIO()) as binary:  # nothing was written: it stays
            self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),binary),0)
            self.assertIs(sys.stdout,binary)
        call = ("import runpy,sys;sys.stdout=sys.stdout.buffer;sys.argv=sys.argv[1:];"
                "runpy.run_path(sys.argv[0],run_name='__main__')")
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                with self.subTest(stdout=buffering,want=want):
                    done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=json.dumps(rows).encode(),
                                          capture_output=True,env=env)
                    self.assertEqual(done.returncode,want)
                    self.assertRegex(done.stderr,LOST_LINE % b"TypeError: ")
        self.assertIn("a stdout that takes only bytes",TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))

    @unittest.skipIf(not os.path.exists("/dev/full"),"/dev/full is Linux")
    def test_a_report_that_cannot_be_written_is_said_on_stderr_unless_the_reader_went_away(self):
        # A full disk lost the report with exit 0 or 2 and nothing on stderr, as a reader that went away does (GPT on
        # 4dbfe5b, F2). The exit status is still the result; one line on stderr says why, and a broken pipe stays
        # silent. With stderr on the full disk too, the exit holds.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                data = json.dumps(rows).encode()
                with self.subTest(stdout=buffering,want=want,to="/dev/full"):
                    with open("/dev/full","wb") as full:
                        done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,stdout=full,
                                              stderr=subprocess.PIPE,env=env)
                    self.assertEqual(done.returncode,want)
                    self.assertRegex(done.stderr,LOST_LINE % rb"OSError: \[Errno 28\]")
                with self.subTest(stdout=buffering,want=want,to="/dev/full 2>&1"):
                    with open("/dev/full","wb") as full:
                        done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,stdout=full,stderr=full,
                                              env=env)
                    self.assertEqual(done.returncode,want)
                with self.subTest(stdout=buffering,want=want,to="a pipe whose reader is gone"):
                    read, write = os.pipe()
                    os.close(read)
                    try:
                        done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,stdout=write,
                                              stderr=subprocess.PIPE,env=env)
                    finally:
                        os.close(write)
                    self.assertEqual((done.returncode,done.stderr),(want,b""))
        # In another program's process main() writes nothing to stderr and sets LOST, reset by every call.
        class Full(io.StringIO):
            def write(self, s):
                raise OSError(28,"No space left on device")
        lost = lambda: main.__globals__["LOST"]
        with mock.patch.object(sys,"stderr",io.StringIO()) as err:
            self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),Full()),0)
            self.assertRegex(lost(),r"\AOSError: \[Errno 28\]")
            self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows()[1:])),ClosedPipe()),2)
            self.assertIsNone(lost())
            main([PIN,PIN],Stdin(json.dumps(good_rows())),Full())
            self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows())),io.StringIO()),0)
            self.assertIsNone(lost())
            self.assertEqual(err.getvalue(),"")
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("one line on stderr says so and why",readme)
        self.assertIn("a broken pipe, as at the end of `| head`), which is silent",readme)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_a_launchers_own_stdout_on_a_broken_pipe_says_nothing_at_exit(self):
        # A launcher's sys.stdout = os.fdopen(1, "w"), or a text stream of its own over the buffer, taken out after a
        # broken pipe: at the interpreter's teardown its close() failed again, and Python 3.13 and later printed
        # "Exception ignored ... BrokenPipeError" on stderr, where the README promises a broken pipe is silent (Codex
        # P3 on 8330d35). On /dev/full, the one line that says why stays the only one. Run under -X dev, where 3.10 to
        # 3.12 print it too, and where a stream left open at teardown would print a ResourceWarning (GPT on 8330d35).
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for alias in ("sys.stdout=os.fdopen(1,'w')","sys.stdout=io.TextIOWrapper(sys.stdout.buffer)"):
            call = "import io,os,runpy,sys;"+alias+";sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
            for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
                for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                    data = json.dumps(rows).encode()
                    with self.subTest(alias=alias,stdout=buffering,want=want,to="a pipe whose reader is gone"):
                        read, write = os.pipe()
                        os.close(read)
                        try:
                            done = subprocess.run([sys.executable,"-X","dev","-c",call,str(TOOL),PIN,PIN],input=data,stdout=write,
                                                  stderr=subprocess.PIPE,env=env)
                        finally:
                            os.close(write)
                        self.assertEqual((done.returncode,done.stderr),(want,b""))
                    if os.path.exists("/dev/full"):
                        with self.subTest(alias=alias,stdout=buffering,want=want,to="/dev/full"):
                            with open("/dev/full","wb") as full:
                                done = subprocess.run([sys.executable,"-X","dev","-c",call,str(TOOL),PIN,PIN],input=data,
                                                      stdout=full,stderr=subprocess.PIPE,env=env)
                            self.assertEqual(done.returncode,want)
                            self.assertRegex(done.stderr,LOST_LINE % rb"OSError: \[Errno 28\]")
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("The broken pipe stays silent also when a launcher or a caller set its own `sys.stdout`",readme)
        self.assertIn("a failed stream that still cannot be flushed is taken out and closed",readme)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_a_launchers_own_unbuffered_stdout_warns_the_same_with_or_without_a_broken_pipe(self):
        # GPT on 03787e5: with sys.stdout = io.TextIOWrapper(io.FileIO(1, "w"), write_through=True) under -X dev, a
        # broken pipe printed a ResourceWarning. Python prints it about the launcher's own io.FileIO, left unclosed at
        # exit, whether or not the pipe broke (and without the tool): the broken pipe adds nothing to stderr. The
        # tool does not close that stream, which can still be flushed: that would close descriptor 1 behind the
        # launcher (Codex on 9e925e7).
        call = ("import io,runpy,sys;sys.stdout=io.TextIOWrapper(io.FileIO(1,'w'),write_through=True);"
                "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        base = {k:v for k,v in os.environ.items() if k not in ("PYTHONUNBUFFERED","PYTHONDEVMODE")}
        for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
            with self.subTest(want=want):
                data = json.dumps(rows).encode()
                healthy = subprocess.run([sys.executable,"-X","dev","-c",call,str(TOOL),PIN,PIN],input=data,
                                         capture_output=True,env=base)
                read, write = os.pipe()
                os.close(read)
                try:
                    broken = subprocess.run([sys.executable,"-X","dev","-c",call,str(TOOL),PIN,PIN],input=data,
                                            stdout=write,stderr=subprocess.PIPE,env=base)
                finally:
                    os.close(write)
                self.assertEqual((healthy.returncode,broken.returncode),(want,want))
                self.assertEqual(broken.stderr,healthy.stderr)
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("with or without a broken pipe",readme)
        # GPT on ee3ce15: the limits of the check and of a failed write are stated
        for words in ("An `io.FileIO` subclass, an `io.FileIO` that already has a `write` of its own on the instance",
                      "in a stateful encoding (ISO-2022-JP) left in another mode"):
            self.assertIn(words,readme)

    def test_a_stream_taken_out_that_can_still_write_is_left_open_for_the_launcher(self):
        # sys.stdout = sys.stderr.buffer: the report raised TypeError and the stream was taken out, but descriptor 2
        # still wrote. At exit its descriptor was pointed at os.devnull, so a launcher's own cleanup written to it
        # afterwards was lost (Codex P2 on 9e925e7). Only a stream that still cannot be flushed is closed at exit.
        call = ("import atexit,os,runpy,sys;atexit.register(lambda: os.write(2,b'cleanup\\n'));"
                "sys.stdout=sys.stderr.buffer;sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                with self.subTest(stdout=buffering,want=want):
                    done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=json.dumps(rows).encode(),
                                          capture_output=True,env=env)
                    self.assertEqual(done.returncode,want)
                    self.assertTrue(done.stderr.endswith(b"cleanup\n"),done.stderr)
                    self.assertRegex(done.stderr[:-len(b"cleanup\n")],LOST_LINE % b"TypeError: ")

    @unittest.skipIf(os.name=="nt","closes descriptor 1 through a POSIX shell")
    def test_a_closed_stdout_on_the_command_line_keeps_the_exit_status(self):
        # sys.stdout closed or detached by the caller before main() runs; descriptor 1 closed after the interpreter
        # set up sys.stdout; descriptor 1 closed by the shell (`>&-`). Each buffered and unbuffered: PYTHONUNBUFFERED
        # set by the caller hides a final flush that fails.
        def through(close):
            return [sys.executable,"-c","import os,runpy,sys;"+close+";sys.argv=sys.argv[1:];"
                    "runpy.run_path(sys.argv[0],run_name='__main__')",str(TOOL),PIN,PIN]
        ways = [("sys.stdout closed",through("sys.stdout.close()")),
                ("sys.stdout detached",through("_kept=sys.stdout.detach()")),
                ("descriptor 1 closed",through("os.close(1)")),
                ("shell >&-",["sh","-c",'"$0" "$1" "$2" "$2" >&-',sys.executable,str(TOOL),PIN])]
        # each says on stderr why the report was not written (GPT on 4dbfe5b)
        why = {"sys.stdout closed":b"ValueError: ","sys.stdout detached":b"ValueError: ",
               "descriptor 1 closed":rb"OSError: \[Errno 9\]","shell >&-":b"stdout is closed"}
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                for how,cmd in ways:
                    with self.subTest(how=how,stdout=buffering,want=want):
                        done = subprocess.run(cmd,input=json.dumps(rows).encode(),capture_output=True,env=env)
                        self.assertEqual(done.returncode,want)
                        self.assertRegex(done.stderr,LOST_LINE % why[how])

    def test_the_command_line_exit_codes(self):
        # The README's exit codes, through the real interpreter: 0, 2, and 1 with a message.
        def run(argv, data, **kw):
            return subprocess.run([sys.executable,str(TOOL),*argv],input=data,capture_output=True,**kw)
        clean = json.dumps(good_rows()).encode()
        self.assertEqual(run([PIN,PIN],clean).returncode,0)
        self.assertEqual(run([PIN,"b"*40],clean).returncode,2)
        for argv,data in [([PIN],clean),([PIN,PIN,"x"],clean),([PIN,PIN],b"{}"),([PIN,PIN],b"not json"),
                          (["A"*40,"A"*40],clean)]:
            with self.subTest(argv=argv,data=data[:20]):
                done = run(argv,data)
                self.assertEqual((done.returncode,done.stdout),(1,b""))
                self.assertTrue(done.stderr.strip())

    def test_the_rows_are_read_as_utf8_whatever_the_stream(self):
        # A binary stream given as stdin has no .buffer: io.BytesIO from a caller of main(), or sys.stdin.buffer set as
        # sys.stdin by a launcher. Its bytes went to json.loads, which reads UTF-16 and UTF-32 too, so a record in
        # either read clean although the README refuses anything but UTF-8 (Codex on 68dbe09). Read as UTF-8, a byte
        # order mark is invalid UTF-8 and ASCII without one holds NULs, which are not JSON: refused either way.
        class Binary(io.BytesIO):
            def isatty(self):
                return False
        rows = json.dumps(good_rows(),ensure_ascii=False)
        self.assertEqual(main([PIN,PIN],Binary(rows.encode("utf-8")),io.StringIO()),0)
        for codec in ("utf-16","utf-16-le","utf-16-be","utf-32","utf-32-le","utf-32-be"):
            with self.subTest(codec=codec):
                with self.assertRaises(ValueError):  # UnicodeDecodeError or JSONDecodeError
                    main([PIN,PIN],Binary(rows.encode(codec)),io.StringIO())
                call = ("import runpy,sys;sys.stdin=sys.stdin.buffer;sys.argv=sys.argv[1:];"
                        "runpy.run_path(sys.argv[0],run_name='__main__')")
                done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=rows.encode(codec),
                                      capture_output=True)
                self.assertEqual((done.returncode,done.stdout),(1,b""))
                self.assertRegex(done.stderr,rb"UnicodeDecodeError|JSONDecodeError")

    def test_text_that_utf8_cannot_hold_is_refused(self):
        # A stream that gives text has no bytes to decode: io.StringIO from a caller of main(), or a codecs reader a
        # launcher sets as sys.stdin (it has no .buffer either). Such text was read as it was, so a lone surrogate, which
        # errors="surrogateescape" makes of a byte that is not UTF-8, read clean although the README refuses stdin that
        # is not JSON in UTF-8 whether it gives text or bytes (break test of 75efa76). Escaped in the JSON (\udcff, ASCII)
        # it is JSON in UTF-8, and is read.
        rows = json.dumps(with_row(good_rows(),"coverage",evidence="test \udcff log"))
        self.assertIn("\\udcff",rows)
        self.assertEqual(main([PIN,PIN],Stdin(rows),io.StringIO()),0)
        with self.assertRaises(ValueError):  # UnicodeEncodeError
            main([PIN,PIN],Stdin(rows.replace("\\udcff","\udcff")),io.StringIO())
        call = ("import codecs,runpy,sys;sys.stdin=codecs.getreader('utf-8')(sys.stdin.buffer,errors='surrogateescape');"
                "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        data = rows.replace("\\udcff","\u00ff").encode("utf-8").replace(b"\xc3\xbf",b"\xff")
        done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=data,capture_output=True)
        self.assertEqual((done.returncode,done.stdout),(1,b""))
        self.assertIn(b"UnicodeEncodeError",done.stderr)

    def test_the_readme_says_text_is_read_as_already_decoded(self):
        # The limit, as the README states it: a codecs reader set as sys.stdin decodes the UTF-8 bytes of "Zoë" and
        # "ZOË" as Latin-1, and the two names it gives are two reviewers (exit 0), where the plain command line finds
        # one reused (exit 2). The README said UTF-8 held "whether stdin gives text or bytes" and named no such limit
        # (break test of 75efa76).
        rows = [dict(r,reviewer="Zo\u00eb") if r["check"]=="coverage" else dict(r,reviewer="ZO\u00cb")
                if r["check"]=="independent" else r for r in good_rows()]
        data = json.dumps(rows,ensure_ascii=False).encode("utf-8")
        call = ("import codecs,runpy,sys;sys.stdin=codecs.getreader('latin-1')(sys.stdin.buffer);sys.argv=sys.argv[1:];"
                "runpy.run_path(sys.argv[0],run_name='__main__')")
        plain = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,capture_output=True)
        decoded = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=data,capture_output=True)
        self.assertEqual((plain.returncode,decoded.returncode),(2,0))
        # The same reader makes a reviewer or evidence with nothing that shows read as present: the UTF-8 bytes of a
        # zero-width space are "\u00e2\x80\x8b" in Latin-1, and "\u00e2" shows, so a record with no independent
        # reviewer, or no evidence, exited 0. The README named only the reviewer read as two (break test of b4806a8).
        for key in ("reviewer","evidence"):
            with self.subTest(key=key):
                data = json.dumps(with_row(good_rows(),"independent",**{key:"\u200b"}),ensure_ascii=False).encode()
                plain = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,capture_output=True)
                decoded = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=data,capture_output=True)
                want = ('{"gaps": ["independent missing %s"]}\n' % key).encode()
                self.assertEqual((plain.returncode,plain.stdout),(2,want))
                self.assertEqual((decoded.returncode,decoded.stdout),(0,b'{"gaps": []}\n'))
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("is read as already decoded",readme)
        self.assertIn("can make one reviewer read as two, and a reviewer or evidence with nothing that shows",readme)
        self.assertIn("read as present",readme)

    def test_the_rows_are_read_as_utf8_whatever_the_locale(self):
        # Decoded in the locale's encoding (C with coercion and UTF-8 mode off, or PYTHONIOENCODING), "Zoë" and "ZOË"
        # became two reviewers and invalid UTF-8 was read as text, so a reused reviewer read clean (break test of d77090e).
        rows = [dict(r,reviewer="Zo\u00eb") if r["check"]=="coverage" else dict(r,reviewer="ZO\u00cb")
                if r["check"]=="independent" else r for r in good_rows()]
        data = json.dumps(rows,ensure_ascii=False).encode("utf-8")
        base = {k:v for k,v in os.environ.items() if k not in ("PYTHONIOENCODING","PYTHONUTF8","LC_ALL","LC_CTYPE","LANG")}
        for how,env in [("C locale",dict(base,LC_ALL="C",LANG="C",PYTHONCOERCECLOCALE="0",PYTHONUTF8="0")),
                        ("PYTHONIOENCODING",dict(base,PYTHONIOENCODING="latin-1"))]:
            with self.subTest(how=how):
                done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,capture_output=True,env=env)
                self.assertEqual((done.returncode,done.stdout),(2,b'{"gaps": ["independent reviewer reused"]}\n'))
                # a byte UTF-8 has no use for, and a surrogate encoded as UTF-8 bytes (CESU-8), which "surrogatepass"
                # would read (break test of 99bf8e1)
                for bad in (b"\xcb",b"\xed\xa0\x80"):
                    done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data.replace(b"\xc3\x8b",bad),
                                          capture_output=True,env=env)
                    self.assertEqual((done.returncode,done.stdout),(1,b""))
                    self.assertIn(b"UnicodeDecodeError",done.stderr)
                # a byte order mark is refused, not skipped: decoding as "utf-8-sig" would read it (mutant of 99bf8e1's
                # fixes)
                done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=b"\xef\xbb\xbf"+data,capture_output=True,
                                      env=env)
                self.assertEqual((done.returncode,done.stdout),(1,b""))
                self.assertIn(b"BOM",done.stderr)

    def test_a_repeated_key_is_refused_not_read_last_wins(self):
        # json.load keeps the last of two equal keys, so a failed row could be read as passed.
        row = '{"sha":"%s","check":"%s","reviewer":"%s","evidence":"test log",%s}'
        def rows(**odd):
            return ("["+",".join(row % (PIN,k,k,odd.get(k,'"passed":true')) for k in CHECKS)+"]").encode()
        self.assertEqual(json.loads(rows()),good_rows())  # the template is the clean record
        for odd in (dict(coverage='"passed":false,"passed":true'),
                    dict(coverage='"passed":true,"check":"coverage"'),
                    dict(independent='"passed":true,"reviewer":"someone else"')):
            with self.subTest(odd=odd):
                done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=rows(**odd),capture_output=True)
                self.assertEqual((done.returncode,done.stdout),(1,b""))
                self.assertIn(b"Duplicate key",done.stderr)
                with self.assertRaisesRegex(ValueError,"Duplicate key"):
                    main([PIN,PIN],Stdin(rows(**odd).decode()),io.StringIO())

    def test_nan_and_infinity_are_refused_as_not_json(self):
        # json.loads reads NaN, Infinity and -Infinity, which are not JSON (RFC 8259), so a clean record with one more
        # key of such a value exited 0 (break test of 99bf8e1).
        for value in ("NaN","Infinity","-Infinity"):
            data = json.dumps(good_rows()).replace('"evidence": "test log"}','"evidence": "test log", "x": %s}' % value,1)
            with self.subTest(value=value):
                self.assertNotEqual(data,json.dumps(good_rows()))
                with self.assertRaisesRegex(ValueError,"not JSON"):
                    main([PIN,PIN],Stdin(data),io.StringIO())
                done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data.encode(),capture_output=True)
                self.assertEqual((done.returncode,done.stdout),(1,b""))

    def test_a_number_too_large_for_a_float_is_refused(self):
        # json.loads reads 1e400 as infinity, the value the README says is refused, so a clean record with one more key
        # of such a value exited 0 (break test of ca59bef). A number that underflows to 0, and an ordinary one, are
        # read.
        def with_x(value):
            row = '"evidence": "test log", "x": %s}' % value
            return json.dumps(good_rows()).replace('"evidence": "test log"}',row,1)
        for value in ("1e400","-1e400","1E+999","123456789e999"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError,"too large for a float"):
                    main([PIN,PIN],Stdin(with_x(value)),io.StringIO())
                done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=with_x(value).encode(),
                                      capture_output=True)
                self.assertEqual((done.returncode,done.stdout),(1,b""))
                self.assertIn(b"too large for a float",done.stderr)
        for value in ("1e-400","1.5","-0.0"):
            with self.subTest(value=value):
                self.assertEqual(main([PIN,PIN],Stdin(with_x(value)),io.StringIO()),0)
        # An integer is read exactly, whatever float can hold: 1 followed by 400 zeros is too large for a float and is
        # read, where the README said a number too large for a float is refused (break test of 4bfc168).
        for value in ("1"+"0"*400,"-1"+"0"*400):
            with self.subTest(value=value[:5]):
                with self.assertRaises(OverflowError):
                    float(int(value))
                self.assertEqual(main([PIN,PIN],Stdin(with_x(value)),io.StringIO()),0)
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("a number with a fraction or an exponent too large for a float such as 1e400",readme)
        self.assertIn("1 followed by 400 zeros is read",readme)

    def test_an_integer_longer_than_python_converts_is_refused(self):
        # The README's limit: 4300 digits, unless PYTHONINTMAXSTRDIGITS sets another (0: none) (break test of ca59bef),
        # or the interpreter's -X int_max_str_digits option does, which the README did not say (break test of a6a16fb).
        base = {k:v for k,v in os.environ.items() if k!="PYTHONINTMAXSTRDIGITS"}
        for digits,env,opts,want in [(4300,base,[],0),(4301,base,[],1),(4301,dict(base,PYTHONINTMAXSTRDIGITS="0"),[],0),
                                     (4301,base,["-X","int_max_str_digits=0"],0),
                                     (4301,base,["-X","int_max_str_digits=5000"],0),
                                     (5001,base,["-X","int_max_str_digits=5000"],1)]:
            data = json.dumps(good_rows()).replace('"evidence": "test log"}','"evidence": "test log", "x": %s}'
                                                   % ("9"*digits),1)
            with self.subTest(digits=digits,limit=env.get("PYTHONINTMAXSTRDIGITS"),opts=opts):
                done = subprocess.run([sys.executable,*opts,str(TOOL),PIN,PIN],input=data.encode(),capture_output=True,
                                      env=env)
                self.assertEqual(done.returncode,want)
                self.assertEqual(done.stdout,b"" if want else b'{"gaps": []}\n')
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("PYTHONINTMAXSTRDIGITS",readme)
        self.assertIn("-X int_max_str_digits",readme)

    def test_input_nested_more_than_500_deep_is_refused_not_crashed(self):
        # json.loads recurses once per level: on Python 3.12 and 3.13 with a stack of 1 MB or less, input nested 100000
        # deep crashed the interpreter (exit 139, no message) before its recursion limit, and how deeply a clean record
        # could nest depended on the Python, 994 levels on 3.10 and about 10000 on 3.12 (break test of a6a16fb).
        def nested(levels):  # the rows (two levels) with one more key in the first row, nested `levels` deep
            x = "["*levels+"]"*levels
            return json.dumps(good_rows()).replace('"evidence": "test log"}','"evidence": "test log", "x": %s}' % x,1)
        self.assertEqual(main([PIN,PIN],Stdin(nested(498)),io.StringIO()),0)
        with self.assertRaisesRegex(ValueError,"Nested more than 500 deep"):
            main([PIN,PIN],Stdin(nested(499)),io.StringIO())
        # brackets in a string, with escaped quotes among them, are not nesting
        rows = [dict(r,evidence="["*600+'\\"{'*600) for r in good_rows()]
        self.assertEqual(main([PIN,PIN],Stdin(json.dumps(rows)),io.StringIO()),0)
        # siblings do not nest: 600 empty arrays and 600 empty objects side by side; and exactly 501 brackets, all
        # nested, are refused, so the bracket count that skips the scan cannot let them through (break test of
        # 75efa76: a scan that never closed an object, or never an array, and a count that skipped 501, passed)
        siblings = with_row(good_rows(),"coverage",x=[[]]*600,y=[{}]*600)
        self.assertEqual(main([PIN,PIN],Stdin(json.dumps(siblings)),io.StringIO()),0)
        with self.assertRaisesRegex(ValueError,"Nested more than 500 deep"):
            main([PIN,PIN],Stdin("["*501+"]"*501),io.StringIO())
        # an escaped backslash ends a string at the quote after it: a scan that took only \" as an escape read the
        # closing quote of "C:\logs\" as escaped, counted none of the brackets after it, and read 501 levels clean
        # (break test of b4806a8: that mutant passed every test, and crashed 3.12 and 3.13 on the input below)
        windows = with_row(good_rows(),"coverage",evidence="C:\\logs\\")
        self.assertEqual(main([PIN,PIN],Stdin(json.dumps(windows)),io.StringIO()),0)
        deeper = json.dumps(windows).replace('"evidence": "C:\\\\logs\\\\"}',
                                             '"evidence": "C:\\\\logs\\\\", "x": %s}' % ("["*499+"]"*499),1)
        self.assertIn('\\\\", "x": [[',deeper)
        with self.assertRaisesRegex(ValueError,"Nested more than 500 deep"):
            main([PIN,PIN],Stdin(deeper),io.StringIO())
        self.assertIn("more than 500 deep",TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))
        if os.name!="nt":
            import resource
            def small_stack():
                hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
                if hard==resource.RLIM_INFINITY or hard>=1<<20:
                    resource.setrlimit(resource.RLIMIT_STACK,(1<<20,hard))
            for data in (b"["*100000+b"]"*100000,b'{"a":'*100000+b"1"+b"}"*100000,b"["*100000,
                         b'["\\\\",'+b"["*100000+b"]"*100000+b"]"):
                with self.subTest(data=data[:8]):
                    done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=data,capture_output=True,
                                          preexec_fn=small_stack)
                    self.assertEqual((done.returncode,done.stdout),(1,b""))
                    self.assertIn(b"Nested more than 500 deep",done.stderr)

    def test_a_long_string_is_scanned_without_memory_for_each_character(self):
        # The depth scan matched each string whole, as a group repeated once per character, and kept state for every
        # character: about 150 times the input, so a clean record with an 8 MB evidence string exited 1 (MemoryError)
        # under a 1 GB address-space limit, and 4 MB was killed in a 512 MB container (break test of 75efa76). 600
        # brackets in the string make the scan run; with the scan reading strings in place the peak is about 6 times.
        import tracemalloc
        data = json.dumps(with_row(good_rows(),"coverage",evidence="x"*(1<<20)+"["*600))
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            before = tracemalloc.get_traced_memory()[0]
            tracemalloc.reset_peak()
            self.assertEqual(main([PIN,PIN],Stdin(data),io.StringIO()),0)
            peak = tracemalloc.get_traced_memory()[1]-before
        finally:
            if not tracing:
                tracemalloc.stop()
        self.assertLess(peak,20*len(data))

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_non_blocking_stdin_is_read_to_its_end(self):
        # With O_NONBLOCK on stdin, read() returned None before the writer wrote (AttributeError, exit 1, for clean
        # rows), and after that only what had arrived: clean rows with more text written later read clean, although the
        # whole is not JSON (break test of a6a16fb). A real non-blocking pipe; the rest of the input is written only
        # once the tool's first read has returned, so the order does not depend on timing.
        class Pipe:
            def __init__(self, first, later):
                read, self.write = os.pipe()
                os.set_blocking(read,False)
                os.write(self.write,first)
                self.raw, self.later = open(read,"rb"), later
            def read(self, *size):
                got = self.raw.read(*size)
                if self.later is not None:
                    os.write(self.write,self.later)
                    os.close(self.write)
                    self.later = None
                return got
            def fileno(self):
                return self.raw.fileno()
        class NonBlockingStdin:
            def __init__(self, first, later):
                self.buffer = Pipe(first,later)
            def isatty(self):
                return False
        clean, gapped = json.dumps(good_rows()).encode(), json.dumps(good_rows()[1:]).encode()
        for first,later,want in [(b"",clean,0),(clean[:40],clean[40:],0),(b"",gapped,2),(gapped[:40],gapped[40:],2)]:
            with self.subTest(first=first[:10],later=later[:10]):
                stdin = NonBlockingStdin(first,later)
                try:
                    self.assertEqual(main([PIN,PIN],stdin,io.StringIO()),want)
                finally:
                    stdin.buffer.raw.close()
        stdin = NonBlockingStdin(clean,b" []")
        try:
            with self.assertRaisesRegex(ValueError,"Extra data"):
                main([PIN,PIN],stdin,io.StringIO())
        finally:
            stdin.buffer.raw.close()

    def test_a_non_blocking_stdin_is_waited_for_without_select(self):
        # select() takes no pipe on Windows (OSError, Codex on d063f21) and no descriptor from FD_SETSIZE up elsewhere
        # (ValueError, Codex on 0f1f61b), so a non-blocking stdin that was empty for a moment refused a whole, valid
        # record. Every platform: a stream with nothing at first and between its parts; select() is never called.
        class Chunks(io.RawIOBase):
            def __init__(self, parts):
                self.parts = list(parts)
            def readable(self):
                return True
            def read(self, *size):
                return self.parts.pop(0) if self.parts else b""
        class Stdin:
            def __init__(self, parts):
                self.buffer = Chunks(parts)
            def isatty(self):
                return False
        clean, gapped = json.dumps(good_rows()).encode(), json.dumps(good_rows()[1:]).encode()
        unusable = AssertionError("select() was called")
        for data,want in [(clean,0),(gapped,2)]:
            with self.subTest(want=want), mock.patch("select.select",side_effect=unusable), \
                    mock.patch("time.sleep") as nap:
                self.assertEqual(main([PIN,PIN],Stdin([None,data[:30],None,None,data[30:],None]),io.StringIO()),want)
                self.assertEqual(nap.call_count,4)
        with mock.patch("select.select",side_effect=unusable), mock.patch("time.sleep"):
            with self.assertRaisesRegex(ValueError,"Extra data"):
                main([PIN,PIN],Stdin([clean,None,b" []"]),io.StringIO())

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_codecs_reader_over_a_non_blocking_stdin_is_waited_for(self):
        # Codex on cb8a341: a launcher's codecs reader over a non-blocking stdin raised TypeError in
        # codecs.StreamReader.read() (bytes + None) when nothing had arrived yet, and valid rows were refused with exit
        # 1. The rest of the rows is written 100 ms after the first part; main() waits for it and reads the whole.
        import codecs
        import threading
        clean, gapped = json.dumps(good_rows()).encode(), json.dumps(good_rows()[1:]).encode()
        reader = codecs.getreader("utf-8")
        def through_rw(binary):
            return codecs.StreamReaderWriter(binary,reader,codecs.getwriter("utf-8"))
        for label,make in [("a codecs reader",reader),("a codecs.StreamReaderWriter",through_rw)]:
            for data,want in [(clean,0),(gapped,2)]:
                with self.subTest(stdin=label,want=want):
                    read, write = os.pipe()
                    os.set_blocking(read,False)
                    os.write(write,data[:20])
                    def later():
                        time.sleep(0.1)
                        os.write(write,data[20:])
                        os.close(write)
                    writer = threading.Thread(target=later)
                    binary = os.fdopen(read,"rb")
                    stdin = make(binary)
                    try:
                        writer.start()
                        self.assertEqual(main([PIN,PIN],stdin,io.StringIO()),want)
                    finally:
                        writer.join(30)
                        binary.close()
        # A reader that cannot be waited for refuses the input rather than read it wrong: a CJK codec's reader (which
        # may drop what it decoded), a reader with a read of its own, and one over a text stream, whose str would raise
        # the same TypeError for ever (one with no .buffer to read instead: a codecs reader hands that attribute on to
        # its stream, and main() reads the bytes of a text stream that has one). Nothing arrives, so each refuses at once.
        class OwnRead(reader):
            def read(self, *args, **kwargs):
                return super().read(*args,**kwargs)
        for label,make in [("a CJK codec's reader",codecs.getreader("shift_jis")),("a reader with its own read",OwnRead),
                           ("a reader over a text stream",lambda b: reader(io.StringIO(json.dumps(good_rows()))))]:
            with self.subTest(refused=label):
                read, write = os.pipe()
                os.set_blocking(read,False)
                binary = os.fdopen(read,"rb")
                stdin = make(binary)
                try:
                    with self.assertRaises(TypeError):
                        main([PIN,PIN],stdin,io.StringIO())
                finally:
                    os.close(write)
                    try:
                        binary.close()
                    except OSError:
                        pass
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("is waited for like a stdin of bytes when it reads by `codecs.StreamReader`'s own `read`",readme)
        # Over a text stream that has a .buffer the reader hands that on, and its bytes are read and waited for, where
        # the README said that a reader over a text stream refuses the input (break test of 406c6a6).
        for data,want in [(clean,0),(gapped,2)]:
            with self.subTest(stdin="a codecs reader over a text stream with a .buffer",want=want):
                read, write = os.pipe()
                os.set_blocking(read,False)
                def feed(seconds):
                    os.write(write,data)
                    os.close(write)
                with os.fdopen(read,"r",encoding="latin-1") as text, mock.patch("time.sleep",side_effect=feed):
                    self.assertEqual(main([PIN,PIN],reader(text),io.StringIO()),want)
        self.assertIn("a reader over a text stream with no `.buffer`",readme)
        self.assertIn("hands that on, and its bytes are read as UTF-8 instead",readme)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe and descriptor numbers past FD_SETSIZE are POSIX")
    def test_a_non_blocking_stdin_past_fd_setsize_is_read(self):
        # Codex's case on 0f1f61b: a non-blocking pipe on descriptor 1024, its writer closing a moment after the rows.
        import resource
        import threading
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 1100:
            self.skipTest("descriptor 1024 needs RLIMIT_NOFILE above 1024")
        resource.setrlimit(resource.RLIMIT_NOFILE,(max(soft,1100),hard))
        self.addCleanup(resource.setrlimit,resource.RLIMIT_NOFILE,(soft,hard))
        read, write = os.pipe()
        high = os.dup2(read,1024)
        os.close(read)
        os.set_blocking(high,False)
        data = json.dumps(good_rows()).encode()
        os.write(write,data[:30])
        def rest():
            time.sleep(0.05)
            os.write(write,data[30:])
            os.close(write)
        writer = threading.Thread(target=rest)
        class Stdin:
            def __init__(self):
                self.buffer = os.fdopen(high,"rb")
            def isatty(self):
                return False
        stdin = Stdin()
        try:
            writer.start()
            self.assertEqual(main([PIN,PIN],stdin,io.StringIO()),0)
        finally:
            writer.join()
            stdin.buffer.close()

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_report_a_non_blocking_stdout_has_no_room_for_is_said_to_be_lost(self):
        # GPT on 8330d35 and Codex on e300c0f: on a full stdout pipe with O_NONBLOCK (which whoever shares the pipe
        # can set), python -u lost the report with exit 0 or 2 and nothing on stderr: the io.FileIO under sys.stdout
        # returns how much it took, and the text stream over it never looks. Buffered, the stream raises
        # BlockingIOError. Both now say on stderr that the report was not written, and the exit status is the
        # result; the tool does not wait for room, and what reached the pipe is at most the start of the report.
        # A launcher's codecs writer over sys.stdout.buffer is the same under python -u: it does not look either
        # (Codex P2 on ee3ce15).
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        codecs_stdout = ("import codecs,runpy,sys;sys.stdout=codecs.getwriter('utf-8')(sys.stdout.buffer);"
                         "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for launcher,command in [("none",[str(TOOL)]),("a codecs writer",["-c",codecs_stdout,str(TOOL)])]:
              for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                with self.subTest(stdout=buffering,launcher=launcher,want=want):
                    read, write, held = full_pipe()
                    try:
                        tool = subprocess.Popen([sys.executable,*command,PIN,PIN],stdin=subprocess.PIPE,stdout=write,
                                                stderr=subprocess.PIPE,env=env)
                    finally:
                        os.close(write)
                    got, err = drain_after(tool,read,json.dumps(rows).encode())
                    self.assertEqual(tool.returncode,want)
                    self.assertRegex(err,LOST_LINE % b"BlockingIOError: ")
                    self.assertEqual(got[:held],b"x"*held)
                    line = (json.dumps({"gaps":gaps(PIN,PIN,rows)})+os.linesep).encode()
                    self.assertTrue(line.startswith(got[held:]),got[held:])

    @unittest.skipIf(os.name=="nt","RLIMIT_FSIZE is POSIX")
    def test_a_report_a_full_disk_takes_part_of_is_said_to_be_lost_for_the_disk(self):
        # A disk that fills up during the write, or a file size limit (RLIMIT_FSIZE, whose SIGXFSZ Python ignores),
        # takes part of the report, and the next write fails (ENOSPC, EFBIG). Buffered, the stream writes the rest and
        # the line says why. Under python -u, and with a codecs writer over an io.FileIO, the check raised
        # BlockingIOError at the short count, so the line said "[Errno 11] the descriptor took 10 of 33 bytes", a
        # non-blocking descriptor's reason, for a full disk (break test of 4af12f1).
        import errno
        import resource
        import tempfile
        def small_file():
            resource.setrlimit(resource.RLIMIT_FSIZE,(10,10))
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        base["PYTHONDONTWRITEBYTECODE"] = "1"  # the limit holds for a .pyc too
        codecs_stdout = ("import codecs,runpy,sys;sys.stdout=codecs.getwriter('utf-8')(sys.stdout.buffer);"
                         "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')")
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for launcher,command in [("none",[str(TOOL)]),("a codecs writer",["-c",codecs_stdout,str(TOOL)])]:
                for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                    with self.subTest(stdout=buffering,launcher=launcher,want=want), tempfile.TemporaryFile() as out:
                        done = subprocess.run([sys.executable,*command,PIN,PIN],input=json.dumps(rows).encode(),
                                              stdout=out,stderr=subprocess.PIPE,env=env,preexec_fn=small_file)
                        out.seek(0)
                        self.assertEqual(done.returncode,want)
                        self.assertRegex(done.stderr,LOST_LINE % (rb"OSError: \[Errno %d\]" % errno.EFBIG))
                        self.assertEqual(out.read(),json.dumps({"gaps":gaps(PIN,PIN,rows)}).encode()[:10])
        # loud() itself on a short count: the rest is written and the descriptor's own error raised. A check that let
        # a short count pass, raising only for a write that took nothing, passed every other test.
        call = ("import io,resource,sys,tempfile;sys.path.insert(0,sys.argv[1]);import review_evidence as r\n"
                "f=tempfile.TemporaryFile();raw=io.FileIO(f.fileno(),'w',closefd=False)\n"
                "resource.setrlimit(resource.RLIMIT_FSIZE,(10,10));checked=r.loud(raw)\n"
                "try:\n    raw.write(b'x'*12)\nexcept OSError as e:\n    print(type(e).__name__,e.errno)\n"
                "else:\n    print('no error')\nr.quiet(raw,checked);f.seek(0);print(len(f.read()))")
        done = subprocess.run([sys.executable,"-c",call,str(TOOL.parent)],capture_output=True)
        self.assertEqual(done.stdout.split(),[b"OSError",str(errno.EFBIG).encode(),b"10"],done.stderr)

    @unittest.skipIf(not os.path.exists("/dev/full"),"/dev/full is Linux")
    def test_a_full_non_blocking_stderr_keeps_the_exit_status(self):
        # When stderr is a full non-blocking pipe too, the line about a lost report (stdout on /dev/full) and a
        # refusal's message have nowhere to go, as the README says; the exit status still holds.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for argv,data,want in [([PIN,PIN],json.dumps(good_rows()).encode(),0),
                                   ([PIN,PIN],json.dumps(good_rows()[1:]).encode(),2),([PIN],b"[]",1)]:
                with self.subTest(stdout=buffering,want=want):
                    read, write, held = full_pipe()
                    with open("/dev/full","wb") as full:
                        try:
                            tool = subprocess.Popen([sys.executable,str(TOOL),*argv],stdin=subprocess.PIPE,
                                                    stdout=full,stderr=write,env=env)
                        finally:
                            os.close(write)
                    drain_after(tool,read,data)
                    self.assertEqual(tool.returncode,want)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_main_in_another_program_records_a_report_a_non_blocking_stdout_has_no_room_for(self):
        # The same in another program's process: a stream open() makes over the full pipe, buffered or unbuffered
        # (the io.FileIO right under the text stream, as python -u makes sys.stdout), given to main() or set as
        # sys.stdout. main() returns at once with the result and LOST set, and leaves the io.FileIO as it was.
        # A codecs writer over an io.FileIO, or over a buffered stream, too (Codex P2 on ee3ce15).
        import codecs
        rows = good_rows()[1:]
        writer = codecs.getwriter("utf-8")
        for label,make,bottom in [
                ("buffered",lambda fd: open(fd,"w",closefd=False),lambda s: s.buffer.raw),
                ("unbuffered",lambda fd: io.TextIOWrapper(io.FileIO(fd,"w",closefd=False),write_through=True),
                 lambda s: s.buffer),
                ("codecs, buffered",lambda fd: writer(open(fd,"wb",closefd=False)),lambda s: s.stream.raw),
                ("codecs, unbuffered",lambda fd: writer(io.FileIO(fd,"w",closefd=False)),lambda s: s.stream)]:
            for given in ("the stream","None"):
                with self.subTest(stdout=label,given=given):
                    read, write, held = full_pipe()
                    stream = make(write)
                    saved, raw = sys.stdout, bottom(stream)
                    try:
                        if given=="None":
                            sys.stdout = stream
                        self.assertEqual(main([PIN,PIN],Stdin(json.dumps(rows)),None if given=="None" else stream),2)
                        self.assertRegex(main.__globals__["LOST"],r"\ABlockingIOError: ")
                        self.assertNotIn("write",vars(raw))
                        if given=="None":  # taken out only if it cannot be flushed (buffered, the report held)
                            self.assertIs(sys.stdout,None if "unbuffered" not in label else stream)
                    finally:
                        sys.stdout = saved
                        try:
                            stream.close()
                        except OSError:  # the buffered stream still holds the report; it is closed all the same
                            pass
                        os.close(read)
                        os.close(write)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_stdout_with_room_gets_what_print_would_write(self):
        # Codex on 080a9df: written below the text stream, the report lost what the stream itself does. An
        # ISO-2022-JP stream left in Japanese mode (Japanese text written and flushed, no line end yet) must write the
        # escape back to ASCII first; a stream opened with newline="\r\n" ends the line in "\r\n". The stream
        # writes the report itself, so the bytes are print()'s, buffered or unbuffered, on a non-blocking pipe.
        rows = good_rows()[1:]
        line = json.dumps({"gaps":gaps(PIN,PIN,rows)})
        for label,options,before in [("ISO-2022-JP",dict(encoding="iso2022_jp"),"\u65e5\u672c"),
                                     ("CRLF",dict(newline="\r\n"),"")]:
            reference = io.TextIOWrapper(io.BytesIO(),**options)
            reference.write(before)
            reference.flush()
            mark = reference.buffer.tell()
            print(line,file=reference,flush=True)
            want = reference.buffer.getvalue()[mark:]
            for buffering in ("buffered","unbuffered"):
                with self.subTest(stream=label,stdout=buffering):
                    read, write = os.pipe()
                    os.set_blocking(write,False)
                    if buffering=="buffered":
                        stream = open(write,"w",closefd=False,**options)
                    else:
                        stream = io.TextIOWrapper(io.FileIO(write,"w",closefd=False),write_through=True,**options)
                    try:
                        stream.write(before)
                        stream.flush()
                        first = os.read(read,65536) if before else b""
                        self.assertEqual(main([PIN,PIN],Stdin(json.dumps(rows)),stream),2)
                        self.assertIsNone(main.__globals__["LOST"])
                        self.assertEqual(os.read(read,65536),want)
                        self.assertEqual((first+want).decode(options.get("encoding","utf-8")),
                                         before+line+("\r\n" if label=="CRLF" else os.linesep))
                    finally:
                        stream.close()
                        os.close(read)
                        os.close(write)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_only_this_threads_writes_to_an_unbuffered_stream_are_checked(self):
        # loud() is set on the io.FileIO right under an unbuffered text stream, and only there: a buffered stream
        # raises BlockingIOError itself. Only a write of the thread that set it raises when not taken whole: another
        # thread's write to the same io.FileIO is io.FileIO's own and returns None at once (GPT on 03787e5: a write
        # that waited for room blocked it). quiet() deletes only its own write: one set meanwhile stays (GPT and
        # Codex on 03787e5).
        import threading
        unbuffered, loud, quiet = (main.__globals__[name] for name in ("unbuffered","loud","quiet"))
        class Own(io.FileIO):
            pass
        read, write, held = full_pipe()
        streams = []
        def made(stream):
            streams.append(stream)
            return stream
        try:
            raw = io.FileIO(write,"w",closefd=False)
            text = made(io.TextIOWrapper(raw,write_through=True))
            self.assertIs(unbuffered(text),raw)
            import codecs
            writer = codecs.getwriter("utf-8")
            self.assertIs(unbuffered(writer(raw)),raw)
            # GPT on f1960e4: a subclass was taken on trust. Only an io.TextIOWrapper itself, or a codecs writer that
            # uses codecs.StreamWriter's own write, writelines and flush, is a layer the check goes through.
            class OwnText(io.TextIOWrapper):
                pass
            class OwnWriter(writer):
                def write(self, text):  # might write again what raised
                    return super().write(text)
            class OwnFlush(writer):
                def flush(self):
                    return None
            shadowed_text = made(io.TextIOWrapper(raw,write_through=True))
            shadowed_text.write = lambda text: len(text)
            shadowed_writer = writer(raw)
            shadowed_writer.flush = lambda: None
            not_plain = [("an io.TextIOWrapper subclass",made(OwnText(raw,write_through=True))),
                         ("a codecs writer that writes by its own method",OwnWriter(raw)),
                         ("a codecs writer that flushes by its own method",OwnFlush(raw)),
                         ("a text stream with its own write",shadowed_text),
                         ("a codecs writer with its own flush",shadowed_writer),
                         ("a codecs.StreamReaderWriter",codecs.StreamReaderWriter(raw,codecs.getreader("utf-8"),writer)),
                         ("a CJK codec's writer",codecs.getwriter("shift_jis")(raw))]
            class Through:  # a writer of another kind over the io.FileIO: it might write again what raised
                def __init__(self, inner):
                    self.stream = inner
                def write(self, text):
                    return self.stream.write(text)
            for label,stream in [("buffered",made(open(write,"w",closefd=False))),("io.StringIO",io.StringIO()),
                                 ("a codecs writer over a buffered stream",writer(made(open(write,"wb",closefd=False)))),
                                 ("a writer of another kind",Through(raw)),*not_plain,
                                 ("the io.FileIO itself",raw),("None",None),
                                 ("over an io.FileIO subclass",made(io.TextIOWrapper(Own(write,"w",closefd=False),
                                                                                     write_through=True)))]:
                with self.subTest(stream=label):
                    self.assertIsNone(unbuffered(stream))
            # GPT on f1960e4: a write another thread set after unbuffered() looked, before loud() set its own, was
            # overwritten. loud() sets its write only if none is there, and then returns None: nothing is checked.
            def theirs(data):
                return len(data)
            raw.write = theirs
            self.assertIsNone(loud(raw))
            self.assertIs(vars(raw)["write"],theirs)
            del raw.write
            checked = loud(raw)
            self.assertIs(vars(raw)["write"],checked)
            self.assertIsNone(unbuffered(text))  # its write is its own now
            with self.assertRaises(BlockingIOError) as caught:
                raw.write(b"x")
            self.assertEqual(caught.exception.characters_written,0)
            other = []
            thread = threading.Thread(target=lambda: other.append(raw.write(b"x")))
            thread.start()
            thread.join(30)
            self.assertEqual(other,[None])
            def replacement(data):
                return len(data)
            raw.write = replacement
            quiet(raw,checked)
            self.assertIs(vars(raw)["write"],replacement)
            del raw.write
            quiet(raw,loud(raw))
            self.assertNotIn("write",vars(raw))
            # Once quiet() has run, loud()'s write checks nothing: set back on the io.FileIO (by a thread that kept it
            # and puts it back), a write the full descriptor does not take returns None, as io.FileIO's own does.
            checked = loud(raw)
            quiet(raw,checked)
            raw.write = checked
            self.assertIsNone(raw.write(b"x"))
            del raw.write
            # GPT on ee3ce15: another thread's write set while quiet() runs, between a look and a delete, was deleted.
            # A stand-in whose attributes set a replacement at quiet()'s first look or take, as that thread would:
            # the replacement stays.
            class Racing(dict):
                def __init__(self, value):
                    super().__init__(write=value)
                    self.raced = False
                def race(self):
                    if not self.raced:
                        self.raced = True
                        dict.__setitem__(self,"write",replacement)
                def get(self, *args):
                    found = dict.get(self,*args)
                    self.race()
                    return found
                def pop(self, *args):
                    self.race()
                    return dict.pop(self,*args)
            class Stand:
                pass
            def hook(data):  # a stand-in for loud()'s write
                return len(data)
            hook.owners = []
            for when in ("before quiet()","during quiet()"):
                with self.subTest(replacement=when):
                    stand = Stand()
                    stand.__dict__ = Racing(replacement if when=="before quiet()" else hook)
                    quiet(stand,hook)
                    self.assertIs(dict.get(vars(stand),"write"),replacement)
            # GPT on 40a7a6c: a write of None that another thread set in that instant was taken for no write, and lost.
            class Nothing(Racing):
                def race(self):
                    if not self.raced:
                        self.raced = True
                        dict.__setitem__(self,"write",None)
            for when in ("at the look","at the take"):
                with self.subTest(none_set=when):
                    stand = Stand()
                    stand.__dict__ = found = Nothing(hook)
                    if when=="at the take":
                        found.get = lambda *args: dict.get(found,*args)
                    quiet(stand,hook)
                    self.assertEqual(dict(found).get("write",hook),None)
            # And no write is put there when another thread took quiet()'s own off after the look (a None was, where
            # pop()'s default was None), nor over one set after the take: the latest of two stays (break test of
            # 406c6a6: either change passed every test).
            class Emptied(dict):
                def get(self, *args):
                    found = dict.get(self,*args)
                    dict.pop(self,"write",None)
                    return found
            class Twice(Racing):
                def pop(self, *args):
                    found = super().pop(*args)
                    dict.__setitem__(self,"write","the latest")
                    return found
            for label,found,want in [("taken off after the look",Emptied(write=hook),{}),
                                     ("replaced twice",Twice(hook),{"write":"the latest"})]:
                with self.subTest(label):
                    stand = Stand()
                    stand.__dict__ = found
                    quiet(stand,hook)
                    self.assertEqual(dict(found),want)
            # Codex on b1bac19: a write set before quiet() ran, which its owner took off while quiet() ran, was taken
            # out and put back by quiet(). quiet() leaves another's write alone, so it stays off whenever its owner
            # takes it off: at quiet()'s look, at a take or a put quiet() would make, or after quiet() returns.
            class Owned(dict):
                def __init__(self, at):
                    super().__init__(write=replacement)
                    self.at = at
                def off(self, at):
                    if self.at==at:
                        self.at = None
                        dict.pop(self,"write",None)  # its owner takes it off
                def get(self, *args):
                    found = dict.get(self,*args)
                    self.off("look")
                    return found
                def pop(self, *args):
                    self.off("take")
                    found = dict.pop(self,*args)
                    self.off("put")
                    return found
                def setdefault(self, *args):
                    self.off("put")
                    return dict.setdefault(self,*args)
            for at in ("look","take","put","after"):
                with self.subTest(taken_off_at=at):
                    stand = Stand()
                    owned = Owned(at)
                    stand.__dict__ = owned
                    quiet(stand,hook)
                    if owned.at is not None:  # not yet: its owner takes it off now
                        owned.off(owned.at)
                    self.assertNotIn("write",owned)
        finally:
            for stream in streams:
                try:
                    stream.close()
                except OSError:
                    pass
            os.close(read)
            os.close(write)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_codecs_reader_over_a_stdin_made_non_blocking_during_the_read_is_waited_for(self):
        # Whoever shares the pipe can set O_NONBLOCK at any moment. read_all() looked at that once, before the first
        # read: a codecs reader over a stdin that was blocking then and non-blocking from its first read on raised
        # TypeError when nothing had arrived yet, and valid rows were refused, where a stdin of bytes is waited for
        # (break test of 4af12f1). A stand-in for the other end sets O_NONBLOCK at the stream's first read, and
        # writes the rest of the rows only once a read has found nothing.
        import codecs
        for data,want in [(json.dumps(good_rows()).encode(),0),(json.dumps(good_rows()[1:]).encode(),2)]:
            with self.subTest(want=want):
                read, write = os.pipe()
                os.write(write,data[:30])
                class Switching(io.BufferedReader):
                    calls = 0
                    def read(self, *size):
                        self.calls += 1
                        if self.calls==1:
                            os.set_blocking(self.fileno(),False)
                        elif self.calls==3:  # the second found nothing
                            os.write(write,data[30:])
                            os.close(write)
                        return super().read(*size)
                binary = Switching(io.FileIO(read,"r"))
                stdin = codecs.getreader("utf-8")(binary)
                try:
                    with mock.patch("time.sleep"):
                        self.assertEqual(main([PIN,PIN],stdin,io.StringIO()),want)
                    self.assertGreaterEqual(binary.calls,4)
                finally:
                    binary.close()
                    if binary.calls<3:
                        os.close(write)

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_codecs_reader_over_a_stdin_made_blocking_after_an_empty_read_is_waited_for(self):
        # The other way round: the read finds nothing on a non-blocking pipe, and whoever shares it makes it blocking
        # before the TypeError is looked at. A look at the flag only then refused valid rows.
        import codecs
        for data,want in [(json.dumps(good_rows()).encode(),0),(json.dumps(good_rows()[1:]).encode(),2)]:
            with self.subTest(want=want):
                read, write = os.pipe()
                os.set_blocking(read,False)
                class Switching(io.BufferedReader):
                    switched = False
                    def read(self, *size):
                        found = super().read(*size)
                        if found is None and not self.switched:
                            self.switched = True
                            os.set_blocking(self.fileno(),True)
                            os.write(write,data)
                            os.close(write)
                        return found
                binary = Switching(io.FileIO(read,"r"))
                try:
                    with mock.patch("time.sleep"):
                        self.assertEqual(main([PIN,PIN],codecs.getreader("utf-8")(binary),io.StringIO()),want)
                    self.assertTrue(binary.switched)
                finally:
                    binary.close()
                    if not binary.switched:
                        os.close(write)

    def test_a_stdin_whose_read_raises_blocking_io_error_is_waited_for(self):
        # A stream may say "nothing yet" by raising BlockingIOError instead of returning None: read_all() reads again.
        # No test had one (break test of 4af12f1, O1).
        for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
            with self.subTest(want=want):
                parts = [BlockingIOError(11,"nothing yet"),json.dumps(rows).encode(),b""]
                class Raising(io.BytesIO):
                    def read(self, *size):
                        part = parts.pop(0)
                        if isinstance(part,Exception):
                            raise part
                        return part
                with mock.patch("time.sleep"):
                    self.assertEqual(main([PIN,PIN],Raising(),io.StringIO()),want)
                self.assertEqual(parts,[])

    def test_only_a_read_that_found_nothing_is_waited_for(self):
        # GPT on 40a7a6c: a decoder that raises TypeError was taken for "nothing yet" on a non-blocking stdin. What it
        # could not decode was dropped, and the rest read as the whole: here the rows are clean without it. Its input is
        # refused, as is that of a reader over a text stream (its str raises the same TypeError every time) and of a
        # reader or a pair with a read set on the instance (it may drop what it decoded). Each is read once only.
        import codecs
        read_all = main.__globals__["read_all"]
        rows = json.dumps(good_rows()).encode()
        class Parts(io.BytesIO):  # each read returns the next part; no reader may ask for more than there are
            def __init__(self, *parts):
                super().__init__()
                self.parts, self.fileno = list(parts), lambda: read
            def read(self, *size):
                return self.parts.pop(0)
        class Fails(codecs.StreamReader):  # one part cannot be decoded, and says so with a TypeError
            def decode(self, data, errors="strict"):
                if data==b"\xff":
                    raise TypeError("cannot decode")
                return codecs.utf_8_decode(data,errors)
        class Own(codecs.StreamReader):  # a read of its own, which raises as StreamReader's does, on a name it uses too
            def read(self, *size):
                newdata = self.stream.read()
                return codecs.utf_8_decode(b""+newdata)[0]
        utf8 = codecs.getreader("utf-8")
        def pair(reader):
            return lambda stream: codecs.StreamReaderWriter(stream,reader,codecs.getwriter("utf-8"))
        def shadowed(make, which):
            def made(stream):
                stdin = make(stream)
                own = which(stdin).read
                which(stdin).read = lambda *args: own(*args)
                return stdin
            return made
        read, write = os.pipe()
        if os.name!="nt":
            os.set_blocking(read,False)  # what the tool looked at: a descriptor that may have nothing yet
        try:
            for label,make in [("a codecs reader",utf8),("a pair",pair(utf8)),("a decoder that can fail",Fails)]:
                with self.subTest(waited_for=label), mock.patch("time.sleep"):
                    stream = Parts(None,rows[:9],None,None,rows[9:],b"",b"")  # its own read reads to the end, then again
                    self.assertEqual(main([PIN,PIN],make(stream),io.StringIO()),0)
                    self.assertEqual(stream.parts,[])
            for label,make,first in [("a decoder's TypeError",Fails,b"\xff"),("a pair's decoder's TypeError",pair(Fails),b"\xff"),
                                     ("a text stream",utf8,"text"),("a read of its own",Own,None),
                                     ("a pair's reader with a read of its own",pair(Own),None),
                                     ("a read set on the reader",shadowed(utf8,lambda reader: reader),None),
                                     ("a read set on the pair",shadowed(pair(utf8),lambda both: both),None),
                                     ("a read set on the pair's reader",shadowed(pair(utf8),lambda both: both.reader),None)]:
                with self.subTest(refused=label), mock.patch("time.sleep"):
                    stream = Parts(first,rows,b"")
                    with self.assertRaises(TypeError):
                        read_all(make(stream))
                    self.assertEqual(stream.parts,[rows,b""])
            # A read that fails before the stream gave it anything, or once the stream ended, did not find nothing yet
            # either: a nothing_yet() that took a missing `newdata` for None, or an empty one, waited for ever, and
            # passed every test (break test of 406c6a6).
            class Broken(Parts):  # its first read raises a TypeError of its own
                def read(self, *size):
                    part = super().read(*size)
                    if isinstance(part,Exception):
                        raise part
                    return part
            class Unfinished(codecs.StreamReader):  # keeps the first byte, and cannot decode it when the stream ends
                asked = 0
                def decode(self, data, errors="strict"):
                    self.asked += 1
                    if self.asked==2:
                        raise TypeError("ends inside a character")
                    return "",0
            for label,make,stream in [("the stream's own TypeError",utf8,Broken(TypeError("its own"),rows,b"")),
                                      ("a decoder's TypeError at the end",Unfinished,Parts(b"\xc3",b"",rows,b""))]:
                with self.subTest(refused=label), mock.patch("time.sleep"):
                    with self.assertRaises(TypeError):
                        read_all(make(stream))
                    self.assertEqual(stream.parts,[rows,b""])
        finally:
            os.close(read)
            os.close(write)
        self.assertIn("so does any other `TypeError` a reader raises, such as its decoder's",
                      TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))

    def test_a_writer_of_the_callers_own_under_a_codecs_writer_is_a_layer(self):
        # A codecs writer hands an attribute it lacks on to its .stream, so layers() read the .buffer of the writer
        # under it and went from the codecs writer straight to the io.FileIO: plain() never saw a writer of the
        # caller's own that names the io.FileIO .buffer, as a text stream names its own, and the report was checked
        # through it, though the README says such a writer is not checked. One that waits for room on
        # BlockingIOError then made main() wait (break test of 4af12f1). A codecs writer's .stream is read first.
        import codecs
        unbuffered, layers = (main.__globals__[name] for name in ("unbuffered","layers"))
        class Mine:  # the caller's writer, naming the io.FileIO as a text stream names its buffer
            def __init__(self, inner):
                self.buffer = inner
            def write(self, data):
                return self.buffer.write(data)
        read, write = os.pipe()
        raw = io.FileIO(write,"w",closefd=False)
        text = io.TextIOWrapper(raw,write_through=True)
        try:
            mine = Mine(raw)
            writer = codecs.getwriter("utf-8")(mine)
            self.assertEqual(layers(writer),[writer,mine,raw])
            self.assertIsNone(unbuffered(writer))
            over = codecs.getwriter("utf-8")(text)  # over a text stream: every layer, and each is plain()
            self.assertEqual(layers(over),[over,text,raw])
            self.assertIs(unbuffered(codecs.getwriter("utf-8")(raw)),raw)
        finally:
            text.close()
            os.close(read)
            os.close(write)

    def test_a_report_the_second_flush_still_writes_is_a_limit_the_readme_states(self):
        # A buffered sys.stdout on a full non-blocking pipe: print() raises BlockingIOError with the report held in the
        # buffer, main() flushes once more, and if the reader made room in between, that flush writes the whole report,
        # while the line and LOST say that it was not written. The README said that at most its start is there (break
        # test of 287d99e: 8 of 42 losses on a busy pipe). A disk that has space again is the same.
        for label,first in [("a pipe that has room again",None),("a disk that has space again",OSError(28,"No space"))]:
            class Once(io.RawIOBase):  # the descriptor takes nothing once, and everything after that
                fail, got = True, b""
                def writable(self):
                    return True
                def write(self, data):
                    if self.fail:
                        self.fail = False
                        if first is not None:
                            raise first
                        return None
                    self.got += bytes(data)
                    return len(data)
            raw = Once()
            with self.subTest(label), mock.patch.object(sys,"stdout",io.TextIOWrapper(io.BufferedWriter(raw))) as out:
                self.assertEqual(main([PIN,PIN],Stdin(json.dumps(good_rows()[1:])),None),2)
                self.assertIs(sys.stdout,out)
                self.assertRegex(main.__globals__["LOST"],r"\A(BlockingIOError|OSError): ")
                self.assertEqual(json.loads(raw.got),{"gaps":["missing correctness"]})
        self.assertIn("the whole report can be there although the line and `LOST` say that it was not written",
                      TOOL.with_name("review_evidence.md").read_text(encoding="utf-8"))

    def test_a_descriptor_that_takes_the_report_in_parts_gets_each_byte_once(self):
        # loud() writes the rest after a short count. In the only tests of that, nothing more was taken after the first
        # part, so a loop that wrote the whole report again, skipped a byte, or tried only once passed every test
        # (break test of 287d99e). A stand-in for a descriptor that takes 7 bytes at a time, and one that then takes
        # nothing more (None, as a non-blocking one, or 0).
        import tempfile
        loud, quiet, own = main.__globals__["loud"], main.__globals__["quiet"], io.FileIO.write
        data = bytes(range(33))
        for label,last,want in [("in parts to the end",...,data),("nothing more, None",None,data[:14]),
                                ("nothing more, 0",0,data[:14])]:
            calls = []
            def parts(raw, view):
                calls.append(len(view))
                if len(calls)>20:
                    raise AssertionError("loud() writes on for ever")
                return own(raw,memoryview(view)[:7]) if last is ... or len(calls)<=2 else last
            class Raw:  # stands for io.FileIO where loud() takes its write
                write = parts
            with self.subTest(label), tempfile.TemporaryFile() as out:
                raw = io.FileIO(out.fileno(),"w",closefd=False)
                with mock.patch.dict(main.__globals__,io=mock.Mock(FileIO=Raw)):
                    checked = loud(raw)
                try:
                    if last is ...:
                        self.assertEqual(raw.write(data),len(data))
                    else:
                        with self.assertRaises(BlockingIOError) as caught:
                            raw.write(data)
                        self.assertEqual(caught.exception.characters_written,14)
                finally:
                    quiet(raw,checked)
                out.seek(0)
                self.assertEqual(out.read(),want)
                self.assertEqual(calls,[33,26,19,12,5] if last is ... else [33,26,19])

    def test_a_failed_stream_of_the_callers_own_leaves_sys_stdout_alone(self):
        # The README: main() keeps the exit status only for sys.stdout itself. Given another stream that fails, it
        # neither flushes nor takes out sys.stdout, also one that could not be flushed, or that has the same buffer: a
        # main() that did passed every test, whose sys.stdout could always be flushed (break test of 287d99e).
        class Gone(io.RawIOBase):
            broken = True
            def writable(self):
                return True
            def write(self, data):
                if self.broken:
                    raise BrokenPipeError(32,"Broken pipe")
                return len(data)
        gone = Gone()
        shared = io.BufferedWriter(gone)
        over = io.TextIOWrapper(shared)
        for label,given,own in [("a stream of its own",DeadPipe(),DeadPipe()),("the same buffer",io.TextIOWrapper(shared),over)]:
            with self.subTest(label), mock.patch.object(sys,"stdout",own), mock.patch.object(sys,"stderr",own):
                self.assertEqual(self.run_main([PIN,PIN],good_rows(),given)[0],0)
                self.assertEqual((sys.stdout,sys.stderr,own.closed),(own,own,False))
        gone.broken = False
        over.close()

    @unittest.skipIf(os.name=="nt","O_NONBLOCK on a pipe is POSIX")
    def test_a_codecs_reader_over_a_stdin_that_turns_non_blocking_and_back_is_waited_for(self):
        import codecs
        # blocking at first; non-blocking from the second read on; blocking again once a later read has found nothing
        for data,want in [(json.dumps(good_rows()).encode(),0),(json.dumps(good_rows()[1:]).encode(),2)]:
            with self.subTest(want=want):
                read, write = os.pipe()
                os.write(write,data[:30])
                class Switching(io.RawIOBase):
                    calls = 0
                    def readable(self):
                        return True
                    def fileno(self):
                        return read
                    def read(self, *size):
                        self.calls += 1
                        if self.calls==1:
                            os.set_blocking(read,False)
                        elif self.calls==4:
                            os.set_blocking(read,True)
                            os.write(write,data[30:])
                            os.close(write)
                            return None  # it looked before the rest came
                        try:
                            return os.read(read,65536)
                        except BlockingIOError:
                            return None
                binary = Switching()
                try:
                    with mock.patch("time.sleep"):
                        self.assertEqual(main([PIN,PIN],codecs.getreader("utf-8")(binary),io.StringIO()),want)
                    self.assertGreaterEqual(binary.calls,6)
                finally:
                    os.close(read)
                    if binary.calls<4:
                        os.close(write)

    def test_a_closed_stdin_is_refused_with_a_message(self):
        # With descriptor 0 closed the interpreter sets sys.stdin to None, which raised AttributeError with a traceback
        # (break test of ca59bef).
        with self.assertRaises(SystemExit) as stop:
            main([PIN,PIN],None,io.StringIO())
        self.assertIn("stdin is closed",str(stop.exception.code))
        if os.name!="nt":
            done = subprocess.run(["sh","-c",'exec "$0" "$@" <&-',sys.executable,str(TOOL),PIN,PIN],capture_output=True)
            self.assertEqual((done.returncode,done.stdout),(1,b""))
            self.assertIn(b"stdin is closed",done.stderr)
            self.assertNotIn(b"Traceback",done.stderr)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_a_broken_pipe_on_the_command_line_keeps_the_exit_status(self):
        # Buffered stdout is the case that failed (the interpreter's final flush of what could not be written
        # turned the exit into 120); PYTHONUNBUFFERED set by the caller would hide it, so both are run.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                with self.subTest(stdout=buffering,want=want):
                    read, write = os.pipe()
                    os.close(read)  # the reader is gone before the report is written
                    try:
                        done = subprocess.run([sys.executable,str(TOOL),PIN,PIN],input=json.dumps(rows).encode(),
                                              stdout=write,stderr=subprocess.PIPE,env=env)
                    finally:
                        os.close(write)
                    self.assertEqual((done.returncode,done.stderr),(want,b""))

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_a_refusal_keeps_exit_status_1_when_stderr_cannot_take_its_message(self):
        # The interpreter writes a refusal's message after main() has returned; on a pipe whose reader is gone it stayed
        # in buffered stderr, and the final flush turned exit 1 into 120 (break test of ca59bef). Alone, and with stdout
        # on the same pipe (`2>&1`); stderr closed or detached before the tool runs too.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for argv,data in [([PIN],b"[]"),([PIN,PIN],b"not json"),([PIN,PIN],b"{}")]:
                for same in (False,True):
                    with self.subTest(stdout=buffering,argv=len(argv),data=data,same_pipe=same):
                        read, write = os.pipe()
                        os.close(read)
                        try:
                            done = subprocess.run([sys.executable,str(TOOL),*argv],input=data,
                                                  stdout=write if same else subprocess.PIPE,stderr=write,env=env)
                        finally:
                            os.close(write)
                        self.assertEqual((done.returncode,done.stdout),(1,None if same else b""))
                for close in ("sys.stderr.close()","_kept=sys.stderr.detach()"):
                    with self.subTest(stdout=buffering,argv=len(argv),data=data,stderr=close):
                        call = ("import runpy,sys;"+close+";sys.argv=sys.argv[1:];"
                                "runpy.run_path(sys.argv[0],run_name='__main__')")
                        done = subprocess.run([sys.executable,"-c",call,str(TOOL),*argv],input=data,capture_output=True,
                                              env=env)
                        self.assertEqual((done.returncode,done.stdout),(1,b""))
            # a detached stderr failed the final flush on a clean or gapped run as well
            for rows,want in [(good_rows(),0),(good_rows()[1:],2)]:
                with self.subTest(stdout=buffering,want=want,stderr="detached"):
                    call = ("import runpy,sys;_kept=sys.stderr.detach();sys.argv=sys.argv[1:];"
                            "runpy.run_path(sys.argv[0],run_name='__main__')")
                    done = subprocess.run([sys.executable,"-c",call,str(TOOL),PIN,PIN],input=json.dumps(rows).encode(),
                                          capture_output=True,env=env)
                    self.assertEqual(done.returncode,want)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_one_stream_that_is_both_stdout_and_stderr_keeps_the_exit_status(self):
        # A launcher that sets sys.stderr = sys.stdout (or the reverse) left the failed stream under the other name,
        # so the final flush turned exit 1 into 120 (Codex on 8684351). Refusals, a clean run and a gapped one, with the
        # one stream on a pipe whose reader is gone, buffered and unbuffered.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        cases = [([PIN],b"[]",1),([PIN,PIN],b"not json",1),([PIN,PIN],json.dumps(good_rows()).encode(),0),
                 ([PIN,PIN],json.dumps(good_rows()[1:]).encode(),2)]
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for alias,fd in [("sys.stderr=sys.stdout","stdout"),("sys.stdout=sys.stderr","stderr")]:
                for argv,data,want in cases:
                    with self.subTest(stdout=buffering,alias=alias,argv=len(argv),want=want):
                        read, write = os.pipe()
                        os.close(read)
                        streams = dict(stdout=write,stderr=subprocess.DEVNULL) if fd=="stdout" else dict(
                            stdout=subprocess.DEVNULL,stderr=write)
                        call = ("import runpy,sys;"+alias+";sys.argv=sys.argv[1:];"
                                "runpy.run_path(sys.argv[0],run_name='__main__')")
                        try:
                            done = subprocess.run([sys.executable,"-c",call,str(TOOL),*argv],input=data,env=env,
                                                  **streams)
                        finally:
                            os.close(write)
                        self.assertEqual(done.returncode,want)

    @unittest.skipIf(os.name=="nt","a pipe whose reader is gone raises EPIPE on POSIX only")
    def test_two_objects_over_one_buffer_keep_the_exit_status(self):
        # sys.stderr's buffer set as sys.stdout (a stdout that takes only bytes), or a text stream over it, with stderr
        # on a pipe whose reader is gone: a refusal's message stayed in the one buffer, the atexit flush took out only
        # sys.stderr, and the final flush of sys.stdout failed on the message and turned exit 1 into 120 (break test
        # of 4bfc168). The reverse too, with the launcher keeping its stderr so that nothing closes the buffer.
        base = {k:v for k,v in os.environ.items() if k!="PYTHONUNBUFFERED"}
        cases = [([PIN],b"[]",1),([PIN,PIN],b"not json",1),([PIN,PIN],json.dumps(good_rows()).encode(),0),
                 ([PIN,PIN],json.dumps(good_rows()[1:]).encode(),2)]
        for buffering,env in [("buffered",base),("unbuffered",dict(base,PYTHONUNBUFFERED="1"))]:
            for alias,fd in [("sys.stdout=sys.stderr.buffer","stderr"),
                             ("sys.stdout=io.TextIOWrapper(sys.stderr.buffer)","stderr"),
                             ("_kept=sys.stderr=io.TextIOWrapper(sys.stdout.buffer)","stdout")]:
                for argv,data,want in cases:
                    with self.subTest(stdout=buffering,alias=alias,argv=len(argv),want=want):
                        read, write = os.pipe()
                        os.close(read)
                        streams = dict(stdout=write,stderr=subprocess.DEVNULL) if fd=="stdout" else dict(
                            stdout=subprocess.DEVNULL,stderr=write)
                        call = ("import io,runpy,sys;"+alias+";sys.argv=sys.argv[1:];"
                                "runpy.run_path(sys.argv[0],run_name='__main__')")
                        try:
                            done = subprocess.run([sys.executable,"-c",call,str(TOOL),*argv],input=data,env=env,
                                                  **streams)
                        finally:
                            os.close(write)
                        self.assertEqual(done.returncode,want)
        readme = TOOL.with_name("review_evidence.md").read_text(encoding="utf-8")
        self.assertIn("also two objects over one buffer",readme)


if __name__ == "__main__":
    unittest.main(verbosity=2)
