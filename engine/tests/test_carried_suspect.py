"""When every hidden test an attempt failed was written from an answer `recheck` carried, the test may be wrong, not
the work: the run stops for the owner, and the worker is not sent round (airlock-lab design note
2026-12-18-airlock-carried-test-fails-design.md)."""
import json

import pytest
from airlock_engine import graph, lanes, report, scenarios
from airlock_engine.faults import Fault
from airlock_engine.runner import Runner
from airlock_engine.stages import filter as filter_stage
from airlock_engine.summary import summarise
from engine_helpers import FakeSandboxes, commits, make_context
from test_stages_host import card_with, run

SPEC = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64
HELD = "sha256:abc"   # the hash FakeSandboxes' scorecards carry


def written(project, chunk, ident, *, carried: bool, criteria=("AC-01",)):
    """A scenario as the agreement lane's scenarios stage writes it, marked as carried or not."""
    folder = project / "holdouts" / "scenarios"
    folder.mkdir(parents=True, exist_ok=True)
    scenario = {"id": ident, "criteria": list(criteria), "steps": [{"run": "thing", "expect": {"exit": 0}}]}
    data = scenarios.dumps(scenario, chunk, f"{chunk}-2", SPEC, (f"{chunk}-1", OLD) if carried else None)
    (folder / scenarios.file_name(chunk, f"{ident}.json")).write_bytes(data)


@pytest.fixture
def same_hash(monkeypatch):
    """The hidden tests on the host are those the scorecard was made from."""
    monkeypatch.setattr(filter_stage.proof, "holdouts_hash", lambda folder: HELD)


# The mark

def test_a_scenario_written_from_a_carried_answer_begins_with_the_carried_line(tmp_path):
    scenario = {"id": "c1-x", "criteria": ["AC-01"], "steps": [{"run": "thing", "expect": {"exit": 0}}]}
    text = scenarios.dumps(scenario, "chunk-14", "chunk-14-3", SPEC, ("chunk-14-2", OLD)).decode()
    first, second = text.splitlines()[:2]
    assert scenarios.FIRST.fullmatch(first)
    assert second == f"# Carried from chunk-14-2 by recheck on spec {OLD}."
    assert "Carried" not in scenarios.dumps(scenario, "chunk-14", "chunk-14-3", SPEC).decode()


def test_the_host_finds_the_carried_scenarios_by_id_with_their_chunk(project):
    written(project, "chunk-14", "c14-a", carried=True)
    written(project, "chunk-14", "c14-b", carried=False)
    written(project, "chunk-02", "c02-a", carried=True)
    assert scenarios.carried_scenarios(project / "holdouts") == {"c14-a": "chunk-14", "c02-a": "chunk-02"}


# The filter stage

def test_an_attempt_whose_every_failing_test_was_carried_stops_as_carried_suspect(project, tmp_path, same_hash):
    written(project, "chunk-14", "c14-a", carried=True)
    written(project, "chunk-14", "c14-b", carried=True)
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-02": "met"},
              [{"id": "c14-a", "criteria": ["AC-01"], "result": "fail"},
               {"id": "c14-b", "criteria": ["AC-01"], "result": "error"},
               {"id": "fresh", "criteria": ["AC-02"], "result": "pass"}])
    with pytest.raises(Fault) as raised:
        run(ctx, "filter", iteration=1)
    assert raised.value.kind == "carried_suspect"
    assert "chunk-14 (2 tests)" in raised.value.detail and "c14-a" not in raised.value.detail
    assert (ctx.folder / "carried-suspect.txt").read_text() == "chunk-14  c14-a\nchunk-14  c14-b\n"
    event, = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "carried_suspect"]
    assert event == {"failing": 2, "chunks": {"chunk-14": 2}}


def test_an_attempt_with_any_failing_test_read_again_goes_back_to_the_worker_as_before(project, tmp_path, same_hash):
    written(project, "chunk-14", "c14-a", carried=True)
    written(project, "chunk-03", "c03-a", carried=False)
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-02": "met"},
              [{"id": "c14-a", "criteria": ["AC-01"], "result": "fail"},
               {"id": "c03-a", "criteria": ["AC-01"], "result": "fail"}])
    assert run(ctx, "filter", iteration=1)[0] == "not_passed"
    assert not (ctx.folder / "carried-suspect.txt").exists()


def test_a_hand_written_failing_test_is_not_carried(project, tmp_path, same_hash):
    (project / "holdouts" / "scenarios" / "hand.yaml").write_text(
        "# hand-written: a check\nid: hand\ncriteria: [AC-01]\nsteps:\n  - run: thing\n    expect: {exit: 0}\n")
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-02": "met"},
              [{"id": "hand", "criteria": ["AC-01"], "result": "fail"}])
    assert run(ctx, "filter", iteration=1)[0] == "not_passed"


def test_a_failing_carried_test_outside_the_gate_does_not_stop_the_run(project, tmp_path, same_hash):
    written(project, "chunk-14", "c14-a", carried=True, criteria=("AC-09",))
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "met", "AC-02": "met", "AC-09": "not_met"},
              [{"id": "c14-a", "criteria": ["AC-09"], "result": "fail"}])
    assert run(ctx, "filter", iteration=1)[0] == "passed"


def test_hidden_tests_changed_since_the_scorecard_are_not_read_for_carried_marks(project, tmp_path):
    written(project, "chunk-14", "c14-a", carried=True)
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-02": "met"},
              [{"id": "c14-a", "criteria": ["AC-01"], "result": "fail"}])
    assert run(ctx, "filter", iteration=1)[0] == "not_passed"   # the folder's own hash is not sha256:abc


# The whole run

def test_an_attempt_that_fails_only_carried_tests_stops_as_carried_suspect_and_the_worker_is_not_sent_round(
        project, tmp_path, same_hash):
    written(project, "chunk-14", "SCN-secret", carried=True)   # the test FakeSandboxes' scorecard fails
    box = FakeSandboxes(tmp_path / "sandboxes")
    ctx = make_context(project, sandboxes=box)
    box.rounds += [commits("thing.py", "right", cost=0.10)]
    box.cards += [{"AC-01": "not_met", "AC-02": "met"}]
    parsed = graph.parse(lanes.load(project / "lanes.yaml").graphs["default"])
    result, reason = Runner(ctx, parsed).run()
    assert result == "stopped" and reason.startswith("carried_suspect")
    assert len(box.commands) == 1   # one worker round; it was not told "not met"
    events = ctx.ledger.events(ctx.run_id)
    logged = json.dumps([e.body for e in events])
    assert "SCN-secret" not in logged
    text = report.report_text(ctx.ledger.run(ctx.run_id), events)
    assert ("Every failing hidden test was carried by recheck, not read again. Agree these chunks whole: "
            "chunk-14 (1 test). Then run the ticket again.") in text


def test_a_worker_sent_round_on_a_mixed_failure_is_told_nothing_of_carried_tests(project, tmp_path, same_hash):
    written(project, "chunk-03", "SCN-secret", carried=False)
    written(project, "chunk-14", "SCN-second", carried=True, criteria=("AC-02",))
    box = FakeSandboxes(tmp_path / "sandboxes")
    ctx = make_context(project, sandboxes=box)
    box.rounds += [commits("thing.py", "wrong", cost=0.10), commits("thing.py", "right", cost=0.10, message="m-2")]
    box.cards += [{"AC-01": "not_met", "AC-02": "not_met"}, {"AC-01": "met", "AC-02": "met"}]
    parsed = graph.parse(lanes.load(project / "lanes.yaml").graphs["default"])
    assert Runner(ctx, parsed).run() == ("passed", "")
    told = " ".join(box.commands[1])
    assert "not met" in told
    for word in ("recheck", "Carried", "carried", "chunk-14", "SCN-second"):
        assert word not in told


def test_the_report_names_each_chunk_and_its_count():
    from test_carried_gate import _event
    summary = summarise([_event("carried_suspect", {"failing": 3, "chunks": {"chunk-02": 1, "chunk-14": 2}})])
    assert summary.suspect == {"chunk-02": 1, "chunk-14": 2}


def test_the_scenarios_stage_marks_the_scenarios_of_carried_answers_and_only_those(project, tmp_path):
    from engine_helpers import answers
    from test_agreement_recheck import CHANGED, agreed_then_edited, checker
    from test_agreement_recheck import run as agree
    box = FakeSandboxes(tmp_path / "sandboxes")
    path, first = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    agree(path, box)
    folder = project / "holdouts" / "scenarios"
    one = (folder / scenarios.file_name("chunk-01", "case-1.json")).read_text().splitlines()[1]
    two = (folder / scenarios.file_name("chunk-01", "case-2.json")).read_text().splitlines()[1]
    assert one.startswith(f"# Carried from {first} by recheck on spec sha256:")
    assert not two.startswith("#")
    assert set(scenarios.carried_scenarios(project / "holdouts").values()) == {"chunk-01"}
