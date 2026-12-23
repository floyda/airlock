"""An agreement run near its limit tells its owner, who can allow it more; one that stopped is carried on, with what had
finished kept (airlock-lab design note 2026-12-23-airlock-less-wasted-work-design.md, 1b and 1c)."""
import json
import threading
import time

import pytest

from airlock_engine import agreement, cli, control, forge, report, view, watch, watchdog
from airlock_engine.context import Services
from airlock_engine.ledger import Event, Ledger
from airlock_sandbox.session import Ran
from engine_helpers import FakeMeter, FakeSandboxes, answers, edit_spec, says
from test_agreement import events, project_with
from test_agreement_lanes import AGREE
from test_agreement_recheck import RECHECK, checker
from test_metered_count import call, until
from test_pooled_reading import CHUNKS, one_agreed_then_edited
from test_side_by_side import BOTH, METERED, spending

ROOM = AGREE.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00,")


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def given(box, meter=None):
    return Services(sandboxes=box, forge=forge.Local(), meter=meter)


def start(path, box, meter=None, chunk=None):
    return control.start(path, "agree-tests", chunk, services=given(box, meter))


def resume(path, box, run_id, usd=None, meter=None):
    return control.resume(path, run_id, services=given(box, meter), usd=usd)


def bodies(project, run_id, kind):
    return [each.body for each in events(project, run_id) if each.kind == kind]


def closed(project, run_id, stage="read-1"):
    """Whether that stage has been recorded as done."""
    return any(each["stage"] == stage and each["signal"] == "done" for each in bodies(project, run_id, "stage_finished"))


def overspends(project, run_id, usd=2.10, after="read-1"):
    """A reader that goes past the limit once the one beside it has finished."""
    def act(root, command):
        def lines():
            until(lambda: closed(project, run_id, after), f"{after} did not finish")
            yield spending(usd)
        return lines(), Ran(-9, b"", b"")
    return act


def agreed(project, chunk, run_id):
    said = json.loads((project / "answers" / chunk / run_id / "agreed.json").read_text())
    return {key: said[key] for key in ("answers", "spec_hash", "chunk_hash")}


def stopped_at_its_limit(project, box, text=ROOM):
    """A run whose first reader finished, and whose second was cut off at the limit."""
    path = project_with(project, text=text)
    box.rounds += [answers(BOTH, cost=0.50), overspends(project, "chunk-01-1")]
    run_id, result, reason = start(path, box)
    assert (run_id, result, reason) == ("chunk-01-1", "failed", "over_budget: ticket_usd")
    return path, run_id


# Resume.

def test_a_run_that_reached_its_limit_is_carried_on_and_only_the_reader_that_was_cut_off_reads_again(project, box):
    path, run_id = stopped_at_its_limit(project, box)
    box.rounds += [answers(BOTH, cost=0.50)]
    assert resume(path, box, run_id, usd=4.0) == ("passed", "")
    assert len(box.opened) == 3   # two at first, and one more
    started = [each["stage"] for each in bodies(project, run_id, "stage_started")]
    assert started[2:] == ["read-2", "compare"]
    assert bodies(project, run_id, "allowed") == [{"usd": 4.0}]


def test_the_answers_of_a_resumed_run_are_those_of_a_run_that_was_never_stopped(project, box):
    path, run_id = stopped_at_its_limit(project, box)
    box.rounds += [answers(BOTH), answers(BOTH), answers(BOTH)]
    resume(path, box, run_id, usd=4.0)
    whole, result, _ = start(path, box, chunk="chunk-01")
    assert result == "passed" and agreed(project, "chunk-01", run_id) == agreed(project, "chunk-01", whole)


def test_a_reader_that_was_cut_off_starts_in_a_fresh_sandbox_and_meets_nothing_that_was_written_before(project, box):
    path = project_with(project, text=ROOM)

    def half(root, command):
        (root / "answers").mkdir(exist_ok=True)
        (root / "answers" / "case-1.json").write_text('"MARKER"')
        return overspends(project, "chunk-01-1")(root, command)
    box.rounds += [answers({"case-1": '"KEPT"', "case-2": "2"}), half]
    start(path, box)
    seen = []

    def looks(root, command):
        seen.extend(p.read_text() for p in root.rglob("*") if p.is_file())
        return answers({"case-1": '"KEPT"', "case-2": "2"})(root, command)
    box.rounds += [looks]
    assert resume(path, box, "chunk-01-1", usd=4.0)[0] == "passed"
    assert seen and "MARKER" not in "".join(seen) and "KEPT" not in "".join(seen)
    held = "".join(p.read_text() for p in (project / ".airlock" / "runs" / "chunk-01-1").rglob("*.json"))
    assert "KEPT" in held and "MARKER" not in held   # and nothing it wrote was taken out


def test_a_reader_that_finished_is_kept_when_the_one_beside_it_was_lost_and_started_again_first(project, box):
    """The fresh start of one reader is its own: the other's finished work is still done."""
    path = project_with(project, text=ROOM)

    def crashes_late(root, command):
        def lines():
            until(lambda: closed(project, "chunk-01-1"), "read-1 did not finish")
            yield b"not json\n"
        return lines(), Ran(1, b"", b"boom")
    box.rounds += [answers(BOTH), crashes_late, overspends(project, "chunk-01-1")]
    assert start(path, box)[1] == "failed"
    box.rounds += [answers(BOTH)]
    assert resume(path, box, "chunk-01-1", usd=5.0)[0] == "passed" and len(box.opened) == 4


def test_a_pool_that_stopped_keeps_its_checkers_lists_and_its_finished_reader(project, box):
    text = RECHECK.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00,")
    assert text != RECHECK
    path = one_agreed_then_edited(project, box, text=text)
    box.rounds += [checker(["case-1"])]
    from test_agreement_scenarios import AGREED
    both = {f"{chunk}/{case}": value for chunk in CHUNKS for case, value in AGREED.items()}
    box.rounds += [answers(both), overspends(project, "pool-1")]
    before = len(box.opened)
    assert start(path, box)[1] == "failed"
    box.rounds += [answers(both)]
    assert resume(path, box, "pool-1", usd=5.0)[0] == "passed"
    roles = [each["role"] for each in box.opened[before:]]
    assert roles == ["checker", "reader", "reader", "reader"]
    assert box.opened[-1]["cases"] == box.opened[-2]["cases"]
    assert started_again(project, "pool-1")["chunks"] == list(CHUNKS)


def started_again(project, run_id):
    return [each for each in bodies(project, run_id, "run_started") if each["resumed"]][-1]


@pytest.mark.parametrize("what, words", [
    ("spec", "the specification"), ("cases", "the cases"), ("format", "the answer format"),
    ("models", "the readers' models")])
def test_a_run_is_not_resumed_once_what_its_readers_were_given_has_changed(project, box, what, words):
    path, run_id = stopped_at_its_limit(project, box)
    if what == "spec":
        (project / "spec" / "SPEC.md").write_text("Another rule.\n")
    elif what == "cases":
        next((project / "cases" / "chunk-01").iterdir()).write_text("another input\n")
    elif what == "format":
        found = [p for p in project.rglob("*.schema.json") if ".airlock" not in p.parts]
        found[0].write_text('{"type": ["number", "string", "object"]}')
    else:
        path.write_text(path.read_text().replace("claude-opus-5-5}", "claude-haiku-5-5}"))
    opened = len(box.opened)
    with pytest.raises(control.CannotStart, match=words):
        resume(path, box, run_id, usd=4.0)
    assert len(box.opened) == opened and bodies(project, run_id, "allowed") == []


def test_a_run_whose_limit_is_spent_is_resumed_only_with_a_new_one_that_the_lane_can_hold(project, box):
    path, run_id = stopped_at_its_limit(project, box)
    for usd, words in ((None, "--usd N"), (2.0, "must be above"), (2.5, "must be above"), (6.5, "hard_usd, \\$6.00"),
                       (float("nan"), "must be above"), (float("inf"), "must be above")):
        with pytest.raises(control.CannotStart, match=words):
            resume(path, box, run_id, usd=usd)
    assert bodies(project, run_id, "allowed") == [] and len(box.opened) == 2


def test_a_run_a_usage_limit_stopped_is_resumed_under_the_limit_it_had(project, box):
    path = project_with(project, text=ROOM)

    def refused(root, command):
        def lines():
            until(lambda: closed(project, "chunk-01-1"), "read-1 did not finish")
            said = [json.loads(each) for each in says(cost=0.20)]
            said[-1].update(is_error=True, api_error_status=429)
            yield from (json.dumps(each).encode() + b"\n" for each in said)
        return lines(), Ran(1, b"", b"")
    box.rounds += [answers(BOTH), refused]
    assert start(path, box)[1] == "stopped"
    box.rounds += [answers(BOTH)]
    assert resume(path, box, "chunk-01-1") == ("passed", "") and len(box.opened) == 3


def test_a_run_that_passed_or_was_handed_back_is_not_resumed(project, box):
    path = project_with(project, text=ROOM)
    box.rounds += [answers(BOTH), answers(BOTH)]
    start(path, box)
    with pytest.raises(control.CannotStart, match="has ended: passed") as said:
        resume(path, box, "chunk-01-1", usd=4.0)
    assert said.value.code == "run_ended"
    box.rounds += [answers(BOTH), answers({**BOTH, "case-2": "3"})]
    assert start(path, box, chunk="chunk-01")[1] == "failed"
    with pytest.raises(control.CannotStart, match="airlock feedback chunk-01-2"):
        resume(path, box, "chunk-01-2", usd=4.0)


def test_a_run_an_older_airlock_made_is_not_resumed_since_it_did_not_record_what_it_was_given(project, box, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(agreement, "_inputs", lambda lane, chunks: {})
        path, run_id = stopped_at_its_limit(project, box)
    with pytest.raises(control.CannotStart, match="older airlock"):
        resume(path, box, run_id, usd=4.0)
    assert "airlock resume" not in status(project, run_id)


def test_a_ticket_s_run_takes_no_usd(project, box):
    path = project_with(project, text=ROOM)
    ledger = Ledger(control.made_home(control.lanes.load(path)) / "ledger.db")
    run_id = ledger.new_run("T-001", "toy", "h")
    ledger.close()
    with pytest.raises(control.CannotStart, match="agreement lane's run"):
        resume(path, box, run_id, usd=4.0)


def test_a_run_killed_with_both_readers_at_work_is_resumed_and_what_they_spent_is_counted(project, box):
    path = project_with(project, text=ROOM)
    met = threading.Barrier(2)

    def works(root, command):
        def lines():
            yield spending(0.30)
            met.wait(10)
            until(lambda: root.name in box.ended, "nobody stopped the reader")
        return lines(), Ran(-9, b"", b"")

    def interrupts(root, command):
        import _thread
        threading.Timer(0.2, _thread.interrupt_main).start()
        return works(root, command)
    box.rounds += [works, interrupts]
    with pytest.raises(KeyboardInterrupt):
        start(path, box)
    # As a kill leaves it: the stages began, their workers spent, and nothing more was written.
    home = project / ".airlock"
    kept = [each for each in events(project, "chunk-01-1") if each.kind not in ("stage_finished", "run_closed")]
    (home / "ledger.db").unlink()
    for beside in home.glob("ledger.db-*"):
        beside.unlink()
    ledger = Ledger(home / "ledger.db")
    assert ledger.new_run("chunk-01", "agree-tests", "h") == "chunk-01-1"
    for each in kept:
        ledger.add("chunk-01-1", each.kind, each.body)
    ledger.close()
    box.rounds += [answers(BOTH), answers(BOTH)]
    assert resume(path, box, "chunk-01-1") == ("passed", "")
    killed = [each for each in bodies(project, "chunk-01-1", "stage_finished") if each.get("ended_by") == "killed"]
    assert sorted(each["stage"] for each in killed) == ["read-1", "read-2"]
    assert [each["cost_usd"] for each in killed] == [pytest.approx(0.30, abs=0.01)] * 2


def test_a_resumed_round_after_feedback_keeps_only_that_round_s_work(project, box):
    from engine_helpers import spec_checkout
    path = project_with(project, text=ROOM)
    spec_checkout(project / "spec")
    box.rounds += [answers(BOTH), answers({**BOTH, "case-2": "3"})]
    assert start(path, box)[1] == "failed"
    edit_spec(project / "spec", "Case two is 2.")
    note = project.parent / "note.md"
    note.write_text("The second rule says which number.\n")

    def second(root, command):
        def lines():
            until(lambda: len([each for each in bodies(project, "chunk-01-1", "stage_finished")
                               if each["stage"] == "read-1" and each["signal"] == "done"]) == 2, "read-1 did not finish")
            yield spending(2.10)
        return lines(), Ran(-9, b"", b"")
    box.rounds += [answers(BOTH), second]
    assert control.feedback(path, "chunk-01-1", note, services=given(box))[0] == "failed"
    box.rounds += [answers(BOTH)]
    assert resume(path, box, "chunk-01-1", usd=5.0) == ("passed", "") and len(box.opened) == 5
    assert agreed(project, "chunk-01", "chunk-01-1")["answers"] == {"case-1": 1, "case-2": 2}


# Nearly at the limit, and more allowed.

def waits_for(project, run_id, spends, then):
    """A reader that spends, then waits for the word that the run is near its limit before it goes on."""
    def act(root, command):
        made, last = answers(BOTH, cost=0.10)(root, command)

        def lines():
            yield spending(spends)
            until(lambda: bodies(project, run_id, "limit_near"), "the run did not say it was near its limit")
            then()
            yield spending(0.60)
            yield from made
        return lines(), last
    return act


def test_the_owner_is_told_once_at_four_fifths_of_the_limit_what_is_left_and_how_to_allow_more(project, box, monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    path = project_with(project, text=ROOM)
    box.rounds += [waits_for(project, "chunk-01-1", 1.65, lambda: time.sleep(0.05)), answers(BOTH)]
    start(path, box)
    (said,) = bodies(project, "chunk-01-1", "limit_near")
    assert 1.6 <= said["spent_usd"] < 2.0
    assert (said["limit_usd"], said["most_usd"], said["cases_left"]) == (2.0, 6.0, 2)
    line = next(watch.event_line(each) for each in events(project, "chunk-01-1") if each.kind == "limit_near")
    assert "of $2.00 spent, 2 cases still to agree" in line and "airlock allow" in line


def test_the_owner_is_told_by_the_line_that_passes_four_fifths_and_not_only_at_the_next_tick(project, box):
    """The reader beside it has finished, and its own next tick is 30 seconds away."""
    path = project_with(project, text=ROOM)
    act = waits_for(project, "chunk-01-1", 1.65, lambda: None)

    def alone(root, command):
        made, last = act(root, command)

        def lines():
            until(lambda: closed(project, "chunk-01-1", "read-2"), "read-2 did not finish")
            yield from made
        return lines(), last
    box.rounds += [alone, answers(BOTH)]
    start(path, box)
    (said,) = bodies(project, "chunk-01-1", "limit_near")
    assert 1.6 <= said["spent_usd"] < 2.0


def test_the_owner_is_told_too_when_one_line_passes_four_fifths_and_the_limit_at_once(project, box):
    path, run_id = stopped_at_its_limit(project, box)
    (said,) = bodies(project, run_id, "limit_near")
    assert said["spent_usd"] >= said["limit_usd"] == 2.0


def test_a_limit_raised_while_the_run_goes_is_used_by_the_worker_at_work(project, box, monkeypatch, capsys):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    path = project_with(project, text=ROOM)
    codes = []

    def allows():
        codes.append(cli.main(["allow", "--lanes", str(path), "chunk-01-1", "--usd", "4"]))
    # It spends $2.25 of what was a $2.00 limit.
    box.rounds += [waits_for(project, "chunk-01-1", 1.65, allows), answers(BOTH)]
    monkeypatch.setattr(cli.signal, "signal", lambda *args: None)   # a reader's thread is not the main one
    assert start(path, box)[1:] == ("passed", "") and codes == [0] and box.ended == []
    assert bodies(project, "chunk-01-1", "allowed") == [{"usd": 4.0}]
    assert "may now spend $4.00 in all; it was $2.00" in capsys.readouterr().out


def test_a_limit_is_never_raised_above_the_lane_s_hard_usd_nor_lowered(project, box, monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    path = project_with(project, text=ROOM)
    refused = []

    def tries():
        for usd in (6.01, 2.0, 1.0, float("nan")):
            with pytest.raises(control.CannotStart) as said:
                control.allow(path, "chunk-01-1", usd)
            refused.append(str(said.value))
    box.rounds += [waits_for(project, "chunk-01-1", 1.65, tries), answers(BOTH)]
    assert start(path, box)[1] == "failed"   # nothing was raised, so the limit held
    assert len(refused) == 4 and "hard_usd, $6.00" in refused[0] and all("must be above" in each for each in refused[1:])
    assert bodies(project, "chunk-01-1", "allowed") == []


def test_only_a_run_that_is_going_is_allowed_more(project, box):
    path, run_id = stopped_at_its_limit(project, box)
    with pytest.raises(control.CannotStart, match=f"airlock resume {run_id} --usd N"):
        control.allow(path, run_id, 4.0)
    with pytest.raises(control.CannotStart) as said:
        control.allow(path, "chunk-09-1", 4.0)
    assert said.value.code == "no_such_run"


def test_the_notification_near_the_limit_holds_figures_and_the_command_and_nothing_else():
    link = "sha256:" + "0" * 64
    near = Event(4, "2026-12-23T08:00:00+00:00", "limit_near", {
        "spent_usd": 4.02, "limit_usd": 5.0, "most_usd": 7.5, "cases_left": 137, "case": "case-1"}, link)
    made = view.limit_near(view.RunFacts("chunk-01-1", "chunk-01", "agree-tests", None), near, [near])
    assert set(made) == view.FIELDS["limit_near"] and "case-1" not in json.dumps(made)
    assert (made["spent_usd"], made["limit_usd"], made["most_usd"], made["cases_left"]) == (4.02, 5.0, 7.5, 137)
    assert made["allow"] == "airlock allow chunk-01-1 --usd N"


# What the owner is told of a run that stopped.

def status(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return report.status_text(ledger.run(run_id), ledger.events(run_id), running=False)
    finally:
        ledger.close()


def test_status_says_how_to_carry_on_a_run_that_reached_its_limit(project, box):
    _, run_id = stopped_at_its_limit(project, box)
    assert f"airlock resume {run_id} --usd N" in status(project, run_id)


def test_the_cost_of_a_resumed_metered_run_is_what_the_meter_booked(project, box, monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    text = METERED.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00,")
    path, meter = project_with(project, text=text), FakeMeter()

    def booked(usd, then):
        def act(root, command):
            meter.each[root.name] = usd
            return then(root, command)
        return act

    def over(root, command):
        def lines():
            until(lambda: closed(project, "chunk-01-1"), "read-1 did not finish")
            yield call(1, 0.01)
            meter.each[root.name] = 1.60
            until(lambda: root.name in box.ended, "nobody stopped the reader")
        return lines(), Ran(-9, b"", b"")
    box.rounds += [booked(0.50, answers(BOTH, cost=0.10)), over]
    assert start(path, box, meter)[1] == "failed"
    box.rounds += [booked(0.70, answers(BOTH, cost=0.10))]
    assert resume(path, box, "chunk-01-1", usd=4.0, meter=meter)[0] == "passed"
    spent = sum(each["cost_usd"] for each in bodies(project, "chunk-01-1", "stage_finished"))
    # The cent is the call the reader was in when it was stopped, which this meter never books.
    assert sum(meter.each.values()) == pytest.approx(2.80) and spent == pytest.approx(2.81, abs=0.001)


def test_what_the_meter_booked_after_a_run_stopped_is_counted_before_it_is_resumed(project, box):
    """As a run that an engine closed too soon left it: the ledger has less than the meter."""
    text = METERED.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, hard_usd: 6.00,")
    path, meter = project_with(project, text=text), FakeMeter()
    box.rounds += [answers(BOTH, cost=0.50), overspends(project, "chunk-01-1")]
    assert start(path, box, meter)[1] == "failed"
    held = sum(each["cost_usd"] for each in bodies(project, "chunk-01-1", "stage_finished"))
    meter.usd = held + 0.61
    for _ in range(2):   # refused both times, and counted once
        with pytest.raises(control.CannotStart, match=r"has spent \$3\.2"):
            resume(path, box, "chunk-01-1", meter=meter)
    late = [each for each in bodies(project, "chunk-01-1", "stage_finished") if each.get("ended_by") == "booked_late"]
    assert [each["cost_usd"] for each in late] == [pytest.approx(0.61)]
    with pytest.raises(control.CannotStart, match=r"above \$3\.2"):
        resume(path, box, "chunk-01-1", usd=3.0, meter=meter)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        assert report.summarise(ledger.events("chunk-01-1")).cost_usd == pytest.approx(held + 0.61)
    finally:
        ledger.close()
