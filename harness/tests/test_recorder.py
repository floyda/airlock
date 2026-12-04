import subprocess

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
