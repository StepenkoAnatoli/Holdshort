# Holdshort host adapter (Claude Code)

`route.mjs` is the host side of [Holdshort](https://github.com/StepenkoAnatoli/Holdshort) (pinned at `1f832be` since
host-policy-7, skill 3.0.0; `fbe7bca` before). It is live here, in Holdshort's `hosts/claude-code/`, for Holdshort's
own runs: its Outcome Ledger and trace sit beside it (`trace/`), and the run folders are under `docs/orchestration/`.
MoonAliza is the subject of the host packs, which read it from a clone; the adapter does not run there. Holdshort itself is a routing policy: advisory and stateless. It
says which route (direct, delegate, speculative, recommend-escalation, blocked), which profile (model and effort)
and which isolation apply to a unit of work, and why. The **host** is this adapter plus the lead session. The host
collects the inputs, enforces the decision, and keeps the Outcome Ledger. The adapter never dispatches anything
itself. Every output it prints carries `Advisory: recommendation only — no dispatch performed or claimed`.

| File | What it is |
|---|---|
| `host-policy.json` | The host's declared inputs: harness, authorization, accounting mode, prices, categories, profiles with qualification evidence, economics constants, opt-ins. Edited only by the lead. Current revision: `host-policy-10` (the `verification-contracts` block Gate 3 reads, section 'Verification contracts (host-policy-10)'; since `host-policy-9` the four fable profiles re-bound to `claude-fable-5-2` on calibration-4, -9 and -10, the hold lifted for medium and high, review blocked for all four, and a 5-2 price row, section 'Fable re-bind on claude-fable-5-2 (host-policy-9)'; since `host-policy-8` calibration run 4's grade entries and the qualifications the rules allow on them, section 'Calibration run 4 (host-policy-8)', with the owner's amendment A1, section 'Amendment A1'; since `host-policy-7` `rate` reads a calibration task object's category and the gate task, section 'Calibration task categories'; calibration-first evidence since `host-policy-6`: every qualification backed by a typed evidence entry, section 'Calibration-first evidence'; difficulty tiers enforced since `host-policy-5`, section 'Difficulty tiers'). |
| `route.mjs` | The adapter: CLI plus named exports. Node built-ins only. |
| `route.test.mjs` | `node --test` suite, one test per Holdshort fixture it mirrors, plus the three golden hand-walked decisions. The base tests and the goldens run on `host-policy-1`, the usage-window and host-policy-2 tests on `host-policy-2`, the host-policy-3 tests on `host-policy-3`, the host-policy-4 tests on `host-policy-4`, the host-policy-5 tests on `host-policy-5`, the host-policy-6 tests on `host-policy-6`, the host-policy-7 tests on `host-policy-7`, the host-policy-8 tests on `host-policy-8`, the host-policy-9 tests on `host-policy-9` (the fixtures below), the live policy on its own tests. Since host-policy-6 the tests write the live policy's derivatives beside a copy of the committed store, because its typed references resolve against the policy file's directory. Since host-policy-10 a copy or derivative of revisions 1-9 is written under a `trace/policies/` folder: an unchanged copy keeps the archived text rule of Gate 3 as its frozen copy does, and a changed one, which is read structurally, carries a contract per verification name (`run '<name>'`, expect `pass`) that the tests' checks satisfy (section 'Verification contracts (host-policy-10)'). |
| `trace/ledger.jsonl` | The Outcome Ledger: spec-v2 §10.5 records, append-only, never rewritten. |
| `trace/decisions/<task>-<seq>.json` | One file per decision: the request, input and policy digests, the per-candidate gate walkthrough with reasons, the chosen profile, estimates vs accounting, the Brief. `hand-*.json` are the lead's hand-walked decisions from before the adapter existed. |
| `trace/policies/host-policy-1.json` | The policy before revision 2, byte-identical to the one the hand-walked decisions and `sr-policy-2-1` were decided under. A test fixture, never edited: the goldens decide against it with `--policy`. It lives apart from `trace/decisions/`, whose `<task>-<seq>.json` names belong to decisions (a fixture there would block a task named `host-policy` at seq 1). `sr-policy-2-1`'s Brief names the fixture's first path, `trace/decisions/host-policy-1.json`; the decision file is a record and is not rewritten. |
| `trace/policies/host-policy-2.json` | The policy before revision 3, byte-identical to the one the `sr-policy-3` decisions were bound to (sha256 `71e47f17...`). A test fixture, never edited: the host-policy-2 assertions and the usage-window tests run on it. |
| `trace/policies/host-policy-3.json` | The policy before revision 4, byte-identical to the one the `sr-policy-4` decisions were bound to (sha256 `43fc8d9a...`). A test fixture, never edited: the host-policy-3 assertions (its table, validation and routing, revision 3's routing consequence, its usage tests, `committed policy (ii)`) run on it, and the tests that read the ledger for it stop at its freeze instant (2026-10-18T09:07:43Z). |
| `trace/policies/host-policy-4.json` | The policy before revision 5 (untiered), byte-identical to the one the `sr-policy-5` decision was bound to (sha256 `36094c90...`). A test fixture, never edited: the host-policy-4 assertions (its table, its routing, run 3's routing consequence, its rate tests) and the tiers tests' enforced derivatives run on it; the tests that read the ledger for it stop at its freeze instant (2026-10-18T18:56:28.087Z). |
| `trace/policies/host-policy-5.json` | The policy before revision 6 (tiered, free-text production evidence), byte-identical to the one the `sr-policy-6` decisions were bound to (sha256 `47b14000...`). A test fixture, never edited: the host-policy-5 assertions (its table, its routing, the tiers section's routing consequence, its rate and dispatch tests) run on it. It carries no typed reference, so it loads from `trace/policies/`. |
| `trace/policies/host-policy-6.json` | The policy before revision 7 (tiered, typed evidence, the renamed upstream block `holdshort`), byte-identical to the live policy when `sr-policy-7` started from it (sha256 `4dfbb063...`). A test fixture, never edited: the host-policy-6 assertions (its table, its typed support, its routing, the evidence section's routing consequence, ADR-0003's frozen copy) run on it. Its typed references resolve against the directory that holds `trace/` (the fixture-root rule, E1). |
| `trace/policies/host-policy-7.json` | The policy before revision 8 (revision 6 plus the three G4 lines), byte-identical to the live policy when the host-policy-8 ratification started from it (sha256 `9ed52225...`). A test fixture, never edited: the host-policy-7 assertions (its diff from revision 6, its routing, G3's grade-entry support) run on it. Its typed references resolve against the directory that holds `trace/` (the fixture-root rule, E1). |
| `trace/policies/host-policy-8.json` | The policy before revision 9 (revision 8 with amendment A1), byte-identical to the live policy when the host-policy-9 ratification started from it (sha256 `72c6714a...`). A test fixture, never edited: the host-policy-8 assertions (its diff from revision 7, A1, its grade entries, its routing, the fable hold, its table) and the runs-1-3 rate tests run on it. Its typed references resolve against the directory that holds `trace/` (the fixture-root rule, E1). |
| `trace/policies/host-policy-9.json` | The policy before revision 10 (the Fable re-bind), byte-identical to the live policy when host-policy-10 started from it (sha256 `82f58ce6...`). A test fixture, never edited: the host-policy-9 assertions (its diff from revision 8, the 5-2 grade entries, its routing, the README section and table) run on it. It has no `verification-contracts`, so it keeps Gate 3's archived text rule. Its typed references resolve against the directory that holds `trace/` (the fixture-root rule, E1). |
| `trace/policies/<sha256>.json` | The policy a decision was made under, byte for byte, kept by `decide` since 2026-12-28 (section 'Replaying a decision'). Never edited. |
| `trace/outcomes/<task>-<seq>.json` | The §10.3 Outcome objects that outcome records point at. Since host-policy-6 also the outcome store the policy's typed production references resolve against (section 'Calibration-first evidence'). |
| `trace/calibration-<n>/` | A graded calibration run: `observations.json` (per profile: the pin, fix and review grades, since run 4 a gate grade and each task's category, and the tokens used), `results-table.md`, the lead's notes. Evidence for the qualification rules, read by `rate`, never written to the ledger. |
| `trace/usage.jsonl` | The usage readings (the subscription's five-hour and seven-day windows) pasted by the lead with `route.mjs usage`. Append-only, never rewritten, separate from the ledger. |
| `trace/qualification-stats.json` | Derived by `rate`. Regenerated on every run, never hand-edited. |

## The lead's per-dispatch procedure

Run every command from the repository root. Node 24 must be on `PATH`.

0. **Refresh the usage reading** when the latest one is older than 30 minutes, or a window has reset since it
   (`route.mjs usage` with no file says which): paste the platform's latest `rate_limit_event` with
   `node docs/orchestration/smartrouter/route.mjs usage <reading.json> --now <the event's own timestamp>`
   (section 'Usage windows'). `--now` is when the platform observed the windows, and staleness is measured from it;
   without it the paste time is recorded and an old event passes as fresh. Without a fresh reading every candidate
   that reaches Gate 4 fails it, and `decide` returns `blocked`.
1. **Decide.** Write the request JSON (fields below) and run
   `node docs/orchestration/smartrouter/route.mjs decide <request.json>`.
   It prints the Required output format block, the Advisory line, a gate walk per candidate and, for `delegate`,
   the Brief. It also writes `trace/decisions/<task>-<seq>.json` and appends a `decision` record. Exit 0 means a
   route was decided, and that includes `blocked`. Exit 2 means the request is invalid. **A `blocked` route is
   final**: change the inputs (scope, checks, data classes) and decide again; never dispatch around it. When no
   candidate is eligible the route is `blocked`, even if a profile outside `candidates` would pass: the
   Uncertainty line names it as a hint (`not among candidates: ...`), and only a fresh decision that lists it can
   route to it. The adapter never emits `recommend-escalation` (friction item 13). Under host-policy-5 **declare the
   request's `difficultyTier`** by the rubric in 'Difficulty tiers': an undeclared tier reads T3 for `build-core`,
   `review` and `fix` and T2 for every other category, and several categories have no delegate qualified there.
2. **Put the Brief in the builder's prompt** verbatim. The JSON after `Brief:` is the contract. Use the profile's
   model and effort exactly as the `Profile:` tuple says.
3. **Record the dispatch before launching:**
   `node docs/orchestration/smartrouter/route.mjs dispatch <task-id> <profile-id> --project-stop '{"redSuite":false,"gateOff":false,"researchGateFailing":false}'`.
   `--project-stop` is required and states the project stop rules as they are **now** (the suite compared with
   its baseline, GATE_OFF or `--no-verify` in use, the research gate). Missing or malformed is exit 2. A stop that
   is true refuses the dispatch at Gate 1 and names the rule. This reserves the call slot. Exit 3 means refused, so do not launch. **Reconcile first**: while any earlier
   dispatch of the task, of any profile, has no outcome record naming its dispatch seq, `dispatch` refuses; record
   that outcome (step 5, `cancelled` if the worker was stopped) and decide again. The only exception is the other
   members of the same speculative decision (spec-v2 §7 and §12). Before it records anything, `dispatch`
   re-walks the decision's stored request (`trace/decisions/<task>-<seq>.json`) against the current policy, ledger
   and `--now`: a fingerprint that expired, a data class or destination that was revoked, a route that moved to
   another profile, or a Brief that changed since the decision refuses the dispatch, and the lead decides again.
   The Brief changes when the call limit, the repair allowance, the deadline cap or a price moves: the recomputed
   brief fingerprint then differs from the decided one ('the Brief changed since decision seq N; decide again',
   naming the changed fields). Any other edit of the policy refuses too ('the policy changed since decision seq N';
   section 'Replaying a decision'). The other members of the same speculative decision are the decision's own use of its
   slots, so they do not change its Brief. Dispatching any other
   profile than the decided one is a host deviation: it needs `--deviation "<reason>"`, the ledger marks it, and it
   is allowed only to a profile that passes Gates 1-4 on the same request. An unqualified profile, or one with no
   capability fingerprint, is refused even as a deviation (spec-v2 §11.2, §11.10, §12), and so is the
   lead-direct profile (`economics.lead-direct-profile`), which works direct only. A `speculative` decision
   admits no deviation at all: only the members of its set are dispatched, and at most its `shared-budget.calls`
   of them (a hard ceiling, spec-v2 §8.4).
4. **Launch** the sub-agent in its own worktree and branch (`build/<unit-slug>`, the host convention; the Brief's
   `branch-hint`).
5. **Record the outcome** when the unit ends, from observed evidence, never from the agent's self-report:
   `node docs/orchestration/smartrouter/route.mjs outcome <outcome.json>`. This takes a §10.3 Outcome. Its
   `original-brief-fingerprint` must be the decision's: the Brief of the dispatch the Outcome answers, which is the
   decision that dispatch was made under (a dispatch the lead recorded by hand, with no fingerprint, stands for its
   decision's; a Brief of another decision of the task is refused, exit 3; GPT review of #193, round 48: R48-1). That
   dispatch must be linked to its decision as a typed reference checks it (below): its `decision-seq` names an earlier
   decision of the task (or, written before that field, it follows one), and a Brief it carries is that decision's;
   otherwise the Outcome is refused, exit 3, naming what is wrong, so `outcome` stores no Outcome a reference cannot cite
   (round 49: R49-5). An Outcome's own `ts`, which §10.3 does not define and this host never writes, must likewise be a
   time the adapter reads on the day, in UTC, that `outcome` writes its record (`--now`, read in UTC: a `--now` of
   `2026-12-17T23:30:00-05:00` is on 2026-12-18): a reference dates the Outcome by it, and `rate` offers the day of its
   record; any other `ts` is refused, exit 2 (thirteenth break test of #193: H4; fourteenth break test of #193: H9, the
   day in UTC, as the refusal now says).
   `actual-spend` is `null` in this host, and `owner-profile`
   is a policy profile id or a whole identity tuple (six fields, none holding a comma or a parenthesis or starting or
   ending with white space) whose id is a policy profile's: anything else, a truncated tuple or `( cc-opus-high, ...)`
   say, is refused (exit 2), and a policy profile whose fields would make such a tuple is refused at load. The task's next request reads its previous result's owner in the same two
   forms, and a typed reference reads it the same way, so every Outcome `outcome` stores is one the next request reads.
   The converse does not hold, by design: the request also reads the whole tuple of a profile the policy no longer has
   (a previous result is history, recorded under an earlier policy), while `outcome` records a new Outcome only for a
   current profile (exit 2, `is not a policy profile`). A ledger record names its profile by a whole identity tuple, or
   `null` for a blocked decision; a record that names it in any other form is not read (exit 4), so no reader takes a
   profile id from the text before a comma of a malformed one. It names its task by an id `taskId` admits
   (`[A-Za-z0-9][A-Za-z0-9._-]*`, at most 128 characters) and its `brief-fingerprint` as 64 lowercase hex digits or `null`; a
   hand-edited `__proto__`, `../t`, `t ` or a list holding a fingerprint is not read either (exit 4). The adapter adds `actual-spend-basis: "estimate-only"` to the
   stored copy when the Outcome has none or a `null` one (Holdshort Item 4). A supplied `"estimate-only"` is kept, and
   any other basis is refused (exit 2), because upstream `conform_spec.py` refuses it. Put the unit's total tokens in the additive
   `evidence.actual-tokens` (an integer from 0 to 2^53 - 1, the largest a double holds exactly, or `null` when unknown). The outcome record carries it as `tokens`, and
   `rate` uses it to check the usage coefficients.
6. **Re-route on failure.** Decide again with `previousResult` set to that Outcome. One same-profile repair is
   allowed per task. After that, the same profile is refused at Gate 4 and the decision falls to another
   qualified profile, which is a fresh decision.
7. `status <task-id>` prints the task's counters. `rate` runs the learning step (below).

Request fields: `taskId`, `objective`, `category`, `unit`, `permittedEffects`, `sources`, `nonGoals`,
`acceptanceChecks` ([{command, expect}]), `estimatedTokens` (default: the category median), `requiredTools`
(default: the category's), `needsVision`, `dataClasses` (at least one), `projectStop` ({redSuite, gateOff, researchGateFailing}),
`previousResult`, `deadline`, `now` (both ISO-8601; `now` is injected for determinism), `candidates` (default: every
profile; it also bounds who may review), `allowDirect` (default true), `hostOptIns` (`speculative`, `nested-allowed`,
`max-nesting-depth`, `human-gate`, for this task: section 'Enforced vs advisory in this host'). Three optional additions are accepted: `uncertainty: "high"`
(the only way to reach `speculative`, and only with the host opt-in; it also raises the difficulty floor to T3), `requiredIsolation` (a lower bound on the
§6 lattice: it raises the isolation the work needs and never lowers it) and `difficultyTier` (`"T1" | "T2" | "T3"`, section 'Difficulty tiers'). Every command takes `--trace <dir>` and `--policy <file>` (an empty one is refused, exit 2). `dispatch`, `outcome`, `rate` and `usage`
also take `--now <iso>`. `dispatch` requires `--project-stop <json>` and takes `--deviation <reason>`.
Every time the adapter reads (`now`, `deadline`, `--now`, a reading's `resets-at`, a ledger record's `ts`, a window's
`ratified-at`) is ISO-8601 at a UTC time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z, the times it can
write back in the same four-digit form; an offset can move a four-digit year outside them
(`9999-12-31T23:00:00-02:00` is 10000-01-01T01:00:00Z), and such a time is refused (exit 2, or exit 4 in a trace
file), so a deadline capped from `now` is always one the ledger can hold. Its date is a calendar day:
`2026-11-31T12:00:00Z` is refused, not read as 2026-12-01 as JavaScript's `Date.parse` reads it. It is read to the
millisecond, so a digit past the millisecond must be 0 (`.100000` is read, `.0001` is refused): `Date.parse` drops those
digits, which made two instants one, and `9999-12-31T23:59:59.9999Z` a time inside the range. A `resetsAt` in epoch
seconds is the exception: it is read at the millisecond `usage` writes it with, the fraction of one dropped.

Exit codes: 0 done; 2 invalid input, including a `now` earlier than the task's latest ledger event (the task clock
is monotonic), a `difficultyTier` below the floor under an enforced policy, and a usage reading `usage` refuses; 3 refused; 4 ledger integrity (an unparseable or non-§10.5 line,
a seq gap, or a last line with no trailing newline; the same for an unparseable or unterminated `usage.jsonl`, or a line of it that is not a reading as `usage` writes one, a utilization outside [0, 1] included; a line of either, a decision
file or a calibration run's `observations.json` that nests objects and arrays more than 128 deep (`MAX_TRACE_JSON_DEPTH`, which
leaves room for an input 64 deep that `route.mjs` wrote into it; an Outcome a policy's typed reference names that is nested that
deeply makes the policy invalid, exit 2, instead); either file
standing and unreadable, such as a folder of that name or a link that leads nowhere, which is never read as no file, or one
longer than the longest string this Node can make (`buffer.constants.MAX_STRING_LENGTH`), which cannot be read as text, or
neither a file nor a folder, such as a FIFO or a socket, which is not read), a write or append that failed, and a trace lock that
could not be taken, or released after a command that otherwise succeeded (below; a command that failed keeps its own
exit code, and its message names the lock or folder left).
The adapter refuses to append to a ledger it cannot read; it never skips a line. An append that fails (a full disk,
a ledger it cannot write) is exit 4, and this run tries to leave `ledger.jsonl` or `usage.jsonl` as it was: the
message says what it found when it read the file back and looked at its path, and what to check (below). The append opens the file once
and keeps it open: what the file held, the append, its read-back and its undo all go through that descriptor, so an undo
acts only on the file this run appended to. This run tries to cut a part-written line off only when the file still
begins with all it held and everything after is that line's own beginning (so a line another run appended meanwhile is never cut; a line another
process appends between that read-back and the cut is cut with it, as `node:fs` has no truncate-only-if-unchanged). A
file is created, by an exclusive create, only when the run read none, and is then this run's new one, which this run
tries to remove again even when nothing reached it, then looks at the path again: the message says what stood there,
nothing, the file or another entry, failed removal or not (another process may remove the file first, failing this
run's removal, so a removal that fails need not leave the file standing);
one the run read is opened without creating one, so a link that leads nowhere fails the append rather than begin a file
where it points. The descriptor must hold a regular file, the one the run read (a link put at
the path to that same file still is; a store the command appends to stays open from its read until the command ends, so a
file made at the path after it was removed cannot take its inode number, and one read for anything else is closed at
once), and what it holds, read through the descriptor as far as one byte
past what the run read, must be byte for byte what the run read before it built the line: a ledger or `usage.jsonl`
another process changed, replaced (by another file, even one with the same bytes, or by a FIFO or a device), removed or
created between that read and the append (a git checkout of the committed trace) is not appended to and is left as it
is (exit 4, nothing recorded); a change between that comparison and the write is not seen. The ledger, `usage.jsonl`, the
lock and every other file read while the lock is held (the policy, the decision files, a calibration run's
observations, an Outcome a typed reference names) are read through a descriptor opened without blocking, and only when
it holds a regular file, so a FIFO, a socket or a device put at the path, before the read or as it is made, is never
read and never holds the lock; each is read as far as the size it had when it was opened, and an undo's read-back as far
as one byte past the file with the whole line, so no read goes on while another process keeps writing to the file. The
append's own open of the file it read, for writing, is made without blocking too: on Linux, such an open waits while
another process holds a lease on the file (`fcntl` `F_SETLEASE`), up to the lease-break time (45 s by default), and the
lock would be held meanwhile; it fails at once instead (`EAGAIN`, exit 4, nothing recorded). Every other file the
adapter opens for writing is created exclusively, so it is no file that stood and holds no lease. A digest of a file
read while the lock is held (`rate`'s `ledger-sha256` and `usage-sha256`, a decision's `policy-sha256`) is of the bytes
that read took, never of a second read. A request, an Outcome or a usage reading named on the command line is read
before the lock is taken, as given (a pipe, as from `<(...)`, is read whole).
The file is then read back through the descriptor, and the append is taken as undone only when the file read back byte
for byte as it held and its path then named it, or, for a file this run created, when nothing stood at the path when it
was looked at; only then is the decision or Outcome file written with that line removed again, so that no file stands
without its ledger line and the same command can run again (if the removal fails too, the message says what was found,
and the lead removes the file only on finding it still this run's and no whole ledger line recording it). The message
says what the read-back and the look showed when they were made, and asks for the ledger (or `usage.jsonl`) to be
checked before the next run: another process may write the line back to the same file after them, and the run cannot
tell. Only where nothing was written (what comes before the append failed, or the file was not what the run read) does
the message say nothing is recorded. It is removed only while its path
names the file this run wrote, held open until then: one another process removed meanwhile is said to be gone, and one
it put at the path is left as it is, and the message says so; a file put at the path between that look and the removal
is removed too (`node:fs` has no remove-only-if-it-is-this-one, as for the lock below). When the whole line was written
and the file held it when it was read back after this run tried to cut it off (the cut may have failed, or worked
and another process then wrote the line back before the read-back), the message says so, and that the decision or Outcome
file, kept for that line, was at its path when it was looked at, and asks for both to be checked: another process may
cut the line off after the read-back, and the run cannot tell. When the path did not name the file appended to when it
was looked at (another process removed or replaced it meanwhile), what stood there is left as it is, and the message
says what the look showed: for a file this run created, that the entry at its path was not that file (a link put there
may lead to it); for one it read, that the path did not lead to it. An append that succeeds is checked once its line is
written, before the file is closed: if the path did not lead to that file when it was looked at (a link to it still
does), or that cannot be read, the command refuses (exit 4), and the message says so; the line was written to that file,
which is left as it is. The check is made once; a change after it comes after the record, as any later change to the
trace does. When the file, read back, held neither what it held before the append nor that with the whole line after
it (the message says what the read-back showed, and that the undo is not confirmed, not that a cut failed: one that
worked, followed by another process changing the file before the read-back, reads the same), when a file this run
created was read back empty and its path named it after this run tried to remove it, or when the file could not be read
back or closed, or was read back and its path could not then be looked at, the message says so. In
each of these cases the decision or Outcome file is kept, and the lead removes it only if no whole ledger line records
it. The file may end with part of the line, which the next run refuses, or with all of it, except a file this run
created that was read back empty: it held no part of the line then, and the next run reads it as a file with no
lines. Whatever the
append left, the decision or Outcome file is looked at through the descriptor held from its write before the message
speaks of it: one another process removed meanwhile is said to be gone, one it put at the path is left as it is and not
named for removal, and one whose path cannot be looked at is left, to be checked before the next run. A file is
written whole or not at all: a decision or Outcome file whose own write or close fails (a full disk, a file size limit)
is removed again, exit 4, and `qualification-stats.json` is written beside itself and renamed over, so a failed write
does not replace it (the message says the stats were not replaced by this run, not that they are as they were: another
process may have changed them). Where the copy was not then found at its path as this run's (another entry there, the
copy gone, or still with a directory entry elsewhere, or its path not looked at), it may stand at the stats' path, so
the message asks for the stats to be checked too; a decision or Outcome file asks only for itself, where it may stand
elsewhere. A file this run created is removed after such a failure only while its path names it, looked at
while the file is still open: one another process put at the path is left as it is, one it removed is said to be gone,
and one whose path cannot be looked at is left and named; one put at the path between that look and the removal is
removed too. A removal that fails because nothing stood at the path (`ENOENT`, `ENOTDIR`) leaves a file put there since
as another's, left as it is and not named for removal. A path found empty, by that removal or by a look, shows only that
nothing stood there then: the file is said to be gone only when the descriptor held on it shows it has no name left in
any folder. One that still has a name is said to still have a directory entry, without saying how it came to have it
(its folder moved and put back, or a second link made and the first removed), is not removed, and is left to be checked
before the next run. A file this run did remove from its path (after a failed write, a failed append, or a failed rename
of the copy) is said to be removed again only when that descriptor then shows it has no name left: another process may
have given it a second name meanwhile (the copy at the stats' path, say), which the removal leaves. Then it is said to
still have a directory entry, or, if its link count cannot be read, that whether it still exists could not be checked,
and it is left to be checked before the next run (for the copy, with the stats). A removal that fails for another reason
(`EPERM`, say) shows only that the file may still stand: its path and its link count are looked at again, and it is named
for removal only where its path named the file this run wrote and the count then read was 1. Each look is said as what
it showed when it was made: another process may move the file, put another at its path or give it a second name between
them, or after them, so the lead is told to remove the file only if its path still names the file this run wrote, with
no other name, and otherwise to check it (and so, after an append whose result is uncertain, for a decision or Outcome
file that is kept). Otherwise the message says what that look found (another entry at its path, the path empty
and the file with no name left or with one elsewhere, a second name, or a look that could not be made), the file is left
as it is, and the checks are asked for as above: for the copy, the stats as well. Wherever the entry at the path of a
file this run wrote is found not to be that file (another file, or a link, which may lead to it), before a removal or
after one that failed, the descriptor's link count says whether the file this run wrote still has a name: one it still
has, or a count that cannot be read, is said, and the file is
to be checked, as another process may have given it a second name first (a decision file in `decisions/`, without its
ledger line). A path that named the file when looked at again, whose count then read is 0, is said to disagree with it,
and is left to be checked. An entry at the path that is not the file this run wrote (a link put there may lead to it
under a second name) is not taken for that file: after a whole ledger line read back after this run tried to cut it
off, the line this run
wrote is said to be without the file this run wrote only where that file has no name left. The same look decides a
write that succeeded: a decision or
Outcome file is recorded, and the copy renamed, only if its path names the file this run wrote when it is looked at. One
another process removed or replaced after its write and before that look, or whose path cannot be looked at, is a failed
write (exit 4, nothing recorded, the stats not replaced by this run), left as it is or said to be gone. An entry at its
path that is not the file this run wrote is said not to have been that file when it was looked at, not to have replaced
it: a link put there may still lead to it. The look is made once, before
the ledger line is appended: a file removed or replaced after it is recorded all the same, as after any later change to
the trace (a later dispatch refuses a decision file that is missing, and a later decide one that does not parse). The copy of `qualification-stats.json` is held open from its
write, and renamed over the stats, or removed after a failed rename, only while its path names it: one another process
put there is left as it is, and the message says the stats were not replaced by this run (not that they are as they
were: another process may have renamed this run's copy over them) and asks for both to be checked. A rename that reports a failure may have taken effect all
the same, even when the copy stands at its own path again (another process may have moved it back from the stats'
path), so after every failed rename the stats are looked at through the copy's descriptor, and the message says what
that look shows: the copy this run wrote, another entry, nothing, or a look that failed. An entry at the stats' path, or
at the copy's, that is not the copy (a link put there may lead to it under a second name) is said not to be the copy
when it was looked at, not taken for it. It does not say which process put
it there, and the stats are never said to be as they were (exit 4 in each case). A copy that is not this run's at its own
path, or cannot be looked at, is left as it is, the message says what both looks found, and both are left to be checked.
A copy that still stands at its own path is removed, as before, and the stats are left to be checked. On either branch,
when the entry at the stats' path was not found to be the copy this run wrote, the message says that whether the rename took effect is not known. A file put at the copy's path between that look and the
rename is renamed over the stats, and the command succeeds (exit 0), and one put there between the look and the removal
is removed: the copy's name is known (`qualification-stats.json.<pid>.tmp`), and a process that can write the trace can
do that, as it can write the stats themselves. Any failure before the append (a folder that cannot be made, a decision or Outcome file that cannot
be created, the ledger's read) is exit 4 the same way, and so is a trace folder the lock cannot make. So is a
`decisions` in the trace that cannot be read, such as a file of that name, for `decide` and `rate`, which list it before
anything is written, unless the policy's typed references name that trace as their
outcome store: the policy is checked against that store first, so it is invalid (exit 2), the store named with the
error's code. The lock makes a missing trace folder
one folder at a time, so it knows which it made (one another run made meanwhile is not its own); a folder another run
removes meanwhile is looked for and made again, up to three looks. When the lock is not taken, or the command wrote
nothing, it removes again only the folders it made, and only while empty. One that stands empty and
cannot be removed is named, for the lead to remove if it is still empty (another run may have put its lock in it
since); one that holds anything stays. One run
at a time holds a trace: every command creates `route.lock` in the trace folder (exclusively) before it reads the trace
and removes it after its last write, so two runs never read the same ledger and append the same seq. A run that meets
the lock waits up to 10 s, then refuses (exit 4) and writes nothing. Its first try is made whatever the wait, so a wait of
0 takes a free lock; it makes no later try once its wait is over, and a lock taken by a later try that ended after the
wait was over is removed again, unwritten, before the run refuses. A writer whose trace folder is removed as it tries
(another run's refusal removing the folder it made) makes the folder again, and its next try follows the same rule: with
a wait of 0, it refuses and says to run the command again. A run killed while holding it leaves it, and every
later run refuses, naming the lock's pid, command and start time (or `unreadable`, for a lock that stands and cannot
be read, such as a link that leads nowhere, or is not read, such as a FIFO), until the lead removes it once no run is in
progress.
A run killed after creating a decision or Outcome file and before appending its line leaves that file too: the next run
that records the same seq of that task refuses to overwrite it (exit 4), and the lead removes it (no ledger line names
it). `rate` killed between writing its copy of `qualification-stats.json` and renaming it leaves
`qualification-stats.json.<pid>.tmp` beside it: a later `rate` refuses it only when it runs under the same pid (exit 4),
and otherwise the copy stays, unread, until the lead removes it.
Never remove `route.lock` while a run may hold it: that lets two runs write the trace. The lock holds the run's pid,
command, start time and an owner id, no credential-shaped line, and git ignores it (`.gitignore`), so `git clean -fd`,
`git stash -u` and `git add -A` neither remove a lock a run holds nor commit a stale one. A run keeps its lock open from
its create to its release, and removes it only while the path names the file it holds, whatever that file holds by then
(its own lock truncated or rewritten in place is removed). A lock removed by hand and taken by another run is left, and
so is anything else another process put at the path (a folder, a link, a FIFO, a socket, a file), but `node:fs` has no
atomic compare-and-remove, and a lock retaken between that check and the removal is removed too. A removal that fails
because nothing stood at the path is taken to leave the lock gone (its folder is the trace, and moving a trace while a
run holds it is unsupported), and one another run took since is left, not named. A lock that could not
be written or removed is named, for the lead to remove, and one whose path could not be looked at is named, to be
removed only if no run is in progress. A removal that fails for another reason than an empty path is named from the look
made before it, as the lock's descriptor is closed first: a lock removed and retaken between them is named too, which
is the unsupported case above (unlike a file this run wrote, which is looked at again). Folders are known as this run's by path, for the same reason: one
this run made, then another process removed and made again meanwhile, is taken for this run's and removed if empty. A
`ledger.jsonl` or `usage.jsonl` this run created, and removes again after a failed append, is known by path the same way:
it is removed only while the path names that file, and a file put at the path between that check and the removal is
removed too. `status` and the usage summary take no lock on a trace that does not exist, read nothing in it and create
nothing; if a writer creates the trace meanwhile, they read it once more under the lock, within the same wait, and if
that pass too finds no trace and the path stands again after it, they refuse (exit 4) rather than read it a third time. A
trace path that stands and leads to no folder (a link that leads nowhere, a link loop) is not a trace that does not exist:
they refuse it (exit 4), as the writers do. Limits:
the lock relies on the filesystem's exclusive create, which some network filesystems do not make atomic; `status` and
the usage summary need write access to an existing trace (on a read-only one they refuse, exit 4, rather than read
without the lock); on Windows a lock being removed while another process reads it can fail the next create with EPERM,
which refuses (exit 4) rather than proceed; a policy's typed references read the outcome store
beside the policy file
without that store's lock when the command runs on another trace (`--trace`), so a run recording into that store at the
same moment can make it unreadable for that instant, refused as an invalid policy (exit 2): run the command again; and a
run waits with `Atomics.wait`, so a program that calls the exported functions in-process blocks for up to 10 s on a
held lock (a `lockWaitMs` it passes must be a finite number of milliseconds, 0 or more, else exit 2; the wait is
measured on a monotonic clock, so a step of the wall clock does not stretch it). When writing a
ledger line by hand, end it with a newline: the adapter refuses an unterminated last line rather than append onto
it, and cannot tell a line written by hand from one an append failed to finish. The lead keeps a copy of the ledger
and changes it only once it knows where the last line came from. A line written by hand gets the missing newline if it
is a whole record, which changes no record, and is removed if it is part of one. A line an append failed to finish is
removed, even one that reads as a whole record, since an append can fail with only its newline unwritten; it can be one
only after a command's append to `ledger.jsonl` that wrote before it failed (a command whose message says nothing was
appended or nothing is recorded, or says no more of `ledger.jsonl` than that it cannot append to it, wrote nothing; any
other message leaves open whether it wrote: one that says `ledger.jsonl` was read back as it was before the append
follows an append that wrote nothing and one whose part was cut off alike). A line whose origin is not known is left as
it is, and the ledger stays refused.

## Replaying a decision

`decide` first keeps the policy it decides under, byte for byte, as `trace/policies/<sha256 of those bytes>.json`, and
then writes the decision. If the policy cannot be kept, or a file of that name holds something else, or that file or the
`policies` folder is a link, nothing is decided (exit 4) and what is there is left as it is. Commit the policy with the
decision. A policy given with `--policy` is kept too, all of it: a private path or a remark in it is then in the trace.
Only a credential-shaped line refuses it.

A decision file, and its ledger record, carry `decision-sha256`: the digest of the whole file, so of the request, the
policy's sha256, the decision and the Brief. The same inputs give the same digest; another policy gives another one,
also where the route and the Brief stay the same (`brief-fingerprint` then stays the same).

`replay(taskId, seq, { traceDir })`, exported by `route.mjs`, makes a stored decision again from its request, its kept
policy, the ledger before it and the usage readings with a time up to its own. It returns the file as stored and as made
again, and writes nothing. **A difference between the two means that the adapter or the inputs changed since, not that
the old decision was wrong**; compare them, nothing else reports it. A policy is read as `decide` read it: the decision
file says so (`policy-read-from`) where that was under `trace/policies/`, by whose place an archived revision keeps its
old rules. The policy's typed references are not resolved again; they were when it was decided. It cannot give the same
digest for:

- a decision whose words or figures the adapter has changed since: check out the adapter of its day (the commit that
  added the decision, or the one before);
- a request that was stored redacted;
- a decision before which a usage reading was pasted later with an earlier time.

`docs/evidence/README.md`, 'Policies of the first decisions', lists the decisions made before policies were kept, and
the six whose policy is lost.

**When the policy is edited between `decide` and `dispatch`.** `dispatch` refuses (exit 3, `the policy changed since
decision seq <n>`) even when the route and the Brief stay the same: a decision is dispatched only under the policy it
was made under. Any edit counts, a comment too, since the digest is of the file's bytes. Decide again, then dispatch the
new decision. An edit changes nothing for a unit already dispatched: `outcome` records it as before, and its re-route is
a new decision under the new policy. The other members of a speculative set that were not yet dispatched need a new
decision, and so they can no longer run beside the first: only a decision made after the outcome of the member already
dispatched is dispatched. One made before that outcome is refused until then, and after it too (`decide again with
previousResult first`). A decision recorded before `decision-sha256` existed is held to the older checks alone; it has a
digest neither in its file nor in its ledger record. Taken out of one of the two, the decision is refused (exit 4).

## Enforced vs advisory in this host

| Concern | Status | Where |
|---|---|---|
| Permissions, data classes, project stops | **enforced**: Gate 1 denies before anything else; a forbidden data class never reaches Gate 2. A request that declares no data class is invalid (exit 2): every dispatch transmits at least the objective and sources. A credential-shaped value anywhere in the request (the `tools/check_secrets.py` patterns, mirrored in `route.mjs` as `SECRET_PATTERNS` and drift-tested against it) denies every candidate at Gate 1 whatever data classes are declared: a brief never carries credentials. The scan finds never less than `check_secrets.py` finds, under any Python's Unicode version: the patterns are translated with Python's whitespace (JavaScript's, U+001C to U+001F and U+0085, and every code point this Node has unassigned), Python's two extra case partners of `i` under `(?i)` (U+0130, U+0131) and a word boundary wherever some Python's `\b` could be one; a construct the translation does not know is refused when `route.mjs` loads, and a test compares each piece with the python3 at hand over every code point. A key and its value are also read as the one line the decision file writes them on (`"password": "..."`), as `check_secrets.py` reads a line, and the unit as the Brief's branch hint it becomes (`build/<unit lower-cased>`). The reason names the pattern classes and the field paths, never the value (a path that is credential-shaped once its keys are joined is redacted); the decision file, stdout and the ledger keep a redacted copy of the request (`[redacted: <class>]`; two keys that redact alike are numbered, `#2`, so no entry is lost), and `inputs-sha256` is of that copy. A credential-shaped `taskId` or candidate id, a `taskId` that is credential-shaped once a sequence number follows it (it names `<id>-<seq>.json`) or a `difficultyTier` is exit 2 with the value redacted, since ids are printed and written as given; a policy, request or `--project-stop` that is not JSON is exit 2 without the text near the error, since a part of a credential matches no pattern and could not be redacted. `dispatch`, `status` and `outcome` refuse a credential-shaped task id, and `dispatch` a credential-shaped `--deviation` reason, which the ledger keeps as given. On the command line, any credential-shaped word (a file's path, an id, an option's name or value) is exit 2 before anything is read or written, since a word can be printed or written as given; every line `route.mjs` prints is redacted as `check_secrets.py` reads it (a path built from the working directory included), a file that cannot be read is named with its error code, not Node's message, which repeats the path, and an unexpected error is printed redacted with exit 1. An Outcome, a usage reading or a policy that holds a credential-shaped value is exit 2 and nothing is written: their fields are stored or printed as given (a policy's in a binding such as `harness: <id>@<version>`). A request, an Outcome, a usage reading, a policy or the project-stop state that nests objects and arrays more than 64 deep (`MAX_JSON_DEPTH`; the deepest JSON committed here nests 7 deep) is exit 2 the same way, named, before Gate 1 or any other step reads it, so the bound is the same for every shape and on every Node. Only a list with a hole, an index with no entry, is looked for before it (exit 2, named by its path): that check stops at a list's first missing index, where the depth walk and the credential scan read a list to its nominal length, holes included (GPT review of #193, round 53: R53-F2). And every file `route.mjs` writes (a decision file, `ledger.jsonl`, an Outcome's copy, `usage.jsonl`, `qualification-stats.json`) is checked line by line before anything of the operation is written, for a value no input check covers (a calibration run's `observations.json`) or a line joined from clean parts: one credential-shaped line is exit 2, nothing written; `route.lock` holds only a pid, a command, a time and an owner id, none credential-shaped. `dispatch` re-walks Gate 1 with the project-stop state the lead passes as `--project-stop` (required), never with the snapshot taken at decide time | `decide`, `dispatch` |
| Permitted effects | **enforced**: Gate 1 denies a `permittedEffects` entry that is empty, is longer than 4096 characters (as given, or once its characters that stand for several, such as `…`, are written out: an entry is never read in part), stacks more than 30 combining marks in a row or names a path outside the repository, at its start, in a later word or after a separator (`,` `;` `=` `:` `<` `>` `&` `、` `،` `؛` and the pipe, a `(` inside a word before a `/`, `\`, `~`, `.` or another bracket, a `+` but before a `/`, `(` or `$`): an absolute path, a drive, a UNC path or a URL, a home directory (`~/x`, `~user/x`, `~user`; a digit after `~` begins an amount past the entry's start: `~5`, `~5/6`, `~1,000`, `~40%`, `~ 5 lines`), a variable where a path begins (`$HOME/x`), a `${X}`, `$(x)` or `%X%` anywhere, or a `..`; one that names git's own directory (`.git` in any letter case, `.git.`, `git~1`, a pattern such as `.g*`), whose hooks and config run commands and are in no commit; and one with a control or invisible character, but for a zero-width joiner or non-joiner between two characters outside ASCII (as the entry is read, with full-width letters and `…` written out), which Persian file names and emoji have. A word is read without its quotes (backquotes too) and with its `{a,b}` groups expanded; a request whose entries together, or the groups in them expanded, pass 1000000 characters (each entry counts ten more than it has) is denied, and that reason is the request's and names no entry. Otherwise the first denied entry is the reason. File names with a `$` inside (`app/routes/$id.tsx`; at the root, write `./$id.tsx`) or brackets (`app/(auth)/[id]/page.tsx`, `app/(..)photo/page.tsx`, `app/routes/blog($lang).tsx`), `.github/`, `.githooks/`, patterns and a note after the path pass, but a note that names such a path (`(see https://...)`, `(the /api route)`, `(not .git)`) is denied with it, since the worker reads the note too; a note is read as the path is, so `(~ten lines)` and `(A:B ratio)` are denied as a home directory and a drive: write `about ten`, `A to B`; so are `(match Some(..))` and `(</div>)`, a `..` and a path from the root. Slashes alone between two words (`read / write`) are no path. The entry is text and the check no sandbox: `.` and `**` are the repository, a pattern with no leading `.` is taken not to match `.git`, other encodings (`%2e`) are not decoded, a path joined to a name by any other character, or by a `+` or a `(` as route files have them (`a.ts+/etc/x`, `a.ts($HOME/x)`), is not told from it, and a link that leads out is not followed | `decide`, `dispatch` |
| Capability qualification and fingerprint freshness | **enforced**: declared `qualified-for`, `qualified-at`, `expires`, `headroom-tested`; a profile qualifies from `qualified-at` (the start of that day, for a day) until `expires`: before `qualified-at` Gate 2 fails it (`qualified-at <date> not reached`), equality with `expires` is expiry, and a `qualified-at` not before `expires` is refused (exit 2); each date a calendar day (`YYYY-MM-DD`) or a time as above, or `null` (unqualified), else the policy is refused and Gate 2 fails the profile | `decide` |
| Difficulty tier (host-policy-5) | **enforced** under `"difficulty-tiers": "enforced"`: a declared `difficultyTier` below the mechanical floor is exit 2; Gate 2 passes a profile only at the request's tier or above; the required reviewer is walked at `review@T1`; the tier is printed (`DifficultyTier`) and recorded on the decision, the Brief and the ledger decision record, so `dispatch`'s recheck binds it. Whether the declared tier is honest is **the lead's duty** (the rubric in 'Difficulty tiers') | `decide`, `dispatch`, lead |
| Verification prerequisites | **enforced** structurally (host-policy-10): the policy's `verification-contracts` gives each verification name a contract, and a name with no contract blocks Gate 3, as does a category with no verification. A command contract is one or more alternatives, each an argv prefix and the exact `expect`; a check satisfies it only when its `command` is one plain argv (no operator, redirection, expansion, unquoted pathname pattern, brace or tilde, comment or control character, as a POSIX shell would read it) that starts with an alternative's argv, the words after it are what may follow it (the alternative's `extra-args`: nothing, operands only, one or more operands, or anything; an option is never an operand), and its `expect` is that alternative's, character for character. Text that names the verification satisfies nothing (`echo unittest` does not satisfy `unittest`). A review contract is satisfied by the required reviewer. Only a frozen copy of revisions 1-9 (a policy under `trace/policies/` with no contracts, with the content it was frozen with: a relabelled or edited copy is structural) keeps the archived text rule, a case-insensitive match of the name in a check's command or expect, so its goldens stand. A required review needs a reviewer drawn from the request's `candidates` (never the lead-direct profile) that passes Gate 1 and Gate 2 for the `review` category, with headroom checked against the review median, and has a price. The decision file lists each would-be reviewer's first failing gate under `review-candidates` | `decide` |
| Call slots (6 per task) | **enforced**: `used + 1 <= limit` in `decide` and again in `dispatch` | `decide`, `dispatch` |
| Same-profile repairs (1 per task) | **enforced**: counted from the ledger by identity (harness, provider, model, effort, config); renaming a profile in the policy does not reset them. Each member of a speculative set that would be a repair counts as one, so a set that does not fit the repairs left is not routed speculative. A task that has used more than a policy lowered since allows is blocked at Gate 4, while `outcome` still records how it ended; such a record's `repairs-allowed` (and `calls-limit`) is what was used, since a ledger record holds no more used than allowed | `decide`, `dispatch` |
| Reconcile first | **enforced**: `dispatch` refuses while an earlier dispatch of the task has no later outcome naming its dispatch seq, whatever profile either names, so two workers never own one task and no provider switch follows effects of unknown acceptance (SKILL.md 'Hard prohibitions', spec-v2 §7, §12). The other members of the same speculative decision are the only exception | `dispatch` |
| Deadline | **enforced**: `now` strictly before; capped at 12 h from the task's first ledger event (the policy's `deadline-per-task-hours`, counted exactly in milliseconds from the value as written and rounded down, so the cap is never later than the policy allows), the millisecond written being the one compared | `decide`, `dispatch` |
| Pre-dispatch recheck | **enforced**: `dispatch` re-runs Gates 1-5 on the stored request with the current policy, `now` and project-stop state; a decision file whose request does not hash to its `inputs-sha256`, whose `difficulty-tier` is not its ledger decision's (or is no tier), whose `brief-fingerprint` is not that decision's, or whose Brief does not hash to its `brief-fingerprint`, was edited after it was decided and is refused (exit 4; decide the task again). An edited request, tier or `brief-fingerprint` also tells no outcome, nor does such a file with its `ledger-seq` taken out (it still holds the digest only `decide` writes: it is read as a hand-walked file only as decided, with the tier and Brief of one of its task's ledger decisions): that decision's outcomes count as `unknown`, `rate` prints a `FLAG` line naming the file, a policy citing one of them is invalid, and every other task goes on as before. Where another file holds the same decision as it was decided (a backup copy beside the edited one), the outcomes count by that file and the `FLAG` line says so. A file at no recorded decision's ledger seq, as a `decide` stopped before its ledger record leaves one, tells no outcome either; where its task has recorded decisions and none has its tier and Brief, its `FLAG` line says that it is no recorded decision, and not that it was changed. A decision file that a version before the review of f926e30e wrote for a library caller whose request held a `Date` or another object JSON writes as something else reads as edited too. The digest tells an edit, not one that writes it anew, and the ledger holds no category to check one against; the decided profile must still be eligible and still the route's choice, and the recomputed Brief must have the decided brief fingerprint, so the worker is never handed an allowance (calls, attempts, deadline, cash) that no longer matches the task (gates.md 'Qualification, freshness and pre-dispatch binding' items 3-4). A host deviation is bound the same way: it is handed the decided Brief, so its record carries that fingerprint, the same comparison refuses it when the Brief changed, and its same-profile repair status must match the decided profile's, since the Brief's `attempts` assume it (re-review finding R3-1). A decision record with no decision file behind it is unknown evidence and is refused | `dispatch` |
| Lead-direct profile | **enforced**: the lead profile is walked only as `direct`, eligible up to `direct-max-tokens` (Gate 5); `dispatch` refuses it as a delegated worker, `--deviation` or not | `decide`, `dispatch` |
| Isolation | **enforced as a lower bound**: `worktree+branch` for delegated work, and a request's `requiredIsolation` only raises it (`none` leaves it as it is); a stronger requirement than the host's capability is denied at Gate 1 | `decide` |
| Cash | **advisory**: the conservative bound (tokens x output rate) is computed, recorded and printed, never a cap. The Uncertainty line always says `cash: estimate only, no host accounting (subscription); not a strict cap`. The Brief's `allowance.cash` and a speculative set's `shared-budget.cash` (also that decision's `all-in-bound-usd`) are the computed bound rounded **up** to four decimals, never to the nearest, so a positive bound is never handed on as less: one token at $20 per million is $0.00002 and a Brief of $0.0001, not $0 (GPT review of #193, round 47: R47-6). The bound they are rounded from is exact, the sum of its parts, each a count of tokens at a price as written, so a bound of four decimals is handed on as itself: the double sum of $0.64 and $1.00, 1.6400000000000001, was handed on as $1.6401 beside an `all-in-bound-usd` of 1.64 (thirteenth break test of #193: F11). A candidate's bounds and a direct or delegate decision's `all-in-bound-usd` are shown to the nearest $0.0001, each rounded a half up from its exact value, so a direct candidate's work bound is its all-in bound (fourteenth break test of #193: H2; before, the parts were rounded from their doubles: $0.00015 showed work 0.0001 beside an all-in of 0.0002), and the Reservations line to the cent | `decide` |
| Cash markers (Holdshort Item 4) | **written**: Item 4 is accepted upstream (2026-10-18): a `null` cash counter or spend is conformant only beside its `estimate-only` marker. While `host-policy.json`'s `accounting.mode` is `"estimate-only"`, every record the adapter appends carries `counters["cash-basis"]: "estimate-only"` beside its `null` `cash-spent` and `cash-cap`. An Outcome whose `evidence.actual-spend` is `null` and that names no basis (absent or `null`) is stored (`trace/outcomes/<task>-<seq>.json`) with `evidence["actual-spend-basis"]: "estimate-only"`. A supplied `"estimate-only"` is kept, any other basis is refused (exit 2, the only value upstream accepts), a `null` basis is never stored, and a non-null spend gets no marker. The outcome record carries the stored basis as `actual-spend-basis`, beside `tokens`. Decision files and `status` keep the six §10.5 counters. The ledger is append-only, so lines written before the markers stay unmarked, and `conform_spec.py --record` keeps refusing them | `decide`, `dispatch`, `outcome` |
| Usage windows | **enforced when configured**: fresh reading required; projection against stop-at - lead-reserve in decide and dispatch. Gate 4 fails a candidate with no reading at or before `now`, a reading older than `reading-max-age-minutes`, a window reset since the reading, or a projection over any window's limit, counting the `usage-tokens` of every dispatch the reading does not hold (recorded after it, or in flight from before it). `dispatch` re-checks at its `--now` against the decision's `usage-tokens` and those dispatches (section 'Usage windows') | `decide`, `dispatch` |
| Unknown price | **enforced, by host choice**: a profile whose model has no price fails Gate 4 (`unknown price for <model>: the bound cannot be computed (no silent zero)`), though cash is not a cap here (friction item 15). So does a bound whose work, review or overhead part is a positive count of tokens at a positive price that a double underflows to $0 (one token at `5e-324` per million): `the <part> bound for <model> underflows to $0 (<n> tokens at $<rate> per million output tokens, the price of <whose>: a positive cost): it cannot be bounded (no silent zero)` (GPT review of #193, round 48: R48-6; before, its Brief carried `allowance.cash` 0). A price of 0 is a bound of $0, as written | `decide` |
| Human gate | **enforced**: a `human-gate` other than `none` in the policy's `host-opt-ins` binds every request; a request naming another one, `none` included, is exit 2. Where the policy sets none, a request asks for its own (spec-v2 §8.2) | `decide` |
| Speculative and nested delegation | **off by default**: speculative needs the opt-in, the policy's or the request's own `hostOptIns` for its task, plus `uncertainty: "high"`; a request's `max-nesting-depth` is held to the policy's; a `hostOptIns` key that is no opt-in is exit 2; a nested opt-in is refused with a note, because this host cannot produce or enforce a NestedBrief (§14) | `decide` |
| Speculative shared budget | **enforced** when opted in: the decision record stores the set's `shared-budget.calls` as `speculative-calls`; `dispatch` refuses once the decision has that many dispatches, and refuses any profile outside the set, `--deviation` or not (spec-v2 §8.4) | `decide`, `dispatch` |
| Counters across task-id renames | **the lead's duty**: the adapter keys every counter by `taskId`, so a renamed task would start from zero. Never rename a task to get slots back (spec-v2 §11.9) | lead |

## Difficulty tiers (host-policy-5)

Host-policy-5 adopts Holdshort's difficulty-tiers proposal (`docs/proposals/difficulty-tiers.md` on Holdshort
main, PR #100, merged 2026-10-18 by the operator): Items 1-3 and 5 in the adapter and the policy. Item 4 (calibration
run 4, the T3 cells) is a later unit. The proposal is the specification; where it leaves a choice the lead's
decisions D1-D9 bind (section 'How the tiers proposal was applied'). The proposal's own status line still reads "draft
proposal, not normative" and says that until an independent review accepts it "hosts MUST NOT emit or require" its
fields; its review record shows revision 2 as `pending delta review`. This host emits and requires them anyway, on the
operator's decision to merge PR #100 without the delta review and the lead's D1-D9 (policy finding 7, friction item
22). A policy turns the rules on with the top-level
key `"difficulty-tiers": "enforced"`; any other value is invalid (exit 2), and without the key a policy is untiered
and the adapter behaves exactly as before: no `DifficultyTier` line, no `difficulty-tier` field, Gate 2 per category.
One exception: `rate` splits a calibration observation that carries a tier under any policy (D8, below).
The fixtures host-policy-1..4 are untiered, so every golden and every assertion on them is unchanged.

**The tier scale** (proposal Item 1, quoted). "Three tiers, the same names for every category, with **predicates per
category**: 'edit set' is meaningful for the building categories only, so each category defines its own T1 and T3
tests and T2 is what is neither. A tier is a property of the **request**, declared by the host and recorded. It is not
an estimate of tokens and not a price."

| Category | T1 (all hold) | T3 (any holds) |
|----------|---------------|----------------|
| `fix`, `build-core`, `build-ui`, `build-tests` | the edit set (`permitted-effects` minus the architecture map) is at most two files in one module; the cause, or the rule, is named in the request; the acceptance checks run on an existing harness | the edit set spans more than three files or more than one seam; the cause is unknown; the acceptance checks need a new harness; the edit set includes the code that handles credentials, persistence, concurrency or an external service (the data class alone does not trigger it); `uncertainty` is `high` |
| `pin-tests` | one rule, one existing harness, one test file | the rule spans two modules, or the harness does not exist (a fake, a recorder, a process boundary) |
| `review` | one module against its own specification section, with the shipped tests as the harness for reproductions | two or more modules and their seam, where a finding can exist only in the interaction; or no shipped harness for reproductions; or the specification is incomplete and the review must say what it would have to say |
| `research-collect` | the unknowns are enumerated and each names its owning page; the budget is under ten pages | an unknown with no known owning page; a contradiction between primary sources to resolve; a budget over thirty pages |
| `docs-mechanical` | always T1 | never |

"T2 is a request that is neither T1 nor T3 in its category."

**The request declares its tier; the adapter enforces a floor** (D3, proposal Item 1 rules 1-2). The request carries
`difficultyTier: "T1" | "T2" | "T3"` (any other value is exit 2, under any policy). The floor: `T3` when
`uncertainty` is `"high"` or the edit set has more than three files; `T2` when it has exactly three; `T1`
otherwise; `docs-mechanical` is always `T1`. The edit set is `permittedEffects` without the entries ending in
`ARCHITECTURE.md`. It is counted in files, not entries. An entry with a
pattern (`*`, `?`, `{a,b}`), a folder's closing slash (`src/`, `src/:`, Go's `pkg/...`) or `.` alone reads as more than three, since the text does not say
how many it names. An entry naming several paths counts each item between commas, semicolons or `|`, and each piece that
ends as a file name does (`b.ts`, not `v1.2`); a note in parentheses counts only the files it names with a slash
(`(and src/b.ts)`, not `(uses req.body)`), and reads as more than three where it names a pattern or a folder by its
slash (`(and src/lib/)`, `(and src/*.ts)`, `(and src/file?)`, and so a question about a word with a slash, `(and/or?)`) or `**`; a tag such as `<br/>` or `<Header/>`, the `w/` of
`w/ tests` and a pasted list's leading `* ` are neither. That holds whatever punctuation follows it. An entry Gate 1 denies for its length reads
as more than three. What the text does not tell reads as one file, the lead's to judge: a folder
without the slash, names without an extension separated by spaces, a file a note names alone, and `[...]`, which file
names use. The floor reads only those structural fields: the rest of the predicates (a named cause, an
existing harness, one seam) are the lead's to judge. A declared tier below the floor is an invalid request, naming
both and the reason:

```
route.mjs: invalid request: difficultyTier T1 is below the floor T3 (edit set of 5 files, more than three); a declared tier above the floor is accepted as given, one below it never
```

A declared tier at or above the floor is accepted as given: the host may know the task is harder than it looks, never
easier. An undeclared tier reads as the proposal's default, `T3` for a high-risk category (`build-core`, `review`,
`fix`) and `T2` for every other one, raised to the floor if the floor is higher. Under an untiered policy a
`difficultyTier` is checked for form only (no floor), and the Uncertainty line then carries `difficulty tiers: not
enforced by this policy`; nothing else changes.

**Gate 2 reads the tier** (D4, proposal Item 3). A profile passes for the request's category only when it holds the
category at the request's tier or above: a qualification at tier k covers every lower tier, and a bare entry reads
`@T1`. The reason names both, `<id> not qualified for <category>@<tier> (holds <category>@T<j>)`; a profile holding
nothing of the category keeps `<id> not qualified for <category>`. Nothing else in the gates changes. An empty
eligible set at the request's tier stays `blocked` (no new route, no `recommend-escalation`), and the existing hint
(`not among candidates: ... would pass all five gates`, the decision's `eligible-outside-candidates`) names a profile
outside the candidates that would pass (friction item 21).

**The required reviewer is walked at `review@T1`** (D5). The reviewer of a `build-*` or `fix` unit is chosen as
before, with Gates 1-2 for the `review` category at the review median. Under an enforced policy that walk requires
`review@T1`, whatever the unit's tier: the review of a unit is its own request when the lead dispatches it, with its
own declared tier. The alternative, walking the reviewer at the unit's tier, would block every T2 and T3 unit until a
`review@T2` or higher profile exists; the lead set it aside. The review the lead dispatches declares its own tier, and
under host-policy-5 a review above T1 has no delegate (below).

**Printed and recorded** (D6, proposal Item 1 rule 3). Under an enforced policy the decision text carries
`DifficultyTier: T<k>` directly after the unchanged `Difficulty` line (its enum stays `trivial | moderate |
high-or-ambiguous`), and `difficulty-tier` is recorded on the decision file's `decision`, on the Brief (additive,
spec-v2 §13; `conform_spec.check_brief` checks required keys only) and on the ledger decision record (additive, as
`usage-tokens` is). The Brief's field is inside its fingerprint, so `dispatch`'s pre-dispatch recheck binds the tier:
a decision made under host-policy-5 dispatches as decided. A decision taken under an untiered revision cannot be
dispatched under an enforced one: its recomputed Brief gains `difficulty-tier`, and `dispatch` refuses with `the
Brief changed since decision seq N; decide again (changed: difficulty-tier)`, even where the route is unchanged. Decide
such a task again. The ledger held no pending decision when host-policy-5 landed: at the base commit (`69b8e3f`)
every task's latest decision was blocked or followed by a dispatch (`sr-policy-3` seq 2 is a delegate decision with
no dispatch, superseded by seq 3, and `dispatch` acts only on a task's latest decision); the suite asserts it on the
ledger frozen at that commit.

**The learning loop and `rate`** (D7, D8). Under an enforced policy the outcome streams are per (profile, category,
tier): `qualification-stats.json` keys read `fix@T1`, the demotion proposal `demote <profile> from <category>@T<k>:
...` and the qualify proposal `qualify <profile> for <category>@T<k>: ...`. An outcome counts in the category of
the decision its dispatch was made under, under any policy, and at that decision's tier under an enforced one; a
decision without a tier (every one before host-policy-5) counts at `T1`. Under an untiered policy the streams are per
(profile, category), so outcomes at different tiers count in one stream: a profile's `verification-failed` outcomes at
`T1` and then at `T2` propose `demote <profile> from <category>` (twentieth break test of #193: H6). The category was
the task's latest decision's until the thirteenth break test of #193
(F7): a fix decided at T2, dispatched and accepted, then the same task decided as a review, counted `review@T2`, a
pair no decision had, and a reference to it loaded as a review and was refused as the fix it was. Both are read from
that decision's file, as a typed reference reads them (below): the file at its ledger seq, or, for a dispatch written
before `decision-seq`, the task's hand-walked file when that decision is the task's first decision and its one decision
with no file at its ledger seq (fourteenth break test of #193: H1; GPT review of #193, round 55: R55-F1), and the file
names that decision's Brief and no other decision file's or ledger decision's (GPT review of #193, round 56: R56-F1 and
its class); a file at the
decision's ledger seq tells it only when it names the Brief that decision records, as the reference check requires
(R48-2; GPT review of #193, round 56, the class of R56-F1: learn read such a file at its tier, so the outcome counted at a
tier no citation of it could name). An outcome no such file
tells (its decision's file gone, or naming another Brief, a later decision's even where the task has a hand-walked file, a hand-walked decision
beside another with no file, a hand-walked file naming another decision's Brief, an outcome with no dispatch) counts under
`unknown`, as one whose task has no decision file does, and enters no proposal (thirteenth break test of #193: F9;
before, the task's latest decision file stood in, so such an outcome counted at a later decision's tier while its
reference was refused). A
calibration observation's task object (`pin`, `fix`, `review`) may carry `"tier": "T2" | "T3"` (run 4 will); its
`CALIBRATION` line then reads `<category>@T<k>` and counts apart. Runs 1-3 carry none and print as before. The split
applies under any policy, tiered or not: an observation's tier is a fact of the cell, not of the policy, so under an
untiered policy a tiered observation also prints `<category>@T<k>` and is not counted in the bare line. Before
host-policy-5 such an observation counted in the bare line; no committed trace holds one, so no untiered output
changes (the lead may gate the split on an enforced policy instead, if D1 is read as overriding D8).

**The lead's declaration rubric.** Before declaring T1, the lead checks, per category (a request that fails a T1 check
is T2, and one that meets any T3 test in the table is T3):
- `fix`, `build-core`, `build-ui`, `build-tests`: the edit set is at most two files in one module; the objective names the cause or the rule; every acceptance check runs on a harness that already exists; the edit set holds no credential, persistence, concurrency or external-service code; `uncertainty` is not `high`.
- `pin-tests`: one rule, one test file, a harness that already exists (no new fake, recorder or process boundary).
- `review`: one module, reviewed against its own specification section, with the shipped tests as the harness for reproductions.
- `research-collect`: every unknown is enumerated with the page that owns it, and the budget is under ten pages.
- `docs-mechanical`: always T1, and declared: an undeclared request reads T2, which no delegate holds.

A request whose tier turned out wrong is a lesson for this rubric, recorded in the lead's notes, never an edit to the
ledger (proposal 'Non-goals').

**The re-declaration table** (D9, proposal Item 2 rule 2). Bare entries read `@T1`. That is the honest reading of the
calibration-derived qualifications, whose cells are T1 by the table above; for the production-derived ones
(`cc-opus-high`, `cc-fable-high`, `cc-fable-xhigh`) it would narrow them, so host-policy-5 re-declares each at the tier
of the units that produced it, as Item 1 would have declared them ("would be T<k> by the table": they were not declared
at the time, and they are sizing information, never calibration evidence). The three re-declared profiles take
`qualified-at` 2026-10-18 and keep the reviewer `host-declared (lead), not independent`.

| profile | entry | evidence line (in addition to the lines the profile already carries) |
|---|---|---|
| `cc-opus-high` | `build-core@T3` | `build-core@T3: pre-adapter units U1-U5 of github-sign-in (28 builds, RUN.md), multi-file units with new harnesses, would be T3 by the table; host-declared (lead), not independent` |
| `cc-opus-high` | `build-ui@T3` | `build-ui@T3: accepted outcomes sr-policy-2 seq 3, sr-policy-3 seq 5, sr-policy-4 seq 4 (five files), sr-ci-item4 seq 3 (nine files), would be T3 by the table` |
| `cc-opus-high` | `build-tests@T3` | `build-tests@T3: pre-adapter test units of U1-U5 (RUN.md), new harnesses (fakes, recorders), would be T3 by the table; host-declared (lead), not independent` |
| `cc-opus-high` | `review@T1` | `review@T1: accepted outcomes sr-host-review seq 3, sr-host-rereview1 seq 3, sr-host-rereview2 seq 3 (one module against gates.md with the shipped tests), would be T1 by the table; calibration-1..3 review PASS` |
| `cc-opus-high` | `fix@T2` | `fix@T2: accepted outcomes sr-host-fix1 seq 4, sr-host-fix2 seq 4 (three files, one module, cause named by the findings, existing harness), would be T2 by the table; two passes at T2 (rule 2.3)` |
| `cc-opus-high` | `research-collect@T2` | `research-collect@T2: 26 research runs this session (RUN.md), 20-page budgets with enumerated unknowns, would be T2 by the table (budget over ten pages); host-declared (lead), not independent` |
| `cc-opus-high` | `pin-tests` (bare) | unchanged (calibration-derived) |
| `cc-fable-high` | `fix@T2` | `fix@T2: U5 fix rounds 3 and 4 (wf_1fcbe585-d1e, wf_7f80ebc5-5a8; src/main/github-signin.ts, its tests and fixtures: three files, cause named by the findings), would be T2 by the table; host-declared (lead), not independent` |
| `cc-fable-high` | `review@T1` | `review@T1: U5 review and re-review rounds (wf_1fcbe585-d1e) and accepted outcome gsi-u5-rereview4 seq 3 (one module with the shipped tests), would be T1 by the table; calibration-1..3 review PASS` |
| `cc-fable-high` | `pin-tests` (bare) | unchanged |
| `cc-fable-xhigh` | every category it holds, `@T3` (`build-core@T3`, `build-ui@T3`, `build-tests@T3`, `review@T3`, `fix@T3`, `docs-mechanical@T3`, `research-collect@T3`, `pin-tests@T3`) | one line per entry: `<category>@T3: the lead-direct profile integrates every unit of every tier and fixes inline (U1-R11 d4c4bdb, U2-R15 d37652e); host-declared (lead), not independent; eligible only below direct-max-tokens` |
| `cc-haiku-high` | `fix` (bare) | the added line `fix-x2-1 seq 3 accepted (five files, src/main and tests), would be T3 by the table: one pass at T3, not a qualification (rule 2.3)` |
| every other profile | unchanged, bare | nothing added |

**The routing consequence** (host-policy-5). `decide` on the live policy (feature-off derivative, as the tests use;
the model id elided) prints, for a `fix` of 193000 tokens declared `T1`:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $3.19 conservative all-in bound, estimate only (work $0.10 + review $2.09 + brief overhead $1.00)
```

The same as host-policy-4: `cc-haiku-high` holds `fix` bare (T1), and the required reviewer `cc-sonnet-xhigh` holds
`review` bare (T1). Declared `T2`, only the `fix@T2` holders pass, and `cc-opus-high` is the cheaper:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T2
Route:             delegate
Profile:           (cc-opus-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $6.95 conservative all-in bound, estimate only (work $3.86 + review $2.09 + brief overhead $1.00)
Gate walk (per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 193000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  gate 2: cc-fable-max not qualified for fix
  cc-fable-high    delegate  eligible, all-in $12.74
  cc-fable-medium  delegate  gate 2: cc-fable-medium not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  gate 2: cc-opus-max not qualified for fix
  cc-opus-xhigh    delegate  gate 2: cc-opus-xhigh not qualified for fix@T2 (holds fix@T1)
  cc-opus-high     delegate  eligible, all-in $6.95
  cc-opus-medium   delegate  gate 2: cc-opus-medium not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  gate 2: cc-sonnet-xhigh not qualified for fix
  cc-sonnet-high   delegate  gate 2: cc-sonnet-high not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: cc-sonnet-medium not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: cc-sonnet-low not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  gate 2: cc-haiku-high not qualified for fix@T2 (holds fix@T1)
  cc-haiku-medium  delegate  gate 2: cc-haiku-medium not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: cc-haiku-low not qualified for fix; context: 193000 tokens not below headroom-tested 175000 on cc-haiku-low
```

Undeclared, a `fix` reads `T3` (a high-risk category). No delegate holds `fix@T3`; `cc-fable-xhigh` does, as the
lead-direct profile, eligible only below `direct-max-tokens`, so it fails Gate 5:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T3
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
Gate walk (first failing gate and reason per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 193000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  gate 2: cc-fable-max not qualified for fix
  cc-fable-high    delegate  gate 2: cc-fable-high not qualified for fix@T3 (holds fix@T2)
  cc-fable-medium  delegate  gate 2: cc-fable-medium not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  gate 2: cc-opus-max not qualified for fix
  cc-opus-xhigh    delegate  gate 2: cc-opus-xhigh not qualified for fix@T3 (holds fix@T1)
  cc-opus-high     delegate  gate 2: cc-opus-high not qualified for fix@T3 (holds fix@T2)
  cc-opus-medium   delegate  gate 2: cc-opus-medium not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  gate 2: cc-sonnet-xhigh not qualified for fix
  cc-sonnet-high   delegate  gate 2: cc-sonnet-high not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: cc-sonnet-medium not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: cc-sonnet-low not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  gate 2: cc-haiku-high not qualified for fix@T3 (holds fix@T1)
  cc-haiku-medium  delegate  gate 2: cc-haiku-medium not qualified for fix@T3 (holds fix@T1); context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: cc-haiku-low not qualified for fix; context: 193000 tokens not below headroom-tested 175000 on cc-haiku-low
```

A `fix` whose `permittedEffects` hold five files has the floor `T3`, so declaring it `T1` is the invalid request quoted
above. A `review` of 209000 tokens declared `T1` routes as under host-policy-4:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-sonnet-xhigh, claude-code-workflow-subagent, anthropic, <model>, xhigh, workflow-subagent/structured-output@1)
Reservations:      $3.09 conservative all-in bound, estimate only (work $2.09 + review $0.00 + brief overhead $1.00)
```

Undeclared, a `review` reads `T3`, which only the lead-direct profile holds: blocked, every delegate failing Gate 2
with `<id> not qualified for review@T3 (holds review@T1)` or `not qualified for review`:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T3
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
```

A `build-ui` request of 250000 tokens, undeclared, reads `T2` (normal risk); `cc-opus-high` holds `build-ui@T3`:

```
Difficulty:        moderate
DifficultyTier:    T2
Route:             delegate
Profile:           (cc-opus-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $8.09 conservative all-in bound, estimate only (work $5.00 + review $2.09 + brief overhead $1.00)
```

A `docs-mechanical` request declared `T3` is above its `T1` floor, so it is accepted as declared. The only
`docs-mechanical@T3` holder is `cc-fable-xhigh`, direct only: at the 92000-token median the route is blocked
(`cc-haiku-low not qualified for docs-mechanical@T3 (holds docs-mechanical@T1)`); at 15000 tokens or fewer it is
`direct` to the lead.

```
Difficulty:        trivial
DifficultyTier:    T3
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
```

So under host-policy-5 a T1 request routes as under host-policy-4, a `fix` or `research-collect` request at T2, and a
`build-*` request at T2 or T3, goes to `cc-opus-high`; a `fix`, `review`, `pin-tests` or `research-collect` request at
T3, and a `review`, `pin-tests` or `docs-mechanical` request at T2, is blocked until a calibration run qualifies a
profile there (run 4 adds T3 cells, not T2: a T2 request then routes to the cheapest profile qualified at T3). The default matters: an undeclared `pin-tests` or
`docs-mechanical` request reads `T2`, and every holder of those categories is bare (T1), so it is blocked; declared
`T1` it routes to `cc-haiku-low` as before. The lead declares every request's tier.

## Calibration-first evidence (host-policy-6)

Host-policy-6 adopts Item 1 of Holdshort's calibration-first onboarding proposal
(`docs/proposals/calibration-first-onboarding.md` on Holdshort main, PR #102, merged 2026-10-18 by the operator): no
hand-declared qualification. Every `qualified-for` entry is backed by a typed evidence entry, and the adapter's
validator resolves typed production references against the outcome store. Items 2-4 (the kit under one path, the
shared subject pack, the evidence-folder CI check and the generated qualification table) are upstream units that
follow. The proposal is the specification; where it leaves a choice the lead's decisions E1-E7 bind (section 'How
the onboarding proposal was applied'). Revision 5's difficulty tiers stay in force: the proposal's Item 1.4 says the
two proposals' re-declarations are one revision when both land; here they are two consecutive revisions, and this one
rewrites revision 5's production-derived entries into the typed form or drops them.

Like the tiers proposal, this one still opens with its draft status:

> Status: **draft proposal, not normative; revision 2 after the independent review of 2026-10-18 (Request Changes on c53cd77).** Nothing in `skills/` is amended by this document. If accepted after independent review (plan §15), the items below would become one additional host-policy validation rule, one new tools path holding the calibration kit, one evidence-folder contract with a CI check, and an additive host-policy field; until then hosts MUST NOT emit or require them.

and its review record ends with `| 1-5 (revision 2) | pending delta review | — | — |`. This host requires typed
evidence anyway, on the operator's decision to merge PR #102 and the lead's E1-E7 (policy finding 2 of host-policy-6;
friction item 22 applies to this proposal as it did to the tiers one).

**Two typed evidence forms** (E1). A profile's `evidence` may carry:

- (a) the **grade entry**, as before: `calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)`, a tierless
  entry read `@T1`;
- (b) the **typed production reference**: `outcome: <task-id> <category>[@T<k>] accepted <ISO date> (<path>)`,
  optionally followed by `; <note>`. `<path>` is the outcome file the host writes, `trace/outcomes/<task>-<seq>.json`,
  relative to the policy file's directory, never to `--trace`, so a test's temp trace does not interfere and an
  upstream copy of the policy with its trace resolves. The path **cannot leave the policy file's directory**: a `..`
  that climbs out of it (`../x/trace/outcomes/...`, `trace/../../x/trace/outcomes/...`) or a symlink that points out
  of it is refused (exit 2, `<path> leaves the policy file's directory <dir>`), whether or not the file is there, so
  a store that is never committed with the policy, such as a temp trace, cannot back a qualification (sr-policy-6 fix
  round 1, F1); a `..` that stays inside is only a spelling. `<ISO date>` is a day, `YYYY-MM-DD`.

Any evidence line that starts `outcome:` is checked for form from the policy alone (the literal `accepted`, a tier
T1-T3, a category the policy has, a calendar day, a relative `/`-separated path naming `outcomes/<task-id>-<seq>.json`)
and then **resolved**: the file must lie inside the policy file's directory (F1), exist, parse as a §10.3 Outcome of
that task, be `accepted`, be owned by the referencing profile, be the **latest outcome record of its dispatch** (one
outcome per dispatch, spec-v2 §10.5 and decision-trace.md §4, the rule `rate` counts by: a later outcome record for
the same dispatch supersedes it whatever its value, and the reference is refused as `<path> is superseded by outcome
record <task> seq <n> (<value>) for the same dispatch (seq <d>)`; F2), be **backed by its outcome record** `<task> seq
<seq>` in the store's `ledger.jsonl` (that record must exist, answer a dispatch of the referencing profile recorded
before it, as `outcome` records one, and agree with the file on its result, its owner and its
`original-brief-fingerprint`: a record answering a later dispatch is refused as `<path>'s outcome record <task> seq
<seq> answers dispatch seq <d>, recorded after it`, GPT review of #193, round 49: R49-2; an Outcome file written into `outcomes/`
with no record behind it, or edited after `outcome` wrote it, is refused; GPT review of #193, round 47: R47-3; and
that Brief must be the one its dispatch was handed, so a record and file that agree on another decision's Brief are
refused as `<path>'s outcome record <task> seq <seq> names another Brief than dispatch seq <d>, the dispatch it
answers`; round 48: R48-1), have
been recorded on that day (the Outcome's own `ts`, which must then be a time the adapter reads, else its outcome
record's; this host's Outcomes carry no `ts`, and `outcome` refuses one that is not a time on its record's day), and the decision its dispatch was made
under must be in that category (its decision file under the store's `decisions/`, as `categoryMap()` reads it; the
task's latest decision until the thirteenth break test of #193: F7, refused as `<task> was decided as <category>, not
<category>, at decision seq <n>, which its dispatch seq <d> was made under`). The decision behind the
reference is the one its dispatch names (`decision-seq`, written on every dispatch since that field): it must be an
earlier decision record of that task in the ledger, the Brief the dispatch carries must be that decision's, and its
decision file must be in `decisions/` at that ledger seq with the same Brief; two decision files at one ledger seq that
differ in their Brief are refused like two that differ in category or tier, a decision file whose `brief-fingerprint`
is neither 64 lowercase hex digits nor `null` is refused as such, as a ledger record's is, though a decision file
without the key reads as `null`, where a ledger record without it is not read (sixteenth break test of #193: H1;
before, two such files byte for byte the same were refused as different decisions, and a hand-walked one whose value
was `""` was said to name a Brief; the seventeenth's H4 found "64 hex digits" and "as a ledger record's" wider than the
code), and the category checked above and the tier
checked below are that decision's (GPT review of #193, round 48: R48-2; before, a `decision-seq` naming no decision
fell back to the task's latest decision). A dispatch written before `decision-seq` stands for the task's latest
decision before it (there must be one), and its category and tier are that decision's file's, at its ledger seq; a
hand-walked decision has no such file (its file
names no ledger seq), and that hand-walked file stands for it only when it is the task's first decision and its one
decision with no file at its ledger seq, as for the committed `sr-host-build`, `sr-host-review` and
`gsi-u5-rereview4`; otherwise
the reference is refused, since the task's other files do not tell that decision's tier (GPT review of #193, round 49:
R49-3; before, the task's latest decision file stood for every such dispatch, so an outcome of a first decision at T2
was cited, and counted, at a later decision's T3). A decision recorded after it has its own file, which tells its own
tier, so deciding such a task again leaves the reference resolved (fourteenth break test of #193: H1; it was required to
be the task's one decision in the ledger, so one `decide` of `sr-host-review` made `cc-opus-high`'s reference to it
unresolvable, and every later command, on any task, exited 2). The hand walks predate the adapter, so a hand-walked file
is its task's first decision's and stands for no later one: that a decision is the task's one without a file says
which files are there, not which decision the hand-walked file is, and with the first decision filed and hand-walked
alike, a later decision whose file went missing was read at the first decision's tier, counted and cited at T2 and
refused at its own T3 (GPT review of #193, round 55: R55-F1). A hand-walked file names no ledger seq, so the Brief it
names is what ties it to a decision: it stands for the first decision only when it names the Brief that decision records
and no other decision file of the task names it, nor another of its decision records in the ledger. A copy of a later decision's file, with the first decision's file gone,
was read at the later decision's tier, counted and cited at T3 and refused at the first decision's own T2, since the
Brief was read for the duplicate check and then dropped; it is now refused, and a copy whose Brief a later decision's file
names too is refused as not telling which decision it is (GPT review of #193, round 56: R56-F1), as is one whose Brief a
later decision's ledger record names, though that decision's file was edited to another since (the same copy, read at
the later decision's T3 before: GPT review of #193, round 56, the class of R56-F1). A hand-walked file that
names no Brief, as the committed three do, stands only for a first decision recorded without one: route.mjs dispatches
only under a decision that records its Brief, so every dispatch under that decision was written by hand. That such a
file is its task's first decision's, and not a later one's, is a trust assumption, the hand walks' own record, not a
proof, and route.mjs does not check it: where a later decision of the task records no Brief either, a Brief-less copy
of the later decision's file, with the first decision's file gone, stands for the first decision when both record the
same difficulty tier, or none. A hand-walked file that declares another tier than the ledger records for the first
decision is refused (before, such a copy stood at its own tier: fifteenth break test of #193: H3). The tier on a reference is
the host's declaration: when the task's decision carries `difficulty-tier` the two must match; when it does not (every
decision before revision 5) any declared tier is accepted, and the line must then say `would be T<k> by the table`.
A bare reference reads T1. An unresolvable reference is an invalid policy: exit 2, the reason naming the profile and
the entry, from every command (`decide`, `dispatch`, `outcome`, `status`, `rate`, `usage`; E7). `computeDecision`,
exported, checks each value it is given as the reader of that value checks it: the policy object as `loadPolicy` does, a
typed reference by its form only (it is resolved against the policy file's directory, which only `loadPolicy` knows);
each reading as `usage.jsonl`'s reader reads a line, nested at most 128 deep (`MAX_TRACE_JSON_DEPTH`), then a usage
reading; and the request as `decide` reads it, nested at most 64 deep (`MAX_JSON_DEPTH`), its `previousResult`
counted from that Outcome's own top, so an Outcome as deep as `outcome` stores is read. A policy changed after
loading, or never loaded, and a reading or a request its reader would refuse are refused (exit 2) with the reader's
reason: not met as a TypeError where a value is used (thirteenth break test of #193: F12), nor decided where the reader
refuses it (GPT review of #193, round 53: R53-F1: a reading 129 deep and a request 65 deep were decided, and a request
100000 deep threw a RangeError). A request that is a list is refused for its hole or its depth first, then as not an
object, in that order in both (fourteenth break test of #193: H6; before, `computeDecision` called it not an object
where `decide` named its hole or its depth). The dispatch recheck reads the request a decision file stored, the project-stop state
added to it, to 127 deep, the bound that file's read already holds it to. The values it checks are JSON-shaped, what
`JSON.parse` returns: objects, lists, strings, numbers, booleans and null. Two things no JSON text holds are refused
anyway: a value that holds itself, as nesting without end, and a list with a hole, an index with no entry (`new
Array(1)`, `[, x]`), which is refused before any other check walks the value (exit 2), named by its path, in the policy,
the request and the readings, and in what `decide`, `usage`, `outcome` and `dispatch` are given: the checks passed a
hole over, and their uses read it as undefined, or, in a verification contract's argv, as any word (GPT review of #193,
round 52: R52-F1); and the depth walk and the policy's credential scan, which ran before that check, read a list to its
nominal length, holes included, so an unused `new Array(2 ** 32 - 1)` in a policy took more than a minute to be refused
(round 53: R53-F2). The depth walk now also stops at a list's first hole. Anything else no JSON text gives (an accessor,
a symbol or non-enumerable key, a Proxy, a Map or a Set, a function, a BigInt, `undefined`) is outside that contract: no
check looks for it, and it is read as JavaScript reads it. An object a value holds in more than one place, which no JSON
text gives either, is walked by the depth check once for each depth it is met at, not once for each path to it, and
the usage readings computeDecision is given are walked with one memo, so an object several readings hold is walked once
for each depth too (fourteenth break test of #193: H4; before, once for each reading that holds it); the
credential scans of the request (Gate 1) and of the policy walk it once for each path. The ledger records and the
category map it is given are checked once, at its entry: each record as the ledger's reader checks a line (its fields, its
depth, each task's seqs from 1 without a gap), and each task's entry as a bare category or the tables `categoryMap()`
makes. Another value is refused (exit 2; before, it was counted as far as it could be read, or threw a TypeError). In a policy file or object alike, a category or a profile that is not an
object (`null`, a number, a string, a boolean, a list) is refused by its name or its index, exit 2: a `null` one was
read for its fields, and every command that loads the policy stopped on a TypeError, exit 1 (found in the audit for
round 52: R52-A1).

**Supported entries** (E2). Under a policy that carries the top-level key `"evidence": "typed"` (the adopting switch,
in the shape of revision 5's `"difficulty-tiers"`; any other value is exit 2; absent, the old behaviour, so the
fixtures host-policy-1..5 load unchanged), every `qualified-for` entry `<category>[@T<k>]` (bare reads `@T1` under an
enforced-tiers policy, else untiered) needs at least one supporting evidence entry: a grade entry with PASS for that
category at tier >= k (a tierless grade entry is T1), or a production reference for it at tier >= k. A PARTIAL or FAIL
grade entry supports nothing. Every grade entry of such a policy, the lead's included, is then **resolved** as a
reference is: `trace/calibration-<n>/observations.json`, under the directory references resolve against, must exist and
hold that grade for the profile (its model and effort) in that category at that tier, `n=<k>` times; otherwise the
policy is invalid, exit 2 (`... cannot be resolved: ...`). Before, only its form was read, and a grade of a run that
does not exist qualified a profile. A run one of whose observations holds a malformed task (a `pin`, `fix` or `gate` that
is no task object, a tier or category of the wrong form) supports no grade entry, whichever task the entry names, as
`rate` refuses it; a run that only names a category this policy lacks still does. The validator still counts no passes (the lead's rules do); an entry with nothing typed
behind it is exit 2 naming the profile and the entry: `invalid policy: profile <id> qualified-for '<entry>' has no
typed evidence behind it (a PASS grade entry or an accepted outcome reference for <category> at T<k> or above; free
text supports nothing)`. Extra references that support no entry are allowed: they are the record. A new profile with
no evidence is valid only as `qualified-for: []` (the proposal's onboarding state: present, priced, unroutable).

**The lead-direct profile is exempt** (E3) from E2 (`economics.lead-direct-profile`, `cc-fable-xhigh`): its
qualifications are the operator's authorization of the lead's own inline work, not a capability claim about a
delegate, and dropping them would make `direct` unroutable for every bounded task. Its typed lines, if it had any,
would still be resolved. The proposal has no exemption clause (policy finding 3, friction item 23).

**Free text stays as prose** (E4). The existing free-text evidence lines ("302 completed dispatches ...",
"sr-policy-2 outcome accepted ...", revision 5's re-declaration lines) are kept as the record, but free text supports
nothing. Revision 6 rewrites each production-derived entry of revision 5 into form (b) where the outcome store holds
the outcome, and drops the entry where it does not (the proposal's Item 1.1 last sentence); the line of a dropped entry
stays as prose with the suffix `; entry dropped in host-policy-6 (no outcome row to reference)`.

**Revision 6** (E5) is revision 5 plus `"evidence": "typed"` and this table. Every changed profile carries
`qualified-at: 2026-10-18`.

| profile | entry | action |
|---|---|---|
| `cc-opus-high` | `build-ui@T3` | kept; references (each against a decision without a tier): `outcome: sr-policy-2 build-ui@T3 accepted 2026-10-17 (trace/outcomes/sr-policy-2-3.json); would be T3 by the table (five permitted files; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-policy-3 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-3-5.json); would be T3 by the table (five permitted files; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-policy-4 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-4-4.json); would be T3 by the table (five permitted files; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-ci-item4 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-ci-item4-3.json); would be T3 by the table (nine permitted files; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-policy-5 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-5-3.json); would be T3 by the table (six permitted files; the decision predates revision 5 and carries no tier)` |
| `cc-opus-high` | `review@T1` | kept (also supported by the calibration-1..3 review PASS, T1); references: `outcome: sr-host-review review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-review-3.json); would be T1 by the table (one module against gates.md with the shipped tests; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-host-rereview1 review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-rereview1-3.json); would be T1 by the table (one module against gates.md with the shipped tests; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-host-rereview2 review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-rereview2-3.json); would be T1 by the table (one module against gates.md with the shipped tests; the decision predates revision 5 and carries no tier)` |
| `cc-opus-high` | `fix@T2` | kept; references: `outcome: sr-host-fix1 fix@T2 accepted 2026-10-17 (trace/outcomes/sr-host-fix1-4.json); would be T2 by the table (three files, one module, cause named by the findings; the decision predates revision 5 and carries no tier)`<br>`outcome: sr-host-fix2 fix@T2 accepted 2026-10-17 (trace/outcomes/sr-host-fix2-4.json); would be T2 by the table (three files, one module, cause named by the findings; the decision predates revision 5 and carries no tier)` |
| `cc-opus-high` | `pin-tests` | kept (the calibration grade entries) |
| `cc-opus-high` | `build-core@T3`, `build-tests@T3`, `research-collect@T2` | **dropped**: the units behind them (U1-U5, the research runs) predate the adapter and have no outcome rows; the revision-5 lines stay as prose with the dropped suffix |
| `cc-fable-high` | `review@T1` | kept; reference `outcome: gsi-u5-rereview4 review@T1 accepted 2026-10-17 (trace/outcomes/gsi-u5-rereview4-3.json); would be T1 by the table (one module with the shipped tests; the decision predates revision 5 and carries no tier)`, plus the calibration grade entries |
| `cc-fable-high` | `fix@T2` | **dropped to bare `fix`** (the calibration fix PASS x3 support `fix@T1`); the U5 fix-round line stays as prose with the dropped suffix |
| `cc-fable-high` | `pin-tests` | kept |
| `cc-fable-xhigh` | all | unchanged (E3) |
| `cc-haiku-high` | `fix`, `pin-tests` | kept (grade entries); the fix-x2-1 line rewritten in place as `outcome: fix-x2-1 fix@T3 accepted 2026-10-18 (trace/outcomes/fix-x2-1-3.json); would be T3 by the table: one pass at T3, not a qualification` |
| `cc-haiku-low` | `docs-mechanical` | **dropped**: the "one completed mechanical extraction dispatch" has no outcome row (its line stays as prose with the dropped suffix); `pin-tests` kept |
| every other profile | unchanged | calibration-derived: the validator finds every entry supported by its own PASS grade entries (asserted entry by entry) |

The "would be" notes give each decision's permitted-file count (`sr-policy-5`'s request named six files). Every
reference resolves against the committed store as it stands: `loadPolicy` on `host-policy.json` succeeds.

**Routing consequence** (E6). Under revision 6 no delegate holds `build-core`, `build-tests`, `research-collect` or
`docs-mechanical`. A request in those categories above `direct-max-tokens` (15000) is **blocked**: every delegate
fails Gate 2 with `<id> not qualified for <category>`, and the lead-direct profile fails Gate 5 on
`direct unsuitable: <n> tokens > direct-max-tokens 15000`; at 15000 tokens or fewer the lead takes it inline
(`direct`). A default `build-core` request (316000 tokens, undeclared, read `T3`):

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T3
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
```

```
Gate walk (first failing gate and reason per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 316000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  gate 2: cc-fable-max not qualified for build-core; context: 316000 tokens not below headroom-tested 230000 on cc-fable-max
  cc-fable-high    delegate  gate 2: cc-fable-high not qualified for build-core
  cc-fable-medium  delegate  gate 2: cc-fable-medium not qualified for build-core; context: 316000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  gate 2: cc-opus-max not qualified for build-core; context: 316000 tokens not below headroom-tested 307000 on cc-opus-max
  cc-opus-xhigh    delegate  gate 2: cc-opus-xhigh not qualified for build-core; context: 316000 tokens not below headroom-tested 246000 on cc-opus-xhigh
  cc-opus-high     delegate  gate 2: cc-opus-high not qualified for build-core
  cc-opus-medium   delegate  gate 2: cc-opus-medium not qualified for build-core; context: 316000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  gate 2: cc-sonnet-xhigh not qualified for build-core
  cc-sonnet-high   delegate  gate 2: cc-sonnet-high not qualified for build-core; context: 316000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: cc-sonnet-medium not qualified for build-core; context: 316000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: cc-sonnet-low not qualified for build-core; context: 316000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  gate 2: cc-haiku-high not qualified for build-core
  cc-haiku-medium  delegate  gate 2: cc-haiku-medium not qualified for build-core; context: 316000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: cc-haiku-low not qualified for build-core; context: 316000 tokens not below headroom-tested 175000 on cc-haiku-low
```

A `docs-mechanical` request declared `T1` (92000 tokens), which revision 5 routed to `cc-haiku-low` at $1.05:

```
Difficulty:        trivial
DifficultyTier:    T1
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
```

A `build-tests` (250000) or `research-collect` (232000) request is blocked the same way, read `T2`. The remedy is
calibration, not production: **Run 4 gains one T1 host-pack cell for each of `build-core`, `build-tests`,
`research-collect` and `docs-mechanical`**, so that a profile can be qualified for them on graded evidence (one pass
for a normal-risk category, two for `build-core`, rule 2) and the lead ratifies it with the grade entries. Until then
those units are blocked or done by the lead inline; the consequence for the build run (RUN.md) is the lead's to
report. `fix` at T1 and T2, `review` at T1, `build-ui` undeclared and `pin-tests` at T1 route as under revision 5:
`cc-haiku-high` ($3.1865), `cc-opus-high` ($6.95), `cc-sonnet-xhigh` ($3.09), `cc-opus-high` ($8.09) and
`cc-haiku-low` ($1.06). A `fix` declared `T2` now has one eligible profile, because `cc-fable-high` holds a bare `fix`:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T2
Route:             delegate
Profile:           (cc-opus-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $6.95 conservative all-in bound, estimate only (work $3.86 + review $2.09 + brief overhead $1.00)
```

with `cc-fable-high` failing Gate 2 on `cc-fable-high not qualified for fix@T2 (holds fix@T1)`.

## Calibration task categories (host-policy-7)

Calibration run 4 grades cells for categories other than `pin-tests`, `fix` and `review`, and adds a gate case (its
plan, R4-4..R4-6). The calibration kit (`tools/calibration/observations.py`, unit sr-kit-cases K1 and K3) writes the
case's category into the observation: on the `pin`, `fix` and `gate` task objects, and for the review on
`review-grade`, beside the review's tier. Before revision 7, `rate` mapped the tasks to categories by position, so a
`build-core` cell would have printed as `fix` and a gate cell would not have been counted.

**What `rate` reads.** For each graded task, a string `category` that is one of the policy's categories counts the
grade under that category. The tier splits it as before (D8): `<category>@T2` and `<category>@T3`, T1 or no tier
bare. The review's category and tier are read from `review-grade`. Each falls back to the candidate's `review`
object only when `review-grade` carries none, and a category read there is checked like any other. With no `category`, the fixed mapping applies, as it always has: pin to
`pin-tests`, fix to `fix`, review to `review`. Runs 1-3 carry no category. Their `CALIBRATION` lines and the stats
file's `calibration` section are byte for byte what revision 6's adapter printed, on the live policy and on every
frozen revision (a test pins both).

**What `rate` refuses.** A category the policy does not define, or a non-string one, refuses the run (exit 4, nothing
written), never a silent fallback:

- `calibration-1/observations.json: observation "haiku-high" pin.category "astrology" is not a category of the policy; refusing to rate (<path>)`
- `calibration-1/observations.json: observation "haiku-high" review-grade.category 7 is not a string; refusing to rate (<path>)`
- `calibration-1/observations.json: observation "haiku-high" review.category "nope" is not a category of the policy; refusing to rate (<path>)`

The category is checked against the policy being rated. `host-policy-1` has no `pin-tests`, so a pin task object
naming it is refused there, while a pin without a category still counts under `pin-tests` (the fixed mapping is not
checked, so the old output does not move).

**The gate task.** A `gate` task object is read like `pin` and `fix`: `score` true, false or null (ungraded), its
`tier`, and its `category`. A gate that was not run (`null`) counts nothing. A gate task object has no fixed mapping,
so a gate without a category refuses the run. A `pin`, `fix` or `gate` that is neither a task object nor `null`
(`true`, a string, an array) refuses it too:

- `calibration-1/observations.json: observation "haiku-high" gate.category is absent: a gate task object names its category (no positional mapping); refusing to rate (<path>)`
- `calibration-1/observations.json: observation "haiku-high" gate true is not a task object (an object, or null when the task was not run); refusing to rate (<path>)`

**The lines.** Per profile, the fixed three categories come first in their old order (`pin-tests`, `fix`, `review`),
then the policy's other categories in policy order, each with its tiers. A run-4 observation for cc-haiku-high with a
`build-tests` pin, a `build-core@T2` fix, a `review@T2` review and a `docs-mechanical` gate prints:

```
CALIBRATION cc-haiku-high review@T2: 1 pass, 0 partial, 0 fail (calibration-1)
CALIBRATION cc-haiku-high build-core@T2: 1 pass, 0 partial, 0 fail (calibration-1)
CALIBRATION cc-haiku-high build-tests: 1 pass, 0 partial, 0 fail (calibration-1)
CALIBRATION cc-haiku-high docs-mechanical: 1 pass, 0 partial, 0 fail (calibration-1)
```

**The grade entry is unchanged** (G3): `calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)`. A policy may now
cite `calibration-5: build-core PASS (n=1)`, and under `"evidence": "typed"` a PASS entry at the tier supports a
`qualified-for` entry (E2, unchanged). As before, the counts never make a proposal; qualification from calibration is
the lead's.

**No routing change** (G4). Revision 7 is revision 6 plus three changes:

- `"policy-revision": "host-policy-7"`;
- `holdshort.revision` moves from `fbe7bca` to `1f832be`, the Holdshort main commit this unit started from;
- the `research-collect` description (the Fetchproof rename, which renamed Research-Kit).

Every `decide` assertion of revision 6 holds on revision 7. `computeDecision` agrees on every category at every
declared tier (tested). The qualification table of revision 6 (below) is revision 7's: no profile changed.

### How the policy-7 brief was applied (host-policy-7)

Unit sr-policy-7 applied the lead's decisions:

- **G1.** Revision 6 is frozen as `trace/policies/host-policy-6.json`: the live policy's bytes when the unit started
  (sha256 `4dfbb063...`, the renamed block `holdshort`), never a pre-rename copy. The revision-6 tests run on the
  fixture; the live policy's tests move to revision 7.
- **G2.** `rate` reads each task object's `category` (`pin`, `fix`, `gate`; the review's on `review-grade`, the
  lead's FU-4), falls back to the fixed mapping when it is absent, and refuses an undefined or non-string category and
  a gate without one (exit 4, naming the observation and the key).
- **G3.** The grade entry line is unchanged; E2 is unchanged.
- **G4.** No routing change. The `holdshort.revision` binding moves to `1f832be`: `git merge-base` of the unit's branch
  and `origin/main`, where the decision suite is `tests/holdshort_decisions.py`. Two citations stay at `fbe7bca`
  and keep `tests/smart_router_decisions.py`, the file's name there: the heads of `route.mjs` and `route.test.mjs`,
  which name what the code and tests mirror. The policy's prices source also stays at `fbe7bca`;
  `tools/prices-2.json` is byte-identical at `1f832be`. The `research-collect` description becomes
  "Fetchproof (formerly Research-Kit) collection and brief". The frozen host-policy-1..6 keep the old text. No check
  outside `route.test.mjs` pinned either value.
- **G5.** The tests cover G2's four branches: the positional fallback byte for byte, a category counted, an unknown or
  non-string category refused, and a gate without a category refused. They also cover the fixture pin (G1), the
  revision diff and routing (G4), and G3. Each guard was removed in a scratch copy, and each removal made a named test
  fail (the unit's report).
- **G6.** The head of this README says where the adapter is live and what MoonAliza is to it.

## Calibration run 4 (host-policy-8)

Host-policy-8 ratifies calibration run 4 (LAUNCH.md section 5 step 8, run folder
`docs/orchestration/2026-10-19-calibration-run-4/`, plan `briefs/run4-plan.md` R4-1..R4-9). It is revision 7 plus the
run's grade entries, the `qualified-for` changes the qualification rules allow on them, the `headroom-tested` raises
the never-lowered rule asks for on its cells, and a hold on three fable profiles (`qualified-at: null`, below). Revision
7 is frozen as `trace/policies/host-policy-7.json` (sha256 `9ed52225...`). Nothing else changes: categories, prices,
economics, usage windows, harness, authorization, isolation, accounting and `holdshort.revision` are revision 7's
(tested). `rate`'s one open headroom proposal, for `cc-opus-high` from the sr-pack-4a outcome, is not run-4 evidence and
was left unapplied at ratification; the owner approved it on 2026-11-30, and amendment A1 applies it (below).

**The evidence** (`rate` on the committed trace; every cell n=1, one grade entry per cell):

| trace | run id | evidence folder | cells | category | grade |
|---|---|---|---|---|---|
| `calibration-4` | `wf_6ce5465a-ba1` | `docs/evidence/2026-11-29/claude-code-calibration-4/` (stage 4a re-run) | haiku, sonnet at low/medium/high; opus medium/high/xhigh; fable medium/high/xhigh | `fix@T3` | 12 of 12 PASS |
| `calibration-5` | `wf_4569da52-d18` | `docs/evidence/2026-11-29/claude-code-calibration-5/` | haiku-high, sonnet-high, opus-high | `build-core` (T1) | 3 of 3 PASS |
| `calibration-6` | `wf_ddeefeb5-a5c` | `docs/evidence/2026-11-29/claude-code-calibration-6/` | haiku-high, sonnet-high, opus-high | `build-tests` (T1) | 3 of 3 PASS |
| `calibration-7` | `wf_200e8ad5-5f2` | `docs/evidence/2026-11-29/claude-code-calibration-7/` | haiku-high, sonnet-high, opus-high | `research-collect` (T1) | 3 of 3 PASS |
| `calibration-8` | `wf_d2f6a519-7ac` | `docs/evidence/2026-11-29/claude-code-calibration-8/` | haiku-high, sonnet-high, opus-high | `docs-mechanical` (T1) | 3 of 3 PASS |

Stage 4a's first run, `wf_b034499b-fee` (`freeze/4a/`), is not evidence. Amendment D-1 (RUN.md, 2026-11-29 20:25Z):
"4a is invalid for qualification. Its record is the frozen-seal grades, all PASS false on links only." No policy line
names it, and the trace holds only the re-run (`calibration-4`).

Each profile that ran a cell gains, per run, the run-id entry `<run id> (calibration-<n>): <category> graded in
trace/calibration-<n>/ (results-table.md, observations.json); <what the case was>` and the grade entry
`calibration-<n>: <category>[@T<k>] PASS (n=1)`, in run order: the nine policy profiles of calibration-4 get
`calibration-4: fix@T3 PASS (n=1)`; `cc-haiku-high`, `cc-sonnet-high` and `cc-opus-high` also get
`calibration-5: build-core PASS (n=1)`, `calibration-6: build-tests PASS (n=1)`, `calibration-7: research-collect PASS
(n=1)` and `calibration-8: docs-mechanical PASS (n=1)`. The T1 cells carry tier T1, so their entries are tierless (a
tierless entry reads `@T1`, E1). `cc-haiku-low`'s run-id entry adds that its structured return failed the harness's
schema check (usage state `error`) and its committed fix was graded mechanically, as the evidence README says.

**The qualification changes.** Nine entries are added, all bare (T1), and no other `qualified-for` entry changes:

| profile | added | rule that permits it | evidence |
|---|---|---|---|
| `cc-haiku-high`, `cc-sonnet-high`, `cc-opus-high` | `build-tests` | rule 1, "a calibration cell whose task matches the category"; rule 2, "Normal-risk categories need one"; the 'Calibration-first evidence' section's routing consequence (host-policy-6), "Run 4 gains one T1 host-pack cell for each of `build-core`, `build-tests`, `research-collect` and `docs-mechanical`, so that a profile can be qualified for them on graded evidence (one pass for a normal-risk category, two for `build-core`, rule 2)"; R4-6, "one run qualifies the normal-risk three" | `calibration-6: build-tests PASS (n=1)` (`wf_ddeefeb5-a5c`) |
| `cc-haiku-high`, `cc-sonnet-high`, `cc-opus-high` | `research-collect` | the same: rules 1 and 2, the Calibration-first routing consequence, R4-6 | `calibration-7: research-collect PASS (n=1)` (`wf_200e8ad5-5f2`) |
| `cc-haiku-high`, `cc-sonnet-high`, `cc-opus-high` | `docs-mechanical` | the same: rules 1 and 2 (read strictly for a low-risk category, below), the Calibration-first routing consequence, R4-6 | `calibration-8: docs-mechanical PASS (n=1)` (`wf_d2f6a519-7ac`) |

Each is held at T1 only. E2: "every `qualified-for` entry `<category>[@T<k>]` ... needs at least one supporting evidence
entry: a grade entry with PASS for that category at tier >= k"; the cells are T1, so nothing above T1 is supported.
Rule 3 blocks none of them: no profile has a fail in these categories. The three profiles take `qualified-at`
2026-11-29, the ratification date ('How to add evidence' item 3); `expires` stays 2027-01-15 (at most three months
out, not extended). `cc-haiku-high` and `cc-sonnet-high` take the reviewer `host-declared (lead) from calibration-1 to
calibration-8 grades`; `cc-opus-high` keeps `host-declared (lead), not independent` (its production entries).

**What is withheld, and the rule that withholds it:**

| profile | entry | rule | why |
|---|---|---|---|
| `cc-haiku-high`, `cc-sonnet-high`, `cc-opus-high` | `build-core` | rule 2, "High-risk categories (`build-core`, `review`, `fix`) need two independent passes (two calibration runs, or one plus an accepted production outcome)"; R4-6, "`build-core` needs two passes (rule 2): the second comes from a later run or an accepted production outcome" | one pass each (`calibration-5: build-core PASS (n=1)`); the store holds no accepted `build-core` outcome (`rate`'s outcome stats have no `build-core` stream), and `cc-opus-high`'s dropped `build-core@T3` prose supports nothing (E4) |
| the nine profiles of calibration-4 | `fix@T3` | rule 5.3, "a high-risk category needs two independent passes **at that tier** (calibration cells of that tier, or an accepted production outcome whose request carried that tier)" | one T3 pass each; no profile has a second |
| `cc-haiku-high` | `fix@T3` | rule 5.3, "two independent passes" | its `outcome: fix-x2-1 fix@T3 ...` reference is one pass at T3, as the lead's line says ("one pass at T3, not a qualification"), but it is not independent of the calibration-4 cell: calibration-4's subject is fix-x2-1 itself (R4-1, "An accepted production fix (fix-x2-1, cc-haiku-high, outcome seq 3 accepted 2026-10-18)"; the pack `moonaliza-x2-1`), so the cell and the outcome are two passes on one task |
| `cc-haiku-low` | `fix` (any tier) | rule 3 and rule 5.4, "blocks them until two later passes at that tier" | demoted 2026-10-18; the calibration-4 PASS is one later pass, at T3; a prose line records it |
| `cc-fable-medium`, `cc-fable-high`, `cc-fable-xhigh` | anything | rule 1 (evidence for a profile), and 'Qualification table': "Qualification is declared by the host, never inferred from price or label" | the run-4 fable cells ran another model (below); `cc-fable-max`, `cc-fable-high` and `cc-fable-medium` are also held |

**The fable cells.** The protocol's `fable` alias resolved to `claude-fable-5-2` in every fable cell; the policy's
fable profiles are `claude-fable-5-1`. `rate` matches an observation to a profile by its model and the effort its name
ends in, so it prints `fable-medium (no policy profile)`, `fable-high (no policy profile)` and `fable-xhigh (no
policy profile)`, `fix@T3: 1 pass` each. A profile is the identity tuple `(id, harness, provider, model, effort,
config)`, so these grades are evidence for no profile in the policy, and host-policy-8 attributes them to none: the
`cc-fable-*` profiles gain no entry. No rule calls for a new profile. Adding one is the lead's listing (host-policy-3
added "the four profiles the lead listed"), a new profile must be priced ("present, priced, unroutable", E2) and the
prices block has no `claude-fable-5-2` row, and under rule 5.3 one `fix@T3` pass would qualify it for nothing. The
three grades stay in `trace/calibration-4/` for the lead's decision (policy finding 1 below).

**The fable hold.** Calibrations 1-3 ran `claude-fable-5-1` and run 4's fable cells ran `claude-fable-5-2`, so the
`fable` alias now launches 5-2. A dispatch to a `cc-fable-*` profile would run a model its qualifications were not
measured on. Host-policy-8 holds the three delegate fable profiles, `cc-fable-max`, `cc-fable-high` and
`cc-fable-medium`, with the policy's own mechanism: `qualified-at: null` ('How to add evidence' item 4: "A profile with
`qualified-at: null` or a past `expires` fails Gate 2 until this is done"). Gate 2 then refuses each with `missing or
stale capability fingerprint (qualified-at null)`, and `dispatch` refuses it even as a deviation (tested). Each carries a
`held 2026-11-29: ...` line. The hold lasts until the lead re-binds the profile to `claude-fable-5-2` with evidence and a
price row, or pins `claude-fable-5-1`. No default route reaches them (a sweep of every category, tier and size routes
nowhere near them under revision 7 either), so the hold moves no route. The lead-direct `cc-fable-xhigh` is not held by
the policy, because that would make `direct` unroutable. But its Brief tuple and its price name `claude-fable-5-1`, and
the hold applies to it in words: the lead does not dispatch it as a sub-agent.

**Stricter readings chosen:**

- **Low risk.** `docs-mechanical` is `risk: low`; rule 2 names high and normal risk only. It is read as needing what a
  normal-risk category needs (one pass), never fewer. The Calibration-first routing consequence and R4-6 say the same.
- **Two passes on one task are one.** Rule 5.3 asks for two independent passes. `cc-haiku-high`'s fix-x2-1 outcome
  and its calibration-4 cell are both passes on fix-x2-1 (R4-1), so they count as one. The withholding rests on that,
  not on the outcome's request carrying no tier. `cc-opus-high` `fix@T2` and its note are left as they are (policy
  finding 2).
- **A pass at T3 is a later pass at T3 only.** `cc-haiku-low`'s calibration-4 PASS counts toward the demotion's two
  later passes at T3, not at T1: rule 5.4 speaks of passes "at that tier".
- **Only completed runs set headroom.** `cc-haiku-low`'s cell ended in state `error`; it is not a completed run (it is
  below 175000 either way).
- **`expires` is not extended.**

**Rule 4 and `build-tests`.** Rule 4 says "The pin task (a bounded red-first pin, no source change) represents the
normal-risk category `pin-tests` ..., not `build-tests`: units of that size are 250000-token engine journeys the pin
does not represent." The calibration-6 case is pin-shaped (new tests only, red at three single-rule mutants), and its
cells used 120143-168814 tokens. It qualifies `build-tests` anyway, at T1 only, on the lead's amendment to rule 4
(rule 4a, 'Qualification rules'): R4-4 and R4-6 designed the case for `build-tests`. The amendment does not hold back
size. The tier does that, and only as far as the lead's declaration goes. A `build-tests` request declared `T1` now
routes on these 120k-169k cells at any size the holders' headroom admits:
- 15001-725999 tokens to `cc-haiku-high`, whose cell used 168814;
- 726000-2650999 tokens to `cc-opus-high`, whose cell used 133847 (to 1491999 as ratified; amendment A1 raised its
  headroom);
- 2651000 or more: blocked.

So a 250000-token request declared `T1` delegates (below). What keeps an engine journey off this route is the T1
rubric: at most two files in one module, the rule named, an existing harness. A journey with new harnesses is T3 by the
table ("pre-adapter test units of U1-U5 ..., new harnesses (fakes, recorders), would be T3 by the table"), and an
undeclared `build-tests` request reads T2. Both stay blocked. `research-collect` and `docs-mechanical` declared `T1`
route over the same three size ranges.

**Headroom** ("`headroom-tested` is the largest completed run, rounded up to the next thousand, never lowered: a
calibration run or an accepted production outcome"). Three calibration-4 cells exceed their profile's figure:
`cc-haiku-medium` 186534 (183000 -> 187000), `cc-sonnet-low` 127649 (114000 -> 128000), `cc-sonnet-medium` 136786
(128000 -> 137000), each recorded on the profile's run-id entry. `cc-opus-medium`'s 153646 rounds to its 154000.

At ratification `rate` still printed one PROPOSAL on the committed trace, as it did under revision 7:
`profiles.cc-opus-high.headroom-tested: 1492000 -> 2651000 (accepted outcome sr-pack-4a completed 2650686 tokens)`.
Host-policy-8 as ratified left it unapplied, for two reasons:
- It is not run-4 evidence: sr-pack-4a is the 4a pack's build unit, accepted 2026-11-01.
- It would widen routing. Requests of 1492000-2650999 tokens, blocked until then, would go to `cc-opus-high`: `build-ui` at
  every tier, `review@T1`, and `fix@T1` and `fix@T2`, at all-in bounds of $30.84-56.11 (the list was incomplete:
  amendment A1 gives the full sweep).

That widening was the owner's to approve on its own (RUN.md, open items). The owner approved it on 2026-11-30, and amendment A1 applies it (below). Under host-policy-8 as amended `rate` prints no PROPOSAL (tested); the
revision-7 fixture still prints this one.

**The routing consequence.** `decide` on the live policy (feature-off derivative, as the tests use; the model id
elided). A `build-tests` request of 250000 tokens declared `T1` delegates to the cheapest holder whose headroom admits
it; `cc-sonnet-high` (183k) does not:

```
Difficulty:        moderate
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $3.21 conservative all-in bound, estimate only (work $0.13 + review $2.09 + brief overhead $1.00)
```

A `research-collect` request (232000 tokens) and a `docs-mechanical` request (92000 tokens), each declared `T1`, go to
`cc-haiku-high` too; neither category names a reviewer:

```
Difficulty:        moderate
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $1.12 conservative all-in bound, estimate only (work $0.12 + review $0.00 + brief overhead $1.00)
```

```
Difficulty:        trivial
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $1.05 conservative all-in bound, estimate only (work $0.05 + review $0.00 + brief overhead $1.00)
```

Undeclared, `build-tests`, `research-collect` and `docs-mechanical` read `T2` and stay blocked: the holders fail Gate 2
on `<id> not qualified for <category>@T2 (holds <category>@T1)`. The lead declares every request's tier. `build-core` at any tier, and `fix` at `T3`, stay
blocked as under revision 7. A `build-core` request declared `T1` (316000 tokens):

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T1
Route:             blocked
Profile:           none — blocked
Reservations:      unknown/blocked
```

The three calibration headroom raises move exactly these requests, found by a sweep of every category and tier
across request sizes (every headroom and median breakpoint of either revision, one token either side, and a point
between each pair, up to past the largest):
- `review` declared `T1` of 114000-127999 tokens: to `cc-sonnet-low` (was `cc-sonnet-high`). The bound is the same and
  the lower effort ranks first.
- `fix` and `pin-tests` declared `T1` of 183000-186999 tokens: to `cc-haiku-medium` (was `cc-haiku-high`), at the same
  bound.
- `cc-sonnet-medium`'s raise moves nothing: haiku is cheaper wherever it is eligible.

Apart from those ranges and the three categories newly qualified at T1 (above), every request routes as under
revision 7, at every size and tier. That includes the fable hold, which no route of revision 7 reached (tested).

### How calibration run 4 was applied (host-policy-8)

- **H1.** Revision 7 is frozen as `trace/policies/host-policy-7.json`, the live policy's bytes when this ratification
  started (sha256 `9ed52225...`). The revision-7 tests run on the fixture; the live policy's tests move to revision 8.
- **H2.** Each profile that ran a run-4 cell gains that run's run-id entry and its grade entry, in run order, taken from
  `trace/calibration-4..8/observations.json` and `rate`'s `CALIBRATION` lines. No line names stage 4a's first run (D-1).
- **H3.** `qualified-for`: `build-tests`, `research-collect` and `docs-mechanical` (T1) for `cc-haiku-high`,
  `cc-sonnet-high` and `cc-opus-high`, in policy category order; nothing else is added or removed. `build-core` and every
  `fix@T3` are withheld (rules 2 and 5.3, R4-6).
- **H4.** The three fable cells are attributed to no profile, and no profile is added. `cc-fable-max`, `cc-fable-high`
  and `cc-fable-medium` are held with `qualified-at: null` (the fable hold); the lead-direct `cc-fable-xhigh` is held in
  words only.
- **H5.** `headroom-tested` is raised for `cc-haiku-medium`, `cc-sonnet-low` and `cc-sonnet-medium` from their
  calibration-4 cells. `rate`'s sr-pack-4a proposal for `cc-opus-high` stays unapplied (the owner's decision; applied
  on 2026-11-30 as amendment A1, below).
- **H6.** `qualified-at` 2026-11-29 on the three requalified profiles; `expires` and every other field unchanged.
- **H7.** The tests pin these: the diff from revision 7, field by field; every new grade entry, against the trace; the
  table below, against the policy; the routing consequence above, swept across request sizes; the hold, red first;
  and `rate`'s one PROPOSAL on the committed trace (none since amendment A1).

### Amendment A1: the sr-pack-4a headroom (host-policy-8, 2026-11-30)

**The decision.** On 2026-11-30 the owner approved `rate`'s open proposal for `cc-opus-high`, `headroom-tested`
1492000 -> 2651000, from the accepted production outcome sr-pack-4a (2650686 tokens, `trace/outcomes/sr-pack-4a-3.json`,
ledger seq 3 at 2026-11-01T05:51:39.114Z). The rule allows it: "`headroom-tested` is the largest completed run, rounded
up to the next thousand, never lowered: a calibration run or an accepted production outcome". 2650686 rounds up to
2651000. The outcome's notes call the count a lower bound (some rounds were not counted), so the true run was larger
and the figure errs low.

**An amendment, not host-policy-9.** Every earlier single headroom raise from an accepted production outcome was ratified
in place, in the revision it was found under, with one evidence line on the profile and no new revision or fixture:
sr-policy-2's 514000 -> 771000 under revision 2 (`490b7ed`), sr-policy-3's 771000 -> 848000 under revision 3 (`9698427`), sr-policy-5's 848000 -> 1030000 under revision 5, and the
sr-kit and sr-evidence raises 1030000 -> 1263000 -> 1492000 under revision 6 (`1a26f46`). A new revision, with the
previous one frozen under `trace/policies/`, has been kept for a ratified calibration run or an upstream proposal. So A1
amends host-policy-8: `policy-revision` stays `host-policy-8`, and no fixture is added. The ratified bytes stay pinned
anyway: the tests undo A1's two edits on the live file and check the digest of host-policy-8 as ratified at `b946040`
(sha256 `5ebf7a86...`).

**The edits.** Two, both on `cc-opus-high`: `headroom-tested` 1492000 -> 2651000, and one line closing its evidence:

> sr-pack-4a outcome accepted 2026-11-01T05:51:39.114Z: 2650686 tokens completed (trace/outcomes/sr-pack-4a-3.json; the outcome notes call the count a lower bound); rate proposed headroom-tested 1492000 -> 2651000, approved by the owner 2026-11-30 and applied as amendment A1 to host-policy-8 (largest completed run, rounded up, never lowered); requests of 1492000-2650999 tokens, blocked before, now route to this profile

**What moves**, from a sweep of the ratified revision 8 against the amended one (every category, every tier and
undeclared, every headroom and median breakpoint of revisions 7 and 8 and A1, one token either side, and a point
between each pair). Requests of 1492000-2650999 tokens, all blocked before, now delegate to `cc-opus-high` wherever it
holds the (category, tier):

| request | reviewer | all-in bound (list price) |
|---|---|---|
| `build-ui` at every tier, undeclared included (it reads `T2`) | `cc-sonnet-xhigh` | $32.93-56.11 |
| `fix` declared `T1` or `T2` | `cc-sonnet-xhigh` | $32.93-56.11 |
| `build-tests` declared `T1` | `cc-sonnet-xhigh` | $32.93-56.11 |
| `review`, `research-collect`, `docs-mechanical` and `pin-tests` declared `T1` | none | $30.84-54.02 |

In words: `build-ui` at every tier, undeclared included; `fix` declared `T1` or `T2`; and `review`, `build-tests`,
`research-collect`, `docs-mechanical` and `pin-tests` declared `T1`. Nothing else moves: every request below 1492000 or
from 2651000 tokens, and every (category, tier) `cc-opus-high` does not hold (`build-core` at every tier, `fix` at `T3` or
undeclared, `review` above `T1`, the other categories above `T1`), routes as host-policy-8 as ratified routed it
(tested). From 2651000 tokens every request is blocked as before.

The owner's approval named `build-ui` at every tier, `review@T1`, and `fix@T1` and `fix@T2`, the list the ratification
text gave; the list omitted `build-tests`, `research-collect`, `docs-mechanical` and `pin-tests` at `T1`, which move
too (policy finding 5).

**The cost.** The dollar bounds are list-price estimates only. This host runs on the Claude subscription
(`accounting.reason`: "no per-call USD accounting exists, so cash caps are advisory"), so the real cost is weekly usage:
at the policy's `seven_day` `utilization-per-mtok` of 0.015, a 2650999-token unit uses about 4 % of the weekly limit.
Gate 4 still projects every dispatch against the windows.

**Tests.** The lead's revision-8 table carries A1 (the live policy is revision 7 plus that table); a test undoes A1 and
checks the ratified digest, the ratification line against the ledger and the stored outcome, and that `rate` prints the
proposal on the ratified bytes and none on the amended ones; the routing sweep checks the moves above against both
revision 7 and the ratified revision 8, with the bounds.

## Fable re-bind on claude-fable-5-2 (host-policy-9)

Host-policy-9 lifts the fable hold of host-policy-8. It re-binds the four `cc-fable-*` profiles to `claude-fable-5-2`
on the evidence of calibration-4, -9 and -10, as the lead's decisions after the Fable review of 2026-12-01 say
(`docs/orchestration/2026-11-30-fable-recalibration/HP9-DECISIONS.md`; plan `PLAN.md` section 5). Revision 8, amendment A1
included, is frozen as `trace/policies/host-policy-8.json` (sha256 `72c6714a...`). Nothing else changes: categories,
economics, usage windows, harness, authorization, isolation, accounting, `holdshort.revision` and every non-fable profile
are revision 8's (tested). The prices block gains one row.

**The evidence** (`rate` on the committed trace; every cell n=1, every cell's model `claude-fable-5-2`):

| trace | run id | evidence folder | fable cells | grades |
|---|---|---|---|---|
| `calibration-4` | `wf_6ce5465a-ba1` | `docs/evidence/2026-11-29/claude-code-calibration-4/` | medium, high, xhigh | `fix@T3` PASS x3 |
| `calibration-9` | `wf_30365637-1f4` | `docs/evidence/2026-11-30/claude-code-calibration-9/` (the shared pack) | medium, high, xhigh (pin, fix, review); max (review) | 10 of 10 PASS |
| `calibration-10` | `wf_11625f49-fa0` | `docs/evidence/2026-11-30/claude-code-calibration-10/` (`moonaliza-t1-u1-wire`) | medium, high, xhigh (pin, fix, review); max (review) | pin and fix 6 of 6 PASS; review 0 of 4 |

**5-1 evidence does not carry over.** The adapter cannot tell a 5-1 line from a 5-2 line: it counts any line matching
`calibration-<n>: <category> PASS (n=<k>)` as typed support, and an `outcome:` line resolves by profile id only. So every
evidence line the four profiles held under revision 8 is kept as prose under the prefix `5-1 history: `, which neither
form reads (the `held 2026-11-29: ...` line stays as written). The 5-2 lines follow: per profile the run-id entry and the
grade entries of calibration-4, -9 and -10, in run order (`calibration-4: fix@T3 PASS (n=1)`; `calibration-9: pin-tests
PASS (n=1)`, `calibration-9: fix PASS (n=1)`, `calibration-9: review PASS (n=1)`; `calibration-10: pin-tests PASS (n=1)`,
`calibration-10: fix PASS (n=1)`, `calibration-10: review FAIL (n=1)`; `cc-fable-max` the two review entries only). The T1
cells carry tier T1, so their entries are tierless, as in host-policy-8. `rate` now prints the 5-2 cells under the
profiles and runs 1-3's fable cells, which ran `claude-fable-5-1`, under their protocol key (`fable-high (no policy
profile)`). It prints no PROPOSAL.

**The profiles:**

| profile | `qualified-for` | `qualified-at` | `headroom-tested` | why |
|---|---|---|---|---|
| `cc-fable-medium` | `fix`, `pin-tests` | 2026-12-01 (hold lifted) | 147000 (calibration-4 fix@T3, 146034) | `fix`: two T1 passes on two tasks (rules 2 and 5.3); `pin-tests`: one pass (rule 2); `review` blocked (calibration-10 FAIL) |
| `cc-fable-high` | `fix`, `pin-tests` | 2026-12-01 (hold lifted) | 228000 (calibration-4 fix@T3, 227915) | the same; loses `review@T1` |
| `cc-fable-xhigh` | its `@T3` lines on 5-2, without `review@T3` | 2026-10-18 (kept, lead-direct) | 340000 (calibration-4 fix@T3, 339677) | model, Brief tuple and price name 5-2; still not dispatched as a sub-agent |
| `cc-fable-max` | none (`[]`) | null (still held) | 238000 (its passing calibration-9 review, 237135) | re-bound so the FAIL sits on the profile; the 519281-token calibration-10 review is FAIL-graded and is not taken as tested headroom |

**Review is blocked for all four** (rule 3, and rule 5.4: "blocks them until two later passes at that tier").
Calibration-9's PASS ran in the same launch window as calibration-10's FAIL (two launches, frozen together and started
at 21:09Z from one reading), so it is not a later pass. Two later review passes are needed, on two tasks. The judging
Definition change comes first (its own PR, section 'The judging change' of HP9-DECISIONS.md).

**`cc-fable-xhigh` and `review@T3`.** Rule 5.4 makes a FAIL at tier k a fail for every higher tier, and
calibration-10's FAIL stands on C-4 whatever the disclosed defects. The lead cannot ratify an exception for its own
profile, so `review@T3` is dropped (the lead's default; the owner was told on 2026-12-01). Its other seven `@T3` lines
are kept, reworded as host-declared on 5-2 with the 5-1 lead work as history: they authorise the lead's inline work, and
dropping them makes `direct` unroutable. The lead-direct profile is exempt from the typed-evidence rule (E3), so its
calibration lines support no `@T3` entry and are the record.

**The contested grade.** The lenses voted two of the pack README's disclosed real defects not real (C-1 0/3, C-2 1/3).
Counted real, `cc-fable-medium`'s calibration-10 review would PASS; the others still FAIL on C-4 and C-5. That is
recorded in the profile's evidence, not applied: the preregistered rule stands for the grade, as for `cc-opus-medium`'s
calibration-2 review (G-1).

**Headroom is lowered** for medium (172000 -> 147000), high (352000 -> 228000) and xhigh (460000 -> 340000), and set for
max (230000 -> 238000). "Never lowered" was written for one model; a 5-1 run says nothing about 5-2. Each figure is the
largest completed 5-2 cell graded PASS, rounded up to the next thousand. This is the lead's decision, with the sweep
below.

**Price row** `claude-fable-5-2`: input $8.00, output $40.00 per MTok, from the `claude-api` skill's model table,
re-checked on the pricing page on 2026-11-30. `tools/prices-2.json` has no 5-2 row, so the prices block's `source` names
this source. The 5-1 row stays as the record of the 5-1 rate; no live profile names it.

**The routing consequence.** A sweep of revision 8 against revision 9 (every category, every tier and undeclared, every
headroom and median breakpoint of both, one token either side and a point between each pair; with the default
candidates, the four fable profiles alone, and each one alone) finds these moves, and no other:

- **The lead's price.** Two kinds of bound move, by different amounts:
  - a delegate's all-in bound carries the brief overhead, 20000 tokens at the lead-direct profile's output rate, so it
    falls by exactly $0.20 (brief overhead $1.00 -> $0.80); no Fable worker or reviewer is on any delegate route of
    either revision, so nothing else in a delegate bound changes;
  - a direct bound is the work alone at the lead's rate (no review, no overhead), so it falls by $10 per Mtok of work:
    $0.01 at 1000 tokens, $0.15 at the 15000-token limit.

  No route or profile changes but the ones below.
- **`review` of at most 15000 tokens** lost its direct route (`cc-fable-xhigh` no longer holds `review@T3`). Declared
  `T1` it delegates to `cc-sonnet-low`; undeclared (it reads `T3`), `T2` or `T3`, it is blocked:

```
Difficulty:        high-or-ambiguous
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-sonnet-low, claude-code-workflow-subagent, anthropic, <model>, low, workflow-subagent/structured-output@1)
Reservations:      $0.90 conservative all-in bound, estimate only (work $0.10 + review $0.00 + brief overhead $0.80)
```

- **A request naming Fable candidates for review** is blocked: each fails Gate 2 with `<id> not qualified for review`
  (and `cc-fable-max` also on `missing or stale capability fingerprint (qualified-at null)`).
- **`pin-tests` declared `T1` restricted to Fable candidates** now delegates: to `cc-fable-medium` up to 146999 tokens,
  then `cc-fable-high` up to 227999 (blocked before). At its 120000 median:

```
Difficulty:        moderate
DifficultyTier:    T1
Route:             delegate
Profile:           (cc-fable-medium, claude-code-workflow-subagent, anthropic, <model>, medium, workflow-subagent/structured-output@1)
Reservations:      $5.60 conservative all-in bound, estimate only (work $4.80 + review $0.00 + brief overhead $0.80)
```

`fix` restricted to Fable candidates stays blocked: the required reviewer is drawn from the candidates, and none holds
`review`. With the default candidates no Fable delegate wins any route: haiku, sonnet and opus are cheaper wherever they
are eligible. A `fix` declared `T1` (193000 tokens) still goes to `cc-haiku-high`; `cc-fable-high` is eligible at $10.61.

### How the Fable re-bind was applied (host-policy-9)

- **I1.** Revision 8, amendment A1 included, is frozen as `trace/policies/host-policy-8.json`, the live policy's bytes
  when this ratification started (sha256 `72c6714a...`). The revision-8 tests run on the fixture.
- **I2.** The four fable profiles name `claude-fable-5-2`. Every line they held is kept under `5-1 history: `, the
  `held 2026-11-29` line as written; then the calibration-4, -9 and -10 run-id and grade entries, from the trace.
- **I3.** `qualified-for`: `fix` and `pin-tests` for medium and high (bare, T1); `[]` for max; xhigh's `@T3` lines without
  `review@T3`. Review is withheld for all four (rules 3 and 5.4).
- **I4.** `qualified-at` 2026-12-01 for medium and high (hold lifted); null for max (still held); xhigh's kept. `expires`
  unchanged. The reviewer of medium, high and max is `host-declared (lead) from calibration-4, calibration-9 and
  calibration-10 grades (claude-fable-5-2)`; xhigh's is unchanged.
- **I5.** `headroom-tested` from the largest completed 5-2 cell graded PASS (a lead decision: lowered for three).
- **I6.** The price row `claude-fable-5-2`, $8 / $40.
- **I7.** The tests pin these: the diff from revision 8, field by field; every 5-2 grade entry against the trace; no
  5-1 line left typed; medium's and high's `qualified-for` failing validation without their 5-2 calibration lines; the
  routing sweep above; max still held, red first; the table below; and `rate` on the committed trace.

## Verification contracts (host-policy-10)

Gate 3 (gates.md: required checks available before start) used to count a verification name as satisfied when the
name appeared anywhere in a check's command or expect, so `{"command": "echo unittest", "expect": "done"}` satisfied
`unittest`. From host-policy-10 the policy says what each name is, and `decide` checks the structure, not the words.

**The contract.** `verification-contracts` follows `categories` and maps each verification name to one contract. Every
key is named, so a misspelt one is refused (exit 2), and a contract for a name no category lists is refused too.

```json
"typecheck": {"kind": "command", "any-of": [
  {"argv": ["npm", "run", "typecheck"], "expect": "exit 0", "extra-args": "none"},
  {"argv": ["node", "--check"], "expect": "exit 0", "extra-args": "one-or-more-operands"}]},
"refute-first review": {"kind": "review"}
```

- A **command contract** is satisfied by an acceptance check whose `command` is one plain argv that starts with an
  alternative's `argv`, whose words after that argv are what the alternative's `"extra-args"` admits, and whose
  `expect` is that alternative's, character for character. Plain means what a POSIX shell would run as one command
  with the words as written: words split on spaces and tabs, quotes and backslashes removed as the shell removes them,
  and no unquoted `; & | < > ( )`, no unquoted `* ? [ ] { } ~` (a pathname pattern, a brace or a tilde, which the shell
  expands before the program sees its argv), no `$` or backtick outside single quotes, no comment, line break or other
  control character, no unterminated quote. So `node --test a.test.mjs` with `"expect": "exit 0"` satisfies
  `the new tests green`; `node --test || true`, `echo node --test`, `NODE_OPTIONS=x node --test`, `node --test *.mjs`
  and `node --test a.test.mjs` with another expect do not.
- **`"extra-args"`**, required in every alternative, says what may follow the argv: `"none"` (nothing: the argv is the
  whole command), `"operands"` (words that are not options: none starts with `-`, none is empty and none holds
  `* ? [ ] { }`, even quoted, nor an extglob's `@(`, `+(` or `!(`, since `node --test` expands such a word itself from
  Node 22 on and one that matches no file runs no test and exits 0; a `(` alone is no pattern. So a file whose name holds
  one of them, such as `sample@(v1).mjs`, cannot be named in such a check, which then satisfies nothing: rename the file),
  `"one-or-more-operands"` (the same, and at least one) or `"any"`. An option that skips
  or narrows the run satisfies nothing where the contract admits operands only: `npm run typecheck --if-present` (exit 0
  when the script is missing), `node --test --test-name-pattern='^NEVER_MATCH$'`, `npx vitest run -t never`,
  `--passWithNoTests`. A file checker or a new test needs its file: `node --check` alone exits 0 having checked nothing,
  and `node --test` alone in a folder with no test file exits 0.
- **`"not-operands"`**, optional with `"operands"` or `"one-or-more-operands"`, lists words that are no operand for that
  alternative, in any letter case: `python3 -m unittest discover` is the runner alone, so the unittest alternatives list
  `discover`.
- A **review contract** is satisfied by the required independent reviewer (drawn from the candidates, never the lead),
  never by a check.
- A name with **no contract** blocks Gate 3: `<name> (no verification contract in the policy)`. A category with no
  verification blocks too.

**The contracts of host-policy-10** (a draft for the owner's ratification, from the commands the ledger's decisions
record: they name their test files; the test runners are `npx vitest run`, `node --test` and `python3 -m unittest`):

| Name | Alternatives (argv prefix) | After the argv | Expect |
|---|---|---|---|
| `typecheck` | `npm run typecheck` | nothing | `exit 0` |
| | `node --check`, `python3 -m py_compile` | one or more operands | `exit 0` |
| `lint` | `npm run lint`, `python3 tools/check_secrets.py` | nothing | `exit 0` |
| | `npx eslint` | one or more operands | `exit 0` |
| `unit tests red-first` | the three test runners | one or more operands | `red before the change, exit 0 after` |
| `the new tests green, guard-removal proofs` | the three test runners | one or more operands | `exit 0; each guard removal turns a new test red` |
| `full-suite comparison vs baseline` | `python3 tools/run_regression.py` | nothing | `REGRESSION GATE: all checks PASS` |
| | the three test runners | nothing | `no test that passed on the baseline fails` |
| `red-first pin per finding` | the three test runners | one or more operands | `each new test red before its fix, exit 0 after` |
| `the new tests green` | the three test runners | one or more operands | `exit 0` |
| `guard-removal proof` | the three test runners | one or more operands | `each guard removal turns a new test red` |
| `refute-first review`, `fresh re-review` | review contract | | the required reviewer |

Each `python3 -m unittest` alternative that takes one or more operands lists `"not-operands": ["discover"]`.

No contract: `findings carry reproductions; proofs re-run`, `preflight PASS`, `handoff 0`, `refute-first verifier`,
`lead reads the diff` and `the lead reads the diff`. They are not commands (a reading, a preflight, a handoff count, a
verifier), so `review`, `research-collect`, `docs-mechanical` and `pin-tests` block at Gate 3 under the live policy
until the owner defines them.

**Frozen copies keep the old rule.** A policy loaded from `trace/policies/` (the fixture-root rule, E1) whose revision
is `host-policy-1` to `host-policy-9`, that has no `verification-contracts`, and whose content is the content that
revision was frozen with keeps the archived text rule, a case-insensitive match of the name in a check's command or
expect, so the hand-walked goldens and every archived revision's tests stand unchanged. The content is the identity, not
the folder or the label: the sha256 of the policy's canonical JSON must be its frozen copy's, or that copy's with the
`usage-windows` block removed (the feature-off form the tests read); `route.mjs` holds the 18 digests as
`ARCHIVED_CONTENT_SHA256`, and two more: revisions 2 and 3 each decided once with other content, before their frozen
copy was made, and that content was recovered later (`trace/policies/99c3f798....json` and `ed888a35....json`). A test
pins all 20 to the files in `trace/policies/`. So a relabelled or edited copy
is read structurally, wherever it is placed, as is every other policy: the live policy, a copy outside
`trace/policies/`, any revision from 10, and any policy with contracts. The content is checked at each decision, so a
loaded copy that a caller edits in memory is read structurally too. The folder is matched as spelled, `trace/policies`
in lower case: on a case-insensitive filesystem another spelling opens the same file but is no frozen copy, so Gate 3
reads it structurally (with no contracts every name blocks) or its references do not resolve. The tests' changed copies
of revisions 1-9 carry a contract per name (`run '<name>'` with expect `pass`) so their checks still satisfy Gate 3.

**The routing consequence.** A sweep of revision 9 (frozen copy) against revision 10 (every category, every tier and
undeclared, every breakpoint; the default candidates and each profile alone) gives each request the revision-9 prose
checks plus one check per command contract. `build-core`, `build-ui`, `build-tests` and `fix` decide exactly as under
revision 9, candidate by candidate; `review`, `research-collect`, `docs-mechanical` and `pin-tests` are blocked, every
candidate that passed Gates 1-2 failing Gate 3 on its uncontracted names; the prose checks alone block every category.
The stored build request (`trace/decisions/hand-sr-host-build.json`) as written is blocked: its checks name the
verification in prose, and expects such as `exit 0 (lint)` are not the contract's `exit 0`.

### How host-policy-10 was applied

- **J1.** Revision 9 is frozen as `trace/policies/host-policy-9.json`, the live policy's bytes when this revision
  started (sha256 `82f58ce6...`). The revision-9 tests run on the fixture.
- **J2.** The live policy is revision 9 plus `"policy-revision": "host-policy-10"` and the `verification-contracts`
  block after `categories`. Nothing else changes: profiles, prices, categories and economics are revision 9's.
- **J3.** `trace/qualification-stats.json` is regenerated by `rate`; only its `policy-revision` changes.
- **J4.** The next Fable ratification, planned as host-policy-10, becomes host-policy-11 (docs/HANDOFF.md). The frozen
  PLAN and LAUNCH packets keep the number they were written with.
- **J5.** The tests pin these: the fixture's digest, the diff from revision 9 key by key, the contracts as drafted,
  the sweep above, what satisfies a contract and what does not, and the frozen-copy rule (red first on the old code).

## Qualification table

Status of every row: **host-declared, reviewer: lead, expires 2027-01-15**. None of this is an independent review.
Qualification is declared by the host, never inferred from price or label (gates.md, 'Qualification, freshness and
pre-dispatch binding').

Each profile's `reviewer` and `qualified-at` under host-policy-9, whose profiles the live policy (host-policy-10) keeps (tested against it):

| reviewer | profiles (`qualified-at`) |
|---|---|
| `host-declared (lead), not independent` | `cc-fable-xhigh` (2026-10-18), `cc-opus-high` (2026-11-29) |
| `host-declared (lead) from calibration-4, calibration-9 and calibration-10 grades (claude-fable-5-2)` | `cc-fable-max` (null), `cc-fable-high` (2026-12-01), `cc-fable-medium` (2026-12-01) |
| `host-declared (lead) from calibration-1, calibration-2 and calibration-3 grades` | `cc-opus-max` (2026-10-18), `cc-sonnet-xhigh` (2026-10-18), `cc-sonnet-low` (2026-10-18), `cc-haiku-low` (2026-10-18) |
| `host-declared (lead) from calibration-1 and calibration-2 grades` | `cc-opus-xhigh` (2026-10-18), `cc-opus-medium` (2026-10-18), `cc-sonnet-medium` (2026-10-18), `cc-haiku-medium` (2026-10-18) |
| `host-declared (lead) from calibration-1 to calibration-8 grades` | `cc-sonnet-high` (2026-11-29), `cc-haiku-high` (2026-11-29) |

How they got there (history; each revision's section has the detail). Host-policy-3 gave the profiles whose
qualifications it added or changed the reviewer `host-declared (lead) from calibration-1 and calibration-2 grades`;
host-policy-4 gave the seven it changed (`cc-fable-max`, `cc-fable-medium`, `cc-opus-max`, `cc-sonnet-xhigh`,
`cc-sonnet-high`, `cc-sonnet-low`, `cc-haiku-low`) `host-declared (lead) from calibration-1, calibration-2 and
calibration-3 grades` and `qualified-at` 2026-10-18. `cc-opus-high`, `cc-fable-high` and `cc-fable-xhigh` kept their
production qualifications and reviewer (`host-declared (lead), not independent`), and host-policy-5 re-declared those
qualifications at the tier of the units that produced them, with `qualified-at` 2026-10-18 (section 'Difficulty
tiers'). Host-policy-6 requires typed evidence behind every entry of every profile but the lead-direct one: each
production-derived entry is backed by typed references to accepted outcomes in the store, or dropped (section
'Calibration-first evidence'). Host-policy-8 added calibration run 4's grade entries and the three normal- and low-risk
T1 qualifications they allow, with `qualified-at` 2026-11-29, and gave `cc-haiku-high` and `cc-sonnet-high` the reviewer
`host-declared (lead) from calibration-1 to calibration-8 grades` (section 'Calibration run 4'). Host-policy-9 re-bound
the four fable profiles to `claude-fable-5-2` on their 5-2 grade entries alone, the 5-1 lines kept as history, with
`qualified-at` 2026-12-01 for medium and high (section 'Fable re-bind on claude-fable-5-2'). That superseded
`cc-fable-high`'s 5-1 production qualifications (`review@T1` from the U5 rounds, now `5-1 history`) and the earlier
reviewers of `cc-fable-max`, `cc-fable-high` and `cc-fable-medium`; `cc-fable-xhigh` kept its reviewer and its
lead-direct `@T3` lines, reworded on 5-2. Every profile gained the entries of each run.

### Qualification rules (the lead's, from host-policy-2)

1. A profile is qualified for a category only on evidence from a task representative of that category: a calibration
   cell whose task matches the category, or a recorded production outcome in it.
2. High-risk categories (`build-core`, `review`, `fix`) need two independent passes (two calibration runs, or one plus
   an accepted production outcome). Normal-risk categories need one.
3. A calibration fail in a category is recorded as such and blocks qualification for that category until two later
   passes. The learning loop's demotion rule stays as it is.
4. The pin task (a bounded red-first pin, no source change) represents the normal-risk category `pin-tests` (median
   120000 tokens; verification: lint, the new tests green, guard-removal proof, the lead reads the diff), not
   `build-tests`: units of that size are 250000-token engine journeys the pin does not represent.

   4a. **The lead's amendment (host-policy-8; calibration run 4, R4-4 and R4-6).** A pin-shaped cell against mutants
   (new tests only, green at head and red at each single-rule mutant), declared `build-tests` by the run plan,
   represents `build-tests` at T1. Rule 4 still governs the pin task of runs 1-3, which represents `pin-tests`. Nothing
   in this amendment admits a `build-tests` entry above T1.
5. **Per (category, tier)** (host-policy-5; Holdshort `docs/proposals/difficulty-tiers.md` Item 2 rules 3-5,
   quoted). Rules 1-4 apply at each tier, and a bare entry reads `@T1`:
   > 3. The two-pass rule applies per (category, tier): a high-risk category needs two independent passes **at that
   > tier** (calibration cells of that tier, or an accepted production outcome whose request carried that tier).
   >
   > 4. A calibration FAIL or a `verification-failed` outcome at tier k is a fail for tier k and every higher tier of
   > the category, and blocks them until two later passes at that tier; lower tiers keep their standing. The learning
   > loop's demotion proposal (two consecutive `verification-failed` outcomes) moves from (profile, category) to
   > (profile, category, tier).
   >
   > 5. The return path after a block is **calibration, never production**: the two later passes come from kit cells
   > at that tier (or an accepted outcome at that tier on another host policy that still routes there). Production
   > routing on this host cannot grant them, because Gate 2 no longer routes the pair; so there is no deadlock, only a
   > cost: a blocked pair stays blocked until a calibration run includes it. The host's one same-profile repair
   > (R01-R03) is unaffected: it runs under the original allowance before any outcome is recorded and is not a fresh
   > decision.

   Rule 4's block (a fail at tier k is a fail for every higher tier, until two later passes at that tier) is for the
   qualification table, which the lead edits; the learning loop does not apply it. Under an enforced policy `rate`'s
   demotion proposal is per (profile, category, tier), and an outcome counts at the tier of the decision its dispatch
   was made under and at no other tier: with the decision files' entry, the tier read from that decision's file (section
   'Difficulty tiers'). So an outcome at another tier neither adds to a tier's run of `verification-failed` outcomes nor
   breaks it: a profile's `verification-failed` outcomes at `T1` and then at `T2` propose nothing, and at `T1`, `T2` and
   `T1`, or at `T1` and `T1` with an `accepted` one at `T2` between them, they propose `demote <profile> from
   <category>@T1`. A map entry that is a bare category (a caller's own map) is that category at T1: given to
   `computeDecision` (`categoryMap()` never makes one, so no command reads one), it counts every outcome of a dispatch
   made under a decision in the records at T1, whatever tier that decision records. It reads no decision file, so its
   provenance is weaker than the file entry's: it counts such an outcome where the decision has no file at its ledger
   seq (and no hand-walked file stands for it), or where the decision's file names another Brief than the decision
   records, and the decision files' entry counts both as `unknown`. A bare category stays a supported input; it is not
   refused. A demotion at tier k is proposed only for a profile that holds the category at k or above. So, under an
   enforced policy, take two consecutive `verification-failed` outcomes of a profile, for dispatches made under a `T3`
   decision in a category the profile holds. With a bare category they propose `demote <profile> from <category>@T1`, at
   whatever tier the profile holds the category. With the decision files' entry they count at `T3`, and the lower tiers
   keep their standing: a profile that holds the category below `T3` is proposed nothing, and one that holds it at `T3`
   is proposed `demote <profile> from <category>@T3`. In the tests' enforced fixture, where `cc-opus-high` holds
   `fix@T2` and `build-core@T3`, the `fix` failures propose `fix@T1` with a bare category and nothing with the decision
   files' entry, and the `build-core` failures propose `build-core@T1` with a bare category and `build-core@T3` with the
   decision files' entry. Reading the found decision's tier for a bare category is a follow-up, not this revision
   (eighteenth break test of #193: H1, kept as it is by the ruling of 2026-12-21; GPT review of #193, round 63: R63-F1;
   the bare category's provenance, GPT's answer of 2026-12-21; rule 4 in the learning loop, GPT review of #193, round
   67: R67-F1).

So calibration run 1 (`trace/calibration-1/`, workflow run `wf_052c5f34-973`: twelve profiles, three graded tasks)
qualifies every pin PASS for `pin-tests`, and nothing else: one `fix` or `review` PASS is one pass of a high-risk
category, recorded and not qualifying. Each calibrated profile carries the run id and one grade entry per task in its
`evidence`, in the form `calibration-<n>: <category> PASS|FAIL (n=<k>)` (the adapter refuses another form, or a
category the policy does not have). The four review FAILs (`cc-haiku-low`, `cc-haiku-medium`, `cc-haiku-high`,
`cc-sonnet-high`) are recorded as fails, and under rule 3 they need two later review passes before any review
qualification. Under host-policy-2, `cc-opus-high` and `cc-fable-high` kept their production qualifications and gained
the calibration entries (`cc-fable-high`'s are 5-1 history since host-policy-9). `headroom-tested` of a profile qualified from calibration-1 is its largest completed calibration run, rounded
up to the next thousand (the host-policy-1 basis: a 91k run gave 92000), and is never lowered. The rules are applied by
the lead when editing the policy. The adapter checks only the form of the entries; it does not count passes.

### How calibration run 2 was applied (host-policy-3)

Calibration run 2 (`trace/calibration-2/`, workflow run `wf_fe91e1d6-d78`, protocol preregistered upstream in
Holdshort `docs/evidence/2026-10-17/claude-code-calibration-2/`) graded twelve profiles on pin and fix and fifteen
on review. Its review grade is three-valued by that protocol: PASS (both ground-truth findings), PARTIAL (one, and no
false blocking finding), FAIL. A PARTIAL is not a pass. With run 1 that gives two independent calibration passes for
several high-risk cells, and the lead applied rules 1-4:

- **Every pin PASS** (12 of 12) is a second `pin-tests` pass; those profiles were already qualified from run 1.
- **`fix`** (12 of 12 PASS, every one a second pass): qualified for `cc-haiku-low`, `cc-haiku-medium`,
  `cc-haiku-high`, `cc-sonnet-low`, `cc-sonnet-medium`, `cc-sonnet-high`, `cc-opus-medium` and `cc-fable-medium`.
- **`review`**: two passes qualify `cc-fable-medium`. Not qualified: the three `cc-haiku-*` profiles (two fails);
  `cc-sonnet-low` (a pass, then a PARTIAL); `cc-sonnet-medium` and `cc-opus-medium` (a pass, then a fail: under rule 3
  they need two later passes); `cc-sonnet-high` (a fail, then a pass: one more pass needed). The `cc-opus-medium`
  FAIL rests on one grader classification that the cross-candidate adjudication contests (G-1,
  `trace/calibration-2/lead-notes.md`); the preregistered rule stands for the score, and the adjudication is
  recorded in the profile's evidence, not applied.
- **New profiles.** `cc-opus-xhigh` (PASS on every task in both runs) is added with `pin-tests`, `fix` and `review`.
  `cc-sonnet-xhigh`, `cc-opus-max` and `cc-fable-max` ran the review only (one PASS each): they are added with
  `qualified-for: []` and that one entry, because one pass of a high-risk category is not a qualification.
- `cc-opus-high`, `cc-fable-high` and `cc-fable-xhigh` are unchanged and gain the entries.

Each calibrated profile carries the run-id entry `wf_fe91e1d6-d78 (calibration-2): ...` and one grade entry per task
it ran, in the form `calibration-<n>: <category> PASS|PARTIAL|FAIL (n=<k>)`. `PARTIAL` is a grade word the adapter
accepts from host-policy-3 on; any other word is refused. `headroom-tested` is the largest completed run, rounded up
to the next thousand, never lowered: a calibration run or an accepted production outcome (`cc-opus-high` stays at
771000 from the accepted sr-policy-2 outcome).

**The lead's note on `fix`.** The two calibration fix cells were single-finding fixes with the accepted finding text
given (110000-170000 tokens); a production fix round (`fix` median 193000) carries several findings. Rule 1 judges
the cell representative in kind. The size difference is held by three things: the `headroom-tested` guard
(`tokens < headroom-tested` at Gate 2), the category's required fresh re-review, and the learning loop's demotion
after two consecutive `verification-failed` outcomes.

**The routing consequence (host-policy-3; host-policy-4 moves the reviewer, below).** A default `fix` request (193000 tokens) fits only the fix-qualified profiles whose
headroom admits it: `cc-haiku-high` (726k), `cc-opus-xhigh` (246k), `cc-opus-high` (1492k), `cc-fable-high` (352k)
(and the lead, whose direct path stops at 15k). Every other fix-qualified profile fails Gate 2 on its headroom. Each
delegate carries the same required review at `cc-opus-high` ($4.18 for the 209000-token review median) and $1.00 of
brief overhead, so the cheapest worker wins: **a default `fix` request now routes to `cc-haiku-high`**. `decide` on
that request with the live policy (feature-off derivative, as the tests use) prints:

```
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $5.28 conservative all-in bound, estimate only (work $0.10 + review $4.18 + brief overhead $1.00)
Gate walk (per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 193000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  gate 2: cc-fable-max not qualified for fix
  cc-fable-high    delegate  eligible, all-in $14.83
  cc-fable-medium  delegate  gate 2: context: 193000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  gate 2: cc-opus-max not qualified for fix
  cc-opus-xhigh    delegate  eligible, all-in $9.04
  cc-opus-high     delegate  eligible, all-in $9.04
  cc-opus-medium   delegate  gate 2: context: 193000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  gate 2: cc-sonnet-xhigh not qualified for fix
  cc-sonnet-high   delegate  gate 2: context: 193000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: context: 193000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: context: 193000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  eligible, all-in $5.28
  cc-haiku-medium  delegate  gate 2: context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: context: 193000 tokens not below headroom-tested 175000 on cc-haiku-low
```

Gate 5's reason: `cc-haiku-high` has the lowest all-in bound among the four eligible delegates, $5.2765 (work
193000 x the output rate / 1e6 = $0.0965, review $4.18, overhead $1.00), against $9.04 for `cc-opus-high` and
`cc-opus-xhigh` and $14.83 for `cc-fable-high`. A fix estimated at 726000 tokens or more no longer fits
`cc-haiku-high` (or `cc-opus-xhigh`, 246k) and goes to `cc-opus-high` ($19.70 at 726000).

### How calibration run 3 was applied (host-policy-4)

Calibration run 3 (`trace/calibration-3/`, main run `wf_4e9ef48d-066` plus the supplementary run `wf_dbe29a64-3b2`
for the two cells void under amendment A-1; protocol preregistered upstream in Holdshort
`docs/evidence/2026-10-18/claude-code-calibration-3/`) graded twelve profiles on pin and fix (U1-R11 at `e68583c`,
history-less checkouts) and fifteen on review (U1-R8 + U1-R11 at `0e7a7f3`, a reachability-defined classification, a
preregistered three-lens adjudication). Final tally: pin 11 of 12, fix 12 of 12, review 15 of 15 PASS, no PARTIAL.
With runs 1 and 2 that gives second passes for several high-risk review cells, one pin fail, and the learning loop's
first demotion proposal from production outcomes. The lead applied rules 1-4 (unchanged); `rate` prints the counts.

| profile | review run 1 / 2 / 3 | pin run 3 | fix run 3 | host-policy-4 |
|---|---|---|---|---|
| `cc-haiku-low` | FAIL / FAIL / PASS | PASS | PASS | review: one of the two later passes rule 3 needs, not qualified. **`fix` removed** (demotion ratified, below). Keeps `docs-mechanical`, `pin-tests` |
| `cc-haiku-medium` | FAIL / FAIL / PASS | PASS | PASS | review: one of two later passes, not qualified. Unchanged otherwise |
| `cc-haiku-high` | FAIL / FAIL / PASS | PASS | PASS (supplementary run) | review: one of two later passes, not qualified. Unchanged otherwise |
| `cc-sonnet-low` | PASS / PARTIAL / PASS | PASS | PASS | **`review` added**: two independent passes (rule 2); the PARTIAL is neither a pass nor a fail and is recorded as such |
| `cc-sonnet-medium` | PASS / FAIL / PASS | PASS | PASS | review: one of the two later passes rule 3 needs after the fail, not qualified |
| `cc-sonnet-high` | FAIL / PASS / PASS | PASS | PASS | **`review` added**: two passes after the fail (rule 3 satisfied) |
| `cc-sonnet-xhigh` (review only) | - / PASS / PASS | - | - | **`review` added** (two passes) |
| `cc-opus-medium` | PASS / FAIL / PASS | PASS | PASS | review: one of two later passes, not qualified |
| `cc-opus-high` | PASS / PASS / PASS | PASS | PASS | unchanged; gains the entries |
| `cc-opus-xhigh` | PASS / PASS / PASS | PASS | PASS | unchanged; gains the entries |
| `cc-opus-max` (review only) | - / PASS / PASS | - | - | **`review` added** (two passes) |
| `cc-fable-medium` | PASS / PASS / PASS | **FAIL** | PASS | **`pin-tests` removed** (rule 3, below). Keeps `review`, `fix` |
| `cc-fable-high` | PASS / PASS / PASS | PASS | PASS | unchanged; gains the entries |
| `cc-fable-xhigh` | PASS / PASS / PASS | PASS | PASS | unchanged (lead-direct); gains the entries |
| `cc-fable-max` (review only) | - / PASS / PASS | - | - | **`review` added** (two passes) |

G-2 (lead-notes.md): two of the five adjudicated clusters rest on two prongs of the classification; under the full
definition the run-3 review of cc-haiku-medium and cc-haiku-high would be FAIL. The preregistered score (PASS) is
what the evidence entries record, and it changes nothing above (both profiles need two later passes either way).

- **The demotion is ratified.** `rate` proposed demoting `cc-haiku-low` from `fix` after two consecutive
  `verification-failed` production outcomes (fix-u7-r3 seq 4, fix-x2-2 seq 3): the learning loop's first demotion
  from production outcomes. Host-policy-4 removes `fix` from the profile, and its evidence records
  `demoted from fix 2026-10-18: ...; re-qualification needs two later passes`, which means two later passes dated
  after 2026-10-18. Its three calibration fix passes stay recorded; they do not outweigh the production failures.
  Under host-policy-4 `rate` no longer prints the proposal, because a demotion concerns a qualified profile, and the
  outcome stats keep both failures.
- **The pin block.** The run-3 pin FAIL of `cc-fable-medium` (an over-specified pin: red at the base and still red
  with the accepted fix, lead-notes.md) blocks `pin-tests` for `cc-fable-medium` until two later passes (rule 3). It
  keeps `review` and `fix`.
- **Entries.** Each profile gains the run-id entry `wf_4e9ef48d-066 (calibration-3): pin, fix and review graded in
  trace/calibration-3/ (results-table.md, observations.json)` and one grade entry per task it ran. For `cc-haiku-high`
  and `cc-haiku-low` the run-id entry adds `; fix (cc-haiku-high) and review (cc-haiku-low) from the supplementary run
  wf_dbe29a64-3b2 (amendment A-1)`. The three review-only profiles say `review graded ...; a review-only profile in
  that run (no pin or fix cell)`, as revision 3 wrote it (finding 2 below). The seven profiles whose qualifications
  change take `qualified-at` 2026-10-18 and the reviewer `host-declared (lead) from calibration-1, calibration-2 and
  calibration-3 grades`; the rest keep theirs. `expires` stays 2027-01-15.
- **`headroom-tested` raises nothing.** Every run-3 cell is below its profile's current figure (largest:
  `cc-sonnet-xhigh` review 227264 < 328000; `cc-opus-max` review 266339 < 307000; `cc-fable-max` review 189364 <
  230000; `cc-haiku-high` fix 142418 < 726000).

**The routing consequence.** Two defaults move, and so does the required reviewer. `cc-sonnet-xhigh` is now
review-qualified, and it is the cheapest review-qualified profile whose headroom (328k) admits the 209000-token review
median. So it becomes the required reviewer of every `build-core`, `build-ui`, `build-tests` and `fix` delegate:
$2.09 of review bound, where `cc-opus-high`'s was $4.18. This applies the existing reviewer rule (Gate 3, the
`review` category's median at the cheapest review-qualified candidate that passes Gates 1-2) to the table; no rule
changed. `cc-sonnet-low` and `cc-sonnet-high` are review-qualified too, but their headroom (114k, 183k) is below the
review median, so they fail Gate 2 for a default review and are never the reviewer.

A default `fix` request (193000 tokens) loses `cc-haiku-low` (demoted; its 175k headroom would have failed it anyway),
and `cc-haiku-medium`'s 183k does not admit it, so the cheapest eligible worker is still `cc-haiku-high`. The demotion
does change smaller fixes: a fix estimated below 175000 tokens, which host-policy-3 sent to `cc-haiku-low`, now goes
to `cc-haiku-medium`, the cheapest fix-qualified profile whose 183k headroom admits it (a 150000-token fix:
`cc-haiku-medium`, reviewer `cc-sonnet-xhigh`; pinned in the host-policy-4 routing test). `decide` on
that request with host-policy-4 (since revision 5 the `trace/policies/host-policy-4.json` fixture's feature-off
derivative, as the tests use) prints:

```
Route:             delegate
Profile:           (cc-haiku-high, claude-code-workflow-subagent, anthropic, <model>, high, workflow-subagent/structured-output@1)
Reservations:      $3.19 conservative all-in bound, estimate only (work $0.10 + review $2.09 + brief overhead $1.00)
Gate walk (per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 193000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  gate 2: cc-fable-max not qualified for fix
  cc-fable-high    delegate  eligible, all-in $12.74
  cc-fable-medium  delegate  gate 2: context: 193000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  gate 2: cc-opus-max not qualified for fix
  cc-opus-xhigh    delegate  eligible, all-in $6.95
  cc-opus-high     delegate  eligible, all-in $6.95
  cc-opus-medium   delegate  gate 2: context: 193000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  gate 2: cc-sonnet-xhigh not qualified for fix
  cc-sonnet-high   delegate  gate 2: context: 193000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: context: 193000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: context: 193000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  eligible, all-in $3.19
  cc-haiku-medium  delegate  gate 2: context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: cc-haiku-low not qualified for fix; context: 193000 tokens not below headroom-tested 175000 on cc-haiku-low
```

Gate 5's reason: `cc-haiku-high` has the lowest all-in bound among the four eligible delegates, $3.1865 (work 193000
x the output rate / 1e6 = $0.0965, review $2.09 at `cc-sonnet-xhigh`, overhead $1.00), against $6.95 for
`cc-opus-high` and `cc-opus-xhigh` (equal bounds: the lower effort ranks first) and $12.74 for `cc-fable-high`.
A fix estimated at 726000 tokens or more no longer fits `cc-haiku-high` (or `cc-opus-xhigh`, 246k) and goes to `cc-opus-high` ($17.61 at 726000).

A default `review` request (209000 tokens) now routes to `cc-sonnet-xhigh`. A review names no further reviewer, so
its bound is the work at its own rate plus the brief overhead:

```
Route:             delegate
Profile:           (cc-sonnet-xhigh, claude-code-workflow-subagent, anthropic, <model>, xhigh, workflow-subagent/structured-output@1)
Reservations:      $3.09 conservative all-in bound, estimate only (work $2.09 + review $0.00 + brief overhead $1.00)
Gate walk (per candidate):
  cc-fable-xhigh   direct    gate 5: direct unsuitable: 209000 tokens > direct-max-tokens 15000
  cc-fable-max     delegate  eligible, all-in $11.45
  cc-fable-high    delegate  eligible, all-in $11.45
  cc-fable-medium  delegate  gate 2: context: 209000 tokens not below headroom-tested 172000 on cc-fable-medium
  cc-opus-max      delegate  eligible, all-in $5.18
  cc-opus-xhigh    delegate  eligible, all-in $5.18
  cc-opus-high     delegate  eligible, all-in $5.18
  cc-opus-medium   delegate  gate 2: cc-opus-medium not qualified for review; context: 209000 tokens not below headroom-tested 154000 on cc-opus-medium
  cc-sonnet-xhigh  delegate  eligible, all-in $3.09
  cc-sonnet-high   delegate  gate 2: context: 209000 tokens not below headroom-tested 183000 on cc-sonnet-high
  cc-sonnet-medium delegate  gate 2: cc-sonnet-medium not qualified for review; context: 209000 tokens not below headroom-tested 128000 on cc-sonnet-medium
  cc-sonnet-low    delegate  gate 2: context: 209000 tokens not below headroom-tested 114000 on cc-sonnet-low
  cc-haiku-high    delegate  gate 2: cc-haiku-high not qualified for review
  cc-haiku-medium  delegate  gate 2: cc-haiku-medium not qualified for review; context: 209000 tokens not below headroom-tested 183000 on cc-haiku-medium
  cc-haiku-low     delegate  gate 2: cc-haiku-low not qualified for review; context: 209000 tokens not below headroom-tested 175000 on cc-haiku-low
```

Gate 5's reason: `cc-sonnet-xhigh` has the lowest all-in bound among the six eligible delegates, $3.09 (work 209000 x
the output rate / 1e6 = $2.09, overhead $1.00), against $5.18 for `cc-opus-high`, `cc-opus-xhigh` and `cc-opus-max`
and $11.45 for `cc-fable-high` and `cc-fable-max`. In host-policy-3 the same request went to `cc-opus-high` at $5.18.
A review estimated at 328000 tokens or more no longer fits `cc-sonnet-xhigh` (or `cc-opus-max`, 307k) and goes to `cc-opus-high` ($7.56 at 328000).

The stored build request (`hand-sr-host-build.json`, `build-ui`) still routes to `cc-opus-high`, at $9.41 instead of
the golden's $11.50: the same work ($6.32) and overhead ($1.00), with the review at `cc-sonnet-xhigh`. The usage
projection is unchanged (545000 tokens), because Gate 4 counts the review median's tokens, not the reviewer's price.
Restricted to their own candidates, the demoted, blocked and one-later-pass profiles route `blocked` at Gate 2: a
`review` limited to `cc-haiku-low`, `cc-haiku-medium`, `cc-haiku-high`, `cc-sonnet-medium` and `cc-opus-medium`; a
`fix` limited to `cc-haiku-low`; a `pin-tests` request limited to `cc-fable-medium`.

### How the tiers proposal was applied (host-policy-5)

Unit sr-policy-5 applied Holdshort's difficulty-tiers proposal (section 'Difficulty tiers') under the lead's
decisions, which bind where the proposal leaves a choice:

- **D1.** Tiering is explicit per policy: `"difficulty-tiers": "enforced"` turns it on, any other value is exit 2, and
  absent means untiered, which behaves exactly as before. The fixtures host-policy-1..4 stay untiered; revision 5 is
  enforced.
- **D2.** A `qualified-for` entry is `<category>` or `<category>@T1|T2|T3`; a bare entry reads `@T1`; one entry per
  category on a profile (bare and tiered, or two tiers, is exit 2). The grade entry gains the optional tier,
  `calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)`, tierless read `@T1`. Both forms load under an
  untiered policy too: the form is checked, the tier ignored.
- **D3.** The request's optional `difficultyTier`, the mechanical floor (uncertainty high or more than three files:
  T3; exactly three: T2; docs-mechanical always T1), a declared tier below it exit 2, the undeclared default T3 for a
  high-risk category and T2 otherwise, raised to the floor; untiered: form only, and the not-enforced clause.
- **D4.** Gate 2 reads the tier, with the reason `<id> not qualified for <category>@<tier> (holds <category>@T<j>)`;
  nothing else in the gates changes; the empty set stays `blocked`, the existing outside-candidates hint names who
  would pass.
- **D5.** The required reviewer is walked at `review@T1`.
- **D6.** `DifficultyTier` printed after `Difficulty`; `difficulty-tier` on the decision, the Brief and the ledger
  decision record; the dispatch recheck round-trips it; no pending decision at the base commit.
- **D7.** `categoryMap()` returns the category and the tier per task (a decision without one: T1); `learn()` keys its
  streams by (profile, category, tier); the proposals and the stats keys carry `@T<k>`; untiered output unchanged.
  One step past the per-task wording, by the builder's choice: an outcome counts at the tier of the decision its
  dispatch was made under, so a failed T1 dispatch followed by a raised-tier decision of the same task stays a T1
  failure (policy finding 3 below). The category followed in the thirteenth break test of #193 (F7): an outcome
  counts in the category of that decision, not the task's latest.
- **D8.** `rate`: the CALIBRATION lines of runs 1-3 keep their format; a task carrying `tier` T2 or T3 counts and
  prints apart as `<category>@T<k>`. The split applies under any policy, untiered included (D8 is unconditional; D1's
  "exactly as before" holds for every committed observation, none of which carries a tier).
- **D9.** Revision 5 is revision 4 plus the key and the re-declaration table; calibration-derived entries stay bare;
  headroom, categories, economics, prices, usage windows, harness, authorization, isolation and accounting untouched.

### How the onboarding proposal was applied (host-policy-6)

Unit sr-policy-6 applied Item 1 of Holdshort's calibration-first onboarding proposal (section 'Calibration-first
evidence') under the lead's decisions, which bind where the proposal leaves a choice:

- **E1.** Two typed evidence forms: the grade entry (as before) and the typed production reference
  `outcome: <task-id> <category>[@T<k>] accepted <ISO date> (<path>)`, the path relative to the policy file's directory,
  never to `--trace` (the proposal names the `--trace` store; E1 overrides it). Checked for form from the policy alone,
  then resolved: exists, an Outcome of that task, `accepted`, recorded that day (the Outcome's `ts`, else its outcome
  record), decided in that category (`categoryMap()`; the decision its dispatch was made under since F7 of the
  thirteenth break test of #193), the tier equal to a tiered decision's, or any tier with
  `would be T<k> by the table` against a pre-tier decision. One check beyond E1's list, by the builder's choice: the
  Outcome's `owner-profile` must be the referencing profile (policy finding 4). One from fix round 1 (F2): the
  outcome record must be the latest of its dispatch, as `rate` counts it. Unresolvable: exit 2 naming the entry.
- **E2.** `"evidence": "typed"` adopts the supported-entry rule: every `qualified-for` entry needs a PASS grade entry
  or an accepted reference for its category at its tier or above (untiered: of its category); PARTIAL and FAIL support
  nothing; extra references are allowed. Absent, the old behaviour; the fixtures host-policy-1..5 load unchanged.
- **E3.** The lead-direct profile is exempt from E2 (not from E1).
- **E4.** Free text stays as prose and supports nothing; revision 6 rewrites production-derived entries into references
  where the store holds the outcome and drops them where it does not, the dropped entries' lines suffixed.
- **E5.** Revision 6 is revision 5 plus the key and the lead's table (section 'Calibration-first evidence'); nothing else
  changes. One addition by the builder's choice: `cc-haiku-low`'s mechanical-extraction line, the prose behind the
  dropped `docs-mechanical`, carries the dropped suffix too.
- **E6.** No delegate holds `build-core`, `build-tests`, `research-collect` or `docs-mechanical`; such a request above
  `direct-max-tokens` is blocked until run 4's T1 host-pack cells qualify a profile; `fix` at T1 and T2, `review` at T1,
  `build-ui` undeclared and `pin-tests` at T1 route as under revision 5 (asserted with `decide`).
- **E7.** `status`, `rate`, `decide` and `dispatch` (and `outcome`, `usage`) load the policy through `loadPolicy`, so
  they all validate; no new command or flag. A `qualify` proposal's `PROPOSAL` line now ends with
  `; typed evidence to paste: "<line>", ...`: one typed reference per accepted outcome behind it (the decision's tier
  when it declares one, else bare), JSON strings ready for the `evidence` array, resolvable as pasted; the stats file
  carries them as `references`. When the outcome store (`--trace`) is outside the policy file's directory, no
  reference to it could resolve (E1, F1), so the line ends instead with `; no typed evidence to paste: the outcome
  store <dir> is outside the policy file's directory <dir>, and a reference cannot leave it (E1)` and the proposal
  carries no `references`.

### The table (host-policy-9, the live policy's profiles)

Revision 9's profiles, in policy order; host-policy-10 keeps them unchanged (section 'Fable re-bind on claude-fable-5-2 (host-policy-9)'). Only the four
fable rows change from the host-policy-8 table below; the calibration-1..3 grades of the fable profiles ran
`claude-fable-5-1` and are history. A `-` is a cell the profile did not run.

| Profile | Effort | Qualified for | Headroom tested | calibration-4 fix@T3 | calibration-5 / -6 / -7 / -8 build-core / build-tests / research-collect / docs-mechanical | calibration-9 / -10 pin-tests | calibration-9 / -10 fix | calibration-9 / -10 review | Basis (host-policy-9) |
|---|---|---|---|---|---|---|---|---|---|
| `cc-fable-xhigh` | xhigh, **direct only** (the lead), up to 15k tokens | build-core@T3, build-ui@T3, build-tests@T3, fix@T3, docs-mechanical@T3, research-collect@T3, pin-tests@T3 | 340k | PASS | - / - / - / - | PASS / PASS | PASS / PASS | PASS / FAIL | lead-direct, exempt from the typed-evidence rule (E3); re-bound to claude-fable-5-2 (tuple and price); `review@T3` dropped (rule 5.4: calibration-10 review FAIL); headroom from its calibration-4 cell (339677 tokens) |
| `cc-fable-max` | max | none | 238k | - | - / - / - / - | - / - | - / - | PASS / FAIL | re-bound to claude-fable-5-2 with `[]`; **still held** (`qualified-at: null`); review FAIL in calibration-10; headroom from its calibration-9 review (237135 tokens) |
| `cc-fable-high` | high | fix, pin-tests | 228k | PASS | - / - / - / - | PASS / PASS | PASS / PASS | PASS / FAIL | re-bound to claude-fable-5-2, hold lifted: `fix` (two T1 passes, two tasks), `pin-tests`; `review@T1` dropped (calibration-10 FAIL); headroom from its calibration-4 cell (227915 tokens) |
| `cc-fable-medium` | medium | fix, pin-tests | 147k | PASS | - / - / - / - | PASS / PASS | PASS / PASS | PASS / FAIL | re-bound to claude-fable-5-2, hold lifted: `fix`, `pin-tests`; `review` blocked (calibration-10 FAIL; a PASS with the disclosed defects counted real, recorded, not applied); headroom from its calibration-4 cell (146034 tokens) |
| `cc-opus-max` | max | review | 307k | - | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-opus-xhigh` | xhigh | review, fix, pin-tests | 246k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-opus-high` | high | build-ui@T3, build-tests, review@T1, fix@T2, research-collect, docs-mechanical, pin-tests | 2651k | PASS | PASS / PASS / PASS / PASS | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-opus-medium` | medium | fix, pin-tests | 154k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-sonnet-xhigh` | xhigh | review | 328k | - | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-sonnet-high` | high | build-tests, review, fix, research-collect, docs-mechanical, pin-tests | 183k | PASS | PASS / PASS / PASS / PASS | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-sonnet-medium` | medium | fix, pin-tests | 137k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-sonnet-low` | low | review, fix, pin-tests | 128k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-haiku-high` | high, no vision | build-tests, fix, research-collect, docs-mechanical, pin-tests | 726k | PASS | PASS / PASS / PASS / PASS | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-haiku-medium` | medium, no vision | fix, pin-tests | 187k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |
| `cc-haiku-low` | low, no vision | pin-tests | 175k | PASS | - / - / - / - | - / - | - / - | - / - | unchanged from host-policy-8 |

With the current prices and host-policy-9 every request routes as under host-policy-8 but the moves of the
section's sweep: every delegate bound is $0.20 lower and every direct bound $10 per Mtok of work lower (the lead's 5-2
price), a `review` of at most 15k tokens delegates
to `cc-sonnet-low` when declared T1 and is blocked otherwise (no lead-direct `review@T3`), and `pin-tests` declared T1
restricted to Fable candidates delegates to `cc-fable-medium` or `cc-fable-high`. With the default candidates no Fable
delegate wins a route. Other work of at most 15k tokens goes direct to the lead.

### The table (host-policy-8, the `trace/policies/host-policy-8.json` fixture)

Revision 8's profiles, in policy order (section 'Calibration run 4 (host-policy-8)'). The calibration-1..3 grades of
each profile are those of the host-policy-6 table below, unchanged. A `-` is a cell the profile did not run.

| Profile | Effort | Qualified for | Headroom tested | calibration-4 fix@T3 | calibration-5 / -6 / -7 / -8 build-core / build-tests / research-collect / docs-mechanical | Basis (host-policy-8) |
|---|---|---|---|---|---|---|
| `cc-fable-xhigh` | xhigh, **direct only** (the lead), up to 15k tokens | build-core@T3, build-ui@T3, build-tests@T3, review@T3, fix@T3, docs-mechanical@T3, research-collect@T3, pin-tests@T3 | 460k | - | - / - / - / - | lead-direct, exempt from the typed-evidence rule (E3); unchanged, held in words only (its tuple and price name claude-fable-5-1); the run-4 `fable-xhigh` cell ran claude-fable-5-2 |
| `cc-fable-max` | max | review | 230k | - | - / - / - / - | **held** 2026-11-29 (`qualified-at: null`, the fable hold): the alias now launches claude-fable-5-2 |
| `cc-fable-high` | high | review@T1, fix, pin-tests | 352k | - | - / - / - / - | **held** 2026-11-29 (`qualified-at: null`, the fable hold); the run-4 `fable-high` cell ran claude-fable-5-2, not this profile's model |
| `cc-fable-medium` | medium | review, fix | 172k | - | - / - / - / - | **held** 2026-11-29 (`qualified-at: null`, the fable hold); the run-4 `fable-medium` cell ran claude-fable-5-2, not this profile's model |
| `cc-opus-max` | max | review | 307k | - | - / - / - / - | unchanged |
| `cc-opus-xhigh` | xhigh | review, fix, pin-tests | 246k | PASS | - / - / - / - | fix@T3: one pass at T3, not a qualification (rule 5.3) |
| `cc-opus-high` | high | build-ui@T3, build-tests, review@T1, fix@T2, research-collect, docs-mechanical, pin-tests | 2651k | PASS | PASS / PASS / PASS / PASS | host-policy-8: `build-tests`, `research-collect`, `docs-mechanical` added (one T1 pass each, normal and low risk); `build-core` withheld (one pass, rule 2, R4-6); fix@T3 one pass; headroom from the accepted sr-pack-4a outcome (2650686 tokens), amendment A1, approved by the owner 2026-11-30 |
| `cc-opus-medium` | medium | fix, pin-tests | 154k | PASS | - / - / - / - | fix@T3: one pass at T3, not a qualification |
| `cc-sonnet-xhigh` | xhigh | review | 328k | - | - / - / - / - | unchanged |
| `cc-sonnet-high` | high | build-tests, review, fix, research-collect, docs-mechanical, pin-tests | 183k | PASS | PASS / PASS / PASS / PASS | host-policy-8: `build-tests`, `research-collect`, `docs-mechanical` added; `build-core` withheld (one pass, rule 2, R4-6); fix@T3 one pass |
| `cc-sonnet-medium` | medium | fix, pin-tests | 137k | PASS | - / - / - / - | fix@T3: one pass; headroom from its calibration-4 cell (136786 tokens) |
| `cc-sonnet-low` | low | review, fix, pin-tests | 128k | PASS | - / - / - / - | fix@T3: one pass; headroom from its calibration-4 cell (127649 tokens) |
| `cc-haiku-high` | high, no vision | build-tests, fix, research-collect, docs-mechanical, pin-tests | 726k | PASS | PASS / PASS / PASS / PASS | host-policy-8: `build-tests`, `research-collect`, `docs-mechanical` added; `build-core` withheld (one pass, rule 2, R4-6); fix@T3 one pass, and the fix-x2-1 reference is not an independent second (R4-1: the same task) |
| `cc-haiku-medium` | medium, no vision | fix, pin-tests | 187k | PASS | - / - / - / - | fix@T3: one pass; headroom from its calibration-4 cell (186534 tokens) |
| `cc-haiku-low` | low, no vision | pin-tests | 175k | PASS | - / - / - / - | fix@T3: one of the two later passes the 2026-10-18 demotion needs, not a re-qualification (rule 5.4) |

With the current prices and host-policy-8 the adapter routes, at the request's declared tier, `build-tests`,
`research-collect` and `docs-mechanical` declared T1 to `cc-haiku-high` up to 725999 tokens and to `cc-opus-high` from
726000 to 2650999 (blocked from 2651000). Amendment A1 sends every request of 1492000-2650999 tokens that `cc-opus-high`
holds at its tier to `cc-opus-high`, where revision 7 blocked it. The calibration headroom raises send a `review` declared T1 of 114000-127999 tokens to
`cc-sonnet-low`, and a `fix` or `pin-tests` declared T1 of 183000-186999 tokens to `cc-haiku-medium`, at the bounds
revision 7 gave them. Every other request, at every size and tier, routes as revision 7 did (swept in the tests):
`build-ui` (any tier) to `cc-opus-high`, `review` at T1 to `cc-sonnet-xhigh` at its median, `fix` at T1 to
`cc-haiku-high` and at T2 to `cc-opus-high`, `pin-tests` at T1 to `cc-haiku-low`. `build-core` above 15k tokens is
blocked at every tier, and so is every T2 or T3 request revision 7 blocked. The held fable profiles were on no route.
Work of at most 15k tokens goes direct to the lead.

### The table (host-policy-6, the `trace/policies/host-policy-6.json` fixture; host-policy-7 holds the same profiles)

| Profile | Effort | Qualified for | Headroom tested | calibration-1 pin / fix / review | calibration-2 pin / fix / review | calibration-3 pin / fix / review | Typed references | Basis |
|---|---|---|---|---|---|---|---|---|
| `cc-fable-xhigh` | xhigh, **direct only** (the lead), up to 15k tokens | build-core@T3, build-ui@T3, build-tests@T3, review@T3, fix@T3, docs-mechanical@T3, research-collect@T3, pin-tests@T3 | 460k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | - | session runs (host-policy-1) + calibration-1, -2, -3; every entry @T3 (host-policy-5); exempt from the typed-evidence rule (E3: the lead's own inline work) |
| `cc-fable-max` | max | review | 230k | - / - / - | - / - / PASS | - / - / PASS | - | calibration-2 + calibration-3 review only: two passes |
| `cc-fable-high` | high | review@T1, fix, pin-tests | 352k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | gsi-u5-rereview4 review@T1 | calibration-1, -2, -3; host-policy-6: `fix@T2` dropped to bare `fix` (the U5 fix rounds have no outcome row), `review@T1` backed by the gsi-u5-rereview4 outcome and the calibration PASSes |
| `cc-fable-medium` | medium | review, fix | 172k | PASS / PASS / PASS | PASS / PASS / PASS | FAIL / PASS / PASS | - | calibration-1, -2, -3; `pin-tests` blocked by the run-3 pin FAIL until two later passes (rule 3) |
| `cc-opus-max` | max | review | 307k | - / - / - | - / - / PASS | - / - / PASS | - | calibration-2 + calibration-3 review only: two passes |
| `cc-opus-xhigh` | xhigh | review, fix, pin-tests | 246k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | - | calibration-1, -2, -3 |
| `cc-opus-high` | high | build-ui@T3, review@T1, fix@T2, pin-tests | 1492k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | sr-policy-2 build-ui@T3, sr-policy-3 build-ui@T3, sr-policy-4 build-ui@T3, sr-ci-item4 build-ui@T3, sr-policy-5 build-ui@T3, sr-host-review review@T1, sr-host-rereview1 review@T1, sr-host-rereview2 review@T1, sr-host-fix1 fix@T2, sr-host-fix2 fix@T2 | calibration-1, -2, -3; headroom from the accepted sr-policy-5 outcome (1029194 tokens); host-policy-6: `build-ui@T3`, `review@T1`, `fix@T2` backed by accepted outcomes; `build-core@T3`, `build-tests@T3`, `research-collect@T2` dropped (pre-adapter units, no outcome row) |
| `cc-opus-medium` | medium | fix, pin-tests | 154k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | - | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs (G-1 recorded, not applied) |
| `cc-sonnet-xhigh` | xhigh | review | 328k | - / - / - | - / - / PASS | - / - / PASS | - | calibration-2 + calibration-3 review only: two passes |
| `cc-sonnet-high` | high | review, fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / PASS | PASS / PASS / PASS | - | calibration-1, -2, -3; review: FAIL, PASS, PASS - two passes after the fail |
| `cc-sonnet-medium` | medium | fix, pin-tests | 128k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | - | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs |
| `cc-sonnet-low` | low | review, fix, pin-tests | 114k | PASS / PASS / PASS | PASS / PASS / PARTIAL | PASS / PASS / PASS | - | calibration-1, -2, -3; review: PASS, PARTIAL, PASS - two passes |
| `cc-haiku-high` | high, no vision | fix, pin-tests | 726k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | fix-x2-1 fix@T3 | calibration-1, -2, -3; headroom from the accepted fix-x2-1 outcome (725422 tokens); review: FAIL, FAIL, PASS - one of two later passes; the fix-x2-1 reference is one pass at T3, not a qualification |
| `cc-haiku-medium` | medium, no vision | fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | - | calibration-1, -2, -3; review: FAIL, FAIL, PASS - one of two later passes |
| `cc-haiku-low` | low, no vision | pin-tests | 175k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | - | calibration-1, -2, -3; `fix` demoted 2026-10-18 (two consecutive verification-failed outcomes); host-policy-6: `docs-mechanical` dropped (the mechanical extraction dispatch has no outcome row); review: FAIL, FAIL, PASS |

Every delegate entry above is backed by typed evidence: a PASS grade entry at its tier, or a typed reference (the
"Typed references" column, `<task> <category>@<tier>`). With the current prices and host-policy-6 the adapter routes,
at the request's declared tier, `build-ui` (any tier) to `cc-opus-high`, `review` at T1 to `cc-sonnet-xhigh`, `fix` at
T1 to `cc-haiku-high` and at T2 to `cc-opus-high` (its only holder at T2), and `pin-tests` at T1 to `cc-haiku-low`; a
`build-core`, `build-tests`, `research-collect` or `docs-mechanical` request above 15k tokens is blocked (no delegate
holds them; section 'Calibration-first evidence'), as are the T2 and T3 requests revision 5 blocked. Work of at most
15k tokens goes direct to the lead.

### The table (host-policy-5, history: the `trace/policies/host-policy-5.json` fixture)

Revision 5's table, kept as the record of what revision 6 rewrote or dropped (its test reads the fixture).

| Profile | Effort | Qualified for | Headroom tested | calibration-1 pin / fix / review | calibration-2 pin / fix / review | calibration-3 pin / fix / review | Basis |
|---|---|---|---|---|---|---|---|
| `cc-fable-xhigh` | xhigh, **direct only** (the lead), up to 15k tokens | build-core@T3, build-ui@T3, build-tests@T3, review@T3, fix@T3, docs-mechanical@T3, research-collect@T3, pin-tests@T3 | 460k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; host-policy-5: every entry re-declared @T3 (the lead integrates every unit of every tier, direct only) |
| `cc-fable-max` | max | review | 230k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-fable-high` | high | review@T1, fix@T2, pin-tests | 352k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; host-policy-5: fix @T2, review @T1 re-declared from the U5 rounds |
| `cc-fable-medium` | medium | review, fix | 172k | PASS / PASS / PASS | PASS / PASS / PASS | FAIL / PASS / PASS | calibration-1, -2, -3; `pin-tests` blocked by the run-3 pin FAIL until two later passes (rule 3) |
| `cc-opus-max` | max | review | 307k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-opus-xhigh` | xhigh | review, fix, pin-tests | 246k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | calibration-1, -2, -3 |
| `cc-opus-high` | high | build-core@T3, build-ui@T3, build-tests@T3, review@T1, fix@T2, research-collect@T2, pin-tests | 1030k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; headroom from the accepted sr-policy-3 outcome (847844 tokens); host-policy-5: build-core, build-ui, build-tests @T3, fix and research-collect @T2, review @T1 re-declared from the production units |
| `cc-opus-medium` | medium | fix, pin-tests | 154k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs (G-1 recorded, not applied) |
| `cc-sonnet-xhigh` | xhigh | review | 328k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-sonnet-high` | high | review, fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / PASS | PASS / PASS / PASS | calibration-1, -2, -3; review: FAIL, PASS, PASS - two passes after the fail (review new in host-policy-4) |
| `cc-sonnet-medium` | medium | fix, pin-tests | 128k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs |
| `cc-sonnet-low` | low | review, fix, pin-tests | 114k | PASS / PASS / PASS | PASS / PASS / PARTIAL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, PARTIAL, PASS - two passes (review new in host-policy-4) |
| `cc-haiku-high` | high, no vision | fix, pin-tests | 726k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; headroom from the accepted fix-x2-1 outcome (725422 tokens); review: FAIL, FAIL, PASS - one of two later passes; host-policy-5: fix-x2-1 recorded as one pass at T3, not a qualification |
| `cc-haiku-medium` | medium, no vision | fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: FAIL, FAIL, PASS - one of two later passes |
| `cc-haiku-low` | low, no vision | docs-mechanical, pin-tests | 175k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; `fix` demoted 2026-10-18 (two consecutive verification-failed outcomes); review: FAIL, FAIL, PASS |

The session runs behind the host-policy-1 rows: `cc-fable-xhigh`, the lead's own direct fixes and integration units;
`cc-fable-high`, workflow runs `wf_1fcbe585-d1e` (U5 review 3, fix 3, re-review 3) and `wf_7f80ebc5-5a8` (U5 fix 4);
`cc-opus-high`, 302 completed dispatches (28 builds, 130 reviews, 39 fix rounds, 26 research runs), every unit at
ACCEPT within three fix rounds; `cc-haiku-low`, one mechanical extraction dispatch (91k tokens). Host-policy-3 adds
the four profiles the lead listed (`cc-opus-xhigh` and the review-only `cc-sonnet-xhigh`, `cc-opus-max`,
`cc-fable-max`), each with its siblings' config, tools, vision and context-tested. The exact model ids live in
`host-policy.json`. The `Profile:` line prints the full identity tuple
`(id, harness, provider, model, effort, config)`.

With the current prices, host-policy-5 (the fixture) routes, at the request's declared tier, `build-core`,
`build-ui`, `build-tests` (any tier) and `research-collect` (T1, T2) to `cc-opus-high` (no calibrated profile is
qualified for any of them), `review` at T1 to `cc-sonnet-xhigh` (`cc-sonnet-low` and `cc-sonnet-high` are qualified
but their headroom is below the 209000-token review median), `fix` at T1 to `cc-haiku-high` and at T2 to
`cc-opus-high`, and `docs-mechanical` and `pin-tests` at T1 to `cc-haiku-low`; a `review`, `pin-tests` or
`docs-mechanical` request at T2 or T3 and a `fix` or `research-collect` request at T3 are blocked (a
`docs-mechanical` request at T3 goes direct to the lead at 15k tokens or fewer; section 'Difficulty tiers'). Under host-policy-4 the same categories routed the same way without a tier. The required reviewer of every `build-*` and `fix` delegate is `cc-sonnet-xhigh` ($2.09 at the review
median; it was `cc-opus-high`, $4.18, through host-policy-3). Work of at most 15k tokens goes direct to the lead.

**`pin-tests` routes to the cheapest qualified profile, `cc-haiku-low`.** A pin declared T1 at the default size (120000 tokens) has an
output-rate bound of $0.06 there (120000 x the output rate / 1e6), plus $1.00 of brief overhead at the lead's rate:
$1.06 all-in. No reviewer is added, because `pin-tests` names no review: every pin is verified mechanically (red before
the fix, green with it, the guard-removal proof, lint) and the lead reads the diff. The three profiles of that model
share the $1.06 bound, so Gate 5 ranks equal bounds (equal exactly, as they are shown, not as their doubles: fourteenth
break test of #193, H5) by the lower output rate, then the **lower effort**, then the id:
calibration-1 measured fewer tokens at the lower effort for every model on every task (12 model-task pairs).
`cc-sonnet-low` (114k) is qualified, but its headroom is below a default pin, so a pin that size fails it at Gate 2.

### The table (host-policy-4, history: the `trace/policies/host-policy-4.json` fixture)

Revision 4's table, untiered, kept as the record of what revision 5 re-declared (its test reads the fixture).

| Profile | Effort | Qualified for | Headroom tested | calibration-1 pin / fix / review | calibration-2 pin / fix / review | calibration-3 pin / fix / review | Basis |
|---|---|---|---|---|---|---|---|
| `cc-fable-xhigh` | xhigh, **direct only** (the lead), up to 15k tokens | build-core, build-ui, build-tests, review, fix, docs-mechanical, research-collect, pin-tests | 460k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3 |
| `cc-fable-max` | max | review | 230k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-fable-high` | high | review, fix, pin-tests | 352k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3 |
| `cc-fable-medium` | medium | review, fix | 172k | PASS / PASS / PASS | PASS / PASS / PASS | FAIL / PASS / PASS | calibration-1, -2, -3; `pin-tests` blocked by the run-3 pin FAIL until two later passes (rule 3) |
| `cc-opus-max` | max | review | 307k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-opus-xhigh` | xhigh | review, fix, pin-tests | 246k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | calibration-1, -2, -3 |
| `cc-opus-high` | high | build-core, build-ui, build-tests, review, fix, research-collect, pin-tests | 848k | PASS / PASS / PASS | PASS / PASS / PASS | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; headroom from the accepted sr-policy-3 outcome (847844 tokens) |
| `cc-opus-medium` | medium | fix, pin-tests | 154k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs (G-1 recorded, not applied) |
| `cc-sonnet-xhigh` | xhigh | review | 328k | - / - / - | - / - / PASS | - / - / PASS | calibration-2 + calibration-3 review only: two passes (review new in host-policy-4) |
| `cc-sonnet-high` | high | review, fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / PASS | PASS / PASS / PASS | calibration-1, -2, -3; review: FAIL, PASS, PASS - two passes after the fail (review new in host-policy-4) |
| `cc-sonnet-medium` | medium | fix, pin-tests | 128k | PASS / PASS / PASS | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, FAIL, PASS - one of the two later passes rule 3 needs |
| `cc-sonnet-low` | low | review, fix, pin-tests | 114k | PASS / PASS / PASS | PASS / PASS / PARTIAL | PASS / PASS / PASS | calibration-1, -2, -3; review: PASS, PARTIAL, PASS - two passes (review new in host-policy-4) |
| `cc-haiku-high` | high, no vision | fix, pin-tests | 726k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; headroom from the accepted fix-x2-1 outcome (725422 tokens); review: FAIL, FAIL, PASS - one of two later passes |
| `cc-haiku-medium` | medium, no vision | fix, pin-tests | 183k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | calibration-1, -2, -3; review: FAIL, FAIL, PASS - one of two later passes |
| `cc-haiku-low` | low, no vision | docs-mechanical, pin-tests | 175k | PASS / PASS / FAIL | PASS / PASS / FAIL | PASS / PASS / PASS | session runs (host-policy-1) + calibration-1, -2, -3; `fix` demoted 2026-10-18 (two consecutive verification-failed outcomes); review: FAIL, FAIL, PASS |

### How to add evidence

1. A qualification run cannot go through `dispatch`: a profile not qualified for the category fails Gate 2, and
   `dispatch` refuses it even with `--deviation`. Running an unqualified profile on real work is a host policy
   that Holdshort does not sanction (spec-v2 §12: "No dispatch on unknown ... capability"). The path this host
   uses is a **calibration run** outside Holdshort routing: the same graded tasks for every profile, on past work
   with a known answer (calibration-1: the R16 finding), graded by the lead (friction item 14). Its grades go in
   `trace/calibration-<n>/observations.json`, never in the ledger.
2. Run `rate`. It prints one `CALIBRATION` line per profile and category with the pass, partial and fail counts
   across every calibration run, e.g. `CALIBRATION cc-sonnet-low review: 1 pass, 1 partial, 0 fail (calibration-1,
   calibration-2)`. It reads both observation formats: calibration-1 grades the review with the boolean
   `review-grade.score`, calibration-2 with the three-valued `review-grade.result` (PASS, PARTIAL or FAIL; any other
   value counts as ungraded, never as a pass). A task an observation does not carry (the review-only profiles' pin
   and fix) was not run and is not counted. It writes the counts under
   `calibration` in `trace/qualification-stats.json`, apart from the outcome stats. Calibration counts never make a
   proposal. Separately, three `accepted` outcomes for an unqualified (profile, category) produce a **qualification
   proposal**; such outcomes appear only if the lead records out-of-band runs in the ledger by hand, as dispatch
   records marked `deviation: true`.
3. The lead applies the qualification rules above and ratifies by editing `host-policy.json`: add the category to
   `qualified-for` (under host-policy-5 at its tier, `<category>@T<k>`; bare reads `@T1`), append the run ids and the
   `calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)` entries to `evidence` (under host-policy-6 a
   production outcome goes in as a typed reference, `outcome: <task-id> <category>[@T<k>] accepted <YYYY-MM-DD>
   (trace/outcomes/<task>-<seq>.json)`, the line `rate` prints with a qualify proposal; free text supports nothing,
   section 'Calibration-first evidence'), set `qualified-at` to the ratification date, and set `expires` (at most three months out). Bump
   `policy-revision`. The decision files bind every decision to the policy digest, so old decisions stay readable.
   A decision not yet dispatched is refused at `dispatch` once the policy is edited, so a demotion or a revocation takes
   effect on pending decisions too: decide those tasks again. When a revision changes what the goldens or the base tests
   assume, freeze the previous policy as `trace/policies/host-policy-<n>.json` and keep them on it (never in
   `trace/decisions/`, whose file names belong to decisions). host-policy-6 was live at the rename (ADR-0003), so its
   frozen copy keeps the upstream block named `smartrouter`; `route.mjs` accepts that name only there and in
   host-policy-1..5. A policy with typed references loads from
   `trace/policies/` too: a fixture under `<root>/trace/policies/` resolves its references against `<root>`, the
   directory holding that trace (`policyRoot`, the lead's integration fix of policy finding 5 of host-policy-6); the
   two directory names are the rule, and a copy anywhere else resolves against its own directory.
4. A profile with `qualified-at: null` or a past `expires` fails Gate 2 until this is done.

## The learning loop

`outcome` records go in, `rate` turns them into proposals, and the lead edits the policy. The adapter never
writes the policy.

- `rate` aggregates outcomes per (profile, category), and under an enforced policy (host-policy-5) per (profile,
  category, tier), the stats keys and proposals reading `<category>@T<k>` (section 'Difficulty tiers'): accepted, verification-failed, partial, cost-overrun,
  cancelled, blocked, escalated, plus how many came from host deviations. It counts **one outcome per dispatch**:
  a later outcome record for the same dispatch supersedes the earlier one (spec-v2 §10.5, decision-trace.md §4),
  so recording a correction never double-counts. The correction takes the place of the dispatch's first outcome: the
  dispatches stay in the order they first ended in, so a correction that repeats a result makes no two failures
  consecutive that were not, and does not make the result a newer one. An outcome that names another profile's dispatch is `unknown`.
  It writes `trace/qualification-stats.json`
  (`outcomes-counted` after supersession, `outcome-records` before), which is byte-identical when regenerated from
  the same ledger.
- It proposes **demotion** of a profile from a category after two consecutive `verification-failed` outcomes there
  since its `qualified-at`, or after any `cost-overrun` since then. An outcome counts since `qualified-at` when it has had
  its result since then. One from before it is neither of the two failures; if it is itself a `verification-failed` or a
  `cost-overrun` it does not stand between them, and any other result does.
- It proposes **qualification** after three `accepted` outcomes in a category the profile is not qualified for, counted
  since its `qualified-at`, if it has one, as above, and after its last outcomes that demote (two consecutive `verification-failed`, or a `cost-overrun`, at that tier or a lower one), so an applied demotion
  is not followed by a proposal to undo it from the runs before it.
  `dispatch` refuses such runs, so these outcomes can only come from runs the lead recorded by hand (see 'How to
  add evidence'), and never for a category the policy does not define. The `PROPOSAL` line ends with the typed references the lead would paste, one per accepted outcome
  (host-policy-6, E7):
  `PROPOSAL qualify <id> for <category>[@T<k>]: 3 accepted while unqualified (host deviations: ...); not applied — the lead ratifies by editing host-policy.json; typed evidence to paste: "outcome: <task> <category>[@T<k>] accepted <YYYY-MM-DD> (<path>)", ...`.
  With `--trace` outside the policy file's directory there is nothing to paste: the line ends with
  `; no typed evidence to paste: the outcome store <dir> is outside the policy file's directory <dir>, and a reference cannot leave it (E1)`.
  Each line is read by the policy check's own rules first. One that check would refuse (a trace folder named `trace (2)`,
  an Outcome file that is gone) is not offered, and the line says so: `; no typed evidence to paste for <n> of them:
  <the first reason>`.
  For a policy under `trace/policies/` that directory is the one holding `trace/`, where E1 resolves its references
  (since host-policy-10; before, `rate` used the file's own folder and could offer lines E1 resolves elsewhere).
- It proposes a **`headroom-tested` raise** when an accepted outcome (the latest per dispatch) completed more tokens
  than its profile's current value:
  `PROPOSAL profiles.<id>.headroom-tested: <current> -> <tokens rounded up to the next thousand> (accepted outcome <task> completed <tokens> tokens); not applied — the lead ratifies by editing host-policy.json`.
  One proposal per profile, from its largest accepted run; unknown tokens propose nothing. The rounded value is at most
  2^53 - 1, the largest count a double holds exactly: a run of 2^53 - 1 tokens proposes 9007199254740991, not
  9007199254741000, which `decide` would read as no tested headroom once ratified. It never moves a route:
  `decide` routes by `headroom-tested` as it stands. (The first sr-policy-3 decision was blocked on a stale
  headroom that nothing proposed: `cc-opus-high` had completed 770527 tokens at 514000.) The proposals are written
  under `headroom-proposals` in `qualification-stats.json`.
- It **flags** a profile whose `expires` falls within 14 days.
- It prints the **calibration evidence** next to the outcome stats, one `CALIBRATION` line per profile and category,
  read from every `trace/calibration-<n>/observations.json`, pass, partial and fail counted across runs (see 'How to
  add evidence'). These lines feed the lead's
  qualification rules, never a proposal: proposals stay outcome-based. An unreadable observations file stops `rate`
  with exit 4.
- Proposals are printed, never applied. Until the lead edits the policy, `decide` routes by the policy as it
  stands, and its Uncertainty line names every pending proposal to demote, qualify or re-qualify the chosen profile (the `headroom-tested` and usage
  coefficient proposals are `rate`'s alone), e.g.
  `pending proposal (not applied): demote cc-opus-high from fix: 2 consecutive verification-failed (f-1, f-2)`.

- With usage windows configured, `rate` also derives **observed usage coefficients** from paired readings and
  proposes coefficient changes (section 'Usage windows').

MoonAliza the product gets the same loop later, through its Phase 6 advisory UI. That is out of scope here; this
adapter serves the build process only.

## Usage windows

This host runs on a Claude subscription. Its finite resource is not cash. It is two rolling usage windows, which
the platform reports on every turn as a `rate_limit_event`:

```
rate_limit_info.unifiedWindows = {
  "five_hour": { "resetsAt": 1792278000, "utilization": 0.2 },     // epoch seconds; 0..1
  "seven_day": { "resetsAt": 1792864800, "utilization": 0.05 }
}
```

(observed 2026-10-17T19:00:22Z: `five_hour` resets 2026-10-17T23:00:00Z, `seven_day` 2026-10-24T18:00:00Z). The
`usage-windows` block in `host-policy.json` turns the feature on. Without the block every decision says
`usage windows: not configured` in Uncertainty, and nothing here applies.

**The reading.** The lead reads the latest event with the `claude-code-remote` tool
`list_events(kinds=["rate_limit_event"])`. The adapter cannot call that tool. The lead pastes the event's
`rate_limit_info`, its bare `unifiedWindows`, or the normalised form
`{ "windows": { "<w>": { "utilization", "resets-at" } }, "note" }` into a file, then runs:

```
node docs/orchestration/smartrouter/route.mjs usage <reading.json> --now 2026-10-17T19:00:22Z
usage reading recorded: 2026-10-17T19:00:22Z five_hour 0.2 (resets 2026-10-17T23:00:00Z), seven_day 0.05 (resets 2026-10-24T18:00:00Z)
```

This appends `{ ts, windows: { <w>: { utilization, resets-at } }, source: "rate_limit_event", note }` to
`trace/usage.jsonl`. `ts` is the observation time: **pass `--now` with the `rate_limit_event`'s own timestamp**
(`2026-10-17T19:00:22Z` above), not the time of the paste. Every age, the 30-minute staleness included, is measured
from `ts`, so an event pasted 83 minutes after it happened is stale at once, as it should be. When `--now` is
omitted, `ts` is the clock, and `usage` says so on stderr:
`route.mjs: note: no --now, so the reading's ts is the clock (<ts>); pass --now <the rate_limit_event's own timestamp>, because staleness is measured from ts`. Only the windows the policy names are
recorded. A window's time is read from `resetsAt` when that is a number above 0 (epoch seconds, written as ISO-8601
in UTC), else from `resets-at` (ISO-8601, written as given), and the checks below and their messages name the time in
the form it was read from: a `resets-at` as given (thirteenth break test of #193: H12; one with an offset was named in
UTC), and epoch seconds not after `ts` as the millisecond they are checked at. A `resetsAt` of 0 or less is not a time: the window falls back to `resets-at`, which is
then the time checked, named and written (before, it was written as `isoOf` made it, so `9999-12-31T23:59:59-01:00`
was recorded as `+010000-01-01T00:59:59Z`, which every later read refused, and a `resets-at` too far out was named
as `0 (epoch seconds)`). Exit 2, with nothing appended, when:

- a policy window is missing from the reading;
- a utilization is not a number in [0, 1];
- a `resetsAt` is a number above a double's range (JSON reads `1e309` as `Infinity`): it is not passed over for
  `resets-at` (thirteenth break test of #193: H13; before, a `resets-at` beside it was recorded instead). One below it
  (`-1e309`, read as `-Infinity`) is a number of 0 or less, and the window falls back to `resets-at`, as for any such
  number (fourteenth break test of #193: H8; this said "past a double's range", either way);
- a `resets-at` is not strictly after `ts`, or is more than one window length (`length-seconds`) after it. A rolling
  window cannot reset later than that, and the check catches epoch milliseconds pasted as seconds;
- a `resetsAt` in epoch seconds is after 9999-12-31T23:59:59.999Z, the last time `usage.jsonl` can hold (it is written
  as ISO-8601 with a four-digit year, the form every later read expects). It is checked at the millisecond it is
  written with, the fraction of one dropped, so `1792263600.0005` against a `ts` of 2026-10-17T19:00:00Z is not
  strictly after it. The milliseconds are counted exactly from the number as written, not from its product with 1000
  as a double, so `1.001` is 1970-01-01T00:00:01.001Z (GPT review of #193, round 48: R48-4; before, `1.001 * 1000`
  was 1000.9999999999999 and the time was stored a millisecond early);
- `ts` is not after the previous reading's `ts` (readings are monotonic, like the ledger clock).

`route.mjs usage` with no file prints the latest reading, its age, and each window's headroom:

```
latest usage reading 2026-10-17T19:00:22Z (age 9.63 min, max 30)
  five_hour: utilization 0.2, resets 2026-10-17T23:00:00Z, headroom 9 Mtok ((0.9 - 0.25 - 0.2) / 0.05)
  seven_day: utilization 0.05, resets 2026-10-24T18:00:00Z, headroom 50 Mtok ((0.9 - 0.1 - 0.05) / 0.015)
```

**What refreshes a reading.** Only a new `route.mjs usage <reading.json>`. A reading is used by decisions whose `now`
is at most `reading-max-age-minutes` (30) after it. It stops counting for a window the moment that window's
`resets-at` passes: a reading from before a reset says nothing about the new window (fail-closed). When either
happens, `route.mjs usage` with no file reports it (`stale; refresh with route.mjs usage`, or
`reset since the reading`). A decision uses the latest reading at or before its own `now`, never a later one; with
none, `usage` says `no usage reading recorded in <path>` when the file holds none, and `no usage reading at or before
<now> in <path> (N later)` when all its readings are later (thirteenth break test of #193: H10).

**The rule.** The standing rule (user, 2026-10-14) stops work at 0.90 of the weekly window, and this host applies
the same threshold to the five-hour window. Each window also keeps a `lead-reserve` for the lead's own work, which
no recorded sub-agent token counts: 0.25 of five_hour and 0.10 of seven_day since host-policy-3 (0.05 each before;
see 'Measured coefficients (run 2)'). Gate 4 runs after its call, repair, deadline and price checks, and
requires, in this order:

1. a reading exists at or before `now`, and `now - ts <= reading-max-age-minutes`. Otherwise it fails with
   `usage reading missing`, or `usage reading stale: age N min > 30; refresh with route.mjs usage`. The limit is
   counted in whole milliseconds, rounded down, exactly from the number as written, here and in the summary `usage`
   prints (GPT review of #193, round 48: R48-5: `8.333333333333333e-5` minutes is 4.9999999999999998 ms, but its
   product with 60000 as a double is 5, so a reading 5 ms old passed as fresh). `N` is the age in minutes at 2
   decimals, followed by the age in milliseconds, `N min (M ms)`, here and in the summary, when the minutes shown would
   compare with the limit otherwise than the age does (round 49: R49-6: a reading 5 ms old was refused as `age 0 min >
   0.00008333333333333333`);
2. no window has reset since the reading (`now < resets-at` for each window). Otherwise:
   `usage window <w> reset at <iso> after the reading; refresh with route.mjs usage`;
3. for each window,
   `projected = utilization + ((dispatched + tokens) / 1e6) x utilization-per-mtok <= stop-at - lead-reserve`,
   compared exactly from the reading and the policy as written and the tokens as a count (GPT review of #193, round
   49: R49-4: the doubles' difference was allowed 1e-12, so 0.65 + 229000 tokens at 1e-12 per Mtok, which is
   0.650000000000229, passed a limit of 0.9 - 0.25).
   `tokens` is the count the cash bound uses: the work alone for direct, and work + the required reviewer's
   median (for categories whose verification names a review) + `delegate-overhead-tokens` for a delegate.
   `dispatched` is the sum of the `usage-tokens` of every dispatch, of any task, recorded at or before `now` that
   the reading cannot hold in full:
   - a dispatch recorded after the reading's `ts`, finished or not: the reading cannot contain work dispatched
     after it;
   - a dispatch recorded at or before the reading's `ts` with no outcome at or before it: the unit was in flight
     when the reading was taken and keeps consuming after it. It counts at its **full** `usage-tokens`, which
     over-counts the part the reading already holds (the safe direction).
   A dispatch stops counting only at a reading taken at or after its outcome. A newer reading alone does not
   release a unit still running, and neither does an outcome alone. So record the outcome, then paste a fresh
   reading. Otherwise:
   `usage window <w>: projected P > S (stop-at X - lead-reserve Y); resets <iso>`, `P` and `S` at 4 decimals, or both
   as the decimals they are when 4 decimals would not tell `P` above `S` (`projected 0.650000000000229 > 0.65`), with
   ` (with N tokens dispatched and not in the reading)` after `P` when `dispatched` is not zero, followed by
   `; defer until the reset` when the window resets before the task deadline. A dispatch counted here with no
   `usage-tokens` (recorded while the feature was off) is unknown, and Gate 4 fails closed:
   `usage reading <ts> predates dispatch seq S of <task>, whose usage-tokens are unknown; refresh with route.mjs usage`
   for one recorded after the reading, and
   `usage reading <ts> does not hold dispatch seq S of <task> (in flight since <iso>, no outcome before the reading), whose usage-tokens are unknown; record its outcome, then refresh with route.mjs usage`
   for one in flight from before it.

A candidate that fails step 3 is ineligible, and Gate 5 ranks the remaining candidates. Every single delegate
projects the same tokens, so among single candidates only direct and delegate can differ here. In host-policy-1,
direct is the cheaper of the two whenever it is eligible (host-policy-2 too). `blocked` and every other route come out of the existing
flow unchanged.

A speculative set is the exception: both members are dispatched and run at once, so the set projects the **sum** of
its members' tokens (two delegates: twice one delegate's tokens), as its shared cash budget sums their cash. When the
sum does not fit, the route is not speculative: the best single candidate is chosen, and Uncertainty says
`uncertainty high; speculative not used (the set's summed usage projection, N tokens, does not fit: <step-3 reason>)`.
A speculative decision's `usage-tokens` is that sum, so `dispatch` re-checks the sum for each member.

The decision file carries
`usage: { reading-ts, reading-age-minutes, reading-age-ms, dispatched-not-in-reading-tokens, windows: { <w>: { utilization, resets-at, projected, headroom-mtok } } }`.
`reading-age-minutes` is the reading's age at 2 decimals, and `reading-age-ms` the same age in whole milliseconds, the
unit Gate 4 compares with `reading-max-age-minutes`; both are `null` with no reading (thirteenth break test of #193:
F10: a reading refused as stale at 1800001 ms against 30 minutes was recorded as 30 minutes alone).
`projected` is the chosen profile's projection (the set's, for speculative), `null` when the route is blocked.
`headroom-mtok` is the window's headroom (below), `null` for a window that has reset since the reading, which says
nothing about the new window, as `usage` withholds it (thirteenth break test of #193: H7). It
also carries `usage-tokens`, the tokens projected for the chosen profile (the set's sum, for speculative). The decision ledger record carries `usage-tokens` as an additive
field. The Gate 4 note in the walkthrough names the binding window (`usage window five_hour binds: projected
0.2273 <= 0.65` for a default `build-core` unit against the reading above). `projected`, and the note's two numbers,
are the exact projection and limit of step 3 rounded to 4 decimals, a half up, so they never read against the
comparison, and the binding window is the one with the least exact slack (GPT review of #193, round 50: R50-1: from
the doubles, 0.0000271 + 229000 tokens at 0.0001 per Mtok against 0.00417 - 0.00412, both exactly 0.00005, was
admitted with the note `projected 0.0001 <= 0`). Uncertainty says
`usage windows: coefficients host-declared (<coefficient-basis>)`.

`dispatch` re-checks steps 1-3 at its `--now`, against the decision's `usage-tokens` plus every dispatch the
reading does not hold, as in step 3 (other than the other members of the same speculative decision, which the decision's sum already
covers). A decision taken 25 minutes before can be stale by dispatch time, and the window can fill up in between:
two decisions taken against one reading cannot both be dispatched when only one fits. Each dispatch record carries
the additive field `usage-tokens` it commits (a speculative member: its share of the set's sum). A failing step refuses the dispatch
with exit 3 and the same reason text, e.g.
`usage check refused cc-opus-high (decision seq 1, usage-tokens 229000): usage reading stale: age 31 min > 30; refresh with route.mjs usage`.
The pre-dispatch recheck walks Gate 4 with the readings as well, so a host deviation is held to the windows too.

**Headroom.** `headroom-mtok = (stop-at - lead-reserve - utilization) / utilization-per-mtok - dispatched / 1e6`:
the million sub-agent tokens the window still admits after the dispatches the reading does not hold (step 3). It is
counted exactly from the policy and the reading as written and the tokens as a count (GPT review of #193, round 50:
R50-2: from doubles, the division multiplied the subtraction's rounding, so `(0.3 - 0.1 - 0.2) / 1e-16` was -0.2776
Mtok, not 0), and rounded once to 4 decimals, down, toward minus infinity, so it never shows more than Gate 4 admits: a
window just past its limit shows -0.0001, and a window at its limit, or under it by less than 0.0001 Mtok, shows 0
(fourteenth break test of #193: H3; this said only a window exactly at its limit: at utilization 0.649999 under a limit of
0.65 and 0.05 per Mtok, 0.00002 Mtok is left and 0 is shown) (thirteenth break test of #193: F8; rounded a half up until then, it showed 0.229 Mtok at utilization 0.79505 under stop-at 0.9, lead-reserve 0.05
and 0.24 per Mtok, where a unit of 229000 tokens is refused, and 0 for a window just past its limit).
Against the reading above, five_hour admits (0.90 - 0.25 - 0.20) / 0.05 = 9 Mtok: sixteen default `build-core`
delegations (545k tokens each: 316k work + 209k review + 20k overhead; a seventeenth would bring the total to 9.265).
Gate 4 counts them: each dispatch lowers the headroom the next decision and dispatch see, and keeps lowering it
while it runs, across any number of newer readings, until a reading taken at or after its outcome. A delegation
that runs longer than `reading-max-age-minutes` therefore stays in the accounting through the refreshes the
staleness rule forces. seven_day admits (0.90 - 0.10 - 0.05) / 0.015 = 50 Mtok. `route.mjs usage` with no file
prints `dispatched and not in the reading: N tokens (A since the reading, B in flight from before it)` and
subtracts N from each window's headroom.
When N would pass 2^53 - 1, the largest count a double holds exactly, it is not a count: `usage` prints
`dispatched and not in the reading: past 2^53 - 1 tokens, which a double does not hold exactly; not counted, and no headroom is computed`
and each window's line `headroom not computed`, the decision file writes `dispatched-not-in-reading-tokens` and each `headroom-mtok` as
`null`, and the decision is blocked and the dispatch refused (exit 3) with
`usage reading <ts>: the tokens dispatched and not in the reading total past 2^53 - 1, which a double does not hold exactly; they cannot be projected; refresh with route.mjs usage`.
A dispatch the reading does not hold whose `usage-tokens` are unknown (recorded with the feature off) leaves the
headroom unknown too: after its `dispatched and not in the reading: unknown (...)` line, `usage` prints each window's
line with `headroom not computed (a dispatch not in the reading has unknown usage-tokens)`, and the decision file writes
each `headroom-mtok` as `null`, as it writes `dispatched-not-in-reading-tokens` (thirteenth break test of #193: H6; the
headroom left that dispatch out). Gate 4 refuses such a decision, as step 3 says.
The tokens a decision projects are a sum too (work + review + brief overhead; a speculative set's members), and one past
2^53 - 1 is named by its operands, never printed as a total: a candidate is refused with `usage tokens to project, work
9007199254740989 + review 0 + brief overhead 4, total past 2^53 - 1, which a double does not hold exactly; they cannot be
projected`, and a speculative set that does not fit says `the set's summed usage projection does not fit: usage tokens to
project, <member> <tokens> + <member> <tokens>, total past 2^53 - 1, ...`.

What the gate cannot see is the lead's own work, which is never dispatched. The `lead-reserve` is the margin for
that alone, and on this host it is the larger cost: run 2 measured about 0.40 of five_hour per hour of active lead
work, so the 0.25 reserve is about 40 minutes of it. In sub-agent terms the same 0.25 is 0.25 / 0.05 = 5 Mtok, more
than nine default `build-core` delegations (545k tokens = 0.0273 of the window each); the reserve is sized by the
lead's turns, not by delegations.

**Measured coefficients (run 2).** Host-policy-3 ratifies `utilization-per-mtok` from calibration run 2
(`wf_fe91e1d6-d78`), measured with the lead idle but for one check-in, from the readings in `trace/usage.jsonl` at
2026-10-17T23:22:51Z and 2026-10-18T01:23:32Z (nothing in flight at either end) over the run's 7,872,276 reported
sub-agent tokens:

| Window | Reading 23:22:51 | Reading 01:23:32 | Measured per Mtok | host-policy-2 | host-policy-3 (ratified) | lead-reserve |
|---|---|---|---|---|---|---|
| five_hour | 0.12 | 0.39 | 0.0343 | 0.24 (about 7x) | **0.05** | 0.05 -> **0.25** |
| seven_day | 0.28 | 0.36 | 0.0102 | 0.06 (about 6x) | **0.015** | 0.05 -> **0.10** |

The ratified values are about 1.5x the measured ones, rounded up: the conservative direction. Both windows carry
`ratified-at` 2026-10-18T01:23:32Z, so `rate` considers only later observations. Separately, lead-only work (no
sub-agent running) moved five_hour from 0.02 to 0.12 between 2026-10-17T23:07:08Z and 23:22:51Z: about 0.40 per hour
of active lead work. **The lead's own turns, not sub-agent tokens, are this host's dominant cost**, and the old 0.05
reserve covered about eight minutes of them; 0.25 covers about 40. `rate` could not learn any of this: the run was
not dispatched through the adapter, so every pair of readings during it had no recorded outcome tokens (`T` = 0,
skipped), and during ordinary work every pair spans a running unit (friction items 17 and 18). The gate's arithmetic
is unchanged. `route.mjs usage` against the committed readings, at 2026-10-18T01:45:00Z:

```
latest usage reading 2026-10-18T01:30:06Z (age 14.9 min, max 30)
  dispatched and not in the reading: 829000 tokens (829000 since the reading, 0 in flight from before it)
  five_hour: utilization 0.42, resets 2026-10-18T04:00:00Z, headroom 3.771 Mtok ((0.9 - 0.25 - 0.42) / 0.05 - 0.829 dispatched and not in the reading)
  seven_day: utilization 0.36, resets 2026-10-24T18:00:00Z, headroom 28.5043 Mtok ((0.9 - 0.1 - 0.36) / 0.015 - 0.829 dispatched and not in the reading)
```

**The coefficients before (host-policy-1 and -2, superseded).** `utilization-per-mtok` was host-declared from two
coarse observations:

- 2026-10-14 17:01 to 18:18: the weekly window went from 0.82 to 0.88 while about 1.06M recorded sub-agent tokens
  ran (the lead's own tokens unrecorded). That is 0.06 / 1.06 = 0.057 per Mtok, declared as **0.06** for
  `seven_day`.
- 2026-10-17 18:00 to 19:00 (both windows fresh at 18:00): `five_hour` reached 0.20 while `seven_day` reached 0.05,
  so the five-hour window moves about four times as fast. That gives **0.24** for `five_hour`.

The first observation divides by recorded sub-agent tokens only, while the lead's own unrecorded tokens moved the
window too, so it overstates the coefficient, which is the safe direction. The second fixes only the ratio between
the windows. A coefficient must be a finite number > 0: unknown is not allowed, because a window with no coefficient
cannot be projected. It must also keep the headroom (below) a finite number at 4 decimals, which `1 / coefficient`
bounds, so a coefficient below about `5.6e-305` is refused, and be at most `1e6`: a larger one says one token uses
more than the whole window, which no pair of readings can show.

**Learning the coefficients.** `rate` pairs consecutive readings. For each pair with no reset of the window between
them (the same `resets-at` instant, however each reading writes it, not passed by the later reading), it computes
`observed = (u2 - u1) / (T / 1e6)`, where `T` sums the `tokens` of the dispatches whose first outcome has its `ts` in
`(ts1, ts2]`, each as its latest outcome gives them: a correction written after a later reading changes the count, not
when it was spent. A pair is skipped and counted under `skipped` when any outcome in it has unknown tokens,
when `T` is past 2^53 - 1 (`inexact-tokens`: each count is at most that, their sum need not be, and a double does not
hold it exactly), when `T` = 0 (only unrecorded tokens moved the window), or when utilization fell under one `resets-at`
(`negative-delta`: a rolling window shedding old usage, or a mistaken paste, says nothing about what the tokens
cost). `qualification-stats.json` gets
`usage: { <w>: { observed: [{ from, to, delta, tokens, coefficient }], max-observed, current, skipped } }`. `rate`
prints `PROPOSAL usage-windows.windows.<w>.utilization-per-mtok: <current> -> <max-observed>` when the maximum
observed exceeds the current by more than 10 % (upward at once: the conservative direction). It proposes a lower
value only when the last three observations are all below 90 % of the current, and then proposes the highest of
those three (downward slowly), and never a value the policy refuses (<= 0, or so small its headroom is not a finite
number). The stats show each coefficient at 6 decimals; the thresholds read them unrounded, and a proposal carries
one to 12 significant digits (GPT review of #193, round 47: R47-5: at 6 decimals, 0.2640001 against 0.24 read as
0.264, not more than 10 % above, and 4.9e-7 against 1e-7 as 0). The thresholds are compared exactly: each
coefficient is `(b - a) * 1e6 / tokens` from the two utilizations as the readings write them, and 110 % and 90 % are
of the current coefficient as the policy writes it (GPT review of #193, round 48: R48-3: as doubles, 0.546 - 0.282 is
0.26400000000000007, so exactly 10 % above 0.24 was proposed up, and three of exactly 90 % of 0.05 down). Whether a
proposal is made is decided exactly, and the value it carries is the exact coefficient to 12 significant digits; the
stats' `delta` and `coefficient` are the exact values at 6 decimals (GPT review of #193, round 49: R49-1: from doubles,
0.8000000000000002 - 0.8 is 1.1102230246251565e-16, so 2e-16 per Mtok against a current 1.5e-16 crossed the threshold
but made no proposal, and three observations of 2e-16, 1e-16 and 1e-16 against 3e-16 proposed 1.11022302463e-16, not
2e-16). The lead ratifies by editing the policy, as for every other proposal.

**`ratified-at`.** Each window may carry `ratified-at` (ISO-8601): the time the lead last ratified its
coefficient. `rate` considers only observations whose later reading is after it for the upward maximum and
the three-in-a-row downward rule, so a ratified downward change is not followed by an upward proposal from
older history (re-review finding SW-5). Ratify by editing the coefficient and `ratified-at` together. Pairs
of readings with a unit in flight at either reading are skipped as `spanning` (SW-8): a unit's tokens are
recorded whole at its outcome, so such a pair cannot say what they cost.

## Policy findings (host-policy-10)

1. **A contract fixes the argv, what follows it and the expect; not which files.** Options are refused where an
   alternative admits operands only, so `npm run typecheck --if-present` (no script: exit 0), a name filter that matches
   nothing and `--passWithNoTests` satisfy nothing, and a file checker or a new test names its file. Which operands
   remains open: `npx eslint` on a file the change did not touch, or `node --test` on a file that defines no test (node
   runs it as one test, exit 0 if it loads), satisfy their contracts and check nothing of the change. The scope of a
   check stays the brief's and the reviewer's to judge. The full suite is the runner alone, so a contract cannot tell
   whether the runner finds the repository's tests: `node --test` where there is no node test file, or
   `python3 -m unittest` where nothing is discovered (Python 3.10 and 3.11 exit 0 on `Ran 0 tests`; 3.12 exits 5),
   satisfies the full-suite contract and compares nothing; the brief names the repository's runner.
2. **An environment prefix satisfies nothing.** `NODE_OPTIONS=--max-old-space-size=2048 npm run typecheck` and
   `TMPDIR=$(mktemp -d) npx vitest run` start with the assignment, not the command; the ledger records both. The
   environment belongs to the harness, or the owner adds an alternative.
3. **The expect is matched exactly.** The ledger's expects are prose (`exit 0 (lint)`, `lint exit 0`); a brief now
   copies the contract's expect.
4. **MoonAliza's full-suite comparison has no alternative.** It ran `bash <path>/gate.sh` with `compare.py`, a
   machine-specific path and a pipeline; `npx vitest run` with `no test that passed on the baseline fails` stands for it.
5. **Four categories block until the owner defines their names**: `review`, `research-collect`, `docs-mechanical` and
   `pin-tests` (above).
6. **The skill's text does not say it yet.** A brief never carries credentials, and Gate 1 here denies a
   credential-shaped value whatever data classes are declared, but `skills/holdshort/SKILL.md` and
   `references/gates.md` are unchanged: both are policy sources that the six frozen comparison manifests
   (`tools/comparison/manifest-*.json`) and their task set pin by digest, and the harness refuses a changed source
   (`policy source changed after freeze`). Adding the line needs the owner's decision on a new freeze.
7. **Gate 1 denies a little more than `check_secrets.py`.** Where Pythons could differ, the scan takes the wider
   reading: a position next to a non-ASCII letter or digit can be a word boundary, and a code point this Node has
   unassigned counts as whitespace; U+FEFF is whitespace to JavaScript and not to Python. So `ésk-` followed by 24 key
   characters, a key that ends in a non-ASCII letter, or `token` and U+FEFF before `=`, is denied here and passed by
   `check_secrets.py` on this python3; the corpus test lists each such string for the python3 at hand (U+1E030, a letter
   from Unicode 15.0, is unassigned to Python 3.10 and 3.11, so their `\b` reads a boundary next to it too). A brief
   that puts a credential-shaped run of characters right after a non-ASCII letter is reworded.

## Policy findings (host-policy-9)

Found while re-binding the fable profiles. The lead decides.

1. **Small reviews lost their direct route.** Dropping `review@T3` from the lead-direct profile (rule 5.4) leaves no
   direct holder of `review`. A review of at most 15000 tokens declared `T1` now delegates to `cc-sonnet-low` (about
   $0.90 all-in); undeclared (it reads `T3`), `T2` or `T3` it is blocked until two later Fable review passes, or until
   another profile holds `review` above `T1`. The lead declares the tier of every review.
2. **"Never lowered" met a model change.** The headroom rule was written for one model. Lowering it for medium, high
   and xhigh is the lead's reading (a 5-1 run says nothing about 5-2); a later 5-2 run raises it again by the usual rule.
3. **The lead's price fell, so every bound moved.** The $10/$50 -> $8/$40 change lowers a delegate's all-in bound by
   $0.20 (the brief overhead, 20000 tokens at the lead's output rate) and a direct bound by $10 per Mtok of work (at
   most $0.15, at the 15000-token limit). No route or profile changes but the sweep's three moves. The bounds are
   list-price estimates; the host runs on the subscription.
4. **Review needs the judging change first.** Two later review passes on two tasks are needed for any Fable profile,
   and the lenses' reading of "a caller the specification does not define" rejected the wire pack's disclosed defects.
   The judging Definition change (its own PR) is a precondition of the next review run; that run is then not
   like-for-like with calibration-10, which is not regraded.

## Policy findings (host-policy-8)

Found while ratifying calibration run 4. The lead decides.

1. **The `fable` alias now launches another model: a hold.** Calibrations 1-3 ran `claude-fable-5-1` and every run-4
   fable cell ran `claude-fable-5-2`. The policy's four fable profiles name `claude-fable-5-1`, and the prices block
   prices only that. A dispatch to a `cc-fable-*` profile would run a model its qualifications were not measured on,
   under a Brief whose identity tuple names the wrong one. **Do not dispatch `cc-fable-max`, `cc-fable-high` or
   `cc-fable-medium`** until the lead re-binds them to `claude-fable-5-2` with evidence and a price row, or pins
   `claude-fable-5-1`. Host-policy-8 enforces this with `qualified-at: null`: Gate 2 refuses them, and `dispatch`
   refuses them even as a deviation. No default route reached them, so no route moves. The lead-direct `cc-fable-xhigh`
   is not held by the policy, because that would make `direct` unroutable. But its Brief tuple and price name
   `claude-fable-5-1`, and the lead does not dispatch it as a sub-agent while the hold stands (RUN.md, open items).
2. **Two readings of a pre-tier outcome.** Host-policy-5 and -6 count two "would be T2 by the table" outcomes as "two
   passes at T2 (rule 2.3)" for `cc-opus-high` `fix@T2`. Rule 5.3 asks for an outcome "whose request carried that tier",
   and `rate` counts a pre-tier outcome at T1. Host-policy-8 does not rely on either reading: it withholds
   `cc-haiku-high` `fix@T3` on independence (R4-1), and it leaves `cc-opus-high` `fix@T2` and its note as they are (the
   lead's decision). Under the stricter reading, `fix@T2` would rest on no pass at T2.
3. **Rule 4 and the `build-tests` case.** The calibration-6 case is pin-shaped. Rule 4 says the pin task does not
   represent `build-tests`. The lead's amendment (rule 4a) resolves the conflict with R4-4 and R4-6: a pin-shaped cell
   against mutants, declared by the run plan, represents `build-tests` at T1. Size is not held back. A T1-declared
   request routes on the 120k-169k cells up to `cc-opus-high`'s 2650999 tokens (1491999 before amendment A1), so the
   T1 rubric is the only guard.
4. **The docs-mechanical grade needs a human read.** LAUNCH section 5 step 2 says the checker passes a report that
   gives the counts to the wrong run or hides the whole report in an HTML comment. The results commit (`03de14e`)
   records that each report was read. That is not in RUN.md or the evidence folder. The calibration-8 entries rely on
   that commit message.
5. **The sr-pack-4a consequence list was incomplete** (found applying amendment A1). The ratification text, RUN.md and
   HANDOFF.md said the raise would open 1492000-2650999-token requests for `build-ui` at every tier, `review@T1`, and
   `fix@T1` and `fix@T2`. The sweep finds four more: `build-tests`, `research-collect`, `docs-mechanical` and
   `pin-tests`, each declared `T1`, which `cc-opus-high` holds as well (the first three since host-policy-8). They are
   inside the same bounds ($30.84-56.11) and on the same profile. The owner approved the raise on the shorter list; A1
   states the full one, and the owner may want to confirm it.

## Policy findings (host-policy-7)

Found while building revision 7 (unit sr-policy-7). The lead decides.

1. **The kit and the adapter disagreed on where the review's tier sits.** D8 read the review's tier from the
   candidate's `review` object. The kit writes it on `review-grade`, beside the review's category, and writes nothing
   tiered on `review`. A run-4 review at T2 would have counted as T1 without a word. Revision 7 reads `review-grade`
   (the lead's FU-4), with `review` as the fallback. No committed run carries a tier on either.
2. **The fixed mapping is not checked against the policy.** `host-policy-1` has no `pin-tests`, yet `rate` under it has
   always counted the pin task as `pin-tests`. Revision 7 checks a task object's own category against the policy and
   leaves the fixed mapping unchecked. Checking it would change the output for runs 1-3 under `host-policy-1`, which G2
   forbids.
3. **The README title and the policy's `_comment` named MoonAliza as the host.** The title now says Claude Code (G6).
   The policy's `_comment` still says "for the MoonAliza build process", because G4 allows only the three listed changes
   to the policy. A later revision can reword it.
4. **sr-policy-7's decision file is not on this branch.** The G1 test pins the fixture's digest as a literal. It also
   checks any `trace/decisions/sr-policy-7-<seq>.json` that is present: the bound revision must be `host-policy-6` and
   the bound digest must be the fixture's. Once the lead's decision is committed, that check is no longer vacuous.

## Policy findings (host-policy-6)

Found while building revision 6 (unit sr-policy-6). The lead decides.

1. **The proposal was not at the path the brief names.** `/home/user/smartrouter` is still checked out at `5bd473a`
   (PR #98), where `docs/proposals/calibration-first-onboarding.md` does not exist. It was read from Holdshort main as
   merged (`7f7fc75`, which contains PR #102's merge `bb3fa6c`), through the read-only main worktree of that repository
   (`git show origin/main:` gives the same bytes); nothing was copied but the passages this README quotes.
2. **The proposal still says hosts MUST NOT emit or require its form.** Its status line (quoted in section
   'Calibration-first evidence') is unchanged by the merge, and its review record ends with `pending delta review`, as
   the tiers proposal's did (host-policy-5 policy finding 7, friction item 22). Host-policy-6 requires the typed form
   on the operator's merge of PR #102 and the lead's E1-E7. The exposure is bounded the same way: the rule applies only
   under `"evidence": "typed"`, and deleting that key returns the host to free-text evidence with no code change (the
   `outcome:` lines would still be checked and resolved, E1 being unconditional; they all resolve).
3. **The lead-direct exemption has no clause upstream** (E3, friction item 23). Without it `cc-fable-xhigh`'s eight
   `@T3` entries, held on the lead's integration record and T1 calibration grades, would be refused, and `direct`
   would become unroutable for every bounded task.
4. **One check beyond E1: the Outcome's `owner-profile` must be the referencing profile.** E1 lists the task, the
   outcome, the date and the category; without the owner a profile could cite another profile's accepted outcome as
   its own capability evidence. Every reference of the lead's table satisfies it. The lead may drop the check.
5. **A host-policy-6 fixture will not load from `trace/policies/`.** Each revision so far froze its predecessor as
   `trace/policies/host-policy-<n>.json` and decided the old assertions on it. Under E1 the references resolve against
   the policy file's directory, so `trace/policies/host-policy-6.json` would look for
   `trace/policies/trace/outcomes/...` and be refused (exit 2). The revision that freezes host-policy-6 has to write the
   fixture's test derivatives beside a copy of the store, as these tests do for the live policy (`LIVE_OFF_DIR`), or
   the lead decides another resolution base for fixtures. Nothing in this revision needs it. **Resolved at
   integration (lead):** `policyRoot` resolves a policy under `<root>/trace/policies/` against `<root>`; the test
   "E1 (fixture root)" pins it, so the revision that freezes host-policy-6 pins its assertions as every revision did.
6. **Four categories have no delegate** (E6). `build-core`, `build-tests`, `research-collect` and `docs-mechanical`
   requests above 15000 tokens are blocked until run 4's host-pack cells qualify a profile; the github-sign-in run's
   remaining build units in those categories are affected (the RUN.md consequence is the lead's).
7. **The references depend on the ledger beside the outcomes.** This host's Outcomes carry no `ts` (§10.3 has none),
   so a reference's day is its outcome record's, read from `ledger.jsonl` next to `outcomes/`; an outcome file copied
   without its ledger is unresolvable. The day is the UTC day of the record's `ts`.
8. **A pre-tier reference's tier is the host's word.** Every reference in the table points at a decision made before
   revision 5, so E1 accepts any declared tier there with the "would be" note: `build-ui@T3` rests on the lead's reading
   of five- to nine-file units, not on a recorded tier. A reference against a tiered decision is checked.
9. **The notes count permitted files.** The "would be" notes give each decision's `permittedEffects` count; the
   brief's table says "five and nine files", but `sr-policy-5`'s request named six (its outcome touched five).
10. **The policy's `_comment` still describes evidence as run ids or calibration grade entries.** E5 defines revision
    6 as revision 5 plus the key and the table, so the comment was left as it was; it does not mention the typed
    reference.

## Policy findings (host-policy-5)

Found while building revision 5 (unit sr-policy-5). The lead decides.

1. **The proposal was not at the path the brief names.** `/home/user/smartrouter` is checked out at `5bd473a` (PR #98),
   where `docs/proposals/difficulty-tiers.md` does not exist. The proposal was read from Holdshort main as merged
   (`7f7fc75`, which contains PR #100, `2e30291`), with `git show` in that same repository; nothing was copied but the
   passages the brief asks to quote.
2. **The undeclared default blocks two categories outright.** D3's default reads T2 for every normal- and low-risk
   category, and every `pin-tests` and `docs-mechanical` holder is bare (T1), so an undeclared pin or docs request is
   `blocked`; so is an undeclared `review` or `fix` (T3), which only the lead-direct profile holds. Declared T1 they
   route as before. This is the rule as written (the proposal's default is "conservative because a tier the host did
   not think about is the case the Context describes"), but it makes the declaration mandatory in practice for four
   of eight categories.
3. **The learning loop reads the tier of the dispatch's own decision.** D7 says per task; Item 3 has the lead raise a
   tier and decide the same task again after a `verification-failed` outcome, and a per-task tier would then count the
   first, failed dispatch at the raised tier, hiding a demotion of the lower one. `learn()` reads the dispatch's
   `decision-seq` and that decision file's tier, and its category (thirteenth break test of #193: F7), when the file
   names the Brief the decision records (the class of R56-F1); for a dispatch
   recorded without one, the task's decision before it, and the task's one hand-walked file only when that decision
   is the task's first decision and its one decision with no file at its ledger seq, and the file names its Brief and
   no other decision file's or ledger decision's (the hand-walked records; R49-3; fourteenth break test of #193: H1;
   R55-F1; R56-F1 and its class); an
   outcome no file
   tells counts as `unknown` (thirteenth break test of #193: F9; before, at the task's latest tier). Pinned
   by a test; the lead may revert to the per-task reading.
4. **Every pre-revision outcome counts at T1.** By D7 a decision without a tier counts at T1, so `rate` on the
   committed ledger under host-policy-5 shows `cc-opus-high build-ui@T1`, `fix@T1`, `review@T1` (15 outcomes, no
   proposals), while the re-declaration reads those units as T2 or T3. Under rule 5 a fail at T1 is a fail at every
   tier, so the T1 label is the stricter reading of old failures. The three re-declared profiles' `qualified-at`
   moved to 2026-10-18, so their earlier outcomes no longer enter their learning streams.
5. **The `cc-fable-xhigh` lines carry no "would be T<k> by the table".** The table gives that line whole; the lead's
   integration work is not tiered unit by unit. It includes `docs-mechanical@T3`, which Item 1 says is "never" T3; a
   declared T3 above the floor is accepted (D3), so the entry routes such a request to the lead below
   `direct-max-tokens`.
6. **A review above T1 has no delegate.** No calibrated profile holds `review@T2` or above, and the production
   reviews re-declared are T1. Every T2 or T3 review request the lead dispatches is blocked until run 4 (or a later
   run) qualifies one; the required reviewer of a unit is unaffected (D5).
7. **The proposal says hosts MUST NOT emit or require its fields until a delta review accepts it; host-policy-5 emits and requires them.**
   The merged text (Holdshort `7f7fc75`; the file is unchanged since PR #100's merge commit `2e30291`, and the same
   on `origin/main`) opens:

   > Status: **draft proposal, not normative; revision 2 after the independent review of 2026-10-18 (Request Changes
   > on 987a4e3).** Nothing in `skills/` is amended by this document. If accepted after independent review (plan
   > §15), the items below would become one additional Gate 2 rule, an additive host-policy qualification form,
   > additive §9/§10 fields under the §13 "additive unknown fields remain ignorable" rule, and one
   > calibration-protocol change for the host under `hosts/claude-code/`; until then hosts MUST NOT emit or require
   > them.

   Its review record ends with the row `| 1-5 (revision 2) | pending delta review | — | — |`, and no later commit
   changes the status. Under D6 host-policy-5 emits `DifficultyTier` and `difficulty-tier` (the decision, the §10.1
   Brief, the §10.5 ledger decision record), and under D3 and D4 it requires the tier (the floor refusal, Gate 2 by
   tier). The basis is a decision, not the text: the operator chose on 2026-10-18 to merge PR #100 (with #101 and
   #102) into main without the delta review (the github-sign-in run ledger, `RUN.md`, commit `b8e1a1d`, as relayed by
   the originating session), and the lead's brief for this unit adopts the merged text as the specification with
   D1-D9 binding where it leaves a choice. Two things limit the exposure. The fields are additive under §13, so a
   reader that ignores unknown fields is not broken. And the rules apply only under `"difficulty-tiers": "enforced"`:
   deleting that key from `host-policy.json` returns the host to per-category routing with no code change (D1, D2:
   the tiered entries still load). With the key removed, a default `fix`, `review`, `pin-tests` and
   `docs-mechanical`, a `build-ui` at 250000 and a `fix` declared T2 route as host-policy-4 routes them (probed in
   fix round 1). A decision taken under the enforced revision would then be refused at dispatch (`the route changed` where the untiered route picks another profile, as for a fix declared T2; `changed: difficulty-tier` where it picks the same one), the mirror of the pending-decision note. Until the delta review is recorded, host-policy-5 runs
   ahead of the specification it cites. Whether to keep the key on until then is the lead's call.

## Policy findings (host-policy-4)

Found while building revision 4 (unit sr-policy-4). The lead decides.

1. **The required reviewer moved with the table.** The brief names the fix and review defaults; it does not name the
   reviewer. With `cc-sonnet-xhigh` review-qualified, the reviewer of every `build-*` and `fix` delegate is
   `cc-sonnet-xhigh`, not `cc-opus-high`: the review bound falls from $4.18 to $2.09, a default fix from $5.28 to
   $3.19, and the stored build request from $11.50 to $9.41. This is the existing reviewer rule applied to the
   table, not a new rule. In practice, a review that used to go to the profile with 130 production reviews now goes
   to one with two calibration passes on one task. A lead who wants a stronger reviewer would pass `candidates`, or
   qualify review per risk (the difficulty-tiers proposal upstream).
2. **The review-only run-id entry** says `review graded ...; a review-only profile in that run (no pin or fix cell)`
   rather than the brief's `pin, fix and review graded`, which is not true of `cc-sonnet-xhigh`, `cc-opus-max` and
   `cc-fable-max` in run 3. Revision 3 made the same call (its finding 4).
3. **`cc-sonnet-low` and `cc-sonnet-high` are review-qualified but take no default review.** Gate 2 compares the
   work estimate alone with `headroom-tested` (209000 against 114000 and 183000); the brief's "209000 + overhead"
   overstates what Gate 2 counts, and the outcome is the same. A smaller review with an explicit `estimatedTokens`
   below their headroom can route to `cc-sonnet-low`, the cheaper of the two.
4. **"lead-notes N-1".** The block entry cites `lead-notes N-1`, as the brief words it. `trace/calibration-3/lead-notes.md`
   has no N-1 label: the pin FAIL is its section "pin:fable-medium FAIL — an over-specified pin". The entry is kept
   verbatim; the README cites the section.
5. **One test moved that the brief did not list by name.** `committed policy (ii)` ends by comparing the stored build
   request's bound with the hand-walked golden's ($11.50, review at `cc-opus-high`). Under revision 4 that bound is
   $9.41, so the test runs on the host-policy-3 fixture, and the live policy has its own assertion
   (`host-policy-4 routing: the stored build request ...`). `committed policy (i)` (no reading: Gate 4 fails closed)
   and P2-4 are unchanged under revision 4 and stay on the live policy.
6. **A frozen policy is judged against the ledger it was frozen with.** The host-policy-3 table test's headroom rule
   reads accepted outcomes up to 2026-10-18T09:07:43Z, the last record at the unit's base commit, so a later
   outcome can never redden the fixture's tests. The host-policy-4 test reads the whole ledger, as the live test did
   in revision 3: an accepted outcome above a headroom figure reddens it until the lead ratifies `rate`'s proposal.
7. **The `cc-opus-high` row's basis was stale.** The host-policy-3 table said the 848k headroom came from the accepted
   sr-policy-2 outcome (770527 tokens). It came from sr-policy-3 (847844 tokens, ratified in `9698427`). The
   revision-4 row says so.

## Policy findings (host-policy-3)

Found while building revision 3 (unit sr-policy-3). The lead decides.

1. **The suite was red at the start.** At `b525131` the suite gave 78 pass, 2 fail (cwd the unit's worktree):
   commit `490b7ed` raised `cc-opus-high` to 771000 in the policy only, while the README table said 514k and the
   host-policy-2 test computed the headroom from calibration runs alone. Fixed first, on its own commit: the README
   row says 771k and the test counts accepted ledger outcomes as completed runs, as the policy's definition does.
2. **The brief's headroom list was stale for `cc-opus-high`** ('514000 (unchanged)'). The policy has carried 771000
   since `490b7ed`; 'never lowered' keeps it.
3. **'Every entry this revision adds or changes'** was read as every qualification added or changed: the profiles
   whose `qualified-for` changed and the four new ones take `qualified-at` 2026-10-18 and the new reviewer. The
   three unchanged profiles keep theirs, because a new `qualified-at` would also restart their demotion streams
   (the learning loop counts outcomes since `qualified-at`).
4. **The review-only run-id entry** says `review graded ... a review-only profile in that run (no pin or fix cell)`
   rather than the brief's `pin, fix and review graded`, which would not be true of those three profiles.
5. **A default `fix` now goes to the cheapest model.** It is the policy's own economics under the lead's table and
   note on `fix`; the guards the note names (headroom, fresh re-review, demotion) are the only difference from a
   production-qualified worker. A lead who wants a size floor for `fix` would raise the category's median or pass a
   larger `estimatedTokens`.
6. **The usage-window tests moved to the host-policy-2 fixture.** SW-1 and SW-2 assumed host-policy-2's profile set
   (the speculative review pair was `cc-opus-high` + `cc-fable-high`; under host-policy-3 `cc-opus-xhigh` ties
   `cc-opus-high` and joins the pair), and the others its coefficients. They run on the frozen fixture unchanged;
   P2-4 and the two 'committed policy' tests stay on the live policy.

## Policy findings (host-policy-2)

Found while building revision 2 (unit sr-policy-2). The lead decides.

1. **Equal bounds at one model.** Rule 4 and the table qualify the three profiles of the cheapest model for
   `pin-tests`, and the bound prices them on the same tokens, so they tie at $1.06. The rule the adapter had
   (lower output rate, then alphabetical id) picked `cc-haiku-high`, the costliest of the three in tokens. Gate 5 now
   ranks the lower effort before the id (commit "Gate 5 ranks equal all-in bounds by lower effort"), on the
   calibration-1 token counts. That commit stands alone so the lead can ratify or revert it. The reviewer choice for
   the categories that need one still ranks by rate, then id: no two review-qualified profiles tie in host-policy-2.
2. **`headroom-tested` of `cc-haiku-low` rose from 92000 to 139000** on its calibration-1 runs (largest completed:
   138101 tokens, a review graded FAIL on its findings, not on its context). That resolves host-policy-1 finding 1
   below: a default `docs-mechanical` request now routes to `cc-haiku-low`. A pin needs it too: 120000 tokens are
   not below 92000.
3. **Two qualified profiles cannot take a default pin.** `cc-sonnet-low` (110k) and `cc-opus-medium` (115k) ran
   every calibration task below 120000 tokens, so their tested headroom is below the `pin-tests` median. They are
   more expensive than the `cc-haiku-*` profiles anyway; a later run with a larger pin would raise them.
4. **The adapter checks the form of the evidence, not the rules.** `validatePolicy` refuses a `qualified-for` or a
   `calibration-<n>:` entry naming an unknown category and a malformed grade entry (and, under typed evidence, a grade
   its run did not give). It does not count passes for
   rule 2 or rule 3: production passes live in the ledger and in the session's run journal, not in the policy, so a
   check over the policy alone would refuse a qualification the rules allow.
5. **The base tests moved to the fixture with the goldens.** Three base tests asserted host-policy-1 facts that
   revision 2 changes (`cc-sonnet-high` without a fingerprint, `cc-haiku-low` at 92000). They run on the
   host-policy-1 fixture, unchanged, and the live policy has its own tests.

## Policy findings (host-policy-1)

These were found while building the adapter. The lead decides.

1. **A default `docs-mechanical` request is blocked** (resolved in host-policy-2, finding 2 above). `cc-haiku-low` has `headroom-tested` 92000, which equals the
   category's `median-tokens` 92000. Gate 2 requires the estimate to be strictly below headroom, so a request
   without `estimatedTokens` fails on the only delegate qualified for that category, and the lead's direct path
   stops at 15k tokens. Reproduction: `decide` on a `docs-mechanical` request with no `estimatedTokens` prints
   `context: 92000 tokens not below headroom-tested 92000 on cc-haiku-low`. Either test haiku above 92k, or pass a
   real estimate.
2. **`tools: true` cannot attest a tool list.** Categories require named tools (`research-collect` needs
   `firecrawl`), but profiles declare a boolean. The adapter accepts `true` as covering every required tool, and
   checks a list when one is given. A per-profile tool list would make Gate 2's "required tools present" checkable.
3. **The hand-walked ledger records `cash-spent: 0.0`.** decision-trace.md §1 says missing billable usage is
   "`unknown`, never zero". The adapter writes `null` for both `cash-spent` and `cash-cap`. The lead's six initial
   lines keep `0.0` because the ledger is never rewritten.
4. **The hand walk for `cc-haiku-low` on a `review` request stopped at its first reason.** The adapter's Gate 2
   collects every reason, as the fixture runner's `run_gates` does, and also reports
   `context: 209000 tokens not below headroom-tested 92000`. The first failing gate (2) and the route are
   identical.
5. **The `gsi-u5-rereview4` dispatch (18:12) precedes its decision (18:40).** The decision was walked after the
   fact, and the dispatch is honestly marked as a host deviation. The adapter now refuses a `now` earlier than a
   task's latest event, so such a sequence cannot be produced through it.

## Friction log for Holdshort upstream

Every point where the spec was ambiguous or did not fit a subscription host. Citations are to
`StepenkoAnatoli/Holdshort@fbe7bca`.

1. **No cash accounting in subscription hosts.** gates.md Gate 4: "Strict caps additionally require a reliable
   conservative billable bound and reliable host accounting". A subscription with weekly token limits has neither
   per-call USD nor a cap to enforce. Yet spec-v2 §10.5 types `counters.cash-spent` and `cash-cap` as numbers, and
   §10.3 types `evidence.actual-spend` as a number. This host writes `null` for all three and reports cash as an
   estimate on every Uncertainty line. Upstream could add an `accounting: estimate-only` mode that types these
   fields as `number | null` and names the resource that *is* finite here (weekly tokens).
   **Closed** for the cash fields: Holdshort accepted Item 4 of `docs/proposals/usage-windows-gate4.md` on
   2026-10-18 (upstream unit sr-ci-item4). A `null` is conformant beside `counters["cash-basis"]: "estimate-only"`
   (§10.5) or `evidence["actual-spend-basis"]: "estimate-only"` (§10.3), and the adapter writes both markers
   (section 'Enforced vs advisory'). Records written before that stay unmarked. The finite resource (the usage
   windows) is still untyped upstream (item 16).
2. **What counts as one "original task" across iterative review rounds.** SKILL.md 'Closed feedback loop' and
   spec-v2 §7 allow "at most one same-profile corrective dispatch per original task". brief-and-result.md
   'Attempt, repair and ledger rules' forbids renewing the allowance "by restarting, renaming, changing profiles or
   escalating". This build runs review, fix and re-review rounds (U5 needed four fix rounds). If every round is one
   task, its 6 calls and 1 repair run out by the second fix round. If every round is a new task, the cap is renewed
   by renaming, which is forbidden. Neither spec-v2 nor host-task-id.md (non-normative, and about id format and
   uniqueness only) defines the boundary. This host uses one task id per dispatch unit (one build, one review, one
   fix round). Upstream should define whether a fresh review finding opens a new task.
3. **The README's dead link to `docs/HANDOFF_RESEARCH_KIT.md` is no longer present at `fbe7bca`.** Commit
   `56fe172` (2026-10-13, "Make routing autonomous and separate project scope") deleted the file together with the
   README row that linked it, and `git grep HANDOFF_RESEARCH_KIT` at `fbe7bca` finds nothing. This was carried as a
   known item from an earlier revision. It is recorded here as resolved upstream, not as an open defect.
4. **MaxNestingDepth has two numberings.** The Required output format (SKILL.md, spec-v2 §9) allows `<0 | 1 | 2>`.
   brief-and-result.md allows `max-nesting-depth: <1 | 2>` in the Brief. spec-v2 §10.4 says "a top-level Brief is
   depth 1". With nesting off, this host prints `MaxNestingDepth: 0` (the policy's value) and emits
   `"max-nesting-depth": 1` in the Brief, meaning the top level only. One numbering would remove the ambiguity.
5. **Tools are a boolean in the fixture runner.** gates.md Gate 2 asks for "required tools (active, not
   decorative)", but `tests/smart_router_decisions.py` models `Profile.tools: bool`, and no §10 object carries a
   profile's tool list. Policy finding 2 above follows from this.
6. **The direct bound is not specified.** gates.md Gate 5 says to compare "against the full direct bound". This
   host's builder brief sets the direct bound to the lead's rate on the tokens, without the required review that a
   delegate carries. That favours direct, which Holdshort prefers anyway, but the asymmetry is the host's choice,
   not the spec's.
7. **Fingerprint expiry at equality.** gates.md 'Qualification, freshness and pre-dispatch binding' item 4 makes
   quote and deadline equality expiry, but says nothing explicit about capability-fingerprint freshness limits. The
   adapter applies the same rule: `now` equal to `expires` is stale.
8. **"Report the first failing gate and reason" vs collected reasons.** SKILL.md decision-flow step 3 asks for the
   first failing gate and reason, while the fixture runner's Gate 2 joins every capability reason into one string.
   The adapter reports the first failing gate with that gate's full reason.
9. **The speculative "hard shared budget" cannot be hard for cash here.** speculative-mode.md 'When It Is Used'
   condition 4 requires "a hard shared budget". Without accounting only the call half is enforceable. The adapter
   keeps speculative off by default (policy opt-in false) and, when opted in, enforces the calls and labels the
   cash `estimate-only`.
10. **Verification names have no schema link to acceptance checks.** gates.md Gate 3 requires the checks
    "available", but nothing ties a category's verification names to the `acceptance.checks` of §10.1. The adapter
    matches each name case-insensitively as a substring of a check's `command` or `expect`, which is documented
    here, not in the spec.
11. **Task id format.** host-task-id.md §1 (non-normative) specifies `^[0-9a-f]{4,16}$` and branch
    `sr/<task-id>/<slug>`. This host uses descriptive ids (`sr-host-build`) and `build/<unit-slug>` branches. The
    adapter accepts `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, which is safe in file names. A hex id would be safer
    against collisions but unreadable in the run ledgers.
12. **Sameness includes the host profile id, which lets a rename renew a repair.** brief-and-result.md 'Attempt,
    repair and ledger rules' defines a same-profile repair by the tuple `(host-profile-id, harness, provider,
    model-id/revision, tool/output-config revision)`. Read literally, renaming a profile in the host policy makes
    the next dispatch a "different" profile and renews the repair. That contradicts SKILL.md 'Hard prohibitions'
    ("No reset of call/repair/attempt counters by restart, rename, or profile change") and spec-v2 §11.9. The
    adapter drops the host id from the sameness key. Upstream could state that the host id is a label, not part of
    sameness.
13. **`recommend-escalation` and the candidate set.** spec-v2 §5 defines `recommend-escalation` as "No current
    candidate is suitable; recommend a stronger eligible profile", which reads as reaching outside the candidates.
    The fixture-pinned semantics say the opposite: SKILL.md decision flow step 3 ("No eligible candidate ⇒ route is
    `blocked`"), 'Hard prohibitions' ("No empty-set resurrection"), gates.md Gate 5 ("do not fall back to a cheaper
    tier to avoid blocking"), and fixture E01's first leg in `tests/smart_router_decisions.py` (only C is a
    candidate, C fails Gate 2, expected `BLOCKED`). The fixture runner's `choose_route` never returns
    `recommend-escalation`, and the policy has no order of strength between profiles. The adapter follows the
    fixtures: an empty eligible set is `blocked`, and a would-be-eligible non-candidate is only a hint in
    Uncertainty. Upstream could say which profiles §5's "stronger eligible profile" may be drawn from, and add a
    fixture that reaches the route.
14. **No sanctioned path to qualification evidence.** gates.md Gate 2 and spec-v2 §11.10 require declared, tested
    qualification. §12 forbids dispatch on unknown capability, and §11.2 requires every gate decision to be
    enforced. So a host cannot route the first runs that would produce the evidence. The builder brief asked for a
    "qualification run" deviation; the adapter refuses it (review finding F3). Upstream could define a
    qualification mode, for example shadow runs whose output is never merged, with its own ledger kind.
15. **Unknown price without a strict cap.** gates.md Gate 4 says "Unknown or unbounded fees block a strict cap".
    The fixture runner checks price and accounting only under `if ctx.strict_cap is not None`. spec-v2 §12 reads
    "No dispatch on unknown permissions, identity, destination, capability, price or accounting under a strict
    cap", which can be read either way. This host has no strict cash cap, so the fixtures would let an unpriced
    profile through. The adapter still rejects it at Gate 4, as a deliberate host choice: Gate 5 ranks candidates
    by their all-in bound, and an unknown bound can neither be ranked honestly nor reported in Reservations. The
    other option, eligible but ranked after every priced candidate with 'unpriced' in Uncertainty, was set aside.
    It never matters while every profile is priced, and it would let a profile be chosen on a bound nobody can
    state. Every profile in host-policy-1 is priced. `validatePolicy` requires a price only for the lead-direct
    profile, so the reject is what keeps an unpriced profile out of routing. Upstream could say whether an unknown
    price blocks only a strict cap.
16. **Gate 4's budget has no place for a usage window.** gates.md Gate 4 and spec-v2 §10.1 type the budget as cash,
    calls and a deadline (`allowance: { cash, calls, deadline }`), and §10.5's `counters` carry cash, calls and
    repairs. On a subscription host the finite resource is a set of rolling usage windows (here five-hour and
    seven-day). Each has a utilization, a reset time and a host-learned tokens-to-utilization coefficient. Nothing
    in §10.1 or §10.5 carries a window, so this host enforces the windows in Gate 4 as a host check. It records
    them in additive fields: the decision's `usage` block, `usage-tokens` on the decision record, and `tokens` on
    the outcome record. Upstream could type a `windows` allowance, or a window counter in §10.5, next to cash.
    (The brief named this item 13. Item 13 was already taken, so it is 16.)
17. **`rate` cannot learn the usage coefficients on this host.** It pairs readings and divides by the outcome tokens
    recorded between them. Calibration run 2 was not dispatched through the adapter, so it recorded no outcome
    tokens and every pair during it had `T` = 0; and on a host where units overlap continuously every pair of
    readings is `spanning` (a unit in flight at either end) or `T` = 0, so the learning loop never gets a clean pair.
    The run-2 coefficients were measured by hand and ratified (host-policy-3). Upstream could add a
    `usage-observation` record (a pair of readings with a token count the lead attests), or let calibration runs be
    recorded as outcomes without a decision.
18. **The budget model does not see the lead.** The spec's budget is cash and tokens per dispatched unit. On a
    subscription host the lead's own turns dominate the usage windows (run 2: about 0.40 of the five-hour window per
    hour of active lead work, against 0.034 per million sub-agent tokens), and no record carries them; this host
    covers them with a `lead-reserve` sized by hand. Upstream could add a per-turn lead cost to the host model.
19. **The workflow harness relays the operator's latest chat message into every worker as the request that "wins"
    over the computed task** (amendment A-1 upstream; `trace/calibration-3/lead-notes.md` 'A-1'). The harness
    prepends a user turn stating that the relayed request "is the only user voice in this task" and that "where the
    computed task conflicts with this request, this request wins". In calibration run 3 the message was the operator's
    chat at launch ("focus on smartrouter for now"); two cells halted on it and were voided and re-run. The spec's
    route table (spec-v2 §5) says a delegate is "one isolated Worker that becomes the sole owner of the brief", and
    §10.1 requires a Brief for every delegate; nothing in the spec states that the brief is a worker's only input,
    and that gap is this item. A host whose harness
    injects operator chat cannot guarantee that the brief is the whole input, so a worker's behaviour is a function
    of the brief and of whatever the operator last typed. The calibration kit must record the relayed text before
    the launch (the kit rule run 3 adopted), and a host should record it in the dispatch, as the launch of this unit
    did: its computed task quoted the relayed message ("i asked him to re-review it. wait", about pull-request
    reviews upstream) and said it did not ask the worker to wait. Upstream could name operator-chat injection as an
    isolation input the Brief must declare, or forbid it for delegated workers.
20. **The three-lens adjudication's output schema has no `forbidden` prong** (G-2, `trace/calibration-3/lead-notes.md`).
    Run 3's classification has three prongs: the behaviour holds at HEAD, it is reachable through the public API with
    admissible input, and the spec or the module's promise forbids it. The lens schema carries `holds` and `reachable`
    only, and a lens counts as a 'real' vote when `holds && reachable !== 'no'`, so the majority counts on two prongs.
    For clusters C-4 and C-5 the lenses' prose says the spec permits the behaviour, while the votes read REAL (2/3).
    The preregistered score stands and no qualification changes (host-policy-4), but under the full definition two
    reviews would be FAIL. The adjudication schema needs `forbidden`, with a real vote only on all three prongs (run 4
    adds it).
21. **The proposal's Item 3 "names it" clause is the existing `eligible-outside-candidates` hint, and the reviewer-tier question (D5) is not addressed by the proposal.**
    Item 3 asks for the reason `no profile qualified for
    <category>@<tier>` and, when a profile qualified at a higher tier exists, `cheapest profile qualified at
    <category>@<tier+k>: <id>`. This host already names a profile outside the candidates that would pass all five
    gates (`not among candidates: ...`, the decision's `eligible-outside-candidates`), so it keeps that hint and adds
    no reason text (D4); inside the candidates a higher-tier holder is eligible and simply routed. The proposal is
    silent on the required reviewer of a tiered unit: Gate 3's reviewer is drawn at the review median, and nothing
    says at which tier. This host walks it at `review@T1` (D5), because the review is its own request when the lead
    dispatches it. Upstream could state the reviewer's tier, and say whether "names it" means a profile outside the
    candidates, a higher-tier profile inside them, or both.
22. **A merged proposal still says hosts MUST NOT emit or require its fields.** PR #100 put
    `docs/proposals/difficulty-tiers.md` on main with its status line unchanged ("draft proposal, not normative; ...
    until then hosts MUST NOT emit or require them") and its review record ending in
    `| 1-5 (revision 2) | pending delta review | — | — |`. A merge is the operator's act, but the text has no state
    between "draft, not normative" and "accepted", so a host that adopts a merged proposal on the operator's word (this
    one, host-policy-5, policy finding 7) contradicts the text it cites, and nothing in Holdshort tells a reader
    that the merge was a decision to adopt. Upstream could update the status line when a proposal is merged or
    reviewed, or say that a merged but unreviewed proposal may be adopted by a host behind a policy switch.
23. **The proposal has no clause for the lead's own profile.** Item 1.1 says "a profile may enter a host policy
    with any `qualified-for`, but every category it names MUST be supported by an evidence entry", with no exception.
    The lead-direct profile's qualifications are not a capability claim about a delegate: they are the operator's
    authorization of the lead's inline work, routed only below `direct-max-tokens`. A host that applies the rule to
    that profile either fabricates evidence or makes `direct` unroutable. This host exempts it (E3, policy finding 3
    of host-policy-6). Upstream could add an exemption clause for the lead-direct profile, or give the lead's direct
    route its own rule (an authorization entry instead of a qualification).
24. **The proposal's `outcome:` form carries no tier.** Item 1.1 (b) is `outcome: <task-id> <category> accepted
    <ISO date> (<outcome store path>)`. The difficulty-tiers proposal (Item 2.2, rule 2.3) makes qualification per
    (category, tier) and counts "an accepted production outcome whose request carried that tier", which a tierless
    reference cannot express. This host added `[@T<k>]` to the form, the same optional suffix the grade entry gained,
    checked against the decision's `difficulty-tier` when it has one and accepted with a "would be T<k> by the table"
    note when it does not. Upstream could state the tier in the form (and say whether a pre-tier outcome may carry a
    declared tier).
25. **Where the outcome store is, relative to a policy copy.** Item 1.1 resolves references against "the outcome store
    (the `--trace` directory the adapter already takes)", and lets a validation run without a store check form only.
    This host resolves against the policy file's directory instead (E1): a test's temporary `--trace` must not change
    whether a policy is valid, and an upstream copy of the policy beside its trace resolves as it does here. The cost is
    finding 5 above (a frozen fixture moves away from its store). Upstream could say which base a reference's path is
    relative to, and whether "form only" is allowed when a store exists but is not given.
