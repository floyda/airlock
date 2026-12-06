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


def test_pull_file_takes_exactly_one_regular_file_and_unpacks_nothing(tmp_path, monkeypatch):
    import tarfile
    from airlock_sandbox import transfer
    archive = tmp_path / "made.tar"
    (tmp_path / "inside.txt").write_text("x")
    with tarfile.open(archive, "w") as tar:
        tar.add(tmp_path / "inside.txt", arcname="inside.txt")

    def one_file(name, remote, local):
        local.write_bytes(archive.read_bytes())

    monkeypatch.setattr(transfer.openshell, "download", one_file)
    transfer.pull_file("sb", "/sandbox/.airlock-out/built.tar", tmp_path / "got" / "built.tar")
    assert (tmp_path / "got" / "built.tar").read_bytes() == archive.read_bytes()
    assert sorted(p.name for p in (tmp_path / "got").iterdir()) == ["built.tar"]     # still an archive


@pytest.mark.parametrize("made", ["folder", "link", "nothing", "two"])
def test_pull_file_refuses_anything_that_is_not_one_regular_file(tmp_path, monkeypatch, made):
    from airlock_sandbox import transfer
    from airlock_sandbox.openshell import SandboxError

    def odd(name, remote, local):
        if made == "folder":
            (local / "sub").mkdir(parents=True)
            (local / "a").write_text("1")
            (local / "sub" / "b").write_text("2")
        elif made == "link":
            local.symlink_to("/etc/hostname")
        elif made == "two":
            local.mkdir()
            (local / "a").write_text("1")
            (local / "b").write_text("2")

    monkeypatch.setattr(transfer.openshell, "download", odd)
    with pytest.raises(SandboxError, match="one file"):
        transfer.pull_file("sb", "/sandbox/x", tmp_path / "got")
    assert not (tmp_path / "got").exists()


def test_a_capped_pull_reads_one_regular_file_through_a_byte_limit(tmp_path, monkeypatch):
    seen = {}

    def exec_to(name, argv, dest, *, limit, timeout=600):
        seen.update(argv=argv, limit=limit)
        dest.write(b"tar bytes")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(transfer.openshell, "exec_to", exec_to)
    transfer.pull_capped("sb", "/sandbox/.airlock-out-Ab12Cd34/built.tar", tmp_path / "got" / "built.tar", limit=50)
    assert (tmp_path / "got" / "built.tar").read_bytes() == b"tar bytes" and seen["limit"] == 50
    # In the sandbox: a regular file, not a link, read through head -c one byte past the limit.
    assert seen["argv"][:3] == ["sh", "-c", transfer.STREAM] and seen["argv"][4:] == ["/sandbox/.airlock-out-Ab12Cd34/built.tar", "51"]


@pytest.mark.parametrize("ends", ["status", "over"])
def test_a_capped_pull_that_fails_or_overflows_leaves_nothing_on_the_host(tmp_path, monkeypatch, ends):
    from airlock_sandbox import openshell

    def exec_to(name, argv, dest, *, limit, timeout=600):
        dest.write(b"part")
        if ends == "over":
            raise openshell.OverLimit("too much")
        return subprocess.CompletedProcess(argv, 1, b"", b"not a regular file")

    monkeypatch.setattr(transfer.openshell, "exec_to", exec_to)
    with pytest.raises(openshell.OverLimit if ends == "over" else SandboxError):
        transfer.pull_capped("sb", "/sandbox/x", tmp_path / "got", limit=50)
    assert not (tmp_path / "got").exists()


@pytest.mark.parametrize("made", ["link to an archive", "archive inside a linked folder"])
def test_pull_dir_refuses_a_link_in_what_came_back_as_pull_file_does(tmp_path, monkeypatch, made):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "out.tar").write_bytes(archive((tarfile.TarInfo("x"), None)))
    monkeypatch.setattr(transfer.openshell, "exec", lambda name, argv, **kw: subprocess.CompletedProcess(argv, 0, b"", b""))

    def download(name, remote_path, local):
        if made == "link to an archive":
            local.symlink_to(outside / "out.tar")
        else:
            local.mkdir()
            (local / "in").symlink_to(outside)
    monkeypatch.setattr(transfer.openshell, "download", download)
    with pytest.raises(SandboxError, match="nothing came back"):
        transfer.pull_dir("sb", "/sandbox/x", tmp_path / "got")
