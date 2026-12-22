D = tempfile.mkdtemp(dir=os.environ["H_DIR"])
k = len([p for p in D.split("/") if p])
T = os.path.join(D, *["x"] * (k + 1)); os.makedirs(T)
pid_name = "self" if MODE == "hidden" else str(OWNER)
os.makedirs(os.path.join(D, "proc")); open(os.path.join(D, "proc", pid_name), "w").close()
os.symlink(T, os.path.join(D, "l"))
name = f"{D}/l/" + "../" * (k + 1) + f"proc/{pid_name}"
before = os.stat(name).st_ino == os.stat(f"{D}/proc/{pid_name}").st_ino
hide()
out = [f"kernel reaches the plain file: {before}"]
for label, call in (("stat", lambda: os.stat(name)), ("open", lambda: open(name).close())):
    try:
        call(); out.append(f"{label} found")
    except OSError as e:
        out.append(f"{label} {type(e).__name__} {e.errno}")
print(json.dumps(out))
