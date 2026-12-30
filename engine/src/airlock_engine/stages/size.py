"""On a lane with `quality.size`, for an attempt that met its gate and, under pipelines: gate, passed the project's CI:
the length of each file the ticket changed, read from git. A file over the limit that the ticket made longer sends the
worker round, until it is within the limit. It never fails a ticket: with no attempt or too little money left, the
attempt goes on to delivery and the pull request says so (airlock-lab design notes
2026-12-26-airlock-code-quality-design.md and 2026-12-30-airlock-review-sends-faults-back-design.md)."""
from __future__ import annotations

from pathlib import Path

from .. import filesize, gitio, rounds
from ..context import Context
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    limit, prepared = ctx.lane.quality.size, ctx.out("prepare")
    clone = Path(prepared["clone"])
    tip = gitio.rev(clone, prepared["branch"])
    found = filesize.too_long(clone, prepared["base_commit"], tip, limit)
    output = {"commit": tip, "limit": limit.file_lines, "files": found}
    if not found:
        return "passed", output
    why = rounds.why_not(ctx, node)
    return ("over", output) if why is None else ("passed", {**output, "why": why})
