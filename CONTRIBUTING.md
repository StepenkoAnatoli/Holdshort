# Contributing to Holdshort

Thank you for helping improve Holdshort. Documentation, reproducible bug reports,
tests, and focused code changes are all welcome. You do not need to be an expert in
model routing to contribute.

## Choose a starting point

- [Good first issues](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)
  describe small tasks with clear acceptance checks.
- [Help wanted](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22)
  identifies work where community contributions would help.
- [LLM testing issues](https://github.com/StepenkoAnatoli/Holdshort/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22llm%20evaluation%22)
  cover unseen fixtures, repeated GPT comparisons, Claude, offline Gemini adapters,
  local models, and usage capture. Each issue defines its acceptance criteria.
- For a substantial change, open an issue describing the problem and proposed scope
  before investing in the implementation. Avoid duplicating an existing issue.

Read the [README](README.md) first. The [canonical skill](skills/holdshort/SKILL.md)
and [host contract](skills/holdshort/references/spec-v2.md) define behavior;
the [engineering review](docs/HOLDSHORT_USAGE_REVIEW_2026-10-13.md) records known gaps.

## Set up a fresh clone

You need Git, Bash, and Python 3.10 or later. GitHub CI runs the gate on Python
3.12, and on 3.10, the oldest supported toolchain. On Windows, install Git for
Windows and make Git Bash available on `PATH`. Use `python3` in place of
`python` below if that is your interpreter's command name. Node is optional: the
gate skips the tests that need Node without it (such as the workflow-template
tests and the Node-dependent subject-pack tests a `MOONALIZA_CLONE` enables); on
CI a missing Node fails the template tests. CI runs the gate's Node tests on the
runner image's own Node (22.23.5 in the images of 2026-11-22) and the Claude
Code adapter tests on Node 24; no older Node has been tried, so no minimum is
established. A calibration launch that builds a MoonAliza subject needs Node 24,
the subject's `.node-version`. Clone with full history: a shallow
clone fails the calibration evidence check until it fetches the frozen runs'
revisions (the failure says what to fetch).

Fork the repository on GitHub, then clone your fork and create a branch:

```bash
git clone https://github.com/YOUR-USERNAME/Holdshort.git
cd Holdshort
git remote add upstream https://github.com/StepenkoAnatoli/Holdshort.git
git switch -c docs-improve-example
python tools/install_hooks.py
python tools/validate_skills.py --strict
python tests/holdshort_decisions.py
```

Set your intended Git author name and email in the clone before committing.
The hook installer changes this clone's hook configuration, not your global
configuration. The longer `setup_machine.sh` onboarding proof supplies a temporary
identity only to its proof commits. It rolls those commits back, so run that proof
in a clean, disposable clone.

## Make a focused change

Define how you will verify the result before changing behavior. Keep unrelated
refactors, generated machine state, and other projects out of the pull request.
Use a separate branch or worktree when work could overlap with another task.
To see which open branches already change the files you plan to touch, and
whether they would conflict, run the [branch clash check](docs/PR_OVERLAP.md).

For documentation, check that examples run, relative links exist, and the text
agrees with the canonical policy. For code, add or update a meaningful test for
the behavior you changed, including a relevant failure or boundary case. A test
that repeats the implementation without checking observable behavior adds little.

For a bug fix, show that its test fails without the fix. Commit the fix with its
test, then name the test and the line on which the intended assertion begins:

```bash
python tools/red_proof.py --fix HEAD \
  --test tools/test_example.py::Case.test_the_bug --assert 'self.assertEqual(rows, 3)'
```

It runs the same test file on the commit before the fix and on the fix, and prints
a report for the pull request's Validation section. Exit 0 means proven, 1 not
proven, and 2 inconclusive: the test was missing or skipped, or failed for another
reason. A Node test is `x.test.mjs::its title`. It runs the code of both commits as
you, so use it only on commits of your own repository. The top of
`tools/red_proof.py` lists the rules and the limits.

Preserve the project's core rules:

- Apply eligibility checks before comparing models or sending work.
- Keep verification and the cost of verification in the task's contract.
- Preserve counters and terminal stops across restarts.
- Enable human checkpoints only from an explicit user request.
- Use synthetic data in tests. Keep API keys, private logs, account identifiers,
  and consumer credentials out of commits and public reports.
- Report missing accounting as unknown, rather than zero or a savings claim.

Keep evaluation ledgers append-only. Disclose corrupt or incomplete records;
do not edit them to manufacture a passing result. Preserve decision status labels
(such as RATIFIED, PENDING, and PROPOSED) and signing provenance when changing an
evaluation contract. Use the task cross-check to surface disagreements between
persisted counters and the ledger.

Live provider calls require a separately authorized protocol and spend allowance.
An ordinary contribution or passing CI is not authorization to run them.
The pilot dispatcher's live adapter permits only the approved Anthropic endpoint
(`https://api.anthropic.com`). Its key belongs in the local, gitignored `.env`;
provider and destination changes require the evaluation protocol's authorization.
The model comparison harness also has gated OpenAI, Gemini and local transports.
Each refuses without `--live`, its key in an environment variable and an
owner-qualified authorization record; all records ship unqualified (see the
[model comparison runbook](docs/MODEL_COMPARISON_RUNBOOK.md)).

## Verify and commit

Run the full gate from the repository root:

```bash
python tools/run_regression.py
git diff --check
git add README.md
git commit -m "docs: clarify the local supervisor example"
git push -u origin docs-improve-example
```

Replace the example filename and branch with those for your change. Stage only
intended files. The enabled pre-commit hook runs the full gate again against the
staged content. Resolve failures before committing; do not bypass the hook.
Some gate steps inspect local credential or application stores. Use synthetic
fixtures for tests and review genuine findings without exposing their values.

Write commit subjects that explain the result in the imperative. A short optional
prefix helps readers scan the history:

| Example | Appropriate change |
| --- | --- |
| `docs: add a blocked supervisor example` | User-facing instructions or examples |
| `fix: reserve task budget before dispatch` | A behavior correction |
| `test: cover restart with corrupt task state` | Verification coverage |
| `ci: verify routing fixtures in the regression gate` | Contributor or CI checks |

For a complex change, use the commit body to explain the original problem, the
chosen behavior, and any important tradeoff. Avoid subjects such as "update",
"stuff", or "fix bugs" that leave reviewers guessing.

## Open a pull request

Target `main` in the upstream repository. Describe the problem, the resulting
behavior, and the checks you ran. Link the issue with `Fixes #NUMBER` only when
the change actually completes that issue. For partial work, use `Related to #NUMBER`.

GitHub runs the regression gate and watcher proof. Required checks must pass
against the current base before merge. If `main` moves, update your branch and
let CI verify the new result. Maintainers may request a focused revision.

Be clear about limitations. A local fixture pass does not establish live-model
qualification, provider billing accuracy, or production adoption.

## Understand issue labels

| Label | Meaning |
| --- | --- |
| `good first issue` | A small task suitable for a newcomer, with explicit acceptance checks |
| `help wanted` | Community contributions are welcome |
| `bug` | Reproduced or reported incorrect behavior |
| `documentation` | Instructions, examples, or explanations need improvement |
| `enhancement` | A proposed capability or usability improvement |
| `tests` | Test coverage, fixtures, or verification |
| `ci` | GitHub Actions or contributor checks |
| `priority: high` | An important correctness or accounting problem |
| `maintainer decision` | A scope or policy decision needs an explicit maintainer answer |

Maintainers assign labels after triage. Complex budget and recovery bugs should
not be marked as beginner tasks merely because they need help.

## Report a bug

Use the [bug report form](https://github.com/StepenkoAnatoli/Holdshort/issues/new?template=bug_report.yml).
Include the commit, operating system, Python version, exact steps, expected result,
and observed result. Prefer a minimal reproduction using synthetic data.

If the issue concerns credential leakage, do not paste the credential or a raw
session export. Describe the affected writer or surface and show a synthetic
reproduction. A value-free digest or count can help identify a finding safely.

## Collaboration and license

Keep feedback specific, respectful, and focused on the work. Credit useful prior
work and explain disagreements with evidence.

Read [LICENSE](LICENSE) for the existing grant and its stated scope. It currently
names planning documents and grants nothing for the code or the skills: the
repository is public to read, and the code stays the owner's. The `license: MIT`
line in `skills/holdshort/SKILL.md` is out of date and grants nothing either; it
stays until the next manifest version, because the frozen comparison manifests pin
that file's digest. Do not
assume that this settles licensing for every historical version or
third-party dependency. Changes to license scope need a maintainer decision.
