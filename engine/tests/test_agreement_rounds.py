"""Rounds of an agreement run, and what a person is shown of one: feedback starts fresh readers on the spec as it
now is and reaches none of them; status, report and list give counts and paths, never a case."""
import json

import pytest

from airlock_engine import control, forge, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import FakeMeter, FakeSandboxes, answers, edit_spec, spec_checkout
from test_agreement import events, project_with
from test_agreement_lanes import AGREE

WORDS = "FEEDBACK-MARKER-91e2: the second rule is now decided by section 4."


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def note(project) -> None:
    """The owner's edit to the spec, and their note on it, in a folder of their own: everything under the credential
    file's folder (the project's root) is refused."""
    edit_spec(project / "spec")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text(WORDS + "\n")


def services(box, meter=None):
    return Services(sandboxes=box, forge=forge.Local(), meter=meter)


def handed_back(project, box, text=AGREE, meter=None):
    path = project_with(project, text=text)
    spec_checkout(project / "spec")
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box, meter))
    assert result == "failed"
    note(project)
    return path, run_id


def test_feedback_starts_a_new_round_with_fresh_readers_on_the_changed_spec(project, box):
    path, run_id = handed_back(project, box)
    (project / "spec" / "SPEC.md").write_text("# The thing, now with section 4\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    result, reason = control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert (result, reason) == ("passed", "")
    assert len(box.opened) == 4 and box.opened[2]["name"] != box.opened[0]["name"]
    said = json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())
    assert said["round"] == 2 and said["answers"] == {"case-1": 1, "case-2": 3}
    first = json.loads((project / "answers" / "chunk-01" / run_id / "disagreements-1.json").read_text())
    assert said["spec_hash"] != first["spec_hash"]


def test_the_note_reaches_a_reader_only_as_part_of_the_specification(project, box):
    path, run_id = handed_back(project, box)
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    for opened in box.opened[2:]:
        for file in opened["root"].rglob("*"):
            if file.is_file() and b"FEEDBACK-MARKER" in file.read_bytes():
                assert file.name == "CLARIFICATIONS.md" and file.parent.name == "spec", file
        assert b"FEEDBACK-MARKER" in (opened["root"] / "spec" / "CLARIFICATIONS.md").read_bytes()
    for command in box.commands[2:]:
        assert all("FEEDBACK-MARKER" not in word for word in command)
        prompt = command[command.index("-p") + 1]
        assert "may have changed" in prompt
    assert (project / ".airlock" / "runs" / run_id / "feedback-2.md").read_text() == WORDS + "\n"


def test_each_round_records_its_disagreed_and_undecided_counts(project, box):
    path, run_id = handed_back(project, box)
    box.rounds += [answers({"case-1": json.dumps({"undecided": "open"}), "case-2": "3"}),
                   answers({"case-1": "1", "case-2": "4"})]
    assert control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))[0] == "failed"
    compared = [e.body["output"] for e in events(project, run_id)
                if e.kind == "stage_finished" and e.body["stage"] == "compare"]
    assert [(each["round"], each["disagreed"], each["undecided"]) for each in compared] == [(1, 1, 0), (2, 2, 1)]
    assert (project / "answers" / "chunk-01" / run_id / "disagreements-2.json").is_file()


def test_the_cost_limit_carries_across_rounds_and_feedback_is_refused_once_it_is_spent(project, box):
    path = project_with(project, text=AGREE.replace("ticket_usd: 2.00", "ticket_usd: 0.50"))
    box.rounds += [answers({"case-1": "1", "case-2": "2"}, cost=0.30), answers({"case-1": "1", "case-2": "3"}, cost=0.25)]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "failed"
    note(project)
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert caught.value.problems == ["the run's cost limit is spent: $0.55 of $0.50; nothing was changed; raise "
                                     "ticket_usd in the lane file to allow the feedback"]


def test_feedback_on_a_passed_agreement_run_is_refused(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, _, _ = control.start(path, "agree-tests", services=services(box))
    note(project)
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert caught.value.problems == [f"run {run_id} passed; name its chunk to agree it again: "
                                     "airlock run --lane agree-tests chunk-01"]


def test_feedback_on_a_stopped_agreement_run_is_refused(project, box):
    path = project_with(project)
    box.fail_open = True
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "stopped"
    note(project)
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert caught.value.problems == [f"run {run_id} was not handed back (stopped); run its chunk again: "
                                     "airlock run --lane agree-tests chunk-01"]


def test_an_agreement_run_is_not_resumed(project, box):
    path = project_with(project)
    box.fail_open = True
    run_id, _, _ = control.start(path, "agree-tests", services=services(box))
    with pytest.raises(control.CannotStart) as caught:
        control.resume(path, run_id, services=services(box))
    assert caught.value.problems == [f"run {run_id} is an agreement lane's and is not resumed; run its chunk again: "
                                     "airlock run --lane agree-tests chunk-01"]


def test_a_metered_agreement_run_keeps_one_meter_key_across_rounds(project, box):
    meter = FakeMeter()
    path, run_id = handed_back(project, box, AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"),
                               meter=meter)
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box, meter))
    keys = {key for _, key in meter.beats}
    assert len(keys) == 1 and keys.pop().endswith(":" + run_id)
    meter.down = True
    with pytest.raises(control.CannotStart) as caught:
        control.start(path, "agree-tests", "chunk-01", services=services(box, meter))
    assert caught.value.code == "meter_down"


def shown(project, run_id: str, kind: str) -> str:
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        run = ledger.run(run_id)
        if kind == "status":
            return report.status_text(run, ledger.events(run_id), running=False)
        return report.report_text(run, ledger.events(run_id))
    finally:
        ledger.close()


def test_status_shows_a_handed_back_agreement_run_s_chunk_round_counts_and_report(project, box):
    path, run_id = handed_back(project, box)
    text = shown(project, run_id, "status")
    folder = project / "answers" / "chunk-01" / run_id
    assert "agreement: chunk chunk-01, round 1: 2 cases, 1 disagreed, 0 undecided" in text
    assert f"report: {folder / 'disagreements-1.json'}" in text
    assert f"give feedback: airlock feedback {run_id} FILE, or run the chunk again" in text
    assert "case-2" not in text


def test_status_and_report_show_where_a_passed_run_s_answers_are_and_report_adds_the_cost(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}, cost=0.20), answers({"case-1": "1", "case-2": "2"}, cost=0.30)]
    run_id, _, _ = control.start(path, "agree-tests", services=services(box))
    folder = project / "answers" / "chunk-01" / run_id
    for kind in ("status", "report"):
        text = shown(project, run_id, kind)
        assert "agreement: chunk chunk-01, round 1: 2 cases, 0 disagreed, 0 undecided" in text
        assert f"answers: {folder / 'agreed.json'}" in text
    said = shown(project, run_id, "report")
    assert "read-1" in said and "read-2" in said and "$0.50" in said


def test_list_shows_each_chunk_and_its_latest_run(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    control.start(path, "agree-tests", "chunk-01", services=services(box))
    from airlock_engine import lanes
    config = lanes.load(path)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.list_text(config, ledger)
    finally:
        ledger.close()
    lines = text.splitlines()
    at = lines.index("agree-tests")
    assert lines[at + 1:at + 3] == ["  chunk-01  passed (chunk-01-1)", "  chunk-02  none"]


def test_a_stopped_agreement_run_s_status_says_to_run_its_chunk_again_not_to_resume(project, box):
    path = project_with(project)
    box.fail_open = True
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    text = shown(project, run_id, "status")
    assert result == "stopped" and "Then: airlock run --lane agree-tests chunk-01" in text and "resume" not in text


def test_a_receiver_is_told_of_a_hand_back_with_counts_and_never_a_case(project, box):
    told = project.parent / "told.jsonl"
    receiver = project.parent / "bin" / "tell"
    receiver.parent.mkdir()
    receiver.write_text(f"#!/bin/sh\ncat >> '{told}'\necho >> '{told}'\n")
    receiver.chmod(0o755)
    path = project_with(project)
    path.write_text(path.read_text().replace("version: 1\n", f"version: 1\nnotify: {{command: ['{receiver}']}}\n", 1))
    box.rounds += [answers({"case-1": '"ANSWER-ONE"', "case-2": "2"}), answers({"case-1": '"ANSWER-TWO"', "case-2": "2"})]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    sent = [json.loads(line) for line in told.read_text().splitlines() if line.strip()]
    kinds = [each["kind"] for each in sent]
    assert result == "failed" and "agreement_handed_back" in kinds and kinds[-1] == "run_ended"
    (handed,) = [each for each in sent if each["kind"] == "agreement_handed_back"]
    assert (handed["run_id"], handed["cases"], handed["disagreed"], handed["undecided"]) == (run_id, 2, 1, 0)
    text = told.read_text()
    for word in ("ANSWER-ONE", "ANSWER-TWO", "case-1", "input case", "disagreements-1.json"):
        assert word not in text, word


@pytest.mark.parametrize("where", ["answers", "cases"])
def test_feedback_from_inside_an_agreement_lane_s_answers_or_cases_is_refused(project, box, where):
    path = project_with(project)
    (project / where / "kept.md").write_text("an agreed answer\n")
    with pytest.raises(control.CannotStart) as caught:
        control.feedback(path, "T-001-1", project / where / "kept.md", services=services(box))
    assert "an agreement lane's cases or answers" in caught.value.problems[0]


def test_status_of_a_running_agreement_run_names_the_reader_and_the_round_not_an_iteration_count(project, box):
    from airlock_engine.ledger import Event
    from airlock_engine.ledger import Run
    run = Run("chunk-01-1", "chunk-01", "agree-tests", "sha256:00", "2026-12-12T00:00:00+00:00")
    at = "2026-12-12T00:00:00+00:00"
    events = [Event(1, at, "run_started", {"ticket": "chunk-01", "lane": "agree-tests", "budgets": {"ticket_usd": 2.0},
                                           "agree": {"readers": ["a", "b"]}}),
              Event(2, at, "stage_started", {"stage": "read-2", "iteration": 1})]
    text = report.status_text(run, events, running=True)
    assert "stage: read-2 (reader 2 of 2), round 1" in text and "of ?" not in text and "iteration" not in text
