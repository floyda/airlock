"""Copies folders into and out of a sandbox, as one archive each way."""
from __future__ import annotations

import shutil
import tarfile
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from . import openshell
from .openshell import SandboxError

UNPACK = 'tar -xf "$(find "$1" -type f | head -n 1)" -C "$2" && rm -rf "$1"'
PACK = 'mkdir -p "$1" && tar -cf "$1/out.tar" -C "$2" .'
MOVE = 'mv "$(find "$1" -type f | head -n 1)" "$2" && rm -rf "$1"'
# $1 a file, $2 the most bytes to send. Only a regular file is read, and never past the limit.
STREAM = '[ -f "$1" ] && [ ! -L "$1" ] && exec head -c "$2" "$1"'


def _must(proc, what: str) -> None:
    if proc.returncode != 0:
        raise SandboxError(f"{what} failed: {proc.stderr.decode(errors='replace').strip()[-300:]}")


def push_dir(name: str, local: Path, dest: str) -> None:
    """The contents of local appear in dest inside the sandbox."""
    tag = uuid.uuid4().hex[:8]
    stage = f"/tmp/airlock-in-{tag}"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / f"{tag}.tar"
        with tarfile.open(archive, "w") as tar:
            tar.add(local, arcname=".")
        _must(openshell.exec(name, ["mkdir", "-p", stage, dest]), f"creating {dest}")
        # Upload to a path that does not exist yet: the archive lands either at it or inside it.
        openshell.upload(name, archive, f"{stage}/in")
    _must(openshell.exec(name, ["sh", "-c", UNPACK, "sh", stage, dest]), f"unpacking into {dest}")


def pull_dir(name: str, remote: str, local: Path) -> None:
    """The contents of remote, inside the sandbox, appear in local."""
    # OpenShell only downloads from under /sandbox.
    stage = f"/sandbox/.airlock-out-{uuid.uuid4().hex[:8]}"
    _must(openshell.exec(name, ["sh", "-c", PACK, "sh", stage, remote]), f"packing {remote}")
    with tempfile.TemporaryDirectory() as tmp:
        openshell.download(name, f"{stage}/out.tar", Path(tmp) / "dl")
        # As in pull_file: what came back is checked, and a link in it is never followed.
        landed = sorted(Path(tmp).rglob("*"))
        found = [] if any(p.is_symlink() for p in landed) else [p for p in landed if p.is_file() and tarfile.is_tarfile(p)]
        if not found:
            raise SandboxError(f"nothing came back from {remote}")
        local.mkdir(parents=True, exist_ok=True)
        try:
            with tarfile.open(found[0]) as tar:
                # The archive was made by untrusted code: the "data" filter refuses
                # absolute paths, links out of the folder and device files.
                tar.extractall(local, filter="data")
        except tarfile.TarError as exc:
            # Members before the refused one may already be extracted: callers pull into a temporary folder.
            raise SandboxError(f"unpacking {remote} failed: {exc}") from exc


def push_file(name: str, local: Path, dest: str) -> None:
    """One file appears at dest inside the sandbox, byte for byte."""
    stage = f"/tmp/airlock-in-{uuid.uuid4().hex[:8]}"
    _must(openshell.exec(name, ["mkdir", "-p", stage, str(PurePosixPath(dest).parent)]), f"creating a place for {dest}")
    # Upload to a path that does not exist yet: the file lands either at it or inside it.
    openshell.upload(name, local, f"{stage}/in")
    _must(openshell.exec(name, ["sh", "-c", MOVE, "sh", stage, dest]), f"placing {dest}")


def pull_file(name: str, remote: str, local: Path) -> None:
    """One regular file from under /sandbox arrives at local, byte for byte. Nothing is unpacked on the host:
    whatever the file holds is for a sandbox to open. What comes back is checked to be exactly one regular file,
    since code in the sandbox may have put something else at that path. There is no size limit: a file that code
    in the sandbox can still change is taken with pull_capped."""
    with tempfile.TemporaryDirectory() as tmp:
        landed = Path(tmp) / "dl"
        openshell.download(name, remote, landed)
        found = [landed] if landed.is_file() and not landed.is_symlink() else []
        if landed.is_dir() and not landed.is_symlink():
            inside = list(landed.rglob("*"))
            found = inside if len(inside) == 1 and inside[0].is_file() and not inside[0].is_symlink() else []
        if len(found) != 1:
            raise SandboxError(f"expected one file from {remote}, and that is not what came back")
        local.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(found[0], local)


def pull_capped(name: str, remote: str, local: Path, *, limit: int, timeout: int = 600) -> None:
    """One regular file from the sandbox arrives at local, read through two limits: head -c in the sandbox sends
    at most limit + 1 bytes, and the host takes no more than limit, ending the transfer when more come
    (openshell.OverLimit). So however the file grows while it is read, the host never holds more than limit
    bytes of it. On any failure local is removed. Nothing is unpacked."""
    local.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(local, "wb") as dest:
            ran = openshell.exec_to(name, ["sh", "-c", STREAM, "sh", remote, str(limit + 1)], dest, limit=limit,
                                    timeout=timeout)
    except BaseException:
        local.unlink(missing_ok=True)
        raise
    if ran.returncode != 0:
        local.unlink(missing_ok=True)
        raise SandboxError(f"{remote} could not be read as one file: {ran.stderr.decode(errors='replace').strip()[-300:]}")
