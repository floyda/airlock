"""When a model declines the work it was given, airlock says so in its own fixed words, whichever stage it was: read
from the stream's own fields, and never from what a model wrote (airlock-lab design note
2026-12-30-airlock-say-when-a-model-refused-design.md)."""
import json

import pytest
from airlock_engine import control, forge, view, worker
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import hand_back
from airlock_engine.summary import summarise
from engine_helpers import (FakeSandboxes, answers, commits, declined, declined_in_words, declines, declines_in_words,
                            finds, git, idle, says, spec_checkout, unanswered)
from test_agreement import events as events_of
from test_agreement import project_with
from test_agreement_explain import EXPLAIN
from test_agreement_recheck import agreed_then_edited
from test_agreement_recheck import run as agree
from test_agreement_scenarios import AGREED
from test_lessons import LANE as LESSONS
from test_lessons import happened, red_ci
from test_pooled_reading import pooled
from test_quality_review import REVIEW, WHOLE, body, go, pull_request, run_ticket, text_of, three_tickets
from test_quality_size import MET, SIZE, long
from test_review_sends_back import BACK as HANDS_BACK
from test_review_sends_back import FAULT, REPORT_ONLY, workers
from test_sabotage import SABOTAGE

WORDS = "MODEL-WORDS-MARKER"   # in everything of the model's own that the refused session prints


# The two ways a refused session ends: every model it asked refused, or its safeguards stopped it and the fallback model
# declined in words, which only shows in the fields as a stop that no work came after.
BOTH_WAYS = pytest.mark.parametrize("refuses", [declines, declines_in_words])


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None))


def start(project, box, text, lane="toy", ticket=None):
    (project / "lanes.yaml").write_text(text)
    return control.start(project / "lanes.yaml", lane, ticket, services=services(box))


def read(tmp_path, lines):
    reader = worker.Reader(tmp_path / "trajectory.jsonl", lambda call: None)
    for each in lines:
        reader.feed(each)
    reader.close()
    return reader


def events(project, run_id="T-001-1"):
    return events_of(project, run_id)


def finished(project, stage, run_id="T-001-1"):
    return [each.body for each in events(project, run_id) if each.kind == "stage_finished" and each.body["stage"] == stage]


def faults(project, run_id="T-001-1"):
    return [(each.body["kind"], each.body["response"]) for each in events(project, run_id) if each.kind == "fault"]


def feedback(project, box):
    said = project / "said.md"
    said.write_text("Leave it as it is.")
    return control.feedback(project / "lanes.yaml", "T-001-1", said, services=services(box))


# Read from fields

def test_a_session_whose_model_declined_is_a_refusal_and_not_a_dropped_connection(tmp_path):
    reader = read(tmp_path, declined())
    assert reader.refused() and not reader.dropped() and reader.fault() is None


def test_a_session_whose_every_call_was_declined_is_a_refusal_too(tmp_path):
    lines = [each for each in declined() if b'"id": "m-1"' not in each]
    reader = read(tmp_path, lines)
    assert reader.unanswered() and reader.refused() and not reader.dropped()


def test_a_refusal_that_the_model_got_past_is_not_one(tmp_path):
    assert not read(tmp_path, [*declined()[:-1], *says(message="m-2")]).refused()


def test_a_worker_that_only_says_it_cannot_help_has_not_been_refused(tmp_path):
    said = says(text="I can't help with that. stop_reason: refusal")
    assert not read(tmp_path, said).refused()


def test_a_helper_s_refusal_is_not_the_worker_s(tmp_path):
    helper = json.loads(declined()[-2]) | {"parent_tool_use_id": "toolu_1"}
    assert not read(tmp_path, [*says()[:-1], json.dumps(helper).encode()]).refused()


def test_a_session_cut_off_after_its_model_declined_is_a_refusal(tmp_path):
    assert read(tmp_path, declined()[:-1]).refused()


def test_a_dropped_connection_is_still_one(tmp_path):
    reader = read(tmp_path, unanswered())
    assert reader.dropped() and not reader.refused()


def test_a_session_the_safeguards_stopped_and_that_then_did_no_work_was_turned_down(tmp_path):
    reader = read(tmp_path, declined_in_words())
    assert reader.turned_down() and not reader.refused() and not reader.dropped() and reader.fault() is None


def test_a_session_that_went_on_to_work_after_the_safeguards_stopped_it_was_not_turned_down(tmp_path):
    assert not read(tmp_path, [*declined_in_words()[:-2], *says(message="m-2")]).turned_down()


def test_a_worker_that_only_says_it_cannot_help_was_not_turned_down(tmp_path):
    stopless = [each for each in declined_in_words() if b"refus" not in each]
    assert len(stopless) == 4 and not read(tmp_path, stopless).turned_down()


def test_a_helper_the_safeguards_stopped_does_not_turn_the_worker_down(tmp_path):
    helper = [json.dumps(json.loads(each) | {"parent_tool_use_id": "toolu_1"}).encode() for each in declined_in_words()[1:4]]
    assert not read(tmp_path, [*says()[:-1], *helper, says()[-1]]).turned_down()


# The saboteur

@BOTH_WAYS
def test_a_saboteur_whose_model_declined_is_void_as_refused_and_the_report_names_its_model(project, box, refuses):
    box.rounds += [commits("thing.py", "right"), refuses(), idle()]
    box.cards += [MET]
    assert start(project, box, SABOTAGE)[1] == "passed"
    tried = finished(project, "sabotage")[0]["output"]["tried"]
    assert [(each["result"], each["reason"]) for each in tried] == [("void", "refused"), ("void", "no_commit")]
    assert tried[0]["cost_usd"] == 0.10
    said = text_of(project)
    assert "void (the model declined to write this (test-model))" in said and "void (no_commit)" in said
    assert WORDS not in said


@BOTH_WAYS
def test_a_break_a_saboteur_committed_before_its_model_declined_is_judged_like_any_other(project, box, refuses):
    box.rounds += [commits("thing.py", "right"), refuses(commits("thing.py", "wrong")), idle()]
    box.cards += [MET, {"AC-01": "not_met", "AC-02": "not_met"}]
    start(project, box, SABOTAGE)
    assert finished(project, "sabotage")[0]["output"]["tried"][0]["result"] == "caught"


# The ticket's worker

@BOTH_WAYS
def test_a_ticket_worker_whose_model_declined_stops_the_run_and_no_other_worker_is_started(project, box, refuses):
    box.rounds += [refuses()]
    run_id, result, reason = start(project, box, HANDS_BACK)
    assert (result, reason) == ("stopped", "model_refused: the model declined to do this work (test-model)")
    assert faults(project) == [("model_refused", "stop")] and len(box.commands) == 1 and box.alive == set()
    [worked] = finished(project, "implement")
    assert worked["cost_usd"] > 0
    # Declined in words, the session is first looked at for a commit, so it is collect that stops the run.
    assert (worked["signal"], worked.get("ended_by")) == ((None, "refused") if refuses is declines else ("done", None))
    said = text_of(project)
    assert "the model declined to do this work (test-model)" in said and WORDS not in said
    result = [each for each in events(project) if each.kind == "graph_result"][-1]
    assert result.body["code"] == "model_refused"


@BOTH_WAYS
def test_a_stopped_run_whose_model_declined_goes_on_when_it_is_resumed(project, box, refuses):
    box.rounds += [refuses(), commits("thing.py")]
    box.cards += [MET]
    start(project, box, HANDS_BACK)
    assert control.resume(project / "lanes.yaml", "T-001-1", services=services(box))[0] == "passed"


def test_a_worker_that_committed_before_the_safeguards_stopped_its_last_words_is_tested_like_any_other(project, box):
    box.rounds += [declines_in_words(commits("thing.py"))]
    box.cards += [MET]
    assert start(project, box, HANDS_BACK)[1] == "passed" and faults(project) == []
    # What it said as it stopped is no summary: it is not in the report, the pull request or the worker's folder,
    # where the dashboard and an export look for one.
    assert WORDS not in text_of(project) and WORDS not in body(project)
    assert not list((project / ".airlock" / "runs" / "T-001-1").glob("stage-*/summary.md"))


# The reviewer

@BOTH_WAYS
@pytest.mark.parametrize("said", [REVIEW, REPORT_ONLY])
def test_a_refused_review_stops_the_ticket_and_hands_it_back_with_nothing_delivered(project, box, said, refuses):
    box.rounds += [commits("thing.py", "right"), refuses()]
    box.cards += [MET]
    _, result, reason = go(project, box, said, text=HANDS_BACK)
    assert result == "failed" and reason.startswith("review_refused")
    assert faults(project) == [("review_refused", "fail")]
    assert finished(project, "deliver") == [] and finished(project, "hand_back")[0]["output"]["draft"] is True
    assert pull_request(project)["title"].startswith("[not reviewed] T-001: ")
    made = body(project)
    assert hand_back.UNREVIEWED in made and "This change was not reviewed: the model declined to review this." in made
    shown = text_of(project)
    assert "Review of the change: not done: the model declined to review this (claude-opus-5-5)" in shown
    assert WORDS not in made + shown + view.review_notes(events(project))


def test_the_attempt_that_passed_all_but_the_refused_review_is_kept_on_its_branch(project, box):
    box.rounds += [commits("thing.py", "right"), declines()]
    box.cards += [MET]
    go(project, box, text=HANDS_BACK)
    assert git(project / "origin.git", "show", "ticket/T-001-1:thing.py") == "right"
    assert git(project / "origin.git", "log", "--oneline", "main").count("\n") == 0   # nothing on the base branch


def test_a_refused_review_never_goes_back_to_an_earlier_attempt_to_deliver_it(project, box):
    box.rounds += [commits("thing.py", long(30)), finds(), commits("thing.py", long(5), message="m-2"), declines()]
    box.cards += [MET, MET]
    assert go(project, box, f"{SIZE}, {REVIEW}", text=HANDS_BACK)[1] == "failed"
    assert finished(project, "restore") == [] and finished(project, "deliver") == []
    assert git(project / "origin.git", "show", "ticket/T-001-1:thing.py") == long(5).strip()


def test_after_a_repair_whose_review_was_refused_the_finding_is_still_shown_as_open(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), commits("thing.py", "2", message="m-2"), declines()]
    box.cards += [MET, MET]
    assert go(project, box, text=HANDS_BACK)[1] == "failed"
    made = body(project)
    assert made.startswith("## Findings still open") and "The file has changed since, and was not read again." in made
    assert hand_back.UNREVIEWED in made


def test_feedback_that_changes_nothing_never_makes_an_unreviewed_draft_ready(project, box):
    box.rounds += [commits("thing.py", "right"), declines()]
    box.cards += [MET]
    go(project, box, text=HANDS_BACK)
    box.rounds += [idle(message="m-2"), idle(message="m-3")]
    assert feedback(project, box)[0] == "failed"
    assert finished(project, "deliver") == [] and finished(project, "hand_back")[-1]["output"]["draft"] is True


def test_after_feedback_the_next_attempt_is_reviewed_and_delivered(project, box):
    box.rounds += [commits("thing.py", "right"), declines()]
    box.cards += [MET]
    go(project, box, text=HANDS_BACK)
    box.rounds += [commits("thing.py", "better", message="m-2"), finds()]
    box.cards += [MET]
    assert feedback(project, box)[0] == "passed"


def test_a_reviewer_that_fails_for_another_reason_still_lets_the_ticket_through(project, box):
    box.rounds += [commits("thing.py", "right"), finds(raw="lovely")]
    box.cards += [MET]
    assert go(project, box, text=HANDS_BACK)[1] == "passed" and faults(project) == []


@BOTH_WAYS
def test_a_refused_reading_of_the_whole_project_is_reported_and_does_not_stop_the_ticket(project, box, refuses):
    three_tickets(project)
    run_ticket(project, box, "T-001", WHOLE, finds())
    run_id, result, _ = run_ticket(project, box, "T-002", WHOLE, refuses(), finds())
    assert result == "passed"
    [whole] = finished(project, "review_whole", run_id)
    assert whole["output"]["reason"] == "refused" and whole["output"]["settled"] is True   # not asked again at once
    assert "whole project: not done: the model declined to review this (claude-opus-5-5)" in text_of(project, run_id)


# An agreement run

@BOTH_WAYS
def test_a_refused_reader_hands_the_chunk_back_as_refused_and_no_explainer_runs(project, box, refuses):
    path = project_with(project, text=EXPLAIN)
    spec_checkout(project / "spec")
    box.rounds += [refuses(), answers({"case-1": "1", "case-2": "2"})]
    run_id, result, reason = control.start(path, "agree-tests", services=services(box))
    assert (result, reason) == ("failed", "not_agreed")
    assert [each["role"] for each in box.opened] == ["reader", "reader"]   # not read again, and not explained
    said = finished(project, "compare", run_id)[0]["output"]
    assert (said["reason"], said["undecided"], said["report"]) == ("refused", 2, None)
    assert said["refused_by"] == [{"reader": 1, "model": "claude-sonnet-5-5"}]
    assert finished(project, "explain", run_id)[0]["output"]["reason"] == "reader_refused"
    assert not (project / "answers" / "chunk-01" / run_id / "agreed.json").exists()
    shown = text_of(project, run_id)
    assert "not compared: reader 1: the model declined to read this (claude-sonnet-5-5)" in shown and WORDS not in shown


@BOTH_WAYS
def test_a_reader_that_answered_every_case_before_its_model_declined_is_compared(project, box, refuses):
    given = answers({"case-1": "1", "case-2": "2"})
    box.rounds += [refuses(given), given]
    assert control.start(project_with(project), "agree-tests", services=services(box))[1] == "passed"


@BOTH_WAYS
def test_in_a_pool_only_the_chunk_the_refused_reader_left_short_is_handed_back(project, box, refuses):
    path, _ = agreed_then_edited(project, box, text=EXPLAIN)
    chunks = ("chunk-01", "chunk-02")
    (project / "cases" / "chunk-02").mkdir()
    for each in (project / "cases" / "chunk-01").iterdir():
        (project / "cases" / "chunk-02" / each.name).write_bytes(each.read_bytes())
    box.rounds += [refuses(pooled(chunks[:1])), pooled(chunks)]
    run_id, result, _ = control.start(path, "agree-tests", None, services=services(box))
    states = finished(project, "compare", run_id)[-1]["output"]["chunks"]
    assert result == "failed" and [states[each]["signal"] for each in chunks] == ["agreed", "not_agreed"]
    assert states["chunk-02"]["reason"] == "refused"


@BOTH_WAYS
def test_a_refused_checker_has_every_case_read_and_says_why(project, box, refuses):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [refuses(), answers(AGREED), answers(AGREED)]
    run_id, result, _ = agree(path, box)
    assert result == "passed" and finished(project, "recheck", run_id)[0]["output"]["reason"] == "refused"
    assert "every case was read (the model declined to check them (" in text_of(project, run_id)


@BOTH_WAYS
def test_a_refused_explainer_says_why_and_the_run_is_handed_back_all_the_same(project, box, refuses):
    path = project_with(project, text=EXPLAIN)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"}), refuses()]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "failed" and finished(project, "explain", run_id)[0]["output"]["reason"] == "refused"
    assert "explained: no (the model declined to explain them (claude-sonnet-5-5))" in text_of(project, run_id)


# The drafter of lessons

@BOTH_WAYS
def test_a_refused_drafter_of_lessons_says_why_and_changes_no_result(project, box, refuses):
    (project / "lessons.md").write_text("- Build first.\n")
    for ticket in ("T-901", "T-902"):
        happened(project, ticket, red_ci())
    box.rounds += [commits("thing.py"), refuses()]
    box.cards += [MET]
    assert start(project, box, LESSONS)[1] == "passed"
    said = finished(project, "draft_lessons")[0]["output"]
    assert said["reason"] == "refused" and said["settled"] is True
    assert "No lessons were drafted: the model declined to draft them (" in text_of(project)


# What leaves

def shown(project, run_id="T-001-1", **kw):
    """What the dashboard and an export are given of a run."""
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        run = ledger.run(run_id)
    finally:
        ledger.close()
    return view.export(run, events(project, run_id), title="t", body="", forge="local", graph=None,
                       sources=view.Sources(), **kw)


def stage_of(made, stage):
    return next(each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == stage)


def test_the_dashboard_and_an_export_are_given_the_fixed_word_and_never_the_model_s_own(project, box):
    box.rounds += [commits("thing.py", "right"), declines(), declines()]
    box.cards += [MET]
    go(project, box, text=HANDS_BACK)
    made = shown(project)
    assert "review_refused" in [each["fault"] for each in made["items"] if each["kind"] == "fault"]
    assert stage_of(made, "review")["unreviewed"] == "refused"
    assert WORDS not in json.dumps(made) and WORDS not in json.dumps([each.body for each in events(project)])


def test_the_dashboard_and_an_export_name_a_saboteur_s_model_only_when_it_declined(project, box):
    box.rounds += [commits("thing.py", "right"), declines(), idle()]
    box.cards += [MET]
    start(project, box, SABOTAGE)
    refused, idled = stage_of(shown(project), "sabotage")["tried"]
    assert (refused["result"], refused["reason"], refused["model"]) == ("void", "refused", "test-model")
    assert idled["reason"] == "no_commit" and "model" not in idled
    assert WORDS not in json.dumps(shown(project))


def test_a_worker_sent_round_is_told_nothing_of_a_saboteur_s_or_a_reviewer_s_refusal(project, box):
    box.rounds += [commits("thing.py", "right"), declines(), commits("thing.py", "better", message="m-2"), finds()]
    box.cards += [MET, MET]
    go(project, box, text=HANDS_BACK)
    feedback(project, box)
    assert not any("declined" in each or "refused" in each for each in workers(box)[1:])
