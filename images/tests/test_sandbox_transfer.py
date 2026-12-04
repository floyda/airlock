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

    with openshell.sandbox("airlock-rt", image=paths.IMAGE, policy=paths.POLICIES / "validator.yaml") as sb:
        transfer.push_dir(sb, src, "/sandbox/in")
        assert openshell.exec(sb, ["/sandbox/in/bin/tool"]).stdout == b"hi\n"
        transfer.pull_dir(sb, "/sandbox/in", tmp_path / "back")
        name = sb

    back = tmp_path / "back"
    assert (back / "data.bin").read_bytes() == bytes(range(256))
    assert (back / "bin" / "tool").stat().st_mode & 0o111
    assert name not in openshell._checked("sandbox", "list").stdout.decode()
