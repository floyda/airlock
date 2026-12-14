"""A passed run's report says which criteria outside its gate the work also meets. The worker is never told."""
import json

import pytest
from airlock_engine import crossing, report, view
from airlock_engine.ledger import Event, Run
from airlock_engine.stages.filter import also_met
from engine_helpers import FakeSandboxes, make_context
from test_engine_runner import go, result, script
from test_stages_host import card_with, run


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


RUN = Run("T-001-1", "T-001", "toy", "sha256:abc", "2026-12-14T09:00:00+00:00")
SCENARIOS = [{"id": "SCN-a", "criteria": ["AC-01"], "result": "pass"},
             {"id": "SCN-b", "criteria": ["AC-02", "AC-03"], "result": "pass"},
             {"id": "SCN-c", "criteria": ["AC-03"], "result": "pass"},
             {"id": "SCN-d", "criteria": ["AC-04"], "result": "fail"},
             {"id": "SCN-e", "criteria": ["AC-04", "AC-05"], "result": "pass"}]


def card(tmp_path, scenarios=SCENARIOS):
    path = tmp_path / "scorecard.json"
    path.write_text(json.dumps({"criteria": {}, "holdouts_hash": "sha256:abc", "scenarios": scenarios}))
    return str(path)


def ended(also):
    return [Event(1, "2026-12-14T09:00:00+00:00", "run_started", {"ticket": "T-001", "lane": "toy"}),
            Event(2, "2026-12-14T09:05:00+00:00", "graph_result",
                  {"result": "passed", "reason": "", "stopped_at": None, "code": "", "also_met": also})]


def test_a_passed_runs_report_lists_the_criteria_outside_its_gate_that_the_work_also_meets(tmp_path):
    assert also_met(card(tmp_path), ["AC-01", "AC-02"]) == ["AC-03", "AC-05"]
    text = report.report_text(RUN, ended(["AC-03", "AC-05"]))
    assert "Outside its gate, this work also meets AC-03, AC-05." in text


def test_a_criterion_with_a_failing_scenario_is_not_listed(tmp_path):
    assert "AC-04" not in also_met(card(tmp_path), ["AC-01"])


def test_a_criterion_with_no_scenarios_is_not_listed(tmp_path):
    # AC-06 is in the scorecard's criteria as met, but no scenario names it.
    path = tmp_path / "scorecard.json"
    path.write_text(json.dumps({"criteria": {"AC-06": "met"}, "scenarios": SCENARIOS}))
    assert "AC-06" not in also_met(str(path), ["AC-01"])


def test_a_scorecard_that_cannot_be_read_lists_nothing(tmp_path):
    assert also_met(str(tmp_path / "missing.json"), ["AC-01"]) == []
    (tmp_path / "bad.json").write_text("{")
    assert also_met(str(tmp_path / "bad.json"), ["AC-01"]) == []
    assert also_met(card(tmp_path, [{"criteria": ["AC-01", "not a plain id!"], "result": "pass"}]), []) == ["AC-01"]


def test_the_list_is_recorded_on_the_runs_finished_event(project, tmp_path, box):
    ctx = make_context(project, sandboxes=box)
    steps = script({"implement": [("done", {})], "collect": ["new_commit"],
                    "validate": [("scored", {"scorecard": card(tmp_path)})], "filter": ["passed"]},
                   intake=[("accepted", {"gate": ["AC-01", "AC-02"]})])
    go(ctx, steps)
    assert result(ctx)["also_met"] == ["AC-03", "AC-05"]


def test_a_run_that_did_not_pass_lists_nothing(project, tmp_path, box):
    ctx = make_context(project, sandboxes=box)
    steps = script(*[{"implement": [("done", {})], "collect": ["new_commit"],
                      "validate": [("scored", {"scorecard": card(tmp_path)})], "filter": ["not_passed"]}] * 3,
                   intake=[("accepted", {"gate": ["AC-01", "AC-04"]})])
    go(ctx, steps)
    assert result(ctx)["result"] == "failed" and "also_met" not in result(ctx)
    failed = [Event(1, "2026-12-14T09:00:00+00:00", "graph_result", {"result": "failed", "also_met": ["AC-03"]})]
    assert "also meets" not in report.report_text(RUN, failed)


def test_nothing_outside_the_gate_reaches_the_worker(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "met", "AC-02": "met", "AC-03": "met"},
              [{"id": "SCN-a", "criteria": ["AC-01", "AC-02"], "result": "pass"},
               {"id": "SCN-b", "criteria": ["AC-03"], "result": "pass"}])
    signal, output = run(ctx, "filter", iteration=1)
    assert signal == "passed" and "AC-03" not in json.dumps(output)
    told = crossing.from_run({("filter", 1): signal}, {("filter", 1): output}, 1)
    assert "AC-03" not in json.dumps([each for each in told.items])


def test_a_plain_merge_request_body_names_no_criterion_outside_the_gate(project, tmp_path):
    # The deliver stage reads the filter's output only, which holds the gate's criteria alone.
    from airlock_engine.stages.deliver import recorded
    ctx = make_context(project)
    run(ctx, "intake")
    card_with(ctx, tmp_path, {"AC-01": "met", "AC-02": "met", "AC-03": "met"},
              [{"id": "SCN-a", "criteria": ["AC-01", "AC-02", "AC-03"], "result": "pass"}])
    _, output = run(ctx, "filter", iteration=1)
    assert [ident for ident, _ in recorded(output).items] == ["AC-01", "AC-02"]


def test_the_dashboard_is_given_the_list_for_a_passed_run_only():
    made = view.export(RUN, ended(["AC-03", "AC-05", "<b>"]), title=None, body=None, forge=None, graph=None)
    assert made["run"]["also_met"] == ["AC-03", "AC-05"]
    old = view.export(RUN, ended(None), title=None, body=None, forge=None, graph=None)
    assert old["run"]["also_met"] is None
