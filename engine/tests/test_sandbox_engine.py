"""Done-when 2 and 3: the whole loop through real sandboxes, with a scripted worker and no model."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from airlock_sandbox import openshell

from airlock_engine import contract, control, crossing, lanes, report, tickets, watch
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from engine_helpers import git, stubs_have_passed

pytestmark = pytest.mark.sandbox

TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"
SCRIPTED = Path(__file__).parent / "scripted" / "worker.py"

LANES = """\
version: 1
lanes:
  toy:
    repo:       {{forge: local, name: origin.git, base: main}}
    commit:     {{name: airlock worker, email: worker@example.invalid}}
    spec:       spec
    holdouts:   {holdouts}
    build:      {{command: "sh build.sh", built_dir: out}}
    tickets:    tickets
    budgets:    {{iterations: 3, ticket_usd: 2.00, stage_minutes: 10}}
    graph:      default
graphs:
  default:
    - {{stage: intake, stop_on: [refused]}}
    - {{stage: prepare}}
    - loop: build
      max: iterations
      body:
        - {{stage: implement, program: {program}, session: continue}}
        - {{stage: collect,  repeat_on: [no_commit]}}
        - {{stage: validate, repeat_on: [build_failed]}}
        - {{stage: filter,   stop_on: [untestable]}}
      until: {{filter: passed}}
    - choice: build
      converged: [{{stage: deliver}}]
      exhausted: [{{fail: attempts_exhausted}}]
"""


def scripted_project(tmp_path: Path, *, slow: int = 0) -> Path:
    """A project whose repo carries the scripted worker, and whose lane runs it in place of Claude Code."""
    root, seed = tmp_path / "project", tmp_path / "seed"
    (root / "tickets").mkdir(parents=True)
    (seed / "src").mkdir(parents=True)
    (seed / ".scripted").mkdir()
    shutil.copy(TOY / "product" / "build.sh", seed / "build.sh")
    shutil.copytree(TOY / "spec", seed / "spec")
    shutil.copytree(TOY / "spec", root / "spec")   # the host's, which the worker is handed
    (seed / "src" / "convert.py").write_text("# to be written\n")
    shutil.copy(SCRIPTED, seed / ".scripted" / "worker.py")
    shutil.copy(TOY / "product" / "src" / "convert.py", seed / ".scripted" / "right.py")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "seed@example.invalid"],
                 ["config", "user.name", "seed"], ["add", "-A"], ["commit", "-q", "-m", "skeleton"]):
        git(seed, *args)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(root / "origin.git")], check=True)
    program = ["python3", "/sandbox/repo/.scripted/worker.py"] + (["--slow", str(slow)] if slow else [])
    (root / "lanes.yaml").write_text(LANES.format(holdouts=TOY / "holdouts", program=json.dumps(program)))
    (root / "tickets" / "T-001.md").write_text(
        "---\nid: T-001\ntitle: Write convert\ngate: [AC-01, AC-02, AC-03, AC-04, AC-05, AC-06]\n---\n"
        "Write the `convert` program described in `spec/SPEC.md`.\n")
    stubs_have_passed(root, TOY / "holdouts")   # for a run started as a process of its own
    return root


def events(project: Path, run_id: str = "T-001-1"):
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def wait_for(found, seconds: int = 300):
    """Poll until found() gives something true, and return it. A timeout says what last went wrong in found()."""
    deadline = time.monotonic() + seconds
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if got := found():
                return got
        except Exception as exc:
            last = exc
        time.sleep(1)
    raise AssertionError(f"waited {seconds} s; last error: {last!r}")


def worker_at_work(project: Path) -> str:
    """Wait until a worker has printed its first line; return its sandbox's name."""
    def look():
        log = events(project)
        started = [e for e in log if e.kind == "stage_started" and e.body.get("trajectory")]
        names = [e.body["name"] for e in log if e.kind == "sandbox_started" and e.body["role"] == "worker"]
        file = project / ".airlock" / "runs" / "T-001-1" / started[-1].body["trajectory"]
        return names[-1] if names and file.read_text().strip() else None
    return wait_for(look)


def recorded(project: Path) -> list[str]:
    """Every sandbox the project's runs recorded starting, in order."""
    if not (project / ".airlock" / "ledger.db").is_file():
        return []
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return [e.body["name"] for run in ledger.runs() for e in ledger.events(run.run_id)
                if e.kind == "sandbox_started"]
    finally:
        ledger.close()


def leftovers(project: Path) -> set[str]:
    """This run's sandboxes that the gateway still lists."""
    return set(recorded(project)) & openshell.names()


def pull_requests(project: Path) -> list[dict]:
    return json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())


class Started:
    """What a test set going: the project, engine processes and run threads. Cleared up however the test ends."""

    def __init__(self) -> None:
        self.projects: list[Path] = []
        self.processes: list[subprocess.Popen] = []
        self.threads: list[threading.Thread] = []

    def clear_up(self) -> None:
        for proc in self.processes:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        # A run in a thread cannot be stopped from outside; deleting its sandboxes makes it fault and end.
        for _ in range(10):
            for project in self.projects:
                for name in leftovers(project):
                    openshell.delete(name)
            for thread in self.threads:
                thread.join(60)
            if not any(thread.is_alive() for thread in self.threads):
                break
        for project in self.projects:
            for name in leftovers(project):
                openshell.delete(name)


@pytest.fixture
def started():
    held = Started()
    try:
        yield held
    finally:
        held.clear_up()


def in_thread(started: Started, project: Path, services=None) -> dict:
    """control.start in a thread. The returned dict gets its result, or the exception it raised."""
    outcome: dict = {}

    def go() -> None:
        try:
            outcome["result"] = control.start(project / "lanes.yaml", "toy", services=services)
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=go, daemon=True)
    started.threads.append(thread)
    thread.start()
    outcome["thread"] = thread
    return outcome


def brief(project: Path) -> str:
    """The contract's brief the engine gives the worker of the toy lane in this project."""
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    return contract.brief(lane, tickets.entry_points(lane.holdouts))


def result_block(prompt: str, empty: str) -> str:
    """The part of a repair prompt that differs from the same prompt with nothing to say about the last attempt."""
    front = len(os.path.commonprefix([prompt, empty]))
    back = len(os.path.commonprefix([prompt[front:][::-1], empty[front:][::-1]]))
    return prompt[front:len(prompt) - back]


def test_a_wrong_first_attempt_is_repaired_on_the_second_iteration(tmp_path, started):
    project = scripted_project(tmp_path)
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "passed", "")
    log = events(project)
    summary = summarise(log)
    folder = project / ".airlock" / "runs" / "T-001-1"
    workers = [row for row in summary.rows if row.stage == "implement"]
    assert summary.iterations == 2 and [row.mode for row in workers] == ["fresh", "resumed"]
    assert [row.signal for row in summary.rows if row.stage == "filter"] == ["not_passed", "passed"]
    assert all((folder / row.trajectory).read_text().count("\n") == 3 for row in workers)
    assert [round(row.cost_usd, 2) for row in workers] == [0.01, 0.01] and workers[1].cold is False
    assert git(project / "origin.git", "log", "--format=%s", "ticket/T-001-1").splitlines() == [
        "scripted round 2", "scripted round 1", "skeleton"]
    (made,) = pull_requests(project)
    assert made["title"] == "T-001: Write convert" and "| AC-06 | met |" in made["body"]
    assert "Scripted: wrote the right program." in made["body"]
    told = [e for e in log if e.kind == "sandbox_started"]
    assert [e.body["role"] for e in told] == ["worker", "build", "test", "build", "test"]
    text = report.report_text(Ledger(project / ".airlock" / "ledger.db", readonly=True).run("T-001-1"), log)
    assert "iteration 2" in text and "implement (resumed)" in text and "Cache written with a one-hour life." in text
    shown = watch.Follower(Ledger(project / ".airlock" / "ledger.db", readonly=True), "T-001-1", folder).poll()
    assert sum("write  src/convert.py" in line for line in shown) == 2 and shown[-1].endswith("result: passed")

    # What crossed to the worker: the ticket, then only each gate criterion's id with met or not met, and the counts
    # of failing checks the filter made.
    ticket = tickets.load(project / "tickets" / "T-001.md")
    (judged,) = [e.body["output"] for e in log
                 if e.kind == "stage_finished" and e.body["stage"] == "filter" and e.body["iteration"] == 1]
    first = crossing.first_prompt(ticket.body, "sh build.sh", brief(project))
    repair = crossing.repair_prompt(ticket.body, "sh build.sh", crossing.from_filter(judged, None), brief(project))
    assert "checks fail" in repair or "check fails" in repair
    given = [(folder / f"stage-{row.seq}" / "stderr.txt").read_text() for row in workers]
    assert given == [first, repair]
    hashes = [e.body["prompt_hash"] for e in log if e.kind == "stage_started" and e.body["stage"] == "implement"]
    assert hashes == ["sha256:" + hashlib.sha256(each.encode()).hexdigest() for each in (first, repair)]
    block = result_block(given[1], crossing.repair_prompt(ticket.body, "sh build.sh", crossing.Verdicts(()),
                                                          brief(project)))
    lines, _, totals = block.strip("\n").partition("\n\n")
    lines = lines.split("\n")
    assert [line.rsplit(": ", 1)[0] for line in lines] == [f"- {each}" for each in ticket.gate]
    assert all(re.fullmatch(r"met|not met \(\d+ of \d+ checks? fails?\)", line.rsplit(": ", 1)[1]) for line in lines)
    assert "not met" in block
    # After the list: the total and its fixed sentence, and nothing else.
    assert re.fullmatch(r"In all, \d+ checks? fails? under these criteria\. "
                        r"One check can count under more than one criterion\.", totals)
    assert leftovers(project) == set()


def test_a_worker_sandbox_that_dies_mid_stage_is_replaced_by_a_fresh_one(tmp_path, started):
    project = scripted_project(tmp_path, slow=30)
    started.projects.append(project)
    outcome = in_thread(started, project)
    name = worker_at_work(project)
    openshell.exec(name, ["pkill", "-x", "tail"])      # the sandbox's main process: the sandbox goes to Error
    try:
        note = wait_for(lambda: openshell.state_note(name), 60)
    except AssertionError:
        note = "still Ready after 60 s"
    assert note.startswith("phase Error"), f"killing the main process left sandbox {name} at: {note}"
    outcome["thread"].join(1500)
    if "error" in outcome:
        raise outcome["error"]
    assert outcome.get("result") == ("T-001-1", "passed", "")
    log = events(project)
    # The watchdog's next tick finds the sandbox no longer Ready and ends the stage, with what it spent recorded.
    at = [i for i, e in enumerate(log) if e.kind == "fault"]
    assert len(at) == 1
    fault, before, after = log[at[0]].body, log[at[0] - 1], log[at[0] + 1]
    assert (fault["stage"], fault["iteration"], fault["kind"], fault["response"]) == (
        "implement", 1, "worker_lost", "fresh_worker")
    assert before.kind == "stage_finished" and before.body["signal"] is None and before.body["ended_by"] == "health"
    assert (after.kind, after.body) == ("iteration_restarted", {"iteration": 1, "reason": "worker_lost"})
    workers = [e.body["name"] for e in log if e.kind == "sandbox_started" and e.body["role"] == "worker"]
    assert len(workers) == 2 and workers[0] == name
    assert leftovers(project) == set()


def test_an_engine_killed_mid_stage_finishes_after_resume(tmp_path, started):
    project = scripted_project(tmp_path, slow=30)
    started.projects.append(project)
    airlock = [sys.executable, "-m", "airlock_engine.cli"]
    proc = subprocess.Popen([*airlock, "run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--once", "--quiet"])
    started.processes.append(proc)
    try:
        name = worker_at_work(project)
    finally:
        proc.kill()
        proc.wait()
    assert name in openshell.names()                    # the kill left the sandbox behind
    resumed = subprocess.Popen([*airlock, "resume", "--lanes", str(project / "lanes.yaml"), "T-001-1", "--quiet"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    started.processes.append(resumed)
    out, err = resumed.communicate(timeout=1500)
    assert resumed.returncode == 0 and out == "T-001-1: passed\n", err
    log = events(project)
    runs = [e.body for e in log if e.kind == "run_started"]
    assert [each["resumed"] for each in runs] == [False, True]
    assert runs[1]["swept"]["sandboxes_deleted"] == [name]
    finished = [e.body["stage"] for e in log if e.kind == "stage_finished"]
    assert finished.count("intake") == 1 and finished.count("prepare") == 1
    workers = [e.body["name"] for e in log if e.kind == "sandbox_started" and e.body["role"] == "worker"]
    assert len(workers) == 2 and workers[0] == name
    assert git(project / "origin.git", "log", "--format=%s", "ticket/T-001-1").splitlines() == [
        "scripted round 2", "scripted round 1", "skeleton"]
    assert summarise(log).result == "passed" and len(pull_requests(project)) == 1
    assert leftovers(project) == set()
