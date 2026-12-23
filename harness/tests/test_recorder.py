import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from airlock_harness import recorder


# This test's own process, as the step's program: a Popen as far as the broker looks, never reaped.
ME = SimpleNamespace(pid=os.getpid(), returncode=None)
REFUSED = b"twin call refused: the harness answers only the step's program and the processes under it\n"
LINUX = sys.platform.startswith("linux")


@pytest.fixture(autouse=True)
def this_process_may_stand_in_for_the_program(monkeypatch):
    """ME is not the harness's child, so waitid cannot be asked about it: it counts as alive. Every other program
    is a real child, checked as the runner's is."""
    alive = recorder._Program.alive
    monkeypatch.setattr(recorder._Program, "alive", lambda self: self.pid == os.getpid() or alive(self))


@contextlib.contextmanager
def broker(tmp_path):
    """A broker with a step open whose program is this test's own process, so the stand-ins it starts may call."""
    (tmp_path / "work").mkdir(exist_ok=True)
    with recorder.Broker() as held:
        held.begin_step()
        held.program_started(ME)
        yield held


def test_the_stand_in_passes_the_call_through_and_records_it(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", '#!/bin/sh\nread line\necho "$1:$line:$SETTING"\necho oops >&2\nexit 3\n')
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {"SETTING": "on"})
        proc = subprocess.run([stand_in, "a"], input=b"in\n", capture_output=True)
        assert (proc.returncode, proc.stdout, proc.stderr) == (3, b"a:in:on\n", b"oops\n")
        assert held.calls("t") == [{"args": ["a"], "stdin": b"in\n", "exit": 3, "crashed": False}]


def test_calls_are_kept_in_order_and_none_is_an_empty_list(tmp_path, write_exec):
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", write_exec(tmp_path / "twin", "#!/bin/sh\ntrue\n"), {})
        assert held.calls("t") == []
        for arg in ("one", "two"):
            subprocess.run([stand_in, arg], check=True, input=b"")
        assert [call["args"] for call in held.calls("t")] == [["one"], ["two"]]


def test_a_twin_that_exits_70_or_cannot_start_has_crashed(tmp_path, write_exec):
    broken = write_exec(tmp_path / "broken", "#!/bin/sh\nexit 70\n")
    with broker(tmp_path) as held:
        for name, twin in (("a", broken), ("b", tmp_path / "does-not-exist")):
            stand_in = held.install(tmp_path / "twins", name, twin, {})
            assert subprocess.run([stand_in], input=b"").returncode == 70
            assert held.calls(name)[0]["crashed"] is True


def test_the_callers_environment_does_not_reach_the_twin_or_the_stand_in(tmp_path, write_exec):
    """A sealed program chooses the stand-in's environment. None of it may steer the twin, which runs unsealed."""
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "json.py").write_text("raise SystemExit(99)\n")
    twin = write_exec(tmp_path / "twin", '#!/bin/sh\necho "${LD_PRELOAD:-none}:${EVIL:-none}:$SETTING"\n')
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {"SETTING": "kept"})
        for env in ({"PYTHONPATH": str(planted)}, {"PYTHONHOME": str(tmp_path / "nowhere")},
                    {"LD_PRELOAD": "/tmp/evil.so", "EVIL": "1"}):
            proc = subprocess.run([stand_in], input=b"", capture_output=True, env={"PATH": "/usr/bin:/bin", **env})
            assert (proc.returncode, proc.stdout) == (0, b"none:none:kept\n"), proc.stderr


def test_a_call_whose_twin_is_still_running_at_the_end_of_the_step_never_finished(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\nsleep 30\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        proc = subprocess.Popen([stand_in, "a"], stdin=subprocess.PIPE, start_new_session=True)
        proc.stdin.close()
        # Each wait is on its condition, with a limit well inside the twin's 30 seconds of sleep but far from tight:
        # a slow machine waits longer, and only a step that waited for the twin could run past it.
        deadline = time.monotonic() + 20
        while not held.calls("t") and time.monotonic() < deadline:
            time.sleep(0.05)
        started = time.monotonic()
        held.end_step()
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        assert held.calls("t") == [{"args": ["a"], "stdin": b"", "exit": None, "crashed": True}]
        assert time.monotonic() - started < 20
        # The twin's own path, which no other test's process has: the twin and its sleep went together.
        # A killed process stays listed for a moment, so the look is repeated until it is gone.
        gone = time.monotonic() + 20
        while (left := subprocess.run(["pgrep", "-f", str(twin)], capture_output=True).stdout) and time.monotonic() < gone:
            time.sleep(0.05)
        assert left == b""


def test_a_twin_about_to_start_when_its_step_ends_does_not_outlive_the_step(tmp_path, write_exec, monkeypatch):
    """The call is on record before its twin starts. A step that ends just then must not miss the twin: here the
    start is held back until the step has ended, or for a second when the end of the step waits for the start."""
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\nsleep 30\n")
    popen, starting, step_over, started = subprocess.Popen, threading.Event(), threading.Event(), []

    def held_back(argv, *args, **kwargs):
        if argv[0] != str(twin):
            return popen(argv, *args, **kwargs)
        starting.set()
        step_over.wait(1)
        started.append(popen(argv, *args, **kwargs))
        return started[-1]

    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        monkeypatch.setattr(recorder.subprocess, "Popen", held_back)
        caller = popen([stand_in, "a"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert starting.wait(20)
            held.end_step()
            left = [proc for proc in started if proc.poll() is None]
            step_over.set()
            caller.wait(20)   # answered or cut off: the broker is done with the call
            left += [proc for proc in started if proc.poll() is None]
        finally:
            step_over.set()
            caller.kill()
            caller.wait()
            for proc in started:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
        assert started and left == []
        assert held.calls("t") == [{"args": ["a"], "stdin": b"", "exit": None, "crashed": True}]


def test_a_call_whose_step_ends_before_its_twin_starts_never_starts_it(tmp_path, write_exec):
    ran = tmp_path / "ran"
    twin = write_exec(tmp_path / "twin", f"#!/bin/sh\ntouch {ran}\n")
    with broker(tmp_path) as held:
        call = {"args": [], "stdin": b"", "exit": None, "crashed": True, "step": held._step}
        held.end_step()
        assert held._run(twin, {}, [], b"", call) == (70, b"", b"")
        assert not ran.exists() and call["exit"] is None


def test_a_caller_that_goes_away_or_sends_rubbish_does_not_stop_the_broker(tmp_path, write_exec):
    import socket
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\necho ok\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        for payload in (b"", b"not json\n", b'{"twin": "no-such-twin", "args": [], "stdin": ""}\n', b'{"twin": 7}\n'):
            raw = socket.socket(socket.AF_UNIX)
            raw.connect(held.address)
            raw.sendall(payload)
            raw.close()
        assert subprocess.run([stand_in], input=b"", capture_output=True).stdout == b"ok\n"
        assert len(held.calls("t")) == 1


def test_an_argument_holding_a_nul_is_a_recorded_failed_call_and_the_broker_goes_on(tmp_path, write_exec):
    import base64
    import json
    import socket
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\necho ok\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        raw = socket.socket(socket.AF_UNIX)
        raw.connect(held.address)
        raw.sendall(json.dumps({"twin": "t", "args": ["a\0b"], "stdin": base64.b64encode(b"").decode()}).encode() + b"\n")
        answer = json.loads(raw.makefile("rb").readline())
        raw.close()
        assert answer["exit"] == 70
        assert held.calls("t") == [{"args": ["a\0b"], "stdin": b"", "exit": 70, "crashed": True}]
        assert subprocess.run([stand_in], input=b"", capture_output=True).stdout == b"ok\n"


def test_nothing_the_program_can_write_holds_the_call_log(tmp_path, write_exec):
    with broker(tmp_path) as held:
        held.install(tmp_path / "twins", "t", write_exec(tmp_path / "twin", "#!/bin/sh\ntrue\n"), {})
        subprocess.run([tmp_path / "twins" / "t"], input=b"", check=True)
        names = sorted(p.name for p in (tmp_path / "twins").iterdir())
    assert names == [".t.py", "t"] and list((tmp_path / "work").iterdir()) == []


def test_a_twin_ended_by_a_signal_has_crashed(tmp_path, write_exec):
    """A sealed program can still signal a twin (check 1). A twin ended that way is a fault, never an answer."""
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\nkill -9 $$\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        assert subprocess.run([stand_in], input=b"").returncode != 0
        assert held.calls("t")[0]["crashed"] is True


def test_a_twin_runs_in_a_folder_of_its_own_that_goes_with_the_broker(tmp_path, write_exec):
    """Twins are not sealed. Their working folder is one the program cannot reach, so a relative path in a twin
    never meets a link the program planted."""
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\npwd\nls -ld . | cut -c1-10\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {})
        said = subprocess.run([stand_in], input=b"", capture_output=True).stdout.decode().splitlines()
    folder = Path(said[0])
    assert said[1] == "drwx------" and not folder.resolve().is_relative_to(tmp_path.resolve()) and not folder.exists()


def until(check, limit=10):
    deadline = time.monotonic() + limit
    while not check() and time.monotonic() < deadline:
        time.sleep(0.05)
    return check()


@pytest.fixture
def marked(tmp_path, write_exec):
    """A twin that leaves a mark when it runs, and a broker with a step open whose program is not yet named."""
    mark = tmp_path / "ran"
    twin = write_exec(tmp_path / "twin", '#!/bin/sh\necho ok\necho "$1" >> "$MARK"\n')
    with recorder.Broker() as held:
        stand_in = held.install(tmp_path / "twins", "t", twin, {"MARK": str(mark)})
        yield held, stand_in, mark


def start_program(held, *argv):
    """As the runner starts a step's program: the step is opened first, the program named once it has started."""
    held.begin_step()
    proc = subprocess.Popen([str(each) for each in argv], stdin=subprocess.DEVNULL, start_new_session=True)
    held.program_started(proc)
    return proc


def test_the_steps_program_and_its_grandchild_are_answered(marked, write_exec, tmp_path):
    held, stand_in, mark = marked
    program = write_exec(tmp_path / "program", '#!/bin/sh\n"$1" own </dev/null\n'
                                                'sh -c \'"$0" grandchild </dev/null; true\' "$1"\necho end\n')
    assert start_program(held, program, stand_in).wait(timeout=20) == 0
    assert [call["args"] for call in held.calls("t")] == [["own"], ["grandchild"]]
    assert held.refused_in_step == 0 and mark.read_text() == "own\ngrandchild\n"


def test_a_process_started_before_the_step_is_refused_and_its_twin_never_runs(marked, tmp_path):
    held, stand_in, mark = marked
    leftover = subprocess.Popen(["sh", "-c", 'sleep 1; "$0" late </dev/null; echo "$?" > "$1"', stand_in,
                                 tmp_path / "status"], start_new_session=True)
    program = start_program(held, "sleep", "30")
    try:
        assert leftover.wait(timeout=20) == 0
        assert held.calls("t") == [] and held.refused_in_step == 1 and not mark.exists()
        assert (tmp_path / "status").read_text() == "70\n"      # the caller got no answer
    finally:
        program.kill()
        program.wait()
        held.end_step()


def test_a_child_the_program_double_forked_is_refused(marked, write_exec, tmp_path):
    """A daemon is no longer the program's descendant once its parent has gone, whichever step it is in."""
    held, stand_in, mark = marked
    program = write_exec(tmp_path / "program", '#!/bin/sh\n( (sleep 1; "$1" daemon </dev/null) & )\nsleep 3\n')
    assert start_program(held, program, stand_in).wait(timeout=20) == 0
    assert until(lambda: held.refused_in_step == 1)
    assert held.calls("t") == [] and not mark.exists()


def test_with_no_step_open_every_call_is_refused_and_the_stand_in_says_so_in_one_line(marked):
    held, stand_in, mark = marked
    refused = subprocess.run([stand_in], input=b"", capture_output=True, timeout=20)
    assert (refused.returncode, refused.stdout, refused.stderr) == (70, b"", REFUSED)
    assert held.calls("t") == [] and not mark.exists()


def test_a_call_made_before_the_program_is_named_waits_for_it(marked):
    """The program can call before Popen has returned its pid to the runner: that call is checked once it has."""
    held, stand_in, mark = marked
    held.begin_step()
    answered = []
    caller = threading.Thread(target=lambda: answered.append(
        subprocess.run([stand_in, "early"], input=b"", capture_output=True, timeout=20).stdout))
    caller.start()
    time.sleep(1)
    assert held.calls("t") == []
    held.program_started(ME)
    caller.join()
    assert answered == [b"ok\n"] and [call["args"] for call in held.calls("t")] == [["early"]]


def test_the_program_is_forgotten_when_its_step_ends(marked):
    held, stand_in, mark = marked
    held.begin_step()
    held.program_started(ME)
    assert subprocess.run([stand_in, "in"], input=b"", timeout=20).returncode == 0
    held.end_step()
    assert subprocess.run([stand_in, "after"], input=b"", timeout=20).returncode == 70
    assert [call["args"] for call in held.calls("t")] == [["in"]] and held.refused_in_step == 1


def test_a_caller_that_cannot_be_followed_is_refused_and_is_no_fault_of_the_harness(marked, monkeypatch):
    """A caller gone before its check, or one whose parent cannot be read, is refused. Only when the harness
    cannot read its own process does it say it could not check."""
    held, stand_in, mark = marked
    parent = recorder._parent

    def only_mine(pid):
        if pid != os.getpid():
            raise PermissionError(13, "hidden")
        return parent(pid)

    monkeypatch.setattr(recorder, "_parent", only_mine)
    held.begin_step()
    held.program_started(ME)
    assert subprocess.run([stand_in], input=b"", timeout=20).returncode == 70
    assert held.calls("t") == [] and held.refused_in_step == 1 and held.unchecked is False


@pytest.mark.parametrize("broken", ["_parent", "_peer"])
def test_when_the_harness_cannot_check_callers_it_says_so(marked, monkeypatch, broken):
    """/proc hidden or unreadable, or a socket that does not name its peer: refused, and marked for the runner."""
    held, stand_in, mark = marked

    def fails(*_):
        raise FileNotFoundError(2, "no /proc")

    monkeypatch.setattr(recorder, broken, fails)
    held.begin_step()
    held.program_started(ME)
    assert subprocess.run([stand_in], input=b"", timeout=20).returncode == 70
    assert held.calls("t") == [] and held.unchecked is True and not mark.exists()
    held.begin_step()
    assert held.unchecked is False and held.refused_in_step == 0


@pytest.mark.parametrize("stat, parent", [
    (b"42 (sh) S 7 42 42 0 -1", 7),
    (b"42 (a b) S 8 42 42 0 -1", 8),
    (b"42 (x) S 1 (y) R 9 42) S 10 42 42 0 -1", 10),      # a command name holding ") " and digits
])
def test_the_parent_is_read_after_the_last_bracket_of_the_stat_line(stat, parent):
    assert recorder._ppid(stat) == parent


@pytest.mark.skipif(LINUX, reason="on Linux the caller is checked while it still runs, and is under the "
                    "program, so it is let in and sends nothing; only a Mac forgets its pid first")
def test_a_caller_that_connects_and_goes_at_once_is_refused_and_is_no_fault_of_the_harness(marked):
    """Its pid may be unreadable by then (a Mac's socket forgets it), but the harness can still check callers."""
    held, stand_in, mark = marked
    held.begin_step()
    held.program_started(ME)
    gone = f"import socket; s = socket.socket(socket.AF_UNIX); s.connect({held.address!r}); s.close()"
    subprocess.run([sys.executable, "-c", gone], check=True, timeout=20)
    assert until(lambda: held.refused_in_step == 1)
    assert held.unchecked is False and held.calls("t") == []


def test_a_caller_that_has_gone_by_the_time_it_is_checked_is_refused(marked):
    """It connected and sent its call while the program was starting, then exited: whatever now has its pid is
    not it."""
    held, stand_in, mark = marked
    held.begin_step()
    send = (f"import socket; s = socket.socket(socket.AF_UNIX); s.connect({held.address!r}); "
            "s.sendall(b'{\"twin\": \"t\", \"args\": [], \"stdin\": \"\"}\\n')")
    subprocess.run([sys.executable, "-c", send], check=True, timeout=20)
    held.program_started(ME)
    assert until(lambda: held.refused_in_step == 1)
    assert held.unchecked is False and held.calls("t") == [] and not mark.exists()


def test_once_the_program_is_reaped_no_walk_reaches_it(marked, monkeypatch):
    """As if a caller's chain led to the program's pid after the program had gone: a pid reused, or a walk read
    while the program ended. The registration holds only while the program is not reaped."""
    held, stand_in, mark = marked
    program = start_program(held, "sleep", "2")
    parent = recorder._parent
    monkeypatch.setattr(recorder, "_parent", lambda pid: parent(pid) if pid == os.getpid() else program.pid)
    assert subprocess.run([stand_in, "live"], input=b"", timeout=20).returncode == 0
    program.wait()
    assert subprocess.run([stand_in, "reaped"], input=b"", timeout=20).returncode == 70
    assert [call["args"] for call in held.calls("t")] == [["live"]] and held.refused_in_step == 1
    held.end_step()


def test_the_check_walks_up_reads_the_chain_again_down_and_then_asks_whether_both_ends_live(monkeypatch):
    """The order the proof needs: each link read again while the one below it is known to be that process's
    child, and the ends checked last, so a live end vouches for every read before it."""
    read = []
    parents = {5: 4, 4: 3, 3: 2}
    monkeypatch.setattr(recorder, "_parent", lambda pid: read.append(pid) or parents[pid])
    peer = SimpleNamespace(pid=5, alive=lambda: read.append("peer") or True)
    program = SimpleNamespace(pid=2, alive=lambda: read.append("program") or True)
    assert recorder._allowed(peer, program) is True
    assert read == [5, 4, 3, 3, 4, 5, "peer", "program"]


@pytest.mark.parametrize("change", ["a link moved", "the caller ended", "the program ended"])
def test_a_chain_that_changes_or_an_end_that_has_gone_is_refused(monkeypatch, change):
    reads = iter([4, 3, 2, 99 if change == "a link moved" else 2, 3, 4])
    monkeypatch.setattr(recorder, "_parent", lambda pid: next(reads))
    peer = SimpleNamespace(pid=5, alive=lambda: change != "the caller ended")
    program = SimpleNamespace(pid=2, alive=lambda: change != "the program ended")
    assert recorder._allowed(peer, program) is False


def test_a_broker_with_no_thread_to_spare_says_it_could_not_check(marked, monkeypatch):
    """Threads used up (by a process left running, say): the step is an error, never a pass and never a hang."""
    held, stand_in, mark = marked
    held.begin_step()
    held.program_started(ME)

    def no_thread(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(recorder.threading.Thread, "start", no_thread)
    assert subprocess.run([stand_in], input=b"", timeout=20).returncode == 70
    assert held.unchecked is True and held.calls("t") == []


@pytest.mark.parametrize("linux", [True, False], ids=["linux-shaped", "as-is"])
def test_the_program_is_held_without_pidfd_open_which_the_sandbox_refuses(monkeypatch, linux):
    """The sandbox's seccomp filter answers pidfd_open with ENOSYS. The program is the harness's child, and needs
    no pidfd: it is alive until it ends, and never once it has been reaped."""
    def enosys(*_):
        raise OSError(38, "Function not implemented")

    monkeypatch.setattr(os, "pidfd_open", enosys, raising=False)
    if not linux:
        assert recorder._can_check() is True
    monkeypatch.setattr(recorder, "LINUX", linux)
    proc = subprocess.Popen(["sleep", "0.5"])
    program = recorder._Program(proc)
    assert program.alive() is True
    os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)    # ended, not yet reaped
    assert program.alive() is False
    proc.wait()
    assert program.alive() is False


# The pidfd path runs only on Linux (6.5 or later). These run with the sandbox suite, inside a test sandbox.
linux_only = pytest.mark.skipif(not LINUX, reason="pidfds are Linux's")


@pytest.mark.sandbox
@linux_only
def test_on_linux_a_caller_is_held_by_its_pidfd():
    """The peer is named by a pidfd taken from the socket: it names the process that connected, and says when
    that process has gone, whatever has its pid since."""
    import tempfile
    folder = Path(tempfile.mkdtemp(dir="/tmp")) / "s"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(folder))
    server.listen(1)
    caller = subprocess.Popen([sys.executable, "-c", f"import socket, time; s = socket.socket(socket.AF_UNIX); "
                               f"s.connect({str(folder)!r}); time.sleep(1)"])
    conn, _ = server.accept()
    peer = recorder._peer(conn)
    try:
        assert peer.pid == caller.pid and peer.alive()
        caller.wait()
        assert not peer.alive()
    finally:
        peer.close()
        conn.close()
        server.close()


@pytest.mark.sandbox
@linux_only
def test_on_linux_a_program_that_has_ended_unreaped_is_reached_by_no_walk(marked, monkeypatch):
    """waitid says it has ended before anything reaps it, so even a walk that reaches its pid is refused."""
    held, stand_in, mark = marked
    program = start_program(held, "true")
    parent = recorder._parent
    monkeypatch.setattr(recorder, "_parent", lambda pid: parent(pid) if pid == os.getpid() else program.pid)
    os.waitid(os.P_PID, program.pid, os.WEXITED | os.WNOWAIT)   # ended, and still unreaped
    assert program.returncode is None
    assert subprocess.run([stand_in], input=b"", timeout=20).returncode == 70
    assert held.calls("t") == [] and held.refused_in_step == 1 and held.unchecked is False
    program.wait()
    held.end_step()


@pytest.mark.sandbox
@linux_only
def test_on_linux_the_harness_can_check_callers():
    """SO_PEERPIDFD and waitid work here (pidfd_open is not needed, and the sandbox refuses it); without them
    every step would be an error."""
    assert recorder._can_check() is True


def test_a_broker_leaves_no_thread_behind_when_its_scenario_ends():
    before = set(threading.enumerate())
    for _ in range(50):
        with recorder.Broker():
            pass
    assert [t for t in threading.enumerate() if t not in before and t.is_alive()] == []


@pytest.mark.skipif(not LINUX, reason="open files are counted in /proc")
def test_many_scenarios_in_a_row_leave_no_file_open():
    # A run of more than 1,024 scenarios once used up the test sandbox's open files.
    with recorder.Broker():
        pass
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(1100):
        with recorder.Broker():
            pass
    assert len(os.listdir("/proc/self/fd")) <= before
    assert threading.active_count() < 50


def test_a_broker_that_ends_while_a_caller_waits_still_ends(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\nsleep 30\n")
    with broker(tmp_path) as held:
        stand_in = held.install(tmp_path / "twins", "names", twin, {})
        caller = subprocess.Popen([str(stand_in)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        time.sleep(0.5)
        started = time.monotonic()
    assert time.monotonic() - started < 15
    caller.wait(timeout=15)
    assert not held._thread.is_alive()
