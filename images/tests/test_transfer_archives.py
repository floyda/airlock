"""Pulling a folder back from a sandbox must refuse hostile archives, and say when nothing came back.

The sandbox side is faked: openshell.exec succeeds, and download writes whatever the test sets.
"""
import io
import subprocess
import tarfile

import pytest

from airlock_sandbox import transfer
from airlock_sandbox.openshell import SandboxError


class FakeRemote:
    def __init__(self) -> None:
        self.payload: bytes | None = None  # what download() writes; None means nothing comes back


@pytest.fixture
def remote(monkeypatch):
    fake = FakeRemote()
    monkeypatch.setattr(transfer.openshell, "exec",
                        lambda name, argv, **kw: subprocess.CompletedProcess(argv, 0, b"", b""))

    def download(name, remote_path, local):
        if fake.payload is not None:
            local.write_bytes(fake.payload)

    monkeypatch.setattr(transfer.openshell, "download", download)
    return fake


def archive(*members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def regular(name: str, data: bytes = b"x"):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def test_a_well_formed_archive_comes_back_intact(remote, tmp_path):
    remote.payload = archive(regular("bin/tool", b"hi"), regular("data.bin", b"\x00\x01"))
    transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")
    assert (tmp_path / "back" / "bin" / "tool").read_bytes() == b"hi"
    assert (tmp_path / "back" / "data.bin").read_bytes() == b"\x00\x01"


def test_a_member_that_climbs_out_of_the_folder_is_refused(remote, tmp_path):
    remote.payload = archive(regular("../escaped.txt", b"nope"))
    with pytest.raises(SandboxError, match="unpacking"):
        transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")
    assert not (tmp_path / "escaped.txt").exists()


def test_an_absolute_symlink_is_refused(remote, tmp_path):
    link = tarfile.TarInfo("link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    remote.payload = archive((link, None))
    with pytest.raises(SandboxError, match="unpacking"):
        transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")
    assert not (tmp_path / "back" / "link").is_symlink()


def test_a_device_file_is_refused(remote, tmp_path):
    device = tarfile.TarInfo("null")
    device.type = tarfile.CHRTYPE
    device.devmajor, device.devminor = 1, 3
    remote.payload = archive((device, None))
    with pytest.raises(SandboxError, match="unpacking"):
        transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")
    assert not (tmp_path / "back" / "null").exists()


def test_nothing_coming_back_is_an_error(remote, tmp_path):
    remote.payload = None
    with pytest.raises(SandboxError, match="nothing came back"):
        transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")


def test_a_download_that_is_not_an_archive_is_nothing_coming_back(remote, tmp_path):
    remote.payload = b"this is not a tar file"
    with pytest.raises(SandboxError, match="nothing came back"):
        transfer.pull_dir("sb", "/sandbox/in", tmp_path / "back")
