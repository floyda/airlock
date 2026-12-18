"""An agreement lane's run: its readers in turn, each a worker stage in a fresh sandbox, then a comparison on the
host. A fixed graph, walked by the same runner as any other. The run is named after the chunk it reads."""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from . import agreement_files, clarify, control, forge, lanes, notify
from .context import Context, Services
from .graph import Choice, Fail, Loop, Node, StageNode, StageSpec
from .ledger import Ledger, Run
from .runner import Runner
from .sandboxes import Real
from .specs import SPECS
from .stages import (
    STAGES,
    Stage,
    compare_answers,
    explain,
    implement,
    read,
    recheck,
    judge_bases,
    write_scenarios,
)
from .summary import summarise


def graph(readers: int, scenarios: bool = False, explain: bool = False, recheck: bool = False,
          judge: bool = False, relook: bool = False) -> tuple[Node, ...]:
    """Each reader once, then the comparison. A round that does not agree fails the run as handed back. With
    `scenarios`, an agreed chunk's scenarios are then written into the hidden tests. With `explain`, a round that does
    not agree is explained first; the explainer has one signal, so the run is handed back whatever it did. With
    `recheck`, the checker runs first and the readers read only the cases it listed; on `whole` they read them all.
    With `judge` (and `scenarios`), the written scenarios then judge the base branch of each ticket lane that uses
    them; what that finds never changes the agreement run's result. With `relook`, a round that splits on a few
    cases has them read again by fresh readers, once, before the chunk is handed back."""
    reads = tuple(StageNode(f"read-{number}", {"reader": number}) for number in range(1, readers + 1))
    return (*((StageNode("recheck"),) if recheck else ()),
            # With recheck, a sample of the carried cases that differs reads the rest of the chunk in another
            # iteration; with relook, the cases a round split on are read by fresh readers in another. A round that
            # did not agree reads nothing more.
            Loop("once", 1 + recheck + relook,
                 (*reads, StageNode("compare", repeat_on=(*(("sample_differs",) if recheck else ()),
                                                          *(("split",) if relook else ())))),
                 ("compare", "agreed")),
            Choice("once", ((StageNode("scenarios"), *((StageNode("judge"),) if judge else ())) if scenarios else ()),
                   (*((StageNode("explain"),) if explain else ()), Fail("not_agreed"))))


def stages(readers: int) -> dict[str, Stage]:
    return {**STAGES, **{f"read-{number}": Stage(read.run) for number in range(1, readers + 1)},
            "compare": Stage(compare_answers.run), "scenarios": Stage(write_scenarios.run), "explain": Stage(explain.run),
            "recheck": Stage(recheck.run), "judge": Stage(judge_bases.run)}


def specs(readers: int) -> dict[str, StageSpec]:
    return {**SPECS, **{f"read-{number}": StageSpec(("done",), worker=True) for number in range(1, readers + 1)},
            "compare": StageSpec(("agreed", "not_agreed", "sample_differs", "split")), "scenarios": StageSpec(("written",)),
            # Not a worker stage to the runner: its own cap is checked inside it, so a spent limit cannot turn a
            # handed-back run into a failed one.
            "explain": StageSpec(("done",)),
            # Not a worker stage to the runner either, for the same reason: every way it ends goes on to the readers.
            "recheck": StageSpec(("touched", "whole"), continues=frozenset({"whole"})),
            # Always judged: what the judge runs find is for the owner, and never decides the agreement run.
            "judge": StageSpec(("judged",))}


def _passed(ledger: Ledger, name: str) -> set[str]:
    """The chunks of the lane that have a passed run."""
    return {run.ticket for run in ledger.runs()
            if run.lane == name and summarise(ledger.events(run.run_id)).result == "passed"}


def _chunk(lane: lanes.Agreement, name: str, wanted: str | None, ledger: Ledger) -> str:
    listed = agreement_files.chunks(lane.agree.cases)
    if wanted is not None:
        if wanted not in listed:
            raise control.CannotStart("no_such_ticket", [f"there is no chunk {wanted} in {lane.agree.cases}"])
        return wanted
    done = _passed(ledger, name)
    for chunk in listed:
        if chunk not in done:
            return chunk
    raise control.CannotStart("no_ticket_waiting",
                              [f"every chunk of lane {name} has passed; name a chunk to agree it again"])


def _budgets(lane: lanes.Agreement) -> dict:
    return lane.budgets.model_dump()


def context(config: lanes.Config, name: str, run_id: str, chunk: str, ledger: Ledger,
            services: Services | None) -> Context:
    lane = config.agree[name]
    folder = control.home(config) / "runs" / run_id
    ctx = Context(run_id=run_id, lane=lane, ticket_path=lane.agree.cases / chunk, folder=folder, ledger=ledger,
                  services=services or Services(sandboxes=Real(config.base), forge=forge.Local()),
                  base_image=config.base)
    ctx.given = services
    return ctx


def go(config: lanes.Config, name: str, ctx: Context, *, resumed: bool = False, spent: float = 0.0,
       rounds: list[int] | None = None, meter_key: str | None = None, rechecked: bool = False) -> tuple[str, str]:
    """Walk the lane's graph for the run in ctx, from the round's first iteration. The caller holds the run's lock.
    With `rechecked`, the checker runs first. A feedback round never has it: the spec changed again, and every case
    is read."""
    lane = config.agree[name]
    ctx.rounds = rounds or [1]
    if lane.budgets.cap == "meter":
        ctx.meter_key = meter_key or secrets.token_hex(8)
        ctx.meter_last = spent
    if config.notify is not None:
        ctx.notifier = notify.Notifier(config, run_id=ctx.run_id, ticket=ctx.ticket_path.name, lane=name)
    keyed = {"meter_key": ctx.meter_key} if ctx.meter_key is not None else {}
    rounded = {"round": len(ctx.rounds)} if len(ctx.rounds) > 1 else {}
    ctx.event("run_started", {"ticket": ctx.ticket_path.name, "lane": name, "graph_hash": config.agree_hash(name),
                              "budgets": _budgets(lane), "resumed": resumed,
                              "agree": {"readers": [each.model for each in lane.agree.readers],
                                        **({"recheck": lane.agree.recheck.model} if rechecked else {})},
                              **keyed, **rounded})
    control._sweep(ctx)
    count = len(lane.agree.readers)
    made = graph(count, lane.agree.scenarios is not None, lane.agree.explain is not None, rechecked,
                 lane.agree.judge, lane.agree.relook is not None)
    ctx.config = config
    return Runner(ctx, made, stages=stages(count), specs=specs(count), spent=spent).run()


def start(config: lanes.Config, name: str, chunk: str | None = None, *, services: Services | None = None,
          on_run: Callable[[str], None] | None = None, whole: bool = False) -> tuple[str, str, str]:
    """Agree the named chunk, or the first with no passed run. Returns the run id, the result and its reason. A chunk
    agreed on an older spec, on a lane with `recheck` set, is checked first and only its touched cases read again,
    unless `whole` says to read them all."""
    lane = config.agree[name]
    control._meter_ready(lane, services)
    home = control.made_home(config)
    ledger = Ledger(home / "ledger.db")
    try:
        chosen = _chunk(lane, name, chunk, ledger)
        # A run's answers go to answers/<chunk>/<run id>, which are never written over: an id already there, from
        # another ledger or a copied folder, is passed over before anything is spent.
        folder = lane.agree.answers / chosen
        run_id = ledger.new_run(chosen, name, config.agree_hash(name), taken=lambda ident: (folder / ident).exists())
        if on_run is not None:
            on_run(run_id)
        with control.locked(home / "runs" / run_id):
            ctx = context(config, name, run_id, chosen, ledger, services)
            return run_id, *go(config, name, ctx, rechecked=rechecks(lane, chosen, whole))
    finally:
        ledger.close()


def handed_back(events: list) -> bool:
    """Whether the run's latest round was handed back: it failed as not_agreed, or its comparison did not agree and
    it ended (killed, or stopped) while only the explainer was left to run. The explainer never decides the result,
    so a run cut short in it is handed back all the same."""
    ended = summarise(events)
    if ended.result == "failed" and ended.reason == "not_agreed":
        return True
    if ended.result == "passed" or not ended.agreement or not ended.agreement.get("report"):
        return False
    compared = max(index for index, row in enumerate(ended.rows) if row.stage == "compare")
    return all(row.stage == "explain" for row in ended.rows[compared + 1:])


def _carried_on(name: str, run: Run, events: list, lane: lanes.Agreement) -> list[str]:
    """Why the run cannot go on to a new round, or nothing when it can: only a handed-back run, with its cost limit
    not spent."""
    ended = summarise(events)
    again = f"airlock run --lane {name} {run.ticket}"
    if ended.result == "passed":
        return [f"run {run.run_id} passed; name its chunk to agree it again: {again}"]
    if not handed_back(events):
        state = ended.result or "interrupted"
        return [f"run {run.run_id} was not handed back ({state}); run its chunk again: {again}"]
    spent = sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")
    if spent >= lane.budgets.ticket_usd:
        return [f"the run's cost limit is spent: ${spent:.2f} of ${lane.budgets.ticket_usd:.2f}; nothing was "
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
        ctx = context(config, name, run.run_id, run.ticket, ledger, services)
        ended = summarise(events)
        if not ended.closed:
            ctx.event("run_closed", control._clean_up(ctx))
        number = ended.round + 1
        kept = folder / f"feedback-{number}.md"
        kept.write_bytes(text)   # the very bytes that are hashed
        last = max((event.body["iteration"] for event in events
                    if event.kind in ("stage_started", "stage_finished")), default=0)
        new_hash = implement.spec_hash(lane.agree.spec)
        ledger.add(run.run_id, "feedback", {"round": number, "file": kept.name,
                                            "hash": "sha256:" + hashlib.sha256(text).hexdigest(),
                                            "from_iteration": last + 1,
                                            "clarified": {"commit": made.commit, "before": made.before,
                                                          "files": list(made.files), "spec_hash": new_hash,
                                                          "stale": stale_chunks(lane.agree, new_hash, run.ticket)}})
        events = ledger.events(run.run_id)
        # The kept note is checked against its hash; it is never handed to a reader as words of the owner's.
        rounds, ctx.feedback = control._rounds(events, folder)
        spent = sum(event.body.get("cost_usd") or 0.0 for event in events if event.kind == "stage_finished")
        return go(config, name, ctx, spent=spent, rounds=rounds, meter_key=key)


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
