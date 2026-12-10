"""Done-when 1: the toy's hidden tests pass on the good build and every broken build fails, in a validator sandbox."""
import json
import shutil
from pathlib import Path

import pytest

from airlock_sandbox import launcher, openshell

pytestmark = pytest.mark.sandbox

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"


def validate(tmp_path, **over):
    args = dict(source=TOY / "product", build_cmd="sh build.sh", built_dir="out",
                holdouts=TOY / "holdouts", out=tmp_path / "result", label="toy", mutants=True)
    return launcher.validate(**(args | over))


def no_sandboxes_left() -> bool:
    return "airlock-build" not in (listing := openshell._checked("sandbox", "list").stdout.decode()) \
        and "airlock-test" not in listing


def test_the_toy_passes_and_its_broken_builds_are_caught(tmp_path):
    assert validate(tmp_path) == 0
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert set(card["criteria"].values()) == {"met"} and card["build_label"] == "toy"
    report = json.loads((tmp_path / "result" / "mutants.json").read_text())
    assert report["ok"] is True and all(b["caught"] for b in report["broken"])
    assert no_sandboxes_left()


def test_the_build_stage_cannot_see_the_hidden_tests(tmp_path):
    # The build command itself checks: it fails if the hidden tests are present.
    assert validate(tmp_path, build_cmd="test ! -e /sandbox/holdouts && sh build.sh", mutants=False) == 0


def test_a_broken_build_is_not_met_through_the_whole_path(tmp_path):
    source = tmp_path / "product"
    shutil.copytree(TOY / "product", source, ignore=shutil.ignore_patterns("out"))
    text = (source / "src" / "convert.py").read_text().replace("ROUND_HALF_UP", "ROUND_HALF_EVEN")
    (source / "src" / "convert.py").write_text(text)
    assert validate(tmp_path, source=source, mutants=False) == 1
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert card["criteria"]["AC-02"] == "not_met"


def test_a_failing_build_command_is_reported_and_cleaned_up(tmp_path):
    with pytest.raises(launcher.BuildFailed):
        validate(tmp_path, build_cmd="exit 5")
    assert not (tmp_path / "result" / "scorecard.json").exists()
    assert no_sandboxes_left()


def test_a_program_that_hangs_is_ended_at_its_time_limit(tmp_path):
    import time

    src = tmp_path / "src"
    src.mkdir()
    (src / "build.sh").write_text("mkdir -p out/bin\nprintf '#!/bin/sh\\nsleep 600\\n' > out/bin/hang\nchmod +x out/bin/hang\n")
    tests = tmp_path / "tests"
    (tests / "scenarios").mkdir(parents=True)
    (tests / "airlock.yaml").write_text("project: hang\ncriteria: [AC-01]\nentry_points:\n  hang: bin/hang\n")
    (tests / "scenarios" / "hang.yaml").write_text(
        "id: hang\ncriteria: [AC-01]\nsteps:\n  - run: hang\n    timeout: 2\n    expect:\n      exit: 0\n")
    started = time.monotonic()
    status = launcher.validate(source=src, build_cmd="sh build.sh", built_dir="out", holdouts=tests,
                               out=tmp_path / "result", label="hang")
    assert status == 1
    assert time.monotonic() - started < 240
    card = json.loads((tmp_path / "result" / "scorecard.json").read_text())
    assert card["criteria"] == {"AC-01": "not_met"} and card["scenarios"][0]["reason"] == "timed out"


def test_a_bundle_is_built_and_tested_without_its_files_touching_the_host(tmp_path):
    import subprocess
    seed = tmp_path / "seed"
    shutil.copytree(TOY / "product", seed, ignore=shutil.ignore_patterns("out"))
    (seed / "src" / "outside").symlink_to("/etc/hostname")            # a link out of the repo
    (seed / "src" / "Notes.txt").write_text("upper\n")
    (seed / ".gitattributes").write_text("src/convert.py export-ignore\nbuild.sh export-ignore\n")
    # A second name that differs from Notes.txt only in case. A Mac's file system cannot hold both, so it is
    # put straight into the index: the empty blob, under the other spelling.
    empty = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    for args in (["init", "-q", "-b", "airlock-build"], ["add", "-A"], ["hash-object", "-w", "--stdin"],
                 ["-c", "core.ignorecase=false", "update-index", "--add", "--cacheinfo", f"100644,{empty},src/notes.TXT"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c"],
                 ["bundle", "create", "-q", str(tmp_path / "c.bundle"), "refs/heads/airlock-build"]):
        subprocess.run(["git", "-C", str(seed), *args], check=True, capture_output=True, input=b"")
    shutil.rmtree(seed)
    seen = "ls -la src | grep -c -e outside -e Notes.txt -e notes.TXT && test ! -e .git && sh build.sh"
    assert validate(tmp_path, source=None, bundle=tmp_path / "c.bundle", build_cmd=seen, mutants=False) == 0
    assert (tmp_path / "result" / "build.log").read_text().split()[0] == "3"       # all three, as committed
    assert sorted(p.name for p in (tmp_path / "result").iterdir()) == ["build.log", "scorecard.json"]


def test_a_build_that_writes_too_much_is_a_failed_build(tmp_path):
    with pytest.raises(launcher.BuildFailed, match="larger than 5 MB"):
        # Written by yes, not read from /dev/zero: the validator's policy does not let a build open that device.
        validate(tmp_path, build_cmd="sh build.sh && yes | head -c 20000000 > out/blob", max_mb=5, mutants=False)
    assert no_sandboxes_left()


def test_a_sparse_file_too_large_in_bytes_is_a_failed_build_and_nothing_reaches_the_host(tmp_path):
    # A sparse file takes no blocks, so counting blocks would pass it; it is 2 GB of archive all the same.
    roles: list[str] = []
    with pytest.raises(launcher.BuildFailed, match="larger than 5 MB"):
        validate(tmp_path, build_cmd="sh build.sh && truncate -s 2G out/blob", max_mb=5, mutants=False,
                 on_start=lambda role, name: roles.append(role))
    assert roles == ["build"] and sorted(p.name for p in (tmp_path / "result").iterdir()) == ["build.log"]
    assert no_sandboxes_left()


@pytest.mark.parametrize("planted", ["ln -s /etc/passwd", "mkdir -p"])
def test_something_planted_where_the_archive_used_to_go_changes_nothing(tmp_path, planted):
    prepare = f"mkdir -p /sandbox/.airlock-out && {planted} /sandbox/.airlock-out/built.tar"
    assert validate(tmp_path, build_cmd=f"sh build.sh && {prepare}", mutants=False) == 0
    assert no_sandboxes_left()


def crafted_archive(path: Path) -> None:
    """An archive no tar -c would write: a member that climbs out, an absolute one, a link to /sandbox then a
    member through it, a hard link to a file outside, a device node, and one good file."""
    import io
    import tarfile

    def member(name, kind=tarfile.REGTYPE, data=b"", **over):
        info = tarfile.TarInfo(name)
        info.type, info.size, info.mode = kind, len(data), 0o644
        for key, value in over.items():
            setattr(info, key, value)
        tar.addfile(info, io.BytesIO(data) if data else None)

    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as tar:
        member("good.txt", data=b"good\n")
        member("../escape.txt", data=b"escaped\n")
        member("../../tmp/escape.txt", data=b"escaped\n")
        member("/sandbox/abs.txt", data=b"absolute\n")
        member("up", tarfile.SYMTYPE, linkname="/sandbox")
        member("up/through.txt", data=b"through\n")
        member("near", tarfile.SYMTYPE, linkname="..")
        member("near/near.txt", data=b"near\n")
        member("hard", tarfile.LNKTYPE, linkname="/tmp/outside.txt")
        member("hard", data=b"changed\n")
        member("dev", tarfile.CHRTYPE, devmajor=1, devminor=3)


def absolute_member(path: Path, name: str) -> None:
    """One member with an absolute name, outside the built folder. GNU tar strips the leading / unless told -P."""
    import io
    import tarfile
    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as tar:
        info = tarfile.TarInfo(name)
        info.size = len(b"written outside\n")
        tar.addfile(info, io.BytesIO(b"written outside\n"))


# The unpack itself, word for word, with one change: tar is told -P, to keep absolute names. So tar tries to write
# outside /sandbox/built, under exactly the seal and settings the unpack uses.
UNPACK_P = launcher.UNPACK.replace('/usr/bin/tar -xf "$1"', '/usr/bin/tar -xPf "$1"')
# What the test sandbox's unpack leaves: each line one check, for a crafted archive.
LOOK = ('for f in /sandbox/escape.txt /tmp/escape.txt /sandbox/through.txt /sandbox/near.txt /sandbox/abs.txt '
        '/tmp/sealed-escape.txt; do [ -e "$f" ] && echo "landed $f"; done; '
        'echo "outside $(cat /tmp/outside.txt)"; [ -c /sandbox/built/dev ] && echo "device made"; '
        'echo "good $(cat /sandbox/built/good.txt 2>/dev/null)"; echo "control $(cat /tmp/control-escape.txt 2>/dev/null)"')


def test_a_crafted_archive_lands_nothing_outside_the_built_folder(tmp_path):
    """Two halves. The crafted archive: nothing lands outside /sandbox/built and the good member lands (GNU tar's
    defaults may stop much of it before the kernel does). Then the proof that the unpack itself is sealed: the
    unpack's own command, changed only by -P, is given a member with an absolute name. Unsealed, tar -xPf writes
    it outside (the control); through the unpack's seal it must be refused with Permission denied, and nothing
    lands. tar itself was told to write, so only the kernel can be the reason it did not."""
    assert UNPACK_P != launcher.UNPACK
    archive, control_tar, sealed_tar = tmp_path / "built.tar", tmp_path / "control.tar", tmp_path / "sealed.tar"
    crafted_archive(archive)
    absolute_member(control_tar, "/tmp/control-escape.txt")
    absolute_member(sealed_tar, "/tmp/sealed-escape.txt")
    cap = str(200 * 1024 * 1024)
    with openshell.sandbox("airlock-test", image=launcher.paths.base(),
                           policy=launcher.paths.POLICIES / "validator.yaml") as sb:
        assert openshell.exec(sb, ["sh", "-c", "echo original > /tmp/outside.txt"]).returncode == 0
        launcher.transfer.push_file(sb, archive, launcher.BUILT_IN)
        unpacked = openshell.exec(sb, ["sh", "-c", launcher.UNPACK, "sh", launcher.BUILT_IN, cap,
                                       launcher.UNPACK_STATUS, launcher.BUILT], timeout=600)
        launcher.transfer.push_file(sb, control_tar, "/tmp/control.tar")
        control = openshell.exec(sb, ["/usr/bin/tar", "-xPf", "/tmp/control.tar", "-C", "/sandbox/built",
                                      "--no-same-owner", "--no-same-permissions"])
        launcher.transfer.push_file(sb, sealed_tar, launcher.BUILT_IN)
        sealed = openshell.exec(sb, ["sh", "-c", UNPACK_P, "sh", launcher.BUILT_IN, cap, launcher.UNPACK_STATUS,
                                     launcher.BUILT], timeout=600)
        said = openshell.exec(sb, ["sh", "-c", LOOK]).stdout.decode().splitlines()
    assert "control written outside" in said, (said, control.stderr)              # tar -P alone writes outside
    assert unpacked.stdout == b"" and sealed.stdout == b"", (unpacked, sealed)    # the launcher sealed both times
    assert sealed.returncode != 0 and b"Permission denied" in sealed.stderr, sealed.stderr
    assert not [line for line in said if line.startswith(("landed", "device"))], (said, unpacked.stderr)
    assert "outside original" in said and "good good" in said, (said, unpacked.stderr)
    assert no_sandboxes_left()
