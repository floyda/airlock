import subprocess
import tempfile

import pytest
import yaml

from airlock_harness import stubs
from airlock_harness.models import BUILT_IN_STUBS

BUILT_IN = list(BUILT_IN_STUBS)
REFUSES = {"steps": [{"run": "greet", "expect": {"exit": 1}}]}


def passed(report, stub):
    return next(s["passed"] for s in report["stubs"] if s["name"] == stub)


def test_a_scenario_that_fails_on_every_stub_is_proved(project):
    project.add("s1")
    report = stubs.check(project.load(), seed=0)
    assert report["ok"] is True and report["error"] is False
    assert [s["name"] for s in report["stubs"]] == BUILT_IN
    assert all(s["passed"] == [] and s["errored"] == [] for s in report["stubs"])
    assert report["proved"] == ["AC-01"]


def test_a_scenario_that_passes_a_stub_is_reported_with_the_stubs_name(project):
    project.add("s1")
    project.add("s2", criteria=["AC-02"], **REFUSES)
    report = stubs.check(project.load(), seed=0)
    assert report["ok"] is False and report["error"] is False
    assert passed(report, "exit-1") == [{"id": "s2", "allowed": False}]
    assert all(passed(report, name) == [] for name in BUILT_IN if name != "exit-1")
    assert report["proved"] == ["AC-01"]


def test_a_scenario_allowed_to_pass_a_stub_is_listed_as_allowed_and_does_not_fail_the_check(project):
    project.add("s2", criteria=["AC-02"], **REFUSES)
    project.manifest(may_pass=[{"scenario": "s2", "stub": "exit-1"}])
    report = stubs.check(project.load(), seed=0)
    assert report["ok"] is True
    assert passed(report, "exit-1") == [{"id": "s2", "allowed": True}]
    assert report["proved"] == []


def test_a_scenario_that_fails_only_at_a_later_step_counts_as_failed(project):
    first = {"run": "greet", "expect": {"exit": 0}}
    second = {"run": "greet", "args": ["anyone"], "expect": {"stdout": {"json": {"hello": "World"}}}}
    project.add("s1", steps=[first, second])
    report = stubs.check(project.load(), seed=0)
    assert report["ok"] is True and report["proved"] == ["AC-01"]


def test_a_scenario_that_errors_on_a_stub_sets_error(project, write_exec):
    write_exec(project.holdouts / "stubs" / "crashy" / "bin" / "greet", '#!/bin/sh\n"$NAMES_CMD" crash\n')
    project.add("s1")
    project.manifest(stubs=[{"name": "crashy", "path": "stubs/crashy"}])
    report = stubs.check(project.load(), seed=0)
    assert report["error"] is True and report["ok"] is False
    assert report["stubs"][-1] == {"name": "crashy", "passed": [], "errored": ["s1"]}
    assert report["proved"] == []


def test_a_generated_scenario_that_checks_stderr_is_not_empty_fails_on_exit_1(project, write_exec):
    doc = project.doc("gen-refuses", criteria=["AC-02"],
                       steps=[{"run": "greet", "expect": {"exit": 1, "stderr": {"not_empty": True}}}])
    write_exec(project.holdouts / "generators" / "gen", f"#!/bin/sh\ncat <<'END'\n{yaml.safe_dump(doc)}END\n")
    project.manifest(generators=["generators/gen"])
    report = stubs.check(project.load(), seed=0)
    assert passed(report, "exit-1") == []
    assert report["ok"] is True and report["proved"] == ["AC-02"]


def test_a_projects_own_stub_is_run_as_well(project, write_exec):
    write_exec(project.holdouts / "stubs" / "world" / "bin" / "greet", """#!/bin/sh\necho '{"hello": "World"}'\n""")
    project.add("s1")
    project.manifest(stubs=[{"name": "world", "path": "stubs/world"}])
    report = stubs.check(project.load(), seed=0)
    assert [s["name"] for s in report["stubs"]] == [*BUILT_IN, "world"]
    assert passed(report, "world") == [{"id": "s1", "allowed": False}]
    assert report["ok"] is False


def test_no_good_build_is_needed(project):
    project.add("s1")
    assert stubs.check(project.load(), seed=0)["ok"] is True


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def test_the_stubs_are_made_fresh_in_a_temporary_folder_and_removed_after(project, private_tmp, monkeypatch):
    project.add("s1")
    hold = project.load()
    before = sorted(p.relative_to(project.holdouts) for p in project.holdouts.rglob("*"))
    builds = []
    real = stubs.run_suite

    def spy(holdouts, build, **kwargs):
        builds.append(build)
        assert (build / "bin" / "greet").read_text() == stubs.SCRIPTS[kwargs["build_label"]]
        assert (build / "bin" / "greet").stat().st_mode & 0o777 == 0o755
        assert (build / "bin" / "show").is_file()
        return real(holdouts, build, **kwargs)

    monkeypatch.setattr(stubs, "run_suite", spy)
    stubs.check(hold, seed=0)
    assert len(builds) == len(BUILT_IN)
    assert all(private_tmp in b.parents for b in builds)
    assert sorted(p.relative_to(project.holdouts) for p in project.holdouts.rglob("*")) == before
    assert list(private_tmp.iterdir()) == []


def test_the_stub_folders_are_removed_after_an_error_too(project, private_tmp, monkeypatch):
    project.add("s1")
    hold = project.load()

    def boom(holdouts, build, **kwargs):
        raise RuntimeError("fault")

    monkeypatch.setattr(stubs, "run_suite", boom)
    with pytest.raises(RuntimeError):
        stubs.check(hold, seed=0)
    assert list(private_tmp.iterdir()) == []


@pytest.mark.parametrize("name, out, err, code", [
    ("exit-0", b"", b"", 0),
    ("exit-1", b"", b"", 1),
    ("exit-2-stderr", b"", b"stub\n", 2),
    ("echo", b"some input\n", b"", 0),
    ("empty-json", b"{}\n", b"", 0),
])
def test_each_built_in_stub_does_what_its_row_in_the_table_says(tmp_path, name, out, err, code):
    script = tmp_path / name
    script.write_text(stubs.SCRIPTS[name])
    script.chmod(0o755)
    assert stubs.SCRIPTS[name].startswith("#!/bin/sh\n")
    done = subprocess.run([script], input=b"some input\n", capture_output=True, timeout=10)
    assert (done.stdout, done.stderr, done.returncode) == (out, err, code)


def test_the_built_in_stubs_are_the_five_in_the_table():
    assert list(stubs.SCRIPTS) == BUILT_IN == ["exit-0", "exit-1", "exit-2-stderr", "echo", "empty-json"]


def test_the_worked_toys_hidden_tests_fail_on_every_stub_or_are_allowed_to_pass():
    from pathlib import Path

    from airlock_harness import loader

    toy = Path(__file__).resolve().parents[2] / "examples" / "toy" / "holdouts"
    report = stubs.check(loader.load(toy), seed=0)
    assert report["ok"] is True
    assert report["proved"] == ["AC-01", "AC-02", "AC-03", "AC-04", "AC-06"]
    assert {p["id"] for p in passed(report, "exit-2-stderr")} == {
        "ac05-bad-amounts", "ac05-bad-currencies", "ac05-rates-cmd-missing", "ac05-wrong-arguments"}
    assert all(p["allowed"] for p in passed(report, "exit-2-stderr"))


def test_a_scenario_that_says_it_may_pass_a_stub_is_allowed_to_as_one_listed_in_airlock_yaml_is(project):
    project.add("s2", criteria=["AC-02"], may_pass=["exit-1"], **REFUSES)
    report = stubs.check(project.load(), seed=0)
    assert report["ok"] is True
    assert passed(report, "exit-1") == [{"id": "s2", "allowed": True}]
    assert report["proved"] == []
