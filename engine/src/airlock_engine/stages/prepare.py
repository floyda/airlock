"""Makes the host's own clean clone of the repo and the ticket's branch in it. Nothing is pushed yet."""
from __future__ import annotations

from .. import gitio, lane_images
from ..context import Context
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    clone = ctx.folder / "clone.git"
    base = ctx.services.forge.clone(ctx.lane.repo.name, ctx.lane.repo.base, clone)
    branch = f"ticket/{ctx.run_id}"
    gitio.set_branch(clone, branch, base)
    # The lane's images are named from the base commit in this clone, the same commit the ticket's branch starts
    # at. `airlock check` asked the forge the same question before the run; this is the answer the run goes by.
    images = lane_images.for_run(ctx.lane.images, clone, base, ctx.base_image)
    # Which image this run's sandboxes start from, so a result can be traced to the harness that judged it. The
    # lane's images are recorded for the ledger only: each stage works them out again.
    # What CI configuration a worker's commit may not change, worked out once from the base commit, so that a
    # resumed run goes by the rule it started with. A lane that allows workflows guards nothing: no rule is asked.
    ci_rule = None if ctx.lane.repo.allow_workflows else ctx.services.forge.ci_rule(ctx.lane.repo.name, clone, base)
    return "ready", {"clone": str(clone), "branch": branch, "base_commit": base,
                     "image": ctx.services.sandboxes.image(), "lane_images": images, "ci_rule": ci_rule}
