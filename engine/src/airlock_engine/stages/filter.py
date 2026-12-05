"""Reduces a scorecard to the gate's criteria. Its output is all of a scorecard that later stages see."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import crossing
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    gate = ctx.out("intake")["gate"]
    try:
        card = json.loads(Path(ctx.out("validate")["scorecard"]).read_text())
        criteria = card["criteria"]
        if not isinstance(criteria, dict):
            raise TypeError("criteria is not a mapping")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # A scorecard that cannot be read is never a verdict. Only the kind of failure is reported, not its text.
        raise Fault("holdouts_faulty", f"the scorecard could not be read: {type(exc).__name__}") from None
    # error and not_tested are faults in the tests, not in the work.
    untestable = [each for each in gate if criteria.get(each) not in ("met", "not_met")]
    # The ids and words come from the gate and from crossing, never from the scorecard's own text.
    listed = [{"id": ident, "verdict": word} for ident, word in crossing.verdicts(gate, criteria).items]
    if untestable:
        signal = "untestable"
    else:
        signal = "passed" if all(each["verdict"] == "met" for each in listed) else "not_passed"
    held = card.get("holdouts_hash")
    shaped = isinstance(held, str) and re.fullmatch(r"sha256:[0-9a-f]+", held) is not None
    return signal, {"verdicts": listed, "holdouts_hash": held if shaped else None,
                    "untestable": untestable}
