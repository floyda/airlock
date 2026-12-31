"""`airlock feedback`: a run that ended with a pull request is given the owner's answer and carries on."""
import json
from pathlib import Path

import pytest

from airlock_engine import control, forge
from airlock_engine.ledger import Ledger
from engine_helpers import LANES, TICKET, git, commits, idle, reviewed
from test_control import HALF, MET, box, events, finished, pull_requests, services  # noqa: F401

HANDING = LANES.replace(
    "    - choice: build\n      converged: [{stage: deliver}]\n      exhausted: [{fail: attempts_exhausted}]\n",
    "    - choice: build\n      converged: [{stage: deliver}]\n"
    "      exhausted: [{stage: hand_back}, {fail: attempts_exhausted}]\n"
    "      stuck:     [{stage: hand_back}, {fail: worker_stuck}]\n")
OWNER = "Treat a missing amount as zero; section 4 of the specification now says so.\n"
UNTESTABLE = {"AC-01": "met", "AC-02": "error"}


@pytest.fixture
def lanes_file(project):
    (project / "lanes.yaml").write_text(HANDING)
    return project / "lanes.yaml"


def said(project, text=OWNER, name="answer.md") -> Path:
    file = project.parent / name
    file.write_bytes(text if isinstance(text, bytes) else text.encode())
    return file


def handed_back(project, box) -> None:
    """T-001-1 ends stuck after one commit that is not met: a draft pull request is open."""
    box.rounds += [commits("thing.py"), idle(text="I cannot find the fault."), idle(text="Still nothing.")]
    box.cards.append(HALF)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("failed", "worker_stuck")


def passed(project, box) -> None:
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1] == "passed"


def prompts(box) -> list[str]:
    return [" ".join(command) for command in box.commands]


def give(project, box, text=OWNER, **kwargs):
    return control.feedback(project / "lanes.yaml", "T-001-1", said(project, text), services=services(box), **kwargs)


# The rounds.

def test_a_handed_back_run_given_feedback_that_passes_makes_its_draft_ready_with_a_new_title_and_body(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)
    box.rounds.append(commits("fixed.py"))
    box.cards.append(MET)
    assert give(project, box) == ("passed", "")
    assert [each[:2] for each in finished(project)][-5:] == [("implement", 4), ("collect", 4), ("validate", 4),
                                                             ("filter", 4), ("deliver", 0)]
    (made,) = pull_requests(project)
    assert made["draft"] is False and made["title"] == "T-001: Write the thing"
    assert "## Feedback from the owner\n\n### Round 2\n\n" + OWNER.rstrip() in made["body"]
    assert "Why this needs a person" not in made["body"] and "| AC-02 | met |" in made["body"]
    assert "Iterations: 4." in made["body"]
    assert OWNER.rstrip() in prompts(box)[-1] and "## Feedback from the ticket's owner" in prompts(box)[-1]
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == \
        git(project / ".airlock" / "runs" / "T-001-1" / "clone.git", "rev-parse", "ticket/T-001-1")


def test_a_run_handed_back_again_gives_one_trend_for_each_round(lanes_file, box):
    project = lanes_file.parent
    box.rounds += [commits("a.py"), commits("b.py"), commits("c.py")]
    box.cards += [HALF, HALF, HALF]
    assert control.start(lanes_file, "toy", services=services(box))[1:] == ("failed", "attempts_exhausted")
    box.rounds += [commits("d.py"), commits("e.py"), commits("f.py")]
    box.cards += [HALF, HALF, HALF]
    assert give(project, box) == ("failed", "attempts_exhausted")
    (made,) = pull_requests(project)
    assert made["draft"] is True and made["title"] == "[not passing] T-001: Write the thing"
    lines = made["body"].splitlines()
    assert "Checks failing after each tested attempt in round 1: 2, 2, 2." in lines
    assert "Checks failing after each tested attempt in round 2: 2, 2, 2." in lines
    assert "### Round 2" in lines and "Iterations: 6." in made["body"]


def test_a_passed_run_given_feedback_passes_again_in_the_same_pull_request(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    assert give(project, box) == ("passed", "")
    (made,) = pull_requests(project)
    assert made["draft"] is False and made["title"] == "T-001: Write the thing" and "### Round 2" in made["body"]


def test_a_passed_run_whose_round_ends_stuck_on_a_commit_that_fails_turns_its_pull_request_into_a_draft(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    box.rounds += [commits("worse.py"), idle(text="Nothing to change."), idle(text="Still nothing.")]
    box.cards.append(HALF)
    assert give(project, box) == ("failed", "worker_stuck")
    (made,) = pull_requests(project)
    assert made["draft"] is True and made["title"] == "[not passing] T-001: Write the thing"
    assert "the worker made no new commit twice running" in made["body"] and "### Round 2" in made["body"]


def test_a_passed_run_whose_worker_changes_nothing_after_feedback_keeps_its_pull_request_ready(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    box.rounds += [idle(text="Nothing to change."), idle(text="Still nothing.")]
    assert give(project, box) == ("failed", "worker_stuck")
    (made,) = pull_requests(project)
    assert made["draft"] is False and made["title"] == "T-001: Write the thing"
    body = made["body"]
    assert "| AC-01 | met |" in body and "| AC-02 | met |" in body and "### Round 2" in body
    assert "The worker made no change in answer to the feedback: the branch is still at the commit that passed." in body
    assert "Why this needs a person" not in body and "[not passing]" not in body


def test_every_prompt_of_the_round_carries_every_round_s_feedback_and_nothing_of_a_scorecard(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)
    box.rounds += [commits("one.py"), commits("two.py")]
    box.cards += [HALF, MET]
    assert give(project, box) == ("passed", "")
    box.rounds.append(commits("three.py"))
    box.cards.append(MET)
    assert give(project, box, "Now also print the total.\n") == ("passed", "")
    round_two, round_three = prompts(box)[3:5], prompts(box)[5:]
    for prompt in round_two:
        assert OWNER.rstrip() in prompt and "Now also print" not in prompt
    (last,) = round_three
    assert last.index("### Round 2") < last.index(OWNER.rstrip()) < last.index("### Round 3") < last.index("Now also")
    for prompt in round_two + round_three:
        assert "SCN-" not in prompt and "11.70" not in prompt and "specification may have changed" in prompt
    (made,) = pull_requests(project)
    assert made["body"].index("### Round 2") < made["body"].index("### Round 3")
    assert "SCN-" not in made["body"] and "11.70" not in made["body"]


def test_the_count_of_no_commits_running_starts_again_at_each_round(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)                         # iterations 2 and 3 made no commit
    box.rounds += [idle(), commits("fixed.py")]       # iteration 4 makes none: one, not two running
    box.cards.append(MET)
    assert give(project, box) == ("passed", "")
    assert ("collect", 4, "no_commit") in finished(project) and ("filter", 5, "passed") in finished(project)


def test_a_round_interrupted_is_resumed_and_still_carries_the_feedback(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)
    box.rounds.append(commits("fixed.py"))
    box.cards += [RuntimeError("killed"), MET]
    with pytest.raises(RuntimeError):
        give(project, box)
    assert control.resume(lanes_file, "T-001-1", services=services(box)) == ("passed", "")
    assert ("filter", 4, "passed") in finished(project) and len(box.commands) == 4
    assert pull_requests(project)[0]["draft"] is False and "### Round 2" in pull_requests(project)[0]["body"]


def test_the_feedback_is_kept_in_the_run_s_folder_and_its_hash_in_the_ledger(lanes_file, box):
    import hashlib
    project = lanes_file.parent
    passed(project, box)
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    give(project, box)
    (given,) = [e.body for e in events(project) if e.kind == "feedback"]
    kept = project / ".airlock" / "runs" / "T-001-1" / given["file"]
    assert kept.read_text() == OWNER and given["round"] == 2 and given["from_iteration"] == 2
    assert given["hash"] == "sha256:" + hashlib.sha256(OWNER.encode()).hexdigest()


def test_feedback_whose_kept_text_was_changed_is_not_resumed(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)
    box.rounds.append(commits("fixed.py"))
    box.cards.append(RuntimeError("killed"))
    with pytest.raises(RuntimeError):
        give(project, box)
    (project / ".airlock" / "runs" / "T-001-1" / "feedback-2.md").write_text("something else\n")
    with pytest.raises(control.CannotStart, match="feedback for round 2"):
        control.resume(lanes_file, "T-001-1", services=services(box))


def test_the_cost_limit_counts_across_the_rounds(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py", cost=1.50))
    box.cards.append(MET)
    control.start(lanes_file, "toy", services=services(box))
    box.rounds += [commits("more.py", cost=1.50), commits("again.py", cost=1.50)]   # the session's running totals
    box.cards += [HALF, MET]
    assert give(project, box) == ("failed", "budget_spent: ticket_usd")
    assert len(box.commands) == 2


# The refusals: each says why and changes nothing.

def unchanged(project, before: int) -> None:
    assert len(events(project)) == before
    assert not list((project / ".airlock" / "runs" / "T-001-1").glob("feedback-*"))


def refused(project, box, match, text=OWNER, **kwargs):
    before = len(events(project))
    with pytest.raises(control.CannotStart) as caught:
        give(project, box, text, **kwargs)
    assert any(match in problem for problem in caught.value.problems), caught.value.problems
    unchanged(project, before)


@pytest.mark.parametrize("text, match", [
    (b"", "it is empty"), (b"\xff\xfe", "not UTF-8"), (b"x" * 16_001, "over 16,000 bytes"),
    (b"a\rb\n", "control character"),
])
def test_feedback_that_is_not_plain_text_is_refused(lanes_file, box, text, match):
    passed(lanes_file.parent, box)
    refused(lanes_file.parent, box, match, text)


def test_a_feedback_file_that_cannot_be_read_is_refused(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    before = len(events(project))
    with pytest.raises(control.CannotStart, match="cannot be read"):
        control.feedback(lanes_file, "T-001-1", project / "missing.md", services=services(box))
    unchanged(project, before)


def test_a_run_still_going_is_refused(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    with control.locked(project / ".airlock" / "runs" / "T-001-1"):
        refused(project, box, "is still going")


def test_a_stopped_run_and_an_interrupted_one_are_to_be_resumed_first(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py"))
    box.cards.append(UNTESTABLE)
    assert control.start(lanes_file, "toy", services=services(box))[1] == "stopped"
    refused(project, box, "resume it first")


def test_an_interrupted_run_is_to_be_resumed_first(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py"))
    box.cards.append(RuntimeError("killed"))
    with pytest.raises(RuntimeError):
        control.start(lanes_file, "toy", services=services(box))
    refused(project, box, "resume it first")


def test_a_run_that_ended_with_no_pull_request_is_refused(project, box):
    box.rounds += [commits("a.py"), commits("b.py"), commits("c.py")]
    box.cards += [HALF, HALF, HALF]
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("failed", "attempts_exhausted")
    refused(project, box, "no pull request to carry on")


def test_a_run_handed_back_with_nothing_to_hand_is_refused(lanes_file, box):
    project = lanes_file.parent
    box.rounds += [idle(), idle()]
    assert control.start(lanes_file, "toy", services=services(box))[1:] == ("failed", "worker_stuck")
    assert pull_requests(project) == []
    refused(project, box, "no pull request to carry on")


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_run_whose_pull_request_is_merged_or_closed_is_refused(lanes_file, box, state):
    project = lanes_file.parent
    passed(project, box)
    reviewed(project / "origin.git", "ticket/T-001-1", state)
    refused(project, box, f"is {state}")


class Unasked(forge.Local):
    def pr_state(self, name, branch):
        raise forge.Unreachable("no route")


def test_a_run_whose_pull_request_cannot_be_asked_about_is_refused(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    before = len(events(project))
    with pytest.raises(control.CannotStart, match="could not be asked"):
        control.feedback(lanes_file, "T-001-1", said(project), services=services(box, Unasked(sleep=lambda s: None)))
    unchanged(project, before)


def test_a_branch_with_commits_airlock_did_not_make_is_refused(lanes_file, box, tmp_path):
    project = lanes_file.parent
    passed(project, box)
    origin = project / "origin.git"
    tip = git(origin, "rev-parse", "ticket/T-001-1")
    other = git(origin, "-c", "user.name=p", "-c", "user.email=p@example.invalid", "commit-tree", f"{tip}^{{tree}}",
                "-p", tip, "-m", "a person's commit")
    git(origin, "update-ref", "refs/heads/ticket/T-001-1", other)
    refused(project, box, "the branch has commits airlock did not make")


def test_a_run_whose_cost_limit_is_spent_is_refused(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py", cost=2.50))
    box.cards.append(MET)
    control.start(lanes_file, "toy", services=services(box))
    refused(project, box, "cost limit")


def test_a_run_that_does_not_exist_is_refused(lanes_file, box):
    with pytest.raises(control.CannotStart, match="there is no run T-404-1"):
        control.feedback(lanes_file, "T-404-1", said(lanes_file.parent), services=services(box))


# The waiting rule.

def test_a_handed_back_run_with_its_pull_request_open_holds_the_lane(lanes_file, box):
    project = lanes_file.parent
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002"))
    handed_back(project, box)
    with pytest.raises(control.CannotStart) as caught:
        control.start(lanes_file, "toy", services=services(box))
    assert caught.value.problems == ["T-001 was handed back as T-001-1 and its pull request is still open; "
                                     "give it feedback, or merge or close it, then run T-002"]
    reviewed(project / "origin.git", "ticket/T-001-1", "closed")
    box.rounds.append(commits("other.py"))
    box.cards.append(MET)
    assert control.start(lanes_file, "toy", services=services(box))[:2] == ("T-002-1", "passed")


def test_feedback_is_not_held_by_its_own_run(lanes_file, box):
    project = lanes_file.parent
    handed_back(project, box)
    box.rounds.append(commits("fixed.py"))
    box.cards.append(MET)
    assert give(project, box) == ("passed", "")


# Fix pass.

def raised(project, ticket_usd: str) -> None:
    lanes_file = project / "lanes.yaml"
    lanes_file.write_text(lanes_file.read_text().replace("ticket_usd: 2.00", f"ticket_usd: {ticket_usd}"))


def test_a_round_that_fails_on_its_cost_limit_is_handed_back_and_can_be_given_feedback_again(lanes_file, box):
    project = lanes_file.parent
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002"))
    box.rounds.append(commits("thing.py", cost=1.50))
    box.cards.append(MET)
    control.start(lanes_file, "toy", services=services(box))
    box.rounds += [commits("more.py", cost=1.50)]
    box.cards += [HALF]
    assert give(project, box) == ("failed", "budget_spent: ticket_usd")
    (made,) = pull_requests(project)
    assert made["draft"] is True and made["title"] == "[not passing] T-001: Write the thing"
    assert "This run did not pass: the ticket's cost limit was reached." in made["body"]
    assert "| AC-02 | not met" in made["body"] and "### Round 2" in made["body"]
    with pytest.raises(control.CannotStart, match="was handed back as T-001-1"):
        control.start(lanes_file, "toy", services=services(box))
    before = len(events(project))
    with pytest.raises(control.CannotStart, match="raise ticket_usd in the lane file"):
        give(project, box, "Try once more.\n")
    assert len(events(project)) == before
    assert not (project / ".airlock" / "runs" / "T-001-1" / "feedback-3.md").exists()
    raised(project, "9.00")
    box.rounds.append(commits("fixed.py"))
    box.cards.append(MET)
    assert give(project, box, "Try once more.\n") == ("passed", "")
    assert pull_requests(project)[0]["draft"] is False


def test_a_first_round_that_fails_on_its_cost_limit_with_a_commit_is_handed_back(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py", cost=2.50))
    box.cards.append(HALF)
    assert control.start(lanes_file, "toy", services=services(box))[1:] == ("failed", "budget_spent: ticket_usd")
    (made,) = pull_requests(project)
    assert made["draft"] is True and "the ticket's cost limit was reached" in made["body"]
    why = made["body"].split("## Why this needs a person")[1]
    assert "budget_spent" not in made["body"] and "`airlock resume T-001-1 --usd N`" in why
    assert "more than the $2.50 it has spent, and at most $3.00" in why


class Down(forge.Local):
    def pull_request(self, *args, **kwargs):
        raise forge.Fault("forge_unreachable", "the pull request: no route")


def test_a_hand_back_after_a_cost_stop_that_cannot_reach_the_forge_leaves_the_run_failed_as_it_was(lanes_file, box):
    project = lanes_file.parent
    box.rounds.append(commits("thing.py", cost=2.50))
    box.cards.append(HALF)
    assert control.start(lanes_file, "toy", services=services(box, Down(sleep=lambda s: None)))[1:] == \
        ("failed", "budget_spent: ticket_usd")
    assert pull_requests(project) == []
    assert ("hand_back", 0, "stop") in [(e.body["stage"], e.body["iteration"], e.body["response"])
                                        for e in events(project) if e.kind == "fault"]


def test_a_lane_whose_graph_has_no_hand_back_is_not_handed_back_on_a_cost_stop(project, box):
    box.rounds.append(commits("thing.py", cost=2.50))
    box.cards.append(HALF)
    assert control.start(project / "lanes.yaml", "toy", services=services(box))[1:] == ("failed", "budget_spent: ticket_usd")
    assert pull_requests(project) == [] and "hand_back" not in [each[0] for each in finished(project)]


def test_an_interruption_between_the_feedback_and_the_round_s_start_is_carried_on_by_resume(lanes_file, box, monkeypatch):
    project = lanes_file.parent
    handed_back(project, box)
    real = control._clean_up

    def cut(ctx):   # the sweep of the run's sandboxes, before the round's run_started
        monkeypatch.setattr(control, "_clean_up", real)
        raise KeyboardInterrupt

    monkeypatch.setattr(control, "_clean_up", cut)
    with pytest.raises(KeyboardInterrupt):
        give(project, box)
    assert events(project)[-1].kind == "feedback"
    from airlock_engine.summary import summarise
    assert summarise(events(project)).result is None
    box.rounds.append(commits("fixed.py"))
    box.cards.append(MET)
    assert control.resume(lanes_file, "T-001-1", services=services(box)) == ("passed", "")
    assert OWNER.rstrip() in prompts(box)[-1] and pull_requests(project)[0]["draft"] is False


def test_a_feedback_event_alone_reopens_the_run():
    from airlock_engine.ledger import Event
    from airlock_engine.summary import summarise
    log = [Event(1, "2026-12-08T10:00:00+00:00", "graph_result", {"result": "passed", "reason": ""}),
           Event(2, "2026-12-08T10:00:01+00:00", "run_closed", {}),
           Event(3, "2026-12-08T11:00:00+00:00", "feedback", {"round": 2})]
    ended = summarise(log)
    assert (ended.result, ended.closed, ended.round) == (None, False, 2)


@pytest.mark.parametrize("how", ["stopped", "interrupted"])
def test_a_run_in_a_later_round_that_is_stopped_or_interrupted_still_holds_its_lane(lanes_file, box, how):
    project = lanes_file.parent
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002"))
    passed(project, box)
    box.rounds.append(commits("more.py"))
    if how == "stopped":
        box.cards.append(UNTESTABLE)
        assert give(project, box)[0] == "stopped"
    else:
        box.cards.append(RuntimeError("killed"))
        with pytest.raises(RuntimeError):
            give(project, box)
    with pytest.raises(control.CannotStart) as caught:
        control.start(lanes_file, "toy", services=services(box))
    assert caught.value.problems == ["T-001 is in round 2 as T-001-1 and its pull request is still open; "
                                     "let the round end, then merge or close it, then run T-002"]


def test_a_pull_request_closed_during_a_round_is_replaced_by_a_new_one_at_its_end(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    made = commits("more.py")

    def close_then_commit(repo, command):
        reviewed(project / "origin.git", "ticket/T-001-1", "closed")
        return made(repo, command)

    box.rounds.append(close_then_commit)
    box.cards.append(MET)
    assert give(project, box) == ("passed", "")
    first, second = pull_requests(project)
    assert first["state"] == "closed" and second.get("state", "open") == "open" and "### Round 2" in second["body"]


def test_feedback_with_windows_line_endings_is_kept_with_newlines_and_hashed_so(lanes_file, box):
    import hashlib
    project = lanes_file.parent
    passed(project, box)
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    assert give(project, box, "Caf\u00e9 first.\r\nThen the rest.\r\n".encode()) == ("passed", "")
    (given,) = [e.body for e in events(project) if e.kind == "feedback"]
    kept = (project / ".airlock" / "runs" / "T-001-1" / given["file"]).read_bytes()
    assert kept == "Caf\u00e9 first.\nThen the rest.\n".encode()
    assert given["hash"] == "sha256:" + hashlib.sha256(kept).hexdigest()


def test_a_feedback_file_that_is_not_a_regular_file_is_refused_without_waiting(lanes_file, box, tmp_path):
    import os
    project = lanes_file.parent
    passed(project, box)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    for path in (fifo, tmp_path):
        with pytest.raises(control.CannotStart, match="not a regular file"):
            control.feedback(lanes_file, "T-001-1", path, services=services(box))


@pytest.mark.parametrize("where, why", [
    (".airlock/runs/T-001-1/stage-9", "airlock's own run records"),
    ("holdouts", "hidden tests"),
    ("tickets", "tickets folder"),
])
def test_a_feedback_file_kept_where_airlock_or_the_hidden_tests_are_is_refused(lanes_file, box, where, why):
    project = lanes_file.parent
    passed(project, box)
    (project / where).mkdir(parents=True, exist_ok=True)
    file = project / where / "notes.txt"   # not a ticket: the tickets folder must still load
    file.write_text("Some words.\n")
    before = len(events(project))
    with pytest.raises(control.CannotStart, match=why):
        control.feedback(lanes_file, "T-001-1", file, services=services(box))
    unchanged(project, before)


class Piped(forge.Local):
    """The local forge, with a pipeline as a GitLab lane's would answer, and what it was asked."""

    def __init__(self):
        super().__init__(sleep=lambda seconds: None)
        self.asked: list[tuple] = []

    def pipeline_for(self, name, branch, commit):
        self.asked.append(commit)
        return {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}

    def pipeline_address(self, name, url):
        return forge.GitLab().pipeline_address("g/p", url)


def test_feedback_that_turns_a_draft_into_a_pass_asks_for_one_pipeline_and_a_draft_asks_for_none(lanes_file, box):
    project, lab = lanes_file.parent, Piped()
    box.rounds += [commits("thing.py"), idle(text="I cannot find the fault."), idle(text="Still nothing.")]
    box.cards.append(HALF)
    assert control.start(lanes_file, "toy", services=services(box, lab))[1:] == ("failed", "worker_stuck")
    assert lab.asked == []
    box.rounds.append(commits("fixed.py"))
    box.cards.append(MET)
    assert control.feedback(lanes_file, "T-001-1", said(project), services=services(box, lab)) == ("passed", "")
    (made,) = pull_requests(project)
    assert lab.asked == [git(project / "origin.git", "rev-parse", "ticket/T-001-1")]
    assert made["draft"] is False and "Pipeline: https://gitlab.com/g/p/-/pipelines/5" in made["body"]


def test_a_passed_run_whose_worker_changes_nothing_after_feedback_keeps_its_pipeline_and_asks_for_no_second(
        lanes_file, box):
    project, lab = lanes_file.parent, Piped()
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(lanes_file, "toy", services=services(box, lab))[1] == "passed"
    box.rounds += [idle(text="Nothing to change."), idle(text="Still nothing.")]
    assert control.feedback(lanes_file, "T-001-1", said(project), services=services(box, lab)) == \
        ("failed", "worker_stuck")
    (made,) = pull_requests(project)
    assert len(lab.asked) == 1 and made["draft"] is False
    assert "Pipeline: https://gitlab.com/g/p/-/pipelines/5" in made["body"]


def test_a_passed_run_that_passes_again_on_a_new_commit_asks_for_a_pipeline_for_that_commit(lanes_file, box):
    project, lab = lanes_file.parent, Piped()
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert control.start(lanes_file, "toy", services=services(box, lab))[1] == "passed"
    box.rounds.append(commits("more.py"))
    box.cards.append(MET)
    assert control.feedback(lanes_file, "T-001-1", said(project), services=services(box, lab)) == ("passed", "")
    assert len(set(lab.asked)) == 2 and lab.asked[-1] == git(project / "origin.git", "rev-parse", "ticket/T-001-1")


def test_a_handed_back_pull_request_that_stays_ready_is_recorded_as_not_a_draft(lanes_file, box):
    project = lanes_file.parent
    passed(project, box)
    box.rounds += [idle(text="Nothing to change."), idle(text="Still nothing.")]
    give(project, box)
    (handed,) = [e.body["output"] for e in events(project) if e.kind == "stage_finished" and e.body["stage"] == "hand_back"]
    assert handed["draft"] is False and pull_requests(project)[0]["draft"] is False
