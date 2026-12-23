"""A dropped connection: telling it from a setting problem, and waiting on the host for it to come back.

The engine never asks the model while it waits. It only opens a plain connection to the model's host, as the
credential's provider names it, and closes it again: nothing is sent and nothing is spent. A stage dropped by the
connection is run again, from its start, once the host answers (runner.py); a stage that tries its worker once more
itself (the checker, the explainer, a saboteur) asks `again`."""
from __future__ import annotations

import json
import socket
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import Context

PROBE_S = 30          # seconds between two looks at the model's host while the run waits
PROBE_TIMEOUT_S = 10  # seconds one look may take
PORT = 443
FALLBACK_HOST = "api.anthropic.com"   # when the provider's profile cannot be read
WAIT_MINUTES = 15     # how long a run waits for the network before it stops: the lane's network.wait_minutes
RERUNS = 2            # stages run again after a drop, in one run: the lane's network.reruns

LOST = "the connection was lost"
DROP = "drop"   # what Tally counts a dropped connection under


def reachable(host: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Whether a plain connection can be made to the host now: its name looked up, and port 443 answering."""
    try:
        with socket.create_connection((host, PORT), timeout=timeout):
            return True
    except OSError:
        return False


def model_host(lane: object) -> str:
    """The host the gateway sends the lane's model calls to, as the credential's provider names it."""
    credential = getattr(lane, "credential", None)
    try:
        from airlock_sandbox import paths
        _, profile, _ = paths.CREDENTIALS[credential.kind if credential is not None else "subscription"]
        hosts = [each["host"] for each in json.loads(profile.read_text())["endpoints"]]
        return hosts[0] if hosts and isinstance(hosts[0], str) else FALLBACK_HOST
    except (OSError, ValueError, KeyError, TypeError, IndexError, ImportError):
        return FALLBACK_HOST


def lost(ctx: Context, reader) -> bool:
    """For a stage that reads its own worker's end (the checker, the explainer, a saboteur): whether the connection
    dropped. A worker with no call answered while the model's host answers this machine has a setting problem, not a
    drop."""
    return reader.dropped() and (not reader.unanswered() or not up(ctx))


def setting(lane: object) -> tuple[int, int]:
    """The lane's (wait_minutes, reruns); the defaults for a lane that does not say."""
    said = getattr(lane, "network", None)
    if said is None:
        return WAIT_MINUTES, RERUNS
    return said.wait_minutes, said.reruns


def up(ctx: Context) -> bool:
    """Whether the model's host can be reached from this machine now. Never raises."""
    try:
        return bool(ctx.services.reach(model_host(ctx.lane)))
    except Exception:
        return True   # a look that went wrong is not taken for a network that is down


def wait(ctx: Context, stage: str, iteration: int) -> bool:
    """Wait for the model's host to answer, looking every PROBE_S seconds for at most the lane's wait_minutes.
    Records network_waiting, and network_back when it answers. False when it did not answer in time."""
    minutes, _ = setting(ctx.lane)
    clock, sleep = ctx.services.clock, ctx.services.sleep
    began = clock()
    ctx.event("network_waiting", {"stage": stage, "iteration": iteration, "wait_minutes": minutes})
    while True:
        if up(ctx):
            ctx.event("network_back", {"stage": stage, "iteration": iteration,
                                       "waited_s": round(clock() - began, 1)})
            return True
        ctx.check()
        if clock() - began >= minutes * 60:
            return False
        sleep(PROBE_S)


def left(ctx: Context) -> bool:
    """Whether the run may still run a stage again after a drop. One drop that ended two stages side by side is one."""
    return ctx.network_reruns < setting(ctx.lane)[1] or ctx.tally.counted(DROP, ctx)


def count(ctx: Context) -> None:
    """Count a stage run again after a drop, once for all the stages the same drop ended."""
    if ctx.tally.first(DROP, ctx):
        ctx.network_reruns += 1


def again(ctx: Context, stage: str, *, stop: bool = True) -> bool:
    """For a stage that tries its worker once more itself after a drop: whether to. Waits for the network, and counts
    the rerun when it comes back. False when no rerun is left, or the network did not come back in time; then, with
    `stop`, ctx.network_gone is set, so the runner stops the run once the stage has ended. The explainer does not
    stop the run: its readers' disagreement was real, and the run is handed back with no explanation."""
    if not left(ctx):
        gone = f"{LOST}, and the run has run {setting(ctx.lane)[1]} stages again already"
    elif not wait(ctx, stage, ctx.iteration):
        gone = f"{LOST}, and it did not come back within {setting(ctx.lane)[0]} minutes"
    else:
        count(ctx)
        ctx.began = ctx.services.clock()
        return True
    if stop:
        ctx.network_gone = gone
    return False
