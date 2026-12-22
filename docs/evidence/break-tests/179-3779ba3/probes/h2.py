fd = os.open("/dev/null", os.O_RDONLY)
before = type(open(fd, closefd=False).name).__name__
hide()
f = open(fd, closefd=False)
after = type(f.name).__name__
tmp = type(tempfile.TemporaryFile().name).__name__
try:
    json.dumps({"name": f.name}); js = "json ok"
except TypeError as e:
    js = "json " + type(e).__name__
print(json.dumps([before, after, tmp, js]))
