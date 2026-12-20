# Changelog

## Unreleased

- **CI: `gate-older-toolchain` now really runs on Git 2.34.** The job said it covered "Git 2.34 / Python 3.10", but the ubuntu-22.04 runner image puts a much newer Git in `/usr/bin` (PR #290's run, job 156197611323 on 2026-12-20, logged `git version 2.56.1`), so the gate never met Git 2.34 and the fallback test for git before 2.38 (`tools/test_pr_overlap.py::test_without_merge_tree_every_merge_is_unknown_and_fails_the_check`) was skipped there. The job now builds Git 2.34.1 from kernel.org's tarball, checked against its pinned sha256, puts it first on PATH, and has a step that prints `git --version` and fails unless it is `git version 2.34.1` from that build. The gate step sets `HOLDSHORT_REQUIRE_OLD_GIT=1`, which makes that fallback test fail instead of skip if the git it finds can run `git merge-tree --write-tree`. The build has no curl, so this Git has no http(s) transport; the gate uses only file:// remotes. The checkout step still uses the image's Git. Its first run on real Git 2.34 failed `test_calibration_kit`: `grade.sh` needs git 2.40+ (`--attr-source`, as the kit's README says) and refuses to grade without it, but the tests graded unconditionally. `tools/test_calibration_kit.py` now probes `--attr-source` once; on older git every test that grades is skipped (the grade helpers skip, and the two tests whose forged-object and forged-commit-graph preconditions also differ on git 2.34 are marked), and the new `Scripts.test_on_git_before_2_40_grade_refuses_with_exit_2` checks that `grade.sh` refuses there with exit 2 and its 2.40+ message, failing rather than skipping under `HOLDSHORT_REQUIRE_OLD_GIT=1` on newer git. Nothing changes on git 2.40+.

- **Strict canary: a GitHub outage on a read is CANNOT PROBE, not a failure.** Run 48322412573 (2026-12-09, attempt 1) ended with exit 1 on a single `GET commits/<sha>/check-runs -> HTTP 500`, which reads as a protection failure. Every GET `tools/strict_canary.py` makes (the base pick, the branch-ref waits, the compare, the check-run read-back, the pull request state polls and the refreshed-head wait) is now retried on a 5xx or a transport failure, 4 tries in all with 2, 5 and 10 s between them; a read that still fails exits 3 (CANNOT PROBE, "GitHub unavailable") rather than 1, and cleanup still runs. A cleanup failure now outranks exit 3 (for a configuration block too): the run exits 1 and reports FAIL with both messages, since a throwaway head with a green check may be left behind (GPT review of ca4c0df, F1). The positive control is judged from the last `mergeable_state` poll's own payload, so no further required read can turn a failed control into exit 3, and its diagnostic check-runs listing is read only when the control has failed (F2). A 4xx is an answer and is not retried (the branch-ref waits still wait through a 404; any other 4xx fails at once), so the earlier entry's "a non-200 listing still fails at once" now reads "a non-200, non-5xx listing". The retry delays count as time waited but are not poll sleeps: the earlier entry's "no sleep runs past" the deadline still holds for poll sleeps, while a read being retried at a poll's deadline finishes its tries, overrunning by at most 17 s plus the tries; nothing is polled after it. Cleanup's lookups after a lost create are retried the same way; one that never answers is still a cleanup failure. The diagnostic check-runs listing on a failed positive control is retried, and if it cannot be read it says so without turning the FAIL into exit 3. Writes are never retried, and the merge attempt is unchanged: a 2xx is still a protection regression, only HTTP 405 is the refusal, and a 5xx or no answer from it is still exit 1. Three tests that pinned "a 5xx read fails at once" now pin it for a 4xx. Tests `ReadRetry` (red on e967e8d, #202's head) and `ReviewRoundCa4c0df` (phase-specific faults at the refreshed-head and post-refresh waits and the lost-branch lookup, the pinned 4-try 2/5/10 s schedule, and retries that cross a poll deadline starting no further poll or page) in `tools/test_strict_canary.py`. Break test of a0e2a0b (contract probes from a fresh reader): an outage in a `mergeable_state` wait now names every state the wait saw (H1: strict mode off looks like `clean` while waiting for `behind`); "GitHub unavailable" no longer promises that a later run helps, and says to check `--api-root` and the runner's network when every run fails that way, as a DNS or TLS failure does (H5); a failed cleanup mentions a green check only once a check-run POST was attempted (H6); a merge attempt answered with a 5xx or not at all is still exit 1 and never retried, but now warns that the merge may have been applied and to check main for the marker, where it used to say "refused" (H3, merge code that predates this change); the workflow's exit-code comment matches the tool (H8). Tests `BreakTestA0e2a0b`, each red on the commit before its fix; one more pins that the positive control is judged from the deciding poll's own payload (GPT review of a0e2a0b, P3). A `mergeable_state` that is missing or empty reads as "unknown", and any other non-string value is shown by its repr: a number seen before an outage had raised `TypeError` while that message was built, skipping the verdict (GPT review of 247cada, F1), and an unhashable one such as a list had raised it in the state lookup, already on #202's head. `ReviewRound247cada` also pins that a check-run POST whose answer is lost counts as a possibly placed green check. Break test of da022c2 (a second fresh reader): a response body nested past the JSON parser's limit raised `RecursionError` out of `run()` with no verdict, even on a merge 2xx, and now decodes as empty (H1); a commit SHA that is not a string raised on `[:7]`, after the 405 refusal too, and now fails the probe's own "no sha" or "head never moved" check (H3); an `--api-root` without an http(s) scheme and host raised `ValueError`, and a `--repo` that is not owner/name was retried and reported as GitHub unavailable; both now exit 2 before any call (H2, H5). The `--api-root` check also refuses a malformed authority such as an unclosed `[`, a port that is not a number (at that commit port 0 still passed; it is refused since afc87aa), and any `?` or `#` (request paths are appended to the root), while keeping GHES path prefixes such as `/api/v3`. A repository owner may contain `_`, as an Enterprise Managed User's name does (GPT review of 3711471); a check-run POST refused with a definite 4xx no longer counts as a possibly placed green check in the cleanup message, while an earlier check still does (H4). H1 to H3 predate this change. Tests `BreakTestDa022c2`: each test that reproduces a defect is red on the commit before its fix; one more guards that an earlier pre-merge check still counts after a later check is refused. `--api-root` is now an allowlist rather than a list of refused shapes (afc87aa, then tightened after the GPT review of afc87aa): `http(s)://host[:port][/path]` with the scheme in any letter case; the host an ASCII DNS name of at most 253 characters with no trailing dot (IDNA in its `xn--` form), a canonical dotted IPv4 address or a valid `[IPv6]` literal; a host whose last label is a number (decimal, octal or `0x` hex, as inet_aton reads it) must be the canonical dotted quad, so `1.2.3`, `012.1.1.1`, `123`, `999.1.1.1` and `0x7f000001` are exit 2 rather than a different address; the port 1 to 65535; the path ASCII path characters or `%XX`, with at most one trailing `/` and every segment judged as a server sees it after percent-decoding: not empty, valid UTF-8, not `.` or `..`, and decoding to no `/`, `\`, `%` or control character, so `caf%C3%A9` passes and `prefix%2f..` or `%252e%252e` is exit 2 (GPT review of ef14203); a user part, query, fragment or non-ASCII is exit 2. No rejected `--repo` or `--api-root` value is echoed in the error (a mistyped argument can hold a token), and only built-in strings are accepted, so `target_error` cannot raise. Red on the commit before each fix: on c021136, the non-ASCII path, user part, port 0, percent-encoded host, non-ASCII host and hyphen-edged label (`[::g]` and a space in the path were already refused; their tests are guards); on afc87aa, the legacy numeric hosts, the 253-character limit, the dot and empty path segments, the echoed secrets in a query, fragment, bad root or bad `--repo`, a `str` subclass with a raising repr, and the upper-case scheme (a trailing-dot host was already refused; its test is a guard). On ef14203, the escaped `/` and `\`, the double-encoded dots, the escaped NUL and newline, and the broken UTF-8 escape. Break test of 0c0dccb (tests `BreakTest0c0dccb`, red on 0c0dccb): `--api-root` must be ASCII before the case-insensitive scheme match, since `httpſ://` (U+017F) folded to `https` and then failed as a transport error, retried and reported as GitHub unavailable (exit 3, introduced by this PR); `--run-id` must be 1 to 64 ASCII letters, digits, `.`, `_` or `-` (not starting with `.` or `-`, no `..`, not ending in `.` or `.lock`, which git refuses in a ref; the trailing `.` from the GPT review of f1cf6b2) or it is exit 2 with nothing called and the value not shown, where before a non-ASCII id raised after the branch was created, a `#` or `%2F` made the reads and the cleanup DELETE name another branch, and an empty id skipped the GITHUB_RUN_ATTEMPT check and raised (these predate this PR); a head SHA must be 40 or 64 hex digits, so a malformed one fails the probe (exit 1) instead of going into a request path. A pull request number must be a positive integer (not a bool) before it goes into a request path: a 2xx create answer with any other number now fails the probe and leaves the pull request to cleanup's lost-create lookup by head, base and title, which closes it by the number it finds; before, a truthy malformed number such as `"é"` raised with no verdict and a falsy one left the pull request open (GPT review of f1cf6b2; predates this PR; tests `ReviewRoundF1cf6b2`: the create-answer and trailing-dot tests are red on f1cf6b2, and the lookup's own number check is covered through reconciliation by a test that fails when only that check is reverted, added after the GPT review of fbe794d). A cleanup lookup that answers 200 with something other than a list is now a cleanup failure (it did not show whether the pull request exists), not "no pull request found" (GPT review of fbe794d; red on fbe794d). Break test of 740fef3 (tests `BreakTest740fef3`): a token holding whitespace, a newline or a non-ASCII character is exit 2 with nothing called and the token not shown, where before http.client raised with no verdict and a newline printed the token in the traceback (predates this PR); a write that is redirected comes back as its own 3xx (since the GPT review of 2f2b813 also when its Location is malformed, which urllib used to parse first and raise ValueError on, escaping cleanup), where before urllib re-sent a redirected POST as a GET whose 200 was taken as the create (a branch reported created that was never made; predates this PR; reads still follow redirects); a pull request whose create answered 2xx without a valid number and that the cleanup lookup does not find is a cleanup failure, not "none of this run's found"; the workflow comment lists the new exit-2 causes. The red-first evidence: the token and redirect cases reproduce on 740fef3, and the unnumbered-PR test is red there. GPT review of 2f2b813 (tests `ReviewRound2f2b813`): a response whose status line arrived and whose body was lost keeps that status on the transport error, so a PR create that answered 2xx before the body was cut counts as created and, if the lookup cannot find it, is a cleanup failure; a malformed redirect Location on a read is a transport error, not an uncaught ValueError; a 2xx-created PR that is not open is looked up once among closed pull requests, and exactly one closed match of this run is logged as already closed, not a cleanup failure. On 2f2b813 the redirect tests fail on the escaping ValueError; the body-lost and closed-PR tests error there because the transport error had no status to carry. After the GPT review of bbcac96, that closed lookup is made only when the open listing had no match at all, and it counts only when exactly one entry of this run is listed and that entry itself says `"state": "closed"`, so two open matches, a "closed" entry that says it is open, or a closed listing with one closed and one open entry stay a cleanup failure; any other entry carrying the same number, in either listing and however incomplete, must also say closed and must not be in the open listing (test red on bbcac96; the mixed listing case, from the GPT review of 9e01930, red on 9e01930; the incomplete same-number cases, from the GPT review of a17c7ee, red on a17c7ee). A merge whose 2xx status line arrived before its body was lost is now PROTECTION REGRESSED (`merged`), not inconclusive, and is still never retried (GPT review of bbcac96; test red on bbcac96). The loopback redirect tests bypass any proxy in the environment and set an unreachable one, so an ambient proxy cannot carry their requests (GPT review of bbcac96). Merged with main at 22bc801, after #202 merged (c7f3951): the retry layer now sits on #202's final code. #202's own checks are kept where they overlap this PR's: `is_commit_id` (40 or 64 lowercase hex digits) and `positive_int` replace this PR's `_sha` and `_pr_number_ok`, so the probe's messages read "no commit id" and "the head is not a commit id", and #202's ownership rules decide every branch delete. So a cleanup that cannot settle a pull request (a lookup that is malformed, finds a bad number, or finds a 2xx-created pull request neither open nor closed) is now unresolved and leaves the branch in place instead of deleting it; the closed-PR lookup matches by head commit as well. #202's new reads are retried too: the branch-name check before any write and the base commit read before the marker tree end the run as GitHub unavailable (exit 3) when they never answer, and the provenance reads after update-branch are retried but never exit 3 (one that never answers leaves ownership unresolved, exit 1, branch left in place). Tests `MergeOf202` (red on 22bc801's code) and the base-commit read in `ReadRetry`; the earlier tests that assumed the contents-API marker, a delete after an unresolved lookup, or the old wording now pin #202's behaviour. Break test of e54771b (tests `BreakTestE54771b`, each red on e54771b): a merged pull request in the closed listing, after a 2xx create whose body was lost, is now PROTECTION REGRESSED (`merged`, the marker warning) and never "already closed", since GitHub's `state=closed` listing holds merged pull requests too (F1, introduced by this PR); under `LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0` the report is written with backslash escapes, as the repository's other tools do, where its em dash raised `UnicodeEncodeError` and turned exit 3 or 0 into exit 1 with a traceback (F2, predates this PR); the token test patches a plain environment mapping, so it runs under that locale too (F3). Break test of 8c00d58 (tests `BreakTest8c00d58`; the G1 and G2 tests are red on 8c00d58, the G1 control is not): when that merged pull request is found, the report now says it was merged though this run sent no merge, and that protection may not be enforced, where it said "a stale merge was accepted" (G1); a create that got no answer at all now reads the closed listing too, so a merged pull request of this run is PROTECTION REGRESSED there as well and a closed one is "already closed" (G2; both introduced with F1). Break test of 2109f16 (tests `BreakTest2109f16`, red on 2109f16): a merged entry of this run in the closed listing now raises PROTECTION REGRESSED even when the listing is otherwise not settled (a second match, no usable number), where after a create with no answer it read as "absence not proven" and the branch was deleted; a pull request of this run that the closed listing shows but does not settle is now unresolved after a create with no answer too, branch kept (J1); the docstrings name the closed-listing lookup (J2); this note no longer calls the G1 control red (J3). GPT review of 071af82 (tests `ReviewRound071af82`, red on 071af82): merged evidence under the candidate's number now outranks the candidate's own state, which no longer settles the closed listing before it is read (F1); only an entry whose number is a positive int counts as that evidence, and one bearing the number in a malformed form (99.0) leaves the listing unsettled (F2); after a 2xx create a pull request that the closed listing shows but does not settle is named as such, not as none found (F3); the docstrings say the closed lookup is one read with retries and what it decides on each lost-create path (F4). GPT review of 9afd91f (tests `ReviewRound9afd91f`; the F1 and F2 tests are red on 9afd91f, the controls are not): the closed lookup identifies this run's pull request apart from settling it, so merged evidence under any positive-int number a full match of this run bears raises PROTECTION REGRESSED however many full matches there are and whether they agree, while "already closed" still needs exactly one full match with every same-numbered entry closed and well formed (F1); the docstrings say the closed listing is read only when the open listing is read and is empty (F2). Break test of 230c274 (tests `BreakTest230c274`; the K1 and K2 tests are red on 230c274, the controls are not) and GPT's round 23 notes: "already closed" now needs a clean listing, so any entry whose number is not a positive int ("99", 99.0, null, true, -99) leaves it unsettled, where a string "99" that was merged slipped past both checks and the branch was deleted with no alarm (K1); the merged alarm names a readable number when any merged match of this run has one (K2); the docs name the one cleanup lookup whose failure does not keep the branch, the closed listing after a create with no answer (P3-F1); the workflow comment says which rejected exit-2 values are shown (P3-F2). A broken stdout or stderr pipe still ends the run with exit 1, as it did before this PR. Offline: the canary was not run.

- **Tools read git's paths and refs as the operating system names them.** `task_ids`, `spawn_worker`, `host_dry_run`, `guard_launch`, `check_provenance`, `install_hooks`, `check_hook_wiring`, `comparison_runner`'s private-directory guard and `ci_watcher_once_proof` decoded git's output (or, for the proof, the watcher's console) with the locale codec and strict errors. git writes paths and ref names as raw bytes, so a legitimate repository raised `UnicodeDecodeError`: under `LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0` for any non-ASCII path, branch or commit subject, and under every locale for a path or ref whose bytes are not UTF-8. Each failed closed but refused or crashed on a legitimate repository: `guard_launch` exited 1 (REFUSED) for a worker's own worktree, `task_ids --mint` exited 2, a spawn crashed at `git worktree add` (which echoes the base commit's subject), a cleanup crashed after removing the worktree, `host_dry_run` and `check_provenance` could not prove a lifecycle or a diff that held, `install_hooks` and `check_hook_wiring` crashed on a `core.hooksPath` value, and the private-directory guard crashed instead of refusing. Paths, refs and git's own messages are now decoded with the filesystem encoding and `surrogateescape` (as `os.fsdecode` does), so the text compares exactly with `Path`, `os.listdir` and the command line; commit text that is only looked up is read as UTF-8 with `replace`, and the watcher's console with its own codec and `surrogateescape`. `check_secrets` had the same class and was fail-open: it decoded tracked names as UTF-8 with `replace`, so a tracked file whose name is not UTF-8 (any locale), or not ASCII (that ASCII locale), did not exist under the decoded name and was skipped unscanned; a committed key under such a name passed the gate. It now names each file with `os.fsdecode`. `check_provenance`, `check_hook_wiring`, `check_secrets` and `ci_watcher_once_proof` print through the same `_say` helper as the other tools, so their reports print on an ASCII console and on a strict UTF-8 one. All 75 checks still pass under that locale.
  Paths and refs are also taken exactly: git's output is kept as bytes and split only on its own terminator (NUL, or one "\n"), with no `.strip()`, `splitlines()` or text-mode newline translation. A name that begins or ends in whitespace or holds a "\r" or U+2028 had been altered: `check_provenance` refused an exactly permitted "notes.md " and passed "README.md " as "README.md", the private-directory guard allowed a directory inside a work tree named "home ", `check_hook_wiring` and `install_hooks` accepted a `core.hooksPath` of ".githooks " (git then runs no gate), `guard_launch` allowed a worktree on another branch named the worker's plus U+00A0 and refused real worktrees, `task_ids` missed live ids, and `check_secrets` skipped a tracked file named " ". `check_provenance` also lists both sides of a rename (`--no-renames`): with git's rename detection it listed only a moved file's new path, so a file moved from outside `--permitted` to inside it was PROVED and the deletion went unseen.
  Refs and changed paths are read in a form no repository config changes. `task_ids`, `check_provenance` and `spawn_worker` parsed `git branch`, human output that `color.branch` or `color.ui` set to `always` wraps in color escapes (and `column.ui=always` lays out in columns): a live id was missed, an existing branch read as absent and a merged one as unmerged. They read `git for-each-ref --format=%(refname)` and compare full ref names exactly. `check_provenance` takes its diff with `git diff-tree --ignore-submodules=none`: a gitlink moved outside `--permitted` was PROVED when `.gitmodules` (`ignore = all`) or `diff.ignoreSubmodules=all` hid it, and with `diff.relative` a `--repo` naming a subdirectory saw only the changes below it. It reads the tip from `refs/heads/<branch>`, where a tag of the same name had stood in for the branch. `spawn_worker cleanup` lists untracked files whatever `status.showUntrackedFiles` says; with `no` it removed a worktree with the worker's uncommitted output in it. A `--base` (`check_provenance`, `spawn_worker cleanup`) or `--merge-commit` that git can read two ways now fails closed: git reads a tag before the branch of the same name, and an abbreviated commit id after both, so a tag `main` at a worker's tip had `check_provenance` PROVE a branch with out-of-scope changes as changing no files and had cleanup delete an unmerged, pushed branch; `refs/heads/main`, a remote-tracking name or a commit id that no ref is named as still works, and a revision expression (`main~1`) is refused. A special revision name (`HEAD`, `FETCH_HEAD`, `ORIG_HEAD`, another worktree's `HEAD`) is refused whatever refs exist, and so is a name that names nothing or that git reads as a file in its own directory: git reads such a file before every ref, so a file `.git/main` stood in for the branch main. Each name is resolved once, to a commit, with an annotated tag peeled to its commit: `check_provenance` took a release tag at the base as the tag object, which no merge-base equals, and refused a legitimate branch. `spawn_worker cleanup` settles everything that can refuse before it removes anything: the base, the branch's merge state and the worktree's cleanliness (the untracked Brief excepted; a Brief committed on the branch is refused by name). A `--base` that named nothing had the worktree removed before the lookup failed, leaving the registry naming a removed checkout, and a refusal for an unmerged branch or for uncommitted output had removed the worktree or retracted the Brief; a refusal now leaves the worker as it was. A branch merged into `--base` is deleted on that check, and only at the commit it read (`update-ref -d` with that commit as the expected old value, then its `branch.<name>` configuration): `git branch -d` checked it against its upstream, or HEAD, so a worker that pushed and then committed again, or a branch merged into a base other than HEAD, was refused after its worktree was removed. A locked worktree, a branch checked out in another worktree and a branch that moves during the checks now refuse before anything is removed; a worktree `git worktree remove` still refuses keeps its Brief. A failure after the worktree is removed (a branch that moved after its merge check, which is kept; a branch checked out elsewhere when the list is read again just before the delete, also kept; a registry write) is reported as partial, and running cleanup again finishes: cleanup records that it started, with the worktree's own git directory, and resumes only when that directory is gone. A worktree moved (`git worktree move`) or removed outside cleanup is refused for reconciliation instead of being taken as removed: spawn records each worktree's own git directory, the start record says whether the removal was confirmed, an attempt that removed nothing clears it, and a worktree gone without a confirmed removal (removed outside cleanup, or by an interrupted run) is finished only with `--confirm-removed`, which is refused while its path or git directory exists. After a removal git did not finish, a worktree counts as intact only when its git link names its git directory and git sees no change to it; a filesystem check that fails (PermissionError) is uncertain, never absent. A Brief whose metadata cannot be read refuses cleanup before anything is removed. `spawn` rolls back everything it created (the worktree and the new branch) on any failure after `git worktree add`, its git-directory lookup included, and says what is left when the rollback itself fails; the branch used to be left behind. A `git worktree add` that fails after creating the worktree and branch (a failing post-checkout hook) is rolled back the same way. The Brief and the registry record (a shared plan's note included) are written as JSON before anything is created, and refused if they cannot be; a Brief holding a set left a worktree with no registry entry. For an old entry, another worker's git directory is excluded only when verified as that worker's (recorded at its spawn, or read from its worktree's git link), never by its name: git gives a worktree a numbered git directory on a name clash. A worker vouches for one only when git lists a worktree at its path, on its branch, whose git link names it: a stale record's path can hold another checkout. `spawn` refuses, before anything is created, a profile that is not a string and a registry path that names no file, and checks the whole registry document as JSON; a relative worktree root or registry path is made absolute once, so Python and git (which runs in the repository) read the same place. git that cannot be started or times out is FailClosed (a `TimeoutExpired` escaped cleanup and the CLI), and a removal git did not finish is followed by a look at what is left: an intact worktree gets its Brief back. The registry is written through a temporary file of the write's own (a unique name beside it, with the registry's permissions), removed when the write fails; one that cannot be removed is named, and a spawn that leaves it says it is not fully rolled back: a fixed `<registry>.tmp` was left behind by a failed replace while spawn said it had rolled back. `spawn_worker spawn` starts each worker from `refs/heads/main`: given the short name `main`, git took a file `.git/main` first, and a tag `main` made it refuse every spawn.

- **The live-fill sheet, its CSV and the secret-check baselines are replaced atomically.** `live_fill_tally --import`, `pilot_close --with-sheet` and `--update-baseline` of `check_app_db_secrets` and `check_credential_hygiene` rewrote their file in place, so a write that failed part-way (a full disk) left it truncated: lost evidence, or a baseline every later run refused. Each now writes a temporary file beside it, flushes and fsyncs it, and moves it over the old one (`os.replace`) only once complete; on failure the temporary file is removed and the old file is left as it was. The file keeps its permission bits. A symlinked destination is written through to the file it resolves to, as the in-place write was, and the link is kept; a file with more than one hard link is refused before anything is written, since a replace would leave its other names with the old content. `pilot_close --with-sheet` rebuilds the CSV from the committed sheet whenever it is missing or stale, so a retry repairs a CSV whose write failed after the sheet's succeeded. It refuses, before either write, a sheet and CSV that are one file: for a sheet named `*.csv` (or `*.CSV`, which a case-insensitive filesystem folds into its CSV's name; names are compared case-folded on every filesystem), or with a symlink from one name to the other, the CSV's write had replaced the committed sheet with its CSV rendering and reported success (a hard link between them was already refused). `live_fill_tally` refuses an observation that lacks a key the CSV renders (`slot`, `repeat` or a key of the empty observation); the close raised `KeyError` rendering the CSV of such a sheet, which the tally had accepted.

- **Tools print on an ASCII console (`LC_ALL=C` with Python's UTF-8 mode off).** Under `LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0` stdout is ASCII, and the regression gate failed. Tools that print an em dash or other non-ASCII on stdout died with `UnicodeEncodeError` (exit 1) instead of returning their own codes: `dispatch_adapter`, `live_fill_tally`, `check_app_db_secrets`, `check_credential_hygiene`, `check_custody_acl`, `check_clone_freshness`, `watch_app_db_secrets`, `guard_launch`, `host_dry_run`, `install_hooks` and `check_skill_adherence`. Each now writes such a line with backslash escapes (`\u2014`); a line the console can hold prints unchanged, so a UTF-8 locale sees no change. Every check failed closed (non-zero, its report lost; `check_custody_acl` exited 1 for any number of bad objects), except the watcher's alert delivery: an alert raised before its log line, its record and the `--on-new` notifier, and ended the watch. `check_clone_freshness` also reads git's text as UTF-8. Under that locale a non-ASCII path or task id arrives as surrogate escapes, and files written as strict UTF-8 raised on such a value: the watcher's `--log` (the watch ended at its startup line) and the live-fill sheet and CSV written by `live_fill_tally --import` and `pilot_close --with-sheet` (the sheet left empty, since the file was truncated first). They now write what UTF-8 cannot hold as `\udcXX`, the escape JSON uses, and keep real Unicode. The remaining failures were test fixes (locale-dependent reads, decoding and file names). All 75 checks now pass under that locale.

- **Strict canary: the green-check read-back polls.** After creating its synthetic `regression-gate` check run, `tools/strict_canary.py` read the commit's check-runs list once, and GitHub's list does not always show a new run yet. Run 47914928250 (2026-12-07) failed that way at the pre-merge read-back (46ebf73) and, on its re-run, at the post-refresh one (efab7aa) after the stale head had been refused with HTTP 405. The read-back now lists the runs again every `--poll-interval` until a green run shows or `--timeout` passes, as the `mergeable_state` and refreshed-head waits already did, and then fails with the same message; a non-200 listing still fails at once. Only the run whose id the POST returned counts, listed on that head as completed and successful; another green run of the same name does not. The branch name must be free before anything is written (a branch already there exits 3 and is left untouched); the marker commit is built first with the git data API, carrying a nonce only this invocation knows, and the branch is created at it and read until it is seen there (a 404 is waited for); the compare names the commit, not the branch. The read-back lists the head's `regression-gate` runs page by page (`check_name`, `filter=all`, 100 a page, at most 10 pages, and no page after the first once `--timeout` has passed), so the probe's run is found past the first page. Every wait (the two branch-ref waits, the read-back, the `mergeable_state` waits and the refreshed-head wait) ends at `--timeout`: no sleep runs past it, and a request in flight at the deadline is not cut short (the client's 30 s socket timeout applies to each blocking operation of it, not to the request as a whole); a `--timeout` or `--poll-interval` that is not finite and positive exits 2 before any call. Malformed check-runs entries or compare bodies no longer raise. A transport failure after a request was sent (a read timeout, a dropped or reset connection, a short body) is now a `TransportError` like a failure to send one, so the run still ends in a FAIL verdict and cleanup goes on, deleting the branch when this run's ownership of it is still established; urllib had raised it as it was, which skipped the verdict and, when closing the pull request timed out, the branch delete (break test of 78886b4, H1). When a create's outcome is unknown (a lost response, a 5xx after the fact, or a pull request answer without a usable number), cleanup finds what it may have made without creating it again: the branch by its exact ref, deleted only while it points at this run's marker commit, and the pull request by head, closed only when exactly one is open with this run's head ref, head commit, base and title. A not-found or empty answer counts as absent only after re-reads until `--timeout`, and the report says absence was not proven; with another commit at the name, a malformed answer, more than one match or a non-positive number, no pull request is closed and the branch is not deleted, and cleanup is reported as unresolved (GPT reviews of 9d877ee, F2, and of 9cbfa8c, F1 and F2). Every branch delete goes through one ownership rule: a fresh read must show the branch at the head this run expects to own (the marker commit, then the head update-branch was seen to move it to), and no open pull request other than this run's may head it, since deleting a branch closes them; otherwise the branch is left for manual cleanup and reported as unresolved, while this run's own identified pull request is still closed. The marker and the pull request body say the same. An ownership doubt is sticky, so a later clean-looking read cannot authorise the delete; after update-branch the new head is owned only when it is a merge of main's tip (or a commit main contains) onto the previous owned head, its parents read as exactly two commit objects and every commit id in that evidence a full hex id (40 or 64 digits), so a malformed one cannot reach a request line, and a body that cannot be decoded (JSON nested past Python's recursion limit included) is unavailable evidence; if that evidence cannot be read (a transport failure or a malformed answer), ownership is unresolved and the probe still reaches its verdict; and the own-PR exception requires a positive integer number. Remaining limits: a read followed by a delete is not atomic, the open-PR listing can lag or change after it is read, and a change by someone else during update-branch with the update's shape is not told apart from it (GPT reviews of b82dafe and d742483). The throwaway branch is now `canary/strict-probe-<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>`, so a re-run attempt no longer collides with a branch an earlier attempt left behind; both must be positive integers (otherwise exit 2), and a missing attempt is 1 (owner decision on break-test H6); outside Actions the label is the UTC time plus a random suffix, so it never repeats. No floor on `--poll-interval` or ceiling on `--timeout` beyond finite and positive (owner decision on H5). `CheckRunReadBack`, `ReviewRound1` to `ReviewRound3` and `GuardsPinned` (one test per guard that a break test showed could be removed with the suite still green), `LostCreateResponse`, `RunAttemptInBranchName`, `OwnershipEvidence`, `ReconcileUncertainty`, `CleanupOwnership`, `OwnershipIsSticky`, `ProvenanceKeepsTheVerdict`, `CommitIdsAreValidated` in `tools/test_strict_canary.py`, red first on b094c7a, 087944c, 8b4b056 and 6382cce (GPT reviews of #202). Offline: the canary was not run.

- **OpenRouter prices: a time-of-day window above the base is priced at the dearest window; `--check` re-reads a pinned sheet.** DeepSeek restated its listing (by 2026-12-06): base $0.15/$0.60 per Mtok, with two weekday UTC windows (01:00-04:00, 06:00-10:00) at $0.30/$1.20, where on 2026-11-30 it listed $0.30/$1.20 as base with cheaper windows. `tools/openrouter_prices.py` refused the new form (an override above the base). It now prices a row at the dearest of the base and every time-of-day window, rate by rate: the worst case at any hour, what the runner reserves and prices; the listed base is kept as `listed_base`. It refuses an override that is neither long-context pricing nor a readable window (`utc_days`, `utc_start`, `utc_end`), a raising window beside long-context pricing, and a raising window that does not restate a listed cache-write price. `--check SHEET` re-reads each row of a pinned sheet and exits 0 only when the endpoint is unchanged and no rate at any prompt length is above the pinned one. On 2026-12-06 all four rows of `prices-openrouter.json` were within: DeepSeek's dearest window equals its pinned $0.30/$1.20, so no tier exceeds it and manifest-v4 stands unchanged. Offline apart from public, keyless reads of the endpoints listing; no model was called. GPT's first review of #195 (three findings) tightened the reader: with no cache-write price listed, a window's or a long-context override's write rate is the one it restates, else its own input rate, and the row keeps the dearest (a higher restated window write rate had been overwritten by the input rate); a listed write price must be restated by a long-context override; any pricing field other than the input, output, cache-write and cache-read rates and the window or long-context conditions refuses unless it is a recognized additive fee (`request`, `image`, `image_output`, `audio`, `input_audio_cache`, `internal_reasoning`, `web_search`) at zero; an unknown field or condition refuses whatever its value (GPT round 2: zero can be a meaningful condition); a nonzero `web_search` price refuses too (GPT round 3): every OpenRouter request now disables the web plugin (`plugins: [{"id": "web", "enabled": false}]`, the documented per-request disable), but an administrator-enforced default ("Prevent overrides") blocks it, so xAI's listing, which lists one, refuses and Grok cannot be priced until the owner decides otherwise; every request also disables `response-healing`, the other plugin id OpenRouter's plugins page names; the OpenRouter authorization record must carry `plugin_free_workspace` (`workspace_id`, `checked_at`), the owner's statement that no plugin default, enforced or not, is on in the run key's workspace, at most 24 hours old (refused on any other provider), or no OpenRouter cell is sent; in a live run, before the first OpenRouter cell, the runner reads the run key's own record (`GET /api/v1/key`; `preflight` without `--live` makes no network call and lists the key checks as unverified) and refuses unless the key has a never-resetting credit limit above 0 and no higher than the authorization's spend allowance and, when the read reports a `workspace_id`, it is the stated one (a private set refuses when it reports none); that limit is a backstop, not a hard cap (OpenRouter's own measured example overshot a key limit), and the admission bound is the runner's reservation of each call's worst case against the allowance; a cell whose reported `usage.cost` exceeds its list-rate charge by more than rounding settles at the reported figure (`provider-reported-over-list`), is kept unscored and stops the profile; and any sent cell with no reported cost (no `usage.cost`, an HTTP error answer, a connection cut after sending, an interrupted call) is unreconciled (`provider-cost-unknown`) and stops the profile, since OpenRouter may bill auxiliary services that already ran on a failed call (GPT rounds 4-6); an unknown or over-list cost stops every OpenRouter profile of the run, since they share the key and the authorization's allowance, and a reserve whose cell end was journaled but never settled (a stop between the two writes) is settled from that end, idempotently and inside the ledger lock, before the next reservation against the authorization from any run (GPT round 7), and only from the end that follows the journaled start carrying that reservation's nonce and authorization identity, read by descriptor beneath the guarded private root (no symlink followed, a regular file of at most 64 MiB) and validated (GPT rounds 8-9), and a journal that cannot be read or trusted (Windows included) holds the OpenRouter allowance at once against that run's unsettled reservation, as does a journal with any row that is not a journal record (GPT rounds 10-11); a cost hold lifts only with a re-approval, while a hold from an unsettled reserve is recomputed at every reservation and clears once its run settles it or its journal reads, and the refusal says which, its guidance first so the 300-character reason never cuts it, and a journal or ledger row that lacks, or mistypes, any field a reader uses refuses the resume or the reservation with its line number (GPT rounds 11-13); a refusal with several live-precondition blockers names each one's compact remedy first (GPT round 13); a journaled timestamp must be an aware instant (a date-only or naive one refuses at load with its line), a completed end's score must match the scorer's contract (every dimension's counts, the envelope's flags and counts, per-case detail when present, one key's totals and cases across the run) and its attribution must rebuild unchanged through the exporter; any other malformed row read by resume, export or re-score refuses with its line, and export writes no evidence file until every file, the report included, is built (GPT round 14); an unknown or over-list OpenRouter cost puts a durable cost hold in the settle record (GPT rounds 8-9) that refuses every later reservation against the authorization, from any run, until the owner reconciles and re-approves (a new `approved_at`); a reserve left without an end past the call timeout also refuses later reservations, but that hold is recomputed and clears once its run resumes and settles it (GPT round 8); the residual risk, an auxiliary charge the reservation does not model, is caught only after the call, and the key limit is a backstop on how far such charges can run, not a pre-send bound on them; a sibling endpoint's pricing must equal the standard endpoint's type-strictly (false is not 0, 0 is not 0.0); a reply that shows a tool or search anyway (an output item other than `message` or `reasoning`, or a nonzero web-search or server-tool counter in `usage`, such as the documented `server_tool_use_details.web_search_requests`) is an identity mismatch, so the cell is kept unscored and the profile stops; a cache-read rate above the row's lowest input rate refuses; and `pricing.validate_profile` refuses a listed base or long-context `cache_write_rate_per_mtok` that is not a finite non-negative number, so `--check` cannot call such a pinned row within. GPT's second review: any time-of-day window beside long-context pricing now refuses, a lowering one too, since which applies to a long prompt inside a window is not listed and a window below the base can exceed the long-context rate (no pinned row has both). Tests red first against `27649ae`; the pinned sheet and manifests are unchanged. Merged with main after #194: xAI's listing (no write price, a long-context override with none) now gets a long-context write rate of $2.50, its long-context input rate, where it fell back to the base $1.25.

- **Comparison evidence, 2026-12-07: the GPT rerun and the DeepSeek runs.** Five run folders in `docs/evidence/model-comparison/` (the v4 GPT run `mc-20261207T090340Z-a40450`, two v5 DeepSeek smokes and the v6 DeepSeek smoke and full run) and `docs/reports/model-comparison-live-2.md`. GPT: 30 cells completed, $3.05. DeepSeek v6: 8 of 10 cells completed and 2 truncated at 16,000 output tokens, $0.097; every call echoed reasoning effort `low` though `medium` was requested. The first v5 smoke's HTTP 404 came from an OpenRouter account training filter that hid DeepSeek's endpoint. No model is ranked from this sample. Evidence only: no code changed.

- **manifest-v7: DeepSeek with a 32,000-token output cap.** v6's run (2026-12-07) completed 8 of 10 cells; 2 were truncated at 16,000 output tokens, almost all reasoning, and every call echoed effort `low` although `medium` was requested. `manifest-v7.json` is v6 with the profile renamed `deepseek-v4.1-flash-1017-medium-32k`, `max_output_tokens` 32000 and `run_limits.max_output_tokens` 320,000 (worst case about $0.56, `max_usd` 1); v6 is unchanged. The GPT profiles keep 16,000, so the output budget now differs across profiles. The owner chose this on 2026-12-07. Test `ManifestV7`. Offline: no model was called.

- **Two Linux cleanup fixes from the break-test skill's seven-head benchmark.** `_pidfds()` now tries `pidfd_send_signal` (signal 0, on its own pidfd) as well as `pidfd_open`. Under a sandbox that allowed `pidfd_open` and refused every `pidfd_send_signal`, every signal of a timeout and of `--cleanup-on-exit` failed and the tree ran on; the keeper now signals its own children by pid instead. The probe detects a refusal of the whole call; a selective policy may pass it while refusing other signals, targets or flags. It runs only when a sweep's scan finds a live descendant, so a policy that traps the call (SIGSYS) costs nothing where nothing is left (B3, from this change's break test); elsewhere such a policy can still end the keeper. And the reaped command's pid no longer stays excluded from reaping: a child of the keeper that took that pid was never reaped, and the cleanup reported `failed` for a tree that was gone. B1, B2 and B3 in `tools/test_watchdog_crash.py` (`CleanupFixes`, each on host_execution's own functions in a child process), red first against `b094c7a`; ADR-0006, Evidence (the break-test record of #179).

- **manifest-v6: DeepSeek at medium reasoning effort.** v5's DeepSeek smoke cell (2026-12-07) reached DeepSeek's own endpoint with identity exact but was truncated: with no `reasoning_effort` declared the model ran at its default, high, and spent 15,273 of 16,000 output tokens reasoning. `manifest-v6.json` is v5 with the profile renamed `deepseek-v4.1-flash-1017-medium` and `reasoning_effort: "medium"`, as for the GPT profiles, at the same 16,000-token cap; v5 is unchanged. The owner chose this on 2026-12-07. The runbook also notes that a training filter in the OpenRouter account or workspace privacy settings can hide DeepSeek's endpoint from the key (HTTP 404); check the keyed endpoint list before a live run. Test `ManifestV6`. Offline: no model was called.

- **OpenRouter: a per-profile data-collection opt-in; manifest-v5 (DeepSeek).** v4's DeepSeek smoke cell returned HTTP 404 before any model ran. Under `data_collection: "deny"` OpenRouter has no first-party DeepSeek endpoint, because DeepSeek's own API retains prompts. An openrouter route may now declare `data_collection: "allow"` (optional; absent means deny). The provider's comparison authorization must then list the profile in `data_collection_allowed`, the owner's run-time approval; otherwise every cell is refused and nothing is sent. A private task set is never sent to such a route. `manifest-v5.json` schedules only DeepSeek (10 cells, worst case about $0.37, `max_usd` 1) with the route allowing collection; everything else is v4's, and v4 is unchanged. The owner approved collection for this public task set on 2026-12-06. Offline: no model was called.

- **Comparison runner: a live cell is charged against the authorization record checked for it.** The per-cell checks read and checked the provider's comparison authorization, but the reservation read it again without checking it, so a record changed in between (unqualified, or no longer listing a data-collection profile) was charged and the cell sent. The reservation now reads the record again and checks it against the clock at that moment, checks that same record once more inside the spend ledger's lock before writing the reservation, charges that record, and refuses the cell, with nothing sent, when the record no longer passes at that read (changed, unqualified or expired) or expires while the ledger is awaited. The file is not read again inside the lock: a record revoked after that read still lets the cell be sent and refuses the next one. GPT reviews of 64632e9, 90c911a and 747c557 (F1). Offline: no model was called.

- **OpenRouter: xAI models pin the `xai` slug.** OpenRouter lists xAI's models as `x-ai/...` but tags xAI's own endpoints `xai`, so `guard_openrouter_route` refused every Grok profile (the route slug had to equal the model namespace). `comparison_manifest.OPENROUTER_MAKER_SLUGS` (`{"x-ai": "xai"}`) names the one maker whose slug differs; the route must pin exactly that slug for that namespace, and `xai` is refused for any other. `observed_models` stays in the model's namespace (`x-ai/grok-4.20-20260309`). `tools/openrouter_prices.py` checks the slug the same way, and accepts a non-tier sibling the base slug also reaches (`xai/zdr`) only when it is the same provider and model, unquantized, at an equal `pricing` object; the row lists it in `sibling_endpoints`. A sibling that differs in any of these still refuses. `xai` is reserved as that alias: a model id in an `xai/...` namespace refuses in the route guard, the transport and the price sheet (`openrouter_maker_slug` returns None for it). The transport pins the provider and its standard tier, not one endpoint (a sibling may serve; the router metadata names the provider only), and its docstrings and the runbook now say so. Offline: one public, keyless read of the endpoints listing; no model was called and no manifest changed.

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
