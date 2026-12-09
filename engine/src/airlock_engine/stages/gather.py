"""A joint lane's first stage: the host's own clean clone of each input, at its base branch, and one bundle of each."""
from __future__ import annotations

from airlock_sandbox.launcher import BUILD_BRANCH

from .. import gitio, lane_images
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    found: dict[str, dict] = {}
    for name, each in ctx.lane.inputs.items():
        clone = ctx.folder / "inputs" / f"{name}.git"
        clone.parent.mkdir(parents=True, exist_ok=True)
        base = ctx.services.forge.clone(each.repo.name, each.repo.base, clone)
        # Read from this clone, at the commit that is built: what is merged, never a branch a worker made.
        images, wrong = lane_images.resolve(f"input {name}", each.images,
                                            lambda path, clone=clone, base=base: gitio.show(clone, base, path),
                                            ctx.base_image)
        if wrong:
            raise Fault("misconfigured", wrong[0])
        bundle = ctx.stage_dir() / f"{name}.bundle"
        gitio.bundle(clone, base, BUILD_BRANCH, bundle)
        found[name] = {"commit": base, "bundle": str(bundle), **images}
    return "gathered", {"inputs": found, "image": ctx.services.sandboxes.image()}
