#!/usr/bin/env python3
"""Show that a regression test fails without its fix and passes with it, for a pull request's description.

    python tools/red_proof.py --test tools/test_x.py::Case.test_y --assert 'self.assertEqual(rows, 3)' --fix HEAD

It takes the test file of the fix, puts that same file on the older commit (--old, by default the fix's first parent),
runs the one test on each commit, and prints a short report with both full commit hashes and no local path.

RUN IT ONLY ON COMMITS OF YOUR OWN REPOSITORY. It runs the code of both commits as you, with your access to files and
the network. The clean environment below keeps keys out of the tests' way; it is not a sandbox.

What counts as proof (exit 0, "PROVEN"):
- on the older commit the test runs and fails at the intended assertion: an AssertionError (Node: ERR_ASSERTION) raised
  by the line --assert names, in the test file, while the test itself runs, and nothing else goes wrong;
- on the fix the same test, byte for byte, passes.
Exit 1, "NOT PROVEN": the test passes on the older commit, or fails at an assertion on the fix.
Exit 2, "INCONCLUSIVE": anything else, on either commit. The test is missing, is there twice, was skipped or marked as an
expected failure or a todo; an import failed; a set-up, a tear-down, a clean-up or a hook failed, also at the intended
assertion; another assertion failed, or one in the code under test; the test did not run once from its start to its end,
or gave back a coroutine or a generator that nobody ran; a thread of it failed; the time limit passed; the run ended
without a result, or with an exit code that does not fit it. Also a usage error.
130 or 128+n: stopped by a signal; the runs' processes and the copies are gone.

--test   <file>::<test>. Python (.py): Class.test_method, or test_method where one class has it. Node (.js, .mjs,
         .cjs): the title of a test() or it(), exactly.
--in     Node: the test is a subtest, made with t.test() in the test of this title; for a deeper one, name each, the
         outermost first. All of the outermost test runs, so another failure in it is inconclusive.
--assert text of the line on which the assertion begins. It must be on one line of the file (Python: of the test's own
         body, if it is there); --line says which where it is on several.
--with   another file of the fix the test needs on the older commit (a helper, a fixture); may be repeated. The report
         names each one, so that a reviewer sees what else was put there. Never name the fixed code itself.

How it is kept apart from your checkout. The commits are read from the repository's objects, never from the working
tree, so an uncommitted change plays no part. Each run gets a repository of its own in a temporary folder, with its own
HEAD and index, which borrows the objects (what `git clone --shared` makes, without copying your refs). `git worktree
add` would write into your .git. All of it is removed at the end, also after an error, Ctrl-C or a SIGTERM; only a
SIGKILL leaves it.

How the runs are kept clean. The environment is made anew: PATH (its absolute entries), the locale, the time zone and
what Windows needs to start a program; HOME and the temporary folder are inside the temporary folder. No other variable
of yours is passed on. tools/host_execution.py runs each test with a time limit (--timeout) and ends the whole process
tree at the limit, and whatever the test left running after it.

How the result is read. A test can print anything, so its output is never read for the result: a runner in this file
(unittest), or a reporter given to `node --test`, writes the result objects to a file. A test that writes that file on
purpose can still cheat: this guards against mistakes, not against the author of the test.

Details that may hold local paths go to stderr.

What it does not do. Each commit is run once, so a flaky test can still be "proven". Nothing is installed in the
copies: a test that needs node_modules, or a file git does not track, is inconclusive. An assertion inside a helper
counts when the helper is in the test file (name the helper's line), not when it is in another file. The same holds for
an assertion in a decorator of the test. In a subTest() block, the block has to be in the test method itself.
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
    import functools
    import importlib.util
    import inspect
    import threading
    import traceback
    import unittest

    process = os.getpid()
    events: list[dict] = []

    def failure(kind: str, err) -> None:
        cls, value, tb = err
        events.append({"kind": kind, "assertion": issubclass(cls, AssertionError),
                       "frames": [[f.f_code.co_filename, n, f.f_code.co_name] for f, n in traceback.walk_tb(tb)],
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

    out: dict = {"ran": 0, "entered": 0, "ended": 0, "events": events}

    def watched(method):
        """`method`, counted when it starts and when it ends without an error; its frame shows that the test was running."""
        def ended(value):
            if inspect.isawaitable(value) or inspect.isgenerator(value) or inspect.isasyncgen(value):
                events.append({"kind": "not-run"})      # its body never ran, and unittest calls that a pass
            out["ended"] += 1
            return value

        if inspect.iscoroutinefunction(method):
            @functools.wraps(method)
            async def red_proof_calls_the_test(*args, **kwargs):
                out["entered"] += 1
                return ended(await method(*args, **kwargs))
        else:
            @functools.wraps(method)
            def red_proof_calls_the_test(*args, **kwargs):
                out["entered"] += 1
                return ended(method(*args, **kwargs))
        return red_proof_calls_the_test

    def thread_failed(args):
        if args.exc_type is not SystemExit:
            failure("thread", (args.exc_type, args.exc_value, args.exc_traceback))
    threading.excepthook = thread_failed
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
            try:
                test = cls(method)
                setattr(test, method, watched(getattr(test, method)))
            except Exception:       # a class that does not let itself be made or changed: nothing can be said of its test
                out["load"] = traceback.format_exc()
            else:
                unittest.TestSuite([unittest.TestSuite([test])]).run(record)
                out["ran"] = record.testsRun
    if os.getpid() != process:      # a test that forked, and whose child came back here: the parent tells the result
        os._exit(1)
    out["end"] = True
    Path(result_file).write_text(json.dumps(out), encoding="utf-8")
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
            return Shown("inconclusive", "an error, not a failed assertion, ended the test, its set-up or its clean-up",
                         f["text"], runner)
    for f in failures:
        if not f["in_test"]:
            return Shown("inconclusive", "an assertion failed outside the test itself: in a set-up, a tear-down, a clean-up "
                                         "or a hook", f["text"], runner)
    for f in failures:
        # the frame that raised it: in the test file. An assertion of the code under test, or of a helper elsewhere, is
        # not the one named, though the test's line that called it is
        at = f["frames"][0] if f["frames"] else None
        if at is None or not _same_file(at[0], test_file) or not span[0] <= at[1] <= span[1]:
            return Shown("fails-elsewhere", "it fails at another assertion than the intended one", f["text"], runner)
    return Shown("fails", "it fails at the intended assertion", failures[0]["text"], runner)


def _read_python(doc: dict, returncode: int | None, test_file: Path, span: tuple[int, int], name: str,
                 lines: tuple[int, int] | None) -> Shown:
    """`lines`: where the test method stands in the test file, or None where a base class or code makes it."""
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
                      ("not-run", "the test gave back a coroutine or a generator, which nobody ran"),
                      ("thread", "a thread of the test failed")):
        if kind in kinds:
            return Shown("inconclusive", why, "\n".join(e.get("text", "") for e in doc["events"]), runner)
    package = os.path.dirname(os.path.realpath(unittest.__file__))
    method = name.rpartition(".")[2]

    def the_test(frame) -> bool:
        if lines is None:
            return False
        return frame[2] == method and lines[0] <= frame[1] <= lines[1] and _same_file(frame[0], test_file)

    def in_test(frames) -> bool:
        """Whether the test itself was running: this file's watched() is among the callers, or, for a subTest() block,
        whose failure is caught inside the test, the first frame but unittest's is the test method."""
        own = [f for f in frames if os.path.dirname(os.path.realpath(f[0])) != package]
        if not own:
            return False
        if any(f[2] == "red_proof_calls_the_test" and _same_file(f[0], Path(__file__)) for f in own):
            return lines is None or any(the_test(f) for f in own)
        return the_test(own[0])

    failures = []
    for e in doc["events"]:
        # innermost first, without unittest's own frames: what is first then called the assertion, or is it
        frames = list(reversed(e["frames"]))
        while frames and os.path.dirname(os.path.realpath(frames[0][0])) == package:
            frames.pop(0)
        failures.append({**e, "frames": frames, "in_test": in_test(e["frames"])})
    if (doc["ran"], doc["entered"]) != (1, 1) and all(f["in_test"] for f in failures):
        return Shown("inconclusive", "the test did not run once", "", runner)
    if failures:
        return _judge(failures, test_file, span, runner)
    if doc["ended"] != 1:           # its error was swallowed, by a run() of its class, say
        return Shown("inconclusive", "the test did not run to its end, and no failure was reported", "", runner)
    return Shown("passes", "it passes", "", runner)


def _read_node(rows: list[dict], name: str, inside: list[str], returncode: int | None, test_file: Path,
               span: tuple[int, int]) -> Shown:
    runner = "Node " + str(rows[0].get("node", "?")).lstrip("v")
    events = rows[1:-1]
    above: dict[int, str] = {}      # the title last started at each level: those above an event are what it is in
    for e in events:
        if e["type"] == "test:start":
            above[e["nesting"]] = e["name"]
        e["in"] = [above.get(n) for n in range(e["nesting"])]
    # the target's own events: from its start to its end, its subtests' between them
    ends = [i for i, e in enumerate(events) if e["type"] != "test:start" and e["name"] == name and not e["suite"]
            and not _is_file(e, test_file) and (not inside or e["in"] == inside)]
    if len(ends) > 1:
        return Shown("inconclusive", "more than one test of that title ran", "", runner)
    failed = [e for e in events if e["type"] == "test:fail"]
    if not ends:
        return Shown("inconclusive", "the test did not run (no such title, or the file could not be loaded; a "
                     "subtest needs --in with the title of its test)",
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


def _run(copy: Path, work: Path, test: str, name: str, inside: list[str], lines: tuple[int, int] | None,
         span: tuple[int, int], timeout: float) -> Shown:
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
        # --in: all of the outermost test runs, since a pattern does not reach its subtests
        title = "".join("\\" + c if c in r"\^$.*+?()[]{}|/" else c for c in (inside or [name])[0])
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
        print(f"red_proof: note: {ended.exit_cleanup_summary()}", file=sys.stderr)
    try:
        text = result.read_text(encoding="utf-8")
        rows = [json.loads(text)] if test.endswith(".py") else [json.loads(row) for row in text.splitlines()]
    except (OSError, ValueError):
        rows = []
    if not rows or not rows[-1].get("end"):
        return Shown("inconclusive", "the run ended without a result", said)
    if test.endswith(".py"):
        return _read_python(rows[0], ended.returncode, test_file, span, name, lines)
    return _read_node(rows, name, inside, ended.returncode, test_file, span)


# ---------------------------------------------------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------------------------------------------------
def _remove(folder: Path) -> None:
    """The temporary folder and all in it, not cut short by another Ctrl-C or SIGTERM."""
    def again(function, path, _):       # Windows does not delete a read-only file, nor POSIX in a read-only folder
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(path), stat.S_IRWXU)
            if not os.path.islink(path):
                os.chmod(path, stat.S_IRWXU)
            if function in (os.open, os.scandir, os.listdir):
                shutil.rmtree(path, ignore_errors=True)
            else:
                function(path)
    before = {s: signal.signal(s, signal.SIG_IGN) for s in STOPS}
    try:
        shutil.rmtree(folder, **{"onexc" if sys.version_info >= (3, 12) else "onerror": again})
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)
    if os.path.lexists(folder):
        print(f"red_proof: the temporary folder {folder} could not be removed whole; delete it", file=sys.stderr)


def prove(repo: Path, test: str, text: str, fix: str, old: str | None, extra: list[str], line: int | None,
          timeout: float, inside: list[str]) -> int:
    top = _ask(repo, "rev-parse", "--show-toplevel") or _ask(repo, "rev-parse", "--absolute-git-dir")
    if not top:
        raise Refused("this is not a git repository")
    repo = Path(top)
    file, sep, name = test.partition("::")
    if not sep or not name or not file.endswith((".py", *NODE_FILES)):
        raise Refused("--test takes <file>::<test>, a .py, .js, .mjs or .cjs file")
    if inside and file.endswith(".py"):
        raise Refused("--in is for a subtest of a Node test")
    if not "".join([name, *inside]).isprintable():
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
    lines = (definition.lineno, definition.end_lineno) if definition is not None else None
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
            results.append(_run(copy, work, file, name, inside, lines, (first, last), timeout))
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
            f"test:      {_line(file)}::{_line(name)}" + "".join(f", in {_line(t)}" for t in reversed(inside)),
            f"assertion: line {first}: {_line(shown_line)}",
            f"without:   {older}{parent}: {before.why}",
            f"with:      {fixed}: {after.why}",
            *(f"{'test file' if i == 0 else 'also laid'}: {_line(p)} of the fix, sha256 {hashlib.sha256(d).hexdigest()}"
              for i, (p, d) in enumerate(laid)),
            f"run by:    {before.runner or after.runner or 'nothing'}, once on each commit"]
    print("\n".join(rows))
    for label, shown in (("without the fix", before), ("with the fix", after)):
        if shown.detail and not (label == "without the fix" and shown.state == "fails"):
            print(f"--- {label} (may hold local paths; not for the pull request)\n{shown.detail.rstrip()}", file=sys.stderr)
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
    ap = argparse.ArgumentParser(description="Show that a regression test fails without its fix and passes with it. It runs "
                                             "the code of both commits as you: only for commits of your own repository.")
    ap.add_argument("--test", required=True, metavar="FILE::TEST", help="tools/test_x.py::Case.test_y, or x.test.mjs::title")
    ap.add_argument("--in", dest="inside", action="append", default=[], metavar="TITLE",
                    help="Node: the test this subtest is in; repeat it for a deeper one, the outermost first")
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
        return prove(args.repo, args.test, args.text, args.fix, args.old, args.extra, args.line, args.timeout,
                     args.inside)
    except Refused as e:
        print(f"red proof: INCONCLUSIVE: {_line(e.why)}")
        if e.detail:
            print(e.detail.rstrip(), file=sys.stderr)
        return INCONCLUSIVE
    except OSError as e:
        print("red proof: INCONCLUSIVE: a file, a folder or git could not be used")
        print(f"red_proof: {e}", file=sys.stderr)
        return INCONCLUSIVE
    except KeyboardInterrupt:
        print("red_proof: stopped; nothing is proven", file=sys.stderr)
        return 130
    except Stopped as e:
        print("red_proof: stopped; nothing is proven", file=sys.stderr)
        return 128 + e.signum
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


if __name__ == "__main__":
    if sys.argv[1:2] != ["--run-python-test"]:      # the runner is started with -I and needs neither
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
