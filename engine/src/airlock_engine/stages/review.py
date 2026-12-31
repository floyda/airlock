"""On a lane with `quality.review`. One model in a fresh sandbox reads each attempt that passed and writes at most five
findings about what tests cannot see: code nothing needs, repeats, hidden links, misplaced work, interfaces a caller
cannot follow, and a fault it comes upon. At every `whole_every`th ticket, just before that, the same is asked of the
whole project.

The reviewer is given the repository, the specification and the ticket: never a hidden test or what one
found. Its file comes out as capped bytes and is only ever parsed (review.py). The host decides what goes back to the
worker: findings at or above the lane's `send_back` risk that the worker has not disputed, while an attempt and the
money for one are left. When one such finding is still open and no round can be started, or the review that was to look at
its repair came to nothing, or the worker disputed one of a high risk that still stands, the signal is `held`: nothing is
delivered, and the ticket is handed back to a person. So is one whose review the model declined, by the fault
`review_refused`. Any other review that comes to nothing fails no ticket: the attempt is delivered and the owner told. The
output holds the findings, or a reason in fixed words (airlock-lab design notes 2026-12-26-airlock-code-quality-design.md,
2026-12-30-airlock-review-sends-faults-back-design.md and 2026-12-30-airlock-review-finds-what-a-change-broke-design.md)."""
from __future__ import annotations

import traceback
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from airlock_sandbox import openshell
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import REVIEW

from .. import crossing, gitio, lane_images, network, prices, raised, review, rounds, worker, words
from ..context import Context
from ..faults import REFUSED, Fault, declined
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
    REFUSED: "the model declined to review this",
    "timed_out": "the reviewer ran out of time",
    "connection_lost": "the connection was lost",
    "nothing_written": "the reviewer wrote nothing",
    "too_large": "what the reviewer wrote was too large",
    "not_a_list": "what the reviewer wrote was not a list of findings",
    "credential": "what the reviewer wrote held the credential and was withheld",
    "error": "the review stopped on an error of its own",
}
# The reviewer spent its money, or its model declined and would again: the whole project is not read again until as many tickets have gone by. After any other
# reason it is tried again when the lane's next ticket is delivered.
SETTLED = frozenset({REFUSED, "over_budget", "timed_out", "nothing_written", "too_large", "not_a_list", "credential"})


class _No(Exception):
    """Why there is no review: one key of REASONS."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _open(ctx: Context, folder: Path, clone: Path, tip: str, prepared: dict) -> None:
    ctx.drop_session()
    if not (folder / "work.bundle").exists():
        implement._copy_spec(ctx.lane.spec, folder / "spec")
        gitio.bundle(clone, tip, BRANCH, folder / "work.bundle")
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
            spec=folder / "spec", ticket=folder / "ticket.md", credential=ctx.lane.credential,
            on_start=named, image=images["dev"],
            meter={"run_key": ctx.run_key, "hard_usd": ctx.lane.budgets.hard(), "web_search": False}
            if meter is not None else None)
    except meter_client.MeterDown:
        raise _No("meter_unreachable") from None
    except SandboxError:
        raise _No("sandbox_failed") from None


def _work(ctx: Context, folder: Path, stage: str, text: str, usd: float, room: float) -> tuple[bytes, dict]:
    """Run the reviewer and take its file out: the file's bytes, and what the stage records of the worker. room is what
    the run has left for it, which its cap may not be stretched past."""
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
        ran, _ = implement._work(ctx, argv, reader, spend, limit_usd=usd, room_usd=room)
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
        raise _No("connection_lost")
    if reader.result is None:
        raise _No("worker_crashed")
    taken = folder / "review.json"
    try:
        ctx.session.pull_capped(REVIEW, taken, limit=MAX_BYTES)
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


def _reviewed(ctx: Context, folder: Path, stage: str, clone: Path, tip: str, usd: float,
              earlier: Sequence[tuple[dict, str]]) -> tuple[list[dict], int, dict]:
    """The findings, how many were dropped, and what is recorded of the worker. Run once more when the connection
    dropped and came back."""
    prepared, whole = ctx.out("prepare"), stage == review.WHOLE
    guidelines = ctx.lane.quality.guidelines
    text = (crossing.review_whole_prompt(prepared["base_commit"], review.MOST_WHOLE, guidelines) if whole
            else crossing.review_prompt(prepared["base_commit"], review.MOST, guidelines, earlier))
    # The change's own review comes after the whole project's: what it may cost is kept for it.
    keep = ctx.lane.quality.review.usd if whole else 0.0
    first = 0.0
    for attempt in (1, 2):
        if (room := ctx.most() - ctx.spent - first - keep) < usd:
            raise _No("budget")
        try:
            _open(ctx, folder, clone, tip, prepared)
            data, worked = _work(ctx, folder, stage, text, usd, room)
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


@contextmanager
def _worker_aside(ctx: Context) -> Iterator[None]:
    """The worker's sandbox and conversation, put aside while the reviewer works in a sandbox of its own, and put back
    for the worker to go on with if it is sent round. The reviewer never meets them."""
    kept = ctx.session, ctx.session_id, ctx.session_cost, ctx.session_rounds
    ctx.session = None
    try:
        yield
    finally:
        ctx.drop_session()
        ctx.session, ctx.session_id, ctx.session_cost, ctx.session_rounds = kept


def _run(ctx: Context, stage: str, usd: float, earlier: Sequence[tuple[dict, str]] = ()) -> dict:
    with _worker_aside(ctx):
        return _read(ctx, stage, usd, earlier)


def _read(ctx: Context, stage: str, usd: float, earlier: Sequence[tuple[dict, str]]) -> dict:
    output: dict = {"model": ctx.lane.quality.review.model}
    ctx.metered = None
    folder = ctx.stage_dir()

    def no(reason: str) -> dict:
        return {**output, "reason": reason, "settled": reason in SETTLED, "cost_usd": _cost(ctx)}

    try:
        prepared = ctx.out("prepare")
        clone = Path(prepared["clone"])
        output["commit"] = tip = gitio.rev(clone, prepared["branch"])
        try:
            kept, dropped, worked = _reviewed(ctx, folder, stage, clone, tip, usd, earlier)
            _brought_in(clone, prepared["base_commit"], tip, kept, stage == review.WHOLE)
        finally:
            if gitio.has_branch(clone, BRANCH):
                gitio.git("update-ref", "-d", f"refs/heads/{BRANCH}", cwd=clone)
        return {**output, **worked, "findings": kept, "dropped": dropped, "settled": True, "cost_usd": _cost(ctx)}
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


def _brought_in(clone: Path, base: str, tip: str, findings: list[dict], whole: bool) -> None:
    """Hold each fault to the ticket's change, read from git: a `cause` is kept only when it names a line the ticket added
    or changed. A fault from the reading of the whole project is marked as the ticket's when it is in such a line itself,
    or has such a cause."""
    faults = [each for each in findings if review.is_fault(each) and (whole or "cause" in each)]
    moved = gitio.renames(clone, base, tip) if faults else {}

    def changed(place: dict) -> bool:
        lines = gitio.added_lines(clone, base, tip, place["file"], moved.get(place["file"]))
        return any(first <= place["line"] <= last for first, last in lines)

    for each in faults:
        if "cause" in each and not changed(each["cause"]):
            del each["cause"]
        if whole and ("cause" in each or changed(each)):
            each["ours"] = True


def _answered(ctx: Context, clone: Path, tip: str, found: raised.Record) -> list[str]:
    """What became of each finding the last review sent back, now that a later attempt has passed: changed when the file
    it names, or the one its cause names, differs from what was reviewed, else disputed."""
    if not found.last:
        return []
    before = next(each["commit"] for each in reversed(found.reviews) if each.get("sent"))
    paths = [{each.finding["file"], (each.finding.get("cause") or each.finding)["file"]} for each in found.last]
    differs = {path: gitio.changed(clone, before, tip, path) for path in set().union(*paths)}
    return ["changed" if any(differs[path] for path in each) else "disputed" for each in paths]


def parts(ctx: Context, *, bare: bool) -> review.Parts:
    """The pull request's paragraphs on the run's review."""
    return raised.parts(ctx.ledger.events(ctx.run_id), REASONS, bare=bare)


def _decided(ctx: Context, node: StageNode, output: dict, disputed: list[dict], before: list[dict]) -> tuple[str, dict]:
    """Whether the worker is sent round, and with what, or the ticket is held for a person. before is what the reviews
    before this one left open."""
    setting = ctx.lane.quality.review
    whole = ctx.outputs.get((review.WHOLE, ctx.iteration))
    found = review.shown(output)
    ours = [each for each in review.shown(whole) if each.get("ours") is True
            and not any(review.is_fault(other) and (other["file"], other["line"]) == (each["file"], each["line"])
                        for other in found)]
    if ours:
        output["ours"] = ours
    if setting.send_back == "none":
        return "done", output
    if "reason" in output and before:   # what was sent back may be put right, and nobody has looked
        return "held", {**output, "held": before, "why": "unreviewed"}
    left = sorted((each for each in found + ours if review.goes_back(each, setting.send_back)
                   and not raised.silenced(each, disputed)), key=review.rank)
    # One of a high risk that the worker disputed and this review reports again: a person settles it.
    stood = [each for each in found + ours if raised.silenced(each, disputed) and raised.stands(each, disputed)]
    if stood and not left:
        return "held", {**output, "held": stood, "why": "disputed"}
    if stood:
        output["stood"] = stood
    if not left and ctx.signals.get(("size", ctx.iteration)) != "over":
        return "done", output
    if (why := rounds.why_not(ctx, node, now=output["cost_usd"], keep=setting.usd)) is not None:
        return ("held", {**output, "held": left, "why": why}) if left else ("done", {**output, "why": why})
    return "send_back", {**output, "sent": left[:crossing.MOST_SENT]}


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    earlier: list[tuple[dict, str]] = []
    answered: list[str] = []
    disputed: list[dict] = []
    before: list[dict] = []
    try:
        found, prepared = raised.record(ctx.ledger.events(ctx.run_id)), ctx.out("prepare")
        clone = Path(prepared["clone"])
        answered = _answered(ctx, clone, gitio.rev(clone, prepared["branch"]), found)
        for each, end in zip(found.last, answered):
            each.end = end
        disputed, before = found.disputed(), found.open()
        earlier = [(each.finding, each.end) for each in found.last]
        earlier += [(each, "disputed") for each in disputed if each not in [finding for finding, _ in earlier]]
    except Exception as exc:   # what went before cannot be read: the change is reviewed as if it were the first time
        ctx.event("review_failed", {"error": type(exc).__name__})   # the type only: the words could hold anything
    output = _run(ctx, "review", ctx.lane.quality.review.usd, earlier)
    if answered:
        output["answered"] = answered
    if output.get("reason") == REFUSED:
        # Its review is part of what a ticket passes: one its model declined is handed back, never delivered.
        ctx.stage_cost = lambda: output["cost_usd"]
        raise Fault("review_refused", declined("review this", output["model"]), ended_by=REFUSED, output=output)
    try:
        return _decided(ctx, node, output, disputed, before)
    except Exception as exc:
        ctx.event("review_failed", {"error": type(exc).__name__})
        if ctx.lane.quality.review.send_back == "none" or not (before or output.get("findings")):
            return "done", output
        return "held", {**output, "held": before or output["findings"], "why": "error"}   # never past what was found


def run_whole(ctx: Context, node: StageNode) -> tuple[str, dict]:
    return "done", _run(ctx, review.WHOLE, ctx.lane.quality.review.whole_usd)
