import pytest
from airlock_engine import control, lanes, report
from airlock_engine.ledger import Event, Ledger, Run
from test_summary import EVENTS, at

RUN = Run("T-001-1", "T-001", "toy", "sha256:abc", at(0))
STARTED = Event(1, at(0), "run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:abc", "resumed": False,
                                          "budgets": {"iterations": 4, "ticket_usd": 2.0, "stage_minutes": 30}})
LOG = [STARTED] + EVENTS[1:]


def test_the_report_has_a_row_for_every_stage_with_its_cache_hit_rate_and_marks_the_cold_one(tmp_path):
    said = tmp_path / "summary.md"
    said.write_text("Fixed the rounding.\nThe spec does not say what happens at zero.\n")
    log = [e if e.seq != 12 else Event(12, e.at, e.kind, {**e.body, "output": {**e.body["output"], "summary": str(said)}}) for e in LOG]
    text = report.report_text(RUN, log)
    lines = text.splitlines()
    assert lines[0] == "T-001-1  toy  passed"
    assert lines[1].split() == ["time", "signal", "turns", "in", "out", "cache", "r", "cache", "w", "hit", "cost"]
    assert lines[2] == "iteration 1"
    assert lines[3].split() == ["implement", "(fresh)", "1", "min", "02", "s", "done", "7", "4", "530", "5,000", "5,300", "48%", "$0.10"]
    assert lines[4].split() == ["collect", "3", "s", "new_commit"]
    assert lines[5] == "    fault: forge_unreachable: push: no route; stop"
    assert lines[6] == "iteration 2"
    assert lines[7].split() == ["implement", "(resumed)", "20", "s", "done", "2", "4", "161", "6,200", "6,050", "50%", "$0.14",
                                "cold", "after", "8", "min", "40", "s"]
    assert lines[8].split() == ["total", "9", "min", "22", "s", "9", "49%", "$0.24"]
    assert "Cache written with a one-hour life." in text
    assert "Cache hit rate: 49% of input tokens were read from the cache (11,200 of 22,558)." in text
    assert "Worker's closing summary (iteration 2):\n> Fixed the rounding.\n> The spec does not say what happens at zero." in text


def test_the_hit_rate_is_a_whole_percentage_rounded_down_and_a_dash_when_nothing_was_sent():
    assert [report.hit_rate(read, sent) for read, sent in ((0, 0), (0, 10), (999, 1000), (1000, 1000))] == \
        ["-", "0%", "99%", "100%"]


def test_a_run_with_no_model_calls_says_nothing_of_the_cache():
    text = report.report_text(RUN, [e for e in LOG if e.kind != "model_call"])
    assert "Cache hit rate" not in text and "Cache written" not in text


def test_a_stage_that_never_finished_and_a_stage_after_the_loop_are_shown(tmp_path):
    log = LOG[:12] + [Event(13, at(9, 30), "stage_started", {"stage": "deliver", "iteration": 0})]
    lines = report.report_text(RUN, log, running=True).splitlines()
    assert lines[0] == "T-001-1  toy  running"
    assert lines[lines.index("then") + 1].split() == ["deliver", "-", "running"]
    assert report.report_text(RUN, log).splitlines()[lines.index("then") + 1].split() == ["deliver", "-", "did", "not", "finish"]
    assert report.report_text(RUN, log).splitlines()[0] == "T-001-1  toy  interrupted"


def test_status_says_where_a_run_is_and_what_it_has_cost():
    text = report.status_text(RUN, LOG[:11], running=True)
    assert text.splitlines() == ["T-001-1  toy  running", "stage: implement (resumed), iteration 2 of 4",
                                 "time: 9 min 10 s   cost so far: $0.10   model calls: 4   tokens in: 22,558"]


def test_status_of_a_stopped_run_says_what_it_needs():
    log = LOG[:8] + [Event(9, at(2), "graph_result", {"result": "stopped", "reason": "forge_unreachable: push: no route",
                                                      "stopped_at": None}), Event(10, at(2), "run_closed", {})]
    lines = report.status_text(RUN, log, running=False).splitlines()
    assert lines[0] == "T-001-1  toy  stopped"
    assert lines[-1] == "needs a person: forge_unreachable: push: no route. Then: airlock resume T-001-1"


def test_status_of_an_interrupted_run_says_how_to_carry_on():
    lines = report.status_text(RUN, LOG[:11], running=False).splitlines()
    assert lines[0] == "T-001-1  toy  interrupted" and lines[-1] == "no runner is working on it. To carry on: airlock resume T-001-1"


def test_status_of_a_finished_run():
    lines = report.status_text(RUN, LOG, running=False).splitlines()
    assert lines == ["T-001-1  toy  passed", "time: 9 min 22 s   cost: $0.24   iterations: 2"]
    failed = LOG[:12] + [Event(13, at(9, 21), "graph_result", {"result": "failed", "reason": "attempts_exhausted", "stopped_at": None})]
    assert report.status_text(RUN, failed, running=False).splitlines()[-1] == "failed: attempts_exhausted"


def test_list_shows_each_tickets_latest_run(project):
    config = lanes.load(project / "lanes.yaml")
    assert report.list_text(config, None) == "toy\n  T-001  Write the thing  none\n"
    (project / "tickets" / "T-002.md").write_text("---\nid: T-002\ntitle: Another\ngate: [AC-01]\n---\nbody\n")
    (project / "tickets" / "T-003.md").write_text("broken\n")
    ledger = Ledger(control.home(config) / "ledger.db")
    first, second = ledger.new_run("T-001", "toy", "h"), ledger.new_run("T-001", "toy", "h")
    ledger.add(first, "graph_result", {"result": "failed", "reason": "attempts_exhausted"})
    ledger.add(second, "stage_started", {"stage": "implement", "iteration": 1})
    assert report.list_text(config, ledger) == (
        "toy\n  T-001  Write the thing  interrupted (T-001-2)\n  T-002  Another  none\n"
        "  T-003.md  cannot be read: needs a header between two lines of ---\n")
    with control.locked(control.home(config) / "runs" / second):
        assert "T-001  Write the thing  running (T-001-2)" in report.list_text(config, ledger)


def test_reading_writes_nothing(project):
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(control.home(config) / "ledger.db")
    run = ledger.new_run("T-001", "toy", "h")
    for event in LOG:
        ledger.add(run, event.kind, event.body)
    before = (len(ledger.events(run)), len(ledger.runs()))
    reader = Ledger(control.home(config) / "ledger.db", readonly=True)
    report.report_text(reader.run(run), reader.events(run))
    report.status_text(reader.run(run), reader.events(run), running=False)
    report.list_text(config, reader)
    assert (len(ledger.events(run)), len(ledger.runs())) == before


def test_a_fault_that_belongs_to_no_stage_is_shown():
    log = LOG[:1] + [Event(2, at(0), "fault", {"stage": "implement", "iteration": 1, "kind": "budget_exhausted",
                                               "detail": "$2.00 spent", "response": "stop"}),
                     Event(3, at(1), "graph_result", {"result": "stopped", "reason": "budget_exhausted"})]
    lines = report.report_text(RUN, log).splitlines()
    assert "fault (no stage was running): budget_exhausted: $2.00 spent; stop" in lines


def test_a_resume_a_restart_and_sandboxes_left_behind_are_told():
    again = Event(15, at(10), "run_started", {"ticket": "T-001", "lane": "toy", "resumed": True})
    restarted = Event(16, at(10), "iteration_restarted", {"iteration": 2, "reason": "session_lost"})
    closed = Event(17, at(11), "run_closed", {"sandboxes_deleted": ["a"], "sandboxes_left": ["box-1", "box-2"],
                                              "list_failed": "OSError", "record_failed": "ValueError"})
    log = LOG[:13] + [again, restarted, closed]
    lines = report.report_text(RUN, log).splitlines()
    assert "The run was resumed 1 time." in lines
    assert "Iteration 2 was restarted: session_lost." in lines
    assert "Sandboxes left behind: box-1, box-2" in lines
    assert "The sandboxes could not be listed (OSError); others may be left behind." in lines
    assert "The run's recorded sandboxes could not be read (ValueError)." in lines
    assert "Sandboxes left behind: box-1, box-2" in report.status_text(RUN, log, running=False).splitlines()


def test_text_from_outside_is_one_plain_capped_line(project, tmp_path):
    evil = "bad\x1b[31m\nsecond line‮" + "x" * 500
    log = LOG[:12] + [Event(13, at(9, 21), "fault", {"stage": "deliver", "iteration": 0, "kind": "k", "detail": evil, "response": "stop"}),
                      Event(14, at(9, 22), "graph_result", {"result": "stopped", "reason": evil})]
    said = tmp_path / "s.md"
    said.write_text("fine\n\x1b]0;title\x07 gone\n" + "y" * 500 + "\n")
    log[-3] = Event(12, at(9, 20), "stage_finished", {"stage": "implement", "iteration": 2, "signal": "done", "duration_s": 1.0,
                                                      "output": {"summary": str(said)}})
    for text in (report.report_text(RUN, log), report.status_text(RUN, log, running=False)):
        assert "\x1b" not in text and "\x07" not in text and "‮" not in text and "second line" not in text
        assert max(len(line) for line in text.splitlines()) <= 280
    config = lanes.load(project / "lanes.yaml")
    (project / "tickets" / "T-002.md").write_text("---\nid: T-002\ntitle: \"Hi\\x1b[0m there\"\ngate: [AC-01]\n---\nb\n")
    assert "\x1b" not in report.list_text(config, None)


STOPPED = [STARTED, Event(2, at(1), "graph_result", {"result": "stopped", "reason": "forge_unreachable: no route"}),
           Event(3, at(1), "run_closed", {"sandboxes_left": ["old-box"]})]
AGAIN = Event(4, at(5), "run_started", {"ticket": "T-001", "lane": "toy", "resumed": True})


def test_a_stopped_run_that_was_resumed_is_running_not_stopped():
    log = STOPPED + [AGAIN, Event(5, at(5), "stage_started", {"stage": "implement", "iteration": 1})]
    text = report.status_text(RUN, log, running=True)
    assert text.splitlines()[0] == "T-001-1  toy  running" and "needs a person" not in text and "old-box" not in text
    assert report.report_text(RUN, log, running=True).splitlines()[0] == "T-001-1  toy  running"
    assert report.status_text(RUN, log, running=False).splitlines()[0] == "T-001-1  toy  interrupted"


def test_a_stopped_run_that_was_resumed_and_passed_is_passed():
    log = STOPPED + [AGAIN, Event(5, at(6), "graph_result", {"result": "passed", "reason": ""}), Event(6, at(6), "run_closed", {})]
    assert report.status_text(RUN, log, running=False).splitlines()[0] == "T-001-1  toy  passed"


def test_a_long_fault_detail_is_cut_before_its_response_is_joined():
    log = LOG[:1] + [Event(2, at(0), "fault", {"stage": "x", "iteration": 1, "kind": "k", "detail": "d" * 500 + "\nmore",
                                               "response": "stop"})]
    assert any(line.endswith("...; stop") for line in report.report_text(RUN, log).splitlines())


def test_a_summary_path_that_cannot_be_opened_is_skipped():
    log = [e if e.seq != 12 else Event(12, e.at, e.kind, {**e.body, "output": {**e.body["output"], "summary": "a\0b"}}) for e in LOG]
    assert "closing summary" not in report.report_text(RUN, log)


def test_a_stage_cut_short_shows_what_it_spent_and_what_ended_it():
    log = [Event(1, at(0), "run_started", {"ticket": "T-001", "lane": "toy", "budgets": {"iterations": 3}, "resumed": False}),
           Event(2, at(0), "stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "t.jsonl"}),
           Event(3, at(2), "stage_finished", {"stage": "implement", "iteration": 1, "signal": None, "output": {},
                                              "duration_s": 95.0, "cost_usd": 1.25, "ended_by": "budget"})]
    text = report.report_text(Run("T-001-1", "T-001", "toy", "sha256:x", at(0)), log)
    row = next(line for line in text.splitlines() if "implement (fresh)" in line)
    assert "cut short" in row and "$1.25" in row and row.endswith("ended by budget")
    assert "did not finish" not in text and text.splitlines()[-3].endswith("$1.25")


METERED = Event(1, at(0), "run_started", {"ticket": "T-001", "lane": "toy", "graph_hash": "sha256:abc", "resumed": False,
                                          "meter_key": "0123456789abcdef",
                                          "budgets": {"iterations": 4, "ticket_usd": 2.0, "stage_minutes": 30,
                                                      "cap": "meter", "hard_usd": 3.0}})


def test_the_report_of_a_metered_run_puts_the_meters_total_over_all_days_beside_the_ledgers():
    asked: list[str] = []

    def total(key: str) -> float:
        asked.append(key)
        return 0.31

    text = report.report_text(RUN, [METERED] + EVENTS[1:], meter_total=total)
    assert asked == ["0123456789abcdef:T-001-1"]
    assert "The meter's total for the run, over all days: $0.31; the ledger's: $0.24." in text.splitlines()


def test_the_report_of_a_metered_run_says_so_when_the_meter_is_down_or_was_not_asked():
    from airlock_engine.meter import client

    def down(key: str) -> float:
        raise client.MeterDown("ConnectionRefusedError")

    assert ("The meter's total for the run: not known, the meter did not answer; the ledger's: $0.24."
            in report.report_text(RUN, [METERED] + EVENTS[1:], meter_total=down).splitlines())
    assert ("The meter's total for the run: not known, the meter was not asked; the ledger's: $0.24."
            in report.report_text(RUN, [METERED] + EVENTS[1:]).splitlines())


def test_the_report_does_not_wait_long_for_a_meter_that_hangs(monkeypatch):
    import threading
    import time
    monkeypatch.setattr(report, "METER_LIMIT_S", 0.2)
    released = threading.Event()
    began = time.monotonic()
    text = report.report_text(RUN, [METERED] + EVENTS[1:], meter_total=lambda key: released.wait(30) or 9.99)
    released.set()
    assert time.monotonic() - began < 2 and "the meter did not answer" in text


def test_the_report_of_a_run_on_an_engine_lane_never_asks_the_meter():
    def total(key: str) -> float:
        raise AssertionError("asked")

    assert "meter" not in report.report_text(RUN, LOG, meter_total=total)


def test_the_report_of_a_metered_run_writes_nothing_even_with_the_meter_down(project):
    from airlock_engine.meter import client
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(control.home(config) / "ledger.db")
    run = ledger.new_run("T-001", "toy", "h")
    for event in [METERED] + EVENTS[1:]:
        ledger.add(run, event.kind, event.body)
    before = len(ledger.events(run))
    reader = Ledger(control.home(config) / "ledger.db", readonly=True)

    def down(key: str) -> float:
        raise client.MeterDown("TimeoutError")

    report.report_text(reader.run(run), reader.events(run), meter_total=down)
    assert len(ledger.events(run)) == before


def test_a_stage_the_engine_was_killed_in_says_so_and_shows_what_its_trajectory_counted():
    log = [Event(1, at(0), "run_started", {"ticket": "T-001", "lane": "toy", "budgets": {"iterations": 3}, "resumed": False}),
           Event(2, at(0), "stage_started", {"stage": "implement", "iteration": 1, "mode": "fresh", "trajectory": "t.jsonl"}),
           Event(3, at(2), "stage_finished", {"stage": "implement", "iteration": 1, "signal": None, "output": {},
                                              "duration_s": 95.0, "cost_usd": 2.5, "ended_by": "killed", "searches": 0})]
    row = next(line for line in report.report_text(RUN, log).splitlines() if "implement (fresh)" in line)
    assert "cut short" in row and "$2.50" in row and row.endswith("the engine was killed; counted from its trajectory")


@pytest.mark.parametrize("stage, signal", [("deliver", "delivered"), ("hand_back", "handed_back")])
def test_status_and_report_give_the_pull_request_s_address(stage, signal):
    url = "https://github.com/o/r/pull/9"
    log = LOG[:12] + [Event(13, at(9, 20), "stage_started", {"stage": stage, "iteration": 0}),
                      Event(14, at(9, 21), "stage_finished", {"stage": stage, "iteration": 0, "signal": signal,
                                                              "output": {"number": 9, "url": url, "opened": True},
                                                              "duration_s": 1.0, "cost_usd": 0}),
                      Event(15, at(9, 21), "graph_result", {"result": "failed", "reason": "worker_stuck", "stopped_at": None})]
    assert f"pull request: {url}" in report.status_text(RUN, log, running=False).splitlines()
    assert f"Pull request: {url}" in report.report_text(RUN, log).splitlines()
    assert "pull request" not in report.status_text(RUN, LOG, running=False)


def test_status_of_a_later_round_counts_the_iteration_within_the_round():
    log = [STARTED,
           Event(2, at(1), "feedback", {"round": 2, "from_iteration": 4}),
           Event(3, at(1), "run_started", {**STARTED.body, "resumed": True, "round": 2}),
           Event(4, at(2), "stage_started", {"stage": "implement", "iteration": 5, "mode": "fresh"})]
    lines = report.status_text(RUN, log, running=True).splitlines()
    assert lines[0] == "T-001-1  toy  running  round 2 (feedback given)"
    assert lines[1] == "stage: implement (fresh), iteration 2 of 4 in round 2"


def test_a_closing_summary_is_named_for_who_wrote_it_a_reader_the_checker_the_explainer_or_the_worker():
    assert [report._whose(stage) for stage in ("read-2", "recheck", "recheck-3", "explain", "sabotage", "implement")] \
        == ["Reader 2's", "The checker's", "The checker's", "The explainer's", "The saboteur's", "Worker's"]
