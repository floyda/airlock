import json

import pytest

from airlock_harness.cli import main

FAILING = [{"run": "greet", "args": ["x"], "env": {"NAMES_CMD": "{twin:names}"}, "expect": {"exit": 9}}]
CRASHING = [{"run": "greet", "args": ["crash"], "env": {"NAMES_CMD": "{twin:names}"}, "expect": {"exit": 0}}]


def test_version(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out == "airlock-harness 0.1.0\n"


def test_validate_accepts_a_good_folder(project, capsys):
    project.add("s1")
    assert main(["validate", str(project.holdouts)]) == 0
    assert "1 scenarios" in capsys.readouterr().out


def test_validate_lists_every_problem_on_stderr(project, capsys):
    project.add("s1", criteria=["AC-98"])
    project.add("s2", criteria=["AC-99"])
    assert main(["validate", str(project.holdouts)]) == 2
    captured = capsys.readouterr()
    assert "AC-98" in captured.err and "AC-99" in captured.err and captured.out == ""


def run(project, tmp_path, *extra):
    out = tmp_path / "card.json"
    code = main(["run", "--holdouts", str(project.holdouts), "--build", str(project.build), "--out", str(out), *extra])
    return code, out


def test_run_exits_0_when_every_criterion_is_met(project, tmp_path):
    project.add("s1")
    project.add("s2", criteria=["AC-02"])
    code, out = run(project, tmp_path, "--build-label", "abc", "--seed", "5")
    card = json.loads(out.read_text())
    assert code == 0
    assert (card["build_label"], card["seed"], card["criteria"]) == ("abc", 5, {"AC-01": "met", "AC-02": "met"})


def test_run_exits_1_when_a_criterion_is_not_met_or_not_tested(project, tmp_path):
    project.add("s1")
    assert run(project, tmp_path)[0] == 1  # AC-02 has no scenario
    project.add("s2", criteria=["AC-02"], steps=FAILING)
    code, out = run(project, tmp_path)
    assert code == 1 and json.loads(out.read_text())["criteria"]["AC-02"] == "not_met"


def test_run_exits_2_on_an_error_and_still_writes_the_scorecard(project, tmp_path):
    project.add("s1", steps=CRASHING)
    code, out = run(project, tmp_path)
    assert code == 2 and json.loads(out.read_text())["criteria"]["AC-01"] == "error"


def test_run_exits_2_and_writes_nothing_for_a_malformed_folder(project, tmp_path, capsys):
    project.add("s1", criteria=["AC-99"])
    code, out = run(project, tmp_path)
    assert code == 2 and not out.exists() and "AC-99" in capsys.readouterr().err


def test_mutants_prints_a_report(project, write_exec, capsys):
    project.add("s1")
    project.add("s2", criteria=["AC-02"])
    write_exec(project.holdouts / "broken" / "rude" / "bin" / "greet", '#!/bin/sh\necho "{}"\n')
    project.manifest(broken_builds=[{"name": "rude", "path": "broken/rude", "must_fail": ["AC-01"]}])
    assert main(["mutants", "--holdouts", str(project.holdouts), "--good", str(project.build)]) == 0
    assert json.loads(capsys.readouterr().out)["broken"][0]["caught"] is True


def test_a_generator_that_prints_junk_stops_the_run_with_status_2(project, write_exec, tmp_path, capsys):
    project.add("s1")
    write_exec(project.holdouts / "generators" / "gen", "#!/bin/sh\necho 'just text'\n")
    project.manifest(generators=["generators/gen"])
    code, out = run(project, tmp_path)
    assert code == 2 and not out.exists()
    assert "generator generators/gen, document 1" in capsys.readouterr().err


def test_an_out_file_in_a_missing_folder_exits_2_with_one_line(project, tmp_path, capsys):
    project.add("s1")
    code = main(["run", "--holdouts", str(project.holdouts), "--build", str(project.build),
                 "--out", str(tmp_path / "nowhere" / "card.json")])
    err = capsys.readouterr().err
    assert code == 2 and len(err.splitlines()) == 1 and "Traceback" not in err and "nowhere" in err


def test_any_unexpected_fault_exits_2_with_one_line(project, monkeypatch, capsys):
    project.add("s1")
    monkeypatch.setattr("airlock_harness.cli.loader.load", lambda root: 1 / 0)
    assert main(["validate", str(project.holdouts)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("airlock-harness: ") and "ZeroDivisionError" in err and len(err.splitlines()) == 1
