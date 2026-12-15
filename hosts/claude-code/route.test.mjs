// Tests for the Holdshort host adapter (route.mjs). Each test is named after the Holdshort
// fixture it mirrors (tests/smart_router_decisions.py and references/gates.md at fbe7bca).
// Node built-ins only: node --test docs/orchestration/smartrouter/route.test.mjs
import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, readdirSync, existsSync, appendFileSync, cpSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire, syncBuiltinESMExports } from 'node:module';
import {
  ADVISORY, CASH_UNCERTAINTY, RouterError, TIERS, TIERS_OFF, briefFingerprint, computeDecision, decide, dispatch,
  loadPolicy, rate, readLedger, recordOutcome, requestTier, status, validateBrief
} from './route.mjs';
// the exports added after the named import list above are read through the namespace, so a missing one fails only the
// tests that use it (red first), never the whole file at load
import * as route from './route.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROUTE = join(HERE, 'route.mjs');
// the committed policy carries the usage-windows block (fail-closed: no reading, no route); the base tests run against
// a feature-off fixture with that block deleted, written to a tmp file (lead's ruling R1(a)). Its source is host-policy-1,
// the policy the base tests were written under, frozen in trace/policies/host-policy-1.json (unit sr-policy-2), so a
// policy revision never moves them; the live policy has its own tests (section 'host-policy-2')
const COMMITTED_POLICY_PATH = join(HERE, 'host-policy.json');
const COMMITTED_POLICY = JSON.parse(readFileSync(COMMITTED_POLICY_PATH, 'utf8'));
// host-policy-2, frozen by unit sr-policy-3 (never edited). The usage-window tests were written against its usage block
// and its profile set (the speculative pairs of SW-1/SW-2), and the host-policy-2 assertions are about it: they run on
// this fixture, so revision 3 of the live policy never moves them. The live policy has its own tests (host-policy-3)
const HP2_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-2.json');
// host-policy-3, frozen by unit sr-policy-4 (never edited): the host-policy-3 assertions (its table, validation and
// routing, the README routing consequence, its usage tests) run on it, so revision 4 of the live policy never moves
// them. The live policy has its own tests (host-policy-4)
const HP3_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-3.json');
// host-policy-4, frozen by unit sr-policy-5 (never edited): the host-policy-4 assertions (its table, its routing, the
// README routing consequence of run 3, its rate tests) run on it, so revision 5 of the live policy never moves them.
// The live policy has its own tests (host-policy-5)
const HP4_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-4.json');
// host-policy-5, frozen by unit sr-policy-6 (never edited): the host-policy-5 assertions (its table, its routing, the
// README tiers section's routing consequence, its rate and dispatch tests) run on it, so revision 6 of the live policy
// never moves them. The live policy has its own tests (host-policy-6)
const HP5_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-5.json');
// host-policy-6, frozen by unit sr-policy-7 (never edited, G1): the host-policy-6 assertions (its table, its typed
// evidence, its routing, the README sections of revision 6, ADR-0003's frozen copy) run on it, so revision 7 of the
// live policy never moves them. It carries typed references, so it resolves them against the directory that holds
// trace/ (the fixture-root rule, E1). The live policy has its own tests (host-policy-7)
const HP6_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-6.json');
const HP6_POLICY = existsSync(HP6_POLICY_PATH) ? JSON.parse(readFileSync(HP6_POLICY_PATH, 'utf8')) : null;
// host-policy-7, frozen by the host-policy-8 ratification (never edited, H1): the host-policy-7 assertions (its diff from
// revision 6, its routing, G3's grade-entry support) run on it, so revision 8 of the live policy never moves them. Typed,
// so it resolves its references against the directory that holds trace/ (E1). The live policy has its own tests
// (host-policy-8)
const HP7_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-7.json');
const HP7_POLICY = existsSync(HP7_POLICY_PATH) ? JSON.parse(readFileSync(HP7_POLICY_PATH, 'utf8')) : null;
// host-policy-8 (amendment A1 included), frozen by the host-policy-9 ratification (never edited, I1): the host-policy-8
// assertions (its diff from revision 7, A1, its grade entries, its routing, the fable hold, its README table) run on it;
// revision 9 (the Fable re-bind) followed it
const HP8_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-8.json');
const HP8_POLICY = existsSync(HP8_POLICY_PATH) ? JSON.parse(readFileSync(HP8_POLICY_PATH, 'utf8')) : null;
// host-policy-9 (the Fable re-bind), frozen by host-policy-10 (never edited): the host-policy-9 assertions (its diff from
// revision 8, the 5-2 grade entries, its routing, the README section and table) run on it; the live policy is revision 10
// (Gate 3 verification contracts)
const HP9_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-9.json');
const HP9_POLICY = existsSync(HP9_POLICY_PATH) ? JSON.parse(readFileSync(HP9_POLICY_PATH, 'utf8')) : null;
const USAGE_POLICY_PATH = HP2_POLICY_PATH;
const USAGE_POLICY = JSON.parse(readFileSync(USAGE_POLICY_PATH, 'utf8'));
const BASE_POLICY = JSON.parse(readFileSync(join(HERE, 'trace', 'policies', 'host-policy-1.json'), 'utf8'));
// Every scratch directory of this run lives under one root, removed when the file's tests end.
const TMP_ROOT = mkdtempSync(join(tmpdir(), 'sr-host-run-'));
after(() => rmSync(TMP_ROOT, { recursive: true, force: true }));
const POLICY_PATH = archivedPath(mkdtempSync(join(TMP_ROOT, 'sr-host-fixture-')));
writeFileSync(POLICY_PATH, `${JSON.stringify(Object.fromEntries(Object.entries(BASE_POLICY).filter(([k]) => k !== 'usage-windows')), null, 2)}\n`);
const POLICY_TEXT = readFileSync(POLICY_PATH, 'utf8');
const POLICY = JSON.parse(POLICY_TEXT);
const NOW = '2026-10-17T19:00:00Z';
const DEADLINE = '2026-10-18T06:00:00Z';
const OPUS = POLICY.profiles.find((x) => x.id === 'cc-opus-high');
const OPUS_TUPLE = `(${OPUS.id}, ${POLICY.harness.id}, anthropic, ${OPUS.model}, ${OPUS.effort}, ${OPUS.config})`;

function tmp() { return mkdtempSync(join(TMP_ROOT, 'sr-host-test-')); }
// a copy of an archived revision (host-policy-1..9) is written where its frozen copy is, under <dir>/trace/policies/:
// Gate 3 keeps the text rule those revisions were decided under only there (loadPolicy). Its typed references still
// resolve against <dir> (policyRoot)
// a changed copy of an archived revision is not that revision's frozen content, so Gate 3 reads it structurally (GPT
// review of #193, finding 2). The tests that change one change something else, so the copy carries contracts that give
// the request helpers' checks (run '<name>', expect 'pass') Gate 3's outcome under the text rule: a command contract per
// name, a review contract per review name. Frozen content, and its feature-off form, is written as it is
function policyJson(p) {
  const digest = createHash('sha256').update(route.canonicalJson(p)).digest('hex');
  const frozen = (route.ARCHIVED_CONTENT_SHA256[p['policy-revision']] ?? []).includes(digest);
  if (!frozen && p['verification-contracts'] === undefined) {
    const names = [...new Set(Object.values(p.categories).flatMap((c) => c.verification))];
    p['verification-contracts'] = Object.fromEntries(names.map((n) => [n, /review/i.test(n) ? { kind: 'review' } : { kind: 'command', 'any-of': [{ argv: ['run', n], expect: 'pass', 'extra-args': 'none' }] }]));
  }
  return JSON.stringify(p, null, 2);
}

function archivedPath(dir, name = 'host-policy.json') {
  const d = join(dir, 'trace', 'policies');
  mkdirSync(d, { recursive: true });
  return join(d, name);
}

// the current project-stop state every dispatch must carry (N4): nothing stopped
const CLEAR = { redSuite: false, gateOff: false, researchGateFailing: false };
const CLEAR_JSON = JSON.stringify(CLEAR);

function checksFor(category) {
  return POLICY.categories[category].verification.map((name) => ({ command: `run '${name}'`, expect: 'pass' }));
}

function req(over = {}) {
  const category = over.category ?? 'review';
  return {
    taskId: 't-1', objective: 'an objective', category, unit: 'unit-a', permittedEffects: ['docs/x.md'],
    sources: ['docs/src.md'], nonGoals: ['no push'], acceptanceChecks: checksFor(category), needsVision: false,
    dataClasses: ['repo-code'], projectStop: { redSuite: false, gateOff: false, researchGateFailing: false },
    previousResult: null, deadline: DEADLINE, now: NOW, ...over
  };
}

function policyWith(mutate) {
  const p = JSON.parse(POLICY_TEXT);
  mutate(p);
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  return path;
}

// every CLI call runs on the feature-off fixture unless it names a policy itself (R1(a))
function cli(args) {
  const withPolicy = args.includes('--policy') ? args : [...args, '--policy', POLICY_PATH];
  const r = spawnSync(process.execPath, [ROUTE, ...withPolicy], { encoding: 'utf8' });
  return { code: r.status, stdout: r.stdout, stderr: r.stderr };
}

function writeJson(obj) {
  const path = join(tmp(), 'in.json');
  writeFileSync(path, JSON.stringify(obj));
  return path;
}

function outcome(over = {}) {
  return {
    'task-id': 't-1', outcome: 'verification-failed',
    evidence: { checks: [{ command: 'node --test', 'exit-code': 1, 'output-ref': 'run-1.log' }], 'actual-spend': null, 'files-touched': ['docs/x.md'], notes: 'one failing check' },
    'original-brief-fingerprint': 'none', 'owner-profile': 'cc-opus-high', ...over
  };
}

const run = (r, opts = {}) => decide(r, { policyPath: POLICY_PATH, ...opts });

// ---------------------------------------------------------------------------------------------
// Gate 1 - permissions / privacy / workflow
// ---------------------------------------------------------------------------------------------
test('S03: local-only data denies every cloud profile at Gate 1 before anything else; route blocked', () => {
  const d = computeDecision(req({ dataClasses: ['repo-code', 'local-only'] }), loadPolicy(POLICY_PATH), []);
  assert.equal(d.route, 'blocked');
  for (const p of POLICY.profiles) {
    const c = d.candidates[p.id];
    assert.equal(c.eligible, false, p.id);
    assert.equal(c['first-failing-gate'], 1, p.id);
    assert.match(c.reason, /data class 'local-only' is forbidden/);
    // nothing past Gate 1 was evaluated (S17a/S17b: no Gate 2 reasons leak)
    assert.deepEqual(c.walkthrough.slice(1).map((g) => g.result), ['not-reached', 'not-reached', 'not-reached', 'not-reached']);
  }
});

test('S17a/S17b: unknown profile, unknown category, unknown data class, escaping path and unprovidable isolation deny at Gate 1', () => {
  const policy = loadPolicy(POLICY_PATH);
  const unknownProfile = computeDecision(req({ candidates: ['cc-ghost', 'cc-opus-high'] }), policy, []);
  assert.equal(unknownProfile.candidates['cc-ghost']['first-failing-gate'], 1);
  assert.match(unknownProfile.candidates['cc-ghost'].reason, /unknown profile 'cc-ghost' \(default deny\)/);
  assert.equal(unknownProfile.route, 'delegate');

  const unknownCategory = computeDecision(req({ category: 'review', acceptanceChecks: checksFor('review') }), policy, []);
  assert.equal(unknownCategory.route, 'delegate');
  const badCat = computeDecision({ ...req(), category: 'astrology' }, policy, []);
  assert.equal(badCat.route, 'blocked');
  assert.match(badCat.candidates['cc-opus-high'].reason, /unknown category 'astrology'/);

  const unknownClass = computeDecision(req({ dataClasses: ['customer-pii'] }), policy, []);
  assert.equal(unknownClass.route, 'blocked');
  assert.match(unknownClass.candidates['cc-opus-high'].reason, /data class 'customer-pii' not covered by authorization/);

  const escaping = computeDecision(req({ permittedEffects: ['../outside.txt'] }), policy, []);
  assert.equal(escaping.route, 'blocked');
  assert.match(escaping.candidates['cc-opus-high'].reason, /permitted effect '..\/outside.txt' is outside the repository/);

  const container = computeDecision(req({ requiredIsolation: 'ephemeral-container' }), policy, []);
  assert.equal(container.route, 'blocked');
  assert.match(container.candidates['cc-opus-high'].reason, /isolation ephemeral-container required; host provides at most worktree\+branch/);
});

test('S09: a project stop rule (red suite) blocks new work at Gate 1 and names the stop', () => {
  const d = computeDecision(req({ projectStop: { redSuite: true, gateOff: false, researchGateFailing: false } }), loadPolicy(POLICY_PATH), []);
  assert.equal(d.route, 'blocked');
  for (const p of POLICY.profiles) {
    assert.equal(d.candidates[p.id]['first-failing-gate'], 1);
    assert.match(d.candidates[p.id].reason, /^project stop: red suite/);
  }
  const g = computeDecision(req({ projectStop: { redSuite: false, gateOff: true, researchGateFailing: false } }), loadPolicy(POLICY_PATH), []);
  assert.match(g.candidates['cc-opus-high'].reason, /^project stop: GATE_OFF or --no-verify in use/);
});

// Gate 1 and credentials (gates.md Gate 1; tools/check_secrets.py's patterns). Every value is assembled at run time, so
// no credential-shaped string is tracked in this file (check_secrets scans the tree)
const SECRET = {
  'key-assignment': `api_${'key = '}${'Zq'.repeat(10)}`,
  'anthropic-key': `sk-${'ant-'}${'A1'.repeat(12)}`,
  'openai-style-key': `sk-${'proj-'}${'B2'.repeat(10)}`,
  'generic-sk-key': `sk-${'C3'.repeat(13)}`,
  'bearer-token': `Authorization: ${'Bearer '}${'D4'.repeat(10)}`
};
const SECRET_VALUES = Object.values(SECRET).map((s) => s.replace(/^.*?(sk-|= |Bearer )/, ''));
const leaks = (text) => SECRET_VALUES.filter((v) => text.includes(v));

test('Gate 1: a credential-shaped value anywhere in the request denies every candidate at Gate 1, first, and names the class and field, never the value', () => {
  const policy = loadPolicy(POLICY_PATH);
  const cases = [
    [{ objective: `fetch the data with ${SECRET['key-assignment']}` }, 'key-assignment at objective'],
    [{ sources: ['docs/src.md', `see ${SECRET['anthropic-key']}`] }, 'anthropic-key, generic-sk-key at sources[1]'],
    [{ acceptanceChecks: [{ command: `curl -H '${SECRET['bearer-token']}' x`, expect: 'pass' }, ...checksFor('review')] }, 'bearer-token at acceptanceChecks[0].command'],
    [{ nonGoals: [SECRET['openai-style-key']] }, 'openai-style-key, generic-sk-key at nonGoals[0]'],
    [{ unit: `unit ${SECRET['generic-sk-key']}` }, 'generic-sk-key at unit'],
    [{ previousResult: outcome({ evidence: { ...outcome().evidence, notes: SECRET['key-assignment'] } }) }, 'key-assignment at previousResult.evidence.notes'],
    // a key of the request is scanned too, and is not named by its text
    [{ [SECRET['key-assignment']]: 'x' }, 'key-assignment at <key>'],
    // a data class and a category are scanned before Gate 1 prints either
    [{ dataClasses: [SECRET['generic-sk-key']] }, 'generic-sk-key at dataClasses[0]'],
    [() => ({ ...req(), category: SECRET['openai-style-key'] }), 'openai-style-key, generic-sk-key at category'],
    // GPT review of #193: what Python's re reads as whitespace (U+001C-U+001F, U+0085) or as i under (?i) (U+0130,
    // U+0131) and JavaScript's did not
    ...['\u001c', '\u001d', '\u001e', '\u001f', '\u0085'].map((ws, i) => [{ unit: `token${ws}=${'Ws'.repeat(6)}`, sources: [`docs/${i}.md`] }, 'key-assignment at unit']),
    [{ objective: `ap\u0130_key = ${'Zq'.repeat(10)}` }, 'key-assignment at objective'],
    [{ objective: `Author\u0131zation: Bearer ${'D4'.repeat(10)}` }, 'bearer-token at objective']
  ];
  for (const [over, where] of cases) {
    const d = computeDecision(typeof over === 'function' ? over() : req(over), policy, []);
    assert.equal(d.route, 'blocked', where);
    for (const [id, c] of Object.entries(d.candidates)) {
      assert.equal(c['first-failing-gate'], 1, `${where}: ${id}`);
      assert.equal(c.reason, `credential-shaped value in the request (${where}): a brief never carries credentials; denied before any transmission to anthropic (value not shown)`, `${where}: ${id}`);
      assert.deepEqual(c.walkthrough.slice(1).map((g) => g.result), ['not-reached', 'not-reached', 'not-reached', 'not-reached'], `${where}: ${id}`);
    }
    assert.deepEqual(leaks(d.text), [], where);
    assert.deepEqual(leaks(JSON.stringify({ ...d, text: '' })), [], `${where}: nothing in the decision object`);
  }
  // several findings are all named, in request order
  const two = computeDecision(req({ objective: SECRET['key-assignment'], nonGoals: [SECRET['anthropic-key']] }), policy, []);
  assert.match(two.candidates['cc-opus-high'].reason, /\(key-assignment at objective; anthropic-key, generic-sk-key at nonGoals\[0\]\)/);
  // a policy that permits a 'secrets' data class and forbids nothing still denies it: the rule is not a data class
  const lax = loadPolicy(policyWith((p) => { p.authorization['data-classes-permitted'].push('secrets'); p.authorization['data-classes-forbidden'] = []; }));
  const d = computeDecision(req({ dataClasses: ['repo-code', 'secrets'], objective: SECRET['bearer-token'] }), lax, []);
  assert.equal(d.route, 'blocked');
  assert.match(d.candidates['cc-opus-high'].reason, /^credential-shaped value in the request \(bearer-token at objective\)/);
  // ordinary words are not credentials
  const plain = computeDecision(req({ objective: 'rotate the token: see docs; the password reset flow and task-0123456789abcdefghijklmnop' }), policy, []);
  assert.equal(plain.route, 'delegate');
});

test('Gate 1: decide never writes a credential-shaped value - the stored request is redacted (its digest is of the stored copy), stdout, stderr and the ledger carry no value; the route is blocked, exit 0', () => {
  const trace = tmp();
  const request = req({ taskId: 'sec-1', objective: `use ${SECRET['key-assignment']} then ${SECRET['anthropic-key']}`, acceptanceChecks: [{ command: `curl -H '${SECRET['bearer-token']}'`, expect: 'pass' }, ...checksFor('review')] });
  const r = cli(['decide', writeJson(request), '--trace', trace]);
  assert.equal(r.code, 0, r.stderr);
  assert.deepEqual(leaks(r.stdout + r.stderr), []);
  assert.match(r.stdout, /^Route: {13}blocked$/m);
  const text = readFileSync(join(trace, 'decisions', 'sec-1-1.json'), 'utf8');
  assert.deepEqual(leaks(text), []);
  assert.deepEqual(leaks(readFileSync(join(trace, 'ledger.jsonl'), 'utf8')), []);
  const file = JSON.parse(text);
  assert.equal(file.request.objective, 'use [redacted: key-assignment] then [redacted: anthropic-key]');
  assert.equal(file.request.acceptanceChecks[0].command, "curl -H '[redacted: bearer-token]'");
  assert.deepEqual(file.request.acceptanceChecks.slice(1), request.acceptanceChecks.slice(1), 'the rest is stored as given');
  assert.equal(file['inputs-sha256'], createHash('sha256').update(route.canonicalJson(file.request)).digest('hex'));
  assert.equal(file.decision.route, 'blocked');
  // GPT review of #193: a value behind U+0085 (whitespace to Python's re) is denied and redacted too
  const nel = req({ taskId: 'sec-5', objective: `token\u0085=${'Nl'.repeat(10)}` });
  const rn = cli(['decide', writeJson(nel), '--trace', trace]);
  assert.equal(rn.code, 0, rn.stderr);
  assert.match(rn.stdout, /^Route: {13}blocked$/m);
  const nelFile = readFileSync(join(trace, 'decisions', 'sec-5-1.json'), 'utf8');
  assert.ok(!(rn.stdout + nelFile + readFileSync(join(trace, 'ledger.jsonl'), 'utf8')).includes('Nl'.repeat(10)), 'the value is nowhere');
  assert.equal(JSON.parse(nelFile).request.objective, '[redacted: key-assignment]');
  // a request with no credential-shaped value is stored exactly as given (every decision before this rule)
  const clean = req({ taskId: 'sec-2' });
  assert.equal(cli(['decide', writeJson(clean), '--trace', trace]).code, 0);
  assert.deepEqual(JSON.parse(readFileSync(join(trace, 'decisions', 'sec-2-1.json'), 'utf8')).request, clean);
});

test('Gate 1: a credential-shaped taskId, candidate id, difficultyTier or request file is refused (exit 2) without writing or echoing the value', () => {
  const trace = tmp();
  for (const [request, re] of [
    // the task id names the decision file and every ledger record, and a candidate id is printed in the gate walk
    [req({ taskId: SECRET['anthropic-key'] }), /^route\.mjs: invalid request: taskId is shaped like a credential \(anthropic-key, generic-sk-key\); ids are printed and written as given, so nothing is written$/m],
    [req({ taskId: 'sec-4', candidates: ['cc-opus-high', SECRET['generic-sk-key']] }), /^route\.mjs: invalid request: candidates\[1\] is shaped like a credential \(generic-sk-key\); ids are printed and written as given, so nothing is written$/m],
    [req({ taskId: 'sec-3', difficultyTier: SECRET['generic-sk-key'] }), /difficultyTier must be "T1", "T2" or "T3" when present \(got "\[redacted: generic-sk-key\]"\)/]
  ]) {
    const r = cli(['decide', writeJson(request), '--trace', trace]);
    assert.equal(r.code, 2, r.stdout);
    assert.match(r.stderr, re);
    assert.deepEqual(leaks(r.stdout + r.stderr), []);
  }
  const bad = join(tmp(), 'in.json');
  writeFileSync(bad, `{"objective": ${SECRET['key-assignment']}}`);
  const r = cli(['decide', bad, '--trace', trace]);
  assert.equal(r.code, 2);
  assert.match(r.stderr, /is not JSON/);
  assert.deepEqual(leaks(r.stdout + r.stderr), []);
  assert.ok(!existsSync(join(trace, 'decisions')) && !existsSync(join(trace, 'ledger.jsonl')), 'nothing written');
});

// The break test of #193's head 648a48d (contract probes from a fresh reader, H1-H15) found what the request's written
// forms, the names built from it and the error messages could still carry. `shapedLines` is check_secrets.py's reading
// (each line on its own) with this adapter's patterns, which find at least what Python's do
const shapedLines = (text) => text.split('\n').filter((l) => route.secretClassesOf(l).length);
const PW = `pass${'word'}`;
const TOK = `tok${'en'}`;

test('Gate 1: a key and its value are scanned as the one line the decision file writes them on, a path that names a field is redacted, and a unit whose branch hint would be credential-shaped is denied (break test of #193: H1, H2, H4)', () => {
  const policy = loadPolicy(POLICY_PATH);
  const cases = [
    // H1: neither the key nor the value is credential-shaped alone; the line `"password": "..."` is
    [{ [PW]: `correct${'horsebatterystaple'}` }, `key-assignment at ${PW}`],
    [{ [TOK]: 1234567890123 }, `key-assignment at ${TOK}`],
    [{ previousResult: outcome({ evidence: { ...outcome().evidence, [TOK]: `abcdef${'ghijklmn'}` } }) }, `key-assignment at previousResult.evidence.${TOK}`],
    // H4: the Brief's branch hint is build/<the unit, lower-cased, each run of other characters a '-'>
    [{ unit: `SK ANT ${'A'.repeat(24)}` }, 'anthropic-key, generic-sk-key at unit, as the Brief\'s branch hint'],
    [{ unit: `Sk.Proj.${'Abcdefghijklmnopq'}` }, 'openai-style-key at unit, as the Brief\'s branch hint'],
    // H2: two keys that are clean alone join into a bearer-token-shaped path; the path is redacted
    [{ [`authorization: bearer ${'abcdefgh'}`]: { ijklmnop: SECRET['anthropic-key'] } }, 'anthropic-key, generic-sk-key at [redacted: bearer-token]']
  ];
  for (const [over, where] of cases) {
    const d = computeDecision(req(over), policy, []);
    assert.equal(d.route, 'blocked', where);
    for (const [id, c] of Object.entries(d.candidates)) {
      assert.equal(c['first-failing-gate'], 1, `${where}: ${id}`);
      assert.equal(c.reason, `credential-shaped value in the request (${where}): a brief never carries credentials; denied before any transmission to anthropic (value not shown)`, `${where}: ${id}`);
    }
    assert.deepEqual(shapedLines(d.text), [], where);
    assert.deepEqual(shapedLines(JSON.stringify({ ...d, text: '' }, null, 1)), [], `${where}: the decision object`);
  }
  // a key that is not a keyword, and a short value, are not credentials
  for (const over of [{ notes: `correct${'horsebatterystaple'}` }, { [PW]: 'short' }, { unit: 'SK ANT short' }]) assert.equal(computeDecision(req(over), policy, []).route, 'delegate', JSON.stringify(over));
});

test('Gate 1: decide writes no credential-shaped line - a key and its value, a joined path, two keys that redact alike keep both entries (break test of #193: H1, H2, H14)', () => {
  const trace = tmp();
  const check = (request, name) => {
    const r = cli(['decide', writeJson(request), '--trace', trace]);
    assert.equal(r.code, 0, r.stderr);
    assert.match(r.stdout, /^Route: {13}blocked$/m, name);
    const text = readFileSync(join(trace, 'decisions', `${request.taskId}-1.json`), 'utf8');
    assert.deepEqual(shapedLines(r.stdout + r.stderr), [], `${name}: stdout`);
    assert.deepEqual(shapedLines(text), [], `${name}: decision file`);
    assert.deepEqual(shapedLines(readFileSync(join(trace, 'ledger.jsonl'), 'utf8')), [], `${name}: ledger`);
    return JSON.parse(text);
  };
  const h1 = check(req({ taskId: 'bt-1', [PW]: `correct${'horsebatterystaple'}`, [TOK]: 1234567890123 }), 'H1');
  assert.deepEqual([h1.request[PW], h1.request[TOK]], ['[redacted: key-assignment]', '[redacted: key-assignment]']);
  assert.equal(h1['inputs-sha256'], createHash('sha256').update(route.canonicalJson(h1.request)).digest('hex'));
  check(req({ taskId: 'bt-2', [`authorization: bearer ${'abcdefgh'}`]: { ijklmnop: SECRET['anthropic-key'] } }), 'H2');
  // H14: the stored copy keeps every entry, so its digest binds the whole request
  const keyA = `sk-${'ant-'}${'A'.repeat(20)}1`;
  const keyB = `sk-${'ant-'}${'A'.repeat(20)}2`;
  const h14 = check(req({ taskId: 'bt-3', [keyA]: 'first', [keyB]: 'second', '[redacted: anthropic-key] #2': 'literal' }), 'H14');
  // in the request's order: a key kept as given keeps its text, so the second redacted key skips '#2'
  assert.deepEqual(Object.entries(h14.request).filter(([k]) => k.startsWith('[redacted')), [['[redacted: anthropic-key]', 'first'], ['[redacted: anthropic-key] #3', 'second'], ['[redacted: anthropic-key] #2', 'literal']]);
});

test('Gate 1: no error message echoes a credential or part of one - a difficultyTier shaped through a tab or quote, a task id shaped once its sequence number follows, a JSON excerpt, dispatch and status ids, --project-stop, --deviation (break test of #193: H3, H5, H6, H7, H11)', () => {
  const trace = tmp();
  const material = ['Zq'.repeat(4), 'A1'.repeat(4), 'D4'.repeat(4), 'Ws'.repeat(4), `${'A'.repeat(8)}`];
  const quiet = (r, name) => { assert.deepEqual(material.filter((m) => (r.stdout + r.stderr).includes(m)), [], name); assert.deepEqual(shapedLines(r.stdout + r.stderr), [], name); };
  // H3: credential-shaped only through a character JSON escapes
  for (const tier of [`${TOK}\t=${'Zq'.repeat(10)}`, `${TOK}"=${'Zq'.repeat(10)}`, `Authorization:\nBearer ${'D4'.repeat(10)}`]) {
    const r = cli(['decide', writeJson(req({ taskId: 'bt-4', difficultyTier: tier })), '--trace', trace]);
    assert.equal(r.code, 2, r.stdout);
    assert.match(r.stderr, /difficultyTier must be "T1", "T2" or "T3" when present \(got "\[redacted: (key-assignment|bearer-token)\]"\)/);
    quiet(r, JSON.stringify(tier));
  }
  // H5: the task id names <id>-<seq>.json and the outcome references; one shaped once '-<seq>' follows is refused
  for (const id of [`sk-${'ant-'}${'A'.repeat(19)}`, `sk-${'A'.repeat(23)}`, `x.sk-${'A'.repeat(4)}`]) {
    const r = cli(['decide', writeJson(req({ taskId: id })), '--trace', trace]);
    assert.equal(r.code, 2, id);
    assert.match(r.stderr, /^route\.mjs: invalid request: taskId is shaped like a credential once a sequence number follows it \([a-z-, ]+\); ids are printed and written as given, so nothing is written$/m, id);
    quiet(r, id);
  }
  assert.equal(cli(['decide', writeJson(req({ taskId: 'task-safe' })), '--trace', tmp()]).code, 0, 'a word that ends in sk is not a key');
  // H6, H7: the parser quotes about ten characters either side of a syntax error, or the whole text when it is short; a
  // fragment of a credential matches no pattern, so the excerpt is not shown at all
  for (const text of [`{"a": ["${SECRET['anthropic-key']}",], "b": "padding padding padding"}`, `api_${'key='}${'Zq'.repeat(6)}`, `{"x": ${'A'.repeat(8)}x}`]) {
    const bad = join(tmp(), 'in.json');
    writeFileSync(bad, text);
    const r = cli(['decide', bad, '--trace', trace]);
    assert.equal(r.code, 2);
    assert.match(r.stderr, /is not JSON: .*\(the text near it is not shown\)$/m);
    quiet(r, text);
  }
  // H11: dispatch and status take a task id from the command line; --project-stop and --deviation are the lead's text. A
  // credential-shaped word on the command line is refused before these checks (GPT review of #193, round 3: the test
  // below), so each is checked here through the API, where it stands on its own, and through the command line with text
  // that is no credential itself
  const ps = '{"redSuite":false,"gateOff":false,"researchGateFailing":false}';
  for (const [args, re] of [
    [['outcome', writeJson(outcome({ 'task-id': `sk-${'ant-'}${'A'.repeat(19)}` }))], /^route\.mjs: invalid task id \(shaped like a credential: anthropic-key, generic-sk-key\)$/m],
    [['dispatch', 'bt-5', 'cc-opus-high', '--project-stop', `{"redSuite": ${'Zq'.repeat(4)}x}`], /^route\.mjs: --project-stop is not JSON \(.*\(the text near it is not shown\)\); expected/m]
  ]) {
    const r = cli([...args, '--trace', trace]);
    assert.equal(r.code, 2, `${args[0]}: ${r.stderr}`);
    assert.match(r.stderr, re);
    quiet(r, args.join(' '));
  }
  const api = { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW };
  for (const [call, message] of [
    [() => dispatch(SECRET['anthropic-key'], 'cc-opus-high', api), 'invalid task id (shaped like a credential: anthropic-key, generic-sk-key)'],
    [() => dispatch(`${TOK}=${'Zq'.repeat(8)}`, 'cc-opus-high', api), 'invalid task id [redacted: key-assignment]'],
    [() => status(SECRET['anthropic-key'], api), 'invalid task id (shaped like a credential: anthropic-key, generic-sk-key)'],
    [() => dispatch('bt-5', SECRET['anthropic-key'], api), 'unknown profile [redacted: anthropic-key]'],
    [() => dispatch('bt-5', 'cc-opus-high', { ...api, deviation: `see ${SECRET['bearer-token']}` }), '--deviation is shaped like a credential (bearer-token); it is written to the ledger as given, so nothing is written']
  ]) assert.throws(call, { code: 2, message });
});

// GPT review of #193, round 3: a credential-shaped command-line word reached stderr through a file that could not be read
// (its path, and Node's message, which repeats it). A word of the command line can be printed or written as given, so a
// credential-shaped one is refused before anything is read; every line route.mjs prints is redacted, for text that comes
// from elsewhere (the working directory); and an Outcome or a usage reading that holds a credential-shaped value is
// refused, since its fields are written to the trace as given
function filesUnder(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? filesUnder(join(dir, e.name)) : [join(dir, e.name)]));
}
const ARGV_REFUSED = /^route\.mjs: command-line argument \d+ is shaped like a credential \([a-z-, ]+\); an argument can be printed or written as given \(a path in a message, a task id, a --deviation reason\), so nothing is read or written\n$/;

test('Gate 1: no line route.mjs prints or writes holds a credential-shaped command-line word, path or field - a file that cannot be read, an option name, a --trace folder, the working directory, an Outcome, a usage reading (GPT review of #193, round 3)', () => {
  const clean = (r, name, dir) => {
    assert.deepEqual(shapedLines(r.stdout + r.stderr), [], `${name}: printed`);
    for (const f of filesUnder(dir)) assert.deepEqual(shapedLines(readFileSync(f, 'utf8')), [], `${name}: ${f}`);
  };
  // a credential-shaped word anywhere on the command line: refused first, nothing read or written
  for (const w of [SECRET['anthropic-key'], `${TOK}=${'Zq'.repeat(8)}`]) {
    const folder = join(tmp(), w);
    for (const args of [
      ['decide', w], ['decide', join(tmp(), `${w}.json`)], ['decide', writeJson(req()), '--policy', join(tmp(), `${w}.json`)],
      ['outcome', join(tmp(), w)], ['usage', join(tmp(), w), '--now', NOW], ['status', 't-1', `--${w}`, 'x'], ['status', 't-1', `--${w}`],
      ['dispatch', w, 'cc-opus-high', '--project-stop', CLEAR_JSON], ['dispatch', 't-1', w, '--project-stop', CLEAR_JSON],
      ['dispatch', 't-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--deviation', w], ['status', w], ['rate', '--now', NOW, '--trace', folder],
      ['usage', '--now', NOW, '--trace', folder]
    ]) {
      const trace = tmp();
      const r = cli(['--trace', trace, ...args]);
      assert.equal(r.code, 2, `${args.join(' ')}: ${r.stdout}`);
      assert.match(r.stderr, ARGV_REFUSED, args.join(' '));
      clean(r, args.join(' '), trace);
      assert.deepEqual(filesUnder(trace), [], `${args.join(' ')}: nothing written`);
      assert.ok(!existsSync(folder), `${args.join(' ')}: no --trace folder made`);
    }
  }
  // text that is no command-line word: a working directory whose name is credential-shaped is in every absolute path
  // route.mjs prints, and in an unexpected error's message; each printed line is redacted, and a file that cannot be read
  // is named with its error code, not Node's message (which repeats the path)
  const cwd = join(tmp(), SECRET['anthropic-key']);
  mkdirSync(cwd);
  writeFileSync(join(cwd, 'afile'), '');
  mkdirSync(join(cwd, 'filed'));
  writeFileSync(join(cwd, 'filed', 'decisions'), '');
  for (const [args, code, re] of [
    [['decide', writeJson(req()), '--trace', 'trace', '--policy', 'missing.json'], 2, /^route\.mjs: cannot read policy \/.*\/\[redacted: anthropic-key\]\/missing\.json \(ENOENT\)$/m],
    [['decide', 'missing.json', '--trace', 'trace', '--policy', POLICY_PATH], 2, /^route\.mjs: cannot read request missing\.json \(ENOENT\)$/m],
    // a trace folder the lock cannot make is exit 4 (second break test of #193: H5); a decisions that is a file is an
    // unexpected error, its message carrying the path
    [['decide', writeJson(req()), '--trace', 'afile/trace', '--policy', POLICY_PATH], 4, /^route\.mjs: cannot lock the trace: its folder cannot be made \(ENOTDIR\); nothing is read or written$/m],
    [['decide', writeJson(req()), '--trace', 'filed', '--policy', POLICY_PATH], 1, /^route\.mjs: unexpected error: .*ENOTDIR.*\[redacted: anthropic-key\]/m],
    [['rate', '--trace', 'trace', '--now', NOW, '--policy', POLICY_PATH], 0, /\/\[redacted: anthropic-key\]\/trace\/qualification-stats\.json regenerated/],
    [['usage', '--trace', 'trace', '--now', NOW, '--policy', USAGE_POLICY_PATH], 0, /^no usage reading recorded in \/.*\/\[redacted: anthropic-key\]\/trace\/usage\.jsonl;/m]
  ]) {
    const r = spawnSync(process.execPath, [ROUTE, ...args], { encoding: 'utf8', cwd });
    assert.equal(r.status, code, `${args.join(' ')}: ${r.stderr}`);
    assert.match(r.stdout + r.stderr, re, args.join(' '));
    clean(r, args.join(' '), join(cwd, 'trace'));
  }
  // an Outcome's fields are written to trace/outcomes/ as given: one that holds a credential-shaped value is refused
  const trace = tmp();
  const d = run(req({ taskId: 'oc-1' }), { traceDir: trace });
  dispatch('oc-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const ledger = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const ev = outcome().evidence;
  for (const [over, where] of [
    [{ evidence: { ...ev, notes: SECRET['anthropic-key'] } }, 'anthropic-key, generic-sk-key at evidence.notes'],
    [{ evidence: { ...ev, 'files-touched': [`${TOK}=${'Zq'.repeat(8)}`] } }, 'key-assignment at evidence.files-touched[0]'],
    [{ evidence: { ...ev, checks: [{ ...ev.checks[0], 'output-ref': SECRET['bearer-token'] }] } }, 'bearer-token at evidence.checks[0].output-ref'],
    [{ evidence: { ...ev, [PW]: `correct${'horsebatterystaple'}` } }, `key-assignment at evidence.${PW}`],
    [{ [SECRET['openai-style-key']]: 'x' }, 'openai-style-key, generic-sk-key at <key>']
  ]) {
    const r = cli(['outcome', writeJson(outcome({ 'task-id': 'oc-1', 'original-brief-fingerprint': d.briefFingerprint, ...over })), '--trace', trace, '--now', NOW]);
    assert.equal(r.code, 2, `${where}: ${r.stdout}`);
    assert.equal(r.stderr, `route.mjs: credential-shaped value in the Outcome (${where}): its fields are written to the trace as given, so nothing is written (value not shown)\n`);
    clean(r, where, trace);
  }
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), ledger, 'no outcome record');
  assert.ok(!existsSync(join(trace, 'outcomes')), 'no Outcome stored');
  // a usage reading's note is written to usage.jsonl as given, and its values are printed in messages
  const ut = tmp();
  const windows = (five) => ({ five_hour: { utilization: five, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } });
  for (const [raw, where] of [
    [{ windows: windows(0.2), note: SECRET['anthropic-key'] }, 'anthropic-key, generic-sk-key at note'],
    [{ windows: windows(SECRET['generic-sk-key']) }, 'generic-sk-key at windows.five_hour.utilization']
  ]) {
    const r = cli(['usage', writeJson(raw), '--trace', ut, '--now', NOW, '--policy', USAGE_POLICY_PATH]);
    assert.equal(r.code, 2, `${where}: ${r.stdout}`);
    assert.equal(r.stderr, `route.mjs: credential-shaped value in the usage reading (${where}): its fields are written to the trace and printed as given, so nothing is written (value not shown)\n`);
    clean(r, where, ut);
  }
  assert.deepEqual(filesUnder(ut), [], 'no reading stored');
  // a clean reading, Outcome and command line still record
  assert.equal(cli(['usage', writeJson({ windows: windows(0.2), note: 'synthetic' }), '--trace', ut, '--now', NOW, '--policy', USAGE_POLICY_PATH]).code, 0);
  assert.equal(cli(['outcome', writeJson(outcome({ 'task-id': 'oc-1', 'original-brief-fingerprint': d.briefFingerprint })), '--trace', trace, '--now', NOW]).code, 0);
});

// GPT review of #193, round 4: a credential-shaped policy value reached the decision file through a binding the adapter
// builds from it (`harness: <id>@<version>`). The policy is refused like the request, the Outcome and the reading; and
// every file route.mjs writes is checked as check_secrets.py reads it, each line, before anything of the operation is
// written, for a value no input check covers (a calibration run's observations.json) or a line joined from clean parts
test('Gate 1: no file route.mjs writes holds a credential-shaped line - a policy value is refused, and each file is checked before anything is written, so a calibration observation cannot reach qualification-stats.json (GPT review of #193, round 4)', () => {
  const shaped = `${TOK}=${'Ab'.repeat(6)}`;
  const clean = (r, name, dir) => {
    assert.deepEqual(shapedLines(r.stdout + r.stderr), [], `${name}: printed`);
    for (const f of filesUnder(dir)) assert.deepEqual(shapedLines(readFileSync(f, 'utf8')), [], `${name}: ${f}`);
  };
  // the counterexample: a credential-shaped harness version, and a key with a value that is one on its line
  for (const [mutate, where] of [
    [(p) => { p.harness.version = shaped; }, 'key-assignment at harness.version'],
    [(p) => { p.harness[PW] = `correct${'horsebatterystaple'}`; }, `key-assignment at harness.${PW}`],
    [(p) => { p.profiles[0].note = `see ${SECRET['anthropic-key']}`; }, 'anthropic-key, generic-sk-key at profiles[0].note']
  ]) {
    const policy = policyWith(mutate);
    for (const args of [['decide', writeJson(req({ taskId: 'pv-1' }))], ['status', 'pv-1'], ['rate', '--now', NOW]]) {
      const trace = tmp();
      const r = cli([...args, '--trace', trace, '--policy', policy]);
      assert.equal(r.code, 2, `${where} ${args[0]}: ${r.stdout}`);
      assert.equal(r.stderr, `route.mjs: invalid policy: credential-shaped value (${where}); the policy's values are printed and written as given (value not shown)\n`, `${where} ${args[0]}`);
      clean(r, `${where} ${args[0]}`, trace);
      assert.deepEqual(filesUnder(trace), [], `${where} ${args[0]}: nothing written`);
    }
    assert.throws(() => loadPolicy(policy), { code: 2, message: `invalid policy: credential-shaped value (${where}); the policy's values are printed and written as given (value not shown)` });
  }
  // observations.json is no input any check reads: an observation's profile name becomes a key of qualification-stats.json
  const cal = JSON.parse(readFileSync(join(HERE, 'trace', 'calibration-1', 'observations.json'), 'utf8'));
  const [key] = Object.keys(cal);
  const trace = tmp();
  mkdirSync(join(trace, 'calibration-1'));
  writeFileSync(join(trace, 'calibration-1', 'observations.json'), JSON.stringify({ ...cal, [key]: { ...cal[key], profile: shaped } }, null, 1));
  const r = cli(['rate', '--trace', trace, '--now', NOW, '--policy', HP2_POLICY_PATH]);
  assert.equal(r.code, 2, r.stdout);
  assert.equal(r.stderr, 'route.mjs: qualification-stats.json would hold a credential-shaped line (key-assignment); nothing is written (value not shown)\n');
  assert.deepEqual(shapedLines(r.stdout + r.stderr), [], 'calibration: printed');
  assert.deepEqual(filesUnder(trace), [join(trace, 'calibration-1', 'observations.json')], 'no stats written, only the planted input');
  // the same observations with a clean name are rated
  writeFileSync(join(trace, 'calibration-1', 'observations.json'), JSON.stringify(cal, null, 1));
  assert.equal(cli(['rate', '--trace', trace, '--now', NOW, '--policy', HP2_POLICY_PATH]).code, 0);
});

// GPT review of #193, round 5: a decision or an Outcome file was written, then its ledger line appended; when the append
// failed the file stood without its line, and the next run met it ('refusing to overwrite'). The tests below replace a
// node:fs function for route.mjs while one call runs (its named imports follow syncBuiltinESMExports), so a failure root
// cannot cause through permissions is caused anyway
const FS = createRequire(import.meta.url)('node:fs');
// Every command also creates, writes, closes and removes the trace's lock (route.lock, GPT review of #193, round 6)
// through these functions: a replacement leaves the lock's own calls (its path, or the descriptor opened on it) to the
// original, so a test fails the record's calls only, unless it asks for the lock too (lockToo)
function withFs(replacements, fn, { lockToo = false } = {}) {
  const names = [...new Set([...Object.keys(replacements), ...(lockToo ? [] : ['openSync', 'closeSync'])])];
  const originals = Object.fromEntries(names.map((k) => [k, FS[k]]));
  const lockFds = new Set();
  const isLock = (target) => (typeof target === 'number' ? lockFds.has(target) : basename(String(target)) === 'route.lock');
  for (const k of names) {
    const replaced = replacements[k] ? replacements[k](originals[k]) : originals[k];
    FS[k] = lockToo ? replaced : (target, ...rest) => {
      if (k === 'openSync' && isLock(target)) { const fd = originals.openSync(target, ...rest); lockFds.add(fd); return fd; }
      if (k === 'closeSync' && lockFds.delete(target)) return originals.closeSync(target, ...rest);
      return isLock(target) ? originals[k](target, ...rest) : replaced(target, ...rest);
    };
  }
  syncBuiltinESMExports();
  try { return fn(); } finally { Object.assign(FS, originals); syncBuiltinESMExports(); }
}
const fsError = (code) => Object.assign(new Error(`${code}: simulated`), { code });
// an append that fails before writing, or after writing part of the text
const failing = (code) => () => () => { throw fsError(code); };
const failingHalfway = (code) => (orig) => (path, text) => { orig(path, String(text).slice(0, Math.floor(String(text).length / 2))); throw fsError(code); };
// the lock's clock, for a case that counts on where its wait's deadline falls (round 20's check of #193: on a loaded
// machine a 5 ms wait was over before a try the case counted on, so the case failed, or passed without making that try).
// Within onClock, performance.now, the lock's clock, moves only by the case's time: each pause (Atomics.wait) passes its
// own ms and then what act(n) returns for the nth pause (a pause that ends late), and a hook passes more with
// clockPass(ms). The tries are then the case's, whatever the machine's load, and each pause passes 1 ms or more, so a
// wait that never ends fails the case rather than hanging it
let clockAt = 0;
const clockPass = (ms) => { clockAt += ms; };
function onClock(fn, act = () => 0) {
  const wait = Atomics.wait;
  const own = Object.getOwnPropertyDescriptor(performance, 'now');
  let pauses = 0;
  clockAt = 0;
  // put in place inside the try, so a clock that cannot be defined leaves neither replaced (GPT review of #193, round
  // 21: R21-2)
  try {
    Atomics.wait = (arr, i, v, ms) => { clockPass(ms); clockPass(act(++pauses) ?? 0); return 'timed-out'; };
    // defined, not assigned: on Node 18 performance has no writable now to assign to
    Object.defineProperty(performance, 'now', { value: () => clockAt, configurable: true, writable: true });
    return fn();
  } finally {
    Atomics.wait = wait;
    if (own) Object.defineProperty(performance, 'now', own); else delete performance.now;
  }
}
// an append keeps the file it opened (GPT review of #193, a second review of round 10: F1-R10): the bytes it held, the
// append, the read-back and the cut go through that descriptor (appendFileSync, readSync, ftruncateSync and fstatSync get
// it, not the path). onAppend(path, hooks) replaces the given functions for calls on the descriptor an append opened on
// path, and leaves every other call (node:fs's own reads of the same file on older Node included) to the original
// the descriptors this process holds, or null off Linux, where /proc/self/fd is not: a test compares two counts, so off
// Linux it compares null with null (seventh break test of #193: H6; before, these tests failed there on the scandir, as
// R16-1 and R17-2, skipped off Linux, would have)
const openFds = () => (process.platform === 'linux' ? FS.readdirSync('/proc/self/fd').length : null);
function onAppend(want, hooks) {
  // an append's open: 'ax+', or O_RDWR|O_APPEND; not the read-only open of the read before it (readRegular)
  return onFds(want, (flags) => flags === 'ax+' || (typeof flags === 'number' && (flags & 3) === FS.constants.O_RDWR), hooks);
}
// the given functions replaced for calls on the descriptors opened on path with flags own accepts
function onFds(want, own, hooks) {
  const fds = new Set();
  const r = {
    openSync: (orig) => (p, flags, ...rest) => { const fd = orig(p, flags, ...rest); if (String(p) === want && own(flags)) fds.add(fd); return fd; },
    closeSync: (orig) => { const replaced = hooks.closeSync ? hooks.closeSync(orig) : orig; return (fd, ...rest) => (fds.delete(fd) ? replaced(fd, ...rest) : orig(fd, ...rest)); }
  };
  for (const [k, make] of Object.entries(hooks)) {
    if (k !== 'closeSync') r[k] = (orig) => { const replaced = make(orig); return (fd, ...rest) => (fds.has(fd) ? replaced(fd, ...rest) : orig(fd, ...rest)); };
  }
  return r;
}
// the lock and the stores are read through a descriptor (GPT review of #193, round 15), not readFileSync, and so are
// the policy, the decision files and the other files read while the lock is held (round 17): a test that acts as the
// policy is read hooks its open (openSync on its path), which comes before its bytes are read. onRead(path,
// hooks) is onAppend for that read. Its open is read-only and numeric; node:fs's own reads (readFileSync on older Node
// opens through FS.openSync, with a string flag) are left alone
const READ_ONLY = FS.constants.O_RDONLY | (FS.constants.O_NONBLOCK ?? 0);
const onRead = (want, hooks) => onFds(want, (flags) => flags === READ_ONLY, hooks);
// afterRead(path, act) calls act once, when the first such read of path has taken the bytes the file held when it was
// opened (the size fstat gave). A store's descriptor stays open until the command ends (round 16: R16-1), so its close
// is not the end of the read
function afterRead(want, act) {
  let size = null;
  let got = 0;
  let done = false;
  const fire = () => { if (!done) { done = true; act(); } };
  return onRead(want, {
    fstatSync: (orig) => (fd, ...rest) => { const st = orig(fd, ...rest); if (size === null && st.isFile()) { size = Number(st.size); if (size === 0) fire(); } return st; },
    readSync: (orig) => (fd, ...rest) => { const n = orig(fd, ...rest); got += n; if (size !== null && (got >= size || n === 0)) fire(); return n; }
  });
}

test('a decision or Outcome file never stands without its ledger line: a failed append removes the new file and cuts a part-written line, so the same command succeeds once the cause is gone (GPT review of #193, round 5)', () => {
  const trace = tmp();
  run(req({ taskId: 'pw-0' }), { traceDir: trace });
  const ledger = () => readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const before = ledger();
  // decide: the append fails before writing, then after writing half its line
  for (const make of [failing('ENOSPC'), failingHalfway('ENOSPC')]) {
    assert.throws(() => withFs({ appendFileSync: make }, () => run(req({ taskId: 'pw-1' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file pw-1-1.json was removed again' });
    assert.ok(!existsSync(join(trace, 'decisions', 'pw-1-1.json')), 'no decision file without its line');
    assert.equal(ledger(), before, 'the ledger as it was');
  }
  const d = run(req({ taskId: 'pw-1' }), { traceDir: trace });
  assert.equal(d.record.seq, 1, 'the same seq is decided once the cause is gone');
  // dispatch appends a line alone: a part-written line is cut
  const decided = ledger();
  assert.throws(() => withFs({ appendFileSync: failingHalfway('EIO') }, () => dispatch('pw-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run' });
  assert.equal(ledger(), decided);
  dispatch('pw-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  // outcome: the Outcome's copy is removed with its line
  const dispatched = ledger();
  const o = outcome({ 'task-id': 'pw-1', 'original-brief-fingerprint': d.briefFingerprint });
  assert.throws(() => withFs({ appendFileSync: failingHalfway('ENOSPC') }, () => recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; outcome pw-1-3.json was removed again' });
  assert.ok(!existsSync(join(trace, 'outcomes', 'pw-1-3.json')));
  assert.equal(ledger(), dispatched);
  assert.equal(recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW }).seq, 3);
  // the removal fails too: both are named, and the file is left for the lead to remove
  assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), unlinkSync: failing('EPERM') }, () => run(req({ taskId: 'pw-2' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file pw-2-1.json could not be removed (EPERM), and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it, then run the command again; otherwise check it before the next run' });
  assert.ok(existsSync(join(trace, 'decisions', 'pw-2-1.json')));
  rmSync(join(trace, 'decisions', 'pw-2-1.json'));
  // another run appends its whole line before this run's append fails halfway: its line is never cut. The part left has
  // no newline at its end, so the next run refuses the ledger (exit 4) rather than append to it, and nothing is lost;
  // the message says the undo is not confirmed (second break test of #193: H7, H8; GPT review of #193, round 35: R35-2),
  // and the decision file is kept
  // for the lead, who removes it once no whole line records it (GPT review of #193, round 9: F2)
  const other = `${JSON.stringify(JSON.parse(ledger().trim().split('\n').pop()))}\n`;
  const kept = ledger();
  const racing = (orig) => (path, text) => { orig(path, other); orig(path, String(text).slice(0, 10)); throw fsError('ENOSPC'); };
  assert.throws(() => withFs({ appendFileSync: racing }, () => run(req({ taskId: 'pw-4' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run; decision file pw-4-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run' });
  assert.ok(ledger().startsWith(`${kept}${other}`), "the other run's line is kept");
  assert.ok(existsSync(join(trace, 'decisions', 'pw-4-1.json')), 'the decision file is kept');
  assert.throws(() => readLedger(trace), { code: 4, message: /does not end with a newline/ });
  writeFileSync(join(trace, 'ledger.jsonl'), kept);
  rmSync(join(trace, 'decisions', 'pw-4-1.json'));
  // usage.jsonl: a part-written reading is cut
  const ut = tmp();
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW });
  const usage = readFileSync(join(ut, 'usage.jsonl'), 'utf8');
  assert.throws(() => withFs({ appendFileSync: failingHalfway('ENOSPC') }, () => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: '2026-10-17T19:05:00Z' })), { code: 4, message: 'cannot append to usage.jsonl (ENOSPC); usage.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run' });
  assert.equal(readFileSync(join(ut, 'usage.jsonl'), 'utf8'), usage);
  // through the command line: a ledger the append cannot reach (a link into a missing folder), a failure root meets as
  // well. The link stands and cannot be read, so it is refused before anything is written, not read as no ledger (third
  // break test: H1; before, the decision file was written and removed again); the retry decides seq 1
  const ct = tmp();
  symlinkSync(join(ct, 'missing', 'ledger.jsonl'), join(ct, 'ledger.jsonl'));
  const request = writeJson(req({ taskId: 'pw-3' }));
  const r = cli(['decide', request, '--trace', ct]);
  assert.equal(r.code, 4, r.stdout);
  assert.equal(r.stderr, `route.mjs: cannot read ledger.jsonl (ENOENT); refusing to read or append (${join(ct, 'ledger.jsonl')})\n`);
  assert.ok(!existsSync(join(ct, 'decisions', 'pw-3-1.json')), 'no decision file');
  rmSync(join(ct, 'ledger.jsonl'));
  assert.equal(cli(['decide', request, '--trace', ct]).code, 0);
  assert.ok(existsSync(join(ct, 'decisions', 'pw-3-1.json')));
});

test('a file the adapter writes is written whole or not at all: a write that fails partway removes the part written, and qualification-stats.json is replaced only whole (GPT review of #193, round 5, the same class on the file\'s own write)', () => {
  const trace = tmp();
  run(req({ taskId: 'pf-0' }), { traceDir: trace });
  const ledger = () => readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const before = ledger();
  // decide: the decision file's write fails partway or at once, or its close does (a close can report a write the system
  // deferred). node:fs's own reads close through closeSync too, so only a file opened with 'wx' fails to close
  const closeFailing = (code) => {
    const created = new Set();
    return {
      openSync: (orig) => (path, flag, ...rest) => { const fd = orig(path, flag, ...rest); if (flag === 'wx') created.add(fd); return fd; },
      closeSync: (orig) => (fd) => { orig(fd); if (created.delete(fd)) throw fsError(code); }
    };
  };
  for (const [fs, code] of [[{ writeFileSync: failingHalfway('ENOSPC') }, 'ENOSPC'], [{ writeFileSync: failing('EFBIG') }, 'EFBIG'], [closeFailing('EIO'), 'EIO']]) {
    assert.throws(() => withFs(fs, () => run(req({ taskId: 'pf-1' }), { traceDir: trace })), { code: 4, message: `cannot write decision file pf-1-1.json (${code}); the part written was removed again, so nothing is recorded` });
    assert.deepEqual(readdirSync(join(trace, 'decisions')).filter((f) => f.startsWith('pf-1-')), [], code);
    assert.equal(ledger(), before, code);
  }
  const d = run(req({ taskId: 'pf-1' }), { traceDir: trace });
  assert.equal(d.record.seq, 1, 'the same seq is decided once the cause is gone');
  // the removal fails too: both are named, and the part written is left for the lead to remove
  assert.throws(() => withFs({ writeFileSync: failingHalfway('ENOSPC'), unlinkSync: failing('EPERM') }, () => run(req({ taskId: 'pf-2' }), { traceDir: trace })), { code: 4, message: 'cannot write decision file pf-2-1.json (ENOSPC); the part written could not be removed (EPERM), and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read: if its path still names the file this run wrote, with no other name, remove it, then run the command again; otherwise check it before the next run' });
  rmSync(join(trace, 'decisions', 'pf-2-1.json'));
  // a file that already stands is never written over or removed: EEXIST is refused as before
  writeFileSync(join(trace, 'decisions', 'pf-3-1.json'), '{}\n');
  const r = cli(['decide', writeJson(req({ taskId: 'pf-3' })), '--trace', trace]);
  assert.equal(r.code, 4);
  assert.match(r.stderr, /^route\.mjs: refusing to overwrite .*pf-3-1\.json\n$/);
  assert.equal(readFileSync(join(trace, 'decisions', 'pf-3-1.json'), 'utf8'), '{}\n');
  rmSync(join(trace, 'decisions', 'pf-3-1.json'));
  // outcome: the Outcome's copy
  dispatch('pf-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const dispatched = ledger();
  const o = outcome({ 'task-id': 'pf-1', 'original-brief-fingerprint': d.briefFingerprint });
  assert.throws(() => withFs({ writeFileSync: failingHalfway('ENOSPC') }, () => recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot write outcome pf-1-3.json (ENOSPC); the part written was removed again, so nothing is recorded' });
  assert.ok(!existsSync(join(trace, 'outcomes', 'pf-1-3.json')));
  assert.equal(ledger(), dispatched);
  assert.equal(recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW }).seq, 3);
  // rate: qualification-stats.json is written beside itself and renamed over, so a failed write or rename leaves it as
  // it was, with no copy left beside it
  rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const stats = readFileSync(join(trace, 'qualification-stats.json'), 'utf8');
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const left = () => readdirSync(trace).filter((f) => f.endsWith('.tmp'));
  assert.throws(() => withFs({ writeFileSync: failingHalfway('ENOSPC') }, () => rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: `cannot write ${tmpName} (ENOSPC); the part written was removed again, so qualification-stats.json was not replaced by this run` });
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), stats);
  assert.deepEqual(left(), []);
  assert.throws(() => withFs({ renameSync: failing('EXDEV') }, () => rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} was removed again: check qualification-stats.json before the next run` });
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), stats);
  assert.deepEqual(left(), []);
  assert.throws(() => withFs({ renameSync: failing('EXDEV'), unlinkSync: failing('EPERM') }, () => rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} could not be removed (EPERM), and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read: if its path still names the file this run wrote, with no other name, remove it, and check qualification-stats.json before the next run; otherwise check them before the next run` });
  assert.deepEqual(left(), [tmpName]);
  rmSync(join(trace, tmpName));
  rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(left(), []);
  // the counterexample through the command line, under a real condition: a file size limit below the decision file's
  // size (Node ignores SIGXFSZ, so the write fails with EFBIG). Before, the part written stood (exit 1) and the retry was
  // refused as unparseable (exit 4)
  if (process.platform !== 'win32') {
    const ct = tmp();
    const request = writeJson(req({ taskId: 'pf-4' }));
    const limited = spawnSync('sh', ['-c', 'ulimit -f 1 && exec "$@"', 'sh', process.execPath, ROUTE, 'decide', request, '--trace', ct, '--policy', POLICY_PATH], { encoding: 'utf8' });
    assert.equal(limited.status, 4, limited.stderr);
    assert.equal(limited.stderr, 'route.mjs: cannot write decision file pf-4-1.json (EFBIG); the part written was removed again, so nothing is recorded\n');
    assert.deepEqual(readdirSync(join(ct, 'decisions')), []);
    assert.equal(cli(['decide', request, '--trace', ct]).code, 0);
    assert.ok(existsSync(join(ct, 'decisions', 'pf-4-1.json')));
  }
});

test('any failure between a decision or Outcome file and its ledger line that leaves the ledger as it was removes the file: the trace folder\'s creation, the ledger\'s read before the append, an error with no code (GPT review of #193, round 6: R5-1 not closed)', () => {
  const trace = tmp();
  run(req({ taskId: 'pg-0' }), { traceDir: trace });
  const ledger = () => readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const before = ledger();
  const at = (want, fail) => (orig) => (path, ...rest) => { if (path === want) throw fail(); return orig(path, ...rest); };
  // the append reads the ledger's bytes before it, through the descriptor it appends with, to read back after a failure
  // that the ledger is as it was (GPT review of #193, round 9: F1; a second review of round 10: F1-R10)
  const bytesOf = (want, fail) => onAppend(want, { readSync: () => () => { throw fail(); } });
  // what comes before the append fails with nothing written, and nothing is recorded; an append that was called is read
  // back and its path looked at, and the message says what they showed, with the ledger to be checked (GPT review of
  // #193, round 33: R33-1)
  for (const [fs, shown, said] of [
    [{ mkdirSync: at(trace, () => fsError('EACCES')) }, 'EACCES', ', so nothing is recorded'],
    [bytesOf(join(trace, 'ledger.jsonl'), () => fsError('EIO')), 'EIO', ', so nothing is recorded'],
    [{ appendFileSync: () => () => { throw new TypeError('not an fs error'); } }, 'error', '']
  ]) {
    const undone = said === '' ? '; ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run' : '';
    assert.throws(() => withFs(fs, () => run(req({ taskId: 'pg-1' }), { traceDir: trace })), { code: 4, message: `cannot append to ledger.jsonl (${shown})${undone}; decision file pg-1-1.json was removed again${said}` });
    assert.ok(!existsSync(join(trace, 'decisions', 'pg-1-1.json')), shown);
    assert.equal(ledger(), before, shown);
  }
  const d = run(req({ taskId: 'pg-1' }), { traceDir: trace });
  assert.equal(d.record.seq, 1);
  dispatch('pg-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const dispatched = ledger();
  const o = outcome({ 'task-id': 'pg-1', 'original-brief-fingerprint': d.briefFingerprint });
  assert.throws(() => withFs(bytesOf(join(trace, 'ledger.jsonl'), () => fsError('EIO')), () => recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); outcome pg-1-3.json was removed again, so nothing is recorded' });
  assert.ok(!existsSync(join(trace, 'outcomes', 'pg-1-3.json')));
  assert.equal(ledger(), dispatched);
  // an append with no file of its own (dispatch, usage) fails the same way: exit 4, nothing written
  const d2 = run(req({ taskId: 'pg-2' }), { traceDir: trace });
  const decided = ledger();
  assert.throws(() => withFs(bytesOf(join(trace, 'ledger.jsonl'), () => fsError('EIO')), () => dispatch('pg-2', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (EIO)' });
  assert.equal(ledger(), decided);
  assert.equal(d2.record.seq, 1);
  const ut = tmp();
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  assert.throws(() => withFs({ mkdirSync: at(ut, () => fsError('EACCES')) }, () => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to usage.jsonl (EACCES)' });
  assert.ok(!existsSync(join(ut, 'usage.jsonl')));
});

// GPT review of #193, round 6 (R5-2): two runs that read the same ledger both appended the same seq. Every command now
// holds the trace's lock from before its first read to after its last write
test('one run at a time per trace: a run that meets another run\'s lock waits, then refuses and writes nothing; the lock is released after every command, and a stale one fails closed (GPT review of #193, round 6: R5-2)', () => {
  const trace = tmp();
  const d = run(req({ taskId: 'pl-1' }), { traceDir: trace });
  const ledger = () => readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const lockFile = join(trace, 'route.lock');
  assert.ok(!existsSync(lockFile), 'released after decide');
  // the counterexample, interleaved by hand: a second dispatch of the same decision runs while the first has read the
  // ledger and not yet appended. Before, both appended seq 2 and the ledger could no longer be read
  let second = null;
  const during = afterRead(join(trace, 'ledger.jsonl'), () => {
    second = 'running';
    try { second = dispatch('pl-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, lockWaitMs: 0 }); } catch (e) { second = e; }
  });
  const first = withFs(during, () => dispatch('pl-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }));
  assert.ok(second instanceof RouterError, `the second dispatch is refused, not recorded: ${second?.seq ?? second}`);
  assert.equal(second.code, 4);
  assert.match(second.message, /^the trace is locked by another run \(route\.lock: pid \d+, dispatch, since \S+\); nothing is read or written\. Remove route\.lock only if no run is in progress \(a run was killed\): removing a lock a run still holds lets two runs write the trace\. Then run the command again$/);
  assert.equal(first.seq, 2);
  const seqs = readLedger(trace).filter((r) => r['task-id'] === 'pl-1').map((r) => `${r.seq} ${r.kind}`);
  assert.deepEqual(seqs, ['1 decision', '2 dispatch'], 'one dispatch, and the ledger reads');
  assert.ok(!existsSync(lockFile), 'released after dispatch');
  // a stale lock (a run killed while holding it) fails closed for every command, writes nothing and is left as it is
  const stale = `${JSON.stringify({ pid: 999999, command: 'decide', since: '2026-10-17T18:00:00Z', owner: 'x' })}\n`;
  writeFileSync(lockFile, stale);
  const kept = ledger();
  const o = outcome({ 'task-id': 'pl-1', 'original-brief-fingerprint': d.briefFingerprint });
  const opts = { traceDir: trace, policyPath: POLICY_PATH, now: NOW, lockWaitMs: 30 };
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  for (const [what, call] of [
    ['decide', () => decide(req({ taskId: 'pl-2' }), opts)],
    ['dispatch', () => dispatch('pl-1', 'cc-opus-high', { ...opts, projectStop: CLEAR })],
    ['outcome', () => recordOutcome(o, opts)],
    ['status', () => status('pl-1', opts)],
    ['rate', () => rate(opts)],
    ['usage', () => route.recordUsage(reading, { ...opts, policyPath: USAGE_POLICY_PATH })],
    ['usage summary', () => route.usageSummary({ ...opts, policyPath: USAGE_POLICY_PATH })]
  ]) {
    assert.throws(call, { code: 4, message: 'the trace is locked by another run (route.lock: pid 999999, decide, since 2026-10-17T18:00:00Z); nothing is read or written. Remove route.lock only if no run is in progress (a run was killed): removing a lock a run still holds lets two runs write the trace. Then run the command again' }, what);
    assert.equal(readFileSync(lockFile, 'utf8'), stale, `${what}: the lock is left`);
  }
  assert.equal(ledger(), kept);
  assert.deepEqual(readdirSync(trace).sort(), ['decisions', 'ledger.jsonl', 'route.lock'], 'nothing written');
  writeFileSync(lockFile, 'not json');
  assert.throws(() => status('pl-1', opts), { code: 4, message: /^the trace is locked by another run \(route\.lock: unreadable\)/ });
  rmSync(lockFile);
  // released after a refusal and after an error too
  assert.throws(() => dispatch('pl-1', 'cc-opus-high', { ...opts, projectStop: CLEAR }), { code: 3 });
  assert.ok(!existsSync(lockFile), 'released after a refusal');
  assert.throws(() => withFs({ appendFileSync: failing('ENOSPC') }, () => recordOutcome(o, opts)), { code: 4 });
  assert.ok(!existsSync(lockFile), 'released after a failed append');
  assert.equal(recordOutcome(o, opts).seq, 3);
  // only this run's own lock is removed: one the lead removed while it ran, and another run took, is left
  const theirs = `${JSON.stringify({ pid: 999998, command: 'dispatch', since: NOW, owner: 'theirs' })}\n`;
  const swap = afterRead(join(trace, 'ledger.jsonl'), () => { rmSync(lockFile); writeFileSync(lockFile, theirs); });
  withFs(swap, () => status('pl-1', opts));
  assert.equal(readFileSync(lockFile, 'utf8'), theirs, "another run's lock is left");
  rmSync(lockFile);
  // the limit of that check (GPT review of #193, round 7: F1): node:fs has no atomic compare-and-remove, so a lock
  // removed by hand and retaken between the holder's check that the path names its lock and its unlink is removed with
  // it. Removing a lock a run still holds is unsupported, and the refusal says so; this pins the documented behaviour.
  // The check is a look at the path's own entry (lstat), compared with the descriptor the lock was created through
  // (GPT review of #193, round 20: R20-2; before, a read of its owner id)
  let raced = false;
  const between = { lstatSync: (orig) => (p, ...rest) => {
    const st = orig(p, ...rest);
    if (!raced && String(p) === lockFile) { raced = true; rmSync(lockFile); writeFileSync(lockFile, theirs); }
    return st;
  } };
  withFs(between, () => status('pl-1', opts), { lockToo: true });
  assert.ok(raced);
  assert.ok(!existsSync(lockFile), 'the lock retaken in that gap is removed: the documented limit');
  // a lock that cannot be removed is named: the command's work is done, and the lead removes it
  const unremovable = (orig) => (path) => { if (String(path) === lockFile) throw fsError('EPERM'); return orig(path); };
  assert.throws(() => withFs({ unlinkSync: unremovable }, () => decide(req({ taskId: 'pl-4' }), opts), { lockToo: true }), { code: 4, message: 'the command finished, but route.lock could not be removed (EPERM): remove it before the next run' });
  assert.ok(existsSync(join(trace, 'decisions', 'pl-4-1.json')), 'the decision is recorded');
  rmSync(lockFile);
  assert.equal(status('pl-4', opts).text.length > 0, true);
  // the lock itself cannot be taken (its open or its write fails): exit 4, nothing read or written, no lock left
  const ledgerNow = ledger();
  const lockOpen = (code) => (orig) => (path, ...rest) => { if (String(path) === lockFile) throw fsError(code); return orig(path, ...rest); };
  const firstWrite = (code) => (orig) => { let done = false; return (...args) => { if (!done) { done = true; throw fsError(code); } return orig(...args); }; };
  for (const [fs, code] of [[{ openSync: lockOpen('EACCES') }, 'EACCES'], [{ writeFileSync: firstWrite('ENOSPC') }, 'ENOSPC']]) {
    assert.throws(() => withFs(fs, () => decide(req({ taskId: 'pl-5' }), opts), { lockToo: true }), { code: 4, message: `cannot lock the trace: route.lock (${code}); nothing is read or written` });
    assert.ok(!existsSync(lockFile), code);
    assert.ok(!existsSync(join(trace, 'decisions', 'pl-5-1.json')), code);
    assert.equal(ledger(), ledgerNow, code);
  }
  // the lock's write fails and its removal fails too: the lock left behind is named (GPT review of #193, round 7: F2)
  const lockGone = (orig) => (path, ...rest) => { if (String(path) === lockFile) throw fsError('EPERM'); return orig(path, ...rest); };
  assert.throws(() => withFs({ writeFileSync: firstWrite('ENOSPC'), unlinkSync: lockGone }, () => decide(req({ taskId: 'pl-5' }), opts), { lockToo: true }), { code: 4, message: 'cannot lock the trace: route.lock (ENOSPC); nothing is read or written; route.lock could not be removed (EPERM): remove it, then run the command again' });
  assert.ok(existsSync(lockFile), 'the empty lock is left, and named');
  assert.ok(!existsSync(join(trace, 'decisions', 'pl-5-1.json')));
  assert.equal(ledger(), ledgerNow);
  rmSync(lockFile);
  // the folder goes away while a run waits for its lock (a run that created it was refused and removed it again): a writer
  // creates it again and records, a reader answers as for a trace that does not exist
  const gone = join(tmp(), 'gone', 'trace');
  mkdirSync(gone, { recursive: true });
  const vanishing = (orig) => { let first = true; return (path, ...rest) => { if (first && String(path) === join(gone, 'route.lock')) { first = false; rmSync(dirname(gone), { recursive: true }); } return orig(path, ...rest); }; };
  const noFolder = (orig) => (path, ...rest) => { if (String(path) === gone) throw fsError('EACCES'); return orig(path, ...rest); };
  assert.throws(() => withFs({ openSync: vanishing, mkdirSync: noFolder }, () => status('pl-6', { traceDir: gone, policyPath: POLICY_PATH }), { lockToo: true }), { code: 2, message: 'unknown task pl-6: no ledger records' });
  assert.ok(!existsSync(dirname(gone)), 'the reader created nothing (it never tried)');
  mkdirSync(gone, { recursive: true });
  assert.equal(withFs({ openSync: vanishing }, () => decide(req({ taskId: 'pl-6' }), { traceDir: gone, policyPath: POLICY_PATH }), { lockToo: true }).record.seq, 1);
  assert.deepEqual(readLedger(gone).map((x) => `${x.seq} ${x.kind}`), ['1 decision']);
  assert.ok(!existsSync(join(gone, 'route.lock')));
  // a command that is refused before writing leaves no trace folder it created; a reader creates none
  const fresh = join(tmp(), 'new', 'trace');
  assert.throws(() => decide(req({ taskId: 'pl-3', objective: '' }), { traceDir: fresh, policyPath: POLICY_PATH }), { code: 2 });
  assert.ok(!existsSync(dirname(fresh)), 'the folders the lock created are removed again');
  assert.throws(() => status('pl-3', { traceDir: fresh, policyPath: POLICY_PATH }), { code: 2 });
  assert.ok(!existsSync(dirname(fresh)));
  // a reader of a trace that cannot exist (its folder would lie under a file) answers as before, with no folder to lock
  const afile = join(tmp(), 'afile');
  writeFileSync(afile, 'x');
  assert.throws(() => status('pl-3', { traceDir: join(afile, 'trace'), policyPath: POLICY_PATH }), { code: 2, message: 'unknown task pl-3: no ledger records' });
  // a writer creates the trace while a reader reads it without a lock (it did not exist): the reader reads it again under
  // the lock, so it never answers from a trace a writer was half-way through (GPT review of #193, round 7)
  const late = join(tmp(), 'late', 'trace');
  let created = false;
  // the writer creates it during the reader's pass (here, as the reader loads its policy), which reads nothing in a
  // trace it found absent (third break test: H3)
  const meanwhile = (orig) => (path, ...rest) => {
    if (!created && String(path) === POLICY_PATH) { created = true; decide(req({ taskId: 'pl-7' }), { traceDir: late, policyPath: POLICY_PATH }); }
    return orig(path, ...rest);
  };
  const answer = withFs({ openSync: meanwhile }, () => status('pl-7', { traceDir: late, policyPath: POLICY_PATH }));
  assert.ok(created);
  assert.match(answer.text, /pl-7/, 'answered from the trace the writer created');
  assert.ok(!existsSync(join(late, 'route.lock')));
});

test('one run at a time per trace, through the command line: two dispatches of one decision started together record one dispatch, and a run that meets the lock waits for it (GPT review of #193, round 6: R5-2)', async () => {
  const { spawn } = await import('node:child_process');
  const go = (args) => new Promise((done) => {
    const c = spawn(process.execPath, [ROUTE, ...args, '--policy', POLICY_PATH]);
    let stderr = '';
    c.stderr.on('data', (b) => { stderr += b; });
    c.on('close', (code) => done({ code, stderr }));
  });
  for (let i = 0; i < 6; i += 1) {
    const trace = tmp();
    run(req({ taskId: 'pc-1' }), { traceDir: trace });
    const both = await Promise.all([0, 1].map(() => go(['dispatch', 'pc-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW])));
    assert.deepEqual(both.map((r) => r.code).sort(), [0, 3], `trial ${i}: one recorded, one refused (${both.map((r) => r.stderr).join(' | ')})`);
    assert.deepEqual(readLedger(trace).map((r) => `${r.seq} ${r.kind}`), ['1 decision', '2 dispatch'], `trial ${i}`);
  }
  // a run that meets the lock waits: the lock is removed while it waits, and it records
  const trace = tmp();
  writeFileSync(join(trace, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  const waiting = go(['decide', writeJson(req({ taskId: 'pc-2' })), '--trace', trace]);
  await new Promise((r) => setTimeout(r, 400));
  assert.ok(!existsSync(join(trace, 'ledger.jsonl')), 'nothing recorded while the lock is held');
  rmSync(join(trace, 'route.lock'));
  const r = await waiting;
  assert.equal(r.code, 0, r.stderr);
  assert.deepEqual(readLedger(trace).map((x) => `${x.seq} ${x.kind}`), ['1 decision']);
  assert.ok(!existsSync(join(trace, 'route.lock')));
});

// second break test of #193 (at 56ce0ac): each case below was reproduced against that commit. H1 is in the host-policy-10
// contracts test, H5's trace folder under a file in the Gate 1 test; H6 and H12 are README limits; H10 and H13 are reported
test('second break test of #193 (H2, H3): the lock holds no credential-shaped line, and git ignores it', () => {
  // H2: the lock's own line, read while a command holds it, is checked like every line route.mjs writes. Its owner id was
  // a field named token, and a key-assignment line is what tools/check_secrets.py refuses in any tracked file
  const trace = tmp();
  run(req({ taskId: 'bt-1' }), { traceDir: trace });
  let held = null;
  const peek = afterRead(join(trace, 'ledger.jsonl'), () => { held = readFileSync(join(trace, 'route.lock'), 'utf8'); });
  withFs(peek, () => dispatch('bt-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }));
  assert.match(held, /^\{"pid":\d+,"command":"dispatch","since":"[^"]+","owner":"\d+-\d+-[0-9a-z]+"\}\n$/);
  assert.deepEqual(held.split('\n').flatMap(route.secretClassesOf), [], 'no line of the lock is credential-shaped');
  // H3: the lock stands in the committed trace while a command runs, and a run killed leaves it there: git ignores it, so
  // git add -A, git stash -u and git clean -fd neither commit it nor take it from under a run
  const repo = join(HERE, '..', '..');
  // (a checkout may end its lines with CRLF, as Git for Windows does by default: fourth break test, the CRLF clone)
  assert.ok(readFileSync(join(repo, '.gitignore'), 'utf8').split(/\r?\n/).includes('route.lock'), '.gitignore names route.lock');
  const ignored = spawnSync('git', ['-C', repo, 'check-ignore', '-q', join('hosts', 'claude-code', 'trace', 'route.lock')]);
  if (!ignored.error && ignored.status !== 128) assert.equal(ignored.status, 0, 'git ignores trace/route.lock');
});

test('second break test of #193 (H5): a trace folder, a decision file or its folder that cannot be made is exit 4, nothing recorded', () => {
  const trace = tmp();
  run(req({ taskId: 'bt-1' }), { traceDir: trace });
  // H5: a trace folder that cannot be made (a dangling link), and a decision file or its folder that cannot be created,
  // are exit 4 with nothing recorded; before, an unexpected error with exit 1
  const base = tmp();
  symlinkSync(join(base, 'missing'), join(base, 'dangling'));
  assert.throws(() => run(req({ taskId: 'bt-2' }), { traceDir: join(base, 'dangling') }), { code: 4, message: 'cannot lock the trace: its folder cannot be made (ENOENT); nothing is read or written' });
  const decisionsAt = (code) => (orig) => (path, ...rest) => { if (String(path) === join(trace, 'decisions') || (String(path).startsWith(join(trace, 'decisions')) && rest[0] === 'wx')) throw fsError(code); return orig(path, ...rest); };
  const kept = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  assert.throws(() => withFs({ openSync: decisionsAt('ENOSPC') }, () => run(req({ taskId: 'bt-3' }), { traceDir: trace })), { code: 4, message: 'cannot write decision file bt-3-1.json (ENOSPC); it was not created, so nothing is recorded' });
  assert.throws(() => withFs({ mkdirSync: decisionsAt('EACCES') }, () => run(req({ taskId: 'bt-3' }), { traceDir: trace })), { code: 4, message: 'cannot write decision file bt-3-1.json (EACCES): its folder cannot be made, so nothing is recorded' });
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), kept);
  assert.ok(!existsSync(join(trace, 'decisions', 'bt-3-1.json')) && !existsSync(join(trace, 'route.lock')));
});

test('second break test of #193 (H7, H8, H9): an append that could not be undone says what the file may hold; a new file whose append failed is removed even empty', () => {
  // H7: an append that wrote part of its line and could not cut it off says so, and the ledger's refusal names both cases
  // (a line written by hand, a line an append failed to finish) and what the lead does with each
  const h7 = tmp();
  run(req({ taskId: 'bt-7' }), { traceDir: h7 });
  assert.throws(() => withFs({ appendFileSync: failingHalfway('ENOSPC'), ftruncateSync: failing('EPERM') }, () => dispatch('bt-7', 'cc-opus-high', { projectStop: CLEAR, traceDir: h7, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run' });
  assert.throws(() => status('bt-7', { traceDir: h7, policyPath: POLICY_PATH }), { code: 4, message: `ledger does not end with a newline (last line unterminated: written by hand, or part or all of a line an append failed to finish); refusing to read or append (${join(h7, 'ledger.jsonl')}); the lead keeps a copy of the ledger and changes it only once it knows where the last line came from: a line an append failed to finish is removed, even one that reads as a whole record (an append can fail with only its newline unwritten), and can be one only after a command's append to ledger.jsonl that wrote before it failed (a command whose message says nothing was appended or nothing is recorded, or says no more of ledger.jsonl than that it cannot append to it, wrote nothing; any other message leaves open whether it wrote); a line written by hand gets the missing newline if it is a whole record, which changes no record, and is removed if it is part of one; a line whose origin is not known is left as it is` });
  // H8: an append that wrote its whole line and then failed (a close that reports a deferred write error), with the cut
  // failing too: the ledger holds the record, so the message no longer says nothing is recorded, and the decision file
  // is kept with its line (GPT review of #193, round 9: F2; before, it was removed, leaving a line with no file)
  const h8 = tmp();
  run(req({ taskId: 'bt-8' }), { traceDir: h8 });
  const whole = (code) => (orig) => (path, text) => { orig(path, text); throw fsError(code); };
  assert.throws(() => withFs({ appendFileSync: whole('EIO'), ftruncateSync: failing('EPERM') }, () => run(req({ taskId: 'bt-8', now: '2026-10-17T19:30:00Z' }), { traceDir: h8 })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run; decision file bt-8-2.json is kept for that line, and its path named the file this run wrote when it was looked at: check it before the next run' });
  assert.deepEqual(readLedger(h8).map((r) => r.seq), [1, 2], 'the whole line stands');
  assert.ok(existsSync(join(h8, 'decisions', 'bt-8-2.json')), 'with its decision file');
  // the same with the cut working: the ledger is as it was, and nothing is recorded
  assert.throws(() => withFs({ appendFileSync: whole('EIO') }, () => run(req({ taskId: 'bt-8', now: '2026-10-17T19:40:00Z' }), { traceDir: h8 })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file bt-8-3.json was removed again' });
  assert.deepEqual(readLedger(h8).map((r) => r.seq), [1, 2]);
  // H9: the append that creates the ledger fails before writing a byte: the empty ledger it created is removed, so the
  // trace holds no ledger (its digest in qualification-stats.json stays null), only the empty decisions/ folder
  const h9 = join(tmp(), 'fresh');
  const nothing = (code) => (orig) => (path) => { orig(path, ''); throw fsError(code); };
  assert.throws(() => withFs({ appendFileSync: nothing('ENOSPC') }, () => run(req({ taskId: 'bt-9' }), { traceDir: h9 })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); nothing stood at the path of ledger.jsonl, which this run created, when it was looked at: check it before the next run; decision file bt-9-1.json was removed again' });
  assert.deepEqual(readdirSync(h9, { recursive: true }), ['decisions']);
  const usage = join(tmp(), 'fresh');
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  assert.throws(() => withFs({ appendFileSync: nothing('EDQUOT') }, () => route.recordUsage(reading, { traceDir: usage, policyPath: USAGE_POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to usage.jsonl (EDQUOT); nothing stood at the path of usage.jsonl, which this run created, when it was looked at: check it before the next run' });
  assert.ok(!existsSync(usage), 'no usage.jsonl, and no trace folder');
});

test('second break test of #193 (H11): a lock left after an error that is no refusal is named', () => {
  // H11: a run whose command fails with an error that is no refusal (a decision file that stands, here) and whose lock
  // cannot be removed names the lock it leaves, as a refusal does
  const h11 = tmp();
  mkdirSync(join(h11, 'decisions'));
  writeFileSync(join(h11, 'decisions', 'bt-11-1.json'), '{}\n');
  const request = writeJson(req({ taskId: 'bt-11' }));
  const lockEperm = (orig) => (path, ...rest) => { if (basename(String(path)) === 'route.lock') throw fsError('EPERM'); return orig(path, ...rest); };
  const err = [];
  const write = process.stderr.write;
  process.stderr.write = (s) => { err.push(String(s)); return true; };
  let code;
  try { code = withFs({ unlinkSync: lockEperm }, () => route.main(['decide', request, '--trace', h11, '--policy', POLICY_PATH]), { lockToo: true }); } finally { process.stderr.write = write; }
  assert.equal(code, 4);
  assert.equal(err.join(''), `route.mjs: refusing to overwrite ${join(h11, 'decisions', 'bt-11-1.json')}; route.lock could not be removed (EPERM): remove it before the next run\n`);
  assert.ok(existsSync(join(h11, 'route.lock')));
});

test('second break test of #193 (H16): a trace path holding .. removes only the folders its run made', () => {
  // H16: a trace path holding '..' (a library caller's; the command line resolves --trace) is resolved before its folders
  // are made, so the run removes the folders it made and no other: before, it made E/n and removed P2, which stood
  const h16 = tmp();
  mkdirSync(join(h16, 'P2'));
  assert.throws(() => run(req({ taskId: 'bt-16', objective: '' }), { traceDir: `${h16}/E/n/../../P2/t` }), { code: 2 });
  assert.deepEqual(readdirSync(h16, { recursive: true }), ['P2']);
});

// GPT review of #193, round 9, at d330501: each case below was reproduced against that commit
const LOCK_LATE = "this run's wait for route.lock was over before it could take it; nothing is read or written: run the command again";
test('GPT review of #193, round 9 (F1, F2): a failed append is called restored only when the file reads back as it was, and its decision file is removed only then', () => {
  const trace = tmp();
  run(req({ taskId: 'r9-1' }), { traceDir: trace });
  const ledger = () => readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const kept = ledger();
  const uncertain = (code) => `cannot append to ledger.jsonl (${code}); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run`;
  // F1: the append shortens the ledger by a byte and fails. Before, the part after the old size was empty, a beginning
  // of any line, so the ledger was called restored and the message said nothing is recorded
  const shortening = () => (fd) => { FS.ftruncateSync(fd, FS.fstatSync(fd).size - 1); throw fsError('EIO'); };
  assert.throws(() => withFs({ appendFileSync: shortening }, () => run(req({ taskId: 'r9-2' }), { traceDir: trace })), { code: 4, message: `${uncertain('EIO')}; decision file r9-2-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run` });
  assert.equal(ledger(), kept.slice(0, -1), 'the ledger as the failure left it');
  assert.ok(existsSync(join(trace, 'decisions', 'r9-2-1.json')), 'the decision file is kept for the lead');
  writeFileSync(join(trace, 'ledger.jsonl'), kept);
  rmSync(join(trace, 'decisions', 'r9-2-1.json'));
  assert.throws(() => withFs({ appendFileSync: shortening }, () => dispatch('r9-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: uncertain('EIO') });
  writeFileSync(join(trace, 'ledger.jsonl'), kept);
  // a cut that reports success and leaves the part written: read back, the ledger is not as it was
  assert.throws(() => withFs({ appendFileSync: failingHalfway('ENOSPC'), ftruncateSync: () => () => {} }, () => dispatch('r9-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: uncertain('ENOSPC') });
  assert.notEqual(ledger(), kept);
  writeFileSync(join(trace, 'ledger.jsonl'), kept);
  // F2: the whole line is written, then EIO; the cut and the decision file's removal both fail. Before, the message said
  // the decision file stood without its ledger line and told the lead to remove it, while its line stood. The ledger
  // holds the record, so its file is kept with it and is not removed
  const whole = (orig) => (path, text) => { orig(path, text); throw fsError('EIO'); };
  assert.throws(() => withFs({ appendFileSync: whole, ftruncateSync: failing('EPERM'), unlinkSync: failing('EPERM') }, () => run(req({ taskId: 'r9-3' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run; decision file r9-3-1.json is kept for that line, and its path named the file this run wrote when it was looked at: check it before the next run' });
  assert.deepEqual(readLedger(trace).filter((r) => r['task-id'] === 'r9-3').map((r) => r.seq), [1]);
  assert.ok(existsSync(join(trace, 'decisions', 'r9-3-1.json')));
  assert.equal(dispatch('r9-3', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }).seq, 2, 'the record is whole: the next command follows it');
});

test('GPT review of #193, round 9 (F3): a run whose wait is over takes no lock, even one released during its last pause', () => {
  const trace = tmp();
  run(req({ taskId: 'r9-4' }), { traceDir: trace });
  writeFileSync(join(trace, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  // the pause ends late (a busy machine), 30 ms on a 5 ms wait, and the lock's holder releases it meanwhile. Before, the
  // run took the lock at its next try, after its wait was over
  let paused = 0;
  const released = () => { paused += 1; rmSync(join(trace, 'route.lock'), { force: true }); return 25; };
  assert.throws(() => onClock(() => status('r9-4', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 5 }), released), { code: 4, message: LOCK_LATE });
  assert.equal(paused, 1, 'one pause, during which the lock was released');
  assert.ok(!existsSync(join(trace, 'route.lock')));
  // a wait of 0 still takes a free lock at its one try
  assert.doesNotThrow(() => status('r9-4', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 0 }));
});

test('GPT review of #193, round 9 (F4): a ledger or usage.jsonl that cannot be read is exit 4, and folders made for the lock before a failure are removed again or named', () => {
  // a folder named ledger.jsonl or usage.jsonl: before, an unexpected error with exit 1
  const trace = tmp();
  mkdirSync(join(trace, 'ledger.jsonl'));
  assert.throws(() => status('r9-5', { traceDir: trace, policyPath: POLICY_PATH }), { code: 4, message: `cannot read ledger.jsonl (EISDIR); refusing to read or append (${join(trace, 'ledger.jsonl')})` });
  const r = cli(['status', 'r9-5', '--trace', trace]);
  assert.equal(r.code, 4, r.stderr);
  assert.match(r.stderr, /^route\.mjs: cannot read ledger\.jsonl \(EISDIR\); refusing to read or append/);
  const ut = tmp();
  mkdirSync(join(ut, 'usage.jsonl'));
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  assert.throws(() => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW }), { code: 4, message: `cannot read usage.jsonl (EISDIR); refusing to read or append (${join(ut, 'usage.jsonl')})` });
  // the trace folder's making fails after an ancestor was made: before, the ancestor stayed and the message said
  // nothing is read or written. It is removed again, or, when it cannot be, named. The folders are made one at a time
  // since round 10; a recursive make (d330501's) is given its ancestor here as it made it
  const base = tmp();
  const deep = join(base, 'a', 'b', 't');
  const partway = (orig) => (path, opts) => {
    if (String(path) === deep) { if (opts?.recursive) orig(join(base, 'a')); throw fsError('EACCES'); }
    return orig(path, opts);
  };
  assert.throws(() => withFs({ mkdirSync: partway }, () => run(req({ taskId: 'r9-6' }), { traceDir: deep })), { code: 4, message: 'cannot lock the trace: its folder cannot be made (EACCES); nothing is read or written' });
  assert.deepEqual(readdirSync(base), [], 'the folder made before the failure is removed again');
  const stuck = (orig) => (path) => { if (String(path) === join(base, 'a')) throw fsError('EBUSY'); return orig(path); };
  assert.throws(() => withFs({ mkdirSync: partway, rmdirSync: stuck }, () => run(req({ taskId: 'r9-6' }), { traceDir: deep })), { code: 4, message: `cannot lock the trace: its folder cannot be made (EACCES); nothing is read or written; ${join(base, 'a')} was made by this run and could not be removed (EBUSY), and was empty when it was looked at: remove it if it is still empty` });
  assert.deepEqual(readdirSync(base), ['a']);
  // the trace folder this run made goes away while it waits, and making it again fails: the folders the run made are
  // removed. Before, the first of them stayed, and the message named the lock's ENOENT
  const base2 = tmp();
  const t2 = join(base2, 'a', 't');
  let gone = false;
  const vanish = (orig) => (path, ...rest) => {
    if (!gone && basename(String(path)) === 'route.lock') { gone = true; FS.rmdirSync(t2); throw fsError('ENOENT'); }
    return orig(path, ...rest);
  };
  let makes = 0;
  const second = (orig) => (path, opts) => { if (String(path) === t2 && ++makes === 2) throw fsError('EACCES'); return orig(path, opts); };
  assert.throws(() => withFs({ openSync: vanish, mkdirSync: second }, () => run(req({ taskId: 'r9-7' }), { traceDir: t2 }), { lockToo: true }), { code: 4, message: 'cannot lock the trace: its folder cannot be made (EACCES); nothing is read or written' });
  assert.deepEqual(readdirSync(base2), [], 'the folders this run made are removed');
});

// GPT review of #193, round 10, at 97f8369: each case below was reproduced against that commit
test('GPT review of #193, round 10 (F3): a lock taken by a try that ended after the deadline is removed again, and the run refuses', () => {
  const trace = tmp();
  run(req({ taskId: 'r10-1' }), { traceDir: trace });
  // the first try meets the lock, and its pause (25 ms of a 30 ms wait) ends before the deadline, so the deadline check
  // passes; the run is then descheduled for 30 ms (here, inside its next create). Before, it took the lock and ran
  // a try is the lock's exclusive create ('wx'): node:fs's own reads of the lock open it too on older Node
  let tries = 0;
  const isTry = (path, flag) => basename(String(path)) === 'route.lock' && flag === 'wx';
  const slow = (orig) => (path, ...rest) => {
    if (isTry(path, rest[0])) {
      tries += 1;
      if (tries === 1) throw fsError('EEXIST');
      if (tries === 2) clockPass(30);
    }
    return orig(path, ...rest);
  };
  assert.throws(() => onClock(() => withFs({ openSync: slow }, () => status('r10-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 30 }), { lockToo: true })), { code: 4, message: LOCK_LATE });
  assert.equal(tries, 2);
  assert.ok(!existsSync(join(trace, 'route.lock')), 'the lock taken late is removed again');
  // a pause that ends after the deadline is followed by no try: no lock is created only to be removed again
  tries = 0;
  const counted = (orig) => (path, ...rest) => { if (isTry(path, rest[0])) tries += 1; return orig(path, ...rest); };
  writeFileSync(join(trace, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  const released = () => { rmSync(join(trace, 'route.lock'), { force: true }); return 25; };
  assert.throws(() => onClock(() => withFs({ openSync: counted }, () => status('r10-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 5 }), { lockToo: true }), released), { code: 4, message: LOCK_LATE });
  assert.equal(tries, 1, 'one try, made before the deadline');
  // a first try is kept whatever the time it takes: a wait of 0 takes a free lock
  tries = 0;
  const first = (orig) => (path, ...rest) => {
    if (isTry(path, rest[0]) && ++tries === 1) for (const end = performance.now() + 30; performance.now() < end;);
    return orig(path, ...rest);
  };
  assert.doesNotThrow(() => withFs({ openSync: first }, () => status('r10-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 0 }), { lockToo: true }));
});

test('GPT review of #193, round 10 (F4): the lock removes only folders this run made, and names one that stands empty and cannot be removed', () => {
  // F4-A: another run makes a/b between this run's look and its make of a/b. Before, the folders missing at the look
  // were removed on a failure, a/b with them. A make d330501..97f8369 did recursively is given the same here
  const base = tmp();
  const deep = join(base, 'a', 'b', 't');
  const other = join(base, 'a', 'b');
  const meanwhile = (orig) => (path, opts) => {
    const p = String(path);
    if (p === other && !opts?.recursive) { orig(p); throw fsError('EEXIST'); }
    if (p === deep) { if (opts?.recursive) { orig(join(base, 'a')); orig(other); } throw fsError('EACCES'); }
    return orig(path, opts);
  };
  assert.throws(() => withFs({ mkdirSync: meanwhile }, () => run(req({ taskId: 'r10-2' }), { traceDir: deep })), { code: 4, message: 'cannot lock the trace: its folder cannot be made (EACCES); nothing is read or written' });
  assert.deepEqual(readdirSync(join(base, 'a')), ['b'], "the other run's folder stays, and a, which holds it");
  // F4-B: the trace folder this run made cannot be removed after the lock's create fails. Before, the message said
  // nothing is read or written and named no folder
  const base2 = tmp();
  const t2 = join(base2, 'x', 't');
  const lockFails = (orig) => (path, ...rest) => { if (basename(String(path)) === 'route.lock' && rest[0] === 'wx') throw fsError('EACCES'); return orig(path, ...rest); };
  const busy = (orig) => (path) => { if (String(path) === t2) throw fsError('EBUSY'); return orig(path); };
  assert.throws(() => withFs({ openSync: lockFails, rmdirSync: busy }, () => run(req({ taskId: 'r10-3' }), { traceDir: t2 }), { lockToo: true }), { code: 4, message: `cannot lock the trace: route.lock (EACCES); nothing is read or written; ${t2} was made by this run and could not be removed (EBUSY), and was empty when it was looked at: remove it if it is still empty, then the folders above it up to ${join(base2, 'x')}, which this run made, if they are empty` });
  assert.deepEqual(readdirSync(base2, { recursive: true }).sort(), ['x', join('x', 't')]);
  // the same after a command that fails having written nothing (an invalid request, exit 2)
  const base3 = tmp();
  const t3 = join(base3, 't');
  const busy3 = (orig) => (path) => { if (String(path) === t3) throw fsError('EBUSY'); return orig(path); };
  assert.throws(() => withFs({ rmdirSync: busy3 }, () => run(req({ taskId: 'r10-4', objective: '' }), { traceDir: t3 })), { code: 2, message: new RegExp(`; ${t3.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} was made by this run and could not be removed \\(EBUSY\\), and was empty when it was looked at: remove it if it is still empty$`) });
  // a folder that holds what the command wrote is not this run's to remove, whatever its removal fails with (EACCES is
  // met before ENOTEMPTY): the command succeeds and names nothing
  const base4 = tmp();
  const t4 = join(base4, 't');
  const denied = (orig) => (path) => { if (String(path) === t4) throw fsError('EACCES'); return orig(path); };
  assert.doesNotThrow(() => withFs({ rmdirSync: denied }, () => run(req({ taskId: 'r10-5' }), { traceDir: t4 })));
  assert.ok(existsSync(join(t4, 'ledger.jsonl')));
});

// GPT review of #193, a second review of round 10 (F1-R10): a failed append was judged by the bytes at its path, so a file
// another process put at the path meanwhile was taken for this run's own: a new ledger was removed, and one holding the
// old bytes and a beginning of the line was cut. The hooks below act as that other process on the path, whatever the
// append passes them (its path before, its descriptor now)
test('GPT review of #193, a second review of round 10 (F1-R10, F2-R10, F3-R10): a failed append never removes or cuts a file another process put at its path; a trace folder made again slowly takes no lock late; a folder another run made first stays', () => {
  // a new ledger's entry at the path is looked at; one that stood, the file the path leads to (GPT review of #193, round
  // 32: R32-1 and R32-2's class)
  const replaced = (code, created) => `cannot append to ledger.jsonl (${code}); ${created ? 'the entry at the path of ledger.jsonl was not the file this run appended to when it was looked at (another process put it there meanwhile), and was left as it is: check it before the next run' : 'the path of ledger.jsonl did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run'}`;
  // a new ledger: the append fails having written nothing, and another process has put its own empty ledger.jsonl at
  // the path. Before, that file was removed: empty is a beginning of any line
  const fresh = join(tmp(), 'fresh');
  const theirs = join(fresh, 'ledger.jsonl');
  const putEmpty = () => () => { rmSync(theirs, { force: true }); writeFileSync(theirs, ''); throw fsError('ENOSPC'); };
  assert.throws(() => withFs({ appendFileSync: putEmpty }, () => run(req({ taskId: 'rr-1' }), { traceDir: fresh })), { code: 4, message: `${replaced('ENOSPC', true)}; decision file rr-1-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run` });
  assert.equal(readFileSync(theirs, 'utf8'), '', "the other process's ledger stands");
  assert.ok(existsSync(join(fresh, 'decisions', 'rr-1-1.json')), 'the decision file is kept for the lead');
  // the removal of this run's new, empty ledger is read back. A file another process puts at the path as it is removed
  // is theirs ('replaced', left as it is); a removal that fails and leaves this run's file standing is not called
  // restored, and is said as read back empty (GPT review of #193, round 35: R35-2). In both, the decision file is kept
  // for the lead
  const swapped = join(tmp(), 'swapped');
  const putTheirs = (orig) => (p) => { orig(p); if (String(p) === join(swapped, 'ledger.jsonl')) writeFileSync(p, 'theirs\n'); };
  assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), unlinkSync: putTheirs }, () => run(req({ taskId: 'rr-6' }), { traceDir: swapped })), { code: 4, message: `${replaced('ENOSPC', true)}; decision file rr-6-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run` });
  assert.equal(readFileSync(join(swapped, 'ledger.jsonl'), 'utf8'), 'theirs\n', "the other process's file is left as it is");
  assert.ok(existsSync(join(swapped, 'decisions', 'rr-6-1.json')));
  const stuck = join(tmp(), 'stuck');
  const noRemoval = (orig) => (p) => { if (String(p) === join(stuck, 'ledger.jsonl')) throw fsError('EBUSY'); return orig(p); };
  assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), unlinkSync: noRemoval }, () => run(req({ taskId: 'rr-7' }), { traceDir: stuck })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl, which this run created, was read back empty, and its path named it when it was looked at after this run tried to remove it: check it before the next run; decision file rr-7-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run' });
  assert.equal(readFileSync(join(stuck, 'ledger.jsonl'), 'utf8'), '', "this run's empty ledger stands");
  // it held no part of the line when it was read back, and the next run reads it as a ledger with no lines, as the
  // README says (ninth break test of #193: GPT review, round 36: R36-2)
  assert.deepEqual(readLedger(stuck), [], 'the next run reads it');
  assert.ok(existsSync(join(stuck, 'decisions', 'rr-7-1.json')));
  // a removal that fails need not leave the file standing: another process removes it first, and this run's removal
  // fails with ENOENT. The look after it finds nothing there, and that is what is said, as the README says (tenth break
  // test of #193: GPT review, round 37: R37-1; before, the README said a removal that fails leaves the file standing)
  const firstGone = join(tmp(), 'first-gone');
  let removals = 0;
  const removedFirst = (orig) => (p) => { if (String(p) !== join(firstGone, 'ledger.jsonl')) return orig(p); removals += 1; orig(p); throw fsError('ENOENT'); };
  assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), unlinkSync: removedFirst }, () => run(req({ taskId: 'rr-8' }), { traceDir: firstGone })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); nothing stood at the path of ledger.jsonl, which this run created, when it was looked at: check it before the next run; decision file rr-8-1.json was removed again' });
  assert.equal(removals, 1, "this run's removal was tried, and failed");
  assert.ok(!existsSync(join(firstGone, 'ledger.jsonl')), 'nothing stands at the path');
  assert.ok(!existsSync(join(firstGone, 'decisions', 'rr-8-1.json')));
  // a ledger that stood: the append writes part of its line, and another process puts a copy at the path, holding the old
  // bytes and that part. Before, the copy was cut back and called restored, and the decision file removed
  const trace = tmp();
  run(req({ taskId: 'rr-2' }), { traceDir: trace });
  const path = join(trace, 'ledger.jsonl');
  const copy = (orig) => (target, text) => {
    orig(target, String(text).slice(0, 10));
    const now = FS.readFileSync(path);
    rmSync(path);
    writeFileSync(path, now);
    throw fsError('EIO');
  };
  const kept = readFileSync(path, 'utf8');
  assert.throws(() => withFs({ appendFileSync: copy }, () => run(req({ taskId: 'rr-3' }), { traceDir: trace })), { code: 4, message: `${replaced('EIO', false)}; decision file rr-3-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run` });
  assert.ok(readFileSync(path, 'utf8').startsWith(kept) && readFileSync(path, 'utf8').length > kept.length, "the other process's copy is left as it is");
  assert.ok(existsSync(join(trace, 'decisions', 'rr-3-1.json')));
  writeFileSync(path, kept);
  rmSync(join(trace, 'decisions', 'rr-3-1.json'));
  // F2-R10: the trace folder vanishes during this run's first pause (25 ms of a 30 ms wait), and making it again takes
  // 30 ms. The run makes no try after the deadline: it refuses, removes the folder it made, and takes no lock
  const gone = join(tmp(), 'gone');
  run(req({ taskId: 'rr-4' }), { traceDir: gone });
  writeFileSync(join(gone, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  let tries = 0;
  const counted = (orig) => (p, ...rest) => { if (basename(String(p)) === 'route.lock' && rest[0] === 'wx') tries += 1; return orig(p, ...rest); };
  const slowMake = (orig) => (p, ...rest) => { if (String(p) === gone) clockPass(30); return orig(p, ...rest); };
  const vanish = () => { rmSync(gone, { recursive: true, force: true }); };
  assert.throws(() => onClock(() => withFs({ openSync: counted, mkdirSync: slowMake }, () => run(req({ taskId: 'rr-4' }), { traceDir: gone, lockWaitMs: 30 }), { lockToo: true }), vanish), { code: 4, message: LOCK_LATE });
  assert.equal(tries, 2, 'the try that met the lock and the try that met no folder; none after the deadline');
  assert.ok(!existsSync(gone), 'the folder made again is removed, and no lock is taken');
  // F3-R10: another run makes a after this run looked and before it makes a; this run's make of a/b then fails. a is
  // not this run's, and stays (a make done recursively, as at 97f8369, is given the same: the other run makes a)
  const base = tmp();
  const deep = join(base, 'a', 'b', 't');
  const first = (orig) => (p, opts) => {
    const s = String(p);
    if (s === join(base, 'a') && !opts?.recursive) { orig(s); throw fsError('EEXIST'); }
    if (s === join(base, 'a', 'b') || (s === deep && opts?.recursive)) { if (opts?.recursive) orig(join(base, 'a')); throw fsError('EACCES'); }
    return orig(p, opts);
  };
  assert.throws(() => withFs({ mkdirSync: first }, () => run(req({ taskId: 'rr-5' }), { traceDir: deep })), { code: 4, message: 'cannot lock the trace: its folder cannot be made (EACCES); nothing is read or written' });
  assert.deepEqual(readdirSync(base), ['a'], "the other run's folder stays");
});

// third break test of #193: a fresh reader's hypotheses, each reproduced before the fix. H1 and H4: a file whose own
// entry stands but cannot be read through it (a link that leads nowhere) was read as no file. H6: a read-back that failed
// after the cut was reported as a file not restored
test('third break test of #193 (H1, H4, H6): a ledger, usage.jsonl or route.lock that stands and cannot be read is refused and named, never read as absent; an append that cannot read back or close says what it holds is not known', () => {
  const trace = tmp();
  run(req({ taskId: 'h1-1' }), { traceDir: trace });
  const ledger = join(trace, 'ledger.jsonl');
  const kept = readFileSync(ledger);
  rmSync(ledger);
  symlinkSync(join(trace, 'elsewhere', 'ledger.jsonl'), ledger);
  // H1: status answered unknown task, rate rewrote the stats from no records, and decide began a new ledger where the
  // link points once its folder stood
  const refused = { code: 4, message: `cannot read ledger.jsonl (ENOENT); refusing to read or append (${ledger})` };
  assert.throws(() => status('h1-1', { traceDir: trace, policyPath: POLICY_PATH }), refused);
  assert.throws(() => rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW }), refused);
  assert.ok(!existsSync(join(trace, 'qualification-stats.json')), 'no stats written from no records');
  mkdirSync(join(trace, 'elsewhere'));
  assert.throws(() => run(req({ taskId: 'h1-2' }), { traceDir: trace }), refused);
  assert.ok(!existsSync(join(trace, 'elsewhere', 'ledger.jsonl')), 'no ledger begun where the link points');
  assert.ok(!existsSync(join(trace, 'decisions', 'h1-2-1.json')));
  const ut = tmp();
  symlinkSync(join(ut, 'elsewhere', 'usage.jsonl'), join(ut, 'usage.jsonl'));
  assert.throws(() => route.usageSummary({ traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW }), { code: 4, message: `cannot read usage.jsonl (ENOENT); refusing to read or append (${join(ut, 'usage.jsonl')})` });
  // a ledger that is a link to a file is read and appended through, and a failed append through it is restored
  writeFileSync(join(trace, 'elsewhere', 'ledger.jsonl'), kept);
  assert.throws(() => withFs({ appendFileSync: failingHalfway('ENOSPC') }, () => dispatch('h1-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run' });
  assert.deepEqual(readFileSync(ledger), kept, 'restored through the link');
  // the link's target is removed after the ledger's read and before the append (another process): the append opens the
  // file that stood without creating one, so it fails and begins no ledger where the link points, and the decision file
  // is removed again
  const target = join(trace, 'elsewhere', 'ledger.jsonl');
  let read = false;
  const thenGone = afterRead(ledger, () => { read = true; rmSync(target); });
  assert.throws(() => withFs(thenGone, () => run(req({ taskId: 'h1-4' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (ENOENT); decision file h1-4-1.json was removed again, so nothing is recorded' });
  assert.ok(read);
  assert.ok(!existsSync(target), 'no ledger begun where the link points');
  assert.ok(!existsSync(join(trace, 'decisions', 'h1-4-1.json')));
  writeFileSync(target, kept);
  // H4: a route.lock that is a link leading nowhere stands (the exclusive create meets it), and was read as gone: every
  // run waited, then was told to run again. It is named as standing, with what to do, every time
  symlinkSync(join(trace, 'nowhere'), join(trace, 'route.lock'));
  for (let i = 0; i < 2; i += 1) {
    assert.throws(() => status('h1-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 0 }), { code: 4, message: /^the trace is locked by another run \(route\.lock: unreadable\); nothing is read or written\. Remove route\.lock only if no run is in progress/ });
  }
  rmSync(join(trace, 'route.lock'));
  rmSync(ledger);
  writeFileSync(ledger, kept);
  // H6: the append writes part of its line and fails, the cut works, and the read-back after it fails. Before, the
  // message said the ledger could not be restored; what it holds is not known. Both seams are given: the path's read
  // and cut (before) and the descriptor's (now)
  let cut = false;
  const mark = (orig) => (...a) => { cut = true; return orig(...a); };
  const afterCut = (orig) => (...a) => { if (cut) throw fsError('EIO'); return orig(...a); };
  const readBack = (orig) => (p, ...rest) => { if (cut && p === ledger && rest.length === 0) throw fsError('EIO'); return orig(p, ...rest); };
  const h6 = { appendFileSync: failingHalfway('ENOSPC'), truncateSync: mark, readFileSync: readBack, ...onAppend(ledger, { ftruncateSync: mark, readSync: afterCut }) };
  assert.throws(() => withFs(h6, () => dispatch('h1-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl could not be read back, so what it holds is not known: check it before the next run' });
  assert.ok(cut);
  assert.deepEqual(readFileSync(ledger), kept, 'the cut worked; only the read-back failed');
  // a close that fails after the line was written: the descriptor is gone, so nothing is undone, and the message says
  // what the ledger holds is not known; the decision file is kept for the lead
  const closing = onAppend(ledger, { closeSync: (orig) => (fd) => { orig(fd); throw fsError('EIO'); } });
  assert.throws(() => withFs(closing, () => run(req({ taskId: 'h1-3' }), { traceDir: trace })), { code: 4, message: 'cannot append to ledger.jsonl (EIO); the line was written, but ledger.jsonl could not be closed, so what it holds is not known: check it before the next run; decision file h1-3-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run' });
  assert.deepEqual(readLedger(trace).filter((x) => x['task-id'] === 'h1-3').map((x) => x.seq), [1], 'here the line was written');
  assert.ok(existsSync(join(trace, 'decisions', 'h1-3-1.json')));
});

// third break test of #193: H2, H3, H5 (a trace folder another run removes meanwhile). H2: the folders missing were
// looked up once, so a folder another run removed after that look made the run refuse with "cannot be made" where the
// recursive make had made it again. H3: a reader of a trace that did not exist read it without the lock, and a writer
// that created the trace and removed it again during that read (its append failed) left the reader answering from it.
// H5: the trace gone at the first try with a wait of 0 was refused as route.lock (ENOENT), not read as absent or made
test('third break test of #193 (H2, H3, H5): a trace folder another run removes meanwhile is made again, read as absent, or refused as a wait that is over; a reader never answers from a trace it found absent', () => {
  // H2 (i): another run removes a after this run found it standing, before this run makes a/t
  const b1 = tmp();
  mkdirSync(join(b1, 'a'));
  const t1 = join(b1, 'a', 't');
  let removed = false;
  const removeA = (orig) => (p, ...rest) => { if (!removed && String(p) === t1) { removed = true; FS.rmdirSync(join(b1, 'a')); } return orig(p, ...rest); };
  assert.equal(withFs({ mkdirSync: removeA }, () => run(req({ taskId: 'h2-1' }), { traceDir: t1 })).record.seq, 1);
  assert.ok(removed);
  // H2 (ii): another run makes t (this run's make meets EEXIST), then removes it before this run's look at it
  const t2 = join(tmp(), 't');
  let other = false;
  const makeT = (orig) => (p, ...rest) => { if (!other && String(p) === t2) { other = true; orig(p); } return orig(p, ...rest); };
  let gone = false;
  const removeT = (orig) => (p, ...rest) => { if (other && !gone && String(p) === t2) { gone = true; FS.rmdirSync(t2); } return orig(p, ...rest); };
  assert.equal(withFs({ mkdirSync: makeT, statSync: removeT }, () => run(req({ taskId: 'h2-2' }), { traceDir: t2 })).record.seq, 1);
  assert.ok(gone);
  // H5: the trace is removed between the run's look and its first try, with a wait of 0. A reader reads it as absent; a
  // writer makes it again, and with its wait over it refuses and removes what it made
  const t5 = tmp();
  let first = true;
  const vanish = (orig) => (p, ...rest) => { if (first && basename(String(p)) === 'route.lock' && rest[0] === 'wx') { first = false; FS.rmdirSync(t5); } return orig(p, ...rest); };
  assert.throws(() => withFs({ openSync: vanish }, () => status('h5-1', { traceDir: t5, policyPath: POLICY_PATH, lockWaitMs: 0 }), { lockToo: true }), { code: 2, message: 'unknown task h5-1: no ledger records' });
  mkdirSync(t5);
  first = true;
  assert.throws(() => withFs({ openSync: vanish }, () => run(req({ taskId: 'h5-1' }), { traceDir: t5, lockWaitMs: 0 }), { lockToo: true }), { code: 4, message: LOCK_LATE });
  assert.ok(!existsSync(t5), 'the folder it made again is removed');
  // H3: a usage summary of a trace that does not exist; a writer creates it and its usage.jsonl during the reader's
  // pass (here, as the reader loads its policy), then its append fails and it removes both, before the reader looks
  // again. The reader answered from the reading that was never recorded
  const t3 = join(tmp(), 'fresh');
  const usageFile = join(t3, 'usage.jsonl');
  const line = `${JSON.stringify({ ts: NOW, windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' } } })}\n`;
  let wrote = false;
  let undone = false;
  const writer = (orig) => (p, ...rest) => {
    if (!wrote && String(p) === USAGE_POLICY_PATH) { wrote = true; FS.mkdirSync(t3); FS.writeFileSync(usageFile, line); }
    return orig(p, ...rest);
  };
  const undo = (orig) => (p, ...rest) => {
    if (wrote && !undone && String(p) === t3) { undone = true; FS.unlinkSync(usageFile); FS.rmdirSync(t3); }
    return orig(p, ...rest);
  };
  // (the reader's look after its pass is stands(), lstat, since the fourth break test's H2; existsSync before)
  const answer = withFs({ openSync: writer, existsSync: undo, lstatSync: undo }, () => route.usageSummary({ traceDir: t3, policyPath: USAGE_POLICY_PATH, now: NOW }));
  assert.ok(wrote && undone);
  assert.equal(answer.reading, null, 'no reading: none was recorded');
  assert.ok(!existsSync(t3));
});

// GPT review of #193, round 12. N1: an append that succeeded checked nothing, so a ledger another process moved aside
// while the line was written (a copy of its old bytes, or nothing, put at the path) kept the line out of the trace:
// decide returned seq 1, its decision file stood, and status found no ledger record. N2: a lock under a trace path that
// had become a file (ENOTDIR) was named as standing, for the lead to remove; so was the run's own at its release
test('GPT review of #193, round 12 (N1, N2): a line written to a file the path no longer names is refused, and its decision file kept; a lock under a path through a file is not named as standing', () => {
  const kept = (task) => `; decision file ${task}-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run`;
  const moved = 'the line was appended to ledger.jsonl, but the path of ledger.jsonl did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run';
  // the descriptors the append opens on a path (an exclusive create, or numeric flags), and which of them are still open
  const counting = (path) => {
    const open = new Set();
    const hooks = {
      openSync: (orig) => (p, flags, ...rest) => { const fd = orig(p, flags, ...rest); if (String(p) === path && (flags === 'ax+' || typeof flags === 'number')) open.add(fd); return fd; },
      closeSync: (orig) => (fd, ...rest) => { open.delete(fd); return orig(fd, ...rest); }
    };
    return { open, hooks };
  };
  // a ledger that stood: moved aside, and a copy of its old bytes put at the path, as the line is written
  const trace = tmp();
  run(req({ taskId: 'n1-seed' }), { traceDir: trace });
  const ledger = join(trace, 'ledger.jsonl');
  const old = readFileSync(ledger);
  const c1 = counting(ledger);
  const swap = (orig) => (fd, text) => { FS.renameSync(ledger, join(trace, 'aside.jsonl')); FS.writeFileSync(ledger, old); return orig(fd, text); };
  assert.throws(() => withFs({ appendFileSync: swap, ...c1.hooks }, () => run(req({ taskId: 'n1-1' }), { traceDir: trace })), { code: 4, message: `${moved}${kept('n1-1')}` });
  assert.deepEqual(readFileSync(ledger), old, 'the file at the path is left as it is');
  const aside = readFileSync(join(trace, 'aside.jsonl'), 'utf8');
  assert.ok(aside.startsWith(old.toString()) && aside.slice(old.length).includes('"n1-1"'), 'the line stands in the file it was written to');
  assert.ok(existsSync(join(trace, 'decisions', 'n1-1-1.json')), 'the decision file is kept for the lead');
  assert.equal(c1.open.size, 0, 'the descriptor is closed');
  // a new ledger: moved aside as the line is written, with nothing or an empty file put at the path
  for (const [task, put] of [['n1-2', null], ['n1-3', '']]) {
    const fresh = join(tmp(), 'fresh');
    const path = join(fresh, 'ledger.jsonl');
    const c2 = counting(path);
    const away = (orig) => (fd, text) => { FS.renameSync(path, join(fresh, 'aside.jsonl')); if (put !== null) FS.writeFileSync(path, put); return orig(fd, text); };
    assert.throws(() => withFs({ appendFileSync: away, ...c2.hooks }, () => run(req({ taskId: task }), { traceDir: fresh })), { code: 4, message: `${moved}${kept(task)}` });
    assert.equal(existsSync(path) ? readFileSync(path, 'utf8') : null, put, 'what stands at the path is left as it is');
    assert.match(readFileSync(join(fresh, 'aside.jsonl'), 'utf8'), new RegExp(`"${task}"`));
    assert.ok(existsSync(join(fresh, 'decisions', `${task}-1.json`)));
    assert.equal(c2.open.size, 0, 'the descriptor is closed');
  }
  // the check itself fails once the line is written: what the path names is not known, and the decision file is kept
  let written = false;
  const unread = onAppend(ledger, {
    appendFileSync: (orig) => (fd, text) => { const out = orig(fd, text); written = true; return out; },
    fstatSync: (orig) => (fd, ...rest) => { if (written) throw fsError('EIO'); return orig(fd, ...rest); }
  });
  assert.throws(() => withFs(unread, () => run(req({ taskId: 'n1-4' }), { traceDir: trace })), { code: 4, message: `the line was appended to ledger.jsonl, but whether ledger.jsonl is still the file this run appended to could not be read (EIO): check it before the next run${kept('n1-4')}` });
  assert.ok(written);
  assert.ok(readFileSync(ledger, 'utf8').includes('"n1-4"'), 'the line stands');
  assert.ok(existsSync(join(trace, 'decisions', 'n1-4-1.json')));
  // N2: a stale lock, and the trace replaced by a file during the wait, which ends after the deadline. No lock can stand
  // under a file: the wait is over, not a lock held by another run
  const t2 = tmp();
  writeFileSync(join(t2, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  let paused = 0;
  const toFile = () => { paused += 1; rmSync(t2, { recursive: true, force: true }); writeFileSync(t2, ''); return 10; };
  assert.throws(() => onClock(() => status('t-1', { traceDir: t2, policyPath: POLICY_PATH, lockWaitMs: 5 }), toFile), { code: 4, message: LOCK_LATE });
  assert.equal(paused, 1, 'one pause, during which the trace became a file');
  // N2, at the release: the trace is replaced by a file while a command runs; its lock cannot stand there, so the
  // command is not told that route.lock could not be removed
  const t3 = tmp();
  run(req({ taskId: 'n2-1' }), { traceDir: t3 });
  let swapped = false;
  const thenFile = afterRead(join(t3, 'ledger.jsonl'), () => { swapped = true; FS.renameSync(t3, `${t3}-aside`); FS.writeFileSync(t3, ''); });
  const st = withFs(thenFile, () => status('n2-1', { traceDir: t3, policyPath: POLICY_PATH }));
  assert.ok(swapped);
  assert.match(st.text, /^task: n2-1\n/, 'the command answers, with nothing said of route.lock');
});

// GPT review of #193, round 13 (R13-1): the check after a successful append asked whether the path's own entry was the
// file written to when this run had created it, so a new ledger or usage.jsonl moved aside, with a link to that same
// file put at the path, was refused, although the path still leads to the whole line. What the path leads to is what
// the next run reads, so that is what the check compares; a link to another file is still refused
test('GPT review of #193, round 13 (R13-1): a line written to the file the path still leads to stands, through a link put there meanwhile; a link to another file is refused', () => {
  const moved = (name) => `the line was appended to ${name}, but the path of ${name} did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run`;
  // after the write: the file moved aside, and a link at the path to target (the moved file, or a copy of what it held
  // before the line)
  const relink = (path, target) => (orig) => (fd, text) => {
    const before = FS.readFileSync(path);
    const out = orig(fd, text);
    const dir = dirname(path);
    FS.renameSync(path, join(dir, 'aside.jsonl'));
    if (target === 'copy') FS.writeFileSync(join(dir, 'copy.jsonl'), before);
    symlinkSync(target === 'copy' ? 'copy.jsonl' : 'aside.jsonl', path);
    return out;
  };
  // a new ledger, linked to itself: decide records seq 1, and the next run reads it through the link
  const t1 = tmp();
  const l1 = join(t1, 'ledger.jsonl');
  withFs({ appendFileSync: relink(l1, 'aside') }, () => run(req({ taskId: 'r13-1' }), { traceDir: t1 }));
  assert.ok(FS.lstatSync(l1).isSymbolicLink());
  assert.match(status('r13-1', { traceDir: t1, policyPath: POLICY_PATH }).text, /^task: r13-1\nlast seq: 1\n/);
  assert.ok(existsSync(join(t1, 'decisions', 'r13-1-1.json')));
  // a new usage.jsonl, the same (the counterexample), and one that stood (the control, which was not refused before)
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  for (const stood of [false, true]) {
    const ut = tmp();
    const u = join(ut, 'usage.jsonl');
    if (stood) writeFileSync(u, '');
    withFs({ appendFileSync: relink(u, 'aside') }, () => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW }));
    assert.equal(route.readUsage(ut).length, 1, 'the reading is read through the link');
  }
  // a link to another file (a copy of what the ledger held before the line) is not the file written to: refused
  const t2 = tmp();
  const l2 = join(t2, 'ledger.jsonl');
  run(req({ taskId: 'r13-2' }), { traceDir: t2 });
  for (const [task, fresh] of [['r13-3', false], ['r13-4', true]]) {
    const dir = fresh ? tmp() : t2;
    const path = fresh ? join(dir, 'ledger.jsonl') : l2;
    const make = fresh
      ? (orig) => (fd, text) => { const out = orig(fd, text); FS.renameSync(path, join(dir, 'aside.jsonl')); FS.writeFileSync(join(dir, 'copy.jsonl'), ''); symlinkSync('copy.jsonl', path); return out; }
      : relink(path, 'copy');
    assert.throws(() => withFs({ appendFileSync: make }, () => run(req({ taskId: task }), { traceDir: dir })), { code: 4, message: `${moved('ledger.jsonl')}; decision file ${task}-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run` });
    assert.ok(existsSync(join(dir, 'decisions', `${task}-1.json`)));
  }
});

// fourth break test of #193 (H1, H4): a record's seq and checks come from the ledger the run read, and its line went to
// whatever file the path named at the append: a ledger another process replaced, removed or wrote to between the read
// and the append (a git checkout of the committed trace) was appended to, the command succeeded, and the ledger no
// longer read (seq 2 does not follow 0, or an unparseable line). H4: two trace folders whose ledger is one file through
// a link, each with its own lock, both recorded seq 2
test('fourth break test of #193 (H1, H4): a ledger or usage.jsonl another process changed, replaced, removed or created between the read and the append is not appended to, and nothing is recorded', () => {
  const stale = (name) => `cannot append to ${name}: when the append was to be made, it was not what this run read (another process created, changed or replaced it meanwhile), so nothing was appended, and it was left as it is: check it, then run the command again`;
  const api = (trace, more = {}) => ({ projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, ...more });
  // replaced by another file (here empty) after the read: dispatch refuses, and the file at the path is left as it is
  const t1 = tmp();
  const l1 = join(t1, 'ledger.jsonl');
  run(req({ taskId: 'f1-1' }), { traceDir: t1 });
  const replace = () => { FS.writeFileSync(`${l1}.other`, ''); FS.renameSync(`${l1}.other`, l1); };
  assert.throws(() => withFs(afterRead(l1, replace), () => dispatch('f1-1', 'cc-opus-high', api(t1))), { code: 4, message: stale('ledger.jsonl') });
  assert.equal(readFileSync(l1, 'utf8'), '');
  // removed after the read: the ledger the run read is opened without creating one, so the open fails and no ledger is
  // begun; the decision file is removed again
  const t2 = tmp();
  const l2 = join(t2, 'ledger.jsonl');
  run(req({ taskId: 'f1-2' }), { traceDir: t2 });
  assert.throws(() => withFs(afterRead(l2, () => FS.unlinkSync(l2)), () => run(req({ taskId: 'f1-3' }), { traceDir: t2 })), { code: 4, message: 'cannot append to ledger.jsonl (ENOENT); decision file f1-3-1.json was removed again, so nothing is recorded' });
  assert.ok(!existsSync(l2));
  assert.ok(!existsSync(join(t2, 'decisions', 'f1-3-1.json')));
  // written to after the read (part of a line): the outcome is not recorded, and what the other process wrote stands
  const t3 = tmp();
  const l3 = join(t3, 'ledger.jsonl');
  const d3 = run(req({ taskId: 'f1-4' }), { traceDir: t3 });
  dispatch('f1-4', 'cc-opus-high', api(t3));
  const o = outcome({ 'task-id': 'f1-4', 'original-brief-fingerprint': d3.briefFingerprint });
  const before = readFileSync(l3, 'utf8');
  assert.throws(() => withFs(afterRead(l3, () => FS.appendFileSync(l3, '{"partial')), () => recordOutcome(o, api(t3))), { code: 4, message: `${stale('ledger.jsonl')}; outcome f1-4-3.json was removed again, so nothing is recorded` });
  assert.equal(readFileSync(l3, 'utf8'), `${before}{"partial`);
  assert.ok(!existsSync(join(t3, 'outcomes', 'f1-4-3.json')));
  // created after the run found none (here as its decision file is created): it is not this run's new file
  const t4 = tmp();
  const l4 = join(t4, 'ledger.jsonl');
  const theirs = `${JSON.stringify({ x: 1 })}\n`;
  const create = (orig) => (p, flags, ...rest) => { const fd = orig(p, flags, ...rest); if (basename(String(p)) === 'f1-5-1.json') FS.writeFileSync(l4, theirs); return fd; };
  assert.throws(() => withFs({ openSync: create }, () => run(req({ taskId: 'f1-5' }), { traceDir: t4 })), { code: 4, message: `${stale('ledger.jsonl')}; decision file f1-5-1.json was removed again, so nothing is recorded` });
  assert.equal(readFileSync(l4, 'utf8'), theirs);
  // usage.jsonl, the same
  const ut = tmp();
  const u = join(ut, 'usage.jsonl');
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  writeFileSync(u, '');
  assert.throws(() => withFs(afterRead(u, () => FS.unlinkSync(u)), () => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to usage.jsonl (ENOENT)' });
  assert.ok(!existsSync(u));
  writeFileSync(u, '');
  assert.throws(() => withFs(afterRead(u, () => FS.appendFileSync(u, '\n')), () => route.recordUsage(reading, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW })), { code: 4, message: stale('usage.jsonl') });
  assert.equal(readFileSync(u, 'utf8'), '\n');
  // H4: trace b's ledger and decisions are links to trace a's. A dispatch on b, made while a dispatch on a has read the
  // ledger, records seq 2 under b's own lock; the one on a then meets a ledger that is not what it read and refuses, so
  // the ledger reads, with one seq 2
  const base = tmp();
  const a = join(base, 'a');
  const b = join(base, 'b');
  run(req({ taskId: 'f1-6' }), { traceDir: a });
  mkdirSync(b);
  symlinkSync(join(a, 'ledger.jsonl'), join(b, 'ledger.jsonl'));
  symlinkSync(join(a, 'decisions'), join(b, 'decisions'));
  let inner = null;
  const nested = afterRead(join(a, 'ledger.jsonl'), () => { inner = dispatch('f1-6', 'cc-opus-high', api(b, { lockWaitMs: 0 })); });
  assert.throws(() => withFs(nested, () => dispatch('f1-6', 'cc-opus-high', api(a))), { code: 4, message: stale('ledger.jsonl') });
  assert.equal(inner?.seq, 2);
  assert.deepEqual(readLedger(a).map((x) => x.seq), [1, 2]);
  // the same hook acting on nothing (the control): the dispatch is recorded
  const t5 = tmp();
  run(req({ taskId: 'f1-7' }), { traceDir: t5 });
  assert.equal(withFs(afterRead(join(t5, 'ledger.jsonl'), () => {}), () => dispatch('f1-7', 'cc-opus-high', api(t5))).seq, 2);
});

// fourth break test of #193 (H2): a reader took a trace path that stands and leads to no folder (a link that leads
// nowhere, a link loop) for a trace that does not exist: status answered unknown task (exit 2), and the usage summary
// that no reading was recorded (exit 0), where the writers refused (exit 4). H3 (README): a lock that cannot be removed
// after a command that failed keeps that command's exit code, and its message names the lock
test('fourth break test of #193 (H2, H3): status and the usage summary refuse a trace path that stands and leads to no folder, as the writers do; a failed command whose lock stays keeps its exit code and names it', () => {
  const base = tmp();
  const real = join(base, 'real');
  const link = join(base, 'link');
  run(req({ taskId: 'f2-1' }), { traceDir: real });
  symlinkSync(real, link);
  FS.renameSync(real, join(base, 'real.off'));
  const loop = join(base, 'loop');
  symlinkSync('loop', loop);
  for (const [dir, code] of [[link, 'ENOENT'], [loop, 'ELOOP']]) {
    const refused = { code: 4, message: `cannot lock the trace: its folder cannot be read (${code}); nothing is read or written` };
    // refused at the reader's first look, before any pass reads anything (its policy included); the look after an absent
    // pass would refuse it too, only after two passes (GPT review of #193, round 15: R15-3)
    let reads = 0;
    const counting = (orig) => (p, ...rest) => { if (String(p) === POLICY_PATH) reads += 1; return orig(p, ...rest); };
    assert.throws(() => withFs({ openSync: counting }, () => status('f2-1', { traceDir: dir, policyPath: POLICY_PATH })), refused);
    assert.equal(reads, 0, `${code}: refused before any pass`);
    assert.throws(() => route.usageSummary({ traceDir: dir, policyPath: USAGE_POLICY_PATH, now: NOW }), refused);
    assert.throws(() => run(req({ taskId: 'f2-2' }), { traceDir: dir }), { code: 4, message: `cannot lock the trace: its folder cannot be made (${code}); nothing is read or written` });
    const c = cli(['status', 'f2-1', '--trace', dir]);
    assert.equal(c.code, 4, c.stderr);
  }
  assert.deepEqual(readdirSync(base).sort(), ['link', 'loop', 'real.off'], 'nothing made');
  // the trace replaced by a link that leads nowhere between the reader's look and its first try: refused, not absent
  const t2 = tmp();
  run(req({ taskId: 'f2-3' }), { traceDir: t2 });
  let swapped = false;
  const swap = (orig) => (p, ...rest) => {
    if (!swapped && basename(String(p)) === 'route.lock' && rest[0] === 'wx') { swapped = true; FS.renameSync(t2, `${t2}.off`); symlinkSync(join(base, 'nowhere'), t2); }
    return orig(p, ...rest);
  };
  assert.throws(() => withFs({ openSync: swap }, () => status('f2-3', { traceDir: t2, policyPath: POLICY_PATH, lockWaitMs: 0 }), { lockToo: true }), { code: 4, message: 'cannot lock the trace: route.lock (ENOENT); nothing is read or written' });
  assert.ok(swapped);
  // a trace that does not exist is still read as empty, and nothing is made
  const none = join(base, 'none');
  assert.throws(() => status('f2-1', { traceDir: none, policyPath: POLICY_PATH }), { code: 2, message: 'unknown task f2-1: no ledger records' });
  assert.ok(!existsSync(none));
  // the same path made a link that leads nowhere during that reader's pass: its look after the pass refuses it, rather
  // than answer from the pass
  const gone = join(base, 'gone');
  let linked = false;
  const linking = (orig) => (p, ...rest) => {
    if (!linked && basename(String(p)) === basename(POLICY_PATH)) { linked = true; symlinkSync(join(base, 'nowhere'), gone); }
    return orig(p, ...rest);
  };
  assert.throws(() => withFs({ openSync: linking }, () => status('f2-1', { traceDir: gone, policyPath: POLICY_PATH })), { code: 4, message: 'cannot lock the trace: its folder cannot be read (ENOENT); nothing is read or written' });
  assert.ok(linked);
  // H3: a refused or invalid command whose lock cannot be removed keeps its exit code; the message names the lock
  const t3 = tmp();
  run(req({ taskId: 'f2-4' }), { traceDir: t3 });
  const keep = (orig) => (p, ...rest) => { if (basename(String(p)) === 'route.lock') throw fsError('EPERM'); return orig(p, ...rest); };
  assert.throws(() => withFs({ unlinkSync: keep }, () => run(req({ taskId: 'f2-5', objective: '' }), { traceDir: t3 }), { lockToo: true }), { code: 2, message: /; route\.lock could not be removed \(EPERM\): remove it before the next run$/ });
  assert.ok(existsSync(join(t3, 'route.lock')));
});

// fourth break test of #193 (H5): a reader whose trace went away during its wait read it as absent, and when a writer
// made it again, locked, during that pass, read it once more under the lock with a new wait: it waited about twice its
// wait and tried after its wait was over. The clock here is the pauses' own (performance.now advances only by them), so
// the tries are exact
test('fourth break test of #193 (H5): a reader that reads the trace again under the lock keeps its first wait: no try after it is over', () => {
  const trace = tmp();
  run(req({ taskId: 'f5-1' }), { traceDir: trace });
  const stale = `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`;
  writeFileSync(join(trace, 'route.lock'), stale);
  const wait = Atomics.wait;
  const own = Object.getOwnPropertyDescriptor(performance, 'now');
  let t = 0;
  let pauses = 0;
  let removed = false;
  let remade = false;
  const tries = [];
  Atomics.wait = (arr, i, v, ms) => {
    t += ms;
    pauses += 1;
    if (pauses === 2) { removed = true; FS.rmSync(trace, { recursive: true, force: true }); }
    return 'timed-out';
  };
  // defined, not assigned: on Node 18 performance has no writable now to assign to
  Object.defineProperty(performance, 'now', { value: () => t, configurable: true, writable: true });
  const policyRead = (orig) => (p, ...rest) => {
    if (removed && !remade && String(p) === POLICY_PATH) { remade = true; FS.mkdirSync(trace); FS.writeFileSync(join(trace, 'route.lock'), stale); }
    return orig(p, ...rest);
  };
  const tryLog = (orig) => (p, flags, ...rest) => { if (basename(String(p)) === 'route.lock' && flags === 'wx') tries.push(t); return orig(p, flags, ...rest); };
  try {
    assert.throws(() => withFs({ openSync: (orig) => policyRead(tryLog(orig)) }, () => status('f5-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 100 }), { lockToo: true }), { code: 4, message: /^the trace is locked by another run \(route\.lock: pid 999999, decide/ });
  } finally {
    Atomics.wait = wait;
    if (own) Object.defineProperty(performance, 'now', own); else delete performance.now;
  }
  assert.ok(removed && remade);
  assert.deepEqual(tries, [0, 25, 50, 50, 75], 'the second pass tries only before the first pass\'s deadline (100)');
  assert.equal(t, 100);
  // the absent pass ends after the deadline (a slow policy read): the second pass makes no try at all
  writeFileSync(join(trace, 'route.lock'), stale);
  t = 0;
  pauses = 0;
  removed = false;
  remade = false;
  tries.length = 0;
  const slowRead = (orig) => (p, ...rest) => { if (removed && !remade && String(p) === POLICY_PATH) t = 120; return policyRead(orig)(p, ...rest); };
  Atomics.wait = (arr, i, v, ms) => { t += ms; pauses += 1; if (pauses === 2) { removed = true; FS.rmSync(trace, { recursive: true, force: true }); } return 'timed-out'; };
  Object.defineProperty(performance, 'now', { value: () => t, configurable: true, writable: true });
  try {
    assert.throws(() => withFs({ openSync: (orig) => slowRead(tryLog(orig)) }, () => status('f5-1', { traceDir: trace, policyPath: POLICY_PATH, lockWaitMs: 100 }), { lockToo: true }), { code: 4, message: /^the trace is locked by another run \(route\.lock: pid 999999, decide/ });
  } finally {
    Atomics.wait = wait;
    if (own) Object.defineProperty(performance, 'now', own); else delete performance.now;
  }
  assert.ok(removed && remade);
  assert.deepEqual(tries, [0, 25, 50]);
});

// fourth break test of #193 (H7): a FIFO at route.lock or ledger.jsonl made the run hang (its read blocked), past its
// wait. Each case runs in a child, so one that hangs is killed and fails rather than hanging the suite
test('fourth break test of #193 (H7): a route.lock or ledger.jsonl that is neither a file nor a folder (a FIFO) is not read: the run refuses', { skip: process.platform === 'win32' }, () => {
  for (const [which, expected] of [
    ['route.lock', /^refused 4 the trace is locked by another run \(route\.lock: unreadable\); nothing is read or written/],
    ['ledger.jsonl', /^refused 4 cannot read ledger\.jsonl \(not a regular file\); refusing to read or append \(/]
  ]) {
    const trace = tmp();
    run(req({ taskId: 'f7-1' }), { traceDir: trace });
    FS.rmSync(join(trace, which), { force: true });
    assert.equal(spawnSync('mkfifo', [join(trace, which)]).status, 0);
    const c = spawnSync(process.execPath, ['--input-type=module', '-e', `
      const r = await import(${JSON.stringify(ROUTE)});
      try { r.status('f7-1', { traceDir: ${JSON.stringify(trace)}, policyPath: ${JSON.stringify(POLICY_PATH)}, lockWaitMs: 0 }); console.log('answered'); }
      catch (e) { console.log('refused', e.code, e.message); }`], { encoding: 'utf8', timeout: 15000 });
    assert.equal(c.signal, null, `${which}: the run ends on its own`);
    assert.match(c.stdout, expected, which);
    assert.ok(!existsSync(join(trace, 'route.lock')) || which === 'route.lock', 'the run that refused at the ledger released its lock');
  }
  // the run's own lock replaced by a FIFO while it runs (here as it loads its policy): its release does not read it, and
  // leaves it, as another's (the next run names it unreadable)
  const trace = tmp();
  run(req({ taskId: 'f7-2' }), { traceDir: trace });
  const lock = join(trace, 'route.lock');
  const c = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { createRequire, syncBuiltinESMExports } from 'node:module';
    import { execFileSync } from 'node:child_process';
    const FS = createRequire(import.meta.url)('node:fs');
    const open = FS.openSync;
    let done = false;
    FS.openSync = (p, ...rest) => { if (!done && String(p) === ${JSON.stringify(POLICY_PATH)}) { done = true; FS.rmSync(${JSON.stringify(lock)}); execFileSync('mkfifo', [${JSON.stringify(lock)}]); } return open(p, ...rest); };
    syncBuiltinESMExports();
    const r = await import(${JSON.stringify(ROUTE)});
    try { r.status('f7-2', { traceDir: ${JSON.stringify(trace)}, policyPath: ${JSON.stringify(POLICY_PATH)} }); console.log('answered', done); }
    catch (e) { console.log('refused', e.code, e.message); }`], { encoding: 'utf8', timeout: 15000 });
  assert.equal(c.signal, null, 'the release ends on its own');
  assert.equal(c.stdout, 'answered true\n', c.stderr);
  assert.ok(FS.lstatSync(lock).isFIFO());
});

// GPT review of #193, round 15. R15-1: an empty ledger or usage.jsonl replaced, between the read and the append, by a
// FIFO or a link to /dev/null took the line (each reads as empty, like the file read), and the command succeeded with
// nothing recorded. R15-4: one replaced by a link to another file with the same bytes was appended to. The replacement is
// made here as the append makes its folder: after the read, before the append's open
const STALE = (name) => `cannot append to ${name}: when the append was to be made, it was not what this run read (another process created, changed or replaced it meanwhile), so nothing was appended, and it was left as it is: check it, then run the command again`;
const API = (trace, more = {}) => ({ projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, ...more });
const READING = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
const atAppend = (dir, act) => ({ mkdirSync: (orig) => { let done = false; return (p, ...rest) => { if (!done && String(p) === dir) { done = true; act(); } return orig(p, ...rest); }; } });
test('GPT review of #193, round 15 (R15-1): an empty ledger or usage.jsonl replaced by a FIFO or a device after the read is not appended to, and nothing is recorded', { skip: process.platform === 'win32' }, () => {
  const fifo = (p) => { FS.rmSync(p); assert.equal(spawnSync('mkfifo', [p]).status, 0); };
  const devNull = (p) => { FS.rmSync(p); symlinkSync('/dev/null', p); };
  for (const [what, put] of [['a FIFO', fifo], ['a link to /dev/null', devNull]]) {
    // R15-1, the ledger through decide: the decision file is removed again
    const t = tmp();
    const ledger = join(t, 'ledger.jsonl');
    writeFileSync(ledger, '');
    assert.throws(() => withFs(atAppend(t, () => put(ledger)), () => run(req({ taskId: 'r15-1' }), { traceDir: t })), { code: 4, message: 'cannot append to ledger.jsonl (not a regular file); decision file r15-1-1.json was removed again, so nothing is recorded' }, what);
    assert.ok(!FS.lstatSync(ledger).isFile(), `${what}: left as it is`);
    assert.ok(!existsSync(join(t, 'decisions', 'r15-1-1.json')), `${what}: no decision file without its line`);
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock is released`);
    // usage.jsonl, through recordUsage
    const ut = tmp();
    const usage = join(ut, 'usage.jsonl');
    writeFileSync(usage, '');
    assert.throws(() => withFs(atAppend(ut, () => put(usage)), () => route.recordUsage(READING, { traceDir: ut, policyPath: USAGE_POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to usage.jsonl (not a regular file)' }, what);
    assert.ok(!FS.lstatSync(usage).isFile(), `${what}: left as it is`);
  }
});
test('GPT review of #193, round 15 (R15-4): a ledger or usage.jsonl replaced by a link to another file with the same bytes is not appended to; a link to the file the run read is', () => {
  // R15-4: the ledger replaced by a link to another file holding the same bytes: refused, and that file is left as it is
  const t4 = tmp();
  const l4 = join(t4, 'ledger.jsonl');
  run(req({ taskId: 'r15-4' }), { traceDir: t4 });
  const same = readFileSync(l4);
  const other = join(t4, 'other.jsonl');
  assert.throws(() => withFs(atAppend(t4, () => { writeFileSync(other, same); FS.rmSync(l4); symlinkSync(other, l4); }), () => dispatch('r15-4', 'cc-opus-high', API(t4))), { code: 4, message: STALE('ledger.jsonl') });
  assert.deepEqual(readFileSync(other), same, 'the other file is left as it is');
  // usage.jsonl, the same
  const u4 = tmp();
  const usage = join(u4, 'usage.jsonl');
  route.recordUsage(READING, { traceDir: u4, policyPath: USAGE_POLICY_PATH, now: NOW });
  const read = readFileSync(usage);
  const copy = join(u4, 'copy.jsonl');
  const later = '2026-10-17T19:30:00Z';
  assert.throws(() => withFs(atAppend(u4, () => { writeFileSync(copy, read); FS.rmSync(usage); symlinkSync(copy, usage); }), () => route.recordUsage(READING, { traceDir: u4, policyPath: USAGE_POLICY_PATH, now: later })), { code: 4, message: STALE('usage.jsonl') });
  assert.deepEqual(readFileSync(copy), read);
  // the control: a link put at the path to the file the run read is appended through
  const t5 = tmp();
  const l5 = join(t5, 'ledger.jsonl');
  run(req({ taskId: 'r15-5' }), { traceDir: t5 });
  const moved = join(t5, 'moved.jsonl');
  assert.equal(withFs(atAppend(t5, () => { FS.renameSync(l5, moved); symlinkSync(moved, l5); }), () => dispatch('r15-5', 'cc-opus-high', API(t5))).seq, 2);
  assert.deepEqual(readLedger(t5).map((x) => x.seq), [1, 2]);
});
test('GPT review of #193, round 15 (H7): another run\'s route.lock replaced by a FIFO as the run reads it is not read: the run names it unreadable; a socket is not read as a file either', { skip: process.platform === 'win32' }, () => {
  // H7, what remained of it: another run's route.lock, read to name its holder, replaced by a FIFO as the run looks at it.
  // Before, a look (stat) and then a read of the path: a FIFO put there between them was read, and the run hung. The
  // FIFO is put here at the first of that look or the read's own open (in a child, so a run that hangs is killed)
  const t7 = tmp();
  const lock = join(t7, 'route.lock');
  writeFileSync(lock, `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  const c = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { createRequire, syncBuiltinESMExports } from 'node:module';
    import { execFileSync } from 'node:child_process';
    const FS = createRequire(import.meta.url)('node:fs');
    const { statSync, openSync } = FS;
    const lock = ${JSON.stringify(lock)};
    let done = false;
    const put = () => { done = true; FS.rmSync(lock); execFileSync('mkfifo', [lock]); };
    FS.statSync = (p, ...rest) => { const st = statSync(p, ...rest); if (!done && String(p) === lock) put(); return st; };
    FS.openSync = (p, flags, ...rest) => { if (!done && String(p) === lock && typeof flags === 'number') put(); return openSync(p, flags, ...rest); };
    syncBuiltinESMExports();
    const r = await import(${JSON.stringify(ROUTE)});
    try { r.status('r15-7', { traceDir: ${JSON.stringify(t7)}, policyPath: ${JSON.stringify(POLICY_PATH)}, lockWaitMs: 0 }); console.log('answered'); }
    catch (e) { console.log('refused', done, e.code, e.message); }`], { encoding: 'utf8', timeout: 15000 });
  assert.equal(c.signal, null, 'the run ends on its own');
  assert.match(c.stdout, /^refused true 4 the trace is locked by another run \(route\.lock: unreadable\); nothing is read or written/, c.stderr);
  assert.ok(FS.lstatSync(lock).isFIFO(), 'left as it is');  // a socket is not a regular file either (its open fails, ENXIO): at ledger.jsonl it is refused as one, and the run's own
  // lock replaced by one is left at the release, as another's
  const socket = (p) => assert.equal(spawnSync(process.execPath, ['-e', "require('net').createServer().listen(process.argv[1], () => process.exit(0))", p]).status, 0);
  const t8 = tmp();
  run(req({ taskId: 'r15-8' }), { traceDir: t8 });
  const ledger = join(t8, 'ledger.jsonl');
  const kept = readFileSync(ledger);
  FS.rmSync(ledger);
  socket(ledger);
  assert.throws(() => status('r15-8', { traceDir: t8, policyPath: POLICY_PATH }), { code: 4, message: `cannot read ledger.jsonl (not a regular file); refusing to read or append (${ledger})` });
  FS.rmSync(ledger);
  writeFileSync(ledger, kept);
  const own = join(t8, 'route.lock');
  let put = false;
  const meanwhile = (orig) => (p, ...rest) => { if (!put && String(p) === POLICY_PATH) { put = true; FS.rmSync(own); socket(own); } return orig(p, ...rest); };
  assert.match(withFs({ openSync: meanwhile }, () => status('r15-8', { traceDir: t8, policyPath: POLICY_PATH })).text, /^task: r15-8\n/);
  assert.ok(put && FS.lstatSync(own).isSocket(), 'left as it is');
});

// GPT review of #193, round 15 (R15-2): the append compared what it read of the file it opened only as far as the size
// fstat gave, so a line another run appended after that size was taken was not read, the comparison passed, and the line
// was appended after it. Trace b's ledger and decisions are links to trace a's (the fourth break test's H4): a dispatch on
// b runs as the dispatch on a begins to read the ledger it opened to append to, and records seq 2. Before, a then
// appended seq 2 again. The append now reads one byte past what the run read (round 16: R16-2), and takes no size
test('GPT review of #193, round 15 (R15-2): the append reads the file it opened past what the run read: a line appended after the run read it is seen, and nothing is appended after it', () => {
  const base = tmp();
  const a = join(base, 'a');
  const b = join(base, 'b');
  run(req({ taskId: 'r15-2' }), { traceDir: a });
  mkdirSync(b);
  symlinkSync(join(a, 'ledger.jsonl'), join(b, 'ledger.jsonl'));
  symlinkSync(join(a, 'decisions'), join(b, 'decisions'));
  let inner = null;
  const sized = onAppend(join(a, 'ledger.jsonl'), { readSync: (orig) => (fd, ...rest) => { if (inner === null) { inner = 'running'; inner = dispatch('r15-2', 'cc-opus-high', API(b, { lockWaitMs: 0 })); } return orig(fd, ...rest); } });
  assert.throws(() => withFs(sized, () => dispatch('r15-2', 'cc-opus-high', API(a))), { code: 4, message: STALE('ledger.jsonl') });
  assert.equal(inner?.seq, 2);
  assert.deepEqual(readLedger(a).map((x) => x.seq), [1, 2], 'one seq 2, and the ledger reads');
});

// GPT review of #193, round 15 (R15-3): a reader that read the trace as absent a second time did not look at the path after
// that pass. Status of a trace that does not exist: its first pass (as it loads its policy) sees the folder made, its try
// at the lock sees it removed again (ENOENT), so it reads it as absent once more, and during that pass something is put
// at the path. Before, the reader answered unknown task (exit 2)
test('GPT review of #193, round 15 (R15-3): a reader whose second absent pass ends with the trace path standing refuses, and reads it no third time', () => {
  for (const [what, second, message] of [
    ['a link that leads nowhere', (p) => symlinkSync(join(dirname(p), 'nowhere'), p), 'cannot lock the trace: its folder cannot be read (ENOENT); nothing is read or written'],
    ['a folder', (p) => FS.mkdirSync(p), 'cannot lock the trace: its path stood again after this run read it as absent a second time; nothing is read or written: run the command again']
  ]) {
    const trace = join(tmp(), 'later');
    let reads = 0;
    let removed = false;
    const policyRead = (orig) => (p, ...rest) => {
      if (String(p) === POLICY_PATH) {
        reads += 1;
        if (reads === 1) FS.mkdirSync(trace);
        if (reads === 2) second(trace);
      }
      return orig(p, ...rest);
    };
    const gone = (orig) => (p, flags, ...rest) => { if (!removed && basename(String(p)) === 'route.lock' && flags === 'wx') { removed = true; FS.rmdirSync(trace); } return orig(p, flags, ...rest); };
    assert.throws(() => withFs({ openSync: (orig) => policyRead(gone(orig)) }, () => status('r15-3', { traceDir: trace, policyPath: POLICY_PATH }), { lockToo: true }), { code: 4, message }, what);
    assert.ok(removed, what);
    assert.equal(reads, 2, `${what}: read no third time`);
  }
});

// GPT review of #193, round 16 (R16-1): the read closed its descriptor before the append opened the file, so the file
// read could be freed between them, and a file made at the path then could take its inode number (an ext4 folder gives a
// file made at once after an unlink the number just freed): an empty ledger removed after the read and made again, empty,
// was taken for the file read and appended to. A store a command read now stays open until the command ends
test('GPT review of #193, round 16 (R16-1): a store a command read stays open until it ends, so a file made at its path after the read cannot take its inode number, and is not appended to', { skip: process.platform !== 'linux' }, () => {
  let kept = null;
  for (const [name, record] of [
    ['ledger.jsonl', (t) => run(req({ taskId: 'r16-1' }), { traceDir: t })],
    ['usage.jsonl', (t) => route.recordUsage(READING, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: NOW })]
  ]) {
    const t = tmp();
    const path = join(t, name);
    writeFileSync(path, '');
    const ino = FS.statSync(path).ino;
    let open = null;
    // as the append makes its folder (after the read, before the open): the file read is removed; it is still open
    // (a descriptor on a file with no links), and an empty file is made at the path
    const remake = () => {
      FS.unlinkSync(path);
      open = FS.readdirSync('/proc/self/fd').some((n) => { try { const st = FS.fstatSync(Number(n)); return st.ino === ino && st.nlink === 0; } catch { return false; } });
      writeFileSync(path, '');
    };
    const tail = name === 'ledger.jsonl' ? '; decision file r16-1-1.json was removed again, so nothing is recorded' : '';
    assert.throws(() => withFs(atAppend(t, remake), () => record(t)), { code: 4, message: `${STALE(name)}${tail}` }, name);
    assert.equal(open, true, `${name}: the file read is open as the append opens the path`);
    assert.equal(readFileSync(path, 'utf8'), '', `${name}: the file made at the path is left as it is`);
    assert.ok(!existsSync(join(t, 'decisions', 'r16-1-1.json')));
    assert.ok(!existsSync(join(t, 'route.lock')));
  }
  // dispatch and outcome append to a ledger that holds lines: the same, with the bytes it held put in a file made again at
  // the path (GPT review of #193, round 17: each command that appends keeps the store it read, R17-2)
  for (const [what, record, tail] of [
    ['dispatch', (t) => dispatch('r16-3', 'cc-opus-high', API(t)), ''],
    ['outcome', (t) => recordOutcome(outcome({ 'task-id': 'r16-3', 'original-brief-fingerprint': kept.briefFingerprint }), { traceDir: t, policyPath: POLICY_PATH, now: NOW }), '; outcome r16-3-3.json was removed again, so nothing is recorded']
  ]) {
    const t = tmp();
    kept = run(req({ taskId: 'r16-3' }), { traceDir: t });
    if (what === 'outcome') dispatch('r16-3', 'cc-opus-high', API(t));
    const path = join(t, 'ledger.jsonl');
    const held = readFileSync(path);
    const ino = FS.statSync(path).ino;
    let open = null;
    const remake = () => {
      FS.unlinkSync(path);
      open = FS.readdirSync('/proc/self/fd').some((n) => { try { const st = FS.fstatSync(Number(n)); return st.ino === ino && st.nlink === 0; } catch { return false; } });
      writeFileSync(path, held);
    };
    assert.throws(() => withFs(atAppend(t, remake), () => record(t)), { code: 4, message: `${STALE('ledger.jsonl')}${tail}` }, what);
    assert.equal(open, true, `${what}: the ledger read is open as the append opens the path`);
    assert.ok(readFileSync(path).equals(held), `${what}: the file made at the path is left as it is`);
    assert.ok(!existsSync(join(t, 'route.lock')));
  }
  // the descriptors kept are closed when the command ends, a refused one included
  const fds = () => FS.readdirSync('/proc/self/fd').length;
  const t = tmp();
  run(req({ taskId: 'r16-2' }), { traceDir: t });
  const before = fds();
  dispatch('r16-2', 'cc-opus-high', API(t));
  assert.throws(() => dispatch('r16-2', 'cc-opus-high', API(t)), { code: 3 });
  status('r16-2', { traceDir: t, policyPath: POLICY_PATH });
  assert.equal(fds(), before, 'no descriptor left open');
});

// GPT review of #193, round 16 (R16-2): the append's read went on to the file's end, so a file another process kept
// writing to was read without end (its buffer doubling), and the command never reached its comparison. Every read now
// has a limit: the append's, one byte past what the run read; an undo's read-back, one byte past what the file held with
// the whole line; the read before the line is built, the size the file had when it was opened. Here the ledger is written
// to before each read (the read's own length, so no read would meet the end), for up to 20 reads
test('GPT review of #193, round 16 (R16-2): no read of the ledger goes on while another process keeps writing to it: the append refuses at once, an undo reads back no more than the file can hold, and a read takes the size the file had when opened', () => {
  const grow = (path, reads) => (orig) => (fd, buf, off, len, pos) => { reads.push(pos + len); if (reads.length <= 20) FS.appendFileSync(path, Buffer.alloc(len, 0x78)); return orig(fd, buf, off, len, pos); };
  // the append: an empty ledger, through decide
  const t = tmp();
  const ledger = join(t, 'ledger.jsonl');
  writeFileSync(ledger, '');
  const reads = [];
  assert.throws(() => withFs(onAppend(ledger, { readSync: grow(ledger, reads) }), () => run(req({ taskId: 'r16-3' }), { traceDir: t })), { code: 4, message: `${STALE('ledger.jsonl')}; decision file r16-3-1.json was removed again, so nothing is recorded` });
  assert.deepEqual(reads, [1], 'one read, to one byte past what the run read (nothing)');
  assert.ok(!existsSync(join(t, 'decisions', 'r16-3-1.json')));
  assert.ok(!existsSync(join(t, 'route.lock')));
  // an undo's read-back: dispatch's append writes half its line and fails, and the ledger is written to before each read
  const t2 = tmp();
  const l2 = join(t2, 'ledger.jsonl');
  run(req({ taskId: 'r16-4' }), { traceDir: t2 });
  const held = readFileSync(l2).length;
  let failed = false;
  const back = [];
  const halfway = (orig) => (fd, text) => { const line = String(text); orig(fd, line.slice(0, Math.floor(line.length / 2))); failed = true; throw fsError('ENOSPC'); };
  const growAfter = (orig) => { const g = grow(l2, back)(orig); return (...a) => (failed ? g(...a) : orig(...a)); };
  assert.throws(() => withFs(onAppend(l2, { appendFileSync: halfway, readSync: growAfter }), () => dispatch('r16-4', 'cc-opus-high', API(t2))), { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run' });
  assert.equal(back.length, 1, 'one read back');
  assert.ok(back[0] > held && back[0] < held + 1000, `to one byte past the ledger with the whole line (${back[0]})`);
  // the read before the line is built: status, with the ledger written to before each read
  const t3 = tmp();
  const l3 = join(t3, 'ledger.jsonl');
  run(req({ taskId: 'r16-5' }), { traceDir: t3 });
  const size = readFileSync(l3).length;
  const first = [];
  const st = withFs(onRead(l3, { readSync: grow(l3, first) }), () => status('r16-5', { traceDir: t3, policyPath: POLICY_PATH }));
  assert.match(st.text, /^task: r16-5\n/, 'answered from the ledger as it was when opened');
  assert.deepEqual(first, [size], 'one read, of the size the ledger had when opened');
});

// GPT review of #193, round 17 (R17-1): rate read the ledger and usage.jsonl, then read each again for its digest, with
// existsSync and readFileSync: a FIFO put at the path between the two reads blocked rate, which held the lock, and a line
// appended between them was in the digest but not in the statistics. The digests are now of the bytes the statistics were
// made from. The same class: decide's policy-sha256 was of a second read of the policy, and the policy, the decision
// files, a calibration run's observations and an outcome a reference names were read with readFileSync while the lock
// was held. Each case that could wait on a FIFO runs in a child, so one that never ends is killed and fails rather than
// hanging the suite
const digestOf = (bytes) => createHash('sha256').update(bytes).digest('hex');
function inChild(body) {
  return spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { createRequire, syncBuiltinESMExports } from 'node:module';
    import { execFileSync } from 'node:child_process';
    const FS = createRequire(import.meta.url)('node:fs');
    ${body}`], { encoding: 'utf8', timeout: 15000 });
}
test('GPT review of #193, round 17 (R17-1): rate\'s digests are of the bytes its statistics were made from: a FIFO put at the ledger after its read is not read, and a line appended after it is not in the digest', { skip: process.platform === 'win32' }, () => {
  // a FIFO put at the ledger as rate reads the decision files, after its read of the ledger and before the digest
  const trace = tmp();
  run(req({ taskId: 'r17-1' }), { traceDir: trace });
  const ledger = join(trace, 'ledger.jsonl');
  const held = readFileSync(ledger);
  const c = inChild(`
    const readdir = FS.readdirSync;
    let done = false;
    FS.readdirSync = (p, ...rest) => {
      if (!done && String(p) === ${JSON.stringify(join(trace, 'decisions'))}) { done = true; FS.renameSync(${JSON.stringify(ledger)}, ${JSON.stringify(`${ledger}.off`)}); execFileSync('mkfifo', [${JSON.stringify(ledger)}]); }
      return readdir(p, ...rest);
    };
    syncBuiltinESMExports();
    const r = await import(${JSON.stringify(ROUTE)});
    try { r.rate({ traceDir: ${JSON.stringify(trace)}, policyPath: ${JSON.stringify(POLICY_PATH)}, now: ${JSON.stringify(NOW)} }); console.log('rated', done); }
    catch (e) { console.log('refused', e.code, e.message); }`);
  assert.equal(c.signal, null, 'rate ends on its own');
  assert.equal(c.stdout, 'rated true\n', c.stderr);
  assert.equal(JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'))['ledger-sha256'], digestOf(held), 'the digest of the ledger read');
  assert.ok(FS.lstatSync(ledger).isFIFO(), 'the FIFO is left as it is');
  assert.ok(!existsSync(join(trace, 'route.lock')), 'the lock is released');
  // a line another run appended after rate's read (a decision for another task, as decide writes it): the digest is of
  // the ledger the statistics were made from, without it
  const t2 = tmp();
  run(req({ taskId: 'r17-2' }), { traceDir: t2 });
  const other = tmp();
  cpSync(t2, other, { recursive: true });
  run(req({ taskId: 'r17-3' }), { traceDir: other });
  const before = readFileSync(join(t2, 'ledger.jsonl'));
  const extra = readFileSync(join(other, 'ledger.jsonl')).subarray(before.length);
  assert.ok(extra.length > 0);
  let appended = false;
  const meanwhile = (orig) => (p, ...rest) => {
    if (!appended && String(p) === join(t2, 'decisions')) { appended = true; appendFileSync(join(t2, 'ledger.jsonl'), extra); }
    return orig(p, ...rest);
  };
  withFs({ readdirSync: meanwhile }, () => rate({ traceDir: t2, policyPath: POLICY_PATH, now: NOW }));
  assert.ok(appended);
  assert.equal(JSON.parse(readFileSync(join(t2, 'qualification-stats.json'), 'utf8'))['ledger-sha256'], digestOf(before), 'the digest of the ledger read');
  assert.equal(readLedger(t2).length, 2, 'the other line stands, for the next rate');
  // usage.jsonl: a reading appended after rate's read, as rate lists the trace for calibration runs
  const t3 = tmp();
  route.recordUsage(READING, { traceDir: t3, policyPath: USAGE_POLICY_PATH, now: NOW });
  const usage = readFileSync(join(t3, 'usage.jsonl'));
  const later = `${JSON.stringify({ ts: '2026-10-17T19:30:00Z', windows: { five_hour: { utilization: 0.3, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.06, 'resets-at': '2026-10-23T19:00:00Z' } } })}\n`;
  let added = false;
  const reading = (orig) => (p, ...rest) => {
    if (!added && String(p) === t3) { added = true; appendFileSync(join(t3, 'usage.jsonl'), later); }
    return orig(p, ...rest);
  };
  withFs({ readdirSync: reading }, () => rate({ traceDir: t3, policyPath: USAGE_POLICY_PATH, now: NOW }));
  assert.ok(added);
  assert.equal(JSON.parse(readFileSync(join(t3, 'qualification-stats.json'), 'utf8'))['usage-sha256'], digestOf(usage), 'the digest of usage.jsonl read');
  // decide: the policy's digest is of the bytes it was loaded from, not of the file as a second read finds it
  const t4 = tmp();
  const policy = policyWith(() => {});
  const loaded = readFileSync(policy);
  run(req({ taskId: 'r17-4' }), { traceDir: t4, policyPath: policy });
  let changed = false;
  const edit = (orig) => (p, ...rest) => {
    if (!changed && String(p) === join(t4, 'ledger.jsonl')) { changed = true; appendFileSync(policy, '\n'); }
    return orig(p, ...rest);
  };
  withFs({ openSync: edit }, () => run(req({ taskId: 'r17-5' }), { traceDir: t4, policyPath: policy }));
  assert.ok(changed);
  const bound = (id) => JSON.parse(readFileSync(join(t4, 'decisions', `${id}-1.json`), 'utf8')).bindings['policy-sha256'];
  assert.equal(bound('r17-4'), digestOf(loaded));
  assert.equal(bound('r17-5'), digestOf(loaded), 'the digest of the policy the decision was made under');
});

test('GPT review of #193, round 17 (the class of R17-1): no file read while the lock is held waits on a FIFO put at its path: a decision file, a dispatch\'s stored decision, a calibration run\'s observations, the policy and an outcome a reference names are refused as not regular files, and the lock is released', { skip: process.platform === 'win32' }, () => {
  const fifo = (p) => { rmSync(p, { force: true }); assert.equal(spawnSync('mkfifo', [p]).status, 0); };
  const call = (expr) => inChild(`
    const r = await import(${JSON.stringify(ROUTE)});
    try { ${expr}; console.log('answered'); }
    catch (e) { console.log('refused', e.code, e.message); }`);
  const ends = (c, what) => { assert.equal(c.signal, null, `${what}: ends on its own`); return c.stdout.trim(); };
  const opts = (trace, extra = '') => `{ traceDir: ${JSON.stringify(trace)}, policyPath: ${JSON.stringify(POLICY_PATH)}, now: ${JSON.stringify(NOW)}${extra} }`;
  // a decision file: rate (and decide and status, through the same read of the decision files)
  const t1 = tmp();
  run(req({ taskId: 'r17-6' }), { traceDir: t1 });
  fifo(join(t1, 'decisions', 'r17-6-1.json'));
  assert.equal(ends(call(`r.rate(${opts(t1)})`), 'rate'), 'refused 4 decision file r17-6-1.json cannot be read (not a regular file)');
  assert.ok(!existsSync(join(t1, 'route.lock')), 'the lock is released');
  // a dispatch's stored decision, which dispatch reads alone
  assert.equal(ends(call(`r.dispatch('r17-6', 'cc-opus-high', ${opts(t1, `, projectStop: ${CLEAR_JSON}`)})`), 'dispatch'), 'refused 4 decision file r17-6-1.json cannot be read (not a regular file)');
  assert.ok(!existsSync(join(t1, 'route.lock')), 'the lock is released');
  // a calibration run's observations
  const t2 = tmp();
  mkdirSync(join(t2, 'calibration-1'));
  fifo(join(t2, 'calibration-1', 'observations.json'));
  const obs = join(t2, 'calibration-1', 'observations.json');
  assert.equal(ends(call(`r.rate({ traceDir: ${JSON.stringify(t2)}, policyPath: ${JSON.stringify(HP2_OFF_PATH)}, now: ${JSON.stringify(NOW)} })`), 'rate'), `refused 4 calibration-1/observations.json is unreadable (not a regular file); refusing to rate (${obs})`);
  assert.ok(!existsSync(join(t2, 'route.lock')), 'the lock is released (GPT review of #193, round 18: R18-2)');
  // the policy
  const dir = archivedPath(tmp(), 'fifo.json');
  fifo(dir);
  assert.match(ends(call(`r.status('r17-6', { traceDir: ${JSON.stringify(t1)}, policyPath: ${JSON.stringify(dir)} })`), 'status'), /^refused 2 cannot read policy .*fifo\.json \(not a regular file\)$/);
  assert.ok(!existsSync(join(t1, 'route.lock')), 'the lock is released');
  // an outcome a typed reference names (E1), resolved while the policy is loaded, here by status, which holds the lock
  // (GPT review of #193, round 18: R18-2; loadPolicy alone took no lock)
  refStore();
  const named = join(REF_TRACE, 'outcomes', 'ref-q-3.json');
  fifo(named);
  try {
    const path = withLine('cc-opus-high', 'outcome: ref-q fix@T2 accepted 2026-10-18 (trace/outcomes/ref-q-3.json)');
    assert.match(ends(call(`r.status('r17-6', { traceDir: ${JSON.stringify(t1)}, policyPath: ${JSON.stringify(path)} })`), 'status'), /^refused 2 .*trace\/outcomes\/ref-q-3\.json cannot be read \(not a regular file\)/);
    assert.ok(!existsSync(join(t1, 'route.lock')), 'the lock is released');
  } finally {
    rmSync(named, { force: true });
  }
});

// GPT review of #193, round 17 (R17-2): every store a command read stayed open until it ended (R16-1), the stores a
// policy's typed references name too, so a policy citing many stores held a descriptor for each, and under a low limit
// of open files a valid policy was refused (EMFILE). Only a store the command appends to is kept open now
test('GPT review of #193, round 17 (R17-2): a store read for anything but an append is closed at once: a policy citing six stores holds no more descriptors than one citing one', { skip: process.platform !== 'linux' }, () => {
  refStore();
  const lines = [];
  for (let i = 1; i <= 6; i += 1) {
    cpSync(REF_TRACE, join(REF_STORE, `r17-${i}`), { recursive: true });
    lines.push(`outcome: ref-t2 fix@T2 accepted 2026-10-18 (r17-${i}/outcomes/ref-t2-3.json)`);
  }
  const open = (policyPath) => {
    // the descriptors open as status reads the trace's own ledger, after the policy and its stores were read
    let count = null;
    const look = (orig) => (p, ...rest) => {
      if (count === null && String(p) === join(REF_TRACE, 'ledger.jsonl')) count = readdirSync('/proc/self/fd').length;
      return orig(p, ...rest);
    };
    assert.match(withFs({ openSync: look }, () => status('ref-t2', { traceDir: REF_TRACE, policyPath })).text, /^task: ref-t2\n/);
    assert.notEqual(count, null);
    return count;
  };
  const one = open(refPolicy((p) => { profileOf(p, 'cc-opus-high').evidence.push(lines[0]); }));
  const six = open(refPolicy((p) => { profileOf(p, 'cc-opus-high').evidence.push(...lines); }));
  assert.equal(six, one, 'no descriptor held for a store read for the policy');
});

// GPT review of #193, round 18 (R18-1): the append opened the file it read for writing without O_NONBLOCK. On Linux, an
// open for writing waits while another process holds a read lease on the file (fcntl F_SETLEASE), up to
// /proc/sys/fs/lease-break-time (45 s by default), and the trace stayed locked meanwhile. Opened without blocking, the
// open fails at once (EAGAIN): the command refuses (exit 4), the file it wrote first is removed again, the store is left
// as it is, and the lock is released. A write lease at the read, the same class, is refused the same way: that read
// was already opened without blocking. Each case runs in a child, so one that waits is killed and fails rather than
// hanging the suite; python3 holds the lease, ignoring the signal a lease break sends it
const LEASE = `import fcntl, os, signal, sys, time
signal.signal(signal.SIGIO, signal.SIG_IGN)
path, kind, ready = sys.argv[1:4]
fd = os.open(path, os.O_RDONLY if kind == 'read' else os.O_RDWR)
fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK if kind == 'read' else fcntl.F_WRLCK)
open(ready, 'w').close()
time.sleep(60)`;
async function leased(path, kind, fn) {
  const ready = join(tmp(), 'ready');
  const holder = spawn('python3', ['-I', '-c', LEASE, path, kind, ready], { stdio: 'ignore' });
  // 'exit' is emitted once Node has reaped the holder, so its descriptors are closed and the lease that goes with them is
  // gone; 'error' only names a holder that never started. Both are listened for at once, so neither is missed
  const exited = new Promise((resolve) => {
    holder.once('exit', () => resolve('exited'));
    holder.once('error', (e) => resolve(`error ${e.code}`));
  });
  try {
    const until = Date.now() + 10000;
    while (!existsSync(ready)) {
      assert.ok(Date.now() < until, `python3 holds a ${kind} lease on ${basename(path)} (CONTRIBUTING.md)`);
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
    }
    return fn();
  } finally {
    // what follows waits for the holder's own exit, so it does not meet the lease. That observes the child itself: a
    // pid looked up in /proc may name another process, or none, where /proc belongs to another pid namespace (GPT
    // review of #193, round 19: R19-1)
    if (holder.pid !== undefined) {
      holder.kill('SIGKILL');
      let timer;
      const end = await Promise.race([exited, new Promise((resolve) => { timer = setTimeout(resolve, 5000, 'still running after 5 s'); })]);
      clearTimeout(timer);
      assert.equal(end, 'exited', 'the lease holder has exited');
    }
  }
}
test('GPT review of #193, round 18 (R18-1): an append does not wait on a lease another process holds on the file: decide, dispatch, outcome and a usage reading refuse at once, remove what they wrote first and release the lock', { skip: process.platform !== 'linux' }, async () => {
  const call = (expr) => inChild(`
    const r = await import(${JSON.stringify(ROUTE)});
    try { ${expr}; console.log('answered'); }
    catch (e) { console.log('refused', e.code, e.message); }`);
  const refuses = async (path, kind, expr, want, what) => {
    const held = readFileSync(path);
    const c = await leased(path, kind, () => call(expr));
    assert.equal(c.signal, null, `${what}: ends on its own (${c.stderr})`);
    assert.equal(c.stdout.trim(), want, what);
    assert.ok(readFileSync(path).equals(held), `${what}: ${basename(path)} is left as it is`);
    assert.ok(!existsSync(join(dirname(path), 'route.lock')), `${what}: the lock is released`);
  };
  const opts = (t, more = '') => `{ traceDir: ${JSON.stringify(t)}, policyPath: ${JSON.stringify(POLICY_PATH)}, now: ${JSON.stringify(NOW)}${more} }`;
  // decide, on a ledger that holds lines: the decision file it wrote is removed again
  const t = tmp();
  const kept = run(req({ taskId: 'r18-1' }), { traceDir: t });
  const ledger = join(t, 'ledger.jsonl');
  await refuses(ledger, 'read', `r.decide(${JSON.stringify(req({ taskId: 'r18-2' }))}, ${opts(t)})`, 'refused 4 cannot append to ledger.jsonl (EAGAIN); decision file r18-2-1.json was removed again, so nothing is recorded', 'decide');
  assert.ok(!existsSync(join(t, 'decisions', 'r18-2-1.json')));
  // dispatch, which writes nothing else
  await refuses(ledger, 'read', `r.dispatch('r18-1', 'cc-opus-high', ${opts(t, `, projectStop: ${CLEAR_JSON}`)})`, 'refused 4 cannot append to ledger.jsonl (EAGAIN)', 'dispatch');
  // outcome: the Outcome file it wrote is removed again
  dispatch('r18-1', 'cc-opus-high', API(t));
  const o = outcome({ 'task-id': 'r18-1', 'original-brief-fingerprint': kept.briefFingerprint });
  await refuses(ledger, 'read', `r.recordOutcome(${JSON.stringify(o)}, ${opts(t)})`, 'refused 4 cannot append to ledger.jsonl (EAGAIN); outcome r18-1-3.json was removed again, so nothing is recorded', 'outcome');
  assert.ok(!existsSync(join(t, 'outcomes', 'r18-1-3.json')));
  // a usage reading, on usage.jsonl
  const u = tmp();
  route.recordUsage(READING, { traceDir: u, policyPath: USAGE_POLICY_PATH, now: NOW });
  await refuses(join(u, 'usage.jsonl'), 'read', `r.recordUsage(${JSON.stringify(READING)}, { traceDir: ${JSON.stringify(u)}, policyPath: ${JSON.stringify(USAGE_POLICY_PATH)}, now: '2026-10-17T19:05:00Z' })`, 'refused 4 cannot append to usage.jsonl (EAGAIN)', 'usage');
  // the class: a write lease on the ledger as it is read, which was already opened without blocking
  await refuses(ledger, 'write', `r.decide(${JSON.stringify(req({ taskId: 'r18-3' }))}, ${opts(t)})`, `refused 4 cannot read ledger.jsonl (EAGAIN); refusing to read or append (${ledger})`, 'a write lease at the read');
  assert.ok(!existsSync(join(t, 'decisions', 'r18-3-1.json')));
});

// fifth break test of #193 (at 73afc6c), H2, reproduced there: after a failed append, the decision or Outcome file was
// removed by its path whatever stood there, so a file another process put at the path was removed, and one already gone
// was named as one that stands, for the lead to remove
test('fifth break test of #193 (H2): after a failed append the decision or Outcome file is removed only while its path names the file this run wrote: one another process put there is left, and one it removed is said to be gone', () => {
  // the append refuses: the ledger was replaced meanwhile (the same bytes, another file), so nothing was appended
  const replaced = (ledger) => { FS.writeFileSync(`${ledger}.new`, FS.readFileSync(ledger)); FS.renameSync(`${ledger}.new`, ledger); };
  const refusal = 'cannot append to ledger.jsonl: when the append was to be made, it was not what this run read (another process created, changed or replaced it meanwhile), so nothing was appended, and it was left as it is: check it, then run the command again';
  const t = tmp();
  const kept = run(req({ taskId: 'b5-0' }), { traceDir: t });
  const ledger = join(t, 'ledger.jsonl');
  const held = readFileSync(ledger);
  const file = join(t, 'decisions', 'b5-1-1.json');
  // decide: another process puts its own file at the decision file's path, which is left as it is
  assert.throws(() => withFs(atAppend(t, () => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); replaced(ledger); }), () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: `${refusal}; the entry at the path of decision file b5-1-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded` });
  assert.equal(readFileSync(file, 'utf8'), 'theirs');
  FS.rmSync(file);
  // another process removes it: it is gone, not a file that stands, and no removal is tried (GPT review of #193, round
  // 20: R20-3; it was tried, and its ENOENT read as gone)
  const removals = (want, count) => ({ unlinkSync: (orig) => (p, ...rest) => { if (String(p) === want) count.n += 1; return orig(p, ...rest); } });
  const tried = { n: 0 };
  assert.throws(() => withFs({ ...atAppend(t, () => { FS.rmSync(file); replaced(ledger); }), ...removals(file, tried) }, () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: `${refusal}; decision file b5-1-1.json is gone (another process removed it meanwhile), so nothing is recorded` });
  assert.equal(tried.n, 0, 'no removal tried');
  // the ledger replaced alone: the file this run wrote is removed again, as before
  assert.throws(() => withFs(atAppend(t, () => replaced(ledger)), () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: `${refusal}; decision file b5-1-1.json was removed again, so nothing is recorded` });
  assert.ok(!existsSync(file));
  // removed between that check and the removal: gone, as well
  let armed = false;
  const between = { ...atAppend(t, () => { replaced(ledger); armed = true; }), lstatSync: (orig) => (p, ...rest) => { const st = orig(p, ...rest); if (armed && String(p) === file) { armed = false; FS.rmSync(file); } return st; } };
  assert.throws(() => withFs(between, () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: `${refusal}; decision file b5-1-1.json is gone (another process removed it meanwhile), so nothing is recorded` });
  // replaced, or removed, as it is written (before the descriptor that holds it is opened): one put there is left as it
  // is, one removed is gone, and nothing is appended
  const onHold = (want, act) => ({ openSync: (orig) => { let done = false; return (p, flags, ...rest) => { if (!done && String(p) === want && flags === READ_ONLY) { done = true; act(); } return orig(p, flags, ...rest); }; } });
  assert.throws(() => withFs(onHold(file, () => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); }), () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: 'cannot write decision file b5-1-1.json: another process replaced it as it was written, so it is left as it is and nothing is recorded' });
  assert.equal(readFileSync(file, 'utf8'), 'theirs');
  FS.rmSync(file);
  assert.throws(() => withFs(onHold(file, () => FS.rmSync(file)), () => run(req({ taskId: 'b5-1' }), { traceDir: t })),
    { code: 4, message: 'cannot write decision file b5-1-1.json (ENOENT); it is gone (another process removed it meanwhile), so nothing is recorded' });
  assert.ok(readFileSync(ledger).equals(held), 'nothing was appended');
  assert.ok(!existsSync(join(t, 'route.lock')), 'the lock is released');
  // after each case below, nothing was appended and the lock is released (GPT review of #193, round 20: R20-4)
  const unchangedIn = (trace, bytes, what) => {
    assert.ok(readFileSync(join(trace, 'ledger.jsonl')).equals(bytes), `${what}: nothing was appended`);
    assert.ok(!existsSync(join(trace, 'route.lock')), `${what}: the lock is released`);
  };
  // its folder replaced by a file: it is gone too
  const v = tmp();
  run(req({ taskId: 'b5-0' }), { traceDir: v });
  const folder = join(v, 'decisions');
  const vheld = readFileSync(join(v, 'ledger.jsonl'));
  const vtried = { n: 0 };
  assert.throws(() => withFs({ ...atAppend(v, () => { FS.rmSync(folder, { recursive: true }); FS.writeFileSync(folder, 'theirs'); replaced(join(v, 'ledger.jsonl')); }), ...removals(join(folder, 'b5-1-1.json'), vtried) }, () => run(req({ taskId: 'b5-1' }), { traceDir: v })),
    { code: 4, message: `${refusal}; decision file b5-1-1.json is gone (another process removed it meanwhile), so nothing is recorded` });
  assert.equal(readFileSync(folder, 'utf8'), 'theirs');
  assert.equal(vtried.n, 0, 'no removal tried');
  unchangedIn(v, vheld, 'its folder replaced at the append');
  // and as it is written
  const w = tmp();
  run(req({ taskId: 'b5-0' }), { traceDir: w });
  const wfolder = join(w, 'decisions');
  const wheld = readFileSync(join(w, 'ledger.jsonl'));
  assert.throws(() => withFs(onHold(join(wfolder, 'b5-1-1.json'), () => { FS.rmSync(wfolder, { recursive: true }); FS.writeFileSync(wfolder, 'theirs'); }), () => run(req({ taskId: 'b5-1' }), { traceDir: w })),
    { code: 4, message: 'cannot write decision file b5-1-1.json (ENOTDIR); it is gone (another process removed it meanwhile), so nothing is recorded' });
  assert.equal(readFileSync(wfolder, 'utf8'), 'theirs');
  unchangedIn(w, wheld, 'its folder replaced as it is written');
  // outcome: the same for an Outcome file
  dispatch('b5-0', 'cc-opus-high', API(t));
  const o = outcome({ 'task-id': 'b5-0', 'original-brief-fingerprint': kept.briefFingerprint });
  const ofile = join(t, 'outcomes', 'b5-0-3.json');
  const theld = readFileSync(ledger);
  assert.throws(() => withFs(atAppend(t, () => { FS.rmSync(ofile); FS.writeFileSync(ofile, 'theirs'); replaced(ledger); }), () => recordOutcome(o, { traceDir: t, policyPath: POLICY_PATH, now: NOW })),
    { code: 4, message: `${refusal}; the entry at the path of outcome b5-0-3.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded` });
  assert.equal(readFileSync(ofile, 'utf8'), 'theirs');
  unchangedIn(t, theld, 'the Outcome file replaced');
});
// fifth break test of #193 (at 73afc6c), H3, reproduced there: at the release, a folder or a file that does not parse at
// route.lock was named as this run's lock that could not be removed (exit 4), and the lead told to remove it, though it
// is not this run's: it may be another run's lock, created and not yet written
test('fifth break test of #193 (H3): at the release, a folder or a file that does not parse at route.lock is not this run\'s lock, and is left', () => {
  // the run's own lock replaced, as it reads, by a folder, an empty file or a file that does not parse: the command
  // answers, and what stands at route.lock is left, as a FIFO or a socket is (GPT review of #193, round 15)
  for (const [what, put, left] of [
    ['a folder', (p) => FS.mkdirSync(p), (p) => FS.lstatSync(p).isDirectory()],
    ['an empty file', (p) => FS.writeFileSync(p, ''), (p) => readFileSync(p, 'utf8') === ''],
    ['a file that does not parse', (p) => FS.writeFileSync(p, '{"pid":'), (p) => readFileSync(p, 'utf8') === '{"pid":']
  ]) {
    const u = tmp();
    run(req({ taskId: 'b5-3' }), { traceDir: u });
    const lock = join(u, 'route.lock');
    const answer = withFs(afterRead(join(u, 'ledger.jsonl'), () => { FS.rmSync(lock); put(lock); }), () => status('b5-3', { traceDir: u, policyPath: POLICY_PATH }));
    assert.ok(answer, `${what}: the command answers`);
    assert.ok(left(lock), `${what}: left as it is`);
  }
});

// GPT review of #193, round 20 (R20-1), reproduced at f20ddba: a file this run created was removed after a failure by
// its path whatever stood there once the check that it was this run's could not be made (the open of the descriptor
// that holds it failed: a link put at the path that leads nowhere, or no permission), and so was one put there as its
// write failed; qualification-stats.json's copy was renamed over the stats, or removed after a failed rename, whatever
// stood at its path. The path's own entry is now compared with the descriptor the file was written through, while it
// is open, and only that file is removed or renamed
test('GPT review of #193, round 20 (R20-1): after a failure a file this run created is removed only while its path names it, looked at while its descriptor is open: a replacement that cannot be opened, or one put there as the write fails, is left, and qualification-stats.json\'s copy is renamed or removed only while its path names it', () => {
  const t = tmp();
  run(req({ taskId: 'b20-0' }), { traceDir: t });
  const ledger = join(t, 'ledger.jsonl');
  const lock = join(t, 'route.lock');
  const file = join(t, 'decisions', 'b20-1-1.json');
  const theirs = (p) => { FS.rmSync(p); FS.writeFileSync(p, 'theirs'); };
  const replacedBy = `the entry at the path of decision file b20-1-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded`;
  // the hold's open: the first read-only open of the decision file
  const onHold = (act) => ({ openSync: (orig) => { let done = false; return (p, flags, ...rest) => { if (!done && String(p) === file && flags === READ_ONLY) { done = true; act(); } return orig(p, flags, ...rest); }; } });
  const onWrite = (hooks) => onFds(file, (flags) => flags === 'wx', hooks);
  const standsAt = (p) => { try { FS.lstatSync(p); return true; } catch { return false; } };
  for (const [what, fs, message, left] of [
    ['a link that leads nowhere, put at the path as the file is held', onHold(() => { FS.rmSync(file); FS.symlinkSync(join(t, 'nowhere'), file); }),
      `cannot write decision file b20-1-1.json (ENOENT); ${replacedBy}`, () => FS.lstatSync(file).isSymbolicLink()],
    ['a link to itself', onHold(() => { FS.rmSync(file); FS.symlinkSync(file, file); }),
      `cannot write decision file b20-1-1.json (ELOOP); ${replacedBy}`, () => FS.lstatSync(file).isSymbolicLink()],
    ['a file the hold cannot open (EACCES)', { openSync: (orig) => { let done = false; return (p, flags, ...rest) => { if (!done && String(p) === file && flags === READ_ONLY) { done = true; theirs(file); throw fsError('EACCES'); } return orig(p, flags, ...rest); }; } },
      `cannot write decision file b20-1-1.json (EACCES); ${replacedBy}`, () => readFileSync(file, 'utf8') === 'theirs'],
    ['a file put there as the write fails', onWrite({ writeFileSync: () => () => { theirs(file); throw fsError('ENOSPC'); } }),
      `cannot write decision file b20-1-1.json (ENOSPC); ${replacedBy}`, () => readFileSync(file, 'utf8') === 'theirs'],
    ['the path that cannot be checked as the write fails', { ...onWrite({ writeFileSync: () => () => { throw fsError('ENOSPC'); } }), lstatSync: (orig) => (p, ...rest) => { if (String(p) === file) throw fsError('EIO'); return orig(p, ...rest); } },
      'cannot write decision file b20-1-1.json (ENOSPC); whether decision file b20-1-1.json is still the file this run created could not be checked (EIO), so it is left as it is and nothing is recorded: check it before the next run', () => existsSync(file)],
    // the file this run wrote, still at its path, whose hold cannot be opened: removed, as a failed write's file is
    ['the hold\'s open that fails on the file this run wrote', { openSync: (orig) => { let done = false; return (p, flags, ...rest) => { if (!done && String(p) === file && flags === READ_ONLY) { done = true; throw fsError('EMFILE'); } return orig(p, flags, ...rest); }; } },
      'cannot write decision file b20-1-1.json (EMFILE); the part written was removed again, so nothing is recorded', () => !standsAt(file)]
  ]) {
    const before = readFileSync(ledger);
    assert.throws(() => withFs(fs, () => run(req({ taskId: 'b20-1' }), { traceDir: t })), { code: 4, message }, what);
    assert.ok(left(), `${what}: what stands at the path`);
    assert.ok(readFileSync(ledger).equals(before), `${what}: nothing appended`);
    assert.ok(!existsSync(lock), `${what}: the lock is released`);
    FS.rmSync(file, { force: true });
  }
  // qualification-stats.json's copy, written beside it and renamed over it: one put at the copy's path as it was written,
  // before the rename or as the rename failed, is left, and the stats are as they were (before, it was renamed over them,
  // or removed). A copy this run wrote whose close fails is removed, as before
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const statsPath = join(t, 'qualification-stats.json');
  const stats = readFileSync(statsPath);
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const copy = join(t, tmpName);
  const onCopy = (hooks) => onFds(copy, (flags) => flags === 'wx', hooks);
  const thenTheirs = (orig) => (fd, ...rest) => { orig(fd, ...rest); theirs(copy); };
  // the look before the rename is the second look at the copy's own entry (the first is the write's, before its close)
  const atLook = (n, act) => ({ lstatSync: (orig) => { let seen = 0; return (p, ...rest) => { if (String(p) === copy && ++seen === n) act(); return orig(p, ...rest); }; } });
  for (const [what, fs, message, left] of [
    ['the write that fails', onCopy({ writeFileSync: (orig) => (fd, ...rest) => { thenTheirs(orig)(fd, ...rest); throw fsError('ENOSPC'); } }),
      `cannot write ${tmpName} (ENOSPC); the entry at the path of ${tmpName} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and qualification-stats.json was not replaced by this run: check them before the next run`, true],
    ['the write', onCopy({ writeFileSync: thenTheirs }),
      `cannot write ${tmpName}: another process replaced it as it was written, so it is left as it is and qualification-stats.json was not replaced by this run: check them before the next run`, true],
    ['before the rename', atLook(2, () => theirs(copy)),
      `cannot replace qualification-stats.json: the entry at the path of ${tmpName} was not the copy this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is, and qualification-stats.json was not replaced by this run: check them before the next run`, true],
    ['the rename that fails', { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) { theirs(copy); throw fsError('EXDEV'); } return orig(from, ...rest); } },
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and the entry at the path of ${tmpName} was not the copy this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is: check them before the next run`, true],
    ['removed before the rename', atLook(2, () => FS.rmSync(copy)),
      `cannot replace qualification-stats.json: ${tmpName} is gone (another process removed it meanwhile), and qualification-stats.json was not replaced by this run: check them before the next run`, false],
    ['the close that fails on the copy this run wrote', onCopy({ closeSync: (orig) => (fd) => { orig(fd); throw fsError('EIO'); } }),
      `cannot write ${tmpName} (EIO); the part written was removed again, so qualification-stats.json was not replaced by this run`, false]
  ]) {
    assert.throws(() => withFs(fs, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    if (left) assert.equal(readFileSync(copy, 'utf8'), 'theirs', `${what}: left`);
    else assert.ok(!standsAt(copy), `${what}: no copy stands`);
    assert.ok(readFileSync(statsPath).equals(stats), `${what}: the stats are as they were`);
    assert.ok(!existsSync(lock), `${what}: the lock is released`);
    FS.rmSync(copy, { force: true });
  }
});
// GPT review of #193, round 20 (R20-2), reproduced at f20ddba: the release removed the lock only when the owner id read
// from it was this run's, so this run's own lock, truncated or rewritten in place while it ran, was left (exit 0), and
// every later run refused. The lock's descriptor is now kept from its create to the release, and the release removes the
// file it holds while the path names it, whatever it holds. A lock this run created and does not keep (its write failed,
// or it was taken after the wait was over) was removed by its path too, whatever stood there (R20-1's class)
test('GPT review of #193, round 20 (R20-2): the release removes the file this run created as its lock, whatever it holds by then; what another process put at the path is left, at the release and when the lock is not kept', () => {
  const t = tmp();
  run(req({ taskId: 'b20-3' }), { traceDir: t });
  const lock = join(t, 'route.lock');
  const other = `${JSON.stringify({ pid: 999998, command: 'dispatch', since: NOW, owner: 'theirs' })}\n`;
  for (const [what, act] of [
    ['truncated in place', () => FS.truncateSync(lock, 0)],
    ['rewritten in place with a part of a lock', () => FS.writeFileSync(lock, '{"pid":')],
    ["rewritten in place with another run's lock", () => FS.writeFileSync(lock, other)]
  ]) {
    // in place: the file the run created stays at the path (the same inode)
    const inPlace = () => { const ino = FS.statSync(lock, { bigint: true }).ino; act(); assert.equal(FS.statSync(lock, { bigint: true }).ino, ino); };
    const answer = withFs(afterRead(join(t, 'ledger.jsonl'), inPlace), () => status('b20-3', { traceDir: t, policyPath: POLICY_PATH }));
    assert.ok(answer, `${what}: the command answers`);
    assert.ok(!existsSync(lock), `${what}: the lock is released`);
  }
  // the lock's own entry cannot be looked at: it is named, and left
  const unseen = (orig) => (p, ...rest) => { if (String(p) === lock) throw fsError('EIO'); return orig(p, ...rest); };
  assert.throws(() => withFs({ lstatSync: unseen }, () => status('b20-3', { traceDir: t, policyPath: POLICY_PATH }), { lockToo: true }),
    { code: 4, message: 'the command finished, but route.lock could not be checked (EIO): remove it only if no run is in progress' });
  assert.ok(existsSync(lock), 'left');
  FS.rmSync(lock);
  // a lock this run created and does not keep is removed the same way (R20-1's class): one another run put at
  // route.lock as this run's write of it failed is left
  const firstWrite = (orig) => { let done = false; return (...args) => { if (!done) { done = true; FS.rmSync(lock); FS.writeFileSync(lock, other); throw fsError('ENOSPC'); } return orig(...args); }; };
  assert.throws(() => withFs({ writeFileSync: firstWrite }, () => run(req({ taskId: 'b20-4' }), { traceDir: t }), { lockToo: true }), { code: 4, message: 'cannot lock the trace: route.lock (ENOSPC); nothing is read or written' });
  assert.equal(readFileSync(lock, 'utf8'), other, "another run's lock is left");
  FS.rmSync(lock);
  // and one put there as this run took the lock after its wait was over
  let tries = 0;
  const late = (orig) => (p, ...rest) => {
    if (basename(String(p)) === 'route.lock' && rest[0] === 'wx') {
      tries += 1;
      if (tries === 1) throw fsError('EEXIST');
      const fd = orig(p, ...rest);
      clockPass(30);
      FS.rmSync(lock);
      FS.writeFileSync(lock, other);
      return fd;
    }
    return orig(p, ...rest);
  };
  assert.throws(() => onClock(() => withFs({ openSync: late }, () => status('b20-3', { traceDir: t, policyPath: POLICY_PATH, lockWaitMs: 30 }), { lockToo: true })), { code: 4, message: LOCK_LATE });
  assert.equal(tries, 2, 'the try after the first pause took the lock, and its wait was over by then');
  assert.equal(readFileSync(lock, 'utf8'), other, "another run's lock is left");
  FS.rmSync(lock);
});
// GPT review of #193, round 21 (R21-1), reproduced at 547e995: a file written whole was looked at before the descriptor
// it was written through was closed (round 20), and on success that look was not read. A decision or Outcome file
// another process removed or replaced after its write, or whose path could not be looked at, was recorded all the same:
// the ledger line stood with no file, or with another's, and the next dispatch refused. The look now decides on success
// too: the file is recorded only while its path's own entry is the file this run wrote
test('GPT review of #193, round 21 (R21-1): a decision or Outcome file, or qualification-stats.json\'s copy, written whole is kept only while its path names it: one removed, replaced or not looked at after its write is not recorded, the lock is released and no descriptor is left open', () => {
  const t = tmp();
  const kept = run(req({ taskId: 'b21-0' }), { traceDir: t });
  const ledger = join(t, 'ledger.jsonl');
  const lock = join(t, 'route.lock');
  const fds = openFds;
  const standsAt = (p) => { try { FS.lstatSync(p); return true; } catch { return false; } };
  // the write's look at the path's own entry, after the write and the hold: the first lstat of the file. act runs
  // there, and an error it returns is that lstat's
  const atLook = (want, act) => ({ lstatSync: (orig) => { let seen = 0; return (p, ...rest) => { if (String(p) === want && ++seen === 1) { const e = act(); if (e instanceof Error) throw e; } return orig(p, ...rest); }; } });
  // a file not looked at is left as it is: its bytes, read at the look, are what stands after the refusal (GPT review of
  // #193, round 22: R22-1; before, the case checked only that a file stood there, so one cut or rewritten after the look
  // passed)
  // ask: the check each message asks for. A decision or Outcome file asks for itself where it may stand elsewhere;
  // qualification-stats.json's copy asks for the copy and the stats, as it may stand at their path (GPT review of #193,
  // round 27: R27-1)
  const KEPT = { unsure: ': check it before the next run', replaced: '', gone: '' };
  const cases = (file, name, unchanged, ask) => {
    let written = null;
    return [
      ['removed', () => FS.rmSync(file), `cannot write ${name}; it is gone (another process removed it meanwhile), so ${unchanged}${ask.gone}`, () => !standsAt(file)],
      ['replaced', () => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); }, `cannot write ${name}; the entry at the path of ${name} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and ${unchanged}${ask.replaced}`, () => readFileSync(file, 'utf8') === 'theirs'],
      ['not looked at', () => { written = readFileSync(file); return fsError('EIO'); }, `cannot write ${name}; whether ${name} is still the file this run created could not be checked (EIO), so it is left as it is and ${unchanged}${ask.unsure}`, () => standsAt(file) && written.length > 0 && readFileSync(file).equals(written)]
    ];
  };
  const check = (call, file, name, unchanged, record, ask = KEPT) => {
    for (const [what, act, message, left] of cases(file, name, unchanged, ask)) {
      const bytes = readFileSync(record);
      const open = fds();
      let acted = false;
      assert.throws(() => withFs(atLook(file, () => { acted = true; return act(); }), call), { code: 4, message }, `${name}, ${what}`);
      assert.ok(acted, `${name}, ${what}: the look was reached`);
      assert.ok(left(), `${name}, ${what}: what stands at the path`);
      assert.ok(readFileSync(record).equals(bytes), `${name}, ${what}: nothing recorded`);
      assert.ok(!existsSync(lock), `${name}, ${what}: the lock is released`);
      assert.equal(fds(), open, `${name}, ${what}: no descriptor left open`);
      FS.rmSync(file, { force: true });
    }
  };
  const decision = () => run(req({ taskId: 'b21-1' }), { traceDir: t });
  check(decision, join(t, 'decisions', 'b21-1-1.json'), 'decision file b21-1-1.json', 'nothing is recorded', ledger);
  dispatch('b21-0', 'cc-opus-high', API(t));
  const o = outcome({ 'task-id': 'b21-0', 'original-brief-fingerprint': kept.briefFingerprint });
  const record = () => recordOutcome(o, { traceDir: t, policyPath: POLICY_PATH, now: NOW });
  check(record, join(t, 'outcomes', 'b21-0-3.json'), 'outcome b21-0-3.json', 'nothing is recorded', ledger);
  // qualification-stats.json's copy: refused by the write's look now (before, by the look before the rename), the stats
  // as they were
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  check(() => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW }), join(t, tmpName), tmpName, 'qualification-stats.json was not replaced by this run', join(t, 'qualification-stats.json'),
    { unsure: ': check them before the next run', replaced: ': check them before the next run', gone: ': check qualification-stats.json before the next run' });
  // the control: with nothing done at the look, each is recorded
  decision();
  assert.deepEqual(readLedger(t).filter((r) => r['task-id'] === 'b21-1').map((r) => `${r.seq} ${r.kind}`), ['1 decision']);
  assert.equal(record().seq, 3);
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  assert.ok(!existsSync(join(t, tmpName)) && !existsSync(lock));
});
// GPT review of #193, round 21 (R21-2): onClock replaced Atomics.wait before it defined its clock, outside its
// try/finally, so a clock that could not be defined left Atomics.wait replaced for every later test
test('GPT review of #193, round 21 (R21-2): onClock leaves Atomics.wait and performance.now as they were when its clock cannot be put in place', () => {
  const wait = Atomics.wait;
  const now = performance.now;
  const define = Object.defineProperty;
  let ran = false;
  Object.defineProperty = (o, k, d) => { if (o === performance && k === 'now') throw new TypeError('Cannot redefine property: now'); return define(o, k, d); };
  try {
    assert.throws(() => onClock(() => { ran = true; }), { name: 'TypeError', message: 'Cannot redefine property: now' });
  } finally {
    Object.defineProperty = define;
  }
  const leaked = Atomics.wait !== wait;
  Atomics.wait = wait;
  assert.ok(!leaked, 'Atomics.wait is the original');
  assert.equal(performance.now, now, 'performance.now is the original');
  assert.ok(!Object.prototype.hasOwnProperty.call(performance, 'now'));
  assert.equal(ran, false);
});
// sixth break test of #193 (at 7895a9f), H2, reproduced there: after an append that was not restored (the ledger
// replaced, not restored, read back as uncertain, or holding the whole line), the decision or Outcome file was said to be
// kept without being looked at: one another process removed was called kept, and one it put at the path was named for
// the lead to remove. A restored append whose look could not be made named the file for removal too. The file is now
// looked at through the descriptor held from its write whatever the append left
test('sixth break test of #193 (H2): after any failed append the decision or Outcome file is looked at before the message speaks of it: one another process removed is gone, one it put at the path is left and not named for removal, one that cannot be looked at is left, to be checked', () => {
  const notOurs = (name) => `the entry at the path of ${name} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is`;
  const gone = 'is gone (another process removed it meanwhile)';
  const unchecked = (name) => `whether ${name} is still the file this run wrote could not be checked (EIO), so it is left as it is`;
  // the second lstat of the file is the look after the append (the first is the write's own). Its bytes are read there,
  // so a file not looked at is required unchanged after the refusal, not just standing; every case also requires the lock
  // released and no descriptor left open (seventh break test of #193: R23-1; before, a regression that cut the file
  // before refusing, kept the lock or touched the ledger in the restored and Outcome cases passed this test)
  let looked = null;
  const secondLook = (file) => ({ lstatSync: (orig) => { let seen = 0; return (p, ...rest) => { if (String(p) === file && ++seen === 2) { looked = readFileSync(file); throw fsError('EIO'); } return orig(p, ...rest); }; } });
  const unchanged = (file) => existsSync(file) && looked !== null && looked.length > 0 && readFileSync(file).equals(looked);
  const fds = openFds;
  const released = (dir, open, what) => {
    assert.ok(!existsSync(join(dir, 'route.lock')), `${what}: the lock is released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  };
  // not restored: this run's new ledger replaced by another's empty one as the append fails (as rr-1), the decision file
  // removed, replaced or not looked at meanwhile
  const replacedLedger = 'cannot append to ledger.jsonl (ENOSPC); the entry at the path of ledger.jsonl was not the file this run appended to when it was looked at (another process put it there meanwhile), and was left as it is: check it before the next run';
  for (const [what, act, extra, tail, left] of [
    ['removed', (file) => FS.rmSync(file), () => ({}), (name) => `${name} ${gone}`, (file) => !existsSync(file)],
    ['replaced', (file) => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); }, () => ({}), (name) => notOurs(name), (file) => readFileSync(file, 'utf8') === 'theirs'],
    ['not looked at', () => {}, (file) => secondLook(file), (name) => `${unchecked(name)}: check it before the next run`, unchanged]
  ]) {
    looked = null;
    const fresh = join(tmp(), 'fresh');
    const ledger = join(fresh, 'ledger.jsonl');
    const file = join(fresh, 'decisions', 'b6-1-1.json');
    const theirs = () => () => { FS.rmSync(ledger, { force: true }); FS.writeFileSync(ledger, ''); act(file); throw fsError('ENOSPC'); };
    const open = fds();
    assert.throws(() => withFs({ appendFileSync: theirs, ...extra(file) }, () => run(req({ taskId: 'b6-1' }), { traceDir: fresh })),
      { code: 4, message: `${replacedLedger}; ${tail('decision file b6-1-1.json')}` }, `not restored, ${what}`);
    assert.ok(left(file), `not restored, ${what}: what stands at the path`);
    assert.equal(readFileSync(ledger, 'utf8'), '', `not restored, ${what}: the other process's ledger is left`);
    released(fresh, open, `not restored, ${what}`);
  }
  // the whole line written and the cut failing (as bt-8): the line stands, and the file is looked at too
  const wholeLine = 'cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run';
  for (const [what, act, extra, tail, left] of [
    ['removed', (file) => FS.rmSync(file), () => ({}), (name) => `${name} ${gone}, so the line this run wrote is without it`, (file) => !existsSync(file)],
    ['replaced', (file) => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); }, () => ({}), (name) => `${notOurs(name)}, and the file this run wrote had no name left when its link count was then read, so the line this run wrote is without it`, (file) => readFileSync(file, 'utf8') === 'theirs'],
    ['not looked at', () => {}, (file) => secondLook(file), (name) => `${unchecked(name)}: check it before the next run`, unchanged]
  ]) {
    looked = null;
    const t = tmp();
    run(req({ taskId: 'b6-2' }), { traceDir: t });
    const file = join(t, 'decisions', 'b6-2-2.json');
    const whole = (orig) => (p, text) => { orig(p, text); act(file); throw fsError('EIO'); };
    const open = fds();
    assert.throws(() => withFs({ appendFileSync: whole, ftruncateSync: failing('EPERM'), ...extra(file) }, () => run(req({ taskId: 'b6-2', now: '2026-10-17T19:30:00Z' }), { traceDir: t })),
      { code: 4, message: `${wholeLine}; ${tail('decision file b6-2-2.json')}` }, `whole, ${what}`);
    assert.ok(left(file), `whole, ${what}: what stands at the path`);
    assert.deepEqual(readLedger(t).map((r) => r.seq), [1, 2], `whole, ${what}: the line stands`);
    released(t, open, `whole, ${what}`);
  }
  // uncertain (part of the line written, the cut failing) and unknown (the whole line written, the close failing): the file
  // is looked at there too (seventh break test of #193: H1; before, no case reached the look after either, so a
  // regression that skipped it there, and called a removed file kept or named another's for removal, passed every test)
  const cases = [
    ['removed', (file) => FS.rmSync(file), () => ({}), (name) => `${name} ${gone}`, (file) => !existsSync(file)],
    ['replaced', (file) => { FS.rmSync(file); FS.writeFileSync(file, 'theirs'); }, () => ({}), (name) => notOurs(name), (file) => readFileSync(file, 'utf8') === 'theirs'],
    ['not looked at', () => {}, (file) => secondLook(file), (name) => `${unchecked(name)}: check it before the next run`, unchanged]
  ];
  for (const [left, head, fail, ledgerNow] of [
    ['uncertain', 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run',
      (file, act) => ({ appendFileSync: (orig) => (fd, text) => { orig(fd, String(text).slice(0, 10)); act(file); throw fsError('ENOSPC'); }, ftruncateSync: failing('EPERM') }),
      (now, was) => now.length === was.length + 10 && now.subarray(0, was.length).equals(was)],
    ['unknown', 'cannot append to ledger.jsonl (EIO); the line was written, but ledger.jsonl could not be closed, so what it holds is not known: check it before the next run',
      (file, act, ledger) => onAppend(ledger, { closeSync: (orig) => (fd) => { orig(fd); act(file); throw fsError('EIO'); } }),
      (now, was) => now.length > was.length && now.subarray(0, was.length).equals(was) && now.toString('utf8').endsWith('\n')]
  ]) {
    for (const [what, act, extra, tail, stands] of cases) {
      looked = null;
      const t = tmp();
      run(req({ taskId: 'b6-6' }), { traceDir: t });
      const ledger = join(t, 'ledger.jsonl');
      const was = readFileSync(ledger);
      const file = join(t, 'decisions', 'b6-7-1.json');
      const open = fds();
      assert.throws(() => withFs({ ...fail(file, act, ledger), ...extra(file) }, () => run(req({ taskId: 'b6-7' }), { traceDir: t })),
        { code: 4, message: `${head}; ${tail('decision file b6-7-1.json')}` }, `${left}, ${what}`);
      assert.ok(stands(file), `${left}, ${what}: what stands at the path`);
      assert.ok(ledgerNow(readFileSync(ledger), was), `${left}, ${what}: the ledger holds what the append left`);
      released(t, open, `${left}, ${what}`);
    }
  }
  // restored (the ledger replaced with the same bytes, so nothing was appended): a file whose look cannot be made is left,
  // to be checked, not named for removal (before, 'so it is kept: remove it only if no whole line of ledger.jsonl
  // records it', and no line records it)
  const refusal = 'cannot append to ledger.jsonl: when the append was to be made, it was not what this run read (another process created, changed or replaced it meanwhile), so nothing was appended, and it was left as it is: check it, then run the command again';
  const t = tmp();
  run(req({ taskId: 'b6-3' }), { traceDir: t });
  const ledger = join(t, 'ledger.jsonl');
  const replaced = () => { FS.writeFileSync(`${ledger}.new`, FS.readFileSync(ledger)); FS.renameSync(`${ledger}.new`, ledger); };
  const file = join(t, 'decisions', 'b6-4-1.json');
  const was = readFileSync(ledger);
  looked = null;
  let open = fds();
  assert.throws(() => withFs({ ...atAppend(t, replaced), ...secondLook(file) }, () => run(req({ taskId: 'b6-4' }), { traceDir: t })),
    { code: 4, message: `${refusal}; ${unchecked('decision file b6-4-1.json')} and nothing is recorded: check it before the next run` });
  assert.ok(unchanged(file), 'restored, not looked at: the file is left as it is');
  assert.ok(readFileSync(ledger).equals(was), 'restored, not looked at: the ledger as it was');
  released(t, open, 'restored, not looked at');
  // an Outcome file the same way: the append not restored, the file removed meanwhile
  const o = tmp();
  const kept = run(req({ taskId: 'b6-5' }), { traceDir: o });
  dispatch('b6-5', 'cc-opus-high', API(o));
  const oLedger = join(o, 'ledger.jsonl');
  const oFile = join(o, 'outcomes', 'b6-5-3.json');
  const swap = () => () => { FS.rmSync(oLedger); FS.writeFileSync(oLedger, 'theirs\n'); FS.rmSync(oFile); throw fsError('ENOSPC'); };
  open = fds();
  assert.throws(() => withFs({ appendFileSync: swap }, () => recordOutcome(outcome({ 'task-id': 'b6-5', 'original-brief-fingerprint': kept.briefFingerprint }), { traceDir: o, policyPath: POLICY_PATH, now: NOW })),
    { code: 4, message: `cannot append to ledger.jsonl (ENOSPC); the path of ledger.jsonl did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run; outcome b6-5-3.json ${gone}` });
  assert.ok(!existsSync(oFile));
  assert.equal(readFileSync(oLedger, 'utf8'), 'theirs\n', 'outcome: the other process\'s ledger is left');
  released(o, open, 'outcome');
});
// sixth break test of #193 (at 7895a9f), H4, reproduced there: no test reached the copy's look before or after its
// rename failing, or a lock not kept whose look failed, so a regression that renamed or removed the copy whatever stood
// there, or left such a lock unnamed, passed every test
test('sixth break test of #193 (H4): a copy of qualification-stats.json whose look fails, before its rename or after a failed one, is left and named, and so is a lock not kept whose look fails', () => {
  const t = tmp();
  run(req({ taskId: 'b6-6' }), { traceDir: t });
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const stats = join(t, 'qualification-stats.json');
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const copy = join(t, tmpName);
  const lock = join(t, 'route.lock');
  // the copy's lstats: the write's look, then the look before the rename, then the one after a failed rename. The copy's
  // bytes are read at the look that fails, so it is required unchanged after the refusal, not just standing (seventh break
  // test of #193: R23-3; before, a regression that cut the copy or the lock before leaving it passed this test)
  let looked = null;
  const nthLook = (n) => ({ lstatSync: (orig) => { let seen = 0; return (p, ...rest) => { if (String(p) === copy && ++seen === n) { looked = readFileSync(copy); throw fsError('EIO'); } return orig(p, ...rest); }; } });
  const left = (file) => existsSync(file) && looked !== null && looked.length > 0 && readFileSync(file).equals(looked);
  const unchecked = `whether ${tmpName} is still the copy this run wrote could not be checked (EIO), so it is left as it is`;
  const before = readFileSync(stats);
  let renamed = 0;
  const renames = { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) renamed += 1; return orig(from, ...rest); } };
  assert.throws(() => withFs({ ...nthLook(2), ...renames }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
    { code: 4, message: `cannot replace qualification-stats.json: ${unchecked}, and qualification-stats.json was not replaced by this run: check them before the next run` });
  assert.equal(renamed, 0, 'before the rename: not renamed');
  assert.ok(readFileSync(stats).equals(before) && left(copy) && !existsSync(lock), 'before the rename: the stats as they were, the copy left as it is, the lock released');
  FS.rmSync(copy);
  looked = null;
  const failedRename = { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) throw fsError('EIO'); return orig(from, ...rest); } };
  let removals = 0;
  const unlinks = { unlinkSync: (orig) => (p, ...rest) => { if (String(p) === copy) removals += 1; return orig(p, ...rest); } };
  assert.throws(() => withFs({ ...nthLook(3), ...failedRename, ...unlinks }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
    { code: 4, message: `cannot replace qualification-stats.json (EIO), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${unchecked}: check them before the next run` });
  assert.equal(removals, 0, 'after a failed rename: not removed');
  assert.ok(readFileSync(stats).equals(before) && left(copy) && !existsSync(lock), 'after a failed rename: the stats as they were, the copy left as it is, the lock released');
  FS.rmSync(copy);
  // a lock this run created and does not keep (its write failed after part of it was written) whose look fails: named,
  // to be removed only if no run is in progress, and left as it is
  const firstWrite = (orig) => { let done = false; return (fd, ...args) => { if (!done) { done = true; orig(fd, '{"pid":'); throw fsError('ENOSPC'); } return orig(fd, ...args); }; };
  looked = null;
  const unseen = (orig) => (p, ...rest) => { if (String(p) === lock) { looked ??= readFileSync(lock); throw fsError('EIO'); } return orig(p, ...rest); };
  assert.throws(() => withFs({ writeFileSync: firstWrite, lstatSync: unseen }, () => run(req({ taskId: 'b6-7' }), { traceDir: t }), { lockToo: true }),
    { code: 4, message: 'cannot lock the trace: route.lock (ENOSPC); nothing is read or written; route.lock could not be checked (EIO): remove it only if no run is in progress, then run the command again' });
  assert.ok(left(lock), 'the lock is left as it is');
  FS.rmSync(lock);
});
// sixth break test of #193 (at 7895a9f), H5, reproduced there: the descriptor a written file is held through was checked
// closed only on failures, so a regression that left it open after a successful decide, outcome or rate passed every test
test('sixth break test of #193 (H5): a decide, an outcome and a rate that succeed leave no descriptor open', { skip: process.platform !== 'linux' }, () => {
  const fds = openFds;
  const t = tmp();
  run(req({ taskId: 'b6-8' }), { traceDir: t });
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  let open = fds();
  const kept = run(req({ taskId: 'b6-9' }), { traceDir: t });
  assert.equal(fds(), open, 'decide');
  dispatch('b6-9', 'cc-opus-high', API(t));
  open = fds();
  assert.equal(recordOutcome(outcome({ 'task-id': 'b6-9', 'original-brief-fingerprint': kept.briefFingerprint }), { traceDir: t, policyPath: POLICY_PATH, now: NOW }).seq, 3);
  assert.equal(fds(), open, 'outcome');
  rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  assert.equal(fds(), open, 'rate');
});

// seventh break test of #193 (at eb92aee), R23-2 (GPT review, round 23; the sixth break test's H6), reproduced there with
// a rename that took effect and then reported an error (simulated): rate said qualification-stats.json was as it was,
// and that another process had removed the copy, without looking at either. After a failed rename whose copy no longer
// stands at its own path, the stats are now looked at through the copy's descriptor before the message speaks of them
test('seventh break test of #193 (R23-2): after a failed rename, qualification-stats.json is looked at before the message speaks of it: the copy this run wrote found there is said so, and one that cannot be checked is left to be checked', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const setUp = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, stats: join(t, 'qualification-stats.json'), copy: join(t, tmpName) };
  };
  // the rename takes effect, then reports EIO; wrote is what the copy held as it was renamed
  let renamed = false;
  let wrote = null;
  const tookEffect = (copy) => ({ renameSync: (orig) => (from, to) => { if (String(from) === copy) { wrote = readFileSync(from); orig(from, to); renamed = true; throw fsError('EIO'); } return orig(from, to); } });
  {
    const { t, stats, copy } = setUp('b7-1');
    const before = readFileSync(stats);
    const open = fds();
    assert.throws(() => withFs(tookEffect(copy), () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot replace qualification-stats.json (EIO), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${tmpName} was not at its path when it was looked at, but still has a directory entry, so it is left as it is: check them before the next run` });
    assert.ok(wrote !== null && !wrote.equals(before) && readFileSync(stats).equals(wrote), 'took effect: the stats are the copy this run wrote');
    assert.ok(!existsSync(copy) && !existsSync(join(t, 'route.lock')), 'took effect: no copy left, the lock released');
    assert.equal(fds(), open, 'took effect: no descriptor is left open');
  }
  {
    // the same, and the stats cannot be looked at: the message says so and what the copy's look found, both are left
    const { t, stats, copy } = setUp('b7-2');
    renamed = false;
    wrote = null;
    let unseenLooks = 0;
    const unseen = { lstatSync: (orig) => (p, ...rest) => { if (renamed && String(p) === stats) { unseenLooks += 1; throw fsError('EIO'); } return orig(p, ...rest); } };
    const open = fds();
    assert.throws(() => withFs({ ...tookEffect(copy), ...unseen }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot replace qualification-stats.json (EIO), and whether the rename took effect is not known: whether the entry at the path of qualification-stats.json was the copy this run wrote could not be checked (EIO), and ${tmpName} was not at its path when it was looked at, but still has a directory entry, so it is left as it is: check them before the next run` });
    assert.ok(unseenLooks > 0 && wrote !== null && readFileSync(stats).equals(wrote) && !existsSync(copy) && !existsSync(join(t, 'route.lock')), 'not looked at: the look was made, the stats as the rename left them, the lock released');
    assert.equal(fds(), open, 'not looked at: no descriptor is left open');
  }
  {
    // the control: a rename that did not take effect leaves the stats as they were and the copy removed (as before); the
    // message says only that the stats are not the copy this run wrote (GPT review of #193, round 25: R25-1)
    const { t, stats, copy } = setUp('b7-3');
    const before = readFileSync(stats);
    assert.throws(() => withFs({ renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) throw fsError('EIO'); return orig(from, ...rest); } }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot replace qualification-stats.json (EIO), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} was removed again: check qualification-stats.json before the next run` });
    assert.ok(readFileSync(stats).equals(before) && !existsSync(copy) && !existsSync(join(t, 'route.lock')), 'not done: the stats as they were');
  }
});
// seventh break test of #193 (at eb92aee), H2 and H5, reproduced there: a removal that failed because nothing stood at the
// path (ENOENT) was taken for one that failed while the file stood whenever something stood there by the time it was
// looked at. A decision file, one whose write failed, the stats copy or route.lock that another process removed, then put
// its own at the path, was named as this run's, for the lead to remove (the lock: another run's, with that run in progress)
test('seventh break test of #193 (H2, H5): a removal that finds nothing at the path says this run\'s file is gone, and one put there since is left as another\'s, not named for removal', () => {
  const other = `${JSON.stringify({ pid: 999998, command: 'dispatch', since: NOW, owner: 'theirs' })}\n`;
  for (const putBack of [true, false]) {
    const tag = putBack ? 'another\'s put there since' : 'only removed';
    let hits = 0;
    // another process removes the file just before this run's removal, which then fails with ENOENT, and, with putBack,
    // puts its own at the path just after
    const goneThen = (want) => ({ unlinkSync: (orig) => (p, ...rest) => {
      if (String(p) !== want) return orig(p, ...rest);
      hits += 1;
      orig(p);
      try { return orig(p, ...rest); } finally { if (putBack) FS.writeFileSync(p, other); }
    } });
    const left = (file) => (putBack ? readFileSync(file, 'utf8') === other : !existsSync(file));
    {
      // a decision file whose append failed and was restored
      const t = tmp();
      run(req({ taskId: 'b7-4' }), { traceDir: t });
      const file = join(t, 'decisions', 'b7-5-1.json');
      hits = 0;
      assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), ...goneThen(file) }, () => run(req({ taskId: 'b7-5' }), { traceDir: t })),
        { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file b7-5-1.json is gone (another process removed it meanwhile)' }, `append, ${tag}`);
      assert.ok(hits === 1 && left(file) && !existsSync(join(t, 'route.lock')), `append, ${tag}: the removal was made, what stands is left, the lock released`);
    }
    {
      // a decision file whose own write failed
      const t = tmp();
      run(req({ taskId: 'b7-4' }), { traceDir: t });
      const file = join(t, 'decisions', 'b7-6-1.json');
      const writeFails = onFds(file, (flags) => flags === 'wx', { writeFileSync: () => () => { throw fsError('ENOSPC'); } });
      hits = 0;
      assert.throws(() => withFs({ ...writeFails, ...goneThen(file) }, () => run(req({ taskId: 'b7-6' }), { traceDir: t })),
        { code: 4, message: 'cannot write decision file b7-6-1.json (ENOSPC); it is gone (another process removed it meanwhile), so nothing is recorded' }, `write, ${tag}`);
      assert.ok(hits === 1 && left(file) && !existsSync(join(t, 'route.lock')), `write, ${tag}: the removal was made, what stands is left, the lock released`);
    }
    {
      // the stats copy after a failed rename
      const t = tmp();
      run(req({ taskId: 'b7-4' }), { traceDir: t });
      rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
      const stats = join(t, 'qualification-stats.json');
      const before = readFileSync(stats);
      const copy = join(t, `qualification-stats.json.${process.pid}.tmp`);
      const renameFails = { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) throw fsError('EXDEV'); return orig(from, ...rest); } };
      hits = 0;
      assert.throws(() => withFs({ ...renameFails, ...goneThen(copy) }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
        { code: 4, message: `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and qualification-stats.json.${process.pid}.tmp is gone (another process removed it meanwhile): check qualification-stats.json before the next run` }, `copy, ${tag}`);
      assert.ok(hits === 1 && left(copy) && readFileSync(stats).equals(before) && !existsSync(join(t, 'route.lock')), `copy, ${tag}: the removal was made, what stands is left, the stats as they were, the lock released`);
    }
    {
      // route.lock at its release: one another run took since is left, and the command succeeds
      const t = tmp();
      run(req({ taskId: 'b7-7' }), { traceDir: t });
      const lock = join(t, 'route.lock');
      hits = 0;
      withFs(goneThen(lock), () => status('b7-7', { traceDir: t, policyPath: POLICY_PATH }), { lockToo: true });
      assert.ok(hits === 1 && left(lock), `lock, ${tag}: the removal was made, another run's lock is left`);
    }
  }
});
// seventh break test of #193 (at eb92aee), H3, reproduced there: an append that failed, was read back, and whose path
// could not then be looked at was said to be one that could not be read back
test('seventh break test of #193 (H3): an append read back whose path cannot then be looked at says the path could not be checked, not that the read-back failed', () => {
  const unchecked = 'cannot append to ledger.jsonl (ENOSPC); whether ledger.jsonl is still the file this run appended to could not be checked, so what it holds is not known: check it before the next run';
  for (const [variant, expected] of [['a look that fails (EIO)', unchecked], ['a link to itself at the path (ELOOP)', unchecked], ['control: the look works', 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run']]) {
    const t = tmp();
    run(req({ taskId: 'b7-8' }), { traceDir: t });
    const ledger = join(t, 'ledger.jsonl');
    const before = readFileSync(ledger);
    let failed = false;
    let looks = 0;
    const hooks = { appendFileSync: () => () => {
      failed = true;
      if (variant.includes('ELOOP')) { FS.rmSync(ledger); FS.symlinkSync(ledger, ledger); }
      throw fsError('ENOSPC');
    } };
    if (variant.includes('EIO')) hooks.statSync = (orig) => (p, ...rest) => { if (failed && String(p) === ledger) { looks += 1; throw fsError('EIO'); } return orig(p, ...rest); };
    assert.throws(() => withFs(hooks, () => dispatch('b7-8', 'cc-opus-high', API(t))), { code: 4, message: expected }, variant);
    assert.ok(failed && !existsSync(join(t, 'route.lock')), `${variant}: the append failed, the lock released`);
    if (variant.includes('EIO')) assert.ok(looks > 0 && readFileSync(ledger).equals(before), `${variant}: the look was made, the ledger as it was`);
    if (variant.includes('ELOOP')) assert.ok(FS.lstatSync(ledger).isSymbolicLink(), `${variant}: what stands at the path is left`);
  }
});
// GPT review of #193, round 24, R24-1 and R24-3, reproduced at 6d4552d: a path found empty, when a file this run wrote
// was looked at or when its removal failed with ENOENT or ENOTDIR, was taken to mean the file was gone. A decision file
// whose folder another process moved aside, or replaced by a file, and put back as the file was removed was said to be
// gone while it stood without its ledger line. No test made a removal fail with ENOTDIR
test('GPT review of #193, round 24 (R24-1, R24-3): a path found empty shows only that nothing stood there: a file whose folder was moved aside, or replaced by a file, and put back is said to still have a directory entry and is left, to be checked; one removed is gone, with ENOENT and with ENOTDIR', () => {
  const still = (name, when) => `${name} was not at its path ${when}, but still has a directory entry`;
  const fds = openFds;
  let hits = 0;
  let wrote = null;
  // another process takes the file's folder away as the call is made and puts it back after: moved aside (ENOENT), or
  // moved aside with a file put in its place (ENOTDIR). With gone, it removes the file first. nth picks the call
  const away = (want, code, gone, nth = 1) => (orig) => { let seen = 0; return (p, ...rest) => {
    if (String(p) !== want || ++seen !== nth) return orig(p, ...rest);
    hits += 1;
    const dir = dirname(want);
    if (gone) FS.rmSync(want); else wrote = FS.readFileSync(want);
    FS.renameSync(dir, `${dir}.aside`);
    if (code === 'ENOTDIR') FS.writeFileSync(dir, 'not a folder');
    try {
      return orig(p, ...rest);
    } finally {
      if (code === 'ENOTDIR') FS.rmSync(dir);
      FS.renameSync(`${dir}.aside`, dir);
    }
  }; };
  const left = (file, gone) => (gone ? !existsSync(file) : wrote !== null && readFileSync(file).equals(wrote));
  for (const code of ['ENOENT', 'ENOTDIR']) {
    for (const gone of [false, true]) {
      const tag = `${code}, ${gone ? 'removed' : 'moved and put back'}`;
      {
        // a decision file removed after a failed append that was restored
        const t = tmp();
        run(req({ taskId: 'r24-0' }), { traceDir: t });
        const ledger = join(t, 'ledger.jsonl');
        const before = readFileSync(ledger);
        const file = join(t, 'decisions', 'r24-1-1.json');
        hits = 0;
        wrote = null;
        const open = fds();
        assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), unlinkSync: away(file, code, gone) }, () => run(req({ taskId: 'r24-1' }), { traceDir: t })),
          { code: 4, message: gone ? 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file r24-1-1.json is gone (another process removed it meanwhile)'
            : `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${still('decision file r24-1-1.json', `when it was to be removed (${code})`)}, so it was not removed: check it before the next run` }, `append, ${tag}`);
        assert.ok(hits === 1 && left(file, gone), `append, ${tag}: the removal was made, the file as it was left`);
        assert.ok(readFileSync(ledger).equals(before) && !existsSync(join(t, 'route.lock')), `append, ${tag}: the ledger as it was, the lock released`);
        assert.equal(fds(), open, `append, ${tag}: no descriptor is left open`);
      }
      {
        // a decision file whose own write failed
        const t = tmp();
        run(req({ taskId: 'r24-0' }), { traceDir: t });
        const file = join(t, 'decisions', 'r24-2-1.json');
        const writeFails = onFds(file, (flags) => flags === 'wx', { writeFileSync: () => () => { throw fsError('ENOSPC'); } });
        hits = 0;
        wrote = null;
        const open = fds();
        assert.throws(() => withFs({ ...writeFails, unlinkSync: away(file, code, gone) }, () => run(req({ taskId: 'r24-2' }), { traceDir: t })),
          { code: 4, message: gone ? 'cannot write decision file r24-2-1.json (ENOSPC); it is gone (another process removed it meanwhile), so nothing is recorded'
            : `cannot write decision file r24-2-1.json (ENOSPC); ${still('it', `when it was to be removed (${code})`)}, so the part written was not removed and nothing is recorded: check it before the next run` }, `write, ${tag}`);
        assert.ok(hits === 1 && left(file, gone) && !existsSync(join(t, 'route.lock')), `write, ${tag}: the removal was made, the file as it was left, the lock released`);
        assert.equal(fds(), open, `write, ${tag}: no descriptor is left open`);
      }
      {
        // the stats copy after a failed rename: its folder is the trace's
        const t = tmp();
        run(req({ taskId: 'r24-0' }), { traceDir: t });
        rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
        const stats = join(t, 'qualification-stats.json');
        const before = readFileSync(stats);
        const tmpName = `qualification-stats.json.${process.pid}.tmp`;
        const copy = join(t, tmpName);
        const renameFails = { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) throw fsError('EXDEV'); return orig(from, ...rest); } };
        hits = 0;
        wrote = null;
        const open = fds();
        assert.throws(() => withFs({ ...renameFails, unlinkSync: away(copy, code, gone) }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
          { code: 4, message: gone ? `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} is gone (another process removed it meanwhile): check qualification-stats.json before the next run`
            : `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${still(tmpName, `when it was to be removed (${code})`)}, so it was not removed: check them before the next run` }, `copy, ${tag}`);
        assert.ok(hits === 1 && left(copy, gone) && readFileSync(stats).equals(before) && !existsSync(join(t, 'route.lock')), `copy, ${tag}: the removal was made, the copy as it was left, the stats as they were, the lock released`);
        assert.equal(fds(), open, `copy, ${tag}: no descriptor is left open`);
      }
    }
  }
  {
    // the look after a failed append finds the path empty (the folder moved aside and put back): the file is left
    const t = tmp();
    run(req({ taskId: 'r24-0' }), { traceDir: t });
    const ledger = join(t, 'ledger.jsonl');
    const before = readFileSync(ledger);
    const file = join(t, 'decisions', 'r24-3-1.json');
    hits = 0;
    wrote = null;
    const open = fds();
    // the second lstat of the file is the look after the append (the first is the write's own)
    assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), lstatSync: away(file, 'ENOENT', false, 2) }, () => run(req({ taskId: 'r24-3' }), { traceDir: t })),
      { code: 4, message: `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${still('decision file r24-3-1.json', 'when it was looked at')}, so it is left as it is: check it before the next run` });
    assert.ok(hits === 1 && left(file, false), 'look: the look was made, the file left as it was');
    assert.ok(readFileSync(ledger).equals(before) && !existsSync(join(t, 'route.lock')), 'look: the ledger as it was, the lock released');
    assert.equal(fds(), open, 'look: no descriptor is left open');
  }
});
// GPT review of #193, round 24, R24-2, reproduced at 6d4552d (the seventh break test's own probe of its R23-2 fix): after
// a failed rename whose copy no longer stood at its own path, a stats path that held another file, or nothing, was said
// to be "as it was", though the rename may have taken effect and the stats then been removed or replaced
test('GPT review of #193, round 24 (R24-2): after a failed rename, the message says of qualification-stats.json what its look shows: another file, or none, leaves whether the rename took effect not known', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const setUp = (id, first) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    if (!first) rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, stats: join(t, 'qualification-stats.json'), copy: join(t, tmpName) };
  };
  const notKnown = (code, seen, after) => `cannot replace qualification-stats.json (${code}), and whether the rename took effect is not known: ${seen}, and ${after}: check them before the next run`;
  const notCopy = 'the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at';
  const absent = 'qualification-stats.json was absent when it was looked at';
  const gone = `${tmpName} is gone (another process removed it meanwhile)`;
  const moved = `${tmpName} was not at its path when it was looked at, but still has a directory entry, so it is left as it is`;
  let hits = 0;
  // each hook is the copy's rename; others meet the real rename
  const on = (copy, act) => ({ renameSync: (orig) => (from, to) => { if (String(from) !== copy) return orig(from, to); hits += 1; return act(orig, from, to); } });
  for (const [what, id, first, act, message, statsNow] of [
    ['the rename took effect, then another process removed the stats', 'r24-4', false,
      (stats) => (orig, from, to) => { orig(from, to); FS.rmSync(stats); throw fsError('EIO'); }, notKnown('EIO', absent, gone), () => null],
    ['the rename took effect, then another process put its own file at the stats', 'r24-5', false,
      (stats) => (orig, from, to) => { orig(from, to); FS.rmSync(stats); FS.writeFileSync(stats, 'theirs'); throw fsError('EIO'); }, notKnown('EIO', notCopy, gone), () => Buffer.from('theirs')],
    ['another process removed the copy and the stats, and the rename reports EIO', 'r24-6', false,
      (stats) => (orig, from) => { FS.rmSync(from); FS.rmSync(stats); throw fsError('EIO'); }, notKnown('EIO', absent, gone), () => null],
    ['another process removed the copy, and the real rename fails', 'r24-7', false,
      () => (orig, from, to) => { FS.rmSync(from); return orig(from, to); }, notKnown('ENOENT', notCopy, gone), (before) => before],
    ['the first rate: another process removed the copy, and the real rename fails', 'r24-8', true,
      () => (orig, from, to) => { FS.rmSync(from); return orig(from, to); }, notKnown('ENOENT', absent, gone), () => null],
    ['another process moved the copy aside, and the real rename fails', 'r24-9', false,
      () => (orig, from, to) => { orig(from, `${from}.moved`); return orig(from, to); }, notKnown('ENOENT', notCopy, moved), (before) => before]
  ]) {
    const { t, stats, copy } = setUp(id, first);
    const before = existsSync(stats) ? readFileSync(stats) : null;
    hits = 0;
    const open = fds();
    assert.throws(() => withFs(on(copy, act(stats)), () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    const want = statsNow(before);
    assert.ok(hits === 1 && (want === null ? !existsSync(stats) : readFileSync(stats).equals(want)), `${what}: the stats as the other process left them`);
    assert.ok(!existsSync(copy) && !existsSync(join(t, 'route.lock')), `${what}: no copy at its path, the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 25, R25-1, reproduced at b07f697: after a failed rename the stats were looked at only when the
// copy no longer stood at its own path. A rename that took effect and reported EIO, with the copy then moved back from
// the stats' path to its own, was told as "it is as it was" while the stats were gone. They are now looked at after every
// failed rename, and the message says what the look finds, not which process put it there
test('GPT review of #193, round 25 (R25-1): after every failed rename qualification-stats.json is looked at and the message says what it finds; a copy at its own path again does not make the stats as they were', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const setUp = (id, first) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    if (!first) rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, stats: join(t, 'qualification-stats.json'), copy: join(t, tmpName) };
  };
  const removed = (said) => `cannot replace qualification-stats.json (EIO)${said}, and ${tmpName} was removed again: check qualification-stats.json before the next run`;
  // R27-2: "but" only where the stats are the copy this run wrote; otherwise the rename's outcome is not known
  const notKnown = (seen) => `, and whether the rename took effect is not known: ${seen}`;
  let hits = 0;
  let armed = false;
  let wrote = null;
  // each hook is the copy's rename; others meet the real rename
  const on = (copy, act) => ({ renameSync: (orig) => (from, to) => { if (String(from) !== copy) return orig(from, to); hits += 1; wrote = readFileSync(from); return act(orig, from, to); } });
  for (const [what, id, first, act, extra, message, statsNow] of [
    ['the rename took effect, then another process moved the copy back to its own path', 'r25-1', false,
      () => (orig, from, to) => { orig(from, to); orig(to, from); throw fsError('EIO'); }, {},
      removed(notKnown('qualification-stats.json was absent when it was looked at')), () => null],
    ['the same, and the stats cannot be looked at', 'r25-2', false,
      () => (orig, from, to) => { orig(from, to); orig(to, from); armed = true; throw fsError('EIO'); },
      { lstatSync: (orig) => (q, ...rest) => { if (armed && String(q).endsWith('qualification-stats.json')) { armed = false; throw fsError('EIO'); } return orig(q, ...rest); } },
      removed(notKnown('whether the entry at the path of qualification-stats.json was the copy this run wrote could not be checked (EIO)')), () => null],
    // the copy, linked at the stats, still has that name once this run removes its own path: it is said to, and both are
    // to be checked (GPT review of #193, round 28: R28-1; before, it was said to be removed again)
    ['the rename did not take effect, and another process linked the copy at the stats', 'r25-3', false,
      (stats) => (orig, from) => { FS.rmSync(stats); FS.linkSync(from, stats); throw fsError('EIO'); }, {},
      `cannot replace qualification-stats.json (EIO), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${tmpName} was removed from its path again, but still has a directory entry: check them before the next run`, () => wrote],
    ['the rename did not take effect (the control)', 'r25-4', false,
      () => () => { throw fsError('EIO'); }, {},
      removed(notKnown('the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at')), (before) => before],
    ['the first rate: the rename did not take effect', 'r25-5', true,
      () => () => { throw fsError('EIO'); }, {},
      removed(notKnown('qualification-stats.json was absent when it was looked at')), () => null]
  ]) {
    const { t, stats, copy } = setUp(id, first);
    const before = existsSync(stats) ? readFileSync(stats) : null;
    hits = 0;
    armed = false;
    wrote = null;
    const open = fds();
    assert.throws(() => withFs({ ...on(copy, act(stats)), ...extra }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    const want = statsNow(before);
    assert.ok(hits === 1 && !armed && (want === null ? !existsSync(stats) : readFileSync(stats).equals(want)), `${what}: the rename was reached, the stats as they were left`);
    assert.ok(!existsSync(copy) && !existsSync(join(t, 'route.lock')), `${what}: the copy removed from its path, the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 25, R25-2: a file not at its path that still had a name was said to have been moved by
// another process, which a second link made and the first removed also gives; it is now said only to still have a
// directory entry (the R24-1 and R24-2 tests). No test reached missing()'s branch where the descriptor cannot be asked
test('GPT review of #193, round 25 (R25-2): a file not at its path whose descriptor cannot then be asked is left, to be checked, and the message says its existence could not be checked', () => {
  const fds = openFds;
  let hits = 0;
  let armed = false;
  let wrote = null;
  // the nth call on want moves its folder aside (ENOENT) and puts it back after; the next fstat then fails
  const aside = (want, nth) => (orig) => { let seen = 0; return (q, ...rest) => {
    if (String(q) !== want || ++seen !== nth) return orig(q, ...rest);
    hits += 1;
    wrote = FS.readFileSync(want);
    const dir = dirname(want);
    FS.renameSync(dir, `${dir}.aside`);
    armed = true;
    try { return orig(q, ...rest); } finally { FS.renameSync(`${dir}.aside`, dir); }
  }; };
  const fstatFails = { fstatSync: (orig) => (fd, ...rest) => { if (armed) { armed = false; throw fsError('EIO'); } return orig(fd, ...rest); } };
  {
    // the look after a failed append (the second lstat of the decision file)
    const t = tmp();
    run(req({ taskId: 'r25-6' }), { traceDir: t });
    const ledger = join(t, 'ledger.jsonl');
    const before = readFileSync(ledger);
    const file = join(t, 'decisions', 'r25-7-1.json');
    hits = 0;
    wrote = null;
    const open = fds();
    assert.throws(() => withFs({ appendFileSync: failing('ENOSPC'), lstatSync: aside(file, 2), ...fstatFails }, () => run(req({ taskId: 'r25-7' }), { traceDir: t })),
      { code: 4, message: 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file r25-7-1.json was not at its path when it was looked at, and whether it still exists could not be checked (EIO), so it is left as it is: check it before the next run' });
    assert.ok(hits === 1 && !armed && readFileSync(file).equals(wrote), 'look: the look and the fstat were reached, the file left as it was');
    assert.ok(readFileSync(ledger).equals(before) && !existsSync(join(t, 'route.lock')), 'look: the ledger as it was, the lock released');
    assert.equal(fds(), open, 'look: no descriptor is left open');
  }
  {
    // the copy's removal after a failed rename (its folder is the trace)
    const t = tmp();
    run(req({ taskId: 'r25-8' }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    const stats = join(t, 'qualification-stats.json');
    const before = readFileSync(stats);
    const tmpName = `qualification-stats.json.${process.pid}.tmp`;
    const copy = join(t, tmpName);
    const renameFails = { renameSync: (orig) => (from, ...rest) => { if (String(from) === copy) throw fsError('EXDEV'); return orig(from, ...rest); } };
    hits = 0;
    wrote = null;
    const open = fds();
    assert.throws(() => withFs({ ...renameFails, unlinkSync: aside(copy, 1), ...fstatFails }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} was not at its path when it was to be removed (ENOENT), and whether it still exists could not be checked (EIO), so it was not removed: check them before the next run` });
    assert.ok(hits === 1 && !armed && readFileSync(copy).equals(wrote) && readFileSync(stats).equals(before), 'copy: the removal and the fstat were reached, the copy and the stats as they were');
    assert.ok(!existsSync(join(t, 'route.lock')), 'copy: the lock released');
    assert.equal(fds(), open, 'copy: no descriptor is left open');
  }
});
// GPT review of #193, round 26, R26-1 and R26-2, reproduced at f872f85: after a failed rename whose stats were the copy
// this run wrote, a copy whose own look then failed was not named (R26-1); and where no rename was made (a copy whose
// write failed, or that was not this run's at its own path before the rename), the stats were said to be as they were,
// though another process could have renamed this run's copy over them (R26-2)
test('GPT review of #193, round 26 (R26-1, R26-2): after a failed rename the message gives what both looks found; where no rename was made it says only that this run did not replace qualification-stats.json', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const setUp = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, stats: join(t, 'qualification-stats.json'), copy: join(t, tmpName) };
  };
  const unchecked = `whether ${tmpName} is still the copy this run wrote could not be checked (EIO), so it is left as it is`;
  let hits = 0;
  let renames = 0;
  let armed = new Set();
  let wrote = null;
  // the copy's rename: the stats are replaced by a second link to the copy (the rename does not take effect) and it
  // reports EIO; the looks named in fail are then made to fail once each
  const linkedThen = (stats, copy, fail) => ({ renameSync: (orig) => (from, to) => {
    if (String(from) !== copy) return orig(from, to);
    hits += 1;
    wrote = readFileSync(from);
    FS.rmSync(stats);
    FS.linkSync(from, stats);
    armed = new Set(fail.map((f) => (f === 'copy' ? copy : stats)));
    throw fsError('EIO');
  } });
  const looksFail = { lstatSync: (orig) => (q, ...rest) => { if (armed.delete(String(q))) throw fsError('EIO'); return orig(q, ...rest); } };
  for (const [what, id, fail, message] of [
    ['the stats are the copy, and the copy\'s look fails (R26-1)', 'r26-1', ['copy'],
      `cannot replace qualification-stats.json (EIO), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${unchecked}: check them before the next run`],
    ['both looks fail', 'r26-2', ['copy', 'stats'],
      `cannot replace qualification-stats.json (EIO), and whether the rename took effect is not known: whether the entry at the path of qualification-stats.json was the copy this run wrote could not be checked (EIO), and ${unchecked}: check them before the next run`]
  ]) {
    const { t, stats, copy } = setUp(id);
    hits = 0;
    armed = new Set();
    wrote = null;
    const open = fds();
    assert.throws(() => withFs({ ...linkedThen(stats, copy, fail), ...looksFail }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    assert.ok(hits === 1 && armed.size === 0, `${what}: the rename and each failing look were reached`);
    assert.ok(readFileSync(stats).equals(wrote) && readFileSync(copy).equals(wrote), `${what}: the stats and the copy left as they were`);
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
  {
    // R26-2: another process renames the copy over the stats before the look before the rename (the second look at the
    // copy's own entry; the first is the write's). No rename is made by this run
    const { t, stats, copy } = setUp('r26-3');
    hits = 0;
    renames = 0;
    wrote = null;
    let inHook = false;
    const movedOver = { lstatSync: (orig) => { let seen = 0; return (q, ...rest) => {
      if (String(q) === copy && ++seen === 2) { hits += 1; wrote = readFileSync(copy); inHook = true; try { FS.renameSync(copy, stats); } finally { inHook = false; } }
      return orig(q, ...rest);
    }; } };
    const counted = { renameSync: (orig) => (from, to) => { if (!inHook && String(from) === copy) renames += 1; return orig(from, to); } };
    const open = fds();
    assert.throws(() => withFs({ ...movedOver, ...counted }, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot replace qualification-stats.json: ${tmpName} was not at its path when it was looked at, but still has a directory entry, so it is left as it is, and qualification-stats.json was not replaced by this run: check them before the next run` });
    assert.ok(hits === 1 && renames === 0, 'moved over before the rename: the look was reached, this run renamed nothing');
    assert.ok(readFileSync(stats).equals(wrote) && !existsSync(copy) && !existsSync(join(t, 'route.lock')), 'moved over before the rename: the stats are what the other process put there, the lock released');
    assert.equal(fds(), open, 'moved over before the rename: no descriptor is left open');
  }
  {
    // R26-2: the copy's write fails, and another process renames the part written over the stats before the write's look
    const { t, stats, copy } = setUp('r26-4');
    hits = 0;
    wrote = null;
    const writeThenMoved = onFds(copy, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => { orig(fd, ...rest); hits += 1; wrote = readFileSync(copy); FS.renameSync(copy, stats); throw fsError('ENOSPC'); } });
    const open = fds();
    assert.throws(() => withFs(writeThenMoved, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })),
      { code: 4, message: `cannot write ${tmpName} (ENOSPC); it was not at its path when it was looked at, but still has a directory entry, so it is left as it is and qualification-stats.json was not replaced by this run: check them before the next run` });
    assert.ok(hits === 1 && readFileSync(stats).equals(wrote) && !existsSync(copy) && !existsSync(join(t, 'route.lock')), 'write moved over: the stats are what the other process put there, the lock released');
    assert.equal(fds(), open, 'write moved over: no descriptor is left open');
  }
});
// GPT review of #193, round 27, R27-1, reproduced at 06da6f0: a failed write of rate's copy, where the copy was not then
// found at its path as this run's, asked for no check (another file at its path, or the copy gone) or for the copy alone
// (its path not looked at, or the copy still with a directory entry), though the copy may stand at the stats' path. A
// decision or Outcome file's own messages are unchanged (the fifth break test's H2 and the R20-1, R24-1 tests)
test('GPT review of #193, round 27 (R27-1): a failed write of qualification-stats.json\'s copy that was not then found at its path as this run\'s asks for the copy and the stats to be checked', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const setUp = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, stats: join(t, 'qualification-stats.json'), copy: join(t, tmpName) };
  };
  const other = Buffer.from('another process\'s file\n');
  const head = `cannot write ${tmpName} (ENOSPC)`;
  const notThisRun = 'qualification-stats.json was not replaced by this run';
  let hits = 0;
  let unlinks = 0;
  let armed = false;
  let wrote = null;
  // another process's removal in a case's act, which the count of this run's removals below leaves out
  const removeAsAnother = FS.unlinkSync;
  // each case: through the copy's 'wx' descriptor the write writes, then act runs (as another process would) and the
  // write reports ENOSPC; atUnlink, where given, runs at this run's removal of the part written, before it
  for (const [what, id, act, atUnlink, message, copyNow, statsNow] of [
    ['GPT\'s counterexample: the copy moved over the stats, and another file put at its path', 'r27-1',
      ({ copy, stats }) => { FS.renameSync(copy, stats); FS.writeFileSync(copy, other); }, null,
      // the copy still has a name, at the stats' path: said since round 30 (R30-1), which this case missed
      `${head}; the entry at the path of ${tmpName} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and ${notThisRun}, but the file this run wrote still has a directory entry: check them before the next run`,
      () => other, () => wrote],
    ['the copy\'s path cannot be looked at', 'r27-2',
      () => { armed = true; }, null,
      `${head}; whether ${tmpName} is still the file this run created could not be checked (EIO), so it is left as it is and ${notThisRun}: check them before the next run`,
      () => wrote, (before) => before],
    ['the copy removed', 'r27-3',
      ({ copy }) => { removeAsAnother(copy); }, null,
      `${head}; it is gone (another process removed it meanwhile), so ${notThisRun}: check qualification-stats.json before the next run`,
      () => null, (before) => before],
    ['the copy moved over the stats as the part written is to be removed', 'r27-4',
      () => {}, ({ copy, stats }) => { FS.renameSync(copy, stats); },
      `${head}; it was not at its path when it was to be removed (ENOENT), but still has a directory entry, so the part written was not removed and ${notThisRun}: check them before the next run`,
      () => null, () => wrote],
    ['the copy removed as the part written is to be removed', 'r27-5',
      () => {}, ({ copy }, orig) => { orig(copy); },
      `${head}; it is gone (another process removed it meanwhile), so ${notThisRun}: check qualification-stats.json before the next run`,
      () => null, (before) => before]
  ]) {
    const files = setUp(id);
    const { t, stats, copy } = files;
    const before = readFileSync(stats);
    hits = 0;
    unlinks = 0;
    armed = false;
    wrote = null;
    const hooks = {
      ...onFds(copy, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
        orig(fd, ...rest);
        hits += 1;
        wrote = readFileSync(copy);
        act(files);
        throw fsError('ENOSPC');
      } }),
      lstatSync: (orig) => (q, ...rest) => { if (armed && String(q) === copy) { armed = false; throw fsError('EIO'); } return orig(q, ...rest); },
      // every removal of the copy's path is counted, whether or not the case acts at it, so a removal the case does not
      // name fails it (GPT review of #193, round 28: R28-2; before, only those of the cases that act at it were counted)
      unlinkSync: (orig) => (q, ...rest) => {
        if (String(q) !== copy) return orig(q, ...rest);
        unlinks += 1;
        if (atUnlink !== null) atUnlink(files, orig);
        return orig(q, ...rest);
      }
    };
    const open = fds();
    assert.throws(() => withFs(hooks, () => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    assert.ok(hits === 1 && !armed && unlinks === (atUnlink === null ? 0 : 1), `${what}: the write, the look and the removal were reached as the case says, and the copy's path was removed only where the case names it`);
    assert.ok(!wrote.equals(before), `${what}: the copy is not the stats as they were, so the two can be told apart`);
    const copyWant = copyNow();
    assert.ok(copyWant === null ? !existsSync(copy) : readFileSync(copy).equals(copyWant), `${what}: the copy's path holds what the case put there`);
    assert.ok(readFileSync(stats).equals(statsNow(before)), `${what}: the stats hold what the case put there`);
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 28, R28-1, reproduced at 769e00a: a file this run wrote and then removed from its path, after
// a failed write, a failed rename or a failed append, was said to be removed again, though another process could have
// given it a second name meanwhile, which the removal leaves: rate's copy at the stats' path (GPT's counterexample), or a
// decision file elsewhere. The stats were said not to be replaced by this run with no check asked, and the decision file
// was said to leave nothing recorded, while it stood under its second name. Now its link count, read through the
// descriptor held on it after the removal, decides: with no name left it is removed again, as before (the write-whole
// test and the round-5 test); with one, it still has a directory entry; a count that cannot be read is said so; and in
// both the lead is asked to check
test('GPT review of #193, round 28 (R28-1): a file this run removed from its path after a failure is said to be removed again only when it has no name left', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const statsTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, at: join(t, tmpName), stats: join(t, 'qualification-stats.json'), second: join(t, 'second-name') };
  };
  const decisionTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    return { t, at: join(t, 'decisions', `${id}-1.json`), stats: null, second: join(t, 'second-name') };
  };
  const rated = (t) => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const decided = (id) => (t) => run(req({ taskId: id }), { traceDir: t });
  const notThisRun = 'qualification-stats.json was not replaced by this run';
  const linked = 'was removed from its path again, but still has a directory entry';
  const unread = 'was removed from its path again, and whether it still exists could not be checked (EIO)';
  let hits = 0;
  let unlinks = 0;
  let armed = false;
  let wrote = null;
  // the file written, given a second name as another process would: at the stats' path (put there by a rename, as
  // another process replaces a file whole), or beside it
  const secondName = (f, orig = FS.renameSync) => {
    wrote = readFileSync(f.at);
    if (f.stats === null) { FS.linkSync(f.at, f.second); return; }
    FS.linkSync(f.at, f.second);
    orig(f.second, f.stats);
  };
  // the link count's read through a descriptor on the file fails (EIO) once this run has removed its path: armed below
  const unreadCount = (orig) => (fd, ...rest) => {
    if (armed) { armed = false; throw fsError('EIO'); }
    return orig(fd, ...rest);
  };
  // the write through the file's 'wx' descriptor writes, then act runs, then it reports ENOSPC; more hooks on that
  // descriptor go in the same onFds, which keeps the descriptors it hooks
  const failedWrite = (f, act, more = {}) => onFds(f.at, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    act(f);
    throw fsError('ENOSPC');
  }, ...more });
  // the rename of the copy reports EXDEV after act runs
  const failedRename = (f, act) => ({ renameSync: (orig) => (from, ...rest) => {
    if (String(from) !== f.at) return orig(from, ...rest);
    hits += 1;
    act(f, orig);
    throw fsError('EXDEV');
  } });
  // the append reports ENOSPC before it writes (the ledger is then restored), after act runs
  const failedAppend = (f, act) => ({ appendFileSync: () => () => { hits += 1; act(f); throw fsError('ENOSPC'); } });
  // the read-only descriptor held on the file written (writeNew's), for the count's read after a rename or an append
  const countUnread = (f) => onFds(f.at, (flags) => flags === READ_ONLY, { fstatSync: unreadCount });
  const none = () => {};
  for (const [what, id, make, operation, hooks, arm, message, secondHolds] of [
    ['GPT\'s counterexample: the copy given a second name at the stats\' path as its write fails', 'r28-1', statsTrace, rated,
      (f) => failedWrite(f, (g) => secondName(g)), false,
      `cannot write ${tmpName} (ENOSPC); the part written ${linked}, and ${notThisRun}: check them before the next run`, true],
    ['the copy\'s link count cannot be read once its write failed and its path was removed', 'r28-2', statsTrace, rated,
      (f) => failedWrite(f, none, { fstatSync: unreadCount }), true,
      `cannot write ${tmpName} (ENOSPC); the part written ${unread}, and ${notThisRun}: check them before the next run`, false],
    ['the copy given a second name at the stats\' path as its rename fails', 'r28-3', statsTrace, rated,
      (f) => failedRename(f, (g, orig) => secondName(g, orig)), false,
      `cannot replace qualification-stats.json (EXDEV), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${tmpName} ${linked}: check them before the next run`, true],
    ['the copy\'s link count cannot be read once its rename failed and its path was removed', 'r28-4', statsTrace, rated,
      (f) => ({ ...failedRename(f, none), ...countUnread(f) }), true,
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} ${unread}: check them before the next run`, false],
    ['a decision file given a second name as its write fails', 'r28-5', decisionTrace, decided('r28-5'),
      (f) => failedWrite(f, (g) => secondName(g)), false,
      `cannot write decision file r28-5-1.json (ENOSPC); the part written ${linked}, and nothing is recorded: check it before the next run`, true],
    ['a decision file given a second name as its ledger line\'s append fails', 'r28-6', decisionTrace, decided('r28-6'),
      (f) => failedAppend(f, (g) => secondName(g)), false,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file r28-6-1.json ${linked}: check it before the next run`, true],
    ['a decision file\'s link count cannot be read once its append failed and its path was removed', 'r28-7', decisionTrace, decided('r28-7'),
      (f) => ({ ...failedAppend(f, none), ...countUnread(f) }), true,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; decision file r28-7-1.json ${unread}: check it before the next run`, false]
  ]) {
    const f = make(id);
    const statsBefore = f.stats === null ? null : readFileSync(f.stats);
    const ledgerBefore = readFileSync(join(f.t, 'ledger.jsonl'));
    hits = 0;
    unlinks = 0;
    armed = false;
    wrote = null;
    const own = hooks(f);
    const all = {
      ...own,
      // this run's removal of the file's path, counted; the link count's read is armed after it, where the case says
      unlinkSync: (orig) => (q, ...rest) => {
        if (String(q) !== f.at) return orig(q, ...rest);
        unlinks += 1;
        const r = orig(q, ...rest);
        armed = arm;
        return r;
      }
    };
    const open = fds();
    assert.throws(() => withFs(all, () => operation(f.t)), { code: 4, message }, what);
    assert.ok(hits === 1 && unlinks === 1 && !armed, `${what}: the failure, this run's removal of the path and the armed read were each reached once`);
    assert.ok(!existsSync(f.at), `${what}: the path this run removed holds nothing`);
    if (secondHolds) {
      const second = f.stats ?? f.second;
      assert.ok(wrote !== null && readFileSync(second).equals(wrote), `${what}: the second name holds the file this run wrote`);
      if (f.stats !== null) assert.ok(!wrote.equals(statsBefore), `${what}: the copy is not the stats as they were, so the two can be told apart`);
    } else {
      assert.ok(!existsSync(f.second), `${what}: no second name was made`);
      if (f.stats !== null) assert.ok(readFileSync(f.stats).equals(statsBefore), `${what}: the stats are as they were`);
    }
    assert.ok(readFileSync(join(f.t, 'ledger.jsonl')).equals(ledgerBefore), `${what}: the ledger is as it was`);
    assert.ok(!existsSync(join(f.t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 29, R29-1, reproduced at 7db7d96: a removal of a file this run wrote that failed with an
// error other than ENOENT or ENOTDIR (EPERM here) was told from the look made before the removal: the lead was told to
// remove the file, then run the command again, and a decision file was said to stand without its ledger line, though
// the file could have a second name (the copy at the stats' path: GPT's counterexample), another file could stand at
// its path, or nothing. Now the path is looked at again through the descriptor held on the file, with its link count:
// it is named for removal only where it is still this run's at its path with no other name (the control cases, and the
// write-whole and round-5 tests), and otherwise the message says what the look found and asks for the check
test('GPT review of #193, round 29 (R29-1): a failed removal of a file this run wrote names it for removal only where it is still this run\'s at its path, with no other name', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const statsTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, at: join(t, tmpName), stats: join(t, 'qualification-stats.json'), side: join(t, 'second-name') };
  };
  const decisionTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    return { t, at: join(t, 'decisions', `${id}-1.json`), stats: null, side: join(t, 'second-name') };
  };
  const rated = (t) => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const decided = (id) => (t) => run(req({ taskId: id }), { traceDir: t });
  const other = Buffer.from('another process\'s file\n');
  const notThisRun = 'qualification-stats.json was not replaced by this run';
  const cannot = (name) => `${name} could not be removed (EPERM)`;
  const linked = 'and its path named the file this run wrote when it was looked at, and the file had more than one directory entry when its link count was then read';
  const replaced = 'and the entry at its path was not the file this run wrote when it was looked at (another process put it there meanwhile)';
  const gone = 'but its path held nothing when it was looked at, and the file had no name left when its link count was then read';
  const elsewhere = 'and its path held nothing when it was looked at, but the file had a directory entry when its link count was then read';
  let hits = 0;
  let unlinks = 0;
  let lstatArm = false;
  let fstatArm = 0;
  let wrote = null;
  // as another process would: the file given a second name (at the stats' path for the copy, by a rename over them;
  // beside it otherwise), another file put at its path, the file removed, or the file moved to a second name
  const secondName = (f, rename = FS.renameSync) => {
    wrote = readFileSync(f.at);
    FS.linkSync(f.at, f.side);
    if (f.stats !== null) rename(f.side, f.stats);
  };
  const putOther = (f) => { FS.writeFileSync(`${f.side}.other`, other); FS.renameSync(`${f.side}.other`, f.at); };
  const removeIt = (f, unlink) => { unlink(f.at); };
  const moveAside = (f) => { FS.renameSync(f.at, f.side); };
  // the second fstat through the descriptor after this run's failed removal fails (EIO): the first is the look's at the
  // path (names), the second the link count's
  const countUnread = (orig) => (fd, ...rest) => {
    if (fstatArm > 0 && --fstatArm === 0) throw fsError('EIO');
    return orig(fd, ...rest);
  };
  const failedWrite = (f, act, more = {}) => onFds(f.at, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    act(f);
    throw fsError('ENOSPC');
  }, ...more });
  const failedRename = (f, act) => ({ renameSync: (orig) => (from, ...rest) => {
    if (String(from) !== f.at) return orig(from, ...rest);
    hits += 1;
    act(f, orig);
    throw fsError('EXDEV');
  } });
  const failedAppend = (f, act) => ({ appendFileSync: () => () => { hits += 1; act(f); throw fsError('ENOSPC'); } });
  // the close of the descriptor written through fails after it closes it, as close(2) on Linux releases the descriptor
  // whatever it reports: the file is then read through the read-only descriptor held on it
  const failedClose = (f, act) => onFds(f.at, (flags) => flags === 'wx', { closeSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    act(f);
    throw fsError('EIO');
  } });
  const none = () => {};
  // each case: the failure (with act), then this run's removal of the file's path, where atUnlink runs and the removal
  // reports EPERM; arm is 'lstat' (the look at the path after it fails, EIO) or 'count' (the link count's read fails)
  for (const [what, id, make, operation, hooks, atUnlink, arm, message, atNow, statsNow, sideNow] of [
    ['the control: the copy\'s write fails and its removal reports EPERM', 'r29-0', statsTrace, rated,
      (f) => failedWrite(f, none), none, null,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read: if its path still names the file this run wrote, with no other name, remove it, then run the command again; otherwise check them before the next run`, 'wrote', 'before', null],
    ['GPT\'s counterexample: the copy given a second name at the stats\' path as its write fails, then its removal reports EPERM', 'r29-1', statsTrace, rated,
      (f) => failedWrite(f, (g) => secondName(g)), none, null,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${linked}, so it is left as it is and ${notThisRun}: check them before the next run`, 'wrote', 'wrote', null],
    ['the copy\'s write fails, and another file is put at its path as its removal reports EPERM', 'r29-2', statsTrace, rated,
      (f) => failedWrite(f, none), putOther, null,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${replaced}, so it is left as it is and ${notThisRun}: check them before the next run`, 'other', 'before', null],
    ['the copy\'s write fails, and the copy is removed as its removal reports EPERM', 'r29-3', statsTrace, rated,
      (f) => failedWrite(f, none), removeIt, null,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${gone}, so ${notThisRun}: check qualification-stats.json before the next run`, null, 'before', null],
    ['the copy\'s write fails, and the copy is moved to a second name as its removal reports EPERM', 'r29-4', statsTrace, rated,
      (f) => failedWrite(f, none), moveAside, null,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${elsewhere}, so it is left as it is and ${notThisRun}: check them before the next run`, null, 'before', 'wrote'],
    ['the copy\'s write fails, its removal reports EPERM, and its path cannot then be looked at', 'r29-5', statsTrace, rated,
      (f) => failedWrite(f, none), none, 'lstat',
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, and whether it is still the file this run wrote could not then be checked (EIO), so it is left as it is and ${notThisRun}: check them before the next run`, 'wrote', 'before', null],
    ['the copy\'s write fails, its removal reports EPERM, and its link count cannot then be read', 'r29-6', statsTrace, rated,
      (f) => failedWrite(f, none, { fstatSync: countUnread }), none, 'count',
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, and its path named the file this run wrote when it was looked at, and whether the file had another directory entry could not then be checked (EIO), so it is left as it is and ${notThisRun}: check them before the next run`, 'wrote', 'before', null],
    ['the copy\'s write fails, the copy is removed as its removal reports EPERM, and its link count cannot then be read', 'r29-7', statsTrace, rated,
      (f) => failedWrite(f, none, { fstatSync: countUnread }), removeIt, 'count',
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, and its path held nothing when it was looked at, and whether the file still exists could not then be checked (EIO), so it is left as it is and ${notThisRun}: check them before the next run`, null, 'before', null],
    ['the copy given a second name at the stats\' path as its rename fails, then its removal reports EPERM', 'r29-8', statsTrace, rated,
      (f) => failedRename(f, (g, orig) => secondName(g, orig)), none, null,
      `cannot replace qualification-stats.json (EXDEV), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${cannot(tmpName)}, ${linked}, so it is left as it is: check them before the next run`, 'wrote', 'wrote', null],
    ['the copy\'s rename fails, and the copy is removed as its removal reports EPERM', 'r29-9', statsTrace, rated,
      (f) => failedRename(f, none), removeIt, null,
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${cannot(tmpName)}, ${gone}: check qualification-stats.json before the next run`, null, 'before', null],
    ['a decision file given a second name as its write fails, then its removal reports EPERM', 'r29-10', decisionTrace, decided('r29-10'),
      (f) => failedWrite(f, (g) => secondName(g)), none, null,
      `cannot write decision file r29-10-1.json (ENOSPC); ${cannot('the part written')}, ${linked}, so it is left as it is and nothing is recorded: check it before the next run`, 'wrote', null, 'wrote'],
    ['a decision file\'s write fails, and another file is put at its path as its removal reports EPERM', 'r29-11', decisionTrace, decided('r29-11'),
      (f) => failedWrite(f, none), putOther, null,
      `cannot write decision file r29-11-1.json (ENOSPC); ${cannot('the part written')}, ${replaced}, so it is left as it is and nothing is recorded`, 'other', null, null],
    ['a decision file given a second name as its ledger line\'s append fails, then its removal reports EPERM', 'r29-12', decisionTrace, decided('r29-12'),
      (f) => failedAppend(f, (g) => secondName(g)), none, null,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r29-12-1.json')}, ${linked}, so it is left as it is: check it before the next run`, 'wrote', null, 'wrote'],
    ['a decision file\'s append fails, and another file is put at its path as its removal reports EPERM', 'r29-13', decisionTrace, decided('r29-13'),
      (f) => failedAppend(f, none), putOther, null,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r29-13-1.json')}, ${replaced}, so it is left as it is`, 'other', null, null],
    ['a decision file\'s append fails, and the file is removed as its removal reports EPERM', 'r29-14', decisionTrace, decided('r29-14'),
      (f) => failedAppend(f, none), removeIt, null,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r29-14-1.json')}, ${gone}`, null, null, null],
    ['a decision file\'s close fails, then its removal reports EPERM', 'r29-15', decisionTrace, decided('r29-15'),
      (f) => failedClose(f, none), none, null,
      `cannot write decision file r29-15-1.json (EIO); ${cannot('the part written')}, and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read: if its path still names the file this run wrote, with no other name, remove it, then run the command again; otherwise check it before the next run`, 'wrote', null, null],
    ['the copy given a second name at the stats\' path as its close fails, then its removal reports EPERM', 'r29-16', statsTrace, rated,
      (f) => failedClose(f, (g) => secondName(g)), none, null,
      `cannot write ${tmpName} (EIO); ${cannot('the part written')}, ${linked}, so it is left as it is and ${notThisRun}: check them before the next run`, 'wrote', 'wrote', null]
  ]) {
    const f = make(id);
    const statsBefore = f.stats === null ? null : readFileSync(f.stats);
    const ledgerBefore = readFileSync(join(f.t, 'ledger.jsonl'));
    hits = 0;
    unlinks = 0;
    lstatArm = false;
    fstatArm = 0;
    wrote = null;
    const all = {
      ...hooks(f),
      // this run's removal of the file's path: counted, atUnlink runs (as another process would), the look or the count
      // after it is armed where the case says, and the removal reports EPERM without removing anything itself
      unlinkSync: (orig) => (q, ...rest) => {
        if (String(q) !== f.at) return orig(q, ...rest);
        unlinks += 1;
        if (wrote === null) wrote = readFileSync(f.at);
        atUnlink(f, orig);
        if (arm === 'lstat') lstatArm = true;
        if (arm === 'count') fstatArm = 2;
        throw fsError('EPERM');
      },
      lstatSync: (orig) => (q, ...rest) => {
        if (lstatArm && String(q) === f.at) { lstatArm = false; throw fsError('EIO'); }
        return orig(q, ...rest);
      }
    };
    const open = fds();
    assert.throws(() => withFs(all, () => operation(f.t)), { code: 4, message }, what);
    assert.ok(hits === 1 && unlinks === 1 && !lstatArm && fstatArm === 0, `${what}: the failure and this run's removal were each reached once, and the armed failure was used`);
    const holds = (path, want) => (want === null ? !existsSync(path) : readFileSync(path).equals(want === 'wrote' ? wrote : want === 'other' ? other : statsBefore));
    assert.ok(!wrote.equals(other) && (statsBefore === null || !wrote.equals(statsBefore)), `${what}: the file written can be told from the others`);
    assert.ok(holds(f.at, atNow), `${what}: the file's path holds what the case put there`);
    if (f.stats !== null) assert.ok(holds(f.stats, statsNow), `${what}: the stats hold what the case put there`);
    if (f.stats === null || sideNow !== null) assert.ok(holds(f.side, sideNow), `${what}: the second name holds what the case put there`);
    assert.ok(readFileSync(join(f.t, 'ledger.jsonl')).equals(ledgerBefore), `${what}: the ledger is as it was`);
    assert.ok(!existsSync(join(f.t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 30, reproduced at 168246f. R30-1: where the path of a file this run wrote was found to name
// another file, the file was said to be replaced and no check asked for it, though another process could have given it
// a second name first (a decision file another name in decisions/, where categoryMap reads every .json, without its
// ledger line): in unremoved after a failed removal (GPT's counterexample) and, the same class, at writeNew's and
// writeRecorded's looks before the removal. Now the descriptor's link count says whether it still has a name, and one it
// still has, or a count that cannot be read, is said and checked. R30-2: where the path named the file when looked at
// after a failed removal, and the count then read was 0, the file was said to have another directory entry besides its
// path; now the two looks are said to disagree, and the path is left to be checked
test('GPT review of #193, round 30 (R30-1, R30-2): a replaced path still asks for the file this run wrote where it has a name left, and a look and a count that disagree are said to', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const statsTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, at: join(t, tmpName), stats: join(t, 'qualification-stats.json'), side: join(t, 'second-name') };
  };
  // a decision file's second name is made in decisions/, where categoryMap reads it
  const decisionTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    return { t, at: join(t, 'decisions', `${id}-1.json`), stats: null, side: join(t, 'decisions', 'second-name.json') };
  };
  const rated = (t) => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const decided = (id) => (t) => run(req({ taskId: id }), { traceDir: t });
  const other = Buffer.from('another process\'s file\n');
  const notThisRun = 'qualification-stats.json was not replaced by this run';
  const cannot = (name) => `${name} could not be removed (EPERM)`;
  const replaced = 'and the entry at its path was not the file this run wrote when it was looked at (another process put it there meanwhile)';
  const still = ', but the file this run wrote still has a directory entry';
  const uncounted = ', and whether the file this run wrote still has a directory entry could not be checked (EIO)';
  const disagree = 'and its path named the file this run wrote when it was looked at, but the file had no name left when its link count was then read';
  // another process's removal, captured before the hooks: not this run's
  const removeAsAnother = FS.unlinkSync;
  let hits = 0;
  let unlinks = 0;
  let lstatRemove = false;
  let fstatArm = 0;
  let wrote = null;
  // as another process would: the file given a second name (at the stats' path for the copy, by a rename over them; in
  // decisions/ otherwise), another file put at its path, or the file removed right after its path is looked at
  const secondName = (f, rename = FS.renameSync) => {
    wrote = readFileSync(f.at);
    FS.linkSync(f.at, f.side);
    if (f.stats !== null) rename(f.side, f.stats);
  };
  const putOther = (f) => {
    if (wrote === null) wrote = readFileSync(f.at);
    FS.writeFileSync(`${f.side}.other`, other);
    FS.renameSync(`${f.side}.other`, f.at);
  };
  const both = (f, rename) => { secondName(f, rename); putOther(f); };
  const afterLook = () => { lstatRemove = true; };
  const countUnread = (orig) => (fd, ...rest) => {
    if (fstatArm > 0 && --fstatArm === 0) throw fsError('EIO');
    return orig(fd, ...rest);
  };
  // the second fstat through the decision file's held read-only descriptor after the act fails (EIO): the first is the
  // look's at the path (names), the second the link count's
  const heldCount = (f) => onRead(f.at, { fstatSync: countUnread });
  const failedWrite = (f, act) => onFds(f.at, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    act(f);
    throw fsError('ENOSPC');
  } });
  // the write succeeds, and act runs before writeNew opens the file it holds
  const replacedWrite = (f, act) => onFds(f.at, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    act(f);
  } });
  const failedRename = (f, act) => ({ renameSync: (orig) => (from, ...rest) => {
    if (String(from) !== f.at) return orig(from, ...rest);
    hits += 1;
    act(f, orig);
    throw fsError('EXDEV');
  } });
  const failedAppend = (f, act) => ({ appendFileSync: () => () => { hits += 1; act(f); throw fsError('ENOSPC'); } });
  const none = () => {};
  // each case: the failure (with act); then, where removes is 1, this run's removal of the file's path, where atUnlink
  // runs and the removal reports EPERM without removing anything itself. 0: no removal is made (the path is found to
  // name another file before it)
  for (const [what, id, make, operation, hooks, atUnlink, removes, message, atNow, statsNow, sideNow] of [
    // R30-1, after a failed removal (unremoved)
    ['GPT\'s counterexample: a decision file given a second name as its ledger line\'s append fails, then another file put at its path as its removal reports EPERM', 'r30-1', decisionTrace, decided('r30-1'),
      (f) => failedAppend(f, secondName), putOther, 1,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r30-1-1.json')}, ${replaced}${still}, so it is left as it is: check it before the next run`, 'other', null, 'wrote'],
    ['a decision file given a second name as its write fails, then another file put at its path as its removal reports EPERM', 'r30-2', decisionTrace, decided('r30-2'),
      (f) => failedWrite(f, secondName), putOther, 1,
      `cannot write decision file r30-2-1.json (ENOSPC); ${cannot('the part written')}, ${replaced}${still}, so it is left as it is and nothing is recorded: check it before the next run`, 'other', null, 'wrote'],
    ['the copy given a second name at the stats\' path as its write fails, then another file put at its path as its removal reports EPERM', 'r30-3', statsTrace, rated,
      (f) => failedWrite(f, secondName), putOther, 1,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${replaced}${still}, so it is left as it is and ${notThisRun}: check them before the next run`, 'other', 'wrote', null],
    ['the copy given a second name at the stats\' path as its rename fails, then another file put at its path as its removal reports EPERM', 'r30-4', statsTrace, rated,
      (f) => failedRename(f, (g, orig) => secondName(g, orig)), putOther, 1,
      `cannot replace qualification-stats.json (EXDEV), but the entry at the path of qualification-stats.json was the copy this run wrote when it was looked at, and ${cannot(tmpName)}, ${replaced}${still}, so it is left as it is: check them before the next run`, 'other', 'wrote', null],
    ['a decision file\'s append fails, another file is put at its path as its removal reports EPERM, and its link count cannot then be read', 'r30-5', decisionTrace, decided('r30-5'),
      (f) => ({ ...failedAppend(f, none), ...heldCount(f) }), (f) => { putOther(f); fstatArm = 2; }, 1,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r30-5-1.json')}, ${replaced}${uncounted}, so it is left as it is: check it before the next run`, 'other', null, null],
    // R30-2: the path names the file when looked at, and the file is removed before its count is read
    ['GPT\'s counterexample: the copy\'s write fails, its removal reports EPERM, and the copy is removed right after its path is looked at again', 'r30-6', statsTrace, rated,
      (f) => failedWrite(f, none), afterLook, 1,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${disagree}, so it is left as it is and ${notThisRun}: check them before the next run`, null, 'before', null],
    ['a decision file\'s append fails, its removal reports EPERM, and the file is removed right after its path is looked at again', 'r30-7', decisionTrace, decided('r30-7'),
      (f) => failedAppend(f, none), afterLook, 1,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r30-7-1.json')}, ${disagree}, so it is left as it is: check it before the next run`, null, null, null],
    ['the copy\'s rename fails, its removal reports EPERM, and the copy is removed right after its path is looked at again', 'r30-8', statsTrace, rated,
      (f) => failedRename(f, none), afterLook, 1,
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${cannot(tmpName)}, ${disagree}, so it is left as it is: check them before the next run`, null, 'before', null],
    // R30-1's class at the looks before the removal: writeNew (a failed write, and a write replaced as it was written)
    // and writeRecorded. The copy's case is the round-27 test's r27-1
    ['a decision file given a second name, then another file put at its path, as its write fails', 'r30-9', decisionTrace, decided('r30-9'),
      (f) => failedWrite(f, both), null, 0,
      `cannot write decision file r30-9-1.json (ENOSPC); the entry at the path of decision file r30-9-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded${still}: check it before the next run`, 'other', null, 'wrote'],
    ['a decision file given a second name, then another file put at its path, as it is written', 'r30-10', decisionTrace, decided('r30-10'),
      (f) => replacedWrite(f, both), null, 0,
      `cannot write decision file r30-10-1.json: another process replaced it as it was written, so it is left as it is and nothing is recorded${still}: check it before the next run`, 'other', null, 'wrote'],
    ['a decision file given a second name, then another file put at its path, as its ledger line\'s append fails', 'r30-11', decisionTrace, decided('r30-11'),
      (f) => failedAppend(f, both), null, 0,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; the entry at the path of decision file r30-11-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is${still}: check it before the next run`, 'other', null, 'wrote'],
    ['another file put at a decision file\'s path as its append fails, and its link count cannot then be read', 'r30-12', decisionTrace, decided('r30-12'),
      (f) => ({ ...failedAppend(f, (g) => { putOther(g); fstatArm = 2; }), ...heldCount(f) }), null, 0,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; the entry at the path of decision file r30-12-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is${uncounted}: check it before the next run`, 'other', null, null],
    // controls: another file put at the path, the file this run wrote left with no name: the messages as before
    ['the control: another file put at a decision file\'s path as its write fails', 'r30-13', decisionTrace, decided('r30-13'),
      (f) => failedWrite(f, putOther), null, 0,
      'cannot write decision file r30-13-1.json (ENOSPC); the entry at the path of decision file r30-13-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded', 'other', null, null],
    ['the control: another file put at a decision file\'s path as its append fails', 'r30-14', decisionTrace, decided('r30-14'),
      (f) => failedAppend(f, putOther), null, 0,
      'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; the entry at the path of decision file r30-14-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is', 'other', null, null]
  ]) {
    const f = make(id);
    const statsBefore = f.stats === null ? null : readFileSync(f.stats);
    const ledgerBefore = readFileSync(join(f.t, 'ledger.jsonl'));
    hits = 0;
    unlinks = 0;
    lstatRemove = false;
    fstatArm = 0;
    wrote = null;
    const all = {
      ...hooks(f),
      // this run's removal of the file's path: counted, atUnlink runs (as another process would), and the removal
      // reports EPERM without removing anything itself
      unlinkSync: (orig) => (q, ...rest) => {
        if (String(q) !== f.at) return orig(q, ...rest);
        unlinks += 1;
        if (wrote === null) wrote = readFileSync(f.at);
        atUnlink(f);
        throw fsError('EPERM');
      },
      // the look at the path once armed: it sees the file, which another process then removes before the count is read
      lstatSync: (orig) => (q, ...rest) => {
        if (!lstatRemove || String(q) !== f.at) return orig(q, ...rest);
        const st = orig(q, ...rest);
        lstatRemove = false;
        removeAsAnother(f.at);
        return st;
      }
    };
    const open = fds();
    assert.throws(() => withFs(all, () => operation(f.t)), { code: 4, message }, what);
    assert.ok(hits === 1 && unlinks === removes && !lstatRemove && fstatArm === 0, `${what}: the failure ran once, this run's removal ${removes} time(s), and the armed act was used`);
    const holds = (path, want) => (want === null ? !existsSync(path) : readFileSync(path).equals(want === 'wrote' ? wrote : want === 'other' ? other : statsBefore));
    assert.ok(wrote !== null && !wrote.equals(other) && (statsBefore === null || !wrote.equals(statsBefore)), `${what}: the file written can be told from the others`);
    assert.ok(holds(f.at, atNow), `${what}: the file's path holds what the case put there`);
    if (f.stats !== null) assert.ok(holds(f.stats, statsNow), `${what}: the stats hold what the case put there`);
    if (f.stats === null || sideNow !== null) assert.ok(holds(f.side, sideNow), `${what}: the second name holds what the case put there`);
    assert.ok(!existsSync(`${f.side}.other`), `${what}: the other file was moved to the path`);
    assert.ok(readFileSync(join(f.t, 'ledger.jsonl')).equals(ledgerBefore), `${what}: the ledger is as it was`);
    assert.ok(!existsSync(join(f.t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 31, reproduced at 8d56d5d. R31-1: after a failed removal, a look that found the path naming
// the file this run wrote and a link count of 1 read after it were taken for one state, and the lead was told to remove
// the file ("remove it, then run the command again"; a decision file was said to stand without its ledger line), though
// another process could have moved the file to a second name and put another at its path between the two: the lead was
// then told to remove that other file, and the decision stood unrecorded under its second name (GPT's counterexample). A
// count above 1 was said to be "another directory entry besides its path", which the same moves make false. The same
// class stood after an uncertain append: "remove it only if no whole line of ledger.jsonl records it", from one look,
// with no word of a second name. Now each message says what each look showed, and when, and the lead is told to remove
// the file only if its path still names the file this run wrote, with no other name, and otherwise to check it: a file
// still at its path with one name is given the same message, as the run cannot tell the two apart. R31-2: after a whole
// line was written and could not be cut, a path found not to name the file this run wrote was said to leave the line
// "without the file this run wrote", though a link put at the path could lead to the file under a second name. Now the
// entry at the path is said not to be the file this run wrote, and the line is said to stand without that file only
// where the file has no name left (the sixth break test's H2 test)
test('GPT review of #193, round 31 (R31-1, R31-2): the lead is told to remove a file this run wrote only if its path still names it with no other name, and an entry at its path is not taken for the file it leads to', () => {
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const fds = openFds;
  const statsTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, at: join(t, tmpName), stats: join(t, 'qualification-stats.json'), side: join(t, 'second-name'), side2: join(t, 'third-name') };
  };
  // a decision file's other names are made in decisions/, where categoryMap reads them
  const decisionTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    return { t, at: join(t, 'decisions', `${id}-1.json`), stats: null, side: join(t, 'decisions', 'second-name.json'), side2: join(t, 'decisions', 'third-name.json') };
  };
  const rated = (t) => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
  const decided = (id) => (t) => run(req({ taskId: id }), { traceDir: t });
  const other = Buffer.from('another process\'s file\n');
  const notThisRun = 'qualification-stats.json was not replaced by this run';
  const cannot = (name) => `${name} could not be removed (EPERM)`;
  const one = 'and its path named the file this run wrote when it was looked at, and the file had one directory entry when its link count was then read';
  const many = 'and its path named the file this run wrote when it was looked at, and the file had more than one directory entry when its link count was then read';
  const ifOurs = 'if its path still names the file this run wrote, with no other name,';
  const uncertain = 'cannot append to ledger.jsonl (ENOSPC); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run';
  const wholeLine = 'cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run';
  // another process's acts, captured before the hooks: not this run's
  const { renameSync: rename, linkSync: link, writeFileSync: write, symlinkSync: symlink } = FS;
  let hits = 0;
  let unlinks = 0;
  let armed = null;
  let wrote = null;
  const keep = (f) => { if (wrote === null) wrote = readFileSync(f.at); };
  const putOther = (f) => { keep(f); write(`${f.side}.other`, other); rename(`${f.side}.other`, f.at); };
  // the file moved to a second name (over the stats for the copy) and another file put at its path: one name left
  const moveAway = (f) => { keep(f); rename(f.at, f.stats ?? f.side); putOther(f); };
  // the file given two other names and another file put at its path: two names left, neither at its path
  const twoAway = (f) => { keep(f); link(f.at, f.side); link(f.at, f.side2); putOther(f); };
  // the file given a second name beside its path
  const secondName = (f) => { keep(f); link(f.at, f.side); };
  // the file moved to a second name and a link to it put at its path
  const linkedAway = (f) => { keep(f); rename(f.at, f.side); symlink(f.side, f.at); };
  // arms act for right after the next look at the file's path (unremoved's lstat): between the look and the count
  const afterLook = (act) => () => { armed = act; };
  const failedWrite = (f) => onFds(f.at, (flags) => flags === 'wx', { writeFileSync: (orig) => (fd, ...rest) => {
    orig(fd, ...rest);
    hits += 1;
    throw fsError('ENOSPC');
  } });
  const failedRename = (f) => ({ renameSync: (orig) => (from, ...rest) => {
    if (String(from) !== f.at) return orig(from, ...rest);
    hits += 1;
    throw fsError('EXDEV');
  } });
  const failedAppend = () => ({ appendFileSync: () => () => { hits += 1; throw fsError('ENOSPC'); } });
  // part of the line written and the cut failing (uncertain), or the whole line written and the cut failing (whole): act
  // runs as the append fails
  const partAppend = (f, act) => ({ appendFileSync: (orig) => (fd, text) => { orig(fd, String(text).slice(0, 10)); hits += 1; act(f); throw fsError('ENOSPC'); }, ftruncateSync: failing('EPERM') });
  const wholeAppend = (f, act) => ({ appendFileSync: (orig) => (fd, text) => { orig(fd, text); hits += 1; act(f); throw fsError('EIO'); }, ftruncateSync: failing('EPERM') });
  // each case: the failure; then, where removes is 1, this run's removal of the file's path, which reports EPERM without
  // removing anything, and atUnlink arms what another process does right after the path is looked at again. ledger is
  // what the ledger holds after: 'same', 'part' (10 bytes more) or 'whole' (one whole line more)
  for (const [what, id, make, operation, hooks, atUnlink, removes, message, atNow, statsNow, sideNow, side2Now, ledger] of [
    // R31-1, after a failed removal: the file moved away between the look at its path and the count
    ['GPT\'s counterexample: a decision file\'s append fails, its removal reports EPERM, and right after its path is looked at again the file is moved to a second name and another file put at its path', 'r31-1', decisionTrace, decided('r31-1'),
      failedAppend, afterLook(moveAway), 1,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r31-1-1.json')}, ${one}: ${ifOurs} remove it only if no whole line of ledger.jsonl records it, then run the command again; otherwise check it before the next run`, 'other', null, 'wrote', null, 'same'],
    ['a decision file\'s append fails, its removal reports EPERM, and right after its path is looked at again the file is given two other names and another file put at its path', 'r31-2', decisionTrace, decided('r31-2'),
      failedAppend, afterLook(twoAway), 1,
      `cannot append to ledger.jsonl (ENOSPC); ledger.jsonl was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run; ${cannot('decision file r31-2-1.json')}, ${many}, so it is left as it is: check it before the next run`, 'other', null, 'wrote', 'wrote', 'same'],
    ['a decision file\'s write fails, its removal reports EPERM, and right after its path is looked at again the file is moved to a second name and another file put at its path', 'r31-3', decisionTrace, decided('r31-3'),
      failedWrite, afterLook(moveAway), 1,
      `cannot write decision file r31-3-1.json (ENOSPC); ${cannot('the part written')}, ${one}: ${ifOurs} remove it, then run the command again; otherwise check it before the next run`, 'other', null, 'wrote', null, 'same'],
    ['the copy\'s write fails, its removal reports EPERM, and right after its path is looked at again the copy is moved over the stats and another file put at its path', 'r31-4', statsTrace, rated,
      failedWrite, afterLook(moveAway), 1,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${one}: ${ifOurs} remove it, then run the command again; otherwise check them before the next run`, 'other', 'wrote', null, null, 'same'],
    ['the copy\'s rename fails, its removal reports EPERM, and right after its path is looked at again the copy is moved over the stats and another file put at its path', 'r31-5', statsTrace, rated,
      failedRename, afterLook(moveAway), 1,
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${cannot(tmpName)}, ${one}: ${ifOurs} remove it, and check qualification-stats.json before the next run; otherwise check them before the next run`, 'other', 'wrote', null, null, 'same'],
    ['the copy\'s write fails, its removal reports EPERM, and right after its path is looked at again the copy is given two other names and another file put at its path', 'r31-6', statsTrace, rated,
      failedWrite, afterLook(twoAway), 1,
      `cannot write ${tmpName} (ENOSPC); ${cannot('the part written')}, ${many}, so it is left as it is and ${notThisRun}: check them before the next run`, 'other', 'before', 'wrote', 'wrote', 'same'],
    // R31-1's class after an uncertain append: the file kept, with a second name
    ['a decision file given a second name as its ledger line\'s append writes part of the line and the cut fails', 'r31-7', decisionTrace, decided('r31-7'),
      (f) => partAppend(f, secondName), null, 0,
      `${uncertain}; decision file r31-7-1.json is kept: ${ifOurs} remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run`, 'wrote', null, 'wrote', null, 'part'],
    // R31-2: the whole line stands, and a link put at the path leads to the file this run wrote under its second name
    ['a decision file moved to a second name, and a link to it put at its path, as its ledger line\'s append writes the whole line and the cut fails', 'r31-8', decisionTrace, decided('r31-8'),
      (f) => wholeAppend(f, linkedAway), null, 0,
      `${wholeLine}; the entry at the path of decision file r31-8-1.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is, but the file this run wrote still has a directory entry: check it before the next run`, 'link', null, 'wrote', null, 'whole']
  ]) {
    const f = make(id);
    const statsBefore = f.stats === null ? null : readFileSync(f.stats);
    const ledgerBefore = readFileSync(join(f.t, 'ledger.jsonl'));
    const linesBefore = readLedger(f.t).length;
    hits = 0;
    unlinks = 0;
    armed = null;
    wrote = null;
    const all = {
      ...hooks(f),
      // this run's removal of the file's path: counted, atUnlink arms what another process does, and the removal reports
      // EPERM without removing anything itself
      unlinkSync: (orig) => (q, ...rest) => {
        if (String(q) !== f.at) return orig(q, ...rest);
        unlinks += 1;
        keep(f);
        atUnlink(f);
        throw fsError('EPERM');
      },
      // the look at the path once armed: it sees the file this run wrote, and another process then acts before the count
      lstatSync: (orig) => (q, ...rest) => {
        const st = orig(q, ...rest);
        if (armed !== null && String(q) === f.at) {
          const act = armed;
          armed = null;
          act(f);
        }
        return st;
      }
    };
    const open = fds();
    assert.throws(() => withFs(all, () => operation(f.t)), { code: 4, message }, what);
    assert.ok(hits === 1 && unlinks === removes && armed === null, `${what}: the failure ran once, this run's removal ${removes} time(s), and the armed act was used`);
    assert.ok(wrote !== null && !wrote.equals(other) && (statsBefore === null || !wrote.equals(statsBefore)), `${what}: the file written can be told from the others`);
    const holds = (path, want) => (want === null ? !existsSync(path)
      : want === 'link' ? FS.lstatSync(path).isSymbolicLink() && readFileSync(path).equals(wrote)
        : readFileSync(path).equals(want === 'wrote' ? wrote : want === 'other' ? other : statsBefore));
    assert.ok(holds(f.at, atNow), `${what}: the file's path holds what the case put there`);
    if (f.stats !== null) assert.ok(holds(f.stats, statsNow), `${what}: the stats hold what the case put there`);
    assert.ok(holds(f.side, sideNow), `${what}: the second name holds what the case put there`);
    assert.ok(holds(f.side2, side2Now), `${what}: the third name holds what the case put there`);
    assert.ok(!existsSync(`${f.side}.other`), `${what}: the other file was moved to the path`);
    const ledgerNow = readFileSync(join(f.t, 'ledger.jsonl'));
    assert.ok(ledger === 'same' ? ledgerNow.equals(ledgerBefore)
      : ledgerNow.subarray(0, ledgerBefore.length).equals(ledgerBefore) && (ledger === 'part' ? ledgerNow.length === ledgerBefore.length + 10
        : ledgerNow.toString('utf8').endsWith('\n') && readLedger(f.t).length === linesBefore + 1), `${what}: the ledger holds what the case left (${ledger})`);
    assert.ok(!existsSync(join(f.t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  }
});
// GPT review of #193, round 32, reproduced at da0104c. R32-1: an append that wrote its whole line, could not cut it off
// and read it back whole said the line "stands" and the decision file was "kept with it", and asked for no check, though
// another process could cut the line off after the read-back: the decision file then stood without its line, and the
// message asked for nothing (GPT's counterexample). A usage reading was said to stand the same way. Now the message says
// the file held the line when it was read back, and the decision file's path named it when it was looked at, and asks
// for both to be checked; with the decision file also moved to a second name, its path is said to have been found
// empty, and nothing is said of the line but what the read-back showed. R32-2: after a failed rename, an entry at the stats' path that was a link to the copy under a
// second name was said to show "qualification-stats.json is not the copy this run wrote", though reading it gives the
// copy (GPT's counterexample), and so was an entry at the copy's own path before the rename. Now the entry at the path is
// said not to be the copy, as writeRecorded says of a decision file's (round 31: R31-2). The same class in a failed
// append's undo: a store this run created, moved to a second name with a link to it put at its path, was said no longer
// to be the file this run appended to; the entry at its path is now said not to have been that file when it was looked at
test('GPT review of #193, round 32 (R32-1, R32-2): a whole line read back is said as what the read-back showed and is checked with its file; an entry at the stats\' path, the copy\'s or a new store\'s is not taken for the file it leads to', () => {
  // another process's acts, captured before the hooks: not this run's
  const { openSync: openFile, ftruncateSync: cutFile, closeSync: closeFile, renameSync: rename, symlinkSync: symlink, rmSync: remove } = FS;
  // truncateSync goes through FS.ftruncateSync, which the case hooks: the other process cuts through its own descriptor
  const truncate = (path, size) => {
    const fd = openFile(path, 'r+');
    try { cutFile(fd, size); } finally { closeFile(fd); }
  };
  const fds = openFds;
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  const released = (t, open, what) => {
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  };
  // R32-1: the whole line written and the cut failing; right after the read-back, at the next fstat (names' look at the
  // descriptor), another process cuts the file back to what it held, keeping its inode
  let cuts = 0;
  const cutAfterReadBack = (path, size, also) => {
    let armed = false;
    return {
      appendFileSync: (orig) => (fd, text) => { orig(fd, text); throw fsError('EIO'); },
      ftruncateSync: () => () => { armed = true; throw fsError('EPERM'); },
      fstatSync: (orig) => (fd, ...rest) => {
        if (armed) {
          armed = false;
          truncate(path, size);
          also();
          cuts += 1;
        }
        return orig(fd, ...rest);
      }
    };
  };
  const decision = (id) => (t) => {
    run(req({ taskId: id }), { traceDir: t });
    return { store: join(t, 'ledger.jsonl'), file: join(t, 'decisions', `${id}-2.json`), side: join(t, 'second-name') };
  };
  const decide = (id) => (t) => run(req({ taskId: id, now: '2026-10-17T19:30:00Z' }), { traceDir: t });
  const wholeLine = 'cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run';
  for (const [what, id, setup, operation, message, moved] of [
    ['GPT\'s counterexample: a decision file\'s whole line written, the cut failing, and the line cut off by another process after the read-back',
      'r32-1', decision('r32-1'), decide('r32-1'),
      `${wholeLine}; decision file r32-1-2.json is kept for that line, and its path named the file this run wrote when it was looked at: check it before the next run`,
      false],
    ['a decision file\'s whole line written, the cut failing, and, after the read-back, the line cut off and the decision file moved to a second name',
      'r32-4', decision('r32-4'), decide('r32-4'),
      `${wholeLine}; decision file r32-4-2.json was not at its path when it was looked at, but still has a directory entry, so it is left as it is: check it before the next run`,
      true],
    ['a usage reading\'s whole line written, the cut failing, and the line cut off by another process after the read-back',
      null, (t) => { route.recordUsage(reading, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: NOW }); return { store: join(t, 'usage.jsonl'), file: null }; },
      (t) => route.recordUsage(reading, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: '2026-10-17T19:05:00Z' }),
      'cannot append to usage.jsonl (EIO); the whole line was written, and usage.jsonl held it when it was read back after this run tried to cut it off: check it before the next run',
      false]
  ]) {
    const t = tmp();
    const { store, file, side } = setup(t);
    const before = readFileSync(store);
    cuts = 0;
    const open = fds();
    const also = moved ? () => rename(file, side) : () => {};
    assert.throws(() => withFs(cutAfterReadBack(store, before.length, also), () => operation(t)), { code: 4, message }, what);
    assert.equal(cuts, 1, `${what}: the line was cut off once, after the read-back`);
    assert.ok(readFileSync(store).equals(before), `${what}: the file holds what it held before, without the line`);
    if (moved) {
      assert.ok(!existsSync(file), `${what}: nothing stands at the decision file's path`);
      assert.ok(readFileSync(side, 'utf8').includes(`"${id}"`), `${what}: the second name holds the decision file, without its line`);
    } else if (file !== null) assert.ok(readFileSync(file, 'utf8').includes(`"${id}"`), `${what}: the decision file stands at its path, without its line`);
    released(t, open, what);
  }
  // R32-1 and R32-2's class, in the undo of a failed append: a store this run created is looked at by its entry, and a
  // link put there, leading to that store under a second name, is not it. The message says the entry was not the file
  // this run appended to when it was looked at; before, the store was said no longer to be that file, though reading it
  // gives that file
  let linked = 0;
  const linkAfterWrite = (path, side) => ({
    appendFileSync: (orig) => (fd, text) => {
      orig(fd, text);
      rename(path, side);
      symlink(side, path);
      linked += 1;
      throw fsError('EIO');
    }
  });
  const entryNot = (store) => `cannot append to ${store} (EIO); the entry at the path of ${store} was not the file this run appended to when it was looked at (another process put it there meanwhile), and was left as it is: check it before the next run`;
  for (const [what, store, operation, message, file] of [
    ['a new usage.jsonl moved to a second name, and a link to it put at its path, after the line is written', 'usage.jsonl',
      (t) => route.recordUsage(reading, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: NOW }), entryNot('usage.jsonl'), null],
    ['a new ledger moved to a second name, and a link to it put at its path, after the line is written', 'ledger.jsonl',
      (t) => run(req({ taskId: 'r32-5' }), { traceDir: t }),
      `${entryNot('ledger.jsonl')}; decision file r32-5-1.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run`,
      'r32-5-1.json']
  ]) {
    const t = join(tmp(), 'fresh');
    const path = join(t, store);
    const side = join(t, `second-${store}`);
    linked = 0;
    const open = fds();
    assert.throws(() => withFs(linkAfterWrite(path, side), () => operation(t)), { code: 4, message }, what);
    assert.equal(linked, 1, `${what}: the store was moved and linked once, after the line was written`);
    assert.ok(FS.lstatSync(path).isSymbolicLink() && FS.statSync(path).ino === FS.statSync(side).ino, `${what}: a link at the path leads to the file this run appended to`);
    assert.equal(readFileSync(side).length, 0, `${what}: the line this run wrote was cut off the file it was appended to`);
    if (file !== null) assert.ok(readFileSync(join(t, 'decisions', file), 'utf8').includes('"r32-5"'), `${what}: the decision file is kept at its path`);
    released(t, open, what);
  }
  // R32-2: the copy moved to a second name and a link to it put at a path, the stats' as the rename fails, or the copy's
  // own after its write (the close of its 'wx' descriptor), before the rename
  const statsTrace = (id) => {
    const t = tmp();
    run(req({ taskId: `${id}-0` }), { traceDir: t });
    rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
    run(req({ taskId: `${id}-1` }), { traceDir: t });
    return { t, at: join(t, tmpName), stats: join(t, 'qualification-stats.json'), side: join(t, 'second-name') };
  };
  let wrote = null;
  let acts = 0;
  let renames = 0;
  const keep = (f) => { wrote = readFileSync(f.at); acts += 1; };
  for (const [what, id, hooks, message, statsNow] of [
    ['GPT\'s counterexample: the copy\'s rename fails, and as it fails the copy is moved to a second name and a link to it put at the stats\' path', 'r32-2',
      (f) => ({ renameSync: (orig) => (from, ...rest) => {
        if (String(from) !== f.at) return orig(from, ...rest);
        renames += 1;
        keep(f);
        rename(f.at, f.side);
        remove(f.stats);
        symlink(f.side, f.stats);
        throw fsError('EXDEV');
      } }),
      `cannot replace qualification-stats.json (EXDEV), and whether the rename took effect is not known: the entry at the path of qualification-stats.json was not the copy this run wrote when it was looked at, and ${tmpName} was not at its path when it was looked at, but still has a directory entry, so it is left as it is: check them before the next run`,
      'link'],
    ['the copy moved to a second name, and a link to it put at its own path, after its write and before its rename', 'r32-3',
      (f) => ({
        ...onFds(f.at, (flags) => flags === 'wx', { closeSync: (orig) => (fd, ...rest) => {
          orig(fd, ...rest);
          keep(f);
          rename(f.at, f.side);
          symlink(f.side, f.at);
        } }),
        renameSync: (orig) => (from, ...rest) => {
          if (String(from) === f.at) renames += 1;
          return orig(from, ...rest);
        }
      }),
      `cannot replace qualification-stats.json: the entry at the path of ${tmpName} was not the copy this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is, and qualification-stats.json was not replaced by this run: check them before the next run`,
      'before']
  ]) {
    const f = statsTrace(id);
    const statsBefore = readFileSync(f.stats);
    wrote = null;
    acts = 0;
    renames = 0;
    const open = fds();
    assert.throws(() => withFs(hooks(f), () => rate({ traceDir: f.t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message }, what);
    assert.ok(acts === 1 && renames === (statsNow === 'link' ? 1 : 0), `${what}: the act ran once, and the copy's rename ran as the case says`);
    assert.ok(wrote !== null && !wrote.equals(statsBefore), `${what}: the copy can be told from the stats`);
    assert.ok(readFileSync(f.side).equals(wrote), `${what}: the second name holds the copy`);
    const linkAt = statsNow === 'link' ? f.stats : f.at;
    assert.ok(FS.lstatSync(linkAt).isSymbolicLink() && readFileSync(linkAt).equals(wrote), `${what}: a link leading to the copy stands at the path`);
    if (statsNow === 'link') assert.ok(!existsSync(f.at), `${what}: nothing stands at the copy's path`);
    else assert.ok(readFileSync(f.stats).equals(statsBefore), `${what}: the stats are as they were`);
    released(f.t, open, what);
  }
});

// GPT review of #193, round 33, reproduced at 0ea94d2. R33-1, the inverse of R32-1: an append that wrote its whole line
// and failed, whose cut worked and whose read-back showed the file as it was, was undone; another process then wrote the
// line back to the same file before the look at its path (GPT's counterexample), or, to a store this run created and
// removed again, after the look. The decision file was removed again, and the message said nothing is recorded, though
// the ledger held the record. Now the message says what the read-back and the look showed when they were made, and asks
// for the store to be checked; the decision file is still removed, and nothing is said to be recorded. R33-2: a decision
// file or qualification-stats.json's copy moved to a second name after its write, with a link to it put at its path, was
// said to have been replaced by another process, though its path still led to the file this run wrote (GPT's
// counterexample, on the copy). Now the entry at its path is said not to have been that file when it was looked at, as
// replaceWhole says of the copy's (round 32: R32-2)
test('GPT review of #193, round 33 (R33-1, R33-2): an undone append is said as what its read-back and look showed, with its store to be checked; a link put at a new file\'s path is not said to replace it', () => {
  // another process's acts, captured before the hooks: not this run's
  const { openSync: openFile, writeSync: writeFile, closeSync: closeFile, renameSync: rename, symlinkSync: symlink } = FS;
  const appendAsAnother = (path, text) => {
    const fd = openFile(path, 'a');
    try { writeFile(fd, text); } finally { closeFile(fd); }
  };
  const fds = openFds;
  const reading = { windows: { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } } };
  const released = (t, open, what) => {
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(fds(), open, `${what}: no descriptor is left open`);
  };
  const readBack = (store) => `; ${store} was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run`;
  // R33-1: the whole line written, the append reporting EIO, and the cut working. Another process writes the line back
  // to the same file at the next fstat after the cut (names' look at the descriptor, before the look at its path), or,
  // to a store this run created and removed again, as this run closes its descriptor, after the look
  let line = null;
  let acts = 0;
  const writtenBack = (path, created) => {
    let armed = false;
    let appended = null;
    return {
      appendFileSync: (orig) => (fd, text) => { orig(fd, text); line = String(text); appended = fd; throw fsError('EIO'); },
      ftruncateSync: (orig) => (fd, ...rest) => { orig(fd, ...rest); if (fd === appended && !created) armed = true; },
      fstatSync: (orig) => (fd, ...rest) => {
        if (armed) { armed = false; appendAsAnother(path, line); acts += 1; }
        return orig(fd, ...rest);
      },
      closeSync: (orig) => (fd, ...rest) => {
        const r = orig(fd, ...rest);
        if (fd === appended) {
          appended = null;
          if (created) { appendAsAnother(path, line); acts += 1; }
        }
        return r;
      }
    };
  };
  const decision = (id) => (t) => {
    run(req({ taskId: id }), { traceDir: t });
    return { store: join(t, 'ledger.jsonl'), file: join(t, 'decisions', `${id}-2.json`) };
  };
  for (const [what, id, created, setup, operation, message] of [
    ['GPT\'s counterexample: a decision\'s line written whole, the append failing and the line cut off, and the line written back to the same ledger before the look at its path',
      'r33-1', false, decision('r33-1'), (t) => run(req({ taskId: 'r33-1', now: '2026-10-17T19:30:00Z' }), { traceDir: t }),
      `cannot append to ledger.jsonl (EIO)${readBack('ledger.jsonl')}; decision file r33-1-2.json was removed again`],
    ['a usage reading\'s line written whole, the append failing and the line cut off, and the line written back to the same usage.jsonl before the look at its path',
      null, false, (t) => { route.recordUsage(reading, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: NOW }); return { store: join(t, 'usage.jsonl'), file: null }; },
      (t) => route.recordUsage(reading, { traceDir: t, policyPath: USAGE_POLICY_PATH, now: '2026-10-17T19:05:00Z' }),
      `cannot append to usage.jsonl (EIO)${readBack('usage.jsonl')}`],
    ['a new ledger\'s line written whole, the append failing, the ledger removed again, and the line written to a ledger at its path after the look',
      'r33-3', true, (t) => ({ store: join(t, 'ledger.jsonl'), file: join(t, 'decisions', 'r33-3-1.json') }),
      (t) => run(req({ taskId: 'r33-3' }), { traceDir: t }),
      'cannot append to ledger.jsonl (EIO); nothing stood at the path of ledger.jsonl, which this run created, when it was looked at: check it before the next run; decision file r33-3-1.json was removed again']
  ]) {
    const t = created ? join(tmp(), 'fresh') : tmp();
    const { store, file } = setup(t);
    const before = created ? '' : readFileSync(store, 'utf8');
    line = null;
    acts = 0;
    const open = fds();
    assert.throws(() => withFs(writtenBack(store, created), () => operation(t)), { code: 4, message }, what);
    assert.equal(acts, 1, `${what}: the line was written back once`);
    assert.ok(line !== null && line.endsWith('\n') && (id === null || line.includes(`"${id}"`)), `${what}: this run's whole line was written`);
    assert.equal(readFileSync(store, 'utf8'), `${before}${line}`, `${what}: the store holds what it held before and the line this run wrote`);
    if (file !== null) assert.ok(!existsSync(file), `${what}: the decision file was removed, though the ledger holds its line`);
    released(t, open, what);
  }
  // a new ledger moved to a second name after its line is written, before the look at its path: the look finds nothing
  // there, which is what is said, with the ledger to be checked; the second name holds the file this run created, its
  // line cut off through the descriptor
  {
    const what = 'a new ledger moved to a second name after its line is written';
    const t = join(tmp(), 'fresh');
    const path = join(t, 'ledger.jsonl');
    const side = join(t, 'second-ledger');
    let movedAway = 0;
    const open = fds();
    const away = { appendFileSync: (orig) => (fd, text) => { orig(fd, text); rename(path, side); movedAway += 1; throw fsError('EIO'); } };
    assert.throws(() => withFs(away, () => run(req({ taskId: 'r33-6' }), { traceDir: t })),
      { code: 4, message: 'cannot append to ledger.jsonl (EIO); nothing stood at the path of ledger.jsonl, which this run created, when it was looked at: check it before the next run; decision file r33-6-1.json was removed again' }, what);
    assert.equal(movedAway, 1, `${what}: the ledger was moved once, after the line was written`);
    assert.ok(!existsSync(path), `${what}: nothing stands at the ledger's path`);
    assert.equal(readFileSync(side).length, 0, `${what}: the second name holds the new ledger, its line cut off`);
    assert.ok(!existsSync(join(t, 'decisions', 'r33-6-1.json')), `${what}: the decision file was removed`);
    released(t, open, what);
  }
  // after an undo, a decision file whose look cannot be made (the second lstat of its path; the first is its write's) is
  // left as it was when looked at, to be checked, and nothing is said to be recorded
  {
    const what = 'an undone append, and the look at the decision file failing';
    const t = tmp();
    run(req({ taskId: 'r33-7' }), { traceDir: t });
    const store = join(t, 'ledger.jsonl');
    const before = readFileSync(store);
    const file = join(t, 'decisions', 'r33-7-2.json');
    let seen = 0;
    let looked = null;
    const hooks = {
      appendFileSync: (orig) => (fd, text) => { orig(fd, text); throw fsError('EIO'); },
      lstatSync: (orig) => (p, ...rest) => {
        if (String(p) === file && ++seen === 2) { looked = readFileSync(file); throw fsError('EIO'); }
        return orig(p, ...rest);
      }
    };
    const open = fds();
    assert.throws(() => withFs(hooks, () => run(req({ taskId: 'r33-7', now: '2026-10-17T19:30:00Z' }), { traceDir: t })),
      { code: 4, message: `cannot append to ledger.jsonl (EIO)${readBack('ledger.jsonl')}; whether decision file r33-7-2.json is still the file this run wrote could not be checked (EIO), so it is left as it is: check it before the next run` }, what);
    assert.ok(looked !== null && looked.includes('"r33-7"') && readFileSync(file).equals(looked), `${what}: the decision file is left as it was when looked at`);
    assert.ok(readFileSync(store).equals(before), `${what}: the ledger as it was, the line cut off`);
    released(t, open, what);
  }
  // after an undo, a decision file another process removed before the look at its path (its descriptor then shows no name
  // left) is said to be gone, and nothing is said to be recorded
  {
    const what = 'an undone append, and the decision file removed by another process before its look';
    const t = tmp();
    run(req({ taskId: 'r33-8' }), { traceDir: t });
    const store = join(t, 'ledger.jsonl');
    const before = readFileSync(store);
    const file = join(t, 'decisions', 'r33-8-2.json');
    const removeAsAnother = FS.rmSync;
    let removedByAnother = 0;
    const hooks = { appendFileSync: (orig) => (fd, text) => { orig(fd, text); removeAsAnother(file); removedByAnother += 1; throw fsError('EIO'); } };
    const open = fds();
    assert.throws(() => withFs(hooks, () => run(req({ taskId: 'r33-8', now: '2026-10-17T19:30:00Z' }), { traceDir: t })),
      { code: 4, message: `cannot append to ledger.jsonl (EIO)${readBack('ledger.jsonl')}; decision file r33-8-2.json is gone (another process removed it meanwhile)` }, what);
    assert.equal(removedByAnother, 1, `${what}: the decision file was removed once, as the append failed`);
    assert.ok(!existsSync(file), `${what}: nothing stands at the decision file's path`);
    assert.ok(readFileSync(store).equals(before), `${what}: the ledger as it was, the line cut off`);
    released(t, open, what);
  }
  // R33-2: after a new file's write, before the look at its path, another process moves it to a second name and puts a
  // link to it at its path: the path still leads to the file this run wrote, and it is not said to be replaced
  let moved = 0;
  const linkAfterWrite = (path, side) => onFds(path, (flags) => flags === 'wx', {
    writeFileSync: (orig) => (fd, ...rest) => {
      orig(fd, ...rest);
      rename(path, side);
      symlink(side, path);
      moved += 1;
    }
  });
  const tmpName = `qualification-stats.json.${process.pid}.tmp`;
  for (const [what, id, setup, operation, message] of [
    ['GPT\'s counterexample: qualification-stats.json\'s copy moved to a second name, and a link to it put at its path, after its write', 'r33-4',
      (t) => {
        run(req({ taskId: 'r33-4-0' }), { traceDir: t });
        rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
        run(req({ taskId: 'r33-4-1' }), { traceDir: t });
        return { path: join(t, tmpName), kept: join(t, 'qualification-stats.json') };
      },
      (t) => rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW }),
      `cannot write ${tmpName}; the entry at the path of ${tmpName} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and qualification-stats.json was not replaced by this run, but the file this run wrote still has a directory entry: check them before the next run`],
    ['a decision file moved to a second name, and a link to it put at its path, after its write', 'r33-5',
      (t) => {
        run(req({ taskId: 'r33-5' }), { traceDir: t });
        return { path: join(t, 'decisions', 'r33-5-2.json'), kept: join(t, 'ledger.jsonl') };
      },
      (t) => run(req({ taskId: 'r33-5', now: '2026-10-17T19:30:00Z' }), { traceDir: t }),
      'cannot write decision file r33-5-2.json; the entry at the path of decision file r33-5-2.json was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is and nothing is recorded, but the file this run wrote still has a directory entry: check it before the next run']
  ]) {
    const t = tmp();
    const { path, kept } = setup(t);
    const side = join(t, 'second-name');
    const keptBefore = readFileSync(kept);
    moved = 0;
    const open = fds();
    assert.throws(() => withFs(linkAfterWrite(path, side), () => operation(t)), { code: 4, message }, what);
    assert.equal(moved, 1, `${what}: the file was moved and linked once, after its write`);
    assert.ok(FS.lstatSync(path).isSymbolicLink() && FS.statSync(path).ino === FS.statSync(side).ino, `${what}: a link at the path leads to the file this run wrote`);
    const wrote = readFileSync(side, 'utf8');
    assert.ok(id === 'r33-4' ? wrote !== keptBefore.toString('utf8') && JSON.parse(wrote) !== null : wrote.includes('"r33-5"'), `${what}: the second name holds the file this run wrote`);
    assert.ok(readFileSync(kept).equals(keptBefore), `${what}: ${id === 'r33-4' ? 'the stats are' : 'the ledger is'} as before`);
    released(t, open, what);
  }
});

// H14, H15: the wait for a held lock is bounded whatever a library caller passes and however the wall clock moves. Before,
// a wait of NaN or '50' never ended (Atomics.wait reads NaN as forever; Date.now() + '50' is a string), and a wall clock
// stepped back an hour stretched a 100 ms wait by that hour. Each case runs in a child, so one that never ends is killed
// and fails rather than hanging the suite
test('second break test of #193 (H14, H15): the wait for a held lock is a finite number of milliseconds, 0 or more, measured on the monotonic clock', () => {
  const trace = tmp();
  writeFileSync(join(trace, 'route.lock'), `${JSON.stringify({ pid: 999999, command: 'decide', since: NOW, owner: 'x' })}\n`);
  const waited = (wait, stepBack) => spawnSync(process.execPath, ['--input-type=module', '-e', `
    const { status } = await import(${JSON.stringify(ROUTE)});
    if (${stepBack}) { const real = Date.now; let n = 0; Date.now = () => (++n > 2 ? real() - 3600000 : real()); }
    const t0 = performance.now();
    try { status('bt-14', { traceDir: ${JSON.stringify(trace)}, policyPath: ${JSON.stringify(POLICY_PATH)}, lockWaitMs: ${wait} }); console.log('returned'); }
    catch (e) { console.log(e.code, Math.round(performance.now() - t0) < 3000 ? 'soon' : 'late', e.message.slice(0, 34)); }
  `], { encoding: 'utf8', timeout: 8000 });
  for (const wait of ['NaN', "'50'", '-1', 'Infinity', 'null']) {
    const r = waited(wait, false);
    assert.equal(r.signal, null, `lockWaitMs ${wait}: ended`);
    assert.equal(r.stdout, '2 soon lockWaitMs must be a finite number\n', `lockWaitMs ${wait}: ${r.stderr}`);
  }
  for (const [wait, stepBack] of [['50', false], ['100', true], ['0', false]]) {
    const r = waited(wait, stepBack);
    assert.equal(r.signal, null, `lockWaitMs ${wait}${stepBack ? ', the clock stepped back' : ''}: ended`);
    assert.equal(r.stdout, '4 soon the trace is locked by another run\n', `${wait}: ${r.stderr}`);
  }
  assert.ok(existsSync(join(trace, 'route.lock')), 'the stale lock is left');
});

test('Gate 3: a loaded frozen copy edited in memory is read structurally; the content decides, at every decision (break test of #193: H12)', () => {
  const p = loadPolicy(HP9_POLICY_PATH);
  assert.equal(route.archivedTextRule(p), true);
  p['verification-contracts'] = {};
  assert.equal(route.archivedTextRule(p), false, 'contracts added');
  delete p['verification-contracts'];
  assert.equal(route.archivedTextRule(p), true, 'the frozen content again');
  p.economics['direct-max-tokens'] += 1;
  assert.equal(route.archivedTextRule(p), false, 'an edited field');
});

// the adapter is Node built-ins only, so it holds the patterns of tools/check_secrets.py as their Python sources and
// translates them; this pins the sources to the module and the translation to Python's own matching
test('Gate 1: the credential patterns are tools/check_secrets.py\'s - the same names and Python sources in the same order; on a corpus of edge cases each matches wherever Python\'s does, and beyond it only next to a non-ASCII letter or digit (listed)', () => {
  const py = (code, input = '') => {
    const r = spawnSync('python3', ['-I', '-c', code, join(HERE, '..', '..', 'tools')], { encoding: 'utf8', input });
    assert.equal(r.status, 0, `python3 is required for this check (CONTRIBUTING.md): ${r.error ?? r.stderr}`);
    return JSON.parse(r.stdout);
  };
  const load = 'import sys, json; sys.path.insert(0, sys.argv[1]); import check_secrets as c; P = c.PATTERNS';
  const want = py(`${load}; print(json.dumps([[n, p.pattern] for n, p in P]))`);
  assert.ok(Array.isArray(route.SECRET_PATTERNS), 'route.mjs exports SECRET_PATTERNS');
  assert.deepEqual(route.SECRET_PATTERNS.map((p) => [p.name, p.python]), want);
  const pad = (n, s = 'Ab1_') => s.repeat(n).slice(0, n);
  const corpus = [
    ...Object.values(SECRET), 'plain text', 'a token: short', 'TOKEN=' + pad(12), 'Token := ' + pad(11), 'passWORD: "' + pad(14) + '"',
    `secret'  : '${pad(12)}`, 'xapi_key=' + pad(12), 'apikey=' + pad(12), 'ApiKey: ' + pad(30), 'my_token=' + pad(20), 'tokenizer=' + pad(20),
    'sk-' + pad(24), 'sk-' + pad(23), 'ask-' + pad(30), 'é' + 'sk-' + pad(30), 'sk-' + pad(23, 'A') + '-é', 'sk-' + pad(30) + 'é', '_sk-' + pad(30),
    'sk-' + 'ant-' + pad(19), 'sk-' + 'ant-' + pad(20), 'sk-' + 'proj-' + pad(15), 'sk-' + 'proj-' + pad(16), 'ſecret=' + pad(12), 'toKen=' + pad(12),
    'authorization: bearer ' + pad(16), 'Authorization="Bearer ' + pad(15), "authorization' = 'BEARER  " + pad(20, 'a.b-'), 'Authorization: Basic ' + pad(20),
    'password\n=\n' + pad(12), 'token=\u00a0' + pad(12), '١token=' + pad(12), 'token٢=' + pad(12), 'Ⅻsk-' + pad(30), 'api_key=' + pad(11) + 'é' + pad(3),
    // GPT review of #193: Python's whitespace beyond JavaScript's, its (?i) i, and U+FEFF (whitespace to JavaScript only)
    ...['\u001c', '\u001d', '\u001e', '\u001f', '\u0085', '\ufeff'].flatMap((ws) => [`token${ws}=${pad(12)}`, `authorization:${ws}bearer${ws}${pad(16)}`, `api_key=${ws}"${pad(12)}`]),
    'ap\u0130_key=' + pad(12), 'AP\u0131KEY: ' + pad(12), 'author\u0130zation: bearer ' + pad(16), 'Author\u0131zation=bearer ' + pad(16),
    '\u0130sk-' + pad(30), 'sk-' + pad(24) + '\u0131', 'tok\u0130n=' + pad(12), '\u2c00sk-' + pad(30), 'sk-' + pad(24, 'A') + '\u{1e030}'
  ];
  const got = corpus.map((s) => route.SECRET_PATTERNS.map((p) => p.re.test(s)));
  const pyGot = py(`${load}; print(json.dumps([[bool(p.search(s)) for _, p in P] for s in json.load(sys.stdin)]))`, JSON.stringify(corpus));
  // never less than Python: a credential check_secrets.py flags is flagged here
  corpus.forEach((s, i) => pyGot[i].forEach((hit, k) => { if (hit) assert.ok(got[i][k], `${route.SECRET_PATTERNS[k].name} misses ${JSON.stringify(s)}`); }));
  // beyond it only where a \b next to a non-ASCII letter or digit is read as a boundary (a Python of another Unicode
  // version may read it so), or where U+FEFF separates, or an unassigned code point
  const beyond = corpus.flatMap((s, i) => got[i].flatMap((hit, k) => (hit && !pyGot[i][k] ? [`${route.SECRET_PATTERNS[k].name} ${JSON.stringify(s)}`] : [])));
  assert.deepEqual(beyond, [
    `generic-sk-key ${JSON.stringify('é' + 'sk-' + pad(30))}`, `generic-sk-key ${JSON.stringify('sk-' + pad(30) + 'é')}`,
    `key-assignment ${JSON.stringify('١token=' + pad(12))}`, `generic-sk-key ${JSON.stringify('Ⅻsk-' + pad(30))}`,
    `key-assignment ${JSON.stringify('token\ufeff=' + pad(12))}`, `bearer-token ${JSON.stringify(`authorization:\ufeffbearer\ufeff${pad(16)}`)}`, `key-assignment ${JSON.stringify(`api_key=\ufeff"${pad(12)}`)}`,
    `generic-sk-key ${JSON.stringify('\u0130sk-' + pad(30))}`, `generic-sk-key ${JSON.stringify('sk-' + pad(24) + '\u0131')}`,
    `generic-sk-key ${JSON.stringify('\u2c00sk-' + pad(30))}`,
    // U+1E030 is a letter from Unicode 15.0 (Python 3.12): to Python 3.10 and 3.11 it is unassigned, so not a word
    // character, and their \b reads a boundary before it as this adapter does (break test of #193: H10)
    ...(py('import re, json; print(json.dumps(bool(re.match(r"\\w", chr(0x1e030)))))') ? [`generic-sk-key ${JSON.stringify('sk-' + pad(24, 'A') + '\u{1e030}')}`] : [])
  ]);
});

// GPT review of #193, finding 1: the translation is checked over every code point, not a corpus. Each piece a pattern is
// built from (a class, \s, a letter under (?i)) matches every code point Python's re matches with it, and \b's word
// characters lie between the adapter's sure and possible sets, so no Python of any Unicode version flags what this misses
test('Gate 1: over every code point, each piece of each credential pattern matches wherever Python\'s re does (\\s, classes, (?i) letters), and Python\'s \\w lies between the adapter\'s sure and possible word characters', () => {
  const pieces = new Set();
  for (const { python } of route.SECRET_PATTERNS) {
    const flags = python.startsWith('(?i)') ? '(?i)' : '';
    const body = python.slice(flags.length);
    for (const c of body.match(/\[(?:\\.|[^\]\\])*\]/g) ?? []) pieces.add(flags + c);
    if (body.includes('\\s')) pieces.add(`${flags}\\s`);
    for (const l of body.replace(/\[(?:\\.|[^\]\\])*\]/g, '').replace(/\\./g, '').match(/[A-Za-z]/g) ?? []) pieces.add(flags + l);
  }
  const list = [...pieces, '\\w'];
  const code = `import re, json, sys
chars = ''.join(chr(c) for c in range(0x110000) if not 0xD800 <= c <= 0xDFFF)
print(json.dumps({p: [ord(m.group()) for m in re.finditer(p, chars)] for p in json.load(sys.stdin)}))`;
  const r = spawnSync('python3', ['-I', '-c', code], { encoding: 'utf8', input: JSON.stringify(list), maxBuffer: 1 << 28 });
  assert.equal(r.status, 0, `python3 is required for this check (CONTRIBUTING.md): ${r.error ?? r.stderr}`);
  const py = JSON.parse(r.stdout);
  let chars = '';
  for (let c = 0; c < 0x110000; c += 1) if (c < 0xd800 || c > 0xdfff) chars += String.fromCodePoint(c);
  const members = (re) => new Set([...chars.matchAll(new RegExp(re.source, `${re.flags}g`))].map((m) => m[0].codePointAt(0)));
  const hex = (cs) => cs.slice(0, 8).map((c) => `U+${c.toString(16).toUpperCase().padStart(4, '0')}`).join(' ');
  for (const piece of pieces) {
    const js = members(route.pythonRegex(piece));
    const missed = py[piece].filter((c) => !js.has(c));
    assert.deepEqual(missed, [], `${piece}: Python matches ${hex(missed)}${missed.length > 8 ? ' ...' : ''}, the adapter does not`);
  }
  const sure = members(new RegExp(route.PY_WORD.sure, 'u'));
  const maybe = members(new RegExp(route.PY_WORD.maybe, 'u'));
  const w = new Set(py['\\w']);
  assert.deepEqual([...sure].filter((c) => !w.has(c)), [], 'every sure word character is Python\'s');
  assert.deepEqual(py['\\w'].filter((c) => !maybe.has(c)), [], 'every Python word character is a possible one');
  assert.ok(pieces.size >= 10, [...pieces].join(' '));
  // what is read with another meaning in JavaScript, or not checked above, is refused rather than translated
  for (const bad of ['a.b', '^sk-', 'sk-$', '\\d{4}', '\\w+', '[^a]', '(?:a)', '[a[b]]', '[ab', 'a\\']) {
    assert.throws(() => route.pythonRegex(bad), /^Error: credential pattern .* is not translated$/, bad);
  }
});

// ---------------------------------------------------------------------------------------------
// Gate 2 - capabilities
// ---------------------------------------------------------------------------------------------
test('S04/S05: vision required and lacking is a Gate 2 reason; the expensive label does not cure it; tools are checked', () => {
  const policy = loadPolicy(POLICY_PATH);
  const d = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 50000, needsVision: true }), policy, []);
  const haiku = d.candidates['cc-haiku-low'];
  assert.equal(haiku['first-failing-gate'], 2);
  assert.match(haiku.reason, /vision required, cc-haiku-low lacks it/);
  // the expensive profile has vision but no declared qualification: still a Gate 2 reject, no fallback
  assert.equal(d.candidates['cc-fable-high']['first-failing-gate'], 2);
  assert.match(d.candidates['cc-fable-high'].reason, /cc-fable-high not qualified for docs-mechanical/);
  assert.equal(d.route, 'blocked');

  const noTools = loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high').tools = false; }));
  const t = computeDecision(req(), noTools, []);
  assert.match(t.candidates['cc-opus-high'].reason, /required tools missing on cc-opus-high: bash, read/);
  const listed = loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high').tools = ['bash']; }));
  assert.match(computeDecision(req(), listed, []).candidates['cc-opus-high'].reason, /required tools missing on cc-opus-high: read/);
});

test('fresh fingerprint: an unqualified or expired profile fails Gate 2 with "missing or stale capability fingerprint"', () => {
  const policy = loadPolicy(POLICY_PATH);
  const d = computeDecision(req({ candidates: ['cc-sonnet-high'] }), policy, []);
  assert.equal(d.candidates['cc-sonnet-high']['first-failing-gate'], 2);
  assert.match(d.candidates['cc-sonnet-high'].reason, /missing or stale capability fingerprint/);
  assert.equal(d.route, 'blocked'); // never dispatched on, and never resurrected by a profile outside the list (E01)

  const expired = loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high').expires = '2026-10-01'; }));
  const e = computeDecision(req({ candidates: ['cc-opus-high'] }), expired, []);
  assert.equal(e.candidates['cc-opus-high']['first-failing-gate'], 2);
  assert.match(e.candidates['cc-opus-high'].reason, /missing or stale capability fingerprint \(expired 2026-10-01\)/);

  // equality is expiry (gates.md B02a/B02b): expires on the day `now` starts
  const edge = loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high').expires = '2026-10-17'; }));
  const eq = computeDecision(req({ candidates: ['cc-opus-high'], now: '2026-10-17T00:00:00Z' }), edge, []);
  assert.equal(eq.candidates['cc-opus-high']['first-failing-gate'], 2);
});

test('context headroom: estimated tokens must be strictly below headroom-tested', () => {
  const policy = loadPolicy(POLICY_PATH);
  const at = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 92000, allowDirect: false }), policy, []);
  assert.match(at.candidates['cc-haiku-low'].reason, /context: 92000 tokens not below headroom-tested 92000 on cc-haiku-low/);
  const below = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 91999, allowDirect: false }), policy, []);
  assert.equal(below.candidates['cc-haiku-low'].eligible, true);
});

// ---------------------------------------------------------------------------------------------
// Gate 3 - verification
// ---------------------------------------------------------------------------------------------
// the archived text rule (an archived revision's frozen copy under trace/policies/, as POLICY_PATH is): a name is matched
// as text in a check's command or expect. Kept so those revisions reproduce their recorded decisions; the structural
// rule below is every other policy's
test('S10/S15c: a missing required verification check blocks at Gate 3 before start (archived text rule)', () => {
  const policy = loadPolicy(POLICY_PATH);
  const checks = checksFor('build-core').filter((c) => !/refute-first review/.test(c.command));
  const d = computeDecision(req({ category: 'build-core', acceptanceChecks: checks }), policy, []);
  assert.equal(d.route, 'blocked');
  for (const id of ['cc-opus-high', 'cc-fable-xhigh']) {
    assert.equal(d.candidates[id]['first-failing-gate'], 3, id);
    assert.equal(d.candidates[id].reason, 'verification prerequisite missing: refute-first review (blocked before start)');
  }
  // names are matched case-insensitively against command or expect
  const upper = checksFor('build-core').map((c) => ({ command: c.command.toUpperCase(), expect: 'PASS' }));
  assert.equal(computeDecision(req({ category: 'build-core', acceptanceChecks: upper }), policy, []).route, 'delegate');
  // a required review with no review-qualified fresh profile is an unavailable check
  const noReviewer = loadPolicy(policyWith((p) => { for (const x of p.profiles) x['qualified-for'] = x['qualified-for'].filter((c) => c !== 'review'); }));
  const r = computeDecision(req({ category: 'build-core' }), noReviewer, []);
  assert.equal(r.route, 'blocked');
  assert.match(r.candidates['cc-opus-high'].reason, /verification prerequisite missing: no candidate passes Gates 1-2 as reviewer for 'refute-first review'/);
});

// Gate 3, structural (gates.md Gate 3, spec-v2 §4: objective verification available before start). The policy gives each
// verification name a contract: a command contract (one or more alternatives, each an argv prefix and the exact expect)
// or a review contract (the required independent reviewer). A name with no contract blocks. These derivatives of
// host-policy-1 are written outside trace/policies/, so the archived text rule does not apply to them
const CONTRACTS = {
  typecheck: { kind: 'command', 'any-of': [{ argv: ['npm', 'run', 'typecheck'], expect: 'exit 0', 'extra-args': 'any' }, { argv: ['node', '--check'], expect: 'exit 0', 'extra-args': 'operands' }] },
  lint: { kind: 'command', 'any-of': [{ argv: ['npx', 'eslint'], expect: 'exit 0', 'extra-args': 'operands' }] },
  'unit tests red-first': { kind: 'command', 'any-of': [{ argv: ['node', '--test'], expect: 'red before the change, exit 0 after', 'extra-args': 'operands' }] },
  'full-suite comparison vs baseline': { kind: 'command', 'any-of': [{ argv: ['python3', 'tools/run_regression.py'], expect: 'REGRESSION GATE: all checks PASS', 'extra-args': 'none' }] },
  'refute-first review': { kind: 'review' },
  'fresh re-review': { kind: 'review' },
  'red-first pin per finding': { kind: 'command', 'any-of': [{ argv: ['node', '--test'], expect: 'each new test red before its fix, exit 0 after', 'extra-args': 'operands' }] }
};
// how Gate 3 names an alternative a check did not satisfy
const ALT_AFTER = { operands: ' then operands only (no option)', 'one-or-more-operands': ' then one or more operands (no option)', any: '' };
const notText = (a) => (a['not-operands'] ? `, none of them ${a['not-operands'].map((w) => JSON.stringify(w)).join(' or ')}` : '');
const altText = (a) => `an argv ${a['extra-args'] === 'none' ? `${JSON.stringify(a.argv)} exactly` : `starting ${JSON.stringify(a.argv)}${ALT_AFTER[a['extra-args']]}${notText(a)}`} and expect ${JSON.stringify(a.expect)}`;
const missingText = (name, c) => `${name} (no acceptance check has ${c['any-of'].map(altText).join(', or ')})`;
function contractPolicyPath(mutate = () => {}) {
  const p = JSON.parse(POLICY_TEXT);
  p['verification-contracts'] = structuredClone(CONTRACTS);
  mutate(p);
  const path = join(tmp(), 'host-policy.json');
  writeFileSync(path, JSON.stringify(p, null, 2));
  return path;
}
// one check per command-contract name of the category: its first alternative, as a plain argv
function contractChecks(policy, category) {
  const contracts = policy['verification-contracts'];
  return policy.categories[category].verification.filter((n) => contracts[n]?.kind === 'command')
    .map((n) => contracts[n]['any-of'][0]).map((a) => ({ command: a.argv.join(' ') + (a['extra-args'] === 'one-or-more-operands' ? ' a.test.mjs' : ''), expect: a.expect }));
}
const TYPECHECK_MISSING = 'verification prerequisite missing: typecheck (no acceptance check has an argv starting ["npm","run","typecheck"] and expect "exit 0", or an argv starting ["node","--check"] then operands only (no option) and expect "exit 0") (blocked before start)';

test('Gate 3 (structural): a check satisfies a name only as a plain argv starting with its contract\'s prefix and with its exact expect - text that names it does not ("echo unittest" satisfied unittest)', () => {
  const policy = loadPolicy(contractPolicyPath());
  const good = contractChecks(policy, 'build-core');
  assert.equal(computeDecision(req({ category: 'build-core', acceptanceChecks: good }), policy, []).route, 'delegate');
  const typecheck = (check) => computeDecision(req({ category: 'build-core', acceptanceChecks: [check, ...good.slice(1)] }), policy, []);
  const blocked = (check, why) => {
    const d = typecheck(check);
    assert.equal(d.route, 'blocked', `${why}: ${JSON.stringify(check)}`);
    for (const id of ['cc-opus-high', 'cc-fable-xhigh']) {
      assert.equal(d.candidates[id]['first-failing-gate'], 3, `${why} ${id}`);
      assert.equal(d.candidates[id].reason, TYPECHECK_MISSING, `${why} ${id}`);
    }
  };
  const passes = (check, why) => assert.equal(typecheck(check).route, 'delegate', `${why}: ${JSON.stringify(check)}`);
  // the finding: the name as text, in the command or the expect, is no check
  blocked({ command: 'echo typecheck', expect: 'done' }, 'the name as text');
  blocked({ command: 'echo npm run typecheck', expect: 'exit 0' }, 'the prefix not at the start');
  blocked({ command: 'true', expect: 'typecheck exit 0' }, 'the name in the expect');
  blocked({ command: 'npm run typecheck', expect: 'typecheck exit 0' }, 'an expect that is not the contract\'s');
  blocked({ command: 'npm run typecheck', expect: 'exit 0 ' }, 'expect compared exactly');
  blocked({ command: 'NPM RUN TYPECHECK', expect: 'exit 0' }, 'argv compared exactly');
  blocked({ command: 'npm run', expect: 'exit 0' }, 'shorter than the prefix');
  blocked({ command: 'npm run typecheck-all', expect: 'exit 0' }, 'tokens compared whole');
  blocked({ command: 'CI=1 npm run typecheck', expect: 'exit 0' }, 'an assignment before the prefix');
  // a command the shell would not run as that argv (operators, redirections, expansions, a comment, a second line)
  // satisfies nothing: `|| true` or `; echo` would decide the exit status the expect reports
  for (const cmd of ['npm run typecheck || true', 'npm run typecheck; echo ok', 'npm run typecheck && echo', 'npm run typecheck | tee log',
    'npm run typecheck > /dev/null', 'npm run typecheck 2>&1', 'npm run typecheck < x', 'npm run typecheck &', 'npm run typecheck $(true)',
    'npm run typecheck `true`', 'npm run typecheck "$X"', 'npm run typecheck "`x`"', 'npm run typecheck $X', '(npm run typecheck)',
    'npm run typecheck\nrm -rf x', 'npm run typecheck\r', '# npm run typecheck', "npm run 'typecheck", 'npm run "typecheck', 'npm run typecheck \\',
    'npm run typecheck\u0000', 'npm\u00a0run typecheck',
    // GPT review of #193, finding 3: pathname, brace and tilde expansion change the argv the program receives
    'npm run typecheck *.ts', 'npm run typecheck src/?.ts', 'npm run typecheck [ab].ts', 'npm run typecheck a]', 'npm run typecheck {a,b}.ts',
    'npm run typecheck {x..y}', 'npm run typecheck a}', 'npm run typecheck ~/x', 'npm run typecheck ~', 'npm run typecheck --dir=~/x', 'npm run typecheck "a"*']) {
    blocked({ command: cmd, expect: 'exit 0' }, 'not a plain argv');
  }
  // quoted or escaped, those characters are literal
  for (const cmd of ["npm run typecheck '*.ts'", 'npm run typecheck "src/?.ts"', 'npm run typecheck \\[ab\\].ts', "npm run typecheck '{a,b}'", 'npm run typecheck "~/x"', 'npm run typecheck \\~']) {
    passes({ command: cmd, expect: 'exit 0' }, 'quoted or escaped expansion characters');
  }
  // quoting, escapes, extra spaces and tabs and arguments after the prefix are the same argv
  passes({ command: 'npm run typecheck', expect: 'exit 0' }, 'the prefix');
  passes({ command: '  npm \t run   typecheck --noEmit -p tsconfig.json  ', expect: 'exit 0' }, 'whitespace and more arguments');
  passes({ command: `'npm' "run" type'check' x`, expect: 'exit 0' }, 'quoted words');
  passes({ command: 'npm run typecheck \'a;b|c>d$e`f\' "g;h" i\\;j', expect: 'exit 0' }, 'operators quoted or escaped are literal');
  passes({ command: 'npm run typecheck x#y', expect: 'exit 0' }, 'a # inside a word');
  passes({ command: 'node --check hosts/claude-code/route.mjs', expect: 'exit 0' }, 'the second alternative');
  // GPT review of #193, finding 4: each alternative says what may follow its argv - nothing ('none'), operands only, no
  // option ('operands'), or anything ('any'); an option that skips or narrows the run (--if-present, a name filter)
  // satisfies nothing where the contract allows none
  const strictTc = loadPolicy(contractPolicyPath((p) => { p['verification-contracts'].typecheck['any-of'] = [{ argv: ['npm', 'run', 'typecheck'], expect: 'exit 0', 'extra-args': 'none' }, { argv: ['node', '--check'], expect: 'exit 0', 'extra-args': 'operands' }]; }));
  const tc = (command) => computeDecision(req({ category: 'build-core', acceptanceChecks: [{ command, expect: 'exit 0' }, ...good.slice(1)] }), strictTc, []);
  for (const c of ['npm run typecheck', ' npm  run typecheck ', "'npm' run typecheck", 'node --check a.mjs b.mjs', 'node --check']) assert.equal(tc(c).route, 'delegate', c);
  for (const c of ['npm run typecheck --if-present', 'npm run typecheck x', 'npm run typecheck -- --x', 'node --check --eval x', 'node --check a.mjs -e x', 'node --check -- a.mjs', "node --check '-x'", 'node --check a.mjs -']) {
    const d = tc(c);
    assert.equal(d.route, 'blocked', c);
    assert.equal(d.candidates['cc-opus-high'].reason, 'verification prerequisite missing: typecheck (no acceptance check has an argv ["npm","run","typecheck"] exactly and expect "exit 0", or an argv starting ["node","--check"] then operands only (no option) and expect "exit 0") (blocked before start)', c);
  }
  // 'one-or-more-operands': the same, and at least one operand (node --check with no file exits 0 having checked nothing)
  const fileTc = loadPolicy(contractPolicyPath((p) => { p['verification-contracts'].typecheck['any-of'] = [{ argv: ['node', '--check'], expect: 'exit 0', 'extra-args': 'one-or-more-operands' }]; }));
  const ftc = (command) => computeDecision(req({ category: 'build-core', acceptanceChecks: [{ command, expect: 'exit 0' }, ...good.slice(1)] }), fileTc, []);
  for (const c of ['node --check a.mjs', 'node --check a.mjs b.mjs', "node --check 'a b.mjs'"]) assert.equal(ftc(c).route, 'delegate', c);
  for (const c of ['node --check', ' node  --check ', 'node --check -e x', 'node --check a.mjs --x', "node --check ''", "node --check a.mjs ''", 'node --check -']) {
    const d = ftc(c);
    assert.equal(d.route, 'blocked', c);
    assert.equal(d.candidates['cc-opus-high'].reason, 'verification prerequisite missing: typecheck (no acceptance check has an argv starting ["node","--check"] then one or more operands (no option) and expect "exit 0") (blocked before start)', c);
  }
  // a review contract is satisfied by the required reviewer, never by a check
  assert.ok(good.every((c) => !/review/i.test(c.command + c.expect)));
  const noReviewer = loadPolicy(contractPolicyPath((p) => { for (const x of p.profiles) x['qualified-for'] = x['qualified-for'].filter((c) => c !== 'review'); }));
  const r = computeDecision(req({ category: 'build-core', acceptanceChecks: [...good, { command: 'refute-first review', expect: 'ACCEPT' }] }), noReviewer, []);
  assert.equal(r.route, 'blocked');
  assert.match(r.candidates['cc-opus-high'].reason, /^verification prerequisite missing: no candidate passes Gates 1-2 as reviewer for 'refute-first review' \(/);
  // fix names two kinds: a command and a review
  assert.equal(computeDecision(req({ category: 'fix', acceptanceChecks: contractChecks(policy, 'fix') }), policy, []).route, 'delegate');
});

test('Gate 3 (structural): a name with no contract blocks, whatever the checks say; a policy with no contracts blocks every name; a category with no verification blocks', () => {
  const noLint = loadPolicy(contractPolicyPath((p) => { delete p['verification-contracts'].lint; }));
  const checks = [...contractChecks(noLint, 'build-core'), { command: 'npx eslint .', expect: 'exit 0' }, { command: 'run lint', expect: 'lint' }];
  const d = computeDecision(req({ category: 'build-core', acceptanceChecks: checks }), noLint, []);
  assert.equal(d.route, 'blocked');
  assert.equal(d.candidates['cc-opus-high'].reason, 'verification prerequisite missing: lint (no verification contract in the policy) (blocked before start)');
  // docs-mechanical's "lead reads the diff" has none here
  const docs = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 50000, acceptanceChecks: [{ command: 'git diff', expect: 'lead reads the diff' }] }), noLint, []);
  assert.equal(docs.route, 'blocked');
  assert.equal(docs.candidates['cc-haiku-low'].reason, 'verification prerequisite missing: lead reads the diff (no verification contract in the policy) (blocked before start)');
  // the same host-policy-1 bytes outside trace/policies/: no contracts, every name blocks (the text rule is not theirs)
  const bare = loadPolicy(contractPolicyPath((p) => { delete p['verification-contracts']; }));
  const b = computeDecision(req({ category: 'build-core' }), bare, []);
  assert.equal(b.route, 'blocked');
  assert.equal(b.candidates['cc-opus-high'].reason, `verification prerequisite missing: ${bare.categories['build-core'].verification.map((n) => `${n} (no verification contract in the policy)`).join(', ')} (blocked before start)`);
  // a category that names no verification has nothing objective to check
  const empty = loadPolicy(contractPolicyPath((p) => { p.categories['build-ui'].verification = []; }));
  const e = computeDecision(req({ category: 'build-ui', acceptanceChecks: [{ command: 'npx eslint', expect: 'exit 0' }] }), empty, []);
  assert.equal(e.route, 'blocked');
  assert.equal(e.candidates['cc-opus-high'].reason, 'verification prerequisite missing: category build-ui names no verification (blocked before start)');
});

test('Gate 3: the text rule is kept only for the content of an archived revision (host-policy-1..9, as frozen, or with its usage-windows block removed) loaded under trace/policies/ - a relabelled or edited copy there, the same content elsewhere, a later revision or contracts are structural', () => {
  // beside a copy of the committed store (LIVE_OFF_DIR), where revision 6 on resolves its typed references
  const dir = () => join(LIVE_OFF_DIR, 'trace', 'policies');
  let k = 0;
  const at = (d, p, name = 'host-policy.json') => {
    mkdirSync(d, { recursive: true });
    const path = join(d, `tr${k += 1}-${name}`);
    writeFileSync(path, typeof p === 'string' ? p : JSON.stringify(p, null, 2));
    return loadPolicy(path);
  };
  const frozen = (n) => readFileSync(join(HERE, 'trace', 'policies', `host-policy-${n}.json`), 'utf8');
  const off = (n) => { const { 'usage-windows': _, ...rest } = JSON.parse(frozen(n)); return rest; };
  // every archived revision's frozen bytes, its feature-off form, and the same content reformatted keep the text rule
  for (let n = 1; n <= 9; n += 1) {
    assert.ok(route.archivedTextRule(at(dir(), frozen(n))), `host-policy-${n} as frozen`);
    assert.ok(route.archivedTextRule(at(dir(), off(n), `host-policy-${n}-off.json`)), `host-policy-${n} without usage-windows`);
    const reordered = Object.fromEntries(Object.entries(JSON.parse(frozen(n))).reverse());
    assert.ok(route.archivedTextRule(at(dir(), JSON.stringify(reordered))), `host-policy-${n} reformatted`);
  }
  // and it decides by text: the request helpers' 'run <name>' checks pass Gate 3 on host-policy-1
  const textual = req({ category: 'build-core' });
  const routeOf = (policy) => computeDecision(textual, policy, []).route;
  assert.equal(routeOf(at(dir(), off(1))), 'delegate');
  // GPT review of #193, finding 2: a policy placed under trace/policies/ with an archived revision's label but other
  // content (here revision 9 with one economics constant changed, or revision 1 relabelled) is read structurally
  const rogue = JSON.parse(frozen(9));
  rogue.economics['direct-max-tokens'] += 1;
  for (const [p, why] of [[rogue, 'edited revision 9'], [{ ...off(1), 'policy-revision': 'host-policy-2' }, 'revision 1 relabelled 2'], [{ ...off(1), _comment: 'x' }, 'one comment changed']]) {
    const policy = at(dir(), p, 'host-policy-rogue.json');
    assert.ok(!route.archivedTextRule(policy), why);
  }
  assert.equal(routeOf(at(dir(), { ...off(1), _comment: 'x' })), 'blocked', 'a changed copy of revision 1 decides structurally');
  // a symbolic link under trace/policies/ is read for the content it reaches
  const real = join(tmp(), 'elsewhere.json');
  writeFileSync(real, JSON.stringify(rogue));
  const d = dir();
  mkdirSync(d, { recursive: true });
  const link = join(d, `tr-link-${k += 1}.json`);
  symlinkSync(real, link);
  assert.ok(!route.archivedTextRule(loadPolicy(link)), 'a link to edited content');
  writeFileSync(real, frozen(9));
  assert.ok(route.archivedTextRule(loadPolicy(link)), 'a link to the frozen content');
  // the same content outside trace/policies/, a later revision, a revision that is not archived, or contracts: structural
  assert.ok(!route.archivedTextRule(at(tmp(), off(1))), 'the same content outside trace/policies/');
  assert.ok(!route.archivedTextRule(at(join(tmp(), 'policies'), off(1))), 'a policies/ folder not under trace/');
  for (const rev of ['host-policy-10', 'host-policy-09']) assert.ok(!route.archivedTextRule(at(dir(), { ...JSON.parse(frozen(9)), 'policy-revision': rev })), rev);
  const withContracts = at(dir(), { ...off(1), 'verification-contracts': CONTRACTS });
  assert.ok(!route.archivedTextRule(withContracts));
  assert.equal(routeOf(withContracts), 'blocked');
  assert.equal(computeDecision(req({ category: 'build-core', acceptanceChecks: contractChecks(withContracts, 'build-core') }), withContracts, []).route, 'delegate');
  // the live policy is never archived
  assert.ok(!route.archivedTextRule(loadPolicy(COMMITTED_POLICY_PATH)));
});

test('Gate 3: verification-contracts is validated at load - an object of names the categories use, each a command contract (any-of: argv prefix, expect) or a review contract, nothing else (exit 2)', () => {
  assert.equal(loadPolicy(contractPolicyPath())['verification-contracts'].lint.kind, 'command');
  const bad = (mutate, re) => exit2(() => loadPolicy(contractPolicyPath(mutate)), re);
  const set = (v) => (p) => { p['verification-contracts'] = v; };
  const lint = (v) => (p) => { p['verification-contracts'].lint = v; };
  bad(set([]), /^invalid policy: verification-contracts must be an object of verification names$/);
  bad(set(null), /^invalid policy: verification-contracts must be an object of verification names$/);
  bad((p) => { p['verification-contracts']['lint '] = { kind: 'review' }; }, /^invalid policy: verification-contracts names 'lint ', which no category's verification lists$/);
  bad(lint({ kind: 'script' }), /^invalid policy: verification-contracts\.lint\.kind must be "command" or "review"$/);
  bad(lint('npx eslint'), /^invalid policy: verification-contracts\.lint must be an object$/);
  bad(lint({ kind: 'review', 'any-of': [] }), /^invalid policy: verification-contracts\.lint: a review contract has no other key \(any-of\)$/);
  bad(lint({ kind: 'command' }), /^invalid policy: verification-contracts\.lint\.any-of must be a non-empty array$/);
  bad(lint({ kind: 'command', 'any-of': [] }), /^invalid policy: verification-contracts\.lint\.any-of must be a non-empty array$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx'], expect: 'exit 0' }], note: 'x' }), /^invalid policy: verification-contracts\.lint: unknown key note$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: [], expect: 'exit 0' }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.argv must be a non-empty array of non-empty strings$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx', ''], expect: 'exit 0' }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.argv must be a non-empty array of non-empty strings$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: 'npx eslint', expect: 'exit 0' }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.argv must be a non-empty array of non-empty strings$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx'], expect: '' }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.expect must be a non-empty string$/);
  bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx'], expect: 'exit 0', exact: true }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]: unknown key exact$/);
  bad(lint({ kind: 'command', 'any-of': ['npx eslint'] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\] must be an object$/);
  // GPT review of #193, finding 4: what may follow the argv is always stated
  for (const v of [undefined, null, '', 'all', 'paths', 'one-or-more', 1]) {
    bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx', 'eslint'], expect: 'exit 0', ...(v === undefined ? {} : { 'extra-args': v }) }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.extra-args must be "none", "operands", "one-or-more-operands" or "any"$/);
  }
  // break test of #193: words that are no operand, only where operands are admitted
  for (const [extra, v] of [['operands', []], ['operands', 'discover'], ['operands', ['']], ['operands', [1]], ['one-or-more-operands', null], ['none', ['discover']], ['any', ['discover']]]) {
    bad(lint({ kind: 'command', 'any-of': [{ argv: ['npx', 'eslint'], expect: 'exit 0', 'extra-args': extra, 'not-operands': v }] }), /^invalid policy: verification-contracts\.lint\.any-of\[0\]\.not-operands must be a non-empty array of non-empty strings, with extra-args "operands" or "one-or-more-operands"$/);
  }
});

// ---------------------------------------------------------------------------------------------
// Gate 4 - affordability
// ---------------------------------------------------------------------------------------------
function dispatchRecords(taskId, profileIds) {
  return profileIds.map((id, i) => {
    const p = POLICY.profiles.find((x) => x.id === id);
    const tuple = `(${p.id}, ${POLICY.harness.id}, anthropic, ${p.model}, ${p.effort}, ${p.config})`;
    return { 'task-id': taskId, seq: i + 1, kind: 'dispatch', ts: NOW, profile: tuple, counters: { 'calls-used': i + 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: DEADLINE, 'brief-fingerprint': null, detail: 'x', 'outcome-ref': null };
  });
}
const FIVE = ['cc-fable-high', 'cc-opus-high', 'cc-haiku-low', 'cc-sonnet-high', 'cc-fable-xhigh'];

test('S08-shaped: exhausted call slots and deadline equality block at Gate 4; cash never blocks', () => {
  const policy = loadPolicy(POLICY_PATH);
  const full = computeDecision(req(), policy, dispatchRecords('t-1', [...FIVE, 'cc-opus-high']));
  assert.equal(full.route, 'blocked');
  assert.equal(full.candidates['cc-opus-high']['first-failing-gate'], 4);
  assert.match(full.candidates['cc-opus-high'].reason, /call slots exhausted: 6 used \+ 1 > 6 calls-per-task/);
  // five used: equality passes (used + 1 <= limit)
  const five = computeDecision(req(), policy, dispatchRecords('t-1', FIVE));
  assert.equal(five.route, 'delegate');
  assert.equal(five.candidates['cc-opus-high'].eligible, true);

  const eq = computeDecision(req({ now: DEADLINE }), policy, []);
  assert.equal(eq.route, 'blocked');
  assert.match(eq.candidates['cc-opus-high'].reason, /deadline expired: now 2026-10-18T06:00:00Z not strictly before 2026-10-18T06:00:00Z/);
  const justBefore = computeDecision(req({ now: '2026-10-18T05:59:59Z' }), policy, []);
  assert.equal(justBefore.route, 'delegate');

  // cash is estimate-only: a huge bound still routes, and the Uncertainty line says why
  const big = computeDecision(req({ category: 'build-core', estimatedTokens: 500000 }), policy, []);
  assert.equal(big.route, 'delegate');
  assert.ok(big['all-in-bound-usd'] > 15);
  assert.ok(big.uncertainty.includes(CASH_UNCERTAINTY));
  assert.equal(CASH_UNCERTAINTY, 'cash: estimate only, no host accounting (subscription); not a strict cap');

  // an unpriced model is an unknown bound: Gate 4 reject, not a silent zero
  const unpriced = loadPolicy(policyWith((p) => { delete p.prices[OPUS.model]; }));
  const u = computeDecision(req({ candidates: ['cc-opus-high'] }), unpriced, []);
  assert.ok(u.candidates['cc-opus-high'].reason.startsWith(`unknown price for ${OPUS.model}`), u.candidates['cc-opus-high'].reason);
});

test('deadline-per-task-hours caps the Brief deadline from the task start', () => {
  const d = computeDecision(req({ deadline: '2026-10-20T00:00:00Z' }), loadPolicy(POLICY_PATH), []);
  assert.equal(d.brief.allowance.deadline, '2026-10-18T07:00:00Z');
  assert.match(d.text, /capped by deadline-per-task-hours 12/);
});

test('R01-R03: a second same-profile repair is refused by dispatch (exit 3) and by Gate 4; a different profile is a fresh decision', () => {
  const trace = tmp();
  const fixReq = (over) => req({ taskId: 'r-1', category: 'fix', ...over });
  const first = run(fixReq(), { traceDir: trace });
  assert.equal(first.decision.profile, 'cc-opus-high');
  dispatch('r-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const prev = outcome({ 'task-id': 'r-1', 'original-brief-fingerprint': first.briefFingerprint });
  recordOutcome(prev, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const second = run(fixReq({ previousResult: prev }), { traceDir: trace });
  assert.equal(second.decision.profile, 'cc-opus-high'); // first repair allowed
  const rep = dispatch('r-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(rep.counters['repairs-used'], 1);
  recordOutcome({ ...prev, 'original-brief-fingerprint': second.briefFingerprint }, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const third = run(fixReq({ previousResult: prev }), { traceDir: trace });
  assert.equal(third.decision.candidates['cc-opus-high']['first-failing-gate'], 4);
  assert.match(third.decision.candidates['cc-opus-high'].reason, /same-profile repairs exhausted: 1 used \+ 1 > 1/);
  assert.equal(third.decision.profile, 'cc-fable-high'); // fresh decision on a different profile, not a repair
  const refused = cli(['dispatch', 'r-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'try anyway']);
  assert.equal(refused.code, 3);
  assert.match(refused.stderr, /same-profile repairs exhausted/);
  const fresh = dispatch('r-1', 'cc-fable-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(fresh.counters['repairs-used'], 1);
  assert.equal(fresh.counters['calls-used'], 3);
});

test('dispatch refuses without a decision, against a blocked decision, on an unrecorded profile switch, and on a second dispatch of one decision', () => {
  const trace = tmp();
  const none = cli(['dispatch', 'd-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(none.code, 3);
  assert.match(none.stderr, /no decision recorded for task d-1/);
  run(req({ taskId: 'd-1', projectStop: { redSuite: true, gateOff: false, researchGateFailing: false } }), { traceDir: trace });
  const blocked = cli(['dispatch', 'd-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'x']);
  assert.equal(blocked.code, 3);
  assert.match(blocked.stderr, /latest decision for d-1 is blocked/);
  run(req({ taskId: 'd-1' }), { traceDir: trace });
  const switched = cli(['dispatch', 'd-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(switched.code, 3);
  assert.match(switched.stderr, /decided cc-opus-high; dispatching cc-fable-high is a host deviation: pass --deviation/);
  const ok = cli(['dispatch', 'd-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(ok.code, 0, ok.stderr);
  const again = cli(['dispatch', 'd-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(again.code, 3);
  assert.match(again.stderr, /already dispatched/);
  const late = cli(['dispatch', 'd-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', DEADLINE]);
  assert.equal(late.code, 3); // refused as already dispatched; the deadline refusal is pinned by 'F6 dispatch deadline'
  const unknown = cli(['dispatch', 'd-1', 'cc-ghost', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(unknown.code, 2);
  // a recorded deviation is allowed and marked
  run(req({ taskId: 'd-2' }), { traceDir: trace });
  const dev = dispatch('d-2', 'cc-fable-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, deviation: 'pre-adapter profile' });
  assert.equal(dev.deviation, true);
  assert.match(dev.detail, /^host deviation: pre-adapter profile; route said cc-opus-high/);
});

// ---------------------------------------------------------------------------------------------
// Gate 5 - economics
// ---------------------------------------------------------------------------------------------
test('S02/D01: economics picks the lowest all-in bound; direct wins small tasks, delegation wins above direct-max-tokens', () => {
  const policy = loadPolicy(POLICY_PATH);
  const tiny = computeDecision(req({ category: 'build-core', estimatedTokens: 15000 }), policy, []);
  assert.equal(tiny.route, 'direct');
  assert.equal(tiny.profile, 'cc-fable-xhigh');
  assert.equal(tiny['all-in-bound-usd'], 0.75);
  const above = computeDecision(req({ category: 'build-core', estimatedTokens: 15001 }), policy, []);
  assert.equal(above.route, 'delegate');
  assert.equal(above.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: 15001 tokens > direct-max-tokens 15000');
  const noDirect = computeDecision(req({ category: 'build-core', estimatedTokens: 1000, allowDirect: false }), policy, []);
  assert.equal(noDirect.route, 'delegate');
  assert.equal(noDirect.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: allowDirect is false');

  const core = computeDecision(req({ category: 'build-core' }), policy, []);
  assert.equal(core.route, 'delegate');
  assert.equal(core.profile, 'cc-opus-high');
  assert.equal(core['all-in-bound-usd'], 11.5); // 6.32 work + 4.18 review + 1.00 brief overhead
  const review = computeDecision(req({ category: 'review' }), policy, []);
  assert.equal(review.profile, 'cc-opus-high');
  assert.deepEqual(review['eligible-ordered'], ['cc-opus-high', 'cc-fable-high']);
  assert.equal(review.candidates['cc-fable-high']['all-in-bound-usd'], 11.45);
  assert.equal(review.candidates['cc-opus-high']['review-bound-usd'], 0);
  const docs = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 50000 }), policy, []);
  assert.equal(docs.route, 'delegate');
  assert.equal(docs.profile, 'cc-haiku-low');

  // ties: lower output rate, then alphabetical id
  const twin = loadPolicy(policyWith((p) => { p.profiles.push({ ...p.profiles.find((x) => x.id === 'cc-opus-high'), id: 'cc-aaa-opus' }); }));
  assert.equal(computeDecision(req(), twin, []).profile, 'cc-aaa-opus');
});

test('E01: an empty eligible set is blocked even when a qualified profile sits outside candidates; listed, it routes', () => {
  const policy = loadPolicy(POLICY_PATH);
  // first leg (fixture E01): the only candidate fails Gate 2; the qualified profile is unavailable (not a candidate)
  const d = computeDecision(req({ candidates: ['cc-sonnet-high'] }), policy, []);
  assert.equal(d.route, 'blocked');
  assert.equal(d.profile, null);
  assert.equal(Object.values(d.candidates).filter((c) => c['first-failing-gate'] === 2).length, 1);
  assert.match(d.text, /^Route: {13}blocked$/m);
  assert.match(d.text, /^Profile: {11}none — blocked$/m);
  assert.equal(d.brief, null);
  // a would-be-eligible non-candidate is a hint in Uncertainty, never a route (no empty-set resurrection)
  assert.deepEqual(d['eligible-outside-candidates'], ['cc-opus-high', 'cc-fable-high']);
  assert.ok(d.uncertainty.some((u) => /^not among candidates: cc-opus-high, cc-fable-high would pass all five gates/.test(u)), d.uncertainty.join('|'));
  // no fallback to a cheaper tier to avoid blocking (gates.md Gate 5)
  const docs = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 50000, candidates: ['cc-fable-xhigh', 'cc-opus-high'] }), policy, []);
  assert.equal(docs.route, 'blocked');
  assert.equal(docs.profile, null);
  // second leg: with the qualified profile available, it is the eligible candidate and the route delegates to it
  const d2 = computeDecision(req({ candidates: ['cc-sonnet-high', 'cc-opus-high'] }), policy, []);
  assert.equal(d2.route, 'delegate');
  assert.equal(d2.profile, 'cc-opus-high');
  assert.equal(d2.candidates['cc-sonnet-high']['first-failing-gate'], 2);
});

test('speculative only with the host opt-in and high uncertainty', () => {
  const policy = loadPolicy(POLICY_PATH);
  assert.equal(computeDecision(req({ uncertainty: 'high' }), policy, []).route, 'delegate');
  const s = computeDecision(req({ uncertainty: 'high', hostOptIns: { speculative: true } }), policy, []);
  assert.equal(s.route, 'speculative');
  assert.deepEqual(s['speculative-set'].candidates.map((c) => c.profile), ['cc-opus-high', 'cc-fable-high']);
  assert.equal(s['speculative-set']['shared-budget'].calls, 2);
  assert.equal(s['speculative-set']['winner-owns'], true);
  assert.equal(computeDecision(req({ hostOptIns: { speculative: true } }), policy, []).route, 'delegate');
});

// ---------------------------------------------------------------------------------------------
// Output, Brief and ledger
// ---------------------------------------------------------------------------------------------
test('S24: every output carries the Advisory line and the adapter never claims or records a dispatch', () => {
  assert.equal(ADVISORY, 'Advisory: recommendation only — no dispatch performed or claimed');
  const trace = tmp();
  const cases = [req({ taskId: 'a-1' }), req({ taskId: 'a-2', projectStop: { redSuite: true, gateOff: false, researchGateFailing: false } }),
    req({ taskId: 'a-3', estimatedTokens: 1000 }), req({ taskId: 'a-4', category: 'docs-mechanical', estimatedTokens: 50000, candidates: ['cc-opus-high'] })];
  const routes = [];
  for (const r of cases) {
    const out = cli(['decide', writeJson(r), '--trace', trace]);
    assert.equal(out.code, 0, out.stderr);
    assert.ok(out.stdout.includes(`\n${ADVISORY}\n`), out.stdout);
    assert.doesNotMatch(out.stdout, /dispatched to|dispatch performed(?! or claimed)/i);
    routes.push(/^Route: +(\S+)/m.exec(out.stdout)[1]);
  }
  assert.deepEqual(routes, ['delegate', 'blocked', 'direct', 'blocked']);
  assert.deepEqual(readLedger(trace).map((r) => r.kind), ['decision', 'decision', 'decision', 'decision']);
  const blocked = cli(['decide', writeJson(req({ taskId: 'a-5', dataClasses: ['secrets'] })), '--trace', trace]);
  assert.match(blocked.stdout, /^Profile: {11}none — blocked$/m);
  assert.match(blocked.stdout, /^Reservations: {6}unknown\/blocked$/m);
  // a nested opt-in cannot be honoured: this host cannot produce or enforce a NestedBrief (spec §14)
  const nested = computeDecision(req({ hostOptIns: { 'nested-allowed': true, 'max-nesting-depth': 1 } }), loadPolicy(POLICY_PATH), []);
  assert.match(nested.text, /^NestedAllowed: {5}no$/m);
  assert.ok(nested.uncertainty.some((u) => /nested-allowed opt-in refused/.test(u)));
});

test('decide prints the Required output format block, the Advisory line and the Brief for delegate; exit 2 on an invalid request', () => {
  const trace = tmp();
  const out = cli(['decide', writeJson(req({ taskId: 'o-1', unit: 'Host Adapter' })), '--trace', trace]);
  assert.equal(out.code, 0, out.stderr);
  const labels = out.stdout.split('\n').slice(0, 13).map((l) => l.split(':')[0]);
  assert.deepEqual(labels, ['Difficulty', 'Route', 'Profile', 'Isolation', 'IsolationReason', 'Owner', 'HumanGate', 'NestedAllowed', 'MaxNestingDepth', 'Reservations', 'Calls', 'Deadline', 'Uncertainty']);
  assert.ok(out.stdout.split('\n').includes(`Profile:           ${OPUS_TUPLE}`), out.stdout);
  const brief = JSON.parse(out.stdout.slice(out.stdout.indexOf('Brief:\n') + 7));
  assert.equal(brief['branch-hint'], 'build/host-adapter');
  assert.equal(brief.allowance['cash-basis'], 'estimate-only');
  assert.equal(brief.allowance.calls, 6);
  assert.equal(brief.ownership, 'worker');
  assert.equal(brief['nested-allowed'], false);
  assert.ok(existsSync(join(trace, 'decisions', 'o-1-1.json')));
  const bad = cli(['decide', writeJson({ ...req(), taskId: '../evil' }), '--trace', trace]);
  assert.equal(bad.code, 2);
  const missing = cli(['decide', writeJson({ taskId: 'x' }), '--trace', trace]);
  assert.equal(missing.code, 2);
  // a Brief whose allowance exceeds the remaining slots is refused by validation
  assert.throws(() => validateBrief({ ...brief, allowance: { ...brief.allowance, calls: 7 } }, { callsRemaining: 6, repairsAllowed: 1, now: NOW }), RouterError);
});

test('ledger: seq is monotonic per task, counters are task totals, fingerprints are canonical; bad outcomes and corrupt ledgers are refused', () => {
  const trace = tmp();
  const d1 = run(req({ taskId: 'l-1' }), { traceDir: trace });
  const d1b = run(req({ taskId: 'l-1' }), { traceDir: trace });
  assert.equal(d1.record.seq, 1);
  assert.equal(d1b.record.seq, 2); // a second decision continues, never restarts
  run(req({ taskId: 'l-2' }), { traceDir: trace });
  const disp = dispatch('l-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(disp.seq, 3);
  assert.equal(disp['brief-fingerprint'], d1b.briefFingerprint);
  const out = recordOutcome(outcome({ 'task-id': 'l-1', outcome: 'accepted', 'original-brief-fingerprint': d1b.briefFingerprint }), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(out.seq, 4);
  assert.equal(out['outcome-ref'], 'l-1');
  assert.equal(out['dispatch-seq'], 3);
  // the record carries the Item 4 marker beside its null cash (estimate-only host)
  assert.deepEqual(out.counters, { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1, 'cash-basis': 'estimate-only' });
  const ledger = readLedger(trace);
  assert.deepEqual(ledger.filter((r) => r['task-id'] === 'l-1').map((r) => [r.seq, r.kind]), [[1, 'decision'], [2, 'decision'], [3, 'dispatch'], [4, 'outcome']]);
  assert.equal(ledger.find((r) => r['task-id'] === 'l-2').seq, 1);

  const s = status('l-1', { traceDir: trace, policyPath: POLICY_PATH });
  assert.match(s.text, /calls: 1 \/ 6/);
  assert.match(s.text, /repairs: 0 \/ 1/);

  // fingerprint: stable for the same Brief (key order irrelevant), different for a changed objective
  assert.equal(d1.briefFingerprint, d1b.briefFingerprint);
  const reordered = Object.fromEntries(Object.entries(d1.brief).reverse());
  assert.equal(briefFingerprint(reordered), d1.briefFingerprint);
  assert.match(d1.briefFingerprint, /^[0-9a-f]{64}$/);
  assert.notEqual(run(req({ taskId: 'l-3', objective: 'another objective' }), { traceDir: trace }).briefFingerprint, d1.briefFingerprint);

  const unknownTask = cli(['outcome', writeJson(outcome({ 'task-id': 'nope' })), '--trace', trace, '--now', NOW]);
  assert.equal(unknownTask.code, 3);
  assert.match(unknownTask.stderr, /unknown task nope/);
  const noDispatch = cli(['outcome', writeJson(outcome({ 'task-id': 'l-2' })), '--trace', trace, '--now', NOW]);
  assert.equal(noDispatch.code, 3);
  assert.match(noDispatch.stderr, /no dispatch of cc-opus-high recorded for task l-2/);
  const wrongFp = cli(['outcome', writeJson(outcome({ 'task-id': 'l-1', 'original-brief-fingerprint': 'f'.repeat(64) })), '--trace', trace, '--now', NOW]);
  assert.equal(wrongFp.code, 3);
  const badEnum = cli(['outcome', writeJson(outcome({ 'task-id': 'l-1', outcome: 'great' })), '--trace', trace, '--now', NOW]);
  assert.equal(badEnum.code, 2);

  const before = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  appendFileSync(join(trace, 'ledger.jsonl'), '{"task-id": "l-1", "seq": 5, broken\n');
  const corrupt = cli(['decide', writeJson(req({ taskId: 'l-1' })), '--trace', trace]);
  assert.equal(corrupt.code, 4);
  assert.match(corrupt.stderr, /ledger line \d+ is unparseable; refusing to read or append/);
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), `${before}{"task-id": "l-1", "seq": 5, broken\n`);
});

test('determinism: the same request and ledger give a byte-identical decision file', () => {
  const a = tmp();
  const b = tmp();
  run(req({ taskId: 'det-1' }), { traceDir: a });
  run(req({ taskId: 'det-1' }), { traceDir: b });
  assert.equal(readFileSync(join(a, 'decisions', 'det-1-1.json'), 'utf8'), readFileSync(join(b, 'decisions', 'det-1-1.json'), 'utf8'));
  assert.equal(readFileSync(join(a, 'ledger.jsonl'), 'utf8'), readFileSync(join(b, 'ledger.jsonl'), 'utf8'));
});

// ---------------------------------------------------------------------------------------------
// Learning loop
// ---------------------------------------------------------------------------------------------
function cycle(trace, taskId, category, profile, value, deviation) {
  const d = run(req({ taskId, category }), { traceDir: trace });
  dispatch(taskId, profile, { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, deviation });
  recordOutcome(outcome({ 'task-id': taskId, outcome: value, 'owner-profile': profile, 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
}
const failedFix = (trace, taskId) => cycle(trace, taskId, 'fix', 'cc-opus-high', 'verification-failed');
// a qualification run on an unqualified profile: dispatch refuses it (F3), so the record stands for a run the lead
// recorded by hand, outside Holdshort routing (README 'How to add evidence'); it is marked as a deviation
function handQualificationRun(trace, taskId, category, profile, value) {
  const d = run(req({ taskId, category }), { traceDir: trace });
  const p = POLICY.profiles.find((x) => x.id === profile);
  const tuple = `(${p.id}, ${POLICY.harness.id}, anthropic, ${p.model}, ${p.effort}, ${p.config})`;
  appendFileSync(join(trace, 'ledger.jsonl'), `${JSON.stringify({ 'task-id': taskId, seq: 2, kind: 'dispatch', ts: NOW, profile: tuple, counters: { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: d.decision.deadline, 'brief-fingerprint': null, detail: 'host deviation: qualification run recorded by hand', 'outcome-ref': null, deviation: true })}\n`);
  recordOutcome(outcome({ 'task-id': taskId, outcome: value, 'owner-profile': profile, 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
}

test('learning: two verification-failed fixes propose demotion, change no policy, and the next decide names the proposal', () => {
  const trace = tmp();
  failedFix(trace, 'f-1');
  assert.equal(rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW }).proposals.length, 0);
  failedFix(trace, 'f-2');
  const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(r.proposals.map((p) => [p.kind, p.profile, p.category]), [['demote', 'cc-opus-high', 'fix']]);
  assert.match(r.text, /PROPOSAL demote cc-opus-high from fix: 2 consecutive verification-failed \(f-1, f-2\); not applied/);
  assert.equal(r.stats.stats['cc-opus-high'].fix['verification-failed'], 2);
  assert.equal(readFileSync(POLICY_PATH, 'utf8'), POLICY_TEXT);
  const next = run(req({ taskId: 'f-3', category: 'fix' }), { traceDir: trace });
  assert.equal(next.decision.profile, 'cc-opus-high'); // routed by the policy as it stands
  assert.ok(next.decision.uncertainty.some((u) => /pending proposal \(not applied\): demote cc-opus-high from fix/.test(u)));
  assert.match(next.text, /^Uncertainty: .*pending proposal \(not applied\): demote cc-opus-high from fix/m);
  rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const first = readFileSync(join(trace, 'qualification-stats.json'), 'utf8');
  const cliRate = cli(['rate', '--trace', trace, '--now', NOW]);
  assert.equal(cliRate.code, 0, cliRate.stderr);
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), first);
  // an accepted outcome in between breaks "consecutive"
  const t2 = tmp();
  failedFix(t2, 'g-1');
  cycle(t2, 'g-2', 'fix', 'cc-opus-high', 'accepted');
  failedFix(t2, 'g-3');
  assert.equal(rate({ traceDir: t2, policyPath: POLICY_PATH, now: NOW }).proposals.length, 0);
});

test('learning: cost-overrun demotes, three accepted hand-recorded qualification runs propose qualification, near expiry is flagged', () => {
  const trace = tmp();
  cycle(trace, 'c-1', 'review', 'cc-opus-high', 'cost-overrun');
  for (const id of ['q-1', 'q-2']) handQualificationRun(trace, id, 'build-core', 'cc-fable-high', 'accepted');
  assert.ok(!rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW }).proposals.some((p) => p.kind === 'qualify'), 'two accepted outcomes are not enough');
  handQualificationRun(trace, 'q-3', 'build-core', 'cc-fable-high', 'accepted');
  const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: '2027-01-05T00:00:00Z' });
  const kinds = r.proposals.map((p) => `${p.kind} ${p.profile} ${p.category}`);
  assert.ok(kinds.includes('demote cc-opus-high review'), kinds.join('|'));
  assert.ok(kinds.includes('qualify cc-fable-high build-core'), kinds.join('|'));
  assert.equal(r.stats.stats['cc-fable-high']['build-core'].deviations, 3);
  assert.ok(r.flags.some((f) => f.profile === 'cc-opus-high' && /expires 2027-01-15/.test(f.reason)));
  assert.equal(rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW }).flags.length, 0);
});

// ---------------------------------------------------------------------------------------------
// Golden: the lead's hand-walked decisions
// ---------------------------------------------------------------------------------------------
const goldenDir = join(HERE, 'trace', 'decisions');
// the hand-walked decisions were walked under host-policy-1, frozen as a fixture (trace/policies/host-policy-1.json,
// never edited; unit sr-policy-2): each golden is decided through the CLI with --policy on that fixture's feature-off
// derivative (R1(a)), so a policy revision never moves a golden
const FIXTURE_POLICY_PATH = join(HERE, 'trace', 'policies', 'host-policy-1.json');
const featureOff = (p) => `${JSON.stringify(Object.fromEntries(Object.entries(p).filter(([k]) => k !== 'usage-windows')), null, 2)}\n`;
function fixtureOffPath() {
  const path = archivedPath(tmp(), 'host-policy-1-off.json');
  writeFileSync(path, featureOff(JSON.parse(readFileSync(FIXTURE_POLICY_PATH, 'utf8'))));
  return path;
}
function cliDecide(request, policyPath) {
  const trace = tmp();
  const r = cli(['decide', writeJson(request), '--trace', trace, '--policy', policyPath]);
  assert.equal(r.code, 0, r.stderr);
  return JSON.parse(readFileSync(join(trace, 'decisions', `${request.taskId}-1.json`), 'utf8'));
}
const HAND = readdirSync(goldenDir).filter((f) => f.startsWith('hand-')).sort();
for (const file of HAND) {
  test(`golden: ${file} is reproduced exactly under its fixture host-policy-1 (--policy)`, () => {
    const golden = JSON.parse(readFileSync(join(goldenDir, file), 'utf8'));
    const decided = cliDecide(golden.request, fixtureOffPath());
    assert.equal(decided.bindings['policy-revision'], 'host-policy-1');
    const got = decided.decision;
    const want = golden.decision;
    for (const k of ['route', 'profile', 'isolation', 'owner', 'human-gate', 'nested-allowed', 'max-nesting-depth', 'estimated-tokens', 'all-in-bound-usd', 'eligible-ordered', 'advisory']) {
      assert.deepEqual(got[k], want[k], k);
    }
    // the hand-walked decisions predate the usage windows and are never hand-edited: uncertainty is compared after
    // dropping every 'usage windows:' line (lead's ruling R1(b)); everything else stays an exact comparison
    const dropUsage = (lines) => lines.filter((l) => !l.startsWith('usage windows:'));
    assert.deepEqual(dropUsage(got.uncertainty), dropUsage(want.uncertainty), 'uncertainty');
    assert.deepEqual(Object.keys(got.candidates), Object.keys(want.candidates), 'the five host-policy-1 profiles, in order');
    for (const [id, c] of Object.entries(want.candidates)) {
      assert.equal(got.candidates[id].eligible, c.eligible, id);
      if (c.eligible) {
        for (const k of ['kind', 'all-in-bound-usd', 'work-bound-usd', 'review-bound-usd']) assert.equal(got.candidates[id][k], c[k], `${id} ${k}`);
      } else {
        assert.equal(got.candidates[id]['first-failing-gate'], c['first-failing-gate'], id);
        assert.ok(got.candidates[id].reason.includes(c.reason), `${id}: "${got.candidates[id].reason}" lacks "${c.reason}"`);
      }
    }
  });
}

test('monotonic task clock: decide, dispatch and outcome refuse a `now` earlier than the task\'s latest ledger event', () => {
  const trace = tmp();
  const d = run(req({ taskId: 'm-1', now: '2026-10-17T20:00:00Z' }), { traceDir: trace });
  const early = cli(['decide', writeJson(req({ taskId: 'm-1', now: '2026-10-17T19:59:59Z' })), '--trace', trace]);
  assert.equal(early.code, 2);
  assert.match(early.stderr, /now 2026-10-17T19:59:59Z precedes the latest ledger event for m-1 \(2026-10-17T20:00:00Z\)/);
  const earlyDispatch = cli(['dispatch', 'm-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', '2026-10-17T19:00:00Z']);
  assert.equal(earlyDispatch.code, 2);
  dispatch('m-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: '2026-10-17T20:00:00Z' });
  const earlyOutcome = cli(['outcome', writeJson(outcome({ 'task-id': 'm-1', 'original-brief-fingerprint': d.briefFingerprint })), '--trace', trace, '--now', '2026-10-17T19:00:00Z']);
  assert.equal(earlyOutcome.code, 2);
  assert.deepEqual(readLedger(trace).map((r) => r.kind), ['decision', 'dispatch']);
});

test('S08-shaped dispatch: with calls-per-task dispatches already recorded, dispatch refuses (exit 3) and writes nothing', () => {
  const trace = tmp();
  const ids = [...FIVE, 'cc-opus-high'];
  const recs = dispatchRecords('s-1', ids).map((r, i) => ({ ...r, counters: { ...r.counters, 'repairs-used': i === 5 ? 1 : 0 } }));
  const decided = { ...recs[1], seq: 7, kind: 'decision', counters: recs[5].counters, detail: 'route delegate (hand-walked)' };
  writeFileSync(join(trace, 'ledger.jsonl'), [...recs, decided].map((r) => JSON.stringify(r)).join('\n') + '\n');
  const before = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const out = cli(['dispatch', 's-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(out.code, 3);
  assert.match(out.stderr, /call slots exhausted: 6 used \+ 1 > 6 calls-per-task/);
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), before);
});

test('R01-R03 under a profile rename: the same model, effort and config under a new id is still the same profile', () => {
  const trace = tmp();
  const fixReq = (over) => req({ taskId: 'rn-1', category: 'fix', ...over });
  const first = run(fixReq(), { traceDir: trace });
  dispatch('rn-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const prev = outcome({ 'task-id': 'rn-1', 'original-brief-fingerprint': first.briefFingerprint });
  recordOutcome(prev, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const second = run(fixReq({ previousResult: prev }), { traceDir: trace });
  dispatch('rn-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  recordOutcome({ ...prev, 'original-brief-fingerprint': second.briefFingerprint }, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const renamed = policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high').id = 'cc-opus-renamed'; });
  const third = decide(fixReq({ previousResult: { ...prev, 'owner-profile': OPUS_TUPLE } }), { traceDir: trace, policyPath: renamed });
  assert.equal(third.decision.candidates['cc-opus-renamed']['first-failing-gate'], 4);
  assert.match(third.decision.candidates['cc-opus-renamed'].reason, /same-profile repairs exhausted/);
  const out = cli(['dispatch', 'rn-1', 'cc-opus-renamed', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', renamed, '--now', NOW, '--deviation', 'rename']);
  assert.equal(out.code, 3);
  assert.match(out.stderr, /same-profile repairs exhausted/);
});

test('F1 pre-dispatch recheck (gates.md binding item 3): an expiry crossing, a revocation or a changed route between decide and dispatch refuses the dispatch', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  // (A) the capability fingerprint expires between decide and dispatch
  const d = run(req({ taskId: 'pb-1', category: 'fix', now: '2027-01-14T23:00:00Z', deadline: '2027-01-15T06:00:00Z' }), { traceDir: trace });
  assert.equal(d.decision.profile, 'cc-opus-high');
  let before = readFileSync(ledger, 'utf8');
  const expired = cli(['dispatch', 'pb-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', '2027-01-15T00:30:00Z']);
  assert.equal(expired.code, 3, expired.stdout);
  assert.match(expired.stderr, /pre-dispatch recheck refused cc-opus-high \(decision seq 1\): gate 2: missing or stale capability fingerprint \(expired 2027-01-15\)/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // (B) the data class is revoked between decide and dispatch: revocation wins over the stored decision
  run(req({ taskId: 'pb-2' }), { traceDir: trace });
  const revoked = policyWith((p) => {
    p.authorization['data-classes-forbidden'].push('repo-code');
    p.authorization['data-classes-permitted'] = [];
  });
  before = readFileSync(ledger, 'utf8');
  const rev = cli(['dispatch', 'pb-2', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', revoked, '--now', NOW]);
  assert.equal(rev.code, 3, rev.stdout);
  assert.match(rev.stderr, /pre-dispatch recheck refused cc-opus-high \(decision seq 1\): gate 1: data class 'repo-code' is forbidden/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // (C) the decided profile is still eligible but no longer the route's choice (a price change)
  const repriced = policyWith((p) => { p.prices[OPUS.model].output_rate_per_mtok = 500; });
  const moved = cli(['dispatch', 'pb-2', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', repriced, '--now', NOW]);
  assert.equal(moved.code, 3, moved.stdout);
  assert.match(moved.stderr, /pre-dispatch recheck: the route changed since decision seq 1 \(now delegate cc-fable-high\); decide again/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // (D) unchanged evidence: the decided dispatch goes through
  assert.equal(dispatch('pb-2', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }).detail, 'dispatch as decided (decision seq 1)');
  // (E) a decision record with no decision file behind it is unknown evidence: refused, nothing appended
  const bare = tmp();
  const hand = { 'task-id': 'pb-3', seq: 1, kind: 'decision', ts: NOW, profile: OPUS_TUPLE, counters: { 'calls-used': 0, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: DEADLINE, 'brief-fingerprint': null, detail: 'route delegate (hand-walked)', 'outcome-ref': null };
  writeFileSync(join(bare, 'ledger.jsonl'), `${JSON.stringify(hand)}\n`);
  const noFile = cli(['dispatch', 'pb-3', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', bare, '--now', NOW]);
  assert.equal(noFile.code, 3, noFile.stdout);
  assert.match(noFile.stderr, /decision file pb-3-1\.json is missing: the route cannot be rechecked before dispatch/);
  assert.equal(readLedger(bare).length, 1);
});

test('F3: a host deviation is refused unless the deviating profile passes Gates 1-4 on the stored request', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  run(req({ taskId: 'dv-1', category: 'fix' }), { traceDir: trace });
  const before = readFileSync(ledger, 'utf8');
  // no capability fingerprint: a Gate 2 failure is never dispatched, deviation or not (spec-v2 §11.2, §11.10, §12)
  const unq = cli(['dispatch', 'dv-1', 'cc-sonnet-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'try it']);
  assert.equal(unq.code, 3, unq.stdout);
  assert.match(unq.stderr, /pre-dispatch recheck refused deviation cc-sonnet-high \(decision seq 1\): gate 2: missing or stale capability fingerprint \(qualified-at null\)/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // qualified for other categories but not this one: still Gate 2
  run(req({ taskId: 'dv-2', category: 'build-core' }), { traceDir: trace });
  const other = cli(['dispatch', 'dv-2', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'qualification run']);
  assert.equal(other.code, 3, other.stdout);
  assert.match(other.stderr, /gate 2: .*cc-fable-high not qualified for build-core/);
  // an eligible profile that is not the route's choice is an allowed, marked deviation
  const ok = dispatch('dv-1', 'cc-fable-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, deviation: 'second-cheapest eligible' });
  assert.equal(ok.deviation, true);
  assert.match(ok.detail, /^host deviation: second-cheapest eligible; route said cc-opus-high/);
});

test('F4: a superseding outcome for the same dispatch replaces the first in the learning step; it is not counted twice', () => {
  const trace = tmp();
  const d = run(req({ taskId: 'sup-1', category: 'fix' }), { traceDir: trace });
  dispatch('sup-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const o = outcome({ 'task-id': 'sup-1', 'original-brief-fingerprint': d.briefFingerprint });
  recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW }); // spec-v2 §10.5: a superseding outcome appends
  const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(r.proposals, []);
  assert.equal(r.stats.stats['cc-opus-high'].fix['verification-failed'], 1);
  assert.equal(r.stats['outcomes-counted'], 1);
  // the latest outcome wins: a superseding accepted outcome leaves no failure behind
  recordOutcome({ ...o, outcome: 'accepted' }, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const r2 = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(r2.stats.stats['cc-opus-high'].fix['verification-failed'], 0);
  assert.equal(r2.stats.stats['cc-opus-high'].fix.accepted, 1);
});

test('F5: a ledger whose last line has no trailing newline is refused (exit 4) before anything is appended', () => {
  const trace = tmp();
  run(req({ taskId: 'nl-1' }), { traceDir: trace });
  const path = join(trace, 'ledger.jsonl');
  const stripped = readFileSync(path, 'utf8').replace(/\n$/, '');
  writeFileSync(path, stripped);
  const out = cli(['dispatch', 'nl-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(out.code, 4, out.stdout);
  assert.match(out.stderr, /ledger does not end with a newline/);
  assert.equal(readFileSync(path, 'utf8'), stripped);
  assert.equal(cli(['status', 'nl-1', '--trace', trace]).code, 4);
});

// ---------------------------------------------------------------------------------------------
// F6: enforced duties the README claims, each pinned by its own refusal
// ---------------------------------------------------------------------------------------------
test('F6 dispatch deadline: a fresh decision dispatched at now == deadline is refused by dispatch\'s own deadline check', () => {
  const trace = tmp();
  run(req({ taskId: 'dl-1' }), { traceDir: trace });
  const before = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const out = cli(['dispatch', 'dl-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', DEADLINE]);
  assert.equal(out.code, 3, out.stdout);
  assert.match(out.stderr, /deadline 2026-10-18T06:00:00Z reached: now 2026-10-18T06:00:00Z is not strictly before it/);
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), before);
});

test('F6 reconcile first: a same-profile re-dispatch with no outcome for the earlier dispatch is refused', () => {
  const trace = tmp();
  run(req({ taskId: 'rc-1' }), { traceDir: trace });
  dispatch('rc-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  run(req({ taskId: 'rc-1' }), { traceDir: trace }); // decided again without recording an outcome
  const out = cli(['dispatch', 'rc-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(out.code, 3, out.stdout);
  assert.match(out.stderr, /previous dispatch of cc-opus-high \(seq 2\) has no outcome; reconcile before any re-dispatch/);
});

test('F6 one dispatch per delegate decision: a different profile after the decision was dispatched is refused, deviation or not', () => {
  const trace = tmp();
  run(req({ taskId: 'ad-1' }), { traceDir: trace });
  dispatch('ad-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const out = cli(['dispatch', 'ad-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'second opinion']);
  assert.equal(out.code, 3, out.stdout);
  assert.match(out.stderr, /decision seq 1 for ad-1 was already dispatched \(seq 2\); decide again/);
});

test('F6 outcome after decision: once an outcome follows the decision, no further dispatch of its set without a fresh decision', () => {
  const trace = tmp();
  const d = run(req({ taskId: 'sp-1', uncertainty: 'high', hostOptIns: { speculative: true } }), { traceDir: trace });
  assert.equal(d.route, 'speculative');
  dispatch('sp-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  recordOutcome(outcome({ 'task-id': 'sp-1', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const out = cli(['dispatch', 'sp-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(out.code, 3, out.stdout);
  assert.match(out.stderr, /an outcome \(seq 3\) follows the latest decision \(seq 1\); decide again with previousResult first/);
});

test('F6 ledger integrity: a seq gap and a parseable non-§10.5 line are refused (exit 4) with nothing appended', () => {
  const base = { 'task-id': 'li-1', kind: 'decision', ts: NOW, profile: OPUS_TUPLE, counters: { 'calls-used': 0, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: DEADLINE, 'brief-fingerprint': null, detail: 'route delegate (hand)', 'outcome-ref': null };
  const gap = tmp();
  writeFileSync(join(gap, 'ledger.jsonl'), `${JSON.stringify({ ...base, seq: 1 })}\n${JSON.stringify({ ...base, seq: 3 })}\n`);
  const gapBefore = readFileSync(join(gap, 'ledger.jsonl'), 'utf8');
  const g = cli(['decide', writeJson(req({ taskId: 'li-2' })), '--trace', gap]);
  assert.equal(g.code, 4, g.stdout);
  assert.match(g.stderr, /ledger line 2: seq 3 for li-1 does not follow 1; refusing to read or append/);
  assert.equal(readFileSync(join(gap, 'ledger.jsonl'), 'utf8'), gapBefore);
  const schema = tmp();
  writeFileSync(join(schema, 'ledger.jsonl'), `${JSON.stringify({ ...base, seq: 1, kind: 'payment' })}\n`);
  const schemaBefore = readFileSync(join(schema, 'ledger.jsonl'), 'utf8');
  const s = cli(['decide', writeJson(req({ taskId: 'li-2' })), '--trace', schema]);
  assert.equal(s.code, 4, s.stdout);
  assert.match(s.stderr, /ledger line 1 is not a §10\.5 LedgerRecord \(kind\); refusing to read or append/);
  assert.equal(readFileSync(join(schema, 'ledger.jsonl'), 'utf8'), schemaBefore);
});

test('F6 project stop: a failing research gate blocks every candidate at Gate 1 and names the stop', () => {
  const d = computeDecision(req({ projectStop: { redSuite: false, gateOff: false, researchGateFailing: true } }), loadPolicy(POLICY_PATH), []);
  assert.equal(d.route, 'blocked');
  for (const p of POLICY.profiles) {
    assert.equal(d.candidates[p.id]['first-failing-gate'], 1, p.id);
    assert.equal(d.candidates[p.id].reason, 'project stop: research gate failing on the project');
  }
});

test('F6 Brief attempts: the first decision allows one repair, the repair decision leaves none', () => {
  const trace = tmp();
  const first = run(req({ taskId: 'at-1', category: 'fix' }), { traceDir: trace });
  assert.equal(first.brief.attempts, 1);
  dispatch('at-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const prev = outcome({ 'task-id': 'at-1', 'original-brief-fingerprint': first.briefFingerprint });
  recordOutcome(prev, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const repair = run(req({ taskId: 'at-1', category: 'fix', previousResult: prev }), { traceDir: trace });
  assert.equal(repair.decision.profile, 'cc-opus-high');
  assert.equal(repair.brief.attempts, 0);
});

test('F7: an unpriced model is a deliberate Gate 4 reject in this host (no silent zero, no unranked bound); the route moves to the next priced candidate', () => {
  const unpriced = loadPolicy(policyWith((p) => { delete p.prices[OPUS.model]; }));
  const d = computeDecision(req({ category: 'fix' }), unpriced, []);
  assert.equal(d.candidates['cc-opus-high']['first-failing-gate'], 4);
  assert.equal(d.candidates['cc-opus-high'].reason, `unknown price for ${OPUS.model}: the bound cannot be computed (no silent zero)`);
  assert.equal(d.route, 'delegate');
  assert.equal(d.profile, 'cc-fable-high');
  assert.ok(d['all-in-bound-usd'] > 0);
});

test('F8: the required reviewer is drawn from the candidates and gate-walked (Gates 1-2 against the review median)', () => {
  const policy = loadPolicy(POLICY_PATH);
  // the host offered only cc-fable-high: the review is priced at cc-fable-high, not at a profile outside the list
  const only = computeDecision(req({ category: 'fix', candidates: ['cc-fable-high'] }), policy, []);
  assert.equal(only.route, 'delegate');
  assert.equal(only['review-profile'], 'cc-fable-high');
  assert.equal(only.candidates['cc-fable-high']['review-bound-usd'], 10.45);
  assert.equal(only['all-in-bound-usd'], 21.1);
  // a reviewer whose tested headroom is below the review median fails Gate 2 as a reviewer; the next one reviews
  const tight = loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high')['headroom-tested'] = 200000; }));
  const t = computeDecision(req({ category: 'fix' }), tight, []);
  assert.equal(t.profile, 'cc-opus-high'); // 193000 fix tokens still fit as the worker
  assert.equal(t['review-profile'], 'cc-fable-high');
  assert.match(t['review-candidates']['cc-opus-high'], /^gate 2: context: 209000 tokens not below headroom-tested 200000 on cc-opus-high/);
  // no candidate can review: blocked at Gate 3 before start, naming why
  const none = computeDecision(req({ category: 'fix', candidates: ['cc-opus-high'] }), loadPolicy(policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high')['qualified-for'] = ['fix']; })), []);
  assert.equal(none.route, 'blocked');
  assert.equal(none.candidates['cc-opus-high']['first-failing-gate'], 3);
  assert.match(none.candidates['cc-opus-high'].reason, /verification prerequisite missing: no candidate passes Gates 1-2 as reviewer for 'fresh re-review' \(cc-opus-high: gate 2: .*cc-opus-high not qualified for review\)/);
  // Gate 1 applies to the reviewer too: a delegated review needs worktree+branch even when the work itself is direct
  const dirOnly = loadPolicy(policyWith((p) => {
    p.isolation.capability = 'directory';
    p.categories['docs-mechanical'].verification = ['review the diff'];
  }));
  const tiny = computeDecision(req({ category: 'docs-mechanical', estimatedTokens: 1000 }), dirOnly, []);
  assert.equal(tiny.route, 'blocked');
  assert.equal(tiny.candidates['cc-fable-xhigh']['first-failing-gate'], 3);
  assert.match(tiny['review-candidates']['cc-opus-high'], /^gate 1: isolation worktree\+branch required; host provides at most directory/);
});

// ---------------------------------------------------------------------------------------------
// Fix round 2 (N1-N6)
// ---------------------------------------------------------------------------------------------
// a policy copy in which cc-sonnet-high is qualified for review, so a speculative review set is
// [cc-sonnet-high, cc-opus-high] and cc-fable-high is an eligible profile outside the set
const sonnetReviewPolicy = (more = () => {}) => policyWith((p) => {
  Object.assign(p.profiles.find((x) => x.id === 'cc-sonnet-high'), { 'qualified-for': ['review'], 'qualified-at': '2026-10-17', expires: '2027-01-15', 'context-tested': 1000000, 'headroom-tested': 352000 });
  more(p);
});

test('N1: a speculative set is capped at its shared-budget calls, and a speculative route admits no host deviation', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  const pol = sonnetReviewPolicy();
  const d = decide(req({ taskId: 'sc-1', uncertainty: 'high', hostOptIns: { speculative: true } }), { traceDir: trace, policyPath: pol });
  assert.equal(d.route, 'speculative');
  assert.deepEqual(d.decision['speculative-set'].candidates.map((c) => c.profile), ['cc-sonnet-high', 'cc-opus-high']);
  assert.equal(d.record['speculative-calls'], 2); // the set's hard ceiling travels with the decision record
  // (a) a deviation outside the set is refused before any member is dispatched, with or without --deviation
  let before = readFileSync(ledger, 'utf8');
  const dev = cli(['dispatch', 'sc-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', pol, '--now', NOW, '--deviation', 'a third opinion']);
  assert.equal(dev.code, 3, dev.stdout);
  assert.match(dev.stderr, /decision seq 1 is speculative: dispatching cc-fable-high outside its set \(cc-sonnet-high, cc-opus-high\) is refused; a speculative route admits no host deviation/);
  const bare = cli(['dispatch', 'sc-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', pol, '--now', NOW]);
  assert.equal(bare.code, 3, bare.stdout);
  assert.match(bare.stderr, /a speculative route admits no host deviation/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // (b) both members dispatch as decided
  assert.equal(dispatch('sc-1', 'cc-sonnet-high', { projectStop: CLEAR, traceDir: trace, policyPath: pol, now: NOW }).detail, 'dispatch as decided (decision seq 1)');
  assert.equal(dispatch('sc-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: pol, now: NOW }).detail, 'dispatch as decided (decision seq 1)');
  // (c) the set has spent its shared budget: a third dispatch is refused at the ceiling
  before = readFileSync(ledger, 'utf8');
  const third = cli(['dispatch', 'sc-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', pol, '--now', NOW, '--deviation', 'a third opinion']);
  assert.equal(third.code, 3, third.stdout);
  assert.match(third.stderr, /speculative set of decision seq 1 has used its shared budget: 2 of 2 calls dispatched; the shared budget is a hard ceiling across the set \(spec-v2 §8\.4\); decide again/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // (d) the review finding's probe on host-policy-1: the lead profile as a third member is refused too
  const t2 = tmp();
  decide(req({ taskId: 'sc-2', uncertainty: 'high', hostOptIns: { speculative: true } }), { traceDir: t2, policyPath: POLICY_PATH });
  dispatch('sc-2', 'cc-opus-high', { projectStop: CLEAR, traceDir: t2, policyPath: POLICY_PATH, now: NOW });
  dispatch('sc-2', 'cc-fable-high', { projectStop: CLEAR, traceDir: t2, policyPath: POLICY_PATH, now: NOW });
  const lead = cli(['dispatch', 'sc-2', 'cc-fable-xhigh', '--project-stop', CLEAR_JSON, '--trace', t2, '--now', NOW, '--deviation', 'one more']);
  assert.equal(lead.code, 3, lead.stdout);
  assert.deepEqual(readLedger(t2).map((r) => r.kind), ['decision', 'dispatch', 'dispatch']);
});

test('N2: reconcile first: no dispatch while an earlier dispatch of the task has no outcome, except the other members of the same speculative decision', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  // the review's probe: a fresh decision naming a different profile while the first dispatch is open
  const first = run(req({ taskId: 'ip-1', category: 'fix' }), { traceDir: trace });
  dispatch('ip-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const fresh = run(req({ taskId: 'ip-1', category: 'fix', candidates: ['cc-fable-high'] }), { traceDir: trace });
  assert.equal(fresh.decision.profile, 'cc-fable-high');
  let before = readFileSync(ledger, 'utf8');
  const open = cli(['dispatch', 'ip-1', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(open.code, 3, open.stdout);
  assert.match(open.stderr, /previous dispatch of cc-opus-high \(seq 2\) has no outcome; reconcile before any re-dispatch \(spec-v2 §12\)/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // reconciled: an outcome names the open dispatch, a fresh decision follows it, and the other profile dispatches
  const prev = outcome({ 'task-id': 'ip-1', outcome: 'cancelled', 'original-brief-fingerprint': first.briefFingerprint });
  assert.equal(recordOutcome(prev, { traceDir: trace, policyPath: POLICY_PATH, now: NOW })['dispatch-seq'], 2);
  run(req({ taskId: 'ip-1', category: 'fix', candidates: ['cc-fable-high'], previousResult: prev }), { traceDir: trace });
  assert.equal(dispatch('ip-1', 'cc-fable-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }).detail, 'dispatch as decided (decision seq 5)');
  // the exception is the same speculative decision only: a member of a later decision waits for the open one
  const t2 = tmp();
  const spec = { uncertainty: 'high', hostOptIns: { speculative: true } };
  run(req({ taskId: 'ip-2', ...spec }), { traceDir: t2 });
  dispatch('ip-2', 'cc-opus-high', { projectStop: CLEAR, traceDir: t2, policyPath: POLICY_PATH, now: NOW });
  run(req({ taskId: 'ip-2', ...spec }), { traceDir: t2 }); // decided again with the first member still open
  before = readFileSync(join(t2, 'ledger.jsonl'), 'utf8');
  const later = cli(['dispatch', 'ip-2', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', t2, '--now', NOW]);
  assert.equal(later.code, 3, later.stdout);
  assert.match(later.stderr, /previous dispatch of cc-opus-high \(seq 2\) has no outcome; reconcile before any re-dispatch/);
  assert.equal(readFileSync(join(t2, 'ledger.jsonl'), 'utf8'), before);
});

test('N3: an as-decided dispatch is refused when the recomputed Brief differs from the decided one (call limit, deadline cap)', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  // the review's probe: calls-per-task lowered between decide and dispatch while the route stays cc-opus-high
  const d = run(req({ taskId: 'cl-1', category: 'fix' }), { traceDir: trace });
  assert.equal(d.brief.allowance.calls, 6);
  const before = readFileSync(ledger, 'utf8');
  const three = policyWith((p) => { p.accounting.strict['calls-per-task'] = 3; });
  const calls = cli(['dispatch', 'cl-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', three, '--now', NOW]);
  assert.equal(calls.code, 3, calls.stdout);
  assert.match(calls.stderr, /pre-dispatch recheck: the Brief changed since decision seq 1; decide again \(changed: allowance, stop-triggers\)/);
  // a changed deadline cap (12 h -> 6 h) moves allowance.deadline and the stop trigger that names it
  const six = policyWith((p) => { p.accounting.strict['deadline-per-task-hours'] = 6; });
  const cap = cli(['dispatch', 'cl-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', six, '--now', NOW]);
  assert.equal(cap.code, 3, cap.stdout);
  assert.match(cap.stderr, /the Brief changed since decision seq 1; decide again \(changed: allowance, stop-triggers\)/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // unchanged inputs: the dispatch goes through and records the decided fingerprint
  const ok = dispatch('cl-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.equal(ok['brief-fingerprint'], d.briefFingerprint);
  // the second member of a speculative set is compared with the set's decided Brief: its sibling's dispatch is
  // the decision's own consumption (N1 shows it dispatching), while a lowered call limit still refuses it
  const t2 = tmp();
  const pol = sonnetReviewPolicy();
  decide(req({ taskId: 'cl-2', uncertainty: 'high', hostOptIns: { speculative: true } }), { traceDir: t2, policyPath: pol });
  dispatch('cl-2', 'cc-sonnet-high', { projectStop: CLEAR, traceDir: t2, policyPath: pol, now: NOW });
  const lowered = sonnetReviewPolicy((p) => { p.accounting.strict['calls-per-task'] = 3; });
  const member = cli(['dispatch', 'cl-2', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t2, '--policy', lowered, '--now', NOW]);
  assert.equal(member.code, 3, member.stdout);
  assert.match(member.stderr, /the Brief changed since decision seq 1; decide again \(changed: allowance, stop-triggers\)/);
});

test('N4: dispatch requires the current project-stop state (exit 2 when missing or malformed) and re-walks Gate 1 with it', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  run(req({ taskId: 'ps-1' }), { traceDir: trace }); // decided with every stop clear
  const before = readFileSync(ledger, 'utf8');
  const base = ['dispatch', 'ps-1', 'cc-opus-high', '--trace', trace, '--now', NOW];
  const missing = cli(base);
  assert.equal(missing.code, 2, missing.stdout);
  assert.match(missing.stderr, /dispatch needs the current project-stop state: --project-stop/);
  for (const bad of ['not json', '{"redSuite":false}', '{"redSuite":"no","gateOff":false,"researchGateFailing":false}', '[]']) {
    const out = cli([...base, '--project-stop', bad]);
    assert.equal(out.code, 2, `${bad}: ${out.stdout}`);
  }
  assert.throws(() => dispatch('ps-1', 'cc-opus-high', { traceDir: trace, policyPath: POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 2);
  // a stop that appeared after the decision refuses the dispatch at Gate 1 and names the rule
  const red = cli([...base, '--project-stop', JSON.stringify({ ...CLEAR, redSuite: true })]);
  assert.equal(red.code, 3, red.stdout);
  assert.match(red.stderr, /pre-dispatch recheck refused cc-opus-high \(decision seq 1\): gate 1: project stop: red suite/);
  const off = cli([...base, '--project-stop', JSON.stringify({ ...CLEAR, gateOff: true })]);
  assert.equal(off.code, 3, off.stdout);
  assert.match(off.stderr, /gate 1: project stop: GATE_OFF or --no-verify in use/);
  // a deviation is re-walked with the same current state
  const dev = cli(['dispatch', 'ps-1', 'cc-fable-high', '--trace', trace, '--now', NOW, '--deviation', 'x', '--project-stop', JSON.stringify({ ...CLEAR, researchGateFailing: true })]);
  assert.equal(dev.code, 3, dev.stdout);
  assert.match(dev.stderr, /refused deviation cc-fable-high \(decision seq 1\): gate 1: project stop: research gate failing on the project/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  const ok = cli([...base, '--project-stop', CLEAR_JSON]);
  assert.equal(ok.code, 0, ok.stderr);
});

test('N5: a deviation to the lead-direct profile is refused; the lead works direct only, never as a delegated worker', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  // the review's probe: a build-core decision delegates to cc-opus-high; the lead is direct-unsuitable at 316000 tokens
  const d = run(req({ taskId: 'ld-1', category: 'build-core' }), { traceDir: trace });
  assert.equal(d.decision.profile, 'cc-opus-high');
  assert.equal(d.decision.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: 316000 tokens > direct-max-tokens 15000');
  const before = readFileSync(ledger, 'utf8');
  assert.throws(() => dispatch('ld-1', 'cc-fable-xhigh', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, deviation: 'lead does it as a worker' }),
    (e) => e instanceof RouterError && e.code === 3 && /cc-fable-xhigh is the lead-direct profile \(economics\.lead-direct-profile\): it works direct only, up to direct-max-tokens 15000, and is never dispatched as a delegated worker, --deviation or not/.test(e.message));
  const bare = cli(['dispatch', 'ld-1', 'cc-fable-xhigh', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW]);
  assert.equal(bare.code, 3, bare.stdout);
  assert.match(bare.stderr, /is the lead-direct profile/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
});

test('R3-1: a host deviation is held to the decided Brief too: a changed allowance refuses it, and a deviation whose repair status differs from the decided profile\'s is refused', () => {
  // (A) the re-review's probe: calls-per-task lowered between decide and a deviation dispatch on a delegate route
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  const d = run(req({ taskId: 'dv-1', category: 'fix' }), { traceDir: trace });
  assert.equal(d.decision.profile, 'cc-opus-high');
  assert.equal(d.brief.allowance.calls, 6);
  const before = readFileSync(ledger, 'utf8');
  const three = policyWith((p) => { p.accounting.strict['calls-per-task'] = 3; });
  const r = cli(['dispatch', 'dv-1', 'cc-fable-high', '--deviation', 'second opinion', '--project-stop', CLEAR_JSON, '--trace', trace, '--policy', three, '--now', NOW]);
  assert.equal(r.code, 3, r.stdout);
  assert.match(r.stderr, /pre-dispatch recheck: the Brief changed since decision seq 1; decide again \(changed: allowance, stop-triggers\)/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // unchanged inputs: the deviation goes through, and its record carries the decided Brief's fingerprint - the one
  // Brief the worker is handed (README step 2), which recordOutcome will look for
  const ok = dispatch('dv-1', 'cc-fable-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW, deviation: 'second opinion' });
  assert.equal(ok['brief-fingerprint'], d.briefFingerprint);
  // (B) the decided Brief assumed a fresh profile (attempts 1); a deviation back to the profile that already failed
  // would be a same-profile repair under that Brief, so it is refused: a fresh decision must list the profile
  const t2 = tmp();
  const l2 = join(t2, 'ledger.jsonl');
  const first = run(req({ taskId: 'dv-2', candidates: ['cc-fable-high'] }), { traceDir: t2 });
  assert.equal(first.decision.profile, 'cc-fable-high');
  dispatch('dv-2', 'cc-fable-high', { projectStop: CLEAR, traceDir: t2, policyPath: POLICY_PATH, now: NOW });
  const failed = outcome({ 'task-id': 'dv-2', 'owner-profile': 'cc-fable-high', 'original-brief-fingerprint': first.briefFingerprint });
  recordOutcome(failed, { traceDir: t2, policyPath: POLICY_PATH, now: NOW });
  const second = run(req({ taskId: 'dv-2', previousResult: failed }), { traceDir: t2 });
  assert.equal(second.decision.profile, 'cc-opus-high');
  assert.equal(second.brief.attempts, 1);
  const b2 = readFileSync(l2, 'utf8');
  assert.throws(() => dispatch('dv-2', 'cc-fable-high', { projectStop: CLEAR, traceDir: t2, policyPath: POLICY_PATH, now: NOW, deviation: 'retry the same profile' }),
    (e) => e instanceof RouterError && e.code === 3 && /deviation to cc-fable-high would be a same-profile repair under a Brief decided for a fresh profile \(attempts 1\); decide again with cc-fable-high among the candidates/.test(e.message));
  assert.equal(readFileSync(l2, 'utf8'), b2);
});

test('N6: a request that declares no data class is invalid (exit 2) and is never routed', () => {
  // the review's probe: dataClasses [] used to pass Gate 1 and route to cc-opus-high
  assert.throws(() => computeDecision(req({ dataClasses: [] }), loadPolicy(POLICY_PATH), []),
    (e) => e instanceof RouterError && e.code === 2 && e.message === 'invalid request: declare at least one data class');
  const trace = tmp();
  const out = cli(['decide', writeJson(req({ taskId: 'dc-1', dataClasses: [] })), '--trace', trace]);
  assert.equal(out.code, 2, out.stdout);
  assert.match(out.stderr, /invalid request: declare at least one data class/);
  assert.equal(existsSync(join(trace, 'ledger.jsonl')), false);
  assert.equal(existsSync(join(trace, 'decisions')), false);
});

// ---------------------------------------------------------------------------------------------
// Usage windows (unit sr-windows): Gate 4 on a subscription host. Every reading below is synthetic, built by the
// test relative to its own clock; none is a real rate_limit_event observation.
// ---------------------------------------------------------------------------------------------
const MIN = 60000;
const HOUR = 3600000;
const NOW_MS = Date.parse(NOW);
const isoAt = (ms) => new Date(ms).toISOString().replace('.000Z', 'Z');
const USAGE_BASIS_LINE = `usage windows: coefficients host-declared (${USAGE_POLICY['usage-windows']['coefficient-basis']})`;
const LIVE_BASIS_LINE = `usage windows: coefficients host-declared (${COMMITTED_POLICY['usage-windows']['coefficient-basis']})`;
// a synthetic rate_limit_info as the platform reports it (resetsAt in epoch seconds), relative to `at`
function rateLimitInfo(at, { five = 0.2, seven = 0.05, fiveResetMs = 4 * HOUR, sevenResetMs = 144 * HOUR } = {}) {
  const ms = Date.parse(at);
  return { unifiedWindows: { five_hour: { resetsAt: (ms + fiveResetMs) / 1000, utilization: five }, seven_day: { resetsAt: (ms + sevenResetMs) / 1000, utilization: seven } } };
}
const usageCli = (trace, reading, now, policy = USAGE_POLICY_PATH) => cli(['usage', writeJson(reading), '--trace', trace, '--now', now, '--policy', policy]);
const decideOn = (r, trace, policyPath = USAGE_POLICY_PATH) => decide(r, { traceDir: trace, policyPath });
test('P2-4: the gate walk keeps a space between every profile id and its route kind, whatever the longest id is (cc-sonnet-medium is 16 characters)', () => {
  const trace = tmp();
  usageCli(trace, rateLimitInfo(NOW), NOW, COMMITTED_POLICY_PATH);
  const d = decideOn(req({ taskId: 'gw-1' }), trace, COMMITTED_POLICY_PATH);
  const walk = d.text.split('\n').filter((l) => /^ {2}cc-/.test(l));
  assert.equal(walk.length, COMMITTED_POLICY.profiles.length, `walk lines: ${walk.length}`);   // one line per policy profile
  for (const line of walk) assert.match(line, /^ {2}(\S+) +(direct|delegate) +\S/, line);
  assert.match(d.text, /^ {2}cc-sonnet-medium +delegate +gate 2: /m);
});

// the committed block in a feature-off copy, mutated
const usagePolicy = (mutate = () => {}) => policyWith((p) => { p['usage-windows'] = structuredClone(USAGE_POLICY['usage-windows']); mutate(p['usage-windows'], p); });

test('usage windows: the policy block is validated whole (exit 2): a missing or non-positive coefficient, a reserve >= stop-at, a bad stop-at or length', () => {
  assert.deepEqual(Object.keys(loadPolicy(USAGE_POLICY_PATH)['usage-windows'].windows), ['five_hour', 'seven_day']);
  const coefficient = /^invalid policy: usage-windows\.windows\.five_hour\.utilization-per-mtok must be a finite number > 0 \(a window with no coefficient cannot be projected; declare one with its basis\)$/;
  const cases = [
    [(u) => { delete u.windows.five_hour['utilization-per-mtok']; }, coefficient],
    [(u) => { u.windows.five_hour['utilization-per-mtok'] = null; }, coefficient],
    [(u) => { u.windows.five_hour['utilization-per-mtok'] = 0; }, coefficient],
    [(u) => { u.windows.five_hour['utilization-per-mtok'] = -0.24; }, coefficient],
    [(u) => { u.windows.five_hour['utilization-per-mtok'] = '0.24'; }, coefficient],
    [(u) => { u.windows.seven_day['lead-reserve'] = 0.9; }, /^invalid policy: usage-windows\.windows\.seven_day\.lead-reserve must be in \[0, stop-at\) \(lead-reserve 0\.9, stop-at 0\.9\)$/],
    [(u) => { u.windows.seven_day['lead-reserve'] = -0.01; }, /seven_day\.lead-reserve must be in \[0, stop-at\)/],
    [(u) => { u.windows.five_hour['stop-at'] = 1.01; }, /^invalid policy: usage-windows\.windows\.five_hour\.stop-at must be in \(0, 1\]$/],
    [(u) => { u.windows.five_hour['stop-at'] = 0; }, /five_hour\.stop-at must be in \(0, 1\]/],
    [(u) => { u.windows.five_hour['length-seconds'] = 18000.5; }, /^invalid policy: usage-windows\.windows\.five_hour\.length-seconds must be a positive integer \(at most 2\^53 - 1\)$/],
    [(u) => { u['reading-max-age-minutes'] = 0; }, /^invalid policy: usage-windows\.reading-max-age-minutes must be a number > 0$/],
    [(u) => { delete u['coefficient-basis']; }, /^invalid policy: usage-windows\.coefficient-basis missing/],
    [(u) => { u.source = ''; }, /^invalid policy: usage-windows\.source missing/],
    [(u) => { u.windows = {}; }, /^invalid policy: usage-windows\.windows must name at least one window$/]
  ];
  for (const [mutate, re] of cases) {
    const path = usagePolicy(mutate);
    assert.throws(() => loadPolicy(path), (e) => e instanceof RouterError && e.code === 2 && re.test(e.message), String(re));
  }
  const out = cli(['decide', writeJson(req({ taskId: 'pv-1' })), '--trace', tmp(), '--policy', usagePolicy(cases[0][0])]);
  assert.equal(out.code, 2, out.stdout);
  assert.match(out.stderr, /usage-windows\.windows\.five_hour\.utilization-per-mtok must be a finite number > 0/);
  // a complete block in a copy loads, and leaves everything else as it was
  assert.equal(loadPolicy(usagePolicy())['usage-windows']['reading-max-age-minutes'], 30);
});

test('usage: a reading is appended to trace/usage.jsonl in any of three forms, normalised; the ledger is untouched', () => {
  const trace = tmp();
  const info = rateLimitInfo(NOW);
  const a = usageCli(trace, info, NOW);
  assert.equal(a.code, 0, a.stderr);
  assert.match(a.stdout, /^usage reading recorded: 2026-10-17T19:00:00Z five_hour 0\.2 \(resets 2026-10-17T23:00:00Z\), seven_day 0\.05 \(resets 2026-10-23T19:00:00Z\)$/m);
  assert.equal(usageCli(trace, info.unifiedWindows, isoAt(NOW_MS + MIN)).code, 0);
  const normalised = { windows: { five_hour: { utilization: 0.3, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.07, 'resets-at': '2026-10-23T19:00:00Z' } }, note: 'synthetic, normalised form' };
  const c = usageCli(trace, normalised, isoAt(NOW_MS + 2 * MIN));
  assert.equal(c.code, 0, c.stderr);
  const recs = readFileSync(join(trace, 'usage.jsonl'), 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l));
  const windows = { five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z' }, seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z' } };
  assert.deepEqual(recs, [
    { ts: NOW, windows, source: 'rate_limit_event', note: null },
    { ts: '2026-10-17T19:01:00Z', windows, source: 'rate_limit_event', note: null },
    { ts: '2026-10-17T19:02:00Z', windows: normalised.windows, source: 'rate_limit_event', note: 'synthetic, normalised form' }
  ]);
  assert.equal(existsSync(join(trace, 'ledger.jsonl')), false);
  // a window the policy does not name is not recorded (the policy decides which windows bind)
  const extra = rateLimitInfo(isoAt(NOW_MS + 3 * MIN));
  extra.unifiedWindows.seven_day_opus = { resetsAt: null, utilization: null };
  assert.equal(usageCli(trace, extra, isoAt(NOW_MS + 3 * MIN)).code, 0);
  assert.deepEqual(Object.keys(JSON.parse(readFileSync(join(trace, 'usage.jsonl'), 'utf8').trim().split('\n').pop()).windows), ['five_hour', 'seven_day']);
  // the feature off: a reading has nothing to bind against
  const off = cli(['usage', writeJson(info), '--trace', tmp(), '--now', NOW]);
  assert.equal(off.code, 2, off.stdout);
  assert.match(off.stderr, /usage windows are not configured in the policy \(no usage-windows block\)/);
});

test('usage: a reading is refused (exit 2, nothing appended) on a missing window, a utilization outside [0,1], a reset not after ts, or a ts not after the previous reading', () => {
  const trace = tmp();
  const path = join(trace, 'usage.jsonl');
  const refusedWith = (reading, now, re) => {
    const before = existsSync(path) ? readFileSync(path, 'utf8') : null;
    const r = usageCli(trace, reading, now);
    assert.equal(r.code, 2, `${re}: ${r.stdout}`);
    assert.match(r.stderr, re);
    assert.equal(existsSync(path) ? readFileSync(path, 'utf8') : null, before);
  };
  const info = rateLimitInfo(NOW);
  const noSeven = { unifiedWindows: { five_hour: info.unifiedWindows.five_hour } };
  refusedWith(noSeven, NOW, /invalid usage reading: window seven_day \(named in the policy\) is missing/);
  const over = structuredClone(info); over.unifiedWindows.five_hour.utilization = 1.2;
  refusedWith(over, NOW, /invalid usage reading: five_hour utilization 1\.2 is not a number in \[0, 1\]/);
  const under = structuredClone(info); under.unifiedWindows.seven_day.utilization = -0.01;
  refusedWith(under, NOW, /invalid usage reading: seven_day utilization -0\.01 is not a number in \[0, 1\]/);
  const text = structuredClone(info); text.unifiedWindows.five_hour.utilization = '0.2';
  refusedWith(text, NOW, /invalid usage reading: five_hour utilization "0\.2" is not a number in \[0, 1\]/);
  const atTs = structuredClone(info); atTs.unifiedWindows.five_hour.resetsAt = NOW_MS / 1000;
  refusedWith(atTs, NOW, /invalid usage reading: five_hour resets-at 2026-10-17T19:00:00Z is not strictly after the reading ts 2026-10-17T19:00:00Z/);
  const noReset = structuredClone(info); delete noReset.unifiedWindows.five_hour.resetsAt;
  refusedWith(noReset, NOW, /invalid usage reading: five_hour resets-at missing or not a time/);
  // a reset further out than one window length cannot describe that window (e.g. milliseconds pasted as seconds)
  const millis = structuredClone(info); millis.unifiedWindows.five_hour.resetsAt = NOW_MS + 4 * HOUR;
  refusedWith(millis, NOW, /invalid usage reading: five_hour resets-at .* is more than one window length \(18000 s\) after the reading ts/);
  refusedWith(['not', 'a', 'reading'], NOW, /invalid usage reading: expected rate_limit_info, its unifiedWindows, or \{ windows: \{ <name>: \{ utilization, resets-at \} \} \}/);
  // monotonic: each reading's ts follows the previous one strictly
  assert.equal(usageCli(trace, info, NOW).code, 0);
  refusedWith(info, NOW, /invalid usage reading: ts 2026-10-17T19:00:00Z does not follow the previous reading's ts 2026-10-17T19:00:00Z \(readings are monotonic\)/);
  refusedWith(rateLimitInfo(isoAt(NOW_MS - MIN)), isoAt(NOW_MS - MIN), /does not follow the previous reading's ts/);
  assert.equal(usageCli(trace, rateLimitInfo(isoAt(NOW_MS + MIN)), isoAt(NOW_MS + MIN)).code, 0);
  assert.equal(readFileSync(path, 'utf8').split('\n').filter(Boolean).length, 2);
  // an unterminated last line is refused like the ledger's (exit 4), before anything is appended
  writeFileSync(path, readFileSync(path, 'utf8').replace(/\n$/, ''));
  const cut = usageCli(trace, rateLimitInfo(isoAt(NOW_MS + 2 * MIN)), isoAt(NOW_MS + 2 * MIN));
  assert.equal(cut.code, 4, cut.stdout);
  assert.match(cut.stderr, /usage\.jsonl does not end with a newline/);
});

test('usage: with no file it prints the latest reading, its age and each window\'s headroom in Mtok', () => {
  const trace = tmp();
  const none = cli(['usage', '--trace', trace, '--now', NOW, '--policy', USAGE_POLICY_PATH]);
  assert.equal(none.code, 0, none.stderr);
  assert.match(none.stdout, /^no usage reading recorded in .*usage\.jsonl; paste one with route\.mjs usage <reading\.json>$/m);
  usageCli(trace, rateLimitInfo(NOW, { five: 0.6 }), NOW);
  const s = cli(['usage', '--trace', trace, '--now', isoAt(NOW_MS + 12 * MIN), '--policy', USAGE_POLICY_PATH]);
  assert.equal(s.code, 0, s.stderr);
  assert.match(s.stdout, /^latest usage reading 2026-10-17T19:00:00Z \(age 12 min, max 30\)$/m);
  // (stop-at - lead-reserve - utilization) / utilization-per-mtok
  assert.match(s.stdout, /^ {2}five_hour: utilization 0\.6, resets 2026-10-17T23:00:00Z, headroom 1\.0417 Mtok \(\(0\.9 - 0\.05 - 0\.6\) \/ 0\.24\)$/m);
  assert.match(s.stdout, /^ {2}seven_day: utilization 0\.05, resets 2026-10-23T19:00:00Z, headroom 13\.3333 Mtok \(\(0\.9 - 0\.05 - 0\.05\) \/ 0\.06\)$/m);
  const stale = cli(['usage', '--trace', trace, '--now', isoAt(NOW_MS + 31 * MIN), '--policy', USAGE_POLICY_PATH]);
  assert.match(stale.stdout, /^latest usage reading 2026-10-17T19:00:00Z \(age 31 min, max 30\): stale; refresh with route\.mjs usage$/m);
  const reset = cli(['usage', '--trace', trace, '--now', isoAt(NOW_MS + 4 * HOUR), '--policy', USAGE_POLICY_PATH]);
  assert.match(reset.stdout, /^ {2}five_hour: utilization 0\.6, resets 2026-10-17T23:00:00Z: reset since the reading; refresh with route\.mjs usage$/m);
});

test('Gate 4 usage step 1: no reading, or a reading older than reading-max-age-minutes, fails every candidate that reaches Gate 4', () => {
  const trace = tmp();
  const missing = decideOn(req({ taskId: 'g4-1' }), trace);
  assert.equal(missing.route, 'blocked');
  for (const id of ['cc-fable-xhigh', 'cc-opus-high', 'cc-fable-high']) {
    assert.equal(missing.decision.candidates[id]['first-failing-gate'], 4, id);
    assert.equal(missing.decision.candidates[id].reason, 'usage reading missing', id);
  }
  assert.equal(missing.decision.candidates['cc-sonnet-high']['first-failing-gate'], 2); // earlier gates keep their reasons
  assert.deepEqual(missing.decision.usage, { 'reading-ts': null, 'reading-age-minutes': null, 'dispatched-not-in-reading-tokens': null, windows: {} });
  assert.equal(missing.record['usage-tokens'], null);
  usageCli(trace, rateLimitInfo(NOW), NOW);
  const atLimit = decideOn(req({ taskId: 'g4-2', now: isoAt(NOW_MS + 30 * MIN) }), trace);
  assert.equal(atLimit.route, 'delegate'); // age == max passes
  const stale = decideOn(req({ taskId: 'g4-3', now: isoAt(NOW_MS + 31 * MIN) }), trace);
  assert.equal(stale.route, 'blocked');
  assert.equal(stale.decision.candidates['cc-opus-high'].reason, 'usage reading stale: age 31 min > 30; refresh with route.mjs usage');
  assert.equal(stale.decision.usage['reading-age-minutes'], 31);
  // a reading taken after the decision's `now` is not used for it: the latest reading at or before `now` is
  const early = decideOn(req({ taskId: 'g4-4', now: isoAt(NOW_MS - MIN) }), trace);
  assert.equal(early.decision.candidates['cc-opus-high'].reason, 'usage reading missing');
});

test('Gate 4 usage step 2: a window that reset after the reading fails closed', () => {
  const trace = tmp();
  usageCli(trace, rateLimitInfo(NOW, { fiveResetMs: 10 * MIN }), NOW);
  const d = decideOn(req({ taskId: 'g4-5', now: isoAt(NOW_MS + 20 * MIN) }), trace);
  assert.equal(d.route, 'blocked');
  assert.equal(d.decision.candidates['cc-opus-high']['first-failing-gate'], 4);
  assert.equal(d.decision.candidates['cc-opus-high'].reason, 'usage window five_hour reset at 2026-10-17T19:10:00Z after the reading; refresh with route.mjs usage');
  // equality is a reset (now must be strictly before resets-at)
  const eq = decideOn(req({ taskId: 'g4-6', now: isoAt(NOW_MS + 10 * MIN) }), trace);
  assert.match(eq.decision.candidates['cc-opus-high'].reason, /^usage window five_hour reset at 2026-10-17T19:10:00Z after the reading/);
  assert.equal(decideOn(req({ taskId: 'g4-7', now: isoAt(NOW_MS + 9 * MIN) }), trace).route, 'delegate');
});

test('Gate 4 usage step 3: a projection over stop-at - lead-reserve fails with the reason text, and the defer suffix when the window resets before the deadline', () => {
  const trace = tmp();
  usageCli(trace, rateLimitInfo(NOW, { five: 0.8 }), NOW);
  // review: 209000 work tokens; no required review; + 20000 overhead = 229000 for a delegate, 209000 direct
  const d = decideOn(req({ taskId: 'g4-8' }), trace);
  assert.equal(d.route, 'blocked');
  assert.equal(d.decision.candidates['cc-opus-high'].reason, 'usage window five_hour: projected 0.855 > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:00:00Z; defer until the reset');
  assert.equal(d.decision.candidates['cc-fable-xhigh'].reason, 'usage window five_hour: projected 0.8502 > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:00:00Z; defer until the reset');
  assert.equal(d.decision.usage.windows.five_hour.projected, null); // blocked: nothing projected for a chosen profile
  // the window resets after the task deadline: no defer suffix
  const late = decideOn(req({ taskId: 'g4-9', deadline: '2026-10-17T22:00:00Z' }), trace);
  assert.equal(late.decision.candidates['cc-opus-high'].reason, 'usage window five_hour: projected 0.855 > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:00:00Z');
  // the seven-day window binds on its own
  const t2 = tmp();
  usageCli(t2, rateLimitInfo(NOW, { seven: 0.84 }), NOW);
  const week = decideOn(req({ taskId: 'g4-10', deadline: '2026-10-17T22:00:00Z' }), t2);
  assert.equal(week.decision.candidates['cc-opus-high'].reason, 'usage window seven_day: projected 0.8537 > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-23T19:00:00Z');
});

test('Gate 4 usage step 3: under the limit the decision carries the usage block, and tokens are work for direct, work + review + overhead for delegate', () => {
  const trace = tmp();
  usageCli(trace, rateLimitInfo(NOW), NOW);
  const core = decideOn(req({ taskId: 'g4-11', category: 'build-core', now: isoAt(NOW_MS + 6 * MIN) }), trace);
  assert.equal(core.route, 'delegate');
  assert.equal(core.decision.profile, 'cc-opus-high');
  // 316000 work + 209000 review (build-core names a review) + 20000 delegate overhead
  assert.equal(core.decision['usage-tokens'], 545000);
  assert.equal(core.record['usage-tokens'], 545000);
  assert.deepEqual(core.decision.usage, {
    'reading-ts': NOW, 'reading-age-minutes': 6, 'dispatched-not-in-reading-tokens': 0,
    windows: {
      five_hour: { utilization: 0.2, 'resets-at': '2026-10-17T23:00:00Z', projected: 0.3308, 'headroom-mtok': 2.7083 },
      seven_day: { utilization: 0.05, 'resets-at': '2026-10-23T19:00:00Z', projected: 0.0827, 'headroom-mtok': 13.3333 }
    }
  });
  assert.ok(core.decision.uncertainty.includes(USAGE_BASIS_LINE), core.decision.uncertainty.join('|'));
  assert.ok(!core.decision.uncertainty.includes('usage windows: not configured'));
  const g4 = core.decision.candidates['cc-opus-high'].walkthrough[3];
  assert.match(g4.note, /; usage window five_hour binds: projected 0\.3308 <= 0\.85$/);
  // the stored decision file carries the usage block too, for dispatch to re-check
  assert.deepEqual(JSON.parse(readFileSync(core.decisionPath, 'utf8')).decision.usage, core.decision.usage);
  // review: no required review, so a delegate projects work + overhead only
  const review = decideOn(req({ taskId: 'g4-12', now: isoAt(NOW_MS + 6 * MIN) }), trace);
  assert.equal(review.decision['usage-tokens'], 229000);
  assert.equal(review.decision.usage.windows.five_hour.projected, 0.255);
  // direct: the work tokens alone
  const direct = decideOn(req({ taskId: 'g4-13', estimatedTokens: 10000, now: isoAt(NOW_MS + 6 * MIN) }), trace);
  assert.equal(direct.route, 'direct');
  assert.equal(direct.decision['usage-tokens'], 10000);
  assert.equal(direct.decision.usage.windows.five_hour.projected, 0.2024);
  assert.equal(direct.brief, null);
});

test('Gate 4 usage: a candidate over the window is ineligible and economics orders what is left', () => {
  // host-policy-1 makes direct cheaper than every delegate whenever direct is eligible (20000 overhead tokens at
  // the lead's rate exceed 15000 direct tokens), and every delegate projects the same tokens. A copy that lets a
  // 40000-token docs-mechanical unit go direct shows the cheaper delegate (haiku, $0.27) losing to the window and
  // the pricier direct ($2.00) that fits being chosen
  const pol = usagePolicy((u, p) => { p.economics['direct-max-tokens'] = 50000; p.economics['delegate-overhead-tokens'] = 5000; });
  const r = (taskId, now) => req({ taskId, category: 'docs-mechanical', estimatedTokens: 40000, now });
  const roomy = tmp();
  usageCli(roomy, rateLimitInfo(NOW, { five: 0.5 }), NOW, pol);
  const free = decideOn(r('ec-1', NOW), roomy, pol);
  assert.equal(free.decision.profile, 'cc-haiku-low');
  assert.deepEqual(free.decision['eligible-ordered'], ['cc-haiku-low', 'cc-fable-xhigh']);
  const tight = tmp();
  usageCli(tight, rateLimitInfo(NOW, { five: 0.84 }), NOW, pol);
  const d = decideOn(r('ec-2', NOW), tight, pol);
  assert.equal(d.route, 'direct');
  assert.equal(d.decision.profile, 'cc-fable-xhigh'); // 0.84 + 0.04 x 0.24 = 0.8496 fits
  assert.equal(d.decision.candidates['cc-haiku-low']['first-failing-gate'], 4); // 0.84 + 0.045 x 0.24 = 0.8508 does not
  assert.match(d.decision.candidates['cc-haiku-low'].reason, /^usage window five_hour: projected 0\.8508 > 0\.85/);
  assert.deepEqual(d.decision['eligible-ordered'], ['cc-fable-xhigh']);
  // on host-policy-1: a cheaper profile within the window is chosen over a pricier one that exceeds it (ineligible,
  // not merely ranked lower): 15000 tokens direct fit, the 35000-token delegates do not
  const t3 = tmp();
  usageCli(t3, rateLimitInfo(NOW, { five: 0.8455 }), NOW);
  const small = decideOn(req({ taskId: 'ec-3', estimatedTokens: 15000 }), t3);
  assert.equal(small.decision.profile, 'cc-fable-xhigh');
  assert.equal(small.decision.candidates['cc-opus-high']['first-failing-gate'], 4);
  assert.deepEqual(small.decision['eligible-ordered'], ['cc-fable-xhigh']);
});

test('dispatch re-checks the usage windows at its --now: a reading gone stale or a projection now over refuses (exit 3) with the same reason text', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  usageCli(trace, rateLimitInfo(NOW), NOW);
  const d = decideOn(req({ taskId: 'ud-1', now: isoAt(NOW_MS + 5 * MIN) }), trace);
  assert.equal(d.decision.profile, 'cc-opus-high');
  const before = readFileSync(ledger, 'utf8');
  const args = (now) => ['dispatch', 'ud-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', now, '--policy', USAGE_POLICY_PATH];
  // decided 5 minutes after the reading, dispatched 31 minutes after it
  const stale = cli(args(isoAt(NOW_MS + 31 * MIN)));
  assert.equal(stale.code, 3, stale.stdout);
  assert.match(stale.stderr, /usage check refused cc-opus-high \(decision seq 1, usage-tokens 229000\): usage reading stale: age 31 min > 30; refresh with route\.mjs usage/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // a fresh reading shows the window filled up since the decision
  usageCli(trace, rateLimitInfo(isoAt(NOW_MS + 32 * MIN), { five: 0.8 }), isoAt(NOW_MS + 32 * MIN));
  const over = cli(args(isoAt(NOW_MS + 33 * MIN)));
  assert.equal(over.code, 3, over.stdout);
  assert.match(over.stderr, /usage check refused cc-opus-high \(decision seq 1, usage-tokens 229000\): usage window five_hour: projected 0\.855 > 0\.85 \(stop-at 0\.9 - lead-reserve 0\.05\); resets 2026-10-17T23:32:00Z; defer until the reset/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // a deviation is held to the windows as well
  const dev = cli([...args(isoAt(NOW_MS + 33 * MIN)).map((a) => (a === 'cc-opus-high' ? 'cc-fable-high' : a)), '--deviation', 'second opinion']);
  assert.equal(dev.code, 3, dev.stdout);
  assert.match(dev.stderr, /usage check refused cc-fable-high .*usage window five_hour: projected 0\.855 > 0\.85/);
  // room again: the dispatch goes through as decided
  usageCli(trace, rateLimitInfo(isoAt(NOW_MS + 34 * MIN), { five: 0.3 }), isoAt(NOW_MS + 34 * MIN));
  const ok = cli(args(isoAt(NOW_MS + 35 * MIN)));
  assert.equal(ok.code, 0, ok.stderr);
  assert.equal(readLedger(trace).pop().detail, 'dispatch as decided (decision seq 1)');
});

test('usage windows off (no usage-windows block): Uncertainty says not configured, no usage block, no usage-tokens, usage.jsonl never read', () => {
  const trace = tmp();
  writeFileSync(join(trace, 'usage.jsonl'), 'not json, and never read when the feature is off\n');
  const d = run(req({ taskId: 'off-1' }), { traceDir: trace });
  assert.equal(d.route, 'delegate');
  assert.ok(d.decision.uncertainty.includes('usage windows: not configured'), d.decision.uncertainty.join('|'));
  assert.equal(d.decision.usage, null);
  assert.equal('usage-tokens' in d.record, false);
  assert.equal(d.decision.candidates['cc-opus-high'].walkthrough[3].note, 'cash estimate $5.18: estimate only, never a strict cap in this host');
  assert.equal(dispatch('off-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW }).detail, 'dispatch as decided (decision seq 1)');
});

// the two compensating tests on the committed policy (lead's ruling R1(a)), on the stored build request
const STORED_BUILD = JSON.parse(readFileSync(join(goldenDir, 'hand-sr-host-build.json'), 'utf8'));

// under host-policy-10 the stored request's checks name the verification in prose and satisfy no contract (Gate 3), so
// (i) gives it checks that satisfy the committed contracts; its own checks are 'host-policy-10 routing' below
test('committed policy (i): with no reading, the stored build request (checks satisfying the committed contracts) is blocked; every candidate that reaches Gate 4 fails it with "usage reading missing"', () => {
  const request = { ...STORED_BUILD.request, acceptanceChecks: contractChecks(COMMITTED_POLICY, STORED_BUILD.request.category) };
  const d = decideOn(request, tmp(), COMMITTED_POLICY_PATH);
  assert.equal(d.route, 'blocked');
  for (const [id, want] of Object.entries(STORED_BUILD.decision.candidates)) {
    const got = d.decision.candidates[id];
    assert.equal(got.eligible, false, id);
    if (want.eligible || want['first-failing-gate'] > 4) {
      assert.equal(got['first-failing-gate'], 4, id);
      assert.equal(got.reason, 'usage reading missing', id);
    } else {
      assert.equal(got['first-failing-gate'], want['first-failing-gate'], id); // earlier gates are unchanged
    }
  }
  assert.ok(d.decision.uncertainty.includes(LIVE_BASIS_LINE));
});

// pinned to the host-policy-3 fixture by sr-policy-4: its last two assertions are the golden's bound and order, whose
// required reviewer is cc-opus-high; under host-policy-4 the reviewer is cc-sonnet-xhigh (the live policy's own test is
// 'host-policy-4 routing: the stored build request')
test('committed policy (ii), host-policy-3 fixture: after a fresh synthetic reading, the stored build request delegates to cc-opus-high with the usage block filled', () => {
  const trace = tmp();
  const at = STORED_BUILD.request.now;
  const r = usageCli(trace, rateLimitInfo(at, { five: 0.2, seven: 0.05, fiveResetMs: 4 * HOUR, sevenResetMs: 144 * HOUR }), at, HP3_POLICY_PATH);
  assert.equal(r.code, 0, r.stderr);
  const d = decideOn(STORED_BUILD.request, trace, HP3_POLICY_PATH);
  assert.equal(d.route, 'delegate');
  assert.equal(d.decision.profile, 'cc-opus-high');
  assert.equal(d.decision.usage['reading-ts'], at);
  const uw = loadPolicy(HP3_POLICY_PATH)['usage-windows'].windows;
  for (const w of ['five_hour', 'seven_day']) {
    const u = d.decision.usage.windows[w];
    assert.equal(typeof u.projected, 'number', w);
    assert.ok(u.projected < uw[w]['stop-at'] - uw[w]['lead-reserve'], `${w} ${u.projected}`);
    assert.ok(u['headroom-mtok'] > 0, w);
  }
  // everything else is the golden decision
  assert.equal(d.decision['all-in-bound-usd'], STORED_BUILD.decision['all-in-bound-usd']);
  assert.deepEqual(d.decision['eligible-ordered'], STORED_BUILD.decision['eligible-ordered']);
});

// ---------------------------------------------------------------------------------------------
// Usage windows, learning: outcome tokens and observed coefficients (synthetic readings and token counts)
// ---------------------------------------------------------------------------------------------
const withTokens = (over, tokens) => {
  const o = outcome(over);
  if (tokens !== undefined) o.evidence = { ...o.evidence, 'actual-tokens': tokens };
  return o;
};

test('outcome: evidence.actual-tokens is recorded as the additive field tokens (integer >= 0, or null = unknown; absent = null); anything else is exit 2', () => {
  const trace = tmp();
  const cycleWith = (taskId, tokens) => {
    const d = run(req({ taskId }), { traceDir: trace });
    dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    return { d, rec: () => recordOutcome(withTokens({ 'task-id': taskId, outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, tokens), { traceDir: trace, policyPath: POLICY_PATH, now: NOW }) };
  };
  assert.equal(cycleWith('ot-1', 412345).rec().tokens, 412345);
  assert.equal(cycleWith('ot-2', 0).rec().tokens, 0);
  assert.equal(cycleWith('ot-3', null).rec().tokens, null);
  const absent = cycleWith('ot-4', undefined).rec();
  assert.ok(Object.hasOwn(absent, 'tokens'));
  assert.equal(absent.tokens, null);
  // §10.5 counters stay as they are (plus the Item 4 marker every record of this host carries)
  assert.deepEqual(absent.counters, { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1, 'cash-basis': 'estimate-only' });
  const { d } = cycleWith('ot-5', undefined);
  for (const bad of [-1, 1.5, '1000', true, {}]) {
    const out = cli(['outcome', writeJson(withTokens({ 'task-id': 'ot-5', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, bad)), '--trace', trace, '--now', NOW]);
    assert.equal(out.code, 2, `${JSON.stringify(bad)}: ${out.stdout}`);
    assert.match(out.stderr, /invalid Outcome \(spec-v2 §10\.3\): evidence\.actual-tokens \(an integer from 0 to 2\^53 - 1, or null = unknown\)/);
  }
  assert.equal(readLedger(trace).filter((r) => r['task-id'] === 'ot-5' && r.kind === 'outcome').length, 0);
});

// one review unit decided, dispatched and closed at `at` with `tokens` recorded (feature-off fixture: the windows
// do not gate here; rate reads them through the committed policy)
function unitAt(trace, taskId, at, tokens) {
  const d = run(req({ taskId, now: at }), { traceDir: trace });
  dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: at });
  recordOutcome(withTokens({ 'task-id': taskId, outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, tokens), { traceDir: trace, policyPath: POLICY_PATH, now: at });
  return d.briefFingerprint;
}
const FIVE_RESET = '2026-10-17T23:00:00Z';
const SEVEN_RESET = '2026-10-23T19:00:00Z';
function readingAt(trace, at, five, seven, fiveReset = FIVE_RESET) {
  const r = usageCli(trace, { windows: { five_hour: { utilization: five, 'resets-at': fiveReset }, seven_day: { utilization: seven, 'resets-at': SEVEN_RESET } }, note: 'synthetic' }, at);
  assert.equal(r.code, 0, r.stderr);
}
const at = (minutes) => isoAt(NOW_MS + minutes * MIN);
const rateOn = (trace) => rate({ traceDir: trace, policyPath: USAGE_POLICY_PATH, now: at(600) });

test('rate: observed coefficients from consecutive readings and the outcome tokens between them; an upward proposal at once; skipped pairs counted', () => {
  const trace = tmp();
  readingAt(trace, at(0), 0.2, 0.05);
  const fp = unitAt(trace, 'ob-1', at(30), 400000);
  // a superseding outcome for the same dispatch counts once (one outcome per dispatch, F4): T stays 400000
  recordOutcome(withTokens({ 'task-id': 'ob-1', outcome: 'accepted', 'original-brief-fingerprint': fp }, 400000), { traceDir: trace, policyPath: POLICY_PATH, now: at(45) });
  readingAt(trace, at(60), 0.32, 0.08); // pair 1: 0.12 / 0.4 Mtok = 0.3 (five_hour), 0.03 / 0.4 = 0.075 (seven_day)
  readingAt(trace, at(90), 0.32, 0.08); // pair 2: no outcome in (60, 90]: T = 0, skipped
  unitAt(trace, 'ob-2', at(105), null);
  readingAt(trace, at(120), 0.4, 0.1); // pair 3: an outcome with unknown tokens: skipped
  unitAt(trace, 'ob-3', at(150), 100000); // at the later reading's ts: inside (ts1, ts2]
  readingAt(trace, at(150), 0.025, 0.1015, '2026-10-18T01:30:00Z'); // pair 4: five_hour reset in between: skipped; seven_day 0.0015 / 0.1
  const r = rateOn(trace);
  assert.deepEqual(r.stats.usage, {
    five_hour: {
      observed: [{ from: at(0), to: at(60), delta: 0.12, tokens: 400000, coefficient: 0.3 }],
      considered: 1, 'ratified-at': null,
      'max-observed': 0.3, current: 0.24, skipped: { reset: 1, spanning: 0, 'unknown-tokens': 1, 'inexact-tokens': 0, 'zero-tokens': 1, 'negative-delta': 0 }
    },
    seven_day: {
      observed: [{ from: at(0), to: at(60), delta: 0.03, tokens: 400000, coefficient: 0.075 }, { from: at(120), to: at(150), delta: 0.0015, tokens: 100000, coefficient: 0.015 }],
      considered: 2, 'ratified-at': null,
      'max-observed': 0.075, current: 0.06, skipped: { reset: 0, spanning: 0, 'unknown-tokens': 1, 'inexact-tokens': 0, 'zero-tokens': 1, 'negative-delta': 0 }
    }
  });
  assert.match(r.text, /^PROPOSAL usage-windows\.windows\.five_hour\.utilization-per-mtok: 0\.24 -> 0\.3 \(max observed exceeds the current by more than 10 %; upward at once\); not applied — the lead ratifies by editing host-policy\.json$/m);
  assert.match(r.text, /^PROPOSAL usage-windows\.windows\.seven_day\.utilization-per-mtok: 0\.06 -> 0\.075 /m);
  assert.deepEqual(r.usageProposals.map((p) => [p.window, p.from, p.to, p.direction]), [['five_hour', 0.24, 0.3, 'up'], ['seven_day', 0.06, 0.075, 'up']]);
  assert.deepEqual(JSON.parse(readFileSync(USAGE_POLICY_PATH, 'utf8')), USAGE_POLICY); // proposed, never applied
  assert.doesNotMatch(r.text, /^no proposals$/m);
  // regenerated byte-identically from the same ledger and readings
  const first = readFileSync(join(trace, 'qualification-stats.json'), 'utf8');
  rateOn(trace);
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), first);
  // within 10 % above the current: no proposal
  const t2 = tmp();
  readingAt(t2, at(0), 0.2, 0.05);
  unitAt(t2, 'ob-4', at(30), 1000000);
  readingAt(t2, at(60), 0.46, 0.11); // 0.26 vs 0.24 (+8 %), 0.06 vs 0.06
  const r2 = rateOn(t2);
  assert.equal(r2.stats.usage.five_hour['max-observed'], 0.26);
  assert.deepEqual(r2.usageProposals, []);
  // the feature off: no usage section, nothing proposed
  assert.equal('usage' in rate({ traceDir: trace, policyPath: POLICY_PATH, now: at(600) }).stats, false);
});

test('rate: a lower coefficient is proposed only after three consecutive observations all below 90 % of the current', () => {
  const trace = tmp();
  // five_hour coefficients per pair (0.5 Mtok each): 0.20, 0.21, 0.23, 0.15, 0.18, 0.19; seven_day stays at 0.06
  const five = [0.1, 0.2, 0.305, 0.42, 0.495, 0.585, 0.68];
  const seven = [0.05, 0.08, 0.11, 0.14, 0.17, 0.2, 0.23];
  const proposalsAfter = (n) => {
    readingAt(trace, at(30 * n), five[n], seven[n]);
    return rateOn(trace).usageProposals;
  };
  readingAt(trace, at(0), five[0], seven[0]);
  const seen = [];
  for (let n = 1; n <= 6; n += 1) {
    unitAt(trace, `dn-${n}`, at(30 * n - 15), 500000);
    seen.push(proposalsAfter(n));
  }
  const r = rateOn(trace);
  assert.deepEqual(r.stats.usage.five_hour.observed.map((o) => o.coefficient), [0.2, 0.21, 0.23, 0.15, 0.18, 0.19]);
  assert.deepEqual(r.stats.usage.seven_day.observed.map((o) => o.coefficient), [0.06, 0.06, 0.06, 0.06, 0.06, 0.06]);
  // two low observations: too few; the third (0.23) is not below 0.216, so the run restarts; 0.15, 0.18 after it: two
  assert.deepEqual(seen.slice(0, 5), [[], [], [], [], []]);
  // 0.15, 0.18, 0.19: three consecutive below 0.216 -> propose the highest of the three (downward slowly)
  assert.deepEqual(seen[5].map((p) => [p.window, p.from, p.to, p.direction]), [['five_hour', 0.24, 0.19, 'down']]);
  assert.match(r.text, /^PROPOSAL usage-windows\.windows\.five_hour\.utilization-per-mtok: 0\.24 -> 0\.19 \(the last three observations are all below 90 % of the current; downward slowly\); not applied/m);
});

// the committed policy with its usage-windows block mutated, written to a tmp file
function policyWithUsage(mutate) {
  const p = JSON.parse(JSON.stringify(USAGE_POLICY));
  mutate(p['usage-windows']);
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  return path;
}

// a unit decided and dispatched at `start` (feature-off fixture) and closed at `end` with `tokens`
function spanAt(trace, taskId, start, end, tokens) {
  const d = run(req({ taskId, now: start }), { traceDir: trace });
  dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: start });
  recordOutcome(withTokens({ 'task-id': taskId, outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, tokens), { traceDir: trace, policyPath: POLICY_PATH, now: end });
}

test('SW-8: rate skips a pair of readings with a unit in flight at either end (its tokens cannot be split across the pairs it spans) and counts it as skipped.spanning', () => {
  const trace = tmp();
  readingAt(trace, at(0), 0.10, 0.05);
  // a 500000-token unit runs from minute 10 to minute 50: in flight at the minute-30 reading, so neither
  // pair around that reading says what its tokens cost; crediting all of them to (30, 60] would halve the rate
  spanAt(trace, 'sp-1', at(10), at(50), 500000);
  readingAt(trace, at(30), 0.16, 0.065);
  readingAt(trace, at(60), 0.22, 0.08);
  let r = rateOn(trace);
  assert.deepEqual(r.stats.usage.five_hour.observed, []);
  assert.equal(r.stats.usage.five_hour.skipped.spanning, 2);
  assert.deepEqual(r.usageProposals, []);
  // a unit that starts after one reading and closes before the next is a clean observation
  spanAt(trace, 'sp-2', at(70), at(80), 500000);
  readingAt(trace, at(90), 0.34, 0.11);
  r = rateOn(trace);
  assert.deepEqual(r.stats.usage.five_hour.observed.map((o) => [o.from, o.to, o.coefficient]), [[at(60), at(90), 0.24]]);
  assert.equal(r.stats.usage.five_hour.skipped.spanning, 2);
  // a unit still open (no outcome) at the latest reading keeps that pair out too
  const d = run(req({ taskId: 'sp-3', now: at(100) }), { traceDir: trace });
  dispatch('sp-3', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: at(100) });
  readingAt(trace, at(120), 0.40, 0.125);
  r = rateOn(trace);
  assert.equal(r.stats.usage.five_hour.observed.length, 1);
  assert.equal(r.stats.usage.five_hour.skipped.spanning, 3);
  assert.ok(d.briefFingerprint);
});

test('SW-5: a window\'s ratified-at marks the last ratified coefficient; rate considers only observations after it, so a ratified downward proposal is not followed by an upward one from older history', () => {
  const trace = tmp();
  // five_hour coefficients per pair (0.5 Mtok each): 0.23, 0.15, 0.18, 0.19 -> a downward proposal to 0.19
  const five = [0.1, 0.215, 0.29, 0.38, 0.475];
  const seven = [0.05, 0.08, 0.11, 0.14, 0.17];
  readingAt(trace, at(0), five[0], seven[0]);
  for (let n = 1; n <= 4; n += 1) { unitAt(trace, `rf-${n}`, at(30 * n - 15), 500000); readingAt(trace, at(30 * n), five[n], seven[n]); }
  const before = rateOn(trace);
  assert.deepEqual(before.usageProposals.map((p) => [p.window, p.from, p.to, p.direction]), [['five_hour', 0.24, 0.19, 'down']]);
  // the lead ratifies 0.19 at the time of the last reading; without the marker the all-history maximum (0.23)
  // would propose going straight back up (the reviewer's flip-flop probe)
  const ratified = policyWithUsage((u) => { u.windows.five_hour['utilization-per-mtok'] = 0.19; u.windows.five_hour['ratified-at'] = at(120); });
  const after = rate({ traceDir: trace, policyPath: ratified, now: at(600) });
  assert.deepEqual(after.usageProposals, []);
  assert.equal(after.stats.usage.five_hour['ratified-at'], at(120));
  assert.equal(after.stats.usage.five_hour.considered, 0);
  assert.equal(after.stats.usage.five_hour.observed.length, 4);
  // an observation after the marker counts again: 0.25 > 0.19 x 1.1 -> upward
  unitAt(trace, 'rf-5', at(135), 500000);
  readingAt(trace, at(150), five[4] + 0.125, seven[4] + 0.03);
  const later = rate({ traceDir: trace, policyPath: ratified, now: at(600) });
  assert.deepEqual(later.usageProposals.map((p) => [p.window, p.from, p.to, p.direction]), [['five_hour', 0.19, 0.25, 'up']]);
  assert.equal(later.stats.usage.five_hour.considered, 1);
  // a malformed marker is a policy error
  const bad = policyWithUsage((u) => { u.windows.five_hour['ratified-at'] = 'yesterday'; });
  const r = cli(['rate', '--trace', trace, '--policy', bad, '--now', at(600)]);
  assert.equal(r.code, 2, r.stdout);
  assert.match(r.stderr, /usage-windows\.windows\.five_hour\.ratified-at must be ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59\.999Z in UTC, with no nonzero digit past the millisecond, when present/);
});

// ---------------------------------------------------------------------------------------------
// Review round 1 of the usage-windows unit (SW-1..SW-4)
// ---------------------------------------------------------------------------------------------
test('SW-1: a speculative set projects its summed tokens (both members run at once); a set that does not fit is not routed speculative, and dispatch re-checks the sum', () => {
  const spec = (taskId) => req({ taskId, uncertainty: 'high', hostOptIns: { speculative: true } });
  // review: 229000 tokens per delegate. One member fits, the pair does not:
  // 0.79 + 0.229 x 0.24 = 0.84496 <= 0.85, 0.79 + 0.458 x 0.24 = 0.89992 > 0.85
  const tight = tmp();
  usageCli(tight, rateLimitInfo(NOW, { five: 0.79 }), NOW);
  const d = decideOn(spec('sw1-1'), tight);
  assert.equal(d.route, 'delegate');
  assert.equal(d.decision.profile, 'cc-opus-high');
  assert.equal(d.decision['usage-tokens'], 229000);
  assert.equal(d.decision['speculative-set'], null);
  assert.ok(d.decision.uncertainty.includes('uncertainty high; speculative not used (the set\'s summed usage projection, 458000 tokens, does not fit: usage window five_hour: projected 0.8999 > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:00:00Z; defer until the reset)'), d.decision.uncertainty.join('|'));
  // the pair fits: speculative, with the set's sum projected and recorded
  const roomy = tmp();
  usageCli(roomy, rateLimitInfo(NOW, { five: 0.2 }), NOW);
  const s = decideOn(spec('sw1-2'), roomy);
  assert.equal(s.route, 'speculative');
  assert.deepEqual(s.decision['speculative-set'].candidates.map((c) => c.profile), ['cc-opus-high', 'cc-fable-high']);
  assert.equal(s.decision['usage-tokens'], 458000);
  assert.equal(s.record['usage-tokens'], 458000);
  assert.equal(s.decision.usage.windows.five_hour.projected, 0.3099); // 0.2 + 0.458 x 0.24
  // dispatch re-checks the sum: a new reading in which one member still fits and the pair does not refuses
  // (0.75 + 0.229 x 0.24 = 0.805 fits, 0.75 + 0.458 x 0.24 = 0.8599 does not)
  usageCli(roomy, rateLimitInfo(at(1), { five: 0.75 }), at(1));
  const ledger = join(roomy, 'ledger.jsonl');
  const before = readFileSync(ledger, 'utf8');
  const out = cli(['dispatch', 'sw1-2', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', roomy, '--now', at(2), '--policy', USAGE_POLICY_PATH]);
  assert.equal(out.code, 3, out.stdout);
  assert.match(out.stderr, /usage check refused cc-opus-high \(decision seq 1, usage-tokens 458000\): usage window five_hour: projected 0\.8599 > 0\.85/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
});

test('SW-2: Gate 4 counts the usage-tokens of every dispatch made since the reading, in decide and in dispatch; a speculative set\'s own members are its sum, not extra', () => {
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  // build-core: 545000 tokens per delegate, 0.1308 of five_hour. 0.70 + 0.1308 = 0.8308 fits alone
  usageCli(trace, rateLimitInfo(NOW, { five: 0.70 }), NOW);
  const core = (taskId, now) => req({ taskId, category: 'build-core', now });
  const dispatchAt = (taskId, now, profile = 'cc-opus-high') => cli(['dispatch', taskId, profile, '--project-stop', CLEAR_JSON, '--trace', trace, '--now', now, '--policy', USAGE_POLICY_PATH]);
  const da = decideOn(core('cum-a', at(1)), trace);
  assert.equal(da.route, 'delegate');
  assert.equal(decideOn(core('cum-c', at(1)), trace).route, 'delegate'); // decided before cum-a's dispatch
  const a = dispatchAt('cum-a', at(2));
  assert.equal(a.code, 0, a.stderr);
  assert.equal(readLedger(trace).pop()['usage-tokens'], 545000); // the dispatch record carries the tokens it commits
  // decide: 0.70 + (545000 dispatched since the reading + 545000) x 0.24 = 0.9616 > 0.85
  const b = decideOn(core('cum-b', at(3)), trace);
  assert.equal(b.route, 'blocked');
  assert.equal(b.decision.candidates['cc-opus-high'].reason, 'usage window five_hour: projected 0.9616 (with 545000 tokens dispatched and not in the reading) > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:00:00Z; defer until the reset');
  assert.equal(b.decision.usage['dispatched-not-in-reading-tokens'], 545000);
  assert.equal(b.decision.usage.windows.five_hour['headroom-mtok'], 0.08); // (0.85 - 0.70) / 0.24 - 0.545
  // dispatch: cum-c was decided before cum-a was dispatched; its dispatch counts cum-a now
  const before = readFileSync(ledger, 'utf8');
  const c = dispatchAt('cum-c', at(4));
  assert.equal(c.code, 3, c.stdout);
  assert.match(c.stderr, /usage check refused cc-opus-high \(decision seq 1, usage-tokens 545000\): usage window five_hour: projected 0\.9616 \(with 545000 tokens dispatched and not in the reading\) > 0\.85/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  // the summary shows the dispatched tokens and the headroom after them
  const s = cli(['usage', '--trace', trace, '--now', at(4), '--policy', USAGE_POLICY_PATH]);
  assert.match(s.stdout, /^ {2}dispatched and not in the reading: 545000 tokens \(545000 since the reading, 0 in flight from before it\)$/m);
  assert.match(s.stdout, /^ {2}five_hour: utilization 0\.7, resets 2026-10-17T23:00:00Z, headroom 0\.08 Mtok \(\(0\.9 - 0\.05 - 0\.7\) \/ 0\.24 - 0\.545 dispatched and not in the reading\)$/m);
  // a reading taken at or after a dispatch's outcome holds all of it: cum-a no longer counts (SW-7: before its
  // outcome, a reading taken while it runs does not close it)
  recordOutcome(outcome({ 'task-id': 'cum-a', outcome: 'accepted', 'original-brief-fingerprint': da.briefFingerprint }), { traceDir: trace, policyPath: USAGE_POLICY_PATH, now: at(5) });
  usageCli(trace, rateLimitInfo(at(5), { five: 0.71 }), at(5));
  assert.equal(decideOn(core('cum-d', at(6)), trace).route, 'delegate'); // 0.71 + 0.1308 = 0.8408
  // a speculative set: its sum covers its own members, so the second member is not counted twice
  // (review: 229000 per member; 0.70 + 0.458 x 0.24 = 0.8099 fits, 0.70 + 0.687 x 0.24 = 0.8649 would not)
  const t2 = tmp();
  usageCli(t2, rateLimitInfo(NOW, { five: 0.70 }), NOW);
  const s2 = decideOn(req({ taskId: 'cum-s', uncertainty: 'high', hostOptIns: { speculative: true } }), t2);
  assert.equal(s2.route, 'speculative');
  for (const p of ['cc-opus-high', 'cc-fable-high']) {
    const r = cli(['dispatch', 'cum-s', p, '--project-stop', CLEAR_JSON, '--trace', t2, '--now', at(1), '--policy', USAGE_POLICY_PATH]);
    assert.equal(r.code, 0, `${p}: ${r.stderr}`);
    assert.equal(readLedger(t2).pop()['usage-tokens'], 229000); // each member commits its share of the set's sum
  }
  // a dispatch since the reading with no usage-tokens (dispatched with the feature off) is unknown: fail closed
  const t3 = tmp();
  usageCli(t3, rateLimitInfo(NOW), NOW);
  run(req({ taskId: 'unk-a', now: at(1) }), { traceDir: t3 });
  dispatch('unk-a', 'cc-opus-high', { projectStop: CLEAR, traceDir: t3, policyPath: POLICY_PATH, now: at(1) });
  const u = decideOn(req({ taskId: 'unk-b', now: at(2) }), t3);
  assert.equal(u.route, 'blocked');
  assert.equal(u.decision.candidates['cc-opus-high'].reason, 'usage reading 2026-10-17T19:00:00Z predates dispatch seq 2 of unk-a, whose usage-tokens are unknown; refresh with route.mjs usage');
});

test('SW-3: rate skips a pair whose utilization fell (counted as negative-delta) and never proposes a coefficient <= 0', () => {
  // five_hour falls 0.5 -> 0.45 -> 0.40 -> 0.35 under one resets-at, a 500k-token unit between each pair
  const trace = tmp();
  const five = [0.5, 0.45, 0.4, 0.35];
  const seven = [0.05, 0.08, 0.11, 0.14];
  readingAt(trace, at(0), five[0], seven[0]);
  for (let n = 1; n <= 3; n += 1) {
    unitAt(trace, `neg-${n}`, at(30 * n - 15), 500000);
    readingAt(trace, at(30 * n), five[n], seven[n]);
  }
  const r = rateOn(trace);
  assert.deepEqual(r.stats.usage.five_hour, { observed: [], considered: 0, 'ratified-at': null, 'max-observed': null, current: 0.24, skipped: { reset: 0, spanning: 0, 'unknown-tokens': 0, 'inexact-tokens': 0, 'zero-tokens': 0, 'negative-delta': 3 } });
  assert.deepEqual(r.stats.usage.seven_day.observed.map((o) => o.coefficient), [0.06, 0.06, 0.06]);
  assert.deepEqual(r.usageProposals, []);
  // an unchanged utilization is an observation of 0, and three of them never propose 0
  const flat = tmp();
  readingAt(flat, at(0), 0.5, seven[0]);
  for (let n = 1; n <= 3; n += 1) {
    unitAt(flat, `flat-${n}`, at(30 * n - 15), 500000);
    readingAt(flat, at(30 * n), 0.5, seven[n]);
  }
  const f = rateOn(flat);
  assert.deepEqual(f.stats.usage.five_hour.observed.map((o) => o.coefficient), [0, 0, 0]);
  assert.deepEqual(f.usageProposals, []);
  assert.match(f.text, /^no proposals$/m);
});

test('SW-4: a reading\'s ts is when the platform observed it: pasted with its event\'s --now it is stale 83 minutes later; without --now the clock is used and a note says so', () => {
  // the brief's 2026-10-17T19:00:22Z event, pasted at 20:23:46Z with its own timestamp: stale for a decision then
  const trace = tmp();
  const event = { unifiedWindows: { five_hour: { resetsAt: 1792278000, utilization: 0.2 }, seven_day: { resetsAt: 1792864800, utilization: 0.05 } } };
  const pasted = usageCli(trace, event, '2026-10-17T19:00:22Z');
  assert.equal(pasted.code, 0, pasted.stderr);
  assert.equal(pasted.stderr, ''); // --now given: no note
  const d = decideOn(req({ taskId: 'sw4-1', now: '2026-10-17T20:23:46Z' }), trace);
  assert.equal(d.route, 'blocked');
  assert.equal(d.decision.candidates['cc-opus-high'].reason, 'usage reading stale: age 83.4 min > 30; refresh with route.mjs usage');
  // without --now the reading is recorded at the clock (the brief's default), with a note on stderr
  const t2 = tmp();
  const live = cli(['usage', writeJson(rateLimitInfo(new Date().toISOString())), '--trace', t2, '--policy', USAGE_POLICY_PATH]);
  assert.equal(live.code, 0, live.stderr);
  assert.match(live.stderr, /^route\.mjs: note: no --now, so the reading's ts is the clock \(\S+\); pass --now <the rate_limit_event's own timestamp>, because staleness is measured from ts$/m);
});

test('SW-7: a unit dispatched before the reading and still running counts at its full usage-tokens until a reading taken at or after its outcome; two such delegations cannot both pass Gate 4', () => {
  // the reviewer's trace: build-core, 545000 tokens per delegate = 0.1308 of five_hour; limit 0.85
  const trace = tmp();
  const ledger = join(trace, 'ledger.jsonl');
  const core = (taskId, now) => req({ taskId, category: 'build-core', now });
  const dispatchAt = (taskId, now) => cli(['dispatch', taskId, 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', now, '--policy', USAGE_POLICY_PATH]);
  usageCli(trace, rateLimitInfo(NOW, { five: 0.70 }), NOW);
  const a = decideOn(core('inf-a', at(1)), trace);
  assert.equal(a.route, 'delegate');
  assert.equal(decideOn(core('inf-c', at(1)), trace).route, 'delegate'); // decided before inf-a's dispatch
  assert.equal(dispatchAt('inf-a', at(6)).code, 0);
  // the staleness rule forces a refresh while inf-a runs; the reading holds almost none of it
  usageCli(trace, rateLimitInfo(at(31), { five: 0.71 }), at(31));
  // decide: 0.71 + (545000 in flight + 545000) x 0.24 = 0.9716 > 0.85
  const b = decideOn(core('inf-b', at(32)), trace);
  assert.equal(b.route, 'blocked');
  assert.equal(b.decision.candidates['cc-opus-high'].reason, 'usage window five_hour: projected 0.9716 (with 545000 tokens dispatched and not in the reading) > 0.85 (stop-at 0.9 - lead-reserve 0.05); resets 2026-10-17T23:31:00Z; defer until the reset');
  assert.equal(b.decision.usage['dispatched-not-in-reading-tokens'], 545000);
  // dispatch: inf-c was decided against the first reading; at its dispatch inf-a is still in flight
  const before = readFileSync(ledger, 'utf8');
  const c = dispatchAt('inf-c', at(33));
  assert.equal(c.code, 3, c.stdout);
  assert.match(c.stderr, /usage check refused cc-opus-high \(decision seq 1, usage-tokens 545000\): usage window five_hour: projected 0\.9716 \(with 545000 tokens dispatched and not in the reading\) > 0\.85/);
  assert.equal(readFileSync(ledger, 'utf8'), before);
  const s = cli(['usage', '--trace', trace, '--now', at(33), '--policy', USAGE_POLICY_PATH]);
  assert.match(s.stdout, /^ {2}dispatched and not in the reading: 545000 tokens \(0 since the reading, 545000 in flight from before it\)$/m);
  // an outcome alone does not close it: the reading still predates the work inf-a did after 19:31
  recordOutcome({ ...outcome({ 'task-id': 'inf-a', outcome: 'accepted', 'original-brief-fingerprint': a.briefFingerprint }), evidence: { ...outcome().evidence, 'actual-tokens': 540000 } }, { traceDir: trace, policyPath: USAGE_POLICY_PATH, now: at(40) });
  assert.equal(decideOn(core('inf-d', at(41)), trace).route, 'blocked');
  // a reading taken at or after the outcome holds all of inf-a: it stops counting
  usageCli(trace, rateLimitInfo(at(42), { five: 0.83 - 0.1308 }), at(42));
  assert.equal(decideOn(core('inf-e', at(43)), trace).route, 'delegate'); // 0.6992 + 0.1308 = 0.83
  // a unit in flight from before the reading with no usage-tokens (dispatched with the feature off) is unknown: fail closed
  const t3 = tmp();
  run(req({ taskId: 'unk-a', now: at(1) }), { traceDir: t3 });
  dispatch('unk-a', 'cc-opus-high', { projectStop: CLEAR, traceDir: t3, policyPath: POLICY_PATH, now: at(1) });
  usageCli(t3, rateLimitInfo(at(2)), at(2));
  const u = decideOn(req({ taskId: 'unk-b', now: at(3) }), t3);
  assert.equal(u.route, 'blocked');
  assert.equal(u.decision.candidates['cc-opus-high'].reason, 'usage reading 2026-10-17T19:02:00Z does not hold dispatch seq 2 of unk-a (in flight since 2026-10-17T19:01:00Z, no outcome before the reading), whose usage-tokens are unknown; record its outcome, then refresh with route.mjs usage');
});

// ---------------------------------------------------------------------------------------------
// host-policy-2 (unit sr-policy-2): calibration-1 evidence under the lead's qualification rules
// (briefs/policy2-builder.md); the live policy is decided on its feature-off derivative (R1(a))
// ---------------------------------------------------------------------------------------------
// since host-policy-6 the live policy's typed references resolve against the policy file's directory (E1), so its
// derivative is written beside a copy of the committed store (ledger, decisions, outcomes), as an upstream copy would be
const LIVE_OFF_DIR = tmp();
for (const d of ['decisions', 'outcomes']) cpSync(join(HERE, 'trace', d), join(LIVE_OFF_DIR, 'trace', d), { recursive: true });
cpSync(join(HERE, 'trace', 'ledger.jsonl'), join(LIVE_OFF_DIR, 'trace', 'ledger.jsonl'));
const LIVE_OFF_PATH = join(LIVE_OFF_DIR, 'host-policy-live-off.json');
writeFileSync(LIVE_OFF_PATH, featureOff(COMMITTED_POLICY));
// the host-policy-2 fixture's feature-off derivative (R1(a)), for the host-policy-2 assertions below
const HP2_OFF_PATH = archivedPath(tmp(), 'host-policy-2-off.json');
writeFileSync(HP2_OFF_PATH, featureOff(JSON.parse(readFileSync(HP2_POLICY_PATH, 'utf8'))));
const hp2PolicyWith = (mutate) => {
  const p = JSON.parse(readFileSync(HP2_OFF_PATH, 'utf8'));
  mutate(p);
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  return path;
};
// the host-policy-3 fixture's feature-off derivative (R1(a)), for the host-policy-3 assertions; written only when the
// fixture exists, so a missing fixture fails the tests that read it (ENOENT), not the whole file at load
const HP3_OFF_PATH = archivedPath(tmp(), 'host-policy-3-off.json');
if (existsSync(HP3_POLICY_PATH)) writeFileSync(HP3_OFF_PATH, featureOff(JSON.parse(readFileSync(HP3_POLICY_PATH, 'utf8'))));
const hp3PolicyWith = (mutate) => {
  const p = JSON.parse(readFileSync(HP3_OFF_PATH, 'utf8'));
  mutate(p);
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  return path;
};
// the host-policy-4 fixture's feature-off derivative (R1(a)), for the host-policy-4 assertions; written only when the
// fixture exists, as HP3_OFF_PATH is
const HP4_OFF_PATH = archivedPath(tmp(), 'host-policy-4-off.json');
if (existsSync(HP4_POLICY_PATH)) writeFileSync(HP4_OFF_PATH, featureOff(JSON.parse(readFileSync(HP4_POLICY_PATH, 'utf8'))));
// the host-policy-5 fixture's feature-off derivative (R1(a)), for the host-policy-5 assertions; written only when the
// fixture exists, as HP4_OFF_PATH is
const HP5_OFF_PATH = archivedPath(tmp(), 'host-policy-5-off.json');
if (existsSync(HP5_POLICY_PATH)) writeFileSync(HP5_OFF_PATH, featureOff(JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8'))));
// the host-policy-6 fixture's feature-off derivative (R1(a)), for the host-policy-6 assertions: typed, so written beside
// the copy of the committed store, as the live derivative is; written only when the fixture exists, as HP5_OFF_PATH is
const HP6_OFF_PATH = archivedPath(LIVE_OFF_DIR, 'host-policy-6-off.json');
if (existsSync(HP6_POLICY_PATH)) writeFileSync(HP6_OFF_PATH, featureOff(JSON.parse(readFileSync(HP6_POLICY_PATH, 'utf8'))));
// the host-policy-7 fixture's feature-off derivative, beside the store copy as the host-policy-6 one is (H1)
const HP7_OFF_PATH = archivedPath(LIVE_OFF_DIR, 'host-policy-7-off.json');
if (existsSync(HP7_POLICY_PATH)) writeFileSync(HP7_OFF_PATH, featureOff(HP7_POLICY));
// the host-policy-8 fixture's feature-off derivative, beside the store copy as the host-policy-7 one is (I1)
const HP8_OFF_PATH = archivedPath(LIVE_OFF_DIR, 'host-policy-8-off.json');
if (existsSync(HP8_POLICY_PATH)) writeFileSync(HP8_OFF_PATH, featureOff(HP8_POLICY));
const HP9_OFF_PATH = archivedPath(LIVE_OFF_DIR, 'host-policy-9-off.json');
if (existsSync(HP9_POLICY_PATH)) writeFileSync(HP9_OFF_PATH, featureOff(HP9_POLICY));
const CAL1 = JSON.parse(readFileSync(join(HERE, 'trace', 'calibration-1', 'observations.json'), 'utf8'));
// the calibration tasks and the categories they represent (rule 4: the pin task is pin-tests, not build-tests)
const CAL_TASKS = [['pin-tests', 'pin', (o) => o.pin.score], ['fix', 'fix', (o) => o.fix.score], ['review', 'review', (o) => o['review-grade'].score]];
// an observation's profile is the policy profile with its model and effort (the observation key ends in the effort)
const calProfile = (policy, o) => policy.profiles.find((x) => x.model === o.usage.pin.model && x.effort === o.profile.split('-').pop()) ?? null;
// the largest tokens an accepted outcome in the committed ledger completed, per profile id (outcome records carry the
// additive field tokens, null when unknown)
// The committed ledger grows with every unit, so the tests that read it bind to an instant: records after `cutoff` are
// left out. 2026-10-18T01:45:00Z is after every record the host-policy-2 fixture was frozen with (sr-policy-3 seq 1-4)
// and before that unit's accepted outcome (seq 5, 02:20), which raised cc-opus-high again (the lead's P3-L2).
const FREEZE_HP2 = '2026-10-18T01:45:00Z';
// The host-policy-3 fixture was frozen with every record of the sr-policy-4 base commit (the last, that unit's dispatch
// at 09:07:43Z): its headroom figures are the accepted outcomes up to that instant, never a later one
const FREEZE_HP3 = '2026-10-18T09:07:43Z';
// The host-policy-4 fixture was frozen with every record of the sr-policy-5 base commit (the last, that unit's dispatch
// at 18:56:28.087Z)
const FREEZE_HP4 = '2026-10-18T18:56:28.087Z';
function frozenTrace(cutoff) {
  const dir = tmp();
  cpSync(join(HERE, 'trace'), dir, { recursive: true });
  const kept = readFileSync(join(dir, 'ledger.jsonl'), 'utf8').split('\n').filter((l) => l && JSON.parse(l).ts <= cutoff);
  writeFileSync(join(dir, 'ledger.jsonl'), kept.join('\n') + '\n');
  return dir;
}
function acceptedTokens(cutoff) {
  const max = {};
  for (const r of readLedger(join(HERE, 'trace'))) {
    if (r.kind !== 'outcome' || !/^outcome accepted /.test(r.detail) || !Number.isInteger(r.tokens)) continue;
    if (cutoff && !(r.ts <= cutoff)) continue;
    const id = /^\(([^,]+),/.exec(r.profile)[1];
    max[id] = Math.max(max[id] ?? 0, r.tokens);
  }
  return max;
}
const NEW_PROFILES = ['cc-sonnet-low', 'cc-sonnet-medium', 'cc-sonnet-high', 'cc-opus-medium', 'cc-haiku-low', 'cc-haiku-medium', 'cc-haiku-high', 'cc-fable-medium'];

test('fixture: trace/policies/host-policy-1.json is the pre-revision policy, byte-identical to the policy the sr-policy-2 decision was bound to', () => {
  assert.ok(existsSync(FIXTURE_POLICY_PATH), 'the host-policy-1 fixture exists');
  const bound = JSON.parse(readFileSync(join(goldenDir, 'sr-policy-2-1.json'), 'utf8')).bindings;
  assert.equal(bound['policy-revision'], 'host-policy-1');
  assert.equal(createHash('sha256').update(readFileSync(FIXTURE_POLICY_PATH)).digest('hex'), bound['policy-sha256']);
  assert.equal(loadPolicy(FIXTURE_POLICY_PATH)['policy-revision'], 'host-policy-1');
  // the goldens' categories map never mistakes the fixture for a decision file
  assert.equal(JSON.parse(readFileSync(FIXTURE_POLICY_PATH, 'utf8')).request, undefined);
});

// a policy fixture is not a decision: in trace/decisions/ it would sit in the <task>-<seq>.json namespace, and a task
// with id host-policy could never be decided at seq 1 (P2-3)
test('fixture: no policy fixture sits among the decisions; every trace/decisions file is a decision, and a task host-policy decides at seq 1', () => {
  for (const f of readdirSync(goldenDir).filter((x) => x.endsWith('.json'))) {
    const j = JSON.parse(readFileSync(join(goldenDir, f), 'utf8'));
    assert.ok(typeof j.request?.taskId === 'string', `${f} is not a decision file`);
  }
  const trace = tmp();
  cpSync(join(HERE, 'trace'), trace, { recursive: true });
  const before = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const r = cli(['decide', writeJson(req({ taskId: 'host-policy' })), '--trace', trace, '--policy', LIVE_OFF_PATH]);
  assert.equal(r.code, 0, r.stderr);
  assert.equal(JSON.parse(readFileSync(join(trace, 'decisions', 'host-policy-1.json'), 'utf8')).request.taskId, 'host-policy');
  assert.ok(readFileSync(join(trace, 'ledger.jsonl'), 'utf8').startsWith(before), 'appended, never rewritten');
});

test('host-policy-2: the pin-tests category and qualified-for per the lead\'s rules from calibration-1; evidence entries record every grade, fails included', () => {
  const live = loadPolicy(HP2_POLICY_PATH);
  const fixture = loadPolicy(FIXTURE_POLICY_PATH);
  assert.equal(live['policy-revision'], 'host-policy-2');
  const pin = live.categories['pin-tests'];
  assert.equal(pin.risk, 'normal');
  assert.equal(pin['median-tokens'], 120000);
  assert.deepEqual(pin.verification, ['lint', 'the new tests green', 'guard-removal proof', 'the lead reads the diff']);
  assert.ok(!pin.verification.some((v) => /review/i.test(v)), 'a pin needs no reviewer: verified mechanically plus the lead\'s diff read');
  assert.equal(live.economics['lead-direct-profile'], 'cc-fable-xhigh');
  for (const id of [...fixture.profiles.map((x) => x.id), ...NEW_PROFILES]) assert.ok(live.profiles.some((x) => x.id === id), id);
  const fails = [];
  for (const o of Object.values(CAL1)) {
    const pr = calProfile(live, o);
    if (!pr) continue; // a calibrated profile the revision does not add
    for (const [cat, , score] of CAL_TASKS) {
      const entry = `calibration-1: ${cat} ${score(o) ? 'PASS' : 'FAIL'} (n=1)`;
      assert.ok(pr.evidence.includes(entry), `${pr.id} lacks "${entry}"`);
      if (!score(o)) fails.push(`${pr.id} ${cat}`);
    }
    // rule 4 and the table: every pin PASS qualifies for pin-tests
    assert.equal(pr['qualified-for'].includes('pin-tests'), CAL_TASKS[0][2](o), pr.id);
    const before = fixture.profiles.find((x) => x.id === pr.id);
    // rule 2: one calibration pass never qualifies a high-risk category; the existing (production) ones are kept
    const highRisk = (ids) => ids.filter((c) => live.categories[c]?.risk === 'high').sort();
    assert.deepEqual(highRisk(pr['qualified-for']), highRisk(before ? before['qualified-for'] : []), pr.id);
    if (before) assert.deepEqual([...pr['qualified-for']].sort(), [...before['qualified-for'], 'pin-tests'].sort(), pr.id);
    if (!before || !before['qualified-at']) {
      assert.deepEqual([pr['qualified-for'], pr['qualified-at'], pr.expires, pr.reviewer], [['pin-tests'], '2026-10-17', '2027-01-15', 'host-declared (lead) from calibration-1 grades'], pr.id);
    }
  }
  assert.deepEqual(fails.sort(), ['cc-haiku-high review', 'cc-haiku-low review', 'cc-haiku-medium review', 'cc-sonnet-high review']);
  // headroom is the largest completed run, rounded up to the next thousand (the host-policy-1 basis: a 91k run gave
  // 92000), and never lowered: a calibration run, or an accepted outcome in the ledger (the policy maintenance of
  // 490b7ed raised cc-opus-high to 771000 from the accepted sr-policy-2 outcome, 770527 tokens)
  const accepted = acceptedTokens(FREEZE_HP2);
  for (const o of Object.values(CAL1)) {
    const pr = calProfile(live, o);
    if (!pr) continue;
    const max = Math.max(...Object.values(o.usage).filter((u) => u.state === 'done').map((u) => u.tokens), accepted[pr.id] ?? 0);
    const before = fixture.profiles.find((x) => x.id === pr.id)?.['headroom-tested'] ?? 0;
    assert.equal(pr['headroom-tested'], Math.max(before, Math.ceil(max / 1000) * 1000), pr.id);
  }
});

test('host-policy-2 validation: qualified-for and calibration evidence entries must name policy categories and be well formed (exit 2)', () => {
  const bad = [
    [(p) => { p.profiles.find((x) => x.id === 'cc-haiku-low')['qualified-for'].push('pin-test'); }, /profile cc-haiku-low qualified-for names unknown category 'pin-test'/],
    [(p) => { p.profiles.find((x) => x.id === 'cc-haiku-low').evidence = 'calibration-1'; }, /profile cc-haiku-low evidence must be an array of strings/],
    [(p) => { p.profiles.find((x) => x.id === 'cc-haiku-low').evidence.push('calibration-1: pin-tests pass'); }, /profile cc-haiku-low evidence 'calibration-1: pin-tests pass' is not 'calibration-<n>: <category> PASS\|PARTIAL\|FAIL \(n=<k>\)'/],
    [(p) => { p.profiles.find((x) => x.id === 'cc-haiku-low').evidence.push('calibration-1: pin PASS (n=1)'); }, /profile cc-haiku-low evidence 'calibration-1: pin PASS \(n=1\)' names unknown category 'pin'/]
  ];
  for (const [mutate, message] of bad) {
    const path = hp2PolicyWith(mutate);
    assert.throws(() => loadPolicy(path), (e) => e instanceof RouterError && e.code === 2 && message.test(e.message), String(message));
    const r = cli(['rate', '--trace', tmp(), '--policy', path]);
    assert.equal(r.code, 2, r.stdout);
    assert.match(r.stderr, message);
  }
  assert.equal(loadPolicy(HP2_POLICY_PATH)['policy-revision'], 'host-policy-2');
  assert.equal(loadPolicy(FIXTURE_POLICY_PATH)['policy-revision'], 'host-policy-1');
});

test('host-policy-2 golden-style: the three hand-walked requests still route to the same profiles; the new profiles are ineligible at Gate 2', () => {
  const live = JSON.parse(readFileSync(HP2_OFF_PATH, 'utf8'));
  for (const file of HAND) {
    const golden = JSON.parse(readFileSync(join(goldenDir, file), 'utf8'));
    const decided = cliDecide(golden.request, HP2_OFF_PATH);
    assert.equal(decided.bindings['policy-revision'], 'host-policy-2', file);
    const got = decided.decision;
    const want = golden.decision;
    for (const k of ['route', 'profile', 'all-in-bound-usd', 'eligible-ordered']) assert.deepEqual(got[k], want[k], `${file} ${k}`);
    assert.deepEqual(Object.keys(got.candidates), live.profiles.map((x) => x.id), `${file}: every host-policy-2 profile is walked`);
    for (const [id, c] of Object.entries(want.candidates)) {
      if (!c.eligible) assert.equal(got.candidates[id]['first-failing-gate'], c['first-failing-gate'], `${file} ${id}`);
    }
    for (const id of NEW_PROFILES.filter((x) => !(x in want.candidates))) {
      const c = got.candidates[id];
      assert.equal(c.eligible, false, `${file} ${id}`);
      assert.equal(c['first-failing-gate'], 2, `${file} ${id}`);
      assert.match(c.reason, new RegExp(`${id} not qualified for ${golden.request.category}`), `${file} ${id}`);
    }
  }
});

test('host-policy-2 routing: review and fix still route to cc-opus-high, with the same reviewer for the work categories', () => {
  const live = loadPolicy(HP2_OFF_PATH);
  for (const category of ['review', 'fix', 'build-core']) {
    const d = computeDecision(req({ category }), live, []);
    assert.equal(d.route, 'delegate', category);
    assert.equal(d.profile, 'cc-opus-high', category);
    for (const id of NEW_PROFILES) assert.equal(d.candidates[id]['first-failing-gate'], 2, `${category} ${id}`);
  }
  assert.equal(computeDecision(req({ category: 'build-core' }), live, [])['review-profile'], 'cc-opus-high');
  assert.equal(computeDecision(req({ category: 'review' }), live, [])['all-in-bound-usd'], computeDecision(req({ category: 'review' }), loadPolicy(POLICY_PATH), [])['all-in-bound-usd']);
});

test('host-policy-2 routing: a pin-tests request routes to cc-haiku-low at the output-rate bound $0.06 (no reviewer); equal bounds rank the lower effort first', () => {
  const live = loadPolicy(HP2_OFF_PATH);
  // req() draws its checks from the base fixture, which has no pin-tests: the live category's checks are named here
  const pinReq = () => ({ ...req(), category: 'pin-tests', acceptanceChecks: live.categories['pin-tests'].verification.map((name) => ({ command: `run '${name}'`, expect: 'pass' })) });
  const d = computeDecision(pinReq(), live, []);
  assert.equal(d.route, 'delegate');
  assert.equal(d.profile, 'cc-haiku-low');
  const c = d.candidates['cc-haiku-low'];
  assert.deepEqual([c['work-bound-usd'], c['review-bound-usd'], c['overhead-bound-usd'], c['all-in-bound-usd']], [0.06, 0, 1, 1.06]);
  assert.equal(d['review-profile'], null);
  // the three same-model profiles share the bound; calibration-1 spent fewer tokens at the lower effort on every task
  assert.deepEqual(d['eligible-ordered'].slice(0, 3), ['cc-haiku-low', 'cc-haiku-medium', 'cc-haiku-high']);
  for (const id of ['cc-haiku-medium', 'cc-haiku-high']) assert.equal(d.candidates[id]['all-in-bound-usd'], 1.06, id);
  // headroom is per profile: a 120000-token pin does not fit the smallest calibrated runs
  assert.match(d.candidates['cc-sonnet-low'].reason, /context: 120000 tokens not below headroom-tested 110000 on cc-sonnet-low/);
  assert.match(d.candidates['cc-opus-medium'].reason, /context: 120000 tokens not below headroom-tested 115000 on cc-opus-medium/);
  assert.equal(d.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: 120000 tokens > direct-max-tokens 15000');
  assert.match(d.text, /^Profile: {11}\(cc-haiku-low, /m);
  // the id still breaks a tie of rate and effort (S02/D01 twin)
  const twin = loadPolicy(hp2PolicyWith((p) => { p.profiles.push({ ...p.profiles.find((x) => x.id === 'cc-haiku-low'), id: 'cc-aaa-haiku' }); }));
  assert.equal(computeDecision(pinReq(), twin, []).profile, 'cc-aaa-haiku');
});

// the README's qualification table is generated from host-policy.json: every row is the policy verbatim, in policy order (P2-2)
test('README: the host-policy-4 qualification table matches the host-policy-4 fixture row for row (15 rows), qualified-for in policy order, the three runs\' grades', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const hp4 = JSON.parse(readFileSync(HP4_POLICY_PATH, 'utf8'));
  const start = readme.indexOf('### The table (host-policy-4');
  assert.ok(start >= 0, 'the README carries the host-policy-4 table');
  const section = readme.slice(start, readme.indexOf('\n#', start + 1));
  const rows = section.split('\n').filter((l) => /^\| `cc-/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  assert.equal(rows.length, 15);
  assert.deepEqual(rows.map((r) => r[0]), hp4.profiles.map((p) => `\`${p.id}\``), 'one row per profile, in policy order');
  for (const p of hp4.profiles) {
    const [, , qual, headroom, run1, run2, run3] = rows.find((r) => r[0] === `\`${p.id}\``);
    assert.equal(qual, p['qualified-for'].join(', ') || 'none', `${p.id} qualified-for`);
    assert.equal(headroom, `${p['headroom-tested'] / 1000}k`, `${p.id} headroom-tested`);
    const grade = (run, cat) => (p.evidence.find((e) => e.startsWith(`calibration-${run}: ${cat} `)) ?? '').split(' ')[2] ?? '-';
    for (const [run, cell] of [[1, run1], [2, run2], [3, run3]]) {
      assert.equal(cell, ['pin-tests', 'fix', 'review'].map((cat) => grade(run, cat) || '-').join(' / '), `${p.id} calibration-${run} grades`);
    }
  }
});

// calibration evidence in rate: counted apart from the outcomes, printed as CALIBRATION lines, never a proposal
function calibrationTrace(runs) {
  const trace = tmp();
  runs.forEach((obs, i) => {
    mkdirSync(join(trace, `calibration-${i + 1}`));
    writeFileSync(join(trace, `calibration-${i + 1}`, 'observations.json'), typeof obs === 'string' ? obs : JSON.stringify(obs, null, 1));
  });
  return trace;
}

test('rate: a CALIBRATION line per profile and category from trace/calibration-1/observations.json, counted apart from the outcomes', () => {
  const live = loadPolicy(HP2_OFF_PATH);
  const trace = calibrationTrace([CAL1]);
  const r = rate({ traceDir: trace, policyPath: HP2_OFF_PATH, now: NOW });
  const lines = r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  assert.equal(lines.length, Object.keys(CAL1).length * CAL_TASKS.length, r.text);
  for (const o of Object.values(CAL1)) {
    const label = calProfile(live, o)?.id ?? `${o.profile} (no policy profile)`;
    for (const [cat, , score] of CAL_TASKS) {
      assert.ok(lines.includes(`CALIBRATION ${label} ${cat}: ${score(o) ? '1 pass, 0 partial, 0 fail' : '0 pass, 0 partial, 1 fail'} (calibration-1)`), `${label} ${cat}`);
    }
  }
  assert.equal(Object.values(CAL1).filter((o) => !calProfile(live, o)).length, 1, 'one calibrated profile is not in host-policy-2');
  assert.ok(r.text.indexOf('CALIBRATION ') > r.text.indexOf('regenerated'), 'next to the outcome stats');
  // the derived stats keep calibration apart: no outcome counted, no outcome stats, the observations pinned by digest
  const doc = JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'));
  assert.equal(doc['outcomes-counted'], 0);
  assert.deepEqual(doc.stats, {});
  assert.deepEqual(doc.calibration.profiles['cc-haiku-low'], { fix: { fail: 0, partial: 0, pass: 1, ungraded: 0 }, 'pin-tests': { fail: 0, partial: 0, pass: 1, ungraded: 0 }, review: { fail: 1, partial: 0, pass: 0, ungraded: 0 } });
  assert.deepEqual(doc.calibration.runs, [{ run: 'calibration-1', 'observations-sha256': createHash('sha256').update(readFileSync(join(trace, 'calibration-1', 'observations.json'))).digest('hex') }]);
  assert.deepEqual(r.proposals, []);
  // regenerated identically, and the CLI prints the same lines
  const cliRate = cli(['rate', '--trace', trace, '--now', NOW, '--policy', HP2_OFF_PATH]);
  assert.equal(cliRate.code, 0, cliRate.stderr);
  assert.deepEqual(cliRate.stdout.split('\n').filter((l) => l.startsWith('CALIBRATION ')), lines);
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), `${JSON.stringify(doc, null, 2)}\n`);
  // no calibration directory: no lines and no calibration block (the stats are what they were)
  const none = rate({ traceDir: tmp(), policyPath: HP2_OFF_PATH, now: NOW });
  assert.ok(!none.text.includes('CALIBRATION'), none.text);
  assert.equal('calibration' in none.stats, false);
});

test('rate: calibration passes and fails never make a proposal; proposals stay outcome-based; an unreadable observations file is exit 4', () => {
  const live = loadPolicy(HP2_OFF_PATH);
  const of = (id) => structuredClone(Object.values(CAL1).find((o) => calProfile(live, o)?.id === id));
  // three review passes for a profile not qualified for review (the outcome rule would propose qualification), and
  // three fix fails for a profile qualified for fix (the outcome rule would propose demotion)
  const oneRun = () => {
    const passer = of('cc-sonnet-high');
    passer['review-grade'].score = true;
    const failer = of('cc-opus-high');
    failer.fix.score = false;
    return { a: passer, b: failer };
  };
  const third = oneRun();
  third.b.fix.score = null; // not graded
  const trace = calibrationTrace([oneRun(), oneRun(), third]);
  const r = rate({ traceDir: trace, policyPath: HP2_OFF_PATH, now: NOW });
  assert.match(r.text, /^CALIBRATION cc-sonnet-high review: 3 pass, 0 partial, 0 fail \(calibration-1, calibration-2, calibration-3\)$/m);
  assert.match(r.text, /^CALIBRATION cc-opus-high fix: 0 pass, 0 partial, 2 fail, 1 ungraded \(calibration-1, calibration-2, calibration-3\)$/m);
  assert.deepEqual(r.proposals, []);
  assert.ok(!/PROPOSAL/.test(r.text), r.text);
  assert.match(r.text, /^no proposals$/m);
  // the outcome loop is untouched next to them: two failed fixes still propose the demotion
  const both = calibrationTrace([oneRun()]);
  failedFix(both, 'f-1');
  failedFix(both, 'f-2');
  const r2 = rate({ traceDir: both, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(r2.proposals.map((p) => `${p.kind} ${p.profile} ${p.category}`), ['demote cc-opus-high fix']);
  assert.match(r2.text, /^CALIBRATION cc-opus-high fix: 0 pass, 0 partial, 1 fail \(calibration-1\)$/m);
  // an unreadable observations file refuses the run, as an unreadable decision file does
  const bad = cli(['rate', '--trace', calibrationTrace(['{ not json']), '--now', NOW, '--policy', HP2_OFF_PATH]);
  assert.equal(bad.code, 4, bad.stdout);
  assert.match(bad.stderr, /calibration-1\/observations\.json is unparseable/);
  // parseable, but an observation that is not a plain object (null, a string, an array) is refused too, not a crash (P2-1)
  for (const obs of ['{"haiku-low": null}', '{"haiku-low": "PASS"}', '{"haiku-low": []}']) {
    const t = calibrationTrace([obs]);
    const nul = cli(['rate', '--trace', t, '--now', NOW, '--policy', HP2_OFF_PATH]);
    assert.equal(nul.code, 4, `${obs}: ${nul.stderr}`);
    assert.match(nul.stderr, /calibration-1\/observations\.json: observation "haiku-low" is not an object/, obs);
    assert.ok(!/TypeError| {4}at /.test(nul.stderr), nul.stderr);
    assert.equal(existsSync(join(t, 'qualification-stats.json')), false, obs);
  }
  // an observations.json that cannot be read (here a directory) is exit 4, not an EISDIR stack trace (P2-1)
  const td = tmp();
  mkdirSync(join(td, 'calibration-1', 'observations.json'), { recursive: true });
  const dir = cli(['rate', '--trace', td, '--now', NOW, '--policy', HP2_OFF_PATH]);
  assert.equal(dir.code, 4, dir.stderr);
  assert.match(dir.stderr, /calibration-1\/observations\.json is unreadable/);
  assert.ok(!/ {4}at /.test(dir.stderr), dir.stderr);
  assert.equal(existsSync(join(td, 'qualification-stats.json')), false);
});

// ---------------------------------------------------------------------------------------------
// host-policy-3 (unit sr-policy-3): calibration-2 under the lead's qualification rules, the four new profiles, the
// PARTIAL grade word (briefs/policy3-builder.md); the host-policy-2 assertions stay on the host-policy-2 fixture
// ---------------------------------------------------------------------------------------------
const CAL2 = JSON.parse(readFileSync(join(HERE, 'trace', 'calibration-2', 'observations.json'), 'utf8'));
const RUN_IDS = { 1: 'wf_052c5f34-973 (calibration-1): ', 2: 'wf_fe91e1d6-d78 (calibration-2): ' };
// an observation's profile: the model of any of its own tasks (never the grader's), at the effort its name ends in
const calProfileAny = (policy, o) => {
  const model = ['pin', 'fix', 'review'].map((t) => o.usage?.[t]?.model).find((m) => typeof m === 'string');
  return policy.profiles.find((x) => x.model === model && x.effort === o.profile.split('-').pop()) ?? null;
};
// the grade entries a run gives an observation: run 1 grades every task with a boolean score; run 2 grades pin and
// fix with a boolean score and review with the three-valued review-grade.result; a task the run did not set is absent
function gradeEntries(run, o) {
  const word = (b) => (b ? 'PASS' : 'FAIL');
  const out = [];
  if (o.pin) out.push(`calibration-${run}: pin-tests ${word(o.pin.score)} (n=1)`);
  if (o.fix) out.push(`calibration-${run}: fix ${word(o.fix.score)} (n=1)`);
  const g = o['review-grade'];
  if (g) out.push(`calibration-${run}: review ${typeof g.result === 'string' ? g.result : word(g.score)} (n=1)`);
  return out;
}
// the lead's applied table (briefs/policy3-builder.md): categories added to the host-policy-2 qualified-for (or the
// whole list of a new profile), and headroom-tested
const HP3_TABLE = {
  'cc-haiku-low': { add: ['fix'], headroom: 175000 },
  'cc-haiku-medium': { add: ['fix'], headroom: 183000 },
  'cc-haiku-high': { add: ['fix'], headroom: 726000 },
  'cc-sonnet-low': { add: ['fix'], headroom: 114000 },
  'cc-sonnet-medium': { add: ['fix'], headroom: 128000 },
  'cc-sonnet-high': { add: ['fix'], headroom: 183000 },
  'cc-opus-medium': { add: ['fix'], headroom: 154000 },
  'cc-opus-high': { add: [], headroom: 848000 },   // rate's proposal on the accepted sr-policy-3 outcome (847844 tokens), ratified
  'cc-opus-xhigh': { new: ['review', 'fix', 'pin-tests'], headroom: 246000 },
  'cc-fable-medium': { add: ['review', 'fix'], headroom: 172000 },
  'cc-fable-high': { add: [], headroom: 352000 },
  'cc-fable-xhigh': { add: [], headroom: 460000 },
  'cc-sonnet-xhigh': { new: [], headroom: 328000 },
  'cc-opus-max': { new: [], headroom: 307000 },
  'cc-fable-max': { new: [], headroom: 230000 }
};
const HP3_REVIEWER = 'host-declared (lead) from calibration-1 and calibration-2 grades';
const reqFor = (policy, category, over = {}) => ({ ...req(over), category, acceptanceChecks: policy.categories[category].verification.map((name) => ({ command: `run '${name}'`, expect: 'pass' })) });

test('fixture: trace/policies/host-policy-2.json is the pre-revision policy, byte-identical to the policy the sr-policy-3 decisions were bound to', () => {
  assert.ok(existsSync(HP2_POLICY_PATH), 'the host-policy-2 fixture exists');
  const bound = JSON.parse(readFileSync(join(goldenDir, 'sr-policy-3-3.json'), 'utf8')).bindings;
  assert.equal(bound['policy-revision'], 'host-policy-2');
  assert.equal(createHash('sha256').update(readFileSync(HP2_POLICY_PATH)).digest('hex'), bound['policy-sha256']);
  assert.equal(loadPolicy(HP2_POLICY_PATH)['policy-revision'], 'host-policy-2');
  assert.equal(loadPolicy(HP3_POLICY_PATH)['policy-revision'], 'host-policy-3');
});

test('host-policy-2 fixture routing (--policy): pin-tests -> cc-haiku-low, review -> cc-opus-high, fix -> cc-opus-high', () => {
  const hp2 = loadPolicy(HP2_OFF_PATH);
  for (const [category, want] of [['pin-tests', 'cc-haiku-low'], ['review', 'cc-opus-high'], ['fix', 'cc-opus-high']]) {
    const decided = cliDecide(reqFor(hp2, category, { taskId: `hp2-${category}` }), HP2_OFF_PATH);
    assert.equal(decided.bindings['policy-revision'], 'host-policy-2', category);
    assert.equal(decided.decision.route, 'delegate', category);
    assert.equal(decided.decision.profile, want, category);
  }
});

test('host-policy-3: the lead\'s table applied - qualified-for, headroom-tested, both runs\' grade entries and run ids, the four new profiles', () => {
  const live = loadPolicy(HP3_POLICY_PATH);
  const hp2 = loadPolicy(HP2_POLICY_PATH);
  assert.equal(live['policy-revision'], 'host-policy-3');
  assert.deepEqual(live.profiles.map((p) => p.id).sort(), Object.keys(HP3_TABLE).sort(), 'fifteen profiles: the eleven of host-policy-2 and four new');
  assert.deepEqual(live.categories, hp2.categories, 'no category changes');
  assert.deepEqual(live.economics, hp2.economics);
  for (const [id, want] of Object.entries(HP3_TABLE)) {
    const pr = live.profiles.find((p) => p.id === id);
    const before = hp2.profiles.find((p) => p.id === id);
    assert.equal(Boolean(before), !want.new, `${id}: new in host-policy-3 exactly when the table says so`);
    const expected = want.new ?? [...before['qualified-for'], ...want.add];
    assert.deepEqual([...pr['qualified-for']].sort(), [...expected].sort(), `${id} qualified-for`);
    assert.equal(pr['headroom-tested'], want.headroom, `${id} headroom-tested`);
    assert.equal(pr.expires, '2027-01-15', id);
    if (want.new || want.add.length) {
      assert.deepEqual([pr['qualified-at'], pr.reviewer], ['2026-10-18', HP3_REVIEWER], `${id}: added or changed in host-policy-3`);
    } else {
      assert.deepEqual([pr['qualified-at'], pr.reviewer], [before['qualified-at'], before.reviewer], `${id}: unchanged, gains the entries`);
    }
    if (want.new) {
      // a new profile copies its siblings' shape (the same model in host-policy-2, the lead's role excluded)
      const sib = hp2.profiles.find((p) => p.model === pr.model && !p.role);
      for (const k of ['config', 'tools', 'vision', 'context-tested']) assert.deepEqual(pr[k], sib[k], `${id} ${k}`);
      assert.equal(pr.role, undefined, id);
    } else {
      for (const e of before.evidence) assert.ok(pr.evidence.includes(e), `${id} keeps "${e}"`);
    }
  }
  // the grade entries are exactly the two runs' grades (fails and partials included), each with its run id; headroom is
  // the largest completed run rounded up to the next thousand, never lowered (accepted outcomes up to the fixture's freeze)
  const accepted = acceptedTokens(FREEZE_HP3);
  const seen = new Set();
  for (const [run, obs] of [[1, CAL1], [2, CAL2]]) {
    for (const o of Object.values(obs)) {
      const pr = calProfileAny(live, o);
      assert.ok(pr, `${o.profile} (calibration-${run}) has a policy profile`);
      seen.add(pr.id);
      for (const e of gradeEntries(run, o)) assert.ok(pr.evidence.includes(e), `${pr.id} lacks "${e}"`);
      assert.ok(pr.evidence.some((e) => e.startsWith(RUN_IDS[run])), `${pr.id} lacks the calibration-${run} run id`);
    }
  }
  for (const id of seen) {
    const pr = live.profiles.find((p) => p.id === id);
    const want = [CAL1, CAL2].flatMap((obs, i) => Object.values(obs).filter((o) => calProfileAny(live, o)?.id === id).flatMap((o) => gradeEntries(i + 1, o)));
    assert.deepEqual(pr.evidence.filter((e) => e.startsWith('calibration-')).sort(), want.sort(), `${id}: no grade entry beyond the runs'`);
    const runs = [CAL1, CAL2].flatMap((obs) => Object.values(obs).filter((o) => calProfileAny(live, o)?.id === id))
      .flatMap((o) => ['pin', 'fix', 'review'].map((t) => o.usage?.[t]).filter((u) => u && u.state === 'done').map((u) => u.tokens));
    const before = hp2.profiles.find((p) => p.id === id)?.['headroom-tested'] ?? 0;
    assert.equal(pr['headroom-tested'], Math.max(before, Math.ceil(Math.max(...runs, accepted[id] ?? 0) / 1000) * 1000), `${id} headroom rule`);
  }
  assert.equal(seen.size, 15, 'every calibrated profile is in the policy');
  assert.ok(live.profiles.find((p) => p.id === 'cc-sonnet-low').evidence.includes('calibration-2: review PARTIAL (n=1)'));
});

test('host-policy-3 validation: PARTIAL is a grade word; any other word is refused (exit 2)', () => {
  const ok = hp3PolicyWith((p) => { p.profiles.find((x) => x.id === 'cc-haiku-low').evidence.push('calibration-3: review PARTIAL (n=2)'); });
  assert.ok(loadPolicy(ok).profiles.find((x) => x.id === 'cc-haiku-low').evidence.includes('calibration-3: review PARTIAL (n=2)'));
  for (const word of ['partial', 'PARTIALLY', 'UNGRADED', 'PASS/PARTIAL']) {
    const entry = `calibration-2: review ${word} (n=1)`;
    const path = hp3PolicyWith((p) => { p.profiles.find((x) => x.id === 'cc-sonnet-low').evidence.push(entry); });
    const message = new RegExp(`profile cc-sonnet-low evidence '${entry.replace(/[()/]/g, '\\$&')}' is not 'calibration-<n>: <category> PASS\\|PARTIAL\\|FAIL \\(n=<k>\\)'`);
    assert.throws(() => loadPolicy(path), (e) => e instanceof RouterError && e.code === 2 && message.test(e.message), entry);
    const r = cli(['rate', '--trace', tmp(), '--policy', path]);
    assert.equal(r.code, 2, r.stdout);
    assert.match(r.stderr, message);
  }
});

test('host-policy-3 routing: pin-tests -> cc-haiku-low; review -> cc-opus-high (cc-opus-xhigh ties, loses on effort); fix -> cc-haiku-high (the economics); the review-only profiles alone are blocked', () => {
  const live = loadPolicy(HP3_OFF_PATH);
  const pin = computeDecision(reqFor(live, 'pin-tests'), live, []);
  assert.deepEqual([pin.route, pin.profile, pin['all-in-bound-usd']], ['delegate', 'cc-haiku-low', 1.06]);
  const review = computeDecision(reqFor(live, 'review'), live, []);
  assert.deepEqual([review.route, review.profile, review['all-in-bound-usd']], ['delegate', 'cc-opus-high', 5.18]);
  assert.deepEqual(review['eligible-ordered'], ['cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high']);
  assert.equal(review.candidates['cc-opus-xhigh']['all-in-bound-usd'], 5.18, 'the same bound: the lower effort ranks first');
  assert.equal(review.candidates['cc-fable-medium'].reason, 'context: 209000 tokens not below headroom-tested 172000 on cc-fable-medium');
  // a default fix (the category median, 193000 tokens) fits only the fix-qualified profiles whose headroom admits it;
  // the cheapest of them carries the bound: 193000 x 0.5 / 1e6 + the review at cc-opus-high + the brief overhead
  const fix = computeDecision(reqFor(live, 'fix'), live, []);
  assert.deepEqual([fix.route, fix.profile, fix['review-profile']], ['delegate', 'cc-haiku-high', 'cc-opus-high']);
  const c = fix.candidates['cc-haiku-high'];
  assert.deepEqual([c['work-bound-usd'], c['review-bound-usd'], c['overhead-bound-usd'], c['all-in-bound-usd']], [0.0965, 4.18, 1, 5.2765]);
  assert.deepEqual(fix['eligible-ordered'], ['cc-haiku-high', 'cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high']);
  for (const [id, h] of [['cc-haiku-low', 175000], ['cc-haiku-medium', 183000], ['cc-sonnet-low', 114000], ['cc-sonnet-medium', 128000], ['cc-sonnet-high', 183000], ['cc-opus-medium', 154000], ['cc-fable-medium', 172000]]) {
    assert.equal(fix.candidates[id].reason, `context: 193000 tokens not below headroom-tested ${h} on ${id}`, id);
  }
  for (const id of ['cc-sonnet-xhigh', 'cc-opus-max', 'cc-fable-max']) assert.equal(fix.candidates[id].reason, `${id} not qualified for fix`, id);
  // one review pass is not a qualification: the three review-only profiles alone route blocked at Gate 2
  const trio = computeDecision(reqFor(live, 'review', { candidates: ['cc-sonnet-xhigh', 'cc-opus-max', 'cc-fable-max'] }), live, []);
  assert.equal(trio.route, 'blocked');
  for (const id of ['cc-sonnet-xhigh', 'cc-opus-max', 'cc-fable-max']) {
    assert.equal(trio.candidates[id]['first-failing-gate'], 2, id);
    assert.match(trio.candidates[id].reason, new RegExp(`^${id} not qualified for review`), id);
  }
  // the CLI on the host-policy-3 fixture agrees (feature-off derivative, as the other policy decisions; --policy)
  const decided = cliDecide(reqFor(live, 'fix', { taskId: 'hp3-fix' }), HP3_OFF_PATH);
  assert.equal(decided.bindings['policy-revision'], 'host-policy-3');
  assert.equal(decided.decision.profile, 'cc-haiku-high');
});

// P3-R2: the README's 'routing consequence' names what decide does above cc-haiku-high's headroom, and no tie that never
// decides: at 726000 tokens cc-opus-xhigh (246k) fails Gate 2 too, so cc-opus-high is the only opus left
test('README: a fix at cc-haiku-high\'s headroom or above routes to cc-opus-high under host-policy-3, and the routing-consequence sentence says so without a cc-opus-xhigh tie', () => {
  const live = loadPolicy(HP3_OFF_PATH);
  const haiku = live.profiles.find((p) => p.id === 'cc-haiku-high')['headroom-tested'];
  const xhigh = live.profiles.find((p) => p.id === 'cc-opus-xhigh')['headroom-tested'];
  const big = computeDecision(reqFor(live, 'fix', { estimatedTokens: haiku }), live, []);
  assert.deepEqual([big.route, big.profile], ['delegate', 'cc-opus-high']);
  assert.equal(big.candidates['cc-opus-xhigh'].reason, `context: ${haiku} tokens not below headroom-tested ${xhigh} on cc-opus-xhigh`);
  assert.equal(big.candidates['cc-haiku-high'].reason, `context: ${haiku} tokens not below headroom-tested ${haiku} on cc-haiku-high`);
  const bound = big.candidates['cc-opus-high']['all-in-bound-usd'].toFixed(2);
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8').replace(/\s+/g, ' ');
  const sentence = `A fix estimated at ${haiku} tokens or more no longer fits \`cc-haiku-high\` (or \`cc-opus-xhigh\`, ${xhigh / 1000}k) and goes to \`cc-opus-high\` ($${bound} at ${haiku}).`;
  assert.ok(readme.includes(sentence), `README lacks: ${sentence}`);
  assert.ok(!/cc-opus-xhigh` ties on the bound and loses on effort up to/.test(readme), 'the tie that never decides a fix route is gone');
});

// rate reads both calibration formats: run 1 grades review with the boolean review-grade.score, run 2 with the
// three-valued review-grade.result (PASS | PARTIAL | FAIL); a task an observation does not carry (run 2's review-only
// profiles have pin and fix null) was not run and is not counted
test('rate: CALIBRATION lines read both observation formats - run 1\'s boolean review score, run 2\'s PASS/PARTIAL/FAIL result - and count pass, partial, fail across runs', () => {
  // host-policy-8, the last revision whose fable profiles name claude-fable-5-1, the model runs 1-2 ran (since host-policy-9
  // the live fable profiles name claude-fable-5-2, and these cells print under their protocol key)
  const live = loadPolicy(HP8_OFF_PATH);
  const trace = calibrationTrace([CAL1, CAL2]);
  const r = rate({ traceDir: trace, policyPath: HP8_OFF_PATH, now: NOW });
  const lines = r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  // every count is the observation files' own grades, across both runs
  const want = {};
  for (const [run, obs] of [[1, CAL1], [2, CAL2]]) {
    for (const o of Object.values(obs)) {
      const id = calProfileAny(live, o).id;
      for (const e of gradeEntries(run, o)) {
        const [, cat, word] = /^calibration-\d+: (\S+) (\S+) /.exec(e);
        const c = ((want[id] ??= {})[cat] ??= { pass: 0, partial: 0, fail: 0, runs: [] });
        c[word.toLowerCase()] += 1;
        c.runs.push(`calibration-${run}`);
      }
    }
  }
  const expected = Object.keys(want).sort().flatMap((id) => ['pin-tests', 'fix', 'review'].filter((cat) => want[id][cat])
    .map((cat) => { const c = want[id][cat]; return `CALIBRATION ${id} ${cat}: ${c.pass} pass, ${c.partial} partial, ${c.fail} fail (${c.runs.join(', ')})`; }));
  assert.deepEqual(lines, expected, r.text);
  // the cells the lead's table turns on, spelled out
  for (const line of [
    'CALIBRATION cc-sonnet-low review: 1 pass, 1 partial, 0 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-sonnet-medium review: 1 pass, 0 partial, 1 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-sonnet-high review: 1 pass, 0 partial, 1 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-opus-medium review: 1 pass, 0 partial, 1 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-haiku-low fix: 2 pass, 0 partial, 0 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-opus-xhigh pin-tests: 2 pass, 0 partial, 0 fail (calibration-1, calibration-2)',
    'CALIBRATION cc-sonnet-xhigh review: 1 pass, 0 partial, 0 fail (calibration-2)',
    'CALIBRATION cc-opus-max review: 1 pass, 0 partial, 0 fail (calibration-2)',
    'CALIBRATION cc-fable-max review: 1 pass, 0 partial, 0 fail (calibration-2)'
  ]) assert.ok(lines.includes(line), `missing: ${line}`);
  // a review-only profile has no pin or fix line: those cells were not run, not ungraded
  for (const id of ['cc-sonnet-xhigh', 'cc-opus-max', 'cc-fable-max']) {
    assert.ok(!lines.some((l) => l.startsWith(`CALIBRATION ${id} pin-tests`) || l.startsWith(`CALIBRATION ${id} fix`)), id);
  }
  assert.ok(!lines.some((l) => /no policy profile|ungraded/.test(l)), r.text);
  const doc = JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'));
  assert.deepEqual(doc.calibration.profiles['cc-sonnet-low'].review, { fail: 0, partial: 1, pass: 1, ungraded: 0 });
  assert.deepEqual(Object.keys(doc.calibration.profiles['cc-opus-max']), ['review']);
  assert.deepEqual(doc.calibration.runs.map((x) => x.run), ['calibration-1', 'calibration-2']);
  // calibration never proposes, partial or not
  assert.deepEqual(r.proposals, []);
  // a run-2 review result outside PASS/PARTIAL/FAIL is ungraded, never a pass; result wins over a stray boolean score
  const odd = structuredClone(CAL2['sonnet-low']);
  odd['review-grade'].result = 'pass';
  const both = structuredClone(CAL2['sonnet-medium']);
  both['review-grade'].score = true;
  const t2 = calibrationTrace([{ 'sonnet-low': odd, 'sonnet-medium': both }]);
  const r2 = rate({ traceDir: t2, policyPath: LIVE_OFF_PATH, now: NOW });
  assert.match(r2.text, /^CALIBRATION cc-sonnet-low review: 0 pass, 0 partial, 0 fail, 1 ungraded \(calibration-1\)$/m);
  assert.match(r2.text, /^CALIBRATION cc-sonnet-medium review: 0 pass, 0 partial, 1 fail \(calibration-1\)$/m);
});

// P3-R1: a profile is matched by its own tasks' usage, never the grader's. A review-only run-2 observation whose own
// usage carries no model must not borrow usage.grade's (opus) model: its grades would land on an opus profile's line.
test('rate: a calibration observation whose own usage has no model is never matched through the grader\'s usage (labelled no policy profile, not counted under the grader\'s profile)', () => {
  const obs = structuredClone(CAL2['sonnet-xhigh']);
  delete obs.usage.review.model;
  assert.ok(typeof obs.usage.grade.model === 'string' && obs.usage.grade.model.startsWith('claude-opus'), 'the grader is an opus model');
  const grader = loadPolicy(LIVE_OFF_PATH).profiles.find((p) => p.model === obs.usage.grade.model && p.effort === 'xhigh');
  assert.ok(grader, 'the grader\'s model at the observation\'s effort names a policy profile: the case the guard exists for');
  const trace = calibrationTrace([{}, { 'sonnet-xhigh': obs }]);
  const r = rate({ traceDir: trace, policyPath: LIVE_OFF_PATH, now: NOW });
  const lines = r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  assert.deepEqual(lines, ['CALIBRATION sonnet-xhigh (no policy profile) review: 1 pass, 0 partial, 0 fail (calibration-2)'], r.text);
  assert.ok(!lines.some((l) => l.startsWith(`CALIBRATION ${grader.id} `)), r.text);
  const doc = JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'));
  assert.deepEqual(Object.keys(doc.calibration.profiles), ['sonnet-xhigh (no policy profile)']);
});

// deliverable F: an accepted outcome that completed more tokens than the profile's headroom-tested proposes the raise
// (headroom-tested is the largest completed run, rounded up to the next thousand, never lowered); proposed, never applied
const HEADROOM_SUFFIX = 'not applied — the lead ratifies by editing host-policy.json';
test('rate: an accepted outcome above headroom-tested proposes the raise (the stale cc-opus-high headroom behind sr-policy-3 seq 1); unknown or lower tokens propose nothing', () => {
  // the committed trace under the policy the sr-policy-2 unit ran on (host-policy-1, cc-opus-high 514000): the
  // accepted sr-policy-2 outcome completed 770527 tokens, and the raise the lead applied by hand in 490b7ed is proposed
  const real = frozenTrace(FREEZE_HP2);   // the sr-policy-3 outcome (847844 tokens, after the freeze) is left out
  // the Fable re-calibration's runs (calibration-9 and -10, 2026-11-30) name the category pin-tests, which host-policy-1
  // does not have, so rate refuses them under it; they postdate this policy by six weeks and are left out
  for (const n of [9, 10]) rmSync(join(real, `calibration-${n}`), { recursive: true, force: true });
  const policyBefore = readFileSync(FIXTURE_POLICY_PATH, 'utf8');
  const r1 = cli(['rate', '--trace', real, '--now', '2026-10-18T02:00:00Z', '--policy', FIXTURE_POLICY_PATH]);
  assert.equal(r1.code, 0, r1.stderr);
  const headroomLines = (text) => text.split('\n').filter((l) => /^PROPOSAL profiles\./.test(l));
  assert.deepEqual(headroomLines(r1.stdout), [`PROPOSAL profiles.cc-opus-high.headroom-tested: 514000 -> 771000 (accepted outcome sr-policy-2 completed 770527 tokens); ${HEADROOM_SUFFIX}`]);
  assert.equal(readFileSync(FIXTURE_POLICY_PATH, 'utf8'), policyBefore, 'proposed, never applied');
  const doc = JSON.parse(readFileSync(join(real, 'qualification-stats.json'), 'utf8'));
  assert.deepEqual(doc['headroom-proposals'], [{ profile: 'cc-opus-high', from: 514000, to: 771000, tokens: 770527, task: 'sr-policy-2' }]);
  // once raised (host-policy-2 after 490b7ed, and host-policy-3), the same ledger proposes nothing
  for (const policy of [HP2_OFF_PATH, HP3_OFF_PATH]) {
    const r = cli(['rate', '--trace', real, '--now', '2026-10-18T02:00:00Z', '--policy', policy]);
    assert.equal(r.code, 0, r.stderr);
    assert.deepEqual(headroomLines(r.stdout), [], policy);
  }

  // synthetic outcomes on the base fixture (cc-opus-high headroom-tested 514000)
  const trace = tmp();
  const cycleWith = (taskId, value, tokens) => {
    const d = run(req({ taskId }), { traceDir: trace });
    dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    return recordOutcome(withTokens({ 'task-id': taskId, outcome: value, 'original-brief-fingerprint': d.briefFingerprint }, tokens), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  };
  const rateHere = () => rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  cycleWith('h-unknown', 'accepted', null);       // tokens unknown
  cycleWith('h-absent', 'accepted', undefined);   // tokens absent
  cycleWith('h-below', 'accepted', 300000);
  cycleWith('h-equal', 'accepted', 514000);       // completed exactly the headroom: nothing to raise
  cycleWith('h-failed', 'verification-failed', 900000); // not accepted: not a completed run
  assert.deepEqual(rateHere().headroomProposals, []);
  assert.ok(!/PROPOSAL profiles\./.test(rateHere().text));
  cycleWith('h-above', 'accepted', 600001);
  cycleWith('h-most', 'accepted', 700500);
  const r = rateHere();
  // one proposal per profile, from its largest accepted run, rounded up to the next thousand
  assert.deepEqual(r.headroomProposals, [{ profile: 'cc-opus-high', from: 514000, to: 701000, tokens: 700500, task: 'h-most' }]);
  assert.match(r.text, new RegExp(`^PROPOSAL profiles\\.cc-opus-high\\.headroom-tested: 514000 -> 701000 \\(accepted outcome h-most completed 700500 tokens\\); ${HEADROOM_SUFFIX}$`, 'm'));
  assert.ok(!/^no proposals$/m.test(r.text));
  // a superseded outcome does not count: h-most's dispatch is re-recorded verification-failed, so h-above carries it
  const most = readLedger(trace).filter((x) => x['task-id'] === 'h-most' && x.kind === 'outcome').pop();
  recordOutcome(withTokens({ 'task-id': 'h-most', outcome: 'verification-failed', 'original-brief-fingerprint': most['brief-fingerprint'] }, 700500), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(rateHere().headroomProposals, [{ profile: 'cc-opus-high', from: 514000, to: 601000, tokens: 600001, task: 'h-above' }]);
  // decide is not changed by a headroom proposal: it routes by the policy as it stands
  assert.deepEqual(run(req({ taskId: 'h-next' }), { traceDir: trace }).decision['pending-proposals'], []);
});

// the usage-window coefficients ratified from calibration run 2's measurement (host-policy-3); the gate's arithmetic
// is unchanged, only the declared numbers and their basis
const RUN2_TOKENS = 7872276; // trace/calibration-2/results-table.md 'Totals': the workflow's reported sub-agent tokens
test('usage windows (host-policy-3): the coefficients ratified from run 2 (0.05, 0.015) are above the measured values, the lead reserve raised (0.25, 0.10), ratified-at the second reading, the basis names the measurement', () => {
  const uw = loadPolicy(HP3_POLICY_PATH)['usage-windows'];
  const readings = readFileSync(join(HERE, 'trace', 'usage.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
  const at = (ts) => readings.find((r) => r.ts === ts);
  const [from, to] = [at('2026-10-17T23:22:51Z'), at('2026-10-18T01:23:32Z')];
  assert.ok(from && to, 'both readings of the measurement are in trace/usage.jsonl');
  const want = { five_hour: [0.05, 0.25, 18000], seven_day: [0.015, 0.1, 604800] };
  for (const [w, [coefficient, reserve, length]] of Object.entries(want)) {
    const x = uw.windows[w];
    assert.deepEqual([x['utilization-per-mtok'], x['lead-reserve'], x['ratified-at'], x['stop-at'], x['length-seconds']], [coefficient, reserve, '2026-10-18T01:23:32Z', 0.9, length], w);
    // the measured coefficient over the run, and the declared one above it (the conservative direction), within 1.6x
    const measured = (to.windows[w].utilization - from.windows[w].utilization) / (RUN2_TOKENS / 1e6);
    assert.ok(coefficient > measured && coefficient < measured * 1.6, `${w}: declared ${coefficient}, measured ${measured}`);
  }
  assert.equal(Math.round(((to.windows.five_hour.utilization - from.windows.five_hour.utilization) / (RUN2_TOKENS / 1e6)) * 1e4) / 1e4, 0.0343);
  assert.equal(Math.round(((to.windows.seven_day.utilization - from.windows.seven_day.utilization) / (RUN2_TOKENS / 1e6)) * 1e4) / 1e4, 0.0102);
  for (const part of ['wf_fe91e1d6-d78', '2026-10-17T23:22:51Z', '2026-10-18T01:23:32Z', '7872276', '2026-10-17T23:07:08Z', 'not dispatched through the adapter']) {
    assert.ok(uw['coefficient-basis'].includes(part), `coefficient-basis names ${part}`);
  }
  // the gate's arithmetic: the limit is stop-at - lead-reserve, as before
  const d = computeDecision(req({ category: 'build-core' }), loadPolicy(HP3_POLICY_PATH), [], {}, { readings: [{ ts: NOW, windows: { five_hour: { utilization: 0.6, 'resets-at': isoAt(NOW_MS + 4 * HOUR) }, seven_day: { utilization: 0.05, 'resets-at': isoAt(NOW_MS + 144 * HOUR) } } }] });
  assert.equal(d.route, 'delegate');
  assert.equal(d.usage.windows.five_hour.projected, 0.6273); // 0.6 + 0.545 x 0.05
  assert.equal(d.usage.windows.five_hour['headroom-mtok'], 1); // (0.9 - 0.25 - 0.6) / 0.05
  assert.match(d.candidates['cc-opus-high'].walkthrough[3].note, /usage window five_hour binds: projected 0\.6273 <= 0\.65$/);
  assert.ok(d.uncertainty.includes(`usage windows: coefficients host-declared (${uw['coefficient-basis']})`));
  // rate on the committed readings: the ratification is after every observation, so nothing is considered or proposed
  // The copied trace is cut at that instant: the live trace keeps growing, and its first clean reading pair after the
  // ratification (2026-10-18T21:59:28Z to 2026-10-19T03:01:34Z, sr-pack and sr-evidence inside it, nothing in flight at
  // either) is considered by rate - which is what the lead reserve and the coefficients exist to be measured by. The
  // test pins the state at the ratification, so it stays a function of records no later record can change.
  const real = tmp();
  cpSync(join(HERE, 'trace'), real, { recursive: true });
  for (const file of ['usage.jsonl', 'ledger.jsonl']) {
    const kept = readFileSync(join(real, file), 'utf8').split('\n').filter((l) => l.trim() && JSON.parse(l).ts <= '2026-10-18T02:00:00Z');
    writeFileSync(join(real, file), kept.map((l) => `${l}\n`).join(''));
  }
  const r = rate({ traceDir: real, policyPath: HP3_POLICY_PATH, now: '2026-10-18T02:00:00Z' });
  for (const w of ['five_hour', 'seven_day']) {
    assert.equal(r.stats.usage[w]['ratified-at'], '2026-10-18T01:23:32Z', w);
    assert.equal(r.stats.usage[w].considered, 0, w);
  }
  assert.deepEqual(r.usageProposals, []);
});

test('usage (host-policy-3): with no file it prints the headroom from the ratified coefficients and reserve, on a synthetic reading and on the committed readings', () => {
  const trace = tmp();
  usageCli(trace, rateLimitInfo(NOW, { five: 0.6 }), NOW, HP3_POLICY_PATH);
  const s = cli(['usage', '--trace', trace, '--now', isoAt(NOW_MS + 12 * MIN), '--policy', HP3_POLICY_PATH]);
  assert.equal(s.code, 0, s.stderr);
  assert.match(s.stdout, /^ {2}five_hour: utilization 0\.6, resets 2026-10-17T23:00:00Z, headroom 1 Mtok \(\(0\.9 - 0\.25 - 0\.6\) \/ 0\.05\)$/m);
  assert.match(s.stdout, /^ {2}seven_day: utilization 0\.05, resets 2026-10-23T19:00:00Z, headroom 50 Mtok \(\(0\.9 - 0\.1 - 0\.05\) \/ 0\.015\)$/m);
  // the committed readings (copied), pinned to two instants no later record can change: readings are monotonic and the
  // trace already holds later ones, so the latest at or before 01:35:00 is 01:30:06 for good, with nothing dispatched after
  // it yet (the sr-policy-3 dispatch is at 01:38:00); at 01:38:30 the latest is 01:37:37 and that dispatch (829000
  // usage-tokens) is after it (the lead's P3-L1: the builder's --now 01:45 picked up every later reading).
  const real = tmp();
  cpSync(join(HERE, 'trace'), real, { recursive: true });
  const live = cli(['usage', '--trace', real, '--now', '2026-10-18T01:35:00Z', '--policy', HP3_POLICY_PATH]);
  assert.equal(live.code, 0, live.stderr);
  assert.equal(live.stdout, [
    'latest usage reading 2026-10-18T01:30:06Z (age 4.9 min, max 30)',
    '  five_hour: utilization 0.42, resets 2026-10-18T04:00:00Z, headroom 4.6 Mtok ((0.9 - 0.25 - 0.42) / 0.05)',
    '  seven_day: utilization 0.36, resets 2026-10-24T18:00:00Z, headroom 29.3333 Mtok ((0.9 - 0.1 - 0.36) / 0.015)',
    ''
  ].join('\n'));
  const dispatched = cli(['usage', '--trace', real, '--now', '2026-10-18T01:38:30Z', '--policy', HP3_POLICY_PATH]);
  assert.equal(dispatched.code, 0, dispatched.stderr);
  assert.equal(dispatched.stdout, [
    'latest usage reading 2026-10-18T01:37:37Z (age 0.88 min, max 30)',
    '  dispatched and not in the reading: 829000 tokens (829000 since the reading, 0 in flight from before it)',
    '  five_hour: utilization 0.47, resets 2026-10-18T04:00:00Z, headroom 2.771 Mtok ((0.9 - 0.25 - 0.47) / 0.05 - 0.829 dispatched and not in the reading)',
    '  seven_day: utilization 0.38, resets 2026-10-24T18:00:00Z, headroom 27.171 Mtok ((0.9 - 0.1 - 0.38) / 0.015 - 0.829 dispatched and not in the reading)',
    ''
  ].join('\n'));
});

// ---------------------------------------------------------------------------------------------
// host-policy-4 (unit sr-policy-4): calibration-3 under the lead's qualification rules (briefs/policy4-builder.md);
// the host-policy-3 assertions above stay on the host-policy-3 fixture
// ---------------------------------------------------------------------------------------------
test('fixture: trace/policies/host-policy-3.json is the pre-revision policy, byte-identical to the policy the sr-policy-4 decisions were bound to', () => {
  assert.ok(existsSync(HP3_POLICY_PATH), 'the host-policy-3 fixture exists');
  for (const seq of [1, 2]) {
    const bound = JSON.parse(readFileSync(join(goldenDir, `sr-policy-4-${seq}.json`), 'utf8')).bindings;
    assert.equal(bound['policy-revision'], 'host-policy-3', `sr-policy-4-${seq}`);
    assert.equal(createHash('sha256').update(readFileSync(HP3_POLICY_PATH)).digest('hex'), bound['policy-sha256'], `sr-policy-4-${seq}`);
  }
  assert.equal(loadPolicy(HP3_POLICY_PATH)['policy-revision'], 'host-policy-3');
  assert.equal(JSON.parse(readFileSync(HP3_POLICY_PATH, 'utf8')).request, undefined, 'a policy, never a decision');
});

const CAL3 = JSON.parse(readFileSync(join(HERE, 'trace', 'calibration-3', 'observations.json'), 'utf8'));
const RUN3_ID = 'wf_4e9ef48d-066 (calibration-3): ';
const RUN3_SUPPLEMENTARY = '; fix (cc-haiku-high) and review (cc-haiku-low) from the supplementary run wf_dbe29a64-3b2 (amendment A-1)';
// the lead's applied table (briefs/policy4-builder.md): categories added to or removed from the host-policy-3
// qualified-for; every other field of every profile is unchanged but for the entries
const HP4_TABLE = {
  'cc-haiku-low': { remove: ['fix'] },
  'cc-haiku-medium': {},
  'cc-haiku-high': {},
  'cc-sonnet-low': { add: ['review'] },
  'cc-sonnet-medium': {},
  'cc-sonnet-high': { add: ['review'] },
  'cc-sonnet-xhigh': { add: ['review'] },
  'cc-opus-medium': {},
  'cc-opus-high': {},
  'cc-opus-xhigh': {},
  'cc-opus-max': { add: ['review'] },
  'cc-fable-medium': { remove: ['pin-tests'] },
  'cc-fable-high': {},
  'cc-fable-xhigh': {},
  'cc-fable-max': { add: ['review'] }
};
const HP4_REVIEWER = 'host-declared (lead) from calibration-1, calibration-2 and calibration-3 grades';
const HP4_EXTRA = {
  'cc-haiku-low': 'demoted from fix 2026-10-18: two consecutive verification-failed outcomes (fix-u7-r3 seq 4, fix-x2-2 seq 3; rate proposal ratified); re-qualification needs two later passes',
  'cc-fable-medium': 'pin-tests blocked 2026-10-18: calibration-3 pin FAIL (over-specified pin, lead-notes N-1); two later passes needed'
};
// the entries revision 4 appends to a profile's host-policy-3 evidence, in order: the run-3 run id (a review-only
// profile's says so, as revision 3 wrote it), its run-3 grades, then the demotion or block entry
function hp4NewEntries(id, o) {
  const graded = o.pin ? 'pin, fix and review graded in trace/calibration-3/ (results-table.md, observations.json)'
    : 'review graded in trace/calibration-3/ (results-table.md, observations.json); a review-only profile in that run (no pin or fix cell)';
  const supplementary = ['cc-haiku-high', 'cc-haiku-low'].includes(id) ? RUN3_SUPPLEMENTARY : '';
  return [`${RUN3_ID}${graded}${supplementary}`, ...gradeEntries(3, o), ...(HP4_EXTRA[id] ? [HP4_EXTRA[id]] : [])];
}

test('host-policy-4 (fixture): the lead\'s table applied - qualified-for, the three runs\' grade entries and run ids, the demotion and block entries, headroom rule over the three runs; nothing else changes', () => {
  const raw = JSON.parse(readFileSync(HP4_POLICY_PATH, 'utf8'));
  const hp3 = JSON.parse(readFileSync(HP3_POLICY_PATH, 'utf8'));
  const live = loadPolicy(HP4_POLICY_PATH);
  assert.equal(live['policy-revision'], 'host-policy-4');
  // categories, economics, usage windows, prices, harness, authorization, isolation, accounting, opt-ins: untouched
  const rest = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['policy-revision', 'profiles'].includes(k)));
  assert.deepEqual(rest(raw), rest(hp3), 'only the revision and the profiles change');
  assert.deepEqual(raw.profiles.map((p) => p.id), hp3.profiles.map((p) => p.id), 'the fifteen profiles of host-policy-3, in order');
  assert.deepEqual(Object.keys(HP4_TABLE).sort(), raw.profiles.map((p) => p.id).sort());
  const fixed = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['qualified-for', 'qualified-at', 'reviewer', 'evidence'].includes(k)));
  const seen = new Set();
  for (const o of Object.values(CAL3)) {
    const pr = calProfileAny(live, o);
    assert.ok(pr, `${o.profile} (calibration-3) has a policy profile`);
    seen.add(pr.id);
    const before = hp3.profiles.find((p) => p.id === pr.id);
    const want = HP4_TABLE[pr.id];
    const after = raw.profiles.find((p) => p.id === pr.id);
    assert.deepEqual(fixed(after), fixed(before), `${pr.id}: model, effort, config, tools, vision, context, headroom, expires unchanged`);
    const expected = before['qualified-for'].filter((c) => !(want.remove ?? []).includes(c)).concat(want.add ?? []);
    assert.deepEqual([...after['qualified-for']].sort(), [...expected].sort(), `${pr.id} qualified-for`);
    for (const c of want.remove ?? []) assert.ok(before['qualified-for'].includes(c), `${pr.id} held ${c} before its removal`);
    for (const c of want.add ?? []) assert.ok(!before['qualified-for'].includes(c), `${pr.id} lacked ${c} before its addition`);
    if (want.add || want.remove) {
      assert.deepEqual([after['qualified-at'], after.reviewer], ['2026-10-18', HP4_REVIEWER], `${pr.id}: a qualification added or removed in host-policy-4`);
    } else {
      assert.deepEqual([after['qualified-at'], after.reviewer], [before['qualified-at'], before.reviewer], `${pr.id}: unchanged, gains the entries`);
    }
    assert.equal(after.expires, '2027-01-15', pr.id);
    // host-policy-3's evidence kept verbatim, then exactly the run-3 entries
    assert.deepEqual(after.evidence, [...before.evidence, ...hp4NewEntries(pr.id, o)], `${pr.id} evidence`);
  }
  assert.equal(seen.size, 15, 'every profile was calibrated in run 3');
  // the grade entries are exactly the three runs' grades, each run with its run id (accepted outcomes up to the
  // fixture's freeze, P3-L2: a later accepted outcome raises the live policy, never the fixture)
  const accepted = acceptedTokens(FREEZE_HP4);
  for (const pr of raw.profiles) {
    const obs = [CAL1, CAL2, CAL3].map((cal) => Object.values(cal).filter((o) => calProfileAny(live, o)?.id === pr.id));
    const grades = obs.flatMap((list, i) => list.flatMap((o) => gradeEntries(i + 1, o)));
    assert.deepEqual(pr.evidence.filter((e) => e.startsWith('calibration-')).sort(), grades.sort(), `${pr.id}: no grade entry beyond the three runs'`);
    obs.forEach((list, i) => { if (list.length) assert.ok(pr.evidence.some((e) => e.startsWith({ ...RUN_IDS, 3: RUN3_ID }[i + 1])), `${pr.id} lacks the calibration-${i + 1} run id`); });
    // headroom-tested: the largest completed run (three calibration runs, accepted outcomes), rounded up to the next
    // thousand, never lowered below host-policy-3's
    const runs = obs.flat().flatMap((o) => ['pin', 'fix', 'review'].map((t) => o.usage?.[t]).filter((u) => u && u.state === 'done').map((u) => u.tokens));
    const before = hp3.profiles.find((p) => p.id === pr.id)['headroom-tested'];
    assert.equal(pr['headroom-tested'], Math.max(before, Math.ceil(Math.max(...runs, accepted[pr.id] ?? 0) / 1000) * 1000), `${pr.id} headroom rule`);
    // run 3 raises nothing: every run-3 cell is below the profile's current figure
    const run3 = obs[2].flatMap((o) => ['pin', 'fix', 'review'].map((t) => o.usage?.[t]).filter((u) => u && u.state === 'done').map((u) => u.tokens));
    assert.ok(Math.max(...run3) < pr['headroom-tested'], `${pr.id}: run 3 max ${Math.max(...run3)} below ${pr['headroom-tested']}`);
  }
  // the brief's largest run-3 cells, spelled out
  const cell = (key, task) => CAL3[key].usage[task].tokens;
  assert.deepEqual([cell('sonnet-xhigh', 'review'), cell('opus-max', 'review'), cell('fable-max', 'review'), cell('haiku-high', 'fix')], [227264, 266339, 189364, 142418]);
  assert.deepEqual(['cc-sonnet-xhigh', 'cc-opus-max', 'cc-fable-max', 'cc-haiku-high'].map((id) => live.profiles.find((p) => p.id === id)['headroom-tested']), [328000, 307000, 230000, 726000]);
  // the demotion and the block are recorded on their profiles only
  for (const [id, entry] of Object.entries(HP4_EXTRA)) {
    assert.deepEqual(raw.profiles.filter((p) => p.evidence.includes(entry)).map((p) => p.id), [id], entry);
  }
  assert.ok(raw.profiles.find((p) => p.id === 'cc-fable-medium').evidence.includes('calibration-3: pin-tests FAIL (n=1)'));
  assert.ok(!raw.profiles.some((p) => p.evidence.some((e) => / PARTIAL /.test(e) && e.startsWith('calibration-3:'))), 'no PARTIAL in run 3');
});

const hp4Req = (category, over = {}) => reqFor(loadPolicy(HP4_OFF_PATH), category, over);
test('host-policy-4 routing (fixture): pin-tests -> cc-haiku-low; fix -> cc-haiku-high with cc-sonnet-xhigh the reviewer; review -> cc-sonnet-xhigh; the demoted, blocked and one-later-pass profiles alone are blocked', () => {
  const live = loadPolicy(HP4_OFF_PATH);
  // pin-tests: unchanged, cc-haiku-low at $1.06; cc-fable-medium no longer qualified
  const pin = computeDecision(hp4Req('pin-tests'), live, []);
  assert.deepEqual([pin.route, pin.profile, pin['all-in-bound-usd'], pin['review-profile']], ['delegate', 'cc-haiku-low', 1.06, null]);
  assert.equal(pin.candidates['cc-fable-medium'].reason, 'cc-fable-medium not qualified for pin-tests');
  // fix (193000): cc-haiku-low gone, cc-haiku-medium's 183000 does not admit it, so cc-haiku-high; the required reviewer is
  // now the cheapest review-qualified profile whose headroom admits the 209000-token median: cc-sonnet-xhigh
  const fix = computeDecision(hp4Req('fix'), live, []);
  assert.deepEqual([fix.route, fix.profile, fix['review-profile']], ['delegate', 'cc-haiku-high', 'cc-sonnet-xhigh']);
  const c = fix.candidates['cc-haiku-high'];
  assert.deepEqual([c['work-bound-usd'], c['review-bound-usd'], c['overhead-bound-usd'], c['all-in-bound-usd']], [0.0965, 2.09, 1, 3.1865]);
  assert.deepEqual(fix['eligible-ordered'], ['cc-haiku-high', 'cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high']);
  assert.deepEqual(['cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high'].map((id) => fix.candidates[id]['all-in-bound-usd']), [6.95, 6.95, 12.74]);
  assert.equal(fix.candidates['cc-haiku-low'].reason, 'cc-haiku-low not qualified for fix; context: 193000 tokens not below headroom-tested 175000 on cc-haiku-low');
  assert.equal(fix.candidates['cc-haiku-medium'].reason, 'context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium');
  // P4-R2: a fix estimated below cc-haiku-low's 175k headroom went to cc-haiku-low under host-policy-3 and now goes to
  // cc-haiku-medium, the cheapest fix-qualified profile whose 183k headroom admits it
  const small = computeDecision(reqFor(live, 'fix', { estimatedTokens: 150000 }), live, []);
  assert.deepEqual([small.route, small.profile, small['review-profile']], ['delegate', 'cc-haiku-medium', 'cc-sonnet-xhigh']);
  assert.equal(small.candidates['cc-haiku-low'].reason, 'cc-haiku-low not qualified for fix');
  // review (209000): the newly qualified cc-sonnet-xhigh is the cheapest whose headroom admits it; cc-sonnet-low and
  // cc-sonnet-high are qualified and fail Gate 2 on headroom
  const review = computeDecision(hp4Req('review'), live, []);
  assert.deepEqual([review.route, review.profile, review['all-in-bound-usd']], ['delegate', 'cc-sonnet-xhigh', 3.09]);
  const s = review.candidates['cc-sonnet-xhigh'];
  assert.deepEqual([s['work-bound-usd'], s['review-bound-usd'], s['overhead-bound-usd']], [2.09, 0, 1]);
  assert.deepEqual(review['eligible-ordered'], ['cc-sonnet-xhigh', 'cc-opus-high', 'cc-opus-xhigh', 'cc-opus-max', 'cc-fable-high', 'cc-fable-max']);
  for (const [id, h] of [['cc-sonnet-low', 114000], ['cc-sonnet-high', 183000], ['cc-fable-medium', 172000]]) {
    assert.equal(review.candidates[id].reason, `context: 209000 tokens not below headroom-tested ${h} on ${id}`, id);
  }
  // one later pass is not a qualification: these five alone route blocked at Gate 2
  const five = ['cc-haiku-low', 'cc-haiku-medium', 'cc-haiku-high', 'cc-sonnet-medium', 'cc-opus-medium'];
  const later = computeDecision(hp4Req('review', { candidates: five }), live, []);
  assert.equal(later.route, 'blocked');
  for (const id of five) {
    assert.equal(later.candidates[id]['first-failing-gate'], 2, id);
    assert.match(later.candidates[id].reason, new RegExp(`^${id} not qualified for review`), id);
  }
  // demoted: cc-haiku-low alone routes a fix blocked; blocked: cc-fable-medium alone routes a pin blocked
  const demoted = computeDecision(hp4Req('fix', { candidates: ['cc-haiku-low'] }), live, []);
  assert.deepEqual([demoted.route, demoted.candidates['cc-haiku-low']['first-failing-gate']], ['blocked', 2]);
  assert.match(demoted.candidates['cc-haiku-low'].reason, /^cc-haiku-low not qualified for fix/);
  const pinBlocked = computeDecision(hp4Req('pin-tests', { candidates: ['cc-fable-medium'] }), live, []);
  assert.deepEqual([pinBlocked.route, pinBlocked.candidates['cc-fable-medium']['first-failing-gate'], pinBlocked.candidates['cc-fable-medium'].reason],
    ['blocked', 2, 'cc-fable-medium not qualified for pin-tests']);
  // the CLI on the fixture agrees (feature-off derivative, as the other policy decisions)
  for (const [category, profile] of [['fix', 'cc-haiku-high'], ['review', 'cc-sonnet-xhigh'], ['pin-tests', 'cc-haiku-low']]) {
    const decided = cliDecide(hp4Req(category, { taskId: `hp4-${category}` }), HP4_OFF_PATH);
    assert.equal(decided.bindings['policy-revision'], 'host-policy-4', category);
    assert.deepEqual([decided.decision.route, decided.decision.profile], ['delegate', profile], category);
  }
});

test('host-policy-4 routing (fixture): the stored build request, after a fresh synthetic reading, delegates to cc-opus-high with cc-sonnet-xhigh the required reviewer ($9.41, the golden\'s $11.50 less the review difference)', () => {
  const trace = tmp();
  const at = STORED_BUILD.request.now;
  const r = usageCli(trace, rateLimitInfo(at, { five: 0.2, seven: 0.05, fiveResetMs: 4 * HOUR, sevenResetMs: 144 * HOUR }), at, HP4_POLICY_PATH);
  assert.equal(r.code, 0, r.stderr);
  const d = decideOn(STORED_BUILD.request, trace, HP4_POLICY_PATH);
  assert.deepEqual([d.route, d.decision.profile, d.decision['review-profile']], ['delegate', 'cc-opus-high', 'cc-sonnet-xhigh']);
  const c = d.decision.candidates['cc-opus-high'];
  assert.deepEqual([c['work-bound-usd'], c['review-bound-usd'], c['overhead-bound-usd'], c['all-in-bound-usd']], [6.32, 2.09, 1, 9.41]);
  assert.equal(STORED_BUILD.decision['all-in-bound-usd'], 11.5, 'the golden: the same work and overhead with the review at cc-opus-high ($4.18)');
  assert.deepEqual(d.decision['eligible-ordered'], STORED_BUILD.decision['eligible-ordered']);
  // the usage projection counts tokens, not the reviewer's price: work + the review median + overhead, as before
  assert.equal(d.decision['usage-tokens'], 545000);
  assert.equal(d.decision.usage['reading-ts'], at);
});

// deliverable C: a demotion proposal concerns a qualified profile. Once the lead ratified it (cc-haiku-low no longer
// holds fix), the same ledger proposes nothing for that pair - a proposal that outlived its ratification would be
// re-proposed forever - and the outcome stats still count the two verification-failed fixes
const DEMOTE_HAIKU_LOW = 'PROPOSAL demote cc-haiku-low from fix: 2 consecutive verification-failed (fix-u7-r3, fix-x2-2); not applied — the lead ratifies by editing host-policy.json';
test('rate (host-policy-4 fixture): no demotion proposal for cc-haiku-low from fix once it no longer holds the category; the host-policy-3 fixture still proposes it from the same ledger; the stats keep the two failures', () => {
  const at = '2026-10-18T09:30:00Z';
  const before = cli(['rate', '--trace', frozenTrace(FREEZE_HP3), '--now', at, '--policy', HP3_POLICY_PATH]);
  assert.equal(before.code, 0, before.stderr);
  assert.ok(before.stdout.split('\n').includes(DEMOTE_HAIKU_LOW), before.stdout);
  const trace = frozenTrace(FREEZE_HP3);
  const after = cli(['rate', '--trace', trace, '--now', at, '--policy', HP4_POLICY_PATH]);
  assert.equal(after.code, 0, after.stderr);
  assert.ok(!/^PROPOSAL (demote|qualify|re-qualify) cc-haiku-low /m.test(after.stdout), after.stdout);
  const r = rate({ traceDir: frozenTrace(FREEZE_HP3), policyPath: HP4_POLICY_PATH, now: at });
  assert.deepEqual(r.proposals, [], 'no outcome proposal under host-policy-4');
  assert.deepEqual(r.headroomProposals, [], 'no headroom raise either');
  const doc = JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'));
  assert.equal(doc['policy-revision'], 'host-policy-4');
  assert.deepEqual(doc.proposals, []);
  assert.equal(doc.stats['cc-haiku-low'].fix['verification-failed'], 2, 'the history is kept; only the proposal is gone');
});

test('rate (host-policy-4 fixture): the CALIBRATION lines count calibration-1, -2 and -3 per profile and category - the counts the lead\'s table turns on', () => {
  const live = loadPolicy(HP4_OFF_PATH);
  const r = rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3]), policyPath: HP4_OFF_PATH, now: NOW });
  const lines = r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  const want = {};
  for (const [run, obs] of [[1, CAL1], [2, CAL2], [3, CAL3]]) {
    for (const o of Object.values(obs)) {
      for (const e of gradeEntries(run, o)) {
        const [, cat, word] = /^calibration-\d+: (\S+) (\S+) /.exec(e);
        const c = ((want[calProfileAny(live, o).id] ??= {})[cat] ??= { pass: 0, partial: 0, fail: 0, runs: [] });
        c[word.toLowerCase()] += 1;
        c.runs.push(`calibration-${run}`);
      }
    }
  }
  const expected = Object.keys(want).sort().flatMap((id) => ['pin-tests', 'fix', 'review'].filter((cat) => want[id][cat])
    .map((cat) => { const c = want[id][cat]; return `CALIBRATION ${id} ${cat}: ${c.pass} pass, ${c.partial} partial, ${c.fail} fail (${c.runs.join(', ')})`; }));
  assert.deepEqual(lines, expected, r.text);
  const all = '(calibration-1, calibration-2, calibration-3)';
  for (const line of [
    `CALIBRATION cc-sonnet-high review: 2 pass, 0 partial, 1 fail ${all}`,
    `CALIBRATION cc-sonnet-low review: 2 pass, 1 partial, 0 fail ${all}`,
    'CALIBRATION cc-sonnet-xhigh review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)',
    'CALIBRATION cc-opus-max review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)',
    'CALIBRATION cc-fable-max review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)',
    `CALIBRATION cc-sonnet-medium review: 2 pass, 0 partial, 1 fail ${all}`,
    `CALIBRATION cc-opus-medium review: 2 pass, 0 partial, 1 fail ${all}`,
    `CALIBRATION cc-haiku-low review: 1 pass, 0 partial, 2 fail ${all}`,
    `CALIBRATION cc-haiku-medium review: 1 pass, 0 partial, 2 fail ${all}`,
    `CALIBRATION cc-haiku-high review: 1 pass, 0 partial, 2 fail ${all}`,
    `CALIBRATION cc-haiku-low fix: 3 pass, 0 partial, 0 fail ${all}`,
    `CALIBRATION cc-fable-medium pin-tests: 2 pass, 0 partial, 1 fail ${all}`
  ]) assert.ok(lines.includes(line), `missing: ${line}`);
  // the committed trace prints the same lines, plus run 4's T1 runs (calibration-5..8: haiku, sonnet and opus at high,
  // one PASS each in its own category); stage 4a is invalid for qualification (D-1) and is not in the trace
  const withT1 = structuredClone(want);
  const t1 = [['build-core', 5], ['build-tests', 6], ['research-collect', 7], ['docs-mechanical', 8]];
  for (const id of ['cc-haiku-high', 'cc-sonnet-high', 'cc-opus-high']) {
    for (const [cat, run] of t1) (withT1[id] ??= {})[cat] = { pass: 1, partial: 0, fail: 0, runs: [`calibration-${run}`] };
  }
  // and run 4's stage 4a re-run (calibration-4, wf_6ce5465a-ba1): 12 fix@T3 PASS; the three fable profiles have no
  // host-policy profile and print under their protocol key
  for (const id of ['cc-haiku-low', 'cc-haiku-medium', 'cc-haiku-high', 'cc-sonnet-low', 'cc-sonnet-medium', 'cc-sonnet-high',
    'cc-opus-medium', 'cc-opus-high', 'cc-opus-xhigh', 'fable-medium (no policy profile)', 'fable-high (no policy profile)',
    'fable-xhigh (no policy profile)']) (withT1[id] ??= {})['fix@T3'] = { pass: 1, partial: 0, fail: 0, runs: ['calibration-4'] };
  // and the Fable re-calibration on claude-fable-5-2 (calibration-9, the shared pack; calibration-10, moonaliza-t1-u1-wire):
  // pin and fix PASS in both, review PASS in 9 and FAIL in 10; this test's policy (host-policy-4) names claude-fable-5-1 for
  // its fable profiles, so the cells print under their protocol key (host-policy-9 attributes them: its own rate test)
  const both = ['calibration-9', 'calibration-10'];
  for (const k of ['fable-medium', 'fable-high', 'fable-xhigh']) {
    const id = `${k} (no policy profile)`;
    withT1[id]['pin-tests'] = { pass: 2, partial: 0, fail: 0, runs: both };
    withT1[id].fix = { pass: 2, partial: 0, fail: 0, runs: both };
    withT1[id].review = { pass: 1, partial: 0, fail: 1, runs: both };
  }
  withT1['fable-max (no policy profile)'] = { review: { pass: 1, partial: 0, fail: 1, runs: both } };
  // and the Fable review run calibration-12 (2026-12-02, moonaliza-t1-u1-wire under G-3, review only): fable-medium,
  // fable-high and fable-max PASS, fable-xhigh FAIL
  const reviews = ['calibration-9', 'calibration-10', 'calibration-12'];
  for (const [k, pass, fail] of [['fable-medium', 2, 1], ['fable-high', 2, 1], ['fable-xhigh', 1, 2], ['fable-max', 2, 1]]) {
    withT1[`${k} (no policy profile)`].review = { pass, partial: 0, fail, runs: reviews };
  }
  const cats = ['pin-tests', 'fix', 'fix@T3', 'review', ...t1.map(([cat]) => cat)];
  const expectedCommitted = Object.keys(withT1).sort().flatMap((id) => cats.filter((cat) => withT1[id][cat])
    .map((cat) => { const c = withT1[id][cat]; return `CALIBRATION ${id} ${cat}: ${c.pass} pass, ${c.partial} partial, ${c.fail} fail (${c.runs.join(', ')})`; }));
  const committed = rate({ traceDir: frozenTrace(FREEZE_HP3), policyPath: HP4_OFF_PATH, now: NOW });
  assert.deepEqual(committed.text.split('\n').filter((l) => l.startsWith('CALIBRATION ')), expectedCommitted);
  assert.deepEqual(r.proposals, [], 'calibration counts never propose');
});

// deliverable D of sr-policy-4: the README's revision-4 section quotes decide on host-policy-4 (pinned to its fixture's
// feature-off derivative by sr-policy-5): every gate-walk line, the Profile line (model elided) and the Reservations
// line of a default fix and a default review, the bounds above each cheapest profile's headroom, and the sentences the
// brief asks for
test('README: how calibration run 3 was applied (host-policy-4 fixture) - the routing consequence is decide\'s own output for a default fix and review, with the G-2 sentence, the demotion, the pin block and friction items 19-20', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('### How calibration run 3 was applied (host-policy-4)');
  assert.ok(start >= 0, 'the README carries the run-3 section');
  const section = readme.slice(start, readme.indexOf('\n### ', start + 1));
  const live = loadPolicy(HP4_OFF_PATH);
  for (const category of ['fix', 'review']) {
    const trace = tmp();
    const r = cli(['decide', writeJson(hp4Req(category, { taskId: `readme-${category}` })), '--trace', trace, '--policy', HP4_OFF_PATH]);
    assert.equal(r.code, 0, r.stderr);
    const out = r.stdout.split('\n');
    const walk = out.slice(out.indexOf('Gate walk (per candidate):'), out.findIndex((l) => l.startsWith('Brief')));
    assert.equal(walk.length, 1 + live.profiles.length, category);
    const profile = out.find((l) => l.startsWith('Profile:'));
    const model = live.profiles.find((p) => profile.includes(`(${p.id},`)).model;
    for (const line of [out.find((l) => l.startsWith('Route:')), profile.replace(model, '<model>'), out.find((l) => l.startsWith('Reservations:')), ...walk]) {
      assert.ok(section.includes(`\n${line}\n`), `${category}: README lacks the line\n${line}`);
    }
  }
  const flat = section.replace(/\s+/g, ' ');
  // above each cheapest profile's headroom: the bound decide computes
  const bigFix = computeDecision(hp4Req('fix', { estimatedTokens: 726000 }), live, []);
  const bigReview = computeDecision(hp4Req('review', { estimatedTokens: 328000 }), live, []);
  assert.deepEqual([bigFix.profile, bigFix['all-in-bound-usd'], bigReview.profile, bigReview['all-in-bound-usd']], ['cc-opus-high', 17.61, 'cc-opus-high', 7.56]);
  for (const sentence of [
    'A fix estimated at 726000 tokens or more no longer fits `cc-haiku-high` (or `cc-opus-xhigh`, 246k) and goes to `cc-opus-high` ($17.61 at 726000).',
    'A review estimated at 328000 tokens or more no longer fits `cc-sonnet-xhigh` (or `cc-opus-max`, 307k) and goes to `cc-opus-high` ($7.56 at 328000).',
    'G-2 (lead-notes.md): two of the five adjudicated clusters rest on two prongs of the classification; under the full definition the run-3 review of cc-haiku-medium and cc-haiku-high would be FAIL. The preregistered score (PASS) is what the evidence entries record, and it changes nothing above (both profiles need two later passes either way).'
  ]) assert.ok(flat.includes(sentence), `README lacks: ${sentence}`);
  for (const part of ['fix-u7-r3 seq 4', 'fix-x2-2 seq 3', 'two later passes dated after 2026-10-18', '`pin-tests` for `cc-fable-medium`', 'required reviewer']) {
    assert.ok(flat.includes(part), `the run-3 section names ${part}`);
  }
  const friction = readme.slice(readme.indexOf('## Friction log for Holdshort upstream'));
  assert.match(friction, /\n19\. \*\*The workflow harness relays the operator's latest chat message into every worker/);
  assert.match(friction, /\n20\. \*\*The three-lens adjudication's output schema has no `forbidden` prong/);
});

// ---------------------------------------------------------------------------------------------
// Holdshort Item 4 (accepted upstream 2026-10-18): a null cash counter or spend carries its estimate-only marker
// ---------------------------------------------------------------------------------------------
const ledgerLines = (trace) => readFileSync(join(trace, 'ledger.jsonl'), 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l));

test('Item 4: every record a decision, dispatch and outcome cycle appends carries counters.cash-basis "estimate-only" (accounting.mode); the decision file does not, and old unmarked lines are still read', () => {
  assert.equal(POLICY.accounting.mode, 'estimate-only');
  assert.equal(COMMITTED_POLICY.accounting.mode, 'estimate-only');
  const trace = tmp();
  const d = run(req({ taskId: 'cb-1' }), { traceDir: trace });
  const disp = dispatch('cb-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const out = recordOutcome(outcome({ 'task-id': 'cb-1', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const marked = { 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1, 'cash-basis': 'estimate-only' };
  assert.deepEqual(d.record.counters, { ...marked, 'calls-used': 0 });
  assert.deepEqual(disp.counters, { ...marked, 'calls-used': 1 });
  assert.deepEqual(out.counters, { ...marked, 'calls-used': 1 });
  // on disk: the three lines as appended, each marked
  assert.deepEqual(ledgerLines(trace).map((r) => [r.kind, r.counters['cash-basis']]), [['decision', 'estimate-only'], ['dispatch', 'estimate-only'], ['outcome', 'estimate-only']]);
  // the marker is additive to records, not to decisions: the decision file's counters stay §10.5's six
  const file = JSON.parse(readFileSync(d.decisionPath, 'utf8'));
  assert.equal(Object.hasOwn(file['ledger-before'], 'cash-basis'), false);
  assert.equal(Object.hasOwn(d.decision.counters, 'cash-basis'), false);
  // a CLI cycle writes the same marker
  const cliTrace = tmp();
  assert.equal(cli(['decide', writeJson(req({ taskId: 'cb-2' })), '--trace', cliTrace]).code, 0);
  assert.equal(cli(['dispatch', 'cb-2', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', cliTrace, '--now', NOW]).code, 0);
  assert.ok(ledgerLines(cliTrace).every((r) => r.counters['cash-basis'] === 'estimate-only'));
  // a host whose accounting is not estimate-only gets no marker (the marker states why the counters are null)
  const metered = policyWith((p) => { p.accounting.mode = 'metered'; });
  const mTrace = tmp();
  const md = decide(req({ taskId: 'cb-3' }), { policyPath: metered, traceDir: mTrace });
  assert.equal(Object.hasOwn(md.record.counters, 'cash-basis'), false);
  assert.equal(Object.hasOwn(dispatch('cb-3', 'cc-opus-high', { projectStop: CLEAR, traceDir: mTrace, policyPath: metered, now: NOW }).counters, 'cash-basis'), false);
  // the committed ledger is append-only: its lines written before Item 4 stay unmarked and are still read
  const committed = readLedger(join(HERE, 'trace'));
  assert.ok(committed.length > 0);
  assert.ok(committed.some((r) => !Object.hasOwn(r.counters, 'cash-basis')));
});

test('Item 4: an outcome with evidence.actual-spend null and no actual-spend-basis (absent or null) is stored and recorded with actual-spend-basis "estimate-only"; a supplied "estimate-only" is kept; any other basis is exit 2; a non-null spend gets none', () => {
  const trace = tmp();
  const cycle = (taskId, evidence, policyPath = POLICY_PATH, dir = trace) => {
    const d = decide(req({ taskId }), { policyPath, traceDir: dir });
    dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: dir, policyPath, now: NOW });
    const o = outcome({ 'task-id': taskId, outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint });
    o.evidence = { ...o.evidence, ...evidence };
    const given = JSON.parse(JSON.stringify(o));
    const rec = recordOutcome(o, { traceDir: dir, policyPath, now: NOW });
    assert.deepEqual(o, given, 'the caller\'s Outcome is not mutated');
    const stored = JSON.parse(readFileSync(join(dir, 'outcomes', `${taskId}-${rec.seq}.json`), 'utf8'));
    return { rec, stored, given };
  };
  // null spend, no basis: the stored copy and the record carry the marker; nothing else in the Outcome moves
  const unmarked = cycle('sb-1', {});
  assert.equal(unmarked.given.evidence['actual-spend'], null);
  assert.equal(unmarked.stored.evidence['actual-spend-basis'], 'estimate-only');
  assert.equal(unmarked.stored.evidence['actual-spend'], null);
  assert.deepEqual({ ...unmarked.stored, evidence: { ...unmarked.stored.evidence, 'actual-spend-basis': undefined } }, { ...unmarked.given, evidence: { ...unmarked.given.evidence, 'actual-spend-basis': undefined } });
  assert.equal(unmarked.rec['actual-spend-basis'], 'estimate-only');
  assert.equal(ledgerLines(trace).find((r) => r['task-id'] === 'sb-1' && r.kind === 'outcome')['actual-spend-basis'], 'estimate-only');
  // a supplied basis is kept as given, on the stored copy and the record
  const supplied = cycle('sb-2', { 'actual-spend-basis': 'estimate-only' });
  assert.equal(supplied.stored.evidence['actual-spend-basis'], 'estimate-only');
  assert.deepEqual(supplied.stored, supplied.given);
  assert.equal(supplied.rec['actual-spend-basis'], 'estimate-only');
  // R1: a null basis is no basis - it is defaulted like an absent one, never stored or recorded as null
  const nullBasis = cycle('sb-3', { 'actual-spend-basis': null });
  assert.equal(nullBasis.stored.evidence['actual-spend-basis'], 'estimate-only');
  assert.equal(nullBasis.rec['actual-spend-basis'], 'estimate-only');
  const knownNull = cycle('sb-7', { 'actual-spend': 0.42, 'actual-spend-basis': null });
  assert.equal(Object.hasOwn(knownNull.stored.evidence, 'actual-spend-basis'), false);
  assert.equal(Object.hasOwn(knownNull.rec, 'actual-spend-basis'), false);
  // R1: upstream conform_spec.py refuses any other basis (sr-ci-item4 B), so the adapter refuses it (exit 2) and
  // stores and appends nothing
  for (const [i, bad] of ['lead estimate', 'metered', 42, true, {}].entries()) {
    const taskId = `sb-8${i}`;
    const d = decide(req({ taskId }), { policyPath: POLICY_PATH, traceDir: trace });
    dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const o = outcome({ 'task-id': taskId, outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint });
    o.evidence = { ...o.evidence, 'actual-spend-basis': bad };
    assert.throws(() => recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 2 && /invalid Outcome \(spec-v2 §10\.3\): evidence\.actual-spend-basis must be "estimate-only" when present \(Holdshort Item 4\)/.test(e.message), JSON.stringify(bad));
    const out = cli(['outcome', writeJson(o), '--trace', trace, '--now', NOW]);
    assert.equal(out.code, 2, `${JSON.stringify(bad)}: ${out.stdout}`);
    assert.match(out.stderr, /evidence\.actual-spend-basis must be "estimate-only" when present/);
    assert.equal(readLedger(trace).filter((r) => r['task-id'] === taskId && r.kind === 'outcome').length, 0);
    assert.equal(existsSync(join(trace, 'outcomes', `${taskId}-3.json`)), false);
  }
  // a known spend needs no marker
  const known = cycle('sb-4', { 'actual-spend': 0.42 });
  assert.deepEqual(known.stored, known.given);
  assert.equal(Object.hasOwn(known.stored.evidence, 'actual-spend-basis'), false);
  assert.equal(Object.hasOwn(known.rec, 'actual-spend-basis'), false);
  // the CLI stores the same marker
  const cliTrace = tmp();
  const cd = run(req({ taskId: 'sb-5' }), { traceDir: cliTrace });
  dispatch('sb-5', 'cc-opus-high', { projectStop: CLEAR, traceDir: cliTrace, policyPath: POLICY_PATH, now: NOW });
  const r = cli(['outcome', writeJson(outcome({ 'task-id': 'sb-5', outcome: 'accepted', 'original-brief-fingerprint': cd.briefFingerprint })), '--trace', cliTrace, '--now', NOW]);
  assert.equal(r.code, 0, r.stderr);
  assert.equal(JSON.parse(readFileSync(join(cliTrace, 'outcomes', 'sb-5-3.json'), 'utf8')).evidence['actual-spend-basis'], 'estimate-only');
  // a host whose accounting is not estimate-only does not claim the basis
  const metered = cycle('sb-6', {}, policyWith((p) => { p.accounting.mode = 'metered'; }), tmp());
  assert.equal(Object.hasOwn(metered.stored.evidence, 'actual-spend-basis'), false);
  assert.equal(Object.hasOwn(metered.rec, 'actual-spend-basis'), false);
  // R1: nor does it keep a null basis there
  const meteredNull = cycle('sb-9', { 'actual-spend-basis': null }, policyWith((p) => { p.accounting.mode = 'metered'; }), tmp());
  assert.equal(Object.hasOwn(meteredNull.stored.evidence, 'actual-spend-basis'), false);
  assert.equal(Object.hasOwn(meteredNull.rec, 'actual-spend-basis'), false);
});

// ---------------------------------------------------------------------------------------------
// host-policy-5 (unit sr-policy-5): difficulty tiers (Holdshort docs/proposals/difficulty-tiers.md, merged as PR
// #100) under the lead's decisions D1-D9 (briefs/policy5-builder.md); the host-policy-4 assertions above stay on the
// host-policy-4 fixture
// ---------------------------------------------------------------------------------------------
test('fixture: trace/policies/host-policy-4.json is the pre-revision policy, byte-identical to the policy the sr-policy-5 decision was bound to', () => {
  assert.ok(existsSync(HP4_POLICY_PATH), 'the host-policy-4 fixture exists');
  const bound = JSON.parse(readFileSync(join(goldenDir, 'sr-policy-5-1.json'), 'utf8')).bindings;
  assert.equal(bound['policy-revision'], 'host-policy-4');
  assert.equal(createHash('sha256').update(readFileSync(HP4_POLICY_PATH)).digest('hex'), bound['policy-sha256']);
  assert.equal(loadPolicy(HP4_POLICY_PATH)['policy-revision'], 'host-policy-4');
  assert.equal(JSON.parse(readFileSync(HP4_POLICY_PATH, 'utf8')).request, undefined, 'a policy, never a decision');
});

// an enforced or untiered derivative of the host-policy-4 fixture (feature-off, R1(a)), mutated; revision 5 itself is
// tested on the live policy below
const hp4PolicyWith = (mutate) => {
  const p = JSON.parse(readFileSync(HP4_OFF_PATH, 'utf8'));
  mutate(p);
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  return path;
};
const enforce = (p) => { p['difficulty-tiers'] = 'enforced'; };
const profileOf = (p, id) => p.profiles.find((x) => x.id === id);
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const exit2 = (fn, re) => assert.throws(fn, (e) => e instanceof RouterError && e.code === 2 && re.test(e.message), String(re));
const FIVE_FILES = ['src/a.ts', 'src/b.ts', 'src/c.ts', 'tests/a.test.ts', 'tests/b.test.ts'];

test('tiers D1/D2: "difficulty-tiers" is "enforced" or absent; tiered qualified-for and grade entries load under both, a malformed or doubled entry is refused (exit 2)', () => {
  assert.equal(loadPolicy(hp4PolicyWith(enforce))['difficulty-tiers'], 'enforced');
  for (const bad of ['on', 'Enforced', true, null, 1]) {
    exit2(() => loadPolicy(hp4PolicyWith((p) => { p['difficulty-tiers'] = bad; })), new RegExp(`^invalid policy: difficulty-tiers must be "enforced" when present \\(absent: untiered\\); got ${JSON.stringify(bad)}$`));
  }
  // the tiered forms, and a tiered grade entry, load under an enforced and an untiered policy alike (the form is checked)
  const tiered = (p) => {
    profileOf(p, 'cc-opus-high')['qualified-for'] = ['build-core@T3', 'build-ui@T3', 'build-tests@T2', 'review@T1', 'fix@T2', 'research-collect', 'pin-tests'];
    profileOf(p, 'cc-opus-high').evidence.push('calibration-4: fix@T3 PASS (n=1)', 'calibration-4: review@T2 PARTIAL (n=1)');
  };
  for (const mode of [enforce, () => {}]) {
    const pol = loadPolicy(hp4PolicyWith((p) => { mode(p); tiered(p); }));
    assert.deepEqual(profileOf(pol, 'cc-opus-high')['qualified-for'].slice(0, 2), ['build-core@T3', 'build-ui@T3']);
  }
  for (const mode of [enforce, () => {}]) {
    for (const entry of ['fix@T4', 'fix@t2', 'fix@', 'fix@T1@T2', 'fix T2']) {
      exit2(() => loadPolicy(hp4PolicyWith((p) => { mode(p); profileOf(p, 'cc-haiku-high')['qualified-for'] = [entry]; })),
        new RegExp(`^invalid policy: profile cc-haiku-high qualified-for entry '${esc(entry)}' is not '<category>' or '<category>@T1\\|T2\\|T3'$`));
    }
    exit2(() => loadPolicy(hp4PolicyWith((p) => { mode(p); profileOf(p, 'cc-haiku-high')['qualified-for'] = ['astrology@T2']; })),
      /^invalid policy: profile cc-haiku-high qualified-for names unknown category 'astrology'$/);
    for (const pair of [['fix', 'fix@T2'], ['fix@T1', 'fix@T3'], ['fix', 'fix']]) {
      exit2(() => loadPolicy(hp4PolicyWith((p) => { mode(p); profileOf(p, 'cc-haiku-high')['qualified-for'] = ['pin-tests', ...pair]; })),
        new RegExp(`^invalid policy: profile cc-haiku-high qualified-for names fix twice \\('${pair[0]}', '${pair[1]}'\\): one entry per category$`));
    }
    for (const entry of ['calibration-4: fix@T4 PASS (n=1)', 'calibration-4: fix@ PASS (n=1)', 'calibration-4: fix @T2 PASS (n=1)']) {
      exit2(() => loadPolicy(hp4PolicyWith((p) => { mode(p); profileOf(p, 'cc-haiku-high').evidence.push(entry); })),
        new RegExp(`^invalid policy: profile cc-haiku-high evidence '${esc(entry)}' is not 'calibration-<n>: <category> PASS\\|PARTIAL\\|FAIL \\(n=<k>\\)'`));
    }
    exit2(() => loadPolicy(hp4PolicyWith((p) => { mode(p); profileOf(p, 'cc-haiku-high').evidence.push('calibration-4: astrology@T3 PASS (n=1)'); })),
      /^invalid policy: profile cc-haiku-high evidence 'calibration-4: astrology@T3 PASS \(n=1\)' names unknown category 'astrology'$/);
  }
  // the CLI refuses such a policy before deciding anything
  const r = cli(['decide', writeJson(req({ taskId: 'tp-1' })), '--trace', tmp(), '--policy', hp4PolicyWith((p) => { p['difficulty-tiers'] = 'on'; })]);
  assert.equal(r.code, 2, r.stdout);
  assert.match(r.stderr, /difficulty-tiers must be "enforced" when present/);
});

test('tiers D3: difficultyTier is T1, T2 or T3 when present; the floor is mechanical (uncertainty, the edit set without the architecture map, docs-mechanical T1); undeclared reads T3 high-risk, T2 otherwise, raised to the floor', () => {
  const on = loadPolicy(hp4PolicyWith(enforce));
  const off = loadPolicy(HP4_OFF_PATH);
  for (const pol of [on, off]) {
    for (const bad of ['T4', 't1', 'T0', '', 1, null, ['T1']]) {
      exit2(() => computeDecision(reqFor(pol, 'fix', { difficultyTier: bad }), pol, []), new RegExp(`^${esc(`invalid request: difficultyTier must be "T1", "T2" or "T3" when present (got ${JSON.stringify(bad)})`)}$`));
    }
  }
  const tierOf = (category, over = {}) => requestTier(reqFor(on, category, over), on);
  // undeclared: the proposal's default, raised to the floor
  assert.deepEqual(tierOf('fix'), { tier: 'T3', declared: null, floor: 'T1', default: 'T3' });
  assert.deepEqual(tierOf('review'), { tier: 'T3', declared: null, floor: 'T1', default: 'T3' });
  assert.deepEqual(tierOf('build-core'), { tier: 'T3', declared: null, floor: 'T1', default: 'T3' });
  assert.deepEqual(tierOf('build-ui'), { tier: 'T2', declared: null, floor: 'T1', default: 'T2' });
  assert.deepEqual(tierOf('pin-tests'), { tier: 'T2', declared: null, floor: 'T1', default: 'T2' });
  assert.deepEqual(tierOf('docs-mechanical'), { tier: 'T2', declared: null, floor: 'T1', default: 'T2' });
  assert.deepEqual(tierOf('build-ui', { permittedEffects: FIVE_FILES }), { tier: 'T3', declared: null, floor: 'T3', default: 'T2' });
  assert.deepEqual(tierOf('build-ui', { permittedEffects: FIVE_FILES.slice(0, 3) }), { tier: 'T2', declared: null, floor: 'T2', default: 'T2' });
  assert.deepEqual(tierOf('pin-tests', { uncertainty: 'high' }), { tier: 'T3', declared: null, floor: 'T3', default: 'T2' });
  // docs-mechanical is always T1 at the floor, whatever the edit set or the uncertainty
  assert.deepEqual(tierOf('docs-mechanical', { permittedEffects: FIVE_FILES, uncertainty: 'high', difficultyTier: 'T1' }), { tier: 'T1', declared: 'T1', floor: 'T1', default: 'T2' });
  // declared at or above the floor: accepted as given
  assert.deepEqual(tierOf('fix', { difficultyTier: 'T1' }), { tier: 'T1', declared: 'T1', floor: 'T1', default: 'T3' });
  assert.deepEqual(tierOf('build-ui', { difficultyTier: 'T3' }), { tier: 'T3', declared: 'T3', floor: 'T1', default: 'T2' });
  assert.deepEqual(tierOf('docs-mechanical', { difficultyTier: 'T3' }), { tier: 'T3', declared: 'T3', floor: 'T1', default: 'T2' });
  // the architecture map is not in the edit set: four entries, one the map, is an edit set of three
  const withMap = [...FIVE_FILES.slice(0, 3), 'docs/ARCHITECTURE.md'];
  assert.deepEqual(tierOf('fix', { permittedEffects: withMap, difficultyTier: 'T2' }), { tier: 'T2', declared: 'T2', floor: 'T2', default: 'T3' });
  assert.deepEqual(tierOf('fix', { permittedEffects: FIVE_FILES.slice(0, 2), difficultyTier: 'T1' }).floor, 'T1');
  // declared below the floor: an invalid request naming both and the reason (exit 2), under the API and the CLI
  const below = [
    [{ permittedEffects: FIVE_FILES, difficultyTier: 'T1' }, 'difficultyTier T1 is below the floor T3 (edit set of 5 files, more than three)'],
    [{ permittedEffects: FIVE_FILES, difficultyTier: 'T2' }, 'difficultyTier T2 is below the floor T3 (edit set of 5 files, more than three)'],
    [{ permittedEffects: withMap, difficultyTier: 'T1' }, 'difficultyTier T1 is below the floor T2 (edit set of exactly three files)'],
    [{ uncertainty: 'high', difficultyTier: 'T2' }, 'difficultyTier T2 is below the floor T3 (uncertainty high)'],
    [{ uncertainty: 'high', permittedEffects: FIVE_FILES, difficultyTier: 'T1' }, 'difficultyTier T1 is below the floor T3 (uncertainty high; edit set of 5 files, more than three)']
  ];
  for (const [over, why] of below) {
    const tail = '; a declared tier above the floor is accepted as given, one below it never';
    exit2(() => computeDecision(reqFor(on, 'fix', over), on, []), new RegExp(`^invalid request: ${why.replace(/[()]/g, '\\$&')}${tail}$`));
    const trace = tmp();
    const r = cli(['decide', writeJson(reqFor(on, 'fix', { ...over, taskId: 'floor-1' })), '--trace', trace, '--policy', hp4PolicyWith(enforce)]);
    assert.equal(r.code, 2, r.stdout);
    assert.ok(r.stderr.includes(why), r.stderr);
    assert.equal(existsSync(join(trace, 'ledger.jsonl')), false, 'nothing appended');
    assert.equal(existsSync(join(trace, 'decisions')), false, 'no decision file');
  }
});

test('tiers D1/D3: an untiered policy behaves as today - a declared tier is checked for form only (no floor), adds the not-enforced Uncertainty clause and nothing else; a tiered entry qualifies for its category', () => {
  const off = loadPolicy(HP4_OFF_PATH);
  const base = computeDecision(reqFor(off, 'fix'), off, []);
  assert.equal(requestTier(reqFor(off, 'fix', { difficultyTier: 'T1' }), off).tier, null);
  assert.equal(base.uncertainty.includes(TIERS_OFF), false, 'no clause without a declared tier');
  assert.equal(TIERS_OFF, 'difficulty tiers: not enforced by this policy');
  // a tier below the floor is no error here: nothing is enforced
  const declared = computeDecision(reqFor(off, 'fix', { difficultyTier: 'T1', permittedEffects: FIVE_FILES }), off, []);
  const same = computeDecision(reqFor(off, 'fix', { permittedEffects: FIVE_FILES }), off, []);
  assert.deepEqual(declared.uncertainty, [...same.uncertainty, TIERS_OFF]);
  const strip = (d) => ({ ...d, uncertainty: null, text: d.text.replace(`; ${TIERS_OFF}`, '') });
  assert.deepEqual(strip(declared), strip(same), 'the rest of the decision is the undeclared one');
  // tiered entries under an untiered policy: the tier is ignored, the category qualifies (a tiered policy that loses its key)
  const tieredOff = loadPolicy(hp4PolicyWith((p) => {
    for (const pr of p.profiles) pr['qualified-for'] = pr['qualified-for'].map((c) => `${c}@T${1 + (pr.id.length % 3)}`);
  }));
  for (const category of ['fix', 'review', 'pin-tests', 'build-core']) {
    const a = computeDecision(reqFor(off, category), off, []);
    const b = computeDecision(reqFor(off, category), tieredOff, []);
    assert.deepEqual([b.route, b.profile, b['review-profile'], b['eligible-ordered']], [a.route, a.profile, a['review-profile'], a['eligible-ordered']], category);
  }
});

// an enforced derivative of the host-policy-4 fixture whose production-derived profiles hold tiered entries in the
// shape of revision 5's table (the live revision 5 is tested on its own below)
const TIERED_PATH = hp4PolicyWith((p) => {
  enforce(p);
  profileOf(p, 'cc-opus-high')['qualified-for'] = ['build-core@T3', 'build-ui@T3', 'build-tests@T3', 'review@T1', 'fix@T2', 'research-collect@T2', 'pin-tests'];
  profileOf(p, 'cc-fable-high')['qualified-for'] = ['review@T1', 'fix@T2', 'pin-tests'];
  const fx = profileOf(p, 'cc-fable-xhigh');
  fx['qualified-for'] = fx['qualified-for'].map((c) => `${c}@T3`);
});

test('tiers D4: Gate 2 passes a profile only at a tier >= the request\'s (tier k covers lower tiers), with the tier reason; the empty set stays blocked and the outside hint names who would pass', () => {
  const pol = loadPolicy(TIERED_PATH);
  const fix = (tier, over = {}) => computeDecision(reqFor(pol, 'fix', { ...(tier ? { difficultyTier: tier } : {}), ...over }), pol, []);
  const t1 = fix('T1');
  assert.deepEqual([t1.route, t1.profile, t1['review-profile']], ['delegate', 'cc-haiku-high', 'cc-sonnet-xhigh']);
  const t2 = fix('T2');
  assert.deepEqual([t2.route, t2.profile], ['delegate', 'cc-opus-high']);
  assert.deepEqual(t2['eligible-ordered'], ['cc-opus-high', 'cc-fable-high']);
  assert.equal(t2.candidates['cc-haiku-high'].reason, 'cc-haiku-high not qualified for fix@T2 (holds fix@T1)');
  assert.equal(t2.candidates['cc-haiku-medium'].reason, 'cc-haiku-medium not qualified for fix@T2 (holds fix@T1); context: 193000 tokens not below headroom-tested 183000 on cc-haiku-medium');
  assert.equal(t2.candidates['cc-fable-max'].reason, 'cc-fable-max not qualified for fix');
  for (const t3 of [fix('T3'), fix(null)]) {
    assert.equal(t3.route, 'blocked');
    assert.equal(t3.candidates['cc-opus-high'].reason, 'cc-opus-high not qualified for fix@T3 (holds fix@T2)');
    assert.equal(t3.candidates['cc-fable-high'].reason, 'cc-fable-high not qualified for fix@T3 (holds fix@T2)');
    assert.deepEqual([t3.candidates['cc-fable-xhigh']['first-failing-gate'], t3.candidates['cc-fable-xhigh'].reason], [5, 'direct unsuitable: 193000 tokens > direct-max-tokens 15000']);
  }
  // T3 covers T1 and T2: build-ui@T3 passes at every tier
  for (const tier of TIERS) assert.equal(computeDecision(reqFor(pol, 'build-ui', { difficultyTier: tier }), pol, []).profile, 'cc-opus-high', tier);
  // no eligible candidate at the tier: blocked (no new route, no recommend-escalation), and the existing hint names the
  // profile outside the candidates that would pass (proposal Item 3's "names it"); cc-sonnet-xhigh is among the
  // candidates as the required reviewer, which is drawn from them
  const outside = fix('T2', { candidates: ['cc-haiku-low', 'cc-haiku-high', 'cc-sonnet-xhigh'] });
  assert.equal(outside['review-profile'], 'cc-sonnet-xhigh');
  assert.equal(outside.route, 'blocked');
  assert.deepEqual(outside['eligible-outside-candidates'], ['cc-opus-high', 'cc-fable-high']);
  assert.ok(outside.uncertainty.some((u) => u.startsWith('not among candidates: cc-opus-high, cc-fable-high would pass all five gates')), outside.uncertainty.join('\n'));
  assert.equal(outside.candidates['cc-haiku-high'].reason, 'cc-haiku-high not qualified for fix@T2 (holds fix@T1)');
  // the same requests under the untiered fixture: Gate 2 per category, as before
  const off = loadPolicy(HP4_OFF_PATH);
  assert.equal(computeDecision(reqFor(off, 'fix', { difficultyTier: 'T3' }), off, []).profile, 'cc-haiku-high');
});

test('tiers D5: the required reviewer is walked at review@T1 whatever the unit\'s tier; a T3 unit is reviewed by a review@T1 profile', () => {
  const pol = loadPolicy(TIERED_PATH);
  const build = computeDecision(reqFor(pol, 'build-core'), pol, []);
  assert.deepEqual([build.route, build.profile, build['review-profile'], build['difficulty-tier']], ['delegate', 'cc-opus-high', 'cc-sonnet-xhigh', 'T3']);
  assert.equal(build['review-candidates']['cc-sonnet-xhigh'], null);
  assert.equal(build['review-candidates']['cc-haiku-high'], 'gate 2: cc-haiku-high not qualified for review');
  // on this policy every review entry is bare or @T1, so the walk at review@T1 is the untiered walk, profile for profile
  const off = loadPolicy(HP4_OFF_PATH);
  const untiered = computeDecision(reqFor(off, 'build-core'), off, []);
  assert.deepEqual(build['review-candidates'], untiered['review-candidates']);
});

test('tiers D6: under an enforced policy the DifficultyTier line follows Difficulty, and difficulty-tier is recorded on the decision, the Brief and the ledger decision record; the Brief round-trips through the pre-dispatch recheck', () => {
  const trace = tmp();
  const pol = loadPolicy(TIERED_PATH);
  const r = cli(['decide', writeJson(reqFor(pol, 'fix', { taskId: 'dt-1', difficultyTier: 'T2' })), '--trace', trace, '--policy', TIERED_PATH]);
  assert.equal(r.code, 0, r.stderr);
  assert.match(r.stdout, /^Difficulty: {8}high-or-ambiguous\nDifficultyTier: {4}T2\nRoute: {13}delegate\n/);
  const file = JSON.parse(readFileSync(join(trace, 'decisions', 'dt-1-1.json'), 'utf8'));
  assert.equal(file.decision['difficulty-tier'], 'T2');
  assert.equal(file.brief['difficulty-tier'], 'T2');
  assert.match(r.stdout, /\n {2}"difficulty-tier": "T2"\n/);
  const rec = ledgerLines(trace)[0];
  assert.deepEqual([rec.kind, rec['difficulty-tier'], rec['brief-fingerprint']], ['decision', 'T2', briefFingerprint(file.brief)]);
  // the recheck recomputes the Brief with the field: the decision dispatches as decided
  const disp = cli(['dispatch', 'dt-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--policy', TIERED_PATH]);
  assert.equal(disp.code, 0, disp.stderr);
  assert.match(disp.stdout, /dispatch as decided \(decision seq 1\)/);
  // a blocked decision carries the line and the fields too (no Brief)
  const blocked = decide(reqFor(pol, 'fix', { taskId: 'dt-2' }), { traceDir: trace, policyPath: TIERED_PATH });
  assert.equal(blocked.route, 'blocked');
  assert.match(blocked.text, /^Difficulty: {8}high-or-ambiguous\nDifficultyTier: {4}T3\nRoute: {13}blocked\n/);
  assert.deepEqual([blocked.decision['difficulty-tier'], blocked.record['difficulty-tier'], blocked.brief], ['T3', 'T3', null]);
  // untiered: no line, no field anywhere, a declared tier included
  const off = decide(reqFor(pol, 'fix', { taskId: 'dt-3', difficultyTier: 'T1' }), { traceDir: trace, policyPath: HP4_OFF_PATH });
  assert.equal(off.route, 'delegate');
  assert.doesNotMatch(off.text, /DifficultyTier/);
  assert.equal(JSON.stringify(off.decision).includes('difficulty-tier'), false);
  assert.equal('difficulty-tier' in off.brief, false);
  assert.equal('difficulty-tier' in off.record, false);
  // a decision made untiered does not dispatch under the enforced policy: the recomputed Brief gains the field (the
  // README's pending-decision note), even where the route is unchanged
  const stale = cli(['dispatch', 'dt-3', 'cc-haiku-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--policy', TIERED_PATH]);
  assert.equal(stale.code, 3, stale.stdout);
  assert.match(stale.stderr, /pre-dispatch recheck: the Brief changed since decision seq 1; decide again \(changed: difficulty-tier\)/);
  // and under the policy it was decided by, it dispatches
  assert.equal(cli(['dispatch', 'dt-3', 'cc-haiku-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--policy', HP4_OFF_PATH]).code, 0);
});

// D6: a decision taken under an untiered revision cannot be dispatched under the enforced one (its Brief changes), so
// the ledger must hold no pending decision when revision 5 lands: every task's latest decision is blocked or dispatched
test('tiers D6: the committed ledger at the base commit holds no undispatched decision (every task\'s latest decision is blocked or followed by a dispatch)', () => {
  const records = readLedger(frozenTrace(FREEZE_HP4));
  const tasks = [...new Set(records.map((r) => r['task-id']))];
  assert.equal(tasks.length, 16, 'the sixteen tasks of the base commit');
  for (const t of tasks) {
    const own = records.filter((r) => r['task-id'] === t);
    const last = own.filter((r) => r.kind === 'decision').pop();
    if (!last) continue;
    const blocked = /^route blocked/.test(last.detail);
    const dispatched = own.some((r) => r.kind === 'dispatch' && r.seq > last.seq);
    assert.ok(blocked || dispatched, `${t}: decision seq ${last.seq} (${last.detail}) is pending`);
  }
});

const proposalLine = (p) => `${p.kind === 'demote' ? `demote ${p.profile} from` : `qualify ${p.profile} for`} ${p.category}: ${p.reason}`;
// after every profile's qualified-at (the learning streams count outcomes from it) and before DEADLINE
const LATE = '2026-10-18T02:00:00Z';
// one decide - dispatch - outcome cycle on a policy, at a declared tier (or none); returns the decision
function tieredCycle(trace, policyPath, taskId, category, tier, profile, value, over = {}) {
  const pol = loadPolicy(policyPath);
  const d = decide(reqFor(pol, category, { taskId, now: LATE, ...(tier ? { difficultyTier: tier } : {}), ...over }), { traceDir: trace, policyPath });
  assert.equal(d.decision.profile, profile, `${taskId}: decided ${d.decision.profile}`);
  dispatch(taskId, profile, { projectStop: CLEAR, traceDir: trace, policyPath, now: LATE });
  recordOutcome(outcome({ 'task-id': taskId, outcome: value, 'owner-profile': profile, 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath, now: LATE });
  return d;
}

test('tiers D7: the learning loop keys its streams by (profile, category, tier): stats keys and proposals read <category>@T<k>; a decision without a tier counts at T1; untiered output is unchanged', () => {
  // two consecutive verification-failed fixes at T2 on cc-opus-high
  const trace = tmp();
  for (const id of ['f-1', 'f-2']) tieredCycle(trace, TIERED_PATH, id, 'fix', 'T2', 'cc-opus-high', 'verification-failed');
  const r = rate({ traceDir: trace, policyPath: TIERED_PATH, now: LATE });
  assert.deepEqual(r.proposals.map(proposalLine), ['demote cc-opus-high from fix@T2: 2 consecutive verification-failed (f-1, f-2)']);
  assert.match(r.text, /^PROPOSAL demote cc-opus-high from fix@T2: 2 consecutive verification-failed \(f-1, f-2\); not applied/m);
  assert.deepEqual(Object.keys(r.stats.stats['cc-opus-high']), ['fix@T2']);
  assert.equal(JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8')).stats['cc-opus-high']['fix@T2']['verification-failed'], 2);
  // the next decide names the pending proposal by its tier
  const next = decide(reqFor(loadPolicy(TIERED_PATH), 'fix', { taskId: 'f-3', difficultyTier: 'T2', now: LATE }), { traceDir: trace, policyPath: TIERED_PATH });
  assert.ok(next.decision.uncertainty.includes('pending proposal (not applied): demote cc-opus-high from fix@T2: 2 consecutive verification-failed (f-1, f-2)'), next.decision.uncertainty.join('\n'));
  // the same ledger read by the untiered fixture: no tier anywhere (its decisions carry one, the policy reads none)
  const off = rate({ traceDir: trace, policyPath: HP4_OFF_PATH, now: LATE });
  assert.deepEqual(off.proposals.map(proposalLine), ['demote cc-opus-high from fix: 2 consecutive verification-failed (f-1, f-2)']);
  assert.deepEqual(Object.keys(off.stats.stats['cc-opus-high']), ['fix']);
  assert.doesNotMatch(off.text, /@T/);
  // decisions taken untiered (no difficulty-tier) count at T1 under the enforced policy
  const old = tmp();
  for (const id of ['o-1', 'o-2']) tieredCycle(old, HP4_OFF_PATH, id, 'fix', null, 'cc-haiku-high', 'verification-failed');
  const read = rate({ traceDir: old, policyPath: TIERED_PATH, now: LATE });
  assert.deepEqual(read.proposals.map(proposalLine), ['demote cc-haiku-high from fix@T1: 2 consecutive verification-failed (o-1, o-2)']);
  // a failure at a tier the profile does not hold proposes nothing (it was not qualified there); two at a tier it holds
  // through a higher entry (cc-opus-high holds fix@T2, so fix@T1) demote that tier
  const low = tmp();
  for (const id of ['l-1', 'l-2']) tieredCycle(low, TIERED_PATH, id, 'fix', 'T1', 'cc-opus-high', 'verification-failed', { candidates: ['cc-opus-high', 'cc-sonnet-xhigh'] });
  assert.deepEqual(rate({ traceDir: low, policyPath: TIERED_PATH, now: LATE }).proposals.map(proposalLine), ['demote cc-opus-high from fix@T1: 2 consecutive verification-failed (l-1, l-2)']);
});

test('tiers D7: an outcome counts at the tier of the decision its dispatch was made under, not the task\'s latest one; three accepted outcomes at a tier the profile does not hold propose qualify for <category>@T<k>', () => {
  const trace = tmp();
  const pol = loadPolicy(TIERED_PATH);
  // g-1: a T1 fix fails on cc-haiku-high; the lead raises the tier and the fresh decision routes to cc-opus-high
  tieredCycle(trace, TIERED_PATH, 'g-1', 'fix', 'T1', 'cc-haiku-high', 'verification-failed');
  const failed = outcome({ 'task-id': 'g-1', outcome: 'verification-failed', 'owner-profile': 'cc-haiku-high', 'original-brief-fingerprint': readLedger(trace)[0]['brief-fingerprint'] });
  const raised = decide(reqFor(pol, 'fix', { taskId: 'g-1', difficultyTier: 'T2', previousResult: failed, now: LATE }), { traceDir: trace, policyPath: TIERED_PATH });
  assert.deepEqual([raised.decision.profile, raised.decision['difficulty-tier'], raised.record.seq], ['cc-opus-high', 'T2', 4]);
  dispatch('g-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: TIERED_PATH, now: LATE });
  recordOutcome(outcome({ 'task-id': 'g-1', outcome: 'accepted', 'owner-profile': 'cc-opus-high', 'original-brief-fingerprint': raised.briefFingerprint }), { traceDir: trace, policyPath: TIERED_PATH, now: LATE });
  tieredCycle(trace, TIERED_PATH, 'g-2', 'fix', 'T1', 'cc-haiku-high', 'verification-failed');
  const r = rate({ traceDir: trace, policyPath: TIERED_PATH, now: LATE });
  assert.deepEqual(r.proposals.map(proposalLine), ['demote cc-haiku-high from fix@T1: 2 consecutive verification-failed (g-1, g-2)']);
  assert.deepEqual([r.stats.stats['cc-haiku-high']['fix@T1']['verification-failed'], r.stats.stats['cc-opus-high']['fix@T2'].accepted], [2, 1]);
  assert.equal(r.stats.stats['cc-haiku-high']['fix@T2'], undefined, 'g-1\'s first outcome is not counted at the task\'s later tier');
  // three accepted outcomes at T2 on cc-haiku-high (holds fix@T1), recorded by hand as host deviations (dispatch refuses
  // a deviation that fails Gate 2, F3): qualify for fix@T2, the tier they were decided at
  const q = tmp();
  for (const id of ['q-1', 'q-2', 'q-3']) {
    const d = decide(reqFor(pol, 'fix', { taskId: id, difficultyTier: 'T2', now: LATE }), { traceDir: q, policyPath: TIERED_PATH });
    const h = profileOf(pol, 'cc-haiku-high');
    appendFileSync(join(q, 'ledger.jsonl'), `${JSON.stringify({ 'task-id': id, seq: 2, kind: 'dispatch', ts: LATE, profile: `(${h.id}, ${pol.harness.id}, anthropic, ${h.model}, ${h.effort}, ${h.config})`, counters: { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: d.decision.deadline, 'brief-fingerprint': null, detail: 'host deviation: qualification run recorded by hand', 'outcome-ref': null, deviation: true, 'decision-seq': 1 })}\n`);
    recordOutcome(outcome({ 'task-id': id, outcome: 'accepted', 'owner-profile': 'cc-haiku-high', 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: q, policyPath: TIERED_PATH, now: LATE });
  }
  assert.deepEqual(rate({ traceDir: q, policyPath: TIERED_PATH, now: LATE }).proposals.map(proposalLine), ['qualify cc-haiku-high for fix@T2: 3 accepted while unqualified (host deviations: q-1, q-2, q-3)']);
  // a decision file whose difficulty-tier is not a tier is refused (exit 4), never read as T1
  const bad = tmp();
  cpSync(q, bad, { recursive: true });
  const f = join(bad, 'decisions', 'q-1-1.json');
  const j = JSON.parse(readFileSync(f, 'utf8'));
  j.decision['difficulty-tier'] = 'T9';
  writeFileSync(f, JSON.stringify(j));
  assert.throws(() => rate({ traceDir: bad, policyPath: TIERED_PATH, now: LATE }), (e) => e instanceof RouterError && e.code === 4 && /decision file q-1-1\.json: difficulty-tier "T9" is not T1, T2 or T3/.test(e.message));
});

test('tiers D8: rate prints a CALIBRATION line per (category, tier) for an observation task carrying tier T2 or T3; absent or T1 prints as today; any other tier is exit 4', () => {
  const o = CAL3['haiku-high'];
  const run4 = { 'haiku-high': { profile: 'haiku-high', fix: { ...o.fix, tier: 'T3' }, pin: { ...o.pin, tier: 'T1' }, usage: o.usage } };
  const base = rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3]), policyPath: TIERED_PATH, now: NOW }).text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  assert.ok(base.every((l) => !/@T/.test(l)), 'runs 1-3 print no tier');
  const r = rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3, run4]), policyPath: TIERED_PATH, now: NOW });
  const lines = r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  const all = '(calibration-1, calibration-2, calibration-3)';
  assert.ok(lines.includes(`CALIBRATION cc-haiku-high fix: 3 pass, 0 partial, 0 fail ${all}`), lines.join('\n'));
  assert.ok(lines.includes('CALIBRATION cc-haiku-high fix@T3: 1 pass, 0 partial, 0 fail (calibration-4)'), lines.join('\n'));
  assert.ok(lines.includes('CALIBRATION cc-haiku-high pin-tests: 4 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3, calibration-4)'), lines.join('\n'));
  // the tiered line follows its category's untiered one; every other line is the three runs' own
  const i = lines.indexOf(`CALIBRATION cc-haiku-high fix: 3 pass, 0 partial, 0 fail ${all}`);
  assert.equal(lines[i + 1], 'CALIBRATION cc-haiku-high fix@T3: 1 pass, 0 partial, 0 fail (calibration-4)');
  assert.deepEqual(lines.filter((l) => !l.startsWith('CALIBRATION cc-haiku-high ')), base.filter((l) => !l.startsWith('CALIBRATION cc-haiku-high ')));
  assert.deepEqual(r.stats.calibration.profiles['cc-haiku-high']['fix@T3'], { pass: 1, partial: 0, fail: 0, ungraded: 0 });
  assert.deepEqual(r.proposals, [], 'calibration counts never propose');
  // the same under the untiered fixture: D8 reads the observation, not the policy
  const off = rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3, run4]), policyPath: HP4_OFF_PATH, now: NOW });
  assert.deepEqual(off.text.split('\n').filter((l) => l.startsWith('CALIBRATION ')), lines);
  for (const bad of ['T4', 't3', 3, null]) {
    const trace = calibrationTrace([{ 'haiku-high': { ...run4['haiku-high'], fix: { ...o.fix, tier: bad } } }]);
    assert.throws(() => rate({ traceDir: trace, policyPath: TIERED_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message.includes(`calibration-1/observations.json: observation "haiku-high" fix tier ${JSON.stringify(bad)} is not T1, T2 or T3; refusing to rate`), JSON.stringify(bad));
    assert.equal(existsSync(join(trace, 'qualification-stats.json')), false);
  }
});

// sr-policy-5 fix round 1, F2: rate splits a tiered calibration observation under any policy (the D8 test pins the
// behaviour on the untiered fixture); the README says so where it claims untiered behaves as before, and in D8
test('README (F2): the observation-tier split of rate applies under any policy, untiered included - said in the tiers opening, the learning-loop paragraph and the D8 bullet', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const flat = (a, b) => { const i = readme.indexOf(a); assert.ok(i >= 0, a); return readme.slice(i, readme.indexOf(b, i + 1)).replace(/\s+/g, ' '); };
  assert.ok(flat('## Difficulty tiers (host-policy-5)', '**The tier scale**').includes('Gate 2 per category. One exception: `rate` splits a calibration observation that carries a tier under any policy (D8, below).'), 'the tiers opening');
  assert.ok(flat('**The learning loop and `rate`** (D7, D8).', '**The lead\'s declaration rubric.**').includes('The split applies under any policy, tiered or not: an observation\'s tier is a fact of the cell, not of the policy, so under an untiered policy a tiered observation also prints `<category>@T<k>` and is not counted in the bare line.'), 'the learning-loop paragraph');
  assert.ok(flat('- **D8.**', '- **D9.**').includes('The split applies under any policy, untiered included (D8 is unconditional; D1\'s "exactly as before" holds for every committed observation, none of which carries a tier).'), 'the D8 bullet');
});

// the lead's re-declaration table (briefs/policy5-builder.md): per profile, the tier each production-derived entry is
// re-declared at, and the evidence lines it gains (in addition to the lines it carries); every entry not named stays bare
const HD = 'host-declared (lead), not independent';
const FX_LINE = (c) => `${c}@T3: the lead-direct profile integrates every unit of every tier and fixes inline (U1-R11 d4c4bdb, U2-R15 d37652e); ${HD}; eligible only below direct-max-tokens`;
const FX_CATS = ['build-core', 'build-ui', 'build-tests', 'review', 'fix', 'docs-mechanical', 'research-collect', 'pin-tests'];
const HP5_TABLE = {
  'cc-opus-high': {
    tiers: { 'build-core': 'T3', 'build-ui': 'T3', 'build-tests': 'T3', review: 'T1', fix: 'T2', 'research-collect': 'T2' },
    lines: [
      `build-core@T3: pre-adapter units U1-U5 of github-sign-in (28 builds, RUN.md), multi-file units with new harnesses, would be T3 by the table; ${HD}`,
      'build-ui@T3: accepted outcomes sr-policy-2 seq 3, sr-policy-3 seq 5, sr-policy-4 seq 4 (five files), sr-ci-item4 seq 3 (nine files), would be T3 by the table',
      `build-tests@T3: pre-adapter test units of U1-U5 (RUN.md), new harnesses (fakes, recorders), would be T3 by the table; ${HD}`,
      'review@T1: accepted outcomes sr-host-review seq 3, sr-host-rereview1 seq 3, sr-host-rereview2 seq 3 (one module against gates.md with the shipped tests), would be T1 by the table; calibration-1..3 review PASS',
      'fix@T2: accepted outcomes sr-host-fix1 seq 4, sr-host-fix2 seq 4 (three files, one module, cause named by the findings, existing harness), would be T2 by the table; two passes at T2 (rule 2.3)',
      `research-collect@T2: 26 research runs this session (RUN.md), 20-page budgets with enumerated unknowns, would be T2 by the table (budget over ten pages); ${HD}`
    ]
  },
  'cc-fable-high': {
    tiers: { fix: 'T2', review: 'T1' },
    lines: [
      `fix@T2: U5 fix rounds 3 and 4 (wf_1fcbe585-d1e, wf_7f80ebc5-5a8; src/main/github-signin.ts, its tests and fixtures: three files, cause named by the findings), would be T2 by the table; ${HD}`,
      'review@T1: U5 review and re-review rounds (wf_1fcbe585-d1e) and accepted outcome gsi-u5-rereview4 seq 3 (one module with the shipped tests), would be T1 by the table; calibration-1..3 review PASS'
    ]
  },
  'cc-fable-xhigh': { tiers: Object.fromEntries(FX_CATS.map((c) => [c, 'T3'])), lines: FX_CATS.map(FX_LINE) }
};
const HAIKU_HIGH_LINE = 'fix-x2-1 seq 3 accepted (five files, src/main and tests), would be T3 by the table: one pass at T3, not a qualification (rule 2.3)';

test('host-policy-5 (fixture): the lead\'s table applied - "difficulty-tiers": "enforced", the production-derived entries re-declared at their units\' tier with the evidence lines, calibration-derived entries bare; nothing else changes', () => {
  const raw = JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8'));
  const hp4 = JSON.parse(readFileSync(HP4_POLICY_PATH, 'utf8'));
  const live = loadPolicy(HP5_POLICY_PATH);
  assert.equal(live['policy-revision'], 'host-policy-5');
  assert.equal(live['difficulty-tiers'], 'enforced');
  // the key sits after the revision; headroom, categories, economics, prices, usage windows, harness, authorization,
  // isolation, accounting, opt-ins: untouched
  const keys = Object.keys(hp4);
  keys.splice(keys.indexOf('policy-revision') + 1, 0, 'difficulty-tiers');
  assert.deepEqual(Object.keys(raw), keys);
  const rest = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['policy-revision', 'difficulty-tiers', 'profiles'].includes(k)));
  assert.deepEqual(rest(raw), rest(hp4), 'only the revision, the key and the profiles change');
  assert.deepEqual(raw.profiles.map((p) => p.id), hp4.profiles.map((p) => p.id), 'the fifteen profiles of host-policy-4, in order');
  const fixed = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['qualified-for', 'qualified-at', 'evidence'].includes(k)));
  // the one headroom change of this revision: rate's proposal on the accepted sr-policy-5 outcome (1029194 tokens, the
  // unit that built this revision), ratified by the lead at integration under the never-lowered rule; its line closes
  // the profile's evidence
  const RATIFIED = { 'cc-opus-high': { from: 848000, to: 1030000, line: /^sr-policy-5 outcome accepted .*: 1029194 tokens completed \(trace\/outcomes\/sr-policy-5-3\.json\); rate proposed headroom-tested 848000 -> 1030000, ratified by the lead at integration/ } };
  for (const after of raw.profiles) {
    const before = hp4.profiles.find((p) => p.id === after.id);
    const rat = RATIFIED[after.id];
    assert.deepEqual(fixed(after), { ...fixed(before), ...(rat ? { 'headroom-tested': rat.to } : {}) }, `${after.id}: model, effort, config, tools, vision, context, headroom (but the ratified raise), expires, reviewer unchanged`);
    if (rat) {
      assert.equal(before['headroom-tested'], rat.from, `${after.id} headroom before the raise`);
      assert.match(after.evidence.at(-1), rat.line, `${after.id}: the ratification line closes its evidence`);
    }
    const evidence = rat ? after.evidence.slice(0, -1) : after.evidence;
    const want = HP5_TABLE[after.id];
    if (want) {
      assert.deepEqual(after['qualified-for'], before['qualified-for'].map((c) => (want.tiers[c] ? `${c}@${want.tiers[c]}` : c)), `${after.id} qualified-for`);
      for (const c of Object.keys(want.tiers)) assert.ok(before['qualified-for'].includes(c), `${after.id} held ${c} in host-policy-4`);
      assert.deepEqual(evidence, [...before.evidence, ...want.lines], `${after.id} evidence`);
      assert.equal(after['qualified-at'], '2026-10-18', `${after.id} re-declared`);
      assert.equal(after.reviewer, HD, `${after.id} keeps its reviewer line`);
    } else {
      // calibration-derived: bare, read @T1; cc-haiku-high gains the one line of the table and nothing else
      assert.deepEqual(after['qualified-for'], before['qualified-for'], `${after.id} qualified-for`);
      assert.ok(after['qualified-for'].every((c) => !c.includes('@')), `${after.id}: bare entries`);
      assert.equal(after['qualified-at'], before['qualified-at'], after.id);
      assert.deepEqual(evidence, [...before.evidence, ...(after.id === 'cc-haiku-high' ? [HAIKU_HIGH_LINE] : [])], `${after.id} evidence`);
    }
  }
  // pin-tests stays bare on the re-declared profiles that hold it from calibration
  for (const id of ['cc-opus-high', 'cc-fable-high']) assert.ok(raw.profiles.find((p) => p.id === id)['qualified-for'].includes('pin-tests'), id);
  // every production evidence line names the table's tier wording, except the lead-direct profile's (the table gives it whole)
  for (const [id, { lines }] of Object.entries(HP5_TABLE)) {
    for (const l of lines) assert.ok(id === 'cc-fable-xhigh' || /would be T[123] by the table/.test(l), l);
  }
  assert.match(HAIKU_HIGH_LINE, /would be T3 by the table: one pass at T3, not a qualification/);
  // a tiered entry exists only where the table puts one
  const tiered = raw.profiles.flatMap((p) => p['qualified-for'].filter((c) => c.includes('@')).map((c) => `${p.id} ${c}`));
  assert.deepEqual(tiered.sort(), Object.entries(HP5_TABLE).flatMap(([id, { tiers }]) => Object.entries(tiers).map(([c, t]) => `${id} ${c}@${t}`)).sort());
});

const hp5Req = (category, over = {}) => reqFor(loadPolicy(HP5_OFF_PATH), category, over);
const FIX_HOLDERS_T1 = ['cc-fable-medium', 'cc-opus-xhigh', 'cc-opus-medium', 'cc-sonnet-high', 'cc-sonnet-medium', 'cc-sonnet-low', 'cc-haiku-high', 'cc-haiku-medium'];
test('host-policy-5 routing (fixture, deliverable D): fix@T1 -> cc-haiku-high, fix@T2 -> cc-opus-high, undeclared fix (T3) and review (T3) blocked at Gate 2 by tier, review@T1 -> cc-sonnet-xhigh, undeclared build-ui (T2) -> cc-opus-high, docs-mechanical@T3 blocked', () => {
  const live = loadPolicy(HP5_OFF_PATH);
  const decideLive = (category, over) => computeDecision(hp5Req(category, over), live, []);
  // fix 193000 at T1: unchanged from host-policy-4 - cc-haiku-high, with cc-sonnet-xhigh the reviewer (walked at review@T1)
  const t1 = decideLive('fix', { difficultyTier: 'T1' });
  assert.deepEqual([t1.route, t1.profile, t1['review-profile'], t1['difficulty-tier'], t1['all-in-bound-usd']], ['delegate', 'cc-haiku-high', 'cc-sonnet-xhigh', 'T1', 3.1865]);
  assert.deepEqual(t1['eligible-ordered'], ['cc-haiku-high', 'cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high']);
  // fix at T2: the fix@T2 holders only, cc-opus-high the cheaper
  const t2 = decideLive('fix', { difficultyTier: 'T2' });
  assert.deepEqual([t2.route, t2.profile, t2['review-profile'], t2['all-in-bound-usd'], t2['eligible-ordered']], ['delegate', 'cc-opus-high', 'cc-sonnet-xhigh', 6.95, ['cc-opus-high', 'cc-fable-high']]);
  assert.equal(t2.candidates['cc-haiku-high'].reason, 'cc-haiku-high not qualified for fix@T2 (holds fix@T1)');
  assert.equal(t2.candidates['cc-opus-xhigh'].reason, 'cc-opus-xhigh not qualified for fix@T2 (holds fix@T1)');
  // undeclared fix reads T3 (high-risk): blocked; every delegate fails Gate 2 with the tier reason (or holds no fix), the
  // lead-direct profile (fix@T3) passes Gate 2 and fails Gate 5 on direct-max-tokens
  const t3 = decideLive('fix');
  assert.deepEqual([t3.route, t3['difficulty-tier'], t3['eligible-outside-candidates']], ['blocked', 'T3', []]);
  for (const [id, c] of Object.entries(t3.candidates)) {
    if (id === 'cc-fable-xhigh') { assert.deepEqual([c['first-failing-gate'], c.reason], [5, 'direct unsuitable: 193000 tokens > direct-max-tokens 15000']); continue; }
    assert.equal(c['first-failing-gate'], 2, id);
    const held = ['cc-opus-high', 'cc-fable-high'].includes(id) ? 'T2' : FIX_HOLDERS_T1.includes(id) ? 'T1' : null;
    assert.ok(c.reason.startsWith(held ? `${id} not qualified for fix@T3 (holds fix@${held})` : `${id} not qualified for fix`), `${id}: ${c.reason}`);
  }
  // five files declared T1: below the floor (T3), an invalid request
  exit2(() => decideLive('fix', { permittedEffects: FIVE_FILES, difficultyTier: 'T1' }), /^invalid request: difficultyTier T1 is below the floor T3 \(edit set of 5 files, more than three\)/);
  // review 209000 at T1: cc-sonnet-xhigh, as under host-policy-4; undeclared review reads T3: blocked
  const r1 = decideLive('review', { difficultyTier: 'T1' });
  assert.deepEqual([r1.route, r1.profile, r1['all-in-bound-usd']], ['delegate', 'cc-sonnet-xhigh', 3.09]);
  const r3 = decideLive('review');
  assert.deepEqual([r3.route, r3['difficulty-tier']], ['blocked', 'T3']);
  assert.equal(r3.candidates['cc-sonnet-xhigh'].reason, 'cc-sonnet-xhigh not qualified for review@T3 (holds review@T1)');
  assert.equal(r3.candidates['cc-opus-high'].reason, 'cc-opus-high not qualified for review@T3 (holds review@T1)');
  assert.equal(r3.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: 209000 tokens > direct-max-tokens 15000');
  // build-ui 250000 undeclared reads T2 (normal risk): cc-opus-high holds build-ui@T3; the reviewer at review@T1
  const ui = decideLive('build-ui', { estimatedTokens: 250000 });
  assert.deepEqual([ui.route, ui.profile, ui['difficulty-tier'], ui['review-profile'], ui['all-in-bound-usd'], ui['eligible-ordered']], ['delegate', 'cc-opus-high', 'T2', 'cc-sonnet-xhigh', 8.09, ['cc-opus-high']]);
  // docs-mechanical declared T3 (above its T1 floor): accepted as declared; the only docs-mechanical@T3 holder is the
  // lead-direct profile, which takes it only below direct-max-tokens: blocked at the median, direct at 15000
  const dm = decideLive('docs-mechanical', { difficultyTier: 'T3' });
  assert.deepEqual([dm.route, dm['difficulty-tier']], ['blocked', 'T3']);
  assert.equal(dm.candidates['cc-haiku-low'].reason, 'cc-haiku-low not qualified for docs-mechanical@T3 (holds docs-mechanical@T1)');
  assert.equal(dm.candidates['cc-fable-xhigh'].reason, 'direct unsuitable: 92000 tokens > direct-max-tokens 15000');
  const small = decideLive('docs-mechanical', { difficultyTier: 'T3', estimatedTokens: 15000 });
  assert.deepEqual([small.route, small.profile], ['direct', 'cc-fable-xhigh']);
  // the D3 default on the categories whose holders are all bare: undeclared pin-tests and docs-mechanical read T2 and
  // are blocked; declared T1 they route as under host-policy-4
  for (const category of ['pin-tests', 'docs-mechanical']) {
    assert.deepEqual([decideLive(category).route, decideLive(category)['difficulty-tier']], ['blocked', 'T2'], category);
    assert.deepEqual([decideLive(category, { difficultyTier: 'T1' }).route, decideLive(category, { difficultyTier: 'T1' }).profile], ['delegate', 'cc-haiku-low'], category);
  }
  // the CLI on the fixture agrees, and records the revision and the tier
  for (const [category, over, profile, tier] of [['fix', { difficultyTier: 'T1' }, 'cc-haiku-high', 'T1'], ['fix', { difficultyTier: 'T2' }, 'cc-opus-high', 'T2'], ['review', { difficultyTier: 'T1' }, 'cc-sonnet-xhigh', 'T1'], ['build-ui', { estimatedTokens: 250000 }, 'cc-opus-high', 'T2']]) {
    const decided = cliDecide(hp5Req(category, { taskId: `hp5-${category}`, ...over }), HP5_OFF_PATH);
    assert.deepEqual([decided.bindings['policy-revision'], decided.decision.route, decided.decision.profile, decided.decision['difficulty-tier'], decided.brief['difficulty-tier']], ['host-policy-5', 'delegate', profile, tier, tier], category);
  }
});

test('host-policy-5 (fixture): a decision made under revision 5 dispatches - the fixture with a fresh synthetic reading, the recheck accepting the Brief with difficulty-tier; the decision record carries the tier', () => {
  const trace = tmp();
  const at = '2026-10-18T19:00:00Z';
  const r = usageCli(trace, rateLimitInfo(at, { five: 0.2, seven: 0.05 }), at, HP5_POLICY_PATH);
  assert.equal(r.code, 0, r.stderr);
  const request = reqFor(JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8')), 'build-ui', { taskId: 'hp5-rt', estimatedTokens: 250000, now: at, deadline: '2026-10-19T03:00:00Z' });
  const d = decide(request, { traceDir: trace, policyPath: HP5_POLICY_PATH });
  assert.deepEqual([d.route, d.decision.profile, d.brief['difficulty-tier'], d.record['difficulty-tier'], d.record['usage-tokens']], ['delegate', 'cc-opus-high', 'T2', 'T2', 479000]);
  assert.match(d.text, /\nDifficultyTier: {4}T2\n/);
  const disp = cli(['dispatch', 'hp5-rt', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', '2026-10-18T19:05:00Z', '--policy', HP5_POLICY_PATH]);
  assert.equal(disp.code, 0, disp.stderr);
  assert.equal(ledgerLines(trace).pop()['brief-fingerprint'], d.briefFingerprint);
});

test('rate (host-policy-5 fixture): CALIBRATION lines for runs 1-3 carry no tier; a fix observation with tier T3 prints fix@T3; two consecutive verification-failed fixes at T2 propose demote cc-opus-high from fix@T2', () => {
  const lines = (r) => r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));
  const committed = rate({ traceDir: frozenTrace(FREEZE_HP4), policyPath: HP5_OFF_PATH, now: NOW });
  // runs 1-3 carry no tier; run 4's stage 4a re-run (calibration-4) is tiered fix@T3 by its protocol
  const untiered = lines(committed).filter((l) => !l.endsWith('(calibration-4)'));
  assert.ok(untiered.length > 0 && untiered.every((l) => !/@T/.test(l)), untiered.join('\n'));
  assert.ok(lines(committed).filter((l) => l.endsWith('(calibration-4)')).every((l) => / fix@T3: /.test(l)));
  assert.deepEqual(lines(committed), lines(rate({ traceDir: frozenTrace(FREEZE_HP4), policyPath: HP4_OFF_PATH, now: NOW })), 'the same lines as under host-policy-4');
  const o = CAL3['opus-high'];
  const run4 = { 'opus-high': { profile: 'opus-high', fix: { ...o.fix, tier: 'T3' }, usage: o.usage } };
  const tiered = lines(rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3, run4]), policyPath: HP5_OFF_PATH, now: NOW }));
  assert.ok(tiered.includes('CALIBRATION cc-opus-high fix@T3: 1 pass, 0 partial, 0 fail (calibration-4)'), tiered.join('\n'));
  const trace = tmp();
  for (const id of ['d-1', 'd-2']) tieredCycle(trace, HP5_OFF_PATH, id, 'fix', 'T2', 'cc-opus-high', 'verification-failed');
  const r = cli(['rate', '--trace', trace, '--now', LATE, '--policy', HP5_OFF_PATH]);
  assert.equal(r.code, 0, r.stderr);
  assert.ok(r.stdout.split('\n').includes('PROPOSAL demote cc-opus-high from fix@T2: 2 consecutive verification-failed (d-1, d-2); not applied — the lead ratifies by editing host-policy.json'), r.stdout);
  assert.equal(JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8')).stats['cc-opus-high']['fix@T2']['verification-failed'], 2);
});

// deliverable E of sr-policy-5: the README's host-policy-5 qualification table is that policy verbatim (P2-2), tiered
// entries included; pinned to the host-policy-5 fixture by sr-policy-6
test('README: the host-policy-5 qualification table matches the host-policy-5 fixture row for row (15 rows), the tiered qualified-for entries in policy order, the three runs\' grades', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const hp5 = JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8'));
  const start = readme.indexOf('### The table (host-policy-5');
  assert.ok(start >= 0, 'the README carries the host-policy-5 table');
  const section = readme.slice(start, readme.indexOf('\n#', start + 1));
  const rows = section.split('\n').filter((l) => /^\| `cc-/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  assert.equal(rows.length, 15);
  assert.deepEqual(rows.map((r) => r[0]), hp5.profiles.map((p) => `\`${p.id}\``), 'one row per profile, in policy order');
  for (const p of hp5.profiles) {
    const [, , qual, headroom, run1, run2, run3] = rows.find((r) => r[0] === `\`${p.id}\``);
    assert.equal(qual, p['qualified-for'].join(', ') || 'none', `${p.id} qualified-for`);
    assert.equal(headroom, `${p['headroom-tested'] / 1000}k`, `${p.id} headroom-tested`);
    const grade = (run, cat) => (p.evidence.find((e) => e.startsWith(`calibration-${run}: ${cat} `)) ?? '').split(' ')[2] ?? '-';
    for (const [run, cell] of [[1, run1], [2, run2], [3, run3]]) {
      assert.equal(cell, ['pin-tests', 'fix', 'review'].map((cat) => grade(run, cat) || '-').join(' / '), `${p.id} calibration-${run} grades`);
    }
  }
});

// deliverable E: the tiers section quotes the proposal's predicate table, states the floor, D5 and D6's pending note,
// carries the re-declaration table and the rubric, and quotes decide's own output for the deliverable-D requests
test('README: Difficulty tiers (host-policy-5 fixture) - the predicate table, the floor, D5, the pending-decision note, the re-declaration table, the rubric, and the routing consequence as decide prints it; rule 5, D1-D9 and friction item 21', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('## Difficulty tiers (host-policy-5)');
  assert.ok(start >= 0, 'the README carries the tiers section');
  const section = readme.slice(start, readme.indexOf('\n## ', start + 1));
  const flat = section.replace(/\s+/g, ' ');
  for (const row of [
    '| `fix`, `build-core`, `build-ui`, `build-tests` | the edit set (`permitted-effects` minus the architecture map) is at most two files in one module; the cause, or the rule, is named in the request; the acceptance checks run on an existing harness | the edit set spans more than three files or more than one seam; the cause is unknown; the acceptance checks need a new harness; the edit set includes the code that handles credentials, persistence, concurrency or an external service (the data class alone does not trigger it); `uncertainty` is `high` |',
    '| `pin-tests` | one rule, one existing harness, one test file | the rule spans two modules, or the harness does not exist (a fake, a recorder, a process boundary) |',
    '| `review` | one module against its own specification section, with the shipped tests as the harness for reproductions | two or more modules and their seam, where a finding can exist only in the interaction; or no shipped harness for reproductions; or the specification is incomplete and the review must say what it would have to say |',
    '| `research-collect` | the unknowns are enumerated and each names its owning page; the budget is under ten pages | an unknown with no known owning page; a contradiction between primary sources to resolve; a budget over thirty pages |',
    '| `docs-mechanical` | always T1 | never |'
  ]) assert.ok(section.includes(`\n${row}\n`), `README lacks the predicate row\n${row}`);
  for (const sentence of [
    'The floor: `T3` when `uncertainty` is `"high"` or the edit set has more than three entries; `T2` when it has exactly three; `T1` otherwise; `docs-mechanical` is always `T1`.',
    'The edit set is `permittedEffects` without the entries ending in `ARCHITECTURE.md`.',
    'Under an enforced policy that walk requires `review@T1`, whatever the unit\'s tier: the review of a unit is its own request when the lead dispatches it, with its own declared tier.',
    'A decision taken under an untiered revision cannot be dispatched under an enforced one:',
    '`dispatch` refuses with `the Brief changed since decision seq N; decide again (changed: difficulty-tier)`'
  ]) assert.ok(flat.includes(sentence), `README lacks: ${sentence}`);
  // the re-declaration table: every evidence line the policy gained, verbatim
  for (const line of [...Object.values(HP5_TABLE).flatMap((t) => t.lines), HAIKU_HIGH_LINE]) {
    if (/^[a-z-]+@T3: the lead-direct profile/.test(line)) continue;   // the eight cc-fable-xhigh lines are one row
    assert.ok(flat.includes(line), `README lacks the evidence line ${line}`);
  }
  assert.ok(flat.includes(FX_LINE('<category>')), 'the cc-fable-xhigh row');
  // the rubric: one line per category
  for (const cat of ['`fix`, `build-core`, `build-ui`, `build-tests`:', '`pin-tests`:', '`review`:', '`research-collect`:', '`docs-mechanical`:']) {
    assert.ok(section.includes(`\n- ${cat}`), `the rubric lacks ${cat}`);
  }
  // the routing consequence: decide's own lines on host-policy-5 (its fixture's feature-off derivative since
  // sr-policy-6), model elided
  const live = loadPolicy(HP5_OFF_PATH);
  const quoted = [
    ['fix', { difficultyTier: 'T1' }, false], ['fix', { difficultyTier: 'T2' }, true], ['fix', {}, true],
    ['review', { difficultyTier: 'T1' }, false], ['review', {}, false], ['build-ui', { estimatedTokens: 250000 }, false], ['docs-mechanical', { difficultyTier: 'T3' }, false]
  ];
  for (const [i, [category, over, walked]] of quoted.entries()) {
    const trace = tmp();
    const r = cli(['decide', writeJson(hp5Req(category, { taskId: `readme5-${i}`, ...over })), '--trace', trace, '--policy', HP5_OFF_PATH]);
    assert.equal(r.code, 0, r.stderr);
    const out = r.stdout.split('\n');
    const pick = (k) => out.find((l) => l.startsWith(`${k}:`));
    const profile = pick('Profile');
    const pr = live.profiles.find((p) => profile.includes(`(${p.id},`));
    const head = [pick('Difficulty'), pick('DifficultyTier'), pick('Route'), pr ? profile.replace(pr.model, '<model>') : profile, pick('Reservations')].join('\n');
    assert.ok(section.includes(`\n${head}\n`), `${category} ${JSON.stringify(over)}: README lacks\n${head}`);
    if (walked) {
      const walk = out.slice(out.findIndex((l) => l.startsWith('Gate walk')), out.findIndex((l, j) => j > 0 && (l.startsWith('Brief') || l === '')));
      assert.equal(walk.length, 1 + live.profiles.length, `${category} walk`);
      assert.ok(section.includes(`\n${walk.join('\n')}\n`), `${category} ${JSON.stringify(over)}: README lacks the gate walk`);
    }
  }
  const refused = cli(['decide', writeJson(hp5Req('fix', { taskId: 'readme5-x', permittedEffects: FIVE_FILES, difficultyTier: 'T1' })), '--trace', tmp(), '--policy', HP5_OFF_PATH]);
  assert.equal(refused.code, 2);
  assert.ok(section.includes(`\n${refused.stderr.trim()}\n`), `README lacks the floor refusal\n${refused.stderr}`);
  // Qualification rules gain rule 5 (proposal 2.3-2.5, quoted)
  const rules = readme.slice(readme.indexOf('### Qualification rules'), readme.indexOf('\n### ', readme.indexOf('### Qualification rules') + 1)).replace(/\n\s*>\s?/g, ' ').replace(/\s+/g, ' ');   // a blockquote's markers are not text
  for (const quote of [
    '5. **Per (category, tier)**',
    'The two-pass rule applies per (category, tier): a high-risk category needs two independent passes **at that tier** (calibration cells of that tier, or an accepted production outcome whose request carried that tier).',
    'A calibration FAIL or a `verification-failed` outcome at tier k is a fail for tier k and every higher tier of the category, and blocks them until two later passes at that tier; lower tiers keep their standing.',
    'The return path after a block is **calibration, never production**:'
  ]) assert.ok(rules.includes(quote), `rule 5 lacks: ${quote}`);
  // the lead's decisions, named
  const applied = readme.slice(readme.indexOf('### How the tiers proposal was applied (host-policy-5)'));
  assert.ok(readme.includes('### How the tiers proposal was applied (host-policy-5)'));
  for (const d of ['D1', 'D2', 'D3', 'D4', 'D5', 'D6', 'D7', 'D8', 'D9']) assert.match(applied.slice(0, applied.indexOf('\n### ', 5)), new RegExp(`\\n- \\*\\*${d}\\.?\\*\\*`), d);
  const friction = readme.slice(readme.indexOf('## Friction log for Holdshort upstream'));
  assert.match(friction, /\n21\. \*\*The proposal's Item 3 "names it" clause is the existing `eligible-outside-candidates` hint, and the reviewer-tier question \(D5\) is not addressed by the proposal\.\*\*/);
});

// sr-policy-5 fix round 1, F1: the proposal's own status clause and pending review row, and the basis on which this
// host enforces it anyway, are on record in the README (tiers section, policy finding 7, friction item 22)
const TIERS_STATUS = 'Status: **draft proposal, not normative; revision 2 after the independent review of 2026-10-18 (Request Changes on 987a4e3).** Nothing in `skills/` is amended by this document. If accepted after independent review (plan §15), the items below would become one additional Gate 2 rule, an additive host-policy qualification form, additive §9/§10 fields under the §13 "additive unknown fields remain ignorable" rule, and one calibration-protocol change for the host under `hosts/claude-code/`; until then hosts MUST NOT emit or require them.';
const TIERS_REVIEW_ROW = '| 1-5 (revision 2) | pending delta review | — | — |';
test('README (F1): the proposal\'s status clause ("not normative ... hosts MUST NOT emit or require them") and its pending delta-review row are quoted, with the basis for enforcing anyway, in the tiers section, policy finding 7 and friction item 22', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const unquote = (s) => s.replace(/\n\s*>\s?/g, ' ').replace(/\s+/g, ' ');   // a blockquote's markers are not text
  const tiers = unquote(readme.slice(readme.indexOf('## Difficulty tiers (host-policy-5)'), readme.indexOf('**The tier scale**')));
  for (const s of ['not normative', 'MUST NOT emit or require', 'pending delta review', 'policy finding 7', 'friction item 22']) {
    assert.ok(tiers.includes(s), `the tiers section's opening lacks: ${s}`);
  }
  const fStart = readme.indexOf('## Policy findings (host-policy-5)');
  const findings = readme.slice(fStart, readme.indexOf('\n## ', fStart + 1));
  const f7 = findings.slice(findings.indexOf('\n7. **'));
  assert.ok(f7.startsWith('\n7. **The proposal says hosts MUST NOT emit or require its fields until a delta review accepts it; host-policy-5 emits and requires them.**'), 'policy finding 7');
  const f7flat = unquote(f7);
  for (const s of [TIERS_STATUS, '`' + TIERS_REVIEW_ROW + '`', 'PR #100', '`2e30291`', '`7f7fc75`', '`b8e1a1d`', 'D1-D9', 'without the delta review', '"difficulty-tiers": "enforced"']) {
    assert.ok(f7flat.includes(s), `policy finding 7 lacks: ${s}`);
  }
  const friction = readme.slice(readme.indexOf('## Friction log for Holdshort upstream'));
  const f22 = friction.slice(friction.indexOf('\n22. **'));
  assert.ok(f22.startsWith('\n22. **A merged proposal still says hosts MUST NOT emit or require its fields.**'), 'friction item 22');
  const f22flat = unquote(f22);
  for (const s of ['until then hosts MUST NOT emit or require them', '`' + TIERS_REVIEW_ROW + '`', 'PR #100', 'policy finding 7']) {
    assert.ok(f22flat.includes(s), `friction item 22 lacks: ${s}`);
  }
});

// ---------------------------------------------------------------------------------------------
// host-policy-6 (unit sr-policy-6): calibration-first evidence (Holdshort docs/proposals/calibration-first-onboarding.md,
// merged as PR #102) under the lead's decisions E1-E7 (briefs/policy6-builder.md); the host-policy-5 assertions above stay
// on the host-policy-5 fixture
// ---------------------------------------------------------------------------------------------
test('fixture: trace/policies/host-policy-5.json is the pre-revision policy, byte-identical to the policy the sr-policy-6 decisions were bound to', () => {
  assert.ok(existsSync(HP5_POLICY_PATH), 'the host-policy-5 fixture exists');
  const digest = createHash('sha256').update(readFileSync(HP5_POLICY_PATH)).digest('hex');
  for (const seq of [1, 2]) {
    const bound = JSON.parse(readFileSync(join(goldenDir, `sr-policy-6-${seq}.json`), 'utf8')).bindings;
    assert.equal(bound['policy-revision'], 'host-policy-5', `sr-policy-6-${seq}`);
    assert.equal(digest, bound['policy-sha256'], `sr-policy-6-${seq}`);
  }
  assert.equal(loadPolicy(HP5_POLICY_PATH)['policy-revision'], 'host-policy-5');
  assert.equal(JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8')).request, undefined, 'a policy, never a decision');
});

// E1: an outcome store of real decide - dispatch - outcome cycles (decisions, outcomes, ledger under trace/) and the
// policies written beside it, so a reference's path 'trace/outcomes/<task>-<seq>.json' resolves against the policy
// file's directory. ref-t2: a fix decided at T2 (host-policy-5, enforced), accepted; ref-fail: the same, verification-
// failed; ref-pre: a fix decided under the untiered host-policy-4 (no difficulty-tier), accepted. All at LATE (2026-10-18)
const REF_STORE = tmp();
const REF_TRACE = join(REF_STORE, 'trace');
let refStoreBuilt = false;
function refStore() {
  if (refStoreBuilt) return;
  tieredCycle(REF_TRACE, HP5_OFF_PATH, 'ref-t2', 'fix', 'T2', 'cc-opus-high', 'accepted');
  tieredCycle(REF_TRACE, HP5_OFF_PATH, 'ref-fail', 'fix', 'T2', 'cc-opus-high', 'verification-failed');
  tieredCycle(REF_TRACE, HP4_OFF_PATH, 'ref-pre', 'fix', null, 'cc-haiku-high', 'accepted');
  refStoreBuilt = true;
}
let refN = 0;
// the host-policy-5 fixture's feature-off derivative, mutated, written into `dir` (default: beside the store, as an
// archived copy under its trace/policies/, so decide reads it by the text rule; the same root for its references)
function refPolicy(mutate, dir = null) {
  refStore();
  const p = JSON.parse(readFileSync(HP5_OFF_PATH, 'utf8'));
  mutate(p);
  refN += 1;
  const path = dir ? join(dir, `host-policy-ref-${refN}.json`) : archivedPath(REF_STORE, `host-policy-ref-${refN}.json`);
  writeFileSync(path, policyJson(p));
  return path;
}
const withLine = (id, line, dir) => refPolicy((p) => { profileOf(p, id).evidence.push(line); }, dir);
const REF_T2 = 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)';
const REF_FORM = "is not 'outcome: <task-id> <category>[@T<k>] accepted <YYYY-MM-DD> (<path>)'";

test('E1: a typed production reference loads when it resolves against the store beside the policy file - an accepted Outcome of that task and profile, recorded that day, decided in that category at that tier; a pre-tier decision takes any tier with the "would be" wording', () => {
  assert.equal(loadPolicy(withLine('cc-opus-high', REF_T2))['policy-revision'], 'host-policy-5');
  // the store as the adapter wrote it: no tier on ref-pre's decision, T2 on ref-t2's; the outcome files carry no ts, so
  // the recorded time is the outcome record's
  const decisions = (t) => JSON.parse(readFileSync(join(REF_TRACE, 'decisions', `${t}-1.json`), 'utf8')).decision['difficulty-tier'];
  assert.deepEqual([decisions('ref-t2'), decisions('ref-pre')], ['T2', undefined]);
  assert.equal(JSON.parse(readFileSync(join(REF_TRACE, 'outcomes', 'ref-t2-3.json'), 'utf8')).ts, undefined);
  for (const line of [
    'outcome: ref-pre fix@T3 accepted 2026-10-18 (trace/outcomes/ref-pre-3.json); would be T3 by the table: one pass at T3, not a qualification',
    'outcome: ref-pre fix@T1 accepted 2026-10-18 (trace/outcomes/ref-pre-3.json); would be T1 by the table',
    'outcome: ref-pre fix accepted 2026-10-18 (trace/outcomes/ref-pre-3.json)'
  ]) assert.equal(loadPolicy(withLine('cc-haiku-high', line))['policy-revision'], 'host-policy-5', line);
  // a reference under a policy that is untiered loads too (the tier is the host's declaration, checked against the decision)
  assert.ok(loadPolicy(refPolicy((p) => { delete p['difficulty-tiers']; profileOf(p, 'cc-opus-high').evidence.push(REF_T2); })));
  // free text that mentions an outcome is prose, never parsed (E4): only a line that starts 'outcome: ' is typed
  assert.ok(loadPolicy(withLine('cc-opus-high', 'ref-t2 outcome accepted 2026-10-18: anything at all')));
  // the fixtures host-policy-1..5 carry no typed reference and load unchanged
  for (const n of [1, 2, 3, 4, 5]) {
    const path = join(HERE, 'trace', 'policies', `host-policy-${n}.json`);
    const raw = JSON.parse(readFileSync(path, 'utf8'));
    assert.ok(raw.profiles.every((p) => (p.evidence ?? []).every((e) => !e.startsWith('outcome:'))), `host-policy-${n}`);
    assert.equal(loadPolicy(path)['policy-revision'], `host-policy-${n}`);
  }
});

test('E1: a reference\'s form is checked from the policy alone (exit 2): the literal "accepted", a known category, a calendar day, a relative path naming outcomes/<task-id>-<seq>.json', () => {
  const formOnly = tmp();   // no store here: a form refusal never reaches resolution
  for (const line of [
    'outcome: ref-t2 fix@T2 verification-failed 2026-10-18 (trace/outcomes/ref-t2-3.json)',
    'outcome: ref-t2 fix@T4 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)',
    'outcome: ref-t2 fix@T2 accepted 2026-10-18T02:00:00Z (trace/outcomes/ref-t2-3.json)',
    'outcome: ref-t2 fix@T2 accepted 2026-10-18',
    'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json) trailing',
    'outcome:ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)'
  ]) exit2(() => loadPolicy(withLine('cc-opus-high', line, formOnly)), new RegExp(`^invalid policy: profile cc-opus-high evidence '${esc(line)}' ${esc(REF_FORM)}$`));
  const named = (line, why) => exit2(() => loadPolicy(withLine('cc-opus-high', line, formOnly)), new RegExp(`^invalid policy: profile cc-opus-high evidence '${esc(line)}' ${why}$`));
  named('outcome: ref-t2 astrology accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', "names unknown category 'astrology'");
  named('outcome: ref-t2 fix@T2 accepted 2026-02-30 (trace/outcomes/ref-t2-3.json)', 'date 2026-02-30 is not a calendar day');
  for (const path of ['/abs/trace/outcomes/ref-t2-3.json', 'C:/trace/outcomes/ref-t2-3.json', 'trace/outcomes/ref-x-3.json', 'trace/ref-t2-3.json', 'trace/outcomes/ref-t2.json', 'trace\\outcomes\\ref-t2-3.json']) {
    named(`outcome: ref-t2 fix@T2 accepted 2026-10-18 (${path})`, esc(`path ${path} must be relative to the policy file's directory and name the outcome file outcomes/ref-t2-<seq>.json`));
  }
});

test('E1: an unresolvable reference is an invalid policy (exit 2, naming the profile and the entry): a wrong category, a non-accepted outcome, a missing file, a tier other than its tiered decision\'s, a pre-tier decision without the "would be" wording, a wrong date, another profile\'s or another task\'s outcome, a file that is not an Outcome', () => {
  refStore();
  const cannot = (id, line, why) => exit2(() => loadPolicy(withLine(id, line)), new RegExp(`^invalid policy: profile ${id} evidence '${esc(line)}' cannot be resolved: ${why}$`));
  cannot('cc-opus-high', 'outcome: ref-t2 review@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', esc('ref-t2 was decided as fix, not review'));
  cannot('cc-opus-high', 'outcome: ref-fail fix@T2 accepted 2026-10-18 (trace/outcomes/ref-fail-3.json)', esc('trace/outcomes/ref-fail-3.json records outcome verification-failed, not accepted'));
  cannot('cc-opus-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-9.json)', `${esc('trace/outcomes/ref-t2-9.json does not exist (resolved against the policy file\'s directory ')}.+\\)`);
  cannot('cc-opus-high', 'outcome: ref-t2 fix@T3 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', esc('ref-t2 was decided at T2, not T3'));
  cannot('cc-opus-high', 'outcome: ref-t2 fix@T1 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json); would be T1 by the table', esc('ref-t2 was decided at T2, not T1'));
  cannot('cc-opus-high', 'outcome: ref-t2 fix accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', esc('ref-t2 was decided at T2, not T1'));
  for (const note of ['', '; five files', '; would be T2 by the table']) {
    cannot('cc-haiku-high', `outcome: ref-pre fix@T3 accepted 2026-10-18 (trace/outcomes/ref-pre-3.json)${note}`, esc('the decision of ref-pre carries no difficulty tier, so the line must say \'would be T3 by the table\''));
  }
  cannot('cc-opus-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-17 (trace/outcomes/ref-t2-3.json)', esc('trace/outcomes/ref-t2-3.json was recorded 2026-10-18T02:00:00Z, not on 2026-10-17'));
  cannot('cc-haiku-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', esc('trace/outcomes/ref-t2-3.json is an outcome of cc-opus-high, not cc-haiku-high'));
  // another task's Outcome under this task's name, and a file that is not an Outcome (written into the temp store only)
  writeFileSync(join(REF_TRACE, 'outcomes', 'ref-x-3.json'), readFileSync(join(REF_TRACE, 'outcomes', 'ref-t2-3.json')));
  cannot('cc-opus-high', 'outcome: ref-x fix@T2 accepted 2026-10-18 (trace/outcomes/ref-x-3.json)', esc('trace/outcomes/ref-x-3.json is the outcome of ref-t2, not ref-x'));
  writeFileSync(join(REF_TRACE, 'outcomes', 'ref-y-3.json'), readFileSync(join(REF_TRACE, 'decisions', 'ref-t2-1.json')));
  cannot('cc-opus-high', 'outcome: ref-y fix@T2 accepted 2026-10-18 (trace/outcomes/ref-y-3.json)', `${esc('trace/outcomes/ref-y-3.json is not an Outcome (invalid Outcome (spec-v2 §10.3): ')}.+\\)`);
  writeFileSync(join(REF_TRACE, 'outcomes', 'ref-z-3.json'), '{ not json');
  cannot('cc-opus-high', 'outcome: ref-z fix@T2 accepted 2026-10-18 (trace/outcomes/ref-z-3.json)', esc('trace/outcomes/ref-z-3.json is not JSON'));
  // an accepted Outcome with no outcome record behind it is refused, with a ts of its own or without (GPT review of #193,
  // round 47: R47-3; before, one without a ts had no recorded time, and one with a ts was refused only for having no
  // decision file. The R47-3 test reaches the decision-file reason with a record)
  const orphan = { ...JSON.parse(readFileSync(join(REF_TRACE, 'outcomes', 'ref-t2-3.json'), 'utf8')), 'task-id': 'ref-o' };
  writeFileSync(join(REF_TRACE, 'outcomes', 'ref-o-3.json'), JSON.stringify(orphan));
  cannot('cc-opus-high', 'outcome: ref-o fix@T2 accepted 2026-10-18 (trace/outcomes/ref-o-3.json)', `${esc('trace/outcomes/ref-o-3.json has no outcome record ref-o seq 3 in ')}.+${esc('ledger.jsonl: a reference names an Outcome the host recorded')}`);
  writeFileSync(join(REF_TRACE, 'outcomes', 'ref-o-3.json'), JSON.stringify({ ...orphan, ts: '2026-10-18T03:00:00Z' }));
  cannot('cc-opus-high', 'outcome: ref-o fix@T2 accepted 2026-10-18 (trace/outcomes/ref-o-3.json)', `${esc('trace/outcomes/ref-o-3.json has no outcome record ref-o seq 3 in ')}.+${esc('ledger.jsonl: a reference names an Outcome the host recorded')}`);
  for (const f of ['ref-x-3.json', 'ref-y-3.json', 'ref-z-3.json', 'ref-o-3.json']) rmSync(join(REF_TRACE, 'outcomes', f));
});

test('E1: references resolve against the policy file\'s directory, never against --trace: the same policy elsewhere is refused even with --trace naming the store; beside its store it decides with any --trace', () => {
  const away = withLine('cc-opus-high', REF_T2, tmp());
  exit2(() => loadPolicy(away), /cannot be resolved: trace\/outcomes\/ref-t2-3\.json does not exist \(resolved against the policy file's directory /);
  const request = (taskId) => writeJson(hp5Req('fix', { taskId, difficultyTier: 'T1' }));
  const refusedCli = cli(['decide', request('away-1'), '--trace', REF_TRACE, '--policy', away]);
  assert.equal(refusedCli.code, 2, refusedCli.stderr);
  assert.match(refusedCli.stderr, /^route\.mjs: invalid policy: profile cc-opus-high evidence 'outcome: ref-t2 fix@T2 accepted 2026-10-18 \(trace\/outcomes\/ref-t2-3\.json\)' cannot be resolved: /);
  const ok = cli(['decide', request('here-1'), '--trace', tmp(), '--policy', withLine('cc-opus-high', REF_T2)]);
  assert.equal(ok.code, 0, ok.stderr);
});

// lead's integration fix of sr-policy-6 (the builder's second note): a fixture copy of a typed policy under
// <root>/trace/policies/ (where every revision's goldens are pinned) resolves its references against <root>, the
// directory that holds that trace, so revision 7 can pin the revision-6 assertions to trace/policies/host-policy-6.json;
// the same copy anywhere else still resolves against its own directory and is refused
test('E1 (fixture root): a typed policy placed at <root>/trace/policies/<name>.json resolves its references against <root>; placed elsewhere under <root> it does not', () => {
  const root = tmp();
  cpSync(join(HERE, 'trace'), join(root, 'trace'), { recursive: true });
  mkdirSync(join(root, 'trace', 'policies'), { recursive: true });
  const fixture = join(root, 'trace', 'policies', 'host-policy-6.json');
  cpSync(HP6_POLICY_PATH, fixture);
  const p = loadPolicy(fixture);
  assert.equal(p['policy-revision'], 'host-policy-6');
  assert.equal(p.evidence, 'typed');
  const elsewhere = join(root, 'elsewhere', 'host-policy-6.json');
  mkdirSync(dirname(elsewhere), { recursive: true });
  cpSync(HP6_POLICY_PATH, elsewhere);
  exit2(() => loadPolicy(elsewhere), /cannot be resolved: trace\/outcomes\/.* does not exist \(resolved against the policy file's directory /);
  // the rule is the two directory names, not any 'policies' folder: <root>/policies/<name>.json resolves against itself
  const flat = join(root, 'policies', 'host-policy-6.json');
  mkdirSync(dirname(flat), { recursive: true });
  cpSync(HP6_POLICY_PATH, flat);
  exit2(() => loadPolicy(flat), /cannot be resolved: trace\/outcomes\/.* does not exist/);
});

// sr-policy-6 fix round 1, F1: a reference's path cannot leave the policy file's directory - not by '..' (either
// spelling) and not through a symlink - so a store that is never committed with the policy (a temp trace) cannot back
// a qualification; and rate prints no paste line for an outcome store outside the policy file's directory
test('E1 (F1): a reference whose path leaves the policy file\'s directory is refused (exit 2) - \'../<dir>/trace/...\', \'trace/../../<dir>/trace/...\' and a symlinked trace/ - while a \'..\' that stays inside resolves', () => {
  refStore();
  const root = tmp();
  const pol = join(root, 'pol');
  mkdirSync(pol);
  cpSync(REF_TRACE, join(root, 'elsewhere', 'trace'), { recursive: true });
  const leaves = (line, path) => exit2(() => loadPolicy(withLine('cc-opus-high', line, pol)), new RegExp(`^invalid policy: profile cc-opus-high evidence '${esc(line)}' cannot be resolved: ${esc(`${path} leaves the policy file's directory ${pol}: a reference names an outcome file under it`)}$`));
  // by its spelling, whether or not the file is there
  for (const path of ['../elsewhere/trace/outcomes/ref-t2-3.json', 'trace/../../elsewhere/trace/outcomes/ref-t2-3.json', '../nowhere/trace/outcomes/ref-t2-3.json']) {
    leaves(`outcome: ref-t2 fix@T2 accepted 2026-10-18 (${path})`, path);
  }
  // the absolute spelling of the same file stays a form refusal
  exit2(() => loadPolicy(withLine('cc-opus-high', `outcome: ref-t2 fix@T2 accepted 2026-10-18 (${join(root, 'elsewhere', 'trace', 'outcomes', 'ref-t2-3.json')})`, pol)), /must be relative to the policy file's directory/);
  // a trace/ beside the policy that is a symlink to the store elsewhere leaves it too
  symlinkSync(join(root, 'elsewhere', 'trace'), join(pol, 'trace'), 'dir');
  leaves(REF_T2, 'trace/outcomes/ref-t2-3.json');
  // a '..' that stays inside the directory is only a spelling: it resolves
  assert.equal(loadPolicy(withLine('cc-opus-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/../trace/outcomes/ref-t2-3.json)'))['policy-revision'], 'host-policy-5');
});

test('E7 (F1): rate prints no typed evidence to paste when the outcome store (--trace) is outside the policy file\'s directory, and says why; the stats file carries no references', () => {
  const root = tmp();
  const policyPath = archivedPath(join(root, 'pol'));
  writeFileSync(policyPath, readFileSync(TIERED_PATH));
  const q = join(root, 'forge', 'trace');
  const pol = loadPolicy(policyPath);
  const h = profileOf(pol, 'cc-haiku-high');
  for (const id of ['q-1', 'q-2', 'q-3']) {
    const d = decide(reqFor(pol, 'fix', { taskId: id, difficultyTier: 'T2', now: LATE }), { traceDir: q, policyPath });
    appendFileSync(join(q, 'ledger.jsonl'), `${JSON.stringify({ 'task-id': id, seq: 2, kind: 'dispatch', ts: LATE, profile: `(${h.id}, ${pol.harness.id}, anthropic, ${h.model}, ${h.effort}, ${h.config})`, counters: { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: d.decision.deadline, 'brief-fingerprint': null, detail: 'host deviation: qualification run recorded by hand', 'outcome-ref': null, deviation: true, 'decision-seq': 1 })}\n`);
    recordOutcome(outcome({ 'task-id': id, outcome: 'accepted', 'owner-profile': 'cc-haiku-high', 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: q, policyPath, now: LATE });
  }
  const r = cli(['rate', '--trace', q, '--now', LATE, '--policy', policyPath]);
  assert.equal(r.code, 0, r.stderr);
  const want = `PROPOSAL qualify cc-haiku-high for fix@T2: 3 accepted while unqualified (host deviations: q-1, q-2, q-3); not applied — the lead ratifies by editing host-policy.json; no typed evidence to paste: the outcome store ${q} is outside the policy file's directory ${join(root, 'pol')}, and a reference cannot leave it (E1)`;
  assert.ok(r.stdout.split('\n').includes(want), r.stdout);
  assert.doesNotMatch(r.stdout, /\.\.\/forge/);
  const doc = JSON.parse(readFileSync(join(q, 'qualification-stats.json'), 'utf8'));
  assert.deepEqual(doc.proposals.map((p) => [p.kind, p.category, p.references]), [['qualify', 'fix@T2', undefined]]);
});

// sr-policy-6 fix round 1, F2: one outcome per dispatch (spec-v2 §10.5, decision-trace.md §4, latestOutcomes): a
// reference to an outcome record that a later record for the same dispatch supersedes is refused, as rate counts it
test('E1 (F2): a reference to an accepted outcome that a later outcome record for the same dispatch supersedes is refused (exit 2) naming the superseding record; the latest resolves', () => {
  refStore();
  // a copy of REF_STORE (the shared store stays as the other tests read it), with ref-t2's Outcome recorded again
  const dir = tmp();
  cpSync(REF_TRACE, join(dir, 'trace'), { recursive: true });
  const trace = join(dir, 'trace');
  const first = JSON.parse(readFileSync(join(trace, 'outcomes', 'ref-t2-3.json'), 'utf8'));
  const again = (value) => recordOutcome({ ...first, outcome: value }, { traceDir: trace, policyPath: HP5_OFF_PATH, now: LATE });
  const counted = () => {
    const c = rate({ traceDir: trace, policyPath: HP5_OFF_PATH, now: LATE }).stats.stats['cc-opus-high']['fix@T2'];
    return [c.accepted, c['verification-failed']];
  };
  assert.deepEqual(counted(), [1, 1], 'ref-t2 accepted, ref-fail verification-failed');
  assert.equal(again('verification-failed').detail, 'outcome verification-failed (dispatch seq 2)');
  const cannot = (line, why) => exit2(() => loadPolicy(withLine('cc-opus-high', line, dir)), new RegExp(`^invalid policy: profile cc-opus-high evidence '${esc(line)}' cannot be resolved: ${esc(why)}$`));
  cannot(REF_T2, 'trace/outcomes/ref-t2-3.json is superseded by outcome record ref-t2 seq 4 (verification-failed) for the same dispatch (seq 2)');
  // rate on the same store counts ref-t2's dispatch once, now as verification-failed: the resolver and the learning loop agree
  assert.deepEqual(counted(), [0, 2], 'ref-t2 and ref-fail both verification-failed');
  // accepted again: the latest record resolves; the first is superseded by it, whatever its value
  again('accepted');
  assert.ok(loadPolicy(withLine('cc-opus-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-5.json)', dir)));
  cannot(REF_T2, 'trace/outcomes/ref-t2-3.json is superseded by outcome record ref-t2 seq 5 (accepted) for the same dispatch (seq 2)');
  cannot('outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-4.json)', 'trace/outcomes/ref-t2-4.json records outcome verification-failed, not accepted');
  // the shared store is untouched: REF_T2 still resolves beside it
  assert.ok(loadPolicy(withLine('cc-opus-high', REF_T2)));
});

test('README (F1): the calibration-first section says a reference\'s path cannot leave the policy file\'s directory, and the E7 bullets say rate offers nothing to paste for a store outside it', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8').replace(/\s+/g, ' ');
  const start = readme.indexOf('## Calibration-first evidence (host-policy-6)');
  const section = readme.slice(start, readme.indexOf(' ## ', start + 1));
  for (const s of ["The path **cannot leave the policy file's directory**", "`<path> leaves the policy file's directory <dir>`", 'a store that is never committed with the policy, such as a temp trace, cannot back a qualification', "the file must lie inside the policy file's directory (F1)"]) {
    assert.ok(section.includes(s), `the calibration-first section lacks: ${s}`);
  }
  const note = "; no typed evidence to paste: the outcome store <dir> is outside the policy file's directory <dir>, and a reference cannot leave it (E1)";
  assert.equal(readme.split(note).length - 1, 2, 'the note in the applied E7 bullet and in the learning loop');
});

test('README (F2): the calibration-first section and the applied E1 bullet say a reference must be the latest outcome record of its dispatch', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8').replace(/\s+/g, ' ');
  const start = readme.indexOf('## Calibration-first evidence (host-policy-6)');
  const section = readme.slice(start, readme.indexOf(' ## ', start + 1));
  for (const s of ['be the **latest outcome record of its dispatch**', 'spec-v2 §10.5 and decision-trace.md §4', '`<path> is superseded by outcome record <task> seq <n> (<value>) for the same dispatch (seq <d>)`']) {
    assert.ok(section.includes(s), `the calibration-first section lacks: ${s}`);
  }
  assert.ok(readme.includes('One from fix round 1 (F2): the outcome record must be the latest of its dispatch, as `rate` counts it.'), 'the applied E1 bullet');
});

// E2/E3: the adopting switch "evidence": "typed" (absent: the old behaviour) and the supported-entry rule
const typed = (p) => { p.evidence = 'typed'; };
const unsupported = (id, entry, cat, tier) => new RegExp(`^invalid policy: profile ${esc(id)} qualified-for '${esc(entry)}' has no typed evidence behind it \\(a PASS grade entry or an accepted outcome reference for ${esc(cat)}${tier ? ` at ${tier} or above` : ''}; free text supports nothing\\)$`);
// host-policy-5 made typed-valid in the smallest way: the entries free text alone held dropped, cc-opus-high's fix@T2
// backed by the ref-t2 reference
const typedHp5 = (p) => {
  typed(p);
  const opus = profileOf(p, 'cc-opus-high');
  opus['qualified-for'] = ['review@T1', 'fix@T2', 'pin-tests'];
  opus.evidence.push(REF_T2);
  profileOf(p, 'cc-fable-high')['qualified-for'] = ['review@T1', 'fix', 'pin-tests'];
  profileOf(p, 'cc-haiku-low')['qualified-for'] = ['pin-tests'];
};

test('E2: "evidence" is "typed" or absent (exit 2 otherwise); absent, an entry with nothing typed behind it loads as before; typed, it is refused naming the profile and the entry', () => {
  for (const bad of ['on', 'Typed', true, null, 1]) {
    exit2(() => loadPolicy(refPolicy((p) => { p.evidence = bad; })), new RegExp(`^invalid policy: evidence must be "typed" when present \\(absent: free-text evidence accepted\\); got ${esc(JSON.stringify(bad))}$`));
  }
  // host-policy-5 as it stands: absent, it loads; typed, its first entry held by free text alone is refused (cc-fable-high
  // fix@T2: its calibration fix PASSes are T1, the U5 fix-round line is prose)
  assert.ok(loadPolicy(HP5_OFF_PATH));
  exit2(() => loadPolicy(refPolicy(typed)), unsupported('cc-fable-high', 'fix@T2', 'fix', 'T2'));
  // made typed-valid, it loads
  assert.equal(loadPolicy(refPolicy(typedHp5)).evidence, 'typed');
  // free text supports nothing: cc-opus-high's build-core@T3 line of revision 5, and the 302-dispatches line
  exit2(() => loadPolicy(refPolicy((p) => { typedHp5(p); profileOf(p, 'cc-opus-high')['qualified-for'].unshift('build-core@T3'); })), unsupported('cc-opus-high', 'build-core@T3', 'build-core', 'T3'));
  // a profile with an entry and no evidence at all
  exit2(() => loadPolicy(refPolicy((p) => { typedHp5(p); profileOf(p, 'cc-sonnet-xhigh').evidence = []; })), unsupported('cc-sonnet-xhigh', 'review', 'review', 'T1'));
  // the onboarding state (proposal Item 1.2): present, priced, qualified-for [] - valid, and Gate 2 refuses it
  assert.ok(loadPolicy(refPolicy((p) => { typedHp5(p); const s = profileOf(p, 'cc-sonnet-xhigh'); s['qualified-for'] = []; s.evidence = []; })));
});

test('E2: a PASS grade entry or an accepted reference at the entry\'s tier or above supports it; PARTIAL and FAIL support nothing; a tierless grade is T1; untiered, the tier is ignored; extra references are the record', () => {
  const load = (mutate) => loadPolicy(refPolicy((p) => { typedHp5(p); mutate(p); }));
  const sonnetLow = (p) => profileOf(p, 'cc-sonnet-low');
  // cc-sonnet-low review: PASS, PARTIAL, PASS - without its PASS lines, the PARTIAL alone supports nothing; a FAIL alone neither
  exit2(() => load((p) => { sonnetLow(p).evidence = sonnetLow(p).evidence.filter((e) => !/: review PASS /.test(e)); }), unsupported('cc-sonnet-low', 'review', 'review', 'T1'));
  exit2(() => load((p) => { sonnetLow(p).evidence = sonnetLow(p).evidence.filter((e) => !/: review /.test(e)).concat('calibration-4: review FAIL (n=1)'); }), unsupported('cc-sonnet-low', 'review', 'review', 'T1'));
  // tiers: the reference at T2 supports fix@T2 and a bare fix (T1), not fix@T3; a tierless grade supports @T1, not @T2;
  // a grade at T2 supports @T2
  const opus = (p) => profileOf(p, 'cc-opus-high');
  exit2(() => load((p) => { opus(p)['qualified-for'] = ['review@T1', 'fix@T3', 'pin-tests']; }), unsupported('cc-opus-high', 'fix@T3', 'fix', 'T3'));
  assert.ok(load((p) => { opus(p)['qualified-for'] = ['review@T1', 'fix', 'pin-tests']; opus(p).evidence = opus(p).evidence.filter((e) => !/^calibration-\d: fix /.test(e)); }));
  exit2(() => load((p) => { opus(p).evidence = opus(p).evidence.filter((e) => e !== REF_T2); }), unsupported('cc-opus-high', 'fix@T2', 'fix', 'T2'));
  assert.ok(load((p) => { opus(p).evidence = opus(p).evidence.filter((e) => e !== REF_T2).concat('calibration-4: fix@T2 PASS (n=1)'); }));
  exit2(() => load((p) => { opus(p)['qualified-for'] = ['review@T2', 'fix@T2', 'pin-tests']; }), unsupported('cc-opus-high', 'review@T2', 'review', 'T2'));
  // untiered (no "difficulty-tiers"): an entry is supported by any PASS or reference of its category, whatever the tiers
  assert.ok(load((p) => { delete p['difficulty-tiers']; opus(p)['qualified-for'] = ['review@T3', 'fix@T3', 'pin-tests']; }));
  exit2(() => load((p) => { delete p['difficulty-tiers']; opus(p)['qualified-for'].push('build-core'); }), unsupported('cc-opus-high', 'build-core', 'build-core', null));
  // extra typed references that support no entry are allowed: cc-haiku-high's T3 pass (it holds a bare fix) and a
  // reference in a category the profile does not hold
  assert.ok(load((p) => { profileOf(p, 'cc-haiku-high').evidence.push('outcome: ref-pre fix@T3 accepted 2026-10-18 (trace/outcomes/ref-pre-3.json); would be T3 by the table'); }));
  assert.ok(load((p) => { opus(p)['qualified-for'] = ['review@T1', 'pin-tests']; }));
});

test('E3: the lead-direct profile (economics.lead-direct-profile) is exempt from E2 - its qualifications authorize the lead\'s own inline work; its references are still resolved, and another lead-direct profile moves the exemption', () => {
  const policy = loadPolicy(refPolicy(typedHp5));
  const lead = profileOf(policy, policy.economics['lead-direct-profile']);
  assert.equal(lead.id, 'cc-fable-xhigh');
  assert.ok(lead['qualified-for'].includes('build-core@T3') && lead.evidence.every((e) => !e.startsWith('outcome:')), 'held by prose and T1 grades alone');
  // the exemption follows the economics key: with cc-opus-high as the lead-direct profile, cc-fable-xhigh is checked
  exit2(() => loadPolicy(refPolicy((p) => { typedHp5(p); p.economics['lead-direct-profile'] = 'cc-opus-high'; })), unsupported('cc-fable-xhigh', 'build-core@T3', 'build-core', 'T3'));
  // ... and cc-opus-high, now exempt, may hold build-core@T3 on prose
  assert.ok(loadPolicy(refPolicy((p) => { typedHp5(p); p.economics['lead-direct-profile'] = 'cc-opus-high'; profileOf(p, 'cc-fable-xhigh')['qualified-for'] = ['review', 'fix', 'pin-tests']; profileOf(p, 'cc-opus-high')['qualified-for'].unshift('build-core@T3'); })));
  // E1 still applies to the exempt profile's typed lines
  exit2(() => loadPolicy(refPolicy((p) => { typedHp5(p); profileOf(p, 'cc-fable-xhigh').evidence.push(REF_T2); })), /^invalid policy: profile cc-fable-xhigh evidence '.*' cannot be resolved: trace\/outcomes\/ref-t2-3\.json is an outcome of cc-opus-high, not cc-fable-xhigh$/);
});

// ---------------------------------------------------------------------------------------------
// host-policy-6: the lead's table (E5) applied to the live policy, and its routing consequence (E6)
// ---------------------------------------------------------------------------------------------
const DROPPED = '; entry dropped in host-policy-6 (no outcome row to reference)';
const PRE_TIER = 'the decision predates revision 5 and carries no tier';
const HP6_HAIKU_HIGH_LINE = 'outcome: fix-x2-1 fix@T3 accepted 2026-10-18 (trace/outcomes/fix-x2-1-3.json); would be T3 by the table: one pass at T3, not a qualification';
const HP6_TABLE = {
  'cc-opus-high': {
    qualified: ['build-ui@T3', 'review@T1', 'fix@T2', 'pin-tests'],
    dropped: ['build-core@T3', 'build-tests@T3', 'research-collect@T2'],
    refs: [
      `outcome: sr-policy-2 build-ui@T3 accepted 2026-10-17 (trace/outcomes/sr-policy-2-3.json); would be T3 by the table (five permitted files; ${PRE_TIER})`,
      `outcome: sr-policy-3 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-3-5.json); would be T3 by the table (five permitted files; ${PRE_TIER})`,
      `outcome: sr-policy-4 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-4-4.json); would be T3 by the table (five permitted files; ${PRE_TIER})`,
      `outcome: sr-ci-item4 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-ci-item4-3.json); would be T3 by the table (nine permitted files; ${PRE_TIER})`,
      `outcome: sr-policy-5 build-ui@T3 accepted 2026-10-18 (trace/outcomes/sr-policy-5-3.json); would be T3 by the table (six permitted files; ${PRE_TIER})`,
      `outcome: sr-host-review review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-review-3.json); would be T1 by the table (one module against gates.md with the shipped tests; ${PRE_TIER})`,
      `outcome: sr-host-rereview1 review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-rereview1-3.json); would be T1 by the table (one module against gates.md with the shipped tests; ${PRE_TIER})`,
      `outcome: sr-host-rereview2 review@T1 accepted 2026-10-17 (trace/outcomes/sr-host-rereview2-3.json); would be T1 by the table (one module against gates.md with the shipped tests; ${PRE_TIER})`,
      `outcome: sr-host-fix1 fix@T2 accepted 2026-10-17 (trace/outcomes/sr-host-fix1-4.json); would be T2 by the table (three files, one module, cause named by the findings; ${PRE_TIER})`,
      `outcome: sr-host-fix2 fix@T2 accepted 2026-10-17 (trace/outcomes/sr-host-fix2-4.json); would be T2 by the table (three files, one module, cause named by the findings; ${PRE_TIER})`
    ]
  },
  'cc-fable-high': {
    qualified: ['review@T1', 'fix', 'pin-tests'],
    dropped: ['fix@T2'],
    refs: [`outcome: gsi-u5-rereview4 review@T1 accepted 2026-10-17 (trace/outcomes/gsi-u5-rereview4-3.json); would be T1 by the table (one module with the shipped tests; ${PRE_TIER})`]
  },
  'cc-haiku-high': { rewritten: [HAIKU_HIGH_LINE, HP6_HAIKU_HIGH_LINE] },
  'cc-haiku-low': { qualified: ['pin-tests'], droppedLines: ['one completed mechanical extraction dispatch this session (91k tokens, done)'] }
};

test('host-policy-6: the lead\'s table applied - "evidence": "typed", revision 5\'s production-derived entries rewritten into references or dropped with their lines kept as prose, the lead-direct profile and the calibration-derived profiles unchanged; every reference resolves against the committed store', () => {
  const raw = JSON.parse(readFileSync(HP6_POLICY_PATH, 'utf8'));
  // ADR-0003: the project was renamed Holdshort after this revision; the archived host-policy-5 keeps the old
  // spelling, so it is compared renamed (MoonAliza's folder docs/orchestration/smartrouter keeps its name)
  const hp5 = JSON.parse(readFileSync(HP5_POLICY_PATH, 'utf8').replaceAll('docs/orchestration/smartrouter', '<moonaliza-folder>')
    .replaceAll('SmartRouter', 'Holdshort').replaceAll('smartrouter', 'holdshort').replaceAll('smart-router', 'holdshort')
    .replaceAll('<moonaliza-folder>', 'docs/orchestration/smartrouter'));
  const live = loadPolicy(HP6_POLICY_PATH);   // the validator resolves every reference against the trace/ that holds it
  assert.deepEqual([live['policy-revision'], live.evidence, live['difficulty-tiers']], ['host-policy-6', 'typed', 'enforced']);
  // the key sits after "difficulty-tiers"; nothing else at the top level changes
  const keys = Object.keys(hp5);
  keys.splice(keys.indexOf('difficulty-tiers') + 1, 0, 'evidence');
  assert.deepEqual(Object.keys(raw), keys);
  const rest = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['policy-revision', 'evidence', 'profiles'].includes(k)));
  assert.deepEqual(rest(raw), rest(hp5), 'only the revision, the key and the profiles change');
  assert.deepEqual(raw.profiles.map((p) => p.id), hp5.profiles.map((p) => p.id), 'the fifteen profiles of host-policy-5, in order');
  const fixed = (p) => Object.fromEntries(Object.entries(p).filter(([k]) => !['qualified-for', 'evidence', 'qualified-at'].includes(k)));
  for (const after of raw.profiles) {
    const before = hp5.profiles.find((p) => p.id === after.id);
    const want = HP6_TABLE[after.id];
    if (!want) {
      assert.deepEqual(after, before, `${after.id}: unchanged (the lead-direct profile, E3, and every calibration-derived profile)`);
      continue;
    }
    // the headroom changes since the fixture: rate's proposals on the accepted sr-kit (1262204 tokens) and sr-evidence
    // (1491793) outcomes, each ratified by the lead at integration under the never-lowered rule; their lines close the
    // profile's evidence, in that order
    const rat = ({ 'cc-opus-high': { from: 1030000, to: 1492000, lines: [
      /^sr-kit outcome accepted .*: 1262204 tokens completed \(trace\/outcomes\/sr-kit-4\.json\); rate proposed headroom-tested 1030000 -> 1263000, ratified by the lead at integration/,
      /^sr-evidence outcome accepted .*: 1491793 tokens completed \(trace\/outcomes\/sr-evidence-3\.json\); rate proposed headroom-tested 1263000 -> 1492000, ratified by the lead at integration/
    ] } })[after.id];
    assert.deepEqual(fixed(after), { ...fixed(before), ...(rat ? { 'headroom-tested': rat.to } : {}) }, `${after.id}: model, effort, config, tools, vision, context, headroom (but the ratified raises), expires, reviewer unchanged`);
    if (rat) {
      assert.equal(before['headroom-tested'], rat.from, `${after.id} headroom before the raises`);
      const tail = after.evidence.slice(-rat.lines.length);
      rat.lines.forEach((re, i) => assert.match(tail[i], re, `${after.id}: ratification line ${i + 1} closes its evidence`));
    }
    const evidence = rat ? after.evidence.slice(0, -rat.lines.length) : after.evidence;
    assert.equal(after['qualified-at'], '2026-10-18', `${after.id} re-declared`);
    assert.deepEqual(after['qualified-for'], want.qualified ?? before['qualified-for'], `${after.id} qualified-for`);
    // the evidence: revision 5's lines in place (free text kept as prose, E4), each line of a dropped entry suffixed,
    // cc-haiku-high's line rewritten into form (b), then the references
    const droppedLine = (e) => (want.dropped ?? []).some((c) => e.startsWith(`${c}: `)) || (want.droppedLines ?? []).includes(e);
    const kept = before.evidence.map((e) => (droppedLine(e) ? `${e}${DROPPED}` : want.rewritten && e === want.rewritten[0] ? want.rewritten[1] : e));
    assert.deepEqual(evidence, [...kept, ...(want.refs ?? [])], `${after.id} evidence`);
    for (const c of want.dropped ?? []) assert.ok(before['qualified-for'].includes(c) && !after['qualified-for'].includes(c), `${after.id} drops ${c}`);
    assert.equal(before.evidence.filter(droppedLine).length, (want.dropped ?? []).length + (want.droppedLines ?? []).length, `${after.id}: one prose line per dropped entry`);
  }
  assert.ok(raw.profiles.find((p) => p.id === 'cc-haiku-high').evidence.includes(HP6_HAIKU_HIGH_LINE));
  assert.ok(!raw.profiles.find((p) => p.id === 'cc-haiku-high').evidence.includes(HAIKU_HIGH_LINE), 'rewritten, not duplicated');
  // no delegate holds build-core, build-tests, research-collect or docs-mechanical any more (E6)
  const lead = raw.economics['lead-direct-profile'];
  for (const cat of ['build-core', 'build-tests', 'research-collect', 'docs-mechanical']) {
    assert.deepEqual(raw.profiles.filter((p) => p.id !== lead && p['qualified-for'].some((c) => c.split('@')[0] === cat)).map((p) => p.id), [], cat);
  }
});

test('host-policy-6: every calibration-derived entry is supported by its own PASS grade entries (the validator checks each: without them it refuses the entry), and the production entries by their references', () => {
  const lead = HP6_POLICY.economics['lead-direct-profile'];
  const beside = (mutate) => {
    const p = JSON.parse(readFileSync(HP6_OFF_PATH, 'utf8'));
    mutate(p);
    const path = archivedPath(LIVE_OFF_DIR, `host-policy-hp6-${refN += 1}.json`);
    writeFileSync(path, policyJson(p));
    return path;
  };
  assert.ok(loadPolicy(HP6_OFF_PATH));
  let checked = 0;
  for (const pr of HP6_POLICY.profiles) {
    if (pr.id === lead) continue;
    for (const entry of pr['qualified-for']) {
      const [cat, tier] = entry.split('@');
      const hasRef = pr.evidence.some((e) => e.startsWith(`outcome: `) && e.split(' ')[2].split('@')[0] === cat);
      // strip every PASS grade of the category: an entry held on grades alone is now refused; one held at T2 or T3 on
      // references survives it (the grades are T1)
      const path = beside((p) => { const q = p.profiles.find((x) => x.id === pr.id); q.evidence = q.evidence.filter((e) => !new RegExp(`^calibration-\\d+: ${cat}(@T\\d)? PASS `).test(e)); });
      if (hasRef) assert.ok(loadPolicy(path), `${pr.id} ${entry} stands on its references`);
      else exit2(() => loadPolicy(path), unsupported(pr.id, entry, cat, tier ?? 'T1'));
      // and without its references, an entry above T1 is refused
      if (hasRef && tier && tier !== 'T1') {
        const noRefs = beside((p) => { const q = p.profiles.find((x) => x.id === pr.id); q.evidence = q.evidence.filter((e) => !(e.startsWith('outcome: ') && e.split(' ')[2].split('@')[0] === cat)); });
        exit2(() => loadPolicy(noRefs), unsupported(pr.id, entry, cat, tier));
      }
      checked += 1;
    }
  }
  assert.equal(checked, 30, 'every qualified-for entry of the fourteen delegate profiles');
});

const hp6Req = (category, over = {}) => reqFor(loadPolicy(HP6_OFF_PATH), category, over);
// the revision-6 routing (E6) as assertions on a policy's feature-off derivative: the host-policy-6 fixture's, and since
// host-policy-7 the live policy's (G4: no routing change, every decide assertion of revision 6 holds on revision 7)
function hp6Routing(offPath, revision) {
  const live = loadPolicy(offPath);
  const decideLive = (category, over) => computeDecision(hp6Req(category, over), live, []);
  const hp5 = loadPolicy(HP5_OFF_PATH);
  const decideHp5 = (category, over) => computeDecision(hp5Req(category, over), hp5, []);
  const pick = (d) => [d.route, d.profile, d['review-profile'], d['difficulty-tier'], d['all-in-bound-usd']];
  // the five routes of revision 5, unchanged
  for (const [category, over, want] of [
    ['fix', { difficultyTier: 'T1' }, ['delegate', 'cc-haiku-high', 'cc-sonnet-xhigh', 'T1', 3.1865]],
    ['fix', { difficultyTier: 'T2' }, ['delegate', 'cc-opus-high', 'cc-sonnet-xhigh', 'T2', 6.95]],
    ['review', { difficultyTier: 'T1' }, ['delegate', 'cc-sonnet-xhigh', null, 'T1', 3.09]],
    ['build-ui', { estimatedTokens: 250000 }, ['delegate', 'cc-opus-high', 'cc-sonnet-xhigh', 'T2', 8.09]],
    ['pin-tests', { difficultyTier: 'T1' }, ['delegate', 'cc-haiku-low', null, 'T1', 1.06]]
  ]) {
    assert.deepEqual(pick(decideLive(category, over)), want, `${category} ${JSON.stringify(over)}`);
    assert.deepEqual(pick(decideHp5(category, over)), want, `${category} ${JSON.stringify(over)} under host-policy-5`);
  }
  // fix@T1 keeps its eligible set (cc-fable-high's bare fix covers T1); fix@T2 loses cc-fable-high (fix dropped to bare)
  assert.deepEqual(decideLive('fix', { difficultyTier: 'T1' })['eligible-ordered'], ['cc-haiku-high', 'cc-opus-high', 'cc-opus-xhigh', 'cc-fable-high']);
  const t2 = decideLive('fix', { difficultyTier: 'T2' });
  assert.deepEqual(t2['eligible-ordered'], ['cc-opus-high']);
  assert.equal(t2.candidates['cc-fable-high'].reason, 'cc-fable-high not qualified for fix@T2 (holds fix@T1)');
  assert.deepEqual(decideLive('build-ui', { estimatedTokens: 250000 })['eligible-ordered'], ['cc-opus-high']);
  // the four categories no delegate holds: blocked at their medians, every delegate failing Gate 2 for holding nothing of
  // the category, the lead-direct profile failing Gate 5 on direct-max-tokens; nobody outside the candidates would pass
  for (const [category, over, tier, tokens] of [['build-core', {}, 'T3', 316000], ['build-tests', {}, 'T2', 250000], ['research-collect', {}, 'T2', 232000], ['docs-mechanical', {}, 'T2', 92000], ['docs-mechanical', { difficultyTier: 'T1' }, 'T1', 92000], ['build-core', { difficultyTier: 'T1', estimatedTokens: 16000 }, 'T1', 16000]]) {
    const d = decideLive(category, over);
    assert.deepEqual([d.route, d['difficulty-tier'], d['eligible-outside-candidates'], d['eligible-ordered']], ['blocked', tier, [], []], `${category} ${JSON.stringify(over)}`);
    for (const [id, c] of Object.entries(d.candidates)) {
      if (id === 'cc-fable-xhigh') assert.deepEqual([c['first-failing-gate'], c.reason], [5, `direct unsuitable: ${tokens} tokens > direct-max-tokens 15000`], `${category} ${id}`);
      else {
        // the Gate 2 reason leads with the qualification (a headroom shortfall may follow it, '; context: ...')
        assert.equal(c['first-failing-gate'], 2, `${category} ${id}`);
        assert.match(c.reason, new RegExp(`^${esc(id)} not qualified for ${category}(;|$)`), `${category} ${id}`);
      }
    }
    // at or below direct-max-tokens the lead takes it inline
    const small = decideLive(category, { ...over, estimatedTokens: 15000 });
    assert.deepEqual([small.route, small.profile], ['direct', 'cc-fable-xhigh'], `${category} at 15000`);
  }
  // under revision 5 the same requests delegated (cc-opus-high held build-core@T3, build-tests@T3, research-collect@T2;
  // cc-haiku-low docs-mechanical): the consequence of E4's drops
  for (const [category, profile] of [['build-core', 'cc-opus-high'], ['build-tests', 'cc-opus-high'], ['research-collect', 'cc-opus-high']]) {
    assert.deepEqual([decideHp5(category).route, decideHp5(category).profile], ['delegate', profile], `${category} under host-policy-5`);
  }
  assert.deepEqual([decideHp5('docs-mechanical', { difficultyTier: 'T1' }).route, decideHp5('docs-mechanical', { difficultyTier: 'T1' }).profile], ['delegate', 'cc-haiku-low']);
  // the CLI on the policy agrees, and records its revision
  for (const [category, over, route, profile] of [['fix', { difficultyTier: 'T2' }, 'delegate', 'cc-opus-high'], ['build-ui', { estimatedTokens: 250000 }, 'delegate', 'cc-opus-high'], ['build-core', {}, 'blocked', null], ['docs-mechanical', { difficultyTier: 'T1' }, 'blocked', null]]) {
    const decided = cliDecide(hp6Req(category, { taskId: `${revision}-${category}`, ...over }), offPath);
    assert.deepEqual([decided.bindings['policy-revision'], decided.decision.route, decided.decision.profile], [revision, route, profile], `${revision} ${category}`);
  }
}
test('host-policy-6 routing (fixture, E6): fix@T1 -> cc-haiku-high, fix@T2 -> cc-opus-high, review@T1 -> cc-sonnet-xhigh, undeclared build-ui -> cc-opus-high, pin-tests@T1 -> cc-haiku-low as under revision 5; build-core, build-tests, research-collect and docs-mechanical above direct-max-tokens blocked - no delegate holds them', () => {
  hp6Routing(HP6_OFF_PATH, 'host-policy-6');
});

// E7: every command loads the policy through loadPolicy, so an unresolvable reference stops each of them (exit 2) before
// it reads or writes anything; no new command or flag
test('E7: decide, dispatch, outcome, status, rate and usage all validate the policy - an unresolvable reference is exit 2 with the reason, and nothing is written', () => {
  const bad = withLine('cc-opus-high', 'outcome: ref-fail fix@T2 accepted 2026-10-18 (trace/outcomes/ref-fail-3.json)');
  const reason = /^route\.mjs: invalid policy: profile cc-opus-high evidence 'outcome: ref-fail fix@T2 accepted 2026-10-18 \(trace\/outcomes\/ref-fail-3\.json\)' cannot be resolved: trace\/outcomes\/ref-fail-3\.json records outcome verification-failed, not accepted\n$/;
  // a task decided and dispatched under a valid policy, so every command has something to act on
  const trace = tmp();
  const good = withLine('cc-opus-high', REF_T2);
  const d = decide(hp5Req('fix', { taskId: 'e7-1', difficultyTier: 'T2' }), { traceDir: trace, policyPath: good });
  assert.equal(cli(['dispatch', 'e7-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--policy', good]).code, 0);
  const before = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const out = writeJson(outcome({ 'task-id': 'e7-1', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }));
  for (const args of [
    ['decide', writeJson(hp5Req('fix', { taskId: 'e7-2', difficultyTier: 'T1' }))],
    ['dispatch', 'e7-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--now', NOW],
    ['outcome', out, '--now', NOW],
    ['status', 'e7-1'],
    ['rate', '--now', NOW],
    ['usage', '--now', NOW]
  ]) {
    const r = cli([...args, '--trace', trace, '--policy', bad]);
    assert.equal(r.code, 2, `${args[0]}: ${r.stderr}`);
    assert.match(r.stderr, reason, args[0]);
  }
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), before, 'nothing appended');
  assert.ok(!existsSync(join(trace, 'qualification-stats.json')), 'rate wrote nothing');
  assert.ok(!existsSync(join(trace, 'decisions', 'e7-2-1.json')) && !existsSync(join(trace, 'outcomes')), 'decide and outcome wrote nothing');
});

// E7: rate keeps proposing from outcomes as it does; a qualify proposal's PROPOSAL line now ends with the typed references
// the lead would paste (one per accepted outcome behind it, as JSON strings for the evidence array), each resolvable
// against the store beside the policy
test('E7: a qualify proposal ends with the typed reference lines the lead would paste - the decision\'s tier when it declares one, bare when it does not - and pasted, they resolve and the proposal is gone', () => {
  // tiered: the three hand-recorded T2 fixes on cc-haiku-high of the tiers D7 test, in a layout with the policy beside trace/
  const dir = tmp();
  const policyPath = archivedPath(dir);
  writeFileSync(policyPath, readFileSync(TIERED_PATH));
  const q = join(dir, 'trace');
  const pol = loadPolicy(policyPath);
  for (const id of ['q-1', 'q-2', 'q-3']) {
    const d = decide(reqFor(pol, 'fix', { taskId: id, difficultyTier: 'T2', now: LATE }), { traceDir: q, policyPath });
    const h = profileOf(pol, 'cc-haiku-high');
    appendFileSync(join(q, 'ledger.jsonl'), `${JSON.stringify({ 'task-id': id, seq: 2, kind: 'dispatch', ts: LATE, profile: `(${h.id}, ${pol.harness.id}, anthropic, ${h.model}, ${h.effort}, ${h.config})`, counters: { 'calls-used': 1, 'calls-limit': 6, 'cash-spent': null, 'cash-cap': null, 'repairs-used': 0, 'repairs-allowed': 1 }, deadline: d.decision.deadline, 'brief-fingerprint': null, detail: 'host deviation: qualification run recorded by hand', 'outcome-ref': null, deviation: true, 'decision-seq': 1 })}\n`);
    recordOutcome(outcome({ 'task-id': id, outcome: 'accepted', 'owner-profile': 'cc-haiku-high', 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: q, policyPath, now: LATE });
  }
  const lines = ['q-1', 'q-2', 'q-3'].map((id) => `outcome: ${id} fix@T2 accepted 2026-10-18 (trace/outcomes/${id}-3.json)`);
  const r = cli(['rate', '--trace', q, '--now', LATE, '--policy', policyPath]);
  assert.equal(r.code, 0, r.stderr);
  const want = `PROPOSAL qualify cc-haiku-high for fix@T2: 3 accepted while unqualified (host deviations: q-1, q-2, q-3); not applied — the lead ratifies by editing host-policy.json; typed evidence to paste: ${lines.map((l) => JSON.stringify(l)).join(', ')}`;
  assert.ok(r.stdout.split('\n').includes(want), r.stdout);
  const doc = JSON.parse(readFileSync(join(q, 'qualification-stats.json'), 'utf8'));
  assert.deepEqual(doc.proposals.map((p) => [p.kind, p.category, p.references]), [['qualify', 'fix@T2', lines]]);
  // pasted (the paste is valid JSON array elements) with the entry the lead would ratify, they resolve and back it
  const pasted = JSON.parse(readFileSync(policyPath, 'utf8'));
  const h = profileOf(pasted, 'cc-haiku-high');
  h['qualified-for'] = h['qualified-for'].map((c) => (c === 'fix' ? 'fix@T2' : c));
  h.evidence.push(...JSON.parse(`[${want.slice(want.indexOf('paste: ') + 'paste: '.length)}]`));
  writeFileSync(policyPath, JSON.stringify(pasted, null, 2));
  assert.ok(loadPolicy(policyPath));
  assert.ok(!rate({ traceDir: q, policyPath, now: LATE }).proposals.some((p) => p.kind === 'qualify'), 'qualified: no proposal');
  // untiered: the hand-recorded build-core runs on cc-fable-high (host-policy-1); the decisions carry no tier, so the lines are bare
  const dir2 = tmp();
  const policy2 = join(dir2, 'host-policy.json');
  writeFileSync(policy2, POLICY_TEXT);
  const t2 = join(dir2, 'trace');
  for (const id of ['u-1', 'u-2', 'u-3']) handQualificationRun(t2, id, 'build-core', 'cc-fable-high', 'accepted');
  const r2 = rate({ traceDir: t2, policyPath: policy2, now: NOW });
  const lines2 = ['u-1', 'u-2', 'u-3'].map((id) => `outcome: ${id} build-core accepted 2026-10-17 (trace/outcomes/${id}-3.json)`);
  assert.ok(r2.text.split('\n').includes(`PROPOSAL qualify cc-fable-high for build-core: 3 accepted while unqualified (host deviations: u-1, u-2, u-3); not applied — the lead ratifies by editing host-policy.json; typed evidence to paste: ${lines2.map((l) => JSON.stringify(l)).join(', ')}`), r2.text);
  const p2 = JSON.parse(POLICY_TEXT);
  profileOf(p2, 'cc-fable-high')['qualified-for'].push('build-core');
  profileOf(p2, 'cc-fable-high').evidence = [...(profileOf(p2, 'cc-fable-high').evidence ?? []), ...lines2];
  writeFileSync(policy2, JSON.stringify(p2, null, 2));
  assert.ok(loadPolicy(policy2));
  // demotion proposals carry no references (nothing to paste)
  assert.ok(rate({ traceDir: frozenTrace(FREEZE_HP3), policyPath: HP3_POLICY_PATH, now: LATE }).proposals.every((p) => p.kind !== 'demote' || p.references === undefined));
});

// deliverable E of sr-policy-6: the README's host-policy-6 qualification table is that policy verbatim (P2-2); pinned to
// the host-policy-6 fixture by sr-policy-7
test('README: the host-policy-6 qualification table matches the host-policy-6 fixture row for row (15 rows), qualified-for in policy order, the three runs\' grades', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('### The table (host-policy-6');
  assert.ok(start >= 0, 'the README carries the host-policy-6 table');
  const section = readme.slice(start, readme.indexOf('\n#', start + 1));
  const rows = section.split('\n').filter((l) => /^\| `cc-/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  assert.equal(rows.length, 15);
  assert.deepEqual(rows.map((r) => r[0]), HP6_POLICY.profiles.map((p) => `\`${p.id}\``), 'one row per profile, in policy order');
  for (const p of HP6_POLICY.profiles) {
    const [, , qual, headroom, run1, run2, run3, refs] = rows.find((r) => r[0] === `\`${p.id}\``);
    assert.equal(qual, p['qualified-for'].join(', ') || 'none', `${p.id} qualified-for`);
    assert.equal(headroom, `${p['headroom-tested'] / 1000}k`, `${p.id} headroom-tested`);
    const grade = (run, cat) => (p.evidence.find((e) => e.startsWith(`calibration-${run}: ${cat} `)) ?? '').split(' ')[2] ?? '-';
    for (const [run, cell] of [[1, run1], [2, run2], [3, run3]]) {
      assert.equal(cell, ['pin-tests', 'fix', 'review'].map((cat) => grade(run, cat) || '-').join(' / '), `${p.id} calibration-${run} grades`);
    }
    // the typed references column: '<task> <category>[@T<k>]' per reference, in evidence order
    const typedRefs = p.evidence.filter((e) => e.startsWith('outcome: ')).map((e) => e.split(' ').slice(1, 3).join(' '));
    assert.equal(refs, typedRefs.join(', ') || '-', `${p.id} references`);
  }
});

const ONBOARD_STATUS = 'Status: **draft proposal, not normative; revision 2 after the independent review of 2026-10-18 (Request Changes on c53cd77).** Nothing in `skills/` is amended by this document. If accepted after independent review (plan §15), the items below would become one additional host-policy validation rule, one new tools path holding the calibration kit, one evidence-folder contract with a CI check, and an additive host-policy field; until then hosts MUST NOT emit or require them.';
test('README: Calibration-first evidence (host-policy-6) - the two forms quoted, resolution, the supported-entry rule, the exemption, prose, the lead\'s table with every typed line, and the routing consequence as decide prints it with the remedy', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const unquote = (s) => s.replace(/\n\s*>\s?/g, ' ').replace(/\s+/g, ' ');
  const start = readme.indexOf('## Calibration-first evidence (host-policy-6)');
  assert.ok(start >= 0, 'the README carries the section');
  const section = readme.slice(start, readme.indexOf('\n## ', start + 1));
  const flat = unquote(section);
  for (const s of [
    '`calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)`',
    '`outcome: <task-id> <category>[@T<k>] accepted <ISO date> (<path>)`',
    ONBOARD_STATUS,
    '`| 1-5 (revision 2) | pending delta review | — | — |`',
    'relative to the policy file\'s directory, never to `--trace`',
    'A PARTIAL or FAIL grade entry supports nothing.',
    '`"evidence": "typed"`',
    'free text supports nothing',
    DROPPED.slice(2),
    'Run 4 gains one T1 host-pack cell for each of `build-core`, `build-tests`, `research-collect` and `docs-mechanical`'
  ]) assert.ok(flat.includes(s), `the section lacks: ${s}`);
  for (const line of [...Object.values(HP6_TABLE).flatMap((t) => t.refs ?? []), HP6_HAIKU_HIGH_LINE]) assert.ok(flat.includes(line), `the section lacks the line ${line}`);
  // the routing consequence: decide's own lines on the host-policy-6 fixture (feature-off derivative)
  for (const [i, [category, over, walked]] of [['build-core', {}, true], ['docs-mechanical', { difficultyTier: 'T1' }, false], ['fix', { difficultyTier: 'T2' }, false]].entries()) {
    const r = cli(['decide', writeJson(hp6Req(category, { taskId: `readme6-${i}`, ...over })), '--trace', tmp(), '--policy', HP6_OFF_PATH]);
    assert.equal(r.code, 0, r.stderr);
    const out = r.stdout.split('\n');
    const pickLine = (k) => out.find((l) => l.startsWith(`${k}:`));
    const profile = pickLine('Profile');
    const pr = HP6_POLICY.profiles.find((p) => profile.includes(`(${p.id},`));
    const head = [pickLine('Difficulty'), pickLine('DifficultyTier'), pickLine('Route'), pr ? profile.replace(pr.model, '<model>') : profile, pickLine('Reservations')].join('\n');
    assert.ok(section.includes(`\n${head}\n`), `${category}: the section lacks\n${head}`);
    if (walked) {
      const walk = out.slice(out.findIndex((l) => l.startsWith('Gate walk')), out.findIndex((l, j) => j > 0 && (l.startsWith('Brief') || l === '')));
      assert.equal(walk.length, 1 + HP6_POLICY.profiles.length);
      assert.ok(section.includes(`\n${walk.join('\n')}\n`), `${category}: the section lacks the gate walk`);
    }
  }
});

test('README: How the onboarding proposal was applied (host-policy-6) names E1-E7; policy findings (host-policy-6); friction items 23 (the lead-direct exemption) and 24 (the reference form carries no tier)', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('### How the onboarding proposal was applied (host-policy-6)');
  assert.ok(start >= 0);
  const applied = readme.slice(start, readme.indexOf('\n### ', start + 1));
  for (const e of ['E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E7']) assert.match(applied, new RegExp(`\\n- \\*\\*${e}\\.\\*\\*`), e);
  const fStart = readme.indexOf('## Policy findings (host-policy-6)');
  assert.ok(fStart >= 0 && fStart < readme.indexOf('## Policy findings (host-policy-5)'), 'the revision-6 findings come first');
  const findings = readme.slice(fStart, readme.indexOf('\n## ', fStart + 1)).replace(/\s+/g, ' ');
  // the next revision's fixture problem and the owner check beyond E1 are on record
  for (const s of ['trace/policies/host-policy-6.json', 'owner-profile']) assert.ok(findings.includes(s), `the findings lack: ${s}`);
  const friction = readme.slice(readme.indexOf('## Friction log for Holdshort upstream'));
  assert.match(friction, /\n23\. \*\*The proposal has no clause for the lead's own profile\.\*\*/);
  assert.match(friction, /\n24\. \*\*The proposal's `outcome:` form carries no tier\.\*\*/);
  const f24 = friction.slice(friction.indexOf('\n24. **')).replace(/\s+/g, ' ');
  assert.ok(f24.includes('`[@T<k>]`'), 'item 24 names the tier this host added');
});

test('ADR-0003: only the archived host-policy-1..5, and host-policy-6 as its frozen copy under trace/policies/, may name the upstream block smartrouter - any other policy carrying it is refused (with or without a holdshort block) instead of binding holdshort: null; the migrated block loads', () => {
  const hp5 = JSON.parse(readFileSync(HP5_OFF_PATH, 'utf8'));
  assert.equal(loadPolicy(HP5_OFF_PATH)['policy-revision'], 'host-policy-5', 'an archived revision still loads');
  for (const policy of [{ ...hp5, 'policy-revision': 'host-policy-6' }, { ...hp5, 'policy-revision': 'host-policy-7', holdshort: hp5.smartrouter }]) {
    const path = writeJson(policy);
    assert.throws(() => loadPolicy(path), (e) => e instanceof RouterError && e.code === 2 && /rename it holdshort \(ADR-0003/.test(e.message), policy['policy-revision']);
  }
  const migrated = Object.fromEntries(Object.entries(hp5).map(([k, v]) => [k === 'smartrouter' ? 'holdshort' : k, v]));
  assert.equal(loadPolicy(writeJson({ ...migrated, 'policy-revision': 'host-policy-6' }))['policy-revision'], 'host-policy-6');
  // host-policy-6 was live at the rename, so every recorded version of it names the block smartrouter: its frozen copy
  // under <root>/trace/policies/ keeps those bytes and loads; the same policy as a live policy has not migrated
  const root = tmp();
  cpSync(join(HERE, 'trace'), join(root, 'trace'), { recursive: true });
  mkdirSync(join(root, 'trace', 'policies'), { recursive: true });
  const unmigrated = Object.fromEntries(Object.entries(HP6_POLICY).map(([k, v]) => [k === 'holdshort' ? 'smartrouter' : k, v]));
  assert.equal(unmigrated['policy-revision'], 'host-policy-6');
  const frozen = join(root, 'trace', 'policies', 'host-policy-6.json');
  writeFileSync(frozen, JSON.stringify(unmigrated));
  const loaded = loadPolicy(frozen);
  assert.deepEqual([loaded['policy-revision'], loaded.holdshort, loaded.smartrouter], ['host-policy-6', undefined, HP6_POLICY.holdshort]);
  const refused = [join(root, 'host-policy.json'), join(root, 'trace', 'policies', 'host-policy-7.json')];
  writeFileSync(refused[0], JSON.stringify(unmigrated));
  writeFileSync(refused[1], JSON.stringify({ ...unmigrated, 'policy-revision': 'host-policy-7' }));
  for (const path of refused) assert.throws(() => loadPolicy(path), (e) => e instanceof RouterError && e.code === 2 && /rename it holdshort \(ADR-0003/.test(e.message), path);
});

// ---------------------------------------------------------------------------------------------
// host-policy-7 (unit sr-policy-7): rate reads a calibration task object's category and the gate task (G2-G3), revision 6
// frozen as a fixture (G1), no routing change (G4); the host-policy-6 assertions above run on the host-policy-6 fixture
// ---------------------------------------------------------------------------------------------
// the live policy's bytes when sr-policy-7 started (the digest the run-4 decisions made under revision 6 bind)
const HP6_SHA256 = '4dfbb06370cbd8271cb18328dbd9c779b5bcf012ea437bdbab536a1b1b6c7f61';
// G4: the Holdshort main commit sr-policy-7 starts from (git merge-base of its branch and origin/main)
const HP7_HOLDSHORT_REVISION = '1f832be';
const FETCHPROOF_DESCRIPTION = 'Fetchproof (formerly Research-Kit) collection and brief';

test('fixture (G1): trace/policies/host-policy-6.json is the live policy as sr-policy-7 started from it (sha256 4dfbb063...), the renamed upstream block holdshort; it loads from trace/policies/ with its typed references resolved against the root', () => {
  assert.ok(existsSync(HP6_POLICY_PATH), 'the host-policy-6 fixture exists');
  const bytes = readFileSync(HP6_POLICY_PATH);
  assert.equal(createHash('sha256').update(bytes).digest('hex'), HP6_SHA256);
  const raw = JSON.parse(bytes);
  assert.deepEqual([raw['policy-revision'], raw.evidence, raw.request, raw.smartrouter, raw.holdshort.revision], ['host-policy-6', 'typed', undefined, undefined, 'fbe7bca'], 'a policy, never a decision; post-rename bytes');
  const loaded = loadPolicy(HP6_POLICY_PATH);
  assert.equal(loaded['policy-revision'], 'host-policy-6');
  assert.ok(loaded.profiles.some((p) => p.evidence.some((e) => e.startsWith('outcome: '))), 'its typed references resolved');
  // any sr-policy-7 decision file on the branch binds the fixture's bytes (the lead's decision is recorded at integration)
  for (const f of readdirSync(join(HERE, 'trace', 'decisions')).filter((n) => /^sr-policy-7-\d+\.json$/.test(n))) {
    const bound = JSON.parse(readFileSync(join(HERE, 'trace', 'decisions', f), 'utf8')).bindings;
    assert.deepEqual([bound['policy-revision'], bound['policy-sha256']], ['host-policy-6', HP6_SHA256], f);
  }
});

test('host-policy-7 (G4, the fixture since host-policy-8): revision 6 plus "policy-revision": "host-policy-7", holdshort.revision at the unit\'s Holdshort main commit, and the research-collect description of the Fetchproof rename; nothing else changes, and the frozen host-policy-1..6 keep the old text', () => {
  const raw = JSON.parse(readFileSync(HP7_POLICY_PATH, 'utf8'));
  const want = structuredClone(HP6_POLICY);
  want['policy-revision'] = 'host-policy-7';
  want.holdshort.revision = HP7_HOLDSHORT_REVISION;
  want.categories['research-collect'].description = FETCHPROOF_DESCRIPTION;
  assert.deepEqual(raw, want);
  assert.deepEqual(Object.keys(raw), Object.keys(HP6_POLICY), 'the top-level keys in revision 6\'s order');
  assert.deepEqual(Object.keys(raw.categories), Object.keys(HP6_POLICY.categories));
  assert.equal(loadPolicy(HP7_POLICY_PATH)['policy-revision'], 'host-policy-7');
  for (let n = 1; n <= 6; n += 1) {
    const frozen = JSON.parse(readFileSync(join(HERE, 'trace', 'policies', `host-policy-${n}.json`), 'utf8'));
    if (frozen.categories['research-collect']) assert.equal(frozen.categories['research-collect'].description, 'Research-Kit collection and brief', `host-policy-${n}`);
  }
});

test('host-policy-7 routing (G4, the fixture since host-policy-8): every decide assertion of the revision-6 routing test holds on revision 7, and computeDecision on revision 7 equals revision 6\'s for every category at every declared tier and at the direct threshold', () => {
  hp6Routing(HP7_OFF_PATH, 'host-policy-7');
  const live = loadPolicy(HP7_OFF_PATH);
  const hp6 = loadPolicy(HP6_OFF_PATH);
  const outcome = (policy, category, over) => {
    try { return computeDecision(reqFor(policy, category, over), policy, []); } catch (e) { return { threw: e.message }; }
  };
  let compared = 0;
  for (const category of Object.keys(hp6.categories)) {
    for (const over of [{}, { difficultyTier: 'T1' }, { difficultyTier: 'T2' }, { difficultyTier: 'T3' }, { estimatedTokens: 15000 }, { estimatedTokens: 15000, difficultyTier: 'T1' }, { estimatedTokens: 250000 }]) {
      assert.deepEqual(outcome(live, category, over), outcome(hp6, category, over), `${category} ${JSON.stringify(over)}`);
      compared += 1;
    }
  }
  assert.equal(compared, 56, 'eight categories, seven requests each');
});

// G2's positional fallback: the CALIBRATION lines of the committed runs 1-3 (no task object carries a category) as
// revision 6's adapter printed them, before rate read a category (captured at ad8a0f3 on the live policy; the same
// lines on the host-policy-3..6 fixtures; host-policy-1 and -2 hold fewer profiles, so their lines are pinned by digest)
const RUNS_1_3_LINES = [
  'CALIBRATION cc-fable-high pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-high fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-high review: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-max review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)',
  'CALIBRATION cc-fable-medium pin-tests: 2 pass, 0 partial, 1 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-medium fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-medium review: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-xhigh pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-xhigh fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-fable-xhigh review: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-high pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-high fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-high review: 1 pass, 0 partial, 2 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-low pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-low fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-low review: 1 pass, 0 partial, 2 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-medium pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-medium fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-haiku-medium review: 1 pass, 0 partial, 2 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-high pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-high fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-high review: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-max review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)',
  'CALIBRATION cc-opus-medium pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-medium fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-medium review: 2 pass, 0 partial, 1 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-xhigh pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-xhigh fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-opus-xhigh review: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-high pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-high fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-high review: 2 pass, 0 partial, 1 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-low pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-low fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-low review: 2 pass, 1 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-medium pin-tests: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-medium fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-medium review: 2 pass, 0 partial, 1 fail (calibration-1, calibration-2, calibration-3)',
  'CALIBRATION cc-sonnet-xhigh review: 2 pass, 0 partial, 0 fail (calibration-2, calibration-3)'
];
const RUNS_1_3_DIGESTS = {
  'host-policy-1': { lines: '68fbf1519d110833afa4e8449ce9accccc3f0d02217f7df9be499e66420e8dc3', doc: '23890a406e362991fa4ac8debfe494a3d55451f95deb167223c059804fb7aad4' },
  'host-policy-2': { lines: '19960544705a380ba8e39d0975c01deb9d6f6036a93355e2d88ff06926bb3eaa', doc: 'b3c451a6d619bffacab2fa72f13337e4065a80d15dc65937cbff579f29581a7b' },
  live: { lines: '57275fe2d772f809ef0bbdc096735db9fe2f2ac468932c863b03b92755278ff0', doc: '56c0a7a5eff5781a1abffb90e0074ab56d5a1387f1dbd3d62fdabbbe92f00083' }
};
const committedRuns13 = () => {
  const t = tmp();
  for (const n of [1, 2, 3]) cpSync(join(HERE, 'trace', `calibration-${n}`), join(t, `calibration-${n}`), { recursive: true });
  return t;
};
const sha = (s) => createHash('sha256').update(s).digest('hex');
const calibrationOf = (r) => r.text.split('\n').filter((l) => l.startsWith('CALIBRATION '));

test('rate (G2, positional fallback): the committed runs 1-3 carry no category, and their CALIBRATION lines and the stats file\'s calibration section are byte-equal to revision 6\'s adapter on the live policy and every frozen revision', () => {
  for (const n of [1, 2, 3]) {
    const obs = JSON.parse(readFileSync(join(HERE, 'trace', `calibration-${n}`, 'observations.json'), 'utf8'));
    for (const [key, o] of Object.entries(obs)) {
      for (const task of ['pin', 'fix', 'gate', 'review', 'review-grade']) assert.equal(o[task]?.category, undefined, `calibration-${n} ${key} ${task}`);
    }
  }
  for (const [name, path] of [1, 2, 3, 4, 5, 6, 7, 8].map((n) => [`host-policy-${n}`, join(HERE, 'trace', 'policies', `host-policy-${n}.json`)])) {
    const trace = committedRuns13();
    const lines = calibrationOf(rate({ traceDir: trace, policyPath: path, now: NOW }));
    const want = RUNS_1_3_DIGESTS[name] ?? RUNS_1_3_DIGESTS.live;
    if (!RUNS_1_3_DIGESTS[name]) assert.deepEqual(lines, RUNS_1_3_LINES, name);
    assert.equal(sha(lines.join('\n')), want.lines, `${name} lines`);
    const doc = JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8')).calibration;
    assert.equal(sha(JSON.stringify(doc)), want.doc, `${name} calibration section`);
  }
  // the live policy (host-policy-9) re-binds the fable profiles to claude-fable-5-2: runs 1-3's fable cells ran
  // claude-fable-5-1 and print under their protocol key; every other line is revision 8's
  const lines9 = calibrationOf(rate({ traceDir: committedRuns13(), policyPath: COMMITTED_POLICY_PATH, now: NOW }));
  const unbound = (l) => l.replace(/^CALIBRATION cc-(fable-[a-z]+) /, 'CALIBRATION $1 (no policy profile) ');
  assert.deepEqual([...lines9].sort(), RUNS_1_3_LINES.map(unbound).sort());
  assert.ok(RUNS_1_3_LINES.some((l) => l.startsWith('CALIBRATION cc-fable-')) && !lines9.some((l) => l.startsWith('CALIBRATION cc-fable-')));
});

// a run-4 observation as the kit writes it (tools/calibration/observations.py, K1): each task object, and review-grade
// for the review, carries its tier and, where the manifest names one, its category; the gate task object too
const run4Obs = (over = {}) => {
  const o = CAL3['haiku-high'];
  return { 'haiku-high': { profile: 'haiku-high', pin: { ...o.pin, tier: 'T1', category: 'build-tests' }, fix: { ...o.fix, tier: 'T2', category: 'build-core' }, review: o.review, 'review-grade': { ...o['review-grade'], result: 'PASS', tier: 'T2', category: 'review' }, gate: { score: true, tier: 'T1', category: 'docs-mechanical', gateExit: 0 }, usage: o.usage, ...over } };
};

test('rate (G2, FU-4): a task object\'s category counts its grade under that category - pin, fix and gate from the task object, the review from review-grade (with its tier); the lines of the fixed three come first, then the policy\'s other categories in policy order', () => {
  // on host-policy-8 (the fable profiles name claude-fable-5-1, as runs 1-3 ran), so runs 1-3 print as RUNS_1_3_LINES
  const r = rate({ traceDir: calibrationTrace([run4Obs()]), policyPath: HP8_POLICY_PATH, now: NOW });
  assert.deepEqual(calibrationOf(r), [
    'CALIBRATION cc-haiku-high review@T2: 1 pass, 0 partial, 0 fail (calibration-1)',
    'CALIBRATION cc-haiku-high build-core@T2: 1 pass, 0 partial, 0 fail (calibration-1)',
    'CALIBRATION cc-haiku-high build-tests: 1 pass, 0 partial, 0 fail (calibration-1)',
    'CALIBRATION cc-haiku-high docs-mechanical: 1 pass, 0 partial, 0 fail (calibration-1)'
  ]);
  assert.deepEqual(Object.keys(r.stats.calibration.profiles['cc-haiku-high']).sort(), ['build-core@T2', 'build-tests', 'docs-mechanical', 'review@T2']);
  // the review's category is review-grade's; the candidate's review object is the fallback, as for the tier (RP7-3)
  const onVerdict = run4Obs({ review: { ...CAL3['haiku-high'].review, category: 'fix' }, 'review-grade': { ...CAL3['haiku-high']['review-grade'], result: 'PASS' } });
  assert.ok(calibrationOf(rate({ traceDir: calibrationTrace([onVerdict]), policyPath: HP8_POLICY_PATH, now: NOW })).includes('CALIBRATION cc-haiku-high fix: 1 pass, 0 partial, 0 fail (calibration-1)'));
  const onBoth = run4Obs({ review: { ...CAL3['haiku-high'].review, category: 'fix' } });
  assert.ok(calibrationOf(rate({ traceDir: calibrationTrace([onBoth]), policyPath: HP8_POLICY_PATH, now: NOW })).includes('CALIBRATION cc-haiku-high review@T2: 1 pass, 0 partial, 0 fail (calibration-1)'), 'review-grade\'s category first');
  // after runs 1-3: a category the fixed mapping also names merges with the positional counts; ungraded and failed
  // grades count under the task object's category as they do positionally
  const named = run4Obs({ pin: { ...CAL3['haiku-high'].pin, category: 'pin-tests' }, fix: { ...CAL3['haiku-high'].fix, score: null, category: 'build-core' }, gate: { score: false, tier: 'T2', category: 'build-core' } });
  const all = calibrationOf(rate({ traceDir: calibrationTrace([CAL1, CAL2, CAL3, named]), policyPath: HP8_POLICY_PATH, now: NOW }));
  const mine = all.filter((l) => l.startsWith('CALIBRATION cc-haiku-high '));
  assert.deepEqual(mine, [
    'CALIBRATION cc-haiku-high pin-tests: 4 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3, calibration-4)',
    'CALIBRATION cc-haiku-high fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)',
    `CALIBRATION cc-haiku-high review: ${all.find((l) => l.startsWith('CALIBRATION cc-haiku-high review:')).split(': ')[1]}`,
    'CALIBRATION cc-haiku-high review@T2: 1 pass, 0 partial, 0 fail (calibration-4)',
    'CALIBRATION cc-haiku-high build-core: 0 pass, 0 partial, 0 fail, 1 ungraded (calibration-4)',
    'CALIBRATION cc-haiku-high build-core@T2: 0 pass, 0 partial, 1 fail (calibration-4)'
  ]);
  assert.deepEqual(all.filter((l) => !l.startsWith('CALIBRATION cc-haiku-high ')), RUNS_1_3_LINES.filter((l) => !l.startsWith('CALIBRATION cc-haiku-high ')), 'every other profile prints runs 1-3 unchanged');
  assert.deepEqual(r.proposals, [], 'calibration counts never propose');
});

test('rate (G2): a task object\'s category the policy does not define, or a non-string one, refuses the run (exit 4) naming the observation and the key - pin, fix, gate and review-grade; nothing is written', () => {
  const o = CAL3['haiku-high'];
  const cases = [];
  for (const bad of ['astrology', 'pin', 'Fix', '', 7, null, ['fix'], { id: 'fix' }, true]) {
    cases.push(['pin', run4Obs({ pin: { ...o.pin, category: bad } }), bad]);
    cases.push(['fix', run4Obs({ fix: { ...o.fix, category: bad } }), bad]);
    cases.push(['gate', run4Obs({ gate: { score: true, tier: 'T1', category: bad } }), bad]);
    cases.push(['review-grade', run4Obs({ 'review-grade': { ...o['review-grade'], category: bad } }), bad]);
  }
  for (const [task, obs, bad] of cases) {
    const trace = calibrationTrace([obs]);
    const what = typeof bad === 'string' ? `is not a category of the policy` : 'is not a string';
    assert.throws(() => rate({ traceDir: trace, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message === `calibration-1/observations.json: observation "haiku-high" ${task}.category ${JSON.stringify(bad)} ${what}; refusing to rate (${join(trace, 'calibration-1', 'observations.json')})`, `${task} ${JSON.stringify(bad)}`);
    assert.equal(existsSync(join(trace, 'qualification-stats.json')), false, `${task} ${JSON.stringify(bad)}: nothing written`);
  }
  // the CLI: exit 4, the message on stderr
  const trace = calibrationTrace([run4Obs({ fix: { ...o.fix, category: 'astrology' } })]);
  const r = cli(['rate', '--trace', trace, '--now', NOW, '--policy', COMMITTED_POLICY_PATH]);
  assert.equal(r.code, 4, r.stderr);
  assert.match(r.stderr, /^route\.mjs: calibration-1\/observations\.json: observation "haiku-high" fix\.category "astrology" is not a category of the policy; refusing to rate /);
  // the categories are the policy's own: host-policy-1 has no pin-tests, so a pin task object naming it is refused
  // there, while the positional mapping (no category) still counts pin-tests, as it always has
  const pinNamed = run4Obs({ pin: { ...o.pin, category: 'pin-tests' }, fix: { ...o.fix, category: 'fix' }, gate: null });
  assert.throws(() => rate({ traceDir: calibrationTrace([pinNamed]), policyPath: POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && /observation "haiku-high" pin\.category "pin-tests" is not a category of the policy/.test(e.message));
  const { category: _c, ...pinBare } = pinNamed['haiku-high'].pin;
  assert.ok(calibrationOf(rate({ traceDir: calibrationTrace([{ 'haiku-high': { ...pinNamed['haiku-high'], pin: pinBare } }]), policyPath: POLICY_PATH, now: NOW })).some((l) => / pin-tests: 1 pass/.test(l)));
});

test('rate (G2): a gate task object is read like pin and fix - score true/false/null, its tier - and must name its category: a gate with none refuses the run (exit 4); a gate that was not run (null) counts nothing', () => {
  const trace = calibrationTrace([run4Obs({ gate: { score: true, tier: 'T1' } })]);
  assert.throws(() => rate({ traceDir: trace, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message === `calibration-1/observations.json: observation "haiku-high" gate.category is absent: a gate task object names its category (no positional mapping); refusing to rate (${join(trace, 'calibration-1', 'observations.json')})`);
  assert.equal(existsSync(join(trace, 'qualification-stats.json')), false);
  const lines = (gate) => calibrationOf(rate({ traceDir: calibrationTrace([run4Obs({ gate })]), policyPath: COMMITTED_POLICY_PATH, now: NOW })).filter((l) => l.includes(' docs-mechanical'));
  assert.deepEqual(lines(null), []);
  assert.deepEqual(lines({ score: false, tier: 'T1', category: 'docs-mechanical' }), ['CALIBRATION cc-haiku-high docs-mechanical: 0 pass, 0 partial, 1 fail (calibration-1)']);
  assert.deepEqual(lines({ score: null, tier: 'T1', category: 'docs-mechanical', ungraded: 'no grade file' }), ['CALIBRATION cc-haiku-high docs-mechanical: 0 pass, 0 partial, 0 fail, 1 ungraded (calibration-1)']);
  assert.deepEqual(lines({ score: true, tier: 'T3', category: 'docs-mechanical' }), ['CALIBRATION cc-haiku-high docs-mechanical@T3: 1 pass, 0 partial, 0 fail (calibration-1)']);
  const badTier = calibrationTrace([run4Obs({ gate: { score: true, tier: 'T4', category: 'docs-mechanical' } })]);
  assert.throws(() => rate({ traceDir: badTier, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message.includes('observation "haiku-high" gate tier "T4" is not T1, T2 or T3'));
  // the review's tier is review-grade's (where the kit writes it); a bad one refuses as pin's and fix's do
  const badReview = calibrationTrace([run4Obs({ 'review-grade': { ...CAL3['haiku-high']['review-grade'], tier: 'T9', category: 'review' } })]);
  assert.throws(() => rate({ traceDir: badReview, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message.includes('observation "haiku-high" review tier "T9" is not T1, T2 or T3'));
});

test('rate (RP7-3): a category on the candidate\'s review object, the review\'s fallback when review-grade carries none, is validated like the others - an undefined or non-string one refuses the run (exit 4), nothing written', () => {
  const o = CAL3['haiku-high'];
  for (const bad of ['nope', 7, null, ['review']]) {
    const trace = calibrationTrace([run4Obs({ review: { ...o.review, category: bad, tier: 'T2' }, 'review-grade': { ...o['review-grade'], result: 'PASS' } })]);
    const what = typeof bad === 'string' ? 'is not a category of the policy' : 'is not a string';
    assert.throws(() => rate({ traceDir: trace, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message === `calibration-1/observations.json: observation "haiku-high" review.category ${JSON.stringify(bad)} ${what}; refusing to rate (${join(trace, 'calibration-1', 'observations.json')})`, JSON.stringify(bad));
    assert.equal(existsSync(join(trace, 'qualification-stats.json')), false, `${JSON.stringify(bad)}: nothing written`);
  }
  const trace = calibrationTrace([run4Obs({ review: { ...o.review, category: 'nope', tier: 'T2' }, 'review-grade': { ...o['review-grade'], result: 'PASS' } })]);
  const r = cli(['rate', '--trace', trace, '--now', NOW, '--policy', COMMITTED_POLICY_PATH]);
  assert.equal(r.code, 4, r.stderr);
  assert.match(r.stderr, /observation "haiku-high" review\.category "nope" is not a category of the policy; refusing to rate /);
});

test('rate (RP7-4): a pin, fix or gate that is neither a task object nor null refuses the run (exit 4) naming the observation and the key; nothing is written', () => {
  for (const key of ['gate', 'pin', 'fix']) {
    for (const bad of [true, false, 'PASS', ['x'], 1]) {
      const trace = calibrationTrace([run4Obs({ [key]: bad })]);
      assert.throws(() => rate({ traceDir: trace, policyPath: COMMITTED_POLICY_PATH, now: NOW }), (e) => e instanceof RouterError && e.code === 4 && e.message === `calibration-1/observations.json: observation "haiku-high" ${key} ${JSON.stringify(bad)} is not a task object (an object, or null when the task was not run); refusing to rate (${join(trace, 'calibration-1', 'observations.json')})`, `${key} ${JSON.stringify(bad)}`);
      assert.equal(existsSync(join(trace, 'qualification-stats.json')), false, `${key} ${JSON.stringify(bad)}: nothing written`);
    }
  }
  const trace = calibrationTrace([run4Obs({ gate: true })]);
  const r = cli(['rate', '--trace', trace, '--now', NOW, '--policy', COMMITTED_POLICY_PATH]);
  assert.equal(r.code, 4, r.stderr);
  assert.match(r.stderr, /observation "haiku-high" gate true is not a task object/);
  // null and absent still count nothing
  for (const over of [{ gate: null }, { gate: undefined }]) {
    assert.ok(!calibrationOf(rate({ traceDir: calibrationTrace([run4Obs(over)]), policyPath: COMMITTED_POLICY_PATH, now: NOW })).some((l) => l.includes('docs-mechanical')));
  }
});

test('G3: the grade entry form is unchanged - a policy may cite calibration-5: build-core PASS (n=1), and under "evidence": "typed" that PASS entry supports a qualified-for build-core at its tier (E2); PARTIAL or FAIL supports nothing', () => {
  // on the revision-7 fixture, which cites no run-4 entry (revision 8 already carries calibration-5: build-core PASS)
  const with_ = (entries, qual) => {
    const p = JSON.parse(readFileSync(HP7_OFF_PATH, 'utf8'));
    const pr = profileOf(p, 'cc-haiku-high');
    pr.evidence.push(...entries);
    pr['qualified-for'].push(qual);
    const path = archivedPath(LIVE_OFF_DIR, `host-policy-g3-${refN += 1}.json`);
    writeFileSync(path, policyJson(p));
    return path;
  };
  assert.ok(loadPolicy(with_(['calibration-5: build-core PASS (n=1)'], 'build-core')));
  assert.ok(loadPolicy(with_(['calibration-5: build-core@T2 PASS (n=1)'], 'build-core@T2')));
  exit2(() => loadPolicy(with_(['calibration-5: build-core PARTIAL (n=1)'], 'build-core')), unsupported('cc-haiku-high', 'build-core', 'build-core', 'T1'));
  exit2(() => loadPolicy(with_(['calibration-5: build-core PASS (n=1)'], 'build-core@T2')), unsupported('cc-haiku-high', 'build-core@T2', 'build-core', 'T2'));
  // and rate prints the count that entry records, in the same category spelling
  const r = rate({ traceDir: calibrationTrace([run4Obs()]), policyPath: COMMITTED_POLICY_PATH, now: NOW });
  assert.ok(calibrationOf(r).includes('CALIBRATION cc-haiku-high build-core@T2: 1 pass, 0 partial, 0 fail (calibration-1)'));
});

// G5-G6: the README carries the revision-7 section, the applied decisions, the fixture row and the head paragraph
test('README (G6): the head says the adapter is live in Holdshort hosts/claude-code/ for Holdshort\'s own runs, its ledger and trace beside it and the run folders under docs/orchestration/; MoonAliza is the host packs\' subject, read from a clone, not where it runs; pinned at the revision-7 binding', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const head = readme.slice(readme.indexOf('\n\n') + 2, readme.indexOf('\n\n', readme.indexOf('\n\n') + 2)).replace(/\s+/g, ' ');
  for (const s of [
    `(pinned at \`${HP7_HOLDSHORT_REVISION}\` since host-policy-7, skill 3.0.0; \`fbe7bca\` before)`,
    'It is live here, in Holdshort\'s `hosts/claude-code/`, for Holdshort\'s own runs:',
    'its Outcome Ledger and trace sit beside it (`trace/`), and the run folders are under `docs/orchestration/`.',
    'MoonAliza is the subject of the host packs, which read it from a clone; the adapter does not run there.'
  ]) assert.ok(head.includes(s), `the head paragraph lacks: ${s}`);
  assert.ok(!/MoonAliza build process/.test(readme.split('\n')[0]), 'the title no longer names MoonAliza as the host');
  // the file table: the current revision (host-policy-10 since its ratification) and the revision-6 fixture row with its digest
  assert.ok(readme.includes('Current revision: `host-policy-10`'));
  const row = readme.split('\n').find((l) => l.startsWith('| `trace/policies/host-policy-6.json` |'));
  assert.ok(row, 'the fixture row');
  assert.ok(row.includes(`(sha256 \`${HP6_SHA256.slice(0, 8)}...\`)`) && row.includes('never edited'), row);
});

test('README (G5): Calibration task categories (host-policy-7) - the fixed mapping, the category on pin, fix and gate and on review-grade, each refusal as rate prints it, the gate rule, the line order, the unchanged grade entry, no routing change; G1-G6 applied; policy findings (host-policy-7)', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('## Calibration task categories (host-policy-7)');
  assert.ok(start >= 0 && start > readme.indexOf('## Calibration-first evidence (host-policy-6)') && start < readme.indexOf('## Qualification table'), 'the section, after revision 6\'s');
  const section = readme.slice(start, readme.indexOf('\n## ', start + 1));
  const flat = section.replace(/\s+/g, ' ');
  // each refusal quoted as rate prints it, from a real run
  const o = CAL3['haiku-high'];
  const message = (obs) => { try { rate({ traceDir: calibrationTrace([obs]), policyPath: COMMITTED_POLICY_PATH, now: NOW }); } catch (e) { return e.message.replace(/ \(\/.*\)$/, ' (<path>)'); } return null; };
  for (const m of [
    message(run4Obs({ pin: { ...o.pin, category: 'astrology' } })),
    message(run4Obs({ 'review-grade': { ...o['review-grade'], category: 7 } })),
    message(run4Obs({ gate: { score: true, tier: 'T1' } })),
    message(run4Obs({ review: { ...o.review, category: 'nope' }, 'review-grade': { ...o['review-grade'], result: 'PASS' } })),
    message(run4Obs({ gate: true }))
  ]) {
    assert.ok(m, 'rate refused');
    assert.ok(section.includes(`\`${m}\``), `the section lacks the refusal ${m}`);
  }
  for (const s of [
    'pin to `pin-tests`, fix to `fix`, review to `review`',
    '`pin`, `fix` and `gate` task objects',
    '`review-grade`',
    'a non-string one',
    'never a silent fallback',
    'A gate task object has no fixed mapping',
    'then the policy\'s other categories in policy order',
    '`calibration-<n>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<k>)`',
    '`calibration-5: build-core PASS (n=1)`',
    'No routing change',
    'byte for byte'
  ]) assert.ok(flat.includes(s), `the section lacks: ${s}`);
  const applied = readme.slice(readme.indexOf('### How the policy-7 brief was applied (host-policy-7)'));
  assert.ok(readme.includes('### How the policy-7 brief was applied (host-policy-7)'));
  for (const g of ['G1', 'G2', 'G3', 'G4', 'G5', 'G6']) assert.match(applied.slice(0, applied.indexOf('\n## ')), new RegExp(`\\n- \\*\\*${g}\\.\\*\\*`), g);
  assert.ok(applied.slice(0, applied.indexOf('\n## ')).replace(/\s+/g, ' ').includes(`"${FETCHPROOF_DESCRIPTION}"`), 'G4 quotes the new description');
  const fStart = readme.indexOf('## Policy findings (host-policy-7)');
  assert.ok(fStart >= 0 && fStart < readme.indexOf('## Policy findings (host-policy-6)'), 'the revision-7 findings come first');
});

// ---------------------------------------------------------------------------------------------
// host-policy-8 (the run-4 ratification, LAUNCH.md section 5 step 8): revision 7 frozen as a fixture (H1), calibration
// run 4's grade entries (H2), the qualified-for changes rules 1-2 allow and the ones rules 2 and 5.3 withhold (H3), the
// fable cells attributed to no profile (H4), the headroom raises (H5); the host-policy-7 assertions above run on the
// host-policy-7 fixture
// ---------------------------------------------------------------------------------------------
// the live policy's bytes when the ratification started (revision 7 as merged)
const HP7_SHA256 = '9ed522257f8d858fd6d00756026833a2323d7a6b9bf66f74cba607a5455fa2eb';
// run 4's runs as committed: the trace folder, its run id, the evidence folder (D-1: stage 4a's first run is not one)
const RUN4 = [
  { n: 4, run: 'wf_6ce5465a-ba1', what: 'fix@T3', note: 'run 4 stage 4a re-run (D-1), one sealed install per cell' },
  { n: 5, run: 'wf_4569da52-d18', what: 'build-core', note: 'run 4 T1 host-pack fix case moonaliza-t1-build-core, one sealed install per cell' },
  { n: 6, run: 'wf_ddeefeb5-a5c', what: 'build-tests', note: 'run 4 T1 host-pack pin case with three single-rule mutants, moonaliza-t1-build-tests, one sealed install per cell' },
  { n: 7, run: 'wf_200e8ad5-5f2', what: 'research-collect', note: 'run 4 T1 host-pack gate case moonaliza-t1-research-collect, closed from the cached corpus (nothing collected)' },
  { n: 8, run: 'wf_d2f6a519-7ac', what: 'docs-mechanical', note: 'run 4 T1 host-pack gate case moonaliza-t1-docs-mechanical, each report read before its grade was used, as LAUNCH section 5 step 2 requires (commit 03de14e)' }
];
const INVALID_4A = 'wf_b034499b-fee';
const runIdLine = (r) => `${r.run} (calibration-${r.n}): ${r.what} graded in trace/calibration-${r.n}/ (results-table.md, observations.json); ${r.note}`;
const HP8_HAIKU_LOW_C4 = `${runIdLine(RUN4[0])}; the agent's structured return failed the harness's schema check (usage state error, no self-report), and its committed fix was graded mechanically like every other cell`;
const HP8_HAIKU_LOW_DEMOTION = 'fix@T3 PASS 2026-11-29 (calibration-4): one of the two later passes the 2026-10-18 demotion needs, at T3 (rule 5.4); not a re-qualification';
// review fix 1: rate's sr-pack-4a headroom proposal stays unapplied (it is not run-4 evidence, and it would open
// 1492000-2650999-token requests to cc-opus-high: the owner's decision, RUN.md open items)
const SR_PACK_4A_PROPOSAL = 'PROPOSAL profiles.cc-opus-high.headroom-tested: 1492000 -> 2651000 (accepted outcome sr-pack-4a completed 2650686 tokens); not applied — the lead ratifies by editing host-policy.json';
// amendment A1 (the owner's decision of 2026-11-30): the sr-pack-4a raise applied to host-policy-8 in place, as the
// sr-kit and sr-evidence raises amended revision 6 (1a26f46) and sr-policy-3's amended revision 3: headroom-tested
// 1492000 -> 2651000 and one ratification line closing cc-opus-high's evidence; "policy-revision" stays host-policy-8
const SR_PACK_4A_RATIFIED = 'sr-pack-4a outcome accepted 2026-11-01T05:51:39.114Z: 2650686 tokens completed (trace/outcomes/sr-pack-4a-3.json; the outcome notes call the count a lower bound); rate proposed headroom-tested 1492000 -> 2651000, approved by the owner 2026-11-30 and applied as amendment A1 to host-policy-8 (largest completed run, rounded up, never lowered); requests of 1492000-2650999 tokens, blocked before, now route to this profile';
// the live policy's bytes as host-policy-8 was ratified (b946040), before amendment A1
const HP8_RATIFIED_SHA256 = '5ebf7a86bb33e0b33926aae93e50d7e0d5d93f38afcb1bb5869cb8d919427996';
// the ratified bytes, recovered from the live file by undoing A1's two edits exactly (the evidence line, the figure)
const unamendA1 = (text) => text.replace(`,\n    ${JSON.stringify(SR_PACK_4A_RATIFIED)}`, '').replace('"headroom-tested": 2651000,', '"headroom-tested": 1492000,');
// what A1 moves, from a sweep of the ratified revision 8 against the amended one: requests of 1492000-2650999 tokens,
// blocked before, to cc-opus-high wherever it holds the (category, tier) - build-ui at every tier, undeclared included
// (it reads T2), fix declared T1 or T2, and review, build-tests, research-collect, docs-mechanical and pin-tests declared T1
const A1_MOVES = (category, tier, t) => t >= 1492000 && t < 2651000 && (category === 'build-ui' || (category === 'fix' && ['T1', 'T2'].includes(tier)) || (tier === 'T1' && ['review', 'build-tests', 'research-collect', 'docs-mechanical', 'pin-tests'].includes(category)));
// review fix 6: the run-4 fable cells ran claude-fable-5-2, calibrations 1-3 ran claude-fable-5-1, so the alias now
// launches 5-2; the three delegate fable profiles are held with qualified-at null (Gate 2 refuses them, deviation included)
const FABLE_HOLD = 'held 2026-11-29: qualified-at set to null, so Gate 2 refuses every dispatch to this profile, deviation included, until the lead re-binds it to claude-fable-5-2 with evidence and a price row, or pins claude-fable-5-1; calibration-1..3 ran claude-fable-5-1 and the run-4 fable cells (calibration-4) claude-fable-5-2, so the fable alias now launches 5-2; qualified 2026-10-18 before the hold';
const FABLE_HELD = ['cc-fable-max', 'cc-fable-high', 'cc-fable-medium'];
const T1_LINES = RUN4.slice(1).flatMap((r) => [runIdLine(r), `calibration-${r.n}: ${r.what} PASS (n=1)`]);
const headroomNote = (tokens) => `; headroom-tested is its largest completed run (${tokens} tokens) rounded up to the next thousand`;
// the lead's table for revision 8: per profile, what is appended to revision 7's evidence and every field that changes
const HP8_TABLE = {
  'cc-haiku-low': { add: [HP8_HAIKU_LOW_C4, 'calibration-4: fix@T3 PASS (n=1)', HP8_HAIKU_LOW_DEMOTION] },
  'cc-haiku-medium': { add: [`${runIdLine(RUN4[0])}${headroomNote(186534)}`, 'calibration-4: fix@T3 PASS (n=1)'], set: { 'headroom-tested': 187000 } },
  'cc-haiku-high': { add: [runIdLine(RUN4[0]), 'calibration-4: fix@T3 PASS (n=1)', ...T1_LINES], set: { 'qualified-for': ['build-tests', 'fix', 'research-collect', 'docs-mechanical', 'pin-tests'], 'qualified-at': '2026-11-29', reviewer: 'host-declared (lead) from calibration-1 to calibration-8 grades' } },
  'cc-sonnet-low': { add: [`${runIdLine(RUN4[0])}${headroomNote(127649)}`, 'calibration-4: fix@T3 PASS (n=1)'], set: { 'headroom-tested': 128000 } },
  'cc-sonnet-medium': { add: [`${runIdLine(RUN4[0])}${headroomNote(136786)}`, 'calibration-4: fix@T3 PASS (n=1)'], set: { 'headroom-tested': 137000 } },
  'cc-sonnet-high': { add: [runIdLine(RUN4[0]), 'calibration-4: fix@T3 PASS (n=1)', ...T1_LINES], set: { 'qualified-for': ['build-tests', 'review', 'fix', 'research-collect', 'docs-mechanical', 'pin-tests'], 'qualified-at': '2026-11-29', reviewer: 'host-declared (lead) from calibration-1 to calibration-8 grades' } },
  'cc-opus-medium': { add: [runIdLine(RUN4[0]), 'calibration-4: fix@T3 PASS (n=1)'] },
  'cc-opus-high': { add: [runIdLine(RUN4[0]), 'calibration-4: fix@T3 PASS (n=1)', ...T1_LINES, SR_PACK_4A_RATIFIED], set: { 'qualified-for': ['build-ui@T3', 'build-tests', 'review@T1', 'fix@T2', 'research-collect', 'docs-mechanical', 'pin-tests'], 'qualified-at': '2026-11-29', 'headroom-tested': 2651000 } },
  ...Object.fromEntries(FABLE_HELD.map((id) => [id, { add: [FABLE_HOLD], set: { 'qualified-at': null } }])),
  'cc-opus-xhigh': { add: [runIdLine(RUN4[0]), 'calibration-4: fix@T3 PASS (n=1)'] }
};
const runObs = (n) => JSON.parse(readFileSync(join(HERE, 'trace', `calibration-${n}`, 'observations.json'), 'utf8'));
const obsModel = (o) => Object.entries(o.usage ?? {}).filter(([t]) => t !== 'grade').map(([, u]) => u).find((u) => typeof u?.model === 'string')?.model;
const committedTrace = () => { const t = tmp(); cpSync(join(HERE, 'trace'), t, { recursive: true }); return t; };

test('fixture (H1): trace/policies/host-policy-7.json is the live policy as the host-policy-8 ratification started from it (sha256 9ed52225...); it loads from trace/policies/ with its typed references resolved against the root', () => {
  assert.ok(existsSync(HP7_POLICY_PATH), 'the host-policy-7 fixture exists');
  const bytes = readFileSync(HP7_POLICY_PATH);
  assert.equal(createHash('sha256').update(bytes).digest('hex'), HP7_SHA256);
  const raw = JSON.parse(bytes);
  assert.deepEqual([raw['policy-revision'], raw.evidence, raw['difficulty-tiers'], raw.holdshort.revision], ['host-policy-7', 'typed', 'enforced', HP7_HOLDSHORT_REVISION]);
  const loaded = loadPolicy(HP7_POLICY_PATH);
  assert.equal(loaded['policy-revision'], 'host-policy-7');
  assert.ok(loaded.profiles.some((p) => p.evidence.some((e) => e.startsWith('outcome: '))), 'its typed references resolved');
  // revision 7 cites no run-4 entry: everything run 4 adds is revision 8's
  assert.ok(raw.profiles.every((p) => p.evidence.every((e) => !/^calibration-[4-8]: /.test(e) && !RUN4.some((r) => e.includes(r.run)))));
});

test('host-policy-8 (H2-H6): revision 7 plus "policy-revision": "host-policy-8" and the lead\'s table - per profile the run-4 entries appended in run order and the listed fields; nothing else changes', () => {
  const raw = JSON.parse(readFileSync(HP8_POLICY_PATH, 'utf8'));
  const want = structuredClone(HP7_POLICY);
  want['policy-revision'] = 'host-policy-8';
  for (const p of want.profiles) {
    const t = HP8_TABLE[p.id];
    if (!t) continue;
    p.evidence.push(...t.add);
    Object.assign(p, t.set ?? {});
  }
  assert.deepEqual(raw, want);
  assert.deepEqual(Object.keys(raw), Object.keys(HP7_POLICY), 'the top-level keys in revision 7\'s order');
  assert.deepEqual(raw.profiles.map((p) => Object.keys(p)), HP7_POLICY.profiles.map((p) => Object.keys(p)), 'each profile\'s keys in revision 7\'s order');
  assert.equal(loadPolicy(HP8_POLICY_PATH)['policy-revision'], 'host-policy-8');
  // the unchanged profiles: the lead-direct cc-fable-xhigh (its hold is in words only), cc-opus-max, cc-sonnet-xhigh
  assert.deepEqual(raw.profiles.filter((p) => !HP8_TABLE[p.id]).map((p) => p.id), ['cc-fable-xhigh', 'cc-opus-max', 'cc-sonnet-xhigh']);
  assert.equal(profileOf(raw, 'cc-opus-high')['headroom-tested'], 2651000, 'the sr-pack-4a raise is applied (amendment A1)');
  // expires is not extended (H6)
  assert.ok(raw.profiles.every((p) => p.expires === '2027-01-15'));
});

test('host-policy-8 amendment A1 (the owner\'s decision of 2026-11-30): cc-opus-high headroom-tested 1492000 -> 2651000 from the accepted sr-pack-4a outcome, with one ratification line; undone, the live bytes are the ratified revision 8\'s; still host-policy-8', () => {
  const text = readFileSync(HP8_POLICY_PATH, 'utf8');
  // exactly two edits on the ratified bytes: undo them and the digest is b946040's policy
  const ratified = unamendA1(text);
  assert.notEqual(ratified, text, 'the amendment is present');
  assert.equal(createHash('sha256').update(ratified).digest('hex'), HP8_RATIFIED_SHA256, 'undone, the live policy is the ratified host-policy-8');
  const raw = JSON.parse(text);
  assert.equal(raw['policy-revision'], 'host-policy-8', 'an amendment, not a revision (the in-place pattern of 1a26f46)');
  const opus = profileOf(raw, 'cc-opus-high');
  assert.deepEqual([opus['headroom-tested'], opus.evidence.at(-1)], [2651000, SR_PACK_4A_RATIFIED], 'the figure, and the ratification line closes its evidence');
  // the never-lowered rule: the largest completed run (an accepted production outcome), rounded up to the next thousand
  const out = JSON.parse(readFileSync(join(HERE, 'trace', 'outcomes', 'sr-pack-4a-3.json'), 'utf8'));
  assert.deepEqual([out['task-id'], out.outcome, out['owner-profile'], out.evidence['actual-tokens']], ['sr-pack-4a', 'accepted', 'cc-opus-high', 2650686]);
  assert.equal(Math.ceil(out.evidence['actual-tokens'] / 1000) * 1000, opus['headroom-tested']);
  assert.match(out.evidence.notes, /Tokens are a lower bound/);
  const rec = readFileSync(join(HERE, 'trace', 'ledger.jsonl'), 'utf8').trim().split('\n').map((l) => JSON.parse(l)).find((r) => r['task-id'] === 'sr-pack-4a' && r.kind === 'outcome');
  assert.ok(SR_PACK_4A_RATIFIED.startsWith(`sr-pack-4a outcome accepted ${rec.ts}: ${rec.tokens} tokens completed (trace/outcomes/sr-pack-4a-${rec.seq}.json`), `the line cites the ledger's outcome record: ${rec.ts}, ${rec.tokens}, seq ${rec.seq}`);
  // nothing else in the profile, or the policy, changes (the digest above); the line validates and is prose
  assert.equal(loadPolicy(HP8_POLICY_PATH)['policy-revision'], 'host-policy-8');
  // rate: the proposal is gone on the amended policy, and the ratified bytes still print it
  const ratifiedPath = archivedPath(LIVE_OFF_DIR, 'host-policy-8-ratified.json');
  writeFileSync(ratifiedPath, ratified);
  const before = rate({ traceDir: committedTrace(), policyPath: ratifiedPath, now: NOW });
  assert.deepEqual(before.text.split('\n').filter((l) => l.startsWith('PROPOSAL')), [SR_PACK_4A_PROPOSAL]);
  const after = rate({ traceDir: committedTrace(), policyPath: HP8_POLICY_PATH, now: NOW });
  assert.deepEqual([after.proposals, after.headroomProposals, after.text.split('\n').filter((l) => l.startsWith('PROPOSAL'))], [[], [], []]);
});

test('host-policy-8 (H2): every run-4 grade entry matches the trace - one run-id entry and one grade entry per observation of a policy profile, the grade, category and tier as observed; no entry the trace lacks; stage 4a\'s first run is cited nowhere (D-1)', () => {
  const live = HP8_POLICY;
  const want = {};   // profile id -> the run-4 lines the trace calls for, in run order
  let cells = 0;
  for (const r of RUN4) {
    const obs = runObs(r.n);
    for (const [key, o] of Object.entries(obs)) {
      for (const task of ['pin', 'fix', 'gate']) {
        const g = o[task];
        if (!g) continue;
        assert.equal(o.usage[task].run, r.run, `calibration-${r.n} ${key}: the run id`);
        const model = obsModel(o);
        const pr = live.profiles.find((p) => p.model === model && p.effort === key.split('-').pop());
        cells += 1;
        if (!pr) {
          // H4: the fable cells ran a model no policy profile names
          assert.deepEqual([r.n, model, key.startsWith('fable-')], [4, 'claude-fable-5-2', true], `calibration-${r.n} ${key}`);
          continue;
        }
        const entry = `calibration-${r.n}: ${g.category}${g.tier === 'T1' ? '' : `@${g.tier}`} ${g.score === true ? 'PASS' : 'FAIL'} (n=1)`;
        assert.equal(`${g.category}${g.tier === 'T1' ? '' : `@${g.tier}`}`, r.what, `calibration-${r.n} ${key}: the case`);
        (want[pr.id] ??= []).push(entry);
        assert.ok(pr.evidence.some((e) => e.startsWith(`${r.run} (calibration-${r.n}): ${r.what} graded in trace/calibration-${r.n}/`)), `${pr.id}: the run-id entry of calibration-${r.n}`);
      }
    }
  }
  assert.equal(cells, 24, '12 fix@T3 cells and four times three T1 cells');
  for (const p of live.profiles) {
    assert.deepEqual(p.evidence.filter((e) => /^calibration-[4-9]\d*: /.test(e)), want[p.id] ?? [], `${p.id}: the run-4 grade entries`);
    assert.ok(p.evidence.every((e) => !e.includes(INVALID_4A)), `${p.id}: no line cites ${INVALID_4A}`);
  }
  assert.ok(!live.profiles.some((p) => p.model === 'claude-fable-5-2'), 'no profile is invented for the fable cells');
  assert.ok(!readdirSync(join(HERE, 'trace', 'calibration-4')).some((f) => readFileSync(join(HERE, 'trace', 'calibration-4', f), 'utf8').includes(INVALID_4A)), 'the trace holds only the re-run');
  // and rate's CALIBRATION lines on the committed trace count exactly these entries (n=1 each)
  const lines = rate({ traceDir: committedTrace(), policyPath: HP8_POLICY_PATH, now: NOW }).text.split('\n').filter((l) => / \(calibration-[4-8]\)$/.test(l));
  const fromPolicy = live.profiles.flatMap((p) => (want[p.id] ?? []).map((e) => { const [, n, cat] = /^calibration-(\d+): (\S+) PASS/.exec(e); return `CALIBRATION ${p.id} ${cat}: 1 pass, 0 partial, 0 fail (calibration-${n})`; }));
  const unprofiled = ['fable-high', 'fable-medium', 'fable-xhigh'].map((k) => `CALIBRATION ${k} (no policy profile) fix@T3: 1 pass, 0 partial, 0 fail (calibration-4)`);
  assert.deepEqual([...lines].sort(), [...fromPolicy, ...unprofiled].sort());
});

test('host-policy-8 (H3): the qualified-for changes are exactly the normal- and low-risk T1 entries one PASS allows (rules 1-2, E6, R4-6); build-core (one pass, rule 2, R4-6) and every fix@T3 (one pass at T3, rule 5.3) are withheld; each added entry is supported by its own grade entry', () => {
  const live = HP8_POLICY;
  const added = [];
  const removed = [];
  for (const p of live.profiles) {
    const before = HP7_POLICY.profiles.find((x) => x.id === p.id)['qualified-for'];
    for (const e of p['qualified-for']) if (!before.includes(e)) added.push(`${p.id} ${e}`);
    for (const e of before) if (!p['qualified-for'].includes(e)) removed.push(`${p.id} ${e}`);
    // a changed qualified-for is in policy category order (the lead-direct profile's, unchanged since revision 5, is not)
    const order = Object.keys(live.categories);
    if (JSON.stringify(before) !== JSON.stringify(p['qualified-for'])) assert.deepEqual(p['qualified-for'], [...p['qualified-for']].sort((a, b) => order.indexOf(a.split('@')[0]) - order.indexOf(b.split('@')[0])), `${p.id}: policy order`);
  }
  assert.deepEqual(removed, []);
  assert.deepEqual(added.sort(), ['cc-haiku-high', 'cc-sonnet-high', 'cc-opus-high'].flatMap((id) => ['build-tests', 'research-collect', 'docs-mechanical'].map((c) => `${id} ${c}`)).sort());
  for (const a of added) {
    const [id, entry] = a.split(' ');
    assert.ok(!entry.includes('@'), `${a}: bare, read @T1 (the cells are T1)`);
    assert.notEqual(live.categories[entry].risk, 'high', `${a}: one pass qualifies only a normal- or low-risk category`);
    const n = RUN4.find((r) => r.what === entry).n;
    assert.ok(profileOf(live, id).evidence.includes(`calibration-${n}: ${entry} PASS (n=1)`), `${a}: its grade entry`);
    // and the validator needs it: without the grade entry the entry is refused (E2)
    const p = JSON.parse(readFileSync(HP8_OFF_PATH, 'utf8'));
    profileOf(p, id).evidence = profileOf(p, id).evidence.filter((e) => e !== `calibration-${n}: ${entry} PASS (n=1)`);
    const path = archivedPath(LIVE_OFF_DIR, `host-policy-hp8-${refN += 1}.json`);
    writeFileSync(path, policyJson(p));
    exit2(() => loadPolicy(path), unsupported(id, entry, entry, 'T1'));
  }
  // withheld: each high-risk (category, tier) run 4 graded holds one pass for the profile, and the profile does not hold
  // the category at that tier (rule 2, rule 5.3; R4-6 for build-core); no accepted build-core or fix@T3 outcome exists
  const tierOf = (e) => Number((e.split('@')[1] ?? 'T1').slice(1));
  for (const p of live.profiles) {
    for (const [cat, tier, n] of [['build-core', 1, 5], ['fix', 3, 4]]) {
      const passes = p.evidence.filter((e) => new RegExp(`^calibration-\\d+: ${cat}${tier > 1 ? `@T${tier}` : ''} PASS `).test(e));
      if (!passes.length) continue;
      assert.deepEqual(passes, [`calibration-${n}: ${cat}${tier > 1 ? `@T${tier}` : ''} PASS (n=1)`], `${p.id} ${cat}@T${tier}: one pass`);
      const held = p['qualified-for'].find((e) => e.split('@')[0] === cat);
      assert.ok(!held || tierOf(held) < tier, `${p.id}: ${cat}@T${tier} withheld (holds ${held ?? 'nothing'})`);
    }
  }
  const stats = rate({ traceDir: committedTrace(), policyPath: HP8_POLICY_PATH, now: NOW }).stats;
  assert.ok(Object.values(stats.stats).every((s) => !Object.keys(s).some((k) => k.startsWith('build-core') || k === 'fix@T3')), 'no production build-core or fix@T3 stream');
  // cc-haiku-high's fix-x2-1 reference is one pass at T3 (the lead's line), but calibration-4's subject is fix-x2-1
  // itself (R4-1: the X2-1 pack), so the two are one task, not two independent passes (rule 5.3)
  assert.ok(profileOf(live, 'cc-haiku-high').evidence.some((e) => e.startsWith('outcome: fix-x2-1 fix@T3 ') && e.endsWith('one pass at T3, not a qualification')));
  const plan = readFileSync(join(HERE, '..', '..', 'docs', 'orchestration', '2026-10-19-calibration-run-4', 'briefs', 'run4-plan.md'), 'utf8').replace(/\s+/g, ' ');
  assert.ok(plan.includes('**R4-1. Stage 4a subject: X2-1') && plan.includes('An accepted production fix (fix-x2-1, cc-haiku-high, outcome seq 3 accepted 2026-10-18)'));
  const protocol4 = JSON.parse(readFileSync(join(HERE, '..', '..', 'docs', 'evidence', '2026-11-29', 'claude-code-calibration-4', 'protocol.json'), 'utf8'));
  assert.equal(protocol4.subject_pack.pack, 'moonaliza-x2-1');
});

test('host-policy-8 (H5): rate on the committed trace prints no PROPOSAL since amendment A1 applied the sr-pack-4a raise (revision 7 still prints it); the three calibration raises are applied', () => {
  const live = rate({ traceDir: committedTrace(), policyPath: HP8_POLICY_PATH, now: NOW });
  assert.deepEqual([live.proposals, live.headroomProposals, live.text.split('\n').filter((l) => l.startsWith('PROPOSAL'))], [[], [], []]);
  const r = rate({ traceDir: committedTrace(), policyPath: HP7_POLICY_PATH, now: NOW });
  assert.deepEqual([r.proposals, r.headroomProposals], [[], [{ profile: 'cc-opus-high', from: 1492000, to: 2651000, tokens: 2650686, task: 'sr-pack-4a' }]], HP7_POLICY_PATH);
  assert.deepEqual(r.text.split('\n').filter((l) => l.startsWith('PROPOSAL')), [SR_PACK_4A_PROPOSAL], HP7_POLICY_PATH);
  // the calibration raises: each is the profile's largest completed calibration cell, rounded up, never lowered
  for (const [id, key, tokens] of [['cc-haiku-medium', 'haiku-medium', 186534], ['cc-sonnet-low', 'sonnet-low', 127649], ['cc-sonnet-medium', 'sonnet-medium', 136786]]) {
    const o = runObs(4)[key];
    assert.deepEqual([o.usage.fix.tokens, o.usage.fix.state], [tokens, 'done'], key);
    assert.equal(profileOf(HP8_POLICY, id)['headroom-tested'], Math.ceil(tokens / 1000) * 1000, id);
    assert.ok(profileOf(HP7_POLICY, id)['headroom-tested'] < tokens, `${id}: below the cell under revision 7`);
  }
  // every other run-4 cell of a policy profile is at or below its profile's figure
  for (const r4 of RUN4) {
    for (const [key, o] of Object.entries(runObs(r4.n))) {
      const pr = HP8_POLICY.profiles.find((p) => p.model === obsModel(o) && p.effort === key.split('-').pop());
      if (!pr) continue;
      const tokens = Object.entries(o.usage).filter(([t, u]) => t !== 'grade' && u).map(([, u]) => u.tokens);
      assert.ok(tokens.every((t) => t <= pr['headroom-tested']), `calibration-${r4.n} ${key}`);
    }
  }
});

test('host-policy-8 routing: build-tests, research-collect and docs-mechanical declared T1 delegate to cc-haiku-high; undeclared (T2) they stay blocked, as do build-core at every tier and fix@T3; every other request, at every size, routes as under revision 7 but the ranges the calibration headroom raises and amendment A1 move; against the ratified revision 8, A1 moves exactly its range', () => {
  const live = loadPolicy(HP8_OFF_PATH);
  const hp7 = loadPolicy(HP7_OFF_PATH);
  // the ratified revision 8 (before A1), feature-off, beside the store copy as the live derivative is
  const hp8rPath = archivedPath(LIVE_OFF_DIR, 'host-policy-8-ratified-off.json');
  writeFileSync(hp8rPath, policyJson(JSON.parse(featureOff(JSON.parse(unamendA1(readFileSync(HP8_POLICY_PATH, 'utf8')))))));
  const hp8r = loadPolicy(hp8rPath);
  const decideOnP = (policy, category, over) => computeDecision(reqFor(policy, category, over), policy, []);
  const pick = (d) => [d.route, d.profile, d['review-profile'], d['difficulty-tier'], d['all-in-bound-usd']];
  for (const [category, want] of [
    ['build-tests', ['delegate', 'cc-haiku-high', 'cc-sonnet-xhigh', 'T1', 3.215]],
    ['research-collect', ['delegate', 'cc-haiku-high', null, 'T1', 1.116]],
    ['docs-mechanical', ['delegate', 'cc-haiku-high', null, 'T1', 1.046]]
  ]) {
    const d = decideOnP(live, category, { difficultyTier: 'T1' });
    assert.deepEqual(pick(d), want, category);
    assert.deepEqual(d['eligible-ordered'].sort(), category === 'docs-mechanical' ? ['cc-haiku-high', 'cc-opus-high', 'cc-sonnet-high'] : ['cc-haiku-high', 'cc-opus-high'], `${category}: the holders whose headroom admits the median`);
    const t2 = decideOnP(live, category, {});
    assert.deepEqual([t2.route, t2['difficulty-tier']], ['blocked', 'T2'], `${category} undeclared`);
    for (const id of ['cc-haiku-high', 'cc-sonnet-high', 'cc-opus-high']) assert.match(t2.candidates[id].reason, new RegExp(`^${id} not qualified for ${category}@T2 \\(holds ${category}@T1\\)`), `${category} ${id}`);
    assert.equal(decideOnP(hp7, category, { difficultyTier: 'T1' }).route, 'blocked', `${category}@T1 under revision 7`);
  }
  for (const over of [{}, { difficultyTier: 'T1' }, { difficultyTier: 'T2' }, { difficultyTier: 'T3' }]) {
    const d = decideOnP(live, 'build-core', over);
    assert.equal(d.route, 'blocked', `build-core ${JSON.stringify(over)}`);
    for (const id of ['cc-haiku-high', 'cc-sonnet-high', 'cc-opus-high']) assert.match(d.candidates[id].reason, new RegExp(`^${id} not qualified for build-core(;|$)`));
  }
  const t3 = decideOnP(live, 'fix', { difficultyTier: 'T3' });
  assert.equal(t3.route, 'blocked');
  assert.equal(t3.candidates['cc-haiku-high'].reason, 'cc-haiku-high not qualified for fix@T3 (holds fix@T1)');
  // review fix 2: a sweep across request sizes, not only the medians. Gate 2's only size test is tokens < headroom-tested
  // (and direct-max-tokens for the lead), so routing is constant between those breakpoints: every breakpoint of either
  // revision, one below and one above it, and a point between each pair cover every size up to past the largest
  const outcome = (policy, category, over) => { try { return computeDecision(reqFor(policy, category, over), policy, []); } catch (e) { return { threw: e.message }; } };
  const marks = new Set([15000, ...[hp7, hp8r, live].flatMap((p) => p.profiles.map((x) => x['headroom-tested'])), ...Object.values(live.categories).map((c) => c['median-tokens'])]);
  const sorted = [...marks].sort((a, b) => a - b);
  const sizes = new Set([1000, sorted.at(-1) + 1000]);
  sorted.forEach((m, i) => { for (const t of [m - 1, m, m + 1]) sizes.add(t); if (i) sizes.add(Math.floor((sorted[i - 1] + m) / 2)); });
  // the moves, exactly: the three categories qualified at T1 (blocked -> cc-haiku-high below its 726k headroom, then
  // cc-opus-high below its 2651k), the calibration raises: review@T1 of 114000-127999 tokens to cc-sonnet-low (was
  // cc-sonnet-high), fix@T1 and pin-tests@T1 of 183000-186999 to cc-haiku-medium (was cc-haiku-high), each at the same
  // bound; and amendment A1: 1492000-2650999 tokens, blocked under revision 7, to cc-opus-high (A1_MOVES)
  const expected = (category, tier, t) => {
    if (A1_MOVES(category, tier, t)) return [null, 'cc-opus-high'];
    if (tier !== 'T1') return null;
    if (['build-tests', 'research-collect', 'docs-mechanical'].includes(category) && t > 15000 && t < 1492000) return [null, t < 726000 ? 'cc-haiku-high' : 'cc-opus-high'];
    if (category === 'review' && t >= 114000 && t < 128000) return ['cc-sonnet-high', 'cc-sonnet-low'];
    if (['fix', 'pin-tests'].includes(category) && t >= 183000 && t < 187000) return ['cc-haiku-high', 'cc-haiku-medium'];
    return null;
  };
  let compared = 0;
  const a1Bounds = {};
  const heldIds = FABLE_HELD;
  for (const category of Object.keys(hp7.categories)) {
    for (const tier of [undefined, 'T1', 'T2', 'T3']) {
      for (const t of sizes) {
        const over = { estimatedTokens: t, ...(tier ? { difficultyTier: tier } : {}) };
        const [a, r8, b] = [outcome(hp7, category, over), outcome(hp8r, category, over), outcome(live, category, over)];
        const want = expected(category, tier, t);
        const where = `${category} ${tier ?? 'undeclared'} ${t}`;
        if (!want) assert.deepEqual(pick(b), pick(a), where);
        else {
          assert.deepEqual([a.profile, b.profile, b.route], [...want, 'delegate'], where);
          if (want[0]) assert.equal(a['all-in-bound-usd'], b['all-in-bound-usd'], `${where}: the same bound`);
        }
        // A1 against the ratified revision 8: blocked -> cc-opus-high in its range, nothing else moves
        if (A1_MOVES(category, tier, t)) {
          assert.deepEqual([r8.route, r8.profile, b.route, b.profile], ['blocked', null, 'delegate', 'cc-opus-high'], `${where}: A1`);
          (a1Bounds[category] ??= []).push(b['all-in-bound-usd']);
        } else assert.deepEqual(pick(b), pick(r8), `${where}: A1 moves nothing here`);
        // review fix 6: no route of revision 7 reached a held fable profile, as worker or reviewer, so the hold moves none
        for (const d of [a, r8, b]) assert.ok(!heldIds.includes(d.profile) && !heldIds.includes(d['review-profile']), where);
        compared += 1;
      }
    }
  }
  assert.ok(compared > 2000, `${compared} requests swept`);
  // A1's range in dollars (list-price estimates only; the host runs on the subscription): $30.84-54.02 for the
  // categories with no reviewer, $32.93-56.11 with the required review at cc-sonnet-xhigh
  const cents = (xs) => [Math.min(...xs), Math.max(...xs)].map((x) => Math.round(x * 100) / 100);
  assert.deepEqual(Object.keys(a1Bounds).sort(), ['build-tests', 'build-ui', 'docs-mechanical', 'fix', 'pin-tests', 'research-collect', 'review']);
  for (const [category, xs] of Object.entries(a1Bounds)) assert.deepEqual(cents(xs), ['build-ui', 'build-tests', 'fix'].includes(category) ? [32.93, 56.11] : [30.84, 54.02], category);
  assert.deepEqual(cents(Object.values(a1Bounds).flat()), [30.84, 56.11]);
  // at the policy's seven_day coefficient a 2650999-token unit is about 4 % of the weekly window
  assert.equal(Math.round(HP8_POLICY['usage-windows'].windows.seven_day['utilization-per-mtok'] * 2.650999 * 1000) / 10, 4);
  // the CLI agrees, and records the revision
  const decided = cliDecide(reqFor(live, 'build-tests', { taskId: 'hp8-build-tests', difficultyTier: 'T1' }), HP8_OFF_PATH);
  assert.deepEqual([decided.bindings['policy-revision'], decided.decision.route, decided.decision.profile], ['host-policy-8', 'delegate', 'cc-haiku-high']);
});

test('host-policy-8 (review fix 6): cc-fable-max, cc-fable-high and cc-fable-medium are held - qualified-at null, so Gate 2 refuses each for every category it holds and dispatch refuses it even as a deviation; under revision 7 each delegated', () => {
  const live = loadPolicy(HP8_OFF_PATH);
  const hp7 = loadPolicy(HP7_OFF_PATH);
  for (const id of FABLE_HELD) {
    const pr = profileOf(HP8_POLICY, id);
    assert.deepEqual([pr['qualified-at'], pr.model, pr.evidence.at(-1)], [null, 'claude-fable-5-1', FABLE_HOLD], id);
    for (const entry of pr['qualified-for']) {
      const [category, tier] = entry.split('@');
      const over = { candidates: [id], difficultyTier: tier ?? 'T1', estimatedTokens: 100000 };
      // under revision 7 the profile passes Gate 2 (a fix restricted to it may still block for want of a reviewer)
      const before = computeDecision(reqFor(hp7, category, over), hp7, []);
      assert.ok(before.candidates[id].eligible || before.candidates[id]['first-failing-gate'] !== 2, `${id} ${entry} under revision 7: ${before.candidates[id].reason}`);
      const d = computeDecision(reqFor(live, category, over), live, []);
      assert.equal(d.route, 'blocked', `${id} ${entry}`);
      assert.match(d.candidates[id].reason, /missing or stale capability fingerprint \(qualified-at null\)/, `${id} ${entry}`);
    }
  }
  // a deviation to a held profile is refused at the pre-dispatch recheck (Gate 2), and nothing is written
  const trace = tmp();
  writeFileSync(join(trace, 'usage.jsonl'), '');
  const r = cli(['decide', writeJson(reqFor(live, 'review', { taskId: 'hp8-hold', difficultyTier: 'T1' })), '--trace', trace, '--policy', HP8_OFF_PATH]);
  assert.equal(r.code, 0, r.stderr);
  const ledger = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const dv = cli(['dispatch', 'hp8-hold', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'held profile', '--policy', HP8_OFF_PATH]);
  assert.equal(dv.code, 3, dv.stdout);
  assert.match(dv.stderr, /pre-dispatch recheck refused deviation cc-fable-high \(decision seq 1\): gate 2: missing or stale capability fingerprint \(qualified-at null\)/);
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), ledger);
  // the lead-direct cc-fable-xhigh is not held by the policy (it would make direct unroutable): its hold is in words
  assert.equal(profileOf(HP8_POLICY, 'cc-fable-xhigh')['qualified-at'], '2026-10-18');
});

test('README: the host-policy-8 qualification table matches the live policy row for row (15 rows), qualified-for in policy order, headroom, the run-4 grades', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('### The table (host-policy-8, the `trace/policies/host-policy-8.json` fixture)');
  assert.ok(start >= 0 && start < readme.indexOf('### The table (host-policy-6'), 'the table, before revision 6\'s');
  const section = readme.slice(start, readme.indexOf('\n#', start + 1));
  const rows = section.split('\n').filter((l) => /^\| `cc-/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  assert.deepEqual(rows.map((r) => r[0]), HP8_POLICY.profiles.map((p) => `\`${p.id}\``), 'one row per profile, in policy order');
  for (const p of HP8_POLICY.profiles) {
    const [, , qual, headroom, c4, t1] = rows.find((r) => r[0] === `\`${p.id}\``);
    assert.equal(qual, p['qualified-for'].join(', ') || 'none', `${p.id} qualified-for`);
    assert.equal(headroom, `${p['headroom-tested'] / 1000}k`, `${p.id} headroom-tested`);
    const grade = (run, cat) => (p.evidence.find((e) => e.startsWith(`calibration-${run}: ${cat} `)) ?? '').split(' ')[2] ?? '-';
    assert.equal(c4, grade(4, 'fix@T3') || '-', `${p.id} calibration-4`);
    assert.equal(t1, [[5, 'build-core'], [6, 'build-tests'], [7, 'research-collect'], [8, 'docs-mechanical']].map(([run, cat]) => grade(run, cat) || '-').join(' / '), `${p.id} calibration-5..8`);
  }
});

test('README: Calibration run 4 (host-policy-8) - the runs, D-1, the entry forms, each change with the rule quoted verbatim from the qualification rules, each withholding, the fable cells, the stricter readings, headroom and the PROPOSAL, the routing consequence as decide prints it; H1-H7; policy findings (host-policy-8)', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('## Calibration run 4 (host-policy-8)');
  assert.ok(start > readme.indexOf('## Calibration task categories (host-policy-7)') && start < readme.indexOf('## Qualification table'), 'the section, after revision 7\'s');
  const section = readme.slice(start, readme.indexOf('\n## ', start + 1));
  const flat = section.replace(/\s+/g, ' ');
  const rulesStart = readme.indexOf('### Qualification rules (the lead\'s, from host-policy-2)');
  const rules = readme.slice(rulesStart, readme.indexOf('\n### ', rulesStart + 1)).replace(/\n\s*>\s?/g, ' ').replace(/\s+/g, ' ');
  // each rule the section quotes is the rules section's own text
  for (const q of [
    'a calibration cell whose task matches the category',
    'Normal-risk categories need one',
    'High-risk categories (`build-core`, `review`, `fix`) need two independent passes (two calibration runs, or one plus an accepted production outcome)',
    'a high-risk category needs two independent passes **at that tier** (calibration cells of that tier, or an accepted production outcome whose request carried that tier)',
    'blocks them until two later passes at that tier',
    'The pin task (a bounded red-first pin, no source change) represents the normal-risk category `pin-tests`',
    'not `build-tests`: units of that size are 250000-token engine journeys the pin does not represent.'
  ]) {
    assert.ok(rules.includes(q), `the qualification rules lack the quoted ${q}`);
    assert.ok(flat.includes(q), `the section lacks the quote ${q}`);
  }
  // E6 and R4-6 quoted from their sources
  const e6 = 'Run 4 gains one T1 host-pack cell for each of `build-core`, `build-tests`, `research-collect` and `docs-mechanical`, so that a profile can be qualified for them on graded evidence (one pass for a normal-risk category, two for `build-core`, rule 2)';
  assert.ok(readme.slice(readme.indexOf('## Calibration-first evidence (host-policy-6)')).replace(/\s+/g, ' ').includes(e6.replaceAll('**', '')) && flat.includes(e6), 'E6');
  const plan = readFileSync(join(HERE, '..', '..', 'docs', 'orchestration', '2026-10-19-calibration-run-4', 'briefs', 'run4-plan.md'), 'utf8').replace(/\s+/g, ' ');
  for (const q of ['one run qualifies the normal-risk three', '`build-core` needs two passes (rule 2): the second comes from a later run or an accepted production outcome']) {
    assert.ok(plan.includes(q) && flat.includes(q), `R4-6: ${q}`);
  }
  const run = readFileSync(join(HERE, '..', '..', 'docs', 'orchestration', '2026-10-19-calibration-run-4', 'RUN.md'), 'utf8').replace(/\s+/g, ' ');
  const d1 = '4a is invalid for qualification. Its record is the frozen-seal grades, all PASS false on links only.';
  assert.ok(run.includes(d1) && flat.includes(d1), 'D-1 quoted');
  for (const r of RUN4) assert.ok(flat.includes(`\`${r.run}\``) && flat.includes(`\`calibration-${r.n}\``), r.run);
  assert.ok(flat.includes(`\`${INVALID_4A}\``) && flat.includes('is not evidence'), 'the first 4a run named as not evidence');
  for (const s of [
    '`calibration-4: fix@T3 PASS (n=1)`', '`calibration-5: build-core PASS (n=1)`', '`calibration-6: build-tests PASS (n=1)`',
    '`calibration-7: research-collect PASS (n=1)`', '`calibration-8: docs-mechanical PASS (n=1)`',
    '`fable-medium (no policy profile)`', '`claude-fable-5-2`', '`claude-fable-5-1`', 'No rule calls for a new profile',
    'Stricter readings chosen', '(sha256 `9ed52225...`)',
    // review fix 1: the sr-pack-4a proposal was left unapplied at ratification, with its consequence; amendment A1
    // (the owner's decision of 2026-11-30) applied it
    '`profiles.cc-opus-high.headroom-tested: 1492000 -> 2651000 (accepted outcome sr-pack-4a completed 2650686 tokens)`',
    'Host-policy-8 as ratified left it unapplied', 'Requests of 1492000-2650999 tokens, blocked until then, would go to `cc-opus-high`',
    'The owner approved it on 2026-11-30, and amendment A1 applies it (below).', 'Under host-policy-8 as amended `rate` prints no PROPOSAL',
    // review fix 2: the exact ranges the calibration raises move
    '`review` declared `T1` of 114000-127999 tokens: to `cc-sonnet-low` (was `cc-sonnet-high`)',
    '`fix` and `pin-tests` declared `T1` of 183000-186999 tokens: to `cc-haiku-medium` (was `cc-haiku-high`)',
    // review fix 3: the true consequence for build-tests and the amendment
    '15001-725999 tokens to `cc-haiku-high`, whose cell used 168814', '726000-2650999 tokens to `cc-opus-high`, whose cell used 133847', '2651000 or more: blocked',
    'rule 4a',
    // review fix 4: the quote is the Calibration-first section's, not the E6 bullet
    "the 'Calibration-first evidence' section's routing consequence (host-policy-6), \"Run 4 gains",
    // review fix 5: independence
    'two passes on one task', 'An accepted production fix (fix-x2-1, cc-haiku-high, outcome seq 3 accepted 2026-10-18)',
    // review fix 6: the hold
    '**The fable hold.**', '`qualified-at: null`', 'No default route reaches them'
  ]) assert.ok(flat.includes(s), `the section lacks: ${s}`);
  assert.ok(!/E6, "Run 4 gains/.test(flat), 'the quote is not labelled E6');
  assert.ok(!flat.includes('stay unqualified'), 'no claim that the 250000-token journeys stay unqualified by size');
  // rule 4a in the qualification rules, after rule 4
  const r4a = rules.indexOf('4a. **The lead\'s amendment (host-policy-8; calibration run 4, R4-4 and R4-6).** A pin-shaped cell against mutants (new tests only, green at head and red at each single-rule mutant), declared `build-tests` by the run plan, represents `build-tests` at T1.');
  assert.ok(r4a > rules.indexOf('4. The pin task') && r4a < rules.indexOf('5. **Per (category, tier)**'), 'rule 4a after rule 4');
  // the findings: the explicit hold
  const findings = readme.slice(readme.indexOf('## Policy findings (host-policy-8)'), readme.indexOf('## Policy findings (host-policy-7)')).replace(/\s+/g, ' ');
  assert.ok(findings.includes('**Do not dispatch `cc-fable-max`, `cc-fable-high` or `cc-fable-medium`**'));
  // the routing consequence: decide's own lines on the live policy (feature-off derivative)
  for (const [i, [category, over]] of [['build-tests', { difficultyTier: 'T1' }], ['research-collect', { difficultyTier: 'T1' }], ['docs-mechanical', { difficultyTier: 'T1' }], ['build-core', { difficultyTier: 'T1' }]].entries()) {
    const r = cli(['decide', writeJson(reqFor(HP8_POLICY, category, { taskId: `readme8-${i}`, ...over })), '--trace', tmp(), '--policy', HP8_OFF_PATH]);
    assert.equal(r.code, 0, r.stderr);
    const out = r.stdout.split('\n');
    const pickLine = (k) => out.find((l) => l.startsWith(`${k}:`));
    const profile = pickLine('Profile');
    const pr = HP8_POLICY.profiles.find((p) => profile.includes(`(${p.id},`));
    const head = [pickLine('Difficulty'), pickLine('DifficultyTier'), pickLine('Route'), pr ? profile.replace(pr.model, '<model>') : profile, pickLine('Reservations')].join('\n');
    assert.ok(section.includes(`\n${head}\n`), `${category}: the section lacks\n${head}`);
  }
  const applied = readme.slice(readme.indexOf('### How calibration run 4 was applied (host-policy-8)'));
  for (const h of ['H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'H7']) assert.match(applied.slice(0, applied.indexOf('\n## ')), new RegExp(`\\n- \\*\\*${h}\\.\\*\\*`), h);
  // amendment A1: its own subsection after H1-H7, the precedent for amending in place, the edits, what moves, the cost
  const a1Start = readme.indexOf('### Amendment A1: the sr-pack-4a headroom (host-policy-8, 2026-11-30)');
  assert.ok(a1Start > readme.indexOf('### How calibration run 4 was applied (host-policy-8)') && a1Start < readme.indexOf('## Qualification table'), 'the A1 subsection, after H1-H7');
  const a1 = readme.slice(a1Start, readme.indexOf('\n## ', a1Start)).replace(/\s+/g, ' ');
  for (const s of [
    '"`headroom-tested` is the largest completed run, rounded up to the next thousand, never lowered: a calibration run or an accepted production outcome"',
    '`1a26f46`', 'not host-policy-9', '`policy-revision` stays `host-policy-8`', `(sha256 \`${HP8_RATIFIED_SHA256.slice(0, 8)}...\`)`,
    '`build-ui` at every tier, undeclared included', '`fix` declared `T1` or `T2`',
    '`review`, `build-tests`, `research-collect`, `docs-mechanical` and `pin-tests` declared `T1`',
    '$30.84-54.02', '$32.93-56.11', 'list-price estimates only', 'about 4 % of the weekly limit', 'Nothing else moves',
    'the list omitted `build-tests`, `research-collect`, `docs-mechanical` and `pin-tests` at `T1`'
  ]) assert.ok(a1.includes(s), `the A1 subsection lacks: ${s}`);
  assert.ok(a1.includes(SR_PACK_4A_RATIFIED), 'the ratification line, verbatim');
  const fStart = readme.indexOf('## Policy findings (host-policy-8)');
  assert.ok(fStart >= 0 && fStart < readme.indexOf('## Policy findings (host-policy-7)'), 'the revision-8 findings come first');
  // the file table: the revision-7 fixture row with its digest
  const row = readme.split('\n').find((l) => l.startsWith('| `trace/policies/host-policy-7.json` |'));
  assert.ok(row && row.includes(`(sha256 \`${HP7_SHA256.slice(0, 8)}...\`)`) && row.includes('never edited'), row);
});

// ---------------------------------------------------------------------------------------------
// host-policy-9: the Fable re-bind on claude-fable-5-2 (docs/orchestration/2026-11-30-fable-recalibration/HP9-DECISIONS.md,
// PLAN.md section 5; README 'Fable re-bind on claude-fable-5-2 (host-policy-9)', I1-I7)
// ---------------------------------------------------------------------------------------------
const HP8_SHA256 = '72c6714a0684fabaaef5a9108a2be124093ef7dd5cb6823ec30be8fe503a2677';
const FABLE_IDS = ['cc-fable-xhigh', 'cc-fable-max', 'cc-fable-high', 'cc-fable-medium'];
const FABLE_RUNS = [{ n: 4, run: 'wf_6ce5465a-ba1' }, { n: 9, run: 'wf_30365637-1f4' }, { n: 10, run: 'wf_11625f49-fa0' }];
const HP9_HEADROOM = { 'cc-fable-xhigh': [340000, 339677], 'cc-fable-max': [238000, 237135], 'cc-fable-high': [228000, 227915], 'cc-fable-medium': [147000, 146034] };
const HISTORY = '5-1 history: ';
const SAME_WINDOW = "calibration-9's PASS ran in the same launch window as calibration-10's FAIL (two launches frozen together and started at 21:09Z from one reading), so it is not a later pass";
// every 5-2 calibration line a profile holds (the lines the validator reads as typed support from runs 4, 9 and 10)
const fiveTwoLine = (e) => /^calibration-(4|9|10): /.test(e);

test('fixture (I1): trace/policies/host-policy-8.json is the live policy as the host-policy-9 ratification started from it (sha256 72c6714a...), amendment A1 included; it loads from trace/policies/ with its typed references resolved against the root', () => {
  assert.ok(existsSync(HP8_POLICY_PATH), 'the host-policy-8 fixture exists');
  const bytes = readFileSync(HP8_POLICY_PATH);
  assert.equal(createHash('sha256').update(bytes).digest('hex'), HP8_SHA256);
  const raw = JSON.parse(bytes);
  assert.equal(raw['policy-revision'], 'host-policy-8');
  assert.equal(profileOf(raw, 'cc-opus-high')['headroom-tested'], 2651000, 'A1 is in the frozen bytes');
  assert.equal(createHash('sha256').update(unamendA1(bytes.toString('utf8'))).digest('hex'), HP8_RATIFIED_SHA256, 'undone, A1 gives the ratified revision 8');
  assert.equal(loadPolicy(HP8_POLICY_PATH)['policy-revision'], 'host-policy-8');
  assert.ok(raw.profiles.every((p) => p.model !== 'claude-fable-5-2' && p.evidence.every((e) => !/^calibration-(9|10): /.test(e))), 'revision 8 cites no 5-2 fable line');
});

test('host-policy-9 (I1-I6): revision 8 plus "policy-revision": "host-policy-9", one price row and the four fable profiles; every other field and profile is revision 8\'s, keys in revision 8\'s order', () => {
  const raw = JSON.parse(readFileSync(HP9_POLICY_PATH, 'utf8'));
  assert.equal(raw['policy-revision'], 'host-policy-9');
  assert.deepEqual(Object.keys(raw), Object.keys(HP8_POLICY));
  for (const k of Object.keys(raw)) {
    if (['policy-revision', 'prices', 'profiles'].includes(k)) continue;
    assert.deepEqual(raw[k], HP8_POLICY[k], k);
  }
  // prices: the 5-2 row after the 5-1 row, the source extended; nothing else
  const { source, ...rows } = raw.prices;
  const { source: source8, ...rows8 } = HP8_POLICY.prices;
  assert.deepEqual(Object.keys(rows), ['claude-fable-5-1', 'claude-fable-5-2', ...Object.keys(rows8).filter((k) => k !== 'claude-fable-5-1')]);
  assert.deepEqual(rows['claude-fable-5-2'], { input_rate_per_mtok: 8.0, output_rate_per_mtok: 40.0 });
  assert.deepEqual(Object.fromEntries(Object.entries(rows).filter(([k]) => k !== 'claude-fable-5-2')), rows8);
  assert.ok(source.startsWith(`${source8}; claude-fable-5-2 (host-policy-9): $8 / $40 per MTok`) && source.includes('2026-11-30'), source);
  // profiles: the same ids in the same order with the same keys; only the four fable profiles change
  assert.deepEqual(raw.profiles.map((p) => p.id), HP8_POLICY.profiles.map((p) => p.id));
  assert.deepEqual(raw.profiles.map((p) => Object.keys(p)), HP8_POLICY.profiles.map((p) => Object.keys(p)));
  for (const p of raw.profiles) if (!FABLE_IDS.includes(p.id)) assert.deepEqual(p, profileOf(HP8_POLICY, p.id), p.id);
  const fields = (id) => { const p = profileOf(raw, id); return [p.model, p['qualified-for'], p['qualified-at'], p['headroom-tested'], p.expires]; };
  assert.deepEqual(fields('cc-fable-medium'), ['claude-fable-5-2', ['fix', 'pin-tests'], '2026-12-01', 147000, '2027-01-15']);
  assert.deepEqual(fields('cc-fable-high'), ['claude-fable-5-2', ['fix', 'pin-tests'], '2026-12-01', 228000, '2027-01-15']);
  assert.deepEqual(fields('cc-fable-max'), ['claude-fable-5-2', [], null, 238000, '2027-01-15']);
  assert.deepEqual(fields('cc-fable-xhigh'), ['claude-fable-5-2', profileOf(HP8_POLICY, 'cc-fable-xhigh')['qualified-for'].filter((e) => e !== 'review@T3'), '2026-10-18', 340000, '2027-01-15']);
  for (const id of ['cc-fable-medium', 'cc-fable-high', 'cc-fable-max']) assert.equal(profileOf(raw, id).reviewer, 'host-declared (lead) from calibration-4, calibration-9 and calibration-10 grades (claude-fable-5-2)', id);
  assert.equal(profileOf(raw, 'cc-fable-xhigh').reviewer, profileOf(HP8_POLICY, 'cc-fable-xhigh').reviewer);
  assert.equal(loadPolicy(HP9_POLICY_PATH)['policy-revision'], 'host-policy-9');
});

test('host-policy-9 (I2): no 5-1 line is left typed - every line a fable profile held under revision 8 is kept under "5-1 history: " (the hold line as written), xhigh\'s @T3 lines reworded as host-declared on 5-2; no calibration-1..3 grade and no outcome reference stays readable', () => {
  const live = HP9_POLICY;
  for (const id of FABLE_IDS) {
    const before = profileOf(HP8_POLICY, id).evidence;
    const after = profileOf(live, id).evidence;
    assert.ok(after.every((e) => !/^calibration-[1-3]: /.test(e) && !e.startsWith('outcome:')), `${id}: a 5-1 line is still typed`);
    for (const e of before) {
      if (e === FABLE_HOLD) { assert.ok(after.includes(e), `${id}: the hold line as written`); continue; }
      if (id === 'cc-fable-xhigh' && /^[a-z-]+@T3: the lead-direct profile integrates/.test(e)) continue;
      assert.ok(after.includes(`${HISTORY}${e}`), `${id}: ${e}`);
    }
  }
  // xhigh: seven @T3 lines on 5-2, none for review; the 5-1 lead work is history inside each
  const x = profileOf(live, 'cc-fable-xhigh');
  const t3 = x.evidence.filter((e) => /^[a-z-]+@T3: /.test(e));
  assert.deepEqual(t3.map((e) => e.split(':')[0]), x['qualified-for']);
  for (const e of t3) assert.equal(e, `${e.split(':')[0]}: host-declared (lead) on claude-fable-5-2, not independent: the lead-direct profile integrates every unit of every tier and fixes inline; eligible only below direct-max-tokens; 5-1 history: U1-R11 d4c4bdb, U2-R15 d37652e`);
  assert.ok(x.evidence.some((e) => e.startsWith('review@T3 dropped 2026-12-01 (host-policy-9): rule 5.4')));
  // the frozen fixtures still name 5-1, and rate reads runs 1-3's fable cells as no live profile's
  assert.ok(FABLE_IDS.every((id) => profileOf(HP8_POLICY, id).model === 'claude-fable-5-1'));
});

test('host-policy-9 (I2): every 5-2 grade entry matches the trace - per fable profile the run-id and grade entries of calibration-4, -9 and -10 in run order, every cell\'s model claude-fable-5-2; review FAIL in calibration-10 for all four', () => {
  const live = HP9_POLICY;
  for (const id of FABLE_IDS) {
    const pr = profileOf(live, id);
    const key = id.replace(/^cc-/, '');
    const want = [];
    for (const r of FABLE_RUNS) {
      const o = runObs(r.n)[key];
      if (!o) continue;
      for (const [task, cat] of [['pin', 'pin-tests'], ['fix', 'fix']]) {
        const g = o[task];
        if (!g) continue;
        assert.deepEqual([o.usage[task].model, o.usage[task].run, o.usage[task].state], ['claude-fable-5-2', r.run, 'done'], `${key} calibration-${r.n} ${task}`);
        want.push(`calibration-${r.n}: ${g.category ?? cat}${g.tier === 'T1' ? '' : `@${g.tier}`} ${g.score === true ? 'PASS' : 'FAIL'} (n=1)`);
      }
      if (o['review-grade']) {
        assert.equal(o.usage.review.model, 'claude-fable-5-2', `${key} calibration-${r.n} review`);
        want.push(`calibration-${r.n}: review ${o['review-grade'].result} (n=1)`);
      }
      assert.ok(pr.evidence.some((e) => e.startsWith(`${r.run} (calibration-${r.n}): `) && e.includes(`trace/calibration-${r.n}/`)), `${id}: the run-id entry of calibration-${r.n}`);
    }
    assert.deepEqual(pr.evidence.filter(fiveTwoLine), want, id);
    assert.ok(want.includes('calibration-10: review FAIL (n=1)'), id);
    assert.ok(pr.evidence.some((e) => e.startsWith('review blocked 2026-12-01 (host-policy-9): calibration-10 review FAIL (rules 3 and 5.4); ') && e.includes(SAME_WINDOW)), `${id}: the review block, and why calibration-9 is not a later pass`);
  }
  assert.deepEqual(profileOf(live, 'cc-fable-max').evidence.filter(fiveTwoLine), ['calibration-9: review PASS (n=1)', 'calibration-10: review FAIL (n=1)']);
});

test('host-policy-9 (I3): medium\'s and high\'s qualified-for fail validation without their 5-2 calibration lines (and pass with them); review is held by no fable profile; max holds nothing', () => {
  for (const id of ['cc-fable-medium', 'cc-fable-high']) {
    const p = JSON.parse(readFileSync(HP9_OFF_PATH, 'utf8'));
    profileOf(p, id).evidence = profileOf(p, id).evidence.filter((e) => !fiveTwoLine(e));
    const path = archivedPath(LIVE_OFF_DIR, `host-policy-hp9-${refN += 1}.json`);
    writeFileSync(path, policyJson(p));
    exit2(() => loadPolicy(path), unsupported(id, 'fix', 'fix', 'T1'));
    // without only calibration-9's or only calibration-10's lines the entry still validates (the validator counts no
    // passes; the two-pass rule is the lead's), so the pin is on the 5-2 lines as a whole
    for (const fix of ['fix', 'pin-tests']) assert.ok(profileOf(HP9_POLICY, id).evidence.some((e) => new RegExp(`^calibration-(9|10): ${fix} PASS`).test(e)), `${id} ${fix}`);
  }
  assert.ok(FABLE_IDS.every((id) => !profileOf(HP9_POLICY, id)['qualified-for'].some((e) => e.split('@')[0] === 'review')));
  assert.deepEqual(profileOf(HP9_POLICY, 'cc-fable-max')['qualified-for'], []);
  // the two passes are on two tasks: the shared pack (calibration-9) and moonaliza-t1-u1-wire (calibration-10)
  const pack = (n) => JSON.parse(readFileSync(join(HERE, '..', '..', 'docs', 'evidence', '2026-11-30', `claude-code-calibration-${n}`, 'protocol.json'), 'utf8')).subject_pack;
  assert.notDeepEqual(pack(9), pack(10));
  assert.equal(pack(10).pack, 'moonaliza-t1-u1-wire');
});

test('host-policy-9 (I5): headroom-tested is the largest completed 5-2 cell graded PASS, rounded up to the next thousand - lowered for medium, high and xhigh (a lead decision), max set from its passing review, not its FAIL-graded 519281-token one', () => {
  for (const [id, [figure, tokens]] of Object.entries(HP9_HEADROOM)) {
    const key = id.replace(/^cc-/, '');
    assert.equal(profileOf(HP9_POLICY, id)['headroom-tested'], figure, id);
    assert.equal(Math.ceil(tokens / 1000) * 1000, figure, id);
    const cells = [];
    for (const r of FABLE_RUNS) {
      const o = runObs(r.n)[key];
      if (!o) continue;
      for (const task of ['pin', 'fix', 'review']) {
        const u = o.usage[task];
        if (!u || u.state !== 'done') continue;
        const pass = task === 'review' ? o['review-grade'].result === 'PASS' : o[task].score === true;
        cells.push({ tokens: u.tokens, pass });
      }
    }
    assert.equal(Math.max(...cells.filter((c) => c.pass).map((c) => c.tokens)), tokens, `${id}: the largest passing cell`);
  }
  assert.equal(runObs(10)['fable-max'].usage.review.tokens, 519281);
  for (const id of ['cc-fable-medium', 'cc-fable-high', 'cc-fable-xhigh']) assert.ok(profileOf(HP9_POLICY, id)['headroom-tested'] < profileOf(HP8_POLICY, id)['headroom-tested'], `${id}: lowered`);
});

test('host-policy-9 (I3-I4): cc-fable-medium and cc-fable-high are dispatchable for fix and pin-tests; cc-fable-max stays held (Gate 2 and dispatch refuse it, deviation included); review naming fable candidates blocks with "not qualified for review"', () => {
  const live = loadPolicy(HP9_OFF_PATH);
  for (const id of ['cc-fable-medium', 'cc-fable-high']) {
    const d = computeDecision(reqFor(live, 'pin-tests', { candidates: [id], difficultyTier: 'T1' }), live, []);
    assert.deepEqual([d.route, d.profile], ['delegate', id], id);
    const before = computeDecision(reqFor(loadPolicy(HP8_OFF_PATH), 'pin-tests', { candidates: [id], difficultyTier: 'T1' }), loadPolicy(HP8_OFF_PATH), []);
    assert.equal(before.route, 'blocked', `${id} under revision 8 (the hold)`);
  }
  const fables = ['cc-fable-medium', 'cc-fable-high', 'cc-fable-max'];
  for (const tier of ['T1', 'T2', 'T3', undefined]) {
    const d = computeDecision(reqFor(live, 'review', { candidates: fables, estimatedTokens: 100000, ...(tier ? { difficultyTier: tier } : {}) }), live, []);
    assert.equal(d.route, 'blocked', `review ${tier}`);
    for (const id of fables) assert.match(d.candidates[id].reason, new RegExp(`${id} not qualified for review(;|$)`), `${id} ${tier}`);
  }
  const m = computeDecision(reqFor(live, 'review', { candidates: ['cc-fable-max'], difficultyTier: 'T1', estimatedTokens: 100000 }), live, []);
  assert.match(m.candidates['cc-fable-max'].reason, /missing or stale capability fingerprint \(qualified-at null\)/);
  const trace = tmp();
  writeFileSync(join(trace, 'usage.jsonl'), '');
  assert.equal(cli(['decide', writeJson(reqFor(live, 'pin-tests', { taskId: 'hp9-max', difficultyTier: 'T1' })), '--trace', trace, '--policy', HP9_OFF_PATH]).code, 0);
  const ledger = readFileSync(join(trace, 'ledger.jsonl'), 'utf8');
  const dv = cli(['dispatch', 'hp9-max', 'cc-fable-max', '--project-stop', CLEAR_JSON, '--trace', trace, '--now', NOW, '--deviation', 'held profile', '--policy', HP9_OFF_PATH]);
  assert.equal(dv.code, 3, dv.stdout);
  assert.match(dv.stderr, /gate 2: missing or stale capability fingerprint \(qualified-at null\)/);
  assert.equal(readFileSync(join(trace, 'ledger.jsonl'), 'utf8'), ledger);
  // the identity tuple names 5-2, and the bound is priced at 5-2's $40 output rate (120000 tokens: $4.80)
  const r = cli(['decide', writeJson(reqFor(live, 'pin-tests', { taskId: 'hp9-high', candidates: ['cc-fable-high'], difficultyTier: 'T1' })), '--trace', tmp(), '--policy', HP9_OFF_PATH]);
  assert.equal(r.code, 0, r.stderr);
  assert.ok(r.stdout.includes(`Profile:           (cc-fable-high, ${live.harness.id}, anthropic, claude-fable-5-2, high, workflow-subagent/structured-output@1)`), r.stdout);
  assert.ok(r.stdout.includes('(work $4.80 + review $0.00 + brief overhead $0.80)'), r.stdout);
});

test('host-policy-9 routing: a sweep of revision 8 against revision 9 (every category, tier and undeclared, every breakpoint; default candidates, the fable profiles alone and each alone) moves only the bounds (delegate $0.20 lower, direct $10 per Mtok of work lower: the lead\'s 5-2 price), small reviews off the direct route, and pin-tests@T1 restricted to fable candidates', () => {
  const hp8 = loadPolicy(HP8_OFF_PATH);
  const live = loadPolicy(HP9_OFF_PATH);
  const outcome = (policy, category, over) => { try { return computeDecision(reqFor(policy, category, over), policy, []); } catch (e) { return { threw: e.message }; } };
  const marks = new Set([15000, ...[hp8, live].flatMap((p) => p.profiles.map((x) => x['headroom-tested'])), ...Object.values(live.categories).map((c) => c['median-tokens'])]);
  const sorted = [...marks].sort((a, b) => a - b);
  const sizes = new Set([1000, sorted.at(-1) + 1000]);
  sorted.forEach((m, i) => { for (const t of [m - 1, m, m + 1]) sizes.add(t); if (i) sizes.add(Math.floor((sorted[i - 1] + m) / 2)); });
  const sets = { default: {}, fable: { candidates: FABLE_IDS }, ...Object.fromEntries(FABLE_IDS.map((id) => [id, { candidates: [id] }])) };
  const cents = (x) => Math.round(x * 100);
  const round4 = (x) => Math.round(x * 1e4) / 1e4;
  const leadRate = (p) => p.prices[profileOf(p, p.economics['lead-direct-profile']).model].output_rate_per_mtok;
  const [leadRate8, leadRate9] = [leadRate(hp8), leadRate(live)];
  assert.deepEqual([leadRate8, leadRate9], [50, 40], 'the lead-direct profile\'s output rate: claude-fable-5-1, then claude-fable-5-2');
  const [overhead8, overhead9] = [hp8, live].map((p) => p.economics['delegate-overhead-tokens'] * leadRate(p) / 1e6);
  assert.deepEqual([overhead8, overhead9].map(round4), [1, 0.8]);
  const kinds = new Set();
  let compared = 0;
  const moved = new Set();
  for (const [name, set] of Object.entries(sets)) {
    for (const category of Object.keys(live.categories)) {
      for (const tier of [undefined, 'T1', 'T2', 'T3']) {
        for (const t of sizes) {
          const over = { ...set, estimatedTokens: t, ...(tier ? { difficultyTier: tier } : {}) };
          const [a, b] = [outcome(hp8, category, over), outcome(live, category, over)];
          const where = `${name} ${category} ${tier ?? 'undeclared'} ${t}`;
          compared += 1;
          if (category === 'review' && t <= 15000 && a.route === 'direct') {
            // the lead held review@T3: now T1 delegates to cc-sonnet-low when it is a candidate, everything else blocks
            const want = tier === 'T1' && name === 'default' ? ['delegate', 'cc-sonnet-low'] : ['blocked', null];
            assert.deepEqual([b.route, b.profile], want, where);
            moved.add(`review<=15000 ${tier === 'T1' && name === 'default' ? 'T1' : 'other'}`);
            continue;
          }
          if (category === 'pin-tests' && tier === 'T1' && a.route === 'blocked' && b.route === 'delegate') {
            assert.ok(name !== 'default' && ['cc-fable-medium', 'cc-fable-high'].includes(b.profile), where);
            assert.ok(t < (b.profile === 'cc-fable-medium' ? 147000 : 228000) && (b.profile === 'cc-fable-high' ? t >= 147000 || name === 'cc-fable-high' : true), where);
            moved.add(`pin-tests ${b.profile}`);
            continue;
          }
          // everything else: the same route, profile and reviewer; a bound lower by the lead's brief overhead only
          assert.deepEqual([b.route, b.profile, b['review-profile'], b['difficulty-tier'], b.threw], [a.route, a.profile, a['review-profile'], a['difficulty-tier'], a.threw], where);
          // every bound, by route kind (GPT review of #158): a delegate's falls by the brief overhead's change alone, exactly
          // $0.20, and no Fable profile works or reviews on it in either revision; a direct bound is the work alone at the
          // lead's rate, so it falls by $10 per Mtok of work; a blocked route has no bound. No other route kind occurs
          kinds.add(a.route);
          if (a.route === 'delegate') {
            assert.equal(cents(a['all-in-bound-usd']) - cents(b['all-in-bound-usd']), 20, `${where}: $0.20 lower`);
            // the chosen candidate's parts: the same work and review, the overhead $1.00 -> $0.80
            const [ca, cb] = [a.candidates[a.profile], b.candidates[b.profile]];
            assert.deepEqual([cb['work-bound-usd'], cb['review-bound-usd']], [ca['work-bound-usd'], ca['review-bound-usd']], `${where}: work and review unchanged`);
            assert.deepEqual([ca['overhead-bound-usd'], cb['overhead-bound-usd']], [round4(overhead8), round4(overhead9)], `${where}: the brief overhead`);
            for (const d of [a, b]) assert.ok(!FABLE_IDS.includes(d.profile) && !FABLE_IDS.includes(d['review-profile']), `${where}: no Fable profile on a delegate route`);
          } else if (a.route === 'direct') {
            assert.equal(a.profile, 'cc-fable-xhigh', where);
            assert.equal(a['all-in-bound-usd'], round4(t * leadRate8 / 1e6), `${where}: revision 8's direct bound`);
            assert.equal(b['all-in-bound-usd'], round4(t * leadRate9 / 1e6), `${where}: revision 9's direct bound`);
            assert.ok(Math.abs(a['all-in-bound-usd'] - b['all-in-bound-usd'] - t * (leadRate8 - leadRate9) / 1e6) < 2e-4, `${where}: $10 per Mtok of work lower`);
          } else {
            assert.deepEqual([a.route, a['all-in-bound-usd'], b['all-in-bound-usd']], ['blocked', null, null], where);
          }
          // no default route reaches a fable delegate
          if (name === 'default') assert.ok(!['cc-fable-max', 'cc-fable-high', 'cc-fable-medium'].includes(b.profile) && !FABLE_IDS.includes(b['review-profile']), where);
        }
      }
    }
  }
  assert.deepEqual([...moved].sort(), ['pin-tests cc-fable-high', 'pin-tests cc-fable-medium', 'review<=15000 T1', 'review<=15000 other']);
  assert.deepEqual([...kinds].sort(), ['blocked', 'delegate', 'direct'], 'every route kind the sweep met is checked');
  assert.ok(compared > 15000, `${compared} requests swept`);
  // the CLI records the revision
  const decided = cliDecide(reqFor(live, 'fix', { taskId: 'hp9-fix', difficultyTier: 'T1' }), HP9_OFF_PATH);
  assert.deepEqual([decided.bindings['policy-revision'], decided.decision.route, decided.decision.profile], ['host-policy-9', 'delegate', 'cc-haiku-high']);
});

test('host-policy-9: rate on the committed trace prints the 5-2 cells under the fable profiles and runs 1-3\'s fable cells under their protocol key; no PROPOSAL; the stats file is the committed one', () => {
  const trace = committedTrace();
  const r = rate({ traceDir: trace, policyPath: COMMITTED_POLICY_PATH, now: NOW });
  const lines = calibrationOf(r);
  for (const k of ['medium', 'high', 'xhigh']) {
    for (const l of [`CALIBRATION cc-fable-${k} pin-tests: 2 pass, 0 partial, 0 fail (calibration-9, calibration-10)`,
      `CALIBRATION cc-fable-${k} fix: 2 pass, 0 partial, 0 fail (calibration-9, calibration-10)`,
      `CALIBRATION cc-fable-${k} fix@T3: 1 pass, 0 partial, 0 fail (calibration-4)`,
      `CALIBRATION fable-${k} (no policy profile) fix: 3 pass, 0 partial, 0 fail (calibration-1, calibration-2, calibration-3)`]) assert.ok(lines.includes(l), l);
  }
  // review: calibration-9 PASS for all four, calibration-10 FAIL for all four, calibration-12 (G-3) PASS but for xhigh
  const reviews = '(calibration-9, calibration-10, calibration-12)';
  for (const l of [`CALIBRATION cc-fable-medium review: 2 pass, 0 partial, 1 fail ${reviews}`, `CALIBRATION cc-fable-high review: 2 pass, 0 partial, 1 fail ${reviews}`,
    `CALIBRATION cc-fable-xhigh review: 1 pass, 0 partial, 2 fail ${reviews}`, `CALIBRATION cc-fable-max review: 2 pass, 0 partial, 1 fail ${reviews}`]) assert.ok(lines.includes(l), l);
  assert.ok(!lines.some((l) => /^CALIBRATION fable-\S+ \(no policy profile\) .*calibration-(4|9|10|12)/.test(l)), 'no 5-2 cell is unattributed');
  assert.deepEqual([r.proposals, r.headroomProposals, r.text.split('\n').filter((l) => l.startsWith('PROPOSAL'))], [[], [], []]);
  assert.equal(readFileSync(join(trace, 'qualification-stats.json'), 'utf8'), readFileSync(join(HERE, 'trace', 'qualification-stats.json'), 'utf8'), 'the committed stats file is rate\'s on the committed trace');
});

test('README: the host-policy-9 qualification table matches the live policy row for row (15 rows), qualified-for in policy order, headroom, the 5-2 grades', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('### The table (host-policy-9, the live policy\'s profiles)');
  assert.ok(start >= 0 && start < readme.indexOf('### The table (host-policy-8'), 'the table, before revision 8\'s');
  const section = readme.slice(start, readme.indexOf('\n#', start + 1));
  const rows = section.split('\n').filter((l) => /^\| `cc-/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  assert.deepEqual(rows.map((r) => r[0]), HP9_POLICY.profiles.map((p) => `\`${p.id}\``));
  const grade = (p, run, cat) => (p.evidence.find((e) => e.startsWith(`calibration-${run}: ${cat} `)) ?? '').split(' ')[2] || '-';
  for (const p of HP9_POLICY.profiles) {
    const [, , qual, headroom, c4, t1, pin, fix, review] = rows.find((r) => r[0] === `\`${p.id}\``);
    assert.equal(qual, p['qualified-for'].join(', ') || 'none', `${p.id} qualified-for`);
    assert.equal(headroom, `${p['headroom-tested'] / 1000}k`, `${p.id} headroom-tested`);
    assert.equal(c4, grade(p, 4, 'fix@T3'), `${p.id} calibration-4`);
    assert.equal(t1, [[5, 'build-core'], [6, 'build-tests'], [7, 'research-collect'], [8, 'docs-mechanical']].map(([run, cat]) => grade(p, run, cat)).join(' / '), p.id);
    assert.deepEqual([pin, fix, review], ['pin-tests', 'fix', 'review'].map((cat) => `${grade(p, 9, cat)} / ${grade(p, 10, cat)}`), p.id);
  }
});

test('README: Fable re-bind on claude-fable-5-2 (host-policy-9) - the runs, 5-1 history, the profiles, review blocked and why, xhigh review@T3 dropped (rule 5.4 quoted from the rules), the contested grade, headroom lowered, the price row, the routing consequence as decide prints it; I1-I7; policy findings (host-policy-9); the fixture row', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('## Fable re-bind on claude-fable-5-2 (host-policy-9)');
  assert.ok(start > readme.indexOf('### Amendment A1') && start < readme.indexOf('## Qualification table'), 'the section, after revision 8\'s');
  const section = readme.slice(start, readme.indexOf('\n## ', start + 1));
  const flat = section.replace(/\s+/g, ' ');
  const rulesStart = readme.indexOf('### Qualification rules (the lead\'s, from host-policy-2)');
  const rules = readme.slice(rulesStart, readme.indexOf('\n### ', rulesStart + 1)).replace(/\n\s*>\s?/g, ' ').replace(/\s+/g, ' ');
  for (const q of ['blocks them until two later passes at that tier', 'is a fail for tier k and every higher tier']) assert.ok(rules.includes(q), q);
  assert.ok(flat.includes('"blocks them until two later passes at that tier"'));
  for (const r of FABLE_RUNS) assert.ok(flat.includes(`\`${r.run}\``) && flat.includes(`\`calibration-${r.n}\``), r.run);
  for (const s of [
    '`5-1 history: `', '(sha256 `72c6714a...`)', 'It prints no PROPOSAL', 'same launch window', '21:09Z',
    '**Review is blocked for all four**', 'so `review@T3` is dropped', 'C-1 0/3, C-2 1/3', 'recorded in the profile\'s evidence, not applied',
    '**Headroom is lowered**', '"Never lowered" was written for one model', 'input $8.00, output $40.00 per MTok',
    'brief overhead $1.00 -> $0.80', 'falls by $10 per Mtok of work', '$0.15 at the 15000-token limit', '**`review` of at most 15000 tokens**', '`<id> not qualified for review`',
    'to `cc-fable-medium` up to 146999 tokens', 'then `cc-fable-high` up to 227999', 'no Fable delegate wins any route'
  ]) assert.ok(flat.includes(s), `the section lacks: ${s}`);
  for (const [id, [figure, tokens]] of Object.entries(HP9_HEADROOM)) assert.ok(flat.includes(`${figure}`) && flat.includes(`${tokens}`), id);
  const decided = (category, over, i) => {
    const r = cli(['decide', writeJson(reqFor(HP9_POLICY, category, { taskId: `readme9-${i}`, ...over })), '--trace', tmp(), '--policy', HP9_OFF_PATH]);
    assert.equal(r.code, 0, r.stderr);
    const out = r.stdout.split('\n');
    const pickLine = (k) => out.find((l) => l.startsWith(`${k}:`));
    const profile = pickLine('Profile');
    const pr = HP9_POLICY.profiles.find((p) => profile.includes(`(${p.id},`));
    return [pickLine('Difficulty'), pickLine('DifficultyTier'), pickLine('Route'), pr ? profile.replace(pr.model, '<model>') : profile, pickLine('Reservations')].join('\n');
  };
  for (const [i, [category, over]] of [['review', { difficultyTier: 'T1', estimatedTokens: 10000 }], ['pin-tests', { difficultyTier: 'T1', candidates: ['cc-fable-medium', 'cc-fable-high', 'cc-fable-max'] }]].entries()) {
    const head = decided(category, over, i);
    assert.ok(section.includes(`\n${head}\n`), `${category}: the section lacks\n${head}`);
  }
  const applied = section.slice(section.indexOf('### How the Fable re-bind was applied (host-policy-9)'));
  for (const h of ['I1', 'I2', 'I3', 'I4', 'I5', 'I6', 'I7']) assert.match(applied, new RegExp(`\\n- \\*\\*${h}\\.\\*\\*`), h);
  const fStart = readme.indexOf('## Policy findings (host-policy-9)');
  assert.ok(fStart >= 0 && fStart < readme.indexOf('## Policy findings (host-policy-8)'), 'the revision-9 findings come first');
  const findings9 = readme.slice(fStart, readme.indexOf('## Policy findings (host-policy-8)')).replace(/\s+/g, ' ');
  assert.ok(findings9.includes('a direct bound by $10 per Mtok of work'), 'finding 3: the direct bound');
  assert.ok(!/every (all-in )?bound (is|falls|is \$0\.20)|lowers every all-in bound/.test(`${flat} ${findings9}`), 'no claim that every bound falls by $0.20');
  const row = readme.split('\n').find((l) => l.startsWith('| `trace/policies/host-policy-8.json` |'));
  assert.ok(row && row.includes(`(sha256 \`${HP8_SHA256.slice(0, 8)}...\`)`) && row.includes('never edited'), row);
  assert.ok(readme.split('\n').find((l) => l.startsWith('| `host-policy.json` |')).includes('since `host-policy-9` the four fable profiles'));
  // GPT review of #158: the qualification table's intro states each profile's reviewer and qualified-at as a table checked
  // against the live policy, and says what earlier revisions gave only in the past tense
  const introStart = readme.indexOf('## Qualification table');
  const introText = readme.slice(introStart, readme.indexOf('### Qualification rules'));
  const reviewerRows = introText.split('\n').filter((l) => /^\| `host-declared/.test(l)).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  const byReviewer = new Map();
  for (const p of HP9_POLICY.profiles) (byReviewer.get(p.reviewer) ?? byReviewer.set(p.reviewer, []).get(p.reviewer)).push(`\`${p.id}\` (${p['qualified-at'] ?? 'null'})`);
  assert.deepEqual(reviewerRows, [...byReviewer].map(([r, ids]) => [`\`${r}\``, ids.join(', ')]), 'one row per reviewer, every profile once, with its qualified-at');
  const intro = introText.replace(/\s+/g, ' ');
  assert.ok(!/ (carry|keep) (the reviewer )?`host-declared/.test(intro) && !/(keep|carry) their production qualifications/.test(intro), 'no present-tense reviewer or qualification claim outside the table');
  assert.ok(intro.includes("That superseded `cc-fable-high`'s 5-1 production qualifications") && intro.includes('the earlier reviewers of `cc-fable-max`, `cc-fable-high` and `cc-fable-medium`'), 'the host-policy-9 sentence');
  const rulesFlat = readme.slice(readme.indexOf('### Qualification rules'), readme.indexOf('### How calibration run 2 was applied')).replace(/\s+/g, ' ');
  assert.ok(!rulesFlat.includes('`cc-fable-high` keep their production qualifications'), 'the run-1 narrative is past tense');
});

// ---------------------------------------------------------------------------------------------
// host-policy-10: Gate 3 verification contracts (README 'Verification contracts (host-policy-10)'). Revision 9 frozen as
// trace/policies/host-policy-9.json; revision 10 adds the verification-contracts block and changes nothing else
// ---------------------------------------------------------------------------------------------
const HP9_SHA256 = '82f58ce602bb09ea6ce05494fa660df4883607015e5540719dba390561eb6a3d';
// the draft the owner ratifies: a command contract per name with a clear command, a review contract per review name
const HP10_TESTS = [['npx', 'vitest', 'run'], ['node', '--test'], ['python3', '-m', 'unittest']];
// a unit's test run names its test files (operands, no option: a name filter, --test-only or --passWithNoTests could run
// none); the full suite is the runner alone, nothing after it (GPT review of #193, finding 4)
// (break test of #193: `python3 -m unittest discover` is the runner alone, so discover is no operand for it)
const hp10Tests = (expect, extra = 'one-or-more-operands') => ({ kind: 'command', 'any-of': HP10_TESTS.map((argv) => ({ argv, expect, 'extra-args': extra, ...(extra !== 'none' && argv.includes('unittest') ? { 'not-operands': ['discover'] } : {}) })) });
const HP10_CONTRACTS = {
  typecheck: { kind: 'command', 'any-of': [{ argv: ['npm', 'run', 'typecheck'], expect: 'exit 0', 'extra-args': 'none' }, { argv: ['node', '--check'], expect: 'exit 0', 'extra-args': 'one-or-more-operands' }, { argv: ['python3', '-m', 'py_compile'], expect: 'exit 0', 'extra-args': 'one-or-more-operands' }] },
  lint: { kind: 'command', 'any-of': [{ argv: ['npm', 'run', 'lint'], expect: 'exit 0', 'extra-args': 'none' }, { argv: ['npx', 'eslint'], expect: 'exit 0', 'extra-args': 'one-or-more-operands' }, { argv: ['python3', 'tools/check_secrets.py'], expect: 'exit 0', 'extra-args': 'none' }] },
  'unit tests red-first': hp10Tests('red before the change, exit 0 after'),
  'the new tests green, guard-removal proofs': hp10Tests('exit 0; each guard removal turns a new test red'),
  'full-suite comparison vs baseline': { kind: 'command', 'any-of': [{ argv: ['python3', 'tools/run_regression.py'], expect: 'REGRESSION GATE: all checks PASS', 'extra-args': 'none' }, ...hp10Tests('no test that passed on the baseline fails', 'none')['any-of']] },
  'refute-first review': { kind: 'review' },
  'red-first pin per finding': hp10Tests('each new test red before its fix, exit 0 after'),
  'fresh re-review': { kind: 'review' },
  'the new tests green': hp10Tests('exit 0'),
  'guard-removal proof': hp10Tests('each guard removal turns a new test red')
};
// the names that are not commands: no contract, so their categories block at Gate 3 until the owner defines one
const HP10_UNCONTRACTED = ['findings carry reproductions; proofs re-run', 'preflight PASS', 'handoff 0', 'refute-first verifier', 'lead reads the diff', 'the lead reads the diff'];
const HP10_BLOCKED = ['review', 'research-collect', 'docs-mechanical', 'pin-tests'];
const noContract = (category) => `verification prerequisite missing: ${HP9_POLICY.categories[category].verification.filter((n) => HP10_UNCONTRACTED.includes(n)).map((n) => `${n} (no verification contract in the policy)`).join(', ')} (blocked before start)`;

test('fixture (host-policy-10): trace/policies/host-policy-9.json is the live policy as host-policy-10 started from it (sha256 82f58ce6...); it has no contracts, so as a frozen copy it keeps the archived text rule', () => {
  assert.ok(existsSync(HP9_POLICY_PATH), 'the host-policy-9 fixture exists');
  const bytes = readFileSync(HP9_POLICY_PATH);
  assert.equal(createHash('sha256').update(bytes).digest('hex'), HP9_SHA256);
  const raw = JSON.parse(bytes);
  assert.equal(raw['policy-revision'], 'host-policy-9');
  assert.equal(raw['verification-contracts'], undefined);
  assert.equal(loadPolicy(HP9_POLICY_PATH)['policy-revision'], 'host-policy-9');
  // the text rule: the stored build request's prose checks pass Gate 3 on the copy (its candidates fail later or not at all)
  const d = computeDecision(STORED_BUILD.request, loadPolicy(HP9_OFF_PATH), []);
  assert.ok(Object.values(d.candidates).every((c) => !/^verification prerequisite missing/.test(c.reason ?? '')), JSON.stringify(d.candidates));
});

test('host-policy-10: revision 9 plus "policy-revision": "host-policy-10" and the verification-contracts block after categories; every other field is revision 9\'s, keys in revision 9\'s order', () => {
  const raw = JSON.parse(readFileSync(COMMITTED_POLICY_PATH, 'utf8'));
  assert.equal(raw['policy-revision'], 'host-policy-10');
  const keys9 = Object.keys(HP9_POLICY);
  assert.deepEqual(Object.keys(raw), [...keys9.slice(0, keys9.indexOf('categories') + 1), 'verification-contracts', ...keys9.slice(keys9.indexOf('categories') + 1)]);
  for (const k of keys9) if (k !== 'policy-revision') assert.deepEqual(raw[k], HP9_POLICY[k], k);
  assert.deepEqual(raw['verification-contracts'], HP10_CONTRACTS);
  // every verification name a category lists has a contract or is one of the six that are not commands
  const names = [...new Set(Object.values(raw.categories).flatMap((c) => c.verification))];
  assert.deepEqual(names.filter((n) => !Object.hasOwn(HP10_CONTRACTS, n)).sort(), [...HP10_UNCONTRACTED].sort());
  assert.deepEqual(Object.keys(raw.categories).filter((c) => raw.categories[c].verification.some((n) => !Object.hasOwn(HP10_CONTRACTS, n))), HP10_BLOCKED);
  const live = loadPolicy(COMMITTED_POLICY_PATH);
  assert.equal(live['policy-revision'], 'host-policy-10');
  assert.equal(computeDecision(STORED_BUILD.request, live, []).route, 'blocked', 'the live policy is strict: not a frozen copy');
});

test('host-policy-10 routing: a sweep of revision 9 against revision 10 (every category, tier and undeclared, every breakpoint; default candidates and each profile alone) - with checks satisfying the contracts, build-core, build-ui, build-tests and fix decide exactly as under revision 9; review, research-collect, docs-mechanical and pin-tests block at Gate 3 on their uncontracted names; prose checks alone block every category', () => {
  const hp9 = loadPolicy(HP9_OFF_PATH);
  const live = loadPolicy(LIVE_OFF_PATH);
  const outcome = (policy, request) => { try { return computeDecision(request, policy, []); } catch (e) { return { threw: e.message }; } };
  const marks = new Set([15000, ...live.profiles.map((x) => x['headroom-tested']), ...Object.values(live.categories).map((c) => c['median-tokens'])]);
  const sorted = [...marks].sort((a, b) => a - b);
  const sizes = new Set([1000, sorted.at(-1) + 1000]);
  sorted.forEach((m, i) => { for (const t of [m - 1, m, m + 1]) sizes.add(t); if (i) sizes.add(Math.floor((sorted[i - 1] + m) / 2)); });
  const sets = { default: {}, ...Object.fromEntries(live.profiles.map((p) => [p.id, { candidates: [p.id] }])) };
  const routes = new Set();
  let compared = 0;
  for (const [name, set] of Object.entries(sets)) {
    for (const category of Object.keys(live.categories)) {
      for (const tier of [undefined, 'T1', 'T2', 'T3']) {
        for (const t of sizes) {
          const over = { ...set, estimatedTokens: t, ...(tier ? { difficultyTier: tier } : {}) };
          const prose = reqFor(live, category, over);
          const both = { ...prose, acceptanceChecks: [...prose.acceptanceChecks, ...contractChecks(live, category)] };
          const [a, b] = [outcome(hp9, both), outcome(live, both)];
          const where = `${name} ${category} ${tier ?? 'undeclared'} ${t}`;
          compared += 1;
          if (!HP10_BLOCKED.includes(category)) {
            assert.deepEqual(b, a, where);
            routes.add(`${category} ${a.route}`);
          } else {
            assert.equal(b.route, 'blocked', where);
            for (const [id, ca] of Object.entries(a.candidates ?? {})) {
              const cb = b.candidates[id];
              if (!ca.eligible && ca['first-failing-gate'] <= 2) assert.deepEqual(cb, ca, `${where} ${id}: Gates 1-2 unchanged`);
              else assert.deepEqual([cb.eligible, cb['first-failing-gate'], cb.reason], [false, 3, noContract(category)], `${where} ${id}`);
            }
          }
          // the revision-9 prose checks alone satisfy no command contract
          if (!HP10_BLOCKED.includes(category)) {
            const p = outcome(live, prose);
            assert.equal(p.route, 'blocked', `${where}: prose checks`);
            assert.ok(Object.values(p.candidates).every((c) => !c.eligible && c['first-failing-gate'] <= 3), `${where}: prose checks`);
          }
        }
      }
    }
  }
  // every route kind each contracted category reaches under revision 9 is met (build-core has no delegate: no profile holds it)
  assert.deepEqual([...routes].sort(), ['build-core blocked', 'build-core direct', 'build-tests blocked', 'build-tests delegate', 'build-tests direct', 'build-ui blocked', 'build-ui delegate', 'build-ui direct', 'fix blocked', 'fix delegate', 'fix direct']);
  assert.ok(compared > 10000, `${compared} requests swept`);
  // the stored build request as written: Gate 3 names each command contract it misses, with every alternative
  const stored = computeDecision(STORED_BUILD.request, live, []);
  const missing = (n) => missingText(n, HP10_CONTRACTS[n]);
  assert.equal(stored.candidates['cc-opus-high'].reason, `verification prerequisite missing: ${['typecheck', 'lint', 'unit tests red-first', 'full-suite comparison vs baseline'].map(missing).join(', ')} (blocked before start)`);
  // the CLI records the revision
  const decided = cliDecide({ ...reqFor(live, 'fix', { taskId: 'hp10-fix', difficultyTier: 'T1' }), acceptanceChecks: contractChecks(live, 'fix') }, LIVE_OFF_PATH);
  assert.deepEqual([decided.bindings['policy-revision'], decided.decision.route, decided.decision.profile], ['host-policy-10', 'delegate', 'cc-haiku-high']);
});

test('host-policy-10 contracts: what satisfies them - a plain argv starting with an alternative and its exact expect; a shell operator, a wrapper, another expect or the name in prose does not', () => {
  const live = loadPolicy(LIVE_OFF_PATH);
  const rest = contractChecks(live, 'fix').slice(1);   // fix: red-first pin per finding, full-suite comparison vs baseline
  const pin = (check) => computeDecision(req({ category: 'fix', difficultyTier: 'T1', acceptanceChecks: [check, ...rest] }), live, []).route;
  const expect = 'each new test red before its fix, exit 0 after';
  for (const command of ['npx vitest run tests/a.test.ts', 'node --test hosts/claude-code/route.test.mjs', 'python3 -m unittest tools/test_redact_text.py', "node --test 'a b.test.mjs'", 'python3 -m unittest tests.test_discover', 'npx vitest run discover', "node --test 'a(b).test.mjs'"]) {
    assert.equal(pin({ command, expect }), 'delegate', command);
  }
  for (const [command, e] of [
    ['echo node --test', expect], ['node --test || true', expect], ['node --test; true', expect], ['node --test > /dev/null', expect],
    ['NODE_OPTIONS=x node --test', expect], ['npx node --test', expect], ['node --check', expect], ['node  --test-only', expect],
    ['node --test $(ls)', expect], ['red-first pin per finding', expect], ['node --test', 'exit 0'], ['node --test', `${expect} `],
    // GPT review of #193, finding 4: an option that narrows or empties the run
    ["node --test --test-name-pattern='^NEVER_MATCH$'", expect], ['node --test --test-only a.test.mjs', expect], ['npx vitest run -t never', expect],
    ['npx vitest run --passWithNoTests', expect], ['python3 -m unittest -k never', expect], ['node --test a.test.mjs --test-skip-pattern=x', expect],
    // a new test is named: the runner alone runs whatever it discovers, and node --test in a folder with no test file exits 0
    ['node --test', expect], ['npx vitest run', expect], ['python3 -m unittest', expect], ["node --test ''", expect],
    // break test of #193 (H8): a quoted pattern is no file - node --test expands it itself, and one that matches nothing
    // runs no test and exits 0
    ["node --test 'nomatch-*.test.mjs'", expect], ["node --test 'a?.test.mjs'", expect], ["node --test '[ab].test.mjs'", expect],
    ["npx vitest run 'x{a,b}.test.ts'", expect], ['node --test a.test.mjs b\\*.test.mjs', expect],
    // second break test of #193 (H1): an extglob is a pattern too, and node --test '@(x).test.mjs' runs nothing, exit 0
    ["node --test '@(x).test.mjs'", expect], ["node --test '+(x).test.mjs'", expect], ["node --test '!(x).test.mjs'", expect],
    // and `python3 -m unittest discover` is the runner alone, in any letter case, with or without its folder
    ['python3 -m unittest discover', expect], ['python3 -m unittest Discover', expect], ['python3 -m unittest discover tests', expect], ['python3 -m unittest tests.test_a DISCOVER', expect]
  ]) assert.equal(pin({ command, expect: e }), 'blocked', `${command} / ${e}`);
  // the full suite is the runner with nothing after it
  const [pinCheck, suite] = contractChecks(live, 'fix');
  const full = (command, e = suite.expect) => computeDecision(req({ category: 'fix', difficultyTier: 'T1', acceptanceChecks: [pinCheck, { command, expect: e }] }), live, []).route;
  assert.deepEqual([full('python3 tools/run_regression.py'), full('npx vitest run', 'no test that passed on the baseline fails'), full('node --test', 'no test that passed on the baseline fails')], ['delegate', 'delegate', 'delegate']);
  for (const [command, e] of [['python3 tools/run_regression.py --only x', suite.expect], ['npx vitest run tests/a.test.ts', 'no test that passed on the baseline fails'], ['node --test a.test.mjs', 'no test that passed on the baseline fails']]) {
    assert.equal(full(command, e), 'blocked', command);
  }
  // typecheck and lint by script: the script alone (npm run typecheck --if-present exits 0 when there is no script)
  const build = contractChecks(live, 'build-ui');
  const tcLive = (command) => computeDecision(req({ category: 'build-ui', acceptanceChecks: [{ command, expect: 'exit 0' }, ...build.slice(1)] }), live, []);
  assert.equal(tcLive('npm run typecheck').route, 'delegate');
  assert.equal(tcLive('npm run typecheck --if-present').route, 'blocked');
  assert.equal(tcLive('node --check --eval 1').route, 'blocked');
  // a file checker with no file checks nothing (node --check alone exits 0): node --check, python3 -m py_compile and npx
  // eslint need an operand
  for (const c of ['node --check hosts/claude-code/route.mjs', 'python3 -m py_compile tools/check_secrets.py', 'node --check a.mjs b.mjs']) assert.equal(tcLive(c).route, 'delegate', c);
  for (const c of ['node --check', 'python3 -m py_compile', 'node --check -']) assert.equal(tcLive(c).route, 'blocked', c);
  const lintLive = (command) => computeDecision(req({ category: 'build-ui', acceptanceChecks: [build[0], { command, expect: 'exit 0' }, ...build.slice(2)] }), live, []).route;
  assert.equal(live.categories['build-ui'].verification[1], 'lint');
  for (const c of ['npx eslint .', 'npx eslint hosts/claude-code/route.mjs', 'npm run lint', 'python3 tools/check_secrets.py']) assert.equal(lintLive(c), 'delegate', c);
  for (const c of ['npx eslint', 'npx eslint --max-warnings=999 .', 'npm run lint --if-present', 'python3 tools/check_secrets.py x']) assert.equal(lintLive(c), 'blocked', c);
});

test('README: Verification contracts (host-policy-10) - the old text match and why, the contract format, the contracts table matching the live policy, the uncontracted names and the four blocked categories, the frozen-copy rule, the routing consequence, J1-J5; the Gate 1 and Gate 3 rows; policy findings (host-policy-10); the fixture row; the current revision', () => {
  const readme = readFileSync(join(HERE, 'README.md'), 'utf8');
  const start = readme.indexOf('## Verification contracts (host-policy-10)');
  assert.ok(start > readme.indexOf('### How the Fable re-bind was applied (host-policy-9)') && start < readme.indexOf('## Qualification table'), 'the section, after revision 9\'s');
  const section = readme.slice(start, readme.indexOf('## Qualification table'));
  const flat = section.replace(/\s+/g, ' ');
  for (const s of [
    '`{"command": "echo unittest", "expect": "done"}` satisfied `unittest`', 'character for character',
    '`node --test || true`, `echo node --test`, `NODE_OPTIONS=x node --test`', '`<name> (no verification contract in the policy)`',
    '`review`, `research-collect`, `docs-mechanical` and `pin-tests` block at Gate 3', '`host-policy-1` to `host-policy-9`',
    'case-insensitive match of the name in a check\'s command or expect', 'decide exactly as under revision 9',
    '(sha256 `82f58ce6...`)', 'becomes host-policy-11',
    // GPT review of #193: expansions (finding 3), what may follow the argv (finding 4), content identity (finding 2)
    'no unquoted `* ? [ ] { } ~`', '`"extra-args"`', '`"one-or-more-operands"`', 'a relabelled or edited copy is read structurally',
    // the break test of #193: quoted patterns and discover (H8), an edited loaded copy (H12), the folder's spelling (H13)
    'none holds `* ? [ ] { }`, even quoted', "nor an extglob's `@(`, `+(` or `!(`", '`"not-operands"`', 'Each `python3 -m unittest` alternative that takes one or more operands lists `"not-operands": ["discover"]`',
    'a loaded copy that a caller edits in memory is read structurally too', '`trace/policies` in lower case'
  ]) assert.ok(flat.includes(s), `the section lacks: ${s}`);
  // the contracts table: one row per contract (the two review names share one), each alternative, what may follow its argv
  // and its expect as the live policy has it
  const rows = section.split('\n').filter((l) => /^\| (`|\|)/.test(l) && !l.startsWith('|---')).map((l) => l.split('|').slice(1, -1).map((c) => c.trim()));
  const runners = HP10_TESTS.map((a) => a.join(' '));
  const AFTER = { nothing: 'none', 'operands only': 'operands', 'one or more operands': 'one-or-more-operands', anything: 'any' };
  const shown = [];
  let name = null;
  for (const [n, alts, after, expect] of rows) {
    if (n) name = n;
    if (alts === 'review contract') { for (const r of n.split(', ')) shown.push([r.replace(/`/g, ''), 'review']); continue; }
    const argvs = alts === 'the three test runners' ? runners : alts.split(', ').map((a) => a.replace(/`/g, ''));
    for (const a of argvs) shown.push([name.replace(/`/g, ''), a, AFTER[after], expect.replace(/`/g, '')]);
  }
  const want = Object.entries(COMMITTED_POLICY['verification-contracts']).flatMap(([n, c]) => (c.kind === 'review' ? [[n, 'review']] : c['any-of'].map((x) => [n, x.argv.join(' '), x['extra-args'], x.expect])));
  assert.deepEqual(shown.sort(), want.sort());
  for (const n of HP10_UNCONTRACTED) assert.ok(flat.includes(`\`${n}\``), n);
  const applied = section.slice(section.indexOf('### How host-policy-10 was applied'));
  for (const j of ['J1', 'J2', 'J3', 'J4', 'J5']) assert.match(applied, new RegExp(`\\n- \\*\\*${j}\\.\\*\\*`), j);
  // the enforcement rows
  const rowOf = (head) => readme.split('\n').find((l) => l.startsWith(`| ${head} |`));
  for (const s of ['denies every candidate at Gate 1 whatever data classes are declared', '`[redacted: <class>]`', '`inputs-sha256` is of that copy', 'A credential-shaped `taskId` or candidate id', 'never less than `check_secrets.py` finds', 'U+001C to U+001F and U+0085',
    'the one line the decision file writes them on', 'the Brief\'s branch hint', 'once a sequence number follows it', 'without the text near the error', 'a credential-shaped `--deviation` reason', 'are numbered, `#2`']) assert.ok(rowOf('Permissions, data classes, project stops').includes(s), s);
  for (const s of ['**enforced** structurally (host-policy-10)', 'a name with no contract blocks Gate 3', '(`echo unittest` does not satisfy `unittest`)', 'keeps the archived text rule', 'what may follow it', 'with the content it was frozen with']) assert.ok(rowOf('Verification prerequisites').includes(s), s);
  // the findings, before revision 9's; the fixture row; the current revision
  const fStart = readme.indexOf('## Policy findings (host-policy-10)');
  assert.ok(fStart >= 0 && fStart < readme.indexOf('## Policy findings (host-policy-9)'), 'the revision-10 findings come first');
  const findings = readme.slice(fStart, readme.indexOf('## Policy findings (host-policy-9)')).replace(/\s+/g, ' ');
  for (const s of ['`npm run typecheck --if-present`', 'An environment prefix satisfies nothing', 'The expect is matched exactly', 'has no alternative', 'Four categories block', 'The skill\'s text does not say it yet', '`policy source changed after freeze`', 'Gate 1 denies a little more than `check_secrets.py`', 'The full suite is the runner alone, so a contract cannot tell']) assert.ok(findings.includes(s), s);
  const row = readme.split('\n').find((l) => l.startsWith('| `trace/policies/host-policy-9.json` |'));
  assert.ok(row && row.includes(`(sha256 \`${HP9_SHA256.slice(0, 8)}...\`)`) && row.includes('never edited') && row.includes('archived text rule'), row);
  assert.ok(rowOf('`host-policy.json`').includes('Current revision: `host-policy-10`'));
});

// eighth break test of #193 (GPT review, round 34: R34-1), reproduced at 16cdfab: an append that wrote its whole line and
// failed, whose cut worked, and whose line another process wrote back to the same ledger before the read-back, was said
// to hold a line that "could not be cut off", though the cut had worked. The read-back shows only that the ledger held
// the line after the cut was tried, which is now what is said; a cut that failed reads the same, and is said the same
test('eighth break test of #193 (R34-1): a whole line read back after the cut is said as read back after the cut was tried, whether the cut failed or another process wrote the line back', () => {
  // another process's act, captured before the hooks: not this run's
  const { openSync: openFile, writeSync: writeFile, closeSync: closeFile } = FS;
  const appendAsAnother = (path, text) => {
    const fd = openFile(path, 'a');
    try { writeFile(fd, text); } finally { closeFile(fd); }
  };
  const wholeLine = (id) => `cannot append to ledger.jsonl (EIO); the whole line was written, and ledger.jsonl held it when it was read back after this run tried to cut it off: check it before the next run; decision file ${id}-2.json is kept for that line, and its path named the file this run wrote when it was looked at: check it before the next run`;
  for (const [what, id, cutWorks] of [
    ['GPT\'s counterexample: the cut worked, and the line was written back to the same ledger before the read-back', 'r34-1', true],
    ['the cut failing (EPERM), and nothing written back', 'r34-2', false]
  ]) {
    const t = tmp();
    run(req({ taskId: id }), { traceDir: t });
    const store = join(t, 'ledger.jsonl');
    const before = readFileSync(store, 'utf8');
    let line = null;
    let appended = null;
    let cut = 0;
    let acts = 0;
    const hooks = {
      appendFileSync: (orig) => (fd, text) => { orig(fd, text); line = String(text); appended = fd; throw fsError('EIO'); },
      ftruncateSync: (orig) => (fd, ...rest) => {
        if (fd !== appended) return orig(fd, ...rest);
        cut += 1;
        if (!cutWorks) throw fsError('EPERM');
        orig(fd, ...rest);
        // the cut worked: the ledger holds what it held before, and nothing more
        assert.equal(readFileSync(store, 'utf8'), before, `${what}: the cut left the ledger as it was`);
        appendAsAnother(store, line);
        acts += 1;
      }
    };
    const open = openFds();
    assert.throws(() => withFs(hooks, () => run(req({ taskId: id, now: '2026-10-17T19:30:00Z' }), { traceDir: t })), { code: 4, message: wholeLine(id) }, what);
    assert.equal(cut, 1, `${what}: the cut was tried once`);
    assert.equal(acts, cutWorks ? 1 : 0, `${what}: the line was written back ${cutWorks ? 'once' : 'never'}`);
    assert.ok(line !== null && line.endsWith('\n') && line.includes(`"${id}"`), `${what}: this run's whole line was written`);
    assert.equal(readFileSync(store, 'utf8'), `${before}${line}`, `${what}: the ledger holds what it held before and the line`);
    assert.ok(existsSync(join(t, 'decisions', `${id}-2.json`)), `${what}: the decision file is kept for that line`);
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(openFds(), open, `${what}: no descriptor is left open`);
  }
});

// eighth break test of #193 (H3), reproduced at 16cdfab: an append that wrote every byte of its line but the newline
// (a file size limit, or a full disk, can stop a write there) and could not cut it off left a last line that reads as a
// whole record. The next run's refusal said the lead adds the missing newline to a whole record, "which changes no
// record", and adding it recorded the command that failed. The refusal now gives the README's rule: a last line left by
// a failed append is removed, even one that reads as a whole record (and, since GPT review of #193, round 35: R35-1, only
// once the lead knows the line came from it: after a command's append that wrote before it failed, as this one says)
test('eighth break test of #193 (H3): a last line a failed append wrote whole but for its newline is removed by the refusal\'s rule, not given its newline', () => {
  const t = tmp();
  run(req({ taskId: 'h3-1' }), { traceDir: t });
  const store = join(t, 'ledger.jsonl');
  const before = readFileSync(store, 'utf8');
  const allButNewline = (code) => (orig) => (fd, text) => { orig(fd, String(text).slice(0, -1)); throw fsError(code); };
  assert.throws(() => withFs(onAppend(store, { appendFileSync: allButNewline('EFBIG'), ftruncateSync: failing('EPERM') }), () => dispatch('h3-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: t, policyPath: POLICY_PATH, now: NOW })), { code: 4, message: 'cannot append to ledger.jsonl (EFBIG); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run' });
  // the last line is the failed command's whole record, without its newline
  const last = readFileSync(store, 'utf8').slice(before.length);
  assert.ok(!last.endsWith('\n'), 'the newline was not written');
  const rec = JSON.parse(last);
  assert.deepEqual([rec['task-id'], rec.kind, rec.seq], ['h3-1', 'dispatch', 2], 'it reads as a whole record of the dispatch that failed');
  const refusal = `ledger does not end with a newline (last line unterminated: written by hand, or part or all of a line an append failed to finish); refusing to read or append (${store}); the lead keeps a copy of the ledger and changes it only once it knows where the last line came from: a line an append failed to finish is removed, even one that reads as a whole record (an append can fail with only its newline unwritten), and can be one only after a command's append to ledger.jsonl that wrote before it failed (a command whose message says nothing was appended or nothing is recorded, or says no more of ledger.jsonl than that it cannot append to it, wrote nothing; any other message leaves open whether it wrote); a line written by hand gets the missing newline if it is a whole record, which changes no record, and is removed if it is part of one; a line whose origin is not known is left as it is`;
  assert.throws(() => status('h3-1', { traceDir: t, policyPath: POLICY_PATH }), { code: 4, message: refusal });
  // the rule followed: the line removed, the ledger is what it was, and the task is dispatched once, by the next command
  writeFileSync(store, before);
  assert.deepEqual(readLedger(t).map((r) => `${r.kind} ${r.seq}`), ['decision 1']);
  dispatch('h3-1', 'cc-opus-high', { projectStop: CLEAR, traceDir: t, policyPath: POLICY_PATH, now: NOW });
  assert.deepEqual(readLedger(t).map((r) => `${r.kind} ${r.seq}`), ['decision 1', 'dispatch 2']);
});

// eighth break test of #193 (H4), reproduced at 16cdfab: a folder this run made that stood empty when it was looked at
// and could not be removed was named with "remove it", though another run, waiting on the same trace, could put its lock
// in it after the look; a lead removing it then removes that run's lock while it runs. The look is now said as what it
// showed, and the removal is conditional, as the folders' above it were
test('eighth break test of #193 (H4): a folder this run made and could not remove is named for removal only if it is still empty', () => {
  for (const [what, other] of [['another run put its lock in it after the look', true], ['nothing put in it', false]]) {
    const base = tmp();
    const trace = join(base, 'p', 't');
    let looked = 0;
    const hooks = {
      rmdirSync: (orig) => (p, ...rest) => { if (String(p) === trace) throw fsError('EBUSY'); return orig(p, ...rest); },
      readdirSync: (orig) => (p, ...rest) => {
        const out = orig(p, ...rest);
        if (String(p) === trace) {
          looked += 1;
          if (other) writeFileSync(join(trace, 'route.lock'), `${JSON.stringify({ pid: 1, command: 'decide', since: NOW })}\n`);
        }
        return out;
      }
    };
    // an invalid request (exit 2): the command writes nothing, so the folders the lock made are removed again
    assert.throws(() => withFs(hooks, () => run(req({ taskId: 'h4-1', dataClasses: [] }), { traceDir: trace })), { code: 2, message: `invalid request: declare at least one data class; ${trace} was made by this run and could not be removed (EBUSY), and was empty when it was looked at: remove it if it is still empty, then the folders above it up to ${join(base, 'p')}, which this run made, if they are empty` }, what);
    assert.equal(looked, 1, `${what}: the folder was looked at once`);
    assert.equal(existsSync(join(trace, 'route.lock')), other, `${what}: the other run's lock ${other ? 'stands' : 'was never there'}`);
  }
});

// GPT review of #193, round 35 (R35-1), on ac4643d: the ledger's refusal of an unterminated last line told the lead to
// remove it "if a command said it cannot append to ledger.jsonl". A command that wrote nothing says that too: here a
// whole record written by hand without its newline lands after the command read the ledger and before its append, the
// append finds the ledger not as it read it and writes nothing, and the rule had the lead remove the hand-written record.
// The refusal now names a failed append as the line's origin only after a command's append that wrote before it failed,
// and has the lead keep a copy and change the ledger only once it knows where the line came from
test('GPT review of #193, round 35 (R35-1): a line written by hand while a command read the ledger is not removed by the refusal\'s rule', () => {
  const t = tmp();
  run(req({ taskId: 'r35-1' }), { traceDir: t });
  const store = join(t, 'ledger.jsonl');
  const before = readFileSync(store, 'utf8');
  // a whole record of another task, as the lead would write it by hand, without its newline
  const other = tmp();
  run(req({ taskId: 'r35-hand' }), { traceDir: other });
  const hand = readFileSync(join(other, 'ledger.jsonl'), 'utf8').replace(/\n$/, '');
  assert.ok(!hand.includes('\n'), 'one line');
  // written after the command read the ledger, before its append (as the append makes its folder)
  assert.throws(() => withFs(atAppend(t, () => appendFileSync(store, hand)), () => dispatch('r35-1', 'cc-opus-high', API(t))), { code: 4, message: STALE('ledger.jsonl') });
  assert.equal(readFileSync(store, 'utf8'), before + hand, 'nothing was appended: the last line is the one written by hand');
  // what the refusal's rule asks of the command's message: this one says nothing was appended, so the line is not its own
  assert.match(STALE('ledger.jsonl'), /nothing was appended/);
  const refusal = `ledger does not end with a newline (last line unterminated: written by hand, or part or all of a line an append failed to finish); refusing to read or append (${store}); ${'the lead keeps a copy of the ledger and changes it only once it knows where the last line came from: a line an append failed to finish is removed, even one that reads as a whole record (an append can fail with only its newline unwritten), and can be one only after a command\'s append to ledger.jsonl that wrote before it failed (a command whose message says nothing was appended or nothing is recorded, or says no more of ledger.jsonl than that it cannot append to it, wrote nothing; any other message leaves open whether it wrote); a line written by hand gets the missing newline if it is a whole record, which changes no record, and is removed if it is part of one; a line whose origin is not known is left as it is'}`;
  assert.throws(() => status('r35-1', { traceDir: t, policyPath: POLICY_PATH }), { code: 4, message: refusal });
  // the rule followed for a whole record written by hand: its newline added, it is kept, and the command runs again
  appendFileSync(store, '\n');
  assert.deepEqual(readLedger(t).map((r) => `${r['task-id']} ${r.kind} ${r.seq}`), ['r35-1 decision 1', 'r35-hand decision 1']);
  dispatch('r35-1', 'cc-opus-high', API(t));
  assert.deepEqual(readLedger(t).map((r) => `${r['task-id']} ${r.kind} ${r.seq}`), ['r35-1 decision 1', 'r35-hand decision 1', 'r35-1 dispatch 2']);
  assert.ok(!existsSync(join(t, 'route.lock')), 'the lock is released');
});

// GPT review of #193, round 35 (R35-2), on ac4643d: an append that wrote part of its line, whose ledger read back as
// neither what it held nor that with the whole line, was said to be one that "could not be restored to what it held",
// though a cut that worked, followed by another process changing the ledger before the read-back, reads the same. The
// message now says what the read-back and the look showed, and that the undo is not confirmed
test('GPT review of #193, round 35 (R35-2): a ledger read back as neither what it held nor that with the line is said as read back, whether the cut failed or another process changed it', () => {
  // another process's act, captured before the hooks: not this run's
  const { openSync: openFile, writeSync: writeFile, closeSync: closeFile } = FS;
  const appendAsAnother = (path, text) => {
    const fd = openFile(path, 'a');
    try { writeFile(fd, text); } finally { closeFile(fd); }
  };
  const notConfirmed = (id) => `cannot append to ledger.jsonl (EIO); ledger.jsonl held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run; decision file ${id}-2.json is kept: if its path still names the file this run wrote, with no other name, remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run`;
  for (const [what, id, cutWorks] of [
    ['GPT\'s counterexample: the cut worked, and another process wrote to the ledger before the read-back', 'r35-2', true],
    ['the cut failing (EPERM), and nothing written by another', 'r35-3', false]
  ]) {
    const t = tmp();
    run(req({ taskId: id }), { traceDir: t });
    const store = join(t, 'ledger.jsonl');
    const before = readFileSync(store, 'utf8');
    let part = null;
    let appended = null;
    let cut = 0;
    let acts = 0;
    const hooks = {
      appendFileSync: (orig) => (fd, text) => { part = String(text).slice(0, 10); orig(fd, part); appended = fd; throw fsError('EIO'); },
      ftruncateSync: (orig) => (fd, ...rest) => {
        if (fd !== appended) return orig(fd, ...rest);
        cut += 1;
        if (!cutWorks) throw fsError('EPERM');
        orig(fd, ...rest);
        // the cut worked: the ledger holds what it held before, and nothing more
        assert.equal(readFileSync(store, 'utf8'), before, `${what}: the cut left the ledger as it was`);
        appendAsAnother(store, 'x');
        acts += 1;
      }
    };
    const open = openFds();
    assert.throws(() => withFs(hooks, () => run(req({ taskId: id, now: '2026-10-17T19:30:00Z' }), { traceDir: t })), { code: 4, message: notConfirmed(id) }, what);
    assert.equal(cut, 1, `${what}: the cut was tried once`);
    assert.equal(acts, cutWorks ? 1 : 0, `${what}: another process wrote ${cutWorks ? 'once' : 'never'}`);
    assert.equal(readFileSync(store, 'utf8'), `${before}${cutWorks ? 'x' : part}`, `${what}: the ledger holds what it held before and ${cutWorks ? "the other process's byte" : 'the part of the line'}`);
    assert.ok(existsSync(join(t, 'decisions', `${id}-2.json`)), `${what}: the decision file is kept`);
    assert.ok(!existsSync(join(t, 'route.lock')), `${what}: the lock released`);
    assert.equal(openFds(), open, `${what}: no descriptor is left open`);
  }
});

// ninth break test of #193 (R36-1, from GPT's round-36 review), on 370bd1c: the refusal listed the messages of a
// command that wrote nothing, but did not say that a message outside them leaves open whether the command wrote: an
// append that wrote nothing and one that wrote part of its line, which was then cut off, both say the ledger was read
// back as it was. The refusal now says so
test('ninth break test of #193 (R36-1): an append that wrote nothing and one whose part was cut off say the same, and the refusal takes neither to show that the command wrote', () => {
  const t = tmp();
  run(req({ taskId: 'r36-1' }), { traceDir: t });
  const store = join(t, 'ledger.jsonl');
  const before = readFileSync(store, 'utf8');
  const said = [];
  for (const [what, make, wrote] of [['nothing written', failing('ENOSPC'), false], ['half the line written, then cut off', failingHalfway('ENOSPC'), true]]) {
    let written = 0;
    let cut = 0;
    const counting = (orig) => (fd, text) => make((f, s) => { written += Buffer.byteLength(String(s)); return orig(f, s); })(fd, text);
    const cutting = (orig) => (...rest) => { cut += 1; return orig(...rest); };
    let message = null;
    try {
      withFs({ appendFileSync: counting, ftruncateSync: cutting }, () => run(req({ taskId: 'r36-2' }), { traceDir: t }));
    } catch (e) {
      assert.equal(e.code, 4, what);
      message = e.message;
    }
    assert.ok(message !== null, `${what}: the command failed`);
    assert.equal(written > 0, wrote, `${what}: ${wrote ? 'part of the line was' : 'nothing was'} written`);
    assert.equal(cut, wrote ? 1 : 0, `${what}: the cut was ${wrote ? '' : 'not '}made`);
    assert.equal(readFileSync(store, 'utf8'), before, `${what}: the ledger read back as it was`);
    assert.doesNotMatch(message, /nothing was appended|nothing is recorded/, `${what}: not a message the refusal lists`);
    said.push(message);
  }
  assert.equal(said[0], said[1], 'the two say the same');
  // a line written by hand without its newline: the refusal says what a message outside its list shows
  appendFileSync(store, '{"by":"hand"}');
  assert.throws(() => status('r36-1', { traceDir: t, policyPath: POLICY_PATH }), { code: 4, message: /wrote nothing; any other message leaves open whether it wrote\); a line written by hand/ });
});

// ninth break test of #193 (H3), on 370bd1c: the README said a decisions that is a file is an unexpected error, exit
// 1, for decide and rate. Where the policy's typed references name that trace as their store, the policy is checked
// against it first and is invalid (exit 2), and its reason carried Node's message, which repeats the path, though the
// README says a file that cannot be read is named with its error code. The reason now names the code, and the README
// gives both cases
test('ninth break test of #193 (H3): a decisions that is a file in the store the policy names makes the policy invalid, the store named with its error code', () => {
  const d = tmp();
  for (const sub of ['decisions', 'outcomes']) cpSync(join(HERE, 'trace', sub), join(d, 'trace', sub), { recursive: true });
  cpSync(join(HERE, 'trace', 'ledger.jsonl'), join(d, 'trace', 'ledger.jsonl'));
  const policy = join(d, 'host-policy-live-off.json');
  writeFileSync(policy, featureOff(COMMITTED_POLICY));
  const trace = join(d, 'trace');
  // the store intact: the policy is valid
  assert.equal(cli(['rate', '--trace', trace, '--policy', policy, '--now', NOW]).code, 0);
  rmSync(join(trace, 'decisions'), { recursive: true });
  writeFileSync(join(trace, 'decisions'), 'x');
  for (const args of [['decide', writeJson(req({ taskId: 'h3-1' })), '--trace', trace, '--policy', policy], ['rate', '--trace', trace, '--policy', policy, '--now', NOW]]) {
    const r = cli(args);
    const out = `${r.stdout}${r.stderr}`;
    assert.equal(r.code, 2, `${args[0]}: ${out}`);
    assert.match(out, /^route\.mjs: invalid policy: /m, args[0]);
    assert.ok(out.includes(`the outcome store ${trace} is unreadable (ENOTDIR)`), `${args[0]}: the store is named with the code: ${out}`);
    assert.ok(!out.includes('scandir'), `${args[0]}: not Node's message`);
  }
});

// tenth break test of #193 (GPT review, round 37: R37-2), on 1690188: inside() asks existsSync of a referenced Outcome,
// then follows its links with realpathSync. An Outcome removed between the two threw Node's error, which repeats the
// path, out of the policy's validation: rate exited 1 with an unexpected error, where an Outcome removed before the run
// makes the policy invalid (exit 2). It is now named with the error's code, as a file that cannot be read is
test('tenth break test of #193 (GPT review, round 37: R37-2): an Outcome removed as its reference is resolved makes the policy invalid, named with the error\'s code', () => {
  const d = tmp();
  for (const sub of ['decisions', 'outcomes']) cpSync(join(HERE, 'trace', sub), join(d, 'trace', sub), { recursive: true });
  cpSync(join(HERE, 'trace', 'ledger.jsonl'), join(d, 'trace', 'ledger.jsonl'));
  const policy = join(d, 'host-policy-live-off.json');
  writeFileSync(policy, featureOff(COMMITTED_POLICY));
  const trace = join(d, 'trace');
  // another process removes the first Outcome realpathSync is asked to follow, just before it does
  let removed = null;
  const removing = (orig) => (p, ...rest) => {
    if (removed === null && /[/\\]outcomes[/\\][^/\\]+\.json$/.test(String(p))) { removed = String(p); rmSync(p); }
    return orig(p, ...rest);
  };
  let error = null;
  try { withFs({ realpathSync: removing }, () => rate({ traceDir: trace, policyPath: policy, now: NOW })); } catch (e) { error = e; }
  assert.ok(removed, 'an Outcome was removed as its reference was resolved');
  const ref = removed.slice(d.length + 1).replaceAll('\\', '/');
  assert.ok(error instanceof RouterError, `a RouterError, not Node's: ${error?.stack ?? error}`);
  assert.equal(error.code, 2);
  assert.match(error.message, /^invalid policy: /);
  assert.ok(error.message.includes(`${ref} cannot be read (ENOENT)`), error.message);
  assert.ok(!error.message.includes('lstat') && !error.message.includes(d), `not Node's message: ${error.message}`);
});

// tenth break test of #193 (H3), on 1690188: Gate 1's walk recurses through every value, and a value nested 100000 deep
// overflowed the stack: its RangeError reached main as an unexpected error (exit 1, with a stack trace) for a usage
// reading and a policy, which the base recorded or read, and for a request and an Outcome. Each is now refused as
// invalid input (exit 2), named, and nothing is written: since GPT's round 38 (R38-1), by the fixed bound on nesting
// checked before any walk, so the message names the bound
test('tenth break test of #193 (H3): a request, an Outcome, a usage reading or a policy nested too deeply for Gate 1 to check is invalid input (exit 2), and nothing is written', () => {
  const deep = (obj) => `${JSON.stringify(obj).slice(0, -1)},"x":${'['.repeat(100000)}${']'.repeat(100000)}}`;
  const text = (s) => { const p = join(tmp(), 'in.json'); writeFileSync(p, s); return p; };
  const refused = (r, what) => {
    const out = `${r.stdout}${r.stderr}`;
    assert.equal(r.code, 2, `${what}: ${out}`);
    assert.equal(r.stderr, `route.mjs: ${what} nests objects and arrays more than 64 deep, so nothing is read from it or written\n`, out);
    assert.ok(!out.includes('unexpected error'), out);
  };
  // a usage reading: the base recorded it
  const t1 = tmp();
  refused(cli(['usage', text(deep(READING)), '--trace', t1, '--now', NOW, '--policy', USAGE_POLICY_PATH]), 'the usage reading');
  assert.ok(!existsSync(join(t1, 'usage.jsonl')) && !existsSync(join(t1, 'route.lock')), 'nothing is written, the lock released');
  // a request
  const t2 = tmp();
  refused(cli(['decide', text(deep(req({ taskId: 'h3-1' }))), '--trace', t2]), 'the request');
  assert.ok(!existsSync(join(t2, 'ledger.jsonl')) && !existsSync(join(t2, 'decisions', 'h3-1-1.json')) && !existsSync(join(t2, 'route.lock')));
  // an Outcome of a task decided and dispatched
  const t3 = tmp();
  const d = run(req({ taskId: 'h3-2', category: 'fix' }), { traceDir: t3 });
  dispatch('h3-2', 'cc-opus-high', { projectStop: CLEAR, traceDir: t3, policyPath: POLICY_PATH, now: NOW });
  const ledger = readFileSync(join(t3, 'ledger.jsonl'), 'utf8');
  refused(cli(['outcome', text(deep(outcome({ 'task-id': 'h3-2', 'owner-profile': 'cc-opus-high', 'original-brief-fingerprint': d.briefFingerprint }))), '--trace', t3, '--now', NOW]), 'the Outcome');
  assert.equal(readFileSync(join(t3, 'ledger.jsonl'), 'utf8'), ledger, 'the ledger is as it was');
  assert.ok(!existsSync(join(t3, 'outcomes')) || readdirSync(join(t3, 'outcomes')).length === 0, 'no Outcome is written');
  // a policy: the base read it
  const t4 = tmp();
  const policy = archivedPath(tmp());
  writeFileSync(policy, deep(POLICY));
  refused(cli(['decide', writeJson(req({ taskId: 'h3-3' })), '--trace', t4, '--policy', policy]), 'the policy');
  assert.ok(!existsSync(join(t4, 'ledger.jsonl')));
});

// GPT review of #193, round 38 (R38-1), on 240ba11: the tenth break test's H3 caught Gate 1's walk overflowing the stack,
// but the other walks recurse too, each overflowing at its own depth, which also differs with the value's shape and the
// Node. A request or a policy with objects nested 2401 deep passed Gate 1's walk and overflowed sortKeys (an unexpected
// error, exit 1), where arrays as deep were refused. And Gate 1's scan of a request's difficultyTier named no input
// ("a value is nested too deeply": R38-2). A fixed bound is now checked first, by a walk that does not recurse: what the
// lead gives nests at most 64 deep, whatever its shape, and the refusal names it
test('GPT review of #193, round 38 (R38-1, R38-2): a request, an Outcome, a usage reading, a policy or the project-stop state nested more than 64 deep is invalid input (exit 2), whatever its shape, named, and one 64 deep is recorded', () => {
  const shapes = {
    objects: (n) => `${'{"a":'.repeat(n)}1${'}'.repeat(n)}`,
    arrays: (n) => `${'['.repeat(n)}${']'.repeat(n)}`,
    mixed: (n) => { let open = ''; let close = ''; for (let i = 0; i < n; i += 1) { if (i % 2) { open += '{"a":'; close = `}${close}`; } else { open += '['; close = `]${close}`; } } return `${open}1${close}`; }
  };
  // the object's JSON with one more key "x" holding the text given: one level deeper than that text
  const withX = (obj, x) => `${JSON.stringify(obj).slice(0, -1)},"x":${x}}`;
  const text = (s) => { const p = join(tmp(), 'in.json'); writeFileSync(p, s); return p; };
  const refused = (r, what, where) => {
    assert.equal(r.code, 2, `${where}: ${r.stdout}${r.stderr}`);
    assert.equal(r.stderr, `route.mjs: ${what} nests objects and arrays more than 64 deep, so nothing is read from it or written\n`, where);
    assert.equal(r.stdout, '', where);
  };
  const decided = (taskId) => {
    const t = tmp();
    const d = run(req({ taskId, category: 'fix' }), { traceDir: t });
    return { t, fp: d.briefFingerprint };
  };
  const dispatched = (taskId) => {
    const { t, fp } = decided(taskId);
    dispatch(taskId, 'cc-opus-high', { projectStop: CLEAR, traceDir: t, policyPath: POLICY_PATH, now: NOW });
    return { t, fp };
  };
  // GPT's counterexample: objects 2400 deep in one more key, a request and a policy 2401 deep
  {
    const t = tmp();
    refused(cli(['decide', text(withX(req({ taskId: 'r38-g' }), shapes.objects(2400))), '--trace', t]), 'the request', 'request, objects 2401 deep');
    assert.ok(!existsSync(join(t, 'ledger.jsonl')) && !existsSync(join(t, 'decisions')) && !existsSync(join(t, 'route.lock')), 'nothing written');
    const policy = archivedPath(tmp());
    writeFileSync(policy, withX(POLICY, shapes.objects(2400)));
    refused(cli(['decide', writeJson(req({ taskId: 'r38-g' })), '--trace', t, '--policy', policy]), 'the policy', 'policy, objects 2401 deep');
  }
  // R38-2: a difficultyTier nested 100000 deep is refused as the request, before Gate 1's scan of it
  refused(cli(['decide', text(JSON.stringify(req({ taskId: 'r38-2' })).replace('"projectStop"', `"difficultyTier":${shapes.arrays(100000)},"projectStop"`)), '--trace', tmp()]), 'the request', 'difficultyTier 100000 deep');
  assert.throws(() => run(req({ taskId: 'r38-2', difficultyTier: JSON.parse(shapes.arrays(64)) }), { traceDir: tmp() }), { code: 2, message: 'the request nests objects and arrays more than 64 deep, so nothing is read from it or written' });
  // each shape, the whole 64 deep (recorded) and 65 deep (refused)
  for (const [shape, mk] of Object.entries(shapes)) {
    for (const n of [63, 64]) {
      const where = `${shape}, ${n + 1} deep`;
      const deep = n === 64;
      // a request: decided, then dispatched, its decision file holding it one level down, and its Outcome recorded
      const t = tmp();
      const d = cli(['decide', text(withX(req({ taskId: 'r38-1', category: 'fix' }), mk(n))), '--trace', t]);
      if (deep) {
        refused(d, 'the request', `request, ${where}`);
        assert.ok(!existsSync(join(t, 'ledger.jsonl')) && !existsSync(join(t, 'route.lock')), `request, ${where}: nothing written`);
      } else {
        assert.equal(d.code, 0, `request, ${where}: ${d.stderr}`);
        const fp = JSON.parse(readFileSync(join(t, 'decisions', 'r38-1-1.json'), 'utf8'))['brief-fingerprint'];
        const r = cli(['dispatch', 'r38-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]);
        assert.equal(r.code, 0, `dispatch of a request ${where}: ${r.stderr}`);
        const o = cli(['outcome', text(withX(outcome({ 'task-id': 'r38-1', 'original-brief-fingerprint': fp }), mk(n))), '--trace', t, '--now', NOW]);
        assert.equal(o.code, 0, `Outcome, ${where}: ${o.stderr}`);
        for (const args of [['status', 'r38-1', '--trace', t], ['rate', '--trace', t, '--now', NOW]]) assert.equal(cli(args).code, 0, `${args[0]} after ${where}`);
      }
      // an Outcome of a task decided and dispatched
      {
        const { t: to, fp } = dispatched('r38-3');
        const ledger = readFileSync(join(to, 'ledger.jsonl'), 'utf8');
        const r = cli(['outcome', text(withX(outcome({ 'task-id': 'r38-3', 'original-brief-fingerprint': fp }), mk(n))), '--trace', to, '--now', NOW]);
        if (deep) {
          refused(r, 'the Outcome', `Outcome, ${where}`);
          assert.equal(readFileSync(join(to, 'ledger.jsonl'), 'utf8'), ledger, `Outcome, ${where}: the ledger is as it was`);
          assert.ok(!existsSync(join(to, 'outcomes')) || readdirSync(join(to, 'outcomes')).length === 0, `Outcome, ${where}: none written`);
        } else assert.equal(r.code, 0, `Outcome, ${where}: ${r.stderr}`);
      }
      // a usage reading
      {
        const tu = tmp();
        const r = cli(['usage', text(withX(READING, mk(n))), '--trace', tu, '--now', NOW, '--policy', USAGE_POLICY_PATH]);
        if (deep) {
          refused(r, 'the usage reading', `usage reading, ${where}`);
          assert.ok(!existsSync(join(tu, 'usage.jsonl')) && !existsSync(join(tu, 'route.lock')), `usage reading, ${where}: nothing written`);
        } else assert.equal(r.code, 0, `usage reading, ${where}: ${r.stderr}`);
      }
      // a policy
      {
        const policy = archivedPath(tmp());
        writeFileSync(policy, withX(POLICY, mk(n)));
        const tp = tmp();
        const r = cli(['decide', writeJson(req({ taskId: 'r38-4' })), '--trace', tp, '--policy', policy]);
        if (deep) {
          refused(r, 'the policy', `policy, ${where}`);
          assert.ok(!existsSync(join(tp, 'ledger.jsonl')), `policy, ${where}: nothing written`);
        } else assert.equal(r.code, 0, `policy, ${where}: ${r.stderr}`);
      }
      // the project-stop state: the recheck re-walks it inside the stored request, a level further down
      {
        const { t: ts } = decided('r38-5');
        const ledger = readFileSync(join(ts, 'ledger.jsonl'), 'utf8');
        const r = cli(['dispatch', 'r38-5', 'cc-opus-high', '--project-stop', withX(CLEAR, mk(n)), '--trace', ts, '--now', NOW]);
        if (deep) {
          refused(r, 'the project-stop state', `project-stop state, ${where}`);
          assert.equal(readFileSync(join(ts, 'ledger.jsonl'), 'utf8'), ledger, `project-stop state, ${where}: the ledger is as it was`);
        } else assert.equal(r.code, 0, `project-stop state, ${where}: ${r.stderr}`);
      }
    }
  }
  // the bound itself, counted without recursion: a scalar is 0 deep, [] and {} 1
  assert.equal(route.MAX_JSON_DEPTH, 64);
  assert.equal(route.MAX_TRACE_JSON_DEPTH, 128);
  for (const [shape, mk] of Object.entries(shapes)) for (const n of [1, 63, 64, 65, 100000]) assert.equal(route.nestsDeeper(JSON.parse(mk(n)), 64), n > 64, `${shape} ${n}`);
  for (const v of [null, 1, 'x', true]) assert.equal(route.nestsDeeper(v, 0), false);
  assert.equal(route.nestsDeeper([], 0), true);
  assert.equal(route.nestsDeeper({ a: [1, { b: [] }], c: 2 }, 3), true);
  assert.equal(route.nestsDeeper({ a: [1, { b: [] }], c: 2 }, 4), false);
});

// GPT review of #193, round 38 (R38-1), the same class in the trace: a file or line route.mjs reads from a trace holds
// what the lead gave a level or two down, and its values reach the same walks (the recheck re-walks the stored request).
// It nests at most 128 deep: one deeper is refused (exit 4; an Outcome a typed reference names makes the policy invalid,
// exit 2), and one 128 deep is read
test('GPT review of #193, round 38 (R38-1): a ledger or usage.jsonl line, a decision file, an observations.json or a referenced Outcome nested more than 128 deep is refused, named; one 128 deep is read', () => {
  const objects = (n) => `${'{"a":'.repeat(n)}1${'}'.repeat(n)}`;
  // one more key "x" holding a value n deep, added to the JSON text's top object
  const withX = (json, n) => `${json.trimEnd().slice(0, -1)},"x":${objects(n)}}`;
  const failsWith = (r, code, message, where) => {
    assert.equal(r.code, code, `${where}: ${r.stdout}${r.stderr}`);
    assert.ok(r.stderr.includes(message), `${where}: ${r.stderr}`);
    assert.ok(!r.stderr.includes('unexpected error'), where);
  };
  // a ledger line, for status
  for (const n of [127, 128]) {
    const t = tmp();
    run(req({ taskId: 'r38-l', category: 'fix' }), { traceDir: t });
    const path = join(t, 'ledger.jsonl');
    writeFileSync(path, `${withX(readFileSync(path, 'utf8'), n)}\n`);
    const r = cli(['status', 'r38-l', '--trace', t]);
    if (n === 128) failsWith(r, 4, `ledger line 1 nests objects and arrays more than 128 deep; refusing to read or append (${path})`, 'ledger line 129 deep');
    else assert.equal(r.code, 0, `ledger line 128 deep: ${r.stderr}`);
  }
  // a usage.jsonl line, for the usage summary
  for (const n of [127, 128]) {
    const t = tmp();
    assert.equal(cli(['usage', writeJson(READING), '--trace', t, '--now', NOW, '--policy', USAGE_POLICY_PATH]).code, 0);
    const path = join(t, 'usage.jsonl');
    writeFileSync(path, `${withX(readFileSync(path, 'utf8'), n)}\n`);
    const r = cli(['usage', '--trace', t, '--now', NOW, '--policy', USAGE_POLICY_PATH]);
    if (n === 128) failsWith(r, 4, `usage.jsonl line 1 nests objects and arrays more than 128 deep; refusing to read or append (${path})`, 'usage.jsonl line 129 deep');
    else assert.equal(r.code, 0, `usage.jsonl line 128 deep: ${r.stderr}`);
  }
  // a decision file, for dispatch's recheck and for rate
  for (const n of [127, 128]) {
    const t = tmp();
    run(req({ taskId: 'r38-d', category: 'fix' }), { traceDir: t });
    const path = join(t, 'decisions', 'r38-d-1.json');
    writeFileSync(path, withX(readFileSync(path, 'utf8'), n));
    const r = cli(['dispatch', 'r38-d', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]);
    const rr = cli(['rate', '--trace', t, '--now', NOW]);
    if (n === 128) {
      failsWith(r, 4, 'decision file r38-d-1.json nests objects and arrays more than 128 deep', 'dispatch, decision file 129 deep');
      failsWith(rr, 4, 'decision file r38-d-1.json nests objects and arrays more than 128 deep', 'rate, decision file 129 deep');
    } else {
      assert.equal(r.code, 0, `dispatch, decision file 128 deep: ${r.stderr}`);
      assert.equal(rr.code, 0, `rate, decision file 128 deep: ${rr.stderr}`);
    }
  }
  // a calibration run's observations.json, for rate
  for (const n of [127, 128]) {
    const t = tmp();
    mkdirSync(join(t, 'calibration-1'));
    const path = join(t, 'calibration-1', 'observations.json');
    const [key] = Object.keys(CAL1);
    writeFileSync(path, JSON.stringify({ ...CAL1, [key]: JSON.parse(withX(JSON.stringify(CAL1[key]), n - 1)) }));
    const r = cli(['rate', '--trace', t, '--now', NOW, '--policy', HP2_POLICY_PATH]);
    if (n === 128) failsWith(r, 4, `calibration-1/observations.json nests objects and arrays more than 128 deep; refusing to rate (${path})`, 'observations.json 129 deep');
    else assert.equal(r.code, 0, `observations.json 128 deep: ${r.stderr}`);
  }
  // an Outcome a typed reference names: the policy is invalid
  for (const n of [127, 128]) {
    const d = tmp();
    for (const sub of ['decisions', 'outcomes']) cpSync(join(HERE, 'trace', sub), join(d, 'trace', sub), { recursive: true });
    cpSync(join(HERE, 'trace', 'ledger.jsonl'), join(d, 'trace', 'ledger.jsonl'));
    const policy = join(d, 'host-policy-live-off.json');
    writeFileSync(policy, featureOff(COMMITTED_POLICY));
    const dir = join(d, 'trace', 'outcomes');
    for (const f of readdirSync(dir)) writeFileSync(join(dir, f), withX(readFileSync(join(dir, f), 'utf8'), n));
    const r = cli(['rate', '--trace', join(d, 'trace'), '--policy', policy, '--now', NOW]);
    if (n === 128) {
      assert.equal(r.code, 2, `referenced Outcome 129 deep: ${r.stdout}${r.stderr}`);
      assert.match(r.stderr, /^route\.mjs: invalid policy: .*trace\/outcomes\/[^ ]+\.json nests objects and arrays more than 128 deep/, r.stderr);
    } else assert.equal(r.code, 0, `referenced Outcome 128 deep: ${r.stderr}`);
  }
});

// eleventh break test of #193 (H1): TASK_ID admits an id named like a member of Object.prototype, and categoryMap kept the
// decisions in a plain object, so such an id found the inherited member: the first decision of the task was written, and
// every later decide and rate on the trace was an unexpected error (exit 1); a policy whose typed references name the
// trace was invalid. Through the CLI, so a run of the old code changes no object of this process
test('eleventh break test of #193 (H1): a task id named like an Object.prototype member is its own entry: later decides, rate and a policy\'s typed references read the trace as for any other id', () => {
  for (const id of ['constructor', 'toString', 'valueOf', 'hasOwnProperty']) {
    const t = tmp();
    for (const [task, file] of [[id, `${id}-1.json`], ['h1-other', 'h1-other-1.json'], [id, `${id}-2.json`]]) {
      const r = cli(['decide', writeJson(req({ taskId: task, category: 'fix' })), '--trace', t]);
      assert.equal(r.code, 0, `${id}, decide ${task}: ${r.stderr}`);
      assert.ok(existsSync(join(t, 'decisions', file)), `${id}, decide ${task}: ${file}`);
    }
    const fp = JSON.parse(readFileSync(join(t, 'decisions', `${id}-2.json`), 'utf8'))['brief-fingerprint'];
    assert.equal(cli(['dispatch', id, 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]).code, 0, `${id}: dispatch`);
    const o = cli(['outcome', writeJson(outcome({ 'task-id': id, outcome: 'accepted', 'original-brief-fingerprint': fp })), '--trace', t, '--now', NOW]);
    assert.equal(o.code, 0, `${id}: outcome: ${o.stderr}`);
    const r = cli(['rate', '--trace', t, '--now', NOW]);
    assert.equal(r.code, 0, `${id}: rate: ${r.stderr}`);
    // the outcome counts under the category its task was decided in, not as unknown
    const stats = JSON.parse(readFileSync(join(t, 'qualification-stats.json'), 'utf8')).stats['cc-opus-high'];
    assert.deepEqual(Object.keys(stats), ['fix'], `${id}: ${JSON.stringify(stats)}`);
    assert.equal(stats.fix.accepted, 1, id);
  }
  // a policy's typed references to a store that holds a decision of "constructor": the committed policy's references,
  // feature off, to a copy of the committed store
  const d = tmp();
  for (const sub of ['decisions', 'outcomes']) cpSync(join(HERE, 'trace', sub), join(d, 'trace', sub), { recursive: true });
  cpSync(join(HERE, 'trace', 'ledger.jsonl'), join(d, 'trace', 'ledger.jsonl'));
  const policy = join(d, 'host-policy-live-off.json');
  writeFileSync(policy, featureOff(COMMITTED_POLICY));
  assert.equal(cli(['decide', writeJson(req({ taskId: 'constructor', category: 'fix' })), '--trace', join(d, 'trace'), '--policy', POLICY_PATH]).code, 0);
  const r = cli(['rate', '--trace', join(d, 'trace'), '--policy', policy, '--now', NOW]);
  assert.equal(r.code, 0, `rate under the policy whose references name the store: ${r.stderr}`);
  assert.equal(cli(['decide', writeJson(req({ taskId: 'h1-ref', category: 'fix' })), '--trace', tmp(), '--policy', policy]).code, 0, 'the policy is valid');
});

// eleventh break test of #193 (H3): ledgerAt and usageAt read the store whole and decoded it outside readStore's refusal,
// so one longer than this Node's longest string (buffer.constants.MAX_STRING_LENGTH; a sparse file here) was Node's
// ERR_STRING_TOO_LONG as an unexpected error, exit 1. It is refused as a store that cannot be read, exit 4, nothing written
test('eleventh break test of #193 (H3): a ledger.jsonl or usage.jsonl longer than this Node\'s longest string is refused as one that cannot be read (exit 4), and nothing is written', () => {
  const size = createRequire(import.meta.url)('node:buffer').constants.MAX_STRING_LENGTH + 1;
  const sparse = (path) => { const fd = FS.openSync(path, 'w'); FS.ftruncateSync(fd, size); FS.closeSync(fd); };
  const failsWith = (r, message, where) => {
    assert.equal(r.code, 4, `${where}: ${r.stdout}${r.stderr}`);
    assert.equal(r.stderr, `route.mjs: ${message}\n`, where);
  };
  const t = tmp();
  const ledger = join(t, 'ledger.jsonl');
  sparse(ledger);
  const message = `cannot read ledger.jsonl (ERR_STRING_TOO_LONG); refusing to read or append (${ledger})`;
  failsWith(cli(['status', 'h3', '--trace', t]), message, 'status');
  failsWith(cli(['decide', writeJson(req({ taskId: 'h3', category: 'fix' })), '--trace', t]), message, 'decide');
  assert.deepEqual(readdirSync(t), ['ledger.jsonl'], 'nothing written');
  assert.equal(FS.statSync(ledger).size, size, 'the ledger as it was');
  rmSync(t, { recursive: true });
  const u = tmp();
  const usage = join(u, 'usage.jsonl');
  sparse(usage);
  failsWith(cli(['usage', '--trace', u, '--now', NOW, '--policy', USAGE_POLICY_PATH]), `cannot read usage.jsonl (ERR_STRING_TOO_LONG); refusing to read or append (${usage})`, 'usage summary');
  failsWith(cli(['usage', writeJson(READING), '--trace', u, '--now', NOW, '--policy', USAGE_POLICY_PATH]), `cannot read usage.jsonl (ERR_STRING_TOO_LONG); refusing to read or append (${usage})`, 'usage reading');
  assert.deepEqual(readdirSync(u), ['usage.jsonl'], 'nothing written');
  rmSync(u, { recursive: true });
});

// eleventh break test of #193 (H4): the options were kept in a plain object, so --__proto__ <value> set its prototype
// instead of adding a key, and was taken silently where every other name the CLI does not know is exit 2
test('eleventh break test of #193 (H4): --__proto__ is an unknown option (exit 2), as every other name the CLI does not know is', () => {
  const t = tmp();
  assert.equal(cli(['decide', writeJson(req({ taskId: 'h4', category: 'fix' })), '--trace', t]).code, 0);
  const ledger = readFileSync(join(t, 'ledger.jsonl'), 'utf8');
  for (const name of ['__proto__', 'constructor', 'toString']) {
    for (const args of [['status', 'h4'], ['decide', writeJson(req({ taskId: 'h4b', category: 'fix' }))], ['rate']]) {
      const r = cli([...args, `--${name}`, 'x', '--trace', t]);
      assert.equal(r.code, 2, `${args[0]} --${name}: ${r.stdout}${r.stderr}`);
      assert.equal(r.stderr, `route.mjs: unknown option --${name}\n`, `${args[0]} --${name}`);
      assert.equal(r.stdout, '', `${args[0]} --${name}`);
    }
  }
  assert.equal(readFileSync(join(t, 'ledger.jsonl'), 'utf8'), ledger, 'nothing written');
  assert.ok(!existsSync(join(t, 'qualification-stats.json')), 'no stats written');
});

// GPT review of #193, round 39 (R39-2), reproduced by the eleventh break test: dispatch read the project-stop state's
// three fields before its depth was checked, so a malformed state nested more than 64 deep was refused as malformed,
// where the README and the comment say the depth is checked before any other step reads it, as it is for every other input
test('GPT review of #193, round 39 (R39-2): a malformed project-stop state nested more than 64 deep is refused as nested too deeply, before its shape is read', () => {
  const objects = (n) => `${'{"a":'.repeat(n)}1${'}'.repeat(n)}`;
  const arrays = (n) => `${'['.repeat(n)}${']'.repeat(n)}`;
  const withX = (obj, x) => `${JSON.stringify(obj).slice(0, -1)},"x":${x}}`;
  const noRedSuite = { gateOff: false, researchGateFailing: false };
  const deep = 'route.mjs: the project-stop state nests objects and arrays more than 64 deep, so nothing is read from it or written\n';
  const malformed = `route.mjs: dispatch needs the current project-stop state: --project-stop '{"redSuite":false,"gateOff":false,"researchGateFailing":false}' (missing or malformed; each of redSuite, gateOff, researchGateFailing a boolean)\n`;
  for (const [what, ps, stderr] of [
    ['missing redSuite, one more key 64 deep (65 in all)', withX(noRedSuite, objects(64)), deep],
    ['redSuite an array 64 deep (65 in all)', JSON.stringify({ ...CLEAR, redSuite: JSON.parse(arrays(64)) }), deep],
    ['an array 20000 deep', arrays(20000), deep],
    ['missing redSuite, one more key 63 deep (64 in all)', withX(noRedSuite, objects(63)), malformed],
    ['redSuite an array 63 deep (64 in all)', JSON.stringify({ ...CLEAR, redSuite: JSON.parse(arrays(63)) }), malformed]
  ]) {
    const t = tmp();
    run(req({ taskId: 'r39-2', category: 'fix' }), { traceDir: t });
    const ledger = readFileSync(join(t, 'ledger.jsonl'), 'utf8');
    const r = cli(['dispatch', 'r39-2', 'cc-opus-high', '--project-stop', ps, '--trace', t, '--now', NOW]);
    assert.equal(r.code, 2, `${what}: ${r.stdout}${r.stderr}`);
    assert.equal(r.stderr, stderr, what);
    assert.equal(readFileSync(join(t, 'ledger.jsonl'), 'utf8'), ledger, `${what}: nothing written`);
  }
  // in-process too, and a state that is no object at all
  const t = tmp();
  run(req({ taskId: 'r39-2', category: 'fix' }), { traceDir: t });
  assert.throws(() => dispatch('r39-2', 'cc-opus-high', { projectStop: JSON.parse(arrays(65)), traceDir: t, policyPath: POLICY_PATH, now: NOW }), { code: 2, message: deep.slice('route.mjs: '.length, -1) });
  for (const projectStop of [null, 'clear', 1]) assert.throws(() => dispatch('r39-2', 'cc-opus-high', { projectStop, traceDir: t, policyPath: POLICY_PATH, now: NOW }), { code: 2, message: malformed.slice('route.mjs: '.length, -1) });
});

// GPT review of #193, round 39 (R39-1): the round-38 test put the deep key at the decision file's root, so the deepest
// stored request the trace bound admits never reached dispatch's recheck, which re-walks it (computeDecision, Gate 1's
// scan). Here the key is inside the stored request: the file exactly 128 deep (the request 127) is dispatched, its
// Outcome recorded and rated; one deeper is refused, named. Each shape: objects, arrays, both
test('GPT review of #193, round 39 (R39-1): a stored request nested so its decision file is exactly 128 deep is rechecked and dispatched; one deeper is refused, named', () => {
  const shapes = {
    objects: (n) => `${'{"a":'.repeat(n)}1${'}'.repeat(n)}`,
    arrays: (n) => `${'['.repeat(n)}${']'.repeat(n)}`,
    mixed: (n) => { let open = ''; let close = ''; for (let i = 0; i < n; i += 1) { if (i % 2) { open += '{"a":'; close = `}${close}`; } else { open += '['; close = `]${close}`; } } return `${open}1${close}`; }
  };
  for (const [shape, mk] of Object.entries(shapes)) {
    for (const n of [126, 127]) {
      const where = `${shape}, the stored request ${n + 1} deep`;
      const t = tmp();
      run(req({ taskId: 'r39-1', category: 'fix' }), { traceDir: t });
      const path = join(t, 'decisions', 'r39-1-1.json');
      const j = JSON.parse(readFileSync(path, 'utf8'));
      j.request.x = JSON.parse(mk(n));
      // the request is the file's deepest part: the file is one deeper
      assert.equal(route.nestsDeeper(j.request, n), true, where);
      assert.equal(route.nestsDeeper(j.request, n + 1), false, where);
      assert.equal(route.nestsDeeper(j, n + 1), true, where);
      assert.equal(route.nestsDeeper(j, n + 2), false, where);
      writeFileSync(path, JSON.stringify(j, null, 2));
      const d = cli(['dispatch', 'r39-1', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]);
      const r = cli(['rate', '--trace', t, '--now', NOW]);
      if (n === 127) {
        for (const [x, cmd] of [[d, 'dispatch'], [r, 'rate']]) {
          assert.equal(x.code, 4, `${cmd}, ${where}: ${x.stderr}`);
          assert.equal(x.stderr, 'route.mjs: decision file r39-1-1.json nests objects and arrays more than 128 deep\n', `${cmd}, ${where}`);
        }
      } else {
        assert.equal(d.code, 0, `dispatch, ${where}: ${d.stderr}`);
        const o = cli(['outcome', writeJson(outcome({ 'task-id': 'r39-1', 'original-brief-fingerprint': j['brief-fingerprint'] })), '--trace', t, '--now', NOW]);
        assert.equal(o.code, 0, `outcome, ${where}: ${o.stderr}`);
        assert.equal(cli(['rate', '--trace', t, '--now', NOW]).code, 0, `rate, ${where}`);
      }
    }
  }
});

// eleventh break test of #193 (H1c): learn() kept its counts in plain objects keyed by the profile id and the category, and a
// request may name any category, so one named like a member of Object.prototype found the inherited member under ??=:
// under an untiered policy, a task last decided in such a category made rate and every later decide on the trace an
// unexpected error (exit 1), and "__proto__" counted the outcome on Object.prototype itself. Through the CLI, so a run of
// the old code changes no object of this process
test('eleventh break test of #193 (H1c): an outcome whose task was last decided in a category named like an Object.prototype member counts under that category, and rate and decide read the trace', () => {
  for (const cat of ['constructor', 'toString', '__proto__']) {
    const t = tmp();
    assert.equal(cli(['decide', writeJson(req({ taskId: 'h1c', category: 'fix' })), '--trace', t]).code, 0, `${cat}: decide`);
    const fp = JSON.parse(readFileSync(join(t, 'decisions', 'h1c-1.json'), 'utf8'))['brief-fingerprint'];
    assert.equal(cli(['dispatch', 'h1c', 'cc-opus-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]).code, 0, `${cat}: dispatch`);
    const o = cli(['outcome', writeJson(outcome({ 'task-id': 'h1c', outcome: 'accepted', 'original-brief-fingerprint': fp })), '--trace', t, '--now', NOW]);
    assert.equal(o.code, 0, `${cat}: outcome: ${o.stderr}`);
    // a later decision of the task in that category: the request admits it (the route is blocked, no category of the policy)
    const d2 = cli(['decide', writeJson({ ...req({ taskId: 'h1c', category: 'fix' }), category: cat }), '--trace', t]);
    assert.equal(d2.code, 0, `${cat}: decide in ${cat}: ${d2.stderr}`);
    assert.equal(readdirSync(join(t, 'decisions')).length, 2, cat);
    const r = cli(['rate', '--trace', t, '--now', NOW]);
    assert.equal(r.code, 0, `${cat}: rate: ${r.stderr}`);
    // the outcome counts under the category its task was last decided in, as for any category: an own key, "__proto__" too
    const stats = JSON.parse(readFileSync(join(t, 'qualification-stats.json'), 'utf8')).stats['cc-opus-high'];
    assert.deepEqual(Object.keys(stats), [cat], `${cat}: ${JSON.stringify(stats)}`);
    assert.equal(stats[cat].accepted, 1, cat);
    const d3 = cli(['decide', writeJson(req({ taskId: 'h1c-next', category: 'fix' })), '--trace', t]);
    assert.equal(d3.code, 0, `${cat}: a later decide on the trace: ${d3.stderr}`);
  }
});

// GPT review of #193, round 40 (R40-1): calibrationEvidence kept its counts in plain objects keyed by the policy's profile
// ids and categories, which a policy may name anything. A category named like a member of Object.prototype, which no
// observation names, found the inherited member in the report's loop (exit 1, ".join is not a function"); a profile of
// such a name counted its grades on the inherited member (exit 1). Through the CLI, so a run of the old code changes no
// object of this process
test('GPT review of #193, round 40 (R40-1): a policy category or profile named like an Object.prototype member is its own entry of the calibration evidence, and rate reads the calibration runs', () => {
  const hp2 = JSON.parse(readFileSync(HP2_POLICY_PATH, 'utf8'));
  const calTrace = (obs = CAL1) => {
    const t = tmp();
    mkdirSync(join(t, 'calibration-1'));
    writeFileSync(join(t, 'calibration-1', 'observations.json'), JSON.stringify(obs, null, 1));
    return t;
  };
  // a changed copy of host-policy-2, where its frozen copy is (policyJson, archivedPath)
  const policyFile = (p) => {
    const f = archivedPath(tmp());
    writeFileSync(f, policyJson(p));
    return f;
  };
  const rated = (policy, where, obs) => {
    const t = calTrace(obs);
    const r = cli(['rate', '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(r.code, 0, `${where}: ${r.stderr}`);
    return {
      lines: r.stdout.split('\n').filter((l) => l.startsWith('CALIBRATION ')),
      cal: JSON.parse(readFileSync(join(t, 'qualification-stats.json'), 'utf8')).calibration
    };
  };
  // the control: calibration-1 under host-policy-2 as it is
  const base = rated(HP2_POLICY_PATH, 'control');
  assert.ok(base.lines.includes('CALIBRATION cc-haiku-low fix: 1 pass, 0 partial, 0 fail (calibration-1)'), base.lines.join('\n'));
  for (const name of ['constructor', 'toString', '__proto__']) {
    // A: a category of that name (fix's definition), which no observation names: the evidence is the control's
    const a = rated(policyFile({ ...hp2, categories: { ...hp2.categories, [name]: hp2.categories.fix } }), `category ${name}`);
    assert.deepEqual(a.cal, base.cal, `category ${name}`);
    assert.deepEqual(a.lines, base.lines, `category ${name}`);
    // B: cc-haiku-low renamed to that name: the haiku-low observation counts under it, an own key
    const b = rated(policyFile({ ...hp2, profiles: hp2.profiles.map((p) => (p.id === 'cc-haiku-low' ? { ...p, id: name } : p)) }), `profile ${name}`);
    assert.ok(Object.hasOwn(b.cal.profiles, name), `profile ${name}: ${Object.keys(b.cal.profiles).join(', ')}`);
    assert.ok(!Object.hasOwn(b.cal.profiles, 'cc-haiku-low'), `profile ${name}`);
    assert.deepEqual(b.cal.profiles[name], base.cal.profiles['cc-haiku-low'], `profile ${name}`);
    assert.deepEqual(b.lines.filter((l) => l.startsWith(`CALIBRATION ${name} `)),
      base.lines.filter((l) => l.startsWith('CALIBRATION cc-haiku-low ')).map((l) => l.replace('cc-haiku-low', name)), `profile ${name}`);
    // C: the haiku-low observation's fix counted in a category of that name (fix's definition), as its task object says:
    // an own key of cc-haiku-low's evidence with the control's fix counts, and its line, in place of fix's (GPT review of
    // #193, round 41: R41-2)
    const obs = structuredClone(CAL1);
    obs['haiku-low'].fix.category = name;
    const c = rated(policyFile({ ...hp2, categories: { ...hp2.categories, [name]: hp2.categories.fix } }), `observed in category ${name}`, obs);
    const { fix, ...rest } = base.cal.profiles['cc-haiku-low'];
    assert.ok(fix, 'the control counts cc-haiku-low\'s fix');
    assert.ok(Object.hasOwn(c.cal.profiles['cc-haiku-low'], name), `observed in category ${name}: ${Object.keys(c.cal.profiles['cc-haiku-low']).join(', ')}`);
    assert.deepEqual(c.cal.profiles['cc-haiku-low'], { ...rest, [name]: fix }, `observed in category ${name}`);
    assert.deepEqual({ ...c.cal.profiles, 'cc-haiku-low': null }, { ...base.cal.profiles, 'cc-haiku-low': null }, `observed in category ${name}`);
    const low = (lines) => lines.filter((l) => l.startsWith('CALIBRATION cc-haiku-low '));
    const fixLine = low(base.lines).find((l) => l.startsWith('CALIBRATION cc-haiku-low fix: '));
    assert.deepEqual(low(c.lines), [...low(base.lines).filter((l) => l !== fixLine), fixLine.replace(' fix: ', ` ${name}: `)], `observed in category ${name}`);
    assert.deepEqual(c.lines.filter((l) => !l.startsWith('CALIBRATION cc-haiku-low ')), base.lines.filter((l) => !l.startsWith('CALIBRATION cc-haiku-low ')), `observed in category ${name}`);
  }
});

// GPT review of #193, round 40 (R40-2): the usage windows a reading records were kept in plain objects keyed by the
// policy's window names. A window named "__proto__" was recorded as the object's prototype, not an entry, so the
// usage.jsonl line had no such window (exit 0); read back, the inherited Object.prototype stood in for it, and the summary
// said it had reset. A reading without such a window was read through the inherited member, not refused as missing
test('GPT review of #193, round 40 (R40-2): a usage window named like an Object.prototype member is its own entry: a reading records it, the summary, a decision and rate read it back, and a reading without it is refused', () => {
  for (const name of ['__proto__', 'constructor', 'toString']) {
    const policy = policyWithUsage((u) => { u.windows = { ...u.windows, [name]: u.windows.five_hour }; });
    const reading = (utilization) => ({ windows: { ...READING.windows, [name]: { utilization, 'resets-at': '2026-10-17T23:00:00Z' } } });
    // a reading without that window is refused, named, and nothing is recorded
    const t0 = tmp();
    const r0 = cli(['usage', writeJson(READING), '--trace', t0, '--now', NOW, '--policy', policy]);
    assert.equal(r0.code, 2, `${name}, a reading without it: ${r0.stdout}${r0.stderr}`);
    assert.ok(r0.stderr.includes(`window ${name} (named in the policy) is missing`), `${name}: ${r0.stderr}`);
    assert.ok(!existsSync(join(t0, 'usage.jsonl')), `${name}: nothing recorded`);
    // a reading with it is recorded with it
    const t = tmp();
    const r1 = cli(['usage', writeJson(reading(0.3)), '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(r1.code, 0, `${name}: ${r1.stderr}`);
    assert.ok(r1.stdout.includes(`${name} 0.3 (resets 2026-10-17T23:00:00Z)`), `${name}: ${r1.stdout}`);
    const line = JSON.parse(readFileSync(join(t, 'usage.jsonl'), 'utf8'));
    assert.deepEqual(Object.keys(line.windows).sort(), ['five_hour', 'seven_day', name].sort(), name);
    assert.deepEqual(line.windows[name], { utilization: 0.3, 'resets-at': '2026-10-17T23:00:00Z' }, name);
    // the summary reads it back
    const s = cli(['usage', '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(s.code, 0, `${name}: ${s.stderr}`);
    assert.ok(s.stdout.includes(`  ${name}: utilization 0.3, resets 2026-10-17T23:00:00Z, headroom `), `${name}: ${s.stdout}`);
    // a decision's Gate 4 projects it and its usage block carries it
    const d = cli(['decide', writeJson(req({ taskId: 'r40-2', category: 'fix' })), '--trace', t, '--policy', policy]);
    assert.equal(d.code, 0, `${name}: decide: ${d.stderr}`);
    const usage = JSON.parse(readFileSync(join(t, 'decisions', 'r40-2-1.json'), 'utf8')).decision.usage;
    assert.deepEqual(Object.keys(usage.windows).sort(), ['five_hour', 'seven_day', name].sort(), name);
    assert.equal(usage.windows[name].utilization, 0.3, name);
    assert.equal(typeof usage.windows[name].projected, 'number', `${name}: ${JSON.stringify(usage.windows[name])}`);
    // rate's usage learning has an entry for it, with the pair the two readings make: a unit of 200000 tokens closed
    // between them and in flight at neither, so the window's coefficient is observed, 0.05 / 0.2 Mtok (GPT review of #193,
    // round 41: R41-3; before, no unit closed between the readings, and only the configured coefficient was asserted)
    unitAt(t, `r41-3-${name}`, '2026-10-17T19:10:00Z', 200000);
    assert.equal(cli(['usage', writeJson(reading(0.35)), '--trace', t, '--now', '2026-10-17T19:20:00Z', '--policy', policy]).code, 0, name);
    const r = cli(['rate', '--trace', t, '--now', '2026-10-17T19:30:00Z', '--policy', policy]);
    assert.equal(r.code, 0, `${name}: rate: ${r.stderr}`);
    const learned = JSON.parse(readFileSync(join(t, 'qualification-stats.json'), 'utf8')).usage;
    assert.deepEqual(Object.keys(learned).sort(), ['five_hour', 'seven_day', name].sort(), name);
    assert.ok(Object.hasOwn(learned, name), name);
    assert.deepEqual(learned[name], {
      observed: [{ from: NOW, to: '2026-10-17T19:20:00Z', delta: 0.05, tokens: 200000, coefficient: 0.25 }],
      considered: 1, 'ratified-at': null, 'max-observed': 0.25, current: 0.24,
      skipped: { reset: 0, spanning: 0, 'unknown-tokens': 0, 'inexact-tokens': 0, 'zero-tokens': 0, 'negative-delta': 0 }
    }, name);
  }
});

// GPT review of #193, round 40 (R40-3): the required reviewer's walkthrough was a plain object keyed by profile id, so a
// profile named "__proto__" set the object's prototype instead of an entry and was missing from the decision's
// review-candidates (the reviewer itself was drawn from a separate list). Through the CLI, as R40-1
test('GPT review of #193, round 40 (R40-3): a profile named like an Object.prototype member is its own entry of the decision\'s review-candidates', () => {
  for (const name of ['__proto__', 'constructor', 'toString']) {
    const policy = policyWith((p) => { p.profiles = [...p.profiles, { ...p.profiles.find((x) => x.id === 'cc-opus-high'), id: name }]; });
    const t = tmp();
    const r = cli(['decide', writeJson(req({ taskId: 'r40-3', category: 'fix', candidates: ['cc-opus-high', name] })), '--trace', t, '--policy', policy]);
    assert.equal(r.code, 0, `${name}: ${r.stderr}`);
    const d = JSON.parse(readFileSync(join(t, 'decisions', 'r40-3-1.json'), 'utf8')).decision;
    assert.deepEqual(Object.keys(d['review-candidates']).sort(), ['cc-opus-high', name].sort(), `${name}: ${JSON.stringify(d['review-candidates'])}`);
    assert.ok(Object.hasOwn(d['review-candidates'], name), name);
    // the copy of cc-opus-high passes the reviewer's walk as cc-opus-high does
    assert.equal(d['review-candidates']['cc-opus-high'], null, name);
    assert.equal(d['review-candidates'][name], null, name);
  }
});

// GPT review of #193, round 40 (test note): the H1c test names a category like a member of Object.prototype; a profile so
// named is the other key of learn()'s counts, and dispatch and outcome name it too. Through the CLI, as H1c
test('GPT review of #193, round 40: a profile named like an Object.prototype member is decided, dispatched, closed and counted under its own name', () => {
  for (const name of ['constructor', 'toString', '__proto__']) {
    const policy = policyWith((p) => { p.profiles = [...p.profiles, { ...p.profiles.find((x) => x.id === 'cc-opus-high'), id: name }]; });
    const t = tmp();
    const d = cli(['decide', writeJson(req({ taskId: 'r40-p', category: 'fix', candidates: [name] })), '--trace', t, '--policy', policy]);
    assert.equal(d.code, 0, `${name}: decide: ${d.stderr}`);
    const file = JSON.parse(readFileSync(join(t, 'decisions', 'r40-p-1.json'), 'utf8'));
    assert.equal(file.decision.profile, name, name);
    assert.ok(Object.hasOwn(file.decision.candidates, name), name);
    const ds = cli(['dispatch', 'r40-p', name, '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(ds.code, 0, `${name}: dispatch: ${ds.stderr}`);
    const o = cli(['outcome', writeJson(outcome({ 'task-id': 'r40-p', outcome: 'accepted', 'original-brief-fingerprint': file['brief-fingerprint'], 'owner-profile': name })), '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(o.code, 0, `${name}: outcome: ${o.stderr}`);
    const r = cli(['rate', '--trace', t, '--now', NOW, '--policy', policy]);
    assert.equal(r.code, 0, `${name}: rate: ${r.stderr}`);
    const stats = JSON.parse(readFileSync(join(t, 'qualification-stats.json'), 'utf8')).stats;
    assert.deepEqual(Object.keys(stats), [name], `${name}: ${JSON.stringify(stats)}`);
    assert.equal(stats[name].fix.accepted, 1, name);
    const d2 = cli(['decide', writeJson(req({ taskId: 'r40-p-next', category: 'fix', candidates: [name] })), '--trace', t, '--policy', policy]);
    assert.equal(d2.code, 0, `${name}: a later decide on the trace: ${d2.stderr}`);
  }
});

// GPT review of #193, round 41 (R41-1): the ledger did not check a record's decision-seq or dispatch-seq, and learn()
// read a decision's tier as `entry.tiers[d['decision-seq']]`, a plain object's member: a dispatch record whose
// decision-seq was "__proto__" or "constructor" counted its outcome at the inherited member's tier ("fix@[object
// Object]"). The ledger admits each only as a positive integer, as route.mjs writes it (absent in records written before
// decision-seq was added), and learn() reads the tier as an own entry only, for records a caller gives it unread
test('GPT review of #193, round 41 (R41-1): a ledger record\'s decision-seq or dispatch-seq is a positive integer where given, and learning reads a decision\'s tier as an own entry only', () => {
  const trace = tmp();
  for (const id of ['r41-a', 'r41-b']) tieredCycle(trace, TIERED_PATH, id, 'fix', 'T1', 'cc-haiku-high', 'verification-failed');
  const want = ['demote cc-haiku-high from fix@T1: 2 consecutive verification-failed (r41-a, r41-b)'];
  assert.deepEqual(rate({ traceDir: trace, policyPath: TIERED_PATH, now: LATE }).proposals.map(proposalLine), want);
  const lines = readFileSync(join(trace, 'ledger.jsonl'), 'utf8').split('\n').filter(Boolean);
  // a copy of the trace whose r41-a record of `kind` has `key` set to `value`, or taken out for undefined
  const edited = (kind, key, value) => {
    const t = tmp();
    cpSync(trace, t, { recursive: true });
    const i = lines.findIndex((l) => { const r = JSON.parse(l); return r['task-id'] === 'r41-a' && r.kind === kind; });
    const out = lines.map((l, j) => {
      if (j !== i) return l;
      const r = JSON.parse(l);
      if (value === undefined) delete r[key]; else r[key] = value;
      return JSON.stringify(r);
    });
    writeFileSync(join(t, 'ledger.jsonl'), `${out.join('\n')}\n`);
    return { t, line: i + 1 };
  };
  for (const [kind, key] of [['dispatch', 'decision-seq'], ['outcome', 'dispatch-seq']]) {
    for (const bad of ['__proto__', 'constructor', '1', 0, -1, 1.5, null, true, {}]) {
      const { t, line } = edited(kind, key, bad);
      assert.throws(() => rate({ traceDir: t, policyPath: TIERED_PATH, now: LATE }), (e) => e.code === 4 && e.message.startsWith(`ledger line ${line} is not a §10.5 LedgerRecord (${key}); refusing to read or append`), `${key} ${JSON.stringify(bad)}`);
    }
  }
  // a dispatch recorded without decision-seq (records written before it was added) still reads, at the task's tier
  assert.deepEqual(rate({ traceDir: edited('dispatch', 'decision-seq', undefined).t, policyPath: TIERED_PATH, now: LATE }).proposals.map(proposalLine), want);
  // records a caller gives computeDecision unread: the tier is the decision's own entry, else the task's (here T1)
  const pol = loadPolicy(TIERED_PATH);
  for (const bad of ['__proto__', 'constructor', 'toString']) {
    const records = readLedger(trace).map((r) => (r.kind === 'dispatch' ? { ...r, 'decision-seq': bad } : r));
    const d = computeDecision(reqFor(pol, 'fix', { taskId: 'r41-next', difficultyTier: 'T1', now: LATE }), pol, records, { 'r41-a': 'fix', 'r41-b': 'fix' });
    assert.equal(d.profile, 'cc-haiku-high', bad);
    const pending = d.uncertainty.filter((u) => u.startsWith('pending proposal (not applied): '));
    assert.deepEqual(pending, [`pending proposal (not applied): ${want[0]}`], `${bad}: ${pending.join(' | ')}`);
  }
});

// twelfth break test of #193 (H1): categoryMap took a task's category, tier and declared tier from the decision file whose
// name sorted last, not from its latest decision: "<task>-10.json" sorts before "<task>-9.json", so a task whose latest
// decision was its tenth record or later was read in the category of an earlier one (rate counted its outcomes there, and a
// typed reference was checked against it), and a hand-walked file, which predates every decision route.mjs writes, outranked
// a later decision whenever its name ("hand-<task>.json") sorted after the task's own
test('twelfth break test of #193 (H1): a task is read in the category of its latest decision by ledger seq, not of the decision file whose name sorts last', () => {
  const read = [];
  for (const reviewAt of [9, 10, 11]) {
    const trace = tmp();
    cycle(trace, 'h1', 'fix', 'cc-opus-high', 'verification-failed'); // seqs 1-3
    for (let s = 4; s < reviewAt; s++) run(req({ taskId: 'h1', category: 'fix' }), { traceDir: trace });
    run(req({ taskId: 'h1', category: 'review' }), { traceDir: trace });
    const last = readLedger(trace).filter((r) => r['task-id'] === 'h1').at(-1);
    assert.deepEqual([last.seq, last.kind], [reviewAt, 'decision'], 'the review decision is the task\'s latest record');
    const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    read.push(`seq ${reviewAt}: ${Object.keys(r.stats.stats['cc-opus-high'] ?? {}).join(',')}`);
  }
  // a hand-walked decision file has no ledger-seq: it is older than the task's decisions, whatever the task is named
  // ("aa-h1" sorts before "hand-", so its hand file sorted last; "zz-h1" after)
  for (const task of ['aa-h1', 'zz-h1']) {
    const trace = tmp();
    cycle(trace, task, 'fix', 'cc-opus-high', 'verification-failed');
    writeFileSync(join(trace, 'decisions', `hand-${task}.json`), `${JSON.stringify({ request: { taskId: task, category: 'review' }, decision: { route: 'delegate' }, note: 'hand-walked' }, null, 1)}\n`);
    const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    read.push(`${task}: ${Object.keys(r.stats.stats['cc-opus-high'] ?? {}).join(',')}`);
  }
  // the latest decision: review at seqs 9, 10 and 11; fix, the decision at seq 1, over either hand-walked file
  assert.deepEqual(read, ['seq 9: review', 'seq 10: review', 'seq 11: review', 'aa-h1: fix', 'zz-h1: fix']);
});

// twelfth break test of #193 (H3): the policy check of the lead-direct price read `>= 0`, which JavaScript also answers
// true for null, "50", true, "" and [], while every bound reads the price only as a number (outRate). Such a policy
// loaded, and each delegate's all-in bound then carried no brief overhead, a silent zero the README says never occurs
test('twelfth break test of #193 (H3): a lead-direct price that is not a non-negative number is refused at load, as the brief overhead could not be bounded', () => {
  const leadModel = profileOf(POLICY, POLICY.economics['lead-direct-profile']).model;
  const read = [];
  for (const v of [50, 0, null, '50', true, '', [], {}, -1, 'ABSENT']) {
    const path = policyWith((p) => { if (v === 'ABSENT') delete p.prices[leadModel].output_rate_per_mtok; else p.prices[leadModel].output_rate_per_mtok = v; });
    try {
      const policy = loadPolicy(path);
      const d = computeDecision(req({ taskId: 'h3', category: 'fix', acceptanceChecks: checksFor('fix'), estimatedTokens: 50000 }), policy, []);
      read.push(`${JSON.stringify(v)}: loads, overhead ${d.candidates['cc-opus-high']['overhead-bound-usd']}`);
    } catch (e) {
      read.push(`${JSON.stringify(v)}: ${e.code} ${e.message}`);
    }
  }
  const refused = 'invalid policy: the lead-direct profile has no price; brief overhead cannot be bounded';
  assert.deepEqual(read, [
    '50: loads, overhead 1', '0: loads, overhead 0',
    ...['null', '"50"', 'true', '""', '[]', '{}', '-1', '"ABSENT"'].map((v) => `${v}: 2 ${refused}`)
  ]);
});

// twelfth break test of #193 (H4): a profile is recorded in the ledger by its identity tuple, "(<id>, <harness>, ...)", and
// read back by the text before the first comma, trimmed. A policy admitted any id, so one with a comma or a leading or
// trailing space was decided, but its dispatch read back as another id: refused as a host deviation, recorded under
// --deviation as the id the tuple gave back ("opus" for "opus,x"), and its outcome then refused
test('twelfth break test of #193 (H4): a profile id its identity tuple cannot carry is refused at load', () => {
  const read = [];
  for (const id of ['opus-x', 'opus,x', 'opus-x ', ' opus-x', ' ']) {
    const path = policyWith((p) => { p.profiles.push({ ...profileOf(p, 'cc-opus-high'), id, effort: 'max' }); });
    try {
      loadPolicy(path);
    } catch (e) {
      read.push(`${JSON.stringify(id)}: ${e.code} ${e.message}`);
      continue;
    }
    const trace = tmp();
    const d = decide(req({ taskId: 'h4', category: 'fix', candidates: [id] }), { traceDir: trace, policyPath: path });
    dispatch('h4', id, { projectStop: CLEAR, traceDir: trace, policyPath: path, now: NOW });
    recordOutcome(outcome({ 'task-id': 'h4', outcome: 'accepted', 'owner-profile': id, 'original-brief-fingerprint': d.briefFingerprint }), { traceDir: trace, policyPath: path, now: NOW });
    const ids = readLedger(trace).map((r) => `${r.kind} ${JSON.stringify(/^\(([^,]+),/.exec(r.profile)?.[1]?.trim())}`);
    read.push(`${JSON.stringify(id)}: ${d.decision.route}; ${ids.join('; ')}`);
  }
  const refused = (id) => `${JSON.stringify(id)}: 2 invalid policy: profile id ${JSON.stringify(id)} cannot be read back from its identity tuple (an id holds no comma and no leading or trailing space)`;
  assert.deepEqual(read, ['"opus-x": delegate; decision "opus-x"; dispatch "opus-x"; outcome "opus-x"', refused('opus,x'), refused('opus-x '), refused(' opus-x'), refused(' ')]);
});

// twelfth break test of #193 (H7): a speculative decision's set, speculative-profiles, was read from the ledger unchecked;
// every route.mjs writes it as a list of profile ids, but a record that held a string made dispatch outside the set an
// unexpected error ("decided.join is not a function", exit 1) and admitted, as inside the set, any id the string contains
test('twelfth break test of #193 (H7): a ledger record\'s speculative-profiles is a non-empty list of profile ids where given', () => {
  const trace = tmp();
  run(req({ taskId: 'h7', category: 'fix' }), { traceDir: trace });
  const dec = JSON.parse(readFileSync(join(trace, 'ledger.jsonl'), 'utf8').split('\n')[0]);
  assert.match(dec.detail, /^route delegate/, 'a delegate decision, made speculative below');
  const read = [];
  for (const sp of [['cc-opus-high', 'cc-fable-high'], 'cc-opus-high', [], ['cc-opus-high', ''], ['cc-opus-high', 1], null, { 0: 'cc-opus-high' }]) {
    const t = tmp();
    cpSync(trace, t, { recursive: true });
    writeFileSync(join(t, 'ledger.jsonl'), `${JSON.stringify({ ...dec, detail: 'route speculative', 'speculative-profiles': sp })}\n`);
    const st = cli(['status', 'h7', '--trace', t]);
    const out = cli(['dispatch', 'h7', 'cc-sonnet-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]);
    read.push(`${JSON.stringify(sp)}: status ${st.code}, dispatch outside ${out.code} ${out.stderr.split('\n')[0]}`);
  }
  const refused = (sp) => `${JSON.stringify(sp)}: status 4, dispatch outside 4 route.mjs: ledger line 1 is not a §10.5 LedgerRecord (speculative-profiles); refusing to read or append`;
  assert.deepEqual(read, [
    `["cc-opus-high","cc-fable-high"]: status 0, dispatch outside 3 route.mjs: decision seq 1 is speculative: dispatching cc-sonnet-high outside its set (cc-opus-high, cc-fable-high) is refused; a speculative route admits no host deviation (its shared budget is a hard ceiling, spec-v2 §8.4); decide again`,
    ...['cc-opus-high', [], ['cc-opus-high', ''], ['cc-opus-high', 1], null, { 0: 'cc-opus-high' }].map(refused)
  ]);
  // a string set admitted as decided any profile its text contains: refused now, and no dispatch is recorded
  const t = tmp();
  cpSync(trace, t, { recursive: true });
  writeFileSync(join(t, 'ledger.jsonl'), `${JSON.stringify({ ...dec, detail: 'route speculative', 'speculative-profiles': 'cc-opus-high and cc-fable-high' })}\n`);
  const inside = cli(['dispatch', 'h7', 'cc-fable-high', '--project-stop', CLEAR_JSON, '--trace', t, '--now', NOW]);
  assert.deepEqual([inside.code, inside.stderr.split('\n')[0]], [4, 'route.mjs: ledger line 1 is not a §10.5 LedgerRecord (speculative-profiles); refusing to read or append']);
  assert.equal(readFileSync(join(t, 'ledger.jsonl'), 'utf8').split('\n').filter(Boolean).length, 1, 'no dispatch recorded');
});

// twelfth break test of #193 (H5): learn() counts the outcome of a task with no decision file under the category
// "unknown" and proposes nothing for it, and a policy could name a category "unknown" too: its outcomes were counted
// without their tier, beside those of undecided tasks, and never proposed for. The name is refused at load
test('twelfth break test of #193 (H5): a policy category named "unknown", the name rate gives an outcome without a decision, is refused at load', () => {
  const read = [];
  for (const name of ['unknown', 'fix2']) {
    const p = JSON.parse(readFileSync(TIERED_PATH, 'utf8'));
    p.categories[name] = structuredClone(p.categories.fix);
    profileOf(p, 'cc-haiku-high')['qualified-for'].push(`${name}@T1`);
    const path = archivedPath(tmp());
    writeFileSync(path, policyJson(p));
    try {
      loadPolicy(path);
    } catch (e) {
      read.push(`${name}: ${e.code} ${e.message}`);
      continue;
    }
    const trace = tmp();
    for (const id of ['u-1', 'u-2']) tieredCycle(trace, path, id, name, 'T1', 'cc-haiku-high', 'verification-failed');
    const r = rate({ traceDir: trace, policyPath: path, now: LATE });
    read.push(`${name}: ${Object.keys(r.stats.stats['cc-haiku-high'] ?? {}).join(',')}; ${r.proposals.map(proposalLine).join('; ')}`);
  }
  try {
    loadPolicy(policyWith((q) => { q.categories.unknown = structuredClone(q.categories.fix); }));
    read.push('untiered unknown: loads');
  } catch (e) {
    read.push(`untiered unknown: ${e.code} ${e.message}`);
  }
  const refused = '2 invalid policy: category "unknown" is reserved: rate counts there the outcomes of a task with no decision file';
  assert.deepEqual(read, [
    `unknown: ${refused}`,
    'fix2: fix2@T1; demote cc-haiku-high from fix2@T1: 2 consecutive verification-failed (u-1, u-2)',
    `untiered unknown: ${refused}`
  ]);
});

// GPT review of #193, round 43 (R43-1): H4's check read a profile's id back from its identity tuple but not the tuple itself,
// which a previous result carries as its owner-profile and the request check reads only as six fields, none holding a
// comma or a parenthesis (TUPLE). A profile whose id held a parenthesis, or whose effort, config or harness id held a
// comma or a parenthesis, loaded and was decided, dispatched and closed, and the tuple its decision recorded was then
// refused as the owner-profile of the task's next request (exit 2)
test('GPT review of #193, round 43 (R43-1): a profile whose identity tuple a previous result cannot carry is refused at load', () => {
  const read = [];
  for (const [field, value] of [['id', 'opus-y'], ['id', 'opus(test)'], ['effort', 'max, fast'], ['config', 'structured-output (beta)'], ['harness.id', 'claude-code (x)']]) {
    const id = field === 'id' ? value : 'opus-y';
    const path = policyWith((p) => {
      if (field === 'harness.id') p.harness.id = value;
      p.profiles.push({ ...profileOf(p, 'cc-opus-high'), id, effort: 'max', ...(field === 'effort' || field === 'config' ? { [field]: value } : {}) });
    });
    try {
      loadPolicy(path);
    } catch (e) {
      read.push(`${field} ${JSON.stringify(value)}: ${e.code} ${e.message}`);
      continue;
    }
    const trace = tmp();
    try {
      const d = decide(req({ taskId: 'r431', category: 'fix', candidates: [id] }), { traceDir: trace, policyPath: path });
      dispatch('r431', id, { projectStop: CLEAR, traceDir: trace, policyPath: path, now: NOW });
      const o = outcome({ 'task-id': 'r431', 'owner-profile': d.decision['profile-tuple'], 'original-brief-fingerprint': d.briefFingerprint });
      recordOutcome(o, { traceDir: trace, policyPath: path, now: NOW });
      const again = decide(req({ taskId: 'r431', category: 'fix', previousResult: o, now: '2026-10-17T19:30:00Z' }), { traceDir: trace, policyPath: path });
      read.push(`${field} ${JSON.stringify(value)}: decided ${d.decision.route}, then ${again.decision.route} with its tuple as the previous owner`);
    } catch (e) {
      read.push(`${field} ${JSON.stringify(value)}: loads; ${e.code} ${e.message}`);
    }
  }
  const refused = (field, value, profile, tuple) => `${field} ${JSON.stringify(value)}: 2 invalid policy: profile ${profile}'s identity tuple ${tuple} cannot be carried as a previous result's owner-profile (none of its six fields may hold a comma or a parenthesis, or start or end with white space)`;
  const rest = `${POLICY.harness.id}, anthropic, ${OPUS.model}`;
  assert.deepEqual(read, [
    'id "opus-y": decided delegate, then delegate with its tuple as the previous owner',
    refused('id', 'opus(test)', 'opus(test)', `(opus(test), ${rest}, max, ${OPUS.config})`),
    refused('effort', 'max, fast', 'opus-y', `(opus-y, ${rest}, max, fast, ${OPUS.config})`),
    refused('config', 'structured-output (beta)', 'opus-y', `(opus-y, ${rest}, max, structured-output (beta))`),
    refused('harness.id', 'claude-code (x)', POLICY.profiles[0].id, `(${POLICY.profiles[0].id}, claude-code (x), anthropic, ${POLICY.profiles[0].model}, ${POLICY.profiles[0].effort}, ${POLICY.profiles[0].config})`)
  ]);
});

// GPT review of #193, round 43 (R43-2): the adapter writes every number by JSON, which writes Infinity as null, and JSON
// reads a number past a double's range (1e309) as Infinity, which `typeof r === 'number' && r >= 0` admits. A lead-direct
// price of 1e309 loaded and gave every delegate an infinite brief overhead; another profile's price of 1e309, or a finite
// price whose product with the tokens overflows, left that profile eligible with an infinite all-in bound, written as null;
// and an Outcome whose actual-spend was 1e309 was stored with actual-spend null and no actual-spend-basis, the form Item 4
// admits only beside "estimate-only". Each is refused now, and the Brief check refuses an infinite cash too
test('GPT review of #193, round 43 (R43-2): a price, a bound, an actual spend or a Brief cash that is not a finite number is refused', () => {
  const leadModel = profileOf(POLICY, POLICY.economics['lead-direct-profile']).model;
  const fixReq = (over = {}) => req({ taskId: 'r432', category: 'fix', estimatedTokens: 50000, ...over });
  const shown = (c) => (c.eligible ? `eligible, all-in ${JSON.stringify(c['all-in-bound-usd'])}, overhead ${JSON.stringify(c['overhead-bound-usd'])}` : `gate ${c['first-failing-gate']}: ${c.reason}`);
  const read = [];
  // the policy text holds 1e309 itself: JSON.stringify would write Infinity as null before loadPolicy read it
  for (const model of [leadModel, OPUS.model]) {
    const path = policyWith((p) => { p.prices[model].output_rate_per_mtok = 123456789.5; });
    writeFileSync(path, readFileSync(path, 'utf8').replace('"output_rate_per_mtok": 123456789.5', '"output_rate_per_mtok": 1e309'));
    try {
      read.push(`${model} at 1e309: loads; cc-opus-high ${shown(computeDecision(fixReq(), loadPolicy(path), []).candidates['cc-opus-high'])}`);
    } catch (e) {
      read.push(`${model} at 1e309: ${e.code} ${e.message}`);
    }
  }
  // a finite price whose bound overflows a double: 50000 tokens x 1e305 per MTok
  read.push(`${OPUS.model} at 1e305: cc-opus-high ${shown(computeDecision(fixReq(), loadPolicy(policyWith((p) => { p.prices[OPUS.model].output_rate_per_mtok = 1e305; })), []).candidates['cc-opus-high'])}`);
  // an Outcome whose actual-spend is 1e309, through the CLI from the file as it holds it
  const trace = tmp();
  const d = run(fixReq(), { traceDir: trace });
  dispatch('r432', d.decision.profile, { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
  const file = join(tmp(), 'outcome.json');
  writeFileSync(file, JSON.stringify(outcome({ 'task-id': 'r432', 'owner-profile': d.decision.profile, 'original-brief-fingerprint': d.briefFingerprint, evidence: { ...outcome().evidence, 'actual-spend': 123456789.5 } })).replace('"actual-spend":123456789.5', '"actual-spend":1e309'));
  const o = cli(['outcome', file, '--trace', trace, '--now', NOW]);
  const stored = existsSync(join(trace, 'outcomes')) ? readdirSync(join(trace, 'outcomes')).map((f) => JSON.stringify(JSON.parse(readFileSync(join(trace, 'outcomes', f), 'utf8')).evidence)) : ['none'];
  read.push(`actual-spend 1e309: exit ${o.code} ${(o.stderr || o.stdout).split('\n')[0]}; stored ${stored.join(', ')}`);
  // a Brief: route.mjs makes its cash from the all-in bound, finite now; the check refuses an infinite one too
  const brief = computeDecision(fixReq(), loadPolicy(POLICY_PATH), []).brief;
  for (const cash of [brief.allowance.cash, Infinity]) {
    try {
      validateBrief({ ...brief, allowance: { ...brief.allowance, cash } }, { callsRemaining: 6, repairsAllowed: 1, now: NOW });
      read.push(`Brief cash ${cash}: valid`);
    } catch (e) {
      read.push(`Brief cash ${cash}: ${e.code} ${e.message}`);
    }
  }
  assert.deepEqual(read, [
    `${leadModel} at 1e309: 2 invalid policy: prices.${leadModel}.output_rate_per_mtok is not a finite number (JSON reads a number past a double's range, such as 1e309, as Infinity)`,
    `${OPUS.model} at 1e309: 2 invalid policy: prices.${OPUS.model}.output_rate_per_mtok is not a finite number (JSON reads a number past a double's range, such as 1e309, as Infinity)`,
    `${OPUS.model} at 1e305: cc-opus-high gate 4: the all-in bound for ${OPUS.model} is not a finite number (work Infinity, review 10.45, overhead 1): it cannot be bounded (no silent infinity)`,
    'actual-spend 1e309: exit 2 route.mjs: invalid Outcome (spec-v2 §10.3): evidence.actual-spend; stored none',
    `Brief cash ${brief.allowance.cash}: valid`,
    'Brief cash Infinity: 2 refusing to emit an invalid Brief (spec-v2 §10.1, §14): allowance.cash'
  ]);
});

// GPT review of #193, round 43 (R43-3): accounting.strict's deadline-per-task-hours was checked with `> 0`, which JavaScript
// also answers true for true, "12" and [12], and for Infinity (1e309 in the file): such a policy loaded, and the task's cap
// then read true as 1 hour, "12" and [12] as 12 hours, and Infinity as no cap. It is read now as the usage windows' numbers
// are, a finite number
test('GPT review of #193, round 43 (R43-3): a deadline-per-task-hours that is not a finite number above 0 is refused at load', () => {
  const read = [];
  for (const v of [12, 0.5, true, '12', [12], 0, -1, null, 'RAW 1e309', 'ABSENT']) {
    const path = policyWith((p) => {
      const s = p.accounting.strict;
      if (v === 'ABSENT') delete s['deadline-per-task-hours'];
      else s['deadline-per-task-hours'] = v === 'RAW 1e309' ? 123456789.5 : v;
    });
    if (v === 'RAW 1e309') writeFileSync(path, readFileSync(path, 'utf8').replace('"deadline-per-task-hours": 123456789.5', '"deadline-per-task-hours": 1e309'));
    try {
      read.push(`${JSON.stringify(v)}: loads, deadline ${computeDecision(req({ taskId: 'r433', deadline: '2026-10-20T06:00:00Z' }), loadPolicy(path), []).deadline}`);
    } catch (e) {
      read.push(`${JSON.stringify(v)}: ${e.code} ${e.message}`);
    }
  }
  const refused = (v) => `${JSON.stringify(v)}: 2 invalid policy: accounting.strict.deadline-per-task-hours must be a finite number > 0 (hours; a boolean, a string or a list is not read as one)`;
  assert.deepEqual(read, [
    '12: loads, deadline 2026-10-18T07:00:00Z', '0.5: loads, deadline 2026-10-17T19:30:00Z',
    ...[true, '12', [12], 0, -1, null, 'RAW 1e309', 'ABSENT'].map(refused)
  ]);
});

// GPT review of #193, round 43 (R43-4): of two decision files at one task's same ledger seq, categoryMap took the one whose
// name sorted last, so a copy of a decision file in another category or tier (an inconsistent restore) set the task's
// category or tier by its file name. Two files at one seq that agree are one decision; two that differ are refused (exit 4),
// for a hand-walked file too, which has no ledger seq
test('GPT review of #193, round 43 (R43-4): two decision files at one task\'s ledger seq that differ in category or tier are refused, not chosen by file name', () => {
  const trace = tmp();
  cycle(trace, 'r434', 'fix', 'cc-opus-high', 'verification-failed'); // seqs 1-3
  const dec = JSON.parse(readFileSync(join(trace, 'decisions', 'r434-1.json'), 'utf8'));
  const hand = { request: { taskId: 'r434h', category: 'review' }, decision: { route: 'delegate' }, note: 'hand-walked' };
  const read = [];
  for (const [what, files] of [
    ['a copy, same', { 'a-copy.json': dec }],
    ['z copy, same', { 'z-copy.json': dec }],
    ['a copy, review', { 'a-copy.json': { ...dec, request: { ...dec.request, category: 'review' } } }],
    ['z copy, review', { 'z-copy.json': { ...dec, request: { ...dec.request, category: 'review' } } }],
    ['z copy, T2', { 'z-copy.json': { ...dec, decision: { ...dec.decision, 'difficulty-tier': 'T2' } } }],
    ['two hand files, same', { 'hand-r434h.json': hand, 'hand-r434h-2.json': hand }],
    ['two hand files, fix and review', { 'hand-r434h.json': hand, 'hand-r434h-2.json': { ...hand, request: { ...hand.request, category: 'fix' } } }]
  ]) {
    const t = tmp();
    cpSync(trace, t, { recursive: true });
    for (const [name, j] of Object.entries(files)) writeFileSync(join(t, 'decisions', name), `${JSON.stringify(j, null, 1)}\n`);
    try {
      const r = rate({ traceDir: t, policyPath: POLICY_PATH, now: NOW });
      read.push(`${what}: ${Object.keys(r.stats.stats['cc-opus-high'] ?? {}).join(',')}`);
    } catch (e) {
      const dc = cli(['decide', writeJson(req({ taskId: 'r434-other' })), '--trace', t]);
      read.push(`${what}: ${e.code} ${e.message}; decide ${dc.code}`);
    }
  }
  const refused = (a, b, task, at, x, y) => `${a} and ${b} record task "${task}" ${at} as different decisions (${x}; ${y}); refusing to choose one by file name`;
  assert.deepEqual(read, [
    'a copy, same: fix', 'z copy, same: fix',
    `a copy, review: 4 decision files ${refused('a-copy.json', 'r434-1.json', 'r434', 'at ledger seq 1', 'review, no tier', 'fix, no tier')}; decide 4`,
    `z copy, review: 4 decision files ${refused('r434-1.json', 'z-copy.json', 'r434', 'at ledger seq 1', 'fix, no tier', 'review, no tier')}; decide 4`,
    `z copy, T2: 4 decision files ${refused('r434-1.json', 'z-copy.json', 'r434', 'at ledger seq 1', 'fix, no tier', 'fix, T2')}; decide 4`,
    'two hand files, same: fix',
    `two hand files, fix and review: 4 decision files ${refused('hand-r434h-2.json', 'hand-r434h.json', 'r434h', 'without a ledger seq (hand-walked)', 'fix, no tier', 'review, no tier')}; decide 4`
  ]);
});

// GPT review of #193, round 44 (R44-1): validateUsageWindows admitted any finite coefficient above 0, and a finite coefficient
// can still give a headroom, (stop-at - lead-reserve - utilization) / coefficient, that is not finite: 1e-310 gave Infinity
// and 1e-305 overflowed round4, and the decision file wrote either as null. usage.jsonl's utilization was read as any
// number, so 1e309 there (JSON's Infinity) did the same. Each is refused where it is read now; a coefficient above 1e6 (one
// token using more than the whole window) is refused too, and the headroom is checked again where it is computed, for a
// policy given to computeDecision as an object
test('GPT review of #193, round 44 (R44-1): a coefficient or a recorded utilization that makes the usage headroom not a finite number is refused, never written as null', () => {
  const read = [];
  const headroomOf = (trace, taskId) => JSON.parse(readFileSync(join(trace, 'decisions', `${taskId}-1.json`), 'utf8')).decision.usage.windows.five_hour['headroom-mtok'];
  for (const c of [1e-310, 1e-305, 1e-300, 1e6, 1e7]) {
    const path = policyWithUsage((u) => { u.windows.five_hour['utilization-per-mtok'] = c; });
    try {
      loadPolicy(path);
    } catch (e) {
      read.push(`${c}: ${e.code} ${e.message}`);
      continue;
    }
    const trace = tmp();
    usageCli(trace, rateLimitInfo(NOW), NOW, path);
    const d = decideOn(req({ taskId: 'r441' }), trace, path);
    const h = headroomOf(trace, 'r441');
    read.push(`${c}: loads; ${d.decision.route}, five_hour headroom-mtok ${h === null ? 'null' : h > 6.4e299 ? 'about 6.5e299' : h}`);
  }
  // usage.jsonl as a hand edit or a damaged copy may hold it: the utilization is not a number in [0, 1]
  for (const u of ['1e309', '1.5', '-0.1']) {
    const trace = tmp();
    writeFileSync(join(trace, 'usage.jsonl'), `{"ts":"${NOW}","windows":{"five_hour":{"utilization":${u},"resets-at":"${FIVE_RESET}"},"seven_day":{"utilization":0.05,"resets-at":"${SEVEN_RESET}"}},"source":"rate_limit_event","note":null}\n`);
    const r = cli(['decide', writeJson(req({ taskId: 'r441u' })), '--trace', trace, '--policy', USAGE_POLICY_PATH]);
    read.push(`usage.jsonl utilization ${u}: exit ${r.code} ${r.code === 0 ? `headroom-mtok ${JSON.stringify(headroomOf(trace, 'r441u'))}` : (r.stderr || r.stdout).split('\n')[0].replace(trace, '<trace>')}`);
  }
  // a policy object computeDecision is given as it is, not loaded: the headroom is checked where it is computed
  const policy = loadPolicy(USAGE_POLICY_PATH);
  policy['usage-windows'].windows.five_hour['utilization-per-mtok'] = 1e-310;
  const readings = [{ ts: NOW, windows: { five_hour: { utilization: 0.2, 'resets-at': FIVE_RESET }, seven_day: { utilization: 0.05, 'resets-at': SEVEN_RESET } } }];
  try {
    const h = computeDecision(req({ taskId: 'r441c' }), policy, [], {}, { readings }).usage.windows.five_hour['headroom-mtok'];
    read.push(`computeDecision with 1e-310: headroom-mtok ${h}`);
  } catch (e) {
    read.push(`computeDecision with 1e-310: ${e.code} ${e.message}`);
  }
  const small = (c) => `${c}: 2 invalid policy: usage-windows.windows.five_hour.utilization-per-mtok ${c} is too small: the headroom it gives, (stop-at - lead-reserve - utilization) / ${c} Mtok, is not a finite number at 4 decimals (JSON writes Infinity as null)`;
  const notReading = (u) => `usage.jsonl utilization ${u}: exit 4 route.mjs: usage.jsonl line 1 is not a usage reading; refusing to read or append (<trace>/usage.jsonl)`;
  assert.deepEqual(read, [
    small(1e-310), small(1e-305),
    '1e-300: loads; delegate, five_hour headroom-mtok about 6.5e299',
    '1000000: loads; blocked, five_hour headroom-mtok 0',
    '10000000: 2 invalid policy: usage-windows.windows.five_hour.utilization-per-mtok 10000000 is more than 1e6: it says one token uses more than the whole window, which no pair of readings can show',
    notReading('1e309'), notReading('1.5'), notReading('-0.1'),
    'computeDecision with 1e-310: 2 usage window five_hour: the headroom (0.9 - 0.05 - 0.2) / 1e-310 - 0 / 1e6 Mtok is not a finite number at 4 decimals; it is not written (JSON writes Infinity as null)'
  ]);
});

// GPT review of #193, round 44 (R44-2): outcome read an Outcome's owner-profile with tupleId alone, the text before the first
// comma, while the task's next request reads a previous result's owner as a policy profile id or a whole identity tuple
// (TUPLE). An Outcome whose owner was a truncated tuple, a tuple of seven fields or a tuple with text after it was stored,
// then refused as the next request's previous result (exit 2). Every reader now reads it one way: a policy id, or a whole
// tuple (one of an earlier model is one too), and outcome refuses anything else before writing it; so does a typed reference
test('GPT review of #193, round 44 (R44-2): an Outcome\'s owner-profile is read one way by outcome, the request check and a typed reference', () => {
  // the identity tuple as route.mjs writes it (profileTuple)
  const profileTuple = (p, pr) => `(${pr.id}, ${p.harness.id}, anthropic, ${pr.model}, ${pr.effort}, ${pr.config})`;
  const tuple = profileTuple(POLICY, OPUS);
  const fields = tuple.slice(1, -1).split(', ');
  const read = [];
  for (const [what, owner] of [
    ['the tuple', tuple],
    ['the id', OPUS.id],
    ['a tuple of an earlier model', `(${[fields[0], fields[1], fields[2], 'claude-opus-4-1', ...fields.slice(4)].join(', ')})`],
    ['a truncated tuple', `(${fields.slice(0, 2).join(', ')}`],
    ['a tuple of seven fields', `(${[...fields, 'extra'].join(', ')})`],
    ['a tuple with text after it', `${tuple} (copied)`]
  ]) {
    const trace = tmp();
    const taskId = `r442-${read.length}`;
    const d = run(req({ taskId, category: 'fix', candidates: [OPUS.id] }), { traceDir: trace });
    dispatch(taskId, OPUS.id, { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const o = outcome({ 'task-id': taskId, 'owner-profile': owner, 'original-brief-fingerprint': d.briefFingerprint });
    try {
      recordOutcome(o, { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    } catch (e) {
      read.push(`${what}: outcome ${e.code} ${e.message}; stored ${existsSync(join(trace, 'outcomes')) ? readdirSync(join(trace, 'outcomes')).length : 0}`);
      continue;
    }
    try {
      read.push(`${what}: stored, then ${run(req({ taskId, category: 'fix', previousResult: o, now: '2026-10-17T19:30:00Z' }), { traceDir: trace }).decision.route} with it as the previous result`);
    } catch (e) {
      read.push(`${what}: stored, then ${e.code} ${e.message}`);
    }
  }
  // a typed reference to an accepted Outcome whose owner-profile is a truncated tuple (a copy of the store, edited)
  const store = tmp();
  refStore();
  cpSync(REF_STORE, store, { recursive: true });
  const file = join(store, 'trace', 'outcomes', 'ref-t2-3.json');
  const ref = JSON.parse(readFileSync(file, 'utf8'));
  for (const owner of [profileTuple(POLICY, OPUS), `(${fields.slice(0, 2).join(', ')}`]) {
    writeFileSync(file, `${JSON.stringify({ ...ref, 'owner-profile': owner }, null, 1)}\n`);
    try {
      read.push(`reference, owner ${owner}: loads ${loadPolicy(withLine('cc-opus-high', REF_T2, store))['policy-revision']}`);
    } catch (e) {
      read.push(`reference, owner ${owner}: ${e.code} ${e.message}`);
    }
  }
  const neither = (what, owner) => `${what}: outcome 2 owner-profile ${owner} is neither a policy profile id nor an identity tuple (the forms the task's next request reads a previous result's owner in); stored 0`;
  assert.deepEqual(read, [
    'the tuple: stored, then delegate with it as the previous result',
    'the id: stored, then delegate with it as the previous result',
    'a tuple of an earlier model: stored, then delegate with it as the previous result',
    neither('a truncated tuple', `(${fields.slice(0, 2).join(', ')}`),
    neither('a tuple of seven fields', `(${[...fields, 'extra'].join(', ')})`),
    neither('a tuple with text after it', `${tuple} (copied)`),
    `reference, owner ${profileTuple(POLICY, OPUS)}: loads host-policy-5`,
    `reference, owner (${fields.slice(0, 2).join(', ')}: 2 invalid policy: profile cc-opus-high evidence '${REF_T2}' cannot be resolved: trace/outcomes/ref-t2-3.json names its owner-profile as ${JSON.stringify(`(${fields.slice(0, 2).join(', ')}`)}, which is neither a policy profile id nor an identity tuple`
  ]);
});

// GPT review of #193, round 44 (R44-3): a count was checked with Number.isInteger, which also admits 1e308 and 2^53 + 2, which
// a double does not hold exactly. Two accepted Outcomes of actual-tokens 1e308 between two readings summed to Infinity in
// rate's usage learning: the observation's tokens were written as null and its coefficient as 0. A count is a safe integer
// now; a sum of counts that is not one is skipped (learning) or not projected (Gate 4), and a decision record whose
// usage-tokens is not a count is refused at dispatch, never dispatched without the usage recheck
test('GPT review of #193, round 44 (R44-3): token counts are safe integers, and a sum of them past 2^53 - 1 is never learnt from, projected or written', () => {
  const read = [];
  const MAX = Number.MAX_SAFE_INTEGER;
  // an Outcome's actual-tokens
  for (const t of [1e308, MAX + 3, MAX]) {
    try {
      route.validateOutcome(withTokens({ 'task-id': 'r443' }, t));
      read.push(`actual-tokens ${t}: valid`);
    } catch (e) {
      read.push(`actual-tokens ${t}: ${e.code} ${e.message}`);
    }
  }
  // two accepted Outcomes of 2^53 - 1 tokens each between two readings: each is a count, their sum is not
  const trace = tmp();
  readingAt(trace, at(0), 0.2, 0.05);
  unitAt(trace, 'r443-a', at(10), MAX);
  unitAt(trace, 'r443-b', at(20), MAX);
  readingAt(trace, at(30), 0.3, 0.06);
  const u = rateOn(trace).stats.usage.five_hour;
  read.push(`learning: observed ${JSON.stringify(u.observed.map((o) => [o.tokens, o.coefficient]))}, skipped ${JSON.stringify(u.skipped)}`);
  // a request's estimatedTokens
  try {
    read.push(`estimatedTokens ${MAX + 3}: route ${computeDecision(req({ taskId: 'r443r', estimatedTokens: MAX + 3 }), POLICY, []).route}`);
  } catch (e) {
    read.push(`estimatedTokens ${MAX + 3}: ${e.code} ${e.message}`);
  }
  // Gate 4's usage tokens: work + overhead (no required reviewer here: the edited policy is not the archived text, so the
  // text rule names none), each a count, past 2^53 - 1 together (a coefficient small enough that the projection fits and
  // a headroom-tested large enough that Gate 2 admits the work)
  const p = JSON.parse(JSON.stringify(USAGE_POLICY));
  for (const w of Object.values(p['usage-windows'].windows)) w['utilization-per-mtok'] = 1e-20;
  for (const pr of p.profiles) pr['headroom-tested'] = MAX;
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  const t2 = tmp();
  usageCli(t2, rateLimitInfo(NOW), NOW, path);
  const d = decideOn(req({ taskId: 'r443g', candidates: [OPUS.id], estimatedTokens: MAX - 1 }), t2, path);
  read.push(`usage tokens past 2^53 - 1: ${d.decision.route}, usage-tokens ${d.decision['usage-tokens']}; ${OPUS.id}: ${d.decision.candidates[OPUS.id].reason}`);
  // a decision record whose usage-tokens is not a count (a hand edit): dispatch refuses it rather than skip the recheck
  for (const v of [1.5, MAX + 3]) {
    const t3 = tmp();
    usageCli(t3, rateLimitInfo(NOW), NOW);
    decideOn(req({ taskId: 'r443d', candidates: [OPUS.id] }), t3);
    const ledger = join(t3, 'ledger.jsonl');
    const lines = readFileSync(ledger, 'utf8').split('\n');
    const rec = JSON.parse(lines[0]);
    lines[0] = JSON.stringify({ ...rec, 'usage-tokens': 123456789 }).replace('123456789', String(v));
    writeFileSync(ledger, lines.join('\n'));
    const r = cli(['dispatch', 'r443d', OPUS.id, '--trace', t3, '--now', NOW, '--policy', USAGE_POLICY_PATH, '--project-stop', JSON.stringify(CLEAR)]);
    const disp = readFileSync(ledger, 'utf8').trim().split('\n').map((l) => JSON.parse(l)).find((x) => x.kind === 'dispatch');
    read.push(`decision usage-tokens ${v}: exit ${r.code} ${r.code ? (r.stderr || r.stdout).split('\n')[0] : `dispatched, usage-tokens ${disp['usage-tokens']}`}`);
  }
  const notCount = (t) => `actual-tokens ${t}: 2 invalid Outcome (spec-v2 §10.3): evidence.actual-tokens (an integer from 0 to 2^53 - 1, or null = unknown)`;
  assert.deepEqual(read, [
    notCount(1e308), notCount(MAX + 3), `actual-tokens ${MAX}: valid`,
    'learning: observed [], skipped {"reset":0,"spanning":0,"unknown-tokens":0,"inexact-tokens":1,"zero-tokens":0,"negative-delta":0}',
    `estimatedTokens ${MAX + 3}: 2 invalid request: estimatedTokens`,
    `usage tokens past 2^53 - 1: blocked, usage-tokens null; ${OPUS.id}: usage tokens to project, work ${MAX - 1} + review 0 + brief overhead ${USAGE_POLICY.economics['delegate-overhead-tokens']}, total past 2^53 - 1, which a double does not hold exactly; they cannot be projected`,
    'decision usage-tokens 1.5: exit 4 route.mjs: decision seq 1 of r443d records usage-tokens 1.5, which is not a count (an integer from 0 to 2^53 - 1); refusing to dispatch without the usage recheck',
    `decision usage-tokens ${MAX + 3}: exit 4 route.mjs: decision seq 1 of r443d records usage-tokens ${MAX + 3}, which is not a count (an integer from 0 to 2^53 - 1); refusing to dispatch without the usage recheck`
  ]);
});

// GPT review of #193, round 44 (R44-4): a reading's resetsAt in epoch seconds was checked as a finite number above 0, then
// made a time by isoOf, whose toISOString throws a RangeError past a date's range (8.64e12 s): with a window long enough
// to admit it, `usage` ended in an unexpected error (exit 1). Inside that range but from year 10000, isoOf writes
// "+275760-...", which usage.jsonl is read back in four digits, so the reading was recorded and every later read of
// usage.jsonl refused it (exit 4). The time is checked now against the last one usage.jsonl can hold (exit 2)
test('GPT review of #193, round 44 (R44-4): a resetsAt in epoch seconds past the last time usage.jsonl can hold is refused, never an unexpected error or an unreadable line', () => {
  const read = [];
  const MAX = Number.MAX_SAFE_INTEGER;
  for (const [len, resetsAt] of [[1e16, 1e16], [MAX, 9e15], [MAX, 8.64e12], [MAX, 253402300799]]) {
    const path = policyWithUsage((u) => { u.windows.five_hour['length-seconds'] = len; });
    try {
      loadPolicy(path);
    } catch (e) {
      read.push(`length-seconds ${len}: ${e.code} ${e.message}`);
      continue;
    }
    const t = tmp();
    const r = cli(['usage', writeJson({ windows: { five_hour: { utilization: 0.2, resetsAt }, seven_day: { utilization: 0.05, 'resets-at': SEVEN_RESET } } }), '--trace', t, '--now', NOW, '--policy', path]);
    const first = (x) => (x.stderr || x.stdout).split('\n')[0].replace(t, '<trace>');
    if (r.code !== 0) {
      read.push(`resetsAt ${resetsAt}: exit ${r.code} ${first(r)}${existsSync(join(t, 'usage.jsonl')) ? '; usage.jsonl written' : ''}`);
      continue;
    }
    const recorded = JSON.parse(readFileSync(join(t, 'usage.jsonl'), 'utf8')).windows.five_hour['resets-at'];
    const again = cli(['usage', '--trace', t, '--now', NOW, '--policy', path]);
    read.push(`resetsAt ${resetsAt}: recorded ${recorded}; usage then exit ${again.code}${again.code ? ` ${first(again)}` : ''}`);
  }
  assert.deepEqual(read, [
    'length-seconds 10000000000000000: 2 invalid policy: usage-windows.windows.five_hour.length-seconds must be a positive integer (at most 2^53 - 1)',
    'resetsAt 9000000000000000: exit 2 route.mjs: invalid usage reading: five_hour resetsAt 9000000000000000 (epoch seconds) is after 9999-12-31T23:59:59.999Z, the last time usage.jsonl can hold (ISO-8601 with a four-digit year)',
    'resetsAt 8640000000000: exit 2 route.mjs: invalid usage reading: five_hour resetsAt 8640000000000 (epoch seconds) is after 9999-12-31T23:59:59.999Z, the last time usage.jsonl can hold (ISO-8601 with a four-digit year)',
    'resetsAt 253402300799: recorded 9999-12-31T23:59:59Z; usage then exit 0'
  ]);
});

// GPT review of #193, round 45 (R45-1): dispatchedSince summed the usage-tokens of the dispatches a reading does not
// hold without checking the sum. Each was a count (R44-3), but two of 2^53 - 1 and 2 summed to 9007199254740992, not
// 9007199254740993: usage printed it as the count dispatched and not in the reading, and a decision blocked by the
// R44-3 check recorded it as its dispatched-not-in-reading-tokens. A total past 2^53 - 1 is now not written or printed
// as a count: Gate 4 and the dispatch recheck block on it, the decision writes it and each window's headroom as null,
// and usage says it is not counted. A total of exactly 2^53 - 1 is still a count
test('GPT review of #193, round 45 (R45-1): the tokens dispatched and not in the reading are never written or printed as a count once their sum passes 2^53 - 1', () => {
  const MAX = Number.MAX_SAFE_INTEGER;
  const read = [];
  let tokens = null;
  for (const [a, b] of [[MAX, 2], [MAX - 2, 2]]) {
    const trace = tmp();
    assert.equal(usageCli(trace, rateLimitInfo(NOW), NOW).code, 0);
    for (const [i, m] of [[1, 1], [2, 2]]) {
      tokens = decideOn(req({ taskId: `r451-${i}`, candidates: [OPUS.id], now: at(m) }), trace).decision['usage-tokens'];
      dispatch(`r451-${i}`, OPUS.id, { projectStop: CLEAR, traceDir: trace, policyPath: USAGE_POLICY_PATH, now: at(m) });
    }
    // decided before the edit, dispatched after it: the dispatch recheck reads the same total
    decideOn(req({ taskId: 'r451-4', candidates: [OPUS.id], now: at(2) }), trace);
    // two dispatches after the reading, of a and b tokens (a hand edit: each is a count)
    const ledger = join(trace, 'ledger.jsonl');
    let k = 0;
    writeFileSync(ledger, readFileSync(ledger, 'utf8').split('\n').map((l) => {
      if (!l.trim() || JSON.parse(l).kind !== 'dispatch') return l;
      k += 1;
      return l.replace(/"usage-tokens":\d+/, `"usage-tokens":${k === 1 ? a : b}`);
    }).join('\n'));
    const text = route.usageSummary({ traceDir: trace, policyPath: USAGE_POLICY_PATH, now: at(3) }).text;
    read.push(`${a} + ${b}: usage | ${text.split('\n').filter((l) => /dispatched|five_hour/.test(l)).map((l) => l.trim()).join(' | ')}`);
    const d = decideOn(req({ taskId: 'r451-3', candidates: [OPUS.id], now: at(3) }), trace);
    const u = JSON.parse(readFileSync(join(trace, 'decisions', 'r451-3-1.json'), 'utf8')).decision.usage;
    read.push(`${a} + ${b}: decide ${d.decision.route}, dispatched-not-in-reading-tokens ${u['dispatched-not-in-reading-tokens']}, headroom-mtok ${u.windows.five_hour['headroom-mtok']} and ${u.windows.seven_day['headroom-mtok']}; ${d.decision.candidates[OPUS.id].reason}`);
    const r = cli(['dispatch', 'r451-4', OPUS.id, '--trace', trace, '--now', at(3), '--policy', USAGE_POLICY_PATH, '--project-stop', CLEAR_JSON]);
    read.push(`${a} + ${b}: dispatch exit ${r.code} ${(r.stderr || r.stdout).split('\n')[0]}`);
  }
  assert.deepEqual(read, [
    `${MAX} + 2: usage | dispatched and not in the reading: past 2^53 - 1 tokens, which a double does not hold exactly; not counted, and no headroom is computed | five_hour: utilization 0.2, resets 2026-10-17T23:00:00Z, headroom not computed (the tokens dispatched and not in the reading total past 2^53 - 1) | seven_day: utilization 0.05, resets 2026-10-23T19:00:00Z, headroom not computed (the tokens dispatched and not in the reading total past 2^53 - 1)`,
    `${MAX} + 2: decide blocked, dispatched-not-in-reading-tokens null, headroom-mtok null and null; usage reading 2026-10-17T19:00:00Z: the tokens dispatched and not in the reading total past 2^53 - 1, which a double does not hold exactly; they cannot be projected; refresh with route.mjs usage`,
    `${MAX} + 2: dispatch exit 3 route.mjs: usage check refused ${OPUS.id} (decision seq 1, usage-tokens TOKENS): usage reading 2026-10-17T19:00:00Z: the tokens dispatched and not in the reading total past 2^53 - 1, which a double does not hold exactly; they cannot be projected; refresh with route.mjs usage`,
    `${MAX - 2} + 2: usage | dispatched and not in the reading: ${MAX} tokens (${MAX} since the reading, 0 in flight from before it) | five_hour: utilization 0.2, resets 2026-10-17T23:00:00Z, headroom -9007199252.0327 Mtok ((0.9 - 0.05 - 0.2) / 0.24 - ${MAX / 1e6} dispatched and not in the reading) | seven_day: utilization 0.05, resets 2026-10-23T19:00:00Z, headroom -9007199241.4077 Mtok ((0.9 - 0.05 - 0.05) / 0.06 - ${MAX / 1e6} dispatched and not in the reading)`,
    `${MAX - 2} + 2: decide blocked, dispatched-not-in-reading-tokens ${MAX}, headroom-mtok -9007199252.0327 and -9007199241.4077; usage tokens to project, TOKENS with ${MAX} dispatched and not in the reading, total past 2^53 - 1, which a double does not hold exactly; they cannot be projected`,
    `${MAX - 2} + 2: dispatch exit 3 route.mjs: usage check refused ${OPUS.id} (decision seq 1, usage-tokens TOKENS): usage tokens to project, TOKENS with ${MAX} dispatched and not in the reading, total past 2^53 - 1, which a double does not hold exactly; they cannot be projected`
  ].map((x) => x.replaceAll('TOKENS', String(tokens))));
});

// GPT review of #193, round 45 (R45-2): rate proposed raising headroom-tested to the largest accepted run rounded up to
// the next thousand, unchecked: a run of 2^53 - 1 tokens proposed 9007199254741000, past 2^53 - 1, and a policy that
// ratified it read the profile's context headroom as untested, so Gate 2 blocked every task on it. A proposal is now at
// most 2^53 - 1, which a run's tokens never pass, so the ratified headroom still covers the run. A run whose rounding
// stays within 2^53 - 1 is proposed as before
test('GPT review of #193, round 45 (R45-2): a headroom proposal is at most 2^53 - 1, so ratifying it never leaves the profile untested', () => {
  const MAX = Number.MAX_SAFE_INTEGER;
  const read = [];
  for (const tokens of [MAX, MAX - 990, MAX - 991]) {
    const trace = tmp();
    const d = run(req({ taskId: 'r452' }), { traceDir: trace });
    dispatch('r452', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    recordOutcome(withTokens({ 'task-id': 'r452', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, tokens), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const r = rate({ traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    assert.equal(r.headroomProposals.length, 1, String(tokens));
    const [h] = r.headroomProposals;
    const line = r.text.split('\n').filter((l) => l.startsWith('PROPOSAL profiles.'));
    const ratified = policyWith((p) => { p.profiles.find((x) => x.id === 'cc-opus-high')['headroom-tested'] = h.to; });
    const next = run(req({ taskId: 'r452-next', candidates: ['cc-opus-high'] }), { traceDir: tmp(), policyPath: ratified }).decision;
    const chosen = next.route === 'blocked' ? `blocked (${next.candidates['cc-opus-high'].reason})` : `${next.route} to ${next.profile}`;
    read.push(`${tokens}: ${line.join(' | ')}; to is a safe integer: ${Number.isSafeInteger(h.to)}; ratified, the next decision on cc-opus-high: ${chosen}`);
  }
  const suffix = (tokens, to) => `PROPOSAL profiles.cc-opus-high.headroom-tested: 514000 -> ${to} (accepted outcome r452 completed ${tokens} tokens); ${HEADROOM_SUFFIX}; to is a safe integer: true; ratified, the next decision on cc-opus-high: delegate to cc-opus-high`;
  assert.deepEqual(read, [
    `9007199254740991: ${suffix(9007199254740991, 9007199254740991)}`,
    `9007199254740001: ${suffix(9007199254740001, 9007199254740991)}`,
    `9007199254740000: ${suffix(9007199254740000, 9007199254740000)}`
  ]);
});

// GPT review of #193, round 45 (R45-3): a ledger record's profile was checked only as a non-empty string, and its
// readers took the profile id as the text before the first comma (tupleId), which reads the whole string when there is
// none: an outcome record whose profile a hand edit left as "(cc-opus-high, broken" or "cc-opus-high" was read, and
// rate counted it as an accepted outcome of cc-opus-high. route.mjs writes a profile as a whole identity tuple (six
// fields, TUPLE) or null, and a record that names one in any other form is now not a LedgerRecord (exit 4), as the
// reader of a previous result's owner already refuses a malformed tuple. A whole tuple is read as before
test('GPT review of #193, round 45 (R45-3): a ledger record names its profile by a whole identity tuple or null, so no reader takes an id from a malformed one', () => {
  const read = [];
  const cases = [['outcome', '(cc-opus-high, broken'], ['outcome', 'cc-opus-high'], ['outcome', '(cc-opus-high)'],
    ['outcome', `${OPUS_TUPLE} `], ['dispatch', '(cc-opus-high, broken'], ['outcome', OPUS_TUPLE]];
  for (const [kind, profile] of cases) {
    const trace = tmp();
    const d = run(req({ taskId: 'r453' }), { traceDir: trace });
    dispatch('r453', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    recordOutcome(withTokens({ 'task-id': 'r453', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, 1000), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const path = join(trace, 'ledger.jsonl');
    writeFileSync(path, readFileSync(path, 'utf8').split('\n').map((l) => {
      if (!l) return l;
      const r = JSON.parse(l);
      return r.kind === kind ? JSON.stringify({ ...r, profile }) : l;
    }).join('\n'));
    const r = cli(['rate', '--trace', trace, '--now', NOW]);
    const counted = () => JSON.stringify(JSON.parse(readFileSync(join(trace, 'qualification-stats.json'), 'utf8')).stats['cc-opus-high'] ?? null);
    read.push(`${kind} profile ${JSON.stringify(profile)}: rate exit ${r.code}${r.code ? ` ${r.stderr.trim()}` : `; cc-opus-high counted ${counted()}`}`);
  }
  const refused = (line) => `rate exit 4 route.mjs: ledger line ${line} is not a §10.5 LedgerRecord (profile); refusing to read or append`;
  assert.deepEqual(read, [
    `outcome profile "(cc-opus-high, broken": ${refused(3)}`,
    `outcome profile "cc-opus-high": ${refused(3)}`,
    `outcome profile "(cc-opus-high)": ${refused(3)}`,
    `outcome profile ${JSON.stringify(`${OPUS_TUPLE} `)}: ${refused(3)}`,
    `dispatch profile "(cc-opus-high, broken": ${refused(2)}`,
    `outcome profile ${JSON.stringify(OPUS_TUPLE)}: rate exit 0; cc-opus-high counted {"review":{"accepted":1,"blocked":0,"cancelled":0,"cost-overrun":0,"deviations":0,"escalated":0,"partial":0,"verification-failed":0}}`
  ]);
});

// GPT review of #193, round 45 (R45-4): a reading's window was read in epoch seconds only when resetsAt was a number
// above 0, but named in messages and written by isoOf whenever resetsAt was a number at all, so a resetsAt of 0 or -1
// beside an ISO-8601 resets-at was checked as that ISO time and then written as isoOf made it: under a window of
// 2^53 - 1 s, "9999-12-31T23:59:59-01:00" was written as "+010000-01-01T00:59:59Z", which every later read of
// usage.jsonl refused (exit 4); a resets-at more than a window out was named as "0 (epoch seconds)"; and one with an
// offset was rewritten in UTC. The form chosen once (epoch seconds, or ISO-8601 as given) is now the one checked, named
// and written, and the written time must read back. resetsAt above 0 still wins over resets-at
test('GPT review of #193, round 45 (R45-4): a reading window\'s time is checked, named and written in the one form chosen for it, and what is written reads back', () => {
  const read = [];
  const MAX = Number.MAX_SAFE_INTEGER;
  const cases = [
    ['ISO past 9999 in UTC', MAX, { resetsAt: 0, 'resets-at': '9999-12-31T23:59:59-01:00' }],
    ['ISO more than a window out', null, { resetsAt: 0, 'resets-at': '2026-10-19T19:00:00Z' }],
    ['ISO with an offset', null, { resetsAt: -1, 'resets-at': '2026-10-17T22:00:00+01:00' }],
    ['epoch seconds beside an ISO', null, { resetsAt: 1792274400, 'resets-at': '2026-10-17T20:00:00Z' }]
  ];
  for (const [label, len, five] of cases) {
    const path = policyWithUsage((u) => { if (len !== null) u.windows.five_hour['length-seconds'] = len; });
    const t = tmp();
    const r = cli(['usage', writeJson({ windows: { five_hour: { utilization: 0.2, ...five }, seven_day: { utilization: 0.05, 'resets-at': SEVEN_RESET } } }), '--trace', t, '--now', NOW, '--policy', path]);
    const first = (x) => (x.stderr || x.stdout).split('\n')[0].replace(t, '<trace>');
    if (r.code !== 0) {
      read.push(`${label}: exit ${r.code} ${first(r)}${existsSync(join(t, 'usage.jsonl')) ? '; usage.jsonl written' : ''}`);
      continue;
    }
    const recorded = JSON.parse(readFileSync(join(t, 'usage.jsonl'), 'utf8')).windows.five_hour['resets-at'];
    const again = cli(['usage', '--trace', t, '--now', NOW, '--policy', path]);
    read.push(`${label}: recorded ${recorded}; usage then exit ${again.code}${again.code ? ` ${first(again)}` : ''}`);
  }
  assert.deepEqual(read, [
    // recorded as given with R45-4 alone; since R45-5 the time is after the last one read (10000-01-01T00:59:59Z in UTC)
    'ISO past 9999 in UTC: exit 2 route.mjs: invalid usage reading: five_hour resets-at missing or not a time (resetsAt in epoch seconds, or resets-at ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond)',
    'ISO more than a window out: exit 2 route.mjs: invalid usage reading: five_hour resets-at 2026-10-19T19:00:00Z is more than one window length (18000 s) after the reading ts 2026-10-17T19:00:00Z',
    'ISO with an offset: recorded 2026-10-17T22:00:00+01:00; usage then exit 0',
    'epoch seconds beside an ISO: recorded 2026-10-17T22:00:00Z; usage then exit 0'
  ]);
});

// GPT review of #193, round 45 (R45-5): isoMs read any four-digit-year ISO-8601 time, but an offset moves it past
// 9999-12-31T23:59:59.999Z or before 0000-01-01T00:00:00Z in UTC, where isoOf writes a six-digit year with a sign that
// isoMs does not read back: a request whose now and deadline were such times made decide write a capped deadline of
// "+010000-..." or "-000001-...", which the ledger check refused as an unexpected invalid LedgerRecord. And a resetsAt
// with a fraction of a millisecond was compared before isoOf dropped the fraction, so a reset recorded equal to the
// reading's ts passed as strictly after it. Every time read is now in that common range, so every time written from one
// reads back, and a resetsAt is compared at the millisecond it is written with. Times inside the range are read as before
test('GPT review of #193, round 45 (R45-5): every time read is from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, and a reset is compared at the precision written', () => {
  const read = [];
  for (const [label, hours, now, deadline] of [
    ['now and deadline past 9999 in UTC', 1, '9999-12-31T23:00:00-02:00', '9999-12-31T23:00:00-04:00'],
    ['now before 0000 in UTC', 0.5, '0000-01-01T00:00:00+01:00', '0000-01-01T05:00:00Z'],
    ['now and deadline in 9999', 1, '9999-12-31T20:00:00Z', '9999-12-31T23:00:00Z']
  ]) {
    const path = policyWith((p) => { p.accounting.strict['deadline-per-task-hours'] = hours; });
    try {
      const d = run(req({ taskId: 'r455', now, deadline }), { traceDir: tmp(), policyPath: path }).decision;
      read.push(`${label}: decided, deadline ${d.deadline}${d['deadline-capped'] ? ' (capped)' : ''}`);
    } catch (e) {
      read.push(`${label}: exit ${e.code} ${e.message}`);
    }
  }
  for (const resetsAt of [1792263600.0005, 1792263600.0015]) {
    const t = tmp();
    const r = cli(['usage', writeJson({ windows: { five_hour: { utilization: 0.2, resetsAt }, seven_day: { utilization: 0.05, 'resets-at': SEVEN_RESET } } }), '--trace', t, '--now', NOW, '--policy', USAGE_POLICY_PATH]);
    read.push(`resetsAt ${resetsAt}: exit ${r.code}${r.code ? ` ${r.stderr.split('\n')[0]}` : `; recorded ${JSON.parse(readFileSync(join(t, 'usage.jsonl'), 'utf8')).windows.five_hour['resets-at']}`}`);
  }
  const RANGE = 'ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond';
  assert.deepEqual(read, [
    `now and deadline past 9999 in UTC: exit 2 invalid request: deadline must be ${RANGE}`,
    `now before 0000 in UTC: exit 2 invalid request: now must be ${RANGE}`,
    'now and deadline in 9999: decided, deadline 9999-12-31T21:00:00Z (capped)',
    'resetsAt 1792263600.0005: exit 2 route.mjs: invalid usage reading: five_hour resets-at 2026-10-17T19:00:00Z is not strictly after the reading ts 2026-10-17T19:00:00Z',
    'resetsAt 1792263600.0015: exit 0; recorded 2026-10-17T19:00:00.001Z'
  ]);
});

// a qualification date that is not a calendar day passed Gate 2: "2026-13-01" parsed to NaN, and `now >= NaN` is false, so
// the profile was never expired; an impossible day such as "2027-02-30" rolled over to another day, and a qualified-at was
// checked only for being truthy. Each is refused where the policy is loaded, and Gate 2 fails a policy object that holds
// one; a null qualification stays unqualified, and a request time on an impossible day is refused
test('GPT review of #193, round 46 (R46-1): a qualification date or a request time that is not a calendar day is refused, never read as unexpired', () => {
  const read = [];
  const opusWith = (set) => (p) => Object.assign(p.profiles.find((x) => x.id === 'cc-opus-high'), set);
  for (const [label, set] of [
    ['expires month 13', { expires: '2026-13-01' }],
    ['expires 30 February', { expires: '2027-02-30' }],
    ['expires a number', { expires: 20270115 }],
    ['qualified-at month 13', { 'qualified-at': '2026-13-01' }],
    ['qualified-at 31 November', { 'qualified-at': '2026-11-31' }],
    ['qualified-at a number', { 'qualified-at': 20261017 }],
    ['qualified-at null', { 'qualified-at': null }],
    ['expires null', { expires: null }],
    ['calendar days', { 'qualified-at': '2026-10-17', expires: '2027-01-15' }],
    ['expires 29 February 2028', { expires: '2028-02-29' }]
  ]) {
    try {
      const d = computeDecision(req({ candidates: ['cc-opus-high'] }), loadPolicy(policyWith(opusWith(set))), []);
      read.push(`${label}: loaded; ${d.candidates['cc-opus-high'].eligible ? 'eligible' : `gate ${d.candidates['cc-opus-high']['first-failing-gate']}: ${d.candidates['cc-opus-high'].reason}`}`);
    } catch (e) {
      read.push(`${label}: ${e.message}`);
    }
  }
  // a policy object computeDecision is given without loadPolicy: Gate 2 fails it closed
  for (const [label, set] of [['object expires month 13', { expires: '2026-13-01' }], ['object qualified-at a number', { 'qualified-at': 1 }]]) {
    const policy = loadPolicy(policyWith(opusWith({ 'qualified-at': '2026-10-17', expires: '2027-01-15' })));
    opusWith(set)(policy);
    const c = computeDecision(req({ candidates: ['cc-opus-high'] }), policy, []).candidates['cc-opus-high'];
    read.push(`${label}: ${c.eligible ? 'eligible' : `gate ${c['first-failing-gate']}: ${c.reason}`}`);
  }
  for (const [label, over] of [['deadline 31 November', { deadline: '2026-11-31T12:00:00Z' }], ['now 31 September', { now: '2026-09-31T19:00:00Z' }]]) {
    try {
      const d = run(req({ taskId: 'r461', candidates: ['cc-opus-high'], ...over }), { traceDir: tmp() }).decision;
      read.push(`${label}: decided, deadline ${d.deadline}`);
    } catch (e) {
      read.push(`${label}: exit ${e.code} ${e.message}`);
    }
  }
  const DAY = 'a calendar day (YYYY-MM-DD) or ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond, or null (unqualified)';
  const RANGE = 'ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond';
  assert.deepEqual(read, [
    `expires month 13: invalid policy: profile cc-opus-high expires must be ${DAY}; got "2026-13-01"`,
    `expires 30 February: invalid policy: profile cc-opus-high expires must be ${DAY}; got "2027-02-30"`,
    `expires a number: invalid policy: profile cc-opus-high expires must be ${DAY}; got 20270115`,
    `qualified-at month 13: invalid policy: profile cc-opus-high qualified-at must be ${DAY}; got "2026-13-01"`,
    `qualified-at 31 November: invalid policy: profile cc-opus-high qualified-at must be ${DAY}; got "2026-11-31"`,
    `qualified-at a number: invalid policy: profile cc-opus-high qualified-at must be ${DAY}; got 20261017`,
    'qualified-at null: loaded; gate 2: missing or stale capability fingerprint (qualified-at null)',
    'expires null: loaded; gate 2: missing or stale capability fingerprint (expires null)',
    'calendar days: loaded; eligible',
    'expires 29 February 2028: loaded; eligible',
    'object expires month 13: gate 2: missing or stale capability fingerprint (expires "2026-13-01" is not a calendar day or a time)',
    'object qualified-at a number: gate 2: missing or stale capability fingerprint (qualified-at 1 is not a calendar day or a time)',
    `deadline 31 November: exit 2 invalid request: deadline must be ${RANGE}`,
    `now 31 September: exit 2 invalid request: now must be ${RANGE}`
  ]);
});

// a deadline-per-task-hours that is not a whole number of milliseconds made the capped deadline a fraction of a
// millisecond after now: Gate 4 read it as open, the deadline was written truncated (equal to now), and decide refused its
// own Brief. The cap is a whole millisecond, the one written, before any comparison
test('GPT review of #193, round 46 (R46-2): a capped deadline is compared at the millisecond it is written with', () => {
  const read = [];
  for (const hours of [0.0000001, 0.001, 1.0000001]) {
    const path = policyWith((p) => { p.accounting.strict['deadline-per-task-hours'] = hours; });
    try {
      const d = run(req({ taskId: 'r462', candidates: ['cc-opus-high'] }), { traceDir: tmp(), policyPath: path }).decision;
      const c = d.candidates['cc-opus-high'];
      read.push(`hours ${hours}: ${d.route}, deadline ${d.deadline}${d['deadline-capped'] ? ' (capped)' : ''}${c.eligible ? '' : `; gate ${c['first-failing-gate']}: ${c.reason}`}`);
    } catch (e) {
      read.push(`hours ${hours}: exit ${e.code} ${e.message}`);
    }
  }
  assert.deepEqual(read, [
    `hours 1e-7: blocked, deadline ${NOW} (capped); gate 4: deadline expired: now ${NOW} not strictly before ${NOW}`,
    'hours 0.001: delegate, deadline 2026-10-17T19:00:03.600Z (capped)',
    'hours 1.0000001: delegate, deadline 2026-10-17T20:00:00Z (capped)'
  ]);
});

// two readings of one window were paired only when their resets-at strings were equal, so one reset instant written with
// another offset ('2026-10-17T23:00:00Z', '2026-10-18T00:00:00+01:00') was skipped as a reset, and its observation lost.
// The instants are compared
test('GPT review of #193, round 46 (R46-3): rate pairs two readings whose resets-at are one instant written differently', () => {
  const read = [];
  for (const [label, second] of [['same text', FIVE_RESET], ['same instant, +01:00', '2026-10-18T00:00:00+01:00'], ['same instant, .000Z', '2026-10-17T23:00:00.000Z'], ['another instant', '2026-10-17T23:00:01Z']]) {
    const trace = tmp();
    readingAt(trace, at(0), 0.2, 0.05);
    unitAt(trace, 'r463', at(30), 100000);
    readingAt(trace, at(60), 0.4, 0.06, second);
    const r = rateOn(trace);
    const u = r.stats.usage.five_hour;
    read.push(`${label}: observed [${u.observed.map((o) => o.coefficient).join(', ')}], skipped as reset ${u.skipped.reset}; proposals ${r.usageProposals.filter((p) => p.window === 'five_hour').map((p) => `${p.direction} ${p.from} -> ${p.to}`).join(', ') || 'none'}`);
  }
  assert.deepEqual(read, [
    'same text: observed [2], skipped as reset 0; proposals up 0.24 -> 2',
    'same instant, +01:00: observed [2], skipped as reset 0; proposals up 0.24 -> 2',
    'same instant, .000Z: observed [2], skipped as reset 0; proposals up 0.24 -> 2',
    'another instant: observed [], skipped as reset 1; proposals none'
  ]);
});

// Gate 4's usage tokens are a sum of counts (work + review + brief overhead; a speculative set's members), which need
// not be one: past 2^53 - 1 the double printed in the reason was not the sum (9007199254740989 + 0 + 4 was printed as
// 9007199254740992). The reason names the operands, never a total past 2^53 - 1
test('GPT review of #193, round 46 (R46-4): a usage-token sum past 2^53 - 1 is named by its operands, never printed as a total', () => {
  const read = [];
  const p = JSON.parse(JSON.stringify(USAGE_POLICY));
  for (const w of Object.values(p['usage-windows'].windows)) w['utilization-per-mtok'] = 1e-20;
  for (const pr of p.profiles) pr['headroom-tested'] = Number.MAX_SAFE_INTEGER;
  p.economics['delegate-overhead-tokens'] = 4;
  const path = archivedPath(tmp());
  writeFileSync(path, policyJson(p));
  const t = tmp();
  usageCli(t, rateLimitInfo(NOW), NOW, path);
  const one = decideOn(req({ taskId: 'r464a', candidates: [OPUS.id], estimatedTokens: 9007199254740989 }), t, path);
  read.push(`one candidate: ${one.decision.route}; ${OPUS.id}: ${one.decision.candidates[OPUS.id].reason}`);
  const spec = decideOn(req({ taskId: 'r464b', estimatedTokens: 2 ** 52 + 1, uncertainty: 'high', hostOptIns: { speculative: true } }), t, path);
  read.push(`speculative pair: ${spec.decision.route}, usage-tokens ${spec.decision['usage-tokens']}; ${spec.decision.uncertainty.find((u) => u.startsWith('uncertainty high'))}`);
  const members = spec.decision['eligible-ordered'].slice(0, 2);
  const TAIL = 'total past 2^53 - 1, which a double does not hold exactly; they cannot be projected';
  assert.deepEqual(read, [
    `one candidate: blocked; ${OPUS.id}: usage tokens to project, work 9007199254740989 + review 0 + brief overhead 4, ${TAIL}`,
    `speculative pair: delegate, usage-tokens ${2 ** 52 + 5}; uncertainty high; speculative not used (the set's summed usage projection does not fit: usage tokens to project, ${members.map((m) => `${m} ${2 ** 52 + 5}`).join(' + ')}, ${TAIL})`
  ]);
});

// an identity tuple's fields were checked to hold no comma or parenthesis, not to be trimmed, so "( cc-opus-high, ...)"
// was a tuple whose id tupleId read, trimmed, as cc-opus-high, and a field with an edge space gave another same-profile
// key (sameKey) for the same profile. No field of a tuple starts or ends with a space now, wherever one is read: a ledger
// record's profile, an Outcome's owner-profile, a request's previous result
test('GPT review of #193, round 46 (R46-5): an identity tuple whose field starts or ends with a space is no identity tuple', () => {
  const read = [];
  const spaced = [['id after "("', OPUS_TUPLE.replace('(', '( ')], ['provider after ", "', OPUS_TUPLE.replace(', anthropic', ',  anthropic')], ['config before ")"', OPUS_TUPLE.replace(/\)$/, ' )')]];
  for (const [label, profile] of [...spaced, ['whole', OPUS_TUPLE]]) {
    const trace = tmp();
    const d = run(req({ taskId: 'r465' }), { traceDir: trace });
    dispatch('r465', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    recordOutcome(withTokens({ 'task-id': 'r465', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, 1000), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const path = join(trace, 'ledger.jsonl');
    writeFileSync(path, readFileSync(path, 'utf8').split('\n').map((l) => (l && JSON.parse(l).kind === 'outcome' ? JSON.stringify({ ...JSON.parse(l), profile }) : l)).join('\n'));
    const r = cli(['rate', '--trace', trace, '--now', NOW]);
    read.push(`ledger profile, ${label}: rate exit ${r.code}${r.code ? ` ${r.stderr.trim()}` : ''}`);
  }
  for (const [label, owner] of [...spaced, ['whole', OPUS_TUPLE]]) {
    const trace = tmp();
    const d = run(req({ taskId: 'r465o' }), { traceDir: trace });
    dispatch('r465o', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const r = cli(['outcome', writeJson(outcome({ 'task-id': 'r465o', 'original-brief-fingerprint': d.briefFingerprint, 'owner-profile': owner })), '--trace', trace, '--now', NOW]);
    read.push(`Outcome owner-profile, ${label}: outcome exit ${r.code}${r.code ? ` ${r.stderr.trim()}` : ''}`);
    try {
      computeDecision(req({ taskId: 'r465r', previousResult: outcome({ 'task-id': 'r465r', 'owner-profile': owner }) }), POLICY, []);
      read.push(`previous result owner-profile, ${label}: decided`);
    } catch (e) {
      read.push(`previous result owner-profile, ${label}: ${e.code} ${e.message}`);
    }
  }
  // a policy profile whose field ends with a space makes such a tuple: refused at load, as a comma or a parenthesis is
  for (const [label, set] of [['effort " high"', { effort: ' high' }], ['model "claude-opus-5-5 "', { model: `${OPUS.model} ` }]]) {
    try {
      loadPolicy(policyWith((p) => Object.assign(p.profiles.find((x) => x.id === 'cc-opus-high'), set)));
      read.push(`policy ${label}: loaded`);
    } catch (e) {
      read.push(`policy ${label}: ${e.code} ${e.message}`);
    }
  }
  const ledger = (label) => `ledger profile, ${label}: rate exit 4 route.mjs: ledger line 3 is not a §10.5 LedgerRecord (profile); refusing to read or append`;
  const owner = (label, o) => `Outcome owner-profile, ${label}: outcome exit 2 route.mjs: owner-profile ${o} is neither a policy profile id nor an identity tuple (the forms the task's next request reads a previous result's owner in)`;
  const prev = (label) => `previous result owner-profile, ${label}: 2 invalid request: previousResult.owner-profile is neither a policy profile id nor an identity tuple`;
  assert.deepEqual(read, [
    ...spaced.map(([label]) => ledger(label)), 'ledger profile, whole: rate exit 0',
    ...spaced.flatMap(([label, o]) => [owner(label, o), prev(label)]), 'Outcome owner-profile, whole: outcome exit 0', 'previous result owner-profile, whole: decided',
    `policy effort " high": 2 invalid policy: profile cc-opus-high's identity tuple ${OPUS_TUPLE.replace(`, ${OPUS.effort}`, `,  ${OPUS.effort}`)} cannot be carried as a previous result's owner-profile (none of its six fields may hold a comma or a parenthesis, or start or end with white space)`,
    `policy model "claude-opus-5-5 ": 2 invalid policy: profile cc-opus-high's identity tuple ${OPUS_TUPLE.replace(OPUS.model, `${OPUS.model} `)} cannot be carried as a previous result's owner-profile (none of its six fields may hold a comma or a parenthesis, or start or end with white space)`
  ]);
});

// a ledger record's task-id was checked only as a non-empty string, though route.mjs writes only ids TASK_ID admits and
// its readers key maps by it, and its brief-fingerprint was matched with a regex that coerces its argument, so a list
// holding one fingerprint passed. The policy's revision was matched the same way. Each is checked for its type and form
test('GPT review of #193, round 46 (R46-6): a ledger record\'s task-id is one TASK_ID admits, and a value matched by a pattern is a string first', () => {
  const read = [];
  // a task-id is changed on every record of the task (one record alone breaks the task's seq and is refused for that)
  const cases = [['every', { 'task-id': 'r466 ' }], ['every', { 'task-id': '__proto__' }], ['every', { 'task-id': '../r466' }],
    ['decision', (r) => ({ 'brief-fingerprint': [r['brief-fingerprint']] })], ['decision', () => ({ 'brief-fingerprint': null })], ['every', { 'task-id': 'r466.b' }]];
  for (const [kind, set] of cases) {
    const trace = tmp();
    const d = run(req({ taskId: 'r466' }), { traceDir: trace });
    dispatch('r466', 'cc-opus-high', { projectStop: CLEAR, traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    recordOutcome(withTokens({ 'task-id': 'r466', outcome: 'accepted', 'original-brief-fingerprint': d.briefFingerprint }, 1000), { traceDir: trace, policyPath: POLICY_PATH, now: NOW });
    const path = join(trace, 'ledger.jsonl');
    let edit = '';
    writeFileSync(path, readFileSync(path, 'utf8').split('\n').map((l) => {
      if (!l || (kind !== 'every' && JSON.parse(l).kind !== kind)) return l;
      const r = JSON.parse(l);
      const change = typeof set === 'function' ? set(r) : set;
      edit = JSON.stringify(change).replace(/[0-9a-f]{64}/, '<fp>');
      return JSON.stringify({ ...r, ...change });
    }).join('\n'));
    const r = cli(['rate', '--trace', trace, '--now', NOW]);
    read.push(`${kind} ${edit}: rate exit ${r.code}${r.code ? ` ${r.stderr.trim()}` : ''}`);
  }
  // the fixture is host-policy-1, which keeps the upstream block's old name, smartrouter
  for (const [label, set] of [['["host-policy-1"]', { 'policy-revision': ['host-policy-1'] }], ['42', { 'policy-revision': 42 }], ['"host-policy-10"', { 'policy-revision': 'host-policy-10' }]]) {
    try {
      loadPolicy(policyWith((p) => Object.assign(p, set)));
      read.push(`policy-revision ${label}: loaded`);
    } catch (e) {
      read.push(`policy-revision ${label}: ${e.code} ${e.message}`);
    }
  }
  const refused = (line, field) => `rate exit 4 route.mjs: ledger line ${line} is not a §10.5 LedgerRecord (${field}); refusing to read or append`;
  assert.deepEqual(read, [
    `every {"task-id":"r466 "}: ${refused(1, 'task-id')}`,
    `every {"task-id":"__proto__"}: ${refused(1, 'task-id')}`,
    `every {"task-id":"../r466"}: ${refused(1, 'task-id')}`,
    `decision {"brief-fingerprint":["<fp>"]}: ${refused(1, 'brief-fingerprint')}`,
    'decision {"brief-fingerprint":null}: rate exit 0',
    'every {"task-id":"r466.b"}: rate exit 0',
    'policy-revision ["host-policy-1"]: 2 invalid policy: policy-revision must be a string when present; got ["host-policy-1"]',
    'policy-revision 42: 2 invalid policy: policy-revision must be a string when present; got 42',
    'policy-revision "host-policy-10": 2 invalid policy: the upstream block is named smartrouter; rename it holdshort (ADR-0003; only the archived host-policy-1..5, and host-policy-6 as its frozen copy under trace/policies/, keep the old name)'
  ]);
});

// the cap was Math.floor(start + hours * 3600000): the sum is rounded to a double before the floor, so an hours value
// whose milliseconds are just under a whole one (2.77775e-7 h is 0.99999 ms) was capped a millisecond after the policy's
// deadline, and the task delegated at the start it should have been blocked at. The milliseconds are counted exactly
// from the hours value as written, then rounded down
test('GPT review of #193, round 47 (R47-1): the deadline cap is never later than start plus the policy\'s hours', () => {
  const read = [];
  for (const hours of [2.77775e-7, 8.333333333333333e-7, 0.3, 1e300]) {
    const path = policyWith((p) => { p.accounting.strict['deadline-per-task-hours'] = hours; });
    try {
      const d = run(req({ taskId: 'r471', candidates: ['cc-opus-high'] }), { traceDir: tmp(), policyPath: path }).decision;
      const c = d.candidates['cc-opus-high'];
      read.push(`hours ${hours}: ${d.route}, deadline ${d.deadline}${d['deadline-capped'] ? ' (capped)' : ''}${c.eligible ? '' : `; gate ${c['first-failing-gate']}: ${c.reason}`}`);
    } catch (e) {
      read.push(`hours ${hours}: exit ${e.code} ${e.message}`);
    }
  }
  assert.deepEqual(read, [
    `hours 2.77775e-7: blocked, deadline ${NOW} (capped); gate 4: deadline expired: now ${NOW} not strictly before ${NOW}`,
    'hours 8.333333333333333e-7: delegate, deadline 2026-10-17T19:00:00.002Z (capped)',
    'hours 0.3: delegate, deadline 2026-10-17T19:18:00Z (capped)',
    `hours 1e+300: delegate, deadline ${DEADLINE}`
  ]);
});

// a time was read with any number of fraction digits, and Date.parse drops every digit past the millisecond, so
// "...T23:00:00.0001Z" and "...T23:00:00.0009Z", two instants, were read as one (a reset compared at the precision written
// was not), and "9999-12-31T23:59:59.9999Z", after the last time read, passed the range check. A digit past the
// millisecond must be 0 (trailing zeros, as Python writes ".100000", still read)
test('GPT review of #193, round 47 (R47-2): a time with a nonzero digit past the millisecond is refused, never read as another', () => {
  const read = [];
  for (const [label, now, deadline] of [
    ['now .0001', '2026-10-17T19:00:00.0001Z', DEADLINE],
    ['deadline .9999 in 9999', '9999-12-31T20:00:00Z', '9999-12-31T23:59:59.9999Z'],
    ['now .100000', '2026-10-17T19:00:00.100000Z', DEADLINE]
  ]) {
    try {
      const d = run(req({ taskId: 'r472', now, deadline }), { traceDir: tmp(), policyPath: POLICY_PATH }).decision;
      read.push(`${label}: decided, deadline ${d.deadline}${d['deadline-capped'] ? ' (capped)' : ''}`);
    } catch (e) {
      read.push(`${label}: exit ${e.code} ${e.message}`);
    }
  }
  const t = tmp();
  for (const [now, at] of [[NOW, '2026-10-17T23:00:00.0009Z'], ['2026-10-17T19:01:00Z', '2026-10-17T23:00:00.000Z']]) {
    const r = cli(['usage', writeJson({ windows: { five_hour: { utilization: 0.2, 'resets-at': at }, seven_day: { utilization: 0.05, 'resets-at': SEVEN_RESET } } }), '--trace', t, '--now', now, '--policy', USAGE_POLICY_PATH]);
    read.push(`usage resets-at ${at}: exit ${r.code}${r.code ? ` ${r.stderr.split('\n')[0]}` : ''}`);
  }
  // a usage.jsonl edited to hold such a time is refused where it is read
  const file = join(t, 'usage.jsonl');
  writeFileSync(file, readFileSync(file, 'utf8').replace('2026-10-17T23:00:00.000Z', '2026-10-17T23:00:00.0001Z'));
  const again = cli(['usage', '--trace', t, '--now', '2026-10-17T19:01:00Z', '--policy', USAGE_POLICY_PATH]);
  read.push(`usage.jsonl resets-at .0001: exit ${again.code} ${(again.stderr || again.stdout).split('\n')[0].replace(t, '<trace>')}`);
  const RANGE = 'ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond';
  assert.deepEqual(read, [
    `now .0001: exit 2 invalid request: now must be ${RANGE}`,
    `deadline .9999 in 9999: exit 2 invalid request: deadline must be ${RANGE}`,
    `now .100000: decided, deadline ${DEADLINE}`,
    `usage resets-at 2026-10-17T23:00:00.0009Z: exit 2 route.mjs: invalid usage reading: five_hour resets-at missing or not a time (resetsAt in epoch seconds, or resets-at ${RANGE})`,
    'usage resets-at 2026-10-17T23:00:00.000Z: exit 0',
    'usage.jsonl resets-at .0001: exit 4 route.mjs: usage.jsonl line 1 is not a usage reading; refusing to read or append (<trace>/usage.jsonl)'
  ]);
});

// a reference's Outcome file was resolved without the outcome record it names: an Outcome file written into outcomes/
// with no ledger record (ref-t2-99.json, a copy with a ts) qualified the profile, and an Outcome file that disagreed with
// its record (another result, owner or Brief fingerprint, a ts that is not a time) was read as the file says. The record
// must exist, answer a dispatch of the referencing profile, and agree with the file
test('GPT review of #193, round 47 (R47-3): a reference\'s Outcome is backed by its outcome record and that record\'s dispatch, and agrees with them', () => {
  refStore();
  const store = tmp();
  cpSync(REF_TRACE, join(store, 'trace'), { recursive: true });
  const out = (name) => join(store, 'trace', 'outcomes', name);
  const t2 = JSON.parse(readFileSync(out('ref-t2-3.json'), 'utf8'));
  const read = [];
  const check = (label, id, line, prepare) => {
    const keep = prepare?.();
    try {
      read.push(`${label}: loads ${loadPolicy(withLine(id, line, store))['policy-revision']}`);
    } catch (e) {
      read.push(`${label}: exit ${e.code} ${e.message.replace(`profile ${id} evidence '${line}' cannot be resolved: `, '').replace(store, '<store>')}`);
    }
    keep?.();
  };
  const edit = (file, change) => () => {
    const was = readFileSync(file, 'utf8');
    writeFileSync(file, change(was));
    return () => writeFileSync(file, was);
  };
  const outcomeAs = (set) => edit(out('ref-t2-3.json'), () => JSON.stringify({ ...t2, ...set }));
  check('the record\'s own Outcome', 'cc-opus-high', REF_T2);
  writeFileSync(out('ref-t2-99.json'), JSON.stringify({ ...t2, ts: '2026-10-18T03:00:00Z' }));
  check('no outcome record (ref-t2 seq 99)', 'cc-opus-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-99.json)');
  check('the record says verification-failed', 'cc-opus-high', 'outcome: ref-fail fix@T2 accepted 2026-10-18 (trace/outcomes/ref-fail-3.json)',
    edit(out('ref-fail-3.json'), (s) => JSON.stringify({ ...JSON.parse(s), outcome: 'accepted' })));
  check('the record is of another profile', 'cc-haiku-high', 'outcome: ref-t2 fix@T2 accepted 2026-10-18 (trace/outcomes/ref-t2-3.json)', outcomeAs({ 'owner-profile': 'cc-haiku-high' }));
  check('another Brief fingerprint', 'cc-opus-high', REF_T2, outcomeAs({ 'original-brief-fingerprint': 'f'.repeat(64) }));
  check('a ts that is not a time', 'cc-opus-high', REF_T2, outcomeAs({ ts: 'yesterday' }));
  check('a ts of another day', 'cc-opus-high', REF_T2, outcomeAs({ ts: '2026-10-19T01:00:00Z' }));
  const ledger = join(store, 'trace', 'ledger.jsonl');
  check('the record answers no dispatch', 'cc-opus-high', REF_T2, edit(ledger, (s) => s.split('\n').map((l) => {
    if (!l) return l;
    const r = JSON.parse(l);
    return r['task-id'] === 'ref-t2' && r.kind === 'outcome' ? JSON.stringify({ ...r, 'dispatch-seq': 1 }) : l;
  }).join('\n')));
  // a decision file removed from the store: the task has no category
  const decision = join(store, 'trace', 'decisions', 'ref-t2-1.json');
  check('no decision file', 'cc-opus-high', REF_T2, () => {
    const was = readFileSync(decision);
    rmSync(decision);
    return () => writeFileSync(decision, was);
  });
  const LEDGER = '<store>/trace/ledger.jsonl';
  assert.deepEqual(read, [
    "the record's own Outcome: loads host-policy-5",
    `no outcome record (ref-t2 seq 99): exit 2 invalid policy: trace/outcomes/ref-t2-99.json has no outcome record ref-t2 seq 99 in ${LEDGER}: a reference names an Outcome the host recorded`,
    'the record says verification-failed: exit 2 invalid policy: trace/outcomes/ref-fail-3.json records outcome accepted, but its outcome record ref-fail seq 3 records verification-failed',
    'the record is of another profile: exit 2 invalid policy: trace/outcomes/ref-t2-3.json is an outcome of cc-haiku-high, but its outcome record ref-t2 seq 3 is of cc-opus-high',
    'another Brief fingerprint: exit 2 invalid policy: trace/outcomes/ref-t2-3.json names another original-brief-fingerprint than its outcome record ref-t2 seq 3 records',
    'a ts that is not a time: exit 2 invalid policy: trace/outcomes/ref-t2-3.json has a ts that is not ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond',
    'a ts of another day: exit 2 invalid policy: trace/outcomes/ref-t2-3.json was recorded 2026-10-19T01:00:00Z, not on 2026-10-18',
    `the record answers no dispatch: exit 2 invalid policy: trace/outcomes/ref-t2-3.json's outcome record ref-t2 seq 3 answers dispatch seq 1, which is not a dispatch of cc-opus-high in ${LEDGER}`,
    'no decision file: exit 2 invalid policy: no decision file for ref-t2 in <store>/trace/decisions'
  ]);
});
