#!/usr/bin/env python3
"""The Claude smoke calibration on the 66 public-smoke tasks: the offline cost plan and the paid runner.

Started only through calibrate66_claude.py, which verifies this file and everything it executes against
PROTOCOL-66-CLAUDE.json. The tasks, the prompts, the headroom probe, the grading, the pass rule and the way results.json is
written are the Grok runner's own (hosts/grok/openrouter_calibrate.py, loaded unchanged as C). What is Claude's is here: the
request (one user message, no other field), what a Messages reply counts as, and the money, which goes through
claude_anthropic.chat() and this user's Anthropic spend ledger.

A label is never more than "smoke-qualified": the tasks have been public in git history.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import signal
import types
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_VERIFIED = globals().get("HOLDSHORT_VERIFIED_SOURCES")  # set by calibrate66_claude.py, else the files on disk (tests)


def _load(rel: str, sources=None):
    name = "claude_calibration_" + Path(rel).stem
    if _VERIFIED is None:
        spec = importlib.util.spec_from_file_location(name, ROOT / rel)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    mod = types.ModuleType(name)
    mod.__file__ = str(ROOT / rel)
    mod.HOLDSHORT_VERIFIED_SOURCES = sources
    exec(compile(_VERIFIED[rel], mod.__file__, "exec"), mod.__dict__)
    return mod


C = _load("hosts/grok/openrouter_calibrate.py", {Path(k).name: v for k, v in (_VERIFIED or {}).items()})
CA = _load("hosts/claude-anthropic/claude_anthropic.py", _VERIFIED)

CALL_TIMEOUT_S = 300

# Set aside in --out before the first call, for a disk with no block or no inode left when a reply comes. results.room
# (C._Results): the space, and the inode for each new results.json. reply.room, empty: the inode for the reply's own file.
ROOMS = ("results.room", "reply.room")


def use_pinned_manifest(protocol: dict) -> None:
    """MANIFEST.json is read here, once, and checked against the protocol; the task store then takes these very bytes, and
    checks every task file it reads against the hashes in them."""
    try:
        raw = (C.CS.TASK_DIR / "MANIFEST.json").read_bytes()
    except OSError as exc:
        raise SystemExit(f"refusing: MANIFEST.json unreadable ({exc.strerror})")
    if hashlib.sha256(raw).hexdigest() != protocol["task-manifest-sha256"]:
        raise SystemExit("refusing: MANIFEST.json is not the protocol's")
    C.CS.read_manifest = lambda task_dir=None: json.loads(raw)   # in this process's own copy of calibration_store.py


# ---- the requests ---------------------------------------------------------------------------------

def task_body(model: str, task: dict, protocol: dict) -> dict:
    """No system prompt may be sent (CLAUDE.md): the instructions lead the one user message, as dispatch.py does it."""
    return {"model": model, "max_tokens": protocol["request"]["max-tokens"],
            "messages": [{"role": "user", "content": C.system_for(task) + "\n\n" + C.user_message(task)}]}


def probe_body(model: str, protocol: dict) -> dict:
    return {"model": model, "max_tokens": protocol["request"]["headroom-probe-max-tokens"],
            "messages": [{"role": "user", "content": C.headroom_probe()[0]}]}


def run_bodies(model: str, tasks: dict, protocol: dict) -> list[dict]:
    """Every request of one model's run, in its order."""
    ids = [t["id"] for t in protocol["task-order"]] + protocol["repeat-panel"]["tasks"]
    return [probe_body(model, protocol)] + [task_body(model, tasks[i], protocol) for i in ids]


# ---- the cost plan --------------------------------------------------------------------------------

# What the realistic range assumes, for every model alike. It was set before any Claude run, from Grok's (docs/evidence/
# grok-openrouter: 26 small tasks, means of about 275 to 1,800 output tokens, 4,137 at most). The three Claude runs of
# 2026-12-29 (docs/evidence/claude-anthropic) had means of 707, 522 and 626.
ASSUMED = {"low": {"output-tokens": 600, "bytes-per-input-token": 3.0},
           "high": {"output-tokens": 2500, "bytes-per-input-token": 1.5}}


def _usd(micro) -> str:
    return "$" + format(float(micro) / 1e6, ".2f" if micro >= 10_000 else ".4f")


def _calls(bodies: list[dict]) -> list[dict]:
    out = []
    for b in bodies:
        est = CA.prompt_tokens_estimate(b)
        rates = CA.pinned_rates(b["model"], est)
        out.append({"bound": est, "bytes": len(b["messages"][0]["content"].encode("utf-8")), "max": b["max_tokens"],
                    "in": Fraction(CA.OR._rate(rates, "input-per-mtok")), "out": Fraction(CA.OR._rate(rates, "output-per-mtok")),
                    "reserved": CA.worst_case_micro(est, b["max_tokens"], rates)})
    return out


def needed_micro(calls: list[dict], cost) -> tuple[int, int]:
    """(what the calls cost, the room a run of them needs) when each settles at cost(call): chat() refuses a call unless its
    whole reservation still fits, so the room is the largest sum of what is settled before a call and its reservation."""
    spent = room = 0
    for c in calls:
        room = max(room, spent + c["reserved"])
        spent += math.ceil(cost(c))
    return spent, max(room, spent)


def _output(tokens):
    """Every prompt at its upper bound, every reply of `tokens` tokens (or of its max_tokens, when that is less)."""
    return lambda c: c["bound"] * c["in"] + min(tokens, c["max"]) * c["out"]


def _assumed(which: str):
    a = ASSUMED[which]
    return lambda c: (min(c["bound"], c["bytes"] / a["bytes-per-input-token"]) * float(c["in"])
                      + min(a["output-tokens"], c["max"]) * float(c["out"]))


def _largest(limit: int, fits) -> int:
    """The largest n in 0..limit with fits(n), 0 when none has it; fits only ever turns false as n grows."""
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if fits(mid) else (lo, mid - 1)
    return lo


def forecast(bodies: list[dict], room: int) -> dict:
    """Whether a run of these requests, in this order, fits in `room` microdollars, and at what cost."""
    calls = _calls(bodies)
    top = max(c["max"] for c in calls)
    full = needed_micro(calls, _output(top))
    low, high = needed_micro(calls, _assumed("low")), needed_micro(calls, _assumed("high"))
    if max(c["reserved"] for c in calls) > room:
        verdict = "CANNOT FINISH: the worst case of one call alone does not fit"
    elif full[1] <= room:
        verdict = "YES: it finishes even if every reply uses all of its max_tokens"
    elif high[1] <= room:
        verdict = "NOT GUARANTEED: it finishes in the whole realistic range, but not if every reply uses all of its max_tokens"
    elif low[1] <= room:
        verdict = "NOT GUARANTEED: it finishes at the low end of the realistic range and is cut off at the high end"
    else:
        verdict = "NO: it is cut off even at the low end of the realistic range"

    def capped(n):   # the same run with every max_tokens cut to n
        cut = _calls([{**b, "max_tokens": min(b["max_tokens"], n)} for b in bodies])
        return needed_micro(cut, _output(n))[1] <= room
    inputs = sum(math.ceil(c["bound"] * c["in"]) for c in calls)
    per_token = sum(c["out"] for c in calls)
    average = max(0, (room - inputs - len(calls) - max(c["reserved"] for c in calls)) // per_token)
    return {"calls": len(calls), "reserved": sum(c["reserved"] for c in calls), "most": full[0], "low": low[0], "high": high[0],
            "verdict": verdict, "certain": full[1] <= room, "expected": high[1] <= room,
            "average-output": int(min(top, average)),   # in each model: such a run fits, whatever the order of its replies
            "safe-max-tokens": _largest(top, lambda n: n == 0 or capped(n))}


def _show(name: str, f: dict) -> None:
    print(f"{name}: {f['calls']} calls")
    print(f"  worst case        {_usd(f['reserved'])} reserved in all (prompt upper bound and all of max_tokens, x{CA.PRICE_MARGIN} margin); "
          f"{_usd(f['most'])} at the pinned price without the margin")
    print(f"  realistic         {_usd(f['low'])} to {_usd(f['high'])}")
    print(f"  can it finish?    {f['verdict']}")
    if not f["certain"] and f["average-output"]:   # 0: no length of reply makes it certain
        print(f"                    it finishes for certain while each model's replies average {f['average-output']} output tokens or less")
    if not f["certain"] and f["safe-max-tokens"]:
        print(f"                    it would be certain with max_tokens {f['safe-max-tokens']} or less (needs a new protocol version)")


def _recorded_micro() -> int | None:
    """What this user's Anthropic ledger holds, None when there is none; a ledger that cannot be used raises."""
    ledger = CA.spend_ledger_path()
    if not any(os.path.lexists(p) for p in CA.ledger_files(ledger)):
        return None   # nothing is created for a plan
    path, why = CA.spend_ledger_problem()
    why = why or CA.ledger_account_problem(path)
    if why:
        raise CA.LedgerError(why)
    return CA.spent_micro(path)


def finished_runs(folders: list[Path], launch: dict) -> tuple[list[str], int]:
    """What the replies of complete runs under this protocol came to, and their cost
    in microdollars."""
    out, cost, seen = [], 0, set()
    for folder in folders:
        try:
            raw = (folder / "results.json").read_bytes()
            if raw in seen:   # by what it holds: another spelling, a link and a copy are the same run
                raise SystemExit(f"refusing: --after {folder}: that run is named twice")
            seen.add(raw)
            results = json.loads(raw)
            if results["complete"] is not True or "stopped" in results:
                raise SystemExit(f"refusing: --after {folder}: that run is not complete")
            if results["protocol-sha256"] != launch["protocol-sha256"]:
                raise SystemExit(f"refusing: --after {folder}: that run was made under another protocol")
            for model, m in results["models"].items():
                used = [x["completion-tokens"] for x in [m["headroom"], *m["attempts"], *m["repeats"]]]
                cost += round(m["cost-usd"] * CA.MICRO)
                out.append(f"  {model}: {len(used)} calls, {sum(used) / len(used):.0f} output tokens on average, {max(used)} at most; "
                           f"${m['cost-usd']:.4f}; {m['cut-replies']['total']} cut at max_tokens, {m['refused-replies']['total']} refused; {m['label']}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError, RecursionError) as exc:
            raise SystemExit(f"refusing: --after {folder}: its results.json cannot be used ({type(exc).__name__}: {exc})")
    return out, cost


def plan(args, launch: dict) -> int:
    protocol = launch["protocol"]
    request = dict(protocol["request"])
    if args.max_tokens is not None:
        if args.max_tokens < 1:
            raise SystemExit("refusing: --max-tokens must be a positive integer")
        request.update({"max-tokens": args.max_tokens, "headroom-probe-max-tokens": args.max_tokens})
    given = protocol
    protocol = {**protocol, "request": request}
    _man, sets, problems = C.CS.load_public(C.CS.TASK_DIR)
    if problems:
        raise SystemExit("refusing: task store: " + "; ".join(problems))
    tasks = {t["id"]: t for s in sets for t in s["tasks"]}
    measured, cost = finished_runs(args.after, launch)
    try:
        spent = _recorded_micro()
    except (CA.BudgetError, OSError) as exc:
        print(f"UNKNOWN: this user's Anthropic spend ledger cannot be read, and a run would refuse ({exc})")
        return 3
    stop = CA.stop_micro(CA.STOP_AT_USD)
    room = max(0, stop - (spent or 0))
    print(f"COST PLAN, offline: no key read, nothing sent. Protocol {given['name']} version {given['version']}.")
    print(f"max_tokens {request['max-tokens']} per task, {request['headroom-probe-max-tokens']} for the headroom probe"
          + ("" if request == given["request"] else f"  (WHAT IF: the protocol says {given['request']['max-tokens']}; a run "
             "with another value needs a new protocol version)"))
    print(f"Spend ledger: {'none on this machine, taken as $0 spent' if spent is None else _usd(spent) + ' recorded'}; "
          f"stop-at {_usd(stop)}, so {_usd(room)} is left. A run never passes the stop-at, so the hard cap ${CA.HARD_CAP_USD:.2f} holds.")
    lo, hi = ASSUMED["low"], ASSUMED["high"]
    print(f"Realistic means ASSUMED, before any Claude run was made: {lo['output-tokens']} to {hi['output-tokens']} output tokens per call, "
          f"thinking included, and {lo['bytes-per-input-token']:g} to {hi['bytes-per-input-token']:g} bytes per input token.")
    print("A call is sent only while its whole worst case still fits; it then settles at its real tokens. A run that is cut "
          "off qualifies no model, and its money is spent.")
    if measured:
        print("Measured in the finished runs given with --after:", *measured, sep="\n")
    if cost > (spent or 0):
        print(f"WARNING: those runs cost {_usd(cost)}, more than this ledger holds. It is not the one they were paid from, or it is not whole.")
    print()
    every, certain = [], True
    for model in args.models:
        rates = CA.pinned_rates(model, 0)
        bodies = run_bodies(model, tasks, protocol)
        f = forecast(bodies, room)
        _show(f"{model} (${rates['input-per-mtok']:g} in / ${rates['output-per-mtok']:g} out per MTok)", f)
        every += bodies
        certain = certain and f["certain"]
    if len(args.models) > 1:
        print()
        f = forecast(every, room)
        _show(f"ALL {len(args.models)} MODELS, one after the other on the one ledger", f)
        certain = certain and f["certain"]
        print("  A run takes one model. Each has its own --out, so a model that is cut off spoils no other model's result.")
    print("\nThe owner decides on the models and on max_tokens: " + (
        "everything above finishes for certain." if certain else "NOT everything above is certain to finish under the stop-at."))
    return 0


# ---- what a reply counts as -----------------------------------------------------------------------

def reading(r: dict) -> tuple[str, str | None, str]:
    """(kind, text, why) of what chat() returned. "answer": a whole reply, to be graded. "failure": the model's own failure,
    never graded (cut at max_tokens, or refused). "invalid": anything else, nothing about the model."""
    reply = r["response"]
    if r["status"] != 200 or r["error"] or not isinstance(reply, dict) or r["identity-ok"] is not True:
        return "invalid", None, f"provider/HTTP error: status {r['status']}: {str(r['error'])[:250]}"
    if r["contract-ok"] is not True:
        return "invalid", None, f"contract violation: {str(r['contract-violation'])[:250]}"
    if r["settled"] is not True:
        return "invalid", None, "the call could not be settled in the spend ledger"
    text = CA.whole_text(reply)
    if text is None:
        return "invalid", None, "malformed response: not an assistant message of text and thinking blocks"
    stop = reply.get("stop_reason")
    if stop == "end_turn":
        return "answer", text, ""
    if stop == "max_tokens":
        return "failure", text, "the reply was cut at max_tokens"
    if stop == "refusal":
        d = reply.get("stop_details")   # what the API says of it; the content of a refused reply may be empty
        said = [str(d[k])[:200] for k in ("category", "explanation") if d.get(k)] if isinstance(d, dict) else []
        return "failure", text, "the model refused (stop_reason refusal" + "".join(f"; {x}" for x in said) + ")"
    return "invalid", text, f"unexpected stop_reason {str(stop)[:100]!r}"


def _record(r: dict, extra: dict) -> dict:
    return {**extra, "http-status": r["status"], "error": r["error"], "identity-ok": r["identity-ok"],
            "finish-reason": r["stop-reason"], "contract-violation": r["contract-violation"], "settled": r["settled"],
            **{k: r[k] for k in ("model-reported", "provider-reported", "prompt-tokens", "completion-tokens",
                                 "reasoning-tokens", "cost-usd", "cost-source")}}


def replies_that(stop: str, attempts: list[dict], repeats: list[dict], probe: dict | None) -> dict:
    """The replies cut at max_tokens (thinking counts within it), or refused ("refusal"), apart from the model's other failures.
    Each is a failed attempt too and stays in the totals."""
    by = {}
    for x in attempts + repeats:
        if x["finish-reason"] == stop:
            by[x["category"]] = by.get(x["category"], 0) + 1
    head = bool(probe) and probe["finish-reason"] == stop
    return {"total": sum(by.values()) + head, "by-category": by, "headroom-probe": head}


class Stopped(Exception):
    """The run cannot conclude anything about this model any more, so no further call is paid for."""


class Run:
    """One started run: its arguments, the verified protocol, the tasks and the prices."""

    def __init__(self, args, protocol, tasks, prices):
        self.args, self.protocol, self.tasks, self.prices = args, protocol, tasks, prices
        self.budget, self.spent = CA.stop_micro(args.budget_usd), 0   # microdollars: this run's own, whatever others do

    def call(self, body: dict, label: str) -> dict:
        if not (self.args.out / "results.room").exists():   # used by an earlier save: the disk is full, or the folder is gone
            raise CA.BudgetError("the room set aside in --out for the results has been used or is gone, so another paid reply "
                                 "might not be kept: free some disk space before the next run")
        worst = _calls([body])[0]["reserved"]
        if self.spent + worst > self.budget:
            raise CA.BudgetError(f"worst case ${CA.micro_to_usd(worst):.6f} + ${CA.micro_to_usd(self.spent):.6f} spent by this run "
                                 f"> --budget-usd ${CA.micro_to_usd(self.budget):.6f}")
        r = CA.chat(body, self.prices[body["model"]], ledger=self.args.ledger, request_log=self.args.request_log,
                    kind="calibration", label=label, stop_at=CA.STOP_AT_USD, timeout=CALL_TIMEOUT_S,
                    qualification_path=self.args.qualification)
        self.spent += r["cost-micro"]   # a call that raises ends the run
        return r

    def probe(self, model: str) -> dict:
        r = self.call(probe_body(model, self.protocol), f"{model}:headroom")
        want = C.headroom_probe()[1]
        kind, text, why = reading(r)
        lines = (text or "").strip().splitlines()
        got = lines[-1].strip() if lines else ""
        rec = _record(r, {"passed": False, "want": want, "got": got[:200], "detail": why or None,
                          "response-missing": r["response"] is None, "response-error": why if kind == "invalid" else None})
        rec["passed"] = kind == "answer" and got == want and not C.probe_problems(rec)
        return rec

    def attempt(self, model: str, task: dict, name: str, keep) -> dict:
        """One paid call and its grade. The reply's text and its record are kept before it is graded: the text first, and
        when that cannot be written, once more with all the room set aside; the run then ends all the same."""
        r = self.call(task_body(model, task, self.protocol), f"{model}:{name}")
        kind, text, why = reading(r)
        rec = _record(r, {"task": task["id"], "category": task["category"], "outcome": "interrupted", "passed": False,
                          "left-on-host": None, "detail": "the run ended before this reply was graded", "decided-by": None,
                          "reply-sha256": None})
        raw = (text if text is not None else json.dumps(r["response"], sort_keys=True)).encode("utf-8", "surrogatepass")
        path = self.args.out / "replies" / model / (name.replace(":", "_") + ".txt")
        try:
            C._write_reply(path, raw, rec)
        except OSError:
            try:
                keep(rec)
            finally:
                for name in ROOMS:
                    (self.args.out / name).unlink(missing_ok=True)
                C._write_reply(path, raw, rec)
            raise
        except BaseException:
            keep(rec)
            raise
        keep(rec)
        if kind == "answer":
            try:
                g = C.grade_reply(task, text)
            except Exception as exc:  # noqa: BLE001 - a grader crash is never a model result
                g = {"outcome": "invalid-run", "detail": f"grading crashed: {type(exc).__name__}"}
        else:
            g = {"outcome": "invalid-run" if kind == "invalid" else "model-failure", "detail": why, "decided_by": "none"}
        rec.update({"outcome": g["outcome"], "passed": g["outcome"] == "pass",
                    "detail": None if g["outcome"] == "pass" else g["detail"][:400], "left-on-host": g.get("left"),
                    "decided-by": g.get("decided_by")})
        return rec


def classify(attempts, repeats, probe, protocol, finished: bool = True) -> dict:
    """PROTOCOL-66's rule as the Grok runner applies it (a missing call makes the run incomplete). A run that is not finished
    is judged as one that was cut off: its label is never smoke-qualified or needs-review, whatever it holds."""
    c = C.classify66(attempts, repeats, probe, protocol, budget_exhausted=not finished)
    c["complete"] = c["complete"] and finished
    c["reasons"] = [r.replace("the requested model / provider xAI", "the requested model").replace("incomplete run (budget exhausted)", "incomplete run")
                    for r in c["reasons"]]
    return c


# ---- the paid run ---------------------------------------------------------------------------------

def _refuse(why: str):
    raise SystemExit(f"refusing a real run: {why}")


def prepare(args, launch: dict) -> tuple[Run, dict]:
    """Every check there is, before a folder is made or a call is paid for."""
    protocol = launch["protocol"]
    if not (math.isfinite(args.budget_usd) and args.budget_usd > 0):
        _refuse("--budget-usd must be a finite number greater than 0")
    for flag, path in (("--out", args.out), ("--request-log", args.request_log)):
        if path.resolve().is_relative_to(ROOT):
            _refuse(f"{flag} is inside the repository")
    if args.request_log.resolve().is_relative_to(args.out.resolve()):
        _refuse("--request-log is inside --out, which holds only what the run writes")
    if os.path.lexists(args.out) and not (args.out.is_dir() and not any(args.out.iterdir())):
        _refuse(f"--out {args.out} is not a new or empty folder. No run is resumed, or started again in its folder: "
                "run the model from the start in a new one. Calls that an earlier run did pay for stay paid")
    try:
        tasks = {t["id"]: t for t in C.load_tasks(None, args.private_dir)}
    except SystemExit as exc:
        _refuse(str(exc))
    if [(t["id"], t["category"]) for t in protocol["task-order"]] != [(t["id"], t["category"]) for t in tasks.values()]:
        _refuse("the task store does not match the protocol's task order")
    ok, why = C.SG.sandbox_status()
    if not ok:
        _refuse(f"the grading sandbox is unavailable ({why})")
    if not CA.has_key():
        _refuse(f"{CA.KEY_ENV} is not set")
    (model,), bodies = args.models, run_bodies(args.models[0], tasks, protocol)
    prices = {model: CA.pinned_rates(model, max(CA.prompt_tokens_estimate(b) for b in bodies))}
    for b in bodies:
        why = CA.preflight_problem(b, args.qualification, prices[model])
        if why:
            _refuse(f"{model}: {why}")
    args.ledger, why = CA.spend_ledger_problem(args.ledger)
    why = why or CA.ledger_account_problem(args.ledger)
    if why:
        _refuse(why)
    start = CA.spent_micro(args.ledger)
    run = Run(args, protocol, tasks, prices)
    f = forecast(bodies, min(run.budget, CA.stop_micro(CA.STOP_AT_USD) - start))
    if f["verdict"].startswith("CANNOT"):
        _refuse(f"with {_usd(start)} recorded, a stop-at of ${CA.STOP_AT_USD:.2f} and --budget-usd {args.budget_usd:g}: {f['verdict']}")
    return run, f


def _write_new(path: Path, data: bytes) -> None:
    with open(path, "xb") as fh:   # x: never over a file, or through a link, that is there already
        fh.write(data)


def paid_run(args, launch: dict) -> int:
    try:
        run, f = prepare(args, launch)
    except (CA.BudgetError, OSError) as exc:
        _refuse(str(exc))
    protocol, sha = run.protocol, lambda t: hashlib.sha256(t.encode("utf-8")).hexdigest()
    qualification = args.qualification.read_bytes()
    doc = {"protocol-sha256": launch["protocol-sha256"], "execution-path-sha256": protocol["execution-path-sha256"],
           "task-manifest-sha256": protocol["task-manifest-sha256"], "launcher": "calibrate66_claude.py", "models": args.models,
           "request": protocol["request"], "headroom-probe-sha256": sha(C.headroom_probe()[0]),
           "tasks": [{"id": t["id"], "category": t["category"], "tests-sha256": sha(t["tests"]),
                      "message-sha256": sha(task_body("", t, protocol)["messages"][0]["content"])} for t in run.tasks.values()],
           "prices": run.prices, "stop-at-usd": CA.STOP_AT_USD, "budget-usd": args.budget_usd,
           "forecast": f["verdict"],
           "billing-qualification-sha256": hashlib.sha256(qualification).hexdigest(), "written-at": CA.now_iso()}
    run_bytes = json.dumps(doc, indent=2, sort_keys=True).encode()
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        _write_new(args.out / "run.json", run_bytes)   # of two runs started on one folder, the second ends here
        _write_new(args.out / "protocol.json", launch["protocol-bytes"])   # read by claude_run_policy.py
        # here, not at the first reply: a full disk would have no inode for the folders then
        (args.out / "replies" / args.models[0]).mkdir(parents=True)
        _write_new(args.out / "reply.room", b"")
    except OSError as exc:
        _refuse(f"--out {args.out}: {exc}")
    C._say(f"protocol sha256 {launch['protocol-sha256']} (pinned); stop-at ${CA.STOP_AT_USD:.2f}; budget of this run "
           f"${args.budget_usd:g}; {f['calls']} calls, realistic {_usd(f['low'])} to {_usd(f['high'])}; {f['verdict']}")
    if not (f["certain"] or f["expected"]):
        C._say("WARNING: with its budget and what is left under the stop-at, this run may well be cut off: its money would be spent for no result")
    results = {"protocol-sha256": launch["protocol-sha256"], "execution-path-sha256": protocol["execution-path-sha256"],
               "run-sha256": hashlib.sha256(run_bytes).hexdigest(), "models": {}}
    try:
        kept = C._Results(args.out, args.ledger, results, 1 << 20)
    except OSError as exc:
        _refuse(f"--out {args.out}: {exc}")

    def stop(signum, frame):
        raise SystemExit(128 + signum)
    try:
        before = signal.signal(signal.SIGTERM, stop)
    except ValueError:   # not the main thread
        before = None
    try:
        raw = the_calls(run, args.models[0], results, kept)
        (args.out / "reply.room").unlink(missing_ok=True)
    finally:
        if before is not None:
            signal.signal(signal.SIGTERM, before)
    spent = results["spent-total-usd"]
    C._say(f"results.json sha256 {hashlib.sha256(raw).hexdigest()}; complete: {str(results['complete']).lower()}; ledger total "
           + ("unknown (the ledger cannot be read)" if spent is None else f"${spent:.6f}"))
    return 0 if results["complete"] else 2


def the_calls(run: Run, model: str, results: dict, kept) -> bytes:
    """Every call of the run, to its end or to where it stops. results.json is saved after every paid reply; only the last
    save, the one that says complete: true, holds the label that the run ends with. Returns that file's bytes."""
    attempts, repeats, state = [], [], {"probe": None, "call": "headroom"}

    def judge(finished: bool) -> dict:
        probe = state["probe"]
        c = classify(attempts, repeats, probe, run.protocol, finished)
        recs = attempts + repeats + ([probe] if probe else [])
        results["models"][model] = {
            **c, "status": c["label"], "cut-replies": replies_that("max_tokens", attempts, repeats, probe),
            "refused-replies": replies_that("refusal", attempts, repeats, probe), "headroom": probe, "reported-models": sorted({str(x["model-reported"]) for x in recs}),
            "cost-usd": round(sum(x["cost-usd"] for x in recs), 8),
            "tokens": sum((x["prompt-tokens"] or 0) + (x["completion-tokens"] or 0) for x in recs),
            "attempts": attempts, "repeats": repeats}
        return c

    def note() -> None:
        judge(False)
        kept.save()

    def one(tid: str, name: str, into: list) -> None:
        state["call"] = name

        def keep(rec):
            into.append(rec)
            note()
        rec = run.attempt(model, run.tasks[tid], name, keep)
        C._say(f"{model} [{rec['category']}] {name}: {rec['outcome']} cost=${rec['cost-usd']:.6f}")
        if rec["outcome"] == "invalid-run":
            raise Stopped(f"an invalid call, so the run is invalid: {rec['detail']}")
    try:
        state["probe"] = run.probe(model)
        note()
        wrong = C.probe_problems(state["probe"])
        if wrong:
            raise Stopped(f"the headroom probe is invalid, so the run is invalid: {', '.join(wrong)}")
        for t in run.protocol["task-order"]:
            one(t["id"], t["id"], attempts)
        for tid in run.protocol["repeat-panel"]["tasks"]:
            one(tid, f"repeat:{tid}", repeats)
    except (CA.BudgetError, Stopped) as exc:   # BudgetError: refused before the call (the budget, the ledger, the disk, ...)
        paid = len(attempts) + len(repeats) + (state["probe"] is not None)
        when = "after" if isinstance(exc, Stopped) else "before"
        results["stopped"] = {"model": model, "call": state["call"], "when": when, "calls-made": paid, "why": str(exc)}
        C._say(f"STOP {when} {model} {state['call']} ({paid} calls made): {exc}")
    finally:   # whatever ends the run, what it has so far is kept
        note()
    finished = "stopped" not in results
    c = judge(finished)
    raw = kept.finish(complete=finished)   # before the label is said
    cut, refused = (results["models"][model][k] for k in ("cut-replies", "refused-replies"))
    C._say(f"== {model}: {c['passed']}/{c['total']} {c['by-category']} repeat {c['repeat-matching']}/{c['repeat-total']} => "
           f"{c['label']} {c['reasons']}; {cut['total']} replies cut at max_tokens {cut['by-category']}, {refused['total']} refused "
           f"{refused['by-category']}")
    return raw


def main(argv, launch: dict | None = None) -> int:
    if launch is None or _VERIFIED is None:
        raise SystemExit("refusing: start this with hosts/claude-anthropic/calibrate66_claude.py, the trusted launcher")
    models = launch["protocol"]["models"]
    ap = argparse.ArgumentParser(prog="calibrate66_claude.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="the cost of a run, offline and without a key")
    p.add_argument("--models", nargs="+", action="extend", choices=models)
    p.add_argument("--max-tokens", type=int, help="what if every request had this max_tokens; no run takes it")
    p.add_argument("--after", type=Path, nargs="+", default=[], help="the --out folders of finished runs: shows what they measured")
    r = sub.add_parser("run", help="PAID calls: only on the owner's explicit \"run\" for this run")
    r.add_argument("--models", nargs="+", action="extend", choices=models, required=True, metavar="MODEL",
                   help=f"exactly one of {', '.join(models)}")
    r.add_argument("--budget-usd", type=float, required=True, help="the most this run's own calls may cost; no call starts "
                   "unless its worst case still fits. The stop-at on the whole ledger holds as well")
    r.add_argument("--qualification", type=Path, required=True, help="the host-reviewed billing qualification record")
    r.add_argument("--out", type=Path, required=True, help="a new or empty folder outside the repository")
    r.add_argument("--request-log", type=Path, required=True)
    r.add_argument("--ledger", type=Path, help="this user's Anthropic spend ledger (the default; no other is taken)")
    r.add_argument("--private-dir", type=Path, help=f"the private tasks (default {C.CS.PRIVATE_DEFAULT})")
    args = ap.parse_args(argv)
    args.models = args.models or models   # plan: all of them
    if args.cmd == "run" and len(args.models) != 1:
        raise SystemExit("refusing: a run takes one model. Start one run for each, one after the other, each with its own --out")
    if len(set(args.models)) != len(args.models):
        raise SystemExit("refusing: --models names a model more than once")
    use_pinned_manifest(launch["protocol"])
    return plan(args, launch) if args.cmd == "plan" else paid_run(args, launch)
