import shutil

from airlock_harness import mutants


def add_broken(project, write_exec, name, greet_body, must_fail):
    write_exec(project.holdouts / "broken" / name / "bin" / "greet", greet_body)
    return {"name": name, "path": f"broken/{name}", "must_fail": must_fail}


def setup(project, write_exec, *broken):
    project.add("s1")
    project.add("s2", criteria=["AC-02"])
    project.manifest(broken_builds=list(broken))
    return project.load()


RUDE = '#!/bin/sh\necho \'{"hello": "nobody"}\'\n'


def test_a_broken_build_that_fails_its_criteria_is_caught(project, write_exec):
    hold = setup(project, write_exec, add_broken(project, write_exec, "rude", RUDE, ["AC-01", "AC-02"]))
    report = mutants.check(hold, project.build, seed=0)
    assert report["ok"] is True and report["error"] is False
    assert report["good"] == {"ok": True, "criteria": {"AC-01": "met", "AC-02": "met"}}
    assert report["broken"] == [{"name": "rude", "must_fail": ["AC-01", "AC-02"], "caught": True,
                                 "criteria": {"AC-01": "not_met", "AC-02": "not_met"}}]


def test_a_broken_build_the_tests_miss_is_reported(project, write_exec):
    entry = add_broken(project, write_exec, "same", "", ["AC-01"])
    shutil.copy(project.build / "bin" / "greet", project.holdouts / "broken" / "same" / "bin" / "greet")
    report = mutants.check(setup(project, write_exec, entry), project.build, seed=0)
    assert report["ok"] is False
    assert report["broken"][0]["caught"] is False


def test_a_good_build_that_does_not_pass_is_reported(project, write_exec):
    hold = setup(project, write_exec, add_broken(project, write_exec, "rude", RUDE, ["AC-01"]))
    report = mutants.check(hold, project.holdouts / "broken" / "rude", seed=0)
    assert report["good"]["ok"] is False and report["ok"] is False


def test_an_error_anywhere_is_flagged(project, write_exec):
    crash = '#!/bin/sh\n"$NAMES_CMD" crash\n'
    hold = setup(project, write_exec, add_broken(project, write_exec, "crashy", crash, ["AC-01"]))
    report = mutants.check(hold, project.build, seed=0)
    assert report["error"] is True and report["ok"] is False


def test_mutants_catches_a_broken_build_through_a_checker(project, write_exec):
    write_exec(project.holdouts / "checkers" / "greeted", '#!/bin/sh\ngrep -q \'"hello": "World"\'\n')
    project.manifest(checkers={"greeted": "checkers/greeted"},
                     broken_builds=[add_broken(project, write_exec, "rude", RUDE, ["AC-01"])])
    project.add("s1", steps=[{"run": "greet", "args": ["x"], "env": {"NAMES_CMD": "{twin:names}"},
                              "expect": {"stdout": {"check": "greeted"}}}])
    project.add("s2", criteria=["AC-02"])
    report = mutants.check(project.load(), project.build, seed=0)
    assert report["ok"] is True and report["good"]["criteria"]["AC-01"] == "met"
    assert report["broken"][0]["caught"] is True
