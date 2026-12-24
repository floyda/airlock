"""After a spec edit, the hidden tests are tried on the stubs once: by the run that agrees the last chunk on the older
spec, on whichever lane (airlock-lab design note 2026-12-24-airlock-hidden-tests-side-by-side-design.md)."""
import json

import pytest

from airlock_engine import agreement, checks, control, forge, lanes, proof, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import FakeSandboxes, answers
from test_agreement_scenarios import AGREED, SCENARIOS, events, project_with, spec_changed, written

ONE, TWO = "agree-tests", "agree-more"
SAID = "no stubs run has passed on the hidden tests as they are now"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def run(path, box, lane, chunk=None, *, agrees=True):
    second = AGREED if agrees else {**AGREED, "case-1.json": '{"exit": 0, "stdout": {"n": 7}}'}
    box.rounds += [answers(AGREED), answers(second)]
    return control.start(path, lane, chunk, services=Services(sandboxes=box, forge=forge.Local()))


@pytest.fixture
def drafted(project, box):
    """Two agreement lanes on one hidden-tests folder, a chunk each, both agreed; then the spec is edited."""
    more = SCENARIOS.replace(ONE, TWO).replace("cases:   cases", "cases:   cases-more")
    path = project_with(project, text=SCENARIOS + more.replace("answers: answers", "answers: answers-more"))
    (project / "cases-more" / "chunk-51").mkdir(parents=True)
    (project / "answers-more").mkdir(exist_ok=True)
    for case in (project / "cases" / "chunk-01").iterdir():
        (project / "cases-more" / "chunk-51" / case.name).write_bytes(case.read_bytes())
    loaded = lanes.load(path)
    assert loaded.agree[TWO].agree.cases != loaded.agree[ONE].agree.cases
    assert loaded.agree[TWO].agree.answers != loaded.agree[ONE].agree.answers
    assert run(path, box, ONE)[1] == run(path, box, TWO)[1] == "passed"
    assert len(box.stubbed) == 2   # nothing was from an older spec: each run tries what it wrote, as before
    spec_changed(project)
    box.stubbed.clear()
    return path


def refused(path) -> bool:
    return any(SAID in each for each in checks.problems(path))


def report_of(project, run_id) -> str:
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()


def weak(*idents):
    return 1, {"stubs": [{"name": "exit-0", "passed": [{"id": each, "allowed": False} for each in idents],
                          "errored": []}], "proved": [], "error": False, "ok": False}


@pytest.mark.stubs_record
def test_the_stubs_are_tried_once_after_the_last_lane_on_every_lane_s_scenarios(project, box, drafted):
    first, result, _ = run(drafted, box, ONE)
    assert result == "passed" and box.stubbed == [] and refused(drafted)
    assert "Stubs not tried yet: the hidden tests still hold 1 chunk(s) from an older spec" in report_of(project, first)
    last, result, _ = run(drafted, box, TWO)
    (tried,) = box.stubbed
    assert result == "passed" and set(written(project)) < set(tried["files"]) and len(written(project)) == 4
    (record,) = [each.body for each in events(project, last) if each.kind == proof.EVENT]
    assert record["holdouts_hash"] == proof.holdouts_hash(project / "holdouts") and not refused(drafted)
    assert "Stubs not tried yet" not in report_of(project, last)


@pytest.mark.stubs_record
def test_until_then_check_says_which_run_will_try_them_and_not_to_do_it_by_hand(drafted, box):
    run(drafted, box, ONE)
    (found,) = [each for each in checks.problems(drafted) if SAID in each]
    assert "the run that agrees the last chunk on an older spec tries them" in found and "airlock stubs" not in found


@pytest.mark.stubs_record
def test_a_last_chunk_that_is_handed_back_leaves_the_stubs_to_the_run_that_agrees_it(project, box, drafted):
    run(drafted, box, ONE)
    assert run(drafted, box, TWO, agrees=False)[1:] == ("failed", "not_agreed")
    assert box.stubbed == [] and refused(drafted)
    assert run(drafted, box, TWO)[1] == "passed" and len(box.stubbed) == 1 and not refused(drafted)


def test_a_chunk_agreed_by_name_waits_for_the_others_too(box, drafted):
    run(drafted, box, TWO, "chunk-51")
    assert box.stubbed == []
    run(drafted, box, ONE, "chunk-01")
    assert len(box.stubbed) == 1


@pytest.mark.stubs_record
def test_a_weak_scenario_of_an_earlier_lane_is_found_stays_and_is_written_again_by_that_lane_with_nothing_read(
        project, box, drafted):
    run(drafted, box, ONE)
    box.stub_reports.append(weak("chunk-01-case-2"))
    run_id, result, reason = run(drafted, box, TWO)
    assert result == "failed" and reason.startswith("scenarios_weak") and reason.endswith(f"then also run {ONE}")
    assert "answers--chunk-01--case-2.yaml" in written(project) and refused(drafted)
    config = lanes.load(drafted)
    assert [agreement.put_back(config.agree[each]) for each in (ONE, TWO)] == [["chunk-01"], ["chunk-51"]]
    template = project / "scenarios.yaml"
    template.write_text(template.read_text().replace("stderr: {not_empty: true}", 'stdout: {exact: ""}'))
    box.rounds.clear()
    opened, services = len(box.opened), Services(sandboxes=box, forge=forge.Local())
    box.stubbed.clear()
    for lane in (ONE, TWO):
        assert control.start(drafted, lane, services=services)[1] == "passed"
    assert len(box.opened) == opened and len(box.stubbed) == 1 and not refused(drafted)
    assert all("not_empty" not in text for text in written(project).values())
    assert [agreement.put_back(config.agree[each]) for each in (ONE, TWO)] == [[], []]


def test_a_scenario_still_weak_after_it_was_written_again_can_be_written_once_more(project, box, drafted):
    run(drafted, box, ONE)
    box.stub_reports.append(weak("chunk-01-case-2"))
    run(drafted, box, TWO)
    run(drafted, box, TWO)   # chunk-51 is back, and chunk-01 is not mended yet: weak again
    lane = lanes.load(drafted).agree[ONE]
    box.stub_reports.append(weak("chunk-01-case-2"))
    services = Services(sandboxes=box, forge=forge.Local())
    assert control.start(drafted, ONE, services=services)[1] == "failed"
    assert agreement.put_back(lane) == ["chunk-01"]


def test_airlock_stubs_marks_a_weak_scenario_s_chunk_to_be_written_again(project, box, drafted):
    run(drafted, box, ONE)
    run(drafted, box, TWO)
    box.stub_reports.append(weak("chunk-51-case-1"))
    _, result, reason = proof.start(lanes.load(drafted), "toy", services=Services(sandboxes=box, forge=forge.Local()))
    assert result == "failed" and reason.endswith(f"then also run {TWO}")
    assert agreement.put_back(lanes.load(drafted).agree[TWO]) == ["chunk-51"]


@pytest.mark.stubs_record
def test_a_chunk_never_agreed_holds_nothing_up(project, box):
    """Tickets may start on the chunks agreed so far, so those are tried at once, as they were."""
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    assert run(path, box, ONE, "chunk-01")[1] == "passed"
    assert len(box.stubbed) == 1 and not refused(path)
