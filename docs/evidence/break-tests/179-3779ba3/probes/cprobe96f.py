# cprobe96f.py FILE KIND: each part of the round-94 fix undone, as the code would realistically regress
import sys

path, k = sys.argv[1], sys.argv[2]
src = open(path, encoding="utf-8").read()


def swap(old, new):
    global src
    assert src.count(old) == 1, (k, old[:60], src.count(old))
    src = src.replace(old, new)


if k == "m1-open-file-first":  # open()'s file converted by the stand-in before the real call (as 26acf2d did)
    swap('            given["opener"] = opener\n',
         '            if tap is None and hasattr(kind, "__fspath__"):\n'
         '                given["file"] = os.fspath(given["file"])\n            given["opener"] = opener\n')
elif k == "m2-buffer-as-given":  # 3.10: the buffer passed on, not its bytes as taken
    swap('                result = real(**values)\n',
         '                result = real(**({**values, slot: given[slot]} if isinstance(given[slot], bytearray) '
         'else values))\n')
elif k == "m3-mode-untapped":  # os.open's and os.access's mode left to the real call, in both calls
    swap('"mode": number_tap,', '"mode": lambda value, last: Given(value),')
elif k == "m4-follow-first":  # follow_symlinks converted before the real call
    swap('            taps = {}\n            for name in order:\n',
         '            if "follow_symlinks" in given:\n'
         '                given["follow_symlinks"] = bool(given["follow_symlinks"])\n'
         '            taps = {}\n            for name in order:\n')
elif k == "m5-no-fallback":  # FileIO's fallback to a name not offered
    swap('        def __fspath__(self):\n            self.name = os.fspath(self.given)',
         '        def fspath(self):\n            self.name = os.fspath(self.given)')
elif k == "m6-fd-first":  # open()'s descriptor converted before the real call
    swap('                tap = given["file"] = TapFile(given["file"])\n',
         '                tap = TapFile(given["file"])\n                given["file"] = tap.__index__()\n')
elif k == "m7-originals-again":  # the real call given the originals again, not what was taken
    swap('                result = real(**values)\n', '                result = real(**{**given, slot: path})\n')
elif k == "m8-stop-at-path":  # the call stopped at its path, the rest never taken
    swap('                last = name == order[-1]\n', '                last = name == order[0]\n')
elif k == "m9-no-bool-said":  # a bool descriptor not said (3.13 on)
    swap('    def descriptor(value):  # a descriptor by its __index__, a bool said as the real call says it (3.13 on)\n'
         '        if isinstance(value, bool) and bool_fd:\n',
         '    def descriptor(value):\n        if False:\n')
elif k == "m10-opener-unchecked":  # open()'s name not checked where FileIO opens it
    swap('                if hid:\n                    raise hidden_by(hid)\n', '                if False:\n'
         '                    raise hidden_by(hid)\n')
else:
    sys.exit(f"unknown {k}")
open(path, "w", encoding="utf-8").write(src)
print(f"cprobe96f: {k}")
