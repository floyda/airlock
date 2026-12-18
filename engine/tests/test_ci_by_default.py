"""The project's own CI decides a pass unless the owner says otherwise (airlock-lab design note
2026-12-16-airlock-project-ci-by-default-design.md)."""
import dataclasses

import pytest
import yaml

from airlock_engine import checks, forge, lanes, report
from airlock_engine.summary import summarise
from engine_helpers import GATE, GITHUB_GATE, LANES
from test_carried_gate import _event, _started
from test_checks import Lab
from test_cli import init
from test_stages_host import Piped, deliverable, pipeline_events, run

GITHUB = LANES.replace("{forge: local, name: origin.git, base: main}", "{forge: github, name: o/r, base: main%s}")
GITLAB = LANES.replace("{forge: local, name: origin.git, base: main}",
                       "{forge: gitlab, host: gitlab.example.com, name: g/p, base: main%s}")
NOTE = f"lane toy: {checks.NO_GATE_NOTE}"


def graph_problems(project, text) -> list[str]:
    """What check says of the lane's graph against its pipelines setting."""
    (project / "lanes.yaml").write_text(text)
    config = lanes.load(project / "lanes.yaml")
    return checks._gate_problems(config, "toy", config.lanes["toy"])


def test_init_writes_a_github_lane_with_pipelines_gate_and_the_gate_graph(tmp_path):
    assert init(tmp_path, "--lane", "thing") == 0
    written = yaml.safe_load((tmp_path / "host" / "lanes.yaml").read_text())
    lane = written["lanes"]["thing"]
    assert lane["repo"]["forge"] == "github" and lane["repo"]["pipelines"] == "gate" and lane["graph"] == "gate"


def test_init_writes_a_gitlab_lane_with_pipelines_gate_and_the_gate_graph(tmp_path):
    # The GitLab lane is the commented line beside the GitHub one: taken in place of it, it is a gate lane too.
    assert init(tmp_path, "--lane", "thing") == 0
    text = (tmp_path / "host" / "lanes.yaml").read_text()
    (gitlab,) = [line for line in text.splitlines() if line.lstrip().startswith("# repo:") and "forge: gitlab" in line]
    repo = yaml.safe_load(gitlab.split("# repo:", 1)[1].split("#", 1)[0])
    assert repo["pipelines"] == "gate"
    assert yaml.safe_load(text)["lanes"]["thing"]["graph"] == "gate"


@pytest.mark.parametrize("forge_name, name", [("github", "o/r"), ("gitlab", "g/p")])
def test_a_github_or_gitlab_lane_that_leaves_pipelines_out_is_a_gate_lane(forge_name, name):
    assert lanes.Repo(forge=forge_name, name=name, base="main").pipelines == "gate"
    assert lanes.Repo(forge=forge_name, name=name, base="main").pipeline_rule == "gate"
    assert lanes.Repo(forge="local", name="origin.git", base="main").pipelines is None


def test_check_refuses_a_lane_that_leaves_pipelines_out_and_whose_graph_is_not_a_gate_graph(project):
    for text in (GITHUB % "", GITLAB % ""):
        assert graph_problems(project, text) == [
            "lane toy: pipelines: gate needs its graph's build loop to end on the pipeline stage: "
            "until: {pipeline: passed}"]
    for text in (GITHUB_GATE.replace(", pipelines: gate}", "}"), GATE.replace(", pipelines: gate}", "}")):
        assert graph_problems(project, text) == []


def test_a_lane_that_allows_workflows_must_say_its_ci_does_not_decide_a_pass():
    with pytest.raises(ValueError, match="allow_workflows cannot go with pipelines: gate, the default"):
        lanes.Repo(forge="github", name="o/r", base="main", allow_workflows=True)
    assert lanes.Repo(forge="github", name="o/r", base="main", allow_workflows=True, pipelines="ignore").allow_workflows


def test_ignore_is_for_github_and_the_gitlab_values_for_gitlab():
    with pytest.raises(ValueError, match="on a gitlab repo, pipelines takes gate, on_pass, skip or run"):
        lanes.Repo(forge="gitlab", name="g/p", base="main", pipelines="ignore")
    for value in ("on_pass", "skip", "run"):
        with pytest.raises(ValueError, match="on a github repo, pipelines takes gate or ignore"):
            lanes.Repo(forge="github", name="o/r", base="main", pipelines=value)
    with pytest.raises(ValueError, match="pipelines is only for a gitlab or github repo"):
        lanes.Repo(forge="local", name="origin.git", base="main", pipelines="ignore")


@pytest.mark.parametrize("text, value", [(GITHUB, "ignore"), (GITLAB, "on_pass"), (GITLAB, "skip"), (GITLAB, "run")])
def test_check_notes_a_lane_that_sets_pipelines_to_ignore_on_pass_skip_or_run(project, text, value):
    (project / "lanes.yaml").write_text(text % f", pipelines: {value}")
    found = checks.notes(project / "lanes.yaml", actions=lambda name: False, forges=Lab())
    assert NOTE in found
    assert NOTE == ("lane toy: the project's own CI does not decide whether a run passes: a run whose CI is red is "
                    "delivered as a ready pull request")


def test_a_gate_lane_and_a_local_lane_get_no_note_that_the_project_s_ci_does_not_decide(project):
    for text in (GITHUB_GATE, GATE, LANES):
        (project / "lanes.yaml").write_text(text)
        found = checks.notes(project / "lanes.yaml", actions=lambda name: True, forges=Lab())
        assert NOTE not in found


def test_a_github_lane_with_pipelines_ignore_reads_no_workflow_runs(project, tmp_path):
    # The check accepts it on a graph with no pipeline stage, and refuses one with a pipeline stage.
    assert graph_problems(project, GITHUB % ", pipelines: ignore") == []
    assert graph_problems(project, GITHUB_GATE.replace("pipelines: gate", "pipelines: ignore")) == [
        "lane toy: its graph has a pipeline stage, which is only for a lane with pipelines: gate"]
    # GitHub's forge starts and reads nothing for a pass, and delivery records it was not waited for.
    assert forge.GitHub().pipeline_for("o/r", "ticket/T-001-1", "0" * 40) is None
    (project / "lanes.yaml").write_text(LANES)   # the local forge holds the branch; the lane says GitHub
    ctx = deliverable(project, tmp_path)
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"forge": "github",
                                                                                    "pipelines": "ignore"})})
    ctx.services = dataclasses.replace(ctx.services, forge=Piped(None))
    signal, output = run(ctx, "deliver")
    assert signal == "delivered" and output["waited_for_ci"] is False and pipeline_events(ctx) == []


def test_a_local_lane_s_delivery_says_nothing_of_ci(project, tmp_path):
    signal, output = run(deliverable(project, tmp_path), "deliver")
    assert signal == "delivered" and "waited_for_ci" not in output


def delivered(waited: bool | None, result: str = "passed") -> list:
    output = {"url": "https://example.invalid/pr/1", "opened": True, "draft": False}
    if waited is not None:
        output["waited_for_ci"] = waited
    return [_started("intake"), _event("stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted",
                                                          "output": {"gate": ["AC-01"]}}),
            _started("deliver"), _event("stage_finished", {"stage": "deliver", "iteration": 0,
                                                           "signal": "delivered", "output": output}),
            _event("graph_result", {"result": result, "reason": ""})]


def test_a_passed_run_s_report_on_a_lane_without_gate_says_it_was_delivered_without_waiting_for_the_project_s_own_ci():
    assert report.WITHOUT_CI == "Delivered without waiting for the project's own CI."
    assert report.WITHOUT_CI in report.gate_lines(summarise(delivered(False)))
    assert report.WITHOUT_CI not in report.gate_lines(summarise(delivered(True)))
    assert report.WITHOUT_CI not in report.gate_lines(summarise(delivered(None)))     # a local lane, or an old run
    assert report.WITHOUT_CI not in report.gate_lines(summarise(delivered(False, result="failed")))


def test_the_dashboard_is_told_a_passed_run_was_delivered_without_the_project_s_ci_and_nothing_more():
    from airlock_engine import view
    assert view._gate_made(delivered(False), passed=True)["without_ci"] is True
    assert view._gate_made(delivered(True), passed=True)["without_ci"] is False
    assert view._gate_made(delivered(False, result="failed"), passed=False)["without_ci"] is None
    assert "without_ci" in view.EXPORT_FIELDS["run"]
