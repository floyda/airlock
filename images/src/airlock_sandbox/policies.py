"""The worker and build policies as text: package hosts open for downloads, and the spend meter when a lane asks."""
from __future__ import annotations

import json
from collections.abc import Sequence

from . import paths

METER = "airlock-meter"   # the name the meter is registered under at the gateway
PACKAGES = "airlock-packages"


def package_rule(hosts: Sequence[str]) -> str:
    """The rule that opens the package hosts, for downloads only, or nothing when there are none.

    Measured on the real gateway (7 December 2026): a rule with no `binaries` is open to no program, so it names
    every path; `access: read-only` lets an upload through, so the rule is a `rest` one that allows GET and HEAD
    and is enforced. A host name is JSON text, which is YAML, so nothing in it needs escaping twice."""
    if not hosts:
        return ""
    text = f"network_policies:\n  {PACKAGES}:\n    name: {PACKAGES}\n    endpoints:\n"
    for host in hosts:
        text += (f"      - host: {json.dumps(host)}\n"
                 "        port: 443\n"
                 "        protocol: rest\n"
                 "        enforcement: enforce\n"
                 "        rules:\n"
                 '          - allow: {method: GET, path: "/**"}\n'
                 '          - allow: {method: HEAD, path: "/**"}\n')
    return text + '    binaries:\n      - path: "/**"\n'


def worker(*, meter: dict | None = None, hosts: Sequence[str] = ("api.anthropic.com",),
           packages: Sequence[str] = (), extra: str = "") -> str:
    """The worker policy. With `packages`, those hosts are open for downloads. With `meter`, every request a
    worker sandbox makes to `hosts` is first put to the meter, and `meter` is the config that request carries: the
    run's key, its hard cap, and whether the lane has web search on. The package hosts are not put to the meter:
    it prices model calls. The policy is fixed when the sandbox is created and cannot be changed from inside it.

    `extra` is appended as it is. Nothing in airlock passes it; a test uses it to route a stand-in to a fake API."""
    text = (paths.POLICIES / "worker.yaml").read_text() + package_rule(packages)
    if meter is not None:
        # JSON is YAML: the config and the host list are written as JSON, so nothing in them needs escaping twice.
        text += ("network_middlewares:\n"
                 f"  {METER}:\n"
                 f"    middleware: {METER}\n"
                 f"    config: {json.dumps(meter)}\n"
                 "    endpoints:\n"
                 f"      include: {json.dumps(list(hosts))}\n")
    return text + extra


def build(packages: Sequence[str] = ()) -> str:
    """The build sandbox's policy: the validator's, with the package hosts open for downloads. It holds no
    credential and no hidden tests. The test sandbox never gets this: it stays on validator.yaml, with no network."""
    return (paths.POLICIES / "validator.yaml").read_text() + package_rule(packages)
