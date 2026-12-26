# run-1 (openrouter-run) per-call spend

| # | time (Asia/Jerusalem, UTC+2) | kind | label | model reported | provider | HTTP | prompt tok | completion tok | reasoning tok | ledger cost USD | cost source |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-05 07:28:25 | calibration | x-ai/grok-4.7:parse_duration | x-ai/grok-4.7 | xAI | 200 | 1338 | 654 | 387 | 0.004872 | usage.cost |
| 2 | 2026-12-05 07:28:27 | calibration | x-ai/grok-4.7:roman_to_int | x-ai/grok-4.7 | xAI | 200 | 1292 | 182 | 52 | 0.001948 | usage.cost |
| 3 | 2026-12-05 07:28:31 | calibration | x-ai/grok-4.7:merge_intervals | x-ai/grok-4.7 | xAI | 200 | 1325 | 448 | 313 | 0.003610 | usage.cost |
| 4 | 2026-12-05 07:28:34 | calibration | x-ai/grok-4.7:category_totals | x-ai/grok-4.7 | xAI | 200 | 1339 | 216 | 45 | 0.002246 | usage.cost |
| 5 | 2026-12-05 07:28:35 | calibration | x-ai/grok-4.7:is_balanced | x-ai/grok-4.7 | xAI | 200 | 1286 | 152 | 61 | 0.001756 | usage.cost |
| 6 | 2026-12-05 07:28:39 | calibration | x-ai/grok-4.7:top_k_words | x-ai/grok-4.7 | xAI | 200 | 1327 | 406 | 302 | 0.003362 | usage.cost |
| 7 | 2026-12-05 07:28:42 | calibration | x-ai/grok-4.7:headroom | x-ai/grok-4.7 | xAI | 200 | 23666 | 307 | 291 | 0.047446 | usage.cost |
| 8 | 2026-12-05 07:29:04 | calibration | x-ai/grok-4.20:parse_duration | x-ai/grok-4.20 | xAI | 200 | 305 | 3008 | 2857 | 0.007767 | usage.cost |
| 9 | 2026-12-05 07:29:15 | calibration | x-ai/grok-4.20:roman_to_int | x-ai/grok-4.20 | xAI | 200 | 259 | 1773 | 1649 | 0.004622 | usage.cost |
| 10 | 2026-12-05 07:29:27 | calibration | x-ai/grok-4.20:merge_intervals | x-ai/grok-4.20 | xAI | 200 | 291 | 1612 | 1506 | 0.004259 | usage.cost |
| 11 | 2026-12-05 07:29:44 | calibration | x-ai/grok-4.20:category_totals | x-ai/grok-4.20 | xAI | 200 | 306 | 2372 | 2223 | 0.006178 | usage.cost |
| 12 | 2026-12-05 07:29:48 | calibration | x-ai/grok-4.20:is_balanced | x-ai/grok-4.20 | xAI | 200 | 255 | 672 | 578 | 0.001864 | usage.cost |
| 13 | 2026-12-05 07:29:57 | calibration | x-ai/grok-4.20:top_k_words | x-ai/grok-4.20 | xAI | 200 | 291 | 1444 | 1271 | 0.003839 | usage.cost |
| 14 | 2026-12-05 07:30:00 | calibration | x-ai/grok-4.20:headroom | x-ai/grok-4.20 | xAI | 200 | 22635 | 563 | 546 | 0.029567 | usage.cost |
| 15 | 2026-12-05 07:34:00 | dispatch | txn-report | x-ai/grok-4.20 | xAI | 200 | 781 | 4692 | 3956 | 0.012572 | usage.cost |

15 settled calls; ledger total $0.135909: the exact sum of the 15 reported costs, $0.13590855 (14 in `calibration-results.json`, $0.12333670, and $0.01257185 in `dispatch-txn.txt`), rounded to six places. The rounded cells above add up to $0.135908. 'usage.cost' rows book the cost OpenRouter reported; 'tokens x bound price' rows book a deliberate upper bound (the billed amount is in key-usage.md).
