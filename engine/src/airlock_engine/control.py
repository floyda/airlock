"""Starting a run, and carrying one on from where the ledger says it got to."""
from __future__ import annotations

import fcntl
import hashlib
import math
import os
import re
import stat
import secrets
import sys
import time
from datetime import datetime
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from . import carry, checks, crossing, forge, gitio, graph, lanes, notify, prices, specs, tickets, view, watch, worker
from .context import Context, Services, allowed
from .faults import Fault
from .ledger import Event, Ledger, Run, broken
from .meter import client as meter_client
from .runner import Runner, _clean_up
from .sandboxes import Real
from .summary import READER, summarise

# A stop at this stage means the stage before it must run again too: a stop at filter is a fault
# in the hidden tests, so the build is validated again once they are fixed.
RERUN_FROM = {"filter": "validate"}

# A viewer asking whether a run is locked holds the lock for a moment; a runner waits that long before Busy.
VIEWER_GRACE_S = 0.2


# Every refusal's fixed code. A notification gives the code and never the refusal's own words, which hold paths and
# figures. A refusal not listed is other; a test fails if one is raised without a code.
REFUSALS = frozenset({
    "meter_down", "meter_unreadable", "meter_unclear", "daily_limit", "meter_stopped_run", "lane_held",
    "no_ticket_waiting", "no_such_ticket", "no_such_lane", "no_such_run", "lane_file", "run_ended", "run_still_going",
    "joint_lane", "feedback_missing", "feedback_unreadable", "other"})
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")   # a name as given on the command line, sent only if plain


class CannotStart(Exception):
    def __init__(self, code: str, problems: list[str], *, held_by: str | None = None,
                 holds: tuple[str, ...] = (), unasked: bool = False) -> None:
        if code not in REFUSALS:
            raise ValueError(f"{code} is not a refusal's code")
        super().__init__("; ".join(problems))
        self.code, self.problems, self.held_by = code, problems, held_by
        self.known: dict = {}    # what is known of the run refused, for whoever tells of it later (follow.py)
        self.holds = holds       # lane_held: every run whose pull request holds the lane
        self.unasked = unasked   # the forge could not be asked whether a pull request is open


class Busy(Exception):
    """Another runner is working on the run."""


def home(config: lanes.Config) -> Path:
    """Where run files live: beside lanes.yaml, ignored by git."""
    return config.dir / ".airlock"


def made_home(config: lanes.Config) -> Path:
    """home, made if it is not there, ignoring itself: run files hold the hidden tests' detail, and a project's own
    .gitignore may not name the folder (a lane file not made by `init`), so a commit of everything must not take them."""
    folder = home(config)
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists() and not ignore.is_symlink():
        ignore.write_text("*\n")
    return folder


@contextmanager
def locked(folder: Path, name: str = "lock") -> Iterator[None]:
    """Hold the run's lock, or the folder's lock of another name. Closing the file drops it, on every way
    out; the system drops it if the process dies."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / name, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            # Perhaps only is_locked looking. flock is not visible to fcntl's F_GETLK, so it cannot look without taking.
            time.sleep(VIEWER_GRACE_S)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Busy(f"another runner is working on {folder.name}") from None
        yield


@contextmanager
def _resumable(folder: Path) -> Iterator[None]:
    """The run's lock, for resume: another runner working on the run is a refusal like any other."""
    try:
        with locked(folder):
            yield
    except Busy as exc:
        raise CannotStart("run_still_going", [str(exc)]) from None


def is_locked(folder: Path, name: str = "lock") -> bool:
    """Whether a runner is working on the run. Creates nothing; holds the lock only for the moment it asks."""
    try:
        handle = open(folder / name, "rb")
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
    looped = False                   # a loop's stage has finished: a stage outside one from here on comes after it
    after: set[tuple[str, int]] = set()
    for event in events:
        body = event.body
        if event.kind == "stage_finished":
            if body["signal"] is not None:   # a stage cut short says what it spent; it is not done
                found[(body["stage"], body["iteration"])] = (body["signal"], body["output"])
                looped = looped or body["iteration"] > 0
                if looped and body["iteration"] == 0:
                    after.add((body["stage"], body["iteration"]))
        elif event.kind == "feedback":
            # A new round: the stages after the loop (deliver, hand_back) are to run again at its end.
            for key in after:
                found.pop(key, None)
            after.clear()
        elif event.kind == "fault" and body["response"] == "fresh_worker" and READER.fullmatch(str(body["stage"])):
            pass   # only that reader was started again: the one beside it carried on, and what it finished is done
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


def _untaken(done: dict[tuple[str, int], tuple[str, dict]]) -> None:
    """Drop each implement whose collect did not finish and whose commit never reached the host's clone.

    That commit went with the worker's sandbox, so the worker's work is done again by a fresh one, rather than
    collect finding no sandbox and spending a restart that no worker lost. A commit that reached the clone is
    pushed by collect's recovery path, and implement stays done."""
    prepared = done.get(("prepare", 0))
    if prepared is None:
        return
    try:
        tip = gitio.rev(Path(prepared[1]["clone"]), prepared[1]["branch"])
    except gitio.GitError:
        return   # collect meets the same and says so
    for stage, iteration in [key for key in done if key[0] == "implement" and ("collect", key[1]) not in done]:
        if done[(stage, iteration)][1].get("start_commit") == tip:
            del done[(stage, iteration)]


def _ticket_file(lane: lanes.Lane, lane_name: str, wanted: str | None, ledger: Ledger | None) -> Path:
    loaded = [(file, tickets.load(file).id) for file in tickets.load_all(lane.tickets)]
    if wanted is not None:
        for file, ident in loaded:
            if ident == wanted:
                return file
        raise CannotStart("no_such_ticket", [f"there is no ticket {wanted} in {lane.tickets}"])
    found = carry.next_ticket([ident for _, ident in loaded], ledger, lane_name)
    for file, ident in loaded:
        if ident == found.ticket:
            return file
    raise CannotStart("no_ticket_waiting", ["no ticket is waiting; name a ticket to run it again" + (
        f" ({len(found.untried)} before the last one delivered never ran here and "
        f"{'is' if len(found.untried) == 1 else 'are'} taken as done)" if found.untried else "")])


def _checked(config_path: Path) -> lanes.Config:
    # The meter is asked by _meter_ready, about the lane being run only.
    if problems := checks.problems(config_path, ask_meter=False, starting=True):
        raise CannotStart("lane_file", problems)
    return lanes.load(config_path)


def _one_spec(config: lanes.Config, lane: str, *, proved: bool = True) -> None:
    """A ticket or joint lane is never judged on hidden tests written from two readings of the spec, nor on hidden
    tests that leave a criterion untested; a ticket lane's, unless `proved` is False (a judge run, which only
    reports), nor on hidden tests no stub was tried against."""
    if lane not in config.agree and (problems := checks.spec_problems(config, lane) +
                                     checks.coverage_problems(config, lane) +
                                     (checks.stubs_problems(config, lane) if proved else [])):
        raise CannotStart("lane_file", problems)


def _meter_key(events: list[Event]) -> str | None:
    """The random part of a run's key to the meter, as the run's first start on a metered lane recorded it."""
    for event in events:
        if event.kind == "run_started" and isinstance(event.body.get("meter_key"), str):
            return event.body["meter_key"]
    return None


def _meter_ready(lane: lanes.Lane, services: Services | None, run: str | None = None) -> None:
    """A lane whose hard cap is at the gateway starts nothing while the meter is down or its daily limit is reached,
    and resumes nothing the meter has stopped. `run` is a resumed run's key to the meter, when it has one."""
    if lane.budgets.cap != "meter":
        return
    meter = (services.meter if services is not None else None) or meter_client
    try:
        said = meter.status()
    except meter_client.MeterDown:
        raise CannotStart("meter_down", ["this lane's hard cap is at the gateway (cap: meter) and the meter is not answering; "
                           "start it with `airlock meter serve`, or see docs/meter.md"]) from None
    if said.get("config_error"):
        raise CannotStart("meter_unreadable", ["the meter cannot read its own config file, so it refuses every call; "
                           "set the limit again with `airlock meter limit --daily N`"])
    if isinstance(lane, lanes.Agreement) and said.get("by_sandbox") is not True:
        # Readers work side by side: an older meter would give each of them the spend of both.
        raise CannotStart("other", [meter_client.OLDER])
    today, daily = said.get("today_usd") or 0.0, said.get("daily_usd")
    if not isinstance(today, (int, float)) or not isinstance(daily, (int, float, type(None))):
        raise CannotStart("meter_unclear", ["the meter answered with figures that are not numbers; see docs/meter.md"])
    if daily is not None and today >= daily:
        raise CannotStart("daily_limit", [f"the meter's daily limit is reached: ${today:.2f} of ${daily:.2f} today; "
                           "raise it with `airlock meter limit --daily N`, or resume tomorrow"])
    runs = said.get("runs") if isinstance(said.get("runs"), dict) else {}
    held = runs.get(run) if run is not None else None
    if isinstance(held, dict) and held.get("stopped"):
        code = held["stopped"] if isinstance(held["stopped"], str) else "stopped"
        raise CannotStart("meter_stopped_run", [f"the meter has stopped run {run.split(':', 1)[-1]} ({code}); {meter_client.STOPPED}"])


def _budgets(lane: lanes.Lane) -> dict:
    """The lane's budgets as a run records them; the pipeline's wait only on a gate lane, as it will be used. How long
    a follower waits between runs (follow_hours) is no run's budget."""
    said = lane.budgets.model_dump(exclude={"pipeline_minutes", "follow_hours"})
    return said | ({"pipeline_minutes": lane.pipeline_minutes} if lane.repo.pipelines == "gate" else {})


def _lane(config: lanes.Config, name: str) -> lanes.Lane:
    if name not in config.lanes:
        raise CannotStart("no_such_lane", [f"there is no lane {name}"])
    return config.lanes[name]


def _context(config: lanes.Config, lane_name: str, run_id: str, file: Path, ledger: Ledger,
             services: Services | None) -> Context:
    lane = config.lanes[lane_name]
    ctx = Context(run_id=run_id, lane=lane, ticket_path=file, folder=home(config) / "runs" / run_id, ledger=ledger,
                  services=services or Services(sandboxes=Real(config.base), forge=forge.for_repo(lane.repo)),
                  base_image=config.base)
    ctx.product = carry.same_product(config, lane_name) if lane.carry else ()
    if config.notify is not None:
        ticket = ledger.run(run_id)
        ctx.notifier = notify.Notifier(config, run_id=run_id, ticket=ticket.ticket if ticket else file.stem,
                                       lane=lane_name, ticket_path=file)
    return ctx


def _judged(ledger: Ledger, run_id: str) -> bool:
    """Whether the run is one `airlock judge` made: it has no ticket to resume or give feedback to."""
    from . import judge      # here, not at the top: judge needs this module
    return judge.is_judge_run(ledger.events(run_id))


def _sweep(ctx: Context) -> None:
    """Delete every airlock sandbox on this machine that no live process owns. Never raises; says what it did
    only when there was something to say."""
    try:
        names = list(ctx.services.sandboxes.strays())
    except Exception as exc:
        ctx.event("swept", {"deleted": [], "list_failed": type(exc).__name__})   # the type only
        return
    deleted: list[str] = []
    for name in names:
        try:
            ctx.services.sandboxes.delete(name)
            deleted.append(name)
        except Exception:
            pass   # the next start tries again
    if deleted:
        ctx.event("swept", {"deleted": deleted})


def _killed_stage(events: list[Event]) -> Event | None:
    """The worker stage that was running when the engine died without its handlers (SIGKILL, a power cut): a
    stage_started with a trajectory and no end of its own. A stage that ended by a fault before its worker
    started has its fault and no end: it is not one."""
    open_: Event | None = None
    for event in events:
        body = event.body
        if event.kind == "stage_started":
            open_ = event if body.get("trajectory") else None
        elif open_ is not None and event.kind in ("stage_finished", "fault") and (
                body.get("stage"), body.get("iteration")) == (open_.body["stage"], open_.body["iteration"]):
            open_ = None
    return open_


def _replayed(trajectory: Path) -> tuple[float, int, str | None] | None:
    """The stage's spend and searches, counted from its trajectory as the watchdog counted them while it ran, and
    a note when the file could not be read (then nothing is counted). None when there is no trajectory: the stage
    makes it just before its worker starts, so the worker never did."""
    spend = prices.Spend()
    try:
        lines = open(trajectory, "rb")
    except FileNotFoundError:
        return None
    except OSError as exc:
        return 0.0, 0, f"the trajectory could not be read ({type(exc).__name__}); nothing of it is counted"
    reader = worker.Reader(Path(os.devnull), spend.call, spend.printed, spend.search_call)
    try:
        with lines:
            for line in lines:
                reader.feed(line)
    except OSError as exc:
        return 0.0, 0, f"the trajectory could not be read ({type(exc).__name__}); nothing of it is counted"
    finally:
        reader.close()
    return spend.usd, spend.searches, None


def spent(events: list[Event]) -> float:
    """What the run's stages have cost, as the ledger has it."""
    return sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")


def lasted(started: Event, last: Event) -> float:
    """The seconds between two events, or 0.0 when either has no time that can be read."""
    try:
        return round((datetime.fromisoformat(last.at) - datetime.fromisoformat(started.at)).total_seconds(), 1)
    except (ValueError, TypeError):
        return 0.0


def _settle_killed(ctx: Context, events: list[Event]) -> float:
    """Write the end the killed engine never wrote for its running worker stage, before anything else is decided,
    and return its cost. On a metered lane it is the larger of the trajectory's count and what the meter holds for
    the run beyond the ledger's sum, so the carry to the next worker stage does not count it again."""
    started = _killed_stage(events)
    if started is None:
        return 0.0
    replayed = _replayed(ctx.folder / started.body["trajectory"])
    if replayed is None:
        return 0.0   # the worker never started: nothing was spent, and nothing is recorded
    usd, searches, note = replayed
    if ctx.lane.budgets.cap == "meter" and ctx.meter_key is not None:
        ledger_usd = sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")
        try:
            usd = max(usd, (ctx.services.meter or meter_client).total(ctx.run_key) - ledger_usd)
        except meter_client.MeterDown:
            pass   # the trajectory's count stands; the first worker stage's carry asks again
    cost = round(usd, 6)
    ctx.event("stage_finished", {"stage": started.body["stage"], "iteration": started.body["iteration"],
                                 "signal": None, "output": {}, "duration_s": lasted(started, events[-1]), "cost_usd": cost,
                                 "ended_by": "killed", "searches": searches, **({"note": note} if note else {})})
    return cost


def _rounds(events: list[Event], folder: Path) -> tuple[list[int], tuple[tuple[int, str], ...]]:
    """The first iteration of each round, and each later round's feedback as it was kept in the run's folder. Text
    that is gone, or is not what the ledger's hash says was given, is never handed to a worker. A round that only gave
    the run more to spend has no text."""
    starts, given = [1], []
    for event in events:
        if event.kind != "feedback":
            continue
        body = event.body
        if body.get("carried_on") is True and body.get("file") is None:
            starts.append(body["from_iteration"])
            continue
        try:
            data = (folder / Path(body["file"]).name).read_bytes()
        except OSError:
            data = None
        if data is None or "sha256:" + hashlib.sha256(data).hexdigest() != body["hash"]:
            raise CannotStart("feedback_missing", [f"the feedback for round {body['round']} is not in the run's folder as it was given; "
                               f"put back {body['file']} in {folder}"])
        starts.append(body["from_iteration"])
        given.append((body["round"], crossing.feedback_text(data)))
    return starts, tuple(given)


def _go(config: lanes.Config, lane_name: str, run_id: str, file: Path, ledger: Ledger, services: Services | None,
        before: list[Event] | None) -> tuple[str, str]:
    """Run the graph from where the events say the run got to. The caller holds the run's lock."""
    lane = config.lanes[lane_name]
    ctx = _context(config, lane_name, run_id, file, ledger, services)
    ctx.rounds, ctx.feedback = _rounds(before or [], ctx.folder)
    ctx.tally.warned = warned(before or [])
    if lane.budgets.cap == "meter":
        # Random, and kept with the run: run ids start again in a project made again, and the meter's books do not.
        ctx.meter_key = _meter_key(before or []) or secrets.token_hex(8)
    # A stage the engine was killed in has its spend recorded first: everything after counts it.
    settled = _settle_killed(ctx, before) if before is not None else 0.0
    # Sandboxes the run left behind when it was interrupted, and what became of them.
    swept = {"swept": _clean_up(ctx)} if before is not None else {}
    keyed = {"meter_key": ctx.meter_key} if ctx.meter_key is not None else {}
    rounded = {"round": len(ctx.rounds)} if len(ctx.rounds) > 1 else {}
    ctx.event("run_started", {"ticket": tickets.load(file).id, "lane": lane_name,
                              "graph_hash": config.graph_hash(lane_name), "budgets": _budgets(lane),
                              "resumed": before is not None, **keyed, **swept, **rounded})
    # Then whatever any other run on this machine left and will never come back for.
    _sweep(ctx)
    before = before or []
    done = recorded(before)
    _untaken(done)
    # Counted from the runner's own events, the way the runner counts them while it runs.
    spent = settled + sum(event.body.get("cost_usd") or 0.0 for event in before if event.kind == "stage_finished")
    if lane.budgets.cap == "meter":
        # What the meter booked for the run beyond the ledger's sum goes to the first worker stage from here.
        ctx.meter_last = spent
    restarts = [event.body.get("allowance") for event in before
                if event.kind == "fault" and event.body["response"] == "fresh_worker"]
    # Each time the network came back, a stage was run again: the lane's network.reruns count across resumes too.
    reruns = sum(1 for event in before if event.kind == "network_back")
    runner = Runner(ctx, specs.placed(graph.parse(config.graphs[lane.graph]), lane), recorded=done, spent=spent,
                    fresh_restarts=restarts.count(None), sleeps=restarts.count("heartbeat"), reruns=reruns)
    return runner.run()


def warned(events: list[Event]) -> float:
    """The highest limit the owner has been told the run is near."""
    return max((event.body["most_usd" if event.body.get("raised") else "limit_usd"] for event in events
                if event.kind == "limit_near"), default=0.0)


def _branch_of(ledger: Ledger, run_id: str) -> str:
    """The branch a run was prepared with, as it recorded it; ticket/<run id> for a run that recorded none."""
    prepared = recorded(ledger.events(run_id)).get(("prepare", 0))
    branch = prepared[1].get("branch") if prepared is not None else None
    return branch if isinstance(branch, str) else f"ticket/{run_id}"


def _awaiting_review(lane: lanes.Lane, lane_name: str, starting: str, ledger: Ledger, asked: forge.Forge,
                     only: tuple[str, ...] | None = None) -> list[tuple[str | None, str]]:
    """Why this ticket may not start yet: another ticket of the lane passed, or was handed back, and its pull request
    is still open. A ticket builds on reviewed work, so it waits for the review. A merged or a closed one holds
    nothing back. Each with the run that holds the lane; None when the forge could not be asked. With `only`, just those
    runs are asked about: a follower looks every minute, and need not ask about every run the lane ever made."""
    found: list[tuple[str | None, str]] = []
    for run in ledger.runs():
        if run.lane != lane_name or run.ticket == starting or (only is not None and run.run_id not in only):
            continue
        ended = summarise(ledger.events(run.run_id))
        # A later round that is going or stopped still has the pull request its run carries on.
        in_round = ended.round > 1 and ended.result in (None, "stopped")
        if ended.result != "passed" and not (ended.result == "failed" and ended.handed_back) and not in_round:
            continue
        try:
            state = asked.pr_state(lane.repo.name, _branch_of(ledger, run.run_id))
        except (forge.Unreachable, Fault) as exc:
            said = watch.one_line((str(exc).strip().splitlines() or [type(exc).__name__])[0], watch.LONG)
            return [(None, f"whether the pull request of {run.run_id} is still open could not be asked "
                           f"({said}); nothing was started")]   # the next would be asked the same way
        if state == "open" and in_round:
            found.append((run.run_id, f"{run.ticket} is in round {ended.round} as {run.run_id} and its pull request is "
                                      f"still open; let the round end, then merge or close it, then run {starting}"))
        elif state == "open" and ended.result == "passed":
            found.append((run.run_id, f"{run.ticket} passed as {run.run_id} and its pull request is still open; "
                                      f"merge or close it, then run {starting}"))
        elif state == "open":
            found.append((run.run_id, f"{run.ticket} was handed back as {run.run_id} and its pull request is still "
                                      f"open; give it feedback, or merge or close it, then run {starting}"))
    return found


def _refused(config_path: Path, command: str, exc: CannotStart, known: dict) -> None:
    """Tell the lane file's receiver of a refusal, by its code and what was known: never its words. Never raises."""
    tell(config_path, "run_refused", known, lambda plain: view.refused(
        command, exc.code, held_by=exc.held_by, title=known.get("title"),
        problems=len(exc.problems) if exc.code == "lane_file" else None, **plain))


def tell(config_path: Path, kind: str, known: dict, made: Callable[[dict], dict]) -> None:
    """Send a notification that no ledger event stands behind: a refusal, or a follower's. `made` is given the lane,
    run and ticket in `known`, each only if plain. Nothing is sent when the lane file cannot be read, names no
    receiver, or names one its check refuses; one that fails is a line on standard error. Never raises."""
    try:
        config = lanes.load(config_path)
    except lanes.LaneError:
        return   # nothing can be sent; the refusal is on standard error as it always was
    try:
        if (config.notify is None or kind not in config.notify.events
                or lanes.notify_problems(config, missing=False)):
            return
        plain = {key: value if isinstance(value := known.get(key), str) and _PLAIN.fullmatch(value) else None
                 for key in ("lane", "run_id", "ticket")}
        sent = notify.send(config, made(plain))
    except Exception as error:
        print(f"notify: {kind}: not sent ({type(error).__name__})", file=sys.stderr)
        return
    if not sent.started:
        print(f"notify: {kind}: could not start", file=sys.stderr)
    elif sent.timed_out:
        print(f"notify: {kind}: timed out", file=sys.stderr)
    elif sent.exit_status != 0:
        print(f"notify: {kind}: exit status {sent.exit_status}", file=sys.stderr)


def _ticket_known(known: dict, file: Path) -> None:
    try:
        found = tickets.load(file)
    except tickets.TicketError:
        return
    known.update(ticket=found.id, title=found.title)


def start(config_path: Path, lane: str, ticket: str | None = None, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None, whole: bool = False) -> tuple[str, str, str]:
    """Run the named ticket, or the next one with no run yet. Returns the run id, the result and its reason."""
    known: dict = {"lane": lane}
    try:
        from . import follow     # here, not at the top: follow needs this module
        follow.refuse_beside(config_path, lane)
        return _start(config_path, lane, ticket, services, on_run, known, whole)
    except CannotStart as exc:
        _refused(config_path, "run", exc, known)
        raise


def _start(config_path: Path, lane: str, ticket: str | None, services: Services | None,
           on_run: Callable[[str], None] | None, known: dict, whole: bool = False,
           stopping: Callable[[], str | None] | None = None) -> tuple[str, str, str]:
    config = _checked(config_path)
    _one_spec(config, lane)
    if whole and lane not in config.agree:
        raise CannotStart("other", [f"--whole is for an agreement lane's chunk; lane {lane} is not an agreement lane"])
    if lane in config.joint:
        if ticket is not None:
            raise CannotStart("joint_lane", [f"lane {lane} is a joint lane and has no tickets; run it without naming one"])
        from . import joint      # here, not at the top: joint needs this module
        return joint.start(config, lane, services=services, on_run=on_run)
    if lane in config.agree:
        from . import agreement  # here, not at the top: agreement needs this module
        return agreement.start(config, lane, ticket, services=services, on_run=on_run, whole=whole,
                               stopping=stopping)
    _lane(config, lane)
    _meter_ready(config.lanes[lane], services)
    path = home(config) / "ledger.db"
    ledger = Ledger(path) if path.is_file() else None
    try:
        file = _ticket_file(config.lanes[lane], lane, ticket, ledger)
        _ticket_known(known, file)
        if ledger is not None:
            asked = services.forge if services is not None else forge.for_repo(config.lanes[lane].repo)
            if waiting := _awaiting_review(config.lanes[lane], lane, tickets.load(file).id, ledger, asked):
                held, lines = waiting[0][0], [line for _, line in waiting]
                if held is None:
                    raise CannotStart("other", lines, unasked=True)
                raise CannotStart("lane_held", lines, held_by=held, holds=tuple(run for run, _ in waiting))
        made_home(config)   # also for a folder an older airlock made without its .gitignore
        ledger = ledger or Ledger(path)
        run_id = ledger.new_run(tickets.load(file).id, lane, config.graph_hash(lane))
        if on_run is not None:
            on_run(run_id)
        with locked(home(config) / "runs" / run_id):
            return run_id, *_go(config, lane, run_id, file, ledger, services, None)
    finally:
        if ledger is not None:
            ledger.close()


def allow(config_path: Path, run_id: str, usd: float) -> tuple[float, float]:
    """Raise the limit of a run that is going, for that run alone, to usd in all: what it has spent
    included, and never above the lane's hard_usd. The run reads it from the ledger before it would stop for spend.
    Returns the limit before and the new one."""
    config = lanes.load(config_path)
    path = home(config) / "ledger.db"
    if not path.is_file():
        raise CannotStart("no_such_run", [f"there is no run {run_id}"])
    if (changed := broken(path)) is not None:
        raise CannotStart("lane_file", [changed])
    ledger = Ledger(path)
    try:
        run = ledger.run(run_id)
        if run is None:
            raise CannotStart("no_such_run", [f"there is no run {run_id}"])
        if run.lane not in config.agree and run.lane not in config.lanes:
            raise CannotStart("other", [f"run {run_id} is not of a ticket or agreement lane of this file, so it has no "
                                        "limit to raise"])
        if not is_locked(home(config) / "runs" / run_id):
            raise CannotStart("other", [f"run {run_id} is not going; `airlock resume {run_id} --usd N` carries on one that "
                                        "stopped at its limit"])
        events = ledger.events(run_id)
        # The run holds to the lane file as it was when it started, so its own record of the budgets is the one to ask.
        said = next((event.body.get("budgets") for event in reversed(events) if event.kind == "run_started"), None)
        try:
            budgets = (lanes.AgreeBudgets if run.lane in config.agree else lanes.Budgets).model_validate(said)
        except ValueError:
            raise CannotStart("other", [f"run {run_id} has not recorded its budgets"]) from None
        before = max(budgets.ticket_usd, min(allowed(events), budgets.hard()))
        raised(ledger, run_id, usd, before, budgets.hard())
        return before, usd
    finally:
        ledger.close()


def raised(ledger: Ledger, run_id: str, usd: float, above: float, most: float) -> None:
    """Record the owner's new limit for the run, when it is one the run can have."""
    may_be(usd, above, most)
    ledger.add(run_id, "allowed", {"usd": usd})


def may_be(usd: float, above: float, most: float) -> None:
    """Refuse a new limit for a run that it cannot have; nothing is written."""
    if not math.isfinite(usd) or usd <= above:
        raise CannotStart("other", [f"--usd is the most the run may spend in all, and must be above ${above:.2f}; nothing "
                                    "was changed"])
    if usd > most:
        raise CannotStart("other", [f"--usd cannot be above the lane's hard_usd, ${most:.2f}; nothing was changed"])


def limit(lane: lanes.Lane | lanes.Agreement, events: list[Event]) -> float:
    """What the run may spend in all, by its lane and what it has been allowed since."""
    return max(lane.budgets.ticket_usd, min(allowed(events), lane.budgets.hard()))


def resume(config_path: Path, run_id: str, *, services: Services | None = None,
           usd: float | None = None) -> tuple[str, str]:
    """Carry a run on from the first stage that did not finish. The lane, ticket and hidden tests are read afresh. A
    run that ended on its cost limit is given a new one, usd in all: an agreement run goes on where it was, and a
    ticket's in a new round of the same branch and pull request."""
    known: dict = {"run_id": run_id}
    try:
        return _resume(config_path, run_id, services, known, usd)
    except CannotStart as exc:
        _refused(config_path, "resume", exc, known)
        raise


def _named_run(known: dict, run: Run, config: lanes.Config) -> None:
    """What a refusal may say of a named run once it is found: its lane, ticket and the ticket's title."""
    known.update(lane=run.lane, ticket=run.ticket)
    lane = config.lanes.get(run.lane)
    if lane is not None:
        for file in tickets.load_all(lane.tickets):
            try:
                if tickets.load(file).id == run.ticket:
                    _ticket_known(known, file)
                    return
            except tickets.TicketError:
                continue


def _resume(config_path: Path, run_id: str, services: Services | None, known: dict,
            usd: float | None = None) -> tuple[str, str]:
    try:
        config = lanes.load(config_path)
    except lanes.LaneError as exc:
        raise CannotStart("lane_file", exc.problems) from None
    path = home(config) / "ledger.db"
    if not path.is_file():
        raise CannotStart("no_such_run", [f"there is no run {run_id}"])
    if (changed := broken(path)) is not None:   # before its events are read: a changed one may not be readable
        raise CannotStart("lane_file", [changed])
    made_home(config)
    ledger = Ledger(path)
    try:
        run = ledger.run(run_id)
        if run is None:
            raise CannotStart("no_such_run", [f"there is no run {run_id}"])
        _named_run(known, run, config)
        if run.lane in config.joint:
            raise CannotStart("joint_lane", [f"run {run_id} is a joint lane's and is not resumed; run the lane again"])
        if run.lane in config.agree:
            from . import agreement  # here, not at the top: agreement needs this module
            with _resumable(home(config) / "runs" / run_id):
                return agreement.resume(_checked(config_path), run, ledger, services, usd)
        if _judged(ledger, run_id):
            raise CannotStart("other", [f"run {run_id} is a judge run and is not resumed; judge again: "
                                        f"airlock judge --lane {run.lane}"])
        if usd is not None:
            with _resumable(home(config) / "runs" / run_id):
                return _more(_checked(config_path), run, ledger, services, usd)
        with _resumable(home(config) / "runs" / run_id):
            # Read under the lock: a runner that held it until a moment ago may have ended the run.
            events = ledger.events(run_id)
            ended = summarise(events)
            if ended.result in ("passed", "failed"):
                if not ended.closed:
                    # Killed after its result and before its clean-up: nothing else will delete what it left.
                    # No stage runs, so the ticket is never read and need not still be there.
                    _lane(config, run.lane)
                    ctx = _context(config, run.lane, run_id, Path(run.ticket), ledger, services)
                    ctx.event("run_closed", _clean_up(ctx))
                more = (f"; `airlock resume {run_id} --usd N` carries it on" if ended.handed_back and ended_on_money(events)
                        else "")
                raise CannotStart("run_ended", [f"run {run_id} has ended: {ended.result}; name its ticket to run it again"
                                                + more])
            config = _checked(config_path)
            _one_spec(config, run.lane)
            key = _meter_key(events)
            _meter_ready(_lane(config, run.lane), services, f"{key}:{run_id}" if key is not None else None)
            file = _ticket_file(_lane(config, run.lane), run.lane, run.ticket, None)
            return _go(config, run.lane, run_id, file, ledger, services, events)
    finally:
        ledger.close()


MONEY = ("over_budget", "budget_spent")   # what a run ended on when it reached its cost limit


def ended_on_money(events: list[Event]) -> bool:
    """Whether the run's latest ending was its cost limit."""
    code = next((event.body.get("code") for event in reversed(events) if event.kind == "graph_result"), None)
    return code in MONEY


def _more(config: lanes.Config, run: Run, ledger: Ledger, services: Services | None, usd: float) -> tuple[str, str]:
    """Carry on a ticket's run that ended on its cost limit, with a new one for this run alone: a new round, with a fresh
    worker from the branch as it was handed back. The caller holds the run's lock. Nothing is changed when it cannot."""
    lane, events = _lane(config, run.lane), ledger.events(run.run_id)
    _one_spec(config, run.lane)
    ended = summarise(events)
    if ended.result == "stopped" or ended.result is None:
        raise CannotStart("other", [f"run {run.run_id} did not end on its cost limit; resume it without --usd, and use "
                                    f"`airlock allow {run.run_id} --usd N` while it goes"])
    if ended.result != "failed" or not ended_on_money(events):
        raise CannotStart("other", [f"run {run.run_id} did not end on its cost limit, so --usd has nothing to carry on; "
                                    f"`airlock feedback {run.run_id} FILE` carries on one that was handed back"])
    return _another_round(config, run, ledger, services, events, None, usd)


def _another_round(config: lanes.Config, run: Run, ledger: Ledger, services: Services | None, events: list[Event],
                   text: bytes | None, usd: float | None) -> tuple[str, str]:
    """Carry an ended run on in its pull request, with the owner's words, a new limit, or both."""
    lane, run_id, folder = config.lanes[run.lane], run.run_id, home(config) / "runs" / run.run_id
    asked = services.forge if services is not None else forge.for_repo(lane.repo)
    if problems := _carried_on(lane, run_id, events, folder, asked, usd):
        raise CannotStart("other", problems)
    key = _meter_key(events)
    _meter_ready(lane, services, f"{key}:{run_id}" if key is not None else None)
    file = _ticket_file(lane, run.lane, run.ticket, None)
    ended = summarise(events)
    if not ended.closed:
        # Killed after its result and before its clean-up: that is done before the new round starts.
        ctx = _context(config, run.lane, run_id, file, ledger, services)
        ctx.event("run_closed", _clean_up(ctx))
    number = ended.round + 1
    last = max((event.body["iteration"] for event in events if event.kind in ("stage_started", "stage_finished")), default=0)
    if usd is not None:
        ledger.add(run_id, "allowed", {"usd": usd})
    if text is None:
        ledger.add(run_id, "feedback", {"round": number, "file": None, "carried_on": True, "from_iteration": last + 1})
    else:
        kept = folder / f"feedback-{number}.md"
        kept.write_bytes(text)   # the very bytes that are hashed
        ledger.add(run_id, "feedback", {"round": number, "file": kept.name,
                                        "hash": "sha256:" + hashlib.sha256(text).hexdigest(), "from_iteration": last + 1})
    return _go(config, run.lane, run_id, file, ledger, services, ledger.events(run_id))


def _misplaced(path: Path, config: lanes.Config) -> str | None:
    """Why a feedback file may not be taken from where it is: the owner's words are trusted, but a file that sits
    among airlock's run records, the hidden tests, the tickets or a credential is a slip, and would cross whole.
    Asked of the file system, as the spec folder's checks are."""
    if lanes.inside(path, home(config)):
        return f"{path} is inside airlock's own run records ({home(config)}); give a file of your own words"
    holdouts = [each.holdouts for each in (*config.lanes.values(), *config.joint.values())]
    if any(lanes.inside(path, each) for each in holdouts):
        return f"{path} is inside the hidden tests; a worker must never be handed them"
    if any(lanes.inside(path, each.tickets) for each in config.lanes.values()):
        return f"{path} is inside a tickets folder; give the feedback in a file of its own"
    agreed = [folder for each in config.agree.values()
              for folder in (each.agree.cases, each.agree.answers, each.agree.format)]
    if any(lanes.inside(path, each) for each in agreed):
        return (f"{path} is inside an agreement lane's cases or answers; it is hidden-test material and must never "
                "cross to a worker")
    if any(lanes.inside(path, each.parent) for each in lanes.credential_files(config)):
        return f"{path} is in a credential file's folder; a worker must never be handed a credential"
    return None


def _given(path: Path, config: lanes.Config) -> bytes:
    """The owner's feedback from the file, as it may cross to a worker, as the bytes that are kept and hashed. Only
    a regular file is opened, and never more of it than the limit and one byte is read."""
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise CannotStart("feedback_unreadable", [f"the feedback file {path} is not a regular file"])
        if (why := _misplaced(path, config)) is not None:
            raise CannotStart("feedback_unreadable", [why])
        # Not blocking: a file that became a pipe after the look above is not waited on.
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise CannotStart("feedback_unreadable", [f"the feedback file {path} is not a regular file"])
            data = os.read(handle, crossing.MAX_FEEDBACK_BYTES + 1)
        finally:
            os.close(handle)
    except OSError as exc:
        raise CannotStart("feedback_unreadable",
                          [f"the feedback file {path} cannot be read ({type(exc).__name__})"]) from None
    try:
        return crossing.feedback_text(data).encode()
    except ValueError as exc:
        raise CannotStart("feedback_unreadable", [f"{path}: {exc}"]) from None


def _carried_on(lane: lanes.Lane, run_id: str, events: list[Event], folder: Path, asked: forge.Forge,
                usd: float | None = None) -> list[str]:
    """Why the run cannot carry on in its pull request, or nothing when it can. A run that has not ended raises, and so
    does a new limit, usd in all, that it cannot have."""
    ended = summarise(events)
    if ended.result not in ("passed", "failed"):
        state = "stopped" if ended.result == "stopped" else "interrupted"
        raise CannotStart("run_still_going",
                          [f"run {run_id} has not ended ({state}); resume it first with `airlock resume {run_id}`"])
    if ended.result == "failed" and not ended.handed_back:
        return [f"run {run_id} failed ({watch.one_line(ended.reason, watch.LONG)}) with no pull request to carry on; "
                "name its ticket to run it again"]
    so_far, most = spent(events), limit(lane, events)
    if usd is not None:
        may_be(usd, max(so_far, most), lane.budgets.hard())
    elif so_far >= most:
        return [f"the ticket's cost limit is spent: ${so_far:.2f} of ${most:.2f}; nothing was changed; say how much it may "
                f"spend in all with `airlock feedback {run_id} FILE --usd N` (at most ${lane.budgets.hard():.2f}, the lane's "
                "hard_usd), or raise ticket_usd in the lane file"]
    prepared = recorded(events).get(("prepare", 0))
    if prepared is None:
        return [f"run {run_id} has no clone to carry on from; name its ticket to run it again"]
    branch = prepared[1]["branch"]
    try:
        state = asked.pr_state(lane.repo.name, branch)
        tip = asked.branch_tip(lane.repo.name, branch)
    except (forge.Unreachable, Fault) as exc:
        said = watch.one_line((str(exc).strip().splitlines() or [type(exc).__name__])[0], watch.LONG)
        return [f"whether the pull request of {run_id} is still open could not be asked ({said}); nothing was changed"]
    if state != "open":
        return [f"the pull request of {run_id} is {state or 'not there'}; feedback carries on an open pull request only"]
    try:
        pushed = gitio.rev(Path(prepared[1]["clone"]), branch)
    except gitio.GitError:
        return [f"run {run_id}'s clone in {folder} cannot be read; name its ticket to run it again"]
    if tip != pushed:
        return [f"the branch has commits airlock did not make: {branch} is not at {pushed[:12]}, which airlock last "
                "pushed; nothing was changed"]
    return []


def feedback(config_path: Path, run_id: str, path: Path, *, services: Services | None = None,
             usd: float | None = None) -> tuple[str, str]:
    """Give a run that ended with a pull request the owner's answer, and carry it on in a new round: the same ticket,
    run, branch and pull request, and with usd a new limit in all for this run. Nothing is changed when it cannot."""
    known: dict = {"run_id": run_id}
    try:
        return _feedback(config_path, run_id, path, services, known, usd)
    except CannotStart as exc:
        _refused(config_path, "feedback", exc, known)
        raise


def _feedback(config_path: Path, run_id: str, path: Path, services: Services | None, known: dict,
              usd: float | None = None) -> tuple[str, str]:
    config = _checked(config_path)
    text = _given(path, config)
    path_db = home(config) / "ledger.db"
    if not path_db.is_file():
        raise CannotStart("no_such_run", [f"there is no run {run_id}"])
    ledger = Ledger(path_db)
    try:
        run = ledger.run(run_id)
        if run is None:
            raise CannotStart("no_such_run", [f"there is no run {run_id}"])
        _named_run(known, run, config)
        if run.lane in config.joint:
            raise CannotStart("joint_lane", [f"run {run_id} is a joint lane's; feedback is for a ticket lane's run"])
        if _judged(ledger, run_id):
            raise CannotStart("other", [f"run {run_id} is a judge run; feedback is for a ticket's run"])
        if run.lane in config.agree:
            from . import agreement  # here, not at the top: agreement needs this module
            if usd is not None:
                raise CannotStart("other", ["--usd goes with feedback on a ticket's run; `airlock resume RUN --usd N` carries "
                                            "on an agreement run that stopped at its limit"])
            try:
                return agreement.feedback(config, run, text, ledger, services)
            except Busy:
                raise CannotStart("run_still_going",
                                  [f"run {run_id} is still going; give it feedback once it has ended"]) from None
        _lane(config, run.lane)
        _one_spec(config, run.lane)
        try:
            with locked(home(config) / "runs" / run_id):
                return _another_round(config, run, ledger, services, ledger.events(run_id), text, usd)
        except Busy:
            raise CannotStart("run_still_going",
                              [f"run {run_id} is still going; give it feedback once it has ended"]) from None
    finally:
        ledger.close()


def explain(config_path: Path, run_id: str, *, services: Services | None = None) -> dict:
    """Run a handed-back agreement run's explainer again, by hand. Returns what the explain stage recorded."""
    config = _checked(config_path)
    path_db = home(config) / "ledger.db"
    if not path_db.is_file():
        raise CannotStart("no_such_run", [f"there is no run {run_id}"])
    ledger = Ledger(path_db)
    try:
        run = ledger.run(run_id)
        if run is None:
            raise CannotStart("no_such_run", [f"there is no run {run_id}"])
        if run.lane not in config.agree:
            raise CannotStart("other", [f"run {run_id} is not an agreement lane's; only a handed-back agreement run "
                                        "is explained"])
        from . import agreement  # here, not at the top: agreement needs this module
        try:
            return agreement.explain_again(config, run, ledger, services)
        except Busy:
            raise CannotStart("run_still_going", [f"run {run_id} is still going; explain it once it has ended"]) from None
    finally:
        ledger.close()
