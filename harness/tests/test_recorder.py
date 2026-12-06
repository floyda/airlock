import os
import signal
import subprocess
import time
from pathlib import Path

from airlock_harness import recorder


def broker(tmp_path):
    (tmp_path / "work").mkdir(exist_ok=True)
    return recorder.Broker()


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
        deadline = time.monotonic() + 5
        while not held.calls("t") and time.monotonic() < deadline:
            time.sleep(0.05)
        started = time.monotonic()
        held.end_step()
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        assert held.calls("t") == [{"args": ["a"], "stdin": b"", "exit": None, "crashed": True}]
        assert time.monotonic() - started < 5
        # The twin's own path, which no other test's process has: the twin and its sleep went together.
        # A killed process stays listed for a moment, so the look is repeated for a second.
        gone = time.monotonic() + 1
        while (left := subprocess.run(["pgrep", "-f", str(twin)], capture_output=True).stdout) and time.monotonic() < gone:
            time.sleep(0.05)
        assert left == b""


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
