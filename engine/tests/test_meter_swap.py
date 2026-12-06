"""The order and the decisions of swapping the installed meter for a test's own and back, with fakes for
launchctl, the meter, the ports and the gateway. Nothing here touches the machine."""
import plistlib
from pathlib import Path

import pytest

from airlock_engine.meter import install
import meter_swap


class Box:
    """The machine as the fakes see it: who serves the meter's ports, whether the login service is loaded."""

    def __init__(self, tmp_path: Path) -> None:
        self.real = tmp_path / "real-books"
        self.temp = tmp_path / "temp"
        self.temp.mkdir()
        self.serving: str | None = "installed"     # installed, a test meter's folder, or nobody
        self.loaded = True
        self.gateway_up = True
        self.bootout_frees = True
        self.comes_back = True                     # the installed meter answers once started
        self.log: list[str] = []
        self.said: list[str] = []
        self.leftovers: dict[int, str] = {}        # pid -> folder, of test meters left by an earlier session
        self.pid_files: list[Path] = []
        self.live: list[str] = []                  # airlock sandboxes a live process owns: a run going on now
        (tmp_path / "agents").mkdir()
        config = tmp_path / "gateway.toml"
        config.write_text("[openshell]\n\n" + install.BLOCK)
        self.machine = install.Machine(gateway_config=config, agents=tmp_path / "agents", run=self.run)
        self.machine.job.write_bytes(plistlib.dumps({"ProgramArguments": ["python", "-m", "airlock_engine.cli", "meter",
                                                                          "serve", "--state", str(self.real)]}))

    def run(self, argv: list[str]) -> int:
        verb = argv[1]
        self.log.append(f"launchctl {verb}")
        if verb == "bootout":
            self.loaded = False
            if self.bootout_frees and self.serving == "installed":
                self.serving = None
        elif verb == "bootstrap":
            if self.loaded:
                return 5
            self.loaded = True
            self._start()
        elif verb == "kickstart":
            self._start()
        elif verb == "print":
            return 0 if self.loaded else 113
        return 0

    def _start(self) -> None:
        if self.serving is None and self.comes_back:
            self.serving = "installed"

    def status(self) -> dict | None:
        if self.serving is None:
            return None
        return {"state": str(self.real) if self.serving == "installed" else self.serving}

    def stop_pid(self, pid: int) -> bool:
        self.log.append(f"stop {pid}")
        folder = self.leftovers.pop(pid, None)
        if folder is not None and self.serving == folder:
            self.serving = None
        return folder is not None

    def launch(self, state: Path) -> "Own":
        self.log.append("test meter started")
        return Own(self, state)

    def world(self) -> meter_swap.World:
        return meter_swap.World(
            machine=self.machine, real=self.real, pid_files=lambda: self.pid_files, status=self.status,
            ports_free=lambda: self.serving is None, gateway=lambda: self.gateway_up, stop_pid=self.stop_pid,
            launch=self.launch, set_clock=lambda offset: self.log.append(f"clock {offset}"),
            hook=lambda restore: self.log.append("hooked"), say=self.said.append, temp=self.temp, wait_s=3,
            sleep=lambda seconds: None, live=lambda: self.live)


class Own:
    def __init__(self, box: Box, state: Path, *, starts: bool = True) -> None:
        self.box, self.state, self.pid = box, state, 4242
        self.ended = False
        if starts and box.serving is None:
            box.serving = str(state)

    def running(self) -> bool:
        return not self.ended

    def stop(self) -> None:
        self.box.log.append("test meter stopped")
        self.ended = True
        if self.box.serving == str(self.state):
            self.box.serving = None


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_the_meter_counts_as_installed_only_when_registered_and_with_its_login_service(box):
    assert meter_swap.installed(box.machine) and meter_swap.real_state(box.machine) == box.real
    box.machine.job.unlink()
    assert not meter_swap.installed(box.machine) and meter_swap.real_state(box.machine) is None
    box.machine.job.write_bytes(b"")
    box.machine.gateway_config.write_text("[openshell]\n")
    assert not meter_swap.installed(box.machine)


def test_the_way_back_is_registered_and_said_before_the_installed_meter_is_stopped(box):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    assert box.log == ["hooked", "launchctl bootout"] and box.serving is None
    (said,) = box.said
    assert said.index("pkill -f airlock-test-meter") < said.index("launchctl bootstrap") < said.index(
        "launchctl kickstart -k") < said.index("openshell status") < said.index("docs/meter.md")


def test_a_session_does_not_begin_while_a_run_owns_a_sandbox_and_leaves_the_installed_meter_alone(box):
    box.live = ["airlock-worker-1a2b", "airlock-build-3c4d"]
    swap = meter_swap.Swap(box.world())
    with pytest.raises(meter_swap.SwapError) as caught:
        swap.begin()
    assert "airlock-worker-1a2b, airlock-build-3c4d" in str(caught.value) and "a run is going on" in str(caught.value)
    swap.restore()                                  # as the fixture's teardown does
    assert box.log == [] and box.serving == "installed" and box.said == []


def test_a_session_does_not_begin_when_the_sandboxes_cannot_be_listed(box):
    def unlisted() -> list[str]:
        raise OSError("openshell not found")

    world = box.world()
    world.live = unlisted
    swap = meter_swap.Swap(world)
    with pytest.raises(meter_swap.SwapError, match="could not be listed"):
        swap.begin()
    swap.restore()
    assert box.log == [] and box.serving == "installed"


def test_the_live_owner_check_counts_only_airlock_sandboxes_a_live_process_owns(monkeypatch):
    from airlock_sandbox import openshell, owners
    monkeypatch.setattr(openshell, "names", lambda: {"airlock-worker-1", "airlock-build-2", "someone-else", "airlock-old"})
    monkeypatch.setattr(owners, "is_owned", lambda name: name in ("airlock-worker-1", "airlock-build-2", "someone-else"))
    assert meter_swap.live_sandboxes() == ["airlock-build-2", "airlock-worker-1"]


def test_a_start_that_fails_after_the_stop_is_still_put_back_by_the_restore_registered_first(box):
    box.bootout_frees = False
    swap = meter_swap.Swap(box.world())
    with pytest.raises(meter_swap.SwapError, match="still holds its ports"):
        swap.begin()
    box.serving = None                              # it lets go late
    swap.restore()
    assert box.log[:2] == ["hooked", "launchctl bootout"] and box.log[-2:] == ["launchctl print", "launchctl bootstrap"]
    assert box.serving == "installed" and swap.problem is None


@pytest.mark.parametrize("loaded, command", [(False, "launchctl bootstrap"), (True, "launchctl kickstart")])
def test_teardown_stops_the_test_meter_then_starts_the_installed_one_the_way_launchctl_says_it_needs(box, loaded, command):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    swap.start(box.temp / "meter0")
    box.loaded = loaded
    box.log.clear()
    swap.restore()
    assert box.log == ["test meter stopped", "launchctl print", command]
    assert box.serving == "installed" and swap.problem is None and box.said[1:] == []


def test_the_restore_runs_once_however_many_ways_it_is_reached(box):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    swap.restore()
    box.log.clear()
    swap.restore()
    assert box.log == []


@pytest.mark.parametrize("trouble, named", [
    ("installed_silent", "did not answer from its own books"),
    ("other_books", "did not answer from its own books"),
    ("gateway_down", "openshell status"),
    ("ports_held", "still held")])
def test_a_machine_not_put_back_fails_loudly_with_what_to_do_in_order(box, trouble, named):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    own = swap.start(box.temp / "meter0")
    if trouble == "installed_silent":
        box.comes_back = False
    elif trouble == "other_books":
        box.real = box.temp / "elsewhere"          # what answers is not the installed meter's books
        swap.w.real = box.real.with_name("real-books")
    elif trouble == "gateway_down":
        box.gateway_up = False
    else:
        own.stop = lambda: None                     # the test meter will not go
    swap.restore()
    assert swap.problem is not None and box.said[-1] == swap.problem
    assert "THE MACHINE WAS NOT PUT BACK" in swap.problem and named in swap.problem
    steps = [line.split(".", 1)[0].strip() for line in swap.problem.splitlines() if line[:4].strip()[:1].isdigit()]
    assert steps == ["1", "2", "3", "4", "5"] and str(box.temp / "meter0") in swap.problem


def test_a_test_meter_left_by_an_earlier_session_is_stopped_and_the_installed_one_put_back_first(box):
    left = box.temp / "pytest-3" / "meter1"
    left.mkdir(parents=True)
    (left / meter_swap.PID_FILE).write_text("777")
    box.serving, box.loaded, box.leftovers[777] = str(left), False, str(left)
    swap = meter_swap.Swap(box.world())
    swap.begin()
    assert box.log == ["hooked", "stop 777", "launchctl print", "launchctl bootstrap", "launchctl bootout"]
    assert any("left by an earlier session" in each and "777" in each for each in box.said)


def test_a_leftover_found_only_by_its_pid_file_is_stopped_too(box):
    left = box.temp / "pytest-2" / "meter0"
    left.mkdir(parents=True)
    (left / meter_swap.PID_FILE).write_text("778")
    box.pid_files = [left / meter_swap.PID_FILE]
    box.serving, box.leftovers[778] = str(left), str(left)
    box.loaded = False
    meter_swap.Swap(box.world()).begin()
    assert box.log[:2] == ["hooked", "stop 778"] and box.log[-1] == "launchctl bootout"


def test_a_stranger_on_the_meters_ports_with_no_pid_file_stops_the_session_before_anything_is_changed(box):
    box.serving = str(box.temp / "nobody-knows")
    with pytest.raises(meter_swap.SwapError, match="no pid file"):
        meter_swap.Swap(box.world()).begin()
    assert "launchctl bootout" not in box.log


def test_a_test_meters_books_are_only_ever_in_a_temporary_folder(box, tmp_path):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    for wrong in (tmp_path / "not-temp", box.real):
        with pytest.raises(meter_swap.SwapError, match="temporary folder"):
            swap.start(wrong)
    assert "test meter started" not in box.log


def test_a_test_meter_is_known_by_its_own_books_and_its_clock(box):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    swap.stop(swap.start(box.temp / "meter0"))
    assert box.log[-3:] == ["test meter started", "clock 0", "test meter stopped"]
    box.serving = "installed"                       # something else holds the ports
    with pytest.raises(meter_swap.SwapError, match="in place of the test meter"):
        swap.start(box.temp / "meter1")


def test_a_test_meter_that_ends_at_once_is_reported_at_once(box):
    swap = meter_swap.Swap(box.world())
    swap.begin()
    swap.w.launch = lambda state: _ended(box, state)
    with pytest.raises(meter_swap.SwapError, match="ended at once"):
        swap.start(box.temp / "meter0")


def _ended(box: Box, state: Path) -> Own:
    own = Own(box, state, starts=False)
    own.ended = True
    return own


OWN_PORTS = ("--grpc", "127.0.0.1:0", "--control", "127.0.0.1:0")   # never the registered ones
REPORTS = Path.home() / "Library" / "Logs" / "DiagnosticReports"


def crash_reports() -> set[str]:
    return {each.name for each in REPORTS.glob("Python-*.ips")} if REPORTS.is_dir() else set()


def up(state: Path) -> None:
    """Wait until the test meter has started its servers, as it says in its log."""
    import time
    deadline = time.monotonic() + 30
    while "airlock test meter: gateway side on port" not in (state / "meter.err.log").read_text():
        assert time.monotonic() < deadline, (state / "meter.err.log").read_text()
        time.sleep(0.2)


@pytest.mark.parametrize("way", ["stdin closed", "SIGTERM", "parent killed"])
def test_a_test_meter_ends_cleanly_however_it_is_stopped(tmp_path, way):
    """A Python that aborts at exit leaves a crash report on the owner's Mac for every test meter. It must end
    with status 0 or the signal it was sent, never SIGABRT, and leave no crash report."""
    import os
    import signal
    import subprocess
    import sys
    import time
    before = crash_reports()
    if way == "parent killed":
        parent = subprocess.Popen([sys.executable, "-c",
                                   "import sys, time; sys.path.insert(0, sys.argv[1]); import meter_swap; from pathlib import Path; "
                                   "own = meter_swap.OwnMeter(Path(sys.argv[2]), *sys.argv[3:]); print(own.pid, flush=True); "
                                   "time.sleep(600)", str(Path(__file__).parent), str(tmp_path), *OWN_PORTS],
                                  stdout=subprocess.PIPE, text=True)
        pid = int(parent.stdout.readline())
        up(tmp_path)
        parent.kill()
        parent.wait()
        deadline = time.monotonic() + 15
        while meter_swap._alive(pid):
            assert time.monotonic() < deadline, "the test meter outlived its parent"
            time.sleep(0.2)
    else:
        own = meter_swap.OwnMeter(tmp_path, *OWN_PORTS)
        try:
            up(tmp_path)
            if way == "stdin closed":
                own.proc.stdin.close()
            else:
                own.proc.send_signal(signal.SIGTERM)
            status = own.proc.wait(15)
        finally:
            own.stop()
        assert status in (0, -signal.SIGTERM), (status, (tmp_path / "meter.err.log").read_text())
        assert not (tmp_path / meter_swap.PID_FILE).exists()
    log = (tmp_path / "meter.err.log").read_text()
    assert "Fatal Python error" not in log and "_enter_buffered_busy" not in log, log
    time.sleep(3)                                    # the system writes a crash report a moment after the crash
    assert crash_reports() - before == set()
