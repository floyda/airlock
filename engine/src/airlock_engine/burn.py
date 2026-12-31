"""How fast all lanes together are spending (airlock-lab design note 2026-12-31-airlock-keep-work-over-budget-design.md,
4c). The meter works it out, as the one place that sees every lane, and says to one engine, once each time the rate goes
over the owner's figure, that the owner is to be told. It stops, pauses and delays nothing."""
from __future__ import annotations

from . import progress
from .context import Context
from .summary import summarise

EVENT = "burn_rate"
MOST_RUNS = 8   # the most runs that are named, the fastest first


def look(ctx: Context, meter) -> None:
    """Ask the meter, at one of the watchdog's looks, and tell the owner when it says to. Only a lane whose receiver is
    told of this asks: the meter says it once, and it would be lost on another. Never raises: a meter that does not
    answer is the heartbeat's concern, and one of an older airlock has nothing to say."""
    if ctx.notifier is None or not ctx.notifier.tells(EVENT):
        return
    try:
        said = meter.burning()
        if said.get("tell") is not True:
            return
        runs = [{"run": key.rpartition(":")[2], "usd_per_hour": round(float(usd), 2), **_getting_on(ctx, key)}
                for key, usd in list(said["runs"].items())[:MOST_RUNS]]
        ctx.event(EVENT, {"usd_per_hour": round(float(said["usd_per_hour"]), 2),
                          "limit_usd_per_hour": float(said["limit"]), "runs": runs})
    except Exception:
        pass


def _getting_on(ctx: Context, key: str) -> dict:
    """A ticket's attempt, and whether the last one that ended brought it further. Nothing for a run of another folder's
    ledger, or one that makes no attempts."""
    events = ctx.ledger.events(key.rpartition(":")[2])
    if not any(event.body.get("meter_key") == key.rpartition(":")[0] for event in events if event.kind == "run_started"):
        return {}
    made = progress.judged(events)
    return {"attempt": summarise(events).iterations or None, "further": made[-1].progress if made else None}
