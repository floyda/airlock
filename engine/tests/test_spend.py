"""airlock spend: what a lane file's runs spent, from its own ledger, by lane, today, over the last 7 days and in all."""
from datetime import UTC, date, datetime

from airlock_engine import cli, lanes, report
from airlock_engine.ledger import Ledger


def ledger_with(project, spends):
    """A ledger with one finished stage for each (lane, day, cost)."""
    (project / ".airlock").mkdir(exist_ok=True)
    days = iter(spends)
    current = {"at": None}
    ledger = Ledger(project / ".airlock" / "ledger.db", now=lambda: current["at"])
    for lane, day, cost in days:
        current["at"] = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)
        run_id = ledger.new_run("T-001", lane, "sha256:00")
        ledger.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done",
                                              "cost_usd": cost})
    return ledger


def test_spend_adds_each_lane_s_stages_by_day_over_the_last_7_days_and_in_all(project):
    config = lanes.load(project / "lanes.yaml")
    today = date(2026, 12, 13)
    ledger = ledger_with(project, [("toy", date(2026, 12, 13), 0.50), ("toy", date(2026, 12, 10), 1.25),
                                   ("toy", date(2026, 12, 1), 3.00), ("old-lane", date(2026, 12, 13), 0.10)])
    try:
        text = report.spend_text(config, ledger, today=today)
    finally:
        ledger.close()
    lines = text.splitlines()
    assert lines[0].endswith("today is 2026-12-13")
    assert lines[2].split() == ["toy", "$0.50", "$1.75", "$4.75"]
    assert lines[3].split() == ["old-lane", "$0.10", "$0.10", "$0.10"]
    assert lines[4].split() == ["total", "$0.60", "$1.85", "$4.85"]


def test_spend_with_no_runs_says_nothing_was_spent(project, capsys):
    assert cli.main(["spend", "--lanes", str(project / "lanes.yaml")]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-3].split() == ["total", "$0.00", "$0.00", "$0.00"]
    assert lines[-1] == "by stage and model, last 7 days: no model calls"
