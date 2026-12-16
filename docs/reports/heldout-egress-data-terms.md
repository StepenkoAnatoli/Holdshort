# Held-out run: provider data terms checked (2026-11-30)

`tools/comparison/manifest-heldout-v1.json` sends 24 private cases to seven profiles. Three are on provider
`anthropic` (claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5). Four are on provider `arena`: gpt-6-luna,
gpt-6.1-sol, gpt-6-astra and deepseek-v4p1-flash-1017. A live cell of a private set needs `private_task_sets:
"approved"` in that provider's run-time authorization record. That field is the owner's statement that the provider
does not train on API inputs (`docs/MODEL_COMPARISON_RUNBOOK.md`, section 1). The handoff listed Arena's data policy as
not checked. This note records what both providers' own terms say. No call was made and nothing was spent.

## Findings

| Provider | Source (read 2026-11-30) | What it says about API inputs |
| --- | --- | --- |
| Anthropic | Commercial Terms of Service, `https://www.anthropic.com/legal/commercial-terms` | "Anthropic may not train models on Customer Content from Services." The customer keeps all rights to its Inputs. |
| Arena | Arena API Developer Preview Terms of Service, `https://platform.arena.ai/terms`, last updated 2026-10-09, section 6.3 "License to User Content" | Input and Output ("User Content") are licensed to Arena under a "non-exclusive, worldwide, sublicensable, fully paid-up, royalty-free, perpetual, and irrevocable license to use, copy, reproduce, modify, adapt, prepare derivative works of, translate, distribute, publicly perform, publicly display, and otherwise exploit your User Content". The listed purposes include "model evaluation, and ranking" and "research and development". It adds: "your User Content may be used by Company, or the operators of Third-Party AI Services, to develop, enhance, and improve the Service and related technology, products, and services." |

Section 6 of Arena's terms has no opt-out, zero-retention option or exception for paid accounts. Its privacy policy
(`https://platform.arena.ai/privacy`, updated 2026-03-17, section 1.3) defers to the terms on how API content is
handled.

## Consequence

- **Anthropic: may be approved.** Its terms meet the runbook's condition. Approval is still the owner's call, made in
  the run-time record.
- **Arena: do not approve `private_task_sets`.** Under section 6.3, a case sent through Arena may be kept, published
  and used for model development, both by Arena and by the operators of the models it routes to. Those operators
  include the vendors of the four Arena contestants. The set would no longer be held out after one run, so a later
  rerun on it could not count as unseen. This is the same reason Gemini's free tier was left out of the set.
- **What this means for the held-out run.** As frozen, manifest-heldout-v1 can run its three Anthropic profiles only.
  Its Arena cells would be refused with `private-egress`, which the harness already does when the field is missing. A
  held-out comparison with GPT needs a manifest revision on provider `openai` with an OpenAI key. OpenAI's API terms
  must then be read on the day, the same way. DeepSeek has no direct route in the harness. Its own API terms would have
  to be checked before one is added.
- **Public sets are not affected.** The public task set is already committed in this repository, so manifest-v3 on
  Arena discloses nothing new.

Terms change without notice. Read both pages again on the day of any held-out run.

## Later decisions (noted 2026-12-16)

The findings above stand as read on 2026-11-30. Two later decisions change what follows from them; see
`docs/HANDOFF.md`, item 2:

- The owner's route for GPT and DeepSeek is OpenRouter, not a direct `openai` provider. A held-out comparison with
  either needs a manifest revision on that route, and OpenRouter's actual endpoint must be checked the same way: its
  retention and training terms, and its zero-data-retention eligibility.
- Decision A (2026-12-02, the owner with GPT) deferred the held-out run. Each provider is approved before any cell is
  sent, since even the token count sends the prompt to Anthropic. Arena stays not approved, and the Gemini free tier
  stays excluded.
