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
    GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM (the tests' own isolation); in place of the
    caller's command-line config it gives git one setting, core.fsmonitor empty (below);
  * a real git process given check_env() reads the repository's config, while the same
    git given the unscrubbed environment reads the injected value (so this test can fail);
  * check_env() also drops every variable that points git at a repository or a part of one
    (GIT_DIR, GIT_COMMON_DIR, GIT_CONFIG, GIT_OBJECT_DIRECTORY, ...), which the pre-commit
    hook would otherwise hand the gate from the commit: the list holds every name the Git
    running the test reads (`git rev-parse --local-env-vars`), and a scratch repository's
    `git config`, which wrote the user's config under GIT_COMMON_DIR or GIT_CONFIG, writes its
    own once they are dropped, and holds the identity it set;
  * check_env() and isolate_git_config() drop GIT_ATTR_SOURCE (GPT review of 7133cc0,
    R20-F6): a real git given either reads the working tree's .gitattributes, where the
    unscrubbed environment reads the tree it names (Git 2.41 and later);
  * check_env() sets GIT_NO_REPLACE_OBJECTS=1 whatever the caller had, and so does
    isolate_git_config(): a real git given check_env() reads the blob a commit records, where
    the unscrubbed environment reads its refs/replace replacement, in a checkout and in
    history alike (CI fetches no replacement);
  * check_env() keeps XDG_CONFIG_HOME and GIT_CONFIG_GLOBAL: the gate's checks may read
    personal config (tools/check_credential_hygiene.py), while a test reads none, from
    ~/.gitconfig, ~/.config/git/config or $XDG_CONFIG_HOME/git/config;
  * a file system monitor (core.fsmonitor) from the repository's config, personal config or a
    command line runs for no git given check_env() or after isolate_git_config(), while the
    same git given the caller's environment runs it (break test of 08f6ac5, H5: under the
    pre-commit hook every check and test runs in the hook's worktree of the user's repository);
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
    a carriage return is accepted, linked worktrees of it included; with Git for Windows it is
    read as UTF-8, as git prints it, whatever Python's file system encoding is (GPT review of
    af27f30, R35-F2), and two git directories, or git's top and the named directory, are one
    only where their resolved names are (GPT review of 47e8324, R36-F1; of 57a5f91, R37-F1);
    where git gives no answer, the refusal says so in git's words (break test of a03f4bb, H3);
  * the checks that audit the user's machine through a home directory (credential_hygiene,
    app_db_secrets) run twice with --local-state-root, in place of their plain run, both in the
    gate's checkout with the gate's environment: on the committed tree (--committed-tree, the
    gate's checkout) and on the named checkout (--user-checkout). On POSIX, with the real
    checkers:
    - a legacy custody folder, a .git-credentials line or an app store in the committed tree
      fails the gate though the user's checkout no longer holds it (the stash-based hook's
      HOME held the staged tree), whatever helper the user's config sets;
    - a legacy custody folder or an app store in the user's checkout fails it, which the
      hook's HOME (the gate's worktree) hid;
    - credential_hygiene reads the git config that applies to the user's checkout (an includeIf
      "onbranch:" in global or local config; a relative GIT_CONFIG_GLOBAL or XDG_CONFIG_HOME),
      where from a detached worktree the same checker refused a clean checkout or passed a
      stale credential, and relative data paths in the environment are taken from it;
    - the checks find programs (PATH) and Python modules (PYTHONPATH, the user site directory)
      as every other check does, not from the user's checkout, and nothing in that checkout
      changes (paths, types, modes, contents, link targets);
    - the commit is read as the filesystem would read it in the user's checkout with the commit
      in it (tools/user_checkout.py locate(); GPT review of c96bda5): `link/..` after the commit's
      link, the checkout by any name, its own untracked entries where the commit has none, .git
      never from the commit, a dangling link or a loop told from a missing entry; git config
      includes (relative from the repository's .git/config, absolute, includeIf, through ~/,
      nested, to a file outside the checkout) are followed into the commit's copies, and
      GIT_CONFIG_NOSYSTEM is read as git reads a boolean;
    - (GPT review of 7133cc0, R20-F2) on Windows a path is taken as Windows takes it, `..` by name,
      and what is not modeled there is refused; with nothing committed, a lookup ends where the
      filesystem's own lookup ends, on every platform (Windows in CI).
"""
from __future__ import annotations

import ast
import errno
import hashlib
import codecs
import contextlib
import importlib.util
import io
import itertools
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path, PurePath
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

# The errors with which os.lchown() refuses root a change of owner: EINVAL where the uid is not mapped (seen under
# `unshare -r`), and EPERM, EACCES, EOPNOTSUPP and ENOTSUP (GPT review of 6d82ef5, R50-F2; not seen here).
OWNER_REFUSED = {getattr(errno, name) for name in ("EINVAL", "EPERM", "EACCES", "EOPNOTSUPP", "ENOTSUP")
                 if hasattr(errno, name)}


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
        for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1",
                     "GIT_CONFIG_VALUE_1"):
            self.assertNotIn(name, env)
        # in place of the caller's command-line config, the gate's own (FileSystemMonitor, Maintenance)
        self.assertEqual(env["GIT_CONFIG_PARAMETERS"], _git_env.GATE_CONFIG)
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


class FileSystemMonitor(unittest.TestCase):
    """Break test of 08f6ac5, H5: core.fsmonitor names a program git runs, or (`true`) a daemon git starts, for the
    worktree of each git that reads an index. Under the pre-commit hook every check and test runs in the hook's
    temporary worktree of the user's repository, so the user's setting, in the repository's config, personal config
    or a `git -c`, ran there. check_env() and isolate_git_config() give git core.fsmonitor empty, which turns it
    off, in place of the caller's command-line config."""

    def test_no_git_of_a_check_or_a_test_runs_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            log = tmp / "monitor-log"
            monitor = tmp / "monitor.sh"
            monitor.write_text(f'#!/bin/sh\necho ran >> "{log.as_posix()}"\nexit 1\n', encoding="utf-8",
                               newline="")
            monitor.chmod(0o755)
            empty, personal = tmp / "empty-config", tmp / "personal-config"
            empty.write_text("", encoding="utf-8")
            personal.write_text(f"[core]\n\tfsmonitor = {monitor.as_posix()}\n", encoding="utf-8", newline="")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty))
            repo, plain = tmp / "repo", tmp / "plain"
            for r in (repo, plain):
                r.mkdir()
                subprocess.run(["git", "init", "-q"], cwd=r, env=base, check=True)
                (r / "f.txt").write_text("f\n", encoding="utf-8")
                subprocess.run(["git", "add", "f.txt"], cwd=r, env=base, check=True)
            subprocess.run(["git", "config", "core.fsmonitor", monitor.as_posix()], cwd=repo, env=base, check=True)
            in_a_test = ("import importlib.util, subprocess, sys\n"
                         "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
                         "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                         "m.isolate_git_config()\n"
                         "subprocess.run(['git', 'status', '--porcelain'], check=True, capture_output=True)\n")

            def runs(where: Path, env: dict, test: bool = False) -> int:
                if log.exists():
                    log.unlink()
                if test:
                    subprocess.run([sys.executable, "-c", in_a_test, str(TOOLS / "git_env.py")], cwd=where,
                                   env=env, check=True, capture_output=True)
                else:
                    subprocess.run(["git", "status", "--porcelain"], cwd=where, env=env, check=True,
                                   capture_output=True)
                return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0

            for source, where, env in (
                    ("the repository's config", repo, base),
                    ("personal config", plain, {**base, "GIT_CONFIG_GLOBAL": str(personal)}),
                    ("a command line", plain, {**base, "GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{monitor.as_posix()}'"})):
                with self.subTest(source=source):
                    self.assertGreater(runs(where, env), 0, "precondition: git runs the monitor")
                    self.assertEqual(runs(where, gate.check_env(env)), 0, "a check's git runs it")
                    if source != "personal config":  # a test reads no personal config (GIT_CONFIG_GLOBAL)
                        self.assertEqual(runs(where, env, test=True), 0, "a test's git runs it")


class Maintenance(unittest.TestCase):
    """No git of a check or a test starts automatic maintenance, which newer Git leaves running in the background: its
    lock file came and went in a repository whose files test_check_provenance compares."""

    def test_no_commit_of_a_check_or_a_test_starts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            repo, trace, empty = tmp / "repo", tmp / "trace", tmp / "empty-config"
            empty.write_text("", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty), GIT_TRACE2_EVENT=str(trace))
            subprocess.run(["git", "init", "-q", str(repo)], env=base, check=True)
            with mock.patch.dict(os.environ, base, clear=True):
                _git_env.isolate_git_config()
                a_test = dict(os.environ)

            def starts(env: dict) -> bool:
                trace.unlink(missing_ok=True)
                # in the foreground, where it runs at all: nothing outlives this test
                subprocess.run(["git", "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false",
                                "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
                                "-m", "c"], cwd=repo, env=env, check=True, capture_output=True)
                return '"maintenance","run","--auto"' in trace.read_text(encoding="utf-8")

            self.assertTrue(starts(base), "precondition: git starts it")
            self.assertFalse(starts(gate.check_env(base)), "a check's git starts it")
            self.assertFalse(starts(a_test), "a test's git starts it")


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

    def test_no_check_or_test_reads_attributes_from_a_tree_the_caller_names(self):
        # GPT review of 7133cc0, R20-F6: the pre-commit hook clears GIT_ATTR_SOURCE, but a gate or test
        # started by hand kept it, and its git read .gitattributes from the tree it names. Git reads it from
        # 2.41 (git.c, attr.c; RelNotes 2.41.0); an older one must answer as one that ignores it.
        self.assertNotIn("GIT_ATTR_SOURCE", gate.check_env({"GIT_ATTR_SOURCE": "HEAD", "PATH": "/usr/bin"}))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            empty = tmp / "empty-config"
            empty.write_text("", encoding="utf-8")
            base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            base.update(GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty))
            repo = tmp / "repo"
            repo.mkdir()

            def git(*args, env=base, stdin=""):
                # stdin as bytes: in text mode Python on Windows would write each "\n" as "\r\n"
                return subprocess.run(["git", *args], cwd=repo, env=env, input=stdin.encode("utf-8"),
                                      capture_output=True, check=True).stdout.decode("utf-8")

            git("init", "-q")
            blob = git("hash-object", "-w", "--stdin", stdin="f.txt text eol=crlf\n").strip()
            source = git("mktree", stdin=f"100644 blob {blob}\t.gitattributes\n").strip()
            leaked = {**base, "GIT_ATTR_SOURCE": source}
            ask = ("check-attr", "eol", "--", "f.txt")
            self.assertEqual(git(*ask), "f.txt: eol: unspecified\n", "precondition: the working tree says none")
            version = tuple(int(n) for n in re.match(r"git version (\d+)\.(\d+)", git("version")).groups())
            if version < (2, 41):
                self.assertEqual(git(*ask, env=leaked), "f.txt: eol: unspecified\n", f"git {version} ignores it")
                self.skipTest(f"git {version} reads no GIT_ATTR_SOURCE")
            self.assertEqual(git(*ask, env=leaked), "f.txt: eol: crlf\n",
                             "precondition: the unscrubbed environment reads the named tree")
            self.assertEqual(git(*ask, env=gate.check_env(leaked)), "f.txt: eol: unspecified\n")
            code = ("import importlib.util, subprocess, sys\n"
                    "spec = importlib.util.spec_from_file_location('git_env', sys.argv[1])\n"
                    "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                    "m.isolate_git_config()\n"
                    "sys.stdout.write(subprocess.run(['git', 'check-attr', 'eol', '--', 'f.txt'],"
                    " capture_output=True, text=True, check=True).stdout)\n")
            test = subprocess.run([sys.executable, "-c", code, str(TOOLS / "git_env.py")],
                                  cwd=repo, env=leaked, capture_output=True, text=True, check=True)
            self.assertEqual(test.stdout, "f.txt: eol: unspecified\n")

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


def Ended():
    """A process that passes, in place of a check's: a real one, as the gate ends the group of each check's pid."""
    return subprocess.Popen([sys.executable, "-c", ""], start_new_session=True)


class MainUsesCheckEnv(unittest.TestCase):
    def test_every_check_gets_the_scrubbed_environment(self):
        calls = []

        def start(cmd, **kwargs):
            calls.append(kwargs)
            return Ended()

        checks = [("a", ["true"]), ("b", ["true"])]
        with mock.patch.dict(os.environ, {**INJECTED, "PYTHONUNBUFFERED": "1"}), \
                mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate, "_start", side_effect=start), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main(["--jobs", "1"]), 0)
            self.assertEqual(gate.main(["--jobs", "2"]), 0)
        self.assertEqual(len(calls), 2 * len(checks))
        for kwargs in calls:
            self.assertIn("env", kwargs)
            # the caller's command-line config is gone; in its place, the gate's own
            self.assertEqual(kwargs["env"]["GIT_CONFIG_PARAMETERS"], _git_env.GATE_CONFIG)
            for name in set(INJECTED) - {"GIT_CONFIG_PARAMETERS"}:
                self.assertNotIn(name, kwargs["env"])
            # set in a container, it hides what a buffered stdout does wrong, which CI then shows
            self.assertNotIn("PYTHONUNBUFFERED", kwargs["env"])


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, timeout=60)


# Loads the gate given as argv[1], gives it the checks and settings of argv[2] (JSON), and runs it on the rest.
DRIVE = """import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('rr', sys.argv[1])
rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)
given = json.loads(sys.argv[2])
rr.CHECKS = [(name, [sys.executable, '-c', code]) for name, code in given.pop('CHECKS')]
for name, value in given.items(): setattr(rr, name, value)
sys.exit(rr.main(sys.argv[3:]))
"""


class SeveralAtATime(unittest.TestCase):
    """The gate with several checks at a time says what a serial gate says: every check's output in the list's order,
    the first failure in that order, a nonzero exit for a check that fails, is killed or hangs; and it leaves nothing
    running. The checks are small programs; the gate runs as a process."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "tmp").mkdir()

    def command(self, checks, *args, **settings):
        head = f"import os, pathlib, signal, subprocess, sys, time\nT = pathlib.Path({str(self.tmp)!r})\n"
        wait = ("def wait(name):\n"
                "    end = time.monotonic() + 60\n"
                "    while not (T / name).exists():\n"
                "        if time.monotonic() > end: sys.exit(f'no {name}')\n"
                "        time.sleep(0.01)\n")
        given = {"CHECKS": [(name, head + wait + code) for name, code in checks], **settings}
        return [sys.executable, "-c", DRIVE, str(TOOLS / "run_regression.py"), json.dumps(given), *args]

    def env(self, **more):
        env = {k: v for k, v in os.environ.items() if k != gate.JOBS_VARIABLE}
        return {**env, "TMPDIR": str(self.tmp / "tmp"), **more}

    def run_gate(self, checks, *args, env=None, **settings):
        done = subprocess.run(self.command(checks, *args, **settings), env=env or self.env(), capture_output=True,
                              timeout=120)
        self.assertNotIn(b"Traceback", done.stderr, done.stderr)
        return done.returncode, done.stdout

    def assert_gone(self, name):
        """The process whose pid the file `name` holds has ended (a zombie nobody waits for has too)."""
        pid = int((self.tmp / name).read_text())
        end = time.monotonic() + 20
        while time.monotonic() < end:
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
            if not state.strip() or state.strip().startswith("Z"):
                return
            time.sleep(0.05)
        self.fail(f"process {pid} ({name}) still runs")

    def test_checks_overlap_and_print_whole_in_the_list_s_order(self):
        # `first` ends only once `second` has: serial, it would fail
        checks = [("first", "print('one'); print('err', file=sys.stderr); wait('second')"),
                  ("second", "sys.stdout.buffer.write(b'raw \\xff'); sys.stdout.flush(); (T / 'second').touch()"),
                  ("third", "print('three')")]
        code, out = self.run_gate(checks, "--jobs", "2")
        out = out.replace(b"\r\n", b"\n")
        self.assertEqual(code, 0, out)
        out = re.sub(rb"\d+\.\d s", b"N s", out)
        blocks = out[out.index(b"== first"):]
        self.assertIn(blocks[:blocks.index(b"== second")],     # stdout is buffered: its line can come after stderr's
                      [b"== first ==\n%s   PASS (exit 0, N s)\n" % x for x in (b"one\nerr\n", b"err\none\n")])
        self.assertEqual(blocks[blocks.index(b"== second"):],
                         b"== second ==\nraw \xff\n   PASS (exit 0, N s)\n== third ==\nthree\n   PASS (exit 0, N s)\n"
                         b"\nREGRESSION GATE: all checks PASS\n")

    def test_a_failing_check_fails_the_gate_wherever_it_stands(self):
        for jobs in ("1", "3"):
            for at in range(4):
                with self.subTest(jobs=jobs, at=at):
                    checks = [(f"c{n}", f"print('ran {n}'); sys.exit({5 if n == at else 0})") for n in range(4)]
                    code, out = self.run_gate(checks, "--jobs", jobs)
                    self.assertEqual(code, 1, out)
                    self.assertIn(b"   FAIL (exit 5, ", out)
                    self.assertIn(f"REGRESSION GATE: 1 failure(s): [('c{at}', 5)]".encode(), out)
                    self.assertNotIn(b"all checks PASS", out)
                    self.assertEqual(re.findall(rb"== (\w+) ==", out), [f"c{n}".encode() for n in range(at + 1)])

    def test_the_failure_told_is_the_first_in_order_not_in_time(self):
        checks = [("slow", "wait('failed'); time.sleep(0.5); sys.exit(3)"),
                  ("quick", "(T / 'failed').touch(); sys.exit(4)"),
                  ("later", "(T / 'later').touch()")]
        code, out = self.run_gate(checks, "--jobs", "2")
        self.assertEqual(code, 1, out)
        self.assertIn(b"1 failure(s): [('slow', 3)]", out)
        self.assertNotIn(b"quick", out)
        self.assertFalse((self.tmp / "later").exists(), "nothing starts after a failure before it")

    def test_a_failure_stops_the_checks_after_it(self):
        checks = [("fails", "wait('pid'); sys.exit(2)"),
                  ("endless", "(T / 'part').write_text(str(os.getpid())); (T / 'part').rename(T / 'pid'); time.sleep(600)")]
        began = time.monotonic()
        code, out = self.run_gate(checks, "--jobs", "2")
        self.assertEqual(code, 1, out)
        self.assertIn(b"1 failure(s): [('fails', 2)]", out)
        self.assertLess(time.monotonic() - began, 60)
        if sys.platform != "win32":
            self.assert_gone("pid")

    def test_a_hanging_check_is_killed_with_what_it_started_and_fails_the_gate(self):
        hangs = ("sleeps = [sys.executable, '-c', 'import time; time.sleep(600)']; p = subprocess.Popen(sleeps); "
                 "own = subprocess.Popen(sleeps, start_new_session=True); (T / 'own').write_text(str(own.pid)); "
                 "(T / 'pid').write_text(str(p.pid)); print('so far', flush=True); time.sleep(600)")
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                code, out = self.run_gate([("ok", "pass"), ("hangs", hangs)], "--jobs", jobs, CHECK_TIMEOUT=5)
                self.assertEqual(code, 1, out)
                self.assertIn(b"so far", out)
                self.assertIn(b"still running after 5 s: killed", out)
                self.assertIn(b"1 failure(s): [('hangs', 124)]", out)
                if sys.platform != "win32":
                    self.assert_gone("pid")
                    self.assert_gone("own")     # in a session, so a process group, of its own

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_check_killed_by_a_signal_fails_the_gate(self):
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                code, out = self.run_gate([("killed", "os.kill(os.getpid(), signal.SIGKILL)"), ("ok", "pass")],
                                          "--jobs", jobs)
                self.assertEqual(code, 1, out)
                self.assertIn(b"1 failure(s): [('killed', -9)]", out)

    @unittest.skipIf(sys.platform == "win32", "process groups")
    def test_what_a_check_that_ended_left_running_is_ended_and_told(self):
        # Codex on #352: such a child was in the check's own session, so neither the gate nor a Ctrl-C ended it
        leaves = ("sleeps = [sys.executable, '-c', 'import time; time.sleep(600)']; "
                  "p = subprocess.Popen(sleeps); (T / 'pid').write_text(str(p.pid)); "
                  "q = subprocess.Popen(sleeps, process_group=0) if sys.version_info >= (3, 11) else p; "
                  "(T / 'group').write_text(str(q.pid)); ")
        ends = {"os.kill(os.getpid(), signal.SIGKILL)": -9, "os._exit(3)": 3, "os._exit(0)": 0}
        for jobs in ("1", "2"):
            for end, status in ends.items():
                with self.subTest(jobs=jobs, end=end):
                    code, out = self.run_gate([("leaves", leaves + end), ("after", "pass")], "--jobs", jobs)
                    for name in ("pid", "group"):
                        self.assert_gone(name)
                    self.assertRegex(out, rb"   left running when it ended, now ended: [12] process\(es\) \(")
                    # told, but no failure of its own
                    self.assertEqual(code, 1 if status else 0, out)
                    self.assertIn(f"1 failure(s): [('leaves', {status})]".encode() if status else b"all checks PASS", out)

    @unittest.skipIf(sys.platform == "win32", "sessions")
    def test_without_proc_a_process_is_listed_with_its_session(self):
        # macOS, where the child in a group of its own above ran on, and with --jobs 1 held the gate's stdout (CI, #352)
        sleeps = "import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], " \
                 "preexec_fn=__import__('os').setpgrp, stdout=subprocess.DEVNULL).pid, flush=True); sys.stdin.read()"
        p = subprocess.Popen([sys.executable, "-c", sleeps], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             start_new_session=True)
        try:
            child = int(p.stdout.readline())
            with mock.patch.object(gate.os.path, "isdir", return_value=False):
                rows = {row[0]: row[1:4] for row in gate._processes()}
            self.assertEqual(rows[child], (p.pid, child, p.pid), "parent, group, session")
        finally:
            gate._end(p)
            p.stdin.close()
            p.stdout.close()

    def test_a_check_that_leaves_nothing_is_not_said_to(self):
        code, out = self.run_gate([("a", "subprocess.run([sys.executable, '-c', ''])"), ("b", "pass")], "--jobs", "2")
        self.assertEqual(code, 0, out)
        self.assertNotIn(b"left running", out)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_caller_that_ignores_sigchld_does_not_hide_a_failure(self):
        # the kernel then keeps no status of an ended child, and subprocess takes a status it cannot read for 0
        for jobs in ("1", "2"):
            with self.subTest(jobs=jobs):
                cmd = self.command([("fails", "sys.exit(3)"), ("ok", "pass")], "--jobs", jobs)
                done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=120,
                                      preexec_fn=lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(b"1 failure(s): [('fails', 3)]", done.stdout)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_signal_to_the_gate_ends_it_and_its_checks(self):
        runs = "(T / 'part{0}').write_text(str(os.getpid())); (T / 'part{0}').rename(T / 'pid{0}'); time.sleep(600)"
        for jobs in ("1", "2"):
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
                with self.subTest(jobs=jobs, signal=number):
                    pids = [f"pid{n}" for n in range(int(jobs))]
                    p = subprocess.Popen(self.command([(f"c{n}", runs.format(n)) for n in range(2)], "--jobs", jobs),
                                         env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    end = time.monotonic() + 60
                    while not all((self.tmp / name).exists() for name in pids) and time.monotonic() < end:
                        time.sleep(0.02)
                    p.send_signal(number)
                    out, err = p.communicate(timeout=60)
                    self.assertEqual(p.returncode, 128 + number, out + err)
                    self.assertIn(b"REGRESSION GATE: stopped by " + signal.Signals(number).name.encode() +
                                  b" while running: c0", out)
                    self.assertNotIn(b"PASS", out)
                    for name in pids:
                        self.assert_gone(name)
                        (self.tmp / name).unlink()
                    self.assertEqual(list((self.tmp / "tmp").iterdir()), [], "the gate's scratch directory is removed")

    @unittest.skipIf(sys.platform == "win32", "POSIX signals and terminals")
    def test_a_signal_ends_the_gate_though_nobody_reads_its_output(self):
        # break test of 37c24730, B2: `| less` and a Ctrl-C; the gate went back to its blocked write
        import fcntl
        import pty
        writes = ("(T / 'part').write_text(str(os.getpid())); (T / 'part').rename(T / 'pid'); "
                  "sys.stdout.write('x' * 2_000_000); sys.stdout.flush(); ")
        for jobs, opened, full, after in itertools.product(("1", "2"), (os.pipe, pty.openpty), (False, True),
                                                           ("time.sleep(600)", "pass")):
            if jobs == "1" and after == "pass":
                continue    # the check itself waits for the reader
            number = signal.SIGINT if full else signal.SIGTERM
            with self.subTest(jobs=jobs, to=opened.__name__, full=full, after=after):
                reader, writer = opened()
                try:
                    if full:        # not even the first line can be written
                        flags = fcntl.fcntl(writer, fcntl.F_GETFL)
                        fcntl.fcntl(writer, fcntl.F_SETFL, flags | os.O_NONBLOCK)
                        for size in (512, *[1] * 9):    # a terminal that was full takes some more a moment later
                            with contextlib.suppress(BlockingIOError):
                                while os.write(writer, b"x" * size):
                                    pass
                            time.sleep(0.02)
                        fcntl.fcntl(writer, fcntl.F_SETFL, flags)
                    cmd = self.command([("c", writes + after)], "--jobs", jobs)
                    cmd[2] = cmd[2].replace("sys.exit(", f"line = rr._line\nrr._line = lambda *args: "
                                            f"(open({str(self.tmp / 'says')!r}, 'w').close(), line(*args))\nsys.exit(")
                    p = subprocess.Popen(cmd, env=self.env(), stdout=writer, stderr=subprocess.PIPE)
                    # with --jobs 1 the check's name is written first: where not even that can be, no check starts
                    at = self.tmp / ("says" if jobs == "1" and full else "pid")
                    end = time.monotonic() + 60
                    while not at.exists() and time.monotonic() < end:
                        time.sleep(0.02)
                    time.sleep(0.5)     # into the blocked write
                    self.assertIsNone(p.poll())
                    p.send_signal(number)
                    _, err = p.communicate(timeout=30)
                    self.assertEqual(p.returncode, 128 + number, err)
                    # none of the gate's own; with --jobs 1 the check has the gate's stderr, for its KeyboardInterrupt
                    self.assertNotIn(b"run_regression.py", err)
                    if (self.tmp / "pid").exists():
                        self.assert_gone("pid")
                        (self.tmp / "pid").unlink()
                    (self.tmp / "says").unlink()
                    self.assertEqual(list((self.tmp / "tmp").iterdir()), [])
                finally:
                    os.close(reader)
                    os.close(writer)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_signal_goes_to_the_checks_which_may_clean_up(self):
        cleans = ("import tempfile\nwith tempfile.TemporaryDirectory(dir=T) as d:\n    (T / 'on').touch()\n    "
                  "try: time.sleep(600)\n    except KeyboardInterrupt: time.sleep(0.3)\n")
        ignores = "signal.signal(signal.SIGINT, signal.SIG_IGN); (T / 'on').touch(); time.sleep(600)"
        for jobs in ("1", "2"):
            for code, signals in ((cleans, 1), (ignores, 2)):
                with self.subTest(jobs=jobs, signals=signals):
                    before = set(self.tmp.iterdir())
                    p = subprocess.Popen(self.command([("c", code)], "--jobs", jobs, STOP_GRACE=600), env=self.env(),
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    end = time.monotonic() + 60
                    while not (self.tmp / "on").exists() and time.monotonic() < end:
                        time.sleep(0.02)
                    for _ in range(signals):    # a second one ends the wait for a check that does not end
                        p.send_signal(signal.SIGINT)
                        time.sleep(0.5)
                    out, _ = p.communicate(timeout=60)
                    self.assertEqual(p.returncode, 130, out)
                    (self.tmp / "on").unlink()
                    self.assertEqual(set(self.tmp.iterdir()), before)

    @unittest.skipIf(sys.platform == "win32", "sh")
    def test_a_closed_stdout_changes_no_verdict(self):
        for jobs, (code, status) in itertools.product(("1", "2"), (("(T / 'ran').touch()", 0), ("sys.exit(3)", 1))):
            with self.subTest(jobs=jobs, status=status):
                done = subprocess.run(["sh", "-c", 'exec "$@" >&-', "sh", *self.command([("c", code)], "--jobs", jobs)],
                                      env=self.env(), stderr=subprocess.PIPE, timeout=60)
                self.assertEqual((done.returncode, done.stderr), (status, b""))
                self.assertTrue(status or (self.tmp / "ran").exists())
                (self.tmp / "ran").unlink(missing_ok=True)

    @unittest.skipIf(sys.platform == "win32", "/dev/stdout")
    def test_a_check_that_opens_stdout_again_loses_nothing(self):
        again = "print('one', flush=True); f = open('/dev/stdout', 'w'); print('two', file=f, flush=True); print('three')"
        for jobs in ("1", "2"):
            code, out = self.run_gate([("c", again)], "--jobs", jobs)
            self.assertEqual(code, 0, out)
            self.assertIn(b"== c ==\none\ntwo\nthree\n   PASS", out)

    # What a check wrote is kept in a file; there each write takes this long (Codex on a71eb55a)
    SLOW = ("import builtins, io, time\nreal = builtins.open\nclass Slow(io.FileIO):\n"
            "    def write(self, data): time.sleep({0}); return super().write(data)\n"
            "rr.open = lambda path, mode='r', *a, **k: (Slow(path, mode) if str(path).endswith('.out') and 'w' in mode\n"
            "                                           else real(path, mode, *a, **k))\nsys.exit(")

    @unittest.skipIf(sys.platform == "win32", "resource limits")
    def test_output_that_cannot_be_kept_fails_the_check_by_name(self):
        import resource
        checks = [("big", "sys.stdout.write('x' * 300_000); sys.stdout.flush(); (T / 'whole').touch()"), ("ok", "pass")]
        done = subprocess.run(self.command(checks, "--jobs", "2"), env=self.env(), capture_output=True, timeout=60,
                              preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024)))
        self.assertEqual((done.returncode, done.stderr), (1, b""), done.stdout)
        self.assertIn(b"x" * 1024 + b"\n   the output of big could not be kept: [Errno", done.stdout)
        self.assertIn(b"1 failure(s): [('big', 1)]", done.stdout)
        self.assertTrue((self.tmp / "whole").exists(), "its pipe was read to the end")

    def test_output_that_is_kept_slowly_is_shown_whole(self):
        cmd = self.command([("big", "sys.stdout.write('x' * 5000)"), ("ok", "pass")], "--jobs", "2")
        cmd[2] = cmd[2].replace("sys.exit(", self.SLOW.format(2))
        done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, b""), done.stdout)
        self.assertIn(b"x" * 5000, done.stdout)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_a_signal_ends_the_gate_while_output_is_still_being_kept(self):
        cmd = self.command([("big", "print('x'); sys.stdout.flush(); (T / 'on').touch()")], "--jobs", "2")
        cmd[2] = cmd[2].replace("sys.exit(", self.SLOW.format(600))
        p = subprocess.Popen(cmd, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        end = time.monotonic() + 60
        while not (self.tmp / "on").exists() and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(1.5)
        self.assertIsNone(p.poll(), "it waits for the output")
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=30)
        self.assertEqual((p.returncode, err), (143, b""), out)
        self.assertNotIn(b"PASS", out)
        self.assertEqual(list((self.tmp / "tmp").iterdir()), [])

    @unittest.skipIf(sys.platform == "win32", "sessions")
    def test_a_process_not_found_that_holds_the_output_is_told_and_not_waited_for(self):
        silent, much, bit = ("time.sleep(40)", "[os.write(1, b'y' * 9000) for _ in range(4000) if not time.sleep(0.01)]",
                             "[os.write(1, b'y') for _ in range(200) if not time.sleep(0.2)]")
        # each write of a bit began the wait anew (Codex on cbc9b943); a slow disk leaves the pipe never empty
        for does, disk, other in ((silent, 0, "pass"), (much, 0, "pass"), (bit, 0, "pass"), (bit, 1.5, "pass"),
                                  (much, 1.5, "pass"), (bit, 0, "sys.exit(7)")):
            with self.subTest(does=does, disk=disk, other=other):
                leaves = ("print('one', flush=True)\nif not os.fork():\n    os.setsid()\n    if not os.fork():\n"
                          f"        (T / 'pid').write_text(str(os.getpid()))\n        {does}\n    os._exit(0)\n"
                          "os.wait()\nwait('pid')")
                cmd = self.command([("leaves", leaves), ("other", other)], "--jobs", "2")
                cmd[2] = cmd[2].replace("sys.exit(", self.SLOW.format(disk))
                since = time.monotonic()
                done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=120)
                took, out = time.monotonic() - since, done.stdout
                with contextlib.suppress(OSError):      # one that writes ended with the gate
                    os.kill(int((self.tmp / "pid").read_text()), signal.SIGKILL)
                (self.tmp / "pid").unlink()
                self.assertLess(took, 20)
                self.assertIn(b"one\n", out)
                self.assertIn(b"   its output may be incomplete: a process it left, which was not found", out)
                self.assertEqual((done.returncode, done.stderr), (0 if other == "pass" else 1, b""), out[-300:])
                self.assertTrue(other == "pass" or b"1 failure(s): [('other', 7)]" in out, out[-300:])

    def test_a_windows_console_gets_whole_characters(self):
        # Codex on d30917d5: _WindowsConsoleIO.write() (CPython 3.13) leaves a character that is not all there, takes at
        # most 16383 UTF-16 units, and returns 0 for a part of a character alone: the gate asked again for ever. This
        # stands in for it; no real console has run this.
        import threading

        class Console(io.RawIOBase):
            def __init__(self):
                self.got = bytearray()

            def writable(self):
                return True

            def whole(self, data):      # winconsoleio.c, _find_last_utf8_boundary()
                for back in range(1, min(3, len(data)) + 1):
                    size = next((n for n, lead, mask in ((1, 0, 0x80), (2, 0xC0, 0xE0), (3, 0xE0, 0xF0), (4, 0xF0, 0xF8))
                                 if data[-back] & mask == lead), None)
                    if size:
                        return data[:-back] if back < size else data
                return data

            def write(self, data):
                data = self.whole(bytes(data)[:16383 * 3])
                while len(data.decode("utf-8", "replace").encode("utf-16-le")) > 2 * 16383:
                    data = self.whole(data[:len(data) // 2])
                self.got += data
                return len(data)

        outputs = {"cut at 64 KiB": b"a" * 65535 + "\u00e9\n".encode(), "ends in a part": b"abc\xc3",
                   "long": ("\u00e9\u6f22\U0001f600x" * 30_000).encode(), "bytes that are no text": b"\xff\x00\r\n\xe2\x82" * 20_000}
        for (label, data), buffered in itertools.product(outputs.items(), (True, False)):
            with self.subTest(output=label, buffered=buffered):
                console = Console()
                stdout = io.TextIOWrapper(io.BufferedWriter(console) if buffered else console, encoding="utf-8",
                                          newline="", write_through=not buffered)
                (self.tmp / "out").write_bytes(data)
                code = "sys.stdout.buffer.write((T / 'out').read_bytes())"
                checks = [(n, [sys.executable, "-c", f"import pathlib, sys; T = pathlib.Path({str(self.tmp)!r}); {code}"])
                          for n in ("one", "two")]
                status = []
                with mock.patch.object(gate, "CONSOLE", Console, create=True), mock.patch.object(sys, "stdout", stdout), \
                        mock.patch.object(gate, "CHECKS", checks):
                    gates = threading.Thread(target=lambda: status.append(gate.main(["--jobs", "2"])), daemon=True)
                    gates.start()
                    gates.join(60)
                self.assertEqual(status, [0])
                shown, said = data.decode("utf-8", "replace"), console.got.decode("utf-8").replace("\r\n", "\n")
                shown = (shown + "\n" * (not shown.endswith("\n"))).replace("\r\n", "\n")
                self.assertTrue(f"== one ==\n{shown}   PASS" in said and f"== two ==\n{shown}   PASS" in said)

    def test_a_stream_that_will_not_take_the_rest_is_an_error(self):
        asked = [0] * 50    # then StopIteration, where it asks on and on
        with self.assertRaisesRegex(OSError, "takes no more"):
            gate._Whole(mock.Mock(write=mock.Mock(side_effect=asked))).write(b"x")

    def test_a_byte_order_mark_stands_where_stdout_writes_one(self):
        # Codex on d30917d5: none was written to a file, which could then not be read
        def to(name, cmd):
            path = self.tmp / name
            path.unlink(missing_ok=True)
            env = self.env(PYTHONIOENCODING="utf-16")
            if name == "pipe":
                return subprocess.run(cmd, env=env, capture_output=True, timeout=60).stdout
            with open(path, "ab") as f:
                f.write(b"" if name == "file" else b"ab")
                f.flush()
                subprocess.run(cmd, env=env, stdout=f, timeout=60)
            return path.read_bytes()

        for name in ("pipe", "file", "appended"):
            with self.subTest(to=name):
                line = to(name, [sys.executable, "-c", "print('(2')"])
                out = to(name, self.command([("a", "pass"), ("b", "pass")], "--jobs", "2"))
                self.assertEqual(out[:len(line) - 2 * len(os.linesep)], line[:-2 * len(os.linesep)])
                self.assertEqual(out.count(codecs.BOM_UTF16), line.count(codecs.BOM_UTF16))

    def test_a_serial_run_tells_how_a_check_ended_before_it_names_the_next(self):
        code, out = self.run_gate([(n, f"print({n + n!r})") for n in "abc"], "--jobs", "1")
        self.assertEqual(code, 0, out)
        blocks = "".join(f"== {n} ==\n{n + n}\n   PASS (exit 0, N s)\n" for n in "abc")
        self.assertIn(blocks.encode(), re.sub(rb"\d+\.\d s", b"N s", out.replace(b"\r\n", b"\n")))

    @unittest.skipIf(sys.platform == "win32", "O_NONBLOCK, stopped processes and terminals")
    def test_all_the_gate_writes_arrives_once(self):
        # break test of 2f7753b6: a pipe or terminal that another program made non-blocking, or a gate stopped and
        # continued in a write, took a part, and the gate passed (or, with Python's buffer, died of BlockingIOError)
        import fcntl
        import pty
        import threading
        prints = "for i in range(3000): print(f'line {i:05d} ' + 'x' * 40)"
        sent = b"".join(b"line %05d %s\n" % (n, b"x" * 40) for n in range(3000))

        def told(got):      # the text without what a terminal adds, and how many lines it gave more than one "\r"
            return re.sub(rb"\r+\n", b"\n", got), len(re.findall(rb"\r\r+\n", got))

        def wrong(text):
            there = [int(n) for n in re.findall(rb"line (\d{5}) x{40}\n", text)]
            missing, twice = sorted(set(range(3000)) - set(there)), sorted({n for n in there if there.count(n) > 1})
            return f"missing {missing[:9]}, twice {twice[:9]}, in order {there == sorted(there)}"

        def plainly(opened):        # the same lines in a loop of os.write(), read as slowly
            reader, writer = opened()
            os.set_blocking(writer, False)
            got, ended = bytearray(), threading.Event()

            def read():
                while not got.endswith(b"end"):
                    got.extend(os.read(reader, 4096))
                    time.sleep(0.0005)
                ended.set()

            threading.Thread(target=read, daemon=True).start()
            left = memoryview(sent + b"end")
            while left:
                try:
                    left = left[os.write(writer, left):]
                except BlockingIOError:
                    time.sleep(0.001)
            ended.wait(20)
            if ended.is_set():
                os.close(reader)
                os.close(writer)
            return bytes(got)

        for opened, unbuffered, stops in itertools.product((os.pipe, pty.openpty), ("", "1"), (False, True)):
            with self.subTest(to=opened.__name__, unbuffered=unbuffered, stops=stops):
                reader, writer = opened()
                got, reads, done = bytearray(), threading.Event(), threading.Event()

                def read():
                    reads.wait()
                    while not done.is_set():
                        got.extend(os.read(reader, 4096))
                        time.sleep(0.0005)
                        if b"REGRESSION GATE: " in got[-200:]:
                            done.set()

                threading.Thread(target=read, daemon=True).start()
                if not stops:
                    fcntl.fcntl(writer, fcntl.F_SETFL, fcntl.fcntl(writer, fcntl.F_GETFL) | os.O_NONBLOCK)
                    reads.set()
                p = subprocess.Popen(self.command([("c", prints), ("d", "(T / 'on').touch()")], "--jobs", "2"),
                                     env=self.env(PYTHONUNBUFFERED=unbuffered), stdout=writer, stderr=subprocess.PIPE)
                if stops:
                    end = time.monotonic() + 60
                    while not (self.tmp / "on").exists() and time.monotonic() < end:
                        time.sleep(0.02)
                    time.sleep(1)       # into the blocked write
                    p.send_signal(signal.SIGSTOP)
                    time.sleep(0.3)
                    p.send_signal(signal.SIGCONT)
                    time.sleep(0.3)
                    reads.set()
                _, err = p.communicate(timeout=60)
                self.assertEqual((p.returncode, err), (0, b""))
                self.assertTrue(done.wait(20), got[-300:])
                (self.tmp / "on").unlink()
                text, ends = told(bytes(got))
                at = text.find(b"line 00000")
                whole = text[at:at + len(sent)] == sent and text.count(b"line ") == 3000
                if whole and not ends:
                    os.close(reader)
                    os.close(writer)
                    continue
                # macOS's terminal gave a few of 3000 lines another end (CI run 52102172541): do plain writes, too?
                plain, plain_ends = told(plainly(opened))
                says = (f"the gate's lines: {wrong(text)}, ended by more than one \\r: {ends}; "
                        f"plain writes: {wrong(plain)}, {plain_ends}")
                print(f"\n{opened.__name__}, unbuffered={unbuffered!r}, stops={stops}: {says}", file=sys.stderr)
                near = next((n for n, (a, b) in enumerate(zip(text[at:], sent)) if a != b), 0) + at
                self.assertTrue(whole, f"{says}; at {near}: {text[max(0, near - 80):near + 80]!r}")
                os.close(reader)
                os.close(writer)

    @unittest.skipIf(sys.platform == "win32", "O_NONBLOCK")
    def test_a_signal_or_a_reader_that_is_gone_ends_the_wait_for_a_full_pipe(self):
        import fcntl
        for gone in (False, True):
            with self.subTest(gone=gone):
                reader, writer = os.pipe()
                fcntl.fcntl(writer, fcntl.F_SETFL, fcntl.fcntl(writer, fcntl.F_GETFL) | os.O_NONBLOCK)
                p = subprocess.Popen(self.command([("c", "print('x' * 300_000); sys.stdout.flush(); (T / 'on').touch()")],
                                                  "--jobs", "2"), env=self.env(), stdout=writer, stderr=subprocess.PIPE)
                os.close(writer)
                end = time.monotonic() + 60
                while not (self.tmp / "on").exists() and time.monotonic() < end:
                    time.sleep(0.02)
                time.sleep(1)
                self.assertIsNone(p.poll(), "it waits")
                if gone:
                    os.close(reader)
                else:
                    p.send_signal(signal.SIGTERM)
                _, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 1 if gone else 143, err)
                self.assertEqual(b"BrokenPipeError" in err, gone, err)
                (self.tmp / "on").unlink()
                if not gone:
                    os.close(reader)

    @unittest.skipIf(sys.platform == "win32", "TMPDIR is left as it is, and an open file cannot be removed")
    def test_output_that_is_gone_again_fails_the_check_by_name(self):
        path = "pathlib.Path(os.environ['TMPDIR'] + '.out')"
        for does, why in ((f"{path}.unlink()", b"[Errno 2]"), (f"os.truncate({path}, 1)", b"1 of 4 bytes are left")):
            code = f"print('one', flush=True)\nwhile not ({path}.exists() and {path}.stat().st_size): pass\n{does}"
            status, out = self.run_gate([("removes", code), ("ok", "pass")], "--jobs", "2")
            self.assertEqual(status, 1, out)
            self.assertIn(b"   the output of removes could not be kept: " + why, out)
            self.assertIn(b"1 failure(s): [('removes', 1)]", out)

    @unittest.skipIf(sys.platform == "win32", "TMPDIR")
    def test_output_that_goes_while_it_waits_for_its_turn_fails_the_check_by_name(self):
        """`waits` holds the turn until `takes` has deleted or cut what `loses` wrote, long after that had ended."""
        path = "pathlib.Path(os.environ['TMPDIR']).with_name('1.out')"
        for does, why in ((f"{path}.unlink()", b"[Errno 2]"), (f"os.truncate({path}, 1)", b"1 of 4 bytes are left"),
                          (f"{path}.unlink(); {path}.mkdir()", b"[Errno 21]")):
            with self.subTest(does=does):
                (self.tmp / "taken").unlink(missing_ok=True)
                checks = [("waits", "wait('taken')"), ("loses", "print('one')"),
                          ("takes", f"while not ({path}.exists() and {path}.stat().st_size): time.sleep(0.01)\n"
                                    f"time.sleep(1.5)\n{does}\n(T / 'taken').touch()"), ("last", "pass")]
                status, out = self.run_gate(checks, "--jobs", "3")
                self.assertEqual(status, 1, out)
                self.assertEqual(out.count(b"   the output of loses could not be kept: "), 1, out)
                self.assertIn(b"   the output of loses could not be kept: " + why, out)
                self.assertIn(b"1 failure(s): [('loses', 1)]", out)

    def test_a_green_gate_is_green_under_bb(self):
        """`python -bb` makes an error of comparing bytes with text."""
        for write in ("print('one')", "sys.stdout.write('no end')", "pass"):
            cmd = self.command([("a", write), ("b", "pass")], "--jobs", "2")
            done = subprocess.run([cmd[0], "-bb", *cmd[1:]], env=self.env(), capture_output=True, timeout=60)
            self.assertEqual((done.returncode, done.stderr), (0, b""), done.stdout)

    def test_any_error_of_the_thread_that_keeps_the_output_fails_the_check(self):
        cmd = self.command([("c", "print('one')"), ("ok", "pass")], "--jobs", "2")
        cmd[2] = cmd[2].replace("sys.exit(", "def keep(self): raise MemoryError\nrr._Copy._keep = keep\nsys.exit(")
        done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (1, b""), done.stdout)
        self.assertIn(b"   the output of c could not be kept: MemoryError", done.stdout)

    @unittest.skipIf(sys.platform == "win32", "resource")
    def test_a_great_deal_of_output_is_not_read_into_memory(self):
        cmd = self.command([("c", "for _ in range(200): sys.stdout.write('x' * 1_000_000)"), ("ok", "pass")], "--jobs", "2")
        cmd[2] = cmd[2].replace("sys.exit(rr.main(sys.argv[3:]))", "import resource; status = rr.main(sys.argv[3:])\n"
                                "print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, file=sys.stderr)\nsys.exit(status)")
        done = subprocess.run(cmd, env=self.env(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(int(done.stderr) / (1 << 20 if sys.platform == "darwin" else 1 << 10), 150, "MB")

    @unittest.skipIf(sys.platform == "win32", "descriptor limits")
    def test_a_pipe_select_cannot_ask_about_is_not_waited_for_either(self):
        # Codex on 0a9fb6b9: select() takes no descriptor from 1024 on, and a silent process held the gate for ever
        import fcntl
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < 1200:
            try:
                resource.setrlimit(resource.RLIMIT_NOFILE, (1200, hard))
            except (OSError, ValueError) as e:
                self.skipTest(f"no descriptor above 1024 here: {e}")
            self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        low, writer = os.pipe()
        high = fcntl.fcntl(low, fcntl.F_DUPFD_CLOEXEC, 1100)
        os.close(low)
        copy = gate._Copy(high, self.tmp / "out")       # closes it
        try:
            os.write(writer, b"one")
            end = time.monotonic() + 20
            while not copy.over() and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(copy.held)
        finally:
            os.close(writer)
            copy.join(20)
        self.assertEqual((self.tmp / "out").read_bytes(), b"one")

    def test_a_check_that_cannot_be_started_fails_by_name(self):
        for jobs in ("1", "2"):
            cmd = self.command([("a", "pass"), ("gone", "pass"), ("after", "pass")], "--jobs", jobs)
            cmd[2] = cmd[2].replace("sys.exit(", "rr.CHECKS[1] = ('gone', [sys.argv[1] + '.gone'])\nsys.exit(")
            done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=60)
            self.assertEqual((done.returncode, done.stderr), (1, b""), done.stdout)
            self.assertIn(b"== gone ==", done.stdout)
            self.assertIn(b"   cannot be started: ", done.stdout)
            self.assertIn(b"1 failure(s): [('gone', 127)]", done.stdout)
            self.assertNotIn(b"== after ==", done.stdout)

    def test_a_check_in_alone_runs_with_nothing_beside_it(self):
        code = "t = time.monotonic(); time.sleep(0.3); (T / {0!r}).write_text(f'{{t}} {{time.monotonic()}}')"
        names = ["a", "alone1", "b", "alone2", "c"]
        done, out = self.run_gate([(n, code.format(n)) for n in names], "--jobs", "4", ALONE=["alone1", "alone2"])
        self.assertEqual(done, 0, out)
        spans = {n: tuple(map(float, (self.tmp / n).read_text().split())) for n in names}
        for one in ("alone1", "alone2"):
            for other in set(names) - {one}:
                self.assertTrue(spans[one][1] <= spans[other][0] or spans[other][1] <= spans[one][0], (one, other, spans))
        self.assertEqual(re.findall(rb"== (\w+) ==", out), [n.encode() for n in names])

    def test_the_longest_start_first_but_leave_a_job_to_the_others(self):
        checks = [("cheap", ""), ("other", "(T / 'other').touch()"), ("long1", "wait('other')"), ("long2", "")]
        cmd = self.command([(n, f"{c}\n# {n}") for n, c in checks], "--jobs", "2", LONGEST=["long1", "long2"])
        # told by the gate, in the order it starts them: the four checks wrote to one file, where on Windows one
        # overwrote another's word (CI run 52076574415)
        cmd[2] = cmd[2].replace("sys.exit(", "start = rr._start\nrr._start = lambda cmd, **kw: (print(cmd[-1].split("
                                             "'# ')[-1], file=sys.stderr, flush=True), start(cmd, **kw))[1]\nsys.exit(")
        done = subprocess.run(cmd, env=self.env(), capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(done.stderr.split(), [b"long1", b"cheap", b"other", b"long2"])

    def test_one_job_runs_them_one_by_one_in_the_caller_s_temporary_directory(self):
        code = ("print('tmp', os.environ['TMPDIR']); t = time.monotonic(); time.sleep(0.1); "
                "(T / {0!r}).write_text(f'{{t}} {{time.monotonic()}}')")
        checks = [(n, code.format(n)) for n in ("a", "b", "c")]
        for args, env in ((("--jobs", "1"), self.env()), ((), self.env(**{gate.JOBS_VARIABLE: "1"}))):
            with self.subTest(args=args):
                done, out = self.run_gate(checks, *args, env=env, LONGEST=["c"])
                self.assertEqual(done, 0, out)
                self.assertEqual(out.count(b"tmp " + os.fsencode(self.tmp / "tmp")), 3)
                spans = [tuple(map(float, (self.tmp / n).read_text().split())) for n in "abc"]
                self.assertTrue(spans[0][1] <= spans[1][0] and spans[1][1] <= spans[2][0], spans)

    @unittest.skipIf(sys.platform == "win32", "TMPDIR is left as it is on Windows")
    def test_several_jobs_give_each_check_a_temporary_directory_of_its_own_and_remove_it(self):
        # open to another user as /tmp is: tools/test_grading_sandbox.py makes files there as an ordinary user
        code = ("import tempfile; t = pathlib.Path(tempfile.gettempdir()); tempfile.mkdtemp(); "
                "print('tmp', len(os.listdir(t)), t); print(oct(t.stat().st_mode), oct(t.parent.stat().st_mode))")
        done, out = self.run_gate([(n, code) for n in "abc"], "--jobs", "3")
        self.assertEqual(done, 0, out)
        seen = re.findall(rb"tmp (\d+) (.*)", out)
        self.assertEqual([n for n, _ in seen], [b"1"] * 3)
        self.assertEqual(len({d for _, d in seen}), 3)
        self.assertEqual(out.count(b"0o41777 0o40711"), 3, out)
        self.assertEqual(list((self.tmp / "tmp").iterdir()), [])

    def test_a_number_of_jobs_that_is_none_is_refused_before_any_check(self):
        for args, env in ((("--jobs", "0"), self.env()), (("--jobs", "x"), self.env()),
                          ((), self.env(**{gate.JOBS_VARIABLE: "-2"}))):
            with self.subTest(args=args):
                done, out = self.run_gate([("a", "print('ran')")], *args, env=env)
                self.assertEqual((done, out), (2, b""))


class EveryTestFileRuns(unittest.TestCase):
    """No test file is left out of the gate, or run in it twice, without anyone noticing."""
    # The test files the gate does not run, and why; the workflow runs each.
    NOT_IN_THE_GATE = {"tools/test_package_install.py": "needs pip, setuptools and wheel; the gate's Python has none"}

    def test_every_test_file_is_a_check_once_or_named_here_and_run_by_ci(self):
        run = [arg for _, cmd in gate.CHECKS for arg in cmd if Path(arg).name.startswith("test_")]
        self.assertEqual(sorted(run), sorted(set(run)), "a test file the gate runs twice")
        there = {f"tools/{p.name}" for p in TOOLS.glob("test_*.py")}
        self.assertEqual(there, set(run) | set(self.NOT_IN_THE_GATE))
        self.assertEqual(set(run) & set(self.NOT_IN_THE_GATE), set())
        workflow = (gate.REPO_ROOT / ".github" / "workflows" / "regression-gate.yml").read_text(encoding="utf-8")
        for name in self.NOT_IN_THE_GATE:
            self.assertRegex(workflow, rf"(?m)^ +(- )?run: python {re.escape(name)}$")

    def test_every_check_has_a_name_of_its_own_and_the_schedule_names_checks(self):
        names = [name for name, _ in gate.CHECKS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(gate.ALONE) - set(names), set())
        self.assertEqual(set(gate.LONGEST) - set(names), set())
        # one of its tests (B3) skips while other processes keep starting
        self.assertIn("test_watchdog_crash", gate.ALONE)


class RequiredCheck(unittest.TestCase):
    """The CI job named regression-gate, the one check main requires, is green only when the jobs it needs succeeded."""

    def job(self):
        text = (gate.REPO_ROOT / ".github" / "workflows" / "regression-gate.yml").read_text(encoding="utf-8")
        (job,) = re.findall(r"(?ms)^  gate:\n(.*?)(?=^  [^\s#])", text)
        self.assertEqual(text.count("    name: regression-gate\n"), 1)
        self.assertIn("    name: regression-gate\n", job)
        return text, job

    def conditions(self, job):
        """Every `if:` of the job and of its steps: a step that is skipped leaves its job green. YAML can spell the key in
        many ways, so any line but a plain `key: value` fails. This guards against mistakes, not against someone who
        changes the workflow and this test."""
        found, script = [], None
        for line in job.splitlines():
            if not line.strip(" ") or script is not None and len(line) - len(line.lstrip(" ")) > script:
                continue
            script = None
            if line.lstrip(" ").startswith("#"):
                continue
            key = re.fullmatch(r"( *(?:- +)?)([A-Za-z_][A-Za-z0-9_-]*):(?: +(.*))?", line)
            value = key[3] or "" if key else ""
            if key and key[2] != "if" and value == "|":
                script = len(key[1])
            elif re.fullmatch(r" *- +[\w./-]+", line):       # an item of a plain list
                continue
            elif not key or re.match(r"""[{&*!?|>]|\[(?![\w./"', -]*\]$)""", value):
                self.fail(f"the required check's jobs keep to plain `key: value` lines, which this test can read: {line!r}")
            elif key[2] == "if":
                found.append(value)
        return found

    def test_it_always_runs_and_needs_the_gate_the_proof_and_the_sandbox(self):
        text, job = self.job()
        # skipped, as it would be where a job it needs failed, a required check counts as passed
        self.assertIn("    needs: [gate-checks, onboarding-proof, grader-sandbox]\n    if: always()\n", job)
        for line in ("GATE: ${{ needs.gate-checks.result }}", "PROOF: ${{ needs.onboarding-proof.result }}",
                     "SANDBOX: ${{ needs.grader-sandbox.result }}", "EVENT: ${{ github.event_name }}"):
            self.assertIn(f"          {line}\n", job)
        self.assertNotIn("continue-on-error", job)
        self.assertEqual(self.conditions(job), ["always()"])
        # what may be skipped: the proof on a push; the sandbox's later suites once the run is cancelled, which is red
        for name, runs, conditions in (
                ("gate-checks", "run: python tools/run_regression.py\n", []),
                ("onboarding-proof", "bash tools/setup_machine.sh", ["github.event_name != 'push'"]),
                ("grader-sandbox", "run: python tools/test_grading_sandbox.py\n", ["${{ !cancelled() }}"] * 4)):
            (needed,) = re.findall(rf"(?ms)^  {name}:\n(.*?)(?=^  [^\s#])", text)
            self.assertIn(runs, needed)
            self.assertNotIn("continue-on-error", needed)
            self.assertEqual(self.conditions(needed), conditions, name)

    def test_ordinary_steps_are_read_and_hidden_conditions_are_not_missed(self):
        for ordinary in ("        with:\n          path: |\n            a\n            if: b\n          name: x\n",
                         '        python: ["3.10", "3.14"]\n', "        os:\n          - ubuntu-22.04\n          - macos-15\n"):
            with self.subTest(ordinary):
                self.assertEqual(self.conditions(ordinary), [])
                self.assertEqual(self.conditions(ordinary + "      - if: failure()\n        run: |\n          x\n"), ["failure()"])
        for hidden in ("        if: |\n          false\n", '        "if": false\n', "      - {run: x, if: false}\n",
                       "        ? if\n        : false\n", '        steps: [{"if": "false"}]\n', "        path: >\n          a\n"):
            with self.subTest(hidden), self.assertRaisesRegex(AssertionError, "keep to plain"):
                self.conditions(hidden)

    @unittest.skipIf(sys.platform == "win32", "the job runs on Linux")
    def test_it_is_green_only_when_all_succeeded(self):
        _, job = self.job()
        script = re.sub(r"(?m)^ {10}", "", job[job.index("        run: |\n") + len("        run: |\n"):])
        ends = ("success", "failure", "cancelled", "skipped", "")
        for event in ("pull_request", "push", "schedule", "workflow_dispatch"):
            for checks, proof, sandbox in itertools.product(ends, repeat=3):
                with self.subTest(event=event, checks=checks, proof=proof, sandbox=sandbox):
                    done = subprocess.run(["bash", "-e", "-c", script], capture_output=True,
                                          env={**os.environ, "EVENT": event, "GATE": checks, "PROOF": proof,
                                               "SANDBOX": sandbox})
                    green = (checks == sandbox == "success"
                             and (proof == "success" or (event, proof) == ("push", "skipped")))
                    self.assertEqual(done.returncode == 0, green, done.stdout + done.stderr)


class CaseFolded(type(Path())):
    """This platform's Path, compared as Windows' pathlib compares paths: case folded (str.lower())."""
    def __eq__(self, other):
        return isinstance(other, PurePath) and str(self).lower() == str(other).lower()

    def __hash__(self):
        return hash(str(self).lower())


class Inventory(unittest.TestCase):
    """OUTSIDE_THE_TREE (GPT review of b8a9f7b): every file a check of the gate runs that reads
    the environment, the home directory or the working directory is listed, with what the gate
    does about it, and nothing else is. Files are found from each check's script (test suites
    excepted, also those that check_test_collection.py names: they set up their own environment) through the files of this repository it
    imports or loads by name, transitively."""

    READS = re.compile(r"os\.environ|getenv\(|Path\.home\(|expanduser\(|Path\.cwd\(|getcwd\(")

    @staticmethod
    def loaded(path: Path) -> set[Path]:
        out = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                for base in (path.parent, gate.REPO_ROOT / "tools"):
                    module = base / (name.replace(".", "/") + ".py")
                    if module.is_file():
                        out.add(module.resolve())
                        break
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith(".py"):
                for base in (path.parent, gate.REPO_ROOT / "tools", gate.REPO_ROOT):
                    if (base / node.value).is_file():
                        out.add((base / node.value).resolve())
        return out

    def files_run(self) -> set[Path]:
        todo = []
        for _name, cmd in gate.CHECKS:
            script = next(a for a in cmd if a.endswith(".py"))
            if not Path(script).name.startswith("test_"):
                todo.append((gate.REPO_ROOT / script).resolve())
        seen: set[Path] = set()
        while todo:
            f = todo.pop()
            if f not in seen:
                seen.add(f)
                todo += {g for g in self.loaded(f) if not g.name.startswith("test_")} - seen
        return seen

    def test_every_file_a_check_runs_that_reads_outside_the_tree_is_listed(self):
        run = self.files_run()
        self.assertIn((gate.REPO_ROOT / "tools" / "user_checkout.py").resolve(), run,
                      "precondition: a module loaded by name is followed")
        reading = {f.relative_to(gate.REPO_ROOT).as_posix() for f in run
                   if self.READS.search(f.read_text(encoding="utf-8"))}
        self.assertEqual(set(gate.OUTSIDE_THE_TREE), reading)

    def test_the_checks_the_option_points_at_the_checkout_say_so(self):
        scripts = {name: next(a for a in cmd if a.endswith(".py")) for name, cmd in gate.CHECKS}
        for label, names in (("HOME_CHECKS:", gate.HOME_CHECKS), ("FROM_CHECKOUT:", gate.FROM_CHECKOUT)):
            for name in names:
                self.assertTrue(gate.OUTSIDE_THE_TREE[scripts[name]].startswith(label), name)


class LocalState(unittest.TestCase):
    """The checks that audit untracked local state also run on the checkout the hook names."""

    def test_without_a_checkout_every_check_is_as_it_is(self):
        self.assertEqual(gate.commands(), gate.CHECKS)
        self.assertEqual(gate.commands(None), gate.CHECKS)

    def test_a_checkout_adds_a_copy_of_each_local_state_check_after_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            got = gate.commands(root)
            added = {"live_fill_sheet_integrity": ["--sheet", str(root / "tools" / "live_fill_sheet.json")],
                     "message_schema": ["--store", str(root / ".local" / "messages.db")]}
            expected = []
            for name, cmd in gate.CHECKS:
                if name in gate.HOME_CHECKS:
                    # on the commit, with the user's checkout's locations, and on the user's
                    # checkout, in place of the plain run (HomeChecks below)
                    expected.append((f"{name} (committed tree)",
                                     cmd + ["--user-checkout", str(root),
                                            "--committed-tree", str(gate.REPO_ROOT)]))
                    expected.append((f"{name} (user's checkout {root})",
                                     cmd + ["--user-checkout", str(root)]))
                    continue
                if name in gate.FROM_CHECKOUT:
                    # once, its relative paths from the user's checkout (CalibrationPackRoots)
                    expected.append((f"{name} (paths from {root})", cmd + ["--user-checkout", str(root)]))
                    continue
                # The check itself, unchanged: it audits the gate's own checkout, where a
                # tracked copy of the state is the one being committed.
                expected.append((name, cmd))
                if name in added:
                    expected.append((f"{name} (local state in {root})", cmd + added[name]))
            self.assertEqual(got, expected)
            self.assertEqual(len(got), len(gate.CHECKS) + len(added) + len(gate.HOME_CHECKS))

    def test_every_local_state_check_is_a_gate_check(self):
        # Renaming a check must not silently drop its copy.
        self.assertEqual(set(gate.LOCAL_STATE_ARGS) - {n for n, _ in gate.CHECKS}, set())
        self.assertEqual(set(gate.HOME_CHECKS) - {n for n, _ in gate.CHECKS}, set())
        self.assertEqual(set(gate.FROM_CHECKOUT) - {n for n, _ in gate.CHECKS}, set())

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

    def test_a_refused_checkout_is_told_on_an_ascii_console(self):
        """main's #204: every check prints on an ASCII console (LC_ALL=C with PYTHONUTF8=0 and
        PYTHONCOERCECLOCALE=0). The gate's line refusing a checkout ends in an em dash, which raised
        UnicodeEncodeError out of print() there: the gate still exited 1, but with a traceback in place of
        the reason and git's words. PYTHONIOENCODING=ascii gives the gate that console in any locale; the
        line is written with the dash escaped. The control, a UTF-8 console, prints the dash as it is."""
        with tempfile.TemporaryDirectory() as td:
            unrelated = Path(td).resolve() / "unrelated"
            unrelated.mkdir()
            _git("init", "-q", cwd=unrelated)
            for value, said in ((str(Path(td).resolve() / "missing"), "is not an absolute path to a directory"),
                                (str(unrelated), "is not a checkout of the repository")):
                for encoding, dash in (("ascii", "\\u2014"), ("utf-8", "\u2014")):
                    with self.subTest(value=value, console=encoding):
                        done = subprocess.run([sys.executable, str(TOOLS / "run_regression.py"),
                                               gate.LOCAL_STATE_OPTION, value],
                                              env=dict(os.environ, PYTHONIOENCODING=encoding),
                                              capture_output=True, timeout=120)
                        out, err = (done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
                        self.assertEqual(done.returncode, 1, out + err)
                        self.assertNotIn("Traceback", err)
                        self.assertIn(f"REGRESSION GATE: {gate.LOCAL_STATE_OPTION} ", out)
                        self.assertIn(said, out)
                        self.assertIn(f" {dash} no check run", out)
                        self.assertNotIn("== ", out, "no check may run")

    def test_the_gate_s_lines_naming_a_checkout_print_on_any_console(self):
        """Break test of 05fd206, H1: d50e9d6 wrote the line refusing a checkout through _say(), but the gate's
        other lines still went to print(), and the names of the checks it runs on the checkout given with
        LOCAL_STATE_OPTION hold that checkout's path. Where Python's name for it holds a character stdout cannot
        encode, `== name ==` raised UnicodeEncodeError once every check before it had passed, and the gate exited 1
        with a traceback: on macOS under main's ASCII locale (names decoded as UTF-8, stdout ASCII with
        surrogateescape), and on Windows writing a pipe in its ANSI code page. The gate runs as a process from this
        tree with UTF-8 names (PYTHONUTF8=1) and the console PYTHONIOENCODING sets: ascii, ascii with
        surrogateescape (macOS's), and cp1252 for a name partly outside it. Each check is a trivial command, and the
        checkout is taken as given (local_state_root() is tested above). Every line is written, what the console
        cannot hold escaped, and the gate's result is its checks': 0, and 1 where the checkout's copy of a check
        fails. Control: a UTF-8 console writes the name as it is."""
        drive = ("import importlib.util, sys\n"
                 "from pathlib import Path\n"
                 "spec = importlib.util.spec_from_file_location('rr', sys.argv[1])\n"
                 "rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)\n"
                 "rr.local_state_root = lambda value: Path(value)\n"
                 "fails = \"import sys; sys.exit(3 if '--sheet' in sys.argv and %r == 'fail' else 0)\" % sys.argv[3]\n"
                 "rr.CHECKS = [('live_fill_sheet_integrity', [sys.executable, '-c', fails]),\n"
                 "             ('other', [sys.executable, '-c', 'pass'])]\n"
                 "sys.exit(rr.main([rr.LOCAL_STATE_OPTION, sys.argv[2]]))\n")
        name = "caf\u00e9-\u0142"
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve() / os.fsdecode(name.encode("utf-8"))
            checkout.mkdir()
            shown_as = {"ascii": "caf\\xe9-\\u0142", "ascii:surrogateescape": "caf\\xe9-\\u0142",
                        "cp1252": "caf\u00e9-\\u0142", "utf-8": name}
            for console, shown in shown_as.items():
                for mode, code in (("pass", 0), ("fail", 1)):
                    with self.subTest(console=console, checks=mode):
                        done = subprocess.run([sys.executable, "-c", drive, str(TOOLS / "run_regression.py"),
                                               str(checkout), mode],
                                              env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING=console),
                                              capture_output=True, timeout=120)
                        out = done.stdout.decode(console.split(":")[0], "replace")
                        err = done.stderr.decode("utf-8", "replace")
                        self.assertNotIn("Traceback", err)
                        self.assertEqual(done.returncode, code, out + err)
                        self.assertIn(f"== live_fill_sheet_integrity (local state in {Path(td).resolve()}", out)
                        self.assertIn(f"{shown}) ==", out)
                        self.assertIn("REGRESSION GATE: all checks PASS" if mode == "pass" else
                                      "REGRESSION GATE: 1 failure(s)", out)

    def test_say_escapes_only_what_the_stream_cannot_write_as_itself(self):
        """Break test of 05fd206, H4, and GPT review of 05fd206, F1: _say() escaped the whole line where any of it
        failed the stream's own errors, and nothing where those errors replace. Under the ASCII locale a path's bytes
        are surrogates that the stream's surrogateescape writes back, yet the em dash of a refusal had the
        checkout's name shown as `caf\\udcc3\\udca9`; and a stream that replaces (`ascii:replace`) wrote the em
        dash as `?`. Each character is now written as itself where the stream writes it as itself, and escaped
        otherwise. Break test of 4171b61, H5: a stream whose errors are surrogatepass was taken as writing a
        surrogate back, and wrote the surrogate's own code (UTF-8's ED B3 83 for U+DCC3); it is now escaped there. GPT
        review of 4171b61, R48-F1 (break test of 4171b61, H7): each character was tried alone, so where another
        character of the line failed, the mark of \u304b\u309a (one code in euc_jis_2004 and iso2022_jp_3) was
        escaped; each is now tried where it stands in the line, and a mark after an escape is escaped. A stream of
        each kind receives the line. Controls: a line the stream holds whole is written unchanged, and a
        surrogate surrogateescape cannot write back (below U+DC80) is escaped. iso2022_jp_3's codec is the oracle
        for its case: Python 3.10.12's (Ubuntu 22.04, CI's Git 2.34 job) cannot encode the pair, and fails at the
        mark, so the stream cannot write it and it is escaped there; its euc_jis_2004 encodes the pair."""
        line = "(caf\udcc3\udca9-\u0142) \u2014 no check run"
        try:
            jp3 = "\u304b\u309a \\u2014 x\n".encode("iso2022_jp_3")
        except UnicodeEncodeError:
            jp3 = "\u304b\\u309a \\u2014 x\n".encode("iso2022_jp_3")
        for encoding, errors, said, written in (
                ("ascii", "surrogateescape", line, b"(caf\xc3\xa9-\\u0142) \\u2014 no check run\n"),
                ("ascii", "replace", line, b"(caf\\udcc3\\udca9-\\u0142) \\u2014 no check run\n"),
                ("ascii", "strict", line, b"(caf\\udcc3\\udca9-\\u0142) \\u2014 no check run\n"),
                ("cp1252", "strict", line, b"(caf\\udcc3\\udca9-\\u0142) \x97 no check run\n"),
                ("utf-8", "surrogateescape", line, "(caf\u00e9-\u0142) \u2014 no check run\n".encode("utf-8")),
                ("utf-8", "strict", line, b"(caf\\udcc3\\udca9-" + "\u0142) \u2014 no check run\n".encode("utf-8")),
                ("utf-8", "surrogatepass", line,
                 b"(caf\\udcc3\\udca9-" + "\u0142) \u2014 no check run\n".encode("utf-8")),
                ("utf-8", "surrogatepass", "below: \udc41", b"below: \\udc41\n"),
                ("euc_jis_2004", "strict", "\u304b\u309a \u2014 x", b"\xa4\xf7 \\u2014 x\n"),
                ("iso2022_jp_3", "strict", "\u304b\u309a \u2014 x", jp3),
                ("euc_jis_2004", "strict", "\u2014\u309a", b"\\u2014\\u309a\n"),
                ("ascii", "surrogateescape", "control: \udc41 \udcc3", b"control: \\udc41 \xc3\n"),
                ("ascii", "replace", "control: a line it holds", b"control: a line it holds\n"),
                ("utf-8", "strict", "control: \u2014", "control: \u2014\n".encode("utf-8"))):
            with self.subTest(stream=f"{encoding}:{errors}", said=said):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, errors=errors, newline="\n")
                # names decoded as on POSIX, where a surrogate is a byte Python decoded (Windows: see the next test)
                with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
                    gate._say(said, file=stream)
                stream.flush()
                self.assertEqual(raw.getvalue(), written)

    def test_say_writes_a_surrogate_back_only_where_it_is_a_byte_python_decoded(self):
        """Break test of 4171b61, H6: _say() wrote a surrogate back through a stream whose errors are surrogateescape
        wherever it ran. A surrogate is a byte Python decoded only where the file system's names are decoded with
        surrogateescape (POSIX); where they are decoded otherwise (Windows: surrogatepass) it is one the name holds,
        and it was written as the byte it encodes: U+DCC3 as C3 under cp1252, bytes that are not UTF-8 under UTF-8.
        It is now escaped there, as _named() leaves repr() there. Controls: the same lines and streams where names
        are decoded with surrogateescape write the bytes back."""
        for encoding, said, own, byte in (
                ("cp1252", "x\udcc3y \u0142", b"x\\udcc3y \\u0142\n", b"x\xc3y \\u0142\n"),
                ("utf-8", "caf\udcc3\udca9 \u2014", b"caf\\udcc3\\udca9 \xe2\x80\x94\n", b"caf\xc3\xa9 \xe2\x80\x94\n"),
                ("ascii", "caf\udcc3\udca9 \u2014", b"caf\\udcc3\\udca9 \\u2014\n", b"caf\xc3\xa9 \\u2014\n")):
            for names, written in (("surrogatepass", own), ("surrogateescape", byte)):
                with self.subTest(stream=f"{encoding}:surrogateescape", names=names):
                    raw = io.BytesIO()
                    stream = io.TextIOWrapper(raw, encoding=encoding, errors="surrogateescape", newline="\n")
                    with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value=names):
                        gate._say(said, file=stream)
                    stream.flush()
                    self.assertEqual(raw.getvalue(), written)

    def test_say_s_guarantee_holds_for_the_codecs_a_console_takes(self):
        """Break test of 0e2efff, H4: _say() writes a surrogate back as its byte or escapes it only where the stream's
        codec refuses a surrogate itself, as the codecs a console takes do. utf-7 encodes one as its own code, so a
        line holding one is one the stream can hold, and prints unchanged, as print() writes it: the docstring and the
        CHANGELOG say so. The console codecs refuse it; utf-7 writes `caf+3MPcqQ-`, print()'s bytes."""
        for codec in ("ascii", "utf-8", "latin-1", "cp1252", "cp1251", "cp437", "cp850", "cp932", "cp936", "cp949",
                      "cp950", "gb18030", "big5", "shift_jis", "euc_jp", "euc_kr"):
            with self.subTest(codec=codec):
                self.assertRaises(UnicodeEncodeError, "\udcc3".encode, codec)
        for errors in ("strict", "surrogateescape"):
            with self.subTest(stream=f"utf-7:{errors}"):
                written = []
                for say in (gate._say, print):
                    raw = io.BytesIO()
                    stream = io.TextIOWrapper(raw, encoding="utf-7", errors=errors, newline="\n")
                    with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
                        say("caf\udcc3\udca9", file=stream)
                    stream.flush()
                    written.append(raw.getvalue())
                self.assertEqual(written[0], b"caf+3MPcqQ-\n")
                self.assertEqual(written[0], written[1])

    def test_say_writes_a_byte_back_only_where_it_is_read_apart_from_what_follows(self):
        """Break test of 0e2efff, H4: in a codec whose lead byte takes the byte after it as a pair (gb18030, big5),
        a byte _say() wrote back before a backslash escape was read as one character with the backslash: _named()
        of `x\\udcc3` and a newline wrote `'x`, C3, `\\n'`, which gb18030 reads as `'x\\u80bbn'`, the escape lost. Such a
        byte is escaped now. Controls: the same byte before a space; shift_jis, which reads C3 alone, and euc_jp,
        which takes no backslash after it, keep the byte before the escape; and UTF-8 and ASCII keep a name's two
        bytes together, before an escape too. The names are quoted under the same POSIX file system as _say() writes
        them under: on Windows, whose names are decoded with surrogatepass, _named() leaves repr() (CI on c7ff324)."""
        with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
            cases = (("gb18030", gate._named("x\udcc3\n"), b"'x\\udcc3\\n'\n"),
                     ("big5", gate._named("x\udcc3\n"), b"'x\\udcc3\\n'\n"),
                     ("gb18030", "x\udcc3\\n", b"x\\udcc3\\n\n"),
                     ("gb18030", gate._named("x\udcc3 y"), b"'x\xc3 y'\n"),
                     ("shift_jis", gate._named("x\udcc3\n"), b"'x\xc3\\n'\n"),
                     ("euc_jp", gate._named("x\udcc3\n"), b"'x\xc3\\n'\n"),
                     ("utf-8", gate._named("caf\udcc3\udca9\n"), b"'caf\xc3\xa9\\n'\n"),
                     ("ascii", gate._named("caf\udcc3\udca9 \u2014\n"), b"'caf\xc3\xa9 \\u2014\\n'\n"))
        for encoding, said, written in cases:
            with self.subTest(stream=f"{encoding}:surrogateescape", said=said):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, errors="surrogateescape", newline="\n")
                with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
                    gate._say(said, file=stream)
                stream.flush()
                self.assertEqual(raw.getvalue(), written)

    def test_say_escapes_a_byte_before_what_its_codec_cannot_read(self):
        """GPT review of 6d82ef5, R50-F1: to see whether the codec reads a byte apart from what follows it, _say()
        decoded the bytes after it, and an iso2022 codec reads no ESC `$` X, under surrogateescape too: for
        `x\\udcc3` and ESC `$` X, as a checkout's name was in main's `== name ==` line, raw, _say() raised
        UnicodeDecodeError and the line was never written. Such a byte is escaped now and the line completed, in each
        iso2022 codec. Controls: a byte between two Japanese characters, or before a space, which the codec reads
        apart, is written back as before and reads as the line."""
        cases = [(encoding, "x\udcc3\x1b$X", b"x\\udcc3\x1b$X\n", None)
                 for encoding in ("iso2022_jp", "iso2022_jp_1", "iso2022_jp_2", "iso2022_jp_2004", "iso2022_jp_3",
                                  "iso2022_jp_ext", "iso2022_kr")]
        cases += [("iso2022_jp", "\u3042\udcc3\u3044", b'\x1b$B$"\xc3$$\x1b(B\n', "\u3042\udcc3\u3044\n"),
                  ("iso2022_kr", "\u3042\udcc3\u3044", b'\x1b$)C\x0e*"\xc3*$\x0f\n', "\u3042\udcc3\u3044\n"),
                  ("iso2022_jp", "x\udcc3 y", b"x\xc3 y\n", "x\udcc3 y\n")]
        for encoding, said, written, read in cases:
            with self.subTest(stream=f"{encoding}:surrogateescape", said=said):
                raw = io.BytesIO()
                stream = io.TextIOWrapper(raw, encoding=encoding, errors="surrogateescape", newline="\n")
                with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
                    gate._say(said, file=stream)
                stream.flush()
                self.assertEqual(raw.getvalue(), written)
                if read is not None:
                    self.assertEqual(raw.getvalue().decode(encoding, "surrogateescape"), read)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "the C locale has Python decode a name's bytes as surrogates on Linux (macOS: UTF-8)")
    def test_a_refusal_names_the_gate_s_checkout_by_its_bytes_under_the_ascii_locale(self):
        """Break test of 05fd206, H4: under main's ASCII locale (LC_ALL=C, PYTHONUTF8=0, PYTHONCOERCECLOCALE=0)
        the name of the gate's checkout decodes as surrogates, which the stream writes back as the name's bytes,
        but the em dash of the refusal had the whole line escaped, and the checkout shown as
        `caf\\udcc3\\udca9`. The gate runs from a checkout at such a name and refuses an unrelated one: the name
        is now written as its bytes and the dash escaped."""
        name = os.fsdecode("caf\u00e9".encode("utf-8"))
        with tempfile.TemporaryDirectory() as td:
            own, unrelated = Path(td).resolve() / name / "checkout", Path(td).resolve() / "unrelated"
            (own / "tools").mkdir(parents=True)
            unrelated.mkdir()
            for file in ("run_regression.py", "git_env.py"):
                shutil.copy2(TOOLS / file, own / "tools" / file)
            _git("init", "-q", cwd=own)
            _git("init", "-q", cwd=unrelated)
            env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
            env.update(LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
            done = subprocess.run([sys.executable, str(own / "tools" / "run_regression.py"),
                                   gate.LOCAL_STATE_OPTION, str(unrelated)], env=env, capture_output=True, timeout=120)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertNotIn(b"Traceback", done.stderr)
            self.assertIn(b"is not a checkout of the repository the gate runs in (", done.stdout)
            self.assertIn(b"/caf\xc3\xa9/checkout) \\u2014 no check run", done.stdout)
            self.assertNotIn(b"\\udc", done.stdout)

    def test_named_quotes_a_name_as_repr_and_leaves_its_bytes(self):
        """Break test of 4171b61, H2: _named() is repr() with each byte Python decoded as a surrogate left as it is,
        where the file system's names are decoded with surrogateescape, for _say() to write back. Controls: a backslash
        of the name followed by `udcc3` stays doubled, a surrogate below U+DC80 (no byte) stays escaped, and where the
        file system's names are decoded otherwise (Windows: surrogatepass) repr() stands. Break test of 0e2efff, H2: a
        character the locale decoded stays as repr() shows it, a no-break space and a bidi mark escaped, as the
        docstring and the CHANGELOG now say. Owner's decision on known limit 2, "Escape them": the bytes of a character
        a terminal would not show as text are escaped too, U+202E (E2 80 AE) and CSI (C2 9B, or a lone 9B), where those
        of a printable one (C3 A9, a lone E9, E2 82 AC) are left as they are, U+015B's (C5 9B) too, whose 9B a console
        reading 8-bit C1 controls takes for CSI (break test of a324284, H2: a known limit)."""
        for value, named in (("plain 'quote'", "\"plain 'quote'\""),
                             ("caf\udcc3\udca9", "'caf\udcc3\udca9'"),
                             ("a\\udcc3 \udcc3", "'a\\\\udcc3 \udcc3'"),
                             ("a\\\udcc3", "'a\\\\\udcc3'"),
                             ("below \udc41", "'below \\udc41'"),
                             ("line\nend\udcff", "'line\\nend\udcff'"),
                             ("a\u00a0b \u202ec\udcc3", "'a\\xa0b \\u202ec\udcc3'"),
                             ("bidi \udce2\udc80\udcae csi \udcc2\udc9b \udc9b",
                              "'bidi \\udce2\\udc80\\udcae csi \\udcc2\\udc9b \\udc9b'"),
                             ("text \udcc3\udca9\udce9\udce2\udc82\udcac",
                              "'text \udcc3\udca9\udce9\udce2\udc82\udcac'"),
                             ("limit \udcc5\udc9b", "'limit \udcc5\udc9b'")):
            with self.subTest(value=value):
                with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogateescape"):
                    self.assertEqual(gate._named(value), named)
                with mock.patch.object(gate.sys, "getfilesystemencodeerrors", return_value="surrogatepass"):
                    self.assertEqual(gate._named(value), repr(value))

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "the C locale has Python decode a name's bytes as surrogates on Linux (macOS: UTF-8)")
    def test_the_user_s_checkout_is_named_by_its_bytes_under_the_ascii_locale(self):
        """Break test of 4171b61, H2: the hook names the user's checkout with LOCAL_STATE_OPTION, and the refusals of
        local_state_root() and the failure summary quoted it with repr(), which escapes the surrogates Python holds
        its bytes as under main's ASCII locale: those lines showed `caf\\udcc3\\udca9` where the `== name ==`
        lines wrote its bytes (05fd206's H4 test covers the gate's own checkout). The gate runs from an ASCII-named
        copy and refuses an unrelated checkout at such a name; then a driver runs it on a checkout at such a name,
        with a check that fails there. The name is written as its bytes, and nothing as `\\udc`."""
        name = os.fsdecode("caf\u00e9".encode("utf-8"))
        drive = ("import importlib.util, sys\n"
                 "from pathlib import Path\n"
                 "spec = importlib.util.spec_from_file_location('rr', sys.argv[1])\n"
                 "rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)\n"
                 "rr.local_state_root = lambda value: Path(value)\n"
                 "fails = \"import sys; sys.exit(3 if '--sheet' in sys.argv else 0)\"\n"
                 "rr.CHECKS = [('live_fill_sheet_integrity', [sys.executable, '-c', fails])]\n"
                 "sys.exit(rr.main([rr.LOCAL_STATE_OPTION, sys.argv[2]]))\n")
        with tempfile.TemporaryDirectory() as td:
            own, theirs = Path(td).resolve() / "own", Path(td).resolve() / name / "checkout"
            (own / "tools").mkdir(parents=True)
            theirs.mkdir(parents=True)
            for file in ("run_regression.py", "git_env.py"):
                shutil.copy2(TOOLS / file, own / "tools" / file)
            _git("init", "-q", cwd=own)
            _git("init", "-q", cwd=theirs)
            env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
            env.update(LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
            shown = os.fsencode(str(theirs))
            self.assertIn(b"/caf\xc3\xa9/checkout", shown)
            for case, cmd, said in (
                    ("a refusal", [str(own / "tools" / "run_regression.py"), gate.LOCAL_STATE_OPTION, str(theirs)],
                     b"REGRESSION GATE: " + gate.LOCAL_STATE_OPTION.encode() + b" '" + shown +
                     b"' is not a checkout of the repository the gate runs in ("),
                    ("the failure summary", ["-c", drive, str(own / "tools" / "run_regression.py"), str(theirs)],
                     b"REGRESSION GATE: 1 failure(s): [('live_fill_sheet_integrity (local state in " + shown +
                     b")', 3)]")):
                with self.subTest(case=case):
                    done = subprocess.run([sys.executable, *cmd], env=env, capture_output=True, timeout=120)
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertNotIn(b"Traceback", done.stderr)
                    self.assertIn(said, done.stdout)
                    self.assertNotIn(b"\\udc", done.stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "the C locale has Python decode a name's bytes as surrogates on Linux (macOS: UTF-8)")
    def test_a_checkout_s_controls_are_escaped_in_every_line_the_gate_writes_naming_it(self):
        """Owner's decision on known limit 2, "Escape them": under the ASCII locale the refusals and the failure summary
        wrote the bytes of the checkout's name raw (since 4171b61's H2), and the `== name ==` lines and the line naming
        the checkout audited wrote it raw under any locale, so a name holding E2 80 AE (U+202E, a bidi override) or C2
        9B (CSI) reached the terminal as those bytes, or as those characters. Each line the gate itself writes that
        names the checkout now escapes them, as repr() escapes them: `\\udce2\\udc80\\udcae` and `\\udcc2\\udc9b` under
        the ASCII locale on Linux, `\\u202e` and `\\x9b` under a UTF-8 one (C.UTF-8) and where Python decodes names as
        UTF-8 under the ASCII locale, as on macOS: a stand-in here, UTF-8 mode with an ASCII stdout (break test of
        a324284, H5). ESC is escaped too, under an iso2022_jp console, beside a byte apart() writes back (GPT review of
        6d82ef5, R50-F1). A lone 9B after the bytes of a printable character is escaped and they are written back, under
        either locale (GPT review of a324284). U+015B (C5 9B), a printable character whose 9B a console reading 8-bit C1
        controls takes for CSI, is written as its bytes under either locale (break test of a324284, H2: a known limit).
        The gate refuses a checkout at each name; then a driver runs it on one, with a home check that fails there and
        prints nothing: the checks' own lines are not covered (break test of a324284, H1: a known limit). Controls:
        `caf\\xc3\\xa9` and `lat\\xe9`, whose bytes read as printable characters, are written as their bytes, as before."""
        drive = ("import importlib.util, sys\n"
                 "from pathlib import Path\n"
                 "spec = importlib.util.spec_from_file_location('rr', sys.argv[1])\n"
                 "rr = importlib.util.module_from_spec(spec); spec.loader.exec_module(rr)\n"
                 "rr.local_state_root = lambda value: Path(value)\n"
                 "fails = \"import sys; sys.exit(0 if '--committed-tree' in sys.argv else 3)\"\n"
                 "rr.CHECKS = [('credential_hygiene', [sys.executable, '-c', fails])]\n"
                 "sys.exit(rr.main([rr.LOCAL_STATE_OPTION, sys.argv[2]]))\n")
        ascii_locale = dict(LC_ALL="C", LANG="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        utf8_locale = dict(LC_ALL="C.UTF-8", LANG="C.UTF-8", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        iso2022 = dict(ascii_locale, PYTHONIOENCODING="iso2022_jp:surrogateescape")
        names_utf8 = dict(ascii_locale, PYTHONUTF8="1", PYTHONIOENCODING="ascii:surrogateescape")
        risky = b"a\xe2\x80\xaeb\xc2\x9bc"
        cases = (("ASCII", ascii_locale, risky, b"a\\udce2\\udc80\\udcaeb\\udcc2\\udc9bc"),
                 ("UTF-8", utf8_locale, risky, b"a\\u202eb\\x9bc"),
                 ("ASCII, iso2022_jp", iso2022, risky, b"a\\udce2\\udc80\\udcaeb\\udcc2\\udc9bc"),
                 ("ASCII, names as UTF-8", names_utf8, risky, b"a\\u202eb\\x9bc"),
                 ("ASCII, iso2022_jp", iso2022, b"x\xc3\x1b$X", b"x\xc3\\x1b$X"),
                 ("ASCII, mixed", ascii_locale, b"\xc3\xa9\x9b", b"\xc3\xa9\\udc9b"),
                 ("UTF-8, mixed", utf8_locale, b"\xc3\xa9\x9b", b"\xc3\xa9\\udc9b"),
                 ("ASCII, limit", ascii_locale, b"\xc5\x9b", b"\xc5\x9b"),
                 ("UTF-8, limit", utf8_locale, b"\xc5\x9b", b"\xc5\x9b"),
                 ("ASCII, control", ascii_locale, b"caf\xc3\xa9", b"caf\xc3\xa9"),
                 ("UTF-8, control", utf8_locale, b"caf\xc3\xa9", b"caf\xc3\xa9"),
                 ("ASCII, control", ascii_locale, b"lat\xe9", b"lat\xe9"),
                 ("UTF-8, control", utf8_locale, b"lat\xe9", b"lat\xe9"))
        with tempfile.TemporaryDirectory() as td:
            top = os.fsencode(str(Path(td).resolve()))
            for case, locale, name, shown in cases:
                env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
                env.update(locale)
                with self.subTest(case=case, name=name):
                    if locale is utf8_locale:
                        codecs = subprocess.run([sys.executable, "-c", "import sys; print(sys.getfilesystemencoding(), "
                                                 "sys.stdout.errors)"], env=env, capture_output=True, text=True)
                        if codecs.stdout.split() != ["utf-8", "surrogateescape"]:
                            self.skipTest(f"C.UTF-8 here gives Python {codecs.stdout.strip()!r}")
                    if locale is names_utf8:
                        codecs = subprocess.run([sys.executable, "-c", "import sys; print(sys.getfilesystemencoding(), "
                                                 "sys.getfilesystemencodeerrors(), sys.stdout.encoding, "
                                                 "sys.stdout.errors)"], env=env, capture_output=True, text=True)
                        self.assertEqual(codecs.stdout.split(),
                                         ["utf-8", "surrogateescape", "ascii", "surrogateescape"],
                                         "precondition: names decoded as UTF-8, an ASCII stdout")
                    path = top + b"/" + name
                    said = {"a refusal": [b"REGRESSION GATE: " + gate.LOCAL_STATE_OPTION.encode() + b" '" + top +
                                          b"/" + shown + b"' is not an absolute path to a directory"],
                            "the driver": [b"(local state also audited in " + top + b"/" + shown + b")",
                                           b"== credential_hygiene (user's checkout " + top + b"/" + shown + b") ==",
                                           b"REGRESSION GATE: 1 failure(s): [(\"credential_hygiene (user's checkout "
                                           + top + b"/" + shown + b")\", 3)]"]}
                    for run, cmd in (("a refusal", [str(TOOLS / "run_regression.py"), gate.LOCAL_STATE_OPTION, path]),
                                     ("the driver", ["-c", drive, str(TOOLS / "run_regression.py"), path])):
                        done = subprocess.run([sys.executable, *cmd], env=env, capture_output=True, timeout=120)
                        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                        self.assertNotIn(b"Traceback", done.stderr)
                        for line in said[run]:
                            self.assertIn(line, done.stdout, (run, done.stdout))
                        for raw in (b"\xe2\x80\xae", b"\xc2\x9b", b"\x1b"):
                            self.assertNotIn(raw, done.stdout, run)

    def test_git_s_paths_are_read_as_git_for_windows_prints_them_whatever_python_s_encoding(self):
        """GPT review of af27f30, R35-F2: with Git for Windows the gate read the paths git prints with
        os.fsdecode(), which follows Python's file system encoding: PYTHONLEGACYWINDOWSFSENCODING makes
        it the ANSI code page's, with `replace`. Read so, the git directories `<x>/\u00ca/repo.git` and
        `<x>/\u00da/repo.git` of two unrelated repositories are `<x>/\u00c3\u0160/repo.git` and
        `<x>/\u00c3\u0161/repo.git`, one path to Windows' pathlib, which compares paths case folded, so
        the gate took the other repository's checkout for one of its own; and a checkout of its own
        whose path is not ASCII (`caf\u00e9`) was refused, its top read as `caf\u00c3\u00a9`. Python's
        encoding is put in at the gate's `os` (fsdecode() code page 1252's, with `replace`), Windows'
        comparison, off Windows, at its Path (case folded as PureWindowsPath folds it), and the gate is
        told git's paths are Git for Windows' (GIT_NAMES_ARE_UTF8); the same calls with Python's own
        decoding refuse the other checkout and accept the own one, so the decoding is what decides. Off
        Windows, where a name may be no UTF-8, such a path is None with the flag and read without it. Under
        the ASCII locale main's #204 runs every check in (LC_ALL=C, PYTHONUTF8=0) the file system encoding is
        ASCII and Python cannot name \u00ca, \u00da or \u00e9, which Python on Windows always can: that half
        is a subtest skipped there, and the half with a name that is no UTF-8 runs in any locale."""
        real_os = gate.os

        class Legacy:
            """os, with fsdecode() code page 1252's with `replace` for bytes, as PYTHONLEGACYWINDOWSFSENCODING
            makes it on a Western European Windows; everything else the real one."""
            def __getattr__(self, name):
                return getattr(real_os, name)

            @staticmethod
            def fsdecode(value):
                return value.decode("cp1252", "replace") if isinstance(value, bytes) else real_os.fspath(value)

        legacy, windows_path = Legacy(), Path if sys.platform == "win32" else CaseFolded
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            with self.subTest("Git for Windows' names, as Python on Windows names them"):
                try:
                    os.fsencode("\u00ca\u00da\u00e9")
                except UnicodeEncodeError:
                    # main's #204: an ASCII locale (LC_ALL=C, PYTHONUTF8=0) gives an ASCII file system encoding,
                    # in which Python cannot name these characters; Python on Windows always can (its file
                    # system encoding is UTF-8), and the case is the names Windows gives.
                    self.skipTest("this Python's file system encoding cannot name \u00ca, \u00da or \u00e9")
                mine, theirs = tmp / "mine", tmp / "theirs"
                for checkout, held in ((mine, "\u00ca"), (theirs, "\u00da")):
                    (tmp / held).mkdir()
                    _git("init", "-q", f"--separate-git-dir={tmp / held / 'repo.git'}", str(checkout), cwd=tmp)
                    _git(*identity, "commit", "-q", "--allow-empty", "-m", "base", cwd=checkout)
                own, linked = tmp / "caf\u00e9" / "checkout", tmp / "linked"
                own.parent.mkdir()
                _git("init", "-q", str(own), cwd=tmp)
                _git(*identity, "commit", "-q", "--allow-empty", "-m", "base", cwd=own)
                _git("worktree", "add", "-q", "--detach", str(linked), cwd=own)
                read = [windows_path(legacy.fsdecode(str(tmp / held / "repo.git").encode("utf-8")))
                        for held in ("\u00ca", "\u00da")]
                self.assertNotEqual(str(read[0]), str(read[1]))
                self.assertEqual(read[0], read[1], "precondition: the two git directories are read as one")
                misread = Path(legacy.fsdecode(str(own).encode("utf-8")))
                self.assertFalse(os.path.lexists(misread.parent), "precondition: the top misread is nowhere")
                # control: Python's own decoding
                with self.assertRaises(ValueError):
                    gate.local_state_root(str(theirs), mine)
                self.assertEqual(gate.local_state_root(str(own), linked), own)
                with mock.patch.object(gate, "GIT_NAMES_ARE_UTF8", True, create=True), \
                        mock.patch.object(gate, "os", legacy):
                    with mock.patch.object(gate, "Path", windows_path):
                        with self.assertRaises(ValueError) as caught:
                            gate.local_state_root(str(theirs), mine)
                        self.assertIn("is not a checkout of the repository", str(caught.exception))
                    self.assertEqual(gate.local_state_root(str(own), linked), own)
            if sys.platform != "win32":
                odd = Path(os.fsdecode(os.fsencode(tmp) + b"/odd\xe9"))
                try:
                    odd.mkdir()
                except OSError:  # macOS's APFS refuses a name that is no UTF-8
                    return
                _git("init", "-q", str(odd), cwd=tmp)
                self.assertEqual(gate._git_path(odd, "--show-toplevel"), odd)
                with mock.patch.object(gate, "GIT_NAMES_ARE_UTF8", True, create=True):
                    self.assertIsNone(gate._git_path(odd, "--show-toplevel"))

    def test_two_git_directories_are_one_only_where_their_names_are(self):
        """GPT review of 47e8324, R36-F1: the gate took two git directories for one where Path called them
        equal, and Windows' pathlib compares paths case folded, while NTFS lets a directory be case sensitive
        (`fsutil file setCaseSensitiveInfo`): the git directories `<x>/Repo.git` and `<x>/repo.git` of two
        unrelated repositories were one to the gate, which took the other repository's checkout for one of
        its own. Windows' comparison is put in at the gate's Path (case folded, as PureWindowsPath folds it);
        the same call with this platform's Path refuses the other checkout, and with the stand-in a checkout
        and its linked worktree are still taken for one repository's. Skipped where this file system cannot
        hold both names (Windows and macOS by default)."""
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            (tmp / "gits").mkdir()
            mine, theirs, linked = tmp / "mine", tmp / "theirs", tmp / "linked"
            for checkout, name in ((mine, "Repo.git"), (theirs, "repo.git")):
                git_dir = tmp / "gits" / name
                if os.path.lexists(git_dir):
                    self.skipTest("this file system takes Repo.git and repo.git for one name")
                _git("init", "-q", f"--separate-git-dir={git_dir}", str(checkout), cwd=tmp)
                _git(*identity, "commit", "-q", "--allow-empty", "-m", "base", cwd=checkout)
            _git("worktree", "add", "-q", "--detach", str(linked), cwd=mine)
            self.assertEqual(sorted(p.name for p in (tmp / "gits").iterdir()), ["Repo.git", "repo.git"])
            self.assertEqual(CaseFolded(tmp / "gits" / "Repo.git"), CaseFolded(tmp / "gits" / "repo.git"),
                             "precondition: Windows' comparison takes the two names for one")
            with self.assertRaises(ValueError):             # control: this platform's comparison
                gate.local_state_root(str(theirs), mine)
            with mock.patch.object(gate, "Path", CaseFolded):
                with self.assertRaises(ValueError) as caught:
                    gate.local_state_root(str(theirs), mine)
                self.assertIn("is not a checkout of the repository", str(caught.exception))
                self.assertEqual(gate.local_state_root(str(mine), linked), mine)
                self.assertEqual(gate.local_state_root(str(linked), mine), linked)

    def test_the_top_is_the_named_directory_only_where_its_name_is(self):
        """GPT review of 57a5f91, R37-F1: the gate took git's top for the named directory where Path called
        them equal, and Windows' pathlib compares paths case folded. Git takes core.worktree, which may name
        another directory: with `<x>/repo`'s git directory naming its sibling `<x>/Repo` as its work tree, and
        `<x>/Repo` leading to that git directory by its .git file, `<x>/repo` is no checkout's top, but git's
        top for it, `<x>/Repo`, was one with it to the gate, which took it for the top of a checkout of its own
        repository. Windows' comparison is put in at the gate's Path (CaseFolded); the same call with this
        platform's Path refuses it, and with the stand-in `<x>/Repo` is still taken for itself. Skipped where
        this file system cannot hold both names (Windows and macOS by default)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            named, work = tmp / "repo", tmp / "Repo"
            named.mkdir()
            if os.path.lexists(work):
                self.skipTest("this file system takes Repo and repo for one name")
            work.mkdir()
            _git("init", "-q", cwd=named)
            _git("config", "core.worktree", str(work), cwd=named)
            (work / ".git").write_text(f"gitdir: {(named / '.git').as_posix()}\n", encoding="utf-8")
            _git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "base", cwd=work)
            self.assertEqual(sorted(p.name for p in tmp.iterdir()), ["Repo", "repo"])
            self.assertEqual(gate._git_path(named, "--show-toplevel"), work,
                             "precondition: git's top for repo is the work tree core.worktree names")
            self.assertEqual(CaseFolded(work), CaseFolded(named),
                             "precondition: Windows' comparison takes the two names for one")
            for path in (None, CaseFolded):
                with self.subTest(path="this platform's" if path is None else "Windows'"):
                    with mock.patch.object(gate, "Path", path or gate.Path):
                        with self.assertRaises(ValueError) as caught:
                            gate.local_state_root(str(named), work)
                        self.assertIn("is not the top of a git checkout", str(caught.exception))
                        self.assertEqual(gate.local_state_root(str(work), work), work)

    def test_a_git_that_gives_no_answer_is_named_as_such(self):
        """Break test of a03f4bb, H3: where git gave no path for the named directory, for any reason, the gate
        said it "is not the top of a git checkout": with a global config git cannot read (under the hook, HOME is
        the gate's checkout, so a .gitconfig the commit holds is that file) and for a checkout git refuses as
        another user's. The checkout was refused, as it must be, but for a cause nobody had seen, which sent the
        user to their checkout instead of the file. The refusal now says that git could not tell, in git's words,
        and keeps "is not the top" for an answer that names another directory (the R37-F1 test above). The
        failures are git's own (a malformed GIT_CONFIG_GLOBAL, which check_env() passes on as the hook's checks
        get it) and one put in at the gate's subprocess.run: a git that gives no answer in time, for the named
        directory and for the gate's own checkout."""
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            own, linked = tmp / "checkout", tmp / "linked"
            _git("init", "-q", str(own), cwd=tmp)
            _git(*identity, "commit", "-q", "--allow-empty", "-m", "base", cwd=own)
            _git("worktree", "add", "-q", "--detach", str(linked), cwd=own)
            bad = tmp / "malformed-gitconfig"
            bad.write_text("[unclosed\n", encoding="utf-8")
            self.assertEqual(gate.local_state_root(str(own), linked), own)      # control: git answers
            with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(bad)}):
                said = subprocess.run(["git", "-C", str(own), "rev-parse", "--show-toplevel"], capture_output=True,
                                      text=True, env=gate.check_env(), timeout=60)
                self.assertNotEqual(said.returncode, 0, "precondition: git cannot read its global config")
                with self.assertRaises(ValueError) as caught:
                    gate.local_state_root(str(own), linked)
            refused = str(caught.exception)
            self.assertIn("git could not tell whether it is the top", refused)
            self.assertIn(str(bad), refused)            # git's own words name the file
            self.assertNotIn("is not the top of a git checkout", refused)
            real_run = subprocess.run
            for slow, says in ((own, "git could not tell whether it is the top"),
                               (linked, "git could not name the git directory of the gate's checkout")):
                with self.subTest(no_answer_for=slow.name):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(slow)]:
                            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
                        return real_run(cmd, **kwargs)

                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        with self.assertRaises(ValueError) as caught:
                            gate.local_state_root(str(own), linked)
                    self.assertIn(says, str(caught.exception))
                    self.assertIn("no answer in 60 s", str(caught.exception))
                    self.assertNotIn("is not the top of a git checkout", str(caught.exception))
                    self.assertNotIn("is not a checkout of the repository", str(caught.exception))

    def test_git_s_words_are_kept_whole_where_it_gives_no_answer(self):
        """GPT review of f536b68, R39-F2: the refusal kept the first line git wrote alone, so where git warned
        before its fatal line, the warning was given as the cause and the cause was not shown. Every line is now
        kept, at most GIT_SAID_MAX characters of them, their start and their end, git's fatal line among them. git
        answers at the gate's subprocess.run, once with one warning before its fatal line and once with many."""
        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            many = "".join(f"warning: line {n} of what git wrote first, {'x' * 60}\n" for n in range(60))
            for case, stderr in (("one warning", "warning: what git wrote first\n"), ("many warnings", many)):
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, 128, b"",
                                                               (stderr + "fatal: the cause git gave\n").encode())
                        return real_run(cmd, **kwargs)

                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        with self.assertRaises(ValueError) as caught:
                            gate.local_state_root(str(own), own)
                    refused = str(caught.exception)
                    self.assertIn("fatal: the cause git gave", refused)
                    self.assertIn("git could not tell whether it is the top", refused)
                    self.assertIn("warning: ", refused)         # its start too
                    self.assertLess(len(refused), gate.GIT_SAID_MAX + len(str(own)) + 200)

    def test_git_s_cause_comes_first_and_the_cut_stays_within_git_said_max(self):
        """GPT review of 43b032e, R40-F2: the words _git_path() kept were GIT_SAID_MAX characters and the cut
        between their start and their end on top (1003), and a fatal line with more after it than the end kept fell
        in the cut. git's fatal and error lines now come first, the rest in git's order, and the cut is counted.
        Break test of 4ef0c36, H5: an error line longer than the start the cut keeps, before the fatal line (git
        writes `error: could not expand include path '<path>'` before `fatal: bad config line`), pushed the fatal
        line into the cut; the fatal line now comes first, then the error lines, each in git's order. Break test of
        c89759a, H5: git's lines end at LF, and str.splitlines() ended one at U+2028 too, which git writes as it is,
        so an include path holding U+2028 and then `fatal: ` gave a fragment ranked as git's fatal line, and git's
        own fell in the cut; the lines are now split at LF alone. git answers at the gate's subprocess.run."""
        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            warnings = "".join(f"warning: line {n} of what git wrote first, {'x' * 60}\n" for n in range(60))
            hints = "".join(f"hint: line {n} of what git wrote after, {'y' * 60}\n" for n in range(60))
            fatal = "fatal: the cause git gave\n"
            cases = (
                # (case, git's stderr, what the words kept begin with)
                ("many warnings, then the cause", warnings + fatal, "fatal: the cause git gave; warning: line 0 "),
                ("the cause between warnings and hints", warnings + fatal + hints,
                 "fatal: the cause git gave; warning: line 0 "),
                ("an error, the cause, then hints", "error: what git refused\n" + fatal + hints,
                 "fatal: the cause git gave; error: what git refused; hint: line 0 "),
                ("an error longer than the start kept, the cause, then hints",
                 f"error: could not expand include path '~u/{'p' * 800}'\n" + fatal + hints,
                 "fatal: the cause git gave; error: could not expand include path '~u/ppp"),
                ("an error line holding U+2028 and then `fatal: `, the cause, then hints",
                 f"error: could not expand include path '~u/{'a' * 300}\u2028fatal: {'z' * 800}'\n" + fatal + hints,
                 "fatal: the cause git gave; error: could not expand include path '~u/aaa"),
                ("few lines, kept whole", "warning: w\n" + fatal + "hint: h\n",
                 "fatal: the cause git gave; warning: w; hint: h"),
            )
            for case, stderr, begins in cases:
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, 128, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    why: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                    self.assertEqual(len(why), 1, why)
                    exited, said = why[0].split(": ", 1)
                    self.assertEqual(exited, "git exited 128")
                    self.assertTrue(said.startswith(begins), said[:200])
                    lines = [line for line in stderr.split("\n") if line]        # git's lines end at LF
                    whole = len(lines) < 10
                    if whole:
                        self.assertEqual(said, begins)
                    else:
                        self.assertEqual(len(said), gate.GIT_SAID_MAX, said)
                        self.assertEqual(said.count(gate.GIT_SAID_CUT), 1, said)
                        rest = [line for line in lines if not line.startswith(("fatal:", "error:"))]
                        self.assertTrue(said.endswith(rest[-1]), said[-200:])     # git's last other line

    def test_git_s_own_fatal_line_is_kept_where_the_data_in_its_messages_begins_another(self):
        """Break test of 46390f2, H1: git writes an LF that its message's data holds as it is (a `\\n` in a quoted
        config value), so a line of the data could begin `fatal: `, was ranked first, and git's own fatal line fell
        in the cut. git dies with one fatal line, in the last message it writes: where more than one line begins
        `fatal:`, the words begin with the last of them, git's own where data in an earlier message began the
        others, and the first, git's own where data in the message git died with did; and they say so. Where data on
        both sides of it began one, they still say so. git answers at the gate's subprocess.run; then real git
        answers, from the data in a repository's config. Control: the same data with `_` for the LF, one fatal line,
        ranked first as before. Traced, git gives the same words. Break test of 05fd206, H2: the two were each cut at
        their end, and whether or not git's words fitted; where data in the message git died with began a line, that
        line ends git's message, and the key, file and reason git died on were lost. Now all of git's words are kept
        where they fit, and where they do not each of the two keeps its start and its end. Where they fit, the case
        asks for every line real git wrote, whole: it asked for Git 2.43's words (`' for 'core.abbrev' in file
        .git/config: invalid unit`), and Git 2.34 names no file there (`' for 'core.abbrev': invalid unit`), so CI's
        Git 2.34 job failed it on b8ec79b."""
        start = (gate.GIT_SAID_MAX - len(gate.GIT_SAID_CUT)) * 3 // 4       # what the cut keeps of their start

        def told(n: int) -> str:
            return "git exited 128" + (f" and wrote {n} lines that begin `fatal:`, where it dies with one; data in "
                                       f"its messages began the others, so the last and the first of them come "
                                       f"first" if n > 1 else "")

        def checked(why: list[str], n: int, holds: str | None, begins: bool = False, whole: list[str] = ()) -> None:
            self.assertEqual(len(why), 1, why)
            exited, said = why[0].split(": ", 1)
            self.assertEqual(exited, told(n))
            self.assertLessEqual(len(said), gate.GIT_SAID_MAX, said)
            if holds is not None:
                self.assertIn(holds, said[:start], said[:start])
            if begins:
                self.assertTrue(said.startswith(holds), said[:200])
            if whole:       # git's words fit: none of them is cut
                self.assertNotIn(gate.GIT_SAID_CUT, said)
                for line in whole:
                    self.assertIn(line, said)

        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            fatal = "fatal: the cause git gave"
            for case, stderr, n, holds in (
                    # (case, git's stderr, its lines that begin `fatal:`, git's own, which the start keeps)
                    ("data in an earlier message",
                     f"error: could not expand include path '~u/{'a' * 300}\nfatal: {'z' * 800}'\n{fatal}\n", 2,
                     fatal),
                    ("data in the message git died with",
                     f"error: what git refused {'e' * 800}\n{fatal} '/x\nfatal: {'z' * 800}'\n", 2, f"{fatal} '/x"),
                    ("data on both sides of git's own",
                     f"error: '{'a' * 300}\nfatal: {'y' * 800}'\n{fatal} '/x\nfatal: {'z' * 800}'\n", 3, None),
                    ("control: the data with _ for the LF",
                     f"error: could not expand include path '~u/{'a' * 300}_fatal: {'z' * 800}'\n{fatal}\n", 1,
                     fatal),
                    ("data in the message git died with, its end git's key, file and reason",
                     f"error: what git refused\nfatal: bad numeric config value 'x\nfatal: {'z' * 1000}' for "
                     f"'core.abbrev' in file .git/config: invalid unit\n", 2,
                     "' for 'core.abbrev' in file .git/config: invalid unit; fatal: bad numeric config value 'x")):
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, 128, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    why: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                    checked(why, n, holds, begins=n == 1 or case == "data in an earlier message")

        for case, config, n, holds in (
                ("real git: a value git dies on, its data holding an LF",
                 '[core]\n\tabbrev = "x\\nfatal: zzz"\n', 2, "fatal: bad numeric config value 'x"),
                ("real git, control: the same value with _ for the LF",
                 '[core]\n\tabbrev = "x_fatal: zzz"\n', 1, "fatal: bad numeric config value 'x_fatal: zzz'"),
                ("real git: that value, its data 400 characters, all of git's words fitting",
                 f'[core]\n\tabbrev = "x\\nfatal: {"z" * 400}"\n', 2, "' for 'core.abbrev'"),
                ("real git: an include path git cannot expand, holding an LF",
                 f'[include]\n\tpath = "~holdshort-no-such-user-h1/{"a" * 300}\\nfatal: {"z" * 800}"\n', 2,
                 "fatal: bad config line"),
                ("real git, control: the same path with _ for the LF",
                 f'[include]\n\tpath = "~holdshort-no-such-user-h1/{"a" * 300}_fatal: {"z" * 800}"\n', 1,
                 "fatal: bad config line")):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                if "include" in config and sys.platform == "win32":
                    self.skipTest("Git for Windows does not expand ~user/ (no getpwnam())")
                own = Path(td).resolve() / "checkout"
                _git("init", "-q", str(own), cwd=Path(td))
                with open(own / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(config)
                why = []
                wrote: list[bytes] = []

                def recorded(cmd, **kwargs):
                    done = real_run(cmd, **kwargs)
                    if cmd[:3] == ["git", "-C", str(own)]:
                        wrote.append(done.stderr)
                    return done

                with mock.patch.object(gate.subprocess, "run", side_effect=recorded):
                    self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                self.assertEqual(len(wrote), 1, "git ran once")
                lines = [line.strip() for line in wrote[0].decode("utf-8", "replace").split("\n") if line.strip()]
                if "fitting" in case:       # the data's line, which ends the message git died with
                    self.assertTrue(any(line.startswith(f"fatal: {'z' * 400}' for 'core.abbrev'") for line in lines),
                                    lines)
                checked(why, n, holds, begins=n == 1, whole=lines if "fitting" in case else ())
                if n > 1:
                    traced = []
                    with mock.patch.dict(os.environ, {"GIT_TRACE": "1", "GIT_TRACE2": "1",
                                                      "GIT_TRACE2_EVENT": str(Path(td) / "events")}):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=traced))
                    self.assertEqual(traced, why, "traced, git gives the same words")

    def test_git_s_lines_are_ranked_as_git_wrote_them_and_a_signal_is_told(self):
        """Break test of 05fd206, H5: the note on git's fatal lines said more than was observed. Its lines were
        ranked once their blanks had come off, so a line of its messages' data that began with a TAB and then
        `fatal:` (git keeps a TAB its data holds) was counted as a fatal line; and a git ended by a signal was told
        as `git exited -6`, which dies with one fatal line, a line it may never have written. git answers at the
        gate's subprocess.run. Controls: with the TAB taken away the line is counted, and a signal with one line
        that begins `fatal:` has no note."""
        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            for case, code, stderr, why in (
                    ("a data line beginning with a TAB, then `fatal:`", 128,
                     "error: could not expand include path '~u/a\n\tfatal: a'\nfatal: bad config line 3\n",
                     "git exited 128: fatal: bad config line 3; error: could not expand include path '~u/a; "
                     "fatal: a'"),
                    ("control: the same line without the TAB", 128,
                     "error: could not expand include path '~u/a\nfatal: a'\nfatal: bad config line 3\n",
                     "git exited 128 and wrote 2 lines that begin `fatal:`, where it dies with one; data in its "
                     "messages began the others, so the last and the first of them come first: fatal: bad config "
                     "line 3; fatal: a'; error: could not expand include path '~u/a"),
                    ("a git ended by a signal, two lines beginning `fatal:`", -6,
                     "error: could not expand include path '~u/a\nfatal: a'\nfatal: bad config line 3\n",
                     "git was ended by signal 6 and wrote 2 lines that begin `fatal:`, where it writes one at most; "
                     "data in its messages began at least 1, so the last and the first of them come first: fatal: "
                     "bad config line 3; fatal: a'; error: could not expand include path '~u/a"),
                    ("control: a signal and one fatal line", -9, "error: one\nfatal: two\n",
                     "git was ended by signal 9: fatal: two; error: one")):
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, code, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    said: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=said))
                    self.assertEqual(said, [why])

    def test_the_end_of_the_message_git_died_with_is_kept_wherever_its_line_ranks(self):
        """Break test of 4171b61, H1: the line git writes last ends the message it died with and holds the key, file
        and reason it died on, and it was kept only where it came last in the order or was a second line that begins
        `fatal:`. Where it began `error:` (data in a config value) and another line came after it in the order, such
        as a line of the data that began with a TAB and then `fatal:` (ranked with the rest since 05fd206, H5; on
        05fd206 a second fatal line, which came first), or git's one fatal line was longer than the start the cut
        keeps and another line came after it, the key, file and reason fell in the cut. The line git wrote last now
        comes last where it does not begin `fatal:`, and the fatal lines that come first fit in the start the cut
        keeps. git answers at the gate's subprocess.run; then real git answers, from the data in a repository's
        config (Git 2.34 names no file: `' for 'core.abbrev': invalid unit`). Controls: the middle line begins
        `error:` too, kept before; and words that fit are given in git's order."""
        value = "fatal: bad numeric config value 'x"
        end = "' for 'core.abbrev' in file .git/config: invalid unit"

        def checked(why: list[str], begins: str) -> None:
            self.assertEqual(len(why), 1, why)
            exited, said = why[0].split(": ", 1)
            self.assertEqual(exited, "git exited 128")
            self.assertLessEqual(len(said), gate.GIT_SAID_MAX, said)
            self.assertTrue(said.startswith(begins), said[:200])
            for word in ("' for 'core.abbrev'", "invalid unit"):
                self.assertIn(word, said)

        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            for case, stderr, begins in (
                    ("the line that ends git's message begins `error:`, another after it in the order",
                     f"{value}\n{'r' * 300}\nerror: {'A' * 800}{end}\n", value),
                    ("that line begins `error:`, and one with a TAB, then `fatal:`, before it",
                     f"{value}\n\tfatal: {'r' * 300}\nerror: {'A' * 800}{end}\n", value),
                    ("git's one fatal line, longer than the start the cut keeps, then another",
                     f"warning: {'w' * 300}\nfatal: bad numeric config value '{'v' * 800}{end}\n",
                     "fatal: bad numeric config value 'vvv"),
                    ("control: the middle line begins `error:` too",
                     f"{value}\nerror: {'r' * 300}\nerror: {'A' * 800}{end}\n", value),
                    ("words that fit, in git's order", f"{value}\nr\nerror: A{end}\n", value)):
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, 128, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    why: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                    checked(why, begins)
                    if case.startswith("words that fit"):
                        self.assertEqual(why, [f"git exited 128: {value}; r; error: A{end}"])

        for case, data in (("real git: the line that ends git's message begins `error:`",
                            f"x\\n{'r' * 300}\\nerror: {'A' * 800}"),
                           ("real git: and one with a TAB, then `fatal:`, before it",
                            f"x\\n\\tfatal: {'r' * 300}\\nerror: {'A' * 800}"),
                           ("real git, control: the middle line begins `error:` too",
                            f"x\\nerror: {'r' * 300}\\nerror: {'A' * 800}")):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                own = Path(td).resolve() / "checkout"
                _git("init", "-q", str(own), cwd=Path(td))
                with open(own / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(f'[core]\n\tabbrev = "{data}"\n')
                why = []
                self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                checked(why, value)

    def test_the_words_say_where_git_may_have_cut_the_message_it_died_with(self):
        """Break test of 0e2efff, H3: git writes at most 4095 bytes of a message and then its LF (usage.c vreportf()),
        so of a longer message it died with, git cut the end, and the key, file and reason it died on with it. The
        words then ended in the message's data and did not say that git had cut it; they now say so where that
        message reached 4095 bytes. Real git answers, from the data in a repository's config, then git answers at the
        gate's subprocess.run. Controls: a message that does not reach it, from real git and one byte short of it; the
        same bytes from a git that did not die (exit 1); and 4096 bytes before the end beginning `fatal: ` inside a
        line, not at its start. GPT review of 6d82ef5, R50-F3: the words say only that git's stderr is consistent
        with that, as a message of exactly that length, which git did not cut, reads the same."""
        limit = 4095    # git's usage.c vreportf(): `char msg[4096]`, its NUL, then an LF in its place
        note = f"git exited 128; its stderr is consistent with a fatal message reaching git's usual {limit}-byte limit"
        for case, length, cut in (("real git, a message git cut", 5000, True),
                                  ("real git, control: a message that does not reach it", 1100, False)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                own = Path(td).resolve() / "checkout"
                _git("init", "-q", str(own), cwd=Path(td))
                with open(own / ".git" / "config", "a", encoding="utf-8") as f:
                    f.write(f'[core]\n\tabbrev = "x\\nerror: {"A" * length}"\n')
                why: list[str] = []
                self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                self.assertEqual(len(why), 1, why)
                if cut:
                    self.assertTrue(why[0].startswith(note + ", so git may have cut its end: fatal: "), why[0][:300])
                else:
                    self.assertTrue(why[0].startswith("git exited 128: fatal: "), why[0][:300])
                    self.assertIn("' for 'core.abbrev'", why[0])

        message = "fatal: bad numeric config value 'x\nerror: "
        whole = message + "A" * (limit - len(message))
        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            for case, stderr, status, told in (
                    ("a message git cut, after a warning", f"warning: {'w' * 300}\n{whole}\n", 128, True),
                    ("control: one byte short of it", f"warning: {'w' * 300}\n{whole[:-1]}\n", 128, False),
                    ("control: a git that did not die", f"warning: {'w' * 300}\n{whole}\n", 1, False),
                    ("control: `fatal: ` 4096 bytes before the end, inside a line",
                     f"warning: {'w' * 300}{whole}\n", 128, False)):
                with self.subTest(case=case):
                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, status, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    why = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                    self.assertEqual(len(why), 1, why)
                    self.assertEqual(why[0].startswith(note.replace("128", str(status))), told, why[0][:300])
                    self.assertEqual("may have cut" in why[0], told, why[0][:300])

    def test_the_fatal_lines_that_come_first_are_cut_only_by_what_they_exceed_together(self):
        """Break test of 4171b61, H4: where git's words did not fit, each of the fatal lines that come first was cut
        to half of the start the cut keeps, so a line that would have fitted beside a short one lost its middle. Each
        is now cut only by what they exceed that start together: the shorter whole where it fits in half of it, the
        longer given what it leaves. git answers at the gate's subprocess.run. Controls: two lines each longer than
        half are each cut, keeping its start and its end; and words that fit are not cut."""
        start = (gate.GIT_SAID_MAX - len(gate.GIT_SAID_CUT)) * 3 // 4       # what the cut keeps of their start
        own = "fatal: bad numeric config value 'x"
        reason = "' for 'core.abbrev' in file .git/config: invalid unit"
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve() / "checkout"
            _git("init", "-q", str(checkout), cwd=Path(td))
            real_run = subprocess.run
            for case, mine, data, error, whole in (
                    # (case, git's own fatal line, the data's, which ends git's message, an error line before them,
                    # whether the data's line is kept whole)
                    ("a long line beside a short one, both fitting the start", own,
                     f"fatal: {'z' * 300}MIDDLE{'z' * 150}{reason}", f"error: what git refused {'e' * 600}", True),
                    ("control: two lines each longer than half", own + "o" * 500,
                     f"fatal: {'z' * 300}MIDDLE{'z' * 500}{reason}", f"error: what git refused {'e' * 600}", False),
                    ("control: words that fit", own, f"fatal: {'z' * 300}MIDDLE{reason}", "error: e", True)):
                with self.subTest(case=case):
                    stderr = f"{error}\n{mine}\n{data}\n"

                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(checkout)]:
                            return subprocess.CompletedProcess(cmd, 128, b"", stderr.encode())
                        return real_run(cmd, **kwargs)

                    why: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(checkout, "--show-toplevel", why=why))
                    self.assertEqual(len(why), 1, why)
                    said = why[0].split(": ", 1)[1]
                    self.assertLessEqual(len(said), gate.GIT_SAID_MAX, said)
                    lead = said[:start]
                    self.assertTrue(lead.startswith(data[:100]), lead[:200])        # git's own and the data's,
                    self.assertIn(reason + "; " + own, lead)                        # each with its end, first
                    if whole:
                        self.assertIn(data, said)
                        self.assertEqual(said.count(gate.GIT_SAID_CUT), 0 if case == "control: words that fit" else 1)
                    else:
                        self.assertNotIn("MIDDLE", said)
                        self.assertEqual(lead.count(gate.GIT_SAID_CUT), 2, lead)

    def test_a_path_in_git_s_words_is_the_path_python_names(self):
        """Break test of 4171b61, H3: git's words were read as UTF-8 with `replace`, so a byte of a path that is no
        UTF-8 became U+FFFD, and the `git config --global --add safe.directory '<path>'` git gives for a checkout it
        refuses as another user's named another directory. They are now read as git's paths are: os.fsdecode(), and
        UTF-8 with Git for Windows. git answers at the gate's subprocess.run; then, on Linux as root, real git refuses
        a checkout another user owns. Control: a UTF-8 path, read as before where Python's file system encoding is
        UTF-8. Break test of 0e2efff, H5: root that cannot give the checkout to another user skips that part, as a
        user other than root does: in a user namespace that maps uid 0 alone (`unshare -r`, a rootless container)
        os.lchown() raised EINVAL, the test failed, and with it the gate on every commit there. GPT review of 6d82ef5,
        R50-F2: only where os.lchown() refuses to change an owner (OWNER_REFUSED); any other error of it, and a
        listing of the checkout that fails, fail the test."""
        def named(path: bytes) -> str:
            return path.decode("utf-8", "replace") if gate.GIT_NAMES_ARE_UTF8 else os.fsdecode(path)

        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            for case, path in (("a path that is no UTF-8", b"/x/lat\xe9"),
                               ("control: a UTF-8 path", b"/x/caf\xc3\xa9")):
                with self.subTest(case=case):
                    stderr = (b"fatal: detected dubious ownership in repository at '" + path + b"'\nTo add an "
                              b"exception for this directory, call:\n\n\tgit config --global --add safe.directory '"
                              + path + b"'\n")

                    def run(cmd, **kwargs):
                        if cmd[:3] == ["git", "-C", str(own)]:
                            return subprocess.CompletedProcess(cmd, 128, b"", stderr)
                        return real_run(cmd, **kwargs)

                    why: list[str] = []
                    with mock.patch.object(gate.subprocess, "run", side_effect=run):
                        self.assertIsNone(gate._git_path(own, "--show-toplevel", why=why))
                    self.assertEqual(why, [f"git exited 128: fatal: detected dubious ownership in repository at "
                                           f"'{named(path)}'; To add an exception for this directory, call:; git "
                                           f"config --global --add safe.directory '{named(path)}'"])
                    if not gate.GIT_NAMES_ARE_UTF8:
                        self.assertNotIn("\ufffd", why[0])

        if not (sys.platform.startswith("linux") and os.geteuid() == 0):
            self.skipTest("real git refuses another user's checkout to a test that can make one: Linux, as root")
        with tempfile.TemporaryDirectory() as td:
            theirs = os.fsencode(str(Path(td).resolve())) + b"/lat\xe9"
            _git("init", "-q", os.fsdecode(theirs), cwd=Path(td))

            def unlisted(e: OSError) -> None:
                raise e

            entries = [entry for top, dirs, files in os.walk(theirs, onerror=unlisted)
                       for entry in [top] + [os.path.join(top, n) for n in dirs + files]]
            try:
                for entry in entries:
                    os.lchown(entry, 54321, 54321)
            except OSError as e:
                if e.errno not in OWNER_REFUSED:
                    raise
                self.skipTest(f"root here cannot give a checkout to another user ({e.strerror})")
            why = []
            if gate._git_path(Path(os.fsdecode(theirs)), "--show-toplevel", why=why) is not None:
                self.skipTest("git here does not refuse a checkout another user owns (safe.directory)")
            self.assertIn("dubious ownership", why[0])
            self.assertIn(f"'{os.fsdecode(theirs)}'", why[0])
            self.assertNotIn("\ufffd", why[0])

    @unittest.skipUnless(sys.platform.startswith("linux") and os.geteuid() == 0,
                         "the part it runs gives a checkout to another user, on Linux as root")
    def test_only_root_s_refusal_to_give_a_checkout_away_skips_the_real_git_part(self):
        """GPT review of 6d82ef5, R50-F2: the real-git part of test_a_path_in_git_s_words_is_the_path_python_names
        skipped on any OSError of os.lchown(), so an I/O error or an entry gone passed as root's refusal, and a listing
        of the checkout that failed (os.walk() ignores its errors) gave nothing away, and git's not refusing then
        skipped the part too. That test runs here with os.lchown() failing: EINVAL and EPERM skip the part, EIO and
        ENOENT are the test's errors; and with the listing of the checkout failing with EIO, an error too."""
        real_scandir = os.scandir

        def unlistable(path="."):
            if isinstance(path, bytes) and path.endswith(b"/lat\xe9"):
                raise OSError(errno.EIO, os.strerror(errno.EIO), path)
            return real_scandir(path)

        cases = [(f"os.lchown() {errno.errorcode[code]}", code, code in (errno.EINVAL, errno.EPERM),
                  mock.patch.object(os, "lchown", side_effect=OSError(code, os.strerror(code))))
                 for code in (errno.EINVAL, errno.EPERM, errno.EIO, errno.ENOENT)]
        cases.append(("the checkout's listing EIO", errno.EIO, False,
                      mock.patch.object(os, "scandir", side_effect=unlistable)))
        for case, code, skipped, patch in cases:
            with self.subTest(case=case):
                result = unittest.TestResult()
                with patch:
                    LocalState("test_a_path_in_git_s_words_is_the_path_python_names").run(result)
                self.assertEqual(result.failures, [])
                if skipped:
                    self.assertEqual(result.errors, [])
                    self.assertEqual([why for _, why in result.skipped],
                                     [f"root here cannot give a checkout to another user ({os.strerror(code)})"])
                else:
                    self.assertEqual(result.skipped, [])
                    self.assertEqual(len(result.errors), 1, result.errors)
                    self.assertIn(f"[Errno {code}] {os.strerror(code)}", result.errors[0][1])

    def test_git_s_words_are_asked_untranslated_whatever_the_caller_s_locale(self):
        """Break test of 4ef0c36, H4: _git_path() ran git in the caller's locale, and git translates its `fatal: `
        and `error: ` (usage.c; German `Schwerwiegend: `, `Fehler: ` in git 2.43's po/de.po). No line was then told
        for the cause, and with enough lines around it the cause fell in the cut. git now runs with LC_ALL=C and no
        LANGUAGE, as the credential check asks git for its words, and with the rest of check_env() as before. The
        gate's subprocess.run records the environment git is given (this machine may hold no translation of git's
        to show the words themselves); git runs and answers. Break test of 46390f2, H1: and untraced, every
        GIT_TRACE* variable dropped and trace2's three targets off, as for the credential check's words."""
        with tempfile.TemporaryDirectory() as td:
            own = Path(td).resolve() / "checkout"
            _git("init", "-q", str(own), cwd=Path(td))
            real_run = subprocess.run
            given: list[dict] = []

            def run(cmd, **kwargs):
                if cmd[:3] == ["git", "-C", str(own)]:
                    given.append(dict(kwargs["env"]))
                return real_run(cmd, **kwargs)

            caller = {"LANG": "de_DE.UTF-8", "LC_ALL": "de_DE.UTF-8", "LC_MESSAGES": "de_DE.UTF-8",
                      "LANGUAGE": "de:en", "GIT_TRACE": "1", "GIT_TRACE2_PERF": "1", "GIT_TRACE_SETUP": "1"}
            with mock.patch.dict(os.environ, caller):
                with mock.patch.object(gate.subprocess, "run", side_effect=run):
                    self.assertEqual(gate._git_path(own, "--show-toplevel"), own)
                expected = {name: value for name, value in gate.check_env().items()
                            if name.upper() != "LANGUAGE" and not name.upper().startswith("GIT_TRACE")}
            expected.update(LC_ALL="C", GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
            self.assertEqual(len(given), 1, given)
            self.assertEqual(given[0].get("LC_ALL"), "C")
            self.assertEqual([name for name in given[0] if name.upper() == "LANGUAGE"], [])
            self.assertEqual(given[0], expected)        # the rest is check_env()'s

    def test_a_refused_checkout_fails_the_gate_before_any_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            unrelated = Path(tmp).resolve() / "unrelated"
            unrelated.mkdir()
            _git("init", "-q", cwd=unrelated)
            for value in (str(unrelated), str(Path(tmp) / "missing"), "relative-dir"):
                with self.subTest(value=value):
                    checks = []

                    def start(cmd, **kwargs):
                        checks.append(cmd)
                        return Ended()

                    with mock.patch.object(gate, "_start", side_effect=start), \
                            mock.patch("builtins.print") as printed:
                        self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, value]), 1)
                    self.assertEqual(checks, [], "no check may run")
                    self.assertIn(gate.LOCAL_STATE_OPTION, str(printed.call_args_list))

    def test_the_gate_runs_both_copies_for_its_own_checkout(self):
        calls = []

        def start(cmd, **kwargs):
            calls.append(cmd)
            return Ended()

        checks = [("live_fill_sheet_integrity", ["sheet-check"]), ("other", ["other-check"])]
        root = gate.REPO_ROOT.resolve()
        with mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate, "_start", side_effect=start), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, str(root), "--jobs", "1"]), 0)
        self.assertEqual(calls, [["sheet-check"],
                                 ["sheet-check", "--sheet", str(root / "tools" / "live_fill_sheet.json")],
                                 ["other-check"]])

    def test_the_gate_runs_every_check_where_it_runs_with_its_environment(self):
        calls = []

        def start(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return Ended()

        checks = [("credential_hygiene", ["python", "tools/check_credential_hygiene.py"]),
                  ("check_calibration_evidence", ["python", "tools/check_calibration_evidence.py"]),
                  ("other", ["other-check"])]
        root = gate.REPO_ROOT.resolve()
        with mock.patch.dict(os.environ, {"HOME": "/caller-home", **INJECTED}), \
                mock.patch.object(gate, "CHECKS", checks), \
                mock.patch.object(gate, "_start", side_effect=start), \
                mock.patch("builtins.print"):
            self.assertEqual(gate.main([gate.LOCAL_STATE_OPTION, str(root), "--jobs", "1"]), 0)
            expected_env = gate.check_env()
        self.assertEqual([cmd for cmd, _ in calls],
                         [["python", "tools/check_credential_hygiene.py", "--user-checkout", str(root),
                           "--committed-tree", str(gate.REPO_ROOT)],
                          ["python", "tools/check_credential_hygiene.py", "--user-checkout", str(root)],
                          ["python", "tools/check_calibration_evidence.py", "--user-checkout", str(root)],
                          ["other-check"]])
        for _, kwargs in calls:
            # the same working directory and environment as every other check: only the
            # arguments name what a home check audits
            self.assertEqual((kwargs["cwd"], kwargs["env"]), (gate.REPO_ROOT, expected_env))
            self.assertEqual(kwargs["env"]["HOME"], "/caller-home")
            self.assertEqual(kwargs["env"]["GIT_CONFIG_PARAMETERS"], _git_env.GATE_CONFIG,
                             "every check runs with check_env()")
            for name in set(INJECTED) - {"GIT_CONFIG_PARAMETERS"}:
                self.assertNotIn(name, kwargs["env"], "every check runs with check_env()")

    def test_the_redirected_checkers_audit_the_named_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            redirected = {n: c for n, c in gate.commands(root) if n.endswith(f" (local state in {root})")}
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


# Relative paths the tests below give the environment: each names something in the user's
# checkout, and must name nothing in the gate's own checkout (the working directory of every
# check), so that resolving one from the wrong place shows.
_REL = "home-checks-test-"


def _snapshot(root: Path) -> dict:
    """Every path under `root`, with its type, mode and content (size, digest and mtime of a
    file; target of a link), not following links."""
    out = {}
    for top, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(top) / name
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                what = ("link", os.readlink(path))
            elif stat.S_ISDIR(st.st_mode):
                what = ("dir",)
            else:
                what = ("file", st.st_size, st.st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
            out[path.relative_to(root).as_posix()] = (stat.S_IMODE(st.st_mode), *what)
    return out


class HomeChecks(unittest.TestCase):
    """With a local-state checkout, each check that reads a home directory runs twice in the
    gate's checkout, with the gate's environment: on the committed tree and on the user's
    checkout, the two things the stash-based hook's HOME showed it. The real checkers, on a
    user's checkout (branch main) and a detached worktree of the same repository standing in
    for the gate's checkout, whose committed tree a test fills.

    On Windows too (GPT review of 7133cc0: the committed-tree checks there are required): the
    checkers take the scratch HOME, USERPROFILE being dropped, but the credential check also
    lists the machine's own Windows Credential Manager (`cmdkey /list`), which no scratch home
    can account for. Where that store holds a gh entry the cases skip, and with
    HOLDSHORT_REQUIRE_HOME_CHECKS set (the Windows CI job, whose store holds none) they fail
    instead."""

    def setUp(self):
        if sys.platform == "win32":
            listing = subprocess.run(["cmdkey", "/list"], capture_output=True, timeout=60)
            self.assertEqual(listing.returncode, 0, listing.stdout + listing.stderr)
            if b"gh:" in listing.stdout:
                why = ("this machine's Windows Credential Manager holds a gh entry, which the credential check "
                       "lists beside the scratch home")
                if os.environ.get("HOLDSHORT_REQUIRE_HOME_CHECKS"):
                    self.fail(why)
                self.skipTest(why)
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)], check=False))
        config = self.tmp / "config"
        config.write_text(_git_env.NO_MAINTENANCE, encoding="utf-8")
        drop = ("USERPROFILE", "XDG_CONFIG_HOME", "APPDATA", "GH_CONFIG_DIR", "FREEBUFF_APP_DB_DIR",
                "PYTHONPATH", "PYTHONPYCACHEPREFIX")
        base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in drop}
        base.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_SYSTEM=str(config),
                    HOME=str(self.tmp / "caller-home"), PYTHONDONTWRITEBYTECODE="1")
        (self.tmp / "caller-home").mkdir()
        self.user, self.worktree = self.tmp / "user", self.tmp / "gate-worktree"
        self.user.mkdir()
        for args in (["init", "-q", "-b", "main"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                      "--allow-empty", "-m", "base"],
                     ["worktree", "add", "-q", "--detach", str(self.worktree)]):
            subprocess.run(["git", *args], cwd=self.user, env=base, check=True, capture_output=True)
        self.base = base
        self.assertEqual([p.name for p in gate.REPO_ROOT.iterdir() if p.name.startswith(_REL)], [],
                         "precondition: the gate's checkout holds none of the relative paths")

    def command(self, name, run):
        """`name`'s command as the gate gives it with the user's checkout as the local-state
        root: its run on the committed tree, or on the user's checkout."""
        suffix = " (committed tree)" if run == "committed" else f" (user's checkout {self.user})"
        (cmd,) = [c for n, c in gate.commands(self.user) if n == name + suffix]
        return cmd

    def run_check(self, name, env, run="user", tree=None):
        """`name` as the gate runs it (working directory and environment the gate's); on the
        committed tree, with `tree` (default: the stand-in worktree) in place of the gate's."""
        cmd = self.command(name, run)
        if run == "committed":
            self.assertEqual(cmd[-4:], ["--user-checkout", str(self.user), "--committed-tree", str(gate.REPO_ROOT)])
            cmd = [*cmd[:-1], str(tree or self.worktree)]
        else:
            self.assertEqual(cmd[-2:], ["--user-checkout", str(self.user)])
        return subprocess.run(cmd, cwd=gate.REPO_ROOT, env=gate.check_env(env), capture_output=True,
                              text=True, timeout=120)

    def run_from(self, name, env, cwd, home):
        """The same checker with no checkout named, run from `cwd` with HOME `home`: the context
        a run from another place gives it (the plain run in the gate's worktree; round 9's
        placement in the user's checkout)."""
        cmd = self.command(name, "user")[:-2]
        cmd = [cmd[0], str(gate.REPO_ROOT / cmd[1]), *cmd[2:]]
        return subprocess.run(cmd, cwd=cwd, env={**gate.check_env(env), "HOME": str(home)},
                              capture_output=True, text=True, timeout=120)

    def credentials_file(self, where=None):
        (where or self.user).joinpath(".git-credentials").write_text(
            _piece("https://", "someone:", "not-a-secret", "@example.invalid") + "\n", encoding="utf-8")

    def app_store(self, where):
        store = where / "desktop-v2.db"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_bytes(b"prefix " + _piece("gh", "p_", "Zq7" * 12).encode() + b" suffix")

    def assert_context(self, env, user_exit, worktree_exit):
        done = self.run_check("credential_hygiene", env)
        self.assertEqual(done.returncode, user_exit, done.stdout + done.stderr)
        # the same checker and home, from the detached worktree: the config differs
        elsewhere = self.run_from("credential_hygiene", env, cwd=self.worktree, home=self.user)
        self.assertEqual(elsewhere.returncode, worktree_exit,
                         "precondition: the worktree's git config differs\n" + elsewhere.stdout + elsewhere.stderr)
        stale = "stale-plaintext-credential: store-file:example.invalid"
        for exit_code, out in ((user_exit, done.stdout), (worktree_exit, elsewhere.stdout)):
            (self.assertIn if exit_code == 1 else self.assertNotIn)(stale, out)

    # The git config that applies to the user's checkout ----------------------------------

    def test_a_conditional_include_in_global_config_applies_as_in_the_users_checkout(self):
        # helper=store only on branch main: the user's .git-credentials is in use there, and
        # a detached worktree would call it stale (a false refusal). The path with `/`: git reads
        # each `\\` in a config value as an escape ("bad config line" on Windows, the CI job).
        (self.tmp / "store.inc").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        glob = self.tmp / "global-config"
        glob.write_text(f'[includeIf "onbranch:main"]\n\tpath = {(self.tmp / "store.inc").as_posix()}\n',
                        encoding="utf-8")
        self.credentials_file()
        self.assert_context({**self.base, "GIT_CONFIG_GLOBAL": str(glob)}, user_exit=0, worktree_exit=1)

    def test_a_relative_global_config_path_applies_as_in_the_users_checkout(self):
        (self.user / ".test-global-config").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        self.credentials_file()
        self.assert_context({**self.base, "GIT_CONFIG_GLOBAL": ".test-global-config"}, user_exit=0,
                            worktree_exit=1)

    def test_a_relative_xdg_config_home_applies_as_in_the_users_checkout(self):
        xdg = self.user / f"{_REL}xdg" / "git"
        xdg.mkdir(parents=True)
        (xdg / "config").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        self.credentials_file()
        env = {k: v for k, v in self.base.items() if k != "GIT_CONFIG_GLOBAL"}
        self.assert_context({**env, "XDG_CONFIG_HOME": f"{_REL}xdg"}, user_exit=0, worktree_exit=1)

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

    # Files at home-relative paths: in the user's checkout, and in the commit -------------

    def test_a_legacy_custody_folder_in_the_users_checkout_fails_the_gate(self):
        (self.user / ".secrets" / "smart-router").mkdir(parents=True)
        done = self.run_check("credential_hygiene", self.base)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("legacy custody folder", done.stderr)
        committed = self.run_check("credential_hygiene", self.base, run="committed")
        self.assertEqual(committed.returncode, 0, "not in the commit\n" + committed.stdout + committed.stderr)
        hidden = self.run_from("credential_hygiene", self.base, cwd=self.worktree, home=self.worktree)
        self.assertEqual(hidden.returncode, 0,
                         "precondition: with HOME the gate's worktree it is not seen\n" + hidden.stderr)

    def test_a_legacy_custody_folder_staged_and_gone_from_the_checkout_fails_the_gate(self):
        # the stash-based hook put the staged folder back in the checkout for its HOME
        legacy = self.worktree / ".secrets" / "smart-router"
        legacy.mkdir(parents=True)
        (legacy / "placeholder").write_text("nothing secret\n", encoding="utf-8")
        committed = self.run_check("credential_hygiene", self.base, run="committed")
        self.assertEqual(committed.returncode, 2, committed.stdout + committed.stderr)
        self.assertIn("legacy custody folder", committed.stderr)
        self.assertNotIn("nothing secret", committed.stdout + committed.stderr)
        done = self.run_check("credential_hygiene", self.base)
        self.assertEqual(done.returncode, 0, "precondition: the user's checkout no longer holds it\n"
                         + done.stdout + done.stderr)

    def test_a_credentials_file_in_the_commit_fails_the_gate_whatever_the_helper(self):
        glob = self.tmp / "global-config"
        glob.write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        self.credentials_file(self.worktree)
        env = {**self.base, "GIT_CONFIG_GLOBAL": str(glob)}
        committed = self.run_check("credential_hygiene", env, run="committed")
        self.assertEqual(committed.returncode, 1, committed.stdout + committed.stderr)
        self.assertIn("committed-credential: commit:store-file:example.invalid", committed.stdout)
        self.assertIn("in the commit", committed.stdout)
        self.assertNotIn("not-a-secret", committed.stdout + committed.stderr)
        self.assertEqual(self.run_check("credential_hygiene", env).returncode, 0)

    def test_a_secret_file_in_the_commit_fails_the_gate(self):
        (self.worktree / ".secrets" / "holdshort").mkdir(parents=True)
        (self.worktree / ".secrets" / "holdshort" / "router-key-file").write_text("x", encoding="utf-8")
        committed = self.run_check("credential_hygiene", self.base, run="committed")
        self.assertEqual(committed.returncode, 1, committed.stdout + committed.stderr)
        self.assertIn("committed-credential: commit:plaintext-file:router-key-file", committed.stdout)

    def test_an_app_store_in_the_users_checkout_fails_the_gate(self):
        self.app_store(self.user / ".config" / "freebuff-desktop")
        done = self.run_check("app_db_secrets", self.base)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        committed = self.run_check("app_db_secrets", self.base, run="committed")
        self.assertEqual((committed.returncode, "SKIP" in committed.stdout), (0, True), committed.stdout)
        hidden = self.run_from("app_db_secrets", self.base, cwd=self.worktree, home=self.worktree)
        self.assertEqual(hidden.returncode, 0,
                         "precondition: with HOME the gate's worktree it is not seen\n" + hidden.stdout)

    def test_an_app_store_in_the_commit_fails_the_gate(self):
        self.app_store(self.worktree / ".config" / "freebuff-desktop" / "projects" / "p1")
        committed = self.run_check("app_db_secrets", self.base, run="committed")
        self.assertEqual(committed.returncode, 1, committed.stdout + committed.stderr)
        self.assertIn(str(self.worktree), committed.stdout)
        self.assertEqual(self.run_check("app_db_secrets", self.base).returncode, 0)

    def test_relative_data_paths_are_taken_from_the_users_checkout(self):
        self.app_store(self.user / f"{_REL}app")
        done = self.run_check("app_db_secrets", {**self.base, "FREEBUFF_APP_DB_DIR": f"{_REL}app"})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        (self.user / f"{_REL}gh").mkdir()
        (self.user / f"{_REL}gh" / "hosts.yml").write_text("- not gh's layout\n", encoding="utf-8")
        done = self.run_check("credential_hygiene", {**self.base, "GH_CONFIG_DIR": f"{_REL}gh"})
        # read from the user's checkout: resolved anywhere else, no hosts.yml is there (clean)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("unrecognized hosts.yml structure", done.stderr)

    # Locations named in the environment: in the user's checkout, and in the commit -------
    # (each looked up in the commit as the filesystem would in the user's checkout with the commit in it)

    def tree(self, label):
        """A fresh stand-in for the gate's checkout of the commit."""
        where = self.tmp / f"tree-{label}"
        where.mkdir()
        return where

    def runs(self, name, env, tree):
        """(committed run's exit, user run's exit, both outputs)."""
        committed = self.run_check(name, env, run="committed", tree=tree)
        done = self.run_check(name, env)
        return committed.returncode, done.returncode, committed.stdout + committed.stderr + done.stdout + done.stderr

    def test_an_app_root_named_in_the_environment_is_read_in_the_commit_too(self):
        # The stash-based hook read FREEBUFF_APP_DB_DIR's directory as staged (the stash left
        # the index in the working tree); the working tree may hold it otherwise.
        clean = self.user / f"{_REL}app"
        clean.mkdir()                                    # the user's copy: a directory, no token
        for spelling in (f"{_REL}app", str(clean)):      # relative, and absolute inside the checkout
            env = {**self.base, "FREEBUFF_APP_DB_DIR": spelling}
            with self.subTest(spelling=spelling, commit="a file where the directory is"):
                tree = self.tree(f"file-{len(spelling)}")
                (tree / f"{_REL}app").write_text("not a directory\n", encoding="utf-8")
                committed, user, out = self.runs("app_db_secrets", env, tree)
                self.assertEqual((committed, user), (2, 0), out)
                self.assertIn("which in the commit is a file, not a directory", out)
            with self.subTest(spelling=spelling, commit="a store holding a token"):
                tree = self.tree(f"store-{len(spelling)}")
                self.app_store(tree / f"{_REL}app" / "projects" / "p1")
                committed, user, out = self.runs("app_db_secrets", env, tree)
                self.assertEqual((committed, user), (1, 0), out)
                self.assertIn(str(tree), out)
            with self.subTest(spelling=spelling, commit="none"):
                committed, user, out = self.runs("app_db_secrets", env, self.tree(f"none-{len(spelling)}"))
                self.assertEqual((committed, user), (0, 0), out)
        # outside the user's checkout: the machine's own, read by the user run alone
        machine = self.tmp / "machine-app"
        self.app_store(machine)
        tree = self.tree("machine")
        self.app_store(tree / "machine-app")
        committed, user, out = self.runs("app_db_secrets", {**self.base, "FREEBUFF_APP_DB_DIR": str(machine)}, tree)
        self.assertEqual((committed, user), (0, 1), out)

    def test_gh_config_in_the_commit_is_read_where_gh_would_read_it(self):
        # The working tree's copy names no host: one whose token gh keeps in the OS store (`oauth_token: !!!`) is a
        # stale-hosts-entry on Windows, where the check lists that store and the scratch's holds no gh token (the
        # Windows CI job, 0941e90); elsewhere the check has no store to list.
        good = "# gh's hosts.yml with no host signed in\n"
        bad = "- not gh's layout\n"
        inline = "github.com:\n    user: someone\n    oauth_token: " + _piece("plain", "-value") + "\n"
        for label, extra, rel in (("default", {}, Path(".config") / "gh"),
                                  ("GH_CONFIG_DIR", {"GH_CONFIG_DIR": f"{_REL}gh"}, Path(f"{_REL}gh")),
                                  ("XDG_CONFIG_HOME", {"XDG_CONFIG_HOME": f"{_REL}xdg"}, Path(f"{_REL}xdg") / "gh")):
            env = {**self.base, **extra}
            (self.user / rel).mkdir(parents=True, exist_ok=True)
            (self.user / rel / "hosts.yml").write_text(good, encoding="utf-8")   # corrected in the working tree
            for text, expected, marker in ((bad, 2, "unrecognized hosts.yml structure"),
                                           (inline, 1, "committed-credential: commit:hosts-token:github.com")):
                with self.subTest(selected_by=label, commit=marker):
                    tree = self.tree(f"{label}-{expected}")
                    (tree / rel).mkdir(parents=True)
                    (tree / rel / "hosts.yml").write_text(text, encoding="utf-8")
                    committed, user, out = self.runs("credential_hygiene", env, tree)
                    self.assertEqual((committed, user), (expected, 0), out)
                    self.assertIn(marker, out)
                    self.assertNotIn("plain-value", out)

    def test_git_config_files_in_the_commit_must_be_readable(self):
        unset = {k: v for k, v in self.base.items() if k != "GIT_CONFIG_GLOBAL"}
        for label, env, rel in (("home", unset, Path(".gitconfig")),
                                ("XDG default", unset, Path(".config") / "git" / "config"),
                                ("GIT_CONFIG_GLOBAL", {**self.base, "GIT_CONFIG_GLOBAL": f"{_REL}global"},
                                 Path(f"{_REL}global"))):
            with self.subTest(file=label):
                tree = self.tree(label.replace(" ", "-"))
                (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                (tree / rel).write_text("[unclosed\n", encoding="utf-8")
                committed, user, out = self.runs("credential_hygiene", env, tree)
                self.assertEqual((committed, user), (2, 0), out)
                self.assertIn("cannot be read as git config", out)
        with self.subTest(file="readable"):
            tree = self.tree("readable")
            (tree / ".gitconfig").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
            self.assertEqual(self.runs("credential_hygiene", unset, tree)[:2], (0, 0))

    def test_git_config_includes_are_followed_into_the_commit(self):
        """GPT review of c96bda5, F2: a file a config file git reads includes is read as git reads it, and the
        commit's copy checked. The working tree's fragment is valid, the commit's is not. A valid copy the working
        tree holds otherwise fails closed where git reads it by a path into the checkout, not through ~/ (break test
        of 43b032e: git in the hook's checkout of the commit reads the working tree's there)."""
        frag = Path(f"{_REL}conf") / "frag"
        (self.user / frag).parent.mkdir()
        (self.user / frag).write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
        outside = self.tmp / "global-outside"
        local = ["git", "-C", str(self.user), "config"]
        cases = (("relative, from the checkout's .git/config", None, ["include.path", f"../{frag.as_posix()}"]),
                 ("absolute, from a global file outside the checkout", outside,
                  ["include.path", str(self.user / frag)]),
                 ("conditional", outside, [f"includeIf.gitdir:{self.tmp}/nowhere/.path", str(self.user / frag)]),
                 ("through ~/, the checkout under the gate", outside, ["include.path", f"~/{frag.as_posix()}"]))
        for n, (label, global_file, entry) in enumerate(cases):
            with self.subTest(include=label):
                if global_file is None:
                    subprocess.run([*local, *entry], env=self.base, check=True)
                    env = self.base
                else:
                    global_file.write_text("", encoding="utf-8")
                    subprocess.run(["git", "config", "--file", str(global_file), *entry], env=self.base, check=True)
                    env = {**self.base, "GIT_CONFIG_GLOBAL": str(global_file)}
                try:
                    tree = self.tree(f"include-{n}")
                    (tree / frag).parent.mkdir()
                    (tree / frag).write_text("[unclosed\n", encoding="utf-8")
                    committed, user, out = self.runs("credential_hygiene", env, tree)
                    self.assertEqual((committed, user), (2, 0), out)
                    self.assertIn("cannot be read as git config", out)
                    (tree / frag).write_text("[core]\n\tabbrev = 9\n", encoding="utf-8")
                    # git in the hook's checkout of the commit reads the working tree's fragment by a path into
                    # the checkout, so the commit's, held otherwise, fails closed; through ~/ (that checkout) it is
                    # the commit's git reads (break test of 43b032e, C68)
                    unseen = 0 if label.startswith("through ~/") else 2
                    self.assertEqual(self.runs("credential_hygiene", env, tree)[:2], (unseen, 0))
                    (tree / frag).write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
                    self.assertEqual(self.runs("credential_hygiene", env, tree)[:2], (0, 0))
                finally:
                    if global_file is None:
                        subprocess.run([*local, "--unset-all", entry[0]], env=self.base, check=True)
        subprocess.run([*local, "include.path", f"../{frag.as_posix()}"], env=self.base, check=True)
        for n, (label, make, expected) in enumerate((
                ("the commit's copy includes a broken one", lambda f: (
                    f.write_text("[include]\n\tpath = second\n", encoding="utf-8"),
                    (f.parent / "second").write_text("[unclosed\n", encoding="utf-8")), 2),
                ("the commit's copy includes itself", lambda f: f.write_text(
                    "[include]\n\tpath = frag\n", encoding="utf-8"), 2),
                ("the commit's copy includes a broken file outside the checkout", lambda f: (
                    (self.tmp / "outside-broken").write_text("[unclosed\n", encoding="utf-8"),
                    f.write_text(f"[include]\n\tpath = {(self.tmp / 'outside-broken').as_posix()}\n",
                                 encoding="utf-8")), 2),
                ("a directory in the commit", lambda f: f.mkdir(), 2),
                # break test of a03f4bb, H2: a link the commit holds is refused, before its target is read, where git
                # skipped one that leads nowhere: a checkout with core.symlinks=false holds it as a file of its
                # target's text, which git reads
                ("a link that leads nowhere", lambda f: os.symlink("nowhere", f), 2),
                ("a link to a valid file", lambda f: (
                    (f.parent / "valid").write_text("[core]\n\tabbrev = 9\n", encoding="utf-8"),
                    os.symlink("valid", f)), 2),
                ("not in the commit", lambda f: None, 0))):
            with self.subTest(commit=label):
                tree = self.tree(f"nested-{n}")
                (tree / frag).parent.mkdir()
                make(tree / frag)
                committed, user, out = self.runs("credential_hygiene", self.base, tree)
                self.assertEqual((committed, user), (expected, 0), out)

    def test_the_system_file_is_read_as_git_reads_GIT_CONFIG_NOSYSTEM(self):
        """GPT review of c96bda5, F3: git reads GIT_CONFIG_NOSYSTEM as a boolean ("0" and "false" are false),
        so the system file it names inside the checkout is read in the commit unless that is true."""
        system = Path(f"{_REL}conf") / "system"
        (self.user / system).parent.mkdir()
        (self.user / system).write_text("[core]\n\tabbrev = 12\n", encoding="utf-8")
        for value, committed_exit, user_exit in ((None, 2, 0), ("0", 2, 0), ("false", 2, 0), ("", 2, 0),
                                                 ("1", 0, 0), ("true", 0, 0), ("bogus", 2, 2)):
            with self.subTest(GIT_CONFIG_NOSYSTEM=value):
                env = {**self.base, "GIT_CONFIG_SYSTEM": system.as_posix()}
                if value is not None:
                    env["GIT_CONFIG_NOSYSTEM"] = value
                tree = self.tree(f"nosystem-{value}")
                (tree / system).parent.mkdir()
                (tree / system).write_text("[unclosed\n", encoding="utf-8")
                committed, user, out = self.runs("credential_hygiene", env, tree)
                self.assertEqual((committed, user), (committed_exit, user_exit), out)

    def test_a_path_is_followed_through_the_links_the_commit_does_not_hold(self):
        """GPT review of c96bda5, F1: `link/../app` names the directory beside where a link leads. Break test of
        a03f4bb, H2: a link the commit holds is refused, even one the working tree holds alike (a checkout with
        core.symlinks=false holds it as a file of its target's text), and the checkout's own link is followed."""
        (self.user / f"{_REL}app").mkdir()                     # the working tree's: clean
        env = {**self.base, "FREEBUFF_APP_DB_DIR": f"{_REL}link/../{_REL}app"}
        tree = self.tree("links")
        (tree / "sub" / "deep").mkdir(parents=True)
        os.symlink(Path("sub") / "deep", tree / f"{_REL}link")
        (self.user / "sub" / "deep").mkdir(parents=True)
        os.symlink(Path("sub") / "deep", self.user / f"{_REL}link")
        self.app_store(tree / "sub" / f"{_REL}app" / "projects" / "p1")
        (tree / f"{_REL}app").write_text("a file at the name taken without the link\n", encoding="utf-8")
        (self.user / "sub" / f"{_REL}app").mkdir()
        committed, user, out = self.runs("app_db_secrets", env, tree)
        if sys.platform == "win32":
            # Windows takes `..` by name before any lookup (GetFullPathNameW; user_checkout.locate(), Windows mode):
            # `link/../app` is `app` whatever `link` is, the file the commit holds there (the Windows CI job, 0941e90).
            # No link is followed to reach a name, so the cases below have nothing to show there.
            self.assertEqual((committed, user), (2, 0), out)
            self.assertIn("which in the commit is a file, not a directory", out)
            return
        self.assertEqual((committed, user), (2, 0), out)
        self.assertIn(f"{self.user / f'{_REL}link'} is a link in the commit", out)
        os.unlink(tree / f"{_REL}link")                 # the checkout's own link alone: followed, `..` after it
        committed, user, out = self.runs("app_db_secrets", env, tree)
        self.assertEqual((committed, user), (1, 0), out)
        self.assertIn(str(tree / "sub" / f"{_REL}app"), out)
        for n, (label, make, says) in enumerate((
                ("a link the commit holds, leading nowhere",
                 lambda t: os.symlink("nowhere", t / "sub" / f"{_REL}app"), "is a link in the commit"),
                ("a file", lambda t: (t / "sub" / f"{_REL}app").write_text("x\n", encoding="utf-8"),
                 "not a directory"))):
            with self.subTest(app_root=label):
                tree = self.tree(f"links-{n}")
                (tree / "sub" / "deep").mkdir(parents=True)
                make(tree)
                committed, user, out = self.runs("app_db_secrets", env, tree)
                self.assertEqual((committed, user), (2, 0), out)
                self.assertIn(says, out)

    def test_a_place_the_working_tree_cannot_reach_is_not_the_same_place(self):
        """GPT review of 21880ae, F2: GH_CONFIG_DIR=a/../gh, with `a` a directory in the commit and a file in the
        working tree. The stash-based hook's checkout reached the checkout's own gh/hosts.yml; the working tree's
        lookup fails (ENOTDIR), so the run on the user's checkout reads nothing there. The names compare equal,
        the places do not: the commit's run does not leave it to the other, and refuses."""
        env = {**self.base, "GH_CONFIG_DIR": f"{_REL}a/../{_REL}gh"}
        (self.user / f"{_REL}gh").mkdir()
        (self.user / f"{_REL}gh" / "hosts.yml").write_text("- not gh's layout\n", encoding="utf-8")
        (self.user / f"{_REL}a").write_text("a file in the working tree\n", encoding="utf-8")
        tree = self.tree("enotdir")
        (tree / f"{_REL}a").mkdir()
        committed, user, out = self.runs("credential_hygiene", env, tree)
        if sys.platform == "win32":
            # Windows takes `..` by name before any lookup (GetFullPathNameW): `a/../gh` is `gh` whatever `a` is, so the
            # two places are one, and the run on the user's checkout judges it (the Windows CI job, 0941e90).
            self.assertEqual((committed, user), (0, 2), out)
            self.assertIn("unrecognized hosts.yml structure", out)
        else:
            self.assertEqual((committed, user), (2, 0), out)
            self.assertIn("the commit leads", out)
        # `a` a directory in the working tree too: the same place, judged by the run on the user's checkout
        (self.user / f"{_REL}a").unlink()
        (self.user / f"{_REL}a").mkdir()
        committed, user, out = self.runs("credential_hygiene", env, tree)
        self.assertEqual((committed, user), (0, 2), out)
        self.assertIn("unrecognized hosts.yml structure", out)

    def test_a_store_below_an_unchanged_app_root_is_decided_on_its_own(self):
        """GPT review of 21880ae, F3: the default app root is the checkout's own directory, which the commit does
        not change, and a store in it is a link to a file the commit holds, staged with a token and clean in the
        working tree. The commit changes that store, so the commit's run scans it, whatever the root."""
        data = Path(f"{_REL}data") / "app.db"
        for n, tracked_config in enumerate((False, True)):
            with self.subTest(config_dir_in_the_commit=tracked_config):
                root = self.user / ".config" / "freebuff-desktop"
                (root / "projects" / "p1").mkdir(parents=True)
                os.symlink(Path("..", "..", "..", "..") / data, root / "projects" / "p1" / "desktop-v2.db")
                (self.user / data).parent.mkdir(exist_ok=True)
                (self.user / data).write_bytes(b"nothing here")        # the working tree's copy: clean
                tree = self.tree(f"linked-store-{n}")
                (tree / data).parent.mkdir()
                (tree / data).write_bytes(b"prefix " + _piece("gh", "p_", "Zq7" * 12).encode() + b" suffix")
                if tracked_config:                                     # .config is the commit's, the root not
                    (tree / ".config").mkdir()
                    (tree / ".config" / "other").write_text("x\n", encoding="utf-8")
                    (self.user / ".config" / "other").write_text("x\n", encoding="utf-8")
                try:
                    committed, user, out = self.runs("app_db_secrets", self.base, tree)
                    self.assertEqual((committed, user), (1, 0), out)
                    self.assertIn(str(tree / data), out)
                    (tree / data).write_bytes(b"nothing here")         # staged as the working tree has it
                    self.assertEqual(self.runs("app_db_secrets", self.base, tree)[:2], (0, 0))
                finally:
                    shutil.rmtree(self.user / ".config")

    def test_a_store_the_run_on_the_users_checkout_does_not_read_is_read_in_the_commit(self):
        """GPT review of 25a0222, F1: a store the commit does not change was left to the run on the user's
        checkout, which reads one app root. USERPROFILE names <checkout>/profile, whose app root the working tree
        has (no store), so that run reads it alone. The commit holds `profile` as a file, which makes the default
        <checkout>/.config/freebuff-desktop the first directory in the commit, and the checkout's own store there
        was read by neither run. Where that run reads it (no profile root), it is left to that run."""
        env = {**self.base, "USERPROFILE": f"{_REL}profile"}
        (self.user / f"{_REL}profile" / ".config" / "freebuff-desktop").mkdir(parents=True)
        root = self.user / ".config" / "freebuff-desktop"
        self.app_store(root / "projects" / "p1")
        tree = self.tree("profile-file")
        (tree / f"{_REL}profile").write_text("not a directory\n", encoding="utf-8")
        committed, user, out = self.runs("app_db_secrets", env, tree)
        self.assertEqual((committed, user), (1, 0), out)
        self.assertIn(f"{root / 'projects' / 'p1' / 'desktop-v2.db'} (not the commit's", out)
        shutil.rmtree(self.user / f"{_REL}profile")
        committed, user, out = self.runs("app_db_secrets", env, tree)
        self.assertEqual((committed, user), (0, 1), out)

    # The gate's toolchain, and nothing changed in the user's checkout --------------------

    def test_programs_are_found_as_for_every_other_check(self):
        # The shim is a POSIX script named `git`. Windows starts only an executable by that name (git.exe), which a
        # test cannot write: there the precondition below fails (the Windows CI job, 0941e90).
        if sys.platform == "win32":
            self.skipTest("a shell script named git: Windows starts only git.exe by that name")
        marker = self.tmp / "ran-the-checkouts-git"
        shim = self.user / f"{_REL}bin" / "git"
        shim.parent.mkdir()
        shim.write_text(f"#!/bin/sh\necho ran >> '{marker}'\nexit 3\n", encoding="utf-8")
        shim.chmod(0o755)
        env = {**self.base, "PATH": os.pathsep.join([f"{_REL}bin", self.base["PATH"]])}
        done = self.run_check("credential_hygiene", env)
        self.assertEqual((done.returncode, marker.exists()), (0, False), done.stdout + done.stderr)
        # from the user's checkout (round 9's placement), PATH's relative entry finds its git
        there = self.run_from("credential_hygiene", env, cwd=self.user, home=self.user)
        self.assertEqual((there.returncode, marker.exists()), (2, True),
                         "precondition: the relative entry names the checkout's git there\n" + there.stderr)

    def test_nothing_is_loaded_from_or_changed_in_the_users_checkout(self):
        # Python's start reads a user site directory (usercustomize) and a relative PYTHONPATH entry (an empty one is
        # the working directory). The user site is under HOME, on Windows under APPDATA (else the profile's), and
        # under PYTHONUSERBASE wherever that is set: the Windows CI job (0941e90) planted these modules in the
        # runner's own profile, where every later Python start ran them. Both name the user's checkout here, for the
        # run that must load them, and the planting stops unless the directory is inside the scratch.
        here = {"HOME": str(self.user), "APPDATA": str(self.user)}
        base = {k: v for k, v in self.base.items() if k != "PYTHONUSERBASE"}
        site = subprocess.run([sys.executable, "-c", "import site; print(site.getusersitepackages())"],
                              env={**base, **here}, capture_output=True, text=True, check=True).stdout.strip()
        self.assertTrue(Path(site).resolve().is_relative_to(self.user),
                        f"precondition: the user site directory {site} is in the scratch checkout")
        marker = self.tmp / "loaded"
        for where in (Path(site), self.user / f"{_REL}py"):
            where.mkdir(parents=True, exist_ok=True)
            for module in ("usercustomize", "json", "re"):
                (where / f"{module}.py").write_text(
                    f"open({str(marker)!r}, 'a').write({str(where)!r} + '\\n')\nraise SystemExit(99)\n",
                    encoding="utf-8")
        (self.user / "private").write_text("mode 600\n", encoding="utf-8")
        (self.user / "private").chmod(0o600)
        (self.user / "link").symlink_to("private")
        env = {**base, "PYTHONPATH": os.pathsep.join([f"{_REL}py", ""])}
        there = self.run_from("credential_hygiene", {**env, **here}, cwd=self.user, home=self.user)
        self.assertTrue(marker.exists(), "precondition: started in the checkout with HOME (and APPDATA) set to it, "
                        "Python loads its planted modules\n" + there.stdout + there.stderr)
        marker.unlink()
        before = _snapshot(self.user)
        for name in gate.HOME_CHECKS:
            for run in ("committed", "user"):
                with self.subTest(check=name, run=run):
                    done = self.run_check(name, env, run=run)
                    self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(_snapshot(self.user), before, "nothing in the user's checkout changed")

    def test_adopt(self):
        spec = importlib.util.spec_from_file_location("user_checkout", TOOLS / "user_checkout.py")
        uc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(uc)
        # GPT review of a0790ed, F2: joined as strings, so a trailing slash or a last `.` stays (Path drops both, and
        # the filesystem takes either to require a directory). Joined with the platform's separator, as
        # os.path.join() joins: `\\` on Windows (the Windows CI job, 0941e90).
        given = {"HOME": "/caller-home", "A": os.path.join("rel", "x"), "B": str(self.tmp), "C": "",
                 "E": "rel/x/", "F": "rel/x/.", "G": "./rel//x", "H": "../up/x/"}
        with mock.patch.dict(os.environ, given):
            os.environ.pop("D", None)
            uc.adopt(self.user, ("A", "B", "C", "D", "E", "F", "G", "H"))
            self.assertEqual({k: os.environ.get(k) for k in ("HOME", "A", "B", "C", "D", "E", "F", "G", "H")},
                             {"HOME": str(self.user), "A": str(self.user / "rel" / "x"), "B": str(self.tmp),
                              "C": "", "D": None, "E": f"{self.user}{os.sep}rel/x/",
                              "F": f"{self.user}{os.sep}rel/x/.", "G": f"{self.user}{os.sep}./rel//x",
                              "H": f"{self.user}{os.sep}../up/x/"})
        (self.tmp / "a-file").write_text("", encoding="utf-8")
        for bad in (Path("relative"), self.tmp / "missing", self.tmp / "a-file"):
            with self.subTest(checkout=str(bad)), mock.patch.dict(os.environ, given):
                with self.assertRaises(ValueError):
                    uc.adopt(bad, ("A",))
                self.assertEqual((os.environ["HOME"], os.environ["A"]), ("/caller-home", given["A"]),
                                 "nothing changed")


@unittest.skipIf(sys.platform == "win32", "the gate's checks run on Linux and macOS; the Windows job runs "
                 "this file for git isolation")
class CalibrationPackRoots(unittest.TestCase):
    """check_calibration_evidence as the gate runs it with a local-state checkout: relative
    pack roots in HOLDSHORT_CALIBRATION_PACK_ROOTS are taken from the user's checkout, as when
    the stash-based hook ran it there. On a copy of a real evidence folder whose pack is in no
    root of the repository, with a manifest in an ignored pack root of the user's checkout."""

    EVIDENCE = gate.REPO_ROOT / "docs" / "evidence" / "2026-11-30" / "claude-code-calibration-10"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)], check=False))
        self.user = self.tmp / "user"
        self.user.mkdir()
        self.folder = self.tmp / "evidence" / self.EVIDENCE.name
        shutil.copytree(self.EVIDENCE, self.folder)
        for path in (self.folder, self.folder / "protocol.json"):   # a read-only checkout's copy is read-only too
            path.chmod(path.stat().st_mode | stat.S_IWUSR)
        self.protocol = json.loads((self.folder / "protocol.json").read_text(encoding="utf-8"))
        pack = self.protocol["subject_pack"]
        self.kit_manifest = (gate.REPO_ROOT / "tools" / "calibration" / "subject-pack" / pack["kind"]
                             / pack["pack"] / "manifest.json")
        pack["pack"] = f"{_REL}pack"   # in no root of the repository, nor at the protocol's revision
        self.manifest = self.user / f"{_REL}packs" / pack["kind"] / pack["pack"] / "manifest.json"
        self.manifest.parent.mkdir(parents=True)
        self.env = {**os.environ, "HOLDSHORT_CALIBRATION_PACK_ROOTS": f"{_REL}packs"}

    def check(self, revision, plain=False):
        self.protocol["revision"] = revision
        (self.folder / "protocol.json").write_text(json.dumps(self.protocol, indent=2) + "\n", encoding="utf-8")
        (cmd,) = [c for n, c in gate.commands(self.user) if n.startswith("check_calibration_evidence")]
        self.assertEqual(cmd[-2:], ["--user-checkout", str(self.user)])
        cmd = cmd[:-2] if plain else cmd
        done = subprocess.run([*cmd, str(self.folder)], cwd=gate.REPO_ROOT, env=gate.check_env(self.env),
                              capture_output=True, text=True, timeout=300)
        return done.returncode, [ln for ln in done.stdout.splitlines() if ln.startswith("FAIL")]

    def test_a_manifest_that_does_not_match_fails_as_under_the_old_hook(self):
        revision = self.protocol["revision"]
        have = subprocess.run(["git", "-C", str(gate.REPO_ROOT), "cat-file", "-e", f"{revision}^{{commit}}"],
                              capture_output=True, env=gate.check_env())
        if have.returncode != 0:
            self.skipTest("this checkout does not hold the protocol's revision (a shallow clone)")
        self.manifest.write_text('{"pack": "another"}\n', encoding="utf-8")
        code, fails = self.check(revision)
        self.assertEqual(code, 1, fails)
        self.assertTrue(any("exists, and neither the copy here" in ln for ln in fails), fails)
        self.assertEqual(self.check(revision, plain=True), (0, []),
                         "precondition: from the gate's checkout the relative root names nothing")

    def test_a_manifest_that_matches_is_read_as_under_the_old_hook(self):
        shutil.copyfile(self.kit_manifest, self.manifest)
        unreadable = "0" * 40   # without a copy here, the check cannot read the pack's links: a FAIL
        self.assertEqual(self.check(unreadable), (0, []))
        code, fails = self.check(unreadable, plain=True)
        self.assertEqual(code, 1, "precondition: from the gate's checkout no copy is found")
        self.assertTrue(any("no copy of the pack's manifest here" in ln for ln in fails), fails)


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


class Locate(unittest.TestCase):
    """tools/user_checkout.py locate(): a path as the filesystem resolves it in the user's checkout with the
    commit in it, the stash-based hook's view (GPT review of c96bda5, F1). The commit's entries come from the
    committed tree, a link the commit holds refused wherever the lookup meets it, before its target is read (break
    test of a03f4bb, H2: a checkout with core.symlinks=false holds it as a file of its target's text); `..` comes
    after the links before it; the checkout is entered by any name for it; an entry the commit lacks is the
    checkout's own (untracked, ignored, its .git), and a link of the checkout's own is followed."""

    def refused(self, found, link):
        """`found` is the refusal of the link the commit holds at `link`, its target unread."""
        self.assertEqual((found.state, found.holder, found.used_commit), ("error", "commit", True))
        self.assertTrue(found.error.startswith(self.uc.NOT_MODELED), found.error)
        self.assertIn(f"{self.user / link} is a link in the commit", found.error)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.user, self.commit = self.tmp / "user", self.tmp / "commit"
        self.user.mkdir()
        self.commit.mkdir()
        spec = importlib.util.spec_from_file_location("user_checkout_under_test", TOOLS / "user_checkout.py")
        self.uc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.uc)

    def at(self, rel):
        return self.uc.locate(self.user / rel, self.user, self.commit)

    def test_dot_dot_follows_the_link_before_it(self):
        # GPT's case: `link` -> sub/deep, so `link/../target` is sub/target, not the checkout's target. Windows takes
        # `..` by name before the lookup (GPT review of 7133cc0, R20-F2): there `link/../target` is the commit's
        # `target`. The commit's link is refused, whatever the working tree's (break test of a03f4bb, H2); the
        # checkout's own is followed.
        for root in (self.commit, self.user):
            (root / "sub" / "deep").mkdir(parents=True)
            (root / "elsewhere").mkdir()
        (self.commit / "sub" / "target").mkdir()        # a directory in the commit
        (self.commit / "target").write_text("a file\n", encoding="utf-8")
        os.symlink(Path("sub") / "deep", self.commit / "link")
        os.symlink("elsewhere", self.user / "link")      # the working tree's link differs
        found = self.at(Path("link") / ".." / "target")
        self.assertEqual(self.at("target").path, self.commit / "target")
        if sys.platform == "win32":
            self.assertEqual((found.state, found.path, found.holder, found.kind),
                             ("present", self.commit / "target", "commit", "file"))
            self.assertEqual(self.at(Path("link") / "..").path, self.commit)
            return
        self.refused(found, "link")
        self.refused(self.at(Path("link") / ".."), "link")
        os.unlink(self.commit / "link")
        os.unlink(self.user / "link")
        os.symlink(Path("sub") / "deep", self.user / "link")      # the checkout's own: the commit holds none
        found = self.at(Path("link") / ".." / "target")
        self.assertEqual((found.state, found.path, found.holder, found.kind),
                         ("present", self.commit / "sub" / "target", "commit", "dir"))
        self.assertEqual(self.at(Path("link") / "..").path, self.commit / "sub")

    def test_the_checkout_is_entered_by_any_name_and_left_by_dot_dot(self):
        (self.commit / "x").write_text("the commit's\n", encoding="utf-8")
        os.symlink(self.user, self.tmp / "alias")
        for name in (self.user / "x", self.tmp / "alias" / "x", self.user / ".." / "user" / "x",
                     self.tmp / "alias" / ".." / "user" / "x"):
            with self.subTest(name=str(name)):
                self.assertEqual(self.uc.locate(name, self.user, self.commit).path, self.commit / "x")
        # the checkout itself named through a link (macOS: /var/... for /private/var/...): a lookup reaches
        # its directory by the link's target, and enters it there
        for name in (self.tmp / "alias" / "x", self.user / "x"):
            with self.subTest(checkout=str(self.tmp / "alias"), name=str(name)):
                found = self.uc.locate(name, self.tmp / "alias", self.commit)
                self.assertEqual((found.path, found.holder), (self.commit / "x", "commit"))
        (self.tmp / "outside").mkdir()
        os.symlink(Path("..") / "outside", self.user / "up")           # the checkout's own leads out of it
        out = self.at("up")
        self.assertEqual((out.state, out.path, out.holder), ("present", self.tmp / "outside", "machine"))
        self.assertIsNone(self.uc.committed(self.user / "up", self.user, self.commit),
                          "the commit holds no such link: the run on the user's checkout reads it")
        os.symlink(Path("..") / "outside", self.commit / "up")         # the commit's, the same: refused (H2)
        self.refused(self.at("up"), "up")
        self.assertIsNotNone(self.uc.committed(self.user / "up", self.user, self.commit),
                             "a link the commit holds is refused even where the working tree holds it alike")
        os.symlink(self.user / "sub", self.user / "absolute")          # an absolute link back into the checkout
        (self.commit / "sub").mkdir()
        (self.commit / "sub" / "y").write_text("y\n", encoding="utf-8")
        self.assertEqual(self.at(Path("absolute") / "y").path, self.commit / "sub" / "y")
        os.symlink(self.user / "sub", self.commit / "absolute")
        self.refused(self.at(Path("absolute") / "y"), "absolute")

    def test_what_the_commit_lacks_is_the_checkout_s_own(self):
        (self.user / "ignored").mkdir()
        (self.user / "ignored" / "f").write_text("untracked\n", encoding="utf-8")
        own = self.at(Path("ignored") / "f")
        self.assertEqual((own.path, own.holder, own.used_commit), (self.user / "ignored" / "f", "checkout", False))
        self.assertIsNone(self.uc.committed(self.user / "ignored" / "f", self.user, self.commit))
        # an untracked link of the checkout's, into what the commit holds: the commit's copy is read
        (self.commit / "tracked").mkdir()
        (self.commit / "tracked" / "g").write_text("the commit's\n", encoding="utf-8")
        os.symlink("tracked", self.user / "untracked-link")
        self.assertEqual(self.at(Path("untracked-link") / "g").path, self.commit / "tracked" / "g")
        # .git is always the checkout's (the committed tree's own .git is its worktree file)
        (self.user / ".git").mkdir()
        (self.user / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.commit / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        self.assertEqual(self.at(Path(".git") / "config").path, self.user / ".git" / "config")
        same = self.uc.locate(self.user / ".git" / "config", self.user, self.user)   # the checkout as the tree
        self.assertEqual((same.holder, same.used_commit), ("checkout", False))
        self.assertEqual(self.at(Path(".git") / ".." / "tracked" / "g").path, self.commit / "tracked" / "g")
        # a directory the commit holds, which the working tree replaced by a link: nothing of the link's
        (self.commit / "d").mkdir()
        (self.tmp / "away").mkdir()
        (self.tmp / "away" / "h").write_text("h\n", encoding="utf-8")
        os.symlink(self.tmp / "away", self.user / "d")
        self.assertEqual(self.at(Path("d") / "h").state, "missing")

    def test_absent_dangling_wrong_type_and_loops_are_told_apart(self):
        # the checkout's own links, which are followed; the commit's are refused (break test of a03f4bb, H2), and a
        # last one is still listed, unfollowed, as a link
        (self.commit / "file").write_text("f\n", encoding="utf-8")
        for holder in (self.user, self.commit):
            os.symlink("nowhere", holder / "dangling")
            os.symlink("loop-b", holder / "loop-a")
            os.symlink("loop-a", holder / "loop-b")
            os.symlink("nowhere", holder / "dangling-dir")
            for rel, state in (("absent", "missing"), (Path("file") / "x", "missing"), ("dangling", "dangling"),
                               (Path("dangling-dir") / "x", "missing"), ("loop-a", "error"), ("file", "present")):
                with self.subTest(holder=holder.name, rel=str(rel)):
                    found = self.at(rel)
                    if holder == self.commit and str(rel) not in ("absent", "file", str(Path("file") / "x")):
                        self.refused(found, Path(rel).parts[0])
                    else:
                        self.assertEqual(found.state, state)
            unfollowed = self.uc.locate(self.user / "dangling", self.user, self.commit, follow=False)
            self.assertEqual((unfollowed.state, unfollowed.kind), ("present", "link"))
        self.assertEqual(self.uc.locate(self.user / "dangling", self.user, self.commit, follow=False).path,
                         self.commit / "dangling")
        os.unlink(self.commit / "dangling")
        self.assertEqual(self.at("dangling").path, self.user / "dangling")

    @unittest.skipIf(sys.platform == "win32", "the links are POSIX links")
    def test_a_trailing_slash_or_a_last_dot_requires_a_directory(self):
        """GPT review of fe30970, F2: Path() drops a trailing slash and a last `.`, so a link to `plain/` or
        `plain/.`, with `plain` a file, was found as that file; the filesystem refuses both (ENOTDIR), and git
        skips such a config file. A directory passes either way. The same for a location given as a string. Each
        relative link is also looked up by the filesystem itself, in the checkout, which holds it beside a copy of
        what the commit holds. The links are the checkout's own: the commit's are refused, before their target is
        read (break test of a03f4bb, H2)."""
        for root in (self.commit, self.user):
            (root / "plain").write_text("not config\n", encoding="utf-8")
            (root / "dir").mkdir()
        for spelled in ("plain/", "dir"):
            with self.subTest(the_commit_s=spelled):
                os.symlink(spelled, self.commit / f"held-{spelled.strip('/')}")
                self.refused(self.at(f"held-{spelled.strip('/')}"), f"held-{spelled.strip('/')}")
        for n, target in enumerate(("plain/", "plain/.", "plain//", "dir/", "dir/.", "dir/./", "plain", "dir")):
            wants = "dir" if target.startswith("dir") else "file" if target == "plain" else None
            for spelled in (target, f"{self.user}/{target}"):
                with self.subTest(target=spelled):
                    link = self.user / f"link-{n}-{len(spelled)}"
                    os.symlink(spelled, link)
                    found = self.at(link.name)
                    if wants is None:
                        self.assertEqual(found.state, "dangling", "a last link that leads nowhere: git skips it")
                    else:
                        self.assertEqual((found.state, found.kind), ("present", wants))
                    if spelled == target:
                        self.assertEqual(os.path.exists(link), wants is not None, "the filesystem's own lookup")
        for rel, wants in (("plain/", None), ("plain/.", None), ("dir/", "dir"), ("dir/.", "dir"), ("plain", "file")):
            with self.subTest(location=rel):
                found = self.uc.locate(f"{self.user}/{rel}", self.user, self.commit)
                self.assertEqual(found.kind if found.state == "present" else None, wants)

    @unittest.skipIf(sys.platform == "win32", "Windows takes `..` by name before the lookup: `a/../x` is `x` there")
    def test_the_same_entry_needs_both_lookups_to_succeed(self):
        """GPT review of 21880ae, F2: `a/../x` with `a` a directory in the commit and a file in the working tree
        reaches the checkout's own `x` in the commit, while the working tree's lookup fails (ENOTDIR). A name
        comparison (os.path.realpath(), not strict) takes the two for the same entry; they are not: the run on
        the user's checkout reads nothing there, so the commit changes what is read."""
        (self.commit / "a").mkdir()
        (self.user / "a").write_text("a file in the working tree\n", encoding="utf-8")
        (self.user / "x").write_text("the checkout's own\n", encoding="utf-8")
        (self.user / "d").mkdir()
        (self.user / "d" / "k").write_text("k\n", encoding="utf-8")
        name = self.user / "a" / ".." / "x"
        found = self.at(Path("a") / ".." / "x")
        self.assertEqual((found.state, found.path, found.holder, found.used_commit),
                         ("present", self.user / "x", "checkout", True))
        self.assertEqual(os.path.realpath(name), os.path.realpath(self.user / "x"),
                         "precondition: the names compare equal")
        with self.assertRaises(NotADirectoryError):
            os.stat(name)
        self.assertTrue(self.uc.changes(name, found, self.user))
        self.assertIsNotNone(self.uc.committed(name, self.user, self.commit))
        folder = self.uc.locate(self.user / "a" / ".." / "d", self.user, self.commit)
        self.assertEqual(folder.below, ("d",))
        self.assertFalse(self.uc.same_place(self.user / "a" / ".." / "d", folder, self.user, self.commit))
        # the working tree has `a` as a directory too: both lookups end at the same entry
        (self.user / "a").unlink()
        (self.user / "a").mkdir()
        self.assertFalse(self.uc.changes(name, found, self.user))
        self.assertIsNone(self.uc.committed(name, self.user, self.commit))
        self.assertTrue(self.uc.same_place(self.user / "a" / ".." / "d", folder, self.user, self.commit))
        # a lookup that fails on both sides is not the same entry either
        os.symlink("loop", self.user / "loop")
        looped = self.uc.Location("present", self.user / "loop", "checkout", "file", True)
        self.assertTrue(self.uc.changes(self.user / "loop", looped, self.user))

    def test_a_lookup_not_modeled_counts_as_a_change(self):
        """GPT review of 0298984, R21-F1: a lookup locate() refuses as one it does not model (an "error" whose message
        begins with NOT_MODELED) counts as a change, with no entry of the commit on the way too: what lies past the
        refusal is not known, and a caller that took it for unchanged left it to the run on the user's checkout,
        which reads the working tree. Any other error with no entry of the commit on the way is the machine's, read
        by that run. The checkers' own runs: test_app_db_secrets A23, test_credential_hygiene C42."""
        where = self.user / "x"
        for used in (False, True):
            with self.subTest(used_commit=used):
                refused = self.uc.Location("error", where, "machine", used_commit=used,
                                           error=f"{self.uc.NOT_MODELED}: a refusal")
                self.assertTrue(self.uc.changes(where, refused, self.user))
                with mock.patch.object(self.uc, "locate", return_value=refused):
                    self.assertIs(self.uc.committed(where, self.user, self.commit), refused)
        machine = self.uc.Location("error", where, "machine", error=os.strerror(errno.EACCES))
        self.assertFalse(self.uc.changes(where, machine, self.user))

    def test_what_is_at_tells_nothing_from_something_unreadable(self):
        (self.user / "f").write_text("f\n", encoding="utf-8")
        os.symlink("nowhere", self.user / "dangling")
        os.symlink("loop", self.user / "loop")
        for rel, what in (("absent", "missing"), (Path("f") / "x", "missing"), ("f", "file"), (".", "dir"),
                          ("dangling", "a link that leads nowhere"), (Path("dangling") / "x", "missing")):
            with self.subTest(rel=str(rel)):
                self.assertEqual(self.uc.what_is_at(self.user / rel), what)
        # a loop is not absent, nor a link that leads nowhere, on every platform: it was not checked on Windows, on
        # an assumption no run had checked (GPT review of 0298984, R21-F3)
        self.assertTrue(self.uc.what_is_at(self.user / "loop").startswith("not readable ("))

    def test_nothing_below_a_directory_that_cannot_be_looked_up_is_unknown(self):
        """The Windows CI job on 4e857cb (C32): Windows reports a lookup that meets a link loop above the last
        component as nothing there (ENOENT or ENOTDIR), where POSIX reports ELOOP, so what_is_at() and the checks
        read what is below a loop as missing on Windows alone. A failed lookup is nothing there only where the
        nearest directory above whose own lookup does not fail so is there (unresolved()). Natively on every
        platform, with the failure as Windows gives it handed in; and what_is_at() with os.stat() and os.lstat()
        answering as Windows does below the loop."""
        os.symlink("loop", self.user / "loop")
        (self.user / "f").write_text("f\n", encoding="utf-8")
        os.symlink("nowhere", self.user / "dangling")
        gone = FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
        below = self.user / "loop" / "x"
        self.assertIsNotNone(self.uc.unresolved(below, gone), "below a loop: unknown")
        self.assertIsNotNone(self.uc.unresolved(self.user / "loop" / "y" / "x", gone), "further below: unknown")
        for there in (self.user / "absent" / "x", self.user / "absent" / "y" / "x", self.user / "dangling" / "x",
                      self.user / "x"):
            with self.subTest(nothing=str(there)):
                self.assertIsNone(self.uc.unresolved(there, gone))
        self.assertIsNone(self.uc.unresolved(self.user / "f" / "x", NotADirectoryError(errno.ENOTDIR, "x")))
        denied = PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        self.assertIs(self.uc.unresolved(self.user / "x", denied), denied, "another failure is its own answer")
        self.assertTrue(self.uc.what_is_at(below).startswith("not readable ("), self.uc.what_is_at(below))
        real_stat, real_lstat = os.stat, os.lstat

        def windows(real):
            def look(path, *args, **kwargs):
                if Path(os.fspath(path)).is_relative_to(self.user / "loop") and Path(os.fspath(path)) != self.user / "loop":
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), os.fspath(path))
                return real(path, *args, **kwargs)
            return look

        with mock.patch.object(os, "stat", windows(real_stat)), mock.patch.object(os, "lstat", windows(real_lstat)):
            self.assertTrue(self.uc.what_is_at(below).startswith("not readable ("), self.uc.what_is_at(below))
            self.assertEqual(self.uc.what_is_at(self.user / "absent" / "x"), "missing")

    def test_windows_paths_are_made_absolute_and_normal_by_name(self):
        """GPT review of 7133cc0, R20-F2: windows_full() takes a path as Windows takes it before the lookup, or refuses
        a form whose lookup is not modeled. Pure (ntpath), so it is checked on every platform."""
        full = self.uc.windows_full
        for raw, want in (("x", "C:\\co\\x"), ("a/../../x", "C:\\x"), ("a\\.\\b\\", "C:\\co\\a\\b"),
                          ("..\\..\\..", "C:\\"), ("D:\\a\\..\\b", "D:\\b"), ("D:/a//b", "D:\\a\\b"),
                          ("\\\\srv\\share\\a\\..\\b", "\\\\srv\\share\\b"), ("x\\...x", "C:\\co\\x\\...x"),
                          ("\u00e9\\..\\y", "C:\\co\\y")):
            with self.subTest(raw=raw):
                self.assertEqual(full(raw, "C:\\co"), want)
        for raw, want in (("\\\\?\\D:\\a\\b", "D:\\a\\b"), ("\\\\?\\UNC\\srv\\sh\\x", "\\\\srv\\sh\\x"),
                          ("..\\x", "C:\\x")):
            with self.subTest(target=raw):
                self.assertEqual(full(raw, "C:\\co", verbatim=True), want)
        refused = ["C:x", "C:", "\\x", "/x", "\\\\?\\D:\\a", "\\\\.\\pipe\\p", "//?/D:/a", "a\\b.", "a\\b ", "a\\...",
                   "a\\NUL", "a\\nul.txt", "a\\COM1", "a\\lpt\u00b9", "a\\con .x", "a\\b:c", "a\\b?c", "a\\b<c",
                   "a\\b\x01", "\\\\srv", "\\\\srv\\"]
        for raw in refused:
            with self.subTest(refused=raw), self.assertRaises(self.uc.NotModeled) as said:
                full(raw, "C:\\co")
            self.assertTrue(str(said.exception).startswith(self.uc.NOT_MODELED))
        for raw in ("\\\\?\\D:\\a\\..\\b", "\\\\?\\D:/a", "\\\\?\\Volume{0}\\a", "\\\\.\\D:\\a", "C:x"):
            with self.subTest(refused_target=raw), self.assertRaises(self.uc.NotModeled):
                full(raw, "C:\\co", verbatim=True)

    def test_with_nothing_committed_a_lookup_ends_where_the_filesystem_s_own_does(self):
        """GPT review of 7133cc0, R20-F2: locate() walked a path as POSIX does on every platform, while Windows takes
        `..` by name before the lookup: there `ln-rel/../g` (ln-rel a link to a/b) is the checkout's g, not a/g, and
        locate() could end at another entry than Windows opens. With nothing committed (an empty tree), the
        stash-based hook's checkout is the checkout itself, so a lookup must end where the filesystem's own does, on
        each platform: at the same entry (device and inode), at nothing (missing, or a link that leads nowhere), or
        at an error. Where locate() refuses a Windows form it does not model (NOT_MODELED), it is listed, and the
        list is asserted: none is taken for nothing there. Windows runs this in CI (git-isolation-windows and
        pre-commit-hook-windows), with junctions."""
        user, tmp, windows = self.user, self.tmp, sys.platform == "win32"
        (user / "a" / "b").mkdir(parents=True)
        (user / "f").write_text("f\n", encoding="utf-8")
        (user / "a" / "g").write_text("g\n", encoding="utf-8")
        (tmp / "outside").mkdir()
        (tmp / "outside" / "o").write_text("o\n", encoding="utf-8")
        links = {"ln-rel": (os.path.join("a", "b"), True), "ln-up": (os.path.join("..", "outside"), True),
                 "ln-abs": (str(user / "a"), True), "ln-dot": (os.path.join("a", "..", "f"), False),
                 "ln-chain": (os.path.join("ln-rel", "..", "f"), False),
                 "ln-chain2": (os.path.join("ln-rel", "..", "g"), False), "dangling": ("nowhere", False),
                 "ln-file-sep": ("f" + os.sep, False)}
        for name, (target, is_dir) in links.items():
            os.symlink(target, user / name, target_is_directory=is_dir)
        rels = ["f", "a/../f", "a\\..\\f", "ln-rel/../f", "ln-rel/../g", "ln-rel/g", "ln-chain", "ln-chain2", "ln-dot",
                "ln-up/o", "ln-abs/g", "ln-abs/../f", "dangling", "dangling/x", "a/", "a/.", "f/", "f/.", "nowhere/..",
                "f/x", "a/b/../../f", "ln-file-sep", ".", "a/b/..", "ln-rel/..", "ln-up/../user/f"]
        names = [*rels, *(f"{user}/{rel}" for rel in rels), f"{tmp}/outside/o", f"{tmp}/outside/../user/f"]
        refusable = {"f/", "f/.", "ln-file-sep"}         # a trailing separator or `.` after a file (Windows)
        if windows:
            import _winapi
            _winapi.CreateJunction(str(user), str(tmp / "junc"))         # outside the checkout, into it
            _winapi.CreateJunction(str(user / "a"), str(user / "jn"))    # in the checkout
            names += [f"{tmp}\\junc\\f", f"{tmp}\\junc\\..\\outside\\o", f"{tmp}\\junc\\jn\\g", "jn\\g", "jn"]
            names += [f"{user}\\{rel.replace('/', chr(92))}" for rel in rels]
            refusable |= {"jn\\g", "jn", f"{tmp}\\junc\\jn\\g"}

        def outcome(path):
            try:
                st = os.stat(path)
            except OSError as e:
                return ("absent",) if e.errno in (errno.ENOENT, errno.ENOTDIR) else ("error",)
            return ("present", st.st_dev, st.st_ino)

        def shown(name):    # a name below the checkout as the relative one, `/` its separator
            for prefix in (f"{user}/", f"{user}\\"):
                if name.startswith(prefix):
                    name = name[len(prefix):]
            return name.replace("\\", "/")

        refused = set()
        for name in names:
            with self.subTest(name=name):
                found = self.uc.locate(name, user, self.commit)
                if found.state == "error" and found.error.startswith(self.uc.NOT_MODELED):
                    refused.add(shown(name))
                    continue
                if found.state == "present":
                    at = user.joinpath(*found.below) if found.below is not None else found.path
                    st = os.stat(at)
                    got = ("present", st.st_dev, st.st_ino)
                else:
                    got = ("absent",) if found.state in ("missing", "dangling") else ("error",)
                self.assertEqual(got, outcome(self.uc.raw_path(name, user)), found)
        self.assertEqual(refused, {shown(n) for n in refusable} if windows else set(), "the lookups refused as not modeled")

    def test_a_directory_lists_the_commit_s_entries_and_the_checkout_s_own(self):
        for root, names in ((self.commit, ("tracked", "both")), (self.user, ("both", "untracked"))):
            (root / "dir").mkdir()
            for n in names:
                (root / "dir" / n).write_text(n + "\n", encoding="utf-8")
        self.assertEqual(self.uc.listing(self.user / "dir", self.user, self.commit), ["both", "tracked", "untracked"])
        (self.commit / "dir" / "sub").mkdir()
        (self.commit / "dir" / "sub" / "desktop-v2.db").write_text("x\n", encoding="utf-8")
        os.symlink("sub", self.commit / "dir" / "not-descended")
        self.assertEqual(self.uc.files_below(self.user / "dir", self.user, self.commit, "desktop-v2.*"),
                         [self.user / "dir" / "sub" / "desktop-v2.db"])

    def test_a_listing_that_cannot_be_made_is_never_empty(self):
        """Discovery completeness (GPT's invariant on 21880ae): a directory whose lookup fails raises; Path.rglob()
        passes over it, and what is below it would go unread. On every platform: Windows has link loops too, and
        the test was skipped there whole, the absent directory and the link below with the loop, on an assumption
        no run had checked (GPT review of 0298984, R21-F3). Directories this user may not list:
        test_a_listing_this_user_may_not_make_is_never_empty."""
        os.symlink("loop", self.user / "loop")
        with self.assertRaises(OSError):
            self.uc.listing(self.user / "loop", self.user, self.commit)
        with self.assertRaises(OSError):
            self.uc.files_below(self.user / "loop", self.user, self.commit, "desktop-v2.*")
        self.assertEqual(self.uc.listing(self.user / "absent", self.user, self.commit), [], "nothing there: empty")
        # a link below is not descended, as Path.rglob() does not descend it, so a loop there is no error
        self.assertEqual(self.uc.files_below(self.user, self.user, self.commit, "desktop-v2.*"), [])

    @unittest.skipIf(sys.platform == "win32", "Windows has no POSIX permission bits: os.chmod() sets only the "
                                              "read-only flag, and a directory stays listable")
    def test_a_listing_this_user_may_not_make_is_never_empty(self):
        """Discovery completeness (GPT's invariant on 21880ae): a directory that cannot be listed, or an entry below
        it that cannot be looked up, so cannot be told a directory or not, raises."""
        if os.geteuid() == 0:
            self.skipTest("root reads every directory: CI's non-root steps run this")
        (self.user / "locked" / "sub").mkdir(parents=True)
        (self.user / "locked" / "sub" / "desktop-v2.db").write_text("x\n", encoding="utf-8")
        try:
            for mode in (0o000, 0o444):     # unreadable; readable but its entries cannot be looked up
                with self.subTest(mode=oct(mode)):
                    os.chmod(self.user / "locked", mode)
                    with self.assertRaises(OSError):
                        self.uc.files_below(self.user / "locked", self.user, self.commit, "desktop-v2.*")
        finally:
            os.chmod(self.user / "locked", 0o755)
        self.assertEqual(self.uc.files_below(self.user / "locked", self.user, self.commit, "desktop-v2.*"),
                         [self.user / "locked" / "sub" / "desktop-v2.db"])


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
