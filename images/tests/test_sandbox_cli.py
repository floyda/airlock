from pathlib import Path

import pytest

from airlock_sandbox import cli, launcher, paths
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


WORKER = ["worker", "--repo", "r", "--spec", "s", "--out", "o"]


def test_an_explicit_token_file_that_is_missing_is_an_error(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(launcher, "worker", lambda **kw: pytest.fail("the worker must not start"))
    assert cli.main([*WORKER, "--token-file", str(tmp_path / "nope"), "--", "x"]) == 2
    assert "token file not found" in capsys.readouterr().err


def test_the_default_token_path_may_be_absent(monkeypatch):
    seen = {}
    monkeypatch.setattr(launcher, "worker", lambda **kw: seen.update(kw) or launcher.WorkerResult(0, False))
    assert cli.main([*WORKER, "--", "x"]) == 0
    assert seen["token_file"] == paths.TOKEN_FILE


def test_a_withheld_repo_is_explained_on_stderr(monkeypatch, capsys):
    monkeypatch.setattr(launcher, "worker", lambda **kw: launcher.WorkerResult(0, True, "the token is in a path name"))
    assert cli.main([*WORKER, "--", "x"]) == 0
    assert "repo not delivered: the token is in a path name" in capsys.readouterr().err


@pytest.mark.parametrize("error, text", [
    (ValueError("built folder outside the source"), "usage error: built folder outside the source"),
    (RuntimeError("first line\nsecond line"), "unexpected error: RuntimeError: first line"),
])
def test_other_errors_exit_2_with_one_line(monkeypatch, capsys, error, text):
    def fail(**kw):
        raise error
    monkeypatch.setattr(launcher, "validate", fail)
    assert cli.main(VALIDATE) == 2
    err = capsys.readouterr().err.splitlines()
    assert err == [text]


def test_sigterm_runs_cleanup_before_exiting(monkeypatch):
    import os
    import signal

    ran = []
    previous = signal.getsignal(signal.SIGTERM)

    def work(**kw):
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            pytest.fail("the signal did not stop the work")
        finally:
            ran.append("cleanup")

    monkeypatch.setattr(launcher, "validate", work)
    with pytest.raises(SystemExit) as stop:
        cli.main(VALIDATE)
    assert ran == ["cleanup"] and stop.value.code == 143
    assert signal.getsignal(signal.SIGTERM) is previous
