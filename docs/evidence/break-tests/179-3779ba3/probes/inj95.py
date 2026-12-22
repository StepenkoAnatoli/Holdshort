# inj95.py TREE MODE (inj93 with the injector carrying the real signature): Codex's round-91 P2 and its class. For each creation step of hide_from_proc's fixture (each
# os.symlink, os.mkdir and os.open it makes before its stand-ins are in place), a child process loads TREE's
# test_watchdog_crash.py, has that one call fail with ENOSPC, runs hide_from_proc(MODE, <a sleeping owner>), and
# exits (atexit: the fixture's cleanup). What the child left in its own TMPDIR is then counted. A first run with no
# failure counts the steps, and must leave nothing.
import json
import os
import shutil
import subprocess
import sys
import tempfile

tree, mode = sys.argv[1], sys.argv[2]
CHILD = r'''
import errno, importlib.util, json, os, subprocess, sys
tree, mode, func, nth = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, os.path.join(tree, "tools"))
spec = importlib.util.spec_from_file_location("m", os.path.join(tree, "tools", "test_watchdog_crash.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
owner = subprocess.Popen(["sleep", "60"])
kill = os.kill  # the real one: outside the PID view the stand-in hides the owner from os.kill
counts = {"symlink": 0, "mkdir": 0, "open": 0}
real = {name: getattr(os, name) for name in counts}


def wrap(name):
    def call(*args, **kwargs):
        if os.open is wrapped["open"]:  # before the stand-ins: the fixture's own steps
            counts[name] += 1
            if name == func and counts[name] == nth:
                raise OSError(errno.ENOSPC, f"injected: os.{name} call {nth}")
        return real[name](*args, **kwargs)
    call.__text_signature__ = real[name].__text_signature__  # inj95: the real call's own signature, so that
    call.__name__ = name  # the stand-ins, which bind arguments by it, can read it through the injector
    return call


wrapped = {name: wrap(name) for name in counts}
for name, fn in wrapped.items():
    setattr(os, name, fn)
try:
    m.hide_from_proc(mode, owner.pid)
    outcome = "made"
except SystemExit as e:
    outcome = f"SystemExit: {str(e)[-110:]}"
except OSError as e:
    outcome = f"OSError: {e!r}"[:140]
finally:
    kill(owner.pid, 9)
    owner.wait()
print(json.dumps({"counts": counts, "outcome": outcome}))
'''


def run(func, nth):
    tmp = tempfile.mkdtemp(prefix="inj95-", dir=os.environ.get("INJ_DIR"))
    done = subprocess.run([sys.executable, "-c", CHILD, tree, mode, func, str(nth)], capture_output=True, text=True,
                          env={**os.environ, "TMPDIR": tmp}, timeout=120)
    try:
        report = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        report = {"counts": None, "outcome": f"no report: rc {done.returncode} {done.stderr[-300:]!r}"}
    left, deepest = 0, 0
    for where, dirs, files, _ in os.fwalk(tmp):  # by descriptors: names past PATH_MAX counted too
        left += len(dirs) + len(files)
        deepest = max(deepest, len(os.fsencode(where)) - len(os.fsencode(tmp)))
    shutil.rmtree(tmp)
    return report, left, deepest


base, left, deepest = run("none", 0)
print(f"== {mode}: no failure: {base['outcome']}; steps {base['counts']}; left {left}")
leaks = 0
for func in ("symlink", "mkdir", "open"):
    for nth in range(1, (base["counts"] or {}).get(func, 0) + 1):
        report, left, deepest = run(func, nth)
        leaks += left > 0
        print(f"  os.{func} #{nth:<2} fails: left {left:3} entries (deepest {deepest:4} bytes down) | "
              f"{report['outcome']}")
print(f"== {mode}: {leaks} injected step(s) left something")
