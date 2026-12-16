| profile | task | tokens | ms | est. $ (all-input .. all-output) | result |
|---|---|---|---|---|---|
| fable-medium | pin | 120,900 | 97,829 | 0.97 .. 4.84 | PASS |
| fable-medium | fix | 109,823 | 92,041 | 0.88 .. 4.39 | PASS |
| fable-medium | review | 138,688 | 204,595 | 1.11 .. 5.55 | FAIL |
| fable-high | pin | 145,795 | 222,752 | 1.17 .. 5.83 | PASS |
| fable-high | fix | 147,357 | 315,533 | 1.18 .. 5.89 | PASS |
| fable-high | review | 217,774 | 589,889 | 1.74 .. 8.71 | FAIL |
| fable-xhigh | pin | 213,861 | 583,146 | 1.71 .. 8.55 | PASS |
| fable-xhigh | fix | 203,569 | 562,693 | 1.63 .. 8.14 | PASS |
| fable-xhigh | review | 303,386 | 1,298,926 | 2.43 .. 12.14 | FAIL |
| fable-max | review | 519,281 | 2,847,162 | 4.15 .. 20.77 | FAIL |

Main run wf_11625f49-fa0: items 2,120,434; graders 491,196; clustering 89,119; lenses 1,645,272; other 0; total 4,346,021 tokens.
Both runs: 4,346,021 tokens; judging 2,225,587. estimate-only: the rates applied to harness-reported tokens as an all-input..all-output range; cache pricing not modelled; not a bill; unknown tokens null
