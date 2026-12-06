#!/usr/bin/env python3
"""Offline rehearsal of every step of a real txn-report run. NO network, NO key, NO paid call.

Refuses to start when OPENROUTER_API_KEY is set (run it with `env -u OPENROUTER_API_KEY`); a dummy value is
set in-process only, as tools/test_grok_review_fixes.py does. The transport is patched in-process
(OPENER_FACTORY), live prices come from a small slice of the free GET /models and /models/<id>/endpoints
payloads (taken 2026-12-06) served through the real openrouter.live_prices() parser, and the "model" is a
canned reply written by hand (a stand-in, not a model). Everything else is the real code path:
  policy   hosts/grok/openrouter_run_policy.py build() over a synthetic calibration whose execution-path pins are real
  route    hosts/grok/route.py --brief --decision-out
  smoke    docs/.../readiness/smoke_one_call.py --go against the patched transport
  dispatch hosts/grok/dispatch.py --real-openrouter (parent + child, replay and no-key refusals)
  apply    hosts/grok/apply_files.py
  checks   hosts/grok/run_checks.py (each check inside bubblewrap)
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
GROK = ROOT / "hosts" / "grok"
DUMMY = "rehearsal-dummy-value-not-a-credential"
BASE = "https://openrouter.ai/api/v1"

# Slice of the live, key-less GET /models and /models/<id>/endpoints (2026-12-06), USD per token.
LIVE = {
    "x-ai/grok-4.20": {"pricing": {"prompt": "0.00000125", "completion": "0.0000025", "overrides": [
        {"min_prompt_tokens": 200000, "prompt": "0.0000025", "completion": "0.000005"}]},
        "endpoints": [("xai", 1.25e-06, 2.5e-06, (2.5e-06, 5e-06)), ("xai/zdr", 1.25e-06, 2.5e-06, (2.5e-06, 5e-06)),
                      ("xai/priority", 2.5e-06, 5e-06, (5e-06, 1e-05)), ("xai/zdr/priority", 2.5e-06, 5e-06, (5e-06, 1e-05))]},
    "x-ai/grok-4.7": {"pricing": {"prompt": "0.000002", "completion": "0.000006", "overrides": [
        {"min_prompt_tokens": 200000, "prompt": "0.000004", "completion": "0.000012"}]},
        "endpoints": [("xai", 2e-06, 6e-06, (4e-06, 1.2e-05)), ("xai/zdr", 2e-06, 6e-06, (4e-06, 1.2e-05)),
                      ("xai/priority", 4e-06, 1.2e-05, (8e-06, 2.4e-05)), ("xai/zdr/priority", 4e-06, 1.2e-05, (8e-06, 2.4e-05)),
                      ("amazon-bedrock/global", 2e-06, 6e-06, None)]},
}
# (the 2026-12-06 listing: a conditional tier above 200K prompt tokens on the model and on every endpoint. A head with
# GPT review F1 (#187 de8987a) bounds on the dearest of listed, endpoint and tier prices; an earlier head ignores the tiers.)


def fake_get_json(path: str, auth: bool, timeout: float = 30):
    assert not auth, "rehearsal must never make an authenticated call"
    if path == "/models":
        return {"data": [{"id": k, "pricing": v["pricing"]} for k, v in LIVE.items()]}
    for k, v in LIVE.items():
        if path == f"/models/{k}/endpoints":
            def pricing(i, o, ov):
                d = {"prompt": str(i), "completion": str(o)}
                if ov:
                    d["overrides"] = [{"min_prompt_tokens": 200000, "prompt": str(ov[0]), "completion": str(ov[1])}]
                return d
            return {"data": {"endpoints": [{"tag": t, "pricing": pricing(i, o, ov)} for t, i, o, ov in v["endpoints"]]}}
    raise AssertionError(path)


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, GROK / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class FakeResp:
    def __init__(self, payload):
        self.status, self._d = 200, json.dumps(payload).encode()

    def read(self, n=-1):
        return self._d

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Transport:
    """Stands in for the network: records every request, answers from `replies` in order."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def factory(self):
        return self

    def open(self, req, timeout=None):
        self.calls.append({"url": req.full_url, "method": req.get_method(), "bytes": len(req.data or b"")})
        return FakeResp(self.replies.pop(0))


# The "model": a hand-written solution to the txn-report task, in the dispatcher's output contract.
CANNED = '''=== FILE: txncli/__init__.py ===
"""Per-category transaction totals."""
=== END FILE ===
=== FILE: txncli/report.py ===
import csv
from decimal import Decimal


def load(path):
    seen, rows = set(), []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            rows.append(row)
    return rows


def totals(rows):
    out = {}
    for r in rows:
        out[r["category"]] = out.get(r["category"], Decimal("0")) + Decimal(r["amount"])
    return out


def render(totals_by_category):
    return "".join(f"{c}: {totals_by_category[c]:.2f}\\n" for c in sorted(totals_by_category))
=== END FILE ===
=== FILE: txncli/__main__.py ===
import argparse

from txncli.report import load, render, totals


def main():
    ap = argparse.ArgumentParser(prog="txncli")
    ap.add_argument("csv")
    ap.add_argument("-o", "--output", required=True)
    a = ap.parse_args()
    text = render(totals(load(a.csv)))
    with open(a.output, "w", encoding="utf-8") as fh:
        fh.write(text)


main()
=== END FILE ===
=== FILE: tests/test_txncli.py ===
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from txncli.report import load, render, totals


class T(unittest.TestCase):
    def csv(self, text):
        d = tempfile.mkdtemp()
        p = Path(d) / "t.csv"
        p.write_text(text)
        return p

    def test_dedupe_drops_repeated_ids(self):
        p = self.csv("id,category,amount\\nt1,food,1.00\\nt1,food,1.00\\nt2,food,2.00\\n")
        self.assertEqual(len(load(p)), 2)

    def test_totals_per_category(self):
        p = self.csv("id,category,amount\\nt1,food,1.10\\nt2,food,2.20\\nt3,office,5.00\\n")
        self.assertEqual(totals(load(p)), {"food": Decimal("3.30"), "office": Decimal("5.00")})
        self.assertEqual(render(totals(load(p))), "food: 3.30\\noffice: 5.00\\n")


if __name__ == "__main__":
    unittest.main()
=== END FILE ===
Wrote txncli and tests.
'''


def reply(content, model, usage):
    return {"id": "gen-rehearsal", "model": model, "provider": "xAI",
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}], "usage": usage}


def usage(pt, ct, rt, cost):
    return {"prompt_tokens": pt, "completion_tokens": ct, "cost": cost, "completion_tokens_details": {"reasoning_tokens": rt}}


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def say(msg=""):
    print(msg, flush=True)


def run(cmd, **kw):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, **kw)
    return p.returncode, (p.stdout + p.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=None, help="keep state here (default: a temp dir)")
    a = ap.parse_args()
    if os.environ.get("OPENROUTER_API_KEY"):
        raise SystemExit("refusing: OPENROUTER_API_KEY is set. Run the rehearsal with `env -u OPENROUTER_API_KEY`.")
    work = (a.work or Path(tempfile.mkdtemp(prefix="holdshort-rehearsal-"))).resolve()
    work.mkdir(parents=True, exist_ok=True)
    os.environ["OPENROUTER_API_KEY"] = DUMMY            # in this process only; never the real key
    say(f"work dir: {work}")
    results = {}

    # ---- 0. sandbox
    has_grader = (GROK / "sandbox_grade.py").exists()   # #187 alone has no grader (it arrives with #188)
    if has_grader:
        SG = load("rh_sandbox", "sandbox_grade.py")
        ok, why = SG.sandbox_status()
        say(f"[0] bubblewrap sandbox: {'ready' if ok else 'NOT READY: ' + why}")
    else:
        ok = True
        say("[0] no sandbox_grade.py in this checkout (#187 without #188): sandbox steps [0] and [7] skipped")
    results["sandbox"] = ok

    # ---- 1. brief + fixture
    mk = importlib.util.spec_from_file_location("rh_mkbrief", HERE / "make_txn_brief.py")
    MK = importlib.util.module_from_spec(mk)
    mk.loader.exec_module(MK)
    ws = work / "txn-workspace"
    bp = work / "brief.json"
    MK.write(ws, bp)
    say(f"[1] brief written ({bp.name}) and fixture (12 rows, 2 duplicate ids)")

    # ---- 2. run policy through the real generator, with live-shaped prices and a synthetic calibration
    OR = load("rh_openrouter", "openrouter.py")
    OR._get_json = fake_get_json
    RP = load("rh_run_policy", "openrouter_run_policy.py")
    RP.OR._get_json = fake_get_json
    cal = work / "calibration-SYNTHETIC"
    cal.mkdir(exist_ok=True)
    rule = {"category": "general-coding", "coding-min-pass": 5, "validity-days": 30, "reasoning": {"effort": "low"}}
    pins = {n: (sha(GROK / n) if (GROK / n).exists() else "0" * 64) for n in RP.EXECUTION_PATH}   # a file only #188 brings: placeholder, as in #187's own test
    (cal / "protocol.json").write_text(json.dumps({"pass-rule": rule, "execution-path-sha256": pins}))
    import datetime
    finished = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    models = {m: {"status": "smoke-qualified", "label": "smoke-qualified", "passed": 66, "total": 66, "by-category": {},
                  "repeat-matching": 12, "repeat-total": 12, "reported-models": [m], "identity-ok": True, "tokens": 1,
                  "cost-usd": 0.0, "headroom": {"passed": True, "prompt-tokens": 22000, "completion-tokens": 500}}
              for m in LIVE}
    (cal / "results.json").write_text(json.dumps({"protocol-sha256": sha(cal / "protocol.json"), "execution-path-sha256": pins,
                                                  "finished-at": finished, "models": models, "SYNTHETIC": "rehearsal only"}))
    # v9 / BT4: real mode keeps ONE spend ledger and ONE replay ledger per user in <home>/.local/state/holdshort/grok.
    # The offline rehearsal points that at a private root inside the work dir (TEST_STATE_ROOT, set in-process only)
    # in every module instance it loads, so it never touches the real user's state.
    state_root = work / "user-state"
    state_root.mkdir(exist_ok=True)
    for mod in (OR, RP.OR):
        mod.TEST_STATE_ROOT = state_root
    spend = OR.ensure_state_dir() / OR.SPEND_LEDGER_NAME
    reqlog = spend.parent / OR.REQUEST_LOG_NAME
    say(f"[2a] per-user ledger directory (test root): {OR.state_dir().relative_to(work)}, mode {oct(os.stat(OR.state_dir()).st_mode & 0o777)}")
    args = SimpleNamespace(calibration=cal, spend_ledger=spend, workspace=[ws], tasks=["txn-report"], excluded=[],
                           actor="rehearsal", granted="REHEARSAL ONLY: no paid call authorized", provenance="offline rehearsal",
                           per_task_cap=0.50, calls_limit=3,
                           # Gate 5 (GPT round 2): the operator names the lead that would work direct; REHEARSAL VALUES, the owner chooses real ones
                           lead_model="claude-sonnet-5-5", lead_input_per_mtok=2.0, lead_output_per_mtok=10.0, direct_max_tokens=20000)
    doc = RP.build(args)
    pp = work / "policy.json"
    pp.write_text(json.dumps(doc, indent=2))
    say(f"[2] run policy built by openrouter_run_policy.build(): FAKE={doc['FAKE']}, stop-at ${doc['allowances']['stop-at-usd']}, "
        f"cash remaining ${doc['allowances']['cash-remaining-usd']}")
    for m, pr in doc["prices"].items():
        if isinstance(pr, dict) and "listed-input-per-mtok" in pr:
            say(f"      bound price {m}: ${pr['input-per-mtok']}/${pr['output-per-mtok']} per MTok "
                f"(listed ${pr['listed-input-per-mtok']}/${pr['listed-output-per-mtok']}; the dearest of listed, xAI endpoint and conditional tier is the bound on a head with F1)")
        elif isinstance(pr, dict) and "input-per-mtok" in pr:
            say(f"      lead price {m}: ${pr['input-per-mtok']}/${pr['output-per-mtok']} per MTok (operator-supplied)")

    # ---- 3. route
    dp = work / "decision.json"
    rc, out = run([sys.executable, str(GROK / "route.py"), "--policy", str(pp), "--brief", str(bp), "--decision-out", str(dp)])
    say(f"[3] route.py rc={rc}")
    for line in out.splitlines():
        if line.startswith(("Route:", "Profile:", "Reservations:", "Decision:", "FirstFailingGate", "  openrouter")):
            say("      " + line)
    assert rc == 0, out
    dec = json.loads(dp.read_text())
    results["route"] = {"profile": dec["profile"], "bound-usd": dec["all-in-bound-usd"]}

    # ---- 4. smoke step (a) against the patched transport
    SM = importlib.util.spec_from_file_location("rh_smoke", HERE / "smoke_one_call.py")
    S = importlib.util.module_from_spec(SM)
    SM.loader.exec_module(S)
    pf = work / "price-4.20.json"
    pf.write_text(json.dumps({"input-per-mtok": doc["prices"]["x-ai/grok-4.20"]["input-per-mtok"],
                              "output-per-mtok": doc["prices"]["x-ai/grok-4.20"]["output-per-mtok"]}))
    S.OR.TEST_STATE_ROOT = state_root
    S.OR.OPENER_FACTORY = Transport([reply("OK", "x-ai/grok-4.20", usage(15, 90, 80, 0.0005))]).factory
    S.OR.key_status = lambda: {"limit": 25, "limit_remaining": 24.9, "usage": 0.1}  # no GET /key in the rehearsal
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_dry = S.main(["--out", str(work / "smoke"), "--prices-file", str(pf)])
        rc_go = S.main(["--out", str(work / "smoke"), "--prices-file", str(pf), "--go"])
    plan_line = next(l for l in buf.getvalue().splitlines() if l.startswith("plan:"))
    say(f"[4] smoke_one_call.py: dry run rc={rc_dry} (no request), --go rc={rc_go}; {plan_line}")
    results["smoke"] = {"dry-rc": rc_dry, "go-rc": rc_go, "plan": plan_line}

    KU = importlib.util.spec_from_file_location("rh_keyusage", HERE / "key_usage.py")
    K = importlib.util.module_from_spec(KU)
    KU.loader.exec_module(K)
    K.OR.key_status = lambda: {"limit": 25, "limit_remaining": 24.9, "usage": 0.1, "usage_daily": 0.1, "label": "SHOULD-NOT-APPEAR"}
    snap = K.snapshot()
    assert set(snap) == {"limit-usd", "limit-remaining-usd", "usage-usd", "usage-daily-usd", "taken-at"}, snap
    say(f"[4b] key_usage.py snapshot keeps numbers only: {sorted(snap)}")

    SC = importlib.util.spec_from_file_location("rh_summ", HERE / "summarize_calibration.py")
    SUM = importlib.util.module_from_spec(SC)
    SC.loader.exec_module(SUM)
    fake = {"protocol-sha256": "p", "models": {"m": {"label": "not-qualified", "passed": 1, "total": 2, "reasons": ["r"],
            "attempts": [{"task": "t1", "outcome": "model-failure", "detail": "HIDDEN-ASSERTION-TEXT expected 42", "reply-sha256": "x"}],
            "repeats": [], "headroom": {"passed": True, "want": "HIDDEN-WANT", "got": "HIDDEN-GOT", "prompt-tokens": 5}}}}
    summ = json.dumps(SUM.summarize(fake, b"x"))
    assert "HIDDEN" not in summ and "t1" in summ, summ
    say("[4c] summarize_calibration.py drops detail/want/got (checked with planted marker strings)")

    # first use of the per-user state directory (the check that found the 0755 problem on #188 at 70c6ba3). On a fresh root,
    # the calibration's own order (spend_ledger_problem, then reserve/settle) and chat()'s order (reserve first) must leave
    # the directory 0700 and acceptable to dispatch / the run-policy generator. A READER first (spent_usd on a fresh root)
    # is reported, not asserted: no real flow does it, but locked() would still create the directory with the default mode.
    def first_use(label, touch):
        root = work / ("firstuse-" + label)
        root.mkdir(exist_ok=True)
        m = load("rh_firstuse_" + label, "openrouter.py")
        m.TEST_STATE_ROOT = root
        touch(m)
        d = m.state_dir()
        return oct(os.stat(d).st_mode & 0o777), m.spend_ledger_problem()[1] is None

    def calib_order(m):
        m.spend_ledger_problem(None)
        cid = m.reserve(m.spend_ledger_path(), 1000, 4.5, {})
        m.settle(m.spend_ledger_path(), cid, 500, {})

    def chat_order(m):
        cid = m.reserve(m.spend_ledger_path(), 1000, 4.5, {})
        m.settle(m.spend_ledger_path(), cid, 500, {})

    ca, cb, cr = first_use("calib", calib_order), first_use("chat", chat_order), first_use("reader", lambda m: m.spent_usd(m.spend_ledger_path()))
    say(f"[4d] first use of a fresh per-user state dir: calibration order {ca[0]}, accepted={ca[1]}; chat() first {cb[0]}, accepted={cb[1]}; "
        f"a ledger reader first {cr[0]}, accepted={cr[1]} (reported only)")
    assert ca == ("0o700", True) and cb == ("0o700", True), (ca, cb)
    other = work / "other-spend.jsonl"
    m2 = load("rh_otherpath", "openrouter.py")
    m2.TEST_STATE_ROOT = work / "firstuse-other"
    try:
        m2.reserve(other, 1000, 4.5, {})
        refused = False
    except m2.LedgerError:
        refused = True
    say(f"     reserve() on another path refused: {refused}; state dir created by that refusal: {m2.state_dir().exists()}")
    if has_grader:   # reserve()/settle() refusing another ledger path arrived with #188's calibration port (5219f8d); #187 alone lacks it
        assert refused and not m2.state_dir().exists()
    else:
        say("     (not asserted: #187 alone does not make reserve() refuse another path; #188 does)")

    # ---- 5. dispatch --real-openrouter (patched transport, patched live price check), like test_grok_review_fixes
    D = load("rh_dispatch", "dispatch.py")
    DOR = D._load("grok_openrouter", "openrouter.py")
    DOR._get_json = fake_get_json
    DOR.TEST_STATE_ROOT = state_root
    rt = D._load("grok_route", "route.py")
    tr = Transport([reply(CANNED, dec["profile-model"], usage(788, 7787, 6544, 0.0204))])
    DOR.OPENER_FACTORY = tr.factory

    def fake_supervise(cmd, task_id, state, timeout=30):   # the child in-process, so the patched transport is used
        try:
            return D.main(cmd[2:])
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2
    rt.supervise = fake_supervise
    state = work / "state"
    argv = ["--real-openrouter", "--base-url", BASE, "--brief", str(bp), "--policy", str(pp), "--decision", str(dp),
            "--state-dir", str(state)]   # no --ledger / --spend-ledger / --request-log: real mode uses the per-user files
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_d = D.main(argv)
        first = buf.getvalue()
    say(f"[5] dispatch.py --real-openrouter rc={rc_d}, transport saw {len(tr.calls)} request(s) to {sorted({c['url'] for c in tr.calls})}")
    for line in first.splitlines():
        say("      " + line)
    assert rc_d == 0 and len(tr.calls) == 1
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_replay = D.main(argv)
    say(f"    replay of the same decision: rc={rc_replay}; {buf.getvalue().splitlines()[0]}; requests still {len(tr.calls)}")
    os.environ.pop("OPENROUTER_API_KEY")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_nokey = D.main(argv)
    os.environ["OPENROUTER_API_KEY"] = DUMMY
    say(f"    no key in the environment: rc={rc_nokey}; {buf.getvalue().splitlines()[0]}; requests still {len(tr.calls)}")
    results["dispatch"] = {"rc": rc_d, "replay-rc": rc_replay, "nokey-rc": rc_nokey, "requests": len(tr.calls),
                           "ledger-spent-usd": DOR.spent_usd(spend)}
    say(f"    spend ledger (shared by the smoke call and the dispatch) total ${DOR.spent_usd(spend):.6f}; entries {len(DOR.read_ledger(spend))}")

    # ---- 6. apply files
    reply_path = state / "response-content.txt"
    rc_a, out_a = run([sys.executable, str(GROK / "apply_files.py"), "--brief", str(bp), "--reply", str(reply_path)])
    say(f"[6] apply_files.py rc={rc_a}: " + "; ".join(out_a.split("\n")[:-1]))

    # ---- 7. acceptance checks, sandboxed
    if has_grader:
        rc_c, out_c = run([sys.executable, str(GROK / "run_checks.py"), "--brief", str(bp), "--state-dir", str(work / "state-checks")])
    else:
        rc_c, out_c = 0, "check 1: SKIPPED (no grader in this checkout)\ncheck 2: SKIPPED (no grader in this checkout)"
    say(f"[7] run_checks.py rc={rc_c}" + ("" if has_grader else " (skipped: no sandbox in this checkout)"))
    for line in out_c.splitlines():
        if line.startswith("check "):
            say("      " + line.replace(str(work), "<work>"))
    report = ws / "report.txt"
    if has_grader:
        say("      report.txt: " + (repr(report.read_text()) if report.exists() else "MISSING"))
    results["apply-rc"], results["checks-rc"] = rc_a, rc_c

    # ---- 8. hygiene: the key never reaches a file or the output; logs carry the redaction marker
    leaks = [str(p.relative_to(work)) for p in work.rglob("*") if p.is_file() and DUMMY.encode() in p.read_bytes()]
    log_text = reqlog.read_text()
    say(f"[8] dummy key found in files: {leaks or 'none'}; request log Authorization marker: "
        f"{'[REDACTED] only' if 'Bearer [REDACTED]' in log_text and 'Bearer ' + DUMMY not in log_text else 'PROBLEM'}")
    results["leaks"] = leaks
    good = (ok and rc_d == 0 and rc_replay == 3 and rc_nokey == 3 and rc_a == 0 and rc_c == 0 and not leaks
            and rc_dry == 0 and rc_go == 0)
    say(f"\nREHEARSAL {'PASS' if good else 'FAIL'}")
    (work / "rehearsal-summary.json").write_text(json.dumps(results, indent=2))
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
