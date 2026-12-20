"""Remove-the-act, keep-the-marker mutants for every fault #187's real-mode tests inject (the coordinator on #185 round
19): each row names a fault's act in tools/test_grok_review_fixes.py and replaces it with a no-op (or a delegation to the
real function) that still fires the fault's marker. Every row must turn its tests red; a green row is a fault whose
tests do not witness it. Exit 0 when all are red.

Red means an assertion failed, nothing else (#185 round 20, F5): each run loads exactly the named tests (an unmatched id
is INVALID), must run that many with none skipped, and must end in at least one AssertionError and no other error; an
import or syntax error, a timeout, a skip or an exception other than an assertion is INVALID, never red. A row naming
its own case (a subtest message) resolves it to exactly one canonical case key in the baseline run, the case whose
innermost subtest message equals it, and that exact key must fail in the mutated run (GPT round 25 on #187, F4: a
display-text substring could let "case AB" failing stand for "case A"); no such case, or more than one, is INVALID, and
so is a mutant whose cases differ from the baseline run's. A case is keyed under the stack of open subtests, outermost
first, as #185's runner keys it (059a16e), each level the chain of test-file lines that called subTest() and its raw
message and own params, in #185's one format (tools/fault_mutants.py's case_level: " @" and canonical JSON {at, msg,
params}, literal-only scalars, nan and infinity refused); a parent with no record of its own is judged by the rows
under it. A message or param with no canonical form, or a call chain that does not reach the test method, makes its
case an error, never a key. Mutants keep every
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
 ("A4b settlement failure on a 429", C[0], "test_a_rate_limit_whose_settlement_failed_is_never_repaired",
  ["test_a_rate_limit_whose_settlement_failed_is_never_repaired"],
  'self._raising(\n            "settlement failure", lambda: OSError(28, "No space left on device"))',
  '(lambda real: lambda *a, **k: (self.fire("settlement failure"), real(*a, **k))[1])(OR.settle)'),
 ("A4c settlement failure after a cut-off reply", C[0], "test_a_failed_settlement_never_restores_the_repair_allowance",
  ["test_a_failed_settlement_never_restores_the_repair_allowance"],
  'OR.settle = self._raising("settlement failure", lambda: OSError(28, "No space left on device"))',
  'OR.settle = (lambda real: lambda *a, **k: (self.fire("settlement failure"), real(*a, **k))[1])(OR.settle)'),
 ("A8 an unmarked pair from before unsettled (GPT round 27, R27-F1)", C[0],
  "test_a_ledger_pair_from_before_the_unsettled_class_is_refused_in_real_mode",
  ["test_a_ledger_pair_from_before_the_unsettled_class_is_refused_in_real_mode"],
  'self.used.write_text("".join(ln + "\\n" for ln in old))  # no marker, as the old writer left the pair', "pass"),
 ("A9 a real pair shared with mock writers (GPT round 28, R28-F1)", C[0], "test_the_two_modes_never_write_to_one_pair",
  ["test_the_two_modes_never_write_to_one_pair"],
  'D._reserve(L, "b" * 64, "task-b", real=other)', 'D._reserve(L, "b" * 64, "task-b", real=real)'),
 ("A10 a mode refusal beside a reservation (break test of 60e2917, F1)", "BT29_BreakTestOf60e2917",
  "test_f1_a_mode_refusal_says_what_the_pair_holds", ["test_f1_a_mode_refusal_says_what_the_pair_holds"],
  'lambda: D._reserve(L, "b" * 64, "task-b", real=not real)', 'lambda: D._reserve(L, "b" * 64, "task-b", real=real)'),
 ("A11 a real dispatch on a mock pair (break test of 60e2917, R2)", "BT29_BreakTestOf60e2917",
  "test_r2_a_real_dispatch_on_a_mock_pair_refuses_before_any_network_call",
  ["test_r2_a_real_dispatch_on_a_mock_pair_refuses_before_any_network_call"],
  'load("dispatch.py")._reserve(self.used, "a" * 64, "mock-task")',
  'load("dispatch.py")._reserve(self.used, "a" * 64, "mock-task", real=True)'),
 ("A12 a torn line in the pair (break test of 60e2917, R4)", "BT29_BreakTestOf60e2917",
  "test_r4_a_torn_line_refusal_gives_the_fresh_pair_steps", ["test_r4_a_torn_line_refusal_gives_the_fresh_pair_steps"],
  'f"generation {g}\\nformat r"', 'f"generation {g}\\n"'),
 ("A13 a pair moved aside during the preflight (break test of 2f5da00, H1)", "BT30_BreakTestOf2f5da00",
  "test_h1_a_pair_moved_aside_during_the_preflight_is_left_to_the_reservation",
  ["test_h1_a_pair_moved_aside_during_the_preflight_is_left_to_the_reservation"],
  'f.rename(f.with_name(f.name + ".aside"))', 'None'),
 ("A14 a half pair holding records (break test of 2f5da00, H2)", "BT30_BreakTestOf2f5da00",
  "test_h2_a_half_pair_with_records_is_refused_before_any_network_call",
  ["test_h2_a_half_pair_with_records_is_refused_before_any_network_call"], 'gone.unlink()', 'None'),
 ("A15 a pair that becomes mock after the preflight (GPT round 30, P3 1)", "BT30_BreakTestOf2f5da00",
  "test_p3_1_a_pair_that_becomes_mock_after_the_preflight_says_no_chat_request_was_sent",
  ["test_p3_1_a_pair_that_becomes_mock_after_the_preflight_says_no_chat_request_was_sent"],
  'load("dispatch.py")._reserve(self.used, "c" * 64, "mock-task")', 'None'),
 ("A16 a pair made between the preflight's existence checks (Codex on 8a2da9c, P2)", "Codex_ReviewOf8a2da9c",
  "test_a_pair_created_between_the_existence_checks_is_not_refused_as_half",
  ["test_a_pair_created_between_the_existence_checks_is_not_refused_as_half"],
  'D._reserve(L, "a" * 64, "task-a", real=True)', 'None'),
 ("A17 a half pair's held file moved aside during the check (break test of 0c40bf0)", "BT31_BreakTestOf0c40bf0",
  "test_a_half_pair_whose_held_file_is_moved_aside_during_the_check_is_left_to_the_reservation",
  ["test_a_half_pair_whose_held_file_is_moved_aside_during_the_check_is_left_to_the_reservation"],
  'A.rename(A.with_name(A.name + ".aside"))', 'None'),
 ("A18 a half pair's held file swapped for an empty one (break test of 0f1d29b, H2)", "BT32_BreakTestOf0f1d29b",
  "test_h2_a_held_file_swapped_for_an_empty_one_is_left_to_the_reservation",
  ["test_h2_a_held_file_swapped_for_an_empty_one_is_left_to_the_reservation"], 'A.write_bytes(b"")', 'None'),
 ("A19 a half pair's held file moved during the partner's recheck (break test of 0f1d29b, H1)",
  "BT32_BreakTestOf0f1d29b",
  "test_h1_a_held_file_moved_aside_while_the_partner_is_rechecked_is_left_to_the_reservation",
  ["test_h1_a_held_file_moved_aside_while_the_partner_is_rechecked_is_left_to_the_reservation"],
  'A.rename(A.with_name(A.name + ".aside"))', 'None'),
 ("A20 a half pair's held file truncated in place (break test of db90366)", "BT33_BreakTestOf_db90366",
  "test_a_held_file_truncated_in_place_is_left_to_the_reservation",
  ["test_a_held_file_truncated_in_place_is_left_to_the_reservation"], 'os.truncate(A, 0)', 'None'),
 ("A21 a half pair's held file replaced by a new pair (break test of db90366)", "BT33_BreakTestOf_db90366",
  "test_a_held_file_replaced_by_a_new_pair_after_the_partner_check_is_left_to_the_reservation",
  ["test_a_held_file_replaced_by_a_new_pair_after_the_partner_check_is_left_to_the_reservation"],
  'D._reserve(L, "c" * 64, "task-c", real=True)', 'None'),
 ("A6 content-filtered outcome write", C[0], "test_a_content_filtered_outcome_that_cannot_be_recorded_blocks",
  ["test_a_content_filtered_outcome_that_cannot_be_recorded_blocks"],
  "D._record_outcome = fail",
  'D._record_outcome = (lambda real: lambda *a, **k: (self.fire("outcome write"), real(*a, **k))[1])(D._record_outcome)'),
 ("A7 unrecorded filtered outcome, reported final (GPT round 26, F4)", C[0],
  "test_a_filtered_reply_is_reported_final_only_when_classified_and_recorded",
  ["test_a_filtered_reply_is_reported_final_only_when_classified_and_recorded"],
  'self.fire("filtered outcome write")\n' + I(20) + 'raise OSError(28, "No space left on device")',
  'self.fire("filtered outcome write")'),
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


def _load_fm():
    import importlib.util
    spec = importlib.util.spec_from_file_location("grok_rfm_fault_mutants", os.path.join(ROOT, "tools", "fault_mutants.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def innermost_msg(fm, key):
    """The innermost subtest message of a case key (#185's format), or None for a test's own key, an unkeyable level or
    a key that does not decode."""
    try:
        _, levels = fm.decode_case(key)
    except (ValueError, TypeError):
        return None
    if not levels or levels[-1] == "unkeyable":
        return None
    msg = levels[-1][1]
    return msg if isinstance(msg, str) else None


def own_case(fm, expect, cases):
    """(key, None) for the one case in cases whose innermost subtest message is exactly expect, else (None, why): a
    row's own case, by canonical key, never by a substring of display text (GPT round 25 on #187, F4)."""
    keys = sorted({k for k, _, _ in cases if innermost_msg(fm, k) == expect})
    if len(keys) != 1:
        return None, f"{len(keys)} cases whose own message is {expect!r}"
    return keys[0], None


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
import contextlib, importlib.util, json, os, sys, unittest
path, label, root, ids = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
# one key format, #185's (the coordinator on cc3d645): case_level, canonical and Unkeyable come from
# tools/fault_mutants.py itself, never a second copy
_fm_spec = importlib.util.spec_from_file_location("fault_mutants_keys", os.path.join(root, "tools", "fault_mutants.py"))
FM = importlib.util.module_from_spec(_fm_spec)
_fm_spec.loader.exec_module(FM)
_SENTINEL = unittest.case._subtest_msg_sentinel
_orig_subtest = unittest.TestCase.subTest


def _chain(test):
    # as fault_mutants._call_chain: [(path, line), ...] from the test method down to the subTest call, outermost
    # first, None when the stack does not reach the test method; the file run (the baseline or its mutant, which keeps
    # every line number) is named by the test file's path in the tree, so both runs give one chain
    sites, frame = [], sys._getframe(2)
    while frame is not None:
        code = frame.f_code
        if code.co_filename not in (contextlib.__file__, "<string>"):
            if code.co_filename == path:
                where = label
            else:
                try:
                    where = os.path.relpath(os.path.realpath(code.co_filename), os.path.realpath(root))
                    where = where.replace(os.sep, "/") if not where.startswith("..") else code.co_filename
                except ValueError:
                    where = code.co_filename
            sites.append((where, frame.f_lineno))  # (path, line) tuples, #185's one chain form (GPT on 0383ee1, F5)
            if code.co_name == test._testMethodName and frame.f_locals.get("self") is test:
                return sites[::-1]
        frame = frame.f_back
    return None


@contextlib.contextmanager
def _subtest(self, msg=_SENTINEL, **params):
    with _orig_subtest(self, msg, **params):
        previous = self.__dict__.get("_case_key") or self.id()  # the case open around it: the test, or a subtest
        chain = _chain(self)
        given = FM.ABSENT if msg is _SENTINEL else msg  # no message is not msg=None (#185 on cc3d645, F2)
        try:
            key, bad = previous + FM.case_level(chain, given, params), chain is None
        except FM.Unkeyable:  # no key that could match this row, and only it, in another run: an error
            key, bad = previous + FM.UNKEYABLE_LEVEL, True
        self._subtest._fault_case, self._subtest._fault_bad = key, bad
        saved, self._case_key = self.__dict__.get("_case_key"), key
        try:
            yield
        finally:
            self._case_key = saved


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
def _reencoded(key):
    # the property every keyed case must have: decode_case(key) encoded again by case_level is key itself
    try:
        test, levels = FM.decode_case(key)
        return test + "".join(FM.case_level(chain, msg, dict(params)) for chain, msg, params in levels)
    except (ValueError, TypeError, FM.Unkeyable):
        return None


# every case keyed by its full unittest id and, for a subTest, its index within this invocation of the test (#185
# round 21, F4: a description alone can repeat); two subtests of one test with one description are a duplicate,
# reported, never merged
class Keyed(unittest.TestResult):

    def __init__(self):
        super().__init__()
        self.cases, self.index = [], {}

    def addSubTest(self, test, subtest, err):
        key = getattr(subtest, "_fault_case", None) or f"{test.id()} #? (a subtest outside the runner's subTest)"
        kind = "pass" if err is None else "fail" if issubclass(err[0], test.failureException) else "error"
        if getattr(subtest, "_fault_bad", True):
            kind = "error"  # unkeyable (no canonical message or params), or a chain that does not reach the test
        elif _reencoded(key) != key:
            kind = "error"  # the key does not decode back to itself: it could name two cases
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
    ids = [f"{t[0]}.{t[1]}" if isinstance(t, tuple) else f"{cls}.{t}" for t in tests]
    try:
        r = subprocess.run([sys.executable, "-c", RUNNER, path, "tools/test_grok_review_fixes.py", ROOT, *ids], cwd=ROOT,
                           capture_output=True, text=True,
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
G13, G15, G16, G17 = ("GPT13_ReviewOf849d164", "GPT15_ReviewOf30c998f", "GPT16_ReviewOf7587d98",
                      "GPT17_ReviewOf722752b")
PAUSES = [
 ("P1 the late reply's clock jump", "LateByClock", "open",
  [(G13, "test_f3_a_reply_completing_after_the_deadline_is_a_timeout"),
   (G15, "test_n1_a_late_body_keeps_its_readable_billing_evidence")],
  "self.now += self.jump  # the reply completes long after the deadline, by the transport's clock", "pass"),
 ("P2 the blocking recheck", G15, "test_n2_a_blocking_recheck_is_bounded_and_the_reservation_released",
  [(G15, "test_n2_a_blocking_recheck_is_bounded_and_the_reservation_released")],
  "waited.append(release.wait(BLOCK_S))", "waited.append(True)"),
 ("P3 the slow reservation", G15, "test_n2_no_recheck_runs_once_the_deadline_has_passed",
  [(G15, "test_n2_no_recheck_runs_once_the_deadline_has_passed")],
  "clock.now = deadline + 1  # after the reservation completed: the deadline has now passed", "pass"),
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
 ("P7 the held pre-send log write, abandoned (GPT round 26, F3)", G17,
  "test_r17_1_an_abandoned_log_write_never_lands_in_a_recycled_descriptor",
  [(G17, "test_r17_1_an_abandoned_log_write_never_lands_in_a_recycled_descriptor")],
  "clock.jump_past(deadline)  # on the caller's thread, before _bounded reads the clock", "pass"),
]
ROWS = ROWS + reply_rows() + PAUSES
def main(argv=None) -> int:
    """Run the rows whose id starts with one of argv's prefixes (all rows when argv is empty) and return the exit
    code: 0 when every row is red. Importing this module runs nothing (the break test of f937fdb on #187)."""
    argv = sys.argv[1:] if argv is None else argv
    rows = ROWS
    if argv:  # only the rows whose id starts with one of the arguments
        rows = [r for r in ROWS if any(r[0].startswith(a) for a in argv)]
    src = open(SRC).read()
    FMOD = _load_fm()
    bad = 0
    for row in rows:
        rid, cls, where, tests, act, mutant = row[:6]
        expect = row[6] if len(row) > 6 else None  # the case the mutant must fail, by its own subtest message
        base, why = run(SRC, cls, tests)
        if why or base["failures"]:
            print(f"INVALID {rid}: the unmutated tests do not pass cleanly ({why or base['failures']})")
            bad += 1
            continue
        target = None
        if expect is not None:
            # a row naming a case its tests do not have (or naming two) tests nothing: a harness error, never a result
            target, why = own_case(FMOD, expect, base["cases"])
            if why:
                print(f"INVALID {rid}: {why} in its tests")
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

        def under(child, parent):  # child is a case opened inside parent's subtest: #185's keys decode one way only
            return child.startswith(parent + " @")

        missing = sorted(k for k in base_keys - mut_keys if not any(under(m, k) for m in mut_keys))
        if extra or missing:
            print(f"INVALID {rid}: the mutant's cases are not the baseline's (extra {extra[:2]}, missing {missing[:2]})")
            bad += 1
        elif not res["failures"]:
            print(f"GREEN   {rid}: every named test passed with the act removed")
            bad += 1
        elif target is not None and not any(k == target for k, _, _ in res["cases"]):
            print(f"INVALID {rid}: the mutated run has no case {target}")
            bad += 1
        elif target is not None and not any(k == target and kind == "fail" for k, _, kind in res["cases"]):
            print(f"GREEN   {rid}: its own case ({expect!r}) passed; only others failed")
            bad += 1
        else:
            print(f"RED     {rid}: {len(res['failures'])} assertion failure(s) in {len(tests)} test(s)")
    if os.path.exists(MUT):
        os.unlink(MUT)
    print(f"{len(rows)} rows: " + ("all red" if not bad else f"{bad} not red"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
