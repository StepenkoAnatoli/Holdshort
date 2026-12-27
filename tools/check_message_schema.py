#!/usr/bin/env python3
"""Schema-version guard: every repo-owned `messages` table must carry the redaction triggers.

Fails the gate (exit 1) when a `messages` table exists WITHOUT both triggers
(e.g. the table was recreated bare) or with a wrong schema version. Nothing at
the store's name is clean (exit 0): there is nothing unprotected. A link there that
leads nowhere is not nothing, and fails, as does anything but a regular file. The
guard reads a store without changing anything beside it: it reads the rollback-journal
stores open_store() makes (SQLite's default journal), and fails a store in WAL mode
unread, where a read-only open makes the store's -wal and -shm files, as it fails a store
with a -wal file beside it (SQLite may open a store in WAL mode where a -wal beside it holds
data, whatever the store's header says, and then make or remove files beside it). Trigger stubs are
not enough — each trigger's SQL must contain RAISE plus one shape marker per
audited class, so a neutered trigger still fails; so does one that is not the
trigger open_store() makes today (a store it has not opened since a class was added).

Scope: repo-owned stores only (default `.local/messages.db`, plus `--store`
repeats). Never points at the Freebuff app store.

Run as part of the regression gate (folded into tools/run_regression.py).
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import stat
import sys
import urllib.parse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import message_store as ms
import user_checkout

DEFAULT_STORE = REPO / ".local" / "messages.db"

# One SQL marker per audited class; each trigger body must contain all of them.
MARKERS = ("github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
           "sk-ant-", "sk-proj-", "sk-")

SQLITE_MAGIC = b"SQLite format 3\x00"   # the first 16 bytes of every SQLite database file


OLD = "is not the one of today"         # what this guard says of an older trigger

# Opens a store once with open_store() where this guard has read an older trigger in it, and nowhere else: any other
# database, given by mistake, is left as it is, and so are the files beside it. open_store() keeps old triggers without
# an error where it cannot write (another connection holds the store, or it is read-only), so the guard has the last
# word, and its exit code. The command asks for the path: in it, a shell would read `$(...)`, `%x%` or a backtick in a
# folder's name. The same text for sh, cmd.exe and PowerShell.
RENEW = ("python" if os.name == "nt" else "python3") + (
    " -c \"import sys, pathlib; sys.path.insert(0, 'tools'); import check_message_schema as c; "
    "p = pathlib.Path(input('store: ')).resolve(); p.is_file() or sys.exit('no store there'); "
    "any(c.OLD in f for f in c.check_store(p)) and c.ms.open_store(p).close(); sys.exit(c.main(['--store', str(p)]))\"")


def check_store(path: Path) -> list[str]:
    findings: list[str] = []
    # Clean only where nothing is at the name. Path.exists() follows a link, so a link that leads
    # nowhere read as no store (GPT review of 7133cc0, R20-F3), though a writer opening the store by
    # its name follows the link and makes the store where it leads. Nothing is at the name only where
    # what is above it can be looked up (user_checkout.unresolved()): Windows reports a name below a
    # link loop as nothing there, where POSIX reports the loop.
    try:
        os.lstat(path)
    except OSError as e:
        why = user_checkout.unresolved(path, e)
        if why is None:
            return findings
        return [f"{path}: cannot be looked up ({why})"]
    # SQLite opens a store by its name and waits on a FIFO that has no writer, which hung the guard and
    # the gate (break test of d8f143e): anything but a regular file fails here, unread. A FIFO put at
    # the name between this look and SQLite's open still waits, as SQLite opens it by name.
    try:
        regular = stat.S_ISREG(path.stat().st_mode)
    except FileNotFoundError:
        return [f"{path}: a link that leads nowhere, so not read"]
    except OSError as e:
        return [f"{path}: cannot be looked up ({e})"]
    if not regular:
        return [f"{path}: not a regular file, so not read"]
    # mode=ro does not keep SQLite from writing beside a store in WAL mode: it makes the store's -wal and
    # -shm files there and leaves them (GPT review of 7133cc0, R20-F4). A rollback-journal store (DELETE,
    # TRUNCATE, PERSIST: what open_store() makes) a read-only open leaves as it was, and a hot journal it
    # does not roll back but fails on. So the store's header is read first, from a descriptor whose file
    # is checked once more (opened without waiting, so a FIFO put at the name meanwhile fails here), and
    # a store in WAL mode (bytes 18 and 19 of the header: 1 for a rollback journal, 2 for WAL) fails
    # unread. A store put in WAL mode between this read and SQLite's open is opened as before.
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError as e:
        return [f"{path}: unreadable ({e})"]
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return [f"{path}: not a regular file, so not read"]
        header = os.read(fd, 100)
    except OSError as e:
        return [f"{path}: unreadable ({e})"]
    finally:
        os.close(fd)
    if header.startswith(SQLITE_MAGIC) and 2 in header[18:20]:
        return [f"{path}: in WAL mode, which this guard cannot read without making files beside it, so not"
                " read (open_store() makes rollback-journal stores: PRAGMA journal_mode=DELETE)"]
    # SQLite may open a store in WAL mode where a -wal file that holds data is beside it, whatever its header says (it
    # did with SQLite 3.53.1 for a valid -wal and for 10 bytes of junk; an empty one it took for none): a read-only open
    # of a rollback-journal store with such a -wal beside it made and left the store's -shm file, and beside a store of
    # 0 bytes it deleted the -wal, and the guard passed (break test of 4b9b2dc). Where the store is a link, SQLite takes
    # the -wal beside the file the link leads to (seen on Linux) and the guard reads both names. Anything at either
    # fails here, unread: an empty -wal too, which a writer in WAL mode may hold and fill before SQLite's open, and the
    # message says why it is not read without saying SQLite would open it (break test of 0387eb7); a link; a directory.
    # A -wal put there between this look and SQLite's open is opened as before.
    for wal in dict.fromkeys((os.fspath(path) + "-wal", os.path.realpath(path) + "-wal")):
        try:
            os.lstat(wal)
        except FileNotFoundError:
            continue
        except OSError as e:
            return [f"{path}: whether a -wal file is beside it cannot be told ({e}), so not read"]
        return [f"{path}: a -wal file is beside it ({wal}), so not read: where that file holds data, SQLite may open "
                "the store in WAL mode and make or remove files beside it (open_store() makes rollback-journal stores, "
                "which have no -wal)"]
    try:
        # A URI of the path itself: SQLite reads `?` in a URI as the start of its query, `#` as its
        # fragment and `%` as an escape, so `file:{path}` for a path under `C#/` opened, and created
        # read-write (the query was lost), a file named `C` beside it, and passed (break test of d8f143e).
        # Every byte of the path is escaped, `/` and `\` too: SQLite takes the bytes back, and nothing
        # after `file:` starts with `//`, which SQLite would read as an authority (a UNC path's server,
        # which it refuses, where Path.as_uri() would give one).
        # The path without links: an older SQLite (3.37.2) drops `..` by its text, and behind a link
        # it opened another file than the one looked at above.
        conn = sqlite3.connect("file:" + urllib.parse.quote(os.fsencode(os.path.realpath(path)), safe="") + "?mode=ro",
                               uri=True)
    except sqlite3.Error as e:
        return [f"{path}: unreadable ({e})"]
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "messages" not in tables:
            return findings
        row = None
        if "schema_version" in tables:
            row = conn.execute(
                "SELECT version FROM schema_version LIMIT 1").fetchone()
        if row is None or row[0] != ms.SCHEMA_VERSION:
            findings.append(
                f"{path}: messages table without schema_version={ms.SCHEMA_VERSION}")
        trigs = {r[0]: (r[1] or "") for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger'")}
        for want, when in ((ms.TRIGGER_BI, "INSERT"), (ms.TRIGGER_BU, "UPDATE")):
            sql = trigs.get(want)
            if sql is None:
                findings.append(f"{path}: messages table missing trigger {want}")
            elif "RAISE" not in sql or any(m not in sql for m in MARKERS):
                findings.append(
                    f"{path}: trigger {want} neutered (RAISE/shape markers incomplete)")
            elif sql != ms._trigger_sql(want, when):    # as open_store() tells one to replace
                findings.append(f"{path}: trigger {want} {OLD}, so it may let newer key classes "
                                f"through; to replace it, run this in the checkout:\n      {RENEW}\n    and give it this "
                                f"path:\n      {os.path.realpath(path)}\n    Where it still fails, another program has the store "
                                "open or it is read-only: mend that and run it again.")
    except sqlite3.Error as e:
        findings.append(f"{path}: inspection failed ({e})")
    finally:
        conn.close()
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Guard repo-owned messages tables.")
    ap.add_argument("--store", type=Path, action="append", default=[],
                    help="repo-owned store to guard (repeatable)")
    args = ap.parse_args(argv)
    stores = args.store or [DEFAULT_STORE]
    findings = [f for s in stores for f in check_store(s)]
    if findings:
        print("message_schema: FAIL")
        for f in findings:
            print(f"  - {f}")
        print("Recreate the store through tools/message_store.open_store(), never bare DDL.")
        return 1
    print("message_schema: OK "
          f"({len(stores)} store(s) checked, "
          f"{sum(1 for s in stores if s.exists())} present)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
