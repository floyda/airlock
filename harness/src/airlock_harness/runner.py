"""Runs one scenario against a built folder."""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import itertools
import os
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from . import checkers, compare, procs, recorder, sealed
from .loader import Holdouts
from .models import Match, Scenario, Step, TwinCall

OUTPUT_LIMIT = 16 * 1024 * 1024
SEAL_FAILED = "the seal could not be applied"
CALLER_UNCHECKED = "the harness could not check who called a twin"


class Broken(str):
    """A reason that makes the scenario an error, not a fail: a checker gave no verdict."""


class Cut(str):
    """A reason that is no word of the program's own: it was ended from outside (its time limit, a signal), or could
    not be started. A busy machine can bring one about."""


@dataclass(frozen=True)
class Outcome:
    result: str
    step: int | None = None
    reason: str | None = None
    refused_calls: int = 0    # connections to a twin from processes other than the step's program; never judged
    cut: bool = field(default=False, compare=False)   # a fail whose reason is a Cut


@dataclass(frozen=True)
class Trace:
    """What notes the functions a scenario runs (trace.py), and where it puts them."""
    tracer: object
    played: object


def run_scenario(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path, *, seal: bool = False,
                 beside: bool = False, trace: Trace | None = None) -> Outcome:
    """Never raises: a fault in the harness or a twin is an "error" outcome. With seal, the program runs under a
    Landlock rule set: it can read the built folder and write its working folder, and nothing else of ours. With
    beside, other scenarios are running: a sealed program may then use no TCP port, since a port is the machine's and
    not the scenario's own."""
    try:
        return _run(scenario, holdouts, Path(build).resolve(), Path(scratch).resolve(), seal, beside, trace)
    except Exception as exc:
        return Outcome("error", None, f"harness: {type(exc).__name__}: {exc}")


def _run(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path, seal: bool, beside: bool,
         trace: Trace | None) -> Outcome:
    (scratch / "work").mkdir(parents=True)
    with recorder.Broker() as broker:
        outcome = _steps(scenario, holdouts, build, scratch, seal, beside, broker, trace)
        return dataclasses.replace(outcome, refused_calls=broker.refused)


def _steps(scenario: Scenario, holdouts: Holdouts, build: Path, scratch: Path, seal: bool, beside: bool,
           broker: recorder.Broker, trace: Trace | None) -> Outcome:
    manifest, root = holdouts.manifest, holdouts.root.resolve()
    twins_dir = scratch / "twins"
    for name, rel in manifest.twins.items():
        broker.install(twins_dir, name, root / rel, scenario.twin_env.get(name, {}))
    for index, step in enumerate(scenario.steps, start=1):
        before = {name: len(broker.calls(name)) for name in manifest.twins}
        reason = _step(step, index, holdouts, build, scratch, broker, seal, beside, trace)
        if broker.unchecked:
            return Outcome("error", index, CALLER_UNCHECKED)
        for name in manifest.twins:
            for call in broker.calls(name)[before[name]:]:
                if call["exit"] is not None and call["crashed"]:
                    return Outcome("error", index, f"twin {name} failed")
                # An unfinished call is the twin's fault only if the step ran out of time waiting;
                # a program that gives up on a slow twin and carries on has made its own choice.
                if call["exit"] is None and reason == "timed out":
                    return Outcome("error", index, f"twin {name} did not finish")
        if reason == SEAL_FAILED:
            raise sealed.Unsealable(0, "the program under test could not be sealed")
        if isinstance(reason, Broken):
            return Outcome("error", index, str(reason))
        if reason is not None:
            return Outcome("fail", index, str(reason), cut=isinstance(reason, Cut))
    return Outcome("pass")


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


def _judge(where: str, match: Match, actual: bytes, holdouts: Holdouts, folder: Path, seal: bool) -> str | None:
    """None when the match holds; otherwise why not, a Broken when a checker gave no verdict."""
    if match.kind != "check":
        why = compare.matches(match, actual, holdouts.fixtures)
        return None if why is None else f"{where}: {why}"
    root = holdouts.root.resolve()
    verdict = checkers.judge(root / holdouts.manifest.checkers[match.value], actual, hidden=root, folder=folder,
                             seal=seal, fsize=2 * OUTPUT_LIMIT)   # the program's own file-size limit
    name = match.value
    if verdict.error is not None:
        detail = verdict.error if verdict.error in ("could not be started", "timed out") else f"failed ({verdict.error})"
        return Broken(f"{where}: checker {name} {detail}")
    return None if verdict.held else f"{where}: checker {name} said no"


def _step(
    step: Step, index: int, holdouts: Holdouts, build: Path, scratch: Path, broker: recorder.Broker, seal: bool,
    beside: bool, trace: Trace | None = None,
) -> str | None:
    manifest, fixtures = holdouts.manifest, holdouts.fixtures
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

    env = {"PATH": sealed.search_path(), "HOME": str(work), "LANG": "C.UTF-8",
           "TMPDIR": str(work)}
    env.update({key: fill(value) for key, value in step.env.items()})
    before = {name: len(broker.calls(name)) for name in manifest.twins}
    # The launcher reports on this pipe if it could not seal itself or start the program; a program that
    # starts never sees it.
    status_read, status_write = os.pipe()
    # The broker listens on a path, not an abstract name (Landlock refuses those), in a folder the program may read.
    twins_read = [twins_dir, Path(broker.address).parent] if twins_dir.is_dir() else []
    program, read, write = [str(entry), *map(fill, step.args)], [build, *twins_read], [work]
    if trace is not None:
        traced = trace.tracer.folder(scratch, index)
        env, program = trace.tracer.env(env, traced), trace.tracer.command(program)
        read, write = [*read, *trace.tracer.reads()], [*write, traced]
    argv = sealed.command(program, read=read, write=write, seal=seal,
                          fsize=2 * OUTPUT_LIMIT, status_fd=status_write, tcp=not beside)
    with (_create(scratch, f"stdout-{index}") as out, _create(scratch, f"stderr-{index}") as err,
          tempfile.TemporaryFile() as given):
        # Standard input from a file, not a pipe, so nothing need be fed to the program while it runs.
        given.write(step.stdin.encode())
        given.seek(0)
        # The broker answers only this program and what it starts. A call it makes before Popen returns its pid
        # waits for the pid; until the step begins, and once it has ended, every call is refused.
        broker.begin_step()
        try:
            proc = subprocess.Popen(argv, cwd=work, env=env, stdin=given, stdout=out, stderr=err,
                                    start_new_session=True, pass_fds=[status_write])
        except OSError:
            broker.end_step()
            os.close(status_read)
            os.close(status_write)
            return Cut(f"entry point {step.run} could not be started")
        # The launcher, which becomes the program when it execs. The broker checks it by its pid, which stays its
        # own until it is reaped; so it is waited for without being reaped, and reaped only after end_step.
        broker.program_started(proc)
        os.close(status_write)
        try:
            deadline = time.monotonic() + step.timeout
            while not (finished := recorder.ended(proc.pid)) and time.monotonic() < deadline:
                time.sleep(0.01)
            timed_out = not finished
        finally:
            broker.end_step()
            # Then kill the whole group, so children the program left behind go too, and reap the program.
            procs.kill_tree(proc)
        if trace is not None:
            ran = trace.tracer.take(traced)
            trace.played.exits.append(proc.returncode)
            trace.played.ran = None if ran is None or trace.played.ran is None else trace.played.ran | ran
        with os.fdopen(status_read, "rb") as status:
            os.set_blocking(status.fileno(), False)   # a child the program left may still hold the other end
            failed = status.read(1) or b""
        if failed == b"s":
            return SEAL_FAILED
        if failed == b"x":
            return Cut(f"entry point {step.run} could not be started")
        if max(os.fstat(out.fileno()).st_size, os.fstat(err.fileno()).st_size) > OUTPUT_LIMIT:
            return "output too large"
        if timed_out:
            return Cut("timed out")
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    if step.save_stdout is not None:
        with _create(work, step.save_stdout) as saved:
            saved.write(stdout)

    calls = {name: broker.calls(name)[before[name]:] for name in step.expect.twin_calls}
    why = _unmet(step, index, proc.returncode, stdout, stderr, calls, holdouts, scratch, seal)
    return Cut(why) if why is not None and proc.returncode < 0 and not isinstance(why, Broken) else why


def _unmet(
    step: Step, index: int, returncode: int, stdout: bytes, stderr: bytes, calls: dict[str, list[dict]],
    holdouts: Holdouts, scratch: Path, seal: bool,
) -> str | None:
    """Why what the program left behind is not what the step expects, or None when it is."""
    work, expect = scratch / "work", step.expect
    if expect.exit is not None and returncode != expect.exit:
        return f"exit status {returncode}, expected {expect.exit}"
    # A checker's own folder, one for each match of the step: beside the program's, never inside it.
    folders = (scratch / f"check-{index}-{number}" for number in itertools.count(1))
    for label, match, actual in (("stdout", expect.stdout, stdout), ("stderr", expect.stderr, stderr)):
        if match is not None and (why := _judge(label, match, actual, holdouts, next(folders), seal)):
            return why
    for name, match in expect.files.items():
        got = _read(work, name)
        if isinstance(got, str):
            return f"file {name}: {got}"
        if why := _judge(f"file {name}", match, got, holdouts, next(folders), seal):
            return why
    for name, expected in expect.twin_calls.items():
        if why := _calls_differ(expected, calls[name]):
            return f"twin {name}: {why}"
    return None
