"""The engine's side of the meter's control port. Plain HTTP on loopback; nothing here needs gRPC."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

LIMIT_S = 5
# Why an agreement lane starts nothing, and what `airlock check` says of it.
OLDER = ("the meter that is running is from an older airlock and cannot tell two readers' spend apart; start this one's "
         "with `airlock meter install`, when no run is going")
# What to do about a run the meter has stopped (reply_not_countable, meter_fault): said to the owner wherever it shows.
STOPPED = ("look at `airlock meter status` and the meter's log, ~/.local/state/airlock/meter.err.log; the stop lasts "
           "until the meter is restarted, with `launchctl kickstart -k gui/$(id -u)/dev.airlock.meter`, "
           "and the run can then be resumed")


class MeterDown(Exception):
    """The meter did not answer, or did not answer with what was asked for."""


def address() -> str:
    return os.environ.get("AIRLOCK_METER_CONTROL", "http://127.0.0.1:50652")


def _call(path: str, send: dict | None = None) -> dict:
    data = None if send is None else json.dumps(send).encode()
    request = urllib.request.Request(address() + path, data=data, method="GET" if send is None else "POST",
                                     headers={"content-type": "application/json"})
    # No proxy from the environment: the meter is on this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=LIMIT_S) as reply:
            said = json.loads(reply.read())
    except (OSError, ValueError) as exc:      # URLError and HTTPError are OSErrors
        raise MeterDown(type(exc).__name__) from None
    if not isinstance(said, dict):
        raise MeterDown("an answer that is not an object")
    return said


def status() -> dict:
    return _call("/status")


def total(run_key: str, sandbox: str | None = None) -> float:
    """What the run has spent, or with `sandbox` what it has spent in that one."""
    asked = {"run_key": run_key, **({"sandbox": sandbox} if sandbox is not None else {})}
    try:
        return float(_call("/total?" + urllib.parse.urlencode(asked))["usd"])
    except (KeyError, TypeError, ValueError):
        raise MeterDown("no total in the answer") from None


def beat(sandbox: str, run_key: str) -> None:
    _call("/beat", {"sandbox": sandbox, "run_key": run_key})


def burning() -> dict:
    """How fast all runs together are spending, and whether the caller is to tell the owner (`tell`): so once each time
    the rate goes over the owner's figure. An older airlock's meter has no answer, which is MeterDown too."""
    return _call("/burning", {})


def set_clock(offset_s: float) -> None:
    _call("/clock", {"offset_s": offset_s})
