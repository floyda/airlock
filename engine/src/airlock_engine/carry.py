"""The criteria earlier tickets delivered, so that a later ticket is judged on them too: the hidden tests as a
regression suite. Read from the ledger alone, with no network: a run delivered what its gate was when it passed."""
from __future__ import annotations

from . import lanes
from .ledger import Ledger


def same_product(config: lanes.Config, name: str) -> tuple[str, ...]:
    """The ticket lanes that build the same product as the named one: the same repository and the same hidden
    tests. The named lane is among them."""
    lane = config.lanes[name]
    mine = (lane.repo.forge, lane.repo.host, lane.repo.name, _where(lane))
    return tuple(other for other, each in config.lanes.items()
                 if (each.repo.forge, each.repo.host, each.repo.name, _where(each)) == mine)


def _where(lane: lanes.Lane) -> str:
    try:
        return str(lane.holdouts.resolve())
    except OSError:
        return str(lane.holdouts)


def _gate_of_a_passed_run(ledger: Ledger, run_id: str) -> list[str] | None:
    """The gate a run was judged on, if the run's latest ending is a pass; else None."""
    result, gate = None, None
    for event in ledger.events(run_id):
        if event.kind == "graph_result":
            result = event.body.get("result")
        elif event.kind == "stage_finished" and event.body.get("stage") == "intake" \
                and event.body.get("signal") == "accepted":
            output = event.body.get("output")
            if isinstance(output, dict) and isinstance(output.get("gate"), list):
                gate = [each for each in output["gate"] if isinstance(each, str)]
    return gate if result == "passed" else None


def delivered(ledger: Ledger, product: tuple[str, ...], ticket: str) -> dict[str, list[str]]:
    """Each criterion a passed run of another ticket on these lanes was judged on, with the tickets that delivered
    it, in the order they first ran."""
    found: dict[str, list[str]] = {}
    for run in ledger.runs():
        if run.lane not in product or run.ticket == ticket:
            continue
        gate = _gate_of_a_passed_run(ledger, run.run_id)
        for criterion in gate or ():
            tickets = found.setdefault(criterion, [])
            if run.ticket not in tickets:
                tickets.append(run.ticket)
    return found
