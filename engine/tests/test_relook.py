"""With `relook`, a round that splits on a few cases has two fresh readers read only those before the chunk is handed
back. A slip is agreed on the second look; a gap splits again (airlock-lab design note
2026-12-18-airlock-second-look-design.md)."""
import json

import pytest
from airlock_engine import lanes, report
from airlock_engine.ledger import Ledger
from engine_helpers import FakeSandboxes, answers
from test_agreement_scenarios import AGREE, SCENARIOS, events, finished, project_with, written

RELOOK = SCENARIOS.replace("      readers:", "      relook: {max: 10}\n      readers:")
EXPLAINED = RELOOK.replace("      readers:", "      explain: {model: claude-sonnet-5-5, usd: 0.50}\n      readers:")
AGREED = {"case-1.json": '{"exit": 0, "stdout": {"n": 1}}', "case-2.json": '{"exit": 2, "stdout": null}'}
SLIP = AGREED | {"case-2.json": '{"exit": 0, "stdout": {"n": 9}}'}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def run(path, box, chunk="chunk-01"):
    from airlock_engine import control, forge
    from airlock_engine.context import Services
    return control.start(path, "agree-tests", chunk, services=Services(sandboxes=box, forge=forge.Local()))


def agreed(project, run_id):
    return json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())


def compares(project, run_id):
    return [(each["signal"], each["output"]) for each in finished(project, run_id, "compare")]


def test_a_chunk_whose_split_cases_agree_on_a_second_look_is_agreed_and_its_scenarios_written(project, box):
    path = project_with(project, text=RELOOK)
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [signal for signal, _ in compares(project, run_id)] == ["split", "agreed"]
    assert agreed(project, run_id)["answers"] == {k: json.loads(v) for k, v in AGREED.items()}
    assert len(written(project)) == 2


def test_the_fresh_readers_are_handed_only_the_split_cases_and_never_the_earlier_answers(project, box):
    path = project_with(project, text=RELOOK)
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    run(path, box)
    assert [each["role"] for each in box.opened] == ["reader"] * 4
    assert [each["cases"] for each in box.opened[2:]] == [["case-2.json"], ["case-2.json"]]
    for each in box.opened[2:]:
        handed = [p for p in each["root"].rglob("*") if p.is_file() and "answers" not in p.relative_to(each["root"]).parts]
        seen = "".join(p.read_text() for p in handed)
        assert '"n": 9' not in seen and '"n": 1' not in seen
    assert len({each["name"] for each in box.opened}) == 4   # each one a fresh sandbox


def test_a_case_that_splits_again_hands_the_chunk_back_with_the_explainer(project, box):
    path = project_with(project, text=EXPLAINED)
    from test_agreement_explain import explains
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(SLIP), explains()]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert [signal for signal, _ in compares(project, run_id)] == ["split", "not_agreed"]
    assert box.opened[-1]["role"] == "explainer"
    folder = project / "answers" / "chunk-01" / run_id
    assert (folder / "disagreements-1.json").exists() and (folder / "disagreements-1-second-look.json").exists()
    assert written(project) == {}


def test_a_chunk_with_more_split_cases_than_max_is_handed_back_at_once(project, box):
    path = project_with(project, text=RELOOK.replace("max: 10", "max: 1"))
    both = {"case-1.json": '{"exit": 0, "stdout": {"n": 7}}', "case-2.json": '{"exit": 0, "stdout": {"n": 8}}'}
    box.rounds += [answers(AGREED), answers(both)]
    run_id, result, _ = run(path, box)
    assert result == "failed" and len(box.opened) == 2
    assert {signal for signal, _ in compares(project, run_id)} == {"not_agreed"}


def test_agreed_answers_list_the_cases_agreed_on_a_second_look(project, box):
    path = project_with(project, text=RELOOK)
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    run_id, _, _ = run(path, box)
    assert agreed(project, run_id)["relooked"] == ["case-2.json"]


def test_the_ledger_records_how_many_cases_were_relooked_and_held_never_which(project, box):
    path = project_with(project, text=RELOOK)
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    run_id, _, _ = run(path, box)
    (_, last), = compares(project, run_id)[1:]
    assert (last["relooked"], last["split_again"]) == (1, 0)
    logged = json.dumps([each.body for each in events(project, run_id)])
    assert "case-2" not in logged


def test_a_lane_without_relook_hands_back_a_split_chunk_at_once(project, box):
    path = project_with(project, text=SCENARIOS)
    box.rounds += [answers(AGREED), answers(SLIP)]
    run_id, result, _ = run(path, box)
    assert result == "failed" and len(box.opened) == 2
    assert lanes.load(path).agree["agree-tests"].agree.relook is None


def test_the_report_says_how_many_split_and_how_many_agreed_on_a_second_look(project, box):
    path = project_with(project, text=RELOOK)
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    run_id, _, _ = run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "second look: 1 cases split; on a second look 1 agreed and 0 split again" in text


def test_recheck_never_carries_a_case_the_last_run_agreed_only_on_a_second_look(project, box):
    from engine_helpers import edit_spec, git, spec_checkout
    from test_agreement_recheck import checker
    text = RELOOK.replace("      readers:", "      recheck: {model: claude-sonnet-5-5, usd: 0.30, sample: 0}\n      readers:")
    path = project_with(project, text=text)
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    assert run(path, box)[1] == "passed"
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    box.rounds += [checker([]), answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["cases"] for each in box.opened[5:]] == [["case-2.json"], ["case-2.json"]]
    checked, = finished(project, run_id, "recheck")
    assert (checked["output"]["relooked"], checked["output"]["carried"]) == (1, 1)


def test_relook_s_max_is_held_to_at_least_one(project):
    with pytest.raises(lanes.LaneError):
        lanes.load(project_with(project, text=RELOOK.replace("max: 10", "max: 0")))


def test_an_agreement_lane_without_scenarios_takes_relook_too(project, box):
    path = project_with(project, text=AGREE.replace("      readers:", "      relook: {max: 10}\n      readers:"))
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(AGREED)]
    assert run(path, box)[1] == "passed"


def test_a_round_that_splits_again_ends_the_loop_with_no_empty_round_after_it(project, box):
    from engine_helpers import edit_spec
    text = RELOOK.replace("      readers:", "      recheck: {model: claude-sonnet-5-5, usd: 0.30}\n      readers:")
    path = project_with(project, text=text)
    box.rounds += [answers(AGREED), answers(AGREED)]
    assert run(path, box)[1] == "passed"
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")   # not a checkout: read whole
    box.rounds += [answers(AGREED), answers(SLIP), answers(AGREED), answers(SLIP)]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert [signal for signal, _ in compares(project, run_id)] == ["split", "not_agreed"]
    reads = [each.body for each in events(project, run_id) if each.kind == "stage_started"
             and each.body["stage"].startswith("read-")]
    assert [each["iteration"] for each in reads] == [1, 1, 2, 2]
