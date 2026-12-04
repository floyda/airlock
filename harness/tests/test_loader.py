import pytest

from airlock_harness import loader
from airlock_harness.loader import HoldoutsError


def test_loads_a_valid_folder(project):
    project.add("s1")
    project.add("s2")
    hold = project.load()
    assert [s.id for s in hold.scenarios] == ["s1", "s2"]
    assert hold.manifest.project == "tiny"


def test_a_folder_with_no_scenarios_loads(project):
    assert project.load().scenarios == []


@pytest.mark.parametrize("change, message", [
    ({"criteria": ["AC-99"]}, "unknown criterion AC-99"),
    ({"steps": [{"run": "nope"}]}, "unknown entry point nope"),
    ({"steps": [{"run": "greet", "env": {"NAMES_CMD": "{twin:ghost}"}}]}, "unknown twin ghost"),
    ({"steps": [{"run": "greet", "args": ["{twin:ghost}"]}]}, "unknown twin ghost"),
    ({"steps": [{"run": "greet", "expect": {"twin_calls": {"ghost": []}}}]}, "unknown twin ghost"),
    ({"twin_env": {"ghost": {}}}, "unknown twin ghost"),
    ({"steps": [{"run": "greet", "files": {"in.txt": "missing.txt"}}]}, "fixture missing.txt is missing"),
    ({"steps": [{"run": "greet", "expect": {"stdout": {"file": "missing.txt"}}}]}, "fixture missing.txt is missing"),
    ({"steps": [{"run": "greet", "bogus": 1}]}, "scenarios/s1.yaml"),
])
def test_bad_scenarios_are_refused(project, change, message):
    project.add("s1", **change)
    with pytest.raises(HoldoutsError, match=message):
        project.load()


def test_duplicate_ids_are_refused(project):
    project.add("s1")
    project.add("s1", filename="copy")
    with pytest.raises(HoldoutsError, match="id is used twice"):
        project.load()


def test_every_problem_is_reported_at_once(project):
    project.add("s1", criteria=["AC-98"])
    project.add("s2", criteria=["AC-99"])
    with pytest.raises(HoldoutsError) as caught:
        project.load()
    assert "AC-98" in str(caught.value) and "AC-99" in str(caught.value)


def test_missing_manifest_and_bad_yaml_are_refused(project):
    (project.holdouts / "scenarios" / "bad.yaml").write_text("id: [unclosed\n")
    with pytest.raises(HoldoutsError, match="bad.yaml"):
        project.load()
    (project.holdouts / "airlock.yaml").unlink()
    with pytest.raises(HoldoutsError, match="no airlock.yaml"):
        project.load()


def test_a_twin_must_be_executable(project):
    (project.holdouts / "twins" / "names").chmod(0o644)
    with pytest.raises(HoldoutsError, match="twin twins/names is missing or not executable"):
        project.load()


def test_broken_builds_are_checked(project):
    project.manifest(broken_builds=[{"name": "b", "path": "broken/b", "must_fail": ["AC-77"]}])
    with pytest.raises(HoldoutsError) as caught:
        project.load()
    assert "folder broken/b is missing" in str(caught.value)
    assert "unknown criterion AC-77" in str(caught.value)


def test_repeated_criteria_are_refused(project):
    project.manifest(criteria=["AC-01", "AC-01"])
    with pytest.raises(HoldoutsError, match="criteria ids repeat"):
        project.load()
