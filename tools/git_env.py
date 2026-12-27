"""Keep the developer's own git config, and the caller's repository, out of the gate and its tests.

Seven things would otherwise reach a test's git processes:

* Config given on a git command line. `git -c name=value <command>` puts the setting in
  GIT_CONFIG_PARAMETERS (newer Git can also use GIT_CONFIG_COUNT with GIT_CONFIG_KEY_<n>
  and GIT_CONFIG_VALUE_<n>). Every process that command starts inherits it, a pre-commit
  hook included, and it overrides even the config files a test points git at. `-c
  user.name=...` replaced the name tools/test_install_hooks.py checks, and `-c
  commit.gpgsign=true` made the test repositories' commits ask for a signing key.
* Personal config: ~/.gitconfig and $XDG_CONFIG_HOME/git/config, or the file
  GIT_CONFIG_GLOBAL names in their place. isolate_git_config() points GIT_CONFIG_GLOBAL at
  an empty file, so a test reads neither, under the pre-commit hook or run on its own.
  isolated_env() keeps personal config: the gate's other checks may read it
  (tools/check_credential_hygiene.py inspects the user's config on purpose). They read an
  XDG_CONFIG_HOME or GIT_CONFIG_GLOBAL the caller set. Under the hook HOME is the gate's
  worktree; the checks that read the user's home (tools/run_regression.py HOME_CHECKS),
  given the user's checkout (--user-checkout), take it as their home inside the check, and
  USERPROFILE instead where it is set (Windows), so there tools/check_credential_hygiene.py
  reads the user's real ~/.gitconfig. System config (/etc/gitconfig, or Git for Windows'
  own) is read under the hook too, so it is kept.
* The caller's repository: the variables that point git at a repository or a part of one
  (`git rev-parse --local-env-vars`, less the command-line config above): GIT_DIR,
  GIT_COMMON_DIR, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY, GIT_CONFIG and the rest. With
  GIT_COMMON_DIR or GIT_CONFIG naming the user's repository, a test's `git config` in its own
  scratch repository wrote the user's config. The pre-commit hook clears them before the
  gate; a gate or test started by hand with one set would still follow it.
* Replacement objects: refs/replace in the user's repository makes git read one object in
  another's place, in a checkout and in history alike, and CI never fetches them. Both
  functions set GIT_NO_REPLACE_OBJECTS=1 (what `git --no-replace-objects` sets), whatever
  the caller had, as the pre-commit hook does.
* An attribute source: GIT_ATTR_SOURCE (Git 2.41 and later; what `git --attr-source` sets)
  makes git read .gitattributes from the tree it names, not from the working tree or the
  index, so a check's or a test's checkout, diff or `check-attr` follows the caller's tree.
  Both functions drop it, as the pre-commit hook clears it (GPT review of 7133cc0, R20-F6:
  a gate or test started by hand kept it).
* A file system monitor: core.fsmonitor, from any config file or a command line, names a
  program git runs, or (`true`, on macOS and Windows) a daemon git starts and leaves running,
  for the worktree of each git that reads an index. Under the pre-commit hook a check or a test
  runs in the hook's temporary worktree of the user's repository, so the user's setting ran
  there (break test of 08f6ac5, H5). In place of the caller's command-line config, both
  functions give git the setting `git -c core.fsmonitor=` gives: an empty value, which
  turns the monitor off. It is in GIT_CONFIG_PARAMETERS, in git's older form ('name=value'),
  which every Git reads, after every config file; a check's or a test's own `git -c` comes
  after it.
* Automatic maintenance: after a commit, a merge or a fetch git starts `git maintenance run
  --auto`, which newer Git (2.56 in CI) leaves running in the background. It holds
  objects/maintenance.lock in a repository whose files a test compares: test_check_provenance
  failed on it in CI. Both functions turn it off with maintenance.auto=false and gc.auto=0,
  beside core.fsmonitor. That does not reach a git whose test drops GIT_CONFIG_PARAMETERS, nor
  the receiving side of a push: there the test puts NO_MAINTENANCE in the config file it names.

tools/run_regression.py runs each check with isolated_env(). Each test that starts git
calls isolate_git_config() when it loads, so it sees the config it would see under the hook
when run on its own too. tools/test_run_regression.py checks that every
such test does. A test that sets GIT_CONFIG_GLOBAL in a child's environment still gets the
file it names.

GIT_CONFIG_GLOBAL points at an empty file this module creates, not at /dev/null: a file
path works the same on every platform, as the tests that already isolate themselves show
on Windows, so nothing rests on how Git for Windows reads /dev/null.
"""
from __future__ import annotations

import atexit
import os
import re
import tempfile

COMMAND_LINE_CONFIG = re.compile(r"GIT_CONFIG_(PARAMETERS|COUNT|KEY_\d+|VALUE_\d+)")
# `git rev-parse --local-env-vars` less GIT_CONFIG_PARAMETERS and GIT_CONFIG_COUNT, for
# every Git the gate supports; tools/test_run_regression.py checks that the Git it runs
# with lists no other (CI runs it on Git 2.34 too). The pre-commit hook asks git itself.
REPOSITORY_LOCATION = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_DIR",
    "GIT_GRAFT_FILE", "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
    "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
    "GIT_INTERNAL_SUPER_PREFIX",  # listed by Git up to 2.39 (environment.c local_repo_env)
})


NO_REPLACE_OBJECTS = "GIT_NO_REPLACE_OBJECTS"
ATTRIBUTE_SOURCE = "GIT_ATTR_SOURCE"
# The command-line config every git of the gate gets in place of the caller's: no file system monitor and no
# automatic maintenance.
CONFIG_PARAMETERS = "GIT_CONFIG_PARAMETERS"
GATE_CONFIG = "'core.fsmonitor=' 'maintenance.auto=false' 'gc.auto=0'"
# The same for maintenance as a config file, for a test whose git gets no GIT_CONFIG_PARAMETERS.
NO_MAINTENANCE = "[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n"


def _callers(name: str) -> bool:
    return (bool(COMMAND_LINE_CONFIG.fullmatch(name)) or name in REPOSITORY_LOCATION
            or name == ATTRIBUTE_SOURCE)


def isolated_env(environ=None) -> dict:
    """A copy of `environ` (default os.environ) without the caller's command-line git config,
    without the variables that point git at a repository and without an attribute source, in
    which git applies no replacement object and runs no file system monitor or automatic maintenance."""
    environ = os.environ if environ is None else environ
    env = {k: v for k, v in environ.items() if not _callers(k)}
    env[NO_REPLACE_OBJECTS] = "1"
    env[CONFIG_PARAMETERS] = GATE_CONFIG
    return env


def isolate_git_config() -> None:
    """Make this process's git children read neither the caller's command-line config nor
    personal config, nor attributes from a tree the caller names, run no file system monitor
    or automatic maintenance, and find their repositories themselves."""
    for name in [k for k in os.environ if _callers(k)]:
        del os.environ[name]
    os.environ[NO_REPLACE_OBJECTS] = "1"
    os.environ[CONFIG_PARAMETERS] = GATE_CONFIG
    os.environ["GIT_CONFIG_GLOBAL"] = _empty_config()


_EMPTY_CONFIG: str | None = None


def _empty_config() -> str:
    """An empty config file, made once per process and removed when it exits."""
    global _EMPTY_CONFIG
    if _EMPTY_CONFIG is None or not os.path.exists(_EMPTY_CONFIG):
        fd, path = tempfile.mkstemp(prefix="holdshort-empty-gitconfig-")
        os.close(fd)
        atexit.register(_remove, path)
        _EMPTY_CONFIG = path
    return _EMPTY_CONFIG


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
