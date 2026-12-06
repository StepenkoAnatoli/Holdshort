# FAKE fixtures for the Grok host adapter

Everything in this directory is **FAKE** test data for `tools/test_grok_host.py`.

- `policy-FAKE-full.json` invents authorization, a capability fingerprint bound to an
  invented identity (`harness`, `revision`, `config-revision`, `qualified-identity`),
  verifier contracts (`verifiers`, each the complete permitted invocation as `argv`),
  prices and allowances for one delegate profile, `mock-grok-FAKE`, served only by the
  loopback mock `hosts/grok/mock_xai.py`, and a lead-direct profile, `lead-grok-FAKE`
  (`economics.lead-direct-profile`, `direct-max-tokens` 4000), with its own invented
  fingerprint and identity: Gate 5 walks it through Gates 1-4 as direct and compares
  against it; nothing dispatches it.
  None of it is real xAI data or a real grant.
- `brief-*.json` are task briefs: a general task and a read-only task (both
  dispatchable under the FAKE policy), and briefs that must block at Gate 1:
  `risky-wipe`, an out-of-scope task, a path escaping the workspace, a
  contradictory brief and a malformed one. The secret-shaped brief is built inside
  the test, so no credential-shaped string is tracked in the repository.

Never point a real endpoint or a real policy at these files.
