"""`airlock judge`: a commit judged by the hidden tests with no worker and no model. The lane's base branch as it is
now, or a passed run's branch merged into it, built and tested in sandboxes, and judged on every criterion the
lane has delivered. A fixed graph walked by the same runner as any other run; it never changes a branch, a pull
request or a ticket (airlock-lab design note 2026-12-16-airlock-judge-without-a-worker-design.md)."""
from __future__ import annotations

import hashlib
from collections.abc import Callable

from . import carry, control, forge, lanes, notify, tickets
from .context import Context, Services
from .graph import Choice, Fail, Loop, Node, StageNode
from .ledger import Ledger
from .runner import Runner
from .sandboxes import Real

TICKET = "judge"   # a judge run's runs are judge-1, judge-2, ... on the lane they judge

# One pass: take the commit, build and test it, read what the lane delivered. A branch that no longer merges, or a
# criterion the tests could not judge, stops for a person; a failed build or a delivered criterion not met fails.
GRAPH: tuple[Node, ...] = (
    Loop("once", 1, (StageNode("take", stop_on=("no_merge",)),
                     StageNode("try_build", repeat_on=("build_failed",)),
                     StageNode("judgement", stop_on=("untestable",))), ("judgement", "met")),
    Choice("once", (), (Fail("not_met"),)),
)
GRAPH_HASH = "sha256:" + hashlib.sha256(repr(GRAPH).encode()).hexdigest()


def is_judge_run(events: list) -> bool:
    """Whether a run's ledger record is a judge run's: its first start says so."""
    return any(event.kind == "run_started" and isinstance(event.body.get("judge"), dict) for event in events[:1])


def gate(config: lanes.Config, name: str, ledger: Ledger, run_id: str | None = None) -> tuple[list[str], list[str]]:
    """The criteria a judge run of the lane is judged on, in the manifest's order, and the tickets that delivered
    them: everything the lane's product has delivered (less retired and by_person criteria), and for a run its own
    gate too. A criterion no ticket delivered is not judged: failing it is expected."""
    lane = config.lanes[name]
    delivered = carry.delivered(ledger, carry.same_product(config, name), "")
    own = carry._gate_of_a_passed_run(ledger, run_id) if run_id is not None else None
    standing = tickets.standing(lane.holdouts)
    wanted = set(delivered) | set(own or ())
    judged = [each for each in standing.judged() if each in wanted]
    sources = list(dict.fromkeys(ticket for each in judged for ticket in delivered.get(each, ())))
    return judged, sources


def _branch(ledger: Ledger, run_id: str) -> str | None:
    for event in ledger.events(run_id):
        if event.kind == "stage_finished" and event.body.get("stage") == "prepare":
            branch = (event.body.get("output") or {}).get("branch")
            if isinstance(branch, str):
                return branch
    return None


def start(config_path, name: str, run_id: str | None = None, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None, said_by: str | None = None) -> tuple[str, str, str]:
    """Judge the lane's base branch, or the passed run's branch merged into it. Returns the judge run's id, its
    result and its reason. `said_by`: the agreement run that asked for it, when one did."""
    config = control._checked(config_path) if not isinstance(config_path, lanes.Config) else config_path
    if name not in config.lanes:
        raise control.CannotStart("no_such_lane", [f"there is no ticket lane {name}; judge is for a ticket lane"])
    lane = config.lanes[name]
    control._one_spec(config, name, proved=False)   # judging only reports: it needs no stubs record
    home = control.made_home(config)
    ledger = Ledger(home / "ledger.db")
    try:
        branch = None
        if run_id is not None:
            run = ledger.run(run_id)
            if run is None or run.lane != name:
                raise control.CannotStart("no_such_run", [f"lane {name} has no run {run_id}"])
            if carry._gate_of_a_passed_run(ledger, run_id) is None:
                raise control.CannotStart("other", [f"run {run_id} did not pass; only a passed run's branch is judged"])
            if (branch := _branch(ledger, run_id)) is None:
                raise control.CannotStart("other", [f"run {run_id} recorded no branch"])
        try:
            judged, sources = gate(config, name, ledger, run_id)
        except tickets.TicketError as exc:
            raise control.CannotStart("lane_file", [str(exc)]) from None
        if not judged:
            raise control.CannotStart("other", [f"lane {name} has delivered nothing yet, so there is nothing to judge"])
        made = ledger.new_run(TICKET, name, GRAPH_HASH)
        if on_run is not None:
            on_run(made)
        folder = home / "runs" / made
        with control.locked(folder):
            ctx = Context(run_id=made, lane=lane, ticket_path=config.path, folder=folder, ledger=ledger,
                          services=services or Services(sandboxes=Real(config.base), forge=forge.for_repo(lane.repo)),
                          base_image=config.base)
            ctx.judging = {"run": run_id, "branch": branch, "gate": judged}
            if config.notify is not None:
                ctx.notifier = notify.Notifier(config, run_id=made, ticket=TICKET, lane=name)
            ctx.event("run_started", {"ticket": TICKET, "lane": name, "graph_hash": GRAPH_HASH,
                                      "budgets": {"iterations": 1}, "resumed": False,
                                      "judge": {"run": run_id, "base": lane.repo.base, "gate": judged,
                                                "delivered_by": sources, "asked_by": said_by}})
            control._sweep(ctx)
            return made, *Runner(ctx, GRAPH).run()
    finally:
        ledger.close()
