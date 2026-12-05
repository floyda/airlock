"""Pushes the ticket's branch and opens the pull request, or finds the one already open. It never merges."""
from __future__ import annotations

from pathlib import Path

from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..summary import Summary, clock, summarise
from ..tickets import Ticket

MAX_SUMMARY_BYTES = 16_000


def body(ticket: Ticket, run_id: str, verdicts: list[dict], summary: Summary, said: str) -> str:
    rows = "".join(f"| {each['id']} | {each['verdict']} |\n" for each in verdicts)
    parts = [ticket.body.rstrip(), "## Verdict", f"| Criterion | Result |\n|---|---|\n{rows}".rstrip(),
             f"Iterations: {summary.iterations}. Time: {clock(summary.duration_s)}. Cost: ${summary.cost_usd:.2f}."]
    if said.strip():
        parts += ["## Worker's summary", said.strip()]
    parts.append(f"Opened by airlock, run {run_id}. Review before merging.")
    return "\n\n".join(parts) + "\n"


def _read(path: Path) -> str:
    """The start of the worker's summary, as text, whatever bytes it holds."""
    try:
        with open(path, "rb") as file:
            return file.read(MAX_SUMMARY_BYTES).decode(errors="replace")
    except OSError:
        return ""


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    ticket, prepared = ctx.ticket(), ctx.out("prepare")
    repo, branch = ctx.lane.repo, prepared["branch"]
    if branch == repo.base:
        raise Fault("misconfigured", "the ticket's branch is the base branch")
    last = max(iteration for stage, iteration in ctx.outputs if stage == "filter")
    kept = ctx.outputs.get(("implement", last), {}).get("summary")
    said = _read(Path(kept)) if kept else ""
    text = body(ticket, ctx.run_id, ctx.outputs[("filter", last)]["verdicts"],
                summarise(ctx.ledger.events(ctx.run_id)), said)
    ctx.services.forge.push(Path(prepared["clone"]), repo.name, branch)
    made = ctx.services.forge.pull_request(repo.name, branch, repo.base, f"{ticket.id}: {ticket.title}", text)
    return "delivered", made
