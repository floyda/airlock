"""Whether the host's git is new enough for airlock. The engine and the guard run git with --no-lazy-fetch, so
that a promisor remote's settings can never make git run a command, and git learned that flag in 2.44. An older
git fails on every such command, so airlock says so once, up front, rather than run without the flag."""
from __future__ import annotations

import re
import subprocess

NEEDED = (2, 44)


def version() -> tuple[int, int] | None:
    """The host git's version as (major, minor), or None when there is no git or its answer cannot be read."""
    try:
        said = subprocess.run(["git", "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"^git version (\d+)\.(\d+)", said, re.MULTILINE)
    return (int(found[1]), int(found[2])) if found else None


def problem() -> str | None:
    """Why the host's git cannot be used, or None when it can."""
    got = version()
    if got is None:
        return "git could not be asked its version: `git --version` failed, or gave no version"
    if got < NEEDED:
        return (f"git {got[0]}.{got[1]} is too old: airlock needs git {NEEDED[0]}.{NEEDED[1]} or newer, "
                "for --no-lazy-fetch")
    return None
