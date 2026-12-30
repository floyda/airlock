"""Whether an attempt that passed may be sent round again, for the length of a file or for what its reviewer found."""
from __future__ import annotations

from .context import Context
from .graph import StageNode


def why_not(ctx: Context, node: StageNode, *, now: float = 0.0, keep: float = 0.0) -> str | None:
    """Why the worker is not sent round, no_attempt or no_money; None when it is to be. `now` is what the stage that
    asks has spent itself, and `keep` what a round needs beside its worker: the reviewer's cap, where there is one."""
    given = node.settings["attempts"]
    attempts = given if isinstance(given, int) else getattr(ctx.lane.budgets, given)
    if ctx.iteration + 1 >= ctx.rounds[-1] + attempts:
        return "no_attempt"
    # A round is worth starting only when what is left would pay for one like the last.
    last = ctx.outputs.get(("implement", ctx.iteration), {}).get("cost_usd") or 0.0
    left = ctx.lane.budgets.ticket_usd - ctx.spent - now
    return "no_money" if left <= 0 or left < last + keep else None
