"""Walks a lane's graph: runs each stage, records what happened, and routes on the stage's signal."""
from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Mapping

from . import crossing, lessons, network, progress, raised, review, tickets, unfinished
from .context import CalledOff, Context, Turns
from .faults import RESPONSES, SLEEPS, Fault, Response
from .graph import Choice, Fail, Later, Loop, Node, StageNode, StageSpec, Together
from .specs import SPECS
from .stages import STAGES, Stage, implement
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
                 fresh_restarts: int = 0, sleeps: int = 0, reruns: int = 0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx, self.graph, self.stages, self.specs, self.clock = ctx, graph, stages, specs, clock
        self.recorded = dict(recorded or {})   # stages that finished before a resume: (stage, iteration) -> result
        self.first = ctx.rounds[-1]            # the round's first iteration; those before are earlier rounds'
        for key in [key for key in self.recorded if 0 < key[1] < self.first]:
            # An earlier round's iterations are not run again, but what they found is what crosses next.
            ctx.signals[key], ctx.outputs[key] = self.recorded.pop(key)
        for iteration in [n for (stage, n), (_, output) in self.recorded.items() if stage == "collect"
                          and output.get("cut_short") and ("implement", n) not in self.recorded]:
            # A stopped worker's work was tested, and the engine was killed before it was handed back. That is what is
            # known of the iteration, until a next worker starts on it: what that one makes is tested in its place.
            for key in [key for key in self.recorded if key[1] == iteration]:
                ctx.signals[key], ctx.outputs[key] = self.recorded.pop(key)
        # Kept on the context's tally, which stages that work side by side share: the dollars spent over the whole run,
        # and how often a stage was started again.
        ctx.tally.settled = spent
        ctx.tally.fresh_restarts, ctx.tally.sleeps = fresh_restarts, sleeps
        ctx.network_reruns = reruns            # stages run again after a dropped connection: the lane's network.reruns
        self.endings: dict[str, str] = {}      # loop name -> converged, exhausted or stuck

    @property
    def spent(self) -> float:
        """Dollars, over the whole run: every stage that ended, and those working beside this one now."""
        return self.ctx.tally.spent(self.ctx)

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
            if result in ("passed", "failed"):
                self._suggest_lessons()
        except BaseException:
            # A bug is not a result: the run stays open to be resumed, but nothing it started is left running.
            self.ctx.drop_session()
            sweep(self.ctx)
            raise
        self.ctx.drop_session()
        self.ctx.event("run_closed", _clean_up(self.ctx))
        return result, reason

    def _suggest_lessons(self) -> None:
        """On a ticket lane with `lessons`, after the run's result is recorded: when something has now happened on two
        or more of the lane's tickets, have lessons drafted for the owner. Neither the count nor the drafter can
        change the result, whatever goes wrong in it."""
        ctx = self.ctx
        if getattr(ctx.lane, "lessons", None) is None or ctx.judging:
            return
        try:
            if lessons.due(ctx.ledger, ctx.ledger.run(ctx.run_id).lane, ctx.folder.parent):
                self._stage(StageNode(lessons.STAGE), 0)
        except Exception as exc:
            ctx.event("lessons_failed", {"error": type(exc).__name__})   # the type only: the words could hold anything

    def _passed_over(self, node: StageNode, iteration: int) -> bool:
        """The reading of the whole project has a place in the graph and is made only when it is due: once a run at most,
        and when enough of the lane's tickets have been delivered since the last. Asking can never fail the ticket."""
        ctx = self.ctx
        if node.stage != review.WHOLE or (node.stage, iteration) in self.recorded:
            return False
        if any(stage == review.WHOLE for stage, _ in ctx.outputs):
            return True
        try:
            run = ctx.ledger.run(ctx.run_id)
            return not review.whole_due(ctx.ledger, run.lane, ctx.lane.quality.review.whole_every, run.ticket)
        except Exception as exc:
            ctx.event("review_failed", {"error": type(exc).__name__})   # the type only: the words could hold anything
            return True

    def _also_met(self) -> dict:
        """For a passed run that was tested, the criteria outside its gate that the work also meets, for the owner's
        report. Read from the last tested iteration's whole scorecard; nothing here reaches a worker."""
        tested = [iteration for stage, iteration in self.ctx.outputs if stage == "filter"]
        intake = [iteration for stage, iteration in self.ctx.outputs if stage == "intake"]
        if not tested or not intake:
            return {}
        card = next((self.ctx.outputs[key].get("scorecard") for stage in ("restore", "validate")
                     if (key := (stage, max(tested))) in self.ctx.outputs), None)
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
                if not self._passed_over(node, 0):
                    self._routed(node, 0)
            elif isinstance(node, Together):
                self._side_by_side(node, 0)
            elif isinstance(node, Later):
                self._walk(node.make(self.ctx))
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
        handled = (signal in node.repeat_on or signal in node.end_on or self.specs[node.stage].goes_on(signal)
                   or iteration > 0)
        if signal in node.stop_on or not handled:
            why = self.ctx.outputs[(node.stage, iteration)].get("reason")
            raise _Stop(f"{node.stage} gave {signal}" + (f": {why}" if why else ""),
                        {"stage": node.stage, "iteration": iteration},
                        code={"code": "stage_signal", "stage": node.stage, "signal": signal})
        return signal

    def _loop(self, loop: Loop) -> str:
        limit = loop.max if isinstance(loop.max, int) else getattr(self.ctx.lane.budgets, loop.max)
        for iteration in range(self.first, self.first + limit):
            # Set once an attempt passed and the worker was sent round only for the length of a file or what its reviewer
            # found. The last such attempt is delivered when no later one passes, whatever ends the loop but a person
            # being needed, unless a finding on it is still open: then the ticket is handed back.
            kept = self._kept(iteration)
            if kept is not None and ("restore", iteration + 1) in self.recorded:
                return self._go_back(loop, kept, iteration)   # a resumed run that had gone back already
            while True:
                try:
                    converged = self._iteration(loop, iteration)
                    break
                except _Restart:
                    continue
                except _Failed as failed:
                    if kept is None or self._holds(failed.fault):
                        if failed.fault == "over_budget" and self._judge_cut_short(loop, iteration):
                            failed.reason += f"; {unfinished.LOST}"
                        raise
                    if failed.fault == "over_budget" and self._saved():
                        # The branch stays at what passed: the work that was cut short is in the run's folder alone.
                        self.ctx.event(unfinished.EVENT, {"iteration": iteration, "commit": None, "set_aside": True})
                    return self._go_back(loop, kept, iteration)
            if converged:
                return "converged"
            if converged is None:
                return "exhausted"   # a stage ended the loop: no iteration left is run
            if kept is not None and (iteration == self.first + limit - 1
                                     or self._no_commit(iteration) and (self._left_it(iteration, kept)
                                                                        or self._no_commit(iteration - 1))
                                     ):
                if not self._open():
                    return self._go_back(loop, kept, iteration)
                if self._no_commit(iteration) and self._left_it(iteration, kept):
                    return "exhausted"   # the worker disputes a finding of a high risk: a person settles it
            # Counted again at each round: the feedback is something new to try.
            if iteration > self.first and self._no_commit(iteration) and self._no_commit(iteration - 1):
                # The worker has nothing more to try: the iterations left are not spent asking it again.
                return "stuck"
            if progress.stuck(progress.attempts(self.ctx.signals, self.ctx.outputs, self.first)):
                passed = self._kept(iteration + 1)
                return self._go_back(loop, passed, iteration) if passed is not None and not self._open() else "stuck"
        return "exhausted"

    def _saved(self) -> bool:
        """Whether something was taken out of the sandbox of the worker that a limit stopped."""
        saving = self.ctx.saving
        return saving is not None and (saving.own is not None or saving.all is not None)

    def _judge_cut_short(self, loop: Loop, iteration: int) -> bool:
        """The worker was stopped at the ticket's cost limit. What was taken out of its sandbox is put on the branch and
        tested, with no model asked, so that the hand-back can say how far it got. It is never delivered. Returns
        whether the work, or some of it, was lost. Nothing that goes wrong here hides the limit."""
        ctx = self.ctx
        saving = ctx.saving
        if saving is None or not saving.tried:
            return False
        try:
            if not self._saved():
                ctx.event(unfinished.EVENT, {"iteration": iteration, "commit": None, "lost": saving.lost})
                return saving.lost
            signal = self._stage(StageNode("collect", {"cut_short": True}), iteration)
            for node in loop.body:
                if isinstance(node, StageNode) and node.stage in ("validate", "filter") and signal != "no_commit":
                    if self._stage(node, iteration) == "build_failed":
                        break
        except (_Stop, _Failed, _Restart):
            pass   # its fault is in the ledger
        except Exception as exc:
            ctx.event("work_failed", {"iteration": iteration, "error": type(exc).__name__})
        return saving.lost

    def _kept(self, iteration: int) -> int | None:
        """The last attempt of this round, before that iteration, that passed and was sent round all the same: for a
        file's length, or for what its reviewer found."""
        return next((each for each in range(iteration - 1, self.first - 1, -1) if crossing.sent_round(self.ctx.signals, each)),
                    None)

    def _open(self) -> bool:
        """Whether the reviewer found something in the run's work that has not been put right, and that
        the worker's word does not settle."""
        return bool(raised.record(self.ctx.ledger.events(self.ctx.run_id)).open())

    def _holds(self, fault: str | None) -> bool:
        """Whether a run that a fault fails must not go back to an earlier attempt and deliver it: a finding is open, or
        the model declined to review, and that is for a person."""
        return fault == "review_refused" or self._open()

    def _left_it(self, iteration: int, kept: int) -> bool:
        """The worker sent round just before finished with nothing to commit: it leaves the attempt as it is. One that
        ran out of time has not said so, and is told again."""
        return iteration == kept + 1 and self.ctx.signals.get(("implement", iteration)) != "timeout"

    def _go_back(self, loop: Loop, kept: int, iteration: int) -> str:
        """No attempt after the one kept has passed: end the loop on that one. When nothing was committed since, the
        branch is still at it. Otherwise one more iteration, which has no worker, puts its files back on the branch,
        reads its verdict again and, under pipelines: gate, has the project's CI run on the new commit."""
        if (not any(self.ctx.signals.get(("collect", each)) == "new_commit" for each in range(kept + 1, iteration + 1))
                and unfinished.on_branch(self.ctx.ledger.events(self.ctx.run_id)) is None):
            return "converged"
        self._routed(StageNode("restore", {"attempt": kept}), iteration + 1)
        for node in loop.body:
            if isinstance(node, StageNode) and node.stage in ("filter", "pipeline"):
                if self._routed(node, iteration + 1) != "passed":
                    return "exhausted"
        return "converged"

    def _no_commit(self, iteration: int) -> bool:
        """collect found no commit in that iteration, and not because it refused one. Read from the run's signals,
        which hold what was recorded before a resume, so a resumed run counts the same way."""
        return (self.ctx.signals.get(("collect", iteration)) == "no_commit"
                and not self.ctx.outputs.get(("collect", iteration), {}).get("refused"))

    def _iteration(self, loop: Loop, iteration: int) -> bool | None:
        """True when the loop converged, False to go round again, None when a stage's signal ended the loop."""
        until_stage, until_signal = loop.until
        for node in loop.body:
            if isinstance(node, Together):
                self._side_by_side(node, iteration)
                continue
            if self._passed_over(node, iteration):
                continue
            signal = self._routed(node, iteration)
            if signal in node.end_on:
                return None
            if node.stage == until_stage:
                return signal == until_signal
            if signal in node.repeat_on:
                return False
        return False

    def _side_by_side(self, group: Together, iteration: int) -> None:
        """Run the group's stages at the same time, each with a context of its own, and return once all have ended. A
        stage whose fault is answered by running it again is run again while the others carry on. One that ends the
        run has the others stopped, and what each spent is recorded, before the run's ending is raised.

        Each stage has a thread. This one, which hears Ctrl-C and SIGTERM, only waits, and calls the others off when
        it is interrupted. The threads do not outlive the process."""
        turns = Turns(len(group.nodes))
        made = [self.ctx.beside(turns, place) for place in range(len(group.nodes))]
        waiting = list(range(len(group.nodes)))
        raised: list[BaseException] = []
        gate = threading.Lock()
        over = threading.Semaphore(0)
        tally = self.ctx.tally

        def call_off() -> None:
            with gate:
                waiting.clear()
                others = [each for each in made if not each.called_off]
                for each in others:
                    each.called_off = True
            for each in others:
                each.call_off()

        def work() -> None:
            while True:
                with gate:
                    if not waiting:
                        return
                    place = waiting.pop(0)
                    ctx = made[place]
                    tally.at_work.append(ctx)
                own = copy.copy(self)
                own.ctx = ctx
                try:
                    own._routed(group.nodes[place], iteration)
                except BaseException as exc:
                    with gate:
                        raised.append(exc)
                    if not isinstance(exc, CalledOff):
                        call_off()
                finally:
                    turns.over(place)
                    ctx.drop_session()
                    with gate:
                        tally.at_work.remove(ctx)

        def body() -> None:
            try:
                work()
            finally:
                over.release()

        threads = [threading.Thread(target=body, name=f"airlock-stage-{number}", daemon=True)
                   for number in range(min(group.at_once, len(group.nodes)))]
        try:
            for thread in threads:
                thread.start()
            for _ in threads:
                while not over.acquire(timeout=1):   # woken now and then, to hear an interrupt that sends no signal
                    pass
        except BaseException:
            call_off()
            for thread in [each for each in threads if each.is_alive()]:
                thread.join()   # a second interrupt ends the wait: the sweep then deletes what is left
            raise
        finally:
            if self.ctx.meter_last is not None:
                self.ctx.meter_last += tally.by_sandbox
            tally.by_sandbox = 0.0
        # The one that ended the run came first; the others were called off because of it.
        if (first := next((exc for exc in raised if not isinstance(exc, CalledOff)), None)) is not None:
            raise first

    def _stage(self, node: StageNode, iteration: int) -> str:
        ctx, key = self.ctx, (node.stage, iteration)
        if key in self.recorded:
            ctx.signals[key], ctx.outputs[key] = self.recorded.pop(key)
            return ctx.signals[key]
        stage, spec = self.stages[node.stage], self.specs[node.stage]
        retries = 0
        while True:
            ctx.iteration = iteration
            ctx.check()
            if spec.worker:
                implement.near(ctx, self.spent)   # what the last stage cost in the end may be what brought it near
            if spec.worker and self.spent >= ctx.lane.budgets.ticket_usd and self.spent >= (limit := ctx.limit()):
                # A stage already running is watched as it goes; this is the check between stages.
                detail = f"ticket_usd: ${self.spent:.2f} of ${limit:.2f} spent"
                self._respond(node, iteration, Fault("budget_spent", detail), 0)
            if node.stage == "implement":
                for each in [each for each in ctx.signals if each[1] == iteration]:
                    del ctx.signals[each], ctx.outputs[each]
            ctx.seq = ctx.ledger.next_seq(ctx.run_id)
            ctx.spent, ctx.stage_cost, ctx.stage_searches = ctx.tally.settled, None, None
            ctx.began = ctx.services.clock()
            started = self.clock()
            try:
                given = stage.given(ctx, node) if stage.given else {}
                # Beside another stage, whose events come between, the number is the one the event was given.
                ctx.seq = ctx.event("stage_started", {"stage": node.stage, "iteration": iteration, **given})
                started = self.clock()
                signal, output = stage.run(ctx, node)
            except Fault as fault:
                lost = self._lost(fault)
                self._cut_short(node, iteration, started, "connection" if lost else fault.ended_by or "crash", fault.output)
                if lost:
                    self._reconnect(node, iteration, fault)   # returns only when the stage is to be run again
                    continue
                self._respond(node, iteration, fault, retries)
                retries += 1
                continue
            except CalledOff:
                self._cut_short(node, iteration, started, "called_off")
                raise
            except BaseException:
                self._cut_short(node, iteration, started, "error")
                raise
            cost = output.get("cost_usd") or 0.0
            ctx.tally.settle(cost, ctx)
            ended = {"ended_by": output["ended_by"]} if output.get("ended_by") else {}
            # Set only by a worker stage, while its worker runs.
            searched = {"searches": int(ctx.stage_searches())} if ctx.stage_searches is not None else {}
            ctx.event("stage_finished", {"stage": node.stage, "iteration": iteration, "signal": signal,
                                         "output": output, "duration_s": round(self.clock() - started, 1),
                                         "cost_usd": cost, **ended, **searched})
            ctx.signals[key], ctx.outputs[key] = signal, output
            if ctx.network_gone:
                # The stage tried its worker again itself, and the network did not come back in time: nothing paid
                # starts after it. The stage is done, so a resume goes on from the next one.
                raise _Stop(f"connection_lost: {ctx.network_gone}; resume the run once the connection is back",
                            code=fault_code("connection_lost"))
            return signal

    def _cut_short(self, node: StageNode, iteration: int, started: float, ended_by: str,
                   output: dict | None = None) -> None:
        """A worker that was running when its stage ended with no signal: record what it had spent. Never raises.

        The event has no signal, so a resume does not take the stage as done."""
        cost_of, self.ctx.stage_cost = self.ctx.stage_cost, None
        count_of, self.ctx.stage_searches = self.ctx.stage_searches, None
        if cost_of is None:
            return   # no worker had started
        try:
            cost = round(float(cost_of()), 6)
            self.ctx.tally.settle(cost, self.ctx)
            searched = {"searches": int(count_of())} if count_of is not None else {}
            self.ctx.event("stage_finished", {"stage": node.stage, "iteration": iteration, "signal": None,
                                              "output": output or {}, "duration_s": round(self.clock() - started, 1),
                                              "cost_usd": cost, "ended_by": ended_by, **searched})
        except Exception:
            pass   # the fault or the error that ended the stage is what must be seen

    def _lost(self, fault: Fault) -> bool:
        """Whether the fault is a dropped connection: a worker's own output said so, or no call was answered and the
        model's host cannot be reached from this machine either. With the host up, no call answered is a setting
        problem, and a person must look."""
        return fault.kind == "connection_lost" or (fault.kind == "model_unreachable" and not network.up(self.ctx))

    def _reconnect(self, node: StageNode, iteration: int, fault: Fault) -> None:
        """A stage the connection dropped: record it, wait for the model's host to answer, and have the stage run
        again from its start in a fresh sandbox, handed what it was handed before. A ticket worker's round starts
        again with a fresh worker, as for a lost worker, but is not counted and draws on no restart; the next worker
        is told nothing of the drop. Stops the run, never failing or handing it back, when the reruns are used up,
        the network does not come back in time, or the run's money is spent."""
        ctx = self.ctx
        minutes, reruns = network.setting(ctx.lane)
        detail = (fault.detail if fault.kind == "connection_lost"
                  else "no model call was answered, and the model's host cannot be reached from this machine")
        at = {"stage": node.stage, "iteration": iteration}
        code = fault_code("connection_lost")
        if not network.left(ctx):
            ctx.event("fault", {**at, "kind": "connection_lost", "detail": detail, "response": "stop"})
            raise _Stop(f"connection_lost: {network.LOST} again, and the run has run {reruns} stage"
                        f"{'s' if reruns != 1 else ''} again already; resume it to go on", code=code)
        if self.specs[node.stage].worker and self.spent >= ctx.most():
            ctx.event("fault", {**at, "kind": "connection_lost", "detail": detail, "response": "stop"})
            raise _Stop(f"connection_lost: {network.LOST}, and the run's ticket_usd is spent, so the stage is not run "
                        "again", code=code)
        ctx.event("fault", {**at, "kind": "connection_lost", "detail": detail, "response": "wait"})
        ctx.drop_session()
        if not network.wait(ctx, node.stage, iteration):
            raise _Stop(f"connection_lost: {network.LOST}, and it did not come back within {minutes} minutes; "
                        "resume the run once it is back", at, code=code)
        network.count(ctx)
        if node.stage == "implement" and iteration > 0:
            # Resume drops this iteration's stage_finished events from before this mark, as for a lost worker.
            ctx.event("iteration_restarted", {"iteration": iteration, "reason": "connection_lost"})
            for key in [key for key in self.recorded if key[1] == iteration]:
                del self.recorded[key]
            raise _Restart()

    def _respond(self, node: StageNode, iteration: int, fault: Fault, retries: int) -> None:
        """Record the fault and make its one fixed response. Returns only when the stage is to be tried again."""
        response = RESPONSES.get(fault.kind, Response("stop"))

        slept = fault.ended_by == "heartbeat"

        def record(said: str) -> None:
            self.ctx.event("fault", {"stage": node.stage, "iteration": iteration, "kind": fault.kind,
                                     "detail": fault.detail, "response": said,
                                     **({"allowance": "heartbeat"} if slept else {})})

        # A reader that wrote no answer is read again; any other stage that finds one stops the run (compare_answers).
        again = fault.kind != "reader_failed" or node.stage.startswith("read-")
        if response.action == "retry" and retries < response.limit and again:
            record("retry")
            return
        tally = self.ctx.tally
        if slept and response.action == "fresh_worker" and iteration > 0 and tally.first("sleep", self.ctx):
            if tally.sleeps >= SLEEPS:
                record("stop")
                raise _Stop(f"{fault.kind}: {fault.detail}; that is {SLEEPS} times this ticket, so it waits "
                            "for a person (is the machine going to sleep?); resume it to go on",
                            code=fault_code(fault.kind))
            tally.sleeps += 1
        if response.action == "fresh_worker" and iteration > 0 and (slept or tally.fresh_restarts < response.limit):
            if not slept:
                tally.fresh_restarts += 1
            record("fresh_worker")
            if self.ctx.apart:   # only this one is started again: the stages beside it carry on
                self.ctx.drop_session()
                return
            # Resume drops this iteration's stage_finished events from before this mark.
            self.ctx.event("iteration_restarted", {"iteration": iteration, "reason": fault.kind})
            self.ctx.drop_session()
            for key in [key for key in self.recorded if key[1] == iteration]:
                del self.recorded[key]
            raise _Restart()
        if response.action == "fail":
            # An attempt that had passed is delivered all the same (_go_back), so the record does not say it failed.
            record("go_back" if iteration > 0 and self._kept(iteration) is not None
                   and not self._holds(fault.kind)
                   else "fail")
            # The reason names the limit, not the figures after it; a gateway's refusal carries only its code.
            raise _Failed(f"{fault.kind}: {fault.detail if fault.ended_by == 'denied' else fault.detail.split(':')[0]}",
                          fault.kind, code=fault_code(fault.kind))
        record("stop")
        raise _Stop(f"{fault.kind}: {fault.detail}", code=fault_code(fault.kind))
