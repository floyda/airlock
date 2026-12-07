"""Makes the host's own clean clone of the repo and the ticket's branch in it. Nothing is pushed yet."""
from __future__ import annotations

from .. import gitio, lane_images
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    clone = ctx.folder / "clone.git"
    base = ctx.services.forge.clone(ctx.lane.repo.name, ctx.lane.repo.base, clone)
    branch = f"ticket/{ctx.run_id}"
    gitio.set_branch(clone, branch, base)
    # The lane's images are named from the base commit in this clone, the same commit the ticket's branch starts
    # at. `airlock check` asked the forge the same question before the run; this is the answer the run goes by.
    images, wrong = lane_images.resolve("the lane", ctx.lane.images, lambda path: gitio.show(clone, base, path))
    if wrong:
        raise Fault("misconfigured", wrong[0])
    # Which image this run's sandboxes start from, so a result can be traced to the harness that judged it.
    return "ready", {"clone": str(clone), "branch": branch, "base_commit": base,
                     "image": ctx.services.sandboxes.image(), "lane_images": images}
