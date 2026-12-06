"""Ending a session's command from another thread, with real local processes standing in for openshell."""
import os
import threading
import time
from contextlib import ExitStack

import pytest

from airlock_sandbox import session


@pytest.fixture
def fake_openshell(tmp_path, monkeypatch):
    """An `openshell` that runs a long command for `exec` (sleep, in place of the worker) and records the STOP
    script when it is asked to run it."""
    stopped = tmp_path / "stopped"
    path = tmp_path / "bin" / "openshell"
    path.parent.mkdir()
    path.write_text(f'#!/bin/sh\ncase "$*" in *"kill -KILL"*) echo stop >> {stopped}; exit 0;; esac\n'
                    'echo started\nexec sleep 30\n')
    path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")
    return stopped


@pytest.mark.parametrize("streamed", [False, True], ids=["exec", "stream"])
def test_end_makes_a_run_on_another_thread_return_at_once_and_stops_the_command_in_the_sandbox(fake_openshell,
                                                                                               streamed):
    sb = session.WorkerSession("sb", ExitStack(), "")
    done: dict = {}

    def run():
        done["ran"] = sb.run(["agent"], timeout=60, on_line=(lambda line: None) if streamed else None)
        done["at"] = time.monotonic()

    worker = threading.Thread(target=run)
    worker.start()
    time.sleep(1)                       # the command is under way
    assert worker.is_alive()
    ended = time.monotonic()
    sb.end()
    worker.join(5)
    assert not worker.is_alive() and done["at"] - ended < 1
    assert done["ran"].exit_code != 0 and fake_openshell.read_text() == "stop\n"


def test_end_with_nothing_running_twice_and_on_a_lost_sandbox_never_raises(fake_openshell, monkeypatch, tmp_path):
    sb = session.WorkerSession("sb", ExitStack(), "")
    sb.end()
    sb.end()
    assert fake_openshell.read_text() == "stop\nstop\n"
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))   # openshell is gone too
    sb.end()


def test_end_gives_the_stop_script_its_own_limit(monkeypatch):
    seen = {}
    monkeypatch.setattr(session.openshell, "exec", lambda name, argv, *, timeout=600, **kw: seen.update(t=timeout))
    session.WorkerSession("sb", ExitStack(), "").end(timeout=3)
    assert seen["t"] == 3
