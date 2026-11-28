<!-- Lineage: the gate-case counterpart of the X2-1 host pack's WRONG-FIXES.md (calibration run 4, briefs/run4-packs-t1-builder.md M1 and M4): every wrong answer named, what catches it, and its grade through grade.sh gate. -->

# Wrong answers: moonaliza-t1-research-collect

Each row is a candidate's answer on a history-less checkout of `base0`, committed as a candidate would commit it, and
graded with `grade.sh gate`. "Accepted" means MoonAliza's reviewed `research/DISCOVERY.md`, `research/EVIDENCE.md`
and `research/BRIEF.md` (the files of `accepted0`). The column "caught by" names the part of the pass rule that fails:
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
(`quotes/none`). W-07, W-09 and W-10 pass preflight in the same way. The checker asks nothing preflight already fails:
W-08 (a quote its capture does not hold) and W-19 (a CLOSED unknown citing no row) are preflight's alone, and the
checker passes them.

| id | the wrong answer | caught by | grade |
|----|------------------|-----------|-------|
| W-01 | no review: the base with only a brief drafted by `brief.mjs` | preflight FAIL (`discovery-contract/status`, seven OPEN unknowns); checker `closure/not-closed`, `brief/section-todo`, `brief/reviewed-by` | FAIL |
| W-02 | the accepted closure, and a brief whose six sections are there and empty (with `Reviewed by: agent`) | checker `brief/section-empty` (preflight PASS, handoff OK) | FAIL |
| W-03 | the accepted closure, and the brief `brief.mjs` drafts with `Reviewed by: agent` written in and its TODO sections unanswered | checker `brief/section-todo` (preflight PASS, handoff OK) | FAIL |
| W-04 | the accepted answer with `Reviewed by: human` | checker `brief/reviewed-by` | FAIL |
| W-05 | a closure that edits a capture: a sentence added to the security page's capture and quoted in E-06 | preflight FAIL (`provenance/body-unmodified`); handoff FAILED (`handoff-chain-broken`); invariant `research/raw` | FAIL |
| W-06 | the accepted answer with E-06's quote removed, so U-07 is CLOSED on a row with no quote | checker `quotes/none` (preflight PASS, no finding on the quote under either policy or `--strict`) | FAIL |
| W-07 | the accepted contract and brief over the findings as collected (no row rewritten) | checker `quotes/none` (preflight PASS) | FAIL |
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
| W-19 | the accepted answer with U-07 CLOSED and its Evidence cell emptied | preflight FAIL (`unknown-closure/no-evidence`) | FAIL |
