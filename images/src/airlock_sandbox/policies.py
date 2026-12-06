"""The worker policy as text, with the spend meter attached when a lane asks for it."""
from __future__ import annotations

import json
from collections.abc import Sequence

from . import paths

METER = "airlock-meter"   # the name the meter is registered under at the gateway


def worker(*, meter: dict | None = None, hosts: Sequence[str] = ("api.anthropic.com",), extra: str = "") -> str:
    """The worker policy. With `meter`, every request a worker sandbox makes to `hosts` is first put to the
    meter, and `meter` is the config that request carries: the run's key, its hard cap, and whether the lane has
    web search on. The policy is fixed when the sandbox is created and cannot be changed from inside it.

    `extra` is appended as it is. Nothing in airlock passes it; a test uses it to route a stand-in to a fake API."""
    text = (paths.POLICIES / "worker.yaml").read_text()
    if meter is not None:
        # JSON is YAML: the config and the host list are written as JSON, so nothing in them needs escaping twice.
        text += ("network_middlewares:\n"
                 f"  {METER}:\n"
                 f"    middleware: {METER}\n"
                 f"    config: {json.dumps(meter)}\n"
                 "    endpoints:\n"
                 f"      include: {json.dumps(list(hosts))}\n")
    return text + extra
