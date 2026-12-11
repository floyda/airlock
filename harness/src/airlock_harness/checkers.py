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
from dataclasses import dataclass
from pathlib import Path

from . import procs, sealed

TIMEOUT = 60
OUTPUT_LIMIT = 16 * 1024 * 1024   # the file-size limit is twice this, as for the program under test


@dataclass(frozen=True)
class Verdict:
    held: bool
    error: str | None = None   # why the checker gave no verdict; never its own words


def judge(program: Path, data: bytes, *, hidden: Path, folder: Path, seal: bool) -> Verdict:
    """Runs program on data. folder must not exist: it is made for this run alone and removed after it.
    Raises sealed.Unsealable when a seal was asked for and could not be applied: it never runs unsealed then."""
    folder.mkdir(mode=0o700)
    try:
        return _run(Path(program), data, Path(hidden), folder.resolve(), seal)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _run(program: Path, data: bytes, hidden: Path, folder: Path, seal: bool) -> Verdict:
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(folder), "LANG": "C.UTF-8",
           "TMPDIR": str(folder)}
    status_read, status_write = os.pipe()
    argv = sealed.command([str(program)], read=[hidden], write=[folder], seal=seal, fsize=2 * OUTPUT_LIMIT,
                          status_fd=status_write)
    # The input from a file outside any folder the program under test had, so nothing need be fed while it runs.
    with tempfile.TemporaryFile() as given:
        given.write(data)
        given.seek(0)
        try:
            proc = subprocess.Popen(argv, cwd=folder, env=env, stdin=given, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=[status_write])
        except OSError:
            os.close(status_read)
            return Verdict(False, "could not be started")
        finally:
            os.close(status_write)
        try:
            code = proc.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            procs.kill_tree(proc)   # its whole group, so nothing it started outlives it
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
