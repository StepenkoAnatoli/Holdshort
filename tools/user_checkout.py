"""The user's checkout, for the checks the pre-commit hook points at it.

The stash-based pre-commit hook ran the whole gate in the user's checkout with HOME set to
it, its staged tree checked out there with the ignored files beside it. So the checks that
read data outside the committed tree resolved it from that checkout: a home directory
(tools/check_credential_hygiene.py, tools/check_app_db_secrets.py) was the checkout, and a
relative path in their environment (an app directory, a gh config directory, calibration
pack roots in tools/check_calibration_evidence.py) was taken from it. The hook now runs the
gate in a temporary worktree of the staged tree and names the user's checkout with
`--local-state-root`; tools/run_regression.py passes it to those checks as `--user-checkout`.

What the old HOME showed is split in two, and each check reads both:
  * the machine: every location where it is, resolved as in the user's checkout (adopt(),
    and anchored() for a list of paths). The working tree, untracked and ignored files
    included; locations outside the checkout are the machine's own.
  * the commit: each of those locations that lies inside the user's checkout, read at the
    same path in the committed tree (counterpart()), for each of readings(): the environment
    as it is, without USERPROFILE, and without any variable that moves a location (each at
    its default place in the home), so that no variable takes the commit's home-relative files
    out of the audit. A location outside the checkout holds nothing the commit can change.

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


def readings(moving: tuple[str, ...]) -> list[dict]:
    """The environments a check resolves the commit's locations from, after adopt(): os.environ
    itself; the same without USERPROFILE (the home is the checkout on every platform); and the
    same without USERPROFILE or any of `moving`, the variables that move a location, so each is
    at its default place in the home too."""
    now = dict(os.environ)
    return [now,
            {k: v for k, v in now.items() if k != "USERPROFILE"},
            {k: v for k, v in now.items() if k != "USERPROFILE" and k not in moving}]


def anchored(value: str | os.PathLike, checkout: Path) -> Path:
    """A path from the environment as resolved in the checkout: a relative one is taken from it."""
    path = Path(value)
    return path if path.is_absolute() else Path(checkout) / path


def counterpart(location: Path, checkout: Path, tree: Path) -> Path | None:
    """Where the committed tree holds `location`, a path as resolved for the user's checkout:
    the same path relative to `checkout`, under `tree`. None when `location` is not inside
    `checkout` (a place on the machine, which no commit changes). Inside means under the
    checkout as named, or under it once both are resolved (a link to the checkout)."""
    location, checkout = Path(location), Path(checkout)
    plain = Path(os.path.normpath(location))
    for base, candidate in ((Path(os.path.normpath(checkout)), plain),
                            (checkout.resolve(), plain),
                            (checkout.resolve(), location.resolve())):
        try:
            return Path(tree) / candidate.relative_to(base)
        except ValueError:
            continue
    return None
