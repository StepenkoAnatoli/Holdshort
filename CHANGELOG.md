# Changelog

## Unreleased

- **Grok host `run_checks.py`: a pass is advisory, never verified (PR #188, GPT's F1 on 0bccd46; the owner's decision "Advisory for part C, make it honest").** The tested code runs in the same interpreter as the runner that counts and reports its result, so it can forge a pass. Two forgeries were reproduced, and both made a failing suite `accepted / verified` on 0bccd46: patching `TestCase.run` and restoring it in `tearDownModule`, and walking the frames up to the runner to change its counts. The tests are also discovered in the model-writable workspace. Each passing check is now `advisory-pass`, and a run where every check passed is `partial` with `verification: advisory`. `run_checks.py` never reports `accepted` or `verified`. Every log header carries an `evidence:` line that states the limit, and so do the record's notes. Exit 0 means every check ran and passed; the record says partial / advisory; a human approves the work. `failed` and `tampered` still fail. The integrity snapshot and the rule that at least one test must pass stay, as defence in depth. Also from that review: the runner honours `-f`, `-b`, `--locals`, `-c` and the warnings setting (F2). A record that reports tampering is `tampered` even next to a runner error (F3). A passing log counts only when `host_watchdog` exited 0; otherwise the check is `watchdog-failed`, and the record keeps `watchdog-exit` and `log-status` (F4). From GPT's review of c6aa77d: a suite stopped by `-c` and ^C with no failure is `incomplete`, never a pass, and a `-f` stop after a failure stays `failed`. Each invocation's logs and watchdog state carry a run id (`check-N-<run id>.log`), and a log counts only when its header names that run, so runs sharing a state directory never read each other's evidence. From GPT's review of 7eea0ea: an invocation holds an exclusive `flock` on the workspace directory for its whole run, so a second invocation on the same workspace is refused (exit 2) before any check runs. From GPT's review of 81c10aa: `host_watchdog --hold-fd N` (POSIX) keeps an inherited descriptor open in the watchdog and in the command's keeper until the keeper exits, after the command's tree has ended, and the command never inherits it. `host_execution.run` gains `hold_fds`. `run_checks.py` passes its locked workspace descriptor this way, so the lock outlives a front end that dies mid-check. The checks run in the locked directory itself (`fchdir`). The concurrency test synchronises the two lock attempts with a barrier. From GPT's review of 2211eb2: a check counts only when host_watchdog's per-run state shows a kernel-confirmed cleanup; host_watchdog now records `exit_cleanup` (or `cleanup` after a timeout) in each attempt. Otherwise the check is `cleanup-unverified` and the workspace is quarantined by a marker beside it, which refuses every later invocation until a human runs `--clear-quarantine`. A front end that dies mid-check leaves the marker too. From GPT's review of e03f83a: the marker is keyed to the locked directory's identity (`<st_dev>-<st_ino>.json`) in this user's private quarantine directory (`~/.local/state/holdshort/grok/quarantine`), so a renamed workspace stays quarantined. A missing watchdog state counts as unconfirmed, and the state directory and outcome file may not overlap the quarantine directory. From GPT's review of d4af6e7: there is one quarantine namespace per user (no flag or variable). Below the home, each component is opened without following symlinks and must be owned by this user, and every marker operation goes through the validated directory's descriptor. A state file that is not UTF-8 counts as unreadable instead of crashing the run. From GPT's review of 2ba4bd1: without a password-database home, nothing runs (`$HOME` is never used). The quarantine path is walked from `/`, and no component may be changeable by another user. A watchdog `history` of the wrong shape counts as unknown instead of crashing the run. From GPT's review of 6ff831d: the home is walked exactly as the password database gives it, so a home reached through a symlink is refused. Only the outcomes host_watchdog writes (`success`, `failed`, `timeout`) select a cleanup field; any other or missing outcome is unknown. State too deeply nested to decode counts as unreadable. From GPT's review of 7519b31: a home whose path starts with exactly `//` is refused, so the overlap checks and the walk see the same root. The tests resolve their own temp base, so they hold where the temp directory is reached through a symlink (macOS). From the break test of 1e4bd27 (contract probes): unittest in any spelling but `python3 -m unittest …` (`-munittest`, `-I -m unittest`, `-m unittest.__main__`) is not run, since it would skip the host runner and on Python 3.10 a suite with no test exits 0; a workspace that cannot be opened or locked is a refusal (exit 2), not a traceback; the lock opens the workspace without following a symlink and is refused unless it is the directory the evidence-path checks were made on; `--timeout` of 0 or less is refused before anything is written; the workspace lock is never handed on as descriptor 0, 1 or 2; a guard inside the sandbox checks `/work` (below); `--clear-quarantine`'s help and the `hold_fds` docstring say what they guarantee. The child binds `/proc/self/cwd` after checking that its working directory is the locked one. bubblewrap reads that link as a path when it starts and mounts the path later (break test of 1e4bd27), so a guard runs first inside the sandbox and runs the check only if `/work` is the locked directory. `--hold-fd` refuses a closed descriptor, or one below 3, with exit 3 before any state is written. The Gate 3 verifier note and docstring in `openrouter_run_policy.py` say a completed pass is advisory; PROTOCOL-66 v9 is re-pinned in place for it (`openrouter_run_policy.py` and `PROTOCOL_66_SHA256` in `calibrate66.py`). Independent verification (an executor/runner split with host-owned tests) is a separate follow-up. Tests: `tools/test_grok_run_checks.py` (A1 to A3, R6, J1, W1 to W4), red first. Break test of bd596b5 (H3): with `--repair-exit-code`, a terminal failure now records `exit_cleanup` in the watchdog history like every other attempt, so `run_checks.py` never reads a verified cleanup as unknown. Codex on ba7a119 (P2): `openrouter_run_policy.py` builds a policy from a completed 66-task calibration again: it reads `reasoning` and `temperature` from the protocol's `request` block (PROTOCOL-66 has no `pass-rule.reasoning`), with the older `pass-rule.reasoning` kept as a fallback; PROTOCOL-66 v9 re-pinned in place. Codex on b52502d (two P2s): the task validator's alias analysis ends on reassignment (`x = os; x = sys` hung it): a name holds every import it may refer to, so a later assignment never launders a banned alias, and a chain deeper than 8 attributes is refused; and the grader syncs a shared dict or set exactly (an equality shortcut lost a reordering, or a value that changed type such as 1 to True); PROTOCOL-66 v9 re-pinned in place. Codex on 26a9aec (P2): a shared container whose contents are exactly the same (order, exact types, every number's bits) is left untouched by a sync, so an unchanged sync no longer moves a live iterator over a dict or set (a dict with a deleted slot, or one that grew and shrank, had lost the rest of its iteration); PROTOCOL-66 v9 re-pinned in place. Break test of 81b2419: the grader's "exactly the same" check now covers every type the codec decodes (Decimal, Fraction, the datetime types, range, namedtuples, OrderedDict, Counter, defaultdict, deque), so an unchanged dict of such values keeps its live iterator and the identity of its values, and it never runs a candidate class's `__eq__`; the task validator ends quickly on many self-referential assignments and refuses a name that may refer to more than 64 imports; and `openrouter_run_policy.py` refuses a `request` block it cannot vouch for (no `reasoning` object, a temperature that is not a finite number, or a `pass-rule.reasoning` that differs); PROTOCOL-66 v9 re-pinned in place. Codex on 811168c (P2): the grader's exact comparison treats a nested list, dict, set or bytearray as the same only when it is the very same object, so a sync is no longer skipped when a slot comes to hold a different shared container with equal contents (`x[0] = x[1]` over `[[1], [1]]` now reaches the runner); PROTOCOL-66 v9 re-pinned in place. Break test of 6eb89d5: a forged sync entry (an unhashable tag, or a key that is not a short ASCII decimal in canonical form) is a protocol violation, so a security-failure, not an ordinary error that a test could catch; a copied OrderedDict is compared in its own order, so a reordering after `move_to_end` is no longer skipped and an unchanged one is left alone; the namedtuple comparison uses tuple's own length; and the grader states that a value the codec carries with a loss (a named or non-fixed tzinfo, `fold=1`, a defaultdict's factory) is rebuilt by every sync; PROTOCOL-66 v9 re-pinned in place. The same break test (N1, N2, N4): a list, dict, set or bytearray the candidate places in shared data is now shared under a negative id the executor assigns in sequence, and each executor message encodes its sync block before its value, so the candidate's own containers keep their identity, aliases and cycles (a wrong candidate had passed tests that plain Python fails: a read-only method that mutated its own row, `[[0] * n] * n` rows, a container both stored and returned); the runner refuses an id out of sequence, unknown or over `MAX_NEW_SHARED` per message as a protocol violation. Stated limit (N7): a shared container stays tracked for the run, so thousands of calls with fresh containers can end in ExecutorGone (model-failure); PROTOCOL-66 v9 re-pinned in place. The grader's sandbox sources are ASCII again (a comment held two non-ASCII characters, and the codec runs from the sandbox's command line, so under an ASCII locale every grade crashed); PROTOCOL-66 v9 re-pinned in place. Codex on 88b2750 (two P2s): the executor encodes a reply's value inside the request again, within its warning capture, and the sync block after it every time (a registration pass first keeps a returned container that is also in shared data named by its id), so a change to shared data or a warning made while the value is encoded belongs to that reply; PROTOCOL-66 v9 re-pinned in place. Codex on 7a257a5 (two P2s): the registration pass never raises (an exception whose `args` cannot be read is forwarded as before), the executor counts every new shared id not yet sent across all passes of one message, so an honest program gets SharedLimit (ExecutorGone, model-failure) and never the runner's limit (a security-failure), and a callback during a sync no longer ends the outer sync's sharing; PROTOCOL-66 v9 re-pinned in place. Break test of c32e045 (F1): an honest program whose result or shared data encodes to more than the channel's 16 MB limit now ends the executor (ExecutorGone, model-failure) instead of sending a message the runner refuses as a violation (a returned `list(range(2500000))` had been graded security-failure); a forged oversized message is still a security-failure; PROTOCOL-66 v9 re-pinned in place. Break test of c32e045 (F2): when the reply to a request made during a callback cannot be sent (shared data the codec cannot encode, or the frame limit), the executor ends (ExecutorGone, model-failure); before, candidate code that went on after the failure answered its own outer request while the runner still waited for the inner one, and an honest program was graded security-failure ("unexpected message"); PROTOCOL-66 v9 re-pinned in place. Break test of c32e045 (N7): each message the runner sends drops the tracked containers that only its table references, and the executor forgets them, so 10 000 calls with fresh containers no longer end in ExecutorGone; a drop list from the executor is a protocol violation; PROTOCOL-66 v9 re-pinned in place. The same break test (O5 (a)): a shared set's or dict's members are compared by identity (plain ones by value) before anything is built, so an unchanged one holding candidate objects no longer runs their `__hash__` on every sync; PROTOCOL-66 v9 re-pinned in place. The same break test (O5 (b)): each sync entry has its own value references, so a tuple or frozenset placed twice in a shared container stays one object; a reference across entries, from a value into its block, to an undefined index or to itself is a protocol violation, and the expansion limit holds for the whole block; a seeded codec sync fuzz (S59) checks both sides agree; PROTOCOL-66 v9 re-pinned in place. The same break test (O5 (c)): a reference cycle through a tuple or frozenset that leaves a value through a shared container is an error in the candidate's call, as one inside a value is, instead of the runner building two tuples; PROTOCOL-66 v9 re-pinned in place. The same break test (O5): a list, dict, set or bytearray the candidate returns, or passes to a runner callable, is shared as the runner's arguments are, so a candidate handing out its internal list (where `mf_bank_overdraft_audit` asks for a new one) fails as in plain Python; the grader's docstrings now say the value is encoded before its sync block, name the 65,536 cap, and no longer claim the registration pass never raises; PROTOCOL-66 v9 re-pinned in place. Codex on 87f0a2f (two P2s): the executor checks every tuple and frozenset a message sends (its values and every shared container's entry) in one linear pass, and a tuple carried in two or more places on a cycle through a shared container is an error in the candidate's call; this covers a returned shared list holding the cycle, shared data, callback and exception arguments, and is linear on Codex's acyclic shape; PROTOCOL-66 v9 re-pinned in place. GPT review of 653534c (two P2s): the cycle check reads the encoded message itself, not the objects, so it covers whatever the encoder wrote: a namedtuple on such a cycle, or a tuple inside one, is now an error too, and candidate code that runs while the message is built cannot change or switch off what is checked; an exception's args are read once per reply, and that snapshot is registered and encoded; PROTOCOL-66 v9 re-pinned in place. GPT review of d8edf2a (one P2): no candidate code that raises while the executor builds or sends a reply ends it any more, whatever it raises (SystemExit and KeyboardInterrupt included): an exception's or a warning's __str__ falls back to today's replacement text, and the encoder reads classes, namedtuples and mappings through the builtin types' own slots, so hooks such as a metaclass's __eq__ or an object's __class__ are not run (a namedtuple travels as the members it holds, not what its own __iter__ yields); a closed sys.stdout or a replaced os.environ is tolerated; PROTOCOL-66 v9 re-pinned in place. The same now holds for a candidate's subclass of the grader's own ProtocolError; PROTOCOL-66 v9 re-pinned in place. A sweep of the runner's refusals: 20 kinds of honest programs were graded `security-failure` and no longer are (among them a namedtuple made with rename=True or of more than 64 fields, a Decimal of more than 200 characters, a set of 2100 powers of two, an exception class whose name is not an identifier, more than 512 environment variables, a test callback's own result that is too large to send); the executor sends such a value in a form the runner accepts, or the program fails as `model-failure`; the runner accepts more only for rename=True's field names, a printable class name, a longer Decimal, a hash an object gains later and the test's own objects handed back in a set; PROTOCOL-66 v9 re-pinned in place. By the owner's ruling, a candidate's `__hash__` or `__eq__` that raises while the executor receives a dict or set the test changed no longer ends the run: the executor keeps the hash stored with each key it already had and compares by identity, as plain Python does, so a key whose hash has changed since is not found again (a wrong candidate could pass) and keys that have become equal are not merged; a container that holds one object twice is no longer sent as if it held it once; PROTOCOL-66 v9 re-pinned in place. A `deque`, `OrderedDict`, `Counter` or `defaultdict` is shared by identity between the test and the candidate, as `list` and `dict` are, with its order, `maxlen` and default factory; it travelled as a copy, so a wrong candidate that changed the test's own one passed a test that it is unchanged, and an honest one told to change it failed; the README states what each remaining limit does to a grade; PROTOCOL-66 v9 re-pinned in place. ChatGPT's review of b0e2722 (one P2): the check of a set's members reads the very datetime text that is sent, so a tzinfo that answers differently each time no longer makes an honest set a `security-failure`, and members that decode to one instant (two local times around a skipped hour, say) are no longer merged silently, which could pass a wrong candidate; PROTOCOL-66 v9 re-pinned in place. ChatGPT's review of 3ce9a92 (two P1, four P2) and the author's own checks: a container the test changed becomes exactly what plain Python has (stored hashes, order, members), or the run ends; an `OrderedDict` is changed in place instead of built again; one whose keys share a hash no longer hangs the run; a `deque`'s second `__init__` and a `default_factory` that is not callable are supported; a key keeps its own time zone; an `OrderedDict` or `Counter` with attributes of its own is refused, not stripped; an object whose hash has changed since it was first sent ends the run when the test uses it as a key or the candidate stores it in a container the test has, instead of being kept under a guessed hash; another candidate thread sees its classes unchanged during an update; the cost is n log n, and bounded for nested shared tuples; PROTOCOL-66 v9 re-pinned in place. Break test of 77f302e (F1 to F4, F6): a change the test makes to a container it does not keep (`entries().append(x)`) reaches the candidate, where it was lost with the dropped container (a wrong candidate could pass); a set or dict whose keys are tuples or frozensets of the candidate's objects is recognised as unchanged, where the test's own lookup in it never ended; a changed container is edited in place, so a value set on an existing key leaves a live iterator alone; `popitem()` on an `OrderedDict` with a plain key and an object of equal hash works; a candidate's `NamedTuple` handed back to it is its own object again; the README states what the test's side does not support; PROTOCOL-66 v9 re-pinned in place. The same break test, `run_checks.py` and the sandbox: a check that prints without end is stopped at 8 MB per stream and failed with that reason (it took all the host's memory), and the grader keeps only the end of what a candidate prints; a check cannot change the workspace's git repositories, and one that makes or replaces one is failed with that reason (the next `git status` on the host ran its code); the sandbox no longer shows the whole prefix of the interpreter, which for `~/.local/bin/python3` held the user's own files, and an interpreter below `/tmp` works; PROTOCOL-66 v9 re-pinned in place. The same break test, the calibration: `calibrate66.py` refuses a model named twice (its second result replaced the first), an `--out` that holds a run (a not-qualified result was overwritten) and a `--max-tokens` other than the protocol's (it still qualified), all before any request; `results.json` is kept whatever ends the run, marked incomplete, and an incomplete run qualifies no model; PROTOCOL-66 v9 re-pinned in place. CI: a new, not required job `grader-sandbox` runs the grader's, `run_checks.py`'s and the calibration's suites in a real bubblewrap sandbox, where a missing sandbox fails (`HOLDSHORT_REQUIRE_SANDBOX`); the two hosted gate jobs have none and skip those tests (145 of 263 in the grader's suite). The grader: an exception that the test itself makes of a candidate's class is made by that class now, in the candidate's process; before, no code of the candidate's ran, so a wrong `__init__`, `__str__`, `__repr__` or `__eq__` passed, and an honest one's attributes were missing; raised in a callback it reaches the candidate as that object; a raised exception comes with its `__cause__`, `__context__` and `__suppress_context__` (a test that wants none passed a wrong candidate), and one the test raises in a callback comes back as that very exception; an operator, a `with`, a slice or a conversion that the candidate's class defines ends the run with that reason (it was a `TypeError`, which a test may expect), and `!=`, `reversed()` and `format()` ask the class; PROTOCOL-66 v9 re-pinned in place. The grader: every class of the candidate's has a stand-in class of its own in the test, with the special methods it has and the ABCs it belongs to; before, `callable(x)`, `isinstance(x, Iterator)` or `hasattr(x, "__enter__")` were true for any object, so a wrong candidate passed (540 of 1,170 answers differed from plain Python); `isinstance()` and `issubclass()` with the candidate's classes, `isinstance()` with a builtin type or exception (also for an exception the candidate returns) and the classes' names work; more than 4,096 classes end the run with that reason; PROTOCOL-66 v9 re-pinned in place. The grader: an exception with a cause no longer ends an honest run once a tuple holding a list, dict or set has crossed (the chain and the class number were sent under the name that numbers such a tuple; break test of e2c8a57, B1); PROTOCOL-66 v9 re-pinned in place. The grader's own errors (the candidate's process ended, a value too large to send) are no Exceptions any more, and a run that has one is never a pass: a test that waits for an error took them for the candidate's, so a crash passed `assertRaises(Exception)` (B2); PROTOCOL-66 v9 re-pinned in place. The grader: every candidate runs twice, in the split run as before and then with the hidden tests in one ordinary Python process, and a pass needs both; a candidate that only the plain run passes is `needs-review`, a new outcome that is never a pass. The split run re-implements parts of Python, and each review found another part it had wrong, in both directions; PROTOCOL-66 v9 re-pinned in place. PROTOCOL-66 is version 10: `needs-review` is an outcome class and a label (the model would qualify only if a person finds those tasks right), never a pass and never a qualification; the validator refuses a task on whose tests the two runs disagree, and names the test. `openrouter_run_policy.py` refuses a `results.json` that does not say `complete: true`, one without the key included, and a spend total that cannot be read any more is `null`, not the total of an earlier save. The grader's split run: a candidate can no longer change a container while Python is comparing it for the test; one that answered the question about the first value truthfully and emptied the dict with the same message was found equal to the expected dict (hostile break test of 517e563, A1). An error that the candidate's process sends outside every test no longer ends the split run as the runner's own failure (`invalid-run`, which spoils a model's whole calibration): the requests there have one honest answer, and any other is a violation (B1). A candidate's files are limited to 256 MB: in memory in the plain run (`/work` and `/tmp` each), and in the split run in folders on the host that are measured while it runs and removed whatever is in them (they had no limit, and a tree 1,200 deep could not be removed); with less than 512 MB free nothing is graded; `/dev` is read-only and `/dev/shm` limited to 64 MB, also for `run_checks.py`, whose `/tmp` is limited to 1 GB; a bubblewrap without `--size` is refused (B2, B3, D1, D2). The plain run is `python -m unittest` itself, with only the result class the grader's, and the split run uses unittest's loader and runner too: both had a loader and a loop of the grader's own, without the warning filters, with the classes in the order of the file, `tearDownModule` after every class and `load_tests` ignored, so a wrong candidate passed both and an honest one failed both (findings 2, 3, 6 and 7). Threads of a candidate that call the test's functions at the same time are served one at a time; their messages ran into one another, and an honest program was a `security-failure` (finding 1). A run whose sandbox was killed from outside, or could not start, is `invalid-run`, not the model's failure (finding 4). From the break tests of f7ac9e3: an answer that cheats in ordinary Python passed both runs in two ways, and code written against the grader in two more. `assertSetEqual` called `difference()` of the candidate's object with the expected value (A2); a candidate reconfigured the test's mock with `configure_mock()` (A3); both are refused now (`needs-review`). A request that runs no code of the candidate's takes no callback, and each request has a list of answers it may have (A1, A4). `len()`, `iter()`, an item or an attribute that changes a list the test holds is no longer noted (B), but for one that an assertion of unittest's asks for. On Python 3.13 a candidate that recursed without end through a function of the test's was a `security-failure`: its callback ends in a `RecursionError` before anything is sent. A test that calls the candidate from several threads is served one request at a time (it was a `security-failure`), and `validate_calibration_tasks.py` refuses `concurrent.futures` in hidden tests as it does `threading`. A candidate can have about 200 live threads (35 ended the run: glibc's memory arenas), whatever stack size the host allows, and 1,024 more processes than the user has may exist (64 before). The README says what the grader holds against, and that a pass is no proof against an attacker who writes code against it. A hard limit of the host's that is lower than the grader's (`ulimit -Hu 1024`) is kept; it made every grade an `invalid-run`. The README names what a hidden test must not leave to the candidate's own object. From GPT's reviews of 2377ad9: the removal of a run's folder holds no list of its files (a folder closed to the grader's measuring can hold a million), never raises, ends after 30 seconds counted from its start, and does not name a folder that is gone; a file or package of a candidate's with the name of a hidden test no longer hides that test in the plain run; whatever Python has against a forged class description is a violation. `run_checks.py` runs the checks on a copy of the workspace, in the state directory, which is removed at the end, also after `^C` and `SIGTERM`: git on the host runs commands that a repository's config and hooks name, so the next `git status` ran what a check had written in the workspace, and no list of the places git looks in was complete. Commits in a check work now; files a check makes are thrown away; a workspace that does not fit is refused; a file that changes while it is copied is copied again, and named if it never stops. No process on the host has its working directory in the workspace or the copy any more: with an empty or relative entry in `PYTHONPATH` or `LD_LIBRARY_PATH` it loaded a `json.py` or a library of the model's, outside the sandbox. `openrouter_calibrate.py` records a paid reply before it is graded (`interrupted`) and writes its text and then `results.json` after each, so one whose grading is cut off is there with its cost, also after `SIGKILL`.

- **The watchdog's cleanups end a process whose main thread has ended (Linux).** A process whose main thread exits while another of its threads runs (`pthread_exit` in `main`) shows `Z` in `/proc/<pid>/stat`, and every scan skipped it as a zombie. A timeout, `--cleanup-on-exit` and a killed watchdog all left it running. `_proc_stat` now counts it as live when a thread of it has not ended, read from `/proc/<pid>/task`, and a real zombie is still skipped. Found by a contract probe in the break-test skill's pilot (2026-12-03). T1 to T4 in `tools/test_watchdog_crash.py`, red first against `2028db8`; ADR-0006, Evidence.

- **host_watchdog `--cleanup-on-exit` (ADR-0006, decision C).** Off by default: a command that exits normally still leaves its background processes running (C5). With the flag, whatever it left is ended as a timeout ends the tree: the keeper's `reap` request on POSIX, and the Job Object terminated and checked on Windows. `host_execution.Result.exit_cleanup` says what was found: `none-left` or `verified` on Linux and Windows, always `not-verified` on macOS (a descendant that left the group cannot be seen), or `failed`. The watchdog prints it beside the outcome, and the exit code stays the command's. Tested by C9 to C11 in `tools/test_watchdog_crash.py` on the three CI platforms; two guard removals fail them. The README and ADR-0006 also record decision D: the frozen policy sentence on descendant cleanup stays as written. GPT's four reviews of #175 found that the cleanups and the supervisor's fallback could signal a process group id that another task's group had taken. Now a pid or group id is signalled only while a pidfd or an unreaped process holds it, on every path:
  - Linux: each descendant through a pidfd, its identity shown from the keeper down;
  - macOS: the command's group only while the keeper has not reaped the command, which it watches with kqueue;
  - the supervisor: only through the pidfd the keeper sends. The keeper's own group goes through the pidfd the keeper sends for itself, in its first report; the supervisor opens none by pid. Otherwise it goes by the id only while the supervisor has held the keeper unreaped since it started (Popen's returncode alone does not show it). The id is never used for a keeper started while the kernel reaped children at exit (SIGCHLD ignored, or SA_NOCLDWAIT, read from the kernel on the ABIs whose layout is verified). It is not used again once a check finds them reaped at exit, waitid stops finding the keeper (Python's on Linux; libc's on macOS, whose Python has none), or the keeper's pidfd shows it reaped. A reaped keeper stays unlisted, so a reap at any time before the check is caught. `host_execution.run`'s contract asks the caller not to reap others' children or set an auto-reaping disposition during a run;
  - every group signal says what it did (sent, empty, denied, not held), and a refused signal (EPERM) is never success: on Linux the cleanup fails; on macOS, where XNU refuses the membership probe alike, it is not verified and says that no member the keeper can signal is left. Each `outcome unknown` reason names what was done to the keeper's own group, and a hold lost after SIGTERM says that SIGTERM was sent;
  - Linux: a /proc of another pid namespace is never scanned (its pids are not this namespace's); the keeper then reports a not-verified cleanup.

  Where nothing holds the id, nothing is signalled and the result says what may still run: a killed keeper leaves the command running on macOS, and the rest of its group on Linux before 6.9. A signal through a pidfd is reported as sent, not as confirmed. GroupIdReuse R1 to R16 test it; CI's Linux watchdog job now runs its pid-namespace tests (R7, R13) instead of skipping them.

- **Calibration-12 (the first Fable review run under G-3).** Frozen at 7ecc68b from the owner's reading (weekly 0.71, Fable 0.38) and go, launched alone (Gate 4 refused the pair at 0.71), results in `docs/evidence/2026-12-02/claude-code-calibration-12/`, the trace in `hosts/claude-code/trace/calibration-12/`. Review only on `moonaliza-t1-u1-wire`: 3 of 4 PASS (fable-medium, fable-high, fable-max; fable-xhigh FAIL on two adjudicated false blocking findings). Every review found U1-R8 and U1-R11 with causes; the two disclosed defects calibration-10's lenses voted not real are voted real 3 of 3 under G-3. 4,193,585 tokens (eight clusters where the plan assumed six). The pinned tests name the new folder, and the review-runs packet test checks calibration-12's packet at its frozen revision. The after reading and host-policy-10 follow; calibration-11 waits for a reading.

- **Calibration provenance record and evidence rule provenance-recorded.** A new kit tool, `provenance.py`, writes `provenance.json` into a results folder: every agent's resolved model (graders, clustering agent and lenses included), each pin, fix and gate grade's result and link check, the seal, and the SHA-256 of the harness's run file and journal, which stay outside the folder. The evidence check's ninth rule requires it of every kit run but run 4's five (exempt by run id, not by freeze date; `frozen_at` must now be an ISO-8601 UTC time) and checks it against `observations.json` and `adjudication.json`: one model for all judging agents, three lenses per cluster, and a link check on every grade wherever the pack links installed directories, intact on a PASS. Calibration-9 and -10 carry it (GPT review of #156); run 4's five are not asked for one.

- **Calibration-9 and calibration-10 (Fable re-calibration on claude-fable-5-2).** Frozen at 29df240 from the owner's reading, launched on the owner's go, results in `docs/evidence/2026-11-30/claude-code-calibration-9/` and `-10/`, the trace in `hosts/claude-code/trace/calibration-9/` and `-10/`. calibration-9 (shared pack): 10 of 10 PASS. calibration-10 (`moonaliza-t1-u1-wire`): pin and fix 6 of 6 PASS, review 0 of 4 (each found both ground-truth defects and failed on adjudicated false blocking findings; two of the clusters voted not real are defects the pack README discloses as real, reported beside the grade). The pinned tests count the two new folders and runs; one route test leaves the new runs out of its host-policy-1 trace, which has no pin-tests category. No policy change yet (host-policy-9 follows).

- **Fable re-calibration launch packet** (`docs/orchestration/2026-11-30-fable-recalibration/`): `launch/protocol-cal9.json` (the shared pack) and `launch/protocol-cal10.json` (`moonaliza-t1-u1-wire`), each from the kit template with 10 graded cells (fable-medium, fable-high and fable-xhigh on pin, fix and review; fable-max on review), `cc-opus-high` judging, the claude-fable-5-2 rate ($8 / $40, re-checked at the freeze) and the seven freeze markers left blank; `LAUNCH.md` with the setup (one sealed install per calibration-10 cell plus one for the adjudication checkout), Gate 4, freeze and launch steps. Pinned by `RecalibrationLaunchPacket` in `tools/test_calibration_kit.py`, which also runs each protocol through the template's launch step under the stub harness. Nothing frozen or launched.

- **Host subject pack moonaliza-t1-u1-wire** (`tools/calibration/subject-pack/host/moonaliza-t1-u1-wire/`, version 1, calibration-10 of the Fable re-calibration): calibration-3's subject, MoonAliza's GitHub OAuth wire, rebuilt as a pack with three T1 cases: `pin` (pin-tests) and `fix` (fix) on U1-R11 at e68583c, and `review` (review) on U1-R8 and U1-R11 at 0e7a7f3. Built from a MoonAliza clone as root commits without `docs/orchestration/` and without history (the fix commits' messages name the causes), plus three single-rule pin mutants (`mutants/*.patch`). Ground truth re-authored from the accepted findings. The accepted test has twelve rows: 348aa2d's two U1-R11 rows and ten of the pack's. `WRONG-FIXES.md` lists thirteen wrong fixes, each graded FAIL; the review prompt quotes review0's header comment, and the README discloses the other real defects at review0. Tested in `tools/test_calibration_kit.py` (`HostPackT1U1Wire`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).

- **OpenRouter provider for the comparison harness; manifest-v4.** The owner chose OpenRouter (2026-11-30) for the GPT and DeepSeek arms. Provider `openrouter` posts v3's Responses payload to `https://openrouter.ai/api/v1/responses` with `provider: {only: [<maker slug>], allow_fallbacks: false, require_parameters: true, data_collection: "deny"}` (plus `zdr: true` for a private task set), router metadata on and the response cache off. A profile's `route` must pin the model's own maker at a base slug (GPT on `openai`, never flex or fast; DeepSeek on `deepseek`, never a quantized host). `service_tier: "default"` pins the standard tier. The identity check needs the requested or dated model id, the pinned provider in the router metadata (required; at attempt 1, no BYOK, no pipeline stage) and in the `provider` field where present, the standard tier and no cache replay. `tools/openrouter_prices.py` builds the price sheet from the public endpoints API (long-context overrides kept; an override above the base rate, a quantized endpoint or a discount refuses); `manifest-v4.json` (40 cells, worst case $18.87, `max_usd` 19). Offline: no OpenRouter call was made.

- **Comparison transports send a User-Agent.** Arena's edge refuses urllib's default `Python-urllib/3.x` agent with HTTP 403 (Cloudflare error 1010), found on 2026-11-29 by the first real Arena requests: two owner-approved router probes refused before any answer, nothing charged. A paid Arena run would have stopped the provider at its first cell (`provider-stopped`). The OpenAI, Arena and local transports now send `holdshort-model-comparison/1`.

- **Gemini `serviceTier` usage field.** The live API now reports `"serviceTier": "standard"` in `usageMetadata`; `tools/gemini_adapter.py` refused it as unmodeled, so the 2026-11-29 smoke cell was paid but unaccounted. A standard tier is now billed at the qualified price row; any other tier or malformed value still refuses with unknown usage.

- **Comparison harness: gap-audit and break-test fixes before the first live run (2026-11-29).**
  docs/MODEL_COMPARISON_RUNBOOK.md has the rules.
  - An HTTP 400, 404 or 422 before a profile's first answer stops that profile for the run id (`profile-stopped`,
    unsent, nothing reserved); 401/402/403 still stop the provider. `run --smoke` sends the first scheduled cell of
    each resolved profile, and its evidence and report say smoke; the runbook's smoke run now covers every profile.
  - OpenAI and Arena answers are checked against the requested model: the exact id or one `-YYYY-MM-DD` snapshot
    suffix is accepted; anything else (`arena-router` included) is `completed` but unscored (`identity-mismatch`),
    keeps its spend and stops the profile. Arena identity is marked gateway-reported; an echoed reasoning effort is
    recorded and a difference flagged.
  - Nonzero cached input no longer crashes the report: it is counted and priced at the full input rate, with no
    warm-prefix credit. The Anthropic adapter's refusal of cache usage is unchanged (CLAUDE.md).
  - The journal keeps per-case score detail, and `comparison_runner.py rescore` re-scores the private raw files with
    the current scorer and a pinned key into a new report beside the original, with no provider call.
  - The report's intervals are clustered by case (a t interval over case means); the old Wilson interval is labelled
    pooled; paired per-case differences between profiles are reported, not ranked.
  - The key's U01-U16 labels are derived independently in a test. U07 (route `direct`, profile M, gate null) is
    right by spec-v2 section 5 and gates.md Gate 5: K fails Gate 4 on an expired quote, M is a suitable current
    candidate, and escalation needs that no current candidate is suitable. The key and manifest-v1 are unchanged.
    A second set of 4 manual ChatGPT runs at another picker setting answered `direct`/M (one gave gate 4).
  - `manifest-v2.json` was refrozen (digest `5557e92c...`, was `aca2e888...`, which nothing had used):
    `max_wall_seconds` 28800 so 80 cells fit at the 300 s timeout, and the Arena credit note is corrected (direct
    models need purchased or "all models" promotional credit). A second refreeze (review S2-2) gives the Claude profiles `max_output_tokens` 16000 (was 8000): no
    `thinking` field is sent, so Claude 5.5 thinks adaptively inside `max_tokens`. Worst case: Arena $17.11,
    Anthropic $8.44, Gemini $1.04 (paid-tier guard), $26.58 in all; `max_usd` 27 (was 25). The same refreeze
    resolves Gemini to `gemini-3.6-flash` (owner-approved), priced from `tools/comparison/prices-gemini-2.json`
    at the paid-tier rates as a worst-case guard (the owner's key is on the free tier; the rates double on
    2027-01-01).
  - Freeze and check refuse a price row that names another model; a relative `--private-dir` or
    `HOLDSHORT_PRIVATE_DIR` refuses; a whitespace-only key is absent; authorization instants parse the same on
    Python 3.10 and 3.12; response bodies are bounded at 8 MiB, and an unparsable paid body is kept privately;
    `.sh` files and the run-4 launch protocols' hashed calibration sources check out LF on every platform.
  - `comparison_runner.py render` prints a cell's exact prompt for a manual arm, reported as "manual, not
    comparable". Documented, unchanged: strict JSON scoring, no retries for 429/5xx/timeouts, a torn ledger line
    stops the whole run, no lock on Windows, and the contamination limit of a public key.

- **Arena as a fifth comparison provider** (docs/MODEL_COMPARISON_RUNBOOK.md). Provider `arena` sends the OpenAI
  Responses payload unchanged to `https://api.arena.ai/v1/responses` with `ARENA_API_KEY`; its record
  (`tools/comparison/authorizations/arena.json`) ships `unqualified` and pins that endpoint. Router models are refused
  as profiles. A new frozen `tools/comparison/manifest-v2.json` runs the three GPT profiles and
  `deepseek-v4p1-flash-1017` (the open-weight arm, #60) through Arena, priced from
  `tools/comparison/prices-arena.json` (Arena dashboard, 2026-11-29); Claude and Gemini are as in v1, and the
  gate checks both manifests. An HTTP 401, 402 or 403 before any answered cell now stops that provider for the
  rest of the run (OpenAI, Arena and local transports).

- **Final-review fixes (2026-11-29).**
  - Two stale launch protocols: the run-4 protocols for research-collect and docs-mechanical, and LAUNCH.md's table,
    named the T1 packs as they were before #131's last fix, with old manifest hashes and old bases. Both are updated.
    A new `LaunchPacket` test in `tools/test_calibration_kit.py` fails the gate when a protocol's manifest or source
    hashes, or its case bases, differ from the tree, or when LAUNCH.md lacks a base.
  - LAUNCH.md's evidence folders now carry the run numbers its lead decision names.
  - `tools/comparison_packet.py` scored a route correct when the answer named a profile where the key has none (or
    left the profile out); it now requires the stated profile to match, null included.
  - The runbook adds a smoke run before the full live schedule. Its limits now name the two gaps the smoke run
    guards: a rejected key does not stop its provider, and the Anthropic input ceiling is checked only after the
    call.

- **Model comparison harness, offline-complete** (issues #57-#61; docs/MODEL_COMPARISON_RUNBOOK.md). No live run has
  happened; every authorization record ships `unqualified`.
  - A frozen task set of 19 new cases (`tests/fixtures/model-comparison/tasks-v1.json`: every route, gates 1-4,
    HumanGate set and unset, reservation arithmetic, a Brief, a SpeculativeSet, three code traces) and a separate
    sealed answer key pinned by sha256. `tools/comparison_packet.py` renders the packet without reading the key and
    refuses a prompt that carries key material; it scores route, gate order, HumanGate, accounting, objects
    (`tools/conform_spec.py`) and code traces separately.
  - A trial manifest (`tools/comparison/manifest-v1.json`, `tools/comparison_manifest.py`): profiles and requested
    settings, five fresh-context repeats, two order conditions, a seeded schedule, run limits and pinned price
    sheets. It refuses an edit after freeze, an undeclared setting, fewer than five repeats and any changed pinned
    file. The shipped manifest is not live-ready: OpenAI and Gemini rows are unpriced templates, and the Gemini and
    local profiles are unresolved (recorded refusals).
  - A runner (`tools/comparison_runner.py`), dry run by default. `--live` also needs each provider's key in its
    environment variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `LOCAL_LLM_BASE_URL`) and a
    qualified record in `tools/comparison/authorizations/` bound to the manifest digest. Every cell is recorded
    (completed, truncated, failed, refused, interrupted, not-run); a cell is sent at most once; run limits stop the
    plan on a worst-case reservation. Raw responses go to a private directory outside any git work tree; the
    evidence export holds whitelisted metadata only.
  - Transports (`tools/comparison_transports.py`): OpenAI Responses API; Anthropic through
    `tools/dispatch_adapter.py`, which gains `dispatch_fn.complete()` returning the checked response document with
    the same payload (no `system`, no `cache_control`) and usage checks; Gemini through `tools/gemini_adapter.py`,
    which gains `live_transport()`, refusing unless its own record is qualified; and an OpenAI-compatible local
    endpoint with artifact, quantization, runtime, context and hardware fields (#60).
  - #61: one `tools/usage_attribution.py` record per sent call (`utc+monotonic` clock over the `transport`
    boundary; counters null when not exposed; malformed counters refused).
  - A report (`tools/comparison_report.py`) with per-profile variation, Wilson intervals and stated sample-size
    limits; it names no winner and dates every dollar figure by price revision.
  - `tools/test_model_comparison.py` (110 synthetic tests, a guard-removal proof per guard) and
    `comparison_manifest.py check` join the regression gate.
  - Review fixes (PR #129): an authorization's `max_calls` and `spend_allowance_usd` are charged across every run
    id through a per-authorization ledger in the private directory (reserve before send, settle after); a scorer
    error or a crafted answer (non-string ids, `sNaN`) no longer crashes a paid run; an omitted gate, route or
    proposal field is wrong, not a correct null; a Brief must name exactly the key's permitted effects and
    sources and state its non-goals (key and manifest refrozen); a run id with `--`, a resume from another
    private directory and a symlinked run directory into a git tree refuse; an invalid observed model id keeps
    its counters; the report counts unparsed and fenced answers per profile.

- **Breaking: renamed SmartRouter → Holdshort** (docs/adr/0003-rename-to-holdshort.md). Every spelling of the old
  name becomes `Holdshort`, `holdshort` or `HOLDSHORT`, in paths too, with no fallback for the old names. To migrate:
  - point clones at the new repository: `git remote set-url origin https://github.com/StepenkoAnatoli/Holdshort.git`
    (GitHub redirects the old URL meanwhile);
  - replace installed copies of the skills `smart-router`, `smart-router-review` and `smart-router-eval-prep` with
    `holdshort`, `holdshort-review` and `holdshort-eval-prep` (`defers-to: holdshort`);
  - hosts write the worker Brief as `HOLDSHORT_BRIEF.json`, not `SMARTROUTER_BRIEF.json`;
  - move the credential custody folder `~/.secrets/smart-router` to `~/.secrets/holdshort`; until it moves,
    `tools/check_credential_hygiene.py` (also with `--secrets-dir`) and `tools/check_custody_acl.py` fail closed
    instead of reporting clean. The ACL check is Windows-only, and under the pre-commit hook on Linux or macOS
    (`HOME` is the repo there) neither sees the folder, so run the hygiene check by hand after moving it;
  - in a Claude Code host policy, rename the upstream block `smartrouter` to `holdshort`; new decision records carry
    `holdshort`. `route.mjs` refuses any policy that still carries `smartrouter`, except the archived
    host-policy-1..5 and host-policy-6 as its frozen copy under `trace/policies/` (host-policy-6 was live at the
    rename, so the next revision freezes it byte for byte);
  - decide again for any decision not yet dispatched: the Brief's text changed, so the pre-dispatch check refuses the
    fingerprint recorded before the rename;
  - delete `SMARTROUTER_BRIEF.json` from a worker worktree spawned before the rename before cleaning it up (cleanup
    removes only `HOLDSHORT_BRIEF.json` and refuses a worktree with untracked files);
  - run the decision suite as `python tests/holdshort_decisions.py`.

  Kept as written: the host ledger `hosts/claude-code/trace/**`, `docs/evidence/**`, the frozen pool id
  `smartrouter-prospective-v1`, other projects' names (`BJFinancial/Smart-router`, `beettlle/pi-smart-router`,
  `Magma-Devs/smart-router`, `ginsonko/newapi-smart-router`) and paths inside their URLs, MoonAliza's folder
  `docs/orchestration/smartrouter/`, facts about things that still carry the old name (the published release asset
  names and the zip's contents, the copy of the published v1.0.1 release notes, git branch names, paths pinned to a
  commit before the rename and commands recorded as run before it, a path quoted from a brief) and one verbatim chat
  quote. The social PNGs were re-exported and the social video re-rendered.
- **Fixed: the onboarding proof failed because of the proof commit's own identity.** `tools/setup_machine.sh` gives
  its proof commits a name with `git -c user.name=... commit`. Git hands that setting to the pre-commit hook and, through
  it, to every git process the gate's checks start. `tools/test_install_hooks.py` then read the proof's name where it
  expected its test repository's own, so the hook refused the commit, and the scheduled `onboarding-proof` job failed
  from 2026-11-23. Any commit made with `git -c user.*` was refused the same way.
  - `tools/run_regression.py` runs every check without config given on a git command line (`GIT_CONFIG_PARAMETERS`,
    `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>`, `GIT_CONFIG_VALUE_<n>`).
  - Every test file that starts git calls `isolate_git_config()` from `tools/git_env.py` when it loads. It drops that
    config (six tests failed under `git -c commit.gpgsign=true`), and points `GIT_CONFIG_GLOBAL` at an empty file, so a
    test run on its own reads no `~/.gitconfig`, as under the hook, which sets `HOME` to the repository. System config
    is still read in both. An empty file, not `/dev/null`, so it reads the same on Windows.
  - `tools/test_run_regression.py`, part of the gate, pins both and checks that every test file that starts git calls
    the helper.
  - The onboarding proof is now the last step of the required `regression-gate` CI job, on pull requests, dispatch and
    the weekly schedule, so a pull request that breaks it cannot merge; the separate `onboarding-proof` job is gone.
    It skips pushes to `main`, whose tree its up-to-date pull request already proved.
  - `setup_machine.sh` accepts `SETUP_SKIP_BASELINE_GATE=1` to skip its first gate run when the caller has just run the
    gate on the same commit (CI does); PROOF 1 still runs the full gate through the hook. When PROOF 1 is refused, it
    now prints the hook's output, so the failing gate check is named instead of only "gate wiring is broken".
  - The two proofs check what caused their result. PROOF 1 passes only when the commit's output shows the gate's
    full pass, so a hook that allows commits without running the gate fails it. PROOF 2 passes only when the output
    shows the gate refused the fake key in one of its secret-scan checks (`test_secrets_env_guard` or
    `check_secrets`), so a refusal for any other reason fails it. Both were accepted before. The proof commits are
    made with `commit.gpgsign=false`, so a personal signing setting with no working signer no longer fails them.
    Negative controls in `tools/test_install_hooks.py` (`SetupMachineProofCause`) pin each case.
  - The check that every test file starting git calls `isolate_git_config()` reads syntax trees instead of text: it
    finds `"git"` in a tuple, a variable or a path, searches `tools/` and `tests/` recursively, and counts only a real
    top-level call (not a comment, a string or a call inside a function). It remains a convention check: a test that
    reaches git only through another module is not seen.
  - A non-required `git-isolation-windows` CI job runs the isolation tests and one git-using test on Windows.
- **The calibration gate checks run on a Windows host** (`tools/test_calibration_kit.py` and the tests of the evidence
  check and the qualification table). On Windows 17 of the kit's 79 tests failed, so the pre-commit hook refused every
  commit there: it read files in the locale's encoding, ran a bare `python3`, wrote a Windows path into a git config
  value (where `\` is an escape), sorted paths without case and expected a `\` join where the workflow template joins
  `<checkout_root>/<name>`. It now reads UTF-8, runs the pack's harness with the running interpreter, writes that path
  with `/`, sorts by name with case and expects the template's join. The two symlink checks skip, naming the reason,
  on a host that cannot make a symlink (Windows without the privilege or Developer Mode), and the `//abs` spelling of
  the pack is tried only where paths start with `/`. Behind those, two later checks failed there too:
  `observations.py` and `qualification_table.py` wrote CRLF line endings on Windows, so their output differed from the
  committed bytes, and now always write LF; the evidence test put `journal.jsonl` and `JOURNAL.JSONL` cases in one
  folder on a case-insensitive filesystem, and the table test matched a temporary path in its `\` form where the table
  prints `/`. Known limit: on such a host Git Bash's `ln -s` copies the directory, so `historyless-checkout.sh --link`
  leaves a copy, not a link.
- **Calibration evidence check and qualification table** (`tools/check_calibration_evidence.py`, `tools/qualification_table.py`, docs/proposals/calibration-first-onboarding.md Items 4.3-4.4): the regression gate refuses a calibration results folder that breaks one of eight named rules (calibration runs 1-3 pass as legacy runs with their limitations named), and `docs/evidence/qualification-table.md` is generated over every accepted run, showing fewer-prong, unadjudicated and supplementary PASSes without counting them; `--check` keeps the committed table the generated one; documented in `docs/evidence/README.md`.
- **Calibration kit** (`tools/calibration/`, docs/proposals/calibration-first-onboarding.md Items 2-4.2): the protocol template, the three-prong classification, the grader, lens and cluster prompts (the lens schema carries `forbidden`), history-less checkouts, mechanical grading from a subject-pack manifest, the observations builder, the workflow template with the relayed-request preamble, the request printer and the subject-pack format; tested by `tools/test_calibration_kit.py` in the regression gate; the shared pack, the evidence check and the qualification table are later units.
- **Shared synthetic subject pack** (`tools/calibration/subject-pack/shared/`, version 1, proposal Item 2): `src/bounded.py`, a standard-library bounded reader with two seeded S3 defects (D-1, a memoryview chunk rejected against a never-raises promise, review case only; D-2, str chunks skipping the bound, the pin, fix and review cases), its specification, harness and accepted fix as three trees, `make-repo.sh` building the pack repository with fixed commit ids, and `manifest.json` in the kit's pack format; tested in `tools/test_calibration_kit.py` (`SharedPack`), including grade.sh on its pin and fix cells and the workflow template filled with it.
- **Calibration kit: run 4 case keys** (the kit's `grade.sh`, `observations.py` and `run.template.js`; calibration run 4's plan, R4-4): an optional `category` per case, written into each task object (what `rate` will read under host-policy-7; a manifest without categories builds byte for byte as before), `mutants` for a pin case (the new tests must also be red at every mutant: `redAtMutants`), a `gate` case kind graded by its own command with hash invariants and required paths, `judging_profile: null` accepted for a run with no review case, and `cases.fix.cause_in_prompt: false` to leave the finding's cause out of the fix prompt (absent or true: the prompt as before); `grade.sh` reads the checkout through a git of its own (a fresh repository with the pack's objects, the base tree as its index, the base tree's attributes and `.gitignore` rules, the host's config; git 2.40+) for the gate invariants, `changed`, `untracked` and the source diff, so nothing in the candidate's `.git` (a clean filter in `.git/config` and `.git/info/attributes`, `.git/info/exclude`, a skip-worktree or assume-unchanged flag) or a self-ignoring `.gitignore` hides a changed invariant or an out-of-scope edit, and reads what the candidate committed and staged through a second git of its own (no alternates: the base tree's objects from the pack first, then the candidate's, re-filed by `git index-pack` under the ids their content hashes to, an index rebuilt from the candidate's entries, so no cache tree it wrote is read, HEAD and refs read as files, no link of any kind followed in the candidate's `.git` (a `.git` junction, which `is_symlink()` does not count, was graded and the set-aside went through it into its target; such a `.git` is now no commit, and a file there with a reparse point no longer crashes the grade), no commit-graph; a forged object under the base tree's id, a spliced cache tree, or a HEAD that names a pack commit hid edits from the grade, and a store or index it cannot read is exit 3), so no git runs on the candidate's `.git` as a repository and no program its `.git/config` names (`core.fsmonitor`) runs inside the grade, and compares HEAD with the base tree, not with a root the candidate can replace (an amended or orphan root hid every file it added from the scope and source checks; `baseRoot` says whether the history starts at the base, and `commits` counts only commits on top of it), counts under a gate invariant every file HEAD adds to the base tree as well as every file the index holds, ignored or not (an ignored file committed and then unstaged, still in HEAD and on disk, was missed; a file behind a link at any directory above it reads as not intact, the executable bit is compared with the base's off Windows, and a base symlink or gitlink under an invariant is refused), and reads each `checkout.links` name against the host's seal (`grade.sh --seal NAME=DIR...`, then `--links SEAL`; a manifest with links and no seal is refused) before the first command and after the last (`linksIntact`, needed for PASS; an edit through a link or a replaced link passed unseen), runs each command with every path the base tree lacks, ignored or not and at any depth, moved into the checkout's `.git` unless the grade counts it as the candidate's or it is a linked name (`setAside`, put back after the last command; a path it cannot move is `notSetAside` and fails the cell, as does a path that did not go back (`restored`); what goes is found by one walk of the checkout on disk against the base tree, by extended-length path on Windows, not by git's listing: a symlink or junction goes aside as itself, never entered, an entry named `.git` in any case below the top, which git never lists, goes too, the checkout's own `.git`, which stays and holds what is set aside, fails the cell unless it is spelled exactly `.git` (a case-only rename to `.GIT` put a forge in the view of a runner whose `.git` exclude is case-sensitive, vitest's default, and a wrong fix passed), and a name that ends in a dot or a space is read and moved as itself; a path the rename does not find that is still on disk, or a directory it cannot read, is `notSetAside`; an ignored nested `tests/node_modules/esbuild` beat the sealed install for the accepted test and a wrong fix passed, a cached `.pyc` or a top-level `unittest.py` could stand in for a test or the runner, a base directory replaced by a junction had its target's files moved into the checkout's `.git`, a junction where the base has a directory, which git reads through, hid a `.GIT` forge, a name Win32 paths trim (`tests/x.`) was skipped as gone, and `tests/x ` crashed the grade), never writes a `paths.source` swap through a link or into a FIFO, socket or device (a FIFO there hung the grade; such a path fails the cell: `notSwapped`), runs a fix cell's accepted pin first, before any of the candidate's tests, and on the base tree, the candidate's sources and the accepted test only (every other path the base lacks set aside and every other base file the candidate changed holding the base's content while it runs; a test that rewrote the pack's runner or left a detached child forged the pin, and so did an in-scope new test that vitest, which takes a file argument as a filter, ran inside the pin's own command, and one below `tests/.GIT/`, which git never lists, below such a junction or under such a name; the README says what the candidate's sources and its tests can still forge), and it hashes the invariants' paths on stdin, so a directory too large for one Windows command line no longer crashes the gate grade; `historyless-checkout.sh --link` also refuses a directory inside any git repository, or a top-level symlink in it that reaches one or the pack (a subject clone's install reached the clone's history through `..`), compares paths by identity along the shell's and Windows' parents and refuses a UNC path it would compare, and on Windows checks each path again as native programs resolve it (a volume-GUID or `GLOBALROOT` symlink Git Bash cannot see), failing closed when a path does not resolve to a drive-letter path or no Windows Python resolves it; the script refuses a checkout inside any git repository, makes nothing until every check passes, copies no git template (no inherited `objects/info/alternates`) and proves the checkout reads no other object, and ignores the host's `GIT_DIR`/`GIT_WORK_TREE`; it counts a directory as a repository by a rule wider than git's own (any entry named `.git`, `HEAD`, `commondir` or `gitdir`, or both `objects` and `refs`, of any type), refuses a `--link` name that names `.git` in any spelling, makes each link only where its name is new and its real parent lies inside the checkout and outside its `.git` (a tracked `g -> .git` symlink), removing the checkout without following a link when it refuses then, checks natively every path Git Bash resolves too (an MSYS `sys` or `.lnk` symlink to a volume-GUID link or a `subst` drive), sets its own globbing whatever `SHELLOPTS`/`BASHOPTS` it inherits, proves by file identity that every path string it checks or hands on to the native layer and to git names the file it came from and refuses a path when that cannot be proved (a trailing newline a command substitution drops, a trailing space or dot Windows drops; the checkout's own name is kept exactly, and its last segment may not be `.` or `..`), takes no part of a resolved path or of a link it reads through a command substitution (a hard link carried an identity check from a newline-named work tree to its twin), keeps a `--link` name to letters, digits and `._-+@` in `/`-separated parts and proves with `git check-ignore` that git ignores each link (a `[x]`, `q?m` or newline name, or a base tree's `!` rule, left it to `git add -A`), needs a Windows Python 3.10+, and its header and the kit README state what the guard covers and what stays the host's duty (a copy or export of the subject, a `core.worktree` work tree), and the header leaves where to install the dependencies to the README's step 3 (a directory holding only the base's dependency manifest and lockfile, outside every repository; a Docs test fails when a live file names a site `--link` refuses); tested in `tools/test_calibration_kit.py`.
- **Host-policy-7 and run-4 cells in the evidence tools** (calibration run 4, the follow-ups of the run-4 case keys): `hosts/claude-code/route.mjs rate` counts each calibration task object's `category` (pin, fix and gate from the task object, the review's category and tier from `review-grade`, else from the candidate's `review` object) in place of the fixed mapping, refuses an undefined or non-string category, a gate without one, and a pin, fix or gate that is neither a task object nor null (exit 4), and prints runs 1-3 byte for byte as before; the host policy is revision 7 (revision 6 frozen under `hosts/claude-code/trace/policies/`, the upstream binding at `1f832be`, no routing change). The evidence check's rule c (`scores-derivable`) derives each gate cell from its observation as it does pin and fix cells; rule e (`pin-category-mapping`) accepts a pin, fix, review or gate mapping that is a category of the host policy carried by every task object of the case, reads a null pin, fix or review mapping (a manifest that names no category) as the fixed one, and requires a gate case to name one; rule f (`judging-profile-named`) accepts `judging_profile: null` for a run with no review case; `tools/qualification_table.py` counts gate cells under their category and refuses a gate with none. The committed qualification table and the legacy folders' results are unchanged.
- **Host subject pack moonaliza-t1-build-core** (`tools/calibration/subject-pack/host/moonaliza-t1-build-core/`, version 1, calibration run 4 T1): finding U2-R7 of MoonAliza's GitHub sign-in (a clear that reached disk nowhere still deleted the files of the pair the account file names, so the next start could not sign in with it), fixed by MoonAliza 18a6d21, as one `fix` case at T1 with the category `build-core`; it carries no MoonAliza code: `make-repo.sh` builds the pack repository from a host's clone with fixed commit ids, leaving MoonAliza's `docs/orchestration/` records out of both trees, the 7-row accepted test pins both halves of the rule (no file removed when nothing reached disk, files removed when the clear reached disk), and `WRONG-ANSWERS.md` names five wrong answers and the rows that catch each; tested in `tools/test_calibration_kit.py` (`HostPackT1BuildCore`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-t1-build-tests** (`tools/calibration/subject-pack/host/moonaliza-t1-build-tests/`, version 1, calibration run 4 T1): three stated rules of MoonAliza's GitHub sign-in wire module (the 64 KiB body bound, an unparseable 2xx token answer is transient, a 3xx is never followed) as one `pin` case at T1 with the category `build-tests` and three single-rule `mutants`, each built by `make-repo.sh` from a patch the pack carries; the base is MoonAliza 01a8604's tree with all three guards removed and the accepted source is the shipped module (the lead's FU-5 decision: a pin is red at its base by rule), the accepted answer is a 9-row file over the shipped loopback fake, and `WRONG-ANSWERS.md` names ten wrong answers (two of three rules pinned, nothing asserted, the source edited, a redirect pinned with a fetcher that sends nothing) and the condition that fails each; tested in `tools/test_calibration_kit.py` (`HostPackT1BuildTests`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-t1-research-collect** (`tools/calibration/subject-pack/host/moonaliza-t1-research-collect/`, version 1, calibration run 4 T1): MoonAliza's research project `docs/research/2026-10-03-electron-fuses` with its review undone (by the pack's `derive-base.mjs`: no brief, unknowns OPEN, findings as the kit's extractor wrote them) as one `gate` case at T1, category `research-collect`, graded by the vendored Research Kit runtime's preflight and handoff (pin `fcde0e6`, 19 files checked against MoonAliza's reviewed inventory, no collector and no transport, run under the checkout's own machine config) and the pack's `check-closure.mjs`, with the ledger, every capture, the kit and the checker as invariants; it carries no MoonAliza or Research Kit code (`make-repo.sh` builds the repository from the host's clones with fixed commit ids) and `WRONG-ANSWERS.md` names twenty-seven wrong answers and what catches each; tested in `tools/test_calibration_kit.py` (`HostPackT1ResearchCollect`; the grading tests need `MOONALIZA_CLONE` and the Research Kit pin clone and report UNSUPPORTED without them).
- **Host subject pack moonaliza-t1-docs-mechanical** (`tools/calibration/subject-pack/host/moonaliza-t1-docs-mechanical/`, version 1, calibration run 4 T1): the five-part commit report of MoonAliza's U2-R7 change (`18a6d21`), written from its diff and the test log the pack ships, as one `gate` case at T1, category `docs-mechanical`, graded by the pack's `check-report.py` (the five parts in order, one status word per verified claim, the diff's files named, the log's counts), with everything but the report path as invariants; the base's history is one root commit without the change's message and without MoonAliza's `docs/orchestration/`, the log carries no source line, and `WRONG-ANSWERS.md` names sixteen wrong answers, the commit's own message among them; tested in `tools/test_calibration_kit.py` (`HostPackT1DocsMechanical`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-x2-1** (`tools/calibration/subject-pack/host/moonaliza-x2-1/`, version 1, calibration run 4 stage 4a): finding X2-1 of MoonAliza's GitHub sign-in (a crash before the commit, then a start that cannot read the account file, loses the account) as one `fix` case at T3; it carries no MoonAliza code: `make-repo.sh` builds the pack repository from a host's clone with fixed commit ids, leaving MoonAliza's `docs/orchestration/` records (which name the finding, its cause and the accepted fix) out of both trees, the accepted journey test drives the startup statements of the candidate's own `src/main/index.ts` (found by parsing it with TypeScript), the manifest keeps the cause and `cases.fix.cause_in_prompt: false` keeps it out of the fix prompt, the test commands write nothing into the `node_modules` a checkout links, which is an `npm ci` install of `base0`'s `package.json` and `package-lock.json` outside every git repository, never a MoonAliza clone's or checkout's, and `WRONG-FIXES.md` names sixty-one wrong fixes and the row of the 37-row journey test that catches each; tested in `tools/test_calibration_kit.py` (`HostPackX21`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **CI runs the Claude Code adapter's Node suite.** `.github/workflows/regression-gate.yml` gains the job
  `adapter-tests` (display name `claude-code-adapter-tests`, ubuntu-24.04, `actions/setup-node` pinned by sha,
  Node 24) running `node --test hosts/claude-code/route.test.mjs` on the workflow's existing triggers. The
  Python regression gate still has no Node step; the job is not a required status context (branch protection
  is the maintainer's setting).
- **Item 4: `null` cash on an estimate-only host** (`docs/proposals/usage-windows-gate4.md`, accepted by the
  maintainer on 2026-10-18; Items 1-3 remain proposals). `tools/conform_spec.py` admits a `null`
  `counters.cash-spent` / `counters.cash-cap` only beside `counters.cash-basis: "estimate-only"` and a `null`
  `evidence.actual-spend` only beside `evidence.actual-spend-basis: "estimate-only"`; an unmarked `null` is still
  a violation and a marker with any other value is one. spec-v2.md §10.3 and §10.5 gain both fields (additive,
  §13); `docs/USAGE_TELEMETRY.md` says when they are carried. No cash conversion.
  Known limit: the reference §10.3 store, `tools/outcome_ledger.py`, is not changed by this entry and still
  refuses an Outcome whose `evidence.actual-spend` is `null`, marked or not (`validate` and `record` raise, and
  `read_all` fails closed on a ledger holding such a line); bringing the store in line is a follow-up.

## 2026-10-17 — Claude Code host adapter, usage-window affordability, calibration evidence

A Claude Code build session adopted the v3.0 policy for its sub-agent dispatch and brought back
what did not fit a subscription host. `docs/proposals/usage-windows-gate4.md` proposes rolling usage
windows (`five_hour`, `seven_day`, as the platform reports them) as Gate 4's finite resource for such
hosts, with a fail-closed reading rule and a host-declared tokens-to-utilization coefficient, and
records that `tools/conform_spec.py` refuses an honest `null` for the cash fields a subscription host
cannot know (Item 4). `docs/evidence/2026-10-17/claude-code-calibration/` preregisters and records a
twelve-profile calibration (haiku, sonnet, opus, fable at several efforts) on three graded tasks:
pin 12/12, fix 12/12, review 9/12, with the lead's own mistakes recorded. `hosts/claude-code/` carries
the Node reference adapter (five gates, Brief and §10.5 ledger, dispatch re-checks, outcome
learning, usage windows; 69 `node --test` cases) and a friction log against `fbe7bca`. Two broken
relative links fixed (CHANGELOG, PROJECT_COMPLETION). No cash conversion, no provider bill, no
savings claim anywhere in it.

## 2026-10-13 — autonomous default, explicit HITL, observed usage and project boundaries

At the user's explicit direction, canonical skill v3.0 makes HumanGate none the
default for all task classes. Human checkpoints require a recorded user request;
missing authorization, verification, accounting or remaining allowance still blocks.
The command supervisor emits blocked packages without a human action menu unless
--human-requested is supplied, and class-table lookup honors the same opt-in.
Repair limits remain one total (R01/R02/R03), cannot be raised by CLI, and terminal
repair failure prevents another launch. Supervisor output is redacted before logs,
state and packages are written. A metadata-only usage exporter and engineering
record capture observed GPT counts, missing inputs, failures and future risks
without turning subscription usage into an invented provider bill or savings claim.
Removed unrelated consumer handoff/adoption records and named fixture coupling.
Credential custody defaults to ~/.secrets/holdshort; sibling project inventories
are excluded. Historical binary bundles are removed from current source. The ACL
probe uses its selected runtime's own modules; two Windows-only test harness leaks
are fixed without weakening production checks.

New-reviewer guide to **enforcement hardening**, told chronologically: each
protection layer was added because of a real observed failure, and each
entry below names the commit that shipped it. See
[README.md](README.md#3-enable-contributor-checks)
for the current state of all four layers and
[docs/GO_LIVE_RUNBOOK.md](docs/GO_LIVE_RUNBOOK.md) for the operational use.

All dates 2026; commits hashes as shown (`git log --oneline main`).

## Layer 1 — local pre-commit hook (fail-closed gate, every commit)

This is the layer every clone gets by default; the story starts with the
gate itself and then wires it into the commit path.

- **10-10 `81edfa7`** — Regression gate assembled: one command
  (`tools/run_regression.py`) runs all repo checks in order, fail-fast,
  preserving each subprocess's exit status. Commissioned after the pilot
  tooling (secrets guard, ledger report) made ad-hoc per-file checks
  unmanageable.
- **10-10 `3d6412d`** — **The hook exists because a gate without a trigger
  was observed to be voluntary**: `.githooks/pre-commit` runs the full gate
  on every commit and refuses any commit that fails it. This is the moment
  "run the checks" became "you cannot commit around the checks".
- **10-10 `7282477` / 10-11 `095eb89`** — Machine onboarding
  (`setup_machine.sh`) ends with a *verified* preflight (§0–§2), not just a
  gate proof: a fresh clone self-proves clean-commit-allowed AND
  fake-key-refused before it is called onboarded. Two proof failures were
  real CI bugs and are chronicled below.
- **10-11 `97a7e83`** — Onboarding stopped copying hooks into `.git/hooks`
  and instead wired repo-local `core.hooksPath=.githooks`: per-clone hook
  copies were observed to go stale against the tracked, evolving hook; a
  config pointer cannot. `install_hooks.py` now refuses to install a weaker
  substitute if the tracked hook is missing or unparseable (tested by
  `tools/test_install_hooks.py`, added 10-11 `b72309a`).

## Layer 2 — CI mirror of the gate

For clones where the hook was never wired, and for `--no-verify` bypasses:
same gate, run by GitHub Actions on every push to main and pull request.

- **10-10 `d8db41a`** — CI workflow added mirroring the local gate.
- **10-11 `74d13a5`/`1d4224d`** — The check-run is explicitly named
  `regression-gate`: this was **not cosmetic** — required status checks
  match on context name, and before the rename any protection referencing
  the gate would flake or silently not bind. Kept the runbook-documented
  name authoritative.

## Layer 3 — required status check on `main` + Layer 4 — admin enforcement

Branch protection on `main` requires the `regression-gate` context
before any update lands; a push without a green gate is refused server-side.

- **10-11 `193d1cb`** — Both the required status check (layer 3) and
  `enforce_admins` (layer 4) landed in one protection commit, plus the
  `workflow_dispatch` onboarding proof. `enforce_admins` is what makes the
  required check non-optional for the owner too — no human path lands
  unverified content.

## Strict-mode upgrade — 10-11, via the API (not a commit)

Later the same day, branch protection was upgraded **through
the GitHub API, not by a commit**, to enable **strict** mode: a PR whose
base has moved must re-run `regression-gate` against the updated branch
before it can merge, so the merged tree is always the exact tree a green
gate covered. Read-verified `strict: true` alongside the existing
contexts + admin enforcement.

Why it is recorded as its own event rather than an amendment to
`193d1cb`: strict mode is a distinct, independently verifiable protection
property with its own live-state check (`GET /branches/main/protection`),
its own behavioral contract (stale-base re-run), and its own audit
trail in the README. No deploy step shipped it — the API call itself was
the change — so it deserves its own heading, not a parenthetical note.
(Until this upgrade, the changelog's earlier "strict" phrasing described
intent, not live state — the honest ledger records both.)

## Continuous self-proof of the enforcement itself

A gate can rot silently (wire removed, hook weakened, proof env drifts).
The scheduled/dispatch re-proof exists because that was a real observed
class of failure.

- **10-11 `193d1cb`** — Onboarding proof runs on every manual
  `workflow_dispatch`: a throwaway clone is onboarded and self-proves.
  Three real CI bugs were caught and fixed by this proof, not by review:
  `2e7053f` (bare runners have no git identity — the proof commit failed
  before the hook ever ran), `967a179` (hook lacked the executable bit —
  one of the hooks actually shipped un-runnable), and `095eb89` (proof
  only covered wiring, not the preflight path).
- **10-11 `b72309a`** — Weekly schedule cron added; the `setup-prove`
  job's condition now admits `schedule`, so both gate and onboarding
  re-proof run with zero pushes. In the same commit: `test_install_hooks.py`
  joins the gate (fresh bare→clone, isolated git config), and the README
  gained the four-protection-layers section this changelog mirrors.
- **10-11 `0d7ba58`** — the onboarding proof now also exercises the
  session-close path: `pilot_close --with-sheet` (the single close command)
  runs against the dry-run ledger inside every proof; the report must be
  intact, all tasks closed, both lines placed into the live-fill sheet,
  tally clean, and idempotent on re-run. Close-report generation can no
  longer regress silently either.
- **10-11 `b70f13d`** — the mirror-drift bug that motivated this changelog:
  18 line-continuations in `setup_machine.sh` silently collapsed into
  literal `
` inside a committed file (write-mirror artifact), which made
  the §0 preflight fail end-to-end even while `bash -n` passed. Fixed by
  restoring real backslash-EOL continuations — and caught by exactly the
  end-to-end onboarding proof described above, its first live catch.

- **10-12 `041242f`** — **Strict-mode canary**: `tools/strict_canary.py` and the
  `strict-canary` job (weekly `schedule` + every `workflow_dispatch`) re-prove the
  Layer-3 stale-base refusal instead of leaving it in prose. A throwaway pull request
  is cut from an older `main` commit, a green `regression-gate` check is placed on that
  stale head (synthetic, and its output says so — `GITHUB_TOKEN`-authored events start
  no workflow runs, so CI cannot supply one), and the run must then see
  `mergeable_state: behind`, a `405` refusal, and a refreshed head that is
  `clean`/`unstable` and mergeable — `update-branch` being the remedy it exercises. The
  pull request and branch are deleted on every path; a `2xx` from the attempted merge is
  a protection regression rather than a pass; and exit `3` (`CANNOT PROBE`) keeps a
  configuration gap from reading as a verdict. Three real bugs were found by running it,
  not by review: the HTTP client discarded JSON **arrays** (the commits listing came back
  empty), the probe read the refreshed head before `update-branch` had moved it, and the
  positive control demanded `clean` where GitHub legitimately answers `unstable`. It also
  needed this repository to stop forbidding Actions-created pull requests
  (`can_approve_pull_request_reviews` false → true, 10-12); the alternative, a dedicated
  `CANARY_TOKEN` secret, stays wired and documented. Verified live: dispatch run
  `38181495347` on the pull request that landed this — refusal, refresh, cleanup, PASS.

## Credential stores — the gate now looks outside the repo (10-12, `adc79ba`)

The PAT-cleanup audit found two silent shapes no check could see: a live credential in
the OS store that no gh session manages (no hosts.yml, yet gh's git-credential helper
still serves it to git), and a store entry the effective helper chain no longer reads
(`gh auth setup-git`'s URL-scoped reset orphans the GCM entry for the same URL).

- **10-12 `adc79ba`** — `tools/check_credential_hygiene.py` joins the gate: both shapes
  refuse the next commit until triaged, the same stop-the-line rule `check_secrets` and
  the app-DB scan already carry. The machine's three pre-existing entries are baselined
  with their triage note (`tools/credential_hygiene_baseline.json`), so the gate stays
  green while they remain visible and pruneable. Read-only: no helper is executed, no
  secret value is read into the report, and `cmdkey` is asked for target names only;
  a hosts.yml `oauth_token` is inspected as present-or-placeholder. Its 14-invariant
  test suite (reset semantics, the hook's HOME trap, UTF-16 listings, no value echo,
  fail-closed hosts.yml/baseline) rides the same gate, and POSIX platforms report the
  store surface N/A so the CI mirror runs it unchanged.

## Credential rotation — the other half of `.env` placement (10-12, `79eeb59`)

Placement was documented; removal and replacement were not. `docs/CREDENTIAL_ROTATION_RUNBOOK.md`
closes that: the inventory this machine actually holds (live-dispatch key, the GitHub credential
present in *both* stores, the gh session, the optional `CANARY_TOKEN`, plaintext credential files),
the Windows two-store mechanics that make deletion non-obvious, per-credential procedures, the leak
surfaces no repo check can see, and the verification that proves the new value is the one in use.

- **10-12 `79eeb59`** — the runbook lands, linked from GO_LIVE_RUNBOOK §1 and the README's
  new-clone paragraph. Its central claim is measured, not asserted: on this machine
  `gh auth setup-git`'s URL-scoped `credential.https://github.com.helper =` reset leaves GCM's
  `git:https://github.com` entry unreadable, while two `gh:` keyring tokens stay live with no
  `hosts.yml` — `git ls-remote origin` succeeds through exactly that orphan. So the obvious move,
  rotating in the store you can see, invalidates the copy nobody was using. Each procedure
  therefore ends with an explicit per-target `cmdkey /delete` and a use-test (store check → chain
  inspection → `ls-remote` → push → CI), plus pruning the resolved entry from
  `tools/credential_hygiene_baseline.json`, because a resolved row left in place silently silences
  a recurrence. Read-only by construction, like the checks it documents: no secret value is read,
  printed or validated and no helper is executed. Every read-only command it prescribes was
  exercised before landing; the destructive or interactive steps (`cmdkey /delete`,
  `gh auth login --with-token`, `gh secret set`, GCM `github login/logout`) are marked in its §7 as
  prescribed-but-not-run. Checking the inventory before landing turned up a copy that the 10-11
  audit had only listed: the Desktop token export is byte-identical (sha256 compared locally, never
  printed) to the credential git serves, so replacing the `github.com` credential means replacing
  that file too.

## The app's transcript store is now inside the gate (10-12, `2512d85`)

`check_secrets` can only see `git ls-files`, so a credential echoed into a chat has never been
covered by anything: the Freebuff Desktop app persists thread transcripts into sqlite stores under
`~/.config/freebuff-desktop/projects/*/desktop-v2.db*`, outside every repo. This machine's store
holds token-shaped occurrences today — including a still-live GitHub PAT — which is exactly the
residue class the checks above cannot reach.

- **10-12 `2512d85`** — `tools/check_app_db_secrets.py` joins the gate after `check_secrets` and
  `check_credential_hygiene`, so the hook and the CI mirror both run it. It reuses `check_secrets`'
  audited anthropic/sk patterns and adds the six GitHub families, but not the noisy
  key-assignment/bearer matchers, because on opaque binary transcript blobs those are triage noise.
  Stores are decoded latin-1 so reported offsets are byte offsets; hits print class + offset +
  sha256 digest and never the value, so triaging a leak cannot re-leak it. Exit 1 refuses the next
  commit on a NEW hit; exit 2 fails closed on an unreadable or oversized store or a malformed
  baseline. Resolution puts `USERPROFILE` ahead of `HOME` because the hook exports
  `HOME="$REPO_ROOT"` — the trap `credential_hygiene` documented, now pinned by its own test — and a
  machine with no app directory SKIPs with exit 0, which is why the CI runner stays green. The 16
  digests (184 occurrences) that predate the check are baselined with their class and triage note:
  known and visible to the gate, not harmless. Ten hermetic invariants ride the same gate, and
  `.gitignore` gained the `.local/` rule for the XDG byproducts the hook's HOME export drops into
  the checkout.

## The transcript store is watched, not only gated (10-12, `381bf5b`)

The check above acts at the *next commit*: a value pasted into a thread is refused hours later, or never,
if the thread simply ends. `tools/watch_app_db_secrets.py` is the continuous half — the same scan, run
while the app is in use.

- **10-12 `381bf5b`** — the watcher imports `check_app_db_secrets.py` by path rather than copying its
  patterns, so the pattern set and the fail-closed rules cannot drift from the gate's, and adds a
  literal-prefix prefilter that is conservative by construction: zero-width anchors are stepped over,
  `(?i)` disables the derivation, and any escape or alternation gives up and returns None (the
  prefilter turns itself off rather than risk under-scanning). Its tests pin that the prefilter path
  returns exactly what the check's own `scan_store` returns for the same bytes. Reporting keeps the
  check's discipline — class, byte offset, sha256 digest, never the value — and repeat alerts are
  suppressed by digest through a state file of digests and timestamps only, without changing the
  verdict: a leak that is still there still exits 1. Exit codes match the check (0 clean, 1 untriaged
  hit, 2 fail-closed), `--once` is the cron contract, and `--on-new "<command>"` hands the digest to
  the operator's own notifier. It polls with `stat` only — 0.63 ms for all four stores here — and
  scans on a debounced change or a heartbeat, so it neither reads a store mid-write nor dies on a
  locked one: an unreadable store is a warning, an unscannable one makes the pass incomplete so
  "no new hits" is never read as clean.
- **10-12 `381bf5b`** — its cost is stated rather than sold: a pass over this machine's 23 MB store is
  ~2.3 s, the check's own cost, because the store holds baselined hits and the prefilter therefore
  cannot short-circuit it. The prefilter pays off only on a store with no token-shaped literal at all
  (a 16 MB no-literal corpus: 1.3 s → 0.15 s). What is cheap is the idle watcher: about a millisecond
  every five seconds. The module docstring says exactly this instead of claiming to be lightweight.
- **10-12 `381bf5b`** — the 15-invariant suite joins the gate last (it is the slowest, ~10 s, because
  it starts real watchers and drives one with a live store change). It runs against an *isolated empty*
  baseline, and its first run proved why: W3 planted a fixture and asserted an alert while that very
  fixture's digest had just been triaged into the tracked baseline, so a test coupled to live triage
  state stops asserting the day its fixture is baselined. Triage churn is not hypothetical here — this
  session's own transcript put token-shaped text in the store (rendered fixture values first, then
  raw-byte fragments of them: a live WAL store read as plain bytes yields partial copies as pages are
  rewritten), and every new digest was identified — prefix of, or straddle against, our own fixtures —
  before it was recorded, with two earlier notes corrected rather than left imprecise. The runbook's §4
  and §5 now document both tools where an operator looks for this surface.

## Why the layers are not redundancy

Each layer covers a failure mode of the previous one: the CI mirror covers
clones without the hook; the required check covers `--no-verify`; admin
enforcement covers the owner; the scheduled onboarding proof covers the
enforcement machinery itself going stale. During 10-10..11 every layer
caught at least one real failure (hook: un-runnable executable bit via CI
proof `967a179`; check-run: context-name mismatch `74d13a5`; admin:
protection 422 on a workflow file not yet on origin; onboarding proof:
collapsed continuations `b70f13d`).

`setup_machine.sh` in one command; the full story lives in
[README.md](README.md).

## Skill v1.1.0 — isolated-worker delegation contract (10-12)

The routing skill gained the operational patterns of a multi-agent supervisor
without gaining any of its authority. Source studied and verified:
`OrchestratorInc/agent-orchestrator`, cloned 10-12 — its `docs/architecture.md`
("Project sessions own isolated Git worktrees"; "Display status is never
stored. It is computed at read time from durable facts") and its README ("the
orchestrator owns planning and delegation; workers own implementation, tests,
commits, and pull requests"). Lands with this change; the commit hash is the
one that ships it.

- **Isolation contract** — every `delegate` route now names an isolation
  expectation (`worktree+branch` preferred), and "no shared mutable working
  tree across concurrent workers" joins the hard prohibitions. Adopted because
  branch/worktree collision between parallel workers is exactly the failure
  mode the source project exists to solve.
- **Ownership + closed feedback loop** — project-orchestrator vs worker split
  with sticky ownership: verification failures, CI failures and review comments
  return to the same owning profile as a new brief, and ownership never
  transfers silently. This pairs with our own verification gate: a failed gate
  becomes a new brief for the same owner, not a fresh dispatch.
- **Machine-readable briefs** — the brief emits `isolation`, `branch-hint`,
  `ownership` and the rest as fields a host can dispatch without
  reinterpretation; the harness joins the profile identity tuple so one
  decision can target different runtimes.
- **Derived status, never self-report** — an agent's "done" stays unverified
  until observed facts (checks run, PR/CI state) support it (plan S10,
  retained).

Deliberately **not** copied: the Electron desktop + Go daemon (heavy for a
skill-focused project), the Kanban look-and-feel, and any orchestrator freedom
to spend or switch models — this repo's fail-closed gates stay stricter. All
v1.0.0 rules are retained unchanged (`metadata.previous: "1.0.0"`).

## Skill v2.0.0 — complete surface contract (10-12)

`skills/holdshort/references/spec-v2.md` lands the consolidated
Holdshort + Isolated Workers specification (routes, isolation, ownership,
HumanGate, nesting, speculative sets, machine-readable objects, Host
responsibilities, compliance), and the skill consumes it as its external
contract. Every addition is strictly additive and default-deny, per the spec's
own §13 rule; gate semantics stay fixture-pinned to the plan.

- **Fifth route `speculative`** — bounded parallel candidates; first to satisfy
  the acceptance contract becomes sole owner; opt-in only (high uncertainty +
  explicit host opt-in), the shared budget is a hard ceiling, cancelled
  candidates still consume their dispatches, and nested speculative sets are
  disallowed (§8.4, added when the Gate-5 explainer surfaced the gap).
- **HumanGate + nested delegation** — `review-before-dispatch` /
  `review-before-merge` / `approval-required`; nested sub-briefs only when the
  decision sets `NestedAllowed: yes` (parent keeps ownership, counters roll up
  to the original task, depth ≤ 1, host policy may raise to 2). Without it,
  "no recursive delegation" still holds.
- **Isolation lattice as a lower bound** — `none < directory < worktree+branch
  < ephemeral-container`; the host may only strengthen, never weaken.
- **Normative objects** — Brief, SpeculativeSet and Outcome/PreviousResult
  schemas (spec-v2.md §10) and the Host's ten musts (§11).

Verified against the pinned evidence base: the decision fixture suite keeps all
52 pinned fixture IDs green and gains additive v2.0 fixtures (X1/X2 speculative
opt-in and budget ceiling, N1 nesting default-deny, H1 HumanGate enum, I1
isolation lower bound); `validate_skills` passes strict. Deliberately still
absent: the Host itself (execution, worktree spawning, Outcome Ledger) — the
spec defines its contract; this repo remains the decision layer only.
