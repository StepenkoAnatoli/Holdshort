hide()
pid = "self" if MODE == "hidden" else str(OWNER)
for p in (f"/proc/{pid}/stat", f"/proc/{pid}"):
    try:
        os.stat(p); print(p, "found")
    except OSError as e:
        print(json.dumps([p, type(e).__name__, e.errno, e.filename, e.strerror]))
