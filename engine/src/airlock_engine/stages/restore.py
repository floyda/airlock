"""When no attempt passed after one that was sent round for a file's length or a reviewer's findings: puts the branch back to the attempt that did
pass, by one commit on top whose files are exactly that attempt's. The branch may be pushed already and airlock never
forces a push. The hidden tests' verdict is on those files, so it stands, and filter reads it again from that attempt's
scorecard; the project's own CI runs again on the new commit."""
from __future__ import annotations

from pathlib import Path

from .. import gitio
from ..context import Context
from ..faults import Fault
from ..graph import StageNode

MESSAGE = "Go back to the version that passed its tests"


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    prepared, kept = ctx.out("prepare"), node.settings["attempt"]
    clone, branch = Path(prepared["clone"]), prepared["branch"]
    wanted = next(ctx.outputs[(stage, kept)]["commit"] for stage in ("size", "review") if (stage, kept) in ctx.outputs)
    tip = gitio.rev(clone, branch)
    if gitio.git("rev-parse", f"{tip}^{{tree}}", cwd=clone) != gitio.git("rev-parse", f"{wanted}^{{tree}}", cwd=clone):
        if not gitio.is_ancestor(clone, wanted, tip):
            raise Fault("misconfigured", "the attempt that passed is not on the ticket's branch")
        identity = (ctx.lane.commit.name, ctx.lane.commit.email)
        gitio.set_branch(clone, branch, gitio.with_files_of(clone, tip, wanted, identity, MESSAGE))
    # Pushed even when the commit was made before an interruption: a resumed run finds the files already back.
    ctx.services.forge.push(clone, ctx.lane.repo.name, branch)
    return "restored", {"attempt": kept, "commit": gitio.rev(clone, branch),
                        "scorecard": ctx.outputs[("validate", kept)]["scorecard"]}
