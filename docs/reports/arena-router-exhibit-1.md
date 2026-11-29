# Arena router black-box exhibit, first run (2026-11-29)

This is the first run of `tools/comparison/manifest-router-1.json` (`64bcc717…`, merged in #138). It measures Arena's
`coding-router-preview` as a **black box**: what you get if you let Arena pick the model.

It is **not a model result**. The router chooses a model per request, answers as `arena-router`, and does not say which
model served a call. Nothing here is evidence about any model, and it is not comparable with the model results in
`model-comparison-live-1.md`. The owner approved the exhibit, and it was paid from the router-only promotional credit.

## Runs

| Run id | Sent | Outcome | Arena-reported cost |
| --- | --- | --- | --- |
| `mc-smoke-20261129T191902Z-f4accb` | 1 | Completed. Identity exactly `arena-router`. Perfect on every dimension. | $0.0577 |
| `mc-20261129T191940Z-1f3c4b` | 2 | 1 completed (perfect on route). 1 `ConnectionResetError` with no cost reported, so the exhibit stopped by design and 8 cells were not sent. | $0.0033 + unknown |
| `mc-20261129T192035Z-45fe6d` | 9 | 8 completed. 1 truncated at the 16,000-token output cap with no cost reported, so the exhibit stopped by design and the last cell was not sent. | $0.9042 |

## Results (run `mc-20261129T192035Z-45fe6d`, 8 scored cells)

| route | gate order | HumanGate | accounting | objects | code trace |
| --- | --- | --- | --- | --- | --- |
| 128/128 | 128/128 | 128/128 | 152/152 | 14/16 | 24/24 |

- **Cost per answered cell** ranged from $0.057 to $0.205 for the same packet, a 3.6× spread. In the stopped run one
  answered cell cost $0.0033. Different cells were evidently served by different, differently priced models.
- **Failures:**
  - one dropped connection;
  - one answer that ran past 16,000 output tokens.

  Both stop the exhibit by design: a router's only price is the one Arena reports, so a cell without it is
  unaccountable.

## Limits

- **A black box.** Per-cell variation mixes the router's model choice with sampling noise, and the model behind each
  cell is unobservable. A system prompt, sampling settings or reasoning effort may be added unseen. A format probe saw
  `max` echoed for a `medium` request (`arena-router-probe-2026-11-29.md`).
- **A preview.** Arena can change the routing at any time, so the result is dated to 2026-11-29.
- **Exposure.** The packet had already been sent to Arena by the format probes the same day. Arena writes a prompt
  cache automatically, although each prompt opens with its own cell id.
- **Small sample.** 8 scored cells of 10; the order-condition split and per-cell results are in the run's
  `report.md`.
- **Cost basis.** Costs are Arena's own `usage.cost` and cannot be checked against a price sheet.

## Next

Rerun the same manifest in 1–2 weeks to see whether the router's behaviour or cost drifts. It costs about $1 of the
router-only credit. Use a new run id, and a new authorization record with its own `approved_at`.
