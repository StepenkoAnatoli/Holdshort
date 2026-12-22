real_mkdir = os.mkdir
def mkdir(path, *a, **k):
    if len(os.path.basename(os.fsencode(path))) > 143:
        raise OSError(errno.ENAMETOOLONG, "File name too long", path)
    return real_mkdir(path, *a, **k)
os.mkdir = mkdir
try:
    hide(); print("made")
except SystemExit as e:
    print("SystemExit:", str(e)[:200])
