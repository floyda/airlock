"""Reads the ticket, works out the gate the run is judged on (its own criteria and those earlier tickets delivered),
and checks that every criterion in that gate has hidden tests, and that on a plain-body lane its title and body hold
no word the lane refuses."""
from __future__ import annotations

import hashlib

from .. import carry, tickets, words
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def _proved(ctx: Context) -> None:
    """For the owner's report: what the latest passed stubs record for the hidden tests as they are now proved. Kept
    as an event of its own, never in the stage's output."""
    from .. import proof
    try:
        record = proof.latest(ctx.ledger, proof.holdouts_hash(ctx.lane.holdouts))
    except OSError:
        return
    if record is not None:
        ctx.event("stubs_record", {"holdouts_hash": record["holdouts_hash"], "proved": record.get("proved") or [],
                                   "from_run": record["run"]})


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    try:
        ticket = ctx.ticket()
    except tickets.TicketError as exc:
        return "refused", {"reason": str(exc)}
    try:
        stand = tickets.standing(ctx.lane.holdouts)
    except tickets.TicketError:
        # The error text quotes the manifest; it must not reach the ledger.
        raise Fault("holdouts_faulty", "the hidden tests' manifest cannot be read") from None
    known = set(stand.criteria)
    if missing := [each for each in ticket.gate if each not in known]:
        return "refused", {"reason": f"no hidden tests for {', '.join(missing)}"}
    if retired := [each for each in ticket.gate if each in stand.retired]:
        return "refused", {"reason": f"the gate names {', '.join(retired)}, which the hidden tests list as retired; "
                                     "take it out of the ticket's gate"}
    if by_person := [each for each in ticket.gate if each in stand.by_person]:
        return "refused", {"reason": f"the gate names {', '.join(by_person)}, which a person judges (by_person); "
                                     "the hidden tests cannot judge it, so take it out of the ticket's gate"}
    # What earlier tickets delivered, from the ledger: each passed run's gate. A retired criterion and one a person
    # judges are never carried; one the ticket leaves out is not judged in this run, and is carried again later.
    delivered = carry.delivered(ctx.ledger, ctx.product, ticket.id) if ctx.product else {}
    own = set(ticket.gate)
    carried = [each for each in delivered
               if each not in own and each not in stand.retired and each not in stand.by_person]
    if gone := [each for each in carried if each not in known]:
        return "refused", {"reason": f"{', '.join(gone)} {'was' if len(gone) == 1 else 'were'} delivered by an "
                                     "earlier ticket and no longer in the hidden tests' manifest; list "
                                     f"{'it' if len(gone) == 1 else 'them'} under retired"}
    left_out = [each for each in carried if each in ticket.leave_out]
    carried = [each for each in carried if each not in ticket.leave_out]
    gate = [each for each in stand.criteria if each in own or each in carried]
    named, generated = tickets.written_criteria(ctx.lane.holdouts)
    if not generated and (untested := [each for each in gate if each not in named]):
        earlier = [each for each in untested if each in carried]
        said = (f"{', '.join(earlier)} {'was' if len(earlier) == 1 else 'were'} delivered by an earlier ticket and "
                f"now {'has' if len(earlier) == 1 else 'have'} no hidden tests" if earlier and earlier == untested
                else f"no hidden tests for {', '.join(untested)}")
        return "refused", {"reason": said + "; write some, or list them under by_person or retired"}
    sources = sorted({ticket_id for each in carried for ticket_id in delivered[each]})
    # A plain pull request body starts with the ticket's title and body as written, and airlock never changes the
    # owner's words: a ticket that would carry a word the lane refuses is refused before any worker starts.
    if (word := words.for_ticket(ctx.lane, known).first(ticket.title + "\n" + ticket.body)) is not None:
        return "refused", {"reason": f"the ticket's title or body holds \"{word}\", which this lane's plain pull "
                                     "request body may not; reword the ticket, for example by naming what to build "
                                     "rather than the criteria"}
    _proved(ctx)
    return "accepted", {"id": ticket.id, "title": ticket.title, "gate": gate, "own": list(ticket.gate),
                        "carried": carried, "carried_from": sources, "left_out": left_out,
                        "because": ticket.because if left_out else None,
                        "body_hash": "sha256:" + hashlib.sha256(ticket.body.encode()).hexdigest()}
