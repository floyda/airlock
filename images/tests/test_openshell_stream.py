import os
import subprocess
import threading
import time

import pytest

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError, SandboxTimeout

pytestmark = [
    pytest.mark.filterwarnings("error::ResourceWarning"),
    pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning"),
]


@pytest.fixture
def fake_openshell(tmp_path, monkeypatch):
    """Puts a shell script named `openshell` first on PATH."""
    def install(script: str) -> None:
        path = tmp_path / "bin" / "openshell"
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)
        monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
    return install


@pytest.fixture
def spoke(tmp_path, monkeypatch):
    """A file the fake openshell touches once it has printed. The time limit counts from then, not from the start:
    a busy machine can take longer than the limit to start a shell, and there would be no output to look for."""
    path, timer = tmp_path / "spoke", threading.Timer

    class FromWhenItSpoke(timer):
        def run(self) -> None:
            while not path.exists() and not self.finished.wait(0.01):
                pass
            super().run()

    monkeypatch.setattr(openshell.threading, "Timer", FromWhenItSpoke)
    return path


def since(path) -> float:
    return time.time() - path.stat().st_mtime


def test_lines_are_handed_over_as_they_arrive(fake_openshell):
    fake_openshell("echo one; sleep 1; echo two; echo oops >&2; exit 3\n")
    seen: list[tuple[bytes, float]] = []
    started = time.monotonic()
    result = openshell.stream("sb", ["anything"], on_line=lambda line: seen.append((line, time.monotonic() - started)))
    assert [line for line, _ in seen] == [b"one\n", b"two\n"]
    assert seen[1][1] - seen[0][1] > 0.5
    assert result.returncode == 3 and result.stdout == b"" and result.stderr == b"oops\n"


def test_the_command_is_passed_after_the_exec_flags(fake_openshell):
    fake_openshell('echo "$@"\n')
    seen: list[bytes] = []
    openshell.stream("sb-1", ["sh", "-c", "true"], on_line=seen.append)
    assert seen == [b"sandbox exec -n sb-1 --no-tty --no-login-shell -- sh -c true\n"]


def test_a_command_that_runs_too_long_is_a_timeout_and_is_ended(fake_openshell, spoke):
    fake_openshell(f"echo started; touch {spoke}; exec sleep 30\n")
    seen: list[bytes] = []
    with pytest.raises(SandboxTimeout, match="did not finish in 1s"):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and since(spoke) < 10


def test_a_failing_callback_ends_the_command_and_is_raised(fake_openshell):
    fake_openshell("echo one; exec sleep 30\n")

    def boom(line):
        raise RuntimeError("no")

    started = time.monotonic()
    with pytest.raises(RuntimeError):
        openshell.stream("sb", ["x"], on_line=boom)
    assert time.monotonic() - started < 10


def test_a_missing_openshell_is_a_sandbox_error_when_streaming(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SandboxError, match="not installed"):
        openshell.stream("sb", ["x"], on_line=lambda line: None)


def test_names_lists_every_sandbox(fake_openshell):
    fake_openshell("printf 'NAME  PHASE\\nairlock-worker-1a2b  Ready\\nairlock-test-9f00  Error\\n'\n")
    assert openshell.names() == {"airlock-worker-1a2b", "airlock-test-9f00"}


def test_names_is_empty_when_there_are_none(fake_openshell):
    fake_openshell("echo 'No sandboxes found.'\n")
    assert openshell.names() == set()


def test_the_state_note_is_public(fake_openshell):
    fake_openshell("""echo '{"phase": "Error", "exit_code": 143, "conditions": []}'\n""")
    assert openshell.state_note("sb") == "phase Error, exit code 143"


def test_a_child_holding_stderr_does_not_delay_the_timeout(fake_openshell, spoke):
    fake_openshell(f"echo started; sleep 25 >/dev/null &\ntouch {spoke}\nexec sleep 30\n")
    seen: list[bytes] = []
    with pytest.raises(SandboxTimeout):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and since(spoke) < 10


def test_a_child_holding_stdout_does_not_delay_the_timeout(fake_openshell, spoke):
    fake_openshell(f"echo started; sleep 25 2>/dev/null &\ntouch {spoke}\nexec sleep 30\n")
    seen: list[bytes] = []
    with pytest.raises(SandboxTimeout):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and since(spoke) < 10


def test_a_child_holding_stdout_does_not_delay_the_exit_status(fake_openshell):
    fake_openshell("echo one; echo two; sleep 25 2>/dev/null &\nexit 0\n")
    seen: list[bytes] = []
    started = time.monotonic()
    result = openshell.stream("sb", ["x"], on_line=seen.append)
    assert result.returncode == 0 and seen == [b"one\n", b"two\n"] and time.monotonic() - started < 10


def test_output_written_to_a_file_arrives_whole_and_the_exit_status_is_returned(fake_openshell, tmp_path):
    fake_openshell('printf "a\\000b"; echo oops >&2; exit 3\n')
    with open(tmp_path / "got", "wb") as dest:
        ran = openshell.exec_to("sb", ["anything"], dest, limit=100)
    assert (tmp_path / "got").read_bytes() == b"a\0b" and ran.returncode == 3 and ran.stderr == b"oops\n"


def test_output_past_the_limit_is_cut_off_and_never_written(fake_openshell, tmp_path):
    fake_openshell("exec yes\n")                                     # never ends by itself
    started = time.monotonic()
    with open(tmp_path / "got", "wb") as dest, pytest.raises(openshell.OverLimit):
        openshell.exec_to("sb", ["anything"], dest, limit=1_000_000)
    assert (tmp_path / "got").stat().st_size <= 1_000_000 and time.monotonic() - started < 10


def test_output_exactly_at_the_limit_is_taken(fake_openshell, tmp_path):
    fake_openshell("head -c 1000 /dev/zero\n")
    with open(tmp_path / "got", "wb") as dest:
        assert openshell.exec_to("sb", ["anything"], dest, limit=1000).returncode == 0
    assert (tmp_path / "got").stat().st_size == 1000


def test_a_command_writing_to_a_file_that_runs_too_long_is_a_timeout(fake_openshell, tmp_path):
    fake_openshell("echo started; exec sleep 30\n")
    started = time.monotonic()
    with open(tmp_path / "got", "wb") as dest, pytest.raises(SandboxTimeout):
        openshell.exec_to("sb", ["anything"], dest, limit=100, timeout=1)
    assert time.monotonic() - started < 10


def test_exec_returns_the_result_without_raising_and_passes_the_command_after_the_flags(fake_openshell):
    fake_openshell('echo "$@"; echo oops >&2; exit 1\n')
    proc = openshell.exec("sb", ["false"])
    assert proc.returncode == 1 and proc.stderr == b"oops\n"
    assert proc.stdout == b"sandbox exec -n sb --no-tty --no-login-shell -- false\n"


def test_exec_never_reads_the_callers_stdin(fake_openshell):
    fake_openshell("cat; echo read\n")
    assert openshell.exec("sb", ["x"], timeout=5).stdout == b"read\n"


def test_a_missing_openshell_is_a_sandbox_error(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SandboxError, match="not installed"):
        openshell.exec("sb", ["true"])


def test_a_timed_out_command_keeps_its_partial_output(fake_openshell, spoke):
    fake_openshell(f"echo partial; echo e >&2; touch {spoke}; exec sleep 30\n")
    with pytest.raises(SandboxTimeout, match="did not finish in 1s") as caught:
        openshell.exec("sb", ["sleep", "9"], timeout=1)
    assert caught.value.stdout == b"partial\n" and caught.value.stderr == b"e\n" and since(spoke) < 10


def test_exec_holds_only_the_head_and_the_tail_of_output_past_the_cap(fake_openshell):
    big = 3 * openshell.KEEP
    fake_openshell(f"printf START; yes | head -c {big}; printf END; printf ERR >&2; yes e | head -c {big} >&2; printf FIN >&2\n")
    proc = openshell.exec("sb", ["x"], timeout=60)
    for said, first, last in ((proc.stdout, b"START", b"END"), (proc.stderr, b"ERR", b"FIN")):
        assert len(said) == openshell.KEEP + len(openshell.CUT) and openshell.CUT in said
        assert said.startswith(first) and said.endswith(last)


def test_output_up_to_the_cap_is_kept_whole(fake_openshell):
    fake_openshell(f"yes | head -c {openshell.KEEP}\n")
    assert openshell.exec("sb", ["x"]).stdout == b"y\n" * (openshell.KEEP // 2)


def test_a_log_is_written_as_it_comes_with_its_head_and_tail_around_a_cut_line(fake_openshell, tmp_path):
    fake_openshell("printf START; yes | head -c 300000; printf MIDDLE >&2; yes | head -c 300000; printf END; exit 4\n")
    with open(tmp_path / "build.log", "wb") as log:
        proc = openshell.exec_log("sb", ["x"], log, keep=1000)
    written = (tmp_path / "build.log").read_bytes()
    assert proc.returncode == 4 and proc.stdout == b"" == proc.stderr
    assert len(written) == 1000 + len(openshell.CUT) and written.startswith(b"START") and written.endswith(b"END")
    assert b"MIDDLE" not in written


def test_a_short_log_is_whole_with_both_streams_in_it(fake_openshell, tmp_path):
    fake_openshell("echo out; echo err >&2; echo more\n")
    with open(tmp_path / "build.log", "wb") as log:
        openshell.exec_log("sb", ["x"], log)
    assert (tmp_path / "build.log").read_bytes() == b"out\nerr\nmore\n"


def test_a_log_that_runs_too_long_is_still_written(fake_openshell, spoke, tmp_path):
    fake_openshell(f"echo started; touch {spoke}; exec sleep 30\n")
    with open(tmp_path / "build.log", "wb") as log:
        with pytest.raises(SandboxTimeout):
            openshell.exec_log("sb", ["x"], log, timeout=1)
    assert (tmp_path / "build.log").read_bytes() == b"started\n"


def test_an_over_long_line_is_cut_and_marked_and_the_stream_goes_on(fake_openshell, monkeypatch):
    monkeypatch.setattr(openshell, "LINE_MAX", 1000)
    fake_openshell("echo one; printf HEAD; yes | tr -d '\\n' | head -c 50000; echo; echo two; "
                   "yes e | head -c 3000000 >&2; printf LAST >&2\n")
    seen: list[bytes] = []
    result = openshell.stream("sb", ["x"], on_line=seen.append, timeout=60)
    assert seen[0] == b"one\n" and seen[2] == b"two\n" and len(seen) == 3
    assert seen[1].startswith(b"HEAD") and seen[1].endswith(openshell.CUT_LINE) and len(seen[1]) == 1000 + len(openshell.CUT_LINE)
    assert len(result.stderr) == openshell.KEEP + len(openshell.CUT) and result.stderr.endswith(b"LAST")


def test_a_line_exactly_at_the_limit_is_whole(fake_openshell, monkeypatch):
    monkeypatch.setattr(openshell, "LINE_MAX", 1000)
    fake_openshell("yes | tr -d '\\n' | head -c 999; echo; echo two\n")
    seen: list[bytes] = []
    openshell.stream("sb", ["x"], on_line=seen.append)
    assert seen == [b"y" * 999 + b"\n", b"two\n"]


def test_a_delete_whose_list_ask_hangs_is_cut_at_its_timeout_and_still_tries(fake_openshell, tmp_path, capsys):
    tried = tmp_path / "tried"
    fake_openshell(f'case "$*" in "sandbox list"*) exec sleep 30;; "sandbox delete"*) echo "$*" > {tried};; esac\n')
    started = time.monotonic()
    openshell.delete("airlock-x-1", timeout=1)
    assert time.monotonic() - started < 5 and tried.read_text() == "sandbox delete airlock-x-1\n"


def test_a_delete_that_hangs_is_cut_at_its_timeout_reported_and_never_raises(fake_openshell, capsys):
    fake_openshell('case "$*" in "sandbox list"*) echo "airlock-x-1  now  Ready";; *) exec sleep 30;; esac\n')
    started = time.monotonic()
    openshell.delete("airlock-x-1", timeout=1)
    assert time.monotonic() - started < 5 and "could not delete sandbox airlock-x-1" in capsys.readouterr().err


def test_exec_and_stream_hand_over_their_local_process_as_it_starts(fake_openshell):
    fake_openshell("echo one\n")
    seen: list = []
    openshell.exec("sb", ["x"], on_start=seen.append)
    openshell.stream("sb", ["x"], on_line=lambda line: None, on_start=seen.append)
    assert len(seen) == 2 and all(isinstance(each, subprocess.Popen) for each in seen)
