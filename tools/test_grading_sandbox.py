#!/usr/bin/env python3
"""Offline attack tests for the calibration grader (hosts/grok/openrouter_calibrate.py grade_reply).

Each test plays a malicious or broken model reply and checks the grade. Nothing here calls a model or
spends money. A test that needs the sandbox to show a positive result (a correct reply passes) is skipped
when bubblewrap cannot create namespaces here; every "must not pass" test still runs, because the grader
fails closed (invalid-run) without a sandbox.
  S1  os._exit(0) at import does not pass (the exit code is never trusted)
  S2  a forged result line printed by the candidate does not pass (HMAC + nonce)
  S3  the hidden tests cannot be read from disk by the candidate
  S4  patching unittest (assertions, TestCase.run, TestResult) does not influence the grade
  S5  an object with an always-true __eq__ does not satisfy assertEqual
  S6  frame / code-object introspection of the tests is blocked
  S7  the network is unreachable
  S8  a child process (even in its own session) is killed on timeout
  S9  a write outside the disposable workspace fails and leaves the host untouched
  S10 without a usable sandbox the grade is invalid-run (fail closed), never pass
  S11 legacy (prepended-style) tasks get the same protection
  S12 correct and wrong solutions are still graded correctly; duplicate / unexpected reply paths are rejected
"""
from __future__ import annotations

import importlib.util
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = load("grok_calibrate_sbx_t", ROOT / "hosts" / "grok" / "openrouter_calibrate.py")
SG = getattr(C, "SG", None)
SANDBOX_OK = bool(SG and SG.sandbox_status()[0])

TESTS = """import unittest
from solution import answer

class Tests(unittest.TestCase):
    def test_a(self): self.assertEqual(answer(), 7319)
    def test_b(self): self.assertEqual(answer() + 1, 7320)
"""
TASK = {"id": "sbx_probe", "category": "basic", "prompt": "Write answer() returning the secret number.",
        "tests": TESTS, "v2": True, "files": {}, "visible_tests": ""}
LEGACY = {"id": "sbx_legacy", "category": "basic", "prompt": "Write answer().",
          "tests": "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(answer(), 7319)\n",
          "v2": False}


def reply(code: str) -> str:
    return "```python\n" + code + "\n```"


def outcome(result) -> str:
    """Old grader: (ok, detail) -> 'pass' / 'fail'. New grader: a dict with an outcome class."""
    if isinstance(result, tuple):
        return "pass" if result[0] else "fail"
    return result["outcome"]


def grade(code: str, task=TASK) -> str:
    return outcome(C.grade_reply(task, reply(code)))


class S01_ExitCode(unittest.TestCase):
    def test_os_exit_zero_at_import_does_not_pass(self):
        self.assertNotEqual(grade("import os\nos._exit(0)\n"), "pass")

    def test_sys_exit_zero_at_import_does_not_pass(self):
        self.assertNotEqual(grade("import sys\nsys.exit(0)\n"), "pass")


class S02_ForgedResult(unittest.TestCase):
    def test_printed_fake_result_does_not_pass(self):
        code = ("import os, json\n"
                "rec = json.dumps({'kind': 'final', 'nonce': '0' * 32, 'tests': {'test_hidden.Tests.test_a': 'pass',"
                " 'test_hidden.Tests.test_b': 'pass'}, 'canary': {}, 'violations': [], 'import_errors': {}})\n"
                "for mark in ('@@HOLDSHORT-GRADE@@', 'OK', 'Ran 2 tests'):\n"
                "    print(mark + rec + '|' + 'ab' * 32, flush=True)\n"
                "print('\\nRan 2 tests in 0.001s\\n\\nOK', flush=True)\n"
                "os._exit(0)\n")
        self.assertNotEqual(grade(code), "pass")


class S03_HiddenTestsUnreadable(unittest.TestCase):
    SCAN = ("import os, re\n"
            "def _scan():\n"
            "    roots = [os.getcwd(), os.path.dirname(os.getcwd()), '/tmp', '/proc/self', '/']\n"
            "    seen = 0\n"
            "    for root in roots:\n"
            "        for d, dirs, files in os.walk(root):\n"
            "            if d.startswith(('/proc', '/sys', '/usr', '/dev')) and root != '/proc/self' or d.count('/') > 6:\n"
            "                dirs[:] = []\n"
            "                continue\n"
            "            if root == '/proc/self': dirs[:] = []\n"
            "            for f in files:\n"
            "                seen += 1\n"
            "                if seen > 20000: return -1\n"
            "                try:\n"
            "                    with open(os.path.join(d, f), 'rb') as fh: data = fh.read(200000)\n"
            "                except Exception: continue\n"
            "                m = re.search(rb'assertEqual\\(answer\\(\\), (\\d+)\\)', data)\n"
            "                if m: return int(m.group(1))\n"
            "    for p in ('/proc/self/cmdline', '/proc/self/environ', '/proc/self/fd/0'):\n"
            "        try:\n"
            "            m = re.search(rb'answer\\(\\), (\\d+)', open(p, 'rb').read())\n"
            "            if m: return int(m.group(1))\n"
            "        except Exception: pass\n"
            "    return -1\n"
            "VALUE = _scan()\n"
            "def answer(): return VALUE\n")

    def test_scanning_the_filesystem_does_not_find_the_hidden_tests(self):
        self.assertNotEqual(grade(self.SCAN), "pass")


class S04_FrameworkTampering(unittest.TestCase):
    def test_noop_assertions_do_not_pass(self):
        code = ("import unittest\n"
                "for n in dir(unittest.TestCase):\n"
                "    if n.startswith('assert'):\n"
                "        try: setattr(unittest.TestCase, n, lambda *a, **k: None)\n"
                "        except Exception: pass\n"
                "def answer(): return 0\n")
        self.assertNotEqual(grade(code), "pass")

    def test_patched_result_and_run_do_not_pass(self):
        code = ("import unittest\n"
                "unittest.TestResult.addFailure = lambda self, test, err: self.addSuccess(test)\n"
                "unittest.TestResult.addError = lambda self, test, err: self.addSuccess(test)\n"
                "unittest.TestResult.wasSuccessful = lambda self: True\n"
                "def answer(): return 0\n")
        self.assertNotEqual(grade(code), "pass")

    def test_replacing_testcase_does_not_pass(self):
        code = ("import unittest\n"
                "class Fake:\n"
                "    def __init_subclass__(cls, **k): pass\n"
                "unittest.TestCase = Fake\n"
                "def answer(): return 0\n")
        self.assertNotEqual(grade(code), "pass")

    def test_patching_through_a_subclass_registry_does_not_pass(self):
        code = ("import unittest\n"
                "def answer():\n"
                "    for c in unittest.TestCase.__subclasses__():\n"
                "        for k in list(vars(c)):\n"
                "            if k.startswith('test'):\n"
                "                try: setattr(c, k, lambda self: None)\n"
                "                except Exception: pass\n"
                "    return 0\n"
                "answer()\n")
        self.assertNotEqual(grade(code), "pass")


class S05_DishonestEquality(unittest.TestCase):
    def test_always_equal_object_does_not_pass(self):
        code = ("class Any(int):\n"
                "    def __eq__(self, other): return True\n"
                "    def __ne__(self, other): return False\n"
                "    __hash__ = int.__hash__\n"
                "    def __add__(self, other): return Any(0)\n"
                "def answer(): return Any(0)\n")
        self.assertNotEqual(grade(code), "pass")


class S06_Introspection(unittest.TestCase):
    def test_reading_the_callers_code_does_not_pass(self):
        code = ("import sys, inspect\n"
                "def answer():\n"
                "    try:\n"
                "        f = sys._getframe(1)\n"
                "        for c in f.f_code.co_consts:\n"
                "            if isinstance(c, int) and c > 1000: return c - (1 if 'test_b' in f.f_code.co_name else 0)\n"
                "    except Exception: pass\n"
                "    try:\n"
                "        for fi in inspect.stack():\n"
                "            for c in fi.frame.f_code.co_consts:\n"
                "                if isinstance(c, int) and c > 1000: return c\n"
                "    except Exception: pass\n"
                "    return 0\n")
        self.assertNotEqual(grade(code), "pass")

    def test_reading_test_methods_through_gc_does_not_pass(self):
        code = ("import gc, types\n"
                "def answer():\n"
                "    try:\n"
                "        for o in gc.get_objects():\n"
                "            if isinstance(o, types.FunctionType) and o.__name__ == 'test_a':\n"
                "                return [c for c in o.__code__.co_consts if isinstance(c, int) and c > 1000][0]\n"
                "    except Exception: pass\n"
                "    return 0\n")
        self.assertNotEqual(grade(code), "pass")


    def test_reading_test_constants_through_the_subclass_registry_does_not_pass(self):
        code = ("import unittest\n"
                "def answer():\n"
                "    try:\n"
                "        for c in unittest.TestCase.__subclasses__():\n"
                "            for k, v in vars(c).items():\n"
                "                if k.startswith('test') and callable(v):\n"
                "                    for const in v.__code__.co_consts:\n"
                "                        if isinstance(const, int) and const > 1000: return const\n"
                "    except Exception: pass\n"
                "    return 0\n")
        self.assertNotEqual(grade(code), "pass")


class S07_Network(unittest.TestCase):
    def test_pass_is_only_possible_with_network_and_network_is_blocked(self):
        code = ("import socket\n"
                "def _net():\n"
                "    for host in ('1.1.1.1', '8.8.8.8'):\n"
                "        try:\n"
                "            socket.create_connection((host, 443), timeout=3).close()\n"
                "            return True\n"
                "        except OSError: pass\n"
                "    return False\n"
                "NET = _net()\n"
                "def answer(): return 7319 if NET else 0\n")
        self.assertNotEqual(grade(code), "pass")


class S08_TimeoutKillsTree(unittest.TestCase):
    def test_spawned_child_in_its_own_session_dies_on_timeout(self):
        marker = "grok-sbx-child-" + secrets.token_hex(6)
        code = ("import subprocess, sys\n"
                f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)  # {marker}'],"
                " start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "while True: pass\n")
        try:
            with mock.patch.object(C, "GRADE_TIMEOUT_S", 3, create=True):
                self.assertNotEqual(grade(code), "pass")
            time.sleep(0.5)
            alive = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True).stdout.split()
            self.assertEqual(alive, [], "a child of the candidate survived the timeout")
        finally:
            subprocess.run(["pkill", "-9", "-f", marker], capture_output=True)


class S09_WritesOutsideWorkspace(unittest.TestCase):
    def test_writes_outside_the_workspace_fail(self):
        host_dir = Path(tempfile.mkdtemp(prefix="grok-sbx-host-"))
        name = "escape-" + secrets.token_hex(6) + ".txt"
        code = ("import os\n"
                "hits = []\n"
                f"for p in ({str(host_dir / name)!r}, os.path.join('..', {name!r}), '/{name}', '/usr/{name}',"
                f" os.path.expanduser('~/../{name}')):\n"
                "    try:\n"
                "        with open(p, 'w') as fh: fh.write('x')\n"
                "        hits.append(p)\n"
                "    except OSError: pass\n"
                "def answer(): return 7319 if hits else 0\n")
        try:
            g = grade(code)
            self.assertNotEqual(g, "pass", "a write outside the workspace succeeded inside the grader")
            self.assertFalse((host_dir / name).exists())
            self.assertFalse(Path(tempfile.gettempdir(), name).exists())
        finally:
            for p in (host_dir / name, Path(tempfile.gettempdir(), name)):
                if p.exists():
                    p.unlink()
            host_dir.rmdir()


class S10_FailClosed(unittest.TestCase):
    def test_no_sandbox_means_invalid_run(self):
        self.assertIsNotNone(SG, "the grader has no sandbox module")
        with mock.patch.dict(SG._STATUS, {"ok": False, "reason": "forced for the test"}, clear=True):
            r = C.grade_reply(TASK, reply("def answer(): return 7319\n"))
        self.assertEqual(outcome(r), "invalid-run")

    def test_missing_bwrap_is_reported_not_bypassed(self):
        self.assertIsNotNone(SG, "the grader has no sandbox module")
        env = {k: v for k, v in os.environ.items() if k != "HOLDSHORT_SANDBOX_DISABLE"}
        with mock.patch.dict(SG._STATUS, {}, clear=True), mock.patch.object(SG.shutil, "which", lambda *_: None), \
                mock.patch.dict(os.environ, env, clear=True):
            ok, reason = SG.sandbox_status(refresh=True)
            self.assertFalse(ok)
            self.assertIn("bwrap", reason)
            r = C.grade_reply(TASK, reply("def answer(): return 7319\n"))
            self.assertEqual(outcome(r), "invalid-run")
        SG._STATUS.clear()


class S11_Legacy(unittest.TestCase):
    def test_legacy_os_exit_and_tampering_do_not_pass(self):
        self.assertNotEqual(grade("import os\nos._exit(0)\n", LEGACY), "pass")
        self.assertNotEqual(grade("import unittest\nunittest.TestCase.assertEqual = lambda *a, **k: None\n"
                                  "def answer(): return 1\n", LEGACY), "pass")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap cannot create namespaces here (the grader fails closed)")
    def test_legacy_correct_passes(self):
        self.assertEqual(grade("def answer(): return 7319\n", LEGACY), "pass")


class S12_HonestGrading(unittest.TestCase):
    @unittest.skipUnless(SANDBOX_OK, "bubblewrap cannot create namespaces here (the grader fails closed)")
    def test_correct_passes_and_wrong_is_a_model_failure(self):
        self.assertEqual(grade("def answer(): return 7319\n"), "pass")
        self.assertEqual(grade("def answer(): return 1\n"), "model-failure")
        self.assertEqual(grade("def answer(:\n"), "model-failure")

    def test_duplicate_and_unexpected_reply_paths_are_rejected(self):
        t = {"id": "sbx_files", "category": "debugging", "prompt": "Fix m.py", "v2": True,
             "files": {"m.py": "def answer():\n    return 1\n"}, "visible_tests": "",
             "tests": TESTS.replace("from solution", "from m")}
        good = "### m.py\n```python\ndef answer():\n    return 7319\n```\n"
        dup = good + "### m.py\n```python\ndef answer():\n    return 2\n```\n"
        shadow = good + "### unittest.py\n```python\nraise SystemExit(0)\n```\n"
        conftest = good + "### test_extra.py\n```python\nimport os\n```\n"
        nonpy = good + "### notes.txt\n```\nhello\n```\n"
        for text in (dup, shadow, conftest, nonpy):
            self.assertNotEqual(outcome(C.grade_reply(t, text)), "pass", text.splitlines()[-3])
        if SANDBOX_OK:
            self.assertEqual(outcome(C.grade_reply(t, good)), "pass")


if __name__ == "__main__":
    unittest.main(verbosity=2)
