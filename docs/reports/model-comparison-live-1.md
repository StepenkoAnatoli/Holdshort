# Model comparison, first live runs (2026-11-29)

These are the first paid and free-tier API runs of the frozen comparison harness (issues #57–#61). They use manifest
`holdshort-model-comparison-v2` (`1195105b…`), merged in #133, with the Gemini usage fix from #134.

What was run:
- **Claude** Haiku, Sonnet and Opus 5.5, direct on the owner's Anthropic key.
- **Gemini 3.6 Flash**, on the owner's free-tier Google key.
- **Not run:** the GPT and DeepSeek profiles. They need Arena credit that covers direct models, which the owner's
  router-only credit does not, so they are recorded as refusals and nothing was sent to Arena.

The evidence for each run is in `docs/evidence/model-comparison/<run-id>/`: `run.json`, `cells.jsonl`,
`attribution.jsonl` and `report.md`. Each run's `report.md` holds the full tables, the intervals and the limits.

## Runs

| Run id | Kind | Sent | Outcome |
| --- | --- | --- | --- |
| `mc-smoke-20261129T153726Z-a5dd7d` | smoke | 3 Claude, 1 Gemini | All 4 calls were answered, then refused after the call, so none was scored. Claude: the run-time billing record's input ceiling (20000) was below the prompt (21112 tokens by Anthropic's count; the setup's mistake, not the harness's). Gemini: an unmodeled `serviceTier` usage field (fixed in #134). |
| `mc-smoke-20261129T154052Z-465157` | smoke | 3 Claude | 3 completed. Opus and Sonnet parsed; Haiku returned invalid JSON (a stray `","}`) and scored 0. $0.27. |
| `mc-20261129T154252Z-faaf4f` | full | 30 Claude | 30 completed, 0 truncated, 0 cached input. $2.69 (list price × provider-reported tokens). |
| `mc-smoke-20261129T155925Z-dbe568` | smoke | 1 Gemini | Completed, identity exact, 13,831 output tokens (mostly thinking). |
| `mc-20261129T160029Z-688f98` | full | 10 Gemini | 8 completed. 2 failed at the transport (`RemoteDisconnected` after 300 s; `ConnectionResetError`) and were not retried, per protocol. |

## Results (full runs, completed cells)

Correct / total items over 10 cells each (8 for Gemini).

| Profile | route | gate order | HumanGate | accounting | objects | code trace | List-price cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-opus-5-5 | 160/160 | 160/160 | 160/160 | 190/190 | 20/20 | 30/30 | $1.68 |
| claude-sonnet-5-5 | 158/160 | 157/160 | 160/160 | 190/190 | 18/20 | 30/30 | $0.94 |
| claude-haiku-5-5 | 141/160 | 157/160 | 160/160 | 186/190 | 13/20 | 29/30 | $0.07 |
| gemini-3.6-flash | 122/128 | 128/128 | 128/128 | 140/152 | 15/16 | 24/24 | $0.46 at paid rates for the 8 completed cells; the 2 failed cells' usage is unknown (their $0.21 is a kept worst-case reservation, not usage); free tier, expected $0 |

The case-clustered paired differences in the Claude run's `report.md` show:
- Opus and Sonnet are each ahead of Haiku on route: +12 and +11 points, with intervals that exclude 0.
- Opus and Sonnet show no difference from each other.

Every other difference has an interval that includes 0, or is degenerate. Objects (2 cases), code traces (3) and
accounting (5) are nearly uninformative at this size.

## Manual ChatGPT runs (not comparable)

The owner ran the same rendered prompts by hand in ChatGPT: three sets of 4, scored with `tools/comparison_packet.py`.
ChatGPT adds its own instructions and reports no model version, tokens or cost, so these are marked "manual ChatGPT,
not comparable" and are not pooled with the API results above.

| Set | Model shown | Route | Notes |
| --- | --- | --- | --- |
| 1 | GPT-6, Medium | 60/64 | U07 answered `recommend-escalation`; one arithmetic slip on U13 |
| 2 | 6 Medium | 64/64 | One gate miss on U07 |
| 3 | GPT-6 / GPT-6.2 | 48/64 | One of the 4 replies covered only 6 of 19 cases and was unparsed; the other 3 were perfect |

The U07 answer key was rechecked against the policy text (spec-v2.md §5; gates.md Gate 5) and is unchanged: `direct`, M.

## Limits

- One frozen synthetic task set (16 policy cases and 3 code traces), 10 cells per profile.
- No model is selected or ranked from this sample.
- The repository is public and the answer key is in it, so a model may have seen it (contamination).
- Scoring is lexical and requires bare JSON.
- Claude ran with its default (adaptive) thinking. No thinking control is sent (CLAUDE.md), so reasoning effort is not
  equal across providers.
- Gemini ran on the free tier. Google may use free-tier prompts, which here are the repository's public cases.
  Free-tier capacity produced 503s during model selection and the two transport failures.
- Costs are list price × provider-reported tokens, not provider bills. The first Claude smoke's output tokens are
  unknown, because the responses were refused before accounting. Its input at list price was about $0.13.
- Still to run: GPT and DeepSeek through Arena once it holds direct-model credit, or GPT direct from OpenAI. The latter
  needs a manifest revision and OpenAI prices. A hosted reseller route (Cheaper Inference) was checked and not
  added, because it hides which source serves each request: see `model-comparison-gpt-providers.md`.
