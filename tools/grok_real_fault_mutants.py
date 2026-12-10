"""Remove-the-act, keep-the-marker mutants for every fault #187's real-mode tests inject (the coordinator on #185 round
19): each row names a fault's act in tools/test_grok_review_fixes.py and replaces it with a no-op (or a delegation to the
real function) that still fires the fault's marker. Every row must turn its tests red; a green row is a fault whose
tests do not witness it. Exit 0 when all are red.

Red means an assertion failed, nothing else (#185 round 20, F5): each run loads exactly the named tests (an unmatched id
is INVALID), must run that many with none skipped, and must end in at least one AssertionError and no other error; an
import or syntax error, a timeout, a skip or an exception other than an assertion is INVALID, never red. A row naming
its own case (a subtest description) must fail that case; a row naming a case its tests do not have is INVALID, and so
is a mutant whose cases differ from the baseline run's. A case is keyed under the stack of open subtests, outermost
first, as #185's runner keys it (059a16e), each level the chain of test-file lines that called subTest() and its raw
message and own params in a structured encoding (a JSON list, never the display description, which two different
params can share); a parent with no record of its own is judged by the rows under it. A message or param value counts
only when its repr is canonical (literal types throughout, read back by ast.literal_eval as an equal value of the same
type); any other makes its case an error, never a key. Mutants keep every
line number (a shorter replacement is padded), so the call sites are the baseline's. The unmutated file is run the same
way first and must pass every named test.

Fake provider replies that model a failure (#185 round 20, F1: a lost, truncated, malformed, misframed or erroring
reply) are rows too, generated from the tests' own tables (Coord26 BLOCKING; Coord27 F1, F2 and F7): each mutant
replaces the faulty reply with an ordinary valid one, never a real call, and each test asserts what the fake actually
emitted (its status, bytes, headers, a cut body or a raised error). Valid replies used only as the input under test
(TERMINAL, the controls) are not faults. The os.fsync, os.open and os.replace spies in B1, C3 and Coord27 F3 observe
and change nothing. No test in Coord26 to Coord31 pauses.

    python3 tools/grok_real_fault_mutants.py [row id prefix ...]

Writes tools/test_grok_review_fixes_mutant.py while it runs and removes it."""
import json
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
  '(lambda real: lambda *a, **k: (self.fire("budget refusal"), real(*a, **k))[1])(OR.reserve)', "budget refusal"),
 ("A2 recheck refusal", C[0], "test_a_child_that_refuses_before_any_request_closes_and_releases",
  ["test_a_child_that_refuses_before_any_request_closes_and_releases"],
  'self._raising(\n                "recheck refusal", lambda: OR.RecheckRefused("Gate 3 failed at the real time; nothing sent"))',
  '(lambda real: lambda *a, **k: (self.fire("recheck refusal"), real(*a, **k))[1])(OR.chat)', "recheck refusal"),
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


def reply_rows():
    """One row per faulty provider reply in the tests' tables: the act is the faulty reply's source, the mutant an
    ordinary valid reply of the same shape."""
    import ast
    text = open(SRC, encoding="utf-8").read()
    tree = ast.parse(text)
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    rows = []
    blocking = next(a for a in classes[C[0]].body if isinstance(a, ast.Assign) and getattr(a.targets[0], "id", None) == "BLOCKING")
    for elt in blocking.value.elts:
        rows.append((f"R {elt.elts[0].value}", C[0], None, ["test_an_ambiguous_real_reply_records_nothing_and_blocks_the_task"],
                     ast.get_source_segment(text, elt.elts[1]), "lambda s: Recorder(payload=reply())", elt.elts[0].value))
    methods = {f.name: f for f in classes["Coord27_RealGapsOfBd4bff0"].body if isinstance(f, ast.FunctionDef)}
    for method, valid in (("test_f1_a_message_with_an_error_or_another_role_blocks", '{"role": "assistant", "content": "x"}'),
                          # valid, and not the control's bytes: the precondition raw != good still holds, so the
                          # outcome assertions decide
                          ("test_f2_nan_or_a_duplicate_member_in_the_reply_blocks",
                           """good.replace(b'"content": "x"', b'"content": "y"')"""),
                          ("test_f7_conflicting_framing_blocks", '(("Content-Length", n),)')):
        loop = next(n for n in ast.walk(methods[method]) if isinstance(n, ast.For))
        for elt in loop.iter.elts:
            rows.append((f"R {elt.elts[0].value}", "Coord27_RealGapsOfBd4bff0", method, [method],
                         ast.get_source_segment(text, elt.elts[1]), valid, elt.elts[0].value))
    return rows


def span(text, cls, name):
    c = re.compile(rf"\nclass {cls}[(:]").search(text).start() + 1
    nxt = re.compile(r"\n(class |if __name__)").search(text, c + 1)
    cend = nxt.start() if nxt else len(text)
    if name is None:  # the whole class (a table at class level)
        return c, cend
    m = text.index(f"    def {name}(", c, cend)
    e = re.compile(r"\n    def |\n\n\n").search(text, m + 10)
    return m, min(e.start() if e else cend, cend)


RUNNER = r"""
import ast, contextlib, importlib.util, json, sys, unittest
path, ids = sys.argv[1], sys.argv[2:]
_LITERALS = (str, bytes, int, float, bool, type(None), tuple, list, dict)


def _canonical(v):
    # a value whose repr names it alone: literal types all the way down, and repr read back as an equal value of the
    # same type; anything else (a class with its own __repr__, a float subclass, an id-bearing repr) could give two
    # different values one key, or one value two keys (the coordinator on 5d9c25a)
    if type(v) not in _LITERALS:
        return False
    if type(v) in (tuple, list) and not all(_canonical(x) for x in v):
        return False
    if type(v) is dict and not all(_canonical(k) and _canonical(x) for k, x in v.items()):
        return False
    try:
        back = ast.literal_eval(repr(v))
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return False
    return type(back) is type(v) and back == v
_orig_subtest = unittest.TestCase.subTest


def _subtest(self, *a, **k):
    # the call site is half of a case's identity (#185 round 23): the whole chain of lines in the test file that led
    # to this subTest() call, innermost first, so a helper shared by two tests or two rows never gives them one key
    # (#185 round 23, F2)
    frame, chain = sys._getframe(1), []
    while frame is not None and frame.f_code.co_filename == path:
        chain.append(frame.f_lineno)
        frame = frame.f_back
    # this subTest's own level of the key: its call chain, and its raw message and own params in a structured,
    # injective encoding (repr of the message; [name, repr(value)] pairs, sorted): never the display description,
    # where {'x': 1, 'y': 2} and {'x=1, y': 2} both show as "(x=1, y=2)" (#185 round 25, F2). A case is keyed
    # under the whole stack of open subtests, outermost first, as #185's runner keys it (059a16e)
    entry = [chain, None]
    cm = _orig_subtest(self, *a, **k)

    @contextlib.contextmanager
    def sited():
        stack = self.__dict__.setdefault("_sites", [])
        stack.append(entry)
        try:
            with cm:
                st = self._subtest
                own = st.params.maps[0] if hasattr(st.params, "maps") else dict(st.params)  # not the parent's params
                msg = st._message
                msg = None if msg is unittest.case._subtest_msg_sentinel else msg
                bad = [k for k, v in own.items() if not _canonical(v)] + (
                    ["<message>"] if msg is not None and not _canonical(msg) else [])
                if bad:  # no key for it: the case is an error, never merged with another
                    entry[1] = ["<not canonical>", sorted(map(str, bad))]
                    entry.append(bad)
                else:
                    entry[1] = [None if msg is None else repr(msg), sorted([str(k), repr(v)] for k, v in own.items())]
                yield
        finally:
            stack.pop()
    return sited()


unittest.TestCase.subTest = _subtest
out = {"unmatched": [], "run": 0, "skipped": 0, "failures": [], "errors": []}
try:
    # compiled from the source every time, never from a cached .pyc: two mutants of one size written within the same
    # second would otherwise share the cached bytecode of the first, and the second would test the wrong mutant
    import types
    module = types.ModuleType("mutant_under_test")
    module.__file__ = path
    sys.modules["mutant_under_test"] = module
    sys.argv = [path]
    with open(path, encoding="utf-8") as fh:
        exec(compile(fh.read(), path, "exec"), module.__dict__)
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
# every case keyed by its full unittest id and, for a subTest, its index within this invocation of the test (#185
# round 21, F4: a description alone can repeat); two subtests of one test with one description are a duplicate,
# reported, never merged
class Keyed(unittest.TestResult):

    def __init__(self):
        super().__init__()
        self.cases, self.index = [], {}

    def addSubTest(self, test, subtest, err):
        tid = test.id()
        stack = list(test.__dict__.get("_sites") or [])  # every open subtest, outermost first, this one last
        kind = "pass" if err is None else "fail" if issubclass(err[0], test.failureException) else "error"
        if any(len(level) > 2 for level in stack):
            kind = "error"  # a level whose message or params have no canonical repr
        key = json.dumps([tid, [level[:2] for level in stack]])  # structured: no separator a description could hold
        self.cases.append([key, subtest._subDescription(), kind])
        super().addSubTest(test, subtest, err)


result = Keyed()
suite.run(result)
out["run"], out["skipped"] = result.testsRun, len(result.skipped)
out["failures"] = [[t.id(), "AssertionError"] for t, _ in result.failures]
out["errors"] = [[t.id(), tb.strip().splitlines()[-1][:120]] for t, tb in result.errors]
out["cases"] = result.cases
seen = {}
for key, desc, kind in result.cases:
    seen[key] = seen.get(key, 0) + 1
out["duplicates"] = [[key, n] for key, n in seen.items() if n > 1]
out["errors"] += [[key, "an error in a subtest, or a message or params with no canonical repr"]
                  for key, _, kind in result.cases if kind == "error" and not any(e[0] == key for e in out["errors"])]
print("RESULT " + json.dumps(out))
"""


def run(path, cls, tests):
    """The named tests' result, or None and why it is no valid run."""
    import json
    ids = [f"{t[0]}.{t[1]}" if isinstance(t, tuple) else f"{cls}.{t}" for t in tests]
    try:
        r = subprocess.run([sys.executable, "-c", RUNNER, path, *ids], cwd=ROOT, capture_output=True, text=True,
                           env={**{k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"},
                                "PYTHONDONTWRITEBYTECODE": "1"}, timeout=900)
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
    if res["duplicates"]:
        return None, f"one key for two cases (one chain giving one description twice under one parent): {res['duplicates']}"
    return res, None


# the pauses and interleaves of the deadline tests (#185 round 20, F4): each mutant removes the pause and keeps its
# marker; the test's handshake (the hold entered, the call returned while held, the held wait returned on release)
# must then fail
G13, G15, G16 = "GPT13_ReviewOf849d164", "GPT15_ReviewOf30c998f", "GPT16_ReviewOf7587d98"
PAUSES = [
 ("P1 the late reply's clock jump", "LateByClock", "open",
  [(G13, "test_f3_a_reply_completing_after_the_deadline_is_a_timeout"),
   (G15, "test_n1_a_late_body_keeps_its_readable_billing_evidence")],
  "self.now += self.jump  # the reply completes long after the deadline, by the transport's clock", "pass"),
 ("P2 the blocking recheck", G15, "test_n2_a_blocking_recheck_is_bounded_and_the_reservation_released",
  [(G15, "test_n2_a_blocking_recheck_is_bounded_and_the_reservation_released")],
  "waited.append(release.wait(BLOCK_S))", "waited.append(True)"),
 ("P3 the slow reservation", G15, "test_n2_no_recheck_runs_once_the_deadline_has_passed",
  [(G15, "test_n2_no_recheck_runs_once_the_deadline_has_passed")], "time.sleep(0.4)", "pass"),
 ("P4 the held spend-ledger lock", G15, "test_n2_the_spend_ledger_lock_wait_is_bounded_by_the_deadline",
  [(G15, "test_n2_the_spend_ledger_lock_wait_is_bounded_by_the_deadline")],
  "fcntl.flock(lock, fcntl.LOCK_EX)  # the hold is taken before the call starts", "pass"),
 ("P5 the lock held during the release", G16,
  "test_r16_1_a_contended_release_is_bounded_and_names_the_charged_reservation",
  [(G16, "test_r16_1_a_contended_release_is_bounded_and_names_the_charged_reservation")],
  "real_flock(fd, fcntl.LOCK_EX)", "pass"),
 ("P6 the slow pre-send log write", G16, "test_r16_2_a_slow_pre_send_log_write_is_bounded",
  [(G16, "test_r16_2_a_slow_pre_send_log_write_is_bounded")],
  "waited.append(release.wait(BLOCK_S))", "waited.append(True)"),
]
ROWS = ROWS + reply_rows() + PAUSES
if sys.argv[1:]:  # only the rows whose id starts with one of the arguments
    ROWS = [r for r in ROWS if any(r[0].startswith(a) for a in sys.argv[1:])]
src = open(SRC).read()
bad = 0
for row in ROWS:
    rid, cls, where, tests, act, mutant = row[:6]
    expect = row[6] if len(row) > 6 else None  # the case the mutant must fail, by its subtest description
    base, why = run(SRC, cls, tests)
    if why or base["failures"]:
        print(f"INVALID {rid}: the unmutated tests do not pass cleanly ({why or base['failures']})")
        bad += 1
        continue
    if expect is not None and not any(expect in d for _, d, _ in base["cases"]):
        # a row naming a case its tests do not have tests nothing: a harness error, never a result
        print(f"INVALID {rid}: no case {expect!r} in its tests")
        bad += 1
        continue
    a, b = span(src, cls, where)
    body = src[a:b]
    if body.count(act) != 1:
        print(f"INVALID {rid}: act not found once ({body.count(act)})")
        bad += 1
        continue
    # every line keeps its number (#185 round 23): the mutant is padded to the act's line count, so the call sites
    # that key the cases are the baseline's
    if mutant.count("\n") > act.count("\n"):
        print(f"INVALID {rid}: the mutant has more lines than the act")
        bad += 1
        continue
    body = body.replace(act, mutant + "\n" * (act.count("\n") - mutant.count("\n")))
    if "real_chat" in mutant:  # the stub replaced OR.chat: keep the real one to delegate to, on the same line
        body = body.replace("            OR.chat = chat", "            real_chat = OR.chat; OR.chat = chat", 1)
    open(MUT, "w").write(src[:a] + body + src[b:])
    res, why = run(MUT, cls, tests)
    # a subtest is keyed by its index within the run, so the keys mean the same cases only when the mutant ran the
    # baseline's subtests, in order (#185 round 22, F3): otherwise the row is INVALID, never a result
    # the mutant's cases must be the baseline's (#185's rule): a key the baseline never had, or a baseline key with
    # neither its own record nor any record under it, is INVALID; a parent with no record of its own (unittest
    # gives none when a child failed) is judged by the rows under it
    if why:
        print(f"INVALID {rid}: {why}")
        bad += 1
        continue
    base_keys, mut_keys = {k for k, _, _ in base["cases"]}, {k for k, _, _ in res["cases"]}
    extra = sorted(mut_keys - base_keys)

    def under(child, parent):  # child is a case opened inside parent's subtest
        (ct, cs), (pt, ps) = json.loads(child), json.loads(parent)
        return ct == pt and len(cs) > len(ps) and cs[:len(ps)] == ps

    missing = sorted(k for k in base_keys - mut_keys if not any(under(m, k) for m in mut_keys))
    if extra or missing:
        print(f"INVALID {rid}: the mutant's cases are not the baseline's (extra {extra[:2]}, missing {missing[:2]})")
        bad += 1
    elif not res["failures"]:
        print(f"GREEN   {rid}: every named test passed with the act removed")
        bad += 1
    elif expect is not None and not any(expect in d for _, d, _ in res["cases"]):
        print(f"INVALID {rid}: the mutated run has no case {expect!r}")
        bad += 1
    elif expect is not None and not any(k == "fail" and expect in d for _, d, k in res["cases"]):
        print(f"GREEN   {rid}: its own case ({expect!r}) passed; only others failed")
        bad += 1
    else:
        print(f"RED     {rid}: {len(res['failures'])} assertion failure(s) in {len(tests)} test(s)")
if os.path.exists(MUT):
    os.unlink(MUT)
print(f"{len(ROWS)} rows: " + ("all red" if not bad else f"{bad} not red"))
sys.exit(1 if bad else 0)
