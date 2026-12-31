"""Setting the meter up on a Mac, once: a login service that runs it, and its registration at the gateway.

The gateway will not start while a registered middleware is unreachable. So install starts the meter and
sees it answer before it touches the gateway's config, and uninstall takes the registration out, and sees
the gateway back, before it stops the meter. Every change is undone if the step after it fails."""
from __future__ import annotations

import math
import os
import plistlib
import re
import shutil
import socket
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
PORTS = (50651, 50652)   # where the meter listens: the gateway's side, and the control port
PROBE_S = 20             # the longest the installed interpreter is given to load the meter, when asked if it can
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


HOMEBREW_CONFIG = Path("/opt/homebrew/var/openshell/gateway.toml")
# Where the gateway looks first: OpenShell reads $XDG_CONFIG_HOME/openshell/gateway.toml when it is there, and
# Homebrew's own file only when it is not.
USER_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "openshell" / "gateway.toml"
GATEWAY_LOGS = (Path("/opt/homebrew/var/log/openshell/openshell-gateway.out.log"),
                Path("/opt/homebrew/var/log/openshell/openshell-gateway.err.log"))
# The line the gateway writes at each start, naming the files it merged: the base file first, then its drop-ins.
LOADED = re.compile(r"Gateway configuration loaded\b.*?\bfiles=\[([^\]]*)\]")
NAME = "airlock-meter"     # the middleware's name, as the block registers it and the gateway's log names it
LOG_TAIL = 1024 * 1024     # how much of the end of a gateway log is read for its last start


class InstallError(Exception):
    """Set-up could not be finished. Whatever it had changed has been put back."""


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL).returncode
    except OSError:                       # the program is not there
        return 127


def _meter_up() -> bool:
    try:
        client.status()
        return True
    except client.MeterDown:
        return False


def _meter_started() -> float | None:
    """When the meter that answers was started, by its own word; None when it does not say or does not answer."""
    try:
        started = client.status().get("started")
    except client.MeterDown:
        return None
    return float(started) if isinstance(started, (int, float)) and not isinstance(started, bool) else None


def _gateway_up() -> bool:
    return _run(["openshell", "status"]) == 0


def _ports_free() -> bool:
    """Whether nothing listens on the meter's ports any more."""
    for port in PORTS:
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return False
    return True


def _cannot_load(program: str) -> str | None:
    """Why an interpreter cannot run the meter, or None: it is asked to load gRPC and the meter, in bounded time."""
    try:
        done = subprocess.run([program, "-I", "-B", "-c", "import grpc, airlock_engine.meter.service"],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=PROBE_S, text=True)
    except subprocess.TimeoutExpired:
        return f"did not load the meter within {PROBE_S} s"
    except OSError as exc:
        return f"cannot be run ({exc.strerror or type(exc).__name__})"
    if done.returncode == 0:
        return None
    said = [line for line in done.stderr.splitlines() if line.strip()]
    return f"cannot load the meter ({said[-1].strip() if said else f'exit status {done.returncode}'})"


def _checkout() -> Path | None:
    """The git checkout this code runs from: the one the login service will depend on."""
    for each in Path(__file__).resolve().parents:
        if (each / ".git").exists():
            return each
    return None


@dataclass
class Machine:
    """What set-up touches. The defaults are a Mac with OpenShell from Homebrew."""
    gateway_config: Path = HOMEBREW_CONFIG
    gateway_logs: tuple[Path, ...] = GATEWAY_LOGS
    gateway_candidates: tuple[Path, ...] = (USER_CONFIG, HOMEBREW_CONFIG)   # in the order the gateway looks
    other_configs: tuple[Path, ...] = ()   # files the gateway does not load that hold the block all the same
    found_by: str = ""                     # how gateway_config was found, in words, for the plan
    agents: Path = Path.home() / "Library" / "LaunchAgents"
    program: list[str] = field(default_factory=lambda: [sys.executable, "-m", "airlock_engine.cli", "meter", "serve"])
    run: Callable[[list[str]], int] = _run
    meter_up: Callable[[], bool] = _meter_up
    gateway_up: Callable[[], bool] = _gateway_up
    wait_s: float = 60.0
    checkout: Path | None = field(default_factory=_checkout)
    ports_free: Callable[[], bool] = _ports_free
    meter_started: Callable[[], float | None] = _meter_started
    can_load: Callable[[str], str | None] = lambda program: _cannot_load(program)

    @property
    def job(self) -> Path:
        return self.agents / f"{LABEL}.plist"

    @property
    def backup(self) -> Path:
        return self.gateway_config.with_name(self.gateway_config.name + ".before-airlock-meter")

    @property
    def linked_worktree(self) -> bool:
        """A linked git worktree has a `.git` file, not a folder, and can be removed while the service depends on it."""
        return self.checkout is not None and (self.checkout / ".git").is_file()

    def uninstall_backup(self) -> Path:
        """Where uninstall keeps the config as it found it: beside it, named by the time it was taken."""
        return _backup_name(self.gateway_config)


def _job(machine: Machine) -> bytes:
    logs = state_dir()
    return plistlib.dumps({
        "Label": LABEL, "RunAtLoad": True, "KeepAlive": True,      # started at login, restarted if it dies
        "ProgramArguments": [*machine.program, "--state", str(logs), *([] if GATEWAY_RETRIES else ["--kick-gateway"])],
        "StandardOutPath": str(logs / "meter.out.log"), "StandardErrorPath": str(logs / "meter.err.log")})


def _program_problem(machine: Machine) -> str | None:
    """What is wrong with the program the installed service runs, or None: not there any more, or there and
    unable to load the meter (a checkout switched to a commit without it, an environment without grpcio)."""
    try:
        program = plistlib.loads(machine.job.read_bytes())["ProgramArguments"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    if not Path(program).exists():
        return f"runs {program}, which is not there any more"
    if why := _cannot_load(str(program)):
        return f"runs {program}, which {why}"
    return None


def stale_program(machine: Machine) -> str | None:
    """A line saying so when the installed service cannot run the meter."""
    if (problem := _program_problem(machine)) is None:
        return None
    return (f"the installed login service {problem}, so the meter cannot start and neither will the gateway. "
            f"Run `airlock meter uninstall` (or undo it by hand: docs/meter.md), then install again from the "
            f"checkout you keep")


def parse_burn_rate(value: float | str | None) -> float | str | None:
    """Dollars an hour, above 0; `none` takes the figure off; None leaves it alone."""
    try:
        rate = parse_daily(value)
    except InstallError:
        rate = 0.0
    if rate == 0:
        raise InstallError("--burn-rate must be a number of dollars an hour, above 0, or `none`")
    return rate


def parse_daily(value: float | str | None) -> float | str | None:
    """A limit in dollars, 0 or more; `none` takes the limit off; None leaves it alone."""
    wrong = InstallError("--daily must be a number of dollars, 0 or more, or `none`")
    if value is None:
        return None
    if isinstance(value, str):
        if value.strip().lower() == "none":
            return "none"
        try:
            value = float(value)
        except ValueError:
            raise wrong from None
    if isinstance(value, bool) or not math.isfinite(value) or value < 0:
        raise wrong
    return float(value)


def _registered(text: str) -> bool:
    """Whether the config holds our block. A block that is not exactly ours is not guessed at."""
    if BEGIN not in text and END not in text:
        if re.search(rf'^\s*name\s*=\s*"{NAME}"', text, re.MULTILINE):
            raise InstallError(f"the gateway config registers {NAME} without airlock's markers, so it was added by "
                               f"hand; take that [[openshell.supervisor.middleware]] entry out yourself, then run "
                               f"this again")
        return False
    if BLOCK not in text or text.count(BEGIN) != 1 or text.count(END) != 1:
        raise InstallError(f"the gateway config holds an airlock-meter block that was changed by hand; "
                           f"remove the lines from `{BEGIN}` to `{END}` yourself and run this again")
    return True


def _log_end(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _log_text(path: Path, start: int = 0) -> str:
    """What a log holds from `start`, at most its last LOG_TAIL bytes. A log that is now shorter than `start`
    was rotated or emptied, and is read from its beginning."""
    try:
        with open(path, "rb") as log:
            end = log.seek(0, os.SEEK_END)
            log.seek(max(start if start <= end else 0, end - LOG_TAIL))
            return log.read().decode(errors="replace")
    except OSError:
        return ""


def _files(text: str) -> list[Path] | None:
    """The files named by the last start-up line in some log text, the base file first; None when there is none."""
    found = LOADED.findall(text)
    if not found:
        return None
    names = [each.strip().strip("'\"").strip() for each in found[-1].split(",")]
    return [Path(name).expanduser() for name in names if name]


def loaded_files(machine: Machine) -> list[Path] | None:
    """The files the gateway loaded when it last started, by its own log; None when its logs do not say.
    Of two logs that both say, the one written last is believed."""
    said = [(path.stat().st_mtime, files) for path in machine.gateway_logs
            if path.is_file() and (files := _files(_log_text(path))) is not None]
    return max(said, key=lambda each: each[0])[1] if said else None


def _same(one: Path, other: Path) -> bool:
    try:
        return one.expanduser().resolve() == other.expanduser().resolve()
    except OSError:
        return one == other


def _holds_block(path: Path) -> bool:
    try:
        return BEGIN in path.read_text()
    except (OSError, UnicodeDecodeError):
        return False


def locate(machine: Machine, given: Path | None = None) -> Machine:
    """Set the machine's gateway config to the file the gateway really loads: the one named with
    --gateway-config; else the base file its last start-up line names; else the first that is there of the
    places OpenShell looks. Refuses when none is there. Also notes other known configs that hold the block."""
    loaded = loaded_files(machine)
    if given is not None:
        found, by = given.expanduser(), "named with --gateway-config"
        if not found.is_file():
            raise InstallError(f"--gateway-config names {found}, which is not a file")
    elif loaded:
        found, by = loaded[0], "the gateway's log says it loaded this file when it last started"
    else:
        there = [each for each in machine.gateway_candidates if each.is_file()]
        if not there:
            places = ", ".join(str(each) for each in (*machine.gateway_logs, *machine.gateway_candidates))
            raise InstallError(f"cannot tell which config the gateway loads: its log does not say and none of the "
                               f"usual files is there (looked at {places}). Name it with --gateway-config PATH")
        found = there[0]
        by = (f"the gateway's log does not say which file it loaded; this is the first that is there of "
              f"{', '.join(str(each) for each in machine.gateway_candidates)}, where OpenShell looks")
    known = [*machine.gateway_candidates, *(loaded or [])]
    others: list[Path] = []
    for each in known:
        if not _same(each, found) and not any(_same(each, seen) for seen in others) and _holds_block(each):
            others.append(each)
    machine.gateway_config, machine.other_configs, machine.found_by = found, tuple(others), by
    return machine


def _replace(path: Path, data: bytes) -> None:
    """Write a file in one move, so that a reader, or a crash, never leaves half of it. The mode is kept."""
    temp = path.with_name(f".{path.name}.airlock-{os.getpid()}")
    try:
        with open(temp, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if path.exists():
            shutil.copymode(path, temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _keep(machine: Machine, target: Path) -> None:
    _keep_at(machine.gateway_config, target)


def _restore(path: Path, data: bytes | None) -> None:
    if data is None:
        path.unlink(missing_ok=True)
    else:
        _replace(path, data)


def _read(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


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


def _stop_and_wait(machine: Machine) -> None:
    """Stop the service and see it gone: a bootout can return while the job is still going down, and a
    bootstrap in that moment fails. Gone is launchctl not knowing it, and nothing on the meter's ports."""
    stop_service(machine)
    gone = lambda: machine.run(["launchctl", "print", f"gui/{UID}/{LABEL}"]) != 0 and machine.ports_free()
    if not _wait(gone, machine.wait_s):
        raise InstallError(f"the meter's login service did not stop within {machine.wait_s:.0f} s "
                           f"(see `launchctl print gui/{UID}/{LABEL}`)")


def _logs(machine: Machine) -> str:
    return " and ".join(str(each) for each in machine.gateway_logs)


def _restart_gateway(machine: Machine, state: str) -> None:
    """Restart it and see it answer. Raises if it did not, saying what state it was left in."""
    if machine.run(["brew", "services", "restart", "openshell"]) != 0:
        raise InstallError("`brew services restart openshell` failed")
    if not _wait(machine.gateway_up, machine.wait_s):
        raise InstallError(f"the gateway did not come back {state}; its log is {_logs(machine)}")


def _registration_seen(machine: Machine, marks: dict[Path, int]) -> str | None:
    """Why the gateway's log, since `marks`, does not show it loaded our config with the meter registered;
    None when it does. A gateway that came back is not enough: it may have loaded another file."""
    text = "\n".join(_log_text(path, marks.get(path, 0)) for path in machine.gateway_logs)
    files = _files(text)
    if files is None:
        return (f"the gateway's log ({_logs(machine)}) has no start-up line naming the config files it loaded, so "
                f"the meter's registration cannot be seen")
    if not any(_same(each, machine.gateway_config) for each in files):
        named = ", ".join(str(each) for each in files) or "no file"
        return (f"the gateway loaded {named}, not {machine.gateway_config}, so it does not know the meter; install "
                f"again with --gateway-config naming the file it loads")
    if not any(NAME in line and not LOADED.search(line) for line in text.splitlines()):
        return (f"the gateway loaded {machine.gateway_config} but its log does not show the {NAME} registration "
                f"(a drop-in config that sets [[openshell.supervisor.middleware]] replaces the base file's list)")
    return None


def _restart_registered(machine: Machine) -> None:
    """Restart the gateway with the meter registered, and see in its log that it took the registration."""
    marks = {path: _log_end(path) for path in machine.gateway_logs}
    _restart_gateway(machine, "with the meter registered")
    why: list[str | None] = [None]

    def seen() -> bool:
        why[0] = _registration_seen(machine, marks)
        return why[0] is None
    if not _wait(seen, min(machine.wait_s, 30.0)):
        raise InstallError(str(why[0]))


class _Undo:
    """What a run has changed, each with how to put it back; run newest first, each tried even if another fails."""

    def __init__(self) -> None:
        self._steps: list[tuple[str, str, Callable[[], None]]] = []

    def add(self, what: str, by_hand: str, put_back: Callable[[], None]) -> None:
        self._steps.append((what, by_hand, put_back))

    def run(self) -> str:
        done, stuck = [], []
        for what, by_hand, put_back in reversed(self._steps):
            try:
                put_back()
                done.append(what)
            except Exception as exc:
                stuck.append(f"{what} ({type(exc).__name__}: {exc}); by hand: {by_hand}")
        return ("; ".join(filter(None, [
            f"put back: {', '.join(done)}" if done else "",
            "NOT put back: " + " | ".join(stuck) if stuck else ""])) or "nothing had been changed")


def _fail_with(reason: BaseException, undo: _Undo) -> InstallError:
    said = str(reason) if isinstance(reason, InstallError) else f"{type(reason).__name__}: {reason}"
    return InstallError(f"{said}. {undo.run()}")


def plan(machine: Machine, daily: float | str | None, from_worktree: bool = False) -> list[str]:
    try:
        blank = 1 if machine.gateway_config.read_bytes().endswith(b"\n") else 0
    except OSError:
        blank = 1
    added = len(BLOCK.splitlines()) + blank          # the block, and the blank line install puts before it
    lines = [
        *([f"now: the installed login service {problem}; this install replaces it"]
          if (problem := _program_problem(machine)) else []),
        f"write {machine.job}: a login service that runs `{' '.join(machine.program)}` and restarts it if it dies",
        f"  that program belongs to the checkout {machine.checkout or 'of unknown place'}; the service needs it to stay where it is",
        *(["  WARNING: that checkout is a linked git worktree. If it is removed the service stops working, and the "
           "gateway will not start; run `airlock meter uninstall` before removing it"] if machine.linked_worktree else []),
        "restart the meter's login service: stop the one that is running, if any, wait for it to go, start it again "
        "and wait for the meter to answer, so that it runs the code now on disk",
        *([f"set the meter's daily limit to ${daily:.2f}"] if isinstance(daily, float) else
          ["take the meter's daily limit off"] if daily == "none" else
          ["leave the meter's daily limit as it is (none, unless you set one: `airlock meter limit --daily N`)"]),
        f"the gateway's config is {machine.gateway_config}" + (f": {machine.found_by}" if machine.found_by else ""),
        *[f"{other} also holds the meter's lines, but the gateway does not load it; it is left as it is "
          f"(`airlock meter uninstall` takes them out)" for other in machine.other_configs],
        f"copy {machine.gateway_config} to {machine.backup}",
        f"add {added} lines to {machine.gateway_config}" + (" (a blank line, then " + str(added - 1) + " lines)" if blank else "")
        + ", registering the meter at http://127.0.0.1:50651",
        "run `brew services restart openshell` and wait for the gateway to answer",
        f"read the gateway's log ({_logs(machine)}) for the files it loaded and the {NAME} registration; if it did "
        f"not load {machine.gateway_config.name} or does not name the meter, the install is undone",
        "From then on the gateway will not start unless the meter is running. The service starts both at login"
        + ("; the gateway waits for the meter." if GATEWAY_RETRIES else ", and the meter starts the gateway once it is up."),
        "If anything fails along the way, what was changed is put back, and what could not be is listed.",
        "Undo: `airlock meter uninstall`.",
    ]
    return lines


def unplan(machine: Machine) -> list[str]:
    return [
        *([stale] if (stale := stale_program(machine)) else []),
        f"the gateway's config is {machine.gateway_config}" + (f": {machine.found_by}" if machine.found_by else ""),
        f"if the meter's lines are in {machine.gateway_config}: copy it to "
        f"{machine.gateway_config.name}.before-uninstall-<date and time> beside it, then take those lines out "
        "(nothing is copied or rewritten if they are not there)",
        "run `brew services restart openshell` and wait for the gateway to answer (this starts it if it was stopped)",
        *[f"take the meter's lines out of {other} too, which the gateway does not load (a copy is kept beside it "
          f"first, named the same way)" for other in machine.other_configs],
        f"only then stop the meter's login service and delete {machine.job}",
        f"The meter's books are kept: {state_dir() / 'meter.db'} and {state_dir() / 'meter.json'}.",
        "Lanes with `cap: meter` will not start until it is installed again.",
    ]


def guard(machine: Machine, from_worktree: bool) -> None:
    if machine.linked_worktree and not from_worktree:
        raise InstallError(f"this checkout ({machine.checkout}) is a linked git worktree, which can be removed while the "
                           "login service depends on it, and then the gateway will not start. Install from the checkout "
                           "you keep, or pass --from-worktree to install from here anyway")


def _set_daily(daily: float | str) -> None:
    held = Store(state_dir())
    try:
        held.set_daily(None if daily == "none" else daily)
    finally:
        held.close()


def _config(machine: Machine) -> tuple[bytes, str]:
    if not machine.gateway_config.is_file():
        raise InstallError(f"there is no gateway config at {machine.gateway_config}")
    try:
        data = machine.gateway_config.read_bytes()
        return data, data.decode()
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"the gateway config at {machine.gateway_config} cannot be read as text: {exc}") from None


def install(machine: Machine, *, daily: float | str | None, from_worktree: bool = False) -> None:
    daily = parse_daily(daily)
    guard(machine, from_worktree)
    before, text = _config(machine)
    registered = _registered(text)
    old_job = _read(machine.job)
    if registered and old_job is None:
        raise InstallError("the gateway config registers the meter but there is no login service file; run "
                           "`airlock meter uninstall` first, then install again")
    # A working meter is stopped below, so first see that the code it would be replaced by can load at all (a bad
    # pull, a half-made edit, a dependency not synced): if it cannot, nothing is changed and the old one runs on.
    if why := machine.can_load(str(machine.program[0])):
        raise InstallError(f"the program the service would run, {machine.program[0]}, {why}, so nothing was changed: the "
                           "meter that is running, if any, keeps running. Fix the checkout (`uv sync`, or the code), "
                           "then install again")
    new_job = _job(machine)
    # Even over a working install the service is restarted: the code on disk may have changed since it started,
    # and the owner who installs again means the new code to run. A gateway already set up is not touched.
    begun = time.time()
    undo = _Undo()
    try:
        machine.agents.mkdir(parents=True, exist_ok=True)
        state_dir().mkdir(parents=True, exist_ok=True)

        def put_service_back() -> None:
            _restore(machine.job, old_job)
            _stop_and_wait(machine)
            if old_job is None:
                return
            if machine.run(["launchctl", "bootstrap", f"gui/{UID}", str(machine.job)]) != 0:
                raise InstallError("launchctl would not start it")
            if not _wait(machine.meter_up, machine.wait_s):    # put back is only what is seen to answer
                raise InstallError("the old service was started again and is not answering")
        # By hand: for a new install, take the service out; for a reinstall, the old file is back and what is
        # missing is its start.
        undo.add("the login service", f"launchctl bootout gui/{UID}/{LABEL}; rm {machine.job}" if old_job is None else
                 f"launchctl bootstrap gui/{UID} {machine.job}, then `airlock meter status`; if the meter does not "
                 "answer, `airlock meter serve` shows why"
                 + ("; the gateway is registered and will not start without a meter: if it cannot be made to run, "
                    "take it out with `airlock meter uninstall`" if registered else ""), put_service_back)
        _replace(machine.job, new_job)
        _stop_and_wait(machine)           # an older copy of the job, if there is one
        if machine.run(["launchctl", "bootstrap", f"gui/{UID}", str(machine.job)]) != 0:
            raise InstallError("launchctl would not start the login service")
        if not _wait(machine.meter_up, machine.wait_s) or machine.run(["launchctl", "print", f"gui/{UID}/{LABEL}"]) != 0:
            raise InstallError("the meter did not start; the gateway was not touched. Try `airlock meter serve` to see why")
        if (machine.meter_started() or 0.0) < begun - 1:
            raise InstallError("the meter that answers was started before this install: an older one is still running "
                               "on its ports. Stop it (see `airlock meter status`), then install again")
        if daily is not None:
            kept = _read(state_dir() / "meter.json")
            undo.add("the daily limit", f"set it with `airlock meter limit --daily N`",
                     lambda: _restore(state_dir() / "meter.json", kept))
            _set_daily(daily)
        if not registered:
            _keep(machine, machine.backup)
            undo.add("the gateway restarted with its old config", "brew services restart openshell",
                     lambda: _restart_gateway(machine, "with its old config put back"))
            undo.add("the gateway's config", f"cp {machine.backup} {machine.gateway_config}",
                     lambda: _replace(machine.gateway_config, before))
            _replace(machine.gateway_config, (text + "\n" + BLOCK).encode())
            _restart_registered(machine)
    except Exception as exc:
        raise _fail_with(exc, undo) from exc


def _without_block(text: str) -> str:
    """Exactly what install added taken out: the block, and the line break before it."""
    return text.replace("\n" + BLOCK, "", 1) if "\n" + BLOCK in text else text.replace(BLOCK, "", 1)


def _config_at(path: Path) -> tuple[bytes, str]:
    try:
        data = path.read_bytes()
        return data, data.decode()
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"the config at {path} cannot be read as text: {exc}") from None


def _backup_name(path: Path) -> Path:
    """A copy's name beside `path`, by the time it was taken; two in one second do not overwrite each other."""
    stem = f"{path.name}.before-uninstall-{time.strftime('%Y%m%dT%H%M%S')}"
    found, number = path.with_name(stem), 1
    while found.exists():
        number += 1
        found = path.with_name(f"{stem}-{number}")
    return found


def _keep_at(source: Path, target: Path) -> None:
    _replace(target, source.read_bytes())
    shutil.copymode(source, target)


def uninstall(machine: Machine) -> None:
    # Copies of the block in files the gateway does not load are taken out too, so that none is left to mislead.
    # Each is read and checked before anything is changed; none needs a restart.
    others = [(other, text) for other in machine.other_configs if other.is_file()
              for text in [_config_at(other)[1]] if _registered(text)]
    undo = _Undo()
    if machine.gateway_config.is_file():
        before, text = _config(machine)
        if _registered(text):
            try:
                kept = machine.uninstall_backup()
                _keep(machine, kept)
                undo.add("the gateway restarted with the meter registered again", "brew services restart openshell",
                         lambda: _restart_gateway(machine, "with the meter registered again"))
                undo.add("the gateway's config", f"cp {kept} {machine.gateway_config}",
                         lambda: _replace(machine.gateway_config, before))
                _replace(machine.gateway_config, _without_block(text).encode())
                _restart_gateway(machine, "without the meter registered")
            except Exception as exc:
                raise _fail_with(exc, undo) from exc
    for other, text in others:
        try:
            _keep_at(other, _backup_name(other))
            _replace(other, _without_block(text).encode())
        except OSError as exc:
            raise InstallError(f"the meter is out of the gateway, but its lines could not be taken out of {other} "
                               f"({exc}), which the gateway does not load; take them out by hand, then run this "
                               f"again") from None
    # The gateway is back without the meter, or never had it: now the meter can go.
    stop_service(machine)
    try:
        machine.job.unlink(missing_ok=True)
    except OSError as exc:
        raise InstallError(f"the meter is stopped and out of the gateway, but {machine.job} could not be deleted "
                           f"({exc}); delete it by hand") from None
