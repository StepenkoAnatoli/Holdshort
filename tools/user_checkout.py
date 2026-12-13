"""The user's checkout as a home, for the checks the pre-commit hook points at it.

The stash-based pre-commit hook ran the whole gate in the user's checkout with HOME set to
it, so the checks that audit a home directory (tools/check_credential_hygiene.py,
tools/check_app_db_secrets.py) audited that checkout, and resolved relative paths in their
environment from it. The hook now runs the gate in a temporary worktree of the staged tree
and names the user's checkout with `--local-state-root`; tools/run_regression.py passes it
to those checks as `--user-checkout`.

adopt() makes the checkout the home inside the running check, after Python has started:
the interpreter's own setup (sys.path, the user site directory, the bytecode cache, which
macOS's python3 derives from HOME) keeps the environment the check was started with, as
for every other check of the gate, and only what the check itself reads (HOME, and the
paths named) changes. A git the check then starts reads the same environment, so the
check runs git as `git -C <checkout>` where git config is meant (see
check_credential_hygiene.py).
"""
from __future__ import annotations

import os
from pathlib import Path


def adopt(checkout: Path, relative_from_checkout: tuple[str, ...]) -> None:
    """HOME=checkout, and each relative path among `relative_from_checkout` taken from it,
    as when the check ran in that checkout. An empty or unset variable is left as it is.
    Raises ValueError, changing nothing, unless `checkout` is an absolute path to a directory."""
    checkout = Path(checkout)
    if not checkout.is_absolute() or not checkout.is_dir():
        raise ValueError(f"--user-checkout {str(checkout)!r} is not an absolute path to a directory")
    os.environ["HOME"] = str(checkout)
    for name in relative_from_checkout:
        value = os.environ.get(name)
        if value and not os.path.isabs(value):
            os.environ[name] = str(checkout / value)
