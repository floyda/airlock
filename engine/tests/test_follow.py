"""`airlock run` follows a lane: it waits, with no model, for the pull request to be merged or closed or for a limit to
pass, and starts the next piece of work, until something needs a person (airlock-lab design note
2026-12-21-airlock-follow-design.md)."""
import json
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from airlock_engine import cli, control, follow, forge, lanes, serve, view
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_sandbox.session import Ran
from engine_helpers import LANES, TICKET, FakeMeter, FakeSandboxes, answers, commits, once_both_are_open, reviewed
from test_agreement_scenarios import AGREED, project_with
from test_notify import RECORD, hook, received
from test_pooled_reading import CHUNKS, SPLIT, pooled

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}
HOUR = 3600


class Time:
    """A clock that moves only when the follower sleeps, and does what a test planned once its moment has come."""

    def __init__(self) -> None:
        self.start = self.now = 1_700_000_000.0
        self.plans: list[tuple[float, object]] = []

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        due = [each for each in self.plans if self.now - self.start >= each[0]]
        self.plans = [each for each in self.plans if each not in due]
        for _, act in due:
            act()

    def after(self, seconds: float, act) -> None:
        self.plans.append((seconds, act))

    @property
    def waited(self) -> float:
        return self.now - self.start


@pytest.fixture
def clock(monkeypatch):
    made = Time()
    monkeypatch.setattr(follow, "clock", lambda: made.now)
    monkeypatch.setattr(follow, "sleep", made.sleep)
    return made


@pytest.fixture
def box(tmp_path, monkeypatch):
    made = FakeSandboxes(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=made, forge=forge.Local(sleep=lambda seconds: None),
                                                  meter=FakeMeter()))
    return made


@pytest.fixture
def airlock(project, capsys):
    def call(command: str, *args: str) -> tuple[int, str, str]:
        code = cli.main([command, "--lanes", str(project / "lanes.yaml"), *args])
        said = capsys.readouterr()
        return code, said.out, said.err
    return call


def tickets(project, *numbers) -> None:
    for number in numbers:
        (project / "tickets" / f"T-00{number}.md").write_text(TICKET.replace("T-001", f"T-00{number}"))


def passes(box, times: int = 1) -> None:
    for number in range(times):
        box.rounds.append(commits(f"thing{len(box.rounds)}.py"))
        box.cards.append(MET)


def review(project, run_id, state="merged"):
    return lambda: reviewed(project / "origin.git", f"ticket/{run_id}", state)


def runs(project) -> list[str]:
    path = project / ".airlock" / "ledger.db"
    if not path.is_file():
        return []
    ledger = Ledger(path, readonly=True)
    try:
        return [each.run_id for each in ledger.runs()]
    finally:
        ledger.close()


def telling(project) -> Path:
    """The lane file, as it is, with a receiver that keeps each notification."""
    hook(project, RECORD)
    file = project.parent / "received.jsonl"
    lane_file = project / "lanes.yaml"
    lane_file.write_text(f"notify: {{command: [notify/hook, '{file}']}}\n" + lane_file.read_text())
    return file


def told(file) -> list[tuple]:
    """The follower's own notifications, as (what, why, run)."""
    return [(each["kind"], each.get("waiting_for") or each.get("reason"), each["run_id"])
            for each in received(file) if each["kind"].startswith("follow_")]


def limited():
    """A worker whose model's host says the usage limit is reached."""
    line = json.dumps({"type": "result", "is_error": True, "api_error_status": 429}).encode() + b"\n"
    return lambda repo, command: ([line], Ran(1, b"", b""))


def capped():
    """A worker the meter refuses part way, since the day's limit has been reached."""
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": "daily_cap_exceeded"})
    line = json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"

    def act(repo, command):
        cli.SERVICES.meter.today = cli.SERVICES.meter.daily = 40.0
        return [line], Ran(1, b"", b"")
    return act


# Following, and one run.

def test_a_follower_waits_while_the_pull_request_is_open_and_starts_the_next_ticket_once_it_is_merged(
        airlock, project, box, clock):
    tickets(project, 2)
    passes(box, 2)
    seen = []
    clock.after(10 * 60 - 1, lambda: seen.append(runs(project)))
    clock.after(10 * 60, review(project, "T-001-1"))
    code, out, err = airlock("run", "--lane", "toy")
    assert seen == [["T-001-1"]]                       # nothing was started while it was open
    assert runs(project) == ["T-001-1", "T-002-1"] and 10 * 60 <= clock.waited <= 11 * 60 + 1
    assert code == 0 and err == ""                     # no ticket was left
    assert "following toy: waiting for the pull request of T-001-1 to be merged or closed, for at most 24 hours" in out
    assert out.splitlines()[-1] == "stopped following toy: no_ticket_waiting"


def test_a_closed_pull_request_lets_the_next_ticket_start_too(airlock, project, box, clock):
    tickets(project, 2)
    passes(box, 2)
    clock.after(60, review(project, "T-001-1", "closed"))
    assert airlock("run", "--lane", "toy")[0] == 0 and runs(project) == ["T-001-1", "T-002-1"]


def test_once_or_a_named_ticket_is_one_run_with_today_s_exit_status(airlock, project, box, clock):
    tickets(project, 2)
    passes(box, 2)
    assert airlock("run", "--lane", "toy", "--once", "--quiet") == (0, "T-001-1: passed\n", "")
    code, out, err = airlock("run", "--lane", "toy", "--once")
    assert code == 2 and "its pull request is still open" in err
    review(project, "T-001-1")()
    assert airlock("run", "--lane", "toy", "T-002", "--quiet") == (0, "T-002-1: passed\n", "")
    code, out, err = airlock("run", "--lane", "toy", "--once")
    assert code == 2 and "no ticket is waiting" in err
    assert clock.waited == 0


def test_a_follower_started_while_a_passed_run_waits_for_review_picks_up_there(airlock, project, box, clock):
    tickets(project, 2)
    passes(box, 2)
    airlock("run", "--lane", "toy", "--once")
    clock.after(60, review(project, "T-001-1"))
    assert airlock("run", "--lane", "toy")[0] == 0 and runs(project) == ["T-001-1", "T-002-1"]


def test_with_no_ticket_left_a_follower_ends_at_once_even_while_the_daily_limit_is_reached(
        airlock, project, box, clock):
    metered(project)
    passes(box)
    assert airlock("run", "--lane", "toy")[0] == 0
    cli.SERVICES.meter.today, cli.SERVICES.meter.daily = 41.0, 40.0
    assert airlock("run", "--lane", "toy")[0] == 0 and clock.waited == 0


# What needs a person ends it.

def test_a_failed_run_ends_the_follower_and_nothing_else_is_started(airlock, project, box, clock):
    tickets(project, 2)
    file = telling(project)
    box.rounds += [commits(f"thing{n}.py") for n in range(3)]
    box.cards += [HALF] * 3
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 1 and runs(project) == ["T-001-1"] and clock.waited == 0
    assert told(file) == [("follow_ended", "failed", "T-001-1")]


def test_a_handed_back_run_ends_the_follower_with_that_reason(airlock, project, box, clock):
    tickets(project, 2)
    lane_file = project / "lanes.yaml"
    lane_file.write_text(LANES.replace("exhausted: [{fail:", "exhausted: [{stage: hand_back}, {fail:"))
    file = telling(project)
    box.rounds += [commits(f"thing{n}.py") for n in range(3)]
    box.cards += [HALF] * 3
    assert airlock("run", "--lane", "toy")[0] == 1
    assert told(file) == [("follow_ended", "handed_back", "T-001-1")] and runs(project) == ["T-001-1"]
    # Started again, it does not wait for a review: the owner's answer comes first.
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 2 and "was handed back as T-001-1" in err and clock.waited == 0


def test_a_run_stopped_by_a_fault_ends_the_follower(airlock, project, box, clock):
    tickets(project, 2)
    file = telling(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append({"AC-01": "met", "AC-02": "untestable"})
    assert airlock("run", "--lane", "toy")[0] == 2
    assert told(file) == [("follow_ended", "stopped", "T-001-1")] and runs(project) == ["T-001-1"]


def test_a_first_start_that_is_refused_is_a_refusal_as_it_always_was(airlock, project, box, clock):
    file = telling(project)
    (project / "holdouts" / "airlock.yaml").unlink()
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 2 and err and runs(project) == []
    assert [each["kind"] for each in received(file)] == ["run_refused"]


def test_a_later_start_that_is_refused_ends_the_follower_and_exits_2(airlock, project, box, clock):
    tickets(project, 2)
    file = telling(project)
    passes(box)
    clock.after(60, lambda: (review(project, "T-001-1")(), (project / "holdouts" / "airlock.yaml").unlink()))
    assert airlock("run", "--lane", "toy")[0] == 2
    assert told(file) == [("follow_waiting", "merge", "T-001-1"), ("follow_ended", "stopped", "T-001-1")]
    assert [each["reason"] for each in received(file) if each["kind"] == "run_refused"] == ["lane_file"]


# The forge.

def test_a_ledger_changed_while_a_follower_waits_ends_it_and_starts_nothing(airlock, project, box, clock):
    tickets(project, 2)
    passes(box, 2)

    def changed_then_merged():
        db = sqlite3.connect(project / ".airlock" / "ledger.db")
        db.execute("UPDATE runs SET created_at = '2026-01-01T00:00:00+00:00'")
        db.commit()
        db.close()
        review(project, "T-001-1")()

    clock.after(60, changed_then_merged)
    code, _, err = airlock("run", "--lane", "toy", "--quiet")
    assert code == 2 and "run T-001-1 was changed" in err and runs(project) == ["T-001-1"]


def test_a_follower_that_has_waited_its_lane_s_hours_ends_with_waited_too_long(airlock, project, box, clock):
    tickets(project, 2)
    lane_file = project / "lanes.yaml"
    lane_file.write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, follow_hours: 1}"))
    file = telling(project)
    passes(box)
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 0 and "waited 1 hour (budgets.follow_hours)" in err   # the last run passed
    assert HOUR <= clock.waited <= HOUR + 60 and runs(project) == ["T-001-1"]
    assert told(file)[-1] == ("follow_ended", "waited_too_long", "T-001-1")


@pytest.mark.parametrize("hours, taken", [(0, False), (1, True), (168, True), (169, False)])
def test_follow_hours_outside_1_to_168_is_refused(project, hours, taken):
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", f"stage_minutes: 30, follow_hours: {hours}}}"))
    if taken:
        assert lanes.load(project / "lanes.yaml").lanes["toy"].budgets.follow_hours == hours
    else:
        with pytest.raises(lanes.LaneError, match="follow_hours"):
            lanes.load(project / "lanes.yaml")


def test_follow_hours_is_24_when_left_out(project):
    assert lanes.load(project / "lanes.yaml").lanes["toy"].budgets.follow_hours == 24


def silent(monkeypatch, looks: int):
    """The forge leaves that many looks unanswered."""
    left = [looks]
    asks = forge.Local.pr_state

    def pr_state(self, name, branch):
        if left[0]:
            left[0] -= 1
            raise forge.Unreachable("no route to host")
        return asks(self, name, branch)
    monkeypatch.setattr(forge.Local, "pr_state", pr_state)


def test_a_forge_that_does_not_answer_for_a_while_is_asked_again(airlock, project, box, clock, monkeypatch):
    tickets(project, 2)
    passes(box, 2)
    clock.after(30, lambda: silent(monkeypatch, 40))
    clock.after(31, review(project, "T-001-1"))
    assert airlock("run", "--lane", "toy")[0] == 0 and runs(project) == ["T-001-1", "T-002-1"]
    assert clock.waited > 40 * 60


def test_a_forge_that_never_answers_ends_the_follower_after_an_hour_of_looks(
        airlock, project, box, clock, monkeypatch):
    tickets(project, 2)
    file = telling(project)
    passes(box)
    clock.after(30, lambda: silent(monkeypatch, 10_000))
    code, out, err = airlock("run", "--lane", "toy")
    assert "could not be asked" in err and clock.waited == 60 * 60
    assert told(file)[-1] == ("follow_ended", "forge_unreachable", "T-001-1")


def test_only_the_runs_that_hold_the_lane_are_asked_about_while_waiting(airlock, project, box, clock, monkeypatch):
    tickets(project, 2, 3)
    passes(box, 2)
    airlock("run", "--lane", "toy", "--once")
    review(project, "T-001-1")()
    airlock("run", "--lane", "toy", "--once")
    asked = []
    asks = forge.Local.pr_state
    monkeypatch.setattr(forge.Local, "pr_state", lambda self, name, branch: asked.append(branch) or asks(self, name, branch))
    clock.after(5 * 60 + 1, lambda: follow.stop(project / "lanes.yaml", "toy"))
    airlock("run", "--lane", "toy")
    assert asked.count("ticket/T-001-1") == 1 and asked.count("ticket/T-002-1") == 6


# Limits.

def metered(project) -> None:
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))


def test_a_run_stopped_by_the_daily_limit_is_resumed_once_the_day_turns(airlock, project, box, clock, monkeypatch):
    metered(project)
    file = telling(project)
    meter = cli.SERVICES.meter
    box.rounds += [capped(), commits("thing.py")]
    box.cards.append(MET)
    day = ["2026-12-05"]
    says = meter.status
    monkeypatch.setattr(meter, "status", lambda: {**says(), "day": day[0]})
    clock.after(5 * HOUR, lambda: (day.__setitem__(0, "2026-12-06"), setattr(meter, "today", 0.0)))
    code, out, err = airlock("run", "--lane", "toy", "--quiet")
    assert code == 0 and [line.split(":")[1].strip() for line in out.splitlines()[:2]] == ["stopped", "passed"]
    assert runs(project) == ["T-001-1"] and 5 * HOUR <= clock.waited <= 5 * HOUR + 61
    assert told(file) == [("follow_waiting", "meter_day", "T-001-1"), ("follow_ended", "no_ticket_waiting", "T-001-1")]


def test_a_daily_limit_reached_before_the_first_run_is_waited_for_until_the_owner_raises_it(airlock, project, box, clock):
    metered(project)
    meter = cli.SERVICES.meter
    meter.today, meter.daily = 40.0, 40.0
    passes(box)
    clock.after(600, lambda: setattr(meter, "daily", 60.0))
    assert airlock("run", "--lane", "toy")[0] == 0 and clock.waited < 700


def test_a_meter_that_does_not_answer_for_a_day_ends_the_wait(airlock, project, box, clock, monkeypatch):
    metered(project)
    monkeypatch.setattr(follow, "STEP_S", 60)
    box.rounds.append(capped())
    clock.after(60, lambda: setattr(cli.SERVICES.meter, "down", True))
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 2 and "waited 25 hours for the meter's day to turn" in err


def test_a_run_stopped_by_the_usage_limit_is_resumed_after_half_an_hour(airlock, project, box, clock):
    box.rounds += [limited(), commits("thing.py")]
    box.cards.append(MET)
    assert airlock("run", "--lane", "toy")[0] == 0
    assert runs(project) == ["T-001-1"] and clock.waited == 30 * 60


def test_the_follower_ends_after_twelve_waits_in_a_row_for_the_usage_limit(airlock, project, box, clock):
    file = telling(project)
    box.rounds += [limited()] * 13
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 2 and "waited 12 times in a row" in err and "`airlock resume T-001-1` carries it on" in err
    assert clock.waited == 12 * 30 * 60 and box.rounds == []
    # Told once that it waits, not every half hour.
    assert told(file) == [("follow_waiting", "usage_limit", "T-001-1"), ("follow_ended", "stopped", "T-001-1")]


def test_a_run_the_owner_resumed_while_the_follower_waited_is_not_resumed_again(airlock, project, box, clock):
    box.rounds += [limited(), commits("thing.py")]
    box.cards.append(MET)
    clock.after(60, lambda: control.resume(project / "lanes.yaml", "T-001-1", services=cli.SERVICES))
    assert airlock("run", "--lane", "toy")[0] == 0 and box.rounds == []


# Stopping it.

def test_airlock_stop_ends_a_waiting_follower_at_once(airlock, project, box, clock, capsys):
    tickets(project, 2)
    file = telling(project)
    passes(box)
    found = []
    clock.after(90, lambda: found.append(cli.main(["stop", "--lanes", str(project / "lanes.yaml"), "--lane", "toy"])))
    code, out, err = airlock("run", "--lane", "toy")
    assert found == [0] and code == 0 and clock.waited <= 92 and runs(project) == ["T-001-1"]
    assert "asked the `airlock run` following lane toy to end" in out
    assert told(file)[-1] == ("follow_ended", "asked_to_stop", "T-001-1")
    assert not [p.name for p in (project / ".airlock").iterdir() if "stop-follow" in p.name or p.suffix == ".json"]


def stops(project, then, now=False):
    """A worker that has the follower asked to stop while it works."""
    def act(repo, command):
        assert follow.stop(project / "lanes.yaml", "toy", now=now)
        return then(repo, command)
    return act


def test_airlock_stop_lets_the_run_in_flight_end_first(airlock, project, box, clock):
    tickets(project, 2)
    box.rounds.append(stops(project, commits("thing.py")))
    box.cards.append(MET)
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 0 and "T-001-1: passed" in out and runs(project) == ["T-001-1"] and clock.waited == 0


def test_airlock_stop_now_ends_the_run_in_flight_too_and_resume_carries_it_on(airlock, project, box, clock):
    file = telling(project)

    def waits(repo, command):
        threading.Event().wait(20)
        raise AssertionError("the run was not interrupted")
    box.rounds.append(stops(project, waits, now=True))
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 0 and "T-001-1 was stopped part way; `airlock resume T-001-1` carries it on" in out
    assert box.alive == set() and told(file) == [("follow_ended", "asked_to_stop", "T-001-1")]
    passes(box)
    assert airlock("resume", "T-001-1", "--quiet") == (0, "T-001-1: passed\n", "")


def test_airlock_stop_with_no_follower_says_so_and_leaves_nothing_to_stop_a_later_one(airlock, project, box, clock):
    code, out, err = airlock("stop", "--lane", "toy")
    assert code == 2 and "no `airlock run` is following lane toy" in err and not (project / ".airlock").exists()
    passes(box)
    assert airlock("run", "--lane", "toy")[0] == 0 and runs(project) == ["T-001-1"]


def test_ctrl_c_while_waiting_ends_the_follower_and_says_nothing_of_resuming(airlock, project, box, clock):
    tickets(project, 2)
    passes(box)

    def interrupt():
        raise KeyboardInterrupt
    clock.after(60, interrupt)
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 0 and "resume" not in out + err and out.splitlines()[-1] == "stopped following toy: asked_to_stop"


def test_ctrl_c_in_a_run_closes_it_as_today(airlock, project, box, clock):
    def interrupted(repo, command):
        raise KeyboardInterrupt
    box.rounds.append(interrupted)
    code, out, err = airlock("run", "--lane", "toy")
    assert code == 2 and "carry on with `airlock resume`" in err and box.alive == set()


def test_a_hang_up_that_nohup_has_ignored_stays_ignored():
    script = ("import os, signal\nfrom airlock_engine import cli\nsignal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
              "cli._main = lambda args: os.kill(os.getpid(), signal.SIGHUP) or print('still here') or 0\n"
              "raise SystemExit(cli.main(['list']))\n")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout) == (0, "still here\n")


# One at a time.

def test_any_other_run_on_a_lane_being_followed_is_refused(airlock, project, box, clock):
    tickets(project, 2)
    passes(box)
    codes = []

    def others():
        for extra in ([], ["--once"], ["T-002"]):
            codes.append(cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", *extra]))
        with pytest.raises(control.CannotStart) as caught:
            control.start(project / "lanes.yaml", "toy", services=cli.SERVICES)
        codes.append(caught.value.code)
        assert follow.stop(project / "lanes.yaml", "toy")
    clock.after(60, others)
    code, out, err = airlock("run", "--lane", "toy")
    assert codes == [2, 2, 2, "run_still_going"] and code == 0 and runs(project) == ["T-001-1"]
    assert err.count("lane toy is being followed by another `airlock run`") == 3
    assert "airlock stop --lanes" in err


def test_a_lane_whose_name_is_no_file_name_is_followed_and_stopped(project, box, clock):
    (project / "lanes.yaml").write_text(LANES.replace("  toy:\n", "  a/b c:\n"))
    tickets(project, 2)
    passes(box)
    clock.after(60, lambda: follow.stop(project / "lanes.yaml", "a/b c"))
    assert cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "a/b c"]) == 0 and clock.waited < 65


# An agreement lane.

def test_an_agreement_lane_s_follower_agrees_every_chunk_and_then_ends(airlock, project, box, clock):
    project_with(project, chunks=CHUNKS)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS)]
    code, out, err = airlock("run", "--lane", "agree-tests")
    assert code == 0 and runs(project) == ["pool-1"] and clock.waited == 0


def test_a_chunk_that_comes_while_the_pool_is_read_is_agreed_next(airlock, project, box, clock):
    project_with(project, chunks=CHUNKS[:2])

    def adds(root, command):
        project_with_more(project)
        return pooled(CHUNKS[:2])(root, command)
    box.rounds += [pooled(CHUNKS[:2]), adds, answers(AGREED), answers(AGREED)]
    assert airlock("run", "--lane", "agree-tests")[0] == 0
    assert runs(project) == ["pool-1", "chunk-03-1"]


def project_with_more(project):
    folder = project / "cases" / "chunk-03"
    folder.mkdir()
    for case in (project / "cases" / "chunk-01").iterdir():
        (folder / case.name).write_bytes(case.read_bytes())


def test_a_pool_that_is_handed_back_ends_the_follower(airlock, project, box, clock):
    project_with(project, chunks=CHUNKS)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT)]
    code, out, err = airlock("run", "--lane", "agree-tests")
    assert code == 1 and runs(project) == ["pool-1"]
    assert out.splitlines()[-1] == "stopped following agree-tests: handed_back"


def test_an_agreement_run_stopped_by_the_usage_limit_is_carried_on_once_it_has_passed(airlock, project, box, clock):
    project_with(project)
    box.rounds += [once_both_are_open(box, limited()), None, answers(AGREED), answers(AGREED)]
    assert airlock("run", "--lane", "agree-tests")[0] == 0
    assert runs(project) == ["chunk-01-1"] and clock.waited == 30 * 60


def test_an_agreement_run_whose_specification_changed_during_the_wait_has_its_chunks_read_again(
        airlock, project, box, clock):
    project_with(project)
    clock.after(60, lambda: (project / "spec" / "SPEC.md").write_text("Another rule.\n"))
    box.rounds += [once_both_are_open(box, limited()), None, answers(AGREED), answers(AGREED)]
    assert airlock("run", "--lane", "agree-tests")[0] == 0
    assert runs(project) == ["chunk-01-1", "chunk-01-2"] and clock.waited == 30 * 60


def test_a_pass_that_leaves_the_same_chunks_waiting_is_not_paid_for_again(airlock, project, box, clock, monkeypatch):
    project_with(project)
    from airlock_engine import agreement
    monkeypatch.setattr(agreement, "waiting", lambda lane: ["chunk-01"])
    box.rounds += [answers(AGREED), answers(AGREED)]
    code, out, err = airlock("run", "--lane", "agree-tests")
    assert runs(project) == ["chunk-01-1"] and "the same chunks still wait" in err


# What the owner sees.

URL = "https://example.invalid/pull/7"


def test_the_dashboard_shows_what_a_follower_waits_for_and_the_line_that_stops_it(
        airlock, project, box, clock, monkeypatch):
    tickets(project, 2)
    file = telling(project)
    passes(box)
    monkeypatch.setattr(forge.Local, "pull_address", lambda self, name, url: url == URL)
    monkeypatch.setattr(view, "_pull_request", lambda events: {"url": URL, "draft": False})
    site = serve.Site([lanes.load(project / "lanes.yaml")])
    seen = []
    clock.after(60, lambda: (seen.extend(site.following()), follow.stop(project / "lanes.yaml", "toy")))
    airlock("run", "--lane", "toy")
    shown = seen[0]
    assert len(seen) == 1 and shown.pop("since")
    assert shown == {"lane": "toy", "run": "T-001-1", "waiting_for": "merge", "pull_request": URL,
                     "stop": f"airlock stop --lanes {project.resolve() / 'lanes.yaml'} --lane toy"}
    waiting = next(each for each in received(file) if each["kind"] == "follow_waiting")
    assert (waiting["pull_request"], waiting["ticket"], waiting["title"]) == (URL, "T-001", "Write the thing")
    assert site.following() == []                      # nothing is shown once it has ended


def test_the_dashboard_shows_the_run_a_follower_is_making(airlock, project, box, clock):
    site = serve.Site([lanes.load(project / "lanes.yaml")])
    seen = []

    def looked(repo, command):
        seen.extend(site.following())
        return commits("thing.py")(repo, command)
    box.rounds.append(looked)
    box.cards.append(MET)
    airlock("run", "--lane", "toy")
    assert [(each["run"], each["waiting_for"]) for each in seen] == [("T-001-1", None)]


def test_a_status_file_left_by_a_killed_follower_is_not_shown(project, box):
    (project / ".airlock").mkdir()
    (project / ".airlock" / "follow-toy.json").write_text(json.dumps({"run_id": "T-001-1", "waiting_for": "merge"}))
    (project / ".airlock" / "follow-toy.lock").touch()
    assert serve.Site([lanes.load(project / "lanes.yaml")]).following() == []


def test_nothing_odd_in_a_status_file_is_shown():
    shown = view.following("toy", {"run_id": "../x y", "waiting_for": "a word", "pull_request": "javascript:alert(1)",
                                   "since": 5}, "airlock stop")
    assert shown == {"lane": "toy", "run": None, "waiting_for": None, "pull_request": None, "since": None,
                     "stop": "airlock stop"}


def test_the_line_that_stops_a_follower_can_be_pasted_whatever_the_folder_s_name():
    assert follow.stop_line(Path("/a b/lanes.yaml"), "game") == "airlock stop --lanes '/a b/lanes.yaml' --lane game"
