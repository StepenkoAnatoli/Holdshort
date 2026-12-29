# Evidence: the Claude smoke calibration of 2026-12-29

The first paid runs of `hosts/claude-anthropic/calibrate66_claude.py`: one run per model, straight to Anthropic's API, at commit
`811b3006`, under version 1 of `PROTOCOL-66-CLAUDE.json` (sha256 `68f75db6…`). The owner approved the three runs, with $100 for all
of them. They were made one after the other, on one machine, with one empty spend ledger. Before the first, the validator passed on the
private tasks (`--repeat 3`: every reference passes, every wrong solution fails).

| | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 |
|---|---|---|---|
| label | smoke-qualified | smoke-qualified | smoke-qualified |
| complete | yes | yes | yes |
| tasks passed / graded / answered / asked | 65 / 66 / 66 / 66 | 66 / 66 / 66 / 66 | 66 / 66 / 66 / 66 |
| repeats with the same result | 12 / 12 | 12 / 12 | 12 / 12 |
| not passed | `debug_mutable_default` (debugging, 9 / 10) | none | none |
| replies cut at `max_tokens` | 0 | 0 | 0 |
| invalid calls, `needs-review`, security failures | 0 | 0 | 0 |
| output tokens per task call, thinking included: mean / median / most | 707 / 474 / 3521 | 522 / 346.5 / 2322 | 626 / 512 / 1997 |
| calls, all settled | 79 | 79 | 79 |
| cost | $0.033637 | $0.527274 | $1.215788 |

All three cost **$1.776699**, which is also the ledger's total. The output token row is over the 66 tasks and the 12 repeats, without the
headroom probe. The cost is over all 79 calls. It is tokens x the pinned price: Anthropic's API reports no cost, and nobody has compared
these sums with the invoice.

## What this does not show

- **Not which of the three is better.** The tasks are too easy to tell them apart: one task lies between the best and the worst.
- **Not a full qualification.** The prompts, and some of the hidden tests, have been public in git history, so a model may have seen
  them. That is why the label is `smoke-qualified` and never more.
- **Not other settings.** Every call had one user message, no system prompt, no thinking or effort field, and `max_tokens` 6000.
- **No comparison with Grok.** Grok's runs used other settings and an older grader (`docs/evidence/grok-openrouter/`).
- **Nothing about `dispatch.py`.** The calls went through the same transport, but no brief was routed and no decision dispatched.

## Files

`2026-12-29/haiku.json`, `sonnet.json` and `opus.json` are copies of each run's `results.json` that leave out the free text (the
grader's `detail`, errors, the probe's text), because it can name hidden tests, and five fields that are empty, false or a constant in
these runs (`response-missing`, `left-on-host`, `provider-reported`, `contract-violation`, the probe's `cost-source`). Every value that
is here is the run's. `source-results-sha256` is added: the sha256 of the private original:

| run | `results.json` |
|---|---|
| Haiku | `e0634a657690fb4caa2681f93e662958c4560f9db59f8f9063994e4bca661eef` |
| Sonnet | `fa876662a5a91a3a7028545296e789a7508fe297164e3e237a940ece2971982b` |
| Opus | `dad520b07107dbeb576e3b1548ceeb2281769ebdc448b9ef29c5faaefd0fd419` |

Not here, on purpose: the originals, the replies, the hidden tests, the billing record and the spend ledger. The owner keeps them. A copy
is evidence to read, not meant as an input: `calibrate66_claude.py policy` takes original run folders,
and since version 2 of the protocol only those of version 2 runs, so not these.
