import json

import pytest

from airlock_harness.cli import main

FAILING = [{"run": "greet", "args": ["x"], "env": {"NAMES_CMD": "{twin:names}"}, "expect": {"exit": 9}}]
CRASHING = [{"run": "greet", "args": ["crash"], "env": {"NAMES_CMD": "{twin:names}"}, "expect": {"exit": 0}}]


def test_version(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out == "airlock-harness 0.4.0\n"


def test_validate_accepts_a_good_folder(project, capsys):
    project.add("s1")
    project.add("s2", criteria=["AC-02"])
    assert main(["validate", str(project.holdouts)]) == 0
    assert "2 scenarios" in capsys.readouterr().out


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


GOOD_GENERATOR = """#!/bin/sh
printf 'id: gen-%s\\ncriteria: [AC-02]\\nsteps: [{run: greet, expect: {exit: 0}}]\\n' "$1"
"""


def test_validate_runs_the_generators(project, write_exec, capsys):
    project.add("s1")
    write_exec(project.holdouts / "generators" / "gen", GOOD_GENERATOR)
    project.manifest(generators=["generators/gen"])
    assert main(["validate", str(project.holdouts)]) == 0
    assert "1 scenarios, 1 generated" in capsys.readouterr().out


@pytest.mark.parametrize("body, message", [
    ("#!/bin/sh\necho 'just text'\n", "generator generators/gen, document 1"),
    ("#!/bin/sh\nexit 3\n", "generator generators/gen: exit status 3"),
    ("#!/bin/sh\nprintf 'id: g\\ncriteria: [AC-77]\\nsteps: [{run: greet, expect: {exit: 0}}]\\n'\n",
     "generator generators/gen: scenario g: unknown criterion AC-77"),
    ("#!/bin/sh\nprintf 'id: g%s\\ncriteria: [AC-01]\\nsteps: [{run: greet, expect: {exit: 0}}]\\n' $$\n",
     "generator generators/gen: the same seed gave different output"),
])
def test_validate_refuses_a_bad_generator(project, write_exec, capsys, body, message):
    project.add("s1")
    write_exec(project.holdouts / "generators" / "gen", body)
    project.manifest(generators=["generators/gen"])
    assert main(["validate", str(project.holdouts)]) == 2
    assert message in capsys.readouterr().err


def test_run_with_seal_on_a_kernel_that_cannot_seal_exits_2_and_writes_no_scorecard(project, tmp_path, capsys):
    from airlock_harness import cli, sealed
    if sealed.available():
        pytest.skip("this machine has Landlock")
    project.add()
    out = tmp_path / "card.json"
    status = cli.main(["run", "--holdouts", str(project.holdouts), "--build", str(project.build), "--out", str(out), "--seal"])
    assert status == 2 and not out.exists() and "Landlock" in capsys.readouterr().err


def test_a_harness_that_cannot_seal_says_so_in_a_fixed_form_the_launcher_can_read(project, tmp_path, capsys, monkeypatch):
    from airlock_harness import cli, sealed
    monkeypatch.setattr(sealed, "abi", lambda: 0)
    project.add()
    out = tmp_path / "card.json"
    status = cli.main(["run", "--holdouts", str(project.holdouts), "--build", str(project.build), "--out", str(out), "--seal"])
    (line,) = capsys.readouterr().err.splitlines()
    assert status == 2 and not out.exists() and line.startswith("airlock-harness: seal_unavailable: ")


def test_a_program_that_kills_the_harness_leaves_no_scorecard(project, tmp_path, write_exec):
    """Landlock does not stop a sealed program signalling its parent (check 1): it can stop a run, never win one."""
    import subprocess
    import sys
    from pathlib import Path
    write_exec(project.build / "bin" / "greet", "#!/bin/sh\nkill -9 $PPID\n")
    project.add()
    out = tmp_path / "card.json"
    harness = Path(sys.executable).parent / "airlock-harness"
    proc = subprocess.run([harness, "run", "--holdouts", project.holdouts, "--build", project.build, "--out", out],
                          capture_output=True, timeout=60)
    assert proc.returncode == -9 and not out.exists()


def test_a_harness_started_with_sigchld_ignored_still_judges_a_step(project, tmp_path):
    """With SIGCHLD ignored, the kernel reaps every child at once, so no program could be checked by waitid and
    every step would be an error. The harness puts SIGCHLD back to its default before it starts anything.
    Linux keeps an ignored SIGCHLD across exec and reaps by it; a Mac does not, so there this passes either way and
    the test below is the one that can fail."""
    import signal
    import subprocess
    import sys
    from pathlib import Path
    project.manifest(criteria=["AC-01"])
    project.add()
    out = tmp_path / "card.json"
    harness = Path(sys.executable).parent / "airlock-harness"
    proc = subprocess.run([harness, "run", "--holdouts", project.holdouts, "--build", project.build, "--out", out],
                          capture_output=True, timeout=60,
                          preexec_fn=lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN))   # inherited across exec
    card = json.loads(out.read_text())
    assert proc.returncode == 0 and card["criteria"] == {"AC-01": "met"}, (proc.stderr, card["scenarios"])


def test_the_entry_point_puts_an_ignored_sigchld_back_to_its_default(project, tmp_path):
    import signal
    project.manifest(criteria=["AC-01"])
    project.add()
    before = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        code, out = run(project, tmp_path)
        after = signal.getsignal(signal.SIGCHLD)
    finally:
        signal.signal(signal.SIGCHLD, before)
    card = json.loads(out.read_text())
    assert code == 0 and card["criteria"] == {"AC-01": "met"}, card["scenarios"]
    assert after == signal.SIG_DFL


def stubs_cmd(project, *extra):
    return main(["stubs", "--holdouts", str(project.holdouts), *extra])


def test_stubs_exits_0_and_prints_the_report_when_every_scenario_fails_on_every_stub(project, capsys):
    project.add("s1")
    assert stubs_cmd(project, "--seed", "3") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["proved"] == ["AC-01"]


def test_stubs_exits_1_when_a_scenario_passes_a_stub_it_may_not(project, capsys):
    project.add("s2", steps=[{"run": "greet", "expect": {"exit": 1}}])
    assert stubs_cmd(project) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_stubs_exits_2_on_an_error_even_when_a_scenario_also_passes(project, write_exec, capsys):
    write_exec(project.holdouts / "stubs" / "crashy" / "bin" / "greet", '#!/bin/sh\n"$NAMES_CMD" crash\n')
    project.add("s1")
    project.add("s2", steps=[{"run": "greet", "expect": {"exit": 1}}])
    project.manifest(stubs=[{"name": "crashy", "path": "stubs/crashy"}])
    assert stubs_cmd(project) == 2
    assert json.loads(capsys.readouterr().out)["error"] is True


def test_stubs_exits_2_for_a_malformed_folder(project, capsys):
    project.manifest(may_pass=[{"scenario": "ghost", "stub": "exit-0"}])
    assert stubs_cmd(project) == 2
    assert "ghost" in capsys.readouterr().err


def test_stubs_takes_no_good_build(project, capsys):
    with pytest.raises(SystemExit):
        stubs_cmd(project, "--good", str(project.build))
    assert "--good" in capsys.readouterr().err


def test_validate_refuses_a_criterion_no_scenario_names_saying_to_write_some_or_set_it_aside(project, capsys):
    project.add("s1")
    assert main(["validate", str(project.holdouts)]) == 2
    assert capsys.readouterr().err == "AC-02 has no hidden tests; write some, or list it under by_person or retired\n"


def test_validate_accepts_a_retired_criterion_or_one_a_person_judges_with_no_scenarios(project, capsys):
    project.add("s1")
    project.manifest(criteria=["AC-01", "AC-02", "AC-03"], retired=["AC-02"], by_person=["AC-03"])
    assert main(["validate", str(project.holdouts)]) == 0


def test_validate_refuses_a_scenario_that_names_a_retired_criterion_or_one_a_person_judges(project, capsys):
    project.add("s1")
    project.add("s2", criteria=["AC-02"])
    project.manifest(criteria=["AC-01", "AC-02"], retired=["AC-02"])
    assert main(["validate", str(project.holdouts)]) == 2
    assert "scenario s2: names AC-02, which is retired" in capsys.readouterr().err
    project.manifest(criteria=["AC-01", "AC-02"], by_person=["AC-02"])
    assert main(["validate", str(project.holdouts)]) == 2
    assert "scenario s2: names AC-02, which a person judges (by_person)" in capsys.readouterr().err


def test_validate_refuses_a_set_aside_criterion_that_is_not_under_criteria_or_is_set_aside_twice(project, capsys):
    project.add("s1")
    project.manifest(criteria=["AC-01", "AC-02"], retired=["AC-02", "AC-09"], by_person=["AC-02"])
    assert main(["validate", str(project.holdouts)]) == 2
    err = capsys.readouterr().err
    assert "airlock.yaml: retired: AC-09 is not under criteria" in err
    assert "airlock.yaml: AC-02 is both retired and by_person" in err


def test_run_exits_0_when_every_criterion_the_tests_judge_is_met_with_a_retired_one_beside_them(project, tmp_path):
    project.add("s1")
    project.manifest(criteria=["AC-01", "AC-02"], retired=["AC-02"])
    out = tmp_path / "card.json"
    assert main(["run", "--holdouts", str(project.holdouts), "--build", str(project.build), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["criteria"] == {"AC-01": "met", "AC-02": "not_tested"}
