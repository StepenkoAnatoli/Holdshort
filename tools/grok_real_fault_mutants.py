"""Remove-the-act, keep-the-marker mutants for every fault #187's real-mode tests inject (the coordinator on #185 round
19): each row names a fault's act in tools/test_grok_review_fixes.py and replaces it with a no-op (or a delegation to the
real function) that still fires the fault's marker. Every row must turn its tests red; a green row is a fault whose
tests do not witness it. Exit 0 when all are red.

Red means an assertion failed, nothing else (#185 round 20, F5): each run loads exactly the named tests (an unmatched id
is INVALID), must run that many with none skipped, and must end in at least one AssertionError and no other error; an
import or syntax error, a timeout, a skip or an exception other than an assertion is INVALID, never red. The unmutated
file is run the same way first and must pass every named test.

Not rows, by design: the fake provider replies (Recorder, _http, _raw200) are the inputs under test, not faults (a
real call would be a paid request); the os.fsync, os.open and os.replace spies in B1, C3 and Coord27 F3 observe and
change nothing. No test in Coord26 to Coord31 pauses.

    python3 tools/grok_real_fault_mutants.py

Writes tools/test_grok_review_fixes_mutant.py while it runs and removes it."""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "test_grok_review_fixes.py")
MUT = os.path.join(ROOT, "tools", "test_grok_review_fixes_mutant.py")
C = "Coord26_RealOutcomes", "Coord28_RealCompletionPointOfEe48513", "Coord29_RecheckAndSpendLockOf2a5f51f", \
    "Coord30_ConsumedIdentityOfE7a606e", "Coord31_EvidenceBoundOf8a8320f"


def I(n):  # noqa: E743 - an indent of n spaces
    return " " * n


ROWS = [  # id, class, method holding the act, tests to run, act, mutant (marker kept)
 ("A1 budget refusal", C[0], "test_a_child_that_refuses_before_any_request_closes_and_releases",
  ["test_a_child_that_refuses_before_any_request_closes_and_releases"],
  'self._raising(\n                "budget refusal", lambda: OR.BudgetError("worst case over the allowance"))',
  '(lambda real: lambda *a, **k: (self.fire("budget refusal"), real(*a, **k))[1])(OR.reserve)'),
 ("A2 recheck refusal", C[0], "test_a_child_that_refuses_before_any_request_closes_and_releases",
  ["test_a_child_that_refuses_before_any_request_closes_and_releases"],
  'self._raising(\n                "recheck refusal", lambda: OR.RecheckRefused("Gate 3 failed at the real time; nothing sent"))',
  '(lambda real: lambda *a, **k: (self.fire("recheck refusal"), real(*a, **k))[1])(OR.chat)'),
 ("A3 publication failure", C[0], "test_a_publication_failure_is_resolved_never_repaired",
  ["test_a_publication_failure_is_resolved_never_repaired"],
  'setattr(D, "_publish_bundle", unpublished)',
  'setattr(D, "_publish_bundle", (lambda real: lambda *a, **k: (self.fire("publication failure"), real(*a, **k))[1])(D._publish_bundle))'),
 ("A4 settlement failure", C[0], "test_a_failed_settlement_is_resolved_never_repaired",
  ["test_a_failed_settlement_is_resolved_never_repaired"],
  'self._raising(\n                    "settlement failure", lambda: OSError(28, "No space left on device"))',
  '(lambda real: lambda *a, **k: (self.fire("settlement failure"), real(*a, **k))[1])(OR.settle)'),
 ("A5 no signal", C[0], "test_the_parent_records_only_after_the_childs_completion_signal",
  ["test_the_parent_records_only_after_the_childs_completion_signal"],
  'self.fire("no signal")\n' + I(20) + 'raise OSError(28, "No space left on device")', 'self.fire("no signal")'),
 ("B1 final flush", C[1], "test_f4_a_failed_flush_after_the_signal_does_not_undo_it",
  ["test_f4_a_failed_flush_after_the_signal_does_not_undo_it"],
  'self.fire("final flush")\n' + I(20) + 'raise OSError(5, "flush failed")', 'self.fire("final flush")'),
 ("B2 altered signal", C[1], "_signal", ["test_f4_a_torn_or_ambiguous_signal_is_no_completion_point_for_either"],
  "done = real(path, make(Path(path).parent, data))", "done = real(path, data)"),
 ("B3 outcome flush (f6)", C[1], "test_f6_a_committed_outcome_whose_flush_failed_is_reported_as_recorded",
  ["test_f6_a_committed_outcome_whose_flush_failed_is_reported_as_recorded"],
  'self.fire("outcome flush")\n' + I(20) + 'raise OSError(5, "flush failed")', 'self.fire("outcome flush")'),
 ("B4 outcome flush (helper)", C[1], "_flush_fails",
  ["test_f2_a_committed_outcome_reports_the_ledgers_job_verdict", "test_f2_an_unreadable_pair_after_the_failure_is_not_known"],
  'self.fire("outcome flush")\n' + I(16) + 'raise OSError(5, "flush failed")', 'self.fire("outcome flush")'),
 ("B5 allowance spent", C[1], "test_f2_a_committed_outcome_reports_the_ledgers_job_verdict",
  ["test_f2_a_committed_outcome_reports_the_ledgers_job_verdict"],
  'self.fire("allowance spent")\n' + I(20) + 'return f"task {task} has used its repair allowance"', 'self.fire("allowance spent")'),
 ("B6 unreadable pair", C[1], "test_f2_an_unreadable_pair_after_the_failure_is_not_known",
  ["test_f2_an_unreadable_pair_after_the_failure_is_not_known"],
  "D._ledger_state = unreadable", "D._ledger_state = (lambda real: lambda *a, **k: (unreadable(), real(*a, **k))[1])(D._ledger_state)"),
 ("B7 no space", C[1], "test_f6_an_outcome_never_written_stays_unknown", ["test_f6_an_outcome_never_written_stays_unknown"],
  'self.fire("no space")\n' + I(20) + 'raise OSError(28, "no space")', 'self.fire("no space")'),
 ("B8 nonce changed", C[1], "test_round14_a_malformed_nonce_after_a_paid_send_is_reported_not_raised",
  ["test_round14_a_malformed_nonce_after_a_paid_send_is_reported_not_raised"],
  'a.write_text(json.dumps(doc))\n' + I(24) + 'self.fire("nonce changed")', 'self.fire("nonce changed")'),
 ("C1 malformed lifetime", C[2], "test_a_malformed_authorization_at_the_recheck_is_refused_before_sending",
  ["test_a_malformed_authorization_at_the_recheck_is_refused_before_sending"],
  'setattr(out[-1], field, bad)\n' + I(24) + 'self.fire("lifetime")', 'self.fire("lifetime")'),
 ("C2 bad lock file", C[2], "test_a_fifo_a_link_or_a_shared_file_at_the_lock_is_refused_promptly",
  ["test_a_fifo_a_link_or_a_shared_file_at_the_lock_is_refused_promptly"], "                make(lock)\n", "                pass\n"),
 ("C3 rotated lock", C[2], "test_a_lock_file_replaced_before_the_flock_is_locked_again_by_its_name",
  ["test_a_lock_file_replaced_before_the_flock_is_locked_again_by_its_name"], "os.replace(tmp, lock)", "pass"),
 ("D1 swapped auth.json", C[3], "_swap_after_consumption",
  ["test_p1_a_refusal_after_consumption_closes_the_consumed_authorization", "test_p1_the_recheck_uses_the_consumed_authorizations_lifetime"],
  'Path(auth_path).write_text(json.dumps(doc))\n' + I(16) + 'self.fire("swap")', 'self.fire("swap")'),
 ("D2 budget refusal (p1)", C[3], "test_p1_a_refusal_after_consumption_closes_the_consumed_authorization",
  ["test_p1_a_refusal_after_consumption_closes_the_consumed_authorization"],
  'self.fire("budget refusal")\n' + I(16) + 'raise OR.BudgetError("over the allowance (test)")',
  'self.fire("budget refusal")\n' + I(16) + 'return real_chat(*a, **k)'),
 ("D3 nested auth.json", C[3], "test_p2_a_swapped_file_nested_past_the_decoder_is_no_traceback",
  ["test_p2_a_swapped_file_nested_past_the_decoder_is_no_traceback"],
  'Path(auth_path).write_text("[" * 100000 + "]" * 100000)\n' + I(16) + 'self.fire("nested")', 'self.fire("nested")'),
 ("D4 budget refusal (p2)", C[3], "test_p2_a_swapped_file_nested_past_the_decoder_is_no_traceback",
  ["test_p2_a_swapped_file_nested_past_the_decoder_is_no_traceback"],
  'self.fire("budget refusal")\n' + I(16) + 'raise OR.BudgetError("over the allowance (test)")',
  'self.fire("budget refusal")\n' + I(16) + 'return real_chat(*a, **k)'),
 ("E1 misfiled record", C[4], "test_p1_another_dispatchs_genuine_record_is_not_this_ones",
  ["test_p1_another_dispatchs_genuine_record_is_not_this_ones"], "D._write_private(auth_path.parent / n, data)", "pass"),
]


def span(text, cls, name):
    c = text.index(f"class {cls}(")
    nxt = re.compile(r"\n(class |if __name__)").search(text, c + 1)
    cend = nxt.start() if nxt else len(text)
    m = text.index(f"    def {name}(", c, cend)
    e = re.compile(r"\n    def |\n\n\n").search(text, m + 10)
    return m, min(e.start() if e else cend, cend)


RUNNER = r"""
import importlib.util, json, sys, unittest
path, ids = sys.argv[1], sys.argv[2:]
out = {"unmatched": [], "run": 0, "skipped": 0, "failures": [], "errors": []}
try:
    spec = importlib.util.spec_from_file_location("mutant_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.argv = [path]
    spec.loader.exec_module(module)
except BaseException as exc:
    out["errors"].append(["<import>", type(exc).__name__])
    print("RESULT " + json.dumps(out)); sys.exit(0)
suite = unittest.TestSuite()
for tid in ids:
    try:
        loaded = unittest.defaultTestLoader.loadTestsFromName(tid, module)
    except Exception:
        out["unmatched"].append(tid)
        continue
    flat = list(loaded) if isinstance(loaded, unittest.TestSuite) else [loaded]
    if any(type(t).__name__ == "_FailedTest" for t in flat):  # the loader's stand-in for a name it did not find
        out["unmatched"].append(tid)
        continue
    suite.addTest(loaded)
result = unittest.TestResult()
suite.run(result)
out["run"], out["skipped"] = result.testsRun, len(result.skipped)
out["failures"] = [[t.id(), "AssertionError"] for t, _ in result.failures]
out["errors"] = [[t.id(), tb.strip().splitlines()[-1][:120]] for t, tb in result.errors]
print("RESULT " + json.dumps(out))
"""


def run(path, cls, tests):
    """The named tests' result, or None and why it is no valid run."""
    import json
    ids = [f"{cls}.{t}" for t in tests]
    try:
        r = subprocess.run([sys.executable, "-c", RUNNER, path, *ids], cwd=ROOT, capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}, timeout=900)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")]
    if not lines:
        return None, f"no result (exit {r.returncode}): {r.stderr.strip().splitlines()[-1:] or ''}"
    res = json.loads(lines[-1][7:])
    if res["unmatched"]:
        return None, f"unmatched ids {res['unmatched']}"
    if res["run"] != len(ids) or res["skipped"]:
        return None, f"ran {res['run']} of {len(ids)}, {res['skipped']} skipped"
    if res["errors"]:
        return None, f"errors, not assertions: {res['errors']}"
    return res, None


src = open(SRC).read()
bad = 0
for rid, cls, where, tests, act, mutant in ROWS:
    base, why = run(SRC, cls, tests)
    if why or base["failures"]:
        print(f"INVALID {rid}: the unmutated tests do not pass cleanly ({why or base['failures']})")
        bad += 1
        continue
    a, b = span(src, cls, where)
    body = src[a:b]
    if body.count(act) != 1:
        print(f"INVALID {rid}: act not found once ({body.count(act)})")
        bad += 1
        continue
    body = body.replace(act, mutant)
    if "real_chat" in mutant:  # the stub replaced OR.chat: keep the real one to delegate to
        body = body.replace("            OR.chat = chat", "            real_chat = OR.chat\n            OR.chat = chat", 1)
    open(MUT, "w").write(src[:a] + body + src[b:])
    res, why = run(MUT, cls, tests)
    if why:
        print(f"INVALID {rid}: {why}")
        bad += 1
    elif not res["failures"]:
        print(f"GREEN   {rid}: every named test passed with the act removed")
        bad += 1
    else:
        print(f"RED     {rid}: {len(res['failures'])} assertion failure(s) in {len(tests)} test(s)")
if os.path.exists(MUT):
    os.unlink(MUT)
print(f"{len(ROWS)} rows: " + ("all red" if not bad else f"{bad} not red"))
sys.exit(1 if bad else 0)
