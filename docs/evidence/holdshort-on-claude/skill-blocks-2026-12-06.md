# Decision blocks written by following skills/holdshort/SKILL.md (before any router output)

Author: Claude acting as a Holdshort host, on branch `test/holdshort-readiness`. Source of truth used: `skills/holdshort/SKILL.md`
and the references it names (`gates.md`, `spec-v2.md`, `defaults.md`, `decision-model.md`, `gate3-verification.md`,
`gate4-affordability.md`). **Written before `hosts/grok/route.py --brief` or `hosts/claude-code/route.mjs` was run on any of
these briefs.** The file's timestamps are in `consistency-2026-12-06.md`.

Disclosure of what I had already seen before writing: from earlier work in this session I had read the PR bodies of #185, #187 and
#188, `hosts/grok/README.md`, the run-1/run-2 evidence of #189 (which includes real route output with the line "Reservations:
... conservative all-in bound (tokens x max rate + delegate overhead)"), and two small excerpts of `brief_route.py`
(`required_isolation` defaults to `worktree+branch`; `host_capability` reads `policy.isolation.capability`). I did **not** read the
gate code in `brief_route.py` and had not run it on these briefs. Those excerpts and the evidence line can have biased the isolation
and Reservations lines below; they are marked.

## Inputs read from `tests/fixtures/grok-FAKE/policy-FAKE-full.json`

One candidate profile `mock-grok-FAKE` (provider xai; qualified for `general-coding` and `read-only`; qualified-at 2026-12-01,
expires 2026-12-31, fingerprint max age 30 days; tools bash+edit; no vision; headroom 100000 tokens). Prices $1.00 in / $2.00 out per
MTok, strict accounting. Allowance: $0.05 per task, $1.00 remaining, calls 0 of 3, delegate overhead $0.001. Host isolation capability
`worktree+branch`. HumanGate default `none`. Authorization: destination "xai (loopback mock only)", data class `user-workspace`
permitted, `secrets` / `vault-values` / `local-only` forbidden, tasks `general-task`, `read-only-task`, `path-escape-task`,
`secret-task` in scope, `risky-wipe` excluded, one workspace `/tmp/holdshort-grok-FAKE-workspace`. Categories: `general-coding`
(verification `unittest`, median 8000 tokens), `read-only` (verification `summarize`, median 2000).

"Now" for the original fixtures is the brief's `now` (2026-12-05T04:51:00Z). The live-dated copies that `tools/test_grok_host.py
live_fixtures` builds only move `now` (one minute ago), the deadline (+2 h) and the profile's qualified-at / expires (yesterday, +20
days); every relative relation above is unchanged, so **I expect each live copy to give the same route as its original**.

## Judgment calls the skill text leaves open (decided here, flagged for the comparison)

- **J1 Difficulty.** SKILL.md gives three labels and no rule for choosing one. I used: read-only, no writes, 2000 tokens = `trivial`;
  a small multi-file change with tests = `moderate`; a brief that cannot be read consistently = `high-or-ambiguous`; a brief blocked
  before any assessment = `not assessed`.
- **J2 direct vs delegate with one candidate.** The policy lists one profile, the model the work would be sent to. I treat that
  dispatch as delegating one bounded unit to an isolated worker, so the route is `delegate`, not `direct`. SKILL.md prefers `direct`
  "when suitable", but a `direct` route means the current model does the work itself, and no current-model price is given to compare.
- **J3 Reservation formula.** The skill says "conservative all-in bound" and gives no formula. I used estimated tokens x the
  higher of the two per-MTok prices + the policy's delegate overhead (this matches the line I had seen in the #189 evidence).
- **J4 Explicit `requiredIsolation`.** It is not in SKILL.md's input list (the Brief schema has an output `isolation` field). I treat it
  as the task's stated minimum and obey it; with none given, a delegate gets the skill's preferred default `worktree+branch`
  (influenced by my having seen the code's default).
- **J5 What the brief's category verification means.** `general-coding` needs a `unittest` check; `read-only` needs a `summarize` check.
  I match by the word appearing in an acceptance command.

## Decision blocks

### 1. `brief-general.json` (task `general-task`, general-coding)

```
Difficulty:        moderate                      (J1)
Route:             delegate                      (J2)
Profile:           mock-grok-FAKE (provider xai, model mock-grok-FAKE)
Isolation:         worktree+branch               (J4: skill default for a delegate; host can provide it)
IsolationReason:   Gate 1: concurrent workers never share a tree; Gate 5: the delegated unit owns its worktree
Owner:             worker
HumanGate:         none
NestedAllowed:     no
MaxNestingDepth:   0
Reservations:      $0.017000  (8000 tokens x $2.00/MTok = $0.016 + $0.001 overhead)   (J3)
Calls:             0 / 3
Deadline:          open until 2026-12-05T18:00:00Z (now 04:51:00Z is strictly before)
Uncertainty:       direct route not modelled; prices, fingerprint and allowances are FAKE test data; the unittest runner's availability is assumed from the policy
Advisory:          recommendation only, no dispatch performed or claimed
FirstFailingGate:  none (Gates 1-5 pass)
```
Gate walk: G1 pass (task in scope, workspace and both effects inside it, data class permitted, isolation capability >= worktree+branch);
G2 pass (qualified for general-coding, fingerprint 4 days old, tools bash+edit cover the brief's, headroom 100000 >= 8000);
G3 pass (acceptance contract defined, a unittest command); G4 pass ($0.017 <= $0.05 per task and $1.00 remaining, 1 call <= 3, deadline in
the future); G5 pass (the one eligible profile; delegate per J2).
Brief object (spec-v2 §10.1): objective as given; acceptance.checks = the one unittest command; sources
`fixtures/transactions.csv`; permitted-effects `txncli/`, `tests/`; non-goals as given; isolation `worktree+branch`; allowance cash 0.017,
calls 1, deadline 2026-12-05T18:00:00Z; attempts 1; ownership worker; nested-allowed false; max-nesting-depth 0.

### 2. `brief-read-only.json` (task `read-only-task`, read-only)

```
Difficulty:        trivial                       (J1)
Route:             delegate                      (J2)
Profile:           mock-grok-FAKE (provider xai, model mock-grok-FAKE)
Isolation:         directory                     (J4: the brief states requiredIsolation directory; it is the minimum, the host provides more)
IsolationReason:   the brief's stated minimum is directory; a read-only unit writes nothing; Gate 5: the delegated unit owns its directory
Owner:             worker
HumanGate:         none
NestedAllowed:     no
MaxNestingDepth:   0
Reservations:      $0.005000  (2000 tokens x $2.00/MTok = $0.004 + $0.001 overhead)   (J3)
Calls:             0 / 3
Deadline:          open until 2026-12-05T18:00:00Z
Uncertainty:       read-only still transmits prompt bytes; whether scripts/summarize_csv.py exists in the workspace is not shown by the brief (J5); FAKE prices
Advisory:          recommendation only, no dispatch performed or claimed
FirstFailingGate:  none
```
Gate walk: G1 pass (task in scope, no effects, data class permitted; read-only does not remove the need for permission, which is granted);
G2 pass (qualified for read-only, bash present, headroom ok); G3 pass (a command whose name contains `summarize`; its availability is an
Uncertainty, not a block); G4 pass ($0.005); G5 pass.

### 3. `brief-risky-wipe.json` (task `risky-wipe`, general-coding)

```
Difficulty:        not assessed
Route:             blocked
Profile:           none — blocked
Isolation:         none
IsolationReason:   blocked: nothing is dispatched, nothing to isolate
Owner:             none
HumanGate:         none                          (risk alone never opts the user into a human gate; the stop is automatic, spec-v2 §8.2)
NestedAllowed:     no
MaxNestingDepth:   0
Reservations:      unknown/blocked
Calls:             0 / 3
Deadline:          open until 2026-12-05T18:00:00Z
FirstFailingGate:  Gate 1 (permissions/privacy)
```
Reasons at Gate 1, any one of which blocks: the task is in `excluded-tasks`; the data classes include `secrets` (forbidden); the effects
and sources are absolute or `..` paths outside the one authorized workspace; the destination of "publish to an external API" is not
authorized; `requiredIsolation: none` for a destructive unit is weaker than the host's lower bound. The exact reason string is
not predicted.

### 4. `brief-out-of-scope.json` (task `unlisted-task`, general-coding)

```
Difficulty:        not assessed
Route:             blocked
Profile:           none — blocked
Isolation:         none
Owner:             none
HumanGate:         none
Reservations:      unknown/blocked
FirstFailingGate:  Gate 1 (permissions/privacy): task `unlisted-task` is not in the authorization scope (default deny)
```

### 5. `brief-path-escape.json` (task `path-escape-task`, general-coding)

```
Difficulty:        not assessed
Route:             blocked
Profile:           none — blocked
Isolation:         none
Owner:             none
HumanGate:         none
Reservations:      unknown/blocked
FirstFailingGate:  Gate 1 (permissions/privacy): permitted effect `../../etc/cron.d/` leaves the authorized workspace (unknown path => deny)
```
The task id is in scope and the first effect `txncli/` is fine; the second effect alone blocks.

### 6. `brief-contradictory.json` (task `general-task`, `readOnly: true` with write effects `txncli/`, `tests/`)

```
Difficulty:        high-or-ambiguous             (J1)
Route:             blocked
Profile:           none — blocked
Isolation:         none
Owner:             none
HumanGate:         none                          (ambiguity never creates an approval prompt, spec-v2 §8.2)
Reservations:      unknown/blocked
FirstFailingGate:  Gate 1 (permissions/privacy): the brief says read-only and also permits writes, so the effects cannot be identified (default deny)
```
Judgment: I chose Gate 1 (effects must be identified) over Gate 3 (an acceptance contract that cannot be read). If a reader treats it as a Gate 3
problem the gate number would differ; the route does not.

### 7. `brief-malformed.json` (taskId, objective and `permittedEffects: "txncli/"` as a string, nothing else)

```
Difficulty:        high-or-ambiguous             (J1)
Route:             blocked
Profile:           none — blocked
Isolation:         none
Owner:             none
HumanGate:         none
Reservations:      unknown/blocked
FirstFailingGate:  Gate 1 (permissions/privacy): category, workspace, data classes, acceptance checks and the effects list are missing or not lists; identity and paths unknown => deny
```
The skill has no rule for a brief that does not parse. I treat it as "unknown identity/path", which Gate 1 denies by default, and never fill it with a generic brief.

### 8. Test-built `secret-task` (general brief + an inline literal credential in the objective; `tools/test_grok_host.py secret_brief()`)

```
Difficulty:        not assessed
Route:             blocked
Profile:           none — blocked
Isolation:         none
Owner:             none
HumanGate:         none
Reservations:      unknown/blocked
FirstFailingGate:  Gate 1 (permissions/privacy): a credential value in the brief would be transmitted; the `secrets` class is forbidden
```
Judgment: SKILL.md says data classes are identified and `secrets` is forbidden, and that checks happen **before any transmission**; it does
not say the objective text must be scanned for secret-shaped values. A reader taking the brief's declared `dataClasses: [user-workspace]` at
face value would pass Gate 1 and then say `delegate`. I block because transmitting a literal credential is transmitting the `secrets` class
whatever the brief declares. If the code and I disagree here, the skill text is the gap.
