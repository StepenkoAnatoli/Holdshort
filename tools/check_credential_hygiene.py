#!/usr/bin/env python3
"""Credential-store hygiene — orphaned gh keyring tokens and stale stored credentials.

Why this exists: credentials outlive the tool that stored them. A gh session can be
removed (or never persisted) while its tokens stay in the OS credential store; a git
credential-helper chain can be re-pointed — `gh auth setup-git` writes a URL-scoped
`credential.https://github.com.helper =` reset that clears every inherited helper —
while the previous store's entry stays behind. Nothing reports either: git silently
never reads the entry again, and `gh auth status` says "not logged in" without
mentioning the tokens gh still holds. This check rides the pre-commit gate
(tools/run_regression.py), so the next commit is refused while an untriaged entry
exists.

Classes (each a real observed state on this machine, 2026-10-12):
  * orphaned-gh-keyring-token — a stored `gh:<host>[:<user>]` target whose <host> has
    no entry in gh's hosts.yml (or there is no hosts.yml at all): a LIVE credential that
    no session manages. `gh auth status` cannot see it, so nothing reports or rotates it,
    while gh's own git-credential helper still serves it to git (verified on this machine
    2026-10-12: with no hosts.yml, `gh auth git-credential get` returns a full credential,
    which is how this clone's fetches authenticate). `gh` stores the active token in an
    empty-username slot (`gh:<host>:`) beside the per-user entry, so BOTH are orphans when
    the host is absent, and expected when it is present.
  * stale-gh-keyring-token — a `gh:<host>:<user>` target for a user gh no longer lists
    for that host (token for an account that is not configured anywhere).
  * stale-git-credential — a stored `git:<url>` target whose effective credential-helper
    chain for <url> contains no OS-store helper (`manager`, i.e. Git Credential
    Manager, which owns `git:` targets): git will never read that entry again. The
    helper chain is computed from `git config --list --show-origin -z` in file order with
    gitcredentials(7) reset semantics (an empty `helper` value clears the accumulated
    list) — the same rule `gh auth setup-git` relies on.
  * stale-hosts-entry — a hosts.yml host with no stored `gh:` token and no inline
    token: gh believes it is logged in and holds nothing to authenticate with.
  * stale-plaintext-credential — a `~/.git-credentials` line whose host's chain does not
    include the `store` helper (git will never read it), plus an informational line when
    such a file IS in use (plaintext at rest, by the operator's own choice).
  * plaintext-credential-file — a top-level entry under `~/.secrets/holdshort/` (e.g. a file like
    `router-key-file` holding API keys): key material at rest outside any credential store,
    readable by every process running as the user. Flagged by NAME ONLY — contents are
    never read, so triaging cannot echo a key (same output discipline as everything else
    here: target names, hosts, usernames and helper names only — never a secret).
  * committed-credential — a credential the commit itself holds where this check reads
    (--committed-tree below): a .git-credentials line, an inline hosts.yml oauth_token, or
    a .secrets/holdshort entry. Its subject starts `commit:`, so a baseline entry triaging
    the machine's own copy never silences one in the repository, and no baseline entry
    covers one at all: --update-baseline records none, as the baseline the hook's gate reads
    is the commit's own.

Surfaces and resolution (each overridable for tests, matching the app_db precedent):
  * OS store: `cmdkey /list` on Windows. On other platforms the surface does not exist
    (POSIX has no Windows Credential Manager) and is reported as N/A — CI runners must
    not fail on that; a `store_available=False` machine also skips token-presence
    judgements rather than guessing.
  * gh config dir, single resolution exactly as gh does it (go-gh pkg/config ConfigDir()):
    GH_CONFIG_DIR, else $XDG_CONFIG_HOME/gh, else %APPDATA%/GitHub CLI on Windows only, else
    <home>/.config/gh.
  * git's plaintext store: <home>/.git-credentials.
  * loose secret files: <home>/.secrets/holdshort (top-level entry names only; contents never read).
  * user home for git config: USERPROFILE wins over HOME, because under the pre-commit hook
    HOME is the user's checkout (--user-checkout below, as the stash-based hook set HOME) and a
    machine config read through that HOME would silently miss the user's real credential
    config.

Where it looks (tools/run_regression.py chooses; the pre-commit hook names the user's checkout):
  * default: this machine, from the working directory and environment the check was started
    with (CI, and a run by hand).
  * --user-checkout DIR: the user's checkout, as the stash-based pre-commit hook ran this check
    there. DIR is the home (HOME; USERPROFILE still wins where it is set), relative paths in
    USERPROFILE, APPDATA, XDG_CONFIG_HOME, GH_CONFIG_DIR and GIT_CONFIG_GLOBAL are taken from
    DIR (joined as strings: a trailing slash or a last `.` stays), and git config is read as git
    reads it in DIR (`git -C DIR config`): its local config, and an includeIf "onbranch:" or
    "gitdir:", apply as to the user's own git. GIT_CONFIG_SYSTEM is left as it is: git normalizes
    it before it takes a relative one from DIR (`sub/..` names no file; taken from DIR first, it
    would name DIR), and every git this check starts there runs in DIR. The check itself still
    runs where it was started: its own files, the programs PATH finds, Python's setup
    (tools/user_checkout.py).
  * --committed-tree DIR [--user-checkout CHECKOUT]: the commit, in DIR, a checkout of the
    staged tree (the stash-based hook's HOME held the staged tree too). Every location the
    --user-checkout run reads (resolved exactly as it resolves them, CHECKOUT defaulting to
    DIR; also with CHECKOUT as the home where USERPROFILE names another (Windows), and each at
    its default place in that home whatever the environment names, so a variable can add places
    but never take the commit's default ones out: user_checkout.readings()) is looked up as the
    filesystem would in CHECKOUT with the commit in it (user_checkout.locate(): the commit's
    entries, a link the commit holds on the way or at the end refused, as a checkout with
    core.symlinks=false holds it as a file of its target's text, other links followed, `..`
    after them, CHECKOUT by any name), and read where the commit changes
    what is there: an entry of the commit is on the way, and the working tree's own lookup does
    not succeed and end at the same file or directory (user_checkout.changes()). The rest is the
    machine's, which the --user-checkout run reads; the OS store is not read. Read in the
    commit: the legacy custody folder, in any form, fails closed; .git-credentials lines, inline
    hosts.yml tokens and .secrets/holdshort entry names are committed-credential findings,
    whatever helper is configured; a .git-credentials, hosts.yml or .secrets/holdshort the
    commit holds as the wrong kind of entry, or as a link or through one, fails closed (its
    target never read nor shown), while one that is not there (missing, or a link of the
    machine's that leads nowhere) is not read, as git and gh do not read it. Every git config
    file git reads in CHECKOUT (the global, XDG and system files as git chooses them,
    GIT_CONFIG_NOSYSTEM read as git reads a boolean; the system file git is built with, at the
    path git names for it whatever the machine's copy holds, empty or not there included (where
    git's message may not show that name as it is, `git var` names it, or the check fails
    closed); the
    repository's own config, from its git and common directories as git names them, read
    whatever the names hold; a CHECKOUT git finds no repository in fails closed) and every file
    their include.path and includeIf.*.path entries name, followed as git follows them, is
    looked up the same way: one the commit changes, or that one the commit changes includes,
    fails closed where git would refuse it (not a file, not parseable, includes nested too
    deep, a remote URL below an includeIf where an includeIf hasconfig:remote.*.url: is read).
    Stricter than the stash-based hook: every includeIf condition is taken as met, and a
    location the commit leads outside what it holds (a directory the working tree has as
    something else), where the working tree does not lead, fails closed
    (user_checkout.elsewhere()): what is there cannot be judged as the commit's. A git config
    file the commit holds that git reads by its path in CHECKOUT, not through HOME (the
    repository's config and what it includes by a relative path, an absolute, ~user/ or
    %(prefix)/ include, a file a variable names), fails closed where the working tree holds it
    differently or not at all: git in the hook's checkout of the commit, another directory,
    reads the working tree's file there, so the gate did not run on the commit's. Staging only
    part of such a file is refused so.

Output discipline: target names, hosts, usernames and helper names only — never a
secret. hosts.yml `oauth_token` is inspected only as "present or placeholder", the
password part of a .git-credentials URL is never retained, a password or a token that stands
in a name is hidden (shown(), and printed() for every line), and no credential helper is
ever executed (the chain comes from config; `git credential fill` is not run, so this
check cannot prompt for or emit a credential).

Exit codes (stop-the-line, matching check_secrets.py / check_app_db_secrets.py):
  0  clean, or every finding is already in the baseline (triaged)
  1  NEW finding(s) — refuse the commit; clean the store, or record the subject in the
     baseline after triage: `--update-baseline --note "<why this one is known>"` (not a
     committed-credential: no baseline entry covers one, so take it out of the commit)
  2  fail-closed — a surface could not be read or parsed, or the baseline is malformed;
     an unreadable hosts.yml could be hiding an orphan, so it is never "clean". Also while
     the pre-rename custody folder <home>/.secrets/smart-router exists (ADR-0003), with or
     without --secrets-dir; <home> is USERPROFILE, else HOME, so under the pre-commit hook
     (--user-checkout) only Windows still sees the real home; with --committed-tree, while
     the commit holds it
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, unquote_to_bytes

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))
import check_app_db_secrets as cads  # noqa: E402  (its baseline's lock and retry)
import user_checkout  # noqa: E402
BASELINE_DEFAULT = TOOLS / "credential_hygiene_baseline.json"
GH_CONFIG_ENV = "GH_CONFIG_DIR"
CREDENTIALS_FILE_NAME = ".git-credentials"
SECRETS_DIR_NAME = ".secrets/holdshort"
# ADR-0003: the custody folder's name before the rename. A machine that still has it has not
# migrated, and its keys would sit outside this check, so its presence fails closed. Never read.
LEGACY_SECRETS_DIR_NAME = ".secrets/smart-router"
# The variables that move a place this check reads (user_checkout.readings() also reads each
# place without them). With --user-checkout, relative paths in all but GIT_CONFIG_SYSTEM are taken
# from the checkout, as when this check ran there (ADOPTED_FROM_CHECKOUT). GIT_CONFIG_SYSTEM is
# git's own to resolve: git normalizes it first (git_normalized()), then takes a relative result
# from its working directory, the checkout (`git -C`); committed_git_config() does the same.
RELATIVE_FROM_CHECKOUT = ("USERPROFILE", "APPDATA", "XDG_CONFIG_HOME", GH_CONFIG_ENV,
                          "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")
ADOPTED_FROM_CHECKOUT = tuple(n for n in RELATIVE_FROM_CHECKOUT if n != "GIT_CONFIG_SYSTEM")

# Helpers that read from a store this check can see. Matching is by the family name a
# helper is written as (`manager`, a path to git-credential-manager, `!`-commands, ...).
MANAGER_MARKERS = ("credential-manager", "git-credential-manager", "manager")
STORE_MARKERS = ("credential-store", "store")

TARGET_RE = re.compile(r"^\s*Target:\s*(?:LegacyGeneric:target=)?(.+?)\s*$", re.S)
USER_RE = re.compile(r"^\s*User:\s*(.*?)\s*$")
HOST_KEY_RE = re.compile(r"^([^\s:#][^:]*):\s*$")
OAUTH_TOKEN_RE = re.compile(r"^\s*oauth_token:\s*(.*?)\s*$")
# gh writes `oauth_token: !!!` when the token lives in the keyring instead of the file.
TOKEN_PLACEHOLDERS = {"!!!", "", "''", '""'}


class FailClosed(Exception):
    """A surface could not be read or parsed — never report this as clean."""


# ---------------------------------------------------------------- what a message may show
#
# A name (a host, an account, a file's) is no secret, and is shown and written to the baseline as it is. What is hidden
# is a password or a token that stands beside one, or in its place in a form that is known for one.

HIDDEN = "***"
# GitHub's tokens, GitLab's (the newer ones go on after a dot), Slack's, a JWT, 40 hex digits; and Hugging Face's and
# npm's, which need a capital, as a name such as hf_internationalbusinessmachines lacks it. No pattern here has an upper
# limit on a length: past it a secret would show. Each reads a long name in linear time all the same
KNOWN_TOKENS = [re.compile(rf"(?<![A-Za-z0-9]){form}") for form in (
    r"gh[pousr]_[A-Za-z0-9]{16,}", r"github_pat_\w{16,}",
    r"gl(?:pat|ptt|rt|dt|cbt|ft|soat|imt|agent|oas)-[\w-]{16,}(?:\.[\w-]+)*",
    r"xox[a-z]-[\w-]{16,}", r"eyJ[\w-]{16,}(?:\.[\w-]*)*", r"[0-9a-f]{40}(?![A-Za-z0-9])",
    r"(?:hf|npm)_(?=[a-z0-9]*[A-Z])[A-Za-z0-9]{16,}")]
# OpenAI's and Anthropic's, where it holds a small letter, a capital and a digit: sk-bratislava-01 is a name (_tokens())
SK_KEY = re.compile(r"(?<![A-Za-z0-9])sk-([\w-]{20,})")
A_FIELD = re.compile(r"[?&;]([\w.%-]*)=")
A_SECRET_NAME = re.compile(r"(?i)token|secret|pass|pwd|key|auth|sig|cred")
# where a user or a host begins: behind a URL's scheme (`git:https://`, `url.https://`), or a target's `git:` or
# `gh:HOST:`
A_START = re.compile(r"(?<![\w+.-])(?:g(?:it|h):[A-Za-z][\w+.-]*|[\w+.-]*)://"
                     r"|git:(?![A-Za-z][\w+.-]*://)|gh:(?![A-Za-z][\w+.-]*://)(?:[^:\s]*:)?")
A_DOMAIN = r"[\w-]+(?:\.[\w-]+)+"
# No `:` between there and the last `@`, no password: what stands there is a name, in any script (O'Brien, 't Hooft,
# Doe, Jane (Work)). It ends where a URL's part or a DOMAIN\ does. \x80-\x9f are letters of a console's code page: a
# listing in one is read as Latin-1 (decode())
A_USER = r"[^:@\\/?#\x00-\x1f\x7f]+"
# me, DOMAIN\me, me@example.com, DOMAIN\me@example.com, me@localhost
PLAIN_ACCOUNT = re.compile(rf"(?:{A_USER}\\)?{A_USER}(?:@[\w.\x80-\U0010ffff-]+)?")
# ... or no account but github.com/ of @scope
HOST_AND_PATH = re.compile(rf"(?:(?:[\w.%+-]+@)?{A_DOMAIN}(?::\d+)?|{A_USER}@{A_DOMAIN})(?:/[\w.%+-]*)*/")
# a letter with marks of its own is no `\w` (Thai, Hindi)
HOST_NAME = re.compile(r"\[[0-9A-Fa-f:.]+\]|[\w.\u00a0-\U0010ffff-]+")


# In these code pages of a console the second byte of a letter can be `\` or `@`. A listing in one is read as Latin-1
# (decode()), where such a letter reads as a domain's end or a user's
TWO_BYTE_PAGES = ("cp932", "cp936", "cp950")
_AMID_LETTERS = r"[!-'*+,/-?A-\[\]-~]"      # ASCII but for the blank and `( ) - . @ \`
TOUCHING = re.compile(rf"[^\x00-\x7f]{_AMID_LETTERS}|{_AMID_LETTERS}[^\x00-\x7f]")


def _plain_in_a_page(name: str) -> bool:
    """Whether `name`, read as Latin-1, is a plain account name in one of TWO_BYTE_PAGES. Not where a letter of the page
    touches ASCII's letters, digits or signs: `CORP\\Jos\u00e9\\WORD` can be read so too, and WORD may be a password."""
    for page in TWO_BYTE_PAGES:
        try:
            read = name.encode("latin-1").decode(page)
        except UnicodeError:
            continue
        if PLAIN_ACCOUNT.fullmatch(read) and not TOUCHING.search(read):
            return True
    return False


def _no_password(text: str, start: int) -> str:
    """`text` with what stands between `start` and its last `@` hidden, unless it is a plain account name."""
    end = text.rfind("@")
    name = text[start:max(start, end)]
    if (name in ("", HIDDEN) or PLAIN_ACCOUNT.fullmatch(name) or HOST_AND_PATH.fullmatch(name)
            or _plain_in_a_page(name)):
        return text
    return text[:start] + HIDDEN + text[end:]


def _tokens(text: str) -> list[tuple[int, int]]:
    """Where `text` holds one of KNOWN_TOKENS or an SK_KEY. Where a run from one `sk-` on is no key, none in it is."""
    keys = [m for m in SK_KEY.finditer(text) if all(re.search(kind, m[1]) for kind in ("[a-z]", "[A-Z]", "[0-9]"))]
    return [m.span() for found in (keys, *(form.finditer(text) for form in KNOWN_TOKENS)) for m in found]


def _secret_fields(text: str) -> list[tuple[int, int, int]]:
    """The fields of `text` with a secret's name (`?token=`): where each begins, and where its value does and ends."""
    fields: list[tuple[int, int, int]] = []
    end = 0
    for m in A_FIELD.finditer(text):
        if m.end() > end and A_SECRET_NAME.search(f"{m[1]} {unquote(m[1])}"):
            end = re.compile(r"[^&;#\s]*").match(text, m.end()).end()
            fields.append((m.start(), m.end(), end))
    return fields


def _cut(text: str, start: int, url: bool) -> str:
    """`text`, one value whose user, host or name begins at `start`, with `***` for all that may be a secret from
    there on, save a token: what stands before the last `@` and is no plain account name, and the rest from the first
    secret field on, or in a `url` from its first `?` or `#`, whatever follows it: the URL of a credential or a remote
    needs none. An `@` after one of these may end a password that holds it, or stand in a field's value: then no part
    can be told from a secret, and nothing from `start` on shows."""
    cut = min((at for at, _, _ in _secret_fields(text)), default=len(text))
    if url:
        mark = re.compile("[?#]").search(text, start, cut)
        cut = mark.start() if mark else cut
    if "@" in text[cut:]:
        return text[:min(start, cut)] + HIDDEN
    # what is hidden already stays as it is, with what closes the word in a message (`?***")`)
    done = re.compile(r"(?:.(?:\*{3}[\"'`),.;:]*)?)?", re.S).fullmatch(text, cut)
    return _no_password(text[:cut], start) + (text[cut:] if done else text[cut] + HIDDEN)


def _no_token(text: str) -> str:
    """`text` with `***` for each token, for each run that holds one once it is percent-decoded (`gh%70_...`), as git
    decodes a URL's parts, and for the value of each field with a secret's name (`?token=`). Each is looked for in
    `text` as it came: what hides one does not keep another from being seen."""
    spans = _tokens(text)
    spans += [m.span() for m in re.finditer(r"[\w.%-]+", text) if "%" in m[0] and _tokens(unquote(m[0]))]
    spans += [(start, end) for _, start, end in _secret_fields(text) if end > start]
    kept, at = "", 0
    for start, end in sorted(spans):
        if start >= at:
            kept += text[at:start] + HIDDEN
        at = max(at, end)
    return kept + text[at:]


def shown(text: str) -> str:
    """`text`, one whole value from outside (a store target, a host, a config key), with `***` for a password or a
    token it holds: in a URL, what stands before the last `@` and is no plain account name, and all from the
    first `?` or `#` on; elsewhere the same, and all from a field such as `?token=` on (_cut()); a known token
    anywhere. A password that stands where a name does, alone, cannot be told from one, and shows. Never call it with
    a part of a value: what tells a secret may stand in the part that is cut off."""
    start = A_START.match(text)     # one further on is the password's: `gh:HOST:me:PASS://WORD@h`
    return _no_token(_cut(text, start.end() if start else 0, "://" in text or text.startswith("git:")))


def printed(line: str) -> str:
    """A line as this check prints it, each through here (_say()): each word that holds a URL or a store target has
    what shown() hides in one hidden, where a message forgot shown(), and so has a known token. No name is."""
    def word(m: re.Match) -> str:
        start = A_START.search(m[0])
        return _cut(m[0], start.end(), "://" in m[0] or "git:" in m[0]) if start else m[0]
    return _no_token(re.sub(r"\S+", word, line))


def noted(note: str) -> str:
    """The operator's own note for the baseline: as printed() has it, but a link to `...?tab=files` or `...#issue-1`,
    with no `@` and no secret's name in it, stays whole where it is no store target."""
    return " ".join(printed(word) if "@" in word or "git:" in word or A_SECRET_NAME.search(unquote(word))
                    else _no_token(word) for word in note.split(" "))


def a_host(text: str) -> bool:
    """Whether `text` reads as a host's name or address, and not as a token."""
    return HOST_NAME.fullmatch(text) is not None and shown(text) == text


def shown_key(key: str) -> str:
    """A finding's subject, or a baseline's key, as it may be shown: as it is, unless it holds a secret."""
    kind, _, name = key.partition(":")
    if kind == "store-file":
        host, port = host_and_port(name)
        known = a_host(host) or re.fullmatch(r"\[[0-9A-Fa-f]*", host)      # `[2001`: the key of a literal IPv6 host
        return key if known and re.fullmatch(r"\d*", port) and shown(name) == name else f"{kind}:{HIDDEN}"
    if kind == "hosts.yml":
        return key if a_host(name.strip("\"'")) else f"{kind}:{HIDDEN}"
    if kind == "plaintext-file" or key.startswith("commit:"):
        return _no_token(key)
    return shown(key)


def shown_host(host: str) -> str:
    """A host hosts.yml names."""
    return shown_key(f"hosts.yml:{host}").partition(":")[2]


def shown_account(name: str) -> str:
    """An account hosts.yml names, unless it reads as another line of that file."""
    return shown(name) if re.fullmatch(r"[\w.@+-]+", name) else "(not shown)"


def shown_helper(helper: str) -> str:
    """A credential helper in a message: a name or a path as it is, a command by its family alone, as an inline one
    can hold the password it prints (`!f() { echo password=...; }; f`)."""
    if re.fullmatch(r"[\w.:/\\+-]+", helper):
        return helper
    kind = helper_kind(helper)
    return kind if kind in ("manager", "store", "gh") else "a command (not shown: it can hold a password)"


# ---------------------------------------------------------------- decoding

def decode(raw: bytes) -> str:
    """Decode command/file bytes: utf-8 (no NULs), else utf-16 by BOM/parity, else latin-1."""
    if b"\x00" not in raw[:4096]:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    even = sum(1 for i in range(0, len(raw) - 1, 2) if raw[i] == 0)
    odd = sum(1 for i in range(1, len(raw), 2) if raw[i] == 0)
    if even or odd:
        for enc in (("utf-16-be" if even > odd else "utf-16-le"), "utf-16-le", "utf-16-be"):
            try:
                text = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if "\x00" not in text:
                return text
    return raw.decode("latin-1")


# Git for Windows takes every name as UTF-8 and prints it so (it converts each to UTF-16 to open it)
GIT_NAMES_ARE_UTF8 = sys.platform == "win32"


def git_path(raw: bytes) -> str:
    """A name git printed, as the name git opens: on POSIX os.fsdecode()'s, which keeps every byte, so it is opened
    as the bytes git opens; with Git for Windows (GIT_NAMES_ARE_UTF8) strict UTF-8, whatever Python's file system
    encoding is. That one need not be UTF-8 (PYTHONLEGACYWINDOWSFSENCODING makes it the ANSI code page's, with
    `replace`), and its UTF-8 one passes an encoded surrogate (`surrogatepass`): either way a name was read as
    another than git opens, and an include of the commit's file, in a checkout whose path is no ASCII, missed
    (GPT review of eb1f342, R34-F1). UnicodeDecodeError where it is no UTF-8."""
    return raw.decode("utf-8") if GIT_NAMES_ARE_UTF8 else os.fsdecode(raw)


def git_named(raw: bytes, what: str) -> str:
    """git_path(), where git names a file of its own (its system config file, the repository's directories): one
    that is no UTF-8 fails closed, as which file Git for Windows opens then is not modeled."""
    try:
        return git_path(raw)
    except UnicodeDecodeError as e:
        raise FailClosed(f"{what} {decode(raw)!r}, a name that is no UTF-8: which file Git for Windows opens "
                         "then is not modeled") from e


# ---------------------------------------------------------------- OS store

@dataclass(frozen=True)
class StoreEntry:
    target: str
    user: str = ""


def parse_store_listing(text: str) -> list[StoreEntry]:
    """Target/User pairs from `cmdkey /list` output (names only, never values). A line ends at a line end alone:
    str.splitlines() also cuts at U+0085, which an `\u00e0` of code page 850 reads as, and at other characters."""
    entries: list[StoreEntry] = []
    current: StoreEntry | None = None
    for line in re.split(r"\r?\n|\r", text):
        m = TARGET_RE.match(line)
        if m:
            if current:
                entries.append(current)
            current = StoreEntry(target=m.group(1), user="")
            continue
        if current:
            u = USER_RE.match(line)
            if u:
                current = StoreEntry(target=current.target, user=u.group(1))
    if current:
        entries.append(current)
    return entries


def store_listing(override: Path | None, platform: str | None = None) -> tuple[list[StoreEntry], str]:
    """(entries, surface description). POSIX has no such store: N/A, not fail-closed."""
    if override is not None:
        if not override.is_file():
            raise FailClosed(f"--store-listing {override} is not a readable file")
        return parse_store_listing(decode(override.read_bytes())), f"listing file {override}"
    if (platform or os.name) != "nt":
        return [], "N/A on this platform (no Windows Credential Manager)"
    try:
        proc = subprocess.run(["cmdkey", "/list"], capture_output=True, timeout=60)
    except OSError as e:
        raise FailClosed(f"cmdkey /list could not run ({e})") from e
    if proc.returncode != 0:
        raise FailClosed(f"cmdkey /list failed (exit {proc.returncode}) — the OS store listing "
                         "is unavailable, so orphaned tokens cannot be ruled out")
    return parse_store_listing(decode(proc.stdout)), "cmdkey /list"


# ---------------------------------------------------------------- gh config

@dataclass
class HostInfo:
    host: str
    users: set[str] = field(default_factory=set)
    inline_token: bool = False      # a real oauth_token value sits in hosts.yml


def resolve_gh_config_dir(override: Path | None, env: dict | None = None,
                          platform: str | None = None) -> Path | None:
    """gh's own single-resolution order, go-gh pkg/config ConfigDir(): GH_CONFIG_DIR, then
    $XDG_CONFIG_HOME/gh, then %APPDATA%/GitHub CLI on Windows only, then <home>/.config/gh."""
    if override is not None:
        return override
    env = env if env is not None else os.environ
    if env.get(GH_CONFIG_ENV):
        return Path(env[GH_CONFIG_ENV])
    if env.get("XDG_CONFIG_HOME"):
        return Path(env["XDG_CONFIG_HOME"]) / "gh"
    if (platform or os.name) == "nt" and env.get("APPDATA"):
        return Path(env["APPDATA"]) / "GitHub CLI"
    for var in ("USERPROFILE", "HOME"):
        if env.get(var):
            return Path(env[var]) / ".config" / "gh"
    return None


def parse_hosts(text: str) -> dict[str, HostInfo]:
    """Hosts and usernames from gh's hosts.yml. Token values are never retained.

    Tolerates gh's `users:` map (nested per-account blocks) by indent tracking, so an
    account named there counts as configured for its host.
    """
    hosts: dict[str, HostInfo] = {}
    current: HostInfo | None = None
    users_indent: int | None = None
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            m = HOST_KEY_RE.match(line)
            if not m:
                # by its number alone: an `oauth_token: ...` put at column 0 is such a line
                raise FailClosed(f"unrecognized hosts.yml structure at indent 0: line {number} (not shown: it can hold "
                                 "a token) — refusing to guess whether a host is configured")
            current = hosts.setdefault(m.group(1), HostInfo(host=m.group(1)))
            users_indent = None
            continue
        if current is None:
            raise FailClosed("hosts.yml has indented content before any host key — malformed")
        if users_indent is not None and indent > users_indent and line.endswith(":"):
            current.users.add(line[:-1].strip())      # an account named under `users:`
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "users":
            users_indent = indent
        elif key == "user" and value:
            current.users.add(value)
            users_indent = None
        elif key == "oauth_token":
            users_indent = None
            if value not in TOKEN_PLACEHOLDERS:
                current.inline_token = True   # value itself is never kept or printed
        else:
            users_indent = None
    return hosts


def read_hosts(config_dir: Path | None) -> tuple[dict[str, HostInfo] | None, str]:
    """(hosts or None when no session file exists, description)."""
    if config_dir is None:
        return None, "no gh config dir resolvable"
    hosts_file = config_dir / "hosts.yml"
    if not readable_file(hosts_file, "gh's hosts.yml"):
        return None, f"no hosts.yml at {config_dir} (no persisted gh session)"
    try:
        text = decode(hosts_file.read_bytes())
    except OSError as e:
        raise FailClosed(f"{hosts_file} is unreadable ({e})") from e
    return parse_hosts(text), f"{hosts_file}"


def readable_file(path: Path, what: str) -> bool:
    """True when `path` is a file to read. False when it is not there: missing, or a link that leads nowhere,
    which gh and git take as no file. Fail closed on anything else, a directory, a socket, an error: the
    program that reads it would refuse it too, and an unreadable file could hide a credential."""
    try:
        st = os.stat(path)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise FailClosed(f"{path} ({what}) cannot be looked up ({e.strerror})") from e
    if not stat.S_ISREG(st.st_mode):
        raise FailClosed(f"{path} ({what}) is there but is not a file, so it cannot be read")
    return True


# ---------------------------------------------------------------- git config

@dataclass(frozen=True)
class ConfigEntry:
    origin: str
    key: str
    value: str


def user_home(env: dict | None = None) -> Path | None:
    """The real user home: USERPROFILE wins over HOME (under the hook HOME is the user's
    checkout, --user-checkout)."""
    env = env if env is not None else os.environ
    for var in ("USERPROFILE", "HOME"):
        if env.get(var):
            return Path(env[var])
    try:
        return Path.home()
    except (RuntimeError, ValueError):
        return None


def git_env(environ: dict | None = None) -> dict:
    """os.environ (or `environ`) with HOME pinned to the real user home, so the HOME the check
    runs with (under the pre-commit hook, the user's checkout) cannot hide the user's
    credential config from the chain computation where USERPROFILE names the real one."""
    env = dict(environ if environ is not None else os.environ)
    home = user_home(env)
    if home is not None:
        env["HOME"] = str(home)
    return env


GIT_INT_MAX = 2 ** 31 - 1
GIT_INT_RE = re.compile(r"[ \t\n\v\f\r]*([-+]?)(0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)([kKmMgG]?)")
GIT_UNITS = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def git_bool(name: str, value: str) -> bool:
    """`value` as git reads a boolean environment variable (config.c git_env_bool(), git_parse_maybe_bool()):
    "" and false/no/off are false, true/yes/on true (any case), else an int as strtoimax() reads it, with a
    k/m/g suffix, nonzero being true. Anything else makes every git command die, so it fails closed."""
    lowered = value.lower()
    if lowered in ("", "false", "no", "off"):
        return False
    if lowered in ("true", "yes", "on"):
        return True
    m = GIT_INT_RE.fullmatch(value)
    if m:
        digits = m.group(2)
        number = int(digits, 16 if digits[:2].lower() == "0x" else 8 if digits[0] == "0" else 10)
        if number * GIT_UNITS[m.group(3).lower()] <= GIT_INT_MAX:
            return number != 0
    raise FailClosed(f"{name}={value!r} is not a boolean git accepts: every git command refuses to run")


def git_config_files(env: dict) -> list[str]:
    """The config files git reads besides the repository's own and the system file it is built with, as git
    chooses them from `env` (git_env(); config.c git_system_config(), git_global_config()): GIT_CONFIG_SYSTEM,
    normalized as git normalizes it (git_normalized()), unless GIT_CONFIG_NOSYSTEM is true as git reads it
    (git_bool()); then GIT_CONFIG_GLOBAL wherever it is set (set and empty: no global file at all), or else the XDG
    file ($XDG_CONFIG_HOME, or <home>/.config, then git/config) and <home>/.gitconfig. Each is the string git
    reads: a trailing slash, or a last `.`, requires a directory there (user_checkout.locate()), where pathlib
    would drop it. A relative one is git's working directory's, the checkout's (committed_git_config())."""
    system = git_system_file(env)
    files: list[str] = [system] if system is not None else []
    if "GIT_CONFIG_GLOBAL" in env:
        if env["GIT_CONFIG_GLOBAL"]:
            files.append(env["GIT_CONFIG_GLOBAL"])
        return files
    home = env.get("HOME")
    if env.get("XDG_CONFIG_HOME"):
        files.append(env["XDG_CONFIG_HOME"] + "/git/config")
    elif home is not None:
        files.append(home + "/.config/git/config")
    if home is not None:
        files.append(home + "/.gitconfig")
    return files


def git_system_file(env: dict) -> str | None:
    """The system file GIT_CONFIG_SYSTEM names in `env`, as git reads it (git_config_files() lists it first), or
    None where it names none git reads: unset or empty, normalized to nothing, or GIT_CONFIG_NOSYSTEM true."""
    nosystem = "GIT_CONFIG_NOSYSTEM" in env and git_bool("GIT_CONFIG_NOSYSTEM", env["GIT_CONFIG_NOSYSTEM"])
    if env.get("GIT_CONFIG_SYSTEM") and not nosystem and git_normalized(env["GIT_CONFIG_SYSTEM"]):
        return git_normalized(env["GIT_CONFIG_SYSTEM"])
    return None


def git_normalized(path: str, windows: bool | None = None) -> str:
    """`path` as git_system_config() (config.c) leaves GIT_CONFIG_SYSTEM before git opens it: normalized in place by
    normalize_path_copy() (path.c, the same from git 2.34 to now), ported here step for step, on the bytes git is
    given, not on characters. Two builds, as git has them (`windows`: Git for Windows' where this runs on Windows):
      * POSIX: `/` the only separator (is_dir_sep()), and a leading `/` the root (offset_1st_component()). The bytes
        are os.fsencode()'s, as the environment and every open() take the string.
      * Git for Windows (compat/win32/path-utils.[ch], v2.43.0.windows.1): `/` and `\\` both separators, each written
        as `/`; the root (win32_offset_1st_component()) a drive prefix (`C:`, or any first character of up to four
        UTF-8 bytes and `:`, win32_has_dos_drive_prefix()) and the separator after it if there is one, or, with no
        drive prefix, a UNC root `//server/share/` (two leading separators and a server with no separator after it:
        no root at all), or else one leading separator. The bytes are UTF-8, as Git for Windows takes its
        environment. A value that is no Unicode text, or a result that is no UTF-8 (a character split where the
        normalization fails), is refused (FailClosed): which file Git for Windows opens then is not modeled.
    Repeated separators and `.` components dropped, `x/..` taken out, lexically; a trailing separator kept, and one left
    where the last component was `.` or `..` (`x/.` is `x/`, a directory). "" where nothing is left (`.`, `x/..`): git
    opens no such file. Where the path climbs above its root (`../x`, `a/../../b`, `/..`, `C:/..`), git's normalization
    fails and git ignores that, opening what the copy left in its buffer: the path itself, or a part of it already
    rewritten in place, byte by byte (`./x/../../b` is left as `x/x/../../b`, and `./é/../../b` as `é/` and then the
    last byte of `é`'s two, `/../../b`). That is returned too, for the filesystem to resolve as git's open does;
    os.fsdecode() keeps a byte that is no character (surrogateescape), so on POSIX the name opened is the bytes git
    opens."""
    if windows is None:
        windows = sys.platform == "win32"
    if windows:
        try:
            raw = path.encode("utf-8")
        except UnicodeEncodeError as e:
            raise FailClosed(f"GIT_CONFIG_SYSTEM={path!r} is no Unicode text: which file Git for Windows reads from "
                             "it is not modeled") from e
    else:
        raw = os.fsencode(path)
    buf = bytearray(raw) + b"\0"
    slash, backslash, dot, end = ord("/"), ord("\\"), ord("."), 0
    seps = (slash, backslash) if windows else (slash,)
    src = dst = _first_component(buf, windows)
    for i in range(src):                    # the root, copied in place: each separator in it written as '/'
        if buf[i] in seps:
            buf[i] = slash
    dst0 = dst
    while buf[src] in seps:
        src += 1
    while True:
        up = False
        if buf[src] == dot:
            if buf[src + 1] == end:         # (1) "." and ends: ignore it and end
                src += 1
            elif buf[src + 1] in seps:      # (2) "./": ignore it, eat the separators and go on
                src += 2
                while buf[src] in seps:
                    src += 1
                continue
            elif buf[src + 1] == dot:
                if buf[src + 2] == end:     # (3) ".." and ends: strip one and end
                    src += 2
                    up = True
                elif buf[src + 2] in seps:  # (4) "../": strip one, eat the separators and go on
                    src += 3
                    while buf[src] in seps:
                        src += 1
                    up = True
        if up:
            dst -= 1                        # to the trailing '/'
            if dst <= dst0:
                return _git_named(bytes(buf[:len(raw)]), windows, path)   # failed: git opens what is in the buffer
            while dst0 < dst and buf[dst - 1] != slash:
                dst -= 1
            continue
        # copy up to the next separator, write it as '/', and eat all separators
        c = buf[src]
        src += 1
        while c != end and c not in seps:
            buf[dst] = c
            dst += 1
            c = buf[src]
            src += 1
        if c in seps:
            buf[dst] = slash
            dst += 1
            while c in seps:
                c = buf[src]
                src += 1
            src -= 1
        else:
            break
    return _git_named(bytes(buf[:dst]), windows, path)


def _first_component(buf: bytearray, windows: bool) -> int:
    """offset_1st_component() of the NUL-ended `buf`: the length of its root (git_normalized())."""
    slash, backslash, colon = ord("/"), ord("\\"), ord(":")
    if not windows:
        return 1 if buf[0] == slash else 0
    seps = (slash, backslash)
    if not buf[0] & 0x80:                   # win32_has_dos_drive_prefix()
        pos = 2 if buf[0] and buf[1] == colon else 0
    else:
        i = 1
        while i < 4 and buf[i] & 0x80:      # skip the first UTF-8 character
            i += 1
        pos = i + 1 if buf[i] == colon else 0
    if not pos and buf[0] in seps and buf[1] in seps:   # a UNC path
        server_end = next((i for i in range(2, len(buf) - 1) if buf[i] in seps), None)   # strpbrk(pos + 2, "\\/")
        if server_end is None:
            return 0                        # malformed: no root
        pos = server_end + 1
        while buf[pos] and buf[pos] not in seps:
            pos += 1
    return pos + (1 if buf[pos] in seps else 0)


def _git_named(name: bytes, windows: bool, path: str) -> str:
    """The name git_normalized() leaves, as a string: os.fsdecode()'s on POSIX; on Windows, UTF-8, or refused."""
    if not windows:
        return os.fsdecode(name)
    try:
        return name.decode("utf-8")
    except UnicodeDecodeError as e:
        raise FailClosed(f"GIT_CONFIG_SYSTEM={path!r} normalizes, as Git for Windows normalizes it, to a name that is no "
                         f"UTF-8 ({name!r}): which file Git for Windows opens then is not modeled") from e


def builtin_system_config(env: dict) -> str | None:
    """Where git reads the system config file it is built with ($(prefix)/etc/gitconfig) from `env`: its path, as
    git names it, whether anything is there or not and whatever it holds, so that the commit's view looks it up
    as well (a link from it into the checkout leads to what the commit holds there). None only where git reads no
    such file from `env`: GIT_CONFIG_SYSTEM names the file instead (git_config_files() has it), or
    GIT_CONFIG_NOSYSTEM is true. The path is asked of git, never guessed, and apart from what is there:
    `git config --system --list` names the file as the origin of its entries (_system_config_listed(), the name
    as it is), or, where it cannot read it, in its message, where a name may not be shown as it is
    (_system_config_unread(): then `git var GIT_CONFIG_SYSTEM` names it, git 2.42 and later); a file there with
    no entries is named by git var (_system_config_var(): git 2.42 and later). Any other answer fails closed: a file there that git cannot read
    (unreadable, malformed, a directory), an answer this check does not recognize, a file an older git cannot
    name. Only a path is kept for the next call, as git names it (a string: nothing dropped from it); a failure
    is asked again."""
    if env.get("GIT_CONFIG_SYSTEM") is not None or (
            "GIT_CONFIG_NOSYSTEM" in env and git_bool("GIT_CONFIG_NOSYSTEM", env["GIT_CONFIG_NOSYSTEM"])):
        return None
    if not _BUILTIN_SYSTEM:
        # git's own messages: an unread file is recognized by git's words, then looked at here
        quiet = git_words_env({k: v for k, v in env.items() if k not in ("GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")})
        proc = _ask_git(["config", "--system", "--list", "--show-origin", "--no-includes", "-z"], quiet)
        if proc.returncode == 0 and proc.stdout:
            path = _system_config_listed(proc.stdout)
        elif proc.returncode == 0:
            path = _system_config_var(quiet)
        else:
            unread = UNREAD_CONFIG.match(proc.stderr) if proc.returncode == 128 else None
            path = _system_config_unread(unread.group(1), proc.stderr, quiet) if unread is not None else None
            if path is None or not _not_there(path):
                raise FailClosed(f"git cannot list its system config file (exit {proc.returncode}): "
                                 f"{printed(decode(proc.stderr))[:200]}")
        _BUILTIN_SYSTEM.append(path)
    return _BUILTIN_SYSTEM[0]


def git_words_env(env: dict) -> dict:
    """`env` for a git whose messages this check tells by their words: untranslated (LC_ALL=C, no LANGUAGE), and
    with nothing traced to stderr before them. Every GIT_TRACE* variable is dropped, and trace2's three targets are
    set off (GIT_TRACE2, GIT_TRACE2_EVENT and GIT_TRACE2_PERF as 0, which git takes over a trace2.*Target in its
    config). With GIT_TRACE=1 (or trace2 on in the config) a trace line came before git's words, which were then not
    told: the check failed closed where git reads its config, and the whole gate failed (break test of 43b032e,
    H4)."""
    words = {k: v for k, v in env.items() if k.upper() != "LANGUAGE" and not k.upper().startswith("GIT_TRACE")}
    words.update(LC_ALL="C", GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
    return words


def git_shown(text: bytes) -> bytes:
    """`text` as git shows it in a message (usage.c vreportf(), the same from git 2.34 to now): each control byte
    (0x00-0x1F and 0x7F) but TAB and LF shown as `?`. Bytes 0x80 and above are shown as they are."""
    return bytes(b if b >= 0x20 and b != 0x7F or b in (0x09, 0x0A) else 0x3F for b in text)


def _system_config_unread(named: bytes, message: bytes, quiet: dict) -> str:
    """The system config file git could not read, which git's message names as git shows a name (git_shown()), in
    a message cut at GIT_MESSAGE_MAX bytes. Where the name holds no `?` and the message is shorter, the name is the
    one git opened, byte for byte. Otherwise it may not be (a `?` may stand for a control byte, or the name may be
    cut): the name is asked of `git var GIT_CONFIG_SYSTEM` (git 2.42 and later), which prints it as it is. That
    name is taken only where git shows it as its message did and it is already normal, an absolute path with no
    `.` or `..` component and no repeated `/`. git var normalizes the name a second time, which leaves a normal
    one as it is, so that is the name git opened. An older git cannot name the file: that fails closed, with what
    to do."""
    if b"?" not in named and len(message) < GIT_MESSAGE_MAX:
        return git_named(named, "git names its system config file")
    path = _git_var_system(quiet)
    if path is None:
        raise FailClosed(f"git names its system config file only as {decode(named)!r} where it cannot read it: a "
                         "`?` there may stand for another byte (git shows each control byte as `?`), or the name "
                         "may be cut, and this git cannot name it otherwise (`git var GIT_CONFIG_SYSTEM` needs git "
                         "2.42 or later). Set GIT_CONFIG_SYSTEM to that file's path, or use git 2.42 or later")
    parts = path.split(b"/")
    if git_shown(path) != named or not path.startswith(b"/") or b"" in parts[1:-1] \
            or any(p in (b".", b"..") for p in parts):
        raise FailClosed(f"git var names {decode(path)!r} as its system config file, which is not the name git "
                         f"could not read ({decode(named)!r} as git shows it), or not a normal path")
    return git_named(path, "git var names its system config file")


def _ask_git(args: list[str], env: dict) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], env=env, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise FailClosed(f"git could not run to name its system config file ({e})") from e


def _system_config_listed(out: bytes) -> str:
    """The file `git config --system --list --show-origin --no-includes -z` names as the origin of every entry it
    printed (`file:<path>` NUL `<key>` [LF `<value>`] NUL, for each, as listed_records() reads them). Anything
    else fails closed, without showing what git printed."""
    what = "git config --system --list"
    records = listed_records(out, what)
    origins = {origin for origin, _ in records}
    if len(origins) != 1 or not next(iter(origins)).startswith(b"file:"):
        raise FailClosed(f"{what} printed {len(records)} entries from {len(origins)} origins, where this check "
                         "expects entries from one file: what it printed is not shown here, as a config key or "
                         f"value can hold a credential (run `{what} --show-origin -z` to see it)")
    return git_named(records[0][0][len(b"file:"):], "git names its system config file")


def _system_config_var(quiet: dict) -> str:
    """The system config file git just read and found no entries in, as `git var GIT_CONFIG_SYSTEM` names it
    (git 2.42 and later; the path git reads, normalized as git normalizes it). No global config is read for it
    (GIT_CONFIG_GLOBAL is the null device): what is asked is the system file's path. An older git cannot name
    the file, so whether the commit changes what is read there cannot be told: that fails closed, with what to
    do. A path that is not there is not the file git just read: that fails closed too."""
    path = _git_var_system(quiet)
    if path is None:
        raise FailClosed("git's system config file holds no entries, and this git cannot name it (`git var "
                         "GIT_CONFIG_SYSTEM` needs git 2.42 or later): whether the commit changes what git reads "
                         "there cannot be told. Set GIT_CONFIG_SYSTEM to that file's path, remove the empty file, "
                         "or use git 2.42 or later")
    name = git_named(path, "git var names its system config file")
    if _not_there(name):
        raise FailClosed(f"git var names {decode(path)!r} as its system config file, but nothing is there, "
                         "where git has just read that file")
    return name


def _git_var_system(quiet: dict) -> bytes | None:
    """The system config file's path as `git var GIT_CONFIG_SYSTEM` prints it (git 2.42 and later): the bytes git
    printed, its own line ending off, nothing else. None where git is older and has no such variable. No global
    config is read for it (GIT_CONFIG_GLOBAL is the null device): what is asked is the system file's path. Any
    other answer, or a path that is not absolute, fails closed."""
    proc = _ask_git(["var", "GIT_CONFIG_SYSTEM"], {**quiet, "GIT_CONFIG_GLOBAL": os.devnull})
    if proc.returncode == 129 and proc.stderr.startswith(b"usage: git var"):
        return None
    path = proc.stdout[:-1]
    if proc.returncode != 0 or not proc.stdout.endswith(b"\n") \
            or not os.path.isabs(git_named(path, "git var names its system config file")):
        raise FailClosed(f"git cannot name its system config file (git var exit {proc.returncode}): "
                         f"{printed(decode(proc.stdout + proc.stderr))[:200]!r}")
    return path


def _not_there(path: str) -> bool:
    """Whether nothing is at `path`, links followed (ENOENT, or ENOTDIR on the way): what git skips. What is there
    and cannot be looked up is there."""
    try:
        os.stat(path)
    except OSError as e:
        return e.errno in (errno.ENOENT, errno.ENOTDIR)
    return False


# A key as `git config --list` prints one (config.c get_base_var(), get_extended_base_var(), get_value(), and
# git_config_parse_key() for a command line's): before its last `.`, something, and the name after it, lowercased, a
# letter then letters, digits and `-`. What comes before is a section, lowercased (letters, digits, `-`), alone, or
# a section, perhaps empty, then `.` and anything but LF and NUL: a subsection as written, or the rest of an old
# `[section.sub]` form, lowercased. git prints an empty section before a subsection (`[ "Sub"]` is `.Sub.<name>`,
# `-c .Sub.k=v` is `.Sub.k`), and never a key with nothing before its last `.`. A corrupt file can make git print
# one that is none of these: a NUL in a quoted subsection cuts the key there (`[s "Ab<NUL>c"]` lists `s.Ab`, and
# `[s "<NUL>"]` lists `s.`). Such a key fails closed, stricter than git on purpose; a cut key that is still in this
# form (`[s "a<NUL>b"]` lists `s.a`) is read as git lists it.
LISTED_KEY = re.compile(rb"(?:[a-z0-9-]+|[a-z0-9-]*\.[^\n\0]*)\.[a-z][a-z0-9-]*")
_BUILTIN_SYSTEM: list[str] = []     # the path is fixed when git is built: a path is kept
# git config's whole answer, untranslated, where it cannot read the file it lists (builtin/config.c die_errno(),
# exit 128); the name in it as git shows it (git_shown())
UNREAD_CONFIG = re.compile(rb"fatal: unable to read config file '(.*)': [^\n]*\n?\Z", re.S)
# the most git writes of one message, its LF included (usage.c vreportf(): msg[4096], cut at 4095 bytes)
GIT_MESSAGE_MAX = 4096
# the origins `git config --show-origin` names (config.c, the same from git 2.34 to now), each then `:`
CONFIG_ORIGINS = (b"blob", b"file", b"standard input", b"submodule-blob", b"command line")
# the origins git always names a file or blob for, after the `:` (a command line or standard input has none)
NAMED_ORIGINS = (b"blob", b"file", b"submodule-blob")


def listed_records(out: bytes, what: str) -> list[tuple[bytes, bytes]]:
    """The records of a `git config --list --show-origin -z` answer, as git writes each (config.c
    show_config_origin(), show_all_config(), the same from git 2.34 to now): `<type>:<name>` NUL `<key>`
    [LF `<value>`] NUL, the type one git names (CONFIG_ORIGINS), a name where git always gives one
    (NAMED_ORIGINS) and none where it never does (a command line, standard input), the key as git prints one
    (LISTED_KEY). An answer not in that form fails closed, and the
    refusal names the record by its place, never what is in it: a config key (`url.<url>.insteadOf`) or value
    can hold a credential, and this message is printed."""
    fields = out.split(b"\0")
    origins, entries = fields[0:-1:2], fields[1:-1:2]
    if fields[-1] or len(origins) != len(entries):
        raise FailClosed(f"{what} printed an answer that does not end as git ends one (an origin, NUL, an entry, "
                         f"NUL, for each): it is not shown here, as a config key or value can hold a credential "
                         f"(run `{what} --show-origin -z` to see it)")
    for place, (origin, entry) in enumerate(zip(origins, entries), 1):
        kind, colon, name = origin.partition(b":")
        if not colon or kind not in CONFIG_ORIGINS or (kind in NAMED_ORIGINS) != bool(name) \
                or not LISTED_KEY.fullmatch(entry.partition(b"\n")[0]):
            raise FailClosed(f"{what} printed {len(origins)} entries, and entry {place} is not one as git writes "
                             "it (`<origin>:<name>` NUL `<key>` [LF `<value>`] NUL, the origin one git names, the "
                             "key a section, `.`, a name): it is not shown here, as a config key or value can "
                             f"hold a credential (run `{what} --show-origin -z` to see it)")
    return list(zip(origins, entries))


def repository_path(checkout: Path, env: dict, option: str) -> str:
    """The path `git rev-parse <option>` prints in `checkout`, as git names it (a relative one is relative to
    `checkout`). The output is read as bytes and only git's own line ending comes off, as
    tools/run_regression.py's _git_path() reads it: a path may hold or end in a newline, a carriage return or
    spaces. Fails closed where git finds no repository there or prints no path: then the files git reads there
    cannot be listed."""
    try:
        proc = subprocess.run(["git", "-C", str(checkout), "rev-parse", option], env=env, capture_output=True,
                              timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise FailClosed(f"git rev-parse could not run ({e})") from e
    if proc.returncode != 0:
        raise FailClosed(f"git finds no repository in {checkout} (rev-parse {option}: exit {proc.returncode}), so "
                         f"the repository's config files cannot be listed: {printed(decode(proc.stderr))[:200]}")
    out = proc.stdout[:-1] if proc.stdout.endswith(b"\n") else b""
    if sys.platform == "win32" and out.endswith(b"\r"):
        out = out[:-1]  # no Windows path ends in a carriage return
    if not out:
        raise FailClosed(f"git rev-parse {option} in {checkout} printed no path ({proc.stdout[:200]!r})")
    return git_named(out, f"git rev-parse {option} in {checkout} prints")


def repository_config_files(checkout: Path, env: dict) -> list[str]:
    """The repository's own config files where git reads them in `checkout`, as git names them: <common dir>/config
    and <git dir>/config.worktree (read only with extensions.worktreeConfig, worktree_config_read(); listed either
    way, and read as a file git leaves unread where git does not read it). A relative name is
    relative to `checkout`, as git's own. Each directory is asked for on its own (repository_path()); where git
    finds no repository in `checkout` this fails closed, as the --user-checkout run is a run in a checkout."""
    git_dir = repository_path(checkout, env, "--git-dir")
    common_dir = repository_path(checkout, env, "--git-common-dir")
    return [common_dir + "/config", git_dir + "/config.worktree"]


def worktree_config_read(common_config: str, checkout: Path) -> bool:
    """Whether git reads <git dir>/config.worktree in `checkout`: only where the repository's common config file,
    `common_config` as repository_config_files() names it, itself sets extensions.worktreeConfig true and sets
    core.repositoryformatversion, other than -1, each its last value winning (setup.c check_repo_format() and
    handle_extension_v0() read that file alone, with no includes; read_repository_format() clears the format, the
    extension with it, where the version is -1 or not set). Shown with git 2.43: set in an include, the global file,
    -c or GIT_CONFIG_COUNT, the extension leaves config.worktree unread, and so it does with the version not set or
    -1 (GPT review of 4c257ce, R42-F1); a version above 1 leaves the repository unread. Asked of git's own parser,
    which reads the one file so (`git config --file <it> --no-includes --type=int|bool --get`, which -c does not
    reach either): the version not set (exit 1, nothing printed) or -1, or the extension `false` or not set, is
    unread. Any other answer, a value git refuses (which stops git in the checkout) or git not running, is taken as
    read, the stricter (GPT review of 14aef33, R41-F1)."""
    def ask(key: str, kind: str) -> bytes | None:
        """The key's last value as git reads it as `kind`, b"" where it is not set, None for any other answer."""
        try:
            proc = subprocess.run(["git", "-C", str(checkout), "config", "--file",
                                   user_checkout.raw_path(common_config, checkout), "--no-includes",
                                   f"--type={kind}", "--get", key], env=git_env(), capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 1 and not proc.stdout:
            return b""
        value = proc.stdout.rstrip(b"\r\n")
        return value if proc.returncode == 0 and value else None

    if ask("core.repositoryformatversion", "int") in (b"", b"-1"):
        return False
    return ask("extensions.worktreeConfig", "bool") not in (b"", b"false")


def config_entries(env: dict, checkout: Path | None = None) -> list[ConfigEntry]:
    """All git config entries in file order (`--show-origin`), for chain computation, as git
    reads them in `checkout` (default: the working directory). Read as git writes them with -z
    (`<origin>` NUL `<key>` [LF `<value>`] NUL), each as it is: without -z a value holding a
    newline reads as more entries, and a key whose subsection holds `=` is cut there. A key
    with no value (`[credential] helper`, no `=`) is no value and is left out, as before.
    An answer that is not in that form fails closed (listed_records())."""
    where = ["-C", str(checkout)] if checkout is not None else []
    try:
        proc = subprocess.run(["git", *where, "config", "--list", "--show-origin", "-z"], env=env,
                              capture_output=True, timeout=60)
    except OSError as e:
        raise FailClosed(f"git config could not run ({e})") from e
    if proc.returncode != 0:
        raise FailClosed(f"git config --list failed (exit {proc.returncode}): "
                         f"{printed(decode(proc.stderr))[:200]}")
    out: list[ConfigEntry] = []
    for origin, entry in listed_records(proc.stdout, "git config --list"):
        key, newline, value = entry.partition(b"\n")
        if newline:
            out.append(ConfigEntry(decode(origin), decode(key), decode(value)))
    return out


# How git finds the sections `[credential "<URL>"]` for a request, as its source has it (credential.c, urlmatch.c and
# url.c, 2.34 to 2.54) and as git itself answers (C85). These versions differ for a host name with a character other
# than a letter, a digit or one of `.-:[]`. One with an `_` is taken as 2.43 takes it, for a name as any other, where
# 2.34 takes a URL's path for that path alone, and from 2.48 on no full URL names it. One with any other is named by no
# full URL.

def _url_parts(url: bytes) -> tuple[bytes | None, ...] | None:
    """The protocol, user, host (with its port) and path that `url`, or a part of one, has, decoded, and None for each
    it has not (credential_from_url_1()). None for one with a line end in it, which git does not take."""
    def decoded(part: bytes) -> bytes:      # url_decode_mem() leaves what is before a `:` as it is
        kept = max(part.find(b":"), 0)
        return part[:kept] + re.sub(b"%(?!00)([0-9A-Fa-f]{2})", lambda m: bytes.fromhex(m[1].decode()), part[kept:])
    protocol, _, rest = url.partition(b"://") if b"://" in url else (b"", b"", url)
    authority = re.match(b"[^/?#]*", rest)[0]
    login, at, host = authority.partition(b"@") if b"@" in authority else (b"", b"", authority)
    user, _, password = login.partition(b":")
    path = decoded(rest[len(authority):].lstrip(b"/"))
    parts = (protocol or None, decoded(user) if at else None, decoded(host) or None,
             path[:1] + path[1:].rstrip(b"/") or None)
    return None if any(b"\n" in part for part in (*parts, decoded(password)) if part) else parts


def _normal_url(url: bytes, wildcard: bytes = b"") -> tuple[bytes, bytes | None, list[bytes], bytes, bytes] | None:
    """The scheme, user, host's labels, port and path of a full URL as git compares them (url_normalize_1()): scheme and
    host in lower case, no default port, a %XX only for a `%` or a delimiter, no `.` or `..` in the path. None for a URL
    git does not take: another character in its host, a port that is none, a `%` with no two hex digits, a `..` too
    many."""
    def escaped(part: bytes) -> bytes:
        def one(m: re.Match) -> bytes:
            char = bytes.fromhex(m[1].decode())
            return m[0].upper() if char in b"%:/?#[]@!$&'()*+,;=" else char
        return re.sub(b"%([0-9A-Fa-f]{2})", one, part)
    m = re.fullmatch(b"(?s)([A-Za-z][A-Za-z0-9+.-]*)://(?:([^/?#@]*)@)?([^/?#]*)(?:/([^?#]*))?(.*)", url)
    host = m and re.fullmatch(b"(?!:)([][A-Za-z0-9._:" + wildcard + b"-]+?)(?::([^]:]*))?", m[3])
    if not host or re.search(b"%(?![0-9A-Fa-f]{2})", url):
        return None
    scheme, port = m[1].lower(), (host[2] or b"").lstrip(b"0")
    if host[2] and not (re.fullmatch(b"[0-9]{1,5}", port) and int(port) < 65536):
        return None
    path: list[bytes] = []
    for part in map(escaped, (m[4] or b"").split(b"/")):
        if part == b"..":
            if not path:
                return None
            path.pop()
        elif part != b".":
            path.append(part)
    return (scheme, None if m[2] is None else escaped(m[2]).partition(b":")[0],
            host[1].lower().removesuffix(b".").split(b"."),
            b"" if (scheme, port) in ((b"http", b"80"), (b"https", b"443")) else port,
            b"/" + b"/".join(path) + escaped(m[5]))


def _section_matches(section: bytes, asked: tuple[bytes | None, ...], sent: tuple | None) -> bool:
    """Whether git takes `[credential "<section>"]` for a request: `asked`, its _url_parts(), and `sent`, its
    _normal_url(). A full URL matches as in match_urls(): a `*` is any one label of the host, no user is any, and a path
    holds all below it. Any other section, as `example.com`, matches by the parts it has, each as it is written
    (match_partial_url())."""
    full = _normal_url(section, b"*")
    if full is None:
        parts = _url_parts(section)
        return parts is not None and all(part in (None, of) for part, of in zip(parts, asked))
    return (sent is not None and full[0] == sent[0] and full[1] in (None, sent[1]) and full[3] == sent[3]
            and len(full[2]) == len(sent[2]) and all(label in (b"*", of) for label, of in zip(full[2], sent[2]))
            and (sent[4] + b"/").startswith(full[4].removesuffix(b"/") + b"/"))


def helper_chain(url: str, entries: list[ConfigEntry]) -> list[str]:
    """The credential helpers git asks for `url`, in order, worked out and not run: each `credential.helper`, and each
    `credential.<section>.helper` whose section matches (_section_matches()), in config file order; an empty value
    clears the list so far (gitcredentials(7)). A `credential.username` is the user of a request without one for the
    sections after it that are no full URL. No section matches a `url` git cannot be asked for."""
    asked = _url_parts(url.encode("utf-8", "surrogatepass"))
    if asked is None or asked[0] is None:
        asked = sent = None
    else:
        protocol, user, host, path = asked = (asked[0], asked[1], asked[2] or b"", asked[3])
        sent = None if re.search(b"[/?#@]", host) else _normal_url(
            protocol + b"://" + (quote(user, safe="").encode() + b"@" if user else b"") + host
            + (b"/" + quote(path).encode() if path else b""))
    chain: list[str] = []
    for e in entries:
        section, dot, name = e.key.removeprefix("credential.").rpartition(".")
        if not e.key.startswith("credential.") or name not in ("helper", "username") or dot and not (
                asked and _section_matches(section.encode("utf-8", "surrogatepass"), asked, sent)):
            continue
        if name == "username":
            if asked and not user:
                asked = (asked[0], e.value.encode("utf-8", "surrogatepass"), *asked[2:])
        elif e.value.strip():
            chain.append(e.value.strip())
        else:
            chain = []          # the documented reset
    return chain


def helper_kind(helper: str) -> str:
    low = helper.lower().lstrip("!").strip().strip("'\"")
    if any(m in low for m in MANAGER_MARKERS):
        return "manager"
    if any(m in low for m in STORE_MARKERS):
        return "store"
    if "gh" in low and "auth" in low:
        return "gh"
    if low.startswith("!"):
        return "custom"
    return low or "empty"


# ---------------------------------------------------------------- .git-credentials

@dataclass(frozen=True)
class CredentialFileEntry:
    line: int
    host: str               # as git reads it: decoded, without its port
    user: str
    port: str = ""
    written: str = ""       # the host as the line has it: the baseline's key for the entry
    named: bool = True      # False where the host is none, or may be a part of the password: it is not shown then
    scheme: str = "https"

    @property
    def shown_host(self) -> str:
        if not self.named:
            return "a host (not shown: it may be a part of the password)"
        return self.host + (f":{self.port}" if self.port else "")

    @property
    def url(self) -> str:
        """The URL git reads the entry for: its host and port are written so that helper_chain() reads them back."""
        return f"{self.scheme}://" + quote(self.host + (f":{self.port}" if self.port else ""), safe="")


@dataclass(frozen=True)
class MalformedCredentialLine:
    line: int
    reason: str


def host_and_port(authority: str) -> tuple[str, str]:
    """A URL's host and port as git reads them: percent-decoded, then split (git writes `git.example.com%3a8443`)."""
    decoded = decode(unquote_to_bytes(authority))
    end = decoded.find("]") + 1 if decoded.startswith("[") else 0
    host, _, port = decoded[end:].partition(":")
    return decoded[:end] + host, port


def host_is_told(host: str, port: str, after: str) -> bool:
    """Whether `host` is the entry's host, and no part of a password that holds an unencoded `@`: `after`, what follows
    it in the line, holds no `@`, or only those of a path such as `/@scope/name` below a host with a dot."""
    if not a_host(host) or not re.fullmatch(r"\d*", port):
        return False
    return "@" not in after or ("." in host and re.search(r"[^/]@", after) is None
                                and "." not in re.split("[/?#]", after.rpartition("@")[2], maxsplit=1)[0])


def parse_credentials_file(text: str) -> tuple[list[CredentialFileEntry], list[MalformedCredentialLine]]:
    """Parse git's store-file format. Only host and username are returned: the password part of the URL is never
    retained. As git reads a line (credential.c): the password ends at the first `@`, the host at a `/`, `?` or `#`,
    and it is percent-decoded before its port is split off (host_and_port()). An `@` the password holds unencoded puts
    the rest of it in the host: a second `@` in the host is a malformed line, and where one after it may be the
    password's (host_is_told()) the host is not shown."""
    good: list[CredentialFileEntry] = []
    bad: list[MalformedCredentialLine] = []
    for n, raw in enumerate(re.split(r"\r?\n|\r", text), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "://" not in line or "@" not in line.split("://", 1)[1].split("/", 1)[0]:
            bad.append(MalformedCredentialLine(n, "not a scheme://user@host URL"))
            continue
        scheme, _, rest = line.partition("://")
        userinfo, _, hostpart = rest.partition("@")
        authority = re.split("[/?#]", hostpart, maxsplit=1)[0]
        written = hostpart.split("/", 1)[0].split(":", 1)[0]
        if "@" in authority:
            bad.append(MalformedCredentialLine(n, "it has more than one `@` before its path, so git reads a wrong "
                                                  "host: write an `@` in the user name or the password as %40"))
            continue
        host, port = host_and_port(authority)
        if not host or not scheme:
            bad.append(MalformedCredentialLine(n, "missing scheme or host"))
            continue
        user = userinfo.split(":", 1)[0]
        good.append(CredentialFileEntry(n, host, user, port, written,
                                        host_is_told(host, port, hostpart[len(authority):]), scheme))
    return good, bad


# ---------------------------------------------------------------- loose secret files

def resolve_secrets_dir(override: Path | None) -> Path | None:
    """<home>/.secrets/holdshort, or the explicit override (tests)."""
    if override is not None:
        return override
    home = user_home()
    if home is None:
        return None
    return home / SECRETS_DIR_NAME


def surface_locations(env: dict | None = None) -> dict[str, Path | None]:
    """Where each file surface is read, resolved from `env` (default os.environ) as inspect()
    reads it: gh's config dir, the store file, the secrets dir and the legacy folder."""
    env = env if env is not None else os.environ
    home = user_home(env)
    return {
        "gh config dir": resolve_gh_config_dir(None, env),
        "credentials file": home / CREDENTIALS_FILE_NAME if home else None,
        "secrets dir": home / SECRETS_DIR_NAME if home else None,
        "legacy custody folder": home / LEGACY_SECRETS_DIR_NAME if home else None,
    }


def refuse_legacy_secrets_dir(home: Path | None) -> None:
    """Fail closed while <home>/.secrets/smart-router exists (ADR-0003), or whether it exists cannot be told (its
    lookup fails otherwise than with nothing there: a loop, no permission; os.path.lexists() took that for no
    folder). Nothing there is taken only where what is above it can be looked up (user_checkout.unresolved()):
    Windows reports a folder below a link loop as nothing there. Nothing in it is read."""
    if home is None:
        return
    legacy = home / LEGACY_SECRETS_DIR_NAME
    try:
        os.lstat(legacy)            # in any form: a link to it, even one that leads nowhere, is the old name
    except OSError as e:
        why = user_checkout.unresolved(legacy, e)
        if why is None:
            return
        raise FailClosed(f"whether the legacy custody folder {legacy} is there cannot be told "
                         f"({user_checkout.why_unknown(e, why)})") from e
    else:
        raise FailClosed(f"legacy custody folder {legacy} is present; rename it to "
                         f"{home / SECRETS_DIR_NAME}, or move its files into that folder if it "
                         "already exists (ADR-0003, CHANGELOG migration)")


def plaintext_names(secrets_dir: Path | None) -> tuple[list[str], str]:
    """Top-level entry names under the secrets dir. Contents are NEVER read.

    Returns (names, description). A missing dir (or a link that leads nowhere) is
    clean; a present-but-unlistable dir, one that cannot be looked up (a link loop,
    no permission), or an override that is not a directory is fail-closed — an
    unreadable dir could be hiding key files, and is not absent.
    """
    if secrets_dir is None:
        return [], "no user home resolvable"
    what = user_checkout.what_is_at(secrets_dir)
    if what in ("missing", "a link that leads nowhere"):
        return [], f"no {SECRETS_DIR_NAME} dir at {secrets_dir}"
    if what == "file" or what.startswith("neither"):
        raise FailClosed(f"{secrets_dir} exists but is not a directory")
    if what != "dir":
        raise FailClosed(f"{secrets_dir} cannot be looked up ({what})")
    try:
        names = sorted(e.name for e in secrets_dir.iterdir())
    except OSError as e:
        raise FailClosed(f"{secrets_dir} cannot be listed ({e})") from e
    return names, f"{secrets_dir} ({len(names)} top-level entr(ies), names only)"


# ---------------------------------------------------------------- findings

@dataclass
class Finding:
    cls: str
    subject: str        # stable baseline key: a store target, or file:<host>/hosts:<host>
    reason: str
    fix: str
    hidden_as: str = ""     # what to show for a subject that may hold a password or a token; no baseline covers it

    def render(self) -> list[str]:
        fix = self.fix + (UNCOVERED if self.hidden_as and not self.subject.startswith("commit:") else "")
        return [f"  - {self.cls}: {self.hidden_as or self.subject}", f"      {self.reason}", f"      fix: {fix}"]


# A key with `***` would cover each credential that shows the same, and one as it is would put the secret in the
# repository; so there is none
UNCOVERED = (" — no baseline entry can cover it: its name may hold a password or a token, for all to read who list "
             "it, so it is to be removed or replaced")


def marked(findings: list[Finding]) -> list[Finding]:
    """`findings`, each one whose subject holds a secret marked so."""
    for f in findings:
        if not f.hidden_as and shown_key(f.subject) != f.subject:
            f.hidden_as = shown_key(f.subject)
    return findings


def hygiene_findings(entries: list[StoreEntry], store_available: bool,
                     hosts: dict[str, HostInfo] | None,
                     cred_entries: list[CredentialFileEntry],
                     malformed: list[MalformedCredentialLine],
                     config: list[ConfigEntry],
                     secret_names: list[str] | None = None) -> tuple[list[Finding], list[str], list[str]]:
    """(findings, informational lines, other (unjudged) store targets)."""
    findings: list[Finding] = []
    info: list[str] = []
    other: list[str] = []
    hosts = hosts or {}

    def chain_for(url: str) -> list[str]:
        return helper_chain(url, config)

    for e in entries:
        target = e.target
        if target.startswith("gh:"):
            rest = target[len("gh:"):]
            host, _, user = rest.partition(":")
            user = user.strip()
            its_host, _, its_user = shown(target)[len("gh:"):].partition(":")
            if host not in hosts:
                where = ("no hosts.yml at all (no persisted gh session)" if hosts == {}
                         else f"gh's hosts.yml has no entry for {its_host}")
                findings.append(Finding(
                    "orphaned-gh-keyring-token", target,
                    f"{where}: a live credential no gh session manages — `gh auth status` "
                    "cannot see it, yet gh's git-credential helper still serves it to git",
                    f'adopt it (`gh auth login`) or delete it (`cmdkey /delete:"{shown(target)}"`)'))
            elif user and hosts[host].users and user not in hosts[host].users:
                findings.append(Finding(
                    "stale-gh-keyring-token", target,
                    f"token for account '{its_user.strip()}', which hosts.yml does not list for {its_host} "
                    f"(configured: {', '.join(sorted(map(shown_account, hosts[host].users))) or 'none'})",
                    f'cmdkey /delete:"{shown(target)}"  (or `gh auth logout --hostname {its_host}`)'))
        elif target.startswith("git:"):
            url = target[len("git:"):]
            chain = chain_for(url)
            kinds = [helper_kind(h) for h in chain]
            if "manager" not in kinds:
                helpers = ", ".join(map(shown_helper, chain)) if chain else "(none)"
                findings.append(Finding(
                    "stale-git-credential", target,
                    f"no OS-store helper reads this entry for {shown(target)[len('git:'):]} — effective chain: "
                    f"{helpers}",
                    f'cmdkey /delete:"{shown(target)}"  (' + ("with the target as `cmdkey /list` names it; "
                                                              if shown(target) != target else "")
                    + "restore Git Credential Manager for this URL only if the entry should be live)"))
        else:
            other.append(shown(target))

    if store_available and hosts:
        targets = [e.target for e in entries]
        for host, hinfo in sorted(hosts.items()):
            has_token = any(t.startswith(f"gh:{host}:") or t == f"gh:{host}" for t in targets)
            if not has_token and not hinfo.inline_token:
                findings.append(Finding(
                    "stale-hosts-entry", f"hosts.yml:{host}",
                    f"hosts.yml lists {shown_host(host)} but the OS store holds no gh token for it and "
                    "hosts.yml has no inline token — gh believes it is logged in and has "
                    "nothing to authenticate with",
                    f"`gh auth login --hostname {shown_host(host)}`  (or `gh auth logout --hostname "
                    f"{shown_host(host)}`)"))
            elif hinfo.inline_token:
                info.append(f"hosts.yml lists {shown_host(host)} with an inline oauth_token (plaintext "
                            "at rest by the operator's choice) — the OS store would be safer")

    for entry in cred_entries:
        chain = chain_for(entry.url)
        if "store" not in [helper_kind(h) for h in chain]:
            findings.append(Finding(
                "stale-plaintext-credential", f"store-file:{entry.written}",
                f"{CREDENTIALS_FILE_NAME} line {entry.line} holds a credential for "
                f"{entry.shown_host}, whose helper chain does not include the `store` helper — "
                "git will never read it",
                f"remove that line (or configure credential.helper=store if it is intended)",
                hidden_as="" if entry.named else f"store-file:line-{entry.line}"))
        else:
            info.append(f"{CREDENTIALS_FILE_NAME} is in use for {entry.shown_host} "
                        "(plaintext at rest, by the operator's own helper choice)")
    for bad in malformed:
        findings.append(Finding(
            "stale-plaintext-credential", f"store-file:line-{bad.line}",
            f"{CREDENTIALS_FILE_NAME} line {bad.line} is not a usable entry ({bad.reason})",
            "fix or remove that line"))

    for name in secret_names or []:
        findings.append(Finding(
            "plaintext-credential-file", f"plaintext-file:{name}",
            f"{SECRETS_DIR_NAME}/{name} holds key material at rest outside any credential "
            "store (flagged by name only — contents were never read)",
            "move each key into Windows Credential Manager, delete the file, then prune "
            "this baseline entry"))

    return marked(findings), info, other


def committed_locations(tree: Path, checkout: Path) -> dict[str, list[tuple[Path, "user_checkout.Location"]]]:
    """Where the commit changes what this check reads: each location a --user-checkout run on `checkout`
    reads (surface_locations(); gh's config dir by its hosts.yml), from each of user_checkout.readings(),
    with what the stash-based hook's checkout held there (user_checkout.committed()). A location where the
    commit changes nothing, outside the checkout or where the working tree leads to the same entry, is the
    --user-checkout run's, and is not listed."""
    out: dict[str, list[tuple[Path, user_checkout.Location]]] = {}
    seen: set[tuple[str, str]] = set()
    for env in user_checkout.readings(RELATIVE_FROM_CHECKOUT):
        for role, where in surface_locations(env).items():
            if where is None:
                continue
            if role == "gh config dir":
                role, where = "gh hosts file", where / "hosts.yml"
            if (role, str(where)) in seen:
                continue
            seen.add((role, str(where)))
            loc = user_checkout.committed(where, checkout, tree)
            if loc is not None:
                out.setdefault(role, []).append((where, loc))
    return out


MAX_INCLUDE_DEPTH = 10      # git config.c: nested includes git follows before it refuses to run
# git's words, untranslated and with no trace before them (git_words_env()), where it will not expand a ~user/ path,
# which it shows as git_shown() does (config.c git_config_pathname() die()s so, interpolate_path() having found no such
# user): its whole stderr then, at exit 128. Seen so with git 2.43; C63 asks each git CI runs, whose refusal must be
# told by these words. Matched exactly, and never loosened to match more: a refusal whose words differ is none this
# check saw git make, and the include fails closed, not skipped (GPT review of 43b032e, R40-F1). So it is where git
# 2.43 cuts its message, at 4096 bytes, for a path near that long (C67, which follows each git CI runs); and it
# would be with a git that ends the line with CRLF, or words or an encoding of the path other than these
UNEXPANDED_USER = b"fatal: failed to expand user dir in: '%s'\n"


def git_expanded(value: str, refused: list[str] | None = None) -> str | None:
    """`value`, an include path that begins with %(prefix)/ or ~user/, as the git that runs expands it, asked of
    git itself (`git config --type=path --default`, reading /dev/null, an absolute path, which Git for Windows
    opens as its `nul`). %(prefix)/: the directory git is installed in joined with the rest, or the rest alone
    where it is absolute (path.c interpolate_path(), exec-cmd.c system_path()), so `%(prefix)/../..` and
    `%(prefix)//` lead anywhere, the checkout too; `value` unchanged where this git does not expand %(prefix)/
    (include_target() then takes it from the including file's directory, as that git does). ~user/: that user's
    home as git looks the user up (getpwnam()), which Python's pwd module may not see as git does (break test of
    a03f4bb, H4). None where git cannot expand it, or cannot run: the include is then refused in every file
    (committed_git_config()), as where it leads cannot be told, but for a ~user/ one git would not expand in a file
    the commit does not change. `refused`, where given, then gets what git said, and only for that answer: exit 128,
    nothing printed, and git's own words (git_words_env()), naming this path (UNEXPANDED_USER). Any other failure
    (another exit, another message, a warning before it, a signal) is no refusal of the path that git was seen to
    make, and leaves `refused` empty, so that the include fails closed in every file: a failure was taken for git's
    refusal and so skipped (GPT review of f536b68, R39-F1)."""
    quiet = git_words_env(git_env())        # git's own words: its refusal is told by them
    try:
        proc = subprocess.run(["git", "config", "--file", "/dev/null", "--type=path", "--default", value, "-z",
                               "--get", "holdshort.include"], env=quiet, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        if refused is not None and names_a_user(value) and proc.returncode == 128 and not proc.stdout:
            try:
                named = value.encode("utf-8") if GIT_NAMES_ARE_UTF8 else os.fsencode(value)
            except UnicodeEncodeError:
                named = None
            if named is not None and proc.stderr == UNEXPANDED_USER % git_shown(named):
                refused.append(f"exit {proc.returncode}: {printed(decode(proc.stderr).strip())[:200]}")
        return None
    if not proc.stdout.endswith(b"\0"):
        return None
    try:
        return git_path(proc.stdout[:-1])
    except UnicodeDecodeError:
        return None


def names_a_user(value: str) -> bool:
    """True for an include path that begins with ~user (git expands ~ alone and ~/ from HOME)."""
    return value.startswith("~") and value[1:2] not in ("", "/")


def include_target(value: str, including: str, home: str | None, refused: list[str] | None = None) -> str | None:
    """Where git looks for the file an include.path or includeIf.*.path `value` names, in the file git names
    `including` (config.c handle_path_include(), path.c interpolate_path()): ~/ is HOME, ~user/ that user's
    home, %(prefix)/ the directory git is installed in, both as git expands them (git_expanded()), a relative path is
    taken from the including file's directory as git names it, and one that begins with a separator is kept as it
    is, on every Python version (git takes it for absolute). None where git cannot expand it (`refused` then gets
    what git said, where git ran and would not: git_expanded()). %(prefix)/ was taken for a place no checkout
    holds and its include left unread, where `%(prefix)/../..` or `%(prefix)//` leads anywhere: a commit's
    .gitconfig that included the commit's own file so, one git cannot read, passed clean (break test of a7ec5f9,
    H1)."""
    if value.startswith("%(prefix)/") or names_a_user(value):
        # a ~user/ include was expanded with Python's pwd module, and skipped in a file the commit does not change
        # where pwd could not name the user, though git, which looks the user up itself, followed it to the
        # commit's own malformed file (break test of a03f4bb, H4)
        expanded = git_expanded(value, refused)
        if expanded is None:
            return None
        value = expanded
    elif value.startswith("~"):
        if home is None:
            return None
        value = home + value[1:]
    # git takes a path that begins with a separator for an absolute one (is_absolute_path()). On Windows, Python 3.13
    # and later no longer take one with no drive for absolute (ntpath.isabs("/x") is False), and the value was joined
    # below the including file's directory, where git does not look, while 3.10 to 3.12 kept it (break test of
    # 4b9b2dc). Kept, it is taken from the checkout's drive (raw_path() on 3.13), or refused as rooted on the current
    # drive (windows_full(), where os.path.isabs() takes it for absolute).
    if os.path.isabs(value) or value[:1] in (os.sep, os.altsep or os.sep):
        return value
    cut = max(including.rfind("/"), including.rfind(os.sep))
    return including[:cut + 1] + value


def access_refused(path: Path) -> bool:
    """Whether git's access(path, R_OK) fails with EACCES there (wrapper.c access_or_die()): this user may not
    read the file, or search a directory on the way. git skips a global or XDG file it finds so
    (ACCESS_EACCES_OK, config.c do_git_config_sequence()). os.access() asks git's question, for the same (real)
    user; where it says no, an open() tells EACCES from any other failure, which is left to the read that
    follows (config_list()) to judge, as git dies there."""
    if os.access(path, os.R_OK):
        return False
    try:
        os.close(os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0)))
    except PermissionError as e:
        return e.errno == errno.EACCES
    except OSError:
        return False
    return False


def config_list(path: Path, checkout: Path) -> subprocess.CompletedProcess:
    """`git config --file path --no-includes --list -z`, as git reads one file: its entries, includes unread."""
    try:
        return subprocess.run(["git", "-C", str(checkout), "config", "--file", str(path), "--no-includes",
                               "--list", "-z"], env=git_env(), capture_output=True, timeout=60)
    except OSError as e:
        raise FailClosed(f"git config could not run ({e})") from e


def committed_git_config(tree: Path, checkout: Path) -> list[str]:
    """Every git config file the commit changes where git reads in `checkout`, checked as git reads it; returns
    what was read. The files are those git reads there, for each of user_checkout.readings() (git_config_files(),
    the system file git is built with, the repository's own config), and every file their include.path and
    includeIf.*.path entries name, followed as git follows them (include_target(); every condition taken as
    met), each looked up as the stash-based hook's checkout held it (user_checkout.locate()). A file the commit
    changes (user_checkout.changes()), or that a file the commit changes includes, fails closed where git would
    refuse it: a directory or anything else but a file, a file git cannot parse, an include git cannot expand,
    a lookup error, includes nested deeper than git follows, a remote.<name>.url in a file an includeIf includes
    (directly or not) where any file read has an includeIf hasconfig:remote.*.url: key, one of the two the commit's
    (over every reading, as every condition is taken as met). A %(prefix)/ or ~user/ include whose expansion cannot
    be asked of git (git_expanded()), and on Windows an include path that is no UTF-8, fail closed in any file,
    changed or not; a ~user/ include git would not expand is skipped in a file the commit does not change that git
    may leave unread (an includeIf on the way to it, its own entry's or one that includes the file, a file this
    check's own git does not read, or a config.worktree git does not read, worktree_config_read()), as git leaves
    it unread there and cannot run where it reads it; elsewhere it
    fails closed, as that git read it, and git's words then tell of a lookup that failed. One that
    is not there is skipped, as git skips it, and so is a global or XDG file this user may not read (EACCES,
    access_refused()), but not one the commit's tree holds, whose refusal is the tree's; git reads the system file,
    the repository's and every include with no such allowance, and dies, so there EACCES fails closed. A file the
    commit holds that git reads by its path in the checkout, not through HOME (visit()'s `literal`), fails closed,
    once the rest has passed, where the working tree holds it differently or not at all (working_tree_differs()):
    git in the hook's checkout of the commit, another directory with HOME at its root, reads that path in the
    working tree, so the gate ran with the working tree's file and never read the commit's. The two are compared
    once, when this check runs, while the gate's git reads the working tree's file at its own times: a change to it
    while the gate runs is not seen, and a file that held the commit's bytes for this one read and good values for
    every other let a value git refuses at use through (break test of c89759a, H4). The rest is the machine's: the
    --user-checkout run's git reads it."""
    read: list[str] = []
    done: set[tuple[str, str | None, bool, int, bool, bool, bool]] = set()

    # git (2.36 and later), meeting a key under an includeIf hasconfig:remote.*.url: condition, reads the whole
    # configuration again for its remote URLs, every hasconfig condition taken as met and the others as they hold,
    # and dies on a remote.<name>.url in any file an includeIf includes there, directly or not (config.c
    # include_by_remote_url(), forbid_remote_url()): (where, judged) of each file with such a key, and (where, key,
    # judged) of each remote URL below an includeIf
    remote_ifs: list[tuple[str, bool]] = []
    urls_below_if: list[tuple[str, str, bool]] = []
    # (label, how) of each file the commit holds that git reads by a path into the checkout, not through HOME, where
    # the working tree holds it differently or not at all (working_tree_differs())
    unseen: list[tuple[str, str]] = []

    def visit(name: str, home: str | None, depth: int, via: str | None, eacces_ok: bool, unread_maybe: bool,
              below_if: bool = False, literal: bool = True) -> None:
        # the name as git reads it, the lookup's and the visit's identity: a trailing slash or a last `.` requires a
        # directory, where Path drops both (`plain.txt/` is not there where plain.txt is a file); `where` is shown.
        # `unread_maybe`: git may leave this file unread, an includeIf lying on the way to it, the file one this
        # check reads where its own git, which ran, does not (another of readings()), or a config.worktree git does
        # not read (worktree_config_read()), or a file such a file includes. `below_if`: an includeIf lies
        # on the way to it. `literal`: git reaches it by a path into the checkout, not through HOME (the hook's
        # checkout of the commit is HOME there, and holds the commit's file): the repository's config and what it
        # includes by a relative path, an absolute, ~user/ or %(prefix)/ include, a file a variable names
        raw = user_checkout.raw_path(name, checkout)
        where = Path(raw)
        if (raw, home, via is not None, depth, unread_maybe, below_if, literal) in done:
            return
        done.add((raw, home, via is not None, depth, unread_maybe, below_if, literal))
        loc = user_checkout.locate(raw, checkout, tree)
        judged = via is not None or user_checkout.changes(raw, loc, checkout)
        label = user_checkout.shown(where, checkout)
        if loc.holder == "commit":
            label += " in the commit"
        elif loc.state == "present" and loc.path != where:
            label += f" (read at {loc.path})"
        if via is not None:
            label += f", which {via} includes,"
        if loc.state in ("missing", "dangling"):
            return
        if loc.state == "error":
            if judged and not (eacces_ok and loc.error == os.strerror(errno.EACCES)):
                raise FailClosed(f"{label} cannot be read by git ({loc.error})")
            return
        if eacces_ok and access_refused(loc.path):
            if loc.holder == "commit":
                # git skips a global or XDG file this user may not read where it reads it, with the commit in the
                # checkout; the commit's tree is this check's own copy, whose refusal says nothing of that file, and
                # the commit's malformed .gitconfig so passed clean (GPT review of 7e8cebe, R32-F2)
                raise FailClosed(f"{label} cannot be read in the commit's tree at {loc.path} "
                                 f"({os.strerror(errno.EACCES)}): whether git could read it with the commit in the "
                                 "checkout cannot be told")
            return
        if depth > MAX_INCLUDE_DEPTH:
            if judged:
                raise FailClosed(f"{label} is included {depth} levels deep: git follows {MAX_INCLUDE_DEPTH} "
                                 "and then refuses to run")
            return
        if loc.kind != "file":
            if judged:
                raise FailClosed(f"{label} is {user_checkout.describe(loc)}: git cannot read it as config")
            return
        proc = config_list(loc.path, checkout)
        if proc.returncode != 0:
            if judged:
                raise FailClosed(f"{label} cannot be read as git config (exit {proc.returncode}): "
                                 f"{printed(decode(proc.stderr))[:200]}")
            return
        if judged:
            read.append(label.rstrip(","))
        if literal and loc.holder == "commit":
            # git in the hook's checkout of the commit, another directory, reads this path in the working tree: the
            # gate's checks ran with the working tree's file, and the commit's, which git there never read, passed
            # whatever its values (a core.abbrev git refuses at use), and broke git once checked out (break test of
            # 43b032e, the semantic values the reviewer named)
            how = working_tree_differs(loc.path, raw)
            if how is not None:
                unseen.append((label, how))
        for entry in proc.stdout.split(b"\0"):
            # On the bytes: an entry is any bytes git read, and a name is UTF-8 alone with Git for Windows
            # (git_path()), so a byte that is no UTF-8 anywhere in a file (a Latin-1 user.name) stopped the check
            # there with a traceback.
            key, newline, raw_value = entry.partition(b"\n")
            # this check read each file alone and passed a remote URL there clean (break test of 43b032e, H1)
            if key.startswith(b"includeif.hasconfig:remote.*.url:"):
                remote_ifs.append((label, judged))
            if below_if and key.startswith(b"remote.") and key.endswith(b".url") and len(key) > len(b"remote.url"):
                urls_below_if.append((label, decode(key), judged))
            if_key = key.startswith(b"includeif.") and key.endswith(b".path")
            if not (key == b"include.path" or if_key):
                continue
            if not newline:
                if judged:
                    raise FailClosed(f"{label} has {shown(decode(key))} with no value: git refuses it")
                continue
            try:
                value = git_path(raw_value)         # POSIX keeps every byte; Windows takes UTF-8 alone
            except UnicodeDecodeError:
                # Windows alone: Git for Windows takes such a byte for the character of that code point
                # (xutftowcsn()) and may open a file of the commit there, which this check cannot name, in a file the
                # commit changes or not: an unchanged file's include of the commit's malformed one so passed clean
                # (GPT review of 6654efa, R33-F1)
                raise FailClosed(f"{label} includes {decode(raw_value)!r}, a path that is no UTF-8, which this "
                                 "check does not model on Windows: whether it names a file of the commit cannot "
                                 "be told") from None
            # ~ and ~/ are HOME's; ~user/, %(prefix)/ and an absolute or rooted path are no HOME's; a relative path is
            # the including file's, as git takes it from that file's directory
            if names_a_user(value) or value.startswith("%(prefix)/"):
                by_path = True
            elif value.startswith("~"):
                by_path = False
            elif os.path.isabs(value) or value[:1] in (os.sep, os.altsep or os.sep):
                by_path = True
            else:
                by_path = literal
            refused: list[str] = []
            target = include_target(value, name, home, refused)
            if target is None:
                if value.startswith("%(prefix)/"):
                    # git expands it, where this check could not ask git how (git_expanded()): whether it names a
                    # file of the commit cannot be told, in a file the commit changes or not, and an unchanged
                    # file's include of the commit's own malformed one passed clean (GPT review of 7e8cebe, R32-F1)
                    raise FailClosed(f"{label} includes {value!r}, which git expands from the directory it is "
                                     "installed in, and how could not be asked of git: whether it names a file "
                                     "of the commit cannot be told")
                if names_a_user(value) and refused and not judged and (unread_maybe or if_key):
                    # git said it would not expand it (any other failure leaves `refused` empty, R39-F1), in a file
                    # the commit does not change that git may leave unread (an includeIf, this entry's or one on the
                    # way, or a file this check's own git does not read): git leaves the include unread where that
                    # condition does not hold, and where it reads it git cannot run at all, this check's own git in
                    # the checkout included. Refused, an include under a condition that does not hold failed every
                    # commit closed, though git reads the file (break test of a03f4bb, H4's fix). Where git reads
                    # the include wherever it reads the file, and this check's own git, which ran, reads that file,
                    # that git did expand it: git's words then tell of a lookup that failed (getpwnam() finds no
                    # entry, also where the name service errs), not of no such user, and it fails closed below
                    # (break test of 43b032e, H3)
                    continue
                if names_a_user(value):
                    # the same for that user's home: git did not name it here (no such user to git, in a file the
                    # commit changes, or git could not be asked), and git, which then refuses the file, may run
                    # where it can (break test of a03f4bb, H4)
                    raise FailClosed(f"{label} includes {value!r}, which git expands from that user's home, and "
                                     "git did not expand it here: whether it names a file of the commit cannot be "
                                     "told")
                if judged:
                    raise FailClosed(f"{label} includes {value!r}, which git cannot expand")
                continue
            visit(target, home, depth + 1, label.rstrip(",") if judged else None, False, unread_maybe or if_key,
                  below_if or if_key, by_path)

    repository = repository_config_files(checkout, git_env())
    # git reads <git dir>/config.worktree only where the common config sets extensions.worktreeConfig: otherwise
    # it is read here as a file git leaves unread, as an include under a condition that does not hold is. Taken
    # for one git always reads, a ~user/ include git will not expand there refused the commit where git, leaving
    # the file unread, runs (GPT review of 14aef33, R41-F1)
    unread_worktree = {name for name in repository[1:] if not worktree_config_read(repository[0], checkout)}
    # the files this check's own git, which has just run in the checkout, reads (git_env(), as the first of
    # readings()); one that only another reading names may be left unread by git
    own = git_env()
    own_builtin = builtin_system_config(own)
    own_files = {*git_config_files(own), *(set(repository) - unread_worktree),
                 *([own_builtin] if own_builtin is not None else [])}
    for env in user_checkout.readings(RELATIVE_FROM_CHECKOUT):
        genv = git_env(env)
        home = genv.get("HOME")
        # in git's order, the system file first: git reads it (GIT_CONFIG_SYSTEM's or the one git is built with)
        # with no EACCES allowance, so an EACCES there stops every git command, and the global and XDG files with
        # ACCESS_EACCES_OK (config.c do_git_config_sequence(); system_gently is set only for the early and
        # protected reads). A name is visited once (visit()), so where the system file is also named as a global
        # one, the system file's visit is the one kept, as git dies there first.
        builtin = builtin_system_config(genv)
        if builtin is not None:
            visit(builtin, home, 0, None, False, builtin not in own_files)
        system = git_system_file(genv)
        # the global and XDG files at their default places in HOME, which the hook's checkout of the commit is;
        # a file a variable names (GIT_CONFIG_GLOBAL, XDG_CONFIG_HOME, GIT_CONFIG_SYSTEM) is read by its path
        in_home = set()
        if "GIT_CONFIG_GLOBAL" not in genv and home is not None:
            in_home.add(home + "/.gitconfig")
            if not genv.get("XDG_CONFIG_HOME"):
                in_home.add(home + "/.config/git/config")
        for name in git_config_files(genv):
            visit(name, home, 0, None, name != system, name not in own_files, False,
                  name == system or name not in in_home)
        for name in repository:
            visit(name, home, 0, None, False, name in unread_worktree)
    judged_ifs = [where for where, judged in remote_ifs if judged]
    judged_urls = [(where, key) for where, key, judged in urls_below_if if judged]
    if remote_ifs and urls_below_if and (judged_ifs or judged_urls):
        where, key = judged_urls[0] if judged_urls else urls_below_if[0][:2]
        raise FailClosed(f"{where} sets {shown(key)}, where an includeIf includes it, and "
                         f"{judged_ifs[0] if judged_ifs else remote_ifs[0][0]} has an includeIf "
                         "hasconfig:remote.*.url: key: git then refuses a remote URL there and does not run")
    if unseen:
        where, how = unseen[0]
        raise FailClosed(f"{where} is read by git by its path in the checkout, not through HOME, and the working "
                         f"tree {how}: git in the hook's checkout of the commit, another directory, reads the "
                         "working tree's file there, so the checks did not run on the commit's; stage it as the "
                         "working tree has it, or make the working tree hold what the commit does")
    return read


def working_tree_differs(committed: Path, raw: str) -> str | None:
    """How the working tree's file at `raw`, the one git reads by that path, differs from the commit's at
    `committed`: None where both are regular files of the same bytes, each CRLF taken for LF. A lookup that fails,
    or ends at anything but a regular file (opened without blocking, so a FIFO there stops nothing), holds no file
    there for git to read as the commit's; a read that fails cannot tell, and is taken as a difference.

    git's config reader reads CRLF as LF before anything else (config.c get_next_char(); the same `git config
    --list` of either, shown with git 2.43), so the same bytes but for that are the same file to git. Under
    core.autocrlf=true (Git for Windows' default) a working tree holds a text file's lines ending in CRLF where the
    hook, which checks the commit out with core.autocrlf=false and core.eol=lf, holds LF: compared byte for byte,
    every commit of such a checkout whose .git/config includes a tracked config file was refused, and neither
    staging the file (which takes the CRLF off again) nor checking it out (which puts it back) could meet the
    refusal (break test of 4ef0c36, H1). An eol=crlf attribute can end the two copies' lines differently too,
    whichever attributes the two checkouts read: the hook writes its copy under the commit's .gitattributes and
    those both read (.git/info/attributes, core.attributesFile), so a commit that adds one ends the hook's copy in
    CRLF (break test of c89759a, H2); but the working tree's copy holds what last wrote it, which neither `git add`
    nor a change to the attributes rewrites, so an editor that wrote LF, or a checkout made before the attribute,
    leaves LF there under one both read too (break test of 46390f2, H3). Any other difference still fails closed,
    the stricter, even where git reads the same."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(raw, flags)
    except OSError:
        return "holds no file there"
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "holds no file there"
        with os.fdopen(fd, "rb") as f:
            fd = -1
            here = f.read()
        there = committed.read_bytes()
    except OSError as e:
        return f"could not be compared with the commit ({e.strerror or e})"
    finally:
        if fd >= 0:
            os.close(fd)
    return None if here.replace(b"\r\n", b"\n") == there.replace(b"\r\n", b"\n") \
        else "holds it differently from the commit"


def committed_findings(tree: Path, checkout: Path) -> tuple[list[Finding], list[str]]:
    """(findings, what was read) for the commit checked out in `tree`, at committed_locations() and
    committed_git_config(). Fail-closed on the legacy custody folder, on a file this check or git cannot read,
    and where the commit leads a location to a place outside it that the working tree does not lead to
    (user_checkout.elsewhere()). Every credential the commit holds is a committed-credential finding: a
    credential in the repository, whatever helper is configured."""
    places = committed_locations(tree, checkout)
    findings: list[Finding] = []
    read: list[str] = []

    def held(loc) -> str:
        return loc.path.relative_to(tree).as_posix()

    def named(where: Path, loc) -> str:
        name = user_checkout.shown(where, checkout)
        return name if loc.holder != "commit" or held(loc) == name else f"{name} (the commit's {held(loc)})"

    def the_file(where: Path, loc, what: str) -> bool:
        """True when the commit holds a file to read at `where`; False when there is none there."""
        if loc.state in ("missing", "dangling"):
            return False
        if loc.state == "error":
            raise FailClosed(f"{named(where, loc)} in the commit cannot be looked up ({loc.error})")
        if loc.holder != "commit":
            raise FailClosed(user_checkout.elsewhere(where, loc, checkout))
        if loc.kind != "file":
            raise FailClosed(f"{named(where, loc)} in the commit is {user_checkout.describe(loc)}, not a file "
                             f"{what} can read")
        return True

    for where, loc in places.get("legacy custody folder", []):
        if loc.state == "error":
            raise FailClosed(f"{named(where, loc)} in the commit cannot be looked up ({loc.error})")
        if loc.state in ("present", "dangling"):
            if loc.holder != "commit":
                raise FailClosed(user_checkout.elsewhere(where, loc, checkout))
            raise FailClosed(f"legacy custody folder {named(where, loc)} is in the commit (ADR-0003); take "
                             f"it out of the commit (`git rm -r --cached {held(loc)}`)")
    for where, loc in places.get("credentials file", []):
        if not the_file(where, loc, "git's credential store"):
            continue
        try:
            creds, malformed = parse_credentials_file(decode(loc.path.read_bytes()))
        except OSError as e:
            raise FailClosed(f"{named(where, loc)} in the commit is unreadable ({e})") from e
        read.append(named(where, loc))
        for entry in creds:
            findings.append(Finding(
                "committed-credential", f"commit:store-file:{entry.written if entry.named else f'line-{entry.line}'}",
                f"{named(where, loc)} line {entry.line} in the commit holds a credential for "
                f"{entry.shown_host}: a plaintext credential in the repository",
                f"take {held(loc)} out of the commit (`git rm --cached {held(loc)}`)"))
        for bad in malformed:
            findings.append(Finding(
                "committed-credential", f"commit:store-file:line-{bad.line}",
                f"{named(where, loc)} line {bad.line} in the commit is not a usable entry ({bad.reason})",
                f"take {held(loc)} out of the commit"))
    for where, loc in places.get("secrets dir", []):
        if loc.state in ("missing", "dangling"):
            continue
        if loc.state == "error":
            raise FailClosed(f"{named(where, loc)} in the commit cannot be looked up ({loc.error})")
        if loc.holder != "commit" and loc.kind == "dir":
            raise FailClosed(user_checkout.elsewhere(where, loc, checkout))
        if loc.kind != "dir":
            raise FailClosed(f"{named(where, loc)} in the commit exists but is not a directory")
        try:
            names = user_checkout.listing(where, checkout, tree)
        except OSError as e:
            raise FailClosed(f"{named(where, loc)} in the commit cannot be listed ({e})") from e
        # whose each entry is (the commit's, or the working tree's own) is asked only of a lookup that succeeded: a
        # failed one names a holder too (a short 8.3 name is refused as the checkout's, whoever holds
        # it), and an entry left out of the commit's was taken for the working tree's (GPT review of ec2a8f0, R22-F1)
        mine = []
        for name in names:
            entry = user_checkout.locate(where / name, checkout, tree, follow=False)
            if entry.state != "present":
                raise FailClosed(f"{user_checkout.shown(where / name, checkout)} in the commit is "
                                 f"{user_checkout.describe(entry)}: whose entry it is cannot be told")
            if entry.holder == "commit":
                mine.append(name)
        if len(mine) < len(names) and not user_checkout.same_place(where, loc, checkout, tree):
            raise FailClosed(user_checkout.elsewhere(where, loc, checkout))
        read.append(f"{named(where, loc)} ({len(mine)} entr(ies), names only)")
        for name in mine:
            findings.append(Finding(
                "committed-credential", f"commit:plaintext-file:{name}",
                f"{held(loc)}/{name} is in the commit: key material in the repository "
                "(flagged by name only — contents were never read)",
                f"take {held(loc)}/{name} out of the commit"))
    for where, loc in places.get("gh hosts file", []):
        if not the_file(where, loc, "gh"):
            continue
        try:
            hosts = parse_hosts(decode(loc.path.read_bytes()))
        except OSError as e:
            raise FailClosed(f"{named(where, loc)} in the commit is unreadable ({e})") from e
        read.append(f"{named(where, loc)} ({len(hosts)} host(s))")
        for host, info in sorted(hosts.items()):
            if info.inline_token:
                findings.append(Finding(
                    "committed-credential", f"commit:hosts-token:{host}",
                    f"{named(where, loc)} in the commit holds an inline oauth_token for "
                    f"{shown_host(host)}: a plaintext credential in the repository",
                    f"take {held(loc)} out of the commit"))
    read += committed_git_config(tree, checkout)
    return marked(findings), read


# ---------------------------------------------------------------- baseline

def load_baseline(path: Path) -> dict[str, str]:
    try:
        text = cads._while_shared(lambda: cads._read_baseline(path), cads.READ_WAIT_S)
        if text is None:
            return {}
        entries = json.loads(text).get("entries", {})
        if not isinstance(entries, dict):
            raise ValueError("'entries' must be an object")
        return {str(k): str(v) for k, v in entries.items()}
    except Exception as e:
        raise FailClosed(f"baseline {path} is unreadable/malformed: {e}") from e


def drop_secret_keys(baseline: dict[str, str], findings: list[Finding]) -> int:
    """Take out of `baseline` each key that may hold a password or a token, or is that of a finding which may and of no
    other: it covers nothing (Finding.hidden_as). Their number is returned."""
    secret = {f.subject for f in findings if f.hidden_as} - {f.subject for f in findings if not f.hidden_as}
    gone = [k for k in baseline if k in secret or shown_key(k) != k]
    for key in gone:
        del baseline[key]
    return len(gone)


def save_baseline(path: Path, entries: dict[str, str], note: str) -> None:
    doc = {
        "note": ("Known, triaged credential-store entries (orphaned gh keyring tokens, stale "
                 "git credentials). Keyed by store target / finding subject — never a secret "
                 "value. Remove an entry once the store entry is deleted (or adopted); add "
                 "new ones only after triage: --update-baseline --note \"...\""),
        "entries": {k: noted(entries[k]) for k in sorted(entries)},
    }
    if note:
        doc["last_update_note"] = noted(note)
    # written beside the baseline and moved over it once complete: a failed write leaves the triage record as it was
    text = json.dumps(doc, indent=2) + "\n"
    cads._replace_shared(path, lambda: _replace_atomically(path, lambda fh: fh.write(text)))


def _replace_atomically(path: Path, write, *, newline: str | None = None) -> None:
    """Replace path whole or not at all. Through a symlink: the file replaced is the one path resolves to, the file
    every reader of path sees (an in-place write followed the link too), and the link is left as it was. write(fh)
    fills a temporary file in that file's directory (so os.replace is one rename on one filesystem); it is flushed and
    fsynced, given the file's permission bits (a new file gets the umask's default, as open() would give it), and
    only then moved over the file. On any failure the temporary file is removed and the file is left byte for byte as
    it was, where writing in place had already truncated it. A file with more than one hard link is refused before
    anything is written: replacing it would leave its other names with the old content. Text is UTF-8, and a lone
    surrogate is written as its \\udcXX escape (backslashreplace). On Windows os.replace fails while another process
    holds the file open without delete sharing; it is then left as it was and the error raised."""
    target = Path(os.path.realpath(path))
    try:
        st = os.stat(target)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    else:
        if st.st_nlink > 1:
            raise OSError(f"{target} has {st.st_nlink} hard links: replacing it would leave the other names with the "
                          "old content, so it is not written")
        mode = stat.S_IMODE(st.st_mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with open(fd, "w", encoding="utf-8", errors="backslashreplace", newline=newline) as fh:
            write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


# ---------------------------------------------------------------- run

def parse_args(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(
        description="Credential-store hygiene: orphaned gh keyring tokens, stale stored "
                    "credentials. Read-only; no helper is ever executed and no secret is "
                    "ever printed.")
    ap.add_argument("--store-listing", type=Path, default=None,
                    help="file holding `cmdkey /list` output (tests/other machines); "
                         "default: run cmdkey on Windows, N/A elsewhere")
    ap.add_argument("--gh-config-dir", type=Path, default=None,
                    help=f"gh config dir (overrides {GH_CONFIG_ENV} and the default order)")
    ap.add_argument("--credentials-file", type=Path, default=None,
                    help=f"git store file to inspect (default: <home>/{CREDENTIALS_FILE_NAME})")
    ap.add_argument("--secrets-dir", type=Path, default=None,
                    help=f"loose-secrets dir to inspect (default: <home>/{SECRETS_DIR_NAME}; "
                         "entry names only, contents never read)")
    ap.add_argument("--baseline", type=Path, default=BASELINE_DEFAULT,
                    help=f"baseline allowlist (default: {BASELINE_DEFAULT.name})")
    ap.add_argument("--update-baseline", action="store_true",
                    help="record the subjects of all current findings, then exit 0 (use after triage); "
                         "exit 1 where one may hold a password or a token, which is never recorded")
    ap.add_argument("--note", default="", help="note to store alongside an --update-baseline run")
    ap.add_argument("--user-checkout", type=Path, default=None,
                    help="audit this checkout of the user's as the stash-based pre-commit hook "
                         "ran this check there: it is the home (USERPROFILE still wins), relative "
                         "paths in the environment are taken from it, git config is read there; "
                         "the check itself runs where it was started")
    ap.add_argument("--committed-tree", type=Path, default=None,
                    help="audit the commit checked out in this directory: every location the "
                         "--user-checkout run reads, looked up as that checkout (default: this "
                         "directory) held it with this commit in it (a link the commit holds, at a "
                         "location or on the way to one, fails closed, its target unread; other "
                         "links followed); a location the commit does not change is left to that "
                         "run. No baseline entry covers a credential the commit holds")
    args = ap.parse_args(argv)
    if args.committed_tree is not None and any(
            v is not None for v in (args.store_listing, args.gh_config_dir, args.credentials_file,
                                    args.secrets_dir)):
        ap.error("--committed-tree reads the locations a --user-checkout run reads; it takes no "
                 "other surface")
    return args


def inspect(store_path: Path | None = None, gh_config_override: Path | None = None,
            credentials_file: Path | None = None, platform: str | None = None,
            config: list[ConfigEntry] | None = None,
            secrets_dir: Path | None = None, config_checkout: Path | None = None):
    """Gather every surface once, for the CLI and for tests.
    Returns (entries, store_desc, store_available, hosts, hosts_desc, creds, malformed,
    config, secret_names, secrets_desc). Pass secrets_dir=None to use <home>/.secrets/holdshort;
    tests may pass an explicit dir. Git config is read in config_checkout, if given."""
    entries, store_desc = store_listing(store_path, platform)
    store_available = (store_path is not None) or (platform or os.name) == "nt"
    places = surface_locations()
    config_dir = gh_config_override if gh_config_override is not None else places["gh config dir"]
    hosts, hosts_desc = read_hosts(config_dir)
    home = user_home()
    creds_path = credentials_file if credentials_file is not None else places["credentials file"]
    creds: list[CredentialFileEntry] = []
    malformed: list[MalformedCredentialLine] = []
    if creds_path is not None and readable_file(creds_path, "git's credential store"):
        try:
            creds, malformed = parse_credentials_file(decode(creds_path.read_bytes()))
        except OSError as e:
            raise FailClosed(f"{creds_path} is unreadable ({e})") from e
    if config is None:
        config = config_entries(git_env(), config_checkout)
    secrets_path = secrets_dir if secrets_dir is not None else places["secrets dir"]
    # with an explicit --secrets-dir too: the old folder's keys sit outside the check either way
    refuse_legacy_secrets_dir(home)
    secret_names, secrets_desc = plaintext_names(secrets_path)
    return (entries, store_desc, store_available, hosts, hosts_desc, creds, malformed,
            config, secret_names, secrets_desc)


def run_committed(args) -> int:
    """--committed-tree: the findings of committed_findings(), each one new whatever the baseline holds. Every one is
    the commit's (a `commit:` subject): a baseline entry triages the machine's own copy of a credential, never one the
    commit would put in the repository, so none silences one and --update-baseline records none, as
    check_app_db_secrets.py does for a store the commit holds. Under the hook the baseline read here is the commit's
    own, and an entry it added beside the credential passed it."""
    tree = args.committed_tree
    checkout = args.user_checkout if args.user_checkout is not None else tree
    if not tree.is_absolute() or not tree.is_dir():
        raise FailClosed(f"--committed-tree {str(tree)!r} is not an absolute path to a directory")
    try:
        user_checkout.adopt(checkout, ADOPTED_FROM_CHECKOUT)
    except ValueError as e:
        raise FailClosed(str(e)) from e
    findings, read = committed_findings(tree, checkout)
    baseline = load_baseline(args.baseline)
    if findings:
        _say(f"credential_hygiene: {len(findings)} NEW finding(s) in the committed tree {tree} — "
              "DO NOT COMMIT until triaged:")
        for f in findings:
            for line in f.render():
                _say(line)
        _say("  take each out of the commit (a baseline entry does not cover a credential the commit holds)")
        return 1
    if args.update_baseline:
        with cads._baseline_lock(args.baseline):
            baseline = load_baseline(args.baseline)     # another run may have written it since
            drop_secret_keys(baseline, [])
            save_baseline(args.baseline, baseline, args.note)
        _say(f"credential_hygiene: baseline updated — 0 entry(ies) recorded in {args.baseline}")
        return 0
    # a file name the commit chose (one its .gitconfig includes) may hold a line end, which put a line of its own in
    # this report: control characters are shown escaped
    names = re.sub("[\x00-\x1f\x7f-\x9f\u2028\u2029]", lambda c: ascii(c[0])[1:-1], ", ".join(read))
    _say(f"credential_hygiene: committed tree {tree} clean (0 findings; "
          f"read: {names or 'nothing the commit holds where this check reads'})")
    return 0


def _say(text: str = "", **kw) -> None:
    """print() that cannot crash on the console's encoding. Under an ASCII locale with Python's UTF-8 mode off
    (LC_ALL=C, PYTHONUTF8=0) stdout is ASCII, and a non-ASCII character raised UnicodeEncodeError out of print(),
    so the tool died with a traceback instead of returning its exit code. A line the stream can hold prints
    unchanged; one it cannot is written with backslash escapes for what it cannot hold. Every line this check prints
    goes through here, and through printed()."""
    text = printed(text)
    stream = kw.get("file") or sys.stdout
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding, getattr(stream, "errors", None) or "strict")
        except UnicodeEncodeError:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text, **kw)


def run(args) -> int:
    try:
        if args.committed_tree is not None:
            return run_committed(args)
        if args.user_checkout is not None:
            try:
                user_checkout.adopt(args.user_checkout, ADOPTED_FROM_CHECKOUT)
            except ValueError as e:
                raise FailClosed(str(e)) from e
        (entries, store_desc, store_available, hosts, hosts_desc,
         creds, malformed, config, secret_names, secrets_desc) = inspect(
            store_path=args.store_listing, gh_config_override=args.gh_config_dir,
            credentials_file=args.credentials_file, secrets_dir=args.secrets_dir,
            config_checkout=args.user_checkout)
        baseline = load_baseline(args.baseline)
        findings, info, other = hygiene_findings(
            entries, store_available, hosts, creds, malformed, config, secret_names)
        new = [f for f in findings if f.subject not in baseline or f.hidden_as]
        if args.update_baseline:
            added, note = 0, args.note
            for target in sorted((e.target for e in entries), key=len, reverse=True):
                note = note.replace(target, shown(target))      # one pasted whole: its password may hold a space
            with cads._baseline_lock(args.baseline):
                baseline = load_baseline(args.baseline)     # another run may have written it since
                for f in findings:
                    if f.subject not in baseline and not f.hidden_as:
                        baseline[f.subject] = (f"class={f.cls}; {note}" if note
                                               else f"class={f.cls}")
                        added += 1
                dropped = drop_secret_keys(baseline, findings)
                save_baseline(args.baseline, baseline, note)
            _say(f"credential_hygiene: baseline updated — {added} entry(ies) recorded in "
                 f"{args.baseline}")
            if dropped:
                _say(f"  {dropped} older entr(ies) dropped: each key may hold a password or a token, or a part of one")
            new = [f for f in new if f.hidden_as]
            if not new:
                return 0
        if new:
            _say(f"credential_hygiene: {len(new)} NEW finding(s) — DO NOT COMMIT until "
                 f"triaged (store: {store_desc}; gh config: {hosts_desc}):")
            for f in new:
                for line in f.render():
                    _say(line)
            if not all(f.hidden_as for f in new):
                _say("  triage: delete/adopt the entry; if it is known and acceptable, run")
                _say("          python tools/check_credential_hygiene.py --update-baseline "
                     "--note \"...\"")
            return 1
        summary = (f"credential_hygiene: clean (0 new findings; {len(findings) - len(new)} baselined; "
                   f"store: {store_desc}; gh config: {hosts_desc}; secrets: {secrets_desc})")
        _say(summary)
        for line in info:
            _say(f"  info: {line}")
        if other:
            first = ", ".join(other[:3]) + (" ..." if len(other) > 3 else "")
            _say(f"  info: {len(other)} other store entr(ies) not judged (not git:/gh: "
                 f"targets): {first}")
        return 0
    except (FailClosed, cads.FailClosed) as e:
        _say(f"credential_hygiene: FAIL-CLOSED — {e}", file=sys.stderr)
        return 2


def main() -> int:
    # A name from the filesystem or the environment can hold a byte that is no character (os.fsdecode()'s
    # surrogates); it is shown escaped (`\udcff`), where a strict UTF-8 output would stop the check.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    return run(parse_args())


if __name__ == "__main__":
    sys.exit(main())
