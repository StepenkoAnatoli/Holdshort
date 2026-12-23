#!/usr/bin/env python3
# Lineage: new with calibration-9 and -10 (the Fable re-calibration, results PR #156): the GPT review of that PR found
# that observations.py keeps the resolved model of the candidates and graders only, and grade.sh's linksIntact not at all.
"""Record a calibration run's provenance: every agent's resolved model, and each mechanical grade's link check.

usage: provenance.py RUN_OUTPUT JOURNAL GRADES_DIR OUT_DIR [--run-id ID] [--seal SEAL]

Writes OUT_DIR/provenance.json. Exit 0 when written, 2 when an input is missing, unparseable or inconsistent (the reason
is on stderr). It reads only the harness's two files, grade.sh's outputs and the seal; it never calls a provider.

  RUN_OUTPUT  the harness's run file as it wrote it (observations.py's RUN_FILE format). When it carries no "runId", give
              the run id the harness reported at the launch with --run-id; when it carries one, --run-id must equal it.
  JOURNAL     the harness journal (JSON lines). Its "started" labels must be the run file's agent labels, one for one.
  GRADES_DIR  grade.sh's outputs, <case>-<profile>.json.
  --seal      the seal grade.sh --seal made, for a pack whose checkouts link installed directories.

provenance.json, one object:
  "schema_version": 1, "run_id", "run_id_source" ("run file" | "launch record"),
  "run_output_sha256", "journal_sha256" (SHA-256 of the files' bytes; the files stay outside the evidence folder, which
      holds no journal, as the protocol records run.js by hash),
  "agents": every agent of the run file, sorted by label: {"label", "model" (the resolved model id), "state", "tokens",
      "durationMs", "attempt"},
  "grades": {"<case>-<profile>": {"sha256" (of the grade file), "PASS", "linksIntact" (grade.sh's map, or null)}},
  "seal": {"sha256", "links"} or null.

tools/check_calibration_evidence.py (rule provenance-recorded) reads it against observations.json, adjudication.json and
the protocol.
"""
from __future__ import annotations

import ast
import collections
import hashlib
import json
import sys
from pathlib import Path


def _doc() -> str:
    """This module's docstring, also when python -OO has stripped it. Never raises.

    globals().get, not __doc__: cProfile and trace run this file without that global, and
    the bare name then finds the builtins' own docstring. compile(optimize=0), not
    ast.parse: from Python 3.14 ast.parse follows -OO and drops the docstring as well."""
    doc = globals().get("__doc__")
    if doc is None:
        try:
            doc = ast.get_docstring(compile(
                Path(__file__).read_text(encoding="utf-8"), __file__, "exec",
                ast.PyCF_ONLY_AST, dont_inherit=True, optimize=0), clean=False)
        except Exception:  # whatever is wrong with __file__, a help text must never stop a tool
            pass
    return doc or "No help text.\n\nPython -OO stripped it, and the source could not be read."


class Refuse(Exception):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_json(path: Path, what: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refuse(f"{what} {path} cannot be read: {e}")


def build(run_output: Path, journal: Path, grades_dir: Path, run_id: str | None, seal: Path | None) -> dict:
    run = load_json(run_output, "the run file")
    if not isinstance(run, dict):
        raise Refuse("the run file is not a JSON object")
    own = run.get("runId")
    if own is not None and run_id is not None and own != run_id:
        raise Refuse(f"--run-id {run_id!r} is not the run file's runId {own!r}")
    if own is None and run_id is None:
        raise Refuse("the run file carries no runId: give the run id the harness reported at the launch with --run-id")
    agents = []
    for e in run.get("workflowProgress") or []:
        if not isinstance(e, dict) or e.get("type") != "workflow_agent":
            continue
        a = {k: e.get(k) for k in ("label", "model", "state", "tokens", "durationMs", "attempt")}
        if not isinstance(a["label"], str) or not isinstance(a["model"], str) or not a["model"]:
            raise Refuse(f"an agent of the run file has no label or no resolved model: {a}")
        agents.append(a)
    if not agents:
        raise Refuse("the run file lists no workflow_agent")
    agents.sort(key=lambda a: a["label"])
    started = collections.Counter()
    try:
        lines = journal.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise Refuse(f"the journal {journal} cannot be read: {e}")
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "started":
            started[ev.get("label")] += 1
    listed = collections.Counter(a["label"] for a in agents)
    if started != listed:
        raise Refuse(f"the journal's started agents are not the run file's: only in the journal {sorted((started - listed).elements())}, "
                     f"only in the run file {sorted((listed - started).elements())}")
    grades = {}
    if not grades_dir.is_dir():
        raise Refuse(f"{grades_dir} is not a directory")
    for g in sorted(grades_dir.glob("*.json")):
        d = load_json(g, "a grade")
        if not isinstance(d, dict) or not isinstance(d.get("PASS"), bool):
            raise Refuse(f"{g.name} is not a grade.sh output (no boolean PASS)")
        grades[g.stem] = {"sha256": sha256(g), "PASS": d["PASS"], "linksIntact": d.get("linksIntact")}
    seal_doc = None
    if seal is not None:
        s = load_json(seal, "the seal")
        if not isinstance(s, dict) or not isinstance(s.get("links"), dict):
            raise Refuse(f"{seal} is not a seal grade.sh --seal made")
        seal_doc = {"sha256": sha256(seal), "links": s["links"]}
    for name, g in grades.items():
        links = g["linksIntact"]
        if links is not None and seal_doc is None:
            raise Refuse(f"{name} checked links ({', '.join(sorted(links))}): give the seal with --seal")
        if links is not None and sorted(links) != sorted(seal_doc["links"]):
            raise Refuse(f"{name} checked links {sorted(links)}, the seal holds {sorted(seal_doc['links'])}")
    return {"schema_version": 1, "run_id": own if own is not None else run_id,
            "run_id_source": "run file" if own is not None else "launch record",
            "run_output_sha256": sha256(run_output), "journal_sha256": sha256(journal),
            "agents": agents, "grades": grades, "seal": seal_doc}


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help") for a in args):
        print(_doc())
        return 0
    opts = {}
    for flag in ("--run-id", "--seal"):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                print(f"provenance: {flag} takes a value", file=sys.stderr)
                return 2
            opts[flag] = args[i + 1]
            del args[i:i + 2]
    if len(args) != 4:
        print(_doc().split("\n\n")[1], file=sys.stderr)
        return 2
    run_output, journal, grades_dir, out_dir = map(Path, args)
    try:
        doc = build(run_output, journal, grades_dir, opts.get("--run-id"),
                    Path(opts["--seal"]) if "--seal" in opts else None)
    except Refuse as e:
        print(f"provenance: {e}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "provenance.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"written: {out_dir / 'provenance.json'} ({len(doc['agents'])} agents, {len(doc['grades'])} grades)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
