#!/usr/bin/env python3
"""Regression tests for the machine-onboarding path (tools/install_hooks.py).

Pins the contract that makes "fresh clone enforces by default" true:
  1. install_hooks sets core.hooksPath LOCALLY to .githooks (repo-local config;
     global config must never be touched or relied on),
  2. it refuses to claim success on a missing tracked hook (no silent no-op),
  3. it refuses on a hook that doesn't even parse (broken wiring must not
     masquerade as enforcement),
  4. the effective hooksPath afterwards really is .githooks,
  5. it refuses cleanly (a message, not a traceback) when `bash` is absent,
     because the tracked gate is a bash script that cannot run without it,
  6. the hook runs the gate on a machine where only `python3` exists (no bare
     `python`), and refuses the commit — rather than passing it — when no
     interpreter is present at all,
  7. a global core.hooksPath, or a clone path, whose bytes are not UTF-8 is
     reported, not crashed on (git's output is read as the OS names paths),
  8. an effective core.hooksPath that only strips to ".githooks" (".githooks ")
     is refused: git looks for hooks in that other directory.

Run as part of the regression gate (tools/run_regression.py). Uses a throwaway
git clone + isolated env so the developer's own repo/global config is never
mutated.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent


def _load_module():
    spec = importlib.util.spec_from_file_location("ih", TOOLS / "install_hooks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fresh_clone(bare_src: Path) -> dict:
    """Clone REPO into a temp dir with fully isolated config; return handles."""
    tmp = Path(tempfile.mkdtemp())
    dst = tmp / "clone"
    env = dict(os.environ)
    env["GIT_CONFIG_GLOBAL"] = str(tmp / "gitconfig")   # isolation: no user gitconfig
    empty = tmp / "empty-gitconfig"                       # an empty file, as the other tests isolate:
    empty.write_text("", encoding="utf-8")                # os.devnull is only a config file while it is a device
    env["GIT_CONFIG_SYSTEM"] = str(empty)
    subprocess.run(["git", "clone", "-q", str(bare_src), str(dst)], env=env, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=dst, env=env, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=dst, env=env, check=True)
    return {"tmp": tmp, "dst": dst, "env": env}


class OnboardingPath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Build a bare clone of the repo once (no network; local object copy), with a commit of this
        tree's hooks on top: under the pre-commit hook, HEAD is the commit before the one gated."""
        cls.bare = Path(tempfile.mkdtemp()) / "src.git"
        tree = cls.bare.with_name("tree")
        subprocess.run(["git", "clone", "-q", str(REPO), str(tree)], check=True)
        shutil.copytree(REPO / ".githooks", tree / ".githooks", dirs_exist_ok=True)
        for args in (["add", "-A", ".githooks"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-verify",
                      "--allow-empty", "-m", "this tree's hooks"]):
            subprocess.run(["git", *args], cwd=tree, check=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(tree), str(cls.bare)], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.bare.parent, ignore_errors=True)

    def test_sets_local_hooks_path_and_verifies_effective_value(self):
        ih = _load_module()
        c = _fresh_clone(self.bare)
        try:
            # wire the CLONE (the module's REPO_ROOT repointed), like the refusal
            # tests do — otherwise install_hooks wires THIS dev repo.
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            said = io.StringIO()
            try:
                with redirect_stdout(said):
                    rc = ih.main()
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
            self.assertEqual(rc, 0, "install_hooks must succeed on a fresh clone")
            # GPT review of bfbd312, R26-F4: the message says what a refused rebase step and one that stopped for
            # a conflict keep, as the README and the hook's header do.
            said = " ".join(said.getvalue().split())
            self.assertIn("`git rebase --continue` then keeps that commit as it is, with its old message, ungated",
                          said)
            self.assertIn("a step that stopped for a conflict is committed by `git rebase --continue` ungated too, "
                          "with the step's own message", said)
            configured = subprocess.run(
                ["git", "config", "--get", "core.hooksPath"],
                cwd=c["dst"], env=c["env"], capture_output=True, text=True, check=True
            ).stdout.strip()
            self.assertEqual(configured.replace("\\", "/").rstrip("/"), ".githooks",
                             "repo-local hooksPath must be .githooks after onboarding")
            # the hook must exist at the wired path and be executable
            hook = c["dst"] / ".githooks" / "pre-commit"
            self.assertTrue(hook.is_file(), "tracked hook must exist in the clone")
            self.assertTrue(os.access(hook, os.X_OK) or sys.platform == "win32",
                            "hook must carry an executable bit (Linux gate skipped silently otherwise)")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    # A linked worktree's .git is a file, and the tool asked for a directory: it refused every linked worktree, so one
    # of a bare clone, which has no other checkout to run it in, could not be wired and committed with no gate.
    def test_wires_a_linked_worktree_of_a_clone_and_of_a_bare_clone(self):
        ih = _load_module()
        for kind in ("clone", "bare"):
            with self.subTest(of=kind):
                c = _fresh_clone(self.bare)
                try:
                    source = c["dst"]
                    if kind == "bare":
                        source = c["tmp"] / "bare.git"
                        subprocess.run(["git", "clone", "-q", "--bare", str(self.bare), str(source)], env=c["env"],
                                       check=True)
                    trees = [c["tmp"] / "one", c["tmp"] / "two"]
                    for tree in trees:
                        subprocess.run(["git", "worktree", "add", "-q", "--detach", str(tree)], cwd=source,
                                       env=c["env"], check=True, capture_output=True)
                    with mock.patch.object(ih, "REPO_ROOT", trees[0]), \
                            mock.patch.object(ih, "HOOK", trees[0] / ".githooks" / "pre-commit"), \
                            redirect_stdout(io.StringIO()):
                        self.assertEqual(ih.main(), 0)
                    for tree in trees:  # the hook of the worktree committed in runs, and refuses here
                        (tree / ".githooks" / "pre-commit").write_text("#!/bin/sh\necho ran-here >&2\nexit 1\n",
                                                                       encoding="utf-8")
                        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                               "commit", "--allow-empty", "-m", "x"], cwd=tree, env=c["env"],
                                              capture_output=True, text=True)
                        self.assertNotEqual(done.returncode, 0)
                        self.assertIn("ran-here", done.stderr)
                finally:
                    shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_what_overrides_or_misdirects_the_wiring_is_refused_before_anything_is_written(self):
        ih = _load_module()
        c = _fresh_clone(self.bare)

        def git(cwd, *args):
            return subprocess.run(["git", *args], cwd=cwd, env=c["env"], capture_output=True, text=True)

        def install(root, **env):
            out = io.StringIO()
            with mock.patch.object(ih, "REPO_ROOT", root), \
                    mock.patch.object(ih, "HOOK", root / ".githooks" / "pre-commit"), \
                    mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(out):
                return ih.main(), out.getvalue()
        try:
            clone, tree, other = c["dst"], c["tmp"] / "tree", c["tmp"] / "other"
            git(clone, "worktree", "add", "-q", "--detach", str(tree))
            git(clone, "config", "extensions.worktreeConfig", "true")
            git(tree, "config", "--worktree", "core.hooksPath", "/my/hooks")
            code, said = install(tree)
            self.assertEqual(code, 1, said)
            self.assertIn("'/my/hooks'", said)
            self.assertEqual(git(clone, "config", "--local", "core.hooksPath").stdout, "")
            git(tree, "config", "--worktree", "core.hooksPath", str(tree / ".githooks"))
            code, said = install(tree)
            self.assertEqual(code, 0, said)
            git(clone, "config", "--local", "--unset", "core.hooksPath")
            git(c["tmp"], "init", "-q", str(other))
            code, said = install(clone, GIT_DIR=str(other / ".git"))
            self.assertEqual(code, 1, said)
            self.assertIn("another repository", said)
            for repo in (clone, other):
                self.assertEqual(git(repo, "config", "--local", "core.hooksPath").stdout, "")
            self.assertEqual(install(clone, GIT_DIR=str(clone / ".git"))[0], 0, "a GIT_DIR that names this one is fine")
            self.assertNotIn("replaced", install(clone)[1])
            git(clone, "config", "core.hooksPath", ".husky")
            code, said = install(clone)
            self.assertEqual(code, 0, said)
            self.assertIn("replaced the repository's own core.hooksPath, '.husky'", said)
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_a_directory_that_is_not_the_top_of_a_checkout_is_refused(self):
        ih = _load_module()
        c = _fresh_clone(self.bare)
        try:
            for root in (c["dst"] / "tools", c["tmp"]):
                with self.subTest(root=root.name), mock.patch.object(ih, "REPO_ROOT", root), \
                        redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(ih.main(), 2)
                    self.assertIn("not a git repository", err.getvalue())
            got = subprocess.run(["git", "config", "--local", "core.hooksPath"], cwd=c["dst"], env=c["env"],
                                 capture_output=True)
            self.assertEqual(got.stdout, b"", "nothing was wired")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_refuses_on_missing_hook_file(self):
        c = _fresh_clone(self.bare)
        try:
            (c["dst"] / ".githooks" / "pre-commit").unlink()
            ih = _load_module()
            # point the module at the clone, not this dev repo
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            try:
                rc = ih.main()
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
            self.assertEqual(rc, 1, "missing hook must be a refusal (exit 1), not silent success")
            configured = subprocess.run(
                ["git", "config", "core.hooksPath"], cwd=c["dst"], env=c["env"],
                capture_output=True, text=True)
            self.assertNotEqual(configured.stdout.strip().replace("\\", "/"), ".githooks",
                                "refusal must not leave the repo claiming to be wired")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_refuses_a_merge_hook_that_is_missing_or_does_not_parse(self):
        for broken in (None, "fi fi ( ( syntax garbage"):
            with self.subTest(broken=broken):
                c = _fresh_clone(self.bare)
                self.addCleanup(shutil.rmtree, c["tmp"], ignore_errors=True)
                merge = c["dst"] / ".githooks" / "pre-merge-commit"
                merge.unlink() if broken is None else merge.write_text(broken, encoding="utf-8")
                ih = _load_module()
                err = io.StringIO()
                with mock.patch.object(ih, "REPO_ROOT", c["dst"]), \
                        mock.patch.object(ih, "HOOK", c["dst"] / ".githooks" / "pre-commit"), redirect_stderr(err):
                    self.assertEqual(ih.main(), 1)
                self.assertIn("pre-merge-commit", err.getvalue())
                configured = subprocess.run(["git", "config", "--local", "core.hooksPath"], cwd=c["dst"], env=c["env"],
                                            capture_output=True, text=True)
                self.assertEqual(configured.stdout, "", "a refusal wires nothing")

    def test_refuses_on_unparseable_hook(self):
        c = _fresh_clone(self.bare)
        try:
            hook = c["dst"] / ".githooks" / "pre-commit"
            hook.write_text("fi fi ( ( syntax garbage", encoding="utf-8")
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = hook
            try:
                rc = ih.main()
            finally:
                ih.REPO_ROOT = orig
            self.assertEqual(rc, 1, "a hook that fails bash -n must abort wiring (exit 1)")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_refuses_cleanly_when_bash_is_absent(self):
        c = _fresh_clone(self.bare)
        try:
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            real_run = subprocess.run

            def fake_run(cmd, *args, **kwargs):
                # Simulate a Windows box with no bash on PATH: the syntax probe
                # raises FileNotFoundError, exactly as subprocess does there.
                if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "bash":
                    raise FileNotFoundError(2, "No such file or directory", "bash")
                return real_run(cmd, *args, **kwargs)

            err = io.StringIO()
            try:
                with mock.patch.object(ih.subprocess, "run", side_effect=fake_run):
                    with redirect_stderr(err):
                        rc = ih.main()
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
            self.assertEqual(rc, 1, "missing bash must be a clean refusal (exit 1), not a crash")
            self.assertIn("bash", err.getvalue(),
                          "the refusal must name the missing shell, not emit a traceback")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    # An ASCII console (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): with a global core.hooksPath set, the
    # NOTE line's em dash raised UnicodeEncodeError out of print() after the hook was wired, so the wiring that had
    # worked reported a crash (and setup_machine.sh died at "install_hooks")
    def test_a_global_hooks_path_note_prints_on_an_ascii_console(self):
        c = _fresh_clone(self.bare)
        try:
            global_cfg = c["tmp"] / "global-gitconfig"
            global_cfg.write_text("[core]\n\thooksPath = /machine/hooks\n", encoding="utf-8")
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            buf = io.BytesIO()
            console = io.TextIOWrapper(buf, encoding="ascii", errors="strict", newline="\n")
            try:
                with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(global_cfg)}), redirect_stdout(console):
                    rc = ih.main()
                    console.flush()
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn(b"install_hooks: NOTE \\u2014 global core.hooksPath is '/machine/hooks'; this repo now "
                          b"overrides it with .githooks (repo-local wins).\n", buf.getvalue())
            self.assertIn(b"install_hooks: pre-commit gate wired", buf.getvalue())
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    # git writes a config value as raw bytes. install_hooks read `git config --global core.hooksPath` with the
    # locale codec and strict errors, so a machine whose global hooks path is not ASCII (LC_ALL=C with PYTHONUTF8=0)
    # or not UTF-8 (any locale; here b"h\xe9oks", a Latin-1 e-acute) raised UnicodeDecodeError after the hook was
    # wired: wiring that worked reported a crash. A config value is no file name, so this runs on every platform.
    def test_a_global_hooks_path_that_is_not_utf8_is_noted_not_crashed(self):
        c = _fresh_clone(self.bare)
        try:
            global_cfg = c["tmp"] / "global-gitconfig"
            global_cfg.write_bytes(b"[core]\n\thooksPath = /machine/h\xe9oks\n")
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            buf = io.BytesIO()
            console = io.TextIOWrapper(buf, encoding="ascii", errors="strict", newline="\n")
            try:
                with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(global_cfg)}), redirect_stdout(console):
                    rc = ih.main()
                    console.flush()
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn(b"install_hooks: NOTE \\u2014 global core.hooksPath is '/machine/h\\udce9oks'; this repo "
                          b"now overrides it with .githooks (repo-local wins).\n", buf.getvalue())
            self.assertIn(b"install_hooks: pre-commit gate wired", buf.getvalue())
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    # `bash -n` names the hook by its path in a syntax error, and install_hooks read that stderr with the locale
    # codec and strict errors: in a clone whose path is not UTF-8 (b"r\xe9po"; any locale) the refusal of a broken
    # hook became a UnicodeDecodeError traceback instead of the exit-1 refusal that names the hook.
    def test_an_unparseable_hook_in_a_clone_whose_path_is_not_utf8_is_refused_cleanly(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            try:
                dst = tmp / os.fsdecode(b"r\xe9po")
                dst.mkdir()
            except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
                self.skipTest(f"this platform cannot name a directory b'r\\xe9po' ({e!r})")
            subprocess.run(["git", "clone", "-q", str(self.bare), str(dst)], check=True)
            hook = dst / ".githooks" / "pre-commit"
            hook.write_text("fi fi ( ( syntax garbage", encoding="utf-8")
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT, ih.HOOK = dst, hook
            err = io.StringIO()
            try:
                with redirect_stderr(err):
                    rc = ih.main()
            finally:
                ih.REPO_ROOT = orig
            self.assertEqual(rc, 1, err.getvalue())
            self.assertIn("install_hooks: hook script syntax check failed:", err.getvalue())
            self.assertIn(str(hook), err.getvalue(), "bash names the hook by the same path the tool holds")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # git ends the value it prints with "\n" alone. install_hooks stripped the effective core.hooksPath, which also
    # removed the whitespace it ends in, after text mode had turned a "\r" in it into "\n": with ".githooks " in
    # effect (here from the environment's command-line config, which outranks the repo-local value just set) it
    # claimed the gate was wired, while git looks for hooks in ".githooks " and runs no gate at all.
    def test_an_effective_hooks_path_that_only_strips_to_githooks_is_refused(self):
        c = _fresh_clone(self.bare)
        try:
            ih = _load_module()
            orig = ih.REPO_ROOT
            ih.REPO_ROOT = c["dst"]
            ih.HOOK = c["dst"] / ".githooks" / "pre-commit"
            try:
                for value in (".githooks ", ".githooks\t", ".githooks\r"):
                    with self.subTest(value=value):
                        err = io.StringIO()
                        override = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
                                    "GIT_CONFIG_VALUE_0": value}
                        with mock.patch.dict(os.environ, override), redirect_stderr(err):
                            rc = ih.main()
                        self.assertEqual(rc, 1, err.getvalue())
                        self.assertIn(f"install_hooks: effective hooksPath is {value!r}, not .githooks",
                                      err.getvalue())
            finally:
                ih.REPO_ROOT, ih.HOOK = orig, ih.HOOK
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)


class SetupMachineSafety(unittest.TestCase):
    """Setup failures must preserve the checkout and the user's Git identity."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ)
        self.env.update(GIT_CONFIG_GLOBAL=str(self.root / "global"),
                        GIT_CONFIG_SYSTEM=str(self.root / "system"))
        (self.root / "system").write_text("", encoding="utf-8")
        self.run_git("init", "-q")
        self.run_git("config", "user.name", "Original Developer")
        self.run_git("config", "user.email", "original@example.invalid")
        (self.root / "README.md").write_text("original\n", encoding="utf-8")
        self.run_git("add", "README.md")
        self.run_git("commit", "-qm", "initial")
        self.head = self.run_git("rev-parse", "HEAD").stdout

    def run_git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, check=True)

    def assert_preserved(self):
        self.assertEqual(self.run_git("rev-parse", "HEAD").stdout, self.head)
        self.assertEqual(self.run_git("config", "user.name").stdout.strip(), "Original Developer")
        self.assertEqual(self.run_git("config", "user.email").stdout.strip(), "original@example.invalid")
        self.assertEqual((self.root / "README.md").read_text(), "original\n")

    def test_failed_clone_stops_before_touching_current_checkout(self):
        launchers = [["bash", str(TOOLS / "setup_machine.sh"), "missing-repository", "destination"]]
        if sys.platform == "win32" and shutil.which("powershell"):
            launchers.append(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                              str(TOOLS / "setup_machine.ps1"), "-RepoUrl", "missing-repository",
                              "-Dest", "destination"])
        for command in launchers:
            with self.subTest(launcher=command[0]):
                done = subprocess.run(command, cwd=self.root, env=self.env,  # the script's text is UTF-8
                                      capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("clone of missing-repository", done.stdout + done.stderr)
                self.assertNotIn("wiring core.hooksPath", done.stdout + done.stderr)
                self.assert_preserved()

    def test_rejected_proof_preserves_identity_and_head(self):
        # Reach the scratch commit with a deliberately refusing hook; earlier
        # probes are stubbed so this safety test does not recursively run the gate.
        scripts = self.root / "tools"
        scripts.mkdir()
        (scripts / "install_hooks.py").write_text(
            "import pathlib, subprocess\n"
            "p = pathlib.Path('.git/hooks/pre-commit')\n"
            "p.write_text('#!/bin/sh\\nexit 1\\n')\n"
            "p.chmod(0o755)\n"
            "subprocess.run(['git', 'config', 'core.hooksPath', '.git/hooks'], check=True)\n",
            encoding="utf-8")
        (scripts / "run_regression.py").write_text("print('stub gate')\n", encoding="utf-8")
        (scripts / "check_message_schema.py").write_text("pass\n", encoding="utf-8")
        (scripts / "redact_text.py").write_text(
            "import sys\n"
            "sys.stdin.read()\n"
            "if '--check' in sys.argv: sys.exit(1)\n"
            "print('[REDACTED-github-pat-fine-grained]')\n", encoding="utf-8")
        done = subprocess.run(["bash", str(TOOLS / "setup_machine.sh")], cwd=self.root,
                              env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("hook did not allow a clean commit", done.stdout + done.stderr)
        self.assert_preserved()
        self.assertEqual(self.run_git("diff", "--cached", "--name-only").stdout, "")


# A hook that reports like the real one: the gate's summary line, then the hook's verdict.
_GATE_PASS = ("echo 'REGRESSION GATE: all checks PASS'; "
              "echo 'pre-commit: regression gate PASS — commit allowed'; exit 0")
_SECRET_REFUSAL = ("echo \"REGRESSION GATE: 1 failure(s): [('test_secrets_env_guard', 1)]\"; "
                   "echo 'pre-commit: regression gate FAILED (exit 1) — commit refused'; exit 1")
_UNRELATED_REFUSAL = "echo 'some other hook: README.md is frozen'; exit 1"
_STAGED_KEY = "git diff --cached | grep -q IC_API_KEY"


class SetupMachineProofCause(unittest.TestCase):
    """PROOF 1 and PROOF 2 pass only when the gate itself caused the result.

    A commit allowed by a hook that never ran the gate is not a gate proof, and a fake-key
    commit refused for some other reason is not a leak refusal. Each case gives
    setup_machine.sh a stub hook and stubs the earlier steps, so the real gate never runs.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.personal = Path(self.tmp.name) / "personal-gitconfig"
        self.personal.write_text("", encoding="utf-8")
        self.env = dict(os.environ)
        self.env.update(GIT_CONFIG_GLOBAL=str(self.personal),
                        GIT_CONFIG_SYSTEM=str(Path(self.tmp.name) / "system"),
                        SETUP_SKIP_BASELINE_GATE="1")
        (Path(self.tmp.name) / "system").write_text("", encoding="utf-8")
        self.run_git("init", "-q")
        self.run_git("config", "user.name", "Original Developer")
        self.run_git("config", "user.email", "original@example.invalid")
        (self.root / "README.md").write_text("original\n", encoding="utf-8")
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "check_message_schema.py").write_text("pass\n", encoding="utf-8")
        (tools / "redact_text.py").write_text(
            "import sys\n"
            "sys.stdin.read()\n"
            "if '--check' in sys.argv: sys.exit(1)\n"
            "print('[REDACTED-github-pat-fine-grained]')\n", encoding="utf-8")
        # Stops the run right after PROOF 2, so no later preflight step runs.
        (tools / "check_secrets.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
        self.run_git("add", "-A")
        self.run_git("commit", "-qm", "initial")
        self.head = self.run_git("rev-parse", "HEAD").stdout

    def run_git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, check=True)

    def run_setup(self, clean: str, with_key: str):
        """Run setup_machine.sh with a hook that does `with_key` when the fake key is
        staged and `clean` otherwise."""
        hook = f"#!/bin/sh\nif {_STAGED_KEY}; then {with_key}; fi\n{clean}\n"
        (self.root / "tools" / "install_hooks.py").write_text(
            "import pathlib, subprocess\n"
            "p = pathlib.Path('.git/hooks/pre-commit')\n"
            f"p.write_text({hook!r}, encoding='utf-8')\n"
            "p.chmod(0o755)\n"
            "subprocess.run(['git', 'config', 'core.hooksPath', '.git/hooks'], check=True)\n",
            encoding="utf-8")
        self.run_git("add", "-A")
        self.run_git("-c", "commit.gpgsign=false", "commit", "-qm", "stub hook", "--no-verify")
        self.head = self.run_git("rev-parse", "HEAD").stdout
        done = subprocess.run(["bash", str(TOOLS / "setup_machine.sh")], cwd=self.root,
                              env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        return done.returncode, done.stdout + done.stderr

    def assert_checkout_untouched(self):
        self.assertEqual(self.run_git("rev-parse", "HEAD").stdout, self.head)
        self.assertEqual(self.run_git("status", "--porcelain").stdout, "")
        self.assertEqual(self.run_git("config", "user.name").stdout.strip(), "Original Developer")

    def test_hook_that_skips_the_gate_fails_proof_1(self):
        code, out = self.run_setup(clean="exit 0", with_key=_UNRELATED_REFUSAL)
        self.assertNotEqual(code, 0, out)
        self.assertIn("the gate did not report a full pass", out)
        self.assertNotIn("PASS — hook ran the gate", out)
        self.assert_checkout_untouched()

    def test_fake_key_refused_for_another_reason_fails_proof_2(self):
        code, out = self.run_setup(clean=_GATE_PASS, with_key=_UNRELATED_REFUSAL)
        self.assertNotEqual(code, 0, out)
        self.assertIn("PASS — hook ran the gate", out)
        self.assertIn("not by the gate's secret scan", out)
        self.assertNotIn("PASS — refusal confirmed", out)
        self.assert_checkout_untouched()

    def test_fake_key_refused_by_the_secret_scan_passes_proof_2(self):
        code, out = self.run_setup(clean=_GATE_PASS, with_key=_SECRET_REFUSAL)
        self.assertIn("PASS — hook ran the gate", out)
        self.assertIn("PASS — refusal confirmed", out)
        # The stub check_secrets.py then stops the run on purpose.
        self.assertIn("check_secrets not clean", out)
        self.assert_checkout_untouched()

    # With a .env there, the keyless proof is skipped and its temporary directory never made; the last cleanup named it
    # all the same, and `set -u` ended a run whose every proof had passed with exit 127.
    def test_a_checkout_with_a_dotenv_runs_to_the_end(self):
        tools = self.root / "tools"
        (tools / "check_secrets.py").write_text("pass\n", encoding="utf-8")
        for name in ("live_dispatcher.py", "pilot_close.py", "gen_live_fill_sheet.py", "live_fill_tally.py"):
            (tools / name).write_text(
                "import json, pathlib, sys\n"
                "a = sys.argv\n"
                "if a[0].endswith('pilot_close.py'):\n"
                "    seen = pathlib.Path(a[a.index('--sheet') + 1])\n"
                "    again = seen.exists()\n"
                "    seen.write_text('x', encoding='utf-8')\n"
                "    print(json.dumps({'live_fill_sheet': {'integrity_ok': True, 'problems': [],\n"
                "        'ledger_lines_placed': 0 if again else 2, 'ledger_lines_unplaced': [],\n"
                "        'observations_recorded': 2, 'sheet_action': 'loaded-existing' if again else 'generated'},\n"
                "        'pilot_totals': {'accounting_status': 'intact', 'tasks_closed': 2, 'blocked': 1},\n"
                "        'closures': []}))\n"
                "    sys.exit(0)\n"
                "PRICES_PATH = None\n"
                "def load_prices(path): pass\n"
                "class LiveDispatcher:\n"  # the session-close proof imports it for one mocked send and one refusal
                "    def __init__(self, *args, **kwargs): pass\n"
                "    def attempt(self, task, profile, *args, **kwargs):\n"
                "        self.decision = 'dispatched' if profile == 'cloud-C' else 'unknown-profile'\n"
                "        return self\n"
                "if __name__ == '__main__':\n"
                "    known = 'cloud-C' in a\n"
                "    line = json.dumps({'decision': 'simulated' if known else 'unknown-profile'})\n"
                "    print(line)\n"
                "    ledger = a[a.index('--ledger') + 1] + '.dry-run.jsonl'\n"
                "    with open(ledger, 'a', encoding='utf-8') as f: f.write(line + '\\n')\n"
                "    sys.exit(0 if known else 1)\n", encoding="utf-8")
        (self.root / ".gitignore").write_text(".env\n", encoding="utf-8")
        (self.root / ".env").write_text("", encoding="utf-8")
        code, out = self.run_setup(clean=_GATE_PASS, with_key=_SECRET_REFUSAL)
        self.assertIn("skipping the no-key refusal proof", out)
        self.assertEqual(code, 0, out)
        self.assertIn("setup_machine: DONE", out)

    def test_personal_commit_signing_does_not_break_the_proof_commits(self):
        self.personal.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n",
                                 encoding="utf-8")
        code, out = self.run_setup(clean=_GATE_PASS, with_key=_SECRET_REFUSAL)
        self.assertIn("PASS — hook ran the gate", out)
        self.assertIn("PASS — refusal confirmed", out)
        self.assertNotIn("gpg failed", out)
        self.assert_checkout_untouched()


class HookInterpreter(unittest.TestCase):
    """6. the hook resolves `python3`, never a bare `python`, and fails closed without one."""

    def _repo_with_shim_path(self):
        """A throwaway repo whose hook runs a stub gate, reachable through a python3-only PATH."""
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "repo"
        (repo / ".githooks").mkdir(parents=True)
        (repo / "tools").mkdir()
        shutil.copy2(REPO / ".githooks" / "pre-commit", repo / ".githooks" / "pre-commit")
        os.chmod(repo / ".githooks" / "pre-commit", 0o755)
        # The stub gate records that it ran, so the test proves the hook executed it
        # without paying for the real gate's full run. It runs in the hook's temporary
        # worktree, so it records outside it.
        (repo / "tools" / "run_regression.py").write_text(
            "import pathlib, sys\n"
            f"pathlib.Path({str(tmp / 'gate-ran')!r}).write_text('ran', encoding='utf-8')\n"
            "sys.exit(0)\n", encoding="utf-8")
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        needed = ("bash", "sh", "git", "python3", "cat", "rm", "mkdir", "mktemp", "uname",
                  "sed", "grep", "dirname", "basename", "env", "chmod", "cp", "mv")
        for name in needed:
            # The system's own tool where there is one: a wrapper first on PATH (some hosted
            # shells put an rm guard there) can rely on a later PATH entry this PATH lacks.
            # python3 and git are the tools under test, taken from PATH: CI's
            # gate-older-toolchain job puts the Git it builds first on PATH, and /usr/bin's
            # is the image's newer one (break test of 403d915, H3).
            found = (None if name in ("python3", "git") else shutil.which(name, path="/usr/bin:/bin")) \
                or shutil.which(name)
            if found:
                (bin_dir / name).symlink_to(found)
        env = dict(os.environ)
        empty = tmp / "empty-gitconfig"
        empty.write_text("", encoding="utf-8")
        env.update(GIT_CONFIG_GLOBAL=str(tmp / "gitconfig"), GIT_CONFIG_SYSTEM=str(empty),
                   HOME=str(tmp), PATH=str(bin_dir))
        subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=repo, env=env, check=True)
        return {"tmp": tmp, "repo": repo, "env": env, "bin": bin_dir}

    def test_the_hook_runs_the_git_first_on_path(self):
        """Break test of 403d915, H3: the git these tests commit through, and the hook's own
        git, was /usr/bin's wherever there was one, not the git first on PATH: in CI's
        gate-older-toolchain job, the image's newer Git, not the 2.34.1 the job builds and runs
        the gate on. This fails if the shim PATH's git is not PATH's."""
        if sys.platform == "win32":
            self.skipTest("the hook is a bash script; Windows CI does not commit through it")
        found = shutil.which("git")
        self.assertIsNotNone(found)
        first = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, first, True)
        (first / "git").symlink_to(found)
        with mock.patch.dict(os.environ, {"PATH": str(first) + os.pathsep + os.environ["PATH"]}):
            c = self._repo_with_shim_path()
        self.addCleanup(shutil.rmtree, c["tmp"], True)
        self.assertEqual(os.readlink(c["bin"] / "git"), str(first / "git"))

    def test_runs_the_gate_where_only_python3_exists(self):
        if sys.platform == "win32":
            self.skipTest("the hook is a bash script; Windows CI does not commit through it")
        c = self._repo_with_shim_path()
        try:
            (c["repo"] / "f.txt").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=c["repo"], env=c["env"], check=True)
            done = subprocess.run(["git", "commit", "-m", "t"], cwd=c["repo"], env=c["env"],  # the hook's text is UTF-8
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertTrue((c["tmp"] / "gate-ran").is_file(),
                            "the hook must run the gate where only python3 exists")
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)

    def test_refuses_the_commit_without_any_interpreter(self):
        if sys.platform == "win32":
            self.skipTest("the hook is a bash script; Windows CI does not commit through it")
        c = self._repo_with_shim_path()
        try:
            (c["bin"] / "python3").unlink()
            (c["repo"] / "f.txt").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=c["repo"], env=c["env"], check=True)
            done = subprocess.run(["git", "commit", "-m", "t"], cwd=c["repo"], env=c["env"],  # the hook's text is UTF-8
                                  capture_output=True, text=True, encoding="utf-8")
            self.assertNotEqual(done.returncode, 0, "a missing interpreter must refuse the commit")
            self.assertIn("no python3 on PATH", done.stdout + done.stderr)
            self.assertFalse((c["tmp"] / "gate-ran").exists())
        finally:
            shutil.rmtree(c["tmp"], ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
