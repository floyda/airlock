"""Whether a ticket is getting anywhere, by what its attempts achieved (airlock-lab design note
2026-12-31-airlock-keep-work-over-budget-design.md, 4a)."""
import pytest

from airlock_engine import control, progress
from engine_helpers import FakeSandboxes, commits, finds, idle, says
from test_control import HALF, MET, pull_requests, services
from test_feedback import HANDING
from test_keep_work import bodies, resume, start, stages, ticket_lane
from test_quality_review import text_of

LOW, HIGH = {"risk": "low"}, {"risk": "high"}


def finding(file="a.py", question=3, risk="medium"):
    return {"file": file, "line": 1, "question": question, "risk": risk, "what": "w", "why": "y"}


def attempts(*made, start=1, first=1):
    """Each attempt as (signals of the stages after collect, their outputs); None for one with no new commit. Files are
    new in each unless `tree` says so."""
    signals, outputs = {}, {}
    for n, each in enumerate(made, start=first):
        if each is None:
            signals["collect", n], outputs["collect", n] = "no_commit", {}
            continue
        tree = each.pop("tree", f"tree-{n}")
        signals["collect", n], outputs["collect", n] = "new_commit", {"after": f"c{n}", "tree": tree}
        for stage, (signal, output) in each.items():
            signals[stage, n], outputs[stage, n] = signal, output
    return progress.attempts(signals, outputs, start)


def unbuilt(**more):
    return {"validate": ("build_failed", {})} | more


def failing(count, **more):
    return {"filter": ("not_passed", {"failing_all": count})} | more


def red(jobs, **more):
    return {"filter": ("passed", {}), "pipeline": ("failed", {"jobs": [{}] * jobs})} | more


def sent(*findings, answered=None, notes=(), **more):
    said = {"sent": list(findings), "findings": [*findings, *notes]}
    return {"filter": ("passed", {}), "review": ("send_back", said | ({"answered": answered} if answered else {}))} | more


def long(*paths, **more):
    return {"filter": ("passed", {}), "size": ("over", {"files": [{"path": each, "lines": 9} for each in paths]})} | more


def went(made):
    return [each.progress for each in made]


def test_each_higher_step_is_progress():
    assert went(attempts(unbuilt(), failing(9), red(2), sent(finding()), {"filter": ("passed", {})})) == [True] * 5


def test_the_same_step_with_less_left_is_progress_and_with_as_much_or_more_is_not():
    assert went(attempts(failing(9), failing(9), failing(7), failing(8), failing(6))) == [True, False, True, False, True]
    assert went(attempts(red(3), red(3), red(2))) == [True, False, True]


def test_an_attempt_is_compared_with_the_best_and_not_with_the_one_before():
    assert went(attempts(failing(4), unbuilt(), failing(6), failing(5))) == [True, False, False, False]


def test_an_attempt_that_does_not_build_again_is_no_progress():
    assert went(attempts(unbuilt(), unbuilt(), unbuilt(), unbuilt())) == [True, False, False, False]


def test_everything_sent_back_put_right_is_progress_though_the_reviewer_finds_something_new():
    made = attempts(sent(finding("a.py")), sent(finding("b.py"), answered=["changed"]),
                    sent(finding("c.py"), finding("d.py"), answered=["changed"]))
    assert went(made) == [True, True, True]


def test_something_sent_back_and_not_put_right_is_no_progress_when_as_much_is_open():
    assert went(attempts(sent(finding("a.py")), sent(finding("a.py"), answered=["changed"]))) == [True, False]
    assert went(attempts(sent(finding("a.py")), sent(finding("b.py"), answered=["disputed"]))) == [True, False]


def test_a_file_that_was_too_long_and_is_now_within_the_limit_is_put_right():
    assert went(attempts(long("a.py"), long("b.py"), long("b.py"))) == [True, True, False]


def test_no_new_commit_is_no_progress():
    assert went(attempts(failing(3), None, failing(3))) == [True, False, False]


def test_the_files_of_an_earlier_attempt_are_no_progress_however_far_they_get():
    made = attempts(sent(finding("a.py"), tree="A"), sent(finding("b.py"), answered=["changed"], tree="B"),
                    sent(finding("c.py"), answered=["changed"], tree="A"))
    assert went(made) == [True, True, False] and made[2].circle


def test_a_finding_that_had_been_put_right_and_comes_back_is_no_progress():
    made = attempts(sent(finding("a.py"), finding("b.py")), sent(finding("b.py"), finding("c.py"), answered=["changed", "changed"]),
                    sent(finding("a.py"), answered=["changed", "changed"]))
    assert made[2].back and not made[2].progress


def test_what_is_not_known_is_never_held_against_an_attempt():
    assert went(attempts(failing(None), failing(None), failing(None))) == [True, True, True]


def test_three_in_a_row_without_progress_are_too_many_and_two_are_not():
    assert not progress.stuck(attempts(failing(3), failing(3), failing(4)))
    assert progress.stuck(attempts(failing(3), failing(3), failing(4), failing(5)))
    assert not progress.stuck(attempts(failing(3), failing(3), failing(4), failing(2)))
    assert not progress.stuck(attempts(failing(3), failing(3), failing(4), failing(2), failing(2), failing(2)))


def test_only_the_attempts_of_the_latest_round_count():
    made = [failing(3), failing(3), failing(3), failing(3)]
    assert went(attempts(*made, start=4)) == [True]


def test_what_was_seen_is_said_in_fixed_words():
    made = attempts(sent(finding("a.py"), finding("b.py")), sent(finding("c.py"), answered=["changed", "changed"]),
                    sent(finding("a.py"), answered=["changed"]), None, unbuilt())
    assert progress.said(made) == (
        "Three attempts brought it no further. The best was attempt 2: every criterion met, one finding open. A finding that "
        "had been put right came back in attempt 3. There was no new commit in attempt 4.")
    circles = attempts(failing(2, tree="A"), failing(3, tree="B"), failing(2, tree="A"), failing(3, tree="B"))
    assert progress.said(circles) == ("Three attempts brought it no further. The best was attempt 1: it built, two checks failing. "
                                      "The files went back to those of an earlier attempt in attempts 3 and 4.")
    assert "checks" not in progress.said(circles, plain=True)


# In a run.

@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def lane(project):
    (project / "lanes.yaml").write_text(HANDING.replace("iterations: 3, ticket_usd: 2.00", "iterations: 9, ticket_usd: 5.00"))
    return project / "lanes.yaml"


def tries(*texts):
    return [commits("a.txt", text, message=f"m-{text}") for text in texts]


def test_a_ticket_that_gets_no_further_is_handed_back_with_what_was_seen_and_its_attempts_are_not_used_up(lane, box):
    box.rounds += tries("1", "2", "3", "4")
    box.cards += [HALF] * 4
    assert start(lane, box) == ("T-001-1", "failed", "worker_stuck")
    assert len(box.commands) == 4
    (made,) = pull_requests(lane.parent)
    assert made["draft"] is True and made["title"].startswith("[not passing]")
    said = "Three attempts brought it no further. The best was attempt 1: it built, two checks failing."
    assert "This run did not pass: three attempts in a row brought it no further." in made["body"] and said in made["body"]
    assert said in text_of(lane.parent)


def test_nothing_about_progress_reaches_a_worker(lane, box):
    box.rounds += tries("1", "2", "3", "4")
    box.cards += [HALF] * 4
    start(lane, box)
    told = " ".join(" ".join(each) for each in box.commands)
    assert "no further" not in told and "progress" not in told and "attempts" not in told


def test_the_count_is_the_same_after_a_resume(lane, box):
    def interrupted(repo, command):
        raise KeyboardInterrupt
    box.rounds += [*tries("1", "2", "3"), interrupted]
    box.cards += [HALF] * 4
    with pytest.raises(KeyboardInterrupt):
        start(lane, box)
    box.rounds += tries("4")
    assert resume(lane, box) == ("failed", "worker_stuck")
    assert "Three attempts brought it no further" in text_of(lane.parent)


def test_the_count_starts_again_after_feedback(lane, box, tmp_path):
    box.rounds += tries("1", "2", "3", "4")
    box.cards += [HALF] * 4
    start(lane, box)
    words = tmp_path / "answer.md"
    words.write_text("Try the other way.")
    box.rounds += tries("5", "6", "7")
    box.cards += [HALF, HALF, MET]
    assert control.feedback(lane, "T-001-1", words, services=services(box)) == ("passed", "")


def test_an_attempt_that_passed_with_nothing_open_is_delivered_when_shortening_it_goes_in_circles(lane, box):
    ticket_lane(lane, quality='{size: {file_lines: 3, files: ["*.txt"]}}')
    box.rounds += tries("1\n2\n3\n4\n", "a\nb\nc\nd\n", "e\nf\ng\nh\n", "i\nj\nk\nl\n")
    box.cards += [MET] * 4
    assert start(lane, box)[1:] == ("passed", "") and len(box.commands) == 4


def test_findings_that_keep_coming_back_hand_the_ticket_back_with_them_open(lane, box):
    ticket_lane(lane, quality="{review: {model: test-model, usd: 0.50}}")
    fault = {"file": "a.txt", "line": 1, "question": 3, "kind": "fault", "risk": "high", "what": "It is wrong.",
             "why": "It costs money.", "shows": "Always."}
    for text in "1234":
        box.rounds += [*tries(text), finds(fault, message=f"r-{text}")]
    box.cards += [MET] * 4
    assert start(lane, box)[1:] == ("failed", "worker_stuck")
    (made,) = pull_requests(lane.parent)
    assert made["title"].startswith("[findings open]") and made["draft"] is True
    assert "The best was attempt 1: every criterion met, one finding open." in made["body"]
    assert len(box.validated) == 4
