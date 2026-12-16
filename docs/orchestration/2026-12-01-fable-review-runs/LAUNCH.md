# Fable review runs: launch packet (calibration-11 and calibration-12)

The protocols are `launch/protocol-cal11.json` (the shared pack) and `launch/protocol-cal12.json` (the wire pack). The
launch follows `../2026-11-30-fable-recalibration/LAUNCH.md`, sections 0 to 5. Only the differences are written here;
the plan is `PLAN.md`.

## What differs from calibration-9 and -10

| item | calibration-9 / -10 | calibration-11 / -12 |
|---|---|---|
| run tags | `cal9`, `cal10` | `cal11`, `cal12` |
| freeze folder | `../2026-11-30-fable-recalibration/freeze/<tag>/` | `freeze/<cal11\|cal12>/` under this folder, moved into `docs/evidence/<date>/claude-code-calibration-<11\|12>/` in the results commit, blob ids unchanged |
| cells | pin, fix and review for three profiles; review for fable-max (10) | review only, for fable-medium, -high, -xhigh and -max (4); `profiles` is empty |
| checkouts | one per cell, and the lenses' adjudication checkout | one per review cell (base `review0`) and the adjudication checkout: 5 per run |
| wire install (calibration-12) | eleven sealed copies | five: one per review cell and the adjudication checkout, each sealing equal to the reference |
| judging rule | the Definition before G-3 | G-3: each protocol's `classification.caller_input`, copied unchanged from the pack's block in `tools/calibration/caller-input.md` or `tools/calibration/subject-pack/host/caller-input.md` |
| grading | `grade.sh` for pin and fix; the run for the reviews | the run only: there is no pin or fix cell |
| ratification | host-policy-9 | host-policy-10, after both runs (PLAN section 2) |

## The owner's reading and go, now checked by the launch step (Item 3.6)

Calibration-9 and -10 kept the owner's reading and go as the lead's rule. Since the review of #163 the launch step
enforces them from the protocol's `launch_authorization`, which the freeze fills beside the seven markers:
- `owner_message`: the owner's message, verbatim, with its 5-hour line if the page shows one, the weekly (all models)
  and weekly Fable lines, and a line that is only `go`;
- `message_at`: the message's own time, UTC (`YYYY-MM-DDTHH:MM:SSZ`), before `frozen_at`;
- `five_hour` (0 when the page shows none), `seven_day`, `weekly_fable`: the message's percents divided by 100;
- `launches_from_this_reading`: 1. (2, both runs frozen together and launched from one reading, was the option until
  calibration-12 launched alone on 2026-12-02; calibration-11's packet carries no pair upper, so the launch step refuses 2.)

`upper_mtok` is filled from PLAN.md section 3: calibration-11's 2.8 alone, with no pair entry (amended 2026-12-02 from
2.12 and 6.1, after calibration-12's eight clusters); calibration-12's 3.98 and 6.1, frozen with it. The launch passes the
Workflow's args `{"launched_at": "<UTC now>"}`. The script then refuses, before any agent starts, a missing `go` line, a
recorded percent the message does not give, a reading over 30 minutes old at the launch, a Gate 4 window below the
upper estimate, and weekly Fable at 0.65 or above alone or 0.55 or above for the pair. The check is of what the lead
records: the kit cannot tell who wrote the message.

Everything else is calibration-9 and -10's:
- the owner's message, with its weekly Fable line, under 30 minutes old;
- the seven freeze markers (and `launch_authorization`, above);
- the host block of the run config;
- the re-check of the claude-fable-5-2 rate at the freeze;
- the model check: each cell must resolve to `claude-fable-5-2`, or it is not counted;
- the build: `observations.py`, `check_calibration_evidence.py` (exit 0), the qualification table, the trace copy, and
  `node route.mjs rate`;
- the "after" reading, by amendment.

## Before the freeze

- **The packs and the kit are main's.** The packet's manifest and source hashes are the tree's until it is frozen.
  `tools/test_calibration_kit.py` (`ReviewRunsLaunchPacket`) fails the gate when a pack or kit file changes without
  the packet.
- **The declaration is final at the freeze.** The lead kept the wire declaration at the declared types (PLAN decision
  1). An owner reversal is a change to `caller-input.md` and to `protocol-cal12.json` together, before the freeze.

## How the protocols are checked

`tools/test_calibration_kit.py`, class `ReviewRunsLaunchPacket`, for each protocol:
- **Keys:** its keys and sub-keys equal the current template's, and its markers are exactly the seven and the six
  `launch_authorization` blanks; `upper_mtok` is the plan's.
- **Sources:** the same source list as the last frozen run on the pack (calibration-9, calibration-10), so a source
  cannot drop out unnoticed.
- **Packs:** its manifest and source hashes equal the files' while it is unfrozen. Its one case is the manifest's
  review case.
- **The declaration:** `classification.caller_input` is the pack's block in the caller-input files, unchanged.
- **Profiles:** `profiles` is empty and the four Fable profiles are review-only. The judging profile is
  `cc-opus-high`, with `limitation` null.
- **Launch replay** under the kit test's stub harness, with the real manifest:
  - as written, the launch refuses at `frozen_at`;
  - with every blank filled (a valid authorization included), it runs exactly four review cells, each with its
    profile's model and effort;
  - the caller input is in every review, grader and lens prompt.
