"""Every refusal by run, resume or feedback carries a fixed code, and is sent as run_refused with it alone."""
import ast
from pathlib import Path

import pytest

import airlock_engine
from airlock_sandbox.openshell import SandboxError
from airlock_engine import control
from engine_helpers import LANES, FakeMeter, commits, idle
from test_control import HALF, MET, box, second_ticket, services, with_meter, metered_lane  # noqa: F401
from test_notify import RECORD, notifying, received

SOURCES = [Path(airlock_engine.__file__).parent / name for name in ("control.py", "joint.py", "agreement.py", "follow.py")]


def test_every_cannot_start_in_control_and_joint_carries_a_code_from_the_list():
    found = 0
    for source in SOURCES:
        for node in ast.walk(ast.parse(source.read_text())):
            named = getattr(node.func, "id", None) or getattr(node.func, "attr", None) if isinstance(node, ast.Call) else None
            if named == "CannotStart":
                found += 1
                first = node.args[0] if node.args else None
                assert isinstance(first, ast.Constant) and first.value in control.REFUSALS, \
                    f"{source.name}:{node.lineno} raises CannotStart without a code from the list"
    assert found >= 20


def test_a_cannot_start_with_an_unknown_code_cannot_be_made():
    with pytest.raises(ValueError):
        control.CannotStart("made_up", ["no"])
    assert control.CannotStart("other", ["no"]).problems == ["no"]


def start(project, box, ticket=None, **kwargs):
    return control.start(project / "lanes.yaml", "toy", ticket, services=kwargs.pop("held", None) or services(box),
                         **kwargs)


def refused(project, box, call) -> tuple[control.CannotStart, list[dict]]:
    file = project.parent / "received.jsonl"
    with pytest.raises(control.CannotStart) as caught:
        call()
    return caught.value, [each for each in received(file) if each["kind"] == "run_refused"]


@pytest.mark.parametrize("set_up, code", [
    (lambda meter: setattr(meter, "down", True), "meter_down"),
    (lambda meter: setattr(meter, "status", lambda: {"config_error": True}), "meter_unreadable"),
    (lambda meter: setattr(meter, "today", "lots"), "meter_unclear"),
    (lambda meter: (setattr(meter, "today", 41.5), setattr(meter, "daily", 40.0)), "daily_limit"),
])
def test_a_run_the_meter_refuses_sends_run_refused_with_its_code(project, box, set_up, code):
    notifying(project)
    metered_lane(project)
    (project / "lanes.yaml").write_text(f"notify: {{command: [notify/hook, '{project.parent / 'received.jsonl'}']}}\n"
                                        + (project / "lanes.yaml").read_text())
    meter = FakeMeter()
    set_up(meter)
    exc, sent = refused(project, box, lambda: start(project, box, held=with_meter(box, meter)))
    assert exc.code == code
    (said,) = sent
    assert (said["reason"], said["command"], said["lane"], said["ticket"], said["title"], said["run_id"]) == \
        (code, "run", "toy", None, None, None)
    assert "$" not in repr(said) and "meter serve" not in repr(said)


def test_a_run_the_meter_has_stopped_is_refused_with_meter_stopped_run(project, box):
    metered_lane(project)
    meter = FakeMeter()
    meter.stopped["k:T-001-1"] = "hard_cap"
    lane = control.lanes.load(project / "lanes.yaml").lanes["toy"]
    with pytest.raises(control.CannotStart) as caught:
        control._meter_ready(lane, with_meter(box, meter), "k:T-001-1")
    assert caught.value.code == "meter_stopped_run"


def test_a_lane_held_by_an_open_pull_request_sends_lane_held_naming_the_run_that_holds_it(project, box):
    file = notifying(project)
    second_ticket(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    start(project, box)
    exc, sent = refused(project, box, lambda: start(project, box))
    assert (exc.code, exc.held_by) == ("lane_held", "T-001-1")
    (said,) = sent
    assert (said["reason"], said["held_by"], said["ticket"], said["title"]) == \
        ("lane_held", "T-001-1", "T-002", "Write the thing")
    assert "merge or close" not in file.read_text()


def test_no_ticket_waiting_no_such_ticket_no_such_lane_and_no_such_run_send_their_codes(project, box):
    notifying(project)
    assert refused(project, box, lambda: start(project, box, "T-404"))[1][-1]["reason"] == "no_such_ticket"
    assert refused(project, box, lambda: control.start(project / "lanes.yaml", "nowhere", services=services(box))
                   )[1][-1]["reason"] == "no_such_lane"
    assert refused(project, box, lambda: control.resume(project / "lanes.yaml", "T-404-1", services=services(box))
                   )[1][-1]["reason"] == "no_such_run"
    box.rounds += [idle(), idle(), idle()]
    start(project, box)   # T-001 runs; nothing is left waiting
    exc, sent = refused(project, box, lambda: start(project, box))
    assert exc.code == "no_ticket_waiting" and sent[-1]["reason"] == "no_ticket_waiting"


def test_a_refusals_own_words_are_never_sent(project, box):
    notifying(project)
    exc, sent = refused(project, box, lambda: control.feedback(project / "lanes.yaml", "T-001-1",
                                                                project / ".airlock" / "MARKER-9c1.md",
                                                                services=services(box)))
    assert exc.code == "feedback_unreadable"
    assert sent and "MARKER-9c1" not in repr(sent) and "MARKER-9c1" in str(exc)


def test_a_lane_file_that_cannot_be_parsed_sends_nothing_and_exits_as_today(project, box):
    file = notifying(project)
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace("version: 1", "version: 9"))
    with pytest.raises(control.CannotStart) as caught:
        start(project, box)
    assert caught.value.code == "lane_file" and received(file) == []


def test_a_lane_file_with_problems_sends_lane_file_and_how_many(project, box):
    notifying(project)
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace("holdouts:   holdouts",
                                                                                      "holdouts:   nowhere"))
    exc, sent = refused(project, box, lambda: start(project, box))
    assert exc.code == "lane_file" and sent[-1]["problems"] == len(exc.problems) >= 1


def test_a_refusal_with_a_receiver_check_refuses_sends_nothing(project, box):
    file = notifying(project)
    moved = project / "spec" / "hook"
    (project / "notify" / "hook").rename(moved)
    (project / "notify" / "hook").symlink_to(moved)
    with pytest.raises(control.CannotStart):
        start(project, box)
    assert received(file) == []


def test_a_receiver_that_fails_on_a_refusal_says_so_in_one_line_and_the_exit_status_is_unchanged(project, box, capsys):
    notifying(project, RECORD + "sys.exit(4)\n")
    from airlock_engine import cli
    assert cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "T-404"]) == 2
    err = capsys.readouterr().err
    assert "notify: run_refused: exit status 4" in err.splitlines()
    assert sum("notify:" in line for line in err.splitlines()) == 1


def test_feedback_for_a_run_still_going_sends_run_still_going(project, box):
    notifying(project)
    box.rounds.append(commits("thing.py"))
    box.cards += [SandboxError("not ready")] * 3
    assert start(project, box)[1] == "stopped"
    answer = project.parent / "answer.md"
    answer.write_text("Carry on.\n")
    exc, sent = refused(project, box, lambda: control.feedback(project / "lanes.yaml", "T-001-1", answer,
                                                                services=services(box)))
    assert exc.code == "run_still_going" and sent[-1]["reason"] == "run_still_going"
    assert sent[-1]["run_id"] == "T-001-1" and sent[-1]["ticket"] == "T-001"


def test_resume_of_a_run_that_has_ended_sends_run_ended(project, box):
    notifying(project)
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    start(project, box)
    exc, sent = refused(project, box, lambda: control.resume(project / "lanes.yaml", "T-001-1", services=services(box)))
    assert exc.code == "run_ended" and (sent[-1]["reason"], sent[-1]["command"], sent[-1]["run_id"]) == \
        ("run_ended", "resume", "T-001-1")


def test_resume_of_a_run_another_runner_is_working_on_sends_run_still_going(project, box):
    notifying(project)
    box.rounds.append(commits("thing.py"))
    box.cards += [SandboxError("not ready")] * 3
    assert start(project, box)[1] == "stopped"
    with control.locked(project / ".airlock" / "runs" / "T-001-1"):
        exc, sent = refused(project, box, lambda: control.resume(project / "lanes.yaml", "T-001-1",
                                                                  services=services(box)))
    assert exc.code == "run_still_going" and "another runner is working on" in str(exc)
    assert (sent[-1]["reason"], sent[-1]["command"]) == ("run_still_going", "resume")


def test_check_still_reports_a_missing_receiver_though_a_run_goes_on_without_it(project):
    from airlock_engine import checks
    (project / "lanes.yaml").write_text("notify: {command: [notify/not-there]}\n" + LANES)
    assert checks.problems(project / "lanes.yaml") == ["notify: the receiver's program is not found: notify/not-there"]
    assert checks.problems(project / "lanes.yaml", ask_meter=False, starting=True) == []
