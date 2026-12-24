Disposable marker for the strict-mode canary.

Written by tools/strict_canary.py (run 51558769938-1, nonce 390a804013db67ea) on a throwaway branch that
the probe deletes before it exits when it can show the branch is
still its own; otherwise it leaves it for manual cleanup and says so.
See it on `main` and the branch
protection that requires a green `regression-gate` check in strict mode has
regressed: a stale base was allowed to merge.
