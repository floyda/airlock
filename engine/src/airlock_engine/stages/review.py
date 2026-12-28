"""On a lane with `quality.review`. Before an attempt that passed is delivered, one model in a fresh sandbox reads the
change and writes at most five findings about what tests cannot see: code nothing needs, repeats, hidden links,
misplaced work, interfaces a caller cannot follow. After every `whole_every`th ticket delivered, once the run has ended,
the same is asked of the whole project.

The reviewer is given the repository, the specification and, for a change, the ticket: never a hidden test or what one
found. Its file comes out as capped bytes and is only ever parsed (review.py). It decides nothing: a finding, a fault
or no money left never stops, fails or changes the ticket. The output holds the findings, or a reason in fixed words
(airlock-lab design note 2026-12-26-airlock-code-quality-design.md)."""
from __future__ import annotations

import traceback
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import REVIEW

from .. import crossing, gitio, lane_images, network, prices, review, worker, words
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..meter import client as meter_client
from . import implement

BRANCH = "airlock-review"   # the reviewer's branch, in the run's own clone only; deleted when it is done
MAX_BYTES = 32 * 1024
TURNS = {"review": 60, review.WHOLE: 150}
REASONS = {
    "budget": "too little was left of the cost limit",
    "sandbox_failed": "the reviewer's sandbox could not be started",
    "misconfigured": "the reviewer's sandbox could not be set up",
    "meter_unreachable": "the meter did not answer",
    "over_budget": "the reviewer reached its cost cap",
    "worker_lost": "the reviewer's sandbox stopped while it worked",
    "worker_crashed": "the reviewer ended before it finished",
    "denied": "the gateway refused the reviewer",
    "timed_out": "the reviewer ran out of time",
    "connection_lost": "the connection was lost",
    "nothing_written": "the reviewer wrote nothing",
    "too_large": "what the reviewer wrote was too large",
    "not_a_list": "what the reviewer wrote was not a list of findings",
    "credential": "what the reviewer wrote held the credential and was withheld",
    "error": "the review stopped on an error of its own",
}
# The reviewer spent its money: the whole project is not read again until as many tickets have gone by. After any other
# reason it is tried again when the lane's next ticket is delivered.
SETTLED = frozenset({"over_budget", "timed_out", "nothing_written", "too_large", "not_a_list", "credential"})


class _No(Exception):
    """Why there is no review: one key of REASONS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _open(ctx: Context, folder: Path, clone: Path, tip: str, prepared: dict, whole: bool) -> None:
    ctx.drop_session()
    if not (folder / "work.bundle").exists():
        implement._copy_spec(ctx.lane.spec, folder / "spec")
        gitio.bundle(clone, tip, BRANCH, folder / "work.bundle")
        if not whole:
            (folder / "ticket.md").write_text(ctx.ticket().body, encoding="utf-8")
    meter = implement._meter(ctx)

    def named(name: str) -> None:
        ctx.event("sandbox_started", {"name": name, "role": "reviewer"})
        if meter is not None:
            meter.beat(name, ctx.run_key)

    images = lane_images.for_run(ctx.lane, clone, prepared["base_commit"], ctx.base_image)
    try:
        ctx.session = ctx.services.sandboxes.open_reviewer(
            bundle=folder / "work.bundle", branch=BRANCH, identity=(ctx.lane.commit.name, ctx.lane.commit.email),
            spec=folder / "spec", ticket=None if whole else folder / "ticket.md", credential=ctx.lane.credential,
            on_start=named, image=images["dev"],
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise _No("meter_unreachable") from None
    except SandboxError:
        raise _No("sandbox_failed") from None


def _work(ctx: Context, folder: Path, stage: str, text: str, usd: float) -> tuple[bytes, dict]:
    """Run the reviewer and take its file out: the file's bytes, and what the stage records of the worker."""
    trajectory = ctx.folder / f"trajectory-{ctx.seq}.jsonl"
    spend = prices.Spend()

    def on_call(call: dict) -> None:
        spend.call(call)
        ctx.event("model_call", {"stage": stage, "iteration": ctx.iteration,
                                 **{key: implement._clean(ctx, value) for key, value in call.items()}})

    reader = worker.Reader(trajectory, on_call, spend.printed, spend.search_call,
                           gateway=implement._meter(ctx) is not None, stage=stage)
    argv = worker.command(text, model=ctx.lane.quality.review.model, web_search=False, max_turns=TURNS[stage],
                          cache=ctx.lane.cache, tools=worker.READER_TOOLS)
    ctx.stage_searches = lambda: spend.searches
    try:
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=usd)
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
    if ran.timed_out:
        raise _No("timed_out")
    if network.lost(ctx, reader):
        raise _No("connection_lost")
    if reader.result is None:
        raise _No("worker_crashed")
    taken = folder / "review.json"
    try:
        ctx.session.pull_capped(REVIEW, taken, limit=MAX_BYTES)
    except openshell.OverLimit:
        raise _No("too_large") from None
    except SandboxError:
        raise _No("nothing_written") from None
    data = taken.read_bytes()
    if ctx.session.redact(data) != data:
        taken.unlink()
        raise _No("credential")
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    return data, {"trajectory": str(trajectory), "exit": ran.exit_code,
                  "turns": implement._whole(result.get("num_turns")), "tool_calls": reader.tool_calls,
                  "output_tokens": implement._whole(usage.get("output_tokens")) or 0}


def _reviewed(ctx: Context, folder: Path, stage: str, clone: Path, tip: str, usd: float) -> tuple[list[dict], int, dict]:
    """The findings, how many were dropped, and what is recorded of the worker. Run once more when the connection
    dropped and came back."""
    prepared, whole = ctx.out("prepare"), stage == review.WHOLE
    guidelines = ctx.lane.quality.guidelines
    text = (crossing.review_whole_prompt(review.MOST_WHOLE, guidelines) if whole
            else crossing.review_prompt(prepared["base_commit"], review.MOST, guidelines))
    first = 0.0
    for attempt in (1, 2):
        if ctx.lane.budgets.ticket_usd - ctx.spent - first < usd:
            raise _No("budget")
        try:
            _open(ctx, folder, clone, tip, prepared, whole)
            data, worked = _work(ctx, folder, stage, text, usd)
            try:
                kept, dropped = review.findings(data, clone, tip, review.MOST_WHOLE if whole else review.MOST,
                                                ctx.session.redact, words.for_lane(ctx.lane))
            except review.Unreadable:
                raise _No("not_a_list") from None
            except review.HoldsCredential:
                (folder / "review.json").unlink(missing_ok=True)
                raise _No("credential") from None
            return kept, dropped, worked
        except _No as no:
            if no.reason != "connection_lost" or attempt == 2:
                raise
            first = _cost(ctx)
            if not network.again(ctx, stage, stop=False):
                raise
        finally:
            ctx.drop_session()
            if attempt == 2:
                implement.add_spent(ctx, first)
    raise AssertionError("unreachable")


def _cost(ctx: Context) -> float:
    cost = float(ctx.stage_cost()) if ctx.stage_cost is not None else 0.0
    if ctx.metered is not None:
        cost = max(cost, ctx.metered)
    return round(cost, 6)


def _run(ctx: Context, stage: str, usd: float) -> tuple[str, dict]:
    output: dict = {"model": ctx.lane.quality.review.model}
    ctx.drop_session()   # the reviewer never meets the worker's sandbox
    ctx.metered = None
    folder = ctx.stage_dir()

    def no(reason: str) -> tuple[str, dict]:
        return "done", {**output, "reason": reason, "settled": reason in SETTLED, "cost_usd": _cost(ctx)}

    try:
        prepared = ctx.out("prepare")
        clone = Path(prepared["clone"])
        output["commit"] = tip = gitio.rev(clone, prepared["branch"])
        try:
            kept, dropped, worked = _reviewed(ctx, folder, stage, clone, tip, usd)
        finally:
            if gitio.has_branch(clone, BRANCH):
                gitio.git("update-ref", "-d", f"refs/heads/{BRANCH}", cwd=clone)
        return "done", {**output, **worked, "findings": kept, "dropped": dropped, "settled": True, "cost_usd": _cost(ctx)}
    except _No as why:
        return no(why.reason)
    except Fault as fault:   # the credential, or an image that is not built
        return no(fault.kind if fault.kind in REASONS else "error")
    except Exception:   # a bug here is not the ticket's
        try:
            redact = ctx.services.sandboxes.redactor(ctx.lane.credential)
            (folder / "review-error.txt").write_bytes(redact(traceback.format_exc().encode()))
        except Exception:
            pass   # the reason alone is kept
        return no("error")
    finally:
        ctx.drop_session()


def notes(ctx: Context, *, bare: bool) -> list[str]:
    """The pull request's "Review notes" from the run's latest review, as the ledger has it: after feedback that
    changed nothing, the pull request is written again and the review it had still stands."""
    said = [event.body.get("output") for event in ctx.ledger.events(ctx.run_id)
            if event.kind == "stage_finished" and event.body.get("stage") == "review" and event.body.get("signal")]
    return review.section(said[-1], REASONS, bare=bare) if said else []


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    return _run(ctx, "review", ctx.lane.quality.review.usd)


def run_whole(ctx: Context, node: StageNode) -> tuple[str, dict]:
    return _run(ctx, review.WHOLE, ctx.lane.quality.review.whole_usd)
