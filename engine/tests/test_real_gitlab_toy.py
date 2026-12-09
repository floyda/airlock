"""The toy ticket with a real worker, against the real GitLab project. Spends money and opens a merge request, which it
closes again, with its branch, however the test ends. The project's path is not committed: it is read from
AIRLOCK_GITLAB_TOY (group/project on gitlab.com)."""
import os

import pytest

from airlock_engine import control
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from toy_clean_up import cleaned_up, gitlab_lanes, refuse_if_left

pytestmark = pytest.mark.real

PROJECT = os.environ.get("AIRLOCK_GITLAB_TOY", "")


@pytest.mark.skipif(not PROJECT, reason="set AIRLOCK_GITLAB_TOY to the toy project's path on gitlab.com")
def test_the_toy_ticket_goes_to_a_passed_gate_and_an_open_merge_request(tmp_path):
    refuse_if_left(PROJECT, "T-001", forge="gitlab")
    lane_file = gitlab_lanes(PROJECT, tmp_path)
    with cleaned_up(PROJECT, forge="gitlab") as started:
        run_id, result, reason = control.start(lane_file, "toy", "T-001", on_run=started)
        assert (result, reason) == ("passed", "")
        log = Ledger(tmp_path / ".airlock" / "ledger.db", readonly=True).events(run_id)
        delivered = [e.body["output"] for e in log if e.kind == "stage_finished" and e.body["stage"] == "deliver"]
        assert delivered[0]["url"].startswith(f"https://gitlab.com/{PROJECT}/-/merge_requests/")
        assert 0 < summarise(log).cost_usd < 2.0
        # One pipeline asked for on the pass; on this account it may fail at once or not start: its shape only.
        (pipeline,) = [e.body for e in log if e.kind == "pipeline"]
        assert isinstance(pipeline, dict) and isinstance(pipeline["commit"], str)
        assert isinstance(pipeline["url"], str) or isinstance(pipeline["why"], str)
