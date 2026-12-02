"""The control for tools/break_test/run.sh's macOS-like step: the same start-up change (a sitecustomize first on
PYTHONPATH, shadowing any other) without removing an API. A suite that fails with no_waitid/ and passes with this one
fails because of the removed APIs; one that fails with both fails because of the start-up change or without it."""
