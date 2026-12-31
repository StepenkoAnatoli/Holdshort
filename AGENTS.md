# Holdshort agent instructions

These repo-level instructions apply to coding sessions regardless of the
agent or host. Follow the existing [cold-cache rule](CLAUDE.md), the
[contribution rules](CONTRIBUTING.md), and the canonical Holdshort policy.
Nothing here changes the routing policy or permits provider requests.

## Project investment checkpoint

Use [TrialFuse](https://github.com/StepenkoAnatoli/TrialFuse) for substantial
experiments and decisions to invest in another development cycle, not for
every small fix, review, or already-authorized maintenance task.

At the start of a major new cycle, on a handoff/resume, and before extending
its budget:

1. Read the [shared investment checkpoint](docs/PROJECT_INVESTMENT_CHECKPOINT.md).
   Use the same owner-approved contract and its evidence across agents. Do not
   replace the question, baseline, thresholds, or budget in order to keep going.
   If no active contract is approved or accessible, propose a bounded contract
   for the owner; don't create an independent competing contract or begin
   unapproved major work.
2. Inspect the contract with `trialfuse receipt` in its contract directory
   (read-only). Stop new discretionary work when the cap is reached or a
   terminal action is indicated. Before deliberately finalizing a completed
   trial, record actual elapsed time and incurred costs, keep the evidence,
   then record the valid result or an explicit invalid observation and run
   `trialfuse check`. Do not invent measurements or omit costs.
3. Follow the verdict. TESTING allows only the remaining approved scope;
   INCONCLUSIVE allows only the predeclared and explicitly approved bounded
   follow-up. KEEP authorizes only the named next investment, not unlimited
   work or live-provider calls. DROP or PARK stops the scoped discretionary
   investment; a materially changed proposal needs explicit owner approval
   and a new contract. PARK is not proof the project failed.
4. At handoff, report the contract identity/hash, cumulative actual spend,
   outstanding proof, latest receipt and next action. Use one designated
   writer for a shared contract; avoid double logging or merging divergent
   trial state from separate clones. Keep private evidence and credentials
   out of tracked files; publish only owner-approved shareable summaries.

The checkpoint is not a blanket per-task human gate or a new routing rule.
It does not undo previously approved bounded tasks, urgent maintenance, or
Holdshort's existing permission, verification, accounting and no-egress
guards. An agent instruction is a reminder and a workflow constraint, not
an operating-system enforcement mechanism. The contract's CLI enforces its
stored decision rules only when invoked.
