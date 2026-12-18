"""Walks a lane's graph: runs each stage, records what happened, and routes on the stage's signal."""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from . import tickets
from .context import Context
from .faults import RESPONSES, SLEEPS, Fault, Response
from .graph import Choice, Fail, Loop, Node, StageNode, StageSpec
from .specs import SPECS
from .stages import STAGES, Stage
from .stages.filter import also_met


def fault_code(kind: str) -> dict:
    """The fixed code of a run a fault ended: its kind when the kind is one of the closed list, else other."""
    return {"code": kind if kind in RESPONSES else "other"}


class _Stop(Exception):
    """A person is needed."""

    def __init__(self, reason: str, stopped_at: dict | None = None, *, code: dict) -> None:
        super().__init__(reason)
        self.reason, self.stopped_at = reason, stopped_at
        self.code = code   # set where it is raised, never read back out of the reason: see graph_result


class _Failed(Exception):
    def __init__(self, reason: str, fault: str | None = None, *, code: dict) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fault = fault   # the fault's kind when a fault's `fail` response ended the run, not the graph's `fail`
        self.code = code


class _Restart(Exception):
    """The worker was lost: run the iteration again from its first stage, with a fresh one."""


def _clean_up(ctx: Context) -> dict:
    """Try to delete every sandbox this run recorded that still exists. Never raises; says what it did and did not do.

    When the listing of live sandboxes failed, every recorded sandbox is tried, and sandboxes_deleted then means
    "delete was attempted and did not fail". Failures are reported by exception type name only."""
    said: dict = {}
    recorded: list[str] = []
    try:
        for event in ctx.ledger.events(ctx.run_id):
            name = event.body.get("name")
            if event.kind == "sandbox_started" and isinstance(name, str) and name not in recorded:
                recorded.append(name)
    except Exception as exc:
        said["record_failed"] = type(exc).__name__   # a resume sweeps again from whatever is recorded
    try:
        alive = set(ctx.services.sandboxes.names())
    except Exception as exc:
        alive = set(recorded)
        said["list_failed"] = type(exc).__name__   # the type only: the message could hold anything
    deleted: list[str] = []
    left: list[str] = []
    for name in recorded:
        if name not in alive:
            continue
        try:
            ctx.services.sandboxes.delete(name)
            deleted.append(name)
        except Exception:
            left.append(name)
    return {"sandboxes_deleted": deleted, **({"sandboxes_left": left} if left else {}), **said}


def sweep(ctx: Context) -> list[str]:
    """Delete every sandbox this run recorded that still exists; the names of those deleted. Never raises."""
    return _clean_up(ctx)["sandboxes_deleted"]


class Runner:
    def __init__(self, ctx: Context, graph: tuple[Node, ...], *, stages: Mapping[str, Stage] = STAGES,
                 specs: Mapping[str, StageSpec] = SPECS,
                 recorded: Mapping[tuple[str, int], tuple[str, dict]] | None = None, spent: float = 0.0,
                 fresh_restarts: int = 0, sleeps: int = 0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx, self.graph, self.stages, self.specs, self.clock = ctx, graph, stages, specs, clock
        self.recorded = dict(recorded or {})   # stages that finished before a resume: (stage, iteration) -> result
        self.first = ctx.rounds[-1]            # the round's first iteration; those before are earlier rounds'
        for key in [key for key in self.recorded if 0 < key[1] < self.first]:
            # An earlier round's iterations are not run again, but what they found is what crosses next.
            ctx.signals[key], ctx.outputs[key] = self.recorded.pop(key)
        self.spent = spent                     # dollars, over the whole run
        self.fresh_restarts = fresh_restarts
        self.sleeps = sleeps                   # fresh workers after a heartbeat ended one: faults.SLEEPS a ticket
        self.endings: dict[str, str] = {}      # loop name -> converged, exhausted or stuck

    def run(self) -> tuple[str, str]:
        """Walk the graph to an ending. The result is recorded before any clean-up."""
        stopped_at = None
        try:
            try:
                self._walk(self.graph)
                result, reason, code = "passed", "", {"code": ""}
            except _Stop as stop:
                result, reason, stopped_at, code = "stopped", stop.reason, stop.stopped_at, stop.code
            except _Failed as failed:
                result, reason, code = "failed", failed.reason, failed.code
                if failed.fault is not None:
                    self._hand_back(failed.fault)
            # reason is for the terminal and may hold a fault's detail; code is fixed words only, for what leaves.
            also = self._also_met() if result == "passed" else {}
            self.ctx.event("graph_result", {"result": result, "reason": reason, "stopped_at": stopped_at, **code,
                                            **also})
        except BaseException:
            # A bug is not a result: the run stays open to be resumed, but nothing it started is left running.
            self.ctx.drop_session()
            sweep(self.ctx)
            raise
        self.ctx.drop_session()
        self.ctx.event("run_closed", _clean_up(self.ctx))
        return result, reason

    def _also_met(self) -> dict:
        """For a passed run that was tested, the criteria outside its gate that the work also meets, for the owner's
        report. Read from the last tested iteration's whole scorecard; nothing here reaches a worker."""
        tested = [iteration for stage, iteration in self.ctx.outputs if stage == "filter"]
        intake = [iteration for stage, iteration in self.ctx.outputs if stage == "intake"]
        if not tested or not intake:
            return {}
        card = self.ctx.outputs.get(("validate", max(tested)), {}).get("scorecard")
        gate = self.ctx.outputs[("intake", max(intake))].get("gate")
        found: dict = {"also_met": also_met(card, gate)}
        try:
            person = sorted(tickets.standing(self.ctx.lane.holdouts).by_person)
        except tickets.TicketError:
            person = []
        if person:
            found["by_person"] = person   # for the owner: what the hidden tests leave to a person
        return found

    def _walk(self, nodes: tuple[Node, ...]) -> None:
        for node in nodes:
            if isinstance(node, StageNode):
                self._routed(node, 0)
            elif isinstance(node, Loop):
                self.endings[node.name] = self._loop(node)
            elif isinstance(node, Choice):
                ending = self.endings[node.loop]
                # A choice with no stuck branch takes exhausted for it. The stages of a branch may ask how it ended.
                self.ctx.ending = ending
                branch = {"converged": node.converged, "stuck": node.stuck}.get(ending)
                self._walk(branch if branch is not None else node.exhausted)
            elif isinstance(node, Fail):
                raise _Failed(node.reason, code={"code": "graph", "fail": node.reason})

    def _hand_back(self, fault: str) -> None:
        """A run that a fault fails, outside the graph's choice, is handed back as an exhausted or stuck loop is,
        when the graph hands back: by its own hand_back stage, told the fault's kind. If that cannot be done (the
        forge does not answer), its fault is recorded and the run ends as the fault said."""
        node = next((each for top in self.graph if isinstance(top, Choice) for name, branch in top.branches()
                     if name in ("exhausted", "stuck") for each in branch
                     if isinstance(each, StageNode) and each.stage == "hand_back"), None)
        if node is None:
            return
        self.ctx.ending = fault
        try:
            self._routed(node, 0)
        except (_Stop, _Failed):
            pass

    def _routed(self, node: StageNode, iteration: int) -> str:
        """Run the stage; stop the run if its signal is one that needs a person."""
        signal = self._stage(node, iteration)
        handled = signal in node.repeat_on or self.specs[node.stage].goes_on(signal) or iteration > 0
        if signal in node.stop_on or not handled:
            why = self.ctx.outputs[(node.stage, iteration)].get("reason")
            raise _Stop(f"{node.stage} gave {signal}" + (f": {why}" if why else ""),
                        {"stage": node.stage, "iteration": iteration},
                        code={"code": "stage_signal", "stage": node.stage, "signal": signal})
        return signal

    def _loop(self, loop: Loop) -> str:
        limit = loop.max if isinstance(loop.max, int) else getattr(self.ctx.lane.budgets, loop.max)
        for iteration in range(self.first, self.first + limit):
            while True:
                try:
                    converged = self._iteration(loop, iteration)
                    break
                except _Restart:
                    continue
            if converged:
                return "converged"
            # Counted again at each round: the feedback is something new to try.
            if iteration > self.first and self._no_commit(iteration) and self._no_commit(iteration - 1):
                # The worker has nothing more to try: the iterations left are not spent asking it again.
                return "stuck"
        return "exhausted"

    def _no_commit(self, iteration: int) -> bool:
        """collect found no commit in that iteration, and not because it refused one. Read from the run's signals,
        which hold what was recorded before a resume, so a resumed run counts the same way."""
        return (self.ctx.signals.get(("collect", iteration)) == "no_commit"
                and not self.ctx.outputs.get(("collect", iteration), {}).get("refused"))

    def _iteration(self, loop: Loop, iteration: int) -> bool:
        until_stage, until_signal = loop.until
        for node in loop.body:
            signal = self._routed(node, iteration)
            if node.stage == until_stage:
                return signal == until_signal
            if signal in node.repeat_on:
                return False
        return False

    def _stage(self, node: StageNode, iteration: int) -> str:
        ctx, key = self.ctx, (node.stage, iteration)
        if key in self.recorded:
            ctx.signals[key], ctx.outputs[key] = self.recorded.pop(key)
            return ctx.signals[key]
        stage, spec = self.stages[node.stage], self.specs[node.stage]
        retries = 0
        while True:
            ctx.iteration = iteration
            if spec.worker and self.spent >= ctx.lane.budgets.ticket_usd:
                # A stage already running is watched as it goes; this is the check between stages.
                detail = f"ticket_usd: ${self.spent:.2f} of ${ctx.lane.budgets.ticket_usd:.2f} spent"
                self._respond(node, iteration, Fault("budget_spent", detail), 0)
            ctx.seq = ctx.ledger.next_seq(ctx.run_id)
            ctx.spent, ctx.stage_cost, ctx.stage_searches = self.spent, None, None
            started = self.clock()
            try:
                given = stage.given(ctx, node) if stage.given else {}
                ctx.event("stage_started", {"stage": node.stage, "iteration": iteration, **given})
                started = self.clock()
                signal, output = stage.run(ctx, node)
            except Fault as fault:
                self._cut_short(node, iteration, started, fault.ended_by or "crash")
                self._respond(node, iteration, fault, retries)
                retries += 1
                continue
            except BaseException:
                self._cut_short(node, iteration, started, "error")
                raise
            cost = output.get("cost_usd") or 0.0
            self.spent += cost
            ended = {"ended_by": output["ended_by"]} if output.get("ended_by") else {}
            # Set only by a worker stage, while its worker runs.
            searched = {"searches": int(ctx.stage_searches())} if ctx.stage_searches is not None else {}
            ctx.event("stage_finished", {"stage": node.stage, "iteration": iteration, "signal": signal,
                                         "output": output, "duration_s": round(self.clock() - started, 1),
                                         "cost_usd": cost, **ended, **searched})
            ctx.signals[key], ctx.outputs[key] = signal, output
            return signal

    def _cut_short(self, node: StageNode, iteration: int, started: float, ended_by: str) -> None:
        """A worker that was running when its stage ended with no signal: record what it had spent. Never raises.

        The event has no signal, so a resume does not take the stage as done."""
        cost_of, self.ctx.stage_cost = self.ctx.stage_cost, None
        count_of, self.ctx.stage_searches = self.ctx.stage_searches, None
        if cost_of is None:
            return   # no worker had started
        try:
            cost = round(float(cost_of()), 6)
            self.spent += cost
            searched = {"searches": int(count_of())} if count_of is not None else {}
            self.ctx.event("stage_finished", {"stage": node.stage, "iteration": iteration, "signal": None,
                                              "output": {}, "duration_s": round(self.clock() - started, 1),
                                              "cost_usd": cost, "ended_by": ended_by, **searched})
        except Exception:
            pass   # the fault or the error that ended the stage is what must be seen

    def _respond(self, node: StageNode, iteration: int, fault: Fault, retries: int) -> None:
        """Record the fault and make its one fixed response. Returns only when the stage is to be tried again."""
        response = RESPONSES.get(fault.kind, Response("stop"))

        slept = fault.ended_by == "heartbeat"

        def record(said: str) -> None:
            self.ctx.event("fault", {"stage": node.stage, "iteration": iteration, "kind": fault.kind,
                                     "detail": fault.detail, "response": said,
                                     **({"allowance": "heartbeat"} if slept else {})})

        if response.action == "retry" and retries < response.limit:
            record("retry")
            return
        if slept and response.action == "fresh_worker" and iteration > 0:
            if self.sleeps >= SLEEPS:
                record("stop")
                raise _Stop(f"{fault.kind}: {fault.detail}; that is {SLEEPS} times this ticket, so it waits "
                            "for a person (is the machine going to sleep?); resume it to go on",
                            code=fault_code(fault.kind))
            self.sleeps += 1
        if response.action == "fresh_worker" and iteration > 0 and (slept or self.fresh_restarts < response.limit):
            if not slept:
                self.fresh_restarts += 1
            record("fresh_worker")
            # Resume drops this iteration's stage_finished events from before this mark.
            self.ctx.event("iteration_restarted", {"iteration": iteration, "reason": fault.kind})
            self.ctx.drop_session()
            for key in [key for key in self.recorded if key[1] == iteration]:
                del self.recorded[key]
            raise _Restart()
        if response.action == "fail":
            record("fail")
            # The reason names the limit, not the figures after it; a gateway's refusal carries only its code.
            raise _Failed(f"{fault.kind}: {fault.detail if fault.ended_by == 'denied' else fault.detail.split(':')[0]}",
                          fault.kind, code=fault_code(fault.kind))
        record("stop")
        raise _Stop(f"{fault.kind}: {fault.detail}", code=fault_code(fault.kind))
