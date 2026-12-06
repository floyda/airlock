"""Keeps a secret from leaving the host in a worker's output or repo."""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

from . import openshell

# Git on the host, as the guard runs it: no hooks, no file-system monitor, no protocol but a local file, and no
# lazy fetch, which would run whatever command a promisor remote's settings name. It is only ever run in a
# repository the host made itself; a worker's own settings are never read.
GIT = ["git", "--no-lazy-fetch", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
       "-c", "protocol.allow=never", "-c", "protocol.file.allow=always", "-c", "gc.auto=0"]
CHUNK = 1 << 16
SCAN_LIMIT = 600   # seconds a scan of git objects may take; one that takes longer counts as a hit
# The most git may allocate at once, as on the engine's side (gitio.ALLOC_LIMIT): a delta's result is built whole
# in memory, so an object a few bytes long in the pack can ask for gigabytes. Past it git fails, which is a hit.
ALLOC_LIMIT = "600m"


def redact(data: bytes, secret: str) -> bytes:
    """The data with every copy of the secret replaced."""
    return data.replace(secret.encode(), b"<redacted>") if secret else data


def _found(chunks: Iterable[bytes], needle: bytes) -> bool:
    """Whether the needle is in the stream, read a chunk at a time; a copy split between two chunks is found."""
    tail = b""
    for chunk in chunks:
        if needle in tail + chunk:
            return True
        tail = (tail + chunk)[-(len(needle) - 1):] if len(needle) > 1 else b""
    return False


def _read(stream: BinaryIO) -> Iterable[bytes]:
    while chunk := stream.read(CHUNK):
        yield chunk


class _Unreadable(Exception):
    """cat-file could not give an object: it is missing or damaged."""


def _batch(stream: BinaryIO) -> Iterator[bytes]:
    """What `git cat-file --batch` prints, a chunk at a time: each object's header line, then its contents. An
    object it reports missing, or a header that is not one, is _Unreadable."""
    while header := stream.readline(256):
        words = header.split()
        if len(words) != 3 or not header.endswith(b"\n") or not words[2].isdigit():
            raise _Unreadable(header[:100])
        yield header
        left = int(words[2]) + 1   # the contents, then a line break
        while left:
            chunk = stream.read(min(CHUNK, left))
            if not chunk:
                raise _Unreadable(b"cut short")
            left -= len(chunk)
            yield chunk


def _objects_hold(commands: list[list[str]], secret: str, *, cwd: Path, env: dict[str, str] | None = None) -> str | None:
    """Run a pipeline of git commands, the last printing objects, and read its output as a stream. Why the secret
    must not leave, or None when it is not there. Any failure, and a scan past SCAN_LIMIT, counts as a hit."""
    procs: list[subprocess.Popen[bytes]] = []
    try:
        for command in commands:
            procs.append(subprocess.Popen(command, cwd=cwd, env={**os.environ, "GIT_ALLOC_LIMIT": ALLOC_LIMIT, **(env or {})},
                                          stdin=procs[-1].stdout if procs else subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
            if len(procs) > 1:
                procs[-2].stdout.close()   # the next command holds it now
    except OSError:
        for proc in procs:
            proc.kill()
        return "the git objects could not be checked"
    timer = threading.Timer(SCAN_LIMIT, lambda: [proc.kill() for proc in procs])
    timer.start()
    try:
        with procs[-1].stdout as out:
            hit = _found(_batch(out), secret.encode())
    except _Unreadable:
        hit = None
    finally:
        timer.cancel()
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    if hit:
        return "the token is in a git object"
    if hit is None or any(proc.returncode != 0 for proc in procs):
        return "the git objects could not be checked"
    return None


def scan_commits(clone: Path, before: str, after: str, secret: str) -> str | None:
    """Why the commits after brings beyond before must not leave the host, or None if the secret is in none of
    their objects: commit messages, trees (so every entry's name) and file contents, read as a stream.

    clone is the host's own repository, into which the commits were fetched; nothing of the worker's is run.
    Encoded copies are not detected, as in scan_repo. Any failure to check counts as a hit."""
    listing = [*GIT, "rev-list", "--objects", "--no-object-names", f"{before}..{after}", "--"]
    return _objects_hold([listing, [*GIT, "cat-file", "--batch"]], secret, cwd=clone)


def scan_repo(root: Path, secret: str) -> str | None:
    """Why the repo must not leave the host, or None if the secret appears nowhere in it.

    Checks path names, file contents, symlink targets and git objects (loose and packed). Encoded copies (base64,
    gzip, a secret split across files) are not detected; that is accepted for this piece. Any failure to check git
    counts as a hit. Files are read a chunk at a time. git is never run in the copied repository, whose settings
    are the worker's: its object folder is read by a repository the host makes for the purpose.
    """
    needle = secret.encode()
    for path in root.rglob("*"):
        if secret in str(path.relative_to(root)):
            return "the token is in a path name"
        if path.is_symlink():
            if secret in os.readlink(path):
                return "the token is in a symlink target"
        elif path.is_file():
            with open(path, "rb") as each:
                if _found(_read(each), needle):
                    return "the token is in a file's contents"
    store = root / ".git" / "objects"
    if (root / ".git").exists():
        if store.is_symlink() or not store.is_dir():
            return "the git objects could not be checked"
        with tempfile.TemporaryDirectory() as tmp:
            made = subprocess.run([*GIT, "init", "-q", "--bare", tmp], capture_output=True, stdin=subprocess.DEVNULL)
            if made.returncode != 0:
                return "the git objects could not be checked"
            return _objects_hold([[*GIT, "cat-file", "--batch-all-objects", "--batch"]], secret, cwd=Path(tmp),
                                 env={"GIT_DIR": tmp, "GIT_OBJECT_DIRECTORY": str(store)})
    return None


def without(exc: openshell.SandboxError, secret: str) -> openshell.SandboxError:
    """The same error with the secret gone from its message and any output it carries."""
    message = redact(str(exc).encode(), secret).decode()
    if isinstance(exc, openshell.SandboxTimeout):
        return openshell.SandboxTimeout(message, redact(exc.stdout, secret), redact(exc.stderr, secret))
    return type(exc)(message)
