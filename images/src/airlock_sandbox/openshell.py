"""A thin wrapper over the `openshell` command."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class SandboxError(RuntimeError):
    """A sandbox could not be created, reached or copied from."""


class SandboxTimeout(SandboxError):
    """An openshell command ran past its time limit. The output produced so far is kept."""

    def __init__(self, message: str, stdout: bytes = b"", stderr: bytes = b"") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr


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


def _create(name: str, image: str, policy: Path, env: dict[str, str]) -> None:
    args = ["sandbox", "create", "--name", name, "--from", image, "--policy", str(policy), "--detach", "--no-tty"]
    for key in env:
        args += ["--env-from", key]
    _checked(*args, "--", "sleep", "infinity", timeout=600, env=env)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if _is_ready(name):
            return
        time.sleep(1)
    raise SandboxError(f"sandbox {name} was not ready after 180s")


def delete(name: str) -> None:
    """Best effort: never raises, so it is safe in a finally block. A failure is reported on stderr."""
    try:
        proc = _openshell("sandbox", "delete", name, timeout=120)
    except SandboxError as exc:
        print(f"could not delete sandbox {name}: {exc}", file=sys.stderr)
        return
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()[-300:]
        print(f"could not delete sandbox {name}: {detail}", file=sys.stderr)


@contextmanager
def sandbox(prefix: str, *, image: str, policy: Path, env: dict[str, str] | None = None) -> Iterator[str]:
    """A fresh sandbox that stays up until the block ends, then is deleted whatever happened."""
    # OpenShell refuses names longer than 19 characters, so the prefix must leave room for "-" and four hex digits.
    name = f"{prefix}-{uuid.uuid4().hex[:4]}"
    if len(name) > 19:
        raise ValueError(f"sandbox name {name!r} is longer than OpenShell's 19-character limit")
    try:
        _create(name, image, policy, env or {})
        yield name
    finally:
        delete(name)


def exec(name: str, argv: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess[bytes]:
    # --no-login-shell: a login profile in the sandbox must not change what runs.
    return _openshell("sandbox", "exec", "-n", name, "--no-tty", "--no-login-shell", "--", *argv, timeout=timeout)


def upload(name: str, local: Path, dest: str) -> None:
    _checked("sandbox", "upload", "--no-git-ignore", name, str(local), dest)


def download(name: str, remote: str, local: Path) -> None:
    _checked("sandbox", "download", name, remote, str(local))
