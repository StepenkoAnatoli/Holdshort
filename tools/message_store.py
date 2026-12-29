#!/usr/bin/env python3
"""Repo-owned message store with a versioned schema and redaction triggers.

Why this exists: the pre-write filter (`tools/redact_text.py`) sanitizes text
the operator routes through it, but nothing stops a raw `INSERT` from writing
a credential-shaped string into a store the repo owns. This module is that
second layer for repo-owned SQLite stores: every `messages` table it creates
carries `BEFORE INSERT` / `BEFORE UPDATE` triggers that ABORT the write when
`NEW.body` is credential-shaped.

Honest scope:
  * The triggers know every class of key that is told by its own prefix or shape
    (tools/check_app_db_secrets.py's), as GLOB patterns: one character class per
    required character. GLOB has no choice and no lookahead, so a few refuse a
    little more than their regex (an `npm_` or `hf_` name of small letters only).
    A credential told by the name it is assigned to (`password=...`) is not
    theirs. That is acceptable for a refuse-backstop and is why the precise
    Python filter stays the primary path: writers call `add_message()`, which
    redacts first and inserts clean text.
  * open_store() gives a store made before a class was added the triggers of today.
  * This store is repo-owned (default `.local/messages.db`, gitignored). It is
    NOT the Freebuff app store (`desktop-v2.db*`): the app owns that database
    and it must never be edited in place (see docs/CREDENTIAL_ROTATION_RUNBOOK.md §4).
  * `tools/check_message_schema.py` is the guard that fails the gate when a
    `messages` table exists without these triggers (e.g. recreated bare).
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 1

_ALNUM, _WORD, _TOKEN = "[A-Za-z0-9]", "[A-Za-z0-9_]", "[A-Za-z0-9_-]"
_AZURE = "[A-Za-z0-9_~.-]"

# (class, GLOB pattern) of the text with a blank before and after it, which stands for a boundary at either end
SHAPE_GLOBS: tuple[tuple[str, str], ...] = tuple((name, f"*{glob}*") for name, glob in (
    ("github-pat-fine-grained", "github_pat_" + _WORD * 20),
    ("github-pat-classic", "ghp_" + _ALNUM * 36),
    ("github-oauth", "gho_" + _ALNUM * 36),
    ("github-user-to-server", "ghu_" + _ALNUM * 36),
    ("github-server-to-server", "ghs_" + _ALNUM * 36),
    ("github-refresh", "ghr_" + _ALNUM * 36),
    ("github-app-jwt", "ghs_[0-9]*_eyJ" + _TOKEN * 20),
    ("xai-key", "xai-" + _ALNUM * 40),
    ("aws-access-key-id", "[^A-Z0-9]AKIA" + "[A-Z2-7]" * 16 + "[^A-Za-z0-9]"),
    ("aws-session-key-id", "[^A-Z0-9]ASIA" + "[A-Z2-7]" * 16 + "[^A-Za-z0-9]"),
    # each of its spaces can be written in its own way: " ", "+", "%20", "%2520"
    *(("private-key", f"-----BEGIN[ +%]*PRIVATE{space}KEY{end}-----")
      for space in ("[ +]", "%*20") for end in ("", "[ +]BLOCK", "%*20BLOCK")),
    ("google-api-key", "AIza" + _TOKEN * 35),
    ("google-auth-key", "AQ.Ab" + _TOKEN * 40),
    ("google-client-key", "GOCSPX-" + _TOKEN * 28),
    ("google-oauth-access", "ya29." + _TOKEN * 20),
    ("google-oauth-access", "ya29.[a-z]." + _TOKEN * 20),
    ("slack-key", "xox[a-z]-" + "[A-Za-z0-9-]" * 10),
    ("slack-app-key", "xapp-[0-9]-" + "[A-Za-z0-9-]" * 20),
    *(("slack-webhook", f"hooks.slack.com/{kind}/" + "[A-Za-z0-9/]" * 20) for kind in ("services", "workflows", "triggers")),
    ("gitlab-pat", "glpat-" + _TOKEN * 20),
    ("npm-key", "npm_" + _ALNUM * 36),
    ("huggingface-key", "hf_" + _ALNUM * 30),
    ("pypi-key", "pypi-" + _TOKEN * 50),
    ("groq-key", "gsk_" + _ALNUM * 40),
    ("stripe-key", "sk_live_" + _ALNUM * 20),
    ("stripe-restricted-key", "rk_live_" + _ALNUM * 20),
    ("sendgrid-key", "SG." + _TOKEN * 22 + "." + _TOKEN * 43),
    ("azure-client-secret", _AZURE * 3 + "[0-9]Q~" + _AZURE * 31),
    ("telegram-bot-key", "[0-9]" * 8 + ":AA" + _TOKEN * 33),
    ("anthropic-key", "sk-ant-" + _TOKEN * 20),
    ("openai-style-key", "sk-proj-" + _TOKEN * 16),
    ("generic-sk-key", "[^A-Za-z0-9_]sk-" + _TOKEN * 24),
))

TRIGGER_BI = "trg_messages_redact_bi"
TRIGGER_BU = "trg_messages_redact_bu"


def _trigger_sql(name: str, when: str) -> str:
    whens = " OR ".join(f"(' ' || NEW.body || ' ') GLOB '{g}'" for _, g in SHAPE_GLOBS)
    return (
        f"CREATE TRIGGER {name} BEFORE {when} ON messages "
        f"BEGIN SELECT CASE WHEN {whens} THEN "
        f"RAISE(ABORT, 'message_store: credential-shaped body refused; "
        f"route text through tools/redact_text.py') END; END"
    )


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    elif row[0] != SCHEMA_VERSION:
        raise ValueError(f"message_store: unsupported schema version {row[0]}")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS messages ("
        "id INTEGER PRIMARY KEY, ts REAL NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL)"
    )
    conn.commit()
    there = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))
    want = {TRIGGER_BI: _trigger_sql(TRIGGER_BI, "INSERT"), TRIGGER_BU: _trigger_sql(TRIGGER_BU, "UPDATE")}
    if any(there.get(name) != sql for name, sql in want.items()):
        try:
            with conn:      # in one transaction: the store is never without the triggers it had
                conn.execute("BEGIN IMMEDIATE")
                for name, sql in want.items():
                    conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                    conn.execute(sql)
        except sqlite3.OperationalError:
            # read-only, or locked by another connection: it opens with the triggers it has, and gets these the next time.
            # One that has none is not opened without
            conn.rollback()
            if not want.keys() <= there.keys():
                raise


def open_store(path: Path) -> sqlite3.Connection:
    if os.fspath(path) == ":memory:":      # SQLite's name for a store in memory: with its folder before it, it is a file
        conn = sqlite3.connect(":memory:")
        init_schema(conn)
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    # SQLite before 3.38 drops `..` from a path as text: behind a link, that made the store in another folder
    conn = sqlite3.connect(os.path.realpath(path))
    init_schema(conn)
    return conn


def _redact_mod():
    import importlib.util
    import sys
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("ms_redact", here / "redact_text.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def add_message(conn: sqlite3.Connection, body: str) -> tuple[int, list[tuple[str, int]]]:
    """Redact precisely in Python, then insert. Returns (row id, redaction hits)."""
    red, hits = _redact_mod().redact(body)
    digest = hashlib.sha256(red.encode("utf-8")).hexdigest()
    cur = conn.execute(
        "INSERT INTO messages (ts, body, digest) VALUES (?, ?, ?)",
        (time.time(), red, digest),
    )
    conn.commit()
    return cur.lastrowid, hits
