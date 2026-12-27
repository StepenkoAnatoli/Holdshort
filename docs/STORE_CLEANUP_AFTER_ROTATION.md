# Store cleanup after credential rotation — scrubbing baselined digests

The app-DB baseline (`tools/app_db_secrets_baseline.json`) silences digests by
*subject* (sha256 of the matched string), never by value. After a rotation the
underlying value is dead, but the digest row must not be deleted blindly: if
the store still holds the text, pruning re-arms the alert and the next commit
fails. This procedure decides per digest, with the check itself as the oracle.

## What a row says

A row passes one exact string at rest in this machine's stores: its key is the sha256 of the whole string. It never
passes a store that a commit holds. Each row has a `status` and an expiry. From the day after it, every run of the
check on this machine names the row (`EXPIRED ROW ...; triage it`) until it is triaged once more. The watcher
(`tools/watch_app_db_secrets.py`) names it too, once in each run, and so it does an `unproven` one that it meets. The
exit code does not change, so a date never refuses a commit; a string with no row does, as before. `--update-baseline`
adds rows for strings that have none and changes no other. Two runs that write the baseline wait for each other (a lock
on `tools/.app_db_secrets_baseline.json.lock`, which stays there and is ignored by git). One row is triaged again by
name:

```bash
python tools/check_app_db_secrets.py --update-baseline --row <first 8 digits> --status revoked --note "revoked <date>"
```

It gets new dates; without `--status` or `--note` it keeps the ones it has.

| `status` | Meaning | Expires after at most |
|---|---|---|
| `fixture` | A string our own tests build | 366 days |
| `revoked` | A credential that was revoked; the text is still in the store | 366 days |
| `unproven` | No record that it was revoked. **It may still be valid**, and every run of the check that meets it says so | 90 days |

A note says why the string is known. It never names a digest: a public note that calls one "the live token" tells a
reader which to look for. The check refuses a note with 8 hex digits in a row, and a row without a status or an expiry.
The 13 rows that were `unproven` on 2026-12-25 (10 GitHub fine-grained tokens, 1 Anthropic key, 2 other `sk-` keys), all
in the stores since before the check was introduced (2026-10-11), are `revoked`: the owner reported it on 2026-12-26. They
expire on 2027-12-27.

Remove a private key from a store rather than triage it: a row for one in a long record can stop passing when SQLite
reorganises the database, because the bytes of a page then stand inside the key's text. The check refuses it again.
The same can happen to the row of a quoted header (`-----BEGIN ...` with no key behind it) where 40 or more characters with
a small letter, a capital and a digit, a long path for one, come to stand close behind it. A commit id or a digest does not
do that.

## 0. Preconditions (in order)

1. The rotation is finished per `docs/CREDENTIAL_ROTATION_RUNBOOK.md` §3 —
   replacement proven in use (§5.2), old value revoked **at the provider**
   (invariant 2: revocation is the only invalidation; deleting a copy is cleanup).
2. `python tools/run_regression.py` is green before you start, so a red end
   state is attributable to this procedure.

## 1. Per-digest disposition loop

For each digest row, back the baseline up first (`cp` to a timestamped copy
outside the repo), then classify:

| Case | Meaning | Action |
|---|---|---|
| A. Revoked and gone | Value revoked; app store no longer holds the text (expired by retention, thread deleted via the app's own data controls) | Prune the row (§2), re-run the check: exit 0 confirms |
| B. Revoked but retained | Value revoked; the text is still in a live transcript the app owns | **Keep the row**, and triage it with `--row ... --status revoked --note "revoked <date>; retained text, inert"` — the baseline now documents a dead secret, not a live one |
| C. Fixture fragment | `status` is `fixture`: a string our tests build, or a part of one | Prune only if the fixture text changed AND the re-run stays green; otherwise keep — our own rendered test output still trips the scanner by design |
| D. Live or unknown | `status` is `unproven`: underlying value not proven revoked, or provenance unclear | Do not touch. Rotate first (runbook §3), then re-enter this loop |

Never prune to turn a red check green. A prune is valid only with a green
re-run as proof (§2).

## 2. The prune-and-prove step (one digest at a time)

```bash
cp tools/app_db_secrets_baseline.json /tmp/app_db_baseline.bak-<date>
# remove exactly one digest row with python -c (keyed edit, no retyping):
python -c "import json; p='tools/app_db_secrets_baseline.json'; d=json.load(open(p)); d['digests'].pop('<full-digest>', None); json.dump(d, open(p,'w'), indent=2)"
python tools/check_app_db_secrets.py   # exit 0 = case A confirmed, move on
```

- Exit 0: the store no longer holds that string. Done with this digest.
- Exit 1 naming the same digest: the text is still in the store — restore the
  row from backup (or re-add with a case-B note) and stop pruning it. Do NOT
  edit the app database to force the green: the app owns it and is usually
  running (runbook §4). The supported levers are the app's own data controls
  plus retention; rotation already made every retained copy worthless.

## 3. Close-out

- Every kept row says what it is (case B or C) in its `status` and note, with the
  revocation date.
- Full gate green: `python tools/run_regression.py` → all checks PASS.
- Commit the baseline with an audit-style message naming each pruned digest's
  prefix, its case (A/B/C), and the revocation evidence — same discipline as
  `tools/credential_hygiene_baseline.json` §5.3.

## 4. Blind spots (stated, not solved here)

The check scans the app stores on *this* machine only. Other checkouts,
backups, exports, shell history and any other machine are the runbook §4
manual cover and are verified by class-counts there, never by this baseline.
A revoked value in an old archive is already inert; a live value anywhere
else restarts this whole procedure at §3 of the runbook.
