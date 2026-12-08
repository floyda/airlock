"""The toy ticket with a real worker, against the real GitHub repo. Spends money and opens a pull request, which it
closes again, with its branch, however the test ends."""
from pathlib import Path

import pytest

from airlock_engine import control
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from toy_clean_up import cleaned_up, refuse_if_left

pytestmark = pytest.mark.real

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"
REPO = "floyda/airlock-toy"


def test_the_toy_ticket_goes_to_a_passed_gate_and_an_open_pull_request():
    refuse_if_left(REPO, "T-001")
    with cleaned_up(REPO) as started:
        run_id, result, reason = control.start(TOY / "lanes.yaml", "toy", "T-001", on_run=started)
        assert (result, reason) == ("passed", "")
        log = Ledger(TOY / ".airlock" / "ledger.db", readonly=True).events(run_id)
        delivered = [e.body["output"] for e in log if e.kind == "stage_finished" and e.body["stage"] == "deliver"]
        assert delivered[0]["url"].startswith(f"https://github.com/{REPO}/pull/")
        assert 0 < summarise(log).cost_usd < 2.0
