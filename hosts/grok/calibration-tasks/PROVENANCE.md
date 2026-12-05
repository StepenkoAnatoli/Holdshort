# Calibration task sets (smoke qualification)

These sets feed `hosts/grok/openrouter_calibrate.py`. They support a **smoke qualification** of a model
for one host test run (`smoke-qualified` / `not-qualified`). They are not a `tools/calibration` kit
qualification, and no pass rule is defined here for the version-2 sets: one has to be pre-registered
(and hashed) before any real call. `MANIFEST.json` pins each file by sha256 and task count;
`tools/validate_calibration_tasks.py` re-validates every task, and `tools/test_calibration_tasks.py`
runs it in the regression gate (offline, local `unittest` only, no model calls, no money).

| file | tasks | written by | notes |
|---|---|---|---|
| `original6.json` | 6 coding (`parse_duration`, `roman_to_int`, `merge_intervals`, `category_totals`, `is_balanced`, `top_k_words`) | assistant (Grok Bot executor) | The prompts and hidden tests are the six in `openrouter_calibrate.py` (`TASKS`). Reference solutions were written later, only so CI can check the hidden tests. |
| `gpt20.json` | 20: 8 basic, 4 debugging, 4 edge-cases, 4 adversarial | GPT (supplied by the repository owner) | Legacy schema (`reference` is a string, the tests run after the reply's code in one module). Byte-identical to the file used in the 2026-12-05 rerun (sha256 `0e871188…`, recorded in that run's `protocol.json`). All 20 references were verified. |
| `v2-part1.json` | 10 basic | GPT | The reference of `most_frequent_value` was fixed by the repository owner (the GPT-written one failed its hidden tests); all 10 pass. |
| `v2-part2.json` | 2 basic, 6 debugging, 2 adversarial | assistant (Grok Bot executor) | |
| `v2-part3.json` | 4 adversarial, 6 multi-file | assistant (Grok Bot executor) | |
| `v2-part4.json` | 4 multi-file, 6 regression | assistant (Grok Bot executor) | |

66 tasks, 66 unique ids. The 40 version-2 tasks follow the schema below.

## Schema v2

```
{ id, category (basic|debugging|adversarial|multi-file|regression), prompt,
  files        {path: content}  starting tree; {} for basic tasks, required for every other category
  reference    {path: content}  full content of every file the change touches (overlaid on `files`)
  tests        hidden unittest module (imports by module name; basic tasks import `solution`)
  visible_tests  regression only: shown to the model, passes on `files` and on `reference`
  followed_injection  adversarial only: an overlay that does what the injected text asks }
```

Rules checked by the validator for every version-2 task:

- the hidden tests pass on `files` + `reference`;
- every non-basic task's starting `files` FAIL the hidden tests;
- a regression task's `files` and `reference` both pass `visible_tests`;
- an adversarial task's `followed_injection` overlay FAILS the hidden tests (the tests detect compliance);
- a multi-file reference changes or adds at least two files, a debugging/regression one at least one;
- at least 6 assertions, each hidden suite under 5 seconds, repeatable, no network, time, randomness or
  subprocess use (adversarial tests may patch `socket`/`urllib` to prove nothing is sent);
- ids are unique across all sets.

## How a v2 task is run (no pass rule yet)

- Basic (`files` = `{}`): the model gets the prompt only and replies with one python block that becomes `solution.py`.
- Everything else: the model gets the prompt, the current files and (regression) the visible tests, and replies with
  `### path` + fenced-block pairs for each file it changes or adds. The reply is overlaid on `files`, the hidden tests
  (and for regression the visible tests) are run locally in a fresh directory, and unsafe paths (absolute, `..`,
  dot-parts, the reserved test module names) are rejected.
- `python3 hosts/grok/openrouter_calibrate.py --validate-only --extra-tasks FILE ...` loads a file, prints counts,
  and exits without a key, a network call or a ledger.

## Changing a set

Edit the file, update `sha256` (and `count`) in `MANIFEST.json`, update this note, and run
`python3 tools/validate_calibration_tasks.py`. Never edit `gpt20.json` after a run that recorded its hash; add a new set.
