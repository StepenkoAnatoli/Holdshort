#!/usr/bin/env node
// Holdshort host adapter for the MoonAliza build process.
//
// Holdshort (StepenkoAnatoli/Holdshort @ fbe7bca, skill 3.0.0) is advisory and stateless; this
// adapter is the host side: it collects the inputs from host-policy.json and the request, walks the
// five ordered gates for every candidate (references/gates.md, tests/smart_router_decisions.py
// run_gates/choose_route), prints the Required output format block plus the Brief (spec-v2 §10.1),
// and keeps the append-only Outcome Ledger (spec-v2 §10.5). It never dispatches anything itself.
//
// CLI:  decide <request.json> | dispatch <task-id> <profile-id> --project-stop <json> | outcome <outcome.json>
//       | status <task-id> | rate | usage [<reading.json>]
//       options: --trace <dir> --policy <file> --now <iso> --deviation <reason>
// Exit: 0 done (any decided route, blocked included), 2 invalid input, 3 refused, 4 ledger integrity.
import { createHash } from 'node:crypto';
import { appendFileSync, closeSync, constants, existsSync, fstatSync, ftruncateSync, lstatSync, mkdirSync, openSync, readFileSync, readSync, readdirSync, realpathSync, renameSync, rmdirSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
export const DEFAULT_POLICY = join(HERE, 'host-policy.json');
export const DEFAULT_TRACE = join(HERE, 'trace');
export const CASH_UNCERTAINTY = 'cash: estimate only, no host accounting (subscription); not a strict cap';
export const ADVISORY_TEXT = 'recommendation only — no dispatch performed or claimed';
export const ADVISORY = `Advisory: ${ADVISORY_TEXT}`;
export const PROVIDER = 'anthropic';
export const USAGE_OFF = 'usage windows: not configured';

const ISOLATION = ['none', 'directory', 'worktree+branch', 'ephemeral-container'];
const HUMAN_GATES = ['none', 'review-before-dispatch', 'review-before-merge', 'approval-required'];
const OUTCOMES = ['accepted', 'verification-failed', 'partial', 'cost-overrun', 'cancelled', 'blocked', 'escalated'];
const KINDS = ['decision', 'dispatch', 'outcome', 'spend', 'escalation'];
const TASK_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const FINGERPRINT = /^[0-9a-f]{64}$/;
// an identity tuple: six fields, none holding a comma or a parenthesis or starting or ending with white space (GPT review
// of #193, round 46: R46-5). An untrimmed field was a tuple whose id tupleId read trimmed, "( cc-opus-high, ...)" as
// cc-opus-high, and whose same-profile key (sameKey) was another than the profile's own
const TUPLE_FIELD = '[^,()\\s](?:[^,()]*[^,()\\s])?';
const TUPLE = new RegExp(`^\\(${TUPLE_FIELD}(?:, ${TUPLE_FIELD}){5}\\)$`);
const EXPIRY_WARN_DAYS = 14;
// a calibration grade in a profile's evidence: 'calibration-<run>: <category>[@T<k>] PASS|PARTIAL|FAIL (n=<count>)'.
// PARTIAL (host-policy-3) is calibration-2's third review grade: one of the two ground-truth findings, no false blocking
// one. The tier (difficulty tiers, proposal 2.6) is optional: a tierless entry reads @T1
const CALIBRATION_ENTRY = /^calibration-([1-9]\d*): ([^\s@]+)(?:@(T[1-3]))? (PASS|PARTIAL|FAIL) \(n=([1-9]\d*)\)$/;
// difficulty tiers (Holdshort docs/proposals/difficulty-tiers.md, the lead's decisions D1-D9 in briefs/policy5-builder.md).
// A policy turns them on with "difficulty-tiers": "enforced" (D1); absent, the policy is untiered and behaves as before
export const TIERS = ['T1', 'T2', 'T3'];
export const TIERS_ENFORCED = 'enforced';
export const TIERS_OFF = 'difficulty tiers: not enforced by this policy';
const tierRank = (t) => TIERS.indexOf(t) + 1;
const tiersEnforced = (policy) => policy['difficulty-tiers'] === TIERS_ENFORCED;
// a qualified-for entry is '<category>' or '<category>@T1|T2|T3' (D2)
const QUALIFICATION = /^([^\s@]+)(?:@(T[1-3]))?$/;
// calibration-first evidence (Holdshort docs/proposals/calibration-first-onboarding.md Item 1, the lead's decisions
// E1-E7 in briefs/policy6-builder.md). E1: the typed production reference, 'outcome: <task-id> <category>[@T<k>] accepted
// <YYYY-MM-DD> (<path>)', optionally followed by '; <note>'. <path> is the outcome file the host writes
// (trace/outcomes/<task>-<seq>.json), relative to the policy file's directory; its form is checked from the policy alone,
// then it is resolved against the store it names (resolveReference)
const OUTCOME_REFERENCE = /^outcome: (\S+) ([^\s@]+)(?:@(T([1-9])))? accepted (\S+) \(([^()]+)\)(?:; (.+))?$/;
const REFERENCE_FORM = "'outcome: <task-id> <category>[@T<k>] accepted <YYYY-MM-DD> (<path>)'";
// E2: a policy adopts the supported-entry rule with the top-level key "evidence": "typed" (the shape of "difficulty-tiers");
// absent, free-text evidence is accepted as before
export const EVIDENCE_TYPED = 'typed';
function parseQualification(entry) {
  const m = QUALIFICATION.exec(entry);
  return m ? { category: m[1], tier: m[2] ?? null } : null;
}
// the tier at which a profile holds a category: 1-3, or 0 when it holds nothing of it. A bare entry reads @T1 (proposal
// 2.2); under an untiered policy only "holds it or not" is read (D1: the form is checked, the tier ignored)
function heldTier(pr, category) {
  for (const e of pr['qualified-for']) {
    const q = parseQualification(e);
    if (q && q.category === category) return q.tier ? tierRank(q.tier) : 1;
  }
  return 0;
}

export class RouterError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

const invalid = (m) => new RouterError(2, m);
const refused = (m) => new RouterError(3, m);

// ---------------------------------------------------------------------------------------------
// small helpers
// ---------------------------------------------------------------------------------------------
function sortKeys(v) {
  if (Array.isArray(v)) return v.map(sortKeys);
  if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])]));
  return v;
}
export function canonicalJson(v) { return JSON.stringify(sortKeys(v)); }
// how deeply a JSON value may nest objects and arrays. The walks over a value (sortKeys, secretFindings, redactDeep,
// JSON.stringify) recurse, and each overflows the stack at its own depth, which also differs with the value's shape and
// the Node: a request or a policy that passed Gate 1's walk overflowed sortKeys (GPT review of #193, round 38: R38-1;
// before, an unexpected error, exit 1). So a fixed bound is checked, by a walk that does not recurse, before anything
// else reads the value: MAX_JSON_DEPTH for what the lead gives route.mjs (a request, an Outcome, a usage reading, a
// policy, the project-stop state), and MAX_TRACE_JSON_DEPTH for a file or line a command reads from a trace (a ledger or
// usage.jsonl line, a decision file, an Outcome a typed reference names, a calibration run's observations.json), which
// holds such a value a level or two down; route.lock's three fields are read without a walk. The deepest JSON committed
// in this repository nests 7 deep
export const MAX_JSON_DEPTH = 64;
export const MAX_TRACE_JSON_DEPTH = 2 * MAX_JSON_DEPTH;
// whether a JSON value nests objects and arrays more than `limit` deep: a scalar is 0 deep, [] and {} 1, [[]] 2. An object
// is walked again only where it is met deeper than before: one that a value built in code holds in many places (JSON text
// holds none) was walked once per path to it, 2^40 times for 40 levels of two keys that hold one object, which a reading
// given to computeDecision now meets (R53-F1); now at most `limit` times, and one that holds itself nests without end. A
// list is walked up to its first hole: every input's hole check runs before this walk and refuses one, and for...of read
// each index up to the list's nominal length, 2^32 - 1 of them for new Array(2 ** 32 - 1) (GPT review of #193, round
// 53: R53-F2)
export function nestsDeeper(value, limit) {
  return deeperThan(value, limit, new Map());
}
// nestsDeeper with its memo given, the depth at which each object was walked: values walked with one memo share it, so an
// object they hold in common is walked once for each depth it is met at across them. A memo for each of the usage
// readings walked a reading that k indices hold k times, 1.8 s for 40 (fourteenth break test of #193: H4)
function deeperThan(value, limit, deepest) {
  const stack = [[value, 0]];
  while (stack.length) {
    const [v, above] = stack.pop();
    if (v === null || typeof v !== 'object') continue;
    if (above + 1 > limit) return true;
    if (deepest.has(v) && deepest.get(v) >= above) continue;
    deepest.set(v, above);
    for (const x of Array.isArray(v) ? entriesBeforeHole(v) : Object.values(v)) if (x !== null && typeof x === 'object') stack.push([x, above + 1]);
  }
  return false;
}
function entriesBeforeHole(list) {
  const entries = [];
  for (let i = 0; i < list.length && Object.hasOwn(list, i); i += 1) entries.push(list[i]);
  return entries;
}
const nestedMore = (limit) => `nests objects and arrays more than ${limit} deep`;
// nestsDeeper for a request, whose previousResult is an Outcome with a bound of its own: it is counted from its own top,
// not from the request's. Counted from the request's, an Outcome that outcome stored, 64 deep, made the task's next
// request 65 deep, and decide refused it (twenty-first break test of #193: H8)
function requestDeeper(r, limit) {
  if (r === null || typeof r !== 'object' || !Object.hasOwn(r, 'previousResult')) return nestsDeeper(r, limit);
  const { previousResult, ...rest } = r;
  return nestsDeeper(rest, limit) || nestsDeeper(previousResult, limit);
}
// what the lead gives route.mjs is refused first, named, as invalid input (exit 2): a list with a hole, then its depth,
// before any other walk. The hole check stops at a list's first missing index, where the depth walk and the credential
// scan read up to its nominal length: the credential scan alone walked new Array(2 ** 32 - 1) for more than a minute
// before the policy's hole was named (GPT review of #193, round 53: R53-F2). `invalidAs` begins the hole's reason, as
// the input's own checks begin theirs
function checkInputDepth(value, what, invalidAs, deeper = nestsDeeper) {
  const hole = holeIn(value);
  if (hole !== null) throw invalid(`${invalidAs}${holeText(hole)}`);
  if (deeper(value, MAX_JSON_DEPTH)) throw invalid(`${what} ${nestedMore(MAX_JSON_DEPTH)}, so nothing is read from it or written`);
}
// the first hole in a value, an index of a list with no entry, as its path ('profiles[1]', 'readings[0]'), else null.
// JSON has no holes, so nothing route.mjs parses holds one, but a list built in code can (new Array(1), [, x], delete
// a[0]): forEach, every, some, filter and map pass a hole over, and for...of and find read it as undefined, so a check
// passed a list that its use then read otherwise (GPT review of #193, round 52: R52-F1: computeDecision's check of the
// readings new Array(1) passed, and latestReading threw a TypeError). The first in the value's order; walked without
// recursion and each object once, so neither depth nor a cycle stops the walk. A credential-shaped key is named '<key>',
// and a path that is credential-shaped once joined is redacted, as secretFindings names a path
const HOLE = Symbol('hole');
export function holeIn(value, root = '') {
  const seen = new WeakSet();
  const stack = [[value, null]];
  const pathOf = (node) => {
    const parts = [];
    for (let n = node; n; n = n.up) parts.push(typeof n.at === 'number' ? `[${n.at}]` : `.${secretClassesOf(n.at).length ? '<key>' : n.at}`);
    return redactText(`${root}${parts.reverse().join('')}`.replace(/^\./, ''));
  };
  while (stack.length) {
    const [v, node] = stack.pop();
    if (v === HOLE) return pathOf(node);
    if (v === null || typeof v !== 'object' || seen.has(v)) continue;
    seen.add(v);
    if (Array.isArray(v)) {
      let end = 0;
      while (end < v.length && Object.hasOwn(v, end)) end += 1;
      if (end < v.length) stack.push([HOLE, { up: node, at: end }]);
      for (let i = end - 1; i >= 0; i -= 1) stack.push([v[i], { up: node, at: i }]);
    } else {
      const keys = Object.keys(v);
      for (let i = keys.length - 1; i >= 0; i -= 1) stack.push([v[keys[i]], { up: node, at: keys[i] }]);
    }
  }
  return null;
}
const holeText = (at) => `${at} is a hole, an index of a list with no entry, which JSON cannot hold`;
const sha256 = (s) => createHash('sha256').update(s).digest('hex');
export function briefFingerprint(brief) { return sha256(canonicalJson(brief)); }
const round4 = (x) => Math.round(x * 1e4) / 1e4;
const round6 = (x) => Math.round(x * 1e6) / 1e6;
const usd = (x) => `$${x.toFixed(2)}`;
const isStr = (v) => typeof v === 'string' && v.length > 0;
const isStrArray = (v) => Array.isArray(v) && v.every((x) => typeof x === 'string');
// a count: a safe integer, one a double holds exactly (GPT review of #193, round 44: R44-3). Number.isInteger also admits
// 1e308, and two such actual-tokens summed to Infinity in rate's usage learning, which wrote the total as null
const isInt = (v, min = 0) => Number.isSafeInteger(v) && v >= min;
// the project stop rules' state, from the request at decide and from the lead at dispatch (Gate 1)
const isProjectStop = (ps) => Boolean(ps) && typeof ps === 'object' && !Array.isArray(ps)
  && ['redSuite', 'gateOff', 'researchGateFailing'].every((k) => typeof ps[k] === 'boolean');
const PROJECT_STOP_USAGE = '--project-stop \'{"redSuite":false,"gateOff":false,"researchGateFailing":false}\'';

// the times isoOf writes in the four-digit form isoMs reads back: from year 0000 to 9999 in UTC
const FIRST_ISO_MS = Date.parse('0000-01-01T00:00:00Z');
const LAST_ISO_MS = Date.parse('9999-12-31T23:59:59.999Z');
const ISO_TIME = 'ISO-8601, a time from 0000-01-01T00:00:00Z to 9999-12-31T23:59:59.999Z in UTC, with no nonzero digit past the millisecond';
// a time is read only inside that range (GPT review of #193, round 45: R45-5): an offset moves a four-digit-year time
// past it in UTC ("9999-12-31T23:00:00-02:00" is 10000-01-01T01:00:00Z), where isoOf writes "+010000-..." or
// "-000001-...", which isoMs does not read back, so a deadline decide capped from such a now was refused by its own
// ledger check. Inside the range, every time written from one read is one isoMs reads.
// And its date is a calendar day (GPT review of #193, round 46: R46-1): Date.parse rolls an impossible day over
// ("2026-11-31T12:00:00Z" is 2026-12-01T12:00:00Z), so a time on a day that does not exist was read as another one.
// And no digit past the millisecond is other than 0 (GPT review of #193, round 47: R47-2): Date.parse drops those digits,
// so ".0001Z" and ".0009Z", two instants, were read as one, and "9999-12-31T23:59:59.9999Z", after the last time read,
// passed the range check
function isoMs(v) {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,3}0*)?)?(Z|[+-]\d{2}:\d{2})$/.test(v)) return null;
  const [y, m, d] = [v.slice(0, 4), v.slice(5, 7), v.slice(8, 10)].map(Number);
  const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
  if (m < 1 || m > 12 || d < 1 || d > [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]) return null;
  const ms = Date.parse(v);
  return Number.isNaN(ms) || ms < FIRST_ISO_MS || ms > LAST_ISO_MS ? null : ms;
}
// a calendar day (YYYY-MM-DD, its start in UTC) or a time isoMs reads; null for anything else. A qualification's
// qualified-at and expires are read here: "2026-13-01" was NaN, which no comparison with now finds expired, and an
// impossible day rolled over (GPT review of #193, round 46: R46-1)
function dayMs(v) {
  if (typeof v !== 'string') return null;
  return isoMs(/^\d{4}-\d{2}-\d{2}$/.test(v) ? `${v}T00:00:00Z` : v);
}
const QUALIFICATION_DAY = `a calendar day (YYYY-MM-DD) or ${ISO_TIME}, or null (unqualified)`;
const isoOf = (ms) => new Date(ms).toISOString().replace('.000Z', 'Z');
// the whole milliseconds in a positive number of hours, rounded down, counted exactly from the number as it is written
// (its shortest decimal form, the one a decision prints); Infinity past the range a time is read in. hours * 3600000 is
// rounded to a double first, and a start plus it again, so a cap could fall a millisecond after the policy's deadline
// (GPT review of #193, round 47: R47-1)
function hoursMs(hours) {
  const ms = scaledFloor(hours, 3600000n);
  return ms > BigInt(LAST_ISO_MS - FIRST_ISO_MS) ? Infinity : Number(ms);
}
// a non-negative number as written times a whole unit, rounded down, exactly (a BigInt)
function scaledFloor(x, unit) {
  const [num, den] = ratioOf(x);
  return (num * unit) / den;
}
// a finite number exactly as it is written (its shortest decimal form, the one a policy, a reading and a decision
// print), as a fraction [numerator, denominator] of BigInts with a positive denominator: arithmetic on doubles rounds
// at each step, so a value on a threshold could be read on either side of it (R47-1; GPT review of #193, round 48: R48-3)
function ratioOf(x) {
  const [, sign, int, frac = '', exp = '0'] = /^(-?)(\d+)(?:\.(\d+))?(?:e([+-]\d+))?$/.exec(String(x));
  const n = (sign ? -1n : 1n) * BigInt(int + frac);
  const e = Number(exp) - frac.length;
  return e >= 0 ? [n * 10n ** BigInt(e), 1n] : [n, 10n ** BigInt(-e)];
}
// a / b compared with c / d (positive denominators): negative, zero or positive
const compareRatio = ([a, b], [c, d]) => { const l = a * d; const r = c * b; return l < r ? -1 : l > r ? 1 : 0; };
// a fraction [n, d] (d > 0) rounded, a half up (as Math.round and toPrecision round), to `places` decimals or, with
// `significant`, to that many significant digits, as the double nearest that decimal: a value computed from doubles
// first carries their rounding (0.8000000000000002 - 0.8 is 1.1102230246251565e-16, not 2e-16), so a value shown or
// proposed from an exact one is rounded from it (GPT review of #193, round 49: R49-1). A negative fraction at `places`
// decimals rounds a half toward +infinity, as Math.round does (a negative headroom did, R50-2, until the thirteenth break
// test of #193 rounded it down: F8, ratioFloor); at significant digits, its
// magnitude is rounded, as toPrecision rounds
// a fraction [n, d] whose denominator is a power of ten (as ratioOf's are, and their sums and products), as the decimal
// it is, unrounded: a value shown where its rounded form would not tell it from the value it is compared with
// (GPT review of #193, round 49: R49-4); null for any other denominator
function decimalOf([n, d]) {
  const places = d.toString().length - 1;
  if (d !== 10n ** BigInt(places)) return null;
  const digits = (n < 0n ? -n : n).toString().padStart(places + 1, '0');
  const frac = digits.slice(digits.length - places).replace(/0+$/, '');
  return `${n < 0n ? '-' : ''}${digits.slice(0, digits.length - places)}${frac ? `.${frac}` : ''}`;
}
function ratioRounded([n, d], places, significant = false) {
  if (n === 0n) return 0;
  if (significant && n < 0n) return -ratioRounded([-n, d], places, true);
  const at = (k) => (k >= 0 ? [n * 10n ** BigInt(k), d] : [n, d * 10n ** BigInt(-k)]);
  let k = places;
  if (significant) {
    // n / d * 10^k between 10^(places - 1) and 10^places, from an estimate within a digit or two
    const lo = 10n ** BigInt(places - 1);
    k = places - (n.toString().length - d.toString().length);
    for (let q = at(k)[0] / at(k)[1]; q < lo || q >= lo * 10n; q = at(k)[0] / at(k)[1]) k += q < lo ? 1 : -1;
  }
  const [a, b] = at(k);
  // the floor of (2a + b) / 2b: BigInt division truncates toward zero, which is the floor only for a quotient >= 0
  const q = 2n * a + b;
  const f = q / (2n * b) - (q < 0n && q % (2n * b) !== 0n ? 1n : 0n);
  return Number(`${f}e${-k}`);
}
// a fraction [n, d] (d > 0) rounded down, toward minus infinity, to `places` decimals, as the double nearest that decimal:
// a value shown as what a limit admits is never more than it (thirteenth break test of #193: F8)
function ratioFloor([n, d], places) {
  const a = n * 10n ** BigInt(places);
  // BigInt division truncates toward zero, which is the floor only for a quotient >= 0
  const f = a / d - (a < 0n && a % d !== 0n ? 1n : 0n);
  return Number(`${f}e${-places}`);
}
// a cash bound written into a Brief or a speculative set's shared budget (a speculative decision's all-in-bound-usd): the
// exact bound [n, d] (n >= 0, d > 0) rounded up to the four decimals those carry, never to the nearest, so a positive
// bound is never handed on as less, $0 included. A candidate's bounds, and a direct or delegate decision's
// all-in-bound-usd, stay shown to the nearest $0.0001 (GPT review of #193, round 47: R47-6). Rounded up from the exact
// sum of its parts, not from their double sum, whose error was rounded up with it: $0.64 + $1.00 summed to
// 1.6400000000000001 and a Brief of $1.6401 beside a bound of 1.64 (thirteenth break test of #193: F11). The double nearest
// that decimal, or, where doubles are spaced wider than its last place (above about $9e11) and that one is below the
// bound, the next double up, so the cash is never less than the bound
function cashCeil([n, d], places = 4) {
  const a = n * 10n ** BigInt(places);
  const x = Number(`${a / d + (a % d !== 0n ? 1n : 0n)}e${-places}`);
  if (!Number.isFinite(x) || compareRatio(ratioOf(x), [n, d]) >= 0) return x;
  const v = new DataView(new ArrayBuffer(8));
  v.setFloat64(0, x);
  v.setBigUint64(0, v.getBigUint64(0) + 1n);
  return v.getFloat64(0);
}
// a part of a cash bound exactly, as a fraction: a count of tokens at a price per million tokens, the price as written
// (F11)
const tokensAt = (tokens, rate) => { const [rn, rd] = ratioOf(rate); return [BigInt(tokens) * rn, rd * 1000000n]; };
const addRatio = ([a, b], [c, d]) => [a * d + c * b, b * d];
function slug(s) {
  return String(s).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60) || 'unit';
}
// the Brief's branch hint for a unit
const branchHint = (unit) => `build/${slug(unit)}`;
// the parser's message without the text it quotes near a syntax error. That text may hold a credential, and the part
// of one it shows (about ten characters either side) matches no pattern, so it could not be redacted; it is not shown
// at all (break test of #193: H6, H7, H11)
function jsonError(e) {
  const kept = String(e.message).replace(/'"'/g, 'a double quote').split('"')[0].replace(/[,\s]*(\.\.\.)?$/, '');
  return `${kept || 'a syntax error'} (the text near it is not shown)`;
}
// a file named on the command line or in the policy: a message names it redacted, with the error's code, never Node's
// message, which repeats the path (GPT review of #193, round 3). A request, Outcome or usage reading is read before the
// command takes the trace's lock, as given (a pipe, as from <(...), is read whole)
function readJsonFile(path, what) {
  return readJsonBytes(path, what).json;
}
// as readJsonFile, with the bytes the JSON was read from. regular: the file is read while the lock is held (the policy),
// so as the stores are (readRegular): only a regular file, without blocking, as far as the size it had when opened; a
// FIFO put at its path is refused rather than wait for a writer while the trace stays locked (GPT review of #193, round
// 17, the class of R17-1)
function readJsonBytes(path, what, regular = false) {
  let bytes;
  try { bytes = regular ? readRegular(path).bytes : readFileSync(path); } catch (e) { throw invalid(`cannot read ${what} ${redactText(String(path))} (${e.code ?? 'unreadable'})`); }
  try { return { json: JSON.parse(bytes.toString('utf8')), bytes }; } catch (e) { throw invalid(`${what} ${redactText(String(path))} is not JSON: ${jsonError(e)}`); }
}

// ---------------------------------------------------------------------------------------------
// credential-shaped values (Gate 1)
// ---------------------------------------------------------------------------------------------
// tools/check_secrets.py's PATTERNS, held as their Python sources (this adapter is Node built-ins only) and translated so
// that the JavaScript pattern matches every string Python's re matches, under any Python's Unicode version (GPT review of
// #193): never less than check_secrets.py, a little more where Pythons could differ. A test checks every piece of every
// pattern over all code points against the python3 at hand, and the matches on a corpus
// - \s: JavaScript's \s with what Python's adds (U+001C-U+001F and U+0085, the Unicode B and S separators) and every code
//   point this runtime has unassigned (a Python on a later Unicode could call one whitespace)
// - (?i): the i flag with Python's two extra case partners of i (U+0130 and U+0131), in literals and in classes
// - \b: Python's word characters (letters, numbers, '_') differ between Unicode versions, and any of them may be the
//   Python at hand, so a position is a boundary when it is one for some set between the sure word characters (ASCII's)
//   and the possible ones (those plus every non-ASCII code point): only more boundaries, so only more matches
// - (?: (?= (?! (?<= (?<! and \xHH mean the same in both; a negated class is exact only without \s and (?i), so it is
//   refused there, and a negative lookaround holds one exact class: anything wider inside it would match less
// - anything else that is not a literal, a class, a group, an alternation or a quantifier is refused at load, rather
//   than read with JavaScript's meaning (., ^, $, other escapes, other (? groups)
export const PY_WORD = Object.freeze({ sure: '[A-Za-z0-9_]', maybe: '[A-Za-z0-9_\\P{ASCII}]' });
const PY_SPACE_ITEMS = '\\s\\x1c-\\x1f\\x85\\p{Cn}';
const PY_BOUNDARY = `(?:(?<=${PY_WORD.maybe})(?!${PY_WORD.sure})|(?<!${PY_WORD.sure})(?=${PY_WORD.maybe}))`;
const PY_I = '\\u0130\\u0131';
export function pythonRegex(source) {
  const fold = source.startsWith('(?i)');
  const src = fold ? source.slice(4) : source;
  const refuse = (why) => { throw new Error(`credential pattern ${JSON.stringify(source)}: ${why} is not translated`); };
  let out = '';
  let cls = null;   // the raw text of the class being read, or null outside one
  let negated = false;   // the class being read is negated
  let negativeAround = false;   // inside (?<! or (?!, which holds one class
  for (let k = 0; k < src.length; k += 1) {
    const ch = src[k];
    if (ch === '\\') {
      const e = src[k + 1];
      k += 1;
      if (e === undefined) refuse('a trailing backslash');
      let piece;
      if (e === 's') {
        if (negated || negativeAround) refuse(`\\s in a negated class or a negative lookaround`);
        piece = cls === null ? `[${PY_SPACE_ITEMS}]` : PY_SPACE_ITEMS;
      } else if (e === 'b' && cls === null) piece = PY_BOUNDARY;
      else if (e === 'x' && /^[0-9A-Fa-f]{2}$/.test(src.slice(k + 1, k + 3))) { piece = `\\x${src.slice(k + 1, k + 3)}`; k += 2; }
      else if (/[A-Za-z0-9]/.test(e)) refuse(`\\${e}`);
      else if ('^$\\.*+?()[]{}|/'.includes(e) || (e === '-' && cls !== null)) piece = `\\${e}`;
      else piece = e;   // \" and the like: the character itself
      if (cls === null) out += piece; else cls += piece;
    } else if (cls !== null) {
      if (ch === ']') {
        out += `[${negated ? '^' : ''}${cls}${fold && /A-Z|a-z|[iI]/.test(cls) ? PY_I : ''}]`;
        cls = null;
        negated = false;
        if (negativeAround) {   // one class, then the lookaround's close
          if (src[k + 1] !== ')') refuse('a negative lookaround that is not one class');
          out += ')';
          k += 1;
          negativeAround = false;
        }
      } else if (ch === '[') refuse('a nested [');
      else cls += ch;
    } else if (ch === '[') {
      if (src[k + 1] === '^') {
        if (fold) refuse('a negated class under (?i)');
        negated = true;
        k += 1;
      }
      cls = '';
    } else if (negativeAround) refuse('a negative lookaround that is not one class');
    else if ('.^$'.includes(ch)) refuse(ch);
    else if (ch === '(' && src[k + 1] === '?') {
      const group = ['(?<!', '(?<=', '(?:', '(?=', '(?!'].find((g) => src.startsWith(g, k));
      if (!group) refuse('a (? group');
      out += group;
      k += group.length - 1;
      if (group === '(?<!' || group === '(?!') {
        if (fold) refuse('a negative lookaround under (?i)');
        if (src[k + 1] !== '[') refuse('a negative lookaround that is not one class');
        negativeAround = true;
      }
    }
    else if (fold && (ch === 'i' || ch === 'I')) out += `[i${PY_I}]`;
    else out += ch;
  }
  if (cls !== null) refuse('an unterminated class');
  if (negativeAround) refuse('an unterminated negative lookaround');
  return new RegExp(out, fold ? 'iu' : 'u');
}
export const SECRET_PATTERNS = [
  ['anthropic-key', 'sk-ant-[A-Za-z0-9_\\-]{20,}'],
  ['openai-style-key', 'sk-proj-[A-Za-z0-9_\\-]{16,}'],
  ['generic-sk-key', '(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\\-]{24,}(?:\\b|(?=[^\\x00-\\x7f]))'],
  ['key-assignment', '(?i)\\b(api_?key|secret|token|password)\\b[\'"\\s]*[=:]\\s*["\']?[A-Za-z0-9_\\-]{12,}'],
  ['bearer-token', '(?i)authorization[\'\\"]?\\s*[:=]\\s*[\'\\"]?bearer\\s+[A-Za-z0-9_\\-\\.]{16,}'],
  ['github-pat-fine-grained', 'github_pat_[A-Za-z0-9_]{20,}'],
  ['github-pat-classic', 'ghp_[A-Za-z0-9]{36}'],
  ['github-oauth', 'gho_[A-Za-z0-9]{36}'],
  ['github-user-to-server', 'ghu_[A-Za-z0-9]{36}'],
  ['github-server-to-server', 'ghs_[A-Za-z0-9]{36}'],
  ['github-refresh', 'ghr_[A-Za-z0-9]{36}'],
  ['github-app-jwt', 'ghs_[0-9]+_eyJ[A-Za-z0-9_\\-]{20,}'],
  ['xai-key', 'xai-[A-Za-z0-9]{40,}'],
  ['aws-access-key-id', '(?<![A-Z0-9])AKIA[A-Z2-7]{16}(?![A-Za-z0-9])'],
  ['aws-session-key-id', '(?<![A-Z0-9])ASIA[A-Z2-7]{16}(?![A-Za-z0-9])'],
  ['private-key', '-----BEGIN(?: |\\+|%(?:25)*20)(?:[A-Z0-9]+(?: |\\+|%(?:25)*20))*PRIVATE(?: |\\+|%(?:25)*20)KEY(?:(?: |\\+|%(?:25)*20)BLOCK)?-----'],
  ['google-api-key', 'AIza[A-Za-z0-9_\\-]{35}'],
  ['google-auth-key', 'AQ\\.Ab[A-Za-z0-9_\\-]{40,}'],
  ['google-client-key', 'GOCSPX-[A-Za-z0-9_\\-]{28}'],
  ['google-oauth-access', 'ya29\\.(?:[a-z]\\.)?[A-Za-z0-9_\\-]{20,}'],
  ['slack-key', 'xox[a-z]-[A-Za-z0-9\\-]{10,}'],
  ['slack-app-key', 'xapp-[0-9]-[A-Za-z0-9\\-]{20,}'],
  ['slack-webhook', 'hooks\\.slack\\.com/(?:services|workflows|triggers)/[A-Za-z0-9/]{20,}'],
  ['gitlab-pat', 'glpat-[A-Za-z0-9_\\-]{20,}'],
  ['npm-key', 'npm_(?=[a-z0-9]*[A-Z])[A-Za-z0-9]{36}'],
  ['huggingface-key', 'hf_(?=[a-z0-9]*[A-Z])[A-Za-z0-9]{30,}'],
  ['pypi-key', 'pypi-[A-Za-z0-9_\\-]{50,}'],
  ['groq-key', 'gsk_[A-Za-z0-9]{40,}'],
  ['stripe-key', 'sk_live_[A-Za-z0-9]{20,}'],
  ['stripe-restricted-key', 'rk_live_[A-Za-z0-9]{20,}'],
  ['sendgrid-key', 'SG\\.[A-Za-z0-9_\\-]{22}\\.[A-Za-z0-9_\\-]{43}'],
  ['azure-client-secret', '[A-Za-z0-9_~.\\-]{3}[0-9]Q~[A-Za-z0-9_~.\\-]{31,}'],
  ['telegram-bot-key', '(?<![0-9])[0-9]{8,12}:AA[A-Za-z0-9_\\-]{33}'],
  ['aws-secret-key', '(?i)secret[_\\-. ]?(?:access[_\\-. ]?)?key(?:[_\\-]?[0-9]{1,3})?(?:[\'"\\s]*:\\s*[a-z][a-z0-9_.\\[\\]| ]{0,40}=)?[\\\\\'"\\]\\s=:,>|\\-]+(?:[bru]{1,2}\\\\*[\'"]+)?[A-Za-z0-9/+]{40,}'],
  ['named-secret', '(?i)(?:(?:[a-z0-9_\\-]?(?:secret|token|password)|api[_\\-]?keys?|secret[_\\-]?key)(?:[_\\-]?[0-9]{1,3})?[\\\\\'"\\]\\s]*(?:=>|:=|:\\s*[a-z][a-z0-9_.\\[\\]| ]{0,40}=|[=:>]|[\'"],)|--(?:[a-z0-9]{1,20}-){0,4}(?:secret|token|password|api-?key)\\s)\\s*(?:[bru]{1,2}(?=\\\\*[\'"]))?[\\\\\'"]*(?=[a-z_\\-+]*[0-9])(?=[a-z0-9_\\-+]*[a-z0-9]{16})[a-z0-9_\\-+]{20,}'],
  ['named-secret-mixed', '(?:(?:[A-Za-z0-9_\\-]?(?:[Ss]ecret|SECRET|[Tt]oken|TOKEN|[Pp]assword|PASSWORD)|(?:[Aa]pi|API)[_\\-]?(?:[Kk]eys?|KEYS?)|(?:[Ss]ecret|SECRET)[_\\-]?(?:[Kk]ey|KEY))(?:[_\\-]?[0-9]{1,3})?[\\\\\'"\\]\\s]*(?:=>|:=|:\\s*[A-Za-z][A-Za-z0-9_.\\[\\]| ]{0,40}=|[=:>]|[\'"],)|--(?:[a-z0-9]{1,20}-){0,4}(?:secret|token|password|api-?key)\\s)\\s*(?:[BbRrUu]{1,2}(?=\\\\*[\'"]))?[\\\\\'"]*(?=[A-Z0-9_\\-+]*[a-z])(?=[a-z0-9_\\-+]*[A-Z])(?=(?:[A-Za-z_\\-+]*[0-9]){2})[A-Za-z0-9_\\-+]{20,}']
].map(([name, python]) => Object.freeze({ name, python, re: pythonRegex(python) }));

// the pattern names that match a string, in pattern order
export const secretClassesOf = (s) => SECRET_PATTERNS.filter((p) => p.re.test(s)).map((p) => p.name);

// the pattern names that match a key and its scalar value as the one line JSON.stringify(_, null, n) writes them on,
// `"key": value`: check_secrets.py reads each line, and its key-assignment and bearer-token patterns span the two
// (break test of #193: H1). An object or array value starts its own lines, so it has none
const isScalar = (x) => x === null || ['string', 'number', 'boolean'].includes(typeof x);
const pairClassesOf = (k, x) => (isScalar(x) ? secretClassesOf(`${JSON.stringify(k)}: ${JSON.stringify(x)}`) : []);

// every credential-shaped string in a JSON value, keys included, and every key with a scalar value whose line is
// credential-shaped when neither is: [{ path, classes }], each object in its key order (integer-like keys first). A key
// is named '<key>' in a path when it matches itself, and a path that matches once its keys are joined is redacted, so a
// path never carries a credential. The walk recurses: every value a command gives it has had its depth checked first
// (checkInputDepth, or MAX_TRACE_JSON_DEPTH for what a trace holds), so it is at most 128 deep and cannot overflow the
// stack (GPT review of #193, round 38: R38-1 and R38-2; the tenth break test's H3 caught the walk's overflow instead,
// for this walk only, and named an input only where its caller passed one)
export function secretFindings(value) {
  const found = [];
  const add = (path, classes) => found.push({ path: redactText(path), classes });
  const walk = (v, path) => {
    if (typeof v === 'string') {
      const classes = secretClassesOf(v);
      if (classes.length) add(path, classes);
    } else if (Array.isArray(v)) {
      v.forEach((x, i) => walk(x, `${path}[${i}]`));
    } else if (v && typeof v === 'object') {
      for (const [k, x] of Object.entries(v)) {
        const classes = secretClassesOf(k);
        const at = classes.length ? '<key>' : k;
        const child = path ? `${path}.${at}` : at;
        if (classes.length) add(child, classes);
        else if (!(typeof x === 'string' && secretClassesOf(x).length) && pairClassesOf(k, x).length) add(child, pairClassesOf(k, x));
        walk(x, child);
      }
    }
  };
  walk(value, '');
  return found;
}

// a string with every credential-shaped span replaced by '[redacted: <class>]'; a string that still matches after that
// (a span only a later pattern's replacement exposes) is replaced whole. A pattern stops short of its credential's end,
// so more goes with it: from a private key's header, or a value in quotes, all that follows; a value without quotes, to
// white space or a quote; a key told by its prefix, to the end of its run (a "/" ends it: a path's next name)
const ASSIGNED_CLASSES = ['key-assignment', 'bearer-token', 'aws-secret-key', 'named-secret', 'named-secret-mixed'];
// the private key first: a value that stands right before its header would take the header with it
const isKey = (p) => p.name === 'private-key';
const REDACTIONS = [...SECRET_PATTERNS.filter(isKey), ...SECRET_PATTERNS.filter((p) => !isKey(p))].map((p) => [p.name, new RegExp(`${p.re.source}${isKey(p) ? '[^]*'
  : ASSIGNED_CLASSES.includes(p.name) ? '(?:(?<=["\'][A-Za-z0-9_.+\\/\\-]+)[^]*|[^\\s"\'`]*)'
    : '[A-Za-z0-9_\\-]*(?:[.+~%][A-Za-z0-9_\\-]+)*=*'}`, `${p.re.flags}g`)]);
export function redactText(s) {
  let out = s;
  for (const [name, re] of REDACTIONS) out = out.replace(re, `[redacted: ${name}]`);
  return secretClassesOf(out).length ? '[redacted]' : out;
}
// a JSON value with every finding of secretFindings redacted: a scalar whose line with its key is credential-shaped is
// replaced whole, and a redacted key takes the first of '<text>', '<text> #2', ... that no other key holds, so two keys
// that redact alike both stay and no entry is lost (break test of #193: H14)
// where a value held a credential already, its key's name alone decides: PROBE is a value that every such name makes one
const PROBE = 'A1b2C3d4E5F6g7H8i9J0';
const namedClassesOf = (k, x) => (isScalar(x) ? SECRET_PATTERNS.filter((p) => ASSIGNED_CLASSES.includes(p.name)
  && (p.re.exec(`${JSON.stringify(k)}: ${JSON.stringify(x)}`)?.index ?? Infinity) < JSON.stringify(k).length).map((p) => p.name) : []);
function redactDeep(v) {
  if (typeof v === 'string') return redactText(v);
  if (Array.isArray(v)) return v.map(redactDeep);
  if (v && typeof v === 'object') {
    const entries = Object.entries(v);
    const taken = new Set(entries.map(([k]) => k).filter((k) => !secretClassesOf(k).length));
    return Object.fromEntries(entries.map(([k, x]) => {
      let key = k;
      if (secretClassesOf(k).length) {
        const text = redactText(k);
        key = text;
        for (let n = 2; taken.has(key); n += 1) key = `${text} #${n}`;
        taken.add(key);
      }
      const value = redactDeep(x);
      // the value its key names is judged as it was given: what was redacted in it may be that value's start
      const pair = typeof value === 'string' && /^\[redacted[^\]]*\]$/.test(value) ? [] : [...new Set([...namedClassesOf(key, x), ...(typeof x === 'string' && value !== x ? namedClassesOf(key, PROBE) : []), ...pairClassesOf(key, value)])];
      return [key, pair.length ? `[redacted: ${pair.join(', ')}]` : value];
    }));
  }
  return v;
}

// findings as a reason names them: the classes and where, never the value
const findingsText = (found) => found.map((f) => `${f.classes.join(', ')} at ${f.path}`).join('; ');

// Gate 1's findings for a request: secretFindings, and the Brief's branch hint, which is built from the unit and can be
// credential-shaped when the unit is not (lower-cased, each run of other characters a '-': break test of #193: H4)
export function requestSecretFindings(req) {
  const found = secretFindings(req);
  if (isStr(req?.unit) && !secretClassesOf(req.unit).length) {
    const classes = secretClassesOf(branchHint(req.unit));
    if (classes.length) found.push({ path: "unit, as the Brief's branch hint", classes });
  }
  return found;
}

// a task id is printed and names files with its sequence number after it (<id>-<seq>.json, the outcome references):
// the pattern names that match it alone or with any sequence number after it. The longest run a pattern needs is 24, so
// '-' and 24 digits stand for every sequence number (break test of #193: H5)
const taskIdClassesOf = (id) => [...new Set([...secretClassesOf(id), ...secretClassesOf(`${id}-${'0'.repeat(24)}`)])];
// a task id given on the command line or in an Outcome, checked before it is printed or names a file (H11)
function checkTaskId(taskId) {
  if (!isStr(taskId) || !TASK_ID.test(taskId)) throw invalid(`invalid task id ${redactText(String(taskId))}`);
  const classes = taskIdClassesOf(taskId);
  if (classes.length) throw invalid(`invalid task id (shaped like a credential: ${classes.join(', ')})`);
}

// ---------------------------------------------------------------------------------------------
// policy
// ---------------------------------------------------------------------------------------------
// the directory a policy file's typed references resolve against (E1): the file's own directory, except that a
// fixture copy under <root>/trace/policies/ (where every revision's goldens are pinned) resolves against <root>, the
// directory holding that trace; the two directory names are the rule, so <root>/policies/ resolves against itself
export function policyRoot(path) {
  const dir = dirname(resolve(path));
  return basename(dir) === 'policies' && basename(dirname(dir)) === 'trace' ? dirname(dirname(dir)) : dir;
}

// Gate 3's text rule (a verification name read as text in a check's command or expect) is kept only for an archived
// revision, host-policy-1..9, loaded under <root>/trace/policies/ with the content it was frozen with, so the decisions
// recorded under it are reproduced as they were made. The content is its identity, not the folder or the label (GPT
// review of #193: a policy placed there with an archived label would otherwise switch structural Gate 3 off): the
// sha256 of its canonical JSON must be its frozen copy's, or that copy's with the usage-windows block removed (the
// feature-off form the tests read). Two revisions decided before their frozen copy was made, with other content: that
// content is the third digest of revisions 2 and 3. Its bytes were recovered from this repository's history (the
// hosts/claude-code/host-policy.json of fc718b7b and of ed782631) and stand in trace/policies/ under the sha256 the
// decisions name (docs/evidence/README.md, 'Policies of the first decisions'). Every other policy is read structurally
// (gate3). A test pins these digests to the files of trace/policies/
export const ARCHIVED_REVISION = /^host-policy-[1-9]$/;
export const ARCHIVED_CONTENT_SHA256 = Object.freeze({
  'host-policy-1': ['851c04f96cd2c78a95306e2a2bf5fe500ab54189f6e5f4b79b61adc3e177993e', '2396b9171fbeba832691a982bac9862ae5306e2aba56aa7e61f0c46468613362'],
  'host-policy-2': ['49ba688f29cc3c236b73bfae0a3528a723089f3416f6f20dfcfd5baed3557057', 'd521a4dd6dd689a725fc829c186ecf10344df33b8f6474b5994cdc1825bd7b34',
    'c7997cd6f5734738869bccffaeeb3c8ec250b6ff837485ebe8e709c505a3b3b4'],
  'host-policy-3': ['ac98e2efeb9231e19a01b0f754ad54d0ea5a20abea18a63b640287677352af48', 'b86e18ae3d505d18c14aadc999bccca87e9d162f43952496860d541fcada3e48',
    '1a571e16f422d5b5e36b5cc379248b4b2cf8464bfa94f005405ffcfa20d57ca3'],
  'host-policy-4': ['43b07e6dbec99d52135c93e314b1051fab5436c1733fc1791b1269a6532f7d69', '1ca92be011395796174dfb55643effafa4a5b4255cec763436bbfb7939a2c312'],
  'host-policy-5': ['254d6768c9ef6c5bcff809a03d3fcffd9dd2387a2708c1532a27b346096445e5', 'df8f2ab99381f415e38c31f92716ea28b9fa0a2048ae90fdfce72052bde23503'],
  'host-policy-6': ['c3f8d567e3117ff275ecc236dc635fb92dfae4d88db49385aed37d863a2fcc52', 'da28f91d22a971bc1b547d96e9624be276c2f69c4d38677290f265a952de7829'],
  'host-policy-7': ['0f9f3ed778fc1132f359b24b23db68f939f666ecfa6e6d2aa8787cd08bface3c', '0612a1012f43d8ea58246dd6add5e12ceb4eed61e57664cfad1ba19d2f6baec4'],
  'host-policy-8': ['9953b19a876aeeecd9830cb48e73ae60c12a9ef7c142c3093938df1f90a74e08', '69369904ae4b9aa786f814a9d10a289f103339c504762ba583e9b0f96a2da216'],
  'host-policy-9': ['4395af836ab63f4337aad7f827cd4037061ecdf5916a44e5eb84a7cb08e9e1b6', '6f75a91d7c30c7615e9b74dc4d4d85d5f211147de2d17fe32ccca0624914892f']
});
const ARCHIVED_TEXT_RULE = new WeakSet();
const archivedContent = (p) => isStr(p['policy-revision']) && ARCHIVED_REVISION.test(p['policy-revision']) && p['verification-contracts'] === undefined && ARCHIVED_CONTENT_SHA256[p['policy-revision']].includes(sha256(canonicalJson(p)));
// whether Gate 3 reads a loaded policy by the archived text rule: loaded from <root>/trace/policies/, and its content
// now is the frozen content. The content is checked at each call, since a caller may edit the loaded object (break
// test of #193: H12)
export const archivedTextRule = (policy) => ARCHIVED_TEXT_RULE.has(policy) && archivedContent(policy);

// a loaded policy's sha256, of the bytes it was parsed from: a decision binds the policy it was made under, not the
// file as a second read finds it (GPT review of #193, round 17, the class of R17-1: the digest was of a second read)
const POLICY_SHA256 = new WeakMap();
// and those bytes, which decide keeps in the trace (keepPolicy)
const POLICY_BYTES = new WeakMap();
// a loaded policy read from its frozen copy under <root>/trace/policies/, which validatePolicy reads by (host-policy-6's
// old key), so computeDecision checks it again as it was loaded (F12)
const POLICY_FROZEN = new WeakSet();
export function loadPolicy(path = DEFAULT_POLICY) {
  // typed production references resolve against the policy file's directory, never against --trace (E1)
  const root = policyRoot(path);
  return loadPolicyAs(path, root, root !== dirname(resolve(path)));
}
// `root` null: its references are not resolved. `frozen`: read as a copy under <root>/trace/policies/ is
function loadPolicyAs(path, root, frozen) {
  const { json: p, bytes } = readJsonBytes(path, 'policy', true);
  checkPolicyObject(p, root, frozen);
  if (frozen && archivedContent(p)) ARCHIVED_TEXT_RULE.add(p);
  if (frozen) POLICY_FROZEN.add(p);
  POLICY_SHA256.set(p, sha256(bytes));
  POLICY_BYTES.set(p, bytes);
  return p;
}

// the checks loadPolicy makes of the object it parsed, and computeDecision of the object it is given, which a caller may
// have changed after loading it, or never loaded (thirteenth break test of #193: F12: deadline-per-task-hours true, given
// to computeDecision, threw "TypeError: object null is not iterable" where loadPolicy refuses it). With no directory
// (baseDir null), a typed reference is checked for its form only: it is resolved against the policy file's directory,
// which only loadPolicy knows
function checkPolicyObject(p, baseDir, frozen) {
  // a list with a hole, which no policy file holds, before any check reads one: isStrArray's every passed a hole over,
  // and the profile loop's for...of read it as undefined (R52-F1: profiles[1] a hole threw "Cannot read properties of
  // undefined (reading 'id')"); and before the depth walk and the credential scan, which read a list to its nominal
  // length (R53-F2)
  checkInputDepth(p, 'the policy', 'invalid policy: ');
  // the policy's values are printed and written as given (a binding, a profile tuple, a reason): a credential-shaped one
  // is refused before anything uses it (GPT review of #193, round 4)
  const found = secretFindings(p);
  if (found.length) throw invalid(`invalid policy: credential-shaped value (${findingsText(found)}); the policy's values are printed and written as given (value not shown)`);
  validatePolicy(p, baseDir, frozen);
}

// the form of a typed production reference (E1), from the policy alone: null when the line is well formed, else the reason
function referenceForm(e, categories) {
  const m = OUTCOME_REFERENCE.exec(e);
  if (!m || (m[3] && !TIERS.includes(m[3])) || !/^\d{4}-\d{2}-\d{2}$/.test(m[5])) return { why: `is not ${REFERENCE_FORM}` };
  const [, task, category, tier, , date, path, note] = m;
  if (!TASK_ID.test(task)) return { why: `is not ${REFERENCE_FORM} (task-id ${task})` };
  if (!Object.hasOwn(categories, category)) return { why: `names unknown category '${category}'` };
  if (Number.isNaN(Date.parse(`${date}T00:00:00Z`)) || new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) !== date) return { why: `date ${date} is not a calendar day` };
  // relative (an absolute path would not travel with the policy and its trace), '/'-separated, and naming the file the
  // host writes for this task: the store is the directory that holds outcomes/, the seq finds the outcome record
  const seq = new RegExp(`(?:^|/)outcomes/${task.replace(/[.]/g, '\\.')}-([1-9]\\d*)\\.json$`).exec(path)?.[1];
  if (/^([A-Za-z]:)?\//.test(path) || path.includes('\\') || !seq) return { why: `path ${path} must be relative to the policy file's directory and name the outcome file outcomes/${task}-<seq>.json` };
  return { ref: { task, category, tier: tier ?? null, date, path, note: note ?? '', seq: Number(seq) } };
}

// whether `path` lies inside the directory `dir`, by its spelling and, when both exist, after symlinks. A reference
// cannot leave the policy file's directory (E1, sr-policy-6 F1): a store never committed with the policy (a temp
// trace) could otherwise back a qualification
function inside(dir, path) {
  const under = (d, p) => {
    const r = relative(d, p);
    return !isAbsolute(r) && r !== '..' && !r.startsWith(`..${sep}`);
  };
  if (!under(resolve(dir), resolve(path))) return false;
  return !(existsSync(dir) && existsSync(path)) || under(realpathSync(dir), realpathSync(path));
}

// one outcome store (a trace directory: ledger.jsonl, decisions/), read once per validation. One that cannot be read
// is named with route.mjs's own message, or with the error's code, not Node's message, which repeats the path (ninth
// break test of #193: H3; a decisions/ that is a file gave the policy's reason Node's "ENOTDIR: not a directory,
// scandir ...")
// with what a reference looks up, found once and not by reading the ledger for each reference
function indexed(records, catMap) {
  const at = (r) => `${r['task-id']}#${r.seq}`;
  return {
    records, catMap, byTask: decisionsByTask(records), dispatches: dispatchIndex(records),
    outcomes: new Map(records.filter((r) => r.kind === 'outcome').map((r) => [at(r), r])),
    latest: new Map(latestOutcomes(records).map((r) => [outcomeKey(r), r]))
  };
}
function storeOf(stores, dir) {
  if (!stores.has(dir)) {
    try {
      const records = readLedger(dir);
      stores.set(dir, indexed(records, categoryMap(dir, records)));
    } catch (e) {
      stores.set(dir, { error: e instanceof RouterError ? e.message : e?.code ?? 'error' });
    }
  }
  return stores.get(dir);
}

// E1: resolve a well-formed reference against the store it names, relative to the policy file's directory: null when it
// resolves, else the reason. The file must lie inside that directory (F1: no '..' out of it, no symlink out of it), be
// the latest outcome record of its dispatch (F2), be an Outcome of that task, owned by the referencing profile, `accepted`,
// recorded on the date (its own ts, else its outcome record's), and the task decided in the reference's category; the
// tier must be the decision's when the decision carries one, and a tier declared on a pre-tier decision must be the
// host's stated reading ('would be T<k> by the table').
// The outcome record the path names must exist, answer a dispatch of the referencing profile, and agree with the file
// (GPT review of #193, round 47: R47-3): an Outcome file written into outcomes/ with no record behind it qualified the
// profile, and one that disagreed with its record (another result, owner or Brief fingerprint) was read as the file says;
// a ts that is not a time was passed over for the record's. Values from the file are not printed: it is not the policy
function resolveReference(ref, pr, baseDir, stores, isProfileId) {
  const file = resolve(baseDir, ref.path);
  // inside() follows the links of a file it found, which can be removed before it does: that is named with the error's
  // code, as a file that cannot be read is (tenth break test of #193: GPT review, round 37: R37-2; before, Node's error,
  // which repeats the path, reached main as an unexpected error, exit 1)
  let within;
  try { within = inside(baseDir, file); } catch (e) { return `${ref.path} cannot be read (${e?.code ?? 'error'})`; }
  if (!within) return `${ref.path} leaves the policy file's directory ${baseDir}: a reference names an outcome file under it`;
  if (!existsSync(file)) return `${ref.path} does not exist (resolved against the policy file's directory ${baseDir})`;
  let bytes;
  try { bytes = readRegular(file).bytes; } catch (e) { return `${ref.path} cannot be read (${e?.code ?? 'error'})`; }
  let o;
  try { o = JSON.parse(bytes.toString('utf8')); } catch { return `${ref.path} is not JSON`; }
  if (nestsDeeper(o, MAX_TRACE_JSON_DEPTH)) return `${ref.path} ${nestedMore(MAX_TRACE_JSON_DEPTH)}`;
  try { validateOutcome(o); } catch (e) { return `${ref.path} is not an Outcome (${e.message})`; }
  if (o['task-id'] !== ref.task) return `${ref.path} is the outcome of ${o['task-id']}, not ${ref.task}`;
  if (o.outcome !== 'accepted') return `${ref.path} records outcome ${o.outcome}, not accepted`;
  // the owner read as outcome and the request check read it (R44-2)
  const owner = ownerIdOf(o['owner-profile'], isProfileId);
  if (owner === null) return `${ref.path} names its owner-profile as ${JSON.stringify(o['owner-profile'])}, which is neither a policy profile id nor an identity tuple`;
  if (owner !== pr.id) return `${ref.path} is an outcome of ${owner}, not ${pr.id}`;
  const dir = dirname(dirname(file));
  const store = storeOf(stores, dir);
  if (store.error) return `the outcome store ${dir} is unreadable (${store.error})`;
  const rec = store.outcomes.get(`${ref.task}#${ref.seq}`);
  const named = `its outcome record ${ref.task} seq ${ref.seq}`;
  if (!rec) return `${ref.path} has no outcome record ${ref.task} seq ${ref.seq} in ${ledgerPath(dir)}: a reference names an Outcome the host recorded`;
  // one outcome per dispatch (spec-v2 §10.5, decision-trace.md §4), the rule rate counts by (latestOutcomes): a later
  // outcome record for the same dispatch supersedes this one, whatever its value (F2)
  const last = store.latest.get(outcomeKey(rec));
  if (last && last !== rec) return `${ref.path} is superseded by outcome record ${ref.task} seq ${last.seq} (${outcomeValue(last) ?? last.detail}) for the same dispatch (seq ${rec['dispatch-seq']})`;
  // the record holds what outcome derived from the file it wrote: its result, its owner's tuple, its fingerprint when it
  // was one, and the dispatch it answers (R47-3)
  if (outcomeValue(rec) !== o.outcome) return `${ref.path} records outcome ${o.outcome}, but ${named} records ${outcomeValue(rec) ?? 'none'}`;
  if (tupleId(rec.profile) !== owner) return `${ref.path} is an outcome of ${owner}, but ${named} is of ${tupleId(rec.profile) ?? 'no profile'}`;
  if ((FINGERPRINT.test(o['original-brief-fingerprint']) ? o['original-brief-fingerprint'] : null) !== rec['brief-fingerprint']) return `${ref.path} names another original-brief-fingerprint than ${named} records`;
  const disp = store.dispatches.get(`${ref.task}#${rec['dispatch-seq']}`);
  if (!disp || tupleId(disp.profile) !== owner) return `${ref.path}'s outcome record ${ref.task} seq ${ref.seq} answers dispatch seq ${rec['dispatch-seq'] ?? 'none'}, which is not a dispatch of ${owner} in ${ledgerPath(dir)}`;
  // an Outcome answers a unit already handed out: the dispatch it names was recorded before its record, as outcome records
  // it. One recorded after it was found, and its Brief and decision checked, so an Outcome predating its dispatch qualified
  // the profile (GPT review of #193, round 49: R49-2)
  if (!(disp.seq < rec.seq)) return `${ref.path}'s outcome record ${ref.task} seq ${ref.seq} answers dispatch seq ${disp.seq}, recorded after it: an Outcome answers a dispatch recorded before it`;
  // the Brief the record names is the dispatch's own: a record that agrees with its Outcome on another decision's Brief
  // is not evidence of this dispatch (R48-1)
  if (rec['brief-fingerprint'] !== dispatchBrief(store.records, disp, store.byTask)) return `${ref.path}'s outcome record ${ref.task} seq ${ref.seq} names another Brief than dispatch seq ${disp.seq}, the dispatch it answers`;
  // the decision the dispatch names is one of the task's, earlier than the dispatch, and the Brief the dispatch carries
  // (when it carries one) is that decision's: a decision-seq naming no decision fell back to the task's latest decision
  // for the tier, and a dispatch edited to another Brief with its record and Outcome loaded (GPT review of #193, round
  // 48: R48-2). A dispatch written before decision-seq was made under the task's latest decision before it
  const bySeq = Object.hasOwn(disp, 'decision-seq');
  const { dec, why } = dispatchLink(store.records, disp, ` in ${ledgerPath(dir)}`, store.byTask);
  if (why) return `${ref.path}'s dispatch seq ${disp.seq}${why}`;
  if (o.ts != null && isoMs(o.ts) === null) return `${ref.path} has a ts that is not ${ISO_TIME}`;
  const ts = o.ts ?? rec.ts;
  if (isoOf(isoMs(ts)).slice(0, 10) !== ref.date) return `${ref.path} was recorded ${ts}, not on ${ref.date}`;
  const m = store.catMap[ref.task];
  if (!m) return `no decision file for ${ref.task} in ${join(dir, 'decisions')}`;
  // the tier of the decision the outcome's dispatch was made under, from that decision's own file, whose Brief is the
  // ledger decision's (R48-2). A dispatch written before decision-seq was made under the task's decision before it, read
  // from its file as well when it has one; a hand-walked decision has none (its file names no ledger seq), and that file
  // stands for it only when it is the task's first decision and its one decision with no file at its ledger seq (H1,
  // R55-F1), and the file names that decision's Brief and no other decision file's (R56-F1: handRefusal, as learn reads
  // it). The task's latest file stood for every such dispatch, so an outcome of a first decision at T2 was cited at a
  // later decision's T3 (GPT review of #193, round 49: R49-3)
  // learn reads the same file (decisionFileOf), so an outcome is counted at the decision a reference to it names, and as
  // unknown where no file tells that decision (F9). Two of the checks above are the reference's alone: an outcome whose
  // dispatch carries another Brief than its decision, or is recorded after it, neither of which a trace route.mjs wrote
  // holds, is counted by learn and refused here (fourteenth break test of #193: H10). A dispatch that names no earlier
  // decision, or is another profile's, leaves the outcome unknown to learn too. A decision file naming another Brief than its ledger decision is no longer one of them: learn
  // counts that outcome as unknown (the class of R56-F1; GPT review of #193, round 57: R57-F1)
  const changed = editedFile(m, dec.seq);
  if (changed) return `decision file ${changed.file} in ${join(dir, 'decisions')} was changed after it was decided: ${changed.why}; restore it`;
  const decFile = decisionFileOf(store.records, m, disp, store.byTask);
  if (!decFile && bySeq) return `no decision file for ${ref.task} seq ${dec.seq} in ${join(dir, 'decisions')}`;
  if (!decFile) {
    const made = `${ref.path}'s dispatch seq ${disp.seq}, written without decision-seq, was made under decision seq ${dec.seq}, which has no decision file in ${join(dir, 'decisions')}`;
    if (!m.hand) return `${made}, and ${ref.task} has no hand-walked file (one that names no ledger seq) to stand for it: the task's other decision files do not tell its tier`;
    const firstSeq = firstDecision(store.records, ref.task).seq;
    if (firstSeq !== dec.seq) return `${made}; the task's hand-walked file stands only for its first decision, seq ${firstSeq}, and decision seq ${dec.seq} is a later one`;
    return `${made}; ${handRefusal(store.records, ref.task, m, null, ` in ${ledgerPath(dir)}`)}`;
  }
  if (decFile.filed && !namesItsBrief(decFile)) return `decision file of ${ref.task} seq ${dec.seq} in ${join(dir, 'decisions')} names another Brief than ledger decision seq ${dec.seq}`;
  // the category of that decision, as its tier: the task's latest category was checked, so a fix's outcome was cited as a
  // review once the task was decided again as one, and refused as the fix it was (thirteenth break test of #193: F7)
  if (decFile.category !== ref.category) return `${ref.task} was decided as ${decFile.category}, not ${ref.category}, at decision seq ${dec.seq}, which its dispatch seq ${disp.seq} was made under`;
  const declared = decFile.declared;
  const tier = ref.tier ?? 'T1';
  if (declared) {
    if (declared !== tier) return `${ref.task} was decided at ${declared}, not ${tier}`;
  } else if (ref.tier && !new RegExp(`(^|[^\\w])would be ${ref.tier} by the table`).test(ref.note)) {
    return `the decision of ${ref.task} carries no difficulty tier, so the line must say 'would be ${ref.tier} by the table'`;
  }
  return null;
}

// a grade entry against the run it names, under "evidence": "typed": null when trace/calibration-<n>/observations.json,
// under the directory the typed references resolve against (E1), grades the profile (its model and effort, as rate reads an
// observation) in that category at that tier with that grade, as many times as the entry says; else the reason. Only the
// entry's form was read, so 'calibration-99: build-core@T3 PASS (n=1)' typed beside a qualification supported it, and a
// request blocked at Gate 2 was delegated (review of f926e30e: B6-3)
function gradeProblem([, n, category, tier, grade, count], pr, baseDir, stores) {
  const run = `calibration-${n}`;
  const at = `trace/${run}/observations.json`;
  const path = join(baseDir, 'trace', run, 'observations.json');
  if (!stores.has(path)) {
    let read;
    try {
      read = !existsSync(path) ? { error: `${at} does not exist (resolved against the policy file's directory ${baseDir}): a grade entry names a run the trace holds` }
        : !inside(baseDir, path) ? { error: `${at} leaves the policy file's directory ${baseDir}` } : readObservations(path, at, 'it supports no grade entry');
      const bad = read.obs && Object.entries(read.obs).flatMap(([key, o]) => CALIBRATION_TASKS.map((task) => malformedTask(task, key, o))).find(Boolean);
      if (bad) read = { error: `${at}: ${bad}; it supports no grade entry` };
    } catch (e) { read = { error: e instanceof RouterError ? e.message : `${at} cannot be read (${e?.code ?? 'error'})` }; }
    stores.set(path, read);
  }
  const { obs, error } = stores.get(path);
  if (error) return error;
  let found = 0;
  // absent only, as rate reads them: a null one is no category and no tier
  const given = (v, absent) => (v === undefined ? absent : v);
  for (const [key, o] of Object.entries(obs)) {
    const { model, effort } = observed(key, o);
    if (model !== pr.model || effort !== pr.effort) continue;
    for (const task of CALIBRATION_TASKS) {
      if (task.grade(o) === grade.toLowerCase() && given(task.category(o).value, task.fixed) === category && given(task.tier(o), 'T1') === (tier ?? 'T1')) found += 1;
    }
  }
  return found === Number(count) ? null : `${at} grades ${pr.model} at effort ${pr.effort} ${grade} for ${category}@${tier ?? 'T1'} ${found} time${found === 1 ? '' : 's'}, not ${count}`;
}

function validatePolicy(p, baseDir, frozen = false) {
  const fail = (m) => { throw invalid(`invalid policy: ${m}`); };
  if (!p || typeof p !== 'object') fail('not an object');
  if (!isStr(p.harness?.id)) fail('harness.id missing');
  // ADR-0003: the upstream block is `holdshort`. The archived host-policy-1..5 keep the old key, and so does
  // host-policy-6, the revision live at the rename, but only as its frozen copy under <root>/trace/policies/ (the next
  // revision pins that copy to the bytes its decisions were bound to). Any other policy carrying the old key has not
  // migrated and would bind `holdshort: null` into every decision without a word
  // a string, when present: it is matched by patterns that coerce their argument, so ["host-policy-1"] was read as an
  // archived revision (GPT review of #193, round 46: R46-6)
  if (p['policy-revision'] != null && typeof p['policy-revision'] !== 'string') fail(`policy-revision must be a string when present; got ${JSON.stringify(p['policy-revision'])}`);
  const revision = p['policy-revision'] ?? '';
  if (p.smartrouter !== undefined && !/^host-policy-[1-5]$/.test(revision) && !(frozen && revision === 'host-policy-6')) fail('the upstream block is named smartrouter; rename it holdshort (ADR-0003; only the archived host-policy-1..5, and host-policy-6 as its frozen copy under trace/policies/, keep the old name)');
  const a = p.authorization;
  if (!a || !isStrArray(a['data-classes-permitted']) || !isStrArray(a['data-classes-forbidden']) || !isStrArray(a.destinations)) fail('authorization data classes or destinations missing');
  if (!isStrArray(a['project-stop-rules']) || a['project-stop-rules'].length < 3) fail('authorization.project-stop-rules needs the red-suite, gate-off and research-gate rules');
  if (!ISOLATION.includes(p.isolation?.capability)) fail('isolation.capability is not on the lattice');
  const s = p.accounting?.strict;
  if (!s || !isInt(s['calls-per-task'], 1) || !isInt(s['same-profile-repairs-per-task'])) fail('accounting.strict incomplete');
  // read as the usage windows' numbers are: `> 0` alone also holds for true, "12", [12] and Infinity (1e309), which the task's
  // cap then read as 1 hour, 12 hours and no cap (GPT review of #193, round 43: R43-3)
  const hours = s['deadline-per-task-hours'];
  if (!(Number.isFinite(hours) && hours > 0)) fail('accounting.strict.deadline-per-task-hours must be a finite number > 0 (hours; a boolean, a string or a list is not read as one)');
  if (!p.prices || typeof p.prices !== 'object') fail('prices missing');
  // JSON reads a number past a double's range (1e309) as Infinity, which a bound then carried as eligible and JSON wrote back
  // as null (GPT review of #193, round 43: R43-2). An absent or non-number price stays an unknown price at Gate 4
  for (const [model, price] of Object.entries(p.prices)) {
    const r = price?.output_rate_per_mtok;
    if (typeof r === 'number' && !Number.isFinite(r)) fail(`prices.${model}.output_rate_per_mtok is not a finite number (JSON reads a number past a double's range, such as 1e309, as Infinity)`);
  }
  if (!p.categories || typeof p.categories !== 'object') fail('categories missing');
  if (p['difficulty-tiers'] !== undefined && p['difficulty-tiers'] !== TIERS_ENFORCED) fail(`difficulty-tiers must be "${TIERS_ENFORCED}" when present (absent: untiered); got ${JSON.stringify(p['difficulty-tiers'])}`);
  if (p.evidence !== undefined && p.evidence !== EVIDENCE_TYPED) fail(`evidence must be "${EVIDENCE_TYPED}" when present (absent: free-text evidence accepted); got ${JSON.stringify(p.evidence)}`);
  for (const [id, c] of Object.entries(p.categories)) {
    // learn() counts the outcome of a task with no decision file under "unknown" and proposes nothing there, so a category
    // of that name was counted without its tier, beside those outcomes, and never proposed for (twelfth break test of #193: H5)
    if (id === 'unknown') fail('category "unknown" is reserved: rate counts there the outcomes of a task with no decision file');
    // a category is an object: a null one was read for its verification, and every command that loads the policy stopped
    // on a TypeError, exit 1, where an invalid policy exits 2 (found in the audit for GPT review of #193, round 52: R52-A1)
    if (c === null || typeof c !== 'object' || Array.isArray(c)) fail(`category ${id} must be an object (verification, required-tools, median-tokens, risk); got ${c === null ? 'null' : Array.isArray(c) ? 'a list' : typeof c}`);
    if (!isStrArray(c.verification) || !isStrArray(c['required-tools']) || !isInt(c['median-tokens'], 1) || !isStr(c.risk)) fail(`category ${id} incomplete`);
  }
  if (p['verification-contracts'] !== undefined) validateContracts(p['verification-contracts'], p.categories, fail);
  if (!Array.isArray(p.profiles) || p.profiles.length === 0) fail('profiles missing');
  const ids = new Set();
  const stores = new Map();
  // per profile, what its typed evidence supports (E2): PASS grade entries and resolved references, by category and tier
  const supports = new Map();
  const grades = [];
  for (const [i, pr] of p.profiles.entries()) {
    // and a profile is one: a null one was read for its id, with the same TypeError (R52-A1)
    if (pr === null || typeof pr !== 'object' || Array.isArray(pr)) fail(`profiles[${i}] must be an object (a profile); got ${pr === null ? 'null' : Array.isArray(pr) ? 'a list' : typeof pr}`);
    if (!isStr(pr.id) || !isStr(pr.model) || !isStr(pr.effort) || !isStr(pr.config) || !isStrArray(pr['qualified-for'])) fail(`profile ${pr.id} incomplete`);
    // the ledger records a profile by its identity tuple and reads it back by the text before the first comma, trimmed
    // (tupleId), so an id with a comma or an edge space was decided, then dispatched and closed as another id (twelfth
    // break test of #193: H4)
    if (tupleId(profileTuple(p, pr)) !== pr.id) fail(`profile id ${JSON.stringify(pr.id)} cannot be read back from its identity tuple (an id holds no comma and no leading or trailing space)`);
    // and a previous result names its owner by that tuple, which the request check reads (TUPLE) as six fields none of which
    // holds a comma or a parenthesis: a parenthesis in the id, or a comma or a parenthesis in the effort, the config or the
    // harness id, made the tuple a decision recorded one the task's next request was refused for (GPT review of #193, round
    // 43: R43-1)
    const tuple = profileTuple(p, pr);
    if (!TUPLE.test(tuple)) fail(`profile ${pr.id}'s identity tuple ${tuple} cannot be carried as a previous result's owner-profile (none of its six fields may hold a comma or a parenthesis, or start or end with white space)`);
    if (ids.has(pr.id)) fail(`duplicate profile ${pr.id}`);
    ids.add(pr.id);
    // Gate 2 reads a qualification's dates (fingerprintProblem): one that is not a day was never expired (GPT review of
    // #193, round 46: R46-1). Absent or null is an unqualified profile, as before
    for (const f of ['qualified-at', 'expires']) {
      if (pr[f] !== undefined && pr[f] !== null && dayMs(pr[f]) === null) fail(`profile ${pr.id} ${f} must be ${QUALIFICATION_DAY}; got ${JSON.stringify(pr[f])}`);
    }
    // and the interval they bound is not empty (R47-4): a qualified-at on or after expires qualified nothing, silently
    if (dayMs(pr['qualified-at']) !== null && dayMs(pr.expires) !== null && !(dayMs(pr['qualified-at']) < dayMs(pr.expires))) fail(`profile ${pr.id} qualified-at ${pr['qualified-at']} is not before its expires ${pr.expires}: a qualification holds from qualified-at until expires`);
    // a qualification names a category the policy has: a misspelt one would silently never qualify. An entry may carry
    // a tier (D2), and a category is held once: two entries for it (bare and tiered, or two tiers) would make the tier ambiguous
    const held = new Map();
    for (const c of pr['qualified-for']) {
      const q = parseQualification(c);
      if (!q) fail(`profile ${pr.id} qualified-for entry '${c}' is not '<category>' or '<category>@T1|T2|T3'`);
      if (!Object.hasOwn(p.categories, q.category)) fail(`profile ${pr.id} qualified-for names unknown category '${q.category}'`);
      if (held.has(q.category)) fail(`profile ${pr.id} qualified-for names ${q.category} twice ('${held.get(q.category)}', '${c}'): one entry per category`);
      held.set(q.category, c);
    }
    if (pr.evidence !== undefined && !isStrArray(pr.evidence)) fail(`profile ${pr.id} evidence must be an array of strings`);
    // a calibration grade entry (host-policy-2) is counted by the lead's qualification rules, so its form is fixed; a
    // typed production reference (E1, a line starting 'outcome:') is checked for form, then resolved against its store
    const typedSupport = [];
    supports.set(pr.id, typedSupport);
    for (const e of pr.evidence ?? []) {
      if (e.startsWith('outcome:')) {
        const { ref, why } = referenceForm(e, p.categories);
        if (why) fail(`profile ${pr.id} evidence '${e}' ${why}`);
        const unresolved = baseDir === null ? null : resolveReference(ref, pr, baseDir, stores, (id) => p.profiles.some((x) => x?.id === id));
        if (unresolved) fail(`profile ${pr.id} evidence '${e}' cannot be resolved: ${unresolved}`);
        typedSupport.push({ category: ref.category, tier: tierRank(ref.tier ?? 'T1') });
        continue;
      }
      if (!e.startsWith('calibration-')) continue;
      const m = CALIBRATION_ENTRY.exec(e);
      if (!m) fail(`profile ${pr.id} evidence '${e}' is not 'calibration-<n>: <category> PASS|PARTIAL|FAIL (n=<k>)'`);
      if (!Object.hasOwn(p.categories, m[2])) fail(`profile ${pr.id} evidence '${e}' names unknown category '${m[2]}'`);
      grades.push([pr, e, m]);
      // a PARTIAL or FAIL grade supports nothing (E2); a tierless grade is T1
      if (m[4] === 'PASS') typedSupport.push({ category: m[2], tier: tierRank(m[3] ?? 'T1') });
    }
  }
  const e = p.economics;
  if (!e || !ids.has(e['lead-direct-profile']) || !isInt(e['direct-max-tokens']) || !isInt(e['delegate-overhead-tokens'])) fail('economics incomplete');
  const lead = p.profiles.find((x) => x.id === e['lead-direct-profile']);
  // read as every bound reads it (outRate: a number, 0 or more): `>= 0` alone also admits null, "50", true, "" and [], which
  // the bounds then read as no price, so each delegate's bound carried no brief overhead, a silent zero (twelfth break
  // test of #193: H3)
  if (outRate(p, lead) === null) fail('the lead-direct profile has no price; brief overhead cannot be bounded');
  // E2: under "evidence": "typed" every qualified-for entry needs a PASS grade entry or an accepted reference for its
  // category at its tier or above (untiered: of its category). The validator counts no passes; the lead's rules do.
  // E3: the lead-direct profile is exempt - its qualifications are the operator's authorization of the lead's own inline
  // work, not a capability claim about a delegate (policy finding and friction item 23 of host-policy-6)
  if (p.evidence === EVIDENCE_TYPED) {
    const tiered = tiersEnforced(p);
    for (const pr of p.profiles) {
      if (pr.id === e['lead-direct-profile']) continue;
      for (const c of pr['qualified-for']) {
        const q = parseQualification(c);
        const k = tiered ? tierRank(q.tier ?? 'T1') : 0;
        if (supports.get(pr.id).some((s) => s.category === q.category && s.tier >= k)) continue;
        fail(`profile ${pr.id} qualified-for '${c}' has no typed evidence behind it (a PASS grade entry or an accepted outcome reference for ${q.category}${tiered ? ` at T${Math.max(k, 1)} or above` : ''}; free text supports nothing)`);
      }
    }
    // and every grade entry, the lead's too (E3 exempts it from E2 alone), is one its run gave
    for (const [pr, line, m] of baseDir === null ? [] : grades) {
      const why = gradeProblem(m, pr, baseDir, stores);
      if (why) fail(`profile ${pr.id} evidence '${line}' cannot be resolved: ${why}`);
    }
  }
  if (p['usage-windows'] !== undefined) validateUsageWindows(p['usage-windows'], fail);
}

// verification-contracts (Gate 3): for each verification name a category lists, how an acceptance check is known to run
// it. A command contract is one or more alternatives, each an argv prefix, the exact expect and what may follow the
// prefix (extra-args: "none", the argv exactly; "operands", words that are not options, so no flag can skip or narrow
// the run; "any"); a check satisfies it when its command is a plain argv (plainArgv) that an alternative admits and its
// expect is that alternative's. A review contract is satisfied by the required independent reviewer (reviewerFor),
// never by a check. Every key is named, so a misspelt one is refused rather than ignored; a name with no contract
// blocks at Gate 3
function validateContracts(vc, categories, fail) {
  const at = 'verification-contracts';
  if (!vc || typeof vc !== 'object' || Array.isArray(vc)) fail(`${at} must be an object of verification names`);
  const used = new Set(Object.values(categories).flatMap((c) => c.verification));
  const isObj = (v) => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
  const extra = (o, keys) => Object.keys(o).filter((k) => !keys.includes(k));
  for (const [name, c] of Object.entries(vc)) {
    if (!used.has(name)) fail(`${at} names '${name}', which no category's verification lists`);
    const here = `${at}.${name}`;
    if (!isObj(c)) fail(`${here} must be an object`);
    if (!['command', 'review'].includes(c.kind)) fail(`${here}.kind must be "command" or "review"`);
    if (c.kind === 'review') {
      if (extra(c, ['kind']).length) fail(`${here}: a review contract has no other key (${extra(c, ['kind']).join(', ')})`);
      continue;
    }
    if (extra(c, ['kind', 'any-of']).length) fail(`${here}: unknown key ${extra(c, ['kind', 'any-of'])[0]}`);
    if (!Array.isArray(c['any-of']) || c['any-of'].length === 0) fail(`${here}.any-of must be a non-empty array`);
    c['any-of'].forEach((alt, i) => {
      const ai = `${here}.any-of[${i}]`;
      if (!isObj(alt)) fail(`${ai} must be an object`);
      if (extra(alt, ['argv', 'expect', 'extra-args', 'not-operands']).length) fail(`${ai}: unknown key ${extra(alt, ['argv', 'expect', 'extra-args', 'not-operands'])[0]}`);
      if (!Array.isArray(alt.argv) || alt.argv.length === 0 || !alt.argv.every(isStr)) fail(`${ai}.argv must be a non-empty array of non-empty strings`);
      if (!isStr(alt.expect)) fail(`${ai}.expect must be a non-empty string`);
      if (!EXTRA_ARGS.includes(alt['extra-args'])) fail(`${ai}.extra-args must be "none", "operands", "one-or-more-operands" or "any"`);
      if (alt['not-operands'] !== undefined && !(OPERAND_MODES.includes(alt['extra-args']) && Array.isArray(alt['not-operands']) && alt['not-operands'].length && alt['not-operands'].every(isStr))) fail(`${ai}.not-operands must be a non-empty array of non-empty strings, with extra-args "operands" or "one-or-more-operands"`);
    });
  }
}

// the argv a POSIX shell would run for `command`, or null when the shell would do more than run one argv: an unquoted
// operator, redirection or grouping (; & | < > ( )), an expansion ($ or ` outside single quotes; an unquoted pathname
// pattern * ? [ ], brace { } or tilde ~, which bash expands before the program sees its argv: GPT review of #193), a
// comment, a line break or another control character, or an unterminated quote or escape. Words are split on spaces and tabs; quotes
// and backslashes are removed as the shell removes them. A command that is not one plain argv satisfies no contract:
// `|| true` or `; echo` would decide the exit status its expect reports
export function plainArgv(command) {
  if (typeof command !== 'string' || /[\u0000-\u0008\u000a-\u001f\u007f]/.test(command)) return null;
  const words = [];
  let word = null;
  for (let i = 0; i < command.length; i += 1) {
    const ch = command[i];
    if (ch === ' ' || ch === '\t') {
      if (word !== null) words.push(word);
      word = null;
    } else if (ch === "'") {
      const end = command.indexOf("'", i + 1);
      if (end === -1) return null;
      word = (word ?? '') + command.slice(i + 1, end);
      i = end;
    } else if (ch === '"') {
      let s = '';
      let j = i + 1;
      for (; j < command.length && command[j] !== '"'; j += 1) {
        const c = command[j];
        if (c === '$' || c === '`') return null;
        if (c === '\\' && j + 1 < command.length && '"\\$`'.includes(command[j + 1])) { s += command[j + 1]; j += 1; } else s += c;
      }
      if (j >= command.length) return null;
      word = (word ?? '') + s;
      i = j;
    } else if (ch === '\\') {
      if (i + 1 >= command.length) return null;
      word = (word ?? '') + command[i + 1];
      i += 1;
    } else if (';&|<>()$`*?[]{}~'.includes(ch) || (ch === '#' && word === null)) {
      return null;
    } else {
      word = (word ?? '') + ch;
    }
  }
  if (word !== null) words.push(word);
  return words.length ? words : null;
}

// whether an acceptance check satisfies a command contract: its argv starts with an alternative's, what follows is what
// the alternative admits, and its expect is the alternative's exactly. What may follow (GPT review of #193): nothing
// ('none'), operands only ('operands'), at least one operand and operands only ('one-or-more-operands': a file checker
// given no file checks nothing, and node --check alone exits 0), or anything ('any'). An operand is a non-empty word
// that does not start with '-' and holds no * ? [ ] { } and no extglob @( +( !( (?( and *( hold ? and *): node --test
// expands such a word itself, even quoted, and one that matches no file runs no test and exits 0 (break test of #193:
// H8; second break test: H1, '@(x).test.mjs'). A ( alone is no pattern. An alternative's not-operands are words that
// are no operand for it in any letter case: `python3 -m unittest discover` is the runner alone
const EXTRA_ARGS = ['none', 'operands', 'one-or-more-operands', 'any'];
const OPERAND_MODES = ['operands', 'one-or-more-operands'];
function admits(alt, argv) {
  if (alt.argv.length > argv.length || !alt.argv.every((t, i) => argv[i] === t)) return false;
  const rest = argv.slice(alt.argv.length);
  const extra = alt['extra-args'];
  if (extra === 'any') return true;
  if (extra === 'none') return rest.length === 0;
  const not = (alt['not-operands'] ?? []).map((w) => w.toLowerCase());
  return rest.every((w) => w !== '' && !w.startsWith('-') && !/[*?[\]{}]|[@+!]\(/.test(w) && !not.includes(w.toLowerCase())) && (extra === 'operands' || rest.length > 0);
}
function satisfies(check, contract) {
  const argv = plainArgv(check.command);
  return Boolean(argv) && contract['any-of'].some((alt) => check.expect === alt.expect && admits(alt, argv));
}
// how Gate 3 names an alternative no check satisfied
const ALT_AFTER = { operands: ' then operands only (no option)', 'one-or-more-operands': ' then one or more operands (no option)', any: '' };
const notText = (a) => (a['not-operands'] ? `, none of them ${a['not-operands'].map((w) => JSON.stringify(w)).join(' or ')}` : '');
const altText = (a) => `an argv ${a['extra-args'] === 'none' ? `${JSON.stringify(a.argv)} exactly` : `starting ${JSON.stringify(a.argv)}${ALT_AFTER[a['extra-args']]}${notText(a)}`} and expect ${JSON.stringify(a.expect)}`;

// the optional usage-windows block: when present it is required whole. Unknown is not allowed for a coefficient: a
// window with no coefficient cannot be projected, so the lead declares one with its basis rather than gate blind
function validateUsageWindows(u, fail) {
  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
  if (!u || typeof u !== 'object' || Array.isArray(u)) fail('usage-windows must be an object');
  if (!isStr(u.source)) fail('usage-windows.source missing (where the reading comes from)');
  if (!(isNum(u['reading-max-age-minutes']) && u['reading-max-age-minutes'] > 0)) fail('usage-windows.reading-max-age-minutes must be a number > 0');
  if (!isStr(u['coefficient-basis'])) fail('usage-windows.coefficient-basis missing (the basis of the declared coefficients)');
  const ws = u.windows;
  if (!ws || typeof ws !== 'object' || Array.isArray(ws) || Object.keys(ws).length === 0) fail('usage-windows.windows must name at least one window');
  for (const [name, w] of Object.entries(ws)) {
    const at = `usage-windows.windows.${name}`;
    if (!w || typeof w !== 'object') fail(`${at} must be an object`);
    if (!isInt(w['length-seconds'], 1)) fail(`${at}.length-seconds must be a positive integer (at most 2^53 - 1)`);
    if (!(isNum(w['stop-at']) && w['stop-at'] > 0 && w['stop-at'] <= 1)) fail(`${at}.stop-at must be in (0, 1]`);
    if (!(isNum(w['lead-reserve']) && w['lead-reserve'] >= 0 && w['lead-reserve'] < w['stop-at'])) fail(`${at}.lead-reserve must be in [0, stop-at) (lead-reserve ${w['lead-reserve']}, stop-at ${w['stop-at']})`);
    if (!(isNum(w['utilization-per-mtok']) && w['utilization-per-mtok'] > 0)) fail(`${at}.utilization-per-mtok must be a finite number > 0 (a window with no coefficient cannot be projected; declare one with its basis)`);
    // the numbers derived from it are finite too (GPT review of #193, round 44: R44-1). The headroom, (stop-at - lead-reserve
    // - utilization) / coefficient, is at most 1 / coefficient either way for a utilization in [0, 1]: a coefficient so
    // small that this is not a finite number at 4 decimals (1e-310 gave Infinity, 1e-305 overflowed the rounding) was
    // written to the decision as null. Above 1e6 a coefficient says one token uses more than the whole window, which no
    // pair of readings can show (an observed coefficient is a utilization change of at most 1 over at least one token); it
    // is refused too, which keeps the projection, utilization + Mtok x coefficient, finite for any total under 1e302 Mtok
    const c = w['utilization-per-mtok'];
    if (!Number.isFinite(round4(1 / c))) fail(`${at}.utilization-per-mtok ${c} is too small: 1 / ${c} Mtok, the bound on the headroom it gives ((stop-at - lead-reserve - utilization) / ${c} Mtok), is not a finite number at 4 decimals, so the headroom need not be one (JSON writes Infinity as null)`);
    if (c > 1e6) fail(`${at}.utilization-per-mtok ${c} is more than 1e6: it says one token uses more than the whole window, which no pair of readings can show`);
    if (w['ratified-at'] !== undefined && w['ratified-at'] !== null && isoMs(w['ratified-at']) === null) fail(`${at}.ratified-at must be ${ISO_TIME}, when present (the time the current coefficient was ratified; rate considers only observations after it)`);
  }
}

function profileTuple(policy, pr) {
  return `(${pr.id}, ${policy.harness.id}, ${PROVIDER}, ${pr.model}, ${pr.effort}, ${pr.config})`;
}
// same-profile identity for repairs: the tuple without the host id, so a renamed profile with the same
// harness, provider, model, effort and config is still the same profile (spec-v2 §11.9, brief-and-result.md)
function sameKey(tuple) {
  return typeof tuple === 'string' ? tuple.replace(/^\([^,]+, /, '(') : null;
}
function tupleId(tuple) {
  if (typeof tuple !== 'string') return null;
  const m = /^\(([^,]+),/.exec(tuple);
  return m ? m[1].trim() : tuple;
}
// the profile id an Outcome's owner-profile names, read one way wherever it is read (GPT review of #193, round 44: R44-2):
// a policy profile id as given, or the id of a whole identity tuple (TUPLE, which a tuple of an earlier model or effort
// also is); null for anything else. outcome read it with tupleId alone, which reads a truncated tuple,
// "(cc-opus-high, claude-code-workflow-subagent", as cc-opus-high: such an Outcome was stored, and the task's next request
// then refused it as its previous result, whose owner the request check reads as a profile id or a whole tuple.
// Reading an owner is not authorising it (GPT review of #193, round 45: R45-3): the request check accepts the whole tuple
// of a profile the policy no longer has (a previous result is history, recorded under an earlier policy), while outcome
// records a new Outcome only for an owner that names a current policy profile. Every Outcome outcome stores is one the
// next request reads; a previous result the request reads need not be one outcome would store today
function ownerIdOf(owner, isProfileId) {
  if (typeof owner !== 'string') return null;
  if (isProfileId(owner)) return owner;
  return TUPLE.test(owner) ? tupleId(owner) : null;
}
// a price is a finite number, 0 or more: Infinity is no price (R43-2)
const outRate = (policy, pr) => {
  const r = policy.prices[pr.model]?.output_rate_per_mtok;
  return Number.isFinite(r) && r >= 0 ? r : null;
};
// the policy's opt-ins with the request's own. A request opts its own task in to speculative (the policy says the default,
// README 'Enforced vs advisory') or out of it, and asks for a human gate the policy does not set. It cannot take away or
// change a gate the policy sets (spec-v2 §8.2: a requested human checkpoint remains binding), nor raise the nesting depth
// (§8.3: the host policy may), and a key that is no opt-in, a misspelt human-gate say, is refused, not dropped (review of
// f926e30e: B6-4: hostOptIns {"human-gate": "none"} printed HumanGate: none under a policy of approval-required)
const OPT_INS = ['speculative', 'nested-allowed', 'max-nesting-depth', 'human-gate'];
function optInsOf(policy, override) {
  const stray = Object.keys(override ?? {}).find((k) => !OPT_INS.includes(k));
  if (stray !== undefined) throw invalid(`hostOptIns has a key that is no host opt-in (${redactText(stray)}); it takes ${OPT_INS.join(', ')}`);
  const own = { ...policy['host-opt-ins'] };
  const o = { ...own, ...(override ?? {}) };
  if (typeof o.speculative !== 'boolean') throw invalid('host opt-in speculative must be boolean');
  if (typeof o['nested-allowed'] !== 'boolean') throw invalid('host opt-in nested-allowed must be boolean');
  if (![0, 1, 2].includes(o['max-nesting-depth'])) throw invalid('host opt-in max-nesting-depth must be 0, 1 or 2');
  if (!HUMAN_GATES.includes(o['human-gate'])) throw invalid(`host opt-in human-gate must be one of ${HUMAN_GATES.join(', ')}`);
  if ((own['human-gate'] ?? 'none') !== 'none' && o['human-gate'] !== own['human-gate']) throw invalid(`hostOptIns human-gate ${o['human-gate']} would replace the policy's ${own['human-gate']}: a human gate the policy sets binds every request; leave it out, or change the policy`);
  if ([0, 1, 2].includes(own['max-nesting-depth'])) o['max-nesting-depth'] = Math.min(o['max-nesting-depth'], own['max-nesting-depth']);
  return o;
}

// ---------------------------------------------------------------------------------------------
// validation of §10 objects and of the request
// ---------------------------------------------------------------------------------------------
export function validateOutcome(o) {
  const fail = (m) => { throw invalid(`invalid Outcome (spec-v2 §10.3): ${m}`); };
  if (!o || typeof o !== 'object' || Array.isArray(o)) fail('not an object');
  if (!isStr(o['task-id']) || !TASK_ID.test(o['task-id'])) fail('task-id');
  if (!OUTCOMES.includes(o.outcome)) fail(`outcome must be one of ${OUTCOMES.join(' | ')}`);
  const ev = o.evidence;
  if (!ev || typeof ev !== 'object') fail('evidence');
  if (!Array.isArray(ev.checks) || !ev.checks.every((c) => c && typeof c.command === 'string' && Number.isInteger(c['exit-code']) && typeof c['output-ref'] === 'string')) fail('evidence.checks');
  // estimate-only host: actual spend is unknown, so null is the honest value (decision-trace.md §1)
  // a finite number: JSON reads 1e309 as Infinity and writes it back as null, a null spend without the basis Item 4 requires
  // beside one (GPT review of #193, round 43: R43-2)
  if (!(ev['actual-spend'] === null || (Number.isFinite(ev['actual-spend']) && ev['actual-spend'] >= 0))) fail('evidence.actual-spend');
  // additive (spec-v2 §13): the tokens the unit actually used, for the usage-window learning in rate
  if (!(ev['actual-tokens'] === undefined || ev['actual-tokens'] === null || isInt(ev['actual-tokens']))) fail('evidence.actual-tokens (an integer from 0 to 2^53 - 1, or null = unknown)');
  // Holdshort Item 4: a basis other than "estimate-only" is a violation upstream (conform_spec.py); null = no basis
  if (!(ev['actual-spend-basis'] == null || ev['actual-spend-basis'] === ESTIMATE_ONLY)) fail(`evidence.actual-spend-basis must be "${ESTIMATE_ONLY}" when present (Holdshort Item 4)`);
  if (!isStrArray(ev['files-touched'])) fail('evidence.files-touched');
  if (typeof ev.notes !== 'string') fail('evidence.notes');
  if (typeof o['original-brief-fingerprint'] !== 'string') fail('original-brief-fingerprint');
  if (!isStr(o['owner-profile'])) fail('owner-profile');
  return o;
}

export function validateBrief(b, { callsRemaining, repairsAllowed, now }) {
  const fail = (m) => { throw new RouterError(2, `refusing to emit an invalid Brief (spec-v2 §10.1, §14): ${m}`); };
  if (!isStr(b.objective)) fail('objective');
  if (!Array.isArray(b.acceptance?.checks) || b.acceptance.checks.length === 0 || !b.acceptance.checks.every((c) => isStr(c.command) && isStr(c.expect))) fail('acceptance.checks');
  for (const k of ['sources', 'permitted-effects', 'non-goals', 'stop-triggers']) if (!isStrArray(b[k])) fail(k);
  if (!ISOLATION.includes(b.isolation)) fail('isolation');
  if (!isStr(b['branch-hint'])) fail('branch-hint');
  const al = b.allowance;
  if (!al || !Number.isFinite(al.cash) || al.cash < 0) fail('allowance.cash');
  if (!isInt(al.calls, 1) || al.calls > callsRemaining) fail(`allowance.calls ${al?.calls} exceeds the ${callsRemaining} remaining call slots`);
  const dl = isoMs(al.deadline);
  const nowMs = isoMs(now);
  if (dl === null || nowMs === null || !(nowMs < dl)) fail('allowance.deadline');
  if (!isInt(b.attempts) || b.attempts > repairsAllowed) fail('attempts');
  if (b.ownership !== 'worker') fail('ownership');
  if (b['nested-allowed'] !== false) fail('nested-allowed: this host cannot produce or enforce a NestedBrief');
  if (b['max-nesting-depth'] !== 1) fail('max-nesting-depth');
  return b;
}

function validateSpeculativeSet(s, { callsRemaining }) {
  const fail = (m) => { throw new RouterError(2, `refusing to emit an invalid SpeculativeSet (spec-v2 §10.2): ${m}`); };
  if (!Array.isArray(s.candidates) || s.candidates.length < 2 || !s.candidates.every((c) => isStr(c.profile) && typeof c.weight === 'number')) fail('candidates');
  if (!isInt(s['max-parallel'], 2) || s['max-parallel'] > s.candidates.length) fail('max-parallel');
  if (typeof s['shared-budget']?.cash !== 'number' || !isInt(s['shared-budget'].calls, 2) || s['shared-budget'].calls > callsRemaining) fail('shared-budget');
  if (!['first-success', 'budget-exhausted', 'all-fail'].includes(s['cancel-policy'])) fail('cancel-policy');
  if (s['winner-owns'] !== true) fail('winner-owns');
  return s;
}

function validateLedgerRecord(r) {
  if (!r || typeof r !== 'object' || Array.isArray(r)) return 'not an object';
  // a task-id is one TASK_ID admits, the only ids route.mjs writes (GPT review of #193, round 46: R46-6): its readers key
  // maps by it and name files after it, and a hand-edited "__proto__", "../t" or "t " was read as a task
  if (!isStr(r['task-id']) || !TASK_ID.test(r['task-id'])) return 'task-id';
  if (!isInt(r.seq, 1)) return 'seq';
  if (!KINDS.includes(r.kind)) return 'kind';
  if (isoMs(r.ts) === null) return 'ts';
  // a profile is null or a whole identity tuple, the forms route.mjs writes (GPT review of #193, round 45: R45-3): its
  // readers take the id as the text before the first comma (tupleId) and the same-profile key from the rest (sameKey),
  // so "(cc-opus-high, broken" and "cc-opus-high" were read as cc-opus-high, and rate counted such an outcome as its own.
  // Every profile route.mjs writes is profileTuple's, which loadPolicy checks against TUPLE, or null (a blocked decision)
  if (!(r.profile === null || (isStr(r.profile) && TUPLE.test(r.profile)))) return 'profile';
  const c = r.counters;
  if (!c || !isInt(c['calls-used']) || !isInt(c['calls-limit']) || c['calls-used'] > c['calls-limit']) return 'counters.calls';
  if (!isInt(c['repairs-used']) || !isInt(c['repairs-allowed']) || c['repairs-used'] > c['repairs-allowed']) return 'counters.repairs';
  for (const k of ['cash-spent', 'cash-cap']) if (!(c[k] === null || typeof c[k] === 'number')) return `counters.${k}`;
  if (!(r.deadline === null || isoMs(r.deadline) !== null)) return 'deadline';
  // a string first: RegExp.prototype.test coerces its argument, so a list holding one fingerprint matched (R46-6)
  if (!(r['brief-fingerprint'] === null || (isStr(r['brief-fingerprint']) && FINGERPRINT.test(r['brief-fingerprint'])))) return 'brief-fingerprint';
  // the decision file's own digest, where a decision has one (records written before it was added have none)
  if (Object.hasOwn(r, 'decision-sha256') && !(isStr(r['decision-sha256']) && FINGERPRINT.test(r['decision-sha256']))) return 'decision-sha256';
  if (typeof r.detail !== 'string') return 'detail';
  if (!(r['outcome-ref'] === null || isStr(r['outcome-ref']))) return 'outcome-ref';
  // a reference to another record of the task, where a record gives one (records written before decision-seq was added
  // have none): a positive integer, as route.mjs writes it, so it is never read as a key a map inherits (GPT review of
  // #193, round 41: R41-1; before, a dispatch whose decision-seq was "__proto__" counted its outcome at "fix@[object Object]")
  for (const k of ['decision-seq', 'dispatch-seq']) if (Object.hasOwn(r, k) && !isInt(r[k], 1)) return k;
  // a speculative decision's set, where a record gives one: a non-empty list of profile ids, as route.mjs writes it, since
  // dispatch reads it as a list (twelfth break test of #193: H7; before, a string made a dispatch outside the set an
  // unexpected error, exit 1, and admitted as inside it any id the string contains)
  const sp = r['speculative-profiles'];
  if (Object.hasOwn(r, 'speculative-profiles') && !(Array.isArray(sp) && sp.length > 0 && sp.every(isStr))) return 'speculative-profiles';
  return null;
}

// the ledger records and the category map computeDecision is given, checked once, as their readers check them (decide's come
// from ledgerAt and categoryMap, which did). Unchecked, each key they were read by was guarded alone (R56-F2, R58-F1,
// R59-F1, R59-F2)
function checkRecords(records) {
  const fail = (m) => { throw invalid(`invalid ledger records: ${m}`); };
  if (!Array.isArray(records)) fail('expected a list of ledger records, as ledger.jsonl holds');
  const gap = holeIn(records, 'records');
  if (gap !== null) fail(holeText(gap));
  const walked = new Map();
  const lastSeq = new Map();
  for (const [i, r] of records.entries()) {
    if (deeperThan(r, MAX_TRACE_JSON_DEPTH, walked)) fail(`record ${i} ${nestedMore(MAX_TRACE_JSON_DEPTH)}`);
    const why = validateLedgerRecord(r);
    if (why) fail(`record ${i} is not a §10.5 LedgerRecord (${why})`);
    const prev = lastSeq.get(r['task-id']) ?? 0;
    if (r.seq !== prev + 1) fail(`record ${i}: seq ${r.seq} for ${r['task-id']} does not follow ${prev}`);
    lastSeq.set(r['task-id'], r.seq);
  }
}
// per task a bare category, or the entry categoryMap makes
function checkCategoryMap(map) {
  const isObj = (v) => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
  const fail = (m) => { throw invalid(`invalid category map: ${m}`); };
  if (!isObj(map)) fail('expected an object, a category or a decision files\' entry per task id');
  const tells = (f) => isStr(f.category) && TIERS.includes(f.tier) && (f.declared === null || TIERS.includes(f.declared))
    && (f.brief === null || (isStr(f.brief) && FINGERPRINT.test(f.brief)));
  for (const [task, m] of Object.entries(map)) {
    const at = `task ${redactText(JSON.stringify(task))}`;
    if (isStr(m)) continue;
    if (!isObj(m)) fail(`${at} is neither a category nor a decision files' entry`);
    const tables = ['categories', 'tiers', 'declared', 'briefs'];
    for (const k of tables) if (!isObj(m[k])) fail(`${at}: ${k} is not an object, by ledger seq`);
    for (const seq of new Set(tables.flatMap((k) => Object.keys(m[k])))) {
      const [category, tier, declared, brief] = tables.map((k) => ownValue(m[k], seq));
      if (!/^[1-9]\d*$/.test(seq) || !tells({ category, tier, declared, brief })) fail(`${at}: ledger seq ${redactText(seq)} is not a decision file's category, tier, declared tier (or null) and Brief fingerprint (or null)`);
    }
    if (m.hand != null && !(isObj(m.hand) && tells({ ...m.hand, brief: m.hand.brief ?? null }))) fail(`${at}: hand is not a hand-walked file's category, tier, declared tier (or null) and Brief fingerprint (or null)`);
    if (m.edited != null && !(isObj(m.edited) && Object.values(m.edited).every((l) => Array.isArray(l) && l.length && l.every(isObj)))) fail(`${at}: edited is not a list of files by ledger seq`);
  }
}

function validateRequest(r, policy, depth) {
  const fail = (m) => { throw invalid(`invalid request: ${m}`); };
  // a list with a hole, which no request file holds, before any check reads one: the checks below pass a hole over
  // (isStrArray's every, acceptanceChecks' every, the candidates' forEach), and their uses read it as undefined, so a
  // Brief was handed on holding a null acceptance check, and candidates [, "cc-opus-high"] threw a TypeError (R52-F1)
  const hole = holeIn(r);
  if (hole !== null) fail(holeText(hole));
  // then its depth, as decide reads a request (checkInputDepth), before Gate 1's scan and the fingerprints walk it by
  // recursion: computeDecision decided a request nested 65 deep that decide refuses, and one nested 100000 deep, or one
  // that holds itself, threw "RangeError: Maximum call stack size exceeded" (GPT review of #193, round 53: R53-F1)
  if (requestDeeper(r, depth)) throw invalid(`the request ${nestedMore(depth)}, so nothing is read from it or written`);
  // and only then its shape, as decide checks a request (checkInputDepth, then this): a request that is a list was "not an
  // object" here and its hole or its depth to decide (fourteenth break test of #193: H6)
  if (!r || typeof r !== 'object' || Array.isArray(r)) fail('not an object');
  if (!isStr(r.taskId) || !TASK_ID.test(r.taskId)) fail('taskId must match [A-Za-z0-9][A-Za-z0-9._-]{0,127} (1 to 128 characters)');
  // Gate 1 denies a credential-shaped value anywhere in the request, but these ids are printed and written as given (the
  // task id names the decision file and every ledger record; a candidate id heads its gate-walk line), so they are refused
  const shaped = (what, s, classes = secretClassesOf(s), when = '') => {
    if (classes.length) fail(`${what} is shaped like a credential${when} (${classes.join(', ')}); ids are printed and written as given, so nothing is written`);
  };
  shaped('taskId', r.taskId);
  shaped('taskId', r.taskId, taskIdClassesOf(r.taskId), ' once a sequence number follows it');
  if (Array.isArray(r.candidates)) r.candidates.forEach((c, i) => { if (typeof c === 'string') shaped(`candidates[${i}]`, c); });
  for (const k of ['objective', 'category', 'unit']) if (!isStr(r[k])) fail(k);
  for (const k of ['permittedEffects', 'sources', 'nonGoals', 'dataClasses']) if (!isStrArray(r[k])) fail(`${k} must be an array of strings`);
  // Gate 1 is default-deny and a read-only call still transmits prompt bytes (gates.md Gate 1): every dispatch
  // sends at least the objective and sources, so a request that declares no data has nothing Gate 1 can permit
  if (r.dataClasses.length === 0) fail('declare at least one data class');
  if (!Array.isArray(r.acceptanceChecks) || !r.acceptanceChecks.every((c) => c && isStr(c.command) && isStr(c.expect))) fail('acceptanceChecks must be [{command, expect}]');
  if (r.estimatedTokens !== undefined && !isInt(r.estimatedTokens, 1)) fail('estimatedTokens');
  if (r.requiredTools !== undefined && !isStrArray(r.requiredTools)) fail('requiredTools');
  if (typeof r.needsVision !== 'boolean') fail('needsVision must be boolean');
  const ps = r.projectStop;
  if (!isProjectStop(ps)) fail('projectStop needs boolean redSuite, gateOff, researchGateFailing');
  if (r.previousResult !== null && r.previousResult !== undefined) {
    validateOutcome(r.previousResult);
    if (r.previousResult['task-id'] !== r.taskId) fail('previousResult.task-id differs from taskId');
    if (ownerIdOf(r.previousResult['owner-profile'], (id) => policy.profiles.some((p) => p.id === id)) === null) fail('previousResult.owner-profile is neither a policy profile id nor an identity tuple');
  }
  if (isoMs(r.deadline) === null) fail(`deadline must be ${ISO_TIME}`);
  if (isoMs(r.now) === null) fail(`now must be ${ISO_TIME}`);
  if (r.candidates !== undefined && (!isStrArray(r.candidates) || r.candidates.length === 0 || new Set(r.candidates).size !== r.candidates.length)) fail('candidates must be a non-empty list of distinct ids');
  if (r.allowDirect !== undefined && typeof r.allowDirect !== 'boolean') fail('allowDirect');
  if (r.hostOptIns !== undefined && (typeof r.hostOptIns !== 'object' || r.hostOptIns === null || Array.isArray(r.hostOptIns))) fail('hostOptIns');
  if (r.uncertainty !== undefined && typeof r.uncertainty !== 'string') fail('uncertainty');
  if (r.requiredIsolation !== undefined && !ISOLATION.includes(r.requiredIsolation)) fail('requiredIsolation');
  // D3: the form is checked under any policy; the floor only under an enforced one (requestTier)
  // the value is scanned as given, not as JSON writes it: an escaped tab or quote no longer matches (break test of #193: H3)
  if (r.difficultyTier !== undefined && !TIERS.includes(r.difficultyTier)) {
    const classes = [...new Set(secretFindings({ difficultyTier: r.difficultyTier }).flatMap((f) => f.classes))];
    fail(`difficultyTier must be "T1", "T2" or "T3" when present (got ${classes.length ? `"[redacted: ${classes.join(', ')}]"` : JSON.stringify(r.difficultyTier)})`);
  }
}

// a permitted effect is text the worker reads: a path or a pattern, at times with a note after it ('docs/** (the
// definitions)') or several paths. Gate 1 and the tier floor read one text of it, whole, never cut: compatibility forms as
// the characters they stand for (a full-width '＊' is a '*'; one can stand for eighteen, which hid what followed them when
// the text was cut after: second test of the review's fixes), without quotes (Markdown's backquotes too). null when that is
// longer than a path can be
const MAX_EFFECT = 4096;
const MAX_EFFECTS = 1000000;   // the characters of one request's entries together, and those its {a,b} groups expand to
// and no longer run of combining marks than Unicode's Stream-Safe Text Format has (UAX #15): NFKC sorts each run
const STACKED = /\p{M}{31}/u;
const effectText = (effect) => {
  if (effect.length > MAX_EFFECT || STACKED.test(effect)) return null;
  const text = effect.normalize('NFKC');
  return text.length > MAX_EFFECT ? null : text.replace(/["'`\u2018-\u201f\u2039\u203a\u00ab\u00bb]/g, '');
};
// each entry counts ten more than its characters, so their number is bounded too
const effectsLength = (effects) => effects.reduce((n, p) => n + p.length + 10, 0);
// where another path can begin inside a word: past a separator, a '(' before a path's first character ('a.ts(/etc/x)',
// '@(.git)/x') or another bracket but for a folder's own ('app/(..)photo'), and a '+' ('a.ts+b.ts') but for a route's ('_auth+/login.tsx')
const LISTED = ',;|\u3001\u060c\u061b';
const CUTS = new RegExp(`[${LISTED}=:<>&]+|(?!(?<=[\\\\/)]|^)\\(\\.{1,3}\\))\\((?=[(<[{!\\\\/~.])|\\+(?![\\\\/($])`);
const MARKS = new RegExp(`[${LISTED}=:<>&]+`);
const DRIVES = new RegExp(`[${LISTED}=<>&]+`);
const wordsOf = (text) => text.split(/\s+/).filter(Boolean);
// text without what it begins or ends in, by a loop: a pattern tries every character of a long run
function without(text, marks) {
  let end = text.length;
  while (end > 0 && marks.includes(text[end - 1])) end -= 1;
  return text.slice(0, end);
}
// a name or a path without the brackets and marks of the text around it
const bare = (x) => without(x.replace(/^[(<[{!]+/, ''), ')>]}!?');

// the floor (D3, proposal Item 1 rule 1): the mechanical part of the tier predicates, from the request's structural
// fields only. The edit set is permittedEffects without the architecture map; docs-mechanical is always T1. It is counted
// in files, not entries (review of f926e30e: B15): 'src/**' alone was one, at the floor T1. An entry with a pattern (*, ? or
// a {a,b} group), a folder's closing slash or the repository itself ('.') names files no one can count from the text, so it
// reads as more than three. One that names several paths is that many: each item between commas, semicolons and '|', and
// the pieces in it that end as a file's name does ('b.ts', not 'v1.2'); in a note after the path, '(...)', only what has a
// slash too, since a note names libraries and calls ('uses req.body'). One Gate 1 denies for its length reads as more
// than three. What the text does not tell reads as one file, the lead's to judge: a folder without its slash, names with no extension between
// spaces, a file a note names alone, and a [...] (a file name's in 'app/[id]/page.tsx')
const LIST = new RegExp(`[${LISTED}]`);
const CLOSERS = ')>]}!?.:';
const isFileWord = (w) => /\.[A-Za-z][A-Za-z0-9_-]*$/.test(without(bare(w), CLOSERS));
const filePieces = (text) => wordsOf(text).flatMap((w) => w.split(CUTS)).filter(isFileWord);
// a folder's closing slash ('src/', 'src/.', 'src/:') or the repository ('.'); slashes alone between two words are neither
const isFolder = (w) => /^[(<[{!]*\.(?:[)>\]}!?:][)>\]}!?.:]*)?$/.test(w) || /[^\\/][\\/]+$/.test(without(bare(w), CLOSERS));
// asked of the text as it stands: a '?' that ends it is a pattern too ('src/file?')
// a text without the spaces in its {a, b} groups
function joined(text) {
  let depth = 0;
  return [...literal(text)].map((c) => {
    if (c === '{') depth += 1;
    else if (c === '}') depth -= 1;
    return depth > 0 && /\s/.test(c) ? '' : c;
  }).join('');
}
const hasPattern = (x) => /[*?]/.test(x) || (x.match(/\{[^{}]*\}/g) ?? []).some((g) => g.includes('..')) || literal(x).includes('{');
// an entry's notes and what is left without them: a note is a '(...)' of its own, whatever brackets it holds
// ('(calls init(), load())'), with the punctuation that follows it
function notesOf(text) {
  const notes = [];
  let rest = '';
  let depth = 0;
  let from = 0;   // where what is not yet told begins
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '(') {
      if (depth === 0 && (i === 0 || /\s/.test(text[i - 1]))) { rest += text.slice(from, i); from = i; depth = 1; } else if (depth > 0) depth += 1;
    } else if (text[i] === ')' && depth > 0) {
      depth -= 1;
      if (depth > 0) continue;
      let end = i + 1;
      while ('.:!?'.includes(text[end] || ' ')) end += 1;
      if (end < text.length && !/[\s,;|]/.test(text[end])) continue;   // '(auth)/page.tsx' is a path
      notes.push(text.slice(from + 1, i));
      rest += ' ';
      from = end;
      i = end - 1;
    }
  }
  return { notes, rest: (rest + text.slice(from)).trim() };
}
function editSize(entry) {
  const read = effectText(entry);
  if (read === null) return Infinity;
  // a pasted list's '* ' before a path, the 'w/' of 'w/ tests' and a tag ('<br/>', '<Header/>') are no pattern and no folder
  const [mark, next = ''] = wordsOf(read);
  const item = mark === '*' && /^[^(]/.test(next) && (/[\\/]/.test(next) || isFileWord(next.split(LIST)[0])) ? read.replace('*', ' ') : read;
  const text = item.replace(/(?<=[\s(])w\/(?=\s+[\p{L}0-9])/gu, 'with').replace(/(?<=[\s(])<(?:br|hr|img|input|div|span|[A-Z][A-Za-z0-9.]*)\/>/g, ' ');
  // an entry in brackets as a whole is its path
  const { notes, rest } = notesOf(text);
  const [path, note] = rest ? [rest, notes.join(' ')] : [notes.join(' '), ''];
  if (hasPattern(rest || text) || wordsOf(path).flatMap((w) => w.split(LIST)).some(isFolder)) return Infinity;
  // in a note, a pattern or a folder by its slash, or '**': '(is this right?)' and '(*important*)' are neither
  const words = wordsOf(joined(note));
  const noted = words.filter((w) => /[^\\/][\\/]/.test(w));
  if (words.some((w) => w.split(LIST).some((x) => without(bare(x), CLOSERS) === '**')) || noted.some((w) => hasPattern(w) || w.split(LIST).some(isFolder))) return Infinity;
  return Math.max(1, path.split(LIST).filter((x) => x.trim()).reduce((n, x) => n + Math.max(1, filePieces(x).length), 0) + filePieces(noted.join(' ')).length);
}
const isMap = (p) => /^\s*\S*ARCHITECTURE\.md$/.test(p) && editSize(p) === 1;
function tierFloor(r) {
  if (r.category === 'docs-mechanical') return { tier: 'T1', reason: 'docs-mechanical is always T1' };
  // not read past what Gate 1 reads
  if (effectsLength(r.permittedEffects) > MAX_EFFECTS) return { tier: 'T3', reason: `permittedEffects hold more than ${MAX_EFFECTS} characters` };
  const sizes = r.permittedEffects.map((p, i) => [isMap(p) ? 0 : editSize(p), `permittedEffects[${i}]`]);
  const edits = sizes.reduce((n, [size]) => n + size, 0);
  const open = sizes.filter(([size]) => size === Infinity).map(([, at]) => at);
  const t3 = [];
  if (r.uncertainty === 'high') t3.push('uncertainty high');
  if (open.length) t3.push(`${open.join(', ')} ${open.length === 1 ? 'is' : 'are each'} a pattern or a folder, so more than three files cannot be ruled out`);
  else if (edits > 3) t3.push(`edit set of ${edits} files, more than three`);
  if (t3.length) return { tier: 'T3', reason: t3.join('; ') };
  if (edits === 3) return { tier: 'T2', reason: 'edit set of exactly three files' };
  return { tier: 'T1', reason: `edit set of ${edits} file${edits === 1 ? '' : 's'}` };
}

// the request's difficulty tier under the policy (D3). Untiered: tier null, nothing enforced. Enforced: a declared tier
// below the floor is an invalid request; at or above it, it is accepted as given; undeclared reads the proposal's
// default (T3 for a high-risk category - an unknown one counts as high, as Difficulty does - T2 otherwise), raised to the floor
export function requestTier(r, policy) {
  const declared = r.difficultyTier ?? null;
  if (!tiersEnforced(policy)) return { tier: null, declared, floor: null, default: null };
  const floor = tierFloor(r);
  if (declared && tierRank(declared) < tierRank(floor.tier)) {
    throw invalid(`invalid request: difficultyTier ${declared} is below the floor ${floor.tier} (${floor.reason}); a declared tier above the floor is accepted as given, one below it never`);
  }
  const category = Object.hasOwn(policy.categories, r.category) ? policy.categories[r.category] : null;
  const def = !category || category.risk === 'high' ? 'T3' : 'T2';
  const tier = declared ?? (tierRank(floor.tier) > tierRank(def) ? floor.tier : def);
  return { tier, declared, floor: floor.tier, default: def };
}

// ---------------------------------------------------------------------------------------------
// ledger
// ---------------------------------------------------------------------------------------------
const ledgerPath = (traceDir) => join(traceDir, 'ledger.jsonl');

// one run at a time per trace (GPT review of #193, round 6: R5-2). A command reads the ledger, checks it and appends:
// two at once read the same ledger and appended the same seq (two dispatches of one decision both recorded, and the
// ledger no longer read). Every command holds the trace's lock, route.lock, created with 'wx', from before its first
// read to after its last write. A run that meets it waits up to LOCK_WAIT_MS, then refuses (exit 4) and writes nothing.
// A run killed while holding it leaves it: the next runs refuse rather than guess whether its owner is dead, and the
// lead removes it once no run is in progress. Removing a lock a run still holds is unsupported: it lets two runs write
// the trace (see dropLock). A reader (status, the usage summary) of a trace that does not exist takes no lock and creates
// nothing; a writer removes the folders the lock created when nothing was written into them. The lock holds the run's
// pid, command, start time and an owner id (pid, time, random letters): no line of it is credential-shaped, as no line
// of any file route.mjs writes is (second break test: H2, a field named token was). Limits: the lock is as atomic as the
// filesystem's exclusive create (not on network filesystems without it); a reader needs write access to an existing
// trace; a run waits with Atomics.wait, which blocks the thread, so a library caller blocks up to LOCK_WAIT_MS (a wait
// that is not a finite number of milliseconds, 0 or more, is refused: Atomics.wait reads NaN as forever; second break
// test: H14); the wait is measured on the monotonic clock, so a step of the wall clock does not stretch it (H15)
export const LOCK_NAME = 'route.lock';
export const LOCK_WAIT_MS = 10000;
const pause = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
// null when the lock is gone (its holder released it as this run's wait ended), or cannot stand (the trace's path now
// leads through a file: ENOTDIR; GPT review of #193, round 12: N2, it was named as standing, for the lead to remove). A
// lock whose own entry stands and cannot be read (a link that leads nowhere) is 'unreadable', named as standing: the
// exclusive create meets it every time (third break test: H4: it was read as gone, and every run was told to run again).
// So is one that is not a regular file (readRegular: fourth break test: H7, a FIFO lock made the run hang)
function lockHolder(path) {
  try {
    const h = JSON.parse(readRegular(path).bytes.toString('utf8'));
    if (isInt(h?.pid) && isStr(h.command) && isStr(h.since)) return `pid ${h.pid}, ${h.command}, since ${h.since}`;
  } catch (e) {
    if (['ENOENT', 'ENOTDIR'].includes(e?.code) && !stands(path)) return null;
  }
  return 'unreadable';
}
// the lock this run took is removed while its path's own entry is the file the run created: the entry is compared with
// the descriptor the lock was created through, kept open from its create to here, so the file cannot have been freed
// and its inode number taken by another (GPT review of #193, round 20: R20-2; before, the release read the owner id in
// the file, so this run's own lock truncated or rewritten in place while it ran was read as another's and left, and
// every later run refused). What the lock holds does not decide: one another process put at the path (a lock the lead
// removed by hand while the run held it, and another run then took; a folder; a link) is left, whatever it holds, and
// so is a path that no longer leads to a folder (as lockHolder: GPT review of #193, round 12, N2). That narrows the harm
// of removing a held lock and does not close it (GPT review of #193, round 7): node:fs has no atomic compare-and-remove,
// so a lock removed and retaken between the check and the unlink is removed too. Removing a lock a run still holds is
// therefore unsupported, and the refusal says so. The descriptor is closed first. Returns null when the lock is removed,
// gone or another's, else why it may stand: { code } when its removal failed, { code, unchecked } when its entry could
// not be looked at (then it may be another's, so it is not removed)
function dropLock(path, fd) {
  let at = null;
  let unknown = null;
  try { at = entryIs(path, fd); } catch (e) { unknown = e; }
  shut(fd);
  if (unknown !== null) return { code: unknown?.code ?? 'error', unchecked: true };
  if (at !== true) return null;
  try {
    unlinkSync(path);
    return null;
  } catch (e) {
    // a removal that fails with ENOENT or ENOTDIR found nothing at the path: this run's lock is gone, and one put there
    // since is another run's, left as it is (seventh break test of #193: H5; before, one that stood after the failure
    // was named for the lead to remove, with its run in progress)
    return ['ENOENT', 'ENOTDIR'].includes(e?.code) ? null : { code: e?.code ?? 'error' };
  }
}
// a lock this run created and does not keep (its write failed, or it was taken after the wait was over): what the
// message adds when it may stand
const dropped = (left) => (left === null ? '' : left.unchecked
  ? `; ${LOCK_NAME} could not be checked (${left.code}): remove it only if no run is in progress, then run the command again`
  : `; ${LOCK_NAME} could not be removed (${left.code}): remove it, then run the command again`);
// the folders this run made for the lock (made), removed again while empty, deepest first. Only those are removed:
// makeTraceDir records a folder only when its own mkdirSync made it (GPT review of #193, round 10: the folders missing
// before a recursive make included one another run made meanwhile, which was removed). One already gone is passed over,
// and one that holds something (another run's lock or files, or what this run's command wrote) stays: it is not this
// run's to remove. The first that stands empty and still cannot be removed is returned as a clause naming it and the
// folders this run made above it, for the caller to add to its message (GPT review of #193, round 10: a removal that
// failed was silent). Emptiness is read, not inferred from the error: a folder that holds files can fail with EACCES
// before ENOTEMPTY. Ownership is by path: node:fs has no remove-only-if-it-is-this-one, so a folder another process
// removed and made again meanwhile is taken for this run's, the same limit as the lock's release
function removeMade(made) {
  const chain = [...new Set(made)].sort((x, y) => y.length - x.length);
  let stuck = null;
  for (const d of chain) {
    try {
      rmdirSync(d);
    } catch (e) {
      if (stuck !== null || ['ENOENT', 'ENOTEMPTY', 'EEXIST'].includes(e?.code)) continue;
      let empty = false;
      try { empty = readdirSync(d).length === 0; } catch { /* not known to be empty: not this run's to name */ }
      if (empty) stuck = { at: d, code: e?.code ?? 'error' };
    }
  }
  if (stuck === null) return '';
  const above = chain.filter((d) => stuck.at.startsWith(`${d}${sep}`)).pop();
  // the look found it empty once: another run may have put its lock in it since, so its removal is conditional, as the
  // folders' above it are (eighth break test of #193: H4; before, the lead was told to remove it, though another run's
  // lock could stand in it by then)
  return `${stuck.at} was made by this run and could not be removed (${stuck.code}), and was empty when it was looked at: remove it if it is still empty${above ? `, then the folders above it up to ${above}, which this run made, if they are empty` : ''}`;
}
// the trace folder for the lock, made one folder at a time from the first that is missing, so the folders this run made
// are known: one that another run made meanwhile (EEXIST) is not this run's (GPT review of #193, round 10). A link counts
// as present, even a dangling one, and is never made or removed; a path that leads to no folder (a dangling link) fails
// as the recursive make did. A folder another run removes meanwhile (ENOENT at a make or at the last look) is looked
// for again, up to three looks, as the recursive make made it again (third break test: H2: the run refused). Returns the
// folders made; a failure throws with the folders made before it (made), for the caller to remove (GPT review of #193,
// round 9: a failure after an ancestor was made left the ancestor)
function makeTraceDir(dir) {
  const present = (d) => { try { lstatSync(d); return true; } catch { return false; } };
  const made = [];
  for (let look = 1; ; look += 1) {
    const missing = [];
    for (let d = dir; !present(d) && dirname(d) !== d; d = dirname(d)) missing.unshift(d);
    try {
      for (const d of missing) {
        try {
          mkdirSync(d);
          made.push(d);
        } catch (e) {
          if (e?.code !== 'EEXIST') throw e;
        }
      }
      statSync(dir);
      return made;
    } catch (e) {
      if (e?.code === 'ENOENT' && look < 3) continue;
      throw Object.assign(new Error(`${e?.code ?? 'error'}`), { code: e?.code, made });
    }
  }
}
function withTraceLock(dir, command, fn, { waitMs = LOCK_WAIT_MS, reader = false, again = null } = {}) {
  // the folder as the commands' own paths name it (join reads '..' from the path's text, not from the disk), so the
  // folders made for the lock are the ones removeMade removes (second break test: H16: a path holding '..' made one
  // chain of folders and removed another, which stood before the run)
  const traceDir = resolve(dir);
  if (!(Number.isFinite(waitMs) && waitMs >= 0)) throw invalid('lockWaitMs must be a finite number of milliseconds, 0 or more');
  // a reader of a trace that does not exist has nothing to lock and nothing to read: fn(true) answers as for an empty
  // trace and reads nothing in it (third break test: H3: a writer that created the trace and removed it again during
  // the reader's pass left the reader answering from what it had read). A writer can create the trace meanwhile and be
  // half-way through its record, so a reader that then finds the trace reads it once more under the lock (GPT review of
  // #193, round 7). That second pass keeps the first pass's wait: its deadline, and the tries already made (waited), so
  // the reader waits no longer than its wait, and makes no try once it is over (fourth break test: H5: a trace gone
  // during the wait and back, locked, during the absent pass began the wait again). Whatever stands at the trace's path
  // counts, as for the stores (stands): one that leads to no folder is refused, below (fourth break test: H2)
  const readAbsent = (waited) => {
    let result;
    let failure = null;
    try { result = fn(true); } catch (e) { failure = e; }
    if (stands(traceDir)) {
      if (again === null) return withTraceLock(traceDir, command, fn, { waitMs, reader, again: waited });
      // the second pass found it absent too, and it stands again: the reader refuses rather than answer from that pass,
      // and reads it no third time (GPT review of #193, round 15: R15-3; the look was skipped on the second pass, so a
      // link that leads nowhere put at the path then was answered as no trace)
      let code = null;
      try { statSync(traceDir); } catch (e) { code = e?.code ?? 'error'; }
      throw notTaken(code !== null
        ? `cannot lock the trace: its folder cannot be read (${code}); nothing is read or written`
        : 'cannot lock the trace: its path stood again after this run read it as absent a second time; nothing is read or written: run the command again');
    }
    if (failure !== null) throw failure;
    return result;
  };
  // a lock not taken: the folders made for it are removed again, and one that stays is named (GPT review of #193, round
  // 10). A reader makes none
  const made = [];
  const notTaken = (message) => {
    const stuck = removeMade(made);
    return new RouterError(4, `${message}${stuck ? `; ${stuck}` : ''}`);
  };
  // a folder that cannot be made (a path through a file, a dangling link) is a lock not taken, exit 4 (second break test:
  // H5; before, an unexpected error with exit 1)
  const makeFolder = () => {
    try {
      made.push(...makeTraceDir(traceDir));
    } catch (e) {
      made.push(...(e?.made ?? []));
      throw notTaken(`cannot lock the trace: its folder cannot be made (${e?.code ?? 'error'}); nothing is read or written`);
    }
  };
  // a reader of a trace path that stands and leads to no folder (a link that leads nowhere, a link loop) refuses, as a
  // writer does: it is never read as no trace (fourth break test: H2: status answered unknown task, and the usage
  // summary no reading; the third break test's H1 for the trace itself)
  if (!existsSync(traceDir)) {
    if (reader) {
      if (!stands(traceDir)) return readAbsent({ tried: false });
      let code = 'error';
      try { statSync(traceDir); } catch (e) { code = e?.code ?? 'error'; }
      throw notTaken(`cannot lock the trace: its folder cannot be read (${code}); nothing is read or written`);
    }
    makeFolder();
  }
  const path = join(traceDir, LOCK_NAME);
  const owner = `${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const clock = () => performance.now();
  const deadline = again?.deadline ?? clock() + waitMs;
  const late = `this run's wait for ${LOCK_NAME} was over before it could take it; nothing is read or written: run the command again`;
  const held = () => {
    const holder = lockHolder(path);
    if (holder === null) return notTaken(late);
    return notTaken(`the trace is locked by another run (${LOCK_NAME}: ${holder}); nothing is read or written. Remove ${LOCK_NAME} only if no run is in progress (a run was killed): removing a lock a run still holds lets two runs write the trace. Then run the command again`);
  };
  let fd;
  for (let tries = again?.tried ? 1 : 0; ; tries += 1) {
    // the first try is made whatever the wait, so a wait of 0 takes a free lock; every later one only before the
    // deadline (GPT review of #193, round 9: a 5 ms wait whose pause took 30 ms took the lock at its next try)
    if (tries > 0 && clock() >= deadline) throw held();
    try {
      fd = openSync(path, 'wx');
    } catch (e) {
      // the folder went away while this run waited (a run that created it was refused and removed it again): a reader
      // finds no trace, as when there was none; a writer makes it again, and its next try is made only before the
      // deadline (third break test: H5: past the deadline, a wait of 0 included, it was refused as route.lock (ENOENT))
      if (e?.code === 'ENOENT') {
        if (!reader) {
          makeFolder();
          continue;
        }
        if (!stands(traceDir)) return readAbsent({ deadline, tried: true });
      }
      if (e?.code !== 'EEXIST') throw notTaken(`cannot lock the trace: ${LOCK_NAME} (${e?.code ?? 'error'}); nothing is read or written`);
      if (clock() >= deadline) throw held();
      pause(Math.max(1, Math.min(25, deadline - clock())));
      continue;
    }
    // a try that began before the deadline can end after it (the run descheduled between the check and the create: GPT
    // review of #193, round 10). A lock taken after the first try is kept only if the deadline has not passed once it is
    // taken; otherwise it is removed again, unwritten, and the run refuses as if it had not taken it
    if (tries > 0 && clock() >= deadline) throw notTaken(`${late}${dropped(dropLock(path, fd))}`);
    break;
  }
  // the lock was created and not written: it is removed again while its path names it, and one left behind is named
  // (GPT review of #193, round 7; round 20: one another run put at the path meanwhile is left). Its descriptor is kept
  // open until the release (dropLock)
  try {
    writeFileSync(fd, `${JSON.stringify({ pid: process.pid, command, since: new Date().toISOString(), owner })}\n`);
  } catch (e) {
    throw notTaken(`cannot lock the trace: ${LOCK_NAME} (${e?.code ?? 'error'}); nothing is read or written${dropped(dropLock(path, fd))}`);
  }
  // after the command, the lock is released and the folders made for it are removed when empty: one that holds what the
  // command wrote stays. A lock or a folder that stays for another reason is named
  const release = () => {
    const left = dropLock(path, fd);
    const stuck = removeMade(made);
    const note = left === null ? null : left.unchecked
      ? `${LOCK_NAME} could not be checked (${left.code}): remove it only if no run is in progress`
      : `${LOCK_NAME} could not be removed (${left.code}): remove it before the next run`;
    return [note, stuck].filter(Boolean);
  };
  let result;
  try {
    result = keepingReads(fn);
  } catch (e) {
    const notes = release();
    if (notes.length) {
      const note = `; ${notes.join('; ')}`;
      if (e instanceof RouterError) throw new RouterError(e.code, `${e.message}${note}`);
      // any other error (a file that stands, an unexpected one) names them too, through main (second break test: H11)
      if (e instanceof Error) e.lockNote = note;
    }
    throw e;
  }
  const notes = release();
  if (notes.length) throw new RouterError(4, `the command finished, but ${notes.join('; ')}`);
  return result;
}

// a ledger or usage.jsonl that stands and cannot be read (a folder of that name, no permission) is refused, exit 4, as
// an unreadable line is (GPT review of #193, round 9: a folder named ledger.jsonl was an unexpected error, exit 1). It
// stands when its own entry does (lstat), so a link that leads nowhere is refused too, not read as no ledger (third
// break test: H1: status answered unknown task, and rate rewrote the stats from no records). A path that cannot hold
// it (ENOENT, or a folder of the path is a file: ENOTDIR) is absent; any other failure is read, and refused with its code
function stands(path) {
  try {
    lstatSync(path);
    return true;
  } catch (e) {
    return !['ENOENT', 'ENOTDIR'].includes(e?.code);
  }
}
// the lock and the stores are read through a descriptor opened without blocking, and only when what it holds is a
// regular file: a read of a FIFO, a socket or a device can block with no deadline (fourth break test: H7: a FIFO at
// route.lock or ledger.jsonl made the run hang, past its wait), and a look at the path before the read leaves a gap for
// one put there meanwhile, which the descriptor does not (GPT review of #193, round 15). Opened without blocking, a
// FIFO's open does not wait for a writer, and a regular file reads the same; Windows has no FIFO at a file path, and no
// O_NONBLOCK. Returns the bytes and the file they were read from (dev, ino), for the append that follows to open that
// file (round 15: R15-4; another file with the same bytes was appended to). The bytes are those the file held when it
// was opened, read as far as the size fstat gave then: a file another process keeps writing to is not read without end
// (GPT review of #193, round 16: R16-2). Throws as openSync does; what is not a regular file with the code EISDIR (a
// folder) or NOT_A_FILE (a socket's open fails with ENXIO, which is read as that). Every file read while the lock is held
// is read here (round 17). With keep, the descriptor is kept open while the command runs (keepingReads)
const READ_ONLY = constants.O_RDONLY | (constants.O_NONBLOCK ?? 0);
const NOT_A_FILE = 'not a regular file';
function readRegular(path, keep = false) {
  const notFile = (code) => Object.assign(new Error(NOT_A_FILE), { code });
  let fd = null;
  let kept = false;
  try {
    try {
      fd = openSync(path, READ_ONLY);
    } catch (e) {
      throw e?.code === 'ENXIO' ? notFile(NOT_A_FILE) : e;
    }
    const st = fstatSync(fd, { bigint: true });
    if (!st.isFile()) throw notFile(st.isDirectory() ? 'EISDIR' : NOT_A_FILE);
    const read = { bytes: bytesOf(fd, Number(st.size)), dev: st.dev, ino: st.ino };
    if (keep && keptReads.length) {
      keptReads[keptReads.length - 1].push(fd);
      kept = true;
    }
    return read;
  } finally {
    if (fd !== null && !kept) shut(fd);
  }
}
// the descriptors of the stores a command read to append to (ledgerAt and usageAt with keep), kept open until the
// command ends: while one is open, the file it read is not freed, so no other file can take its inode number, and the
// append's comparison of the file it opens with the file read (dev, ino) compares the same file (GPT review of #193,
// round 16: R16-1; the read's descriptor was closed, a ledger removed after the read freed its inode, and a file made at
// the path then could take that number and be appended to). One list per command (withTraceLock), so a command run
// inside another keeps and closes its own; a read outside a command closes its descriptor at once
const keptReads = [];
function keepingReads(fn) {
  const kept = [];
  keptReads.push(kept);
  try {
    return fn();
  } finally {
    keptReads.splice(keptReads.lastIndexOf(kept), 1);
    for (const fd of kept) shut(fd);
  }
}
function readStore(path, name, keep) {
  try {
    return readRegular(path, keep);
  } catch (e) {
    throw new RouterError(4, `cannot read ${name} (${e?.code ?? 'error'}); refusing to read or append (${path})`);
  }
}
// a store's bytes as text: one longer than this Node's longest string cannot be read as text, and is refused as a read
// that failed (eleventh break test of #193: H3; before, Node's ERR_STRING_TOO_LONG reached main as an unexpected error,
// exit 1)
function storeText(read, path, name) {
  try {
    return read.bytes.toString('utf8');
  } catch (e) {
    throw new RouterError(4, `cannot read ${name} (${e?.code ?? 'error'}); refusing to read or append (${path})`);
  }
}
export function readLedger(traceDir = DEFAULT_TRACE) {
  return ledgerAt(traceDir).records;
}
// the ledger's records and what they were read from (read: its bytes and its file, readRegular; null when no ledger
// stood), for the append that follows to compare with the file it opens (fourth break test: H1). keep: the command
// appends to it, so its descriptor stays open until the command ends (R16-1); a read for anything else (status, a policy's
// evidence store, rate) closes it at once, so a command reading many stores holds none of them (GPT review of #193,
// round 17: R17-2; a policy citing 100 stores held 100 descriptors)
function ledgerAt(traceDir, keep = false) {
  const path = ledgerPath(traceDir);
  if (!stands(path)) return { records: [], read: null };
  const read = readStore(path, 'ledger.jsonl', keep);
  const text = storeText(read, path, 'ledger.jsonl');
  // an append onto an unterminated last line would itself write an unparseable line, repairable only by a rewrite
  // a line written by hand without its newline is a whole record; a line an append failed to finish, left after this run
  // tried to cut it off, is not one to keep, even when only its newline is missing (a file size limit or a full disk can
  // stop the write there): a newline added to it would record the command that failed. The run cannot tell the two
  // apart, so the refusal asks the lead to keep a copy and change the ledger only once it knows where the line came
  // from: from a failed append only after a command's append that wrote before it failed, as its message shows (one that
  // says nothing was appended or nothing is recorded, or no more of the ledger than that it cannot append to it, wrote
  // nothing; any other message leaves open whether it wrote, as one that says the ledger was read back as it was
  // follows an append that wrote nothing and one whose part was cut off alike), and a line whose origin is not known is
  // left as it is (second break test: H7; eighth break test of #193: H3, where the refusal said a whole last line gets
  // its newline, which changes no record; GPT review of #193, round 35: R35-1, where it said the line is removed after
  // any command that said it cannot append to the ledger, though one that wrote nothing, such as one that found the
  // ledger not as it read it, says so too; ninth break test of #193: GPT review, round 36: R36-1, where it did not say
  // that a message outside those it lists leaves open whether the command wrote)
  if (text.length && !text.endsWith('\n')) throw new RouterError(4, `ledger does not end with a newline (last line unterminated: written by hand, or part or all of a line an append failed to finish); refusing to read or append (${path}); the lead keeps a copy of the ledger and changes it only once it knows where the last line came from: a line an append failed to finish is removed, even one that reads as a whole record (an append can fail with only its newline unwritten), and can be one only after a command's append to ledger.jsonl that wrote before it failed (a command whose message says nothing was appended or nothing is recorded, or says no more of ledger.jsonl than that it cannot append to it, wrote nothing; any other message leaves open whether it wrote); a line written by hand gets the missing newline if it is a whole record, which changes no record, and is removed if it is part of one; a line whose origin is not known is left as it is`);
  const lines = text.split('\n');
  lines.pop();
  const lastSeq = new Map();
  const records = lines.map((line, i) => {
    let rec;
    try { rec = JSON.parse(line); } catch { throw new RouterError(4, `ledger line ${i + 1} is unparseable; refusing to read or append (${path})`); }
    if (nestsDeeper(rec, MAX_TRACE_JSON_DEPTH)) throw new RouterError(4, `ledger line ${i + 1} ${nestedMore(MAX_TRACE_JSON_DEPTH)}; refusing to read or append (${path})`);
    const why = validateLedgerRecord(rec);
    if (why) throw new RouterError(4, `ledger line ${i + 1} is not a §10.5 LedgerRecord (${why}); refusing to read or append`);
    const prev = lastSeq.get(rec['task-id']) ?? 0;
    if (rec.seq !== prev + 1) throw new RouterError(4, `ledger line ${i + 1}: seq ${rec.seq} for ${rec['task-id']} does not follow ${prev}; refusing to read or append`);
    lastSeq.set(rec['task-id'], rec.seq);
    return rec;
  });
  return { records, read };
}

// Holdshort Item 4 (docs/proposals/usage-windows-gate4.md, accepted upstream 2026-10-18): §10.5's null cash counters
// conform only beside counters["cash-basis"] == "estimate-only", and §10.3's null actual-spend only beside
// evidence["actual-spend-basis"] == "estimate-only". The policy's accounting.mode says whether this host is estimate-only
export const ESTIMATE_ONLY = 'estimate-only';
const estimateOnly = (policy) => policy.accounting?.mode === ESTIMATE_ONLY;

// every file route.mjs writes, checked as check_secrets.py reads it (each line) before anything of the operation is
// written: a credential-shaped line, from a value no input check covers (a calibration run's observations.json) or
// joined from clean parts, is refused and nothing is written (GPT review of #193, round 4). writes: [{ name, text }]
function checkWrites(writes) {
  for (const { name, text } of writes) {
    const classes = [...new Set(text.split('\n').flatMap(secretClassesOf))];
    if (classes.length) throw invalid(`${name} would hold a credential-shaped line (${classes.join(', ')}); nothing is written (value not shown)`);
  }
}

// every record goes through here, so every record of an estimate-only host carries the marker; decision files and
// status keep §10.5's six counters (the marker is additive to records, spec-v2 §13). Lines already in the ledger are
// never rewritten: those written before Item 4 stay unmarked. ledgerLine builds and validates the line; a caller that
// writes another file first checks both before writing either
function ledgerLine(policy, rec) {
  const marked = estimateOnly(policy) ? { ...rec, counters: { ...rec.counters, 'cash-basis': ESTIMATE_ONLY } } : rec;
  const why = validateLedgerRecord(marked);
  if (why) throw new RouterError(2, `refusing to append an invalid LedgerRecord (${why})`);
  return { marked, line: { name: 'ledger.jsonl', text: `${JSON.stringify(marked)}\n` } };
}
// an append that fails is undone where this run can undo it (GPT review of #193, round 5): the part of the line it
// wrote is cut off, and the removal of a file it created is tried, even when nothing reached it (second break test: H9).
// The path is looked at again after that removal, failed or not, and what stood there is what is said: nothing, the
// file ('stands' below: GPT review of #193, round 36: R36-2) or another entry; a removal can fail because another
// process removed the file first (tenth break test of #193: GPT review, round 37: R37-1; before, this comment said a
// removal that fails leaves the file standing). What the
// read-back and the look at the path then showed is what the error says (its left, below): the file is not said to be
// as it was, as another process may change it after them (eighth break test of #193: GPT review, round 34: R34-2;
// before, this comment said a failed append left the file as it was). Only this run's own part
// is cut: the file must still begin with all it held and everything after must be a beginning of the line, so a line
// another run appended meanwhile is never cut. Nothing is called undone unless the file, read back, is byte for byte
// what it held before the append, or absent as it was (GPT review of #193, round 9: a ledger one byte shorter was
// called restored). The append opens the file and keeps it: the bytes it held, the append, the read-back and the cut
// all go through that descriptor, so a failure is undone on the file this run appended to, and the path is removed or
// called undone only while it still names that file (GPT review of #193, a second review of round 10: F1-R10;
// matching bytes were taken for the same file, and a file another process put at the path was removed or cut). A file
// is created, by an exclusive create ('ax+'), only when the run read none, and is then this run's new one; one the run
// read is opened without creating one, so a link that leads nowhere fails the append rather than start a ledger where
// it points (third break test: H1). The error's left says what the append left: 'restored', nothing was written (what
// comes before the append failed, or the file was not what the run read); 'undone', the file read back as it was, or a
// new file absent from its path, after a write, said as what the read-back and the look showed, and to be checked, as
// another process may write the line back after them (GPT review of #193, round 33: R33-1; before, this was 'restored',
// and nothing was said to be recorded); 'whole', the file read back as it was with the whole line after it (second
// break test: H8), said as what the read-back showed, and to be checked, as another process may cut the line off after
// it (GPT review of #193, round 32: R32-1; before, the line was said to stand, and no check was asked); 'replaced', the
// path did not name the file appended to when it was looked at (its entry, for a file this run created, which a link
// put there may lead from to that file; otherwise the file it leads to), and what stood there is left as it is, said as
// what the look showed (round 32: R32-1 and R32-2's class); 'unknown', the file could not be read back, or closed after
// the line was written; 'unchecked', it was read back, but whether its path still names it could not be looked at
// (seventh break test of #193: H3); 'stands', a file this run created, read back empty, whose path named it when it was
// looked at after this run tried to remove it (GPT review of #193, round 35: R35-2; before, it was 'uncertain'); or
// 'uncertain', anything else: read back, it held neither what it held before the append nor that with the whole line,
// said as what the read-back showed, not as a cut that failed (R35-2: a cut that worked, followed by another process
// changing the file before the read-back, reads the same; before, the file was said not to have been restored), and it
// may end with part of the line, which readLedger and readUsage refuse rather than append to (H7). What comes before the
// append (its folder, the file's open and read)
// fails the same way, exit 4 (GPT review of #193, round 6), and leaves the file as it was. read is what the run read
// before it built the line (its bytes and the file they were read from, or null when none stood): the file opened must
// still be that, or nothing is appended (fourth break test: H1)
function appendWhole(path, text, read) {
  const name = basename(path);
  let fd = null;
  let created = false;
  let original = null;
  let held = null;
  try {
    mkdirSync(dirname(path), { recursive: true });
    if (read === null) {
      try {
        fd = openSync(path, 'ax+');
        created = true;
      } catch (e) {
        if (e?.code !== 'EEXIST') throw e;
      }
    } else {
      // opened without blocking, as every file is that the run reads: an open for writing waits while another process
      // holds a lease on the file (Linux, fcntl F_SETLEASE, up to /proc/sys/fs/lease-break-time), with the trace locked,
      // and fails at once instead (EAGAIN), exit 4 (GPT review of #193, round 18: R18-1). A regular file is written the
      // same with or without it; Windows has no O_NONBLOCK. The exclusive creates ('ax+' above, the lock, a decision or
      // Outcome file, a temporary file) open no file that stood, so no lease is held on what they open
      fd = openSync(path, constants.O_RDWR | constants.O_APPEND | (constants.O_NONBLOCK ?? 0));
      // only a regular file is appended to: a FIFO or a device opened in its place reads as empty and keeps no line
      // (GPT review of #193, round 15: R15-1; an empty ledger replaced by a FIFO took the line, and the command
      // succeeded with no record)
      held = fstatSync(fd, { bigint: true });
      if (!held.isFile()) throw Object.assign(new Error(NOT_A_FILE), { code: NOT_A_FILE });
      // as far as one byte past what the run read: a byte more is a change, and a file another process keeps writing
      // to is not read without end (GPT review of #193, round 16: R16-2)
      original = bytesOf(fd, read.bytes.length + 1);
    }
  } catch (e) {
    if (fd !== null) shut(fd);
    throw Object.assign(new RouterError(4, `cannot append to ${name} (${e?.code ?? 'error'})`), { left: 'restored' });
  }
  // the line's seq and checks come from what the run read (fourth break test: H1: a ledger another process
  // replaced, removed or wrote to between the read and the append, a git checkout of the committed trace, was appended
  // to, the command succeeded, and the ledger no longer read). A file is created only when the run read none, and one
  // the run read is opened without creating one (removed meanwhile, the open fails); the descriptor must hold the file
  // the run read (GPT review of #193, round 15: R15-4: another file with the same bytes was taken for it; the read's
  // descriptor is still open, so its inode number is not another's: round 16, R16-1), and what it holds, read to one
  // byte past what was read, must be what was read (R15-2: a line appended after the size was taken was not read).
  // Otherwise nothing is appended, and the file is left as it is. A change between this comparison and the write is not
  // seen: node:fs has no append-only-if-unchanged
  if (!created && (read === null || held.dev !== read.dev || held.ino !== read.ino || !original.equals(read.bytes))) {
    if (fd !== null) shut(fd);
    throw Object.assign(new RouterError(4, `cannot append to ${name}: when the append was to be made, it was not what this run read (another process created, changed or replaced it meanwhile), so nothing was appended, and it was left as it is: check it, then run the command again`), { left: 'restored' });
  }
  try {
    appendFileSync(fd, text);
  } catch (e) {
    const left = undoAppend(fd, path, created, original, Buffer.from(text));
    shut(fd);
    const why = {
      // what the read-back and the look showed, when they were made: another process may write the line back to the
      // same file after them, so a check is asked (GPT review of #193, round 33: R33-1; before, nothing was said, and the
      // decision or Outcome file was said to be removed so that nothing is recorded)
      undone: created
        ? `; nothing stood at the path of ${name}, which this run created, when it was looked at: check it before the next run`
        : `; ${name} was read back as it was before the append, and its path named the file this run appended to when it was looked at: check it before the next run`,
      // what the read-back after the cut showed: a cut that worked, followed by another process writing the line back
      // before the read-back, reads the same as a cut that failed, so the cut is said as tried (eighth break test of #193:
      // GPT review, round 34: R34-1; before, the line was said to be one that could not be cut off)
      whole: `; the whole line was written, and ${name} held it when it was read back after this run tried to cut it off: check it before the next run`,
      // what the look at the path showed, when it was made: its entry for a file this run created, which a link put
      // there may lead to; otherwise the file it leads to (GPT review of #193, round 32: R32-1 and R32-2's class; before,
      // the path was said no longer to be the file this run appended to)
      replaced: created
        ? `; the entry at the path of ${name} was not the file this run appended to when it was looked at (another process put it there meanwhile), and was left as it is: check it before the next run`
        : `; the path of ${name} did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run`,
      unknown: `; ${name} could not be read back, so what it holds is not known: check it before the next run`,
      unchecked: `; whether ${name} is still the file this run appended to could not be checked, so what it holds is not known: check it before the next run`,
      // what the read-back and the look showed: a cut that worked, followed by another process changing the file before
      // the read-back, reads the same as a cut that failed, so the undo is said not to be confirmed (GPT review of #193,
      // round 35: R35-2; before, the file was said to be one that could not be restored to what it held)
      uncertain: `; ${name} held neither what it held before the append nor that with the whole line after it when it was read back after the append failed, and its path named the file this run appended to when it was looked at, so the undo is not confirmed and it may end with part or all of the line: check it before the next run`,
      // a new file read back empty, which may end with no part of the line (R35-2; before, this was 'uncertain', said as one
      // that may end with part or all of it)
      stands: `; ${name}, which this run created, was read back empty, and its path named it when it was looked at after this run tried to remove it: check it before the next run`
    }[left];
    throw Object.assign(new RouterError(4, `cannot append to ${name} (${e?.code ?? 'error'})${why}`), { left });
  }
  // the line is written: the path must still name the file it was written to (GPT review of #193, round 12: N1; a ledger
  // another process moved aside as the line was written kept the line out of the trace, and the command succeeded). It
  // is checked once, while the descriptor is held: a change after that comes after the record, as any later change to
  // the trace does. What is compared is the file the path leads to (stat), which is what the next run reads, whether this
  // run created the file or not: a link put at the path to the same file still leads to the line (GPT review of #193,
  // round 13: R13-1; the entry itself was compared for a file this run created, and that was refused). The entry matters
  // only to an undo, which removes it (undoAppend)
  let at = null;
  let unread = null;
  try { at = names(path, fd, false); } catch (e) { unread = e; }
  try {
    closeSync(fd);
  } catch (e) {
    // the line was written through the descriptor, which a failed close releases too: nothing can be undone on that
    // file, and a close that reports a deferred write error leaves what it holds unknown
    throw Object.assign(new RouterError(4, `cannot append to ${name} (${e?.code ?? 'error'}); the line was written, but ${name} could not be closed, so what it holds is not known: check it before the next run`), { left: 'unknown' });
  }
  // the line was written to the file it was appended to, which is left as it is, and so is what stood at the path when
  // it was looked at; the decision or Outcome file is kept for the lead (writeRecorded)
  if (unread !== null) throw Object.assign(new RouterError(4, `the line was appended to ${name}, but whether ${name} is still the file this run appended to could not be read (${unread?.code ?? 'error'}): check it before the next run`), { left: 'unknown' });
  if (at !== true) throw Object.assign(new RouterError(4, `the line was appended to ${name}, but the path of ${name} did not lead to the file this run appended to when it was looked at (another process removed or replaced it meanwhile), and was left as it is: check it before the next run`), { left: 'replaced' });
}
function shut(fd) {
  try { closeSync(fd); } catch { /* the descriptor is released either way */ }
}
// the bytes a file holds, read through its descriptor from the start (the descriptor's own position is past them once
// it has appended), as far as its end or limit, whichever comes first. Each caller gives the limit it needs: the read
// before the line is built, the size the file had when it was opened; the append's comparison and an undo's read-back,
// one byte past the most the file can hold if it is unchanged, so bytes another process appended after any size was
// taken are seen (GPT review of #193, round 15: R15-2), and a file it keeps writing to is not read without end (round
// 16: R16-2; the read to the end grew with the file)
function bytesOf(fd, limit) {
  const bytes = Buffer.alloc(limit);
  let got = 0;
  while (got < limit) {
    const n = readSync(fd, bytes, got, limit - got, got);
    if (n === 0) break;
    got += n;
  }
  return bytes.subarray(0, got);
}
// whether the path names the file the descriptor holds: true, false (something else), or null (nothing stands there).
// With entry, the path's own entry is compared (lstat): an undo removes a file this run created only while its entry is
// that file. Otherwise the file the path leads to is compared (stat), through a link: a file that stood may be reached
// through one, and the check after a successful append asks what the next run reads
function names(path, fd, entry) {
  const held = fstatSync(fd, { bigint: true });
  let at;
  try {
    at = entry ? lstatSync(path, { bigint: true }) : statSync(path, { bigint: true });
  } catch (e) {
    if (e?.code === 'ENOENT') return null;
    throw e;
  }
  return at.dev === held.dev && at.ino === held.ino;
}
// names with entry, and null too when a folder of the path is now a file (ENOTDIR): nothing can stand there. Any other
// failure to look is thrown: then whether the path names the file is not known
function entryIs(path, fd) {
  try {
    return names(path, fd, true);
  } catch (e) {
    if (e?.code === 'ENOTDIR' && !stands(path)) return null;
    throw e;
  }
}
// a file this run wrote and holds open, whose path was found empty, when it was looked at or when its removal failed
// with ENOENT or ENOTDIR: that shows only that nothing stood there then. Its descriptor tells whether the file still has
// a name in any folder (its link count): with none, it is gone, and another process removed it; with one, it still has
// a directory entry, and it is not said to be gone (GPT review of #193, round 24: R24-1; before, an empty path was taken
// to mean the file was gone, and a file whose folder was moved and put back as it was removed was said to be gone while
// it stood without its ledger line). How it came to have that entry (its folder moved and put back, a second link made
// and the first removed) is not known, and is not said (GPT review of #193, round 25: R25-2)
function missing(name, fd, when) {
  let links;
  try {
    links = fstatSync(fd).nlink;
  } catch (e) {
    return { gone: false, text: `${name} was not at its path ${when}, and whether it still exists could not be checked (${e?.code ?? 'error'})` };
  }
  return links === 0
    ? { gone: true, text: `${name} is gone (another process removed it meanwhile)` }
    : { gone: false, text: `${name} was not at its path ${when}, but still has a directory entry` };
}
// a file this run wrote, held open, and has just removed from its path: that removes one name. Another process may have
// given it a second name meanwhile (at the stats' path, say), which the removal leaves, so the file is said to be removed
// again only when its descriptor shows it has no name left; with one, it still has a directory entry, and is to be
// checked (GPT review of #193, round 28: R28-1; before, it was said to be removed again whatever names it still had). A
// snapshot, as missing's
function removed(name, fd) {
  let links;
  try {
    links = fstatSync(fd).nlink;
  } catch (e) {
    return { gone: false, text: `${name} was removed from its path again, and whether it still exists could not be checked (${e?.code ?? 'error'})` };
  }
  return links === 0
    ? { gone: true, text: `${name} was removed again` }
    : { gone: false, text: `${name} was removed from its path again, but still has a directory entry` };
}
// a file this run wrote and holds open, whose path's own entry was found not to be that file: another process put
// another entry there (another file, or a link, which may lead to the file this run wrote: eighth break test of #193,
// GPT review, round 34: R34-2; before, this comment said the path named another file, which another process had put
// in its place), and may have given the file a second name first (a decision file another name in decisions/, where
// categoryMap reads every .json, without its ledger line). The descriptor tells whether it still has a name in any
// folder (its link count): with none, what the look at the path says is all, kind replaced, as before; with one, or a
// count that cannot be read, the message adds it, and the file is to be checked, kind unsure (GPT review of #193, round
// 30: R30-1; before, a replaced path asked for no check of the file this run wrote). Its text follows the clause that
// says what the look at the path found
function stillNamed(fd) {
  try {
    return fstatSync(fd).nlink === 0 ? { kind: 'replaced', text: '' }
      : { kind: 'unsure', text: ', but the file this run wrote still has a directory entry' };
  } catch (e) {
    return { kind: 'unsure', text: `, and whether the file this run wrote still has a directory entry could not be checked (${e?.code ?? 'error'})` };
  }
}
// a file this run wrote, held open, whose removal failed with an error other than ENOENT or ENOTDIR. The error says
// nothing of what stands at the path, so the path is looked at again through the descriptor, with the link count, and
// the message says what that shows (GPT review of #193, round 29: R29-1; before, the look made before the removal was
// taken to hold after it, and the lead was told to remove the file, though it could have a second name, at the stats'
// path say, which removing its path would leave). kind is own only where the path still names the file and it has no
// other name: only then is the lead told to remove it. Otherwise it is replaced (another entry at the path), gone (the
// path empty and no name left), or unsure (a look that failed, or a name left elsewhere). Where another entry is at
// the path, the link count still says whether the file this run wrote has a name left (stillNamed: GPT review of #193,
// round 30: R30-1). Where the path named the file when looked at, but the count then read is 0, the two looks disagree
// (another process removed it between them): neither is taken for the other, and the path is left to be checked (R30-2;
// before, the file was said to have another directory entry besides its path). Each text says what each look showed,
// when it was made: the two are not one state, as another process may move the file, put another at its path or give
// it a second name between them. A path that named the file and a count of 1 read after it are kind own, but the lead
// is told to remove the file only if its path still names it with no other name, and otherwise to check it (IF_OURS;
// GPT review of #193, round 31: R31-1; before, the two were taken for one state, the lead was told to remove the file
// though another could stand at its path by then, and a count above 1 was said to be a name besides its path). An entry
// at the path that is not the file this run wrote is said to be so when it was looked at: it may lead to that file (a
// link), and is not said to replace it (GPT review of #193, round 33: R33-2's class)
function unremoved(name, path, fd, code) {
  const failed = `${name} could not be removed (${code})`;
  const named = 'its path named the file this run wrote when it was looked at';
  const counted = 'when its link count was then read';
  let at;
  try {
    at = entryIs(path, fd);
  } catch (e) {
    return { kind: 'unsure', text: `${failed}, and whether it is still the file this run wrote could not then be checked (${e?.code ?? 'error'})` };
  }
  if (at === false) {
    const s = stillNamed(fd);
    return { kind: s.kind, text: `${failed}, and the entry at its path was not the file this run wrote when it was looked at (another process put it there meanwhile)${s.text}` };
  }
  let links;
  try {
    links = fstatSync(fd).nlink;
  } catch (e) {
    return { kind: 'unsure', text: at === null
      ? `${failed}, and its path held nothing when it was looked at, and whether the file still exists could not then be checked (${e?.code ?? 'error'})`
      : `${failed}, and ${named}, and whether the file had another directory entry could not then be checked (${e?.code ?? 'error'})` };
  }
  if (at === null) {
    return links === 0 ? { kind: 'gone', text: `${failed}, but its path held nothing when it was looked at, and the file had no name left ${counted}` }
      : { kind: 'unsure', text: `${failed}, and its path held nothing when it was looked at, but the file had a directory entry ${counted}` };
  }
  if (links === 0) return { kind: 'unsure', text: `${failed}, and ${named}, but the file had no name left ${counted}` };
  return links === 1 ? { kind: 'own', text: `${failed}, and ${named}, and the file had one directory entry ${counted}` }
    : { kind: 'unsure', text: `${failed}, and ${named}, and the file had more than one directory entry ${counted}` };
}
// the condition on which the lead is told to remove a file this run wrote: what the run saw of it holds only when it
// looked, so the lead looks again before removing (GPT review of #193, round 31: R31-1)
const IF_OURS = 'if its path still names the file this run wrote, with no other name,';
function undoAppend(fd, path, created, original, line) {
  const base = original ?? Buffer.alloc(0);
  // the most the file can hold is what it held with the whole line after it: one byte past that is another's
  const limit = base.length + line.length + 1;
  let cur;
  try {
    cur = bytesOf(fd, limit);
    const own = cur.length > base.length && cur.subarray(0, base.length).equals(base)
      && line.subarray(0, cur.length - base.length).equals(cur.subarray(base.length));
    if (own) {
      try { ftruncateSync(fd, base.length); } catch { /* read back below */ }
      cur = bytesOf(fd, limit);
    }
  } catch {
    return 'unknown';
  }
  try {
    const at = names(path, fd, created);
    // the path did not name this file when it was looked at: what stood there is another's, left as it is. A new file
    // whose path named nothing then was absent when looked at. What follows a write is 'undone', said as what the
    // read-back and the look showed when they were made, not 'restored': another process may write the line back to
    // the same file after them (GPT review of #193, round 33: R33-1)
    if (at !== true) return created && at === null ? 'undone' : 'replaced';
    if (cur.equals(base)) {
      if (!created) return 'undone';
      // this run's new file, empty again: its removal is tried while the path still names it, and the path is looked at
      // again after it, failed or not: nothing there is 'undone', the file 'stands' (ninth break test of #193: GPT
      // review, round 36: R36-2; before, this comment said it was removed), another entry 'replaced'. A removal that
      // fails need not leave the file standing: another process may have removed it first (tenth break test of #193:
      // GPT review, round 37: R37-1; before, this comment said it did). node:fs has no remove-only-if-it-is-this-one, so
      // a file put at the path between that check and the removal is removed too (the lock's limit)
      try { unlinkSync(path); } catch { /* read back below */ }
      const after = names(path, fd, true);
      return after === null ? 'undone' : after === true ? 'stands' : 'replaced';
    }
    return cur.equals(Buffer.concat([base, line])) ? 'whole' : 'uncertain';
  } catch {
    // the file was read back; the look at its path failed (seventh break test of #193: H3; before, this was named as a
    // read-back that failed)
    return 'unchecked';
  }
}
function appendLine(traceDir, line, read) {
  appendWhole(ledgerPath(traceDir), line.text, read);
}
// a new file is written whole or not at all (GPT review of #193, round 5: the same class as a failed append, met on a
// file's own write, such as a full disk or a file size limit). It is created with 'wx', so it is this run's own, and a
// write or close that fails after the create removes it again. EEXIST (a file already stands there) is thrown as it
// is, and main refuses to overwrite; any other failure of the create is exit 4 (second break test: H5; before, an
// unexpected error with exit 1). A removal that fails is named with the write's failure, and the path is looked at again:
// the lead is told to remove the file only where it was still this run's there, with no other name, and is otherwise told
// what the look found and asked to check (unremoved; GPT review of #193, round 29: R29-1). Even then the lead removes it
// only on finding it so again, and otherwise checks it (unsure), as the look holds only when it was made (IF_OURS; GPT
// review of #193, round 31: R31-1). The file written is held: a
// read-only descriptor on it is returned, opened before the one it was written through is closed, so it holds that
// file, and its inode number cannot be another's while it is open; one that cannot be opened fails the write (fifth
// break test of #193: H2), and the caller closes it. After a failure the file is removed only while the path's own
// entry is the file created, looked at before the descriptor it was written through is closed, so the file cannot have
// been freed and its number taken by another (GPT review of #193, round 20: R20-1; before, a hold that could not be
// opened, such as on a link put at the path that leads nowhere, and a write or close that failed, removed the path
// whatever stood there). One another process put at the path is left as it is, one it removed is said to be gone, and
// one that cannot be looked at is left and named. A path found empty, by the look or the removal, is said to be gone only
// when the file written has no name left (missing; GPT review of #193, round 24: R24-1), and the part written, once this
// run has removed it from its path, is said to be removed again only then too: another process may have given it a
// second name, and then it still has a directory entry (removed; GPT review of #193, round 28: R28-1). Between that look
// and the removal, a file put at the path is removed too (node:fs has no remove-only-if-it-is-this-one; the lock's
// limit). The same look decides a write that succeeded:
// it stands only if the path's own entry is the file written when it is looked at, and otherwise it fails as above, the
// file left as it is or said to be gone (GPT review of #193, round 21: R21-1; the look was not read on success, so a
// decision or Outcome file removed, replaced or not looked at after its write was recorded all the same). The look is
// made once: a file removed or replaced after it, as its ledger line is appended, is recorded all the same, as after any
// later change to the trace (sixth break test of #193: H1; the README said it was recorded only while its path named it).
// unchanged says what this run did not change. check says what the lead is to check where the file written was not
// found at its path as this run's: unsure where its path could not be looked at, or it still has a directory entry (at
// its path or, once removed from it, elsewhere: R28-1);
// replaced where another entry is at its path and the file written has no name left (one it still has, or a count
// that cannot be read, is unsure: stillNamed, GPT review of #193, round 30: R30-1); gone where it has no name left. A
// decision or Outcome file asks for
// itself to be checked where it may stand elsewhere, and for nothing more (KEEP_FILE). rate's copy asks for the stats
// too, as it may stand at their path (GPT review of #193, round 27: R27-1; before, a copy replaced or gone asked for no
// check, and one that could not be looked at or still had a directory entry only for itself)
const REPLACED = Symbol('replaced');
const KEEP_FILE = { unsure: 'check it before the next run', replaced: null, gone: null };
const asked = (what) => (what === null ? '' : `: ${what}`);
function writeNew(name, path, text, unchanged, check = KEEP_FILE) {
  let fd;
  try {
    fd = openSync(path, 'wx');
  } catch (e) {
    if (e?.code === 'EEXIST') throw e;
    throw new RouterError(4, `cannot write ${name} (${e?.code ?? 'error'}); it was not created, so ${unchanged}`);
  }
  let failure = null;
  let held = null;
  try { writeFileSync(fd, text); } catch (e) { failure = e; }
  if (failure === null) {
    try {
      held = openSync(path, READ_ONLY);
      const a = fstatSync(fd, { bigint: true });
      const b = fstatSync(held, { bigint: true });
      if (a.dev !== b.dev || a.ino !== b.ino) failure = REPLACED;
    } catch (e) {
      failure = e;
    }
  }
  // looked at on success too: the close can fail, and the file written is this run's only while its path names it
  let at = null;
  let unknown = null;
  try { at = entryIs(path, fd); } catch (e) { unknown = e; }
  // a write that has already failed keeps the descriptor it was written through open to the end: its close cannot change
  // the outcome, and it is the descriptor on the file written when the path is found empty (GPT review of #193, round 24:
  // R24-1). Otherwise the close is part of the write, and held is that descriptor
  const failedBefore = failure !== null;
  if (!failedBefore) {
    try { closeSync(fd); } catch (e) { failure = e; }
  }
  if (failure === null && at === true) return held;
  const on = failedBefore ? fd : held;
  try {
    const head = failure === REPLACED ? `cannot write ${name}: another process replaced it as it was written`
      : failure === null ? `cannot write ${name}` : `cannot write ${name} (${failure?.code ?? 'error'})`;
    if (unknown !== null) throw new RouterError(4, `${head}; whether ${name} is still the file this run created could not be checked (${unknown?.code ?? 'error'}), so it is left as it is and ${unchanged}${asked(check.unsure)}`);
    if (at === false) {
      // the file written may still have a name elsewhere: the descriptor's link count says (stillNamed: R30-1)
      const s = stillNamed(on);
      // the entry at the path is not the file it may lead to (a link put there): said as what the look showed, when it was
      // made (GPT review of #193, round 33: R33-2; before, another process was said to have replaced it, though the path
      // could still lead to the file this run wrote)
      throw new RouterError(4, `${head}${failure === REPLACED ? '' : `; the entry at the path of ${name} was not the file this run wrote when it was looked at (another process put it there meanwhile)`}, so it is left as it is and ${unchanged}${s.text}${asked(check[s.kind])}`);
    }
    if (at === null) {
      const m = missing('it', on, 'when it was looked at');
      throw new RouterError(4, m.gone ? `${head}; ${m.text}, so ${unchanged}${asked(check.gone)}` : `${head}; ${m.text}, so it is left as it is and ${unchanged}${asked(check.unsure)}`);
    }
    try {
      unlinkSync(path);
    } catch (r) {
      // nothing stood at the path: the file written is gone only if it has no name left; one put there since is
      // another's, left as it is (seventh break test of #193: H2, as writeRecorded; GPT review of #193, round 24: R24-1)
      if (['ENOENT', 'ENOTDIR'].includes(r?.code)) {
        const m = missing('it', on, `when it was to be removed (${r.code})`);
        throw new RouterError(4, m.gone ? `${head}; ${m.text}, so ${unchanged}${asked(check.gone)}` : `${head}; ${m.text}, so the part written was not removed and ${unchanged}${asked(check.unsure)}`);
      }
      // looked at again: named for removal only where it is still this run's at its path, with no other name (R29-1)
      const u = unremoved('the part written', path, on, r?.code ?? 'error');
      if (u.kind === 'own') throw new RouterError(4, `${head}; ${u.text}: ${IF_OURS} remove it, then run the command again; otherwise ${check.unsure}`);
      throw new RouterError(4, u.kind === 'gone' ? `${head}; ${u.text}, so ${unchanged}${asked(check.gone)}`
        : `${head}; ${u.text}, so it is left as it is and ${unchanged}${asked(check[u.kind])}`);
    }
    // removed from its path: the part written is removed again only if it has no name left (R28-1)
    const r = removed('the part written', on);
    throw new RouterError(4, r.gone ? `${head}; ${r.text}, so ${unchanged}` : `${head}; ${r.text}, and ${unchanged}${asked(check.unsure)}`);
  } finally {
    if (failedBefore) shut(fd);
    if (held !== null) shut(held);
  }
}
// a file rewritten whole (qualification-stats.json) is written beside it and renamed over it, so a failed write does
// not replace the old file. The copy is held from its write (writeNew), and renamed, or removed after a failed rename,
// only while its path names it (GPT review of #193, round 20: R20-1's class; before, the copy's path was renamed or
// removed whatever stood there). A copy another process put at the path is left as it is, one it removed is gone; one
// put there between that look and the rename or the removal is renamed or removed too (the lock's limit). A rename that
// reports a failure may have taken effect all the same, so after every failed rename the stats are looked at through the
// copy's descriptor before the message speaks of them, and the message says what that look shows: the copy this run
// wrote, another entry, nothing, or a look that failed. They are never said to be as they were (seventh break test of
// #193: R23-2; GPT review of #193, round 24: R24-2, and round 25: R25-1; before, a copy found at its own path again was
// taken to show the rename had not taken effect, though another process could have moved it back from the stats' path).
// A copy that no longer stands at its own path is left as it is; one that does is removed, as before. A path found empty
// is said to be gone only when the copy has no name left (missing: R24-1), and a copy removed from its own path to be
// removed again only then too (removed: R28-1); a copy whose removal fails otherwise is looked at again, and named for
// removal only where it was still this run's at its path, with no other name (unremoved: R29-1), and then for the lead
// to remove only on finding it so again (IF_OURS; GPT review of #193, round 31: R31-1). The entry at the stats' path, or
// at the copy's, is said to be or not to be the copy when it was looked at: one that is not may lead to it (a link put
// there), and is not taken for it (GPT review of #193, round 32: R32-2; before, the path was said not to be the copy)
function replaceWhole(path, text) {
  const name = basename(path);
  const tmp = `${path}.${process.pid}.tmp`;
  const copy = basename(tmp);
  // a failed write of the copy says only that this run did not replace the stats: another process may have (GPT review
  // of #193, round 26: R26-2; before, "is as it was"). Where the copy was not found at its path as this run's, it may
  // stand at the stats' path, so both are to be checked (R27-1)
  const held = writeNew(copy, tmp, text, `${name} was not replaced by this run`,
    { unsure: 'check them before the next run', replaced: 'check them before the next run', gone: `check ${name} before the next run` });
  // null when the copy is this run's, else why it is not renamed or removed
  const notOurs = () => {
    let at;
    try {
      at = entryIs(tmp, held);
    } catch (r) {
      return `whether ${copy} is still the copy this run wrote could not be checked (${r?.code ?? 'error'}), so it is left as it is`;
    }
    if (at === null) {
      const m = missing(copy, held, 'when it was looked at');
      return m.gone ? m.text : `${m.text}, so it is left as it is`;
    }
    return at ? null : `the entry at the path of ${copy} was not the copy this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is`;
  };
  try {
    const before = notOurs();
    // no rename was made: the message says so, not that the stats are as they were, which another process may have
    // changed, the copy included (GPT review of #193, round 26: R26-2)
    if (before !== null) throw new RouterError(4, `cannot replace ${name}: ${before}, and ${name} was not replaced by this run: check them before the next run`);
    try {
      renameSync(tmp, path);
    } catch (e) {
      const failed = `cannot replace ${name} (${e?.code ?? 'error'})`;
      const after = notOurs();
      // the stats are looked at through the copy's descriptor after every failed rename, before the message speaks of
      // them: the copy at its own path again does not show the rename did not take effect (GPT review of #193, round 25:
      // R25-1; before, they were then said to be as they were). What the look finds is said, not which process put it
      // there (R25-1: before, the copy found there was said to show the rename took effect)
      let into;
      let unseen = null;
      try { into = entryIs(path, held); } catch (r) { unseen = r; }
      const seen = unseen !== null ? `whether the entry at the path of ${name} was the copy this run wrote could not be checked (${unseen?.code ?? 'error'})`
        : into === true ? `the entry at the path of ${name} was the copy this run wrote when it was looked at`
          : into === false ? `the entry at the path of ${name} was not the copy this run wrote when it was looked at` : `${name} was absent when it was looked at`;
      // what the looks show of the rename, said the same way on every branch: "but" only where the stats were found to be
      // the copy this run wrote; otherwise whether the rename took effect is not known (GPT review of #193, round 27:
      // R27-2; before, the branch that removes the copy did not say so)
      const outcome = into === true ? `${failed}, but ${seen}` : `${failed}, and whether the rename took effect is not known: ${seen}`;
      if (after !== null) {
        // the copy is not this run's at its own path, or cannot be looked at: it is left as it is, and the message says
        // what both looks found (seventh break test of #193: R23-2, the sixth's H6; GPT review of #193, round 24: R24-2,
        // and round 26: R26-1; before, when the stats were the copy, or could not be looked at, what the copy's own look found
        // was left out)
        throw new RouterError(4, `${outcome}, and ${after}: check them before the next run`);
      }
      // the copy is this run's at its own path: it is removed, as before, and the message says what the look at the
      // stats found (R25-1)
      try {
        unlinkSync(tmp);
      } catch (r) {
        // nothing stood at the copy's path: it is gone only if it has no name left; one put there since is another's
        // (seventh break test of #193: H2, as writeRecorded; GPT review of #193, round 24: R24-1)
        if (!['ENOENT', 'ENOTDIR'].includes(r?.code)) {
          // looked at again: named for removal only where it is still this run's at its path, with no other name (R29-1)
          const u = unremoved(copy, tmp, held, r?.code ?? 'error');
          throw new RouterError(4, u.kind === 'own' ? `${outcome}, and ${u.text}: ${IF_OURS} remove it, and check ${name} before the next run; otherwise check them before the next run`
            : u.kind === 'gone' ? `${outcome}, and ${u.text}: check ${name} before the next run`
              : `${outcome}, and ${u.text}, so it is left as it is: check them before the next run`);
        }
        const m = missing(copy, held, `when it was to be removed (${r.code})`);
        throw new RouterError(4, m.gone ? `${outcome}, and ${m.text}: check ${name} before the next run`
          : `${outcome}, and ${m.text}, so it was not removed: check them before the next run`);
      }
      // removed from its own path: the copy is removed again only if it has no name left (R28-1)
      const r = removed(copy, held);
      throw new RouterError(4, `${outcome}, and ${r.text}: check ${r.gone ? name : 'them'} before the next run`);
    }
  } finally {
    shut(held);
  }
}
// a decision or an Outcome file and its ledger line are one record: the file is created, then its line appended. When
// the append fails and the ledger was read back as it was, the file is removed again, so that no file stands without
// its line and the same command can run again (GPT review of #193, round 5). Where the append wrote before it failed,
// that is what the read-back and the look at the ledger's path showed when they were made: another process may write
// the line back to the same file after them, so the message says what they showed and asks for the ledger to be
// checked, and does not say that nothing is recorded (GPT review of #193, round 33: R33-1). The file is created with
// 'wx', so it is this run's own, and it is removed only while its path still names that file (the descriptor writeNew
// keeps on it): one another process removed meanwhile is gone, said so, and one it put at the path is left as it is
// (fifth break test of #193: H2; before, the path was removed whatever it named, and a file already gone was named as
// one that stands). Between that check and the removal, a file put at the path is removed too (node:fs has no
// remove-only-if-it-is-this-one; the lock's limit). A removal that fails is named with the append's failure, and the
// path is looked at again: the file is named for removal only where it was still this run's there, with no other name
// (unremoved; GPT review of #193, round 29: R29-1), and then for the lead to remove only on finding it so again
// (IF_OURS; round 31: R31-1), and, after an append that wrote, only where no whole line of the ledger records it
// (R33-1). The file is removed only when the ledger was read back as it was (GPT review of #193, round 9: a whole line
// that could not be cut off left a record whose file was removed, or which the lead was told to remove). When the
// ledger held the whole line when it was read back, the file is kept for that line, and both are to be checked: the
// message says what the read-back and the look at the file's path showed, not that the record stands, as another
// process may cut the line off after the read-back (GPT review of #193, round 32: R32-1). When the ledger held neither
// what it held nor that with the whole line when it was read back, or could not be read back, or a new ledger stood
// after this run tried to remove it (GPT review of #193, round 35: R35-2), the file is kept for the lead, who removes it only if its path still names the file this run
// wrote, with no other name, and no whole line of the ledger records it, and otherwise checks it (IF_OURS: R31-1's
// class; before, the look made by this run was taken to hold, and a second name was not spoken of). Whatever the append
// left, the file is looked at first: one another process removed is said to be gone, one it put at the path is left as
// it is and not named for removal, and one whose path cannot be looked at is left, to be checked (sixth break test of
// #193: H2). A file this run removed is said to be removed again only when it then has no name left; one another
// process gave a second name meanwhile still has a directory entry, to be checked (removed; GPT review of #193, round
// 28: R28-1). One at whose path another process put another entry is said to still have a directory entry, to be
// checked, where its link count shows one or cannot be read: it may stand under another name without its line
// (stillNamed; GPT review of #193, round 30: R30-1). The entry at its path is then said not to be the file this run
// wrote, which it may lead to (a link), and the whole line this run wrote is said to be without that file only where
// the file has no name left (GPT review of #193, round 31: R31-2)
function writeRecorded(name, path, text, traceDir, line, read) {
  try {
    mkdirSync(dirname(path), { recursive: true });
  } catch (e) {
    throw new RouterError(4, `cannot write ${name} (${e?.code ?? 'error'}): its folder cannot be made, so nothing is recorded`);
  }
  const held = writeNew(name, path, text, 'nothing is recorded');
  try {
    appendLine(traceDir, line, read);
  } catch (e) {
    const failed = e instanceof RouterError ? e.message : `cannot append to ledger.jsonl (${e?.code ?? 'error'})`;
    // the file is removed after an append that wrote nothing ('restored') and after one undone ('undone'), but only the
    // first is said to leave nothing recorded: after an undo, the ledger was read back without the line, and another
    // process may have written it back since, so the append's message asks for the ledger to be checked (GPT review of
    // #193, round 33: R33-1; before, nothing was said to be recorded after either)
    const restored = e?.left === 'restored' || e?.left === 'undone';
    const none = e?.left === 'restored';
    const whole = e?.left === 'whole';
    // looked at through held whatever the append left, before anything is said of the file (sixth break test of #193: H2;
    // before, only after a restored append: after any other, a file another process removed was said to be kept, and one
    // it put at the path was named for the lead to remove, as was one whose look failed after a restored append)
    let at;
    try {
      at = entryIs(path, held);
    } catch (r) {
      throw new RouterError(4, `${failed}; whether ${name} is still the file this run wrote could not be checked (${r?.code ?? 'error'}), so it is left as it is${none ? ' and nothing is recorded' : ''}: check it before the next run`);
    }
    // removed only while the path names it (GPT review of #193, round 20: R20-3; a file already gone was looked for again)
    if (at === null) {
      const m = missing(name, held, 'when it was looked at');
      throw new RouterError(4, m.gone
        ? `${failed}; ${m.text}${none ? ', so nothing is recorded' : whole ? ', so the line this run wrote is without it' : ''}`
        : `${failed}; ${m.text}, so it is left as it is${none ? ' and nothing is recorded' : ''}: check it before the next run`);
    }
    if (at === false) {
      // the file this run wrote may still have a name elsewhere, without its line: the link count says (stillNamed: R30-1)
      const s = stillNamed(held);
      // the entry at the path is not the file it may lead to (a link put there): the line this run wrote is said to be
      // without the file this run wrote only where that file has no name left (GPT review of #193, round 31: R31-2), and
      // what the read-back showed of the line is said once, in failed (round 32: R32-1)
      throw new RouterError(4, `${failed}; the entry at the path of ${name} was not the file this run wrote when it was looked at (another process put it there meanwhile), so it is left as it is${none ? ' and nothing is recorded' : whole && s.kind === 'replaced' ? ', and the file this run wrote had no name left when its link count was then read, so the line this run wrote is without it' : ''}${s.text}${s.kind === 'replaced' ? '' : ': check it before the next run'}`);
    }
    // the ledger held the whole line when it was read back, and the path named the file when it was looked at: both are
    // said as what they showed then, and the file is kept for that line, to be checked with it (GPT review of #193, round
    // 32: R32-1; before, the line was said to stand and the file to be kept with it, with no check, though another process
    // could cut the line off after the read-back)
    if (whole) throw new RouterError(4, `${failed}; ${name} is kept for that line, and its path named the file this run wrote when it was looked at: check it before the next run`);
    if (!restored) throw new RouterError(4, `${failed}; ${name} is kept: ${IF_OURS} remove it only if no whole line of ledger.jsonl records it; otherwise check it before the next run`);
    try {
      unlinkSync(path);
    } catch (r) {
      // a removal that fails with ENOENT or ENOTDIR found nothing at the path: a file put there since is another's, left
      // as it is (seventh break test of #193: H2; before, one that stood after the failure was named as this run's, for
      // the lead to remove), and this run's file is gone only if it has no name left (GPT review of #193, round 24: R24-1)
      if (['ENOENT', 'ENOTDIR'].includes(r?.code)) {
        const m = missing(name, held, `when it was to be removed (${r.code})`);
        throw new RouterError(4, m.gone ? `${failed}; ${m.text}${none ? ', so nothing is recorded' : ''}` : `${failed}; ${m.text}, so it was not removed${none ? ' and nothing is recorded' : ''}: check it before the next run`);
      }
      // looked at again: named for removal, on the lead's own look (IF_OURS: R31-1), only where it was still this run's at
      // its path, with no other name (R29-1)
      const u = unremoved(name, path, held, r?.code ?? 'error');
      // after an undo, the lead removes it only if no whole line of the ledger records it (R33-1)
      if (u.kind === 'own') throw new RouterError(4, none ? `${failed}; ${u.text}, so nothing is recorded: ${IF_OURS} remove it, then run the command again; otherwise check it before the next run`
        : `${failed}; ${u.text}: ${IF_OURS} remove it only if no whole line of ledger.jsonl records it, then run the command again; otherwise check it before the next run`);
      const nothing = none ? ' and nothing is recorded' : '';
      throw new RouterError(4, u.kind === 'gone' ? `${failed}; ${u.text}${none ? ', so nothing is recorded' : ''}`
        : u.kind === 'replaced' ? `${failed}; ${u.text}, so it is left as it is${nothing}`
          : `${failed}; ${u.text}, so it is left as it is${nothing}: check it before the next run`);
    }
    // removed from its path: the file is removed again only if it has no name left (R28-1)
    const r = removed(name, held);
    throw new RouterError(4, r.gone ? `${failed}; ${r.text}${none ? ', so nothing is recorded' : ''}` : `${failed}; ${r.text}${none ? ', and nothing is recorded' : ''}: check it before the next run`);
  } finally {
    shut(held);
  }
}
function appendRecord(traceDir, policy, rec, read) {
  const { marked, line } = ledgerLine(policy, rec);
  checkWrites([line]);
  appendLine(traceDir, line, read);
  return marked;
}

const isDeviation = (r) => r.deviation === true || /^host deviation/.test(r.detail);

// ---------------------------------------------------------------------------------------------
// usage windows: the subscription's rolling limits (rate_limit_event -> rate_limit_info.unifiedWindows), pasted by
// the lead into trace/usage.jsonl (append-only, separate from the ledger) and projected in Gate 4
// ---------------------------------------------------------------------------------------------
const usagePath = (traceDir) => join(traceDir, 'usage.jsonl');
const USAGE_REFRESH = 'refresh with route.mjs usage';
const minutesOf = (ms) => Math.round(ms / 600) / 100;
// the whole milliseconds in reading-max-age-minutes, rounded down, counted exactly from the number as written, so Gate 4
// and the usage summary compare a reading's age (whole milliseconds) with the limit itself (GPT review of #193, round 48:
// R48-5): 8.333333333333333e-5 * 60000 is 5 as a double, though the limit is 4.9999999999999998 ms, so a reading 5 ms
// old passed as fresh. Infinity past the range a time is read in, which no age reaches
function maxAgeMs(cfg) {
  const ms = scaledFloor(cfg['reading-max-age-minutes'], 60000n);
  return ms > BigInt(LAST_ISO_MS - FIRST_ISO_MS) ? Infinity : Number(ms);
}
// a reading's age as shown beside reading-max-age-minutes: in minutes at 2 decimals, and in milliseconds as well when the
// minutes shown would compare with the maximum otherwise than the age does: a reading 5 ms old against
// 8.333333333333333e-5 min (4 ms) was refused as "age 0 min > 0.00008333333333333333" (GPT review of #193, round 49: R49-6)
function ageText(age, cfg) {
  const min = minutesOf(age);
  return (min > cfg['reading-max-age-minutes']) === (age > maxAgeMs(cfg)) ? `${min} min` : `${min} min (${age} ms)`;
}

function usageConfig(policy) {
  const u = policy['usage-windows'];
  if (u === undefined) throw invalid('usage windows are not configured in the policy (no usage-windows block)');
  return u;
}

export function readUsage(traceDir = DEFAULT_TRACE) {
  return usageAt(traceDir).readings;
}
// a usage reading as recordUsage writes it: a ts, and per window a utilization, a finite number in [0, 1] (JSON reads 1e309
// as Infinity, and the headroom derived from it was written as null: R44-1), and a resets-at. usageAt reads usage.jsonl by
// it, and computeDecision the readings it is given (F12)
const usageRecord = (rec) => Boolean(rec) && isoMs(rec.ts) !== null && Boolean(rec.windows) && typeof rec.windows === 'object'
  && Object.values(rec.windows).every((w) => w && Number.isFinite(w.utilization) && w.utilization >= 0 && w.utilization <= 1 && isoMs(w['resets-at']) !== null);

// as ledgerAt, for usage.jsonl
function usageAt(traceDir, keep = false) {
  const path = usagePath(traceDir);
  if (!stands(path)) return { readings: [], read: null };
  const read = readStore(path, 'usage.jsonl', keep);
  const text = storeText(read, path, 'usage.jsonl');
  if (text.length && !text.endsWith('\n')) throw new RouterError(4, `usage.jsonl does not end with a newline (last line unterminated); refusing to read or append (${path})`);
  const lines = text.split('\n');
  lines.pop();
  const readings = lines.map((line, i) => {
    let rec;
    try { rec = JSON.parse(line); } catch { throw new RouterError(4, `usage.jsonl line ${i + 1} is unparseable; refusing to read or append (${path})`); }
    if (nestsDeeper(rec, MAX_TRACE_JSON_DEPTH)) throw new RouterError(4, `usage.jsonl line ${i + 1} ${nestedMore(MAX_TRACE_JSON_DEPTH)}; refusing to read or append (${path})`);
    if (!usageRecord(rec)) throw new RouterError(4, `usage.jsonl line ${i + 1} is not a usage reading; refusing to read or append (${path})`);
    return rec;
  });
  return { readings, read };
}

// the three accepted forms: rate_limit_info, its bare unifiedWindows, or { windows: { <w>: { utilization, resets-at } }, note }
function normaliseReading(raw, cfg, ts) {
  const fail = (m) => { throw invalid(`invalid usage reading: ${m}`); };
  const isObj = (v) => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
  if (!isObj(raw)) fail('expected rate_limit_info, its unifiedWindows, or { windows: { <name>: { utilization, resets-at } } }');
  let src = raw;
  let note = null;
  if (isObj(raw.unifiedWindows)) src = raw.unifiedWindows;
  else if (isObj(raw.windows)) { src = raw.windows; note = isStr(raw.note) ? raw.note : null; }
  const tsMs = isoMs(ts);
  const windows = {};
  // only the windows the policy names are recorded: the policy decides which windows bind. The policy may name a window
  // like a member of Object.prototype: it is read and recorded as an entry of its own (GPT review of #193, round 40:
  // R40-2; before, a window "__proto__" was recorded as the prototype of the windows, so usage.jsonl had no such window)
  for (const [name, w] of Object.entries(cfg.windows)) {
    const e = ownValue(src, name);
    if (!isObj(e)) fail(`window ${name} (named in the policy) is missing`);
    const u = e.utilization;
    if (!(typeof u === 'number' && Number.isFinite(u) && u >= 0 && u <= 1)) fail(`${name} utilization ${JSON.stringify(u)} is not a number in [0, 1]`);
    // the form is chosen once, and that form is checked, named and written (GPT review of #193, round 45: R45-4): the time
    // was named and written by isoOf whenever resetsAt was a number, though read from resets-at when that number was 0 or
    // less, so "9999-12-31T23:59:59-01:00" beside resetsAt 0 was written as "+010000-01-01T00:59:59Z", which usage.jsonl
    // cannot be read back in (exit 4 on every later read), and a resets-at too far out was named as "0 (epoch seconds)"
    let rMs = null;
    // a resetsAt past a double's range (JSON reads 1e309 as Infinity) is a number above 0 that is no time: it was passed
    // over for resets-at when one was given, the reading recorded from the other form, and named only as resets-at when
    // none was (thirteenth break test of #193: H13)
    if (e.resetsAt === Infinity) fail(`${name} resetsAt ${e.resetsAt} is not a finite number of epoch seconds (JSON reads a number past a double's range, such as 1e309, as Infinity)`);
    const seconds = typeof e.resetsAt === 'number' && Number.isFinite(e.resetsAt) && e.resetsAt > 0;
    // at the millisecond isoOf writes, which drops a fraction of one (R45-5): 1792263600.0005 was checked as after the
    // reading ts 2026-10-17T19:00:00Z and recorded equal to it. The milliseconds are counted exactly from the number as
    // written (GPT review of #193, round 48: R48-4): 1.001 * 1000 is 1000.9999999999999 as doubles, so 1.001 s was
    // stored as 1970-01-01T00:00:01Z. A number past a double's range is refused above (H13)
    if (seconds) rMs = Number(scaledFloor(e.resetsAt, 1000n));
    else if (isoMs(e['resets-at']) !== null) rMs = isoMs(e['resets-at']);
    if (rMs === null) fail(`${name} resets-at missing or not a time (resetsAt in epoch seconds, or resets-at ${ISO_TIME})`);
    const shown = seconds ? `${e.resetsAt} (epoch seconds)` : e['resets-at'];
    // named in the form it was read from: an ISO-8601 resets-at as given, epoch seconds as the millisecond they are checked
    // at (R45-5). A resets-at with an offset, "2026-10-17T20:00:00+02:00", was named as "2026-10-17T18:00:00Z"
    // (thirteenth break test of #193: H12)
    if (!(rMs > tsMs)) fail(`${name} resets-at ${seconds && rMs > 0 && rMs < 8.64e15 ? isoOf(rMs) : shown} is not strictly after the reading ts ${ts}`);
    // a rolling window resets within one window length of any moment in it (catches milliseconds pasted as seconds)
    if (rMs - tsMs > w['length-seconds'] * 1000) fail(`${name} resets-at ${shown} is more than one window length (${w['length-seconds']} s) after the reading ts ${ts}`);
    // epoch seconds are written as the time isoOf makes of them, which must be one usage.jsonl can hold and usageAt
    // reads back (GPT review of #193, round 44: R44-4): past a date's range (8.64e12 s) toISOString threw a RangeError,
    // an unexpected error (exit 1), and from year 10000 it writes "+010000-...", which the four-digit form usage.jsonl is
    // read in refuses (exit 4 on every later read). A window of up to 2^53 - 1 s admits such a time, so it is checked
    // here, after the window length (milliseconds pasted as seconds are still named as that). An ISO-8601 resets-at is
    // written as given, four digits already
    if (seconds && rMs > LAST_ISO_MS) fail(`${name} resetsAt ${e.resetsAt} (epoch seconds) is after ${isoOf(LAST_ISO_MS)}, the last time usage.jsonl can hold (ISO-8601 with a four-digit year)`);
    const stored = seconds ? isoOf(rMs) : e['resets-at'];
    // what is written is what usageAt reads back, the time checked (R45-4, R45-5)
    if (isoMs(stored) !== rMs) fail(`${name} resets-at ${shown} would be written as ${stored}, which does not read back as the time checked`);
    setOwn(windows, name, { utilization: u, 'resets-at': stored });
  }
  return { windows, note };
}

export function recordUsage(raw, opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'usage', () => recordUsageLocked(raw, opts), { waitMs: opts.lockWaitMs });
}
function recordUsageLocked(raw, { policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE, now = new Date().toISOString() } = {}) {
  checkInputDepth(raw, 'the usage reading', 'invalid usage reading: ');
  // the reading's note is written to usage.jsonl as given and its values are printed in messages (GPT review of #193,
  // round 3)
  const found = secretFindings(raw);
  if (found.length) throw invalid(`credential-shaped value in the usage reading (${findingsText(found)}): its fields are written to the trace and printed as given, so nothing is written (value not shown)`);
  if (isoMs(now) === null) throw invalid(`--now must be ${ISO_TIME}`);
  const cfg = usageConfig(loadPolicy(policyPath));
  const { readings, read } = usageAt(traceDir, true);
  const prev = readings[readings.length - 1];
  // readings are monotonic, like the ledger clock
  if (prev && !(isoMs(now) > isoMs(prev.ts))) throw invalid(`invalid usage reading: ts ${now} does not follow the previous reading's ts ${prev.ts} (readings are monotonic)`);
  const { windows, note } = normaliseReading(raw, cfg, now);
  const rec = { ts: now, windows, source: 'rate_limit_event', note };
  const text = `${JSON.stringify(rec)}\n`;
  checkWrites([{ name: 'usage.jsonl', text }]);
  appendWhole(usagePath(traceDir), text, read);
  return rec;
}

// the latest reading taken at or before `now`: a later reading says nothing about an earlier decision
function latestReading(readings, nowMs) {
  let best = null;
  for (const r of readings) if (isoMs(r.ts) <= nowMs && (!best || isoMs(r.ts) > isoMs(best.ts))) best = r;
  return best;
}

// the headroom, (stop-at - lead-reserve - u) / utilization-per-mtok - since / 1e6 Mtok, counted exactly from the policy
// and the reading as written and the tokens as a count, and rounded once to 4 decimals: from doubles, the division
// multiplied the subtraction's rounding, so (0.3 - 0.1 - 0.2) / 1e-16 was -0.2776 Mtok, not 0 (GPT review of #193, round
// 50: R50-2). Rounded down, so it is never more than Gate 4 admits: a half up showed 0.229 Mtok at utilization 0.79505,
// where a unit of 229000 tokens is refused, and 0 for a window just past its limit, which now shows -0.0001 (thirteenth
// break test of #193: F8).
// checked before it is written (R44-1), since JSON writes a non-finite headroom as null: the policy's coefficients and the
// readings are checked where they are read, and computeDecision checks those it is given (F12), so this is a second check
function headroomMtok(name, w, u, since = 0) {
  const parts = [w['stop-at'], w['lead-reserve'], u, w['utilization-per-mtok']];
  let h = NaN;
  if (parts.every(Number.isFinite) && w['utilization-per-mtok'] > 0 && Number.isSafeInteger(since)) {
    const [[sn, sd], [ln, ld], [un, ud], [cn, cd]] = parts.map(ratioOf);
    // stop-at - lead-reserve - u is left / d; divided by cn / cd, less since / 1e6
    const d = sd * ld * ud;
    const left = sn * ld * ud - ln * sd * ud - un * sd * ld;
    h = ratioFloor([left * cd * 1000000n - BigInt(since) * d * cn, d * cn * 1000000n], 4);
  }
  if (!Number.isFinite(h)) throw invalid(`usage window ${name}: the headroom (${w['stop-at']} - ${w['lead-reserve']} - ${u}) / ${w['utilization-per-mtok']} - ${since} / 1e6 Mtok is not a finite number at 4 decimals; it is not written (JSON writes Infinity as null)`);
  return h;
}

// the tokens committed and not in the reading (SW-2, SW-7): every dispatch, of any task, recorded at or before `now`
// that the reading cannot hold in full. That is (a) a dispatch recorded after the reading's ts, finished or not, and
// (b) a dispatch recorded at or before it with no outcome at or before it: a unit in flight when the reading was
// taken keeps consuming after it, so it counts at its full usage-tokens (an over-count of the part the reading
// already holds, the safe direction) until a reading taken at or after its outcome. `exclude` drops the dispatches a
// decision's own sum already covers (the other members of a speculative set). A dispatch with no usage-tokens
// (recorded with the feature off) is unknown. A total past 2^53 - 1 is inexact (below).
function dispatchedSince(records, reading, nowMs, exclude = () => false) {
  const since = { tokens: 0, after: 0, inFlight: 0, unknown: null, inexact: false };
  if (!reading) return since;
  const fromMs = isoMs(reading.ts);
  const closedBy = (d) => records.some((o) => o.kind === 'outcome' && o['task-id'] === d['task-id'] && o.seq > d.seq
    && o['dispatch-seq'] === d.seq && isoMs(o.ts) <= fromMs);
  for (const r of records) {
    if (r.kind !== 'dispatch' || exclude(r)) continue;
    const ms = isoMs(r.ts);
    if (!(ms <= nowMs)) continue;
    const after = ms > fromMs;
    if (!after && closedBy(r)) continue;
    if (!isInt(r['usage-tokens'])) { since.unknown ??= { ...r, inFlight: !after }; continue; }
    since.tokens += r['usage-tokens'];
    if (after) since.after += r['usage-tokens']; else since.inFlight += r['usage-tokens'];
  }
  // each usage-tokens is a count, their sum need not be (GPT review of #193, round 45: R45-1): 2^53 - 1 and 2 summed to
  // 9007199254740992, which usage printed and a blocked decision wrote as the count dispatched and not in the reading.
  // The addends are not negative, so the double holding the sum is past 2^53 - 1 exactly when the sum is, and after and
  // inFlight are parts of it: past it, none of the three is written, printed or projected
  since.inexact = !Number.isSafeInteger(since.tokens);
  return since;
}
const INEXACT_SINCE = 'the tokens dispatched and not in the reading total past 2^53 - 1, which a double does not hold exactly';
// a sum of named counts: { total, text }, the total when it is a count, else null and the operands, never the double
// that holds a sum past 2^53 - 1, which need not be the sum (GPT review of #193, round 46: R46-4). The operands are not
// negative, so the double is past 2^53 - 1 exactly when the sum is
function countSum(parts) {
  const total = parts.reduce((sum, [, n]) => sum + n, 0);
  return Number.isSafeInteger(total) ? { total, text: String(total) } : { total: null, text: parts.map(([name, n]) => `${name} ${n}`).join(' + ') };
}

const unknownReason = (reading, d) => (d.inFlight
  ? `usage reading ${reading.ts} does not hold dispatch seq ${d.seq} of ${d['task-id']} (in flight since ${d.ts}, no outcome before the reading), whose usage-tokens are unknown; record its outcome, then ${USAGE_REFRESH}`
  : `usage reading ${reading.ts} predates dispatch seq ${d.seq} of ${d['task-id']}, whose usage-tokens are unknown; ${USAGE_REFRESH}`);

// Gate 4's usage steps, in order: (1) a fresh reading, (2) no window reset since it, (3) every window's projection
// within stop-at - lead-reserve, counting the tokens dispatched and not in the reading. Returns { reason } on the first
// failure, else each window's projection and the binding one. `tokens` is a countSum: its total, or the operands of a
// sum that is not a count
function usageWalk(cfg, reading, nowMs, { total: tokens, text }, deadlineMs, since = { tokens: 0, unknown: null }) {
  if (!reading) return { reason: 'usage reading missing' };
  const age = nowMs - isoMs(reading.ts);
  if (age > maxAgeMs(cfg)) return { reason: `usage reading stale: age ${ageText(age, cfg)} > ${cfg['reading-max-age-minutes']}; ${USAGE_REFRESH}` };
  // a window's entry is its own member only (R40-2): an inherited one is no window of the reading
  for (const name of Object.keys(cfg.windows)) {
    const r = ownValue(reading.windows, name);
    if (!r) return { reason: `usage reading has no window ${name}; ${USAGE_REFRESH}` };
    if (!(nowMs < isoMs(r['resets-at']))) return { reason: `usage window ${name} reset at ${r['resets-at']} after the reading; ${USAGE_REFRESH}` };
  }
  if (since.unknown) return { reason: unknownReason(reading, since.unknown) };
  if (since.inexact) return { reason: `usage reading ${reading.ts}: ${INEXACT_SINCE}; they cannot be projected; ${USAGE_REFRESH}` };
  // each count is a safe integer, their sum need not be (R44-3): a total past 2^53 - 1 is not held exactly, so it is not
  // projected, and a decision never records it as its usage-tokens
  if (tokens === null || !Number.isSafeInteger(since.tokens + tokens)) return { reason: `usage tokens to project, ${text}${since.tokens ? ` with ${since.tokens} dispatched and not in the reading` : ''}, total past 2^53 - 1, which a double does not hold exactly; they cannot be projected` };
  const projected = {};
  let binding = null;
  for (const [name, w] of Object.entries(cfg.windows)) {
    const r = ownValue(reading.windows, name);
    // compared exactly, from the reading and the policy as written and the tokens as a count: the doubles' difference was
    // allowed 1e-12, so 0.65 + 229000 tokens at 1e-12 per Mtok (0.650000000000229) passed a limit of 0.9 - 0.25
    // (GPT review of #193, round 49: R49-4). What is shown and recorded is rounded from the same exact values (R50-1)
    const [un, ud] = ratioOf(r.utilization);
    const [cn, cd] = ratioOf(w['utilization-per-mtok']);
    const [sn, sd] = ratioOf(w['stop-at']);
    const [ln, ld] = ratioOf(w['lead-reserve']);
    const exactP = [un * cd * 1000000n + BigInt(since.tokens + tokens) * cn * ud, ud * cd * 1000000n];
    const exactLimit = [sn * ld - ln * sd, sd * ld];
    if (compareRatio(exactP, exactLimit) > 0) {
      const defer = isoMs(r['resets-at']) < deadlineMs ? '; defer until the reset' : '';
      const with_ = since.tokens ? ` (with ${since.tokens} tokens dispatched and not in the reading)` : '';
      // at 4 decimals, unless they would read as equal: then both as the decimals they are
      const p4 = ratioRounded(exactP, 4);
      const l4 = ratioRounded(exactLimit, 4);
      const shown = (x4, e) => (p4 > l4 ? x4 : decimalOf(e) ?? x4);
      return { reason: `usage window ${name}: projected ${shown(p4, exactP)}${with_} > ${shown(l4, exactLimit)} (stop-at ${w['stop-at']} - lead-reserve ${w['lead-reserve']}); resets ${r['resets-at']}${defer}` };
    }
    // the projection recorded and the binding note are the exact values rounded to 4 decimals, a half up, which keeps
    // projected <= limit as the comparison found it, and the binding window is the one with the least exact slack. From
    // the doubles, 0.0000271 + 229000 tokens at 0.0001 per Mtok against 0.00417 - 0.00412, both 0.00005, was admitted as
    // "projected 0.0001 <= 0", and a window whose exact slack is 0 was passed over for one whose doubles' slack was smaller
    // (GPT review of #193, round 50: R50-1)
    const slack = [exactLimit[0] * exactP[1] - exactP[0] * exactLimit[1], exactLimit[1] * exactP[1]];
    setOwn(projected, name, ratioRounded(exactP, 4));
    if (!binding || compareRatio(slack, binding.slack) < 0) binding = { name, slack, projected: ratioRounded(exactP, 4), limit: ratioRounded(exactLimit, 4) };
  }
  return { reason: null, projected, binding };
}

// the decision's usage block: the reading, its age, and per window the projection for the chosen profile (null if blocked),
// as usageWalk rounded it from the exact value (R50-1). The age in minutes at 2 decimals, and in whole milliseconds, the
// unit Gate 4 compares with reading-max-age-minutes: a reading refused as stale at 1800001 ms against 30 minutes was
// recorded as 30 minutes alone, which reads as within the limit (thirteenth break test of #193: F10)
function usageBlock(cfg, reading, nowMs, chosenProjected, since) {
  if (!reading) return { 'reading-ts': null, 'reading-age-minutes': null, 'reading-age-ms': null, 'dispatched-not-in-reading-tokens': null, windows: {} };
  const windows = {};
  for (const [name, w] of Object.entries(cfg.windows)) {
    const r = ownValue(reading.windows, name);
    if (!r) continue;
    // no headroom where the tokens dispatched and not in the reading are not a known count: past 2^53 - 1 (R45-1), or with
    // a dispatch whose usage-tokens are unknown, which the headroom left out, so a window was shown its full headroom
    // beside dispatched-not-in-reading-tokens null (thirteenth break test of #193: H6). None either for a window reset
    // since the reading, which says nothing about the new window: the usage summary withheld it, the decision recorded
    // the old window's (thirteenth break test of #193: H7)
    const reset = !(nowMs < isoMs(r['resets-at']));
    setOwn(windows, name, { utilization: r.utilization, 'resets-at': r['resets-at'], projected: chosenProjected ? ownValue(chosenProjected, name) : null, 'headroom-mtok': since.inexact || since.unknown || reset ? null : headroomMtok(name, w, r.utilization, since.tokens) });
  }
  return { 'reading-ts': reading.ts, 'reading-age-minutes': minutesOf(nowMs - isoMs(reading.ts)), 'reading-age-ms': nowMs - isoMs(reading.ts), 'dispatched-not-in-reading-tokens': since.unknown || since.inexact ? null : since.tokens, windows };
}

export function usageSummary(opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'usage summary', (absent) => usageSummaryLocked(opts, absent), { waitMs: opts.lockWaitMs, reader: true });
}
function usageSummaryLocked({ policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE, now = new Date().toISOString() } = {}, absent = false) {
  const nowMs = isoMs(now);
  if (nowMs === null) throw invalid(`--now must be ${ISO_TIME}`);
  const cfg = usageConfig(loadPolicy(policyPath));
  const readings = absent ? [] : readUsage(traceDir);
  const r = latestReading(readings, nowMs);
  // what was observed: none recorded, or none at or before now, the readings all later, which a decision at now does not
  // use either; it said "no usage reading recorded" for both (thirteenth break test of #193: H10)
  if (!r) {
    const none = readings.length ? `no usage reading at or before ${now} in ${usagePath(traceDir)} (${readings.length} later)` : `no usage reading recorded in ${usagePath(traceDir)}`;
    return { reading: null, text: `${none}; paste one with route.mjs usage <reading.json>\n` };
  }
  const age = nowMs - isoMs(r.ts);
  const max = cfg['reading-max-age-minutes'];
  const lines = [`latest usage reading ${r.ts} (age ${ageText(age, cfg)}, max ${max})${age > maxAgeMs(cfg) ? `: stale; ${USAGE_REFRESH}` : ''}`];
  const since = dispatchedSince(readLedger(traceDir), r, nowMs);
  if (since.unknown) lines.push(`  dispatched and not in the reading: unknown (${unknownReason(r, since.unknown)})`);
  else if (since.inexact) lines.push('  dispatched and not in the reading: past 2^53 - 1 tokens, which a double does not hold exactly; not counted, and no headroom is computed');
  else if (since.tokens) lines.push(`  dispatched and not in the reading: ${since.tokens} tokens (${since.after} since the reading, ${since.inFlight} in flight from before it)`);
  const minus = since.tokens ? ` - ${round6(since.tokens / 1e6)} dispatched and not in the reading` : '';
  for (const [name, w] of Object.entries(cfg.windows)) {
    const x = ownValue(r.windows, name);
    if (!x) { lines.push(`  ${name}: not in the reading; ${USAGE_REFRESH}`); continue; }
    if (!(nowMs < isoMs(x['resets-at']))) { lines.push(`  ${name}: utilization ${x.utilization}, resets ${x['resets-at']}: reset since the reading; ${USAGE_REFRESH}`); continue; }
    if (since.inexact) { lines.push(`  ${name}: utilization ${x.utilization}, resets ${x['resets-at']}, headroom not computed (the tokens dispatched and not in the reading total past 2^53 - 1)`); continue; }
    // a dispatch whose usage-tokens are unknown: the headroom would leave it out (H6)
    if (since.unknown) { lines.push(`  ${name}: utilization ${x.utilization}, resets ${x['resets-at']}, headroom not computed (a dispatch not in the reading has unknown usage-tokens)`); continue; }
    lines.push(`  ${name}: utilization ${x.utilization}, resets ${x['resets-at']}, headroom ${headroomMtok(name, w, x.utilization, since.tokens)} Mtok ((${w['stop-at']} - ${w['lead-reserve']} - ${x.utilization}) / ${w['utilization-per-mtok']}${minus})`);
  }
  return { reading: r, text: `${lines.join('\n')}\n` };
}

// the decision a dispatch was made under: the earlier decision of its task that its decision-seq names; a record without
// one (written before the field) was made under the task's latest decision before it. With `byTask` (decisionsByTask),
// the one its decision-seq names is looked up by seq, and the latest before it is found by bisection where the task's
// decision seqs rise, as the ledger reader requires; elsewhere (records computeDecision is given, which are not checked)
// the task's decisions are read as before, with the same answer (GPT review of #193, round 55: R55-F2). A dispatch whose
// task id is not a string, which the ledger reader refuses, has none: the index is a Map, which matches NaN with NaN, and
// the scan compares ids with ===, which does not, so in records computeDecision is given a dispatch of task NaN found its
// decision through the index and none through the scan (GPT review of #193, round 56: R56-F2)
function decisionOf(records, disp, byTask = null) {
  if (typeof disp['task-id'] !== 'string') return null;
  if (byTask) {
    const t = byTask.get(disp['task-id']);
    if (!t) return null;
    const seq = disp.seq;
    if (Object.hasOwn(disp, 'decision-seq')) {
      const dec = t.bySeq.get(disp['decision-seq']);
      return dec !== undefined && dec.seq < seq ? dec : null;
    }
    if (t.rising && Number.isSafeInteger(seq)) {
      let lo = 0;
      let hi = t.list.length;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (t.list[mid].seq < seq) lo = mid + 1; else hi = mid;
      }
      return lo > 0 ? t.list[lo - 1] : null;
    }
  }
  const earlier = decisionsOfTask(records, disp['task-id'], byTask).filter((r) => r.seq < disp.seq);
  return Object.hasOwn(disp, 'decision-seq') ? earlier.find((r) => r.seq === disp['decision-seq']) ?? null : earlier.at(-1) ?? null;
}
// what is wrong with a dispatch's link to its decision, null when nothing is: the decision its decision-seq names must
// be an earlier decision of its task (R48-2), one written before that field follows a decision of its task (R49-3), and
// a Brief it carries must be that decision's. outcome and a reference check it alike: outcome checked the Outcome's
// Brief against the dispatch's alone, so it recorded an Outcome for a dispatch whose decision-seq named no decision,
// which no reference to it could then resolve (GPT review of #193, round 49: R49-5). `where` names the ledger
// a task's decision records in ledger order, from `byTask` (decisionsByTask) when given, else from the ledger; none for a
// task id that is not a string, by either (R56-F2), and only those whose seq is a positive integer, as the ledger reader
// requires: a decision file is found by its ledger seq as a key of the category map's tables, so in records
// computeDecision is given a decision whose seq was "1" or [1] read decision 1's file, and its outcomes counted there
// (the class of R58-F1)
const decisionsOfTask = (records, task, byTask = null) => (typeof task !== 'string' ? [] : byTask ? byTask.get(task)?.list ?? [] : records.filter((r) => r.kind === 'decision' && r['task-id'] === task && isInt(r.seq, 1)));
// every task's decision records, read once: in ledger order (`list`), by seq (`bySeq`, the first at each), and whether
// their seqs rise (`rising`). learn found the decision behind each outcome by reading the whole ledger, so it grew with
// the square of the ledger, and so did decide, the dispatch recheck and rate (24000 records took 1.2 to 2 s in
// computeDecision, 25 ms before the thirteenth break test's F7; fourteenth break test of #193: H7). The list alone then
// read every decision of the outcome's task for each outcome, so one task decided and dispatched many times grew with
// the square of its decisions (400 cycles: 201.8 reads of a decision's seq per ledger record; R55-F2)
function decisionsByTask(records) {
  const byTask = new Map();
  for (const r of records) {
    if (r.kind !== 'decision') continue;
    const seq = r.seq;
    // a decision whose seq is not a positive integer is none (decisionsOfTask)
    if (!isInt(seq, 1)) continue;
    const task = r['task-id'];
    let t = byTask.get(task);
    if (!t) byTask.set(task, (t = { list: [], bySeq: new Map(), rising: true, last: 0, unfiled: null, hand: null }));
    t.list.push(r);
    if (!t.bySeq.has(seq)) t.bySeq.set(seq, r);
    if (t.rising && Number.isSafeInteger(seq) && seq > t.last) t.last = seq; else t.rising = false;
  }
  return byTask;
}
function dispatchLink(records, disp, where = '', byTask = null) {
  const dec = decisionOf(records, disp, byTask);
  const task = disp['task-id'];
  if (Object.hasOwn(disp, 'decision-seq') && !dec) return { dec, why: ` names decision seq ${disp['decision-seq']}, which is not an earlier decision of ${task}${where}` };
  if (!dec) return { dec, why: `, written without decision-seq, follows no decision of ${task}${where}: a dispatch is made under an earlier decision of its task` };
  if (disp['brief-fingerprint'] != null && disp['brief-fingerprint'] !== dec['brief-fingerprint']) return { dec, why: ` carries another Brief than decision seq ${dec.seq}, the decision it names` };
  return { dec, why: null };
}
// the Brief a dispatch was handed, the one its Outcome names: its own fingerprint, or, for a dispatch that carries none
// (one the lead recorded by hand), its decision's; none for a decision without a Brief (GPT review of #193, round 48:
// R48-1)
const dispatchBrief = (records, disp, byTask = null) => disp['brief-fingerprint'] ?? decisionOf(records, disp, byTask)?.['brief-fingerprint'] ?? null;

// the decision file that tells the category and tier of the decision a dispatch was made under, from its task's
// categoryMap entry, or null when none does: the file at that decision's ledger seq; for a dispatch written before
// decision-seq whose decision has none (a hand-walked decision, whose file names no ledger seq), the task's hand-walked
// file when that decision is the task's first decision and its one decision with no file at its ledger seq (R49-3), and
// the file names that decision's Brief and no other decision file's (handRefusal). The hand walks predate the adapter, so
// a hand-walked file is taken for its task's first decision's; that a decision is the task's one without a file says
// which files are there, not which decision the hand-walked file is. The task's one decision in the
// ledger was required, so one decide of a task whose hand-walked outcome a policy cites, sr-host-review, made that
// reference unresolvable and every later command exit 2: a decision recorded after the dispatch changed which file was
// read, though its own file tells its own tier (fourteenth break test of #193: H1). The fix then let the hand-walked file
// stand for any decision that was the task's one without a file, so with the first decision filed and hand-walked alike,
// a later decision whose file went missing took the first decision's tier: its outcome counted, and was cited, at T2,
// and was refused at its own T3 (GPT review of #193, round 55: R55-F1). The reference check and learn read it alike:
// learn fell back to the task's latest decision file wherever the decision had no file at its seq, so an outcome whose
// citation is refused as untold was counted at a later decision's tier (thirteenth break test of #193: F9)
// the edited file at a decision's seq (editOf), when no other file there is as decided: no hand-walked file stands for it
const editedFile = (entry, seq) => (entry.edited && Object.hasOwn(entry.edited, seq) && !Object.hasOwn(entry.declared, seq) ? entry.edited[seq][0] : null);
function decisionFileOf(records, entry, disp, byTask = null) {
  if (!entry || typeof entry !== 'object') return null;
  const dec = decisionOf(records, disp, byTask);
  if (!dec) return null;
  const filed = (seq) => entry.declared && Object.hasOwn(entry.declared, seq);
  if (filed(dec.seq)) return { dec, filed: true, category: entry.categories[dec.seq], tier: entry.tiers[dec.seq], declared: entry.declared[dec.seq], brief: entry.briefs[dec.seq] };
  if (editedFile(entry, dec.seq) || Object.hasOwn(disp, 'decision-seq') || !entry.hand) return null;
  if (firstDecision(records, disp['task-id'], byTask) !== dec) return null;
  if (handRefusal(records, disp['task-id'], entry, byTask) !== null) return null;
  return { dec, filed: false, category: entry.hand.category, tier: entry.hand.tier, declared: entry.hand.declared, brief: entry.hand.brief ?? null };
}
// whether the decision file decisionFileOf found names the Brief its ledger decision records: the reference check refuses
// one that does not (R48-2), and learn counts its outcome as unknown (the class of R56-F1). A hand-walked file that stands
// for its decision always does (handRefusal)
const namesItsBrief = (f) => f.brief === (f.dec['brief-fingerprint'] ?? null);
// why a task's hand-walked file does not stand for the task's first decision, null when it does. A hand-walked file names
// no ledger seq, so the Brief it names is what ties it to a decision, as a filed one's is checked against its ledger
// decision's (R48-2). The first decision must have no file at its ledger seq and be the task's one decision without one
// (H1, R55-F1); the hand-walked file must name the Brief that decision records, and no other decision file of the task
// name it too, nor any other decision record of the task in the ledger. learn and the reference check read the hand-walked file's category and tier and not its Brief, so with a
// later decision filed and hand-walked alike, and the first decision's file gone, the first decision's outcome took the
// later decision's tier: it counted, and was cited, at T3 and was refused at its own T2 (GPT review of #193, round 56:
// R56-F1). A hand-walked file that names no Brief stands only for a first decision recorded without one: route.mjs
// dispatches only under a decision that records its Brief (a delegate or speculative one), so every dispatch under that
// decision was written by hand, as the committed hand walks' were. That such a file is that decision's, and not
// another's, is the hand walks' own record, which route.mjs takes on trust: with a later decision of the task recorded
// without a Brief too and the first decision's file gone, a Brief-less copy of the later decision's file stands for the
// first where both decisions record one difficulty tier or none. A tier other than the one the ledger records for the
// first decision is refused (review of f926e30e: B15; before, such a copy stood at its own tier: fifteenth break test of
// #193: H3). With `byTask` (learn's), worked out once per task and
// entry (R55-F2); `where` names the ledger
function handRefusal(records, task, entry, byTask = null, where = '') {
  const work = () => {
    const first = firstDecision(records, task, byTask);
    if (!entry.hand) return `${task} has no hand-walked file (one that names no ledger seq)`;
    if (!first) return `${task} has no decision${where}`;
    if (entry.declared && Object.hasOwn(entry.declared, first.seq)) return `the task's first decision, seq ${first.seq}, has its own file`;
    const n = unfiledDecisions(records, task, entry, byTask);
    if (n !== 1) return `the task's hand-walked file stands for its first decision only when that is the task's one decision with no file at its ledger seq, and ${task} has ${n}${where}`;
    const brief = entry.hand.brief ?? null;
    if (editedFile(entry, first.seq)) return `the task's first decision, seq ${first.seq}, has its own file, which was changed after it was decided`;
    const recorded = first['brief-fingerprint'] ?? null;
    if (brief === null && recorded !== null) return `the task's hand-walked file names no Brief, and its first decision, seq ${first.seq}, records one${where}: a hand-walked file that names none stands only for a decision recorded without one, as the hand walks were`;
    // and one that names a Brief where the first decision records none: "another Brief than ... records" said it records
    // one (fifteenth break test of #193: H4)
    if (brief !== recorded && recorded === null) return `the task's hand-walked file names a Brief, and its first decision, seq ${first.seq}, records none${where}, so it is not that decision's file`;
    if (brief !== recorded) return `the task's hand-walked file names another Brief than its first decision, seq ${first.seq}, records${where}, so it is not that decision's file`;
    const also = brief === null ? undefined : Object.keys(entry.briefs ?? {}).find((s) => entry.briefs[s] === brief);
    if (also !== undefined) return `the task's hand-walked file names the Brief of its decision file at ledger seq ${also} as well, so it does not tell which decision it is`;
    // nor another decision record of the task: a later decision's file edited to another Brief after the copy was made
    // left the copy naming a Brief only the first decision's file could, and it was read at the later decision's tier
    const twin = brief === null ? undefined : decisionsOfTask(records, task, byTask).find((r) => r !== first && (r['brief-fingerprint'] ?? null) === brief);
    if (twin) return `the task's hand-walked file names the Brief its decision seq ${twin.seq} records as well${where}, so it does not tell which decision it is`;
    if (entry.hand.declared !== (first['difficulty-tier'] ?? null)) return `the task's hand-walked file declares ${entry.hand.declared ?? 'no tier'}, and its first decision, seq ${first.seq}, records ${first['difficulty-tier'] ?? 'none'}${where}`;
    return null;
  };
  const t = byTask?.get(task);
  if (!t) return work();
  if (t.hand?.entry !== entry) t.hand = { entry, why: work() };
  return t.hand.why;
}
// a task's first decision in ledger order, the one decision its hand-walked file can stand for (R55-F1)
const firstDecision = (records, task, byTask = null) => decisionsOfTask(records, task, byTask)[0] ?? null;
// how many decisions of a task have no file at their ledger seq in its categoryMap entry: a hand-walked file can stand
// for one of them only. With `byTask`, counted once per task and entry, not once per outcome (R55-F2)
function unfiledDecisions(records, task, entry, byTask = null) {
  const count = () => decisionsOfTask(records, task, byTask).filter((r) => !(entry.declared && Object.hasOwn(entry.declared, r.seq))).length;
  const t = byTask?.get(task);
  if (!t) return count();
  if (t.unfiled?.entry !== entry) t.unfiled = { entry, n: count() };
  return t.unfiled.n;
}

function taskState(records, taskId, policy) {
  const recs = records.filter((r) => r['task-id'] === taskId);
  const strict = policy.accounting.strict;
  const st = {
    records: recs, lastSeq: recs.length ? recs[recs.length - 1].seq : 0, callsUsed: 0, repairsUsed: 0,
    callsLimit: strict['calls-per-task'], repairsAllowed: strict['same-profile-repairs-per-task'],
    dispatched: new Map(), dispatchedKeys: new Map(), startMs: null, latestMs: null, latestTs: null, lastDecision: null, lastOutcomeSeq: 0
  };
  for (const r of recs) {
    const ms = isoMs(r.ts);
    if (st.startMs === null || ms < st.startMs) st.startMs = ms;
    if (st.latestMs === null || ms > st.latestMs) { st.latestMs = ms; st.latestTs = r.ts; }
    if (r.kind === 'decision') st.lastDecision = r;
    if (r.kind === 'outcome') st.lastOutcomeSeq = r.seq;
    if (r.kind === 'dispatch') {
      st.callsUsed += 1;
      const key = sameKey(r.profile);
      if (st.dispatchedKeys.has(key)) st.repairsUsed += 1;
      st.dispatchedKeys.set(key, r);
      st.dispatched.set(tupleId(r.profile), r);
    }
  }
  return st;
}

// the task clock is monotonic (decision-trace.md §1): a stale `now` could otherwise dodge deadline expiry
function assertClock(st, now, taskId) {
  if (st.latestMs !== null && isoMs(now) < st.latestMs) throw invalid(`now ${now} precedes the latest ledger event for ${taskId} (${st.latestTs}); the task clock is monotonic`);
}

// a policy lowered below what a task has used leaves the limit at what was used, since a ledger record holds no more used
// than allowed: outcome and decide were refused, so nothing recorded how the task ended (twenty-first break test of
// #193: H2). Gate 4 reads the policy's own limits
function counters(st, calls = st.callsUsed, repairs = st.repairsUsed) {
  return { 'calls-used': calls, 'calls-limit': Math.max(st.callsLimit, calls), 'cash-spent': null, 'cash-cap': null, 'repairs-used': repairs, 'repairs-allowed': Math.max(st.repairsAllowed, repairs) };
}

// per task: the category and the difficulty tier from its decision files (D7), and the category and tier of each decision
// by its ledger seq, so an outcome counts in the category and at the tier of the decision its dispatch was made under. A
// decision without a tier (every one before host-policy-5, or under an untiered policy) counts at T1
// the names in a folder of the trace; one that cannot be read (no permission, a file of that name) was an unexpected error,
// exit 1 with a stack trace
function folderNames(dir, what) {
  try { return readdirSync(dir); } catch (e) { throw new RouterError(4, `the ${what} cannot be read (${e?.code ?? 'error'})`); }
}
function categoryMap(traceDir, records) {
  const dir = join(traceDir, 'decisions');
  // a task id is a key of its own: the map has no prototype, so an id named like a member of Object.prototype
  // ("constructor", "toString", "valueOf"), which TASK_ID admits, is that task's entry, not the inherited member (eleventh
  // break test of #193: H1; before, the first decision of such a task made every later decide and rate on the trace an
  // unexpected error, exit 1, and every policy whose typed references name the trace invalid)
  const map = Object.create(null);
  // per task and ledger seq, the first decision file read there: a second that agrees with it is the same decision, one
  // that differs in category or declared tier is refused, not chosen by its file name (GPT review of #193, round 43:
  // R43-4; before, the file whose name sorted last set the task's category and tier). A hand-walked file, which has no
  // ledger seq, is compared with the task's other hand-walked files
  const first = new Map();
  const ledger = new Map(records.filter((r) => r.kind === 'decision').map((r) => [`${r.seq} ${r['task-id']}`, r]));
  if (!existsSync(dir)) return map;
  for (const f of folderNames(dir, 'decisions folder of the trace').filter((x) => x.endsWith('.json')).sort()) {
    let bytes;
    try { bytes = readRegular(join(dir, f)).bytes; } catch (e) { throw new RouterError(4, `decision file ${f} cannot be read (${e?.code ?? 'error'})`); }
    let j;
    try { j = JSON.parse(bytes.toString('utf8')); } catch { throw new RouterError(4, `decision file ${f} is unparseable`); }
    if (nestsDeeper(j, MAX_TRACE_JSON_DEPTH)) throw new RouterError(4, `decision file ${f} ${nestedMore(MAX_TRACE_JSON_DEPTH)}`);
    if (!isStr(j?.request?.taskId)) continue;
    const seq = isInt(j['ledger-seq'], 1) ? j['ledger-seq'] : 0;
    const key = `${seq} ${j.request.taskId}`;
    // a filed decision's category and tier count outcomes and back typed references, so they are read only as decided. An
    // edited file tells nothing, whatever it holds now, and is compared with no other file: its decision's outcomes are
    // unknown, for that decision alone, unless a copy as decided stands beside it (decisionFileOf), and rate names the
    // file. It refused every command on the trace, decide of any other task included. A file without a ledger seq is
    // hand-walked, unless it holds the digest only decide writes: then its seq was taken out
    const rec = ledger.get(key);
    const changed = seq || Object.hasOwn(j, 'inputs-sha256') ? editOf(j, rec) : null;
    const edited = changed ?? (rec || !(seq || Object.hasOwn(j, 'inputs-sha256')) ? null : strayOf(j, records));
    if (!edited && !isStr(j.request.category)) continue;
    const t = j.decision?.['difficulty-tier'];
    if (!edited && t !== undefined && !TIERS.includes(t)) throw new RouterError(4, `decision file ${f}: difficulty-tier ${JSON.stringify(t)} is not T1, T2 or T3`);
    const tier = t ?? 'T1';
    const entry = (map[j.request.taskId] ??= { tiers: {}, declared: {}, briefs: {}, categories: {}, latestSeq: -1, hand: null, edited: {} });
    if (edited) { (entry.edited[seq] ??= []).push({ file: f, why: edited, seq, task: j.request.taskId, filed: Boolean(rec), stray: !changed }); continue; }
    // the task's latest decision is the one with the highest ledger seq, not the file whose name sorts last
    // ("<task>-10.json" sorts before "<task>-9.json"); a hand-walked file, which has none, predates every decision
    // route.mjs writes (twelfth break test of #193: H1; before, a task decided again at its tenth record or later was read
    // in an earlier decision's category, and a hand-walked file named to sort after the task's own outranked them)
    const was = first.get(key);
    // and in the Brief it records, which a reference checks against its ledger decision (R48-2)
    const brief = j['brief-fingerprint'] ?? null;
    // a Brief's fingerprint (64 lowercase hex digits) or none, as the ledger reader requires of a ledger record's, though
    // a file without the key has none here, where a ledger record without it is not read (seventeenth break test of
    // #193: H4): the file's value was kept as it
    // stood and compared by identity, so two files at one ledger seq, byte for byte the same, whose brief-fingerprint was
    // a list or an object were refused as different decisions ("another Brief"), and a hand-walked file whose
    // brief-fingerprint was "", false or 0 was said to name a Brief (sixteenth break test of #193: H1)
    if (!(brief === null || (isStr(brief) && FINGERPRINT.test(brief)))) throw new RouterError(4, `decision file ${f}: brief-fingerprint is neither null nor a Brief's fingerprint (64 lowercase hex digits)`);
    if (!was) first.set(key, { f, category: j.request.category, declared: t ?? null, brief });
    else if (was.category !== j.request.category || was.declared !== (t ?? null) || was.brief !== brief) {
      const said = (c, d) => `${c}, ${d ?? 'no tier'}`;
      const how = was.category === j.request.category && was.declared === (t ?? null) ? `${said(was.category, was.declared)}, another Brief` : `${said(was.category, was.declared)}; ${said(j.request.category, t)}`;
      throw new RouterError(4, `decision files ${was.f} and ${f} record task ${JSON.stringify(j.request.taskId)} ${seq ? `at ledger seq ${seq}` : 'without a ledger seq (hand-walked)'} as different decisions (${how}); refusing to choose one by file name`);
    }
    if (seq >= entry.latestSeq) {
      entry.latestSeq = seq;
      entry.category = j.request.category;
      entry.tier = tier;
      // the tier as the decision declares it, null for none (E1: a reference's tier is checked against a declared one only)
      entry.latestDeclared = t ?? null;
    }
    // a hand-walked file, kept apart from the task's latest: it tells its own decision when the task is decided again, a
    // decision whose file names its ledger seq (fourteenth break test of #193: H1), with the Brief it names, which ties it
    // to that decision (R56-F1: it was read here, and dropped)
    if (seq === 0) entry.hand ??= { category: j.request.category, tier, declared: t ?? null, brief };
    if (isInt(j['ledger-seq'], 1)) {
      entry.tiers[j['ledger-seq']] = tier;
      entry.declared[j['ledger-seq']] = t ?? null;
      // the Brief the file records, which a reference checks against its ledger decision record (R48-2)
      entry.briefs[j['ledger-seq']] = brief;
      // and its category: a task decided again in another category (a fix, then a review) is two decisions, and an outcome
      // counts in the category of its dispatch's (thirteenth break test of #193: F7)
      entry.categories[j['ledger-seq']] = j.request.category;
    }
  }
  return map;
}

// ---------------------------------------------------------------------------------------------
// learning: outcome statistics and proposals (never applied; the lead edits host-policy.json)
// ---------------------------------------------------------------------------------------------
function outcomeValue(r) {
  const m = /^outcome ([a-z-]+)/.exec(r.detail);
  return m && OUTCOMES.includes(m[1]) ? m[1] : null;
}

// one outcome per dispatch: a later outcome for the same (task, dispatch seq) supersedes the earlier one
// (spec-v2 §10.5, decision-trace.md §4), so streams count dispatches, not records
// the dispatch an outcome record answers (a record without dispatch-seq stands alone)
const outcomeKey = (r) => `${r['task-id']}#${isInt(r['dispatch-seq'], 1) ? r['dispatch-seq'] : `record-${r.seq}`}`;
// a correction keeps its dispatch's place, that of the dispatch's first outcome (`first`): put at its own place, a second
// accepted outcome of Y in X failed, Y accepted, Z failed left X and Z consecutive, and proposed a demotion (H3).
// `told` is the record since which the outcome has had its value
function outcomesOf(records) {
  const latest = new Map();
  for (const r of records) {
    if (r.kind !== 'outcome') continue;
    // and one whose task id is not a string, which the ledger reader refuses, stands alone too: its key is made from the
    // id as text, so an outcome of task ["r562"] superseded task r562's own outcome of that dispatch (fifteenth break test
    // of #193: H2, the class of R56-F2). So does one whose dispatch-seq is not a positive integer (GPT review of #193,
    // round 59: R59-F1). computeDecision refuses both at its entry (checkRecords)
    const key = typeof r['task-id'] === 'string' && isInt(r['dispatch-seq'], 1) ? outcomeKey(r) : r;
    const was = latest.get(key);
    latest.set(key, { last: r, first: was?.first ?? r, told: was && outcomeValue(was.last) === outcomeValue(r) ? was.told : r });
  }
  return [...latest.values()];
}
const latestOutcomes = (records) => outcomesOf(records).map((o) => o.last);
// a ledger's dispatches by task and seq, as an outcome's key names the one it answers
const dispatchIndex = (records) => new Map(records.filter((r) => r.kind === 'dispatch' && typeof r['task-id'] === 'string' && isInt(r.seq, 1)).map((r) => [`${r['task-id']}#${r.seq}`, r]));

// the entry of a map whose keys are read from input (a request's category, which may be any string, or a profile id), made
// an own member: `map[key] ??= value` reads an inherited member for a key named like one of Object.prototype's
// ("constructor", "toString", "__proto__"), so the entry was never made (eleventh break test of #193: H1c; before, under an
// untiered policy a task last decided in such a category made rate and every later decide on the trace an unexpected
// error, exit 1, and "__proto__" counted the outcome on Object.prototype itself)
function ownEntry(map, key, make) {
  if (!Object.hasOwn(map, key)) Object.defineProperty(map, key, { value: make(), writable: true, enumerable: true, configurable: true });
  return map[key];
}

// the own member of a map whose keys are names (a policy's category or profile id), or undefined: `map[key]` finds the
// inherited member for a name like one of Object.prototype's (GPT review of #193, round 40)
function ownValue(map, key) {
  return Object.hasOwn(map, key) ? map[key] : undefined;
}

// sets an own member of such a map: `map[key] = value` with the key "__proto__" sets the object's prototype instead, and
// JSON.stringify writes no such entry (GPT review of #193, round 40: R40-2)
function setOwn(map, key, value) {
  Object.defineProperty(map, key, { value, writable: true, enumerable: true, configurable: true });
}

// under an enforced policy the streams are per (profile, category, tier) (D7, proposal 2.3-2.4): stats keys and proposals
// read '<category>@T<k>'; a profile is qualified at tier k when it holds the category at k or above. Untiered: per
// (profile, category), as before
function learn(policy, records, catMap, reference = () => null) {
  const tiered = tiersEnforced(policy);
  const stats = {};
  const streams = {};
  // a dispatch, and an outcome's categoryMap entry, are found by keys made from the task id as text, so only for a task id
  // that is a string, as the ledger reader requires: in records computeDecision is given, an outcome whose task id is a
  // list or an object whose text is a string task's id counted at that task's decision, though a dispatch whose task id
  // is not a string has none (R56-F2). Such an outcome now answers no dispatch: it is unknown (fifteenth break test of
  // #193: H2, the class of R56-F2). The key is made from a seq as text too, so only for a seq that is a positive integer,
  // as the ledger reader requires, the dispatch's and the outcome's dispatch-seq alike: an outcome whose dispatch-seq was
  // [2] or "2", which the outcome key reads as answering no dispatch, so it superseded no outcome, counted at dispatch 2,
  // and so did any outcome of a dispatch whose seq was "2" (GPT review of #193, round 58: R58-F1)
  const dispatchBySeq = dispatchIndex(records);
  // each task's decisions, read once (H7)
  const byTask = decisionsByTask(records);
  for (const [place, { last: r, told }] of outcomesOf(records).entries()) {
    const value = outcomeValue(r);
    const pid = tupleId(r.profile);
    if (!value || !pid) continue;
    // an own entry only: a caller's map may be a plain object (computeDecision's default, the recheck's), whose inherited
    // members are no task's (H1)
    const own = typeof r['task-id'] === 'string';
    const m = own && Object.hasOwn(catMap, r['task-id']) ? catMap[r['task-id']] : undefined;
    const named = own && isInt(r['dispatch-seq'], 1) ? dispatchBySeq.get(`${r['task-id']}#${r['dispatch-seq']}`) : undefined;
    // another profile's dispatch is not this outcome's: it is unknown, as the reference check refuses it (twentieth break
    // test of #193: H7; before, two such failures proposed demoting a profile that ran neither)
    const d = named && tupleId(named.profile) === pid ? named : undefined;
    // the decision the dispatch was made under (the one its decision-seq names, or, for a dispatch recorded without
    // decision-seq, the task's decision before it, not the task's latest: GPT review of #193, round 49: R49-3), read from
    // its file: its category (the task's latest category counted a fix's outcome as a review when the task was decided
    // again as one, with the fix's tier, a pair no decision had: thirteenth break test of #193, F7), its tier, and the
    // tier it declares, null for none (a typed reference to this outcome carries it, or none: E1, E7). A map entry that is
    // a bare category (a caller's own map) is that category at T1, for an outcome that answers a dispatch, as a file's
    // is only for one: one that answered none was counted in it, though with the decision files' entry it is unknown, so
    // two failures whose dispatch-seq was [2] proposed demoting the route (GPT review of #193, round 59: R59-F2). And, as a
    // file's entry is, only for a dispatch made under a decision in the records: a bare category is the task's, not a
    // decision's, so it counted an outcome of a dispatch made under none (a decision-seq that names none, or no decision
    // of the task before it), which a file's entry leaves unknown, and two such failures proposed demoting the route
    // (seventeenth break test of #193: H1, by the owner's ruling of 2026-12-20; round 41's test, R41-1, had counted such
    // outcomes at a bare category). With no file that
    // tells it, the outcome is unknown, as one without a decision file is: it falls back to no other decision's (F9)
    // and only a file that names the Brief its ledger decision records, as the reference check reads it (R48-2): a file at
    // the decision's ledger seq naming another Brief was read at its tier, so the outcome counted at a tier at which every
    // citation of it was refused (GPT review of #193, round 56, the class of R56-F1)
    const found = !d ? null : typeof m === 'string' ? (decisionOf(records, d, byTask) ? { category: m, tier: 'T1', declared: null } : null) : decisionFileOf(records, m, d, byTask);
    const file = found?.dec && !namesItsBrief(found) ? null : found;
    const cat = file?.category ?? 'unknown';
    const tier = file?.tier ?? 'T1';
    const declared = file?.declared ?? null;
    const label = tiered && cat !== 'unknown' ? `${cat}@${tier}` : cat;
    const s = ownEntry(ownEntry(stats, pid, () => ({})), label, () => ({ ...Object.fromEntries(OUTCOMES.map((o) => [o, 0])), deviations: 0 }));
    s[value] += 1;
    if (d && isDeviation(d)) s.deviations += 1;
    ownEntry(ownEntry(streams, pid, () => ({})), label, () => ({ cat, tier, list: [] })).list.push({ value, task: r['task-id'], ms: isoMs(r.ts), told: isoMs(told.ts), seq: r.seq, declared, place });
  }
  const proposals = [];
  for (const pid of Object.keys(streams).sort()) {
    const pr = policy.profiles.find((p) => p.id === pid);
    if (!pr) continue;
    for (const label of Object.keys(streams[pid]).sort()) {
      const { cat, tier } = streams[pid][label];
      if (cat === 'unknown') continue;
      const qualified = tiered ? heldTier(pr, cat) >= tierRank(tier) : heldTier(pr, cat) > 0;
      const since = dayMs(pr['qualified-at']);
      const counts = (o) => since === null || o?.told >= since;
      const all = streams[pid][label].list;
      const list = all.filter(counts);
      // a stream's outcomes without those from before the qualification that themselves demote: such a one does not stand
      // between two failures that count (three failures in a row proposed nothing), and any other still does
      const run = (l) => l.filter((o) => counts(o) || !['verification-failed', 'cost-overrun'].includes(o.value));
      // the second of two consecutive failures of a run that count
      const failedTwice = (l, i) => [l[i - 1], l[i]].every((o) => o?.value === 'verification-failed' && counts(o));
      if (qualified) {
        const inRun = run(all);
        const second = inRun.findIndex((_, i) => failedTwice(inRun, i));
        const hit = second < 0 ? null : [inRun[second - 1].task, inRun[second].task];
        const overrun = list.filter((o) => o.value === 'cost-overrun').map((o) => o.task);
        if (hit) proposals.push({ kind: 'demote', profile: pid, category: label, reason: `2 consecutive verification-failed (${hit.join(', ')})` });
        else if (overrun.length) proposals.push({ kind: 'demote', profile: pid, category: label, reason: `cost-overrun (${overrun.join(', ')})` });
      } else if (Object.hasOwn(policy.categories, cat)) {   // qualified-for names no category the policy lacks (H2b)
        // since the last outcomes that demote, at this tier or a lower one (a fail there is a fail here): the runs before an
        // applied demotion proposed to undo it (twenty-first break test of #193: H3)
        const demoted = Math.max(-1, ...Object.values(streams[pid]).filter((x) => x.cat === cat && tierRank(x.tier) <= tierRank(tier))
          .map((x) => run(x.list).findLast((o, i, l) => counts(o) && (o.value === 'cost-overrun' || failedTwice(l, i)))?.place ?? -1));
        const accepted = list.filter((o) => o.value === 'accepted' && o.place > demoted);
        const acc = accepted.map((o) => o.task);
        // E7: the typed references the lead would paste, one per accepted outcome behind the proposal
        const references = accepted.map((o) => reference(o, cat, pr, label)).filter(Boolean);
        if (acc.length >= 3) proposals.push({ kind: 'qualify', profile: pid, category: label, reason: `${acc.length} accepted while unqualified (host deviations: ${acc.join(', ')})`, ...(references.length ? { references } : {}) });
      }
    }
  }
  return { stats, proposals };
}

// headroom-tested is the largest completed run, rounded up to the next thousand, never lowered: an accepted outcome
// (one per dispatch, the latest) whose recorded tokens exceed the profile's current value proposes the raise to them,
// rounded up. Unknown tokens (null) and other outcome values propose nothing. One proposal per profile, from its largest
// accepted run; never applied (deliverable F of sr-policy-3: the stale cc-opus-high headroom blocked its seq-1 decision).
// The rounded value is at most 2^53 - 1 (GPT review of #193, round 45: R45-2): a run of 2^53 - 1 tokens rounded up to
// 9007199254741000, which Gate 2 reads as no tested headroom, so ratifying the proposal blocked the profile. The run's
// tokens are a count, at most 2^53 - 1, so the capped value still covers them
const headroomTarget = (tokens) => Math.min(Math.ceil(tokens / 1000) * 1000, Number.MAX_SAFE_INTEGER);
function headroomProposals(policy, records) {
  const best = new Map();
  const dispatched = dispatchIndex(records);
  for (const r of latestOutcomes(records)) {
    if (outcomeValue(r) !== 'accepted' || !isInt(r.tokens)) continue;
    const pr = policy.profiles.find((p) => p.id === tupleId(r.profile));
    // nor from an outcome of another profile's dispatch (H7)
    const disp = dispatched.get(outcomeKey(r));
    if (disp && tupleId(disp.profile) !== pr?.id) continue;
    if (!pr || !isInt(pr['headroom-tested']) || !(r.tokens > pr['headroom-tested'])) continue;
    const prev = best.get(pr.id);
    if (!prev || r.tokens > prev.tokens) best.set(pr.id, { profile: pr.id, from: pr['headroom-tested'], to: headroomTarget(r.tokens), tokens: r.tokens, task: r['task-id'] });
  }
  return [...best.values()].sort((a, b) => (a.profile < b.profile ? -1 : 1));
}

function expiryFlags(policy, nowMs) {
  const flags = [];
  for (const pr of policy.profiles) {
    const ex = dayMs(pr.expires);
    if (ex === null) continue;
    if (ex - nowMs <= EXPIRY_WARN_DAYS * 86400000) flags.push({ kind: 'expiry', profile: pr.id, reason: `qualification expires ${pr.expires} (within ${EXPIRY_WARN_DAYS} days of ${isoOf(nowMs)}); re-qualify with fresh evidence` });
  }
  return flags;
}

function proposalText(p) {
  const head = p.kind === 'demote' ? `demote ${p.profile} from ${p.category}` : p.kind === 'qualify' ? `qualify ${p.profile} for ${p.category}` : `re-qualify ${p.profile}`;
  return `${head}: ${p.reason}`;
}

// ---------------------------------------------------------------------------------------------
// the five gates
// ---------------------------------------------------------------------------------------------
// the isolation the work needs, which a request's requiredIsolation only raises (gates.md: the lattice is a lower bound
// the host may only strengthen). It replaced the computed one, so a delegate decided with requiredIsolation "none" was
// handed a Brief of isolation none (review of f926e30e: B6-1)
function requiredIsolation(ctx, kind) {
  const need = kind === 'direct' && ctx.category?.risk === 'low' ? 'none' : 'worktree+branch';
  const asked = ctx.req.requiredIsolation ?? 'none';
  return ISOLATION.indexOf(asked) > ISOLATION.indexOf(need) ? asked : need;
}

// why a permitted effect is no path inside the repository, or null (gates.md Gate 1: an unknown path is denied). Only a
// leading '/', a drive letter and a '..' were refused, so ~/.ssh/config, $HOME/.netrc, a UNC path and .git/hooks/pre-commit
// passed (review of f926e30e: B6-2). Each piece of each word is read, as a shell would give it (its {a,b} groups expanded)
// and as Windows and macOS read a name; a note is read as the path is, since a path can stand in it. It is text, never
// looked up, and no sandbox: README 'Permitted effects' gives what it does not see
// `work` is one request's: the characters its {a,b} groups may still expand to, and the names already read
const effectWork = () => ({ left: MAX_EFFECTS, names: new Set() });
// a word's {a,b} groups expanded, the innermost first, or null past work.left; {a..z}, a range, is any text ('*')
function alternatives(word, work) {
  const done = [];
  const todo = [literal(word.replace(/\{[^{}\\/,]*\}/g, (g) => (g.includes('..', 2) ? '*' : g)))];
  while (todo.length) {
    const w = todo.pop();
    const g = w.match(/\{[^{}]*\}/);
    if (!g) { done.push(w.replaceAll('\u0001', '{').replaceAll('\u0002', '}')); continue; }
    for (const x of g[0].slice(1, -1).split(',')) {
      const next = w.slice(0, g.index) + x + w.slice(g.index + g[0].length);
      work.left -= next.length + 1;
      if (work.left < 0) return null;
      todo.push(next);
    }
  }
  return done;
}
// a word whose braces that are no group, a pair with no comma of its own ('{x}') or one without its other, are marked as
// text, so '{src/{x},.git}' is read as the group it is. The marks are control characters, which no entry that passes holds
function literal(word) {
  const out = [...word];
  const open = [];
  for (const [i, c] of out.entries()) {
    if (c === '{') open.push({ i, comma: false });
    else if (c === ',' && open.length) open.at(-1).comma = true;
    else if (c === '}') {
      const o = open.pop();
      if (o?.comma) continue;
      out[i] = '\u0002';
      if (o) out[o.i] = '\u0001';
    }
  }
  for (const o of open) out[o.i] = '\u0001';
  return out.join('');
}
// whether a name that begins with '.' and holds a pattern matches `text`: * and an extended group (+(x), one in another
// too) stand for any text, ? and a [...] class for one character. Neighbouring stars are one. The name is 64 characters
// at most
const globs = new Map();   // the answers, by what is left of a name: few, since any other character than .git's ends it
// a ']' that begins a class is in it ('[]g]') or closes an empty one: read both ways
const CLASSES = [/\[[!^]?\]?(?:\[[:=.][^\]]*[:=.]\]|[^\]])*\]/g, /\[(?:\[[:=.][^\]]*[:=.]\]|[^\]])*\]/g];
const classForms = (name) => (name.includes(']') ? [...new Set(CLASSES.map((c) => name.replace(c, '?')))] : [name]);
function globMatches(name, text) {
  let x = name;
  for (let was = ''; was !== x;) { was = x; x = x.replace(/[?*+@!]\([^()]*\)/g, '*'); }
  x = x.replace(/\*+/g, '*').toLowerCase();
  if (/[^.git*?]/.test(x) || x.replaceAll('*', '').length > text.length) return false;
  const key = `${text} ${x}`;
  if (!globs.has(key)) globs.set(key, new RegExp(`^${x.replaceAll('.', '\\.').replaceAll('*', '.*').replaceAll('?', '.')}$`).test(text));
  return globs.get(key);
}
// a name without the closing brackets that close nothing in it, and the marks after them ('.git*)', '.[.])!')
function closed(name) {
  let x = name;
  for (;;) {
    const at = ')>]}'.indexOf(x.at(-1) ?? ' ');
    if (at >= 0 ? x.split(')>]}'[at]).length <= x.split('(<[{'[at]).length : !'!.:'.includes(x.at(-1) ?? ' ')) return x;
    x = x.slice(0, -1);
  }
}
const OUTSIDE = 'is outside the repository (unknown path, default deny)';
const GIT_DIR = "names git's own directory (.git: its hooks and config run commands and are in no commit; default deny)";
// one step of a path: '(..)photo' is a folder's name (a Next.js intercepting route); Windows drops the dots a name ends in
function nameProblem(raw) {
  const name = bare(raw);
  // with a full stop after the bracket too: 'src/a.ts (..).'
  if (/^\.\.(?:[)>\]}!?][)>\]}!?.]*)?$/.test(name)) return OUTSIDE;
  if (/^(?:\.git|git~[0-9]+)$/i.test(without(name, ')>]}!?.'))) return GIT_DIR;
  const pattern = raw.replace(/^[(<[{!]+/, '');
  if (!pattern.startsWith('.') || !/[*?[(]/.test(pattern)) return null;
  if (pattern.length > 64) return GIT_DIR;
  // as it stands, and without the brackets of the text around it
  const read = [...new Set([pattern, closed(pattern)])].flatMap(classForms);
  return read.some((x) => globMatches(x, '.git')) ? GIT_DIR : read.some((x) => globMatches(x, '..')) ? OUTSIDE : null;
}
// an amount, as in '~5', '~1,000', '~5/6': it begins with a digit, and only a number stands after a slash
const AMOUNT = /^[0-9][^\\/]*(?:\/[0-9][^\\/A-Za-z_]*)*$/;
function wordProblem(w, at, work) {
  // a drive: C:\x and C:x, past a separator too, and C: as the entry's first word (later, 'a:' is a note's)
  if (/^[(<[{!]*[A-Za-z]:(?:.|$)/.test(w) && (at === 0 || !w.endsWith(':'))) return OUTSIDE;
  if (w.split(DRIVES).some((x) => /^[(<[{!]*[A-Za-z]:./.test(x))) return OUTSIDE;
  // the entry begins with a slash
  if (at === 0 && /^[(<[{!]*[\\/]/.test(w)) return OUTSIDE;
  // the word whole too, and less cut, for a class or a group that holds a cut ('.[[:alpha:]]it', 'a.ts,.git?(.x)')
  for (const piece of new Set([...w.split(CUTS), ...w.split(MARKS), ...w.split(LIST), w])) {
    const path = piece.replace(/^[(<[{!]+/, '');
    // '..' in brackets inside a word, whatever follows ('a(..)*'); at a step's start it is a folder's name ('(..)photo')
    if (/^\.\.[)>\]}!?]/.test(piece)) return OUTSIDE;
    // an absolute path, a UNC path, one from the drive's root, what follows a URL's scheme; a variable; a home directory, ~, ~/x, ~user or ~user/x, but for an amount past the entry's start
    // ('~5', '~5/6', '~40%', '~1,000'): it begins with a digit, and only a number stands after a slash
    if (/^[\\/]/.test(path) || /^\$[A-Za-z_]/.test(path)) return OUTSIDE;
    if (path.startsWith('~') && (at === 0 || !AMOUNT.test(path.slice(1)))) return OUTSIDE;
    for (const raw of [...path.split(/[\\/]/), ...path.replace(/\\/g, '').split('/')]) {
      if (work.names.has(raw)) continue;   // read already, and no problem
      const why = nameProblem(raw);
      if (why) return why;
      work.names.add(raw);
    }
  }
  return null;
}
const EXPANDS = `the {a,b} groups of the request's permitted effects expand to more than ${MAX_EFFECTS} characters in all (unknown paths, default deny)`;
export function effectProblem(effect, work = effectWork()) {
  // the entry's own start and steps first, as they stand
  if (!isStr(effect) || effect.trim() === '' || /^(?:[\\/]|[A-Za-z]:)/.test(effect) || effect.split(/[\\/]/).includes('..')) return OUTSIDE;
  const text = effectText(effect);
  if (text === null && STACKED.test(effect)) return 'holds more than 30 combining marks in a row (unknown path, default deny)';
  if (text === null) return `is longer than ${MAX_EFFECT} characters (unknown path, default deny)`;
  // a command or a variable a shell replaces wherever it stands; a $name only where a path begins, since file names hold
  // one ('app/routes/$id.tsx')
  if (/\$[{(]|%[A-Za-z_][A-Za-z0-9_()]*%/.test(text)) return OUTSIDE;
  // slashes alone between two words are no path ('read / write', 'src/a.ts // refactor'); at the entry's end they are. Nor
  // is a '~' before a number of its own ('~ 5 lines')
  const read = wordsOf(text).filter((w, i, all) => i === 0 || i === all.length - 1 || !(/^[\\/]+$/.test(w) || (/^[(<[{!]*~$/.test(w) && AMOUNT.test(all[i + 1]))));
  if (!read.length) return OUTSIDE;   // quotes alone name no path
  for (const [at, word] of read.entries()) {
    // as it is written first: a reader takes 'src/{a,~/x}' for two paths, where a shell gives src/~/x
    const why = wordProblem(word, at, work);
    if (why) return why;
    const words = alternatives(word, work);
    if (words === null) return EXPANDS;
    if (words.length === 1 && words[0] === word) continue;
    for (const w of words) {
      const whyOf = wordProblem(w, at, work);
      if (whyOf) return whyOf;
    }
  }
  // a joiner between two letters of a script that uses one, or in an emoji, is a file name's; full-width letters are
  // ASCII's, so the text is asked as it is read too
  if ([effect, text].some((x) => /[\p{Cc}\p{Cf}]/u.test(x.replace(/(?<=\P{ASCII})[\u200c\u200d](?=\P{ASCII})/gu, '')))) return 'holds a control or invisible character (unknown path, default deny)';
  return null;
}
// the first denied effect's reason, or null: nothing after it is read. A reason that is the whole request's names no entry
function effectsProblem(effects) {
  if (effectsLength(effects) > MAX_EFFECTS) return `the request's permitted effects hold more than ${MAX_EFFECTS} characters in all (unknown paths, default deny)`;
  const work = effectWork();
  for (const p of effects) {
    const why = effectProblem(p, work);
    if (why) return why === EXPANDS ? why : `permitted effect '${p}' ${why}`;
  }
  return null;
}

function gate1(ctx, pr, id, kind) {
  const a = ctx.policy.authorization;
  // first, before any reason below names a value of the request: a brief never carries credentials, whatever data
  // classes it declares (gates.md Gate 1, SKILL.md); the classes and fields are named, never the value
  if (ctx.secrets.length) {
    return `credential-shaped value in the request (${findingsText(ctx.secrets)}): a brief never carries credentials; denied before any transmission to ${PROVIDER} (value not shown)`;
  }
  for (const c of ctx.req.dataClasses) {
    if (a['data-classes-forbidden'].includes(c)) return `data class '${c}' is forbidden (${a['data-classes-forbidden'].join(', ')}); denied before any transmission to ${PROVIDER}`;
  }
  for (const c of ctx.req.dataClasses) {
    if (!a['data-classes-permitted'].includes(c)) return `data class '${c}' not covered by authorization (default deny)`;
  }
  if (!pr) return `unknown profile '${id}' (default deny)`;
  if (!ctx.category) return `unknown category '${ctx.req.category}' (default deny)`;
  if (!a.destinations.some((d) => d.split(/\s/)[0] === PROVIDER)) return `destination ${PROVIDER} not covered by authorization`;
  // once for the request, not once per candidate
  if (ctx.effects === undefined) ctx.effects = effectsProblem(ctx.req.permittedEffects);
  if (ctx.effects) return ctx.effects;
  const rules = a['project-stop-rules'];
  const stop = ctx.req.projectStop;
  if (stop.redSuite) return `project stop: ${rules[0]}`;
  if (stop.gateOff) return `project stop: ${rules[1]}`;
  if (stop.researchGateFailing) return `project stop: ${rules[2]}`;
  const need = requiredIsolation(ctx, kind);
  const cap = ctx.policy.isolation.capability;
  if (ISOLATION.indexOf(need) > ISOLATION.indexOf(cap)) return `isolation ${need} required; host provides at most ${cap}`;
  return null;
}

// Gate 2's fingerprint. It fails closed on a date that is not a day or a time (GPT review of #193, round 46: R46-1):
// loadPolicy refuses one, and computeDecision a policy object that holds one (F12), so this is a second check
function fingerprintProblem(nowMs, pr) {
  for (const f of ['qualified-at', 'expires']) {
    if (pr[f] === undefined || pr[f] === null) return `missing or stale capability fingerprint (${f} null)`;
  }
  for (const f of ['qualified-at', 'expires']) {
    if (dayMs(pr[f]) === null) return `missing or stale capability fingerprint (${f} ${JSON.stringify(pr[f])} is not a calendar day or a time)`;
  }
  // a qualification holds from qualified-at (GPT review of #193, round 47: R47-4): only its end was checked, so a profile
  // qualified tomorrow, or in 2062 by a typo, passed Gate 2 today
  if (nowMs < dayMs(pr['qualified-at'])) return `missing or stale capability fingerprint (qualified-at ${pr['qualified-at']} not reached)`;
  if (nowMs >= dayMs(pr.expires)) return `missing or stale capability fingerprint (expired ${pr.expires})`;
  return null;
}

// the capability walk for one role: the work itself, or the required review (category 'review', its median, its tools).
// tier: the tier the role needs under an enforced policy (D4: held at that tier or above), null when untiered
function capabilities(ctx, pr, id, { category, tokens, tools, tier }) {
  // collect every capability reason, then fail once (run_gates in the fixture runner)
  const reasons = [];
  const fp = fingerprintProblem(ctx.nowMs, pr);
  if (fp) reasons.push(fp);
  const held = heldTier(pr, category);
  if (held === 0) reasons.push(`${id} not qualified for ${category}`);
  else if (tier && held < tierRank(tier)) reasons.push(`${id} not qualified for ${category}@${tier} (holds ${category}@T${held})`);
  const missing = pr.tools === true ? [] : Array.isArray(pr.tools) ? tools.filter((t) => !pr.tools.includes(t)) : tools;
  if (missing.length) reasons.push(`required tools missing on ${id}: ${missing.join(', ')}`);
  if (ctx.req.needsVision && pr.vision !== true) reasons.push(`vision required, ${id} lacks it`);
  const h = pr['headroom-tested'];
  if (!isInt(h, 1)) reasons.push(`context headroom untested on ${id}`);
  else if (!(tokens < h)) reasons.push(`context: ${tokens} tokens not below headroom-tested ${h} on ${id}`);
  return reasons.length ? reasons.join('; ') : null;
}

function gate2(ctx, pr, id) {
  return capabilities(ctx, pr, id, { category: ctx.req.category, tokens: ctx.tokens, tools: ctx.requiredTools, tier: ctx.tier });
}

// gates.md Gate 3: objective checks, or capable independent review, available before start. Structurally (every policy
// but an archived text-rule copy, loadPolicy): each verification name needs its contract (validateContracts), a command
// contract a check that satisfies it, a review contract the required reviewer; a name with no contract blocks
function gate3(ctx) {
  const checks = ctx.req.acceptanceChecks;
  const names = ctx.category.verification;
  let missing;
  if (ctx.textRule) {
    const has = (name) => checks.some((c) => c.command.toLowerCase().includes(name.toLowerCase()) || c.expect.toLowerCase().includes(name.toLowerCase()));
    missing = names.filter((n) => !has(n));
  } else {
    if (names.length === 0) return `verification prerequisite missing: category ${ctx.req.category} names no verification (blocked before start)`;
    const contracts = ctx.policy['verification-contracts'] ?? {};
    missing = [];
    for (const n of names) {
      const c = Object.hasOwn(contracts, n) ? contracts[n] : null;
      if (!c) missing.push(`${n} (no verification contract in the policy)`);
      else if (c.kind === 'command' && !checks.some((k) => satisfies(k, c))) {
        missing.push(`${n} (no acceptance check has ${c['any-of'].map(altText).join(', or ')})`);
      }
    }
  }
  if (missing.length) return `verification prerequisite missing: ${missing.join(', ')} (blocked before start)`;
  if (ctx.reviewNames.length && !ctx.reviewer) {
    const why = Object.entries(ctx.reviewWalk).map(([rid, r]) => `${rid}: ${r}`).join('; ') || 'no candidate other than the lead';
    return `verification prerequisite missing: no candidate passes Gates 1-2 as reviewer for ${ctx.reviewNames.map((n) => `'${n}'`).join(', ')} (${why}) (blocked before start)`;
  }
  return null;
}

function bounds(ctx, pr, kind) {
  const rate = outRate(ctx.policy, pr);
  if (rate === null) return null;
  const work = (ctx.tokens * rate) / 1e6;
  // a positive count of tokens at a positive price costs something, but the product can underflow a double to 0 (one
  // token at 5e-324 per million), which the cash then rounded up from the double left at 0, so a Brief of $0 was handed
  // on (GPT review of #193, round 48:
  // R48-6): the part is named, and Gate 4 refuses it. A price of 0 is a bound of 0, as written
  const lost = (part, tokens, r, v, whose) => (tokens > 0 && r > 0 && v === 0 ? { part, tokens, rate: r, whose } : null);
  // the bound exactly, from the counts and the prices as written, which the cash handed on is rounded up from (F11), and
  // each part exactly, which the part shown is rounded from: a part shown from its double was rounded apart from the
  // all-in, so a direct candidate's one part, $0.00015 at 3000 tokens and $0.05 per million, showed work 0.0001 beside an
  // all-in of 0.0002 (fourteenth break test of #193: H2)
  const workExact = tokensAt(ctx.tokens, rate);
  const none = [0n, 1n];
  if (kind === 'direct') return { work, review: 0, overhead: 0, allIn: work, rate, underflow: lost('work', ctx.tokens, rate, work, pr.model), allInExact: workExact, workExact, reviewExact: none, overheadExact: none };
  const review = ctx.reviewer ? ctx.reviewer.bound : 0;
  const overheadTokens = ctx.policy.economics['delegate-overhead-tokens'];
  const overhead = (overheadTokens * ctx.leadRate) / 1e6;
  const underflow = lost('work', ctx.tokens, rate, work, pr.model)
    ?? (ctx.reviewer ? lost('review', ctx.reviewer.tokens, ctx.reviewer.rate, review, `the reviewer ${ctx.reviewer.id}`) : null)
    ?? lost('overhead', overheadTokens, ctx.leadRate, overhead, `the lead ${ctx.policy.economics['lead-direct-profile']}`);
  const reviewExact = ctx.reviewer ? tokensAt(ctx.reviewer.tokens, ctx.reviewer.rate) : none;
  const overheadExact = tokensAt(overheadTokens, ctx.leadRate);
  const allInExact = addRatio(addRatio(workExact, reviewExact), overheadExact);
  return { work, review, overhead, allIn: work + review + overhead, rate, underflow, allInExact, workExact, reviewExact, overheadExact };
}

function isRepair(ctx, pr) {
  const key = sameKey(profileTuple(ctx.policy, pr));
  const owner = ctx.req.previousResult?.['owner-profile'];
  const ownerPr = owner && ctx.policy.profiles.find((p) => p.id === owner);
  const ownerKey = owner ? (TUPLE.test(owner) ? sameKey(owner) : ownerPr ? sameKey(profileTuple(ctx.policy, ownerPr)) : null) : null;
  return ownerKey === key || ctx.st.dispatchedKeys.has(key);
}

function gate4(ctx, pr, id, kind, out) {
  const st = ctx.st;
  if (!(st.callsUsed + 1 <= st.callsLimit)) return `call slots exhausted: ${st.callsUsed} used + 1 > ${st.callsLimit} calls-per-task`;
  // no route at all for a task over the limit, a fresh profile's included: none was decided for it before (H2)
  if (st.repairsUsed > st.repairsAllowed) return `same-profile repairs exhausted: ${st.repairsUsed} used > ${st.repairsAllowed} allowed (R01-R03)`;
  if (isRepair(ctx, pr) && !(st.repairsUsed + 1 <= st.repairsAllowed)) return `same-profile repairs exhausted: ${st.repairsUsed} used + 1 > ${st.repairsAllowed} allowed (R01-R03); a different profile needs a fresh decision`;
  if (!(ctx.nowMs < ctx.deadlineMs)) return `deadline expired: now ${ctx.req.now} not strictly before ${ctx.deadlineIso}`;
  const b = bounds(ctx, pr, kind);
  if (!b) return `unknown price for ${pr.model}: the bound cannot be computed (no silent zero)`;
  // a finite price times the tokens can still overflow a double: an infinite bound read as eligible, and JSON wrote it as
  // null (R43-2)
  if (!Number.isFinite(b.allIn)) return `the all-in bound for ${pr.model} is not a finite number (work ${b.work}, review ${b.review}, overhead ${b.overhead}): it cannot be bounded (no silent infinity)`;
  // and a positive cost cannot underflow to $0 (R48-6)
  if (b.underflow) return `the ${b.underflow.part} bound for ${pr.model} underflows to $0 (${b.underflow.tokens} tokens at $${b.underflow.rate} per million output tokens, the price of ${b.underflow.whose}: a positive cost): it cannot be bounded (no silent zero)`;
  out.bounds = b;
  out.note = `cash estimate ${usd(b.allIn)}: estimate only, never a strict cap in this host`;
  if (ctx.usage) {
    // the usage windows are this host's finite resource: a fresh reading, no reset since, and a projection within
    // stop-at - lead-reserve for every window, over the same tokens the cash bound counts
    const tokens = usageTokens(ctx, kind);
    const u = usageWalk(ctx.usage.cfg, ctx.usage.reading, ctx.nowMs, tokens, ctx.deadlineMs, ctx.usage.since);
    if (u.reason) return u.reason;
    out.usage = { tokens: tokens.total, projected: u.projected };
    out.note += `; usage window ${u.binding.name} binds: projected ${u.binding.projected} <= ${u.binding.limit}`;
  }
  return null;
}

// the tokens Gate 4 projects: the work for direct; work + the required reviewer's (the review median) + the brief
// overhead for a delegate - the same count the cash bound uses. A countSum: each is a count, their sum need not be (R46-4)
function usageTokens(ctx, kind) {
  if (kind === 'direct') return countSum([['work', ctx.tokens]]);
  const review = ctx.reviewer ? ctx.policy.categories.review['median-tokens'] : 0;
  return countSum([['work', ctx.tokens], ['review', review], ['brief overhead', ctx.policy.economics['delegate-overhead-tokens']]]);
}

function gate5(ctx, pr, id, kind) {
  if (kind !== 'direct') return null;
  if (ctx.req.allowDirect === false) return 'direct unsuitable: allowDirect is false';
  const max = ctx.policy.economics['direct-max-tokens'];
  if (ctx.tokens > max) return `direct unsuitable: ${ctx.tokens} tokens > direct-max-tokens ${max}`;
  return null;
}

function evaluate(ctx, id, kind) {
  const pr = ctx.policy.profiles.find((p) => p.id === id) ?? null;
  const walkthrough = [];
  const out = {};
  let fail = null;
  const gates = [gate1, gate2, gate3, gate4, gate5];
  gates.forEach((g, i) => {
    if (fail) { walkthrough.push({ gate: i + 1, result: 'not-reached' }); return; }
    const reason = g(ctx, pr, id, kind, out);
    if (reason) {
      fail = { gate: i + 1, reason };
      walkthrough.push({ gate: i + 1, result: 'fail', reason });
    } else {
      walkthrough.push(i === 3 ? { gate: 4, result: 'pass', note: out.note } : { gate: i + 1, result: 'pass' });
    }
  });
  if (fail) return { id, kind, eligible: false, 'first-failing-gate': fail.gate, reason: fail.reason, walkthrough };
  const b = out.bounds;
  return {
    id, kind, eligible: true, 'all-in-bound-usd': ratioRounded(b.allInExact, 4), 'work-bound-usd': ratioRounded(b.workExact, 4),
    'review-bound-usd': ratioRounded(b.reviewExact, 4), 'overhead-bound-usd': ratioRounded(b.overheadExact, 4), walkthrough, _allIn: b.allIn, _allInExact: b.allInExact, _rate: b.rate,
    _effort: effortRank(pr.effort), _usage: out.usage ?? null
  };
}

// ties of the all-in bound go to the lower output rate, then the lower effort, then the alphabetical id. The bound
// prices every profile on the same token estimate, but at one model a lower effort spends fewer tokens: calibration-1
// measured it for every model on every task (12 model-task pairs, 36 runs; trace/calibration-1/tokens-and-estimates.md). An unknown effort ranks last
const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];
function effortRank(effort) {
  const i = EFFORTS.indexOf(effort);
  return i === -1 ? EFFORTS.length : i;
}
// The bounds are compared exactly, as they are shown: their doubles ranked a direct $0.0003 (3000 tokens at $0.1 per
// million) above a delegate's equal $0.00027 + $0.00003, whose double sum is 0.00030000000000000003, so the higher output
// rate won a tie both showed as 0.0003 (fourteenth break test of #193: H5)
const byEconomics = (a, b) => compareRatio(a._allInExact, b._allInExact) || a._rate - b._rate || a._effort - b._effort || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);

// gates.md: the gates apply to every profile under consideration, the reviewer included. The required reviewer is
// drawn from the request's candidates (never the lead-direct profile) and walked through Gate 1 and Gate 2 for the
// review category, with headroom against the review median; an unpriced reviewer cannot bound the review. Under an
// enforced policy the walk requires review@T1 (D5): the review of a unit is its own request when the lead dispatches it,
// with its own declared tier, so the unit's tier is not the reviewer's
function reviewerFor(ctx, ids, leadId) {
  const rev = ctx.policy.categories.review;
  const walk = {};
  const pool = [];
  for (const id of ids) {
    if (id === leadId) continue;
    const pr = ctx.policy.profiles.find((p) => p.id === id);
    if (!pr) continue;
    const g1 = gate1(ctx, pr, id, 'delegate');
    const g2 = g1 || !rev ? null : capabilities(ctx, pr, id, { category: 'review', tokens: rev['median-tokens'], tools: rev['required-tools'], tier: ctx.tier ? 'T1' : null });
    const why = g1 ? `gate 1: ${g1}` : !rev ? 'gate 2: the policy has no review category' : g2 ? `gate 2: ${g2}` : outRate(ctx.policy, pr) === null ? `gate 4: unknown price for ${pr.model}` : null;
    // a profile may be named "__proto__": an entry of its own, never the walk's prototype (GPT review of #193, round 40:
    // R40-3; before, such a profile was missing from the decision's review-candidates)
    setOwn(walk, id, why);
    if (!why) pool.push(pr);
  }
  pool.sort((a, b) => outRate(ctx.policy, a) - outRate(ctx.policy, b) || (a.id < b.id ? -1 : 1));
  // with the tokens and the price the bound is their product of, to name a product that underflows (R48-6)
  const reviewer = pool.length ? { id: pool[0].id, bound: (rev['median-tokens'] * outRate(ctx.policy, pool[0])) / 1e6, tokens: rev['median-tokens'], rate: outRate(ctx.policy, pool[0]) } : null;
  return { reviewer, walk };
}

// ---------------------------------------------------------------------------------------------
// decision
// ---------------------------------------------------------------------------------------------
// the policy as loadPolicy checks it, the readings as usageAt reads usage.jsonl and the request as decide reads it, so that
// a value one of them refuses is refused here with its reason, not met as a TypeError where it is used (thirteenth break
// test of #193: F12: a reading utilization of Infinity threw "TypeError: object null is not iterable"), or decided where
// they refuse it (GPT review of #193, round 53: R53-F1: a reading nested 129 deep, or one that holds itself, was decided)
export function computeDecision(req, policy, records = [], catMap = {}, opts = {}) {
  checkRecords(records);
  checkCategoryMap(catMap);
  return decision(req, policy, records, catMap, opts, MAX_JSON_DEPTH);
}
// the decision, with the request nested at most `requestDepth` deep (requestDeeper): MAX_JSON_DEPTH for computeDecision and decide; the
// recheck re-walks the request a decision file stored, which that file's read bounds at MAX_TRACE_JSON_DEPTH - 1, with
// the project-stop state (at most MAX_JSON_DEPTH) in it
function decision(req, policy, records, catMap, { probe = null, readings = [] } = {}, requestDepth) {
  checkPolicyObject(policy, null, POLICY_FROZEN.has(policy));
  if (!Array.isArray(readings)) throw invalid('invalid usage readings: expected a list of usage readings, as usage.jsonl holds');
  // a hole first, then every index: forEach passed a hole over, which latestReading's for...of then read as undefined
  // (GPT review of #193, round 52: R52-F1: readings new Array(1) threw "Cannot read properties of undefined (reading 'ts')")
  const gap = holeIn(readings, 'readings');
  if (gap !== null) throw invalid(`invalid usage readings: ${holeText(gap)}`);
  // one memo for every reading, each walked from its own top as usageAt walks a line (H4)
  const walked = new Map();
  for (let i = 0; i < readings.length; i += 1) {
    // as usageAt reads a line: its depth (R53-F1), then its shape
    if (deeperThan(readings[i], MAX_TRACE_JSON_DEPTH, walked)) throw invalid(`invalid usage readings: reading ${i} ${nestedMore(MAX_TRACE_JSON_DEPTH)}, as usage.jsonl's reader refuses a line that does (a value that holds itself nests without end)`);
    if (!usageRecord(readings[i])) throw invalid(`invalid usage readings: reading ${i} is not a usage reading as usage.jsonl holds (a ts, and per window a utilization, a number in [0, 1], and a resets-at; ts and resets-at ${ISO_TIME})`);
  }
  validateRequest(req, policy, requestDepth);
  const tiering = requestTier(req, policy);
  const optIns = optInsOf(policy, req.hostOptIns);
  const category = Object.hasOwn(policy.categories, req.category) ? policy.categories[req.category] : null;
  const leadId = policy.economics['lead-direct-profile'];
  const leadRate = outRate(policy, policy.profiles.find((p) => p.id === leadId));
  const st = taskState(records, req.taskId, policy);
  assertClock(st, req.now, req.taskId);
  const nowMs = isoMs(req.now);
  const startMs = st.startMs === null ? nowMs : Math.min(st.startMs, nowMs);
  // a whole millisecond, the one isoOf writes: an hours value that is not a whole number of milliseconds made the cap a
  // fraction after now, which Gate 4 read as open and the Brief, written truncated, as reached (GPT review of #193, round
  // 46: R46-2). Down, and counted exactly, so the cap is never later than the policy allows (R47-1); a sum of two whole
  // numbers inside the time range is exact
  const capMs = startMs + hoursMs(policy.accounting.strict['deadline-per-task-hours']);
  const reqDeadlineMs = isoMs(req.deadline);
  // the cap is used only before the request's deadline, and after the task's start: both are times isoMs read, so the
  // capped deadline isoOf writes is one too (R45-5)
  const capped = capMs < reqDeadlineMs;
  const deadlineMs = capped ? capMs : reqDeadlineMs;
  const deadlineIso = capped ? isoOf(capMs) : req.deadline;
  // the names a required independent reviewer satisfies: under the text rule the first that reads 'review', else every
  // name whose contract is a review contract
  const textRule = archivedTextRule(policy);
  const contracts = policy['verification-contracts'] ?? {};
  const reviewNames = !category ? []
    : textRule ? category.verification.filter((v) => /review/i.test(v)).slice(0, 1)
      : category.verification.filter((v) => Object.hasOwn(contracts, v) && contracts[v].kind === 'review');
  const ctx = {
    req, policy, category, st, nowMs, deadlineMs, deadlineIso, leadRate, reviewNames, textRule,
    tokens: req.estimatedTokens ?? category?.['median-tokens'] ?? 0,
    requiredTools: req.requiredTools ?? category?.['required-tools'] ?? [],
    reviewer: null, reviewWalk: {},
    usage: null, tier: tiering.tier, secrets: requestSecretFindings(req)
  };
  if (policy['usage-windows']) {
    const reading = latestReading(readings, nowMs);
    ctx.usage = { cfg: policy['usage-windows'], reading, since: dispatchedSince(records, reading, nowMs) };
  }
  const ids = req.candidates ?? policy.profiles.map((p) => p.id);
  if (reviewNames.length) ({ reviewer: ctx.reviewer, walk: ctx.reviewWalk } = reviewerFor(ctx, ids, leadId));
  const results = ids.map((id) => evaluate(ctx, id, id === leadId ? 'direct' : 'delegate'));
  // a profile walked as a delegate without joining the route choice (the pre-dispatch recheck of a host deviation)
  const probed = probe ? evaluate(ctx, probe, 'delegate') : null;
  const eligible = results.filter((r) => r.eligible).sort(byEconomics);

  let route;
  let chosen = null;
  let specSet = null;
  // the speculative set's members run at once, so Gate 4 projects their summed tokens, as the shared cash bound
  // sums their cash (SW-1); a set that does not fit is not routed speculative
  let specUsage = null;
  let specMiss = null;
  let specRepairs = 0;
  // no eligible candidate => blocked (SKILL.md decision flow step 3, 'No empty-set resurrection'; fixture E01).
  // A profile outside the candidates that would pass is named in Uncertainty as a hint, never routed to.
  let outside = [];
  if (!eligible.length) {
    route = 'blocked';
    outside = policy.profiles.filter((p) => p.id !== leadId && !ids.includes(p.id))
      .map((p) => evaluate(ctx, p.id, 'delegate')).filter((r) => r.eligible).sort(byEconomics).map((r) => r.id);
  } else {
    const delegates = eligible.filter((r) => r.kind === 'delegate');
    const slots = st.callsLimit - st.callsUsed;
    const speculate = optIns.speculative && req.uncertainty === 'high' && delegates.length >= 2 && slots >= 2;
    const set = delegates.slice(0, 2);
    // each member that would be a repair is one, and so is a second of one identity: the set must fit the repairs left,
    // and its Brief's attempts leave out as many (twenty-first break test of #193: H5)
    const members = set.map((r) => policy.profiles.find((p) => p.id === r.id));
    const keys = members.map((p) => sameKey(profileTuple(policy, p)));
    if (speculate) specRepairs = members.filter((p, i) => isRepair(ctx, p) || keys.indexOf(keys[i]) < i).length;
    if (st.repairsUsed + specRepairs > st.repairsAllowed) specMiss = `the set's same-profile repairs do not fit: ${st.repairsUsed} used + ${specRepairs} > ${st.repairsAllowed} allowed`;
    if (speculate && !specMiss && ctx.usage) {
      // each member's tokens are a count, their sum need not be (R46-4): past 2^53 - 1 the reason names the members
      const sum = countSum(set.map((r) => [r.id, r._usage.tokens]));
      const u = usageWalk(ctx.usage.cfg, ctx.usage.reading, nowMs, sum, deadlineMs, ctx.usage.since);
      if (u.reason) specMiss = `the set's summed usage projection${sum.total === null ? '' : `, ${sum.total} tokens,`} does not fit: ${u.reason}`;
      else specUsage = { tokens: sum.total, projected: u.projected };
    }
    if (speculate && !specMiss) {
      route = 'speculative';
      chosen = set[0];
      specSet = {
        candidates: set.map((r) => ({ profile: r.id, weight: 1.0 })), 'max-parallel': set.length,
        'shared-budget': { cash: cashCeil(set.reduce((s, r) => addRatio(s, r._allInExact), [0n, 1n])), calls: set.length, 'cash-basis': 'estimate-only' },
        'cancel-policy': 'first-success', 'winner-owns': true
      };
      validateSpeculativeSet(specSet, { callsRemaining: slots });
    } else {
      chosen = eligible[0];
      route = chosen.kind === 'direct' ? 'direct' : 'delegate';
    }
  }

  const pr = chosen ? policy.profiles.find((p) => p.id === chosen.id) : null;
  const uncertainty = [CASH_UNCERTAINTY];
  uncertainty.push(ctx.usage ? `usage windows: coefficients host-declared (${ctx.usage.cfg['coefficient-basis']})` : USAGE_OFF);
  if (optIns['nested-allowed']) uncertainty.push('nested-allowed opt-in refused: this host cannot produce or enforce a NestedBrief (spec-v2 §14)');
  if (req.uncertainty === 'high' && route !== 'speculative') uncertainty.push(`uncertainty high; speculative not used (${specMiss ?? (optIns.speculative ? 'fewer than two eligible delegates or call slots' : 'no host opt-in')})`);
  if (outside.length) uncertainty.push(`not among candidates: ${outside.join(', ')} would pass all five gates (hint only; the route stays blocked, and a fresh decision must list it as a candidate)`);
  const { proposals } = learn(policy, records, catMap);
  const pending = [...proposals, ...expiryFlags(policy, nowMs)].filter((p) => chosen && p.profile === chosen.id);
  for (const p of pending) uncertainty.push(`pending proposal (not applied): ${proposalText(p)}`);
  // D3: a declared tier against an untiered policy has no effect, and says so
  if (tiering.tier === null && tiering.declared) uncertainty.push(TIERS_OFF);

  const isolation = route === 'blocked' ? 'none' : requiredIsolation(ctx, route === 'direct' ? 'direct' : 'delegate');
  const isolationReason = {
    blocked: 'blocked: nothing is dispatched, nothing to isolate',
    direct: isolation === 'none' ? 'Gate 5: the lead works inline on a low-risk bounded task (<= direct-max-tokens)' : `Gate 1/3: ${category?.risk}-risk work; the lead keeps a ${isolation} even inline`,
    delegate: `Gate 1: concurrent workers in this host never share a tree; Gate 5: the delegated unit owns its ${isolation} (host capability ${policy.isolation.capability})`,
    speculative: `Gate 5: each speculative candidate owns its ${isolation}; losers are cancelled`
  }[route];

  let brief = null;
  let fingerprint = null;
  if (route === 'delegate' || route === 'speculative') {
    const repair = route === 'speculative' ? specRepairs : isRepair(ctx, pr) ? 1 : 0;
    const nonGoals = [...req.nonGoals];
    if (!nonGoals.some((g) => /nest|recursive/i.test(g))) nonGoals.push('no recursive delegation (nested-allowed: false)');
    brief = {
      objective: req.objective,
      acceptance: { checks: req.acceptanceChecks.map((c) => ({ command: c.command, expect: c.expect })) },
      sources: [...req.sources],
      'permitted-effects': [...req.permittedEffects],
      'non-goals': nonGoals,
      isolation,
      'branch-hint': branchHint(req.unit),
      allowance: { cash: route === 'speculative' ? specSet['shared-budget'].cash : cashCeil(chosen._allInExact), calls: st.callsLimit - st.callsUsed, deadline: deadlineIso, 'cash-basis': 'estimate-only' },
      attempts: st.repairsAllowed - st.repairsUsed - repair,
      'stop-triggers': [
        `verification failure -> outcome record, then a fresh decision; at most ${st.repairsAllowed} same-profile repair per task`,
        'repairs exhausted -> fresh Holdshort decision (no ownership transfer without it)',
        `call slots exhausted (${st.callsLimit} per task) -> blocked`,
        `deadline ${deadlineIso} reached -> blocked`,
        'project stop rule -> blocked'
      ],
      ownership: 'worker',
      'nested-allowed': false,
      'max-nesting-depth': 1,
      // D6: additive (spec-v2 §13); the recheck recomputes it, so the fingerprint binds the tier
      ...(tiering.tier ? { 'difficulty-tier': tiering.tier } : {})
    };
    validateBrief(brief, { callsRemaining: st.callsLimit - st.callsUsed, repairsAllowed: st.repairsAllowed, now: req.now });
    fingerprint = briefFingerprint(brief);
  }

  const risk = category?.risk;
  const difficulty = !category || risk === 'high' || req.uncertainty === 'high' ? 'high-or-ambiguous' : risk === 'low' ? 'trivial' : 'moderate';
  const owner = { direct: 'orchestrator', delegate: 'worker', speculative: 'worker', blocked: 'none' }[route];
  let profileLine = 'none — blocked';
  if (route === 'speculative') profileLine = specSet.candidates.map((c) => profileTuple(policy, policy.profiles.find((p) => p.id === c.profile))).join(' | ');
  else if (route !== 'blocked') profileLine = profileTuple(policy, pr);
  let allIn = null;
  if (route === 'speculative') allIn = specSet['shared-budget'].cash;
  else if (route !== 'blocked') allIn = chosen['all-in-bound-usd'];
  const reservations = allIn === null ? 'unknown/blocked'
    : `${usd(allIn)} conservative all-in bound, estimate only (work ${usd(chosen['work-bound-usd'])} + review ${usd(chosen['review-bound-usd'])} + brief overhead ${usd(chosen['overhead-bound-usd'])}${route === 'speculative' ? ', first candidate; the set sums its candidates' : ''})`;
  const left = deadlineMs - nowMs;
  const capNote = capped ? `; capped by deadline-per-task-hours ${policy.accounting.strict['deadline-per-task-hours']}` : '';
  const deadlineLine = left > 0
    ? `open until ${deadlineIso} (${Math.floor(left / 3600000)}h ${Math.floor((left % 3600000) / 60000)}m left${capNote})`
    : `expired at ${deadlineIso} (now ${req.now} is not strictly before it)`;
  const maxDepth = optIns['nested-allowed'] ? 0 : optIns['max-nesting-depth'];

  const lines = [
    ['Difficulty', difficulty], ...(tiering.tier ? [['DifficultyTier', tiering.tier]] : []), ['Route', route], ['Profile', profileLine], ['Isolation', isolation],
    ['IsolationReason', isolationReason], ['Owner', owner], ['HumanGate', optIns['human-gate']], ['NestedAllowed', 'no'],
    ['MaxNestingDepth', String(maxDepth)], ['Reservations', reservations],
    ['Calls', `${st.callsUsed} / ${st.callsLimit}`], ['Deadline', deadlineLine], ['Uncertainty', uncertainty.join('; ')]
  ].map(([k, v]) => `${`${k}:`.padEnd(19)}${v}`);
  const idWidth = Math.max(16, ...results.map((r) => r.id.length + 1));   // a space after the longest id (P2-4)
  const walk = results.map((r) => `  ${r.id.padEnd(idWidth)}${r.kind.padEnd(10)}${r.eligible ? `eligible, all-in ${usd(r._allIn)}` : `gate ${r['first-failing-gate']}: ${r.reason}`}`);
  let text = `${lines.join('\n')}\n${ADVISORY}\nGate walk (${route === 'blocked' ? 'first failing gate and reason per candidate' : 'per candidate'}):\n${walk.join('\n')}\n`;
  if (specSet) text += `SpeculativeSet:\n${JSON.stringify(specSet, null, 2)}\n`;
  if (brief) text += `Brief:\n${JSON.stringify(brief, null, 2)}\n`;

  const strip = (r) => Object.fromEntries(Object.entries(r).filter(([k]) => !k.startsWith('_') && k !== 'id'));
  const chosenUsage = route === 'speculative' ? specUsage : chosen?._usage;
  const usage = ctx.usage ? usageBlock(ctx.usage.cfg, ctx.usage.reading, nowMs, chosenUsage?.projected ?? null, ctx.usage.since) : null;
  const usageFields = ctx.usage ? { 'usage-tokens': chosenUsage?.tokens ?? null } : {};
  return {
    route, profile: route === 'blocked' ? null : chosen.id, 'profile-tuple': route === 'blocked' ? null : profileTuple(policy, pr),
    isolation, 'isolation-reason': isolationReason, owner, 'human-gate': optIns['human-gate'], 'nested-allowed': false,
    'max-nesting-depth': maxDepth, difficulty, ...(tiering.tier ? { 'difficulty-tier': tiering.tier } : {}), 'estimated-tokens': ctx.tokens,
    'all-in-bound-usd': allIn, candidates: Object.fromEntries(results.map((r) => [r.id, strip(r)])),
    'eligible-ordered': eligible.map((r) => r.id), 'eligible-outside-candidates': outside, 'speculative-set': specSet, uncertainty,
    advisory: ADVISORY_TEXT, 'pending-proposals': pending, deadline: deadlineIso, 'deadline-capped': capped,
    'review-profile': ctx.reviewer?.id ?? null, 'review-candidates': ctx.reviewWalk, brief, 'brief-fingerprint': fingerprint, text,
    counters: counters(st), usage, ...usageFields, ...(probed ? { probe: strip(probed) } : {})
  };
}

function policyBindings(policy) {
  return {
    'policy-revision': policy['policy-revision'] ?? null, 'policy-sha256': POLICY_SHA256.get(policy),
    holdshort: policy.holdshort ?? null, harness: `${policy.harness.id}@${policy.harness.version ?? 'unknown'}`,
    // where it was read, when that was <root>/trace/policies/: its bytes do not tell, and there an archived revision is
    // read by its old rules (loadPolicyAs). The copy decide keeps always stands there, so replay goes by this and not
    // by the copy's place (Codex's first review of #364)
    ...(POLICY_FROZEN.has(policy) ? { 'policy-read-from': 'trace/policies' } : {})
  };
}

// the digest of a decision file: of all it holds but the digest itself, so of the request, the policy's sha256, the
// decision and the Brief. Another policy gives another digest also where the route and the Brief stay the same
function decisionSha256(file) {
  const { 'decision-sha256': _, ...rest } = file;
  return sha256(canonicalJson(rest));
}

// the decision file decide writes, from its inputs alone, so that replay makes it again
function decisionFile(req, policy, records, catMap, readings) {
  const d = decision(req, policy, records, catMap, { readings }, MAX_JSON_DEPTH);
  const st = taskState(records, req.taskId, policy);
  const { text, brief, 'brief-fingerprint': fp, counters: ctr, ...decided } = d;
  // a request Gate 1 denied for a credential-shaped value is stored with every such span redacted (gates.md Gate 1:
  // checked before any cache write); its digest is of the stored copy, so the file stays self-consistent
  // and as the file will hold it: a library caller's request can hold what JSON writes as something else (a Date, any
  // object with toJSON), and a digest of the object was then not the file's, which dispatch and every later decide refuse
  const stored = JSON.parse(JSON.stringify(requestSecretFindings(req).length ? redactDeep(req) : req));
  const file = JSON.parse(JSON.stringify({
    request: stored,
    'inputs-sha256': sha256(canonicalJson(stored)),
    bindings: policyBindings(policy),
    'ledger-before': { 'last-seq': st.lastSeq, ...ctr },
    decision: decided,
    estimates: { basis: 'estimate-only', 'cost-bound-rule': policy.accounting['cost-bound-rule'] ?? null, 'all-in-bound-usd': d['all-in-bound-usd'] },
    accounting: { mode: policy.accounting.mode, 'cash-spent': null, 'cash-cap': null, note: 'no per-call USD accounting in this host; spend is unknown, never zero' },
    brief,
    'brief-fingerprint': fp,
    'ledger-seq': st.lastSeq + 1
  }));
  return { d, file: { ...file, 'decision-sha256': decisionSha256(file) } };
}

// the policy a decision was made under, kept byte for byte as trace/policies/<its sha256>.json before the decision is
// written, so that no decision stands without it (six decisions of October 2026 cannot be made again: their policies
// were kept nowhere; README 'Replaying a decision'). A file that stands there is read and never replaced: with other
// bytes than its name says, nothing is decided. The trace lock is held, and the file is written beside its path and
// renamed over it, so that a stopped run leaves no part of it under the name
const keptPolicy = (traceDir, sum) => join(traceDir, 'policies', `${sum}.json`);
function keepPolicy(traceDir, policy) {
  const sum = POLICY_SHA256.get(policy);
  const path = keptPolicy(traceDir, sum);
  const name = `policies/${sum}.json`;
  // the trace itself holds the policy: committed, a link keeps the way to it and not its bytes
  const link = (p) => { try { return lstatSync(p).isSymbolicLink(); } catch { return false; } };
  for (const [p, what] of [[dirname(path), 'the trace\'s policies folder'], [path, name]]) {
    if (link(p)) throw new RouterError(4, `${what} is a link, and the policy is kept in the trace itself; it is left as it is and nothing is decided: move it away, then decide again`);
  }
  if (!stands(path)) {
    const first = 'the policy is kept before its decision is written, so nothing is decided';
    try {
      makeTraceDir(dirname(path));
      replaceWhole(path, POLICY_BYTES.get(policy));
    } catch (e) {
      throw new RouterError(4, e instanceof RouterError ? `${e.message}; ${first}` : `cannot write ${name} (${e?.code ?? 'error'}): ${first}`);
    }
  }
  let found;
  try { found = sha256(readRegular(path).bytes); } catch (e) { throw new RouterError(4, `the policy kept as ${name} cannot be read (${e?.code ?? 'error'}); nothing is decided`); }
  if (found !== sum) throw new RouterError(4, `${name} does not hold the policy its name says (its sha256 is ${found}); it is left as it is and nothing is decided: move it away, then decide again`);
}

export function decide(req, opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'decide', () => decideLocked(req, opts), { waitMs: opts.lockWaitMs });
}
function decideLocked(req, { policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE } = {}) {
  checkInputDepth(req, 'the request', 'invalid request: ', requestDeeper);
  const policy = loadPolicy(policyPath);
  const { records, read } = ledgerAt(traceDir, true);
  const readings = policy['usage-windows'] ? readUsage(traceDir) : [];
  const { d, file } = decisionFile(req, policy, records, categoryMap(traceDir, records), readings);
  const { text, brief, 'brief-fingerprint': fp, counters: ctr } = d;
  const seq = file['ledger-seq'];
  const dir = join(traceDir, 'decisions');
  const decisionPath = join(dir, `${req.taskId}-${seq}.json`);
  const decisionText = `${JSON.stringify(file, null, 1)}\n`;
  const { marked: record, line } = ledgerLine(policy, {
    'task-id': req.taskId, seq, kind: 'decision', ts: req.now, profile: d['profile-tuple'], counters: ctr,
    deadline: d.deadline, 'brief-fingerprint': fp, detail: `route ${d.route}`,
    'outcome-ref': null,
    // additive (spec-v2 §13): the decision file's digest, so that a file with it taken out is not read as an older one
    'decision-sha256': file['decision-sha256'],
    // additive (spec-v2 §13, D6): the request's difficulty tier under an enforced policy
    ...('difficulty-tier' in d ? { 'difficulty-tier': d['difficulty-tier'] } : {}),
    // additive (spec-v2 §13): the tokens Gate 4 projected for the chosen profile, so dispatch re-checks that count
    ...('usage-tokens' in d ? { 'usage-tokens': d['usage-tokens'] } : {}),
    ...(d['speculative-set'] ? { 'speculative-profiles': d['speculative-set'].candidates.map((c) => c.profile), 'speculative-calls': d['speculative-set']['shared-budget'].calls } : {})
  });
  // the policy's bytes are written too, and hold what its parsed values, which loadPolicy scanned, do not (a key given twice)
  checkWrites([{ name: `decision file ${req.taskId}-${seq}.json`, text: decisionText }, line,
    { name: `policies/${POLICY_SHA256.get(policy)}.json`, text: POLICY_BYTES.get(policy).toString('utf8') }]);
  keepPolicy(traceDir, policy);
  writeRecorded(`decision file ${req.taskId}-${seq}.json`, decisionPath, decisionText, traceDir, line, read);
  return { route: d.route, text, decision: d, brief, briefFingerprint: fp, decisionPath, record };
}

// a stored decision made again from what the trace keeps: its request, its policy (trace/policies/, by its sha256), the
// ledger before it and the usage readings taken by its time. Returns the file as stored and as this adapter makes it now;
// nothing is written. The words of a Brief are the adapter's own, so an older decision may need the adapter of its day (README
// 'Replaying a decision'); a request stored redacted cannot give the same decision again
export function replay(taskId, seq, { traceDir = DEFAULT_TRACE } = {}) {
  checkTaskId(taskId);
  const records = readLedger(traceDir);
  const at = records.findIndex((r) => r.kind === 'decision' && r['task-id'] === taskId && r.seq === seq);
  if (at < 0) throw refused(`no decision of task ${taskId} at seq ${seq}`);
  const stored = storedDecision(traceDir, taskId, records[at]);
  const sum = stored.bindings?.['policy-sha256'];
  const dir = join(traceDir, 'policies');
  const holds = (f) => { try { return sha256(readRegular(join(dir, f)).bytes) === sum; } catch { return false; } };
  const kept = !isStr(sum) || !existsSync(dir) ? undefined : [`${sum}.json`, ...folderNames(dir, 'policies folder of the trace').sort()].find(holds);
  if (!kept) throw refused(`the policy decision seq ${seq} of ${taskId} was made under (sha256 ${sum}) is not in the trace\'s policies folder: it cannot be made again`);
  // read as decide read it, whatever the copy's place. A decision from before decisions had a digest does not say how: an
  // archived revision was then read by the old rules, the only ones there were. Its typed references are not resolved
  // again: they were when it was decided, they only let a policy load or not, and where they lie is not recorded
  const policy = loadPolicyAs(join(dir, kept), null, !Object.hasOwn(stored, 'decision-sha256') || stored.bindings['policy-read-from'] === 'trace/policies');
  const before = records.slice(0, at);
  const readings = policy['usage-windows'] ? readUsage(traceDir).filter((u) => isoMs(u.ts) <= isoMs(stored.request.now)) : [];
  return { stored, again: decisionFile(stored.request, policy, before, categoryMap(traceDir, before), readings).file };
}

// ---------------------------------------------------------------------------------------------
// dispatch, outcome, status, rate
// ---------------------------------------------------------------------------------------------
// whether a decision file is still the one decide wrote, by what tells it: its request by its inputs-sha256, and its
// difficulty tier by the ledger's decision record (`rec`, when there is one); null when it is, else what differs. Neither
// was read, so a request edited after its decision was dispatched as decided, and a tier edited from T1 to T3 counted the
// outcome, and backed a typed reference, at T3 (review of f926e30e: B15). It tells an edit, not one that writes the digest
// anew: the ledger holds no category
function editOf(j, rec) {
  if (j['inputs-sha256'] !== sha256(canonicalJson(j.request))) return 'its request is not the one its inputs-sha256 names';
  if (rec && (j['brief-fingerprint'] ?? null) !== (rec['brief-fingerprint'] ?? null)) return "its brief-fingerprint is not its ledger decision's";
  const tier = j.decision?.['difficulty-tier'];
  if (tier !== undefined && !TIERS.includes(tier)) return 'its difficulty-tier is not T1, T2 or T3';
  if (rec && (tier ?? null) !== (rec['difficulty-tier'] ?? null)) return "its difficulty-tier is not its ledger decision's";
  return null;
}
// the same for a file without a ledger seq, or at one that is no decision of its task's: the tier and the Brief it names together are one of its task's decisions'
function strayOf(j, records) {
  const of = records.filter((r) => r.kind === 'decision' && r['task-id'] === j.request.taskId);
  const same = (r, k, v) => (r[k] ?? null) === (v ?? null);
  return !of.length || of.some((r) => same(r, 'difficulty-tier', j.decision?.['difficulty-tier']) && same(r, 'brief-fingerprint', j['brief-fingerprint'])) ? null : "its difficulty-tier and brief-fingerprint are no ledger decision's of its task";
}
// the decision file behind a ledger decision record: the stored request is what the recheck re-walks
function storedDecision(traceDir, taskId, dec) {
  const path = join(traceDir, 'decisions', `${taskId}-${dec.seq}.json`);
  if (!existsSync(path)) throw refused(`decision file ${taskId}-${dec.seq}.json is missing: the route cannot be rechecked before dispatch, and unknown evidence invalidates it (gates.md 'Qualification, freshness and pre-dispatch binding' item 3); decide again`);
  let bytes;
  try { bytes = readRegular(path).bytes; } catch (e) { throw new RouterError(4, `decision file ${taskId}-${dec.seq}.json cannot be read (${e?.code ?? 'error'})`); }
  let j;
  try { j = JSON.parse(bytes.toString('utf8')); } catch { throw new RouterError(4, `decision file ${taskId}-${dec.seq}.json is unparseable`); }
  if (nestsDeeper(j, MAX_TRACE_JSON_DEPTH)) throw new RouterError(4, `decision file ${taskId}-${dec.seq}.json ${nestedMore(MAX_TRACE_JSON_DEPTH)}`);
  if (j?.['ledger-seq'] !== dec.seq || j.request?.taskId !== taskId || (j['brief-fingerprint'] ?? null) !== dec['brief-fingerprint']) {
    throw new RouterError(4, `decision file ${taskId}-${dec.seq}.json does not match ledger decision seq ${dec.seq}`);
  }
  // and its Brief, the one handed to the worker, is the one its brief-fingerprint, which the ledger holds, names
  const edited = editOf(j, dec) ?? ((j.brief == null ? null : briefFingerprint(j.brief)) === (j['brief-fingerprint'] ?? null) ? null : 'its Brief is not the one its brief-fingerprint names')
    // and all of it, its policy's sha256 too, is what the digest the ledger holds names. Only a decision with a digest in
    // neither place is an older one: taken out of the file, or of the ledger record, it is refused
    ?? (![dec, j].some((x) => Object.hasOwn(x, 'decision-sha256')) || [j['decision-sha256'], decisionSha256(j)].every((x) => x === dec['decision-sha256']) ? null : 'it is not the file its ledger decision\'s decision-sha256 names');
  if (edited) throw new RouterError(4, `decision file ${taskId}-${dec.seq}.json was changed after it was decided: ${edited}; decide again`);
  return j;
}

// gates.md 'Qualification, freshness and pre-dispatch binding' items 3-4: immediately before dispatch, re-walk the
// stored request against the current policy, ledger and clock. Changed, expired or revoked evidence invalidates
// the route; revocation always wins over the stored decision.
function recheck({ traceDir, policy, records, readings, taskId, dec, route, profileId, now, projectStop, deviation }) {
  const stored = storedDecision(traceDir, taskId, dec);
  // the re-walk sees the ledger as the decision did: the dispatches made under this same decision (the other members
  // of a speculative set) are its own consumption, not changed evidence; dispatch counts them against the slots itself
  const own = (r) => r['task-id'] === taskId && r.kind === 'dispatch' && r['decision-seq'] === dec.seq;
  // the stop rules are re-walked with the lead's current state, never the snapshot taken at decide time
  let again;
  try {
    again = decision({ ...stored.request, now, projectStop }, policy, records.filter((r) => !own(r)), {}, { probe: deviation ? profileId : null, readings }, MAX_TRACE_JSON_DEPTH - 1);
  } catch (e) {
    // a stored request the current rules no longer take (a tier below its floor) is a route that no longer holds
    if (e instanceof RouterError && e.code === 2) throw refused(`pre-dispatch recheck refused ${profileId} (decision seq ${dec.seq}): ${e.message}; decide again`);
    throw e;
  }
  if (deviation) {
    // a deviation is allowed only to a profile that passes Gates 1-4 on the same request (spec-v2 §11.2, §11.10, §12)
    const p = again.probe;
    if (!p.eligible) throw refused(`pre-dispatch recheck refused deviation ${profileId} (decision seq ${dec.seq}): gate ${p['first-failing-gate']}: ${p.reason}; a host deviation must still pass Gates 1-4 (spec-v2 §11.2)`);
    // the deviating worker is handed the decided Brief too (README step 2), so it is bound the same way (R3-1)
    assertBriefUnchanged(stored, again, dec);
    assertPolicyUnchanged(stored, policy, dec);
    return;
  }
  // the profile named on the command line is read as an own entry only (R40-3)
  const c = ownValue(again.candidates, profileId);
  if (!c?.eligible) {
    const why = c ? `gate ${c['first-failing-gate']}: ${c.reason}` : 'not among the request\'s candidates';
    throw refused(`pre-dispatch recheck refused ${profileId} (decision seq ${dec.seq}): ${why}; changed, expired or revoked evidence invalidates the route (gates.md pre-dispatch binding); decide again`);
  }
  const choice = route === 'speculative'
    ? again['eligible-ordered'].filter((id) => again.candidates[id].kind === 'delegate').slice(0, 2)
    : again.route === 'delegate' ? [again.profile] : [];
  if (!choice.includes(profileId)) {
    throw refused(`pre-dispatch recheck: the route changed since decision seq ${dec.seq} (now ${again.route}${again.profile ? ` ${again.profile}` : ''}); decide again`);
  }
  assertBriefUnchanged(stored, again, dec);
  assertPolicyUnchanged(stored, policy, dec);
}

// a decision waits between decide and dispatch, and is dispatched only under the policy it was made under (the owner,
// 2026-12-08): an edit that left the route and the Brief as they were was dispatched, and its record named no policy. The
// checks before this one say what an edit changed; this one refuses the rest. A decision recorded before decisions had a
// digest is held to those alone, as it was; the ledger tells which it is (storedDecision)
function assertPolicyUnchanged(stored, policy, dec) {
  if (!Object.hasOwn(dec, 'decision-sha256')) return;
  const was = stored.bindings['policy-sha256'];
  const is = POLICY_SHA256.get(policy);
  if (was !== is) throw refused(`pre-dispatch recheck: the policy changed since decision seq ${dec.seq} (sha256 ${was.slice(0, 12)}..., now ${is.slice(0, 12)}...), though the route and the Brief did not; decide again`);
}

// gates.md binding item 3: the worker is handed the decided Brief, so its allowance (calls, deadline, attempts,
// cash) must still be what the current policy, ledger and clock give; a changed Brief invalidates the route
function assertBriefUnchanged(stored, again, dec) {
  if (again['brief-fingerprint'] !== stored['brief-fingerprint']) {
    const changed = Object.keys({ ...stored.brief, ...again.brief }).sort()
      .filter((k) => canonicalJson(stored.brief?.[k] ?? null) !== canonicalJson(again.brief?.[k] ?? null));
    throw refused(`pre-dispatch recheck: the Brief changed since decision seq ${dec.seq}; decide again (changed: ${changed.join(', ') || 'fingerprint'})`);
  }
}

export function dispatch(taskId, profileId, opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'dispatch', () => dispatchLocked(taskId, profileId, opts), { waitMs: opts.lockWaitMs });
}
function dispatchLocked(taskId, profileId, { policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE, now = new Date().toISOString(), deviation = null, projectStop = null } = {}) {
  checkTaskId(taskId);
  if (isoMs(now) === null) throw invalid(`--now must be ${ISO_TIME}`);
  // the reason is written to the ledger and printed as given (break test of #193: H11)
  if (isStr(deviation) && secretClassesOf(deviation).length) throw invalid(`--deviation is shaped like a credential (${secretClassesOf(deviation).join(', ')}); it is written to the ledger as given, so nothing is written`);
  // gates.md binding item 3 rechecks current permission: Gate 1's project stops are part of it, so no default
  // a hole and its depth first, as for every input (R53-F2), then its shape (GPT review of #193, round 39: R39-2; the
  // shape check read it first, so a malformed state nested too deeply was named as malformed)
  checkInputDepth(projectStop, 'the project-stop state', 'invalid project-stop state: ');
  if (!isProjectStop(projectStop)) throw invalid(`dispatch needs the current project-stop state: ${PROJECT_STOP_USAGE} (missing or malformed; each of redSuite, gateOff, researchGateFailing a boolean)`);
  const policy = loadPolicy(policyPath);
  const pr = policy.profiles.find((p) => p.id === profileId);
  if (!pr) throw invalid(`unknown profile ${redactText(String(profileId))}`);
  const { records, read } = ledgerAt(traceDir, true);
  const st = taskState(records, taskId, policy);
  assertClock(st, now, taskId);
  const dec = st.lastDecision;
  if (!dec) throw refused(`no decision recorded for task ${taskId}; run decide first`);
  const route = /^route (\S+)/.exec(dec.detail)?.[1] ?? 'unknown';
  if (route === 'blocked') throw refused(`latest decision for ${taskId} is blocked (seq ${dec.seq}); a blocked result is never overridden (spec-v2 §11.2)`);
  if (route !== 'delegate' && route !== 'speculative') throw refused(`latest decision for ${taskId} is ${route}; nothing to dispatch without a fresh decision`);
  if (st.lastOutcomeSeq > dec.seq) throw refused(`an outcome (seq ${st.lastOutcomeSeq}) follows the latest decision (seq ${dec.seq}); decide again with previousResult first`);
  const decided = route === 'speculative' ? dec['speculative-profiles'] ?? [tupleId(dec.profile)] : [tupleId(dec.profile)];
  const after = st.records.filter((r) => r.kind === 'dispatch' && r.seq > dec.seq);
  if (route === 'delegate' && after.length) throw refused(`decision seq ${dec.seq} for ${taskId} was already dispatched (seq ${after[0].seq}); decide again`);
  if (after.some((r) => tupleId(r.profile) === profileId)) throw refused(`decision seq ${dec.seq} already dispatched ${profileId}`);
  const asDecided = decided.includes(profileId);
  if (route === 'speculative') {
    // spec-v2 §8.4: the shared budget is a hard ceiling across the entire set; a record without the ceiling
    // (written before it was stored) is held to the set's size, which is what the adapter emits as calls
    const ceiling = isInt(dec['speculative-calls'], 1) ? dec['speculative-calls'] : decided.length;
    if (after.length >= ceiling) throw refused(`speculative set of decision seq ${dec.seq} has used its shared budget: ${after.length} of ${ceiling} calls dispatched; the shared budget is a hard ceiling across the set (spec-v2 §8.4); decide again`);
    if (!asDecided) throw refused(`decision seq ${dec.seq} is speculative: dispatching ${profileId} outside its set (${decided.join(', ')}) is refused; a speculative route admits no host deviation (its shared budget is a hard ceiling, spec-v2 §8.4); decide again`);
  }
  // the lead-direct profile is walked only as `direct` (Gate 5's direct-max-tokens bound); a deviation probe walks
  // every profile as a delegate, so without this the lead could be dispatched as a worker past that bound
  const leadId = policy.economics['lead-direct-profile'];
  if (!asDecided && profileId === leadId) throw refused(`${profileId} is the lead-direct profile (economics.lead-direct-profile): it works direct only, up to direct-max-tokens ${policy.economics['direct-max-tokens']}, and is never dispatched as a delegated worker, --deviation or not (Gate 5); decide again`);
  if (!asDecided && !isStr(deviation)) throw refused(`decided ${decided.join(', ')}; dispatching ${profileId} is a host deviation: pass --deviation <reason> to record it`);
  if (!(isoMs(now) < isoMs(dec.deadline))) throw refused(`deadline ${dec.deadline} reached: now ${now} is not strictly before it`);
  if (!(st.callsUsed + 1 <= st.callsLimit)) throw refused(`call slots exhausted: ${st.callsUsed} used + 1 > ${st.callsLimit} calls-per-task`);
  const key = sameKey(profileTuple(policy, pr));
  const prior = st.dispatchedKeys.get(key);
  const repair = Boolean(prior);
  if (repair && !(st.repairsUsed + 1 <= st.repairsAllowed)) throw refused(`same-profile repairs exhausted for ${taskId}: ${st.repairsUsed} used + 1 > ${st.repairsAllowed} allowed (R01-R03)`);
  // the decided Brief's attempts assume the decided profile's repair status; a deviation that would be a repair
  // under a Brief decided for a fresh profile (or the reverse) hands the worker the wrong attempts (R3-1)
  if (!asDecided) {
    const decidedRepair = decided.some((id) => { const dp = policy.profiles.find((p) => p.id === id); return dp ? st.dispatchedKeys.has(sameKey(profileTuple(policy, dp))) : false; });
    if (repair !== decidedRepair) {
      const attempts = st.repairsAllowed - st.repairsUsed - (decidedRepair ? 1 : 0);
      throw refused(repair
        ? `deviation to ${profileId} would be a same-profile repair under a Brief decided for a fresh profile (attempts ${attempts}); decide again with ${profileId} among the candidates`
        : `deviation to ${profileId} would be a fresh dispatch under a Brief decided for a same-profile repair (attempts ${attempts}); decide again with ${profileId} among the candidates`);
    }
  }
  // reconcile first (SKILL.md 'Hard prohibitions', spec-v2 §7 and §12): any earlier dispatch of the task, of any
  // profile, whose acceptance is unknown (no later outcome naming its dispatch-seq) holds every further dispatch;
  // the one exception is the other members of the same speculative decision, which run side by side by design
  const reconciled = (d) => st.records.some((o) => o.kind === 'outcome' && o.seq > d.seq && o['dispatch-seq'] === d.seq);
  const sibling = (d) => route === 'speculative' && asDecided && d['decision-seq'] === dec.seq;
  const open = st.records.find((d) => d.kind === 'dispatch' && !reconciled(d) && !sibling(d));
  if (open) throw refused(`previous dispatch of ${tupleId(open.profile)} (seq ${open.seq}) has no outcome; reconcile before any re-dispatch (spec-v2 §12)`);
  // the usage windows at dispatch time, against the token count the decision projected: a decision taken minutes
  // earlier can be stale by now, or the window can have filled since (the recheck below walks Gate 4 again too)
  const readings = policy['usage-windows'] ? readUsage(traceDir) : [];
  // a decision records its usage-tokens as a count, or none (decided with the feature off): any other value was skipped
  // below, so the dispatch went without the usage recheck (R44-3, since a count is a safe integer now)
  if (policy['usage-windows'] && dec['usage-tokens'] != null && !isInt(dec['usage-tokens'])) {
    throw new RouterError(4, `decision seq ${dec.seq} of ${taskId} records usage-tokens ${JSON.stringify(dec['usage-tokens'])}, which is not a count (an integer from 0 to 2^53 - 1); refusing to dispatch without the usage recheck`);
  }
  let usageFields = {};
  if (policy['usage-windows']) {
    // each dispatch records the tokens it commits, so later decisions and dispatches count it until a reading taken
    // at or after its outcome (SW-2, SW-7): a speculative member commits its share of the set's sum
    usageFields = { 'usage-tokens': isInt(dec['usage-tokens']) ? dec['usage-tokens'] / decided.length : null };
  }
  if (policy['usage-windows'] && isInt(dec['usage-tokens'])) {
    const reading = latestReading(readings, isoMs(now));
    // the decision's own sum covers the other members of its speculative set; every other dispatch the reading does not hold counts
    const since = dispatchedSince(records, reading, isoMs(now), (r) => r['task-id'] === taskId && r['decision-seq'] === dec.seq);
    const u = usageWalk(policy['usage-windows'], reading, isoMs(now), countSum([['decision', dec['usage-tokens']]]), isoMs(dec.deadline), since);
    if (u.reason) throw refused(`usage check refused ${profileId} (decision seq ${dec.seq}, usage-tokens ${dec['usage-tokens']}): ${u.reason}`);
  }
  recheck({ traceDir, policy, records, readings, taskId, dec, route, profileId, now, projectStop, deviation: !asDecided });
  const detail = asDecided ? `${repair ? 'same-profile repair dispatch' : 'dispatch'} as decided (decision seq ${dec.seq})` : `host deviation: ${deviation}; route said ${decided.join(', ')}`;
  return appendRecord(traceDir, policy, {
    'task-id': taskId, seq: st.lastSeq + 1, kind: 'dispatch', ts: now, profile: profileTuple(policy, pr),
    counters: counters(st, st.callsUsed + 1, st.repairsUsed + (repair ? 1 : 0)), deadline: dec.deadline,
    'brief-fingerprint': dec['brief-fingerprint'], detail, 'outcome-ref': null,
    'decision-seq': dec.seq, repair, deviation: !asDecided, ...usageFields
  }, read);
}

export function recordOutcome(o, opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'outcome', () => recordOutcomeLocked(o, opts), { waitMs: opts.lockWaitMs });
}
function recordOutcomeLocked(o, { policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE, now = new Date().toISOString() } = {}) {
  checkInputDepth(o, 'the Outcome', 'invalid Outcome (spec-v2 §10.3): ');
  validateOutcome(o);
  checkTaskId(o['task-id']);
  // the Outcome is written to trace/outcomes/ as given (GPT review of #193, round 3)
  const found = secretFindings(o);
  if (found.length) throw invalid(`credential-shaped value in the Outcome (${findingsText(found)}): its fields are written to the trace as given, so nothing is written (value not shown)`);
  if (isoMs(now) === null) throw invalid(`--now must be ${ISO_TIME}`);
  // the Outcome's own ts, which spec-v2 §10.3 does not define and this host never writes, is the time a typed reference
  // dates the Outcome by, before its record's, and rate offers a reference dated by the record's day. outcome stored any
  // ts: one no reference reads ("yesterday"), so every reference to the Outcome was refused, and one on another day than
  // its record's, so the reference rate offered for it was refused (thirteenth break test of #193: H4)
  const day = isoOf(isoMs(now)).slice(0, 10);
  if (o.ts != null && (isoMs(o.ts) === null || isoOf(isoMs(o.ts)).slice(0, 10) !== day)) {
    // the day in UTC, as the record's ts is written and rate dates a reference by it: --now 2026-12-17T23:30:00-05:00 is on
    // 2026-12-18, which the message named as "the day its outcome record is written" with no word of UTC (fourteenth break
    // test of #193: H9)
    throw invalid(`the Outcome's ts ${redactText(JSON.stringify(o.ts))} is not a time on ${day} in UTC, the day its outcome record is written (--now, read in UTC), as ${ISO_TIME}: a typed reference dates an Outcome by its own ts, and rate offers the day of its record`);
  }
  const policy = loadPolicy(policyPath);
  // read as the request check reads a previous result's owner (R44-2), so an Outcome stored here can be one; it must also
  // name a current policy profile (below), which the request check does not ask of a previous result (R45-3)
  const ownerId = ownerIdOf(o['owner-profile'], (id) => policy.profiles.some((p) => p.id === id));
  if (ownerId === null) throw invalid(`owner-profile ${redactText(String(o['owner-profile']))} is neither a policy profile id nor an identity tuple (the forms the task's next request reads a previous result's owner in)`);
  const pr = policy.profiles.find((p) => p.id === ownerId);
  if (!pr) throw invalid(`owner-profile ${redactText(String(o['owner-profile']))} is not a policy profile`);
  const { records, read } = ledgerAt(traceDir, true);
  const st = taskState(records, o['task-id'], policy);
  if (!st.records.length) throw refused(`unknown task ${o['task-id']}: no ledger records`);
  assertClock(st, now, o['task-id']);
  const disp = st.dispatched.get(ownerId);
  if (!disp) throw refused(`no dispatch of ${ownerId} recorded for task ${o['task-id']}; an outcome must reference a dispatch`);
  // the dispatch's link to its decision, as a reference to this Outcome will check it (R49-5)
  const { why } = dispatchLink(st.records, disp);
  if (why) throw refused(`dispatch seq ${disp.seq} of ${ownerId}${why}: an Outcome is recorded for a dispatch made under an earlier decision of its task, with that decision's Brief`);
  // the Outcome answers this dispatch, so it names this dispatch's Brief (dispatchBrief). Any Brief recorded for the task
  // let an accepted Outcome name a first decision's Brief for the dispatch of a second (GPT review of #193, round 48:
  // R48-1)
  const fp = o['original-brief-fingerprint'];
  if ((FINGERPRINT.test(fp) ? fp : null) !== dispatchBrief(st.records, disp)) {
    const dec = decisionOf(st.records, disp);
    throw refused(`original-brief-fingerprint is not the Brief of the dispatch the Outcome answers (dispatch seq ${disp.seq} of ${ownerId}${dec ? `, decision seq ${dec.seq}` : ''}); an Outcome names its own dispatch's Brief`);
  }
  const seq = st.lastSeq + 1;
  // Item 4: an estimate-only host's unknown spend (null) is stored with the basis that makes it conformant (§10.3);
  // a supplied "estimate-only" is kept (validateOutcome refuses any other), a null basis is no basis - defaulted like
  // an absent one, or dropped where none applies - and a known spend needs none. The caller's object is not changed
  const { 'actual-spend-basis': supplied, ...unbased } = o.evidence;
  const basis = supplied ?? (estimateOnly(policy) && o.evidence['actual-spend'] === null ? ESTIMATE_ONLY : undefined);
  const stored = basis === supplied ? o : { ...o, evidence: basis === undefined ? unbased : { ...unbased, 'actual-spend-basis': basis } };
  const dir = join(traceDir, 'outcomes');
  const outcomeText = `${JSON.stringify(stored, null, 1)}\n`;
  // the tuple dispatched, not the policy's of now, whose model may have changed since (twenty-first break test of #193: H7)
  const { marked, line } = ledgerLine(policy, {
    'task-id': o['task-id'], seq, kind: 'outcome', ts: now, profile: disp.profile, counters: counters(st),
    deadline: st.lastDecision?.deadline ?? null, 'brief-fingerprint': FINGERPRINT.test(fp) ? fp : null,
    detail: `outcome ${o.outcome} (dispatch seq ${disp.seq})`, 'outcome-ref': o['task-id'], 'dispatch-seq': disp.seq,
    tokens: isInt(o.evidence['actual-tokens']) ? o.evidence['actual-tokens'] : null,
    // derived from the stored Outcome, like tokens: the basis of its actual-spend, when it has one
    ...(basis !== undefined ? { 'actual-spend-basis': basis } : {})
  });
  checkWrites([{ name: `outcome ${o['task-id']}-${seq}.json`, text: outcomeText }, line]);
  writeRecorded(`outcome ${o['task-id']}-${seq}.json`, join(dir, `${o['task-id']}-${seq}.json`), outcomeText, traceDir, line, read);
  return marked;
}

export function status(taskId, opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'status', (absent) => statusLocked(taskId, opts, absent), { waitMs: opts.lockWaitMs, reader: true });
}
function statusLocked(taskId, { policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE } = {}, absent = false) {
  checkTaskId(taskId);
  const policy = loadPolicy(policyPath);
  const st = taskState(absent ? [] : readLedger(traceDir), taskId, policy);
  if (!st.records.length) throw invalid(`unknown task ${taskId}: no ledger records`);
  const dec = st.lastDecision;
  const disp = st.records.filter((r) => r.kind === 'dispatch');
  const outs = st.records.filter((r) => r.kind === 'outcome');
  const text = [
    `task: ${taskId}`, `last seq: ${st.lastSeq}`, `calls: ${st.callsUsed} / ${st.callsLimit}`, `repairs: ${st.repairsUsed} / ${st.repairsAllowed}`,
    `deadline: ${dec?.deadline ?? 'none'}`, `latest decision: ${dec ? `seq ${dec.seq} ${dec.detail} ${dec.profile ?? ''}`.trim() : 'none'}`,
    `dispatches: ${disp.length} (deviations: ${disp.filter(isDeviation).length})`,
    `outcomes: ${outs.length ? outs.map((r) => `seq ${r.seq} ${r.detail}`).join('; ') : 'none'}`
  ].join('\n');
  return { text: `${text}\n`, counters: counters(st) };
}


// observed coefficients: for consecutive readings with no reset of the window between them (same resets-at, not
// passed by the later reading), (u2 - u1) / (T / 1e6) where T sums the outcome tokens recorded in (ts1, ts2] - one
// outcome per dispatch, as the qualification streams count. Pairs with unknown tokens, T past 2^53 - 1 or T = 0 are skipped
// and counted.
// Proposals: upward at once when the max observed exceeds the current by more than 10 % (the conservative direction);
// downward only when the last three observations are all below 90 % of the current, to the highest of the three.
// A proposal carries the exact coefficient to 12 significant digits (R49-1)
const proposable = (ratio) => ratioRounded(ratio, 12, true);
// a coefficient validatePolicy accepts (R44-1): above 0, its headroom 1 / c finite at 4 decimals, at most 1e6
const coefficientValid = (c) => c > 0 && Number.isFinite(round4(1 / c)) && c <= 1e6;
// how many of the times, in rising order, are at or before `ms`
function countUpTo(times, ms) {
  let lo = 0;
  let hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (times[mid] <= ms) lo = mid + 1; else hi = mid;
  }
  return lo;
}
function usageLearning(cfg, readings, records) {
  // a unit's tokens, as its latest outcome gives them, at the time of its first: a correction written after the next
  // reading moved them to that reading's pair, where nothing was spent (twenty-first break test of #193: H4)
  const outs = outcomesOf(records).map(({ last, first }) => ({ ms: isoMs(first.ts), tokens: isInt(last.tokens) ? last.tokens : null })).sort((a, b) => a.ms - b.ms);
  // the outcomes up to each: how many have unknown tokens, and the sum of the rest
  const upTo = [{ unknown: 0, tokens: 0n }];
  for (const o of outs) {
    const { unknown, tokens } = upTo.at(-1);
    upTo.push(o.tokens === null ? { unknown: unknown + 1, tokens } : { unknown, tokens: tokens + BigInt(o.tokens) });
  }
  // a unit's tokens are recorded whole at its outcome, so a pair of readings says what they cost only when
  // no unit was in flight at either reading: a dispatch at or before the reading whose first outcome is
  // absent or later than it (SW-8); such pairs are skipped and counted
  const dispatches = dispatchIndex(records);
  const closed = new Map();
  for (const o of records) {
    const key = outcomeKey(o);
    if (o.kind === 'outcome' && o.seq > dispatches.get(key)?.seq && !closed.has(key)) closed.set(key, isoMs(o.ts));
  }
  const started = [...dispatches.values()].map((d) => isoMs(d.ts)).sort((a, b) => a - b);
  // a unit whose outcome is dated before its dispatch was never in flight
  const ended = [...closed].map(([key, ms]) => Math.max(ms, isoMs(dispatches.get(key).ts))).sort((a, b) => a - b);
  const inFlightAt = (ms) => countUpTo(started, ms) > countUpTo(ended, ms);
  const outTimes = outs.map((o) => o.ms);
  const usage = {};
  const proposals = [];
  for (const [name, w] of Object.entries(cfg.windows)) {
    const observed = [];
    const exact = new Map();
    const skipped = { reset: 0, spanning: 0, 'unknown-tokens': 0, 'inexact-tokens': 0, 'zero-tokens': 0, 'negative-delta': 0 };
    for (let i = 1; i < readings.length; i += 1) {
      const a = readings[i - 1];
      const b = readings[i];
      const ra = ownValue(a.windows, name);
      const rb = ownValue(b.windows, name);
      // one window when the two resets-at are one instant, however each is written: '2026-10-17T23:00:00Z' and
      // '2026-10-18T00:00:00+01:00' were skipped as a reset (GPT review of #193, round 46: R46-3)
      if (!ra || !rb || isoMs(ra['resets-at']) !== isoMs(rb['resets-at']) || isoMs(ra['resets-at']) <= isoMs(b.ts)) { skipped.reset += 1; continue; }
      if (inFlightAt(isoMs(a.ts)) || inFlightAt(isoMs(b.ts))) { skipped.spanning += 1; continue; }
      // readings out of time order, which only a hand edit or a merge leaves, hold nothing between them
      const to = upTo[countUpTo(outTimes, isoMs(b.ts))];
      const from = isoMs(a.ts) < isoMs(b.ts) ? upTo[countUpTo(outTimes, isoMs(a.ts))] : to;
      if (to.unknown > from.unknown) { skipped['unknown-tokens'] += 1; continue; }
      const tokens = Number(to.tokens - from.tokens);
      // each count is a safe integer, their sum need not be (R44-3): a total past 2^53 - 1 is not held exactly, so the pair
      // is skipped and counted, never learnt from
      if (!Number.isSafeInteger(tokens)) { skipped['inexact-tokens'] += 1; continue; }
      if (tokens === 0) { skipped['zero-tokens'] += 1; continue; }
      // the change and the coefficient exactly, b - a and (b - a) * 1e6 / tokens, from the utilizations as written (R48-3)
      const [an, ad] = ratioOf(ra.utilization);
      const [bn, bd] = ratioOf(rb.utilization);
      const delta = [bn * ad - an * bd, ad * bd];
      const ratio = [delta[0] * 1000000n, delta[1] * BigInt(tokens)];
      // utilization that fell under one resets-at (a rolling window shedding old usage, or a mistaken paste) says
      // nothing about what the tokens cost: skipped and counted, never a negative coefficient (SW-3)
      if (ratio[0] < 0n) { skipped['negative-delta'] += 1; continue; }
      // shown at 6 decimals, compared unrounded (GPT review of #193, round 47: R47-5), and exactly (R48-3); shown from the
      // exact values too, not from the subtraction of doubles (R49-1)
      const o = { from: a.ts, to: b.ts, delta: ratioRounded(delta, 6), tokens, coefficient: ratioRounded(ratio, 6) };
      observed.push(o);
      exact.set(o, ratio);
    }
    const current = w['utilization-per-mtok'];
    // the thresholds, 110 % and 90 % of the current coefficient as written, exactly (R48-3): 0.24 * 1.1 and the
    // coefficient 0.546 - 0.282 are both 0.264 written, but 0.26400000000000007 as doubles, so exactly 10 % above was
    // proposed up, and three of exactly 90 % of 0.05 down
    const [cn, cd] = ratioOf(current);
    const above = (o) => compareRatio(exact.get(o), [cn * 11n, cd * 10n]) > 0;
    const below = (o) => compareRatio(exact.get(o), [cn * 9n, cd * 10n]) < 0;
    // the observation whose coefficient is the greatest, by the exact value
    const greatest = (list) => list.reduce((m, o) => (compareRatio(exact.get(o), exact.get(m)) > 0 ? o : m));
    // only observations after the last ratification bear on the current coefficient: the all-history maximum
    // would propose going straight back up after a ratified downward change (SW-5)
    const ratMs = w['ratified-at'] ? isoMs(w['ratified-at']) : null;
    const considered = ratMs === null ? observed : observed.filter((o) => isoMs(o.to) > ratMs);
    const max = considered.length ? Math.max(...considered.map((o) => o.coefficient)) : null;
    setOwn(usage, name, { observed, considered: considered.length, 'ratified-at': w['ratified-at'] ?? null, 'max-observed': max, current, skipped });
    const last = considered.slice(-3);
    // the thresholds read the coefficients unrounded and exact (R48-3), and a proposal carries the exact one to 12
    // significant digits, as many as a policy needs and fewer than a reading can show (R47-5): at 6 decimals, 0.2640001
    // against 0.24 read as 0.264, not more than 10 % above, and 4.9e-7 against 1e-7 as 0. Both the proposal and its value
    // come from the exact coefficient: from the subtraction of doubles, 0.8000000000000002 - 0.8 against 1.5e-16 per
    // Mtok was above the threshold and below the current, so no proposal was made (GPT review of #193, round 49: R49-1)
    const top = considered.length ? greatest(considered) : null;
    const up = top ? proposable(exact.get(top)) : null;
    const down = last.length ? proposable(exact.get(greatest(last))) : null;
    if (top && above(top) && up > current) {
      proposals.push({ window: name, from: current, to: up, direction: 'up', reason: 'max observed exceeds the current by more than 10 %; upward at once' });
    } else if (last.length === 3 && last.every(below) && down > 0 && down < current && coefficientValid(down)) {
      // validatePolicy refuses a coefficient <= 0, or one so small its headroom is not finite, so none is ever proposed
      // (SW-3, R44-1)
      proposals.push({ window: name, from: current, to: down, direction: 'down', reason: 'the last three observations are all below 90 % of the current; downward slowly' });
    }
  }
  return { usage, proposals };
}

// calibration evidence (host-policy-2): graded calibration runs in <trace>/calibration-<n>/observations.json, counted per
// (profile, category) apart from the outcomes. They never enter the ledger and never make a proposal: proposals stay
// outcome-based, and qualification from calibration is the lead's, under the qualification rules (README).
// The tasks and the categories they represent: the pin task is pin-tests (rule 4), the fix task fix, the review task review
// (the fixed mapping; since host-policy-7 a task object's own category takes its place, G2 below).
// Each reads a grade: 'pass' | 'partial' | 'fail' | 'ungraded', or null when the observation does not carry the task (not
// run: calibration-2's review-only profiles have pin and fix null). Pin and fix carry a boolean score in both runs; the
// review grade is calibration-1's boolean review-grade.score or calibration-2's three-valued review-grade.result
// (PASS | PARTIAL | FAIL, its preregistered protocol), the result read first. Anything else is ungraded, never a pass.
const isObject = (v) => Boolean(v) && typeof v === 'object' && !Array.isArray(v);
const scoreGrade = (task) => (!isObject(task) ? null : task.score === true ? 'pass' : task.score === false ? 'fail' : 'ungraded');
function reviewGrade(o) {
  const g = o?.['review-grade'];
  if (!isObject(g)) return null;
  if (g.result !== undefined) return ['PASS', 'PARTIAL', 'FAIL'].includes(g.result) ? g.result.toLowerCase() : 'ungraded';
  return scoreGrade(g);
}
// D8: a task object (pin, fix, review) may carry "tier": "T2" | "T3" (run 4 will); absent or T1 counts as today, a tier
// counts apart under '<category>@T<k>'.
// host-policy-7 (G2, FU-4): each task object may also carry "category", which counts its grade under that category in
// place of the fixed mapping. The calibration kit (tools/calibration/observations.py, K1) writes the pin's, fix's and
// gate's on their task objects and the review's on review-grade, beside its tier; so the review's tier is read there too
// (on the candidate's review object, D8's first place, when review-grade carries none), and so is the review's category
// (sr-policy-7 fix 1, RP7-3: a category on the review object is validated, never ignored). Absent, the fixed mapping
// applies (runs 1-3 print unchanged); a category the policy does not define, or a non-string one, refuses the run, never a
// silent fallback. The gate task (run 4, K3) has no fixed mapping: a gate task object without a category refuses the run.
// A pin, fix or gate that is neither a task object nor null (true, a string, an array) refuses the run too (RP7-4).
// Each entry: the task's name in messages, the object that carries its grade, whether that must be a task object or null
// (scored), the fixed mapping (null: none), its grade, its tier, and its category with the key it was read from
const taskTier = (g, legacy) => (isObject(g) && g.tier !== undefined ? g.tier : legacy?.tier);
const taskCat = (key) => (o) => ({ key, value: o?.[key]?.category });
const reviewCat = (o) => (isObject(o?.['review-grade']) && o['review-grade'].category !== undefined ? { key: 'review-grade', value: o['review-grade'].category } : { key: 'review', value: o?.review?.category });
const CALIBRATION_TASKS = [
  { name: 'pin-tests', key: 'pin', scored: true, fixed: 'pin-tests', grade: (o) => scoreGrade(o?.pin), tier: (o) => o?.pin?.tier, category: taskCat('pin') },
  { name: 'fix', key: 'fix', scored: true, fixed: 'fix', grade: (o) => scoreGrade(o?.fix), tier: (o) => o?.fix?.tier, category: taskCat('fix') },
  { name: 'review', key: 'review-grade', scored: false, fixed: 'review', grade: reviewGrade, tier: (o) => taskTier(o?.['review-grade'], o?.review), category: reviewCat },
  { name: 'gate', key: 'gate', scored: true, fixed: null, grade: (o) => scoreGrade(o?.gate), tier: (o) => o?.gate?.tier, category: taskCat('gate') }
];
const CALIBRATION_SUFFIXES = ['', '@T2', '@T3'];
// what is malformed in an observation's task, or null: rate refuses the run, and the policy check a grade entry citing it,
// whichever task the entry names (that check passed the others over)
function malformedTask(task, key, o) {
  const at = `observation ${JSON.stringify(key)}`;
  const v = o[task.key];
  if (task.scored && v !== undefined && v !== null && !isObject(v)) return `${at} ${task.key} ${JSON.stringify(v)} is not a task object (an object, or null when the task was not run)`;
  if (task.grade(o) === null) return null; // the task was not run for this profile
  const t = task.tier(o);
  if (t !== undefined && !TIERS.includes(t)) return `${at} ${task.name} tier ${JSON.stringify(t)} is not T1, T2 or T3`;
  const { key: from, value: c } = task.category(o);
  if (c === undefined && task.fixed === null) return `${at} ${task.key}.category is absent: a gate task object names its category (no positional mapping)`;
  if (c !== undefined && typeof c !== 'string') return `${at} ${from}.category ${JSON.stringify(c)} is not a string`;
  return null;
}

// a calibration run's observations, an object of them, with the bytes they were read from. A read error (a directory, no
// permission) refuses the run like an unparseable file: exit 4, never a stack trace (P2-1)
function readObservations(path, at, refusal) {
  let bytes;
  try { bytes = readRegular(path).bytes; } catch (e) { throw new RouterError(4, `${at} is unreadable (${e.code ?? e.message}); ${refusal} (${path})`); }
  let obs;
  try { obs = JSON.parse(bytes); } catch { throw new RouterError(4, `${at} is unparseable; ${refusal} (${path})`); }
  if (nestsDeeper(obs, MAX_TRACE_JSON_DEPTH)) throw new RouterError(4, `${at} ${nestedMore(MAX_TRACE_JSON_DEPTH)}; ${refusal} (${path})`);
  if (!isObject(obs)) throw new RouterError(4, `${at} is not an object of observations (${path})`);
  for (const [key, o] of Object.entries(obs)) {
    if (!isObject(o)) throw new RouterError(4, `${at}: observation ${JSON.stringify(key)} is not an object; ${refusal} (${path})`);
  }
  return { obs, bytes };
}
// whose an observation is: a profile's model (any of its own tasks' usage, never the grader's) at the effort its name ends in
function observed(key, o) {
  const model = Object.entries(o.usage ?? {}).filter(([t]) => t !== 'grade').map(([, u]) => u).find((u) => isStr(u?.model))?.model;
  const name = isStr(o.profile) ? o.profile : key;
  return { name, model, effort: name.split('-').pop() };
}

function calibrationEvidence(policy, traceDir) {
  if (!existsSync(traceDir)) return null;
  const dirs = folderNames(traceDir, 'trace folder').map((d) => [d, /^calibration-([1-9]\d*)$/.exec(d)]).filter(([d, m]) => m && existsSync(join(traceDir, d, 'observations.json')))
    .sort((a, b) => Number(a[1][1]) - Number(b[1][1])).map(([d]) => d);
  if (!dirs.length) return null;
  const runs = [];
  const profiles = {};
  const seen = {};
  for (const run of dirs) {
    const path = join(traceDir, run, 'observations.json');
    const { obs, bytes } = readObservations(path, `${run}/observations.json`, 'refusing to rate');
    runs.push({ run, 'observations-sha256': sha256(bytes) });
    for (const [key, o] of Object.entries(obs)) {
      const { name, model, effort } = observed(key, o);
      const pr = policy.profiles.find((p) => p.model === model && p.effort === effort);
      const label = pr ? pr.id : `${name} (no policy profile)`;
      for (const task of CALIBRATION_TASKS) {
        const why = malformedTask(task, key, o);
        if (why) throw new RouterError(4, `${run}/observations.json: ${why}; refusing to rate (${path})`);
        const g = task.grade(o);
        if (g === null) continue; // the task was not run for this profile: nothing to count
        const t = task.tier(o);
        // the category its task object names, else the fixed mapping
        const { key: from, value: named } = task.category(o);
        const cat = named ?? task.fixed;
        if (!Object.hasOwn(policy.categories, cat) && named !== undefined) throw new RouterError(4, `${run}/observations.json: observation ${JSON.stringify(key)} ${from}.category ${JSON.stringify(cat)} is not a category of the policy; refusing to rate (${path})`);
        const k = t === undefined || t === 'T1' ? cat : `${cat}@${t}`;
        // the policy names the profile and the category, and may name them like members of Object.prototype: each is an
        // entry of its own (GPT review of #193, round 40: R40-1; before, a profile so named counted its grades on the
        // inherited member, and a category so named that no observation reached found it below, exit 1)
        const c = ownEntry(ownEntry(profiles, label, () => ({})), k, () => ({ pass: 0, partial: 0, fail: 0, ungraded: 0 }));
        c[g] += 1;
        const r = ownEntry(ownEntry(seen, label, () => ({})), k, () => []);
        if (!r.includes(run)) r.push(run);
      }
    }
  }
  // the fixed three first, in their order (runs 1-3 print as before), then the policy's other categories in policy order
  const fixed = CALIBRATION_TASKS.map((t) => t.fixed).filter(Boolean);
  const order = [...fixed, ...Object.keys(policy.categories).filter((c) => !fixed.includes(c))];
  const lines = [];
  for (const label of Object.keys(profiles).sort()) {
    for (const cat of order) {
      for (const suffix of CALIBRATION_SUFFIXES) {
        const k = `${cat}${suffix}`;
        const c = ownValue(profiles[label], k);
        if (!c) continue;
        lines.push(`CALIBRATION ${label} ${k}: ${c.pass} pass, ${c.partial} partial, ${c.fail} fail${c.ungraded ? `, ${c.ungraded} ungraded` : ''} (${seen[label][k].join(', ')})`);
      }
    }
  }
  return { doc: { runs, profiles }, lines };
}

export function rate(opts = {}) {
  return withTraceLock(opts.traceDir ?? DEFAULT_TRACE, 'rate', () => rateLocked(opts), { waitMs: opts.lockWaitMs });
}
function rateLocked({ policyPath = DEFAULT_POLICY, traceDir = DEFAULT_TRACE, now = new Date().toISOString() } = {}) {
  if (isoMs(now) === null) throw invalid(`--now must be ${ISO_TIME}`);
  const policy = loadPolicy(policyPath);
  // the digests below are of the bytes these reads took, the ones the statistics are made from (GPT review of #193,
  // round 17: R17-1; a second read for the digest blocked on a FIFO put at the path meanwhile, holding the lock, and
  // could digest a ledger another run had appended to since)
  const { records, read } = ledgerAt(traceDir);
  const usage = policy['usage-windows'] ? usageAt(traceDir) : null;
  // E7: a typed reference to an outcome record, its path relative to the directory E1 resolves it against: the policy
  // file's own, or <root> for a copy under <root>/trace/policies/ (policyRoot)
  const policyDir = policyRoot(policyPath);
  // F1: an outcome store outside the policy file's directory cannot be referenced, so nothing is offered to paste
  const storeInside = inside(policyDir, traceDir);
  const catMap = categoryMap(traceDir, records);
  // only a line loadPolicy would take is offered, so each is read by loadPolicy's own checks; why one is not, by proposal.
  // A folder named 'trace (2)' made lines no policy loads (sixteenth break test of #193: H2a)
  const stores = new Map([[resolve(traceDir), indexed(records, catMap)]]);
  const withheld = new Map();
  const reference = (o, category, pr, label) => {
    if (!storeInside || !isInt(o.seq, 1) || o.ms === null) return null;
    const path = relative(policyDir, join(resolve(traceDir), 'outcomes', `${o.task}-${o.seq}.json`)).split(sep).join('/');
    const line = `outcome: ${o.task} ${category}${o.declared ? `@${o.declared}` : ''} accepted ${isoOf(o.ms).slice(0, 10)} (${path})`;
    const form = referenceForm(line, policy.categories);
    const why = form.why ? `'${line}' ${form.why}` : secretClassesOf(line).length ? `'${line}' is shaped like a credential`
      : resolveReference(form.ref, pr, policyDir, stores, (id) => policy.profiles.some((x) => x.id === id));
    if (!why) return line;
    const key = `${pr.id} ${label}`;
    withheld.set(key, [...(withheld.get(key) ?? []), why]);
    return null;
  };
  const { stats, proposals } = learn(policy, records, catMap, reference);
  const learned = usage ? usageLearning(policy['usage-windows'], usage.readings, records) : null;
  const usageProposals = learned ? learned.proposals : [];
  const calibration = calibrationEvidence(policy, traceDir);
  const headroom = headroomProposals(policy, records);
  const doc = {
    _comment: 'derived by route.mjs rate from ledger.jsonl and the decision files; regenerated on every run, never hand-edited',
    'policy-revision': policy['policy-revision'] ?? null,
    'ledger-sha256': read ? sha256(read.bytes) : null,
    'outcomes-counted': latestOutcomes(records).length,
    'outcome-records': records.filter((r) => r.kind === 'outcome').length,
    stats,
    proposals,
    'headroom-proposals': headroom,
    ...(learned ? { usage: learned.usage, 'usage-proposals': usageProposals, 'usage-sha256': usage.read ? sha256(usage.read.bytes) : null } : {}),
    ...(calibration ? { calibration: calibration.doc } : {})
  };
  const statsPath = join(traceDir, 'qualification-stats.json');
  const statsText = `${JSON.stringify(sortKeys(doc), null, 2)}\n`;
  checkWrites([{ name: 'qualification-stats.json', text: statsText }]);
  mkdirSync(traceDir, { recursive: true });
  replaceWhole(statsPath, statsText);
  const flags = expiryFlags(policy, isoMs(now));
  const lines = [`${statsPath} regenerated (${doc['outcomes-counted']} outcomes)`];
  if (calibration) lines.push(...calibration.lines);
  const paste = (p) => {
    const not = p.kind === 'qualify' ? withheld.get(`${p.profile} ${p.category}`) : undefined;
    const left = not ? `; no typed evidence to paste for ${not.length} of them: ${not[0]}` : '';
    if (p.references || not) return `${p.references ? `; typed evidence to paste: ${p.references.map((x) => JSON.stringify(x)).join(', ')}` : ''}${left}`;
    return p.kind === 'qualify' && !storeInside ? `; no typed evidence to paste: the outcome store ${resolve(traceDir)} is outside the policy file's directory ${policyDir}, and a reference cannot leave it (E1)` : '';
  };
  for (const p of proposals) lines.push(`PROPOSAL ${proposalText(p)}; not applied — the lead ratifies by editing host-policy.json${paste(p)}`);
  for (const h of headroom) lines.push(`PROPOSAL profiles.${h.profile}.headroom-tested: ${h.from} -> ${h.to} (accepted outcome ${h.task} completed ${h.tokens} tokens); not applied — the lead ratifies by editing host-policy.json`);
  for (const p of usageProposals) lines.push(`PROPOSAL usage-windows.windows.${p.window}.utilization-per-mtok: ${p.from} -> ${p.to} (${p.reason}); not applied — the lead ratifies by editing host-policy.json`);
  for (const f of flags) lines.push(`FLAG ${f.profile}: ${f.reason}`);
  const altered = Object.values(catMap).flatMap((m) => Object.entries(m.edited).flatMap(([seq, files]) => files.map((x) => ({ ...x, alone: editedFile(m, seq) !== null }))));
  // a decide stopped before its ledger record leaves such a file, which nobody changed
  for (const x of altered) lines.push(`FLAG decision file ${x.file} ${x.stray ? 'is no recorded decision (decide was stopped before its ledger record, or the file was changed)' : 'was changed after it was decided'}: ${x.why}; ${!x.filed ? 'it names no decision of its task in the ledger, so it tells none, and an outcome whose decision has no other file counts as unknown' : x.alone ? 'the outcomes of that decision count as unknown until the file is restored' : `another file holds ${x.task}'s decision seq ${x.seq} as decided, and the outcomes of that decision count by it`}`);
  if (!altered.length && !proposals.length && !headroom.length && !usageProposals.length && !flags.length) lines.push('no proposals');
  return { stats: doc, proposals, headroomProposals: headroom, usageProposals, flags, statsPath, text: `${lines.join('\n')}\n` };
}

// ---------------------------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------------------------
function parseArgs(argv) {
  const pos = [];
  // the options have no prototype, so every name given is a key of its own: --__proto__ set the prototype of a plain
  // object, which listed no such key, and the option was taken silently (eleventh break test of #193: H4)
  const opt = Object.create(null);
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const v = argv[i + 1];
      if (v === undefined || v.startsWith('--')) throw invalid(`${a} needs a value`);
      opt[a.slice(2)] = v;
      i += 1;
    } else pos.push(a);
  }
  return { pos, opt };
}

// a word of the command line can be printed or written as given (a path in a message, a task id, a --deviation reason, an
// option's name), so a credential-shaped one is refused before anything is read (GPT review of #193, round 3)
function checkArgv(argv) {
  argv.forEach((a, i) => {
    const classes = secretClassesOf(String(a));
    if (classes.length) throw invalid(`command-line argument ${i + 1} is shaped like a credential (${classes.join(', ')}); an argument can be printed or written as given (a path in a message, a task id, a --deviation reason), so nothing is read or written`);
  });
}
// what route.mjs prints, each line redacted as check_secrets.py reads it: text that is no command-line word (a path built
// from the working directory, a value read from a file) is printed without a credential-shaped span (round 3)
// a private key before the lines are taken apart, as it goes on over those after its header
const PRIVATE_KEY = REDACTIONS[0];
const print = (stream, text) => stream.write(String(text).replace(PRIVATE_KEY[1], `[redacted: ${PRIVATE_KEY[0]}]\n`).split('\n').map(redactText).join('\n'));

export function main(argv = process.argv.slice(2)) {
  const out = (text) => print(process.stdout, text);
  try {
    checkArgv(argv);
    const { pos, opt } = parseArgs(argv);
    const unknown = Object.keys(opt).filter((k) => !['trace', 'policy', 'now', 'deviation', 'project-stop'].includes(k));
    if (unknown.length) throw invalid(`unknown option --${unknown[0]}`);
    // an empty path took the default trace or policy, silently (seventeenth break test of #193: H5)
    for (const k of ['trace', 'policy']) if (opt[k] === '') throw invalid(`--${k} is empty: it needs a path`);
    const base = { traceDir: opt.trace ? resolve(opt.trace) : DEFAULT_TRACE, policyPath: opt.policy ? resolve(opt.policy) : DEFAULT_POLICY };
    const now = opt.now ?? new Date().toISOString();
    const [cmd, a, b] = pos;
    if (cmd === 'decide' && a) {
      out(decide(readJsonFile(a, 'request'), base).text);
    } else if (cmd === 'dispatch' && a && b) {
      let projectStop = null;
      if (opt['project-stop'] !== undefined) {
        try { projectStop = JSON.parse(opt['project-stop']); } catch (e) { throw invalid(`--project-stop is not JSON (${jsonError(e)}); expected ${PROJECT_STOP_USAGE}`); }
      }
      const r = dispatch(a, b, { ...base, now, deviation: opt.deviation ?? null, projectStop });
      out(`dispatch recorded: ${r['task-id']} seq ${r.seq} ${r.profile} (calls ${r.counters['calls-used']} / ${r.counters['calls-limit']}, repairs ${r.counters['repairs-used']} / ${r.counters['repairs-allowed']})\n${r.detail}\n`);
    } else if (cmd === 'outcome' && a) {
      const r = recordOutcome(readJsonFile(a, 'outcome'), { ...base, now });
      out(`outcome recorded: ${r['task-id']} seq ${r.seq} ${r.detail}\n`);
    } else if (cmd === 'status' && a) {
      out(status(a, base).text);
    } else if (cmd === 'rate') {
      out(rate({ ...base, now }).text);
    } else if (cmd === 'usage' && a) {
      const r = recordUsage(readJsonFile(a, 'usage reading'), { ...base, now });
      out(`usage reading recorded: ${r.ts} ${Object.entries(r.windows).map(([w, x]) => `${w} ${x.utilization} (resets ${x['resets-at']})`).join(', ')}\n`);
      // ts is the observation time staleness is measured from; the paste can come long after the event (SW-4)
      if (opt.now === undefined) print(process.stderr, `route.mjs: note: no --now, so the reading's ts is the clock (${r.ts}); pass --now <the rate_limit_event's own timestamp>, because staleness is measured from ts\n`);
    } else if (cmd === 'usage') {
      out(usageSummary({ ...base, now }).text);
    } else {
      throw invalid('usage: route.mjs decide <request.json> | dispatch <task-id> <profile-id> --project-stop <json> | outcome <outcome.json> | status <task-id> | rate | usage [<reading.json>]  [--trace <dir>] [--policy <file>] [--now <iso>] [--deviation <reason>]');
    }
    return 0;
  } catch (e) {
    if (e instanceof RouterError) {
      print(process.stderr, `route.mjs: ${e.message}\n`);
      return e.code;
    }
    if (e?.code === 'EEXIST') {
      print(process.stderr, `route.mjs: refusing to overwrite ${e.path}${e.lockNote ?? ''}\n`);
      return 4;
    }
    // any other error is printed like every line, redacted (its message can carry a path), with the exit code an uncaught
    // error has
    print(process.stderr, `route.mjs: unexpected error: ${e?.stack ?? e}${e?.lockNote ?? ''}\n`);
    return 1;
  }
}

// whether this file is the program node was given, by its real path: Node resolves the links of the path it runs, so
// through a symlink (to the file or to a folder above it) the path given is not this module's, and the command exited 0
// having done nothing (review of f926e30e: B15)
function isProgram(path) {
  try { return realpathSync(path) === realpathSync(fileURLToPath(import.meta.url)); } catch { return false; }
}
if (process.argv[1] && isProgram(process.argv[1])) {
  process.exitCode = main();
}
