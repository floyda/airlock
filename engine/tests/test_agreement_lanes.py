"""An agreement lane in the lane file: its shape, its paths, and what its folders may not hold."""
import pytest

from airlock_engine import lanes
from engine_helpers import LANES

AGREE = """\
  agree-tests:
    agree:
      spec:    spec
      cases:   cases
      answers: answers
      format:  cases/answer.schema.json
      readers: [{model: claude-sonnet-5-5}, {model: claude-opus-5-5}]
    credential: {kind: subscription, file: token}
    budgets:    {ticket_usd: 2.00, stage_minutes: 30}
"""


def with_agree(project, text: str = AGREE, base: str = LANES):
    (project / "cases" / "chunk-01").mkdir(parents=True, exist_ok=True)
    (project / "cases" / "answer.schema.json").write_text('{"type": "object"}')
    (project / "answers").mkdir(exist_ok=True)
    (project / "token").write_text("")
    (project / "token").chmod(0o600)
    (project / "lanes.yaml").write_text(base.replace("graphs:\n", text + "graphs:\n", 1))
    return lanes.load(project / "lanes.yaml")


def test_a_lane_with_agree_is_an_agreement_lane_with_its_paths_beside_the_lane_file(project):
    config = with_agree(project)
    assert list(config.lanes) == ["toy"] and list(config.agree) == ["agree-tests"] and config.joint == {}
    lane = config.agree["agree-tests"]
    here = project.resolve()
    assert (lane.agree.spec, lane.agree.cases, lane.agree.answers) == (here / "spec", here / "cases", here / "answers")
    assert lane.agree.format == here / "cases" / "answer.schema.json"
    assert [each.model for each in lane.agree.readers] == ["claude-sonnet-5-5", "claude-opus-5-5"]
    assert lane.credential.file == here / "token"
    assert lane.budgets.ticket_usd == 2.0 and lane.budgets.stage_minutes == 30 and lane.budgets.cap == "engine"
    assert lane.web_search is False and lane.packages == ()
    assert config.agree_hash("agree-tests").startswith("sha256:")
    assert config.agree_hash("agree-tests") != config.graph_hash("toy")


def test_a_lane_file_may_hold_only_an_agreement_lane(tmp_path):
    (tmp_path / "spec").mkdir()
    config = with_agree(tmp_path, base="version: 1\nlanes:\ngraphs:\n  {}\n")
    assert config.lanes == {} and list(config.agree) == ["agree-tests"]
    assert lanes.problems(config) == []


def test_an_agreement_lane_may_put_its_hard_cap_at_the_meter(project):
    lane = with_agree(project, AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter, hard_usd: 3}")
                      ).agree["agree-tests"]
    assert lane.budgets.cap == "meter" and lane.budgets.hard() == 3.0
    lane = with_agree(project, AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}")).agree["agree-tests"]
    assert lane.budgets.hard() == 3.0   # one and a half times ticket_usd, as for a ticket lane


ONLY = "lanes.agree-tests: a lane with agree is an agreement lane and takes only agree, credential, budgets, cache and network; it has: "


@pytest.mark.parametrize("old, new, says", [
    ("readers: [{model: claude-sonnet-5-5}, {model: claude-opus-5-5}]", "readers: [{model: claude-sonnet-5-5}]",
     "lanes.agree-tests.agree.readers"),
    ("readers: [{model: claude-sonnet-5-5}, {model: claude-opus-5-5}]", "readers: [{model: a}, {name: b}]",
     "lanes.agree-tests.agree.readers"),
    ("      answers: answers\n", "", "lanes.agree-tests.agree.answers"),
    ("    credential: {kind: subscription, file: token}\n", "", "lanes.agree-tests.credential"),
    ("stage_minutes: 30}", "stage_minutes: 30, iterations: 3}", "lanes.agree-tests.budgets.iterations"),
    ("stage_minutes: 30}", "stage_minutes: 30, cap: meter, hard_usd: 1}",
     "lanes.agree-tests.budgets: hard_usd is the wall behind ticket_usd"),
    ("    budgets:", "    repo: {forge: local, name: x.git, base: main}\n    graph: default\n    budgets:",
     ONLY + "repo, graph"),
    ("    budgets:", "    web_search: true\n    budgets:", ONLY + "web_search"),
    ("    budgets:", "    inputs: {}\n    budgets:", ONLY + "inputs"),
    ("      answers: answers\n", "      answers: answers\n      case_kb: 0\n", "lanes.agree-tests.agree.case_kb"),
    ("      answers: answers\n", "      answers: answers\n      case_kb: 1025\n", "lanes.agree-tests.agree.case_kb"),
    ("      answers: answers\n", "      answers: answers\n      case_kb: 128\n      chunk_kb: 4097\n",
     "lanes.agree-tests.agree.chunk_kb"),
])
def test_a_bad_agreement_lane_is_refused_naming_the_setting(project, old, new, says):
    assert old in AGREE
    with pytest.raises(lanes.LaneError) as caught:
        with_agree(project, AGREE.replace(old, new))
    assert any(problem.startswith(says) for problem in caught.value.problems), caught.value.problems


def test_a_lane_without_case_kb_or_chunk_kb_takes_64_kb_a_case_and_384_kb_a_chunk(project):
    agree = with_agree(project).agree["agree-tests"].agree
    assert (agree.case_kb, agree.chunk_kb) == (64, 384)


def test_a_lane_may_raise_case_kb_and_chunk_kb(project):
    text = AGREE.replace("      answers: answers\n", "      answers: answers\n      case_kb: 128\n      chunk_kb: 1024\n")
    agree = with_agree(project, text).agree["agree-tests"].agree
    assert (agree.case_kb, agree.chunk_kb) == (128, 1024)


def test_a_lane_whose_chunk_kb_is_below_its_case_kb_is_refused(project):
    text = AGREE.replace("      answers: answers\n", "      answers: answers\n      case_kb: 512\n")
    with pytest.raises(lanes.LaneError) as caught:
        with_agree(project, text)
    assert any("chunk_kb" in problem and "must not be below case_kb" in problem for problem in caught.value.problems)


@pytest.mark.parametrize("name", ["../../x", "x y"])
def test_an_agreement_lane_s_name_must_be_one_a_run_and_its_folder_can_take(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        with_agree(project, AGREE.replace("  agree-tests:", f'  "{name}":'))
    assert caught.value.problems == [f"lanes.{name}: an agreement lane's name is 1 to 64 characters from A-Z a-z 0-9 . _ -"]


def test_a_good_agreement_lane_beside_a_ticket_lane_has_no_problems(project):
    assert lanes.problems(with_agree(project)) == []


def test_missing_folders_and_format_of_an_agreement_lane_are_problems(project):
    config = with_agree(project, AGREE.replace("spec:    spec", "spec:    nowhere")
                        .replace("cases:   cases", "cases:   no-cases").replace("answers: answers", "answers: no-answers")
                        .replace("format:  cases/answer.schema.json", "format:  no.json"))
    here = project.resolve()
    assert lanes.problems(config) == [f"lane agree-tests: spec is not a folder: {here / 'nowhere'}",
                                      f"lane agree-tests: cases is not a folder: {here / 'no-cases'}",
                                      f"lane agree-tests: answers is not a folder: {here / 'no-answers'}",
                                      f"lane agree-tests: format is not a file: {here / 'no.json'}"]


def test_a_missing_credential_file_of_an_agreement_lane_is_a_problem(project):
    config = with_agree(project)
    (project / "token").unlink()
    assert lanes.problems(config) == [f"lane agree-tests: credential file not found: {project.resolve() / 'token'}"]


SPEC_CASES = "spec is inside, or holds, an agreement lane's cases or answers; a worker or a reader would be handed them"


def test_a_ticket_lane_s_spec_that_holds_an_agreement_lane_s_cases_or_answers_is_a_problem(project):
    for key in ("cases", "answers"):
        (project / "spec" / key).mkdir(exist_ok=True)
        config = with_agree(project, AGREE.replace(f"{key}:   {key}" if key == "cases" else "answers: answers",
                                                   f"{key}: spec/{key}"))
        found = lanes.problems(config)
        assert f"lane toy: {SPEC_CASES}" in found, found
        assert f"lane agree-tests: {SPEC_CASES}" in found, found


@pytest.mark.parametrize("spec, says", [
    (".", "lane agree-tests: spec holds the lane file's folder; the run records and the lane file would be handed to a worker"),
    ("holdouts", "lane agree-tests: spec is inside, or holds, hidden tests; a worker would be handed them"),
    ("tickets/..", "lane agree-tests: spec holds a tickets folder"),
])
def test_an_agreement_lane_s_spec_is_held_to_a_ticket_lane_s_rules(project, spec, says):
    found = lanes.problems(with_agree(project, AGREE.replace("spec:    spec", f"spec:    {spec}")))
    assert says in found, found


def test_an_agreement_lane_s_spec_that_holds_its_credential_file_is_a_problem(project):
    (project / "spec" / "token").write_text("")
    found = lanes.problems(with_agree(project, AGREE.replace("file: token", "file: spec/token")))
    assert "lane agree-tests: spec holds a credential file" in found and "lane toy: spec holds a credential file" in found


def test_an_agreement_lane_s_credential_file_is_among_the_lane_file_s_credential_files(project):
    assert project.resolve() / "token" in lanes.credential_files(with_agree(project))
