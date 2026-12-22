# deeplen92.py TREE MODE: the stand-in made (TREE's), then the length of its deep directory in characters and in
# bytes, found by descending its "d..." directories by descriptor (the fix of the break test of e195b9a names it by no
# link), and of the directory under it past PATH_MAX; then the link each holds, read by descriptor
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
owner = subprocess.Popen(["sleep", "60"])
kill, real_open, readlink, listdir = os.kill, os.open, os.readlink, os.listdir
by_path = os.O_PATH | os.O_DIRECTORY
before = set(listdir(tempfile.gettempdir()))
m.hide_from_proc(mode, owner.pid)
made = [d for d in set(listdir(tempfile.gettempdir())) - before if d.startswith("hide-from-proc-")][0]
name = os.path.join(tempfile.gettempdir(), made)
fd = real_open(name, os.O_RDONLY | os.O_DIRECTORY)
while True:
    down = [d for d in listdir(fd) if d.startswith("d")]
    if not down:
        break
    assert len(down) == 1, down
    nxt = real_open(down[0], os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
    os.close(fd)
    fd, name = nxt, os.path.join(name, down[0])
held = sorted(listdir(fd))
past = [d for d in held if d.startswith("e")]
under = real_open(past[0], os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd) if past else None
print(f"{mode}: TMPDIR {tempfile.gettempdir()!r}: deep directory {len(name)} characters, {len(os.fsencode(name))} bytes;"
      f" holds {held}, p -> {readlink('p', dir_fd=fd)!r}; under it {past[0][:1]}*{len(past[0]) if past else 0}"
      f" ({len(os.fsencode(os.path.join(name, past[0]))) if past else 0} bytes) holds {sorted(listdir(under)) if past else None}"
      f", p -> {readlink('p', dir_fd=under) if past else None!r}; links in the preflight's directory: "
      f"{sorted(d for d in listdir(os.path.join(tempfile.gettempdir(), made)) if not d.startswith('d'))}")
kill(owner.pid, 9)
owner.wait()
