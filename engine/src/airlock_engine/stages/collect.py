"""Copies the repo out of the worker sandbox, takes its new commit into the host's clone, and pushes the branch."""
from __future__ import annotations

from pathlib import Path

from airlock_sandbox.openshell import SandboxError

from .. import gitio
from ..context import Context
from ..faults import Fault
from ..graph import StageNode

WORKFLOWS_REFUSED = "the commit changes CI workflows"


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    prepared = ctx.out("prepare")
    clone, branch = Path(prepared["clone"]), prepared["branch"]
    before = gitio.rev(clone, branch)
    if ctx.session is None:
        # The engine was restarted, so the sandbox is gone. If this stage had already taken the worker's
        # commit before it was interrupted, the clone has it: finish the push. Otherwise the work is lost.
        start = ctx.out("implement")["start_commit"]
        if before == start:
            raise Fault("worker_lost", "there is no worker sandbox to collect from")
        ctx.services.forge.push(clone, ctx.lane.repo.name, branch)
        return "new_commit", {"before": start, "after": before, "pushed": True}
    # Only the git data comes out: the working tree may hold links out of the repo, a virtualenv's for one.
    dest = ctx.stage_dir() / "repo"
    try:
        withheld = ctx.session.pull_git(dest)
    except SandboxError as exc:
        raise Fault("worker_lost", (str(exc).strip().splitlines() or ["the repo could not be copied out"])[0]) from None
    if withheld is not None:
        raise Fault("secret_in_repo", withheld)
    # The worker's copy of git is not trusted: its commit is fetched into the host's own clone. A repo refused
    # as unsafe counts as no commit, and the ledger says why, so the two can be told apart.
    after = gitio.fetch_head(clone, dest, on_refused=lambda reason: ctx.event("repo_refused", {"reason": reason}))
    # Only a commit that builds on the branch counts: nothing uncommitted, nothing that rewrites what was pushed.
    if after is None or after == before or not gitio.is_ancestor(clone, before, after):
        return "no_commit", {"before": before, "after": before, "pushed": False}
    # What is pushed is run by the forge if it is a workflow: worker code outside any sandbox. The whole branch
    # is compared with the base, since the push publishes the branch's tip.
    if not ctx.lane.repo.allow_workflows and gitio.changes_workflows(clone, prepared["base_commit"], after):
        ctx.event("repo_refused", {"reason": WORKFLOWS_REFUSED})
        return "no_commit", {"before": before, "after": before, "pushed": False, "refused": "workflows"}
    # The branch moves before the push. A failed push is safe only because forge_unreachable stops the run and
    # a resume, with no session, takes the recovery path above, which pushes the branch tip. If that fault is
    # ever retried in the same process, this stage would find after == before and wrongly say no_commit.
    gitio.set_branch(clone, branch, after)
    ctx.services.forge.push(clone, ctx.lane.repo.name, branch)
    return "new_commit", {"before": before, "after": after, "pushed": True}
