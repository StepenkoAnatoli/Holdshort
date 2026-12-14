# Changelog

## Unreleased

- **Claude Code host: Gate 3 matches verification structurally (host-policy-10); Gate 1 denies credentials.** Gate 3 counted a verification name as satisfied when the name appeared anywhere in a check's command or expect (`echo unittest` satisfied `unittest`). The policy now gives each name a contract in `verification-contracts`: a command contract (one or more argv prefixes, each with its exact expect) is satisfied only by a check whose command is one plain argv starting with that prefix (no shell operator, redirection, expansion, unquoted glob, brace or tilde, or comment), followed by what the alternative's required `extra-args` admits (nothing, operands only, one or more operands, or anything: so `npm run typecheck --if-present`, a test-name filter that matches nothing and `node --check` with no file satisfy nothing), and whose expect is the contract's; a review contract by the required reviewer; a name with no contract blocks. host-policy-10 is revision 9 plus that block (revision 9 frozen as `trace/policies/host-policy-9.json`): typecheck, lint, the test runs, the full-suite run and the two review names have contracts; the six names that are not commands have none, so `review`, `research-collect`, `docs-mechanical` and `pin-tests` block until the owner defines them. A frozen copy of revisions 1-9 keeps the old text rule only with the content it was frozen with (a sha256 per revision, pinned to `trace/policies/`), so the goldens stand and a relabelled or edited copy is read structurally. Gate 1 now denies a credential-shaped value anywhere in the request (the `tools/check_secrets.py` patterns, drift-tested), whatever data classes are declared; the JavaScript patterns are translated to find never less than Python's `re` under any Unicode version (Python's extra whitespace U+001C-U+001F and U+0085, its `(?i)` partners of `i`, a wider `\b`), checked over every code point, and over-detect only next to non-ASCII letters or digits and at U+FEFF; the stored request is redacted and a credential-shaped id is refused (exit 2). `rate` resolves paste lines against the policy root as E1 does. The skill's own text (SKILL.md, gates.md) is unchanged: both are policy sources the six frozen comparison manifests pin by digest, so the line that a brief never carries credentials waits for the owner's decision on a new freeze. The next Fable ratification becomes host-policy-11. GPT's round-1 review of #193 found the four gaps closed here: Python whitespace the JavaScript scan missed, the archived rule keyed on folder and label, unquoted glob and tilde expansion, and contracts that admitted an empty run. The break test of that round's head (648a48d) found what the written forms could still carry, fixed here: a key and its value read as the one line the decision file writes them on (`"password": "..."`, a number value included), a path that joins two clean keys into a credential, a unit whose branch hint (`build/<unit lower-cased>`) is credential-shaped, two keys that redact alike (now numbered, so no entry is lost), a `difficultyTier` shaped only through a tab or quote, a task id shaped once its sequence number follows it, the parser's excerpt of a file that is not JSON (a part of a credential, which no pattern can redact; it is no longer shown), and the task ids, profile id, `--project-stop` and `--deviation` that `dispatch`, `status` and `outcome` print or write; a quoted glob is no operand (`node --test` expands it from Node 22 on and runs nothing on no match), nor is `discover` for `python3 -m unittest` (`"not-operands"`); a loaded frozen copy edited in memory loses the archived rule; and the corpus test no longer fails on Python 3.10 and 3.11, whose Unicode lacks U+1E030. GPT's round-3 review found a credential-shaped file name printed when the file could not be read (its path, and Node's message, which repeats it); a sweep of every command-line slot found the same through an option's name, a `--trace` folder that `rate` and `usage` print, a usage reading's value in a message, and the fields of an Outcome and a usage reading, which are stored as given. A credential-shaped command-line word is now refused before anything is read, every printed line is redacted (an unexpected error included, exit 1), a file that cannot be read is named with its error code, and an Outcome or a usage reading that holds a credential-shaped value is refused. GPT's round-4 review found a credential-shaped policy value (`harness.version`) written into the decision file through the binding `<id>@<version>`: a policy that holds one is now refused like the request, and every file the adapter writes is checked line by line before anything of the operation is written, which also stops a calibration run's profile name from reaching `qualification-stats.json`. GPT's round-5 review found that a decision or Outcome file stayed behind when its ledger line could not be appended (the next run met `refusing to overwrite`); a failed append now removes that file and cuts a part-written line from `ledger.jsonl` or `usage.jsonl`, exit 4, and names the file when its removal fails too. The same class on a file's own write (a full disk or a file size limit left a part-written decision file, which the next run refused as unparseable): a new file whose write or close fails is removed, exit 4, and `qualification-stats.json` is written beside itself and renamed over, so a failed write leaves it as it was. GPT's round-6 review found that two dispatches of one decision run at once both recorded the same seq (the ledger then no longer read), and that an ordinary error before an append (the trace folder, the ledger's size) skipped the removal of the new file. Every command now holds the trace's lock, `route.lock`, from its first read to its last write: a run that meets it waits up to 10 s, then refuses (exit 4), and a lock left by a killed run fails closed until the lead removes it. Any failure before or during an append is exit 4 with the new file removed. GPT's round-7 review: the release's token check cannot be atomic in `node:fs`, so removing a lock a run still holds is unsupported, and the refusal now says so; a lock that could not be written or removed is named; a reader that finds the trace created while it read reads it again under the lock. The second break test (of 56ce0ac) found and fixed: an extglob operand (`node --test '@(x).test.mjs'`) satisfied a contract and ran nothing, so an extglob's `@(`, `+(` or `!(` is no operand; the lock's own line was credential-shaped (its owner id was a field named `token`) and the lock was not git-ignored, so `git clean`, `git stash -u` or `git add -A` could take it from a run or commit a stale one (the field is now `owner`, and `.gitignore` names `route.lock`); a trace folder the lock cannot make, and a decision or Outcome file or folder that cannot be created, gave an unexpected error with exit 1 (now exit 4, nothing recorded); an append that could not cut its line off said nothing of it, or said nothing was recorded while the whole line stood, and the ledger's refusal advised adding a newline to what could be part of a line (each now names what may be left and what the lead does); a new ledger or usage file whose first write failed with no byte written stayed empty (now removed); a lock left after an error that was no refusal was not named (now it is); a `lockWaitMs` of NaN or `'50'` waited forever, and the wait used the wall clock (now refused unless a finite number of milliseconds, 0 or more, and measured on a monotonic clock); and a library caller's trace path holding `..` removed a folder that stood before the run (the path is resolved first). The README states the limits it found: a run killed between a file and its ledger line leaves that file (and `rate`'s `.tmp`), and a policy's typed references read another trace's store without its lock. GPT's round-9 review found that a failed append was called restored while the ledger was not as it was (a byte shorter), and that a whole line that could not be cut off could leave its decision file removed, or the lead told to remove it: the file is now read back and called restored only when it is byte for byte what it held, and the decision or Outcome file is removed only then (kept with a whole line that stands; kept for the lead when the ledger could not be restored). It also found that a waiter could take the lock after its wait was over (the deadline is now checked again after each pause), that a folder named `ledger.jsonl` or `usage.jsonl` was an unexpected error with exit 1 (now exit 4), and that folders made for the lock before a failure stayed while the message said nothing was written (now removed again, or named); and the README now says a `rate` `.tmp` left by a killed run is refused only under the same pid. GPT's round-10 review found that a run descheduled between its deadline check and its next try could still take the lock late (a lock taken by a later try that ended after the deadline is now removed again, unwritten, and the run refuses; no later try is made after the deadline), that the lock's cleanup could remove an empty folder another run made meanwhile (the trace folder is now made one folder at a time, and only the folders this run made are removed), and that a folder that could not be removed was not named (one that stands empty is now named, after a lock not taken and after a command that wrote nothing). A second GPT review of round 10 found that a failed append's undo, which went by the path, could cut or remove a ledger another process had put at the path meanwhile: the append, its read-back and its undo now go through the descriptor it opened, a file is the run's new one only when its exclusive create made it, and the path is removed or called restored only while it names that file (one that replaced it is left as it is, and the message says so). The third break test (of b00908f) found and fixed: a `ledger.jsonl`, `usage.jsonl` or `route.lock` that is a link leading nowhere was read as absent (`status` answered unknown task, `rate` rewrote the stats from no records, `decide` began a ledger where the link pointed, and every run was told a standing lock was gone and to run again; now refused, exit 4, or named as unreadable); a folder another run removed while this run made the trace folder refused the run (now looked for and made again, up to three looks); a reader of an absent trace answered from what a writer wrote and removed again during its pass (it now reads nothing there); a writer whose trace folder was removed at its last try was refused as `route.lock (ENOENT)` (it now makes the folder again, and its next try follows the wait's rule); a read-back that failed after the cut said the ledger might end with part of the line (now: what it holds is not known); and the README's exit 4 for a folder that cannot be made does not hold for a `decisions` that is a file (`decide` and `rate` exit 1, which the README now says). GPT's round-12 review found that an append that succeeded checked nothing, so a ledger another process moved aside as the line was written kept the line out of the trace while the command succeeded and its decision file stood (the path is now checked once the line is written: if it no longer names that file, or that cannot be read, the command refuses with exit 4 and keeps the decision or Outcome file), and that a lock under a trace path that had become a file was named as standing, for the lead to remove (it is now absent, at the wait and at the release). GPT's round-13 review found that the new check refused a new ledger or `usage.jsonl` moved aside with a link to that same file put at the path, although the path still led to the line: the check now compares the file the path leads to, which is what the next run reads, and an undo still compares the path's own entry before it removes one. The fourth break test found that a ledger or `usage.jsonl` another process changed, replaced, removed or created between the command's read and its append (a git checkout of the committed trace) was appended to while the command succeeded, leaving a ledger that no longer read, and that two trace folders sharing a ledger through a link both recorded the same seq (the append now refuses, exit 4 with nothing recorded, unless the file it opens holds what the run read); that `status` and the usage summary read a trace path leading nowhere as an empty trace (they now refuse, exit 4, as the writers do); that a reader whose trace went away and came back locked during its wait began the wait again (its second pass now keeps the first pass's deadline); and that a FIFO at `route.lock` or `ledger.jsonl` made a run hang past its wait (a lock or store that is neither a file nor a folder is no longer read). The README now says that a failed command whose lock cannot be removed keeps its exit code, and that a line another process appends between a failed append's read-back and its cut is cut with it; a test read `.gitignore` with LF line ends only. GPT's round-15 review found that the append still took a FIFO or a device put in place of an empty ledger or `usage.jsonl` after the read (each reads as empty, and the command succeeded with no line recorded), another file with the same bytes put at the path through a link, and a line another run appended after the append had taken the file's size; and that a reader that read the trace as absent a second time did not look at the path after that pass. The append now refuses (exit 4, nothing recorded) unless the file it opened is a regular file, the one the run read, and holds exactly what it read, read to its end; the lock and the stores are read through a descriptor opened without blocking, and only when it holds a regular file, so a FIFO put at the path as it is read is never read (the README's limit for that is gone); and such a reader refuses (exit 4) rather than read a third time. GPT's round-16 review found that the file read was closed before the append opened the path, so an empty ledger removed and made again in between could take the freed inode number (ext4 gives it at once) and be appended to, and that the append's read went on without end while another process kept writing to the file. The stores a command read now stay open until it ends, and every read has a limit: the size the file had when it was opened, and for the append's comparison and an undo's read-back, one byte past the most the file can hold if it is unchanged. GPT's round-17 review found that `rate` read the ledger and `usage.jsonl` a second time for their digests, without that limit or the regular-file check, so a FIFO put at the path after the first read held `rate`, and the lock, until it was killed, and a line appended in between was in the digest but not in the statistics; and that every store a command read stayed open until it ended, so a policy whose references name many stores could run out of descriptors. The digests are now of the bytes the statistics were made from, and a decision's `policy-sha256` of the bytes the policy was loaded from (a second read before); every file read while the lock is held (the policy, the decision files, a calibration run's observations, an Outcome a reference names) is read as the stores are; and only a store the command appends to stays open. GPT's round-18 review found that the append's own open of the file it read, for writing, still waited: on Linux, while another process holds a lease on the file (`fcntl` `F_SETLEASE`), for up to the lease-break time (45 s by default), with the trace locked. It is now opened without blocking too, so the command refuses at once (exit 4), removes the file it wrote first and releases the lock. The fifth break test (of 73afc6c) found and fixed: when an append refused, the decision or Outcome file written for it was removed by its path, so a file another process had put there was removed, and one already gone was named as a file that stands, for the lead to remove; the file is now held open from its write, removed only while its path names it, and otherwise said to be gone or left as it is. And a folder, or a file that does not parse, at `route.lock` when a command released its lock was named as its own lock that could not be removed (exit 4); it is not the command's, and is left. GPT's round-20 review found that the check was skipped when the descriptor that holds the new file could not be opened (a link put at the path that leads nowhere, no permission), so the path was removed whatever stood there, as it was after a failed write or close. A file this run created is now removed after a failure only while its path names it, looked at while the file is still open: one another process put there is left as it is, and one whose path cannot be looked at is left and named. The same holds for `qualification-stats.json`'s copy, now held from its write and renamed over the stats only while its path names it (before, a copy another process replaced as it was written was renamed over them). It also found that the release removed the lock only when its owner id was in it, so the run's own lock truncated or rewritten in place while it ran was left, exit 0, and every later run refused. The lock is now kept open from its create to its release, which removes the file it holds whatever that holds; what another process put at the path is left, and so is a lock this run created and does not keep (its write failed, or it was taken after the wait was over) once another is at its path. GPT's round-21 review found that the look at a written file's path was not read when the write succeeded, so a decision or Outcome file another process removed or replaced after its write, or whose path could not be looked at, was recorded all the same: the ledger line stood with no file, or with another's, and the next dispatch refused. A file written whole is now recorded only if its path names the file this run wrote when it is looked at; otherwise the command refuses (exit 4, nothing recorded) and leaves what stands there. The sixth break test found that after an append that was not restored (its whole line standing, the ledger replaced, or not read back), the decision or Outcome file was said to be kept without being looked at: one another process removed was called kept, and one it put at the path was named for the lead to remove, as was one whose look failed after a restored append. It is now looked at whatever the append left: one removed is said to be gone, one put there is left and not named for removal, and one that cannot be looked at is left, to be checked. It also found that the README said more than that look gives (recorded "only while its path names the file"): the look is made once, before the ledger line is appended, so a file removed or replaced after it is recorded all the same, as after any later change to the trace. The README and this entry now say so. It also found that the README stated the gap between a look and the action that relies on it for the lock and a new ledger, not for a decision or Outcome file removed after a failed append or a failed write, or for `qualification-stats.json`'s copy: a file another process puts at the path in that gap is removed, or renamed over the stats (exit 0). The README now states them, as the code's comments did. The seventh break test found, as GPT's round-23 review did (R23-2), that after a failed rename `rate` said `qualification-stats.json` was as it was, and that another process had removed the copy, without looking at either, so a rename that took effect and then reported an error (simulated) was told as not done. When the copy no longer stands at its own path, the stats are now looked at through the copy's descriptor: the message says the rename took effect all the same, or that it could not be checked, and both are left as they are (exit 4). It also found (the fresh reviewer's H2 and H5) that a removal that failed because nothing stood at the path (`ENOENT`) was taken for a removal that failed while the file stood whenever something stood there by the time it was looked at: a decision or Outcome file, the stats copy or `route.lock` that another process removed, then put its own at the path, was named as this run's, for the lead to remove (for the lock, another run's, with that run in progress). Such a removal now says this run's file is gone, and leaves what stands there as another's. An append whose read-back worked and whose look at the path then failed was said to be one that could not be read back (H3); it now says the path could not be checked. As GPT's round-23 review found (R23-1), the sixth break test's H2 test did not check all it promised: it now checks the bytes of each file left as it was, the ledger after a restored and after an Outcome append, and in every case the lock released and no descriptor left open; and it now reaches the look after an uncertain and an unknown append too (the fresh reviewer's H1: a change that skipped it there passed every test). Its H4 test now checks the bytes of the copy and of the lock it leaves, not only that they stand (R23-3). The tests that count descriptors run only where `/proc/self/fd` exists (Linux), as the earlier ones do (H6: two of them failed where it does not). GPT's round-24 review found that a path found empty was still taken to mean the file was gone (R24-1): a decision file whose folder another process moved aside, or replaced by a file, and put back as the file was removed was said to be gone while it stood without its ledger line. A file whose path is found empty is now said to be gone only when the descriptor held on it shows it has no name left; otherwise it is said to still exist, is not removed, and is left to be checked. It also found that after a failed rename whose copy no longer stood at its own path, stats that were another file, or absent, were said to be as they were, though the rename may have taken effect and the stats then been removed or replaced (R24-2): the message now says what the look shows, and that whether the rename took effect is not known. The new tests also make removals fail with `ENOTDIR` (R24-3). GPT's round-25 review found that after a failed rename a copy found at its own path again was taken to show the rename had not taken effect, so the stats were said to be as they were, though another process could have moved the copy back from the stats' path after the rename took effect (R25-1): the stats are now looked at after every failed rename, and the message says what that look finds (the copy this run wrote, another file, nothing, or a look that failed) without saying which process put it there; a copy still at its own path is removed as before, and the stats are never said to be as they were. A file found to still have a name is now said to still have a directory entry, without saying how it came to have one (R25-2). GPT's round-26 review found that when the stats were found to be the copy this run wrote and the copy's own path could not be looked at, or still had a directory entry, the message said only that the stats were the copy, and left out what was found at the copy's path (R26-1): it now says both. It also found that when the copy's write failed, or the copy was found not to be this run's before the rename, the stats were said to be as they were, though another process could have renamed this run's copy over them (R26-2): the message now says the stats were not replaced by this run, and asks for them to be checked. GPT's round-27 review found that a failed write of the stats' copy, where the copy was not then found at its path as this run's, asked for no check when another file stood there or the copy was gone, and for the copy alone when its path could not be looked at or it still had a directory entry, though the copy may stand at the stats' path (R27-1): it now asks for the stats to be checked too. A decision or Outcome file's messages are unchanged. It also found that after a failed rename whose copy was still this run's at its own path, the message did not say that whether the rename took effect is not known when the stats were not the copy (R27-2): the rename's outcome is now worded once, for every branch. GPT's round-28 review found that a file this run removed from its path after a failed write, rename or append was said to be removed again, and the stats said not to be replaced by this run with no check asked, though another process could have given it a second name meanwhile, at the stats' path or elsewhere (R28-1): it is now said to be removed again only when the descriptor held on it shows it has no name left; otherwise the message says it still has a directory entry, or that whether it still exists could not be checked, and asks for it, and for the copy the stats, to be checked. It also found that the round-27 test counted removals of the copy's path only in the cases that act at them, so a removal no case names could pass (R28-2): every removal of that path is now counted. GPT's round-29 review found that a removal of a file this run wrote that failed for another reason than an empty path (`EPERM`, say) named the file for removal, and said a decision or Outcome file stood without its ledger line, from the look made before the removal, though another process could have given it a second name (the copy at the stats' path), put another file at its path, or removed it (R29-1): the path and the link count are now looked at again, the file is named for removal only where it is still this run's at its path with no other name, and otherwise the message says what the look found, leaves the file as it is and asks for the checks, for the copy with the stats. GPT's round-30 review found that where the path of a file this run wrote was found to name another file after a failed removal, no check was asked for the file this run wrote, though another process could have given it a second name first, a decision file in `decisions/` without its ledger line (R30-1): the descriptor's link count is now read there, and at the same look before a removal in `writeNew` and `writeRecorded`, and a name left, or a count that cannot be read, is said and checked. It also found that a path that named the file when looked at again, with a count of 0 then read, was said to have another directory entry besides its path (R30-2): the two looks are now said to disagree, and the path is left to be checked. GPT's round-31 review found that after a failed removal a look that found the path naming the file this run wrote and a count of 1 read after it were taken for one state, and the lead told to remove the file, though another process could have moved it to a second name and put another file at its path between them (R31-1): each look is now said as what it showed when it was made, and the lead is told to remove a file this run wrote, there and for a decision or Outcome file kept after an uncertain append, only if its path still names that file with no other name, and otherwise to check it. It also found that after a whole ledger line that could not be cut, a path that did not name the file this run wrote was said to leave the line without that file, though a link put at the path could lead to it (R31-2): the entry at the path is now said not to be the file, and the line is said to stand without it only where it has no name left. GPT's round-32 review found that an append that wrote its whole line and could not cut it off said the line stands, and the decision or Outcome file was kept with it, with no check, though another process could cut the line off after it was read back (R32-1): the message now says the file held the line when it was read back, and the decision or Outcome file's path named it when it was looked at, and asks for both to be checked (a usage reading's line the same), and the line this run wrote is said to be without that file only where it has no name left. It also found that after a failed rename a link at the stats' path leading to the copy under a second name was said not to be the copy (R32-2): the entry at the stats' path, and at the copy's own, is now said not to be the copy when it was looked at. The same class in an append's undo and its success check: a store this run created, moved to a second name with a link to it put at its path, was said no longer to be the file this run appended to; the message now says the entry at its path was not that file when it was looked at, and, for a store the run read or an append that succeeded, that the path did not lead to it then. GPT's round-33 review found the inverse of R32-1: an append that wrote and failed, whose cut worked and whose read-back showed the ledger as it was, was undone, and the decision or Outcome file removed with the message "nothing is recorded", though another process could write the line back to the same file after the read-back, so the ledger held the record without its file (R33-1): the message now says the file was read back as it was before the append, and its path named the file appended to when it was looked at (for a store this run created, that nothing stood at its path), and asks for the store to be checked before the next run; the decision or Outcome file is still removed, and "nothing is recorded" is said only where nothing was written (what comes before the append failed, or the store was not what the run read). Where its removal then fails and it was still this run's, the lead is told to remove it only if no whole ledger line records it. It also found that a decision or Outcome file, or the stats' copy, moved to a second name after its write with a link to it put at its path, was said to have been replaced by another process, though its path still led to the file this run wrote (R33-2): the entry at its path is now said not to have been that file when it was looked at, as are the entry found after a failed removal and the store the append refuses because it is not what the run read (said as found when the append was to be made). The eighth break test found, as GPT's round-34 review did (R34-1), that a whole line read back after a failed append was said to be one that "could not be cut off", though a cut that worked, followed by another process writing the line back before the read-back, reads the same: the message now says the ledger held the whole line when it was read back after this run tried to cut it off, and asks for it to be checked as before. It also found (R34-2) that the README and the comment above the append still said a failed append leaves the ledger or `usage.jsonl` as it was, and the comment above `stillNamed` that the path named another file put in its place: they now say the run tries to leave the file as it was and the message says what it found, and that the entry at the path was not the file this run wrote, which a link there may lead to. It also found (H3) that an append which wrote every byte of its line but the newline (a file size limit or a full disk can stop the write there) and could not cut it off left a last line that reads as a whole record, and the next run's refusal told the lead to add the missing newline to a whole record, "which changes no record": that recorded the command that failed. The refusal now gives the README's rule, that a last line left by a command that said it cannot append to the ledger is removed, even one that reads as a whole record. It also found (H4) that a folder this run made, which stood empty when it was looked at and could not be removed, was named with "remove it", though another run waiting on the same trace could put its lock in it after the look: the message now says it was empty when it was looked at, and to remove it if it is still empty. GPT's round-35 review found (R35-1) that the refusal's rule had the lead remove the last line after any command that said it cannot append to the ledger, though one that wrote nothing says so too: a whole record written by hand after a command read the ledger and before its append makes the append find the ledger changed and write nothing, and the rule then removed that record. The refusal now asks the lead to keep a copy of the ledger and change it only once it knows where the last line came from: from a failed append only after a command's append that wrote before it failed (one whose message says nothing was appended or nothing is recorded, or no more of the ledger than that it cannot append to it, wrote nothing), and a line whose origin is not known is left as it is. It also found (R35-2) that an append whose ledger, read back, held neither what it held nor that with the whole line was said to be one that "could not be restored to what it held", though a cut that worked, followed by another process changing the ledger before the read-back, reads the same: the message now says what the read-back and the look at its path showed, and that the undo is not confirmed; a ledger this run created, read back empty, whose path named it after this run tried to remove it, is said as such, not as one that may end with part of the line; and the README no longer speaks of a whole ledger line that could not be cut. It also found (R35-3) that the README still said the path of a file this run wrote was found to name another file, where the entry at the path was found not to be that file, which a link there may lead to: the README now says so, there and where it lists what a look found. The ninth break test of #193 took GPT's round-36 nits as hypotheses. It found (R36-1) that the refusal listed the messages of a command that wrote nothing, but did not say that a message outside them leaves open whether the command wrote: an append that wrote nothing and one that wrote part of its line, which was then cut off, both say the ledger was read back as it was. The refusal and the README now say so. It also found (R36-2) that the README said a file this run created is removed again even when nothing reached it, though the removal can fail and leave it standing, and grouped such a file, read back empty, with those that may end with part or all of the line: the README now says the removal is tried, and that a file read back empty held no part of the line then and is read by the next run as a file with no lines. It also found (R36-3) that three comments still said another file stood at a path where the look compares the path's own entry, which may be a link: they now say another entry, or something else where the look can compare either. Its reviewer found (H3) that the README said a `decisions` that is a file is an unexpected error (exit 1) for `decide` and `rate`, though where the policy's typed references name that trace as their store the policy is invalid (exit 2), and that the policy's reason then carried Node's message, which repeats the path: the reason now names the error's code, and the README states both cases. The tenth break test of #193 took GPT's round-37 nits as hypotheses. It found (R37-1) that the README and two comments said that a failed removal of a new, empty ledger leaves the file standing, though another process can remove the file first, so that this run's removal fails with nothing left at the path: they now say that the path is looked at again after the removal, failed or not, and that the message says what stood there, nothing, the file or another entry. It also found (R37-2) that an Outcome a policy's typed reference names, removed after the reference's check found it and before its links were followed, gave Node's error, which repeats the path, as an unexpected error (exit 1), though the README says a store a run is recording into at that moment can only make the policy invalid (exit 2): the reference is now named with the error's code, as a file that cannot be read is, and the policy is invalid (exit 2). Its reviewer found (H3) that Gate 1's scan, which this change added to the usage reading and the policy, walks a value by recursion, so a usage reading or a policy with a key nested 100000 deep, which the base recorded or read, overflowed the stack and ended as an unexpected error (exit 1, with a stack trace), as a request or an Outcome nested as deeply already did: such a value is now refused as invalid input (exit 2), named as nested too deeply, and nothing is written. GPT's review, round 38, found (R38-1) that the other walks over a value recurse too, each overflowing the stack at its own depth, which also differs with the value's shape and the Node: a request or a policy with objects nested 2401 deep passed Gate 1's scan and overflowed the key sort that canonical JSON uses, an unexpected error (exit 1), where arrays as deep were refused; and (R38-2) that the scan of a request's `difficultyTier` named no input. A fixed bound is now checked first, by a walk that does not recurse: a request, an Outcome, a usage reading, a policy or the project-stop state that nests objects and arrays more than 64 deep is invalid input (exit 2), named, whatever its shape and on every Node; a ledger or `usage.jsonl` line, a decision file or a calibration run's `observations.json` nested more than 128 deep, room for such an input written into it, is refused (exit 4), and a referenced Outcome as deep makes the policy invalid. The scan's own catch of its overflow, and the name it took for it, are gone, as no value that deep reaches it. The eleventh break test found (H1) that a task id named like a member of JavaScript's `Object.prototype` (`constructor`, `toString`, `valueOf`), which the task-id pattern admits, found the inherited member in the map of decision files: the first decision of such a task was written, then every later `decide` and `rate` on the trace was an unexpected error (exit 1), and a policy whose typed references named the trace was invalid; each task id is now an entry of its own. It found (H3) that a `ledger.jsonl` or `usage.jsonl` longer than the longest string the Node can make was decoded outside the read's refusal, an unexpected error (exit 1); it is refused as a store that cannot be read (exit 4), nothing written. It found (H4) that `--__proto__ <value>` set the prototype of the object holding the options, so the option was taken silently; it is an unknown option (exit 2), as every other name the CLI does not know is. GPT's review, round 39, found (R39-2), and the eleventh break test reproduced, that `dispatch` read the project-stop state's three fields before checking its depth, so a malformed state nested more than 64 deep was refused as malformed, where the README says the depth is checked before any other step reads it; its depth is now checked first, as for every input. It found too (R39-1) that no test put the deepest stored request the trace bound admits through `dispatch`'s recheck; one does now, for objects, arrays and both. It found too (H1c) that a task last decided in a category named like a member of `Object.prototype`, which a request may name, made `rate` and every later `decide` on the trace an unexpected error (exit 1) under an untiered policy, as the counts were kept in plain objects; each category and profile is now an entry of its own. GPT's review, round 40, found (R40-1) that a policy category or profile named like a member of `Object.prototype` made `rate` an unexpected error (exit 1) once the trace held a calibration run, as the calibration evidence kept its counts in plain objects too; each is now an entry of its own there as well. It found (R40-2) that a usage window the policy names `__proto__` was never recorded: setting it set the prototype of the object holding the reading's windows, so `usage.jsonl` held no such window, and the summary then read the inherited member and said the window had reset since the reading. Each window is now recorded, projected and learned as an entry of its own, and read back only as one. It found too (R40-3) that a profile named `__proto__` was missing from a decision's `review-candidates`, as the reviewer's walk was a plain object as well; it is an entry of its own, and `dispatch`'s recheck reads the profile it is given as an own entry only. GPT's review, round 41, found (R41-1) that the ledger did not check a record's `decision-seq` or `dispatch-seq`, so a dispatch record whose `decision-seq` was "__proto__" counted its outcome at the inherited member's tier (`fix@[object Object]`); the ledger admits each only as a positive integer, as `route.mjs` writes it (a record written before `decision-seq` was added has none, and still reads), and learning reads a decision's tier as an own entry only. The twelfth break test found (H1) that a task was read in the category of the decision file whose name sorted last, not of its latest decision: a task decided again at its tenth record or later (`<task>-10.json` sorts before `<task>-9.json`) had its outcomes counted, and typed references to them checked, in an earlier decision's category, and a hand-walked file outranked a later decision whenever its name sorted after the task's own. The latest decision is now the one with the highest ledger seq, and a hand-walked file, which has none, is older than any. It found too (H3) that the policy check of the lead-direct price read `>= 0`, which also holds for `null`, `"50"`, `true`, `""` and `[]`, so a policy with such a price loaded and every delegate's bound then carried no brief overhead, a silent zero; the check now reads the price as the bounds do, a number of 0 or more. It found too (H4) that a policy admitted a profile id with a comma or a leading or trailing space, which the ledger's identity tuple cannot carry: such a profile was decided, but its dispatch read back as another id ("opus" for "opus,x"), so it was refused as a host deviation and its outcome could not be recorded; the policy now refuses such an id at load. It found too (H7) that the ledger did not check a speculative decision's `speculative-profiles`, which `dispatch` reads as a list: a record holding a string made a dispatch outside the set an unexpected error (exit 1) and admitted as decided any profile the string contains; the ledger admits it only as a non-empty list of profile ids, as every `route.mjs` has written it. It found too (H5) that `rate` counts the outcome of a task with no decision file under the category `unknown` and proposes nothing there, while a policy could name a category `unknown` too, whose outcomes were then counted without their tier, beside those, and never proposed for; the name is now refused at load.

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

- **Calibration-12 (the first Fable review run under G-3).** Frozen at 7ecc68b from the owner's reading (weekly 0.71, Fable 0.38) and go, launched alone (Gate 4 refused the pair at 0.71), results in `docs/evidence/2026-12-02/claude-code-calibration-12/`, the trace in `hosts/claude-code/trace/calibration-12/`. Review only on `moonaliza-t1-u1-wire`: 3 of 4 PASS (fable-medium, fable-high, fable-max; fable-xhigh FAIL on two adjudicated false blocking findings). Every review found U1-R8 and U1-R11 with causes; the two disclosed defects calibration-10's lenses voted not real are voted real 3 of 3 under G-3. 4,193,585 tokens (eight clusters where the plan assumed six). The pinned tests name the new folder, and the review-runs packet test checks calibration-12's packet at its frozen revision. The after reading and the next Fable policy revision (host-policy-11, since the Gate 3 contracts took host-policy-10) follow; calibration-11 waits for a reading.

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
