"""Setting the meter up on a Mac, once: a login service that runs it, and its registration at the gateway.

The gateway will not start while a registered middleware is unreachable. So install starts the meter and
sees it answer before it touches the gateway's config, and uninstall takes the registration out, and sees
the gateway back, before it stops the meter. Every change is undone if the step after it fails."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import client
from .store import Store, state_dir

GATEWAY_RETRIES = True   # Task 1: launchd starts the gateway again by itself until the meter answers
UID = os.getuid()
LABEL = "dev.airlock.meter"
BEGIN, END = "# airlock-meter begin", "# airlock-meter end"
BLOCK = f"""{BEGIN}
[[openshell.supervisor.middleware]]
name = "airlock-meter"
grpc_endpoint = "http://127.0.0.1:50651"
max_payload_bytes = 4194304
timeout = "2s"
allow_insecure_transport = true
{END}
"""


class InstallError(Exception):
    """Set-up could not be finished. Whatever it had changed has been put back."""


def _run(argv: list[str]) -> int:
    return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL).returncode


def _meter_up() -> bool:
    try:
        client.status()
        return True
    except client.MeterDown:
        return False


def _gateway_up() -> bool:
    return _run(["openshell", "status"]) == 0


@dataclass
class Machine:
    """What set-up touches. The defaults are a Mac with OpenShell from Homebrew."""
    gateway_config: Path = Path("/opt/homebrew/var/openshell/gateway.toml")
    agents: Path = Path.home() / "Library" / "LaunchAgents"
    program: list[str] = field(default_factory=lambda: [sys.executable, "-m", "airlock_engine.cli", "meter", "serve"])
    run: Callable[[list[str]], int] = _run
    meter_up: Callable[[], bool] = _meter_up
    gateway_up: Callable[[], bool] = _gateway_up
    wait_s: float = 60.0

    @property
    def job(self) -> Path:
        return self.agents / f"{LABEL}.plist"

    @property
    def backup(self) -> Path:
        return self.gateway_config.with_name(self.gateway_config.name + ".before-airlock-meter")

    def uninstall_backup(self) -> Path:
        """Where uninstall keeps the config as it found it: beside it, named by the time it was taken."""
        return self.gateway_config.with_name(f"{self.gateway_config.name}.before-uninstall-{time.strftime('%Y%m%dT%H%M%S')}")


def _job(machine: Machine) -> bytes:
    logs = state_dir()
    return plistlib.dumps({
        "Label": LABEL, "RunAtLoad": True, "KeepAlive": True,      # started at login, restarted if it dies
        "ProgramArguments": [*machine.program, *([] if GATEWAY_RETRIES else ["--kick-gateway"])],
        "StandardOutPath": str(logs / "meter.out.log"), "StandardErrorPath": str(logs / "meter.err.log")})


def _registered(text: str) -> bool:
    """Whether the config holds our block. A block that is not exactly ours is not guessed at."""
    if BEGIN not in text and END not in text:
        return False
    if BLOCK not in text or text.count(BEGIN) != 1 or text.count(END) != 1:
        raise InstallError(f"the gateway config holds an airlock-meter block that was changed by hand; "
                           f"remove the lines from `{BEGIN}` to `{END}` yourself and run this again")
    return True


def _wait(test: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if test():
            return True
        time.sleep(min(1.0, seconds / 10))
    return test()


def start_service(machine: Machine) -> None:
    machine.run(["launchctl", "bootstrap", f"gui/{UID}", str(machine.job)])


def stop_service(machine: Machine) -> None:
    machine.run(["launchctl", "bootout", f"gui/{UID}/{LABEL}"])


def _restart_gateway(machine: Machine) -> bool:
    machine.run(["brew", "services", "restart", "openshell"])
    return _wait(machine.gateway_up, machine.wait_s)


def plan(machine: Machine, daily: float | None) -> list[str]:
    added = len(BLOCK.splitlines()) + 1      # the block, and the blank line install puts before it
    return [
        f"write {machine.job}: a login service that runs `{' '.join(machine.program)}` and restarts it if it dies",
        "start that service now and wait for the meter to answer",
        *([f"set the meter's daily limit to ${daily:.2f}"] if daily is not None else
          ["leave the meter's daily limit as it is (none, unless you set one: `airlock meter limit --daily N`)"]),
        f"copy {machine.gateway_config} to {machine.backup}",
        f"add {added} lines to {machine.gateway_config} (a blank line, then {added - 1} lines), "
        "registering the meter at http://127.0.0.1:50651",
        "run `brew services restart openshell` and wait for the gateway to answer",
        "From then on the gateway will not start unless the meter is running. The service starts both at login"
        + ("; the gateway waits for the meter." if GATEWAY_RETRIES else ", and the meter starts the gateway once it is up."),
        "Undo: `airlock meter uninstall`.",
    ]


def unplan(machine: Machine) -> list[str]:
    return [
        f"if the meter's lines are in {machine.gateway_config}: copy it to "
        f"{machine.gateway_config.name}.before-uninstall-<date and time> beside it, then take those lines out "
        "(nothing is copied or rewritten if they are not there)",
        "run `brew services restart openshell` and wait for the gateway to answer",
        f"stop the meter's login service and delete {machine.job}",
        f"The meter's books are kept: {state_dir() / 'meter.db'} and {state_dir() / 'meter.json'}.",
        "Lanes with `cap: meter` will not start until it is installed again.",
    ]


def install(machine: Machine, *, daily: float | None) -> None:
    if not machine.gateway_config.is_file():
        raise InstallError(f"there is no gateway config at {machine.gateway_config}")
    before = machine.gateway_config.read_text()
    registered = _registered(before)
    machine.agents.mkdir(parents=True, exist_ok=True)
    state_dir().mkdir(parents=True, exist_ok=True)
    machine.job.write_bytes(_job(machine))
    stop_service(machine)                 # an older copy of the job, if there is one
    start_service(machine)
    if not _wait(machine.meter_up, machine.wait_s):
        stop_service(machine)
        machine.job.unlink(missing_ok=True)
        raise InstallError("the meter did not start; nothing else was changed. Try `airlock meter serve` to see why")
    if daily is not None:
        held = Store(state_dir())
        try:
            held.set_daily(daily)
        finally:
            held.close()
    if registered:
        return                            # the gateway already knows the meter
    shutil.copyfile(machine.gateway_config, machine.backup)
    machine.gateway_config.write_text(before + ("" if before.endswith("\n") else "\n") + "\n" + BLOCK)
    if not _restart_gateway(machine):
        machine.gateway_config.write_text(before)
        _restart_gateway(machine)
        raise InstallError("the gateway did not come back with the meter registered; its config was put back "
                           f"and it was restarted. See /opt/homebrew/var/log/openshell/openshell-gateway.err.log")


def uninstall(machine: Machine) -> None:
    if machine.gateway_config.is_file():
        before = machine.gateway_config.read_text()
        if _registered(before):
            shutil.copyfile(machine.gateway_config, machine.uninstall_backup())
            # Exactly what install added: the block, and the blank line before it.
            machine.gateway_config.write_text(before.replace("\n" + BLOCK, "", 1) if "\n" + BLOCK in before
                                              else before.replace(BLOCK, "", 1))
            if not _restart_gateway(machine):
                machine.gateway_config.write_text(before)
                _restart_gateway(machine)
                raise InstallError("the gateway did not come back without the meter; its config was put back")
    stop_service(machine)
    machine.job.unlink(missing_ok=True)
