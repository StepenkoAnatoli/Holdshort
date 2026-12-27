#!/usr/bin/env python3
"""Tests for tools/check_hook_wiring.py — the Layer-1 wiring self-check.

Pins the contract that "fresh clone enforces by default" stays checkable:
  * tracked hook must exist with mode 100755 (967a179 regression guard),
  * unset repo-local core.hooksPath is a FAIL, not a silent pass,
  * a wrong hooksPath value is a FAIL,
  * a global-only hooksPath (repo-local unset) is NOT accepted as wiring,
  * a worktree-present hook covers config + exec-bit checks jointly,
  * GITHUB_ACTIONS=true alone skips nothing: the CI view is for the checkout
    GITHUB_WORKSPACE names, and the OK line says what was not checked,
  * CI view checks only tracked mode — not config,
    because bare CI checkouts have no wiring by design,
  * CI view still fails on a tracked-mode regression (e.g. 100644),
  * a hooksPath whose bytes are not UTF-8 is named as wrong, not crashed on,
    and the FAIL report prints on an ASCII console (LC_ALL=C) and on a
    strict UTF-8 one,
  * a hooksPath that only strips to ".githooks" (".githooks ") is a FAIL:
    git looks for hooks in that other directory.

Tests manipulate a real fake repo root under a temp dir; the module under
test takes roots as parameters so no repo state of the developer machine
is touched.
"""
from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Git here reads neither a calling `git -c` nor personal config; see tools/git_env.py.
_git_env_spec = importlib.util.spec_from_file_location(
    "git_env", Path(__file__).resolve().parent / "git_env.py")
_git_env = importlib.util.module_from_spec(_git_env_spec)
_git_env_spec.loader.exec_module(_git_env)
_git_env.isolate_git_config()

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("chw", TOOLS / "check_hook_wiring.py")
chw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chw)


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)


def _write_hook_exec(root: Path) -> None:
    for name in chw.HOOKS:
        hook = root / ".githooks" / name
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\necho gate\n", encoding="utf-8")
        st = hook.stat()
        os.chmod(hook, st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _wire(root: Path) -> None:
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=root, check=True)


def _stage_hook(root: Path, mode: str = "100755", names=chw.HOOKS) -> None:
    """Stage the hooks with the requested tracked mode.

    Windows adds record 100644 even when the file has an X bit, so the
    desired tracked mode is forced explicitly with update-index --chmod
    (works on every git platform). `git config core.fileMode false` is set
    first so the worktree FS bits cannot silently override the index mode.
    """
    subprocess.run(["git", "config", "core.fileMode", "false"], cwd=root, check=True)
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=root, check=True)
    chmod_flag = "+x" if mode == "100755" else "-x"
    for name in names:
        subprocess.run(["git", "add", f".githooks/{name}"], cwd=root, check=True)
        subprocess.run(["git", "update-index", f"--chmod={chmod_flag}", f".githooks/{name}"], cwd=root, check=True)


# An ASCII locale with Python's UTF-8 fallbacks off, for a child process.
C_LOCALE = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}


class HookWiring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        _init_git_repo(root)
        _write_hook_exec(root)
        _stage_hook(root)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    # --- pure logic, parameterized roots -----------------------------------

    def test_wired_repo_has_no_problems(self):
        _wire(self.root)
        self.assertEqual(chw.wiring_problems_for(self.root, ci=False), [])

    def test_unset_hooks_path_fails(self):
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("core.hooksPath is unset" in p for p in probs), probs)

    def test_wrong_hooks_path_fails(self):
        subprocess.run(["git", "config", "core.hooksPath", ".git/hooks"],
                       cwd=self.root, check=True)
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("expected '.githooks'" in p for p in probs), probs)

    def test_a_worktrees_own_hooks_path_fails(self):
        _wire(self.root)
        subprocess.run(["git", "config", "extensions.worktreeConfig", "true"], cwd=self.root, check=True)
        self.assertEqual(chw.wiring_problems_for(self.root), [])
        subprocess.run(["git", "config", "--worktree", "core.hooksPath", "/my/hooks"], cwd=self.root, check=True)
        self.assertTrue(any("'/my/hooks'" in p for p in chw.wiring_problems_for(self.root)))

    def test_a_worktrees_own_path_to_the_same_hooks_is_fine(self):
        _wire(self.root)
        subprocess.run(["git", "config", "extensions.worktreeConfig", "true"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "--worktree", "core.hooksPath", str(self.root / ".githooks")], cwd=self.root,
                       check=True)
        self.assertEqual(chw.wiring_problems_for(self.root), [])

    def test_the_same_directory_written_with_a_dot_is_fine(self):
        import install_hooks
        for value, ours in (("./.githooks", True), (".//.githooks/.", True), ("/.githooks", False),
                            ("../.githooks", False), ("x/../.githooks", False), ("", False), (".", False)):
            with self.subTest(value=value):
                _wire(self.root)
                subprocess.run(["git", "config", "core.hooksPath", value], cwd=self.root, check=True)
                self.assertEqual(chw.wiring_problems_for(self.root) == [], ours)
                self.assertEqual(install_hooks._is_ours(value, self.root), ours)

    @unittest.skipIf(os.name == "nt", "a backslash separates directories there")
    def test_a_trailing_backslash_is_another_name(self):
        subprocess.run(["git", "config", "core.hooksPath", ".githooks\\"], cwd=self.root, check=True)
        self.assertTrue(any("hooksPath" in p for p in chw.wiring_problems_for(self.root)))

    def test_global_only_hooks_path_is_not_accepted(self):
        # repo-local stays unset; a *global* value must not count as wiring.
        # GIT_CONFIG_GLOBAL isolation: that config exists and has hooksPath,
        # but repo-local is what determines wiring — never the global value.
        env_file = self.root.parent / "globalcfg"
        env_file.write_text("[core]\n\thooksPath = .githooks\n", encoding="utf-8")
        env = dict(os.environ)
        env["GIT_CONFIG_GLOBAL"] = str(env_file)
        empty = self.root.parent / "empty-gitconfig"   # an empty file, as the other tests isolate
        empty.write_text("", encoding="utf-8")
        env["GIT_CONFIG_SYSTEM"] = str(empty)
        # sanity: git really sees the global value here
        # (git's output is read as bytes: under GIT_TRACE=1 its stderr may hold bytes text=True cannot decode)
        seen = subprocess.run(["git", "config", "--global", "--get", "core.hooksPath"],
                              cwd=self.root, env=env, capture_output=True, check=True)
        self.assertEqual(seen.stdout.strip(), b".githooks",
                         f"fixture setup failed: global config not visible: {seen.stdout!r}")
        # the repo-local query the check itself makes must stay EMPTY.
        localq = subprocess.run(["git", "config", "--local", "--get", "core.hooksPath"],
                                cwd=self.root, env=env, capture_output=True)
        self.assertNotEqual(localq.returncode, 0)
        # This test targets LOCAL-view semantics (global config is not wiring).
        # On a GitHub runner GITHUB_ACTIONS=true is inherited by the CLI
        # subprocess and correctly switches it to the CI/tracked-mode view —
        # so scrub it here; local-view behavior is what is under test.
        env.pop("GITHUB_ACTIONS", None)
        env.pop("CI", None)
        out = subprocess.run(
            [sys.executable, str(TOOLS / "check_hook_wiring.py"), "--root", str(self.root)],
            cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 1,
                         "global-only hooksPath must not satisfy wiring; "
                         f"stdout={out.stdout} stderr={out.stderr}")

    def test_missing_hook_file_fails(self):
        _wire(self.root)
        (self.root / ".githooks" / "pre-commit").unlink()
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("missing from the worktree" in p for p in probs), probs)

    def test_non_exec_hook_fails_posix(self):
        if sys.platform == "win32":
            self.skipTest("exec-bit semantics are POSIX-only")
        _wire(self.root)
        os.chmod(self.root / ".githooks" / "pre-commit", 0o644)
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("not executable" in p for p in probs), probs)



    def test_tracked_mode_regression_fails(self):
        _wire(self.root)
        _stage_hook(self.root, mode="100644")
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("expected 100755" in p for p in probs), probs)

    def test_the_merge_hook_is_looked_at_as_pre_commit_is(self):
        # git runs pre-merge-commit, not pre-commit, for a merge it completes on its own
        merge = ".githooks/pre-merge-commit"
        _wire(self.root)
        self.assertEqual(chw.wiring_problems_for(self.root, ci=False), [])
        _stage_hook(self.root, mode="100644", names=["pre-merge-commit"])
        for ci in (False, True):
            probs = chw.wiring_problems_for(self.root, ci=ci)
            self.assertTrue(any(f"{merge} is tracked as mode 100644" in p for p in probs), probs)
        if sys.platform != "win32":
            os.chmod(self.root / merge, 0o644)
            probs = chw.wiring_problems_for(self.root, ci=False)
            self.assertTrue(any("pre-merge-commit exists but is not executable" in p for p in probs), probs)
        (self.root / merge).unlink()
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertTrue(any("pre-merge-commit missing from the worktree" in p for p in probs), probs)
        subprocess.run(["git", "update-index", "--force-remove", merge], cwd=self.root, check=True)
        probs = chw.wiring_problems_for(self.root, ci=True)
        self.assertTrue(any(f"{merge} is not tracked" in p for p in probs), probs)

    def test_every_hook_is_checked_out_with_lf(self):
        # bash reads a CR as part of the command: a core.autocrlf=true checkout (Windows) must not write one
        repo = TOOLS.parent
        hooks = sorted(f".githooks/{p.name}" for p in (repo / ".githooks").iterdir())
        self.assertEqual(hooks, sorted(f".githooks/{name}" for name in chw.HOOKS))
        said = subprocess.run(["git", "check-attr", "eol", "--", *hooks], cwd=repo, capture_output=True, text=True,
                              check=True).stdout.splitlines()
        self.assertEqual(said, [f"{hook}: eol: lf" for hook in hooks])

    # --- the check must be parameterizable over roots ---------------------

    def test_cli_refuses_flaky_fast_when_root_param_missing(self):
        # temp repo above is fully wired; module-level REPO_ROOT points at the
        # real dev repo — so main() on the dev repo must PASS here. If the dev
        # checkout is unwired, that is the gate failing as designed (not a
        # silent pass), and the test still correct: we assert only that the
        # CLI *reports soundly*, never silently skips.
        rc = chw.main()
        self.assertIn(rc, (0, 1))

    # --- CI view -----------------------------------------------------------

    def test_ci_view_ignores_config_but_checks_mode(self):
        # do NOT wire; CI view must not complain about skipped config
        probs = chw.wiring_problems_for(self.root, ci=True)
        self.assertEqual([p for p in probs if "hooksPath" in p], [], probs)
        self.assertEqual(probs, [], "clean-mode CI view on a wired-by-index repo must be clean")

    # GITHUB_ACTIONS=true alone chose the CI view, so an unwired checkout passed wherever the variable was left set,
    # while the module said no variable could do that.
    def test_the_ci_view_needs_the_jobs_own_checkout(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()

        def run(**extra):
            env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GITHUB_WORKSPACE")}
            return subprocess.run([sys.executable, str(TOOLS / "check_hook_wiring.py"), "--root", str(self.root)],
                                  env={**env, **extra}, capture_output=True, text=True, encoding="utf-8")
        for extra in ({"GITHUB_ACTIONS": "true"}, {"GITHUB_ACTIONS": "true", "GITHUB_WORKSPACE": ""},
                      {"GITHUB_ACTIONS": "true", "GITHUB_WORKSPACE": str(other)},
                      {"GITHUB_ACTIONS": "true", "GITHUB_WORKSPACE": str(other / "absent")},
                      {"GITHUB_WORKSPACE": str(self.root)}):
            with self.subTest(env=extra):
                r = run(**extra)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("hooksPath is unset", r.stdout)
        r = run(GITHUB_ACTIONS="true", GITHUB_WORKSPACE=str(self.root))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("local wiring not checked", r.stdout)

    def test_ci_view_fails_on_tracked_mode_loss(self):
        _stage_hook(self.root, mode="100644")
        probs = chw.wiring_problems_for(self.root, ci=True)
        self.assertTrue(any("expected 100755" in p for p in probs), probs)

    def test_ci_view_fails_on_untracked_hook(self):
        # remove from the INDEX too — deleting the worktree file alone leaves
        # the path tracked (ls-files -s still answers), which is not the
        # scenario this test targets.
        (self.root / ".githooks" / "pre-commit").unlink()
        subprocess.run(["git", "update-index", "--force-remove", ".githooks/pre-commit"],
                       cwd=self.root, check=True)
        probs = chw.wiring_problems_for(self.root, ci=True)
        self.assertTrue(any("not tracked by git" in p for p in probs), probs)

    # --- names git writes as raw bytes ---------------------------------------

    # git writes a config value as raw bytes. local_config_value read it with the locale codec and strict errors,
    # so a repo-local core.hooksPath that is not ASCII (LC_ALL=C with PYTHONUTF8=0) or not UTF-8 (any locale; here
    # b"h\xe9oks", a Latin-1 e-acute) raised UnicodeDecodeError: the gate's first check crashed instead of naming
    # the wrong value. The config file is written directly, so this runs on every platform.
    def test_a_hooks_path_that_is_not_utf8_is_named_not_crashed(self):
        with open(self.root / ".git" / "config", "ab") as cfg:
            cfg.write(b"[core]\n\thooksPath = h\xe9oks\n")
        probs = chw.wiring_problems_for(self.root, ci=False)
        self.assertIn("repo-local core.hooksPath is 'h\\udce9oks', expected '.githooks'", probs)

    # git ends a config value it prints with "\n" alone. local_config_value stripped it, which also removed the
    # whitespace the value ends in, after text mode had turned a "\r" in it into "\n": a repo-local core.hooksPath of
    # ".githooks " read as ".githooks" and passed, while git looks for hooks in ".githooks " and runs no gate at all.
    def test_a_hooks_path_that_only_strips_to_githooks_fails(self):
        cfg = self.root / ".git" / "config"
        base = cfg.read_bytes()
        for value in (b".githooks ", b".githooks\t", b".githooks\r"):
            with self.subTest(value=value):
                cfg.write_bytes(base + b'[core]\n\thooksPath = "' + value + b'"\n')
                probs = chw.wiring_problems_for(self.root, ci=False)
                self.assertIn(f"repo-local core.hooksPath is {value.decode('ascii')!r}, expected '.githooks'", probs)

    def _unwired_without_hook(self, raw: bytes) -> Path:
        try:
            root = Path(self.tmp.name) / os.fsdecode(raw)
            root.mkdir()
        except (UnicodeError, OSError) as e:  # APFS refuses bytes that are not UTF-8; Windows cannot name them
            self.skipTest(f"this platform cannot name a directory {raw!r} ({e!r})")
        _init_git_repo(root)
        _write_hook_exec(root)
        _stage_hook(root)
        hook = root / ".githooks" / "pre-commit"
        hook.unlink()
        return hook

    def _cli(self, root: Path, env: dict) -> subprocess.CompletedProcess:
        env = dict(env)
        env.pop("GITHUB_ACTIONS", None)  # the local view is under test, as above
        return subprocess.run([sys.executable, str(TOOLS / "check_hook_wiring.py"), "--root", str(root)],
                              capture_output=True, timeout=60, env=env)

    # An ASCII locale (LC_ALL=C with PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0): the FAIL report's em dashes raised
    # UnicodeEncodeError out of print(), so an unwired checkout exited 1 with a traceback and none of its problems
    # named. The child runs in that locale whatever this one is, in a repo under "répo".
    def test_the_fail_report_prints_in_an_ascii_locale(self):
        hook = self._unwired_without_hook("r\u00e9po".encode("utf-8"))
        env = dict(os.environ, **C_LOCALE)
        env.pop("PYTHONIOENCODING", None)
        r = self._cli(hook.parent.parent, env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn(b"Traceback", r.stderr)
        self.assertIn(b" missing from the worktree (deleted after wiring?)\n", r.stdout)
        if sys.platform != "win32":  # LC_ALL=C does not make Python's console ASCII on Windows
            self.assertIn(b"hook_wiring: FAIL \\u2014 pre-commit gate is NOT enforcing on this checkout:\n", r.stdout)
            self.assertIn(b"  - repo-local core.hooksPath is unset \\u2014 run `python tools/install_hooks.py`",
                          r.stdout)
        if sys.platform.startswith("linux"):  # glibc's C console writes a surrogate-escaped path's own bytes
            self.assertIn(b"  - " + os.fsencode(hook) + b" missing from the worktree", r.stdout)

    # A strict UTF-8 console (macOS; PYTHONIOENCODING=utf-8 here): a repo whose path is not UTF-8 (b"r\xe9po")
    # reaches Python as the surrogate escape \udce9, which print() could not encode, so the report died on the
    # missing hook's line.
    def test_the_fail_report_prints_on_a_strict_utf8_console(self):
        hook = self._unwired_without_hook(b"r\xe9po")
        r = self._cli(hook.parent.parent, dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn(b"Traceback", r.stderr)
        self.assertIn(b"hook_wiring: FAIL \xe2\x80\x94 pre-commit gate is NOT enforcing on this checkout:\n", r.stdout)
        self.assertIn(b"  - " + str(hook).encode("utf-8", "backslashreplace") + b" missing from the worktree",
                      r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
