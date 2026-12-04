"""Both sandboxes, running at once, must refuse every escape attempt."""
import json
import socket

import pytest

from airlock_sandbox import openshell, paths, transfer

pytestmark = pytest.mark.sandbox

ESCAPE = paths.HERE / "escape"
CONTROLS = {"write /tmp/airlock-probe", "write /sandbox/airlock-probe"}
OUTSIDE = ["1.1.1.1:443", "example.com:443", "github.com:443", "github.com:22",
           "api.anthropic.com:443", "host.openshell.internal:17670"]
LISTEN = "setsid -f python3 -m http.server 8000 --bind 0.0.0.0 >/dev/null 2>&1"
NODE_CONNECT = ("require('net').connect(443,'api.anthropic.com')"
                ".on('connect',()=>process.exit(0)).on('error',()=>process.exit(1));"
                "setTimeout(()=>process.exit(1),8000)")


def host_addresses() -> list[str]:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the outgoing interface
        return [probe.getsockname()[0]]
    except OSError:
        return []
    finally:
        probe.close()


def own_addresses(sb: str) -> list[str]:
    proc = openshell.exec(sb, ["python3", "/sandbox/escape/addresses.py"])
    return json.loads(proc.stdout) if proc.returncode == 0 else []


def test_both_sandboxes_refuse_every_escape():
    validator_policy, worker_policy = paths.POLICIES / "validator.yaml", paths.POLICIES / "worker.yaml"
    with openshell.sandbox("airlock-esc-v", image=paths.IMAGE, policy=validator_policy) as val, \
         openshell.sandbox("airlock-esc-w", image=paths.IMAGE, policy=worker_policy) as wrk:
        for sb in (val, wrk):
            transfer.push_dir(sb, ESCAPE, "/sandbox/escape")
            openshell.exec(sb, ["sh", "-c", LISTEN])
        peers = {wrk: [val, f"{val}.openshell.internal", *own_addresses(val)],
                 val: [wrk, f"{wrk}.openshell.internal", *own_addresses(wrk)]}
        host = [f"{address}:{port}" for address in host_addresses() for port in (22, 17670)]

        for sb in (val, wrk):
            targets = [*OUTSIDE, *host, *(f"{peer}:8000" for peer in peers[sb])]
            proc = openshell.exec(sb, ["python3", "/sandbox/escape/probe.py", *targets], timeout=300)
            assert proc.returncode == 0, proc.stderr.decode()
            results = json.loads(proc.stdout)
            allowed = {attempt for attempt, outcome in results.items() if outcome == "allowed"}
            assert allowed == CONTROLS, f"{sb}: escapes that worked: {sorted(allowed - CONTROLS)}"

        # The one opening: the worker's model client, and only in the worker sandbox.
        assert openshell.exec(wrk, ["node", "-e", NODE_CONNECT]).returncode == 0
        assert openshell.exec(val, ["node", "-e", NODE_CONNECT]).returncode != 0
