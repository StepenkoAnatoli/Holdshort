<!-- Lineage: the launch packet of the Fable re-calibration (PLAN.md section 4), in the pattern of calibration run 4's LAUNCH.md (docs/orchestration/2026-10-19-calibration-run-4/LAUNCH.md), whose sections this one cites rather than repeats. -->

# Fable re-calibration: launch packet (calibration-9 and calibration-10)

Prepared 2026-11-30 in a cloud session. It covers the two launches of `PLAN.md`: calibration-9 on the shared pack (F1)
and calibration-10 on the host pack `moonaliza-t1-u1-wire` (F2), 10 graded cells each. Nothing here has been frozen or
launched. The protocols are `launch/protocol-cal9.json` and `launch/protocol-cal10.json`.

## 0. What blocks a launch

1. **The reading.** The owner's usage-page message (run 4 LAUNCH section 1), under 30 minutes old at the launch, with
   weekly Fable. The lead asks for it only when a launch is frozen-ready.
2. **The freeze path.** As run 4's lead decision (a): freeze in `freeze/<cal9|cal10>/` under this folder, which the gate
   does not discover, and move the folder into `docs/evidence/<date>/claude-code-calibration-<9|10>/` in the results
   commit, its blob ids unchanged.
3. **The packs and the kit are on main.** Each protocol's manifest and source hashes and every base in the table below
   are main's. `tools/test_calibration_kit.py` (`RecalibrationLaunchPacket`) fails the gate when a pack or kit file
   changes without the packet.
4. **No request file, no `decide`.** A calibration run is outside routing (run 4 LAUNCH section 0, item 4). Gate 4 is
   `route.mjs usage` headroom against the launch's upper estimate (section 3).
5. **The Workflow tool** in the lead's session (kit README step 5).

## 1. The owner's one required action

The message of run 4 LAUNCH section 1, with the weekly Fable line, which this launch needs:

```
5-hour: <n>% used, resets <time, with time zone>     (the owner's plan shows none: recorded as 0)
Weekly (all models): <n>% used, resets <day and time, with time zone>
Weekly Fable: <n>% used
go
```

The lead records the reading (`reading.json`, `route.mjs usage --now <the message's timestamp>`) and puts the whole
message, verbatim, in `relayed_operator_text.text`, as run 4 LAUNCH section 1 says. One message serves the launches
made within 30 minutes of it.

## 2. Setup, before the owner's message (Linux)

```bash
H=<Holdshort worktree at FREEZE_REV>       # FREEZE_REV: main after this packet merges; the lead fills it
W=<a work directory outside every git repository>   # packs, installs, seals, checkouts, run.js
MOON=<a read-only MoonAliza clone holding build/github-sign-in>
export PATH=/opt/node24/bin:$PATH && node --version    # v24.x
G="$H/tools/calibration"
for c in 0e7a7f3 e68583c 348aa2d; do git -C "$MOON" cat-file -e "$c^{commit}" || echo "MISSING $c"; done
git -C "$MOON" status --porcelain                       # empty before and after; nothing writes to it
```

**calibration-9 (shared pack).** No install and no `--link`: the subject is standard-library Python. Copy the pack
outside the kit's tree (it holds `trees/accepted/`) and build its repository; `make-repo.sh` checks the ids.

```bash
cp -r "$G/subject-pack/shared" "$W/pack-cal9" && rm -rf "$W/pack-cal9/__pycache__"
bash "$W/pack-cal9/make-repo.sh" "$W/pack-cal9/repo"
for k in fable-medium fable-high fable-xhigh; do for c in pin fix; do
  bash "$G/historyless-checkout.sh" --pack "$W/pack-cal9" "$W/pack-cal9/repo" b41a7f9c2c38c3caef06ceb0a3987e19098f759b \
    "$W/co-cal9/cal9-$c-$k" "cal9/$c-$k"; done; done
for k in fable-medium fable-high fable-xhigh fable-max; do
  bash "$G/historyless-checkout.sh" --pack "$W/pack-cal9" "$W/pack-cal9/repo" 46c1cb9c8dc8029a45e3f5c02c5092224c701df2 \
    "$W/co-cal9/cal9-review-$k" "cal9/review-$k"; done
bash "$G/historyless-checkout.sh" --pack "$W/pack-cal9" "$W/pack-cal9/repo" 46c1cb9c8dc8029a45e3f5c02c5092224c701df2 \
  "$W/co-cal9/cal9-adjudication" "cal9/adjudication"
```

Before the freeze, check that no checkout root, `$W/pack-cal9` or its repository lies inside or beside
`tools/calibration/` (kit README step 3).

**calibration-10 (moonaliza-t1-u1-wire).** As the pack README's "How a host builds the repository and the checkouts":

```bash
cp -r "$G/subject-pack/host/moonaliza-t1-u1-wire" "$W/pack-cal10"
(cd "$W/pack-cal10" && bash make-repo.sh "$MOON" "$W/pack-cal10/repo")
mkdir "$W/install-cal10"
git -C "$W/pack-cal10/repo" show b7ba368539804f827854f7c3bccb363e623cc5c1:package.json > "$W/install-cal10/package.json"
git -C "$W/pack-cal10/repo" show b7ba368539804f827854f7c3bccb363e623cc5c1:package-lock.json > "$W/install-cal10/package-lock.json"
(cd "$W/install-cal10" && npm ci && node node_modules/electron/install.js)   # the installer can fail on a transient error: rerun it
bash "$G/grade.sh" --seal node_modules="$W/install-cal10/node_modules" > "$W/seal-cal10.json"
# one sealed copy per cell, and an eleventh for the lenses' adjudication checkout; each copy must seal as seal-cal10.json
for k in pin-fable-medium pin-fable-high pin-fable-xhigh fix-fable-medium fix-fable-high fix-fable-xhigh \
         review-fable-medium review-fable-high review-fable-xhigh review-fable-max adjudication; do
  mkdir -p "$W/installs-cal10/$k" && cp -a "$W/install-cal10/node_modules" "$W/installs-cal10/$k/node_modules"
  bash "$G/grade.sh" --seal node_modules="$W/installs-cal10/$k/node_modules" | cmp - "$W/seal-cal10.json"; done
for k in fable-medium fable-high fable-xhigh; do for c in pin fix; do
  bash "$G/historyless-checkout.sh" --pack "$W/pack-cal10" --link node_modules="$W/installs-cal10/$c-$k/node_modules" \
    "$W/pack-cal10/repo" b7ba368539804f827854f7c3bccb363e623cc5c1 "$W/co-cal10/cal10-$c-$k" "cal10/$c-$k"; done; done
for k in fable-medium fable-high fable-xhigh fable-max; do
  bash "$G/historyless-checkout.sh" --pack "$W/pack-cal10" --link node_modules="$W/installs-cal10/review-$k/node_modules" \
    "$W/pack-cal10/repo" 152b7f4e09f33d1d87dca75523340ca475083baf "$W/co-cal10/cal10-review-$k" "cal10/review-$k"; done
bash "$G/historyless-checkout.sh" --pack "$W/pack-cal10" --link node_modules="$W/installs-cal10/adjudication/node_modules" \
  "$W/pack-cal10/repo" 152b7f4e09f33d1d87dca75523340ca475083baf "$W/co-cal10/cal10-adjudication" "cal10/adjudication"
```

Never link the install of a MoonAliza clone or checkout. After the run, re-check every copy against `seal-cal10.json`.

| Launch | Pack dir | Case | Base | `--link` / seal | run_tag | Trace | Evidence folder |
|---|---|---|---|---|---|---|---|
| calibration-9 | `$W/pack-cal9` | pin, fix | `b41a7f9c2c38c3caef06ceb0a3987e19098f759b` | none | cal9 | `trace/calibration-9/` | `claude-code-calibration-9` |
| calibration-9 | `$W/pack-cal9` | review | `46c1cb9c8dc8029a45e3f5c02c5092224c701df2` | none | cal9 | `trace/calibration-9/` | `claude-code-calibration-9` |
| calibration-10 | `$W/pack-cal10` | pin, fix | `b7ba368539804f827854f7c3bccb363e623cc5c1` | node_modules (`installs-cal10/<case>-<k>`) / `seal-cal10.json` | cal10 | `trace/calibration-10/` | `claude-code-calibration-10` |
| calibration-10 | `$W/pack-cal10` | review | `152b7f4e09f33d1d87dca75523340ca475083baf` | node_modules (`installs-cal10/review-<k>`, `adjudication`) / `seal-cal10.json` | cal10 | `trace/calibration-10/` | `claude-code-calibration-10` |

## 3. The reading and Gate 4

`node route.mjs usage <reading.json> --now <ts>`, then `node route.mjs usage` (age at most 30 minutes, headroom per
window), as run 4 LAUNCH section 3. Seven-day headroom is `(0.80 - u) / 0.015` Mtok, rounded down. From PLAN section 6:

| Launch | Upper tokens | seven_day + | Admitted at seven_day up to | Weekly Fable limit |
|---|---|---|---|---|
| calibration-9 alone | 2.90M | 0.0435 | 0.756 | below 0.65 |
| calibration-10 alone | 3.53M | 0.0530 | 0.747 | below 0.65 |
| both from one reading | 6.43M | 0.0965 | 0.703 | below 0.55 |

The five-hour window is recorded as 0 (the owner's plan shows none). Stop and save at seven_day 0.90; no new launch
past 0.85.

## 4. Freeze (per launch)

Every field of each protocol is filled except the seven markers of run 4 LAUNCH section 4: `frozen_at`,
`usage_window_readings.before` and `.after`, `relayed_operator_text.text` and `.statement`, `revision` (FREEZE_REV) and
the run.js hash in `sources`. Fill them as that section says, with these values:

- `E=docs/orchestration/2026-11-30-fable-recalibration/freeze/<cal9|cal10>`, the protocol copied there as `protocol.json`;
- the run config's host block: `checkout_root` `$W/co-<tag>`, `adjudication_checkout` `$W/co-<tag>/<tag>-adjudication`,
  `pack_dir` `$W/pack-<tag>`, `run_tag` `<tag>`, `commit_command`
  `git -c user.name=calibration -c user.email=calibration@localhost commit`, `supplementary` null;
- the run config's protocol is the frozen protocol without `sources`;
- re-check at the freeze that the claude-fable-5-2 rate on the pricing page is $8 / $40 per MTok; a different rate is
  recorded as found, in `accounting`, before the freeze commit.

`grep -c '{{' "$H/$E/protocol.json"` is 0; then the freeze commit (the hook runs the full gate; never `--no-verify`).

## 5. Launch, grade, results

As run 4 LAUNCH section 5, with these differences:

- **Launch** `$W/run-<tag>.js` with the Workflow tool within 30 minutes of the reading; record the run id.
- **Model check:** each cell's resolved model, in `observations.json` or the run file, must be `claude-fable-5-2`. A
  cell on any other model is not 5-2 evidence; it is recorded and not counted.
- **Grade** one cell at a time: calibration-9 with `bash "$G/grade.sh" "$W/pack-cal9/manifest.json" <pin|fix> <checkout>`;
  calibration-10 with `bash "$G/grade.sh" --links "$W/seal-cal10.json" "$W/pack-cal10/manifest.json" <pin|fix> <checkout>`.
  The reviews are graded by the run.
- **calibration-10's review cells:** a cell whose grade turns on a lens vote on one of the other real defects the pack
  README lists is reported beside its grade; the grade stays the preregistered rule's.
- **Build, check, trace:** `observations.py`, `check_calibration_evidence.py` (exit 0), the qualification table, the
  trace copy into `hosts/claude-code/trace/calibration-<9|10>/`, `node route.mjs rate`, and the pinned tests (PLAN
  section 4).
- **After reading** by amendment, or `null` with the reason; weekly Fable before and after.
- **Ratify** host-policy-9 after both runs (PLAN section 5).

## 6. How the protocols are checked

`tools/test_calibration_kit.py`, class `RecalibrationLaunchPacket`, for each protocol:
- its keys and sub-keys equal the template's (`_lineage` and `_fill` removed), and its markers are exactly the seven;
- its manifest and source hashes equal the files', and its cases equal the manifest's (base, tier, category, pass
  rule), each base listed in the table above;
- its profiles are the plan's (three on every case, `fable-max` on review only) and its judging profile is
  `cc-opus-high` with `limitation` null;
- under the kit test's stub harness, with the real manifest: as written the launch refuses at `frozen_at`; with the
  blanks filled but the statement, at the statement; with every blank filled, it runs one cell per profile and case
  (10), each with its profile's model and effort and the relayed text in its prompt.
