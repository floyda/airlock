"""A thin wrapper over the `openshell` command."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from typing import BinaryIO
from contextlib import contextmanager
from pathlib import Path

from . import owners

_PIPE_GRACE = 2  # seconds to wait for a pipe to end after openshell has exited


class SandboxError(RuntimeError):
    """A sandbox could not be created, reached or copied from."""


class OverLimit(SandboxError):
    """A command wrote more to its standard output than the caller would take."""


class SandboxTimeout(SandboxError):
    """An openshell command ran past its time limit. The output produced so far is kept."""

    def __init__(self, message: str, stdout: bytes = b"", stderr: bytes = b"") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


KEEP_ALIVE = ["tail", "-f", "/dev/null"]


def _openshell(*args: str, timeout: int = 300, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["openshell", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
            env={**os.environ, **(env or {})},
        )
    except FileNotFoundError:
        raise SandboxError("openshell is not installed") from None
    except subprocess.TimeoutExpired as exc:
        raise SandboxTimeout(
            f"openshell {' '.join(args[:2])} did not finish in {timeout}s", exc.stdout or b"", exc.stderr or b"",
        ) from None


def _checked(*args: str, timeout: int = 300, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    proc = _openshell(*args, timeout=timeout, env=env)
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()[-500:]
        raise SandboxError(f"openshell {' '.join(args[:2])} failed: {detail}")
    return proc


def _is_ready(name: str) -> bool:
    for line in _checked("sandbox", "list").stdout.decode().splitlines():
        words = line.split()
        if words and words[0] == name and words[-1] == "Ready":
            return True
    return False


def _says(current: object, wanted: object) -> bool:
    """Whether current holds everything wanted does. The gateway adds members of its own; those are ignored."""
    if isinstance(wanted, dict):
        return isinstance(current, dict) and all(key in current and _says(current[key], value) for key, value in wanted.items())
    if isinstance(wanted, list):
        return isinstance(current, list) and len(current) == len(wanted) and all(map(_says, current, wanted))
    return current == wanted


def _sync_profile(profile: Path) -> str:
    """The gateway's copy of the profile says what the file says. Returns the profile's id."""
    wanted = json.loads(profile.read_text())
    kind = wanted["id"]
    exported = _openshell("profile", "export", kind, "-o", "json")
    if exported.returncode != 0:
        _checked("profile", "import", "-f", str(profile))
        return kind
    current = json.loads(exported.stdout)
    if not _says(current, wanted):
        # An update is accepted only at the version the gateway holds now.
        with tempfile.TemporaryDirectory() as tmp:
            upload = Path(tmp) / profile.name
            upload.write_text(json.dumps(wanted | {"resource_version": current["resource_version"]}))
            _checked("profile", "update", "--file", str(upload), kind)
    return kind


def provider(name: str, *, profile: Path, credential: dict[str, str]) -> None:
    """A provider of this name exists, follows the profile file, and holds this credential.

    The credential's value travels in the environment, never on the command line. The gateway
    keeps it, encrypted, until the provider is deleted.
    """
    kind = _sync_profile(profile)
    exists = _openshell("provider", "get", name).returncode == 0
    args = ["provider", "update", name] if exists else ["provider", "create", "--name", name, "--type", kind]
    for key in credential:
        args += ["--credential", key]
    _checked(*args, env=credential)


def _create(name: str, image: str, policy: Path, env: dict[str, str], providers: Sequence[str]) -> None:
    args = ["sandbox", "create", "--name", name, "--from", image, "--policy", str(policy), "--detach", "--no-tty"]
    for key in env:
        args += ["--env-from", key]
    for each in providers:
        args += ["--provider", each]
    # Not `sleep infinity`: a worker tidying up with `pkill sleep` would kill it, and the sandbox with it.
    _checked(*args, "--", *KEEP_ALIVE, timeout=600, env=env)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if _is_ready(name):
            return
        time.sleep(1)
    raise SandboxError(f"sandbox {name} was not ready after 180s")


def state_note(name: str) -> str:
    """One line on why the sandbox is not Ready, or "" when it is Ready or its state cannot be read."""
    try:
        got = json.loads(_openshell("sandbox", "get", name, "-o", "json", timeout=30).stdout)
        phase = got["phase"]
        if phase == "Ready":
            return ""
        note = f"phase {phase}"
        if got.get("exit_code") is not None:
            note += f", exit code {got['exit_code']}"
        for each in got.get("conditions") or []:
            if each.get("status") != "True":
                note += f"; {each.get('type')} {each.get('status')} {each.get('reason')}: {each.get('message')}"
        return " ".join(note.split())
    except (SandboxError, ValueError, KeyError, AttributeError, TypeError):
        return ""


def _explained(exc: SandboxError, name: str) -> SandboxError:
    """The same error, with the sandbox's state added to its message when that says something."""
    note = state_note(name)
    if not note:
        return exc
    message = f"{exc} (sandbox {name}: {note})"
    if isinstance(exc, SandboxTimeout):
        return SandboxTimeout(message, exc.stdout, exc.stderr)
    return type(exc)(message)


def delete(name: str) -> None:
    """Best effort: never raises, so it is safe in a finally block. A failure is reported on stderr.
    A sandbox that is already gone, or that never came up, is not a failure."""
    try:
        if name not in names():
            return
    except Exception:
        pass   # could not list: try the delete anyway
    try:
        proc = _openshell("sandbox", "delete", name, timeout=120)
    except SandboxError as exc:
        print(f"could not delete sandbox {name}: {exc}", file=sys.stderr)
        return
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()[-300:]
        print(f"could not delete sandbox {name}: {detail}", file=sys.stderr)


@contextmanager
def sandbox(prefix: str, *, image: str, policy: Path, env: dict[str, str] | None = None,
            providers: Sequence[str] = (), on_name: Callable[[str], None] | None = None) -> Iterator[str]:
    """A fresh sandbox that stays up until the block ends, then is deleted whatever happened.

    The name is chosen, its owner lock taken and on_name called before the sandbox is created, so a caller can
    record the name while there is still nothing to lose. A SandboxError that leaves the block says, in its
    message, why the sandbox is not Ready (if it is not).
    """
    # OpenShell refuses names longer than 19 characters, so the prefix must leave room for "-" and four hex digits.
    name = f"{prefix}-{uuid.uuid4().hex[:4]}"
    if len(name) > 19:
        raise ValueError(f"sandbox name {name!r} is longer than OpenShell's 19-character limit")
    with owners.owned(name):
        if on_name is not None:
            on_name(name)
        try:
            _create(name, image, policy, env or {}, providers)
            yield name
        except SandboxError as exc:
            # The state is gone once the sandbox is deleted, so it is read here.
            raise _explained(exc, name) from None
        finally:
            delete(name)


def exec(name: str, argv: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess[bytes]:
    # --no-login-shell: a login profile in the sandbox must not change what runs.
    return _openshell("sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell", "--", *argv, timeout=timeout)


def stream(name: str, argv: list[str], *, on_line: Callable[[bytes], None], timeout: int = 600) -> subprocess.CompletedProcess[bytes]:
    """Like exec, but each line of standard output is handed to on_line as it arrives.

    The result's stdout is empty. A command still running after timeout seconds is a SandboxTimeout;
    only the local openshell process is ended, so the caller must end the command inside the sandbox.
    """
    args = ["openshell", "sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell", "--", *argv]
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise SandboxError("openshell is not installed") from None
    expired = threading.Event()

    def expire() -> None:
        if proc.poll() is None:
            expired.set()
            proc.kill()

    # A descendant of openshell may hold a pipe open after openshell is gone, so the readers are
    # daemon threads that close their own pipe at EOF, and nothing here waits for EOF past the grace.
    lines: queue.Queue[bytes | None] = queue.Queue()
    errors: list[bytes] = []

    def read_lines() -> None:
        with proc.stdout:
            for line in proc.stdout:
                lines.put(line)
        lines.put(None)

    def read_errors() -> None:
        with proc.stderr:
            while chunk := proc.stderr.read1(65536):
                errors.append(chunk)

    readers = [threading.Thread(target=read_lines, daemon=True), threading.Thread(target=read_errors, daemon=True)]
    timer = threading.Timer(timeout, expire)
    for each in readers:
        each.start()
    timer.start()
    exited_at: float | None = None
    try:
        while not expired.is_set():
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                if proc.poll() is None:
                    continue
                exited_at = exited_at or time.monotonic()
                if time.monotonic() - exited_at > _PIPE_GRACE:
                    break
                continue
            if line is None:
                break
            on_line(line)
        proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    readers[1].join(_PIPE_GRACE)
    if expired.is_set():
        raise SandboxTimeout(f"openshell sandbox exec did not finish in {timeout}s", b"", b"".join(errors))
    return subprocess.CompletedProcess(args, proc.returncode, b"", b"".join(errors))


def exec_to(name: str, argv: list[str], dest: BinaryIO, *, limit: int,
            timeout: int = 600) -> subprocess.CompletedProcess[bytes]:
    """Run a command with its standard output written to dest, byte for byte, and never more than limit bytes.

    When more would come, nothing past the limit is written, the local openshell process is ended and OverLimit
    is raised; so is a SandboxTimeout after timeout seconds. The result's stdout is empty. Binary output arrives
    intact: 150 MB were read this way three times, each matching its sha256 taken in the sandbox.
    """
    args = ["openshell", "sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell", "--", *argv]
    errors = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
    except FileNotFoundError:
        errors.close()
        raise SandboxError("openshell is not installed") from None
    expired = threading.Event()

    def expire() -> None:
        if proc.poll() is None:
            expired.set()
            proc.kill()

    # As in stream: a descendant of openshell may hold the pipe open after openshell is gone.
    chunks: queue.Queue[bytes | None] = queue.Queue()

    def read() -> None:
        with proc.stdout:
            while chunk := proc.stdout.read1(1 << 20):
                chunks.put(chunk)
        chunks.put(None)

    reader = threading.Thread(target=read, daemon=True)
    timer = threading.Timer(timeout, expire)
    reader.start()
    timer.start()
    written, exited_at = 0, None
    try:
        while not expired.is_set():
            try:
                chunk = chunks.get(timeout=0.1)
            except queue.Empty:
                if proc.poll() is None:
                    continue
                exited_at = exited_at or time.monotonic()
                if time.monotonic() - exited_at > _PIPE_GRACE:
                    break
                continue
            if chunk is None:
                break
            written += len(chunk)
            if written > limit:
                raise OverLimit(f"the command wrote more than {limit} bytes")
            dest.write(chunk)
        proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        errors.seek(0)
        said = errors.read()
        errors.close()
    if expired.is_set():
        raise SandboxTimeout(f"openshell sandbox exec did not finish in {timeout}s", b"", said)
    return subprocess.CompletedProcess(args, proc.returncode, b"", said)


def ready(name: str) -> bool:
    """Whether the gateway lists the sandbox as Ready. False when that cannot be read."""
    try:
        return _is_ready(name)
    except SandboxError:
        return False


def names() -> set[str]:
    """The names of all sandboxes the gateway lists."""
    found: set[str] = set()
    for line in _checked("sandbox", "list").stdout.decode().splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] != "NAME" and not line.startswith("No sandboxes"):
            found.add(words[0])
    return found


def upload(name: str, local: Path, dest: str) -> None:
    _checked("sandbox", "upload", "--no-git-ignore", name, str(local), dest)


def download(name: str, remote: str, local: Path) -> None:
    _checked("sandbox", "download", name, remote, str(local))
