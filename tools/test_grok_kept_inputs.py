#!/usr/bin/env python3
"""Tests of what hosts/grok/route.py --decision-out keeps beside a decision: the brief and the policy it was made from,
in <decision file>.inputs/. tools/test_grok_host.py (r1b to r1e) tests that a decision is made again from them; here are
the ways in which the folder can be wrong: links, other content, loose rights, a full disk, two runs at once, git.

Offline, with the FAKE fixtures only. No model call and no key."""
from __future__ import annotations

import contextlib
import errno
import importlib.util
import io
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
    again = 0       # how often route() was run again for an ELOOP that did not stay

    @classmethod
    def tearDownClass(cls):
        if cls.again:       # said, as a route.py that refuses only sometimes would look the same
            print(f"note: route.py was run again {cls.again} time(s) for an ELOOP that did not stay", file=sys.stderr)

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

    @posix
    def test_as_root_another_users_folder_is_shut_too_and_stays_theirs(self):
        if os.geteuid() != 0:
            self.skipTest("only root can make another user's folder")
        self.inputs.mkdir()
        os.chown(self.inputs, 65534, 65534)
        os.chmod(self.inputs, 0o755)
        self.kept()
        st = self.inputs.stat()
        self.assertEqual((st.st_uid, stat.S_IMODE(st.st_mode)), (65534, 0o700))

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
                made: list = []
                self.assertIn("No space left on device", route.keep_inputs(br, brief, policy, dec, self.out, made))
                self.assertEqual(route.take_back(made), [])
                self.assertEqual(self.private(), [])
        self.assertIsNone(route.keep_inputs(br, brief, policy, dec, self.out, []))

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

    @posix
    def test_beside_a_descriptor_nothing_is_kept_and_the_decision_is_written(self):
        # break test of 8bc4f2f3's successor e9143f7a: redirected to a file, /dev/fd/N looked like a file with a place
        # beside it, so no decision was written; as root, /dev/stdout.inputs would have been made
        written = self.dir / "written.json"
        links = {"fd": Path("/dev/fd/1"), "a link of one's own": self.dir / "own", "a link to that": self.dir / "own2"}
        links["a link of one's own"].symlink_to("/dev/fd/1")
        links["a link to that"].symlink_to("own")
        if Path("/proc/self/fd").exists():
            links["proc"] = self.dir / "own3"
            links["proc"].symlink_to("/proc/self/fd/1")
        if os.getuid() != 0:            # were this to fail as root, it would write in the real /dev
            links["stdout"] = Path("/dev/stdout")
        for what, out in links.items():
            for pipe in (False, True):
                with self.subTest(what, pipe=pipe):
                    written.write_bytes(b"")
                    with open(written, "ab") as f:      # appended: else what is printed overwrites the decision, as ever
                        p = subprocess.run(self.command(out), stdout=subprocess.PIPE if pipe else f, stderr=subprocess.PIPE, timeout=60)
                    said = (p.stdout if pipe else written.read_bytes()).decode("utf-8", "replace")
                    self.assertEqual(p.returncode, 0, said + str(p.stderr))
                    self.assertIn('"decision-sha256"', said)
                    self.assertIn("Inputs not kept: the decision goes to a place under /dev or /proc", said)
                    self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".inputs")], [])
        # another descriptor than stdout: the decision whole, in a file of the caller's
        with open(written, "wb") as f:
            p = subprocess.run(self.command(Path(f"/dev/fd/{f.fileno()}")), pass_fds=[f.fileno()], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Inputs not kept: ", p.stdout)
        self.assertEqual(json.loads(written.read_text(encoding="utf-8"))["route"], "delegate")

    @posix
    def test_what_has_a_place_beside_it(self):
        (self.dir / "file").write_text("x")
        (self.dir / "folder").mkdir()
        os.mkfifo(self.dir / "pipe")
        for name, to in (("to-file", "file"), ("to-nothing", "none"), ("to-pipe", "pipe"), ("to-stdout", "/dev/stdout"),
                         ("to-shm", "/dev/shm/x"), ("loop", "loop"), ("dev", "/dev"), ("proc", "/proc/self/fd")):
            (self.dir / name).symlink_to(to)
        no_file, system = "the decision does not go to an ordinary file", "the decision goes to a place under /dev or /proc"
        for name, why in (("file", None), ("none", None), ("to-file", None), ("to-nothing", None), ("folder", no_file),
                          ("pipe", no_file), ("to-pipe", no_file), ("to-stdout", system), ("to-shm", system), ("loop", no_file),
                          ("dev/stdout", system), ("dev/none", system), ("proc/1", system), ("folder/../file", None)):
            with self.subTest(name):
                self.assertEqual(route.why_nothing_beside(self.dir / name), why)
        for path in ("/dev/stdout", "/dev/fd/1", "/dev/null", "/proc/self/fd/1", f"/proc/{os.getpid()}/fd/1"):
            with self.subTest(path):
                self.assertEqual(route.why_nothing_beside(Path(path)), system)

    # Linux at times says ELOOP of a path that it does follow, near its limit and while its cache of names is emptied (seen
    # from 29 links on; 17 of 150 runs of the first test below failed so). It passes at the next look; a true one stays.

    def follows(self, path: Path) -> bool:
        """Whether the system follows the links of this path, to a file or to none. ELOOP is believed only when it stays."""
        for _ in range(100):
            try:
                os.stat(path)
                return True
            except FileNotFoundError:
                return True
            except OSError as e:
                self.assertEqual(e.errno, errno.ELOOP)
        return False

    def route_where_followed(self, out: Path) -> subprocess.CompletedProcess:
        """route() again where it met ELOOP on a path that the system is then seen to follow. One that stays is returned."""
        p = self.route(out)
        for _ in range(4):
            if os.strerror(errno.ELOOP) not in p.stdout or not self.follows(out):
                break
            KeptInputs.again += 1
            p = self.route(out)
        return p

    @posix
    def test_a_run_again_is_counted_and_said(self):
        def answer(text):
            return subprocess.CompletedProcess([], 1, text, "")
        refusal = answer(os.strerror(errno.ELOOP))
        for answers, count in (([answer("")], 0), ([refusal, answer("")], 1), ([refusal] * 5, 4)):
            with self.subTest(count), mock.patch.object(KeptInputs, "again", 0), \
                    mock.patch.object(self, "route", side_effect=answers), contextlib.redirect_stderr(io.StringIO()) as said:
                self.route_where_followed(self.dir)
                KeptInputs.tearDownClass()
                self.assertEqual(said.getvalue(), count and f"note: route.py was run again {count} time(s) "
                                 "for an ELOOP that did not stay\n" or "")

    def longest(self, name: str, end: str, step=lambda before: before) -> int:
        """Makes the links name1 -> end, name2 -> step(name1), ... and says how many of them the system still follows
        (40 on Linux, fewer where the end is a link too, or where a step goes through links); there is one more."""
        (self.dir / f"{name}1").symlink_to(end)
        for n in range(2, 100):
            (self.dir / f"{name}{n}").symlink_to(step(f"{name}{n - 1}"))
            if not self.follows(self.dir / f"{name}{n}"):
                return n - 1
        self.fail("the system follows any number of links")

    @posix
    def test_as_many_links_as_the_system_follows_and_one_more(self):
        # Codex's third review of #364: the end of the fortieth link was not looked at, and called a descriptor
        (self.dir / "real").mkdir()
        (self.dir / "way").symlink_to("real")
        last = self.longest("a", "real/a.json")
        by_folder = self.longest("b", "way/b.json", lambda before: f"way/../{before}")   # each step goes through a folder's link
        for n in range(1, 100):         # a folder of links
            (self.dir / f"f{n}").symlink_to(f"f{n - 1}" if n > 1 else "real")
            if not self.follows(self.dir / f"f{n}" / "c.json"):
                break
        self.assertGreater(last, by_folder)
        for out in (f"a{last}", f"b{by_folder}", f"f{n - 1}/c.json"):
            with self.subTest(out):
                p = self.route_where_followed(self.dir / out)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn(f"Inputs kept: {self.dir / out}.inputs/", p.stdout)
                self.assertTrue(self.follows(self.dir / out))
                written = os.path.realpath(self.dir / out)      # step by step, so never near the limit
                self.assertEqual(json.loads(Path(written).read_text(encoding="utf-8"))["route"], "delegate")
        before = sorted(self.dir.rglob("*"))
        (self.dir / "loop1").symlink_to("loop2")
        (self.dir / "loop2").symlink_to("loop1")
        for out in (f"a{last + 1}", f"b{by_folder + 1}", f"f{n}/c.json", "loop1", "loop1/d.json"):
            with self.subTest(out):
                p = self.route(self.dir / out)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("  error: the decision cannot be written (OSError: Too many levels of symbolic links)", p.stdout)
                self.assertNotIn("Decision written", p.stdout)
                self.assertNotIn("Inputs ", p.stdout)
                self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(sorted(p for p in self.dir.rglob("*") if not p.name.startswith("loop")), before)

    @posix
    def test_as_many_links_as_the_system_follows_to_a_descriptor(self):
        for name, end in (("d", "/dev/fd/1"), ("p", "/proc/self/fd/1")):
            if not Path(end).exists():
                continue
            last = self.longest(name, end)
            with self.subTest(end):
                p = self.route_where_followed(self.dir / f"{name}{last}")
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn('"decision-sha256"', p.stdout)
                self.assertIn("Inputs not kept: the decision goes to a place under /dev or /proc", p.stdout)
                p = self.route(self.dir / f"{name}{last + 1}")
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                self.assertIn("the decision cannot be written", p.stdout)
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".inputs")], [])

    @posix
    def test_an_ordinary_link_keeps_the_inputs_beside_the_link(self):
        (self.dir / "real").mkdir()
        self.out.symlink_to("real/decision.json")
        self.kept()
        self.assertEqual(os.listdir(self.dir / "real"), ["decision.json"])

    @posix
    def test_a_folder_reached_by_way_of_a_link_is_the_one_the_decision_goes_to(self):
        # second break test of #364: <link>/.. was read as text for the part file, and as the system does for the decision
        (self.dir / "work" / "proj").mkdir(parents=True)
        (self.dir / "home").mkdir()
        (self.dir / "home" / "proj").symlink_to("../work/proj")
        p = self.route(self.dir / "home" / "proj" / ".." / "d.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(os.listdir(self.dir / "work")), ["d.json", "d.json.inputs", "proj"])
        self.assertEqual(len(os.listdir(self.dir / "work" / "d.json.inputs")), 2)
        # and nothing is made, not even for a moment, where the text leads
        textual = self.dir / "home" / "e.json.inputs"
        textual.mkdir()
        os.utime(textual, (1, 1))
        p = self.route(self.dir / "home" / "proj" / ".." / "e.json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(textual.stat().st_mtime, 1)

    def tree(self) -> dict:
        return {str(p.relative_to(self.dir)): p.read_bytes() if p.is_file() else None for p in self.dir.rglob("*")}

    def private(self) -> list[str]:
        """What is in the inputs' folder but the .gitignore that hides it from git."""
        return sorted(n for n in os.listdir(self.inputs) if n != ".gitignore") if self.inputs.is_dir() else []

    def not_written(self, why: str, *command) -> None:
        """The decision cannot be written: a clear reason, and the inputs this run kept are gone; the folder and its
        .gitignore stay (another run may be about to use them), and so does what was there before."""
        before = self.tree()
        p = subprocess.run(command or self.command(self.out), capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("  error: the decision cannot be written (" + why, p.stdout)
        self.assertNotIn("Decision written", p.stdout)
        self.assertNotIn("Inputs kept", p.stdout)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(self.tree(), {self.inputs.name: None, f"{self.inputs.name}{os.sep}.gitignore": b"*\n", **before})

    @posix
    def test_when_the_decision_cannot_be_written_the_inputs_this_run_kept_are_taken_away(self):
        self.out.symlink_to("missing/d.json")
        self.not_written("FileNotFoundError")
        (self.inputs / "other").write_text("x")
        self.not_written("FileNotFoundError")

    @posix
    def test_inputs_that_were_there_before_stay_when_the_decision_cannot_be_written(self):
        self.kept()
        self.out.unlink()
        self.out.symlink_to("missing/d.json")
        self.not_written("FileNotFoundError")
        self.assertEqual(len(self.private()), 1)

    def run_here(self) -> tuple[int, str]:
        """route.py's run in this process, where a step of it can be made to fail or to wait."""
        policy = json.loads((FIXTURES / "policy-FAKE-full.json").read_text(encoding="utf-8"))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            rc = route.run_brief(policy, FIXTURES / "brief-general.json", self.out)
        return rc, said.getvalue()

    def test_a_run_that_fails_leaves_the_folder_hidden_from_git_for_another_run(self):
        # third break test of #364: A failed and took .gitignore away, after B had seen it and before B's inputs came
        def git(*args):
            return subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True, text=True).stdout
        git("init", "-q")
        policy, brief = (json.loads((FIXTURES / n).read_text(encoding="utf-8")) for n in ("policy-FAKE-full.json", "brief-general.json"))
        br = route._brief_module()
        made: list = []                 # by A
        self.assertIsNone(route.keep_inputs(br, brief, policy, br.decide(brief, policy), self.out, made))
        keep, order = route._keep, []

        def keep_of_b(path, *rest):
            order.append(path.name)
            if path.name != ".gitignore":
                route.take_back(made)   # A fails here
            return keep(path, *rest)
        with mock.patch.object(route, "_keep", keep_of_b):
            rc, said = self.run_here()
        self.assertEqual((rc, order[0], len(order)), (0, ".gitignore", 2), said)
        self.assertIn("Inputs kept: ", said)
        self.assertEqual(len(self.private()), 1)
        git("add", "-A")
        self.assertEqual(git("ls-files"), "d.json\n")

    def test_an_interrupt_takes_the_inputs_away_until_the_decision_is_written(self):
        replace, write, open_ = os.replace, Path.write_bytes, os.open

        def after_the_rename(src, dst):
            replace(src, dst)
            if Path(dst).name != ".gitignore":
                raise KeyboardInterrupt

        def part_open(path, *rest, **more):
            fd = open_(path, *rest, **more)
            if str(path).endswith(".part") and (self.inputs / ".gitignore").exists():
                os.close(fd)
                raise KeyboardInterrupt
            return fd

        def before_the_write(path, data):
            raise KeyboardInterrupt

        def half_way(path, data):
            write(path, data[:-9])
            raise KeyboardInterrupt

        def after_the_write(path, data):
            write(path, data)
            raise KeyboardInterrupt
        for where, name, step, left in ((route.os, "open", part_open, 0), (route.os, "replace", after_the_rename, 0),
                                        (Path, "write_bytes", before_the_write, 0), (Path, "write_bytes", half_way, 0),
                                        (Path, "write_bytes", after_the_write, 1)):
            with self.subTest(step.__name__):
                with mock.patch.object(where, name, step), self.assertRaises(KeyboardInterrupt):
                    self.run_here()
                self.assertEqual(len(self.private()), left)

    def test_nothing_that_goes_wrong_after_an_interrupt_skips_the_taking_away(self):
        # Codex's sixth review of #364: a big old file at the decision's place was read whole before the inputs went
        replace, open_, read_bytes, take_back = os.replace, open, Path.read_bytes, route.take_back
        with open(self.out, "wb") as f:
            f.truncate(1 << 26)
        asked = []

        def after_the_rename(src, dst):
            replace(src, dst)
            if Path(dst).name != ".gitignore":
                raise KeyboardInterrupt

        class Counted:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.f.close()

            def read(self, n=-1):
                asked.append(n)
                return self.f.read(n)

        def counted(path, *rest, **more):
            f = open_(path, *rest, **more)
            return Counted(f) if path == self.out else f

        def fails(path, *rest, **more):
            if path == self.out:
                raise error
            return open_(path, *rest, **more)

        def not_whole(path):            # not by a way that is not counted
            self.assertNotEqual(path, self.out, "the whole file is read")
            return read_bytes(path)
        with mock.patch.object(route.os, "replace", after_the_rename), mock.patch.object(Path, "read_bytes", not_whole):
            with mock.patch.object(route, "open", counted, create=True), self.assertRaises(KeyboardInterrupt):
                self.run_here()
            self.assertEqual(len(asked), 1)
            self.assertTrue(0 < asked[0] < 1 << 20, asked)
            self.assertEqual(self.private(), [])
            for error in (MemoryError(), PermissionError(errno.EACCES, "Permission denied"), KeyboardInterrupt()):
                with self.subTest(type(error).__name__):
                    with mock.patch.object(route, "open", fails, create=True), self.assertRaises(KeyboardInterrupt):
                        self.run_here()
                    self.assertEqual(self.private(), [])
        # an interrupt after a refusal, before its inputs are taken away
        calls = []

        def interrupted_once(made):
            calls.append(1)
            if len(calls) == 1:
                raise KeyboardInterrupt
            return take_back(made)

        def full(path, data):
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(Path, "write_bytes", full), mock.patch.object(route, "take_back", interrupted_once), \
                self.assertRaises(KeyboardInterrupt):
            self.run_here()
        self.assertEqual((len(calls), self.private()), (2, []))

    def test_one_file_that_cannot_be_taken_away_does_not_keep_the_others(self):
        files = [self.dir / "a", self.dir / "b"]
        for f in files:
            f.write_text("x")
        unlink = Path.unlink

        def first_fails(path, missing_ok=False):
            if path == files[0]:
                raise RuntimeError("no such thing here")
            unlink(path)
        with mock.patch.object(Path, "unlink", first_fails):
            left = route.take_back([(f, None) for f in files])
        self.assertEqual(len(left), 1)
        self.assertIn(f"{files[0]} cannot be taken away again (RuntimeError: no such thing here)", left[0])
        self.assertEqual([f.exists() for f in files], [True, False])

    def test_an_interrupt_with_no_one_to_tell_stays_an_interrupt(self):
        def interrupt(path, data):
            raise KeyboardInterrupt

        def stays(path, missing_ok=False):
            raise PermissionError(errno.EACCES, "Permission denied")
        real = print

        def closed(*args, **more):
            if "cannot be taken away" in str(args):
                raise BrokenPipeError(errno.EPIPE, "Broken pipe")
            real(*args, **more)
        with mock.patch.object(Path, "write_bytes", interrupt), mock.patch.object(Path, "unlink", stays), \
                mock.patch.object(route, "print", closed, create=True), self.assertRaises(KeyboardInterrupt):
            self.run_here()

    def test_inputs_that_cannot_be_taken_away_are_named(self):
        def full(path, data):
            raise OSError(errno.ENOSPC, "No space left on device")

        def stays(path, missing_ok=False):
            raise PermissionError(errno.EACCES, "Permission denied")
        with mock.patch.object(Path, "write_bytes", full), mock.patch.object(Path, "unlink", stays):
            rc, said = self.run_here()
        self.assertEqual(rc, 1)
        self.assertIn("  error: the decision cannot be written (OSError: No space left on device)", said)
        name, = self.private()
        self.assertEqual(said.count("cannot be taken away again"), 1, said)    # not a part file that is gone
        self.assertIn(f"  error: {route._brief_module().shown(str(self.inputs / name))} cannot be taken away again (PermissionError: Permission denied); "
                      "it may hold the brief and the policy: delete it", said)

    def under(self, umask: int, out: Path) -> subprocess.CompletedProcess:
        code = f"import os, sys\nos.umask({umask})\nos.execv(sys.argv[1], sys.argv[1:])"
        return subprocess.run([sys.executable, "-c", code, *self.command(out)], capture_output=True, text=True, timeout=60)

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root may search any folder")
    def test_a_umask_that_shuts_the_folder_does_not_shut_it_for_good(self):
        # fourth break test of #364: under 0177 the folder was made 0600, and refused every later run too
        for umask in (0o177, 0o022, 0o777):
            with self.subTest(oct(umask)):
                out = self.dir / "new.json" if umask == 0o777 else self.out
                p = self.under(umask, out)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("Inputs kept: ", p.stdout)
                folder = out.with_name(out.name + ".inputs")
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
                self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()], [0o600] * 2)
                out.unlink()                    # a decision file made under 0777 is shut, as ever
                p = self.under(0o022, out)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for mode in (0o600, 0o000, 0o500):      # one left so by an earlier run, or by hand
            with self.subTest(oct(mode)):
                self.inputs.chmod(mode)
                self.kept()

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root may read any file")
    def test_an_interrupt_where_the_decision_file_may_not_be_read(self):
        # Codex's eighth review of #364: a whole decision that this umask shuts was taken for none, and lost its inputs
        write = Path.write_bytes
        for umask in (0o777, 0o477):
            for what, size, left in (("whole", None, 1), ("half way", -9, 0), ("before", 0, 0)):
                with self.subTest(oct(umask), what=what):
                    self.out = self.dir / f"{umask}-{what}.json"
                    self.inputs = self.out.with_name(self.out.name + ".inputs")

                    def interrupted(path, data, what=what, size=size):
                        if what != "before":
                            write(path, data[:size])
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o400, 0)
                        raise KeyboardInterrupt
                    before = os.umask(umask)
                    try:
                        with mock.patch.object(Path, "write_bytes", interrupted), self.assertRaises(KeyboardInterrupt):
                            self.run_here()
                    finally:
                        os.umask(before)
                    self.assertEqual(len(self.private()), left)

    def test_an_interrupt_leaves_no_part_file_where_the_decision_was_there_before(self):
        path = self.kept()["inputs"]
        path.unlink()
        fsync = os.fsync

        def in_the_part(fd):
            fsync(fd)
            raise KeyboardInterrupt
        with mock.patch.object(route.os, "fsync", in_the_part), self.assertRaises(KeyboardInterrupt):
            self.run_here()
        self.assertEqual(self.private(), [])

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "root may write a read-only file")
    def test_a_read_only_decision_file(self):
        self.out.write_text("old")
        self.out.chmod(0o444)
        self.not_written("PermissionError")

    def test_a_write_of_the_decision_that_fails_half_way(self):
        code = ("import errno, runpy, sys, pathlib\n"
                "def full(self, data):\n    raise OSError(errno.ENOSPC, 'No space left on device')\n"
                "pathlib.Path.write_bytes = full\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
        self.not_written("OSError: No space left on device)", sys.executable, "-c", code, *self.command(self.out)[1:])

    def test_what_another_run_has_put_there_since_is_not_taken_away(self):
        policy, brief = (json.loads((FIXTURES / n).read_text(encoding="utf-8")) for n in ("policy-FAKE-full.json", "brief-general.json"))
        br = route._brief_module()
        dec = br.decide(brief, policy)
        made: list = []
        self.assertIsNone(route.keep_inputs(br, brief, policy, dec, self.out, made))
        inputs = self.inputs / f"{dec['decision-sha256']}.json"
        again = self.dir / "again"
        again.write_bytes(inputs.read_bytes())
        os.replace(again, inputs)
        route.take_back(made)
        self.assertEqual(sorted(os.listdir(self.inputs)), [".gitignore", inputs.name])

    @posix
    def test_from_a_folder_that_was_deleted(self):
        # the system still finds ../t from there; the folder's name, by which /dev and /proc are known, is gone
        (self.dir / "t").mkdir()
        for out, rc in ((Path("../t/d.json"), 0), (Path("d.json"), 1), (self.dir / "t" / "e.json", 0)):
            with self.subTest(str(out)):
                here = self.dir / "here"
                here.mkdir()
                code = "import os, sys\nos.chdir(sys.argv[1])\nos.rmdir(sys.argv[1])\nos.execv(sys.argv[2], sys.argv[2:])"
                p = subprocess.run([sys.executable, "-c", code, str(here), *self.command(out)], capture_output=True, text=True, timeout=60)
                if sys.platform != "linux" and p.returncode:    # not every system finds .. from there
                    continue
                self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
                self.assertNotIn("Traceback", p.stderr)
                self.assertIn("the decision cannot be written" if rc else "Inputs kept: " if out.is_absolute() else
                              "Inputs not kept: the decision's folder cannot be worked out (FileNotFoundError", p.stdout)
        if sys.platform == "linux":
            self.assertEqual(sorted(os.listdir(self.dir / "t")), ["d.json", "e.json", "e.json.inputs"])

    def test_no_local_path_and_no_environment_is_kept(self):
        kept = self.kept()["inputs"].read_text(encoding="utf-8")
        self.assertEqual(set(json.loads(kept)), {"brief", "policy"})
        for text in (str(self.dir), str(GROK), str(Path.home())):
            self.assertNotIn(json.dumps(text)[1:-1], kept)


if __name__ == "__main__":
    unittest.main(verbosity=2)
