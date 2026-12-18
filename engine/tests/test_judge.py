"""`airlock judge`: a commit judged by the hidden tests with no worker and no model (airlock-lab design note
2026-12-16-airlock-judge-without-a-worker-design.md)."""
import subprocess

import pytest

from airlock_engine import cli, control, forge, judge, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.summary import judge_line, summarise
from engine_helpers import FakeSandboxes, git
from test_agreement_scenarios import AGREED, agree, events, finished, project_with
from test_carried_gate import earlier


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def judged(project, box, run=None):
    return judge.start(project / "lanes.yaml", "toy", run, services=services(box))


def on_origin(project, tmp_path, branch, files, *, base="main", message="change"):
    """A commit on the origin's branch, made from base, as a pushed ticket branch or a later merge is."""
    work = tmp_path / f"work-{branch.replace('/', '-')}"
    if not work.exists():
        subprocess.run(["git", "clone", "-q", str(project / "origin.git"), str(work)], check=True)
        git(work, "config", "user.email", "t@example.invalid")
        git(work, "config", "user.name", "t")
    git(work, "fetch", "-q", "origin")
    git(work, "checkout", "-q", "-B", branch, f"origin/{base}")
    for name, text in files.items():
        (work / name).write_text(text)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", message)
    git(work, "push", "-q", "origin", f"{branch}:{branch}")
    return git(work, "rev-parse", "HEAD").strip()


def passed_run(project, ticket, gate, branch, base_commit="0" * 40):
    """A passed run of a ticket on the toy lane, as the runner records one, with the branch prepare made."""
    ledger = Ledger(project / ".airlock" / "ledger.db")
    run_id = ledger.new_run(ticket, "toy", "sha256:graph")
    ledger.add(run_id, "stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted",
                                          "output": {"id": ticket, "gate": list(gate)}})
    ledger.add(run_id, "stage_finished", {"stage": "prepare", "iteration": 0, "signal": "ready",
                                          "output": {"branch": branch, "base_commit": base_commit}})
    ledger.add(run_id, "graph_result", {"result": "passed", "reason": ""})
    ledger.close()
    return run_id


def ended(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def stage_output(project, run_id, stage):
    return next(e.body for e in ended(project, run_id) if e.kind == "stage_finished" and e.body["stage"] == stage)


def test_judging_the_base_branch_builds_and_tests_it_in_sandboxes_and_runs_nothing_on_the_host(project, box):
    earlier(project, "T-000", ["AC-01", "AC-02"])
    box.cards.append({"AC-01": "met", "AC-02": "met", "AC-03": "not_met"})
    run_id, result, reason = judged(project, box)
    assert (run_id, result, reason) == ("judge-1", "passed", "")
    (made,) = box.validated
    assert made["files"] == ["build.sh", "spec"] and made["build_cmd"] == "sh build.sh"   # the base branch's files
    taken = stage_output(project, run_id, "take")["output"]
    tip = git(project / "origin.git", "rev-parse", "main").strip()
    assert taken["commit"] == taken["base_commit"] == tip and taken["tip"] is None
    assert not (project / ".airlock" / "runs" / run_id / "clone.git" / "build.sh").exists()   # a bare clone only


def test_judging_a_run_merges_its_branch_into_the_base_branch_in_the_host_s_clone_and_builds_the_result(
        project, box, tmp_path):
    branch_tip = on_origin(project, tmp_path, "ticket/T-001-1", {"thing.txt": "the work\n"})
    later_main = on_origin(project, tmp_path, "main", {"other.txt": "landed since\n"}, message="since")
    ran = passed_run(project, "T-001", ["AC-01"], "ticket/T-001-1")
    box.cards.append({"AC-01": "met", "AC-02": "met"})
    run_id, result, _ = judged(project, box, ran)
    assert result == "passed"
    assert box.validated[0]["files"] == ["build.sh", "other.txt", "spec", "thing.txt"]   # both sides, merged
    taken = stage_output(project, run_id, "take")["output"]
    assert taken["base_commit"] == later_main and taken["tip"] == branch_tip
    clone = project / ".airlock" / "runs" / run_id / "clone.git"
    parents = git(clone, "rev-list", "--parents", "-n", "1", taken["commit"]).split()[1:]
    assert parents == [later_main, branch_tip]
    assert git(project / "origin.git", "rev-parse", "main").strip() == later_main   # nothing pushed


def test_a_branch_that_no_longer_merges_cleanly_is_not_judged_and_the_run_says_so(project, box, tmp_path):
    on_origin(project, tmp_path, "ticket/T-001-1", {"build.sh": "mkdir -p out/bin/one\n"})
    on_origin(project, tmp_path, "main", {"build.sh": "mkdir -p out/bin/two\n"})
    ran = passed_run(project, "T-001", ["AC-01"], "ticket/T-001-1")
    run_id, result, reason = judged(project, box, ran)
    assert result == "stopped" and box.validated == []
    assert stage_output(project, run_id, "take")["output"]["reason"] == "the branch no longer merges cleanly into main"


def test_judging_reads_only_the_criteria_the_lane_has_delivered_and_for_a_run_also_its_own_gate(project, box, tmp_path):
    earlier(project, "T-000", ["AC-02"])
    on_origin(project, tmp_path, "ticket/T-001-1", {"thing.txt": "x\n"})
    ran = passed_run(project, "T-001", ["AC-01"], "ticket/T-001-1")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        assert judge.gate(control.lanes.load(project / "lanes.yaml"), "toy", ledger) == (["AC-01", "AC-02"],
                                                                                        ["T-001", "T-000"])
    finally:
        ledger.close()
    box.cards.append({"AC-01": "met", "AC-02": "met", "AC-03": "not_met"})
    run_id, result, _ = judged(project, box, ran)
    verdicts = stage_output(project, run_id, "judgement")["output"]["verdicts"]
    assert [each["id"] for each in verdicts] == ["AC-01", "AC-02"] and result == "passed"


def test_a_criterion_no_ticket_has_delivered_is_not_judged(project, box):
    earlier(project, "T-000", ["AC-02"])
    box.cards.append({"AC-01": "not_met", "AC-02": "met", "AC-03": "not_met"})
    run_id, result, _ = judged(project, box)
    assert result == "passed"
    assert [each["id"] for each in stage_output(project, run_id, "judgement")["output"]["verdicts"]] == ["AC-02"]


def test_the_report_names_each_delivered_criterion_that_now_fails_with_its_counts(project, box):
    earlier(project, "T-000", ["AC-01", "AC-02"])
    box.cards.append({"AC-01": "not_met", "AC-02": "met"})
    run_id, result, reason = judged(project, box)
    assert (result, reason) == ("failed", "not_met")
    tip = git(project / "origin.git", "rev-parse", "main").strip()
    line = judge_line(summarise(ended(project, run_id)))
    assert line == (f"Judged main at {tip[:12]} on hidden tests sha256:abc…: 1 of 2 delivered criteria met. "
                    "Now failing: AC-01 (1 of 1 checks).")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        assert line in report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()


def test_a_lane_that_has_delivered_nothing_is_not_judged(project, box):
    with pytest.raises(control.CannotStart, match="lane toy has delivered nothing yet, so there is nothing to judge"):
        judged(project, box)
    assert box.validated == []


def test_judging_starts_no_worker_and_calls_no_model(project, box):
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "met"})
    run_id, _, _ = judged(project, box)
    assert box.opened == [] and box.rounds == []
    assert all(e.body.get("cost_usd", 0) == 0 for e in ended(project, run_id) if e.kind == "stage_finished")


def test_a_judge_run_is_neither_resumed_nor_given_feedback(project, box, tmp_path):
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "met"})
    run_id, _, _ = judged(project, box)
    with pytest.raises(control.CannotStart, match="is a judge run and is not resumed"):
        control.resume(project / "lanes.yaml", run_id, services=services(box))
    note = tmp_path / "note.md"
    note.write_text("more\n")
    with pytest.raises(control.CannotStart, match="is a judge run; feedback is for a ticket's run"):
        control.feedback(project / "lanes.yaml", run_id, note, services=services(box))


def test_judge_on_the_command_line_prints_the_result_and_the_finding(project, box, monkeypatch, capsys):
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "met"})
    monkeypatch.setattr(cli, "SERVICES", services(box))
    assert cli.main(["judge", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--quiet"]) == 0
    said = capsys.readouterr().out
    assert "judge-1: passed" in said and "1 of 1 delivered criteria met." in said


def test_list_says_when_the_base_branch_has_moved_past_a_passed_run_s_tested_base_commit(project, box, tmp_path):
    tested = git(project / "origin.git", "rev-parse", "main").strip()
    on_origin(project, tmp_path, "ticket/T-001-1", {"thing.txt": "x\n"})
    passed_run(project, "T-001", ["AC-01"], "ticket/T-001-1", base_commit=tested)

    class Open(forge.Local):
        def pr_state(self, name, branch):
            return "open"

    config = control.lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        moved = "main has moved since this was tested; `airlock judge --lane toy T-001-1`"
        assert moved not in report.list_text(config, ledger, lambda repo: Open())
        on_origin(project, tmp_path, "main", {"other.txt": "since\n"})
        assert moved in report.list_text(config, ledger, lambda repo: Open())
        assert moved not in report.list_text(config, ledger, lambda repo: forge.Local())   # its request not open
        assert moved not in report.list_text(config, ledger)                                # nothing asked
    finally:
        ledger.close()


def test_check_refuses_judge_s_stages_in_a_lane_s_graph(project):
    from airlock_engine import checks
    from engine_helpers import LANES
    (project / "lanes.yaml").write_text(LANES.replace("        - {stage: collect,", "        - {stage: take}\n        - {stage: collect,"))
    assert any("stage take belongs to `airlock judge`" in each for each in checks.problems(project / "lanes.yaml"))


# After the scenarios stage

def test_after_the_scenarios_stage_an_agreement_lane_judges_the_base_branch_of_every_ticket_lane_using_them(project, box):
    path = project_with(project)
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "met", "AC-02": "met"})
    run_id, result, _ = agree(path, box)
    assert result == "passed"
    (done,) = finished(project, run_id, "judge")
    assert done["signal"] == "judged" and done["output"]["judged"][0]["lane"] == "toy"
    assert done["output"]["judged"][0]["result"] == "passed" and done["output"]["judged"][0]["run"] == "judge-1"
    assert len(box.validated) == 1


def test_a_ticket_lane_that_has_delivered_nothing_is_skipped_and_the_run_says_so(project, box):
    path = project_with(project)
    run_id, result, _ = agree(path, box)
    assert result == "passed" and box.validated == []
    (done,) = finished(project, run_id, "judge")
    assert done["output"]["judged"] == [
        {"lane": "toy", "skipped": "lane toy has delivered nothing yet, so there is nothing to judge"}]
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        said = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "Not judged after the scenarios: lane toy: lane toy has delivered nothing yet" in said


def test_with_judge_false_the_agreement_lane_judges_nothing(project, box):
    from test_agreement_scenarios import SCENARIOS
    path = project_with(project, text=SCENARIOS.replace("      readers:", "      judge: false\n      readers:", 1))
    earlier(project, "T-000", ["AC-01"])
    run_id, result, _ = agree(path, box)
    assert result == "passed" and finished(project, run_id, "judge") == [] and box.validated == []


def test_the_agreement_run_s_result_does_not_depend_on_what_judging_finds(project, box):
    path = project_with(project)
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "not_met"})
    run_id, result, _ = agree(path, box, said=AGREED)
    assert result == "passed"
    (done,) = finished(project, run_id, "judge")
    assert done["output"]["judged"][0]["result"] == "failed"


def test_the_dashboard_is_given_a_judge_run_s_finding_as_the_report_says_it(project, box):
    from airlock_engine import view
    earlier(project, "T-000", ["AC-01"])
    box.cards.append({"AC-01": "not_met"})
    run_id, _, _ = judged(project, box)
    found = ended(project, run_id)
    assert view._gate_made(found, passed=False)["judged"] == judge_line(summarise(found))
    assert "judged" in view.EXPORT_FIELDS["run"]
