# probe89.py TREE MODE: the stand-in of TREE's tools/test_watchdog_crash.py made in this process for MODE, with a
# sleeping child of this process as the owner; then each read below, through links made before the stand-in, printed
# as answered (the stand-in's answer for the hidden entry), real (the kernel's own answer), or refused. Codex's
# eighty-seventh review of 4d75fb1 and the class around it: the last part's spellings, and link targets.
import importlib.util
import os
import subprocess
import sys
import tempfile

tree, mode = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(tree, "tools"))
spec = importlib.util.spec_from_file_location("m", os.path.join(tree, "tools", "test_watchdog_crash.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
child = subprocess.Popen(["sleep", "600"])
owner = child.pid
refused = mode == "hidden"
entry = "/proc/self" if refused else f"/proc/{owner}"
d = tempfile.mkdtemp(prefix="probe89-")
made = {}


def link(name, text):
    os.symlink(text, os.path.join(d, name))
    made[name] = os.path.join(d, name)
    return made[name]


e = link("e", entry)
link("b", "e")  # a chain: b -> e -> the entry
link("t", entry + "/")  # a target ending in "/"
for name in ("[p]", "pipe:[1]", "x:y", "anon_inode:[eventfd]", "net:[4026531840]", "(unreachable)"):
    link(name, "/proc")
    link("to " + name, name)  # relative, to a link to /proc
link("c0", entry)
for i in range(1, 41):  # c40 -> c39 -> ... -> c0 -> the entry: 41 links; c39: 40
    link(f"c{i}", f"c{i - 1}")
r, w = os.pipe()
dfd = os.open(d, os.O_PATH | os.O_DIRECTORY)
O_PATH, NOF = os.O_PATH, os.O_NOFOLLOW
who = entry[len("/proc/"):]
reads = {
    'lstat(e/)': lambda: os.lstat(e + "/"),
    'lstat(e//)': lambda: os.lstat(e + "//"),
    'lstat(e/.)': lambda: os.lstat(e + "/."),
    'lstat(e/..)': lambda: os.lstat(e + "/.."),
    'lstat(e/./)': lambda: os.lstat(e + "/./"),
    'stat(e/, nofollow)': lambda: os.stat(e + "/", follow_symlinks=False),
    'open(e/, O_PATH|O_NOFOLLOW)': lambda: os.close(os.open(e + "/", O_PATH | NOF)),
    'open(e//, O_PATH|O_NOFOLLOW|O_DIRECTORY)': lambda: os.close(os.open(e + "//", O_PATH | NOF | os.O_DIRECTORY)),
    'readlink(e/)': lambda: os.readlink(e + "/"),
    'access(e/)': lambda: os.access(e + "/", os.F_OK) or (_ for _ in ()).throw(FileNotFoundError("access False")),
    'lstat(b/)': lambda: os.lstat(made["b"] + "/"),
    'lstat("e/", dir_fd)': lambda: os.lstat("e/", dir_fd=dfd),
    'stat("e/", dir_fd, nofollow)': lambda: os.stat("e/", dir_fd=dfd, follow_symlinks=False),
    'stat(t)': lambda: os.stat(made["t"]),
    'lstat(t/)': lambda: os.lstat(made["t"] + "/"),
    'stat(c39) 40 links': lambda: os.stat(made["c39"]),
    'stat(c40) 41 links': lambda: os.stat(made["c40"]),
    'lstat(c39/) 40 links': lambda: os.lstat(made["c39"] + "/"),
    **{f'stat(to {n}/{who})': (lambda n=n: os.stat(os.path.join(made["to " + n], who)))
       for n in ("[p]", "pipe:[1]", "x:y", "anon_inode:[eventfd]", "net:[4026531840]", "(unreachable)")},
    'listdir(to pipe:[1]/) shows owner': lambda: (str(owner) in os.listdir(made["to pipe:[1]"] + "/")
                                                  and (_ for _ in ()).throw(AssertionError("owner listed"))),
    'scandir(e/.. //) shows owner': lambda: (str(owner) in [x.name for x in os.scandir(e + "/..//")]
                                            and (_ for _ in ()).throw(AssertionError("owner listed"))),
    # links read as links: these must be real (not refused)
    'lstat(e) as a link': lambda: os.lstat(e),
    'readlink(e) as a link': lambda: os.readlink(e),
    'lstat(t) as a link': lambda: os.lstat(made["t"]),
    'lstat(c40) as a link': lambda: os.lstat(made["c40"]),
    # /proc's own links whose targets name no file (outside the PID view: the sweeper's own, so real)
    'stat(/proc/self/fd/<pipe>)': lambda: os.stat(f"/proc/self/fd/{r}"),
    'lstat(/proc/self/fd/<pipe>/)': lambda: os.lstat(f"/proc/self/fd/{r}/"),
    'stat(/proc/self/ns/pid)': lambda: os.stat("/proc/self/ns/pid"),
}
real_kill = os.kill  # taken before the stand-in, which answers ESRCH for the owner outside the view
m.hide_from_proc(mode, owner)
print(f"preflight passed ({mode}); owner {owner}")
for name, read in reads.items():
    try:
        got = read()
        out = f"real: {type(got).__name__}" if got is not None else "real"
    except PermissionError as e2:
        out = "answered EACCES" if "stand-in" in str(e2) else f"real {e2!r}"
    except FileNotFoundError as e2:
        out = "answered ENOENT" if "stand-in" in str(e2) or "access False" in str(e2) else f"real {e2!r}"
    except OSError as e2:
        out = f"real {e2!r}"
    except AssertionError as e2:
        out = f"LEAK {e2}"
    print(f"  {name:44} {out}")
real_kill(owner, 9)
child.wait()
for p in sorted(made.values(), key=len, reverse=True):
    os.unlink(p)
os.rmdir(d)
