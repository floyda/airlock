"""A limit never costs a ticket its work: what the stopped worker had done is taken out, tested, handed back, and carried
on (airlock-lab design note 2026-12-31-airlock-keep-work-over-budget-design.md, parts 1, 2, 3 and 5)."""
import json
import threading
import time

import pytest

from airlock_engine import control, crossing, forge, unfinished, watch
from airlock_engine.ledger import Ledger
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import Ran
from engine_helpers import FakeSandboxes, FakeSession, commits, finds, git, hangs, idle, says
from test_control import HALF, MET, pull_requests, services
from test_feedback import HANDING
from test_quality_review import text_of
from test_side_by_side import spending

OVER = "over_budget: ticket_usd"
BRANCH = "ticket/T-001-1"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def lane(project):
    (project / "lanes.yaml").write_text(HANDING.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00,"))
    return project / "lanes.yaml"


def ticket_lane(lane, **more):
    """The lane with more settings of its own, each a line of YAML."""
    text = lane.read_text()
    lane.write_text(text.replace("    graph:      default\n", "".join(f"    {key}: {value}\n" for key, value in more.items())
                                 + "    graph:      default\n", 1))


def overspends(*acts, usd=2.10, **files):
    """A worker that does these rounds' work, leaves files uncommitted, and then passes its limit. `name__txt` is name.txt."""
    def act(repo, command):
        for each in acts:
            each(repo, command)
        for name, text in files.items():
            (repo / name.replace("__", ".")).write_text(text)
        return [says()[0], spending(usd)] + says()[1:], Ran(0, b"", b"")
    return act


def limited(status_line, *acts, **files):
    """A worker that does its work and is then refused by a limit that is not the engine's."""
    def act(repo, command):
        for each in acts:
            each(repo, command)
        for name, text in files.items():
            (repo / name.replace("__", ".")).write_text(text)
        end = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "session_id": "s-1",
               "num_turns": 1, "total_cost_usd": 0.10, "result": status_line, "usage": {"output_tokens": 1}}
        return says()[:2] + [json.dumps(end).encode() + b"\n"], Ran(1, b"", b"")
    return act


def start(lane, box):
    return control.start(lane, "toy", services=services(box))


def resume(lane, box, usd=None):
    return control.resume(lane, "T-001-1", services=services(box), usd=usd)


def bodies(lane, kind):
    ledger = Ledger(lane.parent / ".airlock" / "ledger.db")
    try:
        return [each.body for each in ledger.events("T-001-1") if each.kind == kind]
    finally:
        ledger.close()


def stages(lane):
    return [(each["stage"], each["iteration"], each["signal"]) for each in bodies(lane, "stage_finished")]


def log(lane, branch=BRANCH):
    """The branch's commits beyond the base on the forge, oldest first: each one's subject and the files it changed."""
    origin = lane.parent / "origin.git"
    ids = git(origin, "rev-list", "--reverse", f"main..{branch}").split()
    return [(git(origin, "log", "-1", "--format=%s", each),
             sorted(git(origin, "show", "--name-only", "--format=", each).split())) for each in ids]


# Taking it out, testing it, handing it back.

def test_the_commits_and_the_uncommitted_files_of_a_worker_stopped_at_the_limit_are_on_a_draft(lane, box):
    box.rounds += [overspends(commits("a.txt"), commits(".gitignore", "*.log\n"), a__txt="changed", b__txt="new",
                              build__log="noise")]
    box.cards += [HALF]
    assert start(lane, box) == ("T-001-1", "failed", OVER)
    assert log(lane) == [("add a.txt", ["a.txt"]), ("add .gitignore", [".gitignore"]), ("Unfinished work", ["a.txt", "b.txt"])]
    (made,) = pull_requests(lane.parent)
    assert made["draft"] is True and made["title"] == "[not finished] T-001: Write the thing"
    tip = git(lane.parent / "origin.git", "rev-parse", BRANCH)
    body = made["body"]
    assert "| AC-01 | met |" in body and "| AC-02 | not met" in body
    assert "This run did not pass: a worker was stopped for spending past its limit." in body
    assert f'is the last commit, `{tip[:12]}`, "Unfinished work"' in body
    assert "`airlock resume T-001-1 --usd N`" in body and "at most $6.00" in body


def test_the_unfinished_attempt_is_tested_with_no_model_and_never_delivered_though_it_meets_everything(lane, box):
    ticket_lane(lane, quality="{review: {model: test-model, usd: 0.50}}")
    box.rounds += [overspends(b__txt="new")]
    box.cards += [MET]
    assert start(lane, box)[1:] == ("failed", OVER)
    assert [each[0] for each in stages(lane)] == ["intake", "prepare", "implement", "collect", "validate", "filter", "hand_back"]
    assert len(box.commands) == 1 and len(box.validated) == 1
    assert pull_requests(lane.parent)[0]["draft"] is True


def test_a_worker_that_left_nothing_uncommitted_has_no_unfinished_commit_and_its_commits_are_kept(lane, box):
    box.rounds += [overspends(commits("a.txt"))]
    box.cards += [HALF]
    start(lane, box)
    assert log(lane) == [("add a.txt", ["a.txt"])]
    (kept,) = bodies(lane, "work_kept")
    assert kept["unfinished"] is None and kept["lost"] is False
    body = pull_requests(lane.parent)[0]["body"]
    assert "is not finished" in body and "Unfinished work" not in body


def test_a_worker_that_had_done_nothing_leaves_nothing_and_says_so(lane, box):
    box.rounds += [overspends()]
    assert start(lane, box)[1:] == ("failed", OVER)
    assert pull_requests(lane.parent) == [] and not box.validated
    assert unfinished.line(bodies(lane, "work_kept")[0]) == "the stopped worker had changed nothing"


def test_the_worker_is_ended_before_anything_is_taken_out_and_the_sandbox_goes_after(lane, box, monkeypatch):
    seen = []
    for name in ("pull_commits", "commit_rest"):
        real = getattr(FakeSession, name)

        def watched(self, *args, _real=real, _name=name, **kwargs):
            seen.append((_name, self.name in self.box.ended, self.name in self.box.alive))
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(FakeSession, name, watched)
    box.rounds += [overspends(commits("a.txt"), b__txt="new")]
    box.cards += [HALF]
    start(lane, box)
    assert seen == [("pull_commits", True, True), ("commit_rest", True, True), ("pull_commits", True, True)]
    assert box.killed == ["airlock-worker-0"] and not box.alive


def test_the_steps_that_stop_a_worker_take_under_two_minutes_together():
    from airlock_engine.stages import implement
    # The end of the command (10 s), the taking out, then the gateway asked three times: list, delete, list.
    assert 10 + unfinished.TAKE_S + 3 * implement.KILL_DELETE_S <= 120


@pytest.mark.parametrize("step", ["pull_commits", "commit_rest"])
def test_a_taking_out_that_hangs_does_not_hold_the_deletion_up(lane, box, monkeypatch, step):
    over = threading.Event()
    monkeypatch.setattr(unfinished, "TAKE_S", 1.0)
    monkeypatch.setattr(FakeSession, step, lambda self, *args, **kwargs: over.wait(30))
    box.rounds += [overspends(commits("a.txt"), b__txt="new")]
    box.cards += [HALF]
    began = time.monotonic()
    try:
        _, result, reason = start(lane, box)
    finally:
        over.set()
    assert time.monotonic() - began < 15 and box.killed == ["airlock-worker-0"]
    assert (result, reason) == ("failed", f"{OVER}; the unfinished work could not be taken out")
    # What was already safe on the host is kept: its own commits come out first.
    assert log(lane) == [("add a.txt", ["a.txt"])] if step == "commit_rest" else pull_requests(lane.parent) == []


def test_a_sandbox_that_does_not_answer_is_deleted_at_once_and_the_owner_is_told_that_the_work_was_lost(lane, box,
                                                                                                    monkeypatch):
    def gone(self, *args, **kwargs):
        raise SandboxError("no answer")
    monkeypatch.setattr(FakeSession, "pull_commits", gone)
    box.rounds += [overspends(commits("a.txt"))]
    assert start(lane, box)[1:] == ("failed", f"{OVER}; the unfinished work could not be taken out")
    assert box.killed == ["airlock-worker-0"] and pull_requests(lane.parent) == []
    assert "The unfinished work could not be taken out." in text_of(lane.parent, "T-001-1")


@pytest.mark.parametrize("name, text, setting, why", [
    ("b__txt", "a forbiddenword here", {"footprint": None}, "words"),
    ("guard__cfg", "x", {"protected": "[guard.cfg]"}, "protected"),
    (".github/workflows/x.yml", "on: push", {}, "workflows")])
def test_an_unfinished_commit_that_is_refused_is_left_out_and_the_worker_s_own_are_kept(lane, box, name, text, setting, why):
    if why == "words":
        lane.write_text(lane.read_text().replace(
            "    graph:      default\n", "    footprint:  {branch: \"work/{ticket}-{counter}\", body: plain, words: [forbiddenword]}\n"
            "    graph:      default\n", 1))
    else:
        ticket_lane(lane, **setting)

    def rest(repo, command):
        path = repo / name.replace("__", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    box.rounds += [overspends(commits("a.txt"), rest)]
    box.cards += [HALF]
    assert start(lane, box)[1] == "failed"
    (kept,) = bodies(lane, "work_kept")
    assert (kept["left_out"], kept["unfinished"]) == (why, None) and kept["commit"]
    made = pull_requests(lane.parent)[0]
    assert log(lane, made["branch"]) == [("add a.txt", ["a.txt"])]
    if why == "words":   # a plain body names none of the lane's rules, and neither the tool nor a worker
        assert made["title"].startswith("Draft: ") and "is not finished" in made["body"]
        assert not [each for each in ("airlock", "worker", "lane", "forbiddenword") if each in made["body"]]
    else:
        assert unfinished.LEFT_OUT[why] in made["body"]


def test_unfinished_work_that_holds_the_credential_goes_no_further(lane, box, monkeypatch):
    def scan(self, clone, before, after):
        return "the credential is in it" if "tok-1" in git(clone, "log", "-p", f"{before}..{after}") else None
    monkeypatch.setattr(FakeSession, "scan", scan)
    box.rounds += [overspends(commits("a.txt"), b__txt="tok-1")]
    box.cards += [HALF]
    start(lane, box)
    assert log(lane) == [("add a.txt", ["a.txt"])]
    assert bodies(lane, "work_kept")[0]["left_out"] == "credential"
    folder = lane.parent / ".airlock" / "runs" / "T-001-1"
    assert not list(folder.rglob("all.bundle")) and "tok-1" not in pull_requests(lane.parent)[0]["body"]


def test_an_unfinished_attempt_that_does_not_build_is_handed_back_and_says_so(lane, box):
    from airlock_sandbox.launcher import BuildFailed
    box.rounds += [overspends(b__txt="new")]
    box.cards += [BuildFailed("it did not build")]
    assert start(lane, box)[1:] == ("failed", OVER)
    assert stages(lane)[-1] == ("hand_back", 0, "handed_back") and pull_requests(lane.parent)[0]["draft"] is True


def test_a_hidden_test_fault_while_the_unfinished_work_is_tested_leaves_the_run_failed_on_its_limit(lane, box):
    box.rounds += [overspends(b__txt="new")]
    box.cards += [2]
    assert start(lane, box)[1:] == ("failed", OVER)
    assert "It was not tested." in pull_requests(lane.parent)[0]["body"]


def test_an_earlier_attempt_that_passed_is_still_delivered_and_the_unfinished_work_is_in_the_run_s_folder(lane, box):
    ticket_lane(lane, quality="{size: {file_lines: 3, files: [\"*.txt\"]}}")
    box.rounds += [commits("long.txt", "1\n2\n3\n4\n"), overspends(commits("other.txt"), b__txt="new")]
    box.cards += [MET]
    assert start(lane, box)[1:] == ("passed", "")
    assert log(lane) == [("add long.txt", ["long.txt"])]
    assert bodies(lane, "work_kept") == [{"iteration": 2, "commit": None, "set_aside": True}]
    assert len(list((lane.parent / ".airlock" / "runs" / "T-001-1").rglob("all.bundle"))) == 1


def test_a_worker_at_its_time_limit_is_handled_as_before(lane, box):
    box.rounds += [lambda repo, command: (commits("a.txt")(repo, command), hangs()(repo, command))[1]]
    box.cards += [MET]
    assert start(lane, box)[1] == "passed" and bodies(lane, "work_kept") == []


# Carrying it on.

def stopped(lane, box, card=HALF, **files):
    box.rounds += [overspends(commits("a.txt"), **(files or {"b__txt": "half"}))]
    box.cards += [card]
    assert start(lane, box)[1] == "failed"


def test_resume_with_more_money_goes_on_from_the_unfinished_commit_in_the_same_pull_request(lane, box):
    ticket_lane(lane, quality="{review: {model: test-model, usd: 0.50}}")
    stopped(lane, box)
    seen = []

    def goes_on(repo, command):
        seen.append(((repo / "b.txt").read_text(), git(repo, "log", "-1", "--format=%s")))
        return commits("b.txt", "whole")(repo, command)
    box.rounds += [goes_on, finds()]
    box.cards += [MET]
    assert resume(lane, box, usd=5.0) == ("passed", "")
    assert seen == [("half", "Unfinished work")]
    (made,) = pull_requests(lane.parent)
    assert made["draft"] is False and made["title"] == "T-001: Write the thing"
    assert [each[0] for each in log(lane)] == ["add a.txt", "Unfinished work", "add b.txt"]
    assert ("review", 2, "done") in stages(lane)
    assert bodies(lane, "allowed") == [{"usd": 5.0}] and bodies(lane, "feedback")[0]["carried_on"] is True


def test_the_next_worker_is_told_the_fixed_sentence_and_what_the_tests_said_and_no_word_of_money(lane, box):
    stopped(lane, box)
    box.rounds += [commits("b.txt", "whole"), commits("b.txt", "better")]
    box.cards += [HALF, MET]
    resume(lane, box, usd=5.0)
    first, second, third = (" ".join(command) for command in box.commands)
    assert crossing.UNFINISHED not in first and crossing.UNFINISHED in second and crossing.UNFINISHED not in third
    assert "AC-02: not met" in second and "$" not in second.split(crossing.UNFINISHED)[1] and "money" not in second


def test_a_worker_that_finds_the_unfinished_work_complete_and_commits_nothing_has_it_tested_and_delivered(lane, box):
    stopped(lane, box, MET)
    box.rounds += [idle()]
    box.cards += [MET]
    assert resume(lane, box, usd=5.0) == ("passed", "")
    assert len(box.validated) == 2 and [each[0] for each in log(lane)] == ["add a.txt", "Unfinished work"]


@pytest.mark.parametrize("usd, words", [(2.0, "must be above"), (6.01, "cannot be above the lane's hard_usd, \\$6.00"),
                                        (float("nan"), "must be above")])
def test_a_new_limit_the_ticket_cannot_have_is_refused_and_nothing_is_changed(lane, box, usd, words):
    stopped(lane, box)
    before = len(bodies(lane, "allowed")), len(bodies(lane, "feedback")), len(stages(lane))
    with pytest.raises(control.CannotStart, match=words):
        resume(lane, box, usd=usd)
    assert (len(bodies(lane, "allowed")), len(bodies(lane, "feedback")), len(stages(lane))) == before


def test_a_ticket_whose_pull_request_is_closed_is_not_carried_on(lane, box):
    stopped(lane, box)
    file = lane.parent / "origin.git" / "airlock-pull-requests.json"
    file.write_text(json.dumps([each | {"state": "closed"} for each in json.loads(file.read_text())]))
    with pytest.raises(control.CannotStart, match="pull request of T-001-1 is closed"):
        resume(lane, box, usd=5.0)
    assert bodies(lane, "allowed") == [] and bodies(lane, "feedback") == []


def test_a_ticket_whose_branch_someone_else_pushed_to_is_not_carried_on(lane, box, tmp_path):
    stopped(lane, box)
    work = tmp_path / "someone"
    git(tmp_path, "clone", "-q", "-b", BRANCH, str(lane.parent / "origin.git"), str(work))
    git(work, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "--allow-empty", "-m", "mine")
    git(work, "push", "-q", "origin", BRANCH)
    with pytest.raises(control.CannotStart, match="commits airlock did not make"):
        resume(lane, box, usd=5.0)
    assert bodies(lane, "allowed") == []


def test_only_a_run_that_ended_on_its_cost_limit_takes_a_new_one_from_resume(lane, box):
    box.rounds += [commits("a.txt"), commits("a.txt", "2"), commits("a.txt", "3")]
    box.cards += [HALF, HALF, HALF]
    assert start(lane, box)[1] == "failed"
    with pytest.raises(control.CannotStart, match="did not end on its cost limit"):
        resume(lane, box, usd=5.0)


def test_a_plain_resume_of_a_run_that_ran_out_of_money_says_how_to_carry_it_on(lane, box):
    stopped(lane, box)
    with pytest.raises(control.CannotStart, match="airlock resume T-001-1 --usd N"):
        resume(lane, box)


def test_feedback_takes_a_new_limit_too_and_both_reach_the_next_round(lane, box, tmp_path):
    stopped(lane, box)
    words = tmp_path / "answer.md"
    words.write_text("Use the short form.")
    with pytest.raises(control.CannotStart, match="feedback T-001-1 FILE --usd N"):
        control.feedback(lane, "T-001-1", words, services=services(box))
    box.rounds += [commits("b.txt", "whole")]
    box.cards += [MET]
    assert control.feedback(lane, "T-001-1", words, services=services(box), usd=5.0) == ("passed", "")
    told = " ".join(box.commands[-1])
    assert "Use the short form." in told and crossing.UNFINISHED in told


def test_a_ticket_may_be_carried_on_more_than_once_and_given_words_after(lane, box, tmp_path):
    stopped(lane, box)
    box.rounds += [overspends(b__txt="more", usd=1.60)]
    box.cards += [HALF]
    assert resume(lane, box, usd=3.5) == ("failed", OVER)
    assert [each[0] for each in log(lane)] == ["add a.txt", "Unfinished work", "Unfinished work"]
    words = tmp_path / "answer.md"
    words.write_text("Nearly there.")
    box.rounds += [commits("b.txt", "whole")]
    box.cards += [MET]
    assert control.feedback(lane, "T-001-1", words, services=services(box), usd=6.0) == ("passed", "")
    assert "Round 3" in " ".join(box.commands[-1])


class Killed(forge.Local):
    """A forge whose first push kills the engine: the stopped worker's work has been tested, and is not yet handed back."""
    pushes = 0

    def push(self, *args, **kwargs):
        Killed.pushes += 1
        if Killed.pushes == 1:
            raise KeyboardInterrupt
        return super().push(*args, **kwargs)


@pytest.mark.parametrize("more", [False, True])
def test_an_engine_killed_before_the_hand_back_loses_neither_the_work_nor_its_verdict(lane, box, more):
    Killed.pushes = 0
    box.rounds += [overspends(b__txt="half")]
    box.cards += [HALF]
    with pytest.raises(KeyboardInterrupt):
        control.start(lane, "toy", services=services(box, Killed(sleep=lambda s: None)))
    if more:   # the owner has meanwhile given every ticket of the lane more: the run goes on by itself
        lane.write_text(lane.read_text().replace("ticket_usd: 2.00", "ticket_usd: 5.00"))
        box.rounds += [commits("b.txt", "whole")]
        box.cards += [MET]
        assert resume(lane, box) == ("passed", "")
        assert [each[0] for each in log(lane)] == ["Unfinished work", "add b.txt"] and len(box.validated) == 2
        return
    assert resume(lane, box) == ("failed", "budget_spent: ticket_usd")
    body = pull_requests(lane.parent)[0]["body"]
    assert "| AC-01 | met |" in body and "is not finished" in body and "It was not tested." not in body


# The other limits.

@pytest.mark.parametrize("card", [MET])
def test_after_a_usage_limit_the_run_is_resumed_from_the_work_that_was_taken_out(lane, box, card):
    box.rounds += [limited("You've hit your limit", commits("a.txt"), b__txt="half")]
    run_id, result, reason = start(lane, box)
    assert result == "stopped" and reason.startswith("usage_limit")
    assert not box.validated and pull_requests(lane.parent) == [] and not box.alive
    (kept,) = bodies(lane, "work_kept")
    assert kept["unfinished"] == kept["commit"]
    seen = []

    def goes_on(repo, command):
        seen.append((repo / "b.txt").read_text())
        return commits("b.txt", "whole")(repo, command)
    box.rounds += [goes_on]
    box.cards += [card]
    assert resume(lane, box) == ("passed", "") and seen == ["half"]
    assert crossing.UNFINISHED in " ".join(box.commands[-1])
    assert [each[0] for each in log(lane)] == ["add a.txt", "Unfinished work", "add b.txt"]


def test_a_version_that_passed_is_put_back_when_the_branch_ends_in_unfinished_work_nobody_finished(lane, box):
    ticket_lane(lane, quality="{size: {file_lines: 3, files: [\"*.txt\"]}}")
    box.rounds += [commits("long.txt", "1\n2\n3\n4\n"), limited("You've hit your limit", b__txt="half")]
    box.cards += [MET]
    assert start(lane, box)[1] == "stopped"
    box.rounds += [hangs(), hangs()]
    assert resume(lane, box)[0] == "passed"
    origin = lane.parent / "origin.git"
    assert "b.txt" not in git(origin, "ls-tree", "--name-only", BRANCH).split()


def test_what_became_of_the_work_is_one_plain_line_for_watch(lane, box):
    stopped(lane, box)
    ledger = Ledger(lane.parent / ".airlock" / "ledger.db")
    lines = [watch.event_line(each) for each in ledger.events("T-001-1") if each.kind == "work_kept"]
    ledger.close()
    assert len(lines) == 1 and "the stopped worker's work was kept: what it had not committed is in commit" in lines[0]
