"""Reads the ticket and checks that every criterion in its gate has hidden tests, and that on a plain-body lane its
title and body hold no word the lane refuses."""
from __future__ import annotations

import hashlib

from .. import tickets, words
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    try:
        ticket = ctx.ticket()
    except tickets.TicketError as exc:
        return "refused", {"reason": str(exc)}
    try:
        known = tickets.criteria(ctx.lane.holdouts)
    except tickets.TicketError:
        # The error text quotes the manifest; it must not reach the ledger.
        raise Fault("holdouts_faulty", "the hidden tests' manifest cannot be read") from None
    if missing := [each for each in ticket.gate if each not in known]:
        return "refused", {"reason": f"no hidden tests for {', '.join(missing)}"}
    # A plain pull request body starts with the ticket's title and body as written, and airlock never changes the
    # owner's words: a ticket that would carry a word the lane refuses is refused before any worker starts.
    if (word := words.for_ticket(ctx.lane, known).first(ticket.title + "\n" + ticket.body)) is not None:
        return "refused", {"reason": f"the ticket's title or body holds \"{word}\", which this lane's plain pull "
                                     "request body may not; reword the ticket, for example by naming what to build "
                                     "rather than the criteria"}
    return "accepted", {"id": ticket.id, "title": ticket.title, "gate": list(ticket.gate),
                        "body_hash": "sha256:" + hashlib.sha256(ticket.body.encode()).hexdigest()}
