"""Fixtures for tools/check_test_collection.py (GPT round 25 on #187, F3 and F7): each writes a small test module and
asserts what the checker reports for it."""
import importlib.util
import os
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ctc_under_test", os.path.join(HERE, "check_test_collection.py"))
CTC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(CTC)


class Fixtures(unittest.TestCase):
    def problems(self, source):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "fixture_suite.py")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent(source))
            return CTC.problems(path)

    def test_a_name_collected_under_another_class_does_not_count(self):
        # GPT's repro: A.test_same is collected, B.test_same is set to None and never runs
        got = self.problems("""
            import unittest
            class A(unittest.TestCase):
                def test_same(self):
                    pass
            class B(unittest.TestCase):
                def test_same(self):
                    pass
            B.test_same = None
            """)
        self.assertEqual(len(got), 1, got)
        self.assertIn("B.test_same (line 7)", got[0])

    def test_a_definition_a_later_one_replaced_is_refused(self):
        got = self.problems("""
            import unittest
            class A(unittest.TestCase):
                def test_x(self):
                    self.fail("replaced below")
                def test_x(self):
                    pass
            """)
        self.assertEqual(len(got), 1, got)
        self.assertIn("A.test_x (line 4)", got[0])

    def test_a_conditional_definition_that_is_not_collected_is_refused(self):
        got = self.problems("""
            import unittest
            FLAG = False
            class A(unittest.TestCase):
                def test_ok(self):
                    pass
                if FLAG:
                    def test_hidden(self):
                        pass
            """)
        self.assertEqual(len(got), 1, got)
        self.assertIn("A.test_hidden", got[0])

    def test_a_class_nested_in_a_class_is_refused(self):
        got = self.problems("""
            import unittest
            class A(unittest.TestCase):
                def test_ok(self):
                    pass
                class Inner(unittest.TestCase):
                    def test_inner(self):
                        pass
            """)
        self.assertEqual(len(got), 1, got)
        self.assertIn("nested in class A", got[0])

    def test_a_test_nested_in_a_function_or_at_module_level_is_refused(self):
        got = self.problems("""
            import unittest
            def test_module_level():
                pass
            class A(unittest.TestCase):
                def test_ok(self):
                    pass
            def helper():
                def test_nested(self):
                    pass
            """)
        self.assertEqual(len(got), 2, got)
        self.assertIn("module-level function", got[0])
        self.assertIn("nested in function helper", got[1])

    def test_a_test_in_a_match_case_branch_is_located(self):
        # GPT round 26 on #187, F2: ast.Match keeps its branches in .cases, not .body, so a test defined in a match/case
        # branch of a test class was never located: neither checked when made, nor refused when never made
        got = self.problems("""
            import unittest
            MODE = "fast"
            class A(unittest.TestCase):
                match MODE:
                    case "fast":
                        def test_made(self):
                            pass
                    case "slow":
                        def test_never_made(self):
                            pass
                    case _:
                        class Nested(unittest.TestCase):
                            def test_nested(self):
                                pass
            """)
        self.assertEqual(len(got), 2, got)
        self.assertIn("A.test_never_made (line 10)", got[0])
        self.assertIn("nested in class A", got[1])

    def test_inheritance_overrides_decorators_and_a_case_run_by_a_test_are_accepted(self):
        got = self.problems("""
            import unittest
            class Base(unittest.TestCase):
                def test_shared(self):
                    pass
            class Child(Base):
                def test_shared(self):
                    pass
            class Mixin:
                def test_from_mixin(self):
                    pass
            class UsesMixin(Mixin, unittest.TestCase):
                pass
            FLAG = True
            class Cond(unittest.TestCase):
                if FLAG:
                    @unittest.skipIf(True, "skipped, still collected")
                    def test_conditional(self):
                        pass
            def helper():
                class Leak(unittest.TestCase):
                    def test_run_by_the_test(self):
                        pass
                return Leak
            class Runs(unittest.TestCase):
                def test_runs_leak(self):
                    unittest.TextTestRunner(verbosity=0).run(
                        unittest.defaultTestLoader.loadTestsFromTestCase(helper()))
            """)
        self.assertEqual(got, [])


if __name__ == "__main__":
    unittest.main()
