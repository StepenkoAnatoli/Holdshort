# Holdshort: agent rules

- **No prompt caching on Claude API calls.** The ratified cold-cache rule
  (`docs/PHASE3_PREREGISTRATION.md`, Cache conditions;
  `docs/PHASE4_LIVE_START_PACKET.md`, prompt-caching lever) forbids warm-prefix
  credit until the owner ratifies a cache-accounting amendment. Do not add
  `cache_control`, a `system` prompt or other request fields to
  `tools/dispatch_adapter.py` without that amendment. Enforced by the adapter's
  payload check and its refusal of nonzero cache usage. When the amendment
  exists, follow `docs/PROMPT_CACHING.md`.

- **Pull requests: review loop, then merge** (the owner, 2026-12-20). When a PR is ready (open, not a draft, work done, the gate green), post `@codex review`, fix every finding and ask again until Codex finds nothing; then run the `break-test` skill on that exact head. break-test finds nothing: merge it with `gh pr merge --merge --match-head-commit <sha>`. break-test fixes something: push the fixes and go back to `@codex review`. A clean pass of both on one head is the owner's merge approval. Stop and ask after 10 Codex rounds on one PR, if Codex raises a disputed finding again, or if break-test needs an owner decision. Never `--admin`, `--auto` or a force-push. The steps are in the `pr-review-loop` skill where installed.
