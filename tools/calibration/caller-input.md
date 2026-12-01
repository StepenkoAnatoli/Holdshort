<!-- Lineage: G-3 (classification.md, "Rules the runs produced"), the judging change of
docs/orchestration/2026-11-30-fable-recalibration/HP9-DECISIONS.md. The decision put the declaration in each pack
manifest; it lives in the protocol instead because the shared pack's manifest is pinned by the frozen Gemini comparison
plan (tools/gemini_adapter.py refuses a changed manifest), and the shared pack is the one every host onboards with. -->

# Caller input per review pack

A run with a review case declares its pack's caller input in the protocol, `classification.caller_input`, before the
freeze: copy the pack's JSON block unchanged, from below or, for a host pack, from `subject-pack/host/caller-input.md`. `run.template.js` refuses a review case without it, and puts the
same text into the review, grader and lens prompts; the classification's prong 2 reads it (G-3). A run without a review
case records `null`.

Each entry is `{name, type, admissible}`: a parameter or injected dependency of the module's public API (several may
share an entry), its declared type, and the values it admits. Rules for writing one:

- Declare from the API's declared types, or from the specification's stated domain where the specification defines
  one. Any value the declaration admits is admissible, whether or not the specification names a caller that passes it.
- Name no particular value. The text goes to the reviewers and the lenses, so an example value can point at a defect.
- Never derive it from a pack's list of known defects, and never give that list to the lenses: it is an answer key.
- A change to a pack's declaration is made before a freeze, never after a grade; runs judged under different
  declarations do not compare.

## Pack: shared-bounded-reader

`src/bounded.py`, `read_bounded(chunks, limit)`. SPEC.md states the domain, so the declaration defers to it.

```json
[
  {"name": "chunks", "type": "an iterable of chunks, read_bounded's first parameter", "admissible": "any value SPEC.md's promise covers ('The promise' and 'Chunk kinds')"},
  {"name": "limit", "type": "int, read_bounded's second parameter", "admissible": "any value of its declared type"}
]
```

## Host packs

A host pack's declaration names its host's code, so it lives beside the host packs, in
`subject-pack/host/caller-input.md`, in the same form.
