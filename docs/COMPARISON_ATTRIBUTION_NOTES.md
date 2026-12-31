# Comparison attribution: interruptions and requested settings

This supplement to [usage attribution](USAGE_ATTRIBUTION.md) explains the
comparison runner's clock and evidence boundaries. It does not qualify a
provider, authorize a call, or amend any frozen protocol.

- A measured transport call uses the UTC instant read immediately before
  transport and monotonic elapsed time. A caught interruption retains that
  actual starting instant, but has no known completion or latency.
- On recovery from an unfinished durable start, neither the actual transport
  start nor whether delivery occurred is known. The record uses
  `clock: utc`, `boundary: pre-dispatch-marker`, `interrupted: true` and the
  earlier journal marker; completion and latency remain null. Keep conservative
  sent/reserved accounting and never resend the interrupted cell. Older
  interrupted records may label the earlier marker as transport; their archived
  bytes remain unchanged.
- The attribution settings whitelist records only effort, reasoning and maximum
  output tokens. The full requested profile settings (including temperature,
  when applicable) are retained in that run's manifest. Match attribution's
  `run_id` to `run.json.run_id`, `task_id` to `cells.jsonl.cell_id`, and the
  cell's `profile_id` to `run.json.profiles[].profile_id`. These are requested
  settings, not independent proof of provider-applied settings. Keep the
  companion files with the attribution export if full settings are needed.
