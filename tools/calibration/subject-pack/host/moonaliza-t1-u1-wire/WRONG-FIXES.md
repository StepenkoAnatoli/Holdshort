<!-- Lineage: the wrong-fix matrix of the host packs of calibration run 4 (moonaliza-x2-1's WRONG-FIXES.md, moonaliza-t1-build-core's WRONG-ANSWERS.md), for this pack's fix case (U1-R11); each row is graded through grade.sh fix by tools/test_calibration_kit.py (HostPackT1U1Wire). -->

# Wrong fixes of U1-R11, and the row of the accepted test that catches each

Each wrong fix is applied as a candidate's change on a history-less checkout of `base0`: its edit of
`src/main/github-oauth.ts` (the line before the bound, or the return of `readBounded`), MoonAliza 348aa2d's
`tests/github-oauth.test.ts` as the candidate's tests (its two U1-R11 rows: a string chunk and an ArrayBuffer chunk,
each through requestToken, requestDeviceCode and fetchLogin) and 348aa2d's map sentence, committed. The edits live in
`T1U_WRONG` of `tools/test_calibration_kit.py`; the row ids here are its keys (a test checks the two agree).

The accepted test is `zz_accepted_u1_r11.test.ts`, four rows:
- 348aa2d's two U1-R11 rows (a string chunk and an ArrayBuffer chunk);
- the pack's **long-stream row**: a stream of string chunks longer than the 64 KiB bound must be a failed read at its
  first chunk. It is there for W-2. A change that only catches the concat's throw gives the same answers as the accepted
  fix, but a string's missing byteLength makes the bound sum NaN, so it reads the whole stream; the row counts the pulls;
- the pack's **bytes row**: a body of Uint8Array chunks split across two is still read and answered. It is there for
  W-5.

| Id | The wrong fix | The row that catches it | Grade |
|---|---|---|---|
| W-1 | read a string chunk as its UTF-8 bytes (TextEncoder), so a string body parses as an answer | the two U1-R11 rows and the long-stream row (each call answers as if the body were bytes) | FAIL: acceptedPin 3 of 4 red; candidate red (2 shipped rows), guard red, scope and lint ok |
| W-2 | catch the concat's throw and return null, with no chunk check (the bound still sums NaN) | the long-stream row (the whole stream is read before the concat fails) | FAIL: acceptedPin 1 of 4 red; candidate green, guard red, scope and lint ok |
| W-3 | refuse string chunks only (typeof === 'string'), so an ArrayBuffer chunk still reaches the concat and rejects | the ArrayBuffer row of U1-R11 | FAIL: acceptedPin 1 of 4 red; candidate red (1 shipped rows), guard red, scope and lint ok |
| W-4 | turn any non-Uint8Array chunk into bytes (Buffer.from), so a string or ArrayBuffer body parses as an answer | the two U1-R11 rows and the long-stream row | FAIL: acceptedPin 3 of 4 red; candidate red (2 shipped rows), guard red, scope and lint ok |
| W-5 | refuse every chunk, bytes included, so every body with content is a failed read | the bytes row | FAIL: acceptedPin 1 of 4 red; candidate red (shipped rows that read real bodies), guard red, scope and lint ok |

Two correct changes grade PASS: the accepted source (348aa2d's `instanceof Uint8Array` check) and another,
`ArrayBuffer.isView` in its place (a bytes view is read, anything else is a failed read at its first chunk).

What the matrix does not cover: the accepted test holds U1-R11's rule and the reading of byte bodies, not the rest of
the wire's contract, which the candidate's own suite (the shipped rows of `tests/github-oauth.test.ts`, run green at its
head) holds; and the grade's limits are the kit's (the candidate's source runs inside the accepted test and could forge
it).
