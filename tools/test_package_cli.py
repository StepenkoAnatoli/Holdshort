"""Source-only checks must never pass against the installed wheel's missing files."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import package_cli

ROOT = Path(__file__).resolve().parents[1]


class CheckoutCommands(unittest.TestCase):
    def test_empty_directory_is_refused_without_running_a_check(self):
        with tempfile.TemporaryDirectory() as td, patch.object(package_cli.subprocess, "call") as call:
            for command in (package_cli.validate_skills, package_cli.regression):
                with self.subTest(command=command.__name__), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(command(["--repo", td]), 2)
                    self.assertIn("source checkout", err.getvalue())
            call.assert_not_called()

    def test_checkout_and_flags_are_passed_as_arguments(self):
        with patch.object(package_cli.subprocess, "call", return_value=7) as call:
            self.assertEqual(package_cli.validate_skills(["--repo", str(ROOT), "--strict"]), 7)
            args, kwargs = call.call_args
            self.assertEqual(args[0][-1], "--strict")
            self.assertEqual(Path(args[0][1]), ROOT / "tools" / "validate_skills.py")
            self.assertEqual(kwargs["cwd"], ROOT)


class DeclaredPython(unittest.TestCase):
    """Break test F4 (2026-12-01): pyproject.toml declared Python >=3.12 while CI's gate-older-toolchain job runs the whole
    gate on 3.10. The floor the package declares is the oldest Python a CI job runs the gate on, so the two cannot drift
    apart again (the workflow is read as text: the gate runs on 3.10, which has no tomllib, and PyYAML is not a dependency)."""

    def test_requires_python_is_the_oldest_python_ci_runs_the_gate_on(self):
        import re
        declared = re.search(r'^requires-python = ">=(\d+)\.(\d+)"$', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)
        self.assertIsNotNone(declared, "pyproject.toml declares requires-python as \">=X.Y\"")
        workflow = (ROOT / ".github" / "workflows" / "regression-gate.yml").read_text(encoding="utf-8")
        jobs = workflow.split("\njobs:\n", 1)[1]
        versions = []
        for block in re.split(r"\n(?=  [A-Za-z0-9_-]+:\n)", jobs):  # one block per job (two-space keys under jobs:)
            if "tools/run_regression.py" in block:
                versions += [tuple(int(n) for n in v) for v in re.findall(r'python-version: "(\d+)\.(\d+)"', block)]
        self.assertGreaterEqual(len(versions), 2, "CI runs the gate on at least two Pythons")
        self.assertEqual(tuple(int(n) for n in declared.groups()), min(versions),
                         "requires-python is the oldest Python a CI job runs the gate on")


if __name__ == "__main__":
    unittest.main(verbosity=2)
