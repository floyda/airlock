"""A joint lane: each input built from its base branch, one set of hidden tests run on them all, no worker."""
import subprocess

import pytest

from airlock_sandbox import paths
from airlock_sandbox.launcher import BuildFailed

from airlock_engine import checks, cli, control, forge, lane_images
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import LANES, FakeSandboxes, git

JOINT = """\
  together:
    inputs:
      first:  {repo: {forge: local, name: first.git, base: main}, build: {command: "sh build.sh", built_dir: out},
               images: {dev: images/dev.Dockerfile, run: images/run.Dockerfile}, packages: [packages.example]}
      second: {repo: {forge: local, name: second.git, base: main}, build: {command: "make all", built_dir: dist, max_mb: 50}}
    run_on:   first
    holdouts: together
    test_minutes: 7
"""
ALL_MET = {"AC-01": "met", "AC-02": "met"}


@pytest.fixture
def pair(project, tmp_path, monkeypatch):
    """The toy project with a joint lane beside it: two more bare repos, and hidden tests for the two together."""
    for name in ("first", "second"):
        seed = tmp_path / f"seed-{name}"
        (seed / "images").mkdir(parents=True)
        (seed / "build.sh").write_text("mkdir -p out/bin\n")
        (seed / "images" / "dev.Dockerfile").write_text("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo dev\n")
        (seed / "images" / "run.Dockerfile").write_text("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
        git(seed, "init", "-q", "-b", "main")
        git(seed, "config", "user.email", "seed@example.invalid")
        git(seed, "config", "user.name", "seed")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", name)
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(project / f"{name}.git")], check=True)
    (project / "together").mkdir()
    (project / "together" / "airlock.yaml").write_text(
        "project: together\ncriteria: [AC-01, AC-02]\nentry_points:\n  one: first/bin/one\n  two: second/bin/two\n")
    (project / "together" / "scenarios").mkdir()
    (project / "together" / "scenarios" / "both.yaml").write_text(
        "id: both\ncriteria: [AC-01, AC-02]\nsteps:\n  - run: one\n    expect: {exit: 0}\n")
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", JOINT + "graphs:\n", 1))
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: "airlock-layer:dev" if "echo dev" in text else "airlock-layer:run")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    return project


def services(box) -> Services:
    return Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None))


def finished(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return [(e.body["stage"], e.body["signal"]) for e in ledger.events(run_id) if e.kind == "stage_finished"]
    finally:
        ledger.close()


def test_a_joint_lane_builds_each_input_from_its_base_branch_and_passes_when_every_criterion_is_met(pair, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append(ALL_MET)
    seen: list[str] = []
    assert control.start(pair / "lanes.yaml", "together", services=services(box), on_run=seen.append) == ("together-1", "passed", "")
    assert seen == ["together-1"] and finished(pair, "together-1") == [
        ("gather", "gathered"), ("assemble", "scored"), ("verdict", "passed")]
    (said,) = box.joined
    assert said["parts"] == [
        ("first", "sh build.sh", "out", "airlock-layer:dev", said["parts"][0][4], 200, 7 * 60),
        ("second", "make all", "dist", said["parts"][1][3], None, 50, 7 * 60)]
    assert "packages.example" in said["parts"][0][4]           # the first input's build may reach its package host
    assert said["parts"][1][3] == paths.DEFAULT_IMAGE          # no images of its own: the airlock base
    assert said["bundles"] == [True, True] and said["test_image"] == "airlock-layer:run" and said["test_limit"] == 7 * 60
    assert box.opened == []                                    # no worker, ever


def test_a_joint_lane_fails_when_a_criterion_is_not_met_and_says_which_in_its_verdicts(pair, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append({"AC-01": "met", "AC-02": "not_met"})
    run_id, result, reason = control.start(pair / "lanes.yaml", "together", services=services(box))
    assert (result, reason) == ("failed", "not_passed")
    ledger = Ledger(pair / ".airlock" / "ledger.db", readonly=True)
    (verdict,) = [e.body["output"] for e in ledger.events(run_id) if e.kind == "stage_finished" and e.body["stage"] == "verdict"]
    ledger.close()
    assert verdict["verdicts"] == [{"id": "AC-01", "verdict": "met"}, {"id": "AC-02", "verdict": "not met"}]
    assert "SCN-secret" not in str(verdict) and "11.70" not in str(verdict)


def test_an_input_that_does_not_build_fails_the_run_naming_it(pair, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append(BuildFailed("the build command ended with exit status 2", "second"))
    run_id, result, reason = control.start(pair / "lanes.yaml", "together", services=services(box))
    assert (result, reason) == ("failed", "not_passed")
    assert finished(pair, run_id) == [("gather", "gathered"), ("assemble", "build_failed")]
    ledger = Ledger(pair / ".airlock" / "ledger.db", readonly=True)
    (built,) = [e.body["output"] for e in ledger.events(run_id) if e.kind == "stage_finished" and e.body["stage"] == "assemble"]
    ledger.close()
    assert built["input"] == "second" and built["build_log"].endswith("build-second.log")


def test_a_criterion_the_tests_could_not_judge_stops_the_run_for_a_person(pair, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append({"AC-01": "met", "AC-02": "error"})
    assert control.start(pair / "lanes.yaml", "together", services=services(box))[1] == "stopped"


def test_a_joint_lane_takes_no_ticket_and_its_run_is_not_resumed(pair, tmp_path):
    box = FakeSandboxes(tmp_path / "boxes")
    with pytest.raises(control.CannotStart, match="has no tickets"):
        control.start(pair / "lanes.yaml", "together", "T-001", services=services(box))
    box.cards.append(ALL_MET)
    control.start(pair / "lanes.yaml", "together", services=services(box))
    with pytest.raises(control.CannotStart, match="run the lane again"):
        control.resume(pair / "lanes.yaml", "together-1", services=services(box))


def test_check_list_status_and_report_all_know_a_joint_lane(pair, tmp_path, monkeypatch, capsys):
    assert checks.problems(pair / "lanes.yaml") == []
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: f"the image {name} is not built")
    assert checks.problems(pair / "lanes.yaml") == [
        f"lane together: input first: images.{role}: the image airlock-layer:{role} is not built for the base "
        f"branch's images/{role}.Dockerfile; run `airlock images --lane NAME`" for role in ("dev", "run")]
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    box = FakeSandboxes(tmp_path / "boxes")
    box.cards.append(ALL_MET)
    monkeypatch.setattr(cli, "SERVICES", services(box))
    assert cli.main(["run", "--lanes", str(pair / "lanes.yaml"), "--lane", "together", "--quiet"]) == 0
    assert capsys.readouterr().out == "together-1: passed\n"
    assert cli.main(["list", "--lanes", str(pair / "lanes.yaml")]) == 0
    assert "together\n  first, second  passed (together-1)\n" in capsys.readouterr().out
    for command in ("status", "report"):
        assert cli.main([command, "--lanes", str(pair / "lanes.yaml"), "together-1"]) == 0
        assert "together-1" in capsys.readouterr().out


def test_images_builds_every_input_of_a_joint_lane(pair, monkeypatch, capsys):
    built: list[str] = []
    monkeypatch.setattr(cli.layers, "build", lambda text, base=None, arg="AIRLOCK_BASE": built.append(text) or
                        ("airlock-layer:dev" if "echo dev" in text else "airlock-layer:run"))
    assert cli.main(["images", "--lanes", str(pair / "lanes.yaml"), "--lane", "together"]) == 0
    assert capsys.readouterr().out == "first dev: airlock-layer:dev\nfirst run: airlock-layer:run\n"
    assert len(built) == 2


def test_check_says_when_an_entry_point_does_not_begin_with_an_input_s_name(pair):
    (pair / "together" / "airlock.yaml").write_text(
        "project: together\ncriteria: [AC-01, AC-02]\nentry_points:\n  one: first/bin/one\n  two: third/bin/two\n")
    assert checks.problems(pair / "lanes.yaml") == [
        "lane together: the hidden tests' entry points must each begin with an input's name (first, second)"]


def test_check_says_once_that_a_joint_lane_s_manifest_cannot_be_read(pair):
    (pair / "together" / "airlock.yaml").write_text("entry_points: [")
    found = checks.problems(pair / "lanes.yaml")
    assert found == ["lane together: the hidden tests' manifest cannot be read, or an entry point in it is not a "
                     "plain name and path"]
    assert "[" not in found[0]


def test_a_joint_lane_s_verdict_leaves_retired_criteria_and_those_a_person_judges_out(pair, tmp_path):
    from airlock_engine import lanes
    from airlock_engine.stages import verdict
    (pair / "together" / "airlock.yaml").write_text(
        "project: together\ncriteria: [AC-01, AC-02, AC-03]\nretired: [AC-02]\nby_person: [AC-03]\n"
        "entry_points:\n  one: first/bin/one\n  two: second/bin/two\n")
    card = tmp_path / "card.json"
    card.write_text('{"criteria": {"AC-01": "met", "AC-02": "not_tested", "AC-03": "not_tested"}}')

    class Ctx:
        lane = lanes.load(pair / "lanes.yaml").joint["together"]

        def out(self, stage):
            return {"scorecard": str(card)}
    assert verdict.run(Ctx(), None) == ("passed", {"verdicts": [{"id": "AC-01", "verdict": "met"}], "untestable": []})
