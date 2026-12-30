# Evidence: the Claude smoke calibration of 2026-12-29

The paid runs of `hosts/claude-anthropic/calibrate66_claude.py`, on two versions of its protocol. The six runs under version 2 are the
ones to compare: same tasks, same grader, same request, same code. The three runs under version 1 came first and stay as they are.
The owner approved all nine, within $100. They cost $9.050454 together.

## Version 2: six models

One run per model, straight to Anthropic's API, at commit `79353b59`, under version 2 of `PROTOCOL-66-CLAUDE.json` (sha256 `74f4c83f…`,
a copy is beside the runs). They were made one after the other in the protocol's order, on the machine and the spend ledger of the
first three. Before the first, the validator passed on the private tasks again.

| | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 | Sonnet 5.6 | Opus 5.6 | Fable 5.2 |
|---|---|---|---|---|---|---|
| label | smoke-qualified | smoke-qualified | smoke-qualified | smoke-qualified | smoke-qualified | smoke-qualified |
| tasks passed / graded / answered / asked | 66 / 66 / 66 / 66 | 66 / 66 / 66 / 66 | 66 / 66 / 66 / 66 | 65 / 66 / 66 / 66 | 66 / 66 / 66 / 66 | 66 / 66 / 66 / 66 |
| repeats with the same result | 12 / 12 | 12 / 12 | 12 / 12 | 12 / 12 | 12 / 12 | 12 / 12 |
| replies cut at `max_tokens`, refused | 0, 0 | 0, 0 | 0, 0 | 0, 0 | 0, 0 | 0, 0 |
| invalid calls, `needs-review`, security failures | 0 | 0 | 0 | 0 | 0 | 0 |
| output tokens per task call, thinking included: mean / median / most | 758 / 457.5 / 4264 | 525 / 360.5 / 2209 | 619 / 513 / 2147 | 417 / 308.5 / 1592 | 445 / 280 / 2231 | 1167 / 976 / 4196 |
| cost of the 66 tasks | $0.026146 | $0.376118 | $0.880636 | $0.312868 | $0.662616 | $3.108712 |
| cost of all 79 calls | $0.035625 | $0.529884 | $1.205188 | $0.445234 | $0.931808 | $4.126016 |

The six cost **$7.273755**, and the ledger grew by exactly that. As below, the output tokens are counted over the 66 tasks
and 12 repeats, and a cost is tokens x the pinned price, compared with no invoice.

**The one failure.** Sonnet 5.6 failed `reg_render_table_align_truncate` (regression, 5 / 6), and failed it again each of the three times
that the saved reply was graded anew. An independent check of the reply found that it does what the prompt says: the hidden test
checks a case that the prompt does not mention. The other five models handled it as the test wants. The result stays as the protocol
gives it, 65 of 66, but it says nothing against Sonnet 5.6.

**Cases that a prompt leaves open.** All 66 tasks have now been checked for them: the 14 with new hidden tests before the runs, the
other 52 after them. Five of the 52 have such a case, and both failures in the nine runs rest on one: this one and Haiku 5.5's under
version 1. For these five, a solution that follows the prompt's words was written, and it fails; that the other 47 have none rests on
careful reading. The five are to be fixed with the next protocol version. The recorded results stay as they are.

**What this supports for routing.** [`2026-12-29-v2/routing-report.md`](2026-12-29-v2/routing-report.md) is made from these six files by
`tools/routing_report.py`, and the regression gate checks that it still matches them. It says that the tasks do not separate the
models and that only cost differs; it proposes one model to try first, qualifies none and changes no policy. It counts Sonnet 5.6's
one failure like any other, though that failure rests on a case the prompt leaves open ("The one failure", above).

## Version 1: three models

The first paid runs: one run per model, straight to Anthropic's API, at commit
`811b3006`, under version 1 of `PROTOCOL-66-CLAUDE.json` (sha256 `68f75db6…`). The owner approved the three runs, with $100 for all
of them. They were made one after the other, on one machine, with one empty spend ledger. Before the first, the validator passed on the
private tasks (`--repeat 3`: every reference passes, every wrong solution fails).

| | Haiku 5.5 | Sonnet 5.5 | Opus 5.5 |
|---|---|---|---|
| label | smoke-qualified | smoke-qualified | smoke-qualified |
| complete | yes | yes | yes |
| tasks passed / graded / answered / asked | 65 / 66 / 66 / 66 | 66 / 66 / 66 / 66 | 66 / 66 / 66 / 66 |
| repeats with the same result | 12 / 12 | 12 / 12 | 12 / 12 |
| not passed | `debug_mutable_default` (debugging, 9 / 10); see "Cases that a prompt leaves open", above | none | none |
| replies cut at `max_tokens` | 0 | 0 | 0 |
| invalid calls, `needs-review`, security failures | 0 | 0 | 0 |
| output tokens per task call, thinking included: mean / median / most | 707 / 474 / 3521 | 522 / 346.5 / 2322 | 626 / 512 / 1997 |
| calls, all settled | 79 | 79 | 79 |
| cost | $0.033637 | $0.527274 | $1.215788 |

All three cost **$1.776699**, which was the ledger's total then. The output token row is over the 66 tasks and the 12 repeats, without the
headroom probe. The cost is over all 79 calls. It is tokens x the pinned price: Anthropic's API reports no cost, and nobody has compared
these sums with the invoice.

## What this does not show

- **Not which model is better.** The tasks are too easy to tell them apart: in both versions one task lies between the best and the worst.
  Haiku 5.5 failed a task under version 1 that it passed under version 2. That failure, like Sonnet 5.6's, rests on a case that the
  prompt leaves open: its reply follows the prompt's words. So neither failure ranks a model.
- **Not that a dearer model is not worth its price.** That needs harder tasks. What the runs do show is the price of the same easy work.
- **Not a full qualification.** The prompts, and some of the hidden tests, have been public in git history, so a model may have seen
  them. That is why the label is `smoke-qualified` and never more.
- **Not other settings.** Every call had one user message, no system prompt, no thinking or effort field, and `max_tokens` 6000.
- **No comparison with Grok.** Grok's runs used other settings and an older grader (`docs/evidence/grok-openrouter/`).
- **Nothing about `dispatch.py`.** The calls went through the same transport, but no brief was routed and no decision dispatched.

## Files

`2026-12-29/` (version 1) and `2026-12-29-v2/` (version 2) hold copies of each run's `results.json` that leave out the free text (the
grader's `detail`, errors, the probe's text), because it can name hidden tests, and five fields that are empty, false or a constant in
these runs (`response-missing`, `left-on-host`, `provider-reported`, `contract-violation`, the probe's `cost-source`). Every value that
is here is the run's. `source-results-sha256` is added: the sha256 of the private original:

| run | `results.json` |
|---|---|
| version 1: Haiku 5.5 | `e0634a657690fb4caa2681f93e662958c4560f9db59f8f9063994e4bca661eef` |
| version 1: Sonnet 5.5 | `fa876662a5a91a3a7028545296e789a7508fe297164e3e237a940ece2971982b` |
| version 1: Opus 5.5 | `dad520b07107dbeb576e3b1548ceeb2281769ebdc448b9ef29c5faaefd0fd419` |
| version 2: Haiku 5.5 | `f77bbc7a40dfdc87c1b34f683e054276cff91148c720a3878f04be17c8609cbb` |
| version 2: Sonnet 5.5 | `a2cccd20cd36c5f1b853141ca73999a319d95a05cfe39bec06c78effdbc3a2e2` |
| version 2: Opus 5.5 | `fe86289e41931722e8528fa54ed644dc38a3d68952f53995682cda5f56b746fb` |
| version 2: Sonnet 5.6 | `1a3573825863da11f13af46272b7ecb7eee08857b372e7ab2143376ed2c233e8` |
| version 2: Opus 5.6 | `2e612b7744476e09ee673eedcc4992c15e61ff53b9157740c434e123d867e45e` |
| version 2: Fable 5.2 | `0e22a328237f0311444e8c01340e32cce553084347338dbb5566924510b83f60` |

Not here, on purpose: the originals, the replies, the hidden tests, the billing record and the spend ledger. The owner keeps them. A copy
is evidence to read, not meant as an input: `calibrate66_claude.py policy` takes original run folders,
and only those of version 2 runs.
