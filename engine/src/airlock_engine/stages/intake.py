"""Reads the ticket and checks that every criterion in its gate has hidden tests."""
from __future__ import annotations

import hashlib

from .. import tickets
from ..context import Context
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    try:
        ticket = ctx.ticket()
        known = tickets.criteria(ctx.lane.holdouts)
    except tickets.TicketError as exc:
        return "refused", {"reason": str(exc)}
    if missing := [each for each in ticket.gate if each not in known]:
        return "refused", {"reason": f"no hidden tests for {', '.join(missing)}"}
    return "accepted", {"id": ticket.id, "title": ticket.title, "gate": list(ticket.gate),
                        "body_hash": "sha256:" + hashlib.sha256(ticket.body.encode()).hexdigest()}
