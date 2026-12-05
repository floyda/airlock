"""Exports exactly the collected commit and has it built and tested in sandboxes."""
from __future__ import annotations

from pathlib import Path

from airlock_sandbox.launcher import BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError

from .. import gitio
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    commit = ctx.out("collect")["after"]
    folder = ctx.stage_dir()
    out = folder / "validation"
    try:
        gitio.export(Path(ctx.out("prepare")["clone"]), commit, "", folder / "source")
    except gitio.Unexportable as exc:
        # The work's own fault, so the worker is told as it is of any failed build. The line names a path in the
        # commit and nothing else.
        out.mkdir(parents=True)
        (out / "build.log").write_text(f"{exc}\n")
        return "build_failed", {"commit": commit, "build_log": str(out / "build.log"), "reason": str(exc)}
    try:
        status = ctx.services.sandboxes.validate(
            source=folder / "source", build_cmd=ctx.lane.build.command, built_dir=ctx.lane.build.built_dir,
            holdouts=ctx.lane.holdouts, out=out, label=commit[:12], test_limit=ctx.lane.budgets.stage_minutes * 60,
            on_start=lambda role, name: ctx.event("sandbox_started", {"name": name, "role": role}))
    except BuildFailed as exc:
        # The work's own fault. build.log holds only the build sandbox's output, which never held the hidden
        # tests; it is the one file here a worker may be shown. The harness's output is never written to it.
        return "build_failed", {"commit": commit, "build_log": str(out / "build.log"), "reason": str(exc)}
    except NoResults:
        # A harness that leaves no readable scorecard is a fault in the hidden tests. Its message quotes the
        # harness, which ran beside them, so none of it is kept: the detail is fixed.
        raise Fault("holdouts_faulty", "the test stage produced no results") from None
    except SandboxError as exc:
        # The message can name a hidden test. It goes to the ledger for the operator and never to a worker.
        raise Fault("sandbox_failed", (str(exc).strip().splitlines() or ["validation failed"])[0]) from None
    if status not in (0, 1):
        raise Fault("holdouts_faulty", f"the harness ended with exit status {status}")
    return "scored", {"commit": commit, "build_log": str(out / "build.log"),
                      "scorecard": str(out / "scorecard.json"), "harness_exit": status}
