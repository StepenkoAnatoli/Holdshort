#!/usr/bin/env python3
"""Tests for tools/run_regression.py: each check runs without the caller's `git -c` settings
or the caller's repository variables.

`git -c name=value commit` puts the setting in GIT_CONFIG_PARAMETERS (newer Git can also
use GIT_CONFIG_COUNT with GIT_CONFIG_KEY_<n> and GIT_CONFIG_VALUE_<n>). The pre-commit hook
inherits it, so the gate and every git process its checks start would read it as config.
tools/setup_machine.sh makes its proof commits that way. Inside the hook, the identity it
passed reached tools/test_install_hooks.py, which then read "setup-gate-proof" where it
expected the test repository's own user.name. The gate refused the proof commit, and the
scheduled onboarding-proof job failed. The gate is green when run on its own, so the
other jobs did not catch it.

Pins:
  * check_env() drops GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT and every
    GIT_CONFIG_KEY_<n> / GIT_CONFIG_VALUE_<n>, and keeps everything else, including
    GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM (the tests' own isolation);
  * a real git process given check_env() reads the repository's config, while the same
    git given the unscrubbed environment reads the injected value (so this test can fail);
  * check_env() also drops every variable that points git at a repository or a part of one
    (GIT_DIR, GIT_COMMON_DIR, GIT_CONFIG, GIT_OBJECT_DIRECTORY, ...), which the pre-commit
    hook would otherwise hand the gate from the commit: the list holds every name the Git
    running the test reads (`git rev-parse --local-env-vars`), and a scratch repository's
    `git config`, which wrote the user's config under GIT_COMMON_DIR or GIT_CONFIG, writes its
    own once they are dropped, and holds the identity it set;
  * check_env() sets GIT_NO_REPLACE_OBJECTS=1 whatever the caller had, and so does
    isolate_git_config(): a real git given check_env() reads the blob a commit records, where
    the unscrubbed environment reads its refs/replace replacement, in a checkout and in
    history alike (CI fetches no replacement);
  * check_env() keeps XDG_CONFIG_HOME and GIT_CONFIG_GLOBAL: the gate's checks may read
    personal config (tools/check_credential_hygiene.py), while a test reads none, from
    ~/.gitconfig, ~/.config/git/config or $XDG_CONFIG_HOME/git/config;
  * main() passes that environment to every check;
  * every test file that starts git drops that config itself when it loads (tools/git_env.py),
    so it is isolated when run on its own too: checked over the source of each test file, and
    end to end by running tools/test_task_ids.py under `-c commit.gpgsign=true`, which made
    its fixture commits ask for a signing key before the drop was added;
  * the checks that audit local state git does not track (the live-fill sheet, the messages
    store) also run on the checkout named by --local-state-root. The pre-commit hook runs the
    gate in a temporary worktree that holds none of that state, so without the copies both
    checks passed whatever the user's checkout held. The original checks still run first, on
    the gate's own checkout: where that state is tracked, the committed copy is the one there.
    A value that is not the top of a checkout of the gate's own repository fails the gate
    before any check runs (an unrelated directory holds no state, so both copies would pass),
    and the real checkers, given the added arguments, fail on bad state in the named checkout.
    A checkout's path is read from git whole: on POSIX, one that ends in spaces, a newline or
    a carriage return is accepted, linked worktrees of it included;
  * the checks that audit the user's machine through a home directory (credential_hygiene,
    custody_acl, app_db_secrets) run, with --local-state-root, in the named checkout with HOME
    set to it, in place of their run in the gate's checkout, as the stash-based hook ran
    them. The gate's own checker runs (absolute path), loading no code from that checkout and
    writing no bytecode there. On POSIX, with the real checkers: a legacy custody folder or an
    app store in the checkout fails the gate, which the hook's HOME (the gate's worktree) hid;
    and credential_hygiene reads the git config that applies to the user's checkout (an
    includeIf "onbranch:" in global or local config, a relative GIT_CONFIG_GLOBAL), where from a
    detached worktree the same checker refused a clean checkout or passed a stale credential.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import sqlite3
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

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("run_regression", TOOLS / "run_regression.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

INJECTED = {
    "GIT_CONFIG_PARAMETERS": "'user.name'='setup-gate-proof'",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "user.email",
    "GIT_CONFIG_VALUE_0": "setup-gate-proof@example.invalid",
}


class CheckEnv(unittest.TestCase):
    def test_command_line_config_is_dropped_and_the_rest_kept(self):
        parent = {
            **INJECTED,
            "GIT_CONFIG_KEY_1": "core.hooksPath",
            "GIT_CONFIG_VALUE_1": "/elsewhere",
            "GIT_CONFIG_GLOBAL": "/tmp/isolated-global",
            "GIT_CONFIG_SYSTEM": "/tmp/isolated-system",
            "GIT_AUTHOR_NAME": "kept",
            "PATH": "/usr/bin",
            "HOME": "/repo",
        }
        env = gate.check_env(parent)
        for name in (*INJECTED, "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1"):
            self.assertNotIn(name, env)
        for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_AUTHOR_NAME", "PATH", "HOME"):
            self.assertEqual(env[name], parent[name])
        self.assertIn("GIT_CONFIG_PARAMETERS", parent, "the caller's mapping must not be changed")

    def test_git_reads_the_repository_config_not_the_callers(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            empty = tmp / "empty-config"
            empty.write_text("", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty))
            repo = tmp / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, env=base, check=True)
            subprocess.run(["git", "config", "user.name", "Original Developer"],
                           cwd=repo, env=base, check=True)

            def user_name(env):
                return subprocess.run(["git", "config", "user.name"], cwd=repo, env=env,
                                      capture_output=True, text=True, check=True).stdout.strip()

            leaked = {**base, **INJECTED}
            self.assertEqual(user_name(leaked), "setup-gate-proof",
                             "precondition: git reads the injected value when it is not dropped")
            self.assertEqual(user_name(gate.check_env(leaked)), "Original Developer")


class RepositoryVariables(unittest.TestCase):
    """check_env() drops every variable that points git at a repository or a part of one."""

    def test_they_are_dropped_and_the_rest_kept(self):
        parent = {name: "/user/repo/.git" for name in _git_env.REPOSITORY_LOCATION}
        parent.update(GIT_AUTHOR_NAME="kept", GIT_CONFIG_GLOBAL="/tmp/isolated-global",
                      XDG_CONFIG_HOME="/home/user/.config", PATH="/usr/bin")
        env = gate.check_env(parent)
        for name in _git_env.REPOSITORY_LOCATION - {"GIT_NO_REPLACE_OBJECTS"}:
            self.assertNotIn(name, env)
        # the caller's value is dropped; replacement objects are off for every check
        self.assertEqual(env["GIT_NO_REPLACE_OBJECTS"], "1")
        self.assertEqual(gate.check_env({"PATH": "/usr/bin"})["GIT_NO_REPLACE_OBJECTS"], "1")
        # personal config is the checks' own to read (tools/check_credential_hygiene.py)
        for name in ("GIT_AUTHOR_NAME", "GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "PATH"):
            self.assertEqual(env[name], parent[name])
        self.assertEqual(parent["GIT_NO_REPLACE_OBJECTS"], "/user/repo/.git",
                         "the caller's mapping must not be changed")

    def test_no_check_or_test_applies_a_replacement_object(self):
        # refs/replace makes git read another object in a recorded one's place, in a checkout
        # and in history (tools/check_calibration_evidence.py reads history); CI fetches none.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            empty = tmp / "empty-config"
            empty.write_text("", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty),
                        GIT_AUTHOR_NAME="A", GIT_AUTHOR_EMAIL="a@example.invalid",
                        GIT_COMMITTER_NAME="A", GIT_COMMITTER_EMAIL="a@example.invalid")
            repo = tmp / "repo"
            repo.mkdir()

            def git(*args, env=base, stdin=None):
                return subprocess.run(["git", *args], cwd=repo, env=env, input=stdin,
                                      capture_output=True, text=True, check=True).stdout

            git("init", "-q")
            (repo / "f.txt").write_text("recorded\n", encoding="utf-8")
            git("add", "f.txt")
            git("commit", "-q", "-m", "x")
            recorded = git("rev-parse", "HEAD:f.txt").strip()
            git("replace", recorded, git("hash-object", "-w", "--stdin", stdin="replaced\n").strip())
            self.assertEqual(git("show", "HEAD:f.txt"), "replaced\n",
                             "precondition: the unscrubbed environment applies the replacement")
            for given in (base, {**base, "GIT_NO_REPLACE_OBJECTS": ""}):
                with self.subTest(caller=given.get("GIT_NO_REPLACE_OBJECTS")):
                    self.assertEqual(git("show", "HEAD:f.txt", env=gate.check_env(given)),
                                     "recorded\n")
            code = ("import importlib.util, subprocess, sys\n"
                    "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
                    "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                    "m.isolate_git_config()\n"
                    "sys.stdout.write(subprocess.run(['git', 'show', 'HEAD:f.txt'],"
                    " capture_output=True, text=True, check=True).stdout)\n")
            test = subprocess.run([sys.executable, "-c", code, str(TOOLS / "git_env.py")],
                                  cwd=repo, env=base, capture_output=True, text=True, check=True)
            self.assertEqual(test.stdout, "recorded\n")

    def test_the_list_holds_every_name_this_git_reads(self):
        listed = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True,
                                text=True, check=True).stdout.split()
        self.assertIn("GIT_COMMON_DIR", listed, "precondition: git lists its variables")
        missing = set(listed) - {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"} - _git_env.REPOSITORY_LOCATION
        self.assertEqual(missing, set(), "tools/git_env.py must drop every name git lists")

    def test_a_scratch_repository_keeps_its_config_to_itself(self):
        # What tools/test_install_hooks.py does in its own repository, with GIT_COMMON_DIR or
        # GIT_CONFIG naming the user's: `git config` wrote the user's config. The scratch
        # repository is made without the variable (Git 2.43 refuses `git init` under
        # GIT_COMMON_DIR); its identity is set with the environment under test.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            empty = tmp / "empty-config"
            empty.write_text("", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty))
            user = tmp / "user"
            user.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=user, env=base, check=True)
            subprocess.run(["git", "config", "user.name", "Original Developer"], cwd=user, env=base,
                           check=True)
            config = (user / ".git" / "config").read_bytes()
            for name, value in (("GIT_COMMON_DIR", user / ".git"),
                                ("GIT_CONFIG", user / ".git" / "config")):
                for scrubbed in (False, True):
                    with self.subTest(variable=name, scrubbed=scrubbed):
                        scratch = tmp / f"scratch-{name}-{scrubbed}"
                        scratch.mkdir()
                        leaked = {**base, name: str(value)}
                        env = gate.check_env(leaked) if scrubbed else leaked
                        subprocess.run(["git", "init", "-q"], cwd=scratch, env=base, check=True,
                                       capture_output=True)
                        subprocess.run(["git", "config", "user.name", "Scratch Test User"],
                                       cwd=scratch, env=env, check=True)
                        changed = (user / ".git" / "config").read_bytes() != config
                        own = subprocess.run(["git", "config", "--local", "user.name"], cwd=scratch,
                                             env=base, capture_output=True, text=True).stdout.strip()
                        self.assertEqual(own, "" if not scrubbed else "Scratch Test User",
                                         "the scratch repository holds the identity it set")
                        self.assertEqual(changed, not scrubbed,
                                         "precondition: unscrubbed, git writes the user's config"
                                         if not scrubbed else "scrubbed, it must not")
                        (user / ".git" / "config").write_bytes(config)


class MainUsesCheckEnv(unittest.TestCase):
    def test_every_check_gets_the_scrubbed_environment(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(kwargs)
            return subprocess.CompletedProcess(cmd, 0)

        checks = [("a", ["true"]), ("b", ["true"])]
        with mock.patch.dict(os.environ, INJECTED), \
                mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate.subprocess, "run", side_effect=fake_run), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main([]), 0)
        self.assertEqual(len(calls), len(checks))
        for kwargs in calls:
            self.assertIn("env", kwargs)
            for name in INJECTED:
                self.assertNotIn(name, kwargs["env"])


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


class LocalState(unittest.TestCase):
    """The checks that audit untracked local state also run on the checkout the hook names."""

    def test_without_a_checkout_every_check_is_as_it_is(self):
        as_listed = [(name, cmd, None) for name, cmd in gate.CHECKS]
        self.assertEqual(gate.commands(), as_listed)
        self.assertEqual(gate.commands(None), as_listed)

    def test_a_checkout_adds_a_copy_of_each_local_state_check_after_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            got = gate.commands(root)
            added = {"live_fill_sheet_integrity": ["--sheet", str(root / "tools" / "live_fill_sheet.json")],
                     "message_schema": ["--store", str(root / ".local" / "messages.db")]}
            expected = []
            for name, cmd in gate.CHECKS:
                if name in gate.HOME_CHECKS:
                    # in the user's checkout, in place of the gate's (HomeChecks below)
                    expected.append((f"{name} (home and git config of {root})",
                                     [cmd[0], str(gate.REPO_ROOT / cmd[1]), *cmd[2:]], root))
                    continue
                # The check itself, unchanged: it audits the gate's own checkout, where a
                # tracked copy of the state is the one being committed.
                expected.append((name, cmd, None))
                if name in added:
                    expected.append((f"{name} (local state in {root})", cmd + added[name], None))
            self.assertEqual(got, expected)
            self.assertEqual(len(got), len(gate.CHECKS) + len(added))

    def test_every_local_state_check_is_a_gate_check(self):
        # Renaming a check must not silently drop its copy.
        self.assertEqual(set(gate.LOCAL_STATE_ARGS) - {n for n, _ in gate.CHECKS}, set())
        self.assertEqual(set(gate.HOME_CHECKS) - {n for n, _ in gate.CHECKS}, set())

    def test_only_the_top_of_a_checkout_of_the_same_repository_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            main, other = tmp / "main", tmp / "other"
            for repo in (main, other):
                repo.mkdir()
                _git("init", "-q", cwd=repo)
                _git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "--allow-empty", "-m", "base", cwd=repo)
            linked = tmp / "linked"
            _git("worktree", "add", "-q", "--detach", str(linked), cwd=main)
            # Checkouts whose paths end in spaces, a newline or a carriage return: git prints
            # them whole, and only its line ending may be taken off (text mode would turn a
            # carriage return before it into a newline). Not on Windows, where no path ends in
            # any of them.
            spaced_accepted, spaced_refused = [], []
            if sys.platform != "win32":
                for name in ("spaced  ", "newline\n", "return\r"):
                    spaced = tmp / name
                    spaced.mkdir()
                    _git("init", "-q", cwd=spaced)
                    _git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                         "commit", "-q", "--allow-empty", "-m", "base", cwd=spaced)
                    spaced_linked = tmp / f"{name} linked{name}"
                    _git("worktree", "add", "-q", "--detach", str(spaced_linked), cwd=spaced)
                    spaced_accepted += [(spaced, spaced), (spaced_linked, spaced),
                                        (spaced, spaced_linked)]
                    spaced_refused.append(spaced)
            # A checkout whose .git is a file naming a git directory elsewhere.
            separate = tmp / "separate"
            _git("init", "-q", f"--separate-git-dir={tmp / 'separate.git'}", str(separate), cwd=tmp)
            _git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "base", cwd=separate)
            separate_linked = tmp / "separate-linked"
            _git("worktree", "add", "-q", "--detach", str(separate_linked), cwd=separate)
            (main / "sub").mkdir()
            (tmp / "plain").mkdir()
            (tmp / "file").write_text("x", encoding="utf-8")
            for value, gate_checkout in [(main, main), (linked, main), (main, linked),
                                         (separate, separate), (separate, separate_linked),
                                         (separate_linked, separate)] + spaced_accepted:
                with self.subTest(accepted=value.name, gate=gate_checkout.name):
                    self.assertEqual(gate.local_state_root(str(value), gate_checkout), value)
            for value in [other, main / "sub", tmp / "plain", tmp / "file", tmp / "missing",
                          Path("relative-dir"), separate] + spaced_refused:
                with self.subTest(refused=str(value)):
                    with self.assertRaises(ValueError) as caught:
                        gate.local_state_root(str(value), main)
                    self.assertIn(gate.LOCAL_STATE_OPTION, str(caught.exception))

    def test_a_refused_checkout_fails_the_gate_before_any_check(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as tmp:
            unrelated = Path(tmp).resolve() / "unrelated"
            unrelated.mkdir()
            _git("init", "-q", cwd=unrelated)
            for value in (str(unrelated), str(Path(tmp) / "missing"), "relative-dir"):
                with self.subTest(value=value):
                    checks = []

                    def run(cmd, **kwargs):
                        if cmd[:1] == ["git"]:
                            return real_run(cmd, **kwargs)  # the gate's own check of the value
                        checks.append(cmd)
                        return subprocess.CompletedProcess(cmd, 0)

                    with mock.patch.object(gate.subprocess, "run", side_effect=run), \
                            mock.patch("builtins.print") as printed:
                        self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, value]), 1)
                    self.assertEqual(checks, [], "no check may run")
                    self.assertIn(gate.LOCAL_STATE_OPTION, str(printed.call_args_list))

    def test_the_gate_runs_both_copies_for_its_own_checkout(self):
        calls = []

        def run(cmd, **kwargs):
            if cmd[:1] == ["git"]:
                return real_run(cmd, **kwargs)
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        real_run = subprocess.run
        checks = [("live_fill_sheet_integrity", ["sheet-check"]), ("other", ["other-check"])]
        root = gate.REPO_ROOT.resolve()
        with mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate.subprocess, "run", side_effect=run), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, str(root)]), 0)
        self.assertEqual(calls, [["sheet-check"],
                                 ["sheet-check", "--sheet", str(root / "tools" / "live_fill_sheet.json")],
                                 ["other-check"]])

    def test_the_gate_runs_a_home_check_in_the_checkout_with_home_set_to_it(self):
        calls = []

        def run(cmd, **kwargs):
            if cmd[:1] == ["git"]:
                return real_run(cmd, **kwargs)
            calls.append((cmd, kwargs))
            return subprocess.CompletedProcess(cmd, 0)

        real_run = subprocess.run
        checks = [("credential_hygiene", ["python", "tools/check_credential_hygiene.py"]),
                  ("other", ["other-check"])]
        root = gate.REPO_ROOT.resolve()
        with mock.patch.dict(os.environ, {"HOME": "/caller-home", **INJECTED}), \
                mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate.subprocess, "run", side_effect=run), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, str(root)]), 0)
        (home_cmd, home_kw), (other_cmd, other_kw) = calls
        self.assertEqual(home_cmd, ["python", str(gate.REPO_ROOT / "tools" / "check_credential_hygiene.py")])
        self.assertEqual((home_kw["cwd"], home_kw["env"]["HOME"]), (root, str(root)))
        self.assertEqual(other_cmd, ["other-check"])
        self.assertEqual((other_kw["cwd"], other_kw["env"]["HOME"]), (gate.REPO_ROOT, "/caller-home"))
        for kwargs in (home_kw, other_kw):
            for name in INJECTED:
                self.assertNotIn(name, kwargs["env"], "both run with check_env()")

    def test_the_redirected_checkers_audit_the_named_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            redirected = {n: c for n, c, _ in gate.commands(root) if n.endswith(f" (local state in {root})")}
            self.assertEqual(len(redirected), len(gate.LOCAL_STATE_ARGS))

            def run(name):
                return subprocess.run(redirected[name], cwd=gate.REPO_ROOT, env=gate.check_env(),
                                      capture_output=True, text=True, timeout=120)

            for name in redirected:
                with self.subTest(state="none", check=name):
                    done = run(name)
                    self.assertEqual(done.returncode, 0,
                                     "precondition: a checkout with no local state passes\n"
                                     + done.stdout + done.stderr)
            (root / "tools").mkdir()
            (root / "tools" / "live_fill_sheet.json").write_text("{not json", encoding="utf-8")
            (root / ".local").mkdir()
            conn = sqlite3.connect(str(root / ".local" / "messages.db"))
            conn.execute("CREATE TABLE messages (body TEXT)")  # no redaction triggers
            conn.commit()
            conn.close()
            for name in redirected:
                with self.subTest(state="bad", check=name):
                    done = run(name)
                    self.assertNotEqual(done.returncode, 0,
                                        "bad local state in the named checkout must fail the check\n"
                                        + done.stdout + done.stderr)


def _piece(*parts: str) -> str:
    """A fixture value assembled at run time, so no literal in this file looks like one."""
    return "".join(parts)


@unittest.skipIf(sys.platform == "win32", "on Windows these checkers read USERPROFILE, which the hook "
                 "leaves as it is, and the credential store they list is the machine's own")
class HomeChecks(unittest.TestCase):
    """With a local-state checkout, the checks that read the user's home run in it, with HOME
    set to it, as the stash-based hook ran them; the real checkers, on a user's checkout and a
    detached worktree of the same repository (the gate's checkout)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)], check=False))
        empty = self.tmp / "empty-config"
        empty.write_text("", encoding="utf-8")
        drop = ("USERPROFILE", "XDG_CONFIG_HOME", "APPDATA", "GH_CONFIG_DIR", "FREEBUFF_APP_DB_DIR",
                "PYTHONPATH")
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in drop}
        base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty))
        self.user, self.worktree = self.tmp / "user", self.tmp / "gate-worktree"
        self.user.mkdir()
        for args in (["init", "-q", "-b", "main"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                      "--allow-empty", "-m", "base"],
                     ["worktree", "add", "-q", "--detach", str(self.worktree)]):
            subprocess.run(["git", *args], cwd=self.user, env=base, check=True, capture_output=True)
        self.base = base

    def run_check(self, name, env, cwd=None, home=None):
        """`name` as the gate runs it with the user's checkout as the local-state root; with
        cwd and home, the same command from another directory and home instead."""
        (cmd, placed_home), = [(c, h) for n, c, h in gate.commands(self.user) if n.split(" ")[0] == name]
        where, placed = gate.placement(placed_home, gate.check_env(env))
        if cwd is not None:
            where, placed = cwd, {**placed, "HOME": str(home)}
        return subprocess.run(cmd, cwd=where, env=placed, capture_output=True, text=True, timeout=120)

    def credentials_file(self):
        (self.user / ".git-credentials").write_text(
            _piece("https://", "someone:", "not-a-secret", "@example.invalid") + "\n", encoding="utf-8")

    def assert_context(self, env, user_exit, worktree_exit):
        done = self.run_check("credential_hygiene", env)
        self.assertEqual(done.returncode, user_exit, done.stdout + done.stderr)
        # the same checker, home and environment, from the detached worktree: the config differs
        elsewhere = self.run_check("credential_hygiene", env, cwd=self.worktree, home=self.user)
        self.assertEqual(elsewhere.returncode, worktree_exit,
                         "precondition: the worktree's git config differs\n" + elsewhere.stdout + elsewhere.stderr)
        stale = "stale-plaintext-credential: store-file:example.invalid"
        for exit_code, out in ((user_exit, done.stdout), (worktree_exit, elsewhere.stdout)):
            (self.assertIn if exit_code == 1 else self.assertNotIn)(stale, out)

    def test_a_conditional_include_in_global_config_applies_as_in_the_users_checkout(self):
        # helper=store only on branch main: the user's .git-credentials is in use there, and
        # a detached worktree would call it stale (a false refusal).
        (self.tmp / "store.inc").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        glob = self.tmp / "global-config"
        glob.write_text(f'[includeIf "onbranch:main"]\n\tpath = {self.tmp / "store.inc"}\n', encoding="utf-8")
        self.credentials_file()
        self.assert_context({**self.base, "GIT_CONFIG_GLOBAL": str(glob)}, user_exit=0, worktree_exit=1)

    def test_a_relative_global_config_path_applies_as_in_the_users_checkout(self):
        (self.user / ".test-global-config").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        self.credentials_file()
        self.assert_context({**self.base, "GIT_CONFIG_GLOBAL": ".test-global-config"}, user_exit=0,
                            worktree_exit=1)

    def test_a_conditional_reset_in_local_config_is_not_missed(self):
        # helper=store everywhere, cleared on branch main: in the user's checkout the file is
        # stale, and a detached worktree would pass it (a false clean).
        glob = self.tmp / "global-config"
        glob.write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        (self.tmp / "reset.inc").write_text("[credential]\n\thelper =\n", encoding="utf-8")
        subprocess.run(["git", "config", "includeIf.onbranch:main.path", str(self.tmp / "reset.inc")],
                       cwd=self.user, env=self.base, check=True)
        self.credentials_file()
        self.assert_context({**self.base, "GIT_CONFIG_GLOBAL": str(glob)}, user_exit=1, worktree_exit=0)

    def test_a_legacy_custody_folder_in_the_checkout_fails_the_gate(self):
        (self.user / ".secrets" / "smart-router").mkdir(parents=True)
        done = self.run_check("credential_hygiene", self.base)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("legacy custody folder", done.stderr)
        hidden = self.run_check("credential_hygiene", self.base, cwd=self.worktree, home=self.worktree)
        self.assertEqual(hidden.returncode, 0,
                         "precondition: with HOME the gate's worktree it is not seen\n" + hidden.stderr)

    def test_an_app_store_in_the_checkout_fails_the_gate(self):
        store = self.user / ".config" / "freebuff-desktop" / "desktop-v2.db"
        store.parent.mkdir(parents=True)
        store.write_bytes(b"prefix " + _piece("gh", "p_", "Zq7" * 12).encode() + b" suffix")
        done = self.run_check("app_db_secrets", self.base)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        hidden = self.run_check("app_db_secrets", self.base, cwd=self.worktree, home=self.worktree)
        self.assertEqual(hidden.returncode, 0,
                         "precondition: with HOME the gate's worktree it is not seen\n" + hidden.stdout)

    def test_nothing_is_loaded_from_or_written_to_the_checkout(self):
        # A user site directory under HOME would run code from the user's checkout at Python's
        # start (usercustomize), and a relative PYTHONPATH entry would import from it.
        site = subprocess.run([sys.executable, "-c", "import site, sys; print(site.getusersitepackages())"],
                              env={**self.base, "HOME": str(self.user)}, capture_output=True, text=True,
                              check=True).stdout.strip()
        marker = self.tmp / "loaded"
        for where in (Path(site), self.user / "rel"):
            where.mkdir(parents=True, exist_ok=True)
            for module in ("usercustomize", "json", "re"):
                (where / f"{module}.py").write_text(
                    f"open({str(marker)!r}, 'a').write({str(where)!r} + '\\n')\nraise SystemExit(99)\n",
                    encoding="utf-8")
        # macOS's own python3 keeps bytecode under ~/Library/Caches (sys.pycache_prefix)
        env = {**self.base, "PYTHONPATH": os.pathsep.join(["rel", ""]),
               "PYTHONPYCACHEPREFIX": str(self.user / "Library" / "Caches" / "com.apple.python")}
        before = sorted(p for p in self.user.rglob("*") if ".git" not in p.parts)
        for name in gate.HOME_CHECKS:
            with self.subTest(check=name):
                done = self.run_check(name, env)
                self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
                self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        self.assertEqual(sorted(p for p in self.user.rglob("*") if ".git" not in p.parts), before,
                         "nothing written in the user's checkout")

    def test_placement(self):
        env = {"PATH": "/usr/bin", "PYTHONPATH": os.pathsep.join(["", "rel", "/abs"])}
        self.assertEqual(gate.placement(None, env), (gate.REPO_ROOT, env))
        where, placed = gate.placement(self.user, env)
        self.assertEqual(where, self.user)
        self.assertEqual(placed, {"PATH": "/usr/bin", "HOME": str(self.user), "PYTHONNOUSERSITE": "1",
                                  "PYTHONDONTWRITEBYTECODE": "1",
                                  "PYTHONPATH": os.pathsep.join([str(gate.REPO_ROOT),
                                                                 str(gate.REPO_ROOT / "rel"), "/abs"])})
        self.assertEqual(env["PYTHONPATH"], os.pathsep.join(["", "rel", "/abs"]), "the caller's mapping is kept")
        self.assertEqual(gate.placement(self.user, {"PYTHONPATH": ""})[1]["PYTHONPATH"], "")


# Which test files must call isolate_git_config(), read from their syntax trees. This is
# a convention check, not proof that every git process is isolated: a test that reaches git
# only through another module (no "git" string in its own code) is not seen. The behavioural
# tests below cover the helper itself.
#
# Calibration subject-pack trees are fixture code copied into throwaway repositories, not
# tests this gate runs, so they are not required to call the helper.
_NOT_GATE_TESTS = ("tools/calibration/subject-pack/",)


def _gate_test_files(root: Path) -> list[Path]:
    found = [*(root / "tools").rglob("test_*.py"), *(root / "tests").rglob("*.py")]
    return sorted(f for f in found if "__pycache__" not in f.parts
                  and not f.relative_to(root).as_posix().startswith(_NOT_GATE_TESTS))


def _is_git_program(value) -> bool:
    if not isinstance(value, str):
        return False
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name in ("git", "git.exe")


def starts_git(source: str) -> bool:
    """True when the code names the git program as a string anywhere: an argument list or
    tuple, a variable, a shutil.which() call. Docstrings and comments do not count."""
    tree = ast.parse(source)
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                       ast.ClassDef))
                  and node.body and isinstance(node.body[0], ast.Expr)
                  and isinstance(node.body[0].value, ast.Constant)}
    return any(isinstance(node, ast.Constant) and id(node) not in docstrings
               and _is_git_program(node.value) for node in ast.walk(tree))


def isolates_at_load(source: str) -> bool:
    """True when a top-level statement calls isolate_git_config(), so it runs on import,
    before any test. A comment, a string or a call inside a function does not count."""
    for stmt in ast.parse(source).body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            func = stmt.value.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name == "isolate_git_config":
                return True
    return False


class TestsIsolateGitConfig(unittest.TestCase):
    def test_every_test_file_that_starts_git_isolates_it(self):
        root = TOOLS.parent
        starting_git = [f for f in _gate_test_files(root)
                        if starts_git(f.read_text(encoding="utf-8"))]
        self.assertIn(TOOLS / "test_install_hooks.py", starting_git,
                      "precondition: the check finds the file this bug was seen in")
        missing = [f.relative_to(root).as_posix() for f in starting_git
                   if not isolates_at_load(f.read_text(encoding="utf-8"))]
        self.assertEqual(missing, [], "these test files start git without calling "
                         "isolate_git_config() from tools/git_env.py at the top level")

    def test_the_check_sees_git_however_it_is_spelled(self):
        for source in ('subprocess.run(["git", "status"])',
                       'subprocess.run(("git", "status"))',
                       'GIT = "git"\nsubprocess.run([GIT, "status"])',
                       'subprocess.run([shutil.which("git"), "status"])',
                       'subprocess.run(["/usr/bin/git", "status"])',
                       'subprocess.run([r"C:\\Program Files\\Git\\cmd\\git.exe", "status"])'):
            with self.subTest(source=source):
                self.assertTrue(starts_git(source))
        for source in ('"""Runs git in a fixture."""\nx = 1',
                       '# subprocess.run(["git"])\nx = 1',
                       'subprocess.run(["gitleaks", "detect"])'):
            with self.subTest(source=source):
                self.assertFalse(starts_git(source))

    def test_only_a_real_top_level_call_counts_as_isolating(self):
        self.assertTrue(isolates_at_load("_git_env.isolate_git_config()\n"))
        self.assertTrue(isolates_at_load("isolate_git_config()\n"))
        for source in ("# _git_env.isolate_git_config()\n",
                       "NOTE = '_git_env.isolate_git_config()'\n",
                       "def setUpModule():\n    _git_env.isolate_git_config()\n",
                       "if False:\n    _git_env.isolate_git_config()\n",
                       "_git_env.isolate_git_config\n"):
            with self.subTest(source=source):
                self.assertFalse(isolates_at_load(source))

    def test_personal_config_is_replaced_by_an_empty_file(self):
        # A real file, not /dev/null, so it reads the same on every platform. This file
        # called isolate_git_config() when it loaded.
        path = Path(os.environ["GIT_CONFIG_GLOBAL"])
        self.assertNotEqual(str(path), "/dev/null")
        self.assertTrue(path.is_file(), path)
        self.assertEqual(path.stat().st_size, 0)

    def test_a_test_ignores_personal_config_as_under_the_hook(self):
        # A test reads no personal config, wherever git would find it: under the hook (whose
        # HOME hides ~/.gitconfig, but not an XDG_CONFIG_HOME the caller set) and run on its
        # own alike. The gate's checks still read it (see check_env()).
        placements = {
            "~/.gitconfig": lambda home, xdg: home / ".gitconfig",
            "~/.config/git/config": lambda home, xdg: home / ".config" / "git" / "config",
            "$XDG_CONFIG_HOME/git/config": lambda home, xdg: xdg / "git" / "config",
        }
        for where, path_of in placements.items():
            with self.subTest(where=where), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                home, xdg = tmp / "home", tmp / "xdg"
                personal = path_of(home, xdg)
                personal.parent.mkdir(parents=True)
                personal.write_text("[commit]\n\tgpgsign = true\n", encoding="utf-8")
                home.mkdir(exist_ok=True)
                repo = tmp / "repo"
                repo.mkdir()
                env = {k: v for k, v in os.environ.items()
                       if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"}
                env["HOME"] = str(home)
                if where.startswith("$XDG"):
                    env["XDG_CONFIG_HOME"] = str(xdg)
                subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)

                def gpgsign(isolate):
                    code = ("import importlib.util, subprocess, sys\n"
                            "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
                            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                            + ("m.isolate_git_config()\n" if isolate else "")
                            + "sys.exit(subprocess.run(['git', 'config', '--get', 'commit.gpgsign'])"
                            ".returncode)\n")
                    return subprocess.run([sys.executable, "-c", code, str(TOOLS / "git_env.py")],
                                          cwd=repo, env=env, capture_output=True, text=True)

                leaked = gpgsign(isolate=False)
                self.assertEqual(leaked.stdout.strip(), "true",
                                 "precondition: git reads the personal config when not isolated")
                isolated = gpgsign(isolate=True)
                # git config --get exits 1, silently, when the key is set nowhere it reads.
                self.assertEqual((isolated.returncode, isolated.stdout.strip(), isolated.stderr),
                                 (1, "", ""))

    def test_a_test_run_on_its_own_ignores_a_calling_git_c(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_CONFIG_PARAMETERS"] = "'commit.gpgsign'='true' 'gpg.program'='false'"
        done = subprocess.run([sys.executable, str(TOOLS / "test_task_ids.py")], cwd=TOOLS.parent,
                              env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main(verbosity=2)
