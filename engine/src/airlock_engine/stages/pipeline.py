"""pipelines: gate. Runs the project's own pipeline on the ticket's branch for an attempt that met every criterion,
and waits for it. Green passes; red sends the worker round again with what crosses; anything else stops the run for
a person, never passing or failing it. airlock never retries a job or a pipeline."""
from __future__ import annotations

from pathlib import Path

from .. import crossing, forge, gitio
from ..context import Context
from ..faults import Fault
from ..graph import StageNode

WAIT = 30            # seconds between two looks at a running pipeline
SPARE = 4 * 1024     # bytes read past a job's cap, for the escapes cleaning takes out


def _recorded(ctx: Context, commit: str) -> int | None:
    """The pipeline this iteration started for the commit, as the ledger has it: a resumed run asks about it again."""
    found = None
    for event in ctx.ledger.events(ctx.run_id):
        body = event.body
        if (event.kind == "pipeline_started" and body.get("iteration") == ctx.iteration
                and body.get("commit") == commit and type(body.get("pipeline")) is int):
            found = body["pipeline"]
    return found


def _unfinished(detail: str) -> Fault:
    return Fault("pipeline_unfinished", detail)


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    lane, lab = ctx.lane, ctx.services.forge
    if lane.repo.pipelines != "gate":
        raise Fault("misconfigured", "the pipeline stage is only for a GitLab lane with pipelines: gate")
    if ctx.signals.get(("filter", ctx.iteration)) != "passed":
        # check refuses such a graph; a pipeline must never stand in for the hidden tests.
        raise Fault("misconfigured", "the pipeline stage runs only after filter passed in the same iteration")
    prepared = ctx.out("prepare")
    name, branch = lane.repo.name, prepared["branch"]
    commit = gitio.rev(Path(prepared["clone"]), branch)
    number = _recorded(ctx, commit)
    try:
        if number is not None and lab.pipeline_state(name, number) == "gone":
            number = None   # only a pipeline GitLab no longer has is started again
        if number is None:
            number = lab.start_branch_pipeline(name, branch, commit)
            if number is None:
                raise Fault("misconfigured", "the project's pipeline does not run for the ticket's branch; gate needs "
                                             "one that does")
            ctx.event("pipeline_started", {"iteration": ctx.iteration, "commit": commit, "pipeline": number})
        state = _wait(ctx, lab, name, number)
    except (forge.Unreachable, OSError):
        raise _unfinished(f"GitLab could not be asked about pipeline {number}" if number is not None
                          else "GitLab could not be asked to start a pipeline") from None
    url = lab.pipeline_url(name, number)
    found = {"pipeline": number, "url": url, "commit": commit, "state": state}
    if state == "success":
        return "passed", found
    if state != "failed":
        raise _unfinished(f"pipeline {number} ended {state}; it neither passes nor fails the attempt")
    return "failed", {**found, "jobs": _crossed(ctx, lab, name, number).listed()}


def _wait(ctx: Context, lab, name: str, number: int) -> str:
    """Ask every WAIT seconds until the pipeline ends, for at most the lane's pipeline_minutes. Waiting does not
    count against stage_minutes."""
    clock, sleep = ctx.services.clock, ctx.services.sleep
    deadline = clock() + ctx.lane.pipeline_minutes * 60
    while True:
        state = lab.pipeline_state(name, number)
        if state == "gone":
            raise _unfinished(f"pipeline {number} is gone")
        if state in forge.PIPELINE_ENDS:
            return state
        if clock() >= deadline:
            raise _unfinished(f"pipeline {number} did not finish within {ctx.lane.pipeline_minutes} minutes")
        sleep(WAIT)


def _crossed(ctx: Context, lab, name: str, number: int) -> crossing.PipelineFailed:
    """What crosses from the red pipeline: each failed job, and its log's tail when it can be read."""
    caps = ctx.lane.pipeline_caps
    redact = (ctx.session.redact if ctx.session is not None
              else ctx.services.sandboxes.redactor(ctx.lane.credential))
    jobs = []
    for job in lab.failed_jobs(name, number):
        try:
            data, whole = lab.job_trace(name, job.id, caps.job_kb * 1024 + SPARE)
        except (forge.Unreachable, OSError):
            data, whole = None, True
        jobs.append((job.name, job.stage, data, whole))
    return crossing.pipeline_failed(jobs, caps, redact)
