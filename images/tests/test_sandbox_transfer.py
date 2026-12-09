import pytest

from airlock_sandbox import openshell, paths, transfer

pytestmark = pytest.mark.sandbox


def test_a_folder_survives_the_round_trip(tmp_path):
    src = tmp_path / "src"
    (src / "bin").mkdir(parents=True)
    (src / "bin" / "tool").write_text("#!/bin/sh\necho hi\n")
    (src / "bin" / "tool").chmod(0o755)
    (src / "data.bin").write_bytes(bytes(range(256)))
    (src / ".gitignore").write_text("data.bin\n")  # must not filter the copy

    with openshell.sandbox("airlock-rt", image=paths.base(), policy=paths.POLICIES / "validator.yaml") as sb:
        transfer.push_dir(sb, src, "/sandbox/in")
        assert openshell.exec(sb, ["/sandbox/in/bin/tool"]).stdout == b"hi\n"
        transfer.pull_dir(sb, "/sandbox/in", tmp_path / "back")
        name = sb

    back = tmp_path / "back"
    assert (back / "data.bin").read_bytes() == bytes(range(256))
    assert (back / "bin" / "tool").stat().st_mode & 0o111
    assert name not in openshell._checked("sandbox", "list").stdout.decode()


def test_a_single_file_goes_in_and_comes_out_byte_for_byte(tmp_path):
    data = bytes(range(256)) * 4096                      # about a megabyte
    (tmp_path / "in.bin").write_bytes(data)
    with openshell.sandbox("airlock-rt", image=paths.base(), policy=paths.POLICIES / "validator.yaml") as sb:
        transfer.push_file(sb, tmp_path / "in.bin", "/tmp/deep/er/in.bin")
        seen = openshell.exec(sb, ["sh", "-c", "wc -c < /tmp/deep/er/in.bin; ls /tmp/deep/er; "
                                               "mkdir -p /sandbox/.airlock-out && cp /tmp/deep/er/in.bin /sandbox/.airlock-out/o"])
        transfer.pull_file(sb, "/sandbox/.airlock-out/o", tmp_path / "out.bin")
    assert seen.stdout.split() == [str(len(data)).encode(), b"in.bin"]
    assert (tmp_path / "out.bin").read_bytes() == data
