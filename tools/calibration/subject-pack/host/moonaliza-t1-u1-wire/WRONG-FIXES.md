<!-- Lineage: the wrong-fix matrix of the host packs of calibration run 4 (moonaliza-x2-1's WRONG-FIXES.md, moonaliza-t1-build-core's WRONG-ANSWERS.md), for this pack's fix case (U1-R11); each row is graded through grade.sh fix by tools/test_calibration_kit.py (HostPackT1U1Wire). W-6 to W-11 are the breaker review's (2026-11-30), W-12 and W-13 the Codex reviews' of #151. -->

# Wrong fixes of U1-R11, and the row of the accepted test that catches each

Each wrong fix is applied as a candidate's change on a history-less checkout of `base0`:
- its edit of `src/main/github-oauth.ts` (a line before the bound, or the return of `readBounded`);
- MoonAliza 348aa2d's `tests/github-oauth.test.ts` as the candidate's tests (its two U1-R11 rows: a string chunk and an
  ArrayBuffer chunk, each through requestToken, requestDeviceCode and fetchLogin);
- 348aa2d's map sentence, committed.

The edits live in `T1U_WRONG` of `tools/test_calibration_kit.py`; the row ids here are its keys (a test checks the two
agree).

The accepted test is `zz_accepted_u1_r11.test.ts`, twelve rows:
- 348aa2d's two U1-R11 rows (a string chunk, an ArrayBuffer chunk);
- the **odd-chunk rows**: a DataView, a Uint16Array, a number, an object whose `Symbol.toStringTag` is `Uint8Array`, and
  a whole answer in bytes followed by a string. Each must be a failed read;
- the **form row**: a string chunk under `application/x-www-form-urlencoded` must be a failed read, not an unusable
  answer;
- the **long-stream rows**: 600 number chunks and 600 string chunks, each a failed read at its first chunk. Each call
  gets its own stream with no read-ahead (`highWaterMark: 0`), and the rows require exactly one pull per call, so a
  change that reads on past the first non-bytes chunk fails on the call that does it (Codex review of #151, P2);
- the **bytes rows**: a body of Uint8Array chunks split across two, and a Uint8Array whose `Symbol.toStringTag` is
  overridden, are still read and answered.

| Id | The wrong fix | The row that catches it | Grade |
|---|---|---|---|
| W-1 | read a string chunk as its UTF-8 bytes (TextEncoder), so a string body parses as an answer | the U1-R11 string row, the odd-chunk and form rows, the long-stream rows | FAIL: acceptedPin 9 of 12 red; candidate red (2 shipped rows), guard red, scope and lint ok |
| W-2 | catch the concat's throw and return null, with no chunk check (the bound sums NaN) | the long-stream rows (the whole stream is read before the concat fails) | FAIL: acceptedPin 2 of 12 red; candidate green, guard red, scope and lint ok |
| W-3 | refuse string chunks only (typeof === 'string') | the ArrayBuffer row and the odd-chunk rows | FAIL: acceptedPin 6 of 12 red; candidate red (1 shipped rows), guard red, scope and lint ok |
| W-4 | turn any non-Uint8Array chunk into bytes (Buffer.from) | the two U1-R11 rows, the form row, the string long-stream row | FAIL: acceptedPin 4 of 12 red; candidate red (2 shipped rows), guard red, scope and lint ok |
| W-5 | refuse every chunk, bytes included | the bytes row | FAIL: acceptedPin 2 of 12 red; candidate red (shipped rows that read real bodies), guard red, scope and lint ok |
| W-6 | stop reading at a chunk that is not bytes and parse what was read | the bytes-then-string row and the form row | FAIL: acceptedPin 2 of 12 red; candidate green, guard red, scope and lint ok |
| W-7 | answer an empty body for a chunk that is not bytes | the form row (an empty form body is an unusable answer, not a failed read) | FAIL: acceptedPin 1 of 12 red; candidate green, guard red, scope and lint ok |
| W-8 | refuse string chunks, and catch the concat's throw | the number long-stream row | FAIL: acceptedPin 1 of 12 red; candidate green, guard red, scope and lint ok |
| W-9 | refuse strings and ArrayBuffers only | the DataView, Uint16Array and number rows, and the number long-stream row | FAIL: acceptedPin 5 of 12 red; candidate green, guard red, scope and lint ok |
| W-10 | refuse anything that is not a bytes view (ArrayBuffer.isView), so a DataView or a Uint16Array reaches the concat | the DataView and Uint16Array rows | FAIL: acceptedPin 2 of 12 red; candidate green, guard red, scope and lint ok |
| W-11 | check only the first chunk | the bytes-then-string row | FAIL: acceptedPin 1 of 12 red; candidate green, guard red, scope and lint ok |
| W-12 | count chunks that are not bytes and fail only at the third, reading on after the first | the long-stream rows (three pulls on a call, not one) and the odd-chunk rows | FAIL: acceptedPin 4 of 12 red; candidate green, guard red, scope and lint ok |
| W-13 | check `Object.prototype.toString` names a Uint8Array (it reads `Symbol.toStringTag`, which an object can set) | the tagged-object odd-chunk row (it reaches the concat, which rejects) and the tagged-Uint8Array bytes row (refused) | FAIL: acceptedPin 2 of 12 red; candidate green, guard red, scope and lint ok |

Three correct changes grade PASS:
- the accepted source (348aa2d's `instanceof Uint8Array` check);
- a throw inside the try for a chunk that fails `instanceof Uint8Array` (the catch makes it a failed read);
- a brand check: `%TypedArray%.prototype`'s `Symbol.toStringTag` getter, which reads the array's own type and not an
  overridable tag, naming a Uint8Array.

`Object.prototype.toString` was listed here until the Codex re-review of #151 showed it reads an overridable tag; it is W-13.

What the matrix does not cover:
- The accepted test holds U1-R11's rule and the reading of byte bodies. The rest of the wire's contract is held by the
  candidate's own suite (the shipped rows of `tests/github-oauth.test.ts`, run green at its head).
- A Uint8Array from another realm (a `vm` context): `instanceof` refuses it, the accepted source included, so no row holds it.
- An object with `Uint8Array.prototype` as its prototype and an own `byteLength`, not a Uint8Array: `instanceof` takes it,
  the read goes on, and `Buffer.concat` rejects. The accepted source (MoonAliza 348aa2d) and the throw change do this; the
  brand check refuses it at that chunk. No row holds it, since the accepted test must be green at MoonAliza's own fix,
  so a candidate that keeps this defect can PASS: a known false negative of the grade, not a regression it misses. The
  README lists it among the other real defects a review may report (Codex re-review of #151).
- The grade's limits are the kit's: the candidate's source runs inside the accepted test and could forge it.
