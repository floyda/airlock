"""A joint lane's last stage: the scorecard reduced to each criterion the hidden tests cover, met or not met."""
from __future__ import annotations

import json
from pathlib import Path

from .. import crossing, tickets
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    try:
        # A retired criterion and one a person judges have no hidden tests, so they are never judged here.
        gate = sorted(tickets.standing(ctx.lane.holdouts).judged())
    except tickets.TicketError:
        raise Fault("holdouts_faulty", "the hidden tests' manifest cannot be read") from None
    try:
        criteria = json.loads(Path(ctx.out("assemble")["scorecard"]).read_text())["criteria"]
        if not isinstance(criteria, dict):
            raise TypeError("criteria is not a mapping")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Fault("holdouts_faulty", f"the scorecard could not be read: {type(exc).__name__}") from None
    untestable = [each for each in gate if criteria.get(each) not in ("met", "not_met")]
    listed = [{"id": ident, "verdict": word} for ident, word in crossing.verdicts(gate, criteria).items]
    signal = ("untestable" if untestable else
              "passed" if all(each["verdict"] == "met" for each in listed) else "not_passed")
    return signal, {"verdicts": listed, "untestable": untestable}
