"""Makes the host's own clean clone of the repo and the ticket's branch in it. Nothing is pushed yet."""
from __future__ import annotations

from .. import gitio, lane_images, lanes, lessons, tickets, words
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    _every_id_named(ctx)
    lessons_hash = _lessons(ctx)
    clone = ctx.folder / "clone.git"
    base = ctx.services.forge.clone(ctx.lane.repo.name, ctx.lane.repo.base, clone)
    guidelines = ctx.lane.quality.guidelines if ctx.lane.quality is not None else None
    if guidelines is not None and gitio.show(clone, base, guidelines) is None:
        raise Fault("misconfigured", f"the lane's guidelines file {guidelines} is not in the repository's "
                                     f"{ctx.lane.repo.base} branch; nothing was handed to a worker")
    branch = _branch(ctx, clone)
    gitio.set_branch(clone, branch, base)
    # The lane's images are named from the base commit in this clone, the same commit the ticket's branch starts
    # at. `airlock check` asked the forge the same question before the run; this is the answer the run goes by.
    images = lane_images.for_run(ctx.lane, clone, base, ctx.base_image)
    # Which image this run's sandboxes start from, so a result can be traced to the harness that judged it. The
    # lane's images are recorded for the ledger only: each stage works them out again.
    # What CI configuration a worker's commit may not change, worked out once from the base commit, so that a
    # resumed run goes by the rule it started with. A lane that allows workflows guards nothing: no rule is asked.
    ci_rule = None if ctx.lane.repo.allow_workflows else ctx.services.forge.ci_rule(ctx.lane.repo.name, clone, base)
    return "ready", {"clone": str(clone), "branch": branch, "base_commit": base,
                     "image": ctx.services.sandboxes.image(), "lane_images": images, "ci_rule": ci_rule,
                     "lessons_hash": lessons_hash}


SPEC_NAMES_TOO_FEW = ("the lane refuses every criterion id in a commit (criteria: all), and the spec folder does not "
                      "name every criterion id of the hidden tests, or cannot be read; nothing was handed to a worker")


def _every_id_named(ctx: Context) -> None:
    """With `criteria: all` a refusal can name an id outside the gate, so the spec must name every id, or the
    refusal would tell the worker one it never read. `airlock check` asks the same, but the spec or the hidden
    tests can change after it, so each run asks again before any worker starts. The words name no id."""
    footprint = ctx.lane.footprint
    if footprint is None or footprint.criteria != "all":
        return
    try:
        if words.unnamed(ctx.lane.spec, tickets.criteria(ctx.lane.holdouts)):
            raise Fault("misconfigured", SPEC_NAMES_TOO_FEW)
    except (words.SpecUnreadable, tickets.TicketError):
        raise Fault("misconfigured", SPEC_NAMES_TOO_FEW) from None


def _lessons(ctx: Context) -> str | None:
    """Check the owner's lessons again, since the file or the hidden tests can change after `airlock check`, and keep
    the run's own copy, so that every worker of the run is told the same. Returns the copy's hash; None for a lane
    with no lessons, or a file that is missing or empty."""
    if ctx.lane.lessons is None:
        return None
    if (why := lessons.problem(ctx.lane)) is not None:
        raise Fault("misconfigured", why + "; nothing was handed to a worker")
    text = lessons.read(ctx.lane.lessons.file)
    if text is None:
        return None
    (ctx.folder / lessons.COPY).write_bytes(text.encode())
    return lessons.text_hash(text)


def _branch(ctx: Context, clone) -> str:
    """The ticket's branch: ticket/<run id>, or the lane's template filled in. The counter steps past any branch the
    forge already has, so a ledger started again (another folder, another machine) never reuses a name."""
    template = _template(ctx)
    if template is None:
        return lanes.branch_name(None, "", 0, ctx.run_id)
    ticket, counter = ctx.ticket().id, _counter(ctx)
    while gitio.has_branch(clone, name := lanes.branch_name(template, ticket, counter, ctx.run_id)):
        if "{counter}" not in template:
            break
        counter += 1
    return name


def _template(ctx: Context) -> str | None:
    footprint = ctx.lane.footprint
    return footprint.branch if footprint is not None else None


def _counter(ctx: Context) -> int:
    """This run's number for its ticket, counted from 1 over every run of that ticket the ledger holds, so two runs
    of one ticket never share a branch, whichever lanes they ran on."""
    ours = ctx.ledger.run(ctx.run_id)
    ticket = ours.ticket if ours is not None else ctx.ticket().id
    earlier = [run.run_id for run in ctx.ledger.runs() if run.ticket == ticket]
    return earlier.index(ctx.run_id) + 1 if ctx.run_id in earlier else len(earlier) + 1
