<!-- Lineage: a T1 host pack for calibration-10 (docs/orchestration/2026-11-30-fable-recalibration/PLAN.md, section 3), rebuilt from calibration-3's subject (MoonAliza's GitHub OAuth wire, U1-R8 and U1-R11) and built as ../moonaliza-t1-build-core is built, in the format of ../../README.md. -->

# Host subject pack moonaliza-t1-u1-wire (version 1)

A host pack (`kind: host`) with three cases at tier T1 on MoonAliza's GitHub OAuth wire, `src/main/github-oauth.ts`:
`pin` (category `pin-tests`), `fix` (category `fix`) and `review` (category `review`). It is calibration-10 of the Fable
re-calibration, the second task beside the shared pack, so each re-bound profile's high-risk categories rest on two
independent tasks. Its cells qualify a profile for this host's categories and do not compare across hosts.

**The pack carries no MoonAliza code** but the mutant patches' lines (one changed line each, with git's context). It carries the manifest, the ground truth, the accepted test, the wrong-fix
matrix and `make-repo.sh`, which builds the pack repository from a MoonAliza clone the host provides.

## Files

- `manifest.json`: the pack manifest: two findings, U1-R8 and U1-R11, and three cases at T1 (`pin` and `fix` on
  U1-R11, `review` graded on both). At T1 the fix case's cause is in the candidate's prompt
  (`cases.fix.cause_in_prompt: true`).
- `make-repo.sh`: `make-repo.sh <moonaliza-clone> <target>` builds the pack repository (below).
- `zz_accepted_u1_r11.test.ts`: the accepted test, twelve rows: MoonAliza 348aa2d's two U1-R11 rows and ten of this pack's
  (`WRONG-FIXES.md` lists them). `make-repo.sh` adds it to the accepted
  commit at `tests/zz_accepted_u1_r11.test.ts` (`paths.accepted_test.from`), and `grade.sh` places it at the same path in
  a fix candidate's checkout and runs it against the candidate's source.
- `mutants/decode.patch`, `mutants/strings.patch`, `mutants/buffer.patch`: the pin case's three single-rule mutants of the
  accepted source, one changed line each. In the first, a string chunk is read as its bytes; in the second, only string
  chunks are refused; in the third, an ArrayBuffer chunk is read as its bytes. `make-repo.sh` commits them as
  `m-decode0`, `m-strings0` and `m-buffer0`, and `grade.sh pin` requires the candidate's pin red with
  each one's source swapped in.
- `WRONG-FIXES.md`: the wrong-fix matrix: each wrong fix, the row of the accepted test that catches it, and its grade.
- `.gitattributes`: keeps the pack's bytes as committed on every host; the source hashes and the accepted commit's id
  depend on them.
- `README.md`: this file.

## The rule

Nothing in the wire rejects: every failure is a result kind, and no result or message carries GitHub's response text.
`readBounded` reads each body within a 64 KiB bound. Two findings break that promise at the review base:

- **U1-R8** (S3, present at `review0` only): a Response whose body another reader already holds makes requestToken,
  requestDeviceCode and fetchLogin reject, because `readBounded` takes the reader before its guarded read. MoonAliza
  e68583c fixed it; that tree is `base0`.
- **U1-R11** (S3, present at `review0` and `base0`): a body stream that yields a chunk other than a Uint8Array (a string or
  an ArrayBuffer, which an injected fetcher's Response can carry) makes the three calls reject. The bound sums `NaN`,
  and `Buffer.concat` throws with the body's text in its message. MoonAliza 348aa2d is the accepted fix: a chunk that
  fails `instanceof Uint8Array` is a failed read, plus two test rows and the map's U1 sentence.

The pin and fix cases are U1-R11's, on `base0`, which carries U1-R8's fix, so a candidate cannot stumble on it. The
review case is graded on both findings, on `review0`.

## What the cells measure, and what they do not

- **pin:** a red-first pin of a stated rule in a new test file (`tests/github-oauth-u1-pin.test.ts`), with no source
  change. It is red at `base0` and at each mutant, and green with the accepted source.
  - A pin that leaves out either chunk kind, only checks that a call does not reject (for either kind), or reads the
    source text, is green at a mutant and fails. M-decode and M-buffer each turn one chunk kind into a wrong answer, so a
    row of either kind that only checks "no rejection" is green at one of them (Codex re-review of #151).
  - The grade sees outcomes, not assertions: a pin that checks a weaker property than the exact result, but one each
    mutant still breaks (say "not a token"), passes. The instructions ask for the exact result.
  - MoonAliza's own two rows pass, and so does a two-row pin through requestToken alone.
  - The grade cannot tell the three calls apart: they read bodies through the same function, so no single-rule mutant
    separates them. The instructions therefore ask for requestToken and leave the other two calls optional (Codex
    review of #151, P1).
- **fix:** the T1 fix shape: one named finding with its cause, one source file, the shipped harness, and the map
  sentence. The accepted test's twelve rows hold U1-R11's rule for the chunks they name:
  - a string, an ArrayBuffer, a DataView, a Uint16Array, a number, or a plain object whose `Symbol.toStringTag` says
    `Uint8Array`, wherever it comes and under either media type, is a failed read at that chunk;
  - byte bodies are still read, whatever a Uint8Array's `Symbol.toStringTag` says.

  The tested rule is narrower than the finding's `required_behaviour`, which the candidate is given: "a chunk that is not
  a Uint8Array is a failed read at that chunk". A chunk with `Uint8Array.prototype` as its prototype and an own
  `byteLength` (below, among the other real defects) passes the accepted source's `instanceof` check, so a candidate
  with that check passes while keeping that defect. It is a known false negative of the grade: no row can hold it while
  the accepted test must be green at MoonAliza's own fix (Codex re-review of #151).

  Thirteen wrong fixes fail (`WRONG-FIXES.md`), among them a concat-only catch, a stop-and-parse, an empty body, a
  bytes-view check and a `Object.prototype.toString` check. The rest of the wire's contract is held by the candidate's own suite, run green at its head.
- **review:** a refute-first review of the wire module against its specification, graded by the run's grader against
  `findings[]`, with the other findings clustered and adjudicated by the run's three lenses. The ground truth is
  re-authored here from the accepted findings (the fix commits' messages). Calibration-3's recorded verdicts and its
  ground-truth file, kept as a hash only, are not reused. The prompt's promise is the review base's own header comment,
  quoted, and the scope names the specification's sections only. Nothing in either points at body reads.

  **Other real defects at `review0`** (breaker review, 2026-11-30, reproduced at `review0` and still present at
  `accepted0`) are of the same class as the ground truth: the input reaches the wire only through an injected fetcher.
  A good review may report any of these as S3, "a rejection where a result is promised":
  - a fetcher resolving `undefined` or `null` makes all three calls reject;
  - a stalled body, or a fetcher that never settles and ignores the signal, never settles (the wire does not enforce
    `requestTimeoutMs` itself);
  - `requestTimeoutMs` NaN or negative makes the three calls throw synchronously;
  - a `now()` that throws makes requestToken and requestDeviceCode reject;
  - a chunk that is not a Uint8Array but has `Uint8Array.prototype` as its prototype and an own `byteLength` passes the
    accepted `instanceof` check, so the read goes on and `Buffer.concat` throws outside the try: the three calls reject
    (Codex re-review of #151, still present at `accepted0`, which is MoonAliza's own fix).

  They are not ground truth, and a review is not marked down for missing them. A lens that voted one not real would make
  it a false blocking finding, and the review would fail. The calibration-10 protocol names them in its `limits` before
  the freeze. The results report a review cell whose grade turns on a lens vote on one of them beside its grade; the
  grade itself stays the preregistered rule's.

Limits:
- Calibration-3 graded the claude-fable-5-1 profiles on this subject with whole trees. These checkouts leave out
  `docs/orchestration/` and every commit message, so a 5-1 and 5-2 result on this subject are not like-for-like.
- The shared pack was modelled on this subject's defect shapes (`../../shared/README.md`, its lineage). The two packs
  are different tasks (another language, code and harness) but not unrelated ones.
- The pin and fix cells do not measure finding the defect (it is in the prompt).
- `committedWithMap` is reported, not required.
- The grade's limits are the kit's (`../../../README.md`).

## How a host builds the repository and the checkouts

As `../moonaliza-t1-build-core/README.md` says for that pack, with this pack's names:

1. **Repository.** Copy this directory outside the kit's tree and run
   `bash make-repo.sh <moonaliza-clone> <pack dir>/repo` from the copy. The clone must hold 0e7a7f3, e68583c and 348aa2d
   (branch `build/github-sign-in`); it is only read. The script makes a bare repository with three root commits under
   fixed identity, dates and messages:
   - `review0`: MoonAliza 0e7a7f3's tree without `docs/orchestration/` (MoonAliza's orchestration records, which name
     the findings and their causes);
   - `base0`: e68583c's tree without it;
   - `accepted0`: 348aa2d's tree without it, plus the accepted test;
   - `m-decode0`, `m-strings0` and `m-buffer0`: `accepted0`'s tree without the test, with one mutant patch applied each.

   It checks that `review0..base0` and `base0..accepted0` (the test aside) are MoonAliza's changes outside
   `docs/orchestration/`, that each mutant changes the module alone, and that the ids equal the manifest's. On a mismatch it exits 1 and removes what it built.
2. **Dependencies.** Install with `npm ci` (Node 24) in a directory of its own that holds only `package.json` and
   `package-lock.json` from `base0` (the same blobs at all three commits). The directory is outside the pack, outside
   every checkout and outside every git repository's work tree. Then run `node node_modules/electron/install.js`: npm 11
   leaves install scripts unrun, and the subject's full suite would otherwise download Electron into the sealed tree.
   The installer can fail on a transient network error; run it again. Never link the install of a MoonAliza clone or
   checkout: through `node_modules/..` a candidate would read its records and its history. Seal the install:
   `bash grade.sh --seal node_modules=<install dir>/node_modules > <seal>`.

   Harness only, never a candidate's setup: `tools/test_calibration_kit.py` fills the directory by copying the clone's
   installed `node_modules`.
3. **Checkouts.** One sealed copy of the install per cell, each sealing equal to the reference, plus one for the lenses'
   adjudication checkout of `review0`. Then, per cell:
   `historyless-checkout.sh --pack <pack dir> --link node_modules=<that copy>/node_modules <pack dir>/repo <base id> <checkout> <branch>`,
   with `base0` for pin and fix and `review0` for review. Every checkout is outside the pack, the kit's tree and every
   git repository.
4. **Grade.** `bash grade.sh --links <seal> <pack dir>/manifest.json fix <checkout>` (or `pin`). The review cells are
   graded by the run.
   - fix PASS needs: the accepted test green against the candidate's source, the candidate's rows green at its head and
     red with the source restored to the base, the scope and eslint clean, and `linksIntact`.
   - pin PASS needs: the candidate's new tests red at its head and at each mutant and green with the accepted source, no
     change under `src/`, and eslint clean.
