"""A joint lane's second stage: each input built in a sandbox of its own, then all of them tested in one."""
from __future__ import annotations

from pathlib import Path

from airlock_sandbox import paths, policies
from airlock_sandbox.launcher import BuildFailed, NoResults, Part
from airlock_sandbox.openshell import SandboxError

from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from .validate import NO_RESULTS


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    lane, gathered = ctx.lane, ctx.out("gather")["inputs"]
    out = ctx.stage_dir() / "validation"
    limit = lane.test_minutes * 60
    parts = [Part(name=name, bundle=Path(gathered[name]["bundle"]), build_cmd=each.build.command,
                  built_dir=each.build.built_dir, image=gathered[name]["dev"] or paths.base(ctx.base_image),
                  policy=policies.build(each.packages) if each.packages else None, max_mb=each.build.max_mb,
                  build_limit=limit)
             for name, each in lane.inputs.items()]
    commits = {name: gathered[name]["commit"] for name in lane.inputs}
    try:
        status = ctx.services.sandboxes.validate_joint(
            parts=parts, holdouts=lane.holdouts, out=out,
            test_image=(gathered[lane.run_on]["run"] if lane.run_on else None) or paths.base(ctx.base_image),
            label="+".join(commit[:12] for commit in commits.values())[:64], test_limit=limit,
            on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except BuildFailed as exc:
        return "build_failed", {"commits": commits, "input": exc.part, "reason": str(exc),
                                "build_log": str(out / f"build-{exc.part}.log")}
    except NoResults as exc:
        raise Fault("holdouts_faulty", NO_RESULTS.get(exc.kind, NO_RESULTS["no_results"])) from None
    except SandboxError as exc:
        raise Fault("sandbox_failed", (str(exc).strip().splitlines() or ["validation failed"])[0]) from None
    if status not in (0, 1):
        raise Fault("holdouts_faulty", f"the harness ended with exit status {status}")
    return "scored", {"commits": commits, "scorecard": str(out / "scorecard.json"), "harness_exit": status}
