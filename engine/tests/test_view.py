"""view.py: the one place that decides what a notification may hold."""
import pytest

from airlock_engine import view
from airlock_engine.ledger import Event

FACTS = view.RunFacts(run_id="T-001-1", ticket="T-001", lane="toy", title="Write the thing")
AT = "2026-12-11T10:00:00+00:00"


def ev(seq, kind, body):
    return Event(seq, AT, kind, body)


def started(resumed=False, round_=None):
    return ev(1, "run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:00", "budgets": {},
                                 "resumed": resumed, **({"round": round_} if round_ else {})})


FILTERED = ev(9, "stage_finished", {"stage": "filter", "iteration": 1, "signal": "not_passed", "duration_s": 1.0,
                                    "cost_usd": 0.0, "output": {
                                        "verdicts": [{"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3},
                                                     {"id": "AC-02", "verdict": "not met", "failing": 2, "checks": 9}],
                                        "failing_all": 2, "holdouts_hash": "sha256:ab", "untestable": []}})


NEAR = ev(9, "limit_near", {"spent_usd": 4.02, "limit_usd": 5.0, "most_usd": 7.5, "cases_left": 137})
FAST = ev(9, "burn_rate", {"usd_per_hour": 41.5, "limit_usd_per_hour": 40.0, "runs": [{"run": "T-001-1", "usd_per_hour": 41.5}]})
COMPARED = ev(10, "stage_finished", {"stage": "compare", "iteration": 1, "signal": "not_agreed", "duration_s": 1.0,
                                     "cost_usd": 0.0, "output": {"round": 1, "cases": 8, "disagreed": 2, "undecided": 1,
                                                                 "report": "/host/answers/c/r/disagreements-1.json",
                                                                 "answers": None}})


def ended(body):
    return ev(20, "graph_result", {"result": "failed", "reason": "", "stopped_at": None, **body})


def test_each_kind_of_notification_holds_exactly_its_named_fields():
    events = [started(), FILTERED]
    made = {
        "run_started": view.started(FACTS, events[0], events),
        "attempt": view.attempt(FACTS, FILTERED, events),
        "run_ended": view.ended(FACTS, ended({"code": ""}), [*events, ended({"code": ""})]),
        "run_refused": view.refused("run", "no_ticket_waiting", lane="toy"),
        "agreement_handed_back": view.handed_back(FACTS, COMPARED, [*events, COMPARED]),
        "limit_near": view.limit_near(FACTS, NEAR, [*events, NEAR]),
        "burn_rate": view.burn_rate(FACTS, FAST, [*events, FAST]),
        "follow_waiting": view.follow_waiting("merge", lane="toy", run_id="T-001-1", ticket="T-001"),
        "follow_ended": view.follow_ended("no_ticket_waiting", lane="toy", run_id=None, ticket=None),
    }
    assert set(made) == set(view.KINDS)
    for kind, payload in made.items():
        assert set(payload) == view.FIELDS[kind], kind
        assert payload["kind"] == kind and payload["schema"] == view.SCHEMA == 1


def test_a_title_is_cut_to_120_characters_and_loses_its_control_characters():
    assert view.plain_title("Fix\tthe \x1b[31mred\x1b[0m\nbutton​") == "Fix the [31mred[0m button"
    assert len(view.plain_title("x" * 500)) == 120
    assert view.plain_title(None) is None


def test_a_run_ended_by_a_fault_gives_its_kind_and_never_its_detail():
    result = ended({"reason": "over_budget: /Users/someone/secret-folder $3.14 of $2.00", "code": "over_budget"})
    payload = view.ended(FACTS, result, [started(), result])
    assert payload["reason"] == "over_budget"
    assert "secret" not in repr(payload) and "3.14" not in repr(payload)


def test_a_run_stopped_on_a_stage_signal_gives_the_stage_and_signal_and_not_the_stage_reason():
    result = ended({"result": "stopped", "reason": "intake gave refused: SCN-secret is missing",
                    "code": "stage_signal", "stage": "intake", "signal": "refused"})
    payload = view.ended(FACTS, result, [started(), result])
    assert (payload["reason"], payload["stage"], payload["signal"]) == ("stage_signal", "intake", "refused")
    assert "SCN-secret" not in repr(payload)


def test_a_run_ended_by_a_fail_node_gives_the_lane_files_reason():
    result = ended({"reason": "attempts_exhausted", "code": "graph", "fail": "attempts_exhausted"})
    payload = view.ended(FACTS, result, [started(), result])
    assert (payload["reason"], payload["fail"]) == ("graph", "attempts_exhausted")


def test_an_older_graph_result_with_no_code_is_sent_as_other():
    result = ended({"reason": "worker_lost: the sandbox at /tmp/x went away"})
    payload = view.ended(FACTS, result, [started(), result])
    assert payload["reason"] == "other" and "/tmp/x" not in repr(payload)


def test_an_older_pass_with_no_code_has_no_reason():
    result = ended({"result": "passed", "reason": ""})
    assert view.ended(FACTS, result, [started(), result])["reason"] == ""


def test_a_code_that_is_not_a_known_fault_kind_is_sent_as_other():
    result = ended({"code": "something new: with detail"})
    assert view.ended(FACTS, result, [started(), result])["reason"] == "other"


def test_an_attempt_counts_criteria_met_from_the_filter_output_and_nothing_else():
    payload = view.attempt(FACTS, FILTERED, [started(), FILTERED])
    assert {key: payload[key] for key in ("iteration", "outcome", "criteria_met", "criteria_total", "failing_all")} \
        == {"iteration": 1, "outcome": "tested", "criteria_met": 1, "criteria_total": 2, "failing_all": 2}
    assert "AC-0" not in repr(payload) and "sha256:ab" not in repr(payload)


@pytest.mark.parametrize("stage, signal, outcome", [
    ("validate", "build_failed", "build_failed"), ("assemble", "build_failed", "build_failed"),
    ("collect", "no_commit", "no_commit"), ("collect", "new_commit", None), ("implement", "done", None),
    ("filter", None, None),
])
def test_only_a_tested_build_failed_or_no_commit_stage_is_an_attempt(stage, signal, outcome):
    event = ev(5, "stage_finished", {"stage": stage, "iteration": 2, "signal": signal, "output": {"reason": "x"}})
    payload = view.attempt(FACTS, event, [started(), event])
    if outcome is None:
        assert payload is None
    else:
        assert (payload["outcome"], payload["criteria_met"], payload["iteration"]) == (outcome, None, 2)


def test_a_run_ended_carries_the_pull_request_whether_it_is_a_draft_and_the_totals():
    opened = ev(15, "stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back",
                                       "cost_usd": 0.0, "output": {"url": "https://forge/pr/1", "draft": True}})
    paid = ev(4, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "cost_usd": 0.25,
                                    "output": {}})
    piped = ev(16, "pipeline", {"commit": "abc", "url": "https://forge/pipe/9"})
    result = ended({"code": "graph", "fail": "attempts_exhausted"})
    events = [started(), ev(3, "stage_started", {"stage": "implement", "iteration": 1}), paid,
              ev(14, "stage_started", {"stage": "hand_back", "iteration": 0}), opened, piped, result]
    payload = view.ended(FACTS, result, events, pipeline_ok=lambda url: url == "https://forge/pipe/9",
                         pull_ok=lambda url: url == "https://forge/pr/1")
    assert payload["pull_request"] == {"url": "https://forge/pr/1", "draft": True}
    assert payload["pipeline"] == "https://forge/pipe/9"
    assert (payload["iterations"], payload["rounds"], payload["cost_usd"]) == (1, 1, 0.25)
    assert view.ended(FACTS, result, events)["pipeline"] is None   # an address the forge did not vouch for


def test_a_pull_request_address_the_forge_does_not_vouch_for_is_sent_as_null():
    result = ended({"result": "passed", "code": ""})
    for url in ("https://elsewhere.example/pr/1", "http://forge/pr/1"):
        opened = ev(15, "stage_finished", {"stage": "deliver", "iteration": 0, "signal": "delivered",
                                           "cost_usd": 0.0, "output": {"url": url, "draft": False}})
        events = [started(), ev(14, "stage_started", {"stage": "deliver", "iteration": 0}), opened, result]
        assert view.ended(FACTS, result, events)["pull_request"] == {"url": None, "draft": False}
        assert view.ended(FACTS, result, events, pull_ok=lambda each: each == "https://forge/pr/1")["pull_request"] \
            == {"url": None, "draft": False}


def test_a_pull_request_recorded_before_draft_was_kept_has_an_unknown_draft():
    opened = ev(15, "stage_finished", {"stage": "deliver", "iteration": 0, "signal": "delivered", "cost_usd": 0.0,
                                       "output": {"url": "https://forge/pr/1"}})
    result = ended({"result": "passed", "code": ""})
    payload = view.ended(FACTS, result, [started(), opened, result], pull_ok=lambda url: True)
    assert payload["pull_request"] == {"url": "https://forge/pr/1", "draft": None} and payload["reason"] == ""


def test_the_round_is_counted_from_the_feedback_before_the_event():
    feedback = ev(10, "feedback", {"round": 2, "file": "feedback-2.md", "hash": "sha256:00", "from_iteration": 3})
    again = ev(11, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": True, "round": 2})
    events = [started(), FILTERED, feedback, again]
    assert view.attempt(FACTS, FILTERED, events)["round"] == 1
    payload = view.started(FACTS, again, events)
    assert (payload["round"], payload["resumed"], payload["seq"], payload["at"]) == (2, True, 11, AT)


def test_a_refusal_holds_its_code_and_what_is_known_and_never_a_sequence_number():
    payload = view.refused("feedback", "lane_held", lane="toy", run_id="T-002-1", ticket="T-002",
                           title="Two\x00", held_by="T-001-1")
    assert (payload["reason"], payload["held_by"], payload["title"], payload["command"]) == \
        ("lane_held", "T-001-1", "Two", "feedback")
    assert "seq" not in payload and payload["problems"] is None


def test_a_made_up_event_of_each_kind_has_every_field_and_says_it_is_a_test():
    for kind in view.KINDS:
        payload = view.sample(kind, "toy")
        assert set(payload) == view.FIELDS[kind] | {"test"}
        assert payload["test"] is True and payload["run_id"] == "test" and payload["lane"] == "toy"


def test_a_fail_nodes_reason_is_sent_as_the_lane_file_wrote_it_made_plain():
    result = ended({"code": "graph", "fail": "needs a person\nto look"})
    assert view.ended(FACTS, result, [started(), result])["fail"] == "needs a person to look"
