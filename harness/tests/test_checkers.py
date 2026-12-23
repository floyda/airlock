import signal
import sys
import time
from types import SimpleNamespace

import pytest

from airlock_harness import checkers, sealed

LANDLOCK = pytest.mark.skipif(not sealed.available(), reason=f"needs Landlock ABI {sealed.NEEDED}, which this kernel lacks")


@pytest.fixture
def judge(tmp_path, write_exec):
    """Writes a checker into a hidden-tests folder and judges some bytes with it."""
    hidden = (tmp_path / "hidden").resolve()
    hidden.mkdir()
    counter = iter(range(1000))

    def go(body, data=b"", *, seal=False, name="c"):
        program = write_exec(hidden / "checkers" / name, body)
        folder = tmp_path / f"check-{next(counter)}"
        return checkers.judge(program, data, hidden=hidden, folder=folder, seal=seal, fsize=1 << 25), folder

    go.hidden = hidden
    return go


def test_a_checker_that_exits_0_holds_the_match(judge):
    verdict, _ = judge("#!/bin/sh\nexit 0\n")
    assert verdict == checkers.Verdict(held=True)


def test_a_checker_that_exits_1_does_not(judge):
    verdict, _ = judge("#!/bin/sh\nexit 1\n")
    assert verdict == checkers.Verdict(held=False)


@pytest.mark.parametrize("status", [2, 3, 127, 255])
def test_a_checker_that_exits_with_any_other_status_is_an_error(judge, status):
    verdict, _ = judge(f"#!/bin/sh\nexit {status}\n")
    assert verdict == checkers.Verdict(held=False, error=f"exit status {status}")


def test_a_checker_killed_by_a_signal_is_an_error(judge):
    verdict, _ = judge("#!/bin/sh\nkill -9 $$\n")
    assert verdict == checkers.Verdict(held=False, error=f"signal {int(signal.SIGKILL)}")


@pytest.mark.parametrize("body", ["no shebang, so not a program\n", None])
def test_a_checker_that_cannot_be_started_is_an_error(judge, tmp_path, body):
    if body is None:
        verdict = checkers.judge(tmp_path / "missing", b"", hidden=tmp_path, folder=tmp_path / "f", seal=False, fsize=1 << 25)
    else:
        verdict, _ = judge(body)
    assert verdict == checkers.Verdict(held=False, error="could not be started")


def test_a_checker_that_runs_past_its_time_limit_is_an_error_and_its_group_is_killed(judge, monkeypatch, tmp_path):
    beat, asked, reached = tmp_path / "beat", [], []

    def clock() -> float:
        """The first reading sets the limit. After it, the clock stands still until the checker's child has written,
        then is past the limit: a busy machine can take longer than any short limit to start the two, and there
        would be no child to look for."""
        asked.append(None)
        if len(asked) == 1 or not (beat.exists() and beat.stat().st_size):
            return 0.0
        reached.append(time.monotonic())
        return checkers.TIMEOUT + 1.0

    monkeypatch.setattr(checkers, "time", SimpleNamespace(monotonic=clock, sleep=time.sleep))
    verdict, _ = judge(f"#!/bin/sh\n(while true; do echo . >> {beat}; sleep 0.05; done) &\nsleep 30\n")
    assert verdict == checkers.Verdict(held=False, error="timed out")
    assert time.monotonic() - reached[0] < 5
    size = beat.stat().st_size
    time.sleep(0.3)
    assert beat.stat().st_size == size        # the child it left behind went with it


def test_the_group_a_checker_leaves_behind_is_killed_when_it_ends(judge, tmp_path):
    beat = tmp_path / "beat"
    verdict, _ = judge(f"#!/bin/sh\n(while true; do echo . >> {beat}; sleep 0.05; done) &\n"
                       f"until [ -s {beat} ]; do sleep 0.05; done\nexit 0\n")
    assert verdict.held
    size = beat.stat().st_size
    time.sleep(0.3)
    assert beat.stat().st_size == size


def test_a_checker_is_given_the_bytes_on_standard_input_and_no_arguments(judge):
    data = bytes(range(256)) * 1000
    (judge.hidden / "checkers").mkdir(exist_ok=True)
    (judge.hidden / "checkers" / "c.want").write_bytes(data)
    body = ('#!/bin/sh\n[ $# -eq 0 ] || exit 3\nwant=$(od -An -tx1 "$0.want" | tr -d " \\n")\n'
            'got=$(od -An -tx1 | tr -d " \\n")\n[ "$got" = "$want" ]\n')
    assert judge(body, data)[0].held
    assert judge(body, data + b"!")[0] == checkers.Verdict(held=False)


def test_a_checker_gets_only_path_home_lang_and_tmpdir(judge, monkeypatch, tmp_path):
    monkeypatch.setenv("SECRET_FROM_THE_HARNESS", "x")
    out = tmp_path / "env.txt"
    verdict, folder = judge(f"#!/bin/sh\nenv > {out}\npwd >> {out}\n")
    assert verdict.held
    *pairs, cwd = out.read_text().splitlines()
    env = dict(line.split("=", 1) for line in pairs)
    for added in ("PWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"):   # what a shell, or macOS, adds of its own
        env.pop(added, None)
    assert set(env) == {"PATH", "HOME", "LANG", "TMPDIR"}
    assert env["HOME"] == env["TMPDIR"] == cwd == str(folder)
    assert env["LANG"] == "C.UTF-8"


def test_a_checkers_folder_is_its_own_and_is_gone_when_it_ends(judge, tmp_path):
    out = tmp_path / "mode.txt"
    verdict, folder = judge(f'#!/bin/sh\necho kept > "$HOME/scratch"\nstat -c %a "$HOME" > {out} 2>/dev/null '
                            f'|| stat -f %Lp "$HOME" > {out}\n')
    assert verdict.held and out.read_text().strip() == "700"
    assert not folder.exists()


def test_a_checker_folder_that_already_exists_is_refused_not_shared(judge, tmp_path):
    folder = tmp_path / "taken"
    folder.mkdir()
    with pytest.raises(FileExistsError):
        checkers.judge(sys.executable, b"", hidden=judge.hidden, folder=folder, seal=False, fsize=1 << 25)


def test_what_a_checker_prints_is_not_kept(judge, capfd):
    verdict, _ = judge("#!/bin/sh\necho PLANTED-out\necho PLANTED-err >&2\nexit 1\n")
    assert verdict == checkers.Verdict(held=False)
    captured = capfd.readouterr()
    assert "PLANTED" not in captured.out + captured.err


@pytest.mark.skipif(sealed.available(), reason="this machine has Landlock")
def test_a_seal_this_kernel_cannot_give_is_raised_and_the_checker_never_runs_unsealed(judge, tmp_path):
    ran = tmp_path / "ran"
    with pytest.raises(sealed.Unsealable):
        judge(f"#!/bin/sh\ntouch {ran}\n", seal=True)
    assert not ran.exists()


@LANDLOCK
def test_a_sealed_checker_can_read_the_hidden_tests_folder(judge):
    (judge.hidden / "key.txt").write_text("k")
    verdict, _ = judge(f'#!/bin/sh\n[ "$(cat {judge.hidden}/key.txt)" = k ]\n', seal=True)
    assert verdict.held


@LANDLOCK
def test_a_sealed_checker_cannot_write_outside_its_own_folder(judge, tmp_path):
    verdict, _ = judge(f'#!/bin/sh\necho ok > "$HOME/mine" || exit 3\n'
                       f'echo x > {judge.hidden}/forged 2>/dev/null && exit 4\n'
                       f'echo x > {tmp_path}/forged 2>/dev/null && exit 5\nexit 0\n', seal=True)
    assert verdict.held
    assert not (judge.hidden / "forged").exists() and not (tmp_path / "forged").exists()


@LANDLOCK
def test_a_sealed_checker_cannot_read_the_programs_working_folder(judge, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "out.txt").write_text("the program's")
    verdict, _ = judge(f"#!/bin/sh\ncat {work}/out.txt 2>/dev/null && exit 4\nls {work} 2>/dev/null && exit 5\nexit 0\n",
                       seal=True)
    assert verdict.held


def test_the_checkers_time_limit_is_60_seconds():
    assert checkers.TIMEOUT == 60



def test_a_folder_the_checker_made_hard_to_remove_is_still_removed(judge):
    verdict, folder = judge('#!/bin/sh\nmkdir -p "$HOME/locked/inner" && echo copy > "$HOME/locked/inner/f"\n'
                            'chmod 000 "$HOME/locked/inner" "$HOME/locked"\n')
    assert verdict.held and not folder.exists()


def test_the_checkers_file_size_limit_is_the_one_it_is_given(judge, tmp_path):
    out = tmp_path / "limit.txt"
    hidden = judge.hidden
    program = hidden / "checkers" / "limit"
    program.parent.mkdir(exist_ok=True)
    program.write_text(f"#!{sys.executable}\nimport resource\nopen({str(out)!r}, 'w').write("
                       "str(resource.getrlimit(resource.RLIMIT_FSIZE)[0]))\n")
    program.chmod(0o755)
    verdict = checkers.judge(program, b"", hidden=hidden, folder=tmp_path / "f", seal=False, fsize=4096)
    assert verdict.held and out.read_text() == "4096"
