// Lineage: the accepted pin of the host pack moonaliza-t1-build-core (tools/calibration/subject-pack/host/moonaliza-t1-build-core); make-repo.sh
// adds it to the accepted commit at tests/zz_accepted_u2_r7.test.ts and grade.sh places it in a candidate's checkout, where it runs against
// the candidate's source. The two U2-R7 rows of MoonAliza 18a6d21's tests/github-account-store.test.ts, a third for the committed pair, and
// five durable rows: a clear that reached disk removes its files in the same session, whichever write carried it, at the first attempt or
// at the retry (the retry's tombstone persist row is review finding RT1-5's). It names only what the base already has.
import { afterEach, describe, expect, test } from 'vitest';
import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, renameSync, rmSync } from 'node:fs';
import { mkdtemp, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Vault } from '../src/main/vault';
import { AccountFileSchema, GitHubAccountStore, type GitHubAccount } from '../src/main/github-account-store';

// U2-R7: a clear whose tombstone persist and every file write failed returns 'not-durable' and removes no file, so the next start can
// commit the staged pair the account file still names (docs/specification/github-sign-in.md 4.3 clear, 4.5 the 'not-durable' row).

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
const issued = () => ({ access: `r7-access-${randomBytes(16).toString('hex')}`, refresh: `r7-refresh-${randomBytes(16).toString('hex')}`,
  accessExpiresInS: 28_800, refreshExpiresInS: 15_897_600 });
const refsOf = (account: { accessRef: string; refreshRef: string | null } | null | undefined): string[] =>
  !account ? [] : account.refreshRef === null ? [account.accessRef] : [account.accessRef, account.refreshRef];

type Op = 'saveStaged' | 'commit' | 'tombstone' | 'remove' | 'has';
/** The real vault behind a counter: a hook sees each call's op and its count, and may change the disk before the call runs. */
function counted(real: Vault) {
  const counts = new Map<Op, number>(); const hooks = new Map<Op, (count: number) => void>();
  const enter = (op: Op) => { const count = (counts.get(op) ?? 0) + 1; counts.set(op, count); hooks.get(op)?.(count); };
  return {
    on(op: Op, hook: (count: number) => void) { hooks.set(op, hook); },
    vault: {
      saveStaged: (secret: string) => { enter('saveStaged'); return real.saveStaged(secret); },
      commit: (ref: string) => { enter('commit'); return real.commit(ref); },
      tombstone: (ref: string) => { enter('tombstone'); return real.tombstone(ref); },   // synchronous part first, as the real one
      remove: (ref: string) => { enter('remove'); return real.remove(ref); },
      has: (ref: string) => { enter('has'); return real.has(ref); },
    },
  };
}
/** The vault's index writes fail, as on a full disk; a tombstone's synchronous part still runs, and unlinks still land. */
function failVaultDisk(vault: Vault): () => void {
  const target = vault as unknown as Record<string, unknown>;
  target.persist = async () => { throw new Error('ENOSPC'); };
  return () => { delete target.persist; };
}

const roots: string[] = [];
afterEach(async () => { for (const root of roots.splice(0)) await rm(root, { recursive: true, force: true }); });

async function harness() {
  const root = await mkdtemp(join(tmpdir(), 'r7-accepted-')); roots.push(root);
  const data = join(root, 'data'); const file = join(data, 'github', 'account.json');
  const vault = new Vault(join(data, 'vault'), cryptor); await vault.initialize('epoch-1');
  const spy = counted(vault);
  const store = new GitHubAccountStore(file, spy.vault, CLIENT, () => T0);
  await store.open();
  let signOuts = 0; let copies = 0;
  const signInAdmit = () => { const s0 = signOuts; return () => signOuts === s0; };
  return {
    data, file, vault, spy, store, signInAdmit,
    signOut() { signOuts++; return store.clear(() => true); },
    async signIn() { const account = await store.replace(issued(), T0, 'sign-in', signInAdmit()); if (!account) throw new Error('not admitted'); return account; },
    refresh(from: GitHubAccount) { return store.replace(issued(), T0 + 60_000, 'refresh', live => live?.accessRef === from.accessRef); },
    named() { return existsSync(file) ? refsOf(AccountFileSchema.parse(JSON.parse(readFileSync(file, 'utf8'))).account) : []; },
    async bins() { return (await readdir(join(data, 'vault'))).filter(name => name.endsWith('.bin')).sort(); },
    /** The disk as the next start finds it. */
    copy() { const dir = join(root, `start-${++copies}`); cpSync(data, dir, { recursive: true }); return dir; },
    /** Every write of account.json fails (a directory where the atomic rename lands), until restoreWrites(). */
    breakWrites() { if (existsSync(file)) renameSync(file, `${file}.aside`); mkdirSync(join(file, 'blocker'), { recursive: true }); },
    restoreWrites() { rmSync(file, { recursive: true, force: true }); if (existsSync(`${file}.aside`)) renameSync(`${file}.aside`, file); },
  };
}
/** The next start as src/main/index.ts runs it: open, the reconcile with the store's references, finishStartup. Then the account it
 *  reads, the account file, the vault index and the encrypted files agree on `expected` (null: no account). */
async function nextStart(dir: string, expected: string[] | null) {
  const vault = new Vault(join(dir, 'vault'), cryptor); await vault.initialize('epoch-2');
  const store = new GitHubAccountStore(join(dir, 'github', 'account.json'), vault, CLIENT, () => T0 + 3_600_000);
  await store.open(); await vault.reconcile(new Set(store.references())); await store.finishStartup();
  const want = expected ?? [];
  expect(refsOf(store.current())).toEqual(want);
  const index = JSON.parse(readFileSync(join(dir, 'vault', 'index.json'), 'utf8')) as { entries: Record<string, { state: string }> };
  expect(Object.keys(index.entries).sort()).toEqual([...want].sort());
  expect(Object.values(index.entries).every(entry => entry.state === 'committed')).toBe(true);
  expect((await readdir(join(dir, 'vault'))).filter(name => name.endsWith('.bin')).sort()).toEqual(want.map(ref => `${ref}.bin`).sort());
  for (const ref of want) expect(await vault.has(ref)).toBe(true);
}

describe('a clear that reached disk nowhere removes no file (U2-R7)', () => {
  test('a not-durable clear after a refresh whose commit failed on a full disk keeps the files: the next start signs in with the pair the file names', async () => {
    const h = await harness(); const a = await h.signIn();
    let restore: (() => void) | undefined;
    // The refresh's first commit: from here the vault index and the account file fail to write, while unlinks still land.
    h.spy.on('commit', count => { if (count === 3) { restore = failVaultDisk(h.vault); h.breakWrites(); } });
    const failure = await h.refresh(a).catch((error: unknown) => error);
    expect(failure).toMatchObject({ written: true });
    expect(await h.store.clear(live => live?.accessRef === a.accessRef)).toBe('not-durable');   // the service's clearIf (6.5, X-9)
    restore!(); h.restoreWrites();
    const named = h.named();
    expect(named).toHaveLength(2); expect(named.some(ref => refsOf(a).includes(ref))).toBe(false);
    expect(await h.bins()).toEqual(expect.arrayContaining(named.map(ref => `${ref}.bin`)));
    await nextStart(h.copy(), named);
  });

  test('a not-durable sign-out of a sign-in whose rollback write failed on a full disk keeps the files: the next start signs in again', async () => {
    const h = await harness(); await h.signIn();
    let restore: (() => void) | undefined;
    h.spy.on('commit', count => { if (count === 3) { restore = failVaultDisk(h.vault); h.breakWrites(); } });   // the sign-in's first commit
    const next = await h.store.replace(issued(), T0, 'sign-in', h.signInAdmit());
    expect(next).not.toBeNull();                                                 // the store follows the file (4.3 step 5)
    expect(await h.signOut()).toBe('not-durable');
    restore!(); h.restoreWrites();
    expect(h.named()).toEqual(refsOf(next));
    await nextStart(h.copy(), refsOf(next));
  });

  test('a not-durable sign-out of a committed account keeps its files: the next start signs in with the same pair', async () => {
    const h = await harness(); const a = await h.signIn();
    const restore = failVaultDisk(h.vault); h.breakWrites();
    expect(await h.signOut()).toBe('not-durable');
    restore(); h.restoreWrites();
    expect(await h.bins()).toEqual(refsOf(a).map(ref => `${ref}.bin`).sort());   // kept in the session, not only at the next start
    await nextStart(h.copy(), refsOf(a));
  });
});

describe('a clear that reached disk still removes its files', () => {
  test('every write lands: durable, and the files are gone before the next start', async () => {
    const h = await harness(); await h.signIn();
    expect(await h.signOut()).toBe('durable');
    expect(await h.bins()).toEqual([]);
    await nextStart(h.copy(), null);
  });

  test('the tombstone persist lands and the file write fails: durable, and the files are gone before the next start', async () => {
    const h = await harness(); await h.signIn();
    h.breakWrites();
    expect(await h.signOut()).toBe('durable');
    h.restoreWrites();
    expect(await h.bins()).toEqual([]);
    await nextStart(h.copy(), null);
  });

  test('the file write lands and the tombstone persist fails: durable, and the files are gone before the next start', async () => {
    const h = await harness(); await h.signIn();
    const restore = failVaultDisk(h.vault);
    expect(await h.signOut()).toBe('durable');
    restore();
    expect(await h.bins()).toEqual([]);
    await nextStart(h.copy(), null);
  });

  test('both fail once and the retry\'s file write lands: durable, and the files are gone before the next start', async () => {
    const h = await harness(); await h.signIn();
    const restore = failVaultDisk(h.vault); h.breakWrites();
    h.spy.on('tombstone', count => { if (count === 3) h.restoreWrites(); });   // the retry's first tombstone (the prologue made two)
    expect(await h.signOut()).toBe('durable');
    restore();
    expect(await h.bins()).toEqual([]);
    await nextStart(h.copy(), null);
  });

  test('both fail once and the retry\'s tombstone persist lands while the file write still fails: durable, and the files are gone before the next start', async () => {
    const h = await harness(); await h.signIn();
    const restore = failVaultDisk(h.vault); h.breakWrites();
    h.spy.on('tombstone', count => { if (count === 3) restore(); });   // the retry's first tombstone persists; account.json stays unwritable
    expect(await h.signOut()).toBe('durable');
    h.restoreWrites();
    expect(await h.bins()).toEqual([]);
    await nextStart(h.copy(), null);
  });
});
