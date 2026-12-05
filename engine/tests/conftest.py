import subprocess
from pathlib import Path

import pytest

LANES = """\
version: 1
lanes:
  toy:
    repo:       {forge: local, name: origin.git, base: main}
    commit:     {name: airlock worker, email: worker@example.invalid}
    spec:       spec
    holdouts:   holdouts
    build:      {command: "sh build.sh", built_dir: out}
    tickets:    tickets
    budgets:    {iterations: 3, ticket_usd: 2.00, stage_minutes: 30}
    graph:      default
graphs:
  default:
    - {stage: intake, stop_on: [refused]}
    - {stage: prepare}
    - loop: build
      max: iterations
      body:
        - {stage: implement, model: test-model, max_turns: 5, session: continue, fresh_after: 2}
        - {stage: collect,  repeat_on: [no_commit]}
        - {stage: validate, repeat_on: [build_failed]}
        - {stage: filter,   stop_on: [untestable]}
      until: {filter: passed}
    - choice: build
      converged: [{stage: deliver}]
      exhausted: [{fail: attempts_exhausted}]
"""

TICKET = """\
---
id: T-001
title: Write the thing
gate: [AC-01, AC-02]
---
Write the thing described in `spec/SPEC.md`.
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path) -> Path:
    """A project folder: lanes.yaml, one ticket, a hidden-tests manifest, and a bare origin with a main branch."""
    root = tmp_path / "project"
    (root / "tickets").mkdir(parents=True)
    (root / "holdouts").mkdir()
    (root / "lanes.yaml").write_text(LANES)
    (root / "tickets" / "T-001.md").write_text(TICKET)
    (root / "holdouts" / "airlock.yaml").write_text(
        "project: thing\ncriteria: [AC-01, AC-02, AC-03]\nentry_points:\n  thing: bin/thing\n")
    seed = tmp_path / "seed"
    (seed / "spec").mkdir(parents=True)
    (seed / "spec" / "SPEC.md").write_text("# The thing\n")
    (seed / "build.sh").write_text("mkdir -p out/bin\n")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "seed@example.invalid")
    git(seed, "config", "user.name", "seed")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "skeleton")
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(root / "origin.git")], check=True)
    return root
