Disposable marker for the strict-mode canary.

Written by tools/strict_canary.py (run 50721312051-1, nonce 39bceeaf783f53f0) on a throwaway branch that
the probe deletes before it exits when it can show the branch is
still its own; otherwise it leaves it for manual cleanup and says so.
See it on `main` and the branch
protection that requires a green `regression-gate` check in strict mode has
regressed: a stale base was allowed to merge.
