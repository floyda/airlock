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


def test_a_repeated_key_in_a_scenario_is_refused(project):
    (project.holdouts / "scenarios" / "s1.yaml").write_text(
        "id: s1\ncriteria: [AC-01]\nsteps:\n  - run: greet\n    expect: {exit: 0, exit: 1}\n")
    with pytest.raises(HoldoutsError, match=r"s1.yaml: key 'exit' is repeated"):
        project.load()


def test_a_repeated_key_in_the_manifest_is_refused(project):
    text = (project.holdouts / "airlock.yaml").read_text()
    (project.holdouts / "airlock.yaml").write_text(text + "project: other\n")
    with pytest.raises(HoldoutsError, match=r"airlock.yaml: key 'project' is repeated"):
        project.load()


@pytest.mark.parametrize("where", ["fixtures/link.txt", "twins/link", "scenarios/link.yaml", "deep/er/link"])
def test_a_link_anywhere_in_the_folder_is_refused(project, where):
    project.add("s1")
    link = project.holdouts / where
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(project.holdouts / "scenarios" / "s1.yaml")
    with pytest.raises(HoldoutsError, match=f"{where}: is a link"):
        project.load()


def test_a_linked_folder_is_refused(project):
    (project.holdouts / "fixtures" / "more").symlink_to(project.holdouts / "twins")
    with pytest.raises(HoldoutsError, match="fixtures/more: is a link"):
        project.load()


def test_a_yml_scenario_file_is_refused_not_ignored(project):
    project.add("s1")
    (project.holdouts / "scenarios" / "s1.yaml").rename(project.holdouts / "scenarios" / "s1.yml")
    with pytest.raises(HoldoutsError, match=r"scenarios/s1.yml: .*\.yaml"):
        project.load()


def test_a_scenario_that_expects_nothing_is_refused(project):
    project.add("s1", steps=[{"run": "greet"}, {"run": "greet", "expect": {}}])
    with pytest.raises(HoldoutsError, match="scenario s1: no step expects anything"):
        project.load()


def test_expecting_a_twin_not_to_be_called_is_an_expectation(project):
    project.add("s1", steps=[{"run": "greet"}, {"run": "greet", "expect": {"twin_calls": {"names": []}}}])
    assert project.load().scenarios[0].id == "s1"


def test_a_scenario_in_a_subfolder_is_refused_not_ignored(project):
    project.add("s1")
    (project.holdouts / "scenarios" / "more").mkdir()
    (project.holdouts / "scenarios" / "s1.yaml").rename(project.holdouts / "scenarios" / "more" / "s1.yaml")
    with pytest.raises(HoldoutsError, match="scenarios/more: scenario files go directly in scenarios/"):
        project.load()
