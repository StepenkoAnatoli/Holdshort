# FAKE fixtures for the Grok host adapter

Everything in this directory is **FAKE** test data for `tools/test_grok_host.py`.

- `policy-FAKE-full.json` invents authorization, a capability fingerprint, prices and
  allowances for one profile, `mock-grok-FAKE`, served only by the loopback mock
  `hosts/grok/mock_xai.py`. None of it is real xAI data or a real grant.
- `brief-*.json` are task briefs: a general task and a read-only task (both
  dispatchable under the FAKE policy), and briefs that must block at Gate 1:
  `risky-wipe`, an out-of-scope task, a path escaping the workspace, a
  contradictory brief and a malformed one. The secret-shaped brief is built inside
  the test, so no credential-shaped string is tracked in the repository.

Never point a real endpoint or a real policy at these files.
