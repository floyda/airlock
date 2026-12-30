"""On a lane with `lessons`, once a ticket's run has passed or failed and something has now happened on two or more of
the lane's tickets (lessons.due, counted with no model): one worker in a fresh sandbox drafts at most MAX_LESSONS
lessons for the owner. It is given the repeats, the closing summaries and the feedback of the runs they came from, the
words their workers were told, and the lessons as they are: nothing a worker or the owner did not already have, and no
hidden test, scorecard, specification or repository.

Its draft comes out as capped bytes, is held to the same guards as the lessons file, and waits on the host for the
owner. It reaches no worker, and nothing it finds, or any fault inside it, changes how the run ended. The output holds
counts, tickets, a path and a reason in fixed words, never a word of the draft."""
from __future__ import annotations

import json
import traceback
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import DRAFT

from .. import crossing, lanes, lessons, network, prices, raised, worker
from ..context import Context
from ..faults import REFUSED, Fault
from ..graph import StageNode
from ..meter import client as meter_client
from . import implement

MAX_LESSONS = 5
MAX_BYTES = lessons.SUGGESTED_BYTES - 1024   # room for the file's own words around it
TURNS = 40
REASONS = {
    "budget": "less than the drafter's cap was left of the run's cost limit",
    "sandbox_failed": "the drafter's sandbox could not be started",
    "no_image": "airlock's reader image is not built; airlock check says how to build it",
    "misconfigured": "the lane's credential could not be read for the drafter",
    "meter_unreachable": "the meter did not answer",
    "over_budget": "the drafter reached its cost cap",
    "worker_lost": "the drafter's sandbox stopped while it worked",
    "worker_crashed": "the drafter ended before it finished",
    "denied": "the gateway refused the drafter",
    REFUSED: "the model declined to draft them",
    "timed_out": "the drafter ran out of time",
    "connection_lost": "the connection was lost",
    "nothing_written": "the drafter wrote no draft",
    "none_suggested": "the drafter had no lesson to suggest",
    "too_large": "the draft was too large",
    "not_plain": "the draft was not plain text",
    "not_a_list": f"the draft was not a list of at most {MAX_LESSONS} lessons",
    "credential": "the draft held the credential and was withheld",
    "hidden_detail": "the draft held hidden-test detail and was withheld",
    "error": "the drafter stopped on an error in airlock",
}
# The drafter had its say, or spent its money: the same repeats are not drafted for again until a further ticket shows
# one. After any other reason they are tried again when the lane's next run ends.
SETTLED = frozenset({REFUSED, "over_budget", "timed_out", "nothing_written", "none_suggested", "too_large", "not_plain",
                     "not_a_list", "credential", "hidden_detail"})


class _No(Exception):
    """Why there is no draft: one key of REASONS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _given(ctx: Context, repeats: list[lessons.Repeat], evidence: Path) -> None:
    """Write out what the drafter is handed, and nothing else."""
    evidence.mkdir()
    (evidence / "lessons.md").write_text(
        lessons.kept(ctx.folder, ctx.outputs.get(("prepare", 0), {}).get("lessons_hash")), encoding="utf-8")
    listed, runs = [], []
    for each in repeats:
        shown = [run_id for _, run_id in each.runs][-lessons.MAX_RUNS:]
        listed.append({"happened": lessons.KINDS[each.kind], "what": each.what, "tickets": each.tickets, "runs": shown})
        runs += [run_id for run_id in shown if run_id not in runs]
    (evidence / "repeats.json").write_text(json.dumps(listed, indent=1, ensure_ascii=False), encoding="utf-8")
    for run_id in runs:
        home, out = ctx.folder.parent / run_id, evidence / "runs" / run_id
        out.mkdir(parents=True)
        events = ctx.ledger.events(run_id)
        for event in events:
            output = event.body.get("output") if event.kind == "stage_finished" else None
            if event.body.get("stage") != "implement" or not isinstance(output, dict):
                continue
            path = output.get("summary")
            if isinstance(path, str) and lanes.inside(Path(path), home):
                with open(path, "rb") as file:
                    said = file.read(crossing.MAX_FEEDBACK_BYTES).decode("utf-8", errors="replace")
                (out / f"attempt-{event.body['iteration']}-summary.md").write_text(said, encoding="utf-8")
        for iteration, told in lessons.crossed(events, ctx.lane.repo.forge):
            (out / f"attempt-{iteration}-told.md").write_text(told, encoding="utf-8")
        if ends := raised.run_lines(events):
            (out / "sent-back.md").write_text("\n".join(ends) + "\n", encoding="utf-8")
        for number, text in lessons.feedback_given(events, home):
            (out / f"feedback-{number}.md").write_text(text, encoding="utf-8")


def _open(ctx: Context, evidence: Path) -> None:
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "drafter"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    try:
        image = ctx.services.sandboxes.reader_image(ctx.lane)
    except Fault:
        raise _No("no_image") from None
    try:
        ctx.session = ctx.services.sandboxes.open_drafter(
            evidence=evidence, credential=ctx.lane.credential, on_start=named, image=image,
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise _No("meter_unreachable") from None
    except SandboxError:
        raise _No("sandbox_failed") from None


def _work(ctx: Context, folder: Path) -> tuple[bytes, dict]:
    """Run the drafter and take its draft out. Returns the draft's bytes and what the stage records of the worker."""
    setting = ctx.lane.lessons
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": lessons.STAGE, "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage=lessons.STAGE)
    argv = worker.command(crossing.drafter_prompt(), model=setting.model, web_search=False, max_turns=TURNS,
                          cache=ctx.lane.cache, tools=worker.READER_TOOLS)
    ctx.stage_searches = lambda: spend.searches
    try:
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=setting.usd)
    except Fault as fault:
        raise _No("denied" if fault.ended_by == "denied" else fault.kind if fault.kind in REASONS
                  else "worker_crashed") from None
    (folder / "stderr.txt").write_bytes(ctx.session.redact(ran.stderr))
    result = reader.result or {}
    total = result.get("total_cost_usd")
    if isinstance(total, (int, float)) and not isinstance(total, bool):
        ctx.stage_cost = lambda: float(total)   # the worker's own figure, as a reader's is taken
    if kind := reader.fault():
        raise _No("denied" if reader.denied else kind if kind in REASONS else "worker_crashed")
    if reader.refused():
        raise _No(REFUSED)
    if ran.timed_out:
        raise _No("timed_out")
    if network.lost(ctx, reader):
        raise _No("connection_lost")   # the run has ended: nothing waits for the network, the next run's end tries
    if reader.result is None:
        raise _No("worker_crashed")
    taken = folder / "draft.md"
    try:
        ctx.session.pull_capped(DRAFT, taken, limit=MAX_BYTES)
    except openshell.OverLimit:
        raise _No("too_large") from None
    except SandboxError:
        raise _No(REFUSED if reader.turned_down() else "nothing_written") from None
    data = taken.read_bytes()
    if ctx.session.redact(data) != data:
        taken.unlink()
        raise _No("credential")
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    return data, {"trajectory": str(trajectory), "exit": ran.exit_code,
                  "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
                  "output_tokens": implement._whole(usage.get("output_tokens")) or 0}


def _held(ctx: Context, data: bytes) -> tuple[str, int]:
    """The draft as text and how many lessons it holds, once it has passed the guards the lessons file has."""
    if not data.strip():
        raise _No("none_suggested")
    try:
        text = crossing.plain_utf8(data)
    except ValueError:
        raise _No("not_plain") from None
    number = lessons.count(text)
    if number is None or number > MAX_LESSONS:
        raise _No("not_a_list")
    if lessons.hidden_detail(text, ctx.lane.holdouts) is not None:
        raise _No("hidden_detail")
    return text, number


def _cost(ctx: Context) -> float:
    cost = float(ctx.stage_cost()) if ctx.stage_cost is not None else 0.0
    if ctx.metered is not None:
        cost = max(cost, ctx.metered)
    return round(cost, 6)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    setting, folder = ctx.lane.lessons, ctx.stage_dir()
    output: dict = {"model": setting.model, "repeats": [], "suggested": 0}
    ctx.drop_session()   # the drafter never meets a worker's sandbox
    ctx.metered = None
    try:
        lane = ctx.ledger.run(ctx.run_id).lane
        repeats = lessons.due(ctx.ledger, lane, ctx.folder.parent)[:lessons.MAX_REPEATS]
        output["repeats"] = [{"id": each.ident, "kind": each.kind, "tickets": each.tickets} for each in repeats]
        if ctx.lane.budgets.ticket_usd - ctx.spent < setting.usd:
            raise _No("budget")
        _given(ctx, repeats, folder / "evidence")
        _open(ctx, folder / "evidence")
        data, worked = _work(ctx, folder)
        output.update(worked)
        try:
            text, number = _held(ctx, data)
        except _No as no:
            if no.reason == "hidden_detail":
                (folder / "draft.md").unlink(missing_ok=True)
            raise
        file = lessons.suggest(ctx.folder.parent.parent, ctx.run_id, lane, text)
        return "done", {**output, "suggested": number, "file": str(file), "settled": True, "cost_usd": _cost(ctx)}
    except _No as no:
        return "done", {**output, "reason": no.reason, "settled": no.reason in SETTLED, "cost_usd": _cost(ctx)}
    except Fault as fault:   # the credential, read as the sandbox opens
        reason = fault.kind if fault.kind in REASONS else "error"
        return "done", {**output, "reason": reason, "settled": False, "cost_usd": _cost(ctx)}
    except Exception:   # a bug here is not the run's result
        try:
            redact = ctx.services.sandboxes.redactor(ctx.lane.credential)
            (folder / "draft-error.txt").write_bytes(redact(traceback.format_exc().encode()))
        except Exception:
            pass   # the reason alone is kept
        return "done", {**output, "reason": "error", "settled": False, "cost_usd": _cost(ctx)}
    finally:
        ctx.drop_session()
