#!/usr/bin/env python3
"""Run every check of a checkout's regression gate without stopping at the first failure (tools/run_regression.py
stops there), each in its own log, and print the set of failing checks.

usage: allchecks.py CHECKOUT OUT_DIR
The gate's checks and environment are the checkout's own (run_regression.CHECKS and check_env()), so a pull request
is tested against the gate it ships; its checks name sys.executable, so they run on the Python that runs this script.
Exit 0 always; the caller compares the printed set with the expected one.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    repo, out = Path(argv[0]).resolve(), Path(argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("run_regression", repo / "tools" / "run_regression.py")
    rr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rr)
    env, failing = rr.check_env(), []
    for i, (name, cmd) in enumerate(rr.CHECKS):
        with open(out / f"{i:02d}-{name}.log", "wb") as log:
            try:
                rc = subprocess.run(cmd, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1800).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
        if rc != 0:
            failing.append(f"{i:02d}-{name}")
    print("FAILING:", " ".join(failing) if failing else "none")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
