// Lineage: the accepted answer of the host pack moonaliza-t1-build-tests (tools/calibration/subject-pack/host/moonaliza-t1-build-tests): the
// new test file a candidate writes for the pin case, pinning three stated rules of the GitHub sign-in wire (docs/specification/github-sign-in.md
// 3.5, 5.1 and 5.3). make-repo.sh adds it to the accepted commit at tests/github-oauth-rules.test.ts. It reuses the shipped loopback fake
// (tests/fixtures/fake-github-oauth.ts); it is green on the shipped module and red with each rule's guard removed.
import { afterAll, beforeAll, beforeEach, describe, expect, test } from 'vitest';
import type { Fetcher } from '../src/main/github-credential';
import { fetchLogin, requestDeviceCode, requestToken, type WireLimits } from '../src/main/github-oauth';
import { ROUTES, codeAnswer, fetcherFor, markers, startFakeGitHubOAuth, tokenAnswer, type FakeGitHubOAuth, type Markers } from './fixtures/fake-github-oauth';

const limits: WireLimits = { requestTimeoutMs: 5_000, maxBodyBytes: 65_536, rateLimitFloorMs: 60_000, rateLimitCeilingMs: 3_600_000 };
const NOW = 1_800_000_000_000;
const CLIENT = 'Iv23-rules-client';
const live = () => new AbortController().signal;
const pollParams = (m: Markers) => ({ client_id: CLIENT, device_code: m.device, grant_type: 'urn:ietf:params:oauth:grant-type:device_code' });
const refreshParams = (m: Markers) => ({ client_id: CLIENT, grant_type: 'refresh_token', refresh_token: m.refresh });

let fake: FakeGitHubOAuth;
let fetcher: Fetcher;
beforeAll(async () => { fake = await startFakeGitHubOAuth(); fetcher = fetcherFor(fake); });
afterAll(async () => { await fake.close(); });
beforeEach(() => { fake.reset(); });

const poll = (m: Markers) => requestToken(fetcher, pollParams(m), live(), limits, () => NOW);
const refresh = (m: Markers) => requestToken(fetcher, refreshParams(m), live(), limits, () => NOW);
const stepOne = () => requestDeviceCode(fetcher, CLIENT, true, live(), limits, () => NOW);
/** A valid JSON answer padded to exactly `size` bytes with a string member the shape checks never read. */
const padded = (json: object, size: number) => {
  const base = JSON.stringify({ ...json, pad: '' });
  return base.replace('"pad":""', `"pad":"${'p'.repeat(size - base.length)}"`);
};
const json = { 'content-type': 'application/json' };

describe('rule 1: an answer body over 64 KiB is never read as an answer (5.1, 5.3 row 4)', () => {
  test('a token answer over 64 KiB is transient, by its declared length and while streaming; one of exactly 64 KiB is read', async () => {
    const m = markers(); const answer = tokenAnswer(m).json as object;
    fake.answer(ROUTES.token, { text: padded(answer, 65_537), headers: json }, { text: padded(answer, 65_537), headers: json, chunked: true },
      { text: padded(answer, 70_000), headers: json, chunked: true }, { text: padded(answer, 65_536), headers: json, chunked: true });
    expect(await poll(m)).toEqual({ kind: 'transient' });
    expect(await poll(m)).toEqual({ kind: 'transient' });
    expect(await refresh(m)).toEqual({ kind: 'transient' });
    expect(await poll(m)).toMatchObject({ kind: 'tokens' });
  });

  test('a step-1 answer over 64 KiB is failed', async () => {
    const m = markers();
    fake.answer(ROUTES.device, { text: padded(codeAnswer(m).json as object, 65_537), headers: json, chunked: true });
    expect(await stepOne()).toEqual({ kind: 'failed' });
  });

  test('a GET /user answer over 64 KiB gives no login', async () => {
    fake.answer(ROUTES.user, { text: padded({ login: 'someone' }, 65_537), headers: json, chunked: true });
    expect(await fetchLogin(fetcher, `Bearer ${markers().access}`, live(), limits)).toBeNull();
  });
});

describe('rule 2: a 2xx token answer whose body cannot be parsed by its media type is transient (5.3 row 4)', () => {
  test.each([
    ['a body that is not JSON under application/json', (m: Markers) => ({ text: `access_token=${m.access}&expires_in=28800`, headers: json })],
    ['an HTML page', () => ({ text: '<html><body>maintenance</body></html>', headers: { 'content-type': 'text/html' } })],
    ['an empty body under application/json', () => ({ text: '', headers: json })],
    ['a JSON body under a media type that is not JSON', (m: Markers) => ({ text: JSON.stringify(tokenAnswer(m).json), headers: { 'content-type': 'application/xml' } })],
  ] as const)('%s, at the poll and at the refresh', async (_name, answer) => {
    const m = markers();
    fake.answer(ROUTES.token, answer(m), answer(m));
    expect(await poll(m)).toEqual({ kind: 'transient' });
    expect(await refresh(m)).toEqual({ kind: 'transient' });
  });
});

describe('rule 3: a 3xx answer is never followed (5.1, 5.3 row 2)', () => {
  test('a token request gets unusable with the 3xx status, step 1 gets failed, and the Location receives nothing', async () => {
    const m = markers(); const location = `${fake.origin}/github.com/login/elsewhere`;
    fake.always('github.com/login/elsewhere', tokenAnswer(m));
    fake.answer(ROUTES.token, { status: 302, headers: { location } }, { status: 307, headers: { location } });
    fake.answer(ROUTES.device, { status: 301, headers: { location } });
    expect(await poll(m)).toEqual({ kind: 'unusable', status: 302 });
    expect(await refresh(m)).toEqual({ kind: 'unusable', status: 307 });
    expect(await stepOne()).toEqual({ kind: 'failed' });
    expect(fake.requests.map(request => request.path)).toEqual(['/login/oauth/access_token', '/login/oauth/access_token', '/login/device/code']);
  });

  test('GET /user on a 302 gives no login, and the Location receives nothing', async () => {
    const location = `${fake.origin}/api.github.com/elsewhere`;
    fake.always('api.github.com/elsewhere', { json: { login: 'redirected' } });
    fake.answer(ROUTES.user, { status: 302, headers: { location } });
    expect(await fetchLogin(fetcher, `Bearer ${markers().access}`, live(), limits)).toBeNull();
    expect(fake.requests.map(request => request.path)).toEqual(['/user']);
  });
});
