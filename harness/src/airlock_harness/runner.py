"""Runs one scenario against a built folder."""
from __future__ import annotations

import contextlib
import errno
import os
import resource
import shutil
import signal
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from . import compare, recorder
from .loader import Holdouts
from .models import Manifest, Scenario, Step, TwinCall

OUTPUT_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class Outcome:
    result: str
    step: int | None = None
    reason: str | None = None


def run_scenario(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path) -> Outcome:
    """Never raises: a fault in the harness or a twin is an "error" outcome."""
    try:
        return _run(scenario, holdouts, Path(build).resolve(), Path(scratch).resolve())
    except Exception as exc:
        return Outcome("error", None, f"harness: {type(exc).__name__}: {exc}")


def _run(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path) -> Outcome:
    manifest, root = holdouts.manifest, holdouts.root.resolve()
    twins_dir = scratch / "twins"
    (scratch / "work").mkdir(parents=True)
    for name, rel in manifest.twins.items():
        recorder.install(twins_dir, name, root / rel, scenario.twin_env.get(name, {}))
    for index, step in enumerate(scenario.steps, start=1):
        before = {name: len(recorder.calls(twins_dir, name)) for name in manifest.twins}
        reason = _step(step, index, manifest, holdouts.fixtures, build, scratch)
        for name in manifest.twins:
            for call in recorder.calls(twins_dir, name)[before[name]:]:
                if call["exit"] is not None and call["crashed"]:
                    return Outcome("error", index, f"twin {name} failed")
                # An unfinished call is the twin's fault only if the step ran out of time waiting;
                # a program that gives up on a slow twin and carries on has made its own choice.
                if call["exit"] is None and reason == "timed out":
                    return Outcome("error", index, f"twin {name} did not finish")
        if reason is not None:
            return Outcome("fail", index, reason)
    return Outcome("pass")


def _limit_output() -> None:
    # The kernel stops any file the program writes at twice the limit, so endless
    # output ends the program early; the size check below then reports it.
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * OUTPUT_LIMIT, 2 * OUTPUT_LIMIT))


FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# What opening something that is not a regular file can give: a link, a socket, a file used as a folder.
NOT_REGULAR = {errno.ELOOP, errno.ENOTDIR, errno.ENXIO, errno.EOPNOTSUPP}


def _folder(top: Path, rel: str, make: bool) -> tuple[int, str]:
    """Opens the folder that holds top/rel without following any link, and returns it with the last name.
    With make, missing folders are created and anything else in their way is removed."""
    *folders, name = PurePosixPath(rel).parts
    fd = os.open(top, FOLDER)
    try:
        for part in folders:
            if make:
                _clear(fd, part, keep_folder=True)
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            inner = os.open(part, FOLDER, dir_fd=fd)
            os.close(fd)
            fd = inner
    except BaseException:
        os.close(fd)
        raise
    return fd, name


def _clear(folder: int, name: str, keep_folder: bool = False) -> None:
    try:
        mode = os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(mode):
        os.unlink(name, dir_fd=folder)
    elif not keep_folder:
        shutil.rmtree(name, dir_fd=folder)


def _create(top: Path, rel: str) -> BinaryIO:
    """A new, empty regular file at top/rel, open for reading and writing.
    Whatever the program left at that name (a link, a FIFO, a folder) is removed first."""
    folder, name = _folder(top, rel, make=True)
    try:
        _clear(folder, name)
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=folder)
    finally:
        os.close(folder)
    return os.fdopen(fd, "w+b")


def _read(top: Path, rel: str) -> bytes | str:
    """The bytes of the regular file at top/rel, or why there are none. Never follows a link."""
    try:
        folder, name = _folder(top, rel, make=False)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
    except FileNotFoundError:
        return "missing"
    except PermissionError:
        return "cannot be read"
    except OSError as exc:
        if exc.errno in NOT_REGULAR:
            return "is not a regular file"
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return "is not a regular file"
    with os.fdopen(fd, "rb") as file:
        data = file.read(OUTPUT_LIMIT + 1)
    return "too large" if len(data) > OUTPUT_LIMIT else data


def _calls_differ(expected: list[TwinCall], got: list[dict]) -> str | None:
    if len(got) != len(expected):
        return f"received {len(got)} calls, expected {len(expected)}"
    for number, (want, call) in enumerate(zip(expected, got), start=1):
        if want.args is not None and want.args != call["args"]:
            return f"call {number}: arguments differ"
        if want.stdin is not None and want.stdin.encode() != call["stdin"]:
            return f"call {number}: input differs"
    return None


def _step(
    step: Step, index: int, manifest: Manifest, fixtures: dict[str, bytes], build: Path, scratch: Path,
) -> str | None:
    work, twins_dir = scratch / "work", scratch / "twins"
    entry = build / manifest.entry_points[step.run]
    if not entry.is_file() or not os.access(entry, os.X_OK):
        return f"entry point {step.run} is missing or not executable"
    for name, fixture in step.files.items():
        with _create(work, name) as dest:
            dest.write(fixtures[fixture])

    def fill(text: str) -> str:
        text = text.replace("{work}", str(work))
        for name in manifest.twins:
            text = text.replace("{twin:%s}" % name, str(twins_dir / name))
        return text

    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(work), "LANG": "C.UTF-8"}
    env.update({key: fill(value) for key, value in step.env.items()})
    before = {name: len(recorder.calls(twins_dir, name)) for name in manifest.twins}
    with _create(scratch, f"stdout-{index}") as out, _create(scratch, f"stderr-{index}") as err:
        try:
            proc = subprocess.Popen(
                [str(entry), *map(fill, step.args)], cwd=work, env=env,
                stdin=subprocess.PIPE, stdout=out, stderr=err,
                start_new_session=True, preexec_fn=_limit_output,
            )
        except OSError:
            return f"entry point {step.run} could not be started"
        try:
            proc.communicate(step.stdin.encode(), timeout=step.timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # Kill the whole group, so children the program left behind go too.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
        if max(os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size) > OUTPUT_LIMIT:
            return "output too large"
        if timed_out:
            return "timed out"
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    if step.save_stdout is not None:
        with _create(work, step.save_stdout) as saved:
            saved.write(stdout)

    expect = step.expect
    if expect.exit is not None and proc.returncode != expect.exit:
        return f"exit status {proc.returncode}, expected {expect.exit}"
    for label, match, actual in (("stdout", expect.stdout, stdout), ("stderr", expect.stderr, stderr)):
        if match is not None and (why := compare.matches(match, actual, fixtures)):
            return f"{label}: {why}"
    for name, match in expect.files.items():
        got = _read(work, name)
        if isinstance(got, str):
            return f"file {name}: {got}"
        if why := compare.matches(match, got, fixtures):
            return f"file {name}: {why}"
    for name, expected in expect.twin_calls.items():
        if why := _calls_differ(expected, recorder.calls(twins_dir, name)[before[name]:]):
            return f"twin {name}: {why}"
    return None
