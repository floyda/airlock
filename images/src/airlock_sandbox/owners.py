"""Who owns a sandbox. Each sandbox airlock creates has a lock file, held by the process that created it for
as long as the sandbox should live. The system drops the lock when that process dies, however it dies, so a
sandbox whose lock nobody holds is a stray that anyone may delete."""
from __future__ import annotations

import fcntl
import os
import re
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

PREFIX = "airlock-"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,18}")   # what OpenShell accepts as a sandbox name


def folder() -> Path:
    state = os.environ.get("AIRLOCK_STATE")
    return (Path(state) if state else Path.home() / ".local" / "state" / "airlock") / "owners"


@contextmanager
def owned(name: str) -> Iterator[None]:
    """Hold the sandbox's owner lock for the length of the block."""
    if not NAME.fullmatch(name):
        raise ValueError(f"not a sandbox name: {name!r}")
    folder().mkdir(parents=True, exist_ok=True)
    path = folder() / name
    with open(path, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)


def _held(name: str) -> tuple[bool, OSError | None]:
    """Whether the sandbox's lock is held, and the error when that could not be told. Only a missing owner file
    means nobody owns it; any other trouble counts as owned, so that it never leads to a deletion."""
    if not NAME.fullmatch(name):
        return False, None
    try:
        handle = open(folder() / name, "rb")
    except FileNotFoundError:
        return False, None
    except OSError as exc:
        return True, exc
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True, None
        except OSError as exc:
            return True, exc
        return False, None


def is_owned(name: str) -> bool:
    """Whether a live process holds the sandbox's lock. Creates nothing; holds the lock only for the moment it asks."""
    return _held(name)[0]


def strays(names: Iterable[str]) -> list[str]:
    """The airlock sandboxes among names that no live process owns. One whose owner file cannot be checked is
    left alone, and a line on stderr says why."""
    found = []
    for name in sorted(names):
        if not (name.startswith(PREFIX) and NAME.fullmatch(name)):
            continue
        owned_, error = _held(name)
        if error is not None:
            print(f"not sweeping sandbox {name}: its owner file cannot be checked ({type(error).__name__}: {error})",
                  file=sys.stderr)
        if not owned_:
            found.append(name)
    return found
