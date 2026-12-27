#!/usr/bin/env python3
"""Tests for the repo-owned message store and its schema-version guard.

Invariants:
  T1. open_store() creates schema_version=1, the messages table, and both triggers.
  T2. raw INSERT/UPDATE of every audited class is refused by the triggers
      (fixtures piece-built; this file stays literal-free).
  T3. add_message() redacts in Python first: the stored body holds the
      placeholder and the raw value appears nowhere in the file bytes.
  T4. a messages table recreated bare (triggers lost) fails the guard.
  T5. a neutered trigger stub (no RAISE/markers) fails the guard.
  T6. a wrong schema version fails the guard.
  T7. a missing store is clean (nothing unprotected).
  T8. a healthy store passes the guard (exit 0).
  T9. (break test of d8f143e) a store whose path holds `#`, `%` or `?` is the store inspected,
      read-only: a bare table there fails the guard, and nothing is made beside it.
  T10. (break test of d8f143e) a store that is not a regular file (a FIFO, which SQLite waited
      on, or a directory) fails the guard, unread; so does (GPT review of 7133cc0, R20-F3) a link
      that leads nowhere, which read as no store, while nothing at the name is clean (T7).
  T11. (GPT review of 7133cc0, R20-F4) the guard changes nothing beside a store: a store in WAL
      mode, where a read-only open made and left its -wal and -shm files, fails unread, and a
      rollback-journal store in each of SQLite's modes (DELETE, TRUNCATE, PERSIST) is read and
      leaves its directory as it was.
  T12. (GPT review of 7133cc0, section 4: SQLite URI drive-letter and UNC handling) on Windows a store
      named by a drive letter, by the `\\\\?\\` prefix and by a UNC path is the store inspected, and
      nothing is made beside it.
  T13. (the Windows CI job on 4e857cb, C32's class) a store below a link loop fails the guard: it
      is not "nothing at the name", which Windows reports for a name below a loop (ENOENT), where
      POSIX reports the loop. Natively, and with os.lstat() answering as Windows does.
  T14. (break test of 4b9b2dc) a store with a -wal file beside it fails unread, whatever its header
      says (SQLite 3.53.1 opened it in WAL mode, making a -shm file, or deleting the -wal beside a store
      of 0 bytes), and nothing is made or removed beside it; so does a link to a store with a -wal
      beside the file it leads to. A -shm or a -journal file alone is read and left as it was.
  T15. (follow-up of #348) the triggers refuse every class that is told by its own shape, not the nine of before, and
      let ordinary text through, which they refused where 24 characters stood behind the "sk-" of "task-".
  T16. (same) open_store() gives a store that has the triggers of before those of today.
  T17. (break test of c081a1c0) a store with the triggers of before that cannot be written (read-only, or locked by another
      connection) opens with them and gets those of today the next time; one that has none does not open.
  T18. a store with the triggers of before fails the guard until open_store() has opened it.
Run as part of the regression gate (folded into tools/run_regression.py).
"""
from __future__ import annotations

from contextlib import closing
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import message_store as ms
import check_message_schema as guard
import check_secrets as cs
from credential_samples import ORDINARY, SAMPLES

# Piece-built per class: each satisfies its regex minimum. No literal here is whole.
RAW = {
    "github-pat-fine-grained": "github_pat_" + "A1b2C3d4E5" * 6,
    "github-pat-classic": "ghp_" + "A1b2C3d4E5" * 4,
    "github-oauth": "gho_" + "B2c3D4e5F6" * 4,
    "github-user-to-server": "ghu_" + "C3d4E5f6G7" * 4,
    "github-server-to-server": "ghs_" + "D4e5F6g7H8" * 4,
    "github-refresh": "ghr_" + "E5f6G7h8I9" * 4,
    "anthropic-key": "sk-ant-" + "fake0123456789" + "abcdef0123",
    "openai-style-key": "sk-proj-" + "Abcdef0123456789" + "XYZ",
    "generic-sk-key": "sk-" + "Z" * 24,
}


def windows_link_refused(e: OSError) -> bool:
    """Whether `e`, raised by os.symlink(), is Windows refusing this account a link (ERROR_PRIVILEGE_NOT_HELD,
    1314): the one failure the tests that need a link skip on. Any other failure, and any failure elsewhere, is
    raised by the caller (GPT review of 4c257ce, R42-F2: a skip on any OSError hid other failures)."""
    return sys.platform == "win32" and getattr(e, "winerror", None) == 1314


def old_triggers(path: Path) -> None:
    """Give the store at `path` triggers that are not those of today."""
    with closing(sqlite3.connect(path)) as conn:
        for name, when in ((ms.TRIGGER_BI, "INSERT"), (ms.TRIGGER_BU, "UPDATE")):
            conn.execute(f"DROP TRIGGER {name}")
            conn.execute(f"CREATE TRIGGER {name} BEFORE {when} ON messages BEGIN SELECT RAISE(ABORT, 'x') WHERE NEW.body GLOB '*gone*'; END")
        conn.commit()


def fresh_db(td: Path) -> Path:
    p = td / "m.db"
    ms.open_store(p).close()
    return p


class MessageSchema(unittest.TestCase):
    def test_t1_schema_and_triggers_created(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            ver = conn.execute("SELECT version FROM schema_version").fetchone()[0]
            self.assertEqual(ver, ms.SCHEMA_VERSION)
            trigs = dict(conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall())
            for want in (ms.TRIGGER_BI, ms.TRIGGER_BU):
                self.assertIn(want, trigs)
                self.assertIn("RAISE", trigs[want])
            conn.close()

    def test_t2_raw_writes_refused_every_class(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            for name, value in RAW.items():
                with self.subTest(cls=name):
                    with self.assertRaises(sqlite3.IntegrityError, msg=name):
                        conn.execute(
                            "INSERT INTO messages (ts, body, digest) VALUES (0, ?, 'd')",
                            ("prefix " + value + " suffix",))
                    conn.rollback()
            rid = conn.execute(
                "INSERT INTO messages (ts, body, digest) VALUES (0, 'clean', 'd')").lastrowid
            conn.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE messages SET body=? WHERE id=?",
                             ("now " + RAW["github-pat-classic"], rid))
            conn.close()

    def test_t15_raw_writes_of_every_key_class_are_refused_and_ordinary_text_is_not(self):
        named = {n for n, _ in cs.NAMED_PATTERNS} | {"key-assignment", "bearer-token"}     # told by a name: the writer's alone
        self.assertEqual({n for n, _ in ms.SHAPE_GLOBS}, {n for n, _ in cs.PATTERNS} - named)
        with tempfile.TemporaryDirectory() as td, closing(ms.open_store(Path(td) / "m.db")) as conn:
            add = "INSERT INTO messages (ts, body, digest) VALUES (0, ?, 'd')"
            for name, value in SAMPLES.items():
                if name in named:
                    continue
                quoted = [value.replace(" ", space) for space in ("+", "%20", "%2520")] if name == "private-key" else []
                for text in (value, f"see {value} then", *quoted):
                    with self.subTest(cls=name), self.assertRaises(sqlite3.IntegrityError):
                        conn.execute(add, (text,))
            header, rng = dict(cs.PATTERNS)["private-key"], random.Random(350)     # GPT review of 57752452: "BEGIN+RSA%20PRIVATE KEY"
            for _ in range(300):
                words = ["-----BEGIN", *rng.choices(("RSA", "EC", "OPENSSH", "ENCRYPTED", "PGP", "X9"), k=rng.randrange(4)), "PRIVATE", "KEY",
                         *rng.choices(("BLOCK",), k=rng.randrange(2))]
                text = "".join(w + rng.choice((" ", "+", "%20", "%2520", "%252520")) for w in words[:-1]) + words[-1] + "-----"
                self.assertTrue(header.search(text), "precondition")
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(add, (text,))
            for text in ORDINARY:
                if not text.startswith("hf_"):      # small letters only: GLOB cannot ask for a capital among them
                    conn.execute(add, (f"see {text} then, and what stands in the rest of the line after it",))
            for text in ("the task-list is long, and so is what stands behind it", "xai-grok-4 is a model, and this is a line about it"):
                conn.execute(add, (text,))
            # what the writer puts in the place of a key is no key, whatever follows it
            for name, value in SAMPLES.items():
                ms.add_message(conn, f"see {value} then, and what stands in the rest of the line after it")

    def test_t16_a_store_with_the_triggers_of_before_gets_those_of_today(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            old_triggers(p)
            with closing(ms.open_store(p)) as conn, self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO messages (ts, body, digest) VALUES (0, ?, 'd')", (SAMPLES["xai-key"],))
            before = p.read_bytes()
            ms.open_store(p).close()
            self.assertEqual(p.read_bytes(), before, "a store that has them is left as it was")

    def test_t17_a_store_that_cannot_be_written_opens_with_the_triggers_it_has(self):
        def triggers(conn):
            return dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))
        def connect(path):      # as open_store() does, without its wait of 5 s
            return closing(sqlite3.connect(path, timeout=0.05))
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            with connect(p) as conn:
                today = triggers(conn)
            old_triggers(p)
            with connect(p) as conn:
                old = triggers(conn)
            self.assertNotEqual(old, today)
            with connect(p) as conn:
                conn.execute("PRAGMA query_only = ON")
                ms.init_schema(conn)
                self.assertEqual(triggers(conn), old)
            for lock in ("BEGIN IMMEDIATE", "BEGIN; SELECT * FROM messages"):     # a writer; a reader, which stops the commit
                with self.subTest(lock), connect(p) as other, connect(p) as conn:
                    ms.add_message(other, "one") if lock.startswith("BEGIN;") else None
                    for step in lock.split("; "):
                        rows = other.execute(step)
                    rows.fetchone()
                    ms.init_schema(conn)
                    self.assertFalse(conn.in_transaction)
                    other.rollback()
                    self.assertEqual(triggers(conn), old)
            ms.open_store(p).close()
            with connect(p) as conn:
                self.assertEqual(triggers(conn), today)
                for name in today:
                    conn.execute(f"DROP TRIGGER {name}")
                conn.commit()
                conn.execute("PRAGMA query_only = ON")
                with self.assertRaises(sqlite3.OperationalError):
                    ms.init_schema(conn)

    def test_t3_add_message_redacts_before_insert(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            value = RAW["anthropic-key"]
            rid, hits = ms.add_message(conn, "before " + value + " after")
            conn.close()
            self.assertIn("anthropic-key", [h for h, _ in hits])
            with closing(sqlite3.connect(str(p))) as reader:
                body = reader.execute(
                    "SELECT body FROM messages WHERE id=?", (rid,)).fetchone()[0]
            self.assertIn("[REDACTED-anthropic-key]", body)
            raw = p.read_bytes()
            self.assertNotIn(value.encode(), raw, "raw value must not reach the file")

    def _guard(self, *stores: Path) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(REPO / "tools" / "check_message_schema.py")]
        for s in stores:
            cmd += ["--store", str(s)]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)

    def test_t4_recreated_bare_table_fails(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            conn.execute("DROP TRIGGER trg_messages_redact_bi")
            conn.execute("DROP TRIGGER trg_messages_redact_bu")
            conn.execute("DROP TABLE messages")
            conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
            conn.commit()
            conn.close()
            r = self._guard(p)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("missing trigger", r.stdout)

    def test_t5_neutered_trigger_fails(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            conn.execute("DROP TRIGGER trg_messages_redact_bi")
            conn.execute("CREATE TRIGGER trg_messages_redact_bi "
                         "BEFORE INSERT ON messages BEGIN SELECT 1; END")
            conn.commit()
            conn.close()
            r = self._guard(p)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("neutered", r.stdout)

    def test_t6_wrong_version_fails(self):
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            conn = sqlite3.connect(str(p))
            conn.execute("UPDATE schema_version SET version=999")
            conn.commit()
            conn.close()
            r = self._guard(p)
            self.assertEqual(r.returncode, 1, r.stdout)

    def test_t7_missing_store_is_clean(self):
        with tempfile.TemporaryDirectory() as td:
            r = self._guard(Path(td) / "absent.db")
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_t8_healthy_store_passes(self):
        with tempfile.TemporaryDirectory() as td:
            r = self._guard(fresh_db(Path(td)))
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_t9_a_path_holding_uri_characters_is_the_store_inspected(self):
        # Break test of d8f143e: the guard opened `file:{path}?mode=ro`, where SQLite reads `#` as a
        # fragment, `?` as a query and `%` as an escape: under `C#x/` it opened, and created read-write,
        # a file `C` beside it and passed a bare table; under `p%41q/` it looked for `pAq/`.
        names = ["C#x", "p%41q"] + ([] if sys.platform == "win32" else ["w?y"])
        for name in names:
            with self.subTest(directory=name), tempfile.TemporaryDirectory() as td:
                where = Path(td) / name
                where.mkdir()
                healthy = fresh_db(where)
                r = self._guard(healthy)
                self.assertEqual(r.returncode, 0, r.stdout)
                bare = where / "bare.db"
                conn = sqlite3.connect(str(bare))
                conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
                conn.commit()
                conn.close()
                r = self._guard(bare)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(f"{bare}: messages table missing trigger", r.stdout)
                self.assertEqual(sorted(p.name for p in Path(td).iterdir()), [name],
                                 "nothing is made beside the store's directory")
                self.assertEqual(sorted(p.name for p in where.iterdir()), ["bare.db", "m.db"],
                                 "no other file is made there")

    def test_t10_a_store_that_is_no_regular_file_fails_unread(self):
        # Break test of d8f143e: SQLite waited on a FIFO with no writer, and the guard, the gate and the
        # commit with them; the guard is run with a timeout here, so a wait fails the test, not the suite.
        with tempfile.TemporaryDirectory() as td:
            kinds = {"a directory": Path(td) / "dir.db"}
            kinds["a directory"].mkdir()
            if hasattr(os, "mkfifo"):
                kinds["a FIFO"] = Path(td) / "fifo.db"
                os.mkfifo(kinds["a FIFO"])
            for kind, path in kinds.items():
                with self.subTest(kind=kind):
                    r = self._guard(path)
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn(f"{path}: not a regular file, so not read", r.stdout)
            # GPT review of 7133cc0, R20-F3: Path.exists() follows a link, so the guard took one that leads
            # nowhere for no store and passed; a writer opening the store by name would make it there.
            nowhere = Path(td) / "nowhere.db"
            try:
                os.symlink(Path(td) / "elsewhere.db", nowhere)
            except OSError as e:
                if not windows_link_refused(e):
                    raise
                self.skipTest(f"this Windows account may not make a link: {e}")
            with self.subTest(kind="a link that leads nowhere"):
                r = self._guard(nowhere)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(f"{nowhere}: a link that leads nowhere, so not read", r.stdout)
                self.assertFalse(os.path.lexists(Path(td) / "elsewhere.db"), "nothing is made where it leads")

    def test_t13_a_store_below_a_link_loop_fails(self):
        with tempfile.TemporaryDirectory() as td:
            loop = Path(td).resolve() / "loop"
            # both halves need the loop: Windows' answer is emulated below a real one (GPT review of 4ef0c36,
            # R43-F1: T10 and T14 skip where Windows refuses this account a link, and T13 raised)
            try:
                os.symlink("loop", loop)
            except OSError as e:
                if not windows_link_refused(e):
                    raise
                self.skipTest(f"this Windows account may not make a link: {e}")
            store = loop / "messages.db"
            r = self._guard(store)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn(f"{store}: cannot be looked up", r.stdout)
            real_lstat = os.lstat

            def windows(path, *args, **kwargs):
                if Path(os.fspath(path)) == store:
                    raise FileNotFoundError(2, "The system cannot find the file specified", os.fspath(path))
                return real_lstat(path, *args, **kwargs)

            with mock.patch.object(os, "lstat", windows):
                found = guard.check_store(store)
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith(f"{store}: cannot be looked up"), found)
                self.assertEqual(guard.check_store(Path(td).resolve() / "absent" / "messages.db"), [])

    def test_t11_the_guard_makes_nothing_beside_a_store(self):
        # GPT review of 7133cc0, R20-F4: mode=ro does not keep SQLite from writing beside a WAL store; it made
        # the store's -wal and -shm files and left them, and the guard passed the store.
        with tempfile.TemporaryDirectory() as td:
            for mode in ("delete", "truncate", "persist", "wal"):
                with self.subTest(journal_mode=mode):
                    where = Path(td) / mode
                    where.mkdir()
                    p = fresh_db(where)
                    with closing(sqlite3.connect(str(p))) as conn:
                        self.assertEqual(conn.execute(f"PRAGMA journal_mode={mode}").fetchone()[0], mode)
                        ms.add_message(conn, "a write in this mode")
                    before = sorted(e.name for e in where.iterdir())
                    if mode == "wal":
                        self.assertEqual(before, ["m.db"], "precondition: SQLite removed the sidecars on close")
                    r = self._guard(p)
                    if mode == "wal":
                        self.assertEqual(r.returncode, 1, r.stdout)
                        self.assertIn(f"{p}: in WAL mode, which this guard cannot read", r.stdout)
                    else:
                        self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertEqual(sorted(e.name for e in where.iterdir()), before, "nothing is made beside it")

    def test_t12_a_windows_store_named_in_each_form_is_the_store_inspected(self):
        # GPT review of 7133cc0, section 4 (SQLite URI drive-letter and UNC handling): the guard's URI escapes every
        # byte of the path, `\\` and `:` too, and SQLite takes the bytes back. A drive letter is no URI scheme, and
        # `\\\\` at the start no URI authority, so each name is the file Windows opens by it.
        if sys.platform != "win32":
            self.skipTest("drive letters, the \\\\?\\ prefix and UNC paths are Windows names")
        with tempfile.TemporaryDirectory() as td:
            where = Path(td).resolve()
            fresh_db(where)
            bare = where / "bare.db"
            with closing(sqlite3.connect(str(bare))) as conn:
                conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
                conn.commit()
            drive, rest = os.path.splitdrive(str(where))
            self.assertRegex(drive, r"^[A-Za-z]:$", "precondition: the temporary directory is on a drive letter")
            share = f"\\\\localhost\\{drive[0]}$" + rest
            forms = [("a drive letter", str(where)), ("the \\\\?\\ prefix", "\\\\?\\" + str(where)),
                     ("a UNC path, the administrative share", share)]
            for label, named in forms:
                with self.subTest(label):
                    if label.startswith("a UNC") and not os.path.isdir(share):
                        self.skipTest(f"this machine serves no administrative share ({share} is not there)")
                    r = self._guard(Path(named) / "m.db")
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    r = self._guard(Path(named) / "bare.db")
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn(f"{Path(named) / 'bare.db'}: messages table missing trigger", r.stdout)
                    self.assertEqual(sorted(e.name for e in where.iterdir()), ["bare.db", "m.db"],
                                     "nothing is made beside the store")

    def test_t14_a_store_with_a_wal_file_beside_it_fails_unread(self):
        # Break test of 4b9b2dc: SQLite opens a store in WAL mode wherever a -wal file that holds data is beside it,
        # whatever the store's header says. The guard read the header alone: beside a rollback-journal store, a
        # read-only open made and left the -shm file; beside a store of 0 bytes it deleted the -wal; the guard passed
        # both. An empty -wal (SQLite takes it for none) fails too, and the message does not say SQLite would open it
        # (break test of 0387eb7).
        def wal_bytes(where: Path) -> bytes:
            """A -wal file holding a committed transaction, taken while its writer still has it open."""
            with closing(sqlite3.connect(str(where / "w.db"))) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
                conn.execute("CREATE TABLE t(x)")
                conn.commit()
                return (where / "w.db-wal").read_bytes()

        def files(where: Path) -> dict:
            return {e.name: (e.read_bytes() if e.is_file() and not e.is_symlink() else os.readlink(e))
                    for e in where.iterdir()}

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            wal = wal_bytes(src)
            self.assertTrue(wal, "precondition: the -wal holds the transaction")
            cases = {"a rollback-journal store": lambda p: fresh_db(p.parent),
                     "a store of 0 bytes": lambda p: p.write_bytes(b"")}
            for kind, make in cases.items():
                with self.subTest(store=kind):
                    where = Path(td) / kind.replace(" ", "-")
                    where.mkdir()
                    p = where / "m.db"
                    make(p)
                    Path(f"{p}-wal").write_bytes(wal)
                    before = files(where)
                    r = self._guard(p)
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn(f"{p}: a -wal file is beside it ({p}-wal)", r.stdout)
                    self.assertEqual(files(where), before, "nothing is made or removed beside the store")
            for kind, make in cases.items():
                with self.subTest(store=kind, wal="an empty one"):
                    where = Path(td) / ("empty-wal-" + kind.replace(" ", "-"))
                    where.mkdir()
                    p = where / "m.db"
                    make(p)
                    Path(f"{p}-wal").write_bytes(b"")
                    before = files(where)
                    r = self._guard(p)
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn(f"{p}: a -wal file is beside it ({p}-wal), so not read: where that file holds data",
                                  r.stdout)
                    self.assertNotIn("SQLite would open", r.stdout)
                    # GPT review of 08f6ac5, R25-F4: what SQLite does with a -wal that holds data is what it may do
                    self.assertIn("SQLite may open the store in WAL mode and make or remove files beside it", r.stdout)
                    self.assertEqual(files(where), before, "nothing is made or removed beside the store")
            # controls: a -shm or a -journal file alone beside a rollback-journal store is read and left as it was
            for sidecar in ("-shm", "-journal"):
                with self.subTest(control=sidecar):
                    where = Path(td) / f"control{sidecar}"
                    where.mkdir()
                    p = fresh_db(where)
                    Path(f"{p}{sidecar}").write_bytes(b"")
                    before = files(where)
                    r = self._guard(p)
                    self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertEqual(files(where), before)
            # a -wal name that is a link leading nowhere is something there; a link to a store has SQLite take the
            # -wal beside the file it leads to (seen on Linux), so that one counts as well
            linked = Path(td) / "linked"
            linked.mkdir()
            real = fresh_db(linked)
            try:
                os.symlink(Path(td) / "nowhere-wal", Path(f"{real}-wal"))
            except OSError as e:
                if not windows_link_refused(e):
                    raise
                self.skipTest(f"this Windows account may not make a link: {e}")
            with self.subTest(wal="a link that leads nowhere"):
                r = self._guard(real)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(f"{real}: a -wal file is beside it", r.stdout)
            os.unlink(f"{real}-wal")
            Path(f"{real}-wal").write_bytes(wal)
            at = Path(td) / "link-to-store"
            at.mkdir()
            os.symlink(real, at / "m.db")
            with self.subTest(store="a link to a store with a -wal beside the file it leads to"):
                before = files(linked), files(at)
                r = self._guard(at / "m.db")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(f"{at / 'm.db'}: a -wal file is beside it ({os.path.realpath(at / 'm.db')}-wal)",
                              r.stdout)
                self.assertEqual((files(linked), files(at)), before, "nothing is made beside either")
            # a store reached through a link to its directory: the -wal beside it is found through the same link
            # (GPT review of 0387eb7, R24-F2)
            via = Path(td) / "via-a-directory-link"
            os.symlink(linked, via, target_is_directory=True)
            with self.subTest(store="a store reached through a link to its directory"):
                before = files(linked)
                r = self._guard(via / "m.db")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn(f"{via / 'm.db'}: a -wal file is beside it", r.stdout)
                self.assertEqual(files(linked), before, "nothing is made beside the store")

    def test_t18_a_store_with_the_triggers_of_before_fails_until_it_is_opened(self):
        """The guard asked for nine classes' markers alone, and passed a store whose triggers know no others."""
        nine = [(n, g) for n, g in ms.SHAPE_GLOBS if any(m in g for m in guard.MARKERS)]
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            with mock.patch.object(ms, "SHAPE_GLOBS", tuple(nine)):
                ms.open_store(p).close()
            before = p.read_bytes()
            r = self._guard(p)
            self.assertEqual(r.returncode, 1, r.stdout)
            for name in (ms.TRIGGER_BI, ms.TRIGGER_BU):
                self.assertIn(f"trigger {name} is not the one of today", r.stdout)
            self.assertEqual(p.read_bytes(), before)
        # the command it prints works from the checkout as it is copied, in each shell, with the path it prints
        shells = ({"cmd": None, "powershell": ["powershell", "-NoProfile", "-Command"]} if os.name == "nt" else
                  {"sh": ["sh", "-c"]})

        def renew(shell, command, path):
            return subprocess.run([*shells[shell], command] if shells[shell] else command, shell=not shells[shell],
                                  cwd=REPO, input=path + "\n", capture_output=True, text=True, timeout=120)

        def printed(store):
            lines = self._guard(store).stdout.split("\n")
            at = next(n for n, line in enumerate(lines) if "run this in the checkout:" in line)
            return lines[at + 1].strip(), lines[at + 3][6:]
        names = ["a store's", "$(New-Item made)$(touch made)", "%PATH%", "a`b`$HOME"]
        for shell in shells:
            for name in names:
                with self.subTest(shell=shell, name=name), tempfile.TemporaryDirectory() as td:
                    p = Path(td) / name / "m.db"
                    with mock.patch.object(ms, "SHAPE_GLOBS", tuple(nine)):
                        ms.open_store(p).close()
                    done = renew(shell, *printed(p))
                    self.assertEqual(done.returncode, 0, done.stderr)
                    r = self._guard(p)
                    self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertFalse((REPO / "made").exists())
                    done = renew(shell, guard.RENEW, str(Path(td) / "none" / "m.db"))
                    self.assertNotEqual(done.returncode, 0)
                    self.assertIn("no store there", done.stderr)
                    self.assertFalse((Path(td) / "none").exists())
        # a store another connection holds is left as it is by open_store(), without an error: not said to be done
        shell = next(iter(shells))
        with tempfile.TemporaryDirectory() as td:
            p = fresh_db(Path(td))
            with mock.patch.object(ms, "SHAPE_GLOBS", tuple(nine)):
                ms.open_store(p).close()
            before = p.read_bytes()
            with closing(sqlite3.connect(p)) as other:
                other.execute("BEGIN IMMEDIATE")
                done = renew(shell, *printed(p))
                other.rollback()
            self.assertNotEqual(done.returncode, 0, done.stdout)
            self.assertIn(f"trigger {ms.TRIGGER_BI} is not the one of today", done.stdout)
            self.assertEqual(p.read_bytes(), before)
            done = renew(shell, *printed(p))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # another database, its path given by mistake, gets no table of ours, and nothing beside it changes
        for kind, code in (("rollback journal", 0), ("WAL", 1), ("junk -wal", 1)):
            with self.subTest(another=kind), tempfile.TemporaryDirectory() as td:
                p = Path(td) / "other.db"
                with closing(sqlite3.connect(p)) as other:
                    if kind == "WAL":
                        other.execute("PRAGMA journal_mode=WAL")
                    other.execute("CREATE TABLE mine (x)")
                    other.commit()
                if kind == "junk -wal":
                    Path(f"{p}-wal").write_bytes(b"0123456789")
                before = {f.name: f.read_bytes() for f in Path(td).iterdir()}
                done = renew(shell, guard.RENEW, str(p))
                self.assertEqual({f.name: f.read_bytes() for f in Path(td).iterdir()}, before)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        if os.name == "posix":      # `..` behind a link: the store it leads to, and no other made beside the link
            with tempfile.TemporaryDirectory() as td:
                actual = Path(td) / "actual"
                (actual / "child").mkdir(parents=True)
                (Path(td) / "link").symlink_to(actual / "child")
                with mock.patch.object(ms, "SHAPE_GLOBS", tuple(nine)):
                    ms.open_store(actual / "m.db").close()
                command, path = printed(Path(td) / "link" / ".." / "m.db")
                there = sorted(Path(td).rglob("*"))
                done = renew("sh", command, path)
                self.assertEqual((done.returncode, sorted(Path(td).rglob("*"))), (0, there), done.stderr)
                r = self._guard(actual / "m.db")
                self.assertEqual(r.returncode, 0, r.stdout)
                # an older SQLite (3.37.2) read the store beside the link, and the guard passed the one it was given
                with mock.patch.object(ms, "SHAPE_GLOBS", tuple(nine)):
                    ms.open_store(actual / "m.db").close()
                fresh_db(Path(td))
                r = self._guard(Path(td) / "link" / ".." / "m.db")
                self.assertEqual(r.returncode, 1, r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
