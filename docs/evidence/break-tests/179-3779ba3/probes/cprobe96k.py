# cprobe96k.py FILE KIND: the kept counterexamples whose line the round-94 fix rewrote, re-anchored on its scratch commit
import sys

path, k = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as f:
    src = f.read()


def swap(old, new):
    global src
    assert src.count(old) == 1, (old[:60], src.count(old))
    src = src.replace(old, new)


if k == "st96-no-dirfd":  # k-no-dirfd on the fix: dir_fd ignored (relative to the working directory)
    swap('                                    values.get("dir_fd"), follow)\n',
         '                                    None, follow)\n')
elif k == "st96-follow-always":  # k-follow-always on the fix: the last part followed for every call
    swap("        as_link = real in (os.lstat, os.readlink)  # the last part not followed\n",
         "        as_link = False\n")
else:
    sys.exit(f"unknown {k}")
with open(path, "w", encoding="utf-8") as f:
    f.write(src)
