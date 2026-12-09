"""Has exactly the collected commit built and tested in sandboxes. The commit travels as one file."""
from __future__ import annotations

from pathlib import Path

from airlock_sandbox import paths
from airlock_sandbox.launcher import BUILD_BRANCH, BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError

from .. import gitio, lane_images
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


NO_RESULTS = {
    "seal_unavailable": "the harness refused to run: it could not seal the program under test (seal_unavailable); "
                        "its words are in harness.log beside the build log",
    "seal_unknown": "the sandbox image's harness does not know --seal: the image is older than this checkout; "
                    "build the base image again with `airlock-sandbox build-image --name {base}`",
    "no_results": "the test stage produced no results; the harness's words are in harness.log beside the build log",
}


def no_results(kind: str, base: str) -> str:
    """The fixed words for a test stage that left no scorecard, naming the base image the run was given."""
    return NO_RESULTS.get(kind, NO_RESULTS["no_results"]).format(base=base)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    commit = ctx.out("collect")["after"]
    folder = ctx.stage_dir()
    out = folder / "validation"
    # A bundle, not an export: the commit's files are written out only inside the build sandbox.
    prepared = ctx.out("prepare")
    images = lane_images.for_run(ctx.lane.images, Path(prepared["clone"]), prepared["base_commit"],
                                 ctx.base_image)
    gitio.bundle(Path(prepared["clone"]), commit, BUILD_BRANCH, folder / "source.bundle")
    try:
        status = ctx.services.sandboxes.validate(
            bundle=folder / "source.bundle", build_cmd=ctx.lane.build.command, built_dir=ctx.lane.build.built_dir,
            holdouts=ctx.lane.holdouts, out=out, label=commit[:12], test_limit=ctx.lane.budgets.stage_minutes * 60,
            max_mb=ctx.lane.build.max_mb,
            build_image=images["dev"], test_image=images["run"],
            packages=ctx.lane.packages, build_limit=ctx.lane.budgets.stage_minutes * 60,
            on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except BuildFailed as exc:
        # The work's own fault. build.log holds only the build sandbox's output, which never held the hidden
        # tests; it is the one file here a worker may be shown. The harness's output is never written to it.
        return "build_failed", {"commit": commit, "build_log": str(out / "build.log"), "reason": str(exc)}
    except NoResults as exc:
        # A harness that leaves no readable scorecard is a fault in the hidden tests, or in the harness that runs
        # them. Its message quotes the harness, which ran beside them, so none of it is kept: the detail is fixed,
        # one for each kind of fault. The harness's own words are in harness.log, for the operator.
        raise Fault("holdouts_faulty", no_results(exc.kind, paths.base(ctx.base_image))) from None
    except SandboxError as exc:
        # The message can name a hidden test. It goes to the ledger for the operator and never to a worker.
        raise Fault("sandbox_failed", (str(exc).strip().splitlines() or ["validation failed"])[0]) from None
    if status not in (0, 1):
        raise Fault("holdouts_faulty", f"the harness ended with exit status {status}")
    return "scored", {"commit": commit, "build_log": str(out / "build.log"),
                      "scorecard": str(out / "scorecard.json"), "harness_exit": status}
