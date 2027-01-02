"""An agreement lane's run: its readers side by side, each a worker stage in a fresh sandbox, then a comparison on the
host. A fixed graph, walked by the same runner as any other. The run is named after the chunk it reads."""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from . import agreement_files, clarify, control, forge, lanes, maps, marks, notify, pool, proof, sessions
from .context import Context, Services, allowed
from .graph import Choice, Fail, Later, Loop, Node, StageNode, StageSpec, Together
from .ledger import Ledger, Run
from .runner import Runner
from .sandboxes import Real
from .scenarios import Batch, older
from .specs import SPECS
from .stages import (
    STAGES,
    Stage,
    compare_answers,
    explain,
    implement,
    packs,
    play_map,
    read,
    recheck,
    judge_bases,
    write_cases,
    write_scenarios,
)
from .summary import summarise


def graph(readers: int, scenarios: bool = False, explain: bool = False, recheck: bool = False,
          judge: bool = False, relook: bool = False, pooled: tuple[str, ...] = (),
          checked: tuple[str, ...] = (), judge_all: bool = False,
          most: int = 1, mapped: bool = False) -> tuple[Node, ...]:
    """Each reader once, side by side, then the comparison. A round that does not agree fails the run as handed back. With
    `scenarios`, an agreed chunk's scenarios are then written into the hidden tests. With `explain`, a round that does
    not agree is explained first; the explainer has one signal, so the run is handed back whatever it did. With
    `recheck`, the checker runs first and the readers read only the cases it listed; on `whole` they read them all.
    With `judge` (and `scenarios`), the written scenarios then judge the base branch of each ticket lane that uses
    them; what that finds never changes the agreement run's result. With `relook`, a round that splits on a few
    cases has them read again by fresh readers, once, before the chunk is handed back.

    In a pool (`pooled`, its chunks in name order), each chunk in `checked` has a checker of its own, recheck-<n>
    for the chunk's place in the pool, and a pool that is handed back is explained first and then still writes the
    scenarios of the chunks that agreed: should writing them fail, the hand-back has been explained all the same.
    With `judge_all`, earlier pools of the same `airlock run` have left scenarios to judge with, so the last one
    judges whether or not it agrees.

    With `mapped`, the `map` stage comes before the checkers and says which tests they look at. When it gives `picked`,
    those are shared out to as many checkers as it says, pack-<n>, and each chunk's own stage then gathers its list from
    them; on `unused` the checkers are as they are without it.

    Each iteration of the loop is one session: every reader once, on the same cases (sessions.py). `most` is the most
    sessions one look at every case can take; the comparison says `more` while cases are left to read."""
    reads = tuple(StageNode(f"read-{number}", {"reader": number}) for number in range(1, readers + 1))
    if pooled:
        checks = tuple(StageNode(f"recheck-{place}", {"chunk": chunk})
                       for place, chunk in enumerate(pooled, start=1) if chunk in checked)
        recheck = bool(checks)
    else:
        checks = (StageNode("recheck"),) if recheck else ()
    as_ever = (Together(checks),) if len(checks) > 1 else checks
    first: tuple[Node, ...] = as_ever
    if mapped and checks:

        def after(ctx: object) -> tuple[StageNode | Together, ...]:
            if (found := play_map.used(ctx)) is None:
                return as_ever
            packed = tuple(StageNode(packs.stage(number), {"pack": number}) for number in range(1, found["packs"] + 1))
            return (*((Together(packed),) if packed else ()), *checks)

        first = (StageNode(play_map.STAGE, {"chunks": list(checked)} if pooled else {}), Later(after))
    written = (StageNode("scenarios"),) if scenarios else ()
    judged = (StageNode("judge"),) if judge and scenarios else ()
    return (*first,
            # A look at more cases than one session holds takes several. With recheck, a sample of the carried cases that differs reads the rest of the chunk in another
            # iteration; with relook, the cases a round split on are read by fresh readers in another. A round that
            # did not agree reads nothing more.
            Loop("once", (1 + recheck + relook) * (most + 1 if most > 1 else 1),
                 (Together(reads), StageNode("compare", repeat_on=("more", *(("sample_differs",) if recheck else ()),
                                                          *(("split",) if relook else ())),
                                    end_on=("not_agreed",))),
                 ("compare", "agreed")),
            Choice("once", (*written, *judged),
                   (*((StageNode("explain"),) if explain else ()), *(written if pooled else ()),
                    *(judged if pooled and judge_all else ()), Fail("not_agreed"))))


def stages(readers: int, pooled: int = 0, packed: int = 0) -> dict[str, Stage]:
    return {**STAGES, **{f"read-{number}": Stage(read.run) for number in range(1, readers + 1)},
            "compare": Stage(compare_answers.run), "scenarios": Stage(write_scenarios.run), "explain": Stage(explain.run),
            "recheck": Stage(recheck.run), "judge": Stage(judge_bases.run),
            **{f"recheck-{place}": Stage(recheck.run) for place in range(1, pooled + 1)},
            play_map.STAGE: Stage(play_map.run),
            **{packs.stage(number): Stage(packs.run) for number in range(1, packed + 1)}}


def specs(readers: int, pooled: int = 0, packed: int = 0) -> dict[str, StageSpec]:
    # Not a worker stage to the runner: every way the checker ends goes on to the readers.
    checker = StageSpec(("touched", "whole"), continues=frozenset({"whole"}))
    return {**SPECS, **{f"read-{number}": StageSpec(("done",), worker=True) for number in range(1, readers + 1)},
            "compare": StageSpec(("agreed", "not_agreed", "sample_differs", "split", "more")), "scenarios": StageSpec(("written",)),
            # Not a worker stage to the runner: its own cap is checked inside it, so a spent limit cannot turn a
            # handed-back run into a failed one.
            "explain": StageSpec(("done",)),
            "recheck": checker, **{f"recheck-{place}": checker for place in range(1, pooled + 1)},
            # Whatever the map finds, the run goes on: without it, every older test is checked.
            play_map.STAGE: StageSpec(("picked", "unused"), continues=frozenset({"unused"})),
            **{packs.stage(number): checker for number in range(1, packed + 1)},
            # Always judged: what the judge runs find is for the owner, and never decides the agreement run.
            "judge": StageSpec(("judged",))}


def _chunk(lane: lanes.Agreement, name: str, wanted: str) -> str:
    if wanted not in agreement_files.chunks(lane.agree.cases):
        raise control.CannotStart("no_such_ticket", [f"there is no chunk {wanted} in {lane.agree.cases}"])
    return wanted


def waiting(lane: lanes.Agreement) -> list[str]:
    """The chunks a run with no chunk named takes, in name order: every chunk never agreed, and every chunk agreed on
    another specification than the folder holds now."""
    try:
        stale = set(stale_chunks(lane.agree, implement.spec_hash(lane.agree.spec)))
    except implement._Unfit:
        stale = set()   # the readers' stage says why
    return [chunk for chunk in agreement_files.chunks(lane.agree.cases)
            if chunk in stale or not (lane.agree.answers / chunk / "latest").is_file()]


def _sizes(lane: lanes.Agreement, chunk: str) -> list[int]:
    """The bytes of each of the chunk's cases. A chunk whose cases cannot be listed counts as one that fills a session:
    the readers' stage says why."""
    limit = agreement_files.limits(lane.agree)
    try:
        return [path.stat().st_size for _, path in agreement_files.case_files(lane.agree.cases, chunk, limit)]
    except (agreement_files.CasesError, OSError):
        return [limit.chunk_bytes]


def _size(lane: lanes.Agreement, chunk: str) -> int:
    return sum(_sizes(lane, chunk))


def pools(lane: lanes.Agreement, chunks: list[str], checked: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """The runs that take the chunks. Every chunk in `checked` goes into the first run, however many there are: its
    checker leaves few of its cases to read, and those are shared among the run's sessions with every other chunk's.
    The chunks sure to be read whole are split, in name order, into as few runs as one session each can hold, so that
    reading everything again is never held to one run's limit; the emptiest place, the last, joins the checked ones."""
    limit = agreement_files.limits(lane.agree).chunk_bytes
    few = [chunk for chunk in chunks if chunk in checked and recheck.carries(lane.agree, chunk)]
    found: list[tuple[str, ...]] = []
    current: list[str] = []
    count = size = 0
    for chunk in [each for each in chunks if each not in few]:
        own = _sizes(lane, chunk)
        if current and (size + sum(own) > limit or count + len(own) > sessions.MAX_CASES):
            found.append(tuple(current))
            current, count, size = [], 0, 0
        current.append(chunk)
        count, size = count + len(own), size + sum(own)
    if few:
        return [tuple(sorted([*few, *current])), *found]
    return [*found, tuple(current)] if current else found


def _budgets(lane: lanes.Agreement) -> dict:
    return lane.budgets.model_dump()


def context(config: lanes.Config, name: str, run_id: str, chunk: str, ledger: Ledger,
            services: Services | None, chunks: tuple[str, ...] = ()) -> Context:
    """The run's context. A pool's ticket is `pool`, and its chunks are in ctx.chunks."""
    lane = config.agree[name]
    folder = control.home(config) / "runs" / run_id
    ctx = Context(run_id=run_id, lane=lane, ticket_path=lane.agree.cases / chunk, folder=folder, ledger=ledger,
                  services=services or Services(sandboxes=Real(config.base), forge=forge.Local()),
                  base_image=config.base)
    ctx.given = services
    ctx.chunks = tuple(chunks)
    return ctx


def go(config: lanes.Config, name: str, ctx: Context, *, resumed: bool = False, spent: float = 0.0,
       rounds: list[int] | None = None, meter_key: str | None = None, rechecked: bool = False,
       checked: tuple[str, ...] = (), before: list | None = None, swept: dict | None = None,
       mapped: dict | None = None) -> tuple[str, str]:
    """Walk the lane's graph for the run in ctx, from the round's first iteration. The caller holds the run's lock.
    With `rechecked`, the checker runs first; in a pool, the chunks in `checked` each have a checker of their own. A
    feedback round never checks the chunk it was given feedback on: the spec changed again, and every case is
    read. `before` is what a resumed run's round has recorded: what it finished is not run again. `mapped` is what the
    run records of its map (maps.asked): one that has a use for it starts with the `map` stage."""
    lane = config.agree[name]
    ctx.batch = ctx.batch or Batch()
    ctx.rounds = rounds or [1]
    if lane.budgets.cap == "meter":
        ctx.meter_key = meter_key or secrets.token_hex(8)
        ctx.meter_last = spent
    if config.notify is not None:
        ctx.notifier = notify.Notifier(config, run_id=ctx.run_id, ticket=ctx.ticket_path.name, lane=name)
    keyed = {"meter_key": ctx.meter_key} if ctx.meter_key is not None else {}
    rounded = {"round": len(ctx.rounds)} if len(ctx.rounds) > 1 else {}
    pooled = {"chunks": list(ctx.chunks), **({"checked": list(checked)} if checked else {})} if ctx.chunks else {}
    ctx.event("run_started", {"ticket": ctx.ticket_path.name, "lane": name, "graph_hash": config.agree_hash(name),
                              "budgets": _budgets(lane), "resumed": resumed,
                              "agree": {"readers": [each.model for each in lane.agree.readers],
                                        **({"recheck": lane.agree.recheck.model} if rechecked or checked else {})},
                              **({"map": mapped} if mapped is not None else {}), **pooled, **keyed, **rounded, **_inputs(lane, pool.chunks(ctx)),
                              **({"swept": swept} if swept is not None else {})})
    control._sweep(ctx)
    count = len(lane.agree.readers)
    made = graph(count, lane.agree.scenarios is not None, lane.agree.explain is not None, rechecked,
                 lane.agree.judge and ctx.batch.last, lane.agree.relook is not None, ctx.chunks, checked,
                 judge_all=bool(ctx.batch.done or ctx.batch.owed),
                 most=sessions.many((size for chunk in pool.chunks(ctx) for size in _sizes(lane, chunk)),
                                    agreement_files.limits(lane.agree).chunk_bytes),
                 mapped=mapped is not None and "unused" not in mapped)
    ctx.config = config
    places = len(ctx.chunks)
    # As many packs as there could be: a pack ends at so many tests, at a chunk's bytes, or where the older rules change.
    packed = 0 if mapped is None else mapped.get("older", 0)
    before = before or []
    ctx.tally.warned = control.warned(before)
    restarts = [event.body.get("allowance") for event in before
                if event.kind == "fault" and event.body["response"] == "fresh_worker"]
    return Runner(ctx, made, stages=stages(count, places, packed), specs=specs(count, places, packed), spent=spent,
                  recorded=control.recorded(before), fresh_restarts=restarts.count(None),
                  sleeps=restarts.count("heartbeat"),
                  reruns=sum(1 for event in before if event.kind == "network_back")).run()


def _inputs(lane: lanes.Agreement, chunks: list[str]) -> dict:
    """What the run's readers are given, as hashes, so that a resume can tell whether it is what it was. Nothing when
    it cannot be read: the readers' stage says why, and such a run is not resumed."""
    given, limit = lane.agree, agreement_files.limits(lane.agree)
    try:
        written = json.dumps(agreement_files.load_format(given.format), sort_keys=True)
        return {"inputs": {
            "spec": implement.spec_hash(given.spec),
            "format": "sha256:" + hashlib.sha256(written.encode()).hexdigest(),
            "cases": {chunk: recheck.chunk_hash(agreement_files.case_files(given.cases, chunk, limit))
                      for chunk in chunks}}}
    except (agreement_files.FormatError, agreement_files.CasesError, implement._Unfit, OSError):
        return {}


LIMITS = ("over_budget", "budget_spent")   # how a run ends that reached its limit: failed, and it can be resumed


def carries_on(events: list) -> bool:
    """Whether the run stopped, was cut short or reached its limit, and says what its readers were given: a resume
    can then carry it on, when nothing of that has changed."""
    ended = summarise(events)
    start = _started(events)
    if ended.result == "passed" or start.get("stubs") or start.get("writer") or not isinstance(start.get("inputs"), dict):
        return False
    return not handed_back(events) and (ended.result != "failed" or _code(events) in LIMITS)


def _started(events: list) -> dict:
    """The run's latest start, as recorded."""
    return next((event.body for event in reversed(events) if event.kind == "run_started"), {})


def _code(events: list) -> str | None:
    """The fixed code of the run's latest result."""
    return next((event.body.get("code") for event in reversed(events) if event.kind == "graph_result"), None)


def _changed(lane: lanes.Agreement, chunks: list[str], start: dict) -> list[str]:
    """What the run's readers would be given now that is not what they were given when it began, in words."""
    was, now = start["inputs"], _inputs(lane, chunks).get("inputs") or {}
    said = start.get("agree") if isinstance(start.get("agree"), dict) else {}
    models = {"readers": [each.model for each in lane.agree.readers],
              **({"recheck": lane.agree.recheck.model if lane.agree.recheck is not None else None}
                 if "recheck" in said else {})}
    return [words for words, same in (
        ("the specification", was.get("spec") == now.get("spec")),
        ("the cases", was.get("cases") == now.get("cases")),
        ("the answer format", was.get("format") == now.get("format")),
        ("the readers' models", said.get("readers") == models["readers"]),
        ("the checker's model", said.get("recheck") == models.get("recheck"))) if not same]


def _settle_killed(ctx: Context, events: list) -> float:
    """Write the ends a killed engine never wrote for the readers and checkers at work, and return what they cost: what
    each one's own output shows, and with the last of them whatever more the meter holds for the run."""
    open_: dict[tuple, object] = {}
    for event in events:
        key = (event.body.get("stage"), event.body.get("iteration"))
        if event.kind == "stage_started":
            open_[key] = event
        elif event.kind in ("stage_finished", "fault"):
            open_.pop(key, None)
    found = [(event, said) for event in open_.values()
             if (said := control._replayed(ctx.folder / f"trajectory-{event.seq}.jsonl")) is not None]
    if not found:
        return 0.0
    costs = [said[0] for _, said in found]
    if ctx.meter_key is not None:
        try:
            held = (ctx.services.meter or control.meter_client).total(ctx.run_key)
            costs[-1] += max(held - control.spent(events) - sum(costs), 0.0)
        except control.meter_client.MeterDown:
            pass   # what the output shows stands
    for (event, (_, searches, note)), usd in zip(found, costs):
        ctx.event("stage_finished", {"stage": event.body["stage"], "iteration": event.body["iteration"], "signal": None,
                                     "output": {}, "duration_s": control.lasted(event, events[-1]),
                                     "cost_usd": round(usd, 6), "ended_by": "killed", "searches": searches,
                                     **({"note": note} if note else {})})
    return round(sum(costs), 6)


def _booked_late(ctx: Context, events: list, spent: float) -> float:
    """What the meter holds for the run beyond the ledger's sum, recorded against the last stage that was cut off, or
    the last there was: calls it booked after the run had ended. A resumed run is held to its limit with them counted."""
    ended = [event.body for event in events if event.kind == "stage_finished"]
    if ctx.meter_key is None or not ended:
        return 0.0
    try:
        more = round((ctx.services.meter or control.meter_client).total(ctx.run_key) - spent, 6)
    except control.meter_client.MeterDown as exc:
        raise control.CannotStart("meter_down", [f"the meter did not say what the run has spent ({exc}); nothing was "
                                                 "started"]) from None
    if more < 0.005:
        return 0.0
    of = next((body for body in reversed(ended) if body.get("signal") is None), ended[-1])
    ctx.event("stage_finished", {"stage": of["stage"], "iteration": of["iteration"], "signal": None, "output": {},
                                 "duration_s": 0.0, "cost_usd": more, "ended_by": "booked_late"})
    return more


def resume(config: lanes.Config, run: Run, ledger: Ledger, services: Services | None,
           usd: float | None) -> tuple[str, str]:
    """Carry on a run that stopped, was cut short or reached its limit. What had finished is kept: each checker's list,
    each reader that wrote its answers, each comparison. A reader that was cut off reads again from the start in a fresh
    sandbox, and nothing it wrote is used. Refused when what the readers are given has changed since the run began.
    The caller holds the run's lock."""
    name, events = run.lane, ledger.events(run.run_id)
    lane, ended, start = config.agree[name], summarise(events), _started(events)
    again = f"airlock run --lane {name}" + ("" if run.ticket in (pool.TICKET, proof.TICKET, write_cases.TICKET) else f" {run.ticket}")
    folder = control.home(config) / "runs" / run.run_id
    if ended.result == "passed" or (ended.result == "failed" and _code(events) not in LIMITS) or handed_back(events):
        if ended.result is not None and not ended.closed:
            ctx = context(config, name, run.run_id, run.ticket, ledger, services)
            ctx.event("run_closed", control._clean_up(ctx))   # killed after its result and before its clean-up
        if handed_back(events):
            raise control.CannotStart("run_ended", [f"run {run.run_id} was handed back; give it feedback: airlock feedback "
                                                    f"{run.run_id} FILE"])
        raise control.CannotStart("run_ended", [f"run {run.run_id} has ended: {ended.result}; to agree again: {again}"])
    if start.get("writer"):
        raise control.CannotStart("other", [f"run {run.run_id} wrote test cases, and what it did not finish is not "
                                            f"carried on; run the lane again: {again}"])
    if start.get("stubs"):
        raise control.CannotStart("other", [f"run {run.run_id} has no reader to carry on; run the lane again: {again}"])
    if not isinstance(start.get("inputs"), dict):
        raise control.CannotStart("other", [f"run {run.run_id} did not record what its readers were given (an older "
                                            f"airlock made it), so it is not resumed; agree again: {again}"])
    chunks = tuple(start.get("chunks") or ())
    if changed := _changed(lane, list(chunks) or [run.ticket], start):
        raise control.CannotStart("other", [f"run {run.run_id} is not resumed, since {' and '.join(changed)} changed after "
                                            f"it began: what it kept would not go with it; agree again: {again}"])
    if _marks_changed(lane, start, events):
        raise control.CannotStart("other", [f"run {run.run_id} is not resumed, since the marks changed after it began: "
                                            f"what its map left out would not go with them; agree again: {again}"])
    key = control._meter_key(events)
    control._meter_ready(lane, services, f"{key}:{run.run_id}" if key is not None else None)
    ctx = context(config, name, run.run_id, run.ticket, ledger, services, chunks)
    ctx.meter_key = key if lane.budgets.cap == "meter" else None
    spent = control.spent(events) + _settle_killed(ctx, events)
    spent += _booked_late(ctx, ledger.events(run.run_id), spent)
    limit = ctx.limit()
    if usd is not None:
        control.raised(ledger, run.run_id, usd, max(spent, limit), lane.budgets.hard())
    elif spent >= limit or ended.result == "failed":
        raise control.CannotStart("other", [
            f"run {run.run_id} has spent ${spent:.2f} of its ${limit:.2f}; say how much it may spend in all, that "
            f"included: airlock resume {run.run_id} --usd N (at most ${lane.budgets.hard():.2f}, the lane's hard_usd)"])
    swept = control._clean_up(ctx)
    events = ledger.events(run.run_id)
    rounds, ctx.feedback = control._rounds(events, folder)
    latest = max((place for place, event in enumerate(events) if event.kind == "feedback"), default=-1)
    said = start.get("agree") if isinstance(start.get("agree"), dict) else {}
    return go(config, name, ctx, resumed=True, spent=spent, rounds=rounds, meter_key=key,
              rechecked="recheck" in said and not chunks, checked=tuple(start.get("checked") or ()),
              before=events[latest + 1:], swept=swept,
              mapped=start.get("map") if isinstance(start.get("map"), dict) else None)


def _marks_changed(lane: lanes.Agreement, start: dict, events: list) -> bool:
    """Whether the marks are not what they were when a run that goes by them began. What a map found, and so its trace,
    is kept with the run."""
    was = start.get("map") if isinstance(start.get("map"), dict) else {}
    unused = any(event.kind == "stage_finished" and event.body.get("stage") == play_map.STAGE
                 and event.body.get("signal") == "unused" for event in events)
    if "marks" not in was or unused:
        return False
    try:
        now = marks.load(maps.marks_file(lane.agree)) if maps.setting(lane.agree) is not None else None
    except marks.MarksError:
        now = None
    return (now.hash if now is not None else None) != was["marks"]


def start(config: lanes.Config, name: str, chunk: str | None = None, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None, whole: bool = False,
          stopping: Callable[[], str | None] | None = None) -> tuple[str, str, str]:
    """Agree the named chunk; with none named, every chunk never agreed or agreed on another specification, as one
    run, a pool, or as few pools as fit the lane's chunk_kb, one after another. One chunk alone runs as itself.
    Returns the run id, the result and its reason: of the first pool that did not pass, or else the last. A chunk
    agreed on an older spec, on a lane with `recheck` set, is checked first and only its touched cases read again,
    unless `whole` says to read them all. `stopping` is asked after each pool: when it says so, no other is started.

    On a lane with `writer`, and with no chunk named, a worker first writes cases for the criteria that have too few, in
    runs of its own; the readers start once those have passed.

    Each pool writes its scenarios. The hidden tests are tried on the stubs, and then judge the base branches, once:
    by the last pool, on all that the pools wrote. When the last pool did not get that far, or a limit, a fault or
    `airlock stop` ended the pools early, a run of its own does it. `airlock stop --now` skips it, and a ticket then
    does not start until `airlock stubs` has passed. While the hidden tests still hold chunks from an older spec, on
    this lane or another that writes to them, the stubs wait for the run that agrees the last of those."""
    lane = config.agree[name]
    control._meter_ready(lane, services)
    home = control.made_home(config)
    ledger = Ledger(home / "ledger.db")
    try:
        if chunk is not None:
            return _one(config, name, ledger, (_chunk(lane, name, chunk),), services, on_run, whole)
        wrote = None
        while write_cases.due(lane.agree):   # one session writes for as many criteria as it can hold
            wrote = _write(config, name, ledger, services, on_run)
            if wrote[1] != "passed" or (stopping is not None and stopping()):
                return wrote
        found, batch = waiting(lane), Batch(owed=put_back(lane))
        if not found and batch.owed:
            return _finish(config, name, ledger, batch, services, on_run)
        if not found and wrote is not None:
            return wrote   # the cases there were enough, once it was said what they try
        if not found:
            raise control.CannotStart("no_ticket_waiting", [
                f"every chunk of lane {name} is agreed on the specification as it is now; name a chunk to agree it "
                "again"])
        ended, asked = None, None
        split = pools(lane, found, tuple(each for each in found if rechecks(lane, each, whole)))
        for place, each in enumerate(split, start=1):
            batch.last, batch.reached = place == len(split), False
            made = _one(config, name, ledger, each, services, on_run, whole, batch)
            if ended is None or ended[1] == "passed":
                ended = made
            if made[1] == "stopped":
                break   # a pool stopped by a limit or a fault: the next waits for a person
            if stopping is not None and (asked := stopping()):
                break
        # A run that ended before its scenarios stage has left agreed chunks whose scenarios are still to be written.
        batch.owed = [] if batch.reached else put_back(lane)
        # Untried scenarios beside chunks from an older spec wait for the run that agrees the last of those.
        if (batch.owed or (batch.untried and not _older(lane))) and asked != "now":
            tried = _finish(config, name, ledger, batch, services, on_run)
            if tried[1] != "passed" and (ended[1] == "passed" or (tried[1], ended[1]) == ("failed", "stopped")):
                return tried   # a weak test needs the owner before the limit that stopped the pools has passed
            if tried[1] != "passed":
                return (*ended[:2], f"{ended[2]}; and {tried[0]} {tried[1]}: {tried[2]}")
        return ended
    finally:
        ledger.close()


def _one(config: lanes.Config, name: str, ledger: Ledger, chunks: tuple[str, ...], services: Services | None,
         on_run: Callable[[str], None] | None, whole: bool, batch: Batch | None = None) -> tuple[str, str, str]:
    """`_run` of the chunks, and once more for those not agreed when its sample showed the map wrong. The marks are then
    not used again, so the second run's checkers look at every older test."""
    made = _run(config, name, ledger, chunks, services, on_run, whole, batch)
    if made[1] != "failed" or _code(ledger.events(made[0])) != "map_wrong":
        return made
    answers = config.agree[name].agree.answers
    still = tuple(each for each in chunks if not (answers / each / made[0] / "agreed.json").exists())
    return _run(config, name, ledger, still, services, on_run, whole, batch)


def _run(config: lanes.Config, name: str, ledger: Ledger, chunks: tuple[str, ...], services: Services | None,
         on_run: Callable[[str], None] | None, whole: bool, batch: Batch | None) -> tuple[str, str, str]:
    """One run of the chunks: the chunk itself when there is one, a pool when there are more."""
    lane = config.agree[name]
    ticket = chunks[0] if len(chunks) == 1 else pool.TICKET
    # A run's answers go to answers/<chunk>/<run id>, which are never written over: an id already there, from another
    # ledger or a copied folder, is passed over before anything is spent.
    run_id = ledger.new_run(ticket, name, config.agree_hash(name),
                            taken=lambda ident: any((lane.agree.answers / each / ident).exists() for each in chunks))
    if on_run is not None:
        on_run(run_id)
    with control.locked(control.home(config) / "runs" / run_id):
        if ticket != pool.TICKET:
            ctx = context(config, name, run_id, ticket, ledger, services)
            ctx.batch = batch
            rechecked = rechecks(lane, ticket, whole)
            return run_id, *go(config, name, ctx, rechecked=rechecked,
                               mapped=maps.asked(lane.agree, [ticket] if rechecked else []))
        ctx = context(config, name, run_id, ticket, ledger, services, chunks)
        ctx.batch = batch
        checked = tuple(each for each in chunks if rechecks(lane, each, whole))
        return run_id, *go(config, name, ctx, checked=checked, mapped=maps.asked(lane.agree, list(checked)))


def _write(config: lanes.Config, name: str, ledger: Ledger, services: Services | None,
           on_run: Callable[[str], None] | None) -> tuple[str, str, str]:
    """A run of its own, case-writer-<n>, with one worker and no reader: it writes cases for the criteria that have
    too few."""
    lane = config.agree[name]
    ticket = write_cases.TICKET
    run_id = ledger.new_run(ticket, name, config.agree_hash(name),
                            taken=lambda ident: write_cases.record(lane.agree, ident).exists())
    if on_run is not None:
        on_run(run_id)
    with control.locked(control.home(config) / "runs" / run_id):
        ctx = context(config, name, run_id, ticket, ledger, services)
        ctx.config, ctx.rounds = config, [1]
        if lane.budgets.cap == "meter":
            ctx.meter_key, ctx.meter_last = secrets.token_hex(8), 0.0
        if config.notify is not None:
            ctx.notifier = notify.Notifier(config, run_id=run_id, ticket=ticket, lane=name)
        ctx.event("run_started", {"ticket": ticket, "lane": name, "graph_hash": config.agree_hash(name),
                                  "budgets": _budgets(lane), "resumed": False, "writer": lane.agree.writer.model,
                                  **({"meter_key": ctx.meter_key} if ctx.meter_key is not None else {})})
        control._sweep(ctx)
        return run_id, *Runner(ctx, write_cases.graph(), stages={write_cases.STAGE: Stage(write_cases.run)},
                               specs={write_cases.STAGE: StageSpec(("written",), worker=True)}).run()


def _older(lane: lanes.Agreement) -> int:
    try:
        return older(lane.agree.scenarios.holdouts, implement.spec_hash(lane.agree.spec))
    except implement._Unfit:
        return 0


def put_back(lane: lanes.Agreement) -> list[str]:
    """The chunks agreed on the specification as it is now whose scenarios are not in the hidden tests, since a weak
    test or another problem put them back: they are written again from the agreed answers, with nothing read."""
    if lane.agree.scenarios is None:
        return []
    try:
        now = implement.spec_hash(lane.agree.spec)
    except implement._Unfit:
        return []   # the readers' stage says why
    return [chunk for chunk in agreement_files.chunks(lane.agree.cases)
            if write_scenarios.owed(lane.agree, chunk, now)]


def _finish(config: lanes.Config, name: str, ledger: Ledger, batch: Batch, services: Services | None,
            on_run: Callable[[str], None] | None) -> tuple[str, str, str]:
    """A run of its own, stubs-<n>, with no model: what is owed is written, the hidden tests are tried on the stubs,
    and then judge the base branches."""
    lane = config.agree[name]
    batch.last = True
    run_id = ledger.new_run(proof.TICKET, name, config.agree_hash(name))
    if on_run is not None:
        on_run(run_id)
    with control.locked(control.home(config) / "runs" / run_id):
        ctx = context(config, name, run_id, proof.TICKET, ledger, services)
        ctx.batch, ctx.config, ctx.rounds = batch, config, [1]
        if config.notify is not None:
            ctx.notifier = notify.Notifier(config, run_id=run_id, ticket=proof.TICKET, lane=name)
        ctx.event("run_started", {"ticket": proof.TICKET, "lane": name, "graph_hash": config.agree_hash(name),
                                  "resumed": False, "stubs": True})
        control._sweep(ctx)
        made = (StageNode("stubs"), *((StageNode("judge"),) if lane.agree.judge else ()))
        return run_id, *Runner(ctx, made, specs={"stubs": StageSpec(("written",)), "judge": StageSpec(("judged",))},
                               stages={"stubs": Stage(write_scenarios.after), "judge": Stage(judge_bases.run)}).run()


def handed_back(events: list) -> bool:
    """Whether the run's latest round was handed back: it failed as not_agreed, or its comparison did not agree and
    it ended (killed, stopped, or failed) in what follows a hand-back: the explainer, or in a pool the scenarios of
    the chunks that agreed. Neither decides that the round was handed back, so a run cut short in one, or a pool
    whose scenarios could not be written, is handed back all the same."""
    ended = summarise(events)
    if ended.result == "failed" and ended.reason == "not_agreed":
        return True
    if ended.result == "passed" or not ended.agreement or not ended.agreement.get("report"):
        return False
    compared = max(index for index, row in enumerate(ended.rows) if row.stage == "compare")
    # A single chunk that agreed writes its scenarios too: only after a comparison that did not agree are they part
    # of a hand-back.
    if ended.rows[compared].signal != "not_agreed":
        return all(row.stage == "explain" for row in ended.rows[compared + 1:])
    return all(row.stage in ("explain", "scenarios") for row in ended.rows[compared + 1:])


def _carried_on(name: str, run: Run, events: list, lane: lanes.Agreement) -> list[str]:
    """Why the run cannot go on to a new round, or nothing when it can: only a handed-back run, with its cost limit
    not spent."""
    ended = summarise(events)
    again = f"airlock run --lane {name}" + ("" if run.ticket == pool.TICKET else f" {run.ticket}")
    if ended.result == "passed":
        return [f"run {run.run_id} passed; name its chunk to agree it again: {again}"]
    if not handed_back(events):
        state = ended.result or "interrupted"
        return [f"run {run.run_id} was not handed back ({state}); run its chunk again: {again}"]
    spent = control.spent(events)
    limit = control.limit(lane, events)
    if spent >= limit:
        return [f"the run's cost limit is spent: ${spent:.2f} of ${limit:.2f}; nothing was "
                "changed; raise ticket_usd in the lane file to allow the feedback"]
    return []


def feedback(config: lanes.Config, run: Run, text: bytes, ledger: Ledger,
             services: Services | None) -> tuple[str, str]:
    """A new round for a handed-back run. The owner has edited the specification; their note on what changed and why
    goes into CLARIFICATIONS.md in the spec folder, and the edit and the note are committed together there (never
    pushed). Fresh readers then read the specification as it now is, for every case. The note reaches a reader only
    as part of the specification, which every later worker is handed too; it is also kept in the run's folder and the
    ledger, as the record of the round."""
    name = run.lane
    lane = config.agree[name]
    folder = control.home(config) / "runs" / run.run_id
    with control.locked(folder):
        events = ledger.events(run.run_id)
        if problems := _carried_on(name, run, events, lane):
            raise control.CannotStart("other", problems)
        words = text.decode()   # checked as UTF-8 text by control before this is called
        if named := clarify.named_cases(words, clarify.case_ids(lane.agree.cases, agreement_files.limits(lane.agree))):
            raise control.CannotStart("other", [
                f"the note names a case ({', '.join(named[:5])}); write it as a rule of the specification, since a "
                "case id means nothing to a worker and would point the readers at one case's answer; nothing was "
                "changed"])
        try:
            clarify.ready(lane.agree.spec)
        except clarify.Refused as exc:
            raise control.CannotStart("other", [f"{exc}; nothing was changed"]) from None
        if place := _quotes_a_case(lane.agree, words):
            raise control.CannotStart("other", [f"{place} {clarify.QUOTE_WORDS}; nothing was changed"])
        key = control._meter_key(events)
        control._meter_ready(lane, services, f"{key}:{run.run_id}" if key is not None else None)
        try:
            made = clarify.commit(lane.agree.spec, words, time.time())
        except clarify.Refused as exc:
            raise control.CannotStart("other", [str(exc)]) from None
        new_hash = implement.spec_hash(lane.agree.spec)
        chunks, checked = _round_chunks(lane, run, events, new_hash)
        ctx = context(config, name, run.run_id, run.ticket, ledger, services, chunks)
        ended = summarise(events)
        if not ended.closed:
            ctx.event("run_closed", control._clean_up(ctx))
        number = ended.round + 1
        kept = folder / f"feedback-{number}.md"
        kept.write_bytes(text)   # the very bytes that are hashed
        last = max((event.body["iteration"] for event in events
                    if event.kind in ("stage_started", "stage_finished")), default=0)
        ledger.add(run.run_id, "feedback", {"round": number, "file": kept.name,
                                            "hash": "sha256:" + hashlib.sha256(text).hexdigest(),
                                            "from_iteration": last + 1,
                                            "clarified": {"commit": made.commit, "before": made.before,
                                                          "files": list(made.files), "spec_hash": new_hash,
                                                          "stale": stale_chunks(lane.agree, new_hash, run.ticket)},
                                            **({"chunks": list(chunks)} if chunks else {})})
        events = ledger.events(run.run_id)
        # The kept note is checked against its hash; it is never handed to a reader as words of the owner's.
        rounds, ctx.feedback = control._rounds(events, folder)
        spent = sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")
        return go(config, name, ctx, spent=spent, rounds=rounds, meter_key=key, checked=checked)


def handed_chunks(run: Run, events: list) -> list[str]:
    """The chunks the run's latest round handed back: the chunk itself, or in a pool those whose comparison did not
    agree."""
    compared = [event.body.get("output") or {} for event in events
                if event.kind == "stage_finished" and event.body.get("stage") == "compare"]
    states = (compared[-1].get("chunks") if compared else None) or {}
    if not states:
        return [run.ticket]
    return sorted(chunk for chunk, state in states.items() if state.get("signal") != "agreed")


def _round_chunks(lane: lanes.Agreement, run: Run, events: list,
                  spec_hash: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The chunks a feedback round reads, and those of them it checks first: the chunks handed back, read whole, and
    with them every other chunk the edit made stale that fits the lane's chunk_kb, each checked first on a lane with
    `recheck`. A chunk that agreed earlier in this run is left for a later run, since its answers under this run's id
    are never written over. Nothing when only the run's own chunk is read, as before pools."""
    handed = handed_chunks(run, events)
    limit = agreement_files.limits(lane.agree).chunk_bytes
    size = sum(_size(lane, chunk) for chunk in handed)
    others = []
    for chunk in stale_chunks(lane.agree, spec_hash):
        if chunk in handed or (lane.agree.answers / chunk / run.run_id).exists():
            continue
        own = _size(lane, chunk)
        if size + own > limit:
            break   # the rest are left for a plain run of the lane, which takes every stale chunk
        others.append(chunk)
        size += own
    if run.ticket != pool.TICKET and not others:
        return (), ()
    checked = tuple(chunk for chunk in others if lane.agree.recheck is not None)
    return tuple(sorted({*handed, *others})), checked


def _quotes_a_case(given: lanes.Agree, words: str) -> str | None:
    """Where the note, or a line the owner's edit adds to the spec folder, first quotes any case input of the lane
    word for word: fixed words and the owner's own file name and line, never the case or the text (airlock#39)."""
    try:
        pieces = clarify.fresh(given.spec, clarify.case_pieces(given.cases, given.quote_min,
                                                                  limit=agreement_files.limits(given)))
        if (number := clarify.quoted(clarify.numbered(words), pieces)) is not None:
            return f"the note's line {number}"
        return clarify.edit_quotes(given.spec, pieces)
    except clarify.Unreadable as exc:
        raise control.CannotStart("other", [str(exc)]) from None


def rechecks(lane: lanes.Agreement, chunk: str, whole: bool = False) -> bool:
    """Whether a run of the chunk starts with the checker: the lane has `recheck`, the run is not asked to be whole,
    and the chunk's agreed answers are from another specification than the folder holds now."""
    if lane.agree.recheck is None or whole:
        return False
    try:
        now = implement.spec_hash(lane.agree.spec)
    except implement._Unfit:
        return False   # the readers' stage says why
    return chunk in stale_chunks(lane.agree, now)


def stale_chunks(lane: lanes.Agree, spec_hash: str, skip: str | None = None) -> list[str]:
    """The chunks whose agreed answers were read from another specification than the one with this hash."""
    found = []
    for chunk in agreement_files.chunks(lane.cases):
        if chunk == skip:
            continue
        try:
            latest = (lane.answers / chunk / "latest").read_text().strip()
            said = json.loads((lane.answers / chunk / latest / "agreed.json").read_text())
        except (OSError, ValueError):
            continue   # never agreed: not stale, just not done
        if isinstance(said, dict) and said.get("spec_hash") != spec_hash:
            found.append(chunk)
    return found


def explain_again(config: lanes.Config, run: Run, ledger: Ledger, services: Services | None) -> dict:
    """The explainer once more, by hand, on a handed-back run's latest round: recorded in the run as one more stage,
    written to a new file, explanation-<round>-<n>.md. The run stays handed back. Returns the stage's output."""
    name = run.lane
    lane = config.agree[name]
    if lane.agree.explain is None:
        raise control.CannotStart("other", [f"lane {name} has no explain setting; add explain: {{model, usd}} under "
                                            "agree"])
    folder = control.home(config) / "runs" / run.run_id
    with control.locked(folder):
        events = ledger.events(run.run_id)
        ended = summarise(events)
        if not handed_back(events):
            state = ended.result or "interrupted"
            raise control.CannotStart("other", [f"run {run.run_id} was not handed back ({state}); there is nothing "
                                                "to explain"])
        report = (ended.agreement or {}).get("report")
        if not isinstance(report, str):
            raise control.CannotStart("other", [f"run {run.run_id} has no disagreements report to explain"])
        key = control._meter_key(events)
        control._meter_ready(lane, services, f"{key}:{run.run_id}" if key is not None else None)
        ctx = context(config, name, run.run_id, run.ticket, ledger, services)
        ctx.rounds = [1] * ended.round
        ctx.spent = sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")
        if lane.budgets.cap == "meter":
            ctx.meter_key, ctx.meter_last = key or secrets.token_hex(8), ctx.spent
        path = Path(report)
        number = 2
        while (path.parent / f"explanation-{ended.round}-{number}.md").exists():
            number += 1
        ctx.iteration = max((event.body["iteration"] for event in events
                             if event.kind in ("stage_started", "stage_finished")), default=0) + 1
        ctx.seq = ledger.next_seq(run.run_id)
        if not ended.closed:
            ctx.event("run_closed", control._clean_up(ctx))   # cut short before its clean-up: done first
        ctx.event("stage_started", {"stage": "explain", "iteration": ctx.iteration, "by_hand": True})
        started = time.monotonic()
        try:
            output = explain.explain(ctx, path, path.parent / f"explanation-{ended.round}-{number}.md")
        finally:
            ctx.drop_session()
        ctx.event("stage_finished", {"stage": "explain", "iteration": ctx.iteration, "signal": "done",
                                     "output": output, "duration_s": round(time.monotonic() - started, 1),
                                     "cost_usd": output.get("cost_usd") or 0.0})
        ctx.event("run_closed", control._clean_up(ctx))
        return output
