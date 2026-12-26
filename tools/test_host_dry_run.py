#!/usr/bin/env python3
"""Tests for tools/host_dry_run.py — the two-parallel-worker lifecycle proof.

  D1. the harness proves end-to-end (exit 0, all five P-proofs reported)
  D2. --keep retains the tree with both payloads merged and the ledger written
  D3. duplicate task-id spawn is refused BEFORE git (no shared checkout, ever)
  D4. the injected Brief stays out of the branch (merges never conflict on it)
  D6. the lifecycle proves under a directory whose name is not UTF-8 (any locale)
  D7. --keep under a non-ASCII directory proves in an ASCII locale (a C-locale child)
  D8. the lifecycle proves under a directory whose name holds a line separator (CR, U+2028)
  D9. without spawn_worker's locks the dry run does not prove: it keeps the two spawns apart by nothing of its own
  D10. it proves under a root reached through a symlink (macOS's /tmp is one)
Run as part of the regression gate (tools/run_regression.py). All fixtures are
throwaway repos under temp dirs with isolated git config; no network, no models.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "host_dry_run.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


hd = _load("hdr", TOOL)


def _isolated_env(tmp: Path) -> dict:
    empty = tmp / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(empty)
    env["GIT_CONFIG_SYSTEM"] = str(empty)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


# An ASCII locale with Python's UTF-8 fallbacks off, for a child process.
C_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}


def _named(parent: Path, raw: bytes) -> Path:
    """parent / the OS name for `raw`, created; a skip where the filesystem cannot hold that name (APFS refuses
    bytes that are not UTF-8, and Windows' filesystem encoding cannot name them)."""
    try:
        path = parent / os.fsdecode(raw)
        path.mkdir()
    except (UnicodeError, OSError) as e:
        raise unittest.SkipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
    return path


class HostDryRun(unittest.TestCase):

    # D1 ----------------------------------------------------------------------
    def test_d1_proves_end_to_end(self):
        r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True,
                           timeout=180)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for proof in ("P1", "P2", "P3", "P4", "P5"):
            self.assertIn(proof, r.stdout, f"{proof} missing from:\n{r.stdout}")

    # D2 ----------------------------------------------------------------------
    def test_d2_keep_retains_merged_tree_and_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            keep = Path(td) / "kept"
            r = subprocess.run([sys.executable, str(TOOL), "--keep", str(keep)],
                               capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            main = keep / "main"
            self.assertEqual((main / "feature-a.txt").read_text(), "worker-A payload\n")
            self.assertEqual((main / "feature-b.txt").read_text(), "worker-B payload\n")
            ledger = [json.loads(ln) for ln in
                      (keep / "outcome-ledger.jsonl").read_text().splitlines()]
            self.assertEqual([e["outcome"] for e in ledger], ["accepted", "accepted"])
            self.assertNotEqual(ledger[0]["task-id"], ledger[1]["task-id"])

    # D3 ----------------------------------------------------------------------
    def test_d3_duplicate_id_refused_before_git(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            root = tmp / "root"
            root.mkdir()
            hd._must(root, "init", "-q", "--bare", str(root / "o.git"), env=env, what="o")
            main = tmp / "m"
            hd._must(tmp, "init", "-q", "-b", "main", str(main), env=env, what="m")
            (main / "f.txt").write_text("x")
            hd._must(main, "add", ".", env=env, what="add")
            hd._must(main, "-c", "user.email=t@t", "-c", "user.name=t",
                     "commit", "-qm", "seed", env=env, what="commit")
            wt_root = tmp / "wts"
            wt_root.mkdir()
            registry = tmp / "workers.json"
            first = hd.spawn_worker(main, wt_root, "a3f9", dict(hd.WORKERS[0]), env,
                                    registry)
            try:
                with self.assertRaises(hd.DryRunFailed) as cm:
                    hd.spawn_worker(main, wt_root, "a3f9", dict(hd.WORKERS[1]), env,
                                    registry)
            finally:
                # Fixture teardown, not a merge: abandon the unmerged branch (its zero
                # dispatches stay consumed by definition — nothing was ever sent).
                hd.sw.cleanup(main, registry, "a3f9", allow_unmerged=True, env=env)
            self.assertIn("refus", str(cm.exception).lower(),
                          "the second spawn must be refused, never a shared checkout")

    # D4 ----------------------------------------------------------------------
    def test_d4_brief_never_enters_the_branch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            root = tmp / "root"
            root.mkdir()
            report = hd.run(root, env)
            # run() already proved P4; here assert the mechanism: no branch ever
            # contained the injected filename, so merges cannot conflict on it
            out = subprocess.run(["git", "log", "--all", "--name-only", "--pretty=format:"],
                                 cwd=root / "main", env=env,
                                 capture_output=True, timeout=60)  # bytes: GIT_TRACE=1 puts raw bytes on stderr
            self.assertNotIn(b"HOLDSHORT_BRIEF.json", out.stdout)
            self.assertEqual(len(report["proofs"]), 5)

    # D5 ----------------------------------------------------------------------
    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the PROVED line's em dash raised
    # UnicodeEncodeError out of print(), so a proof that held exited 1 with none of its proofs printed.
    # PYTHONIOENCODING=ascii gives the child that console in any locale.
    def test_d5_proves_on_an_ascii_console(self):
        r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, PYTHONIOENCODING="ascii"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("host_dry_run: PROVED \\u2014 P1"), r.stdout)
        for proof in ("P1", "P2", "P3", "P4", "P5"):
            self.assertIn(proof, r.stdout, f"{proof} missing from:\n{r.stdout}")

    # D6 ----------------------------------------------------------------------
    # git writes paths as raw bytes. P3 and P5 read `git worktree list` with the locale codec and strict errors,
    # so a run under a directory whose name is not UTF-8 (b"r\xe9po", a Latin-1 e-acute) raised
    # UnicodeDecodeError in every locale: a lifecycle that held reported a crash, never "proved".
    def test_d6_proves_under_a_directory_whose_name_is_not_utf8(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = _isolated_env(tmp)
            root = _named(tmp, b"r\xe9po")
            report = hd.run(root, env)
            self.assertEqual(len(report["proofs"]), 5, report)
            self.assertEqual((root / "main" / "feature-a.txt").read_text(encoding="utf-8"), "worker-A payload\n")

    # D7 ----------------------------------------------------------------------
    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): an ordinary UTF-8 directory name
    # such as "répo" is not ASCII, so --keep there crashed the same way. The child runs in that locale whatever
    # this one is; its PROVED line names the kept tree by the directory's own bytes.
    def test_d7_keep_under_a_non_ascii_directory_proves_in_an_ascii_locale(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            keep = _named(tmp, "r\u00e9po".encode("utf-8")) / "kept"
            env = dict(os.environ, **C_LOCALE)
            env.pop("PYTHONIOENCODING", None)
            r = subprocess.run([sys.executable, str(TOOL), "--keep", str(keep)],
                               capture_output=True, timeout=180, env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(r.stdout.startswith(b"host_dry_run: PROVED at "), r.stdout)
            if sys.platform.startswith("linux"):  # glibc's C console writes a surrogate-escaped path's own bytes
                self.assertTrue(r.stdout.startswith(b"host_dry_run: PROVED at " + os.fsencode(keep) + b": P1"),
                                r.stdout)
            ledger = [json.loads(ln) for ln in
                      (keep / "outcome-ledger.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([e["outcome"] for e in ledger], ["accepted", "accepted"])

    # D8 ----------------------------------------------------------------------
    # P3 and P5 read `git worktree list` in text mode, which turns a "\r" in a path into "\n", and split it with
    # str.splitlines(), which also splits at "\u2028" (and "\x85", "\x0b", ...): under a directory whose name holds
    # one of these, each worktree's entry was split mid-path, so P3 failed on a lifecycle that held (and P5, which
    # asks that no entry survive cleanup, could not have seen one that did).
    def test_d8_proves_under_a_directory_whose_name_holds_a_line_separator(self):
        for raw in (b"line\rsep", "line\u2028sep".encode("utf-8")):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                env = _isolated_env(tmp)
                report = hd.run(_named(tmp, raw), env)
                self.assertEqual(len(report["proofs"]), 5, report)

    # D9 ----------------------------------------------------------------------
    # The dry run held a lock of its own around both spawns, in one process, so it reported two parallel workers
    # proved while two spawn processes lost each other's record. Its spawns run a copy of spawn_worker here whose lock
    # does nothing and which waits after it reads the registry: the lost record must be seen.
    def test_d9_a_spawn_that_does_not_lock_is_not_proved(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            tools = tmp / "tools"
            tools.mkdir()
            (tools / "task_ids.py").write_bytes((REPO / "tools" / "task_ids.py").read_bytes())
            source = (REPO / "tools" / "spawn_worker.py").read_text(encoding="utf-8")
            lock = "    with _one_at_a_time(repo, registry_path, env):\n        return _spawn("
            read = "both locks held (_one_at_a_time).\"\"\"\n    reg = load_registry(registry_path)\n"
            self.assertEqual((source.count(lock), source.count(read)), (1, 2))
            source = source.replace(lock, "    if True:\n        return _spawn(").replace(
                read, read + "    import random; time.sleep(2 + random.random())\n")
            (tools / "spawn_worker.py").write_text(source, encoding="utf-8")
            root = tmp / "root"
            root.mkdir()
            with mock.patch.object(hd, "TOOLS", tools), self.assertRaises(hd.DryRunFailed) as failed:
                hd.run(root, _isolated_env(tmp))
            self.assertRegex(str(failed.exception), "P3 failed: the registry holds|spawn refused")

    # D10 ---------------------------------------------------------------------
    def test_d10_proves_under_a_root_reached_through_a_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "real").mkdir()
            try:
                (tmp / "link").symlink_to(tmp / "real", target_is_directory=True)
            except (OSError, NotImplementedError) as e:
                self.skipTest(f"this platform makes no symlink here ({e!r})")
            self.assertEqual(len(hd.run(tmp / "link", _isolated_env(tmp))["proofs"]), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
