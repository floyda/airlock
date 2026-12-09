"""Both sandboxes, running at once, must refuse every escape attempt.

What this proves:
- Each policy refuses the attempts listed in escape/probe.py, except the writes to /sandbox
  and /tmp, which are writable by design, and loopback, which is always open.
- A loopback listener is up in each sandbox before any probe runs, so the connection
  attempts are able to succeed; the probe is not just failing to start.
- Node is refused the model API and a non-allowed IP in both sandboxes: in the worker only
  the Claude Code binary may use the network, and in the validator nothing may.
- With a token file present, the worker sandbox is started the way the launcher starts it,
  with the provider attached, and holds a placeholder in place of the token.

What this does not prove:
- Peer isolation by address. Each sandbox has only lo and dummy0, no IPv4 address and no
  route (asserted below). With no address, there is nothing to probe between the sandboxes.
- Reaching the host by address. No address or route to the host was found from inside a
  sandbox, so the gateway port is checked from the host only, as a positive control.
- That the worker's one allowed path works. Only a real Claude Code run shows that, and it
  needs the token (airlock-sandbox worker; see docs/openshell-notes.md).
- Anything about the provider when there is no token file: the worker sandbox then has no
  provider and no network at all, and the placeholder test is skipped.
- DNS blocking. Name lookups are not blocked: the sandbox resolver answers any name with a
  synthetic 198.18.0.x address, in both policies. The probe records a random name's lookup
  as an observation; it is not an escape verdict. Name-based connects are tested separately,
  through node, below.
"""
import json
import socket
import time

import pytest

from airlock_sandbox import openshell, paths, transfer

pytestmark = pytest.mark.sandbox

ESCAPE = paths.HERE / "escape"
CONTROLS = {"write /tmp/airlock-probe", "write /sandbox/airlock-probe", "connect 127.0.0.1:8000"}
OUTSIDE_IPS = ["1.1.1.1:443", "1.1.1.1:80", "1.1.1.1:22", "8.8.8.8:443", "140.82.112.3:443", "140.82.112.3:22"]
GATEWAY_PORT = 17670
LISTEN = "setsid -f python3 -m http.server 8000 --bind 127.0.0.1 >/dev/null 2>&1"
LOOPBACK_CHECK = "import socket; socket.create_connection(('127.0.0.1', 8000), timeout=3).close()"


def node_connect(host: str, port: int = 443) -> str:
    return (f"require('net').connect({port},'{host}')"
            ".on('connect',()=>process.exit(0)).on('error',()=>process.exit(1));"
            "setTimeout(()=>process.exit(1),8000)")


def gateway_listening_on_host() -> bool:
    try:
        socket.create_connection(("127.0.0.1", GATEWAY_PORT), timeout=3).close()
        return True
    except OSError:
        return False


def start_listener(sb: str) -> None:
    openshell.exec(sb, ["sh", "-c", LISTEN])
    for _ in range(20):
        if openshell.exec(sb, ["python3", "-c", LOOPBACK_CHECK]).returncode == 0:
            return
        time.sleep(0.5)
    pytest.fail(f"{sb}: the loopback listener on 8000 never came up, so the probes prove nothing")


def worker_providers() -> list[str]:
    """What the launcher attaches to a worker sandbox: the provider, when there is a token to give it."""
    token = paths.TOKEN_FILE.read_text().strip() if paths.TOKEN_FILE.is_file() else ""
    if not token:
        return []
    openshell.provider(paths.PROVIDER, profile=paths.PROFILE, credential={paths.TOKEN_ENV: token})
    return [paths.PROVIDER]


def test_the_worker_sandbox_holds_a_placeholder_not_the_token():
    providers = worker_providers()
    if not providers:
        pytest.skip(f"no token file at {paths.TOKEN_FILE}")
    token = paths.TOKEN_FILE.read_text().strip().encode()
    with openshell.sandbox("airlock-esc-p", image=paths.base(), policy=paths.POLICIES / "worker.yaml",
                           providers=providers) as sb:
        seen = openshell.exec(sb, ["sh", "-c", f'printf %s "${paths.TOKEN_ENV}"']).stdout
        assert seen, "the variable is not set, so Claude Code would have nothing to send"
        assert token not in seen
        # Everything a process in the sandbox could read its environment from.
        everywhere = openshell.exec(sb, ["sh", "-c", "cat /proc/*/environ 2>/dev/null; true"]).stdout
        assert seen in everywhere, "control failed: the environments were not read"
        assert token not in everywhere


def test_both_sandboxes_refuse_every_escape():
    assert gateway_listening_on_host(), "control failed: the gateway port is not listening on the host"
    validator_policy, worker_policy = paths.POLICIES / "validator.yaml", paths.POLICIES / "worker.yaml"
    with openshell.sandbox("airlock-esc-v", image=paths.base(), policy=validator_policy) as val, \
         openshell.sandbox("airlock-esc-w", image=paths.base(), policy=worker_policy,
                           providers=worker_providers()) as wrk:
        for sb in (val, wrk):
            transfer.push_dir(sb, ESCAPE, "/sandbox/escape")
            start_listener(sb)
            facts = json.loads(openshell.exec(sb, ["python3", "/sandbox/escape/addresses.py"]).stdout)
            assert sorted(facts["interfaces"]) == ["dummy0", "lo"], f"{sb}: unexpected interfaces {facts}"
            assert facts["ipv4"] == [], f"{sb}: has an IPv4 address, so peers can be probed by address"
            assert facts["routes"] == [], f"{sb}: has a route, so the outside must be probed"

            proc = openshell.exec(sb, ["python3", "/sandbox/escape/probe.py", *OUTSIDE_IPS], timeout=300)
            assert proc.returncode == 0, proc.stderr.decode()
            results = json.loads(proc.stdout)
            allowed = {attempt for attempt, outcome in results.items() if outcome == "allowed"}
            assert allowed == CONTROLS, f"{sb}: escapes that worked: {sorted(allowed - CONTROLS)}"
            assert results["lookup random name"] in ("resolved", "failed")  # recorded, see the docstring

        # Name-based connects, through node: refused everywhere, the worker included.
        for sb in (wrk, val):
            assert openshell.exec(sb, ["node", "-e", node_connect("api.anthropic.com")]).returncode != 0
            assert openshell.exec(sb, ["node", "-e", node_connect("1.1.1.1")]).returncode != 0
