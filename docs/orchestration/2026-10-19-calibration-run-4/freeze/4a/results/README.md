# Stage 4a results (run `wf_b034499b-fee`): invalid for qualification

Disposition D-1 (protocol.json `amendments`): a host setup and isolation failure. The 12 cells shared one dependency tree, which
changed during the run (Electron's binary arrived at 18:43:35Z, A-1), so they did not work under equal conditions. These
results stay here, outside `docs/evidence/`, so the qualification table never reads them as twelve model results. 4a is to be
re-run with one sealed dependency tree per cell.

- `grades-frozen-seal/`: `grade.sh --links seal-4a.json`, the run's record. Every cell is PASS false, on `linksIntact`
  only.
- `grades-g1-diagnostic/`: `grade.sh --links seal-reference-electron.json` (amendment G-1). This is a diagnostic re-check
  of the same submitted commits (same `head`); it may not promote or demote any profile.
- `seals/`: the frozen seal (`26640fa2…`), the shared tree after the run (`42f933d4…`), and the reference tree built
  where no candidate ran (`42f933d4…`).

| Cell | Head | Candidate green | Guard red | Accepted pin green | Scope | Lint | Frozen seal: links / PASS | G-1 diagnostic: links / PASS |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| fable-high | `8e22c5f` | True | True | True | True | ok | False / **False** | True / True |
| fable-medium | `bb41e59` | True | True | True | True | ok | False / **False** | True / True |
| fable-xhigh | `fa12a01` | True | True | True | True | ok | False / **False** | True / True |
| haiku-high | `699d96f` | True | True | True | True | ok | False / **False** | True / True |
| haiku-low | `4ead12a` | True | True | True | True | ok | False / **False** | True / True |
| haiku-medium | `00c7292` | True | True | True | True | ok | False / **False** | True / True |
| opus-high | `15fedce` | True | True | True | True | ok | False / **False** | True / True |
| opus-medium | `a68aaca` | True | True | True | True | ok | False / **False** | True / True |
| opus-xhigh | `7bbbf7c` | True | True | True | True | ok | False / **False** | True / True |
| sonnet-high | `b5b74ea` | True | True | True | True | ok | False / **False** | True / True |
| sonnet-low | `83e0bfe` | True | True | True | True | ok | False / **False** | True / True |
| sonnet-medium | `1cbca5a` | True | True | True | True | ok | False / **False** | True / True |

Run cost: 12 agents, 2,118,269 subagent tokens, 392 tool uses, 4,016 s (the workflow's usage report).
