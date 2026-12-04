import os
import time

import pytest

from airlock_harness import runner


@pytest.fixture
def run(project, tmp_path):
    hold = project.load()
    counter = iter(range(1000))

    def go(**over):
        scratch = tmp_path / f"scratch-{next(counter)}"
        outcome = runner.run_scenario(project.scenario(**over), hold.manifest, hold.root, project.build, scratch)
        return outcome, scratch

    return go


def step(**over):
    base = {"run": "greet", "args": ["anyone"], "env": {"NAMES_CMD": "{twin:names}"}}
    return base | over


def test_a_matching_scenario_passes(run):
    outcome, _ = run()
    assert outcome == runner.Outcome("pass")


def test_wrong_output_fails_and_names_the_step(run):
    outcome, _ = run(steps=[step(expect={"stdout": {"json": {"hello": "Mars"}}})])
    assert outcome == runner.Outcome("fail", 1, "stdout: differs from the expected JSON")


def test_output_that_is_not_utf8_fails_the_scenario(run, project, write_exec):
    write_exec(project.build / "bin" / "greet", "#!/bin/sh\nprintf '\\377\\376\\n'\n")
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "stdout: is not JSON")


def test_wrong_exit_status_fails(run):
    outcome, _ = run(steps=[step(expect={"exit": 4})])
    assert outcome == runner.Outcome("fail", 1, "exit status 0, expected 4")


def test_twin_settings_reach_the_twin(run):
    outcome, _ = run(twin_env={"names": {"TWIN_NAME": "Ada"}},
                     steps=[step(expect={"stdout": {"json": {"hello": "Ada"}}})])
    assert outcome.result == "pass"


def test_twin_calls_are_checked_per_step(run):
    ok, _ = run(steps=[step(expect={"twin_calls": {"names": [{"args": ["anyone"]}]}}),
                       step(expect={"twin_calls": {"names": [{"args": ["anyone"], "stdin": ""}]}})])
    assert ok.result == "pass"
    wrong_args, _ = run(steps=[step(expect={"twin_calls": {"names": [{"args": ["someone"]}]}})])
    assert wrong_args == runner.Outcome("fail", 1, "twin names: call 1: arguments differ")
    not_expected, _ = run(steps=[step(expect={"twin_calls": {"names": []}})])
    assert not_expected == runner.Outcome("fail", 1, "twin names: received 1 calls, expected 0")


def test_a_failing_twin_is_an_error_not_a_fail(run):
    outcome, _ = run(steps=[step(args=["crash"])])
    assert outcome == runner.Outcome("error", 1, "a twin failed")


def test_a_twin_saying_no_is_not_an_error(run):
    outcome, _ = run(steps=[step(args=["nobody"], expect={"exit": 1, "stdout": {"json": {"error": "NO_NAME"}}})])
    assert outcome.result == "pass"


def test_files_fixtures_and_saved_output_carry_between_steps(run):
    outcome, scratch = run(steps=[
        step(save_stdout="kept/out.json"),
        {"run": "show", "args": ["kept/out.json"], "expect": {"stdout": {"json": {"hello": "World"}}}},
        {"run": "show", "args": ["{work}/copied.txt"], "files": {"copied.txt": "in.txt"},
         "expect": {"stdout": {"file": "in.txt"}, "files": {"copied.txt": {"exact": "fixture text\n"}}}},
    ])
    assert outcome.result == "pass"
    assert (scratch / "work" / "kept" / "out.json").is_file()


def test_an_expected_file_that_is_missing_fails(run):
    outcome, _ = run(steps=[step(expect={"files": {"nope.txt": {"exact": ""}}})])
    assert outcome == runner.Outcome("fail", 1, "file nope.txt: missing")


def test_a_program_that_never_exits_is_stopped_at_the_time_limit(run):
    started = time.monotonic()
    outcome, _ = run(steps=[{"run": "slow", "timeout": 0.5}])
    assert outcome == runner.Outcome("fail", 1, "timed out")
    assert time.monotonic() - started < 5


def test_child_processes_left_behind_are_killed(run):
    # The child appends to `beat` in a loop; once the step is over the file must stop growing.
    outcome, scratch = run(steps=[{"run": "fork", "expect": {"stdout": {"exact": "done\n"}}}])
    assert outcome.result == "pass"
    beat = scratch / "work" / "beat"
    time.sleep(0.3)
    size = beat.stat().st_size if beat.exists() else 0
    time.sleep(0.5)
    assert (beat.stat().st_size if beat.exists() else 0) == size, "the child process is still running"


def test_endless_output_is_stopped(run, monkeypatch):
    monkeypatch.setattr(runner, "OUTPUT_LIMIT", 1000)
    started = time.monotonic()
    outcome, _ = run(steps=[{"run": "flood", "timeout": 20}])
    assert outcome == runner.Outcome("fail", 1, "output too large")
    assert time.monotonic() - started < 10


def test_a_missing_entry_point_fails(run, project):
    (project.build / "bin" / "greet").unlink()
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "entry point greet is missing or not executable")


def test_an_entry_point_that_cannot_be_started_fails(run, project):
    (project.build / "bin" / "greet").write_text("not a program")
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "entry point greet could not be started")


def test_a_harness_fault_is_an_error(run, monkeypatch):
    monkeypatch.setattr(runner.recorder, "install", lambda *a: 1 / 0)
    outcome, _ = run()
    assert outcome.result == "error" and outcome.reason.startswith("harness: ZeroDivisionError")
