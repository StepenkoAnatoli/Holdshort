# the effect of h7-tapfile and h8-hide-more: a descriptor of the owner's entry opened before the stand-in, read by open(fd);
# and /proc/self/fd listed (outside the PID view, the real condition shows it)
fd = os.open(f"/proc/{OWNER}/stat", os.O_RDONLY)
hide()
out = []
try:
    with open(fd, closefd=False) as f:
        out.append("open(fd) read " + str(len(f.read()) > 0))
except OSError as e:
    out.append(f"open(fd) {type(e).__name__} {e.errno}")
try:
    out.append(f"listdir /proc/self/fd {len(os.listdir('/proc/self/fd')) > 0}")
except OSError as e:
    out.append(f"listdir /proc/self/fd {type(e).__name__} {e.errno}")
print(json.dumps(out))
