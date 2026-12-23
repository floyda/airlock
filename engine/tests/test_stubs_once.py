"""One `airlock run` tries the hidden tests on the stubs once, and then judges the base branches once, after its last
pool and on all that its pools wrote (airlock-lab design note 2026-12-22-airlock-faster-agreement-design.md)."""
import json

import pytest

from airlock_engine import agreement, checks, control, lanes, proof, report
from airlock_sandbox.openshell import SandboxError
from engine_helpers import FakeSandboxes, answers
from test_agreement_scenarios import AGREED, events, finished, project_with, written
from test_carried_gate import earlier
from test_follow import airlock, clock, limited  # noqa: F401  (two are fixtures)
from test_pooled_reading import CHUNKS, latest, padded, run, services
from test_stubs_record import WEAK

FULL = {**AGREED, "padding.json": AGREED["case-1.json"]}
SAID = "no stubs run has passed on the hidden tests as they are now"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def three(project, box, rounds: int = 3):
    """Three chunks that each fill a run of their own, and the readers' answers for the first `rounds` of them."""
    box.rounds += [answers(FULL)] * 2 * rounds
    return padded(project, 64)


def records(project, *runs) -> list[dict]:
    return [each.body for run_id in runs for each in events(project, run_id) if each.kind == proof.EVENT]


def refused(project) -> bool:
    """Whether a ticket on these hidden tests is refused for want of a stubs record."""
    return any(SAID in each for each in checks.problems(project / "lanes.yaml"))


@pytest.mark.stubs_record
def test_a_run_of_three_pools_tries_the_stubs_once_on_the_folder_the_last_pool_left(project, box):
    made = []
    run_id, result, _ = run(three(project, box), box, on_run=made.append)
    assert made == ["chunk-01-1", "chunk-02-1", "chunk-03-1"] and (run_id, result) == ("chunk-03-1", "passed")
    (tried,) = box.stubbed
    assert len(written(project)) == 9 and set(written(project)) < set(tried["files"])
    assert records(project, "chunk-01-1", "chunk-02-1") == []
    (record,) = records(project, "chunk-03-1")
    assert record["holdouts_hash"] == proof.holdouts_hash(project / "holdouts") and not refused(project)


def test_the_hidden_tests_and_what_stubs_proved_are_the_same_as_when_every_run_tried_the_stubs(project, box):
    path = three(project, box)
    box.rounds += box.rounds
    for chunk in CHUNKS:   # one `airlock run` each, so each tries the stubs
        assert run(path, box, chunk)[1] == "passed"
    assert len(box.stubbed) == 3
    (before,) = records(project, "chunk-03-1")
    (project / ".airlock").rename(project / "before")
    (project / "answers").rename(project / "answers-before")
    (project / "answers").mkdir()
    for name in written(project):
        (project / "holdouts" / "scenarios" / name).unlink()
    assert run(path, box)[1] == "passed"
    assert len(box.stubbed) == 4 and records(project, "chunk-03-1") == [before]


@pytest.mark.stubs_record
def test_a_weak_scenario_from_the_first_pool_puts_back_every_scenario_the_run_wrote_and_keeps_the_agreed_answers(
        project, box):
    path = three(project, box)
    box.stub_reports.append((1, WEAK))   # names a case of chunk-01
    run_id, result, reason = run(path, box)
    assert (run_id, result) == ("chunk-03-1", "failed") and reason.startswith("scenarios_weak")
    assert written(project) == {} and refused(project)
    assert [latest(project, chunk) for chunk in CHUNKS] == ["chunk-01-1", "chunk-02-1", "chunk-03-1"]
    assert "chunk-01-case-2" in (project / ".airlock" / "runs" / run_id / proof.PROBLEMS).read_text()


def test_scenarios_that_were_put_back_are_written_again_by_the_next_run_with_nothing_read(project, box):
    path = three(project, box)
    box.stub_reports.append((1, WEAK))
    run(path, box)
    opened, lane = len(box.opened), lanes.load(path).agree["agree-tests"]
    assert agreement.waiting(lane) == [] and agreement.put_back(lane) == list(CHUNKS)
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("stubs-1", "passed") and len(box.opened) == opened
    assert len(written(project)) == 9 and len(records(project, "stubs-1")) == 1
    assert agreement.put_back(lane) == []
    with pytest.raises(control.CannotStart) as caught:   # nothing is left to do
        run(path, box)
    assert caught.value.code == "no_ticket_waiting"


def test_a_run_that_still_has_a_chunk_to_read_writes_again_what_an_earlier_one_put_back(project, box):
    path = project_with(project, chunks=CHUNKS[:1])
    box.rounds += [answers(AGREED)] * 4
    box.stub_reports.append((1, WEAK))
    assert run(path, box)[1] == "failed" and written(project) == {}
    project_with(project, chunks=CHUNKS[:2])
    assert run(path, box)[:2] == ("chunk-02-1", "passed")
    assert len(written(project)) == 4 and len(box.stubbed) == 2


def test_a_chunk_whose_cases_changed_since_it_was_agreed_is_not_written_again(project, box):
    path = project_with(project)
    box.rounds += [answers(AGREED)] * 2
    box.stub_reports.append((1, WEAK))
    run(path, box)
    (project / "cases" / "chunk-01" / "case-1.json").write_text(json.dumps({"args": ["9"], "clause": "one"}))
    assert agreement.put_back(lanes.load(path).agree["agree-tests"]) == []


def killed(root, command):
    raise KeyboardInterrupt


@pytest.mark.stubs_record
def test_a_run_killed_before_the_stubs_leaves_no_record_and_a_ticket_refuses_to_start(project, box):
    path = three(project, box, rounds=2)
    box.rounds += [killed]
    with pytest.raises(KeyboardInterrupt):
        run(path, box)
    assert len(written(project)) == 6 and box.stubbed == [] and refused(project)


@pytest.mark.stubs_record
def test_a_run_that_ends_early_at_a_limit_still_tries_the_stubs_on_what_it_wrote(project, box):
    path = three(project, box, rounds=1)
    box.rounds += [limited()]
    made = []
    run_id, result, _ = run(path, box, on_run=made.append)
    assert made == ["chunk-01-1", "chunk-02-1", "stubs-1"] and (run_id, result) == ("chunk-02-1", "stopped")
    assert len(written(project)) == 3 and len(records(project, "stubs-1")) == 1 and not refused(project)


def test_a_weak_scenario_found_after_a_run_ended_early_is_the_command_s_result(project, box):
    path = three(project, box, rounds=1)
    box.rounds += [limited()]
    box.stub_reports.append((1, WEAK))
    run_id, result, reason = run(path, box)
    assert (run_id, result) == ("stubs-1", "failed") and reason.startswith("scenarios_weak")
    assert written(project) == {}


def test_a_last_pool_that_is_handed_back_leaves_the_stubs_to_a_run_of_their_own(project, box):
    path = three(project, box, rounds=2)
    box.rounds += [answers(FULL), answers({**FULL, "case-1.json": '{"exit": 0, "stdout": {"n": 7}}'})]
    made = []
    run_id, result, reason = run(path, box, on_run=made.append)
    assert (run_id, result, reason) == ("chunk-03-1", "failed", "not_agreed") and made[-1] == "stubs-1"
    assert len(written(project)) == 6 and len(records(project, "stubs-1")) == 1


@pytest.mark.parametrize("asked, tried", [("after", 1), ("now", 0)])
def test_airlock_stop_tries_the_stubs_on_what_was_written_and_stop_now_does_not(project, box, asked, tried):
    config = lanes.load(three(project, box, rounds=1))
    run_id, result, _ = agreement.start(config, "agree-tests", services=services(box), stopping=lambda: asked)
    assert (run_id, result) == ("chunk-01-1", "passed") and len(box.stubbed) == tried
    assert len(written(project)) == 3


def test_a_stubs_check_that_cannot_run_leaves_what_earlier_pools_wrote_and_says_so(project, box):
    path = three(project, box)
    box.stub_reports += [SandboxError("no capacity")] * 9
    run_id, result, reason = run(path, box)
    assert (run_id, result) == ("chunk-03-1", "stopped") and "stubs-1 stopped" in reason
    assert len(written(project)) == 6   # the last pool's own are put back; a ticket refuses the rest
    assert agreement.put_back(lanes.load(path).agree["agree-tests"]) == ["chunk-03"]


def test_the_base_branch_is_judged_once_after_the_stubs(project, box):
    earlier(project, "T-000", ["AC-01"])
    path = three(project, box)
    box.cards.append({"AC-01": "met", "AC-02": "met"})
    assert run(path, box)[1] == "passed"
    assert [len(finished(project, f"{chunk}-1", "judge")) for chunk in CHUNKS] == [0, 0, 1]
    kinds = [(each.kind, each.body.get("stage")) for each in events(project, "chunk-03-1")]
    assert kinds.index(("stubs", None)) < kinds.index(("stage_started", "judge")) and len(box.validated) == 1


def test_the_base_branch_is_judged_after_a_run_that_ended_early_too(project, box):
    from airlock_engine.ledger import Ledger
    earlier(project, "T-000", ["AC-01"])
    path = three(project, box, rounds=1)
    box.rounds += [limited()]
    box.cards.append({"AC-01": "met"})
    run(path, box)
    (done,) = finished(project, "stubs-1", "judge")
    assert done["output"]["judged"][0]["run"] == "judge-1"
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        said = report.report_text(ledger.run("stubs-1"), ledger.events("stubs-1"))
    finally:
        ledger.close()
    assert "Judged after the scenarios, lane toy (judge-1)" in said


def test_the_follower_writes_again_what_was_put_back_and_then_ends(project, box, airlock, clock, monkeypatch):  # noqa: F811
    from airlock_engine import cli, forge
    from airlock_engine.context import Services
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local()))
    path = three(project, box)
    box.stub_reports.append((1, WEAK))
    assert run(path, box)[1] == "failed"
    code, out, err = airlock("run", "--lane", "agree-tests")
    assert code == 0 and "stubs-1: passed" in out and "still wait" not in err
