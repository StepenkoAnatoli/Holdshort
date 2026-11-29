# Calibration run 4: launch packet (stage 4a and the four T1 runs)

Prepared 2026-11-29 in a cloud session. It covers the launches the plan names: stage 4a (R4-1, R4-2, R4-8; 12 `fix@T3`
cells) and the four T1 runs (R4-5, R4-6; calibration-5..8, 3 cells each). Nothing here has been launched.
What the lead still needs is listed in "What blocks a launch" below. The usage reading is one of those items, and the
owner provides it (section 1).

## 0. What blocks a launch

1. **The reading.** This cloud session's `rate_limit_event`s carry `seven_day` only, with no `five_hour` window. The
   latest, at 02:41:52Z, read seven_day 0.19 (resets 2026-12-05T18:00:00Z). `route.mjs usage` refuses a reading that
   lacks a window the policy names, so no compliant reading exists. The owner's message (section 1) is the reading.
2. **The freeze path fails the gate.** R4-8 puts the freeze commit in `docs/evidence/<date>/claude-code-calibration-4a/`.
   The regression gate runs `tools/check_calibration_evidence.py` over every `docs/evidence/*/claude-code-calibration*/`
   folder. A folder holding only `protocol.json`, as it is at the freeze, fails three checks:
   - scores-derivable: `scores.json is missing`;
   - scores-derivable: `observations.json is missing`;
   - prongs-declared: `adjudication.json is missing`.

   This was run on a scratch copy and reproduces. The pre-commit hook would therefore refuse the freeze commit. The lead
   decides one of the following and logs it in RUN.md:
   - (a) Freeze in `docs/orchestration/2026-10-19-calibration-run-4/freeze/<launch>/`. The gate does not discover that
     path. Move the folder into `docs/evidence/` with the results, keeping the frozen file's blob id unchanged.
   - (b) A kit or checker change that accepts a frozen folder that has not run yet. This is a unit of its own.

   The commands below write `$E` for whichever path is chosen.

   **Lead decision (2026-11-29): (a).** Freeze in `docs/orchestration/2026-10-19-calibration-run-4/freeze/<launch>/`
   and move the folder into `docs/evidence/<date>/claude-code-calibration-<n>/` in the results commit. Name the
   evidence folders with the run number the adapter reads (`calibration-4` for 4a and `calibration-5` to
   `calibration-8` for the T1 runs, per R4-8). That way the evidence check and the qualification table number them
   by name rather than by position. No checker change is made for this.
3. **The packs are on main.** 4a's pack came with #122 (6d04b8f), the T1 packs with #131 (4c6c130). Every protocol's
   manifest and source hashes and every case base in the table below are main's. `tools/test_calibration_kit.py`
   (`LaunchPacket`) fails the gate when a pack or kit file changes without the packet.
4. **No request file, no `decide`.** A calibration run is outside routing. The adapter README ('How to add evidence',
   item 1) says a qualification run cannot go through `dispatch`, since Gate 2 refuses the unqualified profiles. No
   request file exists for these launches, and the plan's `decide` commands cover the sr-* units only. The Gate 4 check
   for a launch is therefore the adapter's own `route.mjs usage` headroom against the launch's token estimate
   (section 3).
5. **The Workflow tool.** The launch uses it (kit README step 5). The lead's session must have it.

## 1. The owner's one required action (once per reading)

When the lead says the setup (section 2) is done, the owner sends one chat message. It reads the Claude usage page:

```
5-hour: <n>% used, resets <time, with time zone>
Weekly (all models): <n>% used, resets <day and time, with time zone>
Weekly Fable: <n>% used          (only if the page shows it)
go
```

The lead turns that message into two records:

- **The reading.** The lead writes `reading.json` and records it with `--now` set to the message's own timestamp:

  ```json
  {"windows": {"five_hour": {"utilization": <n/100>, "resets-at": "<ISO-8601 UTC>"},
               "seven_day": {"utilization": <n/100>, "resets-at": "<ISO-8601 UTC>"}},
   "note": "owner chat message <ts>: Claude usage page, 5-hour and weekly all-models percent/100; weekly Fable <n>% (not modelled); relayed by the lead because this cloud session's rate_limit_event carries seven_day only; deviation from usage-windows.source, logged in RUN.md"}
  ```

  - A reset given only as a duration ("in 2 hr 14 min") is converted as the message time plus that duration, rounded
    down to the minute.
  - `route.mjs` writes `source: "rate_limit_event"` on every record, whatever the input, so the `note` is the only place
    that names the real source.
  - The deviation goes into RUN.md in the same commit as the freeze.
- **The relayed operator text.** The owner's whole message, verbatim, becomes `relayed_operator_text.text`. The
  statement becomes exactly `the harness relays this operator text into every worker; the candidate preamble reconciles
  it` (R4-8, A-1).

One message serves only the launches made within 30 minutes of it. A single message is enough for:

- stage 4a, launched alone (R4-2);
- or the four T1 runs, if they are frozen in one commit and launched one after another inside those 30 minutes. In that
  case the Gate 4 check sums all four.

Launching each T1 run from its own reading takes four messages. Each "after" reading (protocol rule 5) is another
message. Without one, the amendment records `null` with the reason.

## 2. Setup, before the owner's message (Linux)

```bash
H=<Holdshort worktree at FREEZE_REV>       # FREEZE_REV: main after #122 and #131 merge; the lead fills it
O=<the #119 worktree, branch orchestration/calibration-run-4>   # the adapter's trace and this folder
W=<a work directory outside every git repository>                # packs, install, seals, checkouts, run.js
MOON=<a read-only MoonAliza clone holding build/github-sign-in>
export PATH=<Node 24>/bin:$PATH && node --version                 # v24.x; the cloud image puts Node 22 first
for c in 16f637f 01a8604 18a6d21 18a6d21^ 4b682ec; do git -C "$MOON" cat-file -e "$c^{commit}" || echo "MISSING $c"; done
git -C "$MOON" status --porcelain                                 # empty before and after; nothing writes to it
```

**Research-Kit pin** (research-collect only):

```bash
git clone --no-checkout https://github.com/StepenkoAnatoli/Research-Kit.git "$W/research-kit-pin"
git -C "$W/research-kit-pin" cat-file -e fcde0e6^{commit}
```

**Packs.** Copy each pack outside the kit's tree, then build its repository. `make-repo.sh` checks the ids against the
manifest; it exits 1 and removes what it built on a mismatch.

```bash
cp -r "$H/tools/calibration/subject-pack/host/moonaliza-x2-1" "$W/pack-4a"
(cd "$W/pack-4a" && bash make-repo.sh "$MOON" "$W/pack-4a/repo")
for p in build-core build-tests docs-mechanical; do
  cp -r "$H/tools/calibration/subject-pack/host/moonaliza-t1-$p" "$W/pack-$p"
  (cd "$W/pack-$p" && bash make-repo.sh "$MOON" "$W/pack-$p/repo"); done
cp -r "$H/tools/calibration/subject-pack/host/moonaliza-t1-research-collect" "$W/pack-research-collect"
(cd "$W/pack-research-collect" && bash make-repo.sh "$MOON" "$W/pack-research-collect/repo" "$W/research-kit-pin")
```

**Dependency installs.** `package.json` (9a5c47e) and `package-lock.json` (bb67874) are the same blobs at 16f637f,
01a8604, 18a6d21^ and 18a6d21 (checked on the clone). Each install sits outside every repository and never inside a
clone or a checkout.

> **Correction (2026-11-29, after stage 4a; run 4 amendments A-1, G-1, N-1):**
> - npm 11 blocks dependency install scripts by default, so `npm ci` alone leaves Electron's binary out. The subject's
>   CI runs `node node_modules/electron/install.js` after `npm ci`. Its full test suite downloads the binary on first
>   use, into the shared, sealed tree, and that broke 4a's seal for every cell. Run the installer before sealing.
> - The T1 runs get their own install, `$W/install-t1`, sealed as `seal-t1b.json`, and each T1 cell links its own
>   copy of it (`$W/installs-t1/<tag>-<k>`). No cell shares a writable tree with another cell or with 4a.
> - The other dependency install scripts (better-sqlite3, esbuild, electron-winstaller) stay unrun; the graded tests
>   do not need them.
> - The block below is what 4a actually ran. The T1 block after it replaces the `seal-t1.json` line.

```bash
mkdir "$W/install" "$W/empty-build"
git -C "$W/pack-4a/repo" show 4eaf584a0b72b36e71ca8f318ad9d9b4d04e8a2e:package.json > "$W/install/package.json"
git -C "$W/pack-4a/repo" show 4eaf584a0b72b36e71ca8f318ad9d9b4d04e8a2e:package-lock.json > "$W/install/package-lock.json"
(cd "$W/install" && npm ci)
G="$H/tools/calibration"
bash "$G/grade.sh" --seal node_modules="$W/install/node_modules" .build="$W/empty-build" > "$W/seal-4a.json"   # X2-1 links two names
bash "$G/grade.sh" --seal node_modules="$W/install/node_modules" > "$W/seal-t1.json"                        # build-core, build-tests
```

T1 (build-core, build-tests), as corrected:

```bash
mkdir "$W/install-t1" && cp "$W/install/package.json" "$W/install/package-lock.json" "$W/install-t1/"
(cd "$W/install-t1" && npm ci && node node_modules/electron/install.js)
bash "$G/grade.sh" --seal node_modules="$W/install-t1/node_modules" > "$W/seal-t1b.json"
# one copy per cell, so no cell reads a tree another cell can write (GPT review F20): each copy must seal as seal-t1b.json
for tag in cal5 cal6; do for k in haiku-high sonnet-high opus-high; do
  mkdir -p "$W/installs-t1/$tag-$k" && cp -a "$W/install-t1/node_modules" "$W/installs-t1/$tag-$k/node_modules"
done; done   # then link node_modules="$W/installs-t1/<tag>-<k>/node_modules" in that cell's checkout
```

**4a re-run (D-1), prepared 2026-11-29.** Run tag `cal4a2`, checkout root `$W/co-4a2`. Each of the 12 cells links its
own copy of the reference install (`$W/installs-4a2/<k>/node_modules`: `npm ci` plus Electron's installer, the tree of
`seal-reference-electron.json`), and every copy seals equal to that reference (`seal-4a2.json`, node_modules `42f933d4…`).
The protocol is `launch/protocol-4a.json`, unchanged. It is frozen to `freeze/4a2/` from the owner's reading and launched
alone (R4-2); its results become `claude-code-calibration-4`.

**Checkouts.** Make one per cell at `<checkout_root>/<run_tag>-<case>-<profile>`, on branch `<run_tag>/<case>-<profile>`.
Each checkout root is outside every repository.

```bash
for k in haiku-low haiku-medium haiku-high sonnet-low sonnet-medium sonnet-high opus-medium opus-high opus-xhigh fable-medium fable-high fable-xhigh; do
  bash "$G/historyless-checkout.sh" --pack "$W/pack-4a" --link node_modules="$W/install/node_modules" \
    "$W/pack-4a/repo" 4eaf584a0b72b36e71ca8f318ad9d9b4d04e8a2e "$W/co-4a/cal4a-fix-$k" "cal4a/fix-$k"; done
# T1: for k in haiku-high sonnet-high opus-high, per the table below (--link only where the pack has links)
```

| Launch | Pack dir | Case | Base (base0) | `--link` / seal | run_tag | Trace | Evidence folder |
|---|---|---|---|---|---|---|---|
| 4a | `$W/pack-4a` | fix | `4eaf584a0b72b36e71ca8f318ad9d9b4d04e8a2e` | node_modules / `seal-4a.json` | cal4a | `trace/calibration-4/` | `claude-code-calibration-4` |
| calibration-5 | `$W/pack-build-core` | fix | `a79d28530df2706a1ba3c2222eaed40c3c8c894a` | node_modules (`installs-t1/cal5-<k>`, one per cell) / `seal-t1b.json` | cal5 | `trace/calibration-5/` | `claude-code-calibration-5` |
| calibration-6 | `$W/pack-build-tests` | pin | `1a5af99e0407ede4a3481c1464891984f327ae1b` | node_modules (`installs-t1/cal6-<k>`, one per cell) / `seal-t1b.json` | cal6 | `trace/calibration-6/` | `claude-code-calibration-6` |
| calibration-7 | `$W/pack-research-collect` | gate | `51ff8b26f22157cc50314569599f31b50c091828` | none | cal7 | `trace/calibration-7/` | `claude-code-calibration-7` |
| calibration-8 | `$W/pack-docs-mechanical` | gate | `614120dc6e45d925e4bf14e6f5df7c66bf38ce10` | none | cal8 | `trace/calibration-8/` | `claude-code-calibration-8` |

Notes on the table:
- The numbers 5..8 follow the plan's category order. That order is the packet's proposal; R4-8 fixes only the range.
- The folder names follow the lead decision (item 2): `claude-code-calibration-<n>` matches the evidence check's
  `<host>-calibration-<n>` pattern, so the qualification table numbers each run by name.
- research-collect's gate needs Node 24 on `PATH` at grade time.

## 3. The reading and Gate 4 (in the #119 worktree)

```bash
cd "$O/hosts/claude-code"
node route.mjs usage <reading.json> --now <the owner's message timestamp>
node route.mjs usage        # age (max 30 min), headroom per window; no "dispatched and not in the reading" line
```

The launch is admitted when both of these hold:
- the reading is at most 30 minutes old at the launch;
- each window's headroom, in Mtok, is at least the launch's upper estimate below.

Headroom is `(stop-at - lead-reserve - utilization) / utilization-per-mtok`:
- five_hour: `(0.90 - 0.25 - u) / 0.05`, a limit of 0.65;
- seven_day: `(0.90 - 0.10 - u) / 0.015`, a limit of 0.80.

The standing rules still apply: stop and save at seven_day 0.90, and no new launch past 0.85.

| Launch | Tokens (plan) | five_hour + | seven_day + | Admitted at five_hour up to | seven_day up to |
|---|---|---|---|---|---|
| 4a (R4-2), upper | 9.6M | 0.48 | 0.144 | 0.17 | 0.656 |
| 4a (R4-2), lower | 4.8M | 0.24 | 0.072 | 0.41 | 0.728 |
| calibration-5 build-core | 948k (316k x 3) | 0.047 | 0.014 | 0.60 | 0.785 |
| calibration-6 build-tests | 750k (250k x 3) | 0.038 | 0.011 | 0.61 | 0.788 |
| calibration-7 research-collect | 696k (232k x 3) | 0.035 | 0.010 | 0.61 | 0.789 |
| calibration-8 docs-mechanical | 276k (92k x 3) | 0.014 | 0.004 | 0.63 | 0.795 |
| the four T1 runs from one reading | 2.67M | 0.134 | 0.040 | 0.51 | 0.759 |

The T1 medians are R4-6's figures, taken in the plan's category order.

**Lead decision (2026-11-29): the upper estimate binds.** 4a is admitted only at five_hour 0.17 or below. R4-2's
"below 0.30" was set before Gate 4's lead-reserve figure, and it would let the upper estimate overrun stop-at. Between
0.17 and 0.41, either wait for the five-hour reset or split 4a into two launches of six cells, each from its own
reading and each admitted against half the upper estimate (4.8M, admitted up to 0.41). The protocol's `profiles`
list is split in its declared order, and both halves share one freeze. The T1 runs follow R4-7: one launch each, in
the window after 4a.

R4-2 also asks for a clean reading below five_hour 0.30, launched alone. At 0.30, Gate 4's limit admits up to 7.0M
tokens, not the plan's upper 9.6M. Which estimate binds is the lead's call (R4-2's range). The three fable cells also
draw on the weekly Fable window, which the policy does not model; the owner's message reports it.

## 4. Freeze (per launch; 4a shown)

The protocols are in `launch/`, one per launch: `protocol-4a.json` and `protocol-t1-<category>.json`. Every field is
filled except the following, each marked `{{BLANK ...}}`, `{{FILL ...}}` or `{{DERIVED ...}}`:

| Field | Filled with |
|---|---|
| `frozen_at` | the UTC time just before the freeze commit |
| `usage_window_readings.before` | the reading as recorded (ts, both windows with resets, weekly Fable, the source note, nothing in flight) |
| `usage_window_readings.after` | at the freeze, exactly `taken after the run with nothing in flight; recorded by amendment` |
| `relayed_operator_text.text` | the owner's message, verbatim |
| `relayed_operator_text.statement` | exactly `the harness relays this operator text into every worker; the candidate preamble reconciles it` |
| `revision` (FILL) | FREEZE_REV |
| `sources["run.js ..."]` (DERIVED) | the filled script's sha256, computed in this step |

Every marker is a `{{...}}` string, so the launch step refuses a protocol that still holds one. The relayed text is not
scanned for placeholders, but its statement is, so the statement's marker stops a launch that has the text unfilled.

Before the freeze, check that each `subject_pack.manifest_sha256` still equals the hash of the manifest at FREEZE_REV.
The values are those of the pack branches, and on main for 4a. After the freeze, nothing in the protocol changes but
`run_id` and the amendments.

```bash
E=<the freeze folder chosen in section 0, item 2>
mkdir -p "$H/$E" && cp "$O/docs/orchestration/2026-10-19-calibration-run-4/launch/protocol-4a.json" "$H/$E/protocol.json"
# edit the six BLANK/FILL values in "$H/$E/protocol.json" (table above); write "$H/$E/README.md" with the frozen sections
python3 - "$H/$E/protocol.json" "$W/pack-4a/manifest.json" "$W/run-config-4a.json" "$W" <<'PY'
import json, sys
p, m, out, w = sys.argv[1:5]
proto = {k: v for k, v in json.load(open(p)).items() if k != "sources"}
host = {"checkout_root": f"{w}/co-4a", "adjudication_checkout": f"{w}/co-4a/cal4a-adjudication",  # no review case reads it
        "pack_dir": f"{w}/pack-4a", "run_tag": "cal4a",
        "commit_command": "git -c user.name=calibration -c user.email=calibration@localhost commit", "supplementary": None}
json.dump({"manifest": json.load(open(m)), "protocol": proto, "host": host}, open(out, "w"))
PY
# fill run.js with the kit README's step-4 snippet, run in $H: ... tools/calibration "$W/run-config-4a.json" > "$W/run-4a.js"
python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], encoding="utf-8", newline="").read().replace("\r\n", "\n").replace("\r", "\n").encode()).hexdigest())' "$W/run-4a.js"
# put that hash in sources["run.js (the filled template, kept outside the evidence folder)"]; then:
grep -c '{{' "$H/$E/protocol.json"          # 0
git -C "$H" add "$E" && git -C "$H" commit  # the freeze; the hook runs the full gate; never --no-verify
```

Every host path in `run-config` must be absolute and already resolved, because the launch step compares strings.

## 5. Launch, grade, results

1. **Launch** `$W/run-4a.js` with the Workflow tool, giving the script path, within 30 minutes of the reading.
   - Each cell's model and effort come from `protocol.profiles`, through `agent(..., {model, effort})`.
   - Record the run id the harness assigns in `protocol.json` (`run_id`) and in the folder's README, with the time.
2. **Grade** each finished cell, one at a time:
   `bash "$G/grade.sh" --links "$W/seal-4a.json" "$W/pack-4a/manifest.json" fix "$W/co-4a/cal4a-fix-<k>" > "$W/grades-4a/fix-<k>.json"`.
   - For the T1 runs use the case and seal from section 2's table. The gate packs take no `--links`.
   - Read each docs-mechanical report before using its grade. The checker holds the counts only as a set: a report
     that gives a run's counts to the wrong run (`before the change 75 passed; after it 2 failed and 73 passed`)
     passes, and so does a report wrapped whole in an HTML comment. Neither is in the pack README's limits, which
     the pack's hashes pin (final review, 2026-11-29).
3. **After reading.** The owner's message again, recorded by `route.mjs usage`. It goes in as an amendment, or `null`
   with the reason.
4. **Build:** `python3 "$G/observations.py" <journal> <run file> "$W/pack-4a/manifest.json" "$W/grades-4a" "$H/$E" --protocol "$H/$E/protocol.json"`.
   - The journal and the run file are the Workflow run's.
   - Copy `grade.sh` and `historyless-checkout.sh` into the folder (kit README step 8).
5. **Check:**
   - `python3 tools/check_calibration_evidence.py "$H/$E"` must exit 0.
   - Then `python3 tools/qualification_table.py`, and commit the regenerated `docs/evidence/qualification-table.md` with the folder.
6. **Request:** `python3 "$G/request.py" "$H/$E"` prints the results PR. The owner pushes it and opens it.
7. **Trace** (#119 worktree):
   - copy the generated `observations.json` and `results-table.md`, unedited, into `hosts/claude-code/trace/calibration-4/`;
   - then `node route.mjs rate`, which regenerates `trace/qualification-stats.json`.
8. **Ratify** host-policy-8 as a PR, after 4a and the T1 runs:
   - freeze host-policy-7 as `trace/policies/host-policy-7.json`;
   - add the run-id and `calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=1)` entries per profile;
   - make the `qualified-for` changes the qualification rules allow (build-core needs a second pass, R4-6);
   - add the README section and the tests.

## 6. How the protocols were checked

For each of the five protocols:
- its keys and sub-keys equal the template's (the `_lineage` and `_fill` keys removed);
- its markers are exactly the seven listed in section 4;
- its cases equal the manifest's (base, tier, category, pass rule).

Each protocol was also run through `run.template.js`'s launch step under the kit test's stub harness
(`tools/test_calibration_kit.py`: `run_config`, `execute_template`), with the real manifest:
- as written, the launch refuses at `frozen_at` before any agent starts;
- with the blanks filled except the statement, it refuses at `relayed_operator_text.statement`;
- with every blank holding a test value, it runs one cell per profile and case (4a: 12 fix cells; T1: 3 each), each with
  its profile's model and effort and the relayed text in its prompt;
- 4a's fix prompts do not carry the finding's cause (`cause_in_prompt` false).

The kit's `TemplateAndPrompts`, `RunTemplate` and `KitCaseTemplate` classes pass. `request.py` reads a results folder,
not a protocol, so it has nothing to check before a run.
