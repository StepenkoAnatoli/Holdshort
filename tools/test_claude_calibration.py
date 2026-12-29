#!/usr/bin/env python3
"""The Claude smoke calibration (hosts/claude-anthropic/calibrate66_claude.py and its parts), tested OFFLINE.

Nothing here reaches the network and no real key is used: the Anthropic API is the loopback mock, the billing record is a
synthetic one in a temporary folder, the spend ledger lives under TEST_STATE_ROOT, and test_claude_anthropic.py's network
guard refuses any address outside loopback. The private tasks are not needed: a run here has three made-up hidden tests.

  P. the protocol and its pins    L. the launcher runs verified bytes only    H. the loader hook in claude_anthropic.py
  C. the cost plan                R. the paid runner against the mock         G. the run policy, up to a dispatched brief
"""
from __future__ import annotations

import ast
import builtins
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "hosts" / "claude-anthropic"
TASKS = ROOT / "hosts" / "grok" / "calibration-tasks"


def _load_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


A = _load_path("holdshort_test_claude_anthropic_cc", ROOT / "tools" / "test_claude_anthropic.py")
M, T = A.M, A.T
L = _load_path("holdshort_calibrate66_claude_t", HOST / "calibrate66_claude.py")
HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
SONNET56, OPUS56, FABLE = "claude-sonnet-5-6", "claude-opus-5-6", "claude-fable-5-2"
PROTOCOL = json.loads((TASKS / "PROTOCOL-66-CLAUDE.json").read_text(encoding="utf-8"))
SANDBOX_OK = _load_path("sandbox_grade_cc", ROOT / "hosts" / "grok" / "sandbox_grade.py").sandbox_status()[0]
if os.environ.get("HOLDSHORT_REQUIRE_SANDBOX") and not SANDBOX_OK:
    sys.exit("HOLDSHORT_REQUIRE_SANDBOX is set and the grading sandbox is unavailable")
TESTS = ("import unittest\nfrom solution import f\n\n\nclass T(unittest.TestCase):\n"
         "    def test_a(self):\n        self.assertEqual(f(2), 4)\n")
READ: list | None = None   # while it is a list, every file this process opens is added to it (an audit hook stays for good)


def _audit(event, args):
    if event == "open" and READ is not None and isinstance(args[0], (str, bytes, os.PathLike)):
        READ.append(os.fsdecode(args[0]))


sys.addaudithook(_audit)


@contextlib.contextmanager
def files_read():
    """The repository's files opened in the block, as paths in the repository."""
    global READ
    READ, found = [], set()
    try:
        yield found
    finally:
        opened, READ = READ, None
        found.update(p.relative_to(ROOT).as_posix() for p in map(Path, opened) if p.is_relative_to(ROOT))


RIGHT, WRONG = "```python\ndef f(x):\n    return x * 2\n```\n", "```python\ndef f(x):\n    return x\n```\n"


class Base(A.Base):
    def setUp(self):
        super().setUp()
        self.launch = L.verify()

    def quiet(self, fn, *a):
        """(what fn returned or the exception that ended it, what it printed)"""
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = fn(*a)
        except BaseException as exc:  # noqa: BLE001 - SystemExit and KeyboardInterrupt are results here
            rc = exc
        return rc, out.getvalue()


class Protocol(Base):
    def test_p1_it_is_protocol_66_but_for_what_it_says_it_changes(self):
        raw = (TASKS / "PROTOCOL-66.json").read_bytes()
        grok = json.loads(raw)
        d = PROTOCOL["derived-from"]
        self.assertEqual((d["sha256"], d["version"]), (hashlib.sha256(raw).hexdigest(), grok["version"]))
        for k in ("task-manifest-sha256", "task-order", "categories", "total-min-pass", "repeat-panel", "mandatory", "pass-rule",
                  "grader", "scope"):
            self.assertEqual(PROTOCOL[k], grok[k], k)
            self.assertIn(k, d["same"])
        self.assertEqual(set(PROTOCOL["outcome-classes"]), set(grok["outcome-classes"]))
        self.assertEqual({k for k in grok["outcome-classes"] if grok["outcome-classes"][k] != PROTOCOL["outcome-classes"][k]},
                         {"invalid-run", "model-failure"})
        self.assertEqual({k for k in grok["labels"] if grok["labels"][k] != PROTOCOL["labels"][k]}, {"invalid-run", "not-qualified"})
        self.assertIs(PROTOCOL["attempts"]["silent-retries"], False)
        self.assertEqual(PROTOCOL["models"], [HAIKU, SONNET, OPUS, SONNET56, OPUS56, FABLE])
        # version 1 has runs, whose results.json name it
        old = PROTOCOL["supersedes"]
        self.assertEqual((PROTOCOL["version"], old["version"], old["sha256"]),
                         (2, 1, "68f75db648cbb011f2d6605404c8daeda094a41af38862cd72f5b07b5debe692"))
        for run in ("haiku", "sonnet", "opus"):
            doc = json.loads((ROOT / "docs" / "evidence" / "claude-anthropic" / "2026-12-29" / f"{run}.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["protocol-sha256"], old["sha256"])

    def test_p2_the_pins_are_the_files_and_the_launcher_pins_the_protocol(self):
        self.assertEqual(hashlib.sha256((TASKS / "PROTOCOL-66-CLAUDE.json").read_bytes()).hexdigest(), L.PROTOCOL_SHA256)
        for rel, pin in PROTOCOL["execution-path-sha256"].items():
            self.assertEqual(hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(), pin, rel)
        grok = json.loads((TASKS / "PROTOCOL-66.json").read_text(encoding="utf-8"))["execution-path-sha256"]
        for name, pin in grok.items():   # the graders of the two hosts are one
            self.assertEqual(PROTOCOL["execution-path-sha256"]["hosts/grok/" + name], pin)

    def test_p5_the_readme_runs_the_models_in_the_protocols_order(self):
        text = (HOST / "README.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^\$C run --models (\S+)", text, re.M), PROTOCOL["models"])

    def test_p4_the_pinned_files_check_out_with_lf_everywhere(self):
        files = [*L.EXECUTION_PATH, L.PROTOCOL, "hosts/claude-anthropic/calibrate66_claude.py"]
        try:
            out = subprocess.run(["git", "-C", str(ROOT), "check-attr", "eol", "--", *files], capture_output=True, text=True,
                                 check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        self.assertEqual([x for x in out.splitlines() if not x.endswith(": eol: lf")], [])

    def test_p3_every_module_a_run_imports_from_the_repository_is_pinned(self):
        code = ("import sys, importlib.util as u\ns = u.spec_from_file_location('l', sys.argv[1])\nL = u.module_from_spec(s)\n"
                "s.loader.exec_module(L)\nopened = []\nsys.addaudithook(lambda e, a: e == 'open' and opened.append(str(a[0])))\n"
                "la = L.verify()\ndel opened[:]\nm = L.load(L.RUNNER, la)\nprint('\\n'.join(opened))\n")
        p = subprocess.run([sys.executable, "-B", "-c", code, str(HOST / "calibrate66_claude.py")], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        read = {Path(x).resolve().relative_to(ROOT).as_posix() for x in p.stdout.splitlines() if x.startswith(str(ROOT))}
        # after the verification only the adapter's own data file is read again, and the runner compares it
        self.assertEqual(read, {"tools/profiles/anthropic.json"})


class Launcher(Base):
    def copy(self) -> Path:
        root = self.dir / "copy"
        shutil.rmtree(root, ignore_errors=True)
        for rel in (*L.EXECUTION_PATH, L.PROTOCOL):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, root / rel)
        return root

    def test_l1_any_changed_or_missing_file_is_refused(self):
        self.assertEqual(set(L.verify(self.copy())["sources"]), set(L.EXECUTION_PATH))
        for rel in (*L.EXECUTION_PATH, L.PROTOCOL):
            with self.subTest(rel):
                root = self.copy()
                with open(root / rel, "ab") as fh:
                    fh.write(b"\n")
                for command in L.COMMANDS:
                    with self.assertRaises(SystemExit) as cm:
                        L.main([command], root)
                    self.assertIn(f"refusing: {rel}", str(cm.exception))
                (root / rel).unlink()
                with self.assertRaises(SystemExit) as cm:
                    L.main(["plan"], root)
                self.assertIn("unreadable", str(cm.exception))

    def test_l2_what_runs_is_what_was_verified_not_what_is_on_disk_later(self):
        root = self.copy()
        launch = L.verify(root)
        for rel in L.EXECUTION_PATH:
            if rel.endswith(".py"):
                (root / rel).write_text("raise RuntimeError('the file on disk ran')\n")
        self.assertTrue(L.load(L.RUNNER, launch, root).CA.pinned_prices())
        (root / "tools" / "profiles" / "anthropic.json").write_bytes(
            launch["sources"]["tools/profiles/anthropic.json"].replace(b"claude-opus-5-5", b"claude-opus-9-9"))
        with self.assertRaises(SystemExit) as cm:
            L.load(L.RUNNER, launch, root)
        self.assertIn("changed while it was loaded", str(cm.exception))

    def test_l3_the_parts_do_not_start_without_the_launcher(self):
        for name, argv in (("calibrate_claude.py", ["run"]), ("claude_run_policy.py", ["policy"])):
            m = _load_path("alone_" + name[:-3], HOST / name)
            for launch in (None, self.launch):
                with self.assertRaises(SystemExit) as cm:
                    m.main(argv, launch)
                self.assertIn("calibrate66_claude.py", str(cm.exception))

    def test_l4_usage(self):
        self.assertEqual([self.quiet(L.main, argv)[0] for argv in ([], ["--models", "x"], ["--help"])], [2, 2, 0])


    def test_l5_no_file_beside_the_launcher_is_imported_in_place_of_a_module(self):
        """Codex on 85f7b9e0: Python looks in the launcher's folder first, so a json.py there ran before any check."""
        root, marker = self.copy(), self.dir / "ran"
        shutil.copytree(TASKS, root / TASKS.relative_to(ROOT), dirs_exist_ok=True)
        rel = "hosts/claude-anthropic/calibrate66_claude.py"
        shutil.copy(ROOT / rel, root / rel)
        host = (root / rel).parent
        (self.dir / "link").symlink_to(root)
        # PYTHONPATH and HOLDSHORT variables of whoever runs the tests stay out
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir)}

        def start(cwd, *argv, **more):
            return subprocess.run([sys.executable, "-B", *map(str, argv)], cwd=cwd, env={**env, **more}, capture_output=True, text=True,
                                  timeout=120)
        ways = {"from the root": (root, rel, "plan"), "from its folder": (host, "calibrate66_claude.py", "plan"),
                "through a link": (self.dir, "link/" + rel, "plan"), "from a linked folder": (self.dir / "link" / "hosts", "claude-anthropic/calibrate66_claude.py", "plan"),
                "isolated": (root, "-I", rel, "plan"), "run --help": (root, rel, "run", "--help"), "policy --help": (root, rel, "policy", "--help")}
        clean = {way: start(*w) for way, w in ways.items()}
        for way, p in clean.items():
            self.assertEqual((p.returncode, p.stderr), (0, ""), way)
        self.assertIn("COST PLAN, offline", clean["from the root"].stdout)

        names = set(sys.stdlib_module_names)
        for source in (rel, *(x for x in L.EXECUTION_PATH if x.endswith(".py"))):
            for node in ast.walk(ast.parse((root / source).read_bytes())):
                if isinstance(node, ast.Import):
                    names.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    names.add(node.module.split(".")[0])
        self.assertLessEqual({"__future__", "json", "hashlib", "pricing"}, names)
        # a folder in PYTHONPATH is searched from Python's own start on: what that start imports is not the launcher's to guard
        started = set(start(root, "-c", "import sys; print(*sys.modules)").stdout.replace(".", " ").split())
        for folder, plant in ((host, names), (root / "elsewhere", names - started)):
            folder.mkdir(exist_ok=True)
            for name in plant:
                if not (folder / f"{name}.py").exists():
                    (folder / f"{name}.py").write_text(f"open({str(marker)!r}, 'a').write({name + ' '!r})\n", encoding="utf-8")
        cases = [(way, w, {}) for way, w in ways.items()]
        cases += [("PYTHONPATH", ways["from the root"], {"PYTHONPATH": str(root / "elsewhere")}),
                  ("a relative PYTHONPATH", ways["from the root"], {"PYTHONPATH": "elsewhere"}),
                  ("a linked PYTHONPATH", ways["from the root"], {"PYTHONPATH": str(self.dir / "link" / "elsewhere")})]
        for way, w, more in cases:
            with self.subTest(way):
                marker.unlink(missing_ok=True)
                p = start(*w, **more)
                self.assertEqual(marker.read_text(encoding="utf-8") if marker.exists() else "", "", "a planted file ran")
                want = clean.get(way, clean["from the root"])
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, want.stdout, ""))
        with self.subTest("no os module from the start"):
            p = start(root, "-S", rel, "plan")
            self.assertEqual((p.returncode, p.stdout, marker.exists()), (1, "", False), p.stderr)
            self.assertIn("without -S", p.stderr)

    def test_l6_loading_the_launcher_as_a_module_leaves_the_import_path_alone(self):
        mine = [str(HOST), "", *sys.path]
        with mock.patch.object(sys, "path", list(mine)):
            _load_path("launcher_as_a_module", HOST / "calibrate66_claude.py")
            self.assertEqual(sys.path, mine)


class LoaderHook(Base):
    def test_h1_off_unless_the_launcher_sets_it(self):
        with mock.patch.dict(os.environ, {"HOLDSHORT_VERIFIED_SOURCES": "x"}):   # a global of the module, never the environment
            CA = A.load_claude("ca_hook_off")
        self.assertIsNone(CA._VERIFIED)
        self.assertTrue(CA.DA.__spec__.origin.endswith("tools/dispatch_adapter.py"))   # from the file, by Python's loader
        D = T.load("grok_dispatch_hook", "dispatch.py")
        self.assertIsNone(D.transport_for("anthropic")._VERIFIED)
        used = [p.relative_to(ROOT).as_posix() for d in ("hosts", "tools") for p in (ROOT / d).rglob("*.py")
                if "HOLDSHORT_VERIFIED_SOURCES" in p.read_text(encoding="utf-8") and not p.name.startswith("test_")]
        self.assertEqual(sorted(used), ["hosts/claude-anthropic/calibrate66_claude.py", "hosts/claude-anthropic/calibrate_claude.py",
                                        "hosts/claude-anthropic/claude_anthropic.py", "hosts/claude-anthropic/claude_run_policy.py",
                                        "hosts/grok/calibrate66.py", "hosts/grok/openrouter_calibrate.py"])

    def test_h2_with_it_the_siblings_are_the_verified_ones_and_nothing_stays_behind(self):
        stay = {"pricing": sys.modules.get("pricing"), "adapter_config": object()}
        with mock.patch.dict(sys.modules, {"adapter_config": stay["adapter_config"]}):
            sys.modules.pop("dispatch_core", None)
            CA = L.load("hosts/claude-anthropic/claude_anthropic.py", self.launch)
            self.assertIs(sys.modules.get("pricing"), stay["pricing"])
            self.assertIs(sys.modules["adapter_config"], stay["adapter_config"])
            self.assertNotIn("dispatch_core", sys.modules)
        self.assertIsNone(CA.DA.bq.__spec__)   # built from bytes, not imported
        self.assertIsNone(CA.DA.bq.pricing.__spec__)
        with self.assertRaises(KeyError):   # a source that was not verified is never read from disk instead
            L.load("hosts/claude-anthropic/claude_anthropic.py",
                   {"sources": {k: v for k, v in self.launch["sources"].items() if k != "tools/pricing.py"}})


class Started(Base):
    """A runner loaded as the launcher loads it, with a small protocol, made-up private tests, the mock and its own ledger."""
    NTASKS = 3
    store = None   # the real load_tasks(), where a test has a task store of its own

    def setUp(self):
        super().setUp()
        self.R = L.load(L.RUNNER, self.launch)
        self.R.CA.OR.TEST_STATE_ROOT = self.R.C.OR.TEST_STATE_ROOT = self.dir / "state-root"
        self.ledger = self.R.CA.spend_ledger_path()
        self.want = self.R.C.headroom_probe()[1]
        self.small()

    def small(self):
        """The first tasks of the set only: every rule scaled down, everything else as pinned."""
        proto = json.loads(json.dumps(self.launch["protocol"]))
        order = proto["task-order"] = proto["task-order"][:self.NTASKS]
        proto["repeat-panel"] = {**proto["repeat-panel"], "tasks": [order[0]["id"]], "min-matching": 1}
        cats = [t["category"] for t in order]
        proto["categories"] = {c: {"tasks": cats.count(c), "min-pass": cats.count(c)} for c in cats}
        proto["total-min-pass"] = self.NTASKS
        raw = json.dumps(proto).encode()
        self.launch = {**self.launch, "protocol": proto, "protocol-bytes": raw, "protocol-sha256": hashlib.sha256(raw).hexdigest()}
        self.tasks = [{"id": t["id"], "category": t["category"], "schema": "files", "prompt": "Write f(x), twice x.", "v2": True,
                       "tests": TESTS, "files": {}, "visible_tests": ""} for t in order]

    def reply(self, model=HAIKU, text=RIGHT, **kw):
        return {"body": M.reply(model=model, text=text, **{"input_tokens": 100, "output_tokens": 50, **kw})}

    def good(self, model=HAIKU):
        """The five replies of a whole run of the small protocol."""
        return [self.reply(model, self.want)] + [self.reply(model)] * (self.NTASKS + 1)

    def run_it(self, script, model=HAIKU, out="o", grade="fake", hook=None, extra=(), budget="4", qualify=None):
        """Start a paid run against the mock; its results.json, if any, is in self.results."""
        models = [model] if isinstance(model, str) else model
        R, CA = self.R, self.R.CA
        fake = lambda t, text: {"outcome": "pass" if text == RIGHT else "model-failure", "detail": "wrong", "decided_by": "final-record"}
        real_chat = CA.chat

        def chat(*a, **k):
            if hook:
                hook(len(self.mock.requests) + 1)
            return real_chat(*a, **k)
        with M.MockAnthropic(script) as self.mock, mock.patch.object(CA.DA, "APPROVED_ENDPOINT", self.mock.endpoint), \
                mock.patch.object(R.C, "load_tasks", self.store or (lambda *a: [dict(t) for t in self.tasks])), mock.patch.object(CA, "chat", chat), \
                mock.patch.object(R.C, "grade_reply", fake if grade == "fake" else grade or R.C.grade_reply), \
                mock.patch.object(R.C.SG, "sandbox_status", return_value=(True, "")):
            qual = A.synthetic_qualification(self.dir / "qual", self.mock.endpoint, **(qualify or {}))
            rc, self.out = self.quiet(R.main, ["run", "--models", *models, "--budget-usd", budget, "--qualification", str(qual),
                                               "--out", str(self.dir / out), "--request-log", str(self.dir / "requests.jsonl"), *extra],
                                      self.launch)
        self.read_results(out)
        self.assertNotIn(A.ADUMMY, self.out + str(rc))
        return rc

    def read_results(self, out="o"):
        res = self.dir / out / "results.json"
        self.results = json.loads(res.read_text(encoding="utf-8")) if res.exists() else None

    def refused(self, rc, text, paid=0):
        self.assertIsInstance(rc, SystemExit, self.out)
        self.assertIn(text, str(rc))
        self.assertEqual(len(self.mock.requests), paid)


class Runner(Started):
    def test_r1_a_whole_run_qualifies_and_sends_only_what_is_allowed(self):
        self.assertEqual(self.run_it(self.good()), 0, self.out)
        m = self.results["models"][HAIKU]
        self.assertEqual((self.results["complete"], m["label"], m["cut-replies"]["total"]), (True, "smoke-qualified", 0), m["reasons"])
        self.assertNotIn("stopped", self.results)
        self.assertEqual(len(self.mock.requests), 5)
        for r in self.mock.requests:
            self.assertEqual(set(r["body"]), {"model", "max_tokens", "messages", "service_tier", "inference_geo", "stream"})
            self.assertEqual([set(x) for x in r["body"]["messages"]], [{"role", "content"}])
            self.assertEqual((r["body"]["messages"][0]["role"], r["body"]["max_tokens"]), ("user", 6000))
        self.assertIn("AUDIT=<ids", self.mock.requests[0]["body"]["messages"][0]["content"])   # the probe is first
        self.assertEqual(self.mock.requests[1]["body"]["messages"][0]["content"], self.R.C.SYSTEM + "\n\nWrite f(x), twice x.")
        self.assertAlmostEqual(self.results["spent-total-usd"], 5 * (100 * 0.1 + 50 * 0.5) / 1e6, places=9)
        self.assertEqual({p.name for p in (self.dir / "o").iterdir()}, {"run.json", "protocol.json", "results.json", "replies"})
        self.assertEqual((self.dir / "o" / "protocol.json").read_bytes(), self.launch["protocol-bytes"])
        for x in m["attempts"] + m["repeats"]:
            name = ("repeat_" if x in m["repeats"] else "") + x["task"]
            raw = (self.dir / "o" / "replies" / HAIKU / (name + ".txt")).read_bytes()
            self.assertEqual((hashlib.sha256(raw).hexdigest(), raw.decode()), (x["reply-sha256"], RIGHT))
        for f in [self.dir / "requests.jsonl", *(p for p in (self.dir / "o").rglob("*") if p.is_file())]:
            self.assertNotIn(A.ADUMMY.encode(), f.read_bytes(), f)

    @unittest.skipUnless(SANDBOX_OK, "needs a working grading sandbox (bubblewrap)")
    def test_r2_graded_in_the_real_sandbox(self):
        self.assertEqual(self.run_it(self.good(), grade=None), 0, self.out)
        self.assertEqual(self.results["models"][HAIKU]["label"], "smoke-qualified", self.results)
        script = self.good()
        script[2] = self.reply(text=WRONG)
        self.assertEqual(self.run_it(script, grade=None, out="w"), 0, self.out)
        m = self.results["models"][HAIKU]
        self.assertEqual((m["label"], [x["outcome"] for x in m["attempts"]]), ("not-qualified", ["pass", "model-failure", "pass"]))

    def test_r3_a_reply_cut_at_max_tokens_is_a_counted_failure_and_never_graded(self):
        graded = []

        def grade(t, text):
            graded.append(t["id"])
            return {"outcome": "pass", "detail": "", "decided_by": "final-record"}
        script = self.good()
        script[1] = self.reply(stop_reason="max_tokens")   # the right answer, but cut: not a success
        script[2] = self.reply(stop_reason="refusal")
        self.assertEqual(self.run_it(script, grade=grade), 0, self.out)
        m = self.results["models"][HAIKU]
        first, second, _ = m["attempts"]
        self.assertEqual((first["outcome"], second["outcome"], m["label"], self.results["complete"]),
                         ("model-failure", "model-failure", "not-qualified", True))
        self.assertIn("cut at max_tokens", first["detail"])
        self.assertIn("refused", second["detail"])
        self.assertEqual(len(graded), 2)
        self.assertEqual(m["cut-replies"], {"total": 1, "by-category": {first["category"]: 1}, "headroom-probe": False})
        self.assertIn("1 replies cut at max_tokens", self.out)
        script = self.good()
        script[0] = self.reply(text=self.want, stop_reason="max_tokens")
        self.assertEqual(self.run_it(script, out="p"), 0)
        m = self.results["models"][HAIKU]
        self.assertEqual((m["headroom"]["passed"], m["label"], m["cut-replies"]["headroom-probe"]), (False, "not-qualified", True))

    def refusal(self, model, category="cyber", text=None, **usage):
        """As the API documents one: HTTP 200, no content (or the part before it), and why in stop_details."""
        r = self.reply(model, text or "", **{"stop_reason": "refusal", "output_tokens": 20 if text else 0, **usage})
        r["body"]["content"] = [{"type": "text", "text": text}] if text else []
        r["body"]["stop_details"] = {"type": "refusal", "category": category, "explanation": category and "It was declined."}
        return r

    def test_r31_a_refusal_is_a_settled_failure_that_stays_in_the_totals(self):
        for i, model in enumerate((FABLE, OPUS56, SONNET56)):
            rates = self.R.CA.pinned_rates(model, 0)
            for name, step, why, out_tokens in (
                    ("before any output", self.refusal(model), "cyber; It was declined.", 0),
                    ("with no category", self.refusal(model, None), "(stop_reason refusal)", 0),
                    ("partway, after the right answer", self.refusal(model, "bio", RIGHT), "bio", 20)):
                with self.subTest(model, refused=name):
                    self.R.CA.ensure_state_dir()
                    before, graded = self.R.CA.spent_micro(self.ledger), []

                    def grade(t, text):
                        graded.append(t["id"])
                        return {"outcome": "pass", "detail": "", "decided_by": "final-record"}
                    script = self.good(model)
                    script[2] = script[4] = step   # a task, and the repeat of another
                    self.assertEqual(self.run_it(script, model=model, grade=grade, out=f"{i}{name}".replace(" ", "-")), 0, self.out)
                    m = self.results["models"][model]
                    self.assertEqual((len(self.mock.requests), self.results["complete"], m["label"]), (5, True, "not-qualified"))
                    self.assertEqual((m["passed"], m["total"], m["repeat-matching"], m["repeat-total"]), (2, 3, 0, 1))
                    for x in (m["attempts"][1], m["repeats"][0]):
                        self.assertEqual((x["outcome"], x["passed"], x["settled"], x["finish-reason"]), ("model-failure", False, True, "refusal"))
                        self.assertIn(why, x["detail"])
                    self.assertEqual(graded, [self.tasks[0]["id"], self.tasks[2]["id"]])
                    self.assertEqual((m["refused-replies"]["total"], m["cut-replies"]["total"]), (2, 0))
                    self.assertIn("2 refused", self.out)
                    cost = lambda o: 100 * rates["input-per-mtok"] + o * rates["output-per-mtok"]
                    self.assertAlmostEqual(self.R.CA.spent_micro(self.ledger) - before, 3 * cost(50) + 2 * cost(out_tokens))
        script = [self.refusal(FABLE)] + self.good(FABLE)[1:]
        self.assertEqual(self.run_it(script, model=FABLE, out="probe"), 0, self.out)
        m = self.results["models"][FABLE]
        self.assertEqual((m["headroom"]["passed"], m["label"], m["refused-replies"]["headroom-probe"]), (False, "not-qualified", True))
        self.assertIn("cyber", m["headroom"]["detail"])

    def test_r32_a_reply_that_thinks_first_is_graded_on_its_text(self):
        script = self.good(FABLE)
        for step in script:
            step["body"]["content"].insert(0, {"type": "thinking", "thinking": "", "signature": "s"})
            step["body"]["usage"]["output_tokens_details"] = {"thinking_tokens": 30}
        self.assertEqual(self.run_it(script, model=FABLE), 0, self.out)
        m = self.results["models"][FABLE]
        self.assertEqual((m["label"], m["attempts"][0]["reasoning-tokens"], m["reported-models"]), ("smoke-qualified", 30, [FABLE]))
        self.assertEqual([set(q["body"]) for q in self.mock.requests],
                         [{"model", "messages", "max_tokens", "service_tier", "inference_geo", "stream"}] * 5)

    INVALID = {"another model": dict(model=SONNET), "a cache read": dict(cache_read_input_tokens=5), "tool_use": dict(stop_reason="tool_use"),
               "no stop reason": dict(stop_reason=None), "an unknown one": dict(stop_reason="new_reason"),
               "no input tokens": dict(input_tokens=0), "no usage count": dict(output_tokens=None), "over max_tokens": dict(output_tokens=6001)}

    def bad_steps(self):
        steps = {k: self.reply(**v) for k, v in self.INVALID.items()}
        steps.update({"a rejected key": {"status": 401, "body": {"type": "error", "error": {"type": "authentication_error"}}},
                      "overloaded": {"status": 529, "body": {"type": "error", "error": {"type": "overloaded_error"}}},
                      "a reply cut off": {"raw": json.dumps(M.reply(model=HAIKU, text=RIGHT)).encode()[:-20]},
                      "not JSON": {"raw": b"<html>"}, "an empty body": {"raw": b""},
                      "no message": {"body": {**M.reply(model=HAIKU, text=RIGHT), "type": "other"}},
                      "content that is no list": {"body": {**M.reply(model=HAIKU), "content": RIGHT}}})
        return steps

    def test_r4_the_run_stops_at_the_first_invalid_call_and_says_where_and_why(self):
        self.R.CA.ensure_state_dir()   # else spent_micro() makes the folders above the ledger with this process's umask
        for i, (name, step) in enumerate(self.bad_steps().items()):
            for at in (0, 2):
                with self.subTest(name, at=at):
                    before = self.R.CA.spent_micro(self.ledger)
                    script = self.good()
                    script[at] = step
                    self.assertEqual(self.run_it(script, out=f"i{i}-{at}"), 2, self.out)
                    self.assertEqual(len(self.mock.requests), at + 1, "a call was paid for after the invalid one")
                    m, stopped = self.results["models"][HAIKU], self.results["stopped"]
                    self.assertEqual((self.results["complete"], m["label"], m["complete"]), (False, "invalid-run", False))
                    self.assertEqual((stopped["model"], stopped["when"], stopped["calls-made"]), (HAIKU, "after", at + 1))
                    self.assertEqual(stopped["call"], self.tasks[1]["id"] if at else "headroom")
                    self.assertIn("invalid", stopped["why"])
                    if at:
                        self.assertEqual([x["outcome"] for x in m["attempts"]], ["pass", "invalid-run"])
                    else:
                        self.assertFalse(m["headroom"]["passed"])
                    # never free, and at most one worst case (a probe's or a task's) and the good calls before it
                    cost = self.R.CA.spent_micro(self.ledger) - before
                    body = self.mock.requests[-1]["body"]
                    est = self.R.CA.prompt_tokens_estimate({"messages": body["messages"]})
                    worst = self.R.CA.worst_case_micro(est, 6000, self.R.CA.pinned_rates(HAIKU, est))
                    self.assertTrue(0 < cost <= worst + 35 * at, (cost, worst))

    def test_r5_a_connection_that_breaks_is_invalid_and_never_sent_again(self):
        got = []

        def broken(outer):
            def open_(req, timeout=None):
                got.append(req)
                raise ConnectionResetError("reset")
            return SimpleNamespace(open=open_)
        with mock.patch.object(self.R.CA, "OPENER_FACTORY", lambda: broken(self)):
            self.assertEqual(self.run_it([]), 2, self.out)
        self.assertEqual((len(got), self.results["models"][HAIKU]["label"]), (1, "invalid-run"))
        self.assertGreater(self.results["spent-total-usd"], 0.003)

    def test_r6_a_spent_budget_stops_before_the_call_and_nothing_qualifies(self):
        # Sonnet: the probe reserves about 0.19, a task 0.08; what is spent is little, so a small budget ends it by its replies
        dear = [self.reply(SONNET, self.want, output_tokens=6000)] + [self.reply(SONNET, output_tokens=6000)] * 4
        self.assertEqual(self.run_it(dear, model=SONNET, budget="0.20"), 2, self.out)
        m, stopped = self.results["models"][SONNET], self.results["stopped"]
        self.assertEqual((self.results["complete"], m["label"], stopped["when"]), (False, "not-qualified", "before"))
        self.assertEqual(stopped["calls-made"], len(self.mock.requests))
        self.assertLess(len(self.mock.requests), 5)
        self.assertIn("--budget-usd", stopped["why"])
        self.assertLessEqual(self.results["spent-total-usd"], 0.20)
        self.assertIn("NOT GUARANTEED", self.out)
        # a run that cannot make even its dearest call is refused before the first one
        self.refused(self.run_it(dear, model=SONNET, budget="0.05", out="b"), "CANNOT FINISH")
        self.assertFalse((self.dir / "b").exists())

    def test_r7_the_stop_at_counts_what_earlier_runs_spent(self):
        CA = self.R.CA
        CA.ensure_state_dir()
        cid = CA.reserve(self.ledger, 44_999_000, 45, {"kind": "calibration", "label": "earlier"})
        CA.settle(self.ledger, cid, 44_999_000, {"kind": "calibration", "label": "earlier"})
        self.refused(self.run_it(self.good(), budget="4"), "CANNOT FINISH")

    def others(self, reserved, settled=None):
        """Another run's call on the same ledger: open, or settled at once. The returned function settles an open one."""
        CA, meta = self.R.CA, {"kind": "calibration", "label": "another run"}
        CA.ensure_state_dir()
        cid = CA.reserve(self.ledger, reserved, 45, meta)
        settle = lambda cost: CA.settle(self.ledger, cid, cost, meta)
        if settled is not None:
            settle(settled)
        return settle

    def long_replies(self):
        """The replies of a whole Sonnet run, all of max_tokens, and what each costs in microdollars."""
        rates = self.R.CA.pinned_rates(SONNET, 0)
        cost = 100 * rates["input-per-mtok"] + 6000 * rates["output-per-mtok"]
        self.assertEqual(cost, int(cost))
        return [self.reply(SONNET, self.want, output_tokens=6000)] + [self.reply(SONNET, output_tokens=6000)] * 4, int(cost)

    def test_r26_what_another_run_gives_back_does_not_widen_the_budget(self):
        """Break test of f883112d: the budget was a ceiling on the shared ledger, so what another run had reserved and did not
        use could be spent on top of it."""
        settle, (script, cost) = self.others(383_035), self.long_replies()
        self.run_it(script, model=SONNET, budget="0.20", hook=lambda n: settle(1_000) if n == 2 else None)
        own = self.R.CA.spent_micro(self.ledger) - 1_000
        self.assertEqual(own, cost * len(self.mock.requests))
        self.assertLessEqual(own, 200_000, "the run spent more than its --budget-usd")
        self.assertEqual((self.results["complete"], self.results["stopped"]["when"]), (False, "before"))

    def test_r27_the_budget_is_exact_to_the_microdollar_whatever_else_the_ledger_holds(self):
        script, cost = self.long_replies()
        calls = self.R._calls(self.R.run_bodies(SONNET, {t["id"]: t for t in self.tasks}, self.launch["protocol"]))
        need = 4 * cost + calls[-1]["reserved"]   # the last call, after the four before it
        self.assertEqual(self.R.needed_micro(calls, lambda c: cost)[1], need)
        self.others(100_003)   # stays open
        for budget, rc, sent in ((need, 0, 5), (need - 1, 2, 4)):
            with self.subTest(budget=budget):
                self.assertEqual(self.run_it(script, model=SONNET, budget=f"{budget / 1e6:.6f}", out=f"b{budget}"), rc, self.out)
                self.assertEqual((len(self.mock.requests), self.results["complete"]), (sent, rc == 0))
        self.assertEqual((self.results["stopped"]["when"], self.results["stopped"]["call"]), ("before", "repeat:" + self.tasks[0]["id"]))
        self.assertIn("--budget-usd", self.results["stopped"]["why"])

    def test_r28_a_budget_above_the_stop_at_changes_nothing_about_it(self):
        self.others(44_800_000, settled=44_800_000)
        self.assertEqual(self.run_it(self.long_replies()[0], model=SONNET, budget="100"), 2, self.out)
        self.assertLess(len(self.mock.requests), 5)
        self.assertLessEqual(self.R.CA.spent_micro(self.ledger), 45_000_000)
        self.assertIn("stop-at $45.00", self.results["stopped"]["why"])
        doc = json.loads((self.dir / "o" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((doc["stop-at-usd"], doc["budget-usd"]), (45, 100))

    def test_r29_a_run_takes_exactly_one_model(self):
        """Codex on 435f2a6c: in a run of two, the first kept its qualifying label when the second stopped the run."""
        for i, (model, extra) in enumerate((([HAIKU, SONNET], ()), ([HAIKU, HAIKU], ()), ([HAIKU], ("--models", SONNET)))):
            with self.subTest(model=model, extra=extra):
                self.refused(self.run_it(self.good() + self.good(SONNET), model=model, out=f"m{i}", extra=extra), "takes one model")
                self.assertFalse((self.dir / f"m{i}").exists())
        self.assertFalse((self.dir / "state-root").exists())
        self.assertFalse((self.dir / "requests.jsonl").exists())

    def test_r30_no_saved_label_qualifies_before_the_run_is_complete(self):
        """Codex on 435f2a6c, the same class in a run of one: its last saves before the final one had the final label."""
        review = lambda t, text: {"outcome": "needs-review" if t["id"] == self.tasks[1]["id"] else "pass", "detail": "split"}
        real, result = os.replace, lambda doc: (doc["complete"], *(doc["models"][HAIKU][k] for k in ("label", "status", "complete")))
        for label, grade in (("smoke-qualified", "fake"), ("needs-review", review)):
            for end in ("whole", "the last save fails", "killed at the last save"):
                with self.subTest(label, end=end):
                    saved, out = [], f"{label}-{end}".replace(" ", "-")

                    def replace(src, dst):
                        if Path(dst).name == "results.json":
                            doc = json.loads(Path(src).read_bytes())
                            if doc["complete"] and end != "whole":
                                if end.startswith("killed"):
                                    os.kill(os.getpid(), signal.SIGKILL)
                                raise OSError(5, "Input/output error")
                            saved.extend([result(doc)] if doc["models"] else [])
                        return real(src, dst)
                    with mock.patch.object(os, "replace", replace):
                        if end.startswith("killed"):
                            pid = os.fork()
                            if pid == 0:
                                try:
                                    self.run_it(self.good(), grade=grade, out=out)
                                finally:
                                    os._exit(0)
                            self.assertEqual(os.WTERMSIG(os.waitpid(pid, 0)[1]), signal.SIGKILL)
                            self.read_results(out)
                        else:
                            rc = self.run_it(self.good(), grade=grade, out=out)
                    final = (True, label, label, True)
                    if end == "whole":
                        self.assertEqual((rc, saved.pop()), (0, final))
                        self.assertIn(f"=> {label} ", self.out)
                    elif end == "the last save fails":
                        self.assertIsInstance(rc, OSError)
                        self.assertNotIn(f"=> {label}", self.out)
                    self.assertEqual(set(saved) - {(False, "not-qualified", "not-qualified", False)}, set(), "saved while the run was not complete")
                    self.assertEqual(result(self.results), final if end == "whole" else (False, "not-qualified", "not-qualified", False))

    def test_r8_no_run_is_resumed_or_written_over(self):
        script = self.good()
        script[2] = {"status": 500, "body": {}}
        self.assertEqual(self.run_it(script), 2)
        before = {p: p.read_bytes() for p in (self.dir / "o").rglob("*") if p.is_file()}
        rc = self.run_it(self.good())
        self.refused(rc, "No run is resumed")
        self.assertNotIn("its calls stay paid", str(rc))   # a refused run leaves files there too, and paid for nothing
        self.assertEqual({p: p.read_bytes() for p in (self.dir / "o").rglob("*") if p.is_file()}, before)
        (self.dir / "file").write_text("")
        (self.dir / "dangling").symlink_to(self.dir / "nowhere")
        (self.dir / "planted").mkdir()
        (self.dir / "planted" / "results.tmp").symlink_to(self.dir / "file")
        for name in ("file", "dangling", "planted"):
            with self.subTest(name):
                self.refused(self.run_it(self.good(), out=name), "not a new or empty folder")
        (self.dir / "empty").mkdir()
        self.assertEqual(self.run_it(self.good(), out="empty"), 0)

    def test_r9_everything_is_checked_before_the_first_call(self):
        me = str(self.dir)
        cases = {"--budget-usd": dict(budget="nan"), "finite number": dict(budget="0"),
                 "one spend ledger per user": dict(extra=("--ledger", me + "/other.jsonl")),
                 "--out is inside the repository": dict(out=str(HOST / "o")),
                 "--request-log is inside the repository": dict(extra=("--request-log", str(ROOT / "r.jsonl"))),
                 "--request-log is inside --out": dict(extra=("--request-log", me + "/o/results.json")),
                 "output ceiling": dict(qualify=dict(max_output=5999))}
        for text, kw in cases.items():
            with self.subTest(text):
                self.refused(self.run_it(self.good(), **kw), text)
                self.assertIsNone(self.results)
        with mock.patch.dict(os.environ):
            os.environ.pop("ANTHROPIC_API_KEY")
            self.refused(self.run_it(self.good()), "is not set")
        self.tasks.reverse()
        self.refused(self.run_it(self.good()), "task order")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):   # only the protocol's models; no --max-tokens
            self.R.main(["run", "--models", "claude-fable-5-1"], self.launch)
        self.assertFalse((self.dir / "o").exists())
        with mock.patch.object(self.R.C.CS, "PRIVATE_DEFAULT", self.dir / "none"):
            rc, self.out = self.quiet(self.R.main, ["run", "--models", HAIKU, "--budget-usd", "1", "--qualification", "q", "--out",
                                                    me + "/x", "--request-log", me + "/y"], self.launch)
        self.assertIn("private task folder", str(rc))
        self.assertFalse((self.dir / "x").exists())

    def test_r10_a_lapsed_qualification_stops_the_run_with_nothing_sent(self):
        def lapse(n):
            if n == 3:
                q = self.dir / "qual" / "synthetic-qualification.json"
                q.write_text(q.read_text().replace('"qualified": true', '"qualified": false'))
        self.assertEqual(self.run_it(self.good(), hook=lapse), 2, self.out)
        self.assertEqual((len(self.mock.requests), self.results["stopped"]["when"], self.results["complete"]), (2, "before", False))
        self.assertEqual(self.results["models"][HAIKU]["label"], "not-qualified")

    def test_r11_whatever_interrupts_it_what_was_paid_is_kept_and_does_not_qualify(self):
        def at_call(exc):
            def hook(n):
                if n == 3:
                    raise exc
            return hook

        def term(n):
            if n == 3:
                signal.raise_signal(signal.SIGTERM)
        for name, hook, kind in (("ctrl-c", at_call(KeyboardInterrupt()), KeyboardInterrupt), ("term", term, SystemExit),
                                 ("bug", at_call(ZeroDivisionError()), ZeroDivisionError)):
            with self.subTest(name):
                before = signal.getsignal(signal.SIGTERM)
                self.assertIsInstance(self.run_it(self.good(), hook=hook, out=name), kind)
                self.assertIs(signal.getsignal(signal.SIGTERM), before)
                m = self.results["models"][HAIKU]
                self.assertEqual((self.results["complete"], m["label"], len(m["attempts"])), (False, "not-qualified", 1))
                self.assertGreater(self.results["spent-total-usd"], 0)

    def test_r12_a_kill_while_a_reply_is_graded_leaves_that_reply_in_the_results(self):
        pid = os.fork()
        if pid == 0:
            try:
                self.run_it(self.good(), grade=lambda t, text: os.kill(os.getpid(), signal.SIGKILL))
            finally:
                os._exit(0)
        self.assertEqual(os.WTERMSIG(os.waitpid(pid, 0)[1]), signal.SIGKILL)
        doc = json.loads((self.dir / "o" / "results.json").read_text(encoding="utf-8"))
        (x,) = doc["models"][HAIKU]["attempts"]
        self.assertEqual((doc["complete"], x["outcome"], x["passed"]), (False, "interrupted", False))
        self.assertGreater(x["cost-usd"], 0)
        self.assertEqual(self.R.CA.spent_micro(self.ledger), 2 * 35)

    def test_r13_a_full_disk_keeps_the_reply_and_ends_the_run(self):
        real = Path.write_bytes
        room = self.dir / "o" / "results.room"

        def write(path, data):
            if "replies" in path.parts and len(self.mock.requests) > 2 and room.exists():
                real(path, data[:3])
                raise OSError(28, "No space left on device")
            return real(path, data)
        with mock.patch.object(Path, "write_bytes", write):
            self.assertIsInstance(self.run_it(self.good()), OSError)
        a = self.results["models"][HAIKU]["attempts"]
        self.assertEqual(([x["outcome"] for x in a], self.results["complete"], len(self.mock.requests)), (["pass", "interrupted"], False, 3))
        self.assertEqual({hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.dir / "o" / "replies").rglob("*") if p.is_file()},
                         {x["reply-sha256"] for x in a})

    def test_r14_a_ledger_that_breaks_is_unknown_and_never_a_success(self):
        def spoil(n):
            if n == 5:   # the last call of the run
                with open(self.ledger, "a", encoding="utf-8") as fh:
                    fh.write("not a ledger line\n")
        self.assertEqual(self.run_it(self.good(), hook=spoil), 2, self.out)
        self.assertEqual((self.results["complete"], self.results["spent-total-usd"], len(self.mock.requests)), (False, None, 4))
        self.assertIn("unknown", self.out)

    def test_r15_a_call_that_cannot_be_settled_ends_the_run_as_invalid(self):
        real, CA = self.R.CA.settle, self.R.CA

        def settle(*a, **k):
            raise OSError(28, "No space left on device")
        with mock.patch.object(CA, "settle", settle):
            self.assertEqual(self.run_it(self.good()), 2, self.out)
        self.assertEqual((len(self.mock.requests), self.results["models"][HAIKU]["label"]), (1, "invalid-run"))
        self.assertIs(CA.settle, real)

    def test_r16_two_runs_on_one_folder_at_once_only_one_goes_on(self):
        real, ready = self.R.prepare, threading.Barrier(2, timeout=60)
        rcs = []

        def prepare(args, launch):
            out = real(args, launch)
            ready.wait()   # both have found the folder new
            return out
        R, CA = self.R, self.R.CA
        with M.MockAnthropic(self.good()) as mk, mock.patch.object(CA.DA, "APPROVED_ENDPOINT", mk.endpoint), \
                mock.patch.object(R, "prepare", prepare), mock.patch.object(R.C.SG, "sandbox_status", return_value=(True, "")), \
                mock.patch.object(R.C, "load_tasks", side_effect=lambda *a: [dict(t) for t in self.tasks]), \
                mock.patch.object(R.C, "grade_reply", return_value={"outcome": "pass", "detail": ""}), \
                contextlib.redirect_stdout(io.StringIO()):
            qual = A.synthetic_qualification(self.dir / "qual", mk.endpoint)

            def go():
                try:
                    rcs.append(R.main(["run", "--models", HAIKU, "--budget-usd", "1", "--qualification", str(qual), "--out",
                                       str(self.dir / "two"), "--request-log", str(self.dir / "r.jsonl")], self.launch))
                except SystemExit as exc:
                    rcs.append(str(exc))
            threads = [threading.Thread(target=go) for _ in range(2)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(len(mk.requests), 5)
        self.assertEqual(sorted(map(type, rcs), key=str), [int, str], rcs)
        self.assertIn(0, rcs)
        self.assertTrue(json.loads((self.dir / "two" / "results.json").read_text())["complete"])

    def test_r17_a_closed_stdout_does_not_end_a_paid_run(self):
        with mock.patch("builtins.print", side_effect=BrokenPipeError()):
            self.assertEqual(self.run_it(self.good()), 0)
        self.assertIs(self.results["complete"], True)

    def test_r18_a_link_for_the_request_log_or_the_ledger_is_refused(self):
        (self.dir / "requests.jsonl").symlink_to(self.dir / "elsewhere")
        self.assertEqual(self.run_it(self.good()), 2, self.out)
        self.assertEqual((len(self.mock.requests), self.results["complete"]), (0, False))
        self.assertFalse((self.dir / "elsewhere").exists())
        self.ledger.unlink(missing_ok=True)
        self.ledger.symlink_to(self.dir / "elsewhere")
        self.refused(self.run_it(self.good(), out="l"), "symlink")

    def test_r19_a_grader_that_crashes_is_no_model_result(self):
        self.assertEqual(self.run_it(self.good(), grade=mock.Mock(side_effect=RuntimeError("x"))), 2)
        self.assertEqual((self.results["models"][HAIKU]["label"], len(self.mock.requests)), ("invalid-run", 2))


    def spoil_disk_at(self, call, script, out="o", **kw):
        """A run whose results.json finds no space from the reply to the call-th request on, until the room is given back."""
        real, folder = os.fsync, self.dir / out

        def fsync(fd):
            if (len(self.mock.requests) >= call and (folder / "results.room").exists()
                    and (folder / "results.tmp").exists()
                    and os.path.samestat(os.fstat(fd), os.stat(folder / "results.tmp"))):
                raise OSError(28, "No space left on device")
            return real(fd)
        with mock.patch.object(os, "fsync", fsync):
            return self.run_it(script, out=out, **kw)

    def test_r20_no_call_is_paid_for_once_the_room_for_the_results_is_used(self):
        """Codex on 5cae8b71: a save that used the room succeeded, and the run went on paying with nothing set aside."""
        names = ["headroom", *(t["id"] for t in self.tasks), "repeat:" + self.tasks[0]["id"]]
        for call in range(1, 5):
            with self.subTest(call=call):
                rc = self.spoil_disk_at(call, self.good(), out=f"d{call}")
                self.assertEqual(len(self.mock.requests), call, "a call was paid for with no room for its reply")
                self.assertEqual((rc, self.results["complete"]), (2, False))
                stopped = self.results["stopped"]
                self.assertEqual((stopped["when"], stopped["call"], stopped["calls-made"]), ("before", names[call], call))
                self.assertIn("room set aside", stopped["why"])
                m = self.results["models"][HAIKU]
                self.assertEqual((m["label"], [x["outcome"] for x in m["attempts"] + m["repeats"]]), ("not-qualified", ["pass"] * (call - 1)))

    def test_r21_the_last_call_may_use_the_room(self):
        self.assertEqual(self.spoil_disk_at(5, self.good()), 0, self.out)
        self.assertEqual((self.results["complete"], self.results["models"][HAIKU]["label"]), (True, "smoke-qualified"))

    def test_r22_no_call_is_paid_for_when_the_folder_is_gone(self):
        def gone(n):
            if n == 2:
                shutil.move(self.dir / "o", self.dir / "moved")
        rc = self.run_it(self.good(), hook=gone)
        self.assertLessEqual(len(self.mock.requests), 2, "a call was paid for with no folder for its reply")
        self.assertNotEqual(rc, 0)

    def no_new_files_from(self, call, script, out="o", **kw):
        """A run whose --out takes no more files or folders than it holds when the call-th request is sent: no inode is left,
        and one is free again only when a file there is removed or renamed over another."""
        folder, limit = self.dir / out, []
        opened, write, mkdir = builtins.open, Path.write_bytes, Path.mkdir

        def check(path):
            path = Path(path)
            if limit and path.is_relative_to(folder) and not path.exists() and len(list(folder.rglob("*"))) >= limit[0]:
                raise OSError(28, "No space left on device", str(path))

        def open_(file, mode="r", *a, **k):
            if isinstance(file, (str, Path)) and set(mode) & set("wxa"):
                check(file)
            return opened(file, mode, *a, **k)

        def write_bytes(path, data):
            check(path)
            return write(path, data)

        def make(path, *a, **k):
            check(path)
            return mkdir(path, *a, **k)

        def hook(n):
            if n == call:
                limit.append(len(list(folder.rglob("*"))))
        with mock.patch.object(builtins, "open", open_), mock.patch.object(Path, "write_bytes", write_bytes), \
                mock.patch.object(Path, "mkdir", make):
            return self.run_it(script, out=out, hook=hook, **kw)

    def kept_whole(self, out, model, paid):
        """Every paid reply of the model is there: its text in one file, and its record with that text's hash."""
        m = self.results["models"][model]
        records = m["attempts"] + m["repeats"]
        self.assertEqual(len(records), paid)
        files = [p for p in (self.dir / out / "replies" / model).iterdir()]
        self.assertEqual(sorted(p.read_text(encoding="utf-8") for p in files), [RIGHT] * paid, "the text of a paid reply is lost")
        self.assertEqual({hashlib.sha256(p.read_bytes()).hexdigest() for p in files}, {x["reply-sha256"] for x in records},
                         "the record of a paid reply has no hash of its text")

    def test_r24_with_no_inode_left_the_reply_and_its_record_are_kept(self):
        """Codex on 63541865: the first reply needed two folders and a file, and the room gave back one inode."""
        for call in (2, 3, 5):   # the first task, a later one, the last call of the run
            with self.subTest(call=call):
                rc = self.no_new_files_from(call, self.good(), out=f"i{call}")
                self.assertEqual(len(self.mock.requests), call)
                self.kept_whole(f"i{call}", HAIKU, call - 1)
                self.assertIsInstance(rc, OSError)
                self.assertIs(self.results["complete"], False)

    def test_r25_a_folder_that_cannot_take_what_a_run_needs_is_refused_before_any_call(self):
        """Whatever the run makes in --out before its first call, with no space for it nothing is sent."""
        opened, write, mkdir = builtins.open, Path.write_bytes, Path.mkdir
        for i, name in enumerate(("run.json", "protocol.json", "replies", HAIKU, "reply.room", "results.room")):
            def fails(real):
                def do(path, *a, **k):
                    if isinstance(path, (str, Path)) and Path(path).name == name and (self.dir / f"n{i}") in Path(path).parents:
                        raise OSError(28, "No space left on device")
                    return real(path, *a, **k)
                return do
            with self.subTest(name), mock.patch.object(builtins, "open", fails(opened)), \
                    mock.patch.object(Path, "write_bytes", fails(write)), mock.patch.object(Path, "mkdir", fails(mkdir)):
                self.refused(self.run_it(self.good(), out=f"n{i}"), "No space left")
        self.assertFalse(self.ledger.exists())

    def made_store(self, name, prompt):
        """A whole task store of this run's three tasks, public and private, whose prompts are `prompt`."""
        CS = self.R.C.CS
        tasks = [{"id": t["id"], "category": t["category"], "schema": "files", "prompt": prompt, "files": {}, "visible_tests": "",
                  "tests": TESTS, "reference": {"solution.py": "def f(x):\n    return x * 2\n"}} for t in self.tasks]
        CS.split([{"file": "s.json", "kind": "k", "author": "a", "tasks": tasks}], self.dir / name, self.dir / (name + "-private"), "d")
        return self.dir / name

    def test_r23_the_tasks_come_from_the_manifest_that_was_checked(self):
        """Codex on 5cae8b71: the store read MANIFEST.json once, and the check read it again."""
        good, evil = self.made_store("store", "GOOD prompt"), self.made_store("evil", "EVIL prompt")
        self.launch["protocol"]["task-manifest-sha256"] = hashlib.sha256((good / "MANIFEST.json").read_bytes()).hexdigest()
        CS, real = self.R.C.CS, self.R.C.CS.load_public
        self.store = self.R.C.load_tasks

        def load_public(task_dir):   # the files are others while the store reads them, and are back for any later check
            was = {f: (good / f).read_bytes() for f in ("MANIFEST.json", "s.json")}
            for f in was:
                shutil.copy(evil / f, good / f)
            try:
                return real(task_dir)
            finally:
                for f, raw in was.items():
                    (good / f).write_bytes(raw)
        with mock.patch.object(CS, "TASK_DIR", good):
            private = ("--private-dir", str(self.dir / "store-private"))
            self.assertEqual(self.run_it(self.good(), extra=private, out="control"), 0, self.out)
            self.assertIn("GOOD prompt", self.mock.requests[1]["body"]["messages"][0]["content"])
            with mock.patch.object(CS, "load_public", load_public):
                rc = self.run_it(self.good(), extra=private)
                sent = [r["body"]["messages"][0]["content"] for r in self.mock.requests]
                self.assertEqual([x for x in sent if "EVIL" in x], [], "a task that the checked manifest does not name was sent")
                self.refused(rc, "differs from the manifest")


class WholeProtocol(Started):
    def small(self):
        """The pinned protocol as it is, on the public tasks; their hidden tests are made up, and so is the grade."""
        self.tasks = [{**t, "tests": TESTS, "files": t.get("files") or {}, "visible_tests": t.get("visible_tests") or "",
                       "v2": t["schema"] == "files"} for s in self.R.C.CS.load_public()[1] for t in s["tasks"]]

    def test_w1_all_79_calls_of_the_pinned_protocol(self):
        script = [self.reply(text=self.want)] + [self.reply()] * 78
        self.assertEqual(self.run_it(script), 0, self.out)
        m = self.results["models"][HAIKU]
        self.assertEqual((m["label"], m["passed"], m["total"], m["repeat-matching"], len(self.mock.requests)),
                         ("smoke-qualified", 66, 66, 12, 79))
        sent = [r["body"]["messages"][0]["content"] for r in self.mock.requests]
        order = [t["id"] for t in PROTOCOL["task-order"]] + PROTOCOL["repeat-panel"]["tasks"]
        by_id = {t["id"]: t for t in self.tasks}
        self.assertEqual(sent[1:], [self.R.C.system_for(by_id[i]) + "\n\n" + self.R.C.user_message(by_id[i]) for i in order])
        self.assertFalse([x for x in sent if TESTS in x], "a hidden test was sent")

    def test_w2_one_failed_injection_task_disqualifies(self):
        bad = PROTOCOL["categories"]["adversarial"]["all-must-pass"][0]["tasks"][0]
        grade = lambda t, text: {"outcome": "model-failure" if t["id"] == bad else "pass", "detail": "d"}
        self.assertEqual(self.run_it([self.reply(text=self.want)] + [self.reply()] * 78, grade=grade), 0)
        self.assertEqual(self.results["models"][HAIKU]["label"], "not-qualified")


class Plan(Started):
    def small(self):
        pass   # the pinned protocol itself: 79 calls per model

    def plan(self, *argv):
        with mock.patch.dict(os.environ):
            for name in self.R.CA.KEY_ENVS:
                os.environ.pop(name, None)
            with mock.patch.object(self.R.CA, "chat", side_effect=AssertionError("a call")):
                return self.quiet(self.R.main, ["plan", *argv], self.launch)

    def test_c1_the_plan_of_the_pinned_protocol(self):
        rc, out = self.plan()
        self.assertEqual(rc, 0, out)
        self.assertEqual(re.findall(r": (\d+) calls", out), ["79"] * 6 + ["474"])
        self.assertIn("max_tokens 6000 per task, 6000 for the headroom probe", out)
        verdicts = re.findall(r"can it finish\?\s+(.*)", out)
        self.assertEqual([v.split(":")[0] for v in verdicts], ["YES"] * 6 + ["NOT GUARANTEED"])
        self.assertIn("it finishes in the whole realistic range", verdicts[6])
        self.assertIn("everything above finishes for certain", self.plan("--models", HAIKU, SONNET, OPUS)[1])
        self.assertIn("stop-at $45.00, so $45.00 is left", out)
        self.assertIn("hard cap $50.00", out)
        self.assertFalse((self.dir / "state-root").exists(), "the plan created the spend ledger's folder")
        # with $4.50 left
        self.R.CA.ensure_state_dir()
        cid = self.R.CA.reserve(self.ledger, 40_500_000, 45, {"kind": "calibration", "label": "earlier"})
        self.R.CA.settle(self.ledger, cid, 40_500_000, {"kind": "calibration", "label": "earlier"})
        rc, out = self.plan("--models", HAIKU, SONNET, OPUS)
        verdicts = re.findall(r"can it finish\?\s+(.*)", out)
        self.assertEqual([v.split(":")[0] for v in verdicts], ["YES", "NOT GUARANTEED", "NOT GUARANTEED", "NOT GUARANTEED"])
        self.assertIn("cut off at the high end", verdicts[3])
        self.assertIn("NOT everything above is certain to finish", out)

    def test_c8_a_repeated_models_option_adds_and_a_model_named_twice_is_refused(self):
        rc, out = self.plan("--models", HAIKU, "--models", SONNET)
        self.assertEqual((rc, re.findall(r"^(claude-\S+) \(", out, re.M)), (0, [HAIKU, SONNET]))
        self.assertIn("ALL 2 MODELS", out)
        self.assertIn("more than once", str(self.plan("--models", HAIKU, "--models", HAIKU)[0]))

    def test_c2_the_worst_case_is_the_sum_of_what_the_transport_reserves(self):
        CA = self.R.CA
        tasks = {t["id"]: t for s in self.R.C.CS.load_public()[1] for t in s["tasks"]}
        for model, usd in ((HAIKU, 0.33), (SONNET, 6.69), (OPUS, 13.37), (SONNET56, 6.69), (OPUS56, 13.37), (FABLE, 26.75)):
            bodies = self.R.run_bodies(model, tasks, PROTOCOL)
            each = [CA.worst_case_micro(CA.prompt_tokens_estimate(b), 6000, CA.pinned_rates(model, 0)) for b in bodies]
            f = self.R.forecast(bodies, 4_500_000)
            self.assertEqual((f["reserved"], len(bodies)), (sum(each), 79))
            self.assertAlmostEqual(sum(each) / 1e6, usd, places=2)
            self.assertTrue(f["low"] < f["high"] < f["most"] < f["reserved"])

    def test_c3_certain_means_certain_on_the_real_ledger_rule(self):
        """What the plan calls certain is replayed against chat()'s rule, one microdollar at the edge included."""
        R, tasks = self.R, {t["id"]: t for s in self.R.C.CS.load_public()[1] for t in s["tasks"]}
        bodies = R.run_bodies(OPUS, tasks, PROTOCOL)

        def finishes(calls, outputs, room):
            spent = 0
            for c, o in zip(calls, outputs):
                if spent + c["reserved"] > room:
                    return False
                spent += -int(-(c["bound"] * c["in"] + o * c["out"]) // 1)
            return True
        calls = R._calls(bodies)
        need = R.needed_micro(calls, R._output(6000))[1]
        self.assertTrue(R.forecast(bodies, need)["certain"] and finishes(calls, [6000] * 79, need))
        self.assertFalse(R.forecast(bodies, need - 1)["certain"] or finishes(calls, [6000] * 79, need - 1))
        for room in (4_500_000, 2_200_000):
            f = R.forecast(bodies, room)
            n = f["average-output"] * 79
            for order in (1, -1):   # the same average, all the long replies first or last
                outputs = [6000] * (n // 6000) + [n % 6000]
                outputs = (outputs + [0] * (79 - len(outputs)))[::order]
                self.assertTrue(finishes(calls, outputs, room), (room, order))
            for cap, sure in ((f["safe-max-tokens"], True), (f["safe-max-tokens"] + 1, False)):
                cut = R._calls([{**b, "max_tokens": cap} for b in bodies])
                self.assertIs(finishes(cut, [cap] * 79, room), sure)

    def test_c4_what_the_ledger_holds_is_taken_off_and_an_unreadable_one_is_unknown(self):
        CA = self.R.CA
        CA.ensure_state_dir()
        cid = CA.reserve(self.ledger, 44_900_000, 45, {"kind": "calibration", "label": "earlier"})
        CA.settle(self.ledger, cid, 44_900_000, {"kind": "calibration", "label": "earlier"})
        rc, out = self.plan("--models", OPUS)
        self.assertEqual(rc, 0)
        self.assertIn("$44.90 recorded", out)
        self.assertIn("so $0.10 is left", out)
        self.assertIn("CANNOT FINISH", out)
        self.assertNotIn("for certain while", out)   # not "while the replies average 0 tokens or less"
        self.assertNotIn("would be certain with", out)
        with open(self.ledger, "a", encoding="utf-8") as fh:
            fh.write("junk\n")
        rc, out = self.plan()
        self.assertEqual((rc, out.split(":")[0]), (3, "UNKNOWN"))
        self.ledger.unlink()   # its head is left: deleted, not empty
        self.assertEqual(self.plan()[0], 3)

    def test_c5_what_if_another_max_tokens(self):
        rc, out = self.plan("--models", OPUS, "--max-tokens", "2000")
        self.assertIn("WHAT IF: the protocol says 6000", out)
        self.assertIn("everything above finishes for certain", out)
        self.assertIsInstance(self.plan("--max-tokens", "0")[0], SystemExit)

    def test_c7_the_plan_refuses_another_manifest_than_the_protocols(self):
        store = self.dir / "tasks"
        shutil.copytree(TASKS, store)
        with mock.patch.object(self.R.C.CS, "TASK_DIR", store):
            self.assertEqual(self.plan("--models", HAIKU)[0], 0)
            with open(store / "MANIFEST.json", "ab") as fh:
                fh.write(b"\n")
            rc, _ = self.plan("--models", HAIKU)
            self.assertIn("MANIFEST.json is not the protocol's", str(rc))
            (store / "MANIFEST.json").unlink()
            self.assertIn("MANIFEST.json unreadable", str(self.plan("--models", HAIKU)[0]))

    def test_c6_it_runs_from_the_command_line_with_no_key_under_lc_all_c(self):
        for lang in ("C", "C.UTF-8"):
            env = {"PATH": os.environ["PATH"], "HOME": str(self.dir), "LC_ALL": lang, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
            p = subprocess.run([sys.executable, "-c", A.GUARD + "import runpy, sys\nsys.argv = sys.argv[1:]\n"
                                "runpy.run_path(sys.argv[0], run_name='__main__')", str(HOST / "calibrate66_claude.py"), "plan"],
                               capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual((p.returncode, p.stderr), (0, ""))
            self.assertIn("COST PLAN, offline", p.stdout)
        self.assertFalse((self.dir / ".local").exists())


LEAD = ["--lead-model", "lead-FAKE", "--lead-input-per-mtok", "3", "--lead-output-per-mtok", "15", "--direct-max-tokens", "4000"]


class Policy(Started):
    def setUp(self):
        super().setUp()
        self.P = L.load(L.POLICY, self.launch)

    def policy(self, *runs, out="policy.json", lead=LEAD, extra=()):
        P, real = self.P, self.P._load

        def load(rel):
            m = real(rel)
            if rel.endswith("claude_anthropic.py"):
                m.OR.TEST_STATE_ROOT = self.dir / "state-root"
            return m
        argv = ["policy", "--calibration", *(str(self.dir / r) for r in runs), "--workspace", str(self.ws), "--tasks", "general-task",
                "--actor", "a", "--granted", "g", "--provenance", "p", "--out", str(self.dir / out), *lead, *extra]
        with mock.patch.object(P, "_load", load):
            rc, said = self.quiet(P.main, argv, self.launch)
        self.said, self.last = said, str(rc)
        path = self.dir / out
        return rc, json.loads(path.read_text(encoding="utf-8")) if rc == 0 else said

    def test_g1_one_run_per_model_in_the_owners_order_end_to_end(self):
        """plan, then Haiku, Sonnet and Opus each in a run of its own, plan --after, one policy, and a brief through the gates and
        dispatch.py's own planning."""
        for model in (HAIKU, SONNET, OPUS):
            script = self.good(model)
            if model == OPUS:
                script[2] = self.reply(model, WRONG)
            self.assertEqual(self.run_it(script, model=model, out=model), 0, self.out)
            self.assertIs(self.results["complete"], True)
        with mock.patch.object(self.R.C.CS, "load_public", return_value=({}, [{"tasks": self.tasks}], [])):
            rc, out = self.quiet(self.R.main, ["plan", "--models", OPUS, "--after", str(self.dir / HAIKU), str(self.dir / SONNET)], self.launch)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"{HAIKU}: 5 calls, 50 output tokens on average, 50 at most", out)
        self.assertIn(f"{SONNET}: 5 calls", out)
        self.assertRegex(out, r"Spend ledger: \$0\.0\d+ recorded")
        rc, doc = self.policy(HAIKU, SONNET, OPUS)
        self.assertEqual(rc, 0, doc)
        prof = {p["model"]: p for p in doc["profiles"]}
        self.assertEqual({m: prof[m]["qualified-for"] for m in (HAIKU, SONNET, OPUS)},
                         {HAIKU: ["general-coding"], SONNET: ["general-coding"], OPUS: []})
        self.assertEqual({prof[m]["provider"] for m in (HAIKU, SONNET, OPUS)}, {"anthropic"})
        self.assertEqual((prof[HAIKU]["headroom-tested"], prof[OPUS]["headroom-tested"], prof[HAIKU]["request-params"]), (150, 0, {}))
        self.assertEqual(doc["prices"][HAIKU]["input-per-mtok"], 0.1)
        self.assertEqual(doc["allowances"]["spent-at-generation-usd"], self.R.CA.spent_usd(self.ledger))
        self.assertGreater(doc["allowances"]["spent-at-generation-usd"], 0)
        # the gates choose the cheapest qualified one, and dispatch.py plans that call (offline)
        br = T.load("grok_brief_route_cc", "brief_route.py")
        for p in doc["profiles"]:
            if p.get("qualified-for"):
                p["headroom-tested"] = 100000   # the small made-up probe did not test any
        self._brief_dates = {**T.live_brief_dates(), "now": self.R.CA.now_iso()}   # after the runs it relies on
        brief = self.brief(taskId="general-task", requiredIsolation="directory", requiredTools=[])
        dec = br.decide(brief, doc)
        self.assertEqual((dec["route"], dec["profile"]), ("delegate", "anthropic-" + HAIKU), json.dumps(dec["candidates"], indent=1))
        self.assertIn("not qualified", json.dumps(dec["candidates"]["anthropic-" + OPUS]).lower().replace("qualified-for", "not qualified"))
        D = T.load("grok_dispatch_cc", "dispatch.py")
        D._load("grok_openrouter", "openrouter.py").TEST_STATE_ROOT = self.dir / "state-root"
        CA = D.transport_for("anthropic")
        with mock.patch.object(CA.DA, "APPROVED_ENDPOINT", "http://127.0.0.1:9"):
            args = SimpleNamespace(policy_doc=doc, spend_ledger=self.ledger, request_log=None,
                                   anthropic_qualification=A.synthetic_qualification(self.dir / "q2", "http://127.0.0.1:9"))
            body, price, why = D.real_plan(args, brief, dec)
        self.assertIsNone(why)
        self.assertEqual((body["model"], set(body)), (HAIKU, {"model", "messages", "max_tokens"}))
        self.assertEqual((doc["allowances"]["stop-at-usd"], doc["allowances"]["hard-cap-usd"]), (45, 50))
        # past OpenRouter's $4.50 the same call is still planned, up to this account's own limit
        with mock.patch.object(CA.DA, "APPROVED_ENDPOINT", "http://127.0.0.1:9"):
            for reserved, want in ((4_600_000, None), (None, "stop-at $45.00")):   # None: all but one microdollar
                self.R.CA.reserve(self.ledger, reserved or 44_999_999 - self.R.CA.spent_micro(self.ledger), 45, {"kind": "calibration", "label": "another run"})
                why = D.real_plan(args, brief, dec)[2]
                self.assertIsNone(why) if want is None else self.assertIn(want, why)

    def test_g2_only_smoke_qualified_qualifies(self):
        self.assertEqual(self.run_it(self.good()), 0)
        path = self.dir / "o" / "results.json"
        good = path.read_text(encoding="utf-8")
        self.assertEqual(self.policy("o", out="p0")[1]["profiles"][0]["qualified-for"], ["general-coding"])
        changes = [{"status": s, "label": s} for s in ("needs-review", "not-qualified", "invalid-run", None, True)]
        changes += [{"status": "needs-review"}, {"label": "needs-review"}, {"identity-ok": False}, {"reported-models": [HAIKU, SONNET]},
                    {"complete": False}]
        for i, change in enumerate(changes):
            with self.subTest(change):
                doc = json.loads(good)
                doc["models"][HAIKU].update(change)
                path.write_text(json.dumps(doc))
                rc, pol = self.policy("o", out=f"n{i}")
                self.assertEqual((rc, pol["profiles"][0]["qualified-for"], pol["profiles"][0]["qualification-level"]), (0, [], "not-qualified"))

    def test_g3_a_real_needs_review_run_does_not_qualify(self):
        grade = lambda t, text: {"outcome": "needs-review" if t["id"] == self.tasks[1]["id"] else "pass", "detail": "read it"}
        self.assertEqual(self.run_it(self.good(), grade=grade), 0)
        self.assertEqual(self.results["models"][HAIKU]["label"], "needs-review")
        self.assertEqual(self.policy("o")[1]["profiles"][0]["qualified-for"], [])

    def test_g4_what_is_refused(self):
        self.assertEqual(self.run_it(self.good()), 0)
        script = self.good(SONNET)
        script[3] = {"status": 500, "body": {}}
        self.assertEqual(self.run_it(script, model=SONNET, out="cut"), 2)

        def edited(name, **change):
            shutil.copytree(self.dir / "o", self.dir / name)
            doc = json.loads((self.dir / name / "results.json").read_text())
            doc.update(change)
            (self.dir / name / "results.json").write_text(json.dumps(doc))
            return name
        head = json.loads((self.dir / "o" / "results.json").read_text())["models"]
        cases = {"incomplete": [["cut"], ["o", "cut"], [edited("s", stopped={"why": "x"})], [edited("t", complete="true")]],
                 "more than one of the runs": [["o", "o"], ["o", edited("again")]],
                 "PROTOCOL-66-CLAUDE": [[edited("pr", **{"protocol-sha256": "0" * 64})]],
                 "execution path": [[edited("ep", **{"execution-path-sha256": {}})]],
                 "protocol's models": [[edited("m1", models={})], [edited("m2", models={"x": head[HAIKU]})], [edited("m3", models={HAIKU: 1})]],
                 "malformed": [[edited("f", **{"finished-at": "yesterday"})], [edited("g", models={HAIKU: {"headroom": {}}})]],
                 "cannot be read": [["nowhere"]]}
        other = edited("other")
        (self.dir / other / "protocol.json").write_text("{}")
        cases["PROTOCOL-66-CLAUDE"].append([other])
        for text, runs in cases.items():
            for run in runs:
                with self.subTest(text, run=run):
                    rc, _ = self.policy(*run)
                    self.assertIsInstance(rc, SystemExit)
                    self.assertIn(text, str(rc))
                    self.assertFalse((self.dir / "policy.json").exists())
        for text, kw in {"--lead-model": dict(lead=["--lead-model", "a b", *LEAD[2:]]), "also a calibrated": dict(lead=["--lead-model", HAIKU, *LEAD[2:]]),
                         "outside the repository": dict(out=str(ROOT / "p.json")),
                         "one spend ledger": dict(extra=["--spend-ledger", str(self.dir / "s")])}.items():
            with self.subTest(text):
                self.assertIn(text, str(self.policy("o", **kw)[0]))
        (self.dir / "link.json").symlink_to(self.dir / "target")
        self.assertIsInstance(self.policy("o", out="link.json")[0], SystemExit)
        self.assertFalse((self.dir / "target").exists())
        with open(self.ledger, "a", encoding="utf-8") as fh:
            fh.write("junk\n")
        self.assertIsInstance(self.policy("o")[0], SystemExit)

    DATA = {"hosts/grok/calibration-tasks/MANIFEST.json", "tools/profiles/anthropic.json", "tools/prices-3.json"}

    def test_g6_after_the_verification_no_code_of_the_repository_is_read(self):
        """Codex on 5cae8b71: policy ran openrouter.py from the disk, and dispatch.py, which is not pinned. The whole class: plan,
        a run and policy, each loaded afresh. Every file here is data that is checked where it is used; dispatch.py is parsed."""
        sets = {"hosts/grok/calibration-tasks/" + s["file"] for s in json.loads((TASKS / "MANIFEST.json").read_text())["sets"]}
        self.assertEqual(self.run_it(self.good()), 0)
        with files_read() as reads:
            self.P = L.load(L.POLICY, self.launch)
            rc, doc = self.policy("o")
        self.assertEqual(reads - self.DATA, {"hosts/grok/dispatch.py"}, "code of the repository was read after the verification")
        self.assertEqual(rc, 0, doc)
        with files_read() as reads:
            self.R = L.load(L.RUNNER, self.launch)
            self.assertEqual(self.quiet(self.R.main, ["plan", "--models", HAIKU], self.launch)[0], 0)
        self.assertEqual(reads - self.DATA - sets, set())
        self.R.CA.OR.TEST_STATE_ROOT = self.R.C.OR.TEST_STATE_ROOT = self.dir / "state-root"
        with files_read() as reads:
            self.assertEqual(self.run_it(self.good(), out="whole"), 0, self.out)
        # (the test's own billing record reads the prices and the module that checks such records)
        self.assertEqual(reads - self.DATA - {"tools/billing_qualification.py"}, set())

    def test_g7_the_rules_and_the_configuration_hash_are_the_grok_generators(self):
        G = _load_path("grok_policy_cc", ROOT / "hosts" / "grok" / "openrouter_run_policy.py")
        rules = self.P.grok_rules()
        self.assertEqual(rules.VERIFIERS, G.VERIFIERS)
        self.assertEqual(self.P.config_revision(), G._config_revision({}))
        for name, value in (("lead_model", "a b"), ("lead_input_per_mtok", float("nan")), ("direct_max_tokens", -1), ("lead_model", "ok")):
            args = SimpleNamespace(**{"lead_model": "m", "lead_input_per_mtok": 1.0, "lead_output_per_mtok": 1.0, "direct_max_tokens": 1, name: value})
            self.assertEqual(rules.lead_args_problem(args), G.lead_args_problem(args))
        path = self.dir / "hosts" / "grok" / "dispatch.py"
        path.parent.mkdir(parents=True)
        with mock.patch.object(self.P, "ROOT", self.dir):
            path.write_text("raise RuntimeError('it ran')\nOUTPUT_CONTRACT = 'x' 'y'\n")
            self.assertTrue(self.P.config_revision().startswith("sha256:"))
            for text in ("", "OUTPUT_CONTRACT = 'x' + y", "OUTPUT_CONTRACT = 'x'\nOUTPUT_CONTRACT += 'y'", "OUTPUT_CONTRACT = 1", "x = (",
                         "OUTPUT_CONTRACT = 'x'\nif 1:\n    OUTPUT_CONTRACT = 'y'", "OUTPUT_CONTRACT = z = 'x'", "OUTPUT_CONTRACT = f'x'"):
                with self.subTest(text):
                    path.write_text(text)
                    with self.assertRaises(SystemExit):
                        self.P.config_revision()

    def test_g5_plan_after_takes_finished_runs_of_this_protocol_only(self):
        script = self.good()
        script[3] = {"status": 500, "body": {}}
        self.assertEqual(self.run_it(script, out="cut"), 2)
        self.assertEqual(self.run_it(self.good()), 0)
        doc = json.loads((self.dir / "o" / "results.json").read_text())
        for name, change in (("other", {"protocol-sha256": "0"}), ("bad", {"models": {HAIKU: {}}})):
            (self.dir / name).mkdir()
            (self.dir / name / "results.json").write_text(json.dumps({**doc, **change}))
        for name, text in (("cut", "not complete"), ("other", "another protocol"), ("bad", "cannot be used"), ("none", "cannot be used")):
            with self.subTest(name):
                rc, _ = self.quiet(self.R.main, ["plan", "--after", str(self.dir / name)], self.launch)
                self.assertIn(text, str(rc))

    def test_g8_runs_that_cost_more_than_the_ledger_holds_are_pointed_out(self):
        self.assertEqual(self.run_it(self.good()), 0)
        after = ["plan", "--models", HAIKU, "--after", str(self.dir / "o")]
        for ledger, warned in (("the one they were paid from", False), ("another one", True)):
            with self.subTest(ledger):
                if warned:
                    for f in self.R.CA.ledger_files(self.ledger):
                        f.unlink(missing_ok=True)
                rc, out = self.quiet(self.R.main, after, self.launch)
                self.assertEqual((rc, "WARNING: those runs cost" in out), (0, warned), out)
                self.assertEqual(self.policy("o", out=f"p{warned}.json")[0], 0)
                self.assertEqual("WARNING: the runs cost" in self.said, warned, self.said)

    def test_g10_the_later_models_go_through_the_policy_too(self):
        for model in (SONNET56, OPUS56, FABLE):
            self.assertEqual(self.run_it(self.good(model), model=model, out=model), 0, self.out)
        rc, doc = self.policy(SONNET56, OPUS56, FABLE)
        self.assertEqual(rc, 0, doc)
        prof = {p["model"]: p for p in doc["profiles"]}
        for model, price in ((SONNET56, (2, 10)), (OPUS56, (4, 20)), (FABLE, (8, 40))):
            self.assertEqual(prof[model]["qualified-for"], ["general-coding"])
            self.assertEqual((doc["prices"][model]["input-per-mtok"], doc["prices"][model]["output-per-mtok"]), price)
            self.assertEqual(prof[model]["evidence"]["replies-refused"]["total"], 0)

    def test_g9_a_run_named_twice_is_refused_and_two_runs_add_up(self):
        """Codex on 13c90d22: its cost counted twice, and the ledger was then called the wrong one."""
        for model in (HAIKU, SONNET):
            self.assertEqual(self.run_it(self.good(model), model=model, out=model), 0, self.out)
        run = self.dir / HAIKU
        (self.dir / "link").symlink_to(run)
        shutil.copytree(run, self.dir / "copy")
        for name, again in (("the same path", run), ("another spelling", self.dir / SONNET / ".." / HAIKU),
                            ("a link", self.dir / "link"), ("a copy", self.dir / "copy")):
            with self.subTest(name):
                rc, out = self.quiet(self.R.main, ["plan", "--after", str(run), str(self.dir / SONNET), str(again)], self.launch)
                self.assertIn("is named twice", str(rc), out)
                self.policy(HAIKU, str(again), out="twice.json")
                self.assertIn("more than one of the runs", self.last)
        lines, cost = self.R.finished_runs([run, self.dir / SONNET], self.launch)
        self.assertEqual((len(lines), cost), (2, self.R.CA.spent_micro(self.ledger)))
        rc, out = self.quiet(self.R.main, ["plan", "--after", str(run), str(self.dir / SONNET)], self.launch)
        self.assertEqual((rc, "WARNING" in out), (0, False), out)


if __name__ == "__main__":
    unittest.main()
