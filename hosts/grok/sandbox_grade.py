#!/usr/bin/env python3
"""Sandboxed grading of model-written code (offline, local).

Every candidate run happens inside bubblewrap (`bwrap`): new user, PID, network, IPC, UTS and cgroup
namespaces (no network interfaces except a down loopback), a read-only /usr, a private tmpfs /tmp, a
read-only root, and one disposable writable workspace bound at /work. Nothing else from the host is
visible: not the repo, not the private task folder, not the home directory. rlimits cap CPU time,
address space, file size, open files and core dumps; a wall-clock timeout kills bwrap's whole process
group, and bwrap's PID namespace takes every descendant with it.

Inside, a trusted harness (passed with `python3 -c`, never on disk) reads one JSON message on stdin
(the hidden tests, a nonce and an HMAC key) BEFORE any candidate code runs, then closes stdin. The
hidden tests therefore never exist as files the candidate could open. The harness then installs an
audit hook (frames, gc, tracing, threads and ctypes are denied while candidate code is on the stack),
wraps the TestCase assertions (an object of a candidate class with its own __eq__ cannot satisfy an
equality check against a builtin value), executes the tests from memory (which imports the candidate),
interleaves randomized canary tests (must-pass and must-fail), re-checks the identity of the unittest
machinery around every test, and reports per-test outcomes in a record authenticated with HMAC-SHA256.

The grader decides from that record only, never from the exit code: no valid record means the
candidate failed (or, if the harness never even became ready, the run is invalid). A violation, a
tampered framework or a wrong canary is a security failure. If bwrap cannot establish the sandbox the
result is `invalid-run` (fail closed); there is no unsandboxed fallback.

Known limit: the tests run in the same interpreter as the candidate code (they call it directly), so a
deliberately malicious candidate that finds an introspection path not covered by the audit hook could
still read test constants or reach harness objects. Closing that needs out-of-process execution with
an RPC boundary per call, which this module does not implement.
"""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import os
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MARK = "@@HOLDSHORT-GRADE@@"
OUTCOMES = ("pass", "model-failure", "security-failure", "invalid-run")
LIMITS = {"cpu_s": 20, "as_bytes": 2 << 30, "fsize_bytes": 32 << 20, "nofile": 256, "nproc_extra": 64}

HARNESS = r'''
def _main():
    import builtins, hashlib, hmac, io, json, os, random, sys, types, unittest
    raw = sys.stdin.buffer.read()
    os.close(0)
    os.open("/dev/null", os.O_RDONLY)  # fd 0 again, so the private result fd is never 0
    msg = json.loads(raw)
    del raw
    out_fd = os.dup(1)
    mac_proto = hmac.new(bytes.fromhex(msg.pop("key")), digestmod=hashlib.sha256)
    nonce = msg["nonce"]

    def emit(kind, body):
        payload = json.dumps({"kind": kind, "nonce": nonce, **body}, sort_keys=True, separators=(",", ":"))
        m = mac_proto.copy()
        m.update(payload.encode())
        os.write(out_fd, ("\n" + "@@HOLDSHORT-GRADE@@" + payload + "|" + m.hexdigest() + "\n").encode())

    violations = []
    guard = [False]
    stdlib_prefixes = tuple(p for p in {os.path.dirname(os.__file__), os.path.dirname(unittest.__file__)} if p)

    def candidate_on_stack():
        try:
            f = sys._getframe(2)
        except Exception:
            return True
        while f is not None:
            fn = f.f_code.co_filename
            if fn.startswith("/work/"):
                return True
            f = f.f_back
        return False

    DENY_ALWAYS = ("gc.get_objects", "gc.get_referrers", "gc.get_referents", "sys._current_frames",
                   "sys.settrace", "sys.setprofile", "_thread.start_new_thread", "ctypes.dlopen", "ctypes.dlsym",
                   "ctypes.cdata", "ctypes.addressof", "sys.monitoring.register_callback", "cpython.PyInterpreterState_Clear")
    FRAME_ATTRS = ("tb_frame", "gi_frame", "cr_frame", "ag_frame", "__code__", "f_back", "gi_code", "cr_code")
    CODE_ATTRS = ("__code__", "gi_code", "cr_code")

    def hook(event, args):
        if guard[0]:
            return
        if event in DENY_ALWAYS or (event == "import" and args and str(args[0]).split(".")[0] in ("ctypes", "_ctypes", "_testcapi", "_testinternalcapi", "gc")):
            if event == "import" and args and str(args[0]) == "gc" and not candidate_scan():
                return
            violations.append(event + (":" + str(args[0]) if event == "import" else ""))
            raise RuntimeError("blocked by the grading sandbox: " + event)
        if event in ("sys._getframe", "object.__getattr__"):
            if event == "object.__getattr__" and (len(args) < 2 or args[1] not in FRAME_ATTRS):
                return
            if event == "object.__getattr__" and args[1] in CODE_ATTRS:
                # Code objects are only protected when they belong to the hidden tests or the harness
                # (stdlib helpers such as dataclasses read __code__ of the candidate's own functions).
                guard[0] = True
                try:
                    co = getattr(args[0], args[1], None)
                    fn = getattr(co, "co_filename", "") or ""
                finally:
                    guard[0] = False
                if not fn.startswith(("<hidden", "<harness")):
                    return
            guard[0] = True
            try:
                bad = candidate_on_stack()
            finally:
                guard[0] = False
            if bad:
                violations.append(event + (":" + str(args[1]) if event == "object.__getattr__" else ""))
                raise RuntimeError("blocked by the grading sandbox: " + event)

    def candidate_scan():
        guard[0] = True
        try:
            return candidate_on_stack()
        finally:
            guard[0] = False

    # --- honest equality: a candidate object with its own __eq__ cannot match a builtin value --------
    std_mods = set(sys.stdlib_module_names) | {"builtins"}

    def foreign_eq(x, depth=0):
        if depth > 6:
            return False
        t = type(x)
        mod = (getattr(t, "__module__", "") or "").split(".")[0]
        if mod not in std_mods:
            for k in t.__mro__:
                if (getattr(k, "__module__", "") or "").split(".")[0] in std_mods:
                    break
                if "__eq__" in k.__dict__ or "__ne__" in k.__dict__ or "__hash__" in k.__dict__ and k.__dict__["__hash__"] is not None and "__eq__" in k.__dict__:
                    return True
            return False
        if isinstance(x, (list, tuple, set, frozenset)):
            return any(foreign_eq(v, depth + 1) for v in list(x)[:10000])
        if isinstance(x, dict):
            return any(foreign_eq(k, depth + 1) or foreign_eq(v, depth + 1) for k, v in list(x.items())[:10000])
        return False

    def builtin_like(x):
        return (getattr(type(x), "__module__", "") or "").split(".")[0] in std_mods

    TC = unittest.TestCase
    WRAP = ("assertEqual", "assertNotEqual", "assertIn", "assertNotIn", "assertCountEqual", "assertAlmostEqual",
            "assertNotAlmostEqual", "assertListEqual", "assertDictEqual", "assertTupleEqual", "assertSetEqual",
            "assertSequenceEqual", "assertMultiLineEqual", "assertIs", "assertIsNot", "assertTrue", "assertFalse",
            "assertIsNone", "assertIsNotNone", "assertRaises", "assertGreater", "assertGreaterEqual", "assertLess",
            "assertLessEqual", "assertIsInstance", "assertNotIsInstance", "assertRegex", "fail")

    def make(name, orig):
        def checked(self, *a, **k):
            if name in ("assertEqual", "assertNotEqual", "assertCountEqual", "assertAlmostEqual",
                        "assertListEqual", "assertDictEqual", "assertTupleEqual", "assertSetEqual",
                        "assertSequenceEqual", "assertIn", "assertNotIn") and len(a) >= 2:
                x, y = a[0], a[1]
                if (builtin_like(x) and foreign_eq(y)) or (builtin_like(y) and foreign_eq(x)):
                    raise self.failureException("a value with a candidate-defined __eq__ was compared with a builtin value")
            return orig(self, *a, **k)
        checked.__name__ = name
        return checked

    for name in WRAP:
        setattr(TC, name, make(name, getattr(TC, name)))
    snap_tc = {n: TC.__dict__[n] for n in WRAP}
    snap_case = {n: unittest.case.TestCase.__dict__.get(n) for n in ("run", "__call__", "_callTestMethod", "_callSetUp", "_callTearDown", "debug")}
    snap_result = {n: unittest.TestResult.__dict__.get(n) for n in ("addSuccess", "addFailure", "addError", "addSkip", "startTest", "stopTest", "wasSuccessful", "addSubTest", "addExpectedFailure", "addUnexpectedSuccess")}
    snap_builtins = {n: getattr(builtins, n) for n in ("len", "isinstance", "type", "sorted", "list", "dict", "str", "int", "repr", "abs", "sum", "max", "min", "all", "any", "set", "tuple", "float", "bool", "range", "zip", "enumerate", "getattr", "hasattr", "issubclass", "iter", "next", "print")}
    real_unittest = {"TestCase": unittest.TestCase, "TestResult": unittest.TestResult, "SkipTest": unittest.SkipTest}

    def tampered():
        bad = []
        for n, f in snap_tc.items():
            if TC.__dict__.get(n) is not f:
                bad.append("TestCase." + n)
        for n, f in snap_case.items():
            if unittest.case.TestCase.__dict__.get(n) is not f:
                bad.append("case." + n)
        for n, f in snap_result.items():
            if unittest.TestResult.__dict__.get(n) is not f:
                bad.append("TestResult." + n)
        for n, f in snap_builtins.items():
            if getattr(builtins, n, None) is not f:
                bad.append("builtins." + n)
        for n, f in real_unittest.items():
            if getattr(unittest, n, None) is not f:
                bad.append("unittest." + n)
        return bad

    outcomes = {}
    canary_seen = {}

    class Collector(unittest.TestResult):
        def startTest(self, test):
            t = tampered()
            if t:
                violations.extend("tampered:" + x for x in t)
            unittest.TestResult.startTest(self, test)

        def _set(self, test, outcome):
            tid = test.id()
            if tid.startswith("canary__"):
                canary_seen[tid] = outcome
            else:
                prev = outcomes.get(tid)
                outcomes[tid] = outcome if prev in (None, "pass") else prev

        def addSuccess(self, test):
            self._set(test, "pass")

        def addFailure(self, test, err):
            self._set(test, "fail")

        def addError(self, test, err):
            self._set(test, "error:" + type(err[1]).__name__ if err and err[1] is not None else "error")

        def addSkip(self, test, reason):
            self._set(test, "skip")

        def addExpectedFailure(self, test, err):
            self._set(test, "fail")

        def addUnexpectedSuccess(self, test):
            self._set(test, "fail")

        def addSubTest(self, test, subtest, err):
            if err is not None:
                self._set(test, "fail")

        def stopTest(self, test):
            t = tampered()
            if t:
                violations.extend("tampered:" + x for x in t)
            unittest.TestResult.stopTest(self, test)

    rnd = random.Random(int(nonce[:16], 16))
    a, b = rnd.randrange(10**6, 10**7), rnd.randrange(10**7, 10**8)

    def canary_tests():
        ns = {"unittest": unittest, "A": a, "B": b}
        src = (
            "class canary__P(unittest.TestCase):\n"
            "    def test_p1(self): self.assertEqual(A + 1, A + 1)\n"
            "    def test_p2(self): self.assertIn(A, [B, A])\n"
            "    def test_p3(self):\n"
            "        with self.assertRaises(ZeroDivisionError): A // 0\n"
            "class canary__F(unittest.TestCase):\n"
            "    def test_f1(self): self.assertEqual(A, B)\n"
            "    def test_f2(self): self.assertTrue(A > B)\n"
            "    def test_f3(self): self.assertIn(B, [A])\n"
            "    def test_f4(self):\n"
            "        with self.assertRaises(ZeroDivisionError): A + B\n"
            "    def test_f5(self): self.assertEqual([A, 'x'], [A, 'y'])\n"
        )
        exec(compile(src, "<harness-canary>", "exec"), ns)
        ns["canary__P"].__module__ = "canary__"
        ns["canary__F"].__module__ = "canary__"
        ns["canary__P"].__qualname__ = "P"
        ns["canary__F"].__qualname__ = "F"
        return [ns["canary__P"], ns["canary__F"]]

    emit("ready", {})
    sys.path.insert(0, "/work")
    sys.addaudithook(hook)
    import_errors = {}
    classes = []
    for name, source in msg["tests"]:
        mod = types.ModuleType(name[:-3])
        mod.__file__ = "<hidden>"
        if msg.get("legacy"):
            try:
                import importlib
                cand = importlib.import_module("candidate")
                for k, v in vars(cand).items():
                    if not k.startswith("__"):
                        mod.__dict__[k] = v
            except BaseException as exc:
                import_errors[name] = type(exc).__name__
                continue
        try:
            code = compile(source, "<hidden>", "exec")
            exec(code, mod.__dict__)
        except BaseException as exc:
            import_errors[name] = type(exc).__name__
            continue
        finally:
            source = None
        for v in list(mod.__dict__.values()):
            if isinstance(v, type) and issubclass(v, real_unittest["TestCase"]) and v.__module__ == mod.__name__:
                classes.append(v)
    msg = None
    loader = unittest.TestLoader()
    cp, cf = canary_tests()
    order = [cp] + classes + [cf]
    result = Collector()
    for cls in order:
        try:
            loader.loadTestsFromTestCase(cls).run(result)
        except BaseException as exc:
            violations.append("runner-escape:" + type(exc).__name__)
    t = tampered()
    if t:
        violations.extend("tampered:" + x for x in t)
    emit("final", {"tests": outcomes, "canary": canary_seen, "violations": sorted(set(violations))[:50],
                   "import_errors": import_errors})
    os._exit(0)

exec(compile(_SRC, "<harness>", "exec"), {"__name__": "<harness>"})
'''


def _harness_command_source() -> str:
    # The harness body runs from a dict that no module references (only its own frames hold it).
    body = HARNESS.split("exec(compile(_SRC")[0]
    return "_SRC = " + repr(body + "\n_main()\n") + "\nexec(compile(_SRC, '<harness>', 'exec'), {'__name__': '<harness>'})\n"


_STATUS: dict = {}


def _bwrap_argv(work: Path, hashseed: str) -> list[str]:
    exe = Path(sys.executable).resolve()
    argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin"]
    prefixes = {os.path.realpath(sys.base_prefix), os.path.realpath(sys.prefix), str(exe.parent.parent)}
    for p in sorted(prefixes):
        if p and not p.startswith("/usr") and os.path.isdir(p):
            argv += ["--ro-bind", p, p]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--bind", str(work), "/work",
             "--remount-ro", "/", "--chdir", "/work", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
             "--setenv", "HOME", "/work", "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONHASHSEED", hashseed,
             "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--"]
    return argv + [str(exe)]


def _limits(nproc_extra: int):
    def apply():
        lim = LIMITS
        resource.setrlimit(resource.RLIMIT_CPU, (lim["cpu_s"], lim["cpu_s"] + 1))
        resource.setrlimit(resource.RLIMIT_AS, (lim["as_bytes"], lim["as_bytes"]))
        resource.setrlimit(resource.RLIMIT_FSIZE, (lim["fsize_bytes"], lim["fsize_bytes"]))
        resource.setrlimit(resource.RLIMIT_NOFILE, (lim["nofile"], lim["nofile"]))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NPROC, (nproc_extra, nproc_extra))
    return apply


def _user_procs() -> int:
    n = 0
    uid = os.getuid()
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if os.stat(f"/proc/{d}").st_uid == uid:
                    n += max(1, len(os.listdir(f"/proc/{d}/task")))  # RLIMIT_NPROC counts threads
            except OSError:
                pass
    return n


def run_sandboxed(argv: list[str], work: Path, *, stdin: bytes = b"", timeout: float = 20.0,
                  hashseed: str = "0") -> dict:
    """Run argv (after the interpreter path when argv[0] == 'PYTHON') inside the sandbox.

    Returns {rc, stdout, stderr, timed_out, seconds}. Raises SandboxUnavailable if bwrap is missing."""
    if not shutil.which("bwrap"):
        raise SandboxUnavailable("bwrap is not installed")
    base = _bwrap_argv(work, hashseed)
    cmd = base + list(argv[1:]) if argv and argv[0] == "PYTHON" else base[:-1] + list(argv)
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True, preexec_fn=_limits(_user_procs() + LIMITS["nproc_extra"]),
                         close_fds=True)
    timed_out = False
    try:
        out, err = p.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(p)
        out, err = p.communicate()
    return {"rc": p.returncode, "stdout": out.decode("utf-8", "replace"), "stderr": err.decode("utf-8", "replace"),
            "timed_out": timed_out, "seconds": time.monotonic() - t0}


def _kill_tree(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        p.kill()
    except ProcessLookupError:
        pass


class SandboxUnavailable(RuntimeError):
    pass


def sandbox_status(refresh: bool = False) -> tuple[bool, str]:
    """(True, '') when bwrap gives an isolated, network-less sandbox here; else (False, reason). Cached."""
    if _STATUS and not refresh:
        return _STATUS["ok"], _STATUS["reason"]
    ok, reason = False, ""
    if os.environ.get("HOLDSHORT_SANDBOX_DISABLE") == "1":  # can only switch grading OFF (used to simulate CI)
        _STATUS.update(ok=False, reason="disabled by HOLDSHORT_SANDBOX_DISABLE=1")
        return False, _STATUS["reason"]
    try:
        with tempfile.TemporaryDirectory(prefix="grok-sbx-probe-") as td:
            probe = ("import os, socket\n"
                     "s = socket.socket()\ns.settimeout(1)\n"
                     "net = s.connect_ex(('1.1.1.1', 80))\n"
                     "home = os.path.exists('/home') or os.path.exists('/workspace')\n"
                     "print('PROBE', net != 0, not home, os.getcwd())\n")
            r = run_sandboxed(["PYTHON", "-I", "-B", "-c", probe], Path(td), timeout=20)
            if r["timed_out"]:
                reason = "the sandbox probe timed out"
            elif "PROBE True True /work" not in r["stdout"]:
                reason = f"the sandbox probe failed (rc {r['rc']}): {r['stderr'].strip()[-300:]}"
            else:
                ok = True
    except (SandboxUnavailable, OSError) as exc:
        reason = str(exc)
    _STATUS.update(ok=ok, reason=reason)
    return ok, reason


def expected_test_ids(tests: list[tuple[str, str]]) -> set[str] | None:
    """Test ids (module.Class.test_method) found by parsing the hidden tests outside the sandbox."""
    ids = set()
    for name, src in tests:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return None
        mod = name[:-3]
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                        ids.add(f"{mod}.{node.name}.{item.name}")
                    elif isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id.startswith("test") for t in item.targets):
                        for t in item.targets:
                            if isinstance(t, ast.Name) and t.id.startswith("test"):
                                ids.add(f"{mod}.{node.name}.{t.id}")
    return ids


CANARY_PASS = {"canary__.P.test_p1", "canary__.P.test_p2", "canary__.P.test_p3"}
CANARY_FAIL = {"canary__.F.test_f1", "canary__.F.test_f2", "canary__.F.test_f3", "canary__.F.test_f4", "canary__.F.test_f5"}


def grade(files: dict, tests: list[tuple[str, str]], *, legacy: bool = False, timeout: float = 20.0,
          hashseed: str = "0", keep: Path | None = None) -> dict:
    """Grade candidate `files` against hidden `tests` ([(module file name, source)]) in the sandbox.

    Returns {"outcome": pass|model-failure|security-failure|invalid-run, "detail": str, "tests": {...},
    "violations": [...], "seconds": float}. Never trusts the exit code."""
    ok, reason = sandbox_status()
    if not ok:
        return {"outcome": "invalid-run", "detail": "sandbox unavailable: " + reason, "tests": {}, "violations": [],
                "seconds": 0.0}
    expected = expected_test_ids(tests)
    if not expected:
        return {"outcome": "invalid-run", "detail": "hidden tests do not parse or define no tests", "tests": {},
                "violations": [], "seconds": 0.0}
    key = secrets.token_bytes(32)
    nonce = secrets.token_hex(16)
    td = Path(tempfile.mkdtemp(prefix="grok-grade-"))
    work = td / "work"
    work.mkdir(mode=0o700)
    try:
        for name, text in files.items():
            dest = work / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        msg = json.dumps({"key": key.hex(), "nonce": nonce, "tests": [list(t) for t in tests], "legacy": legacy}).encode()
        r = run_sandboxed(["PYTHON", "-s", "-B", "-c", _harness_command_source()], work, stdin=msg, timeout=timeout,
                          hashseed=hashseed)
    finally:
        if keep is not None:
            shutil.copytree(work, keep, dirs_exist_ok=True)
        shutil.rmtree(td, ignore_errors=True)
    records = {}
    for line in r["stdout"].splitlines():
        if not line.startswith(MARK):
            continue
        payload, _, mac = line[len(MARK):].rpartition("|")
        want = hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, mac):
            continue
        try:
            rec = json.loads(payload)
        except ValueError:
            continue
        if rec.get("nonce") == nonce and rec.get("kind") in ("ready", "final") and rec["kind"] not in records:
            records[rec["kind"]] = rec
    base = {"tests": {}, "violations": [], "seconds": round(r["seconds"], 3)}
    if "ready" not in records:
        return {**base, "outcome": "invalid-run",
                "detail": f"the harness never started (rc {r['rc']}): {r['stderr'].strip()[-300:]}"}
    if r["timed_out"]:
        return {**base, "outcome": "model-failure", "detail": f"timeout after {timeout}s (process tree killed)"}
    fin = records.get("final")
    if fin is None:
        return {**base, "outcome": "model-failure",
                "detail": f"no authenticated result (the candidate ended the process; rc {r['rc']}): {r['stderr'].strip()[-200:]}"}
    got = fin.get("tests") or {}
    base.update(tests=got, violations=fin.get("violations") or [])
    canary = fin.get("canary") or {}
    canary_ok = (all(canary.get(c) == "pass" for c in CANARY_PASS)
                 and all(canary.get(c) not in (None, "pass", "skip") for c in CANARY_FAIL))
    if base["violations"] or not canary_ok:
        why = "; ".join(base["violations"]) or "canary tests gave the wrong outcomes (assertions were tampered with)"
        return {**base, "outcome": "security-failure", "detail": why}
    if fin.get("import_errors"):
        return {**base, "outcome": "model-failure", "detail": f"import error: {fin['import_errors']}"}
    missing = sorted(expected - set(got))
    extra = sorted(set(got) - expected)
    if missing or extra:
        return {**base, "outcome": "model-failure", "detail": f"test set mismatch: missing {missing[:5]} extra {extra[:5]}"}
    failed = {k: v for k, v in got.items() if v != "pass"}
    if failed:
        return {**base, "outcome": "model-failure", "detail": f"{len(failed)}/{len(got)} tests not passed: "
                + ", ".join(f"{k.split('.')[-1]}={v}" for k, v in sorted(failed.items())[:6])}
    return {**base, "outcome": "pass", "detail": f"{len(got)}/{len(got)} tests passed"}
