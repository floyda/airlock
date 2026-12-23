"""An agreement round's readers work side by side: each in a sandbox of its own, under one limit for the run, with its
own cost recorded as its own. A reader that is lost is run again alone; a fault that ends the run ends them all."""
import json
import threading
import time

import pytest

from airlock_engine import agreement, checks, control, crossing, forge, lanes, network, prices, report, summary
from airlock_engine.context import Services, Tally, Turns
from airlock_engine.ledger import Ledger
from airlock_engine.meter import client as meter_client
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import Ran
from engine_helpers import FakeMeter, FakeSandboxes, answers, crashes, says
from test_agreement import events, project_with
from test_agreement_lanes import AGREE
from test_connection_drops import Net, drops

METERED = AGREE.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}")
BOTH = {"case-1": "1", "case-2": "2"}
PRICED = "claude-haiku-5-5"   # a model with a price, so that what a reader prints costs something as it is printed


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def run(path, box, meter=None, net=None):
    given = dict(reach=net.reach, sleep=net.sleep, clock=net.clock) if net is not None else {}
    return control.start(path, "agree-tests", services=Services(sandboxes=box, forge=forge.Local(), meter=meter, **given))


def ends(project, run_id: str) -> dict[str, list[dict]]:
    """Every stage_finished of the run, by stage, in order."""
    found: dict[str, list[dict]] = {}
    for each in events(project, run_id):
        if each.kind == "stage_finished":
            found.setdefault(each.body["stage"], []).append(each.body)
    return found


def spending(usd: float) -> bytes:
    """A line of one priced model call that costs about this many dollars."""
    return json.dumps({"type": "assistant", "session_id": "s", "message": {
        "id": f"m-{time.monotonic_ns()}", "model": PRICED, "content": [],
        "usage": {"input_tokens": int(usd / prices.cost(PRICED, input=1)), "output_tokens": 0}}}).encode() + b"\n"


def meet(count: int = 2):
    """Rounds that each wait for the others before they go on: they pass only when all are at work at once."""
    barrier = threading.Barrier(count)

    def with_(act):
        def met(root, command):
            barrier.wait(10)
            return act(root, command)
        return met
    return with_


def test_the_readers_of_a_round_are_at_work_at_the_same_time_and_compare_waits_for_both(project, box):
    met = meet()
    box.rounds += [met(answers(BOTH)), met(answers(BOTH))]
    run_id, result, _ = run(project_with(project), box)
    assert result == "passed" and box.most == 2 and box.alive == set()
    kinds = [(each.kind, each.body.get("stage")) for each in events(project, run_id)
             if each.kind in ("stage_started", "stage_finished")]
    assert kinds.index(("stage_started", "read-2")) < kinds.index(("stage_finished", "read-1"))
    assert kinds.index(("stage_started", "compare")) > max(kinds.index(("stage_finished", f"read-{n}")) for n in (1, 2))


def test_the_readers_of_a_round_are_given_the_same_files_and_prompt_as_when_they_ran_in_turn(project, box):
    from airlock_engine import worker
    from airlock_engine.stages import read
    box.rounds += [answers(BOTH), answers(BOTH)]
    path = project_with(project)
    run(path, box)

    def files(root):
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
                if p.is_file() and "answers" not in p.parts[len(root.parts):]}
    first, second = (files(each["root"]) for each in box.opened)
    # What a reader that has the run to itself is handed: the host's own files, and nothing made for this round.
    assert first == second == {
        "spec/SPEC.md": (project / "spec" / "SPEC.md").read_bytes(), "answer.schema.json": b"{}",
        "cases/case-1": b"input case-1\n", "cases/case-2": b"input case-2\n"}
    size = sum(len(data) for name, data in first.items() if name.startswith("cases/"))
    wanted = [worker.command(crossing.reader_prompt(1, pooled=False), model=model, web_search=False,
                             tools=worker.READER_TOOLS, max_turns=read.turns(2, size))
              for model in ("claude-sonnet-5-5", "claude-opus-5-5")]
    assert sorted(box.commands) == sorted(wanted)


def test_a_reader_s_sandbox_holds_nothing_of_the_other_reader_s(project, box):
    met, wrote = meet(), threading.Event()
    seen: list[str] = []

    def first(root, command):
        made = answers({"case-1": '"MARKER-ONE"', "case-2": "2"})(root, command)
        wrote.set()
        return made

    def second(root, command):
        assert wrote.wait(10)   # the first has written its answers and its sandbox is still open
        seen.extend(p.read_text() for p in root.rglob("*") if p.is_file())
        return answers({"case-1": '"two"', "case-2": "2"})(root, command)
    box.rounds += [met(first), met(second)]
    run(project_with(project), box)
    assert seen and "MARKER-ONE" not in "".join(seen)
    assert box.opened[0]["root"] != box.opened[1]["root"]


def test_two_readers_that_together_reach_the_run_s_limit_are_both_stopped(project, box):
    met = meet()

    def spends(root, command):
        """$1.10 of a $2.00 limit: neither reaches it alone."""
        def lines():
            yield spending(1.10)
            barrier.wait(10)
            until = time.monotonic() + 10
            while time.monotonic() < until and len(box.ended) < 2:
                yield b'{"type": "system"}\n'
                time.sleep(0.002)
        return lines(), Ran(0, b"", b"")
    barrier = threading.Barrier(2)
    box.rounds += [met(spends), met(spends)]
    run_id, result, reason = run(project_with(project), box)
    assert (result, reason) == ("failed", "over_budget: ticket_usd")
    assert set(box.ended) == {"airlock-reader-0", "airlock-reader-1"} and box.alive == set()
    done = ends(project, run_id)
    assert [done[f"read-{n}"][0]["cost_usd"] for n in (1, 2)] == [pytest.approx(1.10, abs=0.01)] * 2
    assert summary.summarise(events(project, run_id)).cost_usd == pytest.approx(2.20, abs=0.01)
    assert "compare" not in done


def test_what_a_reader_that_has_ended_spent_still_counts_against_the_other(project, box):
    ended = threading.Event()

    def second(root, command):
        def lines():
            assert ended.wait(10)
            yield spending(0.50)
            until = time.monotonic() + 10
            while time.monotonic() < until and not box.ended:
                yield b'{"type": "system"}\n'
        return lines(), Ran(0, b"", b"")
    box.rounds += [answers(BOTH, cost=1.60), second]
    from engine_helpers import FakeSession
    before = FakeSession.close

    def closes(self):
        before(self)
        if self.name == "airlock-reader-0":
            # Its cost is recorded a moment after its sandbox is closed: the other's next lines see it.
            ended.set()
    FakeSession.close = closes
    try:
        _, result, reason = run(project_with(project), box)
    finally:
        FakeSession.close = before
    assert (result, reason) == ("failed", "over_budget: ticket_usd") and box.ended == ["airlock-reader-1"]


def test_each_reader_s_cost_is_recorded_as_its_own_when_both_spend_at_once(project, box):
    meter, met = FakeMeter(), meet()

    def booked(number: int, usd: float):
        def act(root, command):
            meter.each[f"airlock-reader-{number}"] = usd
            return met(answers(BOTH, cost=0.10))(root, command)
        return act
    box.rounds += [booked(0, 0.40), booked(1, 0.90)]
    run_id, result, _ = run(project_with(project, text=METERED), box, meter)
    assert result == "passed"
    done = ends(project, run_id)
    assert [done[f"read-{n}"][0]["cost_usd"] for n in (1, 2)] == [0.40, 0.90]


def test_what_the_meter_booked_for_the_readers_is_not_counted_again_by_a_later_stage(project, box):
    text = METERED.replace("    credential:", "      explain: {model: claude-opus-5-5, usd: 0.50}\n    credential:")
    meter = FakeMeter()

    def booked(number, given, usd):
        def act(root, command):
            meter.each[f"airlock-reader-{number}"] = usd
            return answers(given, cost=0.10)(root, command)
        return act

    def explains(root, command):
        meter.usd = 0.05   # booked beyond the readers' own sandboxes
        (root / "explanation.md").write_text("Why.")
        return says(cost=0.01), Ran(0, b"", b"")
    box.rounds += [booked(0, BOTH, 0.40), booked(1, {**BOTH, "case-2": "3"}, 0.90), explains]
    run_id, result, _ = run(project_with(project, text=text), box, meter)
    assert result == "failed" and ends(project, run_id)["explain"][0]["cost_usd"] == pytest.approx(0.05)


def test_an_older_meter_that_cannot_tell_two_readers_apart_starts_nothing_and_says_what_to_do(project, box):
    class Older(FakeMeter):
        def status(self):
            said = super().status()
            del said["by_sandbox"]
            return said
    with pytest.raises(control.CannotStart, match="older airlock.*airlock meter install"):
        run(project_with(project, text=METERED), box, Older())
    assert box.opened == [] and not (project / ".airlock" / "ledger.db").exists()
    path = project / "lanes.yaml"   # and `airlock check` says so before a run is tried
    (said,) = [each for each in checks.problems(path, meter=Older()) if "meter" in each]
    assert "older airlock" in said and "airlock meter install" in said
    assert not [each for each in checks.problems(path, meter=FakeMeter()) if "meter" in each]


@pytest.mark.parametrize("lost", ["crash", "no answers"])
def test_a_reader_that_is_lost_is_run_again_while_the_other_carries_on(project, box, lost):
    again = threading.Event()

    def carries_on(root, command):
        assert again.wait(10)   # it ends only once the other has been started again
        return answers(BOTH)(root, command)

    def second_start(root, command):
        again.set()
        return answers(BOTH)(root, command)
    box.rounds += [carries_on, crashes() if lost == "crash" else lambda root, command: (says(), Ran(0, b"", b"")),
                   second_start]
    run_id, result, _ = run(project_with(project), box)
    assert result == "passed" and len(box.opened) == 3 and box.ended == [] and box.most == 2
    started = [each.body["stage"] for each in events(project, run_id) if each.kind == "stage_started"]
    assert sorted(started[:2]) == ["read-1", "read-2"] and started[2:] == ["read-2", "compare"]
    assert not [each for each in events(project, run_id) if each.kind == "iteration_restarted"]


def test_a_fault_that_stops_the_run_stops_every_reader_and_records_what_each_spent(project, box):
    spent = threading.Event()

    def works(root, command):
        def lines():
            yield spending(0.30)
            spent.set()
            until = time.monotonic() + 10
            while time.monotonic() < until and not box.ended:
                time.sleep(0.002)
            yield b"{}\n"
        return lines(), Ran(0, b"", b"")

    def refused(root, command):
        assert spent.wait(10)
        said = [json.loads(each) for each in says(cost=0.20)]
        said[-1].update(is_error=True, api_error_status=429)
        return [json.dumps(each).encode() + b"\n" for each in said], Ran(1, b"", b"")
    box.rounds += [works, refused]
    run_id, result, reason = run(project_with(project), box)
    assert result == "stopped" and reason.startswith("usage_limit")
    done = ends(project, run_id)
    assert (done["read-1"][0]["ended_by"], done["read-1"][0]["cost_usd"]) == ("called_off", pytest.approx(0.30, abs=0.01))
    assert done["read-2"][0]["cost_usd"] > 0
    assert box.ended == ["airlock-reader-0"] and box.alive == set()
    said = report.report_text(_run(project, run_id), events(project, run_id))
    assert "stopped, since a stage beside it ended the run" in said


def _run(project, run_id):
    from airlock_engine.ledger import Ledger
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return ledger.run(run_id)
    finally:
        ledger.close()


def test_a_sandbox_that_cannot_start_calls_off_the_other_reader_after_its_retries(project, box):
    real = box.open_reader
    tries: list[int] = []

    def second_cannot(**given):
        if box.opened:
            tries.append(1)
            raise SandboxError("no capacity")
        return real(**given)
    box.open_reader = second_cannot
    run_id, result, reason = run(project_with(project), box)   # the first is given no round: it works until ended
    assert result == "stopped" and reason.startswith("sandbox_failed") and len(tries) == 3
    assert ends(project, run_id)["read-1"][0]["ended_by"] == "called_off" and box.alive == set()


def test_sandboxes_are_opened_one_at_a_time_and_in_order(project, box):
    real, busy, order = box.open_reader, threading.Lock(), []

    def slow(**given):
        assert busy.acquire(blocking=False), "two sandboxes were being opened at once"
        try:
            time.sleep(0.02)
            made = real(**given)
            order.append(made.name)
            return made
        finally:
            busy.release()
    box.open_reader = slow
    box.rounds += [answers(BOTH), answers(BOTH)]
    assert run(project_with(project), box)[1] == "passed" and order == ["airlock-reader-0", "airlock-reader-1"]


def test_three_readers_never_have_more_than_two_sandboxes_open(project, box):
    text = AGREE.replace("{model: claude-opus-5-5}]", "{model: claude-opus-5-5}, {model: claude-haiku-5-5}]")
    assert text != AGREE
    box.rounds += [answers(BOTH)] * 3
    assert run(project_with(project, text=text), box)[1] == "passed"
    assert len(box.opened) == 3 and box.most <= 2


def test_an_interrupt_ends_both_readers_and_leaves_no_sandbox(project, box):
    import _thread
    met = meet()

    def works(root, command):
        if root.name.endswith("0"):
            _thread.interrupt_main()
        return box._until_ended(root.name)(root, command)
    box.rounds += [met(works), met(works)]
    with pytest.raises(KeyboardInterrupt):
        run(project_with(project), box)
    assert set(box.ended) == {"airlock-reader-0", "airlock-reader-1"} and box.alive == set()
    done = ends(project, "chunk-01-1")
    assert {done[f"read-{n}"][0]["ended_by"] for n in (1, 2)} == {"called_off"}


def test_one_drop_of_the_connection_that_ends_both_readers_is_counted_once(project, box):
    met, again = meet(), meet()
    box.rounds += [met(drops()), met(drops()), again(answers(BOTH)), again(answers(BOTH))]

    class Ticking(Net):
        """A clock that moves on by itself, as a real one does."""
        def clock(self):
            self.now += 0.001
            return self.now
    net = Ticking(True)
    text = AGREE + "    network: {wait_minutes: 2, reruns: 1}\n"
    assert run(project_with(project, text=text), box, net=net)[1] == "passed"


def test_a_drop_is_the_same_one_only_for_a_stage_that_began_before_it_was_counted():
    now = [1.0]
    ctx = type("C", (), {"began": 0.5, "services": type("S", (), {"clock": staticmethod(lambda: now[0])})})()
    tally = Tally()
    assert not tally.counted(network.DROP, ctx) and tally.first(network.DROP, ctx)
    assert tally.counted(network.DROP, ctx) and not tally.first(network.DROP, ctx)   # beside the first, the same drop
    ctx.began = 2.0
    now[0] = 3.0
    assert tally.first(network.DROP, ctx)                                            # begun since: another


def test_a_run_s_time_is_the_clock_s_when_its_readers_overlap():
    from airlock_engine.ledger import Event

    def at(seconds: int) -> str:
        return f"2026-12-23T00:{seconds // 60:02d}:{seconds % 60:02d}+00:00"

    def stage(seq, kind, name, when, **body):
        return Event(seq, at(when), kind, {"stage": name, "iteration": 1, **body})
    told = [stage(1, "stage_started", "read-1", 0), stage(2, "stage_started", "read-2", 0),
            stage(3, "model_call", "read-1", 10, session="a", input=1, cache_read=0, cache_write=0),
            stage(4, "model_call", "read-2", 11, session="b", input=5, cache_read=0, cache_write=0),
            stage(5, "stage_finished", "read-1", 240, signal="done", output={}, duration_s=240, cost_usd=0.75),
            stage(6, "stage_finished", "read-2", 300, signal="done", output={}, duration_s=300, cost_usd=1.95)]
    found = summary.summarise(told)
    assert found.duration_s == 300 and found.cost_usd == pytest.approx(2.70)
    assert [(row.stage, row.duration_s, row.input) for row in found.rows] == [("read-1", 240, 1), ("read-2", 300, 5)]


def test_status_and_the_report_show_both_readers_at_work(project, box):
    met = meet()
    said: dict[str, str] = {}

    def looks(root, command):
        if root.name.endswith("1"):
            seen, made = events(project, "chunk-01-1"), _run(project, "chunk-01-1")
            said["status"] = report.status_text(made, seen, running=True)
            said["report"] = report.report_text(made, seen, running=True)
        return met(answers(BOTH))(root, command)
    box.rounds += [looks, looks]
    run(project_with(project), box)
    assert "read-1 (reader 1 of 2), round 1" in said["status"] and "read-2 (reader 2 of 2), round 1" in said["status"]
    rows = [line for line in said["report"].splitlines() if line.strip().startswith("read-")]
    assert len(rows) == 2 and all("running" in line for line in rows)


def test_the_meter_gives_a_run_s_spend_in_one_sandbox(tmp_path, monkeypatch):
    from airlock_engine.meter import service
    from airlock_engine.meter.store import Store
    store = Store(tmp_path)
    store.add("k:pool-1", "one", 0.40)
    store.add("k:pool-1", "two", 0.90)
    store.add("k:pool-2", "one", 5.00)
    running = service.start(store, grpc_address="127.0.0.1:0", control_address="127.0.0.1:0")
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", f"http://127.0.0.1:{running.control_port}")
    try:
        assert meter_client.total("k:pool-1") == pytest.approx(1.30)
        assert meter_client.total("k:pool-1", "two") == pytest.approx(0.90)
        assert meter_client.total("k:pool-1", "none") == 0.0
        assert meter_client.status()["by_sandbox"] is True
    finally:
        running.stop()
        store.close()


def test_a_reader_that_ends_while_the_other_adds_up_what_is_spent_is_counted_once(project, box):
    """Its cost moves from the stages at work to those that have ended, and the other must see it in one place. Seen in
    both, it could stop a run that is under its limit."""
    path = project_with(project)
    config = lanes.load(path)
    ledger = Ledger(project / "side.db")
    try:
        ctx = agreement.context(config, "agree-tests", ledger.new_run("chunk-01", "agree-tests", "h"), "chunk-01",
                                ledger, Services(sandboxes=box, forge=forge.Local()))
        turns = Turns(2)
        one, two = ctx.beside(turns, 0), ctx.beside(turns, 1)
        ctx.tally.at_work += [one, two]
        ended = []

        def cost() -> float:
            """Asked by the other reader's count; and just then this reader ends."""
            if not ended:
                ended.append(threading.Thread(target=ctx.tally.settle, args=(0.80, one)))
                ended[0].start()
                ended[0].join(0.2)
            return 0.80
        one.stage_cost = cost
        assert two.others() == pytest.approx(0.80)
        ended[0].join()
        assert one.stage_cost is None and two.others() == pytest.approx(0.80)
    finally:
        ledger.close()
