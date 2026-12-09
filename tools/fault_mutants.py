#!/usr/bin/env python3
"""Fault-injection inventory and its mechanical mutants (GPT on 680fb49: close the class structurally).

Every fault a test injects while the code under test runs (an exception raised, a process killed, a file written,
copied, renamed, replaced or deleted, a pause) is marked on the line that acts:

    raise OSError(5, "Input/output error")  # act q44/flush-raise raise
    os.write(fd, data)  # act q44/flush-write write -> pass

and a block of lines that acts together is marked on its first and last line (# act-block <id> <kind> ... # act-end).
The text after "->" is what the act becomes in its mutant ("pass" when none is given): the same code with the act
removed and everything else, the marker the fault logs included, kept. The id's first part names the tests that
inject it: a test-name prefix (q44 is test_q44_*), a scripted mode or a helper, matched in the tests' source.

    python3 tools/fault_mutants.py --inventory    the inventory, and every unmarked candidate line (none expected)
    python3 tools/fault_mutants.py [--jobs N] [ids...]
                                                  each act's tests unmutated (green) and with the act removed (red)

Each mutant runs in a copy of the working tree (outside it), never in the checkout itself. Exit 0 only when the
inventory has no unmarked candidate, every unmutated run passes and every mutant fails.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ("tools/test_grok_host.py", "tools/test_host_watchdog.py")
KINDS = ("raise", "kill", "write", "copy", "replace", "delete", "rename", "pause", "interleave")
ACT = re.compile(r"#\s*act (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
BLOCK = re.compile(r"#\s*act-block (\S+) (" + "|".join(KINDS) + r")(?:\s*->\s*(.*?))?\s*$")
END = re.compile(r"#\s*act-end (\S+)\s*$")
EXEMPT = re.compile(r"#\s*(?:act(?:-block|-end)? |no-act: \S)")
# a candidate: a line that can act on the code under test, inside a stub (a function nested in another) or a script
CANDIDATE = re.compile(r"\braise\b|\.kill\(|os\.kill\(|copy2?\(|os\.write\(|os\.replace\(|\.rename\(|os\.rename\("
                       r"|\.unlink\(|\.touch\(|write_text\(|write_bytes\(|\bsleep\(|exists\(release\)")


class Act:
    def __init__(self, file, first, last, ident, kind, noop):
        self.file, self.first, self.last, self.id, self.kind, self.noop = file, first, last, ident, kind, noop
        self.tests: list[str] = []


def _code(line: str) -> str:
    """The line without its trailing marker comment."""
    return line[:line.index("# act")].rstrip() if "# act" in line else line.rstrip()


def acts(text: str, file: str) -> list[Act]:
    out, lines, open_block = [], text.split("\n"), None
    for n, line in enumerate(lines, 1):
        b = BLOCK.search(line)
        if b:
            if open_block:
                raise SystemExit(f"{file}:{n}: act-block {b.group(1)} inside {open_block[1]}")
            open_block = (n, b.group(1), b.group(2), b.group(3))
            continue
        e = END.search(line)
        if e:
            if not open_block or open_block[1] != e.group(1):
                raise SystemExit(f"{file}:{n}: act-end {e.group(1)} without its act-block")
            out.append(Act(file, open_block[0], n, open_block[1], open_block[2], open_block[3]))
            open_block = None
            continue
        a = ACT.search(line)
        if a:
            out.append(Act(file, n, n, a.group(1), a.group(2), a.group(3)))
    if open_block:
        raise SystemExit(f"{file}: act-block {open_block[1]} never ends")
    return out


def tests_of(tree: ast.AST) -> dict[str, tuple[int, int]]:
    return {node.name: (node.lineno, node.end_lineno) for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")}


def candidates(text: str, tree: ast.AST) -> set[int]:
    """Lines that can act while the code under test runs: inside a function nested in another (a stub), or inside a
    string that holds code (a scripted child or parent: multi-line, or a line of one)."""
    lines, spans = text.split("\n"), []
    for outer in ast.walk(tree):
        if isinstance(outer, ast.FunctionDef):
            spans += [(inner.lineno, inner.end_lineno) for inner in ast.walk(outer)
                      if inner is not outer and isinstance(inner, (ast.FunctionDef, ast.Lambda))]
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) or isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.end_lineno > node.lineno or re.search(r"os\.kill\(|\braise\b|os\.write\(", str(node.value)
                                                          if isinstance(node, ast.Constant) else ""):
                spans.append((node.lineno, node.end_lineno))
    return {n for lo, hi in spans for n in range(lo, hi + 1) if CANDIDATE.search(lines[n - 1])}


def inventory():
    all_acts, unmarked = [], []
    for rel in FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(text)
        found = acts(text, rel)
        ids = [a.id for a in found]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise SystemExit(f"{rel}: duplicate act ids {sorted(dup)}")
        marked = {n for a in found for n in range(a.first, a.last + 1)}
        lines = text.split("\n")
        for n in sorted(candidates(text, tree)):
            if n not in marked and not EXEMPT.search(lines[n - 1]):
                unmarked.append(f"{rel}:{n}: {lines[n - 1].strip()}")
        tests = tests_of(tree)
        for a in found:
            inside = [t for t, (lo, hi) in tests.items() if lo <= a.first <= hi]
            if inside:
                a.tests = inside
                continue
            scope = a.id.split("/")[0]
            pat = re.compile(r"""["']""" + re.escape(scope) + r"""["':]|\.""" + re.escape(scope) + r"\(")
            a.tests = sorted(t for t, (lo, hi) in tests.items() if pat.search("\n".join(lines[lo - 1:hi])))
            if not a.tests:
                raise SystemExit(f"{rel}:{a.first}: act {a.id}: no test injects it")
        all_acts += found
    return all_acts, unmarked


def mutate(text: str, act: Act) -> str:
    lines = text.split("\n")
    first = lines[act.first - 1]
    indent = first[:len(first) - len(first.lstrip())]
    lines[act.first - 1:act.last] = [indent + (act.noop or "pass")]
    return "\n".join(lines)


def run(tree: Path, act: Act, timeout: int) -> tuple[bool, str]:
    module = act.file[:-3].replace("/", ".")
    cmd = [sys.executable, "-m", "unittest", module]
    for t in act.tests:
        cmd += ["-k", t]
    env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
    try:
        p = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "timeout"
    if p.returncode == 0 and not re.search(r"^Ran [1-9]", p.stderr, re.M):
        return False, "no test ran"
    if p.returncode == 0:
        return True, "OK"
    # the first failure's own line: what told the mutant apart
    why = next((line.strip() for line in p.stderr.splitlines()
                if re.match(r"\s*\w+(\.\w+)*(Error|Exception|Interrupt|Exit)\b", line)), "failed")
    return False, why[:160]


def copy_tree(src: Path, dst: Path):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"), symlinks=True)


def one(act: Act, base: Path, timeout: int):
    with tempfile.TemporaryDirectory(dir=base) as td:
        tree = Path(td) / "tree"
        copy_tree(base / "snapshot", tree)  # the tree as it was when the run started, whatever changes meanwhile
        src = tree / act.file
        real_ok, real_tail = run(tree, act, timeout)
        src.write_text(mutate(src.read_text(encoding="utf-8"), act), encoding="utf-8")
        mut_ok, mut_tail = run(tree, act, timeout)
    return act, real_ok, real_tail, mut_ok, mut_tail


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--inventory", action="store_true")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("ids", nargs="*")
    args = ap.parse_args(argv)
    found, unmarked = inventory()
    if args.inventory:
        for a in found:
            print(f"{a.id}\t{a.kind}\t{a.file}:{a.first}\t{','.join(a.tests)}\t-> {a.noop or 'pass'}")
        print(f"{len(found)} acts; {len(unmarked)} unmarked candidate lines")
        for u in unmarked:
            print("UNMARKED", u)
        return 1 if unmarked else 0
    if args.ids:
        found = [a for a in found if a.id in args.ids or a.id.split("/")[0] in args.ids]
    base = Path(tempfile.mkdtemp(prefix="fault-mutants-"))
    bad = len(unmarked)
    try:
        copy_tree(ROOT, base / "snapshot")
        with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
            for act, real_ok, real_tail, mut_ok, mut_tail in pool.map(lambda a: one(a, base, args.timeout), found):
                verdict = ("RED" if not mut_ok else "GREEN") if real_ok else "REAL-FAILS"
                bad += verdict != "RED"
                print(f"{verdict}\t{act.id}\t{act.kind}\t{act.file}:{act.first}\t{','.join(act.tests)}\t"
                      f"{mut_tail if real_ok else real_tail}", flush=True)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"{len(found)} mutants; {bad} not red (or unmarked)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
