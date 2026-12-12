"""The one notification of an agreement run's own: it was handed back, with its counts. Never a case, an answer or
a path on the host."""
import json

import pytest

from airlock_engine import view
from airlock_engine.ledger import Event
from test_view import AT, COMPARED, FACTS, started

CHUNK = view.RunFacts(run_id="chunk-01-1", ticket="chunk-01", lane="agree-tests", title=None)


def test_a_handed_back_comparison_sends_the_run_s_counts_and_nothing_else():
    payload = view.handed_back(CHUNK, COMPARED, [started(), COMPARED])
    assert payload["kind"] == "agreement_handed_back" and payload["run_id"] == "chunk-01-1"
    assert (payload["cases"], payload["disagreed"], payload["undecided"]) == (8, 2, 1)
    assert "/host/answers" not in json.dumps(payload) and "report" not in payload


@pytest.mark.parametrize("stage, signal", [("compare", "agreed"), ("filter", "not_passed"), ("read-1", "done")])
def test_only_a_comparison_that_did_not_agree_is_a_hand_back(stage, signal):
    event = Event(10, AT, "stage_finished", {**COMPARED.body, "stage": stage, "signal": signal})
    assert view.handed_back(CHUNK, event, [started(), event]) is None


def test_a_count_that_is_not_a_whole_number_is_sent_as_unknown():
    event = Event(10, AT, "stage_finished", {**COMPARED.body, "output": {"cases": "8", "disagreed": True,
                                                                        "undecided": 1.5}})
    payload = view.handed_back(CHUNK, event, [started(), event])
    assert (payload["cases"], payload["disagreed"], payload["undecided"]) == (None, None, None)


def test_a_receiver_can_choose_the_hand_back_event_in_the_lane_file(tmp_path):
    from airlock_engine import lanes
    (tmp_path / "lanes.yaml").write_text("version: 1\nnotify: {command: [tell], events: [agreement_handed_back]}\n"
                                         "lanes: {}\n")
    assert lanes.load(tmp_path / "lanes.yaml").notify.events == ("agreement_handed_back",)
