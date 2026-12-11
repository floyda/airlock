"""A joint lane's run: a fixed graph with no worker in it, walked by the same runner as any other."""
from __future__ import annotations

from collections.abc import Callable

from . import control, forge, lanes, notify
from .context import Context, Services
from .graph import Choice, Fail, Loop, Node, StageNode
from .ledger import Ledger
from .runner import Runner
from .sandboxes import Real

# One pass: gather, build and test, read the verdict. A build that fails, or a criterion not met, fails the run;
# a criterion the tests could not judge stops it for a person, as it does on a ticket's lane.
GRAPH: tuple[Node, ...] = (
    Loop("once", 1, (StageNode("gather"),
                     StageNode("assemble", repeat_on=("build_failed",)),
                     StageNode("verdict", stop_on=("untestable",))), ("verdict", "passed")),
    Choice("once", (), (Fail("not_passed"),)),
)


def start(config: lanes.Config, name: str, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None) -> tuple[str, str, str]:
    """Run the joint lane once. Returns the run id, the result and its reason. The run is named after the lane."""
    lane = config.joint[name]
    home = control.made_home(config)
    ledger = Ledger(home / "ledger.db")
    try:
        run_id = ledger.new_run(name, name, config.joint_hash(name))
        if on_run is not None:
            on_run(run_id)
        folder = home / "runs" / run_id
        with control.locked(folder):
            repo = next(iter(lane.inputs.values())).repo   # every input is on one kind of forge and one host
            ctx = Context(run_id=run_id, lane=lane, ticket_path=config.path, folder=folder, ledger=ledger,
                          services=services or Services(sandboxes=Real(config.base), forge=forge.for_repo(repo)),
                          base_image=config.base)
            if config.notify is not None:
                ctx.notifier = notify.Notifier(config, run_id=run_id, ticket=name, lane=name)
            ctx.event("run_started", {"ticket": name, "lane": name, "graph_hash": config.joint_hash(name),
                                      "budgets": {"iterations": 1}, "resumed": False, "joint": sorted(lane.inputs)})
            control._sweep(ctx)
            return run_id, *Runner(ctx, GRAPH).run()
    finally:
        ledger.close()
