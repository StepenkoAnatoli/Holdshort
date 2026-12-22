# the effect of h8-no-boundary: this process's own entry, when the owner's pid is a prefix of its pid
hide()
try:
    os.stat(f"/proc/{os.getpid()}"); print("own entry found")
except OSError as e:
    print(f"own entry {type(e).__name__} {e.errno}")
