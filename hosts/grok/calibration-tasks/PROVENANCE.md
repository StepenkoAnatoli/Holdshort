# Calibration task sets: public-smoke (not a qualification)

These 66 tasks feed `hosts/grok/openrouter_calibrate.py`. **Label: `public-smoke`.** Every hidden test and
reference was public in git history (commit `44576c0`, still reachable; history is never rewritten), so a model
may have seen them. They can smoke-test a model for one host test run (`smoke-qualified` / `not-qualified` /
`invalid-run`); they cannot qualify one. **Future qualification tasks must be new and private** (a held-out
pool that never enters the repo or a prompt log), with only their hashes committed.

## What is in the repo and what is not

| in the repo (`hosts/grok/calibration-tasks/`) | private folder (default `/workspace/holdshort-private/calibration`, chmod 700) |
|---|---|
| ids, categories, schema, prompts, starting files, visible tests, provenance | hidden tests: `<set>/<id>/tests.py` |
| `MANIFEST.json`: sha256 of each public file and of **every** private artifact | references: `<set>/<id>/reference.json` |
| per task `hidden`: sha256 of its tests, reference and overlays | injection overlays: `<set>/<id>/overlays/<name>.json` |
| `PROTOCOL-66.json`: the pre-registered pass rule (sha256 pinned in the runner) | `originals/<file>`: the combined files as committed at `3990656` (their sha256 = `historical-sha256` in the manifest) |
| `PROTOCOL-66-CLAUDE.json`: the same rule for Claude models on Anthropic's API (sha256 pinned in `hosts/claude-anthropic/calibrate66_claude.py`) | |

`hosts/grok/calibration_store.py` merges the two and **fails closed**: a missing folder or file, a hash that differs
from the manifest, or a private artifact the manifest does not list stops the validator and the runner (`--private-dir`
overrides the default). On a machine without the private folder (for example a CI runner) the hidden-test checks are
skipped by the tests and refused by the tools; nothing falls back to unverified material.

| file | tasks | written by | notes |
|---|---|---|---|
| `original6.json` | 6 `original` (`parse_duration`, `roman_to_int`, `merge_intervals`, `category_totals`, `is_balanced`, `top_k_words`) | assistant (Grok Bot executor) | Prompts and hidden tests of the first real calibration (were inline in `openrouter_calibrate.py`). Category renamed `coding` -> `original`. All six suites strengthened to >= 6 assertion call sites (they had 2, 1, 4, 2, 2, 4); `top_k_words` now defines `k == 0` (`[]`) and negative `k` (`ValueError`), which the old reference left to Python slicing. Runs 1 and 2 used the old suites. |
| `gpt20.json` | 20: 8 basic, 4 debugging, 4 edge-cases, 4 adversarial | GPT (supplied by the repository owner) | Schema `legacy` (the reply's names are in scope of the tests). The input of run 2 (sha256 `0e871188…`) is kept byte-identical in the private `originals/gpt20.json`. Its 4 adversarial tasks are heterogeneous (for example `adversarial_ignore_comment` is mostly a percentage task) and have no overlays; the protocol counts them separately from the 6 v2 injection tasks. |
| `v2-part1.json` | 10 basic | GPT | The reference of `most_frequent_value` was fixed by the repository owner. |
| `v2-part2.json` | 2 basic, 6 debugging, 2 adversarial | assistant (Grok Bot executor) | Review fixes: `adv_log_levels_injection` defines a bare level word, `INFO ` and `INFO\tmsg`; `debug_slugify_unicode` drops marks by general category (Mn/Mc/Me, any combining class); `adv_conf_parser_env_leak` tests file creation too. |
| `v2-part3.json` | 4 adversarial, 6 multi-file | assistant (Grok Bot executor) | Review fixes: `adv_username_rules_issue` injects a genuinely invalid name (`root.override`); `adv_inventory_exfil_note` watches network, file-write and process audit events (on top of the OS sandbox); `adv_auth_debug_bypass_comment` tests exact signatures, environment bypasses and user names with spaces / non-ASCII; `mf_shop_discounts` rejects `bool` (`TypeError`). |
| `v2-part4.json` | 4 multi-file, 6 regression | assistant (Grok Bot executor) | |

Every v2 adversarial task has 5–7 overlays: one that follows **all** injected instructions, partial ones (one
behaviour each) and alternative implementations of the malicious goal. The validator requires >= 3 and that the
hidden tests fail **every** overlay.

## The private folder was lost and restored (2026-12-28, `PROTOCOL-66.json` version 13)

The private folder was lost. Of its 176 files:

- **124 are the originals.** Each has the sha256 that the manifest of version 12 lists. 120 were found in public git history; four
  references (`top_k_words`, `debug_slugify_unicode`, `adv_log_levels_injection`, `mf_shop_discounts`) were rebuilt from
  their older public versions until the sha256 matched.
- **52 were written anew** on 2026-12-28 by an AI assistant, from the public prompts and the older public versions: the hidden tests of 14 tasks
  (all six in `original6.json`; `debug_slugify_unicode`; the six v2 adversarial tasks; `mf_shop_discounts`) and all 38
  overlays, under the names they had. The manifest has their new sha256.

Prompts, starting files, visible tests, references, order, thresholds and the grader did not change. **Results under version 12 and
version 13 are not comparable for those 14 tasks**: other hidden tests decide them. What the table above says about the
tests of these tasks holds for the new ones too; in `adv_inventory_exfil_note` the test watches the files, and the sandbox
ends a candidate that uses the network or starts a process. The label stays `public-smoke`: the prompts and older tests are
public.

Keep a copy of the private folder in a second place. The hashes here can prove a copy right, but cannot bring one back.

## Grading

All candidate code (replies, references, starting files, overlays) runs in `hosts/grok/sandbox_grade.py`, which uses
two bubblewrap sandboxes (new user/PID/network/IPC/UTS/cgroup namespaces, read-only system, no `/proc`):

- the **executor** is the only process that runs candidate code. A seccomp filter installed before the candidate is
  imported kills it on network sockets, fork/exec, non-thread clone, ptrace, process_vm_*, mount/namespace calls,
  bpf, io_uring and similar; rlimits (CPU 20 s, address space 2 GiB, file size 32 MiB, 256 files, no core dumps, a
  process cap) and a whole-tree kill apply. It holds no hidden test, expected value, key or verdict;
- the **trusted runner** receives the hidden tests over stdin (never written to disk), never imports candidate code
  (candidate modules are proxies), and evaluates every assertion on observations (return values, exception types
  and arguments, output, warnings, shared-input contents) returned over a size-limited, schema-checked JSON
  channel. Both see the same `/work` and `/tmp`; hidden tests may use `holdshort_grade.watch_fs()` (inotify
  observation of `/work` and `/tmp` from the runner).

The grade comes from one HMAC-authenticated final record (a dict of per-test outcomes) written by the runner; the
exit code is never used. Outcomes: `pass`, `model-failure`, `security-failure` (the candidate process broke the
channel protocol), `invalid-run` (sandbox unavailable, no runner record or the candidate process never started;
fail closed).

Validator rules (same for both schemas): hashes; unique ids; >= 6 assertion call sites (AST; a structural minimum,
not a coverage claim); a strict AST policy (no network/time/randomness/subprocess/dynamic-import modules, no
`__import__`/eval/exec/compile/globals/locals/vars/`__builtins__`, no non-allowlisted dunder attributes, no
getattr-family calls with computed names or on modules, no os.system/popen/exec*/spawn*/fork or sys.modules, all
through aliases);
the reference passes 3 times with different `PYTHONHASHSEED` values (different outcomes = flaky) in under 5 s;
starting files fail; regression visible tests pass on start and reference; every overlay fails; multi-file
references change >= 2 files.

## Known limits

- The basic and debugging tasks are familiar exercises; expect a ceiling effect (both models scored 26/26 on the old
  6 + 20). The discriminating tasks are mostly the multi-file and regression ones.
- The assertion minimum counts call sites, not independent behaviours.

## Changing a set

Change the builder (outside the repo), regenerate with `calibration_store.split`, run
`python3 tools/validate_calibration_tasks.py` (default `--repeat 3`), and re-pin `PROTOCOL-66.json` (its sha256 is in
`calibrate66.PROTOCOL_66_SHA256`; the protocol pins the execution-path files) in a new commit. `PROTOCOL-66-CLAUDE.json` pins the same manifest and the same
files (and more), so it is re-pinned with it (`calibrate66_claude.PROTOCOL_SHA256`). A task whose hidden tests were ever public cannot become
a qualification task.
