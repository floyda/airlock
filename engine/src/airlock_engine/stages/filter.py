"""Reduces a scorecard to the gate's criteria and counts of their checks. Its output is all of a scorecard that later
stages see."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import crossing, proof, scenarios
from ..context import Context
from ..faults import Fault
from ..graph import StageNode


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    gate = ctx.out("intake")["gate"]
    # Criteria earlier tickets delivered: judged as the rest of the gate, and marked so the worker knows why they are
    # there. An intake from before carrying has none.
    carried = set(ctx.out("intake").get("carried") or ())
    try:
        # An attempt the branch went back to is not tested again: its files are the same, so its scorecard stands.
        tested = ctx.outputs.get(("restore", ctx.iteration)) or ctx.out("validate")
        card = json.loads(Path(tested["scorecard"]).read_text())
        criteria = card["criteria"]
        if not isinstance(criteria, dict):
            raise TypeError("criteria is not a mapping")
        # A check is one scenario: it counts under each criterion it names, and fails unless its result is pass.
        scenarios = [(each["criteria"], each.get("result") == "pass") for each in card["scenarios"]]
        if not all(isinstance(named, list) for named, _ in scenarios):
            raise TypeError("a scenario's criteria is not a list")
        failing_ids = [each.get("id") for each in card["scenarios"]
                       if each.get("result") != "pass" and any(ident in each["criteria"] for ident in gate)]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # A scorecard that cannot be read is never a verdict. Only the kind of failure is reported, not its text.
        raise Fault("holdouts_faulty", f"the scorecard could not be read: {type(exc).__name__}") from None
    # error and not_tested are faults in the tests, not in the work.
    untestable = [each for each in gate if criteria.get(each) not in ("met", "not_met")]
    # The ids and words come from the gate and from crossing, never from the scorecard's own text.
    under = {ident: [passed for named, passed in scenarios if ident in named] for ident in gate}
    counts = tuple((under[ident].count(False), len(under[ident])) for ident in gate)
    failing_all = sum(1 for named, passed in scenarios if not passed and any(ident in named for ident in gate))
    try:
        items = crossing.verdicts(gate, criteria).items
    except ValueError:
        raise Fault("misconfigured", "a gate criterion's id is not a plain name; a worker cannot be told it") from None
    try:
        crossed = crossing.Verdicts(items, counts, failing_all)
    except ValueError:
        raise Fault("holdouts_faulty", "the scorecard has more checks than can be counted") from None
    listed = [{"id": ident, "verdict": word, "failing": failing, "checks": checks, "carried": ident in carried}
              for (ident, word), (failing, checks) in zip(crossed.items, counts)]
    if untestable:
        signal = "untestable"
    else:
        signal = "passed" if all(each["verdict"] == "met" for each in listed) else "not_passed"
    held = card.get("holdouts_hash")
    shaped = isinstance(held, str) and re.fullmatch(r"sha256:[0-9a-f]+", held) is not None
    if signal == "not_passed" and shaped:
        _carried_suspect(ctx, failing_ids, held)
    return signal, {"verdicts": listed, "failing_all": failing_all, "holdouts_hash": held if shaped else None,
                    "untestable": untestable}


SUSPECT_FILE = "carried-suspect.txt"
SUSPECT_EVENT = "carried_suspect"


def _carried_suspect(ctx: Context, failing: list, held: str) -> None:
    """When every hidden test the attempt failed was written from an answer recheck carried, and so never read again
    on the spec as it is now, the test is as likely wrong as the work: the run stops for the owner to agree those
    chunks whole, and the worker is not sent round. Read on the host, from the hidden tests the scorecard was made
    from. The scenario ids go to the run's folder; the ledger holds the chunks and counts only."""
    if not failing or not all(isinstance(each, str) for each in failing):
        return
    holdouts = ctx.lane.holdouts
    try:
        if proof.holdouts_hash(holdouts) != held:
            return   # the hidden tests changed since this scorecard: what they mark now says nothing of it
    except (OSError, ValueError):
        return
    carried = scenarios.carried_scenarios(holdouts)
    if not all(each in carried for each in failing):
        return   # at least one failing test was read by the readers on this spec: the worker goes round as now
    chunks: dict[str, int] = {}
    for each in failing:
        chunks[carried[each]] = chunks.get(carried[each], 0) + 1
    (ctx.folder / SUSPECT_FILE).write_text("".join(f"{carried[each]}  {each}\n" for each in sorted(failing)),
                                           encoding="utf-8")
    ctx.event(SUSPECT_EVENT, {"failing": len(failing), "chunks": dict(sorted(chunks.items()))})
    named = ", ".join(f"{chunk} ({count} test{'s' if count != 1 else ''})" for chunk, count in sorted(chunks.items()))
    raise Fault("carried_suspect", f"every failing hidden test was carried by recheck, not read again; agree these "
                f"chunks whole: {named}; see {SUSPECT_FILE} in the run's folder")


MAX_ALSO_MET = 200   # the most criteria outside the gate that are named


def also_met(scorecard: str | None, gate: object) -> list[str]:
    """For the owner alone, after a run has passed: the criteria outside the gate that the work also meets, read from
    the whole scorecard. A criterion counts when it has at least one scenario and every one of them passed. This is
    never a stage's output, so it never reaches a worker; a scorecard that cannot be read gives an empty list."""
    try:
        card = json.loads(Path(scorecard).read_text()) if isinstance(scorecard, str) else None
        scenarios = card["scenarios"] if isinstance(card, dict) else []
        named: dict[str, bool] = {}
        for each in scenarios:
            passed = each.get("result") == "pass"
            for ident in each["criteria"]:
                if isinstance(ident, str):
                    named[ident] = named.get(ident, True) and passed
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    inside = set(gate) if isinstance(gate, list) else set()
    found = sorted(ident for ident, passed in named.items()
                   if passed and ident not in inside and crossing.NAME.fullmatch(ident))
    return found[:MAX_ALSO_MET]
