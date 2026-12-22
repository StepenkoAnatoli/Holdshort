# Contract-probe hypotheses: `hide_from_proc` at 3779ba3

Pinned commit: 3779ba3eba03a771adcff6a1d7c30789eee36eed (checked with `git log -1`, read-only).
File: `tools/test_watchdog_crash.py` (all line numbers refer to it). The consumer is
`GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended` (lines 10210-10323), whose
sweeper runs `m.hide_from_proc(...)` and then `m.remove_left_hooks(site_dir)` (lines 10265-10267).

These are hypotheses, not findings. Nothing here was executed against the stand-in itself. I ran only small
language checks with the local interpreters (3.10.20, 3.12.3, 3.13.18, 3.14.6). Their results are quoted
where a record rests on them.

## What the sweeper actually runs (context for every record)

The code under test in the hidden rows is `remove_left_hooks` (lines 2041-2084), which lives in this test
file and not in `tools/host_*.py`. `tools/host_watchdog.py` and `tools/host_execution.py` contain no
hook-sweep code. The calls `remove_left_hooks` makes are:

- `os.listdir(site_dir)` with a `str` (stood in);
- `os.open(str, os.O_RDONLY)` (stood in);
- `fcntl.flock(fd, LOCK_EX | LOCK_NB)` (not stood in);
- `Path(str).unlink(missing_ok=True)` (`os.unlink`, not stood in);
- `close_all([fd])` (`os.close`).

It also runs `import fcntl` inside the function. That import goes through importlib's `posix` bindings, not the
stood-in `os` attributes. The sweep reads no pid and nothing under /proc, so both hidden rows pass for the
pinned sweep whatever the stand-in does to /proc. The rows exist to catch regressions of the sweep, and the
records below are judged against that purpose.

## Shared harness (used by several counterexamples)

Save as `hyp/harness.py` and run as `/usr/bin/python3 -I hyp/harness.py MODE PROBE.py`. It starts a disposable
owner (a sleeping child of the harness's own) and runs PROBE in a fresh sweeper-like interpreter. That
interpreter loads the module exactly as the test's sweeper does, with TMPDIR set to a scratch directory so that
the stand-in's links land there.

```python
import os, subprocess, sys, tempfile
BT = "/tmp/claude-0/-home-user-holdshort/b3bdeecf-38fa-5a12-b69c-9ad1133f790e/scratchpad/bt97"
REVIEW = os.environ.get("REVIEW", f"{BT}/review")          # point at a patched copy for the "regression" probes
SCRATCH = tempfile.mkdtemp(prefix="hfp-probe-", dir=f"{BT}/hyp")
mode, probe = sys.argv[1], open(sys.argv[2]).read()
prelude = ("import importlib.util, errno, json, os, sys, tempfile\n"
           "sys.path.insert(0, sys.argv[1])\n"
           "spec = importlib.util.spec_from_file_location('holdshort_hooks', sys.argv[2])\n"
           "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
           "MODE, OWNER = sys.argv[3], int(sys.argv[4])\n")
owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
try:
    done = subprocess.run([sys.executable, "-I", "-c", prelude + probe, f"{REVIEW}/tools",
                           f"{REVIEW}/tools/test_watchdog_crash.py", mode, str(owner.pid)],
                          capture_output=True, text=True, timeout=180, env={**os.environ, "TMPDIR": SCRATCH})
    print("exit", done.returncode); print(done.stdout); print(done.stderr[-3000:])
finally:
    owner.kill(); owner.wait()
```

Safety of the harness: in mode `"hidden"` the stand-in's preflight sends no signal to any real pid. Its traced
`kill`/`pidfd_open` cases use 2**31-1. In mode `"hidden, outside the PID view"` the preflight itself calls
`os.kill(..., 0)` and `os.pidfd_open(...)` through the stand-in for the owner's pid. A correct stand-in turns
those into 2**31-1. A broken one would send signal 0 (nothing delivered) to the harness's sleeper or to the
probe itself. That is the test's own behaviour, and the executor should decide whether to run that mode. Prefer
`"hidden"` where a record allows it.

---

## H1: the hidden rows have no positive control, so a sweep that stops sweeping under the condition passes (ordinary)

- **file:line**:
  - consumer rows, lines 10289-10311, in particular 10308:
    `sweep(how, prefix) == ([dead_claim] if how == rows[0][0] else [], {})`;
  - the sweep, lines 2041-2084;
  - the test's docstring, lines 10232-10236: "Once the owner has ended ... a sweep removes them all".
- **Claim**: the hidden rows, and the PID-namespace row, show that the sweep decides correctly when it cannot see
  the owner.
- **Preconditions**: the dead claim's file is removed by the first row ("as it is"). After that, no row other
  than "as it is" has anything the sweep must remove, and nothing records that the sweep reached the owner's lock
  (opened it and had the flock refused). The expectation `([], {})` is the same for three different sweeps:
  - one that saw the held lock and left it;
  - one that never looked;
  - one that gave up because /proc was unreadable.
- **Counterexample**:
  1. Copy the checkout (`cp -r review /tmp/.../hyp/h1-tree`).
  2. In the copy's `remove_left_hooks`, insert after `import fcntl`:
     ```python
     try:
         os.stat("/proc/self")          # a sweep that will not sweep blind
     except OSError:
         return [], {}
     ```
  3. Run `cd h1-tree && /usr/bin/python3 tools/test_watchdog_crash.py GroupIdReuse.test_a_recording_hook_is_removed_only_once_its_owner_has_ended`.
     Expected on the pinned test: OK, every row passing.

  This sweep never removes a dead hook when /proc is refused, which is the defect class of GPT's seventy-fourth
  review, F1 (dead claims never removed). Variant for the PID-namespace row: return early when
  `/proc/self/status`'s `NSpid:` line has more than one number. The "in a PID namespace of its own" row still
  passes, because it too expects `[]`.

  Second variant (vacuity): leave the sweep as it is, and in the probe make `os.open` raise `FileNotFoundError`
  for paths under `site_dir` after `hide_from_proc` (a stand-in that over-hides). `remove_left_hooks` reads
  ENOENT as "removed meanwhile" (line 2056) and the row still passes.
- **Correct behaviour**: each hidden row, and the namespace row, should include a dead hook of its own (an
  unlocked `zzzz_holdshort_record_<token>.lock` with its .pth and hook, or a dead claim's .part). The sweep must
  remove that hook while it leaves the owner's files.
- **Where to inject**: the copy's `remove_left_hooks` (lines 2048-2049), or a wrapper of `os.open` in the
  sweeper string (line 10265) for the second variant.
- **External facts**: none (Python semantics only).
- **Safe to run**: yes. It runs the test's own disposable owner and sweeper and signals only the test's own child
  (end_child).
- **ordinary**

## H2: `open(fd).name` is the stand-in's `TapFile`, not the int (ordinary, new since e195b9a)

- **file:line**: 2583-2586 (`tap = given["file"] = TapFile(given["file"])`) and 2605-2606
  (`real(**given)`); `TapFile`, 2554-2571.
- **Claim** (docstring, 2117-2131): the stand-in converts each argument once, "where and as the real call
  converts it", and otherwise leaves the call as it is. "Open() converts its arguments itself: a descriptor is
  read where FileIO converts it". The stand-in should be transparent for descriptors it does not hide.
- **Preconditions**: any `open()`, `io.open()` or `os.fdopen()` of an int descriptor, and so also
  `tempfile.TemporaryFile()` and `subprocess.Popen`'s pipe objects (both call `io.open(fd, ...)`). FileIO stores
  the object it was given as `self.name`. Checked on 3.10 and 3.13: `io.open(IndexObj(fd)).name` is that object,
  and `repr()` shows it.
- **Counterexample**: PROBE for the harness, mode `hidden`:
  ```python
  fd = os.open("/dev/null", os.O_RDONLY)
  before = type(open(fd, closefd=False).name).__name__
  m.hide_from_proc(MODE, OWNER)
  f = open(fd, closefd=False)
  after = type(f.name).__name__
  tmp = type(tempfile.TemporaryFile().name).__name__
  try:
      json.dumps({"name": f.name}); js = "ok"
  except TypeError as e:
      js = repr(e)
  print(json.dumps([before, after, tmp, js, repr(f)[:80]]))
  ```
  Predicted output: `["int", "TapFile", "TapFile", "TypeError(...not JSON serializable)", "<_io.TextIOWrapper name=<...TapFile object...>"]`.
- **Correct behaviour**: `f.name` is the int (or the object) the caller gave, as without the stand-in: `int`,
  `int`, `int`, `ok`. Code under test that logs, serialises or type-checks a file's `name` (for example a sweep
  that puts `f.name` in its JSON report, which the sweeper prints) crashes or branches otherwise in the hidden
  rows only. The preflight's `outcome()` (line 2873) compares the file reached, not `.name`, so it cannot see
  this.
- **Where to inject**: the probe above, or as a preflight case beside `opened_stat` (line 2719).
- **External facts**: CPython's `_io.FileIO.__init__` sets `name` to the object passed (verified locally on
  3.10.20 and 3.13.18).
- **Safe to run**: yes, in `"hidden"` mode.
- **ordinary**

## H3: `absolute()` adds a purely lexical name, so a name that passes a link and then ".." is refused although the kernel reaches an ordinary file (ordinary)

- **file:line**: 2338: `return passed | {"/" + os.path.normpath(name).lstrip("/")}, end`. Reached by every
  os stand-in (2531) and by the open() opener (2595).
- **Claim** (2140-2146): "A name is walked as the kernel walks it ... and it is hidden if any directory or link
  it passes through is". Also 3A's "changes no more than the real condition does".
- **Preconditions**: a name `D/l/` + `"../" * (k+1)` + `"proc/self"`, where:
  - `D` has k components;
  - `l` is a link to a directory k+1 levels below `D`;
  - `D/proc/self` is an ordinary file.

  `os.path.normpath` cancels `l` lexically and yields `/proc/self`, which `hidden()` refuses. The kernel follows
  `l` first and lands on `D/proc/self`. Checked: `normpath("/tmp/claude-0/x/hfp/l/../../../../../proc/self")`
  is `/proc/self`. The walk itself (`walked`) is right here. Only the added lexical name is wrong.
- **Counterexample**: PROBE, mode `hidden` (and, with `proc/{OWNER}`, the outside mode):
  ```python
  D = tempfile.mkdtemp()
  k = len([p for p in D.split("/") if p])
  T = os.path.join(D, *["x"] * (k + 1)); os.makedirs(T)
  os.makedirs(os.path.join(D, "proc")); open(os.path.join(D, "proc", "self"), "w").close()
  os.symlink(T, os.path.join(D, "l"))
  name = f"{D}/l/" + "../" * (k + 1) + "proc/self"
  before = os.stat(name).st_ino == os.stat(f"{D}/proc/self").st_ino      # the kernel: D/proc/self
  m.hide_from_proc(MODE, OWNER)
  try:
      os.stat(name); after = "found"
  except OSError as e:
      after = repr(e)
  try:
      open(name).close(); opened = "found"
  except OSError as e:
      opened = repr(e)
  print(json.dumps([before, after, opened]))
  ```
  Predicted: `[true, "PermissionError(13, 'a stand-in: /proc refused')...", "PermissionError(...)"]`.
- **Correct behaviour**: `found` and `found`. The name never enters /proc.
- **Where to inject**: the probe, or as a preflight read "outside /proc, not refused" beside line 2771.
- **External facts**: Linux path resolution follows a symlink before applying a following ".." (path_resolution(7)).
- **Safe to run**: yes.
- **ordinary**

## H4: a hidden answer names the stand-in's hidden prefix, not the name the caller gave, and carries the stand-in's own text (ordinary)

- **file:line**:
  - `hidden_by`, 2491-2494;
  - its callers 2533/2542 (`name = min(n for n in reached if hidden(n))`), 2596-2598 and 2609;
  - the preflight's comparison for hidden names keeps only `got[:3]` (type and errno), line 3005.
- **Claim** (2133-2136): for a hidden name "the stand-in answers then, ENOENT, or EACCES", with the error as the
  real condition gives it. 3A: "answers as the real condition does, with the same error".
- **Preconditions**: any read of a hidden name. `e.filename` is the lexicographically smallest hidden name
  reached:
  - `"/proc"` for every read in the "hidden" row;
  - `"/proc/<owner>"` outside the PID view, even for `/proc/<owner>/stat`.

  `e.strerror` is `"a stand-in: ..."`. Under the real condition the kernel's error names the path given, with
  the libc text. For example, in `unshare -rpf --mount-proc`, `os.stat("/proc/<absent>/stat")` gives
  `filename="/proc/<absent>/stat"` and `strerror="No such file or directory"`.
- **Counterexample**: PROBE, mode `hidden`:
  ```python
  m.hide_from_proc(MODE, OWNER)
  out = []
  for p in ("/proc/self/stat", f"/proc/{os.getpid()}/status"):
      try:
          os.stat(p)
      except OSError as e:
          out.append([p, e.filename, e.strerror, str(e)])
  print(json.dumps(out))
  ```
  Predicted: `e.filename == "/proc"` for both. With the outside mode and `f"/proc/{OWNER}/stat"`: `e.filename`
  is `"/proc/<OWNER>"`.

  Real comparison where unshare works: run
  `unshare -rpf --mount-proc /usr/bin/python3 -I -c 'import os\ntry: os.stat("/proc/4000000/stat")\nexcept OSError as e: print(e.filename, e.strerror)'`.
- **Correct behaviour**: `e.filename` is the path as given (or the object given, as the real call names it), and
  `strerror` is the kernel's. Code under test that tells "the file I asked for is gone" from "a directory on the
  way is gone" by comparing `e.filename` with its path takes another branch in the hidden rows only.
- **Where to inject**: the probe, and the preflight comparison at 3005 (it drops `str(e)`).
- **External facts**: CPython raises OSError with `filename` set to the path argument (seen locally:
  `os.stat("/nonexistent/x")` gives `filename="/nonexistent/x"`).
- **Safe to run**: yes.
- **ordinary** (a str path), low impact.

## H5: a TMPDIR whose file system allows names shorter than 200 bytes (eCryptfs: about 143) makes both hidden rows fail, not skip (ordinary arguments, environment)

- **file:line**:
  - 2257-2260: parts of up to 200 `"d"`s;
  - 2224/2264: `past_name = "e" * 200`;
  - 2272-2273: `SystemExit("the preflight's links could not be made ...")`;
  - consumer 10283 (TMPDIR is the test's own `self.dir`, under the runner's TMPDIR).
- **Claim** (2163-2167): the fixture is made so that it does not fail for a file system's own limits. The XFS
  link-target limit was fixed for this reason ("the break test of e195b9a, H1: the links could not be made
  there, and both hidden rows failed").
- **Preconditions**: the runner's TMPDIR is on a file system whose name limit is below 200 bytes, such as an
  eCryptfs-encrypted home with filename encryption (an Ubuntu "encrypted home" with TMPDIR under it).
  `os.mkdir` of a 200-byte name raises ENAMETOOLONG, `hide_from_proc` exits non-zero, and `sweep()` fails the row
  on `returncode != 0`.
- **Counterexample**:
  - Real: mount eCryptfs (or any FUSE file system with a low name limit) at a scratch directory, set TMPDIR there,
    and run the consumer test. Predicted: both hidden rows fail, with "the preflight's links could not be made".
  - Simulated (branch only): PROBE, mode `hidden`:
    ```python
    real_mkdir = os.mkdir
    def mkdir(path, *a, **k):
        if len(os.path.basename(os.fsencode(path))) > 143:  # eCryptfs's limit with filename encryption
            raise OSError(errno.ENAMETOOLONG, "File name too long", path)
        return real_mkdir(path, *a, **k)
    os.mkdir = mkdir
    m.hide_from_proc(MODE, OWNER)
    print("made")
    ```
    Predicted: exit 1, with stderr `hide_from_proc('hidden'): the preflight's links could not be made ...`.
- **Correct behaviour**: size the parts by `os.pathconf(links, "PC_NAME_MAX")` (eCryptfs reports its reduced
  limit in statfs, which is an external fact to confirm), so that the fixture fits the file system, as the XFS
  fix did. Otherwise, say it as a skip with its cause, not as a failure of the code under test.
- **Where to inject**: `os.mkdir` in the sweeper process before `hide_from_proc`, or TMPDIR on such a mount.
- **External facts**: eCryptfs with filename encryption limits plaintext names to about 143 bytes, and its
  statfs `f_namelen` reports that. Confirm both with Fetchproof.
- **Safe to run**: the simulated version, yes. The real mount needs root and the ecryptfs module.
- **ordinary** (plain str names, an ordinary file-system setup)

## H6: the production sweep's own lock assumptions fail on shared and network file systems, which no row can show (exotic environment, production code)

- **file:line**:
  - `remove_left_hooks` 2041-2047 ("one whose lock is held is left, wherever its owner runs"), 2055
    (`os.open(..., os.O_RDONLY)`), 2063 (`fcntl.flock(fd, LOCK_EX | LOCK_NB)`);
  - `claim_hook` 2019-2021 (opens O_WRONLY).
- **Claim**: a held lock is never taken by a sweep, "wherever its owner runs". The hidden and namespace rows are
  meant to show that for a sweeper that cannot see the owner.
- **Preconditions**:
  - (a) site-packages on NFS. Linux emulates `flock()` there as a whole-file fcntl lock, so an exclusive flock
    needs a descriptor open for writing. The sweep's O_RDONLY descriptor gets EBADF, every dead hook lands in
    `failed`, and none is ever removed.
  - (b) site-packages shared between two kernels (a VM or container share over 9p or virtiofs without lock
    forwarding, or NFS mounted `local_lock=flock`/`nolock`). The sweeper's flock succeeds while the owner holds
    its own lock on another kernel, and the live hook is removed.

  Every row of the test runs on one kernel and on `self.dir` (usually tmpfs or ext4), so the stand-in rows and
  the namespace row cannot show either case.
- **Counterexample**:
  - (a) on an NFS mount: `fd = os.open(f, os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)`,
    predicted `OSError(EBADF)`. The consumer test run with TMPDIR on NFS: the "as it is" row fails with
    `failed == {dead_claim: "OSError(9, ...)"}`.
  - (b) two hosts sharing a `local_lock=flock` NFS export: run the owner code (lines 10253-10264) on one host
    and `remove_left_hooks` on the other. Predicted: the owner's files are removed.
- **Correct behaviour**:
  - (a) the sweep opens the lock O_RDWR (or the docstring states that NFS is not supported);
  - (b) the "wherever its owner runs" claim is limited to one kernel and file systems with coherent flock.
- **Where to inject**: TMPDIR or `site_dir` on such a mount.
- **External facts** (confirm with Fetchproof):
  - flock(2) NOTES: since Linux 2.6.12 NFS emulates flock with fcntl byte-range locks, "in order to place an
    exclusive lock, the file must be opened for writing";
  - nfs(5) `local_lock`;
  - 9p and virtiofs lock-forwarding behaviour.
- **Safe to run**: yes where an NFS export is available. It is not available in this container, so it is likely
  UNVERIFIED.
- **exotic** (environment). The arguments are ordinary.

## H7: the preflight never exercises the descriptor branches that answer "hidden", so a change that drops one passes it (ordinary ints; low impact)

- **file:line**:
  - `absolute()` 2323-2326 (`if name is None: return {f"/proc/{owner}"}, ""`);
  - `TapFile.__index__` 2565-2567;
  - the "hidden" row's descriptor checks 2799-2807, which exercise only `os.stat(proc_dir)`,
    `os.stat("self", dir_fd=...)` and `os.stat(Index(proc_dir))`, never `os.listdir(fd)`, `os.scandir(fd)` or
    `open(fd)` of a /proc descriptor;
  - the past-PATH_MAX reads 2749-2751 use only the dir_fd form.
- **Claim** (2105-2111): "A descriptor whose name is past PATH_MAX ... is answered as the hidden entry is ... Each
  kind of read is shown answered so before the sweep".
- **Preconditions**: a patched copy whose `TapFile.__index__` no longer sets `self.hidden`, or whose int branch
  in `absolute()` reads a `None` name as `""`.
- **Counterexample**:
  1. Make a copy as in H1 and apply each patch (for example, replace line 2566 with `pass`).
  2. Run the harness with `REVIEW=<copy>` and PROBE `m.hide_from_proc(MODE, OWNER); print("passed")`, in both
     modes. Predicted: exit 0 ("passed").
  3. Show that the behaviour changed: in the same PROBE, before `hide_from_proc`, open a descriptor of the
     preflight's past-PATH_MAX directory with the real `os.open`, and after it call `os.listdir(fd)` and
     `open(fd_of_a_file_there)`. The pinned code refuses; the copy reads.

  In the "hidden" row with the pinned code, `os.listdir(proc_fd)` for a descriptor of /proc that the real
  os.open opened before the stand-in is refused, but no preflight read shows it.
- **Correct behaviour**: the preflight includes the descriptor-as-path form for each descriptor rule it states:
  - `os.listdir(fd)`, `os.scandir(fd)`, `os.stat(fd)` and `open(fd)` of the past-PATH_MAX directory or file;
  - in the "hidden" row, the same four of `proc_dir`.
- **Where to inject**: patched copy, lines 2325-2326 and 2566.
- **External facts**: none.
- **Safe to run**: yes, in `"hidden"` mode.
- **ordinary**, low impact. Under the real condition a deep descriptor outside /proc stays visible, so the
  dropped branch is an over-hide. The defect is the claim of coverage.

## H8: outside the PID view, "the sweeper's own /proc reads as it is" is shown for only a few entries (ordinary, low)

- **file:line**: 3077-3097. These lines show only four things:
  - a stat of the own pid by descriptor;
  - the listings containing the own pid;
  - the listings not containing the owner;
  - `/proc/self/status`.
- **Claim** (2092-2093): "while the sweeper's own /proc, /proc/self included, reads as it is". Also
  2114-2115: files that name other processes "read as it is".
- **Preconditions**: a stand-in changed to hide more than the owner's entries passes the preflight. Examples:
  - `hidden()` without the `/` boundary (`name.startswith(f"/proc/{owner}")`, which hides `/proc/<owner>N...`);
  - a change that hides `/proc/locks`, `/proc/self/fd` or `/proc/self/mountinfo`.
- **Counterexample**: a patched copy whose `hidden()` (2340-2343) also returns True for
  `name.startswith("/proc/self/fd") or name == "/proc/locks"`. Harness, mode `"hidden, outside the PID view"`,
  PROBE `m.hide_from_proc(MODE, OWNER); print(os.listdir("/proc/self/fd"))`. Predicted: the preflight passes
  (exit 0 up to the listing), and then the listing is refused (the stand-in's own `described()` uses the real
  readlink, so the preflight does not notice).
- **Correct behaviour**: the preflight also reads, and requires readable:
  - `/proc/locks`;
  - `/proc/self/fd`;
  - a non-pid file such as `/proc/meminfo`;
  - a pid sharing the owner's leading digits where one exists.
- **Where to inject**: patched copy of `hidden()`.
- **External facts**: none.
- **Safe to run**: the outside mode calls kill(…, 0) and pidfd_open through the stand-in (see the harness note).
- **ordinary**, low.

## H9: the preflight asserts file-system and kernel errnos as universal (exotic environment)

- **file:line**:
  - 2772-2776: `os.stat(join(links, "n"*300))` must give ENAMETOOLONG, otherwise the outer `except OSError`
    exits with "a read outside /proc was refused";
  - 2306: the walk's PATH_MAX rule needs `lstat` of a path of 4096 or more bytes to give ENAMETOOLONG;
  - 2280: `described()` needs readlink of a /proc/self/fd link past PATH_MAX to give ENAMETOOLONG.
- **Claim**: 2157-2158, "one part past NAME_MAX ... the kernel refuses with its own ENAMETOOLONG"; 2154-2156.
- **Preconditions**:
  - TMPDIR on FUSE (whose kernel limit is FUSE_NAME_MAX, 1024; the daemon answers a 300-byte name with ENOENT
    or EPERM, as with sshfs);
  - or a sandbox kernel (gVisor) whose `/proc/self/fd` readlink or `lstat` answers a too-long name otherwise.

  Either way the preflight exits non-zero and both hidden rows fail.
- **Counterexample**: run the consumer test with TMPDIR on an sshfs or other FUSE mount. Predicted: "a read
  outside /proc was refused: FileNotFoundError(...)". In gVisor (`runsc`), run the harness in mode `hidden`.
- **Correct behaviour**: a row whose prerequisite the environment lacks says so and skips, as
  `fd_links_problem()` does, or the probe accepts the file system's own answer for one part past its limit.
- **Where to inject**: TMPDIR on such a mount, or the runtime.
- **External facts** (Fetchproof): FUSE `FUSE_NAME_MAX`, gVisor `d_path` and `readlink` limits.
- **Safe to run**: yes where such a mount or runtime is available. Likely UNVERIFIED here.
- **exotic**

## H10: DirEntry methods bypass the stand-in (exotic)

- **file:line**: `standing_in` 2549-2550 (the listing filter); `Listing` 2345-2365.
- **Claim** (2111-2113): it covers "the calls named here".
- **Preconditions**: `os.scandir` of an ordinary directory yields an entry that is a link into /proc. The entry's
  `is_dir()`, `is_file()` and `stat()` are native and follow the link without the stand-in. Two cases:
  - "hidden" row: `/dev` contains `fd`, which links to `/proc/self/fd`. `is_dir()` is True, but under the real
    condition (all /proc refused) it is False.
  - Outside the PID view: the preflight's own `links` directory contains `entry`, which links to `/proc/<owner>`.
    `entry.stat()` finds the owner.
- **Counterexample**: PROBE, mode `hidden`:
  `m.hide_from_proc(MODE, OWNER); print([e.is_dir() for e in os.scandir("/dev") if e.name == "fd"], os.path.isdir("/dev/fd"))`.
  Predicted: `[True] False`, two answers for the same name.
- **Correct behaviour**: the same answer by either route, or a docstring that names DirEntry's methods among the
  native calls it does not cover.
- **Where to inject**: the probe.
- **External facts**: `os.DirEntry.is_dir()` follows symlinks by default and uses fstatat internally (CPython
  docs).
- **Safe to run**: yes.
- **exotic** (arguably within "a native call", line 2113).

## H11: a name through an absent or non-directory part is walked "as written" into /proc and answered with the stand-in's errno (ordinary, low)

- **file:line**: 2304-2308 (`except OSError ... link, target = False, ""` and walked on) with 2295-2297 (`..`).
- **Claim** (2140-2141): walked "as the kernel walks it".
- **Preconditions**: in the "hidden" row, `os.stat("/nonexistent/../proc/self")` or
  `os.stat("/etc/hostname/../../proc/self")`. The kernel fails at the absent or non-directory part (ENOENT or
  ENOTDIR). The stand-in reaches `/proc` and answers EACCES.
- **Counterexample**: PROBE, mode `hidden`:
  ```python
  m.hide_from_proc(MODE, OWNER)
  for p in ("/nonexistent-h11/../proc/self", "/etc/hostname/../../proc/self"):
      try: os.stat(p)
      except OSError as e: print(p, e.errno)
  ```
  Predicted: 13 and 13, where the kernel gives 2 and 20.
- **Correct behaviour**: the walk stops where the kernel would. An absent part gives ENOENT, and a non-directory
  followed by more parts gives ENOTDIR, both from the real call.
- **Where to inject**: the probe.
- **External facts**: path_resolution(7).
- **Safe to run**: yes.
- **ordinary**, low (a sweep that tells ENOENT from EACCES would branch otherwise).

## H12: the owner's other threads are reachable at /proc/<tid> (exotic)

- **file:line**: `hidden()` 2340-2343; `names` 2190.
- **Claim** (2091-2092): "the owner alone is absent: its /proc entries answer ENOENT".
- **Preconditions**: the owner has a second thread. `/proc/<tid>` (not listed, but readable by name) is a full
  view of the owner's process (Tgid = owner). The pinned owner (lines 10253-10264) is single-threaded, so this
  has no effect on the current rows.
- **Counterexample**: outside mode, with the owner started as
  `python -c "import threading,time,os; t=threading.Thread(target=time.sleep,args=(300,)); t.start(); print(t.native_id, flush=True); time.sleep(300)"`.
  Then `os.stat(f"/proc/{tid}/status")` succeeds and its `Tgid:` is the owner.
- **Correct behaviour**: every tid in the owner's thread group is hidden.
- **Where to inject**: the harness's owner.
- **External facts**: proc(5), /proc/[tid] reachable by name.
- **Safe to run**: outside mode (see the harness note).
- **exotic**

## H13: the `else: SystemExit` path in `standing_in` runs after the real call has already acted (exotic)

- **file:line**: 2520-2525: `real(**{...tap.passed})`; `except Taken: pass`;
  `else: raise SystemExit("went past its last argument")`.
- **Claim** (2127): "The last argument's tap stops the call before it does anything else".
- **Preconditions**: a runtime whose converter does not ask the last tap's hook (none on 3.10-3.14, where the
  preflight would show it first). The real call then performs its system call, and its result is discarded. An
  `os.open` fd is leaked, and an `O_CREAT` file is made, before the exit.
- **Counterexample**: patched copy whose `TapTruth` lacks `__bool__` but keeps `__index__ = Tap.take` (simulating
  a converter that accepts the object without asking), then `os.stat(path)`. Predicted: the real stat runs, then
  SystemExit. For `os.open(path, os.O_CREAT | os.O_WRONLY, dir_fd=None)` with a last tap that is not asked, the
  file is created.
- **Correct behaviour**: the else path closes or undoes what the real call returned, or the preflight refuses the
  runtime before installing the stand-in.
- **Where to inject**: patched copy, `TapTruth` (2431).
- **External facts**: Argument Clinic conversion order per version.
- **Safe to run**: yes.
- **exotic**

## H14: Python 3.15 unknowns (exotic, unverified)

- **file:line**:
  - 2210-2216: `os.stat(False)` is caught only for `OSError`; if a later release refuses a bool descriptor
    with TypeError, `hide_from_proc` raises before installing anything;
  - 2367-2377: `eval` of `__text_signature__`; a default that is not a Python expression would be a
    SyntaxError.
- **Claim**: works on the interpreters the gate runs.
- **Preconditions**: a 3.15 build (not available here; 3.10-3.14 all show the same signatures, and bool-fd is
  only a RuntimeWarning on 3.13/3.14).
- **Counterexample**: `python3.15 -I hyp/harness.py hidden <(echo 'm.hide_from_proc(MODE, OWNER); print(1)')`.
- **Correct behaviour**: prints 1.
- **Where to inject**: the interpreter.
- **External facts**: the 3.15 changelog for posixmodule bool fds and text signatures.
- **Safe to run**: yes.
- **exotic**, UNVERIFIED.

## H15: two of the traced preflight cases compare separate reads of shared directories (exotic flake)

- **file:line**: 2979-2980. They compare `os.listdir`/`os.scandir` of `dirname(sys.executable)` and of `/` between
  the real call and the stand-in, read at different times. 2996-2998 exits when the two names give the same
  answer.
- **Claim**: the comparison shows the stand-in answers as the real call.
- **Preconditions**: either directory changes between the reads (another job installing into the interpreter's
  bin directory, a top-level entry created in /), or the interpreter lives in `/`. Either way the sweeper exits
  with "traced call N asked ... where the real call ...", or with "could not be told", and the hidden rows fail
  spuriously.
- **Counterexample**: a background loop `while :; do touch $BIN/x; rm -f $BIN/x; done` on a writable venv bin
  directory used as `sys.executable`'s real directory, while running the consumer test. Predicted: an
  intermittent SystemExit.
- **Correct behaviour**: compare listings of a directory the preflight owns (its `links`).
- **Where to inject**: environment.
- **External facts**: none.
- **Safe to run**: yes, with a private venv.
- **exotic**

---

## Claims examined and cleared

The page lists each claim with its line and one line on why it holds. "Stated" means the limit is in the
docstring, so it is cleared as a declared limit.

### Docstring claims

- **2089-2090**: "hidden" refuses every read of /proc. Every /proc path's walk passes `/proc` itself (2299-2300),
  and `hidden()` returns `refused` for it (2343). The preflight shows `/proc` refused by listdir, scandir and
  os.open (2733-2735), so no change can let a child through without failing there.
- **2091-2092**: outside the PID view, every path under the owner passes `/proc/<owner>`, which the preflight
  shows hidden (2724-2731, 2737-2747), and the listing filter is shown by name and by descriptor (3089-3096).
- **2092**: kill and pidfd_open of the owner give ESRCH. Passing `no_pid` (2^31-1) gets ESRCH from the kernel
  for kill (`find_vpid` fails before `valid_signal` is checked, as it does for an invisible pid). pidfd_open
  checks its flags first (EINVAL), as it does for a real pid. Shown at 3025-3052.
- **2201**: `no_pid` is past `PID_MAX_LIMIT` (2^22). `no_fd` is past any open descriptor, since `nr_open` is
  capped at 2^31-64 on 64-bit.
- **2202**: `no_name` `/proc/2147483647/none` always gives ENOENT, including with O_CREAT (missing parent).
- **2095**: `os.access` answers False. 2537-2541 returns the real call's answer for `no_name`, which is False.
- **2096-2099**: membership in `os.supports_*`. 2645-2648 adds the stand-ins and checks `capable()` is
  unchanged; shutil's `_use_fd_functions`, computed at import, stays True.
- **2100-2105**: descriptor and dir_fd handling. `absolute()` 2323-2334 reads the descriptor's name with the real
  readlink, and treats `AT_FDCWD` (-100 on every Linux architecture) as the working directory. An `__index__`
  object is converted by the real converter through `TapIndex`.
- **2111-2113, stated**: copies bound elsewhere before the stand-in. A scan of loaded modules found:
  - `tokenize`/`bz2` `_builtin_open` (all versions);
  - `glob._StringGlobber.scandir/lstat`, also reached by `pathlib.Path.glob`, on 3.13 only;
  - the 3.10 pathlib `_NormalAccessor`, which is covered.

  On 3.10, 3.12 and 3.14 no other copies bound before the stand-in were found. `_io.open` and `io.open_code` fall
  under "elsewhere" and "a native call".
- **2114-2116, stated**: `/proc/locks`, `getpgid` and `getsid` still find the owner. The PID-namespace row covers
  the real case, and CI's Linux job lifts the AppArmor userns restriction and sets `HOLDSHORT_REQUIRE_PIDNS=1`
  (`.github/workflows/regression-gate.yml` 306-325).
- **2117-2131**: each os argument is converted once, in the real call's order. Taps are passed to the real call,
  so the real converter asks each hook itself, in the clinic's declared order, which `__text_signature__`
  reflects (identical on 3.10, 3.11, 3.12, 3.13 and 3.14). `path_tap`'s branch order matches path_converter:
  - str or bytes;
  - a buffer (3.10);
  - an `__index__` object where `allow_fd`;
  - `__fspath__`.
- **2127, "Taken" fires before any system call**: every argument's hook runs inside clinic conversion. A `Given`
  last argument is always one the real converter refuses (TypeError), because `path_tap`, `number_tap` and
  `dir_fd_tap` accept exactly what the converters accept (3.10 dropped `__int__`). No audit event fires during
  conversion.
- **2128-2129**: arguments refused as given are passed through. `bind` comes from the real text signature, so
  TypeError arises from the same cases, and the real call then refuses them before converting.
- **2132**: `os.kill`/`pidfd_open` convert the pid first, then `passed_on` (2379-2387) puts the int in place by
  position or keyword. kill's positional-only signature is kept.
- **2137-2139, stated**: pid ≤ 0 is left to the real call (the process-group limit is declared).
- **2141-2153**: link walking is per part, with real lstat and readlink, as follows:
  - a relative target joins the link's directory;
  - an absolute target restarts at `/`;
  - a trailing `/` follows the last part;
  - `O_NOFOLLOW`, `O_CREAT|O_EXCL`, lstat, readlink and a false `follow_symlinks` do not;
  - the 40-hop limit matches MAXSYMLINKS, and the kernel's own ELOOP is then returned by the real call.

  The H3 lexical addition and the H11 "as written" walk are separate records.
- **2154-2158**: the PATH_MAX rule uses `len(os.fsencode(there)) >= 4096`, which matches PATH_MAX including the
  NUL. A single part past NAME_MAX is left to the kernel (H9 covers file systems that answer otherwise).
- **2163-2167**: the 4094-byte directory is counted in bytes. A simulation of every base length from 1 to 4093
  reaches exactly 4094 with parts of 1 to 200 bytes; only a 4093-byte base fails, which is unreachable. No link
  targets it (XFS's 1024-byte symlink limit).
- **2173-2176**: the preflight's directories are opened with the real `os.open` and O_PATH, and a refusal exits
  with its cause (2659-2665).
- **2176-2183**: hooks are asked once (2817-2835) and traced in order (2837-3008). `opening()` lets `_io.open`
  convert buffering and closefd before `PyOS_FSPath(file)`, so a `__fspath__` file reaches FileIO as a str,
  and FileIO's opener receives that str or the TapFile. `as_own` never sees a PathLike.

### Mechanics

- **2228-2252, fixture cleanup**:
  - each step is tried on its own;
  - `deep[-1]` is appended before its `mkdir`, so a failed mkdir leaves a name whose open fails and whose rmdir
    is skipped;
  - links are removed by `os.unlink` or `os.rmdir`, which are not stood in;
  - atexit runs on `SystemExit`;
  - a killed sweeper leaves the tree in `self.dir`, and the tearDown's `shutil.rmtree` (fd-based on Linux) removes
    it even past PATH_MAX (6474-6477).
- **2534-2542, no fd leaked on the hidden path**: the real call is given `no_name` or `no_fd`, which always fails,
  so it never opens anything.
- **2554-2567 and 2605-2610, TapFile**:
  - a hidden descriptor gets `no_fd`, so FileIO's fstat raises EBADF and the caller's fd is not closed (FileIO
    closes only an fd it opened);
  - OverflowError and other `__index__` errors are cleared by FileIO, which falls back to `__fspath__`, as real
    FileIO does for the original object.
- **2573-2611, opener and TapFile bypass via `io.open`**: none. Every number-like file is wrapped (PyNumber_Check
  rule with floats excluded; floats are refused by FileIO before the opener). Every name reaches the stand-in's
  opener, or the caller's opener, which uses the stood-in `os.open`. Bypasses through FileIO, `_io.open`,
  `io.open_code` and bound copies are stated.
- **2588-2603, opener flags**: FileIO's mode flags drive `follow` exactly as the kernel does: `"x"` is
  O_CREAT|O_EXCL; `"w"` and `"a"` follow. `0o666` matches FileIO's own mode. FileIO's error filename is restored
  (2601-2603).
- **2613-2626, `gone()`**:
  - bool and IntEnum pids pass unchanged when not the owner;
  - floats and keywords reach the real call to be refused;
  - for an int subclass, `operator.index` returns the value the real `PyLong_AsLong` uses.
- **Python 3.10-3.14 behaviour**: signatures, `buffers` detection, `bool_fd` detection and `pathlib` routes are
  checked:
  - 3.10's accessor is patched;
  - 3.11-3.14 call `io.open` and `os.*` as module globals;
  - 3.14 `Path.info` uses `os.stat` as a global.

  `os.path.exists`, `isdir` and `islink` are genericpath functions on 3.13 and 3.14, with no C fast path on Linux.
- **10299-10306, preconditions asked in the runner rather than in the sweeper**: the sweeper is the runner's
  child, in the same PID and mount namespace, so `own_pid_view()` and `fd_links_problem()` are asked of the
  same /proc.
- **The owner's pid is the lock holder**: `Popen([sys.executable, ...])` runs the interpreter binary directly
  (`sys.executable` is the running binary), and the owner opens the lock itself, with no children.
- **Failure paths**: every `SystemExit` path in the preflight exits non-zero, so the row fails through
  `assertEqual(returncode, 0)` (10286). None is a silent pass. The fd-leaking `else` path at 2525 is the only
  exception noted (H13).
