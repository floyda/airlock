"""`airlock judge`'s first stage: the commit to judge, in the host's own bare clone. The base branch as it is now, or
a passed run's branch merged into it there, with no work tree written and nothing of the branch run on the host."""
from __future__ import annotations

from airlock_sandbox.launcher import BUILD_BRANCH

from .. import gitio, lane_images
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    repo, branch = ctx.lane.repo, ctx.judging.get("branch")
    clone = ctx.folder / "clone.git"
    base = ctx.services.forge.clone(repo.name, repo.base, clone)
    tip, commit = None, base
    if branch is not None:
        if not gitio.has_branch(clone, branch):
            raise Fault("misconfigured", f"the forge no longer has the branch {branch}")
        tip = gitio.rev(clone, branch)
        try:
            commit = gitio.merged(clone, base, tip, f"airlock judge: {branch} merged into {repo.base}")
        except gitio.GitError as exc:
            raise Fault("misconfigured", f"the merge could not be made: {exc}") from None
        if commit is None:
            return "no_merge", {"base_commit": base, "tip": tip,
                                "reason": f"the branch no longer merges cleanly into {repo.base}"}
    # The images are the lane's, named from the base commit, as a ticket run's are.
    images = lane_images.for_run(ctx.lane, clone, base, ctx.base_image)
    bundle = ctx.stage_dir() / "source.bundle"
    gitio.bundle(clone, commit, BUILD_BRANCH, bundle)
    return "taken", {"clone": str(clone), "base_commit": base, "tip": tip, "commit": commit, "bundle": str(bundle),
                     "lane_images": images, "image": ctx.services.sandboxes.image()}
