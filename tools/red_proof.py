#!/usr/bin/env python3
"""Show that a regression test fails without its fix and passes with it, for a pull request's description.

    python tools/red_proof.py --test tools/test_x.py::Case.test_y --assert 'self.assertEqual(rows, 3)' --fix HEAD

It takes the test file of the fix, puts that same file on the older commit (--old, by default the fix's first parent),
runs the one test on each commit, and prints a short report with both full commit hashes and no local path.

RUN IT ONLY ON COMMITS OF YOUR OWN REPOSITORY. It runs the code of both commits as you, with your access to files and
the network. The clean environment below keeps keys out of the tests' way; it is not a sandbox.

What counts as proof (exit 0, "PROVEN"):
- on the older commit the test runs and fails at the intended assertion: an AssertionError (Node: ERR_ASSERTION) raised
  by the line --assert names, in the test file, while the test itself runs, and unittest (or node --test) reports no
  other failure of the run;
- on the fix the same test, byte for byte, passes, as unittest (or node --test) reports it.
Exit 2, "INCONCLUSIVE", where one of these holds. On either commit: the test is missing, is there twice, was skipped or
marked as an expected failure or a todo; an import failed; the test runner reported an error that is no failed
assertion; an assertion failed in a set-up, a tear-down, a clean-up or a hook, or in code that cannot be told from one,
also if it is the intended one; the time limit passed; the run ended without a result, or with an exit code that does
not fit it. For Python also: the test did not run once from its start to its end (a coroutine that nobody awaits does
not run); its class does not define it in one def, so that its own code cannot be told from what is around it; a thread
failed, or an assertion in a callback or a __del__, as far as Python tells of it (see the end).
On the older commit: another assertion failed, or one in the code under test. Also a usage error.
Exit 1, "NOT PROVEN", otherwise: the test passes on the older commit, or fails at an assertion on the fix.
130 or 128+n: stopped by a signal; nothing is proven.
Where output is lost (its reader is gone, the disk is full), the exit code is 2, also if it is only stderr's and the
report on stdout is whole. A stderr closed from the start loses nothing that was asked for: the verdict stays.

--test   <file>::<test>. Python (.py): Class.test_method, or test_method where one class has it. Node (.js, .mjs,
         .cjs): the title of a test() or it(), exactly. A subtest, made with t.test(), cannot be named: name its outer test.
--assert text of the line on which the assertion begins. It must be on one line of the file (Python: of the test's own
         body, if it is there); --line says which where it is on several.
--with   another file of the fix the test needs on the older commit (a helper, a fixture); may be repeated. The report
         names each one, so that a reviewer sees what else was put there. Never name the fixed code itself. A helper that
         only the fix has, and that is not named here, is missing on the older commit; a test that runs it as a program
         can then fail at its own assertion, and that counts as proof. The tool cannot tell such a helper from the fix:
         read the failure and the list of the fix's other files, which it prints on stderr.

How it is kept apart from your checkout. The commits are read from the repository's objects, never from the working
tree, so an uncommitted change plays no part, unless a test reaches your checkout by another way: a virtual environment
with an editable install of the repository imports it. Each run gets a repository of its own in a temporary folder, with
its own HEAD and index, which borrows the objects (what `git clone --shared` makes, without copying your refs). `git
worktree add` would write into your .git. All of it is removed at the end, also after an error, Ctrl-C or a SIGTERM. It can stay
after a SIGKILL, after several signals within milliseconds, and where a test left a mount or another user's files in it,
or folders nested too deep to delete; a message names it then, if the tool still can. A file system mounted in it is left
alone where /proc/self/mountinfo tells of it (Linux); elsewhere its files are deleted too, as far as your rights go.

How the runs are kept clean. The environment is made anew: PATH (its absolute entries), the locale, the time zone and
what Windows needs to start a program; HOME and the temporary folder are inside the temporary folder. No other variable
of yours is passed on. tools/host_execution.py runs each test with a time limit (--timeout) and ends the whole process
tree at the limit, and whatever the test left running after it. A Python test reads an empty stdin; node --test gives a
test file one that never ends.

How the result is read. A test can print anything, so its output is never read for the result: a runner in this file
(unittest), or a reporter given to `node --test`, writes the result objects to a file. A test that writes that file on
purpose can still cheat: this guards against mistakes, not against the author of the test.

Details that may hold local paths go to stderr.

What it does not do. Each commit is run once, so a flaky test can still be "proven". Nothing is installed in the
copies: a test that needs node_modules, or a file git does not track, cannot be proven. A Python test file is loaded as a
file, not as part of a package, so one with `from . import x` cannot be loaded. An assertion inside a helper counts when
the helper is in the test file (name the helper's line), not when it is in another file. A subTest() block counts when it
is in the test method itself.

In Node, an assertion counts when it fails in the test's own synchronous or awaited code. One that fails in a timer or in
a callback that node calls later, and reaches the test by done() or by a promise, is inconclusive: node's stack does not
tell it from a hook. Await assert.rejects() in the test; where it is only returned, the stack does not hold its line.

A failure in background work that the test runner does not report is outside the promise. For Python, some of it makes
the run inconclusive all the same, where Python tells of it before it ends: an error of any kind but SystemExit in a
thread of the threading module, and a failed assertion in a callback that Python itself calls (of weakref or atexit, say)
or in a __del__. Any other error in such a callback or a __del__ is only printed, as Python does, and does not refuse a
proof. Not seen at all: an asyncio callback or a task nobody awaits (asyncio only logs its error), a result of a thread
pool that nobody reads, a process, a daemon thread that fails too late, an object that Python frees last.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

PROVEN, NOT_PROVEN, INCONCLUSIVE = 0, 1, 2
NODE_FILES = (".js", ".mjs", ".cjs")
DEFAULT_TIMEOUT = 600.0
STOPS = [getattr(signal, n) for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)]
# What a run's environment keeps of the caller's: nothing here holds a key. The rest is dropped, not filtered by name.
KEPT = ("LANG", "LANGUAGE", "LC_ALL", "LC_ADDRESS", "LC_COLLATE", "LC_CTYPE", "LC_IDENTIFICATION", "LC_MEASUREMENT",
        "LC_MESSAGES", "LC_MONETARY", "LC_NAME", "LC_NUMERIC", "LC_PAPER", "LC_TELEPHONE", "LC_TIME", "TZ", "SYSTEMROOT",
        "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT")

# Given to `node --test`: one JSON line per event, written to the result file.
NODE_REPORTER = r"""
const stack = (error) => {
  const text = String(error?.stack ?? '');
  const message = String(error?.message ?? '');
  const at = message ? text.indexOf(message) : -1;       // a message can hold lines that look like frames
  return at >= 0 ? text.slice(at + message.length) : text;
};
const frames = (error) => {
  return stack(error).split('\n').map((l) => /^\s+at (?:.*\()?((?:file|node):.*?|\/.*?|[A-Za-z]:\\.*?):(\d+):\d+\)?$/.exec(l))
    .filter(Boolean).map((m) => [m[1], Number(m[2])]).filter(([f]) => !f.startsWith('node:'));
};
// what of node's runner called the code that failed: Test for a test's own function, TestHook or Suite otherwise. An
// assertion in a hook made with t.before() is reported as the test's own failure, and only this tells the two apart
const caller = (error) => /^\s+at (?:async )?(\w+)\.(?:run|runInAsyncScope) \(node:/m.exec(stack(error))?.[1] ?? null;
export default async function* (source) {
  yield JSON.stringify({ node: process.version }) + '\n';
  for await (const { type, data } of source) {
    if (!['test:start', 'test:pass', 'test:fail'].includes(type)) continue;
    const e = data.details?.error;
    const cause = e?.cause;
    yield JSON.stringify({
      type, name: data.name, nesting: data.nesting, suite: data.details?.type === 'suite',
      skip: data.skip !== undefined && data.skip !== false, todo: data.todo !== undefined && data.todo !== false,
      failure: e?.failureType ?? null, code: cause?.code ?? null, frames: frames(cause), caller: caller(cause), text: String(cause?.stack ?? cause ?? e ?? ''),
    }) + '\n';
  }
  yield JSON.stringify({ end: true }) + '\n';
}
"""


class Refused(Exception):
    """The question cannot be put: a usage error, a commit or file that is not there. `why` holds no local path."""

    def __init__(self, why: str, detail: str = ""):
        super().__init__(why)
        self.why, self.detail = why, detail


class Stopped(BaseException):
    """A signal asked the tool to stop. Not an Exception, so that host_execution takes it as it takes Ctrl-C."""

    def __init__(self, signum: int):
        self.signum = signum


class NotWritten(Exception):
    """stdout did not take the report. Not an OSError: it is no fault of a file or of git, and asks for no second report."""


_lost: list = []        # the output streams that took no more


def _drop(stream) -> None:
    """`stream` took no more: what is still written to it goes nowhere, and the exit code says so (_command)."""
    _lost.append(stream)
    os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())


def _report(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError as e:
        raise NotWritten(str(e)) from None


def _tell(text: str) -> None:
    """On stderr. Where that is lost, everything else goes on as it would."""
    try:
        print(text, file=sys.stderr, flush=True)
    except OSError:
        _drop(sys.stderr)


# ---------------------------------------------------------------------------------------------------------------------
# git: the commits and files, from the objects only
# ---------------------------------------------------------------------------------------------------------------------
def _git_env() -> dict:
    import git_env
    env = git_env.isolated_env()
    # no personal config, no fetch of a missing object, no lock on the user's index
    env.update(GIT_CONFIG_GLOBAL=git_env._empty_config(), GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return env


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    # files as committed, on Windows too, and links as links, as CI's checkout makes them
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=" + os.devnull, *args], cwd=cwd,
                          env=_git_env(), capture_output=True, stdin=subprocess.DEVNULL)


def _ask(cwd: Path, *args: str) -> str | None:
    p = _git(cwd, *args)
    return os.fsdecode(p.stdout).rstrip("\n") if p.returncode == 0 else None


def _commit(repo: Path, name: str, what: str) -> str:
    full = None if name.startswith("-") else _ask(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}")
    if full and _git(repo, "cat-file", "-e", full + "^{tree}").returncode == 0:
        return full
    if _ask(repo, "rev-parse", "--is-shallow-repository") == "true":
        raise Refused(f"{what} is not in this clone, whose history is shallow; fetch it first (git fetch --unshallow)")
    raise Refused(f"{what} is not a commit of this repository")


def _blob(repo: Path, commit: str, path: str, option: str) -> bytes:
    p = PurePosixPath(path)
    if not path or p.is_absolute() or ".." in p.parts or str(p) != path or "\\" in path:
        raise Refused(f"{option} takes a path from the top of the repository, with '/': {ascii(path)}")
    listed = _git(repo, "ls-tree", "-z", "--full-tree", commit, "--", ":(literal)" + path).stdout
    mode = listed.split(b" ", 1)[0] if listed.count(b"\0") == 1 else b""
    if mode not in (b"100644", b"100755"):
        raise Refused(f"{option}: {ascii(path)} is not a file of the fix's commit (uncommitted files are not read)")
    p = _git(repo, "cat-file", "blob", f"{commit}:{path}")
    if p.returncode:
        raise Refused(f"{option}: {ascii(path)} cannot be read from the fix's commit", os.fsdecode(p.stderr))
    return p.stdout


def _copy(repo: Path, commit: str, into: Path) -> None:
    """A repository of its own at `into`, on `commit`, that borrows `repo`'s objects."""
    objects = _ask(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    shallow = _ask(repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    kind = _ask(repo, "rev-parse", "--show-object-format")
    into.mkdir()
    made = _git(into, "init", "--quiet", "--template=", f"--object-format={kind}")
    if made.returncode or not objects:
        raise Refused("the temporary copy could not be made", os.fsdecode(made.stderr))
    (into / ".git" / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (into / ".git" / "objects" / "info" / "alternates").write_bytes(os.fsencode(Path(objects).as_posix()) + b"\n")
    if shallow and os.path.isfile(shallow):       # so that git log in the copy ends where the history here ends
        shutil.copyfile(shallow, into / ".git" / "shallow")
    out = _git(into, "checkout", "--quiet", "--detach", commit)
    if out.returncode:
        raise Refused("a commit could not be checked out into the temporary copy", os.fsdecode(out.stderr))


# ---------------------------------------------------------------------------------------------------------------------
# the intended assertion
# ---------------------------------------------------------------------------------------------------------------------
def _python_test(source: bytes, name: str) -> tuple[str, ast.AST | None]:
    """(Class.method, its definition or None where only a base class or code makes it)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        raise Refused("the test file is not valid Python") from None
    parts = name.split(".")
    if len(parts) > 2 or not all(p.isidentifier() for p in parts):
        raise Refused("--test: a Python test is Class.test_method, or test_method")
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and (len(parts) == 1 or n.name == parts[0])]

    def methods(node):              # also inside an `if` of the class, not those inside another function or class
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield child
            elif not isinstance(child, (ast.ClassDef, ast.Lambda)):
                yield from methods(child)
    found = [(c.name, f) for c in classes for f in methods(c) if f.name == parts[-1]]
    if len(found) > 1:
        raise Refused("--test: more than one test of that name is in the file; name one, as Class.test_method")
    if found:
        return f"{found[0][0]}.{parts[-1]}", found[0][1]
    if len(parts) == 2:
        return name, None       # inherited, or made by code: the run says whether it is there
    raise Refused("--test: no test of that name is in the test file")


def _assertion(source: bytes, text: str, line: int | None, python: bool, test) -> tuple[int, int, str]:
    """(first line, last line, the first line's text) of the one statement --assert names."""
    lines = source.decode("utf-8", "replace").split("\n")
    if not text.strip():
        raise Refused("--assert is empty")
    hits = [n for n, row in enumerate(lines, 1) if text.strip() in row]
    if python and test is not None:
        inside = [n for n in hits if test.lineno <= n <= test.end_lineno]
        hits = inside or hits       # else a helper of the test file
    if line is not None:
        hits = [n for n in hits if n == line]
    if len(hits) != 1:
        raise Refused("--assert: no such line in the test file" if not hits else
                      f"--assert is on lines {', '.join(map(str, hits))} of the test file; say which with --line")
    first = last = hits[0]
    if python:                      # a statement over several lines is reported at any one of them
        holds = [s for s in ast.walk(ast.parse(source)) if isinstance(s, (ast.Expr, ast.Assert, ast.Raise, ast.Return, ast.Assign))
                 and s.lineno <= first <= s.end_lineno]
        if holds:
            inner = max(holds, key=lambda s: s.lineno)
            first, last = inner.lineno, inner.end_lineno
    return first, last, lines[hits[0] - 1].strip()


# ---------------------------------------------------------------------------------------------------------------------
# the Python runner: this file run again, inside the clean environment
# ---------------------------------------------------------------------------------------------------------------------
def _run_python_test(file: str, name: str, result_file: str) -> int:
    """Run one unittest test of `file` and write what happened as JSON. The working directory is the copy's top."""
    import atexit
    import contextlib
    import functools
    import importlib.util
    import inspect
    import threading
    import traceback
    import unittest

    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)        # a test that reads stdin does not wait for the caller's
    process = os.getpid()
    package = os.path.dirname(unittest.__file__) + os.sep
    events: list[dict] = []

    def failure(kind: str, err, end=os._exit) -> None:
        if "end" in out:                # the result is told, and Python may be half taken apart: the exit code says it
            end(1)
        cls, value, tb = err
        frames = list(traceback.walk_tb(tb))
        codes = [f.f_code for f, _ in frames if not f.f_code.co_filename.startswith(package)]
        events.append({"kind": kind, "assertion": issubclass(cls, AssertionError),
                       # the test's own code is among the callers, and watched() called it, or it caught the failure
                       # itself, in a subTest() block, so that nothing but unittest comes before it
                       "in_test": body in codes and (codes[0] == body or any(c in callers for c in codes)),
                       "frames": [[f.f_code.co_filename, n] for f, n in frames],
                       "text": "".join(traceback.format_exception(cls, value, tb))})

    class Record(unittest.TestResult):
        def addFailure(self, test, err):
            super().addFailure(test, err)
            failure("failure", err)

        def addError(self, test, err):
            super().addError(test, err)
            failure("error", err)

        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err is not None:
                failure("failure" if issubclass(err[0], test.failureException) else "error", err)

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            events.append({"kind": "skip", "text": str(reason)})

        def addExpectedFailure(self, test, err):
            super().addExpectedFailure(test, err)
            events.append({"kind": "expected-failure"})

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            events.append({"kind": "expected-failure"})

    out: dict = {"ran": 0, "entered": 0, "started": False, "ended": 0, "events": events}
    body = None     # the code of the test method itself, without its decorators
    callers = []    # the code of what watched() made

    def body_of(cls, method: str):
        """The code that the source of `cls`, or of the base class that defines `method`, holds for it; None where that is
        not one def there. Compiled anew, it equals the code that runs."""
        owner = next(c for c in cls.__mro__ if method in vars(c))
        try:
            path = inspect.getfile(owner)
            codes = [compile(Path(path).read_bytes(), path, "exec", dont_inherit=True)]
        except (OSError, TypeError, SyntaxError, ValueError):
            return None
        for part in [p for p in owner.__qualname__.split(".") if p != "<locals>"] + [method]:
            codes = [c for code in codes for c in code.co_consts if inspect.iscode(c) and c.co_name == part]
        return codes[0] if len(codes) == 1 else None

    def started(frame, event, _):
        if event == "call" and frame.f_code == body:
            out["started"] = True
            sys.setprofile(None)

    @contextlib.contextmanager
    def running():
        out["entered"] += 1
        sys.setprofile(started)         # only until the test's own code starts: a decorator can leave it out
        try:
            yield
        finally:
            sys.setprofile(None)

    def watched(method):
        if inspect.iscoroutinefunction(method):
            @functools.wraps(method)
            async def run(*args, **kwargs):
                with running():
                    out["ended"] += await method(*args, **kwargs) is None
        else:
            @functools.wraps(method)
            def run(*args, **kwargs):
                with running():
                    # a coroutine or a generator that comes back never ran, and unittest passes it
                    out["ended"] += method(*args, **kwargs) is None
        callers.append(run.__code__)
        return run

    def tell():
        if os.getpid() == process:      # not a child that the test forked
            out["end"] = True
            Path(result_file).write_text(json.dumps(out), encoding="utf-8")
    atexit.register(tell)               # Python joins the threads first, and what the test registers later runs earlier

    def thread_failed(args):
        if args.exc_type is not SystemExit:
            failure("thread", (args.exc_type, args.exc_value, args.exc_traceback))
    threading.excepthook = thread_failed

    def unraisable(args):               # an assertion in a callback or a __del__, whose error Python only prints
        if issubclass(args.exc_type, AssertionError):
            thread_failed(args)
        else:
            sys.__unraisablehook__(args)
    sys.unraisablehook = unraisable
    path = os.path.abspath(file)
    # as `python <file>` finds its neighbours, and as `python -m unittest` finds the packages at the top
    sys.path[:0] = [os.path.dirname(path), os.getcwd()]
    sys.argv = [path]
    try:
        spec = importlib.util.spec_from_file_location(Path(path).stem, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    except BaseException:           # a SystemExit too: a file that ends on import holds no test
        out["load"] = traceback.format_exc()
    else:
        cls, method = name.split(".")
        cls = getattr(module, cls, None)
        if not (isinstance(cls, type) and issubclass(cls, unittest.TestCase) and callable(getattr(cls, method, None))):
            out["missing"] = True
        else:
            record = Record()
            body = body_of(cls, method)
            out["known"] = body is not None
            try:
                test = cls(method)
                setattr(test, method, watched(getattr(test, method)))
            except Exception:       # a class that does not let itself be made or changed: nothing can be said of its test
                out["load"] = traceback.format_exc()
            else:
                unittest.TestSuite([unittest.TestSuite([test])]).run(record)
                out["ran"] = record.testsRun
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# one run, and what it shows
# ---------------------------------------------------------------------------------------------------------------------
class Shown:
    """What one commit showed: "passes", "fails" (at the intended assertion), "fails-elsewhere" (another assertion) or
    "inconclusive"; `why` for the report, `detail` for stderr."""

    def __init__(self, state: str, why: str, detail: str = "", runner: str = ""):
        self.state, self.why, self.detail, self.runner = state, why, detail, runner


@contextlib.contextmanager
def _clean_process(env: dict, cwd: Path):
    """host_execution starts a command with this process's environment and folder: these, while it runs."""
    before, was = dict(os.environ), os.getcwd()
    try:
        os.environ.clear()
        os.environ.update(env)
        os.chdir(cwd)
        yield
    finally:
        os.environ.clear()              # first: going back can fail, and the environment is this process's again then too
        os.environ.update(before)
        os.chdir(was)


def _clean_env(home: Path, tmp: Path, empty: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in KEPT}
    env["PATH"] = os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p))
    env.update({k: str(home) for k in ("HOME", "USERPROFILE")}, **{k: str(tmp) for k in ("TMPDIR", "TMP", "TEMP")})
    env.update(GIT_CONFIG_GLOBAL=str(empty), PYTHONDONTWRITEBYTECODE="1")
    return env


def _same_file(name: str, path: Path) -> bool:
    if name.startswith("file:"):
        from urllib.parse import urlsplit
        from urllib.request import url2pathname
        name = url2pathname(urlsplit(name).path)
    return os.path.normcase(os.path.realpath(name)) == os.path.normcase(os.path.realpath(path))


def _judge(failures: list[dict], test_file: Path, span: tuple[int, int], runner: str) -> Shown:
    """`failures`, not empty: each must be an assertion of the intended line, raised while the test itself ran."""
    for f in failures:
        if not f["assertion"]:
            return Shown("inconclusive", "an error, not a failed assertion, was reported for the test or what is around it",
                         f["text"], runner)
    for f in failures:
        if not f["in_test"]:
            return Shown("inconclusive", "an assertion failed in a set-up, a tear-down, a clean-up or a hook, or in code "
                                         "that cannot be told from one (a decorator, a callback)", f["text"], runner)
    for f in failures:
        # the frame that raised it: in the test file. An assertion of the code under test, or of a helper elsewhere, is
        # not the one named, though the test's line that called it is
        at = f["frames"][0] if f["frames"] else None
        if at is None or not _same_file(at[0], test_file) or not span[0] <= at[1] <= span[1]:
            return Shown("fails-elsewhere", "it fails at another assertion than the intended one, or at one whose "
                                            "line the stack does not hold", f["text"], runner)
    return Shown("fails", "it fails at the intended assertion", failures[0]["text"], runner)


def _read_python(doc: dict, returncode: int | None, test_file: Path, span: tuple[int, int]) -> Shown:
    import unittest
    runner = "Python " + sys.version.split()[0]
    if "load" in doc:
        return Shown("inconclusive", "the test file could not be loaded (an import or set-up error)", doc["load"], runner)
    if returncode != 0:
        return Shown("inconclusive", f"the run ended with exit code {returncode} after its result", "", runner)
    if doc.get("missing"):
        return Shown("inconclusive", "the test is not in the test file's class", "", runner)
    kinds = {e["kind"] for e in doc["events"]}
    for kind, why in (("skip", "the test, or a part of it, was skipped"), ("expected-failure", "the test is marked as an expected failure"),
                      ("thread", "a thread or a callback of the test failed")):
        if kind in kinds:
            return Shown("inconclusive", why, "\n".join(e.get("text", "") for e in doc["events"]), runner)
    if not doc["known"]:
        return Shown("inconclusive", "the test's own code cannot be told: its class does not define it in one def", "", runner)
    package = os.path.dirname(os.path.realpath(unittest.__file__))
    failures = []
    for e in doc["events"]:
        # innermost first, without unittest's own frames: what is first then called the assertion, or is it
        frames = list(reversed(e["frames"]))
        while frames and os.path.dirname(os.path.realpath(frames[0][0])) == package:
            frames.pop(0)
        failures.append({**e, "frames": frames})
    if (doc["ran"], doc["entered"]) != (1, 1) and all(f["in_test"] for f in failures):
        return Shown("inconclusive", "the test did not run once", "", runner)
    if failures:
        return _judge(failures, test_file, span, runner)
    if not doc["started"] or doc["ended"] != 1:     # left out by a decorator, or its error swallowed by a run(), say
        return Shown("inconclusive", "the test did not run to its end, and no failure was reported", "", runner)
    return Shown("passes", "it passes", "", runner)


def _read_node(rows: list[dict], name: str, returncode: int | None, test_file: Path, span: tuple[int, int]) -> Shown:
    runner = "Node " + str(rows[0].get("node", "?")).lstrip("v")
    events = rows[1:-1]
    # the target's own events: from its start to its end, its subtests' between them
    ends = [i for i, e in enumerate(events) if e["type"] != "test:start" and e["name"] == name and not e["suite"]
            and not _is_file(e, test_file)]
    if len(ends) > 1:
        return Shown("inconclusive", "more than one test of that title ran", "", runner)
    failed = [e for e in events if e["type"] == "test:fail"]
    if not ends:
        return Shown("inconclusive", "the test did not run: no such title, its suite is skipped, or the file could not "
                     "be loaded. A subtest "
                     "(t.test) cannot be named; name its outer test",
                     "\n".join(e["text"] for e in failed), runner)
    end = events[ends[0]]
    start = next((i for i in range(ends[0], -1, -1) if events[i]["type"] == "test:start" and events[i]["name"] == name
                  and events[i]["nesting"] == end["nesting"]), None)
    if start is None:
        return Shown("inconclusive", "the run's result is not complete", "", runner)
    own = events[start:ends[0] + 1]
    mine = {id(e) for e in own}
    around = [e for e in events if e["suite"]]      # a skipped suite skips the test, too
    if any(e["skip"] or e["todo"] for e in own + around):
        return Shown("inconclusive", "the test, or a part of it, was skipped or is a todo", "", runner)
    real = [{"assertion": e["failure"] == "testCodeFailure" and e["code"] == "ERR_ASSERTION" and id(e) in mine,
             "in_test": e["caller"] == "Test", "frames": e["frames"], "text": e["text"]}
            for e in failed if e["failure"] != "subtestsFailed"]
    if real:
        if returncode != 1:         # what node --test ends with after a failed test
            return Shown("inconclusive", f"the run ended with exit code {returncode} after its result", "", runner)
        return _judge(real, test_file, span, runner)
    if failed or returncode != 0:
        return Shown("inconclusive", "the run failed outside the test", "\n".join(e["text"] for e in failed), runner)
    return Shown("passes", "it passes", "", runner)


def _is_file(event: dict, test_file: Path) -> bool:
    """node --test reports a file with no matching test, or one that fails to load, as a test named by its path."""
    return event["nesting"] == 0 and os.path.isabs(event["name"]) and _same_file(event["name"], test_file)


def _run(copy: Path, work: Path, test: str, name: str, span: tuple[int, int], timeout: float) -> Shown:
    import host_execution
    home, tmp, result, empty = (work / n for n in ("home", "tmp", "result", "gitconfig"))
    for folder in (home, tmp):
        folder.mkdir(parents=True)
    empty.write_bytes(b"")
    test_file = copy.joinpath(*test.split("/"))
    env = _clean_env(home, tmp, empty)
    if test.endswith(".py"):
        cmd = [sys.executable, "-I", "-B", os.path.abspath(__file__), "--run-python-test", test, name, str(result)]
    else:
        node = shutil.which("node", path=env["PATH"])
        if node is None:
            return Shown("inconclusive", "node is not on PATH")
        reporter = work / "reporter.mjs"
        reporter.write_text(NODE_REPORTER, encoding="utf-8")
        title = "".join("\\" + c if c in r"\^$.*+?()[]{}|/" else c for c in name)
        env["NODE_OPTIONS"] = "--stack-trace-limit=200"      # so that a stack reaches the runner's own frames (caller)
        cmd = [node, "--test", f"--test-name-pattern=/^{title}$/", f"--test-reporter={reporter.as_uri()}",
               f"--test-reporter-destination={result}", str(test_file)]
    try:
        with _clean_process(env, copy):
            ended = host_execution.run(cmd, timeout, cleanup_on_exit=True)
    except (OSError, host_execution.OutcomeUnknown) as e:
        return Shown("inconclusive", "the run could not be started, or its outcome is not known", str(e))
    said = f"{ended.stdout[-4000:]}\n{ended.stderr[-4000:]}"
    if ended.timed_out:
        return Shown("inconclusive", f"the time limit of {timeout:g} s passed", f"{ended.cleanup_summary()}\n{said}")
    if ended.exit_cleanup == host_execution.FAILED:
        _tell(f"red_proof: note: {ended.exit_cleanup_summary()}")
    try:
        text = result.read_text(encoding="utf-8")
        rows = [json.loads(text)] if test.endswith(".py") else [json.loads(row) for row in text.splitlines()]
    except (OSError, ValueError):
        rows = []
    if not rows or not rows[-1].get("end"):
        return Shown("inconclusive", "the run ended without a result", said)
    if test.endswith(".py"):
        return _read_python(rows[0], ended.returncode, test_file, span)
    return _read_node(rows, name, ended.returncode, test_file, span)


# ---------------------------------------------------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------------------------------------------------
def _remove(folder: Path) -> None:
    """The temporary folder and all in it, not cut short by another Ctrl-C or SIGTERM. What goes wrong here costs nothing
    but the folder, which is then named. Nothing outside it is changed: not the folder that holds it, not what a link in
    it leads to, and not a file system that a test mounted in it, where /proc/self/mountinfo tells of that (Linux)."""
    def again(function, path, _):       # Windows does not delete a read-only file
        with contextlib.suppress(OSError):
            if os.name == "nt" and not os.path.islink(path):
                os.chmod(path, stat.S_IRWXU)
                function(path)
    mounted = False
    with contextlib.suppress(OSError):  # the folder's name is random, and so in no other line
        mounted = os.fsencode(folder.name) in Path("/proc/self/mountinfo").read_bytes()
    before = {s: signal.signal(s, signal.SIG_IGN) for s in STOPS}
    try:
        inside = [] if mounted or os.name == "nt" or os.path.islink(folder) else [os.fspath(folder)]
        while inside:                   # from the top down, and into no link: a locked folder keeps its entries
            with contextlib.suppress(OSError):
                top = inside.pop()
                if os.lstat(top).st_mode & stat.S_IRWXU != stat.S_IRWXU:
                    os.chmod(top, stat.S_IRWXU)
                with os.scandir(top) as entries:
                    inside += [e.path for e in entries if e.is_dir(follow_symlinks=False)]
        if not mounted:
            with contextlib.suppress(RecursionError):       # up to Python 3.12, from about 1000 nested folders on
                shutil.rmtree(folder, **{"onexc" if sys.version_info >= (3, 12) else "onerror": again})
            if os.name != "nt" and os.path.isdir(folder) and not os.path.islink(folder):
                subprocess.run(["rm", "-rf", "--", str(folder)], stdin=subprocess.DEVNULL, capture_output=True)
    except Exception as e:
        _tell(f"red_proof: the removal of the temporary folder failed: {type(e).__name__}: {e}")
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)
    if os.path.lexists(folder):
        _tell(f"red_proof: the temporary folder {folder} could not be removed whole; "
              f"{'something is mounted in it: unmount that, then delete it' if mounted else 'delete it'}")


def prove(repo: Path, test: str, text: str, fix: str, old: str | None, extra: list[str], line: int | None,
          timeout: float) -> int:
    top = _ask(repo, "rev-parse", "--show-toplevel") or _ask(repo, "rev-parse", "--absolute-git-dir")
    if not top:
        raise Refused("this is not a git repository")
    repo = Path(top)
    file, sep, name = test.partition("::")
    if not sep or not name or not file.endswith((".py", *NODE_FILES)):
        raise Refused("--test takes <file>::<test>, a .py, .js, .mjs or .cjs file")
    if not name.isprintable():
        raise Refused("--test: a title with a line break or a control character cannot be named")
    fixed = _commit(repo, fix, "--fix")
    older = _commit(repo, old if old is not None else fixed + "^1", "--old" if old is not None else "the fix's first parent")
    if older == fixed:
        raise Refused("--old and --fix are the same commit")
    source = _blob(repo, fixed, file, "--test")
    laid = [(file, source)] + [(p, _blob(repo, fixed, p, "--with")) for p in dict.fromkeys(extra) if p != file]
    python, definition = file.endswith(".py"), None
    if python:
        name, definition = _python_test(source, name)
    first, last, shown_line = _assertion(source, text, line, python, definition)

    folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="red-proof-")))
    try:
        results = []
        for label, commit in (("old", older), ("fix", fixed)):
            work = folder / label
            work.mkdir()
            copy = work / "repo"
            _copy(repo, commit, copy)
            if commit != fixed:
                put = _git(copy, "checkout", "--quiet", fixed, "--", *(":(literal)" + p for p, _ in laid))
                if put.returncode:
                    raise Refused("the fix's test file could not be put on the older commit", os.fsdecode(put.stderr))
            for path, data in laid:     # .gitattributes, or a filter, could make the two differ
                if copy.joinpath(*path.split("/")).read_bytes() != data:
                    raise Refused(f"{ascii(path)} is not checked out as it was committed, so the two runs could differ")
            results.append(_run(copy, work, file, name, (first, last), timeout))
    finally:
        _remove(folder)

    before, after = results
    if "inconclusive" in (before.state, after.state) or before.state == "fails-elsewhere":
        code, verdict = INCONCLUSIVE, "INCONCLUSIVE"
    elif before.state == "fails" and after.state == "passes":
        code, verdict = PROVEN, "PROVEN: fails without the fix, passes with it"
    else:
        code, verdict = NOT_PROVEN, "NOT PROVEN"
    parent = " (the fix's first parent)" if _ask(repo, "rev-parse", fixed + "^1") == older else ""
    rows = [f"red proof: {verdict}",
            f"test:      {_line(file)}::{_line(name)}",
            f"assertion: line {first}: {_line(shown_line)}",
            f"without:   {older}{parent}: {before.why}",
            f"with:      {fixed}: {after.why}",
            *(f"{'test file' if i == 0 else 'also laid'}: {_line(p)} of the fix, sha256 {hashlib.sha256(d).hexdigest()}"
              for i, (p, d) in enumerate(laid)),
            f"run by:    {before.runner or after.runner or 'nothing'}, once on each commit"]
    _report("\n".join(rows))
    for label, shown in (("without the fix", before), ("with the fix", after)):
        if shown.detail:                # of a proof too: is it the failure that the fix is about?
            _tell(f"--- {label} (may hold local paths; not for the pull request)\n{shown.detail.rstrip()}")
    changed = _git(repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", older, fixed).stdout.split(b"\0")
    others = [n for n in map(os.fsdecode, changed) if n and n not in {p for p, _ in laid}]
    if others:
        _tell("\n".join(["--- the fix also changes these files, and the older commit was run without that:",
                         *("  " + _line(n) for n in others[:10]), *([f"  and {len(others) - 10} more"] if others[10:] else []),
                         "If one of them is only a helper or data of the test, name it with --with."]))
    return code


def _line(text: str) -> str:
    """`text` as one line of the report, on any console."""
    text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)
    encoding = getattr(sys.stdout, "encoding", None) or "ascii"
    return text.encode(encoding, "backslashreplace").decode(encoding)


def _seconds(text: str) -> float:
    value = float(text)
    if not (math.isfinite(value) and 0 < value <= 86400):
        raise ValueError(text)
    return value


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--run-python-test"]:
        return _run_python_test(*argv[1:])
    ap = _Parser(description="Show that a regression test fails without its fix and passes with it. It runs "
                             "the code of both commits as you: only for commits of your own repository.")
    ap.add_argument("--test", required=True, metavar="FILE::TEST", help="tools/test_x.py::Case.test_y, or x.test.mjs::title")
    ap.add_argument("--assert", dest="text", required=True, metavar="TEXT", help="text of the line the intended assertion begins on")
    ap.add_argument("--line", type=int, help="its line number, where the text is on several lines")
    ap.add_argument("--fix", required=True, metavar="COMMIT", help="the commit with the fix and the test")
    ap.add_argument("--old", metavar="COMMIT", help="the commit without the fix (default: the fix's first parent)")
    ap.add_argument("--with", dest="extra", action="append", default=[], metavar="FILE",
                    help="another file of the fix the test needs on the older commit; may be repeated")
    ap.add_argument("--timeout", type=_seconds, default=DEFAULT_TIMEOUT, help="seconds for each run (default 600)")
    ap.add_argument("--repo", type=Path, default=Path("."), help="the repository (default: this folder's)")
    args = ap.parse_args(argv)

    def stop(signum, _):
        raise Stopped(signum)
    before = {s: signal.signal(s, stop) for s in STOPS if s != signal.SIGINT and signal.getsignal(s) is not signal.SIG_IGN}
    try:
        return prove(args.repo, args.test, args.text, args.fix, args.old, args.extra, args.line, args.timeout)
    except Refused as e:
        _report(f"red proof: INCONCLUSIVE: {_line(e.why)}")
        if e.detail:
            _tell(e.detail.rstrip())
        return INCONCLUSIVE
    except OSError as e:
        _report("red proof: INCONCLUSIVE: a file, a folder or git could not be used")
        _tell(f"red_proof: {e}")
        return INCONCLUSIVE
    except KeyboardInterrupt:
        _tell("red_proof: stopped; nothing is proven")
        return 130
    except Stopped as e:
        _tell("red_proof: stopped; nothing is proven")
        return 128 + e.signum
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


class _Parser(argparse.ArgumentParser):
    def _print_message(self, message, file=None):
        """argparse's own drops an OSError from Python 3.11 on, so --help to a full disk ended with exit code 0."""
        if message and file is sys.stdout:
            _report(message.rstrip("\n"))
        elif message:
            _tell(message.rstrip("\n"))


def _command() -> int:
    """main(), and exit code 2 where output was lost: its reader is gone, or a disk is full. Python's own code would be 1,
    which is a verdict here, or 120."""
    shut = sys.stdout is None           # by the caller. Without a stderr, print() would write its text to stdout
    sys.stdout, sys.stderr = (stream or open(os.devnull, "w", encoding="utf-8") for stream in (sys.stdout, sys.stderr))
    try:
        code = main()
        if shut:
            raise NotWritten("stdout is closed")
    except SystemExit as e:             # argparse
        code = e.code if e.code or not shut else INCONCLUSIVE   # --help with no stdout
    except Exception as e:
        code = INCONCLUSIVE
        _tell(f"red_proof: the report is not complete: {type(e).__name__}: {e}")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except OSError:                 # and Python would flush it once more
            _drop(stream)
    return INCONCLUSIVE if _lost else code


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run-python-test"]:      # started with -I
        raise SystemExit(main())
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(_command())
