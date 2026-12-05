import os
import signal
import subprocess
import time

from airlock_harness import procs


def test_the_group_is_killed_where_that_is_allowed():
    proc = subprocess.Popen(["sh", "-c", "sleep 60 & wait"], start_new_session=True)
    time.sleep(0.2)
    procs.kill_tree(proc)
    assert proc.returncode == -signal.SIGKILL


def test_the_process_is_still_killed_when_the_group_kill_is_refused(monkeypatch):
    def refuse(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", refuse)
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    started = time.monotonic()
    procs.kill_tree(proc)
    assert proc.returncode == -signal.SIGKILL
    assert time.monotonic() - started < 5


def test_a_process_that_has_already_ended_is_left_alone():
    proc = subprocess.Popen(["true"], start_new_session=True)
    proc.wait()
    procs.kill_tree(proc)
    assert proc.returncode == 0
