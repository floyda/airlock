"""A held-open worker sandbox, for real."""
import subprocess

import pytest

from airlock_sandbox import openshell, session

pytestmark = pytest.mark.sandbox


@pytest.fixture
def project(tmp_path):
    repo, spec = tmp_path / "repo", tmp_path / "spec"
    repo.mkdir()
    spec.mkdir()
    (spec / "SPEC.md").write_text("spec\n")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo, spec


def test_a_session_runs_commands_in_turn_and_hands_back_the_commit(project, tmp_path):
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec) as sb:
        first = sb.run(["sh", "-c", "echo one > a.txt && git add a.txt && git commit -q -m one && pwd"])
        lines: list[bytes] = []
        second = sb.run(["sh", "-c", "cat a.txt; ls /sandbox/spec"], on_line=lines.append)
        assert sb.state() == ""
        assert sb.pull_repo(tmp_path / "got") is None
        name = sb.name
    assert first.exit_code == 0 and first.stdout == b"/sandbox/repo\n"
    assert second.exit_code == 0 and lines == [b"one\n", b"SPEC.md\n"]
    log = subprocess.run(["git", "-C", str(tmp_path / "got"), "log", "--format=%s"], capture_output=True, text=True)
    assert log.stdout.split() == ["one", "start"]
    assert name not in openshell.names()


def test_a_command_past_its_limit_leaves_nothing_running_and_the_sandbox_usable(project):
    repo, spec = project
    with session.open_worker(repo=repo, spec=spec) as sb:
        ran = sb.run(["sh", "-c", "sh -c 'sleep 301' & sleep 302"], timeout=5)
        left = openshell.exec(sb.name, ["pgrep", "-f", "sleep 30"])
        after = sb.run(["echo", "still here"])
    assert ran.timed_out is True
    assert left.stdout == b""
    assert after.exit_code == 0 and after.stdout == b"still here\n"
