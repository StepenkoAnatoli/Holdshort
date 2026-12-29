# Host integrations

Reference integrations of the Holdshort policy into a concrete host. A host is the application that
runs the agent and connects routing decisions to model calls, permissions, billing and project state
(README, "Use Holdshort in a coding-agent host"). Each integration here is offered as a worked
example and a source of friction reports. The regression gate and CI run their
tests, as the table says; none of them decides anything for this repository.

| Directory | Host | Language | Status |
| --- | --- | --- | --- |
| `claude-code/` | a Claude Code session that plans and delegates coding units to workflow sub-agents (the MoonAliza build, 2026-10) | Node (no dependencies) | reference; its tests run with `node --test hosts/claude-code/route.test.mjs` (69 cases), its JSON artifacts are checked by `tools/test_claude_code_host_artifacts.py` in the regression gate |
| `cursor/` | Cursor: a skeleton that runs the policy check; replace its model calls with Cursor's agent API | Python (stdlib) | template; imported by `tools/test_generic_host.py` |
| `generic/` | any other coding-agent host: a route skeleton, a dry-run loop and a dry-run production adapter | Python (stdlib) | template; `tools/test_generic_host.py` runs it |
| `grok/` | Grok / xAI: a route skeleton that runs the policy check and has a `supervise()` helper for `tools/host_watchdog.py`, plus an example policy fragment | Python (stdlib) | template |
| `claude-anthropic/` | Claude models straight to Anthropic's API: the transport `grok/dispatch.py` uses for a profile whose provider is `anthropic` (through `tools/dispatch_adapter.py`, cold-cache contract, its own spend ledger), plus a loopback Messages API mock | Python (stdlib) | offline-tested; `tools/test_claude_anthropic.py` runs in the regression gate; paid smoke calibrations of six models (2026-12-29, `docs/evidence/claude-anthropic/`); unproven live through `grok/dispatch.py` |

`hosts/claude-code/` was copied from the host's own `docs/orchestration/smartrouter/` at the revision
named in its README, and differs from it since the ADR-0003 rename (the policy's upstream block, the
decision field and the Brief text say `holdshort`); paths inside the README are the host's. Its `trace/` is the host's real ledger
(§10.5 records, usage readings, outcomes) with every cash field `null` — see
`docs/proposals/usage-windows-gate4.md`, Item 4, for why `tools/conform_spec.py` refuses those
records today. The friction log at the end of its README cites `fbe7bca`.
