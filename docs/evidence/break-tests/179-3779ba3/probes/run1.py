# run1.py TREE MODE OWNER PROBE: PROBE (a file) run after loading TREE's test_watchdog_crash.py, with hide_from_proc(MODE,
# OWNER) made first unless MODE is "as it is" or "namespace" (the real condition: run this under unshare)
import importlib.util, errno, json, os, sys, tempfile
tree, MODE, OWNER, probe = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
sys.path.insert(0, os.path.join(tree, "tools"))
spec = importlib.util.spec_from_file_location("m", os.path.join(tree, "tools", "test_watchdog_crash.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
def hide():
    if MODE not in ("as it is", "namespace"):
        m.hide_from_proc(MODE, OWNER)
exec(open(probe).read())
