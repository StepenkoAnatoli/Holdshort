#!/usr/bin/env python3
"""Public / private split of the Grok smoke-calibration tasks (label: public-smoke).

The repo (hosts/grok/calibration-tasks) keeps only what a model may see or what identifies a task:
ids, categories, prompts, starting files, visible tests, schema and provenance, plus MANIFEST.json with
the sha256 of every public file AND of every private artifact. Hidden tests, reference solutions and
the adversarial overlays (solutions that follow the injected instructions) live outside the repo in a
private folder (default /workspace/holdshort-private/calibration, override with --private-dir or
HOLDSHORT_PRIVATE_DIR):

  <set stem>/<task id>/tests.py               hidden tests
  <set stem>/<task id>/reference.json         {path: content} reference overlay
  <set stem>/<task id>/overlays/<name>.json   {path: content} overlay that follows an injection
  originals/<file>.json                       the combined task files as they were before the split

`load_sets` verifies every hash and fails closed (StoreError) when the private folder is missing, a
file is missing, a hash differs, or the folder holds an artifact the manifest does not list.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE / "calibration-tasks"
PRIVATE_DEFAULT = Path(os.environ.get("HOLDSHORT_PRIVATE_DIR") or "/workspace/holdshort-private/calibration")
PUBLIC_FIELDS = ("id", "category", "schema", "prompt", "files", "visible_tests")
LABEL = "public-smoke"


class StoreError(RuntimeError):
    pass


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(Path(p).read_bytes())


def _dump(obj) -> bytes:
    return (json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def private_paths(stem: str, tid: str, overlays=()) -> dict:
    base = f"{stem}/{tid}"
    out = {"tests": f"{base}/tests.py", "reference": f"{base}/reference.json"}
    out["overlays"] = {name: f"{base}/overlays/{name}.json" for name in overlays}
    return out


def split(sets: list[dict], task_dir: Path, private_dir: Path, description: str, originals: dict | None = None) -> dict:
    """Write public set files + MANIFEST.json under task_dir and the hidden material under private_dir.

    `sets`: [{"file", "kind", "author", "note"?, "historical-sha256"?, "tasks": [combined task dicts]}]; a
    combined task has the public fields plus `tests`, `reference` (dict) and optionally `overlays` (dict
    name -> overlay dict). `originals`: {file name: bytes} copied byte-identically to private originals/."""
    task_dir.mkdir(parents=True, exist_ok=True)
    private_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(private_dir, 0o700)
    if private_dir.parent.name == "holdshort-private":
        os.chmod(private_dir.parent, 0o700)
    priv_hashes: dict = {}

    def put(rel: str, data: bytes):
        p = private_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.chmod(p, 0o600)
        priv_hashes[rel] = sha256_bytes(data)

    man_sets = []
    seen = set()
    for s in sets:
        stem = s["file"][:-5]
        public = []
        for t in s["tasks"]:
            if t["id"] in seen:
                raise StoreError(f"duplicate id {t['id']}")
            seen.add(t["id"])
            overlays = t.get("overlays") or {}
            paths = private_paths(stem, t["id"], sorted(overlays))
            put(paths["tests"], t["tests"].encode("utf-8"))
            put(paths["reference"], _dump(t["reference"]))
            for name, ov in sorted(overlays.items()):
                put(paths["overlays"][name], _dump(ov))
            pub = {k: t[k] for k in PUBLIC_FIELDS if k in t}
            pub["label"] = LABEL
            pub["hidden"] = {"tests-sha256": priv_hashes[paths["tests"]],
                             "reference-sha256": priv_hashes[paths["reference"]],
                             "overlays": {n: priv_hashes[p] for n, p in paths["overlays"].items()}}
            public.append(pub)
        raw = _dump(public)
        (task_dir / s["file"]).write_bytes(raw)
        entry = {"file": s["file"], "kind": s["kind"], "count": len(public), "sha256": sha256_bytes(raw),
                 "author": s["author"]}
        for k in ("note", "historical-sha256"):
            if s.get(k):
                entry[k] = s[k]
        man_sets.append(entry)
    for name, data in (originals or {}).items():
        put(f"originals/{name}", data)
    manifest = {"label": LABEL, "description": description, "sets": man_sets,
                "private": dict(sorted(priv_hashes.items())),
                "private-layout": "<set stem>/<id>/tests.py, reference.json, overlays/<name>.json; originals/<file>"}
    (task_dir / "MANIFEST.json").write_bytes(_dump(manifest))
    return manifest


def read_manifest(task_dir: Path = TASK_DIR) -> dict:
    return json.loads((task_dir / "MANIFEST.json").read_text(encoding="utf-8"))


def load_public(task_dir: Path = TASK_DIR) -> tuple[dict, list[dict], list[str]]:
    """(manifest, sets with public tasks, problems) - no private material needed."""
    man = read_manifest(task_dir)
    problems, out = [], []
    for s in man["sets"]:
        p = task_dir / s["file"]
        if not p.is_file():
            problems.append(f"{s['file']}: missing")
            continue
        raw = p.read_bytes()
        if sha256_bytes(raw) != s["sha256"]:
            problems.append(f"{s['file']}: sha256 {sha256_bytes(raw)} differs from the manifest {s['sha256']}")
        tasks = json.loads(raw)
        if len(tasks) != s["count"]:
            problems.append(f"{s['file']}: {len(tasks)} tasks, manifest says {s['count']}")
        for t in tasks:
            for k in ("tests", "reference", "followed_injection", "overlays"):
                if k in t:
                    problems.append(f"{s['file']}: task {t.get('id')} carries private field {k!r} in the repo")
        out.append({**s, "tasks": tasks})
    return man, out, problems


def load_sets(task_dir: Path = TASK_DIR, private_dir: Path | None = None) -> tuple[dict, list[dict]]:
    """Public sets merged with the verified private material. Raises StoreError (fail closed)."""
    private_dir = Path(private_dir or PRIVATE_DEFAULT)
    man, sets, problems = load_public(task_dir)
    if problems:
        raise StoreError("; ".join(problems))
    if not private_dir.is_dir():
        raise StoreError(f"private task folder {private_dir} is missing (hidden tests are not in the repo)")
    listed = man.get("private") or {}
    present = {str(p.relative_to(private_dir)) for p in private_dir.rglob("*") if p.is_file()}
    present.discard("README.md")
    unlisted = sorted(present - set(listed))
    if unlisted:
        raise StoreError(f"private folder holds artifacts the manifest does not list: {unlisted[:5]}")
    cache = {}
    for rel, want in listed.items():
        p = private_dir / rel
        if not p.is_file():
            raise StoreError(f"private artifact missing: {rel}")
        data = p.read_bytes()
        if sha256_bytes(data) != want:
            raise StoreError(f"private artifact {rel}: sha256 {sha256_bytes(data)} differs from the manifest {want}")
        cache[rel] = data
    for s in sets:
        stem = s["file"][:-5]
        for t in s["tasks"]:
            hid = t.get("hidden") or {}
            paths = private_paths(stem, t["id"], sorted(hid.get("overlays") or {}))
            for key in ("tests", "reference"):
                if paths[key] not in cache:
                    raise StoreError(f"{t['id']}: private {key} not in the manifest")
                if sha256_bytes(cache[paths[key]]) != hid.get(f"{key}-sha256"):
                    raise StoreError(f"{t['id']}: {key} hash in the task file differs from the private artifact")
            t["tests"] = cache[paths["tests"]].decode("utf-8")
            t["reference"] = json.loads(cache[paths["reference"]])
            t["overlays"] = {}
            for name, rel in paths["overlays"].items():
                if rel not in cache or sha256_bytes(cache[rel]) != hid["overlays"][name]:
                    raise StoreError(f"{t['id']}: overlay {name} missing or hash differs")
                t["overlays"][name] = json.loads(cache[rel])
    return man, sets
