from pathlib import Path

import pytest

from airlock_sandbox import cli, launcher
from airlock_sandbox.openshell import SandboxError

VALIDATE = ["validate", "--source", "s", "--build-cmd", "make", "--built-dir", "out", "--holdouts", "h", "--out", "o"]


def test_validate_passes_its_arguments_and_returns_the_status(monkeypatch):
    seen = {}
    monkeypatch.setattr(launcher, "validate", lambda **kw: seen.update(kw) or 1)
    assert cli.main([*VALIDATE, "--label", "abc", "--seed", "3", "--mutants"]) == 1
    assert seen == dict(source=Path("s"), build_cmd="make", built_dir="out", holdouts=Path("h"),
                        out=Path("o"), label="abc", seed=3, mutants=True)


@pytest.mark.parametrize("error, status, text", [
    (launcher.BuildFailed("exit status 2"), 3, "build failed"),
    (SandboxError("no scorecard"), 2, "sandbox error"),
])
def test_failures_have_their_own_exit_statuses(monkeypatch, capsys, error, status, text):
    def fail(**kw):
        raise error
    monkeypatch.setattr(launcher, "validate", fail)
    assert cli.main(VALIDATE) == status
    assert text in capsys.readouterr().err


def test_worker_takes_its_command_after_two_dashes(monkeypatch):
    seen = {}
    monkeypatch.setattr(launcher, "worker", lambda **kw: seen.update(kw) or launcher.WorkerResult(4, False))
    assert cli.main(["worker", "--repo", "r", "--spec", "s", "--out", "o", "--", "agent", "-p", "hi"]) == 4
    assert seen["command"] == ["agent", "-p", "hi"] and seen["repo"] == Path("r")


def test_worker_without_a_command_is_a_usage_error(monkeypatch):
    with pytest.raises(SystemExit) as stop:
        cli.main(["worker", "--repo", "r", "--spec", "s", "--out", "o"])
    assert stop.value.code == 2
