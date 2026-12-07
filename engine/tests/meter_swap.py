"""Swapping the installed meter for a test's own and back, so that the machine is left safe however a session
ends. The gateway will not start without a meter on its registered ports, and a test meter left on them would
answer for real runs from books in a temporary folder, with no daily limit and a clock anyone can move.

Everything that touches the machine comes in through `World`, so the order and the decisions are tested with
fakes in the default suite (test_meter_swap.py). test_meter_sandbox.py uses it for real."""
from __future__ import annotations

import atexit
import os
import plistlib
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from airlock_sandbox import openshell, owners

from airlock_engine.meter import client, install, store

MARK = "airlock-test-meter"     # on a test meter's command line, so that one left behind can be found
PID_FILE = "test-meter.pid"     # in a test meter's own folder
PORTS = (50651, 50652)          # the gateway's side and the control port, as registered
UNDO = 'docs/meter.md, "Installing it, and undoing it by hand"'
GATEWAY_LOG = "/opt/homebrew/var/log/openshell/openshell-gateway.err.log"
OWN_METER = Path(__file__).parent / "scripted" / "own_meter.py"   # what a test meter runs


class SwapError(Exception):
    """The machine is not in the state the next step needs."""


def installed(machine: install.Machine) -> bool:
    """Registered at the gateway, and with its login service. Only reads."""
    try:
        return install.BEGIN in machine.gateway_config.read_text() and machine.job.is_file()
    except OSError:
        return False


def real_state(machine: install.Machine) -> Path | None:
    """The folder the installed meter keeps its books in, as its login service starts it."""
    try:
        argv = plistlib.loads(machine.job.read_bytes())["ProgramArguments"]
        return Path(argv[argv.index("--state") + 1])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def pid_files(root: Path) -> list[Path]:
    """Test meters' pid files in pytest's temporary folders: this session's and the ones it keeps from before."""
    return sorted(root.glob(f"*/meter*/{PID_FILE}"))


def _status() -> dict | None:
    try:
        return client.status()
    except client.MeterDown:
        return None


def _ports_free() -> bool:
    for port in PORTS:
        with socket.socket() as probe:
            probe.settimeout(2)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return False
    return True


def _gateway() -> bool:
    """`openshell status` says Connected."""
    try:
        ran = subprocess.run(["openshell", "status"], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return ran.returncode == 0 and re.search(rb"Status:\s*(\x1b\[[0-9;]*m)*Connected", ran.stdout) is not None


def live_sandboxes() -> list[str]:
    """The airlock sandboxes on this machine that a live process owns: a run going on now, whatever its lane."""
    return sorted(name for name in openshell.names() if name.startswith(owners.PREFIX) and owners.is_owned(name))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _stop_pid(pid: int) -> bool:
    """Stop a test meter left by an earlier session. False when that pid is not a live test meter."""
    named = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    if named.returncode != 0 or MARK not in named.stdout:
        return False
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if _alive(pid):
        os.kill(pid, signal.SIGKILL)
    return True


def _hook(restore: Callable[[], None]) -> None:
    """Restore at exit, and on SIGTERM or SIGHUP, which pytest does not turn into its own teardown."""
    atexit.register(restore)
    for each in (signal.SIGTERM, signal.SIGHUP):
        before = signal.getsignal(each)
        if before == signal.SIG_IGN:
            continue

        def handler(signum: int, frame: object, before: object = before) -> None:
            restore()
            signal.signal(signum, before if before is not None else signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        signal.signal(each, handler)


def _say(text: str) -> None:
    """To the terminal, past pytest's capture."""
    sys.__stderr__.write(f"\n{text}\n")
    sys.__stderr__.flush()


class OwnMeter:
    """A meter of a test's own on the registered ports. A child in its own session, so a Ctrl-C reaches pytest
    first and pytest stops it in order; it ends by itself when pytest's end closes its stdin."""

    def __init__(self, state: Path, *more: str) -> None:
        self.state = state
        self._log = open(state / "meter.err.log", "wb")
        self.proc = subprocess.Popen([sys.executable, str(OWN_METER), MARK, str(state), *more], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=self._log, start_new_session=True)
        self.pid = self.proc.pid
        (state / PID_FILE).write_text(str(self.pid))

    def running(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdin.close()
        self._log.close()
        (self.state / PID_FILE).unlink(missing_ok=True)


@dataclass
class World:
    """What a swap touches. The defaults are this machine."""
    machine: install.Machine
    real: Path                                      # the installed meter's books
    pid_files: Callable[[], list[Path]]
    status: Callable[[], dict | None] = _status
    ports_free: Callable[[], bool] = _ports_free
    gateway: Callable[[], bool] = _gateway
    stop_pid: Callable[[int], bool] = _stop_pid
    launch: Callable[[Path], object] = OwnMeter
    set_clock: Callable[[float], None] = client.set_clock
    hook: Callable[[Callable[[], None]], None] = _hook
    say: Callable[[str], None] = _say
    live: Callable[[], list[str]] = live_sandboxes
    temp: Path = field(default_factory=lambda: Path(tempfile.gettempdir()))
    wait_s: float = 60.0
    sleep: Callable[[float], None] = time.sleep


def _same(folder: object, other: Path) -> bool:
    return isinstance(folder, str) and Path(folder).resolve() == other.resolve()


class Swap:
    def __init__(self, world: World) -> None:
        self.w = world
        self.meters: list = []          # test meters running now
        self.started: list = []         # every test meter this session started
        self.problem: str | None = None   # set when the machine could not be put back
        self._restored = False

    def _wait(self, test: Callable[[], bool]) -> bool:
        for _ in range(max(1, int(self.w.wait_s))):
            if test():
                return True
            self.w.sleep(1)
        return test()

    def _installed_answers(self) -> bool:
        """The meter answering keeps its books in the installed meter's folder. A meter that does not say where
        its books are is older than every test meter, all of which say: it is the installed one."""
        said = self.w.status()
        return said is not None and ("state" not in said or _same(said["state"], self.w.real))

    def commands(self) -> str:
        uid, job = install.UID, self.w.machine.job
        folders = ", ".join(f"{each.state} (pid {each.pid})" for each in self.started) or "none this session"
        return "\n".join([
            f"  1. stop any test meter still running: pkill -f {MARK}   (each keeps its pid in {PID_FILE} in its "
            f"folder; this session's: {folders})",
            f"  2. launchctl bootstrap gui/{uid} {job}",
            f"  3. launchctl kickstart -k gui/{uid}/{install.LABEL}   (if step 2 says the service is loaded already)",
            f"  4. openshell status   (it must say Connected; if not, brew services restart openshell, and see "
            f"{GATEWAY_LOG})",
            f"  5. if the meter still will not start, undo the install by hand: {UNDO}"])

    def _block(self, problems: list[str]) -> str:
        rule = "=" * 100
        return (f"{rule}\nTHE MACHINE WAS NOT PUT BACK AFTER THE METER TESTS. The gateway will not start without the "
                f"installed meter.\nWhat is wrong: {'; '.join(problems)}\nDo this, in order:\n{self.commands()}\n{rule}")

    def begin(self) -> None:
        """Refuse while a run is going on; then register the way back and say it, clear a test meter left by an
        earlier session off the ports, and only then stop the installed meter.

        A run going on now would be metered by the test meter: empty books, no daily limit, a clock anyone can
        move, and spend that never reaches the real books. Nothing has been changed when this refuses, so the
        restore has nothing to put back and does nothing."""
        try:
            live = self.w.live()
        except Exception as exc:
            self._restored = True
            raise SwapError(f"the sandboxes could not be listed ({type(exc).__name__}), so a run going on now "
                            "cannot be ruled out; nothing was stopped") from None
        if live:
            self._restored = True
            raise SwapError(f"a run is going on: a live process owns {', '.join(live)}. The meter tests would stop "
                            "the installed meter under it; let it end (or stop it) and start the session again. "
                            "Nothing was stopped")
        self.w.hook(self.restore)
        self.w.say(f"The meter tests stop the installed meter while they run. If this session dies before it "
                   f"ends, put the machine back:\n{self.commands()}")
        self._clear_leftovers()
        install.stop_service(self.w.machine)
        if not self._wait(lambda: self.w.status() is None and self.w.ports_free()):
            raise SwapError("the installed meter still holds its ports after `launchctl bootout`; nothing was run")

    def _clear_leftovers(self) -> None:
        found: dict[int, Path] = {}
        for file in self.w.pid_files():
            try:
                found[int(file.read_text())] = file.parent
            except (OSError, ValueError):
                pass
        said = self.w.status()
        stranger = said is not None and not self._installed_answers()
        if stranger:
            file = Path(said["state"]) / PID_FILE
            try:
                found.setdefault(int(file.read_text()), file.parent)
            except (OSError, ValueError):
                if not found:
                    raise SwapError(self._block([f"a meter with its books in {said['state']} holds the meter's ports, "
                                                 "and no pid file says which process it is"])) from None
        stopped = [f"pid {pid} (books in {folder})" for pid, folder in found.items() if self.w.stop_pid(pid)]
        if not stopped:
            return
        self.w.say(f"A test meter left by an earlier session held the meter's ports: stopped {', '.join(stopped)}. "
                   "Putting the installed meter back before anything else.")
        if problems := self._bring_back():
            raise SwapError(self._block(problems))

    def _bring_back(self) -> list[str]:
        """Start the installed meter, see it answer from its own books, and see the gateway connected."""
        if not self._wait(self.w.ports_free):
            return [f"the meter's ports {PORTS} are still held after the test meter was stopped"]
        loaded = self.w.machine.run(["launchctl", "print", f"gui/{install.UID}/{install.LABEL}"]) == 0
        if loaded:
            self.w.machine.run(["launchctl", "kickstart", "-k", f"gui/{install.UID}/{install.LABEL}"])
        else:
            install.start_service(self.w.machine)
        if not self._wait(self._installed_answers):
            return [f"the installed meter did not answer from its own books ({self.w.real})"]
        if not self._wait(self.w.gateway):
            return ["the meter is back, but `openshell status` does not say Connected"]
        return []

    def restore(self) -> None:
        """Stop every test meter and put the installed one back. Runs once, whichever way it is reached first."""
        if self._restored:
            return
        self._restored = True
        problems = []
        for each in list(self.meters):
            try:
                each.stop()
            except Exception as exc:
                problems.append(f"the test meter in {each.state} would not stop ({type(exc).__name__})")
        self.meters.clear()
        problems += self._bring_back()
        if problems:
            self.problem = self._block(problems)
            self.w.say(self.problem)

    def start(self, state: Path):
        """A test meter with its books in `state`, answering as itself: from those books, with a movable clock."""
        state = state.resolve()
        if (not state.is_relative_to(self.w.temp.resolve()) or state == self.w.real.resolve()
                or state == store.state_dir().resolve()):
            raise SwapError(f"a test meter's books must be in a temporary folder of their own, not {state}")
        state.mkdir(parents=True, exist_ok=True)
        meter = self.w.launch(state)
        self.meters.append(meter)
        self.started.append(meter)
        for _ in range(max(1, int(self.w.wait_s))):
            if not meter.running():
                raise SwapError(f"the test meter ended at once; see {state / 'meter.err.log'}")
            said = self.w.status()
            if said is not None:
                if not _same(said.get("state"), state):
                    raise SwapError(f"a meter with its books in {said.get('state')} answers in place of the test meter")
                try:
                    self.w.set_clock(0)     # only a meter started for tests takes this
                except client.MeterDown:
                    raise SwapError("the meter answering will not have its clock moved: it is not a test meter") from None
                return meter
            self.w.sleep(1)
        raise SwapError(f"the test meter did not answer in {self.w.wait_s:.0f} s; see {state / 'meter.err.log'}")

    def stop(self, meter) -> None:
        """Stop a test meter, and see the ports free for the next."""
        meter.stop()
        self.meters.remove(meter)
        if not self._wait(self.w.ports_free):
            raise SwapError(f"the meter's ports {PORTS} are still held after the test meter in {meter.state} stopped")
