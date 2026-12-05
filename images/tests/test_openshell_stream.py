import os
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


def test_a_command_that_runs_too_long_is_a_timeout_and_is_ended(fake_openshell):
    fake_openshell("echo started; exec sleep 30\n")
    seen: list[bytes] = []
    started = time.monotonic()
    with pytest.raises(SandboxTimeout, match="did not finish in 1s"):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and time.monotonic() - started < 10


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


def test_a_child_holding_stderr_does_not_delay_the_timeout(fake_openshell):
    fake_openshell("echo started; sleep 25 >/dev/null &\nexec sleep 30\n")
    seen: list[bytes] = []
    started = time.monotonic()
    with pytest.raises(SandboxTimeout):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and time.monotonic() - started < 10


def test_a_child_holding_stdout_does_not_delay_the_timeout(fake_openshell):
    fake_openshell("echo started; sleep 25 2>/dev/null &\nexec sleep 30\n")
    seen: list[bytes] = []
    started = time.monotonic()
    with pytest.raises(SandboxTimeout):
        openshell.stream("sb", ["x"], on_line=seen.append, timeout=1)
    assert seen == [b"started\n"] and time.monotonic() - started < 10


def test_a_child_holding_stdout_does_not_delay_the_exit_status(fake_openshell):
    fake_openshell("echo one; echo two; sleep 25 2>/dev/null &\nexit 0\n")
    seen: list[bytes] = []
    started = time.monotonic()
    result = openshell.stream("sb", ["x"], on_line=seen.append)
    assert result.returncode == 0 and seen == [b"one\n", b"two\n"] and time.monotonic() - started < 10
