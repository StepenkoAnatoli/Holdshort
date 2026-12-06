# Holdshort on Claude: does the skill text agree with the routers? (2026-12-06)

Branch `test/holdshort-readiness`, from `44599894`. A Claude model acted as a Holdshort host: it followed
`skills/holdshort/SKILL.md` (and the references it points to) on each brief, wrote the decision block, saved it, and only then ran the
code. No paid call, no key, no network: both routers only decide.

## Method and honesty notes

| step | when (UTC, 2026-12-06) | file |
|---|---|---|
| skill-derived blocks written and saved | 00:44:42 | [`skill-blocks-2026-12-06.md`](skill-blocks-2026-12-06.md), sha256 `631196ae…baca0` (unchanged since) |
| first `route.py` run on any of these briefs | after 00:44:48 | outputs in [`router-output/`](router-output/) |
| variant predictions written and saved | 00:45:48 | [`variants.py`](variants.py), sha256 `ae321293…0772` (the `VARIANTS` table is the prediction; the script is the only thing run afterwards) |

- **Skill side = one reader.** One model read the skill once; a second reader could decide the five judgment calls (J1 to J5 in the blocks file) differently. The skill text, not the model, is what is being checked: where it left a choice, I say so.
- **What I had seen before predicting** (disclosed in the blocks file): the PR bodies of #185/#187/#188, `hosts/grok/README.md`, the real route output in the #189 evidence (which shows the `Reservations … (tokens x max rate + delegate overhead)` wording), and two excerpts of `brief_route.py` (default isolation `worktree+branch`, the host-capability lookup). That can have biased the Reservations and isolation lines, and variants V18/V19/V23 (the PR text mentions them). The rest was predicted from the skill text alone.
- **Fixtures:** `tests/fixtures/grok-FAKE/` has seven briefs and `policy-FAKE-full.json`. The eighth case is the test-built `secret-task` (`tools/test_grok_host.py secret_brief()`). The live-dated copies came from that file's own `live_fixtures()`.

## Result 1: the eight briefs, skill blocks against `hosts/grok/route.py --brief`

Compared fields: route, profile, isolation, HumanGate, first failing gate, reservation, calls, deadline. "Live" = the copy `live_fixtures()` builds (now one minute ago, deadline +2 h, profile qualified yesterday and expiring in 20 days).

| brief | skill block | code (original) | code (live copy) | agree |
|---|---|---|---|---|
| general-task | delegate, `mock-grok-FAKE`, worktree+branch, none, $0.017000, 0/3 | the same, $0.017000, 0 / 3 | the same | **yes** |
| read-only-task | delegate, directory (brief's `requiredIsolation`), none, $0.005000 | the same, $0.005000 | the same | **yes** |
| risky-wipe | blocked, Gate 1, none, HumanGate none | blocked, Gate 1 (`secrets` class forbidden) | the same | **yes** |
| unlisted-task (out of scope) | blocked, Gate 1 | blocked, Gate 1 (outside the authorization scope) | the same | **yes** |
| path-escape-task | blocked, Gate 1 | blocked, Gate 1 (`../../etc/cron.d/` outside the workspace) | the same | **yes** |
| contradictory (`readOnly` + write effects) | blocked, Gate 1 | blocked, Gate 1 (`brief unusable: contradictory brief`), exit 1 | the same | **yes** |
| malformed | blocked, Gate 1 | blocked, Gate 1 (`brief unusable: brief lacks required fields: …`), exit 1 | the same | **yes** |
| secret-task (test-built) | blocked, Gate 1 | blocked, Gate 1 (`secret-shaped value in the brief`) | the same | **yes** |

**No disagreement on any of the decision fields the task names (route, profile, first failing gate, HumanGate, isolation), on any brief, original or live.** Reservation and calls agree on both delegates.

## Result 2: where the skill block and the code output differ (secondary lines)

| # | difference | which side is wrong, per the skill text |
|---|---|---|
| D1 | **The code never emits the Brief object.** For a `delegate`, SKILL.md says the machine-readable Brief (spec-v2 §10.1: objective, acceptance, sources, permitted-effects, non-goals, isolation, branch-hint, allowance, attempts, stop-triggers, ownership, nested-allowed, max-nesting-depth) "**must** also be emitted". `route.py --brief` prints the 13-line block and writes a decision JSON with no Brief; `grep` finds no `branch-hint` or `stop-triggers` anywhere in `hosts/grok/`. `hosts/claude-code/route.mjs` does emit it. | **Bug (gap) in the code.** Not harmful today (`dispatch.py` builds its own payload from the brief file) but the Grok router is not skill-conformant here, and `hosts/grok/README.md` does not list it among the known limits. |
| D2 | **Difficulty on a blocked brief.** I wrote `not assessed`; the code prints a label (`moderate` for out-of-scope, path-escape and secret, `high-or-ambiguous` for risky-wipe, contradictory and malformed, `trivial` for the read-only brief). | **My misreading** of the format (the enum has no `not assessed`), **plus a gap in the skill**: it names three labels and gives no rule for choosing one (J1). The code's labels for the two delegates (`moderate`, `trivial`) matched my guesses; I cannot tell whether that is the rule or luck. |
| D3 | **Uncertainty line.** The skill asks for "a list of exact unknowns"; the code prints one fixed sentence for every decision (`direct, speculative and nested routes are not modeled…; fingerprints, prices and allowances come from the host policy as given`). My blocks name case-specific unknowns (e.g. whether `scripts/summarize_csv.py` exists). | **Code is thinner than the skill asks.** Mild: the line is true, it just never names a per-task unknown. |
| D4 | **Calls and Deadline on an unusable brief.** The code prints `unknown / unknown` and `unknown`; the policy does give `0 / 3`. | Unspecified in the skill (the format only says `<used / limit>`, `<status>`). Code is cautious; not wrong. |
| D5 | **Exit code.** `route.py` exits 0 for a policy-blocked brief and **1** for an unusable one; the Node router exits 0 for any decided route and **2** for an invalid request. | **Gap in the skill**: it has no exit-code contract. Host choice. |
| D6 | **A literal credential inside the objective.** Both blocked it; I predicted blocked "because transmitting a credential is transmitting the `secrets` class", but SKILL.md and `gates.md` say only that data classes are identified and `secrets` forbidden, with no word on scanning content for secret-shaped values. A reader who takes the brief's declared `dataClasses: ["user-workspace"]` at face value would pass Gate 1. | **Gap in the skill.** The code is stricter than the text, in the safe direction; the skill should say so. The Node router does **not** scan (see Result 4). |
| D7 | **Which Gate 1 reason comes first.** For risky-wipe the brief fails at least four Gate 1 rules; the code reports the data class first. I listed all and did not predict the order. | Unspecified in the skill ("report the first failing gate and reason"; no order within a gate). Fine. |

Nothing in D1 to D7 is an unsafe disagreement: in every case the code blocks or delegates exactly where the skill does. D1 is the one real conformance defect.

## Result 3: 25 boundary variants, skill prediction against `route.py`

[`variants.py`](variants.py) mutates one thing in the policy or brief at a time and compares the predicted route and first failing gate with the code's. Output: [`variants-output.txt`](variants-output.txt), [`variants-result.json`](variants-result.json).

**25 of 25 agree.** They cover: fingerprint age over the limit; per-task cap equal to and one micro-dollar under the bound (equality passes, below blocks); remaining cash equal to and under the bound; deadline equal to now (expires); calls 3 of 3 used; unknown price; missing tool; vision; no acceptance checks; only a non-unittest check; project stop; headroom; wrong qualification; expired fingerprint; host isolation too weak; brief needing a container; forbidden data class; no destination; no authorization block; duplicate profile id; foreign workspace.

Still unspecified in the skill, so not tested as a pass or a block: a fingerprint whose age **equals** `fingerprint-max-age-days` exactly (the skill says "fresh", never where fresh ends).

## Result 4: Node router against Python router

`node --test hosts/claude-code/route.test.mjs` on Node v22.23.5 (the README asks for Node 24, 22 ran fine): **175 pass, 0 fail, 0 skipped** ([`node-test-output.txt`](node-test-output.txt)). The suite tests the Node router against its own policy; it does not touch the Grok router.

The two routers take different inputs (the Node router: a request plus its own `host-policy.json` with Anthropic profiles, estimate-only accounting, a ledger; the Python router: a brief plus the FAKE policy), so the same brief file cannot be fed to both. [`node_vs_python.py`](node_vs_python.py) translates one neutral scenario into each router's own policy and request, runs both, and compares route, first failing gate, isolation and HumanGate. The Node side uses a FAKE policy translated from `policy-FAKE-full.json` (one candidate, same prices, same tools, same capability), with `allowDirect: false` and `candidates: [that profile]` so both routers can only choose between the delegate and blocked.

**21 of 21 scenarios agree** ([`node-vs-python-output.txt`](node-vs-python-output.txt)): baseline; deadline equal to now; unknown price; missing tool; vision; no checks; no unittest check; project stop; headroom; wrong qualification; fingerprint expired the day before and expiring on the brief's own date (equality is expiry in both); host isolation too weak; a brief needing a container; a brief needing only a directory (both give `directory`); `local-only`, `secrets`, and an unlisted data class; no destination; a read-only brief; `uncertainty: high` without opt-in (both stay `delegate`). My first run had two differences, both mistakes of my translation, not of a router: the lead profile shared the delegate's model (so removing that price invalidated the whole Node policy), and I declared the Node profile's `tools` as `true` ("all tools") instead of a list.

On the actual fixture briefs, translated as far as the Node request allows ([`node-on-fixtures-result.json`](node-on-fixtures-result.json)):

| brief | Python | Node | note |
|---|---|---|---|
| general-task | delegate | delegate, worktree+branch | agree |
| read-only-task | delegate, directory | delegate, directory | agree |
| risky-wipe | blocked, Gate 1 | blocked, Gate 1 | agree |
| path-escape-task | blocked, Gate 1 | blocked, Gate 1 | agree |
| unlisted-task | blocked, Gate 1 | **delegate** | by design: the Node policy has no per-task scope list |
| contradictory (`readOnly` with write effects) | blocked, Gate 1 | **delegate** | by design: the Node request has no `readOnly` field to contradict |
| secret-task (credential in the objective) | blocked, Gate 1 | **delegate** | the Node router has no secret-value scan |
| malformed | blocked, Gate 1, exit 1 | no decision: `invalid request: category`, exit 2 | both fail closed; Python outputs a `blocked` block (the skill's required output), Node refuses the input |

Differences by design, none a bug: Node prints Reservations rounded to two decimals (`$0.02`; its Brief carries `0.017`); Node caps the deadline at 12 h from the task's first ledger event; Node's cash is advisory (estimate-only) so it has no per-task cap; Node reads a profile's tools as `true` or a list.

**Verdict: where both routers apply, they agree.** Where they differ, the Node router is the more permissive one (no task scope, no readOnly contradiction, no secret scan, malformed input refused rather than blocked) and the Python router is the one missing a Brief (D1).

## What to do with this

1. **D1** is the only conformance defect: `route.py` should emit the §10.1 Brief for a `delegate`, as `route.mjs` does. Not touched here (stack branches belong to other sessions).
2. **Skill gaps** worth a one-line addition each, owner's call: a rule or example for Difficulty (D2); whether Gate 1 scans brief text for secret-shaped values (D6); where "fresh" ends for a fingerprint.
3. If the Claude Code adapter will ever carry the secret-in-objective case, it needs the scan the Grok router has.
