"""The user's checkout, for the checks the pre-commit hook points at it.

The stash-based pre-commit hook ran the whole gate in the user's checkout with HOME set to
it, its staged tree checked out there with the ignored files beside it. So the checks that
read data outside the committed tree resolved it from that checkout: a home directory
(tools/check_credential_hygiene.py, tools/check_app_db_secrets.py) was the checkout, and a
relative path in their environment (an app directory, a gh config directory, calibration
pack roots in tools/check_calibration_evidence.py) was taken from it. The hook now runs the
gate in a temporary worktree of the staged tree and names the user's checkout with
`--local-state-root`; tools/run_regression.py passes it to those checks as `--user-checkout`.

What the old HOME showed is split in two, and each check reads both:
  * the machine: every location where it is, resolved as in the user's checkout (adopt(),
    and anchored() for a list of paths). The working tree, untracked and ignored files
    included; locations outside the checkout are the machine's own.
  * the commit: each of those locations, for each of readings() (the environment as it is,
    without USERPROFILE, and without any variable that moves a location, each at its default
    place in the home, so that no variable takes the commit's home-relative files out of the
    audit), looked up as the filesystem would look it up in the stash-based hook's checkout
    (locate()): component by component, each entry below the checkout the commit's (the
    committed tree) or, where the commit has none, the checkout's own (untracked, ignored, its
    .git); a link the commit holds refused wherever the lookup would go through it or read it,
    as a checkout with core.symlinks=false holds it as a file of its target's text, and any
    other link followed; `..` after the links before it; the checkout entered by any name that
    reaches its directory and left by `..` above it.
    What the commit changes there (committed(), changes()) is read; a location where it changes
    nothing (outside the checkout, untracked, or where the working tree's own lookup succeeds and
    ends at the same entry: device and inode, never the names alone) is the machine's. A
    directory lists the commit's entries and the checkout's own (listing(), files_below()), and
    what is below it is decided entry by entry. Where the commit leads a location to a place it
    does not hold, which the working tree does not lead to, a check reads what is there too, or,
    where it cannot judge it as the commit's, refuses (elsewhere()).

adopt() makes the checkout the home inside the running check, after Python has started:
the interpreter's own setup (sys.path, the user site directory, the bytecode cache, which
macOS's python3 derives from HOME) keeps the environment the check was started with, as
for every other check of the gate, and only what the check itself reads (HOME, and the
paths named) changes. A git the check then starts reads the same environment, so the
check runs git as `git -C <checkout>` where git config is meant (see
check_credential_hygiene.py).

On Windows, where the hook runs under Git for Windows' bash, a path is taken as Windows takes it
(locate()): `..` and `.` by name before any lookup, as GetFullPathNameW() does, and a link's
relative target joined by name to the directory that holds the link. A form whose lookup this
module does not model there (a device or verbatim path, a drive-relative or current-drive path, a
name Windows changes or reserves, or a junction in the checkout) is refused as an error, never taken
for an absent file. On every platform, so is a name in the checkout shaped like a short 8.3 name,
and a name the commit holds that a file system may take for the one looked up, or any other name
the commit holds beside it where the checkout is on a file system whose naming is not modeled
(_no_other_spelling(), which says so and names the remedy).
"""

# No `from __future__ import annotations` here: check_calibration_evidence.py loads this file without entering it
# in sys.modules, and a dataclass cannot resolve string annotations then.
import errno
import fnmatch
import functools
import ntpath
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path


BREAKS = "[\x00-\x1f\x7f-\x9f\u2028\u2029]"
ALONE = "[\udc80-\udc9f]"     # a byte of a C1 control that belongs to no character


def one_line(text: str) -> str:
    """`text` as one line of a check's report: a control character or a line break, which a path may hold, is written
    escaped, or it would forge a line. So are the bytes of one that the locale could not decode (LC_ALL=C: U+2028 is
    three surrogates, and stdout writes them back as its bytes); the bytes of any other character stay."""
    def undecoded(run: re.Match) -> str:
        shown = []
        for ch in run[0].encode("utf-8", "surrogateescape").decode("utf-8", "surrogateescape"):
            raw = ch.encode("utf-8", "surrogateescape").decode("ascii", "surrogateescape")
            shown.append(ascii(raw)[1:-1] if re.match(f"{BREAKS}|{ALONE}", ch) else raw)
        return "".join(shown)
    text = re.sub(BREAKS, lambda c: ascii(c[0])[1:-1], text)
    return re.sub("[\udc80-\udcff]+", undecoded, text)


def adopt(checkout: Path, relative_from_checkout: tuple[str, ...]) -> None:
    """HOME=checkout, and each relative path among `relative_from_checkout` taken from it,
    as when the check ran in that checkout. An empty or unset variable is left as it is.
    The value is joined as a string (raw_path()), so a trailing slash or a last `.` stays: the
    filesystem takes either to require a directory, where pathlib would drop it.
    Raises ValueError, changing nothing, unless `checkout` is an absolute path to a directory."""
    checkout = Path(checkout)
    if not checkout.is_absolute() or not checkout.is_dir():
        raise ValueError(f"--user-checkout {str(checkout)!r} is not an absolute path to a directory")
    os.environ["HOME"] = str(checkout)
    for name in relative_from_checkout:
        value = os.environ.get(name)
        if value and not os.path.isabs(value):
            os.environ[name] = raw_path(value, checkout)


def raw_path(location: str | os.PathLike, checkout: Path) -> str:
    """`location` as the string the filesystem is given, a relative one taken from `checkout` by joining the
    strings: no component dropped, a trailing slash or a last `.` kept (each requires a directory there)."""
    raw = os.fspath(location)
    return raw if os.path.isabs(raw) else os.path.join(os.fspath(checkout), raw)


def readings(moving: tuple[str, ...]) -> list[dict]:
    """The environments a check resolves the commit's locations from, after adopt(): os.environ
    itself; the same without USERPROFILE (the home is the checkout on every platform); and the
    same without USERPROFILE or any of `moving`, the variables that move a location, so each is
    at its default place in the home too."""
    now = dict(os.environ)
    return [now,
            {k: v for k, v in now.items() if k != "USERPROFILE"},
            {k: v for k, v in now.items() if k != "USERPROFILE" and k not in moving}]


def anchored(value: str | os.PathLike, checkout: Path) -> Path:
    """A path from the environment as resolved in the checkout: a relative one is taken from it."""
    path = Path(value)
    return path if path.is_absolute() else Path(checkout) / path


MAX_LINKS = 32 if sys.platform == "darwin" else 40   # MAXSYMLINKS: links one lookup follows before ELOOP
_MISSING = (errno.ENOENT, errno.ENOTDIR)               # what git, gh and the OS take as "not there"
WINDOWS = sys.platform == "win32"
NOT_MODELED = "not modeled"                            # how the error of a lookup locate() refuses begins
_ON_WINDOWS = f"{NOT_MODELED} on Windows"              # ... and of one refused for what Windows alone does
_REPARSE_MOUNT_POINT = 0xA0000003                     # a junction (IO_REPARSE_TAG_MOUNT_POINT)
_REPARSE_NAME_SURROGATE = 0x20000000                  # a reparse point that names another path
_WINDOWS_SEPS = "\\/"
_WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])"
                               r" *(\..*)?")
_WINDOWS_REFUSED_CHARS = frozenset('<>"|?*:') | frozenset(map(chr, range(32)))
# A short 8.3 name of the form FAT and NTFS make for an entry beside its own name (`CONFIG~1`, `CO1A2B~1.JSO`), on
# every platform that mounts them. Not every short name: NTFS takes one of any 8.3 shape set by hand (`fsutil file
# setshortname`, which needs the restore privilege), a Samba share makes them by its own settings, and Linux's FAT
# driver mounted with `nonumtail` makes one with no `~` (`LONGFILE.TXT` for `longfilename.txt`); none is modeled
# (GPT review of 162c1b6, R27-F2), and no FAT volume is (_MODELED_FILE_SYSTEMS).
_SHORT_NAME = re.compile(r"[^.~]{0,7}~[0-9]{1,7}(\.[^.]{0,3})?")
# File systems whose naming _alike() models, by _file_system()'s name for them: which names are one entry's there
# follows from the names alone (case, Unicode form, ignored characters, trailing dots and spaces, short names of the
# _SHORT_NAME form). Not a network share's (SMB, NFS, AFP, WebDAV), whose server decides by its own settings (Samba
# mangles names and maps characters as it is set up to), nor a FUSE driver's, nor one this module does not know.
# Nor FAT's, on any platform: its short names need not take the _SHORT_NAME form (Linux's `nonumtail` mount option
# makes `LONGFILE.TXT` for `longfilename.txt`), and how a FAT volume was mounted is not established (GPT review of
# bc185f2, R28-F1). Nor an overlay's as it stands (_OVERLAY, below). Nor exFAT's on Linux: the driver turns
# names into the volume's UTF-16 by the character set its `iocharset` mount option names, which need not be UTF-8,
# and in a multibyte one (CP932) a byte Python reads as an ASCII character may be part of another character, so
# the ASCII characters _pattern() keeps are not established as the volume's; how it was mounted is not either
# (GPT review of 45a286d, R29-F1). macOS names exFAT `exfat` too, and its driver's encoding is not established
# either, so it is left out with it. Windows' exFAT is modeled: Windows hands it UTF-16 names itself.
_MODELED_FILE_SYSTEMS = frozenset({
    # Linux, statfs()'s f_type
    "ext2/ext3/ext4", "xfs", "btrfs", "tmpfs", "ramfs", "zfs", "f2fs", "bcachefs",
    # macOS, statfs()'s f_fstypename
    "apfs", "hfs",
    # Windows, GetVolumeInformationW()'s file system name, on a volume that is not remote
    "NTFS", "ReFS", "exFAT"})
# overlayfs, Docker's default for a container's own / and /tmp: it finds a name in its upper layer, then in each lower
# one, each a file system of its own whose type is not told from inside it (GPT review of bc185f2, R28-F4). Refusing
# it outright refused every commit there (Main's test of 4a278f3, B1). What the kernel's fs/overlayfs says, read at
# v4.4, v5.4, v5.10, v5.15, v6.1, v6.6, v6.12, v6.17, v6.18, v7.0 and master:
#   - what git checks out is written to the upper layer. A layer whose file system hashes or compares names its own
#     way is refused (ovl_dentry_weird(): FAT, exFAT, ...), save, from v6.18, casefolded directories, whose names
#     _alike() covers. An upper layer whose file system checks its names again at each use (NFS, SMB, FUSE) is refused
#     too, or, from v5.10 at the latest, taken only where it has RENAME_WHITEOUT, d_type and extended attributes
#     ("upper fs missing required features"), which NFS and SMB do not.
#   - a lower layer may be any other file system, a share or a FUSE driver among them, with names of its own rules.
#     The checkout shows what it holds, so _found_unlisted() asks there.
# So the model is for an overlay where _found_unlisted() finds nothing. Not covered: an upper layer on a FUSE driver
# that has those features, or on 9p mounted without a cache, whose server gives new files other names by rules
# _alike() does not have.
_OVERLAY = "overlay"
_REMEDY = ("use a clone on a file system of the machine's own (such as ext4, xfs, btrfs, tmpfs, APFS or NTFS; in a "
           "container, a volume), or, where the checkout named is a test's, set TMPDIR to a directory on one")
# GetDriveTypeW()'s answers: a remote volume is "remote"; a removable, fixed or RAM disk is the machine's own, and
# its file system names its type (GetVolumeInformationW()); any other answer (an unknown drive, a path with no
# volume root, a CD-ROM, one this module does not know) is refused (GPT review of bc185f2, R28-F3).
_DRIVE_TYPES = {0: "DRIVE_UNKNOWN", 1: "DRIVE_NO_ROOT_DIR", 2: "DRIVE_REMOVABLE", 3: "DRIVE_FIXED",
                4: "DRIVE_REMOTE", 5: "DRIVE_CDROM", 6: "DRIVE_RAMDISK"}
_DRIVE_REMOTE = 4
_OWN_DRIVES = frozenset({2, 3, 6})
_LINUX_MAGIC = {0xEF53: "ext2/ext3/ext4", 0x58465342: "xfs", 0x9123683E: "btrfs", 0x01021994: "tmpfs",
                0x858458F6: "ramfs", 0x794C7630: "overlay", 0x2FC12FC1: "zfs", 0xF2F52010: "f2fs",
                0xCA451A4E: "bcachefs", 0x4D44: "vfat", 0x2011BAB0: "exfat", 0xFE534D42: "smb2",
                0xFF534D42: "cifs", 0x517B: "smb", 0x6969: "nfs", 0x65735546: "fuse", 0x01021997: "9p",
                0x7366746E: "ntfs3", 0x5346544E: "ntfs"}

# Where Linux's struct statfs keeps f_type, by the machine os.uname() names: its first field, a `long` on these (the
# C unsigned long of the running Python, whose low 32 bits hold the magic, in its byte order: glibc's generic struct
# declares it `__fsword_t`, an int in a 32-bit build and a long in a 64-bit one), and an unsigned 32-bit int,
# big-endian, on s390 and s390x, where a `long` read gave f_bsize (GPT review of bc185f2, R28-F5). os.uname() names
# the kernel's machine, so a 32-bit Python on a 64-bit kernel (i686 on x86_64, armv7l on aarch64, ppc on ppc64, s390
# on s390x) reads by the 64-bit name, with its own 4-byte long: both layouts hold for it. `ppc` is 32-bit PowerPC,
# whose glibc has no struct statfs of its own (GPT review of 45a286d, R29-F2). musl's headers were not read. Any
# other machine's layout is not established, and _linux_f_type() raises there: among them ppcle, mips and mips64,
# sparc and sparc64, alpha, parisc, sh, m68k, big-endian ARM (armv7b, aarch64_be) and ARM names not listed (armv5tel).
_STATFS_LONG_F_TYPE = frozenset({"x86_64", "i386", "i486", "i586", "i686", "aarch64", "armv6l", "armv7l", "armv8l",
                                 "riscv64", "ppc", "ppc64", "ppc64le", "loongarch64"})
_STATFS_U32_BE_F_TYPE = frozenset({"s390", "s390x"})


def _linux_f_type(raw: bytes, machine: str, long_size: int, order: str) -> int:
    """statfs()'s f_type from the struct statfs `raw` filled on a Linux `machine` (os.uname()'s), with the running
    Python's C unsigned long `long_size` bytes in byte order `order`. Raises OSError for a machine whose layout is
    not established (_STATFS_LONG_F_TYPE, _STATFS_U32_BE_F_TYPE)."""
    if machine in _STATFS_U32_BE_F_TYPE:
        return int.from_bytes(raw[:4], "big")
    if machine in _STATFS_LONG_F_TYPE:
        return int.from_bytes(raw[:long_size], order) & 0xFFFFFFFF
    raise OSError(f"where statfs() puts f_type on {machine!r} is not modeled")


class NotModeled(ValueError):
    """A Windows path whose lookup this module does not model (windows_full())."""


def windows_full(raw: str, base: str, verbatim: bool = False) -> str:
    """`raw` as Windows takes it before any lookup (GetFullPathNameW()): absolute, a relative one joined to `base`
    (the checkout, or the directory that holds a link), `\\` its separator, `.` and `..` components taken out by
    name, repeated separators dropped; the root a drive (`C:\\`) or a UNC share (`\\\\server\\share\\`). Pure
    (ntpath), so it is the same on every platform. Raises NotModeled for a form whose lookup is not modeled: a device
    or verbatim path (`\\\\?\\`, `\\\\.\\`), which Windows takes without normalizing it, save, with `verbatim` (a
    link's target as os.readlink() gives it), `\\\\?\\C:\\...` and `\\\\?\\UNC\\...` already normal; a drive-relative
    path (`C:x`, `C:`) or one rooted on the current drive (`\\x`), which another directory than `base` resolves; a
    component Windows changes or reserves (one ending in `.` or a space, one holding `:` or a character Windows
    refuses, a device name such as NUL or COM1, with or without an extension)."""
    if len(raw) >= 4 and raw[0] in _WINDOWS_SEPS and raw[1] in _WINDOWS_SEPS and raw[2] in "?." \
            and raw[3] in _WINDOWS_SEPS:
        rest = raw[4:]
        if verbatim and raw[2] == "?" and re.match(r"[A-Za-z]:\\", rest):
            plain = rest
        elif verbatim and raw[2] == "?" and rest[:4].upper() == "UNC\\":
            plain = "\\\\" + rest[4:]
        else:
            raise NotModeled(f"{_ON_WINDOWS}: {raw!r} is a device or verbatim path, which Windows takes as it is")
        if ntpath.normpath(plain) not in (plain, plain.rstrip("\\")):
            raise NotModeled(f"{_ON_WINDOWS}: {raw!r} is a verbatim path that is not normal, which Windows takes as "
                             "it is")
        raw = plain
    drive, rest = ntpath.splitdrive(raw)
    if len(drive) == 2 and (not rest or rest[0] not in _WINDOWS_SEPS):
        raise NotModeled(f"{_ON_WINDOWS}: {raw!r} is relative to the current directory of drive {drive}")
    if not drive and raw[:1] in _WINDOWS_SEPS and raw[:1]:
        raise NotModeled(f"{_ON_WINDOWS}: {raw!r} is rooted on the current drive")
    if len(drive) > 2 and not re.fullmatch(r"[\\/]{2}[^\\/]+[\\/]+[^\\/]+", drive):
        raise NotModeled(f"{_ON_WINDOWS}: {raw!r} names no UNC share")
    for name in re.split(r"[\\/]", rest):
        if name in ("", ".", ".."):
            continue
        if name[-1] in ". " or _WINDOWS_REFUSED_CHARS & set(name) or _WINDOWS_RESERVED.fullmatch(name):
            raise NotModeled(f"{_ON_WINDOWS}: {raw!r} holds the name {name!r}, which Windows changes or reserves")
    return ntpath.normpath(raw if drive else ntpath.join(base, raw))


def _reparse(st: os.stat_result) -> str:
    """What lstat()'s `st` is as a link: "link" for a symbolic link (POSIX's, or Windows'), and on Windows "junction"
    for a junction (a directory to lstat(), as Python gives it) and "reparse" for any other reparse point that names
    another path, which Windows follows too; "" for none."""
    if stat.S_ISLNK(st.st_mode):
        return "link"
    tag = getattr(st, "st_reparse_tag", 0)
    if tag == _REPARSE_MOUNT_POINT:
        return "junction"
    return "reparse" if tag & _REPARSE_NAME_SURROGATE else ""


def _junction(path: Path) -> bool:
    """Whether the entry at `path`, not followed, is a junction (_reparse()). Raises OSError as lstat() does."""
    return _reparse(os.lstat(path)) == "junction"


def _plain_dir(st: os.stat_result) -> bool:
    """A directory that is not a link to one (no junction either)."""
    return stat.S_ISDIR(st.st_mode) and not _reparse(st)


@dataclass(frozen=True)
class Location:
    """Where a lookup of a path ends, as the filesystem would end it in the commit (locate())."""
    state: str               # "present", "missing", "dangling" (a last link that leads nowhere), or "error"
    path: Path               # what to read: in the committed tree, the user's checkout, or elsewhere on the
                             # machine; for "dangling", the link; for "missing" and "error", what was looked up
    holder: str              # who holds that entry: "commit", "checkout" (its own untracked or ignored entry,
                             # or its .git) or "machine" (outside the checkout)
    kind: str = ""           # present: "dir", "file" or "other"
    used_commit: bool = False  # an entry of the commit was on the way
    error: str = ""          # "error": the error the lookup raises (ELOOP, EACCES, ...)
    below: tuple[str, ...] | None = None  # a directory inside the checkout: its components below it


def _key(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


# The stat() fields _same_stat() compares: fields every platform gives, each with the meaning its platform gives it,
# in nanoseconds where Python gives both. st_ctime_ns is the time of the last metadata change on POSIX and the
# creation time on Windows (Python 3.12 deprecates that meaning there; GPT review of bfbd312, R26-F3). Not the
# access time, which reading the entry changes, nor the fields only some platforms give (st_blocks, st_blksize,
# st_rdev, st_flags, st_gen, st_birthtime, st_file_attributes, st_reparse_tag): two stat() results alike in these
# are one entry as far as this module tells, not proven one.
_SAME_STAT_FIELDS = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_uid", "st_gid", "st_size", "st_mtime_ns",
                     "st_ctime_ns")


def _same_stat(one: os.stat_result, other: os.stat_result) -> bool:
    """Whether two stat() results are of one entry, as far as stat() can tell: (device, inode) is not unique on every
    file system (GPT review of 4b9b2dc, R23-F1: ReFS file ids before Python 3.12), so the other _SAME_STAT_FIELDS must
    match as well (break test of 0387eb7). One entry stat()ed twice gives the same fields unless it changed in
    between, which this takes for another entry. Metadata alike is evidence of one entry, not proof (GPT review of
    08f6ac5, R25-F1: st_ctime_ns, the metadata change time or on Windows the creation time, is compared to the
    nanosecond, as the modification time is)."""
    return all(getattr(one, f) == getattr(other, f) for f in _SAME_STAT_FIELDS)


class _Refused(Exception):
    """A lookup that locate()'s walk refuses: `location` is what locate() returns for it."""

    def __init__(self, location: "Location"):
        super().__init__(location.error)
        self.location = location


def _refusals_returned(walk):
    @functools.wraps(walk)
    def returning(*args, **kwargs) -> "Location":
        try:
            return walk(*args, **kwargs)
        except _Refused as e:
            return e.location
    return returning


def _pattern(name: str) -> tuple[str | None, ...]:
    """`name` as _alike() compares it: each ASCII character lower-cased, and each run of other characters one
    wildcard (None), which stands for any string, the empty one too. The name's last run of dots, spaces and other
    characters is dropped where it holds dots and spaces alone (Windows drops them), and is one wildcard where it
    holds another character too: a file system that ignores that character keeps the dots before it (HFS+), and
    one that drops trailing dots may drop them once it is gone, and the wildcard stands for both (GPT review of
    162c1b6, R27-F1: the dots were dropped before the character was looked at, so `a.` and `a.` with a zero width
    non-joiner after it, one name to HFS+, were not alike). A name shaped like a short 8.3 name (_SHORT_NAME) is
    one wildcard alone, on every platform (it may be another name of any entry: a checkout on Linux or macOS may
    be on a FAT or NTFS volume; GPT review of 162c1b6, R27-F2, where only Windows took it so)."""
    if _SHORT_NAME.fullmatch(name):
        return (None,)
    end = len(name)
    while end and (name[end - 1] in " ." or not name[end - 1].isascii()):
        end -= 1
    out: list[str | None] = []
    for c in name[:end]:
        if c.isascii():
            out.append(c.lower())
        elif not out or out[-1] is not None:
            out.append(None)
    if not name[end:].isascii():
        out.append(None)                    # name[:end] ends with an ASCII character other than a dot or space
    return tuple(out)


def _alike(one: str, other: str) -> bool:
    """Whether a file system may take the names `one` and `other` for one: whether some string matches both
    _pattern()s. The model: a file system takes two names for one only where they are one after each ASCII letter
    is put in one case, each run of other characters is replaced by some string (none too) and trailing dots and
    spaces are dropped, or where one is a short name of the _SHORT_NAME form it made for the other. That covers
    matching by case, folded or upper-cased by a table of any Unicode version (APFS, HFS+, an NTFS volume's own
    table, ext4, f2fs and tmpfs casefold directories, ZFS), by Unicode form, decomposed or composed, and without
    characters it ignores (HFS+ ignores some; Linux's casefolding has ignored the default-ignorable ones). It does
    not cover a name a file system gives an entry by other rules: a short name set by hand or with no `~` (FAT
    mounted with `nonumtail`), or a network share's or FUSE driver's own naming; _no_other_spelling() refuses
    where the checkout is on a file system the model is not for (_MODELED_FILE_SYSTEMS; GPT review of 162c1b6,
    R27-F2, and of bc185f2, R28-F1). Which characters each file system folds,
    decomposes or ignores is not modeled (GPT review of bfbd312, R26-F1: three folds of the name missed the
    ignored characters and any volume's own table), so names alike here but distinct on every file system are
    refused all the same: a name of other characters alone is alike any name."""
    a, b = _pattern(one), _pattern(other)
    if None not in a and None not in b:
        return a == b
    # done[i][j]: some string matches both a[i:] and b[j:]; a wildcard takes the next item of the other, or none.
    done = [[False] * (len(b) + 1) for _ in range(len(a) + 1)]
    done[len(a)][len(b)] = True
    for i in range(len(a), -1, -1):
        for j in range(len(b), -1, -1):
            if i < len(a) and a[i] is None:
                done[i][j] = done[i + 1][j] or (j < len(b) and done[i][j + 1])
            elif j < len(b) and b[j] is None:
                done[i][j] = done[i][j + 1] or (i < len(a) and done[i + 1][j])
            elif i < len(a) and j < len(b):
                done[i][j] = a[i] == b[j] and done[i + 1][j + 1]
    return done[0][0]


def _file_system(path: Path) -> str:
    """The type of the file system the directory `path` is on: on Linux statfs()'s f_type, by its name where
    _LINUX_MAGIC has one (`0x...` where not); on macOS statfs()'s f_fstypename; on Windows `remote` for a volume
    GetDriveTypeW() says is one, else, for a drive of the machine's own (_OWN_DRIVES), GetVolumeInformationW()'s
    file system name. Raises OSError where it cannot be told (another platform, a call that fails, another drive
    type, a macOS result whose mount point is not on `path`'s device)."""
    try:
        import ctypes
    except ImportError as e:
        raise OSError(f"ctypes is not there ({e})") from e
    where = os.fspath(path)
    if WINDOWS:
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetVolumePathNameW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        k32.GetVolumePathNameW.restype = wintypes.BOOL
        k32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
        k32.GetDriveTypeW.restype = wintypes.UINT
        k32.GetVolumeInformationW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
                                              wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD)
        k32.GetVolumeInformationW.restype = wintypes.BOOL
        root = ctypes.create_unicode_buffer(32768)
        if not k32.GetVolumePathNameW(where, root, len(root)):
            raise ctypes.WinError(ctypes.get_last_error())
        drive = k32.GetDriveTypeW(root.value)
        if drive == _DRIVE_REMOTE:
            return "remote"
        if drive not in _OWN_DRIVES:
            raise OSError(f"GetDriveTypeW() gave {_DRIVE_TYPES.get(drive, drive)} for the volume {root.value!r} "
                          f"of {where!r}, not a drive of the machine's own whose file system names its type")
        name = ctypes.create_unicode_buffer(261)
        if not k32.GetVolumeInformationW(root.value, None, 0, None, None, None, name, len(name)):
            raise ctypes.WinError(ctypes.get_last_error())
        return name.value
    if sys.platform not in ("linux", "darwin"):
        raise OSError(f"which file system a directory is on is not told on {sys.platform}")
    libc = ctypes.CDLL(None, use_errno=True)
    call = libc["statfs$INODE64" if sys.platform == "darwin" and os.uname().machine == "x86_64" else "statfs"]
    call.argtypes = (ctypes.c_char_p, ctypes.c_void_p)
    call.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(4096)          # struct statfs: 120 bytes on Linux, 2168 on macOS
    if call(os.fsencode(where), buf) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), where)
    if sys.platform == "linux":
        magic = _linux_f_type(buf.raw, os.uname().machine, ctypes.sizeof(ctypes.c_ulong), sys.byteorder)
        return _LINUX_MAGIC.get(magic, f"0x{magic:x}")
    # macOS's struct statfs (64-bit inodes): f_fstypename[16] at 72, f_mntonname[1024] at 88. The mount point
    # need not be above the path's real name (/private/var is on /System/Volumes/Data, by a firmlink): it is
    # checked by device, which also catches a layout read wrong (_check_mount_point()).
    kind = buf.raw[72:88].split(b"\0", 1)[0].decode("ascii", "replace")
    _check_mount_point(os.fsdecode(buf.raw[88:1112].split(b"\0", 1)[0]), where)
    return kind


def _check_mount_point(mounted: str, where: str) -> None:
    """Raises OSError unless `mounted`, the mount point macOS's statfs() gave for the directory `where`, is an
    absolute path to a directory on `where`'s device: a layout read wrong gives some other string, and the device
    alone passed one that names a file on that device (GPT review of bc185f2)."""
    if not mounted.startswith("/"):
        raise OSError(f"statfs() gave {mounted!r} as the mount point of {where!r}, not an absolute path")
    st = os.stat(mounted)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"statfs() gave {mounted!r} as the mount point of {where!r}, not a directory")
    if st.st_dev != os.stat(where).st_dev:
        raise OSError(f"statfs() gave {mounted!r} as the mount point of {where!r}, on another device")


def _landing(checkout: Path, pos: list[str]) -> Path:
    """The directory of the checkout's own that the commit's entries in `pos` land on: the deepest of the checkout
    and its directories along `pos` that is a plain directory (_plain_dir()). A directory the working tree lacks, or
    holds as a link, the commit's checkout makes in the one above it. Raises OSError where a directory on the way
    cannot be looked up for another reason than that nothing is there (_MISSING): an I/O error, a directory that
    may not be searched, a stale handle (GPT review of bc185f2, R28-F2: each was taken for nothing there, and the
    file system above it asked in its place)."""
    where = checkout
    for name in pos:
        try:
            st = os.lstat(where / name)
        except OSError as e:
            if e.errno in _MISSING:
                break
            raise
        if not _plain_dir(st):
            break
        where = where / name
    return where


def _found_unlisted(where: Path, names: list[str]) -> str | None:
    """The first of `names` that a lookup in the directory `where` finds and its listing does not have: a name the
    file system gives an entry listed under another one. None where there is no such name, or no directory `where`.
    Raises OSError where that cannot be told. Reads only: nothing is made in the user's checkout."""
    try:
        listed = set(os.listdir(where))
    except OSError as e:
        if e.errno in _MISSING:
            return None
        raise
    for name in names:
        if name in listed:
            continue
        try:
            os.lstat(where / name)
        except OSError as e:
            if e.errno in _MISSING:
                continue
            raise
        return name
    return None


def _no_other_spelling(name: str, pos: list[str], checkout: Path, tree: Path) -> None:
    """Refuses (_Refused) the lookup of `name` in the directory `pos` where the commit's tree holds an entry
    there under another name that a file system may take for `name` (_alike(): `.Config` for `.config`). The
    committed tree is looked up by exact name: with the checkout on a file system that matches names without
    regard to case and the gate's worktree (TMPDIR) on one that matches them exactly, the stash-based hook's
    checkout held the commit's `.Config/gh/hosts.yml` where gh reads `.config/gh/hosts.yml`, the lookup found
    none in the commit, took the checkout's own entry (the commit's file, folded) for the working tree's or found
    nothing, and the commit's run passed clean (break test of 08f6ac5, H1). Which file system takes which names
    for one is not modeled, so the lookup is refused wherever the commit holds such a name, and the caller fails
    closed. Where the checkout's directory there is on a file system whose naming the model is not for (a network
    share, a FUSE driver, FAT, one _file_system() cannot tell, or a directory _landing() cannot tell;
    _MODELED_FILE_SYSTEMS; an overlay where a lookup there finds a name its listing does not have, _OVERLAY), any
    other name the commit holds there may be taken for `name`, and the lookup is refused wherever it holds one (GPT
    review of 162c1b6, R27-F2: a Samba share mangles names and maps characters by its own settings; of bc185f2,
    R28-F1: a FAT volume mounted with `nonumtail` gives short names with no `~`, R28-F2, and R28-F4: an overlay's
    layers are file systems of their own). That refusal names the file system and the remedy."""
    try:
        held = os.listdir(tree.joinpath(*pos))
    except OSError as e:
        if e.errno in _MISSING:
            return
        raise _unread(e, tree.joinpath(*pos, name)) from e
    others = sorted(o for o in held if o != name)
    if not others:
        return
    try:
        landing = _landing(checkout, pos)
    except OSError as e:
        kind, remedy = "", ""
        said = (f"which directory of the checkout the commit's entries in {checkout.joinpath(*pos)} land "
                f"on, and so which file system's naming applies, cannot be told ({e})")
    else:
        remedy = f"; {_REMEDY}"
        try:
            kind = _file_system(landing)
        except OSError as e:
            kind, why = "", f"a file system whose type cannot be told ({e})"
        else:
            why = f"a file system of type {kind!r}"
        said = (f"{landing} is on {why}, whose naming is not modeled (a network share's server, a FUSE driver or a "
                "FAT volume's short names decide which names are one)")
        if kind == _OVERLAY and landing == checkout.joinpath(*pos) and not any(_alike(o, name) for o in others):
            try:
                hidden = _found_unlisted(landing, [name, *others])
            except OSError as e:
                kind, said = "", f"{landing} is on {why}, and whether a layer of it names by its own rules cannot be " \
                                 f"told ({e})"
            else:
                if hidden is not None:
                    kind, said = "", (f"{landing} is on {why}, a layer of which names by rules that are not modeled: "
                                      f"a lookup of {hidden!r} there finds an entry its listing does not have")
    if kind not in _MODELED_FILE_SYSTEMS and kind != _OVERLAY:
        raise _Refused(Location("error", tree.joinpath(*pos, others[0]), "commit", used_commit=True,
                                error=f"{NOT_MODELED}: {said}, and the commit holds {others[0]!r} in "
                                      f"{checkout.joinpath(*pos)}, which it may take for {name!r}{remedy}"))
    for other in others:
        if _alike(other, name):
            raise _Refused(Location("error", tree.joinpath(*pos, other), "commit", used_commit=True,
                                    error=f"{NOT_MODELED}: the commit holds {other!r} in {checkout.joinpath(*pos)}, "
                                          f"a name a file system may take for {name!r} (one that matches names "
                                          "without regard to case or Unicode form, or ignores some characters), "
                                          f"so which entry a lookup of {name!r} there finds cannot be told"))


def _unread(e: OSError, where: Path) -> _Refused:
    """The lookup of `where` in the commit's tree, which failed other than as "not there" (EIO, EACCES, EMFILE,
    ...): refused as the commit's, so changes() counts it as a change and the caller fails closed. Raised as it
    was, locate() took it for a failure of the machine's with no entry of the commit on the way (_failed()),
    changes() for no change, and the commit's run passed clean with the commit's key file unread (break test of
    a7ec5f9, H2). Its message is not the error's own: the stash-based hook's checkout, which holds the commit's
    entry, does not raise it, so it is never taken for an EACCES that git skips (access_refused())."""
    return _Refused(Location("error", where, "commit", used_commit=True,
                             error=f"the commit's tree cannot be read at {where} ({e.strerror or e})"))


def _entry(name: str, pos: list[str], checkout: Path, tree: Path) -> tuple[Path, str, os.stat_result]:
    """The entry `name` in the directory `pos` (components below the checkout) as the stash-based hook's
    checkout held it: the commit's (the committed tree), else the checkout's own untracked or ignored one,
    where the checkout has that directory itself (not through a link of its own, which the commit replaced).
    .git and all below it are always the checkout's: no commit holds one, and the committed tree's is its own
    worktree file. Raises OSError as lstat() does for the checkout's, and _Refused where the commit holds the name
    under another spelling (_no_other_spelling()) or its tree cannot be read there (_unread())."""
    if all(c.lower() != ".git" for c in (*pos, name)):
        _no_other_spelling(name, pos, checkout, tree)
        where = tree.joinpath(*pos, name)
        try:
            return where, "commit", os.lstat(where)
        except OSError as e:
            if e.errno not in _MISSING:
                raise _unread(e, where) from e
    for i in range(1, len(pos) + 1):
        if not _plain_dir(os.lstat(checkout.joinpath(*pos[:i]))):
            raise FileNotFoundError(errno.ENOENT, "not a directory of the checkout's own", str(checkout.joinpath(*pos[:i])))
    where = checkout.joinpath(*pos, name)
    return where, "checkout", os.lstat(where)


@_refusals_returned
def locate(location: str | os.PathLike, checkout: Path, tree: Path, follow: bool = True) -> Location:
    """Look `location` up as the filesystem would in the user's checkout with the commit in it (the stash-based
    hook's view): component by component from the root, each entry below the checkout taken from `tree` (the
    commit) and, where the commit has none, from `checkout` itself (its untracked and ignored files, its .git).
    A link the commit holds is refused (an "error" whose message begins with NOT_MODELED) wherever the lookup
    would go through it or end at it, its target never read: a checkout with core.symlinks=false holds it as a
    regular file of its target's text, which git lets be anything (`git add` of a file over a link keeps the link's
    mode), so which entry a checkout of the commit holds there cannot be told (break test of a03f4bb, H2). Any
    other link (the checkout's own, the machine's) is followed with its own target; `..` is taken after the links
    before it, so `link/..` is the link target's parent; the checkout is entered wherever the walk reaches its
    directory, by any name (a link to it, /var for /private/var, another case), and left by `..` above it; anything
    else is the machine's, as it is. A relative `location` is taken from `checkout`. With follow=False a last link,
    the commit's too, is not followed: it is "present", of kind "link" (a walk lists it, and a later lookup that
    reads it refuses it). A trailing slash or a last `.` component, in `location` given as a
    string or in a link's target, requires a directory there, as the filesystem requires one (_wants_dir()).
    On Windows (WINDOWS), `..` is taken by name, as Windows takes it: `location` is made absolute and normal first
    (windows_full()), and a link's relative target is joined by name to the directory that holds the link, as the
    walk reached it, before the walk goes on from the root of what that gives; a junction outside the checkout is
    followed as a link to its target. Refused as an "error" whose message begins with NOT_MODELED, never taken
    for nothing there: a form windows_full() does not model, in `location` or in a link's target; a junction, or
    another reparse point that names a path, in the checkout (the stash-based hook's checkout would hold the
    commit's entry there); and a trailing separator or `.` after a file. On every platform: a name in the
    checkout shaped like a short 8.3 name (_SHORT_NAME: the committed tree may give it to another entry, and a
    checkout anywhere may be on a FAT or NTFS volume); every lookup in a checkout the file system
    gives no inode (0) is refused the same way: the walk could not tell the checkout's directory from another; so
    is a lookup that meets a directory with the checkout's identity that is not the checkout, or the checkout by its
    name with another identity (at_home()); and so is a lookup of a name below the checkout that the commit holds
    under another spelling a file system may take for it (`.Config` for `.config`), or under any other name where
    the checkout is on a file system whose naming is not modeled (_no_other_spelling())."""
    raw = os.fspath(location)
    checkout, tree = Path(checkout), Path(tree)
    if WINDOWS:
        try:
            location = Path(windows_full(raw, str(checkout)))
        except NotModeled as e:
            return Location("error", Path(raw_path(raw, checkout)), "machine", error=str(e))
    else:
        location = Path(raw)
        if not location.is_absolute():
            location = checkout / location
    home_st = os.stat(checkout)
    if home_st.st_ino == 0:
        # the walk knows the checkout by its identity (device, inode) alone, and a file system that gives no inode (0,
        # as some Windows file systems do) gives every directory the checkout's: the walk took the root for the
        # checkout, looked the commit up below it, found nothing, and the commit's key file passed (break test of
        # 4b9b2dc). Refused, so the caller fails closed (changes()).
        return Location("error", Path(raw_path(raw, checkout)), "machine",
                        error=f"{NOT_MODELED}: the file system gives the checkout {checkout} no inode (0), so where a "
                              "lookup enters it cannot be told")
    home = _key(home_st)
    home_real = os.path.realpath(checkout)

    def at_home(where: Path, st: os.stat_result, used: bool) -> bool:
        """Whether the directory at `where` (a path without links), whose stat() is `st`, is the checkout's: it has
        the checkout's identity, and it is the checkout by its resolved name or, where the names differ (the
        checkout reached through a bind mount), by the other fields _same_stat() compares. A directory with
        the checkout's identity that is neither is refused (_Refused), so the caller fails closed: a file system
        whose ids are not unique gave the checkout's parent the checkout's, the walk took the parent for the
        checkout, looked the commit up below it, found nothing, and the commit's key file passed (break test of
        0387eb7, H1). So is the checkout itself, by its resolved name, with another identity than the one this
        lookup started with: a file system whose ids change from one lookup to the next (or a checkout replaced
        meanwhile) made the walk take it for the machine's directory, read the working tree there, and the commit's
        key file passed (break test of 08f6ac5, H2)."""
        if _key(st) != home:
            if os.path.realpath(where) == home_real:
                raise _Refused(Location("error", where, "machine", used_commit=used,
                                        error=f"{NOT_MODELED}: {where} is the checkout {checkout} by name, but its "
                                              "identity (device, inode) is not the one this lookup started with, so "
                                              "where a lookup enters the checkout cannot be told"))
            return False
        if os.path.realpath(where) == home_real or _same_stat(st, home_st):
            return True
        raise _Refused(Location("error", where, "machine", used_commit=used,
                                error=f"{NOT_MODELED}: {where} has the identity (device, inode) of the checkout "
                                      f"{checkout} but is another directory, so where a lookup enters the checkout "
                                      "cannot be told"))

    todo = list(location.parts[1:]) + _wants_dir(raw)
    cur = Path(location.anchor)     # outside the checkout: the directory reached, a path without links
    pos: list[str] | None = None    # inside: the components below the checkout
    entered = cur                   # the checkout's directory as the walk reached it (Windows joins by name from it)
    if at_home(cur, os.stat(cur), False):
        pos = []
    links, used = 0, False
    final_link: tuple[Path, str] | None = None
    while todo:
        name = todo.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            if pos:
                pos.pop()
                continue
            cur = Path(os.path.realpath(checkout)).parent if pos is not None else cur.parent
            pos = [] if at_home(cur, os.stat(cur), used) else None
            entered = cur
            continue
        if pos is not None and _SHORT_NAME.fullmatch(name):
            return Location("error", checkout.joinpath(*pos, name), "checkout", used_commit=used,
                            error=f"{NOT_MODELED}: {name!r} may be a short 8.3 name (FAT and NTFS make one for an "
                                  "entry, on every platform that mounts them), which the commit's tree and the "
                                  "checkout can give to different entries")
        try:
            if pos is None:
                where, holder, st = cur / name, "machine", os.lstat(cur / name)
            else:
                where, holder, st = _entry(name, pos, checkout, tree)
        except OSError as e:
            where = (cur if pos is None else checkout.joinpath(*pos)) / name
            return _failed(e, where, final_link, used)
        used = used or holder == "commit"
        linked = _reparse(st)
        if linked == "reparse" or linked == "junction" and pos is not None:
            return Location("error", where, holder, used_commit=used,
                            error=f"{_ON_WINDOWS}: {where} is a {linked if linked == 'junction' else 'reparse point'} "
                                  + ("in the checkout, where the stash-based hook's checkout held the commit's entry"
                                     if pos is not None else "that names another path, which this lookup does not "
                                     "follow"))
        if linked:
            links += 1
            if links > MAX_LINKS:
                return Location("error", where, holder, used_commit=used, error=os.strerror(errno.ELOOP))
            if not todo and not follow:
                return Location("present", where, holder, "link", used)
            if holder == "commit":
                # A checkout with core.symlinks=false holds the commit's link as a file of its target's text, and
                # git can store any text there (`git add` of a file over a link keeps mode 120000): the walk followed
                # the link, which led nowhere, while that checkout held the credential line itself (break test of
                # a03f4bb, H2). Which entry a checkout of the commit holds here cannot be told, so the link is
                # refused wherever a lookup would go through it or read it; its target is never read nor shown.
                return Location("error", where, "commit", used_commit=True,
                                error=f"{NOT_MODELED}: {checkout.joinpath(*pos, name)} is a link in the commit, "
                                      "which a checkout with core.symlinks=false holds as a file of the link's "
                                      "target text: what a checkout of the commit holds there cannot be told")
            if not todo and final_link is None:
                final_link = (where, holder)
            # the checkout's own link or the machine's: the commit's is refused above, before its target is read, so
            # a readlink() error on one (GPT review of 7e8cebe, R32-F3) is no longer met
            raw_target = os.readlink(where)
            if WINDOWS:             # joined by name to the directory that holds the link, then walked from its root
                try:
                    full = windows_full(raw_target, str(cur if pos is None else entered.joinpath(*pos)), verbatim=True)
                except NotModeled as e:
                    return Location("error", where, holder, used_commit=used, error=f"{e} (the target of {where})")
                target = Path(full)
                todo = list(target.parts[1:]) + _wants_dir(raw_target) + todo
                cur = entered = Path(target.anchor)
                pos = [] if at_home(cur, os.stat(cur), used) else None
                continue
            target = Path(raw_target)
            if target.is_absolute():
                todo = list(target.parts[1:]) + _wants_dir(raw_target) + todo
                cur = Path(target.anchor)
                pos = [] if at_home(cur, os.stat(cur), used) else None
            else:
                todo = list(target.parts) + _wants_dir(raw_target) + todo
            continue
        if stat.S_ISDIR(st.st_mode):
            if pos is None:
                cur = where
                if at_home(where, st, used):
                    pos, entered = [], where
            else:
                pos.append(name)
            continue
        if WINDOWS and todo and all(n == "." for n in todo):
            return Location("error", where, holder, used_commit=used,
                            error=f"{_ON_WINDOWS}: a trailing separator or `.` after the file {where}")
        if todo:
            return _failed(NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR)), where, final_link, used)
        return Location("present", where, holder, "file" if stat.S_ISREG(st.st_mode) else "other", used)
    if pos is None:
        return Location("present", cur, "machine", "dir", used)
    if not pos:
        return Location("present", tree, "commit", "dir", True, below=())
    try:
        where, holder, st = _entry(pos[-1], pos[:-1], checkout, tree)
    except OSError as e:
        return _failed(e, checkout.joinpath(*pos), None, used)
    return Location("present", where, holder, "dir", used or holder == "commit", below=tuple(pos))


def _wants_dir(raw: str) -> list[str]:
    """["."] where the path `raw` ends in a separator or in a `.` component, else []. pathlib drops both, but the
    filesystem takes either to require a directory at the entry before it: `file/` and `file/.` are ENOTDIR where
    `file` is a file. Left at the end of the walk, the "." makes locate() refuse a file before it (ENOTDIR),
    follow a link before it, and pass a directory."""
    for sep in filter(None, (os.altsep,)):
        raw = raw.replace(sep, os.sep)
    return ["."] if raw.rsplit(os.sep, 1)[-1] in ("", ".") else []


def _failed(e: OSError, where: Path, final_link: tuple[Path, str] | None, used: bool) -> Location:
    if e.errno in _MISSING:
        if final_link is not None:
            return Location("dangling", final_link[0], final_link[1], used_commit=used)
        return Location("missing", where, "machine", used_commit=used)
    return Location("error", where, "machine", used_commit=used, error=e.strerror or str(e))


def _same_entry(one: str | os.PathLike, other: str | os.PathLike) -> bool:
    """Whether both lookups succeed, links followed, and end at the same filesystem entry: by the same resolved
    name (os.path.realpath(), once both lookups have succeeded), or by stat() (device and inode, and the other
    fields _same_stat() compares) where the names differ (a bind mount). An entry written between the two stat()
    calls, by the same name, is the same entry: _same_stat() alone took it for another, and the run refused the
    commit for an entry "staged differently" that was not (break test of 08f6ac5, H3).
    A lookup that fails (not there, ENOTDIR on the way, a loop, no permission) is the same as nothing: a
    lexical or non-strict comparison of the names (os.path.realpath()) would take `file/../x` for `x`, where
    the lookup fails at `file`. Where the file system gives either lookup no inode (0, as some Windows file systems
    do), the entries are not the same: an identity it does not give cannot be told from another's (break test of
    4b9b2dc; GPT review of bfbd312, R26-F2: only the first lookup's inode was asked for)."""
    try:
        first, second = os.stat(one), os.stat(other)
    except OSError:
        return False
    return first.st_ino != 0 and second.st_ino != 0 and (os.path.realpath(one) == os.path.realpath(other)
                                                          or _same_stat(first, second))


def changes(location: str | os.PathLike, loc: Location, checkout: Path) -> bool:
    """Whether the commit changes what is read at `location`, where locate() found `loc`: an entry of the commit is
    on the way, and the way does not end at an entry that the working tree's own lookup of `location` reaches as
    well (which the run on the user's checkout reads): both lookups succeed and end at the same entry
    (_same_entry()). Where the working tree's lookup fails, or ends elsewhere, the commit changes it. A lookup
    that locate() refuses as one it does not model (an "error" whose message begins with NOT_MODELED) counts as
    a change whether or not an entry of the commit was on the way before the refusal: what lies past it is not
    known, so whether the commit changes it cannot be told, and the caller fails closed on it (GPT review of
    0298984, R21-F1). The run on the user's checkout reads the working tree, never the commit."""
    if loc.state == "error" and loc.error.startswith(NOT_MODELED):
        return True
    if not loc.used_commit:
        return False
    return not (loc.state == "present" and loc.holder != "commit"
                and _same_entry(loc.path, raw_path(location, checkout)))


def committed(location: str | os.PathLike, checkout: Path, tree: Path) -> Location | None:
    """locate(), where the commit changes what is read at `location` (changes()); None where it does not: the
    location is the machine's, or the checkout's own untracked files, or the commit leads to where the working
    tree leads as well. The run on the user's checkout reads those."""
    loc = locate(location, checkout, tree)
    return loc if changes(location, loc, checkout) else None


def same_place(location: str | os.PathLike, loc: Location, checkout: Path, tree: Path) -> bool:
    """Whether the working tree's lookup of `location` succeeds and ends at the entry locate()'s `loc` names (the
    checkout's own directory, for one inside it), as _same_entry() decides: a directory there is the one the run
    on the user's checkout lists."""
    place = Path(checkout).joinpath(*loc.below) if loc.below is not None else loc.path
    return _same_entry(place, raw_path(location, checkout))


def _own_dir(checkout: Path, below: tuple[str, ...]) -> bool:
    """The checkout has this directory itself: every component a directory, none a link."""
    try:
        return all(_plain_dir(os.lstat(checkout.joinpath(*below[:i]))) for i in range(1, len(below) + 1))
    except OSError as e:
        if e.errno in _MISSING:
            return False
        raise


def _stat_if_there(path: Path, follow: bool) -> os.stat_result | None:
    """os.stat() (or os.lstat()) of `path`; None where nothing is there (ENOENT, or ENOTDIR on the way). Any other
    error is raised: what is there and cannot be looked up is not absent."""
    try:
        return os.stat(path) if follow else os.lstat(path)
    except OSError as e:
        if e.errno in _MISSING:
            return None
        raise


def _unlisted(location: str | os.PathLike, loc: Location) -> OSError:
    return OSError(errno.EIO, f"whether {location} is a directory cannot be told: its lookup fails ({loc.error})")


def listing(location: str | os.PathLike, checkout: Path, tree: Path) -> list[str]:
    """The names in the directory at `location` as the stash-based hook's checkout held it (locate()): inside the
    checkout, the commit's entries and the checkout's own untracked and ignored ones; elsewhere, the directory's.
    [] when nothing is there or it is not a directory. Raises OSError where it cannot be told: a lookup that fails
    (a loop, no permission), or a directory that cannot be listed. A failure is never an empty listing."""
    loc = locate(location, checkout, tree)
    if loc.state == "error":
        raise _unlisted(location, loc)
    if loc.state != "present" or loc.kind != "dir":
        return []
    if loc.below is None:
        return sorted(os.listdir(loc.path))
    names: set[str] = set()
    if not any(c.lower() == ".git" for c in loc.below):
        mine = tree.joinpath(*loc.below)
        st = _stat_if_there(mine, follow=False)
        if st is not None and stat.S_ISDIR(st.st_mode):
            names |= {n for n in os.listdir(mine) if loc.below or n.lower() != ".git"}
    if _own_dir(checkout, loc.below):
        own = checkout.joinpath(*loc.below)
        st = _stat_if_there(own, follow=True)
        if st is not None and stat.S_ISDIR(st.st_mode):
            names |= set(os.listdir(own))
    return sorted(names)


# Whether this platform's Path.rglob() folds case when it matches a name: pathlib's own test (the platform's
# os.path.normcase() changes "Aa"). True on Windows, False elsewhere, macOS included, whatever its file system does.
NAMES_FOLD_CASE = os.path.normcase("Aa") != "Aa"


def name_matches(name: str, pattern: str) -> bool:
    """Whether the file name `name` matches the glob `pattern` as this platform's Path.rglob() matches it: the
    pattern translated by fnmatch, matched with re.IGNORECASE where NAMES_FOLD_CASE (Windows), as Path.rglob()
    does on Python 3.10 to 3.13, and exactly elsewhere. Every walk that decides which entries match a pattern uses
    it (files_below() in the commit, check_app_db_secrets.store_files() on the machine), so the run on the
    user's checkout and the run on the commit never take one name differently. With fnmatch.fnmatchcase() in the
    commit's walk and fnmatch.fnmatch() in the machine's, a DESKTOP-V2.DB the commit holds went unscanned on
    Windows, where the machine's walk took the same name for a store."""
    return re.fullmatch(fnmatch.translate(pattern), name, re.IGNORECASE if NAMES_FOLD_CASE else 0) is not None


def walk_identity(path: str | os.PathLike) -> tuple[int, int] | None:
    """The identity (device, inode) of the directory at `path`, links and junctions followed, for a walk's
    ancestry (files_below(), check_app_db_secrets.store_files()): a directory whose identity is that of one above
    it is a cycle (a junction or a link back up). None where the file system gives no inode (0, as some Windows
    file systems do), so no directory is taken for another. Raises OSError as os.stat() does."""
    st = os.stat(path)
    return None if st.st_ino == 0 else _key(st)


def cycle(directory: str | os.PathLike, here: tuple[int, int] | None, above: dict) -> OSError | None:
    """ELOOP where `directory`, whose identity is `here` (walk_identity()), is a directory above it in the walk
    (`above`: identity to path, along the walk's own ancestry only, so a directory two junctions name that is not
    above them is walked under each); else None."""
    if here is None or here not in above:
        return None
    return OSError(errno.ELOOP, f"{directory} leads back to {above[here]}, a directory above it (through a "
                                "junction or a link), so a walk would only go round it")


def files_below(location: str | os.PathLike, checkout: Path, tree: Path, pattern: str) -> list[Path]:
    """Path.rglob(pattern) on the directory at `location`, as the stash-based hook's checkout held it: every
    entry below it whose name matches (name_matches(), as Path.rglob() matches it on this platform), by its name
    under `location` (read it with locate() or committed()),
    descending into directories, not into links to them, as Path.rglob() descends: where DirEntry.is_dir(
    follow_symlinks=False) is true. On Windows that is true for a junction too (Python's lstat() takes one for a
    directory), so a junction outside the checkout, which locate() follows as a link, is descended into as well
    (_junction()), and what is below it is looked up through it, as the stash-based hook's checkout held it; one
    in the checkout is refused (locate()). The machine's walk (check_app_db_secrets.store_files()) descended
    into such a junction and this one did not, so a store the commit holds below a junction into the checkout
    went unscanned (GPT review of 0298984, R21-F2). Raises OSError where a directory cannot be listed, or an
    entry below it cannot be looked up, so cannot be told a directory or not (Path.rglob() passes over both,
    and would leave what is below them unread). Raises OSError (ELOOP) where a directory is one above it in the
    walk (cycle()): a junction that leads back up was walked round until locate() met MAX_LINKS (GPT review of
    ec2a8f0, R22-F2)."""
    found: list[Path] = []

    def visit(directory: Path, above: dict) -> None:
        loc = locate(directory, checkout, tree)
        here = walk_identity(loc.path) if loc.state == "present" else None
        looped = cycle(directory, here, above)
        if looped is not None:
            raise looped
        below = above if here is None else {**above, here: directory}
        for name in listing(directory, checkout, tree):
            child = directory / name
            if name_matches(name, pattern):
                found.append(child)
            here = locate(child, checkout, tree, follow=False)
            if here.state == "error":
                raise _unlisted(child, here)
            if here.kind == "dir" or here.kind == "link" and here.holder == "machine" and _junction(here.path):
                visit(child, below)

    visit(Path(location) if Path(location).is_absolute() else Path(checkout) / location, {})
    return sorted(found)


def elsewhere(where: Path, loc: Location, checkout: Path) -> str:
    """Why a check refuses a location the commit leads somewhere it does not hold (committed() with a holder
    other than "commit"): what the commit holds on the way makes the hook's checkout read another place than
    the working tree does, and what is there is not the commit's to judge. A link the commit holds is refused
    before this (locate()), so it is no cause to name here, as the message did (break test of 43b032e, H2)."""
    return (f"the commit leads {shown(where, checkout)} to {loc.path}, which it does not hold, where the working "
            "tree does not lead there: an entry on the way (a directory the working tree has as something else) "
            "is staged differently from the working tree; stage it as the working tree has it, or the working "
            "tree as the commit has it")


def unresolved(path: str | os.PathLike, e: OSError) -> OSError | None:
    """None where the failed lookup `e` of `path` means that nothing is there: `e` is ENOENT or ENOTDIR (_MISSING),
    and the nearest directory above `path` whose own lookup does not fail so is there. Else the error that leaves it
    unknown whether something is there: `e`, or the failure of that directory's lookup (a loop, no permission).
    Windows reports a lookup that meets a link loop above the last component as nothing there, where POSIX reports
    ELOOP: on Windows a legacy custody folder below a loop read as no folder (the Windows CI job on 4e857cb, C32),
    while a loop at the last component Windows reports as an error too (C30 passed there). A "nothing there" is
    taken only where what is above it can be looked up, so a path reads the same on every platform."""
    if e.errno not in _MISSING:
        return e
    above = os.fspath(path)
    while True:
        parent = os.path.dirname(above) or os.curdir
        if parent == above:
            return None
        try:
            os.stat(parent)
            return None
        except OSError as up:
            if up.errno not in _MISSING:
                return up
        above = parent


def why_unknown(e: OSError, why: OSError) -> str:
    """The failure `why` that leaves a lookup that failed with `e` unknown, for a message: where it is a directory
    above's, which one."""
    return f"{why.strerror or why}" + (f" at {why.filename}" if why is not e and why.filename else "")


def what_is_at(path: str | os.PathLike) -> str:
    """What a lookup of `path` on the machine finds, links followed: "dir" or "file"; "missing" where nothing is
    there (ENOENT, or ENOTDIR: something on the way is not a directory, as git, gh and the OS take it); else what
    is there that is neither, for a message ("a link that leads nowhere", "not readable (...)", "neither a file
    nor a directory"). What is there and cannot be read is never "missing", nor what is below a directory that cannot
    be looked up (unresolved())."""
    try:
        st = os.stat(path)
    except OSError as e:
        why = unresolved(path, e)
        if why is not None:
            return f"not readable ({why_unknown(e, why)})"
        try:
            return "a link that leads nowhere" if stat.S_ISLNK(os.lstat(path).st_mode) else "missing"
        except OSError as e2:
            return "missing" if e2.errno in _MISSING else f"not readable ({e2.strerror or e2})"
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    return "file" if stat.S_ISREG(st.st_mode) else "neither a file nor a directory"


def shown(where: str | os.PathLike, checkout: Path) -> str:
    """A location as the user's checkout names it: relative to it where it is below it by name."""
    where = Path(where)
    try:
        return where.relative_to(checkout).as_posix()
    except ValueError:
        return str(where)


def describe(loc: Location) -> str:
    """What a lookup found, for a message."""
    if loc.state == "present":
        return {"dir": "a directory", "file": "a file", "link": "a link"}.get(loc.kind, "neither a file nor a directory")
    if loc.state == "dangling":
        return f"a link that leads nowhere ({loc.path})"
    if loc.state == "error":
        return f"not readable ({loc.error})"
    return "not there"
