import os
import signal
import subprocess
import time

from airlock_harness import recorder


def test_the_stand_in_passes_the_call_through_and_records_it(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", '#!/bin/sh\nread line\necho "$1:$line:$SETTING"\nexit 3\n')
    stand_in = recorder.install(tmp_path / "twins", "t", twin, {"SETTING": "on"})
    proc = subprocess.run([stand_in, "a"], input=b"in\n", capture_output=True)
    assert (proc.returncode, proc.stdout) == (3, b"a:in:on\n")
    assert recorder.calls(tmp_path / "twins", "t") == [
        {"args": ["a"], "stdin": b"in\n", "exit": 3, "crashed": False}
    ]


def test_calls_are_kept_in_order(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\ntrue\n")
    stand_in = recorder.install(tmp_path / "twins", "t", twin, {})
    for arg in ("one", "two"):
        subprocess.run([stand_in, arg], check=True, input=b"")
    assert [call["args"] for call in recorder.calls(tmp_path / "twins", "t")] == [["one"], ["two"]]


def test_no_calls_is_an_empty_list(tmp_path, write_exec):
    recorder.install(tmp_path / "twins", "t", write_exec(tmp_path / "twin", "#!/bin/sh\n"), {})
    assert recorder.calls(tmp_path / "twins", "t") == []


def test_a_twin_that_exits_70_or_cannot_start_has_crashed(tmp_path, write_exec):
    broken = write_exec(tmp_path / "broken", "#!/bin/sh\nexit 70\n")
    for name, twin in (("a", broken), ("b", tmp_path / "does-not-exist")):
        stand_in = recorder.install(tmp_path / "twins", name, twin, {})
        assert subprocess.run([stand_in], input=b"").returncode == 70
        assert recorder.calls(tmp_path / "twins", name)[0]["crashed"] is True


def test_the_program_python_settings_do_not_reach_the_stand_in(tmp_path, write_exec):
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / "json.py").write_text("raise SystemExit(99)\n")
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\necho ok\n")
    stand_in = recorder.install(tmp_path / "twins", "t", twin, {})
    for env in ({"PYTHONPATH": str(planted)}, {"PYTHONHOME": str(tmp_path / "nowhere")}):
        proc = subprocess.run([stand_in], input=b"", capture_output=True, env={"PATH": "/usr/bin:/bin", **env})
        assert (proc.returncode, proc.stdout) == (0, b"ok\n"), proc.stderr
    assert len(recorder.calls(tmp_path / "twins", "t")) == 2


def test_twin_names_cannot_shadow_modules_or_logs(tmp_path, write_exec):
    twins = tmp_path / "with space's" / "twins"
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\necho \"$0\"\n")
    for name in ("t", "json.py", "base64.py", "t.calls.jsonl"):
        recorder.install(twins, name, twin, {})
    for name in ("t", "json.py", "t.calls.jsonl"):
        proc = subprocess.run([twins / name, name], input=b"", capture_output=True)
        assert proc.returncode == 0, proc.stderr
    assert [c["args"] for c in recorder.calls(twins, "t")] == [["t"]]
    assert [c["args"] for c in recorder.calls(twins, "t.calls.jsonl")] == [["t.calls.jsonl"]]


def test_a_call_that_never_finished_has_crashed(tmp_path, write_exec):
    twin = write_exec(tmp_path / "twin", "#!/bin/sh\nsleep 30\n")
    stand_in = recorder.install(tmp_path / "twins", "t", twin, {})
    proc = subprocess.Popen([stand_in, "a"], stdin=subprocess.PIPE, start_new_session=True)
    proc.stdin.close()
    deadline = time.monotonic() + 5
    while not recorder.calls(tmp_path / "twins", "t") and time.monotonic() < deadline:
        time.sleep(0.05)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    assert recorder.calls(tmp_path / "twins", "t") == [{"args": ["a"], "stdin": b"", "exit": None, "crashed": True}]
