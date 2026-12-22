tid = int(os.environ["H_TID"])
hide()
for p in (f"/proc/{OWNER}/status", f"/proc/{tid}/status"):
    try:
        tg = [l for l in open(p) if l.startswith("Tgid:")][0].split()[1]; print(p, "read, Tgid", "owner" if int(tg) == OWNER else tg)
    except OSError as e:
        print(p, type(e).__name__, e.errno)
