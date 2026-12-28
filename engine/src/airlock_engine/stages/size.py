"""On a lane with `quality.size`, for an attempt that met its gate and, under pipelines: gate, passed the project's CI:
the length of each file the ticket changed, read from git. A file over the limit that the ticket made longer sends the
worker round once more, once for each ticket. It never fails one: with that round used, or no attempt or too little
money left for it, the attempt goes on to delivery and the pull request says so (airlock-lab design note
2026-12-26-airlock-code-quality-design.md)."""
from __future__ import annotations

from pathlib import Path

from .. import filesize, gitio
from ..context import Context
from ..graph import StageNode


def _why_not(ctx: Context, node: StageNode) -> str | None:
    """Why the worker is not sent round, as a key of filesize.WHY; None when it is to be."""
    if "over" in (signal for (stage, _), signal in ctx.signals.items() if stage == "size"):
        return "tidied"
    given = node.settings["attempts"]
    attempts = given if isinstance(given, int) else getattr(ctx.lane.budgets, given)
    if ctx.iteration + 1 >= ctx.rounds[-1] + attempts:
        return "no_attempt"
    # A round is worth starting only when what is left would pay for one like the last.
    last = ctx.outputs.get(("implement", ctx.iteration), {}).get("cost_usd") or 0.0
    left = ctx.lane.budgets.ticket_usd - ctx.spent
    return "no_money" if left <= 0 or left < last else None


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    limit, prepared = ctx.lane.quality.size, ctx.out("prepare")
    clone = Path(prepared["clone"])
    tip = gitio.rev(clone, prepared["branch"])
    found = filesize.too_long(clone, prepared["base_commit"], tip, limit)
    output = {"commit": tip, "limit": limit.file_lines, "files": found}
    if not found:
        return "passed", output
    why = _why_not(ctx, node)
    return ("over", output) if why is None else ("passed", {**output, "why": why})
