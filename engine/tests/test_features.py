"""`airlock features`: every optional setting of each lane, whether it is used, the release it came in and what it does;
and `reviewed` in the lane file, which has `airlock check` say when airlock has newer ones."""
import re
import subprocess
from pathlib import Path

import pytest

from airlock_engine import __version__, checks, cli, features, lanes
from engine_helpers import GATE, LANES

ROOT = Path(__file__).resolve().parents[2]
TOY = ROOT / "examples" / "toy" / "lanes.yaml"

AGREE = """\
version: 1
lanes:
  agree-tests:
    agree:
      spec: spec
      cases: cases
      answers: answers
      format: format.json
      readers: [{model: a}, {model: b}]
      scenarios: {template: t.yaml, holdouts: holdouts}
      judge: false
      recheck: {model: a, usd: 0.30, sample: 0}
      relook: {}
    credential: {kind: subscription, command: [zqx-print-secret, zqx-name]}
    budgets: {ticket_usd: 2.00, stage_minutes: 30, cap: meter}
"""
JOINT = """\
version: 1
lanes:
  both:
    inputs:
      one: {repo: {forge: github, name: o/one, base: main}, build: {command: b, built_dir: out}, packages: [packages.example]}
      two: {repo: {forge: github, name: o/two, base: main}, build: {command: b, built_dir: out}}
    holdouts: holdouts
"""


def written(folder: Path, text: str) -> lanes.Config:
    (folder / "lanes.yaml").write_text(text)
    return lanes.load(folder / "lanes.yaml")


def used(config: lanes.Config, part: str) -> dict[str, tuple[str, str]]:
    """Each setting printed for a lane, or for the whole file: its state and its value."""
    (uses,) = [uses for heading, uses in features.lane_file(config) if heading.startswith(part)]
    return {use.name: (use.state, use.value) for use in uses}


def every_model() -> set[type]:
    found, left = set(), [lanes._File, lanes.Lane, lanes.Joint, lanes.Agreement]
    while left:
        model = left.pop()
        if model not in found:
            found.add(model)
            left += [each for field in model.model_fields.values() for each in features.models(field.annotation)]
    return found


def test_every_optional_setting_a_lane_file_may_have_is_listed_and_nothing_else_is():
    optional = {f"{model.__name__}.{name}" for model in every_model() for name, _ in features.optional(model)}
    assert optional - features.NOT_LISTED == set(features.SETTINGS), \
        "give each new optional setting of lanes.py a line in features.SETTINGS, with the release it will be in"
    assert features.NOT_LISTED <= optional


def test_a_setting_with_no_line_in_the_list_is_found_wherever_it_is_in_the_lane_file():
    # The walk above reaches the settings inside others, and those inside a mapping of names.
    assert {lanes.Relook, lanes.PipelineLog, lanes.Input, lanes.Footprint, lanes.Notify, lanes.Reader} <= every_model()


def test_each_setting_says_what_it_does_in_one_short_line():
    for key, setting in features.SETTINGS.items():
        assert setting.says and "\n" not in setting.says and len(setting.says) <= 100, key


def test_each_setting_names_a_release_in_the_changelog_or_the_one_to_come():
    released = re.findall(r"^## (\d+\.\d+\.\d+) \(", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert __version__ in released
    to_come = {each.since for each in features.SETTINGS.values()} - set(released)
    assert len(to_come) <= 1 and all(features.release(each) > features.release(__version__) for each in to_come)


# How many settings each release came with. A release that is out gains none: a new setting is of the next one, or an
# owner who went through this one would never be told of it. The pull request that cuts a release adds its line.
CAME_WITH = {"0.1.0": 15, "0.2.0": 2, "0.3.0": 2, "0.4.0": 22, "0.5.0": 17, "0.6.0": 3, "0.7.0": 7}


def test_a_setting_added_after_a_release_is_never_listed_as_that_release_s():
    out = [each.since for each in features.SETTINGS.values()
           if features.release(each.since) <= features.release(__version__)]
    assert {each: out.count(each) for each in out} == CAME_WITH


def test_the_toy_s_ticket_lanes_are_shown_as_they_are():
    config = lanes.load(TOY)
    toy, gate = used(config, "lane toy:"), used(config, "lane toy-gate:")
    for name in ("protected", "sabotage", "lessons", "images", "review", "footprint", "repo.allow_workflows"):
        assert toy[name] == ("off", ""), name
    assert toy["carry"] == toy["web_search"] == ("default", "on")
    assert toy["cache"] == ("default", "5m") and toy["budgets.follow_hours"] == ("default", "24")
    assert toy["repo.pipelines"] == ("on", "ignore") and gate["repo.pipelines"] == ("on", "gate")
    assert gate["budgets.pipeline_minutes"] == ("on", "15") and gate["pipeline_log"][0] == "default"


def test_the_toy_s_agreement_lane_is_shown_as_it_is():
    agree = used(lanes.load(TOY), "lane agree-tests:")
    for name in ("agree.scenarios", "agree.explain", "agree.recheck", "agree.relook", "agree.image"):
        assert agree[name] == ("off", ""), name
    assert agree["agree.case_kb"] == ("default", "64") and agree["credential.file"] == ("on", "")


def test_a_setting_the_lane_has_is_on_with_its_value_and_one_switched_off_is_off(tmp_path):
    agree = used(written(tmp_path, AGREE), "lane agree-tests")
    assert agree["agree.recheck"] == ("on", "") and agree["agree.recheck.sample"] == ("off", "0")
    assert agree["agree.judge"] == ("off", "")
    assert agree["budgets.cap"] == ("on", "meter")


def test_a_setting_given_as_an_empty_mapping_is_on_and_those_inside_it_are_at_their_defaults(tmp_path):
    agree = used(written(tmp_path, AGREE), "lane agree-tests")
    assert agree["agree.relook"] == ("on", "") and agree["agree.relook.max"] == ("default", "10")


def test_a_setting_airlock_goes_by_when_it_is_left_out_is_a_default_not_off(tmp_path):
    config = written(tmp_path, GATE.replace(", pipelines: gate", ""))
    lane = used(config, "lane toy")
    assert lane["repo.pipelines"] == ("default", "gate") and lane["budgets.pipeline_minutes"] == ("default", "30")
    assert used(written(tmp_path, AGREE), "lane agree-tests")["budgets.hard_usd"] == ("default", "1.5 x ticket_usd")
    assert used(config, "the whole file")["base_image"] == ("default", "airlock-base:dev")


def test_a_setting_a_lane_cannot_use_is_left_out(tmp_path):
    local = used(written(tmp_path, LANES), "lane toy")
    for name in ("repo.host", "repo.pipelines", "budgets.pipeline_minutes", "pipeline_log", "budgets.hard_usd"):
        assert name not in local
    assert "agree.judge" not in used(lanes.load(TOY), "lane agree-tests")
    assert used(written(tmp_path, GATE), "lane toy")["repo.host"] == ("on", "gitlab.example.com")


def test_a_joint_lane_s_inputs_are_each_shown(tmp_path):
    joint = used(written(tmp_path, JOINT), "lane both: a joint lane")
    assert joint["test_minutes"] == ("default", "30") and joint["run_on"] == ("default", "the airlock base image")
    assert joint["inputs.one.packages"] == ("on", "") and joint["inputs.two.packages"] == ("off", "")
    assert joint["inputs.two.repo.pipelines"] == ("default", "gate")


def test_neither_a_credential_command_nor_a_path_is_printed(tmp_path):
    text = features.text(written(tmp_path, AGREE))
    assert "credential.command" in text and "zqx" not in text
    assert "claude-token" not in features.text(lanes.load(TOY))


def test_features_prints_every_lane_with_each_setting_s_state_release_and_line_and_starts_nothing(monkeypatch, capsys):
    def refuse(*given, **said):
        raise AssertionError("a program was started")
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    before = sorted(TOY.parent.rglob("*"))
    assert cli.main(["features", "--lanes", str(TOY)]) == 0
    out = capsys.readouterr().out
    for name in ("toy", "toy-key", "toy-gate"):
        assert f"lane {name}: a ticket lane\n" in out
    assert "lane agree-tests: an agreement lane\n" in out
    assert re.search(r"^  off +sabotage +0\.5\.0 +saboteurs break a passed attempt", out, re.M)
    assert re.search(r"^  default +cache: 5m +0\.5\.0 ", out, re.M)
    assert f"write `reviewed: {__version__}`" in out and "new: " not in out
    assert sorted(TOY.parent.rglob("*")) == before


def test_what_is_off_comes_first_in_each_lane():
    for _, uses in features.lane_file(lanes.load(TOY)):
        states = [use.state for use in uses]
        assert states == sorted(states, key=["off", "default", "on"].index)


def test_features_on_a_lane_file_that_does_not_load_says_why(tmp_path, capsys):
    (tmp_path / "lanes.yaml").write_text("version: 2\nlanes: {}\n")
    assert cli.main(["features", "--lanes", str(tmp_path / "lanes.yaml")]) == 2
    assert "version" in capsys.readouterr().err


def said(project: Path, reviewed: str | None) -> list[str]:
    """The notes `airlock check` gives about reviewing the lane file."""
    (project / "lanes.yaml").write_text((f"reviewed: {reviewed}\n" if reviewed else "") + LANES)
    assert checks.problems(project / "lanes.yaml") == []
    return [note for note in checks.notes(project / "lanes.yaml") if "reviewed" in note]


def test_check_says_nothing_of_newer_settings_when_the_lane_file_has_no_reviewed_line(project):
    assert said(project, None) == []


def test_check_adds_one_note_when_airlock_has_settings_newer_than_the_lane_file_was_reviewed_for(project):
    # On a local lane, 0.5.0 added carry, sabotage, cache and network.
    later = sum((0, 5, 0) < features.release(features.SETTINGS[key].since) <= features.release(__version__) for key in
                ("Lane.lessons", "Budgets.follow_hours", "Lane.quality"))
    assert said(project, "0.4.0") == [
        f"this airlock has {4 + later} settings newer than reviewed: 0.4.0; run `airlock features --lanes "
        f"{(project / 'lanes.yaml').resolve()}` to see what they do"]


def test_a_setting_new_to_two_lanes_counts_once(project):
    lane = LANES[LANES.index("  toy:"):LANES.index("graphs:")]
    two = LANES.replace("graphs:", lane.replace("  toy:", "  other:", 1) + "graphs:")
    one = features.newer(written(project, "reviewed: 0.4.0\n" + LANES))
    assert features.newer(written(project, "reviewed: 0.4.0\n" + two)) == one and "Lane.sabotage" in one


def test_check_says_nothing_once_the_lane_file_is_reviewed_for_this_release(project):
    assert said(project, __version__) == []


def test_settings_added_between_releases_are_shown_at_once_and_noted_by_check_when_their_release_is_out(
        project, monkeypatch):
    """`reviewed` never names a release still being made, so one added to it later cannot be missed."""
    monkeypatch.setattr(features, "__version__", "0.5.0")
    monkeypatch.setitem(features.SETTINGS, "Lane.lessons", features.Setting("0.6.0", "the first one added"))
    file = written(project, "reviewed: 0.5.0\n" + LANES)
    text = features.text(file)
    assert "new: the first one added" in text and "0.5.0 with changes not released yet" in text
    assert "write `reviewed: 0.6.0`" not in text and features.notes(file) == []
    (early,) = features.notes(written(project, "reviewed: 0.6.0\n" + LANES))
    assert "later than this airlock, 0.5.0" in early
    monkeypatch.setitem(features.SETTINGS, "Lane.carry", features.Setting("0.6.0", "added after the owner looked"))
    monkeypatch.setattr(features, "__version__", "0.6.0")
    file = written(project, "reviewed: 0.5.0\n" + LANES)
    assert "newer than reviewed: 0.5.0" in features.notes(file)[0] and "write `reviewed: 0.6.0`" in features.text(file)
    assert {"Lane.lessons", "Lane.carry"} <= features.newer(file)


def test_a_note_about_newer_settings_never_stops_a_run(project, capsys):
    assert said(project, "0.1.0")   # and it has no problems
    assert checks.problems(project / "lanes.yaml", starting=True) == []


def test_check_notes_a_reviewed_release_later_than_this_airlock(project):
    (note,) = said(project, "99.0.0")
    assert note.startswith(f"reviewed: 99.0.0 is later than this airlock, {__version__}")


def test_features_marks_the_settings_newer_than_the_file_was_reviewed_for(project, monkeypatch):
    text = features.text(written(project, "reviewed: 0.4.0\n" + LANES))
    assert re.search(r"^  off +sabotage +0\.5\.0 +new: saboteurs", text, re.M)
    assert re.search(r"^  off +protected +0\.4\.0 +paths a worker", text, re.M)
    assert "Last reviewed for 0.4.0: " in text and f"write `reviewed: {__version__}`" in text
    monkeypatch.setattr(features, "__version__", features.newest())   # once the next release is out
    done = features.text(written(project, f"reviewed: {features.newest()}\n" + LANES))
    assert "nothing here is newer" in done and "new: " not in done and "Once you have chosen" not in done


def test_releases_are_compared_as_numbers_not_as_text():
    assert features.release("0.10.0") > features.release("0.9.0")


@pytest.mark.parametrize("given", ["0.5", "5", "v0.5.0", "0.5.0-rc1", "latest", "[0, 5, 0]", "'0.5.0\n'"])
def test_a_reviewed_that_is_not_a_release_is_refused_saying_how_to_write_one(project, given):
    with pytest.raises(lanes.LaneError) as refused:
        written(project, f"reviewed: {given}\n" + LANES)
    assert "such as 0.5.0" in str(refused.value)


def test_moving_reviewed_on_changes_no_lane_s_settings(project):
    before = written(project, "reviewed: 0.4.0\n" + LANES).graph_hash("toy")
    assert written(project, "reviewed: 0.5.0\n" + LANES).graph_hash("toy") == before
