"""Imported at start-up by a Python whose PYTHONPATH holds this directory (tools/break_test/run.sh, the "macOS-like"
step): it removes the process APIs that Python on macOS does not have, so a Linux run takes the fallback paths macOS CI
takes. Found on 2026-12-02: macOS CI failed F6 (tools/test_host_execution_failures.py) because os.waitid is missing
there, and a Linux run with os.waitid deleted reproduced it. A process started with python -E, -I or -S (the
watchdog's keeper uses -E) does not load this file and keeps these APIs, and this file shadows any other sitecustomize
later on the path; run.sh checks that it loaded and runs neutral/ as the control. This is not a macOS run: only these
three APIs differ."""
import json
import os
import signal

REMOVE = ((os, "waitid"), (os, "pidfd_open"), (signal, "pidfd_send_signal"))
for module, name in REMOVE:
    if hasattr(module, name):
        delattr(module, name)
# run.sh checks the run itself: each process that loads this file logs it, and the process run.sh started is marked by
# SHIM_ROOT, dropped here so that its children do not inherit the mark
if os.environ.get("SHIM_LOG"):
    with open(os.environ["SHIM_LOG"], "a") as log:
        log.write(json.dumps({"pid": os.getpid(), "root": os.environ.pop("SHIM_ROOT", None) == "1",
                              "still_present": [n for m, n in REMOVE if hasattr(m, n)]}) + "\n")
