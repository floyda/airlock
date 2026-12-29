import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from airlock_engine.ledger import Event, Ledger


def ticking():
    """A clock that moves on one second each time it is read."""
    state = {"now": datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)}

    def now():
        state["now"] += timedelta(seconds=1)
        return state["now"]

    return now


def test_a_run_id_is_the_ticket_and_a_counter_and_is_never_reused(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    assert ledger.new_run("T-001", "toy", "sha256:a") == "T-001-1"
    assert ledger.new_run("T-002", "toy", "sha256:a") == "T-002-1"
    assert ledger.new_run("T-001", "toy", "sha256:b") == "T-001-2"
    assert [run.run_id for run in ledger.runs()] == ["T-001-1", "T-002-1", "T-001-2"]
    assert ledger.run("T-001-2").graph_hash == "sha256:b" and ledger.run("T-009-1") is None


def test_a_run_after_one_numbered_past_a_used_id_gets_a_number_of_its_own(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    used = {"chunk-01-1"}
    assert ledger.new_run("chunk-01", "agree", "h", taken=used.__contains__) == "chunk-01-2"
    # One run in this ledger, so counting gives 2 again. Its answers folder may be there, or not (it was stopped).
    assert ledger.new_run("chunk-01", "agree", "h", taken=used.__contains__) == "chunk-01-3"
    assert ledger.new_run("chunk-01", "agree", "h") == "chunk-01-4"


def test_events_are_numbered_from_one_and_come_back_in_order(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db", now=ticking())
    run = ledger.new_run("T-001", "toy", "sha256:a")
    assert ledger.next_seq(run) == 1
    assert ledger.add(run, "run_started", {"ticket": "T-001"}) == 1
    assert ledger.add(run, "stage_started", {"stage": "intake", "iteration": 0}) == 2
    assert ledger.next_seq(run) == 3
    assert ledger.events(run) == [
        Event(1, "2026-12-05T10:00:02+00:00", "run_started", {"ticket": "T-001"}),
        Event(2, "2026-12-05T10:00:03+00:00", "stage_started", {"stage": "intake", "iteration": 0}),
    ]
    assert [e.seq for e in ledger.events(run, after=1)] == [2]


def test_each_run_has_its_own_numbering(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    one, two = ledger.new_run("T-001", "toy", "h"), ledger.new_run("T-002", "toy", "h")
    ledger.add(one, "a", {})
    assert ledger.add(two, "b", {}) == 1 and ledger.events(one)[0].kind == "a"


def test_a_reader_sees_what_a_writer_adds_and_cannot_write(tmp_path):
    writer = Ledger(tmp_path / "ledger.db")
    run = writer.new_run("T-001", "toy", "h")
    reader = Ledger(tmp_path / "ledger.db", readonly=True)
    writer.add(run, "a", {"n": 1})
    assert [e.body for e in reader.events(run)] == [{"n": 1}]
    with pytest.raises(sqlite3.OperationalError):
        reader.add(run, "b", {})
    with pytest.raises(sqlite3.OperationalError):
        reader.new_run("T-002", "toy", "h")


def test_the_file_survives_being_closed_and_reopened(tmp_path):
    ledger = Ledger(tmp_path / "sub" / "ledger.db")
    run = ledger.new_run("T-001", "toy", "h")
    ledger.add(run, "a", {"text": "naïve — ok"})
    ledger.close()
    again = Ledger(tmp_path / "sub" / "ledger.db")
    assert again.events(run)[0].body == {"text": "naïve — ok"} and again.add(run, "b", {}) == 2
