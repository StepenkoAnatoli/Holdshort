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


if __name__ == "__main__":
    unittest.main(verbosity=2)
