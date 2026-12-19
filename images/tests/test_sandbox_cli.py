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
    (RuntimeError("first line\nsecond line"), "unexpected error: RuntimeError: first line second line"),
])
def test_other_errors_exit_2_with_one_line_that_keeps_every_line_of_the_error(monkeypatch, capsys, error, text):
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


def test_build_image_passes_its_name_and_every_build_argument_through(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(launcher.image, "build", lambda name, args: seen.append((name, list(args))) or name or "default:1")
    monkeypatch.setattr(launcher.layers, "build_reader", lambda base: f"airlock-reader:on-{base.replace('/', '-').replace(':', '-')}")
    assert cli.main(["build-image", "--name", "mine/airlock-base:3", "--build-arg", "A=1", "--build-arg", "B=x y"]) == 0
    assert cli.main(["build-image"]) == 0
    assert seen == [("mine/airlock-base:3", ["A=1", "B=x y"]), (None, [])]
    assert capsys.readouterr().out.splitlines() == ["mine/airlock-base:3", "airlock-reader:on-mine-airlock-base-3",
                                                    "default:1", "airlock-reader:on-default-1"]


def test_build_image_builds_the_reader_layer_on_the_base_it_has_just_built_and_says_when_that_fails(monkeypatch, capsys):
    built: list[str] = []
    monkeypatch.setattr(launcher.image, "build", lambda name, args: built.append("base") or "airlock-base:dev")

    def reader(base):
        built.append(f"reader on {base}")
        raise launcher.layers.LayerError("docker build ended with exit status 1")
    monkeypatch.setattr(launcher.layers, "build_reader", reader)
    assert cli.main(["build-image"]) == 3
    assert built == ["base", "reader on airlock-base:dev"]
    said = capsys.readouterr()
    assert said.out == "airlock-base:dev\n"
    assert said.err == "reader layer not built: docker build ended with exit status 1\n"


def test_with_no_lane_file_build_image_with_no_name_goes_by_airlock_image(monkeypatch, capsys):
    import subprocess
    seen: list[list[str]] = []
    monkeypatch.setattr(launcher.image.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0))
    monkeypatch.setattr(launcher.layers, "build_reader", lambda base: "airlock-reader:x")
    monkeypatch.setenv("AIRLOCK_IMAGE", "registry.example.com/owner/airlock-base:2")
    assert cli.main(["build-image"]) == 0
    assert seen[0][seen[0].index("-t") + 1] == "registry.example.com/owner/airlock-base:2"
    assert capsys.readouterr().out == "registry.example.com/owner/airlock-base:2\nairlock-reader:x\n"


def test_build_image_with_a_bad_build_argument_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(launcher.image.subprocess, "run", lambda argv, **kwargs: pytest.fail("docker was run"))
    assert cli.main(["build-image", "--build-arg", "HARNESS_HASH=x"]) == 2
    assert "usage error" in capsys.readouterr().err


def test_check_image_exits_0_when_the_image_holds_this_checkouts_harness_and_1_with_the_reason_when_not(monkeypatch, capsys):
    from airlock_sandbox import image
    monkeypatch.setattr(image, "check", lambda name: None)
    assert cli.main(["check-image", "mine:1"]) == 0
    assert capsys.readouterr().out == "mine:1: holds this checkout's harness\n"
    monkeypatch.setattr(image, "check", lambda name: f"the image {name} has no harness label")
    assert cli.main(["check-image", "mine:1"]) == 1
    assert capsys.readouterr().err == "the image mine:1 has no harness label\n"


def test_a_sandbox_error_of_several_lines_is_printed_whole_on_one_line(monkeypatch, capsys):
    from airlock_sandbox.openshell import SandboxError

    def fail(**kw):
        raise SandboxError('openshell sandbox create failed: Error:   x code: invalid argument, message: "policy middleware\n'
                           '  airlock-meter is not registered at the gateway"')
    monkeypatch.setattr(launcher, "validate", fail)
    assert cli.main(VALIDATE) == 2
    (said,) = capsys.readouterr().err.splitlines()
    assert said.startswith("sandbox error: openshell sandbox create failed") and said.endswith("registered at the gateway\"")
