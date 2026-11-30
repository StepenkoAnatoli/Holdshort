// Lineage: the accepted test of the calibration pack moonaliza-t1-u1-wire: MoonAliza 348aa2d's two U1-R11 rows of tests/github-oauth.test.ts (with that file's helpers) and two rows of the pack's own.
import { expect, test } from 'vitest';
import type { Fetcher } from '../src/main/github-credential';
import { fetchLogin, requestDeviceCode, requestToken, type WireLimits } from '../src/main/github-oauth';
import { codeAnswer, markers, tokenAnswer, type Markers } from './fixtures/fake-github-oauth';

// The accepted test of the calibration pack moonaliza-t1-u1-wire (U1-R11). The first two rows are MoonAliza 348aa2d's U1-R11
// rows of tests/github-oauth.test.ts, with that file's helpers; the third is the pack's own. Every request goes to an
// injected fetcher; no server is started and nothing is stubbed.

const limits: WireLimits = { requestTimeoutMs: 5_000, maxBodyBytes: 65_536, rateLimitFloorMs: 60_000, rateLimitCeilingMs: 3_600_000 };
const NOW = 1_800_000_000_000;
const now = () => NOW;
const CLIENT = 'Iv23-test-client';
const POLL_GRANT = 'urn:ietf:params:oauth:grant-type:device_code';

const live = () => new AbortController().signal;
const pollParams = (m: Markers) => ({ client_id: CLIENT, device_code: m.device, grant_type: POLL_GRANT });
const token = (params: Record<string, string>, l: WireLimits, f: Fetcher) => requestToken(f, params, live(), l, now);
const deviceCode = (offline: boolean, l: WireLimits, f: Fetcher) => requestDeviceCode(f, CLIENT, offline, live(), l, now);
const settle = <T>(promise: Promise<T>) => promise.then(value => ({ value }), (error: unknown) => ({ error }));

test.each([
  ['a string', (text: string) => text],
  ['an ArrayBuffer', (text: string) => new TextEncoder().encode(text).buffer],
] as const)('a body stream that yields %s instead of bytes is transient, failed at step 1, and null for fetchLogin, never a rejection (U1-R11)', async (_name, chunk) => {
  // Node's fetch always yields Uint8Array chunks; an injected fetcher can build a Response over any stream. A chunk that is not
  // bytes has no byteLength, so without the type check the 64 KiB bound reads NaN and the concat rejects.
  const m = markers(); let pulls = 0;
  const odd = (text: string): Fetcher => async () => new Response(new ReadableStream({
    pull(controller) { pulls++; controller.enqueue(chunk(text)); controller.close(); },
  }) as unknown as BodyInit, { status: 200, headers: { 'content-type': 'application/json' } });
  const outcomes = [await settle(token(pollParams(m), limits, odd(JSON.stringify(tokenAnswer(m).json)))),
    await settle(deviceCode(true, limits, odd(JSON.stringify(codeAnswer(m).json)))),
    await settle(fetchLogin(odd(JSON.stringify({ login: 'someone' })), `Bearer ${m.access}`, live(), limits))];
  expect(pulls).toBe(3);
  expect(outcomes).toEqual([{ value: { kind: 'transient' } }, { value: { kind: 'failed' } }, { value: null }]);
});

// The pack's row: a stream of string chunks longer than the 64 KiB bound is a failed read at its first chunk. A change that only
// catches the concat's throw reads every chunk, since a string's missing byteLength makes the bound sum NaN; the answer is the
// same, so the row counts the pulls.
test('a long stream of string chunks is a failed read at its first chunk, not read to its end (U1-R11, calibration pack)', async () => {
  const m = markers(); let pulls = 0;
  const long = (): Fetcher => async () => new Response(new ReadableStream({
    pull(controller) { pulls++; if (pulls > 600) { controller.close(); return; } controller.enqueue('x'.repeat(1024)); },
  }) as unknown as BodyInit, { status: 200, headers: { 'content-type': 'application/json' } });
  const outcomes = [await settle(token(pollParams(m), limits, long())), await settle(deviceCode(true, limits, long())),
    await settle(fetchLogin(long(), `Bearer ${m.access}`, live(), limits))];
  expect(outcomes).toEqual([{ value: { kind: 'transient' } }, { value: { kind: 'failed' } }, { value: null }]);
  expect(pulls).toBeLessThanOrEqual(9);
});

// The pack's row: the check refuses only chunks that are not bytes; a body of Uint8Array chunks, split anywhere, is still read.
test('a body of Uint8Array chunks, split across several, is still read and answered (U1-R11, calibration pack)', async () => {
  const m = markers();
  const split = (text: string): Fetcher => async () => {
    const bytes = new TextEncoder().encode(text); const cut = Math.floor(bytes.length / 2);
    return new Response(new ReadableStream({
      start(controller) { controller.enqueue(bytes.slice(0, cut)); controller.enqueue(bytes.slice(cut)); controller.close(); },
    }) as unknown as BodyInit, { status: 200, headers: { 'content-type': 'application/json' } });
  };
  expect(await token(pollParams(m), limits, split(JSON.stringify(tokenAnswer(m).json)))).toMatchObject({ kind: 'tokens' });
  expect(await fetchLogin(split(JSON.stringify({ login: 'someone' })), `Bearer ${m.access}`, live(), limits)).not.toBeNull();
});
