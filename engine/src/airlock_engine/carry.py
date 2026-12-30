"""The criteria earlier tickets delivered, so that a later ticket is judged on them too: the hidden tests as a
regression suite. Read from the ledger alone, with no network: a run delivered what its gate was when it passed."""
from __future__ import annotations

from dataclasses import dataclass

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


def passed(ledger: Ledger, run_id: str) -> bool:
    """Whether the run's latest ending is a pass."""
    return next((event.body.get("result") for event in reversed(ledger.events(run_id))
                 if event.kind == "graph_result"), None) == "passed"


@dataclass(frozen=True)
class Next:
    """Where a lane is among its tickets, by its ledger."""
    ticket: str | None          # the one `airlock run` starts when none is named
    untried: tuple[str, ...]    # those before the last delivered with no run in this ledger: taken as done
    undelivered: tuple[str, ...]   # those after it with a run, none of which passed: started again only by name


def next_ticket(idents: list[str], ledger: Ledger | None, lane: str) -> Next:
    """The lane's next ticket, of these in the lane's order: the first with no run after the last one the ledger shows
    as delivered. A ledger can be newer than a lane's first tickets, so those before a delivered one are not waiting."""
    runs = [run for run in ledger.runs() if run.lane == lane and run.ticket in idents] if ledger is not None else []
    ran, done = {run.ticket for run in runs}, set()
    for run in runs:
        if run.ticket not in done and passed(ledger, run.run_id):
            done.add(run.ticket)
    after = max((place for place, each in enumerate(idents, start=1) if each in done), default=0)
    return Next(next((each for each in idents[after:] if each not in ran), None),
                tuple(each for each in idents[:after] if each not in ran),
                tuple(each for each in idents[after:] if each in ran))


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
