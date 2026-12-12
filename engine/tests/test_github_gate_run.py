"""A whole run on a GitHub lane with pipelines: gate, the sandboxes and GitHub faked: the first attempt meets every
criterion but its lint run is red, the next worker is told the failed job and nothing else, and the second attempt is
delivered with its green runs' lines. airlock starts no run."""
import json
from pathlib import Path

import pytest

from airlock_engine import control, forge
from airlock_engine.context import Services
from airlock_engine.forge import Job, Run
from engine_helpers import GITHUB_GATE, FakeSandboxes, commits, git

MET = {"AC-01": "met", "AC-02": "met"}
URL = "https://github.com/o/r/actions/runs/%d"


class Hub(forge.Local):
    """A local bare repository standing in for o/r, whose workflow runs are scripted per commit: each push's runs
    end as given. Every call is recorded; any other GitHub call would fail the test."""

    def __init__(self, origin: Path, ends: list[dict[int, str]], jobs: dict, logs: dict):
        super().__init__(sleep=lambda seconds: None)
        self.origin, self.ends, self.jobs, self.logs = origin, ends, jobs, logs
        self.by_commit: dict[str, dict[int, str]] = {}
        self.calls: list[tuple] = []

    def _url(self, name):
        return str(self.origin)

    def _requests(self, name):
        return self.origin / "airlock-pull-requests.json"

    def actions_enabled(self, name):
        return True

    def push_runs(self, name, branch, commit):
        self.calls.append(("runs", commit))
        if commit not in self.by_commit:
            self.by_commit[commit] = self.ends.pop(0)
        return [Run(number, "lint" if number % 10 == 1 else "tests") for number in self.by_commit[commit]]

    def run_state(self, name, run, commit):
        self.calls.append(("state", run))
        return self.by_commit[commit][run]

    def run_jobs_failed(self, name, run):
        self.calls.append(("jobs", run.id))
        return self.jobs.get(run.id, [])

    def job_log(self, name, job, max_bytes):
        self.calls.append(("log", job))
        return self.logs[job][-max_bytes:], True

    def pipeline_address(self, name, url):
        return forge.GitHub().pipeline_address("o/r", url)

    def pipeline_url(self, name, run):
        return forge.GitHub().pipeline_url("o/r", run)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def box(tmp_path):
    made = FakeSandboxes(tmp_path / "sandboxes")
    made.secret = "sk-ant-SECRETSECRET"
    return made


def test_a_github_gate_lane_is_red_then_green_end_to_end_with_github_faked(project, box):
    (project / "lanes.yaml").write_text(GITHUB_GATE)
    hub = Hub(project / "origin.git",
              ends=[{11: "failed", 12: "success"}, {21: "success", 22: "success"}],
              jobs={11: [Job(31, "ruff", "lint", "Run ruff")],
                    12: [Job(40, "PASSED-RUN-MARKER", "tests")]},
              logs={31: b"2026-12-12T00:00:01.0000000Z ##[group]Run ruff\n"
                        b"2026-12-12T00:00:02.0000000Z a.py:1:1: D100 Missing docstring\n",
                    40: b"PASSED-RUN-LOG-MARKER\n"})
    clock = Clock()
    box.rounds += [commits("thing.py"), commits("thing.py", '"""Doc."""\n', session="s-2", message="m-2")]
    box.cards += [MET, MET]
    services = Services(sandboxes=box, forge=hub, sleep=clock.sleep, clock=clock)
    run_id, result, reason = control.start(project / "lanes.yaml", "toy", services=services)
    assert (result, reason) == ("passed", "")
    repair = " ".join(box.commands[1])
    assert "- `ruff` (workflow `lint`, failed step `Run ruff`)" in repair and "D100 Missing docstring" in repair
    assert "MARKER" not in repair and "##[group]" not in repair and "2026-12-12T" not in repair
    assert "actions/runs" not in repair and "sk-ant-SECRETSECRET" not in repair
    assert ("jobs", 12) not in hub.calls and ("log", 40) not in hub.calls
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert f"Pipeline: {URL % 21}\n\nPipeline: {URL % 22}\n" in made["body"] and URL % 11 not in made["body"]
    # Nothing was started: the only calls are reads of what the pushes started.
    assert {call[0] for call in hub.calls} == {"runs", "state", "jobs", "log"}
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") in hub.by_commit
