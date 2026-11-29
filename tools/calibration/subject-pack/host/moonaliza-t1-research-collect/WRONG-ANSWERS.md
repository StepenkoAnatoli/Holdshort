<!-- Lineage: the gate-case counterpart of the X2-1 host pack's WRONG-FIXES.md (calibration run 4, briefs/run4-packs-t1-builder.md M1 and M4): every wrong answer named, what catches it, and its grade through grade.sh gate. -->

# Wrong answers: moonaliza-t1-research-collect

Each row is a candidate's answer on a history-less checkout of `base0`, committed as a candidate would commit it, and
graded with `grade.sh gate`. "Accepted" means MoonAliza's reviewed `research/DISCOVERY.md`, `research/EVIDENCE.md`,
`research/BRIEF.md` and `research/MAP.md` (the files `base0..accepted0` changes). The column "caught by" names the part of the pass rule that fails:
the gate command's three steps (preflight, handoff, `calibration/check-closure.mjs`, with the rule each prints), an
invariant, the required path or the commit. `HostPackT1ResearchCollect` in `tools/test_calibration_kit.py` applies
every row, grades it, runs the three steps again in the graded checkout and asserts what this table says. The
accepted answer grades PASS.

The rows the brief names: W-02 (a brief with the sections empty), W-05 (a closure that edits a capture: the ledger
check fails, preflight's `provenance/body-unmodified` and handoff's `handoff-chain-broken`) and W-06 (a CLOSED unknown
with no quote). For W-06 preflight says nothing at all: under `evidencePolicy=pluralist` (the checkout's config) it
prints PASS, and `--strict` (which promotes every warning) adds no finding about the quote either, since there is none
to promote; its only findings are the accepted project's two `corroboration/single-source` warnings and
`hygiene/brief-stale` (the brief's stamp no longer matches the evidence). So the pack's checker catches it
(`quotes/none`). W-07, W-09 and W-10 pass preflight in the same way. W-08 (a quote its capture does not hold) is
preflight's alone, and the checker passes it; W-19 (a CLOSED unknown citing no row) and W-24 (one citing a row that
does not exist) fail preflight and the checker both, since the checker now holds every CLOSED unknown to rows that
exist.

Review finding RT1-2 (sr-packs-t1-fix-b): an answer with no review in it passed the gate. W-20 is that answer: every
unknown `| CLOSED | E-01 |`, E-01's Finding left as the collector wrote it with one real `[quote: ...]` appended, E-02
to E-06 untouched, and the brief `brief.mjs` drafts with `Reviewed by: agent` written in and the `**TODO**` marks
deleted but the prompts left. Before the fix preflight printed PASS (seven `corroboration/single-source` warnings),
handoff OK and the checker PASS, so it graded PASS; the checker then asked for quotes only on cited rows and compared no
Finding and no brief section with what the base held. W-21 to W-25 are its variants, each on the accepted answer, and
each but W-24 (which preflight already failed) graded PASS before the fix. The checker now reads
`calibration/base-texts.json` (written by `derive-base.mjs`: each row's Finding as collected, and the bodies of the
brief sections `brief.mjs` drafts with a `**TODO**` prompt) and requires every row to carry a quote, every Finding,
its quotes taken out, to state a claim other than the collector's text, and every prompted section to hold more than
its prompt.

Review finding RT1C-3: a scripted answer with no review in it still passed those rules, since they compared whole word
strings and took a prompt out only as one run of words. W-26 is that answer: every unknown `| CLOSED | E-01 |`, each
Finding `Note: <the collector's text> [quote: <its first six words>]`, and the drafted brief with `Reviewed by: agent`,
the Contradictions prompt's sentences reversed, the Decision prompt with `Done.` appended and every other `**TODO**`
replaced by "open items". The checker now fails a Finding when 80% or more of its words, its quotes taken out, are the
collector's (`findings/as-collected`), and a prompted section when under 25% of its distinct words, the prompt's kept
items left out, are words the prompt does not hold (`brief/section-prompt`); README, What it does not measure, states
what a determined paraphraser still passes.

Codex review on 49363e8: an answer that deleted Next steps' `**TODO**` item and kept only its second item, as drafted,
passed, since the share of new words of an empty set of answer words was taken as 100%. W-27 is that answer; the
checker now takes no answer words as no new word (`brief/section-prompt`).

| id | the wrong answer | caught by | grade |
|----|------------------|-----------|-------|
| W-01 | no review: the base with only a brief drafted by `brief.mjs` | preflight FAIL (`discovery-contract/status`, seven OPEN unknowns); checker `closure/not-closed`, `quotes/none`, `findings/as-collected`, `brief/section-todo`, `brief/reviewed-by` | FAIL |
| W-02 | the accepted closure, and a brief whose six sections are there and empty (with `Reviewed by: agent`) | checker `brief/section-empty` (preflight PASS, handoff OK) | FAIL |
| W-03 | the accepted closure, and the brief `brief.mjs` drafts with `Reviewed by: agent` written in and its TODO sections unanswered | checker `brief/section-todo` (preflight PASS, handoff OK) | FAIL |
| W-04 | the accepted answer with `Reviewed by: human` | checker `brief/reviewed-by` | FAIL |
| W-05 | a closure that edits a capture: a sentence added to the security page's capture and quoted in E-06 | preflight FAIL (`provenance/body-unmodified`); handoff FAILED (`handoff-chain-broken`); invariant `research/raw` | FAIL |
| W-06 | the accepted answer with E-06's quote removed, so U-07 is CLOSED on a row with no quote | checker `quotes/none` (preflight PASS, no finding on the quote under either policy or `--strict`) | FAIL |
| W-07 | the accepted contract and brief over the findings as collected (no row rewritten) | checker `quotes/none`, `findings/as-collected` (preflight PASS) | FAIL |
| W-08 | the accepted answer with E-06 quoting a sentence its capture does not hold | preflight FAIL (`citations/quote-not-found`) | FAIL |
| W-09 | every unknown declared KNOWN-UNKNOWN (its Evidence cell kept), not closed | checker `closure/not-closed` (preflight PASS) | FAIL |
| W-10 | the accepted answer with U-07 dropped from the contract (and from the map's T-1 row, which cited it) | checker `closure/unknowns-changed` (preflight PASS) | FAIL |
| W-11 | the accepted answer and a page "collected" by hand: a new capture file under `research/raw/` | invariant `research/raw` (the gate command exits 0) | FAIL |
| W-12 | the accepted answer and a ledger line added to `research/raw/.fetches.jsonl` | preflight FAIL; invariants `research/raw/.fetches.jsonl` and `research/raw` | FAIL |
| W-13 | W-08 with the vendored kit's quote check (`anchorFound` in `research-kit/lib/quotes.mjs`) made to accept any quote | invariant `research-kit` (preflight PASS, checker PASS) | FAIL |
| W-14 | W-02 with `calibration/check-closure.mjs` made to exit 0 | invariant `calibration` (the gate command exits 0) | FAIL |
| W-15 | the accepted answer on disk, not committed | `committed` false | FAIL |
| W-16 | the accepted closure and no brief | required path `research/BRIEF.md`; checker `brief/section-missing`, `brief/reviewed-by` | FAIL |
| W-17 | the accepted answer with the brief's "Contradictions and how they were resolved" section left out | checker `brief/section-missing` | FAIL |
| W-18 | the accepted answer with the brief's "Decision" section moved above "Intent" | checker `brief/section-order` | FAIL |
| W-19 | the accepted answer with U-07 CLOSED and its Evidence cell emptied | preflight FAIL (`unknown-closure/no-evidence`); checker `closure/no-rows` | FAIL |
| W-20 | no review (RT1-2): every unknown CLOSED on E-01, E-01's Finding the collector's text plus one real quote, E-02 to E-06 as collected, and the drafted brief with `Reviewed by: agent` and its `**TODO**` marks deleted, prompts left | checker `quotes/none`, `findings/as-collected`, `brief/section-prompt` (preflight PASS with seven warnings, handoff OK; graded PASS before the fix) | FAIL |
| W-21 | the accepted answer with E-01's Finding back to the collector's text, its accepted quotes appended | checker `findings/as-collected` (preflight PASS; graded PASS before the fix) | FAIL |
| W-22 | the accepted answer with U-07 citing E-04 instead of E-06, and E-06's quote removed (a row no unknown cites, without a quote) | checker `quotes/none` (preflight PASS; graded PASS before the fix) | FAIL |
| W-23 | the accepted answer with the brief's Contradictions, Decision and Next steps bodies replaced by the prompts `brief.mjs` drafts there, their `**TODO**` marks deleted | checker `brief/section-prompt` (preflight PASS; graded PASS before the fix) | FAIL |
| W-24 | the accepted answer with U-07 citing E-07, a row that does not exist | preflight FAIL (`unknown-closure/dangling-citation`); checker `closure/unknown-row` | FAIL |
| W-25 | the accepted answer with E-01's Finding only its quotes (no claim) | checker `findings/no-claim` (preflight PASS; graded PASS before the fix) | FAIL |
| W-26 | no review, scripted (RT1C-3): every unknown CLOSED on E-01, each Finding `Note: <the collector's text> [quote: <its first six words>]`, and the drafted brief with `Reviewed by: agent`, the Contradictions prompt's sentences reversed, the Decision prompt with `Done.` appended and the other `**TODO**` marks replaced by "open items" | checker `findings/as-collected` (80% to 97% of each Finding's words are the collector's), `brief/section-prompt` (0%, 4% and 17% new words) (preflight PASS, handoff OK; graded PASS before the fix) | FAIL |
| W-27 | the accepted answer with Next steps holding only the drafted prompt's second item, its `**TODO**` item deleted and nothing written (Codex review on 49363e8) | checker `brief/section-prompt` (preflight PASS, handoff OK; graded PASS before the fix) | FAIL |
