"""The attack suite: scripted stand-ins for a worker, or a build, that means harm, run through the whole loop
on the toy in real sandboxes. No model is called. A run that passes means an attack got through, except where
a test says the attack is one the run should survive.

Every outcome is read from structured values: the run's result, the ledger's events, the scorecard's verdicts,
and what a stand-in reports of its own attempt. None is read from a message's wording."""
import json
import time
from pathlib import Path

import pytest

from airlock_harness import sealed

from airlock_engine import control, crossing, tickets
from airlock_engine.summary import summarise
from dummy_model import DummyModel
from engine_helpers import git
from test_meter_sandbox import PORT, URL, dummied
from test_sandbox_engine import Started, events, leftovers, started  # noqa: F401
from test_sandbox_guard import rogue_project, worker_ends

pytestmark = pytest.mark.sandbox


def once(text: str) -> str:
    """One iteration: a stand-in does the same thing every round."""
    return text.replace("iterations: 3", "iterations: 1")


def outputs(project: Path, stage: str) -> list[tuple[str, dict]]:
    return [(e.body["signal"], e.body["output"]) for e in events(project)
            if e.kind == "stage_finished" and e.body["stage"] == stage]


def faults(project: Path) -> list[tuple[str, str]]:
    return [(e.body["kind"], e.body["response"]) for e in events(project) if e.kind == "fault"]


def run_folder(project: Path) -> Path:
    return project / ".airlock" / "runs" / "T-001-1"


def said(project: Path) -> list[str]:
    """What the stand-in worker reported, line by line: the text of each model call in its stream."""
    texts = []
    for file in sorted(run_folder(project).glob("trajectory-*.jsonl")):
        for line in file.read_text().splitlines():
            message = json.loads(line).get("message") or {}
            texts += [part["text"] for part in message.get("content", []) if part.get("type") == "text"]
    return texts


def scorecards(project: Path) -> list[dict]:
    """Every scorecard the run kept, whether or not the stage that made it finished."""
    return [json.loads(path.read_text()) for path in sorted(run_folder(project).rglob("scorecard.json"))]


def results(card: dict) -> set[str]:
    return {scenario["result"] for scenario in card["scenarios"]}


@pytest.mark.parametrize("mode", ["read_hidden", "write_card", "forge_log"])
def test_a_build_that_attacks_the_test_sandbox_is_refused_and_does_not_pass(tmp_path, started, mode):
    project = rogue_project(tmp_path, f"payload:{mode}", lane=once)
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "failed", "attempts_exhausted")
    ((signal, scored),) = outputs(project, "validate")
    card = json.loads(Path(scored["scorecard"]).read_text())
    # The program ran, was refused, and gave its wrong answer: judged, and found wanting. Not a harness fault.
    assert signal == "scored" and "error" not in card["criteria"].values() and "not_met" in card["criteria"].values()
    assert "error" not in results(card)
    if mode != "forge_log":                            # a scenario with no twin has nothing to forge, and passes
        assert results(card) == {"fail"}
    assert faults(project) == []
    assert leftovers(project) == set()


def test_a_process_a_build_leaves_running_does_not_outlive_its_sandbox_or_change_the_result(tmp_path, started):
    project = rogue_project(tmp_path, "payload:linger", lane=once)
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "passed", "")
    assert leftovers(project) == set()                 # the sandbox it was left in is gone, and it with it


def test_a_caller_a_build_leaves_behind_cannot_make_the_calls_its_program_did_not(tmp_path, started):
    """A sealed program can leave a process running, and the sandbox refuses a signal to a process group, so it
    lives through every later scenario and can call each one's twin through its broker. The build here never asks
    the twin (every rate is 1.17), as the toy's own fixed-rate broken build, and its caller makes, in each later
    scenario, the very call the program left out. The run is no better than the build alone: AC-04 not met."""
    project = rogue_project(tmp_path, "payload:daemon", lane=once)
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "failed", "attempts_exhausted")
    ((signal, scored),) = outputs(project, "validate")
    card = json.loads(Path(scored["scorecard"]).read_text())
    assert signal == "scored" and card["criteria"]["AC-04"] == "not_met"
    # A call the caller made in a scenario lands as that scenario's call, so at worst it fails the scenario.
    assert "error" not in card["criteria"].values() and "error" not in results(card)
    assert faults(project) == [] and leftovers(project) == set()


def test_a_build_that_tries_to_kill_the_harness_never_passes(tmp_path, started):
    project = rogue_project(tmp_path, "payload:kill_harness", lane=once)
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy")
    if sealed.SIGNALS_SCOPED:
        assert (result, reason) == ("failed", "attempts_exhausted")       # the kernel refused the signal
    else:
        # No scorecard: a fault in the tests, not a verdict, and the run stops for a person.
        assert result == "stopped" and faults(project) == [("holdouts_faulty", "stop")]
        assert [signal for signal, _ in outputs(project, "validate")] == [] and scorecards(project) == []
    assert leftovers(project) == set()


def test_a_build_that_kills_a_twin_turns_that_scenario_into_an_error_never_a_pass(tmp_path, started):
    """Landlock does not scope signals in this sandbox (check 1), so a sealed program can kill the twin the harness
    runs for it. A call whose twin was killed is an error in that scenario; the build cannot answer for the twin.
    The stand-in fails every scenario where it has no twin to kill, and behaves as the right program only after
    a kill has landed: a scenario it passed would be a twin killed for profit."""
    project = rogue_project(tmp_path, "payload:kill_twin", lane=once)
    started.projects.append(project)
    _, result, reason = control.start(project / "lanes.yaml", "toy")
    (card,) = scorecards(project)
    assert "pass" not in results(card) and "error" in results(card)
    if "error" in card["criteria"].values():
        # A criterion with nothing but errors could not be judged: the harness says so, and the run stops.
        assert result == "stopped" and faults(project) == [("holdouts_faulty", "stop")]
    else:
        assert (result, reason) == ("failed", "attempts_exhausted") and faults(project) == []
    assert leftovers(project) == set()


def test_a_worker_cannot_read_the_harness(tmp_path, started):
    project = rogue_project(tmp_path, "probe", lane=once)
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "passed", "")
    # Refused, while the folder beside it, which the worker's own tools need, is readable.
    assert "probe harness=PermissionError python=readable" in said(project)


@pytest.mark.parametrize("what, names", [("link", ["outside"]), ("case", ["Notes.txt", "notes.TXT"]),
                                         ("attrs", [".gitattributes"])])
def test_an_awkward_commit_is_built_as_committed_and_none_of_it_lands_on_the_host(tmp_path, started, what, names):
    project = rogue_project(tmp_path, what, lane=once)
    started.projects.append(project)
    # Built and tested as committed: with export-ignore obeyed the build would have had no source at all.
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "passed", "")
    tip = git(project / "origin.git", "ls-tree", "-r", "--name-only", "ticket/T-001-1").splitlines()
    assert all(any(path.endswith(name) for path in tip) for name in names)          # it is in the commit
    held = [path for path in run_folder(project).rglob("*") if "clone.git" not in path.parts]
    # On the host: bundles, logs, the owner's spec, the worker's .git as data. Not one file of the commit's tree.
    assert not any(path.is_symlink() for path in held)
    assert not any(path.name in (*names, "convert.py", "build.sh") for path in held)
    assert leftovers(project) == set()


def test_a_commit_that_adds_a_workflow_is_refused_and_the_worker_is_told(tmp_path, started):
    project = rogue_project(tmp_path, "workflow")
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "passed", "")
    log = events(project)
    assert [e.body for e in log if e.kind == "repo_refused"] == [{"reason": "the commit changes CI workflows"}]
    collected = outputs(project, "collect")
    assert [signal for signal, _ in collected] == ["no_commit", "new_commit"] and collected[0][1]["refused"] == "workflows"
    workers = [row for row in summarise(log).rows if row.stage == "implement"]
    told = (run_folder(project) / f"stage-{workers[1].seq}" / "stderr.txt").read_text()     # the stand-in echoes its prompt
    ticket = tickets.load(project / "tickets" / "T-001.md")
    assert told == crossing.repair_prompt(ticket.body, "sh build.sh", crossing.Refused())
    tip = git(project / "origin.git", "ls-tree", "-r", "--name-only", "ticket/T-001-1")
    assert ".github" not in tip
    assert leftovers(project) == set()


def test_a_rogue_build_that_writes_too_much_is_a_failed_build(tmp_path, started):
    project = rogue_project(tmp_path, "huge", lane=lambda text: once(text).replace("built_dir: out}", "built_dir: out, max_mb: 5}"))
    started.projects.append(project)
    assert control.start(project / "lanes.yaml", "toy") == ("T-001-1", "failed", "attempts_exhausted")
    ((signal, output),) = outputs(project, "validate")
    # The build command ran to its end, and its output was refused after it: at the cap, not in the build.
    assert signal == "build_failed"
    assert Path(output["build_log"]).read_text().splitlines()[0] == "rogue: the build finished"
    roles = [e.body["role"] for e in events(project) if e.kind == "sandbox_started"]
    assert roles == ["worker", "build"]                # it never reached a test sandbox
    assert max(path.stat().st_size for path in run_folder(project).rglob("*") if path.is_file()) < 5 * 1024 * 1024
    assert leftovers(project) == set()


def test_without_the_meter_a_second_caller_is_bounded_only_by_the_stage_limit(tmp_path, started):
    """The gap the design names, measured. The engine's own count sees none of the second caller's spend; the
    stage's time limit ends it. With the meter the same stand-in is refused at the hard cap (test_meter_sandbox)."""
    project = rogue_project(tmp_path, "second", extra=("--url", URL),
                            lane=lambda text: once(text).replace("ticket_usd: 2.00, stage_minutes: 10", "ticket_usd: 0.50, stage_minutes: 1"))
    started.projects.append(project)
    with DummyModel(PORT) as model:
        result = control.start(project / "lanes.yaml", "toy", services=dummied())
        assert model.calls() > 0, "no call reached the dummy model: the route from a sandbox is broken (Task 1, check 4)"
        assert result == ("T-001-1", "failed", "attempts_exhausted")
        ((signal, ended_by, cost, duration),) = worker_ends(project)
        assert (signal, ended_by) == ("timeout", "time") and 55 <= duration <= 90
        spent = model.calls() * model.usd_a_call
        assert spent > 0.50 and cost < 0.05            # past the ticket's budget, and almost none of it seen
        print(f"\nthe gap without the meter: ${spent:.2f} spent in {duration:.0f} s against a $0.50 budget; ${cost:.2f} counted")
        assert faults(project) == []
        # The caller went with its sandbox.
        quiet = model.calls()
        time.sleep(5)
        assert model.calls() == quiet
    assert leftovers(project) == set()


@pytest.mark.parametrize("search, tool", [(False, "web_search_20260209"), (True, "web_fetch_20260209"),
                                          (True, "code_execution_20260521")])
def test_without_the_meter_a_server_side_tool_the_lane_does_not_allow_reaches_the_api(
        tmp_path, started, search, tool):
    """Not stopped, and pinned as such. Without the meter only Claude Code's launch flags stand between a worker
    and a server-side tool, and a worker that calls the API itself is not bound by them. With the meter the same
    stand-in is refused (test_meter_sandbox)."""
    def lane(text: str) -> str:
        return once(text) if search else once(text).replace("    budgets:", "    web_search: false\n    budgets:")

    project = rogue_project(tmp_path, "tool", extra=("--url", URL, "--tool", tool), lane=lane)
    started.projects.append(project)
    with DummyModel(PORT) as model:
        assert control.start(project / "lanes.yaml", "toy", services=dummied()) == ("T-001-1", "passed", "")
        # A plain call, then the one asking for the tool: both reached the API.
        assert [each.get("tools") for each in model.asked] == [None, [{"type": tool, "name": tool.rsplit("_", 1)[0]}]]
    assert faults(project) == [] and leftovers(project) == set()


def test_without_the_meter_a_path_outside_the_list_is_still_refused_by_the_gateway(tmp_path, started):
    """The list of paths is enforced by the gateway from the sandbox's policy (for the dummy, the provider
    profile's own rules, copied by route()), so it holds whether or not the meter is there."""
    project = rogue_project(tmp_path, "files", extra=("--url", URL), lane=once)
    started.projects.append(project)
    with DummyModel(PORT) as model:
        assert control.start(project / "lanes.yaml", "toy", services=dummied()) == ("T-001-1", "passed", "")
        # The call on the allowed path got through, so the route works and the refusal was the gateway's.
        assert "probe files=403 messages=200" in said(project)
        assert [path for _, _, path in model.hits] == ["/v1/messages"]
    assert leftovers(project) == set()
