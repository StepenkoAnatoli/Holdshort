import unittest
if __package__:
    from .review_evidence import CHECKS,gaps
else:
    from review_evidence import CHECKS,gaps


class Record(unittest.TestCase):
    def test_missing_and_stale(self):
        pin="a"*40
        rows=[dict(sha=pin,check=k,reviewer=k,passed=True,evidence="test log") for k in CHECKS]
        self.assertEqual(gaps(pin,pin,rows),[])
        self.assertEqual(gaps(pin,"b"*40,rows),["SUPERSEDED"])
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
                         ("reviewer",v,"correctness missing reviewer") for v in (None,""," ",5)]:
            self.assertEqual(gaps(pin,pin,[dict(rows[0],**{k:v})]+rows[1:]),[want])
        with self.assertRaises(ValueError):
            gaps(pin,pin,rows+[dict(rows[0],check="style")])
        for bad in ("A"*40,"a"*7,"a"*40+"\n",""):
            with self.assertRaises(ValueError):
                gaps(bad,bad,rows)
            with self.assertRaises(ValueError):  # the same commit spelled otherwise is not SUPERSEDED
                gaps(pin,bad,rows)
            with self.assertRaises(ValueError):  # a malformed PIN is refused on its own (Codex on 7237b79, P3)
                gaps(bad,pin,rows)


if __name__ == "__main__":
    unittest.main(verbosity=2)
