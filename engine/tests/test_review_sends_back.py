"""What a reviewer finds in a passed attempt goes back to the worker, by its risk, until nothing is left or the worker
disputes it (airlock-lab design note 2026-12-30-airlock-review-sends-faults-back-design.md)."""
import json

import pytest
from airlock_engine import control, crossing, forge, gitio, graph, lanes, lessons, raised, report, review, specs, view
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import hand_back
from airlock_sandbox.session import Ran
from engine_helpers import LANES, FakeSandboxes, commits, finds, git, says
from test_quality_review import FOUND, REVIEW, WHOLE, body, go, pull_request, run_ticket, text_of, three_tickets
from test_quality_size import MET, NOT_MET, SIZE, events, finished, long, nothing, prompt, quality, seed

FAULT = {"file": "thing.py", "line": 1, "question": 3, "kind": "fault", "risk": "high",
         "what": "An unpaid order is shown as paid.", "why": "The owner would ship it for nothing.",
         "shows": "An order whose payment was refused."}
MEDIUM = FAULT | {"risk": "medium"}
CARE = FOUND | {"kind": "care", "risk": "medium"}
LOW = FOUND | {"question": 1, "kind": "care", "risk": "low", "what": "The helper is never called."}
REPORT_ONLY = REVIEW.replace("}", ", send_back: none}")

BACK = LANES.replace("exhausted: [{fail", "exhausted: [{stage: hand_back}, {fail")


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def reviews(project):
    return [each["signal"] for each in finished(project, "review")]


def workers(box):
    """What each worker was told, in order: the reviewer's commands left out."""
    return [prompt(each) for each in box.commands if "You are the developer on one ticket" in prompt(each)]


def readers(box):
    return [prompt(each) for each in box.commands if "You are reviewing" in prompt(each)]


def times_out(repo, command):
    return says(message="m-t")[:-1], Ran(124, b"", b"", timed_out=True)


def draft(project):
    (made,) = finished(project, "hand_back")
    assert finished(project, "deliver") == [] and made["output"]["draft"] is True
    return body(project)


# Going round

def test_a_fault_sends_the_worker_round_and_the_attempt_that_puts_it_right_is_delivered(project, box):
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT), commits("thing.py", "right", message="m-2"), finds()]
    box.cards += [MET, MET]
    assert go(project, box) == ("T-001-1", "passed", "")
    assert reviews(project) == ["send_back", "done"]
    assert git(project / "origin.git", "show", "ticket/T-001-1:thing.py") == "right"
    made = body(project)
    assert "Findings still open" not in made and "Nothing to report." not in made
    assert "An unpaid order" in made.split("## Found and put right")[1]


def test_the_worker_is_told_the_fixed_words_and_each_finding_s_place_risk_and_sentences_and_nothing_else(project, box):
    box.rounds += [commits("thing.py", "wrong"), finds(LOW, CARE, FAULT), commits("thing.py", "right", message="m-2"), finds()]
    box.cards += [MET, MET]
    go(project, box)
    said = workers(box)[1]
    fault = ("- `thing.py`, line 1 (fault, high risk): An unpaid order is shown as paid. The owner would ship it for "
             "nothing. When it shows: An order whose payment was refused.\n")
    care = ("- `thing.py`, line 1 (said twice, medium risk): The price is written here and in prices.py. A change to one "
            "will miss the other.\n")
    assert f"{crossing.REVIEW_FAULT}\n\n{fault}{care}\n{crossing.REVIEW_ASK}\n" in said   # the highest risk first
    assert "never called" not in said and "SCN-" not in said and "scorecard" not in said.lower() and "AC-01: met" not in said


def test_the_worker_goes_on_in_its_own_sandbox_and_the_reviewer_never_meets_it(project, box):
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT), commits("thing.py", "right", message="m-2"), finds()]
    box.cards += [MET, MET]
    go(project, box)
    assert [each.get("role", "worker") for each in box.opened] == ["worker", "reviewer", "reviewer"]
    assert [each["output"]["mode"] for each in finished(project, "implement")] == ["fresh", "resumed"]
    assert box.alive == set()


def test_a_new_fault_after_that_round_sends_the_worker_round_again_until_a_review_finds_none(project, box):
    other = FAULT | {"question": 4, "what": "A refund is counted twice."}
    box.rounds += [commits("thing.py", "1"), finds(FAULT), commits("thing.py", "2", message="m-2"), finds(other),
                   commits("thing.py", "3", message="m-3"), finds()]
    box.cards += [MET, MET, MET]
    assert go(project, box)[1] == "passed" and reviews(project) == ["send_back", "send_back", "done"]
    assert "A refund is counted twice." in workers(box)[2] and "unpaid" not in workers(box)[2]


def test_an_attempt_that_breaks_a_criterion_while_it_puts_a_fault_right_goes_round_as_any_other(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), commits("thing.py", "2", message="m-2"),
                   commits("thing.py", "3", message="m-3"), finds()]
    box.cards += [MET, NOT_MET, MET]
    assert go(project, box)[1] == "passed" and reviews(project) == ["send_back", "done"]
    assert "AC-01: not met" in workers(box)[2]


@pytest.mark.parametrize("lowest, sent", [("high", ["high"]), ("medium", ["high", "medium"]), ("low", ["high", "medium", "low"])])
def test_only_findings_at_or_above_the_lane_s_risk_go_back(project, box, lowest, sent):
    box.rounds += [commits("thing.py", "1"), finds(LOW, CARE, FAULT), commits("thing.py", "2", message="m-2"), finds()]
    box.cards += [MET, MET]
    go(project, box, REVIEW.replace("}", f", send_back: {lowest}}}"))
    assert [each["risk"] for each in finished(project, "review")[0]["output"]["sent"]] == sent


def test_a_low_finding_alone_sends_nobody_round_and_is_reported(project, box):
    box.rounds += [commits("thing.py", "1"), finds(LOW)]
    box.cards += [MET]
    assert go(project, box)[1] == "passed" and reviews(project) == ["done"]
    assert "(nothing needs it, low risk)" in body(project)


def test_a_lane_that_only_reports_tells_no_worker_and_shows_the_fault_first(project, box):
    box.rounds += [commits("thing.py", "1"), finds(CARE, FAULT)]
    box.cards += [MET]
    assert go(project, box, REPORT_ONLY)[1] == "passed" and len(workers(box)) == 1
    assert finished(project, "review")[0]["iteration"] == 0 and "sent" not in finished(project, "review")[0]["output"]
    made = body(project)
    assert made.startswith("## Findings still open\n\n" + review.OPEN) and "(said twice, medium risk)" in made


def test_a_lane_with_no_reviewer_runs_the_stages_it_did(project):
    (project / "lanes.yaml").write_text(quality(LANES, SIZE))
    config = lanes.load(project / "lanes.yaml")
    loop = next(each for each in specs.placed(graph.parse(config.graphs["default"]), config.lanes["toy"])
                if isinstance(each, graph.Loop))
    assert [each.stage for each in loop.body][-1] == "size" and loop.until == ("size", "passed")


def test_the_review_is_the_build_loop_s_last_stage_after_the_size_limit(project):
    (project / "lanes.yaml").write_text(quality(LANES, f"{SIZE}, {WHOLE}"))
    config = lanes.load(project / "lanes.yaml")
    nodes = specs.placed(graph.parse(config.graphs["default"]), config.lanes["toy"])
    loop = next(each for each in nodes if isinstance(each, graph.Loop))
    assert [each.stage for each in loop.body][-4:] == ["filter", "size", "review_whole", "review"]
    assert loop.until == ("review", "done")
    assert [each.stage for each in nodes[-1].converged] == ["deliver"]


def test_a_file_too_long_and_a_fault_in_the_same_attempt_go_back_in_one_round(project, box):
    box.rounds += [commits("thing.py", long(12)), finds(FAULT), commits("thing.py", long(5), message="m-2"), finds()]
    box.cards += [MET, MET]
    assert go(project, box, f"{SIZE}, {REVIEW}")[1] == "passed"
    said = workers(box)[1]
    assert said.index(crossing.SIZE_ASK) < said.index(crossing.REVIEW_BOTH) < said.index(crossing.REVIEW_FAULT)
    assert "- `thing.py`: 12 lines; the limit is 10" in said and "An unpaid order" in said and len(workers(box)) == 2


# What the worker disputes

def test_a_worker_that_commits_nothing_has_its_attempt_delivered_with_a_medium_finding_under_disputed(project, box):
    box.rounds += [commits("thing.py", "right", text="The passing one."), finds(MEDIUM), nothing(message="m-2")]
    box.cards += [MET]
    assert go(project, box)[1] == "passed" and finished(project, "restore") == []
    made = body(project)
    assert "Findings still open" not in made and f"## Disputed\n\n{review.DISPUTED}\n\n1. `thing.py`, line 1 (fault" in made
    assert "Sent back to the worker: thing.py:1 (fault, medium risk): disputed by the worker." in text_of(project)


def test_a_high_risk_that_the_worker_disputes_by_committing_nothing_hands_the_ticket_back_at_once(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT, CARE), nothing(message="m-2")]
    box.cards += [MET]
    assert go(project, box, text=BACK)[1] == "failed" and len(workers(box)) == 2
    made = draft(project)
    top, rest = made.split("## Disputed")
    assert top.startswith("## Findings still open") and "An unpaid order" in top and review.LEFT in top
    assert "The price is written here" in rest and "An unpaid order" not in rest
    assert hand_back.HELD.format(hand_back.HELD_WHY["disputed"]) in made
    assert pull_request(project)["title"].startswith("[findings open] T-001: ")


@pytest.mark.parametrize("again, ends", [([FAULT], "failed"), ([], "passed"), ([MEDIUM], "passed")])
def test_a_high_risk_left_while_another_file_was_changed_comes_back_unless_the_reviewer_withdraws_or_lowers_it(
        project, box, again, ends):
    other = CARE | {"file": "build.sh"}
    box.rounds += [commits("thing.py", "1"), finds(FAULT, other), commits("build.sh", "mkdir -p out # 2\n", message="m-2"),
                   finds(*again)]
    box.cards += [MET, MET]
    assert go(project, box, text=BACK)[1] == ends
    assert reviews(project) == ["send_back", "held" if ends == "failed" else "done"] and len(workers(box)) == 2
    assert body(project).startswith("## Findings still open") == (ends == "failed")
    assert ("## Disputed" in body(project)) == (again == [MEDIUM])


def test_a_disputed_high_risk_is_not_forgotten_when_a_later_round_is_for_something_else(project, box):
    new = CARE | {"question": 4, "file": "build.sh"}
    box.rounds += [commits("thing.py", "1"), finds(FAULT, CARE | {"file": "build.sh"}),
                   commits("build.sh", "mkdir -p out # 2\n", message="m-2"), finds(FAULT, new), nothing(message="m-3")]
    box.cards += [MET, MET]
    assert go(project, box, text=BACK)[1] == "failed" and reviews(project) == ["send_back", "send_back"]
    assert "An unpaid order" not in workers(box)[2]   # it is not sent again
    assert "An unpaid order" in draft(project).split("## Disputed")[0]


def test_a_disputed_finding_is_not_sent_again_and_the_reviewer_is_told_what_became_of_each(project, box):
    other = CARE | {"file": "build.sh", "what": "The build repeats itself."}
    again = [FAULT, CARE | {"file": "build.sh", "what": "Said in other words."}]
    box.rounds += [commits("thing.py", "1"), finds(FAULT, other), commits("thing.py", "2", message="m-2"),
                   finds(again[1])]
    box.cards += [MET, MET]
    assert go(project, box)[1] == "passed" and reviews(project) == ["send_back", "done"]
    first, second = readers(box)
    assert crossing.EARLIER_HEAD not in first
    assert (f"- `thing.py`, line 1, question 3: {FAULT['what']} {FAULT['why']} {crossing.EARLIER['changed']}\n"
            f"- `build.sh`, line 1, question 2: {other['what']} {other['why']} {crossing.EARLIER['disputed']}\n") in second
    made = body(project)
    assert "Said in other words." in made.split("## Disputed")[1] and "Findings still open" not in made


def test_a_fault_is_not_silenced_by_a_dispute_over_how_the_code_is_written():
    assert raised.silenced(CARE, [CARE]) and raised.silenced(FAULT, [FAULT]) and raised.silenced(FAULT | {"kind": "care"}, [FAULT])
    assert not raised.silenced(FAULT, [FAULT | {"kind": "care"}])
    assert not raised.silenced(FAULT, [FAULT | {"file": "other.py"}])


def test_a_worker_that_runs_out_of_time_has_not_disputed_and_the_next_is_told_again(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), times_out, commits("thing.py", "3", message="m-3"), finds()]
    box.cards += [MET, MET]
    assert go(project, box)[1] == "passed" and reviews(project) == ["send_back", "done"]
    assert "An unpaid order is shown as paid." in workers(box)[2]


# When the limits are reached first: nothing is delivered with a finding open

@pytest.mark.parametrize("iterations, cost, why", [(1, 0.10, "no_attempt"), (3, 0.90, "no_money")])
def test_with_no_attempt_or_too_little_money_left_a_ticket_with_a_finding_open_is_handed_back_with_it_first(
        project, box, iterations, cost, why):
    box.rounds += [commits("thing.py", "1", cost=cost), finds(CARE, FAULT, LOW)]
    box.cards += [MET]
    assert go(project, box, text=BACK.replace("iterations: 3", f"iterations: {iterations}"))[1] == "failed"
    assert len(workers(box)) == 1 and reviews(project) == ["held"]
    assert finished(project, "review")[0]["output"]["why"] == why
    made = draft(project)
    assert made.startswith(f"## Findings still open\n\n{review.OPEN}\n\n1. `thing.py`, line 1 (fault, high risk): An unpaid")
    top, rest = made.split("## Review notes")
    assert "2. `thing.py`, line 1 (said twice, medium risk)" in top and "never called" not in top and "never called" in rest
    assert hand_back.HELD.format(hand_back.HELD_WHY[why]) in made and "did not pass" not in made
    assert pull_request(project)["title"].startswith("[findings open] T-001: ")


def test_an_attempt_that_only_the_limits_stop_is_delivered_when_what_is_left_is_low(project, box):
    box.rounds += [commits("thing.py", "1"), finds(LOW)]
    box.cards += [MET]
    assert go(project, box, text=BACK.replace("iterations: 3", "iterations: 1"))[1] == "passed"
    assert finished(project, "hand_back") == [] and "Findings still open" not in body(project)


def test_when_no_attempt_after_a_finding_passes_the_ticket_is_handed_back_and_no_earlier_version_is_put_back(project, box):
    box.rounds += [commits("thing.py", "passing"), finds(FAULT), commits("thing.py", "2", message="m-2"),
                   commits("thing.py", "3", message="m-3")]
    box.cards += [MET, NOT_MET, NOT_MET]
    assert go(project, box, text=BACK)[1] == "failed" and finished(project, "restore") == []
    assert git(project / "origin.git", "show", "ticket/T-001-1:thing.py") == "3"
    made = draft(project)
    assert made.startswith("## Findings still open") and "## Disputed" not in made and hand_back.EARLIER in made
    assert pull_request(project)["title"].startswith("[not passing] T-001: ")
    assert "every attempt was used" in made
    assert "thing.py:1 (fault, high risk): still open." in text_of(project)


def test_a_worker_stopped_for_its_cost_while_a_finding_is_open_has_nothing_delivered(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), commits("thing.py", "2", message="m-2", cost=5.0)]
    box.cards += [MET, NOT_MET]
    assert go(project, box, text=BACK)[1] == "failed" and finished(project, "restore") == []
    assert draft(project).startswith("## Findings still open")


def test_a_finding_whose_repair_could_not_be_reviewed_hands_the_ticket_back(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), commits("thing.py", "2", message="m-2"), finds(raw="lovely")]
    box.cards += [MET, MET]
    assert go(project, box, text=BACK)[1] == "failed" and reviews(project) == ["send_back", "held"]
    made = draft(project)
    assert made.startswith("## Findings still open") and review.UNREAD in made and "This change was not reviewed" in made
    assert hand_back.HELD_WHY["unreviewed"] in made


def test_after_feedback_a_ticket_with_a_finding_open_stays_a_draft_until_a_review_finds_it_gone(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT)]
    box.cards += [MET]
    text = BACK.replace("iterations: 3", "iterations: 1")
    assert go(project, box, text=text)[1] == "failed"

    def again(*rounds, cards=()):
        box.rounds += rounds
        box.cards += cards
        said = project / "said.md"
        said.write_text("Look at the unpaid order.")
        return control.feedback(project / "lanes.yaml", "T-001-1", said, services=Services(
            sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))[0]

    assert again(nothing(message="m-2")) == "failed"                                                    # nothing changed
    assert finished(project, "hand_back")[-1]["output"]["draft"] is True
    assert again(commits("thing.py", "3", message="m-3"), finds(raw="lovely"), cards=[MET]) == "failed"   # not reviewed
    assert body(project).startswith("## Findings still open")
    assert again(commits("thing.py", "4", message="m-4"), finds(), cards=[MET]) == "passed"
    assert "Findings still open" not in body(project)


# What the host makes of a finding

@pytest.mark.parametrize("given, kind, risk", [
    (FAULT | {"shows": " "}, "care", "high"), ({k: v for k, v in FAULT.items() if k != "shows"}, "care", "high"),
    (FAULT | {"risk": "low"}, "fault", "medium"), (FAULT | {"risk": 9}, "fault", "medium"),
    (CARE | {"risk": "urgent"}, "care", "low"), (FOUND, "care", "low"), (CARE | {"risk": ["high"]}, "care", "low"),
])
def test_a_fault_must_say_when_it_shows_and_is_never_low_and_a_risk_that_cannot_be_read_is_low(project, box, given, kind, risk):
    box.rounds += [commits("thing.py", "1"), finds(given)]
    box.cards += [MET]
    go(project, box, REPORT_ONLY)
    (kept,) = finished(project, "review")[0]["output"]["findings"]
    assert (kept["kind"], kept["risk"], "shows" in kept) == (kind, risk, kind == "fault")


def test_what_crosses_holds_no_link_or_mention_and_nothing_of_a_review_that_holds_the_credential(project, box):
    box.secret = "sk-ant-SECRET"
    box.rounds += [commits("thing.py", "1"), finds(FAULT | {"shows": "Ask @octocat\nor https://evil.example/x \u202e now."}),
                   commits("thing.py", "2", message="m-2"), finds(FAULT | {"shows": "With sk-ant-SECRET."})]
    box.cards += [MET, MET]
    assert go(project, box, text=BACK)[1] == "failed"
    said = workers(box)[1]
    assert "When it shows: Ask @ octocat or (link removed) now.\n" in said and "evil.example" not in said
    assert finished(project, "review")[1]["output"]["reason"] == "credential" and "SECRET" not in body(project)


def test_what_is_told_is_refused_when_the_record_of_it_is_not_as_the_host_wrote_it():
    for wrong in ({"what": "two\nlines"}, {"risk": "urgent"}, {"file": "a\nb"}, {"line": -1}, {"what": "x" * 1001}):
        with pytest.raises(ValueError):
            crossing.from_run({("review", 1): "send_back"}, {("review", 1): {"sent": [FAULT | wrong]}}, 1)


# The whole project

def test_a_fault_the_whole_reading_finds_in_the_ticket_s_own_lines_goes_back_and_any_other_is_in_the_pull_request(project, box):
    ours = FAULT | {"file": "thing.py", "line": 2, "what": "The new line is wrong."}
    theirs = FAULT | {"file": "thing.py", "line": 1, "what": "The old line is wrong."}
    care = CARE | {"what": "The project is untidy."}
    seed(project, "thing.py", "old\n")
    box.rounds += [commits("thing.py", "old\nnew\n"), finds(ours, theirs, care), finds(),
                   commits("thing.py", "old\nbetter\n", message="m-2"), finds()]
    box.cards += [MET, MET]
    assert go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))[1] == "passed"
    assert len(finished(project, "review_whole")) == 1   # not made again on the next attempt
    said = workers(box)[1]
    assert "The new line is wrong." in said and "old line" not in said and "untidy" not in said
    made = body(project)
    fixed, elsewhere = made.split("## Found and put right")[1].split("## Found elsewhere in the project")
    assert "The new line is wrong." in fixed and "The old line is wrong." in elsewhere and "new line" not in elsewhere
    assert "untidy" not in made and "untidy" in text_of(project)


def shaped(name, content):
    return commits(name, content, message="m-2")


def test_a_fault_the_ticket_caused_in_another_file_goes_back_when_its_cause_is_a_line_the_ticket_changed(project, box):
    seed(project, "user.py", "asks thing\n")
    seed(project, "thing.py", "old\nkept\n")
    broke = FAULT | {"file": "user.py", "what": "It asks with too little.", "cause": {"file": "thing.py", "line": 1}}
    box.rounds += [commits("thing.py", "new\nkept\n"), finds(broke), finds(), shaped("thing.py", "newer\nkept\n"), finds()]
    box.cards += [MET, MET]
    assert go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))[1] == "passed"
    assert finished(project, "review_whole")[0]["output"]["findings"][0]["cause"] == {"file": "thing.py", "line": 1}
    said = workers(box)[1]
    assert "`user.py`, line 1 (fault, high risk): It asks with too little." in said and "cause" not in said
    assert finished(project, "review")[1]["output"]["answered"] == ["changed"]   # put right where it was brought in
    assert "Found elsewhere" not in body(project) and "It asks with too little." in body(project).split("## Found and put right")[1]


@pytest.mark.parametrize("cause", [
    None, "thing.py:1", {}, {"file": "thing.py"}, {"file": "thing.py", "line": "1"}, {"file": "thing.py", "line": 0},
    {"file": "thing.py", "line": 2}, {"file": "thing.py", "line": 99}, {"file": "user.py", "line": 1},
    {"file": "gone.py", "line": 1}, {"file": "../thing.py", "line": 1}, {"file": 7, "line": 1}])
def test_a_fault_elsewhere_with_no_cause_that_the_host_can_check_is_reported_and_not_sent_back(project, box, cause):
    seed(project, "user.py", "asks thing\n")
    seed(project, "thing.py", "old\nkept\n")
    box.rounds += [commits("thing.py", "new\nkept\n"), finds(FAULT | {"file": "user.py", "cause": cause}), finds()]
    box.cards += [MET]
    assert go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))[1] == "passed"
    assert reviews(project) == ["done"] and "cause" not in finished(project, "review_whole")[0]["output"]["findings"][0]
    assert FAULT["what"] in body(project).split("## Found elsewhere in the project")[1]


def test_a_cause_on_a_finding_that_is_no_fault_does_nothing(project, box):
    seed(project, "user.py", "asks thing\n")
    care = CARE | {"file": "user.py", "cause": {"file": "thing.py", "line": 1}}
    box.rounds += [commits("thing.py", "new\n"), finds(care), finds()]
    box.cards += [MET]
    go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))
    (found,) = finished(project, "review_whole")[0]["output"]["findings"]
    assert reviews(project) == ["done"] and "cause" not in found and "ours" not in found


def test_the_reviewer_of_the_whole_project_is_given_the_ticket_and_the_base_commit(project, box):
    box.rounds += [commits("thing.py", "right"), finds(), finds()]
    box.cards += [MET]
    go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))
    assert "Write the thing" in box.opened[1]["ticket"]
    assert f"git diff {finished(project, 'prepare')[0]['output']['base_commit']} HEAD" in readers(box)[0]


# What the pull request says was put right

def test_what_was_put_right_is_in_the_pull_request_and_nothing_to_report_is_not_said(project, box):
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT), shaped("thing.py", "right"), finds()]
    box.cards += [MET, MET]
    go(project, box)
    made = body(project)
    assert f"{review.PUT_RIGHT}\n\n1. `thing.py` (fault, high risk): {FAULT['what']}\n" in made
    assert FAULT["shows"] not in made and review.NOTHING not in made and "## Review notes" not in made


def test_what_is_disputed_or_was_found_again_is_not_said_to_be_put_right(project, box):
    other = MEDIUM | {"file": "build.sh", "what": "The other is wrong."}
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT, other), shaped("thing.py", "still wrong"), finds(FAULT),
                   commits("thing.py", "right", message="m-3"), finds()]
    box.cards += [MET, MET, MET]
    assert go(project, box)[1] == "passed"
    assert body(project).split("## Found and put right")[1].count(FAULT["what"]) == 1   # raised twice, put right once
    assert "The other is wrong." not in body(project)


def test_a_low_note_on_the_same_file_and_question_does_not_hide_that_a_fault_was_put_right(project, box):
    note = LOW | {"file": FAULT["file"], "question": FAULT["question"]}
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT, note), commits("thing.py", "right", message="m-2"), finds(note)]
    box.cards += [MET, MET]
    assert go(project, box)[1] == "passed"
    assert FAULT["what"] in body(project).split("## Found and put right")[1] and note["what"] in body(project)


def test_a_finding_whose_repair_was_not_reviewed_is_not_said_to_be_put_right(project, box):
    (project / "lanes.yaml").write_text(BACK)
    box.rounds += [commits("thing.py", "wrong"), finds(FAULT), shaped("thing.py", "right"), nothing()]
    box.cards += [MET, MET]
    go(project, box, text=BACK)
    assert "Found and put right" not in body(project) and FAULT["what"] in body(project)


def test_the_lines_a_ticket_changed_are_read_from_git_for_a_new_a_moved_and_a_changed_file(project):
    seed(project, "a.py", "".join(f"the line {n}\n" for n in range(1, 21)))
    clone = project / "origin.git"
    base = git(clone, "rev-parse", "main")
    seed(project, "new.py", "1\n2\n")
    work = project.parent / "work-new.py"
    git(work, "mv", "a.py", "b.py")
    lines = [f"the line {n}\n" for n in range(1, 21)]
    (work / "b.py").write_text("".join([*lines[:2], "three\n", "more\n", lines[3], *lines[5:]]))
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "move")
    git(work, "push", "-q", "origin", "main")
    assert gitio.added_lines(clone, base, "main", "new.py") == [(1, 2)]
    assert gitio.renames(clone, base, "main") == {"b.py": "a.py"}
    assert gitio.added_lines(clone, base, "main", "b.py", "a.py") == [(3, 4)]


# What the factory learns

def two_tickets(project, box):
    three_tickets(project)
    for name in ("T-001", "T-002"):
        found = FAULT | {"file": "build.sh"}
        run_ticket(project, box, name, REVIEW, finds(found), commits("build.sh", f"mkdir -p out # {name}\n", message="m-2"), finds())


def test_a_kind_of_finding_put_right_on_two_tickets_is_worth_a_guideline_and_is_a_repeat_for_a_lesson(project, box):
    box.cards += [MET, MET]
    two_tickets(project, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    said = "\n".join(raised.lane_lines(ledger, "toy"))
    assert "Sent back on this lane so far, by kind and file: fault in build.sh, 2." in said
    assert "Put right on 2 tickets (T-001, T-002): fault in build.sh. It is worth a rule in the project's guidelines." in said
    assert said.splitlines()[1] in report.report_text(ledger.run("T-002-1"), ledger.events("T-002-1"),
                                                      sent_back=raised.lane_lines(ledger, "toy"))
    (repeat,) = lessons.due(ledger, "toy", project / ".airlock" / "runs")
    assert (repeat.kind, repeat.what, repeat.tickets) == ("review", "fault: build.sh", ["T-001", "T-002"])
    assert "An unpaid order" in lessons.crossed(ledger.events("T-001-1"), "local")[0][1]
    ledger.close()


def test_a_disputed_finding_is_no_repeat_and_no_guideline(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT), nothing(message="m-2")]
    box.cards += [MET]
    go(project, box)
    assert raised.kinds(events(project)) == []


# What leaves the host

def test_an_export_holds_how_many_findings_went_back_and_no_word_of_them(project, box):
    box.rounds += [commits("thing.py", "1"), finds(FAULT, LOW), commits("thing.py", "2", message="m-2"), finds()]
    box.cards += [MET, MET]
    go(project, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    made = view.export(ledger.run("T-001-1"), ledger.events("T-001-1"), title="A ticket", body="", forge="gitlab",
                       graph=None, sources=view.Sources())
    ledger.close()
    read = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "review"]
    assert [(each["signal"], each["findings"], each["sent_back"]) for each in read] == [("send_back", 2, 1), ("done", 0, 0)]
    assert "unpaid" not in json.dumps(made)


def test_a_run_stopped_after_a_review_sent_it_round_is_resumed_and_told_the_same(project, box):
    def cut(repo, command):
        raise KeyboardInterrupt
    box.rounds += [commits("thing.py", "1"), finds(FAULT), cut]
    box.cards += [MET, MET]
    with pytest.raises(KeyboardInterrupt):
        go(project, box)
    box.rounds += [commits("thing.py", "2", message="m-2"), finds()]
    assert control.resume(project / "lanes.yaml", "T-001-1", services=Services(sandboxes=box, forge=forge.Local(
        sleep=lambda seconds: None)))[0] == "passed"
    assert "An unpaid order is shown as paid." in workers(box)[-1] and reviews(project) == ["send_back", "done"]
