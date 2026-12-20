"""pipelines: gate. Runs the project's own pipeline for the ticket's branch for an attempt that met every criterion,
and waits for it. Green passes; red sends the worker round again with what crosses; anything else stops the run for
a person, never passing or failing it. airlock never retries a job or a pipeline.

On GitLab the pipeline is the branch's until the ticket's merge request is open, and the merge request's after: a
merged-results one when the project has those on.

On GitHub airlock starts nothing: the pipeline is every workflow run the push of the passing commit started, which the
stage waits for until the set has settled and every run has ended."""
from __future__ import annotations

from pathlib import Path

from .. import crossing, forge, gitio
from ..context import Context
from ..faults import Fault
from ..graph import StageNode

WAIT = 30            # seconds between two looks at a running pipeline
SPARE = 4 * 1024     # bytes read past a job's cap, for the escapes cleaning takes out
SETTLE = 120         # GitHub: seconds after the stage starts before a push with no runs at all is taken to have none
QUIET = 30           # GitHub: seconds with no new run, every run seen ended, before the set of runs is complete
FIRST_LOOKS = (5, 5, 10, 10)   # GitHub: seconds between the first looks, then WAIT: most pushes' runs end quickly
MOST_JOBS = 1000     # GitHub: failed jobs read at most across a push's red runs
NEITHER = ("cancelled", "skipped", "action_required", "startup_failure", "stale")   # GitHub: neither pass nor fail
NO_RUNS = ("no workflow runs for a push to the ticket's branch; gate needs one that does (Actions may be off, no "
           "workflow may run on a push to the branch, or the commit message may skip CI)")


def _recorded(ctx: Context, commit: str) -> tuple[int, str] | None:
    """The pipeline this iteration started for the commit and its kind, as the ledger has them: a resumed run asks
    about it again. A pipeline recorded before kinds were is a branch pipeline."""
    found = None
    for event in ctx.ledger.events(ctx.run_id):
        body = event.body
        if (event.kind == "pipeline_started" and body.get("iteration") == ctx.iteration
                and body.get("commit") == commit and type(body.get("pipeline")) is int):
            kind = body.get("kind", "branch")
            found = (body["pipeline"], kind if kind in forge.GATE_KINDS else "branch")
    return found


def _refused(kind: str) -> Fault:
    """GitLab's plain no to starting the gate's pipeline, in words naming the kind asked for."""
    if kind == "branch":
        return Fault("misconfigured", "the project's pipeline does not run for the ticket's branch (GitLab would not "
                                      "start a branch pipeline); gate needs one that does")
    return Fault("misconfigured", "the project's pipeline does not run for the ticket's merge request (GitLab would "
                                  "not start a merge request pipeline; the project's rules may skip such pipelines); "
                                  "gate needs one that does")


def _unfinished(detail: str) -> Fault:
    return Fault("pipeline_unfinished", detail)


class _Looks:
    """A look at a running pipeline that cannot be made is not the end: the stage keeps looking every WAIT seconds
    until the lane's pipeline_minutes run out, as for a pipeline still running. The first look that failed, and the
    first good one after it, are recorded. A refused login, permission or rate limit, or an answer too large to read,
    is the forge answering, not a dropped connection: that still stops the run at once."""

    def __init__(self, ctx: Context, commit: str, *, github: bool) -> None:
        self.ctx, self.commit, self.github = ctx, commit, github
        self.failing = False

    def failed(self, what: str, exc: Exception) -> None:
        if isinstance(exc, forge.TooMany) or (isinstance(exc, forge.Unreachable) and forge.REFUSED.search(str(exc))):
            raise (_asked(what, exc) if self.github else _unfinished(f"GitLab could not be asked about {what}")) from None
        if not self.failing:
            self.failing = True
            self.ctx.event("pipeline_look_failed", {"iteration": self.ctx.iteration, "commit": self.commit})

    def good(self) -> None:
        if self.failing:
            self.failing = False
            self.ctx.event("pipeline_look_back", {"iteration": self.ctx.iteration, "commit": self.commit})


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    lane, lab = ctx.lane, ctx.services.forge
    if lane.repo.pipelines != "gate":
        raise Fault("misconfigured", "the pipeline stage is only for a lane with pipelines: gate")
    if ctx.signals.get(("filter", ctx.iteration)) != "passed":
        # check refuses such a graph; a pipeline must never stand in for the hidden tests.
        raise Fault("misconfigured", "the pipeline stage runs only after filter passed in the same iteration")
    prepared = ctx.out("prepare")
    name, branch = lane.repo.name, prepared["branch"]
    commit = gitio.rev(Path(prepared["clone"]), branch)
    if lane.repo.forge == "github":
        return _github(ctx, lab, name, branch, commit)
    recorded = _recorded(ctx, commit)
    number, kind = recorded if recorded is not None else (None, "branch")
    try:
        if number is not None and lab.pipeline_state(name, number) == "gone":
            number = None   # only a pipeline GitLab no longer has is started again
        if number is None:
            # With the branch's merge request open, its pipeline; else the branch's (issue 40).
            gated = lab.start_gate_pipeline(name, branch, commit)
            if gated.number is None:
                raise _refused(gated.kind)
            number, kind = gated.number, gated.kind
            ctx.event("pipeline_started", {"iteration": ctx.iteration, "commit": commit, "pipeline": number,
                                           "kind": kind, "url": lab.pipeline_url(name, number)})
        state = _wait(ctx, lab, name, number, commit)
    except (forge.Unreachable, OSError):
        raise _unfinished(f"GitLab could not be asked about pipeline {number}" if number is not None
                          else "GitLab could not be asked to start a pipeline") from None
    url = lab.pipeline_url(name, number)
    found = {"pipeline": number, "kind": kind, "url": url, "commit": commit, "state": state}
    if state == "success":
        return "passed", found
    if state != "failed":
        raise _unfinished(f"pipeline {number} ended {state}; it neither passes nor fails the attempt")
    return "failed", {**found, "jobs": _crossed(ctx, lab, name, number).listed()}


def _moved(ctx: Context, commit: str, key: str, number: int, state: str) -> None:
    """Record that a pipeline or workflow run is in a new state, so a person watching can see it queued, running or
    ended, and since when. Airlock's own words only, from a fixed list."""
    ctx.event("pipeline_state", {"iteration": ctx.iteration, "commit": commit, key: number, "state": state})


def _wait(ctx: Context, lab, name: str, number: int, commit: str) -> str:
    """Ask every WAIT seconds until the pipeline ends, for at most the lane's pipeline_minutes. Waiting does not
    count against stage_minutes. Each change of state is recorded as it is seen."""
    clock, sleep = ctx.services.clock, ctx.services.sleep
    deadline = clock() + ctx.lane.pipeline_minutes * 60
    was = None
    looks = _Looks(ctx, commit, github=False)
    while True:
        try:
            state = lab.pipeline_state(name, number)
        except (forge.Unreachable, OSError) as exc:
            looks.failed(f"pipeline {number}", exc)
            if clock() >= deadline:
                raise _unfinished(f"GitLab could not be asked about pipeline {number}, and the lane's "
                                  f"{ctx.lane.pipeline_minutes} minutes ran out") from None
            sleep(WAIT)
            continue
        looks.good()
        if state == "gone":
            raise _unfinished(f"pipeline {number} is gone")
        if state != was:
            _moved(ctx, commit, "pipeline", number, state)
            was = state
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


# GitHub.

def _seen(ctx: Context, commit: str) -> dict[int, forge.Run]:
    """The runs this iteration has seen for the commit, as the ledger has them: a resumed run asks about them again,
    even once GitHub's listing no longer gives them."""
    found: dict[int, forge.Run] = {}
    for event in ctx.ledger.events(ctx.run_id):
        body = event.body
        if (event.kind == "pipeline_started" and body.get("iteration") == ctx.iteration
                and body.get("commit") == commit and type(body.get("run")) is int
                and isinstance(body.get("workflow"), str)):
            found[body["run"]] = forge.Run(body["run"], body["workflow"])
    return found


def _asked(what: str, exc: Exception) -> Fault:
    """GitHub that could not be asked, in airlock's own words: the permission likely missing when it refused, or
    that it answered with more than airlock reads."""
    if isinstance(exc, forge.TooMany):
        return _unfinished(f"GitHub answered about {what} with more than airlock reads: {exc}")
    hint = "; the gh login may lack Actions: read" if "Actions: read" in str(exc) else ""
    return _unfinished(f"GitHub could not be asked about {what}{hint}")


def _github(ctx: Context, hub, name: str, branch: str, commit: str) -> tuple[str, dict]:
    """Wait for the runs the push of the commit started to settle and end, then judge them. Starts nothing."""
    clock, sleep = ctx.services.clock, ctx.services.sleep
    start = clock()
    minutes = ctx.lane.pipeline_minutes
    deadline = start + max(minutes * 60, SETTLE)
    runs = _seen(ctx, commit)
    ended: dict[int, str] = {}
    was: dict[int, str] = {}
    newest = start
    looks = 0
    tried = _Looks(ctx, commit, github=True)
    while True:
        try:
            listed = hub.push_runs(name, branch, commit)
        except (forge.Unreachable, OSError) as exc:
            tried.failed("the workflow runs", exc)
            if clock() >= deadline:
                raise _unfinished(f"GitHub could not be asked about the workflow runs, and the lane's {minutes} "
                                  "minutes ran out") from None
            sleep(WAIT)
            continue
        for each in listed:
            if each.id not in runs:
                runs[each.id] = each
                newest = clock()
                ctx.event("pipeline_started", {"iteration": ctx.iteration, "commit": commit, "run": each.id,
                                               "workflow": each.workflow, "url": hub.pipeline_url(name, each.id)})
        missed = False
        for number in sorted(runs):
            if number in ended:
                continue
            try:
                state = hub.run_state(name, number, commit)
            except (forge.Unreachable, OSError) as exc:
                tried.failed(f"workflow run {number}", exc)
                missed = True
                break
            if state == "gone":
                raise _unfinished(f"workflow run {number} is gone")
            if was.get(number) != state:
                _moved(ctx, commit, "run", number, state)
                was[number] = state
            if state not in forge.ON_THE_WAY:
                ended[number] = state
        if not missed:
            tried.good()
        now = clock()
        if not runs and now - start >= SETTLE and not tried.failing:
            raise Fault("misconfigured", NO_RUNS)
        if runs and len(ended) == len(runs) and now - newest >= QUIET and not missed:
            break
        if now >= deadline:
            if missed:
                raise _unfinished(f"GitHub could not be asked about the workflow runs, and the lane's {minutes} "
                                  "minutes ran out")
            raise _unfinished(f"the workflow runs did not finish within {minutes} minutes")
        sleep(FIRST_LOOKS[looks] if looks < len(FIRST_LOOKS) else WAIT)
        looks += 1
    order = sorted(runs)
    for number in order:
        if ended[number] in NEITHER:
            raise _unfinished(f"workflow run {number} ended {ended[number]}; it neither passes nor fails the attempt")
    red = [number for number in order if ended[number] == "failed"]
    found = {"runs": order, "urls": [hub.pipeline_url(name, number) for number in order],
             "red": [hub.pipeline_url(name, number) for number in red], "commit": commit,
             "state": "failed" if red else "success"}
    if not red:
        return "passed", found
    return "failed", {**found, "jobs": _crossed_runs(ctx, hub, name, [runs[number] for number in red]).listed()}


def _crossed_runs(ctx: Context, hub, name: str, red: list) -> crossing.PipelineFailed:
    """What crosses from the red runs: each failed job, run by run, and its log's tail when it can be read."""
    caps = ctx.lane.pipeline_caps
    redact = (ctx.session.redact if ctx.session is not None
              else ctx.services.sandboxes.redactor(ctx.lane.credential))
    failed = []
    for each in red:
        try:
            failed += hub.run_jobs_failed(name, each)
        except (forge.Unreachable, OSError) as exc:
            raise _asked(f"the failed jobs of workflow run {each.id}", exc) from None
        if len(failed) > MOST_JOBS:
            raise _unfinished(f"the workflow runs have more than {MOST_JOBS} failed jobs")
    jobs = []
    for job in failed:
        try:
            data, whole = hub.job_log(name, job.id, caps.job_kb * 1024 + SPARE)
        except forge.Unreachable as exc:
            if forge.REFUSED.search(str(exc)):
                # A refused login, permission or rate limit is GitHub that could not be asked, never a red attempt.
                raise _asked(f"the log of job {job.id}", exc) from None
            data, whole = None, True   # too long, timed out, or otherwise not to be had: named, not shown
        except OSError:
            data, whole = None, True
        jobs.append((job.name, job.stage, data, whole, job.step))
    return crossing.pipeline_failed(jobs, caps, redact, forge="github")
