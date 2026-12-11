import pytest
import yaml
from pydantic import ValidationError

from airlock_harness.models import Manifest, Match, Scenario

MANIFEST = {"project": "tiny", "criteria": ["AC-01"], "entry_points": {"greet": "bin/greet"}}
SCENARIO = {"id": "s1", "criteria": ["AC-01"], "steps": [{"run": "greet"}]}


def test_minimal_manifest_and_scenario_load_with_defaults():
    assert Manifest.model_validate(MANIFEST).twins == {}
    step = Scenario.model_validate(SCENARIO).steps[0]
    assert (step.args, step.stdin, step.timeout, step.save_stdout) == ([], "", 10, None)


def test_unknown_members_are_refused():
    with pytest.raises(ValidationError):
        Manifest.model_validate(MANIFEST | {"extra": 1})
    with pytest.raises(ValidationError):
        Scenario.model_validate(SCENARIO | {"steps": [{"run": "greet", "retries": 3}]})


@pytest.mark.parametrize("path", ["/etc/passwd", "../x", "a/../../x", "", "a\\b"])
def test_paths_must_stay_inside_the_folder(path):
    with pytest.raises(ValidationError):
        Manifest.model_validate(MANIFEST | {"entry_points": {"greet": path}})
    with pytest.raises(ValidationError):
        Scenario.model_validate(SCENARIO | {"steps": [{"run": "greet", "save_stdout": path}]})
    with pytest.raises(ValidationError):
        Scenario.model_validate(SCENARIO | {"steps": [{"run": "greet", "files": {path: "in.txt"}}]})


def test_a_match_takes_exactly_one_form():
    assert Match.model_validate({"json": None}).kind == "json"
    assert Match.model_validate({"exact": "a\n"}).value == "a\n"
    for bad in ({}, {"exact": "a", "json": 1}, {"regex": "a"}, {"exact": 5}, {"file": "../x"}):
        with pytest.raises(ValidationError):
            Match.model_validate(bad)


def test_arguments_must_be_strings():
    with pytest.raises(ValidationError):
        Scenario.model_validate(SCENARIO | {"steps": [{"run": "greet", "args": [10]}]})


@pytest.mark.parametrize("name", ["", "-x", "a b", "x" * 65])
def test_names_follow_the_rule(name):
    with pytest.raises(ValidationError):
        Scenario.model_validate(SCENARIO | {"id": name})


def test_timeout_has_bounds():
    for bad in (0, -1, 601):
        with pytest.raises(ValidationError):
            Scenario.model_validate(SCENARIO | {"steps": [{"run": "greet", "timeout": bad}]})


@pytest.mark.parametrize("text", [
    "json: 2026-12-04",            # a date
    "json: {when: 2026-12-04 10:00:00}",
    "json: !!set {a: null}",
    "json: !!binary aGk=",
    "json: {1: one}",              # a key that is not text
    "json: [.nan]",
    "json: .inf",
])
def test_a_json_match_takes_only_json_values(text):
    with pytest.raises(ValidationError):
        Match.model_validate(yaml.safe_load(text))


def test_a_json_match_accepts_plain_json_values():
    value = {"a": [1, 2.5, "x", None, True, {"b": {}}], "c": []}
    assert Match.model_validate({"json": value}).value == value


def test_not_empty_takes_only_true():
    assert Match.model_validate({"not_empty": True}).kind == "not_empty"
    for bad in (False, "yes", 1, None):
        with pytest.raises(ValidationError):
            Match.model_validate({"not_empty": bad})


def test_json_has_takes_a_json_object_and_nothing_else():
    assert Match.model_validate({"json_has": {"code": "X"}}).kind == "json_has"
    for bad in ([1], "text", 1, None, {}, {"a": float("nan")}):
        with pytest.raises(ValidationError):
            Match.model_validate({"json_has": bad})


def test_a_check_match_takes_a_checker_name():
    match = Match.model_validate({"check": "verifies-with-test-key"})
    assert (match.kind, match.value) == ("check", "verifies-with-test-key")
    assert Manifest.model_validate(MANIFEST | {"checkers": {"agrees": "checkers/agrees"}}).checkers == {
        "agrees": "checkers/agrees"}


@pytest.mark.parametrize("bad", ["checkers/agrees", "../x", "", "a b", "-x", 5, True, None, ["agrees"]])
def test_a_check_match_refuses_a_path_or_anything_that_is_not_a_name(bad):
    with pytest.raises(ValidationError):
        Match.model_validate({"check": bad})


def test_a_checkers_path_must_stay_inside_the_folder():
    with pytest.raises(ValidationError):
        Manifest.model_validate(MANIFEST | {"checkers": {"agrees": "../agrees"}})
