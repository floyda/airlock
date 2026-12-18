"""On a lane with `sabotage`, before a passed attempt is delivered, saboteurs each try to break one of its criteria,
and the hidden tests must catch them. A report only: nothing a saboteur writes is kept (airlock-lab design note
2026-12-18-airlock-saboteur-design.md)."""
import json
from pathlib import Path

import pytest
from airlock_engine import checks, control, crossing, forge, graph, lanes, report, specs
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import sabotage
from airlock_engine.summary import summarise
from airlock_sandbox.session import Ran
from engine_helpers import LANES, FakeSandboxes, commits, git, says

SABOTAGE = LANES.replace("    graph:      default\n",
                         "    graph:      default\n    sabotage:   {model: test-model, usd: 0.40, sample: 2}\n")
MET = {"AC-01": "met", "AC-02": "met"}
SEED = 7


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    monkeypatch.setattr(sabotage.secrets, "randbits", lambda bits: SEED)


def with_sabotage(project, text=SABOTAGE):
    (project / "lanes.yaml").write_text(text)
    return project / "lanes.yaml"


def go(project, box):
    return control.start(project / "lanes.yaml", "toy", services=Services(sandboxes=box, forge=forge.Local(
        sleep=lambda seconds: None)))


def finished(project, stage, run_id="T-001-1"):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return [e.body for e in ledger.events(run_id) if e.kind == "stage_finished" and e.body["stage"] == stage]
    finally:
        ledger.close()


def pull_requests(project):
    file = project / "origin.git" / "airlock-pull-requests.json"
    return json.loads(file.read_text()) if file.is_file() else []


def caught_then_escaped(box):
    """The worker's passing attempt; one saboteur caught (AC-01 not met), one that escaped (AC-02 still met)."""
    box.rounds += [commits("thing.py", "right"), commits("thing.py", "wrong-1", subject="tidy"),
                   commits("thing.py", "wrong-2", subject="tidy")]
    box.cards += [MET, {"AC-01": "not_met", "AC-02": "met"}, MET]


# Where it runs

def test_the_sabotage_stage_runs_after_the_gate_has_passed_and_before_deliver(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    assert go(project, box) == ("T-001-1", "passed", "")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    stages = [e.body["stage"] for e in ledger.events("T-001-1") if e.kind == "stage_finished"]
    ledger.close()
    assert stages[-2:] == ["sabotage", "deliver"] and stages.index("filter") < stages.index("sabotage")


def test_the_saboteurs_work_on_the_attempt_s_own_commit(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    delivered = finished(project, "collect")[-1]["output"]["after"]
    assert [each["branch"] for each in box.opened[1:]] == [sabotage.BRANCH] * 2
    clone = Path(finished(project, "prepare")[0]["output"]["clone"])
    for each in box.validated[1:]:
        tried = git(clone, "rev-parse", f"{each['label']}^")   # one commit on top of the delivered one
        assert tried == delivered


def test_a_lane_without_sabotage_has_no_sabotage_stage(project, box):
    box.rounds += [commits("thing.py")]
    box.cards += [MET]
    go(project, box)
    assert finished(project, "sabotage") == [] and len(box.opened) == 1


def test_the_stage_is_placed_by_the_engine_and_a_graph_may_not_name_it(project):
    config = lanes.load(with_sabotage(project))
    nodes = specs.placed(graph.parse(config.graphs["default"]), config.lanes["toy"])
    converged = [each for each in nodes if isinstance(each, graph.Choice)][0].converged
    assert [each.stage for each in converged] == ["sabotage", "deliver"]
    named = SABOTAGE.replace("converged: [{stage: deliver}]", "converged: [{stage: sabotage}, {stage: deliver}]")
    assert any("placed by the engine" in each for each in checks.problems(with_sabotage(project, named)))


# What it finds

def test_a_saboteur_whose_change_makes_its_criterion_not_met_is_recorded_as_caught(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    tried = {each["id"]: each for each in finished(project, "sabotage")[0]["output"]["tried"]}
    assert tried["AC-01"]["result"] == "caught" and (tried["AC-01"]["failing"], tried["AC-01"]["checks"]) == (1, 1)


def test_a_saboteur_whose_change_leaves_its_criterion_met_is_escaped_and_its_diff_is_kept(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    tried = {each["id"]: each for each in finished(project, "sabotage")[0]["output"]["tried"]}
    assert tried["AC-02"]["result"] == "escaped"
    diff = open(tried["AC-02"]["diff"]).read()
    assert "-right" in diff and "+wrong-2" in diff


def test_a_saboteur_whose_change_does_not_build_is_void_and_counts_for_nothing(project, box):
    from airlock_sandbox.launcher import BuildFailed
    with_sabotage(project)
    box.rounds += [commits("thing.py", "right"), commits("thing.py", "w1"), commits("thing.py", "w2")]
    box.cards += [MET, BuildFailed("the build failed"), {"AC-01": "met", "AC-02": "not_met"}]
    go(project, box)
    output = finished(project, "sabotage")[0]["output"]
    assert [each["result"] for each in output["tried"]] == ["void", "caught"]
    assert output["tried"][0]["reason"] == "build_failed"
    assert (output["caught"], output["escaped"], output["void"]) == (1, 0, 1)


def test_a_saboteur_that_makes_no_commit_is_void(project, box):
    with_sabotage(project)
    box.rounds += [commits("thing.py", "right"), lambda repo, command: (says(), Ran(0, b"", b"")),
                   commits("thing.py", "w2")]
    box.cards += [MET, MET]
    go(project, box)
    tried = finished(project, "sabotage")[0]["output"]["tried"]
    assert (tried[0]["result"], tried[0]["reason"]) == ("void", "no_commit")


# Nothing is kept

def test_nothing_of_a_saboteur_s_is_pushed_and_the_ticket_is_delivered_whatever_it_found(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    assert go(project, box)[1] == "passed"
    origin = project / "origin.git"
    assert git(origin, "show", "ticket/T-001-1:thing.py") == "right"
    assert "tidy" not in git(origin, "log", "--all", "--format=%s")
    assert sabotage.BRANCH not in git(origin, "branch", "--list")
    clone = finished(project, "prepare")[0]["output"]["clone"]
    assert sabotage.BRANCH not in git(Path(clone), "branch", "--list")
    assert len(pull_requests(project)) == 1


# What crosses

def test_a_saboteur_is_handed_the_repository_the_spec_the_build_and_one_criterion_and_nothing_else(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    for opened, command in zip(box.opened[1:], box.commands[1:]):
        assert opened["spec"] == box.opened[0]["spec"]
        prompt = command[command.index("-p") + 1] if "-p" in command else " ".join(command)
        assert "sh build.sh" in prompt
        assert "SCN-secret" not in prompt and "scorecard" not in prompt.lower() and "Write the thing" not in prompt
    prompts = " ".join(" ".join(each) for each in box.commands[1:])
    assert "criterion AC-01" in prompts and "criterion AC-02" in prompts


def test_the_prompt_names_one_criterion_and_refuses_one_that_is_not_a_plain_name():
    said = crossing.sabotage_prompt("AC-07", "sh build.sh")
    assert "criterion AC-07" in said and "`sh build.sh`" in said and "@" not in said
    assert "Do not mention it in a comment or a commit message." in said
    with pytest.raises(ValueError):
        crossing.sabotage_prompt("AC 07; rm -rf", "sh build.sh")


# The draw

def test_the_draw_of_criteria_is_repeatable_from_its_recorded_seed(project, box):
    criteria = [f"AC-{n:02}" for n in range(1, 30)]
    assert sabotage.draw(criteria, 2, 99) == sabotage.draw(list(reversed(criteria)), 2, 99)
    assert len(sabotage.draw(criteria, 2, 99)) == 2 and sabotage.draw(criteria[:1], 2, 1) == criteria[:1]
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    assert finished(project, "sabotage")[0]["output"]["seed"] == SEED


def test_a_by_person_criterion_is_never_drawn(project, box):
    # A by_person criterion is refused in a ticket's own gate and never carried, so the stage never sees one; the
    # draw takes only the run's own gate.
    with_sabotage(project, SABOTAGE.replace("sample: 2", "sample: 5"))
    caught_then_escaped(box)
    go(project, box)
    tried = [each["id"] for each in finished(project, "sabotage")[0]["output"]["tried"]]
    assert tried == ["AC-01", "AC-02"]


def test_a_saboteur_with_too_little_budget_left_is_void_and_the_ticket_is_still_delivered(project, box):
    with_sabotage(project, SABOTAGE.replace("usd: 0.40", "usd: 1.95"))
    box.rounds += [commits("thing.py", "right", cost=0.10)]
    box.cards += [MET]
    assert go(project, box)[1] == "passed"
    tried = finished(project, "sabotage")[0]["output"]["tried"]
    assert {(each["result"], each["reason"]) for each in tried} == {("void", "budget")}


# What the owner sees

def test_the_report_gives_one_line_for_each_criterion_tried(project, box):
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.report_text(ledger.run("T-001-1"), ledger.events("T-001-1"))
        listed = report.list_text(lanes.load(project / "lanes.yaml"), ledger)
    finally:
        ledger.close()
    assert "Sabotage: AC-01: caught (1 of 1 hidden tests failed); AC-02: ESCAPED: no hidden test failed." in text
    assert "  sabotage  AC-02: tried 1, caught 0, escaped 1, void 0" in listed


def test_the_run_s_notification_gives_one_line_for_each_criterion_tried(project, box):
    from airlock_engine import view
    with_sabotage(project)
    caught_then_escaped(box)
    go(project, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        events = ledger.events("T-001-1")
    finally:
        ledger.close()
    end = [each for each in events if each.kind == "graph_result"][-1]
    sent = view.ended(view.RunFacts("T-001-1", "T-001", "toy", None), end, events)
    assert sent["sabotage"] == [{"criterion": "AC-01", "result": "caught", "failing": 1, "checks": 1},
                                {"criterion": "AC-02", "result": "escaped", "failing": 0, "checks": 1}]
    assert "diff" not in json.dumps(sent)
    assert summarise(events).sabotage is not None
