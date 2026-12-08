"""A joint lane through real sandboxes: two programs from two repositories, built apart, tested together under the
seal, with no network and no model. The second reads what the first wrote."""
import subprocess

import pytest

from airlock_sandbox import openshell

from airlock_engine import control
from airlock_engine.ledger import Ledger
from engine_helpers import git

pytestmark = pytest.mark.sandbox

LANES = """\
version: 1
lanes:
  together:
    inputs:
      first:  {repo: {forge: local, name: first.git, base: main}, build: {command: "sh build.sh", built_dir: out}}
      second: {repo: {forge: local, name: second.git, base: main}, build: {command: "sh build.sh", built_dir: out}}
    holdouts: together
    test_minutes: 10
"""
BUILD = {
    "first": "mkdir -p out/bin\nprintf '#!/bin/sh\\nprintf \"made by first\\\\n\" > \"$1\"\\n' > out/bin/make-note\nchmod +x out/bin/make-note\n",
    "second": "mkdir -p out/bin\nprintf '#!/bin/sh\\ncat \"$1\"\\n' > out/bin/read-note\nchmod +x out/bin/read-note\n",
}
MANIFEST = "project: together\ncriteria: [AC-01]\nentry_points:\n  make-note: first/bin/make-note\n  read-note: second/bin/read-note\n"
SCENARIO = """\
id: second-reads-what-first-wrote
criteria: [AC-01]
steps:
  - run: make-note
    args: ["{work}/note.txt"]
    expect: {exit: 0}
  - run: read-note
    args: ["{work}/note.txt"]
    expect: {exit: 0, stdout: {exact: "made by first\\n"}}
"""


def project(tmp_path, build=BUILD):
    for name in ("first", "second"):
        seed = tmp_path / f"seed-{name}"
        seed.mkdir()
        (seed / "build.sh").write_text(build[name])
        git(seed, "init", "-q", "-b", "main")
        git(seed, "config", "user.email", "seed@example.invalid")
        git(seed, "config", "user.name", "seed")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", name)
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(tmp_path / f"{name}.git")], check=True)
    (tmp_path / "together" / "scenarios").mkdir(parents=True)
    (tmp_path / "together" / "airlock.yaml").write_text(MANIFEST)
    (tmp_path / "together" / "scenarios" / "pair.yaml").write_text(SCENARIO)
    (tmp_path / "lanes.yaml").write_text(LANES)
    return tmp_path


def none_left() -> bool:
    listing = openshell._checked("sandbox", "list").stdout.decode()
    return "airlock-build" not in listing and "airlock-test" not in listing


def test_two_programs_from_two_repositories_are_built_apart_and_pass_together(tmp_path):
    root = project(tmp_path)
    assert control.start(root / "lanes.yaml", "together") == ("together-1", "passed", "")
    assert none_left()


def test_the_pair_fails_when_the_second_does_not_read_what_the_first_wrote(tmp_path):
    broken = dict(BUILD, second=BUILD["second"].replace('cat "$1"', "echo nothing"))
    assert broken != BUILD
    root = project(tmp_path, broken)
    assert control.start(root / "lanes.yaml", "together")[1:] == ("failed", "not_passed")
    assert none_left()


def test_an_input_that_does_not_build_fails_the_pair_and_leaves_no_sandbox(tmp_path):
    root = project(tmp_path, dict(BUILD, first="exit 3\n"))
    run_id, result, reason = control.start(root / "lanes.yaml", "together")
    assert (result, reason) == ("failed", "not_passed")
    assert none_left()
    ledger = Ledger(root / ".airlock" / "ledger.db", readonly=True)
    try:
        events = ledger.events(run_id)
    finally:
        ledger.close()
    (built,) = [e.body["output"] for e in events if e.kind == "stage_finished" and e.body["stage"] == "assemble"]
    assert built["input"] == "first" and built["build_log"].endswith("build-first.log")
    roles = [e.body["role"] for e in events if e.kind == "sandbox_started"]
    assert roles == ["build"]                     # the first's build only: the second was never built, nothing tested
