"""`airlock judge`'s last stage: the scorecard reduced to the criteria the lane has delivered (and a judged run's own
gate), each met or not met with how many of its checks fail. A criterion no ticket has delivered is not judged."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import crossing
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    gate = list(ctx.judging["gate"])
    try:
        card = json.loads(Path(ctx.out("try_build")["scorecard"]).read_text())
        criteria = card["criteria"]
        if not isinstance(criteria, dict):
            raise TypeError("criteria is not a mapping")
        scenarios = [(each["criteria"], each.get("result") == "pass") for each in card["scenarios"]]
        if not all(isinstance(named, list) for named, _ in scenarios):
            raise TypeError("a scenario's criteria is not a list")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Fault("holdouts_faulty", f"the scorecard could not be read: {type(exc).__name__}") from None
    untestable = [each for each in gate if criteria.get(each) not in ("met", "not_met")]
    try:
        items = crossing.verdicts(gate, criteria).items
    except ValueError:
        raise Fault("misconfigured", "a delivered criterion's id is not a plain name") from None
    listed = []
    for ident, word in items:
        under = [passed for named, passed in scenarios if ident in named]
        listed.append({"id": ident, "verdict": word, "failing": under.count(False), "checks": len(under)})
    held = card.get("holdouts_hash")
    shaped = isinstance(held, str) and re.fullmatch(r"sha256:[0-9a-f]+", held) is not None
    signal = ("untestable" if untestable else
              "met" if all(each["verdict"] == "met" for each in listed) else "not_met")
    return signal, {"verdicts": listed, "untestable": untestable, "holdouts_hash": held if shaped else None,
                    "commit": ctx.out("take")["commit"], "base_commit": ctx.out("take")["base_commit"],
                    "run": ctx.judging.get("run")}
