"""Copies folders into and out of a sandbox, as one archive each way."""
from __future__ import annotations

import tarfile
import tempfile
import uuid
from pathlib import Path

from . import openshell
from .openshell import SandboxError

UNPACK = 'tar -xf "$(find "$1" -type f | head -n 1)" -C "$2" && rm -rf "$1"'
PACK = 'mkdir -p "$1" && tar -cf "$1/out.tar" -C "$2" .'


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
        found = [p for p in sorted(Path(tmp).rglob("*")) if p.is_file() and tarfile.is_tarfile(p)]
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
