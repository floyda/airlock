"""`airlock judge`'s second stage: the commit built in a build sandbox and every hidden test run on it in a test
sandbox, as `validate` does for a worker's commit. No model is called."""
from __future__ import annotations

from pathlib import Path

from airlock_sandbox.launcher import BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError

from .. import faults
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from .validate import no_results


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    taken, lane = ctx.out("take"), ctx.lane
    out = ctx.stage_dir() / "validation"
    images = taken["lane_images"]
    try:
        status = ctx.services.sandboxes.validate(
            bundle=Path(taken["bundle"]), build_cmd=lane.build.command, built_dir=lane.build.built_dir,
            holdouts=lane.holdouts, out=out, label=taken["commit"][:12], test_limit=lane.budgets.stage_minutes * 60,
            max_mb=lane.build.max_mb, build_image=images["dev"], test_image=images["run"], packages=lane.packages,
            build_limit=lane.budgets.stage_minutes * 60,
            on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except BuildFailed as exc:
        return "build_failed", {"commit": taken["commit"], "build_log": str(out / "build.log"), "reason": str(exc)}
    except NoResults as exc:
        raise Fault("holdouts_faulty", no_results(exc.kind, ctx.base_image)) from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", faults.whole(exc, "validation failed")) from None
    if status not in (0, 1):
        raise Fault("holdouts_faulty", f"the harness ended with exit status {status}")
    return "scored", {"commit": taken["commit"], "build_log": str(out / "build.log"),
                      "scorecard": str(out / "scorecard.json"), "harness_exit": status}
