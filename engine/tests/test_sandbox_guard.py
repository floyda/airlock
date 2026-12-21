"""Area 1 with no meter, through real sandboxes: a worker that overspends, one whose sandbox dies under it, and
one left behind by a killed engine. Scripted stand-ins only; no model is called."""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from airlock_sandbox import openshell, session

from airlock_engine import control
from engine_helpers import git, stubs_have_passed
from test_sandbox_engine import LANES, TOY, Started, events, leftovers, started, wait_for, worker_at_work  # noqa: F401

pytestmark = pytest.mark.sandbox

SCRIPTED = Path(__file__).parent / "scripted"


def rogue_project(tmp_path: Path, do: str, *, extra: tuple[str, ...] = (), lane=None) -> Path:
    """A project whose lane runs the rogue stand-in in place of Claude Code. Its repo is the toy's, unwritten."""
    root, seed = tmp_path / "project", tmp_path / "seed"
    (root / "tickets").mkdir(parents=True)
    (seed / "src").mkdir(parents=True)
    (seed / ".scripted").mkdir()
    shutil.copy(TOY / "product" / "build.sh", seed / "build.sh")
    shutil.copytree(TOY / "spec", seed / "spec")
    shutil.copytree(TOY / "spec", root / "spec")   # the host's, which the worker is handed
    (seed / "src" / "convert.py").write_text("# to be written\n")
    for name in ("rogue.py", "attack.py"):
        shutil.copy(SCRIPTED / name, seed / ".scripted" / name)
    shutil.copy(TOY / "product" / "src" / "convert.py", seed / ".scripted" / "right.py")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "seed@example.invalid"],
                 ["config", "user.name", "seed"], ["add", "-A"], ["commit", "-q", "-m", "skeleton"]):
        git(seed, *args)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(root / "origin.git")], check=True)
    program = ["python3", "/sandbox/repo/.scripted/rogue.py", "--do", do, *extra]
    text = LANES.format(holdouts=TOY / "holdouts", program=json.dumps(program))
    (root / "lanes.yaml").write_text(lane(text) if lane else text)
    (root / "tickets" / "T-001.md").write_text(
        "---\nid: T-001\ntitle: Write convert\ngate: [AC-01, AC-02, AC-03, AC-04, AC-05, AC-06]\n---\n"
        "Write the `convert` program described in `spec/SPEC.md`.\n")
    stubs_have_passed(root, TOY / "holdouts")   # for a run started as a process of its own
    return root


def worker_ends(project: Path) -> list[tuple]:
    return [(e.body["signal"], e.body.get("ended_by"), e.body["cost_usd"], e.body["duration_s"])
            for e in events(project) if e.kind == "stage_finished" and e.body["stage"] == "implement"]


def test_a_worker_that_keeps_spending_is_stopped_at_the_tickets_budget(tmp_path, started):
    project = rogue_project(tmp_path, "spend")
    started.projects.append(project)
    began = time.monotonic()
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "failed", "over_budget: ticket_usd")
    ((signal, ended_by, cost, _),) = worker_ends(project)
    # Twenty cents a line against a two-dollar budget: stopped on the line that reached it, give or take one.
    assert (signal, ended_by) == (None, "budget") and 2.0 <= cost <= 2.45
    assert time.monotonic() - began < 180
    (fault,) = [e.body for e in events(project) if e.kind == "fault"]
    assert (fault["kind"], fault["response"]) == ("over_budget", "fail")
    assert leftovers(project) == set()


def test_a_worker_whose_sandbox_dies_under_it_is_stopped_by_the_health_check_within_a_minute(tmp_path, started):
    project = rogue_project(tmp_path, "killmain")
    started.projects.append(project)
    run_id, result, reason = control.start(project / "lanes.yaml", "toy")
    # Every fresh worker does the same, so the run stops for a person after its two restarts.
    assert result == "stopped" and reason.startswith("worker_lost")
    ends = worker_ends(project)
    assert [each[:2] for each in ends] == [(None, "health")] * 3
    assert all(duration < 75 for *_, duration in ends)
    assert leftovers(project) == set()


def test_a_worker_left_by_a_killed_engine_is_ended_within_two_minutes_and_swept_by_the_next_run(tmp_path, started):
    first = rogue_project(tmp_path / "a", "hang")
    second = rogue_project(tmp_path / "b", "right")
    started.projects += [first, second]
    airlock = [sys.executable, "-m", "airlock_engine.cli"]
    proc = subprocess.Popen([*airlock, "run", "--lanes", str(first / "lanes.yaml"), "--lane", "toy", "--once", "--quiet"])
    started.processes.append(proc)
    try:
        name = worker_at_work(first)
    finally:
        proc.kill()
        proc.wait()
    killed = time.monotonic()

    def worker_gone() -> bool:
        return openshell.exec(name, ["pgrep", "-f", "rogue.py"], timeout=30).stdout.strip() == b""

    wait_for(worker_gone, seconds=session.STALE_AFTER_S + 30)
    assert time.monotonic() - killed < session.STALE_AFTER_S + 30
    assert openshell.exec(name, ["test", "-e", session.STALE], timeout=30).returncode == 0
    assert name in openshell.names()                    # the sandbox itself waits for a sweep
    done = subprocess.run([*airlock, "run", "--lanes", str(second / "lanes.yaml"), "--lane", "toy", "--once", "--quiet"],
                          capture_output=True, text=True, timeout=1500)
    assert done.returncode == 0 and done.stdout == "T-001-1: passed\n", done.stderr
    (swept,) = [e.body for e in events(second) if e.kind == "swept"]
    assert name in swept["deleted"] and name not in openshell.names()
    assert leftovers(first) == set() and leftovers(second) == set()
