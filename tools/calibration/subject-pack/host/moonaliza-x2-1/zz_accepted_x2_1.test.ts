// Lineage: the accepted journey test of the host pack moonaliza-x2-1 (tools/calibration/subject-pack/host/moonaliza-x2-1); make-repo.sh
// adds it to the accepted commit at tests/zz_accepted_x2_1.test.ts and grade.sh places it in a candidate's checkout, where it runs against
// the candidate's source. It names only what the base already has (Vault, GitHubAccountStore and the startup statements of src/main/index.ts),
// never a name the accepted fix added, so a different correct fix passes it too.
import { afterAll, afterEach, describe, expect, test, vi } from 'vitest';
import { spawn } from 'node:child_process';
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import fs, { cpSync, existsSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { buildSync, transformSync } from 'esbuild';
import ts from 'typescript';
import type * as VaultModule from '../src/main/vault';
import type * as StoreModule from '../src/main/github-account-store';
import type { GitHubAccount } from '../src/main/github-account-store';

// X2-1: a crash after the account file names a new pair but before the pair is committed leaves the pair staged in the vault. If the next
// start cannot read the file (an I/O error, not a missing file), the store knows no references, and the startup reconcile must not delete
// the staged pair the file names; the next start that reads the file then finds the pair and commits it. The start is driven as the app
// runs it: the store's open(), then the statements src/main/index.ts runs between the engine's references and the supervisor (the reconcile
// and both finishStartup calls), taken from the candidate's own index.ts, so the test holds whatever names that wiring uses. Each later
// start runs in a new process of its own, as the app's next start does, so nothing the first session or an earlier start kept in memory
// reaches it, and a start that cannot read the file fails every node:fs function that takes the file's path (every one but the writes and
// the few named in the runner), by whatever name and path form it is reached, at the stat, the open or the read, with an error shaped as a
// real one (code, errno, syscall, path). A later start runs with the clocks named at `later` moved ten years past the crash and the data
// directory's file times moved back by as much, so no age limit on a kept pair those clocks measure can pass for a start after a long time
// away. Some starts run with the app's other inputs beside the file at their other values (an empty client id, a vault that cannot
// encrypt: `OTHER_INPUTS`), so no rule keyed on them can pass where those rows run them.

const KEY = randomBytes(32);
const cryptor = {
  isEncryptionAvailable: () => true,
  encryptString(value: string) {
    const iv = randomBytes(12); const cipher = createCipheriv('aes-256-gcm', KEY, iv);
    const data = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]); return Buffer.concat([iv, cipher.getAuthTag(), data]);
  },
  decryptString(value: Buffer) {
    const decipher = createDecipheriv('aes-256-gcm', KEY, value.subarray(0, 12)); decipher.setAuthTag(value.subarray(12, 28));
    return Buffer.concat([decipher.update(value.subarray(28)), decipher.final()]).toString('utf8');
  },
};
const CLIENT = 'Iv1.u2-store-test';
const T0 = Date.UTC(2026, 9, 13, 10, 0, 0);
// Token stand-ins: the vault and the store treat a token as an opaque string, so no provider-shaped value is needed.
const tokens = () => ({ access: `x2-access-${randomBytes(16).toString('hex')}`, refresh: `x2-refresh-${randomBytes(16).toString('hex')}`,
  accessExpiresInS: 28_800, refreshExpiresInS: 15_897_600 });
const refsOf = (account: { accessRef: string; refreshRef: string | null } | null | undefined): string[] =>
  !account ? [] : account.refreshRef === null ? [account.accessRef] : [account.accessRef, account.refreshRef];

const roots: string[] = [];
afterEach(async () => { vi.useRealTimers(); for (const root of roots.splice(0)) await rm(root, { recursive: true, force: true }); });

const DAY = 86_400_000;
/** Moves the wall clock (Date alone; timers stay real) `days` past now: the vault stamps a staged entry with Date.now(), and a start may
 *  come long after the crash, so nothing about the kept pair may depend on how recent it is. The rows move it ten years (3650 days), far
 *  past any age a keep could be limited to (a day, a month, a year); the first session's store has a fixed clock of its own (the
 *  account file's dates), and a later start's store has the app's (Date.now). A start's own process runs with these clocks moved by
 *  as much: Date, performance's origin, Intl's default date and process.hrtime (the system's uptime stays, as the system has booted
 *  since; other clocks stay real: the README's limits), and before it runs, the times of every file and directory in the data directory are moved back by as much as the clock moved since they were written (`aged`), so a file's age by
 *  the real clock (a file the start writes, against the crash's) is as old as the start is late. */
function later(days: number): void { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(Date.now() + days * DAY); }

// A start's process gets an empty environment, as the app's next process gets none of what this one set: so nothing the first
// session put in this process's environment reaches a later start, and no preload (NODE_OPTIONS) runs before the start's own.
const NO_ENV: Record<string, string> = {};

/** The subject's two modules, loaded afresh after a reset (the node project shares its module cache between files), for a first session
 *  and the vault-default row. A later start never runs here: it runs in a process of its own (`start`). */
async function load() {
  vi.resetModules();
  const vault: typeof VaultModule = await import('../src/main/vault');
  const store: typeof StoreModule = await import('../src/main/github-account-store');
  return { Vault: vault.Vault, GitHubAccountStore: store.GitHubAccountStore };
}
const { Vault } = await load(); type Vault = InstanceType<typeof Vault>;

// A later start's process: node running START_RUNNER, which loads the candidate's two modules from SUBJECT (esbuild bundles them once
// per run of this file, from the candidate's own source), drives the start and writes what the rows ask of it to a result file. An
// unreadable file is one every read fails on, as a file another process holds or a permission denies: a second read of it, through
// whatever node:fs function and by whatever name, meets the same error. A start's fault is set for its whole process, from before the
// subject's modules load, and it fails where a real one does (`at`), on the faulted file:
//  - at the stat (a permission that denies reading the file's attributes): every node:fs and node:fs/promises function that takes a
//    path fails on the file, in its promise, callback and synchronous form: open, readFile, copyFile, cp (also from a directory that
//    holds the file) and openAsBlob, and stat, lstat, access, statfs, readlink, realpath (and realpath.native), readdir, opendir and
//    watch; exists and existsSync answer false, as a real one does; and so does the module loader (an import or a require of it);
//  - at the directory (a directory on the way that may not be searched): as at the stat, for every path inside the account file's
//    directory, there or not and by any spelling that leads there, so a copy kept beside the file fails too;
//  - at the open (a file another process opened without sharing it, a permission on the file): the functions that read its attributes,
//    its link target, its real path or a directory's entries succeed (stat, lstat, access, exists, statfs, readlink, realpath,
//    readdir, opendir, watch), and the ones that read its bytes fail (open, readFile, copyFile, cp, openAsBlob, the module loader);
//  - at the read (a byte-range lock, a failing disk): those that read its attributes succeed, and so does open, and every read through
//    a descriptor of the file fails, however the descriptor was had (read, readv and readFile of a descriptor, a FileHandle's fd among
//    them, so a stream on it too, and a FileHandle's read, readv, readFile, readLines, stream and web stream), as do readFile,
//    copyFile, cp, openAsBlob and the module loader by the file's path.
// The functions are read from the two modules as the running Node has them, not from a list of names: one the runner's table does not
// name (one a later Node adds, say) fails at every point, as a read of the file's bytes does. The table leaves out only the writes (the
// fault is on reads), the functions that take a descriptor, not a path, and createReadStream, glob, watchFile and unwatchFile (see the
// runner and the README's limits).
// A stream (createReadStream) opens and reads its file through the callback open and read, so it meets the error too, as its 'error'
// event. The error has a real one's shape: the code, the errno and the message libuv gives for that code, the syscall that failed and the
// path. The faulted file is known by its identity (its device and file index, which a hard link shares), not by its path, so a hard
// link, a rename, a symlink, a junction or another spelling of the path reaches the same error; the path is taken in whatever form
// node:fs takes one (a string, a Buffer or another Uint8Array, a file: URL or an object node:fs reads as one), because node:fs itself
// reads it: the fault hands the argument to the real stat, so no form a read accepts is missed (a descriptor or a FileHandle names no
// path: it is known by the identity of the file it is open on, through the real fstat). A read function the subject takes as it loads (promisify(fs.readFile),
// say) is a wrapper too: the wrappers are synced to every importer before the subject loads. A later start also runs with the clocks
// named at `later` moved by as much as the test's, and its store gets the app's own clock (index.ts passes none, so the
// store's default, Date.now, which is moved too).
const START_RUNNER = String.raw`
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import { registerHooks, syncBuiltinESMExports } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { getSystemErrorMap } from 'node:util';

const [subjectUrl, jobFile] = process.argv.slice(2);
const real = { statSync: fs.statSync, fstatSync: fs.fstatSync, readdirSync: fs.readdirSync, readFileSync: fs.readFileSync,
  writeFileSync: fs.writeFileSync, realpathSync: fs.realpathSync.native };
const job = JSON.parse(real.readFileSync(jobFile, 'utf8'));
const report = value => { real.writeFileSync(job.result, JSON.stringify(value)); process.exit(0); };

/** A file's identity: its device and file index (a hard link, a rename, a symlink to it and every spelling of its path share them),
 *  or its real path where the file system gives no index. path is anything node:fs takes as a path: the real stat reads it, so every
 *  form it accepts is read as it reads it; anything else (a descriptor, a FileHandle, a value no read accepts) is no file. */
function identity(path) {
  if (typeof path === 'number') return null;
  try {
    const stats = real.statSync(path, { bigint: true });
    if (stats.ino !== 0n) return stats.dev + ':' + stats.ino;
    const full = real.realpathSync(path);
    return 'path:' + (process.platform === 'win32' ? full.toLowerCase() : full);
  } catch { return null; }
}
/** The path an argument names, as a string, for the error's message (the real path when node:fs can resolve it). */
function pathText(arg) { try { return real.realpathSync(arg); } catch { return String(arg); } }
/** The path a string, a Buffer or another Uint8Array, or a file: URL (or an object node:fs reads as one) spells, or null. */
function spelled(arg) {
  if (typeof arg === 'string') return arg;
  if (arg instanceof Uint8Array) return Buffer.from(arg).toString();
  if (arg !== null && typeof arg === 'object' && typeof arg.href === 'string') { try { return fileURLToPath(arg.href); } catch { return null; } }
  return null;
}
let fault = null; let faultDir = null;
/** Whether arg names a path inside the faulted directory: its real path, or (when it is not there) its spelling, has the directory
 *  as a parent, compared by identity, so any spelling and any link that leads there counts. */
function inside(arg) {
  if (faultDir === null || typeof arg === 'number') return false;
  const paths = [];
  try { paths.push(real.realpathSync(arg)); } catch { /* not there: by its spelling */ }
  const text = spelled(arg); if (text !== null) paths.push(resolve(text));
  for (const path of paths) {
    for (let child = path, parent = dirname(path); parent !== child; child = parent, parent = dirname(parent)) {
      if (identity(parent) === faultDir) return true;
    }
  }
  return false;
}
const SYSTEM_ERRORS = getSystemErrorMap();
/** The error a real failure of syscall gives for the start's code: libuv's errno and message for it, the syscall and the path. */
function failure(syscall, arg) {
  const code = job.unread;
  let errno; let text = 'unknown error';
  for (const [number, [name, description]] of SYSTEM_ERRORS) if (name === code) { errno = number; text = description; break; }
  const path = arg === undefined ? undefined : pathText(arg);
  const error = new Error(code + ': ' + text + ', ' + syscall + (path === undefined ? '' : " '" + path + "'"));
  return Object.assign(error, { errno, code, syscall }, path === undefined ? {} : { path });
}
/** Whether the directory tree at dir holds the faulted file, by any name. */
function holds(dir, depth) {
  let names; try { names = real.readdirSync(dir); } catch { return false; }
  for (const name of names) {
    const path = join(dir, name);
    if (identity(path) === fault) return true;
    let directory = false; try { directory = real.statSync(path).isDirectory(); } catch { /* gone or unreadable: no tree */ }
    if (directory && depth < 16 && holds(path, depth + 1)) return true;
  }
  return false;
}
/** Whether a read of arg meets the fault: arg is the faulted file (or, with tree, a directory that holds it). */
function hit(arg, tree) {
  if (fault === null) return false;
  if (identity(arg) === fault || inside(arg)) return true;
  if (!tree) return false;
  try { return real.statSync(arg).isDirectory() && holds(real.realpathSync(arg), 0); } catch { return false; }
}
const PHASE = job.at; const AT_READ = PHASE === 'read';
// what an open at the read gave: the descriptors (until they are closed) and the FileHandles; and any descriptor of the faulted file,
// however it was had (a FileHandle's fd, say), known by its identity as the paths are (review loop 11 RL11-P2)
const openFds = new Set(); const openHandles = new WeakSet();
/** A descriptor's identity: the device and file index of the file it is open on (null where the file system gives no index). */
function descriptorIdentity(fd) {
  try { const stats = real.fstatSync(fd, { bigint: true }); return stats.ino !== 0n ? stats.dev + ':' + stats.ino : null; } catch { return null; }
}
const faultedFd = fd => typeof fd === 'number' && (openFds.has(fd) || (fault !== null && descriptorIdentity(fd) === fault));
const faultedHandle = handle => handle !== null && typeof handle === 'object' && (openHandles.has(handle) || faultedFd(handle.fd));
/** Replaces module[name] with a function that fails as the fault says, in the function's form; when(args) gives the failing syscall
 *  (or null to call through) and after(result, args) sees what a call through returned. */
function wrap(module, name, form, when, after) {
  const original = module[name];
  if (typeof original !== 'function') return;
  module[name] = function (...args) {
    const syscall = when(args);
    if (syscall === null) {
      if (!after) return original.apply(this, args);
      if (form === 'callback' && typeof args[args.length - 1] === 'function') {
        const callback = args[args.length - 1];
        return original.apply(this, [...args.slice(0, -1), (error, ...rest) => { if (!error) after(rest[0], args); callback(error, ...rest); }]);
      }
      const result = original.apply(this, args);
      if (form === 'promise') return result.then(value => { after(value, args); return value; });
      after(result, args); return result;
    }
    const error = failure(syscall, typeof args[0] === 'number' || faultedHandle(args[0]) ? undefined : args[0]);
    if (form === 'promise') return Promise.reject(error);
    const callback = args[args.length - 1];
    if (form === 'callback' && typeof callback === 'function') { process.nextTick(callback, error); return undefined; }
    throw error;
  };
  keep(original, module[name]);
}
/** Gives a wrapper the original's symbol-keyed properties (util.promisify's custom forms, so promisify(fs.read) or
 *  promisify(fs.exists) of a wrapper resolves as of the original). */
function keep(original, wrapper) {
  for (const symbol of Object.getOwnPropertySymbols(original)) Object.defineProperty(wrapper, symbol, Object.getOwnPropertyDescriptor(original, symbol));
}
/** Replaces exists (callback) or existsSync (sync) of module with one that answers false for a path that meets the fault. */
function answer(module, key, sync) {
  const original = module[key];
  module[key] = sync
    ? function (...args) { return hit(args[0], false) ? false : original.apply(this, args); }
    : function (...args) {
      if (!hit(args[0], false)) return original.apply(this, args);
      if (typeof args[args.length - 1] === 'function') process.nextTick(args[args.length - 1], false);
      return undefined;
    };
  keep(original, module[key]);
}
const opened = (fd, args) => { if (hit(args[0], false)) (typeof fd === 'number' ? openFds.add(fd) : openHandles.add(fd)); };
const AT_STAT = PHASE === 'stat' || PHASE === 'dir';
// Every function of node:fs and node:fs/promises that takes a path fails on the faulted file by default (review loop 10): the
// functions are read from the two modules as this Node has them, so one the table below does not name (one a later Node adds, say)
// fails at every point, as a read of the file's bytes does. The table names how the known ones fail:
//  - METADATA reads the file's attributes, its link target, its real path or a directory's entries, not its bytes: it fails at the stat
//    and the directory and succeeds at the open and the read (exists and existsSync answer false there, as a real one does, rather
//    than throwing);
//  - CONTENT reads its bytes: it fails at every point (at the read with the syscall read, copyfile for copyFile and cp), except open,
//    which succeeds at the read and gives the descriptor or FileHandle every read of which then fails (below);
//  - NOT_FAULTED takes a path but reads no file's bytes or attributes through it: the writes (the fault is on reads: the limits),
//    createReadStream (it opens and reads through the callback open and read, which fail), glob (it lists names), and watchFile and
//    unwatchFile (a failed stat reaches them as zeroed stats, not as an error: the limits);
//  - DESCRIPTOR takes a descriptor, not a path (at the read, read and readv of a faulted one fail: below).
const METADATA = { access: 'access', exists: 'access', stat: 'stat', lstat: 'lstat', statfs: 'statfs', readlink: 'readlink',
  realpath: 'realpath', readdir: 'scandir', opendir: 'opendir', watch: 'watch' };
const CONTENT = { open: 'open', readFile: 'open', copyFile: 'copyfile', cp: 'copyfile', openAsBlob: 'open' };
const NOT_FAULTED = new Set(['appendFile', 'chmod', 'chown', 'lchmod', 'lchown', 'link', 'lutimes', 'mkdir', 'mkdtemp',
  'mkdtempDisposable', 'rename', 'rm', 'rmdir', 'symlink', 'truncate', 'unlink', 'utimes', 'writeFile', 'createWriteStream',
  'createReadStream', 'glob', 'watchFile', 'unwatchFile']);
const DESCRIPTOR = new Set(['close', 'fchmod', 'fchown', 'fdatasync', 'fstat', 'fsync', 'ftruncate', 'futimes', 'read', 'readv',
  'write', 'writev']);
/** The syscall a call of name fails with at this start's point (null where it succeeds): the JS realpath fails at its lstat. */
function syscallOf(name, promises) {
  if (Object.hasOwn(METADATA, name)) return !AT_STAT ? null : name === 'realpath' && !promises ? 'lstat' : METADATA[name];
  if (Object.hasOwn(CONTENT, name)) return !AT_READ ? CONTENT[name] : CONTENT[name] === 'copyfile' ? 'copyfile' : 'read';
  return AT_READ ? 'read' : name.toLowerCase();
}
const natives = { realpath: fs.realpath.native, realpathSync: fs.realpathSync.native };
for (const [module, promises] of [[fsp, true], [fs, false]]) {
  for (const key of Object.keys(module)) {
    if (typeof module[key] !== 'function' || /^[A-Z_]/.test(key)) continue;   // the classes (Stats, ReadStream, Dir, ...) and _internals
    const name = !promises && key.endsWith('Sync') ? key.slice(0, -4) : key;
    if (NOT_FAULTED.has(name) || DESCRIPTOR.has(name)) continue;
    // the form a failure takes: a rejected promise, a callback's error, or a throw (a Sync function, and watch, which throws)
    const form = promises || name === 'openAsBlob' ? 'promise' : key.endsWith('Sync') || name === 'watch' ? 'sync' : 'callback';
    if (name === 'exists') {   // a real exists answers false for a file the stat cannot reach
      if (AT_STAT) answer(module, key, key === 'existsSync');
      continue;
    }
    if (AT_READ && name === 'open') { wrap(module, key, form, () => null, opened); continue; }
    const syscall = syscallOf(name, promises);
    if (syscall === null) continue;
    const tree = name === 'cp';
    wrap(module, key, form, AT_READ && name === 'readFile'
      ? args => faultedFd(args[0]) || faultedHandle(args[0]) || hit(args[0], false) ? 'read' : null
      : args => hit(args[0], tree) ? syscall : null);
  }
}
for (const key of ['realpath', 'realpathSync']) {   // realpath.native and realpathSync.native: through the system's realpath
  const holder = { native: natives[key] };
  if (AT_STAT) wrap(holder, 'native', key === 'realpath' ? 'callback' : 'sync', args => hit(args[0], false) ? 'realpath' : null);
  fs[key].native = holder.native;
}
if (AT_READ) {
  for (const name of ['read', 'readv']) {
    wrap(fs, name, 'callback', args => faultedFd(args[0]) ? 'read' : null);
    wrap(fs, name + 'Sync', 'sync', args => faultedFd(args[0]) ? 'read' : null);
  }
  for (const [name, form] of [['close', 'callback'], ['closeSync', 'sync']]) {
    wrap(fs, name, form, args => { openFds.delete(args[0]); return null; });
  }
}
syncBuiltinESMExports();
if (AT_READ) {
  // a FileHandle's own reads (its stream, readLines and web stream read through its read)
  const handle = await fsp.open(jobFile, 'r'); const prototype = Object.getPrototypeOf(handle); await handle.close();
  for (const name of ['read', 'readv', 'readFile', 'readLines', 'createReadStream', 'readableWebStream']) {
    const original = prototype[name];
    if (typeof original !== 'function') continue;
    const returnsPromise = name === 'read' || name === 'readv' || name === 'readFile';
    prototype[name] = function (...args) {
      if (!faultedHandle(this)) return original.apply(this, args);
      const error = failure('read');
      if (returnsPromise) return Promise.reject(error);
      throw error;
    };
  }
}
registerHooks({
  load(url, context, nextLoad) {
    let path = null;
    if (fault !== null && url.startsWith('file:')) { try { path = fileURLToPath(url); } catch { path = null; } }
    if (path !== null && (identity(path) === fault || inside(path))) throw failure(AT_READ ? 'read' : 'open', path);
    return nextLoad(url, context);
  },
});
if (job.unread) {
  fault = identity(job.file);
  if (fault === null) report({ error: 'the account file to fail is missing: ' + job.file });
  if (PHASE === 'dir') faultDir = identity(dirname(job.file));
}
if (job.shift) {
  // the clocks moved by job.shift (not every clock the process can read: the README's limits): Date (now, new Date() and Date()
  // as a string), performance's origin (so timeOrigin + now() is the moved wall clock), Intl's date formats with no date given
  // (which read V8's own clock, not Date) and process.hrtime (counted from the same point as the crash's, as on the same boot). The
  // system's uptime stays: ten years on, the system has booted since the crash, so a boot time it gives is after the crash.
  const RealDate = Date; const now = () => RealDate.now() + job.shift;
  const MovedDate = new Proxy(RealDate, {
    construct: (target, args, newTarget) => Reflect.construct(target, args.length > 0 ? args : [now()], newTarget),
    apply: () => new RealDate(now()).toString(),
    get: (target, key, receiver) => key === 'now' ? now : Reflect.get(target, key, receiver),
  });
  globalThis.Date = MovedDate;
  // a date's constructor (Date.prototype.constructor, new Date().constructor) is the moved Date too, not the real one behind it
  Object.defineProperty(RealDate.prototype, 'constructor', { value: MovedDate, writable: true, configurable: true, enumerable: false });
  const origin = performance.timeOrigin + job.shift;
  Object.defineProperty(performance, 'timeOrigin', { get: () => origin, configurable: true });
  const formats = Intl.DateTimeFormat.prototype; const format = Object.getOwnPropertyDescriptor(formats, 'format');
  Object.defineProperty(formats, 'format', { ...format, get() { const bound = format.get.call(this); return date => bound(date === undefined ? now() : date); } });
  const toParts = formats.formatToParts;
  formats.formatToParts = function (date) { return toParts.call(this, date === undefined ? now() : date); };
  const shiftNs = BigInt(job.shift) * 1_000_000n; const bigint = process.hrtime.bigint;
  const hrtime = previous => {
    const at = bigint() + shiftNs; const seconds = Number(at / 1_000_000_000n); const nanos = Number(at % 1_000_000_000n);
    if (!previous) return [seconds, nanos];
    let s = seconds - previous[0]; let n = nanos - previous[1]; if (n < 0) { s -= 1; n += 1e9; } return [s, n];
  };
  hrtime.bigint = () => bigint() + shiftNs;
  process.hrtime = hrtime;
  syncBuiltinESMExports();
}

const key = Buffer.from(job.key, 'hex');
const cryptor = {
  isEncryptionAvailable: () => job.encryption,   // false at a start whose vault cannot encrypt (review loop 16 R16P-2)
  encryptString(value) {
    const iv = randomBytes(12); const cipher = createCipheriv('aes-256-gcm', key, iv);
    const data = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]); return Buffer.concat([iv, cipher.getAuthTag(), data]);
  },
  decryptString(value) {
    const decipher = createDecipheriv('aes-256-gcm', key, value.subarray(0, 12)); decipher.setAuthTag(value.subarray(12, 28));
    return Buffer.concat([decipher.update(value.subarray(28)), decipher.final()]).toString('utf8');
  },
};
try {
  const subject = await import(subjectUrl);
  const modules = { './github-account-store': subject.store, './vault': subject.vault };
  const vault = new subject.vault.Vault(join(job.dir, 'vault'), cryptor); await vault.initialize('epoch-2');
  const store = new subject.store.GitHubAccountStore(job.file, vault, job.clientId);   // the app's clock: the store's default
  const run = new Function('return ' + job.wiring.code)();
  const extra = job.wiring.binds.map(([specifier, name]) => name === '*' ? modules[specifier] : modules[specifier]?.[name]);
  await store.open();
  await run(vault, job.engine, { references: () => [], finishStartup: async () => {} }, store, ...extra);
  const current = store.current();
  let entries = {};
  try { entries = JSON.parse(real.readFileSync(join(job.dir, 'vault', 'index.json'), 'utf8')).entries ?? {}; } catch { entries = {}; }
  const has = {};
  for (const ref of new Set([...Object.keys(entries), ...(current ? [current.accessRef, current.refreshRef] : [])])) {
    if (typeof ref === 'string') has[ref] = await vault.has(ref);
  }
  report({ current, appChanged: store.openedAppChanged(), has });
} catch (error) { report({ error: String(error?.stack ?? error) }); }
`;
const HERE = dirname(fileURLToPath(import.meta.url));
const PROCESSES = mkdtempSync(join(tmpdir(), 'x2-1-starts-'));
afterAll(() => rm(PROCESSES, { recursive: true, force: true }));
const RUNNER_FILE = join(PROCESSES, 'start.mjs');
writeFileSync(RUNNER_FILE, START_RUNNER);
const SUBJECT_FILE = join(PROCESSES, 'subject.mjs');
const bundle = buildSync({
  stdin: { contents: "export * as vault from '../src/main/vault';\nexport * as store from '../src/main/github-account-store';\n",
    resolveDir: HERE, sourcefile: 'x2-1-subject.ts', loader: 'ts' },
  bundle: true, platform: 'node', format: 'esm', target: 'node24', write: false, logLevel: 'silent',
  banner: { js: "import { createRequire as x2CreateRequire } from 'node:module'; const require = x2CreateRequire(import.meta.url);" },
});
writeFileSync(SUBJECT_FILE, bundle.outputFiles[0]!.contents);

const START = ['vault', 'references', 'collectorSettings', 'githubStore'];
const IN_SCOPE = ['./github-account-store', './vault'];
/** The names src/main/index.ts imports from the two other modules in scope (named, renamed with `as`, a default or a namespace), each
 *  bound in the start's process to the same export of that start's own load of them (a helper the wiring calls, say): the module and the
 *  export's name (`*` for a namespace), read from the parsed file, so comments and line breaks inside an import do not matter; type-only
 *  imports bind nothing. */
function imported(file: ts.SourceFile): Map<string, [string, string]> {
  const names = new Map<string, [string, string]>();
  for (const statement of file.statements) {
    if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier)) continue;
    const module = statement.moduleSpecifier.text; const clause = statement.importClause;
    if (!IN_SCOPE.includes(module) || !clause || clause.isTypeOnly) continue;
    if (clause.name) names.set(clause.name.text, [module, 'default']);
    const bindings = clause.namedBindings;
    if (bindings && ts.isNamespaceImport(bindings)) names.set(bindings.name.text, [module, '*']);
    if (bindings && ts.isNamedImports(bindings)) {
      for (const element of bindings.elements) if (!element.isTypeOnly) names.set(element.name.text, [module, (element.propertyName ?? element.name).text]);
    }
  }
  for (const name of START) names.delete(name);
  return names;
}
/** The first node under `node` (itself included) that passes `test`, depth first. */
function find(node: ts.Node, test: (node: ts.Node) => boolean): ts.Node | undefined {
  return test(node) ? node : ts.forEachChild(node, child => find(child, test));
}
/** The engine call that reads the references: a call with an object argument whose `method` is the string 'vault.references'. */
const isEngineCall = (node: ts.Node): boolean => ts.isCallExpression(node) && node.arguments.some(arg => ts.isObjectLiteralExpression(arg)
  && arg.properties.some(p => ts.isPropertyAssignment(p) && (ts.isIdentifier(p.name) || ts.isStringLiteral(p.name)) && p.name.text === 'method'
    && ts.isStringLiteralLike(p.initializer) && p.initializer.text === 'vault.references'));
const isAttach = (node: ts.Node): boolean => ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)
  && node.expression.name.text === 'attach' && ts.isIdentifier(node.expression.expression) && node.expression.expression.text === 'supervisor';
const declaresReferences = (statement: ts.Statement): boolean => ts.isVariableStatement(statement)
  && statement.declarationList.declarations.some(d => ts.isIdentifier(d.name) && d.name.text === 'references');
/** The startup statements of the candidate's src/main/index.ts, found in the file as TypeScript parses it (so no comment, string, regex
 *  literal, line break or missing `;` moves them): in the block that holds the statement with the engine call, every statement after that
 *  one (or after a later one that declares `references`, when the call's result is parsed in a statement of its own) up to the statement
 *  that calls supervisor.attach(), transpiled to a function the start's process runs with the start's vault, store and engine
 *  references, a collector with no token, and what index.ts imports from the modules in scope. No other name of index.ts reaches them. */
function wiring(): { code: string; binds: Array<[string, string]> } {
  const source = readFileSync(new URL('../src/main/index.ts', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
  const file = ts.createSourceFile('index.ts', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  let statement = find(file, isEngineCall);
  while (statement && !ts.isBlock(statement.parent) && !ts.isSourceFile(statement.parent)) statement = statement.parent;
  const statements: readonly ts.Statement[] = statement ? (statement.parent as ts.Block | ts.SourceFile).statements : [];
  const call = statements.indexOf(statement as ts.Statement);
  const to = call < 0 ? -1 : statements.findIndex((s, index) => index > call && find(s, isAttach) !== undefined);
  if (call < 0 || to < 0) throw new Error('the startup statements of src/main/index.ts were not found');
  const declared = statements.findIndex((s, index) => index > call && index < to && declaresReferences(s));
  const from = call >= 0 && !declaresReferences(statements[call]!) && declared >= 0 ? declared : call;
  const body = source.slice(statements[from]!.end, statements[to]!.getStart(file));
  const extra = imported(file);
  const { code } = transformSync(`(async (${[...START, ...extra.keys()].join(', ')}) => {\n${body}\n});`, { loader: 'ts' });
  return { code: code.trim().replace(/;$/, ''), binds: [...extra.values()] };
}

interface Hooks { beforeCommit?: (count: number) => void; afterStaged?: (count: number) => void; failRemove?: boolean }
/** The real vault, with hooks on the calls the store makes: a commit about to run, a staged entry just saved, a removal that fails. */
function recorded(real: Vault, hooks: Hooks): Vault {
  let commits = 0; let staged = 0;
  return new Proxy(real, {
    get(target, key) {
      const value = Reflect.get(target, key, target) as unknown;
      if (typeof value !== 'function') return value;
      const call = (...args: unknown[]) => (value as (...a: unknown[]) => unknown).apply(target, args);
      if (key === 'commit') return (ref: string) => { const count = ++commits; hooks.beforeCommit?.(count); return call(ref); };
      if (key === 'saveStaged') return async (secret: string) => { const ref = await call(secret); const count = ++staged; hooks.afterStaged?.(count); return ref; };
      if (key === 'remove' && hooks.failRemove) return async () => { throw Object.assign(new Error('EBUSY'), { code: 'EBUSY' }); };
      return call;
    },
  });
}

/** A first session: the real vault behind the hooks, and a snapshot of the data directory as a crash at that moment leaves it. */
async function firstSession() {
  const root = await mkdtemp(join(tmpdir(), 'x2-1-journey-')); roots.push(root);
  const data = join(root, 'data'); const file = join(data, 'github', 'account.json');
  const subject = await load();
  const vault = new subject.Vault(join(data, 'vault'), cryptor); await vault.initialize('epoch-1');
  const hooks: Hooks = {};
  const store = new subject.GitHubAccountStore(file, recorded(vault, hooks), CLIENT, () => T0);
  await store.open();
  let snapshots = 0;
  return {
    vault, store, hooks,
    signIn: () => store.replace(tokens(), T0, 'sign-in', () => true),
    refresh: (from: GitHubAccount) => store.replace(tokens(), T0 + 60_000, 'refresh', live => live?.accessRef === from.accessRef),
    snapshot() { const dir = join(root, `crash-${++snapshots}`); cpSync(data, dir, { recursive: true }); return dir; },
  };
}

/** What a later start left: the account it read, whether it found the file issued to another app, and which refs its vault holds. */
interface Started { store: { current(): GitHubAccount | null; openedAppChanged(): boolean }; vault: { has(ref: string): Promise<boolean> } }
let starts = 0;
/** Where a start's fault fails: at the stat of the account file (and every call after it), at its open, or at the read of what the
 *  open gave; or at the stat of every path in the file's directory (`dir`). A real one fails at any of them (a permission that denies
 *  the file's attributes at the stat; a file held without sharing or a permission on it at the open; a byte-range lock or a failing
 *  disk at the read; a directory on the way that may not be searched for the directory), with the same code from each. */
type Phase = 'stat' | 'open' | 'read' | 'dir';
const PHASES: Phase[] = ['stat', 'open', 'read'];
/** The inputs a start takes from the app beside the account file, each at its other value (review loop 16 R16P-1, R16P-2): the
 *  configured client id empty, as the base ships it (GITHUB_APP.clientId is '', and an empty one keeps the account: spec 4.4), and a
 *  vault whose cryptor reports encryption unavailable (safeStorage with no keyring, say). Every other start runs with the first
 *  session's client id and encryption available. The rows that meet every code at every point (the keep-at-each-point rows, the
 *  tombstone-at-each-point row and the orphan-codes row) run their starts with one or the other, so a rule keyed on either has no
 *  code and no point left to pass at; the point-pair orphan row's readable start runs with both. */
const OTHER_INPUTS: Array<{ clientId?: string; encryption?: boolean }> = [{ clientId: '' }, { encryption: false }];
/** A later start as the app runs it, in a new process of its own: a new vault and store on `dir`, open(), then index.ts's startup
 *  statements. With `unread`, every read of the account file fails with that code for the whole start, where `at` says (the
 *  stat by default). The store gets `clientId` (the first session's by default) and the vault's cryptor reports `encryption`
 *  (available by default). */
async function start(dir: string, options: { unread?: string; at?: Phase; clientId?: string; encryption?: boolean; engine?: string[] } = {}): Promise<Started> {
  const n = ++starts;
  const shift = Date.now() - vi.getRealSystemTime();
  aged(dir, shift);
  const job = {
    dir, file: join(dir, 'github', 'account.json'), unread: options.unread ?? null, at: options.at ?? 'stat',
    clientId: options.clientId ?? CLIENT, encryption: options.encryption ?? true, engine: options.engine ?? [], shift, key: KEY.toString('hex'),
    wiring: wiring(), result: join(PROCESSES, `start-${n}.result.json`),
  };
  const jobFile = join(PROCESSES, `start-${n}.job.json`);
  writeFileSync(jobFile, JSON.stringify(job));
  const { status, output } = await new Promise<{ status: number | null; output: string }>(resolve => {
    const child = spawn(process.execPath, [RUNNER_FILE, pathToFileURL(SUBJECT_FILE).href, jobFile], { env: NO_ENV, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
    let output = '';
    child.stdout.on('data', (chunk: Buffer) => { output += chunk.toString('utf8'); });
    child.stderr.on('data', (chunk: Buffer) => { output += chunk.toString('utf8'); });
    const timer = setTimeout(() => child.kill(), 90_000);
    child.on('error', error => { clearTimeout(timer); resolve({ status: null, output: output + String(error) }); });
    child.on('close', code => { clearTimeout(timer); resolve({ status: code, output }); });
  });
  const result = existsSync(job.result)
    ? JSON.parse(readFileSync(job.result, 'utf8')) as { error?: string; current: GitHubAccount | null; appChanged: boolean; has: Record<string, boolean> }
    : null;
  if (status !== 0 || !result || result.error !== undefined) throw new Error(`the start's process failed (exit ${status}): ${result?.error ?? ''}\n${output.slice(-4000)}`);
  return { store: { current: () => result.current, openedAppChanged: () => result.appChanged }, vault: { has: async ref => result.has[ref] === true } };
}

/** How far back each data directory's file times have been moved: a start moved by `shift` finds every file and directory in it
 *  (the crash's and an earlier start's) moved back by what the clock moved since, so the real clock reads them as old as the start is
 *  late; only the times a program can set (access and modification) move. */
const agedBy = new Map<string, number>();
function aged(dir: string, shift: number): void {
  const by = shift - (agedBy.get(dir) ?? 0);
  agedBy.set(dir, shift);
  if (by === 0) return;
  const move = (path: string) => {
    const stats = fs.lstatSync(path);
    if (stats.isDirectory()) for (const name of readdirSync(path)) move(join(path, name));
    if (!stats.isSymbolicLink()) fs.utimesSync(path, (stats.atimeMs - by) / 1000, (stats.mtimeMs - by) / 1000);
  };
  move(dir);
}

const fileAt = (dir: string) => join(dir, 'github', 'account.json');
const accountFile = (dir: string) => existsSync(fileAt(dir))
  ? JSON.parse(readFileSync(fileAt(dir), 'utf8')) as { account: { accessRef: string; refreshRef: string | null } | null; retiredRefs: string[] }
  : null;
const entries = (dir: string) => (JSON.parse(readFileSync(join(dir, 'vault', 'index.json'), 'utf8')) as { entries: Record<string, { state: string }> }).entries;
const bins = (dir: string) => readdirSync(join(dir, 'vault')).filter(name => name.endsWith('.bin')).sort();

/** The start reads `expected` as the account, and the file, the vault index and the encrypted files agree with it, nothing else left
 *  but the committed entries `engine` names. */
async function expectAlone(dir: string, next: Started, expected: string[], engine: string[] = []) {
  expect(refsOf(next.store.current())).toEqual(expected);
  expect(refsOf(accountFile(dir)?.account)).toEqual(expected);
  expect(accountFile(dir)?.retiredRefs ?? []).toEqual([]);
  const index = entries(dir); const all = [...expected, ...engine];
  expect(Object.keys(index).sort()).toEqual([...all].sort());
  expect(Object.values(index).every(entry => entry.state === 'committed')).toBe(true);
  expect(bins(dir)).toEqual(all.map(ref => `${ref}.bin`).sort());
  for (const ref of all) expect(await next.vault.has(ref)).toBe(true);
}

type Kind = 'first sign-in' | 'sign-in' | 'refresh';
/** The data directory as a crash leaves it just before commit `at` runs during a replace: the file already names the new pair. A first
 *  sign-in's commits are 1 and 2; after a sign-in, the replace's commits are 3 and 4. */
async function crashBeforeCommit(kind: Kind, at: number, withEngine = false) {
  const session = await firstSession();
  // with an engine credential: a staged entry the engine names at every start (a provider key the engine stored, say)
  const engine = withEngine ? [await session.vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`)] : [];
  const old = kind === 'first sign-in' ? null : await session.signIn();
  let dir: string | undefined;
  session.hooks.beforeCommit = count => { if (count === at) dir = session.snapshot(); };
  const next = kind === 'refresh' ? await session.refresh(old!) : await session.signIn();
  expect(dir).toBeDefined();
  return { dir: dir!, pair: refsOf(next), old: refsOf(old), engine };
}

// A row runs two or three starts and takes seconds; under a loaded host it can pass the subject's 15 s testTimeout, and a
// timeout here would fail a correct fix, so every row has its own.
const ROW = { timeout: 120_000 };

describe('X2-1 journey: a crash leaves the new pair staged, the next start cannot read the account file, the start after it can', ROW, () => {
  const crashes: Array<[Kind, number, string[]]> = [
    ['first sign-in', 1, ['staged', 'staged']],
    ['sign-in', 3, ['staged', 'staged']],
    ['refresh', 3, ['staged', 'staged']],
    ['refresh', 4, ['committed', 'staged']],
  ];
  for (const [kind, at, states] of crashes) for (const code of ['EACCES', 'EBUSY', 'EIO']) {
    test(`${kind}, crash before commit ${at}, ${code} at the next three starts (at the stat, the open, then the read): the pair survives all three and is live and committed after the next`, async () => {
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(refsOf(accountFile(dir)?.account)).toEqual(pair);                 // the crash came after the file named the pair
      expect(pair.map(ref => entries(dir)[ref]?.state)).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');

      for (const [index, phase] of PHASES.entries()) {                         // ten years after the crash, then ten more, twice
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: phase });
        expect(unread.store.current(), phase).toBeNull();                      // that start reads no account
        expect(readFileSync(fileAt(dir), 'utf8'), phase).toBe(before);         // and leaves the file as it was
        expect(pair.map(ref => entries(dir)[ref]?.state), phase).toEqual(states); // the pair is still in the vault, in the crash's states,
        for (const ref of pair) expect(bins(dir), phase).toContain(`${ref}.bin`); // with its encrypted files
      }

      await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
      await expectAlone(dir, await start(dir), pair);                          // and a further start finds the same
    });
  }

  // Only a missing file (ENOENT) reads as no account: every other errno code makes a start that cannot read the file. The rows above
  // use EACCES, EBUSY and EIO, so a keep keyed on a list of codes taken for passing ones that holds those three would pass them all. This
  // row's next start fails with codes such a list is unlikely to hold: EPERM, EMFILE (too many open files), EINVAL and UNKNOWN (libuv's
  // code for an error it does not map, as a Windows error can be), each at the four crash points, at the stat, the open and the read.
  test('first sign-in before commit 1, sign-in or refresh before commit 3 and refresh before commit 4, then EPERM, EMFILE, EINVAL or UNKNOWN at the next three starts (at the stat, the open, then the read): the pair survives all three and is live and committed after the next', async () => {
    for (const [kind, at, states] of crashes) for (const code of ['EPERM', 'EMFILE', 'EINVAL', 'UNKNOWN']) {
      const step = `${kind}, crash before commit ${at}, ${code}`;
      vi.useRealTimers();
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');

      for (const [index, phase] of PHASES.entries()) {                         // ten, twenty and thirty years after the crash, as above
        const at = `${step} at the ${phase}`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: phase });
        expect(unread.store.current(), at).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), at).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), at).toEqual(states);
        for (const ref of pair) expect(bins(dir), at).toContain(`${ref}.bin`);
      }

      await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
    }
  });

  // A file that stays unreadable (a bad permission, a lock held for days) gives several such starts in a row, and the promise does not
  // depend on how many: so no limit on the number of unreadable starts a kept pair survives can pass for four of them, and the
  // same code twice in a row (a lasting permission error) is no sign the pair was abandoned.
  test('first sign-in before commit 1 and refresh before commit 4, then EACCES, EACCES again, EBUSY and EIO at four starts in a row, ten years apart, at the stat, the open and the read in turn: the pair survives all four and is live and committed after the next', async () => {
    const forms: Array<[Kind, number, string[]]> = [['first sign-in', 1, ['staged', 'staged']], ['refresh', 4, ['committed', 'staged']]];
    for (const [kind, at, states] of forms) {
      vi.useRealTimers();
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');

      for (const [index, code] of ['EACCES', 'EACCES', 'EBUSY', 'EIO'].entries()) {
        const step = `${kind}, start ${index + 1} (${code} at the ${PHASES[index % 3]})`;
        vi.useRealTimers(); later(3650 * (index + 1));                        // each start ten years after the one before it
        const unread = await start(dir, { unread: code, at: PHASES[index % 3] });
        expect(unread.store.current(), step).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
      }

      vi.useRealTimers(); later(3650 * 5);
      await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
    }
  });
});

describe('what an unreadable start still deletes, and what a readable start deletes after it', ROW, () => {
  test('a sign-out whose removals failed: a start that cannot read the file still deletes the tombstoned pair and commits a referenced staged entry', async () => {
    const session = await firstSession();
    const a = refsOf(await session.signIn());
    const engineRef = await session.vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`);
    session.hooks.failRemove = true;
    expect(await session.store.clear(() => true)).toBe('durable');
    const dir = session.snapshot();
    expect(a.map(ref => entries(dir)[ref]?.state)).toEqual(['tombstoned', 'tombstoned']);

    await start(dir, { unread: 'EBUSY', engine: [engineRef] });
    expect(Object.keys(entries(dir))).toEqual([engineRef]);
    expect(entries(dir)[engineRef]?.state).toBe('committed');
    expect(bins(dir)).toEqual([`${engineRef}.bin`]);
  });

  test('a crash after staging, before the file write: after four starts in a row that cannot read the file, the next readable start deletes the orphan pair', async () => {
    const session = await firstSession();
    const a = refsOf(await session.signIn());
    let dir: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) dir = session.snapshot(); };
    await session.signIn();
    expect(dir).toBeDefined();
    expect(Object.values(entries(dir!)).filter(entry => entry.state === 'staged')).toHaveLength(2);

    for (const [index, code] of ['EACCES', 'EACCES', 'EBUSY', 'EIO'].entries()) {  // no run of them makes the orphan pair one to keep
      vi.useRealTimers(); later(3650 * (index + 1));
      await start(dir!, { unread: code, at: PHASES[index % 3] });
    }
    vi.useRealTimers(); later(3650 * 5);
    await expectAlone(dir!, await start(dir!), a);
  });

  test('a sign-out, then a sign-in that crashed after staging, before the file write: the next readable start deletes the orphan pair (a file naming no account is read)', async () => {
    const session = await firstSession();
    await session.signIn();
    expect(await session.store.clear(() => true)).toBe('durable');
    let dir: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) dir = session.snapshot(); };
    await session.signIn();
    expect(dir).toBeDefined();
    expect(accountFile(dir!)?.account).toBeNull();                             // the file reads as signed out
    expect(Object.values(entries(dir!)).map(entry => entry.state)).toEqual(['staged', 'staged']);

    const next = await start(dir!);                                            // a readable start: the orphan pair goes, files and all
    expect(next.store.current()).toBeNull();
    expect(entries(dir!)).toEqual({});
    expect(bins(dir!)).toEqual([]);
    expect(accountFile(dir!)?.account).toBeNull();
  });

  test('a sign-out, a sign-in that crashed after staging, then a refused file (invalid JSON, over 64 KiB, an extra key, version 2): the start deletes the orphan pair and rewrites the file (a refused file is read)', async () => {
    const session = await firstSession();
    await session.signIn();
    expect(await session.store.clear(() => true)).toBe('durable');
    let crash: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) crash = session.snapshot(); };
    await session.signIn();
    expect(crash).toBeDefined();
    const valid = readFileSync(fileAt(crash!), 'utf8');                        // the file the sign-out wrote, naming no account
    const signedOut = JSON.parse(valid) as Record<string, unknown>;
    expect(signedOut.account).toBeNull();
    expect(Object.values(entries(crash!)).map(entry => entry.state)).toEqual(['staged', 'staged']);

    // Spec 4.4: a missing, invalid, oversized or extra-key file reads as no account. Unlike a file that cannot be read (an errno
    // code), a refused one was read: it names no reference, so the start deletes the orphan pair and finishStartup rewrites it.
    const refused: Array<[string, string]> = [
      ['invalid JSON', valid.slice(0, valid.lastIndexOf('}'))],
      ['over 64 KiB', valid + ' '.repeat(64 * 1024)],                         // valid JSON, refused for its size alone
      ['an extra key', JSON.stringify({ ...signedOut, extra: true })],
      ['version 2', JSON.stringify({ ...signedOut, version: 2 })],            // a value the schema refuses, beside the key it refuses
    ];
    for (const [index, [name, text]] of refused.entries()) {
      const dir = `${crash!}-refused-${index + 1}`;
      cpSync(crash!, dir, { recursive: true });
      writeFileSync(fileAt(dir), text);
      const next = await start(dir);
      expect(next.store.current(), name).toBeNull();
      expect(entries(dir), name).toEqual({});
      expect(bins(dir), name).toEqual([]);
      expect(readFileSync(fileAt(dir), 'utf8'), name).not.toBe(text);         // rewritten
      expect(Object.keys(accountFile(dir) ?? {}).sort(), name).toEqual(Object.keys(signedOut).sort());
      expect(accountFile(dir)?.account, name).toBeNull();
    }
  });

  test('a first sign-in that crashed before commit 1, a sign-in or a refresh before commit 3 and a refresh before commit 4, then the file naming the new pair is refused (invalid JSON, over 64 KiB, an extra key, version 2): the start deletes the staged entries and rewrites the file (a refused file names no reference, beside a committed account too)', async () => {
    // Spec 4.4 again, for a file that still names an account (a newer app's file, say): what a refused file names is not read,
    // so it names no reference whatever it holds, and the start deletes the staged entries it names as it deletes any unreferenced
    // one. After a sign-in the old account's pair is committed beside the new one (a downgrade finds a signed-in vault), so a keep
    // that holds while the vault has a committed entry beside a refused file fails here too.
    const crashes: Array<[Kind, number, string[]]> = [
      ['first sign-in', 1, ['staged', 'staged']],
      ['sign-in', 3, ['staged', 'staged']],
      ['refresh', 3, ['staged', 'staged']],
      ['refresh', 4, ['committed', 'staged']],
    ];
    for (const [kind, at, states] of crashes) {
      const { dir: crash, pair, old } = await crashBeforeCommit(kind, at);
      const valid = readFileSync(fileAt(crash), 'utf8');                       // the file the replace wrote, naming the new pair
      const named = JSON.parse(valid) as Record<string, unknown>;
      expect(refsOf(accountFile(crash)?.account), kind).toEqual(pair);
      expect(pair.map(ref => entries(crash)[ref]?.state), kind).toEqual(states);
      expect(old.map(ref => entries(crash)[ref]?.state), kind).toEqual(old.map(() => 'committed'));
      const committed = Object.keys(entries(crash)).filter(ref => entries(crash)[ref]?.state === 'committed');

      const refused: Array<[string, string]> = [
        ['invalid JSON', valid.slice(0, valid.lastIndexOf('}'))],
        ['over 64 KiB', valid + ' '.repeat(64 * 1024)],
        ['an extra key', JSON.stringify({ ...named, extra: true })],
        ['version 2', JSON.stringify({ ...named, version: 2 })],
      ];
      for (const [index, [name, text]] of refused.entries()) {
        const step = `${kind} before commit ${at}, ${name}`;
        const dir = `${crash}-refused-${index + 1}`;
        cpSync(crash, dir, { recursive: true });
        writeFileSync(fileAt(dir), text);
        const next = await start(dir);
        expect(next.store.current(), step).toBeNull();
        // every staged entry goes, files and all; only entries committed at the crash may stay
        expect(Object.keys(entries(dir)).filter(ref => !committed.includes(ref)), step).toEqual([]);
        expect(bins(dir).filter(bin => !committed.some(ref => bin === `${ref}.bin`)), step).toEqual([]);
        expect(readFileSync(fileAt(dir), 'utf8'), step).not.toBe(text);       // rewritten
        expect(Object.keys(accountFile(dir) ?? {}).sort(), step).toEqual(Object.keys(named).sort());
        expect(accountFile(dir)?.account, step).toBeNull();
      }
    }
  });

  test('a first sign-in that crashed after staging, before any file existed, and a sign-in that crashed after staging or a refresh before commit 3 beside a committed account, its file then lost: a start deletes the staged entries (a missing file is no account)', async () => {
    const session = await firstSession();
    let dir: string | undefined;
    session.hooks.afterStaged = count => { if (count === 2) dir = session.snapshot(); };
    await session.signIn();
    expect(dir).toBeDefined();
    expect(existsSync(fileAt(dir!))).toBe(false);
    expect(Object.values(entries(dir!)).filter(entry => entry.state === 'staged')).toHaveLength(2);

    const next = await start(dir!);
    expect(next.store.current()).toBeNull();
    expect(entries(dir!)).toEqual({});
    expect(bins(dir!)).toEqual([]);

    // A missing file beside a committed account: the file is gone, not unreadable, so it names no reference and the start deletes
    // the staged entries all the same; only entries committed at the crash may stay.
    const signedIn = await firstSession();
    await signedIn.signIn();
    let orphan: string | undefined;
    signedIn.hooks.afterStaged = count => { if (count === 4) orphan = signedIn.snapshot(); };
    await signedIn.signIn();
    expect(orphan).toBeDefined();
    const lost: Array<[string, string]> = [['a sign-in after staging', orphan!], ['a refresh before commit 3', (await crashBeforeCommit('refresh', 3)).dir]];
    for (const [name, crash] of lost) {
      const committed = Object.keys(entries(crash)).filter(ref => entries(crash)[ref]?.state === 'committed');
      expect(committed, name).toHaveLength(2);
      expect(Object.values(entries(crash)).filter(entry => entry.state === 'staged'), name).toHaveLength(2);
      fs.rmSync(fileAt(crash));
      const after = await start(crash);
      expect(after.store.current(), name).toBeNull();
      expect(Object.keys(entries(crash)).filter(ref => !committed.includes(ref)), name).toEqual([]);
      expect(bins(crash).filter(bin => !committed.some(ref => bin === `${ref}.bin`)), name).toEqual([]);
    }
  });

  test('a file issued to another app, with an orphan pair beside it: the start deletes the account and the orphan', async () => {
    const session = await firstSession();
    await session.signIn();
    let dir: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) dir = session.snapshot(); };
    await session.signIn();
    expect(dir).toBeDefined();

    const next = await start(dir!, { clientId: 'Iv1.another-app' });
    expect(next.store.current()).toBeNull();
    expect(next.store.openedAppChanged()).toBe(true);
    expect(entries(dir!)).toEqual({});
    expect(bins(dir!)).toEqual([]);
    expect(accountFile(dir!)?.account).toBeNull();
  });

  test('the vault reconcile with only the references deletes unreferenced staged and tombstoned entries and commits referenced ones', async () => {
    const root = await mkdtemp(join(tmpdir(), 'x2-1-journey-')); roots.push(root);
    const dir = join(root, 'vault');
    const vault = new Vault(dir, cryptor); await vault.initialize('epoch-1');
    const unreferenced = await vault.saveStaged('x2-unreferenced');
    const referenced = await vault.saveStaged('x2-referenced');
    const tombstoned = await vault.saveStaged('x2-tombstoned'); await vault.commit(tombstoned); await vault.tombstone(tombstoned);
    await vault.reconcile(new Set([referenced]));
    const index = (JSON.parse(readFileSync(join(dir, 'index.json'), 'utf8')) as { entries: Record<string, { state: string }> }).entries;
    expect(Object.keys(index)).toEqual([referenced]);
    expect(index[referenced]?.state).toBe('committed');
    expect(readdirSync(dir).filter(name => name.endsWith('.bin'))).toEqual([`${referenced}.bin`]);
    expect([unreferenced, tombstoned].some(ref => existsSync(join(dir, `${ref}.bin`)))).toBe(false);
  });
});

// What the rows above leave out of an unread start (review loop round 9): the same failure at every start (a lasting cause), engine
// credentials beside the kept pair, the tombstone at the open and the read, and an orphan pair beside each code at each point.
describe('X2-1: unread starts in more shapes: a lasting cause, engine credentials, the tombstone at each point, every code beside an orphan', ROW, () => {
  // A lasting cause gives the same failure, code and call, at every start: a directory on the way that may not be searched (every path
  // in it fails, a copy kept beside the account file too), a permission that denies reading the file (at the open) or a failing disk
  // (at the read). So the same failure at four starts in a row is no sign the pair was abandoned, and what a copy beside the file names
  // is no way to read the account.
  test('first sign-in before commit 1, sign-in before commit 3 and refresh before commit 4, then the same failure at four starts in a row, ten years apart (EACCES for a directory that may not be searched, EACCES at the open, EIO at the read): the pair survives all four and is live and committed after the next', { timeout: 300_000 }, async () => {
    const causes: Array<[Kind, number, string[], string, Phase]> = [
      ['first sign-in', 1, ['staged', 'staged'], 'EACCES', 'dir'],
      ['sign-in', 3, ['staged', 'staged'], 'EACCES', 'open'],
      ['refresh', 4, ['committed', 'staged'], 'EIO', 'read'],
    ];
    for (const [kind, at, states, code, phase] of causes) {
      vi.useRealTimers();
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');

      for (const index of [0, 1, 2, 3]) {
        const step = `${kind}, start ${index + 1} (${code} at the ${phase})`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: phase });
        expect(unread.store.current(), step).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
      }

      vi.useRealTimers(); later(3650 * 5);
      await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
    }
  });

  // The engine holds credentials of its own, each a vault entry it names at every start. A start that cannot read the account file
  // meets them beside the kept pair: it commits a staged one the engine names, and keeps the pair whatever the engine names.
  test('first sign-in before commit 1 and refresh before commit 4, each beside a staged entry the engine names, then EACCES at the stat, EBUSY at the open and EIO at the read at three starts in a row: the engine\'s entry is committed, the pair survives all three and is live and committed after the next', async () => {
    const forms: Array<[Kind, number, string[]]> = [['first sign-in', 1, ['staged', 'staged']], ['refresh', 4, ['committed', 'staged']]];
    for (const [kind, at, states] of forms) {
      vi.useRealTimers();
      const { dir, pair, engine } = await crashBeforeCommit(kind, at, true);
      expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(states);
      expect(engine.map(ref => entries(dir)[ref]?.state), kind).toEqual(['staged']);
      const before = readFileSync(fileAt(dir), 'utf8');

      for (const [index, code] of ['EACCES', 'EBUSY', 'EIO'].entries()) {
        const step = `${kind}, start ${index + 1} (${code} at the ${PHASES[index]})`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: PHASES[index], engine });
        expect(unread.store.current(), step).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
        expect(engine.map(ref => entries(dir)[ref]?.state), step).toEqual(['committed']);
      }

      vi.useRealTimers(); later(3650 * 4);
      await expectAlone(dir, await start(dir, { engine }), pair, engine);       // the next start reads the file and commits the pair
    }
  });

  // The engine stores a key whenever it runs, an unreadable session too (review loop 12 RL12-P2): then the vault holds a staged entry
  // newer than the pair to keep, which the next start commits, so the pair to keep is older than a committed entry. The age of the pair
  // against what the vault holds is no sign it was abandoned.
  test('first sign-in before commit 1 and refresh before commit 4, the engine storing a key during the first of three unreadable starts, ten years apart (EACCES at the stat, EBUSY at the open, EIO at the read), which the next two commit: the pair survives all three and is live and committed after the next', async () => {
    const forms: Array<[Kind, number, string[]]> = [['first sign-in', 1, ['staged', 'staged']], ['refresh', 4, ['committed', 'staged']]];
    for (const [kind, at, states] of forms) {
      vi.useRealTimers();
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');
      let engine: string[] = [];

      for (const [index, code] of ['EACCES', 'EBUSY', 'EIO'].entries()) {
        const step = `${kind}, start ${index + 1} (${code} at the ${PHASES[index]})`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: PHASES[index], engine });
        if (index === 0) {                                                       // during that session the engine stores a key
          const vault = new (await load()).Vault(join(dir, 'vault'), cryptor); await vault.initialize('epoch-2');
          engine = [await vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`)];
          expect(engine.map(ref => entries(dir)[ref]?.state), step).toEqual(['staged']);
        } else expect(engine.map(ref => entries(dir)[ref]?.state), step).toEqual(['committed']);
        expect(unread.store.current(), step).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
      }

      vi.useRealTimers(); later(3650 * 4);
      await expectAlone(dir, await start(dir, { engine }), pair, engine);       // the next start reads the file and commits the pair
    }
  });

  // A tombstone and an engine's staged entry at every code and every point (review loop 11 RL11-P1): a start that cannot read the file
  // deletes a tombstoned pair and commits a staged entry the engine names whatever the code and wherever the read fails. Each start runs
  // on a fresh copy of the crash, so none meets a vault an earlier start already reconciled, and a rule that spares the tombstone or
  // leaves the engine's entry staged at one code or one point fails there.
  test('a sign-out whose removals failed and a refresh whose removals failed, each beside a staged entry the engine names, then EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL or UNKNOWN at the stat, the open, the read or the directory, each start on a fresh copy (after the sign-out under an empty client id, after the refresh with encryption unavailable): the start deletes the tombstoned pair, commits the engine\'s entry and keeps the account', { timeout: 300_000 }, async () => {
    for (const [form, signedIn] of [['a sign-out', false], ['a refresh', true]] as Array<[string, boolean]>) {
      vi.useRealTimers();
      const session = await firstSession();
      const engineRef = await session.vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`);
      const a = await session.signIn();
      session.hooks.failRemove = true;
      const live = signedIn ? refsOf(await session.refresh(a)) : [];
      if (!signedIn) expect(await session.store.clear(() => true)).toBe('durable');
      const crash = session.snapshot();
      expect(refsOf(a).map(ref => entries(crash)[ref]?.state), form).toEqual(['tombstoned', 'tombstoned']);
      expect(live.map(ref => entries(crash)[ref]?.state), form).toEqual(live.map(() => 'committed'));
      expect(entries(crash)[engineRef]?.state, form).toBe('staged');
      const kept = [...live, engineRef];

      for (const code of ['EACCES', 'EBUSY', 'EIO', 'EPERM', 'EMFILE', 'EINVAL', 'UNKNOWN']) for (const phase of [...PHASES, 'dir'] as Phase[]) {
        const step = `${form}, ${code} at the ${phase}`;
        const dir = `${crash}-${code}-${phase}`;
        cpSync(crash, dir, { recursive: true });
        const unread = await start(dir, { unread: code, at: phase, engine: [engineRef], ...OTHER_INPUTS[signedIn ? 1 : 0] });
        expect(unread.store.current(), step).toBeNull();
        expect(Object.keys(entries(dir)).sort(), step).toEqual([...kept].sort());                       // the tombstoned pair is gone,
        expect(bins(dir), step).toEqual(kept.map(ref => `${ref}.bin`).sort());                         // files and all,
        expect(kept.map(ref => entries(dir)[ref]?.state), step).toEqual(kept.map(() => 'committed'));  // the account and the engine's entry committed
      }
    }
  });

  // No code and no point at which a start cannot read the file makes an orphan pair (staged before the file named it) one to keep:
  // each of the seven codes at the stat, the open, the read and the directory (review loop 13 RL13-P1: the directory too), at two
  // starts in a row ten years apart, each code and point on a fresh copy of the crash, then a readable start ten years later. So a
  // hold of unreferenced staged entries keyed on one code or one point (the directory with any code, taken for another instance
  // mid-replace in a locked directory) has no code and no point left to pass at.
  test('a crash after staging, before the file write, then two starts in a row that cannot read the file with one code at one point (EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL or UNKNOWN; at the stat, the open, the read or the directory), each code and point on a fresh copy of the crash, the first under an empty client id, the second with encryption unavailable: the next readable start deletes the orphan pair', { timeout: 300_000 }, async () => {
    const session = await firstSession();
    const a = refsOf(await session.signIn());
    let crash: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) crash = session.snapshot(); };
    await session.signIn();
    expect(crash).toBeDefined();
    expect(Object.values(entries(crash!)).filter(entry => entry.state === 'staged')).toHaveLength(2);

    for (const code of ['EACCES', 'EBUSY', 'EIO', 'EPERM', 'EMFILE', 'EINVAL', 'UNKNOWN']) for (const phase of [...PHASES, 'dir'] as Phase[]) {
      const dir = `${crash!}-${code}-${phase}`;
      cpSync(crash!, dir, { recursive: true });
      const step = `${code} at the ${phase}`;
      for (const index of [0, 1]) {                                            // the same failure twice, ten years apart
        vi.useRealTimers(); later(3650 * (index + 1));
        expect((await start(dir, { unread: code, at: phase, ...OTHER_INPUTS[index] })).store.current(), step).toBeNull();
      }
      vi.useRealTimers(); later(3650 * 3);
      const next = await start(dir);
      expect(refsOf(next.store.current()), step).toEqual(a);
      expect(Object.keys(entries(dir)).sort(), step).toEqual([...a].sort());
      expect(bins(dir), step).toEqual(a.map(ref => `${ref}.bin`).sort());
    }
  });
});

// What an unreadable start still deletes, in every vault state the journey builds beside the account file (review loop 10): an
// account's pair committed or none (signed out), a pair tombstoned by a sign-out's or a refresh's removals that failed or none, a
// staged entry the engine names or none, and an orphan pair (staged by a sign-in that crashed before its file write) or none. In every
// one of them an unreadable start deletes the tombstoned entries, commits the engine's staged entry and leaves the committed pair, and
// the next readable start deletes the orphan pair. The two rows build each such state with something to delete (a tombstoned pair, an
// orphan pair or both), so a rule that spares what must go only in some state of the vault (beside a committed entry or none, beside
// an engine entry or none, beside a tombstone or none) has no state left to pass in. Each state's three unreadable starts fail with
// EACCES, EBUSY and EIO at the stat, the open and the read, the first point moving on from one state to the next.
interface VaultState { committed: boolean; tombstoned: boolean; engine: boolean; orphan: boolean }
const vaultStates = (committed: boolean): VaultState[] => [false, true].flatMap(engine =>
  [[true, false], [false, true], [true, true]].map(([tombstoned, orphan]) => ({ committed, tombstoned: tombstoned!, engine, orphan: orphan! })));
const stateName = (state: VaultState) => [state.committed ? 'a committed pair' : 'no committed entry', state.tombstoned ? 'a tombstoned pair' : 'no tombstone',
  state.engine ? "an engine's staged entry" : 'no engine entry', state.orphan ? 'an orphan pair' : 'no orphan'].join(', ');

/** The data directory in `state`: an account signs in (beside the engine's staged entry, if any); with no committed entry it signs out
 *  (its removals failing when the pair is to stay tombstoned), with a committed one and a tombstone it refreshes with its removals
 *  failing; and with an orphan a further sign-in crashes after staging, before its file write. */
async function vaultState(state: VaultState) {
  const session = await firstSession();
  const engine = state.engine ? [await session.vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`)] : [];
  const a = await session.signIn();
  let live = refsOf(a); let tombstoned: string[] = []; let staged = 2;
  session.hooks.failRemove = state.tombstoned;
  if (!state.committed) {
    expect(await session.store.clear(() => true)).toBe('durable');
    tombstoned = state.tombstoned ? live : []; live = [];
  } else if (state.tombstoned) {
    tombstoned = live; live = refsOf(await session.refresh(a)); staged += 2;
  }
  let dir: string | undefined;
  if (state.orphan) {
    const at = staged + 2;
    session.hooks.afterStaged = count => { if (count === at) dir = session.snapshot(); };
    await session.signIn();
  } else dir = session.snapshot();
  expect(dir).toBeDefined();
  const index = entries(dir!);
  const orphan = Object.keys(index).filter(ref => ![...live, ...tombstoned, ...engine].includes(ref));
  expect(refsOf(accountFile(dir!)?.account)).toEqual(live);
  expect([...live, ...tombstoned, ...engine].map(ref => index[ref]?.state))
    .toEqual([...live.map(() => 'committed'), ...tombstoned.map(() => 'tombstoned'), ...engine.map(() => 'staged')]);
  expect(orphan.map(ref => index[ref]?.state)).toEqual(state.orphan ? ['staged', 'staged'] : []);
  return { dir: dir!, live, tombstoned, engine };
}

const UNREAD_CODES = ['EACCES', 'EBUSY', 'EIO'];
/** A row: every state of `vaultStates(committed)`, three unreadable starts, then a readable one. */
function deletesInEveryState(committed: boolean) {
  return async () => {
    for (const [n, state] of vaultStates(committed).entries()) {
      const name = stateName(state);
      vi.useRealTimers();
      const { dir, live, tombstoned, engine } = await vaultState(state);
      const kept = [...live, ...engine];
      for (const index of [0, 1, 2]) {
        const phase = PHASES[(n + index) % 3]!; const code = UNREAD_CODES[index]!;
        const step = `${name}: start ${index + 1} (${code} at the ${phase})`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: phase, engine });
        expect(unread.store.current(), step).toBeNull();
        expect(tombstoned.filter(ref => entries(dir)[ref] !== undefined), step).toEqual([]);   // the tombstoned pair is gone,
        expect(bins(dir).filter(bin => tombstoned.some(ref => bin === `${ref}.bin`)), step).toEqual([]);   // files and all
        expect(kept.map(ref => entries(dir)[ref]?.state), step).toEqual(kept.map(() => 'committed'));   // the account and the engine's entry stay, committed
        for (const ref of kept) expect(bins(dir), step).toContain(`${ref}.bin`);
      }
      vi.useRealTimers(); later(3650 * 4);
      const next = await start(dir, { engine });                                // a readable start: the orphan pair goes too
      expect(refsOf(next.store.current()), name).toEqual(live);
      expect(Object.keys(entries(dir)).sort(), name).toEqual([...kept].sort());
      expect(Object.values(entries(dir)).every(entry => entry.state === 'committed'), name).toBe(true);
      expect(bins(dir), name).toEqual(kept.map(ref => `${ref}.bin`).sort());
    }
  };
}

describe('X2-1: what an unreadable start still deletes, in every vault state', ROW, () => {
  test('beside no committed entry (signed out): a tombstoned pair, an orphan pair or both, with or without a staged entry the engine names, then EACCES, EBUSY and EIO at three starts in a row, ten years apart (at the stat, the open and the read in turn): each start deletes the tombstoned pair and commits the engine\'s entry, and the next readable start deletes the orphan pair', { timeout: 300_000 },
    deletesInEveryState(false));

  test('beside the old committed pair (signed in): a tombstoned pair, an orphan pair or both, with or without a staged entry the engine names, then EACCES, EBUSY and EIO at three starts in a row, ten years apart (at the stat, the open and the read in turn): each start deletes the tombstoned pair, commits the engine\'s entry and keeps the account, and the next readable start deletes the orphan pair', { timeout: 300_000 },
    deletesInEveryState(true));
});

// What an unreadable start must keep, in every vault state beside the pair to keep (review loop 11 RL11-P3): the account's last replace
// crashed before its pair's first commit, so the file names a staged pair, beside no committed entry (a sign-in after a sign-out) or
// beside the old committed pair (a refresh of it); beside it a pair tombstoned by that sign-out's or an earlier refresh's removals that
// failed or none, a staged entry the engine names or none, and an orphan pair (two staged entries nothing names) or none. In every one
// of them an unreadable start keeps the staged pair the file names and the old committed pair, deletes the tombstoned pair and commits
// the engine's entry, and the next readable start has the pair live and committed, nothing else left but the engine's entry. So a rule
// that drops the keep only in some state of the vault (beside a tombstone, an engine entry, an orphan or a committed entry, or none)
// has no state left to pass in. Each state's three unreadable starts fail with EACCES, EBUSY and EIO at the stat, the open and the read,
// the first point moving on from one state to the next. Beside an orphan pair a second one is staged during the first unreadable
// start's session (a sign-in retried while the file cannot be read, crashed before its file write; review loop 14 RL14-P1), so the
// pair to keep is newer than one orphan pair and older than the other: a rule that keeps only the newest staged entries nothing names
// (one replace in flight at a time), or only the oldest, has no order left to pass in.
const keepStates = (committed: boolean): VaultState[] => [false, true].flatMap(engine => [false, true].flatMap(tombstoned =>
  [false, true].map(orphan => ({ committed, tombstoned, engine, orphan }))));

/** The data directory in `state`, with a pair to keep: an account signs in (beside the engine's staged entry, if any); with no
 *  committed entry it signs out (its removals failing when a pair is to stay tombstoned), with a committed one and a tombstone it
 *  refreshes with its removals failing; with an orphan two staged entries nothing names are saved; then a sign-in (signed out) or a
 *  refresh (signed in) crashes before its pair's first commit, the file naming its staged pair. */
async function keepState(state: VaultState) {
  const session = await firstSession();
  const engine = state.engine ? [await session.vault.saveStaged(`x2-engine-${randomBytes(16).toString('hex')}`)] : [];
  let account = await session.signIn();
  let old = refsOf(account); let tombstoned: string[] = [];
  session.hooks.failRemove = state.tombstoned;
  if (!state.committed) {
    expect(await session.store.clear(() => true)).toBe('durable');
    tombstoned = state.tombstoned ? old : []; old = [];
  } else if (state.tombstoned) {
    tombstoned = old; account = await session.refresh(account); old = refsOf(account);
  }
  session.hooks.failRemove = false;
  const orphan = state.orphan
    ? [await session.vault.saveStaged(`x2-orphan-${randomBytes(16).toString('hex')}`), await session.vault.saveStaged(`x2-orphan-${randomBytes(16).toString('hex')}`)]
    : [];
  let dir: string | undefined;
  session.hooks.beforeCommit = () => { dir ??= session.snapshot(); };
  const pair = refsOf(state.committed ? await session.refresh(account) : await session.signIn());
  expect(dir).toBeDefined();
  const index = entries(dir!);
  expect(refsOf(accountFile(dir!)?.account)).toEqual(pair);
  const all = [...pair, ...old, ...tombstoned, ...engine, ...orphan];
  expect(Object.keys(index).sort()).toEqual([...all].sort());
  expect(all.map(ref => index[ref]?.state)).toEqual([...pair.map(() => 'staged'), ...old.map(() => 'committed'),
    ...tombstoned.map(() => 'tombstoned'), ...engine.map(() => 'staged'), ...orphan.map(() => 'staged')]);
  return { dir: dir!, pair, old, tombstoned, engine };
}

/** A row: every state of `keepStates(committed)`, three unreadable starts, then a readable one. */
function keepsInEveryState(committed: boolean) {
  return async () => {
    for (const [n, state] of keepStates(committed).entries()) {
      const name = `the pair to keep beside ${stateName(state)}`;
      vi.useRealTimers();
      const { dir, pair, old, tombstoned, engine } = await keepState(state);
      const before = readFileSync(fileAt(dir), 'utf8');
      const stays = [...old, ...engine];
      for (const index of [0, 1, 2]) {
        const phase = PHASES[(n + index) % 3]!; const code = UNREAD_CODES[index]!;
        const step = `${name}: start ${index + 1} (${code} at the ${phase})`;
        vi.useRealTimers(); later(3650 * (index + 1));
        const unread = await start(dir, { unread: code, at: phase, engine });
        expect(unread.store.current(), step).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(['staged', 'staged']);   // the pair the file names stays,
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);                    // files and all
        expect(stays.map(ref => entries(dir)[ref]?.state), step).toEqual(stays.map(() => 'committed'));   // the old pair and the engine's entry, committed
        expect(tombstoned.filter(ref => entries(dir)[ref] !== undefined), step).toEqual([]);   // the tombstoned pair is gone,
        expect(bins(dir).filter(bin => tombstoned.some(ref => bin === `${ref}.bin`)), step).toEqual([]);   // files and all
        if (index === 0 && state.orphan) {   // during that session a sign-in stages and crashes before its file write: an orphan pair newer than the pair to keep
          const vault = new (await load()).Vault(join(dir, 'vault'), cryptor); await vault.initialize('epoch-2');
          const late = [await vault.saveStaged(`x2-orphan-${randomBytes(16).toString('hex')}`), await vault.saveStaged(`x2-orphan-${randomBytes(16).toString('hex')}`)];
          expect(late.map(ref => entries(dir)[ref]?.state), step).toEqual(['staged', 'staged']);
        }
      }
      vi.useRealTimers(); later(3650 * 4);
      await expectAlone(dir, await start(dir, { engine }), pair, engine);       // the next start reads the file, commits the pair and deletes both orphan pairs
    }
  };
}

/** A keep-at-each-point row (review loop 12 RL12-P1, review loop 13 RL13-P2): each crash, then each of the seven codes at the stat,
 *  the open, the read and the directory at two starts in a row, ten and twenty years on, each code and point on a fresh copy of the
 *  crash, the first start under an empty client id and the second with encryption unavailable (review loop 16: OTHER_INPUTS), then
 *  a readable start ten years after the second, under the first session's client id with encryption available. */
function keepsAtEachPoint(crashes: Array<[Kind, number, string[]]>) {
  return async () => {
    for (const [kind, at, states] of crashes) {
      vi.useRealTimers();
      const { dir: crash, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(crash)[ref]?.state), kind).toEqual(states);
      const before = readFileSync(fileAt(crash), 'utf8');

      for (const code of ['EACCES', 'EBUSY', 'EIO', 'EPERM', 'EMFILE', 'EINVAL', 'UNKNOWN']) for (const phase of [...PHASES, 'dir'] as Phase[]) {
        const dir = `${crash}-${code}-${phase}`;
        cpSync(crash, dir, { recursive: true });
        for (const index of [0, 1]) {                                          // the same failure twice, ten years apart
          const step = `${kind}, crash before commit ${at}, ${code} at the ${phase}, start ${index + 1}`;
          vi.useRealTimers(); later(3650 * (index + 1));
          const unread = await start(dir, { unread: code, at: phase, ...OTHER_INPUTS[index] });   // under an empty client id, then with encryption unavailable
          expect(unread.store.current(), step).toBeNull();
          expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
          expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
          for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
        }
        vi.useRealTimers(); later(3650 * 3);
        await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
      }
    }
  };
}

describe('X2-1: what an unreadable start must keep, in every vault state', ROW, () => {
  // The pair to keep at every code and every point (review loop 12 RL12-P1), the same failure twice (review loop 13 RL13-P2): each of the
  // journey's four crashes, then each of the seven codes at the stat, the open, the read and the directory at two starts in a row, ten
  // years apart, then a readable start, each code and point on a fresh copy of the crash. So a rule that drops the keep for one code at
  // one point (the directory with any code but EACCES, taken for a lost volume), at the first such start or at the second, has no code,
  // no point and no start left to pass at, beside no committed entry or beside one. The first start of each runs under an empty client
  // id and the second with encryption unavailable (review loop 16 R16P-1, R16P-2), so a rule that drops the keep when the app is not
  // configured (no sign-in can be in flight in that build) or when the vault cannot encrypt has none left either. Two rows, the
  // crashes of a sign-in and of a refresh, each inside its 300 s.
  test('the pair to keep at every code and every point, after a sign-in: first sign-in before commit 1 and sign-in before commit 3, then EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL or UNKNOWN at the stat, the open, the read or the directory at two starts in a row, ten years apart, each on a fresh copy of the crash, the first under an empty client id, the second with encryption unavailable: the pair survives both and is live and committed after the next', { timeout: 300_000 },
    keepsAtEachPoint([['first sign-in', 1, ['staged', 'staged']], ['sign-in', 3, ['staged', 'staged']]]));

  test('the pair to keep at every code and every point, after a refresh: refresh before commit 3 and refresh before commit 4, then EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL or UNKNOWN at the stat, the open, the read or the directory at two starts in a row, ten years apart, each on a fresh copy of the crash, the first under an empty client id, the second with encryption unavailable: the pair survives both and is live and committed after the next', { timeout: 300_000 },
    keepsAtEachPoint([['refresh', 3, ['staged', 'staged']], ['refresh', 4, ['committed', 'staged']]]));

  test('a pair to keep beside no committed entry (a sign-in after a sign-out, crashed before its first commit): with or without a tombstoned pair, a staged entry the engine names and an orphan pair (and a second orphan pair staged during the first unreadable start\'s session), then EACCES, EBUSY and EIO at three starts in a row, ten years apart (at the stat, the open and the read in turn): each start keeps the staged pair the file names, deletes the tombstoned pair and commits the engine\'s entry, and the next readable start has the pair live and committed', { timeout: 300_000 },
    keepsInEveryState(false));

  test('a pair to keep beside the old committed pair (a refresh, crashed before its first commit): with or without a tombstoned pair, a staged entry the engine names and an orphan pair (and a second orphan pair staged during the first unreadable start\'s session), then EACCES, EBUSY and EIO at three starts in a row, ten years apart (at the stat, the open and the read in turn): each start keeps the staged pair the file names and the old pair, deletes the tombstoned pair and commits the engine\'s entry, and the next readable start has the pair live and committed', { timeout: 300_000 },
    keepsInEveryState(true));
});

// The point of the start before (review loop 14 RL14-P2): the rows above meet the directory only as the first start after the crash or
// right after a start at the directory, so a rule keyed on the point the previous start failed at had transitions left to pass at. Here
// one data directory meets seventeen unreadable starts in a row, a year apart, whose points run through every ordered pair of the stat,
// the open, the read and the directory (each pair once, a de Bruijn order), the code moving on through the seven at each start, then a
// readable start. So a rule that drops the pair to keep, or holds an orphan pair, when one point follows another (the directory right
// after a start that failed at the file, taken for a swapped volume or for another instance that took the directory over) has no pair of
// points left to pass at. Pairs of codes across two starts are not all met: the code moves on with the start, not with the pair.
const POINT_ORDER: Phase[] = ['stat', 'stat', 'open', 'stat', 'read', 'stat', 'dir', 'open', 'open', 'read', 'open', 'dir', 'read', 'read', 'dir', 'dir', 'stat'];
const EVERY_CODE = ['EACCES', 'EBUSY', 'EIO', 'EPERM', 'EMFILE', 'EINVAL', 'UNKNOWN'];
/** Seventeen unreadable starts on `dir` in POINT_ORDER, a year apart, `check` after each; the clock is then a year past the last. */
async function everyPairOfPoints(dir: string, label: string, check: (step: string) => void) {
  expect(new Set(POINT_ORDER.slice(1).map((phase, index) => `${POINT_ORDER[index]} then ${phase}`)).size).toBe(16);
  for (const [index, phase] of POINT_ORDER.entries()) {
    const code = EVERY_CODE[index % EVERY_CODE.length]!;
    const step = `${label}, start ${index + 1} (${code} at the ${phase}${index ? `, after the ${POINT_ORDER[index - 1]}` : ''})`;
    vi.useRealTimers(); later(365 * (index + 1));
    expect((await start(dir, { unread: code, at: phase })).store.current(), step).toBeNull();
    check(step);
  }
  vi.useRealTimers(); later(365 * (POINT_ORDER.length + 1));
}

describe('X2-1: the point of the start before, every ordered pair of points at two starts in a row', ROW, () => {
  test('first sign-in before commit 1 and refresh before commit 4, then seventeen unreadable starts in a row, a year apart, whose points run through every ordered pair of the stat, the open, the read and the directory, the code moving on through EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL and UNKNOWN: the pair survives all seventeen and is live and committed after the next', { timeout: 300_000 }, async () => {
    const forms: Array<[Kind, number, string[]]> = [['first sign-in', 1, ['staged', 'staged']], ['refresh', 4, ['committed', 'staged']]];
    for (const [kind, at, states] of forms) {
      vi.useRealTimers();
      const { dir, pair } = await crashBeforeCommit(kind, at);
      expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(states);
      const before = readFileSync(fileAt(dir), 'utf8');
      await everyPairOfPoints(dir, `${kind}, crash before commit ${at}`, step => {
        expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(states);
        for (const ref of pair) expect(bins(dir), step).toContain(`${ref}.bin`);
      });
      await expectAlone(dir, await start(dir), pair);                          // the next start reads the file and commits the pair
    }
  });

  test('a crash after staging, before the file write, beside a committed account, then seventeen unreadable starts in a row, a year apart, whose points run through every ordered pair of the stat, the open, the read and the directory, the code moving on through EACCES, EBUSY, EIO, EPERM, EMFILE, EINVAL and UNKNOWN: each keeps the account, and the next readable start, under an empty client id with encryption unavailable, deletes the orphan pair', { timeout: 300_000 }, async () => {
    const session = await firstSession();
    const a = refsOf(await session.signIn());
    let dir: string | undefined;
    session.hooks.afterStaged = count => { if (count === 4) dir = session.snapshot(); };
    await session.signIn();
    expect(dir).toBeDefined();
    expect(Object.values(entries(dir!)).filter(entry => entry.state === 'staged')).toHaveLength(2);
    await everyPairOfPoints(dir!, 'the orphan pair', step => {
      expect(a.map(ref => entries(dir!)[ref]?.state), step).toEqual(['committed', 'committed']);   // the account stays, committed
    });
    await expectAlone(dir!, await start(dir!, { clientId: '', encryption: false }), a);   // a readable start not configured, unable to encrypt: the orphan pair goes, the account stays
  });
});

// The shapes of a sequence of starts (review loop 15 RL15-P1): every row above stages the pair to keep before the first unreadable
// start, so a rule whose state one start builds and a later start reads (staged entries an unreadable start kept, marked as kept, and a
// later unreadable start that keeps only marked ones, taking any other for one staged by a session that could not write the file) had
// shapes left to pass in. Here the shapes are generated, not written row by row: five events, an unreadable start, a readable start and
// three sessions in which the file reads again (a new store on the data directory, whose open() reads it), each ending in a crash: a
// sign-in before its new pair's first commit (the file names the pair, both entries staged), a refresh of the account the file names
// before its new pair's second commit (the file names the pair, one entry committed and one staged), and a sign-in after staging its
// pair, before the file write (an orphan pair). They run in a de Bruijn order that holds every ordered run of three of the five events
// (127 events, a year apart), the unreadable starts' codes moving on through the seven and their points through the stat, the open, the
// read and the directory; after the last, a readable start. After each unreadable start the pair the file names is in the vault in the
// states the crash left, files and all, and the file is as it was; after each readable start that pair is live and committed and
// nothing else is left. So a rule that keeps a pair only when it was staged before some earlier start, or drops one an earlier start's
// state does not account for (staged since the last unreadable start, by a session in which the file read again, or after a readable
// start), has no run of three events left to pass in.
type Event = 'unreadable' | 'readable' | 'sign-in' | 'refresh' | 'orphan';
const EVENTS: Event[] = ['unreadable', 'readable', 'sign-in', 'refresh', 'orphan'];
const EVENT_NAMES: Record<Event, string> = {
  unreadable: 'an unreadable start', readable: 'a readable start', 'sign-in': 'a sign-in crashed before its first commit',
  refresh: 'a refresh crashed before its second commit', orphan: 'a sign-in crashed after staging, before the file write',
};
/** A de Bruijn order of `symbols`: every ordered run of `n` of them once, cut open (the first n - 1 again at the end). */
function deBruijn<T>(symbols: T[], n: number): T[] {
  const k = symbols.length; const a = new Array<number>(k * n + 1).fill(0); const order: number[] = [];
  const next = (t: number, p: number): void => {
    if (t > n) { if (n % p === 0) order.push(...a.slice(1, p + 1)); return; }
    a[t] = a[t - p]!; next(t + 1, p);
    for (let j = a[t - p]! + 1; j < k; j++) { a[t] = j; next(t + 1, t); }
  };
  next(1, 1);
  return [...order, ...order.slice(0, n - 1)].map(index => symbols[index]!);
}
const SEQUENCE = deBruijn(EVENTS, 3);
const EVERY_POINT: Phase[] = [...PHASES, 'dir'];

/** A session in which the account file reads again: a new vault and store on `dir`, the store's open() reading the file, then a
 *  sign-in (or a refresh of the account the file names) that crashes before its new pair's commit `at` (counted from the open), or,
 *  as `orphan`, a sign-in that crashes after staging its pair, before the file write. The data directory as the crash leaves it is a
 *  copy beside `dir`. */
async function sessionCrash(dir: string, n: number, event: 'sign-in' | 'refresh' | 'orphan') {
  const subject = await load();
  const vault = new subject.Vault(join(dir, 'vault'), cryptor); await vault.initialize(`epoch-s${n}`);
  const hooks: Hooks = {};
  const store = new subject.GitHubAccountStore(fileAt(dir), recorded(vault, hooks), CLIENT, () => Date.now());
  await store.open();
  const live = store.current();
  let crash: string | undefined; let commits = 0; let staged = 0;
  const snapshot = () => { crash ??= join(dirname(dir), `sequence-${n}`); cpSync(dir, crash, { recursive: true }); };
  if (event === 'orphan') hooks.afterStaged = () => { if (++staged === 2) snapshot(); };
  else hooks.beforeCommit = () => { if (++commits === (event === 'sign-in' ? 1 : 2)) snapshot(); };
  const next = event === 'refresh'
    ? await store.replace(tokens(), Date.now(), 'refresh', current => current?.accessRef === live?.accessRef)
    : await store.replace(tokens(), Date.now(), 'sign-in', () => true);
  expect(crash, event).toBeDefined();
  return { dir: crash!, pair: refsOf(next) };
}

/** A start-sequence row: the crash, then SEQUENCE's events on its data directory, a year apart, then a readable start. */
function startSequence(kind: Kind, at: number, states: string[]) {
  return async () => {
    expect(SEQUENCE).toHaveLength(127);
    expect(new Set(SEQUENCE.slice(2).map((_, index) => SEQUENCE.slice(index, index + 3).join(' then '))).size).toBe(125);
    vi.useRealTimers();
    const crash = await crashBeforeCommit(kind, at);
    let dir = crash.dir; let pair = crash.pair; let held = states;
    expect(pair.map(ref => entries(dir)[ref]?.state), kind).toEqual(held);
    let before = readFileSync(fileAt(dir), 'utf8');
    let unreadable = 0; let sessions = 0;
    for (const [index, event] of SEQUENCE.entries()) {
      const step = `${kind}, crash before commit ${at}, event ${index + 1} (${EVENT_NAMES[event]}${index ? `, after ${EVENT_NAMES[SEQUENCE[index - 1]!]}` : ''})`;
      vi.useRealTimers(); later(365 * (index + 1));
      if (event === 'unreadable') {
        const code = EVERY_CODE[unreadable % EVERY_CODE.length]!; const phase = EVERY_POINT[unreadable % EVERY_POINT.length]!; unreadable++;
        const unread = await start(dir, { unread: code, at: phase });
        const where = `${step}: ${code} at the ${phase}`;
        expect(unread.store.current(), where).toBeNull();
        expect(readFileSync(fileAt(dir), 'utf8'), where).toBe(before);              // the file as it was
        expect(pair.map(ref => entries(dir)[ref]?.state), where).toEqual(held);    // the pair it names in the states the crash left,
        for (const ref of pair) expect(bins(dir), where).toContain(`${ref}.bin`);  // files and all
      } else if (event === 'readable') {
        await expectAlone(dir, await start(dir), pair);                        // the pair live and committed, nothing else left
        held = pair.map(() => 'committed'); before = readFileSync(fileAt(dir), 'utf8');
      } else {
        const session = await sessionCrash(dir, ++sessions, event);
        dir = session.dir;
        if (event !== 'orphan') {
          pair = session.pair; held = event === 'sign-in' ? ['staged', 'staged'] : ['committed', 'staged'];
          expect(refsOf(accountFile(dir)?.account), step).toEqual(pair);         // the crash came after the file named the new pair
          before = readFileSync(fileAt(dir), 'utf8');
        } else expect(readFileSync(fileAt(dir), 'utf8'), step).toBe(before);   // before the file write: the file as it was
        expect(pair.map(ref => entries(dir)[ref]?.state), step).toEqual(held);
      }
    }
    vi.useRealTimers(); later(365 * (SEQUENCE.length + 1));
    await expectAlone(dir, await start(dir), pair);                            // the next start reads the file and commits the pair
  };
}

describe('X2-1: the shapes of a sequence of starts, every run of three events', ROW, () => {
  test('first sign-in before commit 1, then 127 events a year apart in a de Bruijn order holding every run of three of an unreadable start, a readable start, a sign-in crashed before its first commit, a refresh crashed before its second and a sign-in crashed after staging (the file read again in each session), the codes and points moving on: after each unreadable start the pair the file names is kept, after each readable start it is live and committed, nothing else left', { timeout: 300_000 },
    startSequence('first sign-in', 1, ['staged', 'staged']));

  test('refresh before commit 4, then 127 events a year apart in a de Bruijn order holding every run of three of an unreadable start, a readable start, a sign-in crashed before its first commit, a refresh crashed before its second and a sign-in crashed after staging (the file read again in each session), the codes and points moving on: after each unreadable start the pair the file names is kept, after each readable start it is live and committed, nothing else left', { timeout: 300_000 },
    startSequence('refresh', 4, ['committed', 'staged']));
});
