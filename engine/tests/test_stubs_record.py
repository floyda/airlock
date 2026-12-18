"""New hidden tests go through `stubs` before a ticket is judged on them (airlock-lab design note
2026-12-16-airlock-stubs-for-new-hidden-tests-design.md)."""
import subprocess

import pytest

from airlock_engine import checks, cli, control, forge, lanes, proof, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import FakeSandboxes
from test_agreement_scenarios import agree, events, finished, project_with, written

WEAK = {"stubs": [{"name": "exit-0", "passed": [{"id": "chunk-01-case-2", "allowed": False}], "errored": []},
                  {"name": "echo", "passed": [{"id": "chunk-01-case-1", "allowed": True}], "errored": []}],
        "proved": ["AC-01"], "error": False, "ok": False}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def test_the_scenarios_stage_runs_stubs_on_the_hidden_tests_it_wrote_in_a_test_sandbox(project, box):
    path = project_with(project)
    run_id, result, _ = agree(path, box)
    assert result == "passed"
    (tried,) = box.stubbed
    assert tried["holdouts"] == project / "holdouts" and "answers--chunk-01--case-1.yaml" in tried["files"]
    started = [e.body for e in events(project, run_id) if e.kind == "sandbox_started"]
    assert {"name": "airlock-stubs-1", "role": "test"} in started   # the sandbox package's validator policy: no network


def test_a_written_scenario_that_passes_a_stub_it_may_not_puts_the_folder_back_and_fails_the_run_as_scenarios_weak(
        project, box):
    path = project_with(project)
    box.stub_reports.append((1, WEAK))
    run_id, result, reason = agree(path, box)
    assert result == "failed" and reason.startswith("scenarios_weak")
    assert written(project) == {}   # put back as it was
    assert (project / "answers" / "chunk-01" / run_id / "agreed.json").is_file()   # the agreed answers stay
    assert [e for e in events(project, run_id) if e.kind == proof.EVENT] == []


def test_a_scenario_under_may_pass_that_passes_its_stub_does_not_fail_the_run(project, box):
    path = project_with(project)
    allowed = {**WEAK, "stubs": [WEAK["stubs"][1]], "ok": True}
    box.stub_reports.append((0, allowed))
    assert agree(path, box)[1] == "passed"


def test_the_scenarios_and_stubs_that_failed_are_named_only_in_the_run_s_folder(project, box):
    path = project_with(project)
    box.stub_reports.append((1, WEAK))
    run_id, _, _ = agree(path, box)
    said = (project / ".airlock" / "runs" / run_id / proof.PROBLEMS).read_text()
    assert said == "chunk-01-case-2 passes the stub exit-0\n"
    assert not any("chunk-01-case-2" in str(e.body) for e in events(project, run_id))


def test_a_passed_stubs_run_is_recorded_with_the_hidden_tests_hash_and_the_criteria_it_proved(project, box):
    path = project_with(project)
    run_id, _, _ = agree(path, box)
    (record,) = [e.body for e in events(project, run_id) if e.kind == proof.EVENT]
    assert record == {"holdouts_hash": proof.holdouts_hash(project / "holdouts"), "proved": ["AC-01", "AC-02", "AC-03"],
                      "ok": True}


def test_the_stubs_command_records_the_same_event_for_a_lane_s_hidden_tests(project, box, monkeypatch, capsys):
    monkeypatch.setattr(cli, "SERVICES", services(box))
    assert cli.main(["stubs", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 0
    assert "stubs-1: passed" in capsys.readouterr().out
    (record,) = [e.body for e in events(project, "stubs-1") if e.kind == proof.EVENT]
    assert record["holdouts_hash"] == proof.holdouts_hash(project / "holdouts") and record["ok"] is True
    box.stub_reports.append((1, WEAK))
    assert cli.main(["stubs", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"]) == 1
    assert [e for e in events(project, "stubs-2") if e.kind == proof.EVENT] == []


@pytest.mark.stubs_record
def test_check_refuses_a_ticket_lane_whose_hidden_tests_have_no_passed_stubs_record_for_their_hash(project, box):
    says = "lane toy: the hidden tests have changed since stubs last passed on them; run `airlock stubs --lane toy`"
    assert says in checks.problems(project / "lanes.yaml")
    proof.start(lanes.load(project / "lanes.yaml"), "toy", services=services(box))
    assert says not in checks.problems(project / "lanes.yaml")


@pytest.mark.stubs_record
def test_a_ticket_run_refuses_to_start_when_the_hidden_tests_changed_after_the_last_passed_stubs_record(project, box):
    proof.start(lanes.load(project / "lanes.yaml"), "toy", services=services(box))
    (project / "holdouts" / "scenarios" / "fixture.yaml").write_text(
        (project / "holdouts" / "scenarios" / "fixture.yaml").read_text() + "# changed by hand\n")
    with pytest.raises(control.CannotStart, match="the hidden tests have changed since stubs last passed on them"):
        control.start(project / "lanes.yaml", "toy", services=services(box))
    assert box.opened == []


def test_the_report_lists_the_gate_s_criteria_that_stubs_did_not_prove(project, box):
    from test_stages_host import run as run_stage
    from engine_helpers import make_context
    ledger = Ledger(project / ".airlock" / "ledger.db")
    made = ledger.new_run(proof.TICKET, "toy", "sha256:x")
    ledger.add(made, proof.EVENT, {"holdouts_hash": proof.holdouts_hash(project / "holdouts"), "proved": ["AC-02"],
                                   "ok": True})
    ledger.close()
    ctx = make_context(project)
    ctx.event("stage_started", {"stage": "intake", "iteration": 0})
    signal, output = run_stage(ctx, "intake")   # records the stubs record it started on, then the runner its end
    ctx.event("stage_finished", {"stage": "intake", "iteration": 0, "signal": signal, "output": output})
    said = report.report_text(ctx.ledger.run(ctx.run_id), ctx.ledger.events(ctx.run_id))
    assert "Not proved by stubs: AC-01 (a stub may pass some of its tests)." in said


def test_working_out_the_hidden_tests_hash_runs_nothing(project, monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("nothing may be run")
    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)
    assert proof.holdouts_hash(project / "holdouts").startswith("sha256:")
