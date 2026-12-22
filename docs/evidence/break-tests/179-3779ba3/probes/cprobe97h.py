# cprobe97h.py FILE KIND: the regressions the break test's hypotheses name (H1, H7, H8), applied to a copy
import sys
path, k = sys.argv[1], sys.argv[2]
src = open(path, encoding="utf-8").read()
def swap(old, new):
    global src
    assert src.count(old) == 1, (k, old[:60], src.count(old))
    src = src.replace(old, new)
SWEEP = '    import fcntl\n    removed, failed = [], {}\n'
if k == "h1-blind":  # a sweep that will not sweep when /proc cannot be read
    swap(SWEEP, '    import fcntl\n    try:\n        os.stat("/proc/self")\n    except OSError:\n        return [], {}\n'
         '    removed, failed = [], {}\n')
elif k == "h1-pidns":  # a sweep that will not sweep outside the PID view, or in a PID namespace of its own
    swap(SWEEP, '    import fcntl\n    try:\n        if len(open("/proc/self/status").read().split("NSpid:")[1].split("\\n")[0].split()) > 1:\n'
         '            return [], {}\n    except (OSError, IndexError):\n        return [], {}\n    removed, failed = [], {}\n')
elif k == "h1-none":  # a sweep that removes nothing at all
    swap(SWEEP, '    import fcntl\n    return [], {}\n    removed, failed = [], {}\n')
elif k == "h7-tapfile":  # open()'s descriptor tap no longer hides
    swap('            if fd >= 0:\n                self.hidden = min((n for n in absolute(fd, False)[0] if hidden(n)), default="")\n',
         '            pass\n')
elif k == "h7-deep-fd":  # a descriptor past PATH_MAX read as no name
    swap('            if name is None:  # past PATH_MAX: the hidden entry (H4)\n                return {f"/proc/{owner}"}, ""\n',
         '            if name is None:  # past PATH_MAX: the hidden entry (H4)\n                return set(), ""\n')
elif k == "h8-hide-more":  # outside the PID view, more than the owner's entries hidden
    swap('        return refused or name == f"/proc/{owner}" or name.startswith(f"/proc/{owner}/")\n',
         '        return (refused or name == f"/proc/{owner}" or name.startswith(f"/proc/{owner}/")\n'
         '                or name.startswith("/proc/self/fd") or name == "/proc/locks")\n')
elif k == "h8-no-boundary":  # the owner's prefix hidden without its "/" boundary
    swap('        return refused or name == f"/proc/{owner}" or name.startswith(f"/proc/{owner}/")\n',
         '        return refused or name.startswith(f"/proc/{owner}")\n')
else:
    sys.exit(f"unknown {k}")
open(path, "w", encoding="utf-8").write(src)
print("cprobe97h:", k)
