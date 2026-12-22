hide()
de = [e for e in os.scandir("/dev") if e.name == "fd"]
out = {"DirEntry.is_dir": [e.is_dir() for e in de]}
out["os.path.isdir"] = os.path.isdir("/dev/fd")
try:
    out["DirEntry.stat"] = bool(de and de[0].stat())
except OSError as e:
    out["DirEntry.stat"] = f"{type(e).__name__} {e.errno}"
print(json.dumps(out))
