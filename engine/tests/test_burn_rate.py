"""How fast all lanes together are spending: worked out over two hours, told once, and stopping nothing (airlock-lab design
note 2026-12-31-airlock-keep-work-over-budget-design.md, 4c)."""
import json
import sqlite3
from datetime import datetime

import pytest

from airlock_engine import cli, control, forge, lanes, serve, watch, watchdog
from airlock_engine.context import Services
from airlock_engine.meter import client, service, store
from engine_helpers import FakeMeter, FakeSandboxes, commits
from test_control import HALF, MET, events
from test_feedback import HANDING
from test_metered_count import until
from test_notify import hook, received, RECORD

HOUR = 3600


# What the meter keeps.

@pytest.fixture
def clock():
    return [datetime(2026, 12, 30, 23, 0).timestamp()]   # an hour before midnight


@pytest.fixture
def books(tmp_path, clock):
    held = store.Store(tmp_path / "books", clock=lambda: clock[0])
    yield held
    held.close()


def rate(books):
    return pytest.approx(sum(books.burn().values()))


def test_the_burn_rate_is_what_was_booked_in_the_last_two_hours_halved(books, clock):
    books.add("k:one", "s-1", 6.0)
    assert 3.0 == rate(books)
    clock[0] += HOUR
    books.add("k:two", "s-2", 4.0)
    assert books.burn() == {"k:one": pytest.approx(3.0), "k:two": pytest.approx(2.0)}


def test_it_falls_while_nothing_is_spent(books, clock):
    books.add("k:one", "s-1", 6.0)
    clock[0] += HOUR
    books.add("k:one", "s-1", 2.0)
    clock[0] += HOUR + 1
    assert 1.0 == rate(books)
    clock[0] += HOUR
    assert books.burn() == {}


def test_it_is_right_across_midnight_where_the_day_s_total_starts_again(books, clock):
    books.add("k:one", "s-1", 6.0)
    clock[0] += 1.5 * HOUR
    assert books.day_total() == 0 and 3.0 == rate(books)


def test_it_is_right_across_a_restart_of_the_meter_and_so_is_whether_the_owner_was_told(books, clock, tmp_path):
    books.set_burn_rate(2)
    books.add("k:one", "s-1", 6.0)
    assert books.burning(claim=True)
    again = store.Store(tmp_path / "books", clock=lambda: clock[0])
    assert 3.0 == rate(again) and not again.burning(claim=True)
    again.close()


def test_a_meter_s_books_of_an_older_airlock_are_carried_on(tmp_path, clock):
    (tmp_path / "old").mkdir()
    db = sqlite3.connect(tmp_path / "old" / "meter.db")
    db.execute("CREATE TABLE spend (day TEXT NOT NULL, run_key TEXT NOT NULL, sandbox TEXT NOT NULL, usd REAL NOT NULL, "
               "PRIMARY KEY (day, run_key, sandbox)) STRICT")
    db.execute("INSERT INTO spend VALUES ('2026-12-30', 'k:one', 's-1', 5.0)")
    db.commit()
    db.close()
    held = store.Store(tmp_path / "old", clock=lambda: clock[0])
    held.add("k:one", "s-1", 1.0)
    assert held.day_total() == 6.0 and 0.5 == rate(held)
    held.close()


def test_a_booking_that_fails_is_in_neither_the_total_nor_the_burn_rate(books, monkeypatch):
    books.add("k:one", "s-1", 1.0)
    books._db.execute("CREATE TRIGGER no BEFORE INSERT ON bookings BEGIN SELECT RAISE(ABORT, 'no'); END")
    with pytest.raises(sqlite3.Error):
        books.add("k:one", "s-1", 5.0)
    books._db.execute("DROP TRIGGER no")
    assert books.run_total("k:one") == 1.0 and 0.5 == rate(books)


def test_a_cost_that_could_not_be_worked_out_says_nothing_of_the_burn_rate(books):
    books.add("k:one", "s-1", float("inf"))
    assert books.burn() == {} and books.run_total("k:one") == float("inf")


def test_the_owner_is_told_once_for_each_time_the_rate_goes_over(books, clock):
    books.set_burn_rate(2)
    books.add("k:one", "s-1", 3.0)
    assert not books.burning(claim=True)
    books.add("k:one", "s-1", 3.0)
    assert books.burning() and books.burning(claim=True) and not books.burning(claim=True) and not books.burning()
    clock[0] += 2 * HOUR
    assert not books.burning()   # any lane's heartbeat sees that it is back under
    books.add("k:one", "s-1", 6.0)
    assert books.burning(claim=True)


def test_with_no_figure_set_nobody_is_told(books):
    books.add("k:one", "s-1", 600.0)
    assert not books.burning(claim=True)


def test_setting_one_of_the_meter_s_two_settings_leaves_the_other(books):
    books.set_burn_rate(40)
    assert (books.daily_usd(), books.burn_rate()) == (None, 40.0)
    books.set_daily(100)
    assert (books.daily_usd(), books.burn_rate()) == (100.0, 40.0)
    books.set_burn_rate(None)
    assert (books.daily_usd(), books.burn_rate()) == (100.0, None)


def test_a_burn_rate_that_cannot_be_read_is_none_and_never_shuts_the_meter(books, tmp_path):
    (tmp_path / "books" / "meter.json").write_text('{"daily_usd": 5, "burn_rate": "fast"}')
    assert (books.daily_usd(), books.burn_rate()) == (5.0, None)


# The meter's answers, and the command.

@pytest.fixture
def running(tmp_path, monkeypatch):
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path / "state"))
    held = store.Store(tmp_path / "state")
    up = service.start(held, grpc_address="127.0.0.1:0", control_address="127.0.0.1:0")
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", f"http://127.0.0.1:{up.control_port}")
    yield held
    up.stop()
    held.close()


def test_the_meter_tells_one_engine_to_tell_the_owner(running, capsys):
    assert cli.main(["meter", "limit", "--burn-rate", "2"]) == 0
    assert "above $2.00 an hour, from now" in capsys.readouterr().out
    running.add("k:one", "s-1", 6.0)
    assert client.burning() == {"tell": True, "usd_per_hour": 3.0, "limit": 2.0, "runs": {"k:one": 3.0}}
    assert client.burning()["tell"] is False


def test_status_always_shows_the_burn_rate(running, capsys):
    running.add("k:one", "s-1", 6.0)
    cli.main(["meter", "status"])
    assert "burn rate: $3.00 an hour over the last two hours  message above: none set" in capsys.readouterr().out
    running.set_burn_rate(40)
    cli.main(["meter", "status"])
    assert "message above: $40.00" in capsys.readouterr().out


def test_the_limit_command_takes_either_figure_or_both_and_refuses_none_and_nought(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path))
    kept = tmp_path / "meter.json"
    assert cli.main(["meter", "limit"]) == 2 and cli.main(["meter", "limit", "--burn-rate", "0"]) == 2 and not kept.exists()
    assert cli.main(["meter", "limit", "--daily", "100", "--burn-rate", "40"]) == 0
    assert json.loads(kept.read_text()) == {"daily_usd": 100.0, "burn_rate": 40.0}
    assert cli.main(["meter", "limit", "--burn-rate", "none"]) == 0
    assert json.loads(kept.read_text()) == {"daily_usd": 100.0}
    kept.write_text("{")
    assert cli.main(["meter", "limit", "--burn-rate", "40"]) == 2 and kept.read_text() == "{"
    assert "cannot be read" in capsys.readouterr().err


def test_the_dashboard_is_given_the_burn_rate_of_a_metered_lane_and_no_run_s_key(running, project):
    (project / "lanes.yaml").write_text(HANDING.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, cap: meter,"))
    running.set_burn_rate(40)
    running.add("k:one", "s-1", 6.0)
    assert serve.Site([lanes.load(project / "lanes.yaml")]).burn() == {"usd_per_hour": 3.0, "limit_usd_per_hour": 40.0}


def test_a_dashboard_with_no_meter_to_ask_shows_no_burn_rate(project, monkeypatch):
    monkeypatch.setenv("AIRLOCK_METER_CONTROL", "http://127.0.0.1:9")
    (project / "lanes.yaml").write_text(HANDING)
    assert serve.Site([lanes.load(project / "lanes.yaml")]).burn() is None
    (project / "lanes.yaml").write_text(HANDING.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, cap: meter,"))
    assert serve.Site([lanes.load(project / "lanes.yaml")]).burn() is None


# In a run.

@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def metered(project, events_=""):
    hook(project, RECORD)
    file = project.parent / "received.jsonl"
    (project / "lanes.yaml").write_text(f"notify: {{command: [notify/hook, '{file}']{events_}}}\n"
                                        + HANDING.replace("ticket_usd: 2.00,", "ticket_usd: 2.00, cap: meter,"))
    return file


def start(project, box, meter):
    return control.start(project / "lanes.yaml", "toy", services=Services(
        sandboxes=box, forge=forge.Local(sleep=lambda s: None), meter=meter))


def fast(meter, *looks):
    """A worker during which the meter comes to say that money goes fast, for so many of the watchdog's looks."""
    def act(repo, command):
        said, ran = commits("a.txt", "2", message="m-2")(repo, command)

        def lines():
            meter.burn = {meter.beats[-1][1]: 30.0, "other:X-9-1": 15.0}
            before = len(meter.beats)
            until(lambda: len(meter.beats) > before + 5, "the watchdog did not look")
            yield from said
        return lines(), ran
    return act


def test_going_over_it_sends_one_message_with_how_each_run_is_getting_on_and_stops_nothing(project, box, monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    file, meter = metered(project), FakeMeter()
    meter.burn_rate = 40.0
    box.rounds += [commits("a.txt", "1"), fast(meter)]
    box.cards += [HALF, MET]
    assert start(project, box, meter)[1:] == ("passed", "") and box.ended == []
    (said,) = [each for each in received(file) if each["kind"] == "burn_rate"]
    assert (said["usd_per_hour"], said["limit_usd_per_hour"]) == (45.0, 40.0)
    assert said["runs"] == [{"run": "T-001-1", "usd_per_hour": 30.0, "attempt": 2, "further": True},
                            {"run": "X-9-1", "usd_per_hour": 15.0, "attempt": None, "further": None}]
    (event,) = [each for each in events(project) if each.kind == "burn_rate"]
    assert "all lanes together spend $45.00 an hour, over your $40.00; nothing is stopped" in watch.event_line(event)


@pytest.mark.parametrize("told", [True, False])
def test_a_lane_whose_receiver_is_not_told_of_it_leaves_the_message_to_another(project, box, monkeypatch, told):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    metered(project, ", events: [burn_rate]" if told else ", events: [run_ended]")
    meter = FakeMeter()
    meter.burn_rate = 40.0
    box.rounds += [fast(meter)]
    box.cards += [MET]
    start(project, box, meter)
    assert meter.told is told


def test_a_meter_of_an_older_airlock_that_keeps_no_burn_rate_changes_nothing(project, box, monkeypatch):
    monkeypatch.setattr(watchdog, "TICK_S", 0.01)
    metered(project)
    meter = FakeMeter()

    def unknown():
        raise client.MeterDown("HTTPError")
    meter.burning = unknown
    box.rounds += [fast(meter)]
    box.cards += [MET]
    assert start(project, box, meter)[1:] == ("passed", "")
