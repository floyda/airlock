"""The toy's agreement lane with two real readers. Spends a little money on the subscription the lane names, and
touches no forge. Run only on request: uv run pytest -m real engine/tests/test_real_toy_agree.py"""
import json
from pathlib import Path

import pytest

from airlock_engine import agreement_files, control
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise

pytestmark = pytest.mark.real

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"


def test_two_real_readers_agree_every_case_of_the_toy_s_chunk():
    run_id, result, reason = control.start(TOY / "lanes.yaml", "agree-tests", "chunk-01")
    log = Ledger(TOY / ".airlock" / "ledger.db", readonly=True).events(run_id)
    compared = [e.body["output"] for e in log if e.kind == "stage_finished" and e.body["stage"] == "compare"]
    assert (result, reason) == ("passed", ""), compared
    said = json.loads((TOY / "agree" / "answers" / "chunk-01" / run_id / "agreed.json").read_text())
    assert sorted(said["answers"]) == [ident for ident, _ in agreement_files.case_files(TOY / "agree" / "cases",
                                                                                         "chunk-01")]
    assert 0 < summarise(log).cost_usd < 2.0
