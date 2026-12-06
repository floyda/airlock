import json
import sqlite3
from datetime import datetime

import pytest

from airlock_engine.meter import store


class Clock:
    def __init__(self, when: str):
        self.at = datetime.fromisoformat(when).timestamp()

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def clock():
    return Clock("2026-12-05T23:50:00")


@pytest.fixture
def books(tmp_path, clock):
    held = store.Store(tmp_path, clock=clock)
    yield held
    held.close()


def test_spend_adds_up_by_run_and_by_day_and_survives_a_restart(books, tmp_path, clock):
    books.add("p:T-001-1", "airlock-worker-aa11", 0.40)
    books.add("p:T-001-1", "airlock-worker-bb22", 0.35)        # a second sandbox of the same ticket
    books.add("q:T-007-1", "airlock-worker-cc33", 1.00)
    assert books.run_total("p:T-001-1") == pytest.approx(0.75) and books.day_total() == pytest.approx(1.75)
    assert books.today() == {"p:T-001-1": pytest.approx(0.75), "q:T-007-1": pytest.approx(1.00)}
    books.close()
    again = store.Store(tmp_path, clock=clock)
    assert again.run_total("p:T-001-1") == pytest.approx(0.75)
    again.close()


def test_the_day_turns_at_local_midnight_and_a_runs_total_does_not(books, clock):
    books.add("p:T-001-1", "airlock-worker-aa11", 0.40)
    assert books.day() == "2026-12-05"
    clock.at += 15 * 60                                        # ten past midnight
    assert books.day() == "2026-12-06" and books.day_total() == 0.0
    assert books.run_total("p:T-001-1") == pytest.approx(0.40)
    books.offset_s = -30 * 60                                  # the test clock, moved back across midnight
    assert books.day() == "2026-12-05" and books.day_total() == pytest.approx(0.40)


def test_a_beat_is_remembered_with_its_run_and_its_age(books, clock):
    assert books.beat_of("airlock-worker-aa11") is None
    books.beat("airlock-worker-aa11", "p:T-001-1")
    clock.at += 45
    assert books.beat_of("airlock-worker-aa11") == ("p:T-001-1", pytest.approx(45))
    books.beat("airlock-worker-aa11", "p:T-001-1")
    assert books.beat_of("airlock-worker-aa11")[1] == pytest.approx(0)


def test_the_daily_limit_is_read_afresh_each_time_and_set_whole(books, tmp_path):
    assert books.daily_usd() is None                           # no file: no limit
    books.set_daily(40)
    assert json.loads((tmp_path / "meter.json").read_text()) == {"daily_usd": 40.0} and books.daily_usd() == 40.0
    (tmp_path / "meter.json").write_text('{"daily_usd": 55}')  # edited by hand: seen at once
    assert books.daily_usd() == 55.0
    books.set_daily(None)
    assert books.daily_usd() is None
    assert [p.name for p in tmp_path.iterdir() if "meter.json" in p.name] == ["meter.json"]   # no .meter.json.PID left


@pytest.mark.parametrize("text", ['{"daily_usd": 4', '{"daily_usd": "lots"}', '{"daily_usd": -1}', "[]", "",
                                  '{"daily_usd": NaN}', '{"daily_usd": Infinity}', '{"daily_usd": -Infinity}',
                                  '{"daily_usd": true}', '{"daily_usd": 1e999}', "[" * 100_000])
def test_a_config_file_that_cannot_be_read_is_an_error_and_never_no_limit(books, tmp_path, text):
    (tmp_path / "meter.json").write_text(text)
    with pytest.raises(store.ConfigError):
        books.daily_usd()


def test_a_damaged_database_is_an_error_on_every_question(tmp_path, clock):
    (tmp_path / "meter.db").write_bytes(b"this is not a database" * 100)
    with pytest.raises(sqlite3.Error):
        store.Store(tmp_path, clock=clock).day_total()


def test_a_config_file_that_is_not_text_is_an_error_too(books, tmp_path):
    (tmp_path / "meter.json").write_bytes(b'{"daily_usd": \xff\xfe}')
    with pytest.raises(store.ConfigError):
        books.daily_usd()


@pytest.mark.parametrize("usd", [float("nan"), float("inf"), -float("inf"), -1, True, "5", [40]])
def test_a_daily_limit_that_is_not_a_finite_number_is_refused_and_leaves_the_file_alone(books, tmp_path, usd):
    books.set_daily(40)
    with pytest.raises(ValueError):
        books.set_daily(usd)
    assert books.daily_usd() == 40.0


def test_a_daily_limit_of_nothing_is_a_limit_that_stops_everything(books):
    books.set_daily(0)
    assert books.daily_usd() == 0.0


@pytest.mark.parametrize("usd", [float("nan"), -0.01, -float("inf")])
def test_spend_that_is_negative_or_not_finite_is_not_booked(books, usd):
    books.add("p:T-001-1", "airlock-worker-aa11", 0.40)
    with pytest.raises(ValueError):
        books.add("p:T-001-1", "airlock-worker-aa11", usd)
    assert books.run_total("p:T-001-1") == pytest.approx(0.40)


def test_infinite_spend_is_booked_and_every_total_reads_infinite_even_after_a_reopen(books, tmp_path, clock):
    books.add("p:T-001-1", "airlock-worker-aa11", 0.40)
    books.add("p:T-001-1", "airlock-worker-aa11", float("inf"))
    books.close()
    again = store.Store(tmp_path, clock=clock)
    try:
        assert again.run_total("p:T-001-1") == float("inf") and again.day_total() == float("inf")
        assert again.today() == {"p:T-001-1": float("inf")}
    finally:
        again.close()
