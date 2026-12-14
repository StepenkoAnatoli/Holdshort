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
Run as part of the regression gate (folded into tools/run_regression.py).
"""
from __future__ import annotations

from contextlib import closing
import os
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
                if sys.platform != "win32":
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
            os.symlink("loop", loop)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
