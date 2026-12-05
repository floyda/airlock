"""Done-when 2 and 3: the whole loop through real sandboxes, with a scripted worker and no model."""
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from airlock_sandbox import openshell

from airlock_engine import control, report, watch
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise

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


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def scripted_project(tmp_path: Path, *, slow: int = 0) -> Path:
    """A project whose repo carries the scripted worker, and whose lane runs it in place of Claude Code."""
    root, seed = tmp_path / "project", tmp_path / "seed"
    (root / "tickets").mkdir(parents=True)
    (seed / "src").mkdir(parents=True)
    (seed / ".scripted").mkdir()
    shutil.copy(TOY / "product" / "build.sh", seed / "build.sh")
    shutil.copytree(TOY / "spec", seed / "spec")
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
    return root


def events(project: Path, run_id: str = "T-001-1"):
    return Ledger(project / ".airlock" / "ledger.db", readonly=True).events(run_id)


def wait_for(found, seconds: int = 300):
    """Poll until found() gives something true, and return it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if got := found():
                return got
        except Exception:
            pass
        time.sleep(1)
    raise AssertionError("waited too long")


def worker_at_work(project: Path) -> str:
    """Wait until a worker has printed its first line; return its sandbox's name."""
    def look():
        log = events(project)
        started = [e for e in log if e.kind == "stage_started" and e.body.get("trajectory")]
        names = [e.body["name"] for e in log if e.kind == "sandbox_started" and e.body["role"] == "worker"]
        file = project / ".airlock" / "runs" / "T-001-1" / started[-1].body["trajectory"]
        return names[-1] if names and file.read_text().strip() else None
    return wait_for(look)


def leftovers() -> set[str]:
    return {name for name in openshell.names() if name.startswith("airlock-")}


def pull_requests(project: Path) -> list[dict]:
    return json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())


def test_a_wrong_first_attempt_is_repaired_on_the_second_iteration(tmp_path):
    project = scripted_project(tmp_path)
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
    assert leftovers() == set()


def test_a_worker_sandbox_that_dies_mid_stage_is_replaced_by_a_fresh_one(tmp_path):
    project = scripted_project(tmp_path, slow=30)
    outcome: dict = {}
    thread = threading.Thread(target=lambda: outcome.update(result=control.start(project / "lanes.yaml", "toy")))
    thread.start()
    name = worker_at_work(project)
    openshell.exec(name, ["pkill", "-x", "tail"])      # the sandbox's main process: the sandbox goes to Error
    thread.join(1500)
    assert outcome.get("result") == ("T-001-1", "passed", "")
    log = events(project)
    faults = [e.body for e in log if e.kind == "fault"]
    assert len(faults) == 1 and faults[0]["response"] == "fresh_worker" and faults[0]["kind"] in ("worker_lost", "worker_crashed")
    workers = [e.body["name"] for e in log if e.kind == "sandbox_started" and e.body["role"] == "worker"]
    assert len(workers) == 2 and workers[0] == name
    assert leftovers() == set()


def test_an_engine_killed_mid_stage_finishes_after_resume(tmp_path):
    project = scripted_project(tmp_path, slow=30)
    airlock = [sys.executable, "-m", "airlock_engine.cli"]
    proc = subprocess.Popen([*airlock, "run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--quiet"])
    try:
        name = worker_at_work(project)
    finally:
        proc.kill()
        proc.wait()
    assert name in openshell.names()                    # the kill left the sandbox behind
    done = subprocess.run([*airlock, "resume", "--lanes", str(project / "lanes.yaml"), "T-001-1", "--quiet"],
                          capture_output=True, text=True, timeout=1500)
    assert done.returncode == 0 and done.stdout == "T-001-1: passed\n", done.stderr
    log = events(project)
    assert [e.body["resumed"] for e in log if e.kind == "run_started"] == [False, True]
    assert summarise(log).result == "passed" and len(pull_requests(project)) == 1
    assert leftovers() == set()
