#!/usr/bin/env python3
"""Host-side spawn_worker — create the worktree+branch, inject the Brief, clean up.

The companions describe this lifecycle in prose (host-worktree-flow/agents/registry/merge)
and `tools/host_dry_run.py` proved it twice-over in a throwaway repo, but no importable,
tested host primitive existed — every host retyped `git worktree add` by hand. This is
that primitive (library + CLI), stdlib only:

  * `spawn`: mint-or-take a task id (`tools/task_ids.py`: secrets entropy + live-scope
    uniqueness), `git worktree add -b sr/<id>/<slug>` in the OUTSIDE form, inject the
    EXACT Brief bytes (`HOLDSHORT_BRIEF.json`, untracked — never committed, so parallel
    merges cannot conflict on it), record task_id → {path, branch, profile} in the
    registry. Any step failing leaves no half-spawn (worktree removed, no registry entry). The entry is made
    first, so a spawn that is interrupted leaves a registered worker, which `cleanup` removes.
  * Shared-surface plan (G7 — worktrees isolate git only, not ports/DBs/env):
    `spawn(..., shared=...)` records the per-task plan: `{"no_shared_surface": True}`
    for stateless file tasks, or `{"env_scope": ..., "ports": [...],
    "namespace": ...}` for stateful ones. Port overlap with a live registry
    worker REFUSES (parallel workers must never share a mutable service
    endpoint). `require_shared_plan=True` (or the CLI without either
    `--shared-plan`/`--no-shared-surface` under `--require-shared-plan`)
    refuses unattested spawns fail-closed.
  * `cleanup`: retract the injected Brief, `git worktree remove`, delete the branch —
    but only when merged into the base (default `main`, resolved once to a commit); an
    unmerged branch refuses closed, removing nothing, unless `--allow-unmerged`
    (abandonment still consumes its dispatches, and the branch is kept for forensics
    while the worktree is removed). Every refusal comes before anything is removed (a
    locked worktree, a branch checked out elsewhere, a branch that moves during the
    checks included); the branch is deleted only at the tip its merge check read. A
    failure after the worktree is removed is reported as partial, and running cleanup
    again finishes the rest.

Registry (JSON): the host's `workers` mapping from host-worktree-registry.md, persisted
instead of in-memory so restarts keep it (spec-v2 §11 duty 8 is the full Outcome Ledger;
this registry is the spawn bookkeeping that feeds it). Duplicate task ids are refused,
never overwritten. All writes atomic (tmp + rename).

One at a time: a whole spawn or cleanup holds two locks, on the repository (a file in its common
git directory) and on the registry (`.<registry>.lock` beside it), so parallel processes queue.
Each reads the registry, checks ids, paths and ports, and writes, with no other one in between.
The operating system releases both when the holder exits, however it exits; the lock files stay (a repository that holds its registry, ignored,
needs the lock file ignored too).
A wait longer than LOCK_WAIT_S fails closed with nothing done.

The record names the commit the branch was cut from (`base_commit`), whatever main does later.

Exit codes: 0 done (spawn prints the record JSON); 1 usage/collision/refusal with reason;
2 fail-closed (git unreadable, registry corrupt, half-spawn rollback failed).
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
BRIEF_FILENAME = "HOLDSHORT_BRIEF.json"
SPAWN_BASE = "refs/heads/main"  # each worker starts from the branch main, named in full
GIT_TIMEOUT_S = 120
LOCK_WAIT_S = 300  # how long a spawn or cleanup waits for the ones before it


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ti = _load("tids_spawn", TOOLS / "task_ids.py")


class FailClosed(RuntimeError):
    pass


class Refused(RuntimeError):
    pass


def _git(cwd: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    # Paths, ref names (`for-each-ref --merged`, `status --porcelain`) and git's messages, which echo commit subjects
    # ("HEAD is now at ... <subject>"), are kept as raw bytes and read as Python reads a path where they are read:
    # never a decode error on a legitimate repository, and a ref split from `for-each-ref` exactly
    # (task_ids.git_ref_names), so it compares equal only to the ref it names.
    # A git that cannot be started, or does not finish in time, is FailClosed like any other git failure: a
    # TimeoutExpired escaped every caller and the CLI, past cleanup's recovery.
    try:
        return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, timeout=GIT_TIMEOUT_S)
    except OSError as e:
        raise FailClosed(f"git unavailable ({e})") from e
    except subprocess.TimeoutExpired as e:
        raise FailClosed(f"git {args[0] if args else ''} did not finish within {GIT_TIMEOUT_S} s") from e


def _must(cwd: Path, *args: str, env: dict | None, what: str) -> bytes:
    proc = _git(cwd, *args, env=env)
    if proc.returncode != 0:
        raise FailClosed(f"{what} failed (exit {proc.returncode}): "
                         f"{proc.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    return proc.stdout


def _base_commit(repo: Path, name: str, env: dict | None) -> str:
    """The commit `name` names, read once (task_ids.revision_commit); FailClosed when git could read it two ways (a
    tag `main` at a worker's tip stood in for the branch main, so the unmerged branch read as merged), reads it
    outside refs/ (HEAD), or it names no commit."""
    try:
        return ti.revision_commit(name, lambda *args: _git(repo, *args, env=env))
    except ValueError as e:
        raise FailClosed(f"base {e}") from e


def _branch_tip(repo: Path, branch: str, env: dict | None) -> str:
    """The commit refs/heads/<branch> names, or "" when there is no such branch."""
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}", env=env)
    tip = ti.git_path(found.stdout) if found.returncode == 0 else ""
    if found.returncode not in (0, 1) or (tip and not ti.OBJECT_ID.fullmatch(tip)):
        raise FailClosed(f"branch lookup {branch} failed (exit {found.returncode}): "
                         f"{found.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    return tip


def _open_lock(path: Path, flags: int = 0):
    """The lock file, open. Whoever may write its directory (a repository shared with `git init --shared`, say) must be
    able to lock it, whatever the umask of the one who made it, and so must a repository's owner after one spawn by
    root: a new one is given the directory's write permissions and is readable by all, and one that cannot be written is
    opened to read, which is enough to lock it. Only a regular file is taken, and opening it never waits (a FIFO's
    would). tools/check_app_db_secrets.py opens its baseline's lock with it, and `flags` of its own."""
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    for wait in (0.05, 0.2, 1.0, None):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | flags, 0o666)
        except FileExistsError:
            pass
        else:
            if os.name == "posix":
                who = stat.S_IMODE(os.stat(path.parent).st_mode) & 0o022
                os.fchmod(fd, 0o644 | who)
            return open(fd, "r+b")
        try:
            fd = os.open(path, os.O_RDWR | flags)
        except PermissionError:
            try:
                fd = os.open(path, os.O_RDONLY | flags)
            except PermissionError:  # made this instant, and not given its permissions yet
                if wait is None:
                    raise
                time.sleep(wait)
                continue
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        return open(fd, "rb")
    raise AssertionError("unreachable")  # pragma: no cover


@contextlib.contextmanager
def _exclusive(path: Path, what: str):
    """Holds an exclusive lock on the file `path` (created if absent, and never removed: a waiter could hold the
    removed one). flock on POSIX, msvcrt.locking on Windows: both exclude other processes and other threads of this
    one, and the operating system releases them when the holder exits, killed or not."""
    try:
        f = _open_lock(path)
    except OSError as e:
        raise FailClosed(f"the lock on {what} ({path}) cannot be opened ({e}) — nothing done") from e
    with f:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                    raise FailClosed(f"{what} cannot be locked ({path}: {e}) — nothing done") from e
                if time.monotonic() >= deadline:
                    raise FailClosed(f"{what} is still locked by another spawn or cleanup after {LOCK_WAIT_S} s "
                                     f"({path}) — nothing done") from e
            time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)  # at once, not when Windows gets to it


@contextlib.contextmanager
def _one_at_a_time(repo: Path, registry_path: Path, env: dict | None):
    """One spawn or cleanup at a time, for the repository and for the registry: two hosts can share one repository
    with a registry each, or one registry for two repositories. Always in this order, so no two wait for each
    other."""
    common = Path(repo, ti.git_path(_must(repo, "rev-parse", "--git-common-dir", env=env,
                                          what="git common directory")))
    with _exclusive(Path(os.path.realpath(common)) / "holdshort-workers.lock", f"repository {repo}"), \
            _exclusive(registry_path.with_name(f".{registry_path.name}.lock"), f"registry {registry_path}"):
        yield


def load_registry(path: Path) -> dict:
    if not path.is_file():
        return {"workers": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise FailClosed(f"registry {path} unreadable ({e})") from e
    if not isinstance(doc, dict) or not isinstance(doc.get("workers"), dict):
        raise FailClosed(f"registry {path} malformed (want {{'workers': {{...}}}})")
    return doc


class TemporaryLeft(OSError):
    """A registry write that failed and could not remove its temporary file (`left`)."""

    def __init__(self, message: str, left: str):
        super().__init__(message)
        self.left = left


def save_registry(path: Path, doc: dict) -> None:
    """Writes the registry atomically: a temporary file of this write's own (a unique name beside it, given the
    registry's permissions, or a new file's), then a replace. A failure removes that temporary file; if it cannot be
    removed, TemporaryLeft names it. A fixed <registry>.tmp was left behind by a failed replace, and could be another
    writer's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException as e:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        except OSError as gone:
            raise TemporaryLeft(f"{e}; its temporary file {tmp} is left ({gone})", tmp) from e
        raise


def brief_fingerprint(brief_bytes: bytes) -> str:
    return "sha256:" + hashlib.sha256(brief_bytes).hexdigest()[:16]


def check_shared_plan(shared: dict | None, registry: dict) -> dict:
    """Validate a shared-surface plan, enforcing port exclusivity (G7).

    Returns the normalized record (`{"attested": False}` when no plan was
    supplied — auditable, not trusted). Raises Refused on port overlap with a
    live worker or on malformed plans.
    """
    if shared is None:
        return {"attested": False}
    if not isinstance(shared, dict):
        raise Refused("shared plan must be an object (or omit it for unattested)")
    if shared.get("no_shared_surface") is True:
        if any(shared.get(k) for k in ("ports", "env_scope", "namespace")):
            raise Refused("no_shared_surface conflicts with shared resource declarations")
        return {"attested": True, "no_shared_surface": True}
    if not any(shared.get(k) for k in ("ports", "env_scope", "namespace")):
        raise Refused("shared plan must declare a resource or no_shared_surface")
    for k in ("env_scope", "namespace"):
        if k in shared and (not isinstance(shared[k], str) or not shared[k].strip()):
            raise Refused(f"shared plan {k!r} must be a non-empty string")
    ports = shared.get("ports", [])
    if not isinstance(ports, list) or any(type(x) is not int or not 1 <= x <= 65535 for x in ports):
        raise Refused("shared plan 'ports' must be a list of valid TCP/UDP port numbers")
    live_ports: dict[int, str] = {}
    for tid, rec in registry.get("workers", {}).items():
        if not isinstance(rec, dict):
            raise FailClosed("worker registry has an invalid worker record")
        prior = rec.get("shared", {})
        if not isinstance(prior, dict):
            raise FailClosed("worker registry has an invalid shared resource record")
        prior_ports = prior.get("ports", [])
        if (not isinstance(prior_ports, list)
                or any(type(x) is not int or not 1 <= x <= 65535 for x in prior_ports)):
            raise FailClosed("worker registry has invalid port reservations")
        for x in prior_ports:
            live_ports.setdefault(x, tid)
    clash = [x for x in ports if x in live_ports]
    if clash:
        raise Refused(f"port(s) {clash} already held by worker {live_ports[clash[0]]!r} — "
                      f"parallel workers must not share a mutable endpoint")
    plan = {"attested": True}
    for k in ("env_scope", "ports", "namespace", "note"):
        if k in shared:
            plan[k] = shared[k]
    return plan


def spawn(repo: Path, wt_root: Path, slug: str, brief: dict, profile: str,
          registry_path: Path, *, task_id: str | None = None,
          env: dict | None = None, shared: dict | None = None,
          require_shared_plan: bool = False) -> dict:
    """Full spawn. Returns the worker record. Raises Refused/FailClosed, never half-spawns.

    Spawns and cleanups running at the same time, in other processes too, are taken one after the other."""
    if not isinstance(brief, dict) or not brief:
        raise Refused("brief must be a non-empty object (verbatim injection, no invention)")
    if not isinstance(profile, str) or not profile.strip():
        raise Refused("profile must name the exact identity tuple for the worker (a non-empty string)")
    # Both paths made absolute once, against the caller's directory: git runs in the repository, so a relative
    # worktree root was one place for Python's checks and the Brief's write and another for `git worktree add`.
    # `link/..` is the parent of what the link names; abspath() would take the link's own.
    wt_root = Path(os.path.realpath(wt_root) if ".." in Path(wt_root).parts else os.path.abspath(wt_root))
    registry_path = _registry_file(registry_path)
    if not registry_path.name or _path_kind(registry_path) in ("dir", "unknown"):
        raise Refused(f"registry path {registry_path} names no file that can be written — nothing created")
    try:
        registry_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise FailClosed(f"registry directory {registry_path.parent} cannot be made ({e}) — nothing spawned") from e
    with _one_at_a_time(repo, registry_path, env):
        return _spawn(repo, wt_root, slug, brief, profile, registry_path, task_id=task_id, env=env, shared=shared,
                      require_shared_plan=require_shared_plan)


def _registry_file(path: Path) -> Path:
    """The registry's one file, absolute, its links followed as the system follows them: a lock beside a link, a
    replace of the link itself, or `link/..` folded before the link is read would each split one registry in two."""
    return Path(os.path.realpath(path))


def _spawn(repo: Path, wt_root: Path, slug: str, brief: dict, profile: str, registry_path: Path, *,
           task_id: str | None, env: dict | None, shared: dict | None, require_shared_plan: bool) -> dict:
    """spawn()'s work, its paths absolute and both locks held (_one_at_a_time)."""
    reg = load_registry(registry_path)
    if require_shared_plan and not (isinstance(shared, dict) and shared):
        raise Refused("shared-surface plan required (--require-shared-plan): pass "
                      "--no-shared-surface for stateless tasks or --shared-plan '{...}'")
    plan = check_shared_plan(shared, reg)  # validate BEFORE creating any branch/worktree
    taken = set(reg["workers"]) | ti.collect_taken(repo)
    chosen = task_id or ti.ensure_unique(taken)
    if not ti.valid(chosen):
        raise Refused(f"task id {chosen!r} invalid (want {ti.TASK_ID_RE.pattern})")
    if chosen in reg["workers"] or chosen in taken:
        raise Refused(f"task id {chosen!r} already taken — refusing a shared checkout")
    branch = ti.branch_for(chosen, slug)
    path = wt_root / chosen
    if path.exists():
        raise Refused(f"worktree path {path} already exists")
    if _branch_tip(repo, branch, env):
        raise Refused(f"branch {branch} already exists — refusing a shared checkout")
    # Everything this spawn will write is written as JSON first, before anything is created: a Brief holding a set,
    # or a shared plan's note that JSON cannot hold, raised TypeError after `git worktree add` and left the worktree
    # and its branch with no registry entry.
    try:
        raw = (json.dumps(brief, indent=2, sort_keys=True) + "\n").encode("utf-8")
        fp = brief_fingerprint(raw)
        record = {"path": str(path), "branch": branch, "profile": profile, "brief_fingerprint": fp, "shared": plan,
                  "gitdir": "", "base_commit": "",  # both registered at the end, both strings
                  "worktree_gitdir": ""}  # the same git directory, registered before the Brief is written
        json.dumps({**reg, "workers": {**reg["workers"], chosen: record}}, indent=2, sort_keys=True)
    except (TypeError, ValueError, RecursionError) as e:
        raise Refused(f"the Brief or the registry record cannot be written as JSON ({e}) — nothing created") from e
    wt_root.mkdir(parents=True, exist_ok=True)

    def rolled_back(why: str, left_before: list[str] | None = None) -> FailClosed:
        """Removes what this spawn created and says whether it could. The path did not exist and the branch was not
        there before `git worktree add`, and no other spawn ran since (the locks: without them this removed the
        worktree of a parallel spawn), so a worktree git lists at the path and the branch are this spawn's own;
        each is removed only if it is there, and what is still there afterwards is reported."""
        left = list(left_before or [])
        try:
            listed = any(_same_path(tree["path"], path) for tree in _worktrees(repo, env))
        except FailClosed as e:
            listed, left = False, [f"the worktree list could not be read ({e})"]
        steps = ([("worktree", "remove", "--force", str(path))] if listed else [])
        try:
            if _branch_tip(repo, branch, env):
                steps.append(("branch", "-D", branch))
        except FailClosed as e:
            left.append(f"the branch could not be read ({e})")
        for args in steps:
            try:
                done = _git(repo, *args, env=env)
                if done.returncode != 0:
                    left.append(f"`git {args[0]} {args[1]}` exit {done.returncode}: "
                                f"{done.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
            except FailClosed as e:
                left.append(f"`git {args[0]} {args[1]}`: {e}")
        try:
            if any(_same_path(tree["path"], path) for tree in _worktrees(repo, env)):
                left.append(f"git still lists the worktree {path}")
        except FailClosed as e:
            left.append(f"the worktree list could not be read again ({e})")
        if _path_kind(path, follow=False) != "absent":
            left.append(f"{path} is still there ({_path_kind(path, follow=False)})")
        try:
            if _branch_tip(repo, branch, env):
                left.append(f"the branch {branch} is still there")
        except FailClosed as e:
            left.append(f"the branch could not be read again ({e})")
        if registered:
            del reg["workers"][chosen]
            try:
                save_registry(registry_path, reg)
            except OSError as e:
                left.append(f"the registry still holds {chosen} ({e})")
        if not left:
            return FailClosed(f"{why}, spawn rolled back")
        return FailClosed(f"{why}, spawn NOT fully rolled back ({'; '.join(left)}) — remove the worktree {path} and "
                          f"the branch {branch} by hand")

    # Registered before anything is created: a spawn that is interrupted (Ctrl-C, killed, the power) left a worktree and
    # a branch no registry named, which cleanup refused and no later spawn could reuse. cleanup() takes this entry.
    registered = False
    reg["workers"][chosen] = record
    try:
        save_registry(registry_path, reg)
    except (OSError, TypeError, ValueError) as e:
        temporary = [f"the temporary registry file {e.left} is still there"] if isinstance(e, TemporaryLeft) else []
        raise rolled_back(f"registry write failed ({e})", temporary) from e
    registered = True
    # The branch main itself, by its full name: git reads a short name first as a file of that name in its own
    # directory and then as a tag, before the branch (gitrevisions(7)). `git worktree add` can fail after creating
    # the worktree and the branch (a post-checkout hook that exits 1 makes it exit 1 with both in place): what it
    # left is rolled back and reported.
    try:
        added = _git(repo, "worktree", "add", "-b", branch, str(path), SPAWN_BASE, env=env)
    except FailClosed as e:
        raise rolled_back(f"worktree add {chosen} failed ({e})") from e
    if added.returncode != 0:
        raise rolled_back(f"worktree add {chosen} failed (exit {added.returncode}): "
                          f"{added.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    # The worktree's own git directory, its identity from birth: `git worktree move` keeps it and `git worktree
    # remove` deletes it, so cleanup can tell a worktree moved elsewhere from one removed.
    try:
        found = _git(path, "rev-parse", "--absolute-git-dir", env=env)
    except FailClosed as e:
        raise rolled_back(f"worktree git directory unreadable ({e})") from e
    if found.returncode != 0:
        raise rolled_back(f"worktree git directory unreadable (exit {found.returncode})")
    # Registered before the Brief is written: a worktree with a Brief, at the path of an entry whose `worktree_gitdir`
    # is empty, is not that entry's. `gitdir` stays empty until the end: guard_launch.py takes it for "finished".
    record["worktree_gitdir"] = ti.git_path(found.stdout)
    try:
        save_registry(registry_path, reg)
    except (OSError, TypeError, ValueError) as e:
        temporary = [f"the temporary registry file {e.left} is still there"] if isinstance(e, TemporaryLeft) else []
        raise rolled_back(f"registry write failed ({e})", temporary) from e
    try:
        (path / BRIEF_FILENAME).write_bytes(raw)
    except OSError as e:
        raise rolled_back(f"brief injection failed ({e})") from e
    # Where the branch starts, read from the branch: main can move after the add.
    try:
        base_commit = _branch_tip(repo, branch, env)
    except FailClosed as e:
        raise rolled_back(f"the new branch could not be read ({e})") from e
    if not base_commit:
        raise rolled_back(f"the new branch {branch} is not there")
    reg["workers"][chosen] = {**record, "gitdir": record["worktree_gitdir"], "base_commit": base_commit}
    try:
        save_registry(registry_path, reg)
    except (OSError, TypeError, ValueError) as e:
        temporary = [f"the temporary registry file {e.left} is still there"] if isinstance(e, TemporaryLeft) else []
        raise rolled_back(f"registry write failed ({e})", temporary) from e
    return {"task_id": chosen, "path": str(path), "branch": branch,
            "profile": profile, "brief_fingerprint": fp, "shared": plan, "base_commit": base_commit}


def _worktrees(repo: Path, env: dict | None) -> list[dict]:
    """The worktrees git lists: each one's path, its branch (a full ref name, or None when detached) and whether it
    is locked. Plain `--porcelain` (no `-z`, which older Git releases reject), read line by line as check_provenance
    does; a path holding a line break is not supported."""
    listed = _must(repo, "worktree", "list", "--porcelain", env=env, what="worktree list")
    trees: list[dict] = []
    for line in ti.git_lines(listed):
        if line.startswith("worktree "):
            trees.append({"path": line[len("worktree "):], "branch": None, "locked": False})
        elif trees and line.startswith("branch "):
            trees[-1]["branch"] = line[len("branch "):]
        elif trees and (line == "locked" or line.startswith("locked ")):
            trees[-1]["locked"] = True
    return trees


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _has_branch_config(repo: Path, branch: str, env: dict | None) -> bool:
    """Whether the repository's own config holds a branch.<branch>.* key (an upstream `push -u` set, say)."""
    listed = _git(repo, "config", "--local", "-z", "--list", env=env)
    if listed.returncode != 0:
        raise FailClosed(f"config read failed (exit {listed.returncode}): "
                         f"{listed.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
    prefix = f"branch.{branch}."
    return any(record.split("\n", 1)[0].startswith(prefix) for record in ti.git_records(listed.stdout))


def _path_kind(path, follow: bool = True) -> str:
    """"dir", "other", "absent" or "unknown" for `path`. A check that cannot be made (PermissionError, say) is
    "unknown", never taken as absent or present: os.path.isdir and os.path.lexists answer False to every OSError."""
    try:
        st = os.stat(path) if follow else os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unknown"
    return "dir" if stat.S_ISDIR(st.st_mode) else "other"


def _worktree_state(repo: Path, path: Path, gitdir: str, env: dict | None) -> str:
    """What is left of a worktree after a removal git did not finish. "intact": git lists it, its directory and its git
    directory are there, its git link names that git directory, and git sees no change to it (every tracked file
    present; the Brief, its one untracked file, already retracted). "gone": git does not list it, and neither its
    path nor its git directory exists. Anything else, a check that cannot be made included, is "uncertain: ..."
    naming what was seen."""
    try:
        listed = any(_same_path(tree["path"], path) for tree in _worktrees(repo, env))
    except FailClosed as e:
        return f"uncertain: the worktree list could not be read ({e})"
    here, admin = _path_kind(path), _path_kind(gitdir)
    if "unknown" in (here, admin):
        return f"uncertain: a filesystem check could not be made (worktree {here}, git directory {admin})"
    if not listed and here == "absent" and admin == "absent" and _path_kind(path, follow=False) == "absent":
        return "gone"
    if not (listed and here == "dir" and admin == "dir"):
        return (f"uncertain: listed by git {listed}, worktree {here}, git directory {admin}")
    try:
        linked = _git(path, "rev-parse", "--absolute-git-dir", env=env)
        status = _git(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=none",
                      env=env)
    except FailClosed as e:
        return f"uncertain: the worktree could not be read ({e})"
    if linked.returncode != 0 or not _same_path(ti.git_path(linked.stdout), gitdir):
        return "uncertain: its git link does not name its git directory"
    if status.returncode != 0:
        return f"uncertain: its status could not be read (exit {status.returncode})"
    changed = ti.git_records(status.stdout)
    if changed:
        return f"uncertain: changed by the removal ({'; '.join(changed)[:200]})"
    return "intact"


def cleanup(repo: Path, registry_path: Path, task_id: str, *,
            base: str = "main", allow_unmerged: bool = False, confirm_removed: bool = False,
            env: dict | None = None) -> dict:
    """Retract brief, remove worktree, delete branch iff merged. Returns what was done.

    Everything that can refuse is settled before anything is removed: the base (resolved once, to a commit); the
    branch's tip and whether that commit is in the base; the worktree (listed by git at its registered path, not
    locked, clean apart from the untracked Brief); and, for a branch to be deleted, that no other worktree has it
    checked out. The tip is read again just before the first removal. A refusal leaves the worktree, its Brief, the
    branch and the registry entry as they were.

    Then cleanup records in the registry that it is removing the worktree, with the worktree's own git directory
    (which `git worktree move` keeps and `git worktree remove` deletes), and removes in order: the Brief, the
    worktree, the branch (only at the tip its merge check read, so a commit landing in between keeps it, and only if
    no worktree has it checked out when the list is read again just before), its configuration, the registry entry.
    A removal git does not finish (an exit, a launch failure, a timeout) is followed by a look at what is left
    (_worktree_state): an intact worktree gets its Brief back and the record is cleared; a confirmed removal is
    recorded as removed and cleanup carries on; anything else is uncertain. Any failure after the removal, or when
    what is left is uncertain, raises FailClosed naming it, and the worker stays registered.

    Running cleanup again resumes only from a record of a confirmed removal whose git directory and path are still
    gone ("resumed" in what it returns). A worktree missing from its registered path otherwise (no record; a record
    of a removal not confirmed, as an interrupted run leaves; its git directory still there) is refused for
    reconciliation: a journal cannot tell a removal outside cleanup from one an interrupted cleanup made. With
    `confirm_removed`, the operator's word that the worktree is gone, cleanup finishes such a worker as resumed, but
    never while its path or recorded git directory exists or git lists it.

    Spawns and cleanups run one at a time (_one_at_a_time). Nothing else may check out, move or remove a worker's
    branch or worktree while its cleanup runs, or between a cleanup that stopped part-way and the next: that is for
    the host to keep. The second read of the worktree list narrows, but cannot close, the window in which another
    checkout of the branch could start before it is deleted."""
    registry_path = _registry_file(registry_path)
    if _path_kind(registry_path) == "absent":  # refused before a lock file is made beside a registry that is not there
        raise Refused(f"no registry entry for {task_id!r} — refusing blind cleanup")
    with _one_at_a_time(repo, registry_path, env):
        return _cleanup(repo, registry_path, task_id, base=base, allow_unmerged=allow_unmerged,
                        confirm_removed=confirm_removed, env=env)


def _cleanup(repo: Path, registry_path: Path, task_id: str, *, base: str, allow_unmerged: bool,
             confirm_removed: bool, env: dict | None) -> dict:
    """cleanup()'s work, both locks held (_one_at_a_time)."""
    reg = load_registry(registry_path)
    rec = reg["workers"].get(task_id)
    if rec is None:
        raise Refused(f"no registry entry for {task_id!r} — refusing blind cleanup")
    path, branch = Path(rec["path"]), rec["branch"]
    ref = f"refs/heads/{branch}"
    started = rec.get("cleanup") if isinstance(rec.get("cleanup"), dict) else {}
    merged_into = _base_commit(repo, base, env)
    trees = _worktrees(repo, env)
    ours = [tree for tree in trees if _same_path(tree["path"], path)]
    if len(ours) > 1:
        raise FailClosed(f"worktree {path} is listed {len(ours)} times — refusing cleanup, nothing removed")
    resumed = not ours  # an earlier cleanup removed the worktree and stopped part-way, if its record says so
    if resumed:
        known = [d for d in (started.get("gitdir"), rec.get("gitdir")) if isinstance(d, str) and d]
        left = [f"its path {path} ({_path_kind(path, follow=False)})"]
        left += [f"its git directory {d} ({_path_kind(d, follow=False)})" for d in dict.fromkeys(known)]
        if not known:
            # An entry from before spawn recorded the git directory: git names it after the worktree's directory,
            # with a number added on a clash, and `git worktree move` keeps that name. Only those names count
            # ("a3f9c1d2" is not one of "a3f9"'s), and not a git directory verified as another registered worker's:
            # recorded at its spawn, or read from its own worktree's git link. A name says nothing about whose it is
            # (git gave a worker "a3f912" the git directory "a3f9121" on a clash), so one no worker is verified to
            # own still blocks.
            admin = Path(repo, ti.git_path(_must(repo, "rev-parse", "--git-common-dir", env=env,
                                                 what="git common directory"))) / "worktrees"
            # The other workers' git directories, each verified through git's current metadata, never guessed from
            # a name or taken on a record's word: git lists a worktree at that worker's path, on that worker's
            # branch, and its git link names the git directory (the recorded one too, when there is one). A stale
            # record's path can hold another checkout; a worker whose worktree cannot be verified vouches for none.
            others = set()
            for tid, other in reg["workers"].items():
                if tid == task_id or not isinstance(other, dict):
                    continue
                where, its_branch = other.get("path"), other.get("branch")
                if not (isinstance(where, str) and where and isinstance(its_branch, str) and its_branch):
                    continue
                if not any(_same_path(tree["path"], where) and tree["branch"] == f"refs/heads/{its_branch}"
                           for tree in trees):
                    continue
                if _path_kind(where) != "dir":
                    continue
                try:
                    linked = _git(Path(where), "rev-parse", "--absolute-git-dir", env=env)
                except FailClosed:
                    continue
                if linked.returncode != 0:
                    continue
                found = ti.git_path(linked.stdout)
                recorded = other.get("gitdir")
                if isinstance(recorded, str) and recorded and not _same_path(recorded, found):
                    continue
                others.add(os.path.normcase(os.path.realpath(found)))
            try:
                named = sorted(entry.name for entry in os.scandir(admin)
                               if os.path.normcase(os.path.realpath(entry.path)) not in others and (
                                   entry.name == path.name or (entry.name.startswith(path.name)
                                                               and entry.name[len(path.name):].isdigit())))
            except FileNotFoundError:
                named = []
            except OSError as e:
                named = [f"(unreadable: {e})"]
            left += [f"a git directory named like it, {admin / name} (unknown)" for name in named]
        if any(not entry.endswith("(absent)") for entry in left):
            raise FailClosed(f"worktree {path} is not where the registry has it, but {' or '.join(left)} is still "
                             f"there or cannot be checked: moved, not removed — reconcile by hand; nothing removed")
        if started.get("stage") != "removed" and not confirm_removed:
            why = ("no cleanup of it was recorded" if not started else
                   "the cleanup that started removing it did not record the removal (interrupted, or stopped)")
            raise FailClosed(f"worktree {path} is gone, but {why}: it may have been removed outside cleanup — "
                             f"reconcile: check it, then run cleanup again with --confirm-removed to finish; nothing "
                             f"removed")
    else:
        kind = _path_kind(path)
        if kind != "dir":
            raise FailClosed(f"worktree {path} is listed by git but its directory is {kind} — run `git worktree "
                             f"prune` if it is gone, then cleanup again; nothing removed")
        if ours[0]["locked"]:
            raise FailClosed(f"worktree {path} is locked — unlock it (`git worktree unlock`) before cleanup; "
                             f"nothing removed")
    # The branch's tip, read once by its full ref name, and whether that commit is in the base. `git branch --merged`
    # was human output, which a repository's color.branch or color.ui (always) wraps in color escapes, so a merged
    # branch read as unmerged; a ref name read in full is the one ref, whatever else is named like it.
    tip = _branch_tip(repo, branch, env)
    is_merged = False
    if tip:
        ancestor = _git(repo, "merge-base", "--is-ancestor", tip, merged_into, env=env)
        if ancestor.returncode not in (0, 1):
            raise FailClosed(f"merge check failed (exit {ancestor.returncode}): "
                             f"{ancestor.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
        is_merged = ancestor.returncode == 0
    finished = resumed and not tip  # the worktree removed and the branch deleted: only the entry is left
    if not is_merged and not finished and not allow_unmerged:
        state = f"not merged into {base}" if tip else "absent"
        raise Refused(f"{branch} {state} — refusing cleanup, nothing removed "
                      f"(pass --allow-unmerged to abandon; dispatches stay consumed)")
    if is_merged:
        elsewhere = [tree["path"] for tree in trees if tree["branch"] == ref and not _same_path(tree["path"], path)]
        if elsewhere:
            raise FailClosed(f"{branch} is checked out in another worktree ({elsewhere[0]}) — refusing cleanup, "
                             f"nothing removed")
    drop_config = (is_merged or finished) and _has_branch_config(repo, branch, env)

    def clear_start() -> str:
        """Clears the start record after an attempt that removed nothing; what to add to the refusal if it cannot."""
        rec.pop("cleanup", None)
        try:
            save_registry(registry_path, reg)
        except OSError as e:
            return f"; the registry still holds this attempt's start record ({e}): run cleanup again while the " \
                   f"worktree is there"
        return ""

    if not resumed:
        # Never destroy evidence: apart from the injected Brief, which is untracked, a clean worktree is
        # empty-status. Anything else is uncommitted worker output and refuses closed for the operator, as does a
        # Brief committed on the branch (the harness bug host_dry_run documents), which retracting the file would
        # turn into a deletion. Untracked files and submodules are listed as git lists them by default, whatever the
        # repository's config: status.showUntrackedFiles=no hid untracked output from this check and from
        # `worktree remove`'s own, and the worktree was removed with it. -z names each path as it is, unquoted.
        if _must(path, "ls-files", "-z", "--", BRIEF_FILENAME, env=env, what="brief lookup"):
            raise FailClosed(f"worktree {path}: {BRIEF_FILENAME} is committed on {branch} — the Brief is "
                             f"environment, never branch content; remove it from the branch before cleanup")
        status = _must(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=none",
                       env=env, what="worktree status")
        dirt = [entry for entry in ti.git_records(status) if entry != f"?? {BRIEF_FILENAME}"]
        if dirt:
            raise FailClosed(f"worktree {path} has uncommitted content ({'; '.join(dirt)[:200]}) — commit or stash "
                             f"it before cleanup")
        gitdir = ti.git_path(_must(path, "rev-parse", "--absolute-git-dir", env=env, what="worktree git directory"))
        if _path_kind(gitdir) != "dir" or _same_path(gitdir, path):
            raise FailClosed(f"worktree {path}: its git directory {gitdir!r} is not a linked worktree's — refusing "
                             f"cleanup, nothing removed")
        spawned = rec.get("gitdir") or rec.get("worktree_gitdir")  # an interrupted entry has at most the second
        if isinstance(spawned, str) and spawned and not _same_path(spawned, gitdir):
            raise FailClosed(f"worktree {path} is not the one spawned there (git directory {gitdir}, spawned with "
                             f"{spawned}) — reconcile by hand; nothing removed")
        if spawned == "" and _path_kind(path / BRIEF_FILENAME, follow=False) != "absent":
            raise FailClosed(f"worktree {path} holds a Brief, but the spawn this entry is of stopped before it wrote one: "
                             f"another registry has spawned a worker there since — its own cleanup removes it, then "
                             f"finish this entry with --confirm-removed; or the Brief was put there by hand — then "
                             f"remove {BRIEF_FILENAME} and run cleanup again. To tell: look for {task_id} in every "
                             f"other registry used with this repository; the one whose entry names {gitdir} has the "
                             f"worker. Remove the Brief only if none does: this cleanup then removes the worktree, a "
                             f"running worker's too; nothing removed")
        if _branch_tip(repo, branch, env) != tip:
            raise FailClosed(f"{branch} moved during cleanup's checks — refusing cleanup, nothing removed; run it "
                             f"again")
        brief = path / BRIEF_FILENAME
        try:
            mode = os.lstat(brief).st_mode
        except FileNotFoundError:
            mode = None  # no Brief to keep
        except OSError as e:
            raise FailClosed(f"the Brief cannot be checked ({e}) — refusing cleanup, nothing removed") from e
        kept = None
        if mode is not None and stat.S_ISREG(mode):
            try:
                kept = brief.read_bytes()
            except OSError as e:
                raise FailClosed(f"the Brief could not be read ({e}) — refusing cleanup, nothing removed") from e
        rec["cleanup"] = {"gitdir": gitdir, "stage": "removing"}
        try:
            save_registry(registry_path, reg)
        except OSError as e:
            raise FailClosed(f"registry write failed ({e}) — refusing cleanup, nothing removed") from e
        try:
            brief.unlink(missing_ok=True)  # environment, never branch content
        except OSError as e:
            raise FailClosed(f"the Brief could not be retracted ({e}) — refusing cleanup, nothing removed"
                             f"{clear_start()}") from e
        try:
            removed = _git(repo, "worktree", "remove", str(path), env=env)
            failure = (None if removed.returncode == 0 else
                       f"exit {removed.returncode}: {removed.stderr.decode(**ti.GIT_PATH_TEXT).strip()}")
        except FailClosed as e:
            failure = str(e)
        if failure is not None:
            state = _worktree_state(repo, path, gitdir, env)
            if state == "intact":
                there = _path_kind(brief, follow=False)
                if mode is None:
                    restored = "there was no Brief to write back"
                elif kept is None:
                    restored = "its Brief was not a regular file and is NOT written back"
                elif there != "absent":
                    restored = f"its Brief NOT written back (the path is {there})"
                else:
                    try:
                        brief.write_bytes(kept)
                        restored = "its Brief written back"
                    except OSError as e:
                        restored = f"its Brief NOT written back ({e})"
                raise FailClosed(f"worktree remove {task_id} failed ({failure}) — the worktree is kept, {restored}; "
                                 f"the worker stays registered{clear_start()}")
            if state != "gone":
                raise FailClosed(f"cleanup of {task_id} stopped part-way: worktree remove did not finish ({failure}), "
                                 f"and what is left is {state}; the Brief is not written back. The worker stays "
                                 f"registered: reconcile the worktree by hand, then run cleanup again (with "
                                 f"--confirm-removed once it is gone)")
        rec["cleanup"]["stage"] = "removed"
        try:
            save_registry(registry_path, reg)
        except OSError as e:
            raise FailClosed(f"cleanup of {task_id} stopped part-way: worktree removed, but the registry could not "
                             f"record it ({e}). The worker stays registered: run cleanup again with --confirm-removed "
                             f"to finish") from e
    done = ["the worktree was already removed" if resumed else "worktree removed"]

    def partial(what: str) -> FailClosed:
        return FailClosed(f"cleanup of {task_id} stopped part-way: {'; '.join(done)}; {what}. The worker stays "
                          f"registered: run cleanup again to finish (it finds the worktree gone and carries on from "
                          f"the branch)")

    if resumed and started.get("stage") != "removed":
        # The operator confirmed the worktree is gone: recorded as such, so a later run need not be told again.
        rec["cleanup"] = {**started, "stage": "removed", "confirmed_by": "operator"}
        try:
            save_registry(registry_path, reg)
        except OSError as e:
            raise FailClosed(f"registry write failed ({e}) — nothing removed; run cleanup again with "
                             f"--confirm-removed") from e
    branch_deleted = False
    if is_merged:
        # Deleted as merged into the base, and only at the commit that check read: update-ref's expected old value
        # keeps a branch a commit landed on in between. `git branch -d` checked a branch against its upstream, or
        # HEAD, never against the base (a worker that pushed and then committed again, or a branch merged into a
        # base other than HEAD, was refused there after its worktree was gone), and `branch -D` deleted whatever tip
        # the branch had by then. update-ref does not refuse a branch checked out elsewhere, as `branch -D` did: the
        # worktree list is read again just before.
        try:
            busy = [tree["path"] for tree in _worktrees(repo, env) if tree["branch"] == ref]
        except FailClosed as e:
            raise partial(f"{branch} kept: the worktree list could not be read again ({e})") from e
        if busy:
            raise partial(f"{branch} kept: it is checked out in another worktree ({busy[0]})")
        try:
            deleted = _git(repo, "update-ref", "--no-deref", "-d", ref, tip, env=env)
        except FailClosed as e:
            raise partial(f"the delete of {branch} did not finish ({e}); whether it is deleted is not known") from e
        if deleted.returncode != 0:
            raise partial(f"{branch} kept, not deleted (exit {deleted.returncode}: "
                          f"{deleted.stderr.decode(**ti.GIT_PATH_TEXT).strip()}) — it moved after its merge check, "
                          f"or could not be locked")
        branch_deleted = True
        done.append("branch deleted")
    if drop_config:
        try:
            dropped = _git(repo, "config", "--local", "--remove-section", f"branch.{branch}", env=env)
        except FailClosed as e:
            raise partial(f"the removal of its configuration branch.{branch} did not finish ({e})") from e
        if dropped.returncode != 0:
            raise partial(f"its configuration branch.{branch} not removed (exit {dropped.returncode}: "
                          f"{dropped.stderr.decode(**ti.GIT_PATH_TEXT).strip()})")
        done.append("branch configuration removed")
    del reg["workers"][task_id]
    try:
        save_registry(registry_path, reg)
    except OSError as e:
        raise partial(f"registry write failed ({e})") from e
    return {"task_id": task_id, "worktree_removed": True, "branch_deleted": branch_deleted,
            "abandoned": not is_merged and not finished, "resumed": resumed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Host worktree+branch worker lifecycle.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spawn", help="mint id, add worktree+branch, inject Brief, register")
    s.add_argument("--repo", type=Path, required=True)
    s.add_argument("--wt-root", type=Path, required=True)
    s.add_argument("--slug", required=True)
    s.add_argument("--brief", type=Path, required=True, help="Brief JSON file, injected verbatim")
    s.add_argument("--profile", required=True)
    s.add_argument("--registry", type=Path, required=True)
    s.add_argument("--task-id", default=None)
    s.add_argument("--shared-plan", default=None,
                   help="JSON object: shared-surface plan (env_scope/ports/namespace)")
    s.add_argument("--no-shared-surface", action="store_true",
                   help="attest the task uses no shared mutable surface (stateless files only)")
    s.add_argument("--require-shared-plan", action="store_true",
                   help="refuse the spawn unless a plan is attested (fail-closed)")
    c = sub.add_parser("cleanup", help="retract brief, remove worktree, delete merged branch")
    c.add_argument("--repo", type=Path, required=True)
    c.add_argument("--registry", type=Path, required=True)
    c.add_argument("--task-id", required=True)
    c.add_argument("--base", default="main")
    c.add_argument("--allow-unmerged", action="store_true")
    c.add_argument("--confirm-removed", action="store_true",
                   help="the worktree is gone (removed outside cleanup, or by a cleanup that was interrupted): "
                        "finish the branch and the registry entry; refused while its path or git directory exists")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "spawn":
            try:
                brief = json.loads(args.brief.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                raise FailClosed(f"brief {args.brief} unreadable ({e})") from e
            if args.shared_plan and args.no_shared_surface:
                raise Refused("--shared-plan and --no-shared-surface are exclusive")
            shared = {"no_shared_surface": True} if args.no_shared_surface else None
            if args.shared_plan:
                try:
                    shared = json.loads(args.shared_plan)
                except json.JSONDecodeError as e:
                    raise FailClosed(f"--shared-plan malformed ({e})") from e
            rec = spawn(args.repo, args.wt_root, args.slug, brief, args.profile,
                        args.registry, task_id=args.task_id, shared=shared,
                        require_shared_plan=args.require_shared_plan)
            print(json.dumps(rec, indent=2, sort_keys=True))
            return 0
        done = cleanup(args.repo, args.registry, args.task_id,
                       base=args.base, allow_unmerged=args.allow_unmerged, confirm_removed=args.confirm_removed)
        print(json.dumps(done, indent=2, sort_keys=True))
        return 0
    except Refused as e:
        print(f"spawn_worker: REFUSED — {e}", file=sys.stderr)
        return 1
    except (FailClosed, ti.ScopeUnreachable) as e:
        print(f"spawn_worker: FAIL-CLOSED — {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
