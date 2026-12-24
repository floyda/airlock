"""Scenarios run side by side: the scorecard is the one they give one by one, and nothing beside a scenario decides."""
import os
import sys
import time

import pytest

from airlock_harness import cli, mutants, scorecard, sealed, stubs

needs_seal = pytest.mark.skipif(not sealed.available(), reason="this kernel cannot seal")


def suite(project, at_once, **kwargs):
    return scorecard.run_suite(project.load(), project.build, build_label="b", seed=0, at_once=at_once, **kwargs)


def said(card):
    """All of a scorecard but its times and how it was run."""
    kept = card.model_dump(exclude={"started_at", "duration_s", "at_once"})
    for each in kept["scenarios"]:
        del each["duration_s"], each["beside"]
    return kept


def python(write_exec, project, name, body):
    write_exec(project.build / "bin" / name, f"#!{os.path.realpath(sys.executable)} -I\n{body}")


def step(run, **over):
    return {"steps": [{"run": run, **over}]}


def test_the_scorecard_side_by_side_is_the_one_they_give_one_by_one(project):
    for number in range(6):
        project.add(f"good-{number}")
        project.add(f"wrong-{number}", criteria=["AC-02"], **step("greet", args=["nobody"], expect={"exit": 0}))
    project.add("broken-twin", **step("greet", args=["crash"], env={"NAMES_CMD": "{twin:names}"}, expect={"exit": 0}))
    alone, beside = suite(project, 1), suite(project, 4)
    assert said(alone) == said(beside)
    assert (alone.at_once, beside.at_once) == (1, 4)
    assert {each.result for each in alone.scenarios} == {"pass", "fail", "error"}


def test_scenarios_do_run_at_the_same_time(project, write_exec):
    write_exec(project.build / "bin" / "slow", "#!/bin/sh\nsleep 1\n")
    for number in range(4):
        project.add(f"s{number}", **step("slow", expect={"exit": 0}))
    began = time.monotonic()
    card = suite(project, 4)
    assert card.criteria["AC-01"] == "met" and time.monotonic() - began < 3


def first_try_fails(monkeypatch, outcome):
    """Every scenario gives `outcome` beside others, and is really run when it is alone. Returns how each was run."""
    real, seen = scorecard.runner.run_scenario, []

    def run(scenario, *args, beside=False, **kwargs):
        seen.append((scenario.id, beside))
        return outcome if beside else real(scenario, *args, beside=beside, **kwargs)

    monkeypatch.setattr(scorecard.runner, "run_scenario", run)
    return seen


@pytest.mark.parametrize("outcome", [
    scorecard.runner.Outcome("fail", 1, "timed out", cut=True),
    scorecard.runner.Outcome("fail", 1, "exit status 1, expected 0"),
    scorecard.runner.Outcome("error", 1, "twin names did not finish"),
])
def test_good_work_that_did_not_pass_beside_others_passes_when_it_does_alone(project, monkeypatch, outcome):
    project.add("s1")
    project.add("s2")
    seen = first_try_fails(monkeypatch, outcome)
    card = suite(project, 2)
    assert card.criteria["AC-01"] == "met"
    assert [each.beside for each in card.scenarios] == [outcome.reason] * 2
    assert seen[-2:] == [("s1", False), ("s2", False)]


def test_a_scenario_that_passes_beside_others_is_run_once_and_marks_nothing(project, monkeypatch):
    project.add("s1")
    seen = first_try_fails(monkeypatch, scorecard.runner.Outcome("pass"))
    assert suite(project, 2).scenarios[0].beside is None and seen == [("s1", True)]


def test_bad_work_fails_with_the_reason_it_gives_alone(project, monkeypatch):
    project.add("s1", **step("greet", args=["nobody"], env={"NAMES_CMD": "{twin:names}"}, expect={"exit": 0}))
    first_try_fails(monkeypatch, scorecard.runner.Outcome("fail", 1, "timed out", cut=True))
    (result,) = suite(project, 2).scenarios
    assert (result.result, result.reason, result.beside) == ("fail", "exit status 1, expected 0", "timed out")


def test_each_scenario_has_its_own_folder_and_its_own_twins_beside_others(project, write_exec):
    write_exec(project.build / "bin" / "show", '#!/bin/sh\necho "$1" >> mine\nsleep 0.3\n"$NAMES_CMD" "$1"\ncat mine\n')
    for number in range(4):
        project.add(f"s{number}", twin_env={"names": {"TWIN_NAME": f"n{number}"}},
                    **step("show", args=[f"a{number}"], env={"NAMES_CMD": "{twin:names}"},
                           expect={"stdout": {"exact": f"n{number}\na{number}\n"},
                                   "twin_calls": {"names": [{"args": [f"a{number}"]}]}}))
    card = suite(project, 4)
    assert [(each.result, each.beside, each.refused_calls) for each in card.scenarios] == [("pass", None, 0)] * 4


LISTENS = """
import socket, sys, time
held = socket.socket()
held.bind(("127.0.0.1", {port}))
held.listen()
time.sleep(0.2)
print("listened")
"""


@needs_seal
def test_a_program_that_uses_a_port_is_refused_it_beside_others_and_judged_on_its_run_alone(project, write_exec):
    python(write_exec, project, "show", LISTENS.format(port=47813))
    for number in range(3):
        project.add(f"s{number}", **step("show", expect={"exit": 0, "stdout": {"exact": "listened\n"}}))
    card = suite(project, 3)
    assert [each.result for each in card.scenarios] == ["pass"] * 3
    assert all(each.beside for each in card.scenarios)


@needs_seal
def test_a_program_cannot_reach_a_neighbour_s_port(project, write_exec):
    import socket
    with socket.socket() as neighbour:
        neighbour.bind(("127.0.0.1", 0))
        neighbour.listen()
        python(write_exec, project, "show",
               f'import socket\nsocket.create_connection(("127.0.0.1", {neighbour.getsockname()[1]}))\n')
        scenario = project.scenario(**step("show", expect={"exit": 0}))
        folder = project.build.parent
        run = scorecard.runner.run_scenario
        assert run(scenario, project.load(), project.build, folder / "a", seal=True, beside=True).result == "fail"
        assert run(scenario, project.load(), project.build, folder / "b", seal=True).result == "pass"


@pytest.mark.parametrize("processors, asked, sealed_, runs", [
    (2, None, True, 2), (8, None, True, 4), (8, 1, True, 1), (8, 3, True, 3), (2, 6, True, 2), (8, None, False, 1),
])
def test_one_scenario_runs_for_each_processor_four_at_most_and_one_at_a_time_when_unsealed(
        project, monkeypatch, processors, asked, sealed_, runs):
    monkeypatch.setattr(scorecard.os, "sched_getaffinity", lambda pid: set(range(processors)), raising=False)
    project.add()
    if asked is not None:
        project.manifest(at_once=asked)
    assert scorecard.side_by_side(project.load(), sealed_) == runs


@pytest.mark.parametrize("at_once", [1, 4])
def test_the_stubs_report_is_the_same_side_by_side(project, write_exec, at_once):
    write_exec(project.holdouts / "stubs" / "world" / "bin" / "greet", """#!/bin/sh\necho '{"hello": "World"}'\n""")
    project.manifest(stubs=[{"name": "world", "path": "stubs/world"}])
    project.add("s1")
    project.add("s2", criteria=["AC-02"], **step("greet", expect={"exit": 1}))
    report = stubs.check(project.load(), seed=0, at_once=at_once)
    assert {each["name"]: [one["id"] for one in each["passed"]] for each in report["stubs"]} == {
        "exit-0": [], "exit-1": ["s2"], "exit-2-stderr": [], "echo": [], "empty-json": [], "world": ["s1"]}
    assert report["proved"] == [] and report["error"] is False


def test_a_built_in_stub_cut_short_beside_others_is_tried_again_alone_and_its_own_fail_counts_at_once(
        project, monkeypatch):
    """A cut-short stub has shown nothing: alone, this one passes a test that is weak."""
    project.add("weak", **step("greet", expect={"exit": 0}))
    seen = first_try_fails(monkeypatch, scorecard.runner.Outcome("fail", 1, "timed out", cut=True))
    report = stubs.check(project.load(), seed=0, at_once=2)
    assert report["ok"] is False and [each["id"] for each in report["stubs"][0]["passed"]] == ["weak"]
    assert seen.count(("weak", False)) == 5
    monkeypatch.undo()
    seen = first_try_fails(monkeypatch, scorecard.runner.Outcome("fail", 1, "exit status 0, expected 1"))
    stubs.check(project.load(), seed=0, at_once=2)
    assert seen == [("weak", True)] * 5


def test_a_projects_own_stub_is_tried_one_scenario_at_a_time(project, write_exec, monkeypatch):
    write_exec(project.holdouts / "stubs" / "own" / "bin" / "greet", "#!/bin/sh\nexit 3\n")
    project.manifest(stubs=[{"name": "own", "path": "stubs/own"}])
    project.add()
    asked, real = {}, stubs.run_suite
    monkeypatch.setattr(stubs, "run_suite", lambda *args, **kw: asked.update({kw["build_label"]: kw["at_once"]})
                        or real(*args, **kw))
    stubs.check(project.load(), seed=0, at_once=3)
    assert asked.pop("own") == 1 and set(asked.values()) == {3}


@pytest.mark.parametrize("shell, cut", [("sleep 30", True), ("kill -9 $$", True), ("exit 3", False)])
def test_a_program_ended_from_outside_is_told_apart_from_one_that_gave_a_wrong_answer(
        project, write_exec, tmp_path, shell, cut):
    write_exec(project.build / "bin" / "show", f"#!/bin/sh\n{shell}\n")
    scenario = project.scenario(**step("show", timeout=0.5, expect={"exit": 0}))
    outcome = scorecard.runner.run_scenario(scenario, project.load(), project.build, tmp_path / "scratch")
    assert (outcome.result, outcome.cut) == ("fail", cut)


def test_broken_builds_are_caught_side_by_side(project, write_exec):
    write_exec(project.holdouts / "broken" / "mute" / "bin" / "greet", "#!/bin/sh\nexit 0\n")
    project.manifest(criteria=["AC-01"], broken_builds=[{"name": "mute", "path": "broken/mute", "must_fail": ["AC-01"]}])
    project.add("s1")
    project.add("s2")
    assert mutants.check(project.load(), project.build, 0, at_once=2)["ok"] is True


def test_at_once_is_taken_from_the_command_line(project, tmp_path):
    project.manifest(criteria=["AC-01"])
    project.add()
    out = tmp_path / "card.json"
    argv = ["run", "--holdouts", str(project.holdouts), "--build", str(project.build), "--out", str(out)]
    assert cli.main([*argv, "--at-once", "2"]) == 0
    assert scorecard.Scorecard.model_validate_json(out.read_text()).at_once == 2
    with pytest.raises(SystemExit):
        cli.main([*argv, "--at-once", "0"])
