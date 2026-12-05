"""Starting a run, and carrying one on from where the ledger says it got to."""
from __future__ import annotations

import fcntl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from . import checks, forge, graph, lanes, tickets
from .context import Context, Services
from .ledger import Event, Ledger
from .runner import Runner, sweep
from .sandboxes import Real
from .summary import summarise

# A stop at this stage means the stage before it must run again too: a stop at filter is a fault
# in the hidden tests, so the build is validated again once they are fixed.
RERUN_FROM = {"filter": "validate"}


class CannotStart(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class Busy(Exception):
    """Another runner is working on the run."""


def home(config: lanes.Config) -> Path:
    """Where run files live: beside lanes.yaml, ignored by git."""
    return config.dir / ".airlock"


@contextmanager
def locked(folder: Path) -> Iterator[None]:
    """Hold the run's lock. Closing the file drops it, on every way out; the system drops it if the process dies."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy(f"another runner is working on {folder.name}") from None
        yield


def is_locked(folder: Path) -> bool:
    """Whether a runner is working on the run. Creates nothing; holds the lock only for the moment it asks."""
    try:
        handle = open(folder / "lock", "rb")
    except FileNotFoundError:
        return False
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        return False


def recorded(events: list[Event]) -> dict[tuple[str, int], tuple[str, dict]]:
    """The stages a resumed run need not run again, each with the signal and output it gave."""
    found: dict[tuple[str, int], tuple[str, dict]] = {}
    stopped_by: dict | None = None   # the stage of the latest fault that stopped the run
    for event in events:
        body = event.body
        if event.kind == "stage_finished":
            found[(body["stage"], body["iteration"])] = (body["signal"], body["output"])
        elif event.kind == "iteration_restarted" or (event.kind == "fault" and body["response"] == "fresh_worker"):
            # The iteration was started again from its first stage: what its dead worker did is not done.
            for key in [key for key in found if key[1] == body["iteration"] and body["iteration"] > 0]:
                del found[key]
        elif event.kind == "fault" and body["response"] == "stop":
            stopped_by = {"stage": body["stage"], "iteration": body["iteration"]}
        elif event.kind == "graph_result":
            at = (body.get("stopped_at") or stopped_by) if body["result"] == "stopped" else None
            stopped_by = None
            if at:
                # A person has dealt with whatever stopped the run: the stage that stopped it runs again.
                # Whatever a later resume finished after this is added back by its own events.
                for stage in (at["stage"], RERUN_FROM.get(at["stage"])):
                    found.pop((stage, at["iteration"]), None)
    return found


def _ticket_file(lane: lanes.Lane, lane_name: str, wanted: str | None, ledger: Ledger | None) -> Path:
    loaded = [(file, tickets.load(file).id) for file in tickets.load_all(lane.tickets)]
    if wanted is not None:
        for file, ident in loaded:
            if ident == wanted:
                return file
        raise CannotStart([f"there is no ticket {wanted} in {lane.tickets}"])
    ran = {run.ticket for run in ledger.runs() if run.lane == lane_name} if ledger is not None else set()
    for file, ident in loaded:
        if ident not in ran:
            return file
    raise CannotStart(["no ticket is waiting; name a ticket to run it again"])


def _checked(config_path: Path) -> lanes.Config:
    if problems := checks.problems(config_path):
        raise CannotStart(problems)
    return lanes.load(config_path)


def _lane(config: lanes.Config, name: str) -> lanes.Lane:
    if name not in config.lanes:
        raise CannotStart([f"there is no lane {name}"])
    return config.lanes[name]


def _go(config: lanes.Config, lane_name: str, run_id: str, file: Path, ledger: Ledger, services: Services | None,
        before: list[Event] | None) -> tuple[str, str]:
    """Run the graph from where the events say the run got to. The caller holds the run's lock."""
    lane = config.lanes[lane_name]
    ctx = Context(run_id=run_id, lane=lane, ticket_path=file, folder=home(config) / "runs" / run_id, ledger=ledger,
                  services=services or Services(sandboxes=Real(), forge=forge.for_repo(lane.repo.forge)))
    if before is not None:
        sweep(ctx)   # sandboxes the run left behind when it was interrupted
    ctx.event("run_started", {"ticket": tickets.load(file).id, "lane": lane_name,
                              "graph_hash": config.graph_hash(lane_name), "budgets": lane.budgets.model_dump(),
                              "resumed": before is not None})
    before = before or []
    # Counted from the runner's own events, the way the runner counts them while it runs.
    spent = sum(event.body.get("cost_usd") or 0.0 for event in before if event.kind == "stage_finished")
    restarts = sum(1 for event in before if event.kind == "fault" and event.body["response"] == "fresh_worker")
    runner = Runner(ctx, graph.parse(config.graphs[lane.graph]), recorded=recorded(before), spent=spent,
                    fresh_restarts=restarts)
    return runner.run()


def start(config_path: Path, lane: str, ticket: str | None = None, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None) -> tuple[str, str, str]:
    """Run the named ticket, or the next one with no run yet. Returns the run id, the result and its reason."""
    config = _checked(config_path)
    _lane(config, lane)
    path = home(config) / "ledger.db"
    ledger = Ledger(path) if path.is_file() else None
    try:
        file = _ticket_file(config.lanes[lane], lane, ticket, ledger)
        ledger = ledger or Ledger(path)
        run_id = ledger.new_run(tickets.load(file).id, lane, config.graph_hash(lane))
        if on_run is not None:
            on_run(run_id)
        with locked(home(config) / "runs" / run_id):
            return run_id, *_go(config, lane, run_id, file, ledger, services, None)
    finally:
        if ledger is not None:
            ledger.close()


def resume(config_path: Path, run_id: str, *, services: Services | None = None) -> tuple[str, str]:
    """Carry a run on from the first stage that did not finish. The lane, ticket and hidden tests are read afresh."""
    try:
        config = lanes.load(config_path)
    except lanes.LaneError as exc:
        raise CannotStart(exc.problems) from None
    path = home(config) / "ledger.db"
    if not path.is_file():
        raise CannotStart([f"there is no run {run_id}"])
    ledger = Ledger(path)
    try:
        run = ledger.run(run_id)
        if run is None:
            raise CannotStart([f"there is no run {run_id}"])
        with locked(home(config) / "runs" / run_id):
            # Read under the lock: a runner that held it until a moment ago may have ended the run.
            events = ledger.events(run_id)
            if (result := summarise(events).result) in ("passed", "failed"):
                raise CannotStart([f"run {run_id} has ended: {result}; name its ticket to run it again"])
            config = _checked(config_path)
            file = _ticket_file(_lane(config, run.lane), run.lane, run.ticket, None)
            return _go(config, run.lane, run_id, file, ledger, services, events)
    finally:
        ledger.close()
