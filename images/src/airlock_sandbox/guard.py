"""Keeps a secret from leaving the host in a worker's output or repo."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import openshell


def redact(data: bytes, secret: str) -> bytes:
    """The data with every copy of the secret replaced."""
    return data.replace(secret.encode(), b"<redacted>") if secret else data


def scan_repo(root: Path, secret: str) -> str | None:
    """Why the repo must not leave the host, or None if the secret appears nowhere in it.

    Checks path names, file contents, symlink targets and git objects (loose and packed).
    Encoded copies (base64, gzip, a secret split across files) are not detected; that is
    accepted for this piece. Any failure to check git counts as a hit.
    """
    for path in root.rglob("*"):
        if secret in str(path.relative_to(root)):
            return "the token is in a path name"
        if path.is_symlink():
            if secret in os.readlink(path):
                return "the token is in a symlink target"
        elif path.is_file() and secret.encode() in path.read_bytes():
            return "the token is in a file's contents"
    if (root / ".git").exists():
        try:
            listing = subprocess.run(
                ["git", "-C", str(root), "cat-file", "--batch-all-objects", "--batch"],
                capture_output=True, check=False,
            )
        except OSError:
            return "the git objects could not be checked"
        if listing.returncode != 0:
            return "the git objects could not be checked"
        if secret.encode() in listing.stdout:
            return "the token is in a git object"
    return None


def without(exc: openshell.SandboxError, secret: str) -> openshell.SandboxError:
    """The same error with the secret gone from its message and any output it carries."""
    message = redact(str(exc).encode(), secret).decode()
    if isinstance(exc, openshell.SandboxTimeout):
        return openshell.SandboxTimeout(message, redact(exc.stdout, secret), redact(exc.stderr, secret))
    return type(exc)(message)
