"""Runs a hidden checker: an owner's program that says whether some bytes hold a property.

A checker gets the bytes on standard input and no arguments, and answers with its exit status: 0 holds, 1 does
not. Anything else (another status, a signal, a failure to start, the time limit) is no verdict at all, and
the scenario is an error, never a pass. It runs through the same launcher as the program under test: sealed,
it may read the system folders and the hidden tests, and write only a fresh folder of its own, which is also its
working folder, HOME and TMPDIR. What it prints is never read.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import procs, recorder, sealed

TIMEOUT = 60


@dataclass(frozen=True)
class Verdict:
    held: bool
    error: str | None = None   # why the checker gave no verdict; never its own words


def judge(program: Path, data: bytes, *, hidden: Path, folder: Path, seal: bool, fsize: int) -> Verdict:
    """Runs program on data, with fsize as its file-size limit. folder must not exist: it is made for this run
    alone and removed after it, whatever the checker left in it. Raises sealed.Unsealable when a seal was asked
    for and could not be applied: it never runs unsealed then."""
    folder.mkdir(mode=0o700)
    try:
        return _run(Path(program), data, Path(hidden), folder.resolve(), seal, fsize)
    finally:
        _remove(folder)


def _remove(folder: Path) -> None:
    """Removes the folder, opening up any folder the checker made unreadable first. Raises if it cannot: a folder
    that may hold copies of hidden files is never left behind unseen."""
    os.chmod(folder, 0o700)
    for top, dirs, _ in os.walk(folder):   # top down: each folder is opened up before it is walked into
        for name in dirs:
            path = os.path.join(top, name)
            if not os.path.islink(path):
                os.chmod(path, 0o700)
    shutil.rmtree(folder)


def _run(program: Path, data: bytes, hidden: Path, folder: Path, seal: bool, fsize: int) -> Verdict:
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(folder), "LANG": "C.UTF-8",
           "TMPDIR": str(folder)}
    # The input from a file outside any folder the program under test had, so nothing need be fed while it runs.
    with tempfile.TemporaryFile() as given:
        given.write(data)
        given.seek(0)
        status_read, status_write = os.pipe()
        argv = sealed.command([str(program)], read=[hidden], write=[folder], seal=seal, fsize=fsize,
                              status_fd=status_write)
        try:
            proc = subprocess.Popen(argv, cwd=folder, env=env, stdin=given, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=[status_write])
        except OSError:
            os.close(status_read)
            return Verdict(False, "could not be started")
        finally:
            os.close(status_write)
        try:
            # Waited for without being reaped, so its group id stays its own until the group is killed.
            deadline = time.monotonic() + TIMEOUT
            while not (finished := recorder.ended(proc.pid)) and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            procs.kill_tree(proc)   # its whole group, so nothing it started outlives it; this reaps it
        code = proc.returncode if finished else None
    with os.fdopen(status_read, "rb") as status:
        os.set_blocking(status.fileno(), False)
        failed = status.read(1) or b""
    if failed == b"s":
        raise sealed.Unsealable(0, "a checker could not be sealed")
    if failed == b"x":
        return Verdict(False, "could not be started")
    if code is None:
        return Verdict(False, "timed out")
    if code in (0, 1):
        return Verdict(code == 0)
    return Verdict(False, f"signal {-code}" if code < 0 else f"exit status {code}")
