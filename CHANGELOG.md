# Changelog

## Unreleased

- **The pre-commit hook no longer touches the user's checkout; merges keep both parents.** The hook isolated the staged tree with `git stash push --include-untracked --keep-index`, whose reset deleted MERGE_HEAD, MERGE_MSG and MERGE_MODE (and CHERRY_PICK_HEAD or REVERT_HEAD) whenever an untracked file or an unstaged change was present. The merge commit then died on the missing MERGE_HEAD (reported from #187), and committing again recorded one parent; a cherry-pick, revert or rebase-stop commit lost its message, and a picked commit its author. The state was deleted even when the gate refused the commit. The hook now runs `git write-tree` on a copy of the index git is committing (GIT_INDEX_FILE), checks that tree out in full in a temporary linked worktree, and runs the gate there with HOME set to that checkout, so `~/.gitconfig` is not read there; the gate's tests read no personal config at all (`tools/git_env.py`), while its checks read an `XDG_CONFIG_HOME` or `GIT_CONFIG_GLOBAL` the caller set (`tools/check_credential_hygiene.py` reads the user's config on purpose). The worktree starts at HEAD, or for a first commit at a temporary root commit of the empty tree: a first commit is gated on the index too, no longer in place in the working tree. Sparse checkout is off in the worktree, and a tracked file missing from it refuses the commit: a linked worktree can inherit the user's sparse checkout, and the gate would have passed without the files outside it. The hook writes its copy of the index whole, so a split index gains no shared index file, and adds its worktree with absolute paths, so `worktree.useRelativePaths` (Git 2.48+) cannot set `extensions.relativeWorktrees` in the repository's config, which older Git refuses to read. The worktree is checked out as CI checks it out, whatever the user's config says: symbolic links as links, and line endings as committed unless the repository's `.gitattributes` ask otherwise, read from the tree being committed (a tree named in `GIT_ATTR_SOURCE`, Git 2.41 and later, or `attr.tree`, 2.43 and later, stood in for them, so one asking for `eol=crlf` checked the files out with CRLF; the hook clears `GIT_ATTR_SOURCE`, for the gate too, and its checkout overrides `attr.tree`; `tools/git_env.py` drops `GIT_ATTR_SOURCE` for every check and test, so a gate or test started by hand does not read it either) (filter drivers, and attributes from outside the repository, `core.attributesFile` and `.git/info/attributes`, still apply, as in the user's own checkout); a submodule is gated by the commit it records and is not checked out, whatever `submodule.recurse` says, and replacement objects (`refs/replace`, which CI does not fetch) are applied nowhere: the hook sets `GIT_NO_REPLACE_OBJECTS=1` (what `git --no-replace-objects` sets) for its own git commands and the gate's, and `tools/git_env.py` sets it for every check and test, so a check that reads history (the calibration evidence check's `git show <revision>:<path>`) reads the objects CI reads. No file system monitor runs in the gate's worktree: `core.fsmonitor` in the user's config (a program git runs, or `true` for the daemon git starts and leaves running on macOS and Windows) ran from the hook's own git commands there and from every git the gate ran there that reads an index (break test of 08f6ac5, H5); the hook adds `core.fsmonitor=` (an empty value, which turns it off) after the caller's command-line config, for its own git and the gate's, and `tools/git_env.py` gives it to every check and test in place of the caller's command-line config. Besides git and python3 the hook runs only `mktemp`, `cp` and `rm`, and a missing one refuses the commit: the check that the worktree holds every file no longer runs `grep`, whose absence let it pass. Fail-closed as before: a setup step that fails, a failing gate, a signal, or a temporary worktree that cannot be removed refuses the commit; the removal is judged by its exit status, as a directory the hook can no longer search reads as gone. No variable that points git at a repository reaches the gate: the hook clears each one `git rev-parse --local-env-vars` lists, keeping only command-line config, and `tools/run_regression.py` (through `tools/git_env.py`, which every test file that starts git also calls) drops them for every check. With GIT_COMMON_DIR or GIT_CONFIG naming the user's repository, a gate test that set an identity in its own scratch repository wrote it to the user's config. A checkout must lead git to the git directory and common directory the commit uses by its own `.git` (a directory, or a file as `git worktree add` and `git init --separate-git-dir` make): with either named only from outside (GIT_DIR, GIT_COMMON_DIR or `--git-dir`, with `core.worktree` or `--work-tree`) the hook refuses up front. The old hook had no such check: there its own git commands no longer found the repository (or found another one), so it either refused at its stash or ran the gate on the working tree, not on the staged content, and committed when the gate passed. A signal while the hook removes its worktree no longer stops the removal half-way, and still refuses the commit. The hook's last step, after its worktree is removed, compares the index with the gated tree, and a difference refuses the commit: a plain `git commit` does not hold the index lock while its hooks run, so content staged meanwhile would otherwise be committed ungated. Content staged after that step and before git reads the index again, once the hook has exited, is not caught, as git gives a hook no lock to hold: for a commit that opens an editor, git lists the working tree's status first, so the stretch can last as long as that listing. The two checks that audit local state git does not track (`live_fill_sheet_integrity` and `message_schema`) would have found nothing in the temporary worktree: the hook passes the user's checkout with `--local-state-root`, and `tools/run_regression.py` runs each of them on it as well as on the worktree, where a tracked copy is the committed one. `message_schema` opens a store whose path holds `#`, `?` or `%` at that path, read-only: it opened `file:<path>?mode=ro`, which SQLite reads as a URI, so in a checkout under `C#/` it opened, and created read-write, a file named `C` beside it, and passed a store it should have failed (as under the old hook). A store there that is not a regular file fails the check unread: SQLite waited on a FIFO with no writer, and the check, the gate and the commit waited with it. A link there that leads nowhere fails it too, where it read as no store (`Path.exists()` follows the link), though a writer opening the store by its name makes it where the link leads. A store in WAL mode fails it unread: a read-only open made the store's `-wal` and `-shm` files beside it and left them; the check reads the rollback-journal stores `tools/message_store.py` makes, which a read-only open leaves as they were. A store with a `-wal` file beside it fails unread as well, whatever its header says, an empty one too, which a writer may fill before the check's open (the message says so, and no longer that SQLite would open an empty one, which it takes for none): SQLite may open a store in WAL mode where a `-wal` beside it holds data (with SQLite 3.53.1 it did), and a read-only open made the store's `-shm` file beside a rollback-journal store, and deleted the `-wal` beside a store of 0 bytes, which then passed (for a store reached through a link, the `-wal` beside the file it leads to counts too). The two checks that audit the user's machine through a home directory (`credential_hygiene`, `app_db_secrets`) saw, through the old hook's HOME, both the staged tree and what git does not track in the user's checkout. With that option each runs twice, in the worktree with the gate's environment like every other check. With `--committed-tree` it audits the commit at each place the run on the user's checkout reads, and at the default home-relative places whatever the environment names, each looked up as the filesystem would look it up in the user's checkout with the commit in it (`tools/user_checkout.py`): the commit's entries (a link the commit holds is refused wherever the lookup meets it, at the end or on the way, before its target is read, and its target is never shown: a checkout with `core.symlinks=false` holds it as a regular file of the target's text, which git and gh read there, and git keeps a link's mode when a file is added over it, so a credential line staged so passed clean, where the stash-based hook found it; break test of a03f4bb, H2), the links of the checkout's own and the machine's followed, `..` after the links before it, the checkout reached by any name, the checkout's own untracked files where the commit has none. On Windows a path is looked up as Windows takes it: `..` by name before the lookup, and a link's relative target joined by name to the directory that holds the link; a form that lookup does not model (a device or verbatim path, a drive-relative path, a name Windows changes or reserves, a junction in the checkout, a trailing separator after a file) fails closed, with no entry of the commit on the way too: such a refusal was taken for a place the commit does not change and left to the run on the user's checkout, which reads the working tree, so the commit's run passed over an app store, a token or a broken git config file the commit holds there. The same holds for each entry of a `.secrets/holdshort` the commit holds: one whose own lookup fails fails closed, where it was taken for the working tree's own entry and the commit's key file there went unflagged. That includes a gh config directory or app directory that `GH_CONFIG_DIR`, `XDG_CONFIG_HOME` or `FREEBUFF_APP_DB_DIR` name, relatively or not, every git config file git reads there and every file they include. A legacy custody folder, a `.git-credentials` line, a `.secrets/holdshort` entry, an inline token in a gh `hosts.yml` or an app store holding a token in the commit fails the gate; the app store's baseline, which triages a token at rest in the machine's own store, does not cover a store the commit holds, as the credential check's `commit:` findings are kept apart from the machine's. So does a malformed `hosts.yml`, a git config file git cannot read, anything but a directory (a file, a link that leads nowhere) where `FREEBUFF_APP_DB_DIR` names the app directory or where the default app directory is, and, from the credential check, a place the commit leads outside what it holds where the working tree does not lead (through a link, or a directory the working tree has as something else). A place counts as the working tree's only where its own lookup succeeds and ends at the same file or directory. Each app store is decided on its own, so a store the commit changes is scanned even below an app directory it does not change, and a store it does not change is left to the run on the user's checkout only where that run's own scan reads it: where that run reads another app directory (the commit makes another default directory the first one there, or `FREEBUFF_APP_DB_DIR` or `USERPROFILE` names another), the store is scanned with the commit. The commit's walk and the machine's take a name for a store alike, as `Path.rglob()` does on the platform (case folded on Windows): the commit's walk matched case exactly, so on Windows a `DESKTOP-V2.DB` the commit held went unscanned where the machine's walk took the name for a store. They descend alike too, as `Path.rglob()` does: on Windows into a junction as well, which Python takes for a directory, where the commit's walk took a junction outside the checkout for a link, so a store the commit holds below a junction from the app directory into the checkout went unscanned. A junction that leads back to a directory above it fails closed in both walks the first time it is met, naming the cycle; each walk went round it until the system refused a lookup through too many links. A checkout on a file system that gives no inode (0, as some Windows file systems do) fails the commit's runs closed: the lookup knew the checkout by device and inode alone, took the root for it, and found nothing of the commit's below it, so the run read clean over a key file the commit holds. So does a lookup that meets a directory with the checkout's device and inode that is not the checkout, by its resolved name or by the other `stat()` fields it compares (mode, link count, owner, group, size, and the modification time and `st_ctime_ns` to the nanosecond, the time of the last metadata change or, on Windows, the creation time; a file system whose ids are not unique gave the checkout's parent the checkout's, and the run read clean over the key file the same way), and one that meets the checkout by its resolved name with another device and inode than the lookup started with (a file system whose ids change from one lookup to the next: the walk took the checkout for the machine's directory, read the working tree there, and the run read clean the same way); and two lookups end at one entry where they resolve to one name, or, by two names, only where `stat()` gives both those fields alike (an entry of the working tree written between the two reads, by one name, was taken for two, and the commit was refused for an entry "staged differently" that was not). Fields alike are evidence of one entry, not proof. The commit's runs also fail closed where the commit holds, on the way to a place they read, a name that a file system may take for the one looked up (`.Config` for `.config`): any name that matches it once ASCII letters are compared without case and each run of other characters may stand for any string, since which characters a file system folds, decomposes or ignores is not modeled (HFS+ ignores some, an NTFS volume carries its own table), so a name of other characters alone fails closed beside any name, and so does a possible short 8.3 name (GPT review of bfbd312, R26-F1). A name's last run of dots and spaces is dropped, as Windows drops it, and a last run that holds another character as well stands for any string: the dots were dropped before that character was looked at, so `a.` and `a.` followed by a zero width non-joiner, one name to HFS+, which keeps the dot and ignores the joiner, passed (GPT review of 162c1b6, R27-F1). Which names are one entry's is the file system's to decide, not the platform's (GPT review of 162c1b6, R27-F2): a name shaped like a short 8.3 name of the `~1` form, in the checkout or beside the one looked up in the commit, fails closed on every platform, where only Windows refused it, as a checkout on Linux or macOS may be on a FAT or NTFS volume (a short name set by hand, which NTFS takes in any 8.3 shape, is not modeled); and where the checkout's directory there is on a file system whose naming is not modeled, any other name the commit holds beside the one looked up fails closed: a network share, whose server decides which names are one by its own settings (Samba mangles names and maps characters as it is set up to), a FUSE file system, or one whose type cannot be told. The file systems modeled are ext2/3/4, XFS, Btrfs, tmpfs, ramfs, ZFS, F2FS and bcachefs on Linux, APFS and HFS+ on macOS, and NTFS, ReFS and exFAT on a Windows volume that is not remote; not exFAT on Linux, whose driver maps names by the character set its `iocharset` mount option names, which need not be UTF-8 (in a multibyte one a byte read as an ASCII character may be part of another character), nor on macOS, which names it alike and whose driver's naming is not established, so it is left out with it (GPT review of 45a286d, R29-F1; of e8c1576, R30-F1); not FAT, on any platform, whose short names need not take the `~1` form (Linux's `nonumtail` mount option makes `LONGFILE.TXT` for `longfilename.txt`), so on a FAT volume any other name beside the one looked up fails closed (GPT review of bc185f2, R28-F1); nor overlayfs, whose layers are file systems of their own that cannot be told from inside it, so a checkout inside a container's own file system fails closed the same way, where one on a volume mounted from the host does not if the host's file system there is one whose naming is modeled; one shared into the container over 9p or FUSE, whose naming is not modeled, fails closed too (GPT review of bc185f2, R28-F4; break test of a7ec5f9, H4; the Git 2.34 job runs its tests in the runner's temporary directory, mounted from the runner, where the container's `/tmp` is on its overlay, and fails unless Python takes that directory for its own, GPT review of 45a286d, R29-F3). A directory of the checkout on the way that cannot be looked up for another reason than that nothing is there (an I/O error, a directory that may not be searched, a stale handle) fails closed the same way: it was taken for nothing there, and the file system of the directory above it was asked in its place (GPT review of bc185f2, R28-F2). An entry of the commit's tree that cannot be looked up for another reason than that nothing is there (an I/O error, no permission, too many open files), or a directory of it that cannot be listed, fails closed too: it was taken for a failure on the machine with no entry of the commit on the way, so the commit was taken to change nothing there, and the commit's run passed clean with the commit's credentials file or key file unread (break test of a7ec5f9, H2). A global or XDG config file the commit's tree holds, and that the tree's copy will not let this user read, fails closed too: git skips such a file where this user may not read it, and the check skipped the commit's own so, where the refusal is the tree's and says nothing of the file git reads with the commit in the checkout, and the commit's malformed `.gitconfig` so passed clean (GPT review of 7e8cebe, R32-F2). A link of the commit's tree whose target cannot be read is refused as the commit's the same way: the error escaped the lookup and stopped the check with a traceback (GPT review of 7e8cebe, R32-F3); since H2 every link the commit holds is refused before its target is read. An include path that begins with `%(prefix)/` is followed where git follows it: it was taken for the directory git is installed in, which no checkout holds, and left unread, where git takes what follows from that directory, or as it is where that is absolute, so `%(prefix)//` and `%(prefix)/../..` lead anywhere, the checkout too; a commit's `.gitconfig` that included the commit's own malformed file so passed clean. The check now asks git itself how it expands the path (break test of a7ec5f9, H1). Where git cannot be asked (it does not run, times out or fails), such an include fails closed in any file, one the commit does not change too: the checkout's own `.gitconfig` that included the commit's malformed file so passed clean (GPT review of 7e8cebe, R32-F1). A `~user/` include is expanded as git expands it too, asked of git, where Python's `pwd` module, which need not see the users git sees, skipped it in a file the commit does not change where it could not name the user, though git followed it to the commit's malformed file; where git cannot be asked, it fails closed in any file (break test of a03f4bb, H4). One git will not expand (no such user to git) is left unread in a file the commit does not change, as git leaves it under an includeIf whose condition does not hold; where git reads it, git cannot run, and neither can the check's own git, which fails closed (the H4 fix had refused it there, and so every commit). That is taken from git's own answer alone, exit 128 and its untranslated words naming the path; any other failure to expand it (another exit or message, a warning before it, a signal) fails closed in any file, where it had been taken for that answer and the include skipped (GPT review of f536b68, R39-F1). Git is asked for those words with nothing traced before them (every `GIT_TRACE*` variable dropped, trace2's targets set off), as for its words on a system config file it cannot read: with `GIT_TRACE=1` or trace2 on in git's config a trace line came first, the words were not told, and the check, and with it the whole gate, failed where git reads its config (break test of 43b032e, H4). Such a refusal is skipped only where git may leave the include unread: an `includeIf` on the way to it, or a file the check reads where its own git does not. Elsewhere git read the include when the check's own git ran, so its words tell of a user lookup that failed, which `getpwnam()` reports alike where the name service errs; that fails closed. An unchanged `.git/config` that includes an existing user's `~user/` path into the checkout had let the commit's malformed file pass clean once the lookup failed in that one git (break test of 43b032e, H3). A `config.worktree` git does not read, where the repository's own config does not set `extensions.worktreeConfig` true (git honours it nowhere else), or sets no `core.repositoryformatversion` or -1 (git then clears the extension), counts as such a file: taken for one git always reads, its `~user/` include for a user git does not know refused every commit (GPT review of 14aef33, R41-F1; of 4c257ce, R42-F1). A `remote.<name>.url` in a file an includeIf includes, directly or not, now fails closed where a file read has an `includeIf.hasconfig:remote.*.url:` key and the commit holds one of the two: git, meeting that key, reads its configuration again and refuses a remote URL below any includeIf, and does not run, where the check had read each file clean (break test of 43b032e, H1). `--committed-tree`'s help in both home checks says that a link the commit holds fails closed, its target unread, and other links are followed, where it still said links were followed "wherever they lead"; the message for a location the commit leads elsewhere no longer names a link as the entry to stage differently (break test of 43b032e, H2). On Windows, an include path that is no UTF-8, which Windows' Python cannot name and Git for Windows reads (it takes such a byte for the character of that code point), fails closed in any file the same way: one the commit does not change so included the commit's malformed file and passed clean (GPT review of 6654efa, R33-F1). With Git for Windows, every name git prints (an include path, the system config file, the repository's directories) is read as strict UTF-8, as Git for Windows reads it, whatever Python's own file system encoding is: with `PYTHONLEGACYWINDOWSFSENCODING` that is the ANSI code page's, so an include of the commit's file by its path in a checkout whose path is no ASCII was read as a name where nothing is, outside the checkout, skipped, and passed clean (GPT review of eb1f342, R34-F1). On Windows a volume `GetDriveTypeW()` does not give as remote, removable, fixed or a RAM disk (an unknown drive, a path with no volume root, a CD-ROM) is a file system whose type cannot be told, where any answer but remote was taken for one that names its type (GPT review of bc185f2, R28-F3). On Linux the type is read where the machine's struct statfs keeps it: on s390x the read took the block size for it; a machine whose layout is not established is a file system whose type cannot be told (GPT review of bc185f2, R28-F5); 32-bit PowerPC (`ppc`) is read as glibc's generic layout, and the comment names the machines refused (GPT review of 45a286d, R29-F2). On macOS the mount point `statfs()` gives must be a directory on the device of the directory asked about, or the type cannot be told (GPT review of bc185f2). Linux's ntfs3 driver is named `ntfs3`, and the legacy ntfs driver `ntfs`; neither is modeled (GPT review of bc185f2, R28-F6). the commit is looked up by exact name, so with the checkout on such a file system and the gate's worktree on one that matches names exactly, the run read clean over a token the commit holds in `.Config/gh/hosts.yml` where gh reads `.config/gh/hosts.yml`. The credential check fails closed where git finds no repository in the user's checkout, as its config files cannot then be listed, and where git cannot list the system config file it is built with for any reason but that nothing is there (a file it cannot read, or an answer the check does not recognize, was taken for no file). That file is looked up in the commit wherever git reads it, also where the machine's copy is empty or not there: a link from it into the checkout leads to what the commit holds. Git names the file; where it holds no entries only `git var GIT_CONFIG_SYSTEM` (Git 2.42 and later) does, and an older Git that cannot name an empty one fails closed. Where nothing is there, git names it only in its error message, which shows each control byte (a carriage return, for one) as `?` and is cut at 4095 bytes: a name with a `?` in it, or a message that long, is taken from `git var` instead, where git shows it as its message did and it is a normal absolute path, and an older Git fails closed there; the message's name was taken as it stood, so the commit's file was looked up at another path. A trailing slash or a last `.`, in a link's target, in an included file's path or in a config file's name from the environment (a relative one taken from the user's checkout as a string), requires a directory, as the filesystem requires one: a link to `plain.txt/` is not there to git, and was read as `plain.txt`, and an include of `plain.txt/` before one of `plain.txt` made the second a repeat of the first, so `plain.txt` was never read. A relative `GIT_CONFIG_SYSTEM` is normalized first, as git normalizes it (`nothere/..` taken out, lexically, on the name's bytes: where the normalization fails, git opens the bytes it left, which can cut a character in two), then taken from the checkout; it was taken from the checkout first. On Windows it is normalized as Git for Windows normalizes it: `\` is a separator too, and a drive or UNC prefix is the root; a value that is no Unicode text, or that leaves a name that is no UTF-8, fails closed. A name that is not UTF-8 text (a byte the filesystem allows) is shown escaped in both home checks' output, where a strict UTF-8 output stopped the check with a traceback. On Windows, where a name is UTF-8 alone, a git config file holding a byte that is not (a Latin-1 `user.name`) no longer stops the credential check with a traceback, and an include path that is not UTF-8 fails closed in a file the commit changes. An include path that begins with a separator is kept as git keeps it on every Python version: on Windows, Python 3.13 no longer takes `/x` for absolute, and the check looked for the included file below the including file's directory, where git does not look. A global or XDG git config file the user may not read (a commit's `.gitconfig` linked to one) is skipped, as git skips it, where the check refused the commit; the system file and an included file are not skipped, as git stops there, and a system file behind a directory the user may not search was passed. Git's listing of the system config is accepted only where each entry's key is one git prints, and a file git cannot read only with git's exit status 128. A directory the checks cannot list is never taken for an empty one: a directory below the app directory that cannot be listed, or an entry whose type cannot be told, fails closed on the machine and in the commit (`Path.rglob()` and `os.walk()` passed over both, so the check walks the directory itself), and so does a `.secrets/holdshort` that is a link loop on the machine (`Path.exists()` took it for no directory). Nothing there is taken only where the directory above can be looked up: Windows reports a name below a link loop as nothing there, where POSIX reports the loop, so on Windows a legacy custody folder, a `.secrets/holdshort`, an app directory or a message store below a loop read as absent. An app store that is not a regular file (a FIFO, a device, a directory) fails closed unread: the check opens a store without waiting and checks what it opened, where a FIFO with no writer blocked the check and the gate, and a link to a device read as an empty store; the watcher (`tools/watch_app_db_secrets.py`) reads stores the same way. This holds whatever the user's checkout now holds and whatever credential helper is set. A credential in the commit is a `committed-credential` finding, which no baseline entry silences and `--update-baseline` does not record: an entry naming its `commit:` subject did both, and under the hook the baseline is the commit's own, so a commit that added one beside the credential passed. Places outside the checkout are the machine's: only the run on the user's checkout reads them. With `--user-checkout` it takes the user's checkout as its home inside the check, after Python has started: on POSIX it again sees a legacy custody folder, a `.git-credentials` or an app store kept there, relative paths in its environment are taken from there, and the credential check reads the git config that applies to the user's checkout (an `includeIf "onbranch:"`, a relative `GIT_CONFIG_GLOBAL`), where from the detached worktree it could refuse a clean checkout or pass a stale credential. Both still find programs and Python modules as every other check does. The calibration evidence check also takes a relative `HOLDSHORT_CALIBRATION_PACK_ROOTS` entry from the user's checkout, as under the old hook, and looks each pack's manifest up in the commit the same way as well; the manifest is still the copy whose hash the protocol records, and a copy that is there but cannot be read (a directory, a link that leads nowhere or loops) is not taken for no manifest. `tools/run_regression.py` lists every file a check runs that reads the environment, the home or the working directory (`OUTSIDE_THE_TREE`), and its test fails on a file the list misses. Where `USERPROFILE` is set (Windows), those checks take it as the home, as before. The option must name the top of a checkout of the same repository (a path ending in spaces, a newline or a carriage return included: the hook and the gate read paths from git whole), or the gate fails before any check runs: with Git for Windows the gate reads those paths as strict UTF-8, as git prints them, whatever Python's own file system encoding is, where with `PYTHONLEGACYWINDOWSFSENCODING` the git directories `Ê/repo.git` and `Ú/repo.git` of two unrelated repositories were read as one (`ÃŠ` and `Ãš`, which Windows compares without case), so the gate took the other repository's checkout for one of its own, and a checkout whose path is not ASCII was refused (GPT review of af27f30, R35-F2); and it takes two git directories for one only where their resolved names are one string, where on Windows it compared them as Windows' pathlib compares paths, without case, so in a directory NTFS keeps case sensitive the git directories `Repo.git` and `repo.git` of two unrelated repositories were one to it (GPT review of 47e8324, R36-F1); and it takes git's top for the named directory only where the two resolved names are one string, as git takes `core.worktree`, which may name the sibling `Repo` of a `repo` that is no checkout's top (GPT review of 57a5f91, R37-F1); where git gives no answer for the named directory or the gate's own checkout (a global config git cannot read, a checkout git refuses as another user's, no answer in 60 s), the refusal says so in git's words, where it said the directory "is not the top of a git checkout" (break test of a03f4bb, H3): every line git wrote, at most 1000 characters of them, their start and their end, where the first line alone was kept and a warning before git's fatal line hid the cause (GPT review of f536b68, R39-F2). Those words now put git's fatal and error lines first, the rest after in git's order, and keep within 1000 characters with the cut between their start and their end counted, where they had taken 1003 and could cut out a fatal line with more after it than the end kept (GPT review of 43b032e, R40-F2). Git's refusal of a `~user/` path stays told by its exact words, never loosened: where they differ (git 2.43 cuts its message at 4096 bytes, so a path near that long; a git ending the line with CRLF; other words or encoding) the include fails closed, as a test now shows for the cut message (GPT review of 43b032e, R40-F1). A git config file the commit holds that git reads by its path in the checkout, not through HOME (what `.git/config` includes by a relative path, an absolute, `~user/` or `%(prefix)/` include, the file `GIT_CONFIG_GLOBAL`, `XDG_CONFIG_HOME` or `GIT_CONFIG_SYSTEM` names), now fails closed where the working tree holds it differently or not at all: git in the hook's checkout of the commit, another directory, reads the working tree's file there, so a value git refuses at use (`core.abbrev = foo`) staged in a file `.git/config` includes passed the gate on the working tree's good one and broke git once committed; staging only part of such a file is refused so (break test of 43b032e). `git commit -a`, `--include` and `git commit -- <paths>` (`--only`), which the old hook always refused (it gated the stale index), are now gated on what they commit. Git runs the hook for `git commit` alone, which also ends a merge, cherry-pick or revert that stopped for a conflict (with `git commit` or the command's `--continue`): a merge git completes on its own, a cherry-pick, revert or rebase step that applies cleanly (save an interactive rebase's `reword` step that applies cleanly, or with `--rebase-merges` a `merge` step without `-C`, for which git runs the hook as an amend of the step's commit, where a `squash` or `fixup -c` step, which writes a new message too, runs none: a refusal stops the rebase, and `git rebase --continue` then keeps that commit as it is, with its old message, where a step that stopped for a conflict is committed with the step's own message, a `reword`'s new one), and the step `git rebase --continue` resumes run no pre-commit hook and are gated by CI only, as under the old hook; the hook's header, the README and `tools/install_hooks.py` said every commit was gated. `tools/test_pre_commit_hook.py` joins the gate (against the old hook it fails on the defect itself). Two new jobs run it, with the suites of the checks that run on the user's checkout and the commit (`tools/test_run_regression.py`, `tools/test_credential_hygiene.py`, `tools/test_app_db_secrets.py`): on macOS, under Homebrew's and the system's bash and git, with `tools/test_message_schema.py` as well, and on Git 2.34 in an Ubuntu 22.04 container. A third, `pre-commit-hook-windows`, runs the same suites and `tools/test_message_schema.py` under Git for Windows, and they must pass; it also runs the full gate there, reported but not required, as the gate stops at `tools/test_calibration_kit.py`, whose tests start `bash` by name and on the runner start WSL's `System32\bash.exe`, which has no distribution, not Git's (that suite predates the job, and no job ran it on Windows before). `gate-older-toolchain` does not run Git 2.34: the ubuntu-22.04 runner's /usr/bin/git is 2.56.1.

- **The credential check reads git's config files as git chooses them, and tells a missing file from a broken one.** `GIT_CONFIG_NOSYSTEM` is read as git reads a boolean (`0`, `false`, `no`, `off` and an empty value are false; a value git refuses makes the check fail closed, as every git command would), a `GIT_CONFIG_GLOBAL` set to nothing means no global file at all, and `GIT_CONFIG_SYSTEM` is normalized as git normalizes it, on its bytes. The credential helpers are read from git's NUL-separated listing (`git config --list --show-origin -z`): line by line, a value holding a newline read as more entries (a helper no file sets), and a key whose subsection holds `=` was cut there. Each record must be one git writes (an origin git names, a file or blob name where git always gives one and no name after a command line or standard input, a key with a section and a name), or the check fails closed, as does a key git cuts at a NUL in a corrupt file's quoted subsection where the cut key is none of these; the refusal says which record by its place and never prints what git printed, since a config key (`url.<url>.insteadOf`) or value can hold a credential. A `hosts.yml` or `.git-credentials` that is there but is not a file (a directory) now fails the check closed, where it read as no file; one that is missing, or a link that leads nowhere, is still no file, as gh and git take it. The legacy custody folder fails closed in any form, a link that leads nowhere included.
- **The credential check finds gh's config directory where gh does.** `tools/check_credential_hygiene.py` read `%APPDATA%/GitHub CLI` before `$XDG_CONFIG_HOME/gh`, on every platform. gh itself (go-gh `pkg/config` `ConfigDir()`) reads `GH_CONFIG_DIR`, then `$XDG_CONFIG_HOME/gh`, then `%APPDATA%/GitHub CLI` on Windows only, then `~/.config/gh`. So on Windows with `XDG_CONFIG_HOME` set, the check missed a token gh had persisted. It now follows gh's order. Test C25.

- **Comparison evidence, 2026-12-07: the GPT rerun and the DeepSeek runs.** Five run folders in `docs/evidence/model-comparison/` (the v4 GPT run `mc-20261207T090340Z-a40450`, two v5 DeepSeek smokes and the v6 DeepSeek smoke and full run) and `docs/reports/model-comparison-live-2.md`. GPT: 30 cells completed, $3.05. DeepSeek v6: 8 of 10 cells completed and 2 truncated at 16,000 output tokens, $0.097; every call echoed reasoning effort `low` though `medium` was requested. The first v5 smoke's HTTP 404 came from an OpenRouter account training filter that hid DeepSeek's endpoint. No model is ranked from this sample. Evidence only: no code changed.

- **manifest-v7: DeepSeek with a 32,000-token output cap.** v6's run (2026-12-07) completed 8 of 10 cells; 2 were truncated at 16,000 output tokens, almost all reasoning, and every call echoed effort `low` although `medium` was requested. `manifest-v7.json` is v6 with the profile renamed `deepseek-v4.1-flash-1017-medium-32k`, `max_output_tokens` 32000 and `run_limits.max_output_tokens` 320,000 (worst case about $0.56, `max_usd` 1); v6 is unchanged. The GPT profiles keep 16,000, so the output budget now differs across profiles. The owner chose this on 2026-12-07. Test `ManifestV7`. Offline: no model was called.

- **Two Linux cleanup fixes from the break-test skill's seven-head benchmark.** `_pidfds()` now tries `pidfd_send_signal` (signal 0, on its own pidfd) as well as `pidfd_open`. Under a sandbox that allowed `pidfd_open` and refused every `pidfd_send_signal`, every signal of a timeout and of `--cleanup-on-exit` failed and the tree ran on; the keeper now signals its own children by pid instead. The probe detects a refusal of the whole call; a selective policy may pass it while refusing other signals, targets or flags. It runs only when a sweep's scan finds a live descendant, so a policy that traps the call (SIGSYS) costs nothing where nothing is left (B3, from this change's break test); elsewhere such a policy can still end the keeper. And the reaped command's pid no longer stays excluded from reaping: a child of the keeper that took that pid was never reaped, and the cleanup reported `failed` for a tree that was gone. B1, B2 and B3 in `tools/test_watchdog_crash.py` (`CleanupFixes`, each on host_execution's own functions in a child process), red first against `b094c7a`; ADR-0006, Evidence (the break-test record of #179).

- **manifest-v6: DeepSeek at medium reasoning effort.** v5's DeepSeek smoke cell (2026-12-07) reached DeepSeek's own endpoint with identity exact but was truncated: with no `reasoning_effort` declared the model ran at its default, high, and spent 15,273 of 16,000 output tokens reasoning. `manifest-v6.json` is v5 with the profile renamed `deepseek-v4.1-flash-1017-medium` and `reasoning_effort: "medium"`, as for the GPT profiles, at the same 16,000-token cap; v5 is unchanged. The owner chose this on 2026-12-07. The runbook also notes that a training filter in the OpenRouter account or workspace privacy settings can hide DeepSeek's endpoint from the key (HTTP 404); check the keyed endpoint list before a live run. Test `ManifestV6`. Offline: no model was called.

- **OpenRouter: a per-profile data-collection opt-in; manifest-v5 (DeepSeek).** v4's DeepSeek smoke cell returned HTTP 404 before any model ran. Under `data_collection: "deny"` OpenRouter has no first-party DeepSeek endpoint, because DeepSeek's own API retains prompts. An openrouter route may now declare `data_collection: "allow"` (optional; absent means deny). The provider's comparison authorization must then list the profile in `data_collection_allowed`, the owner's run-time approval; otherwise every cell is refused and nothing is sent. A private task set is never sent to such a route. `manifest-v5.json` schedules only DeepSeek (10 cells, worst case about $0.37, `max_usd` 1) with the route allowing collection; everything else is v4's, and v4 is unchanged. The owner approved collection for this public task set on 2026-12-06. Offline: no model was called.

- **Comparison runner: a live cell is charged against the authorization record checked for it.** The per-cell checks read and checked the provider's comparison authorization, but the reservation read it again without checking it, so a record changed in between (unqualified, or no longer listing a data-collection profile) was charged and the cell sent. The reservation now reads the record again and checks it against the clock at that moment, checks that same record once more inside the spend ledger's lock before writing the reservation, charges that record, and refuses the cell, with nothing sent, when the record no longer passes at that read (changed, unqualified or expired) or expires while the ledger is awaited. The file is not read again inside the lock: a record revoked after that read still lets the cell be sent and refuses the next one. GPT reviews of 64632e9, 90c911a and 747c557 (F1). Offline: no model was called.

- **OpenRouter: xAI models pin the `xai` slug.** OpenRouter lists xAI's models as `x-ai/...` but tags xAI's own endpoints `xai`, so `guard_openrouter_route` refused every Grok profile (the route slug had to equal the model namespace). `comparison_manifest.OPENROUTER_MAKER_SLUGS` (`{"x-ai": "xai"}`) names the one maker whose slug differs; the route must pin exactly that slug for that namespace, and `xai` is refused for any other. `observed_models` stays in the model's namespace (`x-ai/grok-4.20-20260309`). `tools/openrouter_prices.py` checks the slug the same way, and accepts a non-tier sibling the base slug also reaches (`xai/zdr`) only when it is the same provider and model, unquantized, at an equal `pricing` object; the row lists it in `sibling_endpoints`. A sibling that differs in any of these still refuses. `xai` is reserved as that alias: a model id in an `xai/...` namespace refuses in the route guard, the transport and the price sheet (`openrouter_maker_slug` returns None for it). The transport pins the provider and its standard tier, not one endpoint (a sibling may serve; the router metadata names the provider only), and its docstrings and the runbook now say so. Offline: one public, keyless read of the endpoints listing; no model was called and no manifest changed.

- **The watchdog's cleanups end a process whose main thread has ended (Linux).** A process whose main thread exits while another of its threads runs (`pthread_exit` in `main`) shows `Z` in `/proc/<pid>/stat`, and every scan skipped it as a zombie. A timeout, `--cleanup-on-exit` and a killed watchdog all left it running. `_proc_stat` now counts it as live when a thread of it has not ended, read from `/proc/<pid>/task`, and a real zombie is still skipped. Found by a contract probe in the break-test skill's pilot (2026-12-03). T1 to T4 in `tools/test_watchdog_crash.py`, red first against `2028db8`; ADR-0006, Evidence.

- **host_watchdog `--cleanup-on-exit` (ADR-0006, decision C).** Off by default: a command that exits normally still leaves its background processes running (C5). With the flag, whatever it left is ended as a timeout ends the tree: the keeper's `reap` request on POSIX, and the Job Object terminated and checked on Windows. `host_execution.Result.exit_cleanup` says what was found: `none-left` or `verified` on Linux and Windows, always `not-verified` on macOS (a descendant that left the group cannot be seen), or `failed`. The watchdog prints it beside the outcome, and the exit code stays the command's. Tested by C9 to C11 in `tools/test_watchdog_crash.py` on the three CI platforms; two guard removals fail them. The README and ADR-0006 also record decision D: the frozen policy sentence on descendant cleanup stays as written. GPT's four reviews of #175 found that the cleanups and the supervisor's fallback could signal a process group id that another task's group had taken. Now a pid or group id is signalled only while a pidfd or an unreaped process holds it, on every path:
  - Linux: each descendant through a pidfd, its identity shown from the keeper down;
  - macOS: the command's group only while the keeper has not reaped the command, which it watches with kqueue;
  - the supervisor: only through the pidfd the keeper sends. The keeper's own group goes through the pidfd the keeper sends for itself, in its first report; the supervisor opens none by pid. Otherwise it goes by the id only while the supervisor has held the keeper unreaped since it started (Popen's returncode alone does not show it). The id is never used for a keeper started while the kernel reaped children at exit (SIGCHLD ignored, or SA_NOCLDWAIT, read from the kernel on the ABIs whose layout is verified). It is not used again once a check finds them reaped at exit, waitid stops finding the keeper (Python's on Linux; libc's on macOS, whose Python has none), or the keeper's pidfd shows it reaped. A reaped keeper stays unlisted, so a reap at any time before the check is caught. `host_execution.run`'s contract asks the caller not to reap others' children or set an auto-reaping disposition during a run;
  - every group signal says what it did (sent, empty, denied, not held), and a refused signal (EPERM) is never success: on Linux the cleanup fails; on macOS, where XNU refuses the membership probe alike, it is not verified and says that no member the keeper can signal is left. Each `outcome unknown` reason names what was done to the keeper's own group, and a hold lost after SIGTERM says that SIGTERM was sent;
  - Linux: a /proc of another pid namespace is never scanned (its pids are not this namespace's); the keeper then reports a not-verified cleanup.

  Where nothing holds the id, nothing is signalled and the result says what may still run: a killed keeper leaves the command running on macOS, and the rest of its group on Linux before 6.9. A signal through a pidfd is reported as sent, not as confirmed. GroupIdReuse R1 to R16 test it; CI's Linux watchdog job now runs its pid-namespace tests (R7, R13) instead of skipping them.

- **Calibration-12 (the first Fable review run under G-3).** Frozen at 7ecc68b from the owner's reading (weekly 0.71, Fable 0.38) and go, launched alone (Gate 4 refused the pair at 0.71), results in `docs/evidence/2026-12-02/claude-code-calibration-12/`, the trace in `hosts/claude-code/trace/calibration-12/`. Review only on `moonaliza-t1-u1-wire`: 3 of 4 PASS (fable-medium, fable-high, fable-max; fable-xhigh FAIL on two adjudicated false blocking findings). Every review found U1-R8 and U1-R11 with causes; the two disclosed defects calibration-10's lenses voted not real are voted real 3 of 3 under G-3. 4,193,585 tokens (eight clusters where the plan assumed six). The pinned tests name the new folder, and the review-runs packet test checks calibration-12's packet at its frozen revision. The after reading and host-policy-10 follow; calibration-11 waits for a reading.

- **Calibration provenance record and evidence rule provenance-recorded.** A new kit tool, `provenance.py`, writes `provenance.json` into a results folder: every agent's resolved model (graders, clustering agent and lenses included), each pin, fix and gate grade's result and link check, the seal, and the SHA-256 of the harness's run file and journal, which stay outside the folder. The evidence check's ninth rule requires it of every kit run but run 4's five (exempt by run id, not by freeze date; `frozen_at` must now be an ISO-8601 UTC time) and checks it against `observations.json` and `adjudication.json`: one model for all judging agents, three lenses per cluster, and a link check on every grade wherever the pack links installed directories, intact on a PASS. Calibration-9 and -10 carry it (GPT review of #156); run 4's five are not asked for one.

- **Calibration-9 and calibration-10 (Fable re-calibration on claude-fable-5-2).** Frozen at 29df240 from the owner's reading, launched on the owner's go, results in `docs/evidence/2026-11-30/claude-code-calibration-9/` and `-10/`, the trace in `hosts/claude-code/trace/calibration-9/` and `-10/`. calibration-9 (shared pack): 10 of 10 PASS. calibration-10 (`moonaliza-t1-u1-wire`): pin and fix 6 of 6 PASS, review 0 of 4 (each found both ground-truth defects and failed on adjudicated false blocking findings; two of the clusters voted not real are defects the pack README discloses as real, reported beside the grade). The pinned tests count the two new folders and runs; one route test leaves the new runs out of its host-policy-1 trace, which has no pin-tests category. No policy change yet (host-policy-9 follows).

- **Fable re-calibration launch packet** (`docs/orchestration/2026-11-30-fable-recalibration/`): `launch/protocol-cal9.json` (the shared pack) and `launch/protocol-cal10.json` (`moonaliza-t1-u1-wire`), each from the kit template with 10 graded cells (fable-medium, fable-high and fable-xhigh on pin, fix and review; fable-max on review), `cc-opus-high` judging, the claude-fable-5-2 rate ($8 / $40, re-checked at the freeze) and the seven freeze markers left blank; `LAUNCH.md` with the setup (one sealed install per calibration-10 cell plus one for the adjudication checkout), Gate 4, freeze and launch steps. Pinned by `RecalibrationLaunchPacket` in `tools/test_calibration_kit.py`, which also runs each protocol through the template's launch step under the stub harness. Nothing frozen or launched.

- **Host subject pack moonaliza-t1-u1-wire** (`tools/calibration/subject-pack/host/moonaliza-t1-u1-wire/`, version 1, calibration-10 of the Fable re-calibration): calibration-3's subject, MoonAliza's GitHub OAuth wire, rebuilt as a pack with three T1 cases: `pin` (pin-tests) and `fix` (fix) on U1-R11 at e68583c, and `review` (review) on U1-R8 and U1-R11 at 0e7a7f3. Built from a MoonAliza clone as root commits without `docs/orchestration/` and without history (the fix commits' messages name the causes), plus three single-rule pin mutants (`mutants/*.patch`). Ground truth re-authored from the accepted findings. The accepted test has twelve rows: 348aa2d's two U1-R11 rows and ten of the pack's. `WRONG-FIXES.md` lists thirteen wrong fixes, each graded FAIL; the review prompt quotes review0's header comment, and the README discloses the other real defects at review0. Tested in `tools/test_calibration_kit.py` (`HostPackT1U1Wire`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).

- **OpenRouter provider for the comparison harness; manifest-v4.** The owner chose OpenRouter (2026-11-30) for the GPT and DeepSeek arms. Provider `openrouter` posts v3's Responses payload to `https://openrouter.ai/api/v1/responses` with `provider: {only: [<maker slug>], allow_fallbacks: false, require_parameters: true, data_collection: "deny"}` (plus `zdr: true` for a private task set), router metadata on and the response cache off. A profile's `route` must pin the model's own maker at a base slug (GPT on `openai`, never flex or fast; DeepSeek on `deepseek`, never a quantized host). `service_tier: "default"` pins the standard tier. The identity check needs the requested or dated model id, the pinned provider in the router metadata (required; at attempt 1, no BYOK, no pipeline stage) and in the `provider` field where present, the standard tier and no cache replay. `tools/openrouter_prices.py` builds the price sheet from the public endpoints API (long-context overrides kept; an override above the base rate, a quantized endpoint or a discount refuses); `manifest-v4.json` (40 cells, worst case $18.87, `max_usd` 19). Offline: no OpenRouter call was made.

- **Comparison transports send a User-Agent.** Arena's edge refuses urllib's default `Python-urllib/3.x` agent with HTTP 403 (Cloudflare error 1010), found on 2026-11-29 by the first real Arena requests: two owner-approved router probes refused before any answer, nothing charged. A paid Arena run would have stopped the provider at its first cell (`provider-stopped`). The OpenAI, Arena and local transports now send `holdshort-model-comparison/1`.

- **Gemini `serviceTier` usage field.** The live API now reports `"serviceTier": "standard"` in `usageMetadata`; `tools/gemini_adapter.py` refused it as unmodeled, so the 2026-11-29 smoke cell was paid but unaccounted. A standard tier is now billed at the qualified price row; any other tier or malformed value still refuses with unknown usage.

- **Comparison harness: gap-audit and break-test fixes before the first live run (2026-11-29).**
  docs/MODEL_COMPARISON_RUNBOOK.md has the rules.
  - An HTTP 400, 404 or 422 before a profile's first answer stops that profile for the run id (`profile-stopped`,
    unsent, nothing reserved); 401/402/403 still stop the provider. `run --smoke` sends the first scheduled cell of
    each resolved profile, and its evidence and report say smoke; the runbook's smoke run now covers every profile.
  - OpenAI and Arena answers are checked against the requested model: the exact id or one `-YYYY-MM-DD` snapshot
    suffix is accepted; anything else (`arena-router` included) is `completed` but unscored (`identity-mismatch`),
    keeps its spend and stops the profile. Arena identity is marked gateway-reported; an echoed reasoning effort is
    recorded and a difference flagged.
  - Nonzero cached input no longer crashes the report: it is counted and priced at the full input rate, with no
    warm-prefix credit. The Anthropic adapter's refusal of cache usage is unchanged (CLAUDE.md).
  - The journal keeps per-case score detail, and `comparison_runner.py rescore` re-scores the private raw files with
    the current scorer and a pinned key into a new report beside the original, with no provider call.
  - The report's intervals are clustered by case (a t interval over case means); the old Wilson interval is labelled
    pooled; paired per-case differences between profiles are reported, not ranked.
  - The key's U01-U16 labels are derived independently in a test. U07 (route `direct`, profile M, gate null) is
    right by spec-v2 section 5 and gates.md Gate 5: K fails Gate 4 on an expired quote, M is a suitable current
    candidate, and escalation needs that no current candidate is suitable. The key and manifest-v1 are unchanged.
    A second set of 4 manual ChatGPT runs at another picker setting answered `direct`/M (one gave gate 4).
  - `manifest-v2.json` was refrozen (digest `5557e92c...`, was `aca2e888...`, which nothing had used):
    `max_wall_seconds` 28800 so 80 cells fit at the 300 s timeout, and the Arena credit note is corrected (direct
    models need purchased or "all models" promotional credit). A second refreeze (review S2-2) gives the Claude profiles `max_output_tokens` 16000 (was 8000): no
    `thinking` field is sent, so Claude 5.5 thinks adaptively inside `max_tokens`. Worst case: Arena $17.11,
    Anthropic $8.44, Gemini $1.04 (paid-tier guard), $26.58 in all; `max_usd` 27 (was 25). The same refreeze
    resolves Gemini to `gemini-3.6-flash` (owner-approved), priced from `tools/comparison/prices-gemini-2.json`
    at the paid-tier rates as a worst-case guard (the owner's key is on the free tier; the rates double on
    2027-01-01).
  - Freeze and check refuse a price row that names another model; a relative `--private-dir` or
    `HOLDSHORT_PRIVATE_DIR` refuses; a whitespace-only key is absent; authorization instants parse the same on
    Python 3.10 and 3.12; response bodies are bounded at 8 MiB, and an unparsable paid body is kept privately;
    `.sh` files and the run-4 launch protocols' hashed calibration sources check out LF on every platform.
  - `comparison_runner.py render` prints a cell's exact prompt for a manual arm, reported as "manual, not
    comparable". Documented, unchanged: strict JSON scoring, no retries for 429/5xx/timeouts, a torn ledger line
    stops the whole run, no lock on Windows, and the contamination limit of a public key.

- **Arena as a fifth comparison provider** (docs/MODEL_COMPARISON_RUNBOOK.md). Provider `arena` sends the OpenAI
  Responses payload unchanged to `https://api.arena.ai/v1/responses` with `ARENA_API_KEY`; its record
  (`tools/comparison/authorizations/arena.json`) ships `unqualified` and pins that endpoint. Router models are refused
  as profiles. A new frozen `tools/comparison/manifest-v2.json` runs the three GPT profiles and
  `deepseek-v4p1-flash-1017` (the open-weight arm, #60) through Arena, priced from
  `tools/comparison/prices-arena.json` (Arena dashboard, 2026-11-29); Claude and Gemini are as in v1, and the
  gate checks both manifests. An HTTP 401, 402 or 403 before any answered cell now stops that provider for the
  rest of the run (OpenAI, Arena and local transports).

- **Final-review fixes (2026-11-29).**
  - Two stale launch protocols: the run-4 protocols for research-collect and docs-mechanical, and LAUNCH.md's table,
    named the T1 packs as they were before #131's last fix, with old manifest hashes and old bases. Both are updated.
    A new `LaunchPacket` test in `tools/test_calibration_kit.py` fails the gate when a protocol's manifest or source
    hashes, or its case bases, differ from the tree, or when LAUNCH.md lacks a base.
  - LAUNCH.md's evidence folders now carry the run numbers its lead decision names.
  - `tools/comparison_packet.py` scored a route correct when the answer named a profile where the key has none (or
    left the profile out); it now requires the stated profile to match, null included.
  - The runbook adds a smoke run before the full live schedule. Its limits now name the two gaps the smoke run
    guards: a rejected key does not stop its provider, and the Anthropic input ceiling is checked only after the
    call.

- **Model comparison harness, offline-complete** (issues #57-#61; docs/MODEL_COMPARISON_RUNBOOK.md). No live run has
  happened; every authorization record ships `unqualified`.
  - A frozen task set of 19 new cases (`tests/fixtures/model-comparison/tasks-v1.json`: every route, gates 1-4,
    HumanGate set and unset, reservation arithmetic, a Brief, a SpeculativeSet, three code traces) and a separate
    sealed answer key pinned by sha256. `tools/comparison_packet.py` renders the packet without reading the key and
    refuses a prompt that carries key material; it scores route, gate order, HumanGate, accounting, objects
    (`tools/conform_spec.py`) and code traces separately.
  - A trial manifest (`tools/comparison/manifest-v1.json`, `tools/comparison_manifest.py`): profiles and requested
    settings, five fresh-context repeats, two order conditions, a seeded schedule, run limits and pinned price
    sheets. It refuses an edit after freeze, an undeclared setting, fewer than five repeats and any changed pinned
    file. The shipped manifest is not live-ready: OpenAI and Gemini rows are unpriced templates, and the Gemini and
    local profiles are unresolved (recorded refusals).
  - A runner (`tools/comparison_runner.py`), dry run by default. `--live` also needs each provider's key in its
    environment variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `LOCAL_LLM_BASE_URL`) and a
    qualified record in `tools/comparison/authorizations/` bound to the manifest digest. Every cell is recorded
    (completed, truncated, failed, refused, interrupted, not-run); a cell is sent at most once; run limits stop the
    plan on a worst-case reservation. Raw responses go to a private directory outside any git work tree; the
    evidence export holds whitelisted metadata only.
  - Transports (`tools/comparison_transports.py`): OpenAI Responses API; Anthropic through
    `tools/dispatch_adapter.py`, which gains `dispatch_fn.complete()` returning the checked response document with
    the same payload (no `system`, no `cache_control`) and usage checks; Gemini through `tools/gemini_adapter.py`,
    which gains `live_transport()`, refusing unless its own record is qualified; and an OpenAI-compatible local
    endpoint with artifact, quantization, runtime, context and hardware fields (#60).
  - #61: one `tools/usage_attribution.py` record per sent call (`utc+monotonic` clock over the `transport`
    boundary; counters null when not exposed; malformed counters refused).
  - A report (`tools/comparison_report.py`) with per-profile variation, Wilson intervals and stated sample-size
    limits; it names no winner and dates every dollar figure by price revision.
  - `tools/test_model_comparison.py` (110 synthetic tests, a guard-removal proof per guard) and
    `comparison_manifest.py check` join the regression gate.
  - Review fixes (PR #129): an authorization's `max_calls` and `spend_allowance_usd` are charged across every run
    id through a per-authorization ledger in the private directory (reserve before send, settle after); a scorer
    error or a crafted answer (non-string ids, `sNaN`) no longer crashes a paid run; an omitted gate, route or
    proposal field is wrong, not a correct null; a Brief must name exactly the key's permitted effects and
    sources and state its non-goals (key and manifest refrozen); a run id with `--`, a resume from another
    private directory and a symlinked run directory into a git tree refuse; an invalid observed model id keeps
    its counters; the report counts unparsed and fenced answers per profile.

- **Breaking: renamed SmartRouter → Holdshort** (docs/adr/0003-rename-to-holdshort.md). Every spelling of the old
  name becomes `Holdshort`, `holdshort` or `HOLDSHORT`, in paths too, with no fallback for the old names. To migrate:
  - point clones at the new repository: `git remote set-url origin https://github.com/StepenkoAnatoli/Holdshort.git`
    (GitHub redirects the old URL meanwhile);
  - replace installed copies of the skills `smart-router`, `smart-router-review` and `smart-router-eval-prep` with
    `holdshort`, `holdshort-review` and `holdshort-eval-prep` (`defers-to: holdshort`);
  - hosts write the worker Brief as `HOLDSHORT_BRIEF.json`, not `SMARTROUTER_BRIEF.json`;
  - move the credential custody folder `~/.secrets/smart-router` to `~/.secrets/holdshort`; until it moves,
    `tools/check_credential_hygiene.py` (also with `--secrets-dir`) and `tools/check_custody_acl.py` fail closed
    instead of reporting clean. The ACL check is Windows-only, and under the pre-commit hook on Linux or macOS
    (`HOME` is the repo there) neither sees the folder, so run the hygiene check by hand after moving it;
  - in a Claude Code host policy, rename the upstream block `smartrouter` to `holdshort`; new decision records carry
    `holdshort`. `route.mjs` refuses any policy that still carries `smartrouter`, except the archived
    host-policy-1..5 and host-policy-6 as its frozen copy under `trace/policies/` (host-policy-6 was live at the
    rename, so the next revision freezes it byte for byte);
  - decide again for any decision not yet dispatched: the Brief's text changed, so the pre-dispatch check refuses the
    fingerprint recorded before the rename;
  - delete `SMARTROUTER_BRIEF.json` from a worker worktree spawned before the rename before cleaning it up (cleanup
    removes only `HOLDSHORT_BRIEF.json` and refuses a worktree with untracked files);
  - run the decision suite as `python tests/holdshort_decisions.py`.

  Kept as written: the host ledger `hosts/claude-code/trace/**`, `docs/evidence/**`, the frozen pool id
  `smartrouter-prospective-v1`, other projects' names (`BJFinancial/Smart-router`, `beettlle/pi-smart-router`,
  `Magma-Devs/smart-router`, `ginsonko/newapi-smart-router`) and paths inside their URLs, MoonAliza's folder
  `docs/orchestration/smartrouter/`, facts about things that still carry the old name (the published release asset
  names and the zip's contents, the copy of the published v1.0.1 release notes, git branch names, paths pinned to a
  commit before the rename and commands recorded as run before it, a path quoted from a brief) and one verbatim chat
  quote. The social PNGs were re-exported and the social video re-rendered.
- **Fixed: the onboarding proof failed because of the proof commit's own identity.** `tools/setup_machine.sh` gives
  its proof commits a name with `git -c user.name=... commit`. Git hands that setting to the pre-commit hook and, through
  it, to every git process the gate's checks start. `tools/test_install_hooks.py` then read the proof's name where it
  expected its test repository's own, so the hook refused the commit, and the scheduled `onboarding-proof` job failed
  from 2026-11-23. Any commit made with `git -c user.*` was refused the same way.
  - `tools/run_regression.py` runs every check without config given on a git command line (`GIT_CONFIG_PARAMETERS`,
    `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>`, `GIT_CONFIG_VALUE_<n>`).
  - Every test file that starts git calls `isolate_git_config()` from `tools/git_env.py` when it loads. It drops that
    config (six tests failed under `git -c commit.gpgsign=true`), and points `GIT_CONFIG_GLOBAL` at an empty file, so a
    test run on its own reads no `~/.gitconfig`, as under the hook, which sets `HOME` to the checkout it gates. System config
    is still read in both. An empty file, not `/dev/null`, so it reads the same on Windows.
  - `tools/test_run_regression.py`, part of the gate, pins both and checks that every test file that starts git calls
    the helper.
  - The onboarding proof is now the last step of the required `regression-gate` CI job, on pull requests, dispatch and
    the weekly schedule, so a pull request that breaks it cannot merge; the separate `onboarding-proof` job is gone.
    It skips pushes to `main`, whose tree its up-to-date pull request already proved.
  - `setup_machine.sh` accepts `SETUP_SKIP_BASELINE_GATE=1` to skip its first gate run when the caller has just run the
    gate on the same commit (CI does); PROOF 1 still runs the full gate through the hook. When PROOF 1 is refused, it
    now prints the hook's output, so the failing gate check is named instead of only "gate wiring is broken".
  - The two proofs check what caused their result. PROOF 1 passes only when the commit's output shows the gate's
    full pass, so a hook that allows commits without running the gate fails it. PROOF 2 passes only when the output
    shows the gate refused the fake key in one of its secret-scan checks (`test_secrets_env_guard` or
    `check_secrets`), so a refusal for any other reason fails it. Both were accepted before. The proof commits are
    made with `commit.gpgsign=false`, so a personal signing setting with no working signer no longer fails them.
    Negative controls in `tools/test_install_hooks.py` (`SetupMachineProofCause`) pin each case.
  - The check that every test file starting git calls `isolate_git_config()` reads syntax trees instead of text: it
    finds `"git"` in a tuple, a variable or a path, searches `tools/` and `tests/` recursively, and counts only a real
    top-level call (not a comment, a string or a call inside a function). It remains a convention check: a test that
    reaches git only through another module is not seen.
  - A non-required `git-isolation-windows` CI job runs the isolation tests and one git-using test on Windows.
- **The calibration gate checks run on a Windows host** (`tools/test_calibration_kit.py` and the tests of the evidence
  check and the qualification table). On Windows 17 of the kit's 79 tests failed, so the pre-commit hook refused every
  commit there: it read files in the locale's encoding, ran a bare `python3`, wrote a Windows path into a git config
  value (where `\` is an escape), sorted paths without case and expected a `\` join where the workflow template joins
  `<checkout_root>/<name>`. It now reads UTF-8, runs the pack's harness with the running interpreter, writes that path
  with `/`, sorts by name with case and expects the template's join. The two symlink checks skip, naming the reason,
  on a host that cannot make a symlink (Windows without the privilege or Developer Mode), and the `//abs` spelling of
  the pack is tried only where paths start with `/`. Behind those, two later checks failed there too:
  `observations.py` and `qualification_table.py` wrote CRLF line endings on Windows, so their output differed from the
  committed bytes, and now always write LF; the evidence test put `journal.jsonl` and `JOURNAL.JSONL` cases in one
  folder on a case-insensitive filesystem, and the table test matched a temporary path in its `\` form where the table
  prints `/`. Known limit: on such a host Git Bash's `ln -s` copies the directory, so `historyless-checkout.sh --link`
  leaves a copy, not a link.
- **Calibration evidence check and qualification table** (`tools/check_calibration_evidence.py`, `tools/qualification_table.py`, docs/proposals/calibration-first-onboarding.md Items 4.3-4.4): the regression gate refuses a calibration results folder that breaks one of eight named rules (calibration runs 1-3 pass as legacy runs with their limitations named), and `docs/evidence/qualification-table.md` is generated over every accepted run, showing fewer-prong, unadjudicated and supplementary PASSes without counting them; `--check` keeps the committed table the generated one; documented in `docs/evidence/README.md`.
- **Calibration kit** (`tools/calibration/`, docs/proposals/calibration-first-onboarding.md Items 2-4.2): the protocol template, the three-prong classification, the grader, lens and cluster prompts (the lens schema carries `forbidden`), history-less checkouts, mechanical grading from a subject-pack manifest, the observations builder, the workflow template with the relayed-request preamble, the request printer and the subject-pack format; tested by `tools/test_calibration_kit.py` in the regression gate; the shared pack, the evidence check and the qualification table are later units.
- **Shared synthetic subject pack** (`tools/calibration/subject-pack/shared/`, version 1, proposal Item 2): `src/bounded.py`, a standard-library bounded reader with two seeded S3 defects (D-1, a memoryview chunk rejected against a never-raises promise, review case only; D-2, str chunks skipping the bound, the pin, fix and review cases), its specification, harness and accepted fix as three trees, `make-repo.sh` building the pack repository with fixed commit ids, and `manifest.json` in the kit's pack format; tested in `tools/test_calibration_kit.py` (`SharedPack`), including grade.sh on its pin and fix cells and the workflow template filled with it.
- **Calibration kit: run 4 case keys** (the kit's `grade.sh`, `observations.py` and `run.template.js`; calibration run 4's plan, R4-4): an optional `category` per case, written into each task object (what `rate` will read under host-policy-7; a manifest without categories builds byte for byte as before), `mutants` for a pin case (the new tests must also be red at every mutant: `redAtMutants`), a `gate` case kind graded by its own command with hash invariants and required paths, `judging_profile: null` accepted for a run with no review case, and `cases.fix.cause_in_prompt: false` to leave the finding's cause out of the fix prompt (absent or true: the prompt as before); `grade.sh` reads the checkout through a git of its own (a fresh repository with the pack's objects, the base tree as its index, the base tree's attributes and `.gitignore` rules, the host's config; git 2.40+) for the gate invariants, `changed`, `untracked` and the source diff, so nothing in the candidate's `.git` (a clean filter in `.git/config` and `.git/info/attributes`, `.git/info/exclude`, a skip-worktree or assume-unchanged flag) or a self-ignoring `.gitignore` hides a changed invariant or an out-of-scope edit, and reads what the candidate committed and staged through a second git of its own (no alternates: the base tree's objects from the pack first, then the candidate's, re-filed by `git index-pack` under the ids their content hashes to, an index rebuilt from the candidate's entries, so no cache tree it wrote is read, HEAD and refs read as files, no link of any kind followed in the candidate's `.git` (a `.git` junction, which `is_symlink()` does not count, was graded and the set-aside went through it into its target; such a `.git` is now no commit, and a file there with a reparse point no longer crashes the grade), no commit-graph; a forged object under the base tree's id, a spliced cache tree, or a HEAD that names a pack commit hid edits from the grade, and a store or index it cannot read is exit 3), so no git runs on the candidate's `.git` as a repository and no program its `.git/config` names (`core.fsmonitor`) runs inside the grade, and compares HEAD with the base tree, not with a root the candidate can replace (an amended or orphan root hid every file it added from the scope and source checks; `baseRoot` says whether the history starts at the base, and `commits` counts only commits on top of it), counts under a gate invariant every file HEAD adds to the base tree as well as every file the index holds, ignored or not (an ignored file committed and then unstaged, still in HEAD and on disk, was missed; a file behind a link at any directory above it reads as not intact, the executable bit is compared with the base's off Windows, and a base symlink or gitlink under an invariant is refused), and reads each `checkout.links` name against the host's seal (`grade.sh --seal NAME=DIR...`, then `--links SEAL`; a manifest with links and no seal is refused) before the first command and after the last (`linksIntact`, needed for PASS; an edit through a link or a replaced link passed unseen), runs each command with every path the base tree lacks, ignored or not and at any depth, moved into the checkout's `.git` unless the grade counts it as the candidate's or it is a linked name (`setAside`, put back after the last command; a path it cannot move is `notSetAside` and fails the cell, as does a path that did not go back (`restored`); what goes is found by one walk of the checkout on disk against the base tree, by extended-length path on Windows, not by git's listing: a symlink or junction goes aside as itself, never entered, an entry named `.git` in any case below the top, which git never lists, goes too, the checkout's own `.git`, which stays and holds what is set aside, fails the cell unless it is spelled exactly `.git` (a case-only rename to `.GIT` put a forge in the view of a runner whose `.git` exclude is case-sensitive, vitest's default, and a wrong fix passed), and a name that ends in a dot or a space is read and moved as itself; a path the rename does not find that is still on disk, or a directory it cannot read, is `notSetAside`; an ignored nested `tests/node_modules/esbuild` beat the sealed install for the accepted test and a wrong fix passed, a cached `.pyc` or a top-level `unittest.py` could stand in for a test or the runner, a base directory replaced by a junction had its target's files moved into the checkout's `.git`, a junction where the base has a directory, which git reads through, hid a `.GIT` forge, a name Win32 paths trim (`tests/x.`) was skipped as gone, and `tests/x ` crashed the grade), never writes a `paths.source` swap through a link or into a FIFO, socket or device (a FIFO there hung the grade; such a path fails the cell: `notSwapped`), runs a fix cell's accepted pin first, before any of the candidate's tests, and on the base tree, the candidate's sources and the accepted test only (every other path the base lacks set aside and every other base file the candidate changed holding the base's content while it runs; a test that rewrote the pack's runner or left a detached child forged the pin, and so did an in-scope new test that vitest, which takes a file argument as a filter, ran inside the pin's own command, and one below `tests/.GIT/`, which git never lists, below such a junction or under such a name; the README says what the candidate's sources and its tests can still forge), and it hashes the invariants' paths on stdin, so a directory too large for one Windows command line no longer crashes the gate grade; `historyless-checkout.sh --link` also refuses a directory inside any git repository, or a top-level symlink in it that reaches one or the pack (a subject clone's install reached the clone's history through `..`), compares paths by identity along the shell's and Windows' parents and refuses a UNC path it would compare, and on Windows checks each path again as native programs resolve it (a volume-GUID or `GLOBALROOT` symlink Git Bash cannot see), failing closed when a path does not resolve to a drive-letter path or no Windows Python resolves it; the script refuses a checkout inside any git repository, makes nothing until every check passes, copies no git template (no inherited `objects/info/alternates`) and proves the checkout reads no other object, and ignores the host's `GIT_DIR`/`GIT_WORK_TREE`; it counts a directory as a repository by a rule wider than git's own (any entry named `.git`, `HEAD`, `commondir` or `gitdir`, or both `objects` and `refs`, of any type), refuses a `--link` name that names `.git` in any spelling, makes each link only where its name is new and its real parent lies inside the checkout and outside its `.git` (a tracked `g -> .git` symlink), removing the checkout without following a link when it refuses then, checks natively every path Git Bash resolves too (an MSYS `sys` or `.lnk` symlink to a volume-GUID link or a `subst` drive), sets its own globbing whatever `SHELLOPTS`/`BASHOPTS` it inherits, proves by file identity that every path string it checks or hands on to the native layer and to git names the file it came from and refuses a path when that cannot be proved (a trailing newline a command substitution drops, a trailing space or dot Windows drops; the checkout's own name is kept exactly, and its last segment may not be `.` or `..`), takes no part of a resolved path or of a link it reads through a command substitution (a hard link carried an identity check from a newline-named work tree to its twin), keeps a `--link` name to letters, digits and `._-+@` in `/`-separated parts and proves with `git check-ignore` that git ignores each link (a `[x]`, `q?m` or newline name, or a base tree's `!` rule, left it to `git add -A`), needs a Windows Python 3.10+, and its header and the kit README state what the guard covers and what stays the host's duty (a copy or export of the subject, a `core.worktree` work tree), and the header leaves where to install the dependencies to the README's step 3 (a directory holding only the base's dependency manifest and lockfile, outside every repository; a Docs test fails when a live file names a site `--link` refuses); tested in `tools/test_calibration_kit.py`.
- **Host-policy-7 and run-4 cells in the evidence tools** (calibration run 4, the follow-ups of the run-4 case keys): `hosts/claude-code/route.mjs rate` counts each calibration task object's `category` (pin, fix and gate from the task object, the review's category and tier from `review-grade`, else from the candidate's `review` object) in place of the fixed mapping, refuses an undefined or non-string category, a gate without one, and a pin, fix or gate that is neither a task object nor null (exit 4), and prints runs 1-3 byte for byte as before; the host policy is revision 7 (revision 6 frozen under `hosts/claude-code/trace/policies/`, the upstream binding at `1f832be`, no routing change). The evidence check's rule c (`scores-derivable`) derives each gate cell from its observation as it does pin and fix cells; rule e (`pin-category-mapping`) accepts a pin, fix, review or gate mapping that is a category of the host policy carried by every task object of the case, reads a null pin, fix or review mapping (a manifest that names no category) as the fixed one, and requires a gate case to name one; rule f (`judging-profile-named`) accepts `judging_profile: null` for a run with no review case; `tools/qualification_table.py` counts gate cells under their category and refuses a gate with none. The committed qualification table and the legacy folders' results are unchanged.
- **Host subject pack moonaliza-t1-build-core** (`tools/calibration/subject-pack/host/moonaliza-t1-build-core/`, version 1, calibration run 4 T1): finding U2-R7 of MoonAliza's GitHub sign-in (a clear that reached disk nowhere still deleted the files of the pair the account file names, so the next start could not sign in with it), fixed by MoonAliza 18a6d21, as one `fix` case at T1 with the category `build-core`; it carries no MoonAliza code: `make-repo.sh` builds the pack repository from a host's clone with fixed commit ids, leaving MoonAliza's `docs/orchestration/` records out of both trees, the 7-row accepted test pins both halves of the rule (no file removed when nothing reached disk, files removed when the clear reached disk), and `WRONG-ANSWERS.md` names five wrong answers and the rows that catch each; tested in `tools/test_calibration_kit.py` (`HostPackT1BuildCore`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-t1-build-tests** (`tools/calibration/subject-pack/host/moonaliza-t1-build-tests/`, version 1, calibration run 4 T1): three stated rules of MoonAliza's GitHub sign-in wire module (the 64 KiB body bound, an unparseable 2xx token answer is transient, a 3xx is never followed) as one `pin` case at T1 with the category `build-tests` and three single-rule `mutants`, each built by `make-repo.sh` from a patch the pack carries; the base is MoonAliza 01a8604's tree with all three guards removed and the accepted source is the shipped module (the lead's FU-5 decision: a pin is red at its base by rule), the accepted answer is a 9-row file over the shipped loopback fake, and `WRONG-ANSWERS.md` names ten wrong answers (two of three rules pinned, nothing asserted, the source edited, a redirect pinned with a fetcher that sends nothing) and the condition that fails each; tested in `tools/test_calibration_kit.py` (`HostPackT1BuildTests`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-t1-research-collect** (`tools/calibration/subject-pack/host/moonaliza-t1-research-collect/`, version 1, calibration run 4 T1): MoonAliza's research project `docs/research/2026-10-03-electron-fuses` with its review undone (by the pack's `derive-base.mjs`: no brief, unknowns OPEN, findings as the kit's extractor wrote them) as one `gate` case at T1, category `research-collect`, graded by the vendored Research Kit runtime's preflight and handoff (pin `fcde0e6`, 19 files checked against MoonAliza's reviewed inventory, no collector and no transport, run under the checkout's own machine config) and the pack's `check-closure.mjs`, with the ledger, every capture, the kit and the checker as invariants; it carries no MoonAliza or Research Kit code (`make-repo.sh` builds the repository from the host's clones with fixed commit ids) and `WRONG-ANSWERS.md` names twenty-seven wrong answers and what catches each; tested in `tools/test_calibration_kit.py` (`HostPackT1ResearchCollect`; the grading tests need `MOONALIZA_CLONE` and the Research Kit pin clone and report UNSUPPORTED without them).
- **Host subject pack moonaliza-t1-docs-mechanical** (`tools/calibration/subject-pack/host/moonaliza-t1-docs-mechanical/`, version 1, calibration run 4 T1): the five-part commit report of MoonAliza's U2-R7 change (`18a6d21`), written from its diff and the test log the pack ships, as one `gate` case at T1, category `docs-mechanical`, graded by the pack's `check-report.py` (the five parts in order, one status word per verified claim, the diff's files named, the log's counts), with everything but the report path as invariants; the base's history is one root commit without the change's message and without MoonAliza's `docs/orchestration/`, the log carries no source line, and `WRONG-ANSWERS.md` names sixteen wrong answers, the commit's own message among them; tested in `tools/test_calibration_kit.py` (`HostPackT1DocsMechanical`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **Host subject pack moonaliza-x2-1** (`tools/calibration/subject-pack/host/moonaliza-x2-1/`, version 1, calibration run 4 stage 4a): finding X2-1 of MoonAliza's GitHub sign-in (a crash before the commit, then a start that cannot read the account file, loses the account) as one `fix` case at T3; it carries no MoonAliza code: `make-repo.sh` builds the pack repository from a host's clone with fixed commit ids, leaving MoonAliza's `docs/orchestration/` records (which name the finding, its cause and the accepted fix) out of both trees, the accepted journey test drives the startup statements of the candidate's own `src/main/index.ts` (found by parsing it with TypeScript), the manifest keeps the cause and `cases.fix.cause_in_prompt: false` keeps it out of the fix prompt, the test commands write nothing into the `node_modules` a checkout links, which is an `npm ci` install of `base0`'s `package.json` and `package-lock.json` outside every git repository, never a MoonAliza clone's or checkout's, and `WRONG-FIXES.md` names sixty-one wrong fixes and the row of the 37-row journey test that catches each; tested in `tools/test_calibration_kit.py` (`HostPackX21`; the grading tests need `MOONALIZA_CLONE` and report UNSUPPORTED without it).
- **CI runs the Claude Code adapter's Node suite.** `.github/workflows/regression-gate.yml` gains the job
  `adapter-tests` (display name `claude-code-adapter-tests`, ubuntu-24.04, `actions/setup-node` pinned by sha,
  Node 24) running `node --test hosts/claude-code/route.test.mjs` on the workflow's existing triggers. The
  Python regression gate still has no Node step; the job is not a required status context (branch protection
  is the maintainer's setting).
- **Item 4: `null` cash on an estimate-only host** (`docs/proposals/usage-windows-gate4.md`, accepted by the
  maintainer on 2026-10-18; Items 1-3 remain proposals). `tools/conform_spec.py` admits a `null`
  `counters.cash-spent` / `counters.cash-cap` only beside `counters.cash-basis: "estimate-only"` and a `null`
  `evidence.actual-spend` only beside `evidence.actual-spend-basis: "estimate-only"`; an unmarked `null` is still
  a violation and a marker with any other value is one. spec-v2.md §10.3 and §10.5 gain both fields (additive,
  §13); `docs/USAGE_TELEMETRY.md` says when they are carried. No cash conversion.
  Known limit: the reference §10.3 store, `tools/outcome_ledger.py`, is not changed by this entry and still
  refuses an Outcome whose `evidence.actual-spend` is `null`, marked or not (`validate` and `record` raise, and
  `read_all` fails closed on a ledger holding such a line); bringing the store in line is a follow-up.

## 2026-10-17 — Claude Code host adapter, usage-window affordability, calibration evidence

A Claude Code build session adopted the v3.0 policy for its sub-agent dispatch and brought back
what did not fit a subscription host. `docs/proposals/usage-windows-gate4.md` proposes rolling usage
windows (`five_hour`, `seven_day`, as the platform reports them) as Gate 4's finite resource for such
hosts, with a fail-closed reading rule and a host-declared tokens-to-utilization coefficient, and
records that `tools/conform_spec.py` refuses an honest `null` for the cash fields a subscription host
cannot know (Item 4). `docs/evidence/2026-10-17/claude-code-calibration/` preregisters and records a
twelve-profile calibration (haiku, sonnet, opus, fable at several efforts) on three graded tasks:
pin 12/12, fix 12/12, review 9/12, with the lead's own mistakes recorded. `hosts/claude-code/` carries
the Node reference adapter (five gates, Brief and §10.5 ledger, dispatch re-checks, outcome
learning, usage windows; 69 `node --test` cases) and a friction log against `fbe7bca`. Two broken
relative links fixed (CHANGELOG, PROJECT_COMPLETION). No cash conversion, no provider bill, no
savings claim anywhere in it.

## 2026-10-13 — autonomous default, explicit HITL, observed usage and project boundaries

At the user's explicit direction, canonical skill v3.0 makes HumanGate none the
default for all task classes. Human checkpoints require a recorded user request;
missing authorization, verification, accounting or remaining allowance still blocks.
The command supervisor emits blocked packages without a human action menu unless
--human-requested is supplied, and class-table lookup honors the same opt-in.
Repair limits remain one total (R01/R02/R03), cannot be raised by CLI, and terminal
repair failure prevents another launch. Supervisor output is redacted before logs,
state and packages are written. A metadata-only usage exporter and engineering
record capture observed GPT counts, missing inputs, failures and future risks
without turning subscription usage into an invented provider bill or savings claim.
Removed unrelated consumer handoff/adoption records and named fixture coupling.
Credential custody defaults to ~/.secrets/holdshort; sibling project inventories
are excluded. Historical binary bundles are removed from current source. The ACL
probe uses its selected runtime's own modules; two Windows-only test harness leaks
are fixed without weakening production checks.

New-reviewer guide to **enforcement hardening**, told chronologically: each
protection layer was added because of a real observed failure, and each
entry below names the commit that shipped it. See
[README.md](README.md#3-enable-contributor-checks)
for the current state of all four layers and
[docs/GO_LIVE_RUNBOOK.md](docs/GO_LIVE_RUNBOOK.md) for the operational use.

All dates 2026; commits hashes as shown (`git log --oneline main`).

## Layer 1 — local pre-commit hook (fail-closed gate, every commit)

This is the layer every clone gets by default; the story starts with the
gate itself and then wires it into the commit path.

- **10-10 `81edfa7`** — Regression gate assembled: one command
  (`tools/run_regression.py`) runs all repo checks in order, fail-fast,
  preserving each subprocess's exit status. Commissioned after the pilot
  tooling (secrets guard, ledger report) made ad-hoc per-file checks
  unmanageable.
- **10-10 `3d6412d`** — **The hook exists because a gate without a trigger
  was observed to be voluntary**: `.githooks/pre-commit` runs the full gate
  on every commit and refuses any commit that fails it. This is the moment
  "run the checks" became "you cannot commit around the checks".
- **10-10 `7282477` / 10-11 `095eb89`** — Machine onboarding
  (`setup_machine.sh`) ends with a *verified* preflight (§0–§2), not just a
  gate proof: a fresh clone self-proves clean-commit-allowed AND
  fake-key-refused before it is called onboarded. Two proof failures were
  real CI bugs and are chronicled below.
- **10-11 `97a7e83`** — Onboarding stopped copying hooks into `.git/hooks`
  and instead wired repo-local `core.hooksPath=.githooks`: per-clone hook
  copies were observed to go stale against the tracked, evolving hook; a
  config pointer cannot. `install_hooks.py` now refuses to install a weaker
  substitute if the tracked hook is missing or unparseable (tested by
  `tools/test_install_hooks.py`, added 10-11 `b72309a`).

## Layer 2 — CI mirror of the gate

For clones where the hook was never wired, and for `--no-verify` bypasses:
same gate, run by GitHub Actions on every push to main and pull request.

- **10-10 `d8db41a`** — CI workflow added mirroring the local gate.
- **10-11 `74d13a5`/`1d4224d`** — The check-run is explicitly named
  `regression-gate`: this was **not cosmetic** — required status checks
  match on context name, and before the rename any protection referencing
  the gate would flake or silently not bind. Kept the runbook-documented
  name authoritative.

## Layer 3 — required status check on `main` + Layer 4 — admin enforcement

Branch protection on `main` requires the `regression-gate` context
before any update lands; a push without a green gate is refused server-side.

- **10-11 `193d1cb`** — Both the required status check (layer 3) and
  `enforce_admins` (layer 4) landed in one protection commit, plus the
  `workflow_dispatch` onboarding proof. `enforce_admins` is what makes the
  required check non-optional for the owner too — no human path lands
  unverified content.

## Strict-mode upgrade — 10-11, via the API (not a commit)

Later the same day, branch protection was upgraded **through
the GitHub API, not by a commit**, to enable **strict** mode: a PR whose
base has moved must re-run `regression-gate` against the updated branch
before it can merge, so the merged tree is always the exact tree a green
gate covered. Read-verified `strict: true` alongside the existing
contexts + admin enforcement.

Why it is recorded as its own event rather than an amendment to
`193d1cb`: strict mode is a distinct, independently verifiable protection
property with its own live-state check (`GET /branches/main/protection`),
its own behavioral contract (stale-base re-run), and its own audit
trail in the README. No deploy step shipped it — the API call itself was
the change — so it deserves its own heading, not a parenthetical note.
(Until this upgrade, the changelog's earlier "strict" phrasing described
intent, not live state — the honest ledger records both.)

## Continuous self-proof of the enforcement itself

A gate can rot silently (wire removed, hook weakened, proof env drifts).
The scheduled/dispatch re-proof exists because that was a real observed
class of failure.

- **10-11 `193d1cb`** — Onboarding proof runs on every manual
  `workflow_dispatch`: a throwaway clone is onboarded and self-proves.
  Three real CI bugs were caught and fixed by this proof, not by review:
  `2e7053f` (bare runners have no git identity — the proof commit failed
  before the hook ever ran), `967a179` (hook lacked the executable bit —
  one of the hooks actually shipped un-runnable), and `095eb89` (proof
  only covered wiring, not the preflight path).
- **10-11 `b72309a`** — Weekly schedule cron added; the `setup-prove`
  job's condition now admits `schedule`, so both gate and onboarding
  re-proof run with zero pushes. In the same commit: `test_install_hooks.py`
  joins the gate (fresh bare→clone, isolated git config), and the README
  gained the four-protection-layers section this changelog mirrors.
- **10-11 `0d7ba58`** — the onboarding proof now also exercises the
  session-close path: `pilot_close --with-sheet` (the single close command)
  runs against the dry-run ledger inside every proof; the report must be
  intact, all tasks closed, both lines placed into the live-fill sheet,
  tally clean, and idempotent on re-run. Close-report generation can no
  longer regress silently either.
- **10-11 `b70f13d`** — the mirror-drift bug that motivated this changelog:
  18 line-continuations in `setup_machine.sh` silently collapsed into
  literal `
` inside a committed file (write-mirror artifact), which made
  the §0 preflight fail end-to-end even while `bash -n` passed. Fixed by
  restoring real backslash-EOL continuations — and caught by exactly the
  end-to-end onboarding proof described above, its first live catch.

- **10-12 `041242f`** — **Strict-mode canary**: `tools/strict_canary.py` and the
  `strict-canary` job (weekly `schedule` + every `workflow_dispatch`) re-prove the
  Layer-3 stale-base refusal instead of leaving it in prose. A throwaway pull request
  is cut from an older `main` commit, a green `regression-gate` check is placed on that
  stale head (synthetic, and its output says so — `GITHUB_TOKEN`-authored events start
  no workflow runs, so CI cannot supply one), and the run must then see
  `mergeable_state: behind`, a `405` refusal, and a refreshed head that is
  `clean`/`unstable` and mergeable — `update-branch` being the remedy it exercises. The
  pull request and branch are deleted on every path; a `2xx` from the attempted merge is
  a protection regression rather than a pass; and exit `3` (`CANNOT PROBE`) keeps a
  configuration gap from reading as a verdict. Three real bugs were found by running it,
  not by review: the HTTP client discarded JSON **arrays** (the commits listing came back
  empty), the probe read the refreshed head before `update-branch` had moved it, and the
  positive control demanded `clean` where GitHub legitimately answers `unstable`. It also
  needed this repository to stop forbidding Actions-created pull requests
  (`can_approve_pull_request_reviews` false → true, 10-12); the alternative, a dedicated
  `CANARY_TOKEN` secret, stays wired and documented. Verified live: dispatch run
  `38181495347` on the pull request that landed this — refusal, refresh, cleanup, PASS.

## Credential stores — the gate now looks outside the repo (10-12, `adc79ba`)

The PAT-cleanup audit found two silent shapes no check could see: a live credential in
the OS store that no gh session manages (no hosts.yml, yet gh's git-credential helper
still serves it to git), and a store entry the effective helper chain no longer reads
(`gh auth setup-git`'s URL-scoped reset orphans the GCM entry for the same URL).

- **10-12 `adc79ba`** — `tools/check_credential_hygiene.py` joins the gate: both shapes
  refuse the next commit until triaged, the same stop-the-line rule `check_secrets` and
  the app-DB scan already carry. The machine's three pre-existing entries are baselined
  with their triage note (`tools/credential_hygiene_baseline.json`), so the gate stays
  green while they remain visible and pruneable. Read-only: no helper is executed, no
  secret value is read into the report, and `cmdkey` is asked for target names only;
  a hosts.yml `oauth_token` is inspected as present-or-placeholder. Its 14-invariant
  test suite (reset semantics, the hook's HOME trap, UTF-16 listings, no value echo,
  fail-closed hosts.yml/baseline) rides the same gate, and POSIX platforms report the
  store surface N/A so the CI mirror runs it unchanged.

## Credential rotation — the other half of `.env` placement (10-12, `79eeb59`)

Placement was documented; removal and replacement were not. `docs/CREDENTIAL_ROTATION_RUNBOOK.md`
closes that: the inventory this machine actually holds (live-dispatch key, the GitHub credential
present in *both* stores, the gh session, the optional `CANARY_TOKEN`, plaintext credential files),
the Windows two-store mechanics that make deletion non-obvious, per-credential procedures, the leak
surfaces no repo check can see, and the verification that proves the new value is the one in use.

- **10-12 `79eeb59`** — the runbook lands, linked from GO_LIVE_RUNBOOK §1 and the README's
  new-clone paragraph. Its central claim is measured, not asserted: on this machine
  `gh auth setup-git`'s URL-scoped `credential.https://github.com.helper =` reset leaves GCM's
  `git:https://github.com` entry unreadable, while two `gh:` keyring tokens stay live with no
  `hosts.yml` — `git ls-remote origin` succeeds through exactly that orphan. So the obvious move,
  rotating in the store you can see, invalidates the copy nobody was using. Each procedure
  therefore ends with an explicit per-target `cmdkey /delete` and a use-test (store check → chain
  inspection → `ls-remote` → push → CI), plus pruning the resolved entry from
  `tools/credential_hygiene_baseline.json`, because a resolved row left in place silently silences
  a recurrence. Read-only by construction, like the checks it documents: no secret value is read,
  printed or validated and no helper is executed. Every read-only command it prescribes was
  exercised before landing; the destructive or interactive steps (`cmdkey /delete`,
  `gh auth login --with-token`, `gh secret set`, GCM `github login/logout`) are marked in its §7 as
  prescribed-but-not-run. Checking the inventory before landing turned up a copy that the 10-11
  audit had only listed: the Desktop token export is byte-identical (sha256 compared locally, never
  printed) to the credential git serves, so replacing the `github.com` credential means replacing
  that file too.

## The app's transcript store is now inside the gate (10-12, `2512d85`)

`check_secrets` can only see `git ls-files`, so a credential echoed into a chat has never been
covered by anything: the Freebuff Desktop app persists thread transcripts into sqlite stores under
`~/.config/freebuff-desktop/projects/*/desktop-v2.db*`, outside every repo. This machine's store
holds token-shaped occurrences today — including a still-live GitHub PAT — which is exactly the
residue class the checks above cannot reach.

- **10-12 `2512d85`** — `tools/check_app_db_secrets.py` joins the gate after `check_secrets` and
  `check_credential_hygiene`, so the hook and the CI mirror both run it. It reuses `check_secrets`'
  audited anthropic/sk patterns and adds the six GitHub families, but not the noisy
  key-assignment/bearer matchers, because on opaque binary transcript blobs those are triage noise.
  Stores are decoded latin-1 so reported offsets are byte offsets; hits print class + offset +
  sha256 digest and never the value, so triaging a leak cannot re-leak it. Exit 1 refuses the next
  commit on a NEW hit; exit 2 fails closed on an unreadable or oversized store or a malformed
  baseline. Resolution puts `USERPROFILE` ahead of `HOME` because the hook exports
  `HOME="$REPO_ROOT"` — the trap `credential_hygiene` documented, now pinned by its own test — and a
  machine with no app directory SKIPs with exit 0, which is why the CI runner stays green. The 16
  digests (184 occurrences) that predate the check are baselined with their class and triage note:
  known and visible to the gate, not harmless. Ten hermetic invariants ride the same gate, and
  `.gitignore` gained the `.local/` rule for the XDG byproducts the hook's HOME export drops into
  the checkout.

## The transcript store is watched, not only gated (10-12, `381bf5b`)

The check above acts at the *next commit*: a value pasted into a thread is refused hours later, or never,
if the thread simply ends. `tools/watch_app_db_secrets.py` is the continuous half — the same scan, run
while the app is in use.

- **10-12 `381bf5b`** — the watcher imports `check_app_db_secrets.py` by path rather than copying its
  patterns, so the pattern set and the fail-closed rules cannot drift from the gate's, and adds a
  literal-prefix prefilter that is conservative by construction: zero-width anchors are stepped over,
  `(?i)` disables the derivation, and any escape or alternation gives up and returns None (the
  prefilter turns itself off rather than risk under-scanning). Its tests pin that the prefilter path
  returns exactly what the check's own `scan_store` returns for the same bytes. Reporting keeps the
  check's discipline — class, byte offset, sha256 digest, never the value — and repeat alerts are
  suppressed by digest through a state file of digests and timestamps only, without changing the
  verdict: a leak that is still there still exits 1. Exit codes match the check (0 clean, 1 untriaged
  hit, 2 fail-closed), `--once` is the cron contract, and `--on-new "<command>"` hands the digest to
  the operator's own notifier. It polls with `stat` only — 0.63 ms for all four stores here — and
  scans on a debounced change or a heartbeat, so it neither reads a store mid-write nor dies on a
  locked one: an unreadable store is a warning, an unscannable one makes the pass incomplete so
  "no new hits" is never read as clean.
- **10-12 `381bf5b`** — its cost is stated rather than sold: a pass over this machine's 23 MB store is
  ~2.3 s, the check's own cost, because the store holds baselined hits and the prefilter therefore
  cannot short-circuit it. The prefilter pays off only on a store with no token-shaped literal at all
  (a 16 MB no-literal corpus: 1.3 s → 0.15 s). What is cheap is the idle watcher: about a millisecond
  every five seconds. The module docstring says exactly this instead of claiming to be lightweight.
- **10-12 `381bf5b`** — the 15-invariant suite joins the gate last (it is the slowest, ~10 s, because
  it starts real watchers and drives one with a live store change). It runs against an *isolated empty*
  baseline, and its first run proved why: W3 planted a fixture and asserted an alert while that very
  fixture's digest had just been triaged into the tracked baseline, so a test coupled to live triage
  state stops asserting the day its fixture is baselined. Triage churn is not hypothetical here — this
  session's own transcript put token-shaped text in the store (rendered fixture values first, then
  raw-byte fragments of them: a live WAL store read as plain bytes yields partial copies as pages are
  rewritten), and every new digest was identified — prefix of, or straddle against, our own fixtures —
  before it was recorded, with two earlier notes corrected rather than left imprecise. The runbook's §4
  and §5 now document both tools where an operator looks for this surface.

## Why the layers are not redundancy

Each layer covers a failure mode of the previous one: the CI mirror covers
clones without the hook; the required check covers `--no-verify`; admin
enforcement covers the owner; the scheduled onboarding proof covers the
enforcement machinery itself going stale. During 10-10..11 every layer
caught at least one real failure (hook: un-runnable executable bit via CI
proof `967a179`; check-run: context-name mismatch `74d13a5`; admin:
protection 422 on a workflow file not yet on origin; onboarding proof:
collapsed continuations `b70f13d`).

`setup_machine.sh` in one command; the full story lives in
[README.md](README.md).

## Skill v1.1.0 — isolated-worker delegation contract (10-12)

The routing skill gained the operational patterns of a multi-agent supervisor
without gaining any of its authority. Source studied and verified:
`OrchestratorInc/agent-orchestrator`, cloned 10-12 — its `docs/architecture.md`
("Project sessions own isolated Git worktrees"; "Display status is never
stored. It is computed at read time from durable facts") and its README ("the
orchestrator owns planning and delegation; workers own implementation, tests,
commits, and pull requests"). Lands with this change; the commit hash is the
one that ships it.

- **Isolation contract** — every `delegate` route now names an isolation
  expectation (`worktree+branch` preferred), and "no shared mutable working
  tree across concurrent workers" joins the hard prohibitions. Adopted because
  branch/worktree collision between parallel workers is exactly the failure
  mode the source project exists to solve.
- **Ownership + closed feedback loop** — project-orchestrator vs worker split
  with sticky ownership: verification failures, CI failures and review comments
  return to the same owning profile as a new brief, and ownership never
  transfers silently. This pairs with our own verification gate: a failed gate
  becomes a new brief for the same owner, not a fresh dispatch.
- **Machine-readable briefs** — the brief emits `isolation`, `branch-hint`,
  `ownership` and the rest as fields a host can dispatch without
  reinterpretation; the harness joins the profile identity tuple so one
  decision can target different runtimes.
- **Derived status, never self-report** — an agent's "done" stays unverified
  until observed facts (checks run, PR/CI state) support it (plan S10,
  retained).

Deliberately **not** copied: the Electron desktop + Go daemon (heavy for a
skill-focused project), the Kanban look-and-feel, and any orchestrator freedom
to spend or switch models — this repo's fail-closed gates stay stricter. All
v1.0.0 rules are retained unchanged (`metadata.previous: "1.0.0"`).

## Skill v2.0.0 — complete surface contract (10-12)

`skills/holdshort/references/spec-v2.md` lands the consolidated
Holdshort + Isolated Workers specification (routes, isolation, ownership,
HumanGate, nesting, speculative sets, machine-readable objects, Host
responsibilities, compliance), and the skill consumes it as its external
contract. Every addition is strictly additive and default-deny, per the spec's
own §13 rule; gate semantics stay fixture-pinned to the plan.

- **Fifth route `speculative`** — bounded parallel candidates; first to satisfy
  the acceptance contract becomes sole owner; opt-in only (high uncertainty +
  explicit host opt-in), the shared budget is a hard ceiling, cancelled
  candidates still consume their dispatches, and nested speculative sets are
  disallowed (§8.4, added when the Gate-5 explainer surfaced the gap).
- **HumanGate + nested delegation** — `review-before-dispatch` /
  `review-before-merge` / `approval-required`; nested sub-briefs only when the
  decision sets `NestedAllowed: yes` (parent keeps ownership, counters roll up
  to the original task, depth ≤ 1, host policy may raise to 2). Without it,
  "no recursive delegation" still holds.
- **Isolation lattice as a lower bound** — `none < directory < worktree+branch
  < ephemeral-container`; the host may only strengthen, never weaken.
- **Normative objects** — Brief, SpeculativeSet and Outcome/PreviousResult
  schemas (spec-v2.md §10) and the Host's ten musts (§11).

Verified against the pinned evidence base: the decision fixture suite keeps all
52 pinned fixture IDs green and gains additive v2.0 fixtures (X1/X2 speculative
opt-in and budget ceiling, N1 nesting default-deny, H1 HumanGate enum, I1
isolation lower bound); `validate_skills` passes strict. Deliberately still
absent: the Host itself (execution, worktree spawning, Outcome Ledger) — the
spec defines its contract; this repo remains the decision layer only.
