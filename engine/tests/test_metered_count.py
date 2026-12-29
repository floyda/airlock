"""What a worker on a `cap: meter` lane has spent: the meter's figure, and the stream's estimate for what it cannot
have booked yet (airlock-lab design note 2026-12-23-airlock-less-wasted-work-design.md, 1a)."""
import json
import threading
import time

import pytest

from airlock_engine import metered, prices, watchdog, worker
from airlock_sandbox.session import Ran
from engine_helpers import FakeMeter, FakeSandboxes, answers, hangs
from test_agreement import events, project_with
from test_side_by_side import BOTH, METERED, PRICED, ends, run

ONE, TWO = (None, "call-1"), (None, "call-2")


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def ask(count, usd):
    count.answered(usd, count.asking())


def test_before_the_meter_is_asked_the_stream_s_estimate_is_the_count():
    count = metered.Count()
    count.line(0.30, ONE)
    assert count.usd() == pytest.approx(0.30)


def test_a_call_that_ended_before_the_meter_was_asked_is_counted_at_the_meter_s_figure_alone():
    count = metered.Count()
    count.line(1.30, ONE)
    count.line(0.20, TWO)
    ask(count, 1.00)   # the first call is booked, at what it really cost; the second is open
    assert count.usd() == pytest.approx(1.20)


def test_a_call_that_is_open_when_the_meter_is_asked_stays_counted_until_the_next_ask():
    count = metered.Count()
    count.line(0.40, ONE)
    ask(count, 0.0)
    count.line(0.10, ONE)
    count.line(0.20, TWO)
    assert count.usd() == pytest.approx(0.70)
    ask(count, 0.35)
    assert count.usd() == pytest.approx(0.55)


def test_what_arrives_while_the_meter_is_being_asked_is_counted_on_top_of_its_answer():
    count = metered.Count()
    count.line(0.40, ONE)
    asked = count.asking()
    count.line(0.20, TWO)   # the first call ended after the ask began: the answer may or may not hold it
    count.answered(0.0, asked)
    assert count.usd() == pytest.approx(0.60)


def test_a_helper_s_open_call_is_kept_beside_the_worker_s_own():
    count = metered.Count()
    count.line(0.40, ONE)
    count.line(0.30, ("helper", "call-9"))
    ask(count, 0.0)
    count.line(0.10, TWO)
    ask(count, 0.35)
    assert count.usd() == pytest.approx(0.35 + 0.10 + 0.30)


def test_while_the_meter_does_not_answer_the_larger_of_the_estimate_and_its_last_figure_counts():
    count = metered.Count()
    count.line(1.30, ONE)
    count.line(0.20, TWO)
    ask(count, 1.00)
    count.unanswered()
    assert count.usd() == pytest.approx(1.50)
    ask(count, 1.00)
    assert count.usd() == pytest.approx(1.20)


def test_a_worker_that_has_ended_has_no_open_call():
    count = metered.Count()
    count.line(1.30, ONE)
    count.ended(0.90)
    assert count.usd() == pytest.approx(0.90)


def test_the_reader_names_the_call_of_a_line_and_the_conversation_it_belongs_to(tmp_path):
    reader = worker.Reader(tmp_path / "t.jsonl", lambda call: None)
    line = {"type": "assistant", "message": {"id": "m-1", "model": PRICED, "content": [], "usage": {}}}
    reader.feed(json.dumps(line).encode())
    assert reader.call == (None, "m-1")
    reader.feed(json.dumps({**line, "parent_tool_use_id": "tool-7"}).encode())
    assert reader.call == ("tool-7", "m-1")
    reader.feed(b'{"type": "system"}')
    assert reader.call is None
    reader.close()


# In a run: a fake stream, and a fake meter asked at each tick.

def call(number: int, usd: float) -> bytes:
    """The first line of a model call that the stream makes out to have cost this many dollars."""
    return json.dumps({"type": "assistant", "session_id": "s", "message": {
        "id": f"m-{number}", "model": PRICED, "content": [],
        "usage": {"input_tokens": int(usd / prices.cost(PRICED, input=1)), "output_tokens": 0}}}).encode() + b"\n"


def until(true, what: str) -> None:
    over = time.monotonic() + 10
    while not true():
        assert time.monotonic() < over, what
        time.sleep(0.002)


def reads(box, meter, *calls: tuple[float, float], then=None):
    """A reader whose calls each cost (as the stream makes out, as the meter books them once the next one begins). After
    each it waits for a whole tick of its own: its second heartbeat from then, which follows the first one's answer."""
    def act(root, command):
        name = root.name
        made, last = (then or answers(BOTH, cost=sum(real for _, real in calls)))(root, command)

        def own():
            return sum(sandbox == name for sandbox, _ in list(meter.beats))

        def lines():
            booked = 0.0
            for number, (seen, real) in enumerate(calls):
                meter.each[name] = booked   # the call before has ended
                yield call(number, seen)
                beats = own()
                until(lambda: own() >= beats + 2 or name in box.ended, "the meter was not asked")
                if name in box.ended:
                    return   # stopped in this call: it begins no other, and the meter never books this one
                booked += real
            meter.each[name] = booked
            yield from made
        return lines(), last
    return act


@pytest.fixture
def ticking(monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)


def test_two_readers_whose_estimates_pass_the_limit_but_whose_real_cost_does_not_both_finish(project, box, ticking):
    """The estimates come to $2.40 of a $2.00 limit; the meter books $1.20. A call that has just ended is counted beside
    the next until the meter is asked, and once it is asked the last call is still taken as open, so the most the two can
    be seen to spend is $1.70."""
    meter = FakeMeter()
    calls = [(0.24, 0.12)] * 5
    box.rounds += [reads(box, meter, *calls), reads(box, meter, *calls)]
    run_id, result, reason = run(project_with(project, text=METERED), box, meter)
    assert (result, reason) == ("passed", "") and box.ended == []
    assert [ends(project, run_id)[f"read-{n}"][0]["cost_usd"] for n in (1, 2)] == [pytest.approx(0.60)] * 2


def test_readers_that_really_reach_the_limit_are_stopped_and_cost_what_was_booked_and_the_call_each_was_in(project, box, ticking):
    meter = FakeMeter()
    calls = [(0.50, 0.40)] * 5
    box.rounds += [reads(box, meter, *calls), reads(box, meter, *calls)]
    run_id, result, reason = run(project_with(project, text=METERED), box, meter)
    assert (result, reason) == ("failed", "over_budget: ticket_usd")
    done = ends(project, run_id)
    booked, cost = sum(meter.each.values()), sum(done[f"read-{n}"][0]["cost_usd"] for n in (1, 2))
    # This meter never books the call a reader was stopped in, so the stream's $0.50 for it stays. The call before it is
    # counted twice, another $0.50, when it ended while the meter was being asked: in the figure, and still as open.
    assert booked <= cost + 0.001 and cost <= booked + 2 * 1.001
    detail = next(each.body["detail"] for each in events(project, run_id) if each.kind == "fault")
    assert float(detail.split("$")[1].split(" ")[0]) >= 2.0   # what the watchdog saw as it stopped them


def test_an_open_call_alone_can_trip_the_limit_before_the_meter_has_booked_it(project, box, ticking):
    meter = FakeMeter()
    box.rounds += [reads(box, meter, (2.10, 0.0), then=hangs()), None]
    _, result, reason = run(project_with(project, text=METERED), box, meter)
    assert (result, reason) == ("failed", "over_budget: ticket_usd")


def test_a_meter_that_goes_quiet_still_stops_the_readers(project, box, ticking):
    meter = FakeMeter()

    def quiet(root, command):
        def lines():
            yield call(1, 0.10)
            meter.down = True
            until(lambda: root.name in box.ended, "nobody stopped the reader")
        return lines(), Ran(-9, b"", b"")
    box.rounds += [quiet, None]
    _, result, reason = run(project_with(project, text=METERED), box, meter)
    assert result == "stopped" and reason.startswith("meter_unreachable")


def test_a_lane_with_no_meter_is_held_to_the_stream_s_estimate_as_before(project, box):
    met = threading.Barrier(2)

    def spends(root, command):
        def lines():
            yield call(1, 1.10)
            met.wait(10)
            over = time.monotonic() + 10
            while root.name not in box.ended and time.monotonic() < over:
                yield b'{"type": "system"}\n'
        return lines(), Ran(-9, b"", b"")
    box.rounds += [spends, spends]
    assert run(project_with(project), box)[1:] == ("failed", "over_budget: ticket_usd")


# A worker cut off in the middle of a call: the meter books that call only once its reply has been given up.

class LateMeter(FakeMeter):
    """Books what a stopped worker's open call cost some asks after the worker was stopped, or never."""

    def __init__(self, box, late: dict[int, float], after: int = 2) -> None:
        super().__init__()
        self.box, self.late, self.after, self.since = box, late, after, {}

    def total(self, run_key, sandbox=None):
        if sandbox in self.box.ended:
            self.since[sandbox] = self.since.get(sandbox, 0) + 1
            if self.since[sandbox] == self.after + 1:
                self.each[sandbox] = self.each.get(sandbox, 0.0) + self.late.pop(0, 0.0)
        return super().total(run_key, sandbox)


def one_open_call(box, usd: float):
    """A reader whose first call the stream makes out to cost usd, and which is still in it when it is stopped."""
    def act(root, command):
        def lines():
            yield call(1, usd)
            until(lambda: root.name in box.ended, "nobody stopped the reader")
        return lines(), Ran(-9, b"", b"")
    return act


def test_a_stopped_reader_s_cost_holds_the_call_it_was_cut_off_in_once_the_meter_has_booked_it(project, box):
    meter = LateMeter(box, {0: 1.80})
    box.rounds += [one_open_call(box, 2.10), None]
    run_id, result, _ = run(project_with(project, text=METERED), box, meter)
    assert result == "failed"
    spent = sum(each.body["cost_usd"] for each in events(project, run_id) if each.kind == "stage_finished")
    assert spent == pytest.approx(1.80) == pytest.approx(meter.total("run"))


def test_a_call_the_meter_never_books_is_counted_at_the_stream_s_estimate(project, box):
    """Better too high than too low: a resumed run starts from this figure."""
    meter = LateMeter(box, {})
    box.rounds += [one_open_call(box, 2.10), None]
    run_id, _, _ = run(project_with(project, text=METERED), box, meter)
    spent = sum(each.body["cost_usd"] for each in events(project, run_id) if each.kind == "stage_finished")
    assert spent == pytest.approx(2.10, abs=0.01)
