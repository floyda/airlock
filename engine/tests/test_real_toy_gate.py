"""The toy ticket on the toy-gate lane, with a real worker and GitHub's real Actions. Needs the toy repository's
.github/workflows/gate.yml on main (one lint job, `ruff check --select D`, on a push to ticket/**) and Actions on.
Spends money and opens a pull request, which it closes again, with its branch, however the test ends."""
from pathlib import Path

import pytest

from airlock_engine import control
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from toy_clean_up import cleaned_up, refuse_if_left

pytestmark = pytest.mark.real

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"
REPO = "floyda/airlock-toy"
RUN = f"https://github.com/{REPO}/actions/runs/"


def test_the_toy_ticket_passes_the_hidden_tests_and_the_repositorys_own_lint_run():
    refuse_if_left(REPO, "T-001")
    with cleaned_up(REPO) as started:
        run_id, result, reason = control.start(TOY / "lanes.yaml", "toy-gate", "T-001", on_run=started)
        assert (result, reason) == ("passed", "")
        log = Ledger(TOY / ".airlock" / "ledger.db", readonly=True).events(run_id)
        gated = [(e.body["signal"], e.body["output"]) for e in log
                 if e.kind == "stage_finished" and e.body["stage"] == "pipeline"]
        assert gated and gated[-1][0] == "passed"
        assert gated[-1][1]["urls"] and all(url.startswith(RUN) for url in gated[-1][1]["urls"])
        assert all(signal in ("passed", "failed") for signal, _ in gated)
        delivered = [e.body["output"] for e in log if e.kind == "stage_finished" and e.body["stage"] == "deliver"]
        assert delivered[0]["url"].startswith(f"https://github.com/{REPO}/pull/")
        assert 0 < summarise(log).cost_usd < 2.0
        red = [output for signal, output in gated if signal == "failed"]
        for output in red:
            # What crossed: the lint job, named with its workflow, and no token-like text in any log.
            assert any(job["name"] == "lint" and job["stage"] == "gate" for job in output["jobs"])
            assert not any("sk-ant-" in (job["log"] or "") for job in output["jobs"])
            # The lint job's log tail crossed: GitHub's logs hold colour codes, which must not stop it being read.
            assert any(job["said"] in ("whole", "cut") and "D10" in job["log"] for job in output["jobs"])
        if not red:
            pytest.skip("the first attempt's lint run was green, so the repair loop was not shown: run it again")
