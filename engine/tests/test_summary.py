from airlock_engine.ledger import Event
from airlock_engine.summary import clock, summarise


def at(minute: int, second: int = 0) -> str:
    return f"2026-12-05T10:{minute:02d}:{second:02d}+00:00"


def call(seq, when, session, *, read, write, fresh=2):
    return Event(seq, when, "model_call", {"stage": "implement", "iteration": 1, "session": session, "message": f"m{seq}",
                                           "model": "m", "input": fresh, "cache_read": read, "cache_write": write,
                                           "cache_write_1h": write})


def finished(seq, when, stage, iteration, signal, duration, output=None, cost=None):
    body = {"stage": stage, "iteration": iteration, "signal": signal, "output": output or {}, "duration_s": duration}
    if cost is not None:
        body["cost_usd"] = cost
    return Event(seq, when, "stage_finished", body)


EVENTS = [
    Event(1, at(0), "run_started", {"ticket": "T-001", "lane": "toy"}),
    Event(2, at(0), "stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "trajectory-2.jsonl"}),
    call(3, at(0, 5), "s1", read=0, write=5000),
    call(4, at(0, 20), "s1", read=5000, write=300),
    finished(5, at(1, 2), "implement", 1, "done", 62.0,
             {"turns": 9, "tool_calls": 7, "output_tokens": 530, "summary": "/x/summary.md"}, cost=0.10),
    Event(6, at(1, 2), "stage_started", {"stage": "collect", "iteration": 1}),
    Event(7, at(1, 3), "fault", {"stage": "collect", "iteration": 1, "kind": "forge_unreachable",
                                 "detail": "push: no route", "response": "stop"}),
    finished(8, at(1, 5), "collect", 1, "new_commit", 3.0),
    Event(9, at(9, 0), "stage_started", {"stage": "implement", "iteration": 2, "mode": "resumed", "trajectory": "trajectory-9.jsonl"}),
    call(10, at(9, 0), "s1", read=100, write=6000),
    call(11, at(9, 10), "s1", read=6100, write=50),
    finished(12, at(9, 20), "implement", 2, "done", 20.0, {"turns": 5, "tool_calls": 2, "output_tokens": 161}, cost=0.14),
    Event(13, at(9, 21), "graph_result", {"result": "passed", "reason": ""}),
    Event(14, at(9, 22), "run_closed", {"sandboxes_deleted": []}),
]


def test_each_stage_gets_a_row_with_its_calls_added_up():
    summary = summarise(EVENTS)
    first, collect, second = summary.rows
    assert (first.stage, first.iteration, first.mode, first.signal, first.duration_s) == ("implement", 1, "fresh", "done", 62.0)
    assert (first.calls, first.input, first.cache_read, first.cache_write, first.cache_write_1h) == (2, 4, 5000, 5300, 5300)
    # The turns shown are the tool calls counted, not the closing line's num_turns (9).
    assert (first.turns, first.tool_calls, first.output, first.cost_usd) == (7, 7, 530, 0.10)
    assert first.trajectory == "trajectory-2.jsonl" and first.summary == "/x/summary.md" and first.seq == 2
    assert (collect.stage, collect.signal, collect.cost_usd, collect.calls) == ("collect", "new_commit", 0.0, 0)
    assert collect.faults == ["forge_unreachable: push: no route; stop"]
    assert (second.mode, second.cost_usd) == ("resumed", 0.14)


def test_the_totals_and_the_result():
    summary = summarise(EVENTS)
    assert (summary.result, summary.reason, summary.closed) == ("passed", "", True)
    assert round(summary.cost_usd, 2) == 0.24 and summary.iterations == 2 and summary.duration_s == 562.0


def test_a_resumed_stage_is_cold_when_its_first_call_read_under_half_from_the_cache():
    first, _, second = summarise(EVENTS).rows
    assert first.cold is False and first.gap_s is None        # a fresh worker is never called cold
    assert second.cold is True and second.gap_s == 520.0      # 10:00:20 to 10:09:00
    warm = [e if e.seq != 10 else call(10, at(9, 0), "s1", read=5000, write=200) for e in EVENTS]
    again = summarise(warm).rows[2]
    assert again.cold is False and again.gap_s == 520.0


def test_a_run_still_going_has_no_result_and_an_unfinished_row():
    summary = summarise(EVENTS[:4])
    assert summary.result is None and summary.closed is False
    assert summary.rows[0].signal is None and summary.rows[0].calls == 2 and summary.duration_s == 20.0
    assert summarise([]).rows == [] and summarise([]).duration_s == 0.0


def test_the_last_result_wins_after_a_resume():
    events = EVENTS[:13] + [Event(13, at(9, 21), "graph_result", {"result": "stopped", "reason": "usage_limit"}),
                            Event(14, at(20, 0), "graph_result", {"result": "passed", "reason": ""})]
    assert summarise(events).result == "passed"
    assert summarise(events[:14]).reason == "usage_limit"


def test_a_fault_before_any_stage_is_kept_on_the_summary():
    events = [EVENTS[0], Event(2, at(0), "fault", {"stage": "implement", "iteration": 1, "kind": "budget_spent",
                                                   "detail": "ticket_usd", "response": "fail"})]
    assert summarise(events).faults == ["budget_spent: ticket_usd; fail"]


def test_times_read_as_a_person_would_say_them():
    assert [clock(s) for s in (0, 3.4, 59.6, 62, 185, 3600)] == ["0 s", "3 s", "60 s", "1 min 02 s", "3 min 05 s", "60 min 00 s"]


def test_a_fault_that_belongs_to_no_started_stage_is_not_put_on_the_previous_row():
    events = [*EVENTS[:8], Event(9, at(1, 6), "fault", {"stage": "implement", "iteration": 3, "kind": "budget_spent",
                                                        "detail": "ticket_usd", "response": "fail"})]
    found = summarise(events)
    assert found.faults == ["budget_spent: ticket_usd; fail"]
    assert [row.faults for row in found.rows] == [[], ["forge_unreachable: push: no route; stop"]]


def test_a_run_s_round_and_whether_its_latest_round_was_handed_back():
    from airlock_engine.summary import summarise
    ev = lambda seq, kind, body: Event(seq, at(seq), kind, body)
    log = [ev(1, "stage_finished", {"stage": "hand_back", "iteration": 0, "signal": "handed_back", "output": {}}),
           ev(2, "graph_result", {"result": "failed", "reason": "worker_stuck"})]
    assert (summarise(log).round, summarise(log).handed_back) == (1, True)
    log += [ev(3, "feedback", {"round": 2}), ev(4, "run_started", {"resumed": True, "round": 2})]
    assert (summarise(log).round, summarise(log).handed_back) == (2, False)
