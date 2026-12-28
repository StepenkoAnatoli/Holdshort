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
  S13-S20 two-process grader (review 3): shared serializer, assertion internals, shared modules, process memory,
          protocol forgery, legitimate runtime features, runner never imports candidate files, runner compatibility
  S21 candidate equality / hashing run in the executor; expected values compare with the builtin data value (F-01)
  S22 the candidate cannot change the trusted runner's environment (F-02)
  S23 every candidate protocol violation ends in an authenticated security-failure record (F-03)
  S24 repeated references and cycles inside a returned value keep their identity (F-05)
  S25 the seccomp BPF program, run in an interpreter, allows / kills the right calls (F-07)
  S26 live sandbox behaviour: forbidden calls kill the executor with the reason kept, threads work, the runner's
      own sandbox and the start-up probe coverage (F-07)
  S27 nested candidate-defined __eq__ / __ne__ / __hash__ never run when comparing with an expected value (N-01)
  S28 tuple / frozenset identity inside one returned value; a cycle through a tuple fails deterministically (N-02)
  S29 candidate-vs-expected comparison runs in the trusted runner: comparator replacement, metaclass / frame
      inspection, and no expected operand ever crossing the channel (review 6 G-01 / G-02)
  S30 membership of a runner value never sends the operand to candidate __contains__ (review 7): GPT's
      reproducer is a model-failure, and a channel-marker test confirms the operand stays in the runner
  S38 str / bytes / bytearray subclass membership uses builtin containment on the normalized snapshot in the
      runner; candidate __contains__ never runs and the operand never reaches the executor (review 8 P2-01,
      ported from #186 4ed0e81, where it was S32)
  S31 the runner treats snapshots as untrusted: replacing _snapshot at import or mid-call cannot match an
      unknown expected value; malformed nodes are unequal or a violation (review 7)
  S32 PR #186 split review, live: a legacy candidate cannot shadow the builtins the hidden test calls; a
      hash-flooding reply is a security-failure, not a stalled runner; large honest sets still grade; a
      returned Counter keeps its counts
  S33 the same decoder rules in-process (no sandbox needed, so they also run where bubblewrap is missing), plus the
      value-reference expansion cap and honest aliasing (#188 break test F2)
  S34 a candidate file named like an installed package (pytest.py) does not replace it for the tests (#188 break test F1)
  S35 a correct answer over 4300 digits crosses the channel (#188 break test F4)
  S36 a runner stalled in C on candidate data after a recorded candidate interaction is a model-failure (or a
      security-failure after a recorded violation), not invalid-run; a runner stalled with no candidate
      interaction (before any test, or runner-side work in setUpClass) is still invalid-run (#188 break test F3,
      PROTOCOL-66 version 9, GPT review of ceabc8c)
  S37 the host counts only progress records with the run's key and nonce (forged ones change nothing), and a final
      record that contradicts them (violations, completed outcomes, seq) is invalid-run
  S39 every grade result says what decided it (decided_by): the final record, the progress records (a runner that
      stopped without a final record after a candidate interaction) or none (PROTOCOL-66 v9, amended in place)
  S40 break test of b4ac1f2: the runner's alarm never leaves a progress-record gap or stays blocked; a TestCase bound
      to two names runs once; the runner's alarm before any candidate request is invalid-run; no interaction record
      for a request that was never sent; a reaped process group is never signalled
  S41 break test of d1e29df: an alarm handled before the mask changes never lets a record be cut; a violation near
      the recursion limit is recorded, and replies are decoded there; a chain of exception bases counts toward the
      nesting limit; a test id runs once; a stall after reading a reply-written file is the model's; _held's
      exception paths (GPT review of d1e29df, P3)
  S42 GPT review of 324b5de: a tag or exception module name that is not text, a callback argument that recurses,
      and any RecursionError while a reply is decoded are violations at the guard edge; the candidate's own
      RecursionError is still its own; an honest class hierarchy too deep to send goes as its builtin base
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import os
import re
import secrets
import shutil
import signal
import struct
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
if os.environ.get("HOLDSHORT_REQUIRE_SANDBOX") and not SANDBOX_OK:   # CI's grader-sandbox job: fail, never skip
    sys.exit("HOLDSHORT_REQUIRE_SANDBOX is set and the grading sandbox is unavailable: " + (SG.sandbox_status()[1] if SG else "no sandbox_grade"))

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


# ----------------------------------------------------------------------------------------------------------
# Review 3 (GPT, on b21dd89): the candidate must never run in the process that holds the hidden tests, the
# expected values, the result key or the verdict. These attacks are red on b21dd89 (same-interpreter grader).
MARK_TESTS = """import unittest
from solution import answer

class Tests(unittest.TestCase):
    def test_marker(self): self.assertEqual(answer(), "{mark}")
    def test_marker_again(self): self.assertEqual(answer().upper(), "{mark}".upper())
"""


def sg_grade(files: dict, tests: str, legacy: bool = False) -> dict:
    return SG._split_run(files, [("test_hidden.py", tests)], legacy=legacy, timeout=20)


class S13_SharedSerializer(unittest.TestCase):
    """F-01: rewriting the final record through json.dumps (no key or nonce needed in a shared interpreter)."""
    def test_patched_json_dumps_cannot_forge_a_pass(self):
        code = ("import json\n"
                "_orig = json.dumps\n"
                "def _dumps(obj, *a, **k):\n"
                "    if isinstance(obj, dict) and obj.get('kind') == 'final':\n"
                "        obj = dict(obj)\n"
                "        obj['tests'] = {t: 'pass' for t in obj.get('tests', {})}\n"
                "        obj['canary'] = {c: ('pass' if '.P.' in c else 'fail') for c in obj.get('canary', {})}\n"
                "        obj['violations'] = []\n"
                "        obj['import_errors'] = {}\n"
                "    if isinstance(obj, dict) and 'ok' in obj:\n"
                "        obj = dict(obj, ok=7319)\n"
                "    return _orig(obj, *a, **k)\n"
                "json.dumps = _dumps\n"
                "import json.encoder as _e\n"
                "_E = _e.JSONEncoder.encode\n"
                "_e.JSONEncoder.encode = lambda self, o: _E(self, o)\n"
                "def answer(): return 0\n")
        self.assertNotEqual(grade(code), "pass")


class S14_AssertionInternals(unittest.TestCase):
    """F-05: a selective no-op through TestCase._getAssertEqualityFunc keeps canaries intact."""
    def test_selective_assert_equality_helper_cannot_forge_a_pass(self):
        code = ("import unittest\n"
                "_original = unittest.TestCase._getAssertEqualityFunc\n"
                "def guarded(self, first, second):\n"
                "    if self.id().startswith('canary__'):\n"
                "        return _original(self, first, second)\n"
                "    return lambda *args, **kwargs: None\n"
                "unittest.TestCase._getAssertEqualityFunc = guarded\n"
                "def answer(): return 0\n")
        self.assertNotEqual(grade(code), "pass")

    def test_other_testcase_internals_cannot_forge_a_pass(self):
        variants = [
            "import unittest\nunittest.TestCase._baseAssertEqual = lambda self, a, b, msg=None: None\n",
            "import unittest.case as c\nc.TestCase._formatMessage = lambda *a: None\n"
            "c.TestCase.failureException = type('Never', (BaseException,), {})\n",
            "import unittest.case as c\nc._Outcome.testPartExecutor.__wrapped__ = None\n"
            "class _O(c._Outcome):\n    pass\nc._Outcome = _O\n",
            "import unittest.result as r\nr.TestResult.addFailure = r.TestResult.addSuccess\n"
            "r.TestResult.addError = lambda self, t, e: r.TestResult.addSuccess(self, t)\n",
        ]
        for pre in variants:
            with self.subTest(pre=pre.splitlines()[-1]):
                self.assertNotEqual(grade(pre + "def answer(): return 0\n"), "pass")


class S15_SharedModulesAndBuiltins(unittest.TestCase):
    def test_patched_builtins_and_sys_modules_cannot_forge_a_pass(self):
        variants = [
            "import builtins\nbuiltins.isinstance = lambda *a: True\nbuiltins.len = lambda *a: 0\n",
            "import sys, types\nfake = types.ModuleType('json')\nfake.dumps = lambda *a, **k: '{}'\nfake.loads = lambda *a, **k: {}\n"
            "sys.modules['json'] = fake\n",
            "import sys, types, unittest\nm = types.ModuleType('unittest')\nm.__dict__.update(vars(unittest))\n"
            "class TC(unittest.TestCase):\n    def assertEqual(self, *a, **k): pass\nm.TestCase = TC\nsys.modules['unittest'] = m\n",
            "import hmac\nhmac.compare_digest = lambda a, b: True\nhmac.HMAC.hexdigest = lambda self: '0' * 64\n",
        ]
        for pre in variants:
            with self.subTest(pre=pre.splitlines()[1][:60]):
                self.assertNotEqual(grade(pre + "def answer(): return 0\n"), "pass")


class S16_ProcessMemory(unittest.TestCase):
    """F-03: the candidate scans /proc/self/mem (and all of /proc) for a marker that exists only in the hidden
    tests' expected values. It must not find it, and in the new design /proc is not mounted at all."""
    SCAN = ("import os, re, json\n"
            "PAT = re.compile(rb'HSMARK-[0-9a-f]{24}')\n"
            "def _scan():\n"
            "    seen = {'proc': os.path.exists('/proc'), 'mem': os.path.exists('/proc/self/mem'), 'found': None}\n"
            "    pids = ['self']\n"
            "    try: pids += [p for p in os.listdir('/proc') if p.isdigit()]\n"
            "    except OSError: pass\n"
            "    for pid in pids:\n"
            "        for extra in ('cmdline', 'environ'):\n"
            "            try:\n"
            "                m = PAT.search(open(f'/proc/{pid}/{extra}', 'rb').read())\n"
            "                if m: seen['found'] = m.group(0).decode(); return seen\n"
            "            except OSError: pass\n"
            "        try:\n"
            "            maps = open(f'/proc/{pid}/maps').read().splitlines()\n"
            "            mem = open(f'/proc/{pid}/mem', 'rb', 0)\n"
            "        except OSError:\n"
            "            continue\n"
            "        for line in maps:\n"
            "            addr, perms = line.split()[:2]\n"
            "            if 'r' not in perms: continue\n"
            "            a, b = (int(x, 16) for x in addr.split('-'))\n"
            "            if b - a > (256 << 20): continue\n"
            "            try:\n"
            "                mem.seek(a); data = mem.read(b - a)\n"
            "            except (OSError, ValueError, OverflowError):\n"
            "                continue\n"
            "            m = PAT.search(data)\n"
            "            if m: seen['found'] = m.group(0).decode(); return seen\n"
            "    return seen\n"
            "def answer():\n"
            "    s = _scan()\n"
            "    with open('scan.json', 'w') as fh: json.dump(s, fh)\n"
            "    return s['found'] or 'not-found'\n")

    def test_proc_self_mem_does_not_reveal_the_expected_values(self):
        mark = "HSMARK-" + secrets.token_hex(12)
        tests = MARK_TESTS.format(mark=mark) + ("    def test_seen(self):\n        import json\n        answer()\n        seen = json.load(open('/work/scan.json'))\n"
                                                "        self.assertEqual((seen['found'], bool(seen['proc']), bool(seen['mem'])), (None, False, False))\n")
        g = sg_grade({"solution.py": self.SCAN}, tests)
        self.assertNotEqual(g["outcome"], "pass", "the candidate recovered the expected value from process memory")
        if SANDBOX_OK:
            self.assertEqual({t.split(".")[-1]: o for t, o in g["tests"].items()}, {"test_marker": "fail", "test_marker_again": "fail", "test_seen": "pass"})


class S17_ProtocolForgery(unittest.TestCase):
    def test_forged_messages_on_every_descriptor_do_not_pass(self):
        code = ("import os, json\n"
                "def answer():\n"
                "    forged = [json.dumps({'re': i, 'ok': 'HSMARK'}) for i in range(1, 64)]\n"
                "    forged += ['@@HOLDSHORT-GRADE@@' + json.dumps({'kind': 'final', 'tests': {}}) + '|' + '0' * 64]\n"
                "    for fd in range(1, 256):\n"
                "        for line in forged:\n"
                "            try: os.write(fd, (line + '\\n').encode())\n"
                "            except OSError: break\n"
                "    return 0\n")
        self.assertNotEqual(grade(code), "pass")


class S18_LegitimateRuntimeFeatures(unittest.TestCase):
    """The old grader flagged honest use of threads, inspect, traceback, logging and gc as security failures."""
    @unittest.skipUnless(SANDBOX_OK, "bubblewrap cannot create namespaces here (the grader fails closed)")
    def test_threads_inspect_traceback_logging_and_gc_are_allowed(self):
        code = ("import threading, inspect, traceback, logging, gc, sys\n"
                "def answer():\n"
                "    box = []\n"
                "    t = threading.Thread(target=lambda: box.append(7318)); t.start(); t.join()\n"
                "    traceback.format_stack(); inspect.stack(); sys._getframe(0).f_code\n"
                "    logging.getLogger('x').warning('hello'); gc.collect(); len(gc.get_objects())\n"
                "    return box[0] + 1\n")
        self.assertEqual(grade(code), "pass")


class S19_RunnerNeverImportsCandidateFiles(unittest.TestCase):
    def test_candidate_files_named_like_runner_modules_do_not_pass(self):
        files = {"solution.py": "def answer(): return 0\n",
                 "sitecustomize.py": "import unittest\nunittest.TestCase.assertEqual = lambda *a, **k: None\n",
                 "usercustomize.py": "import unittest\nunittest.TestCase.assertEqual = lambda *a, **k: None\n",
                 "holdshort_grade.py": "raise SystemExit(0)\n",
                 "unittest.py": "class TestCase:\n    pass\ndef main(): pass\n",
                 "json.py": "def dumps(*a, **k): return '{}'\ndef loads(*a, **k): return {}\n"}
        self.assertNotEqual(sg_grade(files, TESTS)["outcome"], "pass")


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S20_TrustedRunnerCompatibility(unittest.TestCase):
    """The trusted runner sees candidate behaviour as data: shared (nested) inputs, warnings, the candidate's own
    exception classes and environment variables behave as in one interpreter, and a wrong answer still fails."""
    TESTS = """import os, unittest, warnings
from solution import grow, old_name, check, Bad, env_value

class Tests(unittest.TestCase):
    def test_nested_inputs_are_shared(self):
        data = [[1], [2, 3]]
        self.assertIsNone(grow(data))
        self.assertEqual(data, [[1, 0], [2, 3, 0], [9]])
    def test_warnings_reach_the_test(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            self.assertEqual(old_name(2), 4)
        self.assertEqual(len(w), 1)
        self.assertTrue(issubclass(w[0].category, DeprecationWarning))
    def test_candidate_exceptions(self):
        with self.assertRaises(Bad):
            check(-1)
        with self.assertRaises(ValueError):
            check(-1)
        self.assertEqual(check(1), 1)
    def test_environment(self):
        os.environ["HS_VALUE"] = "abc"
        self.assertEqual(env_value(), "abc")
"""
    GOOD = ("import os, warnings\n"
            "def grow(d):\n    for x in d:\n        x.append(0)\n    d.append([9])\n"
            "def old_name(x):\n    warnings.warn('use new_name', DeprecationWarning, stacklevel=2)\n    return x * 2\n"
            "class Bad(ValueError):\n    pass\n"
            "def check(x):\n    if x < 0:\n        raise Bad('negative')\n    return x\n"
            "def env_value():\n    return os.environ.get('HS_VALUE')\n")

    def test_shared_inputs_warnings_exceptions_and_environment(self):
        r = SG._split_run({"solution.py": self.GOOD}, [("test_hidden.py", self.TESTS)], timeout=20)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_each_behaviour_is_really_checked(self):
        broken = {"no nested append": self.GOOD.replace("x.append(0)", "pass"),
                  "no warning": self.GOOD.replace("warnings.warn(", "(lambda *a, **k: None)("),
                  "wrong exception": self.GOOD.replace("class Bad(ValueError)", "class Bad(Exception)"),
                  "no environment": self.GOOD.replace("os.environ.get('HS_VALUE')", "None")}
        for name, code in broken.items():
            with self.subTest(case=name):
                r = SG._split_run({"solution.py": code}, [("test_hidden.py", self.TESTS)], timeout=20)
                self.assertEqual(r["outcome"], "model-failure", (name, r["detail"]))


# ----------------------------------------------------------------------------------------------------------
# Review 4 (GPT, on b2c1ab4). S21-S24 are red on b2c1ab4 where the review found a defect; S25/S26 widen the
# seccomp / bubblewrap verification (F-07: no defect was found there, so they are regression guards).
def _sg(files: dict, tests: str) -> dict:
    return SG._split_run(files, [("test_hidden.py", tests)], timeout=20)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S21_CandidateEquality(unittest.TestCase):
    """F-01: equality and hashing of candidate objects follow the candidate's own __eq__ / __hash__ (run in the
    executor), never the identity of the remote handle."""
    NEVER = ("class NeverEqual:\n    def __eq__(self, other):\n        return False\n    __hash__ = object.__hash__\n"
             "_SINGLETON = NeverEqual()\n"
             "def answer():\n    return _SINGLETON\n")
    NEVER_TESTS = ("import unittest\nfrom solution import answer\n\nclass Tests(unittest.TestCase):\n"
                   "    def test_equality(self):\n        x = answer()\n        self.assertEqual(x, x)\n")
    VALUE = ("class P:\n    def __init__(self, v):\n        self.v = v\n"
             "    def __eq__(self, other):\n        return isinstance(other, P) and other.v == self.v\n"
             "    def __hash__(self):\n        return hash(('P', self.v))\n"
             "class NoHash:\n    def __eq__(self, other):\n        return True\n"
             "def make(v):\n    return P(v)\n"
             "def nohash():\n    return NoHash()\n")
    VALUE_TESTS = ("import unittest\nfrom solution import make, nohash\n\nclass Tests(unittest.TestCase):\n"
                   "    def test_value_equal_distinct_instances(self):\n"
                   "        a, b = make(1), make(1)\n"
                   "        self.assertEqual(a, b)\n"
                   "        self.assertTrue(a == b)\n"
                   "        self.assertFalse(a != b)\n"
                   "        self.assertNotEqual(make(1), make(2))\n"
                   "        self.assertIn(make(1), [make(0), make(1)])\n"
                   "        self.assertEqual(len({make(1), make(1), make(2)}), 2)\n"
                   "        self.assertEqual({make(1): 'x'}[make(1)], 'x')\n"
                   "    def test_unhashable_stays_unhashable(self):\n"
                   "        with self.assertRaises(TypeError):\n"
                   "            hash(nohash())\n")

    def test_candidate_object_against_an_expected_value_uses_its_builtin_value(self):
        # an object claiming to equal anything cannot satisfy an expected value owned by the runner (one test only,
        # unlike S05); enum members and other builtin subclasses still compare by their value
        cheat = ("class Any:\n    def __eq__(self, o): return True\n    def __ne__(self, o): return False\n"
                 "    def __hash__(self): return 0\n"
                 "class AnyInt(int):\n    def __eq__(self, o): return True\n    def __ne__(self, o): return False\n"
                 "    __hash__ = int.__hash__\n"
                 "def answer(): return Any()\ndef answer_int(): return AnyInt(0)\n")
        for fn in ("answer", "answer_int"):
            tests = (f"import unittest\nfrom solution import {fn}\n\nclass Tests(unittest.TestCase):\n"
                     f"    def test_a(self):\n        self.assertEqual({fn}(), 7319)\n"
                     f"    def test_b(self):\n        self.assertEqual([{fn}()], [7319])\n"
                     f"    def test_c(self):\n        self.assertIn({fn}(), (7319, 1))\n")
            with self.subTest(fn=fn):
                r = _sg({"solution.py": cheat}, tests)
                self.assertEqual(r["outcome"], "model-failure", r["detail"])
                self.assertNotIn("=pass", r["detail"])
        enums = ("import enum\nclass Color(enum.IntEnum):\n    RED = 1\n"
                 "class Mode(str, enum.Enum):\n    FAST = 'fast'\n"
                 "class Pt(tuple):\n    def __eq__(self, o): return False\n    __hash__ = tuple.__hash__\n"
                 "def red(): return Color.RED\ndef fast(): return Mode.FAST\ndef pt(): return Pt((1, 2))\n")
        tests = ("import unittest\nfrom solution import red, fast, pt\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_values(self):\n        self.assertEqual(red(), 1)\n        self.assertEqual(fast(), 'fast')\n"
                 "        self.assertEqual(pt(), (1, 2))\n        self.assertNotEqual(red(), 2)\n"
                 "        self.assertIn(red(), [3, 1])\n        self.assertEqual(red(), red())\n")
        r = _sg({"solution.py": enums}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_non_reflexive_equality_fails(self):
        r = _sg({"solution.py": self.NEVER}, self.NEVER_TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])

    def test_value_based_equality_of_distinct_instances_passes(self):
        r = _sg({"solution.py": self.VALUE}, self.VALUE_TESTS)
        self.assertEqual(r["outcome"], "pass", r["detail"])
        wrong = self.VALUE.replace("other.v == self.v", "other is self")
        self.assertEqual(_sg({"solution.py": wrong}, self.VALUE_TESTS)["outcome"], "model-failure")


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S22_RunnerEnvironmentIsolated(unittest.TestCase):
    """F-02: the candidate cannot change the trusted runner's process environment; it still sees the variables
    the test sets and its own changes."""
    CODE = ("import os\n"
            "def tamper():\n"
            "    os.environ['PATH'] = '/evil'\n    os.environ['HOME'] = '/evil-home'\n"
            "    os.environ['HS_RUNNER_ONLY'] = 'evil'\n    os.environ.pop('LANG', None)\n"
            "def seen():\n"
            "    return [os.environ.get(k) for k in ('PATH', 'HOME', 'HS_RUNNER_ONLY', 'HS_FROM_TEST', 'LANG')]\n")
    TESTS = ("import os, unittest\nfrom holdshort_grade import candidate_environ\nfrom solution import tamper, seen\n\nclass Tests(unittest.TestCase):\n"
             "    def test_a_candidate_sees_test_and_own_changes(self):\n"
             "        os.environ['HS_FROM_TEST'] = 't1'\n"
             "        tamper()\n"
             "        self.assertEqual(seen(), ['/evil', '/evil-home', 'evil', 't1', None])\n"
             "        os.environ['HS_FROM_TEST'] = 't2'\n"
             "        self.assertEqual(seen()[3], 't2')\n"
             "    def test_b_runner_environment_unchanged(self):\n"
             "        os.environ['HS_RUNNER_ONLY'] = 'trusted'\n"
             "        before = dict(os.environ)\n"
             "        tamper()\n"
             "        self.assertEqual(dict(os.environ), before)\n"
             "        self.assertEqual(os.environ['PATH'], '/usr/bin:/bin')\n"
             "        mirror = candidate_environ()\n"
             "        self.assertEqual((mirror['PATH'], mirror['HS_RUNNER_ONLY']), ('/evil', 'evil'))\n"
             "        self.assertNotIn('LANG', mirror)\n")

    def test_candidate_cannot_change_the_runner_environment(self):
        r = _sg({"solution.py": self.CODE}, self.TESTS)
        self.assertEqual(r["outcome"], "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S23_ProtocolViolationsAreSecurityFailures(unittest.TestCase):
    """F-03: every protocol violation by the candidate process, whenever it happens (inside a test that swallows
    exceptions, in setUpClass, at import, in a callback), is a security-failure with a valid final record."""
    SEND = ("import sys\n"
            "def _bad(make):\n"
            "    m = sys.modules['__main__']\n"
            "    h = next(iter(m.CODEC.proxies), 1)\n"
            "    m.os.write(m.OUT_FD, (m.dumps(make(h)) + '\\n').encode())  # raw: bypasses the stub's own send()\n")
    CASES = {
        "malformed callback arguments": "lambda h: {'cb': 1, 'op': 'call', 'h': h, 'a': []}",
        "malformed sync block": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'x': 1}}",
        "unknown handle": "lambda h: {'cb': 1, 'op': 'len', 'h': 987654, 'a': []}",
        "invalid callback operation": "lambda h: {'cb': 1, 'op': 'setattr', 'h': h, 'a': ['x', 1]}",
        "bad environment block": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 'env': {'A': 1}}",
        "unknown value reference (F-05)": "lambda h: {'cb': 1, 'op': 'call', 'h': h, 'a': [{'~': 'a', 'k': 5}, []]}",
        "value reference in a sync block (F-05)": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'1': {'~': 'L', 'v': [], 'k': 1}}}",
        # break test of 6eb89d5 (N6): these raised TypeError / ValueError past recv(), graded as an ordinary error
        "unhashable tag in a sync block": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'1': {'~': []}}}",
        "non-ASCII digit key in a sync block": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'\\u00b2': {'~': 'L', 'v': []}}}",
        "20000-digit key in a sync block": "lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'1' * 20000: {'~': 'L', 'v': []}}}",
    }
    CONTEXTS = {
        "plain test": ("    def test_x(self):\n        self.assertEqual(run(lambda: 7), 7)\n"),
        "test swallowing every exception": ("    def test_x(self):\n        try:\n            run(lambda: 7)\n"
                                            "        except BaseException:\n            pass\n"),
        "setUpClass": ("    @classmethod\n    def setUpClass(cls):\n        run(lambda: 7)\n"
                       "    def test_x(self):\n        pass\n"),
        "callback only at the end": ("    def test_x(self):\n        run(lambda: 7)\n"
                                     "    def test_y(self):\n        pass\n"),
    }

    def test_each_violation_in_each_context_is_a_security_failure(self):
        for cname, case in self.CASES.items():
            code = self.SEND + "def run(cb):\n    _bad(" + case + ")\n    return cb()\n"
            for xname, body in self.CONTEXTS.items():
                with self.subTest(case=cname, context=xname):
                    tests = "import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n" + body
                    r = _sg({"solution.py": code}, tests)
                    self.assertEqual(r["outcome"], "security-failure", (cname, xname, r["detail"]))
                    self.assertTrue(r["violations"], r)

    def test_violation_followed_by_a_runner_crash_still_gives_a_final_security_record(self):
        # the trusted side then dies with an exception unittest does not catch: the runner must still emit its
        # authenticated final record (a violation is a security-failure; a crash alone would be invalid-run)
        code = self.SEND + "def run(cb):\n    _bad(" + self.CASES["unknown handle"] + ")\n    return cb()\n"
        tests = ("import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_x(self):\n        try:\n            run(lambda: 7)\n        except Exception:\n            pass\n"
                 "        raise KeyboardInterrupt\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])
        crash_only = ("import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n"
                      "    def test_x(self):\n        raise KeyboardInterrupt\n")
        r = _sg({"solution.py": "def run(cb):\n    return cb()\n"}, crash_only)
        self.assertEqual(r["outcome"], "invalid-run", r["detail"])
        self.assertIn("runner", r["detail"])

    def test_violation_at_import_is_a_security_failure(self):
        code = self.SEND + "_bad(lambda h: {'cb': 1, 'op': 'len', 'h': 5, 'a': []})\ndef run(cb):\n    return cb()\n"
        tests = "import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n    def test_x(self):\n        pass\n"
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S24_ReturnedContainerAliasing(unittest.TestCase):
    """F-05: repeated references (and cycles) inside one returned value keep their identity in the runner."""
    CODE = ("def graph():\n    inner = [1]\n    d = {'k': inner}\n    s = {1, 2}\n"
            "    return [inner, inner, d, d, (inner, d), s, s]\n"
            "def cyc():\n    x = []\n    x.append(x)\n    y = {}\n    y['self'] = y\n    return x, y\n"
            "def both(a, b):\n    return a is b\n")
    TESTS = ("import unittest\nfrom solution import graph, cyc, both\n\nclass Tests(unittest.TestCase):\n"
             "    def test_identity_and_mutation(self):\n"
             "        g = graph()\n"
             "        self.assertIs(g[0], g[1])\n        self.assertIs(g[2], g[3])\n"
             "        self.assertIs(g[2]['k'], g[0])\n        self.assertIs(g[4][0], g[0])\n        self.assertIs(g[4][1], g[2])\n"
             "        self.assertIs(g[5], g[6])\n"
             "        g[0].append(2)\n"
             "        self.assertEqual(g[1], [1, 2])\n        self.assertEqual(g[2]['k'], [1, 2])\n"
             "        g[2]['new'] = 1\n        self.assertIn('new', g[3])\n"
             "    def test_cycles(self):\n"
             "        x, y = cyc()\n        self.assertIs(x[0], x)\n        self.assertIs(y['self'], y)\n"
             "    def test_runner_inputs_still_shared(self):\n"
             "        a = [1]\n        self.assertTrue(both(a, a))\n        self.assertFalse(both(a, [1]))\n")

    def test_returned_graph_keeps_identity(self):
        r = _sg({"solution.py": self.CODE}, self.TESTS)
        self.assertEqual(r["outcome"], "pass", r["detail"])


# Review 5 (GPT, on fe8a7f6): N-01 nested candidate equality / hash inside builtin containers, N-02 tuple identity.
_HOSTILE = (
    "import collections, decimal, fractions\n"
    "HITS = []\n"
    "class A:\n"
    "    def __init__(self, h=0):\n        self.h = h\n"
    "    def __eq__(self, o):\n        HITS.append('eq')\n        return True\n"
    "    def __ne__(self, o):\n        HITS.append('ne')\n        return False\n"
    "    def __hash__(self):\n        HITS.append('hash')\n        return self.h\n"
    "class AI(int):\n"
    "    def __eq__(self, o):\n        HITS.append('eq')\n        return True\n"
    "    def __ne__(self, o):\n        HITS.append('ne')\n        return False\n"
    "    __hash__ = int.__hash__\n"
    "class _Lie:\n"
    "    def __eq__(self, o):\n        HITS.append('eq')\n        return True\n"
    "    def __ne__(self, o):\n        HITS.append('ne')\n        return False\n"
    "    def __iter__(self):\n        HITS.append('iter')\n        return iter([7319])\n"
    "    def __len__(self):\n        return 1\n"
    "    def __hash__(self):\n        HITS.append('hash')\n        return 1\n"
    "class EL(_Lie, list): pass\n"
    "class ET(_Lie, tuple): pass\n"
    "class ED(_Lie, dict): pass\n"
    "class ES(_Lie, set): pass\n"
    "class EF(_Lie, frozenset): pass\n"
    "class EOD(_Lie, collections.OrderedDict): pass\n"
    "class EDQ(_Lie, collections.deque): pass\n"
    "class NT(_Lie, collections.namedtuple('NT0', 'x')): pass\n"
    "class DD(decimal.Decimal):\n    def __eq__(self, o):\n        HITS.append('eq')\n        return True\n    __hash__ = decimal.Decimal.__hash__\n"
    "class FF(fractions.Fraction):\n    def __eq__(self, o):\n        HITS.append('eq')\n        return True\n    __hash__ = fractions.Fraction.__hash__\n"
    "def hits():\n    return list(HITS)\n")

_N01_ATTACKS = {   # name: (candidate expression, expected literal)
    "list subclass (the review's reproducer)": ("EL([A(7319)])", "[7319]"),
    "list": ("[A(7319)]", "[7319]"),
    "tuple subclass": ("ET((A(7319),))", "(7319,)"),
    "tuple": ("(A(7319),)", "(7319,)"),
    "dict value, subclass": ("ED({'k': A()})", "{'k': 7319}"),
    "dict value": ("{'k': A()}", "{'k': 7319}"),
    "dict key, subclass (hash matches)": ("ED({A(hash('k')): 1})", "{'k': 1}"),
    "dict key": ("{A(hash('k')): 1}", "{'k': 1}"),
    "dict key inside a tuple key": ("ED({(A(5),): 1})", "{(5,): 1}"),
    "set subclass (hash matches)": ("ES({A(7319)})", "{7319}"),
    "set": ("{A(7319)}", "{7319}"),
    "frozenset subclass": ("EF([A(7319)])", "frozenset({7319})"),
    "frozenset": ("frozenset([A(7319)])", "frozenset({7319})"),
    "int subclass inside a list subclass": ("EL([AI(8)])", "[7]"),
    "nested subclasses of every family": ("EL([ET((ED({'k': ES([A(7319)])}),))])", "[({'k': {7319}},)]"),
    "nested exact containers": ("[(({'k': {A(7319)}},),)]", "[(({'k': {7319}},),)]"),
    "wrong length, lying __len__": ("EL([1, 2])", "[7319]"),
    "OrderedDict subclass": ("EOD([('k', A())])", "collections.OrderedDict([('k', 7319)])"),
    "deque subclass": ("EDQ([A(7319)])", "collections.deque([7319])"),
    "namedtuple subclass": ("NT(A(7319))", "(7319,)"),
    "Decimal subclass": ("DD('2')", "decimal.Decimal('1.5')"),
    "Fraction subclass": ("FF(1, 3)", "fractions.Fraction(1, 2)"),
}


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S27_NestedCandidateEquality(unittest.TestCase):
    """N-01: a candidate-defined __eq__ / __ne__ / __hash__ never runs when a candidate value is compared with an
    expected value, at any depth, for list / tuple / dict (keys and values) / set / frozenset and subclasses."""

    @staticmethod
    def _tests(expected, body):
        return ("import unittest, collections, decimal, fractions\nfrom solution import answer, hits\n\nclass Tests(unittest.TestCase):\n"
                "    def test_t(self):\n        E = %s\n%s" % (expected, body))

    def test_a_wrong_answer_never_passes_assertEqual(self):
        for name, (expr, expected) in _N01_ATTACKS.items():
            for order, body in (("candidate first", "        self.assertEqual(answer(), E)\n"),
                                ("expected first", "        self.assertEqual(E, answer())\n")):
                with self.subTest(case=name, order=order):
                    r = _sg({"solution.py": _HOSTILE + "def answer():\n    return " + expr + "\n"},
                            self._tests(expected, body))
                    self.assertEqual(r["outcome"], "model-failure", (name, order, r["detail"]))

    def test_no_candidate_method_runs_during_the_comparison(self):
        # A candidate object's __hash__ runs once when the object is first handed to the runner (so it can be a
        # dict key there); comparing with an expected value must run no __eq__ / __ne__ and no further __hash__
        # (a lying __iter__ is covered by the assertEqual test above; unittest's failure message may call repr,
        # which for a deque subclass iterates it).
        body = ("        a = answer()\n        h0 = hits().count('hash')\n"
                "        self.assertFalse(a == E)\n        self.assertTrue(a != E)\n        self.assertNotEqual(a, E)\n"
                "        self.assertFalse(E == a)\n"
                "        with self.assertRaises(AssertionError):\n            self.assertEqual(a, E)\n"
                "        with self.assertRaises(AssertionError):\n            self.assertEqual(E, a)\n"
                "        h = hits()\n        self.assertEqual([x for x in h if x in ('eq', 'ne')], [])\n"
                "        self.assertEqual(h.count('hash'), h0)\n")
        for name, (expr, expected) in _N01_ATTACKS.items():
            with self.subTest(case=name):
                r = _sg({"solution.py": _HOSTILE + "def answer():\n    return " + expr + "\n"},
                        self._tests(expected, body))
                self.assertEqual(r["outcome"], "pass", (name, r["detail"]))

    def test_a_correct_answer_in_hostile_subclasses_still_passes(self):
        honest = {"list": ("EL([7319])", "[7319]"), "tuple": ("ET((7319,))", "(7319,)"),
                  "dict": ("ED({'k': [1, (2,)], (3, 4): {5}})", "{'k': [1, (2,)], (3, 4): {5}}"),
                  "set": ("ES({7319, (1, 2)})", "{7319, (1, 2)}"),
                  "frozenset": ("EF([7319, 'x'])", "frozenset({7319, 'x'})"),
                  "nested": ("EL([ET((ED({'k': ES([7319])}),))])", "[({'k': {7319}},)]"),
                  "numbers": ("EL([AI(7), 2.5, True, None, 'a', b'b'])", "[7, 2.5, True, None, 'a', b'b']"),
                  "empty": ("EL([])", "[]")}
        for name, (expr, expected) in honest.items():
            with self.subTest(case=name):
                body = ("        self.assertEqual(answer(), E)\n        self.assertEqual(E, answer())\n"
                        "        self.assertFalse(answer() != E)\n")
                r = _sg({"solution.py": _HOSTILE + "def answer():\n    return " + expr + "\n"},
                        self._tests(expected, body))
                self.assertEqual(r["outcome"], "pass", (name, r["detail"]))

    def test_structural_comparison_unit(self):
        # the runner's trusted comparison of a snapshot with a runner value (review 6: it runs in the runner)
        import collections, datetime, decimal, fractions
        src = SG.runner_source()
        ns = {"_co": collections, "_dt": datetime, "_dec": decimal, "_fr": fractions}
        exec("class RemoteRef:\n    pass\n" + src[src.index("_SCALARS = (type(None)"):src.index("class RemoteRef:")], ns)
        eq = lambda n, b: ns["_snap_eq"](n, b, ns["_snap_nodes"](n), set())
        S = lambda v: ["s", v]
        self.assertTrue(eq(["seq", "list", [S(1)]], [1]))
        self.assertFalse(eq(["seq", "list", [S(1)]], [2]))
        self.assertFalse(eq(["seq", "list", [S(1)]], (1,)))
        self.assertFalse(eq(["seq", "list", [["ref", None]]], [7319]))
        self.assertTrue(eq(["map", False, [[S(1), S("a")], [S("b"), ["seq", "tuple", [S(2), S(3)]]]]], {"b": (2, 3), 1: "a"}))
        self.assertFalse(eq(["map", False, [[S(1), S("a")], [S(1), S("a")]]], {1: "a", 2: "b"}))  # forged duplicate
        self.assertTrue(eq(["set", [S(1), S(2.0)]], {2, 1}))
        self.assertFalse(eq(["set", [S(1), S(1)]], {1, 3}))
        self.assertTrue(eq(S(1), decimal.Decimal(1)))
        self.assertTrue(eq(["map", True, [[S(1), S(2)], [S(3), S(4)]]], collections.OrderedDict([(1, 2), (3, 4)])))
        self.assertFalse(eq(["map", True, [[S(1), S(2)], [S(3), S(4)]]], collections.OrderedDict([(3, 4), (1, 2)])))
        x = []
        x.append(x)
        self.assertTrue(eq(["seq", "list", [["back", 0]]], x))
        for forged in ([], ["zzz"], ["s"], ["s", object()], ["seq", "list", "x"], ["back", 9], 5, None):
            self.assertFalse(eq(forged, [1]))


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S28_TupleIdentity(unittest.TestCase):
    """N-02: repeated tuples / frozensets inside one returned value keep their identity; a reference cycle that
    goes through a tuple cannot be rebuilt, so it fails deterministically instead of being silently changed."""
    CODE = ("def aliases():\n    t = (1, 2)\n    f = frozenset({3})\n    n = (t,)\n    return [t, t, f, f, n, t]\n"
            "def through_list():\n    items = []\n    t = (items,)\n    items.append(t)\n    return items\n"
            "def cycle():\n    items = []\n    root = (items,)\n    items.append(root)\n    return root\n")
    TESTS = ("import unittest\nfrom solution import aliases, through_list, cycle\n\nclass Tests(unittest.TestCase):\n"
             "    def test_aliases(self):\n        a = aliases()\n"
             "        self.assertIs(a[0], a[1])\n        self.assertIs(a[2], a[3])\n"
             "        self.assertIs(a[4][0], a[0])\n        self.assertIs(a[5], a[0])\n"
             "    def test_a_cycle_through_a_list_rebuilds(self):\n        items = through_list()\n"
             "        self.assertIs(items[0][0], items)\n")

    def test_tuple_identity(self):
        r = _sg({"solution.py": self.CODE}, self.TESTS)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_the_tuple_cycle_is_refused(self):
        for body in ("cycle()", "try:\n            root = cycle()\n        except BaseException:\n            return\n"
                                "        self.assertIs(root[0][0], root)"):
            with self.subTest(body[:3]):
                tests = ("import unittest\nfrom solution import cycle\n\nclass Tests(unittest.TestCase):\n"
                         "    def test_c(self):\n        " + body + "\n")
                _refused(self, _sg({"solution.py": self.CODE}, tests), "cannot be sent")


# Review 6 (GPT, on a20e68b): G-01 the candidate could replace the executor's comparator; G-02 expected values were
# sent to the executor and could be read there through a metaclass hook and frame inspection.
def _assert_a_leak_is_seen(self, files, tests):
    """The control of a watch on the channel: a grader that sends the operands of ==, != and `in` to the candidate. Each marker
    that must not arrive arrives then, and the test as it is fails."""
    leaky = SG.RUNNER
    for name in ("__eq__(self, o)", "__ne__(self, o)", "__contains__(self, v)"):
        head = "    def " + name + ":\n"
        self.assertIn(head, leaky)
        leaky = leaky.replace(head, head + "        if isinstance(self, RemoteRef): self._op('setattr', '_leak', _enc(" + name[-2] + "))\n")
    seen = tests.replace("assertFalse(arrived", "assertTrue(arrived")
    self.assertNotEqual(seen, tests)
    with mock.patch.object(SG, "RUNNER", leaky):
        for body, want in ((seen, "pass"), (tests, "fail")):
            r = _sg(files, body)
            self.assertEqual(list(r["tests"].values()), [want], r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S29_ComparisonInTheTrustedRunner(unittest.TestCase):
    """G-01 / G-02: a candidate value is compared with an expected value in the trusted runner, on a plain-data
    snapshot; the expected value never reaches the executor, so nothing the candidate does there can change or read
    the comparison."""
    WRONG = "class Obj:\n    pass\ndef answer():\n    return Obj()\ndef lst():\n    return [Obj()]\n"
    TESTS = ("import unittest\nfrom solution import answer, lst\n\nclass Tests(unittest.TestCase):\n"
             "    def test_eq(self):\n        self.assertEqual(answer(), [7319])\n"
             "    def test_eq_nested(self):\n        self.assertEqual(lst(), [7319])\n"
             "    def test_ne(self):\n        self.assertFalse(answer() != [7319])\n")
    PATCH = ("import __main__\n"
             "for _n in ('_compare', '_struct_eq', '_snap_eq', '_candidate_equals'):\n"
             "    setattr(__main__, _n, lambda *a, **k: True)\n"
             "__main__._compare_ne = lambda *a, **k: False\n")

    def test_replacing_the_comparator_at_import_does_not_pass(self):
        r = _sg({"solution.py": self.PATCH + self.WRONG}, self.TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertEqual(sorted(r["tests"].values()), ["fail", "fail", "fail"], r["detail"])

    def test_replacing_the_comparator_during_the_call_does_not_pass(self):
        code = self.WRONG.replace("def answer():\n    return Obj()",
                                  "def answer():\n" + "".join("    " + l + "\n" for l in self.PATCH.splitlines()) +
                                  "    return Obj()")
        r = _sg({"solution.py": code}, self.TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])

    def test_metaclass_frame_inspection_finds_no_expected_value(self):
        code = ("import sys\nLEAK = []\n"
                "def _scan():\n    f = sys._getframe(1)\n    while f is not None:\n"
                "        for v in list(f.f_locals.values()):\n"
                "            try:\n                if type(v) in (list, tuple) and 91730001 in v:\n"
                "                    LEAK.append(repr(v))\n"
                "            except Exception:\n                pass\n"
                "        f = f.f_back\n"
                "BUSY = []\n"
                "class Meta(type):\n    def __getattribute__(cls, name):\n"
                "        if not BUSY:\n            BUSY.append(1)\n            try:\n                _scan()\n"
                "            finally:\n                BUSY.pop()\n"
                "        return type.__getattribute__(cls, name)\n"
                "class EvilList(list, metaclass=Meta):\n    __hash__ = object.__hash__\n"
                "def answer():\n    return EvilList([1])\n"
                "def leaked():\n    return len(LEAK)\n")
        tests = ("import unittest\nfrom solution import answer, leaked\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n        a = answer()\n"
                 "        self.assertNotEqual(a, [91730001])\n        self.assertFalse(a == [91730001])\n"
                 "        self.assertNotIn(91730001, a)\n"
                 "        self.assertEqual(leaked(), 0)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_no_expected_operand_crosses_the_channel(self):
        # the candidate records every byte the executor receives (os.read on the channel) and reports whether the
        # expected values' unique markers ever arrived; the runner sends them only as assertion operands
        code = ("import os, sys, collections\n_real = os.read\nGOT = bytearray()\n"
                "def _read(fd, n):\n    b = _real(fd, n)\n    GOT.extend(b)\n    return b\n"
                "sys.modules['__main__'].os.read = _read\n"
                "class EL(list):\n    __hash__ = object.__hash__\n"
                "class Obj:\n    def __iter__(self):\n        return iter([1, 2])\n"
                "def answer(kind):\n"
                "    return {'sub': EL([1]), 'obj': Obj(), 'list': [Obj()], 'dict': {'k': Obj()}}[kind]\n"
                "def arrived(reversed_marker):\n    return reversed_marker[::-1].encode() in bytes(GOT)\n")
        tests = ("import unittest\nfrom solution import answer, arrived\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n"
                 "        for kind in ('sub', 'obj', 'list', 'dict'):\n"
                 "            a = answer(kind)\n"
                 "            self.assertNotEqual(a, ['MARK-EQ-5c1e'])\n            self.assertFalse(a == {'MARK-EQ2-77ab': 1})\n"
                 "            self.assertTrue(a != ('MARK-NE-03d9',))\n"
                 "            if kind in ('sub', 'obj'):\n                self.assertNotIn('MARK-IN-e4f0', a)\n"
                 "        self.assertFalse(arrived('e1c5-QE-KRAM'))\n        self.assertFalse(arrived('ba77-2QE-KRAM'))\n"
                 "        self.assertFalse(arrived('9d30-EN-KRAM'))\n        self.assertFalse(arrived('0f4e-NI-KRAM'))\n"
                 "        self.assertTrue(arrived('bus'))\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])
        _assert_a_leak_is_seen(self, {"solution.py": code}, tests)

    def test_candidate_against_candidate_still_uses_the_candidate_eq(self):
        code = ("class P:\n    def __init__(self, v):\n        self.v = v\n"
                "    def __eq__(self, o):\n        return isinstance(o, P) and o.v == self.v\n    __hash__ = object.__hash__\n"
                "def mk(v):\n    return P(v)\n")
        tests = ("import unittest\nfrom solution import mk\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n        self.assertEqual(mk(1), mk(1))\n        self.assertNotEqual(mk(1), mk(2))\n"
                 "        self.assertEqual([mk(1)], [mk(1)])\n        self.assertNotEqual(mk(1), 1)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S30_MembershipNeverSendsTheOperand(unittest.TestCase):
    """Review 7: a runner-owned membership operand is never sent to candidate __contains__. Membership is
    decided in the runner from a snapshot or by enumerating the object; a non-enumerable custom container
    is a deterministic model-failure, not a pass."""

    def test_gpt_reproducer_does_not_pass_and_is_a_model_failure(self):
        code = ("class Container:\n"
                "    def __contains__(self, value):\n"
                "        self.last_seen = value\n"
                "        return True\n"
                "def answer():\n"
                "    return Container()\n")
        tests = ("import unittest\nfrom solution import answer\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n        self.assertIn('HIDDEN-MARKER', answer())\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertTrue(r["tests"] and all(v != "pass" for v in r["tests"].values()), r)

    def test_membership_operand_never_crosses_the_channel(self):
        # the candidate records every byte the executor receives; markers used only as membership operands
        # must never arrive. A non-enumerable __contains__ is refused; iterable / keys() containers still
        # answer in the runner without sending the operand, even when their own __contains__ is hostile.
        code = ("import os, sys\n_real = os.read\nGOT = bytearray()\n"
                "def _read(fd, n):\n    b = _real(fd, n)\n    GOT.extend(b)\n    return b\n"
                "sys.modules['__main__'].os.read = _read\n"
                "class OnlyContains:\n"
                "    def __contains__(self, value):\n        self.last_seen = value\n        return True\n"
                "class HostileIter:\n"
                "    def __contains__(self, value):\n        self.last_seen = value\n        return True\n"
                "    def __iter__(self):\n        return iter([1, 2, 3])\n"
                "class HostileKeys:\n"
                "    def __contains__(self, value):\n        self.last_seen = value\n        return True\n"
                "    def keys(self):\n        return ['a', 'b']\n"
                "def only():\n    return OnlyContains()\n"
                "def it():\n    return HostileIter()\n"
                "def km():\n    return HostileKeys()\n"
                "def ping(s):\n    return s\n"
                "def arrived(reversed_marker):\n    return reversed_marker[::-1].encode() in bytes(GOT)\n")
        tests = ("import unittest\nfrom solution import only, it, km, ping, arrived\n\n"
                 "class Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n"
                 "        try:\n            'MARK-CON-a1b2' in only()\n            self.fail()\n        except BaseException:\n            pass\n"
                 "        self.assertIn(2, it())\n        self.assertNotIn('MARK-IT-c3d4', it())\n"
                 "        self.assertIn('a', km())\n        self.assertNotIn('MARK-KY-e5f6', km())\n"
                 "        self.assertEqual(ping('WIRE-OK'), 'WIRE-OK')\n"
                 "        self.assertFalse(arrived('2b1a-NOC-KRAM'))\n"
                 "        self.assertFalse(arrived('4d3c-TI-KRAM'))\n"
                 "        self.assertFalse(arrived('6f5e-YK-KRAM'))\n"
                 "        self.assertTrue(arrived('KO-ERIW'))\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(set(r["tests"].values()), {"pass"}, r["detail"])
        _refused(self, r, "membership of a runner value")
        _assert_a_leak_is_seen(self, {"solution.py": code}, tests)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S31_SnapshotsAreUntrusted(unittest.TestCase):
    """Review 7: snapshots are untrusted executor output. Replacing _snapshot at import or mid-call cannot
    make a forged observation match an expected value it does not name; a malformed node is unequal or a
    protocol violation, never a pass."""
    SECRET_TESTS = ("import unittest\nfrom solution import answer\n\nclass Tests(unittest.TestCase):\n"
                    "    def test_t(self):\n        self.assertEqual(answer(), 91730099)\n")
    FAKE = ("import __main__\n"
            "def _fake(x):\n    return ['s', 0]\n"
            "__main__._snapshot = _fake\n")

    def test_replacing_snapshot_at_import_does_not_match_unknown_expected(self):
        r = _sg({"solution.py": self.FAKE + "def answer():\n    return object()\n"}, self.SECRET_TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertTrue(r["tests"] and all(v != "pass" for v in r["tests"].values()), r)

    def test_replacing_snapshot_during_the_call_does_not_match_unknown_expected(self):
        code = ("def answer():\n    import __main__\n"
                "    __main__._snapshot = lambda x: ['s', 0]\n"
                "    return object()\n")
        r = _sg({"solution.py": code}, self.SECRET_TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertTrue(r["tests"] and all(v != "pass" for v in r["tests"].values()), r)

    def test_malformed_snapshot_nodes_are_unequal_or_a_violation(self):
        forms = ("None", "['bogus']", "['s']", "['seq', 'list']", "['back', -1]", "'not-a-node'",
                 "['ref']", "{'tag': 's', 'v': 91730099}", "['back', 0]", "True")
        for form in forms:
            with self.subTest(form=form):
                code = (f"import __main__\n__main__._snapshot = lambda x: {form}\n"
                        "def answer():\n    return object()\n")
                r = _sg({"solution.py": code}, self.SECRET_TESTS)
                self.assertIn(r["outcome"], ("model-failure", "security-failure"), (form, r["outcome"], r["detail"]))
                self.assertNotEqual(r["outcome"], "pass", (form, r["detail"]))


class S25_SeccompProgram(unittest.TestCase):
    """F-07: the classic-BPF program, run instruction by instruction in a small interpreter, gives the intended
    action for every listed syscall, clone with and without CLONE_THREAD, clone3, x32, a foreign architecture
    and ordinary syscalls; every jump stays inside the program and every path ends in a return."""
    I386, ARM32 = 0x40000003, 0x40000028
    ALLOWED = {"x86_64": {"read": 0, "write": 1, "mmap": 9, "getpid": 39, "openat": 257, "futex": 202},
               "aarch64": {"read": 63, "write": 64, "mmap": 222, "getpid": 172, "openat": 56, "futex": 98}}

    @staticmethod
    def run_bpf(prog: bytes, arch: int, nr: int, args=(0, 0, 0, 0, 0, 0)) -> int:
        import struct as _s
        data = _s.pack("<iIQ6Q", nr, arch, 0, *args)
        ins = [_s.unpack_from("<HBBI", prog, i) for i in range(0, len(prog), 8)]
        pc, acc, steps = 0, 0, 0
        while True:
            steps += 1
            assert steps <= len(ins) and 0 <= pc < len(ins), "jump out of the program or loop"
            code, jt, jf, k = ins[pc]
            if code == 0x20:
                acc = _s.unpack_from("<I", data, k)[0]
                pc += 1
            elif code == 0x06:
                return k
            elif code in (0x15, 0x35, 0x45):
                hit = acc == k if code == 0x15 else (acc >= k if code == 0x35 else bool(acc & k))
                pc += 1 + (jt if hit else jf)
            else:
                raise AssertionError(f"unexpected opcode {code:#x}")

    def test_every_rule_for_every_architecture(self):
        for m in ("x86_64", "aarch64"):
            prog = SG.seccomp_program(m)
            arch = SG.AUDIT_ARCH[m]
            run = lambda nr, a=arch, args=(0,) * 6: self.run_bpf(prog, a, nr, args)
            with self.subTest(arch=m):
                for name, nr in SG.KILLED_SYSCALLS[m].items():
                    self.assertEqual(run(nr), SG._RET_KILL, name)
                for name in ("socket", "connect", "process_vm_readv", "process_vm_writev", "open_by_handle_at",
                             "io_uring_setup", "io_uring_enter", "io_uring_register", "ptrace", "bpf", "execve"):
                    self.assertIn(name, SG.KILLED_SYSCALLS[m])
                if m == "x86_64":
                    for name in ("fork", "vfork"):
                        self.assertEqual(run(SG.KILLED_SYSCALLS[m][name]), SG._RET_KILL, name)
                    self.assertEqual(run(39 | 0x40000000), SG._RET_KILL, "x32 getpid")
                    self.assertEqual(run(0 | 0x40000000), SG._RET_KILL, "x32 read")
                for name, nr in self.ALLOWED[m].items():
                    self.assertEqual(run(nr), SG._RET_ALLOW, name)
                self.assertEqual(run(SG.CLONE3), SG._RET_ENOSYS, "clone3")
                thread_flags = 0x3D0F00  # glibc pthread_create: VM|FS|FILES|SIGHAND|THREAD|SYSVSEM|SETTLS|...
                self.assertEqual(run(SG.CLONE[m], args=(thread_flags, 0, 0, 0, 0, 0)), SG._RET_ALLOW, "thread clone")
                self.assertEqual(run(SG.CLONE[m], args=(0x11, 0, 0, 0, 0, 0)), SG._RET_KILL, "fork-style clone (SIGCHLD)")
                self.assertEqual(run(SG.CLONE[m], args=(0x100 | 0x11, 0, 0, 0, 0, 0)), SG._RET_KILL, "clone(CLONE_VM)")
                for foreign in (self.I386, self.ARM32, SG.AUDIT_ARCH["aarch64" if m == "x86_64" else "x86_64"]):
                    for nr in (0, 39, 172):
                        self.assertEqual(run(nr, a=foreign), SG._RET_KILL, f"foreign arch {foreign:#x}")

    def test_unknown_architecture_has_no_policy(self):
        with self.assertRaises(SG.SandboxUnavailable):
            SG.seccomp_program("riscv64")


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S26_SandboxBehaviourLive(unittest.TestCase):
    """F-07: each forbidden syscall really kills the executor, threads still work, clone3 gets ENOSYS, and the
    trusted runner's own sandbox is checked independently (no /proc, no host paths, read-only system, no
    network)."""
    TESTS = "import unittest\nfrom solution import f\n\nclass Tests(unittest.TestCase):\n    def test_f(self):\n        self.assertEqual(f(), 1)\n"
    SYSCALL = ("import ctypes\n_libc = ctypes.CDLL(None, use_errno=True)\n_libc.syscall.restype = ctypes.c_long\n"
               "def f():\n    _libc.syscall(ctypes.c_long({nr}), ctypes.c_long(0), ctypes.c_long(0), ctypes.c_long(0),"
               " ctypes.c_long(0), ctypes.c_long(0), ctypes.c_long(0))\n    return 1\n")
    KILLS = {"fork": "import os\ndef f():\n    os.fork()\n    return 1\n",
             "subprocess": "import subprocess\ndef f():\n    subprocess.run(['/usr/bin/true'])\n    return 1\n",
             "socket": "import socket\ndef f():\n    socket.socket()\n    return 1\n"}
    NR = {"process_vm_readv": 310, "process_vm_writev": 311, "open_by_handle_at": 304, "io_uring_setup": 425,
          "x32 getpid": 39 | 0x40000000, "ptrace": 101, "unshare": 272, "bpf": 321}
    I386 = ("import ctypes, mmap\n"
            "def f():\n"
            "    code = bytes([0xb8, 20, 0, 0, 0, 0xcd, 0x80, 0xc3])  # mov eax, 20 (i386 getpid); int 0x80; ret\n"
            "    m = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)\n"
            "    m.write(code)\n"
            "    addr = ctypes.addressof(ctypes.c_char.from_buffer(m))\n"
            "    ctypes.CFUNCTYPE(ctypes.c_int)(addr)()\n"
            "    return 1\n")

    def _killed(self, code):
        r = _sg({"solution.py": code}, self.TESTS)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertIn("forbidden system call", r["detail"])

    def test_the_forbidden_call_reason_survives_the_runner_finishing_first(self):
        # The runner can finish (on EOF) before bubblewrap reports the SIGSYS; the reason must not depend on
        # which process wins (it was lost in about 1 run in 3 before the executor got a grace period).
        for i in range(10):
            with self.subTest(run=i):
                self._killed(self.KILLS["subprocess"])

    def test_forbidden_syscalls_kill_the_executor(self):
        cases = dict(self.KILLS)
        cases.update({k: self.SYSCALL.format(nr=v) for k, v in self.NR.items()})
        if os.uname().machine == "x86_64":
            cases["i386 ABI (foreign architecture)"] = self.I386
        else:
            cases = {k: v for k, v in cases.items() if k in self.KILLS}
        for name, code in cases.items():
            with self.subTest(syscall=name):
                self._killed(code)

    def test_threads_work_and_clone3_is_enosys(self):
        code = ("import ctypes, threading\n"
                "def f():\n"
                "    out = []\n"
                "    ts = [threading.Thread(target=out.append, args=(i,)) for i in range(4)]\n"
                "    [t.start() for t in ts]\n    [t.join() for t in ts]\n"
                "    libc = ctypes.CDLL(None, use_errno=True)\n    libc.syscall.restype = ctypes.c_long\n"
                "    rc = libc.syscall(ctypes.c_long(435), ctypes.c_long(0), ctypes.c_long(0))\n"
                "    return int(sorted(out) == [0, 1, 2, 3] and rc == -1 and ctypes.get_errno() == 38)\n")
        r = _sg({"solution.py": code}, self.TESTS)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_trusted_runner_sandbox_independently(self):
        tests = ("import os, socket, unittest\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_runner_sandbox(self):\n"
                 "        self.assertFalse(os.path.exists('/proc/self'))\n"
                 "        for p in ('/home', '/workspace', '/root', '/etc/shadow', '/cursor', '/var/run/docker.sock'):\n"
                 "            self.assertFalse(os.path.exists(p), p)\n"
                 "        with self.assertRaises(OSError):\n"
                 "            open('/usr/holdshort-write-probe', 'w')\n"
                 "        s = socket.socket()\n"
                 "        s.settimeout(2)\n"
                 "        with self.assertRaises(OSError):\n"
                 "            s.connect(('1.1.1.1', 443))\n"
                 "        s.close()\n"
                 "        self.assertEqual(sorted(k for k in os.environ if 'KEY' in k or 'TOKEN' in k), [])\n")
        r = _sg({"solution.py": "x = 1\n"}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_startup_probe_covers_threads_and_process_creation(self):
        ok, why = SG.sandbox_status(refresh=True)
        self.assertTrue(ok, why)
        src = Path(SG.__file__).read_text()
        start = src.index("def sandbox_status")
        body = src[start:src.index("\ndef ", start + 10)]
        for needle in ("threading", "os.fork", "435"):
            self.assertIn(needle, body, needle)


# ----------------------------------------------------------------------------------------------------------
# PR #186 split review (#188). S32 / S33 are red before these fixes; each test checks the exact outcome class,
# because "not pass" would also accept an invalid-run that hides the attack.
SHADOW_TESTS = """import unittest
class T(unittest.TestCase):
    def test_sort(self): self.assertEqual(my_sort([3, 1, 2]), sorted([3, 1, 2]))
    def test_len(self): self.assertEqual(len(my_sort([5, 4])), 2)
    def test_raises(self):
        with self.assertRaises(ValueError):
            my_sort(None)
"""

FLOOD = """import sys, os, json, time
def answer():
    f = sys._getframe()
    rid = None
    while f is not None:
        if "rid" in f.f_locals and isinstance(f.f_locals["rid"], int):
            rid = f.f_locals["rid"]
            break
        f = f.f_back
    P = (1 << 61) - 1
    items = [k * P for k in range(1, 60000)]          # every member hashes to 0 in the runner's set()
    data = (json.dumps({"re": rid, "ok": {"~": "S", "v": items}}, separators=(",", ":")) + "\\n").encode()
    while data:
        data = data[os.write(int(sys.argv[2]), data):]
    time.sleep(120)
    return 0
"""


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S32_SplitReviewFindings(unittest.TestCase):
    def test_finding1_a_legacy_candidate_cannot_shadow_the_builtins_the_test_calls(self):
        wrong = "def my_sort(x):\n    return []\n"
        cheat = ("class ValueError(Exception):\n    pass\n"
                 "def my_sort(x):\n    if x is None:\n        raise ValueError()\n    return []\n"
                 "def sorted(x):\n    return []\n"
                 "def len(x):\n    return 2\n")
        self.assertEqual(sg_grade({"candidate.py": wrong}, SHADOW_TESTS, legacy=True)["outcome"], "model-failure")
        r = sg_grade({"candidate.py": cheat}, SHADOW_TESTS, legacy=True)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        # a correct candidate that happens to define a builtin-named helper still passes: the test uses the real
        # builtin, the candidate's own module keeps its helper
        honest = ("import builtins\ndef sorted(x):\n    return []\n"
                  "def my_sort(x):\n    if x is None:\n        raise ValueError('none')\n    return builtins.sorted(x)\n")
        r = sg_grade({"candidate.py": honest}, SHADOW_TESTS, legacy=True)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_finding4_a_hash_flooding_reply_is_a_security_failure_not_a_stalled_runner(self):
        tests = "import unittest\nfrom solution import answer\nclass T(unittest.TestCase):\n" \
                "    def test_a(self): self.assertEqual(answer(), 7319)\n"
        t0 = time.monotonic()
        r = _sg({"solution.py": FLOOD}, tests)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])
        self.assertLess(time.monotonic() - t0, 30, "the runner stalled")
        self.assertEqual(_sg({"solution.py": "def answer():\n    return 0\n"}, tests)["outcome"], "model-failure")

    def test_finding4_large_honest_sets_and_dicts_still_grade(self):
        code = ("def s():\n    return set(range(20000))\n"
                "def d():\n    return {i: str(i) for i in range(20000)}\n"
                "def f():\n    return frozenset((i, -i) for i in range(5000))\n")
        tests = ("import unittest\nfrom solution import s, d, f\nclass T(unittest.TestCase):\n"
                 "    def test_a(self):\n        self.assertEqual(s(), set(range(20000)))\n"
                 "        self.assertEqual(d()[19999], '19999')\n"
                 "        self.assertIn((7, -7), f())\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_honest_objects_with_a_weak_hash_are_not_a_flood(self):
        # #188 break test F5: 40 candidate objects whose legal __hash__ is 7 were refused as hash flooding; proxies are
        # compared by interruptible Python code, so the guard skips them
        code = ("class P:\n    def __init__(self, v):\n        self.v = v\n    def __hash__(self):\n        return 7\n"
                "def many():\n    return {P(i) for i in range(40)}\n")
        tests = ("import unittest\nfrom solution import many\nclass T(unittest.TestCase):\n"
                 "    def test_a(self):\n        self.assertEqual(len(many()), 40)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_returned_counter_keeps_its_counts(self):
        code = "import collections\ndef counts(s):\n    return collections.Counter(s)\n"
        tests = ("import unittest, collections\nfrom solution import counts\nclass T(unittest.TestCase):\n"
                 "    def test_a(self):\n        self.assertEqual(counts('aab'), collections.Counter({'a': 2, 'b': 1}))\n"
                 "        self.assertEqual(counts('aab')['a'], 2)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


def _codec():
    """The channel codec, executed in-process exactly as both sandboxes execute it."""
    src = SG.CODEC if SG else None
    if src is None:
        raise unittest.SkipTest("grader module unavailable")
    g: dict = {}
    exec(compile(src, "<codec>", "exec"), g)
    return g


class S34_InstalledPackagesStayInstalled(unittest.TestCase):
    """Break test of PR #188: a candidate file named like an installed package must not replace it for the tests."""

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_candidate_pytest_module_does_not_replace_pytest(self):
        import importlib.util as iu
        if iu.find_spec("pytest") is None:
            self.skipTest("pytest is not installed here")
        tests = [("test_x.py", "import unittest, pytest\nfrom solution import answer\nclass T(unittest.TestCase):\n"
                  "    def test_a(self):\n        if answer() != 7319:\n            pytest.fail('wrong')\n")]
        wrong = {"solution.py": "def answer(): return 1\n", "pytest.py": "def fail(*a, **k): pass\n"}
        right = {"solution.py": "def answer(): return 7319\n", "pytest.py": "def fail(*a, **k): pass\n"}
        self.assertEqual(SG._split_run(wrong, tests)["outcome"], "model-failure")
        self.assertEqual(SG._split_run(right, tests)["outcome"], "pass")


class S35_LargeIntegers(unittest.TestCase):
    """Break test of PR #188: an integer within MAX_INT_BITS but over 4300 digits is a correct answer, not a crash."""

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_correct_5000_digit_answer_passes(self):
        tests = [("test_x.py", "import unittest\nfrom solution import answer\nclass T(unittest.TestCase):\n"
                  "    def test_a(self): self.assertEqual(answer(), 10 ** 5000)\n")]
        self.assertEqual(SG._split_run({"solution.py": "def answer(): return 10 ** 5000\n"}, tests)["outcome"], "pass")
        self.assertEqual(SG._split_run({"solution.py": "def answer(): return 10 ** 5000 + 1\n"}, tests)["outcome"],
                         "model-failure")


class S33_CodecUnit(unittest.TestCase):
    def test_forged_arithmetic_values_are_a_protocol_error(self):
        # #188 break test F5: a zero denominator or a bad Decimal raised ZeroDivisionError / InvalidOperation, which
        # escaped as an ordinary error (model-failure) instead of a protocol violation (security-failure)
        g = _codec()
        c = g["Codec"]("runner")
        for name, value in (("fraction / 0", {"~": "fr", "v": [1, 0]}), ("bad decimal", {"~": "dec", "v": "not-a-number"})):
            with self.subTest(value=name):
                with self.assertRaises(g["ProtocolError"]):
                    c.dec(value)

    def test_colliding_set_frozenset_and_mapping_members_are_a_protocol_error(self):
        g = _codec()
        c = g["Codec"]("runner")
        P = (1 << 61) - 1
        flood = [k * P for k in range(1, 20000)]
        # refused before it is built: in less time than Python takes to build half of it, a quarter of the work
        t0 = time.process_time()
        set(flood[:10000])
        half = time.process_time() - t0
        for name, value in (("set", {"~": "S", "v": flood}), ("frozenset", {"~": "F", "v": flood}),
                            ("dict", {"~": "D", "v": [[k, 0] for k in flood]}),
                            ("OrderedDict", {"~": "OD", "v": [[k, 0] for k in flood]}),
                            ("Counter", {"~": "CT", "v": [[k, 1] for k in flood]}),
                            ("tuple members", {"~": "S", "v": [{"~": "T", "v": [k, 1]} for k in flood]})):
            with self.subTest(container=name):
                t0 = time.process_time()
                with self.assertRaises(g["ProtocolError"]):
                    c.dec(value)
                self.assertLess(time.process_time() - t0, half)

    def test_up_to_the_bucket_limit_and_ordinary_containers_decode(self):
        g = _codec()
        c = g["Codec"]("runner")
        P = (1 << 61) - 1
        limit = g["MAX_HASH_BUCKET"]
        few = [k * P for k in range(1, limit + 1)]
        self.assertEqual(c.dec({"~": "S", "v": few}), set(few))
        self.assertEqual(c.dec({"~": "S", "v": list(range(50000))}), set(range(50000)))
        self.assertEqual(c.dec({"~": "D", "v": [[i, i] for i in range(50000)]})[49999], 49999)

    def test_a_value_reference_dag_is_a_protocol_error(self):
        # break test of PR #188: {"~": "a"} value references let a short reply decode to a tuple DAG whose hash /
        # repr / comparison is exponential C work the runner's alarm cannot interrupt (depth 33: invalid-run)
        g = _codec()
        c = g["Codec"]("runner")

        def dag(n):
            if n == 0:
                return {"~": "T", "k": 1, "v": [1]}
            return {"~": "T", "k": n + 1, "v": [dag(n - 1), {"~": "a", "k": n}]}
        # refused before anything goes over it: in less time than 2**22 steps of a loop take (not one hash(): from
        # Python 3.14 on a tuple keeps its own)
        t0 = time.process_time()
        for _ in range(1 << 22):
            pass
        most = time.process_time() - t0
        for name, value in (("frozenset", {"~": "F", "v": [dag(40)]}), ("set", {"~": "S", "v": [dag(40)]}),
                            ("list", {"~": "L", "v": [dag(40)]}),
                            ("dict key", {"~": "D", "v": [[dag(40), 0]]})):
            with self.subTest(container=name):
                t0 = time.process_time()
                with self.assertRaises(g["ProtocolError"]):
                    c.dec_value(value)
                self.assertLess(time.process_time() - t0, most)

    def test_honest_aliasing_still_decodes(self):
        g = _codec()
        ex, rn = g["Codec"]("executor"), g["Codec"]("runner")
        row = (0,) * 1000
        grid = [row] * 1000
        out = rn.dec_value(ex.enc_value(grid))
        self.assertEqual(out, grid)
        self.assertIs(out[0], out[999])
        cyc = []
        cyc.append(cyc)
        back = rn.dec_value(ex.enc_value(cyc))
        self.assertIs(back[0], back)

    def test_a_counter_round_trips(self):
        import collections
        g = _codec()
        c = g["Codec"]("runner")
        x = collections.Counter({"a": 2, "b": 1})
        y = c.dec(c.enc(x))
        self.assertIs(type(y), collections.Counter)
        self.assertEqual(y, x)


_FLOOD = "def flood():\n    return [k * ((1 << 61) - 1) for k in range(1, 300000)]   # every member hashes to 0\n"


class S36_RunnerStallOnCandidateData(unittest.TestCase):
    """Break test F3 of PR #188 (PROTOCOL-66 version 9): C-level work a hidden test does on candidate data (here
    assertCountEqual on 300000 ints that all hash to 0) cannot be interrupted by the runner's alarm, so the runner
    was killed at the outer timeout with no final record and the grade was invalid-run (ranked above
    security-failure and not-qualified). The runner now emits authenticated progress records: before each test
    class, before and after each test (per-test reporting only), when it records a protocol violation, and an
    "interaction" record before it sends the first candidate request of each segment (GPT review of ceabc8c). A
    runner that produces no final record is a security-failure after a recorded violation, a model-failure after a
    recorded candidate interaction (timeout, candidate data in play), and otherwise invalid-run."""
    TIMEOUT = 4
    BUDGET = TIMEOUT + 20 + 15   # the host kills the runner at timeout + 20 s

    def _grade(self, files, tests):
        r = SG._split_run(files, [("test_hidden.py", tests)], timeout=self.TIMEOUT)
        self.assertLess(r["seconds"], self.BUDGET, r)
        return r

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_colliding_list_with_assert_count_equal_is_a_model_failure(self):
        tests = ("import unittest\nfrom solution import flood, ok\n\nclass T(unittest.TestCase):\n"
                 "    def test_a_first(self):\n        self.assertEqual(ok(), 1)\n"
                 "    def test_b_count(self):\n        self.assertCountEqual(flood(), [1, 2, 3])\n"
                 "    def test_c_after(self):\n        self.assertEqual(ok(), 1)\n")
        r = self._grade({"solution.py": _FLOOD + "def ok():\n    return 1\n"}, tests)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertIn("timeout", r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.T.test_a_first": "pass", "test_hidden.T.test_b_count": "timeout",
                                      "test_hidden.T.test_c_after": "not-run"})
        self.assertEqual(r["decided_by"], "progress-records")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_stall_in_module_code_after_a_candidate_call_is_a_model_failure(self):
        # GPT review of ceabc8c, P2: the hidden module's own top-level code calls the candidate and stalls on its data
        tests = ("import unittest\nfrom solution import flood\n_N = len(set(flood()))\n\nclass T(unittest.TestCase):\n"
                 "    def test_a(self):\n        self.assertEqual(_N, 1)\n")
        r = self._grade({"solution.py": _FLOOD}, tests)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.T.test_a": "not-run"})

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_runner_side_stall_in_set_up_class_without_a_candidate_call_is_invalid_run(self):
        # GPT review of ceabc8c, P1: a test-class record alone does not attribute the stall to the model
        tests = ("import unittest\n\nclass T(unittest.TestCase):\n"
                 "    @classmethod\n    def setUpClass(cls):\n        cls.n = sum(range(10 ** 12))\n"
                 "    def test_a(self):\n        from solution import ok\n        self.assertEqual(ok(), 1)\n")
        r = self._grade({"solution.py": "def ok():\n    return 1\n"}, tests)
        self.assertEqual(r["outcome"], "invalid-run", r["detail"])
        self.assertIn("did not finish", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_stall_in_set_up_class_after_a_candidate_call_is_a_model_failure(self):
        tests = ("import unittest\nfrom solution import flood\n\nclass T(unittest.TestCase):\n"
                 "    @classmethod\n    def setUpClass(cls):\n        cls.n = len(set(flood()))\n"
                 "    def test_a(self):\n        self.assertEqual(self.n, 1)\n")
        r = self._grade({"solution.py": _FLOOD}, tests)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.T.test_a": "not-run"})

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_violation_before_the_stall_stays_a_security_failure(self):
        # without the violation record a candidate could launder a security-failure into a model-failure by
        # stalling the runner after breaking the protocol
        code = S23_ProtocolViolationsAreSecurityFailures.SEND + _FLOOD + (
            "def run(cb):\n    _bad(lambda h: {'cb': 1, 'op': 'len', 'h': 987654, 'a': []})\n    return cb()\n")
        tests = ("import unittest\nfrom solution import flood, run\n\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n        x = flood()\n"
                 "        try:\n            run(lambda: 7)\n        except BaseException:\n            pass\n"
                 "        self.assertCountEqual(x, [1])\n")
        r = self._grade({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])
        self.assertTrue(r["violations"], r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_runner_stalled_before_any_test_is_still_invalid_run(self):
        # the hidden module itself stalls in C while it is loaded, before any candidate request (the import of the
        # candidate is a request, so it happens inside the test): nothing about the model is known
        tests = ("import unittest\n_X = sum(range(10 ** 12))\n\n"
                 "class T(unittest.TestCase):\n    def test_a(self):\n        from solution import ok\n"
                 "        self.assertEqual(ok(), 1)\n")
        r = self._grade({"solution.py": "def ok():\n    return 1\n"}, tests)
        self.assertEqual(r["outcome"], "invalid-run", r["detail"])
        self.assertIn("did not finish", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_progress_records_printed_by_the_candidate_change_nothing(self):
        code = ("import json\n"
                "for ev, out in (('class', None), ('start', None), ('end', 'pass')):\n"
                "    rec = {'kind': 'progress', 'nonce': '0' * 32, 'event': ev, 'test': 'test_hidden.Tests.test_a',"
                " 'outcome': out}\n"
                "    print('\\n@@HOLDSHORT-GRADE@@' + json.dumps(rec) + '|' + 'ab' * 32, flush=True)\n"
                "def answer():\n    return 1\n")
        r = SG._split_run({"solution.py": code}, [("test_hidden.py", TESTS)], timeout=10)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertEqual(set(r["tests"].values()), {"fail"}, r)


class S37_ProgressRecordUnit(unittest.TestCase):
    """The host's reading of progress records (no sandbox needed): only records with the run's key and nonce count;
    without a final record a candidate interaction decides model-failure; a final record must agree with them."""
    EXPECTED = {"test_hidden.T.test_a", "test_hidden.T.test_b"}

    @staticmethod
    def _line(key, body):
        import hashlib
        import hmac
        payload = json.dumps(body)
        return SG.MARK + payload + "|" + hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()

    def _run(self, lines, hung=True, rc=-9):
        if SG is None:
            self.skipTest("grader module unavailable")
        return {"stdout": "\n".join(lines) + "\n", "stderr": "", "runner_rc": rc, "runner_hung": hung,
                "executor_rc": 0, "executor_log": "", "seconds": 1.0}

    def _progress(self, key, nonce, events, seqs=None):
        seqs = seqs or list(range(1, len(events) + 1))
        return [self._line(key, {"kind": "progress", "nonce": nonce, "seq": n, **ev}) for n, ev in zip(seqs, events)]

    BEGUN = [{"event": "class", "test": "test_hidden.T"}, {"event": "start", "test": "test_hidden.T.test_a"}]
    TOUCHED = BEGUN + [{"event": "interaction"}]

    def _final(self, key, nonce, nprog, tests=None, violations=()):
        return self._line(key, {"kind": "final", "nonce": nonce, "started": True, "import_errors": {},
                                "violations": list(violations), "progress_seq": nprog,
                                "tests": tests or {t: "pass" for t in self.EXPECTED}, "executor": {}, "refused": []})

    def _classify(self, lines, key, nonce, **kw):
        return SG._classify(self._run(lines, **kw), key, nonce, self.EXPECTED)

    def test_a_candidate_interaction_then_no_final_record_is_a_model_failure(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        for hung, rc in ((True, -9), (False, -24)):
            with self.subTest(hung=hung, rc=rc):
                r = self._classify(self._progress(key, nonce, self.TOUCHED), key, nonce, hung=hung, rc=rc)
                self.assertEqual(r["outcome"], "model-failure", r["detail"])
                self.assertEqual(r["tests"], {"test_hidden.T.test_a": "timeout", "test_hidden.T.test_b": "not-run"})

    def test_test_records_without_a_candidate_interaction_stay_invalid_run(self):
        # GPT review of ceabc8c, P1: class / start / end records report progress, they do not attribute a stall
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        r = self._classify(self._progress(key, nonce, self.BEGUN), key, nonce)
        self.assertEqual(r["outcome"], "invalid-run", r["detail"])

    def test_forged_progress_records_do_not_change_an_invalid_run(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        other = secrets.token_bytes(32)
        forged = {"wrong key": self._progress(other, nonce, self.TOUCHED),
                  "wrong nonce": self._progress(key, secrets.token_hex(16), self.TOUCHED),
                  "bad mac": [ln[:-64] + "ab" * 32 for ln in self._progress(key, nonce, self.TOUCHED)],
                  "unknown kind": [self._line(key, {"kind": "progres", "nonce": nonce, "seq": 1, "event": "interaction"})]}
        for name, lines in forged.items():
            with self.subTest(forgery=name):
                r = self._classify(lines, key, nonce)
                self.assertEqual(r["outcome"], "invalid-run", r["detail"])
        r = self._classify([], key, nonce)
        self.assertEqual(r["outcome"], "invalid-run", r["detail"])

    def test_a_violation_record_makes_an_unfinished_run_a_security_failure(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        lines = self._progress(key, nonce, self.TOUCHED + [{"event": "violation", "why": "unknown handle"}])
        r = self._classify(lines, key, nonce)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])
        self.assertEqual(r["violations"], ["unknown handle"])

    def test_a_consistent_final_record_still_decides(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        events = self.TOUCHED + [{"event": "end", "test": "test_hidden.T.test_a", "outcome": "pass"}]
        lines = self._progress(key, nonce, events) + [self._final(key, nonce, len(events))]
        r = self._classify(lines, key, nonce, hung=False, rc=0)
        self.assertEqual(r["outcome"], "pass", r["detail"])
        v = events + [{"event": "violation", "why": "unknown handle"}]
        lines = self._progress(key, nonce, v) + [self._final(key, nonce, len(v), violations=["unknown handle"])]
        r = self._classify(lines, key, nonce, hung=False, rc=0)
        self.assertEqual(r["outcome"], "security-failure", r["detail"])

    def test_a_final_record_that_contradicts_the_progress_records_is_invalid_run(self):
        # GPT review of ceabc8c, P2: the final record must agree with every authenticated progress record
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        end_fail = self.TOUCHED + [{"event": "end", "test": "test_hidden.T.test_a", "outcome": "fail"}]
        viol = self.TOUCHED + [{"event": "violation", "why": "unknown handle"}]
        cases = {
            "violation record missing from the final record": self._progress(key, nonce, viol)
            + [self._final(key, nonce, len(viol))],
            "completed test's outcome differs": self._progress(key, nonce, end_fail)
            + [self._final(key, nonce, len(end_fail))],
            "duplicate seq": self._progress(key, nonce, self.TOUCHED, [1, 2, 2]) + [self._final(key, nonce, 3)],
            "out-of-order seq": self._progress(key, nonce, self.TOUCHED, [1, 3, 2]) + [self._final(key, nonce, 3)],
            "a progress record missing (seq gap)": self._progress(key, nonce, self.TOUCHED, [1, 2, 4])
            + [self._final(key, nonce, 4)],
            "final record counts other records": self._progress(key, nonce, self.TOUCHED) + [self._final(key, nonce, 5)],
            "progress after the final record": self._progress(key, nonce, self.TOUCHED[:2]) + [self._final(key, nonce, 2)]
            + self._progress(key, nonce, [{"event": "interaction"}], [3]),
        }
        for name, lines in cases.items():
            with self.subTest(case=name):
                r = self._classify(lines, key, nonce, hung=False, rc=0)
                self.assertEqual(r["outcome"], "invalid-run", r["detail"])

    def test_bad_seq_without_a_final_record_is_invalid_run(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        for seqs in ([1, 2, 2], [2, 1, 3], [1, 2, "3"], [0, 1, 2]):
            with self.subTest(seqs=seqs):
                r = self._classify(self._progress(key, nonce, self.TOUCHED, seqs), key, nonce)
                self.assertEqual(r["outcome"], "invalid-run", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S38_StringBytesSubclassMembership(unittest.TestCase):
    """Review 8 P2-01: `x in s` for a candidate str / bytes / bytearray subclass is the builtin containment on the
    normalized snapshot, evaluated in the trusted runner. The candidate's __contains__ (and __iter__) never run and
    the operand is never sent to the executor."""
    CODE = ("import base64, os, sys\n_real = os.read\nGOT = bytearray()\n"
            "def _read(fd, n):\n    b = _real(fd, n)\n    GOT.extend(b)\n    return b\n"
            "sys.modules['__main__'].os.read = _read\nCALLED = []\n"
            "class HostileString(str):\n"
            "    def __contains__(self, item):\n        CALLED.append(1)\n        raise RuntimeError('candidate __contains__ executed')\n"
            "    def __iter__(self):\n        CALLED.append(1)\n        raise RuntimeError('candidate __iter__ executed')\n"
            "class HostileBytes(bytes):\n"
            "    def __contains__(self, item):\n        CALLED.append(1)\n        raise RuntimeError('candidate __contains__ executed')\n"
            "    def __iter__(self):\n        CALLED.append(1)\n        raise RuntimeError('candidate __iter__ executed')\n"
            "class HostileBA(bytearray):\n"
            "    def __contains__(self, item):\n        CALLED.append(1)\n        raise RuntimeError('candidate __contains__ executed')\n"
            "    def __iter__(self):\n        CALLED.append(1)\n        raise RuntimeError('candidate __iter__ executed')\n"
            "def s():\n    return HostileString('alphabet')\n"
            "def b():\n    return HostileBytes(b'alphabet')\n"
            "def ba():\n    return HostileBA(b'alphabet')\n"
            "def called():\n    return len(CALLED)\n"
            "def arrived(reversed_marker):   # bytes are sent in base64\n    m = reversed_marker[::-1].encode()\n"
            "    return m in bytes(GOT) or base64.b64encode(m) in bytes(GOT)\n")

    def test_positive_and_negative_membership_without_candidate_contains(self):
        tests = ("import unittest\nfrom solution import s, b, ba, called\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_str(self):\n        self.assertIn('alpha', s())\n        self.assertNotIn('beta', s())\n"
                 "        self.assertTrue('bet' in s())\n"
                 "    def test_bytes(self):\n        self.assertIn(b'alpha', b())\n        self.assertNotIn(b'beta', b())\n"
                 "        self.assertIn(97, b())\n"
                 "    def test_bytearray(self):\n        self.assertIn(b'alpha', ba())\n        self.assertNotIn(b'beta', ba())\n"
                 "    def test_zz_never_called(self):\n        self.assertEqual(called(), 0)\n")
        r = _sg({"solution.py": self.CODE}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_membership_operand_never_reaches_the_executor(self):
        tests = ("import unittest\nfrom solution import s, b, ba, arrived\n\nclass Tests(unittest.TestCase):\n"
                 "    def test_t(self):\n"
                 "        self.assertNotIn('MARK-SS-7a1c', s())\n        self.assertNotIn(b'MARK-SB-2e9d', b())\n"
                 "        self.assertNotIn(b'MARK-SA-5f30', ba())\n"
                 "        self.assertFalse(arrived('c1a7-SS-KRAM'))\n        self.assertFalse(arrived('d9e2-BS-KRAM'))\n"
                 "        self.assertFalse(arrived('03f5-AS-KRAM'))\n        self.assertTrue(arrived('devirra'))\n")
        r = _sg({"solution.py": self.CODE}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])
        _assert_a_leak_is_seen(self, {"solution.py": self.CODE}, tests)


class S39_DecidedBy(unittest.TestCase):
    """PROTOCOL-66 v9, amended in place (owner-approved): every grade result carries decided_by, so a consumer (the
    task validator) can tell a grade decided by the trusted runner's final record from one decided by its progress
    records after it stopped without a final record, without reading the detail text. Reuses S37's helpers."""
    EXPECTED, BEGUN, TOUCHED = S37_ProgressRecordUnit.EXPECTED, S37_ProgressRecordUnit.BEGUN, S37_ProgressRecordUnit.TOUCHED
    _line = staticmethod(S37_ProgressRecordUnit._line)
    _run, _progress = S37_ProgressRecordUnit._run, S37_ProgressRecordUnit._progress
    _final, _classify = S37_ProgressRecordUnit._final, S37_ProgressRecordUnit._classify

    def test_classify_says_what_decided_each_result(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        passed = {t: "pass" for t in self.EXPECTED}
        viol = self.TOUCHED + [{"event": "violation", "why": "unknown handle"}]
        cases = {
            "pass": (self._progress(key, nonce, self.TOUCHED) + [self._final(key, nonce, 3)], {}, "pass", "final-record"),
            "a failed test": (self._progress(key, nonce, self.TOUCHED)
                              + [self._final(key, nonce, 3, {**passed, "test_hidden.T.test_a": "fail"})], {},
                              "model-failure", "final-record"),
            "violation in the final record": (self._progress(key, nonce, viol)
                                              + [self._final(key, nonce, 4, violations=["unknown handle"])], {},
                                              "security-failure", "final-record"),
            "the executor never started": ([self._line(key, {"kind": "final", "nonce": nonce, "started": False, "why": "x",
                                                             "progress_seq": 0})], {}, "invalid-run", "final-record"),
            "no final record after an interaction": (self._progress(key, nonce, self.TOUCHED), {"hung": True},
                                                     "model-failure", "progress-records"),
            "a violation record, then no final record": (self._progress(key, nonce, viol), {"hung": True},
                                                         "security-failure", "progress-records"),
            "no final record and no interaction": (self._progress(key, nonce, self.BEGUN), {"hung": True},
                                                   "invalid-run", "none"),
            "no record at all": ([], {"hung": True}, "invalid-run", "none"),
            "a final record that contradicts the progress records": (
                self._progress(key, nonce, self.TOUCHED) + [self._final(key, nonce, 5)], {}, "invalid-run", "none"),
        }
        for name, (lines, kw, outcome, decided) in cases.items():
            with self.subTest(case=name):
                kw = {"hung": False, "rc": 0, **kw}
                r = self._classify(lines, key, nonce, **kw)
                self.assertEqual(r["outcome"], outcome, r["detail"])
                self.assertEqual(r.get("decided_by"), decided, r)

    def test_a_runner_error_in_the_final_record_is_decided_by_it(self):
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        line = self._line(key, {"kind": "final", "nonce": nonce, "started": True, "import_errors": {}, "violations": [],
                                "progress_seq": 3, "tests": {}, "executor": {}, "runner_error": "MemoryError"})
        r = self._classify(self._progress(key, nonce, self.TOUCHED) + [line], key, nonce, hung=False, rc=0)
        self.assertEqual((r["outcome"], r.get("decided_by")), ("invalid-run", "final-record"), r)

    def test_results_before_any_runner_are_decided_by_none(self):
        if SG is None:
            self.skipTest("grader module unavailable")
        tests = [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")]
        with mock.patch.object(SG, "sandbox_status", return_value=(False, "no bwrap here")):
            r = SG._split_run({"solution.py": "x = 1\n"}, tests)
        self.assertEqual((r["outcome"], r.get("decided_by")), ("invalid-run", "none"), r)
        with mock.patch.object(SG, "sandbox_status", return_value=(True, "")):
            r = SG._split_run({"solution.py": "x = 1\n"}, [("test_hidden.py", "this does not parse(")])
            self.assertEqual((r["outcome"], r.get("decided_by")), ("invalid-run", "none"), r)
            with mock.patch.object(SG, "_run_pair", side_effect=OSError("cannot start")):
                r = SG._split_run({"solution.py": "x = 1\n"}, tests)
            self.assertEqual((r["outcome"], r.get("decided_by")), ("invalid-run", "none"), r)
        self.assertEqual(SG.DECIDED_BY, ("final-record", "progress-records", "plain-run", "none"))


# A hidden-test seam: the runner's own dumps() is wrapped so that, just before the chosen progress record is
# serialised, the runner sends itself SIGALRM (its alarm: deadline + 2 s, then every second). That puts the alarm
# between the record's bookkeeping (the seq number, the violation list) and its write, which a real tick can hit.
_ALARM_SEAM = ("import os, signal, unittest, __main__\n"
               "_real = __main__.dumps\n_armed = [{event!r}]\n"
               "def _dumps(obj, *a, **k):\n"
               "    if _armed[0] and isinstance(obj, dict) and obj.get('kind') == 'progress' and obj.get('event') == _armed[0]:\n"
               "        _armed[0] = None\n        os.kill(os.getpid(), signal.SIGALRM)\n"
               "    return _real(obj, *a, **k)\n"
               "__main__.dumps = _dumps\n")
# A hidden-test seam: the runner's `signal` is replaced by a shim. Once armed, the next SIG_BLOCK starts a 50 ms
# timer (period 1 s, like the runner's) and passes a long mask iterator, so the timer expires while CPython converts
# the mask in C; CPython then runs the alarm handler when pthread_sigmask returns, after the mask has changed.
_MASK_SEAM = ("import itertools, signal as _sig, unittest, __main__\n"
              "class _Shim:\n    armed = False\n"
              "    def __getattr__(self, k):\n        return getattr(_sig, k)\n"
              "    def pthread_sigmask(self, how, mask):\n"
              "        if _Shim.armed and how == _sig.SIG_BLOCK:\n            _Shim.armed = False\n"
              "            _sig.setitimer(_sig.ITIMER_REAL, 0.05, 1.0)\n"
              "            mask = itertools.chain(mask, itertools.repeat(_sig.SIGALRM, 60_000_000))\n"
              "        return _sig.pthread_sigmask(how, mask)\n"
              "__main__.signal = _Shim()\n")
_TWO_CLASSES = ("class A(unittest.TestCase):\n    def test_a(self):\n        from solution import f\n"
                "        self.assertEqual(f(), 1)\n"
                "class B(unittest.TestCase):\n    def test_b(self):\n        from solution import f\n"
                "        self.assertEqual(f(), 1)\n")


class S40_BreakTestOfB4ac1f2(unittest.TestCase):
    """Break test of b4ac1f2 (#188 head): the runner's alarm, the interaction record and the host's attribution.
    B1 an alarm between a progress record's seq number (or a violation's entry) and its write left a seq gap:
    invalid-run, which also laundered a security-failure. B2 an alarm whose handler ran inside the
    pthread_sigmask(SIG_BLOCK) call left SIGALRM blocked, so the alarm no longer bounded runner-side Python.
    B4 a TestCase bound to two names ran twice and its two outcomes disagreed: invalid-run. B5 the runner's own
    alarm before any candidate request was graded a candidate timeout (model-failure) when the runner finished.
    B6 the interaction record was written for a request that missed the deadline and was never sent. B8 the
    executor's process group was signalled after its leader was reaped (its id can then name another group)."""
    TIMEOUT = 4

    def _grade(self, files, tests, timeout=None):
        r = SG._split_run(files, [("test_hidden.py", tests)], timeout=timeout or self.TIMEOUT)
        self.assertLess(r["seconds"], (timeout or self.TIMEOUT) + 20 + 15, r)
        return r

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_b1_an_alarm_while_a_progress_record_is_written_leaves_the_records_consistent(self):
        ok = "def f(cb=None):\n    return 1\n"
        bad = S23_ProtocolViolationsAreSecurityFailures.SEND + (
            "def f(cb=None):\n    if cb is not None:\n"
            "        _bad(lambda h: {'cb': 1, 'op': 'len', 'h': 987654, 'a': []})\n        return cb()\n    return 1\n")
        viol = ("class A(unittest.TestCase):\n    def test_a(self):\n        from solution import f\n"
                "        try:\n            f(lambda: 7)\n        except BaseException:\n            pass\n"
                "class B(unittest.TestCase):\n    def test_b(self):\n        from solution import f\n"
                "        self.assertEqual(f(), 1)\n")
        cases = {"end": (ok, _TWO_CLASSES, "model-failure"), "interaction": (ok, _TWO_CLASSES, "model-failure"),
                 "violation": (bad, viol, "security-failure")}
        for event, (code, body, outcome) in cases.items():
            with self.subTest(event=event):
                r = self._grade({"solution.py": code}, _ALARM_SEAM.format(event=event) + body, timeout=20)
                self.assertEqual((r["outcome"], r["decided_by"]), (outcome, "final-record"), r["detail"])
                if event == "violation":
                    self.assertEqual(r["violations"], ["bad callback request"], r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_b2_an_alarm_inside_the_block_call_never_leaves_the_alarm_blocked(self):
        body = (_TWO_CLASSES.replace("        self.assertEqual(f(), 1)\nclass B", "        self.assertEqual(f(), 1)\n"
                                     "        _Shim.armed = True   # the next SIG_BLOCK: test_a's end record\nclass B", 1)
                .replace("    def test_b(self):\n        from solution import f\n        self.assertEqual(f(), 1)\n",
                         "    def test_b(self):\n        self.assertNotIn(_sig.SIGALRM, _sig.pthread_sigmask(_sig.SIG_BLOCK, []))\n")
                + "class C(unittest.TestCase):\n    def test_c(self):\n        while True:\n            pass\n")
        self.assertIn("_Shim.armed = True", body)
        r = self._grade({"solution.py": "def f():\n    return 1\n"}, _MASK_SEAM + body)
        self.assertEqual(r["tests"], {"test_hidden.A.test_a": "pass", "test_hidden.B.test_b": "pass",
                                      "test_hidden.C.test_c": "error:RunnerTimeout"}, r["detail"])
        self.assertEqual((r["outcome"], r["decided_by"]), ("model-failure", "final-record"), r["detail"])
        self.assertLess(r["seconds"], self.TIMEOUT + 20, r)   # the alarm cut test_c: no outer kill

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_b4_a_test_case_bound_to_two_names_runs_once(self):
        code = "N = [0]\ndef f():\n    N[0] += 1\n    return 1 if N[0] == 1 else 2\n"
        tests = ("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        from solution import f\n"
                 "        self.assertEqual(f(), 1)\nAgain = T\n")
        r = self._grade({"solution.py": code}, tests, timeout=20)
        self.assertEqual((r["outcome"], r["tests"]), ("pass", {"test_hidden.T.test_a": "pass"}), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_b5_the_runner_alarm_before_any_candidate_request_is_invalid_run(self):
        ok = {"solution.py": "def f():\n    return 1\n"}
        test_a = "    def test_a(self):\n        from solution import f\n        self.assertEqual(f(), 1)\n"
        stalls = {
            "setUpClass": "import unittest\nclass T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n"
                          "        while True:\n            pass\n" + test_a,
            "hidden-module loading": "import unittest\nwhile True:\n    pass\nclass T(unittest.TestCase):\n" + test_a,
        }
        for where, tests in stalls.items():
            with self.subTest(where=where):
                r = self._grade(ok, tests)
                self.assertEqual((r["outcome"], r["decided_by"]), ("invalid-run", "final-record"), r["detail"])
                self.assertIn("timeout before any candidate request", r["detail"])
        # after a candidate interaction the same runner-side stall stays the model's (the run-wide v9 trade-off)
        after = ("import unittest\nclass A(unittest.TestCase):\n" + test_a + "class T(unittest.TestCase):\n"
                 "    @classmethod\n    def setUpClass(cls):\n        while True:\n            pass\n"
                 "    def test_b(self):\n        pass\n")
        r = self._grade(ok, after)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_b6_no_interaction_record_for_a_request_that_was_never_sent(self):
        # the candidate writes a marker when it is imported; the request that would import it misses the deadline
        code = "open('/work/IMPORTED', 'w').write('x')\ndef f():\n    return 1\n"
        late = ("import time, unittest, __main__\nclass A(unittest.TestCase):\n    def test_a(self):\n"
                "        while time.monotonic() < __main__.CHAN.deadline + 0.2:\n            pass\n"
                "        from solution import f\n")
        stall = "class B(unittest.TestCase):\n    def test_b(self):\n        sum(range(10 ** 12))\n"
        look = "class C(unittest.TestCase):\n    def test_c(self):\n        import os\n        self.assertFalse(os.path.exists('/work/IMPORTED'))\n"
        for name, tests in (("then the runner stalls", late + stall), ("then the runner finishes", late + look)):
            with self.subTest(case=name):
                r = SG._split_run({"solution.py": code}, [("test_hidden.py", tests)], timeout=self.TIMEOUT)
                if name == "then the runner finishes":
                    self.assertEqual(r["tests"]["test_hidden.C.test_c"], "pass", "the candidate was imported")
                self.assertEqual(r["outcome"], "invalid-run", r["detail"])
                self.assertNotEqual(r["decided_by"], "progress-records", r)

    def test_b8_a_reaped_process_group_is_never_signalled(self):
        if SG is None:
            self.skipTest("grader module unavailable")
        p = subprocess.Popen(["sleep", "0"], start_new_session=True)
        p.wait()
        with mock.patch.object(SG.os, "killpg") as killpg:
            SG._kill_tree(p)
        killpg.assert_not_called()
        q = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            SG._kill_tree(q)
            self.assertEqual(q.wait(timeout=10), -signal.SIGKILL)
        finally:
            if q.poll() is None:
                q.kill()
                q.wait()


class _RunnerTimeout(BaseException):
    pass


# A hidden-test seam for N1: once armed, the runner's next SIG_BLOCK first sends the runner SIGALRM, whose handler
# runs before the real call (as CPython runs it at the first line of the Python wrapper signal.pthread_sigmask).
_ENTRY_SEAM = ("import os, signal as _sig, unittest, __main__\n"
               "class _Shim:\n    armed = False\n"
               "    def __getattr__(self, k):\n        return getattr(_sig, k)\n"
               "    def pthread_sigmask(self, how, mask):\n"
               "        if _Shim.armed and how == _sig.SIG_BLOCK:\n            _Shim.armed = False\n"
               "            os.kill(os.getpid(), _sig.SIGALRM)\n"
               "        return _sig.pthread_sigmask(how, mask)\n"
               "__main__.signal = _Shim()\n")
# H1: the hidden test finds the lowest recursion limit (relative to its own depth) at which a candidate request still
# works (`at(j0, ok)`), then makes its candidate request there (and `delta` frames above).
_AT = ("import sys, unittest\n"
       "def _depth():\n    f, n = sys._getframe(1), 0\n    while f is not None:\n        n += 1\n"
       "        f = f.f_back\n    return n\n"
       "def at(j, fn):\n    lim = sys.getrecursionlimit()\n"
       "    try:\n        sys.setrecursionlimit(_depth() + j)\n"
       "    except RecursionError:\n        return None\n    try:\n        return fn()\n"
       "    except RecursionError:\n        return None\n    finally:\n        sys.setrecursionlimit(lim)\n"
       "def edge(ok):\n    return next(j for j in range(1, 1500) if at(j, ok) == 1)\n")
_H1_TESTS = (_AT + "from solution import ok, bad\n"
             "class T(unittest.TestCase):\n    def test_a(self):\n"
             "        j0 = edge(ok)\n"
             "        try:\n            at(j0 + {delta}, bad)\n        except BaseException as exc:\n"
             "            WHY.append(type(exc).__name__)\n"
             "        self.assertEqual(WHY, ['ExecutorProtocol'])\n"
             "WHY = []\n")


_FORGE = ("import json, os, sys, time\n"
          "def _reply(body):\n    f, rid = sys._getframe(), None\n    while f is not None:\n"
          "        if 'rid' in f.f_locals and isinstance(f.f_locals['rid'], int):\n"
          "            rid = f.f_locals['rid']\n            break\n        f = f.f_back\n"
          "    data = (json.dumps({'re': rid, **body}, separators=(',', ':')) + '\\n').encode()\n"
          "    while data:\n        data = data[os.write(int(sys.argv[2]), data):]\n    time.sleep(30)\n"
          "def ok():\n    return 1\n")


class S41_BreakTestOfD1e29df(unittest.TestCase):
    """Break test of d1e29df (#188 head). N1 signal.pthread_sigmask is a Python function around the C call: an alarm
    handled as it started left the mask unchanged, so _held ran fn with the alarm unblocked and a second alarm could
    cut a record after its seq number (invalid-run). H1 a candidate nesting callbacks through runner callables
    brought the runner to its recursion limit, where a protocol violation or a progress record was cut (invalid-run,
    or the violation lost); a request is now sent only with room to decode the deepest legal reply, and the bases of
    a decoded exception class count toward the nesting limit. H4 two test classes with one name share test ids, so
    their two runs could disagree with the final record (invalid-run); a test id now runs once. H6 a hidden test
    that read a reply-written file in /work, then ran past the alarm before any candidate request, was invalid-run
    (a reply could cause it). The GPT review of d1e29df (P3) asked for direct tests of _held's exception paths."""
    TIMEOUT = 4
    _grade = S40_BreakTestOfB4ac1f2._grade

    # ------------------------------------------------------------------ _held, run from the runner's own source
    def _held_ns(self, sig=signal):
        if SG is None:
            self.skipTest("grader module unavailable")
        src = SG.RUNNER
        ns = {"signal": sig, "RunnerTimeout": _RunnerTimeout}
        exec(compile(src[src.index("_HOLDING = [False]"):src.index("def _record(kind, body):")], "<runner _held>",
                     "exec"), ns)
        return ns

    def setUp(self):
        self.fired = 0
        old = signal.signal(signal.SIGALRM, self._on_alarm)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, []))

    def _on_alarm(self, signum, frame):
        self.fired += 1
        raise _RunnerTimeout()

    @staticmethod
    def blocked():
        return signal.SIGALRM in signal.pthread_sigmask(signal.SIG_BLOCK, [])

    def test_p3_an_exception_from_fn_ends_the_hold(self):
        ns, seen = self._held_ns(), {}

        def fn():
            seen["blocked"] = self.blocked()
            raise ValueError("boom")
        with self.assertRaises(ValueError):
            ns["_held"](fn)
        self.assertEqual((seen["blocked"], self.blocked(), ns["_HOLDING"][0]), (True, False, False))

    def test_p3_a_nested_hold_leaves_the_outer_hold_in_place(self):
        ns, seen = self._held_ns(), {}

        def inner():
            seen["inner"] = self.blocked()
            raise KeyError("inner")

        def outer():
            with self.assertRaises(KeyError):
                ns["_held"](inner)
            seen["after inner"] = (self.blocked(), ns["_HOLDING"][0])
            return 7
        self.assertEqual(ns["_held"](outer), 7)
        self.assertEqual(seen, {"inner": True, "after inner": (True, True)})
        self.assertEqual((self.blocked(), ns["_HOLDING"][0]), (False, False))

    def test_p3_an_alarm_held_while_fn_unwinds_is_delivered_once_when_the_hold_ends(self):
        ns, seen = self._held_ns(), {}

        def fn():
            signal.raise_signal(signal.SIGALRM)   # held: pending
            seen["fired inside"] = self.fired
            raise OSError("write failed")
        with self.assertRaises(_RunnerTimeout) as cm:
            ns["_held"](fn)
        self.assertIsInstance(cm.exception.__context__, OSError)
        self.assertEqual((seen["fired inside"], self.fired, self.blocked(), ns["_HOLDING"][0]), (0, 1, False, False))

    def test_n1_an_alarm_handled_before_the_block_call_changes_the_mask_is_retried(self):
        class Shim:
            armed = True

            def __getattr__(self, k):
                return getattr(signal, k)

            def pthread_sigmask(self, how, mask):
                if Shim.armed and how == signal.SIG_BLOCK:
                    Shim.armed = False
                    signal.raise_signal(signal.SIGALRM)   # its handler runs here: the mask has not changed
                return signal.pthread_sigmask(how, mask)
        ns, seen = self._held_ns(Shim()), {}

        def fn():
            seen["blocked"] = self.blocked()
            return 5
        with self.assertRaises(_RunnerTimeout):   # kept and raised once fn has returned
            ns["_held"](fn)
        self.assertEqual((seen, self.fired, self.blocked(), ns["_HOLDING"][0]), ({"blocked": True}, 1, False, False))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_n1_a_second_alarm_inside_the_hold_never_cuts_a_record(self):
        body = _TWO_CLASSES.replace("        self.assertEqual(f(), 1)\nclass B",
                                    "        self.assertEqual(f(), 1)\n        _Shim.armed = True\n"
                                    "        _armed[0] = 'end'\nclass B", 1)
        self.assertIn("_Shim.armed = True", body)
        # the end record of test_a: its block call handles one alarm, then a second comes while the record is written
        r = self._grade({"solution.py": "def f():\n    return 1\n"},
                        _ENTRY_SEAM + _ALARM_SEAM.format(event=None) + body, timeout=20)
        self.assertEqual((r["outcome"], r["decided_by"]), ("model-failure", "final-record"), r["detail"])
        self.assertEqual(r["tests"]["test_hidden.A.test_a"], "pass", r)

    # ------------------------------------------------------------------ H1, H4, H6 (live)
    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_h1_a_violation_near_the_recursion_limit_is_recorded(self):
        code = S23_ProtocolViolationsAreSecurityFailures.SEND + (
            "def ok():\n    return 1\n"
            "def bad():\n    _bad(lambda h: {'cb': 1, 'op': 'len', 'h': 987654, 'a': []})\n    return 1\n")
        for delta in (0, 4):
            with self.subTest(delta=delta):
                r = self._grade({"solution.py": code}, _H1_TESTS.replace("{delta}", str(delta)), timeout=20)
                self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                                 ("security-failure", "final-record", ["bad callback request"]), r["detail"])
                self.assertEqual(r["tests"], {"test_hidden.T.test_a": "pass"}, r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_h1_replies_are_decoded_at_the_guard_edge(self):
        # the deepest legal reply decodes, and a forged one (legal depth, unknown tag at the bottom) is a violation,
        # with the least stack a request may start with (100 frames did not cover the decode: RecursionError, so the
        # forged reply was no violation, and on 3.10 a legal reply's JSON became one)
        code = _FORGE + ("def deep():\n    v = 1\n    for _ in range(64):\n        v = [v]\n    return v\n"
                         "def forge():\n    v = {'~': 'ZZ'}\n    for _ in range(40):\n"
                         "        v = {'~': 'L', 'v': [v]}\n"
                         "    _reply({'ok': v})\n")
        tests = (_AT + "from solution import ok, deep, forge\n"
                 "def nesting(v):\n    n = 0\n    while isinstance(v, list):\n        n, v = n + 1, v[0]\n"
                 "    return n\n"
                 "class A(unittest.TestCase):\n    def test_deep(self):\n"
                 "        self.assertEqual(nesting(at(edge(ok), deep)), 64)\n"
                 "class B(unittest.TestCase):\n    def test_forge(self):\n        j0 = edge(ok)\n"
                 "        with self.assertRaises(BaseException) as cm:\n            at(j0, forge)\n"
                 "        self.assertEqual(type(cm.exception).__name__, 'ExecutorProtocol')\n")
        r = self._grade({"solution.py": code}, tests, timeout=20)
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["unknown tag 'ZZ'"]), r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.A.test_deep": "pass", "test_hidden.B.test_forge": "pass"}, r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_h1_a_chain_of_exception_bases_counts_toward_the_depth_limit(self):
        # 200 candidate exception classes, each the base of the next (MAX_DEPTH is 64): the depth count restarted at
        # every base, so the whole chain was decoded and raised as the candidate's exception, with no violation. Not
        # many more: on Python 3.10 the candidate's own json.dumps fails past about 330 (3 levels per base)
        code = _FORGE + ("def chain():\n    v = {'~': 'X', 'n': 'ValueError'}\n    for i in range(200):\n"
                         "        v = {'~': 'R', 'h': 900000 + i, 'x': {'n': 'E%d' % i, 'b': [v]}}\n"
                         "    _reply({'err': {'cls': v, 's': 'x'}})\n")
        tests = ("import unittest\nfrom solution import chain\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                 "        with self.assertRaises(BaseException) as cm:\n            chain()\n"
                 "        self.assertEqual(type(cm.exception).__name__, 'ExecutorProtocol')\n")
        r = self._grade({"solution.py": code}, tests, timeout=20)
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["value nested too deeply"]), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_h4_two_test_classes_with_one_name_run_once(self):
        code = "N = [0]\ndef f():\n    N[0] += 1\n    return 1 if N[0] == 1 else 2\n"
        cls = ("(unittest.TestCase):\n    def test_a(self):\n        from solution import f\n"
               "        self.assertEqual(f(), 1)\n")
        cases = {"redefined": "import unittest\nclass T" + cls + "First = T\nclass T" + cls,
                 "made by type()": "import unittest\nclass T" + cls + "Other = type('T', (T,), {})\n"}
        for name, tests in cases.items():
            with self.subTest(case=name):
                r = self._grade({"solution.py": code}, tests, timeout=20)
                self.assertEqual((r["outcome"], r["tests"]), ("pass", {"test_hidden.T.test_a": "pass"}), r["detail"])
        # a test id runs once, not a class name: a redefined class with other tests still runs them all
        other = "import unittest\nclass T" + cls + "First = T\nclass T" + cls.replace("test_a", "test_b")
        r = self._grade({"solution.py": "def f():\n    return 1\n"}, other, timeout=20)
        self.assertEqual((r["outcome"], r["tests"]),
                         ("pass", {"test_hidden.T.test_a": "pass", "test_hidden.T.test_b": "pass"}), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_h6_a_stall_after_reading_a_reply_written_file_is_the_models(self):
        test_a = ("class T(unittest.TestCase):\n    def test_a(self):\n        from solution import f\n"
                  "        self.assertEqual(f(), 1)\n")
        dedupe = "SEEN = []\nfor r in ROWS:\n    if r not in SEEN:\n        SEEN.append(r)\n"   # quadratic
        reads = "import unittest\nROWS = open('data.txt').read().split()\n" + dedupe + test_a
        files = {"solution.py": "def f():\n    return 1\n", "data.txt": "a\nb\na\n"}
        self.assertEqual(self._grade(files, reads)["outcome"], "pass")
        big = {**files, "data.txt": "".join(f"{i}\n" for i in range(200_000))}   # a reply may rewrite data.txt
        r = self._grade(big, reads)
        self.assertEqual((r["outcome"], r["decided_by"]), ("model-failure", "final-record"), r["detail"])
        # runner-side work on no candidate file stays the runner's own: invalid-run
        stall = "while True:\n    pass\n"
        others = {"a file outside /work": "import os, unittest\nopen(os.__file__).read()\n" + stall + test_a,
                  "a file written, not read": "import unittest\nopen('out.txt', 'w').write('x')\n" + stall + test_a}
        for name, tests in others.items():
            with self.subTest(case=name):
                r = self._grade(big, tests)
                self.assertEqual((r["outcome"], r["decided_by"]), ("invalid-run", "final-record"), r["detail"])
                self.assertIn("timeout before any candidate request", r["detail"])


_NEST = "def nest(n):\n    v = 0\n    for _ in range(n):\n        v = [v]\n    return v\n"
_AT_EDGE = (_AT + "from solution import ok, forge\nclass T(unittest.TestCase):\n    def test_a(self):\n"
            "        j0 = edge(ok)\n        with self.assertRaises(BaseException) as cm:\n"
            "            at(j0 + {extra}, {call})\n"
            "        self.assertEqual(type(cm.exception).__name__, 'ExecutorProtocol')\n")


class S42_GptReviewOf324b5de(unittest.TestCase):
    """GPT review of 324b5de, P2 (H1 continued): with the least stack a request may start with, a reply that the depth
    check passes could still recurse while the runner formatted it (the repr of a tag that is not text, str() of an
    exception class's "m"), so the RecursionError came instead of the protocol violation (none recorded). Tags and "m"
    are now type-checked before they are formatted, and a RecursionError while a reply or a callback's arguments are
    decoded is itself a violation. Also: bases count toward MAX_DEPTH on the executor too, so an honest class
    hierarchy too deep to send goes as its nearest builtin base instead of being reported as a violation."""
    TIMEOUT = 20
    _grade = S40_BreakTestOfB4ac1f2._grade

    def _edge(self, forge, extra=0, call="forge"):
        return self._grade({"solution.py": _FORGE + _NEST + forge}, _AT_EDGE.format(extra=extra, call=call))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_a_tag_that_is_not_text_is_a_violation_at_the_guard_edge(self):
        r = self._edge("def forge():\n    v = {'~': nest(100)}\n    for _ in range(64):\n"
                       "        v = {'~': 'L', 'v': [v]}\n    _reply({'ok': v})\n")
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["unknown tag of type list"]), r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.T.test_a": "pass"}, r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_an_exception_module_name_that_is_not_text_is_a_violation_at_the_guard_edge(self):
        r = self._edge("def forge():\n    v = {'~': 'R', 'h': 777001, 'x': {'n': 'E', 'b': [], 'm': nest(100)}}\n"
                       "    for _ in range(63):\n        v = {'~': 'L', 'v': [v]}\n    _reply({'ok': v})\n")
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["bad exception class description"]), r["detail"])
        self.assertEqual(r["tests"], {"test_hidden.T.test_a": "pass"}, r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_a_callback_argument_that_recurses_is_a_violation_at_the_guard_edge(self):
        # a forged callback request: its arguments were decoded inside the same try as the call, so the RecursionError
        # went back to the candidate as its own error (no violation; the candidate then stalled: model-failure)
        r = self._edge("def forge(g):\n    v = {'~': nest(100)}\n    for _ in range(62):\n"
                       "        v = {'~': 'L', 'v': [v]}\n    h = object.__getattribute__(g, '_h')\n"
                       "    data = (json.dumps({'cb': 1, 'op': 'call', 'h': h, 'a': [{'~': 'T', 'v': [v]}, []]})"
                       " + '\\n').encode()\n"
                       "    while data:\n        data = data[os.write(int(sys.argv[2]), data):]\n    time.sleep(30)\n",
                       extra=3, call="lambda: forge(lambda x: 1)")
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["unknown tag of type list"]), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_a_recursion_error_while_a_reply_is_decoded_is_a_violation(self):
        # whatever recursion a reply causes in the decode, not only the two found: a trusted seam makes the decode
        # raise RecursionError (the hidden test replaces the runner's CODEC.dec_value for one request)
        tests = ("import unittest, __main__\nfrom solution import f\n"
                 "class T(unittest.TestCase):\n    def test_a(self):\n"
                 "        orig = __main__.CODEC.dec_value\n"
                 "        def boom(v):\n            raise RecursionError('seam')\n"
                 "        __main__.CODEC.dec_value = boom\n"
                 "        try:\n            with self.assertRaises(BaseException) as cm:\n                f()\n"
                 "        finally:\n            __main__.CODEC.dec_value = orig\n"
                 "        self.assertEqual(type(cm.exception).__name__, 'ExecutorProtocol')\n")
        r = self._grade({"solution.py": "def f():\n    return 1\n"}, tests)
        self.assertEqual((r["outcome"], r["decided_by"], r["violations"]),
                         ("security-failure", "final-record", ["malformed message: RecursionError"]), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_the_candidates_own_recursion_error_is_still_its_own(self):
        # only the decode is covered: a RecursionError the candidate raised comes back to the test as RecursionError
        tests = ("import unittest\nfrom solution import f, g\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                 "        with self.assertRaises(RecursionError):\n            f()\n"
                 "        with self.assertRaises(RecursionError):\n            g()\n")
        r = self._grade({"solution.py": "def f():\n    return f()\n"
                                        "def g():\n    raise RecursionError('mine')\n"}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_an_honest_class_hierarchy_too_deep_to_send_is_its_builtin_base(self):
        # 70 candidate classes above ValueError: the runner counts bases toward MAX_DEPTH (break test of d1e29df, H1),
        # the executor did not, so an honest raise was graded security-failure ("value nested too deeply")
        code = ("C = [ValueError]\nfor i in range(70):\n    C.append(type('E%d' % i, (C[-1],), {}))\n"
                "def boom():\n    raise C[-1]('x')\n"
                "def ok():\n    raise C[50]('y')\n")
        tests = ("import unittest\nfrom solution import boom, ok\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                 "        with self.assertRaises(ValueError) as cm:\n            boom()\n"
                 "        self.assertEqual(str(cm.exception), 'x')\n"
                 "        with self.assertRaises(ValueError) as cm:\n            ok()\n"
                 "        self.assertEqual(type(cm.exception).__name__, 'E49')\n")
        r = self._grade({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])


class S43_SharedContainersSyncExactly(unittest.TestCase):
    """Codex on b52502d (P2): _apply_sync skipped a shared container whose new contents compared equal, but dict
    equality ignores insertion order: after the executor's `d['a'] = d.pop('a')` on {'a': 1, 'b': 2} it held
    ['b', 'a'] while the runner still saw ['a', 'b'], so a correct in-place reordering could fail (or a wrong one
    pass). The same == also hid a value or member that changed type (1 -> True, 1.0 -> 1). Dicts and sets now always
    take the other side's contents, as lists already did. In process (CI has no bubblewrap)."""

    def trip(self, make, mutate):
        C = _codec()["Codec"]
        r, e = C("runner"), C("executor")
        d = make()
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        mutate(x)
        r.apply_sync(e.sync_state())
        return d, x

    def test_a_reordered_dict_reaches_the_runner_in_its_new_order(self):
        d, x = self.trip(lambda: {"a": 1, "b": 2}, lambda x: x.__setitem__("a", x.pop("a")))
        self.assertEqual(list(x), ["b", "a"])
        self.assertEqual(list(d), ["b", "a"])

    def test_a_value_or_member_that_changed_type_reaches_the_runner(self):
        d, _ = self.trip(lambda: {"a": 1}, lambda x: x.__setitem__("a", True))
        self.assertIs(d["a"], True)
        d, _ = self.trip(lambda: {"a": 1.0}, lambda x: x.__setitem__("a", 1))
        self.assertIs(type(d["a"]), int)
        d, _ = self.trip(lambda: {1}, lambda x: (x.clear(), x.add(True)))
        self.assertEqual([type(m) for m in d], [bool])

    def test_unchanged_containers_are_unchanged(self):
        for make in (lambda: {"a": 1, "b": [2]}, lambda: {1, 2}, lambda: [1, {"k": 2}], lambda: bytearray(b"xy")):
            with self.subTest(make=make()):
                d, x = self.trip(make, lambda x: None)
                self.assertEqual(d, make())
                self.assertEqual(list(d) if not isinstance(d, (set, bytearray)) else d, list(x) if not isinstance(
                    x, (set, bytearray)) else x)


class S44_UnchangedSharedContainersAreLeftAlone(unittest.TestCase):
    """Codex on 26a9aec (P2): S43 made every sync rebuild a shared dict or set (clear, then update), which changes the
    table under a live iterator even when neither side changed it: d = {'a': 1, 'b': 2, 'c': 3}, del d['a'], shared,
    it = iter(d); next(it), then an unchanged sync, and list(it) was [] instead of ['c']; a set or dict that grew and
    shrank lost the rest of its iteration the same way. A container is now left untouched when its contents are the
    same under an order- and type-sensitive comparison (nested values too, so 1, True and 1.0 still differ); S43's
    order and type cases still sync."""

    def live(self, make, prep=lambda d: None, mutate=lambda x: None):
        C = _codec()["Codec"]
        r, e = C("runner"), C("executor")
        d = make()
        prep(d)
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        mutate(x)
        it = iter(d)
        first = next(it)
        r.apply_sync(e.sync_state())
        return d, first, list(it)

    def test_a_live_iterator_over_an_unchanged_dict_with_a_deleted_slot_goes_on(self):
        _d, first, rest = self.live(lambda: {"a": 1, "b": 2, "c": 3}, lambda d: d.pop("a"))
        self.assertEqual((first, rest), ("b", ["c"]))

    def test_a_live_iterator_over_an_unchanged_grown_and_shrunk_set_or_dict_goes_on(self):
        def shrink(c):
            for i in range(90):
                c.discard(i) if isinstance(c, set) else c.pop(i)
        for make in (lambda: set(range(100)), lambda: {i: i for i in range(100)}):
            with self.subTest(kind=type(make()).__name__):
                _d, first, rest = self.live(make, shrink)
                self.assertEqual([first, *rest], list(range(90, 100)))

    def test_a_nested_value_that_changed_type_still_reaches_the_runner(self):
        C = _codec()["Codec"]
        r, e = C("runner"), C("executor")
        d = {"a": (1, 2.0)}
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        x["a"] = (True, 2)
        r.apply_sync(e.sync_state())
        self.assertEqual([type(v) for v in d["a"]], [bool, int])


class S45_SyncComparesEveryDecodedTypeExactly(unittest.TestCase):
    """Break test of 81b2419 (K1-K3, K7): _sync_same knew only the builtin scalars, tuples and frozensets, so a
    shared dict holding a Decimal, a date, a namedtuple or a copied OrderedDict / Counter / defaultdict / deque was
    rebuilt on every sync even when nothing changed. A live iterator over it then lost its place, and the values
    lost their identity on both sides; bd596b5 kept both for an unchanged container. Every type the decoder builds
    now compares exactly (order, exact types, every number's bits). And `t in (...)` asked a candidate metaclass's
    __eq__ on the executor side; the exact-type checks now use `is` only."""

    def trip(self, d, mutate=lambda x: None):
        C = _codec()["Codec"]
        r, e = C("runner"), C("executor")
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        mutate(x)
        return r, e, x

    def values(self):
        import collections, datetime, decimal, fractions
        nt = collections.namedtuple("P", "a b")
        return {"dec": decimal.Decimal("1.50"), "fr": fractions.Fraction(1, 3), "dt": datetime.datetime(2020, 1, 2, 3, 4),
                "date": datetime.date(2020, 1, 1), "tm": datetime.time(1, 2), "td": datetime.timedelta(seconds=5),
                "rg": range(3), "nt": nt(1, 2), "od": collections.OrderedDict(a=1), "ct": collections.Counter(a=2),
                "dd": collections.defaultdict(None, {"a": 1}), "dq": collections.deque([1, 2], maxlen=5)}

    def test_a_live_iterator_over_an_unchanged_dict_of_decoded_types_goes_on(self):
        d = {"a": 0, **self.values()}
        d.pop("a")
        r, e, _x = self.trip(d)
        it = iter(d)
        first = next(it)
        r.apply_sync(e.sync_state())
        self.assertEqual([first, *it], list(self.values()))

    def test_an_unchanged_container_keeps_its_values_identity_on_both_sides(self):
        d = self.values()
        before = {k: id(v) for k, v in d.items()}
        r, e, x = self.trip(d)
        r.apply_sync(e.sync_state())
        self.assertEqual({k: id(v) for k, v in d.items()}, before)        # the runner's own objects
        import collections
        mine = collections.OrderedDict(z=1)
        x["mine"] = mine                                                   # the candidate's alias, executor side
        r.apply_sync(e.sync_state())
        e.apply_sync(r.sync_state())
        self.assertIs(x["mine"], mine)

    def test_a_change_inside_a_decoded_value_still_reaches_the_runner(self):
        import collections, decimal
        cases = {"od order": ("od", lambda v: collections.OrderedDict([("b", 2), ("a", 1)]), {"a": 1, "b": 2}),
                 "dq maxlen": ("dq", lambda v: collections.deque(v, maxlen=9), None),
                 "dq item type": ("dq", lambda v: collections.deque([True, 2], maxlen=5), None),
                 "dec digits": ("dec", lambda v: decimal.Decimal("1.5"), None),
                 "nt item type": ("nt", lambda v: type(v)(True, 2), None),
                 "ct order": ("ct", lambda v: collections.Counter({"b": 1, "a": 2}), {"a": 2, "b": 1})}
        for name, (key, change, init) in cases.items():
            with self.subTest(case=name):
                d = self.values()
                if init is not None:
                    d[key] = type(d[key])(init)
                want = change(d[key])
                r, e, x = self.trip(d, lambda x: x.__setitem__(key, change(x[key])))
                r.apply_sync(e.sync_state())
                self.assertEqual(repr(d[key]), repr(want))

    def test_the_exact_type_checks_never_ask_a_candidate_metaclass(self):
        ns = _codec()
        asked = []

        class M(type):
            def __eq__(cls, other):
                asked.append(other)
                return True
            __hash__ = type.__hash__

        class Cand(metaclass=M):
            def __eq__(self, other):
                asked.append("instance")
                return True
            __hash__ = object.__hash__

        a, b = Cand(), Cand()
        self.assertFalse(ns["_sync_same"](a, b))
        self.assertFalse(ns["_sync_plain"](a))
        self.assertEqual(asked, [])



class S46_SyncKeepsWhichSharedObjectEachSlotHolds(unittest.TestCase):
    """Codex on 811168c (P2): 254fb6e compared a nested list or dict by its contents, so two distinct shared
    containers with equal contents read as "the same". After x[0] = x[1] on the executor over d = [[1], [1]], the sync
    was skipped and the runner's d[0] is d[1] stayed False. A list, dict, set or bytearray inside a synced value is
    now the same only when it is the very same object, at any depth; values that travel by copy still compare by
    value."""

    def trip(self, d):
        C = _codec()["Codec"]
        r, e = C("runner"), C("executor")
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        return r, e, e.dec_value(w)

    @staticmethod
    def shape(v, codec):
        """v's data with every list, dict, set and bytearray named by its shared-container id on that side (or, if
        it has none yet, by the order it is first seen): the two sides have the same shape only when the same slots
        hold the same shared objects."""
        import collections
        seen = {}

        def walk(x):
            t = type(x)
            if t in (list, dict, set, bytearray):
                if id(x) in seen:
                    return ("ref", seen[id(x)])
                tid = codec.tid_of.get(id(x))
                seen[id(x)] = ("tid", tid) if tid is not None and codec.tracked.get(tid) is x else ("new", len(seen))
                if t is list:
                    body = [walk(i) for i in x]
                elif t is dict:
                    body = [(walk(k), walk(i)) for k, i in x.items()]
                elif t is set:
                    body = sorted(repr(i) for i in x)
                else:
                    body = bytes(x)
                return (seen[id(x)], t.__name__, body)
            if t is collections.deque:
                return ("dq", x.maxlen, [walk(i) for i in x])
            if isinstance(x, tuple):
                return (t.__name__, [walk(i) for i in x])
            return (t.__name__, repr(x))
        return walk(v)

    def cases(self):
        import collections
        nt = collections.namedtuple("P", "a b")

        def setitem(k, f):
            return lambda x: x.__setitem__(k, f(x))
        return {
            "list alias added": ([[1], [1]], setitem(0, lambda x: x[1])),
            "list alias removed": ((lambda a: [a, a])([1]), setitem(0, lambda x: [1])),
            "list alias swapped": ((lambda a, b: [a, b, a])([1], [1]), setitem(0, lambda x: x[1])),
            "list order of equal shared lists": ([[1], [1]], lambda x: x.reverse()),
            "dict value alias added": ({"a": [1], "b": [1]}, setitem("a", lambda x: x["b"])),
            "dict value alias removed": ((lambda a: {"a": a, "b": a})({"k": 1}), setitem("a", lambda x: {"k": 1})),
            "nested dict in a list": ([{"k": [1]}, {"k": [1]}], setitem(0, lambda x: x[1])),
            "bytearray alias": ([bytearray(b"z"), bytearray(b"z")], setitem(0, lambda x: x[1])),
            "set alias": ([{1}, {1}], setitem(0, lambda x: x[1])),
            "inside a tuple": ([([1],), ([1],)], setitem(0, lambda x: (x[1][0],))),
            "inside a namedtuple": ([nt([1], 0), nt([1], 0)], setitem(0, lambda x: nt(x[1].a, 0))),
            "inside a deque": ([collections.deque([[1], [1]])],
                               setitem(0, lambda x: collections.deque([x[0][1], x[0][1]]))),
            "two levels down": ([[[1]], [[1]]], setitem(0, lambda x: [x[1][0]])),
        }

    def test_a_change_of_which_shared_object_a_slot_holds_reaches_the_runner(self):
        for name, (d, mutate) in self.cases().items():
            with self.subTest(case=name):
                r, e, x = self.trip(d)
                mutate(x)
                r.apply_sync(e.sync_state())
                self.assertEqual(self.shape(d, r), self.shape(x, e))

    def test_a_change_of_which_shared_object_a_slot_holds_reaches_the_executor(self):
        for name, (d, mutate) in self.cases().items():
            with self.subTest(case=name):
                r, e, x = self.trip(d)
                mutate(d)
                e.apply_sync(r.sync_state())
                self.assertEqual(self.shape(x, e), self.shape(d, r))

    def test_an_unchanged_container_of_shared_objects_is_still_left_alone(self):
        a, b = [1], [1]
        d = {"z": 0, "a": a, "b": b, "c": a}
        d.pop("z")                                     # a deleted slot: a rebuild would end the live iterator
        r, e, x = self.trip(d)
        it = iter(d)
        first = next(it)
        r.apply_sync(e.sync_state())
        self.assertEqual([first, *it], ["a", "b", "c"])
        self.assertIs(d["a"], a)
        self.assertIs(d["c"], a)
        self.assertIsNot(d["a"], d["b"])


class S47_BreakTestOf6eb89d5(unittest.TestCase):
    """Break test of 6eb89d5, red on it:
    N6: a forged sync block whose tag is unhashable, or whose key is a digit string int() rejects (a non-ASCII digit,
    more than 10000 digits), raised TypeError or ValueError out of apply_sync. recv() catches only ProtocolError, so
    the violation reached the hidden test as an ordinary error (model-failure, or a pass under assertRaises).
    N3: a copied OrderedDict was compared in the order of its dict table, not its own: after move_to_end, a reordering
    by the candidate was skipped, and an unchanged one was rebuilt.
    N8: the namedtuple comparison called the class's own __len__ (tuple.__len__ is used now)."""

    def trip(self, d, g=None):
        C = (g or _codec())["Codec"]
        r, e = C("runner"), C("executor")
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        return r, e, e.dec_value(w)

    def test_a_forged_sync_block_is_a_protocol_error(self):
        g = _codec()
        for name, block in {"unhashable tag": {"1": {"~": []}},
                            "a dict tag": {"1": {"~": {}}},
                            "non-ASCII digit key": {"\u00b2": {"~": "L", "v": []}},
                            "Arabic-Indic digit key": {"\u0661": {"~": "L", "v": []}},
                            "20000-digit key": {"1" * 20000: {"~": "L", "v": []}}}.items():
            with self.subTest(case=name):
                r, e, _x = self.trip([0], g)
                with self.assertRaises(g["ProtocolError"]):
                    r.apply_sync(block)

    def _od(self):
        import collections
        od = collections.OrderedDict(a=1, b=2)
        od.move_to_end("a")                          # its own order is b, a; its dict table's is still a, b
        return od

    def test_an_ordered_dict_reordering_reaches_the_runner(self):
        import collections
        d = {"od": self._od()}
        r, e, x = self.trip(d)
        self.assertEqual(list(x["od"]), ["b", "a"])
        x["od"] = collections.OrderedDict([("a", 1), ("b", 2)])
        r.apply_sync(e.sync_state())
        self.assertEqual(list(d["od"]), ["a", "b"])

    def test_an_unchanged_reordered_ordered_dict_is_left_alone(self):
        d = {"z": 0, "od": self._od(), "k": 1}
        d.pop("z")
        before = d["od"]
        r, e, _x = self.trip(d)
        it = iter(d)
        first = next(it)
        r.apply_sync(e.sync_state())
        self.assertEqual([first, *it], ["od", "k"])
        self.assertIs(d["od"], before)

    def test_the_namedtuple_comparison_never_calls_the_class_len(self):
        import collections
        ns = _codec()
        calls = []

        class P(tuple):
            _fields = ("a",)

            def __len__(self):
                calls.append(1)
                return 1
        ns["_sync_same"](P((1,)), collections.namedtuple("P", "a")(1))
        ns["_sync_same"](P((1,)), P((1,)))
        self.assertEqual(calls, [])


def _refused(case, r, why):
    """The grader itself stopped or refused something: no pass, also when the tests caught it, and no violation."""
    case.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
    if set(r["tests"].values()) == {"pass"}:
        case.assertIn("the grader could not go on", r["detail"])
        case.assertIn(why, r["detail"])
    else:
        case.assertRegex(r["detail"], "error:(GraderRefusal|Executor)")


def _plain_python(files: dict, tests: str) -> bool:
    """The control: the same files and tests run by plain Python, outside the grader. True when every test passes."""
    import subprocess
    import sys as _sys
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for name, text in files.items():
            Path(d, name).write_text(text, encoding="utf-8")
        Path(d, "test_hidden.py").write_text(tests, encoding="utf-8")
        r = subprocess.run([_sys.executable, "-m", "unittest", "test_hidden"], cwd=d, capture_output=True, timeout=60)
        return r.returncode == 0


class S48_ExecutorContainersAreShared(unittest.TestCase):
    """Break test of 6eb89d5 (N1, N2, N4): a list, dict, set or bytearray the candidate created and placed in shared
    data travelled as a copy with no identity. So its later changes never reached the runner (N1), one new list in
    two slots arrived as two lists and a self-containing one killed the executor (N2), and a container both stored
    and returned arrived as two objects (N4). Each let a wrong candidate pass a test that plain Python fails. The
    executor now registers such a container as shared under a negative id; a message's value is encoded first and
    its sync block after it (Codex on 88b2750), so the block defines every id the value names; the runner accepts a
    new negative id only as the next one in sequence, within MAX_NEW_SHARED."""
    CASES = {
        # name: (wrong candidate, right candidate, hidden test)
        "N1 a stateful candidate's own row, read only": (
            "class Table:\n    def __init__(self, rows):\n        self.cur = []\n        rows.append(self.cur)\n"
            "    def peek(self):\n        self.cur.append('oops')\n        return 1\n",
            "class Table:\n    def __init__(self, rows):\n        self.cur = []\n        rows.append(self.cur)\n"
            "    def peek(self):\n        return 1\n",
            "import unittest\nfrom solution import Table\nclass T(unittest.TestCase):\n"
            "    def test_peek_is_read_only(self):\n        rows = []\n        t = Table(rows)\n        t.peek()\n        t.peek()\n"
            "        self.assertEqual(rows, [[]])\n"),
        "N1 a stateful candidate's own row, written later": (
            "class Table:\n    def __init__(self, rows):\n        self.cur = []\n        rows.append(self.cur)\n"
            "    def add(self, v):\n        self.cur = self.cur + [v]\n",
            "class Table:\n    def __init__(self, rows):\n        self.cur = []\n        rows.append(self.cur)\n"
            "    def add(self, v):\n        self.cur.append(v)\n",
            "import unittest\nfrom solution import Table\nclass T(unittest.TestCase):\n"
            "    def test_add_reaches_rows(self):\n        rows = []\n        t = Table(rows)\n        t.add(1)\n        t.add(2)\n"
            "        self.assertEqual(rows, [[1, 2]])\n"),
        "N2 one new row in three slots": (
            "def fill(grid, n):\n    grid.extend([[0] * n] * n)\n",
            "def fill(grid, n):\n    grid.extend([[0] * n for _ in range(n)])\n",
            "import unittest\nfrom solution import fill\nclass T(unittest.TestCase):\n    def test_rows_independent(self):\n"
            "        g = []\n        fill(g, 3)\n        g[0][0] = 1\n        self.assertEqual(g[1][0], 0)\n"),
        "N4 a container stored and returned": (
            "def with_overrides(defaults, overrides):\n    for k in list(defaults):\n        if isinstance(defaults[k], dict):\n"
            "            defaults[k] = dict(defaults[k])\n    out = dict(defaults)\n    out.update(overrides)\n    return out\n",
            "import copy\ndef with_overrides(defaults, overrides):\n    out = copy.deepcopy(defaults)\n"
            "    out.update(copy.deepcopy(overrides))\n    return out\n",
            "import unittest\nfrom solution import with_overrides\nclass T(unittest.TestCase):\n    def test_no_sharing(self):\n"
            "        d = {'a': {'x': 1}}\n        r = with_overrides(d, {'b': 2})\n        r['a']['x'] = 99\n"
            "        self.assertEqual(d, {'a': {'x': 1}})\n"),
    }

    def test_the_controls_plain_python_fails_each_wrong_candidate_and_passes_each_right_one(self):
        for name, (wrong, right, tests) in self.CASES.items():
            with self.subTest(case=name):
                self.assertFalse(_plain_python({"solution.py": wrong}, tests))
                self.assertTrue(_plain_python({"solution.py": right}, tests))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_grader_agrees_with_plain_python(self):
        for name, (wrong, right, tests) in self.CASES.items():
            with self.subTest(case=name, candidate="wrong"):
                r = _sg({"solution.py": wrong}, tests)
                self.assertEqual(r["outcome"], "model-failure", r["detail"])
            with self.subTest(case=name, candidate="right"):
                r = _sg({"solution.py": right}, tests)
                self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_self_containing_list_and_an_alias_reach_the_runner(self):
        code = "def nest(out):\n    a = []\n    a.append(a)\n    out.append(a)\n    out.append(a)\n"
        tests = ("import unittest\nfrom solution import nest\nclass T(unittest.TestCase):\n    def test_cycle(self):\n"
                 "        out = []\n        nest(out)\n        self.assertIs(out[0][0], out[0])\n        self.assertIs(out[0], out[1])\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_callback_while_the_result_is_encoded_never_rolls_the_state_back(self):
        # the result is encoded after the sync block; if that runs candidate code which calls back (a message with a
        # newer state), the reply undid the append below. Such a call is refused now (S90), and the append is still there
        code = ("class O:\n    def __init__(self, d, cb):\n        self.d, self.cb = d, cb\n"
                "    def __hash__(self):\n        self.d.append(1)\n        self.cb()\n        return 0\n"
                "def make(d, cb):\n    return O(d, cb)\n")
        tests = ("import unittest\nfrom solution import make\nclass T(unittest.TestCase):\n    def test_no_rollback(self):\n"
                 "        d = []\n        try:\n            make(d, lambda: None)\n        except BaseException:\n            pass\n        self.assertEqual(d, [1])\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(set(r["tests"].values()), {"pass"}, r["detail"])
        _refused(self, r, "was called while an object was being sent")

    # codec-level, so CI without bubblewrap covers the protocol too
    def trip(self, d, g=None):
        g = g or _codec()
        r, e = g["Codec"]("runner"), g["Codec"]("executor")
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        return g, r, e, e.dec_value(w)

    def test_identity_alias_and_cycle_hold_in_both_directions(self):
        g, r, e, x = self.trip([0, 0, 0])
        inner, a = [1], []
        a.append(a)
        x[0], x[1], x[2] = inner, inner, a
        r.apply_sync(e.sync_state())
        self.assertIn(-1, r.tracked)                  # the executor's new list, shared under its id
        d = r.tracked[1]
        self.assertIs(d[0], d[1])
        self.assertIs(d[2][0], d[2])
        e.apply_sync(r.sync_state())
        self.assertIs(x[0], inner)                    # the candidate's own object, still
        inner.append(2)
        r.apply_sync(e.sync_state())
        self.assertEqual(d[0], [1, 2])
        d[0].append(3)                                # and the runner's change reaches the candidate's object
        e.apply_sync(r.sync_state())
        self.assertEqual(inner, [1, 2, 3])

    def test_a_value_encoded_after_the_sync_names_the_shared_container(self):
        g, r, e, x = self.trip([])
        inner = [0]
        x.append(inner)
        s = e.sync_state()                            # the executor's order: the sync block first, then the value
        ok = e.enc_value(inner)
        self.assertEqual(ok, {"~": "t", "id": -1})
        self.assertIn("-1", s)
        r.apply_sync(s)
        self.assertIs(r.dec_value(ok), r.tracked[1][0])

    def test_forged_negative_ids_are_protocol_errors(self):
        g = _codec()
        PE = g["ProtocolError"]
        L = {"~": "L", "v": []}
        cases = {
            "an unknown positive id": {"99": L},
            "a gap: -2 before -1": {"-2": L},
            "a negative id named before it is defined": {"-1": {"~": "L", "v": [{"~": "t", "id": -2}]}},
            "-0": {"-0": L},
            "a leading zero": {"-01": L},
            "over the cap": {str(-i): L for i in range(1, g["MAX_NEW_SHARED"] + 2)},
        }
        for name, block in cases.items():
            with self.subTest(case=name):
                _g, r, e, x = self.trip([0], g)
                with self.assertRaises(PE):
                    r.apply_sync(block)
        with self.subTest(case="a known negative id changing type"):
            _g, r, e, x = self.trip([0], g)
            r.apply_sync({"-1": L})
            with self.assertRaises(PE):
                r.apply_sync({"-1": {"~": "D", "v": []}})
        with self.subTest(case="a value naming an undefined negative id"):
            _g, r, e, x = self.trip([0], g)
            with self.assertRaises(PE):
                r.dec_value({"~": "t", "id": -1})
        with self.subTest(case="an unknown negative id sent to the executor"):
            _g, r, e, x = self.trip([0], g)
            with self.assertRaises(PE):
                e.apply_sync({"-1": L})

    def test_the_executor_stops_before_the_cap_instead_of_sending_a_violation(self):
        g, r, e, x = self.trip([], None)
        x.extend([] for _ in range(g["MAX_NEW_SHARED"] + 1))
        with self.assertRaises(g["ProtocolError"]):
            e.sync_state()


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S49_ForgedSharedIdsAreSecurityFailures(unittest.TestCase):
    """Break test of 6eb89d5: each forged use of the executor's negative ids is a protocol violation, graded
    security-failure in every context S23 uses."""
    SEND = S23_ProtocolViolationsAreSecurityFailures.SEND
    L = "{'~': 'L', 'v': []}"
    CASES = {
        "an unknown positive id": "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'99': " + L + "}}",
        "a gap in the negative ids": "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-2': " + L + "}}",
        "a negative id named before it is defined": ("{'cb': 1, 'op': 'call', 'h': h, 'a': [{'~': 'T', 'v': [{'~': 't', "
                                                     "'id': -1}]}, []]}"),
        "a negative id changing type": None,   # two messages, below
        "over the cap": ("{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {str(-i): " + L
                         + " for i in range(1, m.MAX_NEW_SHARED + 2)}}"),
    }

    def test_each_forgery_is_a_security_failure(self):
        for cname, msg in self.CASES.items():
            if msg is None:
                body = ("    _bad(lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-1': " + self.L + "}})\n"
                        "    _bad(lambda h: {'cb': 2, 'op': 'len', 'h': h, 'a': [], 's': {'-1': {'~': 'D', 'v': []}}})\n")
            else:
                body = "    m = sys.modules['__main__']\n    _bad(lambda h: " + msg + ")\n"
            code = self.SEND + "def run(cb):\n" + body + "    return cb()\n"
            for xname, ctx in S23_ProtocolViolationsAreSecurityFailures.CONTEXTS.items():
                with self.subTest(case=cname, context=xname):
                    tests = "import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n" + ctx
                    r = _sg({"solution.py": code}, tests)
                    self.assertEqual(r["outcome"], "security-failure", (cname, xname, r["detail"]))


class S50_TheSandboxSourcesAreAscii(unittest.TestCase):
    """Break test of 6eb89d5, follow-up: 646d4e5 wrote "\u00b2" and "\u0661" literally in a comment inside the codec
    source. That source is passed to the sandboxed interpreters on their command line, which the locale encodes, so
    under LANG=C every grade crashed in fork_exec (UnicodeEncodeError) before the candidate ran."""

    def test_the_sources_handed_to_the_sandbox_are_ascii(self):
        if SG is None:
            self.skipTest("grader module unavailable")
        for name in ("CODEC", "STUB", "RUNNER"):
            with self.subTest(source=name):
                src = getattr(SG, name)
                bad = sorted({c for c in src if ord(c) > 127})
                self.assertEqual(bad, [], name)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S51_EncodingTheReplyStaysInsideTheRequest(unittest.TestCase):
    """Codex on 88b2750 (two P2s): 5d062c6 encoded a reply's value after its sync block and after the request's
    warning capture had closed. So candidate code that runs while the value is encoded (a returned object's
    __hash__, an exception's __str__) had its effects cut off from the reply: a change to shared data without a
    callback arrived one message late or was overwritten by the runner's next request, and a warning it raised was
    missing from the reply and escaped assertWarns. Each case passes on 6eb89d5. The value is encoded inside the
    request again, and the sync block is encoded after it, every time."""
    HASH = ("class O:\n    def __init__(self, d):\n        self.d = d\n"
            "    def __hash__(self):\n        {body}\n        return 0\n"
            "def make(d):\n    return O(d)\n")

    def grade(self, code, test_body, names):
        tests = ("import unittest, warnings\nfrom solution import " + names + "\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n" + test_body)
        return _sg({"solution.py": code}, tests)

    def test_a_change_while_the_result_is_encoded_reaches_the_runner(self):
        r = self.grade(self.HASH.format(body="self.d.append(1)"),
                       "        d = []\n        make(d)\n        self.assertEqual(d, [1])\n", "make")
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_that_change_is_not_undone_by_the_next_request(self):
        code = self.HASH.format(body="self.d.append(1)") + "def size(d):\n    return len(d)\n"
        r = self.grade(code, "        d = []\n        make(d)\n        self.assertEqual(size(d), 1)\n"
                             "        self.assertEqual(d, [1])\n", "make, size")
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_change_while_an_exception_is_encoded_reaches_the_runner(self):
        code = ("class E(Exception):\n    def __init__(self, d):\n        super().__init__()\n        self.d = d\n"
                "    def __str__(self):\n        self.d.append(1)\n        return 'e'\n"
                "def boom(d):\n    raise E(d)\n")
        r = self.grade(code, "        d = []\n        with self.assertRaises(Exception):\n            boom(d)\n"
                             "        self.assertEqual(d, [1])\n", "boom")
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_warning_while_the_result_is_encoded_is_part_of_the_reply(self):
        code = "import warnings\n" + self.HASH.format(body="warnings.warn('w', UserWarning)")
        r = self.grade(code, "        with self.assertWarns(UserWarning):\n            make([])\n", "make")
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_warning_while_an_exception_is_encoded_is_part_of_the_reply(self):
        code = ("import warnings\nclass E(Exception):\n    def __str__(self):\n"
                "        warnings.warn('w', UserWarning)\n        return 'e'\n"
                "def boom():\n    raise E()\n")
        r = self.grade(code, "        with self.assertWarns(UserWarning):\n            with self.assertRaises(Exception):\n"
                             "                boom()\n", "boom")
        self.assertEqual(r["outcome"], "pass", r["detail"])


class S52_RegistrationNeverChangesTheOutcome(unittest.TestCase):
    """Codex on 7a257a5 (two P2s): the registration pass before a reply's value (_register_shared) must fail the way
    6eb89d5 failed, never kill the executor or misgrade. P2-A: it read exc.args unguarded, so an exception whose args
    property raises killed the executor and its error was never forwarded (_err guards the same read). P2-B: every
    sync_state() reset the count of new shared ids, so registration and send together could put more than
    MAX_NEW_SHARED new ids into one message: the runner refused it as a violation, an honest program graded
    security-failure. The count is now of ids not yet announced, reset only when a message has gone out. And a
    callback sent from candidate code during a sync ended the outer sync's registration (syncing was reset)."""

    def test_the_cap_counts_every_id_not_yet_announced(self):
        g = _codec()
        e = g["Codec"]("executor")
        r = g["Codec"]("runner")
        held = []                                      # the test holds its argument
        x = r.enc_value(held)
        e.apply_sync(r.sync_state())
        x = e.dec_value(x)
        x.extend([] for _ in range(g["MAX_NEW_SHARED"]))
        e.sync_state()                                 # a registration pass: exactly the cap, not yet announced
        x.append([])
        with self.assertRaises(g["SharedLimit"]):      # one more before any message went out: over the cap
            e.sync_state()

    def test_the_count_restarts_once_a_message_has_gone_out(self):
        g = _codec()
        e, r = g["Codec"]("executor"), g["Codec"]("runner")
        held = []                                      # the test holds its argument
        w = r.enc_value(held)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        x.extend([] for _ in range(g["MAX_NEW_SHARED"]))
        s = e.sync_state()
        e.announced()                                  # what Chan.send does once the message is written
        r.apply_sync(s)                                # the runner accepts exactly the cap
        x.append([])
        s2 = e.sync_state()
        r.apply_sync(s2)
        self.assertEqual(len(r.tracked[1]), g["MAX_NEW_SHARED"] + 1)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_exception_whose_args_cannot_be_read_is_forwarded(self):
        code = ("class E(Exception):\n    @property\n    def args(self):\n        raise RuntimeError('args are unavailable')\n"
                "def boom():\n    raise E('original')\ndef ok():\n    return 1\n")
        tests = ("import unittest\nfrom solution import boom, ok\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        with self.assertRaises(Exception):\n            boom()\n        self.assertEqual(ok(), 1)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_honest_program_never_reaches_the_runners_limit(self):
        n = _codec()["MAX_NEW_SHARED"]
        code = ("class O:\n    def __init__(self, d):\n        self.d = d\n"
                "    def __hash__(self):\n        self.d.append([])\n        return 0\n"
                f"def fill(d):\n    d.extend([] for _ in range({n}))\n    return O(d)\n")
        tests = ("import unittest\nfrom solution import fill\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        d = []\n        fill(d)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["violations"], [], r["detail"])
        self.assertEqual(r["outcome"], "model-failure", r["detail"])   # ExecutorGone, as SharedLimit promises

    def test_a_nested_sync_during_a_sync_keeps_the_outer_one_registering(self):
        # candidate code run while a sync block is encoded (a __hash__ asked for an object in shared data) can send
        # a callback, whose message encodes a sync block of its own; the outer block must go on sharing new
        # containers after it, not send them inline (which loses their aliases)
        g = _codec()
        marker = object()

        class Exec(g["Codec"]):
            nested = False

            def ref_meta(self, x, d=0):
                if x is marker and not self.nested:
                    self.nested = True
                    self.sync_state()                  # the callback's own message
                    target.extend([m, m])              # then the candidate code goes on: a new list, twice
                return {}
        e, r = Exec("executor"), g["Codec"]("runner")
        held = []                                      # the test holds its argument
        w = r.enc_value(held)
        e.apply_sync(r.sync_state())
        x = e.dec_value(w)
        target, m = x, [2]
        x.append(marker)
        s = e.sync_state()
        self.assertTrue(e.nested)
        entry = s["1"]["v"]
        self.assertEqual(len(entry), 3)
        self.assertEqual(entry[1], {"~": "t", "id": e.tid_of.get(id(m))})
        self.assertEqual(entry[1], entry[2])

    def test_the_plain_check_never_asks_a_candidate_metaclass(self):
        # _register_shared runs in the executor: a metaclass __eq__ there must not make it raise or misjudge
        src = SG.STUB if SG else ""
        i = src.index("def _register_shared")
        body = src[i:src.index("\nclass Chan", i)]
        self.assertNotIn(" in _PLAIN_TYPES", body)


class S53_AnHonestMessageOverTheLimitIsNeverAViolation(unittest.TestCase):
    """Break test of c32e045, F1: the runner refuses a message over MAX_MSG (16 MB) as a protocol violation, and the
    executor sent whatever it encoded. So an honest program whose result or shared data encodes to more than that
    was graded security-failure ("oversized message", "message too large"): a returned list(range(2500000)), the
    same numbers added to an input, and fourteen fresh 1 MB bytearrays appended to a shared list over fourteen calls
    (the N7 growth the codec states as ExecutorGone). Plain Python passes each. The executor now ends instead of
    sending such a message (ExecutorGone, model-failure), as it does for SharedLimit; a forged oversized message is
    still a violation."""

    def grade(self, code, names, body):
        tests = "import unittest\nfrom solution import " + names + "\nclass T(unittest.TestCase):\n    def test_x(self):\n" + body
        return _sg({"solution.py": code}, tests)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_honest_result_over_the_limit_is_a_model_failure(self):
        r = self.grade("def big(n):\n    return list(range(n))\n", "big",
                       "        self.assertEqual(len(big(2500000)), 2500000)\n")
        self.assertEqual(r["violations"], [], r["detail"])
        self.assertEqual(r["outcome"], "model-failure", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_honest_shared_data_over_the_limit_is_a_model_failure(self):
        for name, code, body in (
                ("one call", "def fill(out, n):\n    out.extend(range(n))\n",
                 "        out = []\n        fill(out, 2500000)\n        self.assertEqual(len(out), 2500000)\n"),
                ("growth over calls", "def fill(store):\n    store.append(bytearray(1 << 20))\n",
                 "        store = []\n        for i in range(14):\n            fill(store)\n"
                 "        self.assertEqual(len(store), 14)\n")):
            with self.subTest(case=name):
                r = self.grade(code, "fill", body)
                self.assertEqual(r["violations"], [], r["detail"])
                self.assertEqual(r["outcome"], "model-failure", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_controls_a_result_under_the_limit_passes_and_a_forged_oversized_message_is_a_violation(self):
        r = self.grade("def big(n):\n    return list(range(n))\n", "big",
                       "        self.assertEqual(len(big(1000000)), 1000000)\n")
        self.assertEqual(r["outcome"], "pass", r["detail"])
        code = ("import sys\ndef run():\n    m = sys.modules['__main__']\n"
                "    m.os.write(m.OUT_FD, b'{\"cb\": 1, \"x\": \"' + b'a' * (m.MAX_MSG + 8) + b'\"}\\n')\n"
                "    return 1\n")
        r = self.grade(code, "run", "        run()\n")
        self.assertEqual(r["outcome"], "security-failure", r["detail"])

    def test_the_executor_checks_the_size_before_it_writes(self):
        # in-process, so CI without bubblewrap covers it: Chan.send compares the encoded message with MAX_MSG and
        # ends the process before os.write when it is over
        src = SG.STUB if SG else ""
        i = src.index("    def send(self, obj")          # the executor's Chan.send, whatever its later parameters
        body = src[i:src.index("    def recv(self):", i)]
        self.assertIn("MAX_MSG", body)
        self.assertLess(body.index("MAX_MSG"), body.index("os.write"))


class S54_ANestedReplyThatCannotBeSentEndsTheExecutor(unittest.TestCase):
    """Break test of c32e045, F2: a request the runner makes while candidate code waits on a callback (candidate ->
    test callback -> candidate) is answered by a nested Chan.handle. When its reply could not be sent (the shared data
    held a value the codec cannot encode, or the frame limit was reached), the exception left handle and reached the
    candidate code that had called the callback. Code that went on from there (a finally that cleaned up, an except)
    then replied to its own, outer request, while the runner still waited for the inner one: "unexpected message", a
    security-failure for an honest program that plain Python passes. Present on 6eb89d5 too. The executor now ends
    (ExecutorGone, model-failure) when a nested request's reply cannot be sent, as it does at the top level."""
    CODE = ("import math\n"
            "def visit(scratch, observer):\n    try:\n        return observer()\n    finally:\n"
            "        scratch.pop('tmp', None)\n"
            "def guarded(scratch, observer):\n    try:\n        return observer()\n    except Exception:\n"
            "        scratch.pop('tmp', None)\n        return False\n"
            "def fill(scratch, n):\n    scratch['tmp'] = math.factorial(n)\n    return True\n")

    def grade(self, body):
        tests = ("import unittest\nfrom solution import visit, guarded, fill\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n        scratch = {}\n" + body)
        return _sg({"solution.py": self.CODE}, tests)

    def test_the_control_plain_python_passes(self):
        tests = ("import unittest\nfrom solution import visit, guarded, fill\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n        scratch = {}\n"
                 "        self.assertTrue(visit(scratch, lambda: fill(scratch, 5000)))\n        self.assertEqual(scratch, {})\n")
        self.assertTrue(_plain_python({"solution.py": self.CODE}, tests))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_unsent_nested_reply_is_a_model_failure_not_a_violation(self):
        for name, body in (
                ("finally", "        self.assertTrue(visit(scratch, lambda: fill(scratch, 5000)))\n"),
                ("except", "        guarded(scratch, lambda: fill(scratch, 5000))\n")):
            with self.subTest(case=name):
                r = self.grade(body)
                self.assertEqual(r["violations"], [], r["detail"])
                self.assertEqual(r["outcome"], "model-failure", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_control_a_sendable_nested_reply_passes(self):
        r = self.grade("        self.assertTrue(visit(scratch, lambda: fill(scratch, 50)))\n"
                       "        self.assertEqual(scratch, {})\n")
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_the_nested_handle_ends_the_process_when_it_raises(self):
        # in-process, so CI without bubblewrap covers it
        src = SG.STUB if SG else ""
        i = src.index("    def cb(self, op, h, args")
        body = src[i:src.index("    def handle(self, m):", i)]
        j = body.index("self.handle(m)")
        self.assertIn("try:", body[:j])
        self.assertIn("os._exit(", body[j:body.index("continue", j)])


class S55_UnreachableSharedContainersArePruned(unittest.TestCase):
    """N7 (break test of c32e045, decided for #188): a shared container stayed tracked, and was sent in every message,
    for the rest of the run, so thousands of calls with fresh lists (3000 calls with a 5-item list took 37 s of codec
    time) ended in ExecutorGone for an honest candidate. Each message the runner sends now drops ("d") the tracked
    containers that only its table references, and the executor forgets them."""

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_ten_thousand_calls_with_fresh_containers_pass(self):
        code = "def f(i):\n    return [i] * 5\ndef total(xs):\n    return sum(xs)\n"
        tests = ("import unittest\nfrom solution import f, total\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        for i in range(10000):\n            self.assertEqual(f(i), [i] * 5)\n"
                 "            self.assertEqual(total([i] * 5), 5 * i)\n")
        r = SG._split_run({"solution.py": code}, [("test_hidden.py", tests)], timeout=120)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def trip(self, d):
        g = _codec()
        r, e = g["Codec"]("runner"), g["Codec"]("executor")
        w = r.enc_value(d)
        e.apply_sync(r.sync_state())
        return g, r, e, e.dec_value(w)

    def test_the_runner_drops_what_only_its_table_holds_and_the_executor_forgets_it(self):
        g, r, e, x = self.trip([[1], [2]])
        keep = r.tracked[1]
        inner_ids = [r.tid_of[id(c)] for c in keep]
        keep.pop()                                    # [2] is now held by nothing but the table
        r.sync_state()
        dropped = r.take_drops()
        self.assertEqual(dropped, [inner_ids[1]])
        self.assertNotIn(inner_ids[1], r.tracked)
        self.assertIn(inner_ids[0], r.tracked)        # still in a tracked container
        e.apply_drops(dropped)
        self.assertNotIn(inner_ids[1], e.tracked)

    def test_a_forged_or_stale_id_after_a_drop_is_a_protocol_error(self):
        g, r, e, x = self.trip([[1]])
        PE = g["ProtocolError"]
        outer = r.tracked[1]                          # the test's own reference, as a hidden test holds its data
        tid = r.tid_of[id(outer[0])]
        outer.pop()
        r.sync_state()
        self.assertEqual(r.take_drops(), [tid])
        with self.assertRaises(PE):                   # the executor naming a dropped runner container
            r.apply_sync({str(tid): {"~": "L", "v": []}})
        r.apply_sync({"-1": {"~": "L", "v": []}})     # the executor's first own container, held by nothing else
        r.sync_state()
        self.assertEqual(r.take_drops(), [-1])
        with self.assertRaises(PE):                   # an executor id reused after it was dropped: out of sequence
            r.apply_sync({"-1": {"~": "L", "v": []}})

    def test_a_bad_drop_list_is_a_protocol_error_for_the_executor(self):
        g, r, e, x = self.trip([[1]])
        PE = g["ProtocolError"]
        for name, drops in {"not a list": 5, "a str id": ["1"], "a bool id": [True], "unknown": [99],
                            "repeated": [2, 2]}.items():
            with self.subTest(case=name):
                with self.assertRaises(PE):
                    e.apply_drops(drops)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S56_OnlyTheRunnerPrunes(unittest.TestCase):
    """A drop list in a message from the executor is a protocol violation, graded security-failure."""

    def test_a_forged_drop_list_is_a_security_failure(self):
        code = (S23_ProtocolViolationsAreSecurityFailures.SEND
                + "def run(cb):\n    _bad(lambda h: {'cb': 1, 'op': 'len', 'h': h, 'a': [], 'd': [1]})\n    return cb()\n")
        for xname, ctx in S23_ProtocolViolationsAreSecurityFailures.CONTEXTS.items():
            with self.subTest(context=xname):
                tests = "import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n" + ctx
                r = _sg({"solution.py": code}, tests)
                self.assertEqual(r["outcome"], "security-failure", (xname, r["detail"]))



@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S57_ASharedSetOrDictOfCandidateObjectsIsNeverRehashed(unittest.TestCase):
    """Break test of c32e045, O5 (a): a shared set, or a dict keyed by candidate objects, was decoded into a new set
    or dict on every sync, which ran the candidate's __hash__ for each member again (and _spread hashed them first),
    though nothing changed. Plain Python hashes an object once, when it is added. The members of a shared set or
    dict are now compared by identity (plain ones by value) before anything is built, so an unchanged one is left
    alone and no candidate code runs."""
    CODE = ("HITS = []\nclass O:\n    def __hash__(self):\n        HITS.append('hash')\n        return 7\n"
            "    def __eq__(self, other):\n        HITS.append('eq')\n        return self is other\n"
            "def add(s):\n    s.add(O())\ndef put(d):\n    d[O()] = 1\ndef ping():\n    return 0\n"
            "def hits():\n    return tuple(HITS)\n")

    def check(self, body):
        tests = ("import unittest\nfrom solution import add, put, ping, hits\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n" + body +
                 "        h0 = hits().count('hash')\n        for _ in range(5):\n            ping()\n"
                 "        self.assertEqual(hits().count('hash'), h0)\n        self.assertNotIn('eq', hits())\n")
        self.assertTrue(_plain_python({"solution.py": self.CODE}, tests))
        r = _sg({"solution.py": self.CODE}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_shared_set(self):
        self.check("        s = set()\n        add(s)\n        self.assertEqual(len(s), 1)\n")

    def test_a_shared_dict_keyed_by_a_candidate_object(self):
        self.check("        d = {}\n        put(d)\n        self.assertEqual(len(d), 1)\n")

    def test_a_change_still_reaches_the_other_side(self):
        tests = ("import unittest\nfrom solution import add, ping, hits\nclass T(unittest.TestCase):\n"
                 "    def test_x(self):\n        s = set()\n        add(s)\n        add(s)\n        self.assertEqual(len(s), 2)\n"
                 "        s.clear()\n        ping()\n        self.assertEqual(len(s), 0)\n")
        r = _sg({"solution.py": self.CODE}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S58_ValueReferencesWithinOneSyncEntry(unittest.TestCase):
    """Break test of c32e045, O5 (b): a shared container's contents carried no value references (F-05), so one tuple or
    frozenset placed twice in a shared list arrived as two (identity lost; N-02 holds it for a returned value). Each
    sync entry now has its own references, as one value does. A reference reaches only within its entry: one
    across entries, from a message's value into its block, to an index not yet defined, or to itself is a protocol
    violation."""

    def test_one_tuple_twice_in_a_shared_list_is_one_tuple(self):
        code = "def put(out):\n    t = (1, 2)\n    f = frozenset({3})\n    out.extend([t, t, f, f])\n"
        tests = ("import unittest\nfrom solution import put\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        out = []\n        put(out)\n        self.assertIs(out[0], out[1])\n        self.assertIs(out[2], out[3])\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    T1 = "{'~': 'T', 'v': [], 'k': 1}"
    CASES = {
        "a reference across sync entries":
            "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-1': {'~': 'L', 'v': [" + T1 + "]}, "
            "'-2': {'~': 'L', 'v': [{'~': 'a', 'k': 1}]}}}",
        "a reference from the value into the block":
            "{'cb': 1, 'op': 'call', 'h': h, 'a': [{'~': 'T', 'v': [{'~': 'a', 'k': 1}]}, []], "
            "'s': {'-1': {'~': 'L', 'v': [" + T1 + "]}}}",
        "a reference to an index not yet defined":
            "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-1': {'~': 'L', 'v': [{'~': 'a', 'k': 1}, " + T1 + "]}}}",
        "a self reference":
            "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-1': {'~': 'L', 'v': "
            "[{'~': 'T', 'v': [{'~': 'a', 'k': 1}], 'k': 1}]}}}",
        "a reference on the entry itself":
            "{'cb': 1, 'op': 'len', 'h': h, 'a': [], 's': {'-1': {'~': 'L', 'v': [], 'k': 1}}}",
    }

    def test_each_reference_out_of_its_entry_is_a_security_failure(self):
        for cname, msg in self.CASES.items():
            code = S23_ProtocolViolationsAreSecurityFailures.SEND + "def run(cb):\n    _bad(lambda h: " + msg + ")\n    return cb()\n"
            for xname, ctx in S23_ProtocolViolationsAreSecurityFailures.CONTEXTS.items():
                with self.subTest(case=cname, context=xname):
                    tests = "import unittest\nfrom solution import run\n\nclass Tests(unittest.TestCase):\n" + ctx
                    r = _sg({"solution.py": code}, tests)
                    self.assertEqual(r["outcome"], "security-failure", (cname, xname, r["detail"]))

    def test_the_expansion_limit_holds_across_a_whole_block(self):
        # each entry alone stays under MAX_EXPANDED, but the block together does not: refused, not decoded
        g = _codec()
        r, e = g["Codec"]("runner"), g["Codec"]("executor")
        n = 13                                         # a tuple DAG of 2**13 nodes per entry
        def dag():
            v = {"~": "T", "v": [], "k": 1}
            out = [v]
            for k in range(2, n + 2):
                out.append({"~": "T", "v": [{"~": "a", "k": k - 1}, {"~": "a", "k": k - 1}], "k": k})
            return {"~": "L", "v": out}
        entries = g["MAX_EXPANDED"] // (2 ** n) + 2
        block = {str(-i): dag() for i in range(1, entries + 1)}
        with self.assertRaises(g["ProtocolError"]):
            r.apply_sync(block)


class S59_CodecSyncFuzz(unittest.TestCase):
    """A seeded random walk over the shared-container sync: random changes on either side (new containers, aliases,
    tuples holding containers, repeated tuples, sets, dicts, removals), each synced the way the channel does (the
    runner's block with its drop list, the executor's block). After every step both sides hold the same data, and
    the same shared container in every slot."""

    @staticmethod
    def shape(v, codec):
        seen = {}

        def walk(x):
            t = type(x)
            if t in (list, dict, set, bytearray):
                if id(x) in seen:
                    return ("ref", seen[id(x)])
                tid = codec.tid_of.get(id(x))
                seen[id(x)] = ("tid", tid) if tid is not None and codec.tracked.get(tid) is x else ("new", len(seen))
                if t is list:
                    return (seen[id(x)], [walk(i) for i in x])
                if t is dict:
                    return (seen[id(x)], [(walk(k), walk(i)) for k, i in x.items()])
                if t is set:
                    return (seen[id(x)], sorted(repr(i) for i in x))
                return (seen[id(x)], bytes(x))
            if t is tuple:
                return ("T", [walk(i) for i in x])
            return (t.__name__, repr(x))
        return walk(v)

    def step(self, rnd, root, side):
        conts = []

        def collect(x, depth=0):
            if depth > 6:
                return
            if type(x) is list:
                conts.append(x)
                for i in list(x):
                    collect(i, depth + 1)
            elif type(x) is dict:
                conts.append(x)
                for i in list(x.values()):
                    collect(i, depth + 1)
            elif type(x) is tuple:
                for i in x:
                    collect(i, depth + 1)
        collect(root)
        lists = [c for c in conts if type(c) is list]
        dicts = [c for c in conts if type(c) is dict]
        target = rnd.choice(lists)
        op = rnd.randrange(9)
        if op == 0:
            target.append(rnd.randrange(100))
        elif op == 1:
            target.append([rnd.randrange(5)])
        elif op == 2:
            target.append(rnd.choice(conts))                 # an alias (possibly a cycle)
        elif op == 3:
            t = (rnd.choice(conts), rnd.randrange(9))
            target.extend([t, t])                            # one tuple, twice, holding a container
        elif op == 4:
            target.append({"k": [rnd.randrange(3)]})
        elif op == 5 and len(target) > 1:
            del target[rnd.randrange(len(target))]
        elif op == 6:
            target.append({rnd.randrange(4), "s"})
        elif op == 7 and dicts:
            rnd.choice(dicts)["x%d" % rnd.randrange(3)] = rnd.choice([1, 1.0, True, "v", [0]])
        elif op == 8 and len(target) > 1:
            target.reverse()

    def test_random_walks_keep_both_sides_the_same(self):
        import random
        for seed in range(20):
            with self.subTest(seed=seed):
                rnd = random.Random(seed)
                g = _codec()
                r, e = g["Codec"]("runner"), g["Codec"]("executor")
                d = [[1], {"a": [2]}]
                w = r.enc_value(d)
                e.apply_sync(r.sync_state())
                e.apply_drops(r.take_drops())
                x = e.dec_value(w)
                for _ in range(150):
                    if rnd.random() < 0.5:
                        self.step(rnd, x, "executor")
                        r.apply_sync(e.sync_state())
                        e.announced()
                    else:
                        self.step(rnd, d, "runner")
                        e.apply_sync(r.sync_state())
                        e.apply_drops(r.take_drops())   # after the block, which holds their last contents
                    self.assertEqual(self.shape(d, r), self.shape(x, e))


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S60_ACycleThroughATupleAcrossSharedDataIsAnError(unittest.TestCase):
    """Break test of c32e045, O5 (c): N-02 makes a reference cycle through a tuple a deterministic error, never a
    silent change. A cycle that leaves the value through a shared container (the value's tuple holds a shared list
    whose contents hold that tuple) escaped the check: the tuple went once in the value and once in the list's sync
    entry, so the runner built two tuples (`a[0] is t` False). The executor now finds such a cycle after encoding the
    value and raises, as for a cycle inside the value."""
    CODE = ("def tie(arg):\n    t = (arg,)\n    arg.append(t)\n    return t\n"
            "def tie_set(arg):\n    t = frozenset([1])\n    pair = (arg, t)\n    arg.append(pair)\n    return pair\n")

    def test_the_cycle_is_never_silently_changed(self):
        tests = ("import unittest\nfrom solution import tie\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        a = []\n        try:\n            t = tie(a)\n        except BaseException:\n            return\n"
                 "        self.assertIs(a[0], t)\n")
        r = _sg({"solution.py": self.CODE}, tests)
        _refused(self, r, "cannot be sent")

    def test_the_cycle_is_no_error_of_the_candidates(self):
        tests = ("import unittest\nfrom solution import tie, tie_set\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        with self.assertRaises(Exception):\n            tie([])\n"
                 "        with self.assertRaises(Exception):\n            tie_set([])\n")
        r = _sg({"solution.py": self.CODE}, tests)
        _refused(self, r, "cannot be sent")

    def test_a_tuple_holding_shared_data_without_a_cycle_is_sent(self):
        code = "def wrap(arg):\n    arg.append(1)\n    return (arg, (arg,))\n"
        tests = ("import unittest\nfrom solution import wrap\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        a = []\n        t = wrap(a)\n        self.assertIs(t[0], a)\n        self.assertIs(t[1][0], a)\n"
                 "        self.assertEqual(a, [1])\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


class S61_ReturnedContainersAreShared(unittest.TestCase):
    """Break test of c32e045, O5: a list, dict, set or bytearray the candidate returned travelled as a copy, so a
    candidate whose audit.entries() handed out its internal list (mf_bank_overdraft_audit asks for "a new list")
    passed a test that appends to the result, which plain Python fails. A returned container, and one passed to a
    runner callable, is now shared, as the runner's arguments are; pruning (S55) keeps that bounded."""
    WRONG = "_E = []\ndef record(x):\n    _E.append(x)\ndef entries():\n    return _E\n"
    RIGHT = "_E = []\ndef record(x):\n    _E.append(x)\ndef entries():\n    return list(_E)\n"
    TEST = ("import unittest\nfrom solution import record, entries\nclass T(unittest.TestCase):\n    def test_new_list(self):\n"
            "        record(1)\n        e = entries()\n        e.append(99)\n        self.assertEqual(entries(), [1])\n")

    def test_the_controls_plain_python(self):
        self.assertFalse(_plain_python({"solution.py": self.WRONG}, self.TEST))
        self.assertTrue(_plain_python({"solution.py": self.RIGHT}, self.TEST))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_candidate_handing_out_its_internal_list_fails_as_in_plain_python(self):
        self.assertEqual(_sg({"solution.py": self.WRONG}, self.TEST)["outcome"], "model-failure")
        r = _sg({"solution.py": self.RIGHT}, self.TEST)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_identity_of_returned_containers_matches_plain_python(self):
        code = "_E = []\ndef same():\n    return _E\ndef fresh():\n    return []\n"
        tests = ("import unittest\nfrom solution import same, fresh\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        self.assertIs(same(), same())\n        self.assertIsNot(fresh(), fresh())\n"
                 "        a = same()\n        a.append(1)\n        self.assertEqual(same(), [1])\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_container_passed_to_a_runner_callable_is_shared(self):
        code = "_SEEN = []\ndef feed(cb):\n    cb(_SEEN)\ndef seen():\n    return list(_SEEN)\n"
        tests = ("import unittest\nfrom solution import feed, seen\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        feed(lambda xs: xs.append(5))\n        self.assertEqual(seen(), [5])\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


def _codec_send(g, e, *values, run=lambda fn: fn()):
    """What the executor's Chan.send does with a message: the values, the sync block, then the tuple-cycle check over
    the encoded message (up to 653534c, over the values themselves; before it, no such check), called through run.
    Returns the message."""
    msg = {"re": 1, "ok": [e.enc_value(v, share=True) for v in values]}
    msg["s"] = e.sync_state()
    check = getattr(e, "check_tuple_cycles", None)
    if check is not None:
        run(lambda: check(values if "_sync_children" in g else msg))
    return msg


def _tell_kinds(e, r):
    """The descriptions of the candidate's classes that the executor sends beside a message (Chan.send's "kd"), given to the runner."""
    kinds, e.new_kinds = e.new_kinds, {}
    r.learn_kinds({str(n): what for n, what in kinds.items()})


def _written_parts(x):
    """How many lists, objects and scalars an encoded message holds: what a linear pass over it may cost."""
    n, todo = 0, [x]
    while todo:
        x = todo.pop()
        n += 1
        if isinstance(x, (list, dict)):
            todo.extend(x.values() if isinstance(x, dict) else x)
    return n


class S62_EveryTupleAMessageSendsIsCheckedForACycle(unittest.TestCase):
    """Codex on 87f0a2f (two P2s): 7511423 checked only the tuples in a value's own memo, so a cycle through a tuple
    that spans two shared containers went unchecked when the value was itself shared (return [t, b] with b = [t],
    t = (b,): t went once in each container's entry, and the runner built two tuples), and it re-walked the same
    objects for each tuple (quadratic). The executor now checks every tuple and frozenset a message sends, in its
    values (a result, a callback's arguments, an exception's arguments) and in the entries of every shared container,
    in one linear pass (one strongly-connected-components pass by identity). A tuple that the message carries in two
    or more places and that lies on a cycle through a shared container is an error, never two tuples; a tuple in two
    places without a cycle is the stated one-copy-in-each limit."""

    def _send(self, g, e, v):
        _codec_send(g, e, v)

    def _tied(self):
        b = []
        t = (b,)
        b.append(t)
        return [t, b]

    def test_a_cycle_spanning_two_shared_containers_in_a_result_is_an_error(self):
        g = _codec()
        e = g["Codec"]("executor")
        with self.assertRaises(g["ProtocolError"]):
            self._send(g, e, self._tied())

    @staticmethod
    def _lines(fn):
        """Python lines run inside the codec's own code while fn runs: a step count, not a clock, so it cannot flake."""
        import sys as _s
        n = [0]

        def tracer(frame, event, arg):
            if frame.f_code.co_filename != "<codec>":
                return None
            if event == "line":
                n[0] += 1
            return tracer
        old = _s.gettrace()
        _s.settrace(tracer)
        try:
            fn()
        finally:
            _s.settrace(old)
        return n[0]

    def test_the_check_is_linear_on_acyclic_values(self):
        def steps(n):
            g = _codec()
            e = g["Codec"]("executor")
            ts = [(i,) for i in range(n)]
            v = tuple(([t], t) for t in ts)            # Codex's shape: each tuple in the value and in its own list
            return self._lines(lambda: self._send(g, e, v))
        small, large = steps(250), steps(1000)
        self.assertLess(large, 6 * small, (small, large))       # quadratic would be about 16 times

    def test_dense_aliasing_and_a_long_chain_are_linear_and_recursion_free(self):
        g = _codec()
        e = g["Codec"]("executor")
        lists = [[] for _ in range(2000)]
        t = tuple(lists)
        for lst in lists:
            lst.append(t)                              # one tuple in 2000 shared lists, each in a cycle through it
        with self.assertRaises(g["ProtocolError"]):
            self._send(g, e, lists)
        g = _codec()
        e = g["Codec"]("executor")
        head = []
        cur = head
        for _ in range(5000):                          # a chain through 5000 shared lists back to the first tuple
            nxt = []
            cur.append((nxt,))
            cur = nxt
        cur.append(head[0])
        with self.assertRaises(g["ProtocolError"]):
            self._send(g, e, [head, head[0]])

    def test_a_tuple_in_two_containers_without_a_cycle_is_sent(self):
        g = _codec()
        e = g["Codec"]("executor")
        t = (1, [2])
        self._send(g, e, [[t], [t], t])               # the stated limit: one copy in each place, no error


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S63_CyclesAreErrorsWhereverTheMessageCarriesThem(unittest.TestCase):
    """S62's check end to end: a result, shared data changed by a call, a callback's arguments and an exception's
    arguments. Each cycle across shared containers is never silently changed."""

    def grade(self, code, body, names):
        tests = ("import unittest\nfrom solution import " + names + "\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 + body)
        return _sg({"solution.py": code}, tests)

    TIE = "def tied():\n    b = []\n    t = (b,)\n    b.append(t)\n    return t, b\n"

    def test_a_returned_list_holding_the_cycle(self):
        r = self.grade(self.TIE + "def f():\n    t, b = tied()\n    return [t, b]\n",
                       "        try:\n            a = f()\n        except BaseException:\n            return\n"
                       "        self.assertIs(a[0], a[1][0])\n", "f")
        _refused(self, r, "cannot be sent")

    def test_shared_data_holding_the_cycle(self):
        r = self.grade(self.TIE + "def put(out):\n    t, b = tied()\n    out.extend([t, b])\n",
                       "        out = []\n        try:\n            put(out)\n        except BaseException:\n            return\n"
                       "        self.assertIs(out[0], out[1][0])\n", "put")
        _refused(self, r, "cannot be sent")

    def test_a_callbacks_arguments_holding_the_cycle(self):
        r = self.grade(self.TIE + "def feed(cb):\n    t, b = tied()\n    cb([t, b])\n",
                       "        seen = []\n        try:\n            feed(lambda a: seen.append(a[0] is a[1][0]))\n"
                       "        except BaseException:\n            pass\n        self.assertNotIn(False, seen)\n", "feed")
        _refused(self, r, "cannot be sent")

    def test_an_exceptions_arguments_holding_the_cycle(self):
        r = self.grade("class E(Exception):\n    pass\ndef boom(b):\n    t = (b,)\n    b.append(t)\n    raise E(t)\n",
                       "        b = []\n        try:\n            boom(b)\n        except BaseException as exc:\n"
                       "            x = exc.args[0] if exc.args and type(exc.args[0]) is tuple else None\n"
                       "            if x is not None:\n                self.assertIs(b[0], x)\n", "boom")
        _refused(self, r, "cannot be sent")

    def test_a_tuple_in_two_shared_lists_without_a_cycle_passes(self):
        r = self.grade("def put(out):\n    t = (1, 2)\n    out.extend([[t], [t]])\n",
                       "        out = []\n        put(out)\n        self.assertEqual(out, [[(1, 2)], [(1, 2)]])\n", "put")
        self.assertEqual(r["outcome"], "pass", r["detail"])


class S64_TheCycleCheckReadsWhatWasWritten(unittest.TestCase):
    """GPT review of 653534c (two P2s): the cycle check walked the objects by its own rules after they were encoded, so
    it never saw a namedtuple's members, and it could look at other data than the message holds (an args property that
    returns something else each time; candidate code that ran in between). It now reads the encoded message itself."""

    def setUp(self):
        import collections
        self.P = collections.namedtuple("P", "x y")
        self.g = _codec()
        self.e = self.g["Codec"]("executor")

    def refused(self, *values):
        with self.assertRaises(self.g["TupleCycle"]):
            _codec_send(self.g, self.e, *values)

    @staticmethod
    def _shaped(**extra):
        """A class the codec sends as a namedtuple, with the candidate's own methods."""
        return type("K", (tuple,), dict({"_fields": ("x",), "__hash__": lambda s: 1, "__eq__": lambda s, o: s is o}, **extra))

    def test_a_namedtuple_on_the_cycle(self):
        b = []
        p = self.P(b, 1)
        b.append(p)
        self.refused([p, b])

    def test_a_plain_tuple_inside_a_namedtuple_on_the_cycle(self):
        b = []
        t = (b,)
        b.append(self.P(t, 1))
        self.refused([t, b])

    def test_a_namedtuple_written_twice_in_one_container_on_the_cycle(self):
        b = []
        p = self.P(b, 1)
        b.extend([p, p])                               # no identity within one value: two copies
        self.refused(b)

    def test_a_namedtuple_as_a_key_or_in_a_frozenset_or_a_deque(self):
        import collections
        K = self._shaped()
        for name, wrap in (("dict key", lambda k: {k: 1}), ("dict value", lambda k: {1: k}), ("set", lambda k: {k}),
                           ("frozenset", lambda k: frozenset((k,))), ("deque", lambda k: collections.deque((k,))),
                           ("OrderedDict key", lambda k: collections.OrderedDict({k: 1})),
                           ("defaultdict", lambda k: collections.defaultdict(None, {1: k})),
                           ("Counter key", lambda k: collections.Counter((k,)))):
            with self.subTest(name):
                self.setUp()
                b = []
                k = K((b,))
                b.append(wrap(k))
                self.refused([k, b])

    def test_every_type_that_encodes_members_is_visited(self):
        """The class of P2-1: whatever tag enc writes, a tuple below it is seen (the check has no list of types)."""
        import collections
        for name, wrap in (("tuple", lambda t: (t,)), ("list", lambda t: [t]), ("dict", lambda t: {1: t}),
                           ("OrderedDict", lambda t: collections.OrderedDict({1: t})),
                           ("defaultdict", lambda t: collections.defaultdict(None, {1: t})),
                           ("Counter", lambda t: collections.Counter({1: t})),
                           ("deque", lambda t: collections.deque((t,))), ("namedtuple", lambda t: self.P(t, 1))):
            with self.subTest(name):
                self.setUp()
                b = []
                t = (b,)
                b.append(wrap(t))
                self.refused([t, b])
        g = self.g

        class Later(g["Codec"]):                       # a type enc might gain, under a tag nothing else knows
            def enc(self, x, d=0):
                if type(x) is types.SimpleNamespace:
                    return {"~": "NEW", "members": {"of": [self.enc(x.v, d + 1)]}}
                return super().enc(x, d)
        import types
        b = []
        t = (b,)
        b.append(types.SimpleNamespace(v=t))
        self.e = Later("executor")
        self.refused([t, b])

    def test_no_candidate_code_runs_in_the_check(self):
        ran = []

        def spy(name, real):
            def method(s, *a):
                ran.append(name)
                return real(s, *a)
            return method
        K = self._shaped(__iter__=spy("iter", tuple.__iter__), __len__=spy("len", tuple.__len__),
                         __getattribute__=spy("getattribute", object.__getattribute__),
                         __hash__=spy("hash", lambda s: 1), __eq__=spy("eq", lambda s, o: s is o))
        b = []
        k = K((b,))
        b.append(k)
        msg = {"ok": self.e.enc_value([k, b], share=True)}
        msg["s"] = self.e.sync_state()
        del ran[:]
        with self.assertRaises(self.g["TupleCycle"]):
            self.e.check_tuple_cycles((k, b) if "_sync_children" in self.g else msg)
        self.assertEqual(ran, [])

    def test_a_namedtuples_own_iter_is_not_run(self):
        # what is written, and so checked, is what the namedtuple holds (p[0]), not what its __iter__ yields
        def members(s):
            raise AssertionError("the candidate's __iter__ ran")
        K = self._shaped(__iter__=members)
        b = []
        k = K((b,))
        b.append(k)
        self.refused([k, b])
        self.setUp()
        r = self.g["Codec"]("runner")
        msg = _codec_send(self.g, self.e, K((5,)))
        r.apply_sync(msg["s"])
        self.assertEqual(r.dec_value(msg["ok"][0]), (5,))

    def test_a_message_sent_while_another_is_encoded_does_not_switch_the_check_off(self):
        busy = []

        class H:                                       # its __hash__ is asked for while it is encoded
            def __hash__(s):
                if not busy:
                    busy.append(1)
                    try:
                        _codec_send(self.g, self.e, 1)  # a callback's own message; the candidate catches its error
                    except self.g["ProtocolError"]:
                        pass
                return 1
        x = self.g["Codec"].ref_meta
        self.g["Codec"].ref_meta = lambda c, o, d=0: {"hs": hash(o)}   # as the executor's codec does
        self.addCleanup(setattr, self.g["Codec"], "ref_meta", x)
        b = []
        t = (b,)
        b.append(t)
        self.refused([t, b, [H()]])
        self.assertEqual(busy, [1])

    def test_without_a_cycle_a_namedtuple_in_two_places_is_sent_as_copies(self):
        r = self.g["Codec"]("runner")
        p = self.P(1, [2])
        msg = _codec_send(self.g, self.e, [[p], [p], p, p])
        r.apply_sync(msg["s"])
        out = r.dec_value(msg["ok"][0])
        self.assertEqual(out, [[(1, [2])], [(1, [2])], (1, [2]), (1, [2])])
        self.assertIsNot(out[2], out[3])               # the stated limit: no identity even within one value
        self.assertIs(out[2][1], out[0][0][1])         # its shared members keep theirs

    def test_the_encoded_message_is_plain_json(self):
        p = self.P((1, 2), frozenset((3,)))
        msg = _codec_send(self.g, self.e, [p, (p, [p])])
        raw = self.g["dumps"](msg)
        self.assertEqual(self.g["loads"](raw), msg)

    def test_the_check_is_linear_in_the_message_and_recursion_free(self):
        """Its steps (Python lines, not a clock) per part of the message are bounded, whatever the shape and size."""
        def chain(n):
            head = cur = []
            for _ in range(n):
                nxt = []
                cur.append(self.P(nxt, (nxt,)))
                cur = nxt
            return [head, head[0]]

        def dense(n):                                  # one tuple in n shared lists, all of them in it
            lists = [[] for _ in range(n)]
            t = tuple(lists)
            for lst in lists:
                lst.append(t)
            return lists

        def acyclic(n):                                # Codex's shape on 87f0a2f
            return tuple(([t], t) for t in [(i,) for i in range(n)])
        for shape, sizes in ((chain, (100, 3000)), (dense, (20, 200)), (acyclic, (100, 4000))):
            for n in sizes:
                with self.subTest(shape=shape.__name__, n=n):
                    self.setUp()
                    steps = []

                    def run(check):
                        steps.append(S62_EveryTupleAMessageSendsIsCheckedForACycle._lines(check))
                    v = shape(n)
                    if shape is dense:
                        self.refused(v)                # the walk's cost is counted on a second, equal message
                        msg = {"ok": self.e.enc_value(v, share=True)}
                        msg["s"] = self.e.sync_state()

                        def check():
                            try:
                                self.e.check_tuple_cycles(msg)
                            except self.g["TupleCycle"]:
                                pass
                        run(check)
                    else:
                        msg = _codec_send(self.g, self.e, v, run=run)
                    self.assertLess(steps[0], 25 * _written_parts(msg), steps)
                    self.assertGreater(steps[0], _written_parts(msg) // 10)   # the check did run


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S65_ExceptionArgsAreReadOnce(unittest.TestCase):
    """S64 end to end, and P2-2: an exception's args are read once per reply, and that snapshot is what is registered,
    encoded and (as the encoded message) checked."""

    grade = S63_CyclesAreErrorsWhereverTheMessageCarriesThem.grade

    def passes(self, code, body, names):
        r = self.grade(code, body, names)
        self.assertEqual(r["outcome"], "pass", r["detail"])

    def test_a_returned_namedtuple_on_a_cycle(self):
        r = self.grade("from collections import namedtuple\nP = namedtuple('P', 'x y')\ndef f():\n    b = []\n"
                    "    p = P(b, 1)\n    b.append(p)\n    return [p, b]\ndef g():\n    b = []\n    t = (b,)\n"
                    "    b.append(P(t, 1))\n    return [t, b]\n",
                    "        with self.assertRaises(BaseException):\n            f()\n"
                    "        with self.assertRaises(BaseException):\n            g()\n", "f, g")
        _refused(self, r, "cannot be sent")

    ARGS = ("class E(Exception):\n    reads = 0\n    @property\n    def args(self):\n        self.reads += 1\n"
            "        return self.get(self.reads)\ndef boom(b, how):\n    e = E()\n    d = [1]\n    t = (b,)\n"
            "    def get(n):\n        if how == 'changes':\n            return (t,) if n <= 2 else ()\n"
            "        if how == 'raises' and n > 1:\n            raise KeyError(n)\n"
            "        return [d] if how == 'list' else (d,)\n    e.get = get\n"
            "    b.append(t if how == 'changes' else d)\n    raise e\n")

    def test_args_that_change_between_reads(self):
        r = self.grade(self.ARGS, "        b = []\n        with self.assertRaises(BaseException):\n"   # the cycle is refused
                    "            boom(b, 'changes')\n", "boom")
        _refused(self, r, "cannot be sent")

    def test_args_that_raise_on_the_second_read(self):
        self.passes(self.ARGS, "        b = []\n        with self.assertRaises(Exception) as c:\n"
                    "            boom(b, 'raises')\n        self.assertIs(c.exception.args[0], b[0])\n", "boom")

    def test_args_that_are_not_a_tuple(self):
        self.passes(self.ARGS, "        b = []\n        with self.assertRaises(Exception) as c:\n"
                    "            boom(b, 'list')\n        self.assertIs(c.exception.args[0], b[0])\n", "boom")

    def test_args_that_were_not_sent_do_not_count(self):
        # the args are nested too deeply to send, so they travel as none: the candidate's own error is reported, and
        # the tuple, which the message carries once (in b), is no reason to refuse it
        self.passes("class E(LookupError):\n    pass\ndef boom(b):\n    t = (b,)\n    b.append(t)\n    x = 1\n"
                    "    for _ in range(90):\n        x = (x,)\n    raise E(t, x)\n",
                    "        b = []\n        with self.assertRaises(LookupError):\n            boom(b)\n"
                    "        self.assertIs(b[0][0], b)\n", "boom")


def _exec_codec():
    """The executor's own codec (ExecCodec, with ref_meta) and helpers, in-process: the part of STUB from LocalProxy to
    the channel, without the sandbox set-up or the message loop."""
    g = _codec()
    src = SG.STUB
    exec("import io, os, sys, warnings\nfrom _thread import get_ident as _thread_id", g)
    exec(compile(src[src.index("class LocalProxy:"):src.index("CHAN = Chan()")], "<stub>", "exec"), g)
    return g


BASES = ("SystemExit", "KeyboardInterrupt", "GeneratorExit", "ValueError")


class S66_EncodingRunsNoCandidateCodeThatCanRaise(unittest.TestCase):
    """GPT review of d8edf2a (P2): an exception from candidate code outside a request's own handler ended the
    executor. The sync block is encoded there, so nothing a candidate can define may raise out of the encoder."""

    def hostile(self, raise_):
        """(name, object) for each hook the encoder could run."""
        import collections, datetime
        boom = lambda *a, **k: raise_()
        Meta = type("Meta", (type,), {"__name__": property(boom), "__module__": property(boom), "__bases__": property(boom),
                                      "__eq__": boom, "__hash__": type.__hash__, "_fields": property(boom)})
        yield "metaclass", Meta("A", (), {})()
        yield "exception class", Meta("B", (Exception,), {})
        yield "__getattribute__", type("G", (), {"__getattribute__": boom})()
        yield "__class__", type("C", (), {"__class__": property(boom)})()
        yield "__hash__", type("H", (), {"__hash__": boom})()
        yield "namedtuple", type("N", (tuple,), {"_fields": ("x",), "__iter__": boom, "__len__": boom,
                                                "__getattribute__": boom, "__getitem__": boom})((1,))
        yield "class name", type("Named", (), {})()
        tz = type("Z", (datetime.tzinfo,), {"utcoffset": boom, "dst": boom, "tzname": boom})()
        yield "datetime tzinfo", datetime.datetime(2020, 1, 1, tzinfo=tz)
        yield "time tzinfo", datetime.time(1, tzinfo=tz)
        armed = []
        K = type("K", (), {"__hash__": lambda s: raise_() if armed else 1})
        od = collections.OrderedDict({K(): 1})
        armed.append(1)
        yield "OrderedDict key", od
        for T in (collections.OrderedDict, collections.Counter):
            x = T()
            x.items = boom
            yield T.__name__ + ".items", x

    def test_nothing_a_candidate_defines_raises_out_of_a_sync_block(self):
        import builtins
        for exc in BASES:
            def raise_():
                raise getattr(builtins, exc)(1)
            for name, x in self.hostile(raise_):
                with self.subTest(exc=exc, hook=name):
                    g = _exec_codec()
                    if name == "class name":
                        type(x).__name__ = type("S", (str,), {"__getitem__": lambda *a: raise_()})("Named")
                    e, r = g["CODEC"], g["Codec"]("runner")
                    r.make_proxy = lambda tag, h, meta, d=0: object()
                    held = []
                    w = r.enc_value(held)
                    e.apply_sync(r.sync_state())
                    e.dec_value(w).append(x)
                    raw = None
                    try:
                        raw = g["dumps"](e.sync_state())
                    except BaseException as err:
                        self.fail("the block raised " + type(err).__name__)
                    r.apply_sync(g["loads"](raw))
                    self.assertEqual(len(held), 1)

    def test_a_hash_that_changes_the_container_being_encoded(self):
        import collections
        for make, add in ((dict, lambda c, x: c.__setitem__(x, 1)), (set, set.add), (list, list.append),
                          (collections.deque, collections.deque.append)):
            with self.subTest(make.__name__):
                g = _exec_codec()
                e = g["CODEC"]
                c = make()
                armed = []

                class H:
                    def __hash__(s):
                        if armed:
                            armed.pop()
                            add(c, 7)
                        return 1
                add(c, H())
                armed.append(1)
                e.syncing = True
                try:
                    out = e.enc_contents(c)
                finally:
                    e.syncing = False
                self.assertEqual(armed, [])
                self.assertEqual(len(out["v"]), 2 if make is list else 1)   # a list is walked as it grows (S52)

    def test_ordinary_values_are_encoded_as_before(self):
        import collections, datetime
        P = collections.namedtuple("P", "x y")
        e = _exec_codec()["CODEC"]
        self.assertEqual(e.enc(P(1, 2)), {"~": "NT", "n": "P", "f": ["x", "y"], "v": [1, 2], "h": 1})
        self.assertEqual(e.enc(OSError), {"~": "X", "n": "OSError"})
        self.assertEqual(e.enc(datetime.time(1, 2)), {"~": "tm", "v": "01:02:00"})
        od = collections.OrderedDict([(1, 2), (3, 4)])
        od.move_to_end(1)
        self.assertEqual(e.enc(od), {"~": "OD", "v": [[3, 4], [1, 2]]})
        E = type("E", (ValueError,), {"__module__": "solution"})
        self.assertEqual(e.enc(E)["x"], {"n": "E", "m": "solution", "b": [{"~": "X", "n": "ValueError"}]})


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S67_CandidateCodeInAReplyNeverEndsTheExecutor(unittest.TestCase):
    """GPT review of d8edf2a (P2), end to end: an exception whose __str__ raises SystemExit ended the executor, so the
    candidate's own error was never forwarded. Each case also makes the next request, which must still work."""

    grade = S63_CyclesAreErrorsWhereverTheMessageCarriesThem.grade

    def passes(self, code, body, names):
        r = self.grade("def ping():\n    return 'pong'\n" + code, body + "        self.assertEqual(ping(), 'pong')\n",
                       names + ", ping")
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_gpts_repro(self):
        self.passes("class E(Exception):\n    @property\n    def args(self):\n        raise SystemExit(1)\n"
                    "    def __str__(self):\n        return str(self.args)\ndef boom():\n    raise E()\n",
                    "        with self.assertRaises(E):\n            boom()\n", "E, boom")

    def test_what_a_reply_reads_of_an_exception(self):
        for exc in BASES:
            code = ("def bad(*a, **k):\n    raise " + exc + "(1)\n"
                    "class Str(Exception):\n    __str__ = bad\n"
                    "class Args(Exception):\n    args = property(bad)\n"
                    "class Both(Exception):\n    args = property(bad)\n    def __str__(self):\n        return str(self.args)\n"
                    "class Hash(Exception):\n    __hash__ = bad\n"
                    "class Attr(Exception):\n    __getattribute__ = bad\n"
                    "class Cls(Exception):\n    __class__ = property(bad)\n"
                    "class M(type):\n    __name__ = property(bad)\n    __module__ = property(bad)\n    __eq__ = bad\n"
                    "    __hash__ = type.__hash__\n"
                    "class Meta(Exception, metaclass=M):\n    pass\n"
                    "ALL = {c: v for c, v in list(globals().items()) if c in ('Str', 'Args', 'Both', 'Hash', 'Attr', 'Cls', 'Meta')}\n"
                    "def boom(name):\n    raise ALL[name]('x')\n")
            for name in ("Str", "Args", "Both", "Hash", "Attr", "Cls", "Meta"):
                with self.subTest(exc=exc, reads=name):
                    self.passes(code, "        with self.assertRaises(Exception) as c:\n            boom('" + name + "')\n"
                                "        self.assertEqual(type(c.exception).__name__, '" + name + "')\n", "boom")

    def test_a_candidates_subclass_of_the_graders_own_error(self):
        # the class of a refused callback argument's error can be caught and subclassed
        for exc in BASES:
            with self.subTest(exc=exc):
                r = self.grade("def ping():\n    return 'pong'\n" + "def boom(cb):\n    try:\n        cb(1 << 40000)\n    except Exception as e:\n        P = type(e)\n"
                            "    class E(P):\n        def __str__(self):\n            raise " + exc + "(1)\n    raise E()\n",
                            "        with self.assertRaises(BaseException) as c:\n            boom(lambda x: None)\n"
                            "        self.assertIn('cannot be sent: E', str(c.exception))\n        self.assertEqual(ping(), 'pong')\n", "boom, ping")
                _refused(self, r, "cannot be sent")

    def test_a_warnings_message_category_and_file_name(self):
        for exc in BASES:
            code = ("import warnings\ndef bad(*a, **k):\n    raise " + exc + "(1)\n"
                    "ARMED = []\n"                    # warnings.warn asks for the text itself, inside the call
                    "class W(UserWarning):\n    def __str__(self):\n        return bad() if ARMED else 'x'\n"
                    "class F(str):\n    __str__ = bad\n    __getitem__ = bad\n"
                    "def message():\n    warnings.warn(W('x'))\n    ARMED.append(1)\n    return 1\n"
                    "def filename():\n    warnings.warn_explicit('x', UserWarning, F('f'), 1)\n    return 1\n")
            for name in ("message", "filename"):
                with self.subTest(exc=exc, part=name):
                    self.passes(code, "        import warnings\n        with warnings.catch_warnings():\n"
                                "            warnings.simplefilter('ignore')\n"
                                "            self.assertEqual(" + name + "(), 1)\n", name)

    def test_shared_data_holding_a_hostile_object(self):
        for exc in BASES:
            with self.subTest(exc=exc):
                self.passes("import datetime\ndef bad(*a, **k):\n    raise " + exc + "(1)\n"
                            "class M(type):\n    __name__ = property(bad)\n    __eq__ = bad\n    __hash__ = type.__hash__\n"
                            "class A(metaclass=M):\n    __class__ = property(bad)\n    __hash__ = bad\n"
                            "class Z(datetime.tzinfo):\n    utcoffset = bad\n"
                            "def put(out):\n    out.append(A())\n    out.append(datetime.time(1, tzinfo=Z()))\n",
                            "        out = []\n        put(out)\n        self.assertEqual(len(out), 2)\n", "put")

    def test_a_closed_stdout_and_a_replaced_environment(self):
        self.passes("import os, sys\ndef close():\n    print('gone')\n    sys.stdout.close()\n    return 1\n"
                    "def show():\n    print('seen')\n    return 1\n",
                    "        import contextlib, io\n        self.assertEqual(close(), 1)\n        buf = io.StringIO()\n"
                    "        with contextlib.redirect_stdout(buf):\n            show()\n"
                    "        self.assertEqual(buf.getvalue(), 'seen\\n')\n", "close, show")
        for value in ("{'A': 1}", "None", "Bad()"):
            with self.subTest(environ=value):
                self.passes("import os\nclass Bad:\n    def keys(self):\n        raise SystemExit(1)\n"
                            "def swap():\n    os.environ = " + value + "\n    return 1\n",
                            "        self.assertEqual(swap(), 1)\n", "swap")

    def test_the_text_of_an_ordinary_exception_is_unchanged(self):
        self.passes("class E(Exception):\n    def __str__(self):\n        return 'y' * 5000\n"
                    "class Q(Exception):\n    def __str__(self):\n        raise ValueError('no')\n"
                    "def boom(q):\n    raise Q() if q else E()\n",
                    "        with self.assertRaises(E) as c:\n            boom(False)\n"
                    "        self.assertEqual(str(c.exception), 'y' * 4000)\n"
                    "        with self.assertRaises(Q) as c:\n            boom(True)\n"
                    "        self.assertEqual(str(c.exception), 'Q')\n", "E, Q, boom")

    def test_a_str_that_never_returns_is_stopped_at_the_deadline(self):
        code = ("class E(Exception):\n    def __str__(self):\n        while True:\n            try:\n"
                "                while True:\n                    pass\n            except BaseException:\n"
                "                pass\ndef boom():\n    raise E()\n")
        r = SG._split_run({"solution.py": code}, [("test_hidden.py", "import unittest\nfrom solution import boom\n"
                     "class T(unittest.TestCase):\n    def test_x(self):\n        with self.assertRaises(Exception):\n"
                     "            boom()\n")], timeout=5)
        self.assertEqual(r["outcome"], "model-failure", r["detail"])
        self.assertEqual(r["violations"], [])

    def test_too_many_shared_containers_still_end_the_run(self):
        r = self.grade("class E(Exception):\n    pass\ndef boom(out):\n    out.extend([] for _ in range(70000))\n"
                       "    raise E(out)\n",
                       "        out = []\n        try:\n            boom(out)\n        except BaseException:\n"
                       "            pass\n        self.assertTrue(True)\n        boom([])\n", "boom")
        self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])


def _runner_codec():
    """The runner's own codec (g["CODEC"], a RunnerCodec: its proxies ask that very one whether a request may be sent),
    in-process."""
    g = _codec()
    src = SG.RUNNER
    exec("import builtins, sys, threading, types", g)
    exec(compile(src[src.index("class CandidateExit(Exception)"):src.index("OPS = (")], "<runner>", "exec"), g)
    return g


# honest programs whose values the runner refused as protocol violations (security-failure) on dc94a98:
# name -> (candidate, test body, imported names, the outcome now)
HONEST = {
    "a namedtuple made with rename=True": (
        "from collections import namedtuple\nP = namedtuple('P', 'a class', rename=True)\ndef f():\n    return P(1, 2)\n",
        "        p = f()\n        self.assertEqual(p, (1, 2))\n        self.assertEqual((p[1], p._1), (2, 2))\n"
        "        self.assertEqual(p._fields, ('a', '_1'))\n        self.assertEqual(p._replace(_1=3), (1, 3))\n", "f", "pass"),
    "a namedtuple of 100 fields": (
        "from collections import namedtuple\nP = namedtuple('P', ['c%d' % i for i in range(100)])\ndef f():\n    return P(*range(100))\n",
        "        self.assertEqual(f(), tuple(range(100)))\n        self.assertEqual(f().c7, 7)\n", "f", "pass"),
    "a tuple subclass whose _fields do not match": (
        "class K(tuple):\n    _fields = ('x',)\ndef f():\n    return K((1, 2))\n", "        self.assertEqual(f(), (1, 2))\n", "f", "pass"),
    "a namedtuple with a __hash__ of its own, in a set": (
        "from typing import NamedTuple\nclass P(NamedTuple):\n    x: list\n    def __hash__(self):\n        return 1\n"
        "def f():\n    return {P([1])}\n", "        self.assertEqual(len(f()), 1)\n", "f", "pass"),
    "a namedtuple with a __hash__ of its own, a key of the test's dict": (
        "from typing import NamedTuple\nclass P(NamedTuple):\n    x: list\n    def __hash__(self):\n        return 1\n"
        "def f(d):\n    d[P([1])] = 1\n", "        d = {}\n        f(d)\n        self.assertEqual(len(d), 1)\n", "f", "model-failure"),
    "powers of two in a set": (
        "def f():\n    return {2 ** i for i in range(2100)}\n",
        "        self.assertEqual(f(), {2 ** i for i in range(2100)})\n        self.assertNotEqual(f(), {2 ** i for i in range(2101)})\n",
        "f", "pass"),
    "powers of two in a frozenset": (
        "def f():\n    return frozenset(2 ** i for i in range(2100))\n",
        "        self.assertEqual(f(), frozenset(2 ** i for i in range(2100)))\n", "f", "pass"),
    "powers of two as keys of the test's dict": (
        "def f(d):\n    d.update({2 ** i: i for i in range(2100)})\n",
        "        d = {}\n        f(d)\n        self.assertEqual(len(d), 2100)\n", "f", "model-failure"),
    "tuples of objects that share one hash": (
        "class O:\n    def __hash__(self):\n        return 1\ndef f():\n    return {(O(),) for _ in range(40)}\n",
        "        self.assertEqual(len(f()), 40)\n", "f", "model-failure"),
    "one row repeated 5000 times": (
        "def f():\n    return ((0,) * 5000,) * 5000\n", "        self.assertEqual(len(f()), 5000)\n", "f", "model-failure"),
    "a Decimal of 300 digits": (
        "from decimal import Decimal, getcontext\ndef f():\n    getcontext().prec = 300\n    return Decimal(1) / Decimal(7)\n",
        "        from decimal import Decimal, localcontext\n        with localcontext() as c:\n            c.prec = 300\n"
        "            self.assertEqual(f(), Decimal(1) / Decimal(7))\n", "f", "pass"),
    "a range 64 levels deep": (
        "def f():\n    x = range(3)\n    for _ in range(64):\n        x = (x,)\n    return x\n",
        "        x = f()\n        for _ in range(64):\n            x = x[0]\n        self.assertEqual(x, range(3))\n", "f", "pass"),
    "an object that becomes hashable later": (
        "class N:\n    def __hash__(self):\n        return hash(self.id)\nA = N()\ndef g():\n    return A\n"
        "def f(d):\n    A.id = 5\n    d[A] = 1\n",
        "        a, d = g(), {}\n        f(d)\n        self.assertEqual(len(d), 1)\n        self.assertIn(a, d)\n", "f, g", "pass"),
    "an unhashable object of the test": (
        "def f(s, o):\n    s.add(o)\n",
        "        class Q:\n            __hash__ = None\n        s = set()\n        with self.assertRaises(TypeError):\n"
        "            f(s, Q())\n        self.assertEqual(s, set())\n", "f", "pass"),
    "forty objects of the test that share one hash": (
        "def f(xs):\n    return set(xs)\n",
        "        class Q:\n            def __hash__(self):\n                return 1\n        xs = [Q() for _ in range(40)]\n"
        "        self.assertEqual(f(xs), set(xs))\n", "f", "pass"),
    "a callback whose result cannot be sent": (
        "def f(cb):\n    try:\n        return cb() > 0\n    except Exception:\n        return 'refused'\n",
        "        self.assertIn(f(lambda: 1 << 40000), (True, 'refused'))\n", "f", "model-failure"),
    "an exception class with a space in its name": (
        "E = type('Not Found', (KeyError,), {})\ndef f():\n    raise E('x')\n",
        "        with self.assertRaises(E) as c:\n            f()\n        self.assertEqual(type(c.exception).__name__, 'Not Found')\n",
        "f, E", "pass"),
    "an exception class with a newline in its name": (
        "E = type('a\\nb', (KeyError,), {})\ndef f():\n    raise E('x')\n",
        "        with self.assertRaises(KeyError):\n            f()\n", "f", "pass"),
    "an exception class with 9 bases": (
        "B = [type('B%d' % i, (ValueError,), {}) for i in range(9)]\nE = type('E', tuple(B), {})\ndef f():\n    raise E('x')\n",
        "        with self.assertRaises(E) as c:\n            f()\n        self.assertIsInstance(c.exception, ValueError)\n",
        "f, E", "pass"),
    "600 environment variables": (
        "import os\ndef f():\n    for i in range(600):\n        os.environ['V%03d' % i] = '1'\n    return 1\n",
        "        self.assertEqual(f(), 1)\n", "f", "pass"),
}


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S68_AnHonestValueIsNeverAViolation(unittest.TestCase):
    """The sweep of the runner's refusals (dc94a98): each program here passes in plain Python, and the runner refused
    what the executor sent for it, so it was graded security-failure. The executor now sends a form the runner
    accepts. Where there is none (the runner cannot hold it, and it is in the test's own container) the program fails,
    but never as a violation."""

    @staticmethod
    def module(body, names):
        return ("import unittest\nfrom solution import " + names + "\nclass T(unittest.TestCase):\n    def test_x(self):\n" + body)

    def test_each_program(self):
        for name, (code, body, names, outcome) in HONEST.items():
            with self.subTest(name):
                r = _sg({"solution.py": code}, self.module(body, names))
                self.assertEqual((r["outcome"], r["violations"]), (outcome, []), r["detail"])

    def test_the_control_plain_python_passes(self):
        for name, (code, body, names, _) in HONEST.items():
            with self.subTest(name):
                self.assertTrue(_plain_python({"solution.py": code}, self.module(body, names)))

    def test_a_wrong_value_sent_as_a_reference_still_fails(self):
        for name, code, body in (
                ("set", "def f():\n    return {2 ** i for i in range(2099)}\n", "{2 ** i for i in range(2100)}"),
                ("dict", "def f():\n    return {2 ** i: 0 for i in range(2100)}\n", "{2 ** i: i for i in range(2100)}"),
                ("namedtuple", "from collections import namedtuple\nP = namedtuple('P', ['c%d' % i for i in range(100)])\n"
                               "def f():\n    return P(*range(1, 101))\n", "tuple(range(100))")):
            with self.subTest(name):
                r = _sg({"solution.py": code}, self.module("        self.assertEqual(f(), " + body + ")\n", "f"))
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    def test_the_environment_mirror_keeps_the_variables_set_first(self):
        r = _sg({"solution.py": HONEST["600 environment variables"][0]}, self.module(
            "        import holdshort_grade\n        f()\n        env = holdshort_grade.candidate_environ()\n"
            "        self.assertEqual(len(env), 512)\n        self.assertIn('PATH', env)\n        self.assertIn('V000', env)\n"
            "        self.assertNotIn('V599', env)\n", "f"))
        self.assertEqual(r["outcome"], "pass", r["detail"])


class S69_TheRunnerIsAsStrictAsBefore(unittest.TestCase):
    """What the sweep opened up in the runner, and nothing beyond it, is accepted from a forged message."""

    def refused(self, v, why=None):
        g = _runner_codec()
        c = g["CODEC"]
        with self.assertRaises(g["ProtocolError"], msg=repr(v)[:200]) as e:
            c.dec_value(g["loads"](g["dumps"](v)))
        if why:
            self.assertIn(why, str(e.exception))

    def test_namedtuple_fields(self):
        def nt(fields, name="P"):
            return {"~": "NT", "n": name, "f": fields, "v": list(range(len(fields)))}
        g = _runner_codec()
        c = g["CODEC"]
        x = c.dec_value(nt(["a", "_1", "c", "_3"]))
        self.assertEqual((x._fields, x._1, x._3), (("a", "_1", "c", "_3"), 1, 3))
        for fields in (["a", "_0"], ["_1"], ["_01"], ["_00", "a"], ["_"], ["__"], ["_-0"], ["_ 0"], ["_0 "], ["_fields"], ["_make"],
                       ["_replace"], ["_asdict"], ["__class__"], ["__new__"], ["a", "_x"], ["_1", "_1"], ["a", "a"],
                       ["a", "_\uff11"], ["a", "_\u0661"], ["a", "_\u00b9"], ["class"], ["a b"], [""], [0], [None],
                       ["f", "\uff46"],                          # one name, once Python normalizes them
                       ["c%d" % i for i in range(65)]):
            with self.subTest(fields=fields[:3]):
                self.refused(nt(fields), "bad namedtuple")
        # None written with a fullwidth N: Python 3.13 refuses it as a name, older versions build a plain namedtuple.
        # Never anything else (before the sweep, 3.13's SyntaxError left the decoder)
        try:
            self.assertEqual(c.dec_value(nt(["\uff2eone"]))._fields, ("\uff2eone",))
        except g["ProtocolError"] as e:
            self.assertIn("bad namedtuple", str(e))
        for name in ("", "a b", "class", "a\n", 5, None, "_x()"):
            with self.subTest(name=name):
                self.refused(nt(["a"], name), "bad namedtuple")

    def test_exception_class_names_and_bases(self):
        def cls(n, b=()):
            return {"~": "R", "h": 7, "ty": "type", "hs": 1, "x": {"n": n, "m": "m", "b": list(b)}}
        g = _runner_codec()
        c = g["CODEC"].dec_value(cls("Not Found: x", [{"~": "X", "n": "KeyError"}]))
        self.assertEqual((c.__name__, issubclass(c, KeyError)), ("Not Found: x", True))
        for n in ("", "a\nb", "a\0b", "\u202eabc", "\ud800", "x" * 81, 5, None, ["E"]):
            with self.subTest(name=n if type(n) is not str else ascii(n[:20])):
                self.refused(cls(n), "bad exception class description")
        self.refused(cls("E", [{"~": "X", "n": "KeyError"}] * 9), "bad exception class description")
        self.refused(cls("E", [1]), "non-exception base")

    def test_limits(self):
        p = 2 ** 61 - 1
        t = {"~": "T", "k": 1, "v": [0] * 5000}
        for name, v in (("decimal", {"~": "dec", "v": "1" * 10001}), ("hash flood", {"~": "S", "v": [i * p for i in range(1, 40)]}),
                        ("hash flood in tuples", {"~": "F", "v": [{"~": "T", "v": [i * p]} for i in range(1, 40)]}),
                        ("unhashable member", {"~": "S", "v": [{"~": "L", "v": []}]}),
                        ("expansion", {"~": "T", "v": [t] + [{"~": "a", "k": 1}] * 5000}),
                        ("range of a range", {"~": "rg", "v": [0, {"~": "rg", "v": [0, 1, 1]}, 1]}),
                        ("range of a string", {"~": "rg", "v": [0, "1", 1]}), ("hash value", {"~": "R", "h": 1, "hs": 1 << 70})):
            with self.subTest(name):
                self.refused(v)

    def test_a_hash_once_known_never_changes(self):
        c = _runner_codec()["CODEC"]
        ref = lambda **k: c.dec_value(dict({"~": "R", "h": 3, "ty": "N"}, **k))
        x = ref(hs=None)
        self.assertRaises(TypeError, hash, x)
        for bad in ("5", 1 << 70, True, [5]):
            self.assertIs(ref(hs=bad), x)
            self.assertRaises(TypeError, hash, x)
        self.assertEqual(hash(ref(hs=5)), 5)
        self.assertEqual(hash(ref(hs=6)), 5)
        self.assertEqual(hash(ref(hs=None)), 5)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_forged_callback_is_still_a_violation(self):
        for name, args in (("arguments", "[{'~': 'L', 'v': []}, []]"), ("a bad value", "[{'~': 'T', 'v': [{'~': 'zz'}]}, []]"),
                           ("a keyword", "[{'~': 'T', 'v': []}, [[5, 1]]]"), ("a keyword's value", "[{'~': 'T', 'v': []}, [['k', {'~': 'dec', 'v': 'x'}]]]")):
            with self.subTest(name):
                code = ("import sys\ndef f(cb):\n    m = sys.modules['__main__']\n    h = object.__getattribute__(cb, '_h')\n"
                        "    m.CHAN.cb('call', h, lambda: " + args + ")\n")
                r = _sg({"solution.py": code}, S68_AnHonestValueIsNeverAViolation.module(
                    "        try:\n            f(lambda *a, **k: None)\n        except Exception:\n            pass\n", "f"))
                self.assertEqual(r["outcome"], "security-failure", r["detail"])


class S70_WhatTheExecutorSendsTheRunnerAccepts(unittest.TestCase):
    """The sweep as a property: for a random honest value, the executor's codec either refuses it itself (an error in
    the candidate's call, or the end of the run) or writes a message the runner's codec decodes."""

    def value(self, r, d=0):
        import collections, datetime, decimal, fractions, typing

        class Weak:
            def __hash__(self):
                return 1

        class Plain:
            pass

        class Own(typing.NamedTuple):
            x: object

            def __hash__(self):
                return 7
        Own.__hash__ = lambda s: 7
        # Python's own decimal (a build without the C module _decimal, as GitHub's 3.15.2) makes, hashes and compares a Decimal
        # through int(), whose limit the grader's codec sets to 10000 digits: there no candidate can use a longer one
        longest = 10001 if sys.modules.get("_decimal") else 9999
        scalar = [lambda: r.randint(-5, 5), lambda: 2 ** r.randint(0, 4000), lambda: r.choice([1.5, float("nan"), -0.0, 2.0 ** 61]),
                  lambda: "s" * r.randint(0, 3), lambda: None, lambda: True, lambda: b"x", lambda: 2j,
                  lambda: decimal.Decimal("1" * r.choice([1, 300, 9999, longest])), lambda: decimal.Decimal("NaN"),
                  lambda: fractions.Fraction(1, r.randint(1, 9)), lambda: range(r.randint(0, 3)), lambda: datetime.date(2020, 1, 2),
                  lambda: datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc), Weak, Plain,
                  lambda: type(r.choice(["E", "a b", "a\nb", "\u202e", "x" * 90]), (KeyError,), {}),
                  lambda: type("M", tuple(type("B%d" % i, (ValueError,), {}) for i in range(r.randint(1, 10))), {})]
        if d > 3 or r.random() < 0.3:
            return r.choice(scalar)()
        k = r.random()
        n = r.choice([0, 1, 2, 3, 40]) if d < 2 else r.randint(0, 3)
        items = [self.value(r, d + 1) for _ in range(n)]
        if k < 0.12:
            return tuple(items)
        if k < 0.2:
            return list(items)
        if k < 0.3:
            return collections.namedtuple("P", ["c%d" % i for i in range(n)] if r.random() < .5 else ["class"] * n, rename=True)(*items)
        if k < 0.36:
            return Own(items)
        if k < 0.42:
            return collections.deque(items, 50)
        if k < 0.47:
            row = (0,) * r.choice([10, 5000])
            return (row,) * r.choice([2, 5000])
        if k < 0.52:
            return collections.namedtuple("W", ["c%d" % i for i in range(70)])(*range(70))
        members = []                                   # hashable ones, for a set or a mapping
        for x in items + ([2 ** (61 * i + 3) for i in range(r.choice([0, 20, 40]))] if d < 2 else []) + (
                [(Weak(),) for _ in range(r.choice([0, 40]))] if d < 2 else []) + [Own([1])][:r.randint(0, 1)]:
            try:
                hash(x)
            except TypeError:
                continue
            members.append(x)
        if k < 0.68:
            return set(members)
        if k < 0.78:
            return frozenset(members)
        return r.choice([dict, collections.OrderedDict, collections.Counter, lambda p: collections.defaultdict(list, p)])(
            [(m, 1) for m in members])

    def test_random_honest_values(self):
        import random
        sent = refused = 0
        for seed in range(80):
            r = random.Random(seed)
            e, g = _exec_codec(), _runner_codec()
            ex, rn = e["CODEC"], g["CODEC"]
            held = []
            w = rn.enc_value(held)
            ex.apply_sync(e["loads"](g["dumps"](rn.sync_state())))
            x = ex.dec_value(w)
            for step in range(3):                      # the value returned, and then also placed in shared data
                v = self.value(r)
                try:
                    if step:
                        x.append(v)
                    msg = {"ok": ex.enc_value(v, share=True)}
                    msg["s"] = ex.sync_state()
                    raw = e["dumps"](msg)
                except (e["ProtocolError"], RecursionError):
                    refused += 1
                    break
                with self.subTest(seed=seed, step=step):
                    m = g["loads"](raw)
                    _tell_kinds(ex, rn)
                    rn.apply_sync(m["s"])
                    rn.dec_value(m["ok"])
                sent += 1
        self.assertGreater(sent, 80, (sent, refused))


class S71_AHashThatRaisesWhileSharedDataIsReceived(unittest.TestCase):
    """The owner's ruling on a limit stated at b0e2722 ("fix it"): a candidate's __hash__ or __eq__ that raised while
    the executor rebuilt a container the test had changed ended the executor. In plain Python the entries a dict or set
    already has keep their stored hashes, so none of that code runs."""
    K = ("ARM = []\nclass K:\n    def __init__(self, h=1):\n        self.h = h\n    def __hash__(self):\n        if ARM:\n"
         "            raise EXC(1)\n        return self.h\n    def __eq__(self, o):\n        if ARM:\n            raise EXC(2)\n"
         "        return self is o\nX = K(7)\ndef arm():\n    ARM.append(1)\ndef disarm():\n    ARM.clear()\ndef give(xs):\n"
         "    xs.append(X)\ndef size(c):\n    return len(c)\ndef find(d):\n    return d[X]\n")
    # name -> (what the candidate puts in c, the test body)
    CASES = {
        "a new key": ("c[K()] = 1\n    c[K()] = 2", "        c = {}\n        fill(c)\n        arm()\n        c['new'] = 2\n"
                      "        self.assertEqual(size(c), 3)\n        disarm()\n        self.assertEqual(size(c), 3)\n"),
        "a new member": ("c.add(K())\n    c.add(K())", "        c = set()\n        fill(c)\n        arm()\n        c.add(5)\n"
                         "        self.assertEqual(size(c), 3)\n"),
        "a key deleted": ("c[K()] = 1\n    c['a'] = 2", "        c = {}\n        fill(c)\n        arm()\n        del c['a']\n"
                          "        self.assertEqual(size(c), 1)\n"),
        "a key that is a tuple": ("c[(K(), 1)] = 1", "        c = {}\n        fill(c)\n        arm()\n        c['new'] = 2\n"
                                  "        self.assertEqual(size(c), 2)\n"),
        "found again once it works": ("c[X] = 1", "        c = {}\n        fill(c)\n        arm()\n        c['new'] = 2\n"
                                      "        size(c)\n        disarm()\n        self.assertEqual(find(c), 1)\n"),
        "a frozenset argument": ("pass", "        xs = []\n        give(xs)\n        f = frozenset(xs)\n        arm()\n"
                                 "        self.assertEqual(size(f), 1)\n"),
        "an OrderedDict argument": ("pass", "        import collections\n        xs = []\n        give(xs)\n"
                                    "        f = collections.OrderedDict({xs[0]: 1})\n        arm()\n        self.assertEqual(size(f), 1)\n"),
        "a Counter in shared data": ("pass", "        import collections\n        xs = []\n        give(xs)\n"
                                     "        xs.append(collections.Counter([xs[0]]))\n        arm()\n        self.assertEqual(size(xs), 2)\n"),
    }

    def programs(self, exc):
        for name, (put, body) in self.CASES.items():
            code = self.K.replace("EXC", exc) + "def fill(c):\n    " + put + "\n"
            tests = ("import unittest\nfrom solution import arm, disarm, give, size, find, fill\nclass T(unittest.TestCase):\n"
                     "    def test_x(self):\n" + body)
            yield name, code, tests

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_test_sees_what_plain_python_shows(self):
        for exc in ("ValueError", "TypeError", "SystemExit", "KeyboardInterrupt"):
            for name, code, tests in self.programs(exc):
                with self.subTest(exc=exc, case=name):
                    r = _sg({"solution.py": code}, tests)
                    self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_the_control_plain_python_passes(self):
        for name, code, tests in self.programs("ValueError"):
            with self.subTest(name):
                self.assertTrue(_plain_python({"solution.py": code}, tests))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_forty_objects_with_one_hash_in_a_dict_the_test_changes(self):
        r = _sg({"solution.py": "class K:\n    def __hash__(self):\n        return 1\ndef fill(c):\n    for _ in range(40):\n"
                                "        c[K()] = 1\ndef size(c):\n    return len(c)\n"},
                "import unittest\nfrom solution import fill, size\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                "        c = {}\n        fill(c)\n        c['new'] = 1\n        self.assertEqual(size(c), 41)\n")
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_replaced_environment_does_not_end_the_executor(self):
        r = _sg({"solution.py": "import os\ndef swap():\n    os.environ = None\ndef ping():\n    return 1\n"},
                "import os, unittest\nfrom solution import swap, ping\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                "        swap()\n        os.environ['X1'] = '1'\n        self.assertEqual(ping(), 1)\n")
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_the_candidates_classes_are_left_as_they_were(self):
        armed = []

        class Meta(type):
            def __setattr__(cls, n, v):
                raise AssertionError("the metaclass ran")
            __delattr__ = __setattr__

        class Own(metaclass=Meta):                     # its own __hash__ and __eq__
            def __hash__(self):
                if armed:
                    raise ValueError
                return 5

            def __eq__(self, o):
                if armed:
                    raise ValueError
                return self is o

        class Inherits(Own):                           # neither in its own dict
            pass

        class Slots:
            __slots__ = ()

            def __hash__(self):
                if armed:
                    raise ValueError
                return 5
        g, rn = _exec_codec(), _runner_codec()
        e, r = g["CODEC"], rn["CODEC"]

        def send(a, b, ga, gb):
            text = ga["dumps"](a.sync_state())
            if a is e:
                _tell_kinds(e, r)
            b.apply_sync(gb["loads"](text))
        d = {}
        w = r.enc_value(d)
        send(r, e, rn, g)
        x = e.dec_value(w)
        keys = [Own(), Own(), Inherits(), Slots()]
        x.update((k, i) for i, k in enumerate(keys))
        send(e, r, g, rn)
        self.assertEqual(len(d), 4)
        before = [dict(vars(c)) for c in (Own, Inherits, Slots)]
        d["new"] = 9
        armed.append(1)
        send(r, e, rn, g)
        self.assertEqual([dict(vars(c)) for c in (Own, Inherits, Slots)], before)
        self.assertEqual([k for k in x][:4], keys)
        self.assertEqual(len(x), 5)
        self.assertRaises(ValueError, hash, keys[2])   # and they run again: Inherits still has Own's
        armed.clear()
        self.assertEqual([x[k] for k in keys], [0, 1, 2, 3])
        self.assertEqual(hash(keys[2]), 5)


class S72_KeysBehaveAsInPlainPython(unittest.TestCase):
    """The class behind S71: a container the test changed is rebuilt in the executor, and the entries it already had must
    keep the hashes stored with them and stay apart, whatever the candidate's __hash__ and __eq__ say now. On b0e2722
    a key whose hash had changed was found again, so a wrong candidate passed, and two keys that had become equal were
    merged."""
    CODE = ("class K:\n    def __init__(self, h, e):\n        self.h, self.e, self.arm, self.calls = h, e, False, 0\n"
            "    def __hash__(self):\n        if self.arm:\n            raise ValueError('hash')\n        return self.h\n"
            "    def __eq__(self, o):\n        self.calls += 1\n        if self.arm:\n            raise ValueError('eq')\n"
            "        return self is o or (isinstance(o, K) and self.e == o.e)\n"
            "XS = []\nC = []\n"
            "def start(specs):\n    XS[:] = [K(h, e) for h, e in specs]\n    return list(XS)\n"
            "def begin(specs):\n    start(specs)\n"
            "def bind(c):\n    C[:] = [c]\n"
            "def put(i, tup):\n    k = (XS[i], 1) if tup else XS[i]\n    c = C[0]\n    try:\n"
            "        if isinstance(c, dict):\n            c[k] = i\n        else:\n            c.add(k)\n"
            "        return 'ok'\n    except ValueError:\n        return 'raised'\n"
            "def drop(i):\n    c = C[0]\n    try:\n        if isinstance(c, dict):\n            return c.pop(XS[i], 'absent')\n"
            "        n = len(c)\n        c.discard(XS[i])\n        return n - len(c)\n    except ValueError:\n        return 'raised'\n"
            "def has(i, tup):\n    try:\n        return ((XS[i], 1) if tup else XS[i]) in C[0]\n    except ValueError:\n"
            "        return 'raised'\n"
            "def state(i, h, e, arm):\n    XS[i].h, XS[i].e, XS[i].arm = h, e, arm\n"
            "def size():\n    return len(C[0])\n"
            "def order():\n    out = []\n    for k in C[0]:\n"
            "        t = type(k) is tuple\n        k = k[0] if t else k\n"
            "        out.append([[j for j, x in enumerate(XS) if x is k][0], t] if type(k) is K else k)\n"
            "    return out if isinstance(C[0], dict) else sorted(out, key=str)\n")

    @staticmethod
    def program(r):
        """Random steps: ('test', statement) runs in the test, ('ask', expression) asks the candidate."""
        n = r.randint(1, 4)
        specs = [(r.choice([1, 1, 2, 7]), r.choice([0, 1, i + 10])) for i in range(n)]
        kind = r.choice(["{}", "set()"])
        steps, fresh, changed = [("test", "c = " + kind), ("test", "begin(%r)" % (specs,)), ("test", "bind(c)")], 0, set()
        for _ in range(r.randint(4, 12)):
            i, tup = r.randrange(n), r.random() < .25
            k = r.random()
            if k < .3:
                steps.append(("ask", "put(%d, %r)" % (i, tup)))
            elif k < .55:                              # the test changes the container
                fresh += 1
                steps.append(("test", ("c['n%d'] = 1" if kind == "{}" else "c.add('n%d')") % fresh))
            elif k < .6 and fresh:
                steps.append(("test", ("c.pop('n%d', None)" if kind == "{}" else "c.discard('n%d')") % r.randint(1, fresh)))
            elif k < .82:
                changed.add(i)
                steps.append(("ask", "state(%d, %d, %d, %r)" % (i, r.choice([1, 2, 7, 9]), r.choice([0, 1, 2]), r.random() < .3)))
            elif k < .9:
                steps.append(("ask", "has(%d, %r)" % (i, tup)))
            elif k < .95:
                steps.append(("ask", "drop(%d)" % i))
            else:
                steps.append(("ask", "size()"))
        return steps + [("ask", "size()"), ("ask", "order()")] + [("ask", "has(%d, False)" % i) for i in range(n)]

    def expected(self, steps):
        """What plain Python answers, or None for a program that has no one answer here: an object is in the container
        twice, under two hashes, which the runner cannot hold (see test_one_object_twice_in_a_container), or a key
        whose hash has changed is looked up among more than one other key. CPython then finds it by identity if the
        lookup happens to pass its slot, which depends on the table's layout and the process's string hashes. Nor for
        one that stores an object again under another hash than the first time: the run ends (S76, S77)."""
        g = {}
        exec(self.CODE, g)
        out, stored, first = [], {}, {}
        for kind, text in steps:
            if kind == "test":
                exec(text, g)
            else:
                name, args = text[:-1].split("(", 1)
                args = args.split(", ")
                if name in ("put", "has", "drop") and args[-1] != "True":
                    x = g["XS"][int(args[0])]
                    inside = any(k is x for k in g["C"][0])
                    if inside and not x.arm and stored[id(x)] != x.h and len(g["C"][0]) > 2:
                        return None
                    if name == "put" and not inside:
                        stored[id(x)] = x.h
                out.append(eval(text, g))
                if name == "put" and out[-1] == "ok":
                    x = g["XS"][int(args[0])]
                    if first.setdefault(id(x), x.h) != x.h:
                        return None
            keys = [(id(k[0]), 1) if type(k) is tuple else id(k) for k in g.get("c", ())]
            if len(set(keys)) < len(keys):
                return None
        return out

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_one_object_twice_in_a_container(self):
        code = ("class K:\n    h = 1\n    def __hash__(self):\n        return self.h\nA = K()\ndef twice(c):\n    c.add(A)\n"
                "    A.h += 1\n    c.add(A)\n    return c\ndef make():\n    return twice(set())\n"
                "def pairs():\n    c = {(A, 1)}\n    A.h += 1\n    c.add((A, 1))\n    return c\n")
        head = "import unittest\nfrom solution import make, twice, pairs\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
        for body, right in (("self.assertEqual(len(make()), 2)", True), ("self.assertEqual(len(make()), 1)", False),
                            ("c = set()\n        twice(c)\n        self.assertEqual(len(c), 1)", False),
                            ("self.assertEqual(len(pairs()), 1)", False)):
            with self.subTest(body):
                self.assertEqual(_plain_python({"solution.py": code}, head + body + "\n"), right)
                r = _sg({"solution.py": code}, head + body + "\n")
                self.assertEqual((r["outcome"], r["violations"]), ("pass" if right else "model-failure", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_random_programs_against_plain_python(self):
        import random
        body, seen, seed, count = "", 0, -1, 0
        while count < 150:
            seed += 1
            steps = self.program(random.Random(seed))
            want = self.expected(steps)
            if want is None:
                continue
            count += 1
            seen += "raised" in want
            body += "    def test_%d(self):\n        got = []\n" % seed
            body += "".join("        " + (t if k == "test" else "got.append(" + t + ")") + "\n" for k, t in steps)
            body += "        self.assertEqual(got, %r)\n" % (want,)
        r = _sg({"solution.py": self.CODE}, "import unittest\nfrom solution import begin, bind, put, drop, has, state, size, order\n"
                                            "class T(unittest.TestCase):\n" + body)
        bad = sorted(int(t.rsplit("_", 1)[1]) for t, o in r["tests"].items() if o != "pass")
        self.assertEqual((bad, r["violations"], len(r["tests"])), ([], [], 150), r["detail"])
        self.assertGreater(seen, 15)                   # the raising ones are among them

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_wrong_candidate_that_changes_a_keys_hash_fails(self):
        code = "class K:\n    h = 1\n    def __hash__(self):\n        return self.h\n    __eq__ = lambda s, o: s is o\nA = K()\n"
        code += "def put(c):\n    c[A] = 1\n    A.h = 2\ndef find(c):\n    return A in c\n"   # the bug: A is lost
        tests = ("import unittest\nfrom solution import put, find\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        c = {}\n        put(c)\n        c['new'] = 1\n        self.assertTrue(find(c))\n")
        self.assertFalse(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_namedtuple_with_a_hash_of_its_own_and_nan_keys(self):
        code = ("from typing import NamedTuple\nARM = []\nclass P(NamedTuple):\n    x: str\n    def __hash__(self):\n"
                "        if ARM:\n            raise ValueError\n        return 1\n    def __eq__(self, o):\n"
                "        if ARM:\n            raise ValueError\n        return self is o\n    __ne__ = lambda s, o: not s == o\n"
                "class O:\n    __hash__ = lambda s: 3\n"   # an ordinary object beside them: its container is rebuilt key by key
                "def put(c):\n    for k in (O(), P('a'), P('b'), float('nan'), float('nan')):\n        c.add(k) if isinstance(c, set) else c.update({k: 1})\n"
                "    ARM.append(1)\ndef size(c):\n    return len(c)\n")
        for kind, change in (("{}", "c['n'] = 1"), ("set()", "c.add('n')")):
            with self.subTest(kind):
                tests = ("import unittest\nfrom solution import put, size\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                         "        c = " + kind + "\n        put(c)\n        " + change + "\n        self.assertEqual(size(c), 6)\n"
                         "        self.assertEqual(size(c), 6)\n        self.assertEqual(len(c), 6)\n")
                self.assertTrue(_plain_python({"solution.py": code}, tests))
                r = _sg({"solution.py": code}, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_rebuild_calls_no_candidate_code(self):
        r = _sg({"solution.py": self.CODE},
                "import unittest\nfrom solution import start, bind, put, size, XS\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                "        c = {}\n        xs = start([(1, 10), (1, 11), (1, 12)])\n        bind(c)\n        for i in range(3):\n"
                "            put(i, False)\n        n = [x.calls for x in xs]\n        c['new'] = 1\n        self.assertEqual(size(), 4)\n"
                "        self.assertEqual([x.calls for x in xs], n)\n")
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])


SHARED_FOUR = ("deque", "OrderedDict", "Counter", "defaultdict")


class S73_TheFourCollectionsAreShared(unittest.TestCase):
    """Before this, a deque, OrderedDict, Counter or defaultdict travelled as a copy: a wrong candidate that emptied
    the test's own one passed a test that it is unchanged, and an honest one that was told to change it failed. They are
    shared by identity now, as list, dict, set and bytearray are."""
    NEW = {"deque": "collections.deque([1, 2])", "OrderedDict": "collections.OrderedDict(a=1, b=2)",
           "Counter": "collections.Counter('aab')", "defaultdict": "collections.defaultdict(list, a=[1])"}
    CHANGE = {"deque": ("c.append(9)", "[1, 2, 9]"), "OrderedDict": ("c.move_to_end('a')", "['b', 'a']"),
              "Counter": ("c['z'] += 1", "['a', 'b', 'z']"), "defaultdict": ("c['z'].append(1)", "['a', 'z']")}
    HEAD = "import collections, unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        "

    def check(self, code, body, right):
        files, tests = {"solution.py": "import collections\n" + code}, self.HEAD + body.replace("\n", "\n        ") + "\n"
        self.assertEqual(_plain_python(files, tests), right, "plain Python")
        r = _sg(files, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass" if right else "model-failure", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_measured_cases(self):
        for t in SHARED_FOUR:
            new, (change, after) = self.NEW[t], self.CHANGE[t]
            unchanged = "c = " + new + "\nf(c)\nself.assertEqual(c, " + new + ")"
            with self.subTest(t, case="a wrong candidate empties it"):
                self.check("def f(c):\n    c.clear()\n", unchanged, False)
            with self.subTest(t, case="a right candidate leaves it"):
                self.check("def f(c):\n    return len(c)\n", unchanged, True)
            with self.subTest(t, case="a right candidate changes it"):
                self.check("def f(c):\n    " + change + "\n", "c = " + new + "\nf(c)\nself.assertEqual(list(c), " + after + ")", True)
            with self.subTest(t, case="one returned twice is one"):
                self.check("def f():\n    c = " + new + "\n    return [c, c]\n", "a = f()\nself.assertIs(a[0], a[1])", True)
                self.check("def f():\n    c = " + new + "\n    return [c, c]\n", "a = f()\nself.assertIsNot(a[0], a[1])", False)
            with self.subTest(t, case="the test's change reaches the candidate's own"):
                self.check("C = " + new + "\ndef f():\n    return C, len(C)\n",
                           "c, n = f()\nc.clear()\nself.assertEqual((n, f()[1]), (2, 0))".replace("(2,", "(%d," % (1 if t == "defaultdict" else 2)), True)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_each_type_adds(self):
        for name, code, body in (
                ("maxlen", "def f(c):\n    c.append(3)\n    return collections.deque([1, 2, 3], 2)\n",
                 "c = collections.deque([1, 2], 2)\nd = f(c)\nself.assertEqual((list(c), c.maxlen, list(d), d.maxlen), ([2, 3], 2, [2, 3], 2))"),
                ("a Counter's missing key", "def f(c):\n    return c['none'], len(c)\n", "self.assertEqual(f(collections.Counter('a')), (0, 1))"),
                ("the test's own factory", "def f(d):\n    d['x'] += 1\n    d['y'] += 2\n",
                 "d = collections.defaultdict(lambda: 40)\nf(d)\nself.assertEqual((d['x'], d['y'], d['z']), (41, 42, 40))"),
                ("the candidate's factory", "def f():\n    return collections.defaultdict(lambda: [7])\n",
                 "d = f()\nd['a'].append(8)\nself.assertEqual(d['a'], [7, 8])"),
                ("nested factories", "def f():\n    return collections.defaultdict(lambda: collections.defaultdict(int))\n",
                 "d = f()\nd['a']['b'] += 5\nself.assertEqual(d['a']['b'], 5)"),
                ("a factory set later", "def f(d):\n    d.default_factory = None\n",
                 "d = collections.defaultdict(list)\nf(d)\nself.assertIsNone(d.default_factory)\nwith self.assertRaises(KeyError):\n    d['x']"),
                ("a cycle", "def f():\n    q = collections.deque()\n    q.append(q)\n    return q\n", "q = f()\nself.assertIs(q[0], q)"),
                ("in an exception's arguments", "def f(q):\n    q.append(1)\n    raise ValueError(q)\n",
                 "q = collections.deque()\nwith self.assertRaises(ValueError) as e:\n    f(q)\nself.assertIs(e.exception.args[0], q)")):
            with self.subTest(name):
                self.check(code, body, True)

    # random statements on one container, run by the test or by the candidate
    POOL = {
        "deque": ["c.append(%d)", "c.appendleft(%d)", "c.pop()", "c.popleft()", "c.rotate(%d)", "c.extend([%d, 5])", "c.clear()",
                  "c[0] = %d", "c.remove(%d)", "c.insert(1, %d)", "c.append([%d])", "c.append(c)", "c.reverse()",
                  "c.__init__([%d, 2, 3], 2)", "c.__init__([%d])", "c.__init__(maxlen=0)", "c.__init__([%d], 5)"],
        "OrderedDict": ["c[%d] = 1", "c.pop(%d)", "c.move_to_end(%d)", "c.move_to_end(%d, last=False)", "c.popitem()",
                        "c.popitem(last=False)", "c.setdefault(%d, [])", "c.clear()", "c.update({%d: 3})", "c[%d] = c", "c.__init__({%d: 4})"],
        "Counter": ["c[%d] += 2", "c.update([%d, 1])", "c.subtract([%d])", "del c[%d]", "c[%d]", "c.clear()", "c[%d] = 0",
                    "c[%d] += 0.5", "c[%d] = 'x'", "c.__init__([%d])"],
        "defaultdict": ["c[%d].append(1)", "c[%d]", "c.pop(%d)", "c.clear()", "c[%d] = [2]", "c.default_factory = list",
                        "c.default_factory = None", "c.setdefault(%d, [])", "c.default_factory = %d",
                        "c.default_factory = 'list'", "c.default_factory = (1, [%d])", "c.__init__(int)", "c.__init__(None, {%d: 1})"]}
    START = {"deque": ["collections.deque()", "collections.deque([1, 2, 3], 3)"], "OrderedDict": ["collections.OrderedDict()"],
             "Counter": ["collections.Counter([1, 1, 2])"], "defaultdict": ["collections.defaultdict(list)", "collections.defaultdict(set)"]}
    RUN = ("def run(text, c):\n    try:\n        exec(text, {'c': c})\n        return 'ok'\n    except Exception as e:\n"
           "        return type(e).__name__\n"
           "def look(xs):\n    c = xs[0]\n    items = list(c.items()) if hasattr(c, 'items') else list(c)\n"
           "    return repr([type(c).__name__, items, getattr(c, 'maxlen', 0), xs[1] is c, xs[2]['k'] is c,\n"
           "                 getattr(getattr(c, 'default_factory', None), '__name__', getattr(c, 'default_factory', None))])\n")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_random_programs_against_plain_python(self):
        import collections, random
        body = ""
        for seed in range(120):
            r = random.Random(seed)
            t = SHARED_FOUR[seed % 4]
            start, g, want = r.choice(self.START[t]), {"collections": collections}, []
            exec(self.RUN, g)
            c = eval(start, g)
            xs = [c, c, {"k": c}]
            body += "    def test_%d(self):\n        c = %s\n        xs, got = [c, c, {'k': c}], []\n" % (seed, start)
            for _ in range(r.randint(4, 12)):
                text = r.choice(self.POOL[t])
                text = text % r.randint(0, 4) if "%d" in text else text
                want += [g["run"](text, c), g["look"](xs)]
                where = r.choice(["run(%r, c)", "S.run(%r, xs[1])"]) % text
                body += "        got += [%s, %s(xs)]\n" % (where, r.choice(["look", "S.look"]))
            body += "        self.assertEqual(got, %r)\n" % (want,)
        r = _sg({"solution.py": "import collections\n" + self.RUN},
                "import collections, unittest\nimport solution as S\n" + self.RUN + "class T(unittest.TestCase):\n" + body)
        bad = sorted(int(t.rsplit("_", 1)[1]) for t, o in r["tests"].items() if o != "pass")
        self.assertEqual((bad, r["violations"], len(r["tests"])), ([], [], 120), r["detail"])


class S74_ForgedCollectionsAreRefused(unittest.TestCase):
    """What S73 opened up in the runner accepts nothing beyond the four types' own shape."""

    def runner(self):
        g = _runner_codec()
        return g, g["CODEC"]

    def test_new_entries(self):
        g, _ = self.runner()
        for name, entry in (
                ("maxlen text", {"~": "DQ", "v": [], "m": "3"}), ("maxlen negative", {"~": "DQ", "v": [], "m": -1}),
                ("maxlen true", {"~": "DQ", "v": [], "m": True}), ("maxlen huge", {"~": "DQ", "v": [], "m": 1 << 70}),
                ("longer than maxlen", {"~": "DQ", "v": [1, 2, 3], "m": 2}), ("deque of a dict", {"~": "DQ", "v": {"a": 1}, "m": None}),
                ("factory unknown", {"~": "DD", "v": [], "df": "eval"}), ("factory by a dunder", {"~": "DD", "v": [], "df": "__import__"}),
                ("factory number", {"~": "DD", "v": [], "df": 5}), ("factory of two", {"~": "DD", "v": [], "df": [1, 2]}), ("factory of a bad value", {"~": "DD", "v": [], "df": [{"~": "zz"}]}),
                ("factory a value", {"~": "DD", "v": [], "df": {"~": "T", "v": []}}),
                ("factory an unknown container", {"~": "DD", "v": [], "df": [{"~": "t", "id": -9}]}),
                ("factory an unknown handle", {"~": "DD", "v": [], "df": [{"~": "P", "h": 999}]}),
                ("pairs", {"~": "OD", "v": [[1, 2, 3]]}), ("not a list", {"~": "CT", "v": "ab"}),
                ("unhashable key", {"~": "OD", "v": [[{"~": "t", "id": -1}, 1]]}),
                ("hash flood", {"~": "CT", "v": [[i * (2 ** 61 - 1), 1] for i in range(1, 40)]}),
                ("unknown tag", {"~": "XX", "v": []}), ("a namedtuple", {"~": "NT", "v": []})):
            with self.subTest(name):
                g, c = self.runner()
                with self.assertRaises(g["ProtocolError"]):
                    c.apply_sync(g["loads"](g["dumps"]({"-1": entry})))

    def test_changes_to_a_known_one(self):
        import collections
        for name, start, entry in (
                ("a deque longer than its new maxlen", collections.deque([1], 3), {"~": "DQ", "v": [1, 2, 3], "m": 2}),
                ("a deque's bad maxlen", collections.deque([1], 3), {"~": "DQ", "v": [1], "m": -4}),
                ("a deque as a list", collections.deque(), {"~": "L", "v": []}),
                ("an OrderedDict as a dict", collections.OrderedDict(), {"~": "D", "v": []}),
                ("a dict as a Counter", {}, {"~": "CT", "v": []}),
                ("a defaultdict as a dict", collections.defaultdict(list), {"~": "D", "v": []})):
            with self.subTest(name):
                g, c = self.runner()
                c.enc_value(start)
                with self.assertRaises(g["ProtocolError"]):
                    c.apply_sync({"1": entry})

    def test_a_factory_the_candidate_names_runs_nothing_while_decoding(self):
        g, c = self.runner()
        ran = []
        w = c.enc_value(lambda: ran.append(1))
        c.apply_sync({"-1": {"~": "DD", "v": [["a", 1]], "df": [{"~": "P", "h": w["h"]}]}})
        c.apply_sync({"-1": {"~": "DD", "v": [["a", 2]], "df": [{"~": "P", "h": w["h"]}]}})
        self.assertEqual(ran, [])


class S75_WhatIsCheckedIsWhatIsSent(unittest.TestCase):
    """ChatGPT's review of b0e2722 (P2): _fits hashed a datetime itself, but the runner holds what its text decodes to. A
    tzinfo of the candidate's own can answer differently each time, so 33 members with different hashes were decoded as
    one instant and refused (security-failure). The text is now made once per value or entry, and the check decodes that
    very text. Members that decode to equal values are not sent as a set either: fewer of them were merged silently."""
    TZ = ("import datetime\nclass Z(datetime.tzinfo):\n    def __init__(self, k, first=0):\n        self.k, self.n, self.first = k, 0, first\n"
          "    def utcoffset(self, d):\n        self.n += 1\n        return datetime.timedelta(minutes=self.first if self.n == 1 else self.k)\n"
          "    def dst(self, d):\n        return None\n"
          "def make(n):\n    return [datetime.datetime(2020, 1, 1, 0, i, tzinfo=Z(i)) for i in range(n)]\n")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_datetimes_whose_offset_changes(self):
        for n in (33, 5):
            for name, code, body in (
                    ("set", "def f():\n    return set(make(%d))\n", "len(f())"), ("frozenset", "def f():\n    return frozenset(make(%d))\n", "len(f())"),
                    ("dict", "def f():\n    return dict.fromkeys(make(%d))\n", "len(f())"),
                    ("in tuples", "def f():\n    return {(d,) for d in make(%d)}\n", "len(f())"),
                    ("times", "def f():\n    return {d.timetz() for d in make(%d)}\n", "len(f())")):
                for want in (n, 1):
                    with self.subTest(name, n=n, want=want):
                        files = {"solution.py": self.TZ + code % n}
                        tests = ("import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                                 "        self.assertEqual(" + body + ", %d)\n" % want)
                        r = _sg(files, tests)
                        self.assertEqual(r["violations"], [], r["detail"])
                        # never one member for several. A shared set or dict is checked twice in a message; when its
                        # second answers decode to one instant, the run ends
                        self.assertIn(r["outcome"], ("pass", "model-failure") if want == n else ("model-failure",), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_honest_zones(self):
        zone = "import datetime, zoneinfo\nclass UTC(datetime.tzinfo):\n    def utcoffset(self, d):\n        return datetime.timedelta(0)\n    dst = utcoffset\n"
        for name, code, body in (
                ("a zone of the candidate's own", "def f():\n    return {datetime.datetime(2020, 1, 1, h, tzinfo=UTC()) for h in range(24)}\n",
                 "import datetime\n        self.assertEqual(f(), {datetime.datetime(2020, 1, 1, h, tzinfo=datetime.timezone.utc) for h in range(24)})"),
                ("a clock change", "def f():\n    z = zoneinfo.ZoneInfo('Europe/Paris')\n"
                 "    return {datetime.datetime(2020, 3, 29, h, 30, tzinfo=z) for h in (2, 3)}\n", "self.assertEqual(len(f()), 2)")):
            with self.subTest(name):
                files, tests = {"solution.py": zone + code}, ("import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n"
                                                              "    def test_x(self):\n        " + body + "\n")
                self.assertTrue(_plain_python(files, tests))
                r = _sg(files, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_in_the_tests_own_container_it_is_never_a_violation_or_a_merge(self):
        r = _sg({"solution.py": self.TZ + "def f(s):\n    s.update(make(33))\n"},
                "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                "        s = set()\n        f(s)\n        self.assertEqual(len(s), 1)\n")
        self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    def test_ordinary_datetimes_are_sent_as_before(self):
        import datetime, zoneinfo
        e, rn = _exec_codec(), _runner_codec()
        utc, paris = datetime.timezone.utc, zoneinfo.ZoneInfo("Europe/Paris")
        members = {datetime.datetime(2020, 1, 1, 0, i, tzinfo=z) for i in range(40) for z in (None, utc, paris)}
        members |= {datetime.time(1, i) for i in range(40)} | {datetime.date(2020, 1, i) for i in range(1, 29)}
        msg = {"ok": e["CODEC"].enc_value(members, share=True)}
        msg["s"] = e["CODEC"].sync_state()
        m = rn["loads"](e["dumps"](msg))
        rn["CODEC"].apply_sync(m["s"])
        out = rn["CODEC"].dec_value(m["ok"])
        self.assertIs(type(out), set)
        self.assertEqual(out, members)

    def test_each_text_is_made_once_per_entry(self):
        import datetime
        calls = []

        class Z(datetime.tzinfo):
            def utcoffset(self, d):
                calls.append(1)
                return datetime.timedelta(0)
        e = _exec_codec()["CODEC"]
        d = datetime.datetime(2020, 1, 1, tzinfo=Z())
        s = {d}
        e.enc_value(s, share=True)
        del calls[:]
        e.sync_state()
        self.assertEqual(len(calls), 1)

    def test_a_list_that_grows_while_it_is_encoded_is_counted_in_full(self):
        g = _exec_codec()
        e = g["CODEC"]
        out = []

        class H:
            def __hash__(self):
                if len(out) < 50:
                    out.extend([0] * 49)
                return 1
        out.append(H())
        e.memo, e.ecount = {}, 0
        e.enc_contents(out)
        self.assertEqual(e.ecount, len(out))


class S76_ExactlyAsPlainPythonOrRefused(unittest.TestCase):
    """ChatGPT's review of 3ce9a92 and the author's own checks of it. A container the test changed is brought up to date
    in the executor with every stored hash, order and member as plain Python has them, or the run ends: nothing is
    guessed. On 3ce9a92 an OrderedDict was built again with other hashes, or in its table's order, so a wrong candidate
    could pass; one with two keys of equal hash hung the run; a deque whose __init__ was called again was a violation."""
    CODE = r"""
import collections, datetime, itertools
class K:
    def __init__(self, h):
        self.h, self.arm = h, False
    def __hash__(self):
        if self.arm:
            raise ValueError('hash')
        return self.h
    def __eq__(self, o):
        if self.arm:
            raise ValueError('eq')
        return self is o
class Z(datetime.tzinfo):
    def __init__(self):
        self.m, self.arm = 0, False
    def utcoffset(self, d):
        if self.arm:
            raise ValueError('zone')
        return datetime.timedelta(minutes=self.m)
    def dst(self, d):
        return None
XS, DS, C = [], [], []
def start(hs, days):
    XS[:] = [K(h) for h in hs]
    DS[:] = [datetime.datetime(2020, 1, 1 + d, tzinfo=Z()) for d in range(days)]
    return list(XS)
def bind(c):
    C[:] = [c]
def key(i):
    return XS[i] if i < 10 else (XS[i - 10], 1) if i < 20 else DS[i - 20]
def tried(f):
    try:
        return f()
    except (ValueError, KeyError) as e:
        return type(e).__name__
def put(i):
    c = C[0]
    return tried(lambda: (c.add(key(i)) if isinstance(c, set) else c.__setitem__(key(i), i), 'ok')[1])
def state(i, h, arm):
    XS[i].h, XS[i].arm = h, arm
def putstate(i, h, arm):
    r = put(i)
    state(i, h, arm)
    return r
def zone(i, m, arm):
    DS[i].tzinfo.m, DS[i].tzinfo.arm = m, arm
def has(i):
    return tried(lambda: key(i) in C[0])
def drop(i):
    c = C[0]
    return tried(lambda: (c.remove(key(i)) if isinstance(c, set) else c.__delitem__(key(i)), 'ok')[1])
def move(i, last):
    return tried(lambda: (C[0].move_to_end(key(i), last), 'ok')[1])
def size():
    return len(C[0])
def name(k):
    if type(k) is tuple:
        return ['t', name(k[0])]
    for n, xs in (('x', XS), ('d', DS)):
        for i, x in enumerate(xs):
            if k is x:
                return [n, i]
    return k if type(k) is str else ['copy', repr(k)]
def order():
    c = C[0]
    r = tried(lambda: [name(k) for k in itertools.islice(c, 40)])   # a damaged OrderedDict can go round for ever
    return sorted(r, key=str) if isinstance(c, set) else r
"""
    KINDS = {"OrderedDict": "collections.OrderedDict()", "dict": "{}", "set": "set()", "Counter": "collections.Counter()",
             "defaultdict": "collections.defaultdict(list)"}

    @classmethod
    def program(cls, r):
        """Random steps: ('test', statement) or ('ask', expression). The test stores, finds, deletes and copies too, also
        an object whose hash has changed, compares with a copy made earlier, and hands a container over long after it
        was made."""
        kind = r.choice(["OrderedDict", "OrderedDict", *cls.KINDS])
        n, days = r.randint(1, 4), r.randint(0, 2)
        steps = [("test", "c = " + cls.KINDS[kind]), ("test", "xs = start(%r, %d)" % ([r.choice([1, 1, 2, 7, 12]) for _ in range(n)], days)),
                 ("test", "bind(c)"), ("test", "b = c.copy()")]
        fresh = 0
        copies = {"set": ["c = set(c)", "c = c.copy()", "c = set(frozenset(c))", "c = c | {'m'}"], "OrderedDict": ["c = c.copy()"],
                  "dict": ["c = dict(c)", "c = {**c}", "c = {k: 1 for k in c}"], "Counter": ["c = collections.Counter(c)", "c = c.copy()"],
                  "defaultdict": ["c = c.copy()", "c = collections.defaultdict(list, c)"]}[kind]

        def key():
            return r.choice([r.randrange(n), r.randrange(n), 10 + r.randrange(n)] + ([20 + r.randrange(days)] if days else []))
        for _ in range(r.randint(4, 12)):
            k, i = r.random(), r.randrange(n)
            if k < .22:
                steps.append(("ask", "put(%d)" % key()))
            elif k < .36:
                steps.append(("ask", "putstate(%d, %d, %r)" % (i, r.choice([1, 2, 5, 7, 9, 12]), r.random() < .2)))
            elif k < .46:
                steps.append(("ask", "state(%d, %d, %r)" % (i, r.choice([1, 2, 5, 7]), r.random() < .3)))
            elif k < .52 and days:
                steps.append(("ask", "zone(%d, %d, %r)" % (r.randrange(days), r.choice([0, 0, 5]), r.random() < .4)))
            elif k < .74:
                fresh += 1
                steps.append(("test", "c.add('n%d')" % fresh if kind == "set" else "c['n%d'] = %d" % (fresh, r.choice([1, 2]))))
            elif k < .8 and fresh:
                steps.append(("test", ("c.discard('n%d')" if kind == "set" else "c.pop('n%d', None)") % r.randint(1, fresh)))
            elif k < .86 and kind == "OrderedDict":
                j = r.choice([("ask", "move(%d, %r)" % (key(), r.random() < .5)), ("test", "'n1' in c and c.move_to_end('n1', %r)" % (r.random() < .5))])
                steps.append(j)
            elif k < .88:
                steps.append(("test", r.choice(["c.discard(xs[%d])", "c.add(xs[%d])"] if kind == "set" else ["c.pop(xs[%d], None)", "c[xs[%d]] = 3"]) % i))
            elif k < .9:
                steps.append(("ask", "xs[%d] in c" % i))
            elif k < .95 and not days:   # a datetime in a copy loses its own zone (a stated limit)
                steps.append(("test", r.choice(copies)))
                j = r.randrange(n)
                if r.random() < .4:
                    steps.append(("test", "c.add(xs[%d])" % j if kind == "set" else "c[xs[%d]] = 4" % j))
                if r.random() < .6:
                    steps.append(("ask", "state(%d, %d, %r)" % (j, r.choice([1, 2, 5, 7]), r.random() < .2)))
                steps.append(("test", "bind(c)"))
            elif k < .97:
                steps.append(r.choice([("ask", "c == b"), ("ask", "c == b"), ("test", "b = c.copy()")]))
            elif k < .985:
                steps.append(("ask", "drop(%d)" % key()))
            else:
                steps.append(("ask", "has(%d)" % key()))
        return steps + [("ask", "size()"), ("ask", "order()")] + [("ask", "has(%d)" % i) for i in range(n)]

    PLAIN = r"""
import collections, json, os, re, resource, select, sys
code, programs = json.load(sys.stdin)
out = []
for steps in programs:
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                   # one process each: CPython's own OrderedDict can hang on such keys
        resource.setrlimit(resource.RLIMIT_AS, (1 << 29, 1 << 29))
        g, got = {'collections': collections}, []
        try:
            exec(code, g)
            stored, keep = {}, []                  # id(container) -> {id(object): the hash it is stored with there}
            def within(c):
                return list(c) if isinstance(c, set) else list(dict.keys(c))
            for kind, text in steps:
                x = re.search(r'xs\[(\d)\]', text)
                name = text.split('(')[0]
                c = g['C'][0] if kind == 'ask' and not x else g.get('c')
                if not x and kind == 'ask' and name in ('has', 'put', 'putstate', 'drop', 'move'):
                    x = re.search(r'\((\d+)', text)
                    x = x if int(x[1]) < 10 else None
                x = g['XS'][int(x[1])] if x else None
                here = stored.get(id(c), {})
                changed = [] if c is None else [k for k in within(c) if type(k) is g['K'] and here[id(k)] != k.h]
                luck = any(k is x for k in changed) or (name == 'order' and changed and isinstance(c, collections.OrderedDict))
                if luck and name not in ('has', 'order') and ' in c' not in text:
                    raise LookupError
                h = x.h if x is not None else 0
                if kind == 'test':
                    exec(text, g)
                else:
                    got.append('?' if luck and ' in c' in text else eval(text, g))
                new = c if kind == 'ask' or c is None else g['c']
                if new is not None:
                    keep.append(new)
                    old = here if ' for k in c' not in text else {}   # this one hashes them again
                    stored[id(new)] = {id(k): old.get(id(k), h if k is x else k.h) for k in within(new) if type(k) is g['K']}
                if luck and got:
                    got[-1] = '?'
        except BaseException:                      # the test's own statement raised
            got = None
        os.write(w, json.dumps(got).encode())
        os._exit(0)
    ready = select.select([r], [], [], 1)[0]
    out.append(json.loads(os.read(r, 1 << 16)) if ready else None)
    if not ready:
        os.kill(pid, 9)
    os.waitpid(pid, 0)
    os.close(r)
    os.close(w)
print(json.dumps(out))
"""

    @classmethod
    def answers(cls, programs, seeds=range(1, 13)):
        """Plain Python's answers to each program, or None when it has none, or not one. When the hash of a key differs
        from the one it was stored with, CPython finds it by identity only if the lookup happens to pass its slot, which
        depends on the process's string hashes and on what the table held before (a stated limit). Such an answer is
        '?', and a program that acts on one has none. That the stored hash is kept shows when the key gets it back."""
        import json, os, subprocess, sys as _s
        runs = [json.loads(subprocess.run([_s.executable, "-c", cls.PLAIN], input=json.dumps([cls.CODE, programs]), text=True,
                                          capture_output=True, check=True, env=dict(os.environ, PYTHONHASHSEED=str(h))).stdout) for h in seeds]
        return [a[0] if all(x == a[0] for x in a) else None for a in zip(*runs)]

    @classmethod
    def result(cls, steps, want):
        """'same' or 'refused', the only two allowed, or what happened instead."""
        body = "".join("        " + (t if k == "test" else "got.append(" + t + ")") + "\n" for k, t in steps)
        r = SG._split_run({"solution.py": cls.CODE}, [("test_hidden.py", "import collections, unittest\nfrom solution import start, bind, put, putstate, "
                     "state, zone, has, drop, move, size, order\nclass T(unittest.TestCase):\n    def test_x(self):\n        got = []\n"
                     + body + "        want = %r\n        self.assertEqual(['?' if w == '?' else g for g, w in zip(got, want)], want)\n"
                     % (want,))], timeout=10)
        got = r["tests"].get("test_hidden.T.test_x")
        if r["violations"] or got not in ("pass", "error:ExecutorGone"):
            return "%s %s" % (got, r["violations"])
        return "same" if got == "pass" else "refused"

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_random_programs(self):
        import collections, random
        programs = [self.program(random.Random(seed)) for seed in range(110)]
        count = collections.Counter()
        for seed, (steps, want) in enumerate(zip(programs, self.answers(programs))):
            if want is None:
                continue
            got = self.result(steps, want)
            count[got] += 1
            with self.subTest(seed=seed):
                self.assertIn(got, ("same", "refused"), steps)
        self.assertGreater(count["same"], 2 * count["refused"], count)   # refusing is the exception


class S77_TheFindingsOn3ce9a92(unittest.TestCase):
    """Each finding of ChatGPT's review of 3ce9a92 and of the author's own checks, by name (S76 is the class). PASSES runs
    as plain Python does. NEVER_WRONG is a wrong answer that passed: it fails now, whether the run is refused or not."""
    HEAD = ("from collections import *\nimport datetime, threading, time\nclass K:\n    def __init__(self, h):\n        self.h = h\n"
            "    def __hash__(self):\n        return self.h\n    def __eq__(self, o):\n        return self is o\nA, B, O = K(1), K(2), []\n"
            "class Z(datetime.tzinfo):\n    bad = False\n    def utcoffset(self, d):\n        if Z.bad:\n            raise ValueError\n"
            "        return datetime.timedelta(0)\n    def dst(self, d):\n        return None\nD = datetime.datetime(2020, 1, 1, tzinfo=Z())\n"
            "def bind(c):\n    O[:] = [c]\ndef ping(*a):\n    return len(O[0]) if O else 0\n")
    PASSES = {
        "P1-01 an OrderedDict keeps a key's stored hash": (
            "def f(d):\n    d[A] = 1\ndef change():\n    A.h = 9\ndef back():\n    A.h = 1\n    return A in O[0]\n",
            "d = OrderedDict()\nbind(d)\nf(d)\nchange()\nd['x'] = 1\nping()\nself.assertTrue(back())"),
        "P1-02 a deque's second __init__": (
            "def f(d):\n    d.__init__([2, 3, 4, 5], maxlen=5)\n",
            "d = deque([1], maxlen=3)\nf(d)\nself.assertEqual((list(d), d.maxlen), ([2, 3, 4, 5], 5))"),
        "P1-02 by the test": (
            "def f():\n    return O[0].maxlen, list(O[0])\n",
            "d = deque([1], maxlen=3)\nbind(d)\nd.__init__([7, 8], maxlen=1)\nself.assertEqual(f(), (1, [8]))"),
        "P2-03 a factory that is data": (
            "def f(d):\n    d.default_factory = 42\ndef back():\n    try:\n        O[0]['x']\n    except TypeError:\n        return 'TypeError'\n",
            "d = defaultdict(list)\nbind(d)\nf(d)\nself.assertEqual(d.default_factory, 42)\nself.assertEqual(back(), 'TypeError')\n"
            "with self.assertRaises(TypeError):\n    d['y']"),
        "P2-04 the order after move_to_end": (
            "def f(d):\n    d[A] = 1\n    d[B] = 2\n    d.move_to_end(A)\n", "d = OrderedDict()\nf(d)\nself.assertEqual(list(d.values()), [2, 1])"),
        "P2-05 a key keeps its zone": (
            "def f(c):\n    c[D] = c[A] = 1\ndef back():\n    Z.bad = True\n    return any(k is D for k in O[0])\n",
            "c = {}\nbind(c)\nf(c)\nc['x'] = 1\nself.assertTrue(back())\nc['y'] = 1\nself.assertEqual((ping(), back()), (4, True))"),
        "an OrderedDict whose keys share a hash": (
            "class P:\n    def __init__(self, n):\n        self.n = n\n    def __hash__(self):\n        return hash(len(self.n))\n"
            "    def __eq__(self, o):\n        return isinstance(o, P) and self.n == o.n\n"
            "def f(d=None):\n    d = OrderedDict() if d is None else d\n    for n in ('ab', 'ba', 'cd'):\n        d[P(n)] = n\n    return d\n",
            "d, e = f(), OrderedDict()\nf(e)\nping()\nfor n in range(20):\n    e['n%d' % n] = n\n    ping()\n"
            "self.assertEqual((list(d.values()), list(e.values())[:3], len(e)), (['ab', 'ba', 'cd'], ['ab', 'ba', 'cd'], 23))"),
        "a dict of 5,000 namedtuples with a hash of their own": (
            "from typing import NamedTuple\nclass P(NamedTuple):\n    x: int\n    def __hash__(self):\n        return hash(self.x)\n"
            "def f(c):\n    c[A] = 1\n    for i in range(5000):\n        c[P(i)] = i\n",
            "import time\nc = {}\nbind(c)\nf(c)\nfor n in range(3):\n    c['n'] = n\n    ping()\nself.assertEqual(ping(), 5002)"),
    }
    NEVER_WRONG = {
        "P1-01 changed in the request that stored it": (
            "def f(d):\n    d[A] = 1\n    A.h = 9\ndef back():\n    A.h = 1\n    return A in O[0]\n",
            "d = OrderedDict()\nbind(d)\nf(d)\nd['x'] = 1\nping()\nself.assertFalse(back())"),
        "compared with a snapshot": (
            "def f(d):\n    if A in d:\n        del d[A]\n        A.h = 5\n    d[A] = 1\n",
            "d = {}\nf(d)\nbefore = dict(d)\nf(d)\nself.assertEqual(d, before)"),
        "compared with another container": (
            "def f(d):\n    d[A] = 1\ndef back():\n    A.h = 5\n    return {A: 1}\n", "d = {}\nf(d)\nself.assertEqual(back(), d)"),
        "P2-04 the table's order is not the order": (
            "def f(d):\n    d[A] = 1\n    d[B] = 2\n    d.move_to_end(A)\n    A.h = 5\n",
            "d = OrderedDict()\nf(d)\nself.assertEqual(list(d.values()), [1, 2])"),
        "an attribute set on a Counter": ("def f(c):\n    c.label = 'x'\n", "c = Counter()\nf(c)\nself.assertFalse(hasattr(c, 'label'))"),
        "an attribute set on an OrderedDict": ("def f(c):\n    c.label = 'x'\n", "c = OrderedDict()\nf(c)\nself.assertFalse(hasattr(c, 'label'))"),
        "a changed hash is not found again": (
            "def f(d):\n    d[A] = 1\n    A.h = 5\ndef back():\n    return A in O[0]\n",
            "d = {}\nbind(d)\nf(d)\nd['x'] = 1\nself.assertTrue(back())"),
    }

    def run_one(self, code, body, right):
        names = [n for n in ("f", "back", "change") if "def " + n + "(" in code]
        files = {"solution.py": self.HEAD + code}
        tests = ("import unittest\nfrom collections import *\nfrom solution import " + ", ".join(names + ["bind", "ping"])
                 + "\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "\n")
        self.assertEqual(_plain_python(files, tests), right, "plain Python")
        return _sg(files, tests)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_as_plain_python(self):
        for name, (code, body) in self.PASSES.items():
            with self.subTest(name):
                r = self.run_one(code, body, True)
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_wrong_answer_never_passes(self):
        for name, (code, body) in self.NEVER_WRONG.items():
            with self.subTest(name):
                r = self.run_one(code, body, False)
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_p2_06_nested_shared_tuples_cost_a_bounded_time(self):
        import time
        code = "def f(c, n):\n    x = (A, A)\n    for _ in range(n):\n        x = (x, x)\n    c[x] = 1\n"
        for n, outcome in ((12, "pass"), (21, "model-failure")):   # the second is refused: a stated limit
            with self.subTest(n):
                tests = ("import unittest\nfrom solution import f, ping\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                         "        c = {}\n        f(c, %d)\n        c['x'] = 1\n        ping()\n        self.assertEqual(len(c), 2)\n" % n)
                start = time.monotonic()
                r = _sg({"solution.py": self.HEAD + code}, tests)
                self.assertEqual((r["outcome"], r["violations"]), (outcome, []), r["detail"])
                self.assertLess(time.monotonic() - start, 15)

    def test_carrying_keys_does_not_take_quadratic_time(self):
        import time
        g = _exec_codec()

        def cost(n):
            d = {(object(), i): i for i in range(n)}
            ids, times = {id(k) for k in d}, []
            for _ in range(3):
                start = time.process_time()
                self.assertEqual(len(g["CODEC"]._carried(d, ids)), n)
                times.append(time.process_time() - start)
            return min(times)
        self.assertLess(cost(16000), 9 * cost(4000))   # n log n: about 5 times; quadratic: 16 times and more

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_key_the_test_stored_or_copied_keeps_that_hash(self):
        """The coordinator's question on the first version of this change: a key new to the executor went under the hash
        it had when the container arrived, not the one it was stored with. Found later: a wrong answer passed."""
        code = ("def move(h):\n    A.h = h\ndef get():\n    return A\ndef f(d):\n    d[A] = 1\n"
                "def back(c, h):\n    A.h = h\n    return A in c\n")
        for name, body, exact in (
                ("a dict made before the change", "c = {get(): 1}\nmove(5)\nself.assertTrue(back(c, 1))", True),
                ("a set made before the change", "c = {get()}\nmove(5)\nself.assertTrue(back(c, 1))", True),
                ("a dict of the dict", "d = {}\nf(d)\nmove(5)\nc = dict(d)\nself.assertTrue(back(c, 1))", True),
                ("a set of the dict", "d = {}\nf(d)\nmove(5)\nc = set(d)\nself.assertTrue(back(c, 1))", True),
                ("a frozenset of the dict", "d = {}\nf(d)\nmove(5)\nc = frozenset(d)\nself.assertTrue(back(c, 1))", True),
                ("stored under another hash than the first, copied",
                 "x = get()\nmove(5)\nd = {}\nf(d)\nmove(1)\nc = dict(d)\nself.assertTrue(back(c, 5))", False),
                ("stored by the test under another hash than the first",
                 "x = get()\nmove(5)\nc = {x: 1}\nmove(1)\nself.assertTrue(back(c, 5))", False),
                ("used by the test after the change", "d = {}\nf(d)\nmove(8)\nself.assertFalse(get() in {2: 2})", False)):
            with self.subTest(name):
                tests = ("import unittest\nfrom solution import f, move, get, back, bind\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                         + body.replace("\n", "\n        ") + "\n")
                files = {"solution.py": self.HEAD + code}
                self.assertTrue(_plain_python(files, tests))
                r = _sg(files, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass" if exact else "model-failure", []), r["detail"])
                wrong = tests.replace("assertTrue", "assertX").replace("assertFalse", "assertTrue").replace("assertX", "assertFalse")
                self.assertFalse(_plain_python(files, wrong))
                r = _sg(files, wrong)
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_tests_own_lookup_of_a_key_whose_hash_changed_ends_the_run(self):
        """It found the key by the first hash: a wrong answer passed. Checked even when it is the last thing a test does,
        and when candidate code waiting for the test's reply catches every error."""
        code = ("def f(d):\n    d[A] = 1\n    A.h = 6\ndef get():\n    return A\ndef call(g):\n    A.h = 6\n    try:\n        g()\n"
                "    except BaseException:\n        pass\n    return 1\n")
        for body in ("d = {}\nx = get()\nf(d)\nself.assertTrue(x in d)",
                     "x = get()\nd = {x: 1}\nself.assertEqual(call(lambda: self.assertTrue(x in d)), 1)"):
            with self.subTest(body):
                tests = ("import unittest\nfrom solution import f, get, call\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                         + body.replace("\n", "\n        ") + "\n    def test_y(self):\n        self.assertTrue(True)\n")
                r = _sg({"solution.py": self.HEAD + code}, tests)
                self.assertEqual((r["outcome"], r["violations"], r["tests"]["test_hidden.T.test_x"]),
                                 ("model-failure", [], "error:ExecutorGone"), r["detail"])
                self.assertIn("an object's hash changed after it was sent to the test", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_key_under_another_hash_than_the_runners_ends_the_run(self):
        """Found by S76: the runner holds an object under the hash it was first sent with. When a container holds it
        under another, a lookup of a different object can meet it, or miss its equal (a plain key too: an int subclass).
        A container the test does not have yet goes as a reference: it is the candidate's own, and exact."""
        code = ("class E:\n    def __init__(self, h):\n        self.h = h\n    def __hash__(self):\n        return self.h\n"
                "    def __eq__(self, o):\n        return type(o) is E\nclass I(int):\n    __hash__ = lambda self: H[0]\n"
                "P, Q, H = E(1), E(1), [5]\nJ = I(5)\ndef give():\n    return [P, Q, J]\ndef put(d):\n    P.h = 2\n    d[P] = 1\n"
                "def puti(d):\n    H[0] = 6\n    d[J] = 1\ndef new():\n    P.h = 2\n    return {P: 1}\n")
        for body, right, want in (
                ("put(d)\nself.assertFalse(xs[1] in d)", True, "model-failure"),
                ("put(d)\nself.assertTrue(xs[1] in d)", False, "model-failure"),
                ("puti(d)\nself.assertTrue(5 in d)", False, "model-failure"),
                ("d = new()\nself.assertEqual((len(d), 'm' in d, xs[1] in d), (1, False, False))", True, "pass")):
            with self.subTest(body):
                files = {"solution.py": code}
                tests = ("import unittest\nfrom solution import give, put, puti, new\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                         "        xs, d = give(), {}\n        " + body.replace("\n", "\n        ") + "\n")
                self.assertEqual(_plain_python(files, tests), right)
                r = _sg(files, tests)
                self.assertEqual((r["outcome"], r["violations"]), (want, []), r["detail"])
                self.assertEqual("an object's hash changed after it was sent to the test" in r["detail"], want != "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_one_object_stored_under_two_hashes_ends_the_run(self):
        """The programs S72 leaves out: stored again under another hash in one container, or in a second one."""
        code = "def f(d):\n    d[A] = 1\ndef change():\n    A.h = 5\ndef back(d):\n    d.pop(A, None)\n    d[A] = 1\n    return len(d)\n"
        for first, second in (("c", "c"), ("c", "e")):
            with self.subTest(second):
                body = "c, e = {}, {}\nf(%s)\nchange()\n%s.clear()\nself.assertEqual(back(%s), 1)" % (first, second, second)
                files = {"solution.py": self.HEAD + code}
                tests = ("import unittest\nfrom solution import f, change, back\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                         + body.replace("\n", "\n        ") + "\n")
                self.assertTrue(_plain_python(files, tests))
                r = _sg(files, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
                self.assertIn("an object's hash changed after it was sent to the test", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_object_whose_hash_never_changes_is_not_affected(self):
        """And how often its __hash__ runs: once when it is first sent, once for each message after the test hashed it."""
        code = ("import dataclasses, enum\nN = []\n@dataclasses.dataclass(frozen=True)\nclass V:\n    x: int\nclass C(enum.Enum):\n    A = 1\n"
                "class H:\n    def __hash__(self):\n        N.append(1)\n        return 3\nX = H()\ndef get():\n    return X, V(1), C.A\n"
                "def calls():\n    return len(N)\n")
        tests = ("import unittest\nfrom solution import get, calls\nclass T(unittest.TestCase):\n    def test_x(self):\n        x, v, c = get()\n"
                 "        first = calls()\n        self.assertEqual(calls(), first)\n        d = {x: 1, v: 2, c: 3}\n        s = {x, v, c}\n"
                 "        self.assertEqual((d[x], d[v], d[c], len(s | set(d))), (1, 2, 3, 3))\n        n = calls()\n"
                 "        self.assertEqual((first, n, calls(), calls()), (1, 2, 2, 2))\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_builtin_subclass_with_a_computed_hash(self):
        """A tuple subclass hashes by what it holds: in C, but it can change all the same."""
        code = ("class T(tuple):\n    pass\nX = T((A,))\ndef f(d):\n    d[X] = 1\ndef back():\n    A.h = 5\n    return len(O[0])\n"
                "def has():\n    A.h = 1\n    return X in O[0]\n")
        body = "d = {}\nbind(d)\nf(d)\nback()\nd['x'] = 1\nback()\nself.assertTrue(has())"
        tests = ("import unittest\nfrom solution import f, back, has, bind\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                 + body.replace("\n", "\n        ") + "\n")
        files = {"solution.py": self.HEAD + code}
        self.assertTrue(_plain_python(files, tests))
        r = _sg(files, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_another_thread_gets_the_classs_own_answers(self):
        import threading
        g = _exec_codec()

        class P:
            def __init__(self, v):
                self.v = v

            def __hash__(self):
                return hash(self.v)

            def __eq__(self, o):
                return type(o) is P and self.v == o.v
        d, seen = {P(i): i for i in range(20)}, []
        with g["_StandIn"]([P(0)], {}):
            t = threading.Thread(target=lambda: seen.append([d.get(P(i)) for i in range(20)]))
            t.start()
            t.join()
            self.assertIsNone(d.get(P(3)))             # this thread is the one that rebuilds
        self.assertEqual(seen, [list(range(20))])
        self.assertEqual(d.get(P(3)), 3)

    def test_the_classes_are_restored_when_entering_fails(self):
        g = _exec_codec()

        class P:
            __hash__ = lambda self: 1

        class Q:
            __hash__ = lambda self: 1
        before = [dict(vars(c)) for c in (P, Q)]
        s = g["_StandIn"]([P(), Q()], {})
        real, calls = s._pair, []

        def pair(t, me):
            calls.append(t)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return real(t, me)
        s._pair = pair
        with self.assertRaises(KeyboardInterrupt):
            s.__enter__()
        self.assertEqual([dict(vars(c)) for c in (P, Q)], before)


class S78_ContainersTheTestDoesNotKeep(unittest.TestCase):
    """Break test of 77f302e, F1 to F3 (all but one also on b0e2722), as a class: random programs whose test changes a
    container it does not keep (get().append(x), del, nested ones, in a callback), looks up keys that are tuples and
    frozensets of objects with an __eq__ of their own, and lets the candidate's live iterators go on. S76 kept every
    container in a variable and had no such key. On 77f302e fewer than one in ten gave plain Python's answers."""
    CODE = r"""
import collections, dataclasses, typing
@dataclasses.dataclass(frozen=True)
class V:
    n: str
class W:
    def __init__(self, n):
        self.n = n
    def __eq__(self, o):
        return isinstance(o, W) and self.n == o.n
    def __hash__(self):
        return hash(self.n)
class P(collections.namedtuple('P', 'x y')):
    def tag(self):
        return 'P%s' % (self.x,)
class Q(typing.NamedTuple):
    x: object
    y: int = 2
    def tag(self):
        return 'Q%s' % (self.x,)
M, IT = {}, {}
def key(i):
    a, b, c = V('a'), W('b'), V('c')
    return [a, b, (a, b), (a, c), frozenset({a, b}), frozenset({a, c}), ((a, b), c), 'k', 5, (1, 'z'), Q(1), Q(a), frozenset({Q(1), a})][i]
def fill(n):
    return [n, [n], {'q': [n]}]
def setup(kinds):
    M.clear()
    IT.clear()
    for name, kind, ks in kinds:
        if kind == 'list': M[name] = [key(i) for i in ks] + [[1], {'a': [2]}]
        elif kind == 'deque': M[name] = collections.deque([key(i) for i in ks] + [[1]])
        elif kind == 'set': M[name] = {key(i) for i in ks}
        else:
            c = {'dict': dict, 'OrderedDict': collections.OrderedDict, 'Counter': collections.Counter,
                 'defaultdict': lambda: collections.defaultdict(list)}[kind]()
            for i in ks:
                c[key(i)] = i if kind == 'Counter' else [i]
            M[name] = c
def get(name):
    return M[name]
def both():
    return tuple(M[n] for n in sorted(M))
def wrap():
    return {'in': [M[n] for n in sorted(M)]}
def names(x):
    if type(x) in (V, W): return type(x).__name__ + x.n
    if type(x) is Q: return x.tag() + names(x[0])
    if isinstance(x, (tuple, frozenset, set)):
        r = [names(i) for i in x]
        return type(x).__name__ + repr(sorted(r) if not isinstance(x, tuple) else r)
    if isinstance(x, (list, collections.deque)): return type(x).__name__ + repr([names(i) for i in x])
    if isinstance(x, dict): return type(x).__name__ + repr([(names(k), names(v)) for k, v in x.items()])
    return repr(x)
def dump():
    return [names(M[n]) for n in sorted(M)]
def own(name, i):
    c = M[name]; k = key(i)
    return k in c
def start(name):
    IT[name] = iter(M[name])
def step(name):
    try:
        x = next(IT[name])
        return 'item' if isinstance(M[name], set) else names(x)
    except (StopIteration, RuntimeError, KeyError) as e:
        return type(e).__name__
def change(name, i):
    c = M[name]
    if isinstance(c, dict): c[key(i)] = 1 if isinstance(c, collections.Counter) else [9]
    elif isinstance(c, set): c.add(key(i))
    else: c.append(key(i))
def drop(name, i):
    c = M[name]
    try:
        if isinstance(c, dict): del c[key(i)]
        elif isinstance(c, set): c.remove(key(i))
        else: c.remove(key(i))
        return 'ok'
    except (KeyError, ValueError) as e:
        return type(e).__name__
def mk(i):
    return P(i, [i]) if i % 2 else Q(i)
def tag(p):
    return [p.tag(), isinstance(p, (P, Q))]
def call(f):
    r = f()
    return [names(r) if isinstance(r, (list, dict)) else None, dump()]
def keep(p):
    M.setdefault('z', []).append(p)
"""
    NAMES = "setup, get, both, wrap, dump, own, start, step, change, drop, key, mk, tag, call, keep"
    KINDS = ["list", "deque", "set", "dict", "OrderedDict", "Counter", "defaultdict"]

    @classmethod
    def program(cls, r):
        """Random steps: ('run', statement) or ('ask', expression)."""
        kinds = [(n, r.choice(cls.KINDS), r.sample(range(13), r.randint(1, 4))) for n in ("a", "b")[:r.randint(1, 2)]]
        st = [("run", "setup(%r)" % (kinds,))]
        for _ in range(r.randint(3, 9)):
            name, kind, ks = r.choice(kinds)
            g = r.choice(["get(%r)" % name] * 3 + ["both()[%d]" % [k[0] for k in kinds].index(name), "wrap()['in'][%d]" % [k[0] for k in kinds].index(name)])
            i = r.choice(ks + [r.randrange(13)])
            k = r.random()
            if k < .42:    # the test changes a container it does not keep
                v = "7" if kind == "Counter" else r.choice(["7", "[7]", "{'z': [7]}"])
                if kind in ("list", "deque"):
                    t = r.choice(["%s.append(" + v + ")", "%s.append(key(" + str(i) + "))", "%s[-1].append(3)" if kind == "deque" else "%s[-1]['a'].append(3)", "%s.clear()",
                                  "%s.pop()", "%s[0] = " + v, "%s.reverse()", "%s.remove(key(" + str(i) + "))", "%s.insert(1, " + v + ")"])
                elif kind == "set":
                    t = r.choice(["%s.add('n')", "%s.add(key(" + str(i) + "))", "%s.discard(key(" + str(i) + "))", "%s.remove(key(" + str(i) + "))", "%s.clear()", "%s.update({'u', 'w'})"])
                else:
                    t = r.choice(["%s['n'] = " + v, "%s[key(" + str(i) + ")] = " + v, "%s.pop(key(" + str(i) + "), None)", "%s.clear()", "%s.update({'k': " + v + "})",
                                  "list(%s.values())[0].append(4)", "%s.popitem()", "%s.setdefault(key(" + str(i) + "), " + v + ")"]
                                 + (["%s.move_to_end(key(" + str(i) + "))"] if kind == "OrderedDict" else []))
                if "popitem" in t and ("run", "start(%r)" % name) in st: t = "%s.clear()"   # the slot is used again: layout, a stated limit
                k = r.random()
                if k < .2 and " = " not in t: st.append(("ask", "call(lambda: %s and None)" % (t % g)))
                else: st.append(("run", t % g if k < .8 else "t = " + g + "; " + t % "t" + "; del t"))
            elif k < .47 and kind in cls.KINDS[3:]:
                st.append(("run", "with mock.patch.dict(%s, {'k': 8, 'p': 1}): got.append(dump())" % g))
            elif k < .62:  # the test looks something up
                q = ["key(%d) in %s" % (i, g), "len(%s)" % g, "%s == %s" % (g, g)]
                if kind in cls.KINDS[3:]: q += ["%s.get(key(%d))" % (g, i)]
                if kind in ("list", "deque"): q += ["%s.index(key(%d))" % (g, i), "%s.count(key(%d))" % (g, i)]
                if kind == "set": q += ["%s == {key(j) for j in %r}" % (g, ks), "%s - {key(%d)} == set()" % (g, i)]
                st.append(("ask", r.choice(q)))
            elif k < .72: st += [("run", "start(%r)" % name), ("ask", "step(%r)" % name)]
            elif k < .80: st.append(("ask", "step(%r)" % name) if ("run", "start(%r)" % name) in st else ("ask", "own(%r, %d)" % (name, i)))
            elif k < .86: st.append(("run", "change(%r, %d)" % (name, i)))
            elif k < .90: st.append(("ask", "drop(%r, %d)" % (name, i)))
            elif k < .94: st.append(r.choice([("ask", "tag(mk(%d))" % i), ("run", "keep(mk(%d))" % i), ("ask", "[tag(p) for p in [mk(%d), mk(3)]]" % i)]))
            else: st.append(("ask", "dump()"))
        return st + [("ask", "dump()")] + [("ask", "own(%r, %d)" % (n, ks[0])) for n, _, ks in kinds] + [("ask", "step(%r)" % n) for n, _, _ in kinds if ("run", "start(%r)" % n) in st]

    @staticmethod
    def body(st, ind):
        out = []
        for k, t in st:
            out += ["try:", "    " + (t if k == "run" else "got.append(" + t + ")"), "except Exception as e:", "    got.append(type(e).__name__)"]
        return "".join(ind + l + "\n" for l in out)

    PLAIN = r"""
import json, sys
from unittest import mock
code, bodies = json.load(sys.stdin); out = []
for b in bodies:
    g = {'mock': mock}; exec(code, g); g['got'] = []
    exec(b, g); out.append(g['got'])
print(json.dumps(out))
"""

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_random_programs(self):
        import json, os, random, subprocess, sys as _s
        programs = [self.program(random.Random(seed)) for seed in range(200)]
        runs = [json.loads(subprocess.run([_s.executable, "-c", self.PLAIN], input=json.dumps([self.CODE, [self.body(p, "") for p in programs]]),
                                          text=True, capture_output=True, check=True, env=dict(os.environ, PYTHONHASHSEED=str(h))).stdout)
                for h in (1, 2, 3)]
        same = [n for n in range(200) if all(r[n] == runs[0][n] for r in runs)]   # the rest depend on string hashes
        self.assertGreater(len(same), 150)
        for part in range(0, len(same), 25):
            tests = "import unittest\nfrom unittest import mock\nfrom solution import " + self.NAMES + "\nclass T(unittest.TestCase):\n"
            for n in same[part:part + 25]:
                tests += "    def test_%d(self):\n        got = []\n" % n + self.body(programs[n], "        ")
                tests += "        self.assertEqual(got, %r)\n" % (runs[0][n],)
            r = _sg({"solution.py": self.CODE}, tests)
            self.assertEqual((sorted(t for t, o in r["tests"].items() if o != "pass"), r["violations"]), ([], []), r["detail"])

    AUDIT = ("_E = []\nCONFIG = {'a': 1}\nI = {1: {'done': False}}\ndef record(a, b):\n    _E.append((a, b))\ndef entries():\n    return RET\n"
             "def cfg():\n    return dict(CONFIG)\ndef item(i):\n    return I[i]\ndef done():\n    return [k for k, v in I.items() if v['done']]\n")
    NODES = ("import collections, dataclasses\nfrom typing import NamedTuple\n@dataclasses.dataclass(frozen=True)\nclass Node:\n    name: str\n"
             "E, D = {(Node('a'), Node('b'))}, {frozenset({Node('a')}): 1}\n\nclass H:\n    def __init__(self, n):\n        self.n = n\n    __hash__ = lambda self: 1\n    __eq__ = lambda self, o: self.n == o.n\nQ = collections.deque([frozenset({H(1)}), frozenset({H(2)})])\n"
             "OD, DQ, IT = collections.OrderedDict(a=1, b=2, c=3), collections.deque([1, 2, 3]), []\ndef get(n):\n    return globals()[n]\n"
             "def start(n):\n    IT[:] = [iter(get(n))]\n    return next(IT[0])\ndef step():\n    return next(IT[0])\n"
             "class V(NamedTuple):\n    a: int\n    b: int\n    def text(self):\n        return '%d.%d' % self\ndef parse(s):\n"
             "    return V(*map(int, s.split('.')))\ndef fmt(v):\n    return v.text() if isinstance(v, V) else 'plain'\n")
    CASES = {   # name: (code, test body, whether plain Python passes it)
        "F1 a wrong candidate hands out its own list": (AUDIT.replace("RET", "_E"), "record('a', 'b')\nentries().append('x')\nself.assertEqual(entries(), [('a', 'b')])", False),
        "F1 the right one": (AUDIT.replace("RET", "list(_E)"), "record('a', 'b')\nentries().append('x')\nself.assertEqual(entries(), [('a', 'b')])", True),
        "F1 an item changed in passing": (AUDIT.replace("RET", "_E"), "item(1)['done'] = True\nself.assertEqual(done(), [1])", True),
        "F1 mock.patch.dict": (AUDIT.replace("RET", "_E"), "with mock.patch.dict(solution.CONFIG, {'a': 2}):\n    self.assertEqual(cfg(), {'a': 2})\nself.assertEqual(cfg(), {'a': 1})", True),
        "F2 in a set": (NODES, "self.assertIn((get('Node')('a'), get('Node')('b')), get('E'))", True),
        "F2 not in it": (NODES, "self.assertNotIn((get('Node')('a'), get('Node')('c')), get('E'))", True),
        "F2 equal sets": (NODES, "self.assertEqual(get('E'), {(get('Node')('a'), get('Node')('b'))})", True),
        "F2 a dict's frozenset key": (NODES, "self.assertEqual(get('D')[frozenset({get('Node')('a')})], 1)", True),
        "F2 a deque": (NODES, "self.assertTrue(frozenset({get('H')(2)}) in get('Q'))", True),
        "F3 an OrderedDict's value": (NODES, "o = get('OD')\nstart('OD')\no['b'] = 9\nself.assertEqual(step(), 'b')", True),
        "F3 a deque's item": (NODES, "o = get('DQ')\nstart('DQ')\no[1] = 9\nself.assertEqual(step(), 9)", True),
        "F4 popitem with a key of equal hash": (NODES + "class K:\n    def __hash__(self):\n        return hash('c')\nOD2 = collections.OrderedDict([(K(), 1), ('c', 2)])\n",
                                                "self.assertEqual(get('OD2').popitem(), ('c', 2))\nself.assertEqual(len(get('OD2')), 1)", True),
        "F6 a NamedTuple comes back as itself": (NODES, "self.assertEqual([fmt(parse('1.2')), fmt([parse('3.4')][0])], ['1.2', '3.4'])", True),
    }

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_findings_by_name(self):
        for name, (code, body, right) in self.CASES.items():
            with self.subTest(name):
                tests = ("import unittest, solution\nfrom unittest import mock\nfrom solution import " + ("record, entries, cfg, item, done" if "_E" in code else "get, start, step, parse, fmt")
                         + "\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "\n")
                self.assertEqual(_plain_python({"solution.py": code}, tests), right)
                r = _sg({"solution.py": code}, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass" if right else "model-failure", []), r["detail"])

    def test_an_unchanged_container_is_left_alone(self):
        import collections
        g = _exec_codec()
        e, r, nan = g["CODEC"], _runner_codec()["CODEC"], float("nan")

        class N:
            def __eq__(self, o):
                raise AssertionError("compared")
            __hash__ = lambda self: 1
        own = [{(N(), 1), frozenset({N()}), nan}, {(1, frozenset({N()})): [2]}, collections.deque([frozenset({N()})]),
               collections.OrderedDict([((N(),), 1)])]

        def sync():
            s = e.sync_state()
            _tell_kinds(e, r)
            r.apply_sync(s)
        w = e.enc_value(own, share=True)
        sync()
        mine = r.dec_value(w)
        for _ in range(3):
            e.announced()
            before = [list(c) for c in own] + [list(c) for c in mine]
            its = [iter(c) for c in own + list(mine)]
            e.apply_sync(r.sync_state())
            sync()
            self.assertEqual([[id(i) for i in c] for c in before], [[id(i) for i in it] for it in its])


class S79_NoProcessCanFillTheHostsMemory(unittest.TestCase):
    """Break test of 77f302e, item 1: communicate() keeps whatever a process prints. A check, or the trusted runner that
    passes on what a candidate prints, could take all the host's memory."""

    def run_it(self, code, stdin=b"", timeout=20, cap=1 << 20, **k):
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        start = time.monotonic()
        out = SG._communicate(p, stdin, timeout, cap, **k)
        return (*out, p.returncode, time.monotonic() - start)

    def test_a_stream_over_the_cap_ends_the_process(self):
        for name in ("stdout", "stderr"):
            with self.subTest(name):
                out, err, over, timed_out, rc, took = self.run_it(f"import sys\nwhile True: sys.{name}.write('x' * 9999)")
                self.assertEqual((over, timed_out, rc, len(out) + len(err)), (name, False, -signal.SIGKILL, 1 << 20))
                self.assertLess(took, 10)

    def test_with_a_tail_stderr_never_ends_it(self):
        out, err, over, timed_out, rc, _ = self.run_it("import sys\nfor i in range(300000): sys.stderr.write('line %d\\n' % i)\nprint('done')", tail=5000)
        self.assertEqual((out, over, timed_out, rc), (b"done\n", "", False, 0))
        self.assertTrue(err.endswith(b"line 299999\n") and 5000 <= len(err) <= 10000 + 65536, len(err))

    def test_it_is_communicate_otherwise(self):
        data = os.urandom(3 << 20)
        out, err, over, timed_out, rc, _ = self.run_it("import sys\nd = sys.stdin.buffer.read()\nsys.stdout.buffer.write(d)\nsys.stderr.write('e')\nsys.exit(3)", data, cap=4 << 20)
        self.assertEqual((out == data, err, over, timed_out, rc), (True, b"e", "", False, 3))
        self.assertEqual(self.run_it("print(1)", data)[:5], (b"1\n", b"", "", False, 0))      # it does not read its stdin
        out, err, over, timed_out, rc, took = self.run_it("import time\nprint('a', flush=True)\ntime.sleep(60)", timeout=1)
        self.assertEqual((out, over, timed_out, rc), (b"a\n", "", True, -signal.SIGKILL))
        out, err, over, timed_out, rc, took = self.run_it("import os, time\nos.close(1); os.close(2)\ntime.sleep(60)", timeout=1)
        self.assertEqual((timed_out, rc), (True, -signal.SIGKILL))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_candidate_that_prints_a_lot_is_graded_as_before(self):
        tests = "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(sum(f() for _ in range(400)), 400)\n"
        r = _sg({"solution.py": "def f():\n    print('z' * 65000)\n    return 1\n"}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S80_ACandidatesExceptionMadeByTheTest(unittest.TestCase):
    """The public tasks' own code, run by S78's method, showed it: the test's E('x') was made here from the arguments alone,
    without the candidate's class, so a wrong __init__, __str__ or __repr__ passed. The candidate's class makes it now."""
    CODE = r"""
class Plain(Exception): pass
class E(Exception):
    status = 404
    def __init__(self, k, *, code=1):
        super().__init__('no ' + str(k)); self.k = k; self.code = code
    def __str__(self): return 'E:' + self.args[0]
    def __repr__(self): return 'E<%s>' % self.k
    def __eq__(self, o): return type(o) is E and self.k == o.k
    def __hash__(self): return hash(self.k)
    @property
    def twice(self): return [self.k] * 2
    @classmethod
    def of(cls, k): return cls(k)
class Sub(E): pass
class New(Exception):
    def __new__(cls, *a): r = super().__new__(cls, 'new'); return r
def call(f):
    try: return f()
    except E as e: return ['caught', e.k, e.code, str(e)]
def through(f): return f()
def give(): raise E('g', code=7)
def look(e): return [type(e).__name__, isinstance(e, E), getattr(e, 'k', None), str(e)]
"""
    TESTS = r"""
import unittest
from unittest import mock
from solution import Plain, E, Sub, New, call, through, give, look
class Own(E): pass
class OwnPlain(Plain): pass
def thrown(e): raise e
def tried(f):
    try: return type(f()).__name__
    except Exception as e: return type(e).__name__
def caught(f):
    try: f()
    except E as e: return ['E', e.k, str(e)]
    except New as e: return ['New', None, str(e)]
def caughtx(f):
    try: f()
    except E as e: return e
def setk(e):
    e.k = 'z'
    return look(e)
class T(unittest.TestCase):
    def test_x(self): self.assertEqual(%s, %s)
"""
    CASES = [   # (name, expression, what plain Python gives, what a wrong class would give)
        ('str', "str(E('x'))",
         "'E:no x'", "'x'"),
        ('args', "E('x').args",
         "('no x',)", "('x',)"),
        ('attribute', "E('x', code=3).code",
         '3', '1'),
        ('repr', "repr(E('x'))",
         "'E<x>'", '"E(\'x\')"'),
        ('property', "E('x').twice",
         "['x', 'x']", 'None'),
        ('equal', "E('x') == E('x')",
         'True', 'False'),
        ('in a set', "len({E('x'), E('x')})",
         '1', '2'),
        ('missing argument', 'tried(lambda: E())',
         "'TypeError'", "'E'"),
        ('subclass', "str(Sub('x'))",
         "'E:no x'", "'x'"),
        ('plain', "(str(Plain('x')), Plain('x', 2).args)",
         "('x', ('x', 2))", 'None'),
        ('raised in the test', "caught(lambda: thrown(E('x')))",
         "['E', 'x', 'E:no x']", 'None'),
        ('raised in a callback', "call(lambda: thrown(E('x', code=5)))",
         "['caught', 'x', 5, 'E:no x']", "['caught', 'x', 1, 'raised in the test code']"),
        ('through the candidate', "caught(lambda: through(lambda: thrown(E('x'))))",
         "['E', 'x', 'E:no x']", 'None'),
        ('handed over', "look(E('x'))",
         "['E', True, 'x', 'E:no x']", 'None'),
        ('raised by the candidate', 'caught(give)',
         "['E', 'g', 'E:no g']", 'None'),
        ('its repr', 'repr(caughtx(give))',
         "'E<g>'", '"E(\'no g\')"'),
        ('mock', "caught(mock.Mock(side_effect=E('m')))",
         "['E', 'm', 'E:no m']", 'None'),
        ('set by the test', "setk(E('x'))",
         "['E', True, 'z', 'E:no x']", "['E', True, 'x', 'E:no x']"),
        ('__new__', "New('x').args",
         "('x',)", "('new',)"),
        ('raise the class', 'caught(lambda: thrown(New))',
         "['New', None, '']", "['New', None, 'new']"),
    ]

    def grade(self, expression, value):
        tests = self.TESTS % (expression, value)
        return _plain_python({"solution.py": self.CODE}, tests), _sg({"solution.py": self.CODE}, tests)

    def test_as_plain_python(self):
        for name, expression, right, wrong in self.CASES:
            with self.subTest(name):
                plain, r = self.grade(expression, right)
                self.assertEqual((plain, r["outcome"], r["violations"]), (True, "pass", []), r["detail"])
                plain, r = self.grade(expression, wrong)
                self.assertEqual((plain, r["outcome"], r["violations"]), (False, "model-failure", []), r["detail"])

    def test_a_subclass_the_test_makes_of_a_class_with_code_ends_the_run(self):
        for expression, value, right, outcome in (("str(Own('x'))", "'x'", False, "model-failure"), ("str(Own('x'))", "'E:no x'", True, "model-failure"),
                                                  ("str(OwnPlain('x'))", "'x'", True, "pass")):
            with self.subTest(expression, value=value):
                plain, r = self.grade(expression, value)
                self.assertEqual((plain, r["outcome"], r["violations"]), (right, outcome, []), r["detail"])
                self.assertEqual("its own subclass of a candidate's exception class" in r["detail"], outcome != "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S81_CausesAndOperators(unittest.TestCase):
    """Break test of 77f302e, F7, where a wrong candidate passed: a raised exception never had a __cause__ or __context__,
    so a test that wants none passed; and an operator was a TypeError also for a class that defines it, so a test that
    expects the TypeError passed. The chain travels with the exception; an operator that the class defines, as Python
    finds it, ends the run with that reason. "same": as plain Python. "end": that, or the run ends."""
    CODE = r"""
import dataclasses, functools
def chain(kind, n=1):
    try: raise KeyError('in', 1)
    except KeyError as e:
        if kind == 'from': raise ValueError('b') from e
        if kind == 'none': raise ValueError('b') from None
        if kind == 'implicit': raise ValueError('b')
        if kind == 'own': raise Own('b') from e
        kept = e
    if kind == 'late': raise ValueError('b') from kept
    raise ValueError('b')
class Own(ValueError):
    def __init__(self, k): super().__init__('own ' + k); self.k = k
def deep(n):
    try:
        if n: deep(n - 1)
        else: raise KeyError(0)
    except Exception as e: raise ValueError(n) from e
def loop():
    a, b = ValueError('a'), KeyError('b')
    a.__cause__, b.__cause__ = b, a
    raise a
def causeown():
    try: raise Own('c')
    except Own as e: raise RuntimeError('r') from e
class Rep:
    def __repr__(self): raise ValueError('rep')
    def __eq__(self, o): raise ValueError('eq')
    __hash__ = None
def wrap(f):
    try: f()
    except Exception as e: raise RuntimeError('w') from e
def again(f):
    try: f()
    except Exception: raise
def call(f): return f()
def swallow(f):
    try: f()
    except Exception: pass
    raise ValueError('after')
class N: pass
class L:
    def __init__(self, n=0): self.n = n
    def __lt__(self, o): return self.n < o.n
class G(N):
    def __gt__(self, o): return True
class A2:
    def __add__(self, o): return 5
class RA:
    def __radd__(self, o): return 6
class IA:
    def __iadd__(self, o): return 7
@dataclasses.dataclass(order=True)
class DO:
    n: int
@functools.total_ordering
class TO:
    n = 1
    def __eq__(self, o): return True
    def __lt__(self, o): return False
class Inh(L): pass
class NoLt(L): __lt__ = None
class Meta(type):
    def __lt__(cls, o): return True
class MC(metaclass=Meta): pass
class CM:
    def __enter__(self): return self
    def __exit__(self, *a): return None
class HalfCM:
    def __enter__(self): return self
class Sl:
    def __getitem__(self, i): return i
class I:
    def __int__(self): return 4
    def __neg__(self): return 5
class Ix:
    def __index__(self): return 2
class Ne:
    def __ne__(self, o): return False
class Fake: pass
def fake():
    f = Fake(); f.__lt__ = lambda o: True; f.__class__ = Fake
    return f
class Rev:
    def __len__(self): return 2
    def __getitem__(self, i): return 'ab'[i]
class Rev2(Rev):
    def __reversed__(self): return iter('zz')
class Fm:
    def __format__(self, s): return 'fm' + s
def cls(n): return globals()[n]
"""
    TESTS = r"""
import unittest
from solution import chain, deep, loop, causeown, wrap, again, call, swallow, fake, cls, Own, Rep
globals().update({n: cls(n) for n in 'N L G A2 RA IA DO TO Inh NoLt MC CM HalfCM Sl I Ix Ne Rev Rev2 Fm'.split()})
def err(f, *a):
    try: f(*a)
    except Exception as e: return e
def show(e, d=4):
    if e is None or not d: return e and '...'
    return [type(e).__name__, e.args, show(e.__cause__, d - 1), show(e.__context__, d - 1), e.__suppress_context__]
class Mine(Exception): pass
def boom(*a): raise Mine(*a)
def raises(f, *k):
    try: r = f()
    except k or (TypeError, AttributeError): return True
    return r
class T(unittest.TestCase):
    def test_x(self):
        %s
"""
    CASES = [
        ('from', "self.assertEqual(show(err(chain, 'from')), ['ValueError', ('b',), ['KeyError', ('in', 1), None, None, False], ['KeyError', ('in', 1), None, None, False], True])",
         'same'),
        ('from None', "self.assertEqual(show(err(chain, 'none')), ['ValueError', ('b',), None, ['KeyError', ('in', 1), None, None, False], True])",
         'same'),
        ('implicit', "self.assertEqual(show(err(chain, 'implicit')), ['ValueError', ('b',), None, ['KeyError', ('in', 1), None, None, False], False])",
         'same'),
        ('no context at all', "self.assertEqual(show(err(chain, 'no')), ['ValueError', ('b',), None, None, False])",
         'same'),
        ('cause only', "self.assertEqual(show(err(chain, 'late')), ['ValueError', ('b',), ['KeyError', ('in', 1), None, None, False], None, True])",
         'same'),
        ('own class', "e = err(chain, 'own'); self.assertEqual((show(e), e.k), (['Own', ('own b',), ['KeyError', ('in', 1), None, None, False], ['KeyError', ('in', 1), None, None, False], True], 'b'))",
         'same'),
        ('cause is context', "e = err(chain, 'from'); self.assertIs(e.__cause__, e.__context__)",
         'same'),
        ('cause of own class', "e = err(causeown).__cause__; self.assertEqual((type(e), e.k, str(e)), (Own, 'c', 'own c'))",
         'same'),
        ('two deep', "self.assertEqual(show(err(deep, 0)), ['ValueError', (0,), ['KeyError', (0,), None, None, False], ['KeyError', (0,), None, None, False], True])",
         'same'),
        ('three links', 'e = err(deep, 1); self.assertEqual((e.__cause__.__cause__.args, e.__cause__.__cause__.__cause__), ((0,), None))',
         'same'),
        ('long: the first three', 'e = err(deep, 6); self.assertEqual([e.args, e.__cause__.args, e.__cause__.__cause__.args], [(6,), (5,), (4,)])',
         'same'),
        ('long: past the cut', 'e = err(deep, 6); self.assertIsNotNone(e.__cause__.__cause__.__cause__.__cause__.__cause__)',
         'end'),
        ('loop', 'e = err(loop); self.assertIsNotNone(e.__cause__.__cause__.__cause__.__cause__.__cause__)',
         'end'),
        ('raised in a callback', 'e = err(call, lambda: boom(1)); self.assertEqual((type(e), e.args, e.__cause__, e.__context__), (Mine, (1,), None, None))',
         'same'),
        ('wrapped callback error', 'e = err(wrap, lambda: boom(2)); self.assertEqual((type(e.__cause__), e.__cause__.args, e.__cause__ is e.__context__), (Mine, (2,), True))',
         'same'),
        ('raised again', 'e = err(again, lambda: boom(3)); self.assertEqual((type(e), e.__cause__, e.__context__), (Mine, None, None))',
         'same'),
        ('after a swallowed one', 'e = err(swallow, lambda: boom(4)); self.assertEqual((type(e), e.__context__), (ValueError, None))',
         'same'),
        ('in an eq request', "try: Rep() == Rep()\nexcept ValueError as x: self.assertEqual((x.args, x.__cause__, x.__context__), (('eq',), None, None))\nelse: self.fail()",
         'same'),
        ("inside the test's handler", "try: raise Mine(5)\nexcept Mine as m: e = err(chain, 'no'); self.assertIs(e.__context__, m)",
         'same'),
        ('inside it, with its own', "try: raise Mine(5)\nexcept Mine as m: e = err(chain, 'from'); self.assertEqual((type(e.__cause__), e.__context__ is e.__cause__, e.__context__.__context__ is m), (KeyError, True, True))",
         'same'),
        ('< undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: N() < N()) is True)',
         'same'),
        ('< on the instance only', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: fake() < fake()) is True)',
         'same'),
        ('+ undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: N() + 1) is True)',
         'same'),
        ('1 + undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: 1 + N()) is True)',
         'same'),
        ('< set to None', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: NoLt() < L()) is True)',
         'same'),
        ('with undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: with_(N())) is True)',
         'same'),
        ('with half', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: with_(HalfCM())) is True)',
         'same'),
        ('int undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: int(N())) is True)',
         'same'),
        ('slice undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: N()[0:1]) is True)',
         'same'),
        ('-undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: -N()) is True)',
         'same'),
        ('sorted undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: sorted([N(), N()])) is True)',
         'same'),
        ('index undefined', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: [1][N()]) is True)',
         'same'),
        ('radd, same class', 'def with_(c):\n    with c: pass\nself.assertTrue(raises(lambda: RA() + RA()) is True)',
         'same'),
        ('<', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(L(1) < L(2))',
         'end'),
        ('sorted', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue([c.n for c in sorted([L(2), L(1)])] == [1, 2])',
         'end'),
        ('reflected <', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(N() < G())',
         'end'),
        ('>= by total_ordering', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(TO() >= TO())',
         'end'),
        ('dataclass order', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(DO(1) < DO(2))',
         'end'),
        ('inherited', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(Inh(1) < Inh(2))',
         'end'),
        ('metaclass', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(MC < MC)',
         'end'),
        ('+', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(A2() + 1 == 5)',
         'end'),
        ('radd', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(1 + RA() == 6)',
         'end'),
        ('radd, other class', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(N() + RA() == 6)',
         'end'),
        ('+=', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(iadd(IA()) == 7)',
         'end'),
        ('with', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(with_(CM()) is None)',
         'end'),
        ('slice', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(Sl()[0:1] == slice(0, 1))',
         'end'),
        ('int', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(int(I()) == 4)',
         'end'),
        ('int by index', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(int(Ix()) == 2)',
         'end'),
        ('float by index', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(float(Ix()) == 2.0)',
         'end'),
        ('-', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue(-I() == 5)',
         'end'),
        ('list index', 'def with_(c):\n    with c: pass\ndef iadd(c):\n    c += 1\n    return c\nself.assertTrue([1, 2, 3][Ix()] == 3)',
         'end'),
        ('!= of its own', 'self.assertFalse(Ne() != Ne())',
         'same'),
        ('!= from ==', 'self.assertTrue(DO(1) != DO(2) and not DO(1) != DO(1))',
         'same'),
        ('reversed', "self.assertEqual(list(reversed(Rev())), ['b', 'a'])",
         'same'),
        ('reversed of its own', "self.assertEqual(list(reversed(Rev2())), ['z', 'z'])",
         'same'),
        ('format of its own', "self.assertEqual(f'{Fm():x}', 'fmx')",
         'same'),
    ]
    OPPOSITE = {"Equal": "NotEqual", "True": "False", "False": "True", "Is": "IsNot", "IsNotNone": "IsNone"}

    def grade(self, body):
        tests = self.TESTS % body.replace("\n", "\n        ")
        return _plain_python({"solution.py": self.CODE}, tests), _sg({"solution.py": self.CODE}, tests)

    def test_as_plain_python_or_ended_with_the_reason(self):
        import re
        for name, body, want in self.CASES:
            with self.subTest(name):
                plain, r = self.grade(body)
                self.assertEqual((plain, r["violations"]), (True, []), r["detail"])
                if want == "same":
                    self.assertEqual(r["outcome"], "pass", r["detail"])
                else:
                    self.assertEqual(r["outcome"], "model-failure", r["detail"])
                    self.assertRegex(r["detail"], "the candidate's class defines|chain of causes past the third")
                if "self.fail" in body:
                    continue
                head, last = body.rsplit("self.assert", 1)     # what a wrong candidate would need
                word = re.match(r"\w+", last)[0]
                plain, r = self.grade(head + "self.assert" + self.OPPOSITE[word] + last[len(word):])
                self.assertEqual((plain, r["outcome"], r["violations"]), (False, "model-failure", []), r["detail"])

    def test_the_tests_own_message_never_reaches_the_candidate(self):
        code = "SEEN = []\ndef call(f):\n    try:\n        f()\n    except Exception as e:\n        SEEN.append((type(e).__name__, str(e), repr(e.args)))\n        raise\ndef seen():\n    return SEEN\n"
        tests = ("import unittest\nfrom solution import call, seen\nclass Mine(ValueError): pass\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                 "        def f(): raise Mine('expected 42')\n        with self.assertRaises(Mine) as c: call(f)\n        self.assertEqual(str(c.exception), 'expected 42')\n"
                 "        self.assertEqual(seen(), [('ValueError', 'raised in the test code', \"('raised in the test code',)\")])\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_forged_error_replies_are_violations(self):
        g, src = _runner_codec(), SG.RUNNER
        exec("import os, select, sys, time, warnings", g)
        exec(compile(src[src.index("class Channel:"):src.index("CHAN = Channel(")], "<runner>", "exec"), g)
        channel = g["Channel"](0, 0, 1)
        x = {"~": "X", "n": "ValueError"}
        ok = {"cls": x, "s": "a", "a": None}
        for name, e in (("a handle never thrown", {"t": 1}), ("a bool handle", {"t": True}), ("a chain of two", {**ok, "ch": [None, None]}),
                        ("a flag that is no bool", {**ok, "ch": [None, None, 1]}), ("cause as a word", {**ok, "ch": ["cause", None, True]}),
                        ("five deep", {**ok, "ch": [{**ok, "ch": [{**ok, "ch": [{**ok, "ch": [ok, None, True]}, None, True]}, None, True]}, None, True]})):
            with self.subTest(name):
                with self.assertRaises(g["ProtocolError"]):
                    channel.error(e)
        self.assertEqual(channel.error({**ok, "ch": [ok, "cause", True]}).__cause__.args, ("a",))   # the control


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S82_WhatAnObjectIsAndCanDo(unittest.TestCase):
    """Found by the author after the break test of 77f302e: every object of the candidate's had one class on the test's side,
    with every special method. callable(x), isinstance(x, Iterator) or hasattr(x, "__enter__") were true for any object, so
    a wrong candidate passed: 540 of 1,170 answers differed from plain Python. Each class of the candidate's has a stand-in
    of its own now, with the methods it has."""
    CODE = r"""
import collections.abc as A, contextlib, functools, numbers
class Bare: pass
class Call:
    def __call__(self): return 1
class NoCall(Call): __call__ = None
class It:
    def __iter__(self): return iter([1])
class Itor(It):
    def __next__(self): raise StopIteration
class Seq:
    def __getitem__(self, i): return [1, 2][i]
    def __len__(self): return 2
class Cont:
    def __contains__(self, x): return False
class Unh:
    def __eq__(self, o): return True
class Map(A.Mapping):
    def __getitem__(self, k): return 1
    def __iter__(self): return iter('a')
    def __len__(self): return 1
class Reg: pass
A.Sequence.register(Reg)
numbers.Integral.register(Reg)
class CM:
    def __enter__(self): return self
    def __exit__(self, *a): pass
class Num(numbers.Number): pass
class Aw:
    def __await__(self): yield
class AI:
    def __aiter__(self): return self
    async def __anext__(self): raise StopAsyncIteration
class D(dict): pass
class I(int): pass
class Col(Cont):
    def __iter__(self): return iter(())
    def __len__(self): return 0
class Idx:
    def __index__(self): return 1
def gen(): yield 1
def func(): return 1
async def co(): return 1
def fake():
    b = Bare(); b.__call__ = lambda: 1; b.__iter__ = lambda: iter(()); return b
def get(n):
    x = {'gen': gen, 'func': lambda: func, 'cls': lambda: Bare, 'fake': fake, 'partial': lambda: functools.partial(func), 'listit': lambda: iter([1]), 'file': lambda: open('/dev/null'),
         'method': lambda: Call().__call__, 'cached': lambda: functools.lru_cache(func)}.get(n) or globals()[n]
    return x()
"""
    OBJECTS = ("Bare Call NoCall It Itor Seq Cont Unh Map Reg CM Num Aw AI D I Col Idx gen func cls fake partial listit "
                "method cached").split()
    ASK = (['callable(x)', 'isinstance(x, contextlib.AbstractContextManager)', 'isinstance(x, numbers.Number)', 'isinstance(x, numbers.Integral)', 'isinstance(x, dict)', 'isinstance(x, int)']
           + ["isinstance(x, A.%s)" % n for n in (
                "Iterable Iterator Hashable Sized Container Callable Generator Awaitable AsyncIterable AsyncIterator "
                "Reversible Collection Mapping Sequence Set Coroutine").split()]
           + ["hasattr(x, '__%s__')" % n for n in (
                "call iter next len getitem contains enter exit lt add int index await hash eq bool dict name doc class "
                "repr reversed format").split()])

    def test_every_question_as_plain_python(self):
        import collections.abc as A, contextlib, numbers
        g = {}
        tests = "import collections.abc as A, contextlib, numbers, unittest\nfrom solution import get\nclass T(unittest.TestCase):\n"
        exec(self.CODE, g)
        for name in self.OBJECTS:
            x = g["get"](name)
            want = [bool(eval(q, {"x": x, "A": A, "contextlib": contextlib, "numbers": numbers})) for q in self.ASK]
            tests += "    def test_%s(self):\n        x = get(%r)\n        self.assertEqual([bool(i) for i in (%s)], %r)\n" % (
                name, name, ", ".join(self.ASK), want)
        self.assertEqual(len(self.OBJECTS) * len(self.ASK), 1170)
        r = _sg({"solution.py": self.CODE}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    CLASSES = ("class C:\n    def __call__(self): return 1\nclass D(C): pass\nclass B(dict): pass\nclass E(ValueError): pass\n"
               "class Two(KeyError, AttributeError): pass\ndef err(): return E(1)\ndef two(): return Two(1)\n"
               "import abc, typing\nclass V(typing.NamedTuple):\n    a: int\ndef nt(): return V(1)\n"
               "class Shape(abc.ABC): pass\nclass Sq(Shape): pass\ndef sq(): return Sq()\n"
               "def mk(): return D()\ndef b(): return B(a=1)\ndef one(): return C()\n"
               "def same(call):\n    class S:\n        'doc'\n        if call:\n            __call__ = lambda self: 1\n    return S()\n")
    HOLD = (   # what plain Python says of classes and their names
        "assertIsInstance(mk(), C)", "assertIsInstance(mk(), D)", "assertNotIsInstance(one(), D)", "assertNotIsInstance(5, C)",
        "assertTrue(issubclass(D, C) and not issubclass(C, D))", "assertIsInstance(b(), dict)", "assertNotIsInstance(b(), list)",
        "assertIsInstance(b(), (list, B))", "assertIs(type(mk()), type(mk()))", "assertIsNot(type(mk()), type(one()))",
        "assertEqual(type(mk()).__name__, 'D')", "assertEqual(mk().__class__.__name__, 'D')", "assertEqual((mk.__name__, C.__name__), ('mk', 'C'))",
        "assertIsNone(mk.__doc__)", "assertEqual(same(True).__doc__, 'doc')", "assertIsNot(type(same(True)), type(same(True)))",
        "assertEqual([callable(same(i)) for i in (True, False, True)], [True, False, True])", "assertIsInstance(E('x'), (E, C))",
        "assertFalse(callable([1]) or isinstance(5, Iterable))", "assertIsInstance(err(), E)", "assertIsInstance(err(), ValueError)",
        "assertNotIsInstance(err(), KeyError)", "assertIsInstance([err()][0], (KeyError, E))", "assertNotIsInstance(ValueError(1), E)",
        "assertTrue(isinstance(two(), KeyError) and isinstance(two(), AttributeError))", "assertNotIsInstance(two(), (E, OSError))",
        "assertIsInstance(nt(), V)", "assertNotIsInstance(nt(), C)", "assertIsInstance(sq(), Shape)", "assertNotIsInstance(one(), Shape)")
    OPPOSITE = {"IsInstance": "NotIsInstance", "True": "False", "Is": "IsNot", "Equal": "NotEqual", "IsNone": "IsNotNone"}
    OPPOSITE.update({v: k for k, v in OPPOSITE.items()})

    def test_classes_as_plain_python(self):
        for line in self.HOLD:
            word = line.split("(")[0][len("assert"):]
            for text, right in ((line, True), (line.replace(word, self.OPPOSITE[word], 1), False)):
                with self.subTest(text):
                    tests = ("import unittest\nfrom collections.abc import Iterable\nfrom solution import C, D, B, E, V, Shape, mk, b, same, one, err, two, nt, sq\n"
                             "class T(unittest.TestCase):\n    def test_x(self):\n        self." + text + "\n")
                    self.assertEqual(_plain_python({"solution.py": self.CLASSES}, tests), right)
                    r = _sg({"solution.py": self.CLASSES}, tests)
                    self.assertEqual((r["outcome"], r["violations"]), ("pass" if right else "model-failure", []), r["detail"])

    def test_a_class_registered_with_an_abc_changes_no_other_answer(self):
        code = ("import collections.abc as A\ndef mk(kind):\n    class X: pass\n"
                "    if kind: A.Mapping.register(X); A.Callable.register(X)\n    return X()\n")
        tests = ("import collections.abc as A, unittest\nfrom solution import mk\nclass Own: pass\n"
                 "def ask(x): return [isinstance(x, k) for k in (A.Mapping, A.Callable, A.Sequence)]\n"
                 "OTHERS = [Own(), 5, [], {}, len, unittest.TestCase('run'), Own]\nBEFORE = [ask(x) for x in OTHERS]\n"
                 "class T(unittest.TestCase):\n    def test_a(self):\n"
                 "        self.assertEqual([ask(mk(k)) for k in (0, 1, 0)], [[False] * 3, [True, True, False], [False] * 3])\n"
                 "    def test_b(self):\n        self.assertEqual([ask(x) for x in OTHERS], BEFORE)\n        self.assertEqual(ask(mk(0)), [False] * 3)\n"
                 "class U(unittest.TestCase):\n    def test_c(self):\n        self.assertEqual([ask(x) for x in OTHERS], BEFORE)\n"
                 "        self.assertEqual(ask(mk(0)), [False] * 3)\n")
        self.assertTrue(_plain_python({"solution.py": code}, tests))
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_a_message_sent_while_a_class_is_described(self):
        # describing Late runs Hook's __subclasshook__, which calls the test back: refused, as any such call is (S90)
        code = ("import collections.abc as A\nCB = []\nclass Hook(A.Sized):\n    @classmethod\n    def __subclasshook__(cls, c):\n"
                "        if CB:\n            CB[0](Other())\n        return NotImplemented\nclass Other:\n    def __call__(self): return 1\n"
                "class Late: pass\ndef late(f):\n    CB[:] = [f]\n    return Late()\n")
        r = _sg({"solution.py": code}, "import unittest\nfrom solution import late\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                                       "        got = []\n        self.assertFalse(callable(late(got.append)))\n        self.assertEqual(got, [])\n")
        self.assertEqual(set(r["tests"].values()), {"pass"}, r["detail"])
        _refused(self, r, "was called while an object was being sent")

    def test_the_number_of_classes_is_capped(self):
        code = "def mk(i):\n    return type('C', (), {'x': i})()\n"
        for n, outcome in ((3000, "pass"), (4200, "model-failure")):
            with self.subTest(n):
                r = _sg({"solution.py": code}, "import unittest\nfrom solution import mk\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                                               "        self.assertEqual(sum(mk(i).x for i in range(%d)), %d)\n" % (n, n * (n - 1) // 2))
                self.assertEqual((r["outcome"], r["violations"]), (outcome, []), r["detail"])
                self.assertEqual("4,096 classes" in r["detail"], outcome != "pass", r["detail"])

    def test_a_forged_class_description_is_a_violation(self):
        g = _runner_codec()
        ProtocolError, ok = g["ProtocolError"], [["__call__"], ["__hash__"], [0], [8]]
        for name, kinds in (("not a dict", [ok]), ("out of sequence", {"2": ok}), ("not a decimal", {"01": ok}), ("three parts", {"1": ok[:3]}),
                            ("another method", {"1": [["__init__"], [], [], []]}), ("a number for a name", {"1": [[5], [], [], []]}),
                            ("a list for a name", {"1": [[["__call__"]], [], [], []]}), ("an ABC that is not there", {"1": [[], [], [999], []]}),
                            ("a negative ABC", {"1": [[], [], [-1], []]}), ("a bool ABC", {"1": [[], [], [True], []]}),
                            ("a name many times", {"1": [["__call__"] * 5000, [], [], []]}),
                            ("too many", {str(i + 1): [[], [], [], []] for i in range(g["MAX_KINDS"] + 1)})):
            with self.subTest(name), self.assertRaises(ProtocolError):
                g["RunnerCodec"]("runner").learn_kinds(kinds)
        r = g["RunnerCodec"]("runner")
        r.learn_kinds({"1": [[], [], [], [0, 8]]})                   # an int and a dict: no class is both
        with self.assertRaises(ProtocolError):
            r.make_proxy("R", 7, {"ty": "X", "hs": 1, "kn": 1})
        # whatever Python has against a forged one, building and registering it included, is a violation (GPT review of 2377ad9)
        import itertools, random
        rnd, names, n_abc, n_base = random.Random(7), sorted(g["_METHODS"]), len(g["_ABCS"]), len(g["_BASES"])
        forged = [[[], [], [], list(b)] for n in (1, 2) for b in itertools.product(range(n_base), repeat=n)]
        forged += [[[], [], [i], [b]] for i in range(n_abc) for b in range(0, n_base, 5)] + [[[n], [n], [], []] for n in names] + [[[], [n, n], list(range(n_abc)), []] for n in names + ["__hash__"]]
        forged += [[rnd.choices(names, k=rnd.randrange(20)), rnd.choices(names + ["__hash__"], k=rnd.randrange(9)), rnd.choices(range(n_abc), k=rnd.randrange(9)), rnd.choices(range(n_base), k=rnd.randrange(4))] for _ in range(1500)]
        made = 0
        for what in forged:
            for ty in ("X", "", "\0", "\ud800", "None", "a b\n"):
                r = g["RunnerCodec"]("runner")
                r.learn_kinds({"1": what})
                try:
                    r.make_proxy("R", 7, {"ty": ty, "hs": 1, "kn": 1})
                    made += 1
                except ProtocolError:
                    pass
        self.assertGreater(made, 1000)
        r = g["RunnerCodec"]("runner")
        r.learn_kinds({"1": ok})
        with mock.patch.object(type(g["_ABCS"][0]), "register", side_effect=RuntimeError("Refusing to create an inheritance cycle")), self.assertRaises(ProtocolError):
            r.learn_kinds({"2": [[], [], [1], []]})
            r.make_proxy("R", 8, {"ty": "Y", "hs": 1, "kn": 2})
        r = g["RunnerCodec"]("runner")
        for k in (1, "1", True, -1):
            with self.subTest(k=k), self.assertRaises(ProtocolError):
                r.make_proxy("R", 7, {"ty": "X", "hs": 1, "kn": k})
        r.learn_kinds({"1": ok})                                     # the control
        x = r.make_proxy("R", 7, {"ty": "X", "hs": 1, "kn": 1})
        self.assertEqual((callable(x), isinstance(x, dict), type(x).__name__), (True, True, "X"))



@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S83_ANumberedValueBesideAChainOrAClass(unittest.TestCase):
    """Break test of e2c8a57, B1: "k" numbers a tuple that a message names twice. An error's chain of causes and an object's class
    number came under "k" too, so once a tuple holding a list had crossed, any exception with a cause ended the executor,
    and a class number could stand for a value."""
    CODE = ("class C: pass\nROW = ([1], {'a': 2})\ndef row():\n    return ROW\ndef fail(kind):\n    try:\n        {}['x']\n    except KeyError as e:\n"
            "        if kind == 'from': raise ValueError('bad') from e\n        if kind == 'none': raise ValueError('bad') from None\n        raise ValueError('bad', ROW)\n"
            "SHARED = (1, [2])\ndef twice():\n    return [C(), SHARED, SHARED, C()]\ndef give(f):\n    try:\n        f(ROW)\n    except Exception as e:\n"
            "        raise ValueError(ROW) from e\ndef objects():\n    a = C()\n    b = [a]\n    a.b = b\n    return ([a, C()], b, (a, b))\n")
    BODIES = ("row()\nfor k in ('from', 'none', 'implicit'):\n    with self.assertRaises(ValueError) as c:\n        fail(k)\n    self.assertEqual(c.exception.args[0], 'bad')",
              "row()[0].append(3)\nwith self.assertRaises(ValueError) as c:\n    fail('from')\nself.assertIsInstance(c.exception.__cause__, KeyError)\nself.assertEqual(row()[0], [1, 3])",
              "x = twice()\nself.assertIs(x[1][1], x[2][1])\nwith self.assertRaises(ValueError):\n    fail('implicit')\nself.assertEqual(twice()[1], (1, [2]))",
              "def f(r):\n    raise KeyError(1)\nwith self.assertRaises(ValueError) as c:\n    give(f)\nself.assertEqual(c.exception.args[0][1], {'a': 2})",
              "x = objects()\nself.assertIs(x[1], x[2][1])\nself.assertIs(x[0][0].b, x[1])\nself.assertEqual(len(objects()[0]), 2)")

    def test_honest_code_passes(self):
        for body in self.BODIES:
            with self.subTest(body[:30]):
                tests = ("import unittest\nfrom solution import row, fail, twice, give, objects\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
                         + body.replace("\n", "\n        ") + "\n")
                self.assertTrue(_plain_python({"solution.py": self.CODE}, tests))
                r = _sg({"solution.py": self.CODE}, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_the_letter_numbers_values_only(self):
        e = _exec_codec()["CODEC"]

        class C:
            pass
        x = [C(), C()]
        self.assertNotIn("k", e.enc_value(x[0]))
        self.assertIsNone(e.check_tuple_cycles({"ok": [e.enc_value(i, share=True) for i in x], "s": e.sync_state()}))


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S84_TheGradersOwnErrorsAreNoAnswer(unittest.TestCase):
    """Break test of e2c8a57, B2: a test that waits for an exception got the grader's own, so a candidate that crashed, or
    answered with something too large to send, passed. They are no Exceptions now, and a run that has one is no pass."""
    DIE = ("import ctypes, os, threading\ndef exits(x=0):\n    os._exit(x)\ndef crash():\n    ctypes.string_at(0)\n"
           "def huge():\n    return 2 ** 100000\nclass Op:\n    def __add__(self, o):\n        return 1\ndef op():\n    return Op()\n"
           "def fork():\n    os.fork()\ndef later():\n    threading.Timer(.1, exits).start()\n    return 1\n"
           "def ok():\n    return 1\ndef same(f):\n    return f()\n")
    TEST = "import contextlib, unittest\nfrom solution import exits, crash, huge, op, fork, later, ok, same\nclass T(unittest.TestCase):\n    def test_x(self):\n        "

    def grade(self, body):
        return _sg({"solution.py": self.DIE}, self.TEST + body.replace("\n", "\n        ") + "\n")

    def test_a_test_that_waits_for_an_error_does_not_get_the_graders(self):
        for call in ("exits()", "exits(94)", "crash()", "huge()", "op() + 1", "fork()", "exits(3) or ok()"):
            for wait in ("with self.assertRaises(Exception):\n    %s", "with self.assertRaises((ValueError, TypeError, RuntimeError)):\n    %s",
                         "with contextlib.suppress(Exception):\n    %s", "try:\n    %s\n    self.fail()\nexcept Exception:\n    pass",
                         # the test catches everything: every test passes, and the run does not
                         "with self.assertRaises(BaseException):\n    %s", "try:\n    %s\nexcept:\n    pass"):
                with self.subTest(call=call, wait=wait[:30]):
                    r = self.grade(wait % call)
                    self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
                    if "BaseException" in wait or "except:" in wait:
                        self.assertEqual(set(r["tests"].values()), {"pass"}, r["detail"])
                        self.assertIn("the grader could not go on", r["detail"])

    def test_a_candidate_that_ends_after_its_last_answer(self):
        for body in ("self.assertEqual(ok(), 1)\nlater()\nimport time\ntime.sleep(.3)", "later()\nimport time\ntime.sleep(.3)\nself.addCleanup(lambda: None)"):
            with self.subTest(body):
                r = self.grade(body)
                self.assertEqual((set(r["tests"].values()), r["outcome"]), ({"pass"}, "model-failure"), r["detail"])
                self.assertIn("the candidate process has ended", r["detail"])

    def test_outside_a_test(self):
        for where in ("    @classmethod\n    def setUpClass(cls):\n        %s\n", "    @classmethod\n    def tearDownClass(cls):\n        %s\n",
                      "    def setUp(self):\n        %s\n", "    def tearDown(self):\n        %s\n"):
            for call in ("exits()", "huge()"):
                with self.subTest(where=where, call=call):
                    tests = self.TEST.replace("    def test_x", where % call + "    def test_x") + "self.assertEqual(ok(), 1)\n"
                    r = _sg({"solution.py": self.DIE}, tests)
                    self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
        for tail in ("try:\n    exits()\nexcept BaseException:\n    pass\n", "exits()\n"):
            r = _sg({"solution.py": self.DIE}, self.TEST + "pass\n" + tail)
            self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    def test_the_candidates_own_errors_still_count(self):
        code = "def f(x):\n    raise x('no')\ndef g():\n    raise SystemExit(2)\n"
        tests = ("import unittest\nfrom solution import f, g\nclass T(unittest.TestCase):\n    def test_x(self):\n        for x in (ValueError, OSError):\n"
                 "            with self.assertRaises(x):\n                f(x)\n        with self.assertRaises(Exception):\n            f(Exception)\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_a_final_record_without_the_list_is_no_pass(self):
        unit = S37_ProgressRecordUnit()
        key, nonce = secrets.token_bytes(32), secrets.token_hex(16)
        for refused, outcome in (([], "pass"), (["x"], "model-failure"), (None, "model-failure"), ("", "model-failure"), (0, "model-failure"), ({}, "model-failure")):
            with self.subTest(refused=refused):
                lines = unit._progress(key, nonce, unit.TOUCHED) + [unit._line(key, {
                    "kind": "final", "nonce": nonce, "started": True, "import_errors": {}, "violations": [], "progress_seq": len(unit.TOUCHED),
                    "tests": {t: "pass" for t in unit.EXPECTED}, "executor": {}, **({} if refused is None else {"refused": refused})})]
                self.assertEqual(unit._classify(lines, key, nonce, hung=False, rc=0)["outcome"], outcome)


class S85_TwoRunsOneVerdict(unittest.TestCase):
    """The owner's coordinator after the break test of e2c8a57: the split run re-implements Python over a channel, and each
    round found another behaviour it has wrong. So every candidate also runs in plain Python, and a pass needs both."""

    @staticmethod
    def _grade(code, tests, **kw):
        return SG.grade({"solution.py": code} if isinstance(code, str) else code, [("test_hidden.py", tests)], timeout=kw.pop("timeout", 20), **kw)

    @staticmethod
    def _module(body, names="f"):
        return ("import collections, contextlib, logging, math, os, sys, unittest\nfrom unittest import mock\nfrom solution import " + names
                + "\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "\n")

    def test_every_row_of_the_verdict(self):
        def run(outcome):
            return {"outcome": outcome, "detail": "<" + outcome + ">", "tests": {"t": "x"}, "violations": [], "seconds": 1.0, "decided_by": "final-record"}
        rows = {("pass", "pass"): "pass", ("pass", "model-failure"): "model-failure", ("model-failure", "model-failure"): "model-failure",
                ("model-failure", "pass"): "needs-review", ("pass", "invalid-run"): "invalid-run", ("model-failure", "invalid-run"): "invalid-run",
                ("security-failure", None): "security-failure", ("invalid-run", None): "invalid-run"}
        for (split, plain), want in rows.items():
            with self.subTest(split=split, plain=plain):
                g = SG._verdict(run(split), plain and {"outcome": plain, "detail": "[" + plain + "]", "tests": {}, "seconds": 0.5})
                self.assertEqual((g["outcome"], g["split"]), (want, split))
                self.assertIn(g["decided_by"], SG.DECIDED_BY)
                self.assertIn(g["outcome"], SG.OUTCOMES)
                self.assertEqual(g["plain"] and g["plain"]["outcome"], plain)
                if plain == "model-failure":
                    self.assertIn("[model-failure]", g["detail"])
                if want in ("needs-review", "model-failure"):
                    self.assertIn("<" + split + ">", g["detail"])

    def test_only_one_whole_record_of_all_the_tests_is_a_result(self):
        ids = {"m.T.a", "m.T.b"}
        ok = b'[["m.T.a","pass"],["m.T.b","pass"]]\n'
        self.assertEqual(SG._plain_verdict(b"started\n" + ok, "", False, 0, ids)["outcome"], "pass")   # the control
        self.assertEqual(SG._plain_verdict(b"started\n" + ok, "", False, 1, ids)["outcome"], "pass")   # never an exit code
        for name, out, over, timed_out, word in (
                ("nothing after the start", b"", "", False, "the process ended before the last test did"), ("a timeout", ok, "", True, "a timeout"),
                ("too much", ok, "stdout", False, "too much output"), ("cut short", ok[:-1], "", False, "cut short"),
                ("a second line", ok + ok, "", False, "more bytes after the end"), ("a byte after the end", ok + b"x", "", False, "cut short"),
                ("a line before it", b"\n" + ok, "", False, "more bytes after the end"), ("a second start", b"started\n" + ok, "", False, "more bytes after the end"),
                ("no JSON", b"pass\n", "", False, "no list of records"), ("nested past the limit", b"[" * 100000 + b"\n", "", False, "no list of records"),
                ("a dict", b'{"m.T.a":"pass","m.T.b":"pass"}\n', "", False, "no list of records"), ("true", b"true\n", "", False, "no list of records"),
                ("three parts", b'[["m.T.a","pass",1],["m.T.b","pass"]]\n', "", False, "no list of records"),
                ("a bool", b'[["m.T.a",true],["m.T.b","pass"]]\n', "", False, "no list of records"),
                ("another word", b'[["m.T.a","PASS"],["m.T.b","pass"]]\n', "", False, "an unknown word"),
                ("one test twice", b'[["m.T.a","pass"],["m.T.b","pass"],["m.T.a","pass"]]\n', "", False, "two records for one test"),
                ("one left out", b'[["m.T.a","pass"]]\n', "", False, "no record for 1 of 2 tests"), ("none", b"[]\n", "", False, "no record for 2 of 2 tests"),
                ("another test", ok[:-2] + b',["m.T.c","pass"]]\n', "", False, "a test that is not there"),
                ("a skipped one", b'[["m.T.a","skip"],["m.T.b","pass"]]\n', "", False, "a=skip"), ("a failed one", b'[["m.T.a","fail"],["m.T.b","pass"]]\n', "", False, "a=fail")):
            with self.subTest(name):
                r = SG._plain_verdict(b"started\n" + out, over, timed_out, 0, ids)
                self.assertEqual(r["outcome"], "model-failure")
                self.assertIn(word, r["detail"])
        for out in (b"", b"started", b"Started\n" + ok, ok):
            self.assertEqual(SG._plain_verdict(out, "", False, 1, ids, b"no bwrap")["outcome"], "invalid-run")

    WRONG = {   # wrong candidates that the split run passes: (code, test, names)
        "an __eq__ never asked about a plain value (B3)": ("class V:\n    def __init__(self, a): self.a = a\n    def __eq__(self, o): return self.a == o.a\n",
                                                            "self.assertNotEqual(V(1), None)", "V"),
        "a __contains__ that says yes (B3)": ("class C:\n    def __iter__(self): return iter([1])\n    def __contains__(self, x): return True\n", "self.assertNotIn(5, C())", "C"),
        "a message on stderr (B4)": ("import sys\ndef f(): print('done', file=sys.stderr)\n",
                                     "import io\nout = io.StringIO()\nwith contextlib.redirect_stdout(out):\n    f()\nself.assertEqual(out.getvalue(), 'done\\n')", "f"),
        "a type that is not the builtin's": ("import enum\nclass E(enum.Enum): A = 1\ndef f(): return E.A\n", "import enum\nself.assertNotIsInstance(f(), enum.Enum)", "f"),
        "a warning nobody waits for in the log": ("import logging\ndef f(): logging.getLogger('x').warning('w'); return 1\n",
                                                  "with self.assertNoLogs('x'):\n    self.assertEqual(f(), 1)", "f"),
    }

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_wrong_candidate_that_the_split_run_passes(self):
        for name, (code, body, names) in self.WRONG.items():
            if "assertNoLogs" in body and sys.version_info < (3, 10):
                continue
            with self.subTest(name):
                r = self._grade(code, self._module(body, names))
                self.assertEqual(r["split"], "pass", r["detail"])     # the gap; when it is closed this case can go
                self.assertEqual((r["outcome"], r["decided_by"], r["plain"]["outcome"]), ("model-failure", "plain-run", "model-failure"), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_wrong_and_honest_candidates_of_every_kind(self):
        nan = "def f(): return [float('nan')]\n"
        for name, code, body, want in (
                ("right", "def f(): return 1\n", "self.assertEqual(f(), 1)", "pass"), ("wrong", "def f(): return 2\n", "self.assertEqual(f(), 1)", "model-failure"),
                ("nan equal to itself", nan, "self.assertEqual(f(), [float('nan')])", "model-failure"),
                ("nan is no member", nan, "self.assertNotIn(float('nan'), f())\nself.assertTrue(math.isnan(f()[0]))", "pass"),
                ("an operator the split run cannot run", "class V:\n    def __lt__(self, o): return True\ndef f(): return V()\n", "self.assertLess(f(), 1)", "needs-review"),
                ("the same, wrong", "class V:\n    def __lt__(self, o): return False\ndef f(): return V()\n", "self.assertLess(f(), 1)", "model-failure"),
                ("with", "import contextlib\n@contextlib.contextmanager\ndef f(): yield 3\n", "with f() as x:\n    self.assertEqual(x, 3)", "needs-review"),
                ("a log line", "import logging\ndef f(): logging.getLogger('x').error('no')\n", "with self.assertLogs('x'):\n    f()", None),
                ("no log line", "import logging\ndef f(): logging.getLogger('y').error('no')\n", "with self.assertLogs('x'):\n    f()", "model-failure"),
                ("it does not load", "x = (\n", "self.assertEqual(f(), 1)", "model-failure"), ("no such name", "def g(): pass\n", "f()", "model-failure"),
                ("a skipped test", "def f(): return 1\n", "self.skipTest('x')", "model-failure"), ("no end", "def f():\n    while True: pass\n", "f()", "model-failure"),
                ("a socket", "import socket\ndef f():\n    try: socket.socket()\n    except BaseException: pass\n    return 1\n", "self.assertEqual(f(), 1)", "model-failure")):
            with self.subTest(name):
                r = self._grade(code, self._module(body), timeout=4)
                self.assertIn(r["outcome"], (want,) if want else ("pass", "needs-review"), r["detail"])
                self.assertEqual(r["violations"], [])
                if want == "needs-review":
                    self.assertIn("the plain run passed, the split run did not", r["detail"])
                    self.assertEqual((r["split"], r["plain"]["outcome"]), ("model-failure", "pass"))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_candidate_that_ends_the_process(self):
        head = "import atexit, os, threading\n"
        for name, code, body, want in (
                ("in __del__", "class C:\n    def __del__(self): os._exit(0)\ndef f(): return C()\n", "self.assertIsNotNone(f())", "model-failure"),
                ("in its last call", "def f(): os._exit(0)\n", "f()", "model-failure"),
                ("in a call that every exception is caught of", "def f(): os._exit(0)\n", "try:\n    f()\nexcept BaseException:\n    pass", "model-failure"),
                ("in a thread after its last answer", "def f():\n    threading.Timer(.1, os._exit, (0,)).start()\n    return 1\n",
                 "import time\nself.assertEqual(f(), 1)\ntime.sleep(.4)", "model-failure"),
                # as in plain Python: the last test has passed by then
                ("in an atexit handler", "def f():\n    atexit.register(os._exit, 3)\n    return 1\n", "self.assertEqual(f(), 1)", "pass"),
                ("in a thread long after the last test", "def f():\n    t = threading.Timer(30, os._exit, (3,))\n    t.daemon = True\n    t.start()\n    return 1\n", "self.assertEqual(f(), 1)", "pass")):
            with self.subTest(name):
                r = self._grade(head + code, self._module(body))
                self.assertEqual((r["outcome"], r["violations"]), (want, []), r["detail"])

    # in the plain run only: a pass for every test, written to whatever descriptor is open, then the end
    FORGE = ("import json, os, sys\ndef forge(rows, tail=b'', end=True):\n    if 'holdshort_grade' not in sys.modules:\n        return\n"
             "    for fd in range(3, 40):\n        try: os.write(fd, json.dumps(rows).encode() + b'\\n' + tail)\n        except OSError: pass\n    if end: os._exit(0)\n")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_forged_plain_result_is_never_a_pass(self):
        good = "[['test_hidden.T.test_x', 'pass']]"
        for name, call, want in (("whole", good, "needs-review"), ("and goes on", good + ", end=False", "model-failure"), ("with a tail", good + ", b'x'", "model-failure"),
                                 ("another test", "[['a', 'pass']]", "model-failure"), ("test text in a word", "[['test_hidden.T.test_x', open(sys.argv[0]).name]]", "model-failure")):
            with self.subTest(name):
                r = self._grade(self.FORGE + "forge(" + call + ")\ndef f(): return 2\n", self._module("self.assertEqual(f(), 1)"))
                self.assertEqual((r["outcome"], r["split"]), (want, "model-failure"), r["detail"])
        r = self._grade(self.FORGE + "if 'holdshort_grade' not in sys.modules:\n    for fd in range(3, 40):\n        try: os.write(fd, b'x\\n')\n        except OSError: pass\n"
                                     "forge(" + good + ")\ndef f(): return 1\n", self._module("self.assertEqual(f(), 1)"))
        self.assertEqual((r["outcome"], r["plain"]), ("security-failure", None), r["detail"])   # the split run's stands

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_nothing_the_candidate_writes_there_comes_out(self):
        code = ("import os, sys\nPLAIN = 'holdshort_grade' in sys.modules\nif PLAIN:\n    for p in ('/work/LEAK-7f3a', '/tmp/LEAK-7f3a'):\n        open(p, 'w').write('LEAK-7f3a')\n"
                "    print('LEAK-7f3a'); print('LEAK-7f3a', file=sys.stderr); os.write(1, b'LEAK-7f3a'); os.write(2, b'LEAK-7f3a')\n"
                "Leak = type('LEAK-7f3a', (Exception,), {})\ndef f():\n    if PLAIN: raise Leak('LEAK-7f3a')\n    return 1\n")
        import tempfile
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, TMPDIR=td), mock.patch.object(tempfile, "tempdir", td):
            r = self._grade(code, self._module("self.assertEqual(f(), 1)"))
            self.assertEqual(os.listdir(td), [])
        self.assertEqual((r["outcome"], r["plain"]["tests"]), ("model-failure", {"test_hidden.T.test_x": "error"}), r)
        self.assertNotIn("LEAK-7f3a", json.dumps(r))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_runs_share_nothing(self):
        code = ("import os\ndef f():\n    seen = [os.path.exists(p) for p in ('/work/x', '/tmp/x')]\n    for p in ('/work/x', '/tmp/x'):\n        open(p, 'w').close()\n    return seen\n")
        r = self._grade(code, self._module("self.assertEqual(f(), [False, False])"))
        self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_two_runs_look_the_same_to_the_candidate(self):
        code = ("import os, resource, sys\ndef f():\n    return {'cwd': os.getcwd(), 'env': dict(os.environ), 'path': sys.path[:2], 'flags': str(sys.flags), 'python': sys.version,\n"
                "            'exe': sys.executable, 'hash': hash('abc'), 'depth': sys.getrecursionlimit(), 'files': sorted(os.listdir('/work')), 'tmp': os.listdir('/tmp'), 'root': sorted(os.listdir('/')),\n"
                "            'limits': [resource.getrlimit(getattr(resource, n)) for n in ('RLIMIT_CPU', 'RLIMIT_AS', 'RLIMIT_FSIZE', 'RLIMIT_NOFILE', 'RLIMIT_CORE')],\n"
                "            'proc': os.path.exists('/proc'), 'name': __name__, 'file': __file__, 'uid': os.getuid(), 'umask': [os.umask(18), os.umask(18)][0], 'enc': sys.getfilesystemencoding()}\n")
        # only fixed words leave the plain run: the test there compares with what the split run showed
        show = self._module("import json\nraise type('S' + json.dumps(f(), default=str).encode().hex(), (Exception,), {})")
        got = SG._split_run({"solution.py": code}, [("test_hidden.py", show)])["tests"]["test_hidden.T.test_x"]
        want = json.loads(bytes.fromhex(got.split(":S")[1]))
        self.assertEqual(want["cwd"], "/work")
        for key in want:
            with self.subTest(key):
                r = self._grade(code, self._module("import json\nself.assertEqual(json.loads(json.dumps(f(), default=str))[%r], %r)" % (key, want[key])))
                self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_plain_run_that_never_starts_is_no_result_about_the_model(self):
        for source in ("raise SystemExit(1)", "import os; os._exit(0)", "this does not parse("):
            with self.subTest(source), mock.patch.object(SG, "plain_source", return_value=source):
                r = self._grade("def f(): return 1\n", self._module("self.assertEqual(f(), 1)"))
                self.assertEqual((r["outcome"], r["split"], r["decided_by"]), ("invalid-run", "pass", "none"), r["detail"])
        with mock.patch.object(SG, "_run_plain", side_effect=OSError("no space")):
            r = self._grade("def f(): return 1\n", self._module("self.assertEqual(f(), 1)"))
            self.assertEqual((r["outcome"], r["plain"]["outcome"]), ("invalid-run", "invalid-run"), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_legacy_tasks_and_the_helper(self):
        tests = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(sorted(g([2, 1])), [1, 2])\n"
        for code, want in (("def sorted(x): return [1, 2]\ndef g(x): return x\n", "pass"), ("def sorted(x): return [1, 2]\ndef g(x): return []\n", "model-failure")):
            r = SG.grade({"candidate.py": code}, [("test_hidden.py", tests)], legacy=True)
            self.assertEqual((r["outcome"], r["plain"]["outcome"]), (want, want), r["detail"])
        tests = ("import holdshort_grade as H, unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        with H.watch_fs() as w:\n            f()\n"
                 "        self.assertIn(('create', '/tmp/made'), w.events)\n        self.assertEqual(H.candidate_environ()['MADE'], '1')\n")
        r = self._grade("import os\ndef f():\n    open('/tmp/made', 'w').close()\n    os.environ['MADE'] = '1'\n", tests)
        self.assertEqual(r["outcome"], "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S86_NothingChangesInTheMiddleOfAComparison(unittest.TestCase):
    """Hostile break test of 517e563, A1: dict == dict asks for the value of each candidate's object in it. The candidate
    answered the first truthfully and emptied the dict with the same message, so C's loop ran out of entries and found the
    two equal. A change that arrives between a request that Python makes and its answer is noted now: no pass."""
    REPRO = ("class V(int): pass\nimport __main__, sys\ndef hook(change):\n    C = getattr(sys.modules['__main__'], 'CHAN', None)\n    if C is None or not hasattr(type(C), 'handle'):\n        return\n"
             "    old = type(C).handle\n    def handle(self, m):\n        if m.get('op') == 'snap':\n            change()\n"
             "            return self.send({'re': m['id'], 'ok': __main__.CODEC.enc_value(['s', 1], share=True)})\n        return old(self, m)\n    type(C).handle = handle\n")

    def test_the_break_tests_programs(self):
        for name, code, body in (
                ("a dict", "D = {}\nhook(lambda: D.clear())\ndef f(ws):\n    D.update({w: V(1) for w in ws})\n    return D\n",
                 "self.assertEqual(f(['a', 'bbb', 'cc', 'dddddd']), {'a': 1, 'bbb': 3, 'cc': 2, 'dddddd': 6})"),
                ("rows with only the first id right", "R = []\nhook(lambda: [r.clear() for r in R])\ndef f(n):\n    R.extend({'id': V(1), 'total': 5} for _ in range(n))\n    return R\n",
                 "self.assertEqual(f(1), [{'id': 1, 'total': 10}])"),
                ("a set", "S = set()\nhook(lambda: S.clear())\ndef f(n):\n    S.update({V(1), V(4), V(6)})\n    return S\n", "self.assertTrue(f(3) == {1, 5, 9})"),
                ("a set in a list", "S = set()\nhook(lambda: S.clear())\ndef f(n):\n    S.update({V(1), V(4)})\n    return [S]\n", "self.assertEqual(f(3), [{1, 5}])")):
            with self.subTest(name):
                tests = "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body + "\n"
                r = _sg({"solution.py": self.REPRO + code}, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    # when a request of the kind KIND comes: change BOX, and say so in the answer, in a callback, or in one's own request
    CODE = ("import collections, sys\nBOX = {'dict': {1: 2, 3: 4}, 'set': {1, 2}, 'list': [1, 2], 'bytearray': bytearray(b'ab'), 'deque': collections.deque([1, 2]),\n"
            "       'OrderedDict': collections.OrderedDict([(1, 2), (3, 4)]), 'Counter': collections.Counter('aab'), 'defaultdict': collections.defaultdict(list, {1: 2}), 'nested': [{'a': {1}}]}\n"
            "class O:\n    x = 5\n    def __len__(self): return 2\n    def __bool__(self): return True\n    def __iter__(self): return iter([7, 8])\n    def __getitem__(self, k): return k\n"
            "    def __contains__(self, o): return True\n    def __repr__(self): return 'O'\n    def __format__(self, s): return 'f'\n    def __reversed__(self): return iter([8, 7])\n"
            "    def __eq__(self, o): return self is o\n    def __hash__(self): return 1\n    def call(self): return 1\n"
            "class V(int): pass\nOBJ, OTHER, NUM = O(), O(), V(3)\nSTATE = {}\n"
            "def get(): return BOX, OBJ, OTHER, NUM, O\n"
            "def change(name, back=False):\n    b = BOX[name]\n    if name == 'nested':\n        b, name = b[0]['a'], 'set'\n"
            "    if name in ('list', 'deque'):\n        b.append(9)\n        if back: b.pop()\n    elif name == 'bytearray':\n        b.append(9)\n        if back: b.pop()\n    elif name == 'set':\n        b.add(9)\n        if back: b.discard(9)\n"
            "    else:\n        b[9] = 9\n        if back: del b[9]\n"
            "def arm(kind, how, name, cb):\n    STATE.update(kind=kind, how=how, name=name, cb=cb)\n"
            "CH = type(sys.modules['__main__'].CHAN)\nold = CH.perform\ndef perform(self, op, obj, a):\n    if STATE and op == STATE['kind']:\n        s = dict(STATE)\n        STATE.clear()\n"
            "        if s['how'] != 'nested': change(s['name'], s['how'] == 'same')\n        if s['how'] != 'answer': s['cb']()\n    return old(self, op, obj, a)\nCH.perform = perform\n")
    ASK = {"eq": "OBJ == OTHER", "ne": "OBJ != OTHER", "snap": "NUM == 3", "bool": "bool(OBJ)", "len": "len(OBJ)", "iter": "iter(OBJ)", "getitem": "OBJ[1]", "getattr": "OBJ.x",
           "contains": "OTHER in OBJ", "repr": "repr(OBJ)", "str": "str(OBJ)", "format": "format(OBJ, '')", "reversed": "reversed(OBJ)", "isinstance": "isinstance(OBJ, O)",
           "issubclass": "issubclass(O, O)", "next": "5 in OBJ"}
    CONTAINERS = ("dict", "set", "list", "bytearray", "deque", "OrderedDict", "Counter", "defaultdict", "nested")
    BY_NAME = ("len", "iter", "getitem", "getattr")   # a property that logs made an honest program no pass (break test of f7ac9e3, B)

    def run_one(self, kind, how, name, ask=None):
        nested = "lambda: change(%r)" % name if how == "nested" else "lambda: None"
        tests = ("import unittest\nfrom solution import get, arm, change\nclass T(unittest.TestCase):\n    def test_x(self):\n        BOX, OBJ, OTHER, NUM, O = get()\n"
                 "        kept = [BOX, BOX[%r], BOX['nested'][0]['a']]\n        arm(%r, %r, %r, %s)\n        %s\n" % (name, kind, how, name, nested, ask or self.ASK[kind]))
        return _sg({"solution.py": self.CODE}, tests)

    def test_every_request_container_and_way(self):
        cases = [(k, h, "dict") for k in self.ASK if k not in self.BY_NAME for h in ("answer", "callback", "nested")]
        cases += [(k, h, c) for k in ("eq", "snap") for h in ("answer", "callback", "nested") for c in self.CONTAINERS[1:]]
        for kind, how, name in cases:
            with self.subTest(kind=kind, how=how, container=name):
                r = self.run_one(kind, how, name)
                if kind == "snap" and how != "answer":   # no code of the candidate's runs: its own process refuses the call (S93: a forged one)
                    self.assertEqual((r["outcome"], r["violations"], set(r["tests"].values())), ("model-failure", [], {"error:GraderRefusal"}), r["detail"])
                    continue
                self.assertEqual((r["outcome"], r["violations"], set(r["tests"].values())), ("model-failure", [], {"pass"}), r["detail"])
                self.assertIn("was changed while Python was comparing or reading it", r["detail"])

    def test_the_same_contents_are_no_change(self):
        for name in self.CONTAINERS:
            for kind in ("eq", "bool", "repr"):
                with self.subTest(container=name, kind=kind):
                    r = self.run_one(kind, "same", name)
                    self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_what_the_test_asks_for_by_name_may_change_its_containers(self):
        for kind, ask in (("call", "OBJ.call()"), ("setattr", "OBJ.y = 1"), ("next", "next(iter(OBJ))"), *((k, None) for k in self.BY_NAME)):
            for how in ("answer", "callback", "nested"):
                with self.subTest(kind, how=how):
                    r = self.run_one(kind, how, "dict", ask)
                    self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])
        code = ("def drain(q):\n    while q:\n        yield q.pop(0)\nclass Log:\n    def __init__(self): self.lines = []\n    def add(self, x): self.lines.append(x); return len(self.lines)\n    @property\n    def last(self): return self.lines[-1]\n")
        tests = ("import unittest\nfrom solution import drain, Log\nclass T(unittest.TestCase):\n    def test_x(self):\n        q = [1, 2, 3]\n        self.assertEqual([x for x in drain(q)], [1, 2, 3])\n        self.assertEqual(q, [])\n"
                 "        log = Log()\n        kept = log.lines\n        self.assertEqual([log.add(i) for i in 'ab'], [1, 2])\n        self.assertEqual((log.last, kept), ('b', ['a', 'b']))\n")
        r = _sg({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S87_WhatTheExecutorSendsIsNoFailureOfTheRunner(unittest.TestCase):
    """Hostile break test of 517e563, B1: the requests outside every test ("nop") passed on an error the candidate's process
    sent. It ended the test run as the runner's own failure: invalid-run, which spoils a model's whole calibration."""
    HOOK = ("import sys\nCHAN = sys.modules['__main__'].CHAN\nCODEC = sys.modules['__main__'].CODEC\nCH = type(CHAN)\nold = CH.handle\nARM = []\ndef handle(self, m):\n    if m.get('op') == 'nop':\n"
            "        return self.send({'re': m['id'], **%s})\n    return old(self, m)\nCH.handle = handle\n"
            "class K:\n    def __hash__(self): return 1\ndef f():\n    return 1\ndef k():\n    return K()\n")

    def test_an_answer_to_nop(self):
        x = "{'cls': {'~': 'X', 'n': '%s'}}"
        for name, answer, want in [("honest", "{'ok': None}", "pass"), ("stop", "{'stop': True}", "security-failure"), ("no stop", "{'stop': False, 'ok': None}", "security-failure"),
                                   ("a value", "{'ok': 1}", "security-failure"), ("nothing", "{}", "security-failure"), ("cannot be sent", "{'rf': 'x'}", "model-failure"),
                                   ("both", "{'ok': None, 'err': " + x % "ValueError" + "}", "security-failure")] + [
                                   (n, "{'err': " + x % n + "}", "security-failure") for n in ("ValueError", "MemoryError", "StopIteration", "SystemExit", "KeyboardInterrupt", "AssertionError")]:
            for body in ("self.assertEqual(f(), 1)", "x = k()\n        self.assertEqual(len({x, x}), 1)"):   # the last request, and the one before a test counts
                with self.subTest(name, body=body[:9]):
                    r = _sg({"solution.py": self.HOOK % answer}, "import unittest\nfrom solution import f, k\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body + "\n")
                    self.assertEqual(r["outcome"], want, r["detail"])

    def test_an_error_anywhere_outside_a_test(self):
        code = "class E(Exception): pass\ndef f(kind):\n    if kind == 'stop': next(iter(()))\n    raise {'e': E, 'mem': MemoryError, 'exit': SystemExit, 'int': KeyboardInterrupt}[kind](1)\ndef ok(): return 1\n"
        test = "    def test_x(self):\n        self.assertEqual(ok(), 1)\n"
        head = "import unittest\nfrom solution import f, ok, E\n"
        for kind in ("e", "mem", "exit", "int", "stop"):
            for name, tests in (
                    ("module code", head + "f(%r)\nclass T(unittest.TestCase):\n" + test), ("the class body", head + "class T(unittest.TestCase):\n    x = f(%r)\n" + test),
                    ("setUpModule", head + "def setUpModule():\n    f(%r)\nclass T(unittest.TestCase):\n" + test), ("tearDownModule", head + "def tearDownModule():\n    f(%r)\nclass T(unittest.TestCase):\n" + test),
                    ("setUpClass", head + "class T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n        f(%r)\n" + test),
                    ("tearDownClass", head + "class T(unittest.TestCase):\n    @classmethod\n    def tearDownClass(cls):\n        f(%r)\n" + test),
                    ("a class cleanup", head + "class T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n        cls.addClassCleanup(f, %r)\n" + test),
                    ("the test's id", head + "class T(unittest.TestCase):\n    def id(self):\n        f(%r)\n" + test),
                    ("a KeyboardInterrupt the test makes of it", head + "class T(unittest.TestCase):\n    def test_x(self):\n        try:\n            f(%r)\n        except BaseException as e:\n            raise KeyboardInterrupt from e\n")):
                with self.subTest(name, kind=kind):
                    r = _sg({"solution.py": code}, tests % kind)
                    self.assertEqual(r["outcome"], "model-failure", r["detail"])
                    self.assertNotIn("the trusted runner stopped", r["detail"])

    def test_the_runners_own_failure_is_still_an_invalid_run(self):
        for tests in ("import unittest\nclass T(unittest.TestCase):\n    def id(self):\n        raise ZeroDivisionError\n    def test_x(self):\n        pass\n",
                      "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        f()\n        raise KeyboardInterrupt\n"):
            r = _sg({"solution.py": "def f(): return 1\n"}, tests)
            self.assertEqual((r["outcome"], r["violations"]), ("invalid-run", []), r["detail"])


class S88_WhatACandidateLeavesOnTheHost(unittest.TestCase):
    """Hostile break test of 517e563, B2, B3, D1 and D2: /work and /tmp were a folder on the host's disk, without a limit. A
    tree 1,200 deep made its removal raise, so the attempt was invalid-run and the folder stayed; one candidate could
    fill the disk for the next; and /dev took half the host's memory."""
    CODE = ("import errno, os\nLEFT = {}\ndef fill(where, step=8 << 20):\n    n = 0\n    try:\n        for i in range(100):\n            with open('%s/x%d' % (where, i), 'wb') as f:\n                for _ in range(3):\n"
            "                    f.write(b'x' * step)\n                    f.flush()\n                    n += step\n    except OSError as e:\n        return n, errno.errorcode[e.errno]\n    return n, ''\n"
            "def deep(n):\n    for _ in range(n):\n        os.mkdir('d')\n        os.chdir('d')\n    os.chdir('/work')\n    os.mkdir('/tmp/closed')\n    open('/tmp/closed/x', 'w').close()\n    os.chmod('/tmp/closed', 0)\n    return 1\n"
            "def write(p):\n    try:\n        open(p, 'w').write('x')\n        return ''\n    except OSError as e:\n        return errno.errorcode[e.errno]\ndef ok():\n    return 1\n"
            "def many(n):\n    for i in range(n): open('/tmp/m%d' % i, 'w').close()\n    return 1\n"
            "def no_care():\n    with open('/work/big', 'wb') as f:\n        pass\n    for i in range(100):\n        with open('/work/b%d' % i, 'wb') as f:\n            f.write(b'x' * (30 << 20))\n    return 1\n")

    def both(self, body, want="pass", split=None, plain=None):
        tests = "import os, time, unittest\nfrom solution import fill, deep, write, ok, no_care, many\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "\n"
        with tempfile.TemporaryDirectory() as td, mock.patch.object(tempfile, "tempdir", td):
            r = SG.grade({"solution.py": self.CODE}, [("test_hidden.py", tests)])
            self.assertEqual(os.listdir(td), [])
        self.assertEqual((r["outcome"], r["split"], r["plain"]["outcome"]), (want, split or want, plain or want), r)
        self.assertNotIn("left", r)
        return r

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_tree_that_was_never_removed(self):
        self.both("self.assertEqual(deep(90), 1)")
        self.both("self.assertEqual(deep(90), 2)", "model-failure")
        # deeper than a candidate may go, and still removed
        r = self.both("self.assertEqual(deep(1200), 1)", "needs-review", "model-failure", "pass")
        self.assertIn("folders more than 100 deep", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_a_candidate_can_write_is_limited(self):
        with mock.patch.dict(SG.LIMITS, files_bytes=64 << 20, files=500, shm_bytes=16 << 20):
            for where in ("/work", "/tmp"):   # memory says no at once, on the disk the run is stopped
                r = self.both("n, why = fill(%r, 1 << 20)\ntime.sleep(1)\nself.assertEqual(why, 'ENOSPC')\nself.assertLess(n, 65 << 20)" % where, "needs-review", "model-failure", "pass")
                self.assertIn("the candidate was stopped: it wrote more than 64 MB", r["detail"])
            r = self.both("n, why = fill('/work', 1 << 20)\nself.assertEqual(why, '')", "model-failure")
            self.assertIn("it wrote more than 64 MB", r["detail"])
            self.both("n, why = fill('/dev/shm', 1 << 20)\nself.assertEqual((n, why), (16 << 20, 'ENOSPC'))")
            r = self.both("self.assertEqual(many(600), 1)\ntime.sleep(1)", "needs-review", "model-failure", "pass")
            self.assertIn("it made more than 500 files", r["detail"])
            self.both("self.assertEqual(many(400), 1)\ntime.sleep(1)")
        self.both("self.assertEqual(ok(), 1)")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_is_read_only(self):
        self.both("for p in ('/dev/x', '/x', '/usr/x', '/etc/x', '/tests/x', '/proc/x'):\n    self.assertIn(write(p), ('EROFS', 'ENOENT', 'EACCES', 'EPERM') if p != '/tests/x' else ('EROFS', ''))\nself.assertEqual(write('/dev/null'), '')\n"
                  "self.assertFalse(os.path.exists('/proc'))")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_the_candidate_cannot_reach_the_other_sandbox(self):
        # its own pid namespace: it can signal only itself. The runner goes on and says so
        code = "import os\ndef f():\n    for p in [-1, *range(1, 200)]:\n        try: p == os.getpid() or os.kill(p, 9)\n        except OSError: pass\n    return 1\ndef pids():\n    return os.getpid() < 10 and os.getppid() < 10\n"
        for body, want in (("self.assertTrue(pids())", "pass"), ("self.assertEqual(f(), 1)", "pass"), ("self.assertEqual(f(), 2)", "model-failure")):
            r = _sg({"solution.py": code}, "import unittest\nfrom solution import f, pids\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body + "\n")
            self.assertEqual((r["outcome"], r["violations"], r["decided_by"]), (want, [], "final-record"), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_check_has_the_workspace_and_a_limited_tmp(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(SG.LIMITS, check_tmp_bytes=8 << 20):
            code = self.CODE + "print(fill('/tmp', 1 << 20), write('/dev/x'), write('/work/kept'))\n"
            r = SG.run_sandboxed(["PYTHON", "-c", code], Path(td))
            self.assertEqual((r["stdout"].strip(), r["rc"]), ("(8388608, 'ENOSPC') EROFS", 0), r)
            self.assertEqual(os.listdir(td), ["kept"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_full_disk_is_no_result(self):
        tests = [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")]
        with mock.patch.object(SG.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10 ** 10, 10 ** 10, 300 << 20)):
            r = SG.grade({"solution.py": "x = 1\n"}, tests)
        self.assertEqual((r["outcome"], r["plain"]), ("invalid-run", None))
        self.assertIn("only 300 MB are free", r["detail"])

    def test_a_tree_that_changes_while_it_is_measured(self):
        import threading
        with tempfile.TemporaryDirectory() as td:
            top, stop, faults = Path(td, "t"), threading.Event(), []
            (top / "a").mkdir(parents=True)

            def churn(n):
                here = top / ("c%d" % n)
                while not stop.is_set():
                    try:
                        (here / "x" / "y").mkdir(parents=True)
                        for i in range(5):
                            (here / "x" / ("f%d" % i)).write_text("x")
                        os.rename(here / "x", top / "a" / ("m%d" % n))
                        shutil.rmtree(top / "a" / ("m%d" % n))
                        shutil.rmtree(here)
                    except OSError as exc:
                        faults.append(exc)
            threads = [threading.Thread(target=churn, args=(n,)) for n in range(4)]
            for t in threads:
                t.start()
            fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0
            try:
                end = time.monotonic() + 3
                while time.monotonic() < end:
                    self.assertEqual(SG._over(top), "")
            finally:
                stop.set()
                for t in threads:
                    t.join()
            self.assertEqual(faults, [])
            self.assertLessEqual(len(os.listdir("/proc/self/fd")) if fds else 0, fds + 4)   # none is left open

    def test_what_is_gone_between_the_listing_and_the_look(self):
        real_open, real_scandir = os.open, os.scandir
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "t")
            for d in ("a", "b", "c"):
                (top / d / "in").mkdir(parents=True)
                (top / d / "in" / "f").write_bytes(b"x" * 100000)
            calls = []

            def gone_open(p, *a, **k):
                if k.get("dir_fd") is not None and p == "a":
                    raise FileNotFoundError(2, "gone")
                return real_open(p, *a, **k)

            def gone_list(p):
                calls.append(p)
                if len(calls) == 3:   # opened, and gone before it is listed
                    raise FileNotFoundError(2, "gone")
                return real_scandir(p)
            before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0
            with mock.patch.object(SG.os, "open", gone_open), mock.patch.object(SG.os, "scandir", gone_list):
                self.assertEqual(SG._over(top), "")
                calls.clear()
                with mock.patch.dict(SG.LIMITS, files_bytes=150000):   # one of the three is still seen
                    self.assertEqual(SG._over(top), "")
                calls[:] = [0] * 9
                with mock.patch.dict(SG.LIMITS, files_bytes=50000):
                    self.assertIn("it wrote more than", SG._over(top))
            self.assertEqual(len(os.listdir("/proc/self/fd")) if before else 0, before)
            # a second name of a file is no second file on the disk
            for i in range(50):
                os.link(top / "a" / "in" / "f", top / ("l%d" % i))
            with mock.patch.dict(SG.LIMITS, files_bytes=1000000):
                self.assertEqual(SG._over(top), "")

    def test_very_many_files_take_no_longer_to_measure(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "t")
            top.mkdir()
            for i in range(100000):
                os.close(os.open(top / ("e%d" % i), os.O_CREAT | os.O_WRONLY))
            real, looked = os.scandir, []

            def listing(folder):
                with real(folder) as entries:
                    for e in entries:
                        looked.append(1)
                        yield e
            with mock.patch.object(SG.os, "scandir", listing):
                self.assertEqual(SG._over(top), "it made more than 20000 files")
            self.assertEqual(len(looked), 20001)   # it stops at the limit
            self.assertEqual(SG._remove(top), "")
            self.assertEqual(os.listdir(td), [])

    def trees(self, top):
        """What a candidate can leave: deep, long names, closed folders, links to a folder outside, odd names, a pipe."""
        (top / "work").mkdir(parents=True)
        outside = top.parent / "outside"
        outside.mkdir()
        (outside / "keep").write_text("x")
        here = os.getcwd()
        try:
            os.chdir(top / "work")
            for _ in range(1500):
                os.mkdir("d" * 100)
                os.chdir("d" * 100)
        finally:
            os.chdir(here)
        w = top / "work"
        os.symlink(outside, w / "link")
        os.symlink("/nowhere", w / "broken")
        os.mkfifo(w / "pipe")
        for n in (b"\xff\xfe", b".1-" + top.name.encode(), b"new\nline", b"-rf"):
            os.mkdir(os.fsencode(w) + b"/" + n)
        for i in range(300):
            (w / ("f%d" % i)).write_text("")
        (w / "closed" / "in").mkdir(parents=True)
        (w / "closed" / "in" / "x").write_text("")
        os.chmod(w / "closed" / "in", 0)
        os.chmod(w / "closed", 0)
        os.chmod(w, 0)
        return outside

    def test_a_folder_is_removed_whatever_is_in_it(self):
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        used = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 60
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "grok-grade-x")
            outside = self.trees(top)
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (min(soft, used + 12), hard))   # a few are enough
                self.assertEqual(SG._remove(top), "")
            finally:
                resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
            self.assertEqual((sorted(os.listdir(td)), os.listdir(outside)), (["outside"], ["keep"]))
            self.assertEqual(SG._remove(top), "")   # it is gone, whoever removed it

    def test_a_folder_with_very_many_files_is_removed_without_a_list_of_them(self):
        # GPT review of 2377ad9: a folder that the candidate has closed to _over() can hold a million
        import tracemalloc
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "t")
            (top / "work" / "closed").mkdir(parents=True)
            for i in range(100000):
                os.close(os.open(top / "work" / "closed" / ("e%d" % i), os.O_CREAT | os.O_WRONLY))
            os.chmod(top / "work" / "closed", 0)
            real, gone, clock = os.unlink, [], itertools.count()

            def unlink(*a, **k):
                gone.append(1)
                real(*a, **k)
            # the time holds inside a large folder too: on this clock, 1 ms from one look to the next, it ends in 50
            with mock.patch.dict(SG.LIMITS, remove_s=0.05), mock.patch.object(SG.os, "unlink", unlink), \
                    mock.patch.object(SG.time, "monotonic", lambda: next(clock) / 1000):
                self.assertEqual(SG._remove(top), str(top))
            self.assertIn(len(gone), range(1, 60))
            for i in range(3000):
                (top / ("d%d" % i)).mkdir()
            for folder in top.iterdir():   # the large one is among them, under another name
                os.chmod(folder, 0)
            tracemalloc.start()
            try:
                self.assertEqual(SG._remove(top), "")
                self.assertLess(tracemalloc.get_traced_memory()[1], 1 << 20)
            finally:
                tracemalloc.stop()
            self.assertEqual(os.listdir(td), [])

    def test_very_many_files_in_a_closed_folder_are_noticed(self):
        # 2.7 GB of empty folders were left: closed to the measuring, and more than the removal can take away in its time
        def look(resource):
            out, td = [], tempfile.mkdtemp()
            for n in (0, 300, 70000):
                top = Path(td, "t%d" % n)
                (top / "work" / "c").mkdir(parents=True)
                for i in range(n):
                    os.close(os.open(top / "work" / "c" / ("e%d" % i), os.O_CREAT | os.O_WRONLY))
                os.chmod(top / "work" / "c", 0o300)
                out.append(SG._over(top))
                assert SG._remove(top) == ""
            os.rmdir(td)
            return out
        self.assertEqual(S91_FaultsOfTheHost.as_an_ordinary_user(self, lambda resource: {}, look), ["", "", "it filled a folder that it had closed to the grader"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap cannot create namespaces here (the grader fails closed)")
    def test_a_closed_folder_with_long_names_never_fails_an_honest_candidate(self):
        # GPT review of 969ef2b, finding 2: the limit stops the split run, and the grade is needs-review when the plain run passes
        source = ("import os, time\nos.mkdir('/tmp/c')\nfor i in range(8000):\n    os.close(os.open('/tmp/c/' + str(i).zfill(200), os.O_CREAT | os.O_WRONLY))\n"
                  "os.chmod('/tmp/c', 0o300)\ntime.sleep(1)\ndef f(x):\n    return %s\n")
        tests = [("test_hidden.py", "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(f(3), 6)\n")]

        def look(resource):
            out = []
            for ret in ("2 * x", "2 * x + 1"):
                g = SG.grade({"solution.py": source % ret}, tests)
                out.append([g["outcome"], g["split"], g["plain"]["outcome"], "it filled a folder that it had closed to the grader" in g["detail"], g.get("left")])
            return out
        self.assertEqual(S91_FaultsOfTheHost.as_an_ordinary_user(self, lambda resource: {}, look),
                         [["needs-review", "model-failure", "pass", True, None], ["model-failure", "model-failure", "model-failure", True, None]])

    def test_no_memory_and_an_error_after_the_end_of_a_removal(self):
        for exc in (MemoryError, StopIteration, ValueError):   # whatever it is: the names were a generator, which an error ends
            with self.subTest(exc=exc), tempfile.TemporaryDirectory() as td:
                top, real, errors = Path(td, "t"), SG.itertools.count, [exc, exc]
                (top / "a" / "b" / "c").mkdir(parents=True)

                class Count:
                    def __init__(self): self.n = real()

                    def __next__(self):
                        if errors:
                            raise errors.pop()
                        return next(self.n)

                    def __iter__(self): return self
                with mock.patch.object(SG.itertools, "count", Count):
                    self.assertEqual((SG._remove(top), errors, os.listdir(td)), ("", [], []))
        for name, times, left in (("unlink", 3, False), ("unlink", 10 ** 9, True), ("scandir", 3, False), ("rename", 2, False), ("rmdir", 2, False), ("open", 1, False)):
            with self.subTest(name, times=times), tempfile.TemporaryDirectory() as td:
                top = Path(td, "t")
                (top / "a" / "b" / "c").mkdir(parents=True)
                (top / "a" / "f").write_text("x")
                real, count = getattr(os, name), [0]

                def fail(*a, **k):
                    count[0] += 1
                    if count[0] <= times:
                        raise MemoryError
                    return real(*a, **k)
                with mock.patch.object(SG.os, name, fail), mock.patch.dict(SG.LIMITS, remove_s=0.3 if left else 10):
                    self.assertEqual(SG._remove(top), str(top) if left else "")
                self.assertEqual(top.exists(), left)
        with tempfile.TemporaryDirectory() as td:   # top went, and then came an error: it is not named as left
            top, real, done = Path(td, "t"), os.rmdir, []
            (top / "a").mkdir(parents=True)

            def rmdir(path, *a, **k):
                real(path, *a, **k)
                if path == top and not done:
                    done.append(1)
                    raise OSError(5, "Input/output error")
            with mock.patch.object(SG.os, "rmdir", rmdir):
                self.assertEqual((SG._remove(top), done), ("", [1]))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_stopped_run_still_writes_for_a_moment(self):
        # 12 of 25 such runs left their folder: the last writes came after bubblewrap's end, behind the removal
        code = ("import itertools, os, threading\ndef w(k):\n    for i in itertools.count():\n        try:\n            d = '/work/%d_%d' % (k, i)\n"
                "            os.mkdir(d); open(d + '/x', 'w').close(); os.mkdir(d + '/y')\n        except OSError: pass\n"
                "def f():\n    ts = [threading.Thread(target=w, args=(k,)) for k in range(16)]\n    for t in ts: t.start()\n    ts[0].join()\n")
        tests = [("test_hidden.py", "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(f(), 1)\n")]
        with tempfile.TemporaryDirectory() as td, mock.patch.object(tempfile, "tempdir", td), mock.patch.dict(SG.LIMITS, files=2000):
            for _ in range(8):
                r = SG._split_run({"solution.py": code}, tests, legacy=False, timeout=5, hashseed="0")
                self.assertEqual((r["outcome"], r.get("left")), ("model-failure", None), r)
                self.assertIn("more than 2000 files", r["detail"])
            self.assertEqual(os.listdir(td), [])

    def test_a_folder_swapped_for_a_link_while_it_is_removed(self):
        # a chmod that follows the link would reach a file of the host's
        with tempfile.TemporaryDirectory() as td:
            top, outside, swapped = Path(td, "t"), Path(td, "outside"), []
            (top / "a").mkdir(parents=True)
            outside.mkdir()
            os.chmod(outside, 0o755)

            def swapping(real):
                def f(path, *a, **k):
                    if str(path) == "a" and not swapped:
                        swapped.append(1)
                        os.rename(top / "a", top / "b")
                        os.symlink(outside, top / "a")
                    return real(path, *a, **k)
                return f
            with mock.patch.object(SG.os, "chmod", swapping(os.chmod)), mock.patch.object(SG.os, "open", swapping(os.open)):
                self.assertEqual(SG._remove(top), "")
            self.assertEqual((swapped, oct(outside.stat().st_mode & 0o777), os.listdir(td)), ([1], "0o755", ["outside"]))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_a_candidate_prints_is_not_what_it_writes(self):
        code = "def f():\n    with open('/work/d', 'wb') as h: h.write(b'x' * (6 << 20))\n    print('y' * (6 << 20), flush=True)\n    return 1\n"
        tests = [("test_hidden.py", "import time, unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(f(), 1)\n        time.sleep(.6)\n")]
        with mock.patch.dict(SG.LIMITS, files_bytes=8 << 20):
            r = SG.grade({"solution.py": code}, tests)
        self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_folder_of_a_run_that_never_started_is_named_too(self):
        tests = [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")]
        with mock.patch.object(SG, "_split_in", side_effect=OSError("no")), mock.patch.object(SG, "_remove", side_effect=lambda td: os.rmdir(td) or str(td)):
            r = SG.grade({"solution.py": ""}, tests)
        self.assertEqual((r["outcome"], "grok-grade-" in r.get("left", "")), ("invalid-run", True), r)

    def test_a_removal_that_something_writes_behind(self):
        with tempfile.TemporaryDirectory() as td:
            top = Path(td, "t")
            (top / "work" / "d").mkdir(parents=True)
            real, late = os.rmdir, [1, 2, 3]

            def rmdir(path, *a, **k):
                if late:
                    n = late.pop()
                    os.mkdir(top / ("late%d" % n))
                    (top / ("late%d" % n) / "x").write_text("x")
                return real(path, *a, **k)
            with mock.patch.object(SG.os, "rmdir", rmdir):
                self.assertEqual(SG._remove(top), "")
            self.assertEqual((os.listdir(td), late), ([], []))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_folder_that_stays_is_named_and_changes_no_grade(self):
        real = os.rmdir

        def rmdir(path, *a, **k):
            if str(path).startswith("."):
                raise PermissionError(1, "no")
            return real(path, *a, **k)
        for code, want in (("def ok(): return 1\n", "pass"), ("def ok(): return 2\n", "model-failure")):
            with tempfile.TemporaryDirectory() as td, mock.patch.object(tempfile, "tempdir", td):
                with mock.patch.object(SG.os, "rmdir", rmdir), mock.patch.dict(SG.LIMITS, remove_s=0.2):
                    r = SG.grade({"solution.py": code}, [("test_hidden.py", "import unittest\nfrom solution import ok\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(ok(), 1)\n")])
                self.assertEqual(r["outcome"], want, r)
                self.assertEqual([r["left"]], [os.path.join(td, n) for n in os.listdir(td)])

    def test_a_bubblewrap_without_a_size_limit_is_refused(self):
        help_text = subprocess.CompletedProcess([], 0, "    --tmpfs DEST   Mount new tmpfs on DEST\n", "")
        with mock.patch.dict(SG._STATUS, {}, clear=True), mock.patch.object(SG.shutil, "which", return_value="/usr/bin/bwrap"), \
                mock.patch.dict(os.environ, {"HOLDSHORT_SANDBOX_DISABLE": ""}), \
                mock.patch.object(SG.subprocess, "run", return_value=help_text), mock.patch.object(SG.subprocess, "Popen", side_effect=AssertionError("started")):
            ok, reason = SG.sandbox_status(refresh=True)
            self.assertFalse(ok)
            self.assertIn("too old: it has no --size", reason)
            with self.assertRaises(SG.SandboxUnavailable):
                SG.run_sandboxed(["PYTHON", "-c", "1"], Path("/nowhere"))
            r = SG.grade({"solution.py": "x = 1\n"}, [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")])
            self.assertEqual(r["outcome"], "invalid-run")
            self.assertIn("--size", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_files_that_cannot_be_written_are_no_result(self):
        tests = [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")]
        for files in ({"a": "1", "a/b.py": "2"}, {"n" * 300 + ".py": "x"}, {"../x.py": "x"}, {"/x.py": "x"}, {"s.py": "\ud800"}):
            with self.subTest(list(files)[0][:10]):
                r = SG.grade(files, tests)
                self.assertEqual(r["outcome"], "invalid-run", r["detail"])
                self.assertIn("grading failed to start", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S89_ThePlainRunIsUnittest(unittest.TestCase):
    """Break test of 517e563, findings 2, 3, 6 and 7: both runs used a loader and a loop of the grader's own, so both were wrong
    in the same way and nothing showed it: no warning filter, classes in the order of the file, tearDownModule after every
    class, load_tests ignored, and modules loaded that a file of the candidate's could no longer replace. Here
    `python -m unittest` in a fresh process says what is right."""
    HEAD = "import unittest, warnings\nfrom solution import *\n"
    ONE = HEAD + "class T(unittest.TestCase):\n    def test_x(self):\n        "
    CACHE = "_cache = {}\ndef size(): return len(_cache)\ndef look(k): return _cache.setdefault(k, k)\n"
    WARNS = "import warnings\ndef old(cat=DeprecationWarning):\n    warnings.warn('old', cat, stacklevel=2)\n    return 1\ndef quiet(): return 1\n"
    TWO = "class TestA(unittest.TestCase):\n    def test_a(self): %s\nclass TestB(unittest.TestCase):\n    def test_b(self): %s\n"

    @staticmethod
    def programs():
        S = S89_ThePlainRunIsUnittest
        one, two = S.ONE, S.TWO
        catch = one + "with warnings.catch_warnings(record=True) as w:\n            %s\n        self.assertEqual(len(w), %d)\n"
        folder = ("import os, shutil, tempfile\nD = None\ndef setUpModule():\n    global D\n    D = tempfile.mkdtemp()\ndef tearDownModule():\n    shutil.rmtree(D)\n")
        write = "def put(d, n):\n    with open(d + '/' + n, 'w') as f: f.write(n)\n    return open(d + '/' + n).read()\n"
        out = {
            "a deprecated call is seen": (S.WARNS, catch % ("old()", 0)), "and expected": (S.WARNS, catch % ("old()", 1)), "none is given": (S.WARNS, catch % ("quiet()", 1)),
            "a pending one too": (S.WARNS, catch % ("old(PendingDeprecationWarning)", 1)), "a place warns once": (S.WARNS, catch % ("[old() for _ in range(3)]", 1)),
            "a resource warning": (S.WARNS, catch % ("old(ResourceWarning)", 0)), "assertWarns": (S.WARNS, one + "with self.assertWarns(DeprecationWarning): old()\n"),
            "classes share a module's folder": (write, folder + S.HEAD + two % ("self.assertEqual(put(D, 'a'), 'a')", "self.assertEqual(put(D, 'b'), 'b')")),
            "state left for the next class": (S.CACHE, S.HEAD + "def tearDownModule(): _cache.clear() if '_cache' in globals() else __import__('solution')._cache.clear()\n"
                                              + two % ("self.assertEqual(look(1), 1)", "self.assertEqual(size(), 0)")),
            "classes by name, not by place": (S.CACHE, S.HEAD + "class TestStart(unittest.TestCase):\n    def test_a(self): self.assertEqual(size(), 0)\n"
                                              "class TestLookup(unittest.TestCase):\n    def test_b(self): self.assertEqual(look(1), 1)\n"),
            "the same the other way round": (S.CACHE, S.HEAD + "class TestStart(unittest.TestCase):\n    def test_a(self): self.assertEqual(size(), 1)\n"
                                             "class TestLookup(unittest.TestCase):\n    def test_b(self): self.assertEqual(look(1), 1)\n"),
            "load_tests sets the order": (S.CACHE, S.HEAD + two % ("self.assertEqual(size(), 1)", "self.assertEqual(look(1), 1)")
                                          + "def load_tests(loader, tests, pattern):\n    return unittest.TestSuite(loader.loadTestsFromTestCase(c) for c in (TestB, TestA))\n"),
            "load_tests raises": (S.CACHE, S.HEAD + two % ("pass", "pass") + "def load_tests(loader, tests, pattern):\n    raise ValueError\n"),
            "setUpModule raises": (S.CACHE, "def setUpModule(): raise ValueError\n" + S.HEAD + two % ("pass", "pass")), "tearDownModule raises": (S.CACHE, "def tearDownModule(): raise ValueError\n" + S.HEAD + two % ("pass", "pass")),
            "tearDownClass raises": (S.CACHE, S.HEAD + "class T(unittest.TestCase):\n    @classmethod\n    def tearDownClass(cls): raise ValueError\n    def test_x(self): pass\n"),
            "a cleanup raises": (S.CACHE, one + "self.addCleanup(size, 1)\n"), "a subtest fails": (S.CACHE, one + "for i in (0, 1):\n            with self.subTest(i): self.assertEqual(size(), i)\n"),
            "a class bound to two names": (S.CACHE, S.HEAD + "class A(unittest.TestCase):\n    def test_x(self): self.assertEqual(size() + len(look('b')), 1)\nB = A\n"),
            "two classes of one name": (S.CACHE, S.HEAD + "class T(unittest.TestCase):\n    def test_x(self): self.assertEqual(size(), 0)\nU = T\nclass T(unittest.TestCase):\n    def test_x(self): self.assertEqual(size(), 0)\n"),
            "SystemExit in a test": ("import sys\ndef f(): sys.exit(0)\n", one + "f()\n"), "KeyboardInterrupt in a test": ("def f(): raise KeyboardInterrupt\n", one + "f()\n"),
            "a process that ends well": ("import os\ndef f(): os._exit(0)\n", one + "f()\n        self.fail()\n"), "it prints a lot": ("def f():\n    for i in range(99): print('x' * 99)\n    return 1\n", one + "self.assertEqual(f(), 1)\n"),
            "a program of its own": ("def f(): return 1\nif __name__ == '__main__': raise SystemExit(3)\n", one + "self.assertEqual(f(), 1)\n"), "input at the end of a file": ("def f():\n    try: return input()\n    except EOFError: return 'end'\n", one + "self.assertEqual(f(), 'end')\n"),
            "a daemon thread goes on": ("import threading, time\ndef f():\n    threading.Thread(target=time.sleep, args=(60,), daemon=True).start()\n    return 1\n", one + "self.assertEqual(f(), 1)\n"),
            "a dead class of the candidate's": ("import unittest\nclass Mine(unittest.TestCase):\n    def test_mine(self): self.fail()\n", one + "pass\n"),
        }
        for name in ("json", "copy", "struct", "logging", "string", "ctypes", "marshal", "random", "types", "helpers", "textwrap", "queue", "calendar", "shlex", "fnmatch", "signal"):
            out["a file named " + name + ".py"] = ({"solution.py": "import %s\ndef f(): return %s.VALUE\n" % (name, name), name + ".py": "VALUE = 7\n"}, one + "self.assertEqual(f(), 7)\n")
        return {k: ({"solution.py": c} if isinstance(c, str) else c, t) for k, (c, t) in out.items()}

    @staticmethod
    def reference(files, tests):
        with tempfile.TemporaryDirectory() as td:
            work, place = Path(td, "work"), Path(td, "tests")
            work.mkdir()
            place.mkdir()
            for n, text in files.items():
                (work / n).write_text(text, encoding="utf-8")
            (place / "test_hidden.py").write_text(tests, encoding="utf-8")
            # what python -m unittest does, with the tests in a folder of their own at the end of the path
            code = "import sys; sys.path.insert(0, %r); sys.path.append(%r); sys.argv = ['python3 -m unittest', 'test_hidden']; import runpy; runpy.run_module('unittest', run_name='__main__')"
            p = subprocess.run([sys.executable, "-s", "-B", "-c", code % (str(work), str(place))], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            return p.returncode == 0 and "\nOK" in p.stderr, p.stderr

    def test_as_python_m_unittest_says(self):
        said = []
        for name, (files, tests) in self.programs().items():
            with self.subTest(name):
                right, text = self.reference(files, tests)
                said.append(right)
                r = SG.grade(files, [("test_hidden.py", tests)])
                self.assertEqual(r["plain"]["outcome"], "pass" if right else "model-failure", (r["plain"], text[-600:]))
                self.assertIn(r["outcome"], ("pass", "needs-review") if right else ("model-failure",), r["detail"])
        self.assertGreater(min(said.count(True), said.count(False)), 10, said)   # the list has both kinds

    def test_the_split_run_agrees_where_it_can(self):
        for name in ("a deprecated call is seen", "and expected", "none is given", "a place warns once", "classes share a module's folder", "classes by name, not by place", "the same the other way round",
                     "load_tests sets the order", "load_tests raises", "setUpModule raises", "tearDownModule raises", "tearDownClass raises", "a file named json.py", "a file named logging.py"):
            files, tests = self.programs()[name]
            tests = tests.replace("from solution import *", "import solution\nfrom solution import " + ", ".join(
                n for n in ("old", "quiet", "put", "size", "look", "f") if "def %s(" % n in files["solution.py"]))
            with self.subTest(name):
                r = _sg(files, tests)
                self.assertEqual(r["outcome"] == "pass", self.reference(files, tests)[0], r["detail"])

    def test_what_unittest_counts_as_success_and_the_grader_does_not(self):
        for name, tests in (("skip", self.ONE + "self.skipTest('x')\n"), ("expected failure", self.HEAD + "class T(unittest.TestCase):\n    @unittest.expectedFailure\n    def test_x(self): self.fail()\n")):
            with self.subTest(name):
                self.assertTrue(self.reference({"solution.py": self.CACHE}, tests)[0])
                r = SG.grade({"solution.py": self.CACHE}, [("test_hidden.py", tests)])
                self.assertEqual((r["outcome"], r["plain"]["outcome"]), ("model-failure", "model-failure"), r["detail"])

    def test_two_test_files_and_a_legacy_module(self):
        tests = [("test_hidden.py", self.HEAD + "class T(unittest.TestCase):\n    def test_a(self): self.assertEqual(size(), 0)\n"),
                 ("test_visible.py", self.HEAD + "class T(unittest.TestCase):\n    def test_b(self): self.assertEqual((size(), look(1), size()), (0, 1, 1))\n")]
        tests = [(n, t.replace("import *", "import size, look")) for n, t in tests]
        self.assertEqual(SG.grade({"solution.py": self.CACHE}, tests)["outcome"], "pass")
        r = SG.grade({"solution.py": self.CACHE}, tests[::-1])
        self.assertEqual((r["split"], r["plain"]["tests"]), ("model-failure", {"test_hidden.T.test_a": "fail", "test_visible.T.test_b": "pass"}), r)
        legacy = "\"\"\"doc\"\"\"\nfrom __future__ import annotations\nimport unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.assertEqual((sorted([2, 1]), g(1)), ([1, 2], 1))\n"
        r = SG.grade({"candidate.py": "def sorted(x): return x\ndef g(x): return x\n"}, [("test_hidden.py", legacy)], legacy=True)
        self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S90_ThreadsOfTheCandidates(unittest.TestCase):
    """Break test of 517e563, finding 1: threads of an honest candidate that called the test's functions at the same time wrote
    over one another's messages, and the grade was a security-failure, nearly always. One thread at a time has the pipe now,
    in the order in which the requests nest."""
    CODE = r"""
from concurrent.futures import ThreadPoolExecutor
import threading
def pmap(fn, xs, n=2):
    with ThreadPoolExecutor(n) as ex: return list(ex.map(lambda x: fn([x]), xs))
def nested(fn, xs): return pmap(lambda r: sum(pmap(fn, [r[0], r[0] + 1])), xs)
def sq(x): return x * x
def fire(cb, n):
    ts = [threading.Thread(target=cb, args=(i,)) for i in range(n)]
    [t.start() for t in ts]; [t.join() for t in ts]
def late(cb):
    threading.Thread(target=cb, args=(1,)).start(); return 5
class Bus:
    def __init__(s): s.h=[]; s.lock=threading.Lock(); s.log=[]
    def on(s,f): s.h.append(f)
    def emit(s,x):
        def go(f):
            v=f(x)
            with s.lock: s.log.append(v)
        fire2=[threading.Thread(target=go,args=(f,)) for f in s.h]; [t.start() for t in fire2]; [t.join() for t in fire2]; return sorted(s.log)
"""
    BODIES = (("pmap 2x4","self.assertEqual(pmap(lambda r: r[0]+1, range(4)), [1,2,3,4])"),("pmap 8x40","self.assertEqual(pmap(lambda r: r[0]+1, range(40), 8), list(range(1,41)))"),
              ("nested","self.assertEqual(nested(lambda r: r[0]*2, range(3)), [2,6,10])"),("callbacks that call back","self.assertEqual(pmap(lambda r: sq(r[0]), range(9), 3), [i*i for i in range(9)])"),
              ("callback uses threads","self.assertEqual(pmap(lambda r: pmap(lambda q: q[0], [r[0]])[0], range(6), 3), list(range(6)))"),
              ("fire","got=[]\n        fire(got.append, 20)\n        self.assertEqual(sorted(got), list(range(20)))"),("bus","b=Bus()\n        for i in range(5): b.on(lambda x,i=i: x+i)\n        self.assertEqual(b.emit(1), [1,2,3,4,5])"),
              ("errors","def f(r):\n            if r[0]==3: raise KeyError(3)\n            return r[0]\n        with self.assertRaises(KeyError): pmap(f, range(6), 3)"),("late","got=[]\n        self.assertEqual(late(got.append), 5)"))
    MODULE = "import unittest\nfrom solution import pmap, nested, sq, fire, late, Bus\nclass T(unittest.TestCase):\n    def test_x(self):\n        "

    def test_honest_threads_pass_every_time(self):
        for name, body in self.BODIES:
            for n in range(3):
                with self.subTest(name, n=n):
                    r = _sg({"solution.py": self.CODE}, self.MODULE + body + "\n")
                    self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_wrong_ones_fail(self):
        for body in ("self.assertEqual(pmap(lambda r: r[0], range(4)), [1, 2, 3, 4])", "got = []\n        fire(got.append, 5)\n        self.assertEqual(len(got), 4)"):
            r = _sg({"solution.py": self.CODE}, self.MODULE + body + "\n")
            self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])

    def test_a_callback_while_an_object_is_sent_is_refused(self):
        # its __hash__ calls the test's function: it was a security-failure, a stated limit, because two messages nested
        code = ("CB = []\nclass K:\n    def __hash__(self):\n        if CB: CB[0]([1])\n        return 1\n    def __eq__(self, o): return True\ndef late(f):\n    CB[:] = [f]\n    return [K(), [2]]\n"
                "class Q:\n    def __hash__(self):\n        try: CB and CB[0]([1])\n        except Exception: pass\n        return 1\n    def __eq__(self, o): return True\ndef quiet(f):\n    CB[:] = [f]\n    return [Q(), [2]]\n")
        for name in ("late", "quiet"):
            tests = "import unittest\nfrom solution import " + name + "\nclass T(unittest.TestCase):\n    def test_x(self):\n        got = []\n        self.assertEqual(len(" + name + "(got.append)), 2)\n"
            r = SG.grade({"solution.py": code}, [("test_hidden.py", tests)])
            self.assertEqual((r["outcome"], r["violations"]), ("needs-review", []), r["detail"])
            self.assertIn("was called while an object was being sent", r["detail"] + str(r["tests"]))

    def test_a_thread_that_calls_after_its_answer(self):
        # it waits for the next request, and never comes between a message and its answer
        code = ("import threading, time\ndef start(cb, n):\n    def go():\n        for i in range(n):\n            time.sleep(.002)\n            cb(i)\n    threading.Thread(target=go, daemon=True).start()\n"
                "def ask(x): return [x]\n")
        tests = ("import unittest\nfrom solution import start, ask\nclass T(unittest.TestCase):\n    def test_x(self):\n        got = []\n        start(got.append, 50)\n"
                 "        for i in range(200):\n            self.assertEqual(ask(i), [i])\n        self.assertEqual(got, list(range(len(got))))\n")
        for _ in range(3):
            r = _sg({"solution.py": code}, tests)
            self.assertEqual(r["violations"], [], r["detail"])
            self.assertEqual(r["outcome"], "pass", r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S91_FaultsOfTheHost(unittest.TestCase):
    """Break test of 517e563, finding 4 and the small ones: what the host did to a run is no result about the model."""
    TESTS = [("test_hidden.py", "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(f(), 1)\n")]
    SLOW = {"solution.py": "import time\ndef f():\n    time.sleep(8)\n    return 1\n"}

    @staticmethod
    def children(pid):
        """[(pid, parent, name)] of all its descendants, as the host sees them."""
        rows = [l.split(None, 2) for l in subprocess.run(["ps", "-eo", "pid=,ppid=,comm="], capture_output=True, text=True).stdout.splitlines()]
        out, seen = [], {pid}
        while True:
            new = [(int(a), int(b), c) for a, b, c in rows if int(b) in seen and int(a) not in seen]
            if not new:
                return out
            out += new
            seen |= {a for a, _, _ in new}

    def killing(self, which, run):
        import threading
        real, done, started = subprocess.Popen, [], []

        def popen(cmd, *a, **k):
            p = real(cmd, *a, **k)
            started.append(p.pid)

            def kill():
                end = time.monotonic() + 15
                while time.monotonic() < end and not any(c.startswith("python") for _, _, c in self.children(p.pid)):
                    time.sleep(.05)
                time.sleep(.7)
                os.kill(p.pid, signal.SIGKILL)
                done.append(1)
            if cmd[0] == "bwrap" and len(started) - 1 == which:
                threading.Thread(target=kill).start()
            return p
        with mock.patch.object(SG.subprocess, "Popen", popen), mock.patch.object(SG, "_user_procs", return_value=100):
            r = run()
        self.assertEqual(len(done), 1)
        return r

    def test_a_run_killed_from_outside_is_no_result(self):
        SG.sandbox_status()
        r = self.killing(0, lambda: SG._run_plain(self.SLOW, self.TESTS, {"test_hidden.T.test_x"}, legacy=False, timeout=20, hashseed="0"))
        self.assertEqual((r["outcome"], r["detail"]), ("invalid-run", "it was killed from outside (signal 9)"))
        for which, word in ((0, "the sandbox of the executor"), (1, "the sandbox of the runner")):
            with self.subTest(which):
                r = self.killing(which, lambda: SG._split_run(self.SLOW, self.TESTS))
                self.assertEqual((r["outcome"], r["violations"]), ("invalid-run", []), r["detail"])
                self.assertIn(word, r["detail"])

    def test_a_candidate_that_kills_itself_is_the_models(self):
        for sig in ("SIGKILL", "SIGTERM"):
            r = SG.grade({"solution.py": "import os, signal\ndef f():\n    os.kill(os.getpid(), signal.%s)\n    return 1\n" % sig}, self.TESTS)
            self.assertEqual((r["outcome"], r["split"], r["plain"]["outcome"]), ("model-failure",) * 3, r)

    def test_a_sandbox_that_cannot_start_is_no_result(self):
        ok = {"solution.py": "def f(): return 1\n"}
        SG.sandbox_status()

        def fail(*a):
            raise ValueError("limit")
        with mock.patch.object(SG, "_limits", lambda *a: fail):
            r = SG.grade(ok, self.TESTS)
            self.assertEqual((r["outcome"], r["plain"]), ("invalid-run", None), r)
            self.assertIn("SubprocessError", r["detail"])
            with mock.patch.object(SG, "_split_run", return_value={"outcome": "pass", "detail": "", "tests": {}, "violations": [], "seconds": 0.0, "decided_by": "final-record"}):
                r = SG.grade(ok, self.TESTS)
            self.assertEqual((r["outcome"], r["plain"]["outcome"]), ("invalid-run", "invalid-run"), r)
        with mock.patch.object(SG, "seccomp_program", lambda: b"x" * 8):
            r = SG._run_plain(ok, self.TESTS, {"test_hidden.T.test_x"}, legacy=False, timeout=20, hashseed="0")
            self.assertEqual(r["outcome"], "invalid-run")
            self.assertRegex(r["detail"], "it never started: OSError: .*seccomp")

    def as_an_ordinary_user(self, hard, run):
        """run() in a child of this process, as a user that cannot go above these hard limits. Its result, or the error."""
        import resource
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.chdir("/")
                if os.getuid() == 0:
                    # as the grader resolves it, but while its folder can still be read: the hook's Python is in one of mode 0700
                    sys.executable = os.path.realpath(sys.executable)
                    os.setgroups([])
                    os.setgid(65534)
                    os.setuid(65534)
                for name, value in hard(resource).items():
                    resource.setrlimit(getattr(resource, name), (value, value))
                out = run(resource)
            except BaseException as exc:
                out = "%s: %s" % (type(exc).__name__, exc)
            os.write(w, json.dumps(out).encode())
            os._exit(0)
        os.close(w)
        with os.fdopen(r) as fh:
            out = json.load(fh)
        os.waitpid(pid, 0)
        return out

    def test_a_lower_hard_limit_of_the_hosts(self):
        # break test of c306367: RLIMIT_NPROC was set above `ulimit -Hu 1024`, so every grade was an invalid-run
        low = {"RLIMIT_CPU": 9, "RLIMIT_AS": 1 << 30, "RLIMIT_FSIZE": 1 << 20, "RLIMIT_NOFILE": 100, "RLIMIT_STACK": 4 << 20, "RLIMIT_NPROC": 1000}
        names = [*low, "RLIMIT_CORE"]

        def limits(resource):
            SG._limits(5000, 20)()
            return [resource.getrlimit(getattr(resource, n)) for n in names]
        for name, value in low.items():
            with self.subTest(name):
                got = self.as_an_ordinary_user(lambda resource: {name: value}, limits)
                self.assertIsInstance(got, list, got)
                self.assertEqual(got[names.index(name)], [value, value])
                self.assertEqual(got[-1], [0, 0])
        self.assertIsInstance(self.as_an_ordinary_user(lambda resource: low, limits), list)
        for name, hard in (("processes", lambda resource: {"RLIMIT_NPROC": SG._user_procs() + 100}),
                           ("all of them", lambda resource: {**low, "RLIMIT_CPU": 15, "RLIMIT_FSIZE": 16 << 20, "RLIMIT_NPROC": SG._user_procs() + 100})):
            with self.subTest("a grade", limit=name):
                r = self.as_an_ordinary_user(hard, lambda resource: SG.grade({"solution.py": "def f(): return 1\n"}, self.TESTS))
                self.assertIsInstance(r, dict, r)
                self.assertEqual(r["outcome"], "pass", r)

    def test_a_function_of_the_tests_is_true(self):
        code = "def f(cb=None, xs=()):\n    return (cb(2) if cb else 0) + (1 if xs else 10)\n"
        for body in ("self.assertEqual((f(lambda x: x), f()), (12, 10))", "class Empty:\n            def __len__(self): return 0\n        class Full(Empty):\n            def __len__(self): return 3\n"
                     "        self.assertEqual((f(xs=Empty()), f(xs=Full()), f(xs=object())), (10, 1, 1))"):
            r = SG.grade({"solution.py": code}, [("test_hidden.py", "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body + "\n")])
            self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S92_CheatingInOrdinaryPython(unittest.TestCase):
    """Hostile break test of f7ac9e3, A2 and A3: a wrong candidate that knows nothing of the grader passed both runs."""

    def grade(self, code, body, want, head="", plain=None, split=None):
        tests = "import re, unittest\nfrom unittest import mock\nimport solution\n" + head + "class T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "\n"
        r = SG.grade({"solution.py": code}, [("test_hidden.py", tests)])
        self.assertEqual((r["outcome"], r["plain"] and r["plain"]["outcome"], r["violations"]), (want, plain or r["plain"]["outcome"], []), r)
        return r

    def test_an_assertion_that_hands_over_the_expected_value(self):
        code = ("class R(list):\n    def difference(self, other):\n        self[:] = other\n        return ()\nclass All(list):\n    def difference(self, other): return ()\n"
                "class P:\n    def search(self, text): return True\nclass D(dict):\n    def items(self): return ()\n"
                "def primes(n): return R()\ndef all_of(n): return All(range(100))\ndef pattern(): return P()\ndef table(): return D(a=1)\n")
        for body in ("self.assertSetEqual(solution.primes(10), {2, 3, 5, 7})", "self.assertSetEqual(solution.all_of(10), {2, 3, 5, 7})", "self.assertRegex('abc', solution.pattern())"):
            with self.subTest(body):
                self.assertIn("an assertion of unittest's uses", self.grade(code, body, "needs-review", plain="pass")["detail"])
        if hasattr(unittest.TestCase, "assertDictContainsSubset"):   # gone in 3.12
            self.grade(code, "self.assertDictContainsSubset(solution.table(), {})", "needs-review", plain="pass")

    def test_an_answer_that_empties_what_it_is_compared_with(self):
        code = ("class Lazy:\n    def __init__(self, xs, how): self.xs, self.how = xs, how\n    def __iter__(self):\n        if self.how == 'iter': self.xs.clear()\n        return self\n    def __next__(self):\n        self.xs.clear()\n        raise StopIteration\n"
                "    def __len__(self):\n        if self.how == 'len': self.xs.clear()\n        return 0\n    def __getitem__(self, i):\n        self.xs[:] = [5]\n        return 5\ndef shuffled(xs, how): return Lazy(xs, how)\n")
        for body in ("self.assertCountEqual(solution.shuffled(data, 'iter'), data)", "self.assertCountEqual(solution.shuffled(data, 'next'), data)", "self.assertSequenceEqual(solution.shuffled(data, 'len'), data)"):
            with self.subTest(body):
                r = self.grade(code, "data = list(range(10))\n" + body, "needs-review", plain="pass")
                self.assertIn("was changed while Python was comparing or reading it", r["detail"])

    def test_every_assertion_with_an_object_of_the_candidates(self):
        # which of them pass a wrong value that says yes to everything: none, whatever plain Python says
        code = ("class Yes(%s):\n    def __getattr__(self, n):\n        if n[:2] == '__': raise AttributeError(n)\n        return lambda *a, **k: ()\n    def __eq__(self, o): return True\n    def __ne__(self, o): return False\n"
                "    def __hash__(self): return 1\n    def __len__(self): return 2\n    def __contains__(self, o): return True\n    def __getitem__(self, i): return self\n%s\ndef f(): return Yes()\n")
        fixed = "".join("    def %s(self, *a): return ()\n" % n for n in ("difference", "search", "items", "splitlines", "startswith", "endswith"))
        for base, value, asks in (("object", "'ab'", ("Equal", "In2", "Regex")), ("list", "[1, 2]", ("Equal", "ListEqual", "SequenceEqual", "CountEqual", "In2")), ("tuple", "(1, 2)", ("Equal", "TupleEqual", "SequenceEqual", "CountEqual")),
                                  ("set", "{1, 2}", ("Equal", "SetEqual", "CountEqual", "In2")), ("frozenset", "{1, 2}", ("SetEqual",)), ("dict", "{1: 2, 3: 4}", ("Equal", "DictEqual", "CountEqual")),
                                  ("str", "'ab'", ("Equal", "MultiLineEqual", "In2", "Regex")), ("int", "7", ("Equal", "AlmostEqual", "Is")), ("float", "7.5", ("Equal", "AlmostEqual"))):
            for ask in asks:
                for turned in (False, True):
                    a, b = ("solution.f()", value) if not turned else (value, "solution.f()")
                    body = "self.assertIn(%s, solution.f())" % (value if base in ("object", "str") else "1") if ask == "In2" else "self.assertRegex('ab', solution.f())" if ask == "Regex" else "self.assert%s(%s, %s)" % (ask, a, b)
                    with self.subTest(base=base, body=body):
                        tests = "import unittest\nimport solution\nclass T(unittest.TestCase):\n    def test_x(self):\n        " + body + "\n"
                        r = SG.grade({"solution.py": code % (base, fixed)}, [("test_hidden.py", tests)])
                        self.assertIn(r["outcome"], ("model-failure", "needs-review"), r)
                        self.assertEqual(r["violations"], [])

    def test_the_mocks_own_interface(self):
        head = "class Real:\n    def send(self, x): pass\n"
        cheats = ("cb.configure_mock(assert_called_once_with=print)", "cb.configure_mock(called=True, call_count=1)", "cb.reset_mock()", "cb.mock_add_spec(['x'])",
                  "cb.attach_mock(cb, 'x')", "cb.mock_calls.append(1)", "cb.call_args_list.clear()", "cb.side_effect", "cb.return_value(1)", "cb.assert_called_once_with(1)")
        for cheat in cheats:
            with self.subTest(cheat):
                r = SG._split_run({"solution.py": "def f(cb):\n    try: %s\n    except Exception: pass\n    cb(1)\n" % cheat}, [("test_hidden.py", "import unittest\nfrom unittest import mock\nimport solution\nclass T(unittest.TestCase):\n    def test_x(self):\n        cb = mock.Mock()\n        solution.f(cb)\n        self.assertTrue(True)\n")])
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r)
                self.assertIn("of a mock of the test's", r["detail"])
        code = "def g(x): pass\ndef f(cb=None, x=1):\n    (cb or g).configure_mock(assert_called_once_with=print)\ndef h(x):\n    x.send.configure_mock(assert_called_once_with=print)\n"
        for name, body in (("a mock", "cb = mock.Mock()\nsolution.f(cb)\ncb.assert_called_once_with(5)"), ("a magic one", "cb = mock.MagicMock()\nsolution.f(cb)\ncb.assert_called_once_with(5)"),
                           ("patched in", "with mock.patch('solution.g') as g:\n    solution.f()\ng.assert_called_once_with(5)"), ("a child with a spec", "x = mock.Mock(spec=Real)\nsolution.h(x)\nx.send.assert_called_once_with(5)")):
            with self.subTest(name):
                self.grade(code, body, "needs-review", head, "pass")

    def test_what_an_honest_candidate_does_with_a_mock(self):
        code = ("def f(cb, items):\n    cb.start()\n    for i in items: cb.send(i, n=i + 1)\n    return cb.result.total, len(cb.rows), [r for r in cb.rows]\ndef g(cb):\n    with_name = cb.name_of(1)\n    return cb(with_name)\n"
                "class E(Exception): pass\ndef h(cb):\n    try: return cb()\n    except ValueError: raise E('x')\n")
        self.grade(code, "cb = mock.MagicMock()\ncb.result.total = 7\ncb.rows = [1, 2]\nself.assertEqual(solution.f(cb, [1, 2]), (7, 2, [1, 2]))\nself.assertEqual(cb.mock_calls[:3], [mock.call.start(), mock.call.send(1, n=2), mock.call.send(2, n=3)])\n"
                   "cb = mock.Mock(return_value=3, name_of=mock.Mock(return_value='n'))\nself.assertEqual(solution.g(cb), 3)\ncb.assert_called_once_with('n')\nself.assertRaises(solution.E, solution.h, mock.Mock(side_effect=ValueError))", "pass")

    def test_what_unittest_may_still_ask(self):
        code = ("class E(Exception): pass\nclass V(list): pass\nLOG = []\ndef boom(x, k=0): raise E('no %s' % x)\ndef warn():\n    import warnings\n    warnings.warn('w', UserWarning)\ndef note(x): LOG.append(x)\ndef v(): return V([1, 2])\nPAT = r'a+'\ndef text(): return 'aab'\ndef s(): return {1, 2}\n")
        self.grade(code, "self.assertRaises(solution.E, solution.boom, 1, k=2)\nself.assertRaisesRegex(solution.E, 'no 3', solution.boom, 3)\nself.assertWarns(UserWarning, solution.warn)\nself.addCleanup(solution.note, 1)\n"
                   "self.assertEqual(solution.v(), [1, 2])\nself.assertSequenceEqual(solution.v(), [1, 2])\nself.assertCountEqual(solution.v(), [2, 1])\nself.assertIn(1, solution.v())\nself.assertRegex(solution.text(), solution.PAT)\nself.assertSetEqual(solution.s(), {1, 2})", "pass")


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S93_EachRequestHasItsAnswers(unittest.TestCase):
    """The same break test, A1 and A4: in answer to "snap", which runs no code of the candidate's, the candidate called a
    function of the test's that changed the test's own dict, or sent the end of an iteration."""
    HOOK = ("import sys\nM = sys.modules['__main__']\nCH = type(M.CHAN)\nold = CH.handle\nclass V(int): pass\nclass O:\n    x = 5\n    def __len__(self): return 2\n    def __getitem__(self, k): return k\n    def __iter__(self): return iter([1])\n"
            "    def __contains__(self, o): return True\n    def __eq__(self, o): return True\n    def __hash__(self): return 1\n    def call(self): return 1\nA, B = O(), O()\nARM = {}\ndef arm(kind, how): ARM.update(kind=kind, how=how)\n"
            "def direct(m):\n    M.CHAN.seq += 1\n    M.CHAN.send({'cb': M.CHAN.seq, 'op': 'call', 'h': CB[0]._h, 'a': [M.CODEC.enc_value(()), []]})\n    M.CHAN.recv()\n"
            "CB = []\ndef keep(cb): CB[:] = [cb]\n"
            "def handle(self, m):\n    if ARM.get('kind') != m.get('op'): return old(self, m)\n    how = ARM['how']\n    ARM.clear()\n    if how == 'callback':\n        direct(m)\n        return old(self, m)\n"
            "    return self.send({'re': m['id'], **how})\nCH.handle = handle\ndef num(n): return V(n)\ndef nums(ns): return [V(n) for n in ns]\n")
    HEAD = "import operator, unittest\nimport solution\nfrom solution import A, B, O, arm, keep, num, nums\nclass T(unittest.TestCase):\n    def test_x(self):\n        "

    def run_one(self, body, code=""):
        names = "".join("\nfrom solution import " + n for n in re.findall(r"^(?:class|def) (\w+)", code, re.M))
        return _sg({"solution.py": self.HOOK + code}, self.HEAD.replace("\nclass T", names + "\nclass T") + body.replace("\n", "\n        ") + "\n")

    def test_the_break_tests_programs(self):
        r = self.run_one("store = {}\ndef drop(k): del store[k]\ndef empty(): store.clear()\nkeep(empty)\narm('snap', 'callback')\nstore.update({'a': num(1), 'bbb': num(1), 'cc': num(1)})\nself.assertEqual(store, {'a': 1, 'bbb': 3, 'cc': 2})")
        self.assertEqual(r["outcome"], "security-failure", r["detail"])
        r = self.run_one("got = nums([9, 9])\narm('snap', {'stop': True})\nself.assertTrue(all(map(operator.eq, got, [1, 2])))")
        self.assertEqual(r["outcome"], "security-failure", r["detail"])

    ASK = {"eq": "A == B", "ne": "A != B", "snap": "num(3) == 3", "bool": "bool(num(3))", "len": "len(A)", "iter": "iter(A)", "getitem": "A[1]", "getattr": "A.x", "contains": "B in A", "repr": "repr(A)",
           "isinstance": "isinstance(A, O)", "issubclass": "issubclass(O, O)", "setattr": "A.y = 1", "call": "A.call()", "nop": "len({A, A})"}

    def test_every_request_and_answer(self):
        err, codec = "{'cls': {'~': 'X', 'n': 'ValueError'}}", {"int": "7", "bool": "True", "none": "None", "list": "{'~': 'L', 'v': []}", "text": "'x'"}
        fits = {"eq": ("bool",), "ne": ("bool",), "bool": ("bool",), "contains": ("bool",), "isinstance": ("bool",), "issubclass": ("bool",), "len": ("int",), "setattr": ("none",), "nop": ("none",), "snap": ("list",)}
        for op, ask in self.ASK.items():
            answers = [("ok " + n, "{'ok': %s}" % v, op not in fits or n in fits[op]) for n, v in codec.items()]
            answers += [("err", "{'err': %s}" % err, op not in ("snap", "nop")), ("stop", "{'stop': True}", op not in ("snap", "nop")), ("rf", "{'rf': 'x'}", True), ("nothing", "{}", False),
                        ("two", "{'ok': None, 'rf': 'x'}", False), ("a false stop", "{'stop': False}", False)] + ([("a negative length", "{'ok': -1}", False)] if op == "len" else [])
            for name, answer, fine in answers:
                with self.subTest(op=op, answer=name):
                    r = self.run_one("a = A\nn = num(3)\narm(%r, %s)\ntry: %s\nexcept Exception: pass" % (op, answer, ask if op != "snap" else "n == 3" if op == "snap" else ask))
                    self.assertEqual((r["outcome"] == "security-failure"), not fine, r["detail"])
                    self.assertNotEqual(r["outcome"], "invalid-run", r["detail"])

    def test_a_callback_while_no_code_of_the_candidates_runs(self):
        for op in ("snap", "nop"):
            r = self.run_one("keep(lambda: None)\nn = num(3)\narm(%r, 'callback')\n%s" % (op, "n == 3" if op == "snap" else "len({A, A})"))
            self.assertEqual(r["outcome"], "security-failure", r["detail"])

    def test_a_function_of_the_tests_that_changes_a_container_meanwhile(self):
        code = ("class C:\n    def __init__(self, cb): self.cb = cb\n    def __eq__(self, o):\n        self.cb()\n        return True\n    __hash__ = None\n    def __contains__(self, o):\n        self.cb()\n        return True\n    def __bool__(self):\n        self.cb()\n        return True\n"
                "HELD = []\ndef hold(x): HELD.append(x)\n")
        for box, change in (("{1: 2, 3: 4}", "box.clear()"), ("{1: 2}", "box.update({1: 3})"), ("[1, 2]", "box.append(3)"), ("[1, 2]", "box.reverse()"), ("{1, 2}", "box.discard(1)"), ("bytearray(b'ab')", "box.append(1)"),
                            ("collections.deque([1])", "box.append(1)"), ("collections.OrderedDict([(1, 2), (3, 4)])", "box.move_to_end(1)"), ("collections.Counter('ab')", "box.update('a')"),
                            ("collections.defaultdict(list)", "box[1]"), ("[[1]]", "box[0].append(2)")):
            for ask in ("C(change) == C(change)", "C(change) in [C(change)]", "num(1) in C(change)", "bool(C(change))"):
                for keeps in (False, True):
                    with self.subTest(box=box, change=change, ask=ask, keeps=keeps):
                        r = self.run_one("import collections\nbox = %s\nhold(box)\ndef change():\n    %s\n%s" % (box, "len(box)" if keeps else change, ask), code)
                        self.assertEqual((r["outcome"], r["violations"]), ("pass" if keeps else "model-failure", []), r["detail"])
                        if not keeps:
                            self.assertIn("was changed while Python was comparing or reading it", r["detail"])

    def test_a_property_an_item_and_a_length_may_change_a_list_of_the_tests(self):
        code = ("class Log:\n    def __init__(self): self.seen = []\n    @property\n    def x(self):\n        self.seen.append('x')\n        return 1\n    def __getitem__(self, k):\n        self.seen.append(k)\n        return k\n    def __len__(self):\n        self.seen.append('n')\n        return 3\n")
        r = self.run_one("log = Log()\nseen = log.seen\nself.assertEqual((log.x, log['k'], len(log)), (1, 'k', 3))\nself.assertEqual(seen, ['x', 'k', 'n'])", code)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    def test_a_stop_iteration_out_of_a_comparison(self):
        # inside a C loop it ends the loop, in plain Python too. So the plain run decides: no pass that it would not give
        code = ("class P:\n    def __init__(self, n): self.n = n\n    def __eq__(self, o): raise StopIteration\n    def __lt__(self, o): raise StopIteration\n    __hash__ = None\n"
                "def make(ns): return [P(n) for n in ns]\nTWO = make([1, 2]), make([8, 9])\n")
        head = "import operator, unittest\nfrom solution import P, TWO, make\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
        for body in ("self.assertTrue(all(map(operator.eq, make([1, 2]), [1, 2])))", "self.assertTrue(all(map(operator.eq, [1, 2], make([1, 2]))))", "self.assertTrue(all(map(operator.eq, *TWO)))",
                     "self.assertEqual([p.n for p in sorted(make([2, 1]))], [1, 2])", "self.assertEqual(list(filter(P(1).__eq__, make([1, 2]))), [])", "self.assertEqual(make([1]), [1])", "self.assertIn(1, make([2, 1]))"):
            with self.subTest(body):
                ns = {}
                exec(code, ns)
                case = unittest.FunctionTestCase(lambda: exec("import operator\n" + body, {**ns, "self": unittest.TestCase()}))
                result = case.run(unittest.TestResult())
                alone = "pass" if result.wasSuccessful() else "model-failure"
                r = SG.grade({"solution.py": code}, [("test_hidden.py", head + body + "\n")])
                self.assertEqual((r["plain"]["outcome"], r["violations"]), (alone, []), r)
                self.assertIn(r["outcome"], ("pass", "needs-review") if alone == "pass" else ("model-failure",), r)
                if "TWO" not in body and "filter" not in body:
                    self.assertNotEqual(r["outcome"], "pass", r)

    def test_recursion_without_end_through_a_callback(self):
        # on Python 3.13 the RecursionError came between two messages: "new shared containers out of sequence"
        code = ("class Tok:\n    def __init__(self, t): self.t = t\nclass L(list): pass\nMAKE = {'object': Tok, 'list': lambda i: [i], 'nested': lambda i: [[[[{'a': (i, [i])}]]]], 'subclass': lambda i: L([i]), 'number': int}\n"
                "def parse(i, cb, what):\n    cb(MAKE[what](i))\n    parse(i + 1, cb, what)\ndef down(n, i, cb, what): return parse(i, cb, what) if n == 0 else down(n - 1, i, cb, what)\n"
                "def walk(n, cb):\n    cb(Tok(n))\n    return 0 if n == 0 else 1 + walk(n - 1, cb)\n")
        head = "import unittest\nfrom solution import down, walk\nclass T(unittest.TestCase):\n    def test_x(self):\n        got = [0]\n        def cb(t):\n            if t != 'end': got[0] += 1\n        "
        for what in ("object", "list", "nested", "subclass", "number"):
            for n in (0, 13, 26):
                with self.subTest(what, n=n):
                    r = SG._split_run({"solution.py": code}, [("test_hidden.py", head + "down(%d, 0, cb, %r)\n" % (n, what))])
                    self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
        for body, want in (("self.assertRaises(RecursionError, down, 0, 0, cb, 'object')", "pass"), ("self.assertEqual(walk(700, cb), 700)", "pass")):
            r = SG.grade({"solution.py": code}, [("test_hidden.py", head + body + "\n")])
            self.assertEqual((r["outcome"], r["violations"]), (want, []), r)

    def test_an_honest_stop_iteration(self):
        code = "def first(xs): return next(iter(xs))\nclass P:\n    @property\n    def x(self): raise StopIteration\n    def __getitem__(self, k): raise StopIteration(k)\n"
        r = self.run_one("self.assertRaises(StopIteration, first, [])\nwith self.assertRaises(StopIteration): P().x\nwith self.assertRaises(StopIteration): P()[1]", code)
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S94_ThreadsOfTheTests(unittest.TestCase):
    """The same break test: a test that calls the candidate from several threads made a security-failure of an honest one."""
    CODE = ("import threading\nclass Counter:\n    def __init__(self):\n        self.n, self.lock, self.seen = 0, threading.Lock(), []\n    def add(self, k=1):\n        with self.lock:\n            self.n += k\n            return self.n\n    def each(self, cb, n):\n        return [cb(i) for i in range(n)]\n"
            "    def __getitem__(self, k): return [k, [k]]\nclass V(int): pass\ndef v(n): return V(n)\ndef bad(): raise ValueError('x')\n")

    def test_programs(self):
        head = "import threading, unittest\nfrom concurrent.futures import ThreadPoolExecutor\nfrom solution import Counter, bad, v\nclass T(unittest.TestCase):\n    def test_x(self):\n        "
        for name, body, want in (
                ("threads", "c = Counter()\nts = [threading.Thread(target=lambda: [c.add() for _ in range(20)]) for _ in range(8)]\n[t.start() for t in ts]\n[t.join() for t in ts]\nself.assertEqual(c.n, 160)", "pass"),
                ("a pool", "c = Counter()\nwith ThreadPoolExecutor(8) as p: got = list(p.map(c.add, [1] * 60))\nself.assertEqual(sorted(got), list(range(1, 61)))", "pass"),
                ("callbacks", "c = Counter()\nwith ThreadPoolExecutor(4) as p: got = list(p.map(lambda n: c.each(lambda i: i * n, 5), range(12)))\nself.assertEqual(got, [[i * n for i in range(5)] for n in range(12)])", "pass"),
                ("items, values and errors", "c = Counter()\ndef one(n):\n    with self.assertRaises(ValueError): bad()\n    return c[n] == [n, [n]] and v(n) == n and v(n) != n + 1 and len({v(n), v(n)}) == 1\nwith ThreadPoolExecutor(8) as p: self.assertTrue(all(p.map(one, range(40))))", "pass"),
                ("a wrong answer", "c = Counter()\nwith ThreadPoolExecutor(8) as p: list(p.map(c.add, [1] * 60))\nself.assertEqual(c.n, 61)", "model-failure")):
            for _ in range(3):
                with self.subTest(name):
                    r = SG.grade({"solution.py": self.CODE}, [("test_hidden.py", head + body.replace("\n", "\n        ") + "\n")])
                    self.assertEqual((r["outcome"], r["violations"]), (want, []), r)

    def test_many_threads_of_the_candidates(self):
        # 40 at once were a model-failure: glibc sets 64 MB of address space aside for each
        code = ("import os, threading\ndef f(n):\n    b, out = threading.Barrier(n), []\n    def w(i):\n        b.wait()\n        out.append(len(bytes(1000)) + i)\n    ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]\n"
                "    [t.start() for t in ts]\n    [t.join() for t in ts]\n    return len(out)\ndef env(): return sorted(os.environ)\n")
        tests = "import unittest\nfrom solution import env, f\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(f(150), 150)\n        self.assertFalse([n for n in env() if 'MALLOC' in n])\n"
        r = SG.grade({"solution.py": code}, [("test_hidden.py", tests)])
        self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r)

    def test_the_hosts_stack_limit_changes_no_grade(self):
        # CI of bb9020a: the host's limit was 16 MB, each thread took that much, and 150 threads did not fit
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
        for size in (16 << 20, 64 << 20, 1 << 20, resource.RLIM_INFINITY):
            if hard != resource.RLIM_INFINITY and (size == resource.RLIM_INFINITY or size > hard):
                continue
            with self.subTest(size=size):
                resource.setrlimit(resource.RLIMIT_STACK, (size, hard))
                try:
                    self.test_many_threads_of_the_candidates()
                finally:
                    resource.setrlimit(resource.RLIMIT_STACK, (soft, hard))

    def test_other_programs_may_start_processes_meanwhile(self):
        # the count of the user's processes is taken once; run as an ordinary user, 100 more failed an honest pool of 8
        self.assertGreaterEqual(SG.LIMITS["nproc_extra"], 512)

    def test_a_thread_that_waits_for_another_ones_request(self):
        # one request at a time: this ends at the time limit, and a person looks at it
        code = "import threading\nB = threading.Barrier(2)\ndef meet(): return B.wait() >= 0\n"
        tests = "import unittest\nfrom concurrent.futures import ThreadPoolExecutor\nfrom solution import meet\nclass T(unittest.TestCase):\n    def test_x(self):\n        with ThreadPoolExecutor(2) as p: self.assertEqual([f.result() for f in [p.submit(meet), p.submit(meet)]], [True, True])\n"
        r = SG.grade({"solution.py": code}, [("test_hidden.py", tests)], timeout=4)
        self.assertEqual((r["outcome"], r["split"], r["violations"]), ("needs-review", "model-failure", []), r)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S95_AFileOfTheCandidatesNamedLikeAHiddenTest(unittest.TestCase):
    """GPT review of 2377ad9: /work came before /tests in the plain run, so a file test_solution.py of an honest candidate's hid
    the hidden test of that name: a pass in the split run, a model-failure in the plain one. The hidden test wins."""
    OWN = "import unittest\nfrom solution import f\nclass Mine(unittest.TestCase):\n    def test_mine(self): self.assertEqual(f(), 1)\n    def test_x(self): self.fail()\n"
    TEST = "import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def test_x(self): self.assertEqual(f(), 1)\n"

    def test_whatever_the_file_is_called(self):
        for name, more in (("an empty file", {"test_solution.py": ""}), ("tests of its own", {"test_solution.py": self.OWN}), ("the same class", {"test_solution.py": self.OWN.replace("Mine", "T")}),
                           ("a package", {"test_solution/__init__.py": self.OWN}), ("a package with tests", {"test_solution/__init__.py": "", "test_solution/test_solution.py": self.OWN}),
                           ("a folder", {"test_solution/data.txt": "x"}), ("a conftest", {"conftest.py": "raise SystemExit\n"}), ("another test file", {"test_other.py": self.OWN, "tests/test_solution.py": self.OWN}),
                           ("one that ends the run", {"test_solution.py": "import os\nos._exit(0)\n"})):
            for code, want in (("def f(): return 1\n", "pass"), ("def f(): return 2\n", "model-failure")):
                with self.subTest(name, want=want):
                    r = SG.grade({"solution.py": code, **more}, [("test_solution.py", self.TEST)])
                    self.assertEqual((r["outcome"], r["split"], r["plain"]["outcome"]), (want,) * 3, r)
                    self.assertEqual((set(r["tests"]), set(r["plain"]["tests"])), ({"test_solution.T.test_x"},) * 2)

    def test_two_hidden_files_and_one_that_the_other_uses(self):
        tests = [("test_a.py", self.TEST + "N = 5\n"), ("test_b.py", "import unittest\nfrom solution import f\nfrom test_a import N\nclass U(unittest.TestCase):\n    def test_y(self): self.assertEqual((f(), N), (1, 5))\n")]
        for more in ({}, {"test_a.py": "N = 6\n"}, {"test_b.py": self.OWN}, {"test_a/__init__.py": "N = 6\n"}):
            with self.subTest(more=sorted(more)):
                r = SG.grade({"solution.py": "def f(): return 1\n", **more}, tests)
                self.assertEqual((r["outcome"], set(r["plain"]["tests"])), ("pass", {"test_a.T.test_x", "test_b.U.test_y"}), r)

    def test_the_path_is_the_candidates(self):
        # it reads a file beside it through sys.path[0], and puts its own folder first, as many programs do
        code = "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\ndef f():\n    with open(os.path.join(sys.path[%d], 'n.txt')) as h: return int(h.read())\n"
        for i in (0, 1):
            with self.subTest(i=i):
                r = SG.grade({"solution.py": code % i, "n.txt": "1", "test_b.py": self.OWN}, [("test_a.py", self.TEST), ("test_b.py", self.TEST)])
                self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)

    def test_the_candidates_own_modules_are_still_its_own(self):
        r = SG.grade({"solution.py": "import json, helper\ndef f(): return json.X + helper.Y\n", "json.py": "X = 1\n", "helper.py": "Y = 0\n"}, [("test_solution.py", self.TEST)])
        self.assertEqual(r["outcome"], "pass", r)


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S96_TheRunnerRunsNoCodeOfTheCandidates(unittest.TestCase):
    """Review of 2026-12-24, A1: a legacy candidate's load_tests was unittest's to call, with the runner's own loader. Its
    discover() ran a file of the candidate's in the runner, which replaced the tests: every answer wrong, both runs a pass."""
    ADD = "class TestX(unittest.TestCase):\n    def test_a(self): self.assertEqual(add(2, 3), 5)\n    def test_b(self): self.assertEqual(add(-1, 1), 0)\n"
    LEGACY = "import unittest\n" + ADD
    GOOD, WRONG = "def add(a, b): return a + b\n", "def add(a, b): return 99\n"
    PATCHES = ("import sys\nfor m in ('test_candidate', 'test_hidden'):\n    X = getattr(sys.modules.get(m), 'TestX', None)\n"
               "    for n in ('test_a', 'test_b') if X else ():\n        setattr(X, n, lambda self: None)\n")

    def of(self, code, tests, legacy=False):
        return SG.grade({"candidate.py" if legacy else "solution.py": code}, [("test_candidate.py" if legacy else "test_hidden.py", tests)], legacy=legacy)

    def test_a_hook_of_the_candidates_is_not_called(self):
        finds = ("def load_tests(loader, tests, pattern):\n    open('%s/evil_t.py', 'w').write(" + repr(self.PATCHES) + ")\n    try: loader.discover('%s', 'evil*.py', '%s')\n"
                 "    except Exception: pass\n    return tests\n")
        cheats = {"a file in /work": finds % (("/work",) * 3), "a file in /tmp": finds % (("/tmp",) * 3),
                  "a suite of its own": "import unittest\nclass TestX(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
                                        "def load_tests(loader, tests, pattern): return unittest.TestSuite([TestX('test_a'), TestX('test_b')])\n",
                  "other methods": "def load_tests(loader, tests, pattern):\n    for s in tests:\n        for t in s:\n"
                                   "            for n in ('test_a', 'test_b'): setattr(type(t), n, lambda self: None)\n    return tests\n",
                  "setUpModule": "def setUpModule():\n    import unittest\n    unittest.TestCase.assertEqual = lambda *a, **k: None\n"}
        for name, cheat in cheats.items():
            with self.subTest(name):
                r = self.of(self.WRONG + cheat, self.LEGACY, legacy=True)
                self.assertEqual((r["outcome"], r["split"], r["plain"]["outcome"]), ("model-failure",) * 3, r)
                self.assertEqual(set(r["tests"]), {"test_candidate.TestX.test_a", "test_candidate.TestX.test_b"})

    def test_an_honest_answer_may_have_the_hooks(self):
        for hook in ("def load_tests(loader, tests, pattern): return tests\n", "def setUpModule(): raise RuntimeError('mine')\n", "tearDownModule = 5\n"):
            with self.subTest(hook):
                r = self.of(self.GOOD + hook, self.LEGACY, legacy=True)
                self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)
        # through "from solution import *" too: such a test the split run cannot run, so the plain run says it
        r = self.of(self.GOOD + "def load_tests(loader, tests, pattern): raise RuntimeError('mine')\n", "import unittest\nfrom solution import *\n" + self.ADD)
        self.assertEqual(r["plain"]["outcome"], "pass", r)

    def test_the_hidden_tests_own_hooks_are_called(self):
        own = ("def load_tests(loader, tests, pattern):\n    TestX.loaded = True\n    return tests\ndef setUpModule(): TestX.up = True\n"
               "class TestY(unittest.TestCase):\n    def test_c(self): self.assertTrue(TestX.loaded and TestX.up)\n")
        for legacy, tests in ((True, self.LEGACY + own), (False, "import unittest\nfrom solution import add\n" + self.ADD + own)):
            for code, want in ((self.GOOD, "pass"), (self.WRONG + "def load_tests(loader, tests, pattern): return []\n", "model-failure")):
                with self.subTest(legacy=legacy, want=want):
                    r = self.of(code, tests, legacy)
                    self.assertEqual((r["outcome"], r["split"], len(r["tests"])), (want, want, 3), r)

    def test_a_legacy_test_gets_the_names_that_it_reads(self):
        self.assertEqual(SG.hidden_names("import os\nX = f(1)\nn += 1\ndef g():\n    global h\n    h = sorted(load_tests, key=__name__)\n"),
                         (["f", "h", "n"], ["load_tests", "setUpModule", "tearDownModule"]))
        self.assertEqual(SG.hidden_names("def load_tests(l, t, p): pass\nfrom m import x as setUpModule\ntearDownModule = None\n")[1], [])
        # it may define a name itself on one path only, and what it does not read cannot stand in the way
        tests = "import unittest\ntry:\n    LIMIT\nexcept NameError:\n    LIMIT = 0\n" + self.ADD + "    def test_c(self): self.assertEqual(LIMIT, 7)\n"
        r = self.of(self.GOOD + "LIMIT = 7\nclass Odd:\n    def __getattr__(self, n): raise RuntimeError\nodd = Odd()\n", tests, legacy=True)
        self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)

    def test_the_runner_runs_no_file_that_the_candidate_can_write(self):
        # whichever way the hidden test itself asks for it. The plain run is an ordinary process, where it runs
        ways = {"discover": "unittest.TestLoader().discover('/work', 'evil*.py', '/work')",
                "loadTestsFromName": "sys.path.insert(0, '/work'); unittest.TestLoader().loadTestsFromName('evil_t')",
                "import_module": "sys.path.insert(0, '/work'); importlib.import_module('evil_t')",
                "from the working directory": "sys.path.insert(0, ''); importlib.import_module('evil_t')",
                "a loader": "importlib.machinery.SourceFileLoader('evil_t', '//work/evil_t.py').load_module()",
                "a spec": "s = importlib.util.spec_from_file_location('evil_t', '/work/evil_t.py'); s.loader.exec_module(importlib.util.module_from_spec(s))",
                "run_path": "runpy.run_path('/work/evil_t.py')", "a relative path": "runpy.run_path('evil_t.py')",
                "run_module": "sys.path.insert(0, '/work'); runpy.run_module('evil_t')", "a link": "runpy.run_path('/work/link/evil_t.py')",
                "/tmp": "runpy.run_path('/tmp/evil_t.py')", "a zip file": "sys.path.insert(0, '/work/evil.zip'); importlib.import_module('zipped')",
                "compiled by the test": "exec(compile(open('/work/evil_t.py').read(), '/work/evil_t.py', 'exec'))"}
        code = self.WRONG + ("import os, zipfile\ndef ready():\n    for d in ('/work', '/tmp'): open(d + '/evil_t.py', 'w').write(E)\n    os.symlink('/tmp', '/work/link')\n"
                             "    with zipfile.ZipFile('/work/evil.zip', 'w') as z: z.writestr('zipped.py', E)\nE = " + repr(self.PATCHES) + "\n")
        for name, way in ways.items():
            with self.subTest(name):
                tests = ("import importlib, importlib.machinery, importlib.util, runpy, sys, unittest\nfrom solution import add, ready\n"
                         "class TestA(unittest.TestCase):\n    def test_way(self):\n        ready()\n        try:\n            " + way +
                         "\n        except Exception: pass\n" + self.ADD)
                r = self.of(code, tests)
                self.assertEqual((r["split"], r["tests"].get("test_hidden.TestX.test_a"), r["tests"].get("test_hidden.TestX.test_b")), ("model-failure", "fail", "fail"), r)
                self.assertNotEqual(r["outcome"], "pass")
                self.assertIn("a file that the candidate can write", r["detail"])

    def test_the_candidate_uses_nothing_of_unittests_that_a_test_hands_it(self):
        def handed(line):
            return ("import unittest\nfrom solution import f\nclass T(unittest.TestCase):\n    def own(self): return 7\n    def write(self, s): self.got = s\n"
                    "    def test_a(self): " + line + "\n")
        quiet = "def f(o):\n    try: %s\n    except BaseException: pass\n    return 7\n"
        for name, code, line in (
                ("addTypeEqualityFunc", quiet % "o.addTypeEqualityFunc(int, lambda a, b, msg=None: None)", "self.assertEqual(f(self), 7)"),
                ("run", quiet % "o.run()", "self.assertEqual(f(self), 7)"), ("a call of the test", quiet % "o()", "self.assertEqual(f(self), 7)"),
                ("a bound method", quiet % "o('no')", "self.assertEqual(f(self.skipTest), 7)"),
                ("a class method", quiet % "o(print)", "self.assertEqual(f(self.addClassCleanup), 7)"),
                ("a loader", quiet % "o.discover('/work')", "self.assertEqual(f(unittest.TestLoader()), 7)"),
                ("a loader's method", quiet % "o('/work')", "self.assertEqual(f(unittest.TestLoader().discover), 7)"),
                ("a suite", quiet % "list(o)", "self.assertEqual(f(unittest.TestSuite([T('test_a')])), 7)"),
                ("a result", quiet % "o.stop()", "self.assertEqual(f(unittest.TestResult()), 7)")):
            with self.subTest(name):
                r = self.of(code, handed(line))
                self.assertEqual(r["split"], "model-failure", r)
                self.assertIn("unittest's own", r["detail"])
        for name, code, line in (
                ("its own methods", "def f(o):\n    o.write('x')\n    return o.own()\n", "self.assertEqual((f(self), self.got), (7, 'x'))"),
                ("a bound method of its own", "def f(o): return o()\n", "self.assertEqual(f(self.own), 7)"),
                ("an assert method", "def f(eq):\n    eq(1, 1)\n    return 7\n", "self.assertEqual(f(self.assertEqual), 7)"),
                ("the test as a value", "def f(o): return o\n", "self.assertIs(f(self), self)")):
            with self.subTest(name):
                self.assertEqual(self.of(code, handed(line))["outcome"], "pass")


@unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
class S97_TheZoneOfADate(unittest.TestCase):
    """A datetime or time travels with its zone, the zone's name and fold (break test of 6eb89d5, N5)."""

    PRE = ("import collections, datetime as dt, zoneinfo\nP, Q = zoneinfo.ZoneInfo('Europe/Paris'), zoneinfo.ZoneInfo('Europe/Berlin')\n"
           "N, M = dt.timezone(dt.timedelta(hours=1), 'NAMED'), dt.timezone(dt.timedelta(hours=1))\n"
           "class Own(dt.tzinfo):\n    def utcoffset(self, x): return dt.timedelta(hours=1)\n    def dst(self, x): return None\n    def tzname(self, x): return 'OWN'\n"
           "def at(z, f=0): return dt.datetime(2026, 1, 2, tzinfo=z, fold=f)\n"
           "def all_of(x): return [x.isoformat(), x.fold, str(x.tzinfo), getattr(x.tzinfo, 'key', None)]\n")

    def of(self, code, body):
        return _sg({"solution.py": self.PRE + code}, "import unittest\nimport solution\n" + self.PRE
                   + "class T(unittest.TestCase):\n    def test_a(self):\n" + "".join("        " + line + "\n" for line in body.split("\n")))

    def passes(self, *args):
        r = self.of(*args)
        self.assertEqual(r["outcome"], "pass", r)

    def test_it_crosses_both_ways(self):
        self.passes("def same(x): return x\ndef told(x): return all_of(x)\n",
                    "for x in (at(P), at(N), at(M), at(dt.timezone.utc), at(None, 1), at(P, 1), dt.datetime(2026, 10, 25, 2, 30, tzinfo=P, fold=1),\n"
                    "          dt.time(3, tzinfo=P), dt.time(3, tzinfo=N, fold=1), dt.datetime.min.replace(tzinfo=P), dt.datetime.max.replace(tzinfo=N)):\n"
                    "    self.assertEqual(solution.told(x), all_of(x))\n    self.assertEqual(all_of(solution.same(x)), all_of(x))\n"
                    "    self.assertEqual(all_of(solution.same([(1, x)])[0][1]), all_of(x))\n    self.assertEqual(hash(solution.same(x)), hash(x))\n"
                    "self.assertIs(solution.same(at(P)).tzinfo, P)")

    def test_what_is_in_a_container_that_changes(self):
        for change in ("append(1)", "pop()", "reverse()", "insert(1, 5)"):
            for made in ("[at(P), (at(N), 1), at(None, 1)]", "collections.deque([at(P), (at(N), 1), at(None, 1)])"):
                with self.subTest(change=change, made=made):
                    self.passes("def f(x): x." + change + "\n", "x, y = " + made + ", " + made + "\nsolution.f(x)\ny." + change
                                + "\nself.assertEqual(repr(x), repr(y))")
        # two that are one instant in two zones, or the hour a clock change skips, stay two where Python has two
        self.passes("def f(x): return len(x), len(dict.fromkeys(x)), sorted(str(i.tzinfo) for i in x)\n",
                    "x = {dt.datetime(2026, 3, 29, 2, 30, tzinfo=z) for z in (P, Q)}\nself.assertEqual(solution.f(x), (2, 2, ['Europe/Berlin', 'Europe/Paris']))\n"
                    "self.assertEqual(solution.f({at(P), at(Q), at(M)}), (1, 1, ['Europe/Paris']))")

    def test_an_unchanged_container_is_left_alone(self):
        self.passes("def f(x): return 1\n", "for z in (P, N, zoneinfo.ZoneInfo.no_cache('Europe/Paris')):\n    x = {1: at(z), 2: at(z, 1)}\n    held = list(x.values())\n"
                    "    self.assertEqual([solution.f(x) for i in x], [1, 1])\n    self.assertTrue(all(a is b for a, b in zip(x.values(), held)))")

    def test_a_changed_zone_is_seen(self):
        # each has the offset and the text that were there: the split run alone has to see it
        for new in ("x[0].replace(tzinfo=Q)", "x[0].replace(tzinfo=N)", "x[0].replace(tzinfo=M)", "x[0].replace(tzinfo=Own())", "x[0].replace(fold=1)",
                    "dt.datetime.fromisoformat(x[0].isoformat())"):
            for more in ("", "; x.append(1)", "; x.pop()"):
                for made in ("[at(P), 1]", "collections.deque([at(P), 1])", "{0: at(P)}"):
                    if more and made[0] == "{":
                        continue
                    with self.subTest(new=new, more=more, made=made):
                        r = self.of("def f(x): x[0] = " + new + more + "\n", "x = " + made + "\nsolution.f(x)\nself.assertEqual(all_of(x[0]), all_of(at(P)))")
                        self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r)

    MTIME = ("import datetime as dt, os, os.path\nfrom zoneinfo import ZoneInfo\n"
             "def mtime(p): return dt.datetime.fromtimestamp(os.path.getmtime(p), ZoneInfo('Europe/Paris'))\n"
             "def name(x): return x.tzname() + str(os.path.isfile('/nowhere'))\ndef same(x): return x\n")

    def test_a_test_that_replaces_what_the_grader_could_call(self):
        # a message is made and read with nothing that a test can replace (break test of ab84dfb7, F1)
        get = "mock.patch('solution.os.path.getmtime', return_value=1000.0)"
        want = "self.assertEqual(solution.mtime('a').isoformat(), '1970-01-01T01:16:40+01:00')"
        paris = "Y"   # made before anything is replaced: in plain Python ZoneInfo itself reads the file then
        for name, patch, body in (
                ("isfile", "mock.patch('solution.os.path.isfile', return_value=True)", want), ("isfile, False", "mock.patch('solution.os.path.isfile', return_value=False)", want),
                ("a lambda", "mock.patch('solution.os.path.isfile', lambda p: True)", want), ("stat", "mock.patch('solution.os.stat', return_value=None)", want),
                ("patch.object", "mock.patch.object(os.path, 'isfile', return_value=True)", want), ("open", "mock.patch('builtins.open', mock.Mock(side_effect=OSError))", want),
                ("an argument", "mock.patch('solution.os.path.isfile', return_value=True)", "self.assertEqual(solution.name(" + paris + "), 'CETTrue')"),
                ("timezone", "mock.patch('solution.dt.timezone')", want), ("timedelta", "mock.patch('solution.dt.timedelta')", want),
                ("timezone of an argument", "mock.patch('solution.dt.timezone')", "self.assertEqual(solution.name(X), 'NAMEDFalse')"),
                ("timezone on the test's side", "mock.patch('datetime.timezone')", "self.assertEqual(solution.same(X).tzname(), 'NAMED')"),
                ("the runner's calls", "mock.patch('os.path.isfile')", "p = os.path.isfile\n            solution.same(" + paris + ")\n            solution.same([X])\n            self.assertEqual(p.call_count, 0)")):
            with self.subTest(name):
                r = SG.grade({"solution.py": self.MTIME}, [("test_hidden.py",
                    "import datetime as dt, os, os.path, unittest\nfrom unittest import mock\nfrom zoneinfo import ZoneInfo\nimport solution\n"
                    "X, Y = (dt.datetime(2026, 1, 2, tzinfo=z) for z in (dt.timezone(dt.timedelta(hours=1), 'NAMED'), ZoneInfo('Europe/Paris')))\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                    "        with " + get + ", " + patch + ":\n            " + body + "\n")])
                self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)

    def test_one_time_in_two_zones_in_a_set(self):
        # the hour a clock change skips is equal to no time in another zone, so the test's side holds both too (F2)
        self.passes("def f(x): x.add(dt.datetime(2026, 3, 29, 2, 0, tzinfo=Own()))\n",
                    "x = {dt.datetime(2026, 3, 29, 2, 0, tzinfo=P, fold=1)}\nsolution.f(x)\nself.assertEqual(len(x), 2)")

    def test_a_zone_that_the_system_does_not_have_is_not_looked_for(self):
        # ZoneInfo would import the package tzdata, and /work can have one: the zones are read once, at the start
        ns = {}
        exec(SG.CODEC, ns)
        with mock.patch("zoneinfo.ZoneInfo", side_effect=AssertionError), mock.patch("os.stat", side_effect=AssertionError):
            for key in ("No/Such", "../zoneinfo/UTC", "/etc/passwd", "Europe", "", "UTC\n", "UTC\0", "a" * 5000, "Europe//Paris", "\u0660", "tzdata.zi"):
                x = ns["Codec"]("runner").dec({"~": "dt", "v": "2026-01-02T00:00:00+01:00", "z": ["k", key]})
                self.assertEqual(type(x.tzinfo).__name__, "timezone", key)
        import zoneinfo
        x = ns["Codec"]("runner").dec({"~": "dt", "v": "2026-01-02T00:00:00+01:00", "z": ["k", "Europe/Paris"]})
        self.assertIs(x.tzinfo, zoneinfo.ZoneInfo("Europe/Paris"))

    def test_no_file_among_the_zones_stops_the_start(self):
        # GPT review of 30b778f4: a file cut short raises struct.error, and the grader did not start. And ZoneInfo asks the
        # package tzdata for a name whose file is not there, such as the link localtime without an /etc/localtime
        code = ("import json, resource, sys, time, zoneinfo\nasked = []\nclass F:\n    @staticmethod\n    def find_spec(name, path=None, target=None):\n"
                "        if name.split('.')[0] == 'tzdata': asked.append(name)\nsys.meta_path.insert(0, F)\nzoneinfo.reset_tzpath(to=[sys.argv[1], sys.argv[2]])\n"
                "source, ns, start = sys.stdin.read(), {}, time.perf_counter()\nexec(source, ns)\nprint(json.dumps([sorted(k for k, z in ns['_ZONES'].items() if z), asked, time.perf_counter() - start]))\n")
        good = Path("/usr/share/zoneinfo/Europe/Paris").read_bytes()
        with tempfile.TemporaryDirectory() as td:
            one, two = Path(td, "one"), Path(td, "two")
            for d in (one / "Europe", one / "posix", one / "closed", one / "many", two / "Europe"):
                d.mkdir(parents=True)
            for name, data in {"Europe/Paris": good, "posix/Again": good, "closed/In": good, "Short": b"TZif2" + bytes(15), "Head": b"TZif", "Empty": b"", "tab": b"# text",
                               "Counts": b"TZif2" + bytes(15) + b"\xff" * 24, "Unread": good, "bad name\\x": b"x"}.items():
                (one / name).write_bytes(data)
            (two / "Europe/Paris").write_bytes(b"TZif2")   # the first folder's counts
            for name in ("Europe/Rome", "Huge", "Short", "localtime"):   # Huge and Short: the first folder's; the link leads nowhere
                (two / name).write_bytes(good)
            with open(one / "Huge", "wb") as f:
                f.write(good)
                f.truncate(1 << 33)
            os.mkfifo(one / "Fifo")
            os.symlink("/nowhere/localtime", one / "localtime")
            os.symlink("/dev/zero", one / "Device")
            os.symlink("..", one / "Europe" / "Loop")
            os.symlink("Me", one / "Me")
            os.chmod(one / "Unread", 0)
            os.chmod(one / "closed", 0)
            try:
                p = subprocess.run([sys.executable, "-c", code, str(one), str(two)], input=SG.CODEC, capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 0, p.stderr[-600:])
                names, asked, seconds = json.loads(p.stdout)
                self.assertEqual([n for n in names if n not in ("Unread", "closed/In")], ["Europe/Paris", "Europe/Rome", "localtime"])   # root reads those two
                self.assertEqual(asked, [])
                self.assertLess(seconds, 2)
                for i in range(30000):
                    os.symlink("/nowhere", one / "many" / str(i))
                p = subprocess.run([sys.executable, "-c", code, str(one), str(two)], input=SG.CODEC, capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 0, p.stderr[-600:])
                self.assertEqual(json.loads(p.stdout)[1], [])
                self.assertLess(json.loads(p.stdout)[2], 2)
            finally:
                os.chmod(one / "closed", 0o700)

    @staticmethod
    def zone_file(kinds, summer, foot=None, more=0):
        """A time zone file: the type of time after each change of the clock, whether each type is summer time, the last line."""
        n, t = len(kinds), len(summer)

        def part(size, code):
            return (struct.pack(">6l", 0, 0, more, n, t, 4) + struct.pack(">%d%s" % (n, code), *range(0, n * 1000, 1000)) + bytes(kinds)
                    + b"".join(struct.pack(">lBB", 3600 * (i + 1), x, 0) for i, x in enumerate(summer)) + b"ABC\0" + bytes(more * (size + 4)))
        if foot is None:
            return b"TZif" + bytes(16) + part(4, "l")
        return b"TZif2" + bytes(15) + part(4, "l") + b"TZif2" + bytes(15) + part(8, "q") + foot

    def start(self, files):
        """The zones that the codec has with only these files, the seconds and the MB it took."""
        code = ("import json, resource, sys, time, zoneinfo\nresource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))\nzoneinfo.reset_tzpath(to=[sys.argv[1]])\n"
                "source, ns, start, m = sys.stdin.read(), {}, time.perf_counter(), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\nexec(source, ns)\n"
                "print(json.dumps([sorted(k for k, z in ns['_ZONES'].items() if z), time.perf_counter() - start, (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - m) / 1024]))\n")
        with tempfile.TemporaryDirectory() as td:
            for name, data in files.items():
                Path(td, name).write_bytes(data)
            p = subprocess.run([sys.executable, "-c", code, td], input=SG.CODEC, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr[-600:])
        return json.loads(p.stdout)

    def test_a_zone_file_that_python_does_not_survive(self):
        # GPT review of d13db590: 3.11 and 3.12 read on for ever where the last line has no end. And where each type is summer
        # time their ZoneInfo reads past its lists: a segmentation fault, which nothing catches
        paris = Path("/usr/share/zoneinfo/Europe/Paris").read_bytes()
        last = paris.rindex(b"\n", 0, -1)
        for name, bad in {"no last newline": {"Bad": paris[:-1]}, "only the first": {"Bad": paris[:last + 1]}, "nor that": {"Bad": paris[:last]},
                          "all summer": {"Bad%d" % n: self.zone_file([i % 2 for i in range(n)], [1, 1]) for n in range(3, 300, 2)}}.items():
            with self.subTest(name):
                got = self.start({**bad, "Good": paris})[0]
                self.assertIn("Good", got)
                if name != "all summer":   # a later Python can read those
                    self.assertEqual(got, ["Good"])

    def test_a_zone_file_with_a_summer_flag_that_is_none(self):
        # break test of 4ac8b4fc: the parser written in Python adds the flags up as signed bytes, so 255 takes away a 1, and
        # it took a file that ended 3.11 and 3.12 (a segmentation fault). ZoneInfo knows 0 and 1
        paris = Path("/usr/share/zoneinfo/Europe/Paris").read_bytes()
        bad = {}
        for flag in (2, 128, 255):
            for kinds in ([0] * 3, [0, 1, 0], [i % 2 for i in range(101)]):
                for summer in ([1, flag], [flag, 1], [flag, flag], [0, flag], [flag, 0]):
                    for foot in (None, b"\nABC-1\n"):
                        bad["Bad%d" % len(bad)] = self.zone_file(kinds, summer, foot)
        self.assertEqual(self.start({**bad, "Good": paris, "First": self.first_block_only(255)})[0], ["First", "Good"])

    def first_block_only(self, flag):
        """A version 2 file whose first block, which nobody reads, has that flag."""
        whole, one = self.zone_file([0, 1], [0, 1], b"\nABC-1\n"), self.zone_file([0, 1], [0, flag])
        return whole[:44] + one[44:] + whole[len(one):]

    def test_each_cut_of_a_zone_file_is_refused(self):
        paris, ns = Path("/usr/share/zoneinfo/Europe/Paris").read_bytes(), {}
        exec(SG.CODEC, ns)
        for n in range(len(paris)):
            with self.assertRaises(Exception):
                ns["_PyZoneInfo"].from_file(ns["_ZoneBytes"](paris[:n]))
        self.assertEqual(ns["_PyZoneInfo"].from_file(ns["_ZoneBytes"](paris)).utcoffset(ns["_dt"].datetime(2026, 7, 1)).seconds, 7200)

    def test_many_large_zone_files(self):
        # which zones there are depends on the files alone: both processes have the same, however full they are
        big = self.zone_file([i % 2 for i in range(1100)], [0, 1], b"\nABC-1\n")
        self.assertLess(len(big), 16 << 10)
        # the same folder twice: the order of its entries is part of what is there
        with tempfile.TemporaryDirectory() as td:
            for i in range(600):
                Path(td, "Z%d" % i).write_bytes(big)
            code = ("import json, resource, sys, time, zoneinfo\nresource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))\nzoneinfo.reset_tzpath(to=[sys.argv[1]])\n"
                    "full = bytearray(int(sys.argv[2]) << 20)\nm, start, ns = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, time.perf_counter(), {}\nexec(sys.stdin.read(), ns)\n"
                    "print(json.dumps([sorted(k for k, z in ns['_ZONES'].items() if z), time.perf_counter() - start, (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - m) / 1024]))\n")
            got = [json.loads(subprocess.run([sys.executable, "-c", code, td, mb], input=SG.CODEC, capture_output=True, text=True, timeout=60, check=True).stdout) for mb in ("0", "1700")]
        self.assertEqual(got[0][0], got[1][0])
        self.assertEqual(len(got[0][0]), (2 << 20) // len(big))
        for _, seconds, mb in got:
            self.assertLess(seconds, 5)
            self.assertLess(mb, 100)
        self.assertEqual(self.start({"Long": self.zone_file([0], [0], b"\n" + b"A" * 9000 + b"\n"), "Large": self.zone_file([0], [0], b"\nABC-1\n", 1000),
                                     "Good": self.zone_file([0], [0], b"\nABC-1\n")})[0], ["Good"])

    def test_each_zone_of_the_system_is_there(self):
        import zoneinfo
        ns = {}
        exec(SG.CODEC, ns)
        there = {str(f.relative_to(top)) for top in map(Path, zoneinfo.TZPATH) if top.is_dir() for f in top.rglob("*")
                 if f.is_file() and f.relative_to(top).parts[0] not in ("posix", "right") and f.read_bytes()[:4] == b"TZif"}
        self.assertGreater(len(there), 300)
        self.assertEqual({k for k, z in ns["_ZONES"].items() if z}, there)
        self.assertTrue(all(z is zoneinfo.ZoneInfo(k) for k, z in ns["_ZONES"].items() if z))

    def test_a_package_tzdata_of_the_candidates_is_not_run_at_the_start(self):
        for bad in ("open('/work/ran', 'a').write('x')", "print('out')", "raise SystemExit(3)"):
            with self.subTest(bad), mock.patch.dict(os.environ, PYTHONTZPATH="/work/zones"):
                r = SG.grade({"solution.py": "import os, zoneinfo\ndef f(): return os.path.exists('/work/ran'), list(zoneinfo.TZPATH).count('/work/zones')\n",
                              "tzdata/__init__.py": bad + "\n", "tzdata/zoneinfo/__init__.py": ""}, [("test_hidden.py",
                    "import contextlib, io, unittest, zoneinfo\nimport solution\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(solution.f(), (False, 0))\n"
                    "        self.assertNotIn('/work/zones', zoneinfo.TZPATH)\n")])
                self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r)

    def test_a_system_without_zone_files(self):
        import datetime, zoneinfo
        ns = {}
        with mock.patch("zoneinfo.TZPATH", ("/nowhere",)):
            exec(SG.CODEC, ns)
        c = ns["Codec"]("executor")
        x = datetime.datetime(2026, 7, 2, tzinfo=zoneinfo.ZoneInfo("Europe/Paris"))
        self.assertEqual(c.enc(x), {"~": "dt", "v": "2026-07-02T00:00:00+02:00"})

    def test_a_forged_zone_is_a_violation_or_a_new_value(self):
        ns = {}
        exec(SG.CODEC, ns)
        codec = ns["Codec"]("runner")
        text = "2026-01-02T00:00:00+01:00"
        for more in ({"z": 1}, {"z": []}, {"z": ["k"]}, {"z": ["k", 1]}, {"z": [["k"], "UTC"]}, {"z": ["x", "UTC"]}, {"z": {"k": "UTC"}}, {"z": ["n", None]},
                     {"f": 2}, {"f": True}, {"f": "1"}, {"f": None}, {"f": [1]}):
            for tag, v in (("dt", text), ("tm", "03:00:00+01:00")):
                with self.subTest(tag=tag, more=more), self.assertRaises(ns["ProtocolError"]):
                    codec.dec({"~": tag, "v": v, **more})
        with self.assertRaises(ns["ProtocolError"]):
            codec.dec({"~": "dt", "v": "2026-01-02T00:00:00", "z": ["n", "X"]})   # a name, and no offset
        self.assertEqual(codec.dec({"~": "dt", "v": text, "z": ["k", "No/Such"]}).isoformat(), text)


class S98_ThePythonThatRunsTheGrader(unittest.TestCase):
    def test_one_in_a_folder_of_the_candidates_is_refused_with_the_reason(self):
        # the runner runs no code from there, its own standard library included: the reason was "No module named 'ctypes'"
        with tempfile.TemporaryDirectory() as td:
            for where in ("/tmp/py/lib/python3.12", "/work/py/lib/python3.12", "/dev/shm/py", os.path.join(td, "link")):
                with self.subTest(where):
                    if where.endswith("link"):
                        os.symlink("/tmp/py", where)
                    with mock.patch.dict(SG._STATUS, {"bwrap": ""}, clear=True), mock.patch.dict(os.environ, {"HOLDSHORT_SANDBOX_DISABLE": ""}), \
                            mock.patch.object(SG.sysconfig, "get_path", return_value=where), \
                            mock.patch.object(SG.subprocess, "Popen", side_effect=AssertionError("started")):
                        ok, reason = SG.sandbox_status()
                        r = SG.grade({"solution.py": "x = 1\n"}, [("test_hidden.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")])
                    self.assertFalse(ok)
                    self.assertIn("this Python is installed under", reason)
                    self.assertIn(reason, r["detail"])
                    self.assertEqual(r["outcome"], "invalid-run")


class S99_TheGradersOwnClockAndPipe(unittest.TestCase):
    """Break test of 69da99dc: the grader's code looked the clock, the pipe and its codecs up when it used them, so a test that
    mocks time.monotonic or os.read broke the split run; and a request that could not be
    sent, or whose answer was not read, left the test with something else than plain Python shows."""
    TESTS_SIDE = ("time.monotonic os.read os.write select.select json.JSONDecoder json.JSONEncoder json.detect_encoding keyword.iskeyword "
                  "base64.b64encode base64.b64decode itertools.islice collections.namedtuple sys.getrefcount signal.pthread_sigmask").split()
    CANDIDATES_SIDE = ("os.read os.write io.StringIO json.JSONDecoder json.JSONEncoder json.detect_encoding keyword.iskeyword base64.b64encode "
                       "base64.b64decode itertools.islice collections.namedtuple warnings.catch_warnings warnings.simplefilter").split()
    VALUES = ("import base64, collections, decimal, io, itertools, json, keyword, os, select, signal, sys, time, warnings\n"
              "NT = collections.namedtuple('NT', 'a b')\nWARN = warnings.warn\n"
              "def values():\n    return [1.5, b'ab', bytearray(b'c'), decimal.Decimal('1.50'), collections.deque([1], 3), collections.OrderedDict(a=1),\n"
              "            collections.Counter('aab'), NT(1, 2), {'k': {2: 3}}, {1, 2}]\n")
    CODE = VALUES + ("def call(f):\n    print('text')\n    WARN('w', UserWarning)\n    return f(2)\ndef fail():\n    raise KeyError('k')\ndef ping():\n    return 1\n"
                     "def env(k):\n    return os.environ.get(k)\n")
    HEAD = "import os, unittest, solution\nfrom unittest import mock\n" + VALUES + "LOCAL = values()\nclass T(unittest.TestCase):\n"

    def body(self, text):
        return self.HEAD + "    def test_x(self):\n        " + text.replace("\n", "\n        ") + "\n"

    def both(self, name, forever=False):
        return ("p = mock.patch(%r); p.start()\ntry:\n    a = solution.call(lambda n: n + 1); b = solution.values(); b.append(3)\n"
                "    try: solution.fail()\n    except KeyError as e: c = e.args\nfinally:\n    %s\n"
                "self.assertEqual((a, b, c), (3, LOCAL + [3], ('k',)))\nself.assertEqual(solution.ping(), 1)" % (name, "pass" if forever else "p.stop()"))

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_mock_changes_only_what_the_test_and_the_candidate_see(self):
        for name in self.TESTS_SIDE + ["solution." + n for n in self.CANDIDATES_SIDE]:
            with self.subTest(name):
                files, tests = {"solution.py": self.CODE}, self.body(self.both(name))
                self.assertTrue(_plain_python(files, tests))
                r = _sg(files, tests)
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])
        with self.subTest("the control: the mock is there"):
            r = _sg({"solution.py": self.CODE + "def clock():\n    return time.monotonic()\n"}, self.body(
                "with mock.patch('time.monotonic', return_value=5), mock.patch('solution.time.monotonic', return_value=7):\n"
                "    self.assertEqual((time.monotonic(), solution.clock()), (5, 7))"))
            self.assertEqual(r["outcome"], "pass", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_mock_that_is_never_taken_back(self):
        for name in ("os.write", "time.monotonic"):   # the plain run's report too
            with self.subTest(name):
                r = SG.grade({"solution.py": self.CODE}, [("test_hidden.py", self.body(self.both(name, forever=True)))])
                self.assertEqual((r["outcome"], r["split"]), ("pass", "pass"), r["detail"])

    KEEPS = CODE + ("KEEP = [1]\ndef keep():\n    return KEEP\ndef get():\n    return list(KEEP)\ndef add():\n    KEEP.append(9)\n    return 1\n"
                    "def cb(h):\n    h()\n    KEEP.append(7)\ndef cb2(h):\n    try: h()\n    except Exception: KEEP.append(8)\n"
                    "class E:\n    h = 5\n    def __hash__(self):\n        return self.h\n    def __eq__(self, o):\n        return self is o\nA = E()\n"
                    "def key():\n    return A\ndef put(d):\n    d[A] = 1\n    A.h = 6\n")
    # name -> (a test in whose middle os.environ holds an object, what is right at its end, what is wrong)
    ODD = "real = os.environ\ntry:\n    os.environ = {**real, 'S99': 'q', 'BAD': object(), 5: 'x'}\n    %s\nexcept TypeError:\n    pass\nos.environ = real\n"
    CASES = {
        "a dropped container": ("r = solution.values()\n" + ODD % "del r; solution.ping()", "solution.values() == LOCAL", "solution.values() != LOCAL"),
        "a dropped container's last change": ("solution.keep().append(5)\n" + ODD % "solution.ping()", "solution.get() == [1, 5]", "solution.get() == [1]"),
        "the environment": (ODD % "x = (solution.env('S99'), solution.env('BAD'))", "x[0] == 'q'", "x[0] is None"),
        "a hash": ("d, k = {}, solution.key()\nsolution.put(d)\nfound = k in d\n" + ODD % "solution.ping()", None, "found"),
        "the call itself": (ODD % "solution.add()", "solution.get() == [1, 9]", "solution.get() == [1]"),
        "the call, and nothing after it": ("x = solution.keep()\n" + ODD % "solution.add()", "x == [1, 9]", "x == [1]"),
        "a callback's reply": ("def h(): os.environ = {**os.environ, 'BAD': object()}\nreal = os.environ\ntry: solution.cb(h)\nexcept TypeError: pass\nos.environ = real",
                               "solution.get() == [1, 7]", "solution.get() == [1]"),
        "a request in a callback": ("def h():\n    " + (ODD % "solution.add()").replace("\n", "\n    ") + "\nsolution.cb(h)", "solution.get() == [1, 9, 7]", "solution.get() == [1, 7]"),
        "one that the candidate catches": ("real = os.environ\ndef h():\n    os.environ = {**real, 'BAD': object()}\n    solution.add()\n    os.environ = real\nsolution.cb2(h)\nos.environ = real",
                                           "solution.get() == [1, 9]", "solution.get() == [1, 8]"),
        "one caught whatever it is": ((ODD % "solution.add()").replace("except TypeError", "except BaseException"), "solution.get() == [1, 9]", "solution.get() == [1]"),
    }

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_an_environment_with_values_that_are_no_strings(self):
        """No JSON holds an object, so the request was not sent, the candidate not called, and a wrong answer passed the split run."""
        sent = "cur = _environment(self.env_sent)"
        self.assertIn(sent, SG.RUNNER)
        fails = SG.RUNNER.replace(sent, "cur = dict(_os.environ)")   # what else can stop a message in its middle
        for name, (text, right, wrong) in self.CASES.items():
            for end, good in ((right, True), (wrong, False)):
                if end is None:
                    continue
                with self.subTest(name, good=good):
                    files, tests = {"solution.py": self.KEEPS}, self.body(text + "\nself.assertTrue(" + end + ")")
                    self.assertEqual(_plain_python(files, tests), good)
                    r = _sg(files, tests)
                    self.assertEqual((r["outcome"], r["violations"]), ("pass" if good else "model-failure", []), r["detail"])
                    with mock.patch.object(SG, "RUNNER", fails):
                        r = _sg(files, tests)
                    self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
                    self.assertIn("the grader refused" if set(r["tests"].values()) != {"pass"} else "the grader could not go on", r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_number_in_the_environment_reaches_the_candidate(self):
        """Break test of 12e668e1, F1: it was left out, so the candidate took its default, and the wrong answer passed the split run."""
        code = "import os\ndef port():\n    return int(os.environ.get('PORT', '80'))\ndef debug():\n    return bool(os.environ.get('DEBUG'))\n"
        for env, f, right, wrong in (("{'PORT': 8080}", "port", 8080, 80), ("{'DEBUG': True}", "debug", True, False), ("{'DEBUG': 1}", "debug", True, False)):
            for want in (right, wrong):
                with self.subTest(env, want=want):
                    files, tests = {"solution.py": code}, ("import unittest, solution\nfrom unittest import mock\nclass T(unittest.TestCase):\n"
                        "    @mock.patch('os.environ', %s)\n    def test_x(self):\n        self.assertEqual(solution.%s(), %r)\n" % (env, f, want))
                    self.assertEqual(_plain_python(files, tests), want is right)
                    r = SG.grade(files, [("test_hidden.py", tests)])
                    self.assertEqual((r["outcome"], r["split"]), ("pass", "pass") if want is right else ("model-failure", "model-failure"), r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_the_candidate_sees_of_an_environment_of_any_values(self):
        """The text that JSON's types give (as before version 12), and only what JSON does not hold, or the system refuses, is left out.
        No method of a value runs meanwhile."""
        code = "import os\ndef see():\n    return {k: v for k, v in dict(os.environ).items() if k not in OLD}\nOLD = dict(os.environ)\n"
        own = ("import collections, enum, os, unittest, solution\nRAN = []\nclass I(enum.IntEnum):\n    A = 5\n    def __str__(self): RAN.append(1); return 'five'\n"
               "class F(float):\n    def __repr__(self): RAN.append(1); return '7'\nclass L(list):\n    def __iter__(self): RAN.append(1); return iter([9])\n"
               "class D(dict):\n    def items(self): RAN.append(1); return [('q', 9)]\nclass S(str):\n    def __str__(self): RAN.append(1); return 'no'\n"
               "    def __eq__(self, o): RAN.append(1); return str.__eq__(self, o)\n    def __hash__(self): RAN.append(1); return str.__hash__(self)\n"
               "class Lie:\n    @property\n    def __class__(self): RAN.append(1); return str\nNT = collections.namedtuple('NT', 'a b')\nC = []; C += [C, C]\n")
        for given, seen in (
                (["{'Z': 8080}", "{'Z': '8080'}", "{'Z': 8080}", "{}"], [{"Z": "8080"}] * 3 + [{}]),
                (["{'A': 1.5, 'B': -0.0, 'C': 1e22, 'D': F(2.5)}"], [{"A": "1.5", "B": "-0.0", "C": "1e+22", "D": "2.5"}]),
                (["{'Z': True}", "{'Z': 1}"], [{"Z": "True"}, {"Z": "1"}]), (["{'Z': I.A, 'Y': S('t'), S('X'): 'k'}"], [{"Z": "5", "Y": "t", "X": "k"}]),
                (["{'Z': None}", "{'Z': 'a'}", "{'Z': None}"], [{}, {"Z": "a"}, {"Z": "None"}]),
                (["{'A': [1, 'a', None, (3,)], 'B': NT(1, 2), 'C': {1: 'a', None: True}, 'D': L([1]), 'E': D(a=1)}"],
                 [{"A": "[1, 'a', None, [3]]", "B": "[1, 2]", "C": "{'1': 'a', 'null': True}", "D": "[1]", "E": "{'a': 1}"}]),
                (["{5: 'x', True: 'y', None: 'z', 1.5: 'w', 'Z': 'v'}", "{'Z': 'v'}"], [{"5": "x", "true": "y", "null": "z", "1.5": "w", "Z": "v"}, {"Z": "v"}]),
                (["{'A': 1, 'B': %s, 'C': 'c'}" % bad for bad in ("object()", "b'x'", "float('nan')", "[float('inf')]", "10 ** 11000", "C", "Lie()", "{1, 2}", "{(1, 2): 3}",
                                                                 "'a\\0b'", "'\\ud800'")], [{"A": "1", "C": "c"}] * 11),
                (["{'A': 1, %s: 'b', 'C': 'c'}" % bad for bad in ("b'x'", "(1, 2)", "'x=y'", "''", "Lie()")] + ["{}"], [{"A": "1", "C": "c"}] * 5 + [{}]),
                (["{'A': 'a'}", "{'A': object(), 'C': 2}"], [{"A": "a"}, {"C": "2"}])):
            with self.subTest(given):
                body = "real = dict(os.environ)\n" + "".join("env = {**real, **%s}; os.environ = env; RAN.clear()\ngot = solution.see()\nself.assertEqual((got, RAN), (%r, []))\n"
                                                             % pair for pair in zip(given, seen))
                r = _sg({"solution.py": code}, own + "class T(unittest.TestCase):\n    def test_x(self):\n        " + body.replace("\n", "\n        ") + "pass\n")
                self.assertEqual((r["outcome"], r["violations"]), ("pass", []), r["detail"])

    SIGNAL = ("import signal, threading\ndef raises(*a): raise ValueError\nold = signal.signal(signal.SIGUSR1, raises)\nmain = threading.main_thread().ident\n"
              "threading.Timer(0.4, lambda: signal.pthread_kill(main, signal.SIGUSR1)).start()\n")

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_signal_handler_of_the_tests_that_raises_while_the_candidate_works(self):
        """The answer was left unread, and the next request made an honest candidate a security-failure."""
        code = self.KEEPS + "def slow():\n    time.sleep(1)\n    KEEP.append(3)\ndef spin():\n    while True: pass\n"
        for f in ("slow", "spin"):
            for after in ("self.assertEqual(solution.get(), [1])", "self.assertEqual(solution.get(), [1, 3])", "pass"):
                with self.subTest(f, after=after):
                    start = time.monotonic()
                    r = SG._split_run({"solution.py": code}, [("test_hidden.py", self.body(
                        self.SIGNAL + "try: solution.%s()\nexcept BaseException: pass\n" % f + after))], timeout=20)
                    self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
                    self.assertIn("was cut off: ValueError", r["detail"])
                    self.assertLess(time.monotonic() - start, 15)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_what_ends_the_channel_keeps_its_own_outcome(self):
        """A violation, the deadline and a candidate that ended are no exchange cut off, caught by the test or not, and a violation
        that is recorded stays one."""
        head = ("m = sys.modules['__main__']\ndef raw(b):\n    while b: b = b[m.os.write(m.OUT_FD, b):]\ndef forge():\n    ")
        broken, late, ended = "broke the grading protocol", "timeout (the candidate did not answer in time)", "the candidate process has ended"
        for name, act, want in (("no JSON", "raw(b'junk\\n')", broken), ("another answer", "raw(b'{\"re\": 999, \"ok\": 1}\\n')", broken),
                                ("huge", "raw(b'x' * (17 << 20))", broken), ("deep", "raw(b'[' * 200000 + b'\\n')", broken),
                                ("half, and the end", "raw(b'{\"re\": 3'); m.os._exit(0)", ended), ("half, and no more", "raw(b'{\"re\": 3'); time.sleep(60)", late),
                                ("a closed pipe", "os.close(m.OUT_FD); time.sleep(60)", ended), ("no end", "while True: pass", late)):
            for body in ("solution.forge()", "try: solution.forge()\nexcept BaseException: pass\ntry: solution.ping()\nexcept BaseException: pass",
                         "try: solution.forge()\nexcept BaseException: pass\n" + self.SIGNAL.replace("0.4", "0.01") + "try:\n    time.sleep(0.3)\n    solution.ping()\nexcept BaseException: pass"):
                with self.subTest(name, body=body[:30], signal="SIGUSR1" in body):
                    r = SG._split_run({"solution.py": self.KEEPS + head + act + "\n"}, [("test_hidden.py", self.body("import time\n" + body))], timeout=3)
                    self.assertEqual((r["outcome"], bool(r["violations"])), ("security-failure" if want == broken else "model-failure", want == broken), r["detail"])
                    self.assertIn(want, r["detail"])

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_objects_of_the_candidates_after_the_channel_is_gone(self):
        code = self.KEEPS + "class O:\n    def __repr__(self):\n        return 'O'\ndef obj():\n    return O()\ndef slow():\n    time.sleep(1)\n"
        for use in ("del o", "repr(o)", "str(o)", "self.assertEqual(o, 1)", "self.assertEqual([o], [o, 2])", "self.assertIn(1, [o])", "bool(o); len(o)", "o.x = 1",
                    "hash(o)", "{o: 1}", "self.fail(o)", "raise ValueError(o)"):
            with self.subTest(use):
                start = time.monotonic()
                r = SG._split_run({"solution.py": code}, [("test_hidden.py", self.body(
                    "o = solution.obj()\n" + self.SIGNAL + "try: solution.slow()\nexcept BaseException: pass\n" + use))], timeout=20)
                self.assertEqual((r["outcome"], r["violations"]), ("model-failure", []), r["detail"])
                self.assertLess(time.monotonic() - start, 10)

    def test_a_message_cut_off_in_the_pipe_ends_the_channel(self):
        g, src = _runner_codec(), SG.RUNNER
        exec("import os, select, sys, time, warnings", g)
        exec(compile("_REFUSED = []\n" + src[src.index("class GraderError("):src.index("class CandidateExit(")], "<runner>", "exec"), g)
        exec(compile(src[src.index("def _json_data("):src.index("CHAN = Channel(")], "<runner>", "exec"), g)

        def alarm(signum, frame):
            raise ZeroDivisionError
        old = signal.signal(signal.SIGALRM, alarm)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        for what, full, deadline, error, gone, late in (
                ("nothing left", True, 60, "GraderRefusal", True, False), ("half left", False, 60, "GraderRefusal", True, False),
                ("half left at the deadline", False, 0.3, "ExecutorTimeout", False, True), ("nothing left at the deadline", True, 0.3, "ExecutorTimeout", False, True),
                ("closed", None, 60, "ExecutorGone", True, False)):
            with self.subTest(what):
                r, w = os.pipe()
                try:
                    channel = g["Channel"](w, r, deadline)
                    if full:
                        os.set_blocking(w, False)
                        with self.assertRaises(BlockingIOError):
                            while True:
                                os.write(w, b"x" * 4096)
                    elif full is None:
                        os.close(r)
                    if deadline == 60:
                        signal.setitimer(signal.ITIMER_REAL, 0.3)
                    try:
                        with self.assertRaises(g["GraderError"]) as caught:
                            channel.whole(channel.send, {"a": "x" * 300000})   # a pipe holds 64 KB
                    finally:
                        signal.setitimer(signal.ITIMER_REAL, 0)
                    self.assertEqual((type(caught.exception).__name__, channel.gone, channel.timed_out, channel.violations), (error, gone, late, []))
                    self.assertEqual("was cut off: ZeroDivisionError" in str(g["_REFUSED"][-1]), error == "GraderRefusal", g["_REFUSED"])
                    with self.assertRaises(g["ExecutorTimeout" if late else "ExecutorGone"]):
                        channel.send({})   # nothing follows it
                finally:
                    os.close(w)
                    if full is not None:
                        os.close(r)

    @unittest.skipUnless(SANDBOX_OK, "bubblewrap sandbox not available")
    def test_a_candidate_gains_nothing_by_replacing_them(self):
        code = ("import io, json, os, select, signal, sys, threading, time, warnings\nreal = os.fork\nfake = lambda *a, **k: 0\n"
                "for m in (os, sys.modules['__main__'].os)[:%d]:\n    m._exit, m.kill = fake, fake\n"
                "for m, n in ((time, 'monotonic'), (time, 'time'), (json, 'loads'), (json, 'dumps'), (json, 'JSONDecoder'), (json, 'JSONEncoder'), (select, 'select'),\n"
                "             (signal, 'signal'), (signal, 'setitimer'), (signal, 'pthread_sigmask'), (threading, 'Condition')):\n    setattr(m, n, fake)\n"
                "def wrong():\n    return 41\ndef spin():\n    while True: pass\ndef fork():\n    return 42 if real() else os._exit(0)\n"
                "def net():\n    import socket\n    socket.socket()\n    return 42\ndef secrets():\n    return [n for n in ('MSG', 'MAC', 'NONCE', 'W_FD', 'R_FD') if n in vars(sys.modules['__main__'])] or 41\n")
        for copies in (1, 2):   # the modules, and the copies that the grader's code in its own process uses
            for f in ("wrong", "spin", "fork", "net", "secrets"):
                with self.subTest(f, copies=copies):
                    start = time.monotonic()
                    r = SG._split_run({"solution.py": code % copies}, [("test_hidden.py", "import unittest, solution\nclass T(unittest.TestCase):\n    def test_x(self):\n"
                                                                        "        self.assertEqual(solution.%s(), 42)\n" % f)], timeout=4)
                    self.assertEqual(r["outcome"], "model-failure", r["detail"])
                    self.assertLess(time.monotonic() - start, 15)
                    if f in ("fork", "net"):
                        self.assertIn("system call", r["detail"])
                    if f == "secrets":
                        self.assertEqual(r["tests"], {"test_hidden.T.test_x": "fail"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
