#!/usr/bin/env python3
"""Tests of what hosts/grok/route.py --decision-out keeps beside a decision: the brief and the policy it was made from,
in <decision file>.inputs/. tools/test_grok_host.py (r1b to r1e) tests that a decision is made again from them; here are
the ways in which the folder can be wrong: links, other content, loose rights, a full disk, two runs at once, git.

Offline, with the FAKE fixtures only. No model call and no key."""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
GROK = TOOLS.parent / "hosts" / "grok"
ROUTE, FIXTURES = GROK / "route.py", TOOLS.parent / "tests" / "fixtures" / "grok-FAKE"

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location("git_env", TOOLS / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

_route_spec = importlib.util.spec_from_file_location("grok_route_kept_inputs", ROUTE)
route = importlib.util.module_from_spec(_route_spec)
_route_spec.loader.exec_module(route)
posix = unittest.skipIf(os.name == "nt", "links and file rights are POSIX's here")


class KeptInputs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="test-grok-kept-")
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.out = self.dir / "d.json"
        self.inputs = self.dir / "d.json.inputs"

    def command(self, out: Path) -> list[str]:
        return [sys.executable, str(ROUTE), "--policy", str(FIXTURES / "policy-FAKE-full.json"),
                "--brief", str(FIXTURES / "brief-general.json"), "--decision-out", str(out)]

    def route(self, out: Path | None = None, **env) -> subprocess.CompletedProcess:
        return subprocess.run(self.command(out or self.out), capture_output=True, text=True, encoding="utf-8",
                              errors="backslashreplace", timeout=60, env={**os.environ, **env})

    def kept(self) -> dict:
        """What is there after a run that worked: the decision, and its inputs under its own hash."""
        p = self.route()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        name = json.loads(self.out.read_text(encoding="utf-8"))["decision-sha256"] + ".json"
        self.assertEqual(sorted(os.listdir(self.inputs)), [".gitignore", name])
        return {".gitignore": self.inputs / ".gitignore", "inputs": self.inputs / name}

    def refused(self, why: str) -> None:
        """No decision, a clear reason, and nothing half done."""
        self.out.unlink(missing_ok=True)
        p = self.route()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("the decision's inputs cannot be kept", p.stdout)
        self.assertIn(why, p.stdout)
        self.assertNotIn("Traceback", p.stderr)
        self.assertFalse(self.out.exists())
        if self.inputs.is_dir():
            self.assertEqual([n for n in os.listdir(self.inputs) if n.endswith(".part")], [])

    def test_git_add_stages_the_decision_and_none_of_its_inputs(self):
        def git(*args):
            return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout
        git("init", "-q")
        self.kept()
        git("add", "-A")
        self.assertEqual(git("ls-files"), "d.json\n")
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all"), "A  d.json\n")

    @posix
    def test_a_link_in_the_folders_place_is_refused_and_its_target_left_empty(self):
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir(mode=0o755)
        for target in (elsewhere, self.dir / "nowhere"):
            with self.subTest(target.name):
                self.inputs.symlink_to(target)
                self.refused("is a link")
                self.inputs.unlink()
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(stat.S_IMODE(elsewhere.stat().st_mode), 0o755)

    @posix
    def test_a_link_or_a_pipe_in_the_place_of_a_file_is_refused_and_left(self):
        for which, path in self.kept().items():
            other = self.dir / "other"
            content = path.read_bytes()
            for what in ("a link to the same content", "a link to other content", "a pipe"):
                with self.subTest(which, what=what):
                    path.unlink()
                    if what == "a pipe":
                        os.mkfifo(path)     # reading it would wait for ever
                    else:
                        other.write_bytes(content if "same" in what else b"mine\n")
                        path.symlink_to(other)
                    self.refused("is not the file that belongs there")
                    self.assertNotEqual(stat.S_IFMT(os.lstat(path).st_mode), stat.S_IFREG)
                    if what == "a link to other content":
                        self.assertEqual(other.read_bytes(), b"mine\n")
            path.unlink()
            path.write_bytes(content)

    def test_a_file_with_other_or_half_the_content_is_refused_and_left(self):
        for which, path in self.kept().items():
            content = path.read_bytes()
            for other in (content[:-1], b"", b"x" * len(content), content + b"x"):
                with self.subTest(which, other=other[:20]):
                    path.write_bytes(other)
                    self.refused("is not the file that belongs there")
                    self.assertEqual(path.read_bytes(), other)
            path.write_bytes(content)
        self.kept()

    @posix
    def test_a_folder_that_was_open_to_others_is_closed(self):
        self.inputs.mkdir()
        self.inputs.chmod(0o777)
        for path in (self.inputs, *self.kept().values()):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path.name)

    def test_a_full_disk_leaves_no_part_and_no_decision(self):
        policy, brief = (json.loads((FIXTURES / n).read_text(encoding="utf-8")) for n in ("policy-FAKE-full.json", "brief-general.json"))
        br = route._brief_module()
        dec = br.decide(brief, policy)
        for fails in ("fsync", "replace"):
            with self.subTest(fails), mock.patch.object(route.os, fails, side_effect=OSError(errno.ENOSPC, "No space left on device")):
                self.assertIn("No space left on device", route.keep_inputs(br, brief, policy, dec, self.out))
                self.assertEqual(os.listdir(self.inputs), [])
        self.assertIsNone(route.keep_inputs(br, brief, policy, dec, self.out))

    def test_runs_at_the_same_time_keep_one_whole_file(self):
        for n in range(3):
            out = self.dir / f"{n}.json"
            runs = [subprocess.Popen(self.command(out), stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _ in range(6)]
            for p in runs:
                said = p.communicate(timeout=60)[0]
                self.assertEqual(p.returncode, 0, said)
            self.assertEqual(len(os.listdir(self.dir / f"{n}.json.inputs")), 2)

    def test_a_folder_of_any_name_under_any_locale(self):
        name = "d\u00e9cision \u96ea" + ("" if os.name == "nt" else "\nDecision written: forged") + ".json"
        for locale in ("C", "C.UTF-8"):
            with self.subTest(locale):
                p = self.route(self.dir / name, LC_ALL=locale, PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                line = [x for x in p.stdout.splitlines() if x.startswith("Inputs kept: ")]
                self.assertEqual(len(line), 1, p.stdout)
                self.assertTrue(line[0].endswith(".json (the brief and the policy)"))
        self.assertEqual(len(os.listdir(self.dir / (name + ".inputs"))), 2)

    def test_no_local_path_and_no_environment_is_kept(self):
        kept = self.kept()["inputs"].read_text(encoding="utf-8")
        self.assertEqual(set(json.loads(kept)), {"brief", "policy"})
        for text in (str(self.dir), str(GROK), str(Path.home())):
            self.assertNotIn(json.dumps(text)[1:-1], kept)


if __name__ == "__main__":
    unittest.main(verbosity=2)
